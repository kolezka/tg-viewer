"""GET /api/stats — overview counts."""

from __future__ import annotations

from fastapi import APIRouter, Request

from api.models import Stats
from api.services import stats

from api.account_scope import checked_state, online_snapshot

router = APIRouter(prefix="/api", tags=["stats"])


@router.get("/stats", response_model=Stats)
def get_stats(request: Request) -> Stats:
    return stats.get_stats(checked_state(request), online_snapshot(request))
