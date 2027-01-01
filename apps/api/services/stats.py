"""Query loaded stats data."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime, timezone
from typing import Any

from api.models import MessageFlow, OnlineStatus, Stats, StatsDb, WeekFlow
from api.online_archive import EMPTY, OnlineSnapshot
from api.services.media import HIDDEN_UNLESS_REQUESTED
from api.services.users import _collect_users as collect_users
from api.state import AppState


def _unix_seconds(row: dict[str, Any]) -> int | None:
    # Same rule as the message feed: only a positive number is a date.
    # bool is an int subclass and must not pass as a timestamp.
    ts = row.get("timestamp")
    if isinstance(ts, bool) or not isinstance(ts, (int, float)) or ts <= 0:
        return None
    return int(ts)


def weekly_flow(messages: Iterable[dict[str, Any]]) -> MessageFlow:
    """Bucket rows by ISO week (UTC) and direction; never guess a missing field."""
    weeks: dict[tuple[int, int], list[int]] = {}  # (iso_year, iso_week) -> [sent, received, unknown]
    undated = [0, 0, 0]
    for row in messages:
        outgoing = row.get("outgoing")
        slot = 0 if outgoing is True else 1 if outgoing is False else 2
        ts = _unix_seconds(row)
        try:
            day = datetime.fromtimestamp(ts, timezone.utc).date() if ts is not None else None
        except (OverflowError, OSError, ValueError):
            day = None
        if day is None:
            undated[slot] += 1
            continue
        iso = day.isocalendar()
        weeks.setdefault((iso[0], iso[1]), [0, 0, 0])[slot] += 1

    return MessageFlow(
        timezone="UTC",
        weeks=[
            WeekFlow(
                week=f"{year}-W{week:02d}",
                start=date.fromisocalendar(year, week, 1).isoformat(),
                sent=counts[0],
                received=counts[1],
                unknown_direction=counts[2],
            )
            for (year, week), counts in sorted(weeks.items())
        ],
        undated_sent=undated[0],
        undated_received=undated[1],
        undated_unknown_direction=undated[2],
        undated_total=sum(undated),
    )


def get_stats(state: AppState, online: OnlineSnapshot = EMPTY) -> Stats:

    total_databases = 0
    decrypted_databases = 0
    total_messages = 0
    total_media = 0
    databases: dict[str, StatsDb] = {}

    for db_name, db_data in state.databases.items():
        total_databases += 1
        if db_data.get("decrypted"):
            decrypted_databases += 1
        msg_count = len(db_data.get("messages", []))
        total_messages += msg_count
        databases[db_name] = StatsDb(
            decrypted=db_data.get("decrypted", False),
            message_count=msg_count,
            tables=len(db_data.get("schema", {}).get("tables", [])),
        )
        # Matches the Media gallery's "all" count.
        total_media += sum(
            1
            for e in db_data.get("media_catalog", [])
            if (e.get("media_type") or "document") not in HIDDEN_UNLESS_REQUESTED
        )

    total_chats = state.chat_count(online)
    local_chats = state.chat_count()
    online_rows = [{"timestamp": m.date, "outgoing": m.outgoing} for m in online.messages]

    return Stats(
        total_databases=total_databases,
        decrypted_databases=decrypted_databases,
        total_messages=total_messages + len(online_rows),
        total_chats=total_chats,
        total_people=len(collect_users(state)),
        total_media=total_media,
        databases=databases,
        weekly_flow=weekly_flow(
            [msg for db_data in state.databases.values() for msg in db_data.get("messages", [])] + online_rows
        ),
        online_messages=len(online_rows),
        # Conversations that exist only online; merged ones are counted once, as local.
        online_chats=total_chats - local_chats,
        online=OnlineStatus(**online.status()),
    )
