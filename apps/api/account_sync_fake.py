"""Synthetic Telegram client for tests and browser checks. No network, no real account.

Implements the subset of telethon.TelegramClient that api.account_sync calls,
raising Telethon's own error classes so the error mapping is exercised. All
dialogs and messages are invented. Selected in a running server only through
TG_VIEWER_TEST_FAKE_TELEGRAM (see api.account_sync.client_factory_from_env).

Live updates: send, edit and delete change the world and, like Telegram,
deliver an event to every connected client that registered handlers.
drop_connection and auto_reconnect simulate a lost connection: messages sent
while it is down produce no event and must be caught up by message id.
"""
from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from telethon import errors, events

AUTH_MARKER = "fake-telegram-session:authorized\n"


@dataclass
class FakeDialog:
    id: int
    name: str
    message_ids: list[int]

    @property
    def entity(self):
        return SimpleNamespace(id=self.id)


@dataclass
class FakeTelegramWorld:
    """One synthetic Telegram: an account, its dialogs and the scripted failures."""

    api_hash: str = "0123456789abcdef0123456789abcdef"
    code: str = "12345"
    password: str | None = None
    me_id: int = 4242
    first_name: str = "Fixture"
    last_name: str = "Owner"
    dialogs: list[FakeDialog] = field(default_factory=list)
    # peer id -> flood wait seconds, raised once on that dialog's next page
    flood_once: dict[int, int] = field(default_factory=dict)
    # peer id -> an RPC error raised on every page of that dialog
    broken: dict[int, Exception] = field(default_factory=dict)
    page_delay: float = 0.0
    revoked: bool = False
    calls: list[tuple] = field(default_factory=list)
    clients: list["FakeTelegramClient"] = field(default_factory=list)
    # (peer, message id) -> current text when it differs from text(); edits land here
    texts: dict[tuple[int, int], str] = field(default_factory=dict)
    # (peer, message id) -> {"kind", "name", "size", "mime"} for media messages
    media: dict[tuple[int, int], dict] = field(default_factory=dict)
    # catch_up raises while True (Telegram refused the difference)
    catch_up_fails: bool = False
    # connect raises this many more times (reconnect attempts fail)
    connect_failures: int = 0
    # Browser demo: seconds between synthetic new messages while listening (0 = off)
    live_interval: float = 0.0

    def factory(self, session_path: Path, api_id: int, api_hash: str) -> "FakeTelegramClient":
        client = FakeTelegramClient(self, Path(session_path), api_id, api_hash)
        self.clients.append(client)
        return client

    def text(self, peer: int, msg_id: int) -> str:
        return self.texts.get((peer, msg_id), f"synthetic message {msg_id} in chat {peer}")

    def dialog(self, peer: int) -> FakeDialog:
        return next(d for d in self.dialogs if d.id == peer)

    def message(self, peer: int, msg_id: int) -> SimpleNamespace:
        edited = (peer, msg_id) in self.texts
        msg = SimpleNamespace(
            id=msg_id,
            message=self.text(peer, msg_id),
            date=datetime.fromtimestamp(1_700_000_000 + 60 * msg_id, tz=timezone.utc),
            edit_date=datetime.fromtimestamp(1_800_000_000 + msg_id, tz=timezone.utc) if edited else None,
            out=msg_id % 3 == 0,
            media=None,
            file=None,
        )
        media = self.media.get((peer, msg_id))
        if media:
            msg.media = type("MessageMediaDocument" if media["kind"] != "photo" else "MessageMediaPhoto", (), {})()
            setattr(msg, media["kind"], True)
            msg.file = SimpleNamespace(name=media.get("name"), size=media.get("size"), mime_type=media.get("mime"))
        return msg

    def _listening(self) -> list["FakeTelegramClient"]:
        return [c for c in self.clients if c.connected and c.handlers]

    # ── live changes (call from the test thread) ──────────────────────────

    def send(self, peer: int, msg_id: int, text: str | None = None, *, media: dict | None = None) -> None:
        self.dialog(peer).message_ids.append(msg_id)
        if text is not None:
            self.texts[(peer, msg_id)] = text
        if media:
            self.media[(peer, msg_id)] = media
        for client in self._listening():
            client.emit("new", SimpleNamespace(chat_id=peer, message=self.message(peer, msg_id)))

    def edit(self, peer: int, msg_id: int, text: str) -> None:
        self.texts[(peer, msg_id)] = text
        for client in self._listening():
            client.emit("edit", SimpleNamespace(chat_id=peer, message=self.message(peer, msg_id)))

    def delete(self, peer: int, msg_ids: list[int], *, with_chat: bool = True) -> None:
        """with_chat=False is Telegram's UpdateDeleteMessages for private chats and basic groups."""
        dialog = self.dialog(peer)
        dialog.message_ids = [i for i in dialog.message_ids if i not in msg_ids]
        for client in self._listening():
            client.emit("delete", SimpleNamespace(chat_id=peer if with_chat else None, deleted_ids=list(msg_ids)))

    def drop_connection(self) -> None:
        """The socket dies; events stop until the run reconnects and catches up."""
        for client in self.clients:
            client.connected = False

    def auto_reconnect(self) -> None:
        """Telethon's own reconnect: the socket is back, nothing was caught up yet."""
        for client in self.clients:
            if client.handlers and not client.connected and client.loop is not None:
                client.connected = True
                if client.on_auto_reconnect is not None:
                    client.loop.call_soon_threadsafe(client.on_auto_reconnect)

    @classmethod
    def browser_demo(cls) -> "FakeTelegramWorld":
        # Login code 12345, 2FA password "fixture-password". Pages are slowed so progress is visible.
        return cls(
            password="fixture-password",
            page_delay=0.4,
            dialogs=[
                FakeDialog(101, "Fixture friend", list(range(1, 321))),
                FakeDialog(-1002, "Fixture group", list(range(1, 181))),
                FakeDialog(-1003, "Fixture channel", list(range(1, 451))),
            ],
            media={(101, 320): {"kind": "photo", "name": None, "size": 48213, "mime": "image/jpeg"},
                   (101, 319): {"kind": "document", "name": "fixture-notes.pdf", "size": 1200, "mime": "application/pdf"}},
            live_interval=5.0,
        )


class FakeTelegramClient:
    def __init__(self, world: FakeTelegramWorld, session_path: Path, api_id: int, api_hash: str):
        self.world = world
        self.session_path = session_path
        self.api_id = api_id
        self.api_hash = api_hash
        self.connected = False
        self._code_hash: str | None = None
        self._awaiting_password = False
        self.handlers: list[tuple[str, object]] = []
        self.loop: asyncio.AbstractEventLoop | None = None
        self.on_auto_reconnect = None
        self._live_thread: threading.Thread | None = None

    def add_event_handler(self, callback, event) -> None:
        # MessageEdited subclasses NewMessage: test it first.
        if isinstance(event, events.MessageEdited):
            kind = "edit"
        elif isinstance(event, events.NewMessage):
            kind = "new"
        elif isinstance(event, events.MessageDeleted):
            kind = "delete"
        else:
            raise TypeError("unsupported fake event")
        self.handlers.append((kind, callback))

    def emit(self, kind: str, event) -> None:
        """Run the matching handlers on the client's loop and wait for them."""
        for handler_kind, callback in self.handlers:
            if handler_kind == kind:
                asyncio.run_coroutine_threadsafe(callback(event), self.loop).result(5)

    def is_connected(self) -> bool:
        return self.connected

    async def catch_up(self):
        self._record("catch_up")
        if self.world.catch_up_fails:
            raise ConnectionError("synthetic catch-up failure")

    def _demo_traffic(self) -> None:
        # Browser demo only: a new message every live_interval seconds while connected.
        dialog = self.world.dialogs[0]
        while True:
            threading.Event().wait(self.world.live_interval)
            if not self.connected:
                return
            self.world.send(dialog.id, max(dialog.message_ids, default=0) + 1, "synthetic live message")

    def _record(self, *call):
        self.world.calls.append(call)

    async def connect(self):
        self._record("connect")
        if self.world.connect_failures > 0:
            self.world.connect_failures -= 1
            raise ConnectionError("synthetic connect failure")
        self.loop = asyncio.get_running_loop()
        self.connected = True
        if self.world.live_interval and self.handlers and self._live_thread is None:
            self._live_thread = threading.Thread(target=self._demo_traffic, name="fake-telegram-live", daemon=True)
            self._live_thread.start()

    async def disconnect(self):
        self._record("disconnect")
        self.connected = False

    async def is_user_authorized(self):
        self._record("is_user_authorized")
        try:
            marked = self.session_path.read_text() == AUTH_MARKER
        except OSError:
            return False
        return marked and not self.world.revoked

    async def send_code_request(self, phone):
        self._record("send_code_request")
        if self.api_hash != self.world.api_hash:
            raise errors.ApiIdInvalidError(request=None)
        self._code_hash = "fake-code-hash"
        return SimpleNamespace(phone_code_hash=self._code_hash)

    async def sign_in(self, phone=None, code=None, *, password=None, phone_code_hash=None):
        self._record("sign_in", "password" if password is not None else "code")
        if password is not None:
            if not self._awaiting_password or password != self.world.password:
                raise errors.PasswordHashInvalidError(request=None)
        else:
            if phone_code_hash != self._code_hash:
                raise errors.PhoneCodeExpiredError(request=None)
            if code != self.world.code:
                raise errors.PhoneCodeInvalidError(request=None)
            if self.world.password is not None:
                self._awaiting_password = True
                raise errors.SessionPasswordNeededError(request=None)
        self.session_path.write_text(AUTH_MARKER)
        return await self.get_me()

    async def get_me(self):
        return SimpleNamespace(id=self.world.me_id, first_name=self.world.first_name, last_name=self.world.last_name)

    async def get_dialogs(self, limit=None):
        self._record("get_dialogs")
        return list(self.world.dialogs)

    async def get_messages(self, entity, limit, *, offset_id=0, min_id=0):
        peer = getattr(entity, "id", entity)
        self._record("get_messages", peer, offset_id, min_id)
        if self.world.page_delay:
            await asyncio.sleep(self.world.page_delay)
        if peer in self.world.broken:
            raise self.world.broken[peer]
        if peer in self.world.flood_once:
            raise errors.FloodWaitError(request=None, capture=self.world.flood_once.pop(peer))
        if not self.connected:
            raise ConnectionError("synthetic client is disconnected")
        dialog = self.world.dialog(peer)
        older = sorted((i for i in dialog.message_ids if (not offset_id or i < offset_id) and i > min_id), reverse=True)
        return [self.world.message(peer, i) for i in older[:limit]]

    async def log_out(self):
        self._record("log_out")
        self.world.revoked = True
        self.session_path.unlink(missing_ok=True)
        self.connected = False  # Telethon's log_out disconnects too
        return True
