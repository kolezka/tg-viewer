"""Pipeline run status/start and collection settings endpoints."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from api.pipeline import PipelineHistory, PipelineRun, PipelineRunner, PipelineStatus, RunInProgressError
from api.settings import CollectionSettings, SettingsError, SettingsStore

router = APIRouter(prefix="/api", tags=["pipeline"])


def _runner(request: Request) -> PipelineRunner:
    return request.app.state.pipeline_runner


def _settings(request: Request) -> SettingsStore:
    return request.app.state.settings_store


def _require_json(request: Request) -> None:
    # Keeps state-changing calls out of reach of CORS "simple" cross-site
    # requests: a JSON content type forces a preflight the server does not allow.
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "application/json":
        raise HTTPException(status_code=415, detail="Content-Type must be application/json")


@router.get("/pipeline/status", response_model=PipelineStatus)
def pipeline_status(request: Request) -> PipelineStatus:
    return PipelineStatus(
        archive_loaded=request.app.state.app_state.archive_loaded,
        run=_runner(request).current(),
    )


@router.get("/pipeline/runs", response_model=PipelineHistory)
def pipeline_history(request: Request) -> PipelineHistory:
    return PipelineHistory(runs=_runner(request).history())


@router.post(
    "/pipeline/runs",
    response_model=PipelineRun,
    status_code=202,
    responses={409: {"description": "A pipeline run is already in progress"}, 415: {"description": "Body must be JSON"}},
)
def start_pipeline_run(request: Request) -> PipelineRun:
    _require_json(request)
    try:
        return _runner(request).start()
    except RunInProgressError:
        raise HTTPException(status_code=409, detail="A pipeline run is already in progress") from None


@router.get(
    "/settings/collection",
    response_model=CollectionSettings,
    responses={500: {"description": "Settings file is malformed or unreadable"}},
)
def get_collection_settings(request: Request) -> CollectionSettings:
    try:
        return _settings(request).load()
    except SettingsError as exc:
        raise HTTPException(status_code=500, detail={"code": "settings_invalid", "message": str(exc)}) from None


@router.put(
    "/settings/collection",
    response_model=CollectionSettings,
    responses={415: {"description": "Body must be JSON"}},
)
def put_collection_settings(settings: CollectionSettings, request: Request) -> CollectionSettings:
    _require_json(request)
    # Persist only: nothing here starts the daemon, watcher or Telegram sync.
    return _settings(request).save(settings)
