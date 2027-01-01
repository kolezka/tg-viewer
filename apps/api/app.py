"""FastAPI app factory and lifespan."""
from __future__ import annotations

import ipaddress
import os
import threading
from collections.abc import Iterable
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers
from starlette.middleware.trustedhost import TrustedHostMiddleware, parse_host_header
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from api.account_sync import ACCOUNT_DIR_NAME, AccountSyncManager, ClientFactory, client_factory_from_env
from api.loader import load_telegram_data
from api.online_archive import OnlineSource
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


ALLOWED_HOSTS_ENV = "TG_VIEWER_ALLOWED_HOSTS"
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "[::1]")
_WILDCARD_BINDS = {"", "0.0.0.0", "::", "[::]"}
_DEFAULT_PORTS = {"http": 80, "https": 443}
_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _normalize_host(name: str) -> str:
    """Lowercase, no port; IPv6 literals bracketed the way the Host header carries them."""
    name = name.strip().lower()
    bare = name[1:-1] if name.startswith("[") and name.endswith("]") else name
    try:
        if ipaddress.ip_address(bare).version == 6:
            return f"[{bare}]"
    except ValueError:
        pass
    return bare


def resolve_allowed_hosts(bind_host: str | None, env_value: str | None = None, extra: Iterable[str] = ()) -> list[str]:
    """Host header names the server answers to.

    Always the loopback names. A specific non-loopback --host adds itself; a
    wildcard bind (0.0.0.0, ::) adds nothing because it does not say which
    name clients use. TG_VIEWER_ALLOWED_HOSTS (comma-separated names, no
    ports) and `extra` add more. "*" is refused: it would switch the check off.
    """
    if env_value is None:
        env_value = os.environ.get(ALLOWED_HOSTS_ENV, "")
    hosts = list(LOOPBACK_HOSTS)
    for raw in [bind_host or "", *env_value.split(","), *extra]:
        if raw.strip() in _WILDCARD_BINDS:
            continue
        if "*" in raw:
            raise ValueError(f"Allowed hosts must be exact names; {raw.strip()!r} would weaken the Host check")
        name = _normalize_host(raw)
        if name not in hosts:
            hosts.append(name)
    return hosts


def _origin_key(scheme: str, host: str, port: int | None) -> tuple[str, str, int | None]:
    host = host.lower().strip("[]")
    return scheme, host, port if port is not None else _DEFAULT_PORTS.get(scheme)


class SameOriginWriteMiddleware:
    """Rejects POST/PUT/PATCH/DELETE whose Origin header is present and not this server.

    A browser always sends Origin on cross-site writes; curl and the test
    client send none and stay allowed (the Host check still applies).
    """

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] in _UNSAFE_METHODS:
            headers = Headers(scope=scope)
            origin = headers.get("origin")
            if origin is not None and not self._same_origin(origin, scope, headers):
                response = JSONResponse({"detail": "Cross-origin request rejected"}, status_code=403)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)

    @staticmethod
    def _same_origin(origin: str, scope: Scope, headers: Headers) -> bool:
        parsed_host = parse_host_header(headers.get("host"))
        if parsed_host is None:
            return False
        try:
            parts = urlsplit(origin)
            origin_port = parts.port
            server_port = int(parsed_host.port) if parsed_host.port else None
        except ValueError:
            return False
        if parts.scheme not in _DEFAULT_PORTS or not parts.hostname or parts.path or parts.query:
            return False
        server = _origin_key(scope.get("scheme", "http"), parsed_host.host, server_port)
        return _origin_key(parts.scheme, parts.hostname, origin_port) == server


def create_app(
    data_dir: str | Path | None = None,
    account: str | None = None,
    inbox_dir: str | Path | None = None,
    *,
    webui_first: bool = False,
    background_load: bool = False,
    run_pipeline: bool = False,
    backup_root: str | Path | None = None,
    stage_executor: StageExecutor | None = None,
    settings_path: str | Path | None = None,
    capture_launcher: CaptureLauncher | None = None,
    restore_capture: bool = False,
    telegram_client_factory: ClientFactory | None = None,
    restore_account_sync: bool = False,
    allowed_hosts: Iterable[str] = (),
) -> FastAPI:
    """Build the FastAPI app, loading data_dir into app.state at startup.

    `data_dir` may be None for tests that override state directly via
    `app.state.app_state = AppState(...)` after construction.

    `account` (optional) restricts loading to a single `account-{id}` directory,
    and scopes the DM inbox the same way.

    `inbox_dir` (or env `TG_VIEWER_INBOX`) points at a `tool.tg_inbox` archive.

    `webui_first` starts without an archive when data_dir is None, missing or
    empty; local-only endpoints answer 503 until a pipeline run loads one.
    An existing sync archive and the separately configured Inbox remain readable.

    `background_load` opens the supplied data through the same single-flight
    worker as a UI run, without blocking HTTP startup. `run_pipeline` explicitly
    requests a fresh backup instead. Neither is implicit for embedded callers.

    `restore_capture` (the CLI sets it) starts local change capture at boot
    when the persisted `local_change_capture` flag is true. Off by default so
    importing the app, exporting OpenAPI or a test client never starts it.

    `telegram_client_factory` builds the MTProto client for Telegram account
    sync (Telethon by default; tests pass fakes). `restore_account_sync` (the
    CLI sets it) starts a sync at boot when `telegram_account_sync` is on and a
    session exists. Off by default for the same reason as restore_capture.

    `allowed_hosts` adds Host header names (the CLI passes its --host) to the
    loopback names and $TG_VIEWER_ALLOWED_HOSTS; see resolve_allowed_hosts.
    Every other Host gets 400, which blocks DNS rebinding.
    """

    if run_pipeline and data_dir is not None:
        raise ValueError("Pass an existing archive or start a pipeline, not both")
    if account is not None and not account.removeprefix("account-"):
        raise ValueError("An account scope cannot be empty")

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

    def _restore_account_sync(app: FastAPI) -> None:
        if not restore_account_sync:
            return
        try:
            enabled = app.state.settings_store.load().telegram_account_sync
        except SettingsError:
            return  # already reported through capture status
        app.state.account_sync.apply(enabled)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            if run_pipeline:
                app.state.app_state = AppState(archive_loaded=False)
                app.state.pipeline_runner.start()
            elif webui_first and (data_dir is None or not _has_parsed_data(Path(data_dir))):
                app.state.app_state = AppState(archive_loaded=False)
            elif background_load and data_dir is not None:
                app.state.app_state = AppState(archive_loaded=False)
                app.state.pipeline_runner.start(archive=Path(data_dir))
            elif data_dir is not None:
                app.state.app_state = load_telegram_data(data_dir, account=account)
            else:
                app.state.app_state = getattr(app.state, "app_state", AppState())
            _restore_capture(app)
            _restore_account_sync(app)
            yield
        finally:
            # Stop children before the process exits so none is orphaned.
            app.state.pipeline_runner.shutdown()
            app.state.capture_supervisor.stop()
            app.state.account_sync.shutdown()

    app = FastAPI(
        title="tg-viewer",
        description="Telegram cache viewer API",
        version="1.0.0",
        lifespan=lifespan,
    )
    inbox = inbox_dir if inbox_dir is not None else os.environ.get("TG_VIEWER_INBOX") or None
    app.state.inbox_dir = Path(inbox).expanduser() if inbox else None
    app.state.online_only = AppState(archive_loaded=False)
    app.state.local_account = account.removeprefix("account-") if account else None

    origins = os.environ.get("TG_VIEWER_CORS_ORIGINS", "").split(",")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[origin.strip() for origin in origins if origin.strip()],
        allow_methods=["GET"],
        allow_headers=["*"],
    )
    # Added last so they run first: Host check, then Origin check, then CORS.
    app.add_middleware(SameOriginWriteMiddleware)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=resolve_allowed_hosts(None, extra=allowed_hosts))

    # API routers FIRST. The order matters because StaticFiles(html=True) below
    # is a catch-all that swallows any unmatched path.
    from api.routers import (
        account_sync, databases, users, chats, messages, media, stats, export_data, logs, storage, ghosts, forensics,
        inbox as inbox_router, pipeline,
    )
    app.include_router(inbox_router.router)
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
    app.include_router(account_sync.router)

    @app.exception_handler(RequestValidationError)
    async def _validation_errors(request: Request, exc: RequestValidationError):
        if request.url.path == "/api/pipeline/runs":
            return JSONResponse({"detail": "Invalid pipeline request or account selection"}, status_code=422)
        # Login bodies carry api_hash, codes and passwords: never echo submitted input.
        if request.url.path.startswith("/api/account-sync/"):
            errors = [{k: v for k, v in e.items() if k not in ("input", "ctx")} for e in exc.errors()]
            return JSONResponse({"detail": jsonable_encoder(errors)}, status_code=422)
        return await request_validation_exception_handler(request, exc)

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
    if telegram_client_factory is not None:
        factory, fake_client = telegram_client_factory, False
    else:
        factory, fake_client = client_factory_from_env()
    # Secrets live next to the settings file, never in the repo or the backup data.
    app.state.account_sync = AccountSyncManager(
        app.state.settings_store.path.parent / ACCOUNT_DIR_NAME, factory, fake_client=fake_client
    )
    # Read side of the synced archive. The manager calls the hook when the
    # archive changes; the source also notices file changes on its own.
    app.state.online_source = OnlineSource(app.state.account_sync.archive_path)
    app.state.account_sync.on_archive_changed = app.state.online_source.invalidate
    app.state.capture_supervisor = CaptureSupervisor(capture_launcher or launcher_from_env(default_vault_dir()))
    # Serializes settings PUTs so the persisted value and the applied capture state agree.
    app.state.settings_apply_lock = threading.Lock()

    web_dist = os.environ.get("TG_VIEWER_WEB_DIST")
    if web_dist:
        app.mount("/", StaticFiles(directory=web_dist, html=True), name="webdist")

    return app
