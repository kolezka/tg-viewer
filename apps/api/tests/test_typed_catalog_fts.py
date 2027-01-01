"""Golden output at 3728388; constructed files and an in-memory index only."""
import sqlite3
from contextlib import closing

from tg_core.models import MediaItem
from tg_core.postbox.fts import parse_messages_from_fts
from tg_core.postbox.media import build_media_catalog


def test_complete_sparse_media_output(tmp_path):
    (tmp_path / 'b.png').write_bytes(b'\x89PNG\r\n\x1a\n')
    (tmp_path / 'a.png').write_bytes(b'\x89PNG\r\n\x1a\n')
    expected = [dict(filename=name, mime_type='image/png', media_type='photo', size=8,
                     linked_message=None, thumbnail=None, width=None, height=None)
                for name in ('a.png', 'b.png')]
    assert build_media_catalog(tmp_path, []) == expected
    from tg_core.postbox.media import read_media_catalog
    rows = read_media_catalog(tmp_path, [])
    assert all(isinstance(row, MediaItem) for row in rows)
    assert [row.model_dump(exclude_unset=True) for row in rows] == expected


def test_complete_full_text_rows_and_partial_error(capsys):
    with closing(sqlite3.connect(':memory:')) as conn:
        conn.execute('CREATE TABLE ft41_content(id, c0, c1, c2, c3)')
        conn.executemany('INSERT INTO ft41_content VALUES(?,?,?,?,?)', [
            (8, 'p', 11, '  alpha ', None), (4, None, 'm', 'beta', 'x'),
            (1, 'p', 12, '   ', 'ignored'), (2, None, None, 42, None),
            (3, None, None, 'after-error', None)])
        assert parse_messages_from_fts(conn) == [
            {'fts_id': 8, 'peer_ref': 'p', 'msg_ref': 11, 'text': 'alpha', 'source': 'fts'},
            {'fts_id': 4, 'peer_ref': None, 'msg_ref': 'm', 'text': 'beta', 'source': 'fts', 'extra': 'x'}]
        assert 'FTS extraction error:' in capsys.readouterr().out
