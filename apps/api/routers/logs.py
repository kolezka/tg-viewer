"""GET /api/logs — paginated/filterable forensic events from Telegram MTProto logs.

These records come from `tool.log_parser`'s scan of `<backup>/logs/log-*.txt`.
Each row is metadata only — the bytes payload was already truncated on disk
(see `log_parser.py` docstring) so the value here is in seeing what envelope
reached the client even when the underlying message has since been deleted
from t7.
"""

from __future__ import annotations

from fastapi import APIRouter, Query, Request

from api.models import LogEventPage
from api.services import logs

from api.account_scope import checked_state

router = APIRouter(prefix="/api", tags=["logs"])


@router.get("/logs", response_model=LogEventPage)
def list_log_events(
    request: Request,
    event_type: str = Query(
        "", description="Filter to one event type (e.g. encrypted_message)"
    ),
    ghost_only: bool = Query(
        False, description="Only encrypted_message events with no matching t7 row"
    ),
    peer_id: str = Query(
        "",
        description="Filter encrypted_message / pending_removed by peer_id (comma-separated)",
    ),
    account: str = Query("", description="Restrict to one account-{id}"),
    search: str = Query(
        "", description="Substring match against the event's source_file + data dict"
    ),
    page: int = Query(1, ge=1),
    per_page: int = Query(100, ge=1, le=1000),
) -> LogEventPage:
    return logs.list_log_events(
        checked_state(request, account),
        event_type=event_type,
        ghost_only=ghost_only,
        peer_id=peer_id,
        account=account,
        search=search,
        page=page,
        per_page=per_page,
    )
