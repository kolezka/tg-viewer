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
