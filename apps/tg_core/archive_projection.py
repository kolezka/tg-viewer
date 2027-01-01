"""Write a private JSON projection of one previously imported conversation."""

import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from .archive_store import _APPLICATION_ID, READABLE_VERSIONS


def project(archive: Path, account: str, peer: str, output: Path) -> None:
    uri = archive.absolute().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.execute('BEGIN')
        if (db.execute('PRAGMA application_id').fetchone()[0] != _APPLICATION_ID or
                db.execute('PRAGMA user_version').fetchone()[0] not in READABLE_VERSIONS):
            raise ValueError('unsupported archive database')
        history = db.execute('SELECT cursor FROM history WHERE account=? AND peer=?', (account, peer)).fetchone()
        if history is None:
            raise ValueError('conversation not imported')
        if history[0] is not None:
            raise ValueError('history import incomplete')
        db.row_factory = sqlite3.Row
        rows = db.execute('SELECT account, peer AS peer_id, message_id, text, source, observed_at '
                          'FROM messages WHERE account=? AND peer=? ORDER BY message_id', (account, peer))
        with tempfile.NamedTemporaryFile(dir=output.parent, mode='w', encoding='utf-8') as stage:
            stage.write('[')
            for i, row in enumerate(rows):
                if i:
                    stage.write(',')
                json.dump(dict(row), stage, ensure_ascii=False, allow_nan=False)
            stage.write(']\n')
            stage.flush()
            os.link(stage.name, output)
