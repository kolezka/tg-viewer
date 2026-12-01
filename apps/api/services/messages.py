"""Query loaded messages data."""

from __future__ import annotations

import hashlib
from typing import Any

from fastapi import HTTPException

from api.models import MessageRow, MessagesPage
from api.state import AppState


def _ts(x: dict[str, Any]) -> int:
    ts = x.get("timestamp")
    return int(ts) if isinstance(ts, (int, float)) else 0


def _digest(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()[:12]


def _content_key(db: str, msg: dict[str, Any]) -> str:
    # Derived from the row's own fields, not its array position, so it survives
    # a snapshot reload. A lookup handle for this archive, not a Telegram id.
    media = msg.get("media") if isinstance(msg.get("media"), list) else []
    names = ",".join(str(m.get("filename", "")) for m in media if isinstance(m, dict))
    digest = _digest(f"{msg.get('outgoing')}\x1f{msg.get('text', '')}\x1f{names}")
    return f"{db}:t7:{msg.get('peer_id', '')}:{_ts(msg)}:{digest}"


def _enrich_media(msg: dict[str, Any], catalog: dict[str, dict[str, Any]]) -> None:
    # media_type / mime_type only live in media_catalog.json, but the inline
    # tile needs them to choose <img> or <video> (secret-chat files have no extension).
    inline = msg.get("media")
    if not isinstance(inline, list) or not inline:
        return
    enriched: list[Any] = []
    for mi in inline:
        if isinstance(mi, dict):
            cat = catalog.get(mi.get("filename") or "")
            if cat:
                mi = {
                    **mi,
                    "media_type": mi.get("media_type") or cat.get("media_type"),
                    "mime_type": mi.get("mime_type") or cat.get("mime_type"),
                }
        enriched.append(mi)
    msg["media"] = enriched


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
    needle = search.lower()
    peer_id_set: set[str] = {p for p in peer_id.split(",") if p} if peer_id else set()
    dated = since is not None or until is not None

    def in_range(ts: int) -> bool:
        # FTS rows carry no time, so any date filter excludes them.
        if not dated:
            return True
        if not ts:
            return False
        return (since is None or ts >= since) and (until is None or ts <= until)

    all_messages: list[dict[str, Any]] = []
    latest = 0
    db_keys = [database] if database else list(state.databases.keys())

    for db in db_keys:
        db_data = state.databases.get(db, {})
        catalog = {e["filename"]: e for e in db_data.get("media_catalog", []) if e.get("filename")}
        t7_keys: set[tuple[str, str]] = set()
        seen_keys: dict[str, int] = {}

        for msg in db_data.get("messages", []):
            ts = _ts(msg)
            latest = max(latest, ts)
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

            if peer_id_set and str(pid) not in peer_id_set:
                continue
            if not in_range(ts):
                continue
            # Search text and peer labels, not the serialized dict (structural noise).
            if needle:
                hay = " ".join(str(msg.get(k, "")) for k in ("text", "peer_name", "peer_username")).lower()
                if needle not in hay:
                    continue

            annotated = {**msg, "_database": db, "_account": db, "key": key}
            _enrich_media(annotated, catalog)
            all_messages.append(annotated)

        fts_peer_refs = {f"p{pid}" for pid in peer_id_set}
        for fts_msg in db_data.get("messages_fts", []):
            ref = str(fts_msg.get("peer_ref", ""))
            if fts_peer_refs and ref not in fts_peer_refs:
                continue
            fts_text = fts_msg.get("text", "")
            peer_str = ref.lstrip("p")
            if (peer_str, fts_text) in t7_keys:
                continue
            if not in_range(0):
                continue
            if needle and needle not in fts_text.lower():
                continue
            fts_id = fts_msg.get("fts_id")
            ident = fts_id if fts_id is not None else _digest(f"{ref}\x1f{fts_text}")
            all_messages.append(
                {
                    "text": fts_text,
                    "peer_id": peer_str,
                    "source": "fts",
                    "fts_id": fts_id,
                    "msg_ref": fts_msg.get("msg_ref", ""),
                    "timestamp": 0,
                    "outgoing": None,
                    "_database": db,
                    "_account": db,
                    "key": f"{db}:fts:{ident}",
                }
            )

    # Stable ascending sort; descending is its exact reverse so offsets map 1:1.
    all_messages.sort(key=_ts)
    if order == "desc":
        all_messages.reverse()

    total = len(all_messages)
    peer_totals: dict[str, int] = {}
    for m in all_messages:
        k = str(m.get("peer_id", ""))
        peer_totals[k] = peer_totals.get(k, 0) + 1
    anchor_offset: int | None = None
    if anchor:
        anchor_offset = next((i for i, m in enumerate(all_messages) if m["key"] == anchor), None)
        if anchor_offset is None:
            raise HTTPException(status_code=404, detail="Unknown or stale message key")
        if offset is None:
            offset = max(0, anchor_offset - per_page // 2)

    start = offset if offset is not None else (page - 1) * per_page
    paginated = all_messages[start : start + per_page]

    return MessagesPage(
        messages=[MessageRow(**m) for m in paginated],
        total=total,
        page=start // per_page + 1,
        per_page=per_page,
        total_pages=(total + per_page - 1) // per_page if per_page else 1,
        offset=start,
        anchor_offset=anchor_offset,
        latest_timestamp=latest or None,
        peer_totals=peer_totals,
    )
