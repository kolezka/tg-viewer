"""GET /api/media (catalog) and /api/media/{account_id}/{filename} (file)."""

from __future__ import annotations

import re

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import FileResponse

from tg_core.postbox.media import detect_mime_type
from api.models import MediaPage
from api.services import media

from api.account_scope import checked_state

router = APIRouter(prefix="/api", tags=["media"])

ACCOUNT_RE = re.compile(r"^account-\d+$")
# Empty, or comma-separated integers.
PEER_IDS = r"^(-?\d+(,-?\d+)*)?$"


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

    return FileResponse(
        str(filepath),
        media_type=detect_mime_type(filepath),
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
