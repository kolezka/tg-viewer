"""Gate requests on the accounts actually selected by the endpoint."""
from fastapi import HTTPException, Request

from api.state import AppState


def checked_state(request: Request, account: str = '') -> AppState:
    state = request.app.state.app_state
    invalid = account in state.invalid_accounts if account else bool(state.invalid_accounts)
    if invalid:
        raise HTTPException(status_code=422, detail='Invalid or unreadable account export')
    return state
