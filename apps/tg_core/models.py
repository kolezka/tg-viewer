"""Record contracts shared by parsed exports and the viewer API."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict


class Message(BaseModel):
    model_config = ConfigDict(extra="allow")
    text: str = ""
    peer_id: int | str | None = None
    # Same heterogeneity as Chat.last_message — parser may emit a string or number.
    timestamp: int | float | str | None = None
    outgoing: bool | None = None


class MediaItem(BaseModel):
    filename: str = ""
    mime_type: str = ""
    media_type: str = ""
    account: str = ""
    linked_message: dict[str, Any] | None = None
    thumbnail: str | None = None
    size: int | None = None
    width: int | None = None
    height: int | None = None
    duration: float | None = None
    # Set only on `media_type == "deleted"`: the cache filename this dangling
    # symlink pointed at before Telegram purged the bytes.
    deleted_target: str | None = None


class StorageEntry(BaseModel):
    filename: str
    size_bytes: int = 0
    source: str = ""
    on_disk: bool = True
    absolute_path: str | None = None
    account: str = ""


class LogEvent(BaseModel):
    """One forensic event extracted from a Telegram macOS debug log.

    Shape mirrors `tool.log_parser`'s record format. `data` is event-specific
    so we leave it flexible. `in_db` + `db_match` are populated only for
    `encrypted_message` events; `account` is added at API serialization time.
    """

    model_config = ConfigDict(extra="allow")
    event: str
    source_file: str = ""
    source_line: int = 0
    log_timestamp: str = ""
    data: dict[str, Any] = {}
    in_db: bool | None = None
    db_match: dict[str, Any] | None = None
    account: str = ""
