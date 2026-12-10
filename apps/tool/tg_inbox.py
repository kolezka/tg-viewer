#!/usr/bin/env python3
"""tg_inbox.py: archive incoming one-to-one messages the moment Telegram writes them.

See docs/inbox.md. Each pass clones the live db + WAL (never opening the
originals), reads unseen t7 rows through the DM filter, and stores them in a
plain SQLite archive that outlives the messages themselves.
"""
from __future__ import annotations

import contextlib
import io
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from tg_core.inbox_reader import keys_present, load_peers, read_dm_rows
from tg_core.inbox_store import get_cursor, mark_gone, recent_keys, set_cursor, upsert_rows
from tool.inbox_clone import DB_NAME, clone_pair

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
