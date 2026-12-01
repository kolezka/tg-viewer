"""Gate requests on the accounts actually selected by the endpoint."""
from fastapi import HTTPException, Request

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
