"""Synthetic rows with full expected dictionaries from the existing stage contract."""
from contextlib import closing
import sqlite3
import struct

import pytest

from tg_core.models import Message
from tg_core.postbox.messages import parse_messages_from_t7
from tg_core.postbox.peers import parse_peer_from_t2


def test_complete_records_and_sparse_defaults(tmp_path):
    peer = parse_peer_from_t2(42, bytes.fromhex('02 66 6e 04 03 00 00 00 46 6f 6f 02 62 69 0b'))
    assert peer == {'id': 42, 'first_name': 'Foo', 'is_bot': False}
    assert parse_peer_from_t2(7, b'') is None
    expected = [{'peer_id': 42, 'text': 'Fixture first', 'outgoing': True, 'timestamp': 1700000000,
                 'date': '2023-11-14T22:13:20+00:00', 'peer_name': 'Foo'},
                {'peer_id': 7, 'text': 'Fixture second', 'outgoing': True}]
    with closing(sqlite3.connect(':memory:')) as conn:
        conn.execute('CREATE TABLE t7(key BLOB, value BLOB)')
        for pid, ts, text in [(42, 1700000000, b'Fixture first'), (7, 0, b'Fixture second')]:
            conn.execute('INSERT INTO t7 VALUES(?,?)', (struct.pack('>qIII', pid, 0, ts, 0),
                         bytes(24) + struct.pack('<I', len(text)) + text))
        assert parse_messages_from_t7(conn, {42: peer}, tmp_path / 'absent') == expected
        from tg_core.postbox.messages import read_messages_from_t7
        rows = read_messages_from_t7(conn, {42: peer}, tmp_path / 'absent')
        assert all(isinstance(row, Message) for row in rows)
        assert [row.model_dump(exclude_unset=True) for row in rows] == expected


def test_missing_table_and_empty_table():
    from tg_core.postbox.messages import read_messages_from_t7
    with closing(sqlite3.connect(':memory:')) as conn:
        for reader in (parse_messages_from_t7, read_messages_from_t7):
            with pytest.raises(sqlite3.OperationalError, match='no such table'):
                reader(conn, {})
        conn.execute('CREATE TABLE t7(key BLOB, value BLOB)')
        for reader in (parse_messages_from_t7, read_messages_from_t7):
            assert reader(conn, {}) == []
