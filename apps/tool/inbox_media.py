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
import re
import tempfile
import threading
from pathlib import Path

from tg_core.forensics import extract_file_id_from_filename
from tg_core.inbox_store import InboxStoreError, immediate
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


_TMP_PREFIX = ".tmp-"
_SHA256 = re.compile(r"[0-9a-f]{64}")
# Serializes byte publication with prune inside this process; the archive's
# capture lock (tg_inbox.acquire_lock) keeps other processes out.
_PUBLISH_LOCK = threading.Lock()


def capture_file(store, objects_dir: Path, path: Path, now: float, *, account: str | None) -> str | None:
    """Store `path` by content hash and record where it was seen. `account` is
    the account whose own media folder holds `path`; pass None for any folder
    more than one account can write, and the file will never be linked."""
    path = Path(path)
    if account == "":
        raise ValueError("account must be a non-empty id or None")
    if not _should_capture(path):
        return None
    # A unique name per call: two threads capturing the same name must not
    # write into one temp file and publish mixed bytes under one hash.
    fd, tmp_name = tempfile.mkstemp(prefix=_TMP_PREFIX, dir=objects_dir)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        got = _copy_hashing(path, tmp)
        if got is None:
            return None
        sha, size = got
        # Row and bytes are published as one step that prune cannot split. A
        # crash between replace and commit leaves orphan bytes, never a row
        # without bytes.
        with _PUBLISH_LOCK, immediate(store):
            store.execute(
                "INSERT INTO objects(sha256,size,first_seen_at,last_seen_at) VALUES (?,?,?,?) "
                "ON CONFLICT(sha256) DO UPDATE SET last_seen_at=max(coalesce(last_seen_at, 0), excluded.last_seen_at)",
                (sha, size, now, now),
            )
            store.execute(
                "INSERT OR IGNORE INTO observations(sha256,name,path,file_id,kind,seen_at,account) "
                "VALUES (?,?,?,?,?,?,?)",
                (sha, path.name, str(path), file_id_from_name(path.name), media_kind(path.name), now, account),
            )
            os.replace(tmp, Path(objects_dir) / sha)
    finally:
        tmp.unlink(missing_ok=True)
    return sha


def leftover_temp_files(objects_dir: Path) -> list[Path]:
    """Temp copies left by a crashed capture. Reported, never deleted: one may
    hold the only copy of a file Telegram has since purged."""
    return sorted(p for p in Path(objects_dir).iterdir() if p.name.startswith(_TMP_PREFIX))


# Only observations from this account's own media folder qualify; content
# dedup is global, provenance is not.
_BEST = """
SELECT o.sha256, o.name, o.kind FROM observations o JOIN objects b USING(sha256)
WHERE o.file_id=? AND o.account=?
ORDER BY o.kind='full' DESC, o.kind='preview' DESC, b.size DESC, o.seen_at DESC LIMIT 1
"""


def link_pending(store, account: str) -> int:
    """Link each media ref to its best observation from the same account: a
    full file first, then a preview, then the largest partial."""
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
                best = store.execute(_BEST, (fid, account)).fetchone()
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
    """Delete objects neither linked nor quarantined and not seen for max_age_s.

    Rows are deleted and committed before any file is removed, all under the
    publication lock, so no capture can republish a hash in between. A crash
    after commit leaves orphan bytes, which is safe."""
    objects_dir = Path(objects_dir)
    with _PUBLISH_LOCK:
        with immediate(store):
            stale = [sha for (sha,) in store.execute(
                "DELETE FROM objects WHERE coalesce(last_seen_at, first_seen_at) < ? "
                "AND NOT EXISTS (SELECT 1 FROM links l WHERE l.sha256 = objects.sha256) "
                "AND NOT EXISTS (SELECT 1 FROM legacy_links q WHERE q.sha256 = objects.sha256) "
                "RETURNING sha256",
                (now - max_age_s,),
            )]
            # The hash names a file path, and the archive may be supplied:
            # check every row before touching the filesystem.
            bad = [sha for sha in stale if not (isinstance(sha, str) and _SHA256.fullmatch(sha))]
            if bad:
                raise InboxStoreError(f"inbox archive malformed, invalid object hashes {bad[:5]!r}; nothing pruned")
            store.executemany("DELETE FROM observations WHERE sha256=?", [(s,) for s in stale])
        for sha in stale:
            (objects_dir / sha).unlink(missing_ok=True)
    return len(stale)


def backfill_media(store, objects_dir: Path, media_dir: Path, now: float, *, account: str | None) -> int:
    count = 0
    for p in Path(media_dir).rglob("*"):
        if p.is_file() and capture_file(store, objects_dir, p, now, account=account) is not None:
            count += 1
    return count
