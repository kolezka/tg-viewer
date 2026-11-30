"""SQLite storage for explicitly selected archive history. No client session I/O."""

import os
import sqlite3
from pathlib import Path


_APPLICATION_ID = 0x54474152
_VERSION = 2


def create_archive(path: Path) -> sqlite3.Connection:
    """Create a private archive; never initialize an existing database in place."""
    os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    db = sqlite3.connect(path)
    try:
        db.executescript(f'''
            BEGIN IMMEDIATE;
            PRAGMA application_id={_APPLICATION_ID};
            PRAGMA user_version={_VERSION};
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
            COMMIT;
        ''')
        return db
    except BaseException:
        db.close()
        raise


def check_archive_version(db):
    if (db.execute('PRAGMA application_id').fetchone()[0] != _APPLICATION_ID or
            db.execute('PRAGMA user_version').fetchone()[0] != _VERSION):
        raise ValueError('unsupported archive database')


def _write_observations(db, account, peer, rows, source, observed_at):
    def validated_rows():
        for msg_id, text in rows:
            if type(msg_id) is not int or not isinstance(text, str):
                raise ValueError('invalid message row')
            yield account, peer, msg_id, text, source, observed_at

    db.executemany('''INSERT INTO messages VALUES (?,?,?,?,?,?)
        ON CONFLICT(account,peer,message_id) DO UPDATE SET text=excluded.text,
            source=excluded.source, observed_at=excluded.observed_at
        WHERE messages.text != excluded.text''', validated_rows())


def apply_page(db, account, peer, expected, next_cursor, rows, *, source, observed_at):
    """A history row with a NULL cursor means complete; no row means not started."""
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
        _write_observations(db, account, peer, rows, source, observed_at)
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
