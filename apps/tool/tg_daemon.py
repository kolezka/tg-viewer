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
from .capture_cli import CaptureArgumentParser, RefuseInlinePassword, resolve_cli_path


_running = True


_SAFE_ERROR_REASONS = {
    "Permission denied",
    "No such file or directory",
    "Is a directory",
    "Operation not permitted",
}
_SAFE_CHILD_DIAGNOSTICS = {
    "Keychain item not found": "Keychain item not found",
    "Keychain interaction is not allowed": "Keychain interaction is not allowed",
    "v2 envelope does not belong to this device key": "v2 envelope does not belong to this device key",
    "Keychain item is not hex text": "Keychain item is not a valid key",
    "Keychain item is not a 32-byte hex key": "Keychain item is not a valid key",
    "Incorrect passcode": "Incorrect passcode",
    "No account-* directories found": "No account directories found",
    "No accounts completed both decrypt and parse": "No accounts completed both decrypt and parse",
    "Some accounts did not complete both decrypt and parse": "Some accounts did not complete both decrypt and parse",
    "storage_db_parser: skipping storage catalog": "Skipping storage catalog",
    "storage_db_parser: skipping cache-storage catalog": "Skipping cache-storage catalog",
}


def _safe_backup_reason(stderr: str) -> str | None:
    """Extract a known rsync reason while discarding every filename and tail."""
    for line in stderr.splitlines():
        for reason in _SAFE_ERROR_REASONS:
            marker = f"failed: {reason}"
            if not line.endswith(marker) and marker not in line:
                continue
            remainder = line.split(marker, 1)[1]
            if not remainder or remainder.startswith(" ("):
                return f"rsync reason: {reason}"
    return None


def _safe_diagnostic(line: str) -> str | None:
    """Return a fixed child failure reason without echoing untrusted fields."""
    text = line.strip()
    has_error_prefix = text.startswith("ERROR: ")
    has_warning_prefix = text.startswith("WARNING: ")
    if has_error_prefix or has_warning_prefix:
        text = text.split(": ", 1)[1]
    for phrase, diagnostic in _SAFE_CHILD_DIAGNOSTICS.items():
        if text == phrase and (has_error_prefix or has_warning_prefix or not line.strip().startswith(("ERROR:", "WARNING:"))):
            return diagnostic
        if text.startswith(phrase + " ("):
            return diagnostic
        if text.startswith(".tempkeyEncrypted.v2 needs the device key: ") and phrase in text:
            return diagnostic
    if text.startswith("v2 envelope authentication failed ("):
        return "v2 envelope authentication failed"
    if text.startswith("ERROR: ") or text.startswith("WARNING: "):
        return None
    if (
        has_error_prefix
        and text.startswith(".tempkeyEncrypted.v2 needs the device key: Keychain approval timed out after ")
        and text.endswith(" seconds.")
    ):
        return "Keychain approval timed out"
    if has_error_prefix and "is a truncated v2 envelope:" in text:
        return "truncated v2 envelope"
    if has_error_prefix and text.startswith("Cannot read --password-file ") and ": Permission denied" in text:
        return "Cannot read --password-file file: Permission denied"
    if has_error_prefix and text == ".tempkeyEncrypted.v2 not found":
        return ".tempkeyEncrypted.v2 not found"
    if not has_error_prefix and not has_warning_prefix and text.startswith("No account-*") and " directories found" in text:
        return "No account directories found"
    prefix = "Cannot read --device-key file"
    if text.startswith(prefix + " ") or text.startswith(prefix + ": "):
        for safe_reason in _SAFE_ERROR_REASONS:
            if f": {safe_reason}" in text:
                return f"{prefix}: {safe_reason}"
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
    """Run the paired decrypt-and-parse child, returning success.

    Redacted mode captures output and emits only fixed allowlisted diagnostics;
    arbitrary child lines and path tails never reach the daemon log.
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
    pair_failed = False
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
            _log(f"processing snapshot {new_backup.name}", redact=redact)
            pair_failed = not _run_decrypt_and_parse(repo_root, new_backup, extra_args, redact=redact)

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

    if max_cycles == 1 and pair_failed:
        raise SystemExit(1)
    _log("clean exit")


def main() -> None:  # pragma: no cover — entrypoint
    parser = CaptureArgumentParser(prog="tool.tg_daemon", description="tg-viewer periodic backup daemon",
                                   allow_abbrev=False)
    parser.add_argument("--dest", required=True, help="Snapshot root directory")
    parser.add_argument("--repo", default=".", help="Path to tg-viewer repo root")
    parser.add_argument("--interval", type=int, default=300, help="Seconds between cycles")
    parser.add_argument("--once", action="store_true", help="Run one cycle and exit")
    parser.add_argument("--device-key", help="Device key for .tempkeyEncrypted.v2 snapshots, only as file:PATH (hex is refused)")
    parser.add_argument("--redact", action="store_true", help="Mask paths and ids in the output of the backup, decrypt and parse steps")
    parser.add_argument("--password", nargs="?", action=RefuseInlinePassword, help="Refused: use --password-file")
    parser.add_argument("--password-file", metavar="PATH", help="Read the exact UTF-8 passcode from PATH")
    args = parser.parse_args()

    if args.device_key and not args.device_key.startswith("file:"):
        parser.refuse("--device-key must be file:PATH: the daemon shows its arguments in the process list")

    extra_args: list[str] = []
    if args.redact:
        extra_args.append("--redact")
    if args.device_key:
        # The tools run with apps/ as their working directory, so a key file
        # path has to be absolute before it is handed over.
        key_path = resolve_cli_path(parser, "--device-key", args.device_key[5:], expand_user=True)
        extra_args += ["--device-key", f"file:{key_path}"]
    if args.password_file is not None:
        password_path = resolve_cli_path(parser, "--password-file", args.password_file, expand_user=True)
        extra_args += ["--password-file", str(password_path)]

    daemon_loop(
        repo_root=resolve_cli_path(parser, "--repo", args.repo),
        dest_root=resolve_cli_path(parser, "--dest", args.dest),
        interval_seconds=args.interval,
        max_cycles=1 if args.once else None,
        extra_args=extra_args,
        redact=args.redact,
    )


if __name__ == "__main__":
    main()
