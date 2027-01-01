"""History backfill from an explicitly supplied, conversation-scoped page source."""

import threading
import time

from .archive_store import apply_page, apply_synthetic_updates, check_archive_version


def sync_history(db, account, peer, fetch, *, source, clock=time.time):
    """fetch returns (rows, next_cursor) or (rows, next_cursor, meta) for a v3 archive."""
    if not all(isinstance(value, str) and value for value in (account, peer, source)):
        raise ValueError('account, peer and source must be nonempty strings')
    saved = db.execute('SELECT cursor FROM history WHERE account=? AND peer=?', (account, peer)).fetchone()
    if saved is not None and saved[0] is None:
        return
    cursor = saved[0] if saved else None
    seen = set()
    while True:
        seen.add(cursor)
        reply = fetch(account, peer, cursor)
        rows, following = reply[0], reply[1]
        meta = reply[2] if len(reply) > 2 else None
        if following is not None and (not isinstance(following, str) or not following or following in seen):
            raise ValueError('invalid or repeated history cursor')
        apply_page(db, account, peer, cursor, following, rows, source=source, observed_at=int(clock()), meta=meta)
        if following is None:
            return
        cursor = following


def poll_synthetic_updates(db, account, peer, fetch, *, source, interval, stop):
    """Poll supplied in-memory fixtures in the foreground until the event is set."""
    if type(interval) not in (int, float) or not 0 < interval <= threading.TIMEOUT_MAX:
        raise ValueError('interval must be positive and within the platform wait limit')
    if not all(isinstance(v, str) and v.strip() for v in (account, peer, source)):
        raise ValueError('invalid synthetic poll scope or source')
    if not all(callable(getattr(stop, method, None)) for method in ('is_set', 'wait')):
        raise ValueError('a stoppable wait event is required')
    if db.in_transaction:
        raise ValueError('polling requires an idle connection')
    check_archive_version(db)
    scope = (account, peer)
    history = db.execute('SELECT cursor FROM history WHERE account=? AND peer=?', scope).fetchone()
    if history is None or history[0] is not None:
        raise ValueError('completed backfill required')
    cursor = 0
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='synthetic_update_checkpoints'").fetchone():
        saved = db.execute('SELECT cursor FROM synthetic_update_checkpoints WHERE account=? AND peer=?', scope).fetchone()
        if saved is not None:
            cursor = saved[0]

    while not stop.is_set():
        if db.in_transaction:
            raise ValueError('polling requires an idle connection')
        reply = fetch(account, peer, cursor)
        if stop.is_set():
            return
        if reply is not None:
            following, rows, observed_at = reply
            if type(rows) not in (list, tuple):
                raise ValueError('polling requires materialized fixture rows')
            apply_synthetic_updates(db, account, peer, cursor, following, rows, source=source, observed_at=observed_at)
            cursor = following
        if stop.wait(interval):
            return
