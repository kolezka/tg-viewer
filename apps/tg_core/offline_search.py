"""Build and query a standalone FTS5 index over selected parsed message arrays."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile


def reject_constant(token):
    raise ValueError(f"invalid JSON constant {token}")


def message_rows(source):
    if not source.is_file():
        raise ValueError(f"{source}: expected a regular file")
    try:
        with source.open(encoding="utf-8") as stream:
            messages = json.load(stream, parse_constant=reject_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{source}: invalid JSON: {exc}") from exc
    if not isinstance(messages, list):
        raise ValueError(f"{source}: expected a JSON array")
    for offset, item in enumerate(messages):
        if not isinstance(item, dict) or not isinstance(item.get("text"), str):
            raise ValueError(f"{source}[{offset}]: expected an object with string text")
        text = item["text"]
        try:
            text.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise ValueError(f"{source}[{offset}]: text contains an unpaired surrogate") from exc
        yield str(source), offset, text


def build(output, sources):
    if os.path.lexists(output):
        raise FileExistsError(f"output already exists: {output}")
    count = 0
    with tempfile.TemporaryDirectory(dir=output.parent) as stage:
        staged_db = Path(stage) / "index.db"
        staged_db.touch(mode=0o600)
        with closing(sqlite3.connect(staged_db)) as db, db:
            db.execute("CREATE VIRTUAL TABLE messages USING fts5(source UNINDEXED, offset UNINDEXED, text)")
            for source in sources:
                rows = db.executemany("INSERT INTO messages(source, offset, text) VALUES (?, ?, ?)",
                                      message_rows(source.absolute()))
                count += rows.rowcount
        # Publish only after close, without a race that could replace another file.
        os.link(staged_db, output)
    return count


def search(index, phrase, limit):
    if not phrase.strip() or '\x00' in phrase:
        raise ValueError("expected a nonblank phrase without NUL characters")
    if limit < 1 or limit > 1000:
        raise ValueError("limit must be between 1 and 1000")
    literal = '"' + phrase.replace('"', '""') + '"'
    uri = index.absolute().as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(
            "SELECT source, offset, text FROM messages WHERE messages MATCH ? ORDER BY rank, rowid LIMIT ?",
            (literal, limit),
        )]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    builder = commands.add_parser("build", help="index selected synthetic JSON arrays into a new file")
    builder.add_argument("output", type=Path)
    builder.add_argument("sources", nargs="+", type=Path)
    finder = commands.add_parser("search", help="print ranked literal phrase matches as JSON")
    finder.add_argument("index", type=Path)
    finder.add_argument("phrase")
    finder.add_argument("--limit", type=int, default=20, help="maximum matches, 1 to 1000 (default: 20)")
    args = parser.parse_args()
    try:
        if args.command == "build":
            print(f"Indexed {build(args.output, args.sources)} messages")
        else:
            print(json.dumps(search(args.index, args.phrase, args.limit)))
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.exit(1, f"error: {exc}\n")


if __name__ == "__main__":
    main()
