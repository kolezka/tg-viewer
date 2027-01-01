"""GET /api/stats — overview counts."""

from __future__ import annotations

from fastapi import APIRouter, Request

from api.models import Stats
from api.services import stats

from api.account_scope import message_sources

router = APIRouter(prefix="/api", tags=["stats"])


@router.get("/stats", response_model=Stats)
def get_stats(request: Request) -> Stats:
    state, online = message_sources(request)
    return stats.get_stats(state, online)
