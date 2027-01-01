"""Read side of the Telegram account archive (the "online" source).

The account sync writes `<settings dir>/telegram-account/archive.sqlite3`. This
module loads it read-only into an immutable snapshot that the message index,
chat list and stats use next to the local Postbox export. Reads tolerate tables
and columns a newer writer adds (dates, deletion marks, peer titles) and a
missing file (empty source). A file that is not an archive, or an archive of an
unknown version, is an explicit error state, never an empty source.

Merge rule: with a single account on each side, an online conversation joins
a local one only when its Telegram dialog id maps to a listed Postbox peer.
Otherwise it stays a separate conversation with id `online:<account>:<peer>`.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any
from uuid import uuid4

from tg_core.archive_store import _APPLICATION_ID

log = logging.getLogger(__name__)

# Versions whose `messages` table this reader understands (2: backfill only,
# 3: adds message_meta / message_deletions / peers next to it).
READABLE_VERSIONS = frozenset({2, 3})
ORIGIN_LOCAL = "local"
ORIGIN_ONLINE = "online"
_CHANNEL_BASE = 10**12


def online_db(account: str) -> str:
    """Database label of one synced account (the `_database` of its rows)."""
    return f"online:{account}"


def message_key(account: str, peer: str, message_id: int) -> str:
    return f"online:{account}:{peer}:{message_id}"


def online_chat_id(account: str, peer: str) -> str:
    return f"online:{account}:{peer}"


def postbox_peer_id(peer: str) -> int | None:
    """Postbox peer id of a Telethon marked dialog id, None when unknown.

    Users keep their id (only 32-bit ids, the namespace of larger ones is not
    pinned down); basic groups -id map to namespace 1, channels -100id to 2.
    """
    try:
        n = int(peer)
    except (TypeError, ValueError):
        return None
    if 0 < n < 2**32:
        return n
    if -_CHANNEL_BASE < n < 0 and -n < 2**32:
        return (1 << 32) | -n
    if n <= -_CHANNEL_BASE and 0 < -n - _CHANNEL_BASE < 2**32:
        return (2 << 32) | (-n - _CHANNEL_BASE)
    return None


def local_peer_ids(snapshot: dict[str, Any]) -> frozenset[str]:
    """Every conversation peer id of the loaded local export, as strings."""
    ids: set[str] = set()
    for data in snapshot.get("databases", {}).values():
        conversations = data.get("conversations") or []
        if conversations:
            for conv in conversations:
                ids.update(str(x) for x in conv.get("all_peer_ids") or [])
                if conv.get("peer_id"):
                    ids.add(str(conv["peer_id"]))
        else:
            ids.update(str(m["peer_id"]) for m in data.get("messages", []) if m.get("peer_id"))
    return frozenset(ids)


def chat_peer(account: str, peer: str, local_ids: frozenset[str]) -> str:
    """Conversation peer value of an online row: the local id on a match."""
    pid = postbox_peer_id(peer)
    if pid is not None and str(pid) in local_ids:
        return str(pid)
    return online_chat_id(account, peer)


def peer_kind(peer: str) -> str:
    try:
        n = int(peer)
    except (TypeError, ValueError):
        return "other"
    if n > 0:
        return "user"
    return "channel" if n <= -_CHANNEL_BASE else "group"


@dataclass(frozen=True)
class OnlineMessage:
    account: str
    peer: str
    message_id: int
    text: str
    observed_at: int
    date: int | None = None
    outgoing: bool | None = None
    deleted_at: int | None = None
    edit_date: int | None = None
    prior_versions: tuple[tuple[str, int], ...] = ()
    media_type: str | None = None

    @property
    def key(self) -> str:
        return message_key(self.account, self.peer, self.message_id)

    @property
    def edited(self) -> bool:
        return bool(self.prior_versions) or self.edit_date is not None

    def row(self, peer_value: str) -> dict[str, Any]:
        row: dict[str, Any] = {
            "text": self.text,
            "peer_id": peer_value,
            "timestamp": self.date or 0,
            "outgoing": self.outgoing,
            "origin": ORIGIN_ONLINE,
            "message_id": self.message_id,
            "online_peer": self.peer,
            "deleted": self.deleted_at is not None,
            "deleted_at": self.deleted_at,
            "edited": self.edited,
            "prior_versions": [{"text": t, "observed_at": at} for t, at in self.prior_versions],
            "observed_at": self.observed_at,
        }
        if self.media_type:
            row["media_type"] = self.media_type
        return row


@dataclass(frozen=True)
class OnlineSnapshot:
    """One read of the archive file. `state`: absent, ok or error."""

    state: str
    error: str = ""
    messages: tuple[OnlineMessage, ...] = ()
    titles: dict[tuple[str, str], tuple[str, str | None]] = field(default_factory=dict)

    # Opaque identity for this read, including repeat edits with unchanged counts.
    revision: str = field(default_factory=lambda: uuid4().hex, compare=False)

    def mergeable_peers(self, snapshot: dict[str, Any]) -> frozenset[str]:
        # Peer ids identify the other participant, not the account owner.
        # Only join a single-source pair; never collapse two accounts' threads.
        if len(snapshot.get("databases", {})) != 1 or len(self._status["accounts"]) != 1:
            return frozenset()
        return local_peer_ids(snapshot)

    @cached_property
    def conversations(self) -> dict[tuple[str, str], tuple[int, int | None]]:
        """(account, peer) -> (message count, newest date or None)."""
        out: dict[tuple[str, str], tuple[int, int | None]] = {}
        for m in self.messages:
            n, last = out.get((m.account, m.peer), (0, None))
            if m.date and (last is None or m.date > last):
                last = m.date
            out[(m.account, m.peer)] = (n + 1, last)
        return out

    @cached_property
    def _status(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "error": self.error,
            "messages": len(self.messages),
            "conversations": len(self.conversations),
            "deleted": sum(1 for m in self.messages if m.deleted_at is not None),
            "edited": sum(1 for m in self.messages if m.edited),
            "accounts": sorted({m.account for m in self.messages}),
        }

    def status(self) -> dict[str, Any]:
        # Polling the same immutable snapshot must not scan every row again.
        return {**self._status, "accounts": list(self._status["accounts"])}


EMPTY = OnlineSnapshot(state="absent")


def _columns(db: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in db.execute(f"PRAGMA table_info({table})")}


def _select(db: sqlite3.Connection, table: str, key: tuple[str, ...], wanted: tuple[str, ...]):
    """Rows of `table` with the wanted columns that exist (None for the rest)."""
    cols = _columns(db, table)
    if not set(key) <= cols:
        return []
    present = [c for c in wanted if c in cols]
    rows = db.execute(f"SELECT {', '.join(key + tuple(present))} FROM {table}").fetchall()
    out = []
    for r in rows:
        values = dict(zip(present, r[len(key):]))
        out.append((tuple(r[: len(key)]), {c: values.get(c) for c in wanted}))
    return out


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def read_archive(path: Path) -> OnlineSnapshot:
    if not path.is_file():
        return EMPTY
    try:
        db = sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=1)
    except sqlite3.Error as exc:
        return OnlineSnapshot(state="error", error=f"Online archive cannot be opened: {exc}")
    try:
        app_id = db.execute("PRAGMA application_id").fetchone()[0]
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if app_id != _APPLICATION_ID or version not in READABLE_VERSIONS:
            return OnlineSnapshot(
                state="error",
                error=f"Online archive has an unsupported format (application_id {app_id}, version {version}).",
            )
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "messages" not in tables or not {"account", "peer", "message_id", "text"} <= _columns(db, "messages"):
            return OnlineSnapshot(state="error", error="Online archive has no readable messages table.")
        k3 = ("account", "peer", "message_id")
        meta = dict(_select(db, "message_meta", k3, ("date", "outgoing", "edit_date", "media_type"))) \
            if "message_meta" in tables else {}
        deletions = dict(_select(db, "message_deletions", k3, ("observed_at",))) \
            if "message_deletions" in tables else {}
        prior: dict[tuple, list[tuple[str, int]]] = {}
        if "prior_observations" in tables and {"text", "observed_at", "sequence"} <= _columns(db, "prior_observations"):
            for a, p, mid, text, at in db.execute(
                "SELECT account, peer, message_id, text, observed_at FROM prior_observations ORDER BY sequence"
            ):
                prior.setdefault((a, p, mid), []).append((str(text), int(at or 0)))
        titles: dict[tuple[str, str], tuple[str, str | None]] = {}
        if "peers" in tables:
            for (a, p), v in _select(db, "peers", ("account", "peer"), ("title", "kind")):
                if v["title"]:
                    titles[(str(a), str(p))] = (str(v["title"]), v["kind"])
        observed = "observed_at" in _columns(db, "messages")
        messages: list[OnlineMessage] = []
        for a, p, mid, text, at in db.execute(
            f"SELECT account, peer, message_id, text, {'observed_at' if observed else '0'} FROM messages "
            "ORDER BY account, peer, message_id"
        ):
            k = (a, p, mid)
            m = meta.get(k, {})
            d = deletions.get(k)
            out = m.get("outgoing")
            messages.append(
                OnlineMessage(
                    account=str(a),
                    peer=str(p),
                    message_id=int(mid),
                    text=str(text or ""),
                    observed_at=int(at or 0),
                    date=_int(m.get("date")),
                    outgoing=None if out is None else bool(out),
                    deleted_at=None if d is None else int(d.get("observed_at") or 0),
                    edit_date=_int(m.get("edit_date")),
                    prior_versions=tuple(prior.get(k, ())),
                    media_type=m.get("media_type") or None,
                )
            )
        return OnlineSnapshot(state="ok", messages=tuple(messages), titles=titles)
    except (sqlite3.Error, ValueError, TypeError) as exc:
        return OnlineSnapshot(state="error", error=f"Online archive cannot be read: {exc}")
    finally:
        db.close()


class OnlineSource:
    """Holds the current snapshot; reloads when the file changes or on invalidate()."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()
        self._snapshot: OnlineSnapshot = EMPTY
        self._signature: tuple | None = None
        self._dirty = True

    def _stat(self) -> tuple:
        # The -wal file too: a WAL commit leaves the main file untouched.
        sig: list = []
        for p in (self.path, self.path.with_name(self.path.name + "-wal")):
            try:
                st = p.stat()
                sig.append((st.st_mtime_ns, st.st_size, st.st_ino))
            except OSError:
                sig.append(None)
        return tuple(sig)

    def invalidate(self) -> None:
        """Account sync hook: the archive changed, reread it on next access."""
        self._dirty = True

    def snapshot(self) -> OnlineSnapshot:
        with self._lock:
            sig = self._stat()
            if self._dirty or sig != self._signature:
                self._dirty = False
                self._signature = sig
                current = read_archive(self.path)
                # Listener heartbeats touch SQLite but do not change the view.
                if current != self._snapshot:
                    self._snapshot = current
                if self._snapshot.state == "error":
                    log.warning("%s", self._snapshot.error)
            return self._snapshot
