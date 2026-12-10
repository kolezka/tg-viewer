#!/usr/bin/env python3
"""tg_inbox.py: archive incoming one-to-one messages the moment Telegram writes them.

See docs/inbox.md. Each pass clones the live db + WAL (never opening the
originals), reads unseen t7 rows through the DM filter, and stores them in a
plain SQLite archive that outlives the messages themselves.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import os
import shutil
import signal
import sqlite3
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

from tg_core.inbox_reader import (
    InboxReaderError,
    direction,
    keys_present,
    load_peers,
    own_peer_ids,
    peer_kind,
    read_dm_rows,
)
from tg_core.inbox_store import (
    InboxStoreError,
    get_cursor,
    mark_gone,
    open_store,
    recent_keys,
    set_cursor,
    upsert_rows,
)
from tg_core.postbox.messages import parse_message_key
from tool.inbox_clone import DB_NAME, CloneError, clone_pair
from tool.inbox_media import backfill_media, capture_file, link_pending, prune_unlinked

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

    with contextlib.redirect_stdout(io.StringIO()):
        conn = open_database(str(path), key, salt)
    conn.execute("PRAGMA query_only = 1")
    return conn


def run_pass(ctx: AccountCtx, store, staging: Path, *, now: Callable[[], float] = time.time,
             wal_event_at: float | None = None, gone_window_s: int = 7 * 86400) -> PassResult:
    started = time.perf_counter()
    clone_dir, verified = clone_pair(ctx.db_dir, staging)
    try:
        conn = _open_clone(clone_dir / DB_NAME, ctx.key, ctx.salt)
        try:
            cursor = get_cursor(store, ctx.account)
            after = None if cursor is None else max(0, cursor - RESCAN_MARGIN)
            rows, max_rowid = read_dm_rows(conn, ctx.account, after, load_peers(conn), ctx.own_ids)
            seen_at = now()
            new_keys = upsert_rows(store, rows, seen_at=seen_at, wal_event_at=wal_event_at, source="db")
            gone = 0
            if verified:
                if max_rowid is not None:
                    set_cursor(store, ctx.account, max_rowid)
                recent = recent_keys(store, ctx.account, since=seen_at - gone_window_s)
                missing = set(recent) - keys_present(conn, recent)
                gone = mark_gone(store, ctx.account, missing, at=seen_at)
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
    and an idle tick runs a safety pass in case FSEvents dropped an event."""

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


def start_backfill(ctx: AccountCtx, store, staging: Path) -> None:
    """On first run, start live capture at the current top of t7 and queue the
    history below it, so a new message never waits behind the import."""
    if get_cursor(store, ctx.account) is not None:
        return
    top = _with_clone(ctx, staging, lambda conn, _v: conn.execute("SELECT max(rowid) FROM t7").fetchone()[0]) or 0
    set_cursor(store, _bf(ctx.account, "hi"), top)
    set_cursor(store, _bf(ctx.account, "pos"), 0)
    set_cursor(store, ctx.account, top)
    _log(f"account={ctx.account} history import queued: {top} rows")


def backfill_chunk(ctx: AccountCtx, store, staging: Path, size: int = BACKFILL_CHUNK) -> bool:
    """Import one slice of history. Returns True while more remains."""
    pos, hi = get_cursor(store, _bf(ctx.account, "pos")), get_cursor(store, _bf(ctx.account, "hi"))
    if pos is None or hi is None or pos >= hi:
        return False
    end = min(pos + size, hi)

    def work(conn, _verified):
        rows, _ = read_dm_rows(conn, ctx.account, pos, load_peers(conn), ctx.own_ids, until_rowid=end)
        upsert_rows(store, rows, seen_at=time.time(), wal_event_at=None, source="db")
        return len(rows)

    kept = _with_clone(ctx, staging, work)
    set_cursor(store, _bf(ctx.account, "pos"), end)
    _log(f"account={ctx.account} history {end}/{hi} (+{kept})")
    return end < hi


def decrypt_key(appstore_dir: Path) -> tuple[bytes, bytes]:
    from tool.tg_appstore_decrypt import decrypt_tempkey

    path = Path(appstore_dir) / ".tempkeyEncrypted"
    if not path.is_file():
        raise InboxError(f"key file not found: {path}")
    with contextlib.redirect_stdout(io.StringIO()):
        return decrypt_tempkey(str(path))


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


def _prepare_dirs(inbox: Path) -> tuple[Path, Path]:
    inbox.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(inbox, 0o700)
    objects, staging = inbox / "objects", inbox / "staging"
    objects.mkdir(mode=0o700, exist_ok=True)
    staging.mkdir(mode=0o700, exist_ok=True)
    for leftover in staging.iterdir():
        shutil.rmtree(leftover, ignore_errors=True)
    return objects, staging


def _media_dir(ctx: AccountCtx) -> Path:
    return ctx.db_dir.parent / "media"


def run_once(ctxs: list[AccountCtx], inbox: Path) -> None:
    objects, staging = _prepare_dirs(inbox)
    store = open_store(inbox / "inbox.sqlite")
    try:
        for ctx in ctxs:
            start_backfill(ctx, store, staging)
            if _media_dir(ctx).is_dir():
                backfill_media(store, objects, _media_dir(ctx), time.time())
            while backfill_chunk(ctx, store, staging):
                pass
            run_pass(ctx, store, staging)
            link_pending(store, ctx.account)
    finally:
        store.close()


def run_service(ctxs: list[AccountCtx], inbox: Path, extra_media_dirs: list[Path],
                stop: threading.Event, tick_s: float = 2.0) -> None:
    from watchdog.events import FileSystemEventHandler
    from watchdog.observers import Observer

    objects, staging = _prepare_dirs(inbox)
    open_store(inbox / "inbox.sqlite").close()  # fail before starting threads
    errors: list[BaseException] = []
    schedulers: dict[str, PassScheduler] = {}
    local = threading.local()

    def thread_store():
        if getattr(local, "store", None) is None:
            local.store = open_store(inbox / "inbox.sqlite")
        return local.store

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

    def backfill_steps(ctx: AccountCtx):
        store = thread_store()
        if _media_dir(ctx).is_dir():
            yield lambda: backfill_media(store, objects, _media_dir(ctx), time.time())
        state = {"more": True}

        def step():
            state["more"] = backfill_chunk(ctx, store, staging / ctx.account)
        while state["more"]:
            yield step

    def worker(ctx: AccountCtx):
        try:
            start_backfill(ctx, thread_store(), staging / ctx.account)
            schedulers[ctx.account].run_forever(stop, tick_s)
        except BaseException as exc:  # surfaced by the main thread, which exits non-zero
            errors.append(exc)
            stop.set()

    class DbHandler(FileSystemEventHandler):
        def __init__(self, sched: PassScheduler):
            self.sched = sched

        def on_any_event(self, event):
            if not event.is_directory and Path(event.src_path).name.startswith(DB_NAME):
                self.sched.request(time.time())

    class MediaHandler(FileSystemEventHandler):
        def __init__(self, accounts: list[str]):
            self.accounts = accounts

        def _capture(self, path: str):
            try:
                store = thread_store()
                if capture_file(store, objects, Path(path), time.time()):
                    for account in self.accounts:
                        link_pending(store, account)
            except BaseException as exc:
                errors.append(exc)
                stop.set()

        def on_created(self, event):
            if not event.is_directory:
                self._capture(event.src_path)

        def on_modified(self, event):
            if not event.is_directory:
                self._capture(event.src_path)

        def on_moved(self, event):
            if not event.is_directory:
                self._capture(getattr(event, "dest_path", "") or event.src_path)

    observer = Observer()
    all_accounts = [c.account for c in ctxs]
    for ctx in ctxs:
        schedulers[ctx.account] = PassScheduler(make_pass(ctx), backfill_steps(ctx))
        observer.schedule(DbHandler(schedulers[ctx.account]), str(ctx.db_dir), recursive=False)
        if _media_dir(ctx).is_dir():
            observer.schedule(MediaHandler([ctx.account]), str(_media_dir(ctx)), recursive=True)
    for d in extra_media_dirs:
        if d.is_dir():
            observer.schedule(MediaHandler(all_accounts), str(d), recursive=True)
    observer.start()
    threads = [threading.Thread(target=worker, args=(c,), name=f"inbox-{c.account}", daemon=True) for c in ctxs]
    for t in threads:
        t.start()
    _log(f"capturing {len(ctxs)} account(s) into {inbox}")
    try:
        while not stop.wait(0.5):
            pass
    finally:
        for s in schedulers.values():
            s.request(None)
        observer.stop()
        observer.join(timeout=2.0)
        for t in threads:
            t.join(timeout=5.0)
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
    appstore = Path(args.appstore).expanduser()
    inbox = Path(args.inbox).expanduser().resolve()
    try:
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
