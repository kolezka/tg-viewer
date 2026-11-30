import json
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from tg_core.archive_store import apply_page, create_archive


def run_export(archive, output, message=7):
    return subprocess.run(
        [sys.executable, '-m', 'tg_core.observation_export', str(archive), '--account', 'a',
         '--peer', 'p', '--message-id', str(message), '--output', str(output)],
        cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True,
    )


def test_cli_exports_only_selected_observations_in_recorded_order(tmp_path):
    archive, out = tmp_path / 'synthetic.sqlite', tmp_path / 'history.json'
    with closing(create_archive(archive)) as db:
        for account, peer in [('a', 'p'), ('b', 'p'), ('a', 'q')]:
            for i, text in enumerate('ABA'):
                apply_page(db, account, peer, [None, '1', '2'][i], ['1', '2', None][i],
                           [(7, text if (account, peer) == ('a', 'p') else 'other' + text),
                            (8, 'unrelated' + text), (9, '')], source=f'synth{i}', observed_at=10)
    original = archive.read_bytes()
    result = run_export(archive, out)
    assert result.returncode == 0, result.stderr
    data = json.loads(out.read_bytes())
    assert data == {'kind': 'archive_observations', 'account': 'a', 'peer_id': 'p', 'message_id': 7,
                    'observations': [{'text': v, 'source': f'synth{i}', 'observed_at': 10, 'current': i == 2}
                                     for i, v in enumerate('ABA')]}
    assert out.stat().st_mode & 0o077 == 0
    assert run_export(archive, out, 9).returncode != 0
    assert json.loads(out.read_bytes()) == data
    empty = tmp_path / 'empty.json'
    assert run_export(archive, empty, 9).returncode == 0
    assert json.loads(empty.read_bytes())['observations'] == [
        {'text': '', 'source': 'synth0', 'observed_at': 10, 'current': True}]
    missing = tmp_path / 'missing.json'
    assert 'message not observed' in run_export(archive, missing, 100).stderr
    assert not missing.exists()
    assert archive.read_bytes() == original


@pytest.mark.parametrize('invalid', ['absent', 'wrong_version', 'wrong_application'])
def test_cli_rejects_non_archive_without_creating_files(tmp_path, invalid):
    archive, output = tmp_path / 'fixture.db', tmp_path / 'report.json'
    if invalid != 'absent':
        with closing(create_archive(archive)) as db:
            db.execute('PRAGMA user_version=1' if invalid == 'wrong_version' else 'PRAGMA application_id=2')
    result = run_export(archive, output)
    assert result.returncode != 0
    assert ('unable to open' if invalid == 'absent' else 'unsupported archive') in result.stderr
    assert not output.exists()
    assert archive.exists() == (invalid != 'absent')
