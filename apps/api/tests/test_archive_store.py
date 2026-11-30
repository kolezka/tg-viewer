import sqlite3
from contextlib import closing

import pytest


def test_interrupted_page_rolls_back_before_resume(tmp_path):
    from tg_core import archive_store as store

    path = tmp_path / 'archive.sqlite'
    def interrupted():
        yield (1, 'one')
        raise RuntimeError('interrupted')

    with closing(store.create_archive(path)) as db:
        with pytest.raises(RuntimeError, match='interrupted'):
            store.apply_page(db, 'a', 'p', None, 'next', interrupted(), source='synthetic', observed_at=100)
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('SELECT count(*) FROM messages').fetchone() == (0,)
        assert db.execute('SELECT count(*) FROM history').fetchone() == (0,)
        store.apply_page(db, 'a', 'p', None, 'next', [(1, 'one')], source='synthetic', observed_at=101)
        assert db.execute('SELECT text,source,observed_at FROM messages').fetchall() == [('one','synthetic',101)]
        with pytest.raises(ValueError, match='stale'):
            store.apply_page(db, 'a', 'p', None, 'other', [(2, 'two')], source='synthetic', observed_at=102)
        assert db.execute('SELECT cursor FROM history').fetchall() == [('next',)]
        assert db.execute('SELECT count(*) FROM messages').fetchone() == (1,)


@pytest.mark.parametrize('bad_row', [(2, b'blob'), ('2', 'text'), (2.5, 'text'), (True, 'text')])
def test_bad_row_cannot_commit_or_advance_checkpoint(tmp_path, bad_row):
    from tg_core.archive_store import apply_page, create_archive

    with closing(create_archive(tmp_path / 'archive.sqlite')) as db:
        apply_page(db, 'a', 'p', None, 'next', [(9, 'before')], source='synthetic', observed_at=100)
        with pytest.raises(ValueError, match='invalid message row'):
            apply_page(db, 'a', 'p', 'next', None, [(8, 'new'), bad_row], source='synthetic', observed_at=101)
        assert db.execute('SELECT message_id, text FROM messages').fetchall() == [(9, 'before')]
        assert db.execute('SELECT cursor FROM history').fetchone() == ('next',)


@pytest.mark.parametrize(('field', 'invalid'), [('account', 1), ('peer', b'p'), ('source', b's'),
                                               ('observed_at', True), ('next_cursor', 5), ('next_cursor', '')])
def test_invalid_page_metadata_is_not_coerced_by_sqlite(tmp_path, field, invalid):
    from tg_core.archive_store import apply_page, create_archive

    args = dict(account='a', peer='p', source='synthetic', observed_at=100, expected=None, next_cursor='older')
    args[field] = invalid
    with closing(create_archive(tmp_path / 'archive.sqlite')) as db:
        with pytest.raises(ValueError, match='invalid page metadata'):
            apply_page(db, rows=[(1, 'message')], **args)
        assert db.execute('SELECT count(*) FROM history').fetchone() == (0,)
        assert db.execute('SELECT count(*) FROM messages').fetchone() == (0,)
