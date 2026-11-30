"""SQLite storage for explicitly selected archive history. No client session I/O."""

import os
import sqlite3
from pathlib import Path


_APPLICATION_ID = 0x54474152
_VERSION = 1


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
            CREATE TABLE history(account TEXT NOT NULL, peer TEXT NOT NULL, cursor TEXT,
                PRIMARY KEY(account,peer));
            COMMIT;
        ''')
        return db
    except BaseException:
        db.close()
        raise


def apply_page(db, account, peer, expected, next_cursor, rows, *, source, observed_at):
    """A history row with a NULL cursor means complete; no row means not started."""
    if db.in_transaction:
        raise ValueError('page requires a dedicated transaction')
    if not account or not peer or not source or (expected is not None and expected == next_cursor):
        raise ValueError('invalid scope, source or cursor')
    db.execute('BEGIN IMMEDIATE')
    try:
        if (db.execute('PRAGMA application_id').fetchone()[0] != _APPLICATION_ID or
                db.execute('PRAGMA user_version').fetchone()[0] != _VERSION):
            raise ValueError('unsupported archive database')
        current = db.execute('SELECT cursor FROM history WHERE account=? AND peer=?', (account, peer)).fetchone()
        if (current is None and expected is not None) or (current is not None and (current[0] is None or current[0] != expected)):
            raise ValueError('stale page cursor')
        db.executemany('INSERT INTO messages VALUES (?,?,?,?,?,?) ON CONFLICT(account,peer,message_id) DO NOTHING',
                       ((account, peer, msg_id, text, source, observed_at) for msg_id, text in rows))
        db.execute('INSERT INTO history VALUES (?,?,?) ON CONFLICT(account,peer) DO UPDATE SET cursor=excluded.cursor',
                   (account, peer, next_cursor))
        db.commit()
    except BaseException:
        db.rollback()
        raise
