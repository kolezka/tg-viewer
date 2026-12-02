"""Telegram account sync: the owner's own account over MTProto into the archive store.

The app creates its own client session through a login in Settings (api_id and
api_hash from my.telegram.org, phone, login code, optional 2FA password). It
never reads or reuses another session (Telegram Desktop tdata, the App Store
container, or any *.session file it did not create). Everything secret lives in
one 0700 directory next to the settings file:

    <settings dir>/telegram-account/credentials.json   api_id, api_hash (0600)
    <settings dir>/telegram-account/account.session    Telethon session (0600)
    <settings dir>/telegram-account/archive.sqlite3    tg_core.archive_store v2 (0600)

The client goes through an injectable factory (Telethon in production, fakes in
tests and in browser checks). Telethon is asyncio-based, so every client call
runs on one private event loop thread; the sync itself runs on a worker thread
that drives tg_core.archive_sync.sync_history per dialog. Secrets never reach a
log, a status field or an error reason: failures are mapped to fixed messages
by exception type, then scrubbed and redacted.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Literal, Protocol

from pydantic import BaseModel

from api.pipeline import redact_reason

from tg_core.archive_store import check_archive_version, create_archive
from tg_core.archive_sync import sync_history

log = logging.getLogger(__name__)

ACCOUNT_DIR_NAME = "telegram-account"
CREDENTIALS_NAME = "credentials.json"
SESSION_NAME = "account.session"
ARCHIVE_NAME = "archive.sqlite3"
SYNC_SOURCE = "telegram-account-sync"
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
    async def get_messages(self, entity: Any, limit: int, *, offset_id: int = 0) -> list[Any]: ...
    async def log_out(self) -> bool: ...


ClientFactory = Callable[[Path, int, str], TelegramClientLike]


def telethon_client_factory(session_path: Path, api_id: int, api_hash: str) -> TelegramClientLike:
    from telethon import TelegramClient

    return TelegramClient(
        str(session_path),
        api_id,
        api_hash,
        # Flood waits come back to us so the wait can be cancelled from Settings.
        flood_sleep_threshold=0,
        receive_updates=False,
        catch_up=False,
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


class AccountSyncManager:
    """Owns the login state machine, the client and at most one sync run."""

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
    ):
        self.account_dir = Path(account_dir)
        self.client_factory = client_factory
        self.fake_client = fake_client
        self.page_size = page_size
        self.flood_wait_limit = flood_wait_limit
        self.call_timeout = call_timeout
        self.stop_timeout = stop_timeout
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
        messages = conversations = 0
        if creds and creds.get("account_id"):
            messages, conversations = self._archive_counts(str(creds["account_id"]))
        with self._lock:
            state = self._state
            step = self._login_step
            if state is not AccountSyncState.SYNCING and not logged_in:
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
                fake_client=self.fake_client,
            )

    def _archive_counts(self, account: str) -> tuple[int, int]:
        if not self.archive_path.is_file():
            return 0, 0
        try:
            uri = self.archive_path.absolute().as_uri() + "?mode=ro"
            db = sqlite3.connect(uri, uri=True, timeout=1)
            try:
                messages = db.execute("SELECT COUNT(*) FROM messages WHERE account=?", (account,)).fetchone()[0]
                conversations = db.execute(
                    "SELECT COUNT(*) FROM history WHERE account=? AND cursor IS NULL", (account,)
                ).fetchone()[0]
                return messages, conversations
            finally:
                db.close()
        except sqlite3.Error:
            return 0, 0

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
            check_archive_version(db)
        except BaseException:
            db.close()
            raise
        return db

    def _set_dialog(self, index: int, **changes) -> None:
        with self._lock:
            if index < len(self._dialogs):
                self._dialogs[index] = self._dialogs[index].model_copy(update=changes)

    def _run(self, creds: dict, stop: threading.Event) -> None:
        db = None
        client = None
        outcome, reason = AccountSyncState.IDLE, None
        try:
            db = self._open_archive()
            client = self.client_factory_connect(creds, stop)
            if not self._call(lambda: client.is_user_authorized(), stop=stop):
                creds["authorized"] = False
                _write_private_json(self.credentials_path, creds)
                outcome, reason = AccountSyncState.NEEDS_LOGIN, "The Telegram session is no longer authorized. Log in again."
                return
            me = self._call(lambda: client.get_me(), stop=stop)
            account = str(me.id)
            dialogs = self._call(lambda: client.get_dialogs(limit=None), stop=stop)
            with self._lock:
                self._dialogs = [DialogProgress(title=str(getattr(d, "name", "") or "Untitled"), state="pending")
                                 for d in dialogs]
            for index, dialog in enumerate(dialogs):
                if stop.is_set():
                    raise SyncCancelled()
                self._sync_dialog(db, client, account, index, dialog, stop)
        except SyncCancelled:
            log.info("account sync: cancelled")
        except Exception as exc:  # noqa: BLE001 - reported as a redacted reason
            reason = self._fail(exc)
            outcome = AccountSyncState.ERROR
            if isinstance(exc, _errors().UnauthorizedError):
                outcome = AccountSyncState.NEEDS_LOGIN
                creds["authorized"] = False
                _write_private_json(self.credentials_path, creds)
        finally:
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
                if outcome is AccountSyncState.NEEDS_LOGIN:
                    self._login_step = LoginStep.CREDENTIALS
                for i, d in enumerate(self._dialogs):
                    if d.state == "syncing":
                        self._dialogs[i] = d.model_copy(update={"state": "pending"})

    def client_factory_connect(self, creds: dict, stop: threading.Event) -> TelegramClientLike:
        if not self.session_path.is_file():
            raise AccountSyncError("needs_login", "Log in to Telegram in Settings first.", 409)
        os.chmod(self.session_path, 0o600)
        factory = self.client_factory

        async def build_and_connect():
            client = factory(self.session_path, creds["api_id"], creds["api_hash"])
            await client.connect()
            return client

        return self._call(build_and_connect, stop=stop)

    def _sync_dialog(self, db, client, account: str, index: int, dialog, stop: threading.Event) -> None:
        peer = str(dialog.id)
        entity = getattr(dialog, "entity", None) or dialog.id
        errors = _errors()
        self._set_dialog(index, state="syncing")
        count = 0

        def fetch(_account, _peer, cursor):
            nonlocal count
            offset = int(cursor) if cursor else 0
            while True:
                if stop.is_set():
                    raise SyncCancelled()
                try:
                    batch = self._call(
                        lambda: client.get_messages(entity, limit=self.page_size, offset_id=offset), stop=stop
                    )
                    break
                except errors.FloodWaitError as exc:
                    if exc.seconds > self.flood_wait_limit:
                        raise
                    log.info("account sync: flood wait %s s", int(exc.seconds))
                    if stop.wait(exc.seconds):
                        raise SyncCancelled() from None
            batch = list(batch or [])
            rows = map_messages(batch)
            count += len(rows)
            self._set_dialog(index, messages=count)
            ids = [m.id for m in batch if m is not None and type(getattr(m, "id", None)) is int]
            following = str(min(ids)) if len(batch) >= self.page_size and ids and min(ids) > 1 else None
            return rows, following

        try:
            sync_history(db, account, peer, fetch, source=SYNC_SOURCE)
        except (SyncCancelled, errors.FloodWaitError, errors.UnauthorizedError):
            raise
        except errors.RPCError as exc:
            # One unreadable chat (left channel, private) does not stop the others.
            self._set_dialog(index, state="error", error=self._fail(exc))
            return
        self._set_dialog(index, state="done")
