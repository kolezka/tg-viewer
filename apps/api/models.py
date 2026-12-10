"""Pydantic response models for the webui FastAPI endpoints.

Messages and media-catalog entries are flexible by design — the parser may
emit fields we don't know about. We use `extra='allow'` for those.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict
from tg_core.models import LogEvent as LogEvent
from tg_core.models import MediaItem as MediaItem
from tg_core.models import Message as Message
from tg_core.models import StorageEntry as StorageEntry


class User(BaseModel):
    id: int | str
    name: str
    username: str = ""
    phone: str = ""
    database: str


class UsersPage(BaseModel):
    users: list[User]
    total: int
    page: int
    per_page: int
    total_pages: int


class DatabaseSummary(BaseModel):
    name: str
    decrypted: bool
    message_count: int
    tables: list[str]


class DatabaseDetail(BaseModel):
    model_config = ConfigDict(extra="allow")
    decrypted: bool
    messages: list[dict[str, Any]]
    peers: list[dict[str, Any]]
    conversations: list[dict[str, Any]]
    media_catalog: list[dict[str, Any]]


class Chat(BaseModel):
    id: str
    all_peer_ids: list[str]
    name: str
    username: str = ""
    type: str
    has_fts: bool
    message_count: int
    # The parser may emit ISO-8601 strings (e.g. "2026-04-25T23:24:23+00:00")
    # OR numeric Unix timestamps. Accept both; the frontend normalises in
    # formatTimestamp().
    last_message: int | float | str | None = None
    databases: list[str]


class MessagesPage(BaseModel):
    messages: list[Message]
    total: int
    page: int
    per_page: int
    total_pages: int


class MediaPage(BaseModel):
    media: list[MediaItem]
    total: int
    page: int
    per_page: int
    total_pages: int
    counts: dict[str, int]


class StoragePage(BaseModel):
    items: list[StorageEntry]
    total: int
    page: int
    per_page: int


class GhostEntry(BaseModel):
    """One message that diverged between two parsed_data snapshots."""

    model_config = ConfigDict(extra="allow")
    peer_id: int | None = None
    peer_name: str | None = None
    timestamp: int | None = None
    date: str | None = None
    text: str = ""
    media: list[dict] = []
    outgoing: bool | None = None
    account: str = ""


class GhostPage(BaseModel):
    items: list[GhostEntry]
    total: int
    page: int
    per_page: int
    kind: str
    previous_snapshot: str | None = None


class ForensicLog(BaseModel):
    model_config = ConfigDict(extra="allow")
    dcId: int | None = None
    accessHash: int | None = None
    size: int | None = None
    keyFingerprint: int | None = None
    chatId: int | None = None
    date: int | None = None
    source_file: str = ""
    source_line: int = 0


class ForensicMessage(BaseModel):
    account: str = ""
    peer_id: int | None = None
    peer_name: str | None = None
    timestamp: int | None = None
    date: str | None = None
    outgoing: bool | None = None


class ForensicEntry(BaseModel):
    file_id: int
    filenames: list[str] = []
    size_bytes: int | None = None
    on_disk: bool = False
    tombstone: bool = False
    sources: list[str] = []
    log_event: ForensicLog | None = None
    message: ForensicMessage | None = None
    account: str = ""


class ForensicPage(BaseModel):
    items: list[ForensicEntry]
    total: int
    page: int
    per_page: int
    counts: dict[str, int]


class StatsDb(BaseModel):
    decrypted: bool
    message_count: int
    tables: int


class Stats(BaseModel):
    total_databases: int
    decrypted_databases: int
    total_messages: int
    total_chats: int
    databases: dict[str, StatsDb]


class LogEventPage(BaseModel):
    events: list[LogEvent]
    total: int
    page: int
    per_page: int
    total_pages: int
    counts: dict[str, int]


class ExportData(BaseModel):
    accounts: list[Any] = []
    databases: dict[str, Any] = {}
    media_files: list[Any] = []
    total_media: int = 0
    backup_size: str = ""


class InboxStatus(BaseModel):
    configured: bool
    ok: bool
    error: str | None = None
    accounts: list[str] = []


class InboxConversation(BaseModel):
    account: str
    peer_id: str
    name: str | None
    secret: bool
    last_text: str
    last_ts: int | None
    count: int
    gone_count: int


class InboxRevision(BaseModel):
    text: str
    replaced_at: float


class InboxMedia(BaseModel):
    file_id: str
    sha256: str | None
    name: str | None
    size: int | None
    complete: bool
    kind: str | None
    mime: str | None


class InboxMessage(BaseModel):
    key_hex: str
    ts: int | None
    text: str
    direction: str
    first_seen_at: float
    gone_at: float | None
    revisions: list[InboxRevision]
    media: list[InboxMedia]
