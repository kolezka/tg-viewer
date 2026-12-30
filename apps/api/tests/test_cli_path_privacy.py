import json
import os
import subprocess

import pytest

from .test_tempkey_v2 import DEVICE_KEY, KEY_CLIS, REPO_ROOT, make_v2_backup, run_cli


@pytest.mark.parametrize('module', KEY_CLIS)
def test_missing_snapshot_path_is_not_printed(tmp_path, module):
    snapshot = tmp_path / 'Private Archive Marker'
    result = run_cli(module, snapshot, '--redact')
    assert result.returncode == 1
    assert 'not found' in result.stdout
    assert snapshot.name not in result.stdout + result.stderr


def test_paths_and_account_selector_do_not_escape_launcher(tmp_path):
    marker = '832459711'
    snapshot = make_v2_backup(tmp_path / 'Private Directory')
    (snapshot / 'account-1').rename(snapshot / f'account-{marker}')
    key = tmp_path / 'key'
    key.write_text(DEVICE_KEY.hex())
    command = [str(REPO_ROOT / 'tg-viewer'), 'decrypt', str(snapshot), '--account', marker,
               '--device-key', f'file:{key}']
    result = subprocess.run(command + ['--redact'], text=True, capture_output=True, check=True)
    assert 'Database opened successfully' in result.stdout
    assert marker not in result.stdout + result.stderr
    assert 'Private Directory' not in result.stdout + result.stderr
    control = subprocess.run(command, text=True, capture_output=True, check=True,
                             env={**os.environ, 'TG_REDACT': '0'})
    assert marker in control.stdout and str(snapshot) in control.stdout


@pytest.mark.parametrize('inside', [False, True])
def test_custom_envelope_path_is_private_even_under_snapshot(tmp_path, inside):
    snapshot = make_v2_backup(tmp_path)
    envelope = (snapshot if inside else tmp_path) / 'Private Envelope Marker'
    (snapshot / '.tempkeyEncrypted.v2').rename(envelope)
    result = run_cli('tg_appstore_decrypt', snapshot, '--redact', '--tempkey', str(envelope),
                     '--device-key', DEVICE_KEY.hex())
    assert result.returncode == 0
    assert 'Database opened successfully' in result.stdout
    assert envelope.name not in result.stdout + result.stderr
    summary = json.loads((snapshot / 'decrypted_data/decrypt_summary.json').read_text())
    assert summary['backup_dir'] == '<path>'


def test_unmatched_account_error_keeps_query_private(tmp_path):
    snapshot = make_v2_backup(tmp_path / 'Directory Marker')
    result = run_cli('tg_appstore_decrypt', snapshot, '--redact', '--account', 'Account Marker',
                     '--device-key', DEVICE_KEY.hex())
    assert result.returncode == 1
    assert 'matched no directory' in result.stdout
    assert 'Account Marker' not in result.stdout and 'Directory Marker' not in result.stdout
