"""Gate requests on the accounts actually selected by the endpoint."""
from fastapi import HTTPException, Request

from api.online_archive import EMPTY, OnlineSnapshot
from api.state import AppState

ARCHIVE_NOT_LOADED = {
    'code': 'archive_not_loaded',
    'message': 'Archive not loaded yet. Start a pipeline run or wait for the current run to finish.',
}


def local_error(state: AppState, account: str = '') -> str | None:
    if state.invalid_legacy_master or (
        account in state.invalid_legacy_databases if account else bool(state.invalid_legacy_databases)
    ):
        return 'Invalid or unreadable legacy export'
    invalid = account in state.invalid_accounts if account else bool(state.invalid_accounts)
    return 'Invalid or unreadable account export' if invalid else None


def checked_state(request: Request, account: str = '') -> AppState:
    state = request.app.state.app_state
    if not state.archive_loaded:
        raise HTTPException(status_code=503, detail=ARCHIVE_NOT_LOADED)
    if error := local_error(state, account):
        raise HTTPException(status_code=422, detail=error)
    return state


def online_snapshot(request: Request, source: str = '') -> OnlineSnapshot:
    """Current read of the account sync archive; EMPTY when no source is wired.

    An unreadable archive is an error only when the request asks for the online
    source alone; mixed requests still answer with local rows and report the
    error in their `online_status` / `online` field.
    """
    # A local account directory id is not a Telegram API user id. There is
    # no proven mapping, so never add unrelated sync data to a scoped view.
    if request.app.state.local_account is not None:
        return EMPTY
    holder = getattr(request.app.state, 'online_source', None)
    online = holder.snapshot() if holder is not None else EMPTY
    if source == 'online' and online.state == 'error':
        raise HTTPException(status_code=503, detail={'code': 'online_archive_error', 'message': online.error})
    return online


def message_sources(request: Request, source: str = '', database: str = '') -> tuple[AppState, OnlineSnapshot]:
    """Only the message views can operate without a parsed local snapshot."""
    online = online_snapshot(request, source)
    state = request.app.state.app_state
    if source == 'online' and online.state == 'ok' and local_error(state):
        # Don't join partial local data or turn mixed requests into silent successes.
        return request.app.state.online_only, online
    if not state.archive_loaded and source != 'local':
        if online.state == 'ok':
            return state, online
        if online.state == 'error':
            raise HTTPException(status_code=503, detail={'code': 'online_archive_error', 'message': online.error})
    return checked_state(request, database), online
