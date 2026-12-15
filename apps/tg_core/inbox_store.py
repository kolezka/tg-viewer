"""Plain-SQLite archive of captured incoming direct messages.

The archive is the only permanent copy, so open_store refuses anything that is
not one of ours instead of initializing over it.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Literal

APPLICATION_ID = 0x54474958
VERSION = 2

# observations.account is the account whose media folder held the file; NULL
# means unknown (a shared folder, or a v1 row), and such a row never links.
_OBSERVATIONS = """
CREATE TABLE observations(
    sha256 TEXT NOT NULL, name TEXT NOT NULL, path TEXT NOT NULL, file_id INTEGER,
    kind TEXT NOT NULL, seen_at REAL NOT NULL,
    account TEXT CHECK(account IS NULL OR account <> ''));
CREATE UNIQUE INDEX observations_identity ON observations(sha256, name, coalesce(account, ''));
CREATE INDEX observations_file_id ON observations(account, file_id);
"""
# v1 links were made without account provenance. They are kept here so their
# bytes survive, but the API reads only `links`, so they authorize nothing.
_LEGACY_LINKS = """
CREATE TABLE legacy_links(
    account TEXT NOT NULL, key BLOB NOT NULL, file_id INTEGER NOT NULL,
    sha256 TEXT NOT NULL, name TEXT NOT NULL, complete INTEGER NOT NULL,
    kind TEXT NOT NULL, quarantined_at REAL NOT NULL);
CREATE INDEX legacy_links_sha ON legacy_links(sha256);
"""

_SCHEMA = """
CREATE TABLE messages(
    account TEXT NOT NULL, key BLOB NOT NULL, peer_id INTEGER NOT NULL,
    peer_name TEXT, secret INTEGER NOT NULL, direction TEXT NOT NULL,
    timestamp INTEGER, text TEXT NOT NULL, media_refs_json TEXT NOT NULL,
    raw_value BLOB NOT NULL, source TEXT NOT NULL,
    first_seen_at REAL NOT NULL, last_seen_at REAL NOT NULL,
    wal_event_at REAL, gone_at REAL,
    PRIMARY KEY(account, key));
CREATE INDEX messages_peer ON messages(account, peer_id, timestamp);
CREATE TABLE revisions(
    id INTEGER PRIMARY KEY, account TEXT NOT NULL, key BLOB NOT NULL,
    raw_value BLOB NOT NULL, text TEXT NOT NULL, replaced_at REAL NOT NULL);
CREATE TABLE cursors(account TEXT PRIMARY KEY, rowid INTEGER NOT NULL);
CREATE TABLE objects(
    sha256 TEXT PRIMARY KEY, size INTEGER NOT NULL, first_seen_at REAL NOT NULL,
    last_seen_at REAL);
CREATE TABLE links(
    account TEXT NOT NULL, key BLOB NOT NULL, file_id INTEGER NOT NULL,
    sha256 TEXT NOT NULL, name TEXT NOT NULL, complete INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'full', PRIMARY KEY(account, key, file_id));
CREATE INDEX links_sha ON links(sha256);
""" + _OBSERVATIONS + _LEGACY_LINKS
_V1_TABLES = {"messages", "revisions", "cursors", "objects", "observations", "links"}
_TABLES = _V1_TABLES | {"legacy_links"}
_REQUIRED_COLUMNS = {"observations": "account", "objects": "last_seen_at"}


class InboxStoreError(Exception):
    pass


@dataclass(frozen=True)
class InboxRow:
    account: str
    key: bytes
    peer_id: int
    peer_name: str | None
    secret: bool
    direction: Literal["incoming", "unknown"]
    timestamp: int | None
    text: str
    media_refs: list[dict] = field(default_factory=list)
    raw_value: bytes = b""


@contextmanager
def immediate(db):
    """A write transaction that takes the lock up front, so a read-then-write
    decision cannot interleave with another connection's write."""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield db
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")


def _identity(db, path: Path) -> tuple[int, int, set[str]]:
    try:
        app_id = db.execute("PRAGMA application_id").fetchone()[0]
        version = db.execute("PRAGMA user_version").fetchone()[0]
        tables = {n for (n,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    except sqlite3.DatabaseError as exc:
        raise InboxStoreError(f"inbox archive unreadable: {path}: {exc}") from exc
    if app_id != APPLICATION_ID or version not in (1, VERSION):
        raise InboxStoreError(f"not an inbox archive (application_id={app_id}, version={version}): {path}")
    expected = _V1_TABLES if version == 1 else _TABLES
    if not expected <= tables:
        raise InboxStoreError(f"inbox archive incomplete, missing {sorted(expected - tables)}: {path}")
    return app_id, version, tables


def _check(db, path: Path) -> None:
    _, version, _ = _identity(db, path)
    if version != VERSION:
        raise InboxStoreError(
            f"inbox archive is version {version}, needs upgrade to {VERSION} "
            f"(open it once with the inbox service): {path}")
    try:
        for table, column in _REQUIRED_COLUMNS.items():
            if column not in {r[1] for r in db.execute(f"PRAGMA table_info({table})")}:
                raise InboxStoreError(f"inbox archive malformed, {table}.{column} missing: {path}")
    except sqlite3.DatabaseError as exc:
        raise InboxStoreError(f"inbox archive unreadable: {path}: {exc}") from exc


def _migrate_v1(db, now: float) -> None:
    """v1 -> v2 in one transaction. v1 observations carry no account, so they
    become unattributed, and v1 links move to legacy_links."""
    with immediate(db):
        if db.execute("PRAGMA user_version").fetchone()[0] != 1:
            return  # another connection migrated first
        db.execute("ALTER TABLE observations RENAME TO observations_v1")
        db.execute("DROP INDEX IF EXISTS observations_file_id")
        for stmt in filter(str.strip, (_OBSERVATIONS + _LEGACY_LINKS).split(";")):
            db.execute(stmt)
        db.execute(
            "INSERT OR IGNORE INTO observations(sha256,name,path,file_id,kind,seen_at,account) "
            "SELECT sha256,name,path,file_id,kind,seen_at,NULL FROM observations_v1")
        db.execute("DROP TABLE observations_v1")
        db.execute("ALTER TABLE objects ADD COLUMN last_seen_at REAL")
        db.execute("UPDATE objects SET last_seen_at=first_seen_at")
        db.execute(
            "INSERT INTO legacy_links(account,key,file_id,sha256,name,complete,kind,quarantined_at) "
            "SELECT account,key,file_id,sha256,name,complete,kind,? FROM links", (now,))
        db.execute("DELETE FROM links")
        db.execute(f"PRAGMA user_version={VERSION}")


def _create(path: Path) -> None:
    os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    db = sqlite3.connect(path, isolation_level=None)
    try:
        # One transaction: a failure (disk full) leaves no half-built archive.
        db.executescript(
            f"BEGIN; PRAGMA application_id={APPLICATION_ID}; PRAGMA user_version={VERSION};"
            + _SCHEMA + "COMMIT;"
        )
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        db.close()
        for suffix in ("", "-wal", "-shm", "-journal"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)
        raise
    db.close()


def open_store(path: Path) -> sqlite3.Connection:
    path = Path(path)
    if not path.exists():
        _create(path)
    db = sqlite3.connect(path)
    try:
        _, version, _ = _identity(db, path)
        db.execute("PRAGMA busy_timeout=5000")
        if version == 1:
            _migrate_v1(db, time.time())
        _check(db, path)
        db.execute("PRAGMA journal_mode=WAL")
    except BaseException:
        db.close()
        raise
    return db


def upsert_rows(db, rows: Iterable[InboxRow], *, seen_at: float,
                wal_event_at: float | None, source: Literal["db", "wal"],
                update_existing: bool = True) -> list[bytes]:
    """Insert unseen rows. With update_existing (verified snapshots only), also
    record edits as revisions and clear a gone mark on a row seen again."""
    inserted: list[bytes] = []
    with db:
        for r in rows:
            old = db.execute(
                "SELECT raw_value, text FROM messages WHERE account=? AND key=?",
                (r.account, r.key),
            ).fetchone()
            if old is None:
                db.execute(
                    "INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)",
                    (r.account, r.key, r.peer_id, r.peer_name, int(r.secret), r.direction,
                     r.timestamp, r.text, json.dumps(r.media_refs), r.raw_value, source,
                     seen_at, seen_at, wal_event_at),
                )
                inserted.append(r.key)
            elif not update_existing:
                continue
            elif old[0] != r.raw_value:
                db.execute(
                    "INSERT INTO revisions(account,key,raw_value,text,replaced_at) VALUES (?,?,?,?,?)",
                    (r.account, r.key, old[0], old[1], seen_at),
                )
                db.execute(
                    "UPDATE messages SET raw_value=?, text=?, media_refs_json=?, last_seen_at=?, "
                    "gone_at=NULL WHERE account=? AND key=?",
                    (r.raw_value, r.text, json.dumps(r.media_refs), seen_at, r.account, r.key),
                )
            else:
                db.execute(
                    "UPDATE messages SET last_seen_at=?, gone_at=NULL WHERE account=? AND key=?",
                    (seen_at, r.account, r.key),
                )
    return inserted


def recent_keys(db, account: str, since: float, before: float | None = None) -> list[bytes]:
    """Captured, not-gone keys first seen in [since, before)."""
    return [k for (k,) in db.execute(
        "SELECT key FROM messages WHERE account=? AND gone_at IS NULL AND first_seen_at>=? "
        "AND (? IS NULL OR first_seen_at < ?)",
        (account, since, before, before),
    )]


def stored_values(db, account: str, keys: list[bytes]) -> dict[bytes, bytes]:
    out: dict[bytes, bytes] = {}
    for i in range(0, len(keys), 500):
        batch = keys[i:i + 500]
        marks = ",".join("?" * len(batch))
        out.update((bytes(k), bytes(v)) for k, v in db.execute(
            f"SELECT key, raw_value FROM messages WHERE account=? AND key IN ({marks})", [account, *batch]))
    return out


def mark_gone(db, account: str, keys: Iterable[bytes], at: float) -> int:
    with db:
        return sum(
            db.execute(
                "UPDATE messages SET gone_at=? WHERE account=? AND key=? AND gone_at IS NULL",
                (at, account, k),
            ).rowcount
            for k in keys
        )


def get_cursor(db, account: str) -> int | None:
    row = db.execute("SELECT rowid FROM cursors WHERE account=?", (account,)).fetchone()
    return row[0] if row else None


def set_cursor(db, account: str, rowid: int) -> None:
    with db:
        db.execute(
            "INSERT INTO cursors VALUES (?,?) ON CONFLICT(account) DO UPDATE SET rowid=excluded.rowid",
            (account, rowid),
        )


def open_store_readonly(path: Path) -> sqlite3.Connection:
    """Open an existing archive for reading only; never creates or migrates it."""
    path = Path(path)
    if not path.is_file():
        raise InboxStoreError(f"inbox archive not found: {path}")
    db = sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)
    try:
        _check(db, path)
    except BaseException:
        db.close()
        raise
    return db
