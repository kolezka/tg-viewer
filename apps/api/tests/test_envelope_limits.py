"""Resource and diagnostics boundaries for an operator-supplied snapshot."""
import hashlib
import os
import subprocess
from unittest import mock

import pytest

from .test_tempkey_v2 import DB_KEY, DB_SALT, DEVICE_KEY, keychain_tool, make_v2_backup, run_cli, seal
from tool import tg_appstore_decrypt as decrypt


@pytest.mark.parametrize('count', [599999, 600001, 0xffffffff])
def test_untrusted_iteration_count_rejected_before_kdf(tmp_path, count):
    envelope = bytearray(seal(DB_KEY + DB_SALT, iterations=0))
    envelope[8:12] = count.to_bytes(4, 'big')
    envelope[12] |= 1
    path = tmp_path / 'envelope'
    path.write_bytes(envelope)
    with mock.patch.object(hashlib, 'pbkdf2_hmac', side_effect=AssertionError('KDF reached')) as derive:
        with pytest.raises(ValueError, match='iteration count'):
            decrypt.decrypt_tempkey_v2(str(path), 'fixture', DEVICE_KEY)
        derive.assert_not_called()


@pytest.mark.parametrize(('code', 'diagnostic'), [(44, 'item not found'), (36, 'interaction is not allowed'), (1, 'status 1')])
def test_keychain_failure_reason_without_tool_output(tmp_path, code, diagnostic):
    backup = make_v2_backup(tmp_path)
    tool = keychain_tool(tmp_path, f'echo private-tool-detail >&2\nexit {code}\n')
    result = run_cli('tg_appstore_decrypt', backup, '--redact', env={**os.environ, 'TG_SECURITY_TOOL': tool})
    output = result.stdout + result.stderr
    assert result.returncode == 1
    assert diagnostic in output
    assert 'private-tool-detail' not in output


def test_keychain_timeout_names_the_approval_deadline(tmp_path, monkeypatch, capsys):
    from argparse import Namespace
    backup = make_v2_backup(tmp_path)
    def timeout(argv, **kwargs):
        assert kwargs['timeout'] == 120
        raise subprocess.TimeoutExpired(argv, kwargs['timeout'])
    monkeypatch.setattr(subprocess, 'run', timeout)
    with pytest.raises(SystemExit) as stop:
        decrypt.load_database_key(Namespace(tempkey=None, device_key=None), backup)
    assert stop.value.code == 1
    captured = capsys.readouterr()
    assert 'timed out after 120 seconds' in captured.out + captured.err


def test_operator_can_select_one_keychain_profile(tmp_path):
    backup = make_v2_backup(tmp_path)
    tool = keychain_tool(tmp_path, '[ "$5" = profile.fixture ] || exit 44\n' + f'echo {DEVICE_KEY.hex()}\n')
    result = run_cli('tg_appstore_decrypt', backup, '--redact', env={**os.environ, 'TG_SECURITY_TOOL': tool,
                     'TG_KEYCHAIN_PROFILE': 'fixture'})
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'Database opened successfully' in result.stdout
