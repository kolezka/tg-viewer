"""SQLite storage for explicitly selected archive history. No client session I/O.

Version 2 holds messages, prior_observations (earlier text of a changed row,
kept by a trigger) and history (backfill cursors). Version 3 adds side tables
for live account sync: message metadata, deletion marks, unresolved deletions,
observation gaps, peer titles and the listening mark. A v2 file is upgraded in
place by migrate_archive; nothing in the v2 tables changes.
"""

import json
import os
import sqlite3
from pathlib import Path
from typing import NamedTuple


_APPLICATION_ID = 0x54474152
_VERSION = 3
# Versions whose v2 tables readers and the history writers understand.
READABLE_VERSIONS = (2, 3)
_CHANNEL_ID_LIMIT = -10**12  # marked channel ids are -(10**12 + id)
GAP_REASONS = ('offline', 'disconnected', 'reconnect', 'catch_up_failed', 'queue_overflow')

_V2_SCHEMA = '''
    CREATE TABLE messages(account TEXT NOT NULL, peer TEXT NOT NULL,
        message_id INTEGER NOT NULL, text TEXT NOT NULL, source TEXT NOT NULL,
        observed_at INTEGER NOT NULL, PRIMARY KEY(account,peer,message_id));
    CREATE TABLE prior_observations(sequence INTEGER PRIMARY KEY,
        account TEXT NOT NULL, peer TEXT NOT NULL, message_id INTEGER NOT NULL,
        text TEXT NOT NULL, source TEXT NOT NULL, observed_at INTEGER NOT NULL);
    CREATE TRIGGER preserve_observation BEFORE UPDATE OF text ON messages
    WHEN OLD.text != NEW.text BEGIN
        INSERT INTO prior_observations(account,peer,message_id,text,source,observed_at)
        VALUES(OLD.account,OLD.peer,OLD.message_id,OLD.text,OLD.source,OLD.observed_at);
    END;
    CREATE TABLE history(account TEXT NOT NULL, peer TEXT NOT NULL, cursor TEXT,
        PRIMARY KEY(account,peer));
'''

# Added by version 3. Deletion marks never remove the messages row.
_V3_TABLES = '''
    CREATE TABLE message_meta(account TEXT NOT NULL, peer TEXT NOT NULL,
        message_id INTEGER NOT NULL, date INTEGER, outgoing INTEGER, edit_date INTEGER,
        media_type TEXT, media_name TEXT, media_size INTEGER, media_mime TEXT,
        PRIMARY KEY(account,peer,message_id));
    CREATE TABLE message_deletions(account TEXT NOT NULL, peer TEXT NOT NULL,
        message_id INTEGER NOT NULL, observed_at INTEGER NOT NULL, source TEXT NOT NULL,
        resolution TEXT NOT NULL CHECK(resolution IN ('chat_id','message_id_lookup')),
        PRIMARY KEY(account,peer,message_id));
    CREATE TABLE unresolved_deletions(sequence INTEGER PRIMARY KEY, account TEXT NOT NULL,
        message_id INTEGER NOT NULL, reason TEXT NOT NULL CHECK(reason IN ('ambiguous','not_found')),
        candidates TEXT NOT NULL, observed_at INTEGER NOT NULL, source TEXT NOT NULL);
    CREATE TABLE observation_gaps(sequence INTEGER PRIMARY KEY, account TEXT NOT NULL,
        peer TEXT, after_message_id INTEGER, reason TEXT NOT NULL, gap_start INTEGER,
        gap_end INTEGER, observed_at INTEGER NOT NULL);
    CREATE TABLE peers(account TEXT NOT NULL, peer TEXT NOT NULL, title TEXT NOT NULL,
        kind TEXT, PRIMARY KEY(account,peer));
    CREATE TABLE live_sync_state(account TEXT PRIMARY KEY, listening_until INTEGER NOT NULL);
'''

# Additive v3 state. A live message is not evidence that we read everything below it.
_CATCH_UP_TABLE = '''CREATE TABLE IF NOT EXISTS catch_up_progress(
    account TEXT NOT NULL, peer TEXT NOT NULL, after_id INTEGER NOT NULL,
    offset_id INTEGER NOT NULL, top_id INTEGER NOT NULL, PRIMARY KEY(account,peer))'''


def create_archive(path: Path) -> sqlite3.Connection:
    """Create a private archive; never initialize an existing database in place."""
    os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    db = sqlite3.connect(path)
    try:
        db.executescript(f'''
            BEGIN IMMEDIATE;
            PRAGMA application_id={_APPLICATION_ID};
            PRAGMA user_version={_VERSION};
            {_V2_SCHEMA}
            {_V3_TABLES}
            {_CATCH_UP_TABLE};
            COMMIT;
        ''')
        return db
    except BaseException:
        db.close()
        raise


def check_archive_version(db):
    if (db.execute('PRAGMA application_id').fetchone()[0] != _APPLICATION_ID or
            db.execute('PRAGMA user_version').fetchone()[0] not in READABLE_VERSIONS):
        raise ValueError('unsupported archive database')


def migrate_archive(db) -> int:
    """Upgrade v2 or add missing v3 progress state. Returns the version found."""
    if db.in_transaction:
        raise ValueError('migration requires a dedicated transaction')
    db.execute('BEGIN IMMEDIATE')
    try:
        check_archive_version(db)
        found = db.execute('PRAGMA user_version').fetchone()[0]
        if found == 2:
            for statement in _V3_TABLES.split(';'):
                if statement.strip():
                    db.execute(statement)
            db.execute(f'PRAGMA user_version={_VERSION}')
        db.execute(_CATCH_UP_TABLE)
        db.commit()
        return found
    except BaseException:
        db.rollback()
        raise


def _require_live_schema(db):
    if (db.execute('PRAGMA application_id').fetchone()[0] != _APPLICATION_ID or
            db.execute('PRAGMA user_version').fetchone()[0] != _VERSION):
        raise ValueError('live updates need a version 3 archive')


def _write_observations(db, account, peer, rows, source, observed_at, meta=None):
    stale = _write_meta(db, account, peer, meta) if meta else set()

    def validated_rows():
        for msg_id, text in rows:
            if type(msg_id) is not int or not isinstance(text, str):
                raise ValueError('invalid message row')
            if msg_id not in stale:
                yield account, peer, msg_id, text, source, observed_at

    return db.executemany('''INSERT INTO messages VALUES (?,?,?,?,?,?)
        ON CONFLICT(account,peer,message_id) DO UPDATE SET text=excluded.text,
            source=excluded.source, observed_at=excluded.observed_at
        WHERE messages.text != excluded.text''', validated_rows()).rowcount


def apply_page(db, account, peer, expected, next_cursor, rows, *, source, observed_at, meta=None):
    """A history row with a NULL cursor means complete; no row means not started.

    `meta` (v3 only) maps message ids of this page to message_meta fields.
    """
    if db.in_transaction:
        raise ValueError('page requires a dedicated transaction')
    if (not all(isinstance(value, str) and value for value in (account, peer, source))
            or type(observed_at) is not int
            or any(value is not None and (not isinstance(value, str) or not value) for value in (expected, next_cursor))):
        raise ValueError('invalid page metadata')
    if expected is not None and expected == next_cursor:
        raise ValueError('unchanged page cursor')
    db.execute('BEGIN IMMEDIATE')
    try:
        check_archive_version(db)
        current = db.execute('SELECT cursor FROM history WHERE account=? AND peer=?', (account, peer)).fetchone()
        if (current is None and expected is not None) or (current is not None and (current[0] is None or current[0] != expected)):
            raise ValueError('stale page cursor')
        if meta:
            _require_live_schema(db)
        _write_observations(db, account, peer, rows, source, observed_at, meta)
        db.execute('INSERT INTO history VALUES (?,?,?) ON CONFLICT(account,peer) DO UPDATE SET cursor=excluded.cursor',
                   (account, peer, next_cursor))
        db.commit()
    except BaseException:
        db.rollback()
        raise


def apply_synthetic_updates(db, account, peer, expected, next_cursor, rows, *, source, observed_at):
    """Apply one supplied offline fixture batch. Cursor zero means no batch yet."""
    if db.in_transaction:
        raise ValueError('batch requires a dedicated transaction')
    if (not all(isinstance(v, str) and v.strip() for v in (account, peer, source))
            or type(observed_at) is not int or not 0 <= observed_at < 2**63
            or type(expected) is not int or type(next_cursor) is not int
            or not 0 <= expected < next_cursor < 2**63):
        raise ValueError('invalid synthetic batch metadata or cursor')

    db.execute('BEGIN IMMEDIATE')
    try:
        check_archive_version(db)
        history = db.execute('SELECT cursor FROM history WHERE account=? AND peer=?', (account, peer)).fetchone()
        if history is None or history[0] is not None:
            raise ValueError('completed backfill required')
        db.execute('''CREATE TABLE IF NOT EXISTS synthetic_update_checkpoints(
            account TEXT NOT NULL, peer TEXT NOT NULL, cursor INTEGER NOT NULL CHECK(cursor > 0),
            PRIMARY KEY(account,peer))''')
        if expected == 0:
            changed = db.execute('''INSERT INTO synthetic_update_checkpoints(account,peer,cursor) VALUES (?,?,?)
                ON CONFLICT(account,peer) DO NOTHING''', (account, peer, next_cursor))
        else:
            changed = db.execute('''UPDATE synthetic_update_checkpoints SET cursor=?
                WHERE account=? AND peer=? AND cursor=?''', (next_cursor, account, peer, expected))
        if changed.rowcount != 1:
            raise ValueError('stale synthetic update cursor')
        _write_observations(db, account, peer, rows, source, observed_at)
        db.commit()
    except BaseException:
        db.rollback()
        raise


# ── version 3: live account sync ─────────────────────────────────────────────

META_FIELDS = ('date', 'outgoing', 'edit_date', 'media_type', 'media_name', 'media_size', 'media_mime')
_META_INT = {'date', 'outgoing', 'edit_date', 'media_size'}


def _write_meta(db, account, peer, meta):
    # A delayed edit or an unedited original must not undo an observed edit.
    # Reject the corresponding text as well, before the prior-text trigger fires.
    stale = set()
    sql = f'''INSERT INTO message_meta VALUES (?,?,?,{','.join('?' * len(META_FIELDS))})
        ON CONFLICT(account,peer,message_id) DO UPDATE SET
        {', '.join(f'{f}=coalesce(excluded.{f},{f})' for f in META_FIELDS)}
        WHERE message_meta.edit_date IS NULL OR excluded.edit_date >= message_meta.edit_date'''
    for msg_id, fields in meta.items():
        if type(msg_id) is not int or not isinstance(fields, dict) or set(fields) - set(META_FIELDS):
            raise ValueError('invalid message metadata')
        values = []
        for name in META_FIELDS:
            value = fields.get(name)
            if value is not None and (
                    (name in _META_INT and type(value) is not int) or
                    (name not in _META_INT and not isinstance(value, str))):
                raise ValueError('invalid message metadata')
            values.append(value)
        if db.execute(sql, (account, peer, msg_id, *values)).rowcount == 0:
            stale.add(msg_id)
    return stale


def _check_scope(account, source, observed_at):
    if (not all(isinstance(v, str) and v for v in (account, source))
            or type(observed_at) is not int or not 0 <= observed_at < 2**63):
        raise ValueError('invalid live update metadata')


def _live_transaction(db, write):
    if db.in_transaction:
        raise ValueError('live update requires a dedicated transaction')
    db.execute('BEGIN IMMEDIATE')
    try:
        _require_live_schema(db)
        result = write()
        db.commit()
        return result
    except BaseException:
        db.rollback()
        raise


class CatchUpCursor(NamedTuple):
    """Completed lower bound, plus the exclusive offset and high end of an unfinished scan."""
    after_id: int
    offset_id: int = 0
    top_id: int = 0


def catch_up_cursor(db, account, peer, *, history_source):
    row = db.execute('SELECT after_id, offset_id, top_id FROM catch_up_progress WHERE account=? AND peer=?',
                     (account, peer)).fetchone()
    if row:
        return CatchUpCursor(*row)
    # Also repairs archives from before checkpoints: live or partial catch-up rows
    # may sit above a hole. Only the original backfill provides a safe starting id.
    last, = db.execute('SELECT max(message_id) FROM messages WHERE account=? AND peer=? AND source=?',
                       (account, peer, history_source)).fetchone()
    return CatchUpCursor(last or 0)


def apply_live_messages(db, account, peer, rows, *, source, observed_at, meta=None, progress: CatchUpCursor | None = None):
    """New or edited messages from the live stream. A changed text keeps the prior
    version in prior_observations (trigger). Return the number of inserted or changed texts."""
    _check_scope(account, source, observed_at)
    if not isinstance(peer, str) or not peer:
        raise ValueError('invalid live update metadata')

    def write():
        changed = _write_observations(db, account, peer, rows, source, observed_at, meta)
        if progress is not None:
            db.execute('''INSERT INTO catch_up_progress VALUES (?,?,?,?,?)
                ON CONFLICT(account,peer) DO UPDATE SET after_id=excluded.after_id,
                offset_id=excluded.offset_id, top_id=excluded.top_id''', (account, peer, *progress))
        return changed
    return _live_transaction(db, write)


def remember_prior(db, account, peer, msg_id, text, *, source, observed_at):
    """Keep a queued version superseded by a history read without swapping the current text."""
    _check_scope(account, source, observed_at)
    _live_transaction(db, lambda: db.execute('''INSERT INTO prior_observations
        (account,peer,message_id,text,source,observed_at)
        SELECT account,peer,message_id,?,?,? FROM messages AS m
        WHERE account=? AND peer=? AND message_id=? AND text!=?
        AND NOT EXISTS (SELECT 1 FROM prior_observations AS p WHERE p.account=m.account
            AND p.peer=m.peer AND p.message_id=m.message_id AND p.text=?)''',
        (text, source, observed_at, account, peer, msg_id, text, text)))


def mark_deleted(db, account, peer, message_ids, *, source, observed_at, resolution='chat_id'):
    """Record a confirmed deletion. The messages row stays; the first mark wins."""
    _check_scope(account, source, observed_at)
    if not isinstance(peer, str) or not peer or any(type(i) is not int for i in message_ids):
        raise ValueError('invalid deletion')
    _live_transaction(db, lambda: db.executemany(
        'INSERT INTO message_deletions VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING',
        [(account, peer, i, observed_at, source, resolution) for i in message_ids]))


def _is_channel(peer):
    try:
        return int(peer) <= _CHANNEL_ID_LIMIT
    except ValueError:
        return False


def resolve_unscoped_deletions(db, account, message_ids, *, source, observed_at):
    """Deletions Telegram sent without a chat (private chats and basic groups).

    Those chats share one message id sequence per account, so an id held by
    exactly one non-channel chat in the archive identifies it. Zero or several
    candidates are recorded in unresolved_deletions instead of guessed.
    Returns {message_id: peer or None}.
    """
    _check_scope(account, source, observed_at)
    if any(type(i) is not int for i in message_ids):
        raise ValueError('invalid deletion')

    def write():
        resolved = {}
        for msg_id in message_ids:
            peers = sorted(p for (p,) in db.execute(
                'SELECT peer FROM messages WHERE account=? AND message_id=?', (account, msg_id))
                if not _is_channel(p))
            if len(peers) == 1:
                db.execute('INSERT INTO message_deletions VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING',
                           (account, peers[0], msg_id, observed_at, source, 'message_id_lookup'))
                resolved[msg_id] = peers[0]
            else:
                db.execute('INSERT INTO unresolved_deletions(account,message_id,reason,candidates,observed_at,source) '
                           'VALUES (?,?,?,?,?,?)', (account, msg_id, 'ambiguous' if peers else 'not_found',
                                                    json.dumps(peers), observed_at, source))
                resolved[msg_id] = None
        return resolved
    return _live_transaction(db, write)


def record_gap(db, account, reason, *, observed_at, peer=None, after_message_id=None,
               gap_start=None, gap_end=None):
    """Record a window in which updates may have been missed and could not be recovered."""
    if (not isinstance(account, str) or not account or reason not in GAP_REASONS
            or type(observed_at) is not int
            or (peer is not None and (not isinstance(peer, str) or not peer))
            or any(v is not None and type(v) is not int for v in (after_message_id, gap_start, gap_end))):
        raise ValueError('invalid observation gap')
    _live_transaction(db, lambda: db.execute(
        'INSERT INTO observation_gaps(account,peer,after_message_id,reason,gap_start,gap_end,observed_at) '
        'VALUES (?,?,?,?,?,?,?)', (account, peer, after_message_id, reason, gap_start, gap_end, observed_at)))


def upsert_peers(db, account, peers):
    """peers: iterable of (peer, title, kind)."""
    rows = [(account, p, t, k) for p, t, k in peers]
    if not isinstance(account, str) or not account or any(
            not isinstance(p, str) or not p or not isinstance(t, str) or (k is not None and not isinstance(k, str))
            for _, p, t, k in rows):
        raise ValueError('invalid peer row')
    _live_transaction(db, lambda: db.executemany(
        'INSERT INTO peers VALUES (?,?,?,?) ON CONFLICT(account,peer) DO UPDATE SET '
        'title=excluded.title, kind=coalesce(excluded.kind, kind)', rows))


def listening_mark(db, account):
    """Last time (unix s) the live listener was known to be connected, or None."""
    row = db.execute('SELECT listening_until FROM live_sync_state WHERE account=?', (account,)).fetchone()
    return row[0] if row else None


def set_listening_mark(db, account, until):
    if not isinstance(account, str) or not account or type(until) is not int:
        raise ValueError('invalid listening mark')
    _live_transaction(db, lambda: db.execute(
        'INSERT INTO live_sync_state VALUES (?,?) ON CONFLICT(account) DO UPDATE SET '
        'listening_until=excluded.listening_until', (account, until)))


def clear_listening_mark(db, account):
    _live_transaction(db, lambda: db.execute('DELETE FROM live_sync_state WHERE account=?', (account,)))
