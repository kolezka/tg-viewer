"""GET /api/media (catalog) and /api/media/{account_id}/{filename} (file)."""

from __future__ import annotations

import os
import re
from typing import BinaryIO, Iterator

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse, Response, StreamingResponse

from tg_core.postbox.media import detect_mime_header, detect_mime_type
from api.models import MediaPage
from api.services import media

from api.account_scope import checked_state
from tg_core.media_cipher import MediaLockedError, is_encrypted, open_media

router = APIRouter(prefix="/api", tags=["media"])

ACCOUNT_RE = re.compile(r"^account-\d+$")
# Empty, or comma-separated integers.
PEER_IDS = r"^(-?\d+(,-?\d+)*)?$"
RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")


def _chunks(source: BinaryIO, remaining: int) -> Iterator[bytes]:
    with source:
        while remaining and (chunk := source.read(min(remaining, 256 * 1024))):
            remaining -= len(chunk)
            yield chunk


def _decrypted_response(source: BinaryIO, range_header: str, headers: dict[str, str]) -> Response:
    """Stream plaintext with single-range support, which video seeking needs."""
    mime = detect_mime_header(source.read(12))
    size = source.seek(0, os.SEEK_END)
    start, end, status = 0, size - 1, 200
    match = RANGE_RE.match(range_header)
    if match and any(match.groups()):
        first, last = match.groups()
        if first:
            start, end = int(first), min(int(last), size - 1) if last else size - 1
        else:
            start = max(0, size - int(last))
        if start >= size or start > end:
            source.close()
            return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
        status = 206
        headers = {**headers, "Content-Range": f"bytes {start}-{end}/{size}"}
    source.seek(start)
    length = end - start + 1
    return StreamingResponse(
        _chunks(source, length), status_code=status, media_type=mime,
        headers={**headers, "Accept-Ranges": "bytes", "Content-Length": str(length)},
    )


@router.get("/media", response_model=MediaPage)
def list_media(
    request: Request,
    search: str = Query(""),
    type: str = Query(""),
    account: str = Query(""),
    peer_id: str = Query(
        "",
        pattern=PEER_IDS,
        description="Comma-separated conversation peer ids; matches the linked message's peer",
    ),
    since: int | None = Query(
        None, description="Inclusive lower bound on the linked message time, Unix seconds. Excludes unlinked files."
    ),
    until: int | None = Query(
        None, description="Inclusive upper bound on the linked message time, Unix seconds. Excludes unlinked files."
    ),
    page: int = Query(1, ge=1),
    per_page: int = Query(60, ge=1, le=1000),
) -> MediaPage:
    if since is not None and until is not None and since > until:
        raise HTTPException(status_code=422, detail="since must not be after until")
    return media.list_media(
        checked_state(request, account),
        search=search,
        type=type,
        account=account,
        page=page,
        per_page=per_page,
        peer_ids={p for p in peer_id.split(",") if p},
        since=since,
        until=until,
    )


@router.get("/media/{account_id}/{filename}")
def serve_media(account_id: str, filename: str, request: Request):
    if not ACCOUNT_RE.match(account_id):
        raise HTTPException(status_code=400, detail="Invalid account ID")
    if ".." in filename or "/" in filename or "\\" in filename:
        raise HTTPException(status_code=400, detail="Invalid filename")

    state = checked_state(request, account_id)
    if state.invalid_media_location:
        raise HTTPException(status_code=422, detail="Media location unavailable: invalid or unreadable export summary")
    if not state.backup_dir:
        raise HTTPException(status_code=404, detail="No backup directory configured")

    media_dir = state.backup_dir / account_id / "postbox" / "media"
    filepath = media_dir / filename

    # Links point into the live container by absolute path. Prefer the backup's
    # own copy of the target, which the link stands for.
    if filepath.is_symlink():
        copied = media_dir / os.path.basename(os.readlink(filepath))
        if copied.is_file() and not copied.is_symlink():
            filepath = copied

    # A dangling symlink is a tombstone for media Telegram purged (see the
    # `deleted` media_type). It resolves to an absolute path in the live
    # container, so without this branch it would trip the traversal guard
    # below and answer 403 — misleading for 133 everyday files, and it would
    # bury a genuine escape attempt among them in the logs.
    if filepath.is_symlink() and not filepath.exists():
        raise HTTPException(status_code=410, detail="Media purged by Telegram")

    # The filename-level check above ('..', '/', '\\') already prevents
    # URL-based traversal — that's the only attacker-controlled input here.
    # Telegram backups commonly include symlinks pointing elsewhere *within*
    # the backup tree (e.g. secret-chat media files), so a media file may be a
    # symlink whose resolved target still lives under backup_dir. We allow that
    # but reject any resolved path that escapes the backup root (defense in
    # depth). is_relative_to is available on Python 3.9+.
    resolved = filepath.resolve()
    root = state.backup_dir.resolve()
    if not resolved.is_relative_to(root):
        raise HTTPException(status_code=403, detail="Path outside backup root")

    if not filepath.is_file():
        raise HTTPException(status_code=404, detail="File not found")

    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    if is_encrypted(filepath):
        try:
            source = open_media(filepath, state.media_keys.get(account_id))
        except MediaLockedError as exc:
            raise HTTPException(status_code=422, detail=f"{exc}. Run parse again on this backup.") from exc
        return _decrypted_response(source, request.headers.get("range", ""), headers)

    return FileResponse(str(filepath), media_type=detect_mime_type(filepath), headers=headers)
