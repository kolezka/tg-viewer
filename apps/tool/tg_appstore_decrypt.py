#!/usr/bin/env python3
"""
tg_appstore_decrypt.py — Telegram App Store Database Decryptor
Based on exact SQLCipher configuration from Telegram-iOS/macOS source code.

Key derivation:
  .tempkeyEncrypted is AES-CBC encrypted with SHA-512("no-matter-key")
  Decrypted file contains: dbKey(32b) + dbSalt(16b) + hash(4b) + padding

V2 key envelope (.tempkeyEncrypted.v2, Telegram 13.3 and later):
  A "TGKEY003" envelope binds the database key to a device key. The device key is
  32 random bytes that Telegram stores in the macOS Keychain. Without it the
  envelope cannot be opened. The no-passcode case is confirmed against a real
  envelope. The passcode case follows the decompiled app code and is untested
  against a real envelope with a local passcode.

SQLCipher config:
  PRAGMA cipher_plaintext_header_size = 32
  PRAGMA key = "x'<hex(dbKey + dbSalt)>'"
  (raw key mode, bypasses PBKDF2)
"""

import os
import sys
import json
import struct
import hashlib
import hmac
import argparse
from contextlib import closing
from pathlib import Path
from typing import Optional, Tuple, Dict, List, Any
from datetime import datetime, timezone

from tg_core.snapshot_copy import database_copy
from . import redact

# AES-CBC decryption
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.backends import default_backend


V2_MAGIC = b"TGKEY003"
V2_HEADER_LEN = 49
V2_MAC_LEN = 32
V2_PASSCODE_ITERATIONS = 600_000
# Labels from the app binary (telegram.database.* domain separation strings).
KEK_LABEL = b"telegram.database.kek.v3"
ENC_LABEL = b"telegram.database.encryption.v2"
AUTH_LABEL = b"telegram.database.authentication.v2"
DEVICE_KEY_CHECK_LABEL = b"telegram.database.device-key-check.v3"


def murmurhash3_x86_32(data: bytes, seed: int = 0) -> int:
    """MurmurHash3 x86 32-bit implementation."""
    length = len(data)
    h1 = seed & 0xFFFFFFFF
    c1 = 0xCC9E2D51
    c2 = 0x1B873593
    rounded_end = (length & 0xFFFFFFFC)

    for i in range(0, rounded_end, 4):
        k1 = (
            (data[i] & 0xFF)
            | ((data[i + 1] & 0xFF) << 8)
            | ((data[i + 2] & 0xFF) << 16)
            | (data[i + 3] << 24)
        )
        k1 = (k1 * c1) & 0xFFFFFFFF
        k1 = ((k1 << 15) | (k1 >> 17)) & 0xFFFFFFFF
        k1 = (k1 * c2) & 0xFFFFFFFF
        h1 ^= k1
        h1 = ((h1 << 13) | (h1 >> 19)) & 0xFFFFFFFF
        h1 = (h1 * 5 + 0xE6546B64) & 0xFFFFFFFF

    k1 = 0
    remaining = length & 3
    if remaining >= 3:
        k1 ^= (data[rounded_end + 2] & 0xFF) << 16
    if remaining >= 2:
        k1 ^= (data[rounded_end + 1] & 0xFF) << 8
    if remaining >= 1:
        k1 ^= data[rounded_end] & 0xFF
        k1 = (k1 * c1) & 0xFFFFFFFF
        k1 = ((k1 << 15) | (k1 >> 17)) & 0xFFFFFFFF
        k1 = (k1 * c2) & 0xFFFFFFFF
        h1 ^= k1

    h1 ^= length
    h1 ^= (h1 >> 16)
    h1 = (h1 * 0x85EBCA6B) & 0xFFFFFFFF
    h1 ^= (h1 >> 13)
    h1 = (h1 * 0xC2B2AE35) & 0xFFFFFFFF
    h1 ^= (h1 >> 16)

    # Return as signed int32
    if h1 >= 0x80000000:
        h1 -= 0x100000000
    return h1


def _quiet(*_args, **_kwargs) -> None:
    pass


def decrypt_tempkey(encrypted_path: str, password: str = "no-matter-key", verbose: bool = True) -> Tuple[bytes, bytes]:
    """
    Decrypt .tempkeyEncrypted to extract dbKey and dbSalt.

    Key derivation: SHA-512(password) -> aes_key(32b) + aes_iv(16b from end)
    Decryption: AES-256-CBC
    Result: dbKey(32b) + dbSalt(16b) + hash(4b) + padding
    """
    say = print if verbose else _quiet
    with open(encrypted_path, 'rb') as f:
        encrypted = f.read()

    say(f"  Encrypted tempkey size: {len(encrypted)} bytes")

    digest = hashlib.sha512(password.encode('utf-8')).digest()
    aes_key = digest[:32]
    aes_iv = digest[-16:]

    if len(encrypted) < 52:
        raise ValueError(
            f"Encrypted tempkey too short: {len(encrypted)} bytes (need at least 52)"
        )

    cipher = Cipher(algorithms.AES(aes_key), modes.CBC(aes_iv), backend=default_backend())
    decryptor = cipher.decryptor()
    plaintext = decryptor.update(encrypted) + decryptor.finalize()

    say(f"  Decrypted tempkey size: {len(plaintext)} bytes")

    if len(plaintext) < 52:
        raise ValueError(
            f"Decrypted tempkey too short: {len(plaintext)} bytes (need at least 52)"
        )

    db_key = plaintext[:32]
    db_salt = plaintext[32:48]
    stored_hash = struct.unpack('<i', plaintext[48:52])[0]

    # Verify hash
    computed_hash = murmurhash3_x86_32(db_key + db_salt, seed=0xF7CA7FD2)

    say(f"  Stored hash:   {stored_hash}")
    say(f"  Computed hash: {computed_hash}")

    if stored_hash == computed_hash:
        say("  Hash verification: PASSED")
    else:
        say(f"  Hash verification: FAILED (stored={stored_hash}, computed={computed_hash})")
        raise ValueError("Key verification failed — wrong password or corrupt file")

    return db_key, db_salt


def decrypt_tempkey_v2(encrypted_path: str, password: str, device_key: bytes) -> Tuple[bytes, bytes]:
    """
    Decrypt a .tempkeyEncrypted.v2 envelope to extract dbKey and dbSalt.

    Layout: magic(8) iterations(4, big-endian) version(1) deviceCheck(4) salt(16)
    iv(16) ciphertext HMAC(32). The HMAC covers everything before it. When the
    iteration count is non-zero, the key material is
    HMAC-SHA256(deviceKey, KEK label || PBKDF2-HMAC-SHA256(passcode, salt, iterations)).
    The app concatenates the label and the derived bytes and keys the HMAC with
    the device key (decompiled AppEncryptionParameters helpers).
    """
    with open(encrypted_path, 'rb') as f:
        envelope = f.read()

    print(f"  Encrypted tempkey size: {len(envelope)} bytes")
    if len(envelope) < V2_HEADER_LEN + 16 + V2_MAC_LEN:
        raise ValueError(
            f"v2 envelope too short: {len(envelope)} bytes (need at least {V2_HEADER_LEN + 16 + V2_MAC_LEN})"
        )
    if envelope[:8] != V2_MAGIC:
        raise ValueError("v2 envelope has an unexpected magic")
    iterations = int.from_bytes(envelope[8:12], 'big')
    version = envelope[12]
    if bool(version & 1) != bool(iterations):
        raise ValueError("v2 envelope has an inconsistent header: passcode bit and iteration count disagree")
    if iterations not in (0, V2_PASSCODE_ITERATIONS):
        raise ValueError(f"v2 envelope iteration count out of range: {iterations}")

    if len(device_key) != 32:
        raise ValueError("device key must be 32 bytes")

    check = hmac.new(device_key, DEVICE_KEY_CHECK_LABEL, hashlib.sha256).digest()[:4]
    if not hmac.compare_digest(check, envelope[13:17]):
        raise ValueError("v2 envelope does not belong to this device key")

    # The app helper appends the PBKDF2 output to the label and keys the HMAC
    # with the device key (decompiled helpers at 0x3b14 and 0x2c94).
    message = KEK_LABEL
    if iterations:
        message += hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), envelope[17:33], iterations, 32)
    material = hmac.new(device_key, message, hashlib.sha256).digest()
    enc_key = hmac.new(material, ENC_LABEL, hashlib.sha256).digest()
    auth_key = hmac.new(material, AUTH_LABEL, hashlib.sha256).digest()
    body, mac = envelope[:-V2_MAC_LEN], envelope[-V2_MAC_LEN:]
    expected = hmac.new(auth_key, body, hashlib.sha256).digest()
    if not hmac.compare_digest(expected, mac):
        raise ValueError("v2 envelope authentication failed (wrong passcode or corrupt file)")

    decryptor = Cipher(algorithms.AES(enc_key), modes.CBC(envelope[33:49]), backend=default_backend()).decryptor()
    plaintext = decryptor.update(body[V2_HEADER_LEN:]) + decryptor.finalize()
    pad = plaintext[-1]
    if not 1 <= pad <= 16 or plaintext[-pad:] != bytes([pad]) * pad:
        raise ValueError("v2 envelope padding is invalid")
    plaintext = plaintext[:-pad]
    if len(plaintext) < 48:
        raise ValueError(f"v2 decrypted tempkey too short: {len(plaintext)} bytes (need at least 48)")

    print(f"  Decrypted tempkey size: {len(plaintext)} bytes")
    return plaintext[:32], plaintext[32:48]


def _error_path(path: str) -> str:
    return '' if redact.REDACT else f' {path!r}'


def _read_secret_file(path: str, option: str) -> str:
    try:
        return Path(path).read_bytes().decode('utf-8')
    except OSError as exc:
        raise ValueError(f"Cannot read {option} file{_error_path(path)}: {exc.strerror}") from None
    except UnicodeDecodeError:
        raise ValueError(f"{option} file{_error_path(path)} must be UTF-8 text") from None


def parse_hex_key(value: str, label: str) -> bytes:
    """Decode a hex device key from 'file:PATH' or plain hex."""
    text = value.strip()
    if text.startswith('file:'):
        text = _read_secret_file(text[5:], label).strip()
    if len(text) != 64 or any(c not in '0123456789abcdefABCDEF' for c in text):
        raise ValueError(f"{label} must be 64 hex characters (32 bytes)")
    return bytes.fromhex(text)


def find_tempkey(backup_dir: Path, explicit: str | None = None) -> tuple[str, bool]:
    """Return (path, is_v2), identifying the format by its magic bytes."""
    path = explicit
    if not path:
        for candidate in (
            backup_dir / '.tempkeyEncrypted.v2',
            backup_dir / 'appstore' / '.tempkeyEncrypted.v2',
            backup_dir / '.tempkeyEncrypted',
            backup_dir / 'appstore' / '.tempkeyEncrypted',
        ):
            if candidate.exists():
                path = str(candidate)
                break
        else:
            raise FileNotFoundError("No .tempkeyEncrypted or .tempkeyEncrypted.v2 found")
    with open(path, 'rb') as envelope:
        head = envelope.read(8)
    # A v2 file too short for its magic was cut short by an interrupted copy.
    # The legacy decoder would report its own size limit instead.
    if len(head) < len(V2_MAGIC) and Path(path).name == '.tempkeyEncrypted.v2':
        raise ValueError(f"key envelope{_error_path(path)} is a truncated v2 envelope: "
                         f"{len(head)} bytes, the magic alone needs 8")
    return path, head == V2_MAGIC


DEVICE_KEYCHAIN_SERVICE = 'org.telegram.database.device-key.v1'
KEYCHAIN_TIMEOUT_SECONDS = 120


SECURITY_TOOL = os.environ.get('TG_SECURITY_TOOL', '/usr/bin/security')


def read_device_key_from_keychain() -> str:
    """Read the device key from this Mac's Keychain, where Telegram stores it.

    Request one explicitly selected profile. Never enumerate other items or
    include tool output in a diagnostic: stdout can contain the secret.
    """
    import subprocess
    account = 'profile.' + os.environ.get('TG_KEYCHAIN_PROFILE', 'stable')
    try:
        proc = subprocess.run(
            [SECURITY_TOOL, 'find-generic-password', '-s', DEVICE_KEYCHAIN_SERVICE, '-a', account, '-w'],
            capture_output=True, timeout=KEYCHAIN_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        raise ValueError(f'Keychain approval timed out after {KEYCHAIN_TIMEOUT_SECONDS} seconds') from None
    except OSError:
        raise ValueError('could not start the Keychain tool') from None
    if proc.returncode:
        reasons = {44: 'Keychain item not found', 36: 'Keychain interaction is not allowed'}
        raise ValueError(reasons.get(proc.returncode, f'Keychain tool exited with status {proc.returncode}'))
    try:
        return proc.stdout.strip().decode('ascii')
    except UnicodeDecodeError:
        raise ValueError('Keychain item is not hex text') from None


def load_database_key(args, backup_dir: Path) -> Tuple[bytes, bytes]:
    """Decrypt the key envelope for the decrypt and parse CLIs."""
    try:
        tempkey_path, is_v2 = find_tempkey(backup_dir, args.tempkey)
        print(f"Using tempkey: {redact.private_path(tempkey_path)}")
        if is_v2 and not args.device_key:
            try:
                key_hex = read_device_key_from_keychain()
                if len(key_hex) != 64 or any(c not in '0123456789abcdefABCDEF' for c in key_hex):
                    raise ValueError('Keychain item is not a 32-byte hex key')
                args.device_key = key_hex
            except ValueError as exc:
                print(f"ERROR: .tempkeyEncrypted.v2 needs the device key: {exc}.")
                print('  Retry in a logged-in Terminal on the source Mac, or use --device-key file:PATH')
                print('  with a protected export such as ~/.tg-viewer/device-key.txt (see docs/usage.md).')
                sys.exit(1)
        password = args.password
        if args.password_file is not None:
            password = _read_secret_file(args.password_file, '--password-file')
        if is_v2:
            device_key = parse_hex_key(args.device_key, '--device-key')
            return decrypt_tempkey_v2(tempkey_path, password, device_key)
        return decrypt_tempkey(tempkey_path, password)
    except OSError as exc:
        if exc.filename is None:
            print(f"ERROR: {exc}", file=sys.stderr)
        else:
            print(f"ERROR: Cannot read key envelope{_error_path(exc.filename)}: {exc.strerror}", file=sys.stderr)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
    sys.exit(1)


def add_key_arguments(parser) -> None:
    """Add the envelope arguments shared by the decrypt and parse CLIs."""
    password = parser.add_mutually_exclusive_group()
    password.add_argument('--password', default='no-matter-key',
                          help='Local passcode (default: "no-matter-key" = no passcode). Prefer --password-file.')
    password.add_argument('--password-file', metavar='PATH',
                          help='Read the exact UTF-8 passcode from PATH, with no added newline')
    parser.add_argument('--tempkey', help='Path to .tempkeyEncrypted or .tempkeyEncrypted.v2 file')
    parser.add_argument('--device-key',
                        help='Device key for a .tempkeyEncrypted.v2 envelope: prefer file:PATH to a text file with 64 hex characters over inline hex')


def open_database(db_path: str, db_key: bytes, db_salt: bytes, verbose: bool = True):
    """Open a Telegram SQLCipher database with proper PRAGMA settings."""
    say = print if verbose else _quiet
    try:
        import sqlcipher3
    except ImportError:
        print("ERROR: sqlcipher3 required. Install with: pip install sqlcipher3")
        sys.exit(1)

    hex_key = (db_key + db_salt).hex()
    pragma_key = f"x'{hex_key}'"

    conn = sqlcipher3.connect(db_path)

    # MUST set cipher_default_plaintext_header_size BEFORE the key
    conn.execute("PRAGMA cipher_default_plaintext_header_size = 32")

    # Set key in raw mode (key + salt = 48 bytes = 96 hex chars)
    conn.execute(f'PRAGMA key = "{pragma_key}"')

    # Post-key settings from Telegram source
    conn.execute("PRAGMA cipher_memory_security = OFF")

    # Verify connection works
    try:
        cursor = conn.execute("SELECT count(*) FROM sqlite_master")
        table_count = cursor.fetchone()[0]
        say(f"  Database opened successfully! {table_count} objects in schema.")
        return conn
    except Exception as e:
        conn.close()
        raise RuntimeError(f"Failed to decrypt database: {e}")


def analyze_schema(conn) -> Dict[str, Any]:
    """Analyze database schema."""
    schema = {}
    cursor = conn.execute("SELECT name, type FROM sqlite_master WHERE type IN ('table', 'index') ORDER BY type, name")
    for name, obj_type in cursor.fetchall():
        if obj_type == 'table':
            try:
                q = '"' + name.replace('"', '""') + '"'
                info = conn.execute(f'PRAGMA table_info({q})').fetchall()
                count = conn.execute(f'SELECT COUNT(*) FROM {q}').fetchone()[0]
                schema[name] = {
                    'columns': [(col[1], col[2]) for col in info],
                    'row_count': count
                }
            except Exception as e:
                schema[name] = {'error': str(e)}
    return schema


def extract_all_data(conn, schema: Dict, output_dir: Path, account_id: str):
    """Extract all data from database tables."""
    account_dir = output_dir / f"account-{account_id}"
    account_dir.mkdir(parents=True, exist_ok=True)

    total_rows = 0
    summary = {}

    for table_name, info in sorted(schema.items()):
        if 'error' in info:
            continue

        row_count = info['row_count']
        if row_count == 0:
            continue

        try:
            q = '"' + table_name.replace('"', '""') + '"'
            cursor = conn.execute(f'SELECT * FROM {q}')
            columns = [desc[0] for desc in cursor.description]
            rows = cursor.fetchall()

            # Convert to serializable format
            serializable_rows = []
            for row in rows:
                row_dict = {}
                for col_name, value in zip(columns, row):
                    if isinstance(value, bytes):
                        # Try UTF-8 decode for text, fall back to hex
                        try:
                            decoded = value.decode('utf-8')
                            if all(c.isprintable() or c in '\n\r\t' for c in decoded):
                                row_dict[col_name] = decoded
                            else:
                                row_dict[col_name] = f"<binary:{len(value)}bytes>"
                        except (UnicodeDecodeError, ValueError):
                            row_dict[col_name] = f"<binary:{len(value)}bytes>"
                    else:
                        row_dict[col_name] = value
                serializable_rows.append(row_dict)

            # Save table data
            table_file = account_dir / f"{table_name}.json"
            with open(table_file, 'w', encoding='utf-8') as f:
                json.dump(serializable_rows, f, indent=2, ensure_ascii=False, default=str)

            total_rows += len(rows)
            summary[table_name] = len(rows)
            print(f"    {table_name}: {len(rows)} rows")

        except Exception as e:
            print("    Cannot export decrypted table" if redact.REDACT else f"    {table_name}: ERROR - {e}")

    return total_rows, summary


def try_decode_postbox_messages(conn, output_dir: Path, account_id: str):
    """Try to decode Telegram Postbox message format."""
    account_dir = output_dir / f"account-{account_id}"
    account_dir.mkdir(parents=True, exist_ok=True)

    messages = []

    # Telegram Postbox uses tables like t1, t2, etc. with blob data
    # Try to find message-like tables
    cursor = conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = [row[0] for row in cursor.fetchall()]

    for table in tables:
        try:
            info = conn.execute(f"PRAGMA table_info('{table}')").fetchall()
            col_names = [col[1] for col in info]
            col_types = [col[2] for col in info]

            # Look for tables with blob columns (likely message data)
            has_blob = any('blob' in t.lower() for t in col_types if t)
            has_key = any('key' in c.lower() for c in col_names)

            if has_blob and has_key:
                sample = conn.execute(f"SELECT * FROM '{table}' LIMIT 5").fetchall()
                if sample:
                    for row in sample:
                        for i, val in enumerate(row):
                            if isinstance(val, bytes) and len(val) > 10:
                                # Try to extract readable text from blob
                                text_fragments = extract_text_from_blob(val)
                                if text_fragments:
                                    messages.append({
                                        'table': table,
                                        'column': col_names[i] if i < len(col_names) else f'col_{i}',
                                        'blob_size': len(val),
                                        'text_fragments': text_fragments
                                    })
        except Exception:
            continue

    if messages:
        msg_file = account_dir / "decoded_messages.json"
        with open(msg_file, 'w', encoding='utf-8') as f:
            json.dump(messages, f, indent=2, ensure_ascii=False)
        print(f"    Found {len(messages)} message fragments")

    return messages


def extract_text_from_blob(data: bytes) -> List[str]:
    """Extract readable text fragments from binary blob data."""
    fragments = []

    # Try UTF-8
    try:
        text = data.decode('utf-8', errors='ignore')
        # Find sequences of printable text
        current = []
        for char in text:
            if char.isprintable() or char in '\n\r\t':
                current.append(char)
            else:
                if len(current) >= 4:
                    fragment = ''.join(current).strip()
                    if fragment:
                        fragments.append(fragment)
                current = []
        if len(current) >= 4:
            fragment = ''.join(current).strip()
            if fragment:
                fragments.append(fragment)
    except Exception:
        pass

    return fragments


def main():
    parser = argparse.ArgumentParser(
        description='Decrypt Telegram App Store databases using .tempkeyEncrypted'
    )
    parser.add_argument('backup_dir', help='Backup directory with account-* folders')
    parser.add_argument('--output', help='Output directory (default: backup_dir/decrypted_data)')
    parser.add_argument('--account', help='Only decrypt this account-{id} directory')
    parser.add_argument('--parse-postbox', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--redact', action='store_true',
                        help='Mask sensitive values (account IDs, keys, paths) in console output')
    add_key_arguments(parser)

    args = parser.parse_args()
    redact.set_enabled(args.redact)
    backup_dir = Path(args.backup_dir)

    with redact.io_boundary("Cannot inspect backup directory"):
        if not backup_dir.exists():
            print(f"ERROR: Directory not found: {redact.private_path(backup_dir)}")
            sys.exit(1)

    # Step 1: Decrypt the tempkey
    print("\n--- Step 1: Decrypt the key envelope ---")
    db_key, db_salt = load_database_key(args, backup_dir)
    print(f"  dbKey:  {redact.hexkey(db_key.hex()[:8] + '...' + db_key.hex()[-4:])}")
    print(f"  dbSalt: {redact.hexkey(db_salt.hex()[:8] + '...' + db_salt.hex()[-4:])}")

    output_dir = Path(args.output) if args.output else backup_dir / "decrypted_data"
    decrypted = decrypt_snapshot(backup_dir, output_dir, args.account, db_key, db_salt, paired=args.parse_postbox)
    if args.parse_postbox:
        from .postbox_parser import parse_snapshot

        print("\n=== Step 3: Parsing Postbox data ===")
        account_id = args.account.removeprefix('account-') if args.account else None
        parsed = parse_snapshot(backup_dir, backup_dir / "parsed_data", account_id, db_key, db_salt, paired=True)
        completed = {a for a, result in decrypted.items() if result['status'] == 'success'} & {
            a for a, result in parsed.items() if 'error' not in result
        }
        if not completed:
            print("ERROR: No accounts completed both decrypt and parse", file=sys.stderr)
            sys.exit(1)
        if completed != (decrypted.keys() | parsed.keys()):
            print("WARNING: Some accounts did not complete both decrypt and parse", file=sys.stderr)
        else:
            print("EXPORT COMPLETE")


def decrypt_snapshot(
    backup_dir: Path, output_dir: Path, account: str | None, db_key: bytes, db_salt: bytes, *, paired: bool = False
) -> dict[str, dict[str, Any]]:
    print("\n--- Step 2: Find databases ---")
    with redact.io_boundary("Cannot create decrypted output directory"):
        output_dir.mkdir(parents=True, exist_ok=True)

    with redact.io_boundary("Cannot list backup account directories"):
        account_dirs = sorted(backup_dir.glob("account-*"))
    if account:
        wanted = account if account.startswith("account-") else f"account-{account}"
        account_dirs = [d for d in account_dirs if d.name == wanted]
        if not account_dirs:
            print(f"ERROR: --account {redact.account(account)!r} matched no directory in {redact.private_path(backup_dir)}")
            sys.exit(1)
    if not account_dirs:
        print("No account-* directories found")
        if not paired:
            sys.exit(1)

    total_messages = 0
    results = {}

    for account_dir in account_dirs:
        account_id = account_dir.name.replace('account-', '')
        db_path = account_dir / "postbox" / "db" / "db_sqlite"

        try:
            try:
                size = db_path.stat().st_size
            except FileNotFoundError:
                if paired:
                    results[account_id] = {'status': 'failed', 'error': 'No database found'}
                if not (paired and redact.REDACT):
                    print(f"\n  account-{redact.account(account_id)}: No database found")
                continue
            if paired and size == 0:
                raise ValueError('Database file is empty')

            print(f"\n--- Account: {redact.account(account_id)} ---")
            print(f"  Database: {redact.private_path(db_path)} ({size / 1024 / 1024:.1f} MB)")
            with database_copy(db_path) as working_db, closing(
                open_database(str(working_db), db_key, db_salt)
            ) as conn:
                print("\n  Schema:")
                schema = analyze_schema(conn)

                print("\n  Extracting data:")
                row_count, summary = extract_all_data(conn, schema, output_dir, account_id)

                print("\n  Decoding messages:")
                messages = try_decode_postbox_messages(conn, output_dir, account_id)

            total_messages += row_count
            results[account_id] = {
                'status': 'success',
                'tables': summary,
                'total_rows': row_count,
                'message_fragments': len(messages)
            }

        except Exception as e:
            print("  FAILED: Cannot export decrypted account" if redact.REDACT else f"  FAILED: {e}")
            results[account_id] = {
                'status': 'failed',
                'error': str(e)
            }

    # Save summary
    summary_file = output_dir / "decrypt_summary.json"
    with redact.io_boundary("Cannot write decrypted summary"), open(summary_file, 'w') as f:
        json.dump({
            'timestamp': datetime.now(tz=timezone.utc).isoformat(),
            'backup_dir': redact.private_path(backup_dir),
            'total_rows': total_messages,
            'accounts': results
        }, f, indent=2)

    print(f"\n{'='*60}")
    if not paired:
        print(f"DONE: {total_messages} total rows extracted")
    print(f"Output: {redact.private_path(output_dir)}")
    print(f"Summary: {redact.private_path(summary_file)}")
    return results


if __name__ == "__main__":
    main()
