"""Copy Telegram media files into the inbox the moment they appear, then link
them to captured messages by file_id. A file may arrive before or after its
message row, and Telegram may delete it seconds later, so capture never waits
for the link.

Bytes are stored once per sha256 (`objects`); every name a file was seen under
is a separate observation, so a forwarded file shared by two file_ids, or a
`_partial` renamed in place, keeps its identity.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from tg_core.forensics import extract_file_id_from_filename
from tg_core.inbox_store import immediate
from tool.tg_watcher import _should_capture

_CHUNK = 1 << 20


def file_id_from_name(name: str) -> int | None:
    base = name
    if "_partial" in base:
        base = base.split("_partial", 1)[0]
    return extract_file_id_from_filename(base)


def media_kind(name: str) -> str:
    """'partial' while Telegram is still writing, 'preview' for a document
    thumbnail, otherwise 'full'."""
    if "_partial" in name:
        return "partial"
    if name.startswith("telegram-cloud-document-size-"):
        return "preview"
    return "full"


def _copy_hashing(src: Path, tmp: Path) -> tuple[str, int] | None:
    """Stream src into tmp. A source that vanished or is unreadable returns
    None (Telegram purged it); any failure writing tmp raises."""
    try:
        fin = open(src, "rb")
    except OSError:
        return None
    h, size = hashlib.sha256(), 0
    with fin, open(tmp, "wb") as fout:
        while True:
            try:
                chunk = fin.read(_CHUNK)
            except OSError:
                return None
            if not chunk:
                break
            h.update(chunk)
            fout.write(chunk)
            size += len(chunk)
    return (h.hexdigest(), size) if size else None


def capture_file(store, objects_dir: Path, path: Path, now: float) -> str | None:
    path = Path(path)
    if not _should_capture(path):
        return None
    tmp = Path(objects_dir) / f".tmp-{os.getpid()}-{path.name}"
    try:
        got = _copy_hashing(path, tmp)
        if got is None:
            return None
        sha, size = got
        os.replace(tmp, Path(objects_dir) / sha)
    finally:
        tmp.unlink(missing_ok=True)
    with immediate(store):
        store.execute("INSERT OR IGNORE INTO objects(sha256,size,first_seen_at) VALUES (?,?,?)", (sha, size, now))
        store.execute(
            "INSERT OR IGNORE INTO observations(sha256,name,path,file_id,kind,seen_at) VALUES (?,?,?,?,?,?)",
            (sha, path.name, str(path), file_id_from_name(path.name), media_kind(path.name), now),
        )
    return sha


_BEST = """
SELECT o.sha256, o.name, o.kind FROM observations o JOIN objects b USING(sha256)
WHERE o.file_id=?
ORDER BY o.kind='full' DESC, o.kind='preview' DESC, b.size DESC, o.seen_at DESC LIMIT 1
"""


def link_pending(store, account: str) -> int:
    """Link each media ref to its best observation: a full file first, then a
    preview, then the largest partial."""
    changed = 0
    with immediate(store):
        msgs = store.execute(
            "SELECT key, media_refs_json FROM messages WHERE account=? AND media_refs_json != '[]'",
            (account,),
        ).fetchall()
        for key, refs_json in msgs:
            for ref in json.loads(refs_json):
                fid = ref.get("file_id")
                if fid is None:
                    continue
                best = store.execute(_BEST, (fid,)).fetchone()
                if best is None:
                    continue
                sha, name, kind = best
                current = store.execute(
                    "SELECT sha256, name FROM links WHERE account=? AND key=? AND file_id=?",
                    (account, key, fid),
                ).fetchone()
                if current == (sha, name):
                    continue
                store.execute(
                    "INSERT INTO links(account,key,file_id,sha256,name,complete,kind) VALUES (?,?,?,?,?,?,?) "
                    "ON CONFLICT(account,key,file_id) DO UPDATE SET sha256=excluded.sha256, "
                    "name=excluded.name, complete=excluded.complete, kind=excluded.kind",
                    (account, key, fid, sha, name, int(kind == "full"), kind),
                )
                changed += 1
    return changed


def prune_unlinked(store, objects_dir: Path, now: float, max_age_s: int = 86400) -> int:
    # Decide and delete rows under one write lock, then remove bytes: a link
    # committed meanwhile either blocks us or makes the row ineligible.
    with immediate(store):
        stale = [sha for (sha,) in store.execute(
            "DELETE FROM objects WHERE first_seen_at < ? "
            "AND NOT EXISTS (SELECT 1 FROM links l WHERE l.sha256 = objects.sha256) RETURNING sha256",
            (now - max_age_s,),
        )]
        store.executemany("DELETE FROM observations WHERE sha256=?", [(s,) for s in stale])
    for sha in stale:
        (Path(objects_dir) / sha).unlink(missing_ok=True)
    return len(stale)


def backfill_media(store, objects_dir: Path, media_dir: Path, now: float) -> int:
    count = 0
    for p in Path(media_dir).rglob("*"):
        if p.is_file() and capture_file(store, objects_dir, p, now) is not None:
            count += 1
    return count
