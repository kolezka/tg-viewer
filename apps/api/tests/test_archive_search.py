"""Exercise offline archive search via its CLI, using only synthetic records."""

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest

from tg_core.archive_store import apply_page, create_archive


def run_cli(path, *args):
    apps = Path(__file__).resolve().parents[2]
    return subprocess.run(
        [sys.executable, '-m', 'tg_core.archive_search', str(path), *args],
        cwd=path.parent, env={**os.environ, 'PYTHONPATH': str(apps)}, capture_output=True, text=True,
    )


def test_current_scoped_literal_search(tmp_path):
    path = tmp_path / 'sample ?#.db'
    with closing(create_archive(path)) as db:
        for account, peer in [('A', 'P'), ('B', 'P'), ('A', 'Q')]:
            apply_page(db, account, peer, None, 'next', [(4, 'prior'), (8, '100%_OFF'), (3, '100xxOFF')],
                       source='seed', observed_at=10)
        apply_page(db, 'A', 'P', 'next', None, [(4, '100%_OFF')], source='second', observed_at=12)
    before = path.read_bytes()
    def search(phrase, account='A', peer='P', limit='20'):
        result = run_cli(path, phrase, '--account', account, '--peer', peer, '--limit', limit)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)
    result = search('%_O')
    assert result == {'account': 'A', 'peer': 'P', 'backfill_finished': True, 'matches': [
        {'message_id': 4, 'text': '100%_OFF', 'source': 'second', 'observed_at': 12},
        {'message_id': 8, 'text': '100%_OFF', 'source': 'seed', 'observed_at': 10},
    ]}
    assert search('%_O', limit='1')['matches'] == result['matches'][:1]
    for term in ('prior', 'off', "' OR 1=1 --"):
        assert search(term)['matches'] == []
    partial = search('prior', account='B')
    assert partial['backfill_finished'] is False
    assert [row['message_id'] for row in partial['matches']] == [4]
    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize('kind', ['missing', 'other', 'old', 'unimported'])
def test_reject_invalid_archive_or_scope(tmp_path, kind):
    path = tmp_path / 'archive.db'
    if kind == 'other':
        with closing(sqlite3.connect(path)) as db:
            db.execute('PRAGMA user_version=2')
    elif kind in ('old', 'unimported'):
        with closing(create_archive(path)) as db:
            if kind == 'old':
                db.execute('PRAGMA user_version=1')
    result = run_cli(path, 'literal', '--account', 'A', '--peer', 'P')
    assert result.returncode != 0 and not result.stdout
    assert {'missing': 'unable to open', 'old': 'unsupported', 'other': 'unsupported',
            'unimported': 'not imported'}[kind] in result.stderr
    assert path.exists() == (kind != 'missing')


@pytest.mark.parametrize('args', [[], ['--account', 'A'], ['--peer', 'P'],
                                  ['--account', 'A', '--peer', 'P', '--limit', '0'],
                                  ['--account', 'A', '--peer', 'P', '--limit', '1001']])
def test_require_scope_and_bound_limit(tmp_path, args):
    path = tmp_path / 'archive.db'
    with closing(create_archive(path)) as db:
        apply_page(db, 'A', 'P', None, None, [], source='seed', observed_at=1)
    result = run_cli(path, 'a', *args)
    assert result.returncode != 0 and not result.stdout
