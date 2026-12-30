"""Pipeline run status/start, capture status and collection settings endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from api.account_scope import local_error, online_snapshot
from api.capture import CaptureStatus, CaptureSupervisor
from api.pipeline import (
    ArchiveInfo,
    PipelineHistory,
    PipelineRun,
    PipelineRunner,
    PipelineStatus,
    RunInProgressError,
    RunnerShutDownError,
)
from api.state import AppState
from api.services.messages import online_status
from api.settings import CollectionSettings, SettingsError, SettingsStore

router = APIRouter(prefix="/api", tags=["pipeline"])


def _runner(request: Request) -> PipelineRunner:
    return request.app.state.pipeline_runner


def _settings(request: Request) -> SettingsStore:
    return request.app.state.settings_store


def _capture(request: Request) -> CaptureSupervisor:
    return request.app.state.capture_supervisor


def _require_json(request: Request) -> None:
    # Keeps state-changing calls out of reach of CORS "simple" cross-site
    # requests: a JSON content type forces a preflight the server does not allow.
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type != "application/json":
        raise HTTPException(status_code=415, detail="Content-Type must be application/json")


def _archive_info(state: AppState) -> ArchiveInfo | None:
    if not state.archive_loaded or state.export_dir is None:
        return None
    folder = state.export_dir.resolve()
    # parsed_data/ sits inside the snapshot folder, which carries the useful name.
    if folder.name == "parsed_data" and folder.parent.name:
        folder = folder.parent
    return ArchiveInfo(name=folder.name, parsed_at=state.parsed_at)


@router.get("/pipeline/status", response_model=PipelineStatus)
def pipeline_status(request: Request) -> PipelineStatus:
    state = request.app.state.app_state
    online = online_snapshot(request)
    return PipelineStatus(
        online=online_status(online) if online.state != "absent" else None,
        online_revision=online.revision if online.state == "ok" else None,
        local_error=local_error(state),
        archive_loaded=state.archive_loaded,
        archive=_archive_info(state),
        run=_runner(request).current(),
        capture=_capture(request).status(),
    )


@router.get("/capture/status", response_model=CaptureStatus)
def capture_status(request: Request) -> CaptureStatus:
    return _capture(request).status()


@router.get("/pipeline/runs", response_model=PipelineHistory)
def pipeline_history(request: Request) -> PipelineHistory:
    return PipelineHistory(runs=_runner(request).history())


@router.post(
    "/pipeline/runs",
    response_model=PipelineRun,
    status_code=202,
    responses={
        409: {"description": "A pipeline run is already in progress"},
        415: {"description": "Body must be JSON"},
        503: {"description": "The server is shutting down"},
    },
)
def start_pipeline_run(request: Request) -> PipelineRun:
    _require_json(request)
    try:
        return _runner(request).start()
    except RunInProgressError:
        raise HTTPException(status_code=409, detail="A pipeline run is already in progress") from None
    except RunnerShutDownError:
        raise HTTPException(status_code=503, detail="The server is shutting down") from None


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
    # A dependency, so the content type is checked before the body is parsed
    # (otherwise a text/plain body fails validation first and answers 422).
    dependencies=[Depends(_require_json)],
)
def put_collection_settings(settings: CollectionSettings, request: Request) -> CollectionSettings:
    # One lock around save and apply: two concurrent PUTs could otherwise save
    # in one order and apply in the other, leaving disk and process disagreeing.
    with request.app.state.settings_apply_lock:
        saved = _settings(request).save(settings)
        _capture(request).apply(saved.local_change_capture)
        # On: start a sync when logged in. Off: cancel a running sync.
        request.app.state.account_sync.apply(saved.telegram_account_sync)
    return saved
