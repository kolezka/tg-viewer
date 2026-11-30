"""GET /api/export-data — bulk dump used by the legacy frontend."""

from __future__ import annotations

from fastapi import APIRouter, Request

from api.models import ExportData
from api.services import export_data

from api.account_scope import checked_state

router = APIRouter(prefix="/api", tags=["export"])


@router.get("/export-data", response_model=ExportData)
def get_export_data(request: Request) -> ExportData:
    return export_data.get_export_data(checked_state(request))
