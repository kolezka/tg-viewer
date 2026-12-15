#!/usr/bin/env python3
"""tg_inbox.py: archive incoming one-to-one messages the moment Telegram writes them.

See docs/inbox.md. Each pass clones the live db + WAL (never opening the
originals), reads unseen t7 rows through the DM filter, and stores them in a
plain SQLite archive that outlives the messages themselves.
"""
from __future__ import annotations

import argparse
import fcntl
import os
import shutil
import signal
import sqlite3
import sys
import tempfile
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

from tg_core.inbox_reader import (
    InboxReaderError,
    decode_row,
    direction,
    load_peers,
    own_peer_ids,
    peer_kind,
    read_dm_rows,
    values_for_keys,
)
from tg_core.inbox_store import (
    InboxStoreError,
    get_cursor,
    mark_gone,
    open_store,
    recent_keys,
    set_cursor,
    stored_values,
    upsert_rows,
)
from tg_core.postbox.messages import parse_message_key
from tool.inbox_clone import DB_NAME, WAL_NAME, CloneError, clone_pair
from tool.inbox_media import backfill_media, capture_file, leftover_temp_files, link_pending, prune_unlinked

DEFAULT_APPSTORE = "~/Library/Group Containers/6N38VWS5BX.ru.keepcoder.Telegram/appstore"
DEFAULT_SANDBOX_TMP = "~/Library/Containers/ru.keepcoder.Telegram/Data/tmp"
BACKFILL_CHUNK = 20000
PRUNE_EVERY_S = 3600

# SQLite reuses the max rowid after that row is deleted, so a strict
# "rowid > cursor" scan would miss a message that arrives right after a delete.
RESCAN_MARGIN = 1000


def _log(msg: str) -> None:
    print(f"[inbox {datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


@dataclass
class AccountCtx:
    account: str
    db_dir: Path
    key: bytes = field(repr=False)
    salt: bytes = field(repr=False)
    own_ids: set[int] = field(default_factory=set)


@dataclass
class PassResult:
    verified: bool
    new_keys: list[bytes]
    gone: int
    max_rowid: int | None
    elapsed_ms: float


def _open_clone(path: Path, key: bytes, salt: bytes):
    from tool.tg_appstore_decrypt import open_database

    conn = open_database(str(path), key, salt, verbose=False)
    conn.execute("PRAGMA query_only = 1")
    return conn


def run_pass(ctx: AccountCtx, store, staging: Path, *, now: Callable[[], float] = time.time,
             wal_event_at: float | None = None, gone_window_s: int = 7 * 86400) -> PassResult:
    started = time.perf_counter()
    # Rows first stored after this instant may be newer than our clone (another
    # process or thread caught them), so they are not judged by this snapshot.
    snapshot_at = now()
    clone_dir, verified = clone_pair(ctx.db_dir, staging)
    try:
        conn = _open_clone(clone_dir / DB_NAME, ctx.key, ctx.salt)
        try:
            cursor = get_cursor(store, ctx.account)
            after = None if cursor is None else max(0, cursor - RESCAN_MARGIN)
            peers = load_peers(conn)
            rows, max_rowid = read_dm_rows(conn, ctx.account, after, peers, ctx.own_ids)
            seen_at = now()
            new_keys = upsert_rows(store, rows, seen_at=seen_at, wal_event_at=wal_event_at,
                                   source="db", update_existing=verified)
            gone = 0
            if verified:
                if max_rowid is not None:
                    set_cursor(store, ctx.account, max_rowid)
                recent = recent_keys(store, ctx.account, since=seen_at - gone_window_s, before=snapshot_at)
                current = values_for_keys(conn, recent)
                gone = mark_gone(store, ctx.account, set(recent) - set(current), at=seen_at)
                # Edits to rows older than the rescan margin only show up here.
                stored = stored_values(store, ctx.account, list(current))
                edited = [r for k, value in current.items() if stored.get(k) != value
                          and (r := decode_row(ctx.account, k, value, peers, ctx.own_ids)) is not None]
                if edited:
                    upsert_rows(store, edited, seen_at=seen_at, wal_event_at=wal_event_at, source="db")
        finally:
            conn.close()
    finally:
        shutil.rmtree(clone_dir, ignore_errors=True)
    elapsed_ms = (time.perf_counter() - started) * 1000
    lag = f" lag={(seen_at - wal_event_at) * 1000:.0f}ms" if wal_event_at and new_keys else ""
    _log(f"account={ctx.account} new={len(new_keys)} gone={gone} verified={verified} "
         f"elapsed={elapsed_ms:.0f}ms{lag}")
    return PassResult(verified, new_keys, gone, max_rowid, elapsed_ms)


class InboxError(Exception):
    pass


class PassScheduler:
    """Run at most one pass at a time; any number of requests during a pass
    collapse into one follow-up. Live requests run before the next backfill step,
    and an idle tick runs a safety pass in case the trigger missed a write."""

    def __init__(self, pass_fn: Callable[[float | None], None],
                 backfill: Iterable[Callable[[], object]] | None = None) -> None:
        self._pass_fn = pass_fn
        self._backfill = iter(backfill or ())
        self._cond = threading.Condition()
        self._pending = False
        self._event_at: float | None = None

    def request(self, event_at: float | None) -> None:
        with self._cond:
            if not self._pending:
                self._pending = True
                self._event_at = event_at
            self._cond.notify()

    def run_forever(self, stop: threading.Event, tick_s: float = 2.0) -> None:
        backfill_done = False
        while not stop.is_set():
            with self._cond:
                if not self._pending and backfill_done:
                    self._cond.wait(tick_s)
                if stop.is_set():
                    return
                if self._pending:
                    self._pending = False
                    job, event_at = "pass", self._event_at
                elif not backfill_done:
                    job, event_at = "backfill", None
                else:
                    job, event_at = "pass", None
            if job == "pass":
                self._pass_fn(event_at)
                continue
            try:
                step = next(self._backfill)
            except StopIteration:
                backfill_done = True
                continue
            step()


def _with_clone(ctx: AccountCtx, staging: Path, fn):
    clone_dir, verified = clone_pair(ctx.db_dir, staging)
    try:
        conn = _open_clone(clone_dir / DB_NAME, ctx.key, ctx.salt)
        try:
            return fn(conn, verified)
        finally:
            conn.close()
    finally:
        shutil.rmtree(clone_dir, ignore_errors=True)


def _bf(account: str, part: str) -> str:
    return f"{account}#backfill_{part}"


def start_backfill(ctx: AccountCtx, store, staging: Path) -> bool:
    """On first run, start live capture at the current top of t7 and queue the
    history below it, so a new message never waits behind the import.
    Returns False (nothing recorded) when the clone could not be verified."""
    if get_cursor(store, ctx.account) is not None:
        return True
    top, verified = _with_clone(
        ctx, staging, lambda conn, v: (conn.execute("SELECT max(rowid) FROM t7").fetchone()[0] or 0, v))
    if not verified:
        return False
    set_cursor(store, _bf(ctx.account, "hi"), top)
    set_cursor(store, _bf(ctx.account, "pos"), 0)
    set_cursor(store, ctx.account, top)
    _log(f"account={ctx.account} history import queued: {top} rows")
    return True


def backfill_chunk(ctx: AccountCtx, store, staging: Path, size: int = BACKFILL_CHUNK) -> bool:
    """Import one slice of history. Returns True while more remains; an
    unverified clone keeps what it read but leaves the slice to be redone."""
    pos, hi = get_cursor(store, _bf(ctx.account, "pos")), get_cursor(store, _bf(ctx.account, "hi"))
    if pos is None or hi is None or pos >= hi:
        return False
    end = min(pos + size, hi)

    def work(conn, verified):
        rows, _ = read_dm_rows(conn, ctx.account, pos, load_peers(conn), ctx.own_ids, until_rowid=end)
        upsert_rows(store, rows, seen_at=time.time(), wal_event_at=None, source="db",
                    update_existing=verified)
        return len(rows), verified

    kept, verified = _with_clone(ctx, staging, work)
    if not verified:
        return True
    set_cursor(store, _bf(ctx.account, "pos"), end)
    _log(f"account={ctx.account} history {end}/{hi} (+{kept})")
    return end < hi


def acquire_lock(inbox: Path):
    """One capture process per archive: two writers can judge each other's
    fresh rows against an older snapshot."""
    handle = open(Path(inbox) / ".capture.lock", "a+")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        raise InboxError(f"another capture process is already writing {inbox}") from None
    return handle


def decrypt_key(appstore_dir: Path) -> tuple[bytes, bytes]:
    from tool.tg_appstore_decrypt import decrypt_tempkey

    if os.path.lexists(Path(appstore_dir) / '.tempkeyEncrypted.v2'):
        raise InboxError('v2 key envelopes are not supported by Inbox; refusing legacy fallback')
    path = Path(appstore_dir) / ".tempkeyEncrypted"
    if not path.is_file():
        raise InboxError(f"key file not found: {path}")
    return decrypt_tempkey(str(path), verbose=False)


def discover_accounts(appstore_dir: Path) -> list[Path]:
    if not Path(appstore_dir).is_dir():
        raise InboxError(f"Telegram container not found or not readable: {appstore_dir}")
    accounts = sorted(p for p in Path(appstore_dir).glob("account-*") if (p / "postbox" / "db" / DB_NAME).is_file())
    if not accounts:
        raise InboxError(f"no account-*/postbox/db/{DB_NAME} under {appstore_dir}")
    return accounts


def build_contexts(appstore_dir: Path) -> list[AccountCtx]:
    key, salt = decrypt_key(appstore_dir)
    return [
        AccountCtx(acc.name.removeprefix("account-"), acc / "postbox" / "db", key, salt,
                   own_peer_ids(appstore_dir, acc))
        for acc in discover_accounts(appstore_dir)
    ]


@contextmanager
def _archive_workspace(inbox: Path):
    try:
        inbox.mkdir(mode=0o700, parents=True)
        new = True
    except FileExistsError:
        new = False
    if inbox.is_symlink() or not inbox.is_dir():
        raise InboxError('not an inbox directory')
    db = inbox / 'inbox.sqlite'
    lockfile = inbox / '.capture.lock'
    objects, staging = inbox / 'objects', inbox / 'staging'
    for path in (lockfile, db, *(inbox / ('inbox.sqlite' + s) for s in ('-wal', '-shm', '-journal'))):
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise InboxError('invalid archive file')
    for directory in (objects, staging):
        if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
            raise InboxError('invalid archive directory')
    if not new and not (db.is_file() or lockfile.is_file()):
        raise InboxError('not an inbox archive; choose a new directory')
    with acquire_lock(inbox):
        if not new and not db.is_file():
            raise InboxError('not an inbox archive; database missing')
        with closing(open_store(db)) as store:
            os.chmod(inbox, 0o700)
            objects.mkdir(mode=0o700, exist_ok=True)
            staging.mkdir(mode=0o700, exist_ok=True)
            if leftover_temp_files(objects):
                _log('Unfinished object copies found; preserving them for manual inspection.')
            # Never sweep a caller-supplied directory or a previous writer's files.
            with tempfile.TemporaryDirectory(dir=staging, prefix='run-') as scratch:
                yield store, objects, Path(scratch)


def _media_dir(ctx: AccountCtx) -> Path:
    return ctx.db_dir.parent / "media"


def _start_when_verified(ctx: AccountCtx, store, staging: Path, stop: threading.Event | None = None,
                         attempts: int = 120) -> None:
    for _ in range(attempts):
        if start_backfill(ctx, store, staging):
            return
        if stop is not None and stop.wait(0.5):
            return
        if stop is None:
            time.sleep(0.5)
    raise InboxError(f"account={ctx.account}: no consistent db/WAL snapshot after {attempts} attempts")


def run_once(ctxs: list[AccountCtx], inbox: Path) -> None:
    with _archive_workspace(inbox) as (store, objects, staging):
        for ctx in ctxs:
            _start_when_verified(ctx, store, staging)
            if _media_dir(ctx).is_dir():
                backfill_media(store, objects, _media_dir(ctx), time.time(), account=ctx.account)
            while backfill_chunk(ctx, store, staging):
                pass
            run_pass(ctx, store, staging)
            link_pending(store, ctx.account)


DB_POLL_S = 0.025


def _db_stamp(db_dir: Path) -> tuple:
    out = []
    for name in (DB_NAME, WAL_NAME):
        try:
            st = os.stat(Path(db_dir) / name)
            out.append((st.st_ino, st.st_size, st.st_mtime_ns))
        except FileNotFoundError:
            out.append(None)
    return tuple(out)


def start_db_trigger(db_dir: Path, sched, stop: threading.Event, poll_s: float = DB_POLL_S):
    """Wake `sched` on every write to the account's db/WAL. Returns a handle with stop().

    Polls stat() instead of FSEvents: Telegram keeps its database open, and
    macOS reports no FSEvents for writes to an open WAL until it is closed
    (seen locally and on the CI runner). A stat costs ~10 us."""
    halt = threading.Event()

    def loop():
        prev = _db_stamp(db_dir)
        while not (halt.is_set() or stop.is_set()):
            halt.wait(poll_s)
            cur = _db_stamp(db_dir)
            if cur != prev:
                prev = cur
                sched.request(time.time())

    t = threading.Thread(target=loop, name=f"inbox-trigger-{Path(db_dir).parent.parent.name}", daemon=True)
    t.start()

    class Handle:
        def stop(self):
            halt.set()
            t.join(timeout=2.0)
    return Handle()


def run_service(ctxs: list[AccountCtx], inbox: Path, extra_media_dirs: list[Path],
                stop: threading.Event, tick_s: float = 2.0) -> None:
    with _archive_workspace(inbox) as (_, objects, staging):
        _run_locked_service(ctxs, inbox, extra_media_dirs, stop, tick_s, objects, staging)


def _run_locked_service(ctxs, inbox, extra_media_dirs, stop, tick_s, objects, staging):
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer

    errors: list[BaseException] = []
    schedulers: dict[str, PassScheduler] = {}
    triggers: list = []
    local = threading.local()

    def thread_store():
        if getattr(local, "store", None) is None:
            local.store = open_store(inbox / "inbox.sqlite")
        return local.store

    def fail(exc: BaseException) -> None:  # surfaced by the main thread, which exits non-zero
        errors.append(exc)
        stop.set()

    def make_pass(ctx: AccountCtx):
        last_prune = [0.0]

        def pass_fn(event_at):
            store = thread_store()
            run_pass(ctx, store, staging / ctx.account, wal_event_at=event_at)
            link_pending(store, ctx.account)
            if event_at is None and time.time() - last_prune[0] > PRUNE_EVERY_S:
                last_prune[0] = time.time()
                prune_unlinked(store, objects, time.time())
        return pass_fn

    def history_steps(ctx: AccountCtx):
        state = {"more": True}

        def step():
            state["more"] = backfill_chunk(ctx, thread_store(), staging / ctx.account)
        while state["more"]:
            yield step

    def worker(ctx: AccountCtx):
        try:
            _start_when_verified(ctx, thread_store(), staging / ctx.account, stop)
            schedulers[ctx.account].run_forever(stop, tick_s)
        except BaseException as exc:
            fail(exc)

    def media_backfill():
        # Its own thread: a large cache must never delay a live message pass.
        try:
            store = thread_store()
            for ctx in ctxs:
                if stop.is_set():
                    return
                if _media_dir(ctx).is_dir():
                    backfill_media(store, objects, _media_dir(ctx), time.time(), account=ctx.account)
                link_pending(store, ctx.account)
        except BaseException as exc:
            fail(exc)

    class MediaHandler(FileSystemEventHandler):
        def __init__(self, account: str | None):
            self.account = account

        def _capture(self, path: str):
            try:
                store = thread_store()
                obj = capture_file(store, objects, Path(path), time.time(), account=self.account)
                if obj and self.account is not None:
                    link_pending(store, self.account)
            except BaseException as exc:
                fail(exc)

        def on_created(self, event):
            if not event.is_directory:
                self._capture(event.src_path)

        def on_modified(self, event):
            if not event.is_directory:
                self._capture(event.src_path)

        def on_moved(self, event):
            if not event.is_directory:
                self._capture(getattr(event, "dest_path", "") or event.src_path)

    # Two observers, two dispatch threads: copying a large video must not hold
    # back the WAL event that wakes a message pass.
    media_observer = Observer()
    for ctx in ctxs:
        schedulers[ctx.account] = PassScheduler(make_pass(ctx), history_steps(ctx))
        triggers.append(start_db_trigger(ctx.db_dir, schedulers[ctx.account], stop))
        if _media_dir(ctx).is_dir():
            media_observer.schedule(MediaHandler(ctx.account), str(_media_dir(ctx)), recursive=True)
    for d in extra_media_dirs:
        if d.is_dir():
            media_observer.schedule(MediaHandler(None), str(d), recursive=True)
    media_observer.start()
    threads = [threading.Thread(target=worker, args=(c,), name=f"inbox-{c.account}", daemon=True) for c in ctxs]
    threads.append(threading.Thread(target=media_backfill, name="inbox-media-backfill", daemon=True))
    for t in threads:
        t.start()
    _log(f"capturing {len(ctxs)} account(s) into {inbox}")
    try:
        while not stop.wait(0.5):
            pass
    finally:
        for s in schedulers.values():
            s.request(None)
        for trig in triggers:
            trig.stop()
        media_observer.stop()
        media_observer.join()
        for t in threads:
            t.join()
    if errors:
        raise errors[0]


def _iso(ts: int | None) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat() if ts else "?"


def probe(appstore_dir: Path, limit: int = 20, scan: int = 2000) -> int:
    """Print what capture would keep and drop, for the owner to check against the app."""
    key, salt = decrypt_key(appstore_dir)
    for acc in discover_accounts(appstore_dir):
        print(f"== {acc.name}")
        try:
            own = own_peer_ids(appstore_dir, acc)
            print(f"own peer ids: {sorted(own)}")
        except InboxReaderError as exc:
            own = set()
            print(f"own peer ids: UNKNOWN ({exc}); capture will refuse to start")
        ctx = AccountCtx(acc.name.removeprefix("account-"), acc / "postbox" / "db", key, salt, own)
        with tempfile.TemporaryDirectory(dir=Path(appstore_dir).parent if os.access(Path(appstore_dir).parent, os.W_OK) else None) as tmp:
            def work(conn, verified):
                peers = load_peers(conn)
                kept, dropped = [], []
                for rowid, k, value in conn.execute(
                        "SELECT rowid, key, value FROM t7 ORDER BY rowid DESC LIMIT ?", (scan,)):
                    info = parse_message_key(bytes(k))
                    pid = info.get("peer_id") or 0
                    kind, d = peer_kind(pid, peers, own), direction(bytes(value))
                    rows, _ = read_dm_rows(conn, ctx.account, rowid - 1, peers, own, until_rowid=rowid)
                    text = rows[0].text if rows else _preview(bytes(value))
                    line = f"  rowid={rowid} peer={pid} kind={kind} dir={d} at={_iso(info.get('timestamp'))} {text[:40]!r}"
                    (kept if rows else dropped).append(line)
                print(f"clone verified: {verified}")
                print(f"-- last {limit} kept")
                print("\n".join(kept[:limit]) or "  (none)")
                print(f"-- last {limit} dropped")
                print("\n".join(dropped[:limit]) or "  (none)")
            _with_clone(ctx, Path(tmp), work)
    return 0


def _preview(value: bytes) -> str:
    from tg_core.postbox.messages import extract_text_from_message

    return extract_text_from_message(value) or ""


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Archive incoming one-to-one Telegram messages")
    parser.add_argument("--inbox", default="./dm_inbox", help="archive directory (default ./dm_inbox)")
    parser.add_argument("--appstore", default=DEFAULT_APPSTORE, help="Telegram appstore container dir")
    parser.add_argument("--sandbox-tmp", default=DEFAULT_SANDBOX_TMP, help="extra media dir to watch")
    parser.add_argument("--probe", action="store_true", help="print what would be kept and dropped, write nothing")
    parser.add_argument("--once", action="store_true", help="run one capture pass and exit")
    args = parser.parse_args(argv)
    if os.environ.get('TG_REDACT') == '1' or os.environ.get('TG_ACCOUNT_RAW'):
        parser.error('redaction and account selection are not supported by Inbox')
    appstore = Path(args.appstore).expanduser()
    inbox = Path(args.inbox).expanduser().absolute()
    try:
        if inbox.is_symlink():
            raise InboxError('refusing archive directory symlink')
        inbox = inbox.resolve()
        # tg_* trees are snapshots that the daemon prunes and `clean` deletes.
        if any(part.startswith("tg_") for part in inbox.parts):
            raise InboxError(f"refusing archive inside a tg_* snapshot tree: {inbox}")
        discover_accounts(appstore)
        if args.probe:
            sys.exit(probe(appstore))
        ctxs = build_contexts(appstore)
        if args.once:
            run_once(ctxs, inbox)
            return
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
        run_service(ctxs, inbox, [Path(args.sandbox_tmp).expanduser()], stop)
    except (InboxError, InboxReaderError, InboxStoreError, CloneError, sqlite3.Error,
            ValueError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr, flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
