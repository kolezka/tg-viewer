"""GET /api/chats — searchable/filterable chat list."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query, Request

from api.chats_logic import compute_chats
from api.models import Chat

from api.account_scope import checked_state, online_snapshot

router = APIRouter(prefix="/api", tags=["chats"])


@router.get("/chats", response_model=list[Chat])
def list_chats(
    request: Request,
    search: str = Query(""),
    type: str = Query("", description="Comma-separated: user, bot, group, channel, secret, fts"),
    user_id: str = Query(""),
    ids: str = Query("", description="Comma-separated chat ids to keep"),
    since: int | None = Query(None, description="Keep chats with a message at or after this Unix time"),
    until: int | None = Query(None, description="Keep chats with a message at or before this Unix time"),
    source: Literal["", "local", "online"] = Query("", description="Keep chats with rows from this source"),
) -> list[Chat]:
    state = checked_state(request)
    raw = compute_chats(
        state, search=search, type_filter=type, user_id=user_id, ids=ids, since=since, until=until,
        source=source, online=online_snapshot(request, source),
    )
    return [Chat(**c) for c in raw]
