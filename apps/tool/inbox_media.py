"""Copy Telegram media files into the inbox the moment they appear, then link
them to captured messages by file_id. A file may arrive before or after its
message row, and Telegram may delete it seconds later, so capture never waits
for the link.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

from tg_core.forensics import extract_file_id_from_filename
from tool.tg_watcher import _should_capture, _stream_into


def file_id_from_name(name: str) -> int | None:
    base = name
    if "_partial" in base:
        base = base.split("_partial", 1)[0]
    return extract_file_id_from_filename(base)


def capture_file(store, objects_dir: Path, path: Path, now: float) -> str | None:
    path = Path(path)
    if not _should_capture(path):
        return None
    tmp = Path(objects_dir) / f".tmp-{os.getpid()}-{path.name}"
    try:
        with open(tmp, "wb") as dst:
            sha = _stream_into(path, dst)
        if sha is None:
            return None
        size = tmp.stat().st_size
        os.replace(tmp, Path(objects_dir) / sha)
    except OSError:
        return None
    finally:
        tmp.unlink(missing_ok=True)
    complete = 0 if "_partial" in path.name else 1
    with store:
        store.execute(
            "INSERT OR IGNORE INTO objects(sha256,size,name,path,first_seen_at,complete,file_id) "
            "VALUES (?,?,?,?,?,?,?)",
            (sha, size, path.name, str(path), now, complete, file_id_from_name(path.name)),
        )
    return sha


def link_pending(store, account: str) -> int:
    """Link each media ref to its best object (complete first, then largest)."""
    changed = 0
    msgs = store.execute(
        "SELECT key, media_refs_json FROM messages WHERE account=? AND media_refs_json != '[]'",
        (account,),
    ).fetchall()
    with store:
        for key, refs_json in msgs:
            for ref in json.loads(refs_json):
                fid = ref.get("file_id")
                if fid is None:
                    continue
                best = store.execute(
                    "SELECT sha256 FROM objects WHERE file_id=? ORDER BY complete DESC, size DESC LIMIT 1",
                    (fid,),
                ).fetchone()
                if best is None:
                    continue
                current = store.execute(
                    "SELECT sha256 FROM links WHERE account=? AND key=? AND file_id=?",
                    (account, key, fid),
                ).fetchone()
                if current and current[0] == best[0]:
                    continue
                store.execute(
                    "INSERT INTO links VALUES (?,?,?,?) ON CONFLICT(account,key,file_id) "
                    "DO UPDATE SET sha256=excluded.sha256",
                    (account, key, fid, best[0]),
                )
                changed += 1
    return changed


def prune_unlinked(store, objects_dir: Path, now: float, max_age_s: int = 86400) -> int:
    stale = [sha for (sha,) in store.execute(
        "SELECT sha256 FROM objects WHERE first_seen_at < ? "
        "AND sha256 NOT IN (SELECT sha256 FROM links)",
        (now - max_age_s,),
    )]
    with store:
        for sha in stale:
            (Path(objects_dir) / sha).unlink(missing_ok=True)
            store.execute("DELETE FROM objects WHERE sha256=?", (sha,))
    return len(stale)


def backfill_media(store, objects_dir: Path, media_dir: Path, now: float) -> int:
    count = 0
    for p in Path(media_dir).rglob("*"):
        if p.is_file() and capture_file(store, objects_dir, p, now) is not None:
            count += 1
    return count
