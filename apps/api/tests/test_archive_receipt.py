import hashlib
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from tg_core.archive_store import apply_page, create_archive


def page(db, scope, expected, cursor, text, time):
    apply_page(db, *scope, expected, cursor, [(7, text)], source=f'source-{time}', observed_at=time)


def cli(archive, scope, action, receipt):
    return subprocess.run([sys.executable, '-m', 'tg_core.archive_receipt', action,
                           str(archive), '--account', scope[0], '--peer', scope[1], str(receipt)],
                          cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True)


def test_receipt_cli(tmp_path):
    archive, receipt = tmp_path / 'archive', tmp_path / 'receipt'
    scope = ('a', 'p')
    with closing(create_archive(archive)) as db:
        page(db, scope, None, 'private cursor', 'private old', 1)
        made = cli(archive, scope, 'create', receipt)
        assert made.returncode == 0, made.stderr
        data = receipt.read_bytes()
        assert b'partial' in data and b'private' not in data
        assert os.stat(receipt).st_mode & 0o077 == 0
        assert cli(archive, scope, 'compare', receipt).returncode == 0
        for other in [('b', 'p'), ('a', 'q')]:
            page(db, other, None, 'private cursor', 'private old', 1)
            assert cli(archive, other, 'compare', receipt).returncode == 1
            page(db, other, 'private cursor', None, 'edited elsewhere', 2)
        assert cli(archive, scope, 'compare', receipt).returncode == 0
        db.execute("UPDATE history SET cursor='next' WHERE account='a' AND peer='p'")
        db.commit()
        assert cli(archive, scope, 'compare', receipt).returncode == 1
        page(db, scope, 'next', None, 'private current', 3)
        assert cli(archive, scope, 'create', receipt).returncode != 0
        assert receipt.read_bytes() == data
        assert cli(archive, scope, 'compare', receipt).returncode == 1
        assert cli(archive, ('a', 'absent'), 'compare', receipt).returncode == 2


@pytest.mark.parametrize('table', ['messages', 'prior_observations'])
@pytest.mark.parametrize('field,value', [('text', 'mutated'), ('source', 'elsewhere'), ('observed_at', 9)])
def test_content_mutations(tmp_path, table, field, value):
    from tg_core.archive_receipt import conversation_receipt

    path = tmp_path / 'archive'
    with closing(create_archive(path)) as db:
        page(db, ('a', 'p'), None, 'next', 'old\n☃', 1)
        page(db, ('a', 'p'), 'next', None, 'new', 2)
        before = conversation_receipt(path, 'a', 'p')
        assert before == conversation_receipt(path, 'a', 'p')
        db.execute(f'UPDATE {table} SET {field}=?', (value,))
        db.commit()
        assert before != conversation_receipt(path, 'a', 'p')


def test_order_and_wire_format(tmp_path):
    from tg_core.archive_receipt import conversation_receipt

    path = tmp_path / 'archive'
    with closing(create_archive(path)) as db:
        for i, text in enumerate(['z\n☃', 'a', 'current']):
            page(db, ('a', 'p'), str(i) if i else None, str(i+1) if i < 2 else None, text, 2-i)
        records = ('["tg-archive-v2-receipt-v1","a","p"]\n["history",null]\n'
                   '["messages",7,"current","source-0",0]\n'
                   '["prior_observations",7,"z\\n☃","source-2",2]\n'
                   '["prior_observations",7,"a","source-1",1]\n')
        expected = hashlib.sha256(records.encode()).hexdigest()
        baseline = conversation_receipt(path, 'a', 'p')
        assert baseline == f'tg-archive-v2-receipt-v1 complete sha256:{expected}\n'.encode()
        db.execute('UPDATE prior_observations SET sequence=10 WHERE sequence=1')
        db.commit()
        assert conversation_receipt(path, 'a', 'p') != baseline


def test_concurrent_commit_does_not_mix_snapshots(tmp_path, monkeypatch):
    from tg_core.archive_receipt import conversation_receipt

    path = tmp_path / 'archive'
    scope = ('a', 'p')
    with closing(create_archive(path)) as writer:
        assert writer.execute('PRAGMA journal_mode=WAL').fetchone() == ('wal',)
        page(writer, scope, None, 'next', 'old', 1)
        before = conversation_receipt(path, *scope)
        connect = sqlite3.connect
        commits = []

        def open_reader(*args, **kwargs):
            reader = connect(*args, **kwargs)

            def concurrent_update(sql):
                if 'FROM prior_observations' in sql:
                    page(writer, scope, 'next', None, 'new', 2)
                    commits.append(True)

            reader.set_trace_callback(concurrent_update)
            return reader

        with monkeypatch.context() as m:
            m.setattr(sqlite3, 'connect', open_reader)
            assert conversation_receipt(path, *scope) == before
        assert commits == [True]
        assert conversation_receipt(path, *scope) != before
