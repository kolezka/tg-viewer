"""Query loaded logs data."""

from __future__ import annotations

from typing import Any

from api.models import LogEvent, LogEventPage
from api.state import AppState


def list_log_events(
    state: AppState,
    *,
    event_type: str,
    ghost_only: bool,
    peer_id: str,
    account: str,
    search: str,
    page: int,
    per_page: int,
) -> LogEventPage:
    needle = search.lower()

    peer_id_set: set[str] = set(peer_id.split(",")) if peer_id else set()

    items: list[dict[str, Any]] = []

    for db_name, db_data in state.databases.items():
        if account and db_name != account:
            continue
        for ev in db_data.get("log_events", []):
            if event_type and ev.get("event") != event_type:
                continue
            if ghost_only:
                # Ghost = encrypted_message that doesn't pair with t7.
                if ev.get("event") != "encrypted_message":
                    continue
                if ev.get("in_db") is not False:
                    continue
            if peer_id_set:
                pid = ev.get("data", {}).get("peer_id")
                if pid is None or str(pid) not in peer_id_set:
                    continue
            if needle:
                hay = (
                    ev.get("source_file", "") + " " + str(ev.get("data", {}))
                ).lower()
                if needle not in hay:
                    continue
            items.append({**ev, "account": db_name})

    # Newest event first when log_timestamp comparable; fall back to insertion.
    items.sort(key=lambda e: e.get("log_timestamp", ""), reverse=True)

    counts: dict[str, int] = {"all": 0, "ghost": 0}
    for db_name, db_data in state.databases.items():
        if account and db_name != account:
            continue
        for ev in db_data.get("log_events", []):
            counts["all"] += 1
            t = ev.get("event", "other")
            counts[t] = counts.get(t, 0) + 1
            if ev.get("event") == "encrypted_message" and ev.get("in_db") is False:
                counts["ghost"] += 1

    total = len(items)
    start = (page - 1) * per_page
    end = start + per_page

    return LogEventPage(
        events=[LogEvent(**i) for i in items[start:end]],
        total=total,
        page=page,
        per_page=per_page,
        total_pages=(total + per_page - 1) // per_page if per_page else 1,
        counts=counts,
    )
