#!/usr/bin/env python3
"""
postbox_parser.py — Parse Telegram Postbox database format
Extracts messages, peer info, and metadata from decrypted SQLCipher databases.

Tables in Telegram Postbox:
  t2  - Peers (users, channels, groups) with serialized info
  t3  - Peer presence/status
  t4  - Message index (key=peer+msgid, value=small metadata)
  t6  - Media references
  t7  - Full message data (key=peer+msgid+ns, value=serialized message)
  t12 - Message tags/labels
  t62 - Message global index
  ft41_content - Full-text search index of messages
"""

import json
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import log_parser, redact
# Re-export the original parser interface for existing callers.
from .postbox.export import (  # noqa: F401
    export_account,
)
from .postbox.fts import (  # noqa: F401
    parse_messages_from_fts,
)
from .postbox.media import (  # noqa: F401
    MIME_SIGNATURES,
    build_media_catalog,
    build_media_index,
    classify_media_type,
    detect_mime_type,
    extract_media_refs,
    resolve_media_files,
)
from .postbox.messages import (  # noqa: F401
    _MESSAGE_OPTIONAL_FIELDS,
    _METADATA_SUBSTRINGS,
    MESSAGE_FLAG_INCOMING,
    METADATA_STRINGS,
    _looks_like_metadata,
    decode_message_flags,
    extract_text_from_message,
    message_is_outgoing,
    parse_message_key,
    parse_messages_from_t7,
)
from .postbox.peers import (  # noqa: F401
    parse_peer_from_t2,
)
from tg_core.snapshot_copy import database_copy


def open_database(db_path: str, db_key: bytes, db_salt: bytes):
    """Open SQLCipher database with Telegram settings."""
    try:
        import sqlcipher3
    except ImportError:
        print("ERROR: sqlcipher3 required. Install with: pip install sqlcipher3")
        sys.exit(1)

    hex_key = (db_key + db_salt).hex()
    conn = sqlcipher3.connect(db_path)
    conn.execute("PRAGMA cipher_default_plaintext_header_size = 32")
    conn.execute(f'PRAGMA key = "x\'{hex_key}\'"')

    # Verify
    count = conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
    print(f"  Database opened: {count} schema objects")
    return conn


def main():
    import argparse

    parser = argparse.ArgumentParser(description='Parse Telegram Postbox database')
    parser.add_argument('backup_dir', help='Backup directory with account-* folders')
    parser.add_argument('--db-key', help='Hex database key (32 bytes)')
    parser.add_argument('--db-salt', help='Hex database salt (16 bytes)')
    parser.add_argument('--output', help='Output directory')
    parser.add_argument('--account', help='Only process specific account ID')
    parser.add_argument('--redact', action='store_true',
                        help='Mask sensitive values (account IDs, keys, paths) in console output')
    from .tg_appstore_decrypt import add_key_arguments, load_database_key
    add_key_arguments(parser)

    args = parser.parse_args()
    redact.set_enabled(args.redact)
    backup_dir = Path(args.backup_dir)

    with redact.io_boundary("Cannot inspect backup directory"):
        if not backup_dir.exists():
            print(f"ERROR: {redact.private_path(backup_dir)} not found")
            sys.exit(1)

    # Get keys
    if args.db_key and args.db_salt:
        db_key = bytes.fromhex(args.db_key)
        db_salt = bytes.fromhex(args.db_salt)
    else:
        db_key, db_salt = load_database_key(args, backup_dir)
        print(f"  Key: {redact.hexkey(db_key.hex()[:8] + '...' + db_key.hex()[-4:])}")
        print(f"  Salt: {redact.hexkey(db_salt.hex()[:8] + '...' + db_salt.hex()[-4:])}")

    output_dir = Path(args.output) if args.output else backup_dir / "parsed_data"
    parse_snapshot(backup_dir, output_dir, args.account or None, db_key, db_salt)


def parse_snapshot(
    backup_dir: Path, output_dir: Path, account_id: str | None, db_key: bytes, db_salt: bytes, *, paired: bool = False
) -> dict[str, dict[str, Any]]:
    with redact.io_boundary("Cannot create parsed output directory"):
        output_dir.mkdir(parents=True, exist_ok=True)

    # Find accounts
    if account_id is not None:
        account_dirs = [backup_dir / f"account-{account_id}"]
    else:
        with redact.io_boundary("Cannot list backup account directories"):
            account_dirs = sorted(backup_dir.glob("account-*"))

    if not account_dirs:
        print("No account directories found")
        if not paired:
            sys.exit(1)

    # Pre-parse logs once per backup (logs are at backup root, not per-account).
    log_events: Optional[List[Dict[str, Any]]] = None
    logs_dir = backup_dir / "logs"
    with redact.io_boundary("Cannot read snapshot forensic logs"):
        if logs_dir.is_dir():
            print(f"\nParsing forensic logs from {redact.private_path(logs_dir)}...")
            log_events = log_parser.parse_logs_dir(logs_dir)
            counts = log_parser.summarize(log_events)
            counts.pop('__ghosts__', None)
            breakdown = ", ".join(f"{k}={v}" for k, v in sorted(counts.items()))
            print(f"  {len(log_events)} log events ({breakdown})")

    results = {}

    for account_dir in account_dirs:
        with redact.io_boundary("Cannot inspect backup account directory"):
            if not paired and not account_dir.is_dir():
                continue

        account_id = account_dir.name.replace('account-', '')
        db_path = account_dir / "postbox" / "db" / "db_sqlite"

        try:
            try:
                size = db_path.stat().st_size
            except FileNotFoundError:
                if paired:
                    results[account_id] = {'error': 'No database found'}
                if not (paired and redact.REDACT):
                    print(f"\nAccount {redact.account(account_id)}: no database")
                continue
            if paired and size == 0:
                raise ValueError('Database file is empty')

            print(f"\n{'='*60}")
            print(f"Account: {redact.account(account_id)} ({size / 1024 / 1024:.1f} MB)")
            print(f"{'='*60}")
            with database_copy(db_path) as working_db, closing(
                open_database(str(working_db), db_key, db_salt)
            ) as conn:
                result = export_account(
                    conn, account_id, output_dir, backup_dir, log_events=log_events
                )
            results[account_id] = result
        except Exception as e:
            print("  ERROR: Cannot export parsed account" if redact.REDACT else f"  ERROR: {e}")
            results[account_id] = {'error': str(e)}

    # Save summary
    summary = {
        'timestamp': datetime.now(tz=timezone.utc).isoformat(),
        'backup_dir': str(backup_dir),
        'accounts': results,
        'total_messages': sum(r.get('total_messages', 0) for r in results.values())
    }

    with redact.io_boundary("Cannot write parsed summary"), open(output_dir / 'summary.json', 'w', encoding='utf-8') as f:
        json.dump(summary, f, indent=2, ensure_ascii=False)

    print(f"\n{'='*60}")
    if not paired:
        print("EXPORT COMPLETE")
    print(f"  Total messages: {summary['total_messages']:,}")
    print(f"  Output: {redact.private_path(output_dir)}")
    print(f"{'='*60}")
    return results


if __name__ == '__main__':
    main()
