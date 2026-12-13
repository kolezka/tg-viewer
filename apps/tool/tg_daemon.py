#!/usr/bin/env python3
"""tg_daemon.py — periodic backup-decrypt-parse loop with retention pruning.

Designed to run forever under launchd. Each cycle:

  1. Sleeps `interval_seconds` (default 5 min) since the previous cycle.
  2. Runs `apps/tool/tg-backup.sh` with `--link-dest <previous_backup>` so
     unchanged files in `postbox/media/` are hardlinked rather than copied —
     a fresh snapshot costs only the delta-bytes (typically megabytes, not
     the full 2.5 GB).
  3. Runs decryptor + parser. The parser already emits ghost diff
     against the previous snapshot (Step 3d added in commit f110f88), so
     just-deleted messages are captured every cycle.
  4. Prunes old snapshots per the retention policy: keep every snapshot
     younger than 4 h; one per hour from 4 h..24 h; one per day older
     than 24 h up to 30 days; older are deleted.

Stdout is line-buffered with a "[daemon HH:MM:SS]" prefix so launchd's log
remains greppable. SIGTERM exits cleanly between cycles.
"""
from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from . import redact as redact_lib


_running = True


_SAFE_ERROR_REASONS = {
    "Permission denied",
    "No such file or directory",
    "Is a directory",
    "Operation not permitted",
}


def _safe_backup_reason(stderr: str) -> str | None:
    """Extract a known rsync reason while discarding every filename and tail."""
    for line in stderr.splitlines():
        for reason in _SAFE_ERROR_REASONS:
            marker = f"failed: {reason}"
            if not line.endswith(marker) and marker not in line:
                continue
            remainder = line.split(marker, 1)[1]
            if not remainder:
                return f"rsync reason: {reason}"
            if remainder.startswith(" (") and remainder.endswith(")"):
                code = remainder[2:-1]
                if code.isdigit():
                    return f"rsync reason: {reason} ({code})"
    return None


def _safe_diagnostic(line: str) -> str | None:
    """Return an allowlisted error reason, never its untrusted path or tail."""
    text = line.strip()
    if text.startswith("ERROR: "):
        text = text[len("ERROR: "):]
    if text in {
        "Invalid device key",
        "Incorrect passcode",
        "truncated v2 envelope",
        ".tempkeyEncrypted not found",
    }:
        return text
    prefix = "Cannot read --device-key file"
    if text.startswith(prefix + " "):
        for safe_reason in _SAFE_ERROR_REASONS:
            marker = f": {safe_reason}"
            if marker not in text:
                continue
            remainder = text.split(marker, 1)[1]
            if not remainder or remainder[0] in ";,":
                return f"{prefix}: {safe_reason}"
            if remainder.startswith(" ("):
                code = remainder[2:].split(")", 1)[0]
                if code.isdigit():
                    return f"{prefix}: {safe_reason} ({code})"
    if text.startswith(prefix + ": "):
        reason = text[len(prefix) + 2:]
        for safe_reason in _SAFE_ERROR_REASONS:
            if reason.startswith(safe_reason):
                remainder = reason[len(safe_reason):]
                if not remainder or remainder.startswith(";"):
                    return f"{prefix}: {safe_reason}"
                if remainder.startswith(" ("):
                    code = remainder[2:].split(")", 1)[0]
                    if code.isdigit():
                        return f"{prefix}: {safe_reason} ({code})"
    return None


def _log(msg: str, redact: bool = False) -> None:
    if redact:
        # The daemon's log outlives the terminal, so a path in it is masked in full.
        msg = redact_lib.location(redact_lib.path(msg))
    print(f"[daemon {datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def _handle_sigterm(signum, frame) -> None:  # pragma: no cover — signal handler
    global _running
    _log(f"received signal {signum}; will exit after current cycle")
    _running = False


def _find_latest_backup(root: Path) -> Path | None:
    """Return the most recent `tg_<timestamp>/` snapshot under `root`.

    The daemon writes flat snapshots (root/tg_TS/), not the nested
    tg_TS/tg_TS/ pattern that `./tg-viewer backup` produces — we pass a
    stable `root` and let tg-backup.sh create one tg_TS/ inside.
    """
    candidates: list[tuple[float, Path]] = []
    for snap in root.glob("tg_*"):
        if snap.is_dir():
            candidates.append((snap.stat().st_mtime, snap))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    return candidates[0][1]


def _list_snapshots(root: Path) -> list[Path]:
    """All `tg_*/` snapshots under root, sorted newest-first."""
    items: list[tuple[float, Path]] = []
    for snap in root.glob("tg_*"):
        if snap.is_dir():
            items.append((snap.stat().st_mtime, snap))
    items.sort(reverse=True)
    return [p for _, p in items]


def _bucket(age_seconds: float, now_seconds: float) -> tuple[str, int]:
    """Map an age into a (granularity, bucket-id) pair for retention.

    Buckets:
      * `recent`  : age <= 4h           — keep every snapshot (no bucketing).
      * `hourly`  : 4h < age <= 24h     — one per UTC hour wins.
      * `daily`   : 24h < age <= 30d    — one per UTC day wins.
      * `expired` : age > 30d           — discard.

    Returns a stable bucket key so we can dedupe newest-in-bucket.
    """
    if age_seconds <= 4 * 3600:
        return ("recent", 0)  # never collide → never discarded by bucketing
    if age_seconds <= 24 * 3600:
        return ("hourly", int(now_seconds - age_seconds) // 3600)
    if age_seconds <= 30 * 86400:
        return ("daily", int(now_seconds - age_seconds) // 86400)
    return ("expired", 0)


def plan_pruning(snapshots: Iterable[Path], now_seconds: float) -> list[Path]:
    """Return the snapshots that should be deleted per the retention policy.

    `snapshots` should be a list of inner `tg_*/tg_*/` directories. Newest
    snapshot in each bucket survives; the others (and anything in `expired`)
    go to the deletion list. `recent` bucket keeps everything.
    """
    # Stat each snapshot exactly once. A snapshot removed mid-cycle (its
    # stat() raising) is simply skipped rather than aborting the whole plan.
    stamped: list[tuple[float, Path]] = []
    for p in snapshots:
        try:
            stamped.append((p.stat().st_mtime, p))
        except OSError:
            continue
    stamped.sort(key=lambda t: t[0], reverse=True)
    snaps = [p for _, p in stamped]
    mtimes = {p: m for m, p in stamped}

    survivors: set[Path] = set()
    keep_by_bucket: dict[tuple[str, int], Path] = {}
    delete: list[Path] = []

    for s in snaps:
        age = now_seconds - mtimes[s]
        granularity, bucket_id = _bucket(age, now_seconds)
        if granularity == "recent":
            survivors.add(s)
            continue
        if granularity == "expired":
            delete.append(s)
            continue
        key = (granularity, bucket_id)
        existing = keep_by_bucket.get(key)
        if existing is None:
            keep_by_bucket[key] = s
        else:
            # `existing` is newer (snaps is desc-sorted); discard this older one.
            delete.append(s)

    survivors.update(keep_by_bucket.values())
    return [s for s in snaps if s not in survivors]


def _delete_snapshot(snapshot: Path) -> None:
    """Delete one tg_TS/ snapshot.

    Hardlinks (from --link-dest) mean the underlying inode is reference-
    counted across snapshots — removing one snapshot only frees the bytes
    if it was the last reference. APFS handles the bookkeeping.
    """
    shutil.rmtree(snapshot, ignore_errors=True)


def _run_backup_with_link_dest(
    backup_script: Path, dest_root: Path, link_dest: Path | None, redact: bool = False
) -> Path | None:
    """Invoke tg-backup.sh, optionally with --link-dest for hardlink dedup."""
    cmd = [str(backup_script), str(dest_root), "--batch"]
    if link_dest is not None:
        cmd += ["--link-dest", str(link_dest)]
    # tg-backup.sh prints the new backup path on its own log line; we
    # rediscover it from the filesystem rather than parsing stdout.
    before = {p.name for p in dest_root.glob("tg_*") if p.is_dir()}
    # Capture output rather than inheriting our stdout/stderr (which would
    # produce an unbounded, untagged log). Surface stderr only on failure.
    # The backup script redacts through TG_REDACT in its environment, and it
    # must not inherit a redaction setting from whoever started the daemon.
    proc = subprocess.run(
        cmd, check=False, capture_output=True, text=True,
        env={**os.environ, "TG_REDACT": "1" if redact else "0"})
    if proc.returncode not in (0, 23, 24):  # 23/24 are rsync-partial codes, fine
        _log(f"backup failed (rc={proc.returncode})")
        # Never parse arbitrary stderr beyond its allowlisted reason, because
        # rsync's quoted filenames can contain spaces and private names.
        if proc.stderr:
            if redact:
                reason = _safe_backup_reason(proc.stderr)
                if reason is not None:
                    _log(reason)
                else:
                    _log("backup failure details withheld by --redact")
            else:
                _log(f"backup stderr: {proc.stderr.strip()}")
        return None
    after = {p.name for p in dest_root.glob("tg_*") if p.is_dir()}
    new_dirs = after - before
    if not new_dirs:
        _log("backup didn't create a new directory — odd, skipping cycle")
        return None
    return dest_root / sorted(new_dirs)[-1]


def _run_decrypt_and_parse(
    repo_root: Path, backup_dir: Path, extra_args: list[str] | None = None, redact: bool = False
) -> bool:
    """Pipe the new snapshot through decryptor + parser. Returns success.

    With `redact`, the tools run with their output captured and each line is
    masked before it is written to the daemon log: the tools mask only the
    snapshot and account names, not the directories above them. A path the
    tool already masked as `<path>/...` keeps its tail, because the free-form
    mask would hide the account and the envelope names the log is read for.
    """
    apps_dir = repo_root / "apps"
    module = "tool.tg_appstore_decrypt"
    cmd = [sys.executable, "-m", module, str(backup_dir), *(extra_args or []), "--parse-postbox"]
    if redact:
        # The mask helpers read a module flag, so this step masks on its own.
        redact_lib.set_enabled(True)
        proc = subprocess.Popen(
            cmd,
            cwd=str(apps_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        for line in proc.stdout:
            diagnostic = _safe_diagnostic(line)
            if diagnostic is not None:
                _log(diagnostic)
        proc.wait()
    else:
        proc = subprocess.run(cmd, cwd=str(apps_dir), check=False)
    if proc.returncode != 0:
        _log(f"{module} failed (rc={proc.returncode})")
        return False
    return True


def daemon_loop(
    repo_root: Path,
    dest_root: Path,
    interval_seconds: int = 300,
    max_cycles: int | None = None,
    extra_args: list[str] | None = None,
    redact: bool = False,
) -> None:
    """Periodic backup → decrypt → parse → prune cycle.

    Set `max_cycles` for tests; None means run until SIGTERM.
    """
    signal.signal(signal.SIGTERM, _handle_sigterm)
    signal.signal(signal.SIGINT, _handle_sigterm)

    if redact:
        redact_lib.set_enabled(True)
    backup_script = repo_root / "apps" / "tool" / "tg-backup.sh"
    try:
        dest_root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        reason = exc.strerror if exc.strerror in _SAFE_ERROR_REASONS else "creation failed"
        _log(f"cannot create the snapshot directory ({reason}), exiting")
        raise SystemExit(1) from None
    _log(
        f"starting daemon: repo={'<path>' if redact else repo_root}, "
        f"dest={'<path>' if redact else dest_root}, interval={interval_seconds}s"
    )

    cycle = 0
    # The exit check lives at the top of the loop (not mid-cycle) so that a
    # SIGTERM arriving during backup/decrypt/parse still lets the current
    # cycle finish its prune step before we break. Otherwise snapshots would
    # accumulate unpruned across every shutdown→restart.
    while True:
        if not _running:
            break
        cycle += 1
        if max_cycles is not None and cycle > max_cycles:
            break

        prev = _find_latest_backup(dest_root)
        prev_name = 'none' if prev is None else ('<backup>' if redact else prev.name)
        _log(f"cycle #{cycle}: prev={prev_name}")
        new_backup = _run_backup_with_link_dest(backup_script, dest_root, prev, redact=redact)
        if new_backup is not None:
            _log(f"snapshot {new_backup.name} decrypts into parsed_data", redact=redact)
            _run_decrypt_and_parse(repo_root, new_backup, extra_args, redact=redact)

            # Pruning — runs even if SIGTERM cleared _running mid-cycle, since
            # the exit check is at the top of the next iteration.
            to_prune = plan_pruning(_list_snapshots(dest_root), time.time())
            if to_prune:
                _log(f"pruning {len(to_prune)} stale snapshot(s)")
                for snap in to_prune:
                    _delete_snapshot(snap)

        if not _running:
            break

        # Sleep in 1-second slices so SIGTERM exits quickly.
        for _ in range(interval_seconds):
            if not _running:
                break
            time.sleep(1)

    _log("clean exit")


def main() -> None:  # pragma: no cover — entrypoint
    parser = argparse.ArgumentParser(description="tg-viewer periodic backup daemon")
    parser.add_argument("--dest", required=True, help="Snapshot root directory")
    parser.add_argument("--repo", default=".", help="Path to tg-viewer repo root")
    parser.add_argument("--interval", type=int, default=300, help="Seconds between cycles")
    parser.add_argument("--once", action="store_true", help="Run one cycle and exit")
    parser.add_argument("--device-key", help="Device key for .tempkeyEncrypted.v2 snapshots, only as file:PATH (hex is refused)")
    parser.add_argument("--redact", action="store_true", help="Mask paths and ids in the output of the backup, decrypt and parse steps")
    password = parser.add_mutually_exclusive_group()
    password.add_argument("--password", help="Refused: use --password-file")
    password.add_argument("--password-file", metavar="PATH", help="Read the exact UTF-8 passcode from PATH")
    parser.allow_abbrev = False
    # argparse quotes every unknown argument in its error message, which may
    # be an option value that holds a secret. Unknown tokens are refused by name.
    known_options = {"--dest", "--repo", "--interval", "--once", "--device-key", "--redact",
                     "--password", "--password-file", "-h", "--help"}
    unknown = [a for a in sys.argv[1:] if a.startswith("-") and a.split("=", 1)[0] not in known_options]
    if unknown:
        parser.exit(2, "tg_daemon: unrecognized option(s): {}. "
                       "The key goes in only as file:PATH and the passcode as --password-file PATH.\n".format(
                           ", ".join(a.split("=", 1)[0] for a in unknown)))
    args = parser.parse_args()

    if args.device_key and not args.device_key.startswith("file:"):
        parser.error("--device-key must be file:PATH: the daemon shows its arguments in the process list")
    if args.password is not None:
        parser.error("--password is not accepted: the daemon shows its arguments in the process list; use --password-file")

    extra_args: list[str] = []
    if args.redact:
        extra_args.append("--redact")
    if args.device_key:
        # The tools run with apps/ as their working directory, so a key file
        # path has to be absolute before it is handed over.
        extra_args += ["--device-key", _absolute_key_reference(args.device_key)]
    if args.password is not None:
        extra_args += ["--password", args.password]
    if args.password_file is not None:
        extra_args += ["--password-file", str(Path(args.password_file).expanduser().resolve())]

    daemon_loop(
        repo_root=Path(args.repo).resolve(),
        dest_root=Path(args.dest).resolve(),
        interval_seconds=args.interval,
        max_cycles=1 if args.once else None,
        extra_args=extra_args,
        redact=args.redact,
    )


def _absolute_key_reference(value: str) -> str:
    if value.startswith("file:"):
        return f"file:{Path(value[5:]).expanduser().resolve()}"
    return value


if __name__ == "__main__":
    main()
