"""History backfill from an explicitly supplied, conversation-scoped page source."""

import time

from .archive_store import apply_page


def sync_history(db, account, peer, fetch, *, source, clock=time.time):
    if not all(isinstance(value, str) and value for value in (account, peer, source)):
        raise ValueError('account, peer and source must be nonempty strings')
    saved = db.execute('SELECT cursor FROM history WHERE account=? AND peer=?', (account, peer)).fetchone()
    if saved is not None and saved[0] is None:
        return
    cursor = saved[0] if saved else None
    seen = set()
    while True:
        seen.add(cursor)
        rows, following = fetch(account, peer, cursor)
        if following is not None and (not isinstance(following, str) or not following or following in seen):
            raise ValueError('invalid or repeated history cursor')
        apply_page(db, account, peer, cursor, following, rows, source=source, observed_at=int(clock()))
        if following is None:
            return
        cursor = following
