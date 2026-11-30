"""Query loaded stats data."""

from __future__ import annotations

from api.models import Stats, StatsDb
from api.state import AppState


def get_stats(state: AppState) -> Stats:

    total_databases = 0
    decrypted_databases = 0
    total_messages = 0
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

    total_chats = state.chat_count()

    return Stats(
        total_databases=total_databases,
        decrypted_databases=decrypted_databases,
        total_messages=total_messages,
        total_chats=total_chats,
        databases=databases,
    )
