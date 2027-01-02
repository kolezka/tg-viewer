"""Telegram account sync: the owner's own account over MTProto into the archive store.

The app creates its own client session through a login in Settings (api_id and
api_hash from my.telegram.org, phone, login code, optional 2FA password). It
never reads or reuses another session (Telegram Desktop tdata, the App Store
container, or any *.session file it did not create). Everything secret lives in
one 0700 directory next to the settings file:

    <settings dir>/telegram-account/credentials.json   api_id, api_hash (0600)
    <settings dir>/telegram-account/account.session    Telethon session (0600)
    <settings dir>/telegram-account/archive.sqlite3    tg_core.archive_store v3 (0600)

The client goes through an injectable factory (Telethon in production, fakes in
tests and in browser checks). Telethon is asyncio-based, so every client call
runs on one private event loop thread; the sync itself runs on a worker thread
that drives tg_core.archive_sync.sync_history per dialog. Secrets never reach a
log, a status field or an error reason: failures are mapped to fixed messages
by exception type, then scrubbed and redacted.

Live updates. While the switch is on, the run does not end after the backfill:
it keeps the client connected and listens for new, edited and deleted
messages. Event handlers only queue the event (they run on the loop thread);
the worker thread owns the archive connection and writes them in order.
Edits keep earlier text through the store's prior_observations trigger;
deletions are marked, never removed. Whatever the client cannot prove it saw
(time offline between runs, a reconnect, a dropped connection, a full queue)
is recorded in observation_gaps, and new messages missed in that window are
re-fetched by message id (catch-up) before later live events are applied.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import os
import queue
import re
import sqlite3
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Literal, Protocol

from pydantic import BaseModel

from api.pipeline import redact_reason

from tg_core import archive_store as store
from tg_core.archive_store import create_archive, migrate_archive
from tg_core.archive_sync import sync_history

log = logging.getLogger(__name__)

ACCOUNT_DIR_NAME = "telegram-account"
CREDENTIALS_NAME = "credentials.json"
SESSION_NAME = "account.session"
ARCHIVE_NAME = "archive.sqlite3"
SYNC_SOURCE = "telegram-account-sync"
LIVE_SOURCE = "telegram-account-sync:live"
CATCH_UP_SOURCE = "telegram-account-sync:catch-up"
# Test-only: selects the in-process synthetic client so browser checks never
# contact Telegram. Needs this exact value and an explicit TG_VIEWER_SETTINGS.
FAKE_CLIENT_ENV = "TG_VIEWER_TEST_FAKE_TELEGRAM"
FAKE_CLIENT_VALUE = "synthetic-no-network"

_API_HASH = re.compile(r"^[0-9a-fA-F]{32}$")
_PHONE = re.compile(r"^\+?[0-9]{5,15}$")
_CODE = re.compile(r"^[0-9]{3,8}$")
_MAX_DIALOGS_REPORTED = 500


# ── API models ──────────────────────────────────────────────────────────────


class AccountSyncState(str, Enum):
    IDLE = "idle"
    NEEDS_LOGIN = "needs_login"
    SYNCING = "syncing"
    LISTENING = "listening"
    ERROR = "error"


class LoginStep(str, Enum):
    CREDENTIALS = "credentials"
    CODE = "code"
    PASSWORD = "password"


class DialogProgress(BaseModel):
    title: str
    state: Literal["pending", "syncing", "done", "error"]
    messages: int = 0
    error: str | None = None


class AccountSyncStatus(BaseModel):
    state: AccountSyncState
    # Set while state is needs_login: which form the Settings page shows.
    login_step: LoginStep | None = None
    logged_in: bool
    account_name: str | None = None
    dialogs_total: int = 0
    dialogs_done: int = 0
    dialogs: list[DialogProgress] = []
    archived_messages: int = 0
    archived_conversations: int = 0
    started_at: datetime | None = None
    finished_at: datetime | None = None
    last_error: str | None = None
    # Live updates (state listening): when listening began, the last time a
    # new, edited or deleted message was written, and how many since then.
    listening_since: datetime | None = None
    last_update_at: datetime | None = None
    live_updates: int = 0
    # True while a lost connection is being re-established and caught up.
    reconnecting: bool = False
    # Windows in which updates may have been missed (archive table observation_gaps).
    observation_gaps: int = 0
    # Deletions without a chat id that matched no single archived chat.
    unresolved_deletions: int = 0
    # True only under the test-only synthetic client.
    fake_client: bool = False


# ── errors ──────────────────────────────────────────────────────────────────


class AccountSyncError(Exception):
    """A refused action. `message` is safe to show; `code` is machine-readable."""

    def __init__(self, code: str, message: str, http_status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


class SyncCancelled(Exception):
    pass


# ── client boundary ─────────────────────────────────────────────────────────


class TelegramClientLike(Protocol):
    """The subset of telethon.TelegramClient this module calls."""

    async def connect(self) -> None: ...
    async def disconnect(self) -> None: ...
    async def is_user_authorized(self) -> bool: ...
    async def send_code_request(self, phone: str) -> Any: ...
    async def sign_in(self, phone: str | None = None, code: str | None = None, *, password: str | None = None,
                      phone_code_hash: str | None = None) -> Any: ...
    async def get_me(self) -> Any: ...
    async def get_dialogs(self, limit: int | None = None) -> list[Any]: ...
    async def get_messages(self, entity: Any, limit: int, *, offset_id: int = 0, min_id: int = 0) -> list[Any]: ...
    async def log_out(self) -> bool: ...
    async def catch_up(self) -> None: ...
    def add_event_handler(self, callback: Callable, event: Any) -> None: ...
    def is_connected(self) -> bool: ...


ClientFactory = Callable[[Path, int, str], TelegramClientLike]


def telethon_client_factory(session_path: Path, api_id: int, api_hash: str) -> TelegramClientLike:
    from telethon import TelegramClient

    class _LiveTelegramClient(TelegramClient):
        # Telethon reconnects on its own but does not catch up afterwards
        # (1.46 _handle_auto_reconnect only calls get_me); this tells the run.
        on_auto_reconnect: Callable[[], None] | None = None

        async def _handle_auto_reconnect(self):
            await super()._handle_auto_reconnect()
            callback = self.on_auto_reconnect
            if callback is not None:
                callback()

    return _LiveTelegramClient(
        str(session_path),
        api_id,
        api_hash,
        # Flood waits come back to us so the wait can be cancelled from Settings.
        flood_sleep_threshold=0,
        # Live updates: handlers are registered before connect, and catch_up
        # replays what the session's saved update state says was missed.
        receive_updates=True,
        catch_up=True,
        device_model="tg-viewer",
        app_version="tg-viewer account sync",
    )


def client_factory_from_env() -> tuple[ClientFactory, bool]:
    """(factory, is_fake). The fake needs an exact value plus an explicit settings path."""
    mode = os.environ.get(FAKE_CLIENT_ENV)
    if not mode:
        return telethon_client_factory, False
    if mode != FAKE_CLIENT_VALUE or not os.environ.get("TG_VIEWER_SETTINGS"):
        raise RuntimeError(
            f"{FAKE_CLIENT_ENV} is test-only: set it to {FAKE_CLIENT_VALUE!r} together with an explicit "
            "TG_VIEWER_SETTINGS under a scratch directory, or unset it"
        )
    from api.account_sync_fake import FakeTelegramWorld

    print(f"WARNING: {FAKE_CLIENT_ENV}: test-only synthetic Telegram client, no network", file=sys.stderr)
    return FakeTelegramWorld.browser_demo().factory, True


# ── error mapping ───────────────────────────────────────────────────────────


def _errors():
    from telethon import errors

    return errors


def describe_error(exc: BaseException) -> str:
    """A fixed message per exception type. Never formats the exception's own text."""
    errors = _errors()
    if isinstance(exc, errors.FloodWaitError):
        return f"Telegram asked to wait {int(exc.seconds)} s before more requests (flood wait). Try again later."
    if isinstance(exc, errors.ApiIdInvalidError):
        return "Telegram rejected this api_id and api_hash pair."
    if isinstance(exc, errors.PhoneNumberInvalidError):
        return "Telegram rejected this phone number."
    if isinstance(exc, (errors.PhoneCodeInvalidError, errors.PhoneCodeEmptyError)):
        return "The login code is not valid. Check it and try again."
    if isinstance(exc, errors.PhoneCodeExpiredError):
        return "The login code expired. Start the login again."
    if isinstance(exc, errors.PasswordHashInvalidError):
        return "The two-step verification password is not valid."
    if isinstance(exc, errors.UnauthorizedError):
        return f"The Telegram session is not authorized ({type(exc).__name__}). Log in again."
    if isinstance(exc, errors.RPCError):
        return f"Telegram returned an error ({type(exc).__name__})."
    if isinstance(exc, _ConnectionLost):
        return "Lost the connection to Telegram and could not reconnect. Updates since then are a recorded gap."
    if isinstance(exc, (ConnectionError, OSError, asyncio.TimeoutError, concurrent.futures.TimeoutError)):
        return f"Could not reach Telegram ({type(exc).__name__})."
    if isinstance(exc, sqlite3.Error):
        return f"The archive database failed ({type(exc).__name__})."
    return f"Account sync failed ({type(exc).__name__})."


# ── files ───────────────────────────────────────────────────────────────────


def _private_dir(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path, 0o700)


def _touch_private(path: Path) -> None:
    os.close(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600))
    os.chmod(path, 0o600)


def _write_private_json(path: Path, payload: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".credentials-", suffix=".tmp")  # mkstemp is 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ── the event loop that owns the client ─────────────────────────────────────


class _LoopThread:
    def __init__(self):
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._guard = threading.Lock()

    def run(self, make_coro: Callable[[], Any], *, timeout: float, stop: threading.Event | None = None):
        with self._guard:
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                self._thread = threading.Thread(target=self._loop.run_forever, name="account-sync-loop", daemon=True)
                self._thread.start()
            loop = self._loop

        async def wrapper():
            return await make_coro()

        future = asyncio.run_coroutine_threadsafe(wrapper(), loop)
        deadline = time.monotonic() + timeout
        while True:
            try:
                return future.result(timeout=0.05)
            except concurrent.futures.TimeoutError:
                if stop is not None and stop.is_set():
                    future.cancel()
                    raise SyncCancelled() from None
                if time.monotonic() >= deadline:
                    future.cancel()
                    raise
            except concurrent.futures.CancelledError:
                raise SyncCancelled() from None

    def close(self) -> None:
        with self._guard:
            loop, thread = self._loop, self._thread
            self._loop = self._thread = None
        if loop is None:
            return
        loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(5)
        if not loop.is_running():
            loop.close()


# ── manager ─────────────────────────────────────────────────────────────────


def map_messages(messages) -> list[tuple[int, str]]:
    """Telethon messages to archive_store rows: (message_id, text). Media-only and service rows keep ''."""
    rows = []
    for message in messages:
        if message is None:
            continue
        msg_id = getattr(message, "id", None)
        if type(msg_id) is not int:
            continue
        text = getattr(message, "message", None)
        rows.append((msg_id, text if isinstance(text, str) else ""))
    return rows


_MEDIA_KINDS = ("voice", "video_note", "gif", "sticker", "video", "audio", "photo", "document")


def _timestamp(value) -> int | None:
    if isinstance(value, datetime):
        return int(value.timestamp())
    return value if type(value) is int else None


def media_kind(message) -> str | None:
    """Media type of a Telethon message, or None. Never downloads anything."""
    media = getattr(message, "media", None)
    if media is None:
        return None
    for kind in _MEDIA_KINDS:
        if getattr(message, kind, None):
            return kind
    name = type(media).__name__
    name = name[len("MessageMedia"):] if name.startswith("MessageMedia") else name
    return (name or "media").lower()


def message_meta(message) -> dict:
    """message_meta fields of one message: date, direction, edit date and media presence."""
    out = getattr(message, "out", None)
    meta = {
        "date": _timestamp(getattr(message, "date", None)),
        "outgoing": int(out) if isinstance(out, bool) else None,
        "edit_date": _timestamp(getattr(message, "edit_date", None)),
    }
    kind = media_kind(message)
    if kind is not None:
        meta["media_type"] = kind
        try:
            file = getattr(message, "file", None)
            name = getattr(file, "name", None)
            size = getattr(file, "size", None)
            mime = getattr(file, "mime_type", None)
        except Exception:  # noqa: BLE001 - metadata is best effort, presence is kept
            name = size = mime = None
        meta["media_name"] = name if isinstance(name, str) and name else None
        meta["media_size"] = size if type(size) is int else None
        meta["media_mime"] = mime if isinstance(mime, str) and mime else None
    return meta


def map_meta(messages) -> dict[int, dict]:
    return {
        m.id: message_meta(m)
        for m in messages
        if m is not None and type(getattr(m, "id", None)) is int
    }


def dialog_kind(dialog) -> str | None:
    for attr, kind in (("is_user", "user"), ("is_channel", "channel"), ("is_group", "group")):
        if getattr(dialog, attr, False) is True:
            return kind
    return None


@dataclass
class _PendingVersion:
    count: int = 0
    read_at: int = 0
    edit_date: int = 0


class _EventQueue:
    """Telethon handlers (loop thread) to the run worker. Overflow is a gap, never a silent drop."""

    def __init__(self, maxsize: int):
        self._items: queue.Queue = queue.Queue(maxsize=maxsize)
        self._pending: dict[tuple, _PendingVersion] = {}
        self.overflowed_at: float | None = None
        self._lock = threading.Lock()

    def put(self, item) -> None:
        kind, chat_id, payload = item
        key = None
        if kind in ("new", "edit"):
            key = (str(chat_id), getattr(payload, "id", None))
        with self._lock:
            try:
                self._items.put_nowait((item, key, time.monotonic_ns()))
            except queue.Full:
                if self.overflowed_at is None:
                    self.overflowed_at = time.time()
                return
            if key is not None:
                self._pending.setdefault(key, _PendingVersion()).count += 1

    def note_page(self, peer, meta, read_at: int) -> None:
        # Only retain a read boundary for messages still in this bounded queue.
        with self._lock:
            if self._pending:
                for msg_id, fields in meta.items():
                    pending = self._pending.get((peer, msg_id))
                    if pending:
                        pending.read_at = read_at
                        pending.edit_date = fields["edit_date"] or 0

    def get(self, timeout: float):
        item, key, queued = self._items.get(timeout=timeout)
        if key is not None:
            with self._lock:
                pending = self._pending[key]
                pending.count -= 1
                if not pending.count:
                    del self._pending[key]
                # Equal edit dates have only second precision. The snapshot wins
                # against already queued events; later same-second edits stay FIFO.
                edited = _timestamp(getattr(item[2], "edit_date", None)) or 0
                if queued < pending.read_at and edited <= pending.edit_date:
                    return ("prior", item[1], item[2])
        return item

    def take_overflow(self) -> float | None:
        with self._lock:
            at, self.overflowed_at = self.overflowed_at, None
            return at

    def handlers(self):
        from telethon import events

        async def on_new(event):
            self.put(("new", getattr(event, "chat_id", None), getattr(event, "message", None)))

        async def on_edit(event):
            self.put(("edit", getattr(event, "chat_id", None), getattr(event, "message", None)))

        async def on_delete(event):
            ids = [i for i in (getattr(event, "deleted_ids", None) or []) if type(i) is int]
            self.put(("delete", getattr(event, "chat_id", None), ids))

        return [(on_new, events.NewMessage()), (on_edit, events.MessageEdited()), (on_delete, events.MessageDeleted())]


class _ConnectionLost(ConnectionError):
    """Reconnecting failed after every retry; the gap is already recorded."""


class AccountSyncManager:
    """Owns the login state machine, the client and at most one sync run (backfill, then live updates)."""

    def __init__(
        self,
        account_dir: Path,
        client_factory: ClientFactory,
        *,
        fake_client: bool = False,
        page_size: int = 100,
        flood_wait_limit: float = 120.0,
        call_timeout: float = 60.0,
        stop_timeout: float = 10.0,
        connection_check_interval: float = 1.0,
        listening_mark_interval: float = 30.0,
        reconnect_delays: tuple[float, ...] = (1.0, 2.0, 5.0, 15.0, 60.0),
        event_queue_size: int = 10_000,
        clock: Callable[[], float] = time.time,
    ):
        self.account_dir = Path(account_dir)
        self.client_factory = client_factory
        self.fake_client = fake_client
        self.page_size = page_size
        self.flood_wait_limit = flood_wait_limit
        self.call_timeout = call_timeout
        self.stop_timeout = stop_timeout
        self.connection_check_interval = connection_check_interval
        self.listening_mark_interval = listening_mark_interval
        self.reconnect_delays = reconnect_delays
        self.event_queue_size = event_queue_size
        self.clock = clock
        # Called (never raising into the run) when the archive changed: after a
        # backfill, after live writes (at most once a second) and when a run ends.
        self.on_archive_changed: Callable[[], None] | None = None
        self._loop = _LoopThread()
        self._lock = threading.RLock()  # guards the fields below; held only briefly
        self._op = threading.Lock()  # serializes login, logout, start and stop
        self._enabled = False
        self._client: TelegramClientLike | None = None
        self._login_step: LoginStep | None = None
        self._phone: str | None = None
        self._phone_code_hash: str | None = None
        self._secrets: set[str] = set()
        self._state = AccountSyncState.IDLE
        self._error: str | None = None
        self._dialogs: list[DialogProgress] = []
        self._started_at: datetime | None = None
        self._finished_at: datetime | None = None
        self._worker: threading.Thread | None = None
        self._stop = threading.Event()
        self._shut_down = False
        self._listening_since: datetime | None = None
        self._last_update_at: datetime | None = None
        self._live_updates = 0
        self._reconnecting = False
        self._notified_at = 0.0

    # ── paths ──────────────────────────────────────────────────────────────

    @property
    def credentials_path(self) -> Path:
        return self.account_dir / CREDENTIALS_NAME

    @property
    def session_path(self) -> Path:
        return self.account_dir / SESSION_NAME

    @property
    def archive_path(self) -> Path:
        return self.account_dir / ARCHIVE_NAME

    def _session_files(self) -> list[Path]:
        return [self.session_path, self.account_dir / (SESSION_NAME + "-journal")]

    def _credentials(self) -> dict | None:
        try:
            data = json.loads(self.credentials_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or type(data.get("api_id")) is not int or not isinstance(data.get("api_hash"), str):
            return None
        self._secrets.add(data["api_hash"])
        return data

    def _logged_in(self, creds: dict | None = None) -> bool:
        creds = creds if creds is not None else self._credentials()
        return bool(creds and creds.get("authorized") and self.session_path.is_file())

    # ── reporting ──────────────────────────────────────────────────────────

    def status(self) -> AccountSyncStatus:
        creds = self._credentials()
        logged_in = self._logged_in(creds)
        messages = conversations = gaps = unresolved = 0
        if creds and creds.get("account_id"):
            messages, conversations, gaps, unresolved = self._archive_counts(str(creds["account_id"]))
        with self._lock:
            state = self._state
            step = self._login_step
            if state not in (AccountSyncState.SYNCING, AccountSyncState.LISTENING) and not logged_in:
                state = AccountSyncState.NEEDS_LOGIN
                step = step or LoginStep.CREDENTIALS
            done = sum(1 for d in self._dialogs if d.state in ("done", "error"))
            return AccountSyncStatus(
                state=state,
                login_step=step if not logged_in else None,
                logged_in=logged_in,
                account_name=(creds or {}).get("account_name") if logged_in else None,
                dialogs_total=len(self._dialogs),
                dialogs_done=done,
                dialogs=[d.model_copy() for d in self._dialogs[:_MAX_DIALOGS_REPORTED]],
                archived_messages=messages,
                archived_conversations=conversations,
                started_at=self._started_at,
                finished_at=self._finished_at,
                last_error=self._error,
                listening_since=self._listening_since,
                last_update_at=self._last_update_at,
                live_updates=self._live_updates,
                reconnecting=self._reconnecting,
                observation_gaps=gaps,
                unresolved_deletions=unresolved,
                fake_client=self.fake_client,
            )

    def _archive_counts(self, account: str) -> tuple[int, int, int, int]:
        """(messages, fully synced chats, observation gaps, unresolved deletions)."""
        if not self.archive_path.is_file():
            return 0, 0, 0, 0
        try:
            uri = self.archive_path.absolute().as_uri() + "?mode=ro"
            db = sqlite3.connect(uri, uri=True, timeout=1)
            try:
                messages = db.execute("SELECT COUNT(*) FROM messages WHERE account=?", (account,)).fetchone()[0]
                conversations = db.execute(
                    "SELECT COUNT(*) FROM history WHERE account=? AND cursor IS NULL", (account,)
                ).fetchone()[0]
                tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                extra = [
                    db.execute(f"SELECT COUNT(*) FROM {table} WHERE account=?", (account,)).fetchone()[0]
                    if table in tables else 0
                    for table in ("observation_gaps", "unresolved_deletions")
                ]
                return messages, conversations, *extra
            finally:
                db.close()
        except sqlite3.Error:
            return 0, 0, 0, 0

    def _safe(self, text: str) -> str:
        for secret in sorted(self._secrets, key=len, reverse=True):
            if secret:
                text = text.replace(secret, "<redacted>")
        return redact_reason(text)

    def _fail(self, exc: BaseException) -> str:
        reason = self._safe(describe_error(exc))
        # Type only: the exception text may carry secrets or paths.
        log.warning("account sync: %s", reason)
        return reason

    # ── client helpers (all on the loop thread) ─────────────────────────────

    def _call(self, make_coro, *, stop: threading.Event | None = None, timeout: float | None = None):
        return self._loop.run(make_coro, timeout=timeout or self.call_timeout, stop=stop)

    def _new_client(self, api_id: int, api_hash: str) -> TelegramClientLike:
        _private_dir(self.account_dir)
        # Created 0600 before the client opens it; SQLite keeps the mode.
        _touch_private(self.session_path)

        async def build():
            return self.client_factory(self.session_path, api_id, api_hash)

        client = self._call(build)
        self._call(lambda: client.connect())
        os.chmod(self.session_path, 0o600)
        return client

    def _drop_client(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            try:
                self._call(lambda: client.disconnect(), timeout=10)
            except Exception as exc:  # noqa: BLE001 - disconnect failures only lose a socket
                log.info("account sync: disconnect failed (%s)", type(exc).__name__)

    def _delete_session(self) -> None:
        for path in self._session_files():
            path.unlink(missing_ok=True)

    # ── switch ──────────────────────────────────────────────────────────────

    def apply(self, enabled: bool) -> AccountSyncStatus:
        with self._lock:
            self._enabled = enabled
        if enabled:
            if self._logged_in() and not self.running:
                try:
                    self.start_sync()
                except AccountSyncError:
                    pass  # a run is already active
        else:
            self.stop_sync()
        return self.status()

    @property
    def running(self) -> bool:
        with self._lock:
            return self._worker is not None and self._worker.is_alive()

    # ── login state machine ─────────────────────────────────────────────────

    def _require_not_syncing(self) -> None:
        if self.running:
            raise AccountSyncError("sync_running", "Stop the running sync before changing the login.", 409)
        if self._shut_down:
            raise AccountSyncError("shutting_down", "The server is shutting down.", 503)

    def start_login(self, api_id: Any, api_hash: str, phone: str) -> AccountSyncStatus:
        api_hash, phone = api_hash.strip(), phone.strip().replace(" ", "")
        self._secrets.update({api_hash, phone, phone.lstrip("+")})
        try:
            api_id = int(str(api_id).strip())
        except ValueError:
            raise AccountSyncError("invalid_api_id", "api_id must be a number from my.telegram.org.") from None
        if not 0 < api_id < 2**31:
            raise AccountSyncError("invalid_api_id", "api_id must be a number from my.telegram.org.")
        if not _API_HASH.match(api_hash):
            raise AccountSyncError("invalid_api_hash", "api_hash must be the 32 hex characters from my.telegram.org.")
        if not _PHONE.match(phone):
            raise AccountSyncError("invalid_phone", "Phone must be digits in international format, e.g. +48...")
        with self._op:
            self._require_not_syncing()
            self._drop_client()
            # A fresh login always starts from a new session created by this app.
            self._delete_session()
            _private_dir(self.account_dir)
            _write_private_json(self.credentials_path, {"api_id": api_id, "api_hash": api_hash, "authorized": False})
            try:
                client = self._new_client(api_id, api_hash)
                self._client = client
                sent = self._call(lambda: client.send_code_request(phone))
            except Exception as exc:  # noqa: BLE001 - mapped to a fixed message
                reason = self._fail(exc)
                self._reset_login(forget_credentials=isinstance(exc, _errors().ApiIdInvalidError))
                raise AccountSyncError("login_failed", reason) from None
            with self._lock:
                self._phone = phone
                self._phone_code_hash = getattr(sent, "phone_code_hash", None)
                self._login_step = LoginStep.CODE
                self._state = AccountSyncState.NEEDS_LOGIN
                self._error = None
        return self.status()

    def submit_code(self, code: str) -> AccountSyncStatus:
        code = code.strip()
        self._secrets.add(code)
        if not _CODE.match(code):
            raise AccountSyncError("invalid_code", "The login code is digits only.")
        errors = _errors()
        with self._op:
            client = self._expect_step(LoginStep.CODE)
            phone, phone_code_hash = self._phone, self._phone_code_hash
            try:
                me = self._call(lambda: client.sign_in(phone=phone, code=code, phone_code_hash=phone_code_hash))
            except errors.SessionPasswordNeededError:
                with self._lock:
                    self._login_step = LoginStep.PASSWORD
                return self.status()
            except (errors.PhoneCodeInvalidError, errors.PhoneCodeEmptyError) as exc:
                raise AccountSyncError("invalid_code", self._fail(exc)) from None
            except Exception as exc:  # noqa: BLE001 - expired code, flood wait, network
                reason = self._fail(exc)
                self._reset_login()
                raise AccountSyncError("login_failed", reason) from None
            self._complete_login(client, me)
        return self._after_login()

    def submit_password(self, password: str) -> AccountSyncStatus:
        if not password:
            raise AccountSyncError("invalid_password", "Enter the two-step verification password.")
        self._secrets.add(password)
        errors = _errors()
        with self._op:
            client = self._expect_step(LoginStep.PASSWORD)
            try:
                me = self._call(lambda: client.sign_in(password=password))
            except errors.PasswordHashInvalidError as exc:
                raise AccountSyncError("invalid_password", self._fail(exc)) from None
            except Exception as exc:  # noqa: BLE001
                reason = self._fail(exc)
                self._reset_login()
                raise AccountSyncError("login_failed", reason) from None
            self._complete_login(client, me)
        return self._after_login()

    def cancel_login(self) -> AccountSyncStatus:
        with self._op:
            if self._login_step in (LoginStep.CODE, LoginStep.PASSWORD):
                self._reset_login()
        return self.status()

    def _expect_step(self, step: LoginStep) -> TelegramClientLike:
        with self._lock:
            if self._login_step is not step or self._client is None:
                raise AccountSyncError("wrong_login_step", f"No login is waiting for a {step.value}.", 409)
            return self._client

    def _complete_login(self, client: TelegramClientLike, me: Any) -> None:
        creds = self._credentials() or {}
        if not getattr(me, "id", None):
            me = self._call(lambda: client.get_me())
        name = " ".join(part for part in (getattr(me, "first_name", None), getattr(me, "last_name", None)) if part)
        creds.update({"authorized": True, "account_id": str(me.id), "account_name": name or None})
        _write_private_json(self.credentials_path, creds)
        os.chmod(self.session_path, 0o600)
        self._drop_client()
        with self._lock:
            self._login_step = None
            self._phone = self._phone_code_hash = None
            self._state = AccountSyncState.IDLE
            self._error = None
        log.info("account sync: login complete")

    def _after_login(self) -> AccountSyncStatus:
        with self._lock:
            enabled = self._enabled
        if enabled and not self.running:
            self.start_sync()
        return self.status()

    def _reset_login(self, *, forget_credentials: bool = False) -> None:
        self._drop_client()
        self._delete_session()
        if forget_credentials:
            self.credentials_path.unlink(missing_ok=True)
        with self._lock:
            self._login_step = LoginStep.CREDENTIALS
            self._phone = self._phone_code_hash = None
            self._state = AccountSyncState.NEEDS_LOGIN

    def logout(self) -> AccountSyncStatus:
        """Stop sync, revoke the session at Telegram when reachable, delete local secrets."""
        self.stop_sync()
        warning = None
        with self._op:
            creds = self._credentials()
            self._drop_client()
            if creds and self.session_path.is_file():
                try:
                    client = self._new_client(creds["api_id"], creds["api_hash"])
                    self._call(lambda: client.log_out())
                except Exception as exc:  # noqa: BLE001 - local files go regardless
                    warning = "Logged out locally; Telegram could not revoke the session: " + self._fail(exc)
                finally:
                    self._client = None
            self._delete_session()
            self.credentials_path.unlink(missing_ok=True)
            with self._lock:
                self._login_step = LoginStep.CREDENTIALS
                self._phone = self._phone_code_hash = None
                self._state = AccountSyncState.NEEDS_LOGIN
                self._error = warning
                self._dialogs = []
        log.info("account sync: logged out")
        return self.status()

    # ── sync run ────────────────────────────────────────────────────────────

    def start_sync(self) -> AccountSyncStatus:
        with self._op:
            if self._shut_down:
                raise AccountSyncError("shutting_down", "The server is shutting down.", 503)
            if self.running:
                raise AccountSyncError("sync_running", "An account sync is already running.", 409)
            creds = self._credentials()
            if not self._logged_in(creds):
                raise AccountSyncError("needs_login", "Log in to Telegram in Settings first.", 409)
            stop = threading.Event()
            worker = threading.Thread(target=self._run, args=(creds, stop), name="account-sync", daemon=True)
            with self._lock:
                self._stop = stop
                self._worker = worker
                self._state = AccountSyncState.SYNCING
                self._error = None
                self._dialogs = []
                self._started_at = _now()
                self._finished_at = None
            worker.start()
        return self.status()

    def stop_sync(self) -> AccountSyncStatus:
        with self._lock:
            worker, stop = self._worker, self._stop
        if worker is not None:
            stop.set()
            worker.join(self.stop_timeout)
        return self.status()

    def wait_idle(self, timeout: float = 5.0) -> AccountSyncStatus:
        """Test helper: wait for the current run to end."""
        with self._lock:
            worker = self._worker
        if worker is not None:
            worker.join(timeout)
            if worker.is_alive():
                raise TimeoutError("account sync did not finish")
        return self.status()

    def shutdown(self) -> None:
        self._shut_down = True
        self.stop_sync()
        with self._op:
            self._drop_client()
        self._loop.close()

    def _open_archive(self) -> sqlite3.Connection:
        _private_dir(self.account_dir)
        if not self.archive_path.exists():
            return create_archive(self.archive_path)
        db = sqlite3.connect(self.archive_path)
        try:
            if migrate_archive(db) == 2:
                log.info("account sync: archive upgraded to version 3")
        except BaseException:
            db.close()
            raise
        return db

    def _set_dialog(self, index: int, **changes) -> None:
        with self._lock:
            if index < len(self._dialogs):
                self._dialogs[index] = self._dialogs[index].model_copy(update=changes)

    def _notify(self, *, force: bool = False) -> None:
        """Tell the read side the archive changed. Debounced; never raises into the run."""
        hook = self.on_archive_changed
        now = time.monotonic()
        if hook is None or (not force and now - self._notified_at < 1.0):
            return
        self._notified_at = now
        try:
            hook()
        except Exception as exc:  # noqa: BLE001 - a reader problem must not stop the sync
            log.warning("account sync: archive change hook failed (%s)", type(exc).__name__)

    def _should_listen(self, stop: threading.Event) -> bool:
        with self._lock:
            return self._enabled and not self._shut_down and not stop.is_set()

    def _run(self, creds: dict, stop: threading.Event) -> None:
        db = None
        client = None
        account = None
        listening = False
        outcome, reason = AccountSyncState.IDLE, None
        events = _EventQueue(self.event_queue_size)
        try:
            db = self._open_archive()
            client = self.client_factory_connect(creds, stop, events)
            if not self._call(lambda: client.is_user_authorized(), stop=stop):
                creds["authorized"] = False
                _write_private_json(self.credentials_path, creds)
                outcome, reason = AccountSyncState.NEEDS_LOGIN, "The Telegram session is no longer authorized. Log in again."
                return
            me = self._call(lambda: client.get_me(), stop=stop)
            account = str(me.id)
            # A completed empty history also needs catch-up. A resumed backfill
            # may have gained new messages above its first page while offline.
            known = {p for (p,) in db.execute("SELECT peer FROM history WHERE account=?", (account,))}
            dialogs = self._call(lambda: client.get_dialogs(limit=None), stop=stop)
            store.upsert_peers(db, account, [
                (str(d.id), str(getattr(d, "name", "") or ""), dialog_kind(d)) for d in dialogs
            ])
            with self._lock:
                self._dialogs = [DialogProgress(title=str(getattr(d, "name", "") or "Untitled"), state="pending")
                                 for d in dialogs]
            for index, dialog in enumerate(dialogs):
                if stop.is_set():
                    raise SyncCancelled()
                self._sync_dialog(db, client, account, index, dialog, events, stop, catch_up=str(dialog.id) in known)
            self._notify(force=True)
            if self._should_listen(stop):
                listening = True
                self._listen(db, client, account, dialogs, bool(known), events, stop)
        except SyncCancelled:
            log.info("account sync: stopped")
        except Exception as exc:  # noqa: BLE001 - reported as a redacted reason
            reason = self._fail(exc)
            outcome = AccountSyncState.ERROR
            if isinstance(exc, _errors().UnauthorizedError):
                outcome = AccountSyncState.NEEDS_LOGIN
                creds["authorized"] = False
                _write_private_json(self.credentials_path, creds)
        finally:
            if listening and outcome is AccountSyncState.IDLE and db is not None and account is not None:
                try:
                    # Clean stop: the listener was connected until now. After an error the
                    # periodic mark stays, so the next run's offline gap starts earlier.
                    store.set_listening_mark(db, account, int(self.clock()))
                except Exception as exc:  # noqa: BLE001
                    log.warning("account sync: could not save the listening mark (%s)", type(exc).__name__)
            if db is not None:
                db.close()
            if client is not None:
                try:
                    self._call(lambda: client.disconnect(), timeout=10)
                except Exception:  # noqa: BLE001
                    pass
            with self._lock:
                self._state = outcome
                self._error = reason
                self._finished_at = _now()
                self._listening_since = None
                self._reconnecting = False
                if outcome is AccountSyncState.NEEDS_LOGIN:
                    self._login_step = LoginStep.CREDENTIALS
                for i, d in enumerate(self._dialogs):
                    if d.state == "syncing":
                        self._dialogs[i] = d.model_copy(update={"state": "pending"})
            self._notify(force=True)

    def client_factory_connect(self, creds: dict, stop: threading.Event,
                               events: _EventQueue | None = None) -> TelegramClientLike:
        if not self.session_path.is_file():
            raise AccountSyncError("needs_login", "Log in to Telegram in Settings first.", 409)
        os.chmod(self.session_path, 0o600)
        factory = self.client_factory

        async def build_and_connect():
            client = factory(self.session_path, creds["api_id"], creds["api_hash"])
            if events is not None:
                # Before connect, so nothing that arrives during the backfill is lost.
                for callback, event in events.handlers():
                    client.add_event_handler(callback, event)
                client.on_auto_reconnect = lambda: events.put(("reconnected", None, None))
            await client.connect()
            return client

        return self._call(build_and_connect, stop=stop)

    def _get_messages(self, client, entity, stop: threading.Event, **kw) -> tuple[list, int]:
        async def read_page():
            batch = await client.get_messages(entity, limit=self.page_size, **kw)
            # Timestamp on the event loop, before another handler can run.
            return batch, time.monotonic_ns()

        errors = _errors()
        while True:
            if stop.is_set():
                raise SyncCancelled()
            try:
                batch, read_at = self._call(read_page, stop=stop)
                messages = [m for m in (batch or []) if m is not None and type(getattr(m, "id", None)) is int]
                offset = kw.get("offset_id", 0)
                if offset and any(m.id >= offset for m in messages):
                    raise ValueError("history page did not advance past the exclusive offset")
                return messages, read_at
            except errors.FloodWaitError as exc:
                if exc.seconds > self.flood_wait_limit:
                    raise
                log.info("account sync: flood wait %s s", int(exc.seconds))
                if stop.wait(exc.seconds):
                    raise SyncCancelled() from None

    def _sync_dialog(self, db, client, account: str, index: int, dialog, events: _EventQueue, stop: threading.Event,
                     *, catch_up: bool = False) -> None:
        peer = str(dialog.id)
        entity = getattr(dialog, "entity", None) or dialog.id
        errors = _errors()
        self._set_dialog(index, state="syncing")
        count = 0

        def fetch(_account, _peer, cursor):
            nonlocal count
            offset = int(cursor) if cursor else 0
            batch, read_at = self._get_messages(client, entity, stop, offset_id=offset)
            rows = map_messages(batch)
            count += len(rows)
            self._set_dialog(index, messages=count)
            oldest = min((m.id for m in batch), default=0)
            following = str(oldest) if oldest > 1 else None
            meta = map_meta(batch)
            events.note_page(peer, meta, read_at)
            return rows, following, meta

        try:
            sync_history(db, account, peer, fetch, source=SYNC_SOURCE)
            if catch_up:
                count += self._fetch_newer(db, client, account, peer, entity, events, stop)
                self._set_dialog(index, messages=count)
        except (SyncCancelled, errors.FloodWaitError, errors.UnauthorizedError):
            raise
        except errors.RPCError as exc:
            # One unreadable chat (left channel, private) does not stop the others.
            self._set_dialog(index, state="error", error=self._fail(exc))
            return
        self._set_dialog(index, state="done")
        self._notify()

    def _fetch_newer(self, db, client, account: str, peer: str, entity,
                     events: _EventQueue, stop: threading.Event) -> int:
        """Finish any interrupted descending scan, then cover arrivals since it started."""
        cursor = store.catch_up_cursor(db, account, peer, history_source=SYNC_SOURCE)
        resumed = bool(cursor.offset_id)
        total = 0
        while True:
            page, read_at = self._get_messages(client, entity, stop, offset_id=cursor.offset_id, min_id=cursor.after_id)
            batch = [m for m in page if m.id > cursor.after_id]
            if not batch and not cursor.offset_id:
                return total
            top = cursor.top_id or max(m.id for m in batch)
            # A short page may still have older results. Only an empty page
            # or reaching the exclusive lower bound proves this scan is done.
            oldest = min((m.id for m in batch), default=0)
            if oldest > cursor.after_id + 1:
                cursor = store.CatchUpCursor(cursor.after_id, oldest, top)
            else:
                cursor = store.CatchUpCursor(top)
            meta = map_meta(batch)
            total += store.apply_live_messages(db, account, peer, map_messages(batch), source=CATCH_UP_SOURCE,
                                               observed_at=int(self.clock()), meta=meta, progress=cursor)
            events.note_page(peer, meta, read_at)
            if not cursor.offset_id:
                if not resumed:
                    return total
                resumed = False

    # ── live updates ────────────────────────────────────────────────────────

    def _listen(self, db, client, account: str, dialogs, had_history: bool, events: _EventQueue,
                stop: threading.Event) -> None:
        now = int(self.clock())
        mark = store.listening_mark(db, account)
        if mark is not None or had_history:
            # Between runs nothing listened: edits and deletions in that window are unobserved.
            store.record_gap(db, account, "offline", observed_at=now, gap_start=mark, gap_end=now)
        store.set_listening_mark(db, account, now)
        with self._lock:
            self._state = AccountSyncState.LISTENING
            self._listening_since = _now()
            self._last_update_at = None
            self._live_updates = 0
        log.info("account sync: listening for updates")
        completed = {p for (p,) in db.execute("SELECT peer FROM history WHERE account=? AND cursor IS NULL", (account,))}
        entities = {str(d.id): getattr(d, "entity", None) or d.id for d in dialogs if str(d.id) in completed}
        if not self._catch_up(client, stop):
            store.record_gap(db, account, "catch_up_failed", observed_at=now, gap_start=mark, gap_end=now)
        confirmed = now
        last_check = last_mark = time.monotonic()
        while not stop.is_set():
            try:
                item = events.get(timeout=0.1)
            except queue.Empty:
                item = None
            if item is not None:
                if item[0] == "reconnected":
                    log.info("account sync: reconnected, catching up")
                    self._recover(db, client, account, entities, events, stop, gap_start=confirmed, reconnect=False)
                else:
                    self._apply_event(db, account, item, entities)
            overflowed = events.take_overflow()
            if overflowed is not None:
                now = int(self.clock())
                store.record_gap(db, account, "queue_overflow", observed_at=now, gap_start=int(overflowed), gap_end=now)
                self._recover(db, client, account, entities, events, stop, gap_start=int(overflowed), reconnect=False)
            if time.monotonic() - last_check >= self.connection_check_interval:
                last_check = time.monotonic()
                if self._connected(client, stop):
                    confirmed = int(self.clock())
                else:
                    log.info("account sync: connection lost, reconnecting")
                    self._recover(db, client, account, entities, events, stop, gap_start=confirmed, reconnect=True)
                    confirmed = int(self.clock())
            if time.monotonic() - last_mark >= self.listening_mark_interval:
                last_mark = time.monotonic()
                store.set_listening_mark(db, account, confirmed)

    def _connected(self, client, stop: threading.Event) -> bool:
        async def check():
            return bool(client.is_connected())

        return self._call(check, stop=stop, timeout=10)

    def _catch_up(self, client, stop: threading.Event) -> bool:
        """Ask Telegram for the updates the session missed. False when that is impossible."""
        try:
            self._call(lambda: client.catch_up(), stop=stop)
            return True
        except SyncCancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - recorded as an observation gap
            self._fail(exc)
            return False

    def _recover(self, db, client, account: str, entities: dict, events: _EventQueue, stop: threading.Event, *,
                 gap_start: int, reconnect: bool) -> None:
        with self._lock:
            self._reconnecting = True
        try:
            if reconnect:
                self._reconnect(db, client, account, stop, gap_start)
            caught_up = self._catch_up(client, stop)
            errors = _errors()
            for peer, entity in entities.items():
                try:
                    if self._fetch_newer(db, client, account, peer, entity, events, stop):
                        self._touch_update()
                except (SyncCancelled, errors.UnauthorizedError):
                    raise
                except Exception as exc:  # noqa: BLE001 - this chat stays a recorded gap
                    self._fail(exc)
                    cursor = store.catch_up_cursor(db, account, peer, history_source=SYNC_SOURCE)
                    store.record_gap(db, account, "catch_up_failed", observed_at=int(self.clock()), peer=peer,
                                     after_message_id=cursor.after_id,
                                     gap_start=gap_start, gap_end=int(self.clock()))
            if not caught_up:
                now = int(self.clock())
                store.record_gap(db, account, "catch_up_failed", observed_at=now, gap_start=gap_start, gap_end=now)
        finally:
            with self._lock:
                self._reconnecting = False

    def _reconnect(self, db, client, account: str, stop: threading.Event, gap_start: int) -> None:
        for delay in (0.0, *self.reconnect_delays):
            if delay and stop.wait(delay):
                raise SyncCancelled()
            try:
                self._call(lambda: client.connect(), stop=stop)
                if self._connected(client, stop):
                    return
            except SyncCancelled:
                raise
            except Exception as exc:  # noqa: BLE001 - retried, then reported
                self._fail(exc)
        now = int(self.clock())
        store.record_gap(db, account, "disconnected", observed_at=now, gap_start=gap_start, gap_end=None)
        raise _ConnectionLost("lost the connection to Telegram")

    def _touch_update(self) -> None:
        with self._lock:
            self._last_update_at = _now()
            self._live_updates += 1
        self._notify()

    def _apply_event(self, db, account: str, item, entities: dict) -> None:
        kind, chat_id, payload = item
        now = int(self.clock())
        if kind in ("new", "edit", "prior"):
            rows = map_messages([payload])
            if chat_id is None or not rows:
                log.info("account sync: %s event without chat or message id skipped", kind)
                return
            peer = str(chat_id)
            entities.setdefault(peer, chat_id)  # may have appeared since get_dialogs
            if kind == "prior":
                store.remember_prior(db, account, peer, *rows[0], source=LIVE_SOURCE, observed_at=now)
                return
            if not store.apply_live_messages(db, account, peer, rows, source=LIVE_SOURCE, observed_at=now,
                                             meta=map_meta([payload])):
                return
        elif kind == "delete":
            if not payload:
                return
            if chat_id is None:
                # Private chats and basic groups: Telegram does not say which chat.
                store.resolve_unscoped_deletions(db, account, payload, source=LIVE_SOURCE, observed_at=now)
            else:
                store.mark_deleted(db, account, str(chat_id), payload, source=LIVE_SOURCE, observed_at=now)
        else:
            return
        self._touch_update()
