"""GET /api/users — paginated/searchable peers with first_name."""

from __future__ import annotations

from fastapi import APIRouter, Query, Request

from api.models import UsersPage
from api.services import users

from api.account_scope import checked_state

router = APIRouter(prefix="/api", tags=["users"])


@router.get("/users", response_model=UsersPage)
def list_users(
    request: Request,
    search: str = Query(""),
    page: int = Query(1, ge=1),
    per_page: int = Query(100, ge=1, le=1000),
) -> UsersPage:
    return users.list_users(
        checked_state(request), search=search, page=page, per_page=per_page
    )
