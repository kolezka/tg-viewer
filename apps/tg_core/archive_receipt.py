"""Offline unkeyed comparison of one conversation against a separately kept receipt."""

import argparse
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from .archive_store import _APPLICATION_ID, READABLE_VERSIONS


_FORMAT = 'tg-archive-v2-receipt-v1'


def conversation_receipt(archive: Path, account: str, peer: str) -> bytes:
    if not account or not peer:
        raise ValueError('account and peer are required')
    digest = hashlib.sha256()

    def record(*values):
        digest.update(json.dumps(values, ensure_ascii=False, separators=(',', ':'),
                                 allow_nan=False).encode('utf-8') + b'\n')

    scope = (account, peer)
    with closing(sqlite3.connect(archive.absolute().as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        if (db.execute('PRAGMA application_id').fetchone()[0] != _APPLICATION_ID or
                db.execute('PRAGMA user_version').fetchone()[0] not in READABLE_VERSIONS):
            raise ValueError('expected a v2 or v3 archive')
        history = db.execute('SELECT cursor FROM history WHERE account=? AND peer=?', scope).fetchone()
        if history is None:
            raise ValueError('conversation not imported')
        record(_FORMAT, account, peer)
        record('history', history[0])
        for table, order in [('messages', 'message_id'), ('prior_observations', 'sequence')]:
            # Global sequence gaps belong to other conversations; commit to relative order only.
            for row in db.execute(f'SELECT message_id,text,source,observed_at FROM {table} '
                                  f'WHERE account=? AND peer=? ORDER BY {order}', scope):
                record(table, *row)
    state = 'complete' if history[0] is None else 'partial'
    return f'{_FORMAT} {state} sha256:{digest.hexdigest()}\n'.encode('ascii')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['create', 'compare'])
    parser.add_argument('archive', type=Path)
    parser.add_argument('--account', required=True)
    parser.add_argument('--peer', required=True)
    parser.add_argument('receipt', type=Path, help='separately kept receipt file')
    args = parser.parse_args(argv)
    try:
        actual = conversation_receipt(args.archive, args.account, args.peer)
        if args.action == 'create':
            with tempfile.NamedTemporaryFile(dir=args.receipt.parent) as stage:
                stage.write(actual)
                stage.flush()
                os.link(stage.name, args.receipt)
        else:
            with args.receipt.open('rb') as saved:
                if saved.read(len(actual) + 1) != actual:
                    print('receipt mismatch', file=sys.stderr)
                    return 1
            print('receipt matches')
    except (ValueError, OSError, sqlite3.Error, TypeError) as exc:
        print(f'archive receipt: {exc}', file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
