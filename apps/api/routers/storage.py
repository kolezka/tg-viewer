"""GET /api/storage — the plaintext-sidecar storage catalog with tombstones."""

from __future__ import annotations

from fastapi import APIRouter, Query, Request

from api.models import StoragePage
from api.services import storage

router = APIRouter(prefix="/api", tags=["storage"])


@router.get("/storage", response_model=StoragePage)
def list_storage(
    request: Request,
    tombstone_only: bool = Query(False),
    source: str = Query(""),
    search: str = Query(""),
    page: int = Query(1, ge=1),
    per_page: int = Query(100, ge=1, le=2000),
) -> StoragePage:
    return storage.list_storage(
        request.app.state.app_state,
        tombstone_only=tombstone_only,
        source=source,
        search=search,
        page=page,
        per_page=per_page,
    )
