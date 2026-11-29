"""GET /api/stats — overview counts."""

from __future__ import annotations

from fastapi import APIRouter, Request

from api.models import Stats
from api.services import stats

router = APIRouter(prefix="/api", tags=["stats"])


@router.get("/stats", response_model=Stats)
def get_stats(request: Request) -> Stats:
    return stats.get_stats(request.app.state.app_state)
