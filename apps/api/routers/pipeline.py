"""Pipeline run status/start, capture status and collection settings endpoints."""

from __future__ import annotations

from ipaddress import ip_address

from fastapi import APIRouter, Body, Depends, HTTPException, Request, Response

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
from api.pipeline_accounts import PipelineAccount, PipelineStart, local_accounts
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
    online = online_snapshot(request)
    run = _runner(request).current()
    state = request.app.state.app_state
    return PipelineStatus(
        online=online_status(online) if online.state != "absent" else None,
        online_revision=online.revision if online.state == "ok" else None,
        local_error=local_error(state),
        archive_loaded=state.archive_loaded,
        archive=_archive_info(state),
        run=run,
        capture=_capture(request).status(),
    )


@router.get("/capture/status", response_model=CaptureStatus)
def capture_status(request: Request) -> CaptureStatus:
    return _capture(request).status()


def _local_controls(request: Request) -> None:
    # A specific --host bind also accepts this machine on its own address.
    # Compare socket endpoints, never the caller-supplied Host header.
    peer = request.client.host if request.client else ""
    server = request.scope.get("server")
    if peer == "localhost":
        return
    try:
        address = ip_address(peer)
    except ValueError:
        address = None
    if address and (address.is_loopback or (server and server[0] == peer and not address.is_unspecified)):
        return
    raise HTTPException(status_code=403, detail="Use the viewer on this computer to manage local accounts")


def _choices(request: Request) -> list[PipelineAccount]:
    try:
        return local_accounts(request.app.state.local_account)
    except OSError:
        raise HTTPException(status_code=503, detail="Cannot read local account folders") from None


@router.get("/pipeline/accounts", response_model=list[PipelineAccount])
def pipeline_accounts(request: Request, response: Response) -> list[PipelineAccount]:
    _local_controls(request)
    response.headers["Cache-Control"] = "no-store"
    return _choices(request)


@router.get("/pipeline/runs", response_model=PipelineHistory)
def pipeline_history(request: Request) -> PipelineHistory:
    return PipelineHistory(runs=_runner(request).history())


async def _start_input(request: Request, selection: PipelineStart = Body(default=None)) -> PipelineStart:
    # The original operation took no body. A JSON null, unlike no bytes,
    # is an explicit invalid selection and must not start an all-account run.
    if selection is None:
        if await request.body():
            raise HTTPException(status_code=422, detail="Invalid pipeline request")
        return PipelineStart()
    return selection


@router.post(
    "/pipeline/runs",
    response_model=PipelineRun,
    dependencies=[Depends(_require_json)],
    status_code=202,
    responses={
        409: {"description": "A pipeline run is already in progress"},
        415: {"description": "Body must be JSON"},
        503: {"description": "The server is shutting down"},
    },
)
def start_pipeline_run(request: Request, selection: PipelineStart = Depends(_start_input)) -> PipelineRun:
    _local_controls(request)
    accounts = tuple(selection.accounts)
    if accounts:
        available = {choice.id for choice in _choices(request)}
        if len(set(accounts)) != len(accounts) or not available.issuperset(accounts):
            raise HTTPException(status_code=422, detail="Invalid or unavailable account selection")
    try:
        return _runner(request).start(accounts)
    except RunInProgressError:
        raise HTTPException(status_code=409, detail="A pipeline run is already in progress") from None
    except RunnerShutDownError:
        raise HTTPException(status_code=503, detail="The server is shutting down") from None


@router.post("/pipeline/runs/{run_id}/cancel", response_model=PipelineRun, status_code=202)
def cancel_pipeline_run(request: Request, run_id: str) -> PipelineRun:
    _require_json(request)
    _local_controls(request)
    run = _runner(request).cancel(run_id)
    if run is None:
        raise HTTPException(status_code=409, detail="That run is no longer active")
    return run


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
