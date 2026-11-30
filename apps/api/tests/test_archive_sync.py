import sqlite3
from contextlib import closing

import pytest

from tg_core.archive_store import create_archive


def test_resume_requests_only_remaining_page(tmp_path):
    from tg_core.archive_sync import sync_history

    requests = []
    def fetch(account, peer, cursor):
        requests.append((account, peer, cursor))
        if cursor is None:
            return [(3, 'three'), (2, 'two')], 'older'
        assert cursor == 'older'
        if len(requests) == 2:
            raise ConnectionError('synthetic disconnect')
        return [(2, 'two'), (1, 'one')], None

    path = tmp_path / 'resume.db'
    with closing(create_archive(path)) as db:
        with pytest.raises(ConnectionError):
            sync_history(db, 'a', 'p', fetch, source='synthetic', clock=lambda: 100)
    def snapshot(db):
        return (db.execute('SELECT * FROM messages ORDER BY message_id').fetchall(),
                db.execute('SELECT * FROM history').fetchall())
    with closing(sqlite3.connect(path)) as db:
        assert snapshot(db)[1] == [('a', 'p', 'older')]
        sync_history(db, 'a', 'p', fetch, source='synthetic', clock=lambda: 100)
        sync_history(db, 'a', 'p', fetch, source='synthetic', clock=lambda: 100)
        resumed = snapshot(db)
    assert requests == [('a', 'p', None), ('a', 'p', 'older'), ('a', 'p', 'older')]
    assert [r[2] for r in resumed[0]] == [1, 2, 3]
    with closing(create_archive(tmp_path / 'single.db')) as db:
        sync_history(db, 'a', 'p', fetch, source='synthetic', clock=lambda: 100)
        assert snapshot(db) == resumed


def test_completed_history_with_named_rows_does_not_contact_source(tmp_path):
    from tg_core.archive_sync import sync_history

    requests = []

    def fetch(account, peer, cursor):
        requests.append((account, peer, cursor))
        return [(1, 'synthetic message')], None

    path = tmp_path / 'completed.db'
    with closing(create_archive(path)) as db:
        sync_history(db, 'a', 'p', fetch, source='synthetic')
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        sync_history(db, 'a', 'p', fetch, source='synthetic')
    assert requests == [('a', 'p', None)]


@pytest.mark.parametrize('scope', [(1, 'p', 's'), ('a', b'p', 's'), ('a', 'p', True)])
def test_invalid_scope_never_calls_source(tmp_path, scope):
    from tg_core.archive_sync import sync_history

    account, peer, source = scope
    requests = []

    def fetch(*args):
        requests.append(args)
        return [], None

    with closing(create_archive(tmp_path / 'scope.db')) as db:
        with pytest.raises(ValueError):
            sync_history(db, account, peer, fetch, source=source)
        assert requests == []
        assert db.execute('SELECT count(*) FROM history').fetchone() == (0,)
