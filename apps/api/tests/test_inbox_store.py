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
