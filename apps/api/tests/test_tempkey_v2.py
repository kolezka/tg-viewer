"""v2 key envelope tests: synthetic envelopes built to the confirmed TGKEY003 layout."""
import hashlib
import hmac
import json
import os
import shlex
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from unittest import mock

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from tool.tg_appstore_decrypt import (
    AUTH_LABEL,
    DEVICE_KEY_CHECK_LABEL,
    ENC_LABEL,
    KEK_LABEL,
    decrypt_tempkey_v2,
    murmurhash3_x86_32,
)

DEVICE_KEY = bytes(range(32))
DB_KEY = bytes(range(32, 64))
DB_SALT = bytes(range(64, 80))
SALT = bytes(range(80, 96))
IV = bytes(range(96, 112))
PASSCODE = b'synthetic-passcode'
REPO_ROOT = Path(__file__).resolve().parents[3]
KEY_CLIS = ('tg_appstore_decrypt', 'postbox_parser')


def seal(body, device_key=DEVICE_KEY, passcode=None, iterations=600000, salt=SALT, iv=IV, tweak=None,
         version_mask=0):
    """Build a TGKEY003 envelope the way the app's builder does.

    Key material follows the decompiled app helpers: the label with the PBKDF2
    output appended is the HMAC message, and the device key is the HMAC key.
    """
    version = 0
    message = KEK_LABEL
    if passcode is not None:
        message += hashlib.pbkdf2_hmac('sha256', passcode, salt, iterations, 32)
        version = 1
    material = hmac.new(device_key, message, hashlib.sha256).digest()
    enc_key = hmac.new(material, ENC_LABEL, hashlib.sha256).digest()
    auth_key = hmac.new(material, AUTH_LABEL, hashlib.sha256).digest()
    check = hmac.new(device_key, DEVICE_KEY_CHECK_LABEL, hashlib.sha256).digest()[:4]
    encryptor = Cipher(algorithms.AES(enc_key), modes.CBC(iv)).encryptor()
    pad = 16 - len(body) % 16
    ciphertext = encryptor.update(body + bytes([pad]) * pad) + encryptor.finalize()
    envelope = b'TGKEY003' + iterations.to_bytes(4, 'big') + bytes([version ^ version_mask]) + check + salt + iv + ciphertext
    envelope += hmac.new(auth_key, envelope, hashlib.sha256).digest()
    if tweak:
        envelope = tweak(envelope)
    return envelope


def test_v2_no_passcode_envelope_yields_database_key(tmp_path):
    path = tmp_path / '.tempkeyEncrypted.v2'
    path.write_bytes(seal(DB_KEY + DB_SALT, passcode=None, iterations=0))

    key, salt = decrypt_tempkey_v2(str(path), 'no-matter-key', DEVICE_KEY)

    assert (key, salt) == (DB_KEY, DB_SALT)


def test_v2_envelope_rejects_wrong_device_key(tmp_path):
    path = tmp_path / '.tempkeyEncrypted.v2'
    path.write_bytes(seal(DB_KEY + DB_SALT, passcode=None, iterations=0))

    with pytest.raises(ValueError, match='device key'):
        decrypt_tempkey_v2(str(path), 'no-matter-key', bytes([9]) * 32)


def test_v2_envelope_rejects_flipped_mac(tmp_path):
    path = tmp_path / '.tempkeyEncrypted.v2'
    path.write_bytes(seal(DB_KEY + DB_SALT, passcode=None, iterations=0,
                         tweak=lambda env: env[:-1] + bytes([env[-1] ^ 1])))

    with pytest.raises(ValueError, match='authentic'):
        decrypt_tempkey_v2(str(path), 'no-matter-key', DEVICE_KEY)


def test_v2_passcode_envelope_needs_matching_passcode(tmp_path):
    path = tmp_path / '.tempkeyEncrypted.v2'
    path.write_bytes(seal(DB_KEY + DB_SALT, passcode=PASSCODE, iterations=600000))

    assert decrypt_tempkey_v2(str(path), PASSCODE.decode(), DEVICE_KEY) == (DB_KEY, DB_SALT)
    with pytest.raises(ValueError, match='authentic'):
        decrypt_tempkey_v2(str(path), 'no-matter-key', DEVICE_KEY)


@pytest.mark.parametrize(('passcode', 'iterations'), [(None, 0), (PASSCODE, 600000)])
def test_v2_header_checks_passcode_bit_before_deriving_key(tmp_path, passcode, iterations):
    path = tmp_path / '.tempkeyEncrypted.v2'
    password = (passcode or b'no-matter-key').decode()
    valid = seal(DB_KEY + DB_SALT, passcode=passcode, iterations=iterations, version_mask=2)
    malformed = seal(DB_KEY + DB_SALT, passcode=passcode, iterations=iterations, version_mask=3)

    path.write_bytes(valid)
    assert decrypt_tempkey_v2(str(path), password, DEVICE_KEY) == (DB_KEY, DB_SALT)

    path.write_bytes(malformed)
    with mock.patch.object(hashlib, 'pbkdf2_hmac', wraps=hashlib.pbkdf2_hmac) as derive:
        with pytest.raises(ValueError, match='inconsistent header'):
            decrypt_tempkey_v2(str(path), password, DEVICE_KEY)
        derive.assert_not_called()


def keychain_tool(tmp_path, body):
    """Write the stand-in that answers the next Keychain read; return its path."""
    tool = tmp_path / 'fake-security'
    tool.write_text('#!/bin/sh\n' + body)
    tool.chmod(0o700)
    return str(tool)


def run_cli(module, backup, *extra, env=None):
    return subprocess.run(
        [sys.executable, '-m', f'tool.{module}', str(backup), *extra],
        cwd=REPO_ROOT / 'apps', capture_output=True, text=True, env=env)


def make_v2_backup(root):
    """A backup directory holding a SQLCipher database and its sealed key envelope."""
    backup = root / 'backup'
    db = backup / 'account-1/postbox/db/db_sqlite'
    db.parent.mkdir(parents=True)
    import sqlcipher3
    writer = sqlcipher3.connect(str(db))
    writer.execute('pragma cipher_default_plaintext_header_size = 32')
    writer.execute(f'''pragma key = "x'{(DB_KEY + DB_SALT).hex()}'"''')
    writer.execute('create table sentinel(value text)')
    writer.execute("insert into sentinel values ('v2 synthetic row')")
    writer.execute('create table t2(key blob, value blob)')
    writer.execute('create table t7(key blob, value blob)')
    writer.execute('create table ft41_content(id integer, c0 text, c1 text, c2 text, c3 text)')
    writer.execute("insert into ft41_content values (1, 'p1', '1', 'synthetic parsed text', '')")
    writer.commit()
    writer.close()
    (backup / '.tempkeyEncrypted.v2').write_bytes(seal(DB_KEY + DB_SALT, passcode=None, iterations=0))
    return backup


def run_paired_workflow(tmp_path, workflow, fixture, key_args=(), *, keychain=True, account=None):
    repo = tmp_path / 'repo'
    apps = repo / 'apps'
    for package in ('tool', 'tg_core'):
        shutil.copytree(REPO_ROOT / 'apps' / package, apps / package, ignore=shutil.ignore_patterns('__pycache__'))
    launcher = Path(shutil.copy2(REPO_ROOT / 'tg-viewer', repo))
    snapshot_name = 'tg_2026-01-02_03-04-05'
    backup_stub = apps / 'tool/tg-backup.sh'
    backup_stub.write_text(
        '#!/bin/sh\nset -eu\n[ "$2" = --batch ]\n'
        f'mkdir -p -- "$1"\ncp -R -- {shlex.quote(str(fixture))} "$1/{snapshot_name}"\n')
    backup_stub.chmod(0o700)
    (apps / 'web/dist').mkdir(parents=True)
    (apps / 'api').mkdir()
    bin_dir = repo / '.venv/bin'
    bin_dir.mkdir(parents=True)
    python_shim = ('if [ "${1:-}" = -m ] && [ "${2:-}" = api ]; then\n'
                   '  printf "webui stub reached\\n"; exit 0\nfi\n'
                   f'exec {shlex.quote(sys.executable)} "$@"')
    for name, command in [('python3', python_shim), ('pgrep', 'exit 1')]:
        script = bin_dir / name
        script.write_text(f'#!/bin/sh\n{command}\n')
        script.chmod(0o700)

    counter = tmp_path / 'keychain-calls'
    counter.touch()
    response = f'printf "%s\\n" {DEVICE_KEY.hex()}\n' if keychain else 'exit 1\n'
    fake = keychain_tool(tmp_path, f'printf "read\\n" >> {shlex.quote(str(counter))}\n' + response)
    env = {**os.environ, 'TG_SECURITY_TOOL': fake, 'TG_VENV_DIR': str(repo / '.venv'),
           'TG_ACCOUNT_RAW': '', 'PYTHONPATH': str(apps), 'PATH': f'{bin_dir}{os.pathsep}{os.environ["PATH"]}'}
    dest = tmp_path / 'snapshots'
    if workflow == 'full':
        cmd = [str(launcher), 'full', str(dest)]
        if account is not None:
            cmd += ['--account', f'account-{account}']
    else:
        cmd = [sys.executable, '-m', 'tool.tg_daemon', '--dest', str(dest), '--repo', str(repo),
               '--interval', '0', '--once']
    result = subprocess.run(cmd + ['--redact', *key_args], cwd=tmp_path, env=env,
                            input='y\n', capture_output=True, text=True, timeout=30)
    return result, dest / snapshot_name, counter.read_text().splitlines()


@pytest.mark.parametrize('workflow', ['full', 'daemon'])
@pytest.mark.parametrize('source', ['keychain', 'explicit-files', 'legacy'])
def test_paired_workflow_loads_one_key_and_produces_both_exports(tmp_path, workflow, source):
    fixture = make_v2_backup(tmp_path)
    key_args = []
    if source == 'explicit-files':
        key_file = tmp_path / 'device key.txt'
        key_file.write_text(DEVICE_KEY.hex() + '\n')
        password_file = tmp_path / 'passcode.txt'
        password_file.write_bytes(PASSCODE)
        (fixture / '.tempkeyEncrypted.v2').write_bytes(seal(DB_KEY + DB_SALT, passcode=PASSCODE))
        key_args = ['--device-key', f'file:{key_file.name}', '--password-file', password_file.name]
    elif source == 'legacy':
        (fixture / '.tempkeyEncrypted.v2').unlink()
        material = DB_KEY + DB_SALT
        checksum = struct.pack('<i', murmurhash3_x86_32(material, seed=0xF7CA7FD2))
        digest = hashlib.sha512(b'no-matter-key').digest()
        encrypt = Cipher(algorithms.AES(digest[:32]), modes.CBC(digest[-16:])).encryptor()
        (fixture / '.tempkeyEncrypted').write_bytes(encrypt.update(material + checksum + bytes(12)) + encrypt.finalize())

    result, backup, reads = run_paired_workflow(tmp_path, workflow, fixture, key_args,
                                                keychain=source == 'keychain', account=1)
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    if workflow == 'full':
        assert 'webui stub reached' in output, output
    dumped = json.loads((backup / 'decrypted_data/account-1/sentinel.json').read_text())
    assert dumped == [{'value': 'v2 synthetic row'}]
    parsed = json.loads((backup / 'parsed_data/account-1/all_messages.json').read_text())
    assert [message['text'] for message in parsed] == ['synthetic parsed text']
    assert DEVICE_KEY.hex() not in output
    assert DB_KEY.hex()[:8] not in output
    assert reads == (['read'] if source == 'keychain' else [])


@pytest.mark.parametrize('workflow', ['full', 'daemon'])
@pytest.mark.parametrize('database', ['missing', 'corrupt', 'zero-byte', 'parse-blocked', 'empty', 'partial'])
def test_paired_workflow_requires_one_account_to_complete_both_stages(tmp_path, workflow, database):
    fixture = make_v2_backup(tmp_path)
    failing_id = '503789' if database == 'partial' else '1'
    db = fixture / f'account-{failing_id}/postbox/db/db_sqlite'
    if database == 'missing':
        db.unlink()
    elif database == 'corrupt':
        db.write_bytes(b'not a database' * 1024)
    elif database == 'zero-byte':
        db.write_bytes(b'')
    elif database == 'parse-blocked':
        account_export = fixture / 'parsed_data/account-1'
        account_export.mkdir(parents=True)
        (account_export / 'all_messages.json').mkdir()
    elif database == 'partial':
        db.parent.mkdir(parents=True)  # Account present, database never backed up.
    else:
        import sqlcipher3
        conn = sqlcipher3.connect(str(db))
        try:
            conn.execute('pragma cipher_default_plaintext_header_size = 32')
            conn.execute(f'''pragma key = "x'{(DB_KEY + DB_SALT).hex()}'"''')
            conn.execute('delete from ft41_content')
            conn.commit()
        finally:
            conn.close()

    result, backup, reads = run_paired_workflow(tmp_path, workflow, fixture)
    output = result.stdout + result.stderr
    succeeds = database in {'empty', 'partial'}
    assert result.returncode == (0 if succeeds else 1), output
    assert reads == ['read']
    assert ('No accounts completed both decrypt and parse' in output) == (not succeeds), output
    assert ('Some accounts did not complete both decrypt and parse' in output) == (database == 'partial'), output
    if workflow == 'full':
        assert ('webui stub reached' in output) == succeeds, output
        assert ('Workflow complete!' in output) == succeeds, output
    else:
        assert ('tool.tg_appstore_decrypt failed (rc=1)' in output) == (not succeeds), output
        assert 'tg_2026-01-02_03-04-05' not in output
        assert str(tmp_path) not in output
    assert '503789' not in output
    if not succeeds:
        assert 'EXPORT COMPLETE' not in output
    decrypted = json.loads((backup / 'decrypted_data/decrypt_summary.json').read_text())['accounts']
    parsed = json.loads((backup / 'parsed_data/summary.json').read_text())['accounts']
    if database == 'parse-blocked':
        assert decrypted['1']['status'] == 'success'
        assert 'Is a directory' in parsed['1']['error']
        assert 'Is a directory' not in output
        assert (backup / 'parsed_data/account-1/all_messages.json').is_dir()
    elif database != 'empty':
        reason = {'corrupt': 'not a database', 'zero-byte': 'Database file is empty'}.get(database, 'No database found')
        assert decrypted[failing_id]['status'] == 'failed'
        assert reason in decrypted[failing_id]['error']
        assert reason in parsed[failing_id]['error']
        assert not (backup / f'parsed_data/account-{failing_id}/all_messages.json').exists()
    if succeeds:
        assert decrypted['1']['status'] == 'success'
        assert parsed['1']['total_messages'] == (0 if database == 'empty' else 1)
        messages = json.loads((backup / 'parsed_data/account-1/all_messages.json').read_text())
        assert [message['text'] for message in messages] == ([] if database == 'empty' else ['synthetic parsed text'])


@pytest.mark.parametrize(('module', 'stage_dir', 'summary_name', 'diagnostic'), [
    ('tg_appstore_decrypt', 'decrypted_data', 'decrypt_summary.json', 'Cannot export decrypted account'),
    ('postbox_parser', 'parsed_data', 'summary.json', 'Cannot export parsed account'),
])
def test_redacted_standalone_keeps_account_error_details_in_summary(tmp_path, module, stage_dir, summary_name, diagnostic):
    backup = make_v2_backup(tmp_path / 'private snapshot marker')
    output = backup / stage_dir
    output.mkdir()
    blocker = output / 'account-1'
    blocker.write_text('not a directory')
    key_file = tmp_path / 'key.txt'
    key_file.write_text(DEVICE_KEY.hex())
    env = {**os.environ, 'TG_SECURITY_TOOL': keychain_tool(tmp_path, 'exit 99\n')}
    args = ('--device-key', f'file:{key_file}')

    unredacted = run_cli(module, backup, *args, env=env)
    redacted = run_cli(module, backup, *args, '--redact', env=env)

    assert unredacted.returncode == redacted.returncode == 0
    assert str(blocker) in unredacted.stdout + unredacted.stderr
    output_text = redacted.stdout + redacted.stderr
    assert 'private snapshot marker' not in output_text, output_text
    assert 'Traceback' not in output_text
    assert diagnostic in output_text
    summary = json.loads((output / summary_name).read_text())
    assert str(blocker) in summary['accounts']['1']['error']
    assert blocker.read_text() == 'not a directory'


def test_redacted_decrypt_keeps_per_table_write_error_out_of_console(tmp_path):
    backup = make_v2_backup(tmp_path / 'private snapshot marker')
    blocked_table = backup / 'decrypted_data/account-1/sentinel.json'
    blocked_table.mkdir(parents=True)
    key_file = tmp_path / 'key.txt'
    key_file.write_text(DEVICE_KEY.hex())
    env = {**os.environ, 'TG_SECURITY_TOOL': keychain_tool(tmp_path, 'exit 99\n')}
    args = ('--device-key', f'file:{key_file}')

    unredacted = run_cli('tg_appstore_decrypt', backup, *args, env=env)
    redacted = run_cli('tg_appstore_decrypt', backup, *args, '--redact', env=env)

    assert unredacted.returncode == redacted.returncode == 0
    assert str(blocked_table) in unredacted.stdout + unredacted.stderr
    output = redacted.stdout + redacted.stderr
    assert 'private snapshot marker' not in output, output
    assert 'Cannot export decrypted table' in output
    assert (blocked_table.parent / 'ft41_content.json').is_file()
    assert blocked_table.is_dir()


def test_redacted_parse_keeps_history_read_error_out_of_console(tmp_path):
    backup = make_v2_backup(tmp_path / 'private snapshot marker')
    unreadable_history = tmp_path / 'tg_private previous/parsed_data/account-1/messages.json'
    unreadable_history.mkdir(parents=True)
    key_file = tmp_path / 'key.txt'
    key_file.write_text(DEVICE_KEY.hex())
    env = {**os.environ, 'TG_SECURITY_TOOL': keychain_tool(tmp_path, 'exit 99\n')}
    args = ('--device-key', f'file:{key_file}')

    unredacted = run_cli('postbox_parser', backup, *args, env=env)
    redacted = run_cli('postbox_parser', backup, *args, '--redact', env=env)

    assert unredacted.returncode == redacted.returncode == 0
    assert str(unreadable_history) in unredacted.stdout + unredacted.stderr
    output = redacted.stdout + redacted.stderr
    assert 'tg_private previous' not in output, output
    assert 'Cannot read or write account history diff' in output
    assert json.loads((backup / 'parsed_data/summary.json').read_text())['total_messages'] == 1
    assert unreadable_history.is_dir()


@pytest.mark.parametrize(('module', 'stage_dir', 'summary_name', 'kind'), [
    ('tg_appstore_decrypt', 'decrypted_data', 'decrypt_summary.json', 'decrypted'),
    ('postbox_parser', 'parsed_data', 'summary.json', 'parsed'),
    ('paired', 'decrypted_data', 'decrypt_summary.json', 'decrypted'),
    ('paired', 'parsed_data', 'summary.json', 'parsed'),
])
@pytest.mark.parametrize('boundary', ['directory', 'summary'])
def test_redacted_cli_reports_stage_io_failure_without_traceback(tmp_path, module, stage_dir, summary_name, kind, boundary):
    backup = make_v2_backup(tmp_path / 'private snapshot marker')
    output = backup / stage_dir
    if boundary == 'directory':
        blocker = output
        blocker.write_text('not a directory')
        diagnostic = f'Cannot create {kind} output directory'
    else:
        blocker = output / summary_name
        blocker.mkdir(parents=True)
        diagnostic = f'Cannot write {kind} summary'
    key_file = tmp_path / 'key.txt'
    key_file.write_text(DEVICE_KEY.hex())
    env = {**os.environ, 'TG_SECURITY_TOOL': keychain_tool(tmp_path, 'exit 99\n')}
    args = ['--device-key', f'file:{key_file}']
    if module == 'paired':
        module = 'tg_appstore_decrypt'
        args += ['--parse-postbox']

    redacted = run_cli(module, backup, *args, '--redact', env=env)
    unredacted = run_cli(module, backup, *args, env=env)

    assert redacted.returncode == unredacted.returncode == 1
    output_text = redacted.stdout + redacted.stderr
    assert 'private snapshot marker' not in output_text, output_text
    assert 'Traceback' not in output_text
    assert diagnostic in output_text
    assert str(blocker) in unredacted.stdout + unredacted.stderr
    if boundary == 'directory':
        assert blocker.read_text() == 'not a directory'
    else:
        assert blocker.is_dir()


def test_decrypt_cli_opens_v2_snapshot_with_device_key_file(tmp_path):
    backup = make_v2_backup(tmp_path)
    key_file = tmp_path / 'device-key.txt'
    key_file.write_text(DEVICE_KEY.hex() + '\n')

    result = run_cli('tg_appstore_decrypt', backup, '--device-key', f'file:{key_file}', '--output', str(tmp_path / 'out'))

    assert result.returncode == 0, result.stderr
    assert json.loads((tmp_path / 'out/account-1/sentinel.json').read_text()) == [{'value': 'v2 synthetic row'}]


@pytest.mark.parametrize('module', KEY_CLIS)
def test_key_cli_reads_the_device_key_from_the_keychain_when_given_none(tmp_path, module):
    """With a v2 envelope and no --device-key, the tools read the key from the
    Keychain of the Mac that runs Telegram, so the usual case needs no key file."""
    backup = make_v2_backup(tmp_path)
    # The stand-in checks every argument the reader has to send, so a wrong one fails the read.
    tool = keychain_tool(tmp_path, (
        '[ "$1" = find-generic-password ] || exit 2\n'
        '[ "$2" = -s ] && [ "$3" = org.telegram.database.device-key.v1 ] || exit 2\n'
        '[ "$4" = -a ] && [ "$5" = profile.stable ] || exit 2\n'
        '[ "$6" = -w ] || exit 2\n'
        f'printf "%s\\n" {DEVICE_KEY.hex()}\n'))
    result = run_cli(module, backup, env={**os.environ, 'TG_SECURITY_TOOL': tool})

    assert result.returncode == 0, result.stdout + result.stderr
    if module == 'tg_appstore_decrypt':
        assert 'Database opened' in result.stdout, result.stdout
    else:
        summary = json.loads((backup / 'parsed_data/summary.json').read_text())
        # summary.json is written after an account error too, so look at what was parsed.
        assert 'error' not in summary['accounts']['1'], summary
        assert summary['total_messages'] == 1, summary
        assert (backup / 'parsed_data/account-1/messages_fts.json').exists(), result.stdout + result.stderr


def test_decrypt_cli_still_names_the_key_when_the_keychain_has_no_key(tmp_path):
    backup = make_v2_backup(tmp_path)
    tool = keychain_tool(tmp_path, 'exit 36\n')

    result = run_cli('tg_appstore_decrypt', backup, env={**os.environ, 'TG_SECURITY_TOOL': tool})

    output = result.stdout + result.stderr
    assert result.returncode == 1
    assert 'needs the device key' in output
    assert 'interaction is not allowed' in output
    assert 'logged-in Terminal on the source Mac' in output
    assert 'device-key.txt' in output


def test_keychain_reader_calls_the_system_tool_by_absolute_path(monkeypatch):
    """A program called `security` earlier on PATH must not receive the Keychain request."""
    import subprocess as subprocess_module
    import tool.tg_appstore_decrypt as decrypt
    calls = []

    def run(argv, **kwargs):
        calls.append(list(argv))
        return subprocess_module.CompletedProcess(argv, 0, b'', b'')
    monkeypatch.delenv('TG_KEYCHAIN_PROFILE', raising=False)
    monkeypatch.setattr(subprocess_module, 'run', run)
    monkeypatch.setenv('PATH', '/nonexistent-bin')
    # The tool path is read at import, so an inherited override is removed here.
    monkeypatch.setattr(decrypt, 'SECURITY_TOOL', '/usr/bin/security')

    assert decrypt.read_device_key_from_keychain() == ''
    assert calls == [['/usr/bin/security', 'find-generic-password',
                      '-s', 'org.telegram.database.device-key.v1', '-a', 'profile.stable', '-w']]


def test_decrypt_cli_names_the_missing_device_key(tmp_path):
    backup = make_v2_backup(tmp_path)
    tool = keychain_tool(tmp_path, 'exit 44\n')

    result = run_cli('tg_appstore_decrypt', backup, '--output', str(tmp_path / 'out'),
                     env={**os.environ, 'TG_SECURITY_TOOL': tool})

    assert result.returncode == 1
    assert 'needs the device key' in result.stdout + result.stderr
    assert 'device-key.txt' in result.stdout


@pytest.mark.parametrize('module', KEY_CLIS)
@pytest.mark.parametrize(('case', 'message'), [
    ('missing_device_file', 'device-key file'),
    ('missing_envelope', 'No .tempkeyEncrypted or .tempkeyEncrypted.v2 found'),
    ('missing_explicit', 'envelope'),
    ('bad_hex', '--device-key must be 64 hex characters'),
    ('wrong_key', 'v2 envelope does not belong to this device key'),
    ('wrong_passcode', 'v2 envelope authentication failed'),
])
def test_key_cli_reports_one_error_without_traceback(tmp_path, module, case, message):
    backup = make_v2_backup(tmp_path)
    envelope = backup / '.tempkeyEncrypted.v2'
    key_file = tmp_path / 'fixture device-key.txt'
    key_file.write_text(DEVICE_KEY.hex() + '\n')
    if case == 'wrong_passcode':
        envelope.write_bytes(seal(DB_KEY + DB_SALT, passcode=PASSCODE))
    args = ['--device-key', f'file:{key_file}']
    control = run_cli(module, backup, *args, '--password', PASSCODE.decode())
    assert 'Database opened' in control.stdout, control.stdout + control.stderr
    assert control.returncode == 0, control.stderr

    if case == 'missing_device_file':
        key_file.unlink()
    elif case == 'missing_envelope':
        envelope.unlink()
    elif case == 'missing_explicit':
        args += ['--tempkey', str(tmp_path / 'missing-envelope.v2')]
    elif case == 'bad_hex':
        key_file.write_text('g' * 64)
    elif case == 'wrong_key':
        key_file.write_text((bytes([9]) * 32).hex())
    elif case == 'wrong_passcode':
        args += ['--password', 'not-the-synthetic-passcode']

    result = run_cli(module, backup, *args)
    output = result.stdout + result.stderr
    errors = [line for line in output.splitlines() if line.startswith('ERROR:')]
    assert len(errors) == 1, output
    assert message in errors[0], output
    assert 'Traceback' not in output
    assert result.returncode == 1
    if case == 'missing_device_file':
        assert str(key_file) in errors[0]


@pytest.mark.parametrize('module', KEY_CLIS)
def test_key_cli_redacts_missing_device_key_path(tmp_path, module):
    backup = make_v2_backup(tmp_path)
    key_file = tmp_path / 'private-device-file.txt'
    key_file.write_text(DEVICE_KEY.hex())
    args = ('--redact', '--device-key', f'file:{key_file}')
    control = run_cli(module, backup, *args)
    assert 'Database opened' in control.stdout, control.stdout + control.stderr
    assert control.returncode == 0, control.stderr

    key_file.unlink()
    result = run_cli(module, backup, *args)
    output = result.stdout + result.stderr
    assert key_file.name not in output, output
    assert 'ERROR:' in output and 'device-key file' in output, output
    assert result.returncode == 1


@pytest.mark.parametrize('module', KEY_CLIS)
@pytest.mark.parametrize('explicit', [True, False], ids=['explicit', 'discovered'])
def test_key_cli_uses_envelope_magic_not_suffix(tmp_path, module, explicit):
    backup = make_v2_backup(tmp_path)
    envelope = backup / '.tempkeyEncrypted.v2'
    renamed = backup / ('renamed-key' if explicit else '.tempkeyEncrypted')
    if explicit:
        renamed.write_bytes(envelope.read_bytes())
        envelope.write_bytes(b'not the explicit envelope')
    else:
        envelope.rename(renamed)
    args = ['--device-key', DEVICE_KEY.hex()]
    if explicit:
        args += ['--tempkey', str(renamed)]

    result = run_cli(module, backup, *args)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'Database opened' in result.stdout, result.stdout + result.stderr


@pytest.fixture
def password_backup(tmp_path):
    backup = make_v2_backup(tmp_path)
    password_file = tmp_path / 'local passcode.txt'
    passcode = ' file:synthetic-é\r\n '
    password_file.write_bytes(passcode.encode('utf-8'))
    (backup / '.tempkeyEncrypted.v2').write_bytes(seal(DB_KEY + DB_SALT, passcode=passcode.encode('utf-8')))
    return backup, password_file, passcode


@pytest.mark.parametrize('module', KEY_CLIS)
def test_key_cli_accepts_password_file(module, password_backup):
    backup, password_file, passcode = password_backup
    args = ('--device-key', DEVICE_KEY.hex())
    control = run_cli(module, backup, *args, '--password', passcode)
    assert 'Database opened' in control.stdout, control.stdout + control.stderr
    assert control.returncode == 0, control.stderr

    result = run_cli(module, backup, *args, '--password-file', str(password_file))
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'Database opened' in result.stdout, result.stdout + result.stderr


def test_launcher_backup_redacts_returned_path_but_keeps_unredacted_output(tmp_path):
    fake_root = tmp_path / 'synthetic repo'
    (fake_root / 'apps/tool').mkdir(parents=True)
    (fake_root / 'apps/api').mkdir()
    (fake_root / 'apps/tool/tg_appstore_decrypt.py').touch()
    (fake_root / 'apps/tool/postbox_parser.py').touch()
    fake_backup = fake_root / 'apps/tool/tg-backup.sh'
    fake_backup.write_text('#!/bin/bash\\necho "Location: $1"\\n')
    fake_backup.chmod(0o700)
    fake_launcher = fake_root / 'tg-viewer'
    fake_launcher.write_text((REPO_ROOT / 'tg-viewer').read_text())
    fake_launcher.chmod(0o700)
    output_path = tmp_path / 'private backup parent'

    redacted = subprocess.run(
        [str(fake_launcher), 'backup', str(output_path), '--redact'],
        capture_output=True, text=True, check=False,
    )
    unredacted = subprocess.run(
        [str(fake_launcher), 'backup', str(output_path)],
        capture_output=True, text=True, check=False,
    )

    assert redacted.returncode == 0, redacted.stdout + redacted.stderr
    assert str(output_path) not in redacted.stdout + redacted.stderr
    assert '<path>' in redacted.stdout
    assert unredacted.returncode == 0, unredacted.stdout + unredacted.stderr
    assert str(output_path) in unredacted.stdout


def test_launcher_redacts_missing_device_key_path(tmp_path):
    backup = make_v2_backup(tmp_path / 'private snapshots')
    key_file = tmp_path / 'private-device-file.txt'
    key_file.write_text(DEVICE_KEY.hex())
    command = [str(REPO_ROOT / 'tg-viewer'), 'decrypt', str(backup), '--redact', '--device-key', f'file:{key_file}']
    env = {**os.environ, 'PATH': f'{Path(sys.executable).parent}{os.pathsep}{os.environ["PATH"]}'}
    control = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, env=env)
    assert 'Database opened' in control.stdout, control.stdout + control.stderr
    assert control.returncode == 0, control.stderr

    key_file.unlink()
    result = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, env=env)
    output = result.stdout + result.stderr
    assert key_file.name not in output, output
    assert 'private snapshots' not in output, output
    assert 'Device key file not found' in output, output
    assert result.returncode == 1


@pytest.mark.parametrize(('command', 'module'), tuple(zip(('decrypt', 'parse'), KEY_CLIS)))
def test_launcher_passes_relative_password_file_without_passcode(tmp_path, command, module, password_backup):
    backup, password_file, passcode = password_backup
    key_file = tmp_path / 'device key.txt'
    key_file.write_text(DEVICE_KEY.hex())
    argv = tmp_path / 'argv.txt'
    fake_venv = tmp_path / 'fake-venv'
    (fake_venv / 'bin').mkdir(parents=True)
    python = fake_venv / 'bin' / 'python3'
    python.write_text('#!/bin/bash\nprintf "%s\\n" "$@" > "$TG_TEST_ARGV"\n'
                      f'exec {shlex.quote(sys.executable)} "$@"\n')
    python.chmod(0o700)

    result = subprocess.run(
        [str(REPO_ROOT / 'tg-viewer'), command, backup.name, '--device-key', f'file:{key_file.name}',
         '--password-file', password_file.name],
        cwd=tmp_path, capture_output=True, text=True,
        env={**os.environ, 'PATH': f'{Path(sys.executable).parent}{os.pathsep}{os.environ["PATH"]}',
             'TG_TEST_ARGV': str(argv), 'TG_VENV_DIR': str(fake_venv)},
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert 'Database opened' in result.stdout, result.stdout + result.stderr
    assert passcode not in result.stdout + result.stderr
    assert argv.read_text().splitlines() == [
        '-m', f'tool.{module}', str(backup.resolve()), '--device-key', f'file:{key_file.resolve()}',
        '--password-file', str(password_file.resolve()),
    ]


@pytest.mark.parametrize('command', ('decrypt', 'parse'))
def test_launcher_expands_tilde_in_device_key_file(tmp_path, command):
    """The documented key reference is file:~/.tg-viewer/device-key.txt. A tilde
    inside an argument value is never expanded by the shell, so the launcher has
    to expand it or the documented command reports a missing key file."""
    backup = make_v2_backup(tmp_path)
    home = tmp_path / 'home'
    key_dir = home / '.tg-viewer'
    key_dir.mkdir(parents=True)
    key_file = key_dir / 'device-key.txt'
    key_file.write_text(DEVICE_KEY.hex() + '\n')
    result = subprocess.run(
        [str(REPO_ROOT / 'tg-viewer'), command, backup.name, '--account', '1',
         '--device-key', 'file:~/.tg-viewer/device-key.txt'],
        cwd=tmp_path, capture_output=True, text=True,
        env={**os.environ, 'HOME': str(home), 'PATH': f'{Path(sys.executable).parent}{os.pathsep}{os.environ["PATH"]}'},
    )

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    if command == 'decrypt':
        assert 'Database opened' in output, output
    else:
        assert (backup / 'parsed_data/summary.json').exists(), output


def test_launcher_expands_tilde_in_password_file(tmp_path, password_backup):
    backup, password_file, passcode = password_backup
    home = tmp_path / 'home'
    secret_dir = home / '.tg-viewer'
    secret_dir.mkdir(parents=True)
    moved = secret_dir / 'passcode.txt'
    password_file.rename(moved)
    result = subprocess.run(
        [str(REPO_ROOT / 'tg-viewer'), 'decrypt', backup.name, '--device-key', DEVICE_KEY.hex(),
         '--password-file', '~/.tg-viewer/passcode.txt'],
        cwd=tmp_path, capture_output=True, text=True,
        env={**os.environ, 'HOME': str(home), 'PATH': f'{Path(sys.executable).parent}{os.pathsep}{os.environ["PATH"]}'},
    )

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert 'Database opened' in output, output


def test_launcher_uses_project_venv_when_path_python_lacks_dependencies(tmp_path):
    """`./tg-viewer setup` installs the Python deps into .venv and the README
    tells the user to activate it. When the venv is not active, the interpreter
    found first on PATH may lack `cryptography`, and decrypt then dies with a
    traceback instead of using the interpreter setup created."""
    backup = make_v2_backup(tmp_path)
    key_file = tmp_path / 'device-key.txt'
    key_file.write_text(DEVICE_KEY.hex())
    # A fake system interpreter that fails like one without the deps.
    fake_bin = tmp_path / 'fakebin'
    fake_bin.mkdir()
    (fake_bin / 'python3').write_text('#!/bin/sh\necho "fake python3 has no cryptography" >&2\nexit 1\n')
    (fake_bin / 'python3').chmod(0o700)
    # A real venv layout: the base interpreter, pyvenv.cfg, and a lib directory
    # pointing at the site-packages of the interpreter running the tests.
    venv_dir = tmp_path / 'venv'
    venv_bin = venv_dir / 'bin'
    venv_bin.mkdir(parents=True)
    base = Path(sys.base_prefix) / 'bin' / f'python{sys.version_info[0]}.{sys.version_info[1]}'
    (venv_bin / 'python3').symlink_to(base)
    (venv_dir / 'pyvenv.cfg').write_text(
        f'home = {Path(sys.base_prefix) / "bin"}\n'
        'include-system-site-packages = false\n'
        f'version = {sys.version.split()[0]}\n')
    (venv_dir / 'lib').symlink_to(Path(sys.prefix) / 'lib', target_is_directory=True)

    result = subprocess.run(
        [str(REPO_ROOT / 'tg-viewer'), 'decrypt', backup.name, '--device-key', f'file:{key_file}'],
        cwd=tmp_path, capture_output=True, text=True,
        env={**os.environ, 'PATH': f'{fake_bin}{os.pathsep}{os.environ["PATH"]}',
             'TG_VENV_DIR': str(venv_dir)},
    )

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert 'fake python3 has no cryptography' not in output, output
    assert 'Database opened' in output, output


@pytest.mark.parametrize('tilde_name', ('~otheruser/device-key.txt', '~device-key.txt'))
def test_launcher_does_not_treat_a_literal_tilde_name_as_home(tmp_path, tilde_name):
    """Only `~` and `~/` name the home directory. A key reference such as
    file:~otheruser/key.txt or file:~key.txt is not a path below $HOME, so the
    launcher must not open $HOME/otheruser/key.txt or $HOME/key.txt instead."""
    backup = make_v2_backup(tmp_path)
    home = tmp_path / 'home'
    (home / 'otheruser').mkdir(parents=True)
    # A different key sits where a wrong expansion would look, and a file of
    # that name sits in the current directory, where the reference points.
    (home / 'otheruser' / 'device-key.txt').write_text(bytes(32).hex() + '\n')
    (home / 'device-key.txt').write_text(bytes(32).hex() + '\n')
    key_file = tmp_path / tilde_name
    key_file.parent.mkdir(parents=True, exist_ok=True)
    key_file.write_text(DEVICE_KEY.hex() + '\n')

    result = subprocess.run(
        [str(REPO_ROOT / 'tg-viewer'), 'decrypt', backup.name, '--account', '1',
         '--device-key', f'file:{tilde_name}'],
        cwd=tmp_path, capture_output=True, text=True,
        env={**os.environ, 'HOME': str(home), 'PATH': f'{Path(sys.executable).parent}{os.pathsep}{os.environ["PATH"]}'},
    )

    output = result.stdout + result.stderr
    # The wrong file holds a different key, so a wrong expansion fails the MAC check.
    assert result.returncode == 0, output
    assert 'Database opened' in output, output
    assert str(home) not in output, output


def test_launcher_reports_a_tilde_name_without_home_prefix(tmp_path):
    """file:~key.txt with no such file in the current directory names the
    literal path, so the error must mention that path, not a path under $HOME."""
    backup = make_v2_backup(tmp_path)
    home = tmp_path / 'home'
    home.mkdir()
    (home / 'key.txt').write_text(DEVICE_KEY.hex() + '\n')

    result = subprocess.run(
        [str(REPO_ROOT / 'tg-viewer'), 'decrypt', backup.name, '--account', '1', '--device-key', 'file:~key.txt'],
        cwd=tmp_path, capture_output=True, text=True,
        env={**os.environ, 'HOME': str(home), 'PATH': f'{Path(sys.executable).parent}{os.pathsep}{os.environ["PATH"]}'},
    )

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    assert 'Device key file not found: ~key.txt' in output, output
    assert str(home) not in output, output


def test_launcher_reports_missing_python_instead_of_exiting_silently(tmp_path):
    """With neither a project venv nor python3 on PATH, the launcher used to
    exit during its start-up lines: `command -v` fails under errexit, before
    any command or option is parsed. It has to report what is missing."""
    empty_bin = tmp_path / 'emptybin'
    empty_bin.mkdir()
    # The test runner's own PATH holds its interpreter. Strip every directory
    # that provides a python3, so the result does not depend on the machine.
    base_path = os.pathsep.join(
        p for p in os.environ['PATH'].split(os.pathsep) if p and not (Path(p) / 'python3').exists())

    for arguments in (['help'], ['decrypt', 'backup'], ['unknown-command']):
        result = subprocess.run(
            [str(REPO_ROOT / 'tg-viewer'), *arguments],
            cwd=tmp_path, capture_output=True, text=True,
            env={**os.environ, 'PATH': f'{empty_bin}{os.pathsep}{base_path}',
                 'TG_VENV_DIR': str(tmp_path / 'no-venv'), 'BASH_ENV': '/dev/null'},
        )

        output = result.stdout + result.stderr
        assert result.returncode == 1, arguments
        assert 'Python 3.11 or newer is required' in output, arguments


@pytest.mark.parametrize(('version', 'accepted'), [('3.10.14', False), ('3.11.9', True), ('3.12.16', True)])
def test_launcher_checks_the_version_of_the_interpreter_it_runs(tmp_path, version, accepted):
    """The launcher runs the version expression on the interpreter it found. The
    stand-in answers it from the version it is given, so a check that ignores
    the version accepts 3.10 as well."""
    backup = make_v2_backup(tmp_path)
    key_file = tmp_path / 'device-key.txt'
    key_file.write_text(DEVICE_KEY.hex())
    bin_dir = tmp_path / 'some-venv' / 'bin'
    bin_dir.mkdir(parents=True)
    # A stand-in interpreter. The launcher's check is `-c <program>`, and the
    # program is the one thing the stand-in must judge: it holds the version
    # threshold the launcher asks for, so a lowered or missing threshold shows.
    (bin_dir / 'python3').write_text(
        '#!/bin/sh\n'
        '[ "$1" = -c ] || exit 0\n'
        f'version={version}\n'
        'program="$2"\n'
        'major=${version%%.*}; rest=${version#*.}; minor=${rest%%.*}\n'
        '[ "$program" = "import sys; raise SystemExit(sys.version_info < (3, 11))" ] || exit 2\n'
        'if [ "$major" -gt 3 ] || { [ "$major" -eq 3 ] && [ "$minor" -ge 11 ]; }; then exit 0; fi\n'
        'exit 1\n')
    (bin_dir / 'python3').chmod(0o700)

    # `webui` checks dependencies before it reads anything. The data directory
    # it is given does not exist, so the check runs and the command then stops
    # with its own "not found" error, which is the proof that the check passed.
    result = subprocess.run(
        [str(REPO_ROOT / 'tg-viewer'), 'webui', str(tmp_path / 'missing')],
        cwd=tmp_path, capture_output=True, text=True,
        env={**os.environ, 'TG_VENV_DIR': str(bin_dir.parent)},
    )

    output = result.stdout + result.stderr
    if accepted:
        assert 'Missing dependencies' not in output, output
        assert 'Data directory not found' in output, output
    else:
        assert result.returncode == 1, output
        assert 'python3 >= 3.11' in output, output
        assert str(bin_dir / 'python3') in output, output


def _daemon_cycle(backup, *extra):
    """Run the daemon's decrypt + parse step the way daemon_loop does."""
    from pathlib import Path
    from tool.tg_daemon import _run_decrypt_and_parse
    return _run_decrypt_and_parse(Path(__file__).resolve().parents[3], backup, list(extra))


def test_daemon_forwards_device_key_to_decrypt_and_parse(tmp_path):
    backup = make_v2_backup(tmp_path)
    key_file = tmp_path / 'device-key.txt'
    key_file.write_text(DEVICE_KEY.hex() + '\n')

    assert _daemon_cycle(backup, '--device-key', f'file:{key_file}')
    assert (backup / 'parsed_data/summary.json').exists()


def test_daemon_forwards_passcode_to_decrypt_and_parse(tmp_path):
    backup = make_v2_backup(tmp_path)
    (backup / '.tempkeyEncrypted.v2').write_bytes(seal(DB_KEY + DB_SALT, passcode=PASSCODE))

    assert _daemon_cycle(backup, '--device-key', DEVICE_KEY.hex(), '--password', PASSCODE.decode())


def _daemon_cycle_output(monkeypatch, tmp_path, keychain_body):
    """Run one daemon decrypt + parse step with a Keychain stand-in and captured tool output."""
    from unittest import mock
    import tool.tg_daemon as tg_daemon
    real_run = tg_daemon.subprocess.run
    results = []

    def run(argv, **kwargs):
        kwargs['capture_output'] = True
        kwargs['text'] = True
        results.append(real_run(argv, **kwargs))
        return results[-1]
    monkeypatch.setenv('TG_SECURITY_TOOL', keychain_tool(tmp_path, keychain_body))
    monkeypatch.setattr(tg_daemon.subprocess, 'run', run)
    return results


@pytest.mark.parametrize(('keychain_body', 'reason'), [
    ('exit 44\n', 'needs the device key'),
    (f'printf "%s\\n" {bytes(32).hex()}\n', 'does not belong to this device key'),
])
def test_daemon_fails_on_v2_snapshot_without_a_matching_key(tmp_path, monkeypatch, keychain_body, reason):
    """A missing or wrong Keychain key fails the cycle for that reason; parse does not run on a failed decrypt."""
    backup = make_v2_backup(tmp_path)
    results = _daemon_cycle_output(monkeypatch, tmp_path, keychain_body)

    assert not _daemon_cycle(backup)

    assert [result.args[2] for result in results] == ['tool.tg_appstore_decrypt']
    assert results[0].returncode == 1
    assert reason in results[0].stdout + results[0].stderr
    assert not (backup / 'parsed_data').exists()


def test_daemon_cli_makes_a_relative_device_key_file_absolute(tmp_path, monkeypatch):
    """The daemon runs the tools from apps/, so a key file path relative to the
    caller has to be resolved before the change of directory. The backup step is
    replaced, so the cycle works on the prepared snapshot only."""
    snapshots = tmp_path / 'snapshots'
    backup = make_v2_backup(snapshots / 'tg_1')
    key_file = tmp_path / 'device-key.txt'
    key_file.write_text(DEVICE_KEY.hex() + '\n')
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        'sys.argv',
        ['tg_daemon', '--dest', str(snapshots), '--repo', str(Path(__file__).resolve().parents[3]),
         '--device-key', f'file:{key_file.name}', '--interval', '0', '--once'],
    )
    import tool.tg_daemon as tg_daemon
    monkeypatch.setattr(tg_daemon, '_run_backup_with_link_dest', lambda *args, **kwargs: backup)

    with mock.patch.object(tg_daemon.subprocess, 'run', wraps=tg_daemon.subprocess.run) as spy:
        tg_daemon.main()

    resolved = f'file:{key_file.resolve()}'
    assert [call.args[0] for call in spy.call_args_list] == [
        [sys.executable, '-m', 'tool.tg_appstore_decrypt', str(backup), '--device-key', resolved, '--parse-postbox'],
    ]
    assert (backup / 'parsed_data/summary.json').exists()


def test_daemon_cli_forwards_relative_password_file(tmp_path, monkeypatch, password_backup):
    from tool import tg_daemon

    backup, password_file, _ = password_backup
    key_file = tmp_path / 'device-key.txt'
    key_file.write_text(DEVICE_KEY.hex())
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        'sys.argv',
        ['tg_daemon', '--dest', str(tmp_path), '--repo', str(REPO_ROOT), '--interval', '0', '--once',
         '--device-key', f'file:{key_file}', '--password-file', password_file.name],
    )
    monkeypatch.setattr(tg_daemon, '_run_backup_with_link_dest', lambda *args, **kwargs: backup)

    with mock.patch.object(tg_daemon.subprocess, 'run', wraps=tg_daemon.subprocess.run) as spy:
        try:
            tg_daemon.main()
        except SystemExit as exc:
            pytest.fail(f'daemon did not process the synthetic backup: exit {exc.code}')

    args = ['--device-key', f'file:{key_file}', '--password-file', str(password_file.resolve())]
    assert [call.args[0] for call in spy.call_args_list] == [
        [sys.executable, '-m', 'tool.tg_appstore_decrypt', str(backup), *args, '--parse-postbox'],
    ]
    messages = json.loads((backup / 'parsed_data/account-1/all_messages.json').read_text())
    assert [message['text'] for message in messages] == ['synthetic parsed text']


def test_daemon_loop_passes_key_arguments_to_its_decrypt_step(tmp_path, monkeypatch):
    """daemon_loop has to hand the key arguments on to its own decrypt and parse step."""
    snapshots = tmp_path / 'snapshots'
    backup = make_v2_backup(snapshots / 'tg_1')
    import tool.tg_daemon as tg_daemon
    monkeypatch.setattr(tg_daemon, '_run_backup_with_link_dest', lambda *args, **kwargs: backup)
    seen = []

    def fake_step(repo_root, backup_dir, extra_args=None, redact=False):
        seen.append(extra_args)
        return True

    monkeypatch.setattr(tg_daemon, '_run_decrypt_and_parse', fake_step)
    tg_daemon.daemon_loop(
        Path(__file__).resolve().parents[3], snapshots, interval_seconds=0, max_cycles=1,
        extra_args=['--device-key', 'ab'],
    )

    assert seen == [['--device-key', 'ab']]


def test_continuous_daemon_retries_after_failed_pair(tmp_path, monkeypatch):
    from tool import tg_daemon

    attempts = []
    monkeypatch.setattr(tg_daemon, '_running', True)
    monkeypatch.setattr(tg_daemon.signal, 'signal', lambda *_: None)
    monkeypatch.setattr(tg_daemon, '_run_backup_with_link_dest', lambda *_, **__: tmp_path / 'tg_fixture')

    def run_pair(*_, **__):
        attempts.append(1)
        if len(attempts) == 2:
            monkeypatch.setattr(tg_daemon, '_running', False)
            return True
        return False

    monkeypatch.setattr(tg_daemon, '_run_decrypt_and_parse', run_pair)
    tg_daemon.daemon_loop(REPO_ROOT, tmp_path, interval_seconds=0)

    assert len(attempts) == 2


def test_daemon_cli_redacts_the_errors_of_its_decrypt_step(tmp_path, monkeypatch, capsys):
    """`tg-viewer daemon --redact` used to leave the decrypt step unredacted, so a
    missing key or passcode file was reported with its full path."""
    import tool.tg_daemon as tg_daemon
    snapshots = tmp_path / 'snapshots'
    backup = make_v2_backup(snapshots / 'tg_2026-01-02_03-04-05')
    secret_dir = tmp_path / 'private secrets'
    secret_dir.mkdir()
    missing_key = secret_dir / 'device-key.txt'
    monkeypatch.setattr(tg_daemon, '_run_backup_with_link_dest', lambda *args, **kwargs: backup)
    monkeypatch.setattr('sys.argv', [
        'tg_daemon', '--dest', str(snapshots), '--repo', str(REPO_ROOT), '--interval', '0', '--once',
        '--device-key', f'file:{missing_key}', '--redact'])

    with pytest.raises(SystemExit) as exit_info:
        tg_daemon.main()

    assert exit_info.value.code == 1
    daemon_log = capsys.readouterr().out
    # The decrypt step ran and its error reached the log, without the path in it.
    assert 'tool.tg_appstore_decrypt failed (rc=1)' in daemon_log, daemon_log
    assert 'Cannot read --device-key file' in daemon_log, daemon_log
    assert 'tg_2026-01-02_03-04-05' not in daemon_log, daemon_log
    assert str(secret_dir) not in daemon_log, daemon_log
    assert 'private secrets' not in daemon_log, daemon_log
    assert 'device-key.txt' not in daemon_log, daemon_log


@pytest.mark.parametrize('backup_fails', [True, False])
def test_daemon_redacts_the_backup_step_and_its_own_messages(tmp_path, monkeypatch, capsys, backup_fails):
    """With --redact the backup step runs redacted too, and the daemon's own log
    lines mask snapshot names: the daemon log is a file that outlives the terminal."""
    import tool.tg_daemon as tg_daemon
    dest = tmp_path / 'tg_continuous'
    secret_dir = tmp_path / 'private secrets'
    secret_dir.mkdir()
    monkeypatch.setattr(tg_daemon, '_run_decrypt_and_parse', lambda *args, **kwargs: True)
    calls = []

    def run(argv, **kwargs):
        calls.append((list(argv), kwargs.get('env')))
        if argv[0].endswith('tg-backup.sh'):
            if backup_fails:
                return subprocess.CompletedProcess(
                    argv, 1, '',
                    f'rsync: link_stat {secret_dir}/tg_x failed: No such file or directory (2)\n'
                    f'rsync warning: private name {secret_dir}/secret file.txt not retried\n',
                )
            (dest / 'tg_2026-01-02_03-04-05').mkdir(parents=True)
            return subprocess.CompletedProcess(argv, 0, '', '')
        raise AssertionError(f'unexpected command {argv}')
    monkeypatch.setattr(tg_daemon.subprocess, 'run', run)

    tg_daemon.daemon_loop(
        repo_root=REPO_ROOT, dest_root=dest, interval_seconds=0, max_cycles=1,
        extra_args=['--redact'], redact=True)

    daemon_log = capsys.readouterr().out
    assert [env['TG_REDACT'] for _, env in calls] == ['1']
    if backup_fails:
        assert 'rsync: link_stat' not in daemon_log, daemon_log
        assert 'private name' not in daemon_log, daemon_log
    assert str(REPO_ROOT) not in daemon_log, daemon_log
    assert str(dest) not in daemon_log, daemon_log
    assert str(secret_dir) not in daemon_log, daemon_log
    if backup_fails:
        assert 'backup failed' in daemon_log, daemon_log
        # Safe failure reasons survive while rsync filenames and mixed tails do not.
        assert 'rsync reason: No such file or directory' in daemon_log, daemon_log
        assert 'tg_x' not in daemon_log, daemon_log
        assert calls[0][0][-2:] != ['--redact']
    else:
        assert 'tg_2026-01-02_03-04-05' not in daemon_log, daemon_log


def test_daemon_shows_the_backup_failure_reason_without_redaction(tmp_path, capsys):
    """Dropping the backup stderr is the price of --redact only; a normal run still
    names the file that rsync could not read."""
    dest = tmp_path / 'snapshots'
    reason = f'rsync: link_stat {dest}/private dir/my notes.txt failed: No such file or directory (2)\n'
    import tool.tg_daemon as tg_daemon
    with mock.patch.object(
            subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, '', reason)) as run:
        tg_daemon._run_backup_with_link_dest(REPO_ROOT / 'apps/tool/tg-backup.sh', dest, None)

    assert run.call_args.kwargs['env']['TG_REDACT'] == '0'
    assert reason.strip() in capsys.readouterr().out


def test_daemon_backup_step_is_not_redacted_by_the_callers_environment(tmp_path, monkeypatch, capsys):
    """A redaction flag set for a one-off run must not change what an installed daemon prints."""
    import tool.tg_daemon as tg_daemon
    dest = tmp_path / 'snapshots'
    monkeypatch.setenv('TG_REDACT', '1')
    seen = []
    monkeypatch.setattr(tg_daemon.subprocess, 'run', lambda argv, **kwargs: seen.append(kwargs['env']['TG_REDACT']) or
                        subprocess.CompletedProcess(argv, 1, '', ''))

    tg_daemon._run_backup_with_link_dest(REPO_ROOT / 'apps/tool/tg-backup.sh', dest, None)

    assert seen == ['0']


def test_daemon_masks_the_destination_name_in_its_cycle_line(tmp_path, monkeypatch, capsys):
    """`cycle #N: prev=<dest>` is written every cycle; with --redact the name of a
    user-chosen destination must not reach the log."""
    import tool.tg_daemon as tg_daemon
    dest = tmp_path / 'private-secrets'
    dest.mkdir()
    (dest / 'tg_2026-01-02_03-04-05').mkdir()
    monkeypatch.setattr(tg_daemon, '_run_decrypt_and_parse', lambda *args, **kwargs: True)
    monkeypatch.setattr(tg_daemon, '_run_backup_with_link_dest', lambda *args, **kwargs: None)

    tg_daemon.daemon_loop(
        repo_root=REPO_ROOT, dest_root=dest, interval_seconds=0, max_cycles=1,
        redact=True)

    daemon_log = capsys.readouterr().out
    assert 'cycle #1: prev=<backup>' in daemon_log, daemon_log
    assert 'tg_2026-01-02_03-04-05' not in daemon_log, daemon_log
    assert 'private-secrets' not in daemon_log, daemon_log
    assert str(REPO_ROOT) not in daemon_log, daemon_log


def test_daemon_reports_a_snapshot_directory_it_cannot_create_without_its_path(tmp_path, monkeypatch, capsys):
    """An unhandled OSError printed the destination path inside a traceback."""
    import tool.tg_daemon as tg_daemon
    blocker = tmp_path / 'private-secrets'
    blocker.write_text('not a directory')
    dest = blocker / 'tg_continuous'
    started = []
    monkeypatch.setattr(tg_daemon, '_run_backup_with_link_dest', lambda *args, **kwargs: started.append(1))

    with pytest.raises(SystemExit) as exit_info:
        tg_daemon.daemon_loop(
            repo_root=REPO_ROOT, dest_root=dest, interval_seconds=0, max_cycles=1, redact=True)

    daemon_log = capsys.readouterr().out
    assert exit_info.value.code == 1
    assert 'private-secrets' not in daemon_log, daemon_log
    assert 'cannot create the snapshot directory' in daemon_log, daemon_log
    assert started == []


def _launcher_spy(tmp_path, module):
    """A stand-in python3 that records what the launcher asks it to run."""
    fake_bin = tmp_path / 'fakebin'
    fake_bin.mkdir()
    calls = tmp_path / 'calls.txt'
    spy_name = module.removeprefix('tool.')
    (fake_bin / f'{spy_name}.py').write_text(
        'import json, sys\n'
        f'open({str(calls)!r}, "a").write(json.dumps(sys.argv[1:]) + "\\n")\n')
    (fake_bin / 'python3').write_text(
        '#!/bin/sh\n'
        f'exec "{sys.executable}" "{fake_bin / f"{spy_name}.py"}" "$@"\n')
    (fake_bin / 'python3').chmod(0o700)
    return fake_bin, calls


def _run_launcher(tmp_path, *args, venv=None, home=None, env_extra=None):
    fake_bin = tmp_path / 'fakebin'
    env = {**os.environ,
           'PATH': f'{fake_bin}{os.pathsep}{os.environ["PATH"]}',
           'TG_VENV_DIR': str(venv or tmp_path / 'missing-venv')}
    if home is not None:
        env['HOME'] = str(home)
    env.update(env_extra or {})
    return subprocess.run(
        [str(REPO_ROOT / 'tg-viewer'), *args], cwd=tmp_path, capture_output=True, text=True, env=env)


def test_launcher_forwards_the_device_key_to_the_launchd_installer(tmp_path):
    key_file = tmp_path / 'device key.txt'
    key_file.write_text(DEVICE_KEY.hex())
    fake_bin, calls = _launcher_spy(tmp_path, 'tool.launchd_install')

    result = _run_launcher(tmp_path, '--redact', 'install-launchd', '--device-key', f'file:{key_file}')

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    recorded = [json.loads(line) for line in calls.read_text().splitlines()]
    assert ['-m', 'tool.launchd_install', 'install', '--device-key', f'file:{key_file}', '--redact'] in recorded, output
    assert DEVICE_KEY.hex() not in output


def test_make_daemon_and_launchd_targets_forward_the_key(tmp_path):
    key_file = tmp_path / 'device key.txt'
    key_file.write_text('01' * 32)
    launcher = tmp_path / 'tg-viewer'
    launcher.write_text('#!/bin/bash\nprintf "%s\\n" "$@" >> "$0.args"\n')
    launcher.chmod(0o700)
    makefile = REPO_ROOT / 'Makefile'

    for target in ('daemon', 'install-launchd'):
        result = subprocess.run(
            ['make', '-s', '-f', str(makefile), target, f'DEVICE_KEY=file:{key_file}',
             f'PASSWORD_FILE={tmp_path / "pass code.txt"}', 'REDACT=1', f'TG={launcher}'],
            cwd=tmp_path, capture_output=True, text=True)
        assert result.returncode == 0, (target, result.stdout + result.stderr)

    assert (tmp_path / 'tg-viewer.args').read_text().splitlines() == [
        'daemon', '--device-key', f'file:{key_file}', '--password-file', str(tmp_path / 'pass code.txt'), '--redact',
        'install-launchd', '--device-key', f'file:{key_file}', '--password-file', str(tmp_path / 'pass code.txt'),
        '--redact']


def test_make_daemon_target_echoes_no_key_when_silent(tmp_path):
    """make prints each recipe line before it runs, with the key in it, unless the target is silent."""
    launcher = tmp_path / 'tg-viewer'
    launcher.write_text('#!/bin/bash\nexit 0\n')
    launcher.chmod(0o700)
    key = 'ab' * 32

    result = subprocess.run(
        ['make', '-f', str(REPO_ROOT / 'Makefile'), 'daemon', f'DEVICE_KEY={key}', f'TG={launcher}'],
        cwd=tmp_path, capture_output=True, text=True)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert key not in output


@pytest.mark.parametrize('target', ['full', 'decrypt', 'parse', 'import'])
def test_make_key_targets_echo_no_key(tmp_path, target):
    """make prints each recipe line before it runs; a target that expands the key has to be silent."""
    launcher = tmp_path / 'tg-viewer'
    launcher.write_text('#!/bin/bash\nprintf "%s\\n" "$@" >> "$0.args"\nexit 0\n')
    launcher.chmod(0o700)
    key = 'cd' * 32
    # `import` stops at its usage line without a source, before the key is ever expanded.
    source = tmp_path / 'account-7'
    source.mkdir()
    live = tmp_path / 'live container'
    live.mkdir()
    (live / '.tempkeyEncrypted.v2').write_bytes(b'TGKEY003 marker')
    make_args = {
        'import': {'SRC': source, 'TG_CONTAINER': live, 'IMPORT_DEST': tmp_path / 'stage'},
    }.get(target, {})

    result = subprocess.run(
        ['make', '-f', str(REPO_ROOT / 'Makefile'), target, 'DATA=./tg_x', f'DEVICE_KEY={key}', f'TG={launcher}',
         *[f'{name}={value}' for name, value in make_args.items()]],
        cwd=tmp_path, capture_output=True, text=True)

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    # The recipe ran past its usage and guard lines, where the key is in scope.
    if target == 'import':
        assert (tmp_path / 'stage/.tempkeyEncrypted.v2').read_bytes() == b'TGKEY003 marker'
        recorded = (tmp_path / 'tg-viewer.args').read_text().splitlines()
        assert any('--device-key' in line for line in recorded), recorded
    else:
        assert '--device-key' in (tmp_path / 'tg-viewer.args').read_text()
    assert key not in output


@pytest.fixture
def make_launcher(tmp_path):
    launcher = tmp_path / 'tg-viewer'
    launcher.write_text(
        f'#!{sys.executable}\n'
        'import json, os, sys\n'
        'with open("calls.jsonl", "a") as calls:\n'
        '    calls.write(json.dumps([sys.argv[1:], dict(os.environ)]) + "\\n")\n')
    launcher.chmod(0o700)

    def run(target, *assignments, env=None):
        cmd = ['make', '-f', str(REPO_ROOT / 'Makefile'), target, 'DATA=./exports',
               f'TG={launcher}', 'ACCOUNT=fixture', 'PORT=5050', 'HOST=127.0.0.1', 'REDACT=1',
               *assignments]
        result = subprocess.run(cmd, cwd=tmp_path, capture_output=True, text=True,
                                env={'PATH': os.defpath, **(env or {})})
        output = result.stdout + result.stderr
        assert result.returncode == 0, output
        calls = [json.loads(line) for line in (tmp_path / 'calls.jsonl').read_text().splitlines()]
        return calls, output

    return run


@pytest.fixture
def make_import_args(tmp_path):
    source = tmp_path / 'account-7'
    source.mkdir()
    container = tmp_path / 'fixture container'
    container.mkdir()
    (container / '.tempkeyEncrypted.v2').write_bytes(b'TGKEY003 marker')
    return (f'SRC={source}', f'TG_CONTAINER={container}', f'IMPORT_DEST={tmp_path / "stage"}')


@pytest.mark.parametrize('target', ['webui', 'dev', 'import'])
@pytest.mark.parametrize('input_source', ['environment', 'command-line'])
def test_make_ui_receives_only_non_secret_options(tmp_path, make_launcher, make_import_args, target, input_source):
    key = '3a' * 32
    password_file = str(tmp_path / 'synthetic passcode.txt')
    secrets = {'DEVICE_KEY': key, 'PASSWORD_FILE': password_file}
    env = {'TG_DEVICE_KEY': 'synthetic-inherited-key'}
    args = make_import_args if target == 'import' else ()
    if input_source == 'environment':
        env.update(secrets)
    else:
        args += tuple(f'{name}={value}' for name, value in secrets.items())
    calls, output = make_launcher(target, *args, env=env)

    common = ['--account', 'fixture', '--port', '5050', '--host', '127.0.0.1', '--redact']
    if target == 'import':
        assert [argv[0] for argv, _ in calls] == ['decrypt', 'parse', 'webui']
        assert (tmp_path / 'stage/.tempkeyEncrypted.v2').read_bytes() == b'TGKEY003 marker'
        ui = ['webui', str(tmp_path / 'stage/parsed_data')]
    else:
        assert len(calls) == 1
        ui = [target, './exports']
    argv, ui_env = calls[-1]
    assert argv == ui + common
    assert all(secret not in output for secret in (key, password_file, env['TG_DEVICE_KEY']))


@pytest.mark.parametrize('target', ['webui', 'dev', 'import'])
@pytest.mark.parametrize('input_source', ['environment', 'command-line'])
def test_make_ui_does_not_inherit_secrets(tmp_path, make_launcher, make_import_args, target, input_source):
    key = '3a' * 32
    password_file = str(tmp_path / 'synthetic passcode.txt')
    env = {'TG_DEVICE_KEY': 'synthetic-inherited-key'}
    args = make_import_args if target == 'import' else ()
    if input_source == 'environment':
        env.update(DEVICE_KEY=key, PASSWORD_FILE=password_file)
    else:
        args += (f'DEVICE_KEY={key}', f'PASSWORD_FILE={password_file}')
    calls, _ = make_launcher(target, *args, env=env)

    argv, ui_env = calls[-1]
    assert argv[0] == ('webui' if target == 'import' else target)
    assert not {'DEVICE_KEY', 'PASSWORD_FILE', 'TG_DEVICE_KEY'} & ui_env.keys()
    for secret in (key, password_file, env['TG_DEVICE_KEY']):
        assert not any(secret in value for value in ui_env.values())


@pytest.mark.parametrize('target', ['decrypt', 'import'])
@pytest.mark.parametrize('input_source', ['environment', 'command-line'])
@pytest.mark.parametrize('path_suffix', ["O'Brien's file", 'literal $(not_a_make_variable)'])
def test_make_key_targets_forward_literal_secret_file_paths(
        tmp_path, make_launcher, make_import_args, target, input_source, path_suffix):
    key_file = tmp_path / f'key {path_suffix}'
    password_file = tmp_path / f'password {path_suffix}'
    key_file.write_text('3a' * 32)
    password_file.write_bytes(PASSCODE)
    args = make_import_args if target == 'import' else ()
    env = {}
    if input_source == 'environment':
        env.update(DEVICE_KEY=f'file:{key_file}', PASSWORD_FILE=str(password_file))
    else:
        args += (f'DEVICE_KEY=file:{key_file}', f'PASSWORD_FILE={password_file}')
    calls, output = make_launcher(target, *args, env=env)

    expected_targets = ['decrypt', 'parse', 'webui'] if target == 'import' else ['decrypt']
    assert [argv[0] for argv, _ in calls] == expected_targets
    expected = {'--device-key': f'file:{key_file}', '--password-file': str(password_file)}
    for argv, _ in calls[:2]:
        assert {option: argv[argv.index(option) + 1] for option in expected} == expected
    assert str(key_file) not in output
    assert str(password_file) not in output


@pytest.mark.parametrize('command', [['daemon'], ['install-launchd']])
@pytest.mark.parametrize(('option', 'refusal'), [
    ('--device-key', 'does not accept a device key in plain text'),
    ('--password', 'does not accept a passcode in plain text'),
])
def test_launcher_refuses_an_inline_secret_for_persistent_targets(tmp_path, command, option, refusal):
    """A hex key or an inline passcode would be written into the launchd bundle or the process list."""
    _launcher_spy(tmp_path, 'tool.launchd_install')
    secret = 'ab' * 32 if option == '--device-key' else 'inline-passcode-9c1d'

    result = _run_launcher(tmp_path, command[0], option, secret)

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert secret not in output
    assert refusal in output, output
    # The launcher runs its Python version probe first; the command itself must not start.
    calls = [json.loads(line) for line in (tmp_path / 'calls.txt').read_text().splitlines()] \
        if (tmp_path / 'calls.txt').exists() else []
    assert not any('--repo' in call or 'install' in call for call in calls), calls


def test_launcher_refuses_a_malformed_daemon_interval_before_creating_the_destination(tmp_path):
    dest = tmp_path / 'fixture destination'
    _, calls = _launcher_spy(tmp_path, 'tool.tg_daemon')

    result = _run_launcher(tmp_path, 'daemon', str(dest), 'synthetic-marker')

    output = result.stdout + result.stderr
    assert 'synthetic-marker' not in output, output
    assert result.returncode == 1, output
    assert 'daemon interval must be a nonnegative integer' in output, output
    assert not dest.exists()
    recorded = [json.loads(line) for line in calls.read_text().splitlines()] if calls.exists() else []
    assert not any(argv[:2] == ['-m', 'tool.tg_daemon'] for argv in recorded)


def test_launcher_accepts_a_secret_file_for_persistent_targets(tmp_path):
    dest = tmp_path / 'capture'
    key_file = tmp_path / 'device key.txt'
    key_file.write_text(DEVICE_KEY.hex())
    passcode_file = tmp_path / 'passcode.txt'
    passcode_file.write_text('synthetic-passcode')
    _launcher_spy(tmp_path, 'tool.tg_daemon')

    result = _run_launcher(tmp_path, 'daemon', str(dest), '0', '--device-key', f'file:{key_file}',
                           '--password-file', str(passcode_file), '--redact')

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    calls = [json.loads(line) for line in (tmp_path / 'calls.txt').read_text().splitlines()]
    assert ['-m', 'tool.tg_daemon', '--repo', str(REPO_ROOT), '--dest', str(dest), '--interval', '0',
            '--device-key', f'file:{key_file}', '--password-file', str(passcode_file), '--redact'] in calls
    assert DEVICE_KEY.hex() not in output


@pytest.mark.parametrize(('option', 'requirement'), [
    ('--port', 'a value'), ('--host', 'a value'), ('--account', 'a value'),
    ('--device-key', 'a key or file:PATH'),
])
def test_launcher_reports_an_option_without_a_value(tmp_path, option, requirement):
    """A missing value used to end `--device-key` with an unbound variable error."""
    _launcher_spy(tmp_path, 'tool.tg_appstore_decrypt')

    result = _run_launcher(tmp_path, 'decrypt', 'backup', option)

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert f'{option} requires {requirement}' in output, output
    assert 'unbound variable' not in output, output
    assert not (tmp_path / 'calls.txt').exists()


@pytest.mark.parametrize(('argv', 'diagnostic'), [
    (['decrypt', 'backup', '--device-key=synthetic-marker'], 'Unknown option'),
    (['decrypt', 'backup', '--password=synthetic-marker'], 'Unknown option'),
    (['decrypt', 'backup', '--password-file=synthetic-marker'], 'Unknown option'),
    (['daemon', '-synthetic-marker'], 'Unknown option'),
    (['install-launchd', '--synthetic-marker=value'], 'Unknown option'),
    (['synthetic-marker'], 'Unknown command'),
])
def test_launcher_does_not_echo_unrecognized_arguments(tmp_path, argv, diagnostic):
    _launcher_spy(tmp_path, 'tool.launchd_install')

    result = _run_launcher(tmp_path, *argv)

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert 'synthetic-marker' not in output, output
    assert diagnostic in output, output
    assert not (tmp_path / 'calls.txt').exists()


def test_launcher_does_not_pass_a_new_key_through_an_exported_variable(tmp_path):
    """A plain assignment keeps the export attribute of an inherited variable,
    so a key given on the command line would reach every child process."""
    key_file = tmp_path / 'device key.txt'
    key_file.write_text(DEVICE_KEY.hex())
    backup = make_v2_backup(tmp_path)
    fake_bin, calls = _launcher_spy(tmp_path, 'tool.tg_appstore_decrypt')
    # The spy's child is the only process that runs under the launcher; it writes
    # down the environment the launcher handed it.
    spy = fake_bin / 'tg_appstore_decrypt.py'
    spy.write_text(spy.read_text().replace(
        'import json, sys\n',
        'import json, os, sys\n'
        f'open({str(tmp_path / "child-env.json")!r}, "w").write(json.dumps({{"TG_DEVICE_KEY": os.environ.get("TG_DEVICE_KEY", "<absent>")}}))\n'))
    inherited = 'file:/previous-run/key.txt'

    result = _run_launcher(tmp_path, 'decrypt', backup.name, '--device-key', f'file:{key_file}',
                           env_extra={'TG_DEVICE_KEY': inherited})

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    recorded = [json.loads(line) for line in (tmp_path / 'calls.txt').read_text().splitlines()]
    assert ['-m', 'tool.tg_appstore_decrypt', str(backup.resolve()), '--device-key', f'file:{key_file.resolve()}'] in recorded, recorded
    child_env = json.loads((tmp_path / 'child-env.json').read_text())
    assert child_env['TG_DEVICE_KEY'] == '<absent>', child_env['TG_DEVICE_KEY']


def test_daemon_cli_expands_the_home_directory_in_a_password_file(tmp_path, monkeypatch):
    """The passcode file path is resolved before starting the snapshot worker."""
    import tool.tg_daemon as tg_daemon
    home = tmp_path / 'home'
    home.mkdir()
    (home / 'passcode.txt').write_text('synthetic-passcode')
    monkeypatch.setenv('HOME', str(home))
    started = []
    monkeypatch.setattr(tg_daemon, 'daemon_loop', lambda **kwargs: started.append(kwargs))
    monkeypatch.setattr(sys, 'argv', ['tg_daemon', '--dest', str(tmp_path), '--password-file', '~/passcode.txt'])

    tg_daemon.main()

    assert started[0]['extra_args'] == ['--password-file', str(home / 'passcode.txt')]


@pytest.mark.parametrize('option', ['--device-key', '--password'])
def test_daemon_cli_refuses_an_inline_secret(tmp_path, monkeypatch, option, capsys):
    """The daemon keeps its arguments in the process list for as long as it runs."""
    import tool.tg_daemon as tg_daemon
    value = 'ab' * 32 if option == '--device-key' else 'inline-passcode-9c1d'
    started = []
    monkeypatch.setattr(tg_daemon, 'daemon_loop', lambda **kwargs: started.append(kwargs))
    monkeypatch.setattr(sys, 'argv', ['tg_daemon', '--dest', str(tmp_path), option, value])

    with pytest.raises(SystemExit) as exit_info:
        tg_daemon.main()

    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert exit_info.value.code == 2
    assert value not in output
    assert 'process list' in output
    assert started == []


@pytest.mark.parametrize(('argv', 'diagnostic'), [
    (['--pass', 'synthetic-marker'], 'invalid arguments'),
    (['--password=synthetic-marker'], 'use --password-file'),
    (['--password', '-synthetic-marker'], 'use --password-file'),
    (['--device-key', '-synthetic-marker'], 'invalid arguments'),
    (['--password-file', '-synthetic-marker'], 'invalid arguments'),
    (['--password-file', '~synthetic-marker/passcode'], '--password-file path could not be resolved'),
    (['--interval', 'synthetic-marker'], 'invalid arguments'),
    (['synthetic-marker'], 'invalid arguments'),
    (['--synthetic-marker=value'], 'invalid arguments'),
])
def test_daemon_cli_argument_errors_do_not_echo_input(monkeypatch, capsys, argv, diagnostic):
    import tool.tg_daemon as tg_daemon
    started = []
    monkeypatch.setattr(tg_daemon, 'daemon_loop', lambda **kwargs: started.append(kwargs))
    monkeypatch.setattr(sys, 'argv', ['tg_daemon', '--dest', '/nonexistent', *argv])

    with pytest.raises(SystemExit) as exit_info:
        tg_daemon.main()

    captured = capsys.readouterr()
    assert exit_info.value.code == 2
    assert 'synthetic-marker' not in captured.out + captured.err
    assert diagnostic in captured.err
    assert started == []


@pytest.mark.parametrize('module', KEY_CLIS)
def test_key_cli_names_a_truncated_v2_envelope(tmp_path, module):
    """A v2 file cut short (an interrupted copy) used to fail with the legacy
    decoder's size limit, which sends people looking for the wrong problem."""
    backup = make_v2_backup(tmp_path)
    (backup / '.tempkeyEncrypted.v2').write_bytes(b'TGKEY00')

    result = run_cli(module, backup, '--device-key', DEVICE_KEY.hex())

    output = result.stdout + result.stderr
    assert result.returncode == 1, output
    errors = [line for line in output.splitlines() if line.startswith('ERROR:')]
    assert len(errors) == 1, output
    assert 'truncated v2 envelope' in errors[0], output
    assert 'Encrypted tempkey too short' not in output, output


@pytest.mark.parametrize('option', ['-n', '--just-print'])
@pytest.mark.parametrize('target', ['decrypt', 'parse', 'full', 'daemon', 'install-launchd', 'webui', 'dev', 'import'])
def test_make_dry_run_shows_no_key(tmp_path, make_import_args, target, option):
    launcher = tmp_path / 'tg-viewer'
    launcher.write_text('#!/bin/bash\nprintf "%s\\n" "$@" >> "$0.args"\n')
    launcher.chmod(0o700)
    key = 'ef' * 32
    password_file = tmp_path / "synthetic passcode's $(literal)"
    args = make_import_args if target == 'import' else ()

    dry = subprocess.run(
        ['make', option, '-f', str(REPO_ROOT / 'Makefile'), target, 'DATA=./tg_x', f'DEVICE_KEY={key}',
         f'PASSWORD_FILE={password_file}', f'TG={launcher}', *args],
        cwd=tmp_path, capture_output=True, text=True)

    dry_output = dry.stdout + dry.stderr
    assert dry.returncode == 0, dry_output
    assert f'{launcher} {"webui" if target == "import" else target}' in dry_output, dry_output
    assert key not in dry_output, dry_output
    assert 'synthetic passcode' not in dry_output, dry_output
    assert not (tmp_path / 'tg-viewer.args').exists()


@pytest.mark.parametrize('module', KEY_CLIS)
def test_key_cli_never_masks_a_legacy_envelope_name(tmp_path, module):
    """The v2 file name check must not swallow a short legacy envelope."""
    backup = make_v2_backup(tmp_path)
    (backup / '.tempkeyEncrypted.v2').unlink()
    (backup / '.tempkeyEncrypted').write_bytes(b'legacy-envelope-bytes')

    result = run_cli(module, backup)

    output = result.stdout + result.stderr
    assert result.returncode == 1
    assert 'truncated v2' not in output, output


def test_daemon_masks_paths_in_the_output_of_its_decrypt_step(tmp_path, monkeypatch, capsys):
    """Decrypt and parse inherit the daemon's log. The decryptor masks only the
    snapshot and account names, so the rest of the path still reached the log."""
    import tool.tg_daemon as tg_daemon
    snapshots = tmp_path / 'private snapshots dir'
    snapshots.mkdir()
    backup = make_v2_backup(snapshots / 'tg_2026-01-02_03-04-05')
    monkeypatch.setenv('TG_SECURITY_TOOL', keychain_tool(tmp_path, f'printf "%s\\n" {DEVICE_KEY.hex()}\n'))

    assert tg_daemon._run_decrypt_and_parse(REPO_ROOT, backup, ['--redact'], redact=True)
    daemon_log = capsys.readouterr().out

    assert str(snapshots) not in daemon_log, daemon_log
    assert 'private snapshots dir' not in daemon_log, daemon_log
    assert '--device-key' not in daemon_log, daemon_log
    # Arbitrary child output is withheld under redaction; successful exit and
    # the parser's output file prove both stages completed.
    assert 'tool.tg_appstore_decrypt failed' not in daemon_log
    assert 'tool.postbox_parser failed' not in daemon_log
    assert (backup / 'parsed_data/summary.json').is_file()
    assert 'tg_2026-01-02_03-04-05' in (backup / 'parsed_data/summary.json').read_text()
