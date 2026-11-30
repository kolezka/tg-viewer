"""GET /api/databases and GET /api/database/{db_name}."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from api.models import DatabaseDetail, DatabaseSummary
from api.services import databases

from api.account_scope import checked_state

router = APIRouter(prefix="/api", tags=["databases"])


@router.get("/databases", response_model=list[DatabaseSummary])
def list_databases(request: Request) -> list[DatabaseSummary]:
    return databases.list_databases(checked_state(request))


@router.get("/database/{db_name}", response_model=DatabaseDetail)
def get_database(db_name: str, request: Request) -> DatabaseDetail:
    result = databases.get_database(checked_state(request, db_name), db_name=db_name)
    if result is None:
        raise HTTPException(status_code=404, detail="Database not found")
    return result
