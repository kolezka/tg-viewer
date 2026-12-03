"""GET /api/messages — paginated/filterable messages with FTS dedup."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query, Request

from api.models import MessagesPage
from api.services import messages

from api.account_scope import checked_state, online_snapshot

router = APIRouter(prefix="/api", tags=["messages"])


@router.get("/messages", response_model=MessagesPage)
def list_messages(
    request: Request,
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=1000),
    database: str = Query(""),
    search: str = Query(""),
    peer_id: str = Query("", description="Comma-separated conversation peer ids"),
    since: int | None = Query(None, description="Inclusive lower bound, Unix seconds. Excludes undated FTS rows."),
    until: int | None = Query(None, description="Inclusive upper bound, Unix seconds. Excludes undated FTS rows."),
    order: Literal["asc", "desc"] = Query("desc"),
    offset: int | None = Query(None, ge=0, description="Start index; overrides page"),
    anchor: str = Query("", description="Message key to locate; 404 when unknown or stale"),
    source: Literal["", "local", "online"] = Query("", description="Only rows from the local export or the online archive"),
) -> MessagesPage:
    return messages.list_messages(
        checked_state(request, database),
        page=page,
        per_page=per_page,
        database=database,
        search=search,
        peer_id=peer_id,
        since=since,
        until=until,
        order=order,
        offset=offset,
        anchor=anchor,
        source=source,
        online=online_snapshot(request, source),
    )
