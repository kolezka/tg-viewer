import json
import os
import signal
import sqlite3
import time
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest


@pytest.fixture
def harness(tmp_path):
    def run(*args):
        return subprocess.run([sys.executable, '-m', 'tg_core.synthetic_import', *map(str, args)], cwd=tmp_path,
                              env={**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[2])},
                              capture_output=True, text=True, timeout=10)
    return run


def test_resume_cli(tmp_path, harness):
    db = tmp_path / 'archive.sqlite'
    fixture = tmp_path / 'pages.json'
    def resume(account='a', peer='p'):
        return harness('resume', '--archive', db, '--synthetic-pages', fixture, '--account', account, '--peer', peer)
    def write(account, peer, *pages):
        fixture.write_text(json.dumps(dict(format='synthetic-history-v1', account=account, peer=peer, pages=pages)))
    def page(cursor, following, mid):
        return dict(cursor=cursor, next=following, rows=[[mid, 'private-marker']])
    assert resume().returncode and not db.exists()
    assert harness('init', '--archive', db).returncode == 0
    assert harness('init', '--archive', db).returncode != 0
    write('a', 'p', page(None, 'more', 1), {'cursor': 'more', 'next': None, 'rows': [[True, 'private-marker']]})
    invalid = resume()
    assert invalid.returncode and 'private-marker' not in invalid.stderr + invalid.stdout
    with closing(sqlite3.connect(db)) as con:
        assert con.execute('select * from history').fetchall() == []
        write('a', 'p', page(None, 'more', 1))
        assert resume().returncode != 0
        assert con.execute('select * from history').fetchall() == [('a', 'p', 'more')]
        write('a', 'p', page('more', None, 2))
        assert resume('other').returncode != 0
        assert resume(peer='other').returncode != 0
        assert resume().returncode == 0
        write('b', 'p', page(None, None, 1))
        assert resume('b').returncode == 0
        assert con.execute('select account,peer,message_id from messages order by 1,2,3').fetchall() == [
            ('a', 'p', 1), ('a', 'p', 2), ('b', 'p', 1)]
        fixture.unlink()
        assert resume().returncode == 0


def test_sigint_and_resume(tmp_path, harness):
    db = tmp_path / 'demo.sqlite'
    path = tmp_path / 'fixture.json'
    assert harness('init', '--archive', db).returncode == 0
    count = 8000
    pages = [dict(cursor=str(i) if i else None, next=str(i+1) if i+1 < count else None,
                  rows=[[i, 'fixture']]) for i in range(count)]
    envelope = dict(format='synthetic-history-v1', account='a', peer='p', pages=pages)
    path.write_text(json.dumps(envelope))
    args = ['resume', '--archive', str(db), '--account', 'a', '--peer', 'p', '--synthetic-pages', str(path)]
    with subprocess.Popen([sys.executable, '-m', 'tg_core.synthetic_import', *args], cwd=tmp_path,
                          env={**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[2])},
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        try:
            with closing(sqlite3.connect(db)) as con:
                deadline = time.monotonic() + 10
                while not con.execute('select cursor from history').fetchone():
                    assert proc.poll() is None and time.monotonic() < deadline
                    time.sleep(0.005)
            proc.send_signal(signal.SIGINT)
            assert proc.wait(timeout=10) == 130
        finally:
            if proc.poll() is None:
                proc.kill()
    with closing(sqlite3.connect(db)) as con:
        cursor, = con.execute('select cursor from history').fetchone()
        assert cursor and 0 < int(cursor) < count
        envelope['pages'] = [dict(cursor=cursor, next=None, rows=[[count, 'resumed']])]
        path.write_text(json.dumps(envelope))
        assert harness(*args).returncode == 0
        assert con.execute('select count(*) from messages').fetchone() == (int(cursor)+1,)
        assert con.execute('select cursor from history').fetchone() == (None,)


@pytest.mark.parametrize('app,version', [(0, 2), (0x54474152, 999)])
def test_wrong_archive_rejected_before_completed_cursor(tmp_path, harness, app, version):
    db = tmp_path / 'foreign.sqlite'
    with closing(sqlite3.connect(db)) as con:
        con.executescript(f"pragma application_id={app};pragma user_version={version};create table history(account, peer, cursor);insert into history values('a','p',null);")
    before = db.read_bytes()
    r = harness('resume', '--archive', db, '--account', 'a', '--peer', 'p', '--synthetic-pages', 'missing')
    assert r.returncode != 0 and db.read_bytes() == before
