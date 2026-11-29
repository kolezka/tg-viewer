"""Query loaded databases data."""

from __future__ import annotations

from api.models import DatabaseDetail, DatabaseSummary
from api.state import AppState

# Collections too large to safely dump in a single unpaginated /api/database
# response. They have dedicated paginated routes (/api/messages, /api/logs,
# /api/storage, /api/forensics, /api/ghosts) so we strip them here rather than
# returning every row at once. `messages`/`peers`/`conversations`/`media_catalog`
# stay because they are declared DatabaseDetail fields the frontend type and
# tests rely on.
_HEAVY_KEYS = (
    "messages_fts",
    "storage_catalog",
    "log_events",
    "ghosts_history",
    "forensic_index",
)


def list_databases(state: AppState) -> list[DatabaseSummary]:
    out: list[DatabaseSummary] = []
    for db_name, db_data in state.databases.items():
        out.append(
            DatabaseSummary(
                name=db_name,
                decrypted=db_data.get("decrypted", False),
                message_count=len(db_data.get("messages", [])),
                tables=list(db_data.get("schema", {}).get("tables", [])),
            )
        )
    return out


def get_database(state: AppState, *, db_name: str) -> DatabaseDetail | None:
    db_data = state.databases.get(db_name)
    if db_data is None:
        return None
    trimmed = {k: v for k, v in db_data.items() if k not in _HEAVY_KEYS}
    return DatabaseDetail(**trimmed)
