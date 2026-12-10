"""FastAPI app factory and lifespan."""
from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from api.loader import load_telegram_data
from api.state import AppState


def create_app(
    data_dir: str | Path | None = None,
    account: str | None = None,
    inbox_dir: str | Path | None = None,
) -> FastAPI:
    """Build the FastAPI app, loading data_dir into app.state at startup.

    `data_dir` may be None for tests that override state directly via
    `app.state.app_state = AppState(...)` after construction.

    `account` (optional) restricts loading to a single `account-{id}` directory,
    and scopes the DM inbox the same way.

    `inbox_dir` (or env `TG_VIEWER_INBOX`) points at a `tool.tg_inbox` archive.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if data_dir is not None:
            app.state.app_state = load_telegram_data(data_dir, account=account)
        else:
            app.state.app_state = getattr(app.state, "app_state", AppState())
        yield

    app = FastAPI(
        title="tg-viewer",
        description="Telegram cache viewer API",
        version="1.0.0",
        lifespan=lifespan,
    )
    inbox = inbox_dir if inbox_dir is not None else os.environ.get("TG_VIEWER_INBOX") or None
    app.state.inbox_dir = Path(inbox).expanduser() if inbox else None
    app.state.inbox_account = account.removeprefix("account-") if account else None

    origins = os.environ.get("TG_VIEWER_CORS_ORIGINS", "").split(",")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[origin.strip() for origin in origins if origin.strip()],
        allow_methods=["GET"],
        allow_headers=["*"],
    )

    # API routers FIRST. The order matters because StaticFiles(html=True) below
    # is a catch-all that swallows any unmatched path.
    from api.routers import databases, users, chats, messages, media, stats, export_data, logs, storage, ghosts, forensics, inbox as inbox_router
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

    web_dist = os.environ.get("TG_VIEWER_WEB_DIST")
    if web_dist:
        app.mount("/", StaticFiles(directory=web_dist, html=True), name="webdist")

    return app
