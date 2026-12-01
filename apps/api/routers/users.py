"""GET /api/users — paginated/searchable peers with first_name."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from api.models import User, UsersPage
from api.services import users

from api.account_scope import checked_state

router = APIRouter(prefix="/api", tags=["users"])


@router.get("/users", response_model=UsersPage)
def list_users(
    request: Request,
    search: str = Query(
        "", description="Matches display name, @username, phone or a recorded membership name"
    ),
    conversation: str = Query(
        "",
        pattern=r"^(-?\d+(,-?\d+)*)?$",
        description="Only people recorded in any of these comma-separated conversation ids (from /api/chats)",
    ),
    page: int = Query(1, ge=1),
    per_page: int = Query(100, ge=1, le=1000),
) -> UsersPage:
    return users.list_users(
        checked_state(request),
        search=search,
        page=page,
        per_page=per_page,
        conversation=conversation,
    )


@router.get("/users/{user_id}", response_model=User)
def get_user(request: Request, user_id: str) -> User:
    user = users.get_user(checked_state(request), user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return user
