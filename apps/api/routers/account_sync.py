"""Telegram account sync: login steps, logout, sync start and status.

Request bodies carry secrets (api_hash, login code, 2FA password). They are
never echoed: responses are AccountSyncStatus, which has no secret fields, and
validation errors on these paths drop the submitted input (see app.py).
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from api.account_sync import AccountSyncError, AccountSyncManager, AccountSyncStatus
from api.routers.pipeline import _require_json

router = APIRouter(prefix="/api/account-sync", tags=["account-sync"])

_ERRORS = {
    400: {"description": "Invalid input or rejected by Telegram (detail.code, detail.message)"},
    409: {"description": "Wrong login step, a sync is already running, or login needed"},
    415: {"description": "Body must be JSON"},
    503: {"description": "The server is shutting down"},
}


class LoginStart(BaseModel):
    model_config = ConfigDict(extra="forbid")

    api_id: str
    api_hash: str
    phone: str


class LoginCode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str


class LoginPassword(BaseModel):
    model_config = ConfigDict(extra="forbid")

    password: str


def _manager(request: Request) -> AccountSyncManager:
    return request.app.state.account_sync


def _call(fn, *args) -> AccountSyncStatus:
    try:
        return fn(*args)
    except AccountSyncError as exc:
        raise HTTPException(status_code=exc.http_status, detail={"code": exc.code, "message": exc.message}) from None


@router.get("/status", response_model=AccountSyncStatus)
def account_sync_status(request: Request) -> AccountSyncStatus:
    return _manager(request).status()


@router.post("/login", response_model=AccountSyncStatus, responses=_ERRORS, dependencies=[Depends(_require_json)])
def account_sync_login(body: LoginStart, request: Request) -> AccountSyncStatus:
    """Save api_id/api_hash, create a new session and ask Telegram to send a login code."""
    return _call(_manager(request).start_login, body.api_id, body.api_hash, body.phone)


@router.post("/login/code", response_model=AccountSyncStatus, responses=_ERRORS, dependencies=[Depends(_require_json)])
def account_sync_login_code(body: LoginCode, request: Request) -> AccountSyncStatus:
    return _call(_manager(request).submit_code, body.code)


@router.post(
    "/login/password", response_model=AccountSyncStatus, responses=_ERRORS, dependencies=[Depends(_require_json)]
)
def account_sync_login_password(body: LoginPassword, request: Request) -> AccountSyncStatus:
    return _call(_manager(request).submit_password, body.password)


@router.post(
    "/login/cancel", response_model=AccountSyncStatus, responses=_ERRORS, dependencies=[Depends(_require_json)]
)
def account_sync_login_cancel(request: Request) -> AccountSyncStatus:
    return _call(_manager(request).cancel_login)


@router.post("/logout", response_model=AccountSyncStatus, responses=_ERRORS, dependencies=[Depends(_require_json)])
def account_sync_logout(request: Request) -> AccountSyncStatus:
    """Stop sync, revoke the session at Telegram (log_out), delete the session and credentials files."""
    return _call(_manager(request).logout)


@router.post(
    "/runs", response_model=AccountSyncStatus, status_code=202, responses=_ERRORS, dependencies=[Depends(_require_json)]
)
def account_sync_start(request: Request) -> AccountSyncStatus:
    """Start one sync run now. 409 while one is running or before login."""
    return _call(_manager(request).start_sync)
