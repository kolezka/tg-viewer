import hashlib
import json
import os
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[3]
CLI = ROOT / 'tg-viewer'
BACKUP = ROOT / 'apps/tool/tg-backup.sh'
MANIFEST = 'snapshot-manifest.json'


def backup_with_files(tmp_path, files):
    home = tmp_path / 'home'
    source = home / 'Library/Group Containers/6N38VWS5BX.ru.keepcoder.Telegram/appstore'
    db = source / 'account-1/postbox/db'
    db.mkdir(parents=True)
    (db / 'db_sqlite-wal').write_bytes(b'synthetic WAL')
    for name, data in files.items():
        (source / name).write_bytes(data)
    dest = tmp_path / 'backups'
    subprocess.run([BACKUP, dest, '--batch'], env={**os.environ, 'HOME': str(home)}, check=True)
    return next(dest.iterdir())


@pytest.fixture
def snapshot(tmp_path):
    return backup_with_files(tmp_path, {'.tempkeyEncrypted': b'synthetic key'})


@pytest.mark.parametrize('with_legacy', [False, True], ids=['v2-only', 'both'])
def test_backup_preserves_v2_envelope(tmp_path, with_legacy):
    expected = {'.tempkeyEncrypted.v2': b'synthetic v2 envelope'}
    if with_legacy:
        expected['.tempkeyEncrypted'] = b'different legacy envelope'
    transient = '.tempkeyEncrypted.v2.writing-example'
    snapshot = backup_with_files(tmp_path, {**expected, transient: b'incomplete'})
    files = json.loads((snapshot / MANIFEST).read_bytes())['files']
    for name, data in expected.items():
        assert name in files
        assert (snapshot / name).read_bytes() == data
        assert files[name] == hashlib.sha256(data).hexdigest()
    assert not (snapshot / transient).exists()
    subprocess.run([CLI, 'verify', snapshot], check=True)


def test_v2_only_backup_reports_key_requirement(tmp_path, capfd):
    backup_with_files(tmp_path, {'.tempkeyEncrypted.v2': b'synthetic v2 envelope'})
    output = capfd.readouterr().out
    assert 'needs the device key' in output
    assert 'read it automatically' in output
    assert "./tg-viewer decrypt '" in output
    assert "./tg-viewer parse '" in output
    assert "./tg-viewer webui '" in output
    assert 'device-key.txt' not in output
    assert 'security find-generic-password' not in output
    # A saved snapshot must not be sent through 'full', which backs up the
    # live container first and would nest a new snapshot inside this one.
    assert './tg-viewer full' not in output


def test_both_envelopes_backup_reports_key_requirement(tmp_path, capfd):
    backup_with_files(tmp_path, {
        '.tempkeyEncrypted.v2': b'synthetic v2 envelope',
        '.tempkeyEncrypted': b'synthetic legacy envelope',
    })
    output = capfd.readouterr().out
    assert 'needs the device key' in output
    assert 'read it automatically' in output
    assert "./tg-viewer decrypt '" in output
    assert "./tg-viewer parse '" in output
    assert "./tg-viewer webui '" in output
    assert 'device-key.txt' not in output
    assert 'security find-generic-password' not in output


def test_legacy_only_backup_does_not_mention_the_device_key(tmp_path, capfd):
    backup_with_files(tmp_path, {'.tempkeyEncrypted': b'synthetic legacy envelope'})
    output = capfd.readouterr().out
    assert 'device key' not in output
    assert './tg-viewer full' in output


def test_media_alias_round_trip(tmp_path):
    root = tmp_path / 'snapshot'
    media = root / 'account-1/postbox/media'
    media.mkdir(parents=True)
    (media / 'photo').write_bytes(b'photo bytes')
    alias = media / 'photo.jpg'
    alias.symlink_to('photo')
    subprocess.run(['python3', ROOT / 'apps/tool/snapshot_manifest.py', 'create', root], check=True)
    manifest = json.loads((root / MANIFEST).read_bytes())
    assert manifest['files']['account-1/postbox/media/photo.jpg'] == {'symlink': 'photo'}
    assert manifest['files']['account-1/postbox/media/photo'] == hashlib.sha256(b'photo bytes').hexdigest()
    subprocess.run([CLI, 'verify', root], check=True)
    alias.unlink()
    alias.symlink_to('./photo')  # Same file, different link text.
    result = subprocess.run([CLI, 'verify', root], capture_output=True, text=True)
    assert result.returncode != 0
    assert "changed: 'account-1/postbox/media/photo.jpg'" in result.stderr


def test_offline_timestamp(snapshot, tmp_path):
    def openssl(*args):
        subprocess.run(['openssl', *args], cwd=tmp_path, check=True, capture_output=True)

    config = tmp_path / 'tsa.cnf'
    config.write_text('''[req]
 distinguished_name = dn
 [dn]
 [root]
 basicConstraints = critical,CA:TRUE
 keyUsage = critical,keyCertSign,cRLSign
 [signer]
 basicConstraints = critical,CA:FALSE
 keyUsage = critical,digitalSignature
 extendedKeyUsage = critical,timeStamping
 [tsa]
 default_tsa = test_tsa
 [test_tsa]
 serial = serial
 signer_cert = signer.pem
 signer_key = signer.key
 certs = ca.pem
 signer_digest = sha256
 default_policy = 1.2.3.4
 digests = sha256
 accuracy = secs:1
 ordering = no
 tsa_name = yes
 ess_cert_id_chain = no
''')
    openssl('req', '-config', 'tsa.cnf', '-new', '-x509', '-newkey', 'rsa:2048', '-nodes',
            '-subj', '/CN=Synthetic root', '-extensions', 'root', '-days', '2',
            '-keyout', 'ca.key', '-out', 'ca.pem')
    openssl('req', '-config', 'tsa.cnf', '-new', '-newkey', 'rsa:2048', '-nodes',
            '-subj', '/CN=Synthetic TSA', '-keyout', 'signer.key', '-out', 'signer.csr')
    openssl('x509', '-req', '-in', 'signer.csr', '-CA', 'ca.pem', '-CAkey', 'ca.key',
            '-set_serial', '2', '-days', '1', '-extfile', 'tsa.cnf', '-extensions', 'signer',
            '-out', 'signer.pem')
    (tmp_path / 'serial').write_text('01\n')
    query = subprocess.check_output([CLI, 'timestamp-request', snapshot])
    (tmp_path / 'query.tsq').write_bytes(query)
    openssl('ts', '-reply', '-config', 'tsa.cnf', '-queryfile', 'query.tsq', '-out', 'reply.tsr')
    command = [CLI, 'verify-timestamp', snapshot, tmp_path / 'reply.tsr', tmp_path / 'ca.pem']
    subprocess.run(command, check=True)
    with (snapshot / MANIFEST).open('a') as stream:
        stream.write('\n')  # Same JSON, different bytes: only the timestamp must fail.
    subprocess.run([CLI, 'verify', snapshot], check=True)
    assert subprocess.run(command).returncode != 0


def test_backup_manifest(snapshot):
    assert (snapshot / MANIFEST).is_file()
    files = json.loads((snapshot / MANIFEST).read_bytes())['files']
    assert files == {path: hashlib.sha256(data).hexdigest() for path, data in [
        ('account-1/postbox/db/db_sqlite-wal', b'synthetic WAL'),
        ('.tempkeyEncrypted', b'synthetic key'),
    ]}
    (snapshot / 'parsed_data').mkdir()
    (snapshot / 'parsed_data/summary.json').write_text('{}')
    subprocess.run([CLI, 'verify', snapshot], check=True)


@pytest.mark.parametrize('mutation', ['edit', 'remove', 'add', 'symlink', 'fifo', 'duplicate key', 'bad manifest'])
def test_verify_rejects_mutation(snapshot, mutation):
    subprocess.run([CLI, 'verify', snapshot], check=True)
    key = snapshot / '.tempkeyEncrypted'
    if mutation == 'edit':
        key.write_bytes(b'Synthetic key')
    elif mutation == 'remove':
        key.unlink()
    elif mutation == 'add':
        (snapshot / 'another').touch()
    elif mutation == 'symlink':
        (snapshot / 'linked').symlink_to(snapshot.parent, target_is_directory=True)
    elif mutation == 'fifo':
        os.mkfifo(snapshot / 'pipe')
    elif mutation == 'duplicate key':
        path = snapshot / MANIFEST
        path.write_text(path.read_text().replace('"files": {', '"files": {}, "files": {'))
    else:
        (snapshot / MANIFEST).write_text('{')
    assert subprocess.run([CLI, 'verify', snapshot]).returncode != 0
