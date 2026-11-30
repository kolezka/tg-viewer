from contextlib import closing
import sqlite3
import threading

import pytest

from tg_core import archive_sync
from tg_core.archive_store import apply_page, create_archive


class StopAfter:
    def __init__(self, waits):
        self.limit = waits
        self.delays = []
        self.stopped = False

    def is_set(self):
        return self.stopped

    def wait(self, delay):
        self.delays.append(delay)
        self.stopped = len(self.delays) >= self.limit
        return self.stopped


def poll(db, fetch, stop, interval=0.5):
    archive_sync.poll_synthetic_updates(db, 'a', 'p', fetch, source='fixture', interval=interval, stop=stop)


def complete(db):
    apply_page(db, 'a', 'p', None, None, [(7, 'original')], source='history', observed_at=1)


def test_polls_outside_transaction_and_resumes_from_disk(tmp_path):
    path = tmp_path / 'fixture.sqlite'
    seen = []
    replies = iter([None, (4, [(7, 'changed')], 10), (6, [(8, 'added')], 12)])

    def fetch(account, peer, cursor):
        assert (account, peer) == ('a', 'p') and not db.in_transaction
        seen.append(cursor)
        return next(replies)

    with closing(create_archive(path)) as db:
        complete(db)
        stop = StopAfter(2)
        poll(db, fetch, stop)
        assert stop.delays == [0.5, 0.5]
    with closing(sqlite3.connect(path)) as db:
        poll(db, fetch, StopAfter(1))
        assert seen == [0, 0, 4]
        assert db.execute('SELECT cursor FROM synthetic_update_checkpoints').fetchone() == (6,)
        assert db.execute('SELECT text FROM messages ORDER BY message_id').fetchall() == [('changed',), ('added',)]


@pytest.mark.parametrize('mode', ['stopped', 'during-fetch', 'error', 'incomplete', 'transaction'])
def test_does_not_apply_or_wait_on_stop_or_failure(tmp_path, mode):
    with closing(create_archive(tmp_path / 'fixture.sqlite')) as db:
        if mode != 'incomplete':
            complete(db)
        if mode == 'transaction':
            db.execute('BEGIN')
        stop = StopAfter(1)
        stop.stopped = mode == 'stopped'
        before = list(db.iterdump())

        def fetch(*args):
            assert mode in ('during-fetch', 'error')
            if mode == 'error':
                raise ConnectionError('fixture disconnected')
            stop.stopped = True
            return 1, [(7, 'ignored')], 2

        if mode in ('incomplete', 'transaction', 'error'):
            with pytest.raises(ConnectionError if mode == 'error' else ValueError):
                poll(db, fetch, stop)
        else:
            poll(db, fetch, stop)
        assert not stop.delays
        assert list(db.iterdump()) == before
        assert db.in_transaction == (mode == 'transaction')


@pytest.mark.parametrize('interval', [0, -1, True, float('inf'), float('nan'),
                                      threading.TIMEOUT_MAX * 2, 10**500])
def test_refuses_invalid_wait(tmp_path, interval):
    with closing(create_archive(tmp_path / 'fixture.sqlite')) as db:
        complete(db)
        before = list(db.iterdump())
        with pytest.raises(ValueError, match='interval'):
            poll(db, lambda *_: pytest.fail('unexpected fetch'), threading.Event(), interval)
        assert list(db.iterdump()) == before


def test_accepts_platform_timeout_limit(tmp_path):
    with closing(create_archive(tmp_path / 'fixture.sqlite')) as db:
        complete(db)
        stop = StopAfter(1)
        poll(db, lambda *_: None, stop, threading.TIMEOUT_MAX)
        assert stop.delays == [threading.TIMEOUT_MAX]
