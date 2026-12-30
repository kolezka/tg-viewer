"""Gate requests on the accounts actually selected by the endpoint."""
from fastapi import HTTPException, Request

from api.online_archive import EMPTY, OnlineSnapshot
from api.state import AppState

ARCHIVE_NOT_LOADED = {
    'code': 'archive_not_loaded',
    'message': 'Archive not loaded yet. Start a pipeline run or wait for the current run to finish.',
}


def checked_state(request: Request, account: str = '') -> AppState:
    state = request.app.state.app_state
    if not state.archive_loaded:
        raise HTTPException(status_code=503, detail=ARCHIVE_NOT_LOADED)
    if state.invalid_legacy_master or (
        account in state.invalid_legacy_databases if account else bool(state.invalid_legacy_databases)
    ):
        raise HTTPException(status_code=422, detail='Invalid or unreadable legacy export')
    invalid = account in state.invalid_accounts if account else bool(state.invalid_accounts)
    if invalid:
        raise HTTPException(status_code=422, detail='Invalid or unreadable account export')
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
    if not state.archive_loaded and source != 'local':
        if online.state == 'ok':
            return state, online
        if online.state == 'error':
            raise HTTPException(status_code=503, detail={'code': 'online_archive_error', 'message': online.error})
    return checked_state(request, database), online
