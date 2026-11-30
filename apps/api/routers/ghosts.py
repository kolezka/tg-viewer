"""GET /api/ghosts — messages that diverged between two parsed_data snapshots."""

from __future__ import annotations

from fastapi import APIRouter, Query, Request

from api.models import GhostPage
from api.services import ghosts

from api.account_scope import checked_state

router = APIRouter(prefix="/api", tags=["ghosts"])


@router.get("/ghosts", response_model=GhostPage)
def list_ghosts(
    request: Request,
    account: str = Query(""),
    kind: str = Query("removed"),
    search: str = Query(""),
    page: int = Query(1, ge=1),
    per_page: int = Query(60, ge=1, le=1000),
) -> GhostPage:
    return ghosts.list_ghosts(
        checked_state(request, account),
        account=account,
        kind=kind,
        search=search,
        page=page,
        per_page=per_page,
    )
