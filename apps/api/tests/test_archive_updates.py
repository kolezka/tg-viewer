"""Offline fixture batches against a temporary v2 archive."""
from contextlib import closing
import json
import sqlite3

import pytest

from tg_core import archive_store
from tg_core.archive_projection import project


def batch(db, expected, following, rows, **kwargs):
    metadata = dict(account='a', peer='p', source='fixture', observed_at=20)
    metadata.update(kwargs)
    archive_store.apply_synthetic_updates(db, expected=expected, next_cursor=following,
                                        rows=rows, **metadata)


def backfill(db, peer='p', following=None):
    archive_store.apply_page(db, 'a', peer, None, following, [(7, 'A'), (9, 'untouched')],
                             source='history', observed_at=10)


def test_advances_only_fixture_checkpoint_and_preserves_versions(tmp_path):
    path = tmp_path / 'archive.sqlite'
    with closing(archive_store.create_archive(path)) as db:
        backfill(db)
        backfill(db, 'other')
        batch(db, 0, 1, [(7, 'B'), (8, 'new')])
        batch(db, 1, 2, [(7, 'A')], observed_at=30)
        batch(db, 2, 3, [(7, 'A')], observed_at=40)
        assert db.execute('SELECT text, source, observed_at FROM prior_observations ORDER BY sequence').fetchall() == [
            ('A', 'history', 10), ('B', 'fixture', 20)]
        assert db.execute('SELECT * FROM synthetic_update_checkpoints').fetchall() == [('a', 'p', 3)]
        assert db.execute('SELECT * FROM history ORDER BY peer').fetchall() == [('a', 'other', None), ('a', 'p', None)]
        assert db.execute("SELECT text FROM messages WHERE peer='other' ORDER BY message_id").fetchall() == [('A',), ('untouched',)]
    output = tmp_path / 'projection.json'
    project(path, 'a', 'p', output)
    assert [(r['message_id'], r['text'], r['observed_at']) for r in json.loads(output.read_text())] == [
        (7, 'A', 30), (8, 'new', 20), (9, 'untouched', 10)]


def test_failed_batch_can_resume_without_partial_writes(tmp_path):
    path = tmp_path / 'archive.sqlite'
    with closing(archive_store.create_archive(path)) as db:
        backfill(db)
        batch(db, 0, 1, [])

        def interrupted():
            yield 7, 'discarded'
            raise ConnectionError('synthetic disconnect')

        with pytest.raises(ConnectionError):
            batch(db, 1, 2, interrupted())
    with closing(sqlite3.connect(path)) as db:
        assert db.execute('SELECT * FROM synthetic_update_checkpoints').fetchall() == [('a', 'p', 1)]
        assert db.execute('SELECT * FROM prior_observations').fetchall() == []
        assert db.execute('SELECT text FROM messages ORDER BY message_id').fetchall() == [('A',), ('untouched',)]
        batch(db, 1, 2, [(7, 'retry')])
        with pytest.raises(ValueError, match='stale'):
            batch(db, 1, 2, [(7, 'stale')])
        with pytest.raises(ValueError, match='stale'):
            batch(db, 0, 3, [(7, 'restart')])
        assert db.execute('SELECT text FROM messages WHERE message_id=7').fetchone() == ('retry',)
        assert db.execute('SELECT cursor FROM synthetic_update_checkpoints').fetchone() == (2,)


@pytest.mark.parametrize('expected,following,rows,metadata', [
    (0, 1, [], {'peer': 'missing'}), (0, 1, [], {'account': 'wrong'}),
    (0, 1, [], {'peer': 'unfinished'}), (0, 1, [], {'peer': ''}),
    (0, 1, [], {'source': ''}), (0, 1, [], {'observed_at': False}),
    (-1, 0, [], {}), (True, 2, [], {}), (0, 'next', [], {}), (0, 0, [], {}),
    (1, 2, [], {}), (0, 1, [(7, 'discarded'), (True, 'invalid')], {}),
])
def test_refuses_bad_batch_without_side_effects(tmp_path, expected, following, rows, metadata):
    with closing(archive_store.create_archive(tmp_path / 'archive.sqlite')) as db:
        backfill(db)
        backfill(db, 'unfinished', 'more')
        before = list(db.iterdump())
        with pytest.raises(ValueError):
            batch(db, expected, following, rows, **metadata)
        assert list(db.iterdump()) == before
