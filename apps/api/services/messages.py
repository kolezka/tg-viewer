"""Query loaded messages data."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException

from api.models import MessageRow, MessagesPage
from api.state import AppState

Row = dict[str, Any]


def _ts(x: Row) -> int:
    ts = x.get("timestamp")
    return int(ts) if isinstance(ts, (int, float)) else 0


def _digest(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def _content_key(db: str, msg: Row) -> str:
    # Derived from the row's own fields, not its array position, so it survives
    # a snapshot reload. A lookup handle for this archive, not a Telegram id.
    media = msg.get("media") if isinstance(msg.get("media"), list) else []
    names = ",".join(str(m.get("filename", "")) for m in media if isinstance(m, dict))
    digest = _digest(f"{msg.get('outgoing')}\x1f{msg.get('text', '')}\x1f{names}")
    return f"{db}:t7:{msg.get('peer_id', '')}:{_ts(msg)}:{digest}"


@dataclass(slots=True)
class Entry:
    row: Row
    account: str
    key: str
    ts: int
    # Value matched against the peer_id filter: str(peer_id) for t7 rows, the
    # peer_ref without its "p" prefix for FTS rows (None when it has none).
    peer: str | None
    searchable: str


@dataclass
class MessageIndex:
    """Every account's rows for one loaded snapshot, deduped, keyed and sorted.

    Built once per snapshot object. Everything that depends only on the source
    rows (FTS dedup, content keys, occurrence suffixes, newest timestamp) is
    computed here; request filters run over `entries` afterwards.
    """

    snapshot: Row
    entries: list[Entry]  # stable ascending by timestamp
    catalogs: dict[str, dict[str, Row]]
    latest: dict[str, int]

    @classmethod
    def build(cls, snapshot: Row) -> MessageIndex:
        entries: list[Entry] = []
        catalogs: dict[str, dict[str, Row]] = {}
        latest: dict[str, int] = {}
        for db, data in snapshot.get("databases", {}).items():
            catalogs[db] = {c["filename"]: c for c in data.get("media_catalog", []) if c.get("filename")}
            t7_keys: set[tuple[str, str]] = set()
            seen_keys: dict[str, int] = {}
            newest = 0
            for msg in data.get("messages", []):
                ts = _ts(msg)
                newest = max(newest, ts)
                key = _content_key(db, msg)
                # Byte-identical rows get an occurrence suffix in load order.
                n = seen_keys.get(key, 0)
                seen_keys[key] = n + 1
                if n:
                    key = f"{key}~{n}"
                text = msg.get("text", "")
                pid = msg.get("peer_id", "")
                if text:
                    t7_keys.add((str(pid), text))
                    # FTS peer_refs drop the namespace hi-word; key on the bare id too.
                    if isinstance(pid, int):
                        t7_keys.add((str(pid & 0xFFFFFFFF), text))
                # Search text and peer labels, not the serialized dict (structural noise).
                hay = " ".join(str(msg.get(k, "")) for k in ("text", "peer_name", "peer_username")).lower()
                entries.append(Entry(msg, db, key, ts, str(pid), hay))
            latest[db] = newest

            for fts_msg in data.get("messages_fts", []):
                ref = str(fts_msg.get("peer_ref", ""))
                fts_text = fts_msg.get("text", "")
                peer_str = ref.lstrip("p")
                if (peer_str, fts_text) in t7_keys:
                    continue
                fts_id = fts_msg.get("fts_id")
                ident = fts_id if fts_id is not None else _digest(f"{ref}\x1f{fts_text}")
                row = {
                    "text": fts_text,
                    "peer_id": peer_str,
                    "source": "fts",
                    "fts_id": fts_id,
                    "msg_ref": fts_msg.get("msg_ref", ""),
                    "timestamp": 0,
                    "outgoing": None,
                }
                peer = ref[1:] if ref.startswith("p") else None
                entries.append(Entry(row, db, f"{db}:fts:{ident}", 0, peer, fts_text.lower()))

        entries.sort(key=lambda e: e.ts)
        return cls(snapshot, entries, catalogs, latest)

    def materialize(self, entry: Entry) -> MessageRow:
        # Copy so loaded data is never mutated.
        row = dict(entry.row, _database=entry.account, _account=entry.account, key=entry.key)
        # media_type / mime_type only live in media_catalog.json, but the inline
        # tile needs them to choose <img> or <video> (secret-chat files have no extension).
        inline = row.get("media")
        if isinstance(inline, list) and inline:
            catalog = self.catalogs.get(entry.account, {})
            media: list[Any] = []
            for mi in inline:
                if isinstance(mi, dict) and (cat := catalog.get(mi.get("filename") or "")):
                    mi = {
                        **mi,
                        "media_type": mi.get("media_type") or cat.get("media_type"),
                        "mime_type": mi.get("mime_type") or cat.get("mime_type"),
                    }
                media.append(mi)
            row["media"] = media
        return MessageRow(**row)


def _index(state: AppState) -> MessageIndex:
    snapshot = state.telegram_data
    with state._message_lock:
        index = state._message_index
        if index is None or index.snapshot is not snapshot:
            index = state._message_index = MessageIndex.build(snapshot)
        return index


def list_messages(
    state: AppState,
    *,
    page: int,
    per_page: int,
    database: str,
    search: str,
    peer_id: str,
    since: int | None = None,
    until: int | None = None,
    order: str = "desc",
    offset: int | None = None,
    anchor: str = "",
) -> MessagesPage:
    index = _index(state)
    needle = search.lower()
    peer_id_set: set[str] = {p for p in peer_id.split(",") if p} if peer_id else set()
    dated = since is not None or until is not None

    def keep(e: Entry) -> bool:
        if database and e.account != database:
            return False
        if peer_id_set and e.peer not in peer_id_set:
            return False
        # FTS rows carry no time, so any date filter excludes them.
        if dated and (not e.ts or (since is not None and e.ts < since) or (until is not None and e.ts > until)):
            return False
        return not needle or needle in e.searchable

    if database or peer_id_set or dated or needle:
        selected = [e for e in index.entries if keep(e)]
    else:
        selected = index.entries
    # Descending is the exact reverse of the stable ascending order, so offsets map 1:1.
    if order == "desc":
        selected = selected[::-1]

    total = len(selected)
    peer_totals: dict[str, int] = {}
    for e in selected:
        k = str(e.row.get("peer_id", ""))
        peer_totals[k] = peer_totals.get(k, 0) + 1
    anchor_offset: int | None = None
    if anchor:
        anchor_offset = next((i for i, e in enumerate(selected) if e.key == anchor), None)
        if anchor_offset is None:
            raise HTTPException(status_code=404, detail="Unknown or stale message key")
        if offset is None:
            offset = max(0, anchor_offset - per_page // 2)

    start = offset if offset is not None else (page - 1) * per_page
    accounts = [database] if database else list(index.latest)
    latest = max((index.latest.get(a, 0) for a in accounts), default=0)

    return MessagesPage(
        messages=[index.materialize(e) for e in selected[start : start + per_page]],
        total=total,
        page=start // per_page + 1,
        per_page=per_page,
        total_pages=(total + per_page - 1) // per_page if per_page else 1,
        offset=start,
        anchor_offset=anchor_offset,
        latest_timestamp=latest or None,
        peer_totals=peer_totals,
    )
