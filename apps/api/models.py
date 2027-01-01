"""Pydantic response models for the webui FastAPI endpoints.

Messages and media-catalog entries are flexible by design — the parser may
emit fields we don't know about. We use `extra='allow'` for those.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict
from tg_core.models import LogEvent as LogEvent
from tg_core.models import MediaItem as MediaItem
from tg_core.models import Message as Message
from tg_core.models import StorageEntry as StorageEntry


class Membership(BaseModel):
    """A conversation this archive records the person in.

    `source` names the evidence. Only "direct_chat" (a private or secret
    conversation whose peer is the person) exists today; group membership
    needs sender data the parser does not emit yet.
    """

    chat_id: str
    name: str
    type: str
    message_count: int = 0
    source: str = "direct_chat"


class User(BaseModel):
    id: int | str
    name: str
    username: str = ""
    phone: str = ""
    database: str
    is_bot: bool = False
    memberships: list[Membership] = []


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
    # "local" (Postbox export), "online" (account sync archive) or "both" when
    # the online dialog id maps to the same Postbox peer id.
    origin: Literal["local", "online", "both"] = "local"
    online_count: int = 0
    # Stable aliases for links created before the first local load.
    online_ids: list[str] = []


class PriorVersion(BaseModel):
    text: str
    observed_at: int


class MessageRow(Message):
    # Archive-local lookup handle derived from row content (t7 and FTS), or
    # `online:<account>:<dialog>:<message id>` for synced rows.
    # Valid for anchoring within a loaded snapshot; not a Telegram message id.
    key: str = ""
    # Which source the row comes from. Not `source`: that already marks FTS rows.
    origin: Literal["local", "online"] = "local"
    # Online rows only: a recorded deletion (the text is kept) and earlier texts.
    deleted: bool = False
    deleted_at: int | None = None
    edited: bool = False
    prior_versions: list[PriorVersion] = []


class OnlineStatus(BaseModel):
    """State of the account sync archive as last read."""

    # absent: no archive file (empty source). error: unreadable or unsupported.
    state: Literal["absent", "ok", "error"]
    error: str = ""
    messages: int = 0
    conversations: int = 0
    deleted: int = 0
    edited: int = 0
    accounts: list[str] = []


class MessagesPage(BaseModel):
    messages: list[MessageRow]
    total: int
    page: int
    per_page: int
    total_pages: int
    # Index of messages[0] in the full filtered, ordered list.
    offset: int = 0
    # Index of the `anchor` message in that list, when one was requested.
    anchor_offset: int | None = None
    # Newest t7 timestamp in the selected accounts, regardless of filters.
    # Relative date presets in the UI count back from this, not the wall clock.
    latest_timestamp: int | None = None
    # Filtered match count per peer_id (FTS rows use the bare peer id).
    peer_totals: dict[str, int] = {}
    online_status: OnlineStatus | None = None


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


class WeekFlow(BaseModel):
    """Message counts for one ISO 8601 week (Monday to Sunday, UTC)."""

    week: str  # ISO week label, e.g. "2026-W01"
    start: str  # Monday of that week, YYYY-MM-DD
    sent: int
    received: int
    # Dated rows whose outgoing flag is missing or not a boolean.
    unknown_direction: int


class MessageFlow(BaseModel):
    """Weekly sent/received counts over the parsed message rows.

    Covers the same rows as `Stats.total_messages` (recovered FTS text is not
    included). Only weeks holding at least one row are listed, oldest first, so
    one stray timestamp cannot expand the series into thousands of empty weeks.
    Rows without a positive numeric `timestamp` are not placed in any week;
    they are counted in `undated_*` instead, so
    sum(week counts) + undated_total == total_messages.
    """

    timezone: str
    weeks: list[WeekFlow]
    undated_sent: int
    undated_received: int
    undated_unknown_direction: int
    undated_total: int


class Stats(BaseModel):
    total_databases: int
    decrypted_databases: int
    total_messages: int
    total_chats: int
    # Same counts the People and Media pages show (gallery total excludes avatars and tombstones).
    total_people: int
    total_media: int
    databases: dict[str, StatsDb]
    weekly_flow: MessageFlow
    # Included in total_messages / total_chats / weekly_flow above.
    online_messages: int = 0
    online_chats: int = 0
    online: OnlineStatus | None = None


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
