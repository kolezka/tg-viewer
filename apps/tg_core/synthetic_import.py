"""Local synthetic page adapter for exercising the archive history contract."""
import argparse
import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path

from .archive_store import check_archive_version, create_archive
from .archive_sync import sync_history


def _cursor(value):
    return value is None or isinstance(value, str) and bool(value)


def _pages(path, account, peer):
    if not path.is_file():
        raise ValueError
    fixture = json.loads(path.read_text(encoding='utf-8'))
    if (not isinstance(fixture, dict) or set(fixture) != {'format', 'account', 'peer', 'pages'}
            or fixture['format'] != 'synthetic-history-v1' or fixture['account'] != account
            or fixture['peer'] != peer or not isinstance(fixture['pages'], list)):
        raise ValueError
    pages = {}
    for page in fixture['pages']:
        if not isinstance(page, dict) or set(page) != {'cursor', 'next', 'rows'}:
            raise ValueError
        cursor, following, rows = page['cursor'], page['next'], page['rows']
        if (not _cursor(cursor) or not _cursor(following) or cursor in pages or not isinstance(rows, list)
                or any(not isinstance(row, list) or len(row) != 2 or type(row[0]) is not int
                       or not -(2**63) <= row[0] < 2**63 or not isinstance(row[1], str) for row in rows)):
            raise ValueError
        pages[cursor] = rows, following
    return pages


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    init = commands.add_parser('init', help='create a new empty archive; never overwrite')
    init.add_argument('--archive', required=True, type=Path)
    resume = commands.add_parser('resume', help='apply a synthetic fixture to an existing archive')
    resume.add_argument('--archive', required=True, type=Path)
    resume.add_argument('--account', required=True)
    resume.add_argument('--peer', required=True)
    resume.add_argument('--synthetic-pages', required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == 'init':
            create_archive(args.archive).close()
            return 0
        with closing(sqlite3.connect(args.archive.absolute().as_uri() + '?mode=rw', uri=True)) as db:
            check_archive_version(db)
            pages = None

            def fetch(account, peer, cursor):
                nonlocal pages
                if pages is None:
                    pages = _pages(args.synthetic_pages, account, peer)
                return pages[cursor]

            sync_history(db, args.account, args.peer, fetch, source='synthetic-history-v1')
        return 0
    except (ValueError, OSError, sqlite3.Error, KeyError, RecursionError):
        print('Synthetic import failed; check archive, scope and page fixture.', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print('Synthetic import interrupted; resume from the last committed page.', file=sys.stderr)
        return 130


if __name__ == '__main__':
    sys.exit(main())
