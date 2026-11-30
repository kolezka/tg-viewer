"""Query loaded export data data."""

from __future__ import annotations

from api.models import ExportData
from api.state import AppState


def get_export_data(state: AppState) -> ExportData:
    td = state.telegram_data

    total_media = 0
    for media in td.get("media_files", []):
        total_media += media.get("count", 0)

    return ExportData(
        accounts=td.get("accounts", []),
        databases=td.get("databases", {}),
        media_files=td.get("media_files", []),
        total_media=total_media,
        backup_size="15 GB",
    )
