"""v2 key envelope tests: synthetic envelopes built to the confirmed TGKEY003 layout."""
import hashlib
import hmac
import json

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from tool.tg_appstore_decrypt import (
    AUTH_LABEL,
    DEVICE_KEY_CHECK_LABEL,
    ENC_LABEL,
    KEK_LABEL,
    decrypt_tempkey_v2,
)

DEVICE_KEY = bytes(range(32))
DB_KEY = bytes(range(32, 64))
DB_SALT = bytes(range(64, 80))
SALT = bytes(range(80, 96))
IV = bytes(range(96, 112))
PASSCODE = b'synthetic-passcode'


def seal(body, device_key=DEVICE_KEY, passcode=None, iterations=600000, salt=SALT, iv=IV, tweak=None):
    """Build a TGKEY003 envelope the way the app's builder does."""
    material = hmac.new(device_key, KEK_LABEL, hashlib.sha256).digest()
    version = 0
    if passcode is not None:
        derived = hashlib.pbkdf2_hmac('sha256', passcode, salt, iterations, 32)
        material += derived
        version = 1
    enc_key = hmac.new(material, ENC_LABEL, hashlib.sha256).digest()
    auth_key = hmac.new(material, AUTH_LABEL, hashlib.sha256).digest()
    check = hmac.new(device_key, DEVICE_KEY_CHECK_LABEL, hashlib.sha256).digest()[:4]
    encryptor = Cipher(algorithms.AES(enc_key), modes.CBC(iv)).encryptor()
    pad = 16 - len(body) % 16
    ciphertext = encryptor.update(body + bytes([pad]) * pad) + encryptor.finalize()
    envelope = b'TGKEY003' + iterations.to_bytes(4, 'big') + bytes([version]) + check + salt + iv + ciphertext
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




def run_cli(module, backup, *extra):
    import subprocess
    import sys
    from pathlib import Path
    return subprocess.run(
        [sys.executable, '-m', f'tool.{module}', str(backup), *extra],
        cwd=Path(__file__).resolve().parents[3] / 'apps', capture_output=True, text=True)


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
    writer.commit()
    writer.close()
    (backup / '.tempkeyEncrypted.v2').write_bytes(seal(DB_KEY + DB_SALT, passcode=None, iterations=0))
    return backup


def test_decrypt_cli_opens_v2_snapshot_with_device_key_file(tmp_path):
    backup = make_v2_backup(tmp_path)
    key_file = tmp_path / 'device-key.txt'
    key_file.write_text(DEVICE_KEY.hex() + '\n')

    result = run_cli('tg_appstore_decrypt', backup, '--device-key', f'file:{key_file}', '--output', str(tmp_path / 'out'))

    assert result.returncode == 0, result.stderr
    assert json.loads((tmp_path / 'out/account-1/sentinel.json').read_text()) == [{'value': 'v2 synthetic row'}]


def test_decrypt_cli_names_the_missing_device_key(tmp_path):
    backup = make_v2_backup(tmp_path)

    result = run_cli('tg_appstore_decrypt', backup, '--output', str(tmp_path / 'out'))

    assert result.returncode == 1
    assert 'needs the device key' in result.stdout + result.stderr
    assert 'device-key.txt' in result.stdout
