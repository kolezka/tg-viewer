"""Generate encrypted synthetic snapshots; never open a Telegram container."""
import hashlib
import json
import struct
import subprocess
import sys
from pathlib import Path

import pytest
import sqlcipher3
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from tool.tg_appstore_decrypt import murmurhash3_x86_32


@pytest.fixture
def snapshots(tmp_path):
    source = tmp_path / 'source'
    rel = Path('account-1/postbox/db/db_sqlite')
    db = source / rel
    db.parent.mkdir(parents=True)
    raw = bytes(range(48))
    digest = hashlib.sha512(b'no-matter-key').digest()
    encrypt = Cipher(algorithms.AES(digest[:32]), modes.CBC(digest[-16:])).encryptor()
    payload = raw + struct.pack('<i', murmurhash3_x86_32(raw, 0xF7CA7FD2)) + bytes(12)
    (source / '.tempkeyEncrypted').write_bytes(encrypt.update(payload) + encrypt.finalize())
    writer = sqlcipher3.connect(str(db))
    first, second = tmp_path / 'first', tmp_path / 'second'
    try:
        assert writer.execute('pragma cipher_version').fetchone()[0]
        writer.execute('pragma cipher_default_plaintext_header_size = 32')
        writer.execute(f'''pragma key = "x'{raw.hex()}'"''')
        assert writer.execute('pragma journal_mode=wal').fetchone() == ('wal',)
        writer.execute('create table sentinel(value text)')
        writer.execute('create table t2(key blob, value blob)')
        writer.execute('create table t7(key blob, value blob)')
        writer.commit()
        assert writer.execute('pragma wal_checkpoint(truncate)').fetchone() == (0, 0, 0)
        writer.execute("insert into sentinel values ('wal-only')")
        writer.commit()
        subprocess.run(['rsync', '-a', f'{source}/', str(first)], check=True)
        subprocess.run(['rsync', '-a', f'--link-dest={first}', f'{source}/', str(second)], check=True)
    finally:
        writer.close()
    for suffix in ('', '-wal', '-shm'):
        path = Path(str(rel) + suffix)
        assert (first / path).samefile(second / path)
        assert (first / path).stat().st_size > 0
    return first, second


def checksums(*roots):
    return {str(p.relative_to(root.parent)): hashlib.sha256(p.read_bytes()).hexdigest()
            for root in roots for p in root.rglob('*') if p.is_file()}


@pytest.mark.parametrize('module', ['tg_appstore_decrypt', 'postbox_parser'])
def test_snapshot_integrity(module, snapshots, tmp_path):
    first, second = snapshots
    before = checksums(first, second)
    output = tmp_path / 'output'
    subprocess.run([sys.executable, '-m', f'tool.{module}', str(second), '--output', str(output)],
                   cwd=Path(__file__).resolve().parents[3], check=True)
    if module == 'tg_appstore_decrypt':
        assert json.loads((output / 'account-1/sentinel.json').read_text()) == [{'value': 'wal-only'}]
    else:
        summary = json.loads((output / 'summary.json').read_text())
        assert 'error' not in summary['accounts']['1']
    assert checksums(first, second) == before
