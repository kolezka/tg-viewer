"""Export one message's local archive observations, not server edit history."""

import argparse
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from .archive_store import _APPLICATION_ID, READABLE_VERSIONS


def export_observations(archive: Path, account: str, peer: str, message_id: int, output: Path) -> None:
    if not account or not peer:
        raise ValueError('account and peer must be nonempty')
    scope = (account, peer, message_id)
    with closing(sqlite3.connect(archive.absolute().as_uri() + '?mode=ro', uri=True)) as db:
        db.execute('BEGIN')
        if (db.execute('PRAGMA application_id').fetchone()[0] != _APPLICATION_ID or
                db.execute('PRAGMA user_version').fetchone()[0] not in READABLE_VERSIONS):
            raise ValueError('unsupported archive database')
        db.row_factory = sqlite3.Row
        current = db.execute('SELECT text, source, observed_at FROM messages '
                             'WHERE account=? AND peer=? AND message_id=?', scope).fetchone()
        if current is None:
            raise ValueError('message not observed in selected scope')
        prior = db.execute('SELECT text, source, observed_at FROM prior_observations '
                           'WHERE account=? AND peer=? AND message_id=? ORDER BY sequence', scope)
        observations = [dict(row, current=False) for row in prior]
        observations.append(dict(current, current=True))

    with tempfile.NamedTemporaryFile(dir=output.parent, mode='w', encoding='utf-8') as stage:
        json.dump({'kind': 'archive_observations', 'account': account, 'peer_id': peer,
                   'message_id': message_id, 'observations': observations}, stage, ensure_ascii=False)
        stage.write('\n')
        stage.flush()
        os.link(stage.name, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--account', required=True)
    parser.add_argument('--peer', required=True)
    parser.add_argument('--message-id', required=True, type=int)
    parser.add_argument('--output', required=True, type=Path)
    args = parser.parse_args()
    try:
        export_observations(args.archive, args.account, args.peer, args.message_id, args.output)
    except (ValueError, OSError, sqlite3.Error, OverflowError) as exc:
        parser.exit(1, f'Observation export failed: {exc}\n')


if __name__ == '__main__':
    main()
