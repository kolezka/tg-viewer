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


@pytest.fixture
def snapshot(tmp_path):
    home = tmp_path / 'home'
    source = home / 'Library/Group Containers/6N38VWS5BX.ru.keepcoder.Telegram/appstore'
    db = source / 'account-1/postbox/db'
    db.mkdir(parents=True)
    (db / 'db_sqlite-wal').write_bytes(b'synthetic WAL')
    (source / '.tempkeyEncrypted').write_bytes(b'synthetic key')
    dest = tmp_path / 'backups'
    subprocess.run([BACKUP, dest, '--batch'], env={**os.environ, 'HOME': str(home)}, check=True)
    return next(dest.iterdir())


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
