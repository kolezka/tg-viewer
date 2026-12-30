"""DM inbox archive store."""
from __future__ import annotations

import os
import sqlite3
import stat

import pytest

from tg_core.inbox_store import (
    InboxRow,
    InboxStoreError,
    get_cursor,
    mark_gone,
    open_store,
    recent_keys,
    set_cursor,
    upsert_rows,
)


def _row(key: bytes, text: str = "hi", value: bytes = b"v1") -> InboxRow:
    return InboxRow(
        account="acc", key=key, peer_id=258, peer_name="Noe", secret=False,
        direction="incoming", timestamp=1700000000, text=text, media_refs=[],
        raw_value=value,
    )


def test_create_sets_mode_0600_and_ids(tmp_path):
    p = tmp_path / "inbox.sqlite"
    db = open_store(p)
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert db.execute("PRAGMA application_id").fetchone()[0] == 0x54474958
    db.close()
    open_store(p).close()  # reopening a valid store works


def test_foreign_sqlite_rejected(tmp_path):
    p = tmp_path / "inbox.sqlite"
    other = sqlite3.connect(p)
    other.execute("PRAGMA application_id=7")
    other.execute("CREATE TABLE x(a)")
    other.commit()
    other.close()
    with pytest.raises(InboxStoreError):
        open_store(p)


def test_garbage_file_rejected(tmp_path):
    p = tmp_path / "inbox.sqlite"
    p.write_bytes(os.urandom(4096))
    with pytest.raises(InboxStoreError):
        open_store(p)


def test_upsert_idempotent(tmp_path):
    db = open_store(tmp_path / "inbox.sqlite")
    assert upsert_rows(db, [_row(b"k1")], seen_at=1.0, wal_event_at=None, source="db") == [b"k1"]
    assert upsert_rows(db, [_row(b"k1")], seen_at=2.0, wal_event_at=None, source="db") == []
    assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM revisions").fetchone()[0] == 0
    assert db.execute("SELECT last_seen_at FROM messages").fetchone()[0] == 2.0


def test_edit_keeps_revision(tmp_path):
    db = open_store(tmp_path / "inbox.sqlite")
    upsert_rows(db, [_row(b"k1", "old", b"v1"), _row(b"a"), _row(b"b"), _row(b"c")],
                seen_at=1.0, wal_event_at=None, source="db")
    new = upsert_rows(db, [_row(b"k1", "new", b"v2"), _row(b"a"), _row(b"b"), _row(b"c")],
                      seen_at=2.0, wal_event_at=None, source="db")
    assert new == []
    revs = db.execute("SELECT text, raw_value FROM revisions").fetchall()
    assert revs == [("old", b"v1")]
    assert db.execute("SELECT text FROM messages WHERE key=?", (b"k1",)).fetchone()[0] == "new"


def test_mark_gone_and_recent_keys(tmp_path):
    db = open_store(tmp_path / "inbox.sqlite")
    upsert_rows(db, [_row(b"k1"), _row(b"k2")], seen_at=100.0, wal_event_at=99.5, source="db")
    assert sorted(recent_keys(db, "acc", since=50.0)) == [b"k1", b"k2"]
    assert mark_gone(db, "acc", [b"k1"], at=200.0) == 1
    assert recent_keys(db, "acc", since=50.0) == [b"k2"]
    assert db.execute("SELECT gone_at, wal_event_at FROM messages WHERE key=?", (b"k1",)).fetchone() == (200.0, 99.5)


def test_cursor_roundtrip(tmp_path):
    db = open_store(tmp_path / "inbox.sqlite")
    assert get_cursor(db, "acc") is None
    set_cursor(db, "acc", 42)
    set_cursor(db, "acc", 43)
    assert get_cursor(db, "acc") == 43


def test_reseen_row_clears_gone(tmp_path):
    db = open_store(tmp_path / "inbox.sqlite")
    upsert_rows(db, [_row(b"k1")], seen_at=1.0, wal_event_at=None, source="db")
    mark_gone(db, "acc", [b"k1"], at=2.0)
    upsert_rows(db, [_row(b"k1")], seen_at=3.0, wal_event_at=None, source="db")
    assert db.execute("SELECT gone_at FROM messages").fetchone()[0] is None


def test_recent_keys_before_excludes_newer(tmp_path):
    db = open_store(tmp_path / "inbox.sqlite")
    upsert_rows(db, [_row(b"old")], seen_at=10.0, wal_event_at=None, source="db")
    upsert_rows(db, [_row(b"new")], seen_at=20.0, wal_event_at=None, source="db")
    assert recent_keys(db, "acc", since=0.0, before=15.0) == [b"old"]


def test_failed_schema_creation_leaves_no_half_archive(tmp_path, monkeypatch):
    from tg_core import inbox_store

    # Fail halfway: an archive with messages but no links table must not survive.
    monkeypatch.setattr(inbox_store, "_SCHEMA",
                        inbox_store._SCHEMA.replace("CREATE TABLE links", "CREATE TABLE broken(;\nCREATE TABLE links"))
    p = tmp_path / "inbox.sqlite"
    with pytest.raises(sqlite3.Error):
        open_store(p)
    monkeypatch.undo()
    db = open_store(p)  # a clean retry builds the full schema
    assert db.execute("SELECT count(*) FROM links").fetchone()[0] == 0


def test_missing_table_rejected(tmp_path):
    p = tmp_path / "inbox.sqlite"
    db = open_store(p)
    db.execute("DROP TABLE links")
    db.commit()
    db.close()
    with pytest.raises(InboxStoreError):
        open_store(p)


# The schema shipped as version 1, kept verbatim to build legacy fixtures.
_V1_SCHEMA = """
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
    sha256 TEXT PRIMARY KEY, size INTEGER NOT NULL, first_seen_at REAL NOT NULL);
CREATE TABLE observations(
    sha256 TEXT NOT NULL, name TEXT NOT NULL, path TEXT NOT NULL, file_id INTEGER,
    kind TEXT NOT NULL, seen_at REAL NOT NULL, PRIMARY KEY(sha256, name));
CREATE INDEX observations_file_id ON observations(file_id);
CREATE TABLE links(
    account TEXT NOT NULL, key BLOB NOT NULL, file_id INTEGER NOT NULL,
    sha256 TEXT NOT NULL, name TEXT NOT NULL, complete INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'full', PRIMARY KEY(account, key, file_id));
CREATE INDEX links_sha ON links(sha256);
"""
_FID = 5809961205153930870
_SHA = "ab" * 32


def _v1_archive(p, drop_table=None):
    db = sqlite3.connect(p)
    db.executescript(f"PRAGMA application_id={0x54474958}; PRAGMA user_version=1;" + _V1_SCHEMA)
    if drop_table:
        db.execute(f"DROP TABLE {drop_table}")
    refs = f'[{{"file_id": {_FID}, "dc_id": 4}}]'
    db.execute("INSERT INTO messages VALUES ('acc',?,258,NULL,1,'incoming',1700000000,'',?,?,'db',1,1,NULL,NULL)",
               (b"k1", refs, b"v"))
    db.execute("INSERT INTO objects VALUES (?,?,?)", (_SHA, 4, 0.0))
    db.execute("INSERT INTO observations VALUES (?,?,?,?,?,?)",
               (_SHA, f"secret-file-{_FID}-4", "/shared/tmp/x", _FID, "full", 0.0))
    db.execute("INSERT INTO links VALUES ('acc',?,?,?,?,1,'full')", (b"k1", _FID, _SHA, f"secret-file-{_FID}-4"))
    db.commit()
    db.close()


def test_readonly_reader_rejects_unmigrated_v1(tmp_path):
    # Before any writer migrates it, a v1 archive's links must not be served.
    from tg_core.inbox_store import open_store_readonly

    p = tmp_path / "inbox.sqlite"
    _v1_archive(p)
    with pytest.raises(InboxStoreError, match="needs upgrade"):
        open_store_readonly(p)
    db = sqlite3.connect(p)  # the reader left it untouched
    assert db.execute("PRAGMA user_version").fetchone()[0] == 1
    assert db.execute("SELECT count(*) FROM links").fetchone()[0] == 1
    db.close()


def test_v1_migration_quarantines_links_and_unattributes_observations(tmp_path):
    from tg_core.inbox_store import open_store_readonly
    from tool.inbox_media import link_pending, prune_unlinked

    p = tmp_path / "inbox.sqlite"
    _v1_archive(p)
    objects = tmp_path / "objects"
    objects.mkdir()
    (objects / _SHA).write_bytes(b"data")
    db = open_store(p)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 2
    assert db.execute("SELECT count(*) FROM links").fetchone()[0] == 0
    assert db.execute("SELECT account, key, sha256 FROM legacy_links").fetchall() == [("acc", b"k1", _SHA)]
    assert db.execute("SELECT account FROM observations").fetchall() == [(None,)]
    assert db.execute("SELECT last_seen_at FROM objects").fetchone()[0] == 0.0
    assert link_pending(db, "acc") == 0  # legacy evidence never relinks
    assert prune_unlinked(db, objects, now=10**9) == 0  # quarantined bytes are kept
    assert (objects / _SHA).exists()
    db.close()
    ro = open_store_readonly(p)
    assert ro.execute("SELECT count(*) FROM links").fetchone()[0] == 0
    ro.close()
    open_store(p).close()  # reopening a migrated archive is a no-op


def test_v1_archive_missing_table_not_migrated(tmp_path):
    p = tmp_path / "inbox.sqlite"
    _v1_archive(p, drop_table="cursors")
    with pytest.raises(InboxStoreError, match="incomplete"):
        open_store(p)
    db = sqlite3.connect(p)
    assert db.execute("PRAGMA user_version").fetchone()[0] == 1
    db.close()


def test_v2_archive_missing_account_column_rejected(tmp_path):
    p = tmp_path / "inbox.sqlite"
    open_store(p).close()
    db = sqlite3.connect(p)
    db.execute("DROP INDEX observations_identity")
    db.execute("DROP INDEX observations_file_id")
    db.execute("ALTER TABLE observations DROP COLUMN account")
    db.commit()
    db.close()
    with pytest.raises(InboxStoreError, match="observations.account missing"):
        open_store(p)


def test_unknown_future_version_rejected(tmp_path):
    p = tmp_path / "inbox.sqlite"
    open_store(p).close()
    db = sqlite3.connect(p)
    db.execute("PRAGMA user_version=3")
    db.close()
    with pytest.raises(InboxStoreError, match="not an inbox archive"):
        open_store(p)
