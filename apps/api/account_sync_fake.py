"""Synthetic Telegram client for tests and browser checks. No network, no real account.

Implements the subset of telethon.TelegramClient that api.account_sync calls,
raising Telethon's own error classes so the error mapping is exercised. All
dialogs and messages are invented. Selected in a running server only through
TG_VIEWER_TEST_FAKE_TELEGRAM (see api.account_sync.client_factory_from_env).
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

from telethon import errors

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

    def factory(self, session_path: Path, api_id: int, api_hash: str) -> "FakeTelegramClient":
        client = FakeTelegramClient(self, Path(session_path), api_id, api_hash)
        self.clients.append(client)
        return client

    def text(self, peer: int, msg_id: int) -> str:
        return f"synthetic message {msg_id} in chat {peer}"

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

    def _record(self, *call):
        self.world.calls.append(call)

    async def connect(self):
        self._record("connect")
        self.connected = True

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

    async def get_messages(self, entity, limit, *, offset_id=0):
        peer = getattr(entity, "id", entity)
        self._record("get_messages", peer, offset_id)
        if self.world.page_delay:
            await asyncio.sleep(self.world.page_delay)
        if peer in self.world.broken:
            raise self.world.broken[peer]
        if peer in self.world.flood_once:
            raise errors.FloodWaitError(request=None, capture=self.world.flood_once.pop(peer))
        dialog = next(d for d in self.world.dialogs if d.id == peer)
        older = sorted((i for i in dialog.message_ids if not offset_id or i < offset_id), reverse=True)
        return [SimpleNamespace(id=i, message=self.world.text(peer, i)) for i in older[:limit]]

    async def log_out(self):
        self._record("log_out")
        self.world.revoked = True
        self.session_path.unlink(missing_ok=True)
        return True
