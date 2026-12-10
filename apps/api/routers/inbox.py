"""GET /api/inbox/*: read-only view of the DM inbox archive (tool.tg_inbox).

The archive holds plaintext private messages, so every route answers only to
loopback clients, even when the server itself is bound more widely.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Path as PathParam, Query, Request
from fastapi.responses import FileResponse

from api.mime import detect_mime
from api.models import InboxConversation, InboxMedia, InboxMessage, InboxRevision, InboxStatus
from tg_core.inbox_store import InboxStoreError, open_store_readonly

_LOOPBACK = {"127.0.0.1", "::1", "localhost"}


def _loopback_only(request: Request) -> None:
    host = request.client.host if request.client else None
    if host not in _LOOPBACK:
        raise HTTPException(status_code=403, detail="inbox is only served to this computer")


router = APIRouter(prefix="/api/inbox", tags=["inbox"], dependencies=[Depends(_loopback_only)])


def _inbox_dir(request: Request) -> Path:
    d = getattr(request.app.state, "inbox_dir", None)
    if d is None:
        raise HTTPException(status_code=503, detail="inbox not configured")
    return d


def _scope(request: Request) -> str | None:
    return getattr(request.app.state, "inbox_account", None)


@contextmanager
def _db(request: Request):
    """Read-only archive connection; any open or query failure is an explicit
    500, never an empty answer."""
    try:
        db = open_store_readonly(_inbox_dir(request) / "inbox.sqlite")
    except InboxStoreError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    try:
        yield db
    except sqlite3.DatabaseError as exc:
        raise HTTPException(status_code=500, detail=f"inbox archive unreadable: {exc}") from exc
    finally:
        db.close()


def _mime(path: Path) -> str:
    mime = detect_mime(path)
    if mime == "application/octet-stream":
        try:
            with open(path, "rb") as f:
                if f.read(4) == b"OggS":
                    return "audio/ogg"
        except OSError:
            pass
    return mime


@router.get("/status", response_model=InboxStatus)
def status(request: Request) -> InboxStatus:
    d = getattr(request.app.state, "inbox_dir", None)
    if d is None:
        return InboxStatus(configured=False, ok=False)
    try:
        db = open_store_readonly(d / "inbox.sqlite")
    except InboxStoreError as exc:
        return InboxStatus(configured=True, ok=False, error=str(exc))
    try:
        # Full scans so a damaged page shows up here, not as a healthy empty inbox.
        accounts = [a for (a,) in db.execute("SELECT DISTINCT account FROM messages ORDER BY account")]
        db.execute("SELECT count(text), count(raw_value) FROM messages").fetchone()
        db.execute("SELECT count(*) FROM links").fetchone()
    except sqlite3.DatabaseError as exc:
        return InboxStatus(configured=True, ok=False, error=f"inbox archive unreadable: {exc}")
    finally:
        db.close()
    scope = _scope(request)
    return InboxStatus(configured=True, ok=True, accounts=[a for a in accounts if scope in (None, a)])


@router.get("/conversations", response_model=list[InboxConversation])
def conversations(request: Request) -> list[InboxConversation]:
    scope = _scope(request)
    with _db(request) as db:
        rows = db.execute(
            """
            SELECT account, peer_id, max(peer_name), max(secret), count(*),
                   sum(gone_at IS NOT NULL), max(timestamp),
                   (SELECT text FROM messages m2 WHERE m2.account=m.account AND m2.peer_id=m.peer_id
                    ORDER BY timestamp DESC, first_seen_at DESC LIMIT 1)
            FROM messages m WHERE (? IS NULL OR account = ?)
            GROUP BY account, peer_id ORDER BY max(timestamp) DESC
            """,
            (scope, scope),
        ).fetchall()
    return [
        InboxConversation(account=a, peer_id=str(p), name=n, secret=bool(s), count=c,
                          gone_count=g or 0, last_ts=ts, last_text=t or "")
        for a, p, n, s, c, g, ts, t in rows
    ]


@router.get("/messages", response_model=list[InboxMessage])
def messages(
    request: Request,
    account: str = Query(...),
    peer_id: str = Query(..., pattern=r"^-?\d+$"),
    before_ts: int | None = Query(None),
    before_key: str | None = Query(None, pattern=r"^[0-9a-f]*$"),
    limit: int = Query(50, ge=1, le=500),
) -> list[InboxMessage]:
    """Newest first. Page with the last item's (ts, key_hex) as (before_ts, before_key)."""
    scope = _scope(request)
    if scope is not None and account != scope:
        raise HTTPException(status_code=404, detail="account not available")
    cursor_key = bytes.fromhex(before_key) if before_key else None
    objects = _inbox_dir(request) / "objects"
    with _db(request) as db:
        rows = db.execute(
            """
            SELECT key, timestamp, text, direction, first_seen_at, gone_at, media_refs_json
            FROM messages WHERE account=? AND peer_id=?
              AND (? IS NULL OR coalesce(timestamp, 0) < ?
                   OR (coalesce(timestamp, 0) = ? AND (? IS NULL OR key < ?)))
            ORDER BY coalesce(timestamp, 0) DESC, key DESC LIMIT ?
            """,
            (account, int(peer_id), before_ts, before_ts, before_ts, cursor_key, cursor_key, limit),
        ).fetchall()
        out = []
        for key, ts, text, direction, first_seen, gone_at, refs_json in rows:
            revisions = [
                InboxRevision(text=t, replaced_at=at)
                for t, at in db.execute(
                    "SELECT text, replaced_at FROM revisions WHERE account=? AND key=? ORDER BY id",
                    (account, key),
                )
            ]
            media = []
            for ref in json.loads(refs_json):
                fid = ref.get("file_id")
                if fid is None:
                    continue
                link = db.execute(
                    "SELECT l.sha256, l.name, o.size, l.complete, l.kind FROM links l "
                    "JOIN objects o USING(sha256) WHERE l.account=? AND l.key=? AND l.file_id=?",
                    (account, key, fid),
                ).fetchone()
                if link is None:
                    media.append(InboxMedia(file_id=str(fid), sha256=None, name=None, size=None,
                                            complete=False, kind=None, mime=None))
                else:
                    media.append(InboxMedia(file_id=str(fid), sha256=link[0], name=link[1], size=link[2],
                                            complete=bool(link[3]), kind=link[4], mime=_mime(objects / link[0])))
            out.append(InboxMessage(key_hex=bytes(key).hex(), ts=ts, text=text, direction=direction,
                                    first_seen_at=first_seen, gone_at=gone_at,
                                    revisions=revisions, media=media))
    return out


@router.get("/object/{sha256}")
def get_object(request: Request, sha256: str = PathParam(..., pattern=r"^[0-9a-f]{64}$")):
    # A content hash is an identifier, not authorization: only bytes linked to a
    # message in the selected account are served.
    scope = _scope(request)
    with _db(request) as db:
        linked = db.execute(
            "SELECT 1 FROM links WHERE sha256=? AND (? IS NULL OR account=?) LIMIT 1",
            (sha256, scope, scope),
        ).fetchone()
    path = _inbox_dir(request) / "objects" / sha256
    if linked is None or not path.is_file():
        raise HTTPException(status_code=404, detail="object not found")
    return FileResponse(path, media_type=_mime(path))
