"""Search current message text in one imported v2 archive conversation."""

import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from .archive_store import _APPLICATION_ID, READABLE_VERSIONS


def search(archive: Path, account: str, peer: str, substring: str, limit: int):
    if not account or not peer or not substring:
        raise ValueError('account, peer and substring must not be empty')
    if not 1 <= limit <= 1000:
        raise ValueError('limit must be between 1 and 1000')
    uri = archive.absolute().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        # The cursor and messages must describe the same committed archive page.
        db.execute('BEGIN')
        if (db.execute('PRAGMA application_id').fetchone()[0] != _APPLICATION_ID or
                db.execute('PRAGMA user_version').fetchone()[0] not in READABLE_VERSIONS):
            raise ValueError('unsupported archive database')
        history = db.execute('SELECT cursor FROM history WHERE account=? AND peer=?', (account, peer)).fetchone()
        if history is None:
            raise ValueError('conversation not imported')
        db.row_factory = sqlite3.Row
        rows = db.execute('SELECT message_id, text, source, observed_at FROM messages '
                          'WHERE account=? AND peer=? AND instr(text, ?) > 0 ORDER BY message_id LIMIT ?',
                          (account, peer, substring, limit))
        return {'account': account, 'peer': peer, 'backfill_finished': history[0] is None,
                'matches': [dict(row) for row in rows]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path, help='existing v2 SQLite archive path')
    parser.add_argument('substring', help='case-sensitive literal substring')
    parser.add_argument('--account', required=True)
    parser.add_argument('--peer', required=True)
    parser.add_argument('--limit', type=int, default=20, help='maximum matches, 1 to 1000 (default: 20)')
    args = parser.parse_args()
    try:
        print(json.dumps(search(args.archive, args.account, args.peer, args.substring, args.limit)))
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.exit(1, f'error: {exc}\n')


if __name__ == '__main__':
    main()
