"""DM row reader over t2/t7."""
from __future__ import annotations

import json
import sqlite3

import pytest

from api.tests import inbox_vectors as v
from tg_core import inbox_reader
from tg_core.inbox_reader import (
    InboxReaderError,
    direction,
    keys_present,
    load_peers,
    own_peer_ids,
    peer_kind,
    read_dm_rows,
)


@pytest.fixture
def conn():
    c = sqlite3.connect(":memory:")
    v.create_tables(c)
    v.standard_peers(c)
    return c


def test_peer_kind(conn):
    peers = load_peers(conn)
    own = {v.OWN}
    assert peer_kind(v.USER, peers, own) == "dm"
    assert peer_kind(v.USER_HI8, peers, own) == "dm"
    assert peer_kind(v.BOT, peers, own) == "skip"
    assert peer_kind(v.OWN, peers, own) == "skip"
    assert peer_kind(v.GROUP, peers, own) == "skip"
    assert peer_kind(v.CHANNEL, peers, own) == "skip"
    assert peer_kind(v.SECRET, peers, own) == "secret"


def test_direction():
    assert direction(v.message_value("x y z", incoming=True)) == "incoming"
    assert direction(v.message_value("x y z", incoming=False)) == "outgoing"
    assert direction(v.UNDECODABLE_VALUE) == "unknown"


def test_read_dm_rows_filters(conn):
    kept = v.standard_messages(conn)
    rows, max_rowid = read_dm_rows(conn, "acc", None, load_peers(conn), {v.OWN})
    assert [r.key for r in rows] == kept
    assert max_rowid == 6
    by_key = {r.key: r for r in rows}
    assert by_key[kept[0]].text == "hello from Noe"
    assert by_key[kept[0]].peer_name == "Noe"
    assert by_key[kept[0]].secret is False
    assert by_key[kept[1]].secret is True
    assert by_key[kept[1]].peer_name == "Ola"  # resolved through the secret chat's remote peer


def test_read_after_cursor(conn):
    kept = v.standard_messages(conn)
    rows, max_rowid = read_dm_rows(conn, "acc", 4, load_peers(conn), {v.OWN})
    assert [r.key for r in rows] == [kept[1]]
    assert max_rowid == 6


def test_nothing_new_keeps_cursor(conn):
    v.standard_messages(conn)
    rows, max_rowid = read_dm_rows(conn, "acc", 6, load_peers(conn), {v.OWN})
    assert rows == [] and max_rowid == 6


def test_unknown_direction_kept(conn):
    value = v.UNDECODABLE_VALUE + b"\x01s\x0b\x01f\x01" + v.MEDIA_FILE_ID.to_bytes(8, "little", signed=True)
    conn.execute("INSERT INTO t7(key, value) VALUES (?,?)", (v.key(v.USER), value))
    rows, _ = read_dm_rows(conn, "acc", None, load_peers(conn), {v.OWN})
    assert [r.direction for r in rows] == ["unknown"]


def test_media_only_row_kept_without_file(conn):
    conn.execute("INSERT INTO t7(key, value) VALUES (?,?)",
                 (v.key(v.USER), v.message_value(None, incoming=True, media_file_id=v.MEDIA_FILE_ID)))
    rows, _ = read_dm_rows(conn, "acc", None, load_peers(conn), {v.OWN})
    assert len(rows) == 1
    assert [m["file_id"] for m in rows[0].media_refs] == [v.MEDIA_FILE_ID]


def test_malformed_row_skipped(conn, monkeypatch):
    v.standard_messages(conn)
    real = inbox_reader.extract_text_from_message

    def boom(value):
        if b"hello from Noe" in value:
            raise ValueError("synthetic decoder failure")
        return real(value)

    monkeypatch.setattr(inbox_reader, "extract_text_from_message", boom)
    rows, max_rowid = read_dm_rows(conn, "acc", None, load_peers(conn), {v.OWN})
    assert [r.text for r in rows] == ["secret hello"]
    assert max_rowid == 6


def test_keys_present(conn):
    kept = v.standard_messages(conn)
    conn.execute("DELETE FROM t7 WHERE key=?", (kept[0],))
    gone_never_existed = v.key(v.USER, tag=99)
    assert keys_present(conn, [kept[0], kept[1], gone_never_existed]) == {kept[1]}


def test_own_peer_ids(tmp_path):
    (tmp_path / "accounts-shared-data").write_text(json.dumps(
        {"accounts": [{"id": 4242, "peerName": "me"}, {"id": 7, "peerName": "other"}]}))
    ids = own_peer_ids(tmp_path, tmp_path / "account-4242")
    assert v.OWN in ids and 7 not in ids


def test_own_peer_ids_missing_file_raises(tmp_path):
    with pytest.raises(InboxReaderError):
        own_peer_ids(tmp_path, tmp_path / "account-4242")


def test_own_peer_ids_missing_entry_raises(tmp_path):
    (tmp_path / "accounts-shared-data").write_text(json.dumps({"accounts": [{"id": 7}]}))
    with pytest.raises(InboxReaderError):
        own_peer_ids(tmp_path, tmp_path / "account-4242")


def test_read_until_rowid(conn):
    kept = v.standard_messages(conn)
    rows, max_rowid = read_dm_rows(conn, "acc", None, load_peers(conn), {v.OWN}, until_rowid=3)
    assert [r.key for r in rows] == [kept[0]]
    assert max_rowid == 3
