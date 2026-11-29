"""GET /api/export-data — bulk dump used by the legacy frontend."""

from __future__ import annotations

from fastapi import APIRouter, Request

from api.models import ExportData
from api.services import export_data

router = APIRouter(prefix="/api", tags=["export"])


@router.get("/export-data", response_model=ExportData)
def get_export_data(request: Request) -> ExportData:
    return export_data.get_export_data(request.app.state.app_state)
