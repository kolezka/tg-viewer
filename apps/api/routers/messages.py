"""GET /api/messages — paginated/filterable messages with FTS dedup."""

from __future__ import annotations

from fastapi import APIRouter, Query, Request

from api.models import MessagesPage
from api.services import messages

from api.account_scope import checked_state

router = APIRouter(prefix="/api", tags=["messages"])


@router.get("/messages", response_model=MessagesPage)
def list_messages(
    request: Request,
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=1000),
    database: str = Query(""),
    search: str = Query(""),
    peer_id: str = Query(""),
) -> MessagesPage:
    return messages.list_messages(
        checked_state(request, database),
        page=page,
        per_page=per_page,
        database=database,
        search=search,
        peer_id=peer_id,
    )
