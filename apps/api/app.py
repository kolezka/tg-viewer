"""FastAPI app factory and lifespan."""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from api.loader import load_telegram_data
from api.pipeline import PipelineRunner, StageExecutor, SubprocessStageExecutor
from api.capture import CaptureLauncher, CaptureSupervisor, default_vault_dir, launcher_from_env
from api.settings import SettingsError, SettingsStore, default_settings_path
from api.state import AppState


def _has_parsed_data(data_dir: Path) -> bool:
    """True when data_dir holds something the loader recognises."""
    if not data_dir.is_dir():
        return False
    for root in (data_dir, data_dir / "parsed_data"):
        if (root / "summary.json").exists() or any(root.glob("account-*")):
            return True
        if (root / "telegram_export.json").exists() or any(root.glob("*_export.json")):
            return True
    return False


def create_app(
    data_dir: str | Path | None = None,
    account: str | None = None,
    *,
    webui_first: bool = False,
    backup_root: str | Path | None = None,
    stage_executor: StageExecutor | None = None,
    settings_path: str | Path | None = None,
    capture_launcher: CaptureLauncher | None = None,
    restore_capture: bool = False,
) -> FastAPI:
    """Build the FastAPI app, loading data_dir into app.state at startup.

    `data_dir` may be None for tests that override state directly via
    `app.state.app_state = AppState(...)` after construction.

    `account` (optional) restricts loading to a single `account-{id}` directory.

    `webui_first` starts without an archive when data_dir is None, missing or
    empty; data endpoints answer 503 until a pipeline run loads one. Without
    it, startup behaves exactly as before.

    `restore_capture` (the CLI sets it) starts local change capture at boot
    when the persisted `local_change_capture` flag is true. Off by default so
    importing the app, exporting OpenAPI or a test client never starts it.
    """

    def _restore_capture(app: FastAPI) -> None:
        if not restore_capture:
            return
        try:
            enabled = app.state.settings_store.load().local_change_capture
        except SettingsError as exc:
            app.state.capture_supervisor.mark_failed(f"Settings could not be read at startup: {exc}")
            return
        if enabled:
            app.state.capture_supervisor.start()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if webui_first and (data_dir is None or not _has_parsed_data(Path(data_dir))):
            app.state.app_state = AppState(archive_loaded=False)
        elif data_dir is not None:
            app.state.app_state = load_telegram_data(data_dir, account=account)
        else:
            app.state.app_state = getattr(app.state, "app_state", AppState())
        _restore_capture(app)
        try:
            yield
        finally:
            app.state.capture_supervisor.stop()

    app = FastAPI(
        title="tg-viewer",
        description="Telegram cache viewer API",
        version="1.0.0",
        lifespan=lifespan,
    )

    origins = os.environ.get("TG_VIEWER_CORS_ORIGINS", "").split(",")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[origin.strip() for origin in origins if origin.strip()],
        allow_methods=["GET"],
        allow_headers=["*"],
    )

    # API routers FIRST. The order matters because StaticFiles(html=True) below
    # is a catch-all that swallows any unmatched path.
    from api.routers import databases, users, chats, messages, media, stats, export_data, logs, storage, ghosts, forensics, pipeline
    app.include_router(databases.router)
    app.include_router(users.router)
    app.include_router(chats.router)
    app.include_router(messages.router)
    app.include_router(media.router)
    app.include_router(storage.router)
    app.include_router(stats.router)
    app.include_router(export_data.router)
    app.include_router(logs.router)
    app.include_router(ghosts.router)
    app.include_router(forensics.router)
    app.include_router(pipeline.router)

    def _install_archive(state: AppState) -> None:
        # A single attribute swap: requests already holding the old state finish on it.
        app.state.app_state = state

    if backup_root is None:
        backup_root = os.environ.get("TG_VIEWER_BACKUP_ROOT") or Path.cwd() / "tg_pipeline"
    app.state.pipeline_runner = PipelineRunner(
        executor=stage_executor or SubprocessStageExecutor(),
        backup_root=Path(backup_root),
        archive_loader=lambda path, acct: load_telegram_data(path, account=acct),
        on_archive_loaded=_install_archive,
        account=account,
    )
    app.state.settings_store = SettingsStore(Path(settings_path) if settings_path else default_settings_path())
    app.state.capture_supervisor = CaptureSupervisor(capture_launcher or launcher_from_env(default_vault_dir()))

    web_dist = os.environ.get("TG_VIEWER_WEB_DIST")
    if web_dist:
        app.mount("/", StaticFiles(directory=web_dist, html=True), name="webdist")

    return app
