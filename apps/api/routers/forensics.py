"""GET /api/forensics — files joined across storage / log / message sources."""

from __future__ import annotations

from fastapi import APIRouter, Query, Request

from api.models import ForensicPage
from api.services import forensics

from api.account_scope import checked_state

router = APIRouter(prefix="/api", tags=["forensics"])


@router.get("/forensics", response_model=ForensicPage)
def list_forensics(
    request: Request,
    tombstone_only: bool = Query(False),
    with_message: bool = Query(False),
    with_log: bool = Query(False),
    account: str = Query(""),
    search: str = Query(""),
    page: int = Query(1, ge=1),
    per_page: int = Query(100, ge=1, le=1000),
) -> ForensicPage:
    return forensics.list_forensics(
        checked_state(request, account),
        tombstone_only=tombstone_only,
        with_message=with_message,
        with_log=with_log,
        account=account,
        search=search,
        page=page,
        per_page=per_page,
    )
