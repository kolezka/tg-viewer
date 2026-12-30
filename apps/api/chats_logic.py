"""Pure compute_chats function shared by /api/chats and /api/stats."""
from __future__ import annotations

from typing import Any

from api.online_archive import EMPTY, OnlineSnapshot, chat_peer, online_chat_id, online_db, peer_kind
from api.peer import peer_type
from api.state import AppState


def compute_chats(
    state: AppState,
    *,
    search: str = "",
    type_filter: str = "",
    user_id: str = "",
    ids: str = "",
    since: int | None = None,
    until: int | None = None,
    source: str = "",
    online: OnlineSnapshot = EMPTY,
) -> list[dict[str, Any]]:
    chats: dict[str, dict[str, Any]] = {}

    fts_peer_refs: set = set()
    bots: set[str] = set()
    for db_data in state.databases.values():
        for m in db_data.get("messages_fts", []):
            ref = str(m.get("peer_ref", ""))
            fts_peer_refs.add(ref.lstrip("p"))
        for peer in db_data.get("peers", []):
            if peer.get("is_bot"):
                bots.add(str(peer.get("id", "")))

    def _has_fts(ids: list[str]) -> bool:
        # FTS peer_refs are bare ids; conversation ids may be namespaced
        # composites (namespace<<32 | id), so compare both forms.
        for aid in ids:
            if aid in fts_peer_refs:
                return True
            try:
                if str(int(aid) & 0xFFFFFFFF) in fts_peer_refs:
                    return True
            except (TypeError, ValueError):
                pass
        return False

    def _resolve_type(pid: int | str | None, all_ids: list[str]) -> str:
        base = peer_type(pid) if isinstance(pid, int) else "other"
        if base == "user" and any(aid in bots for aid in all_ids):
            return "bot"
        return base

    for db_name, db_data in state.databases.items():
        conversations = db_data.get("conversations", [])
        if conversations:
            for conv in conversations:
                chat_id = str(conv.get("peer_id", ""))
                all_ids = [str(x) for x in conv.get("all_peer_ids", [])] or (
                    [chat_id] if chat_id else []
                )
                if chat_id and chat_id not in chats:
                    pid = conv.get("peer_id") or 0
                    has_fts = _has_fts(all_ids)
                    chats[chat_id] = {
                        "id": chat_id,
                        "all_peer_ids": all_ids,
                        "name": conv.get("peer_name") or f"Chat {chat_id}",
                        "username": conv.get("peer_username") or "",
                        "type": _resolve_type(pid, all_ids),
                        "has_fts": has_fts,
                        "message_count": conv.get("message_count", 0),
                        "last_message": conv.get("last_message"),
                        "databases": [db_name],
                    }
                elif chat_id and chat_id in chats:
                    chats[chat_id]["message_count"] += conv.get("message_count", 0)
                    chats[chat_id]["databases"].append(db_name)
            continue

        # Legacy path (no conversations_index.json)
        for msg in db_data.get("messages", []):
            chat_id = None
            chat_name = None
            for field in ["chat_id", "peer_id", "dialog_id", "from_id", "to_id"]:
                if field in msg and msg[field]:
                    chat_id = str(msg[field])
                    break
            for field in ["chat_title", "peer_name", "from_name", "title"]:
                if field in msg and msg[field]:
                    chat_name = str(msg[field])
                    break
            if not chat_id:
                continue
            if chat_id not in chats:
                pid = msg.get("peer_id") or 0
                chats[chat_id] = {
                    "id": chat_id,
                    "all_peer_ids": [chat_id],
                    "name": chat_name or f"Chat {chat_id}",
                    "username": msg.get("peer_username") or "",
                    "type": _resolve_type(pid, [chat_id]),
                    "has_fts": _has_fts([chat_id]),
                    "message_count": 0,
                    "last_message": None,
                    "databases": [db_name],
                }
            chats[chat_id]["message_count"] += 1
            if db_name not in chats[chat_id]["databases"]:
                chats[chat_id]["databases"].append(db_name)
            msg_time = msg.get("timestamp", msg.get("date", 0))
            if not chats[chat_id]["last_message"] or msg_time > chats[chat_id]["last_message"]:
                chats[chat_id]["last_message"] = msg_time

    for c in chats.values():
        c["origin"] = "local"
    # Online conversations join a local one only on an exact peer id match.
    online_peer_of: dict[tuple[str, str], str] = {}
    if online.messages:
        local_ids = online.mergeable_peers(state.telegram_data)
        by_peer = {pid: c for c in chats.values() for pid in c["all_peer_ids"]}
        for (account, peer), (count, last) in online.conversations.items():
            pv = online_peer_of[(account, peer)] = chat_peer(account, peer, local_ids)
            title, kind = online.titles.get((account, peer), ("", None))
            local = by_peer.get(pv)
            if local is None:
                local = chats.get(pv)
            if local is not None:
                local["origin"] = "both"
                local.setdefault("online_ids", []).append(online_chat_id(account, peer))
                local["message_count"] += count
                local["online_count"] = local.get("online_count", 0) + count
                local["databases"].append(online_db(account))
                prev = local.get("last_message")
                if last and (not isinstance(prev, (int, float)) or last > prev):
                    local["last_message"] = last
                continue
            chats[pv] = {
                "id": pv,
                "all_peer_ids": [pv],
                "name": title or f"Online chat {peer}",
                "username": "",
                "type": kind if kind in ("user", "group", "channel") else peer_kind(peer),
                "has_fts": False,
                "message_count": count,
                "online_count": count,
                "last_message": last,
                "databases": [online_db(account)],
                "origin": "online",
            }

    if source == "local":
        chats = {cid: c for cid, c in chats.items() if c["origin"] != "online"}
    elif source == "online":
        chats = {cid: c for cid, c in chats.items() if c["origin"] != "local"}

    needle = search.lower()
    if needle:
        chats = {
            cid: c
            for cid, c in chats.items()
            if needle in (c.get("name") or "").lower()
            or needle in (c.get("username") or "").lower()
            or needle in cid
        }

    # Comma-separated types are OR-ed; "fts" means the chat has recovered FTS text.
    wanted = {t for t in type_filter.split(",") if t}
    if wanted:
        chats = {
            cid: c
            for cid, c in chats.items()
            if c["type"] in wanted or ("fts" in wanted and c["has_fts"])
        }

    if ids:
        wanted_ids = {i for i in ids.split(",") if i}
        chats = {cid: c for cid, c in chats.items()
                 if cid in wanted_ids or not wanted_ids.isdisjoint(c.get("online_ids", ()))}

    if since is not None or until is not None:
        # Require a dated message from the selected source inside the inclusive range.
        active: set[str] = set()
        for db_data in state.databases.values() if source != "online" else ():
            for msg in db_data.get("messages", []):
                ts = msg.get("timestamp")
                if not isinstance(ts, (int, float)) or not ts:
                    continue
                if (since is None or ts >= since) and (until is None or ts <= until):
                    active.add(str(msg.get("peer_id", "")))
        for m in online.messages if source != "local" else ():
            if m.date and (since is None or m.date >= since) and (until is None or m.date <= until):
                active.add(online_peer_of[(m.account, m.peer)])
        chats = {
            cid: c for cid, c in chats.items() if any(a in active for a in c["all_peer_ids"])
        }

    if user_id:
        user_name = None
        for db_data in state.databases.values():
            for peer in db_data.get("peers", []):
                if str(peer.get("id", "")) == user_id:
                    user_name = peer.get("first_name", "")
                    if peer.get("last_name"):
                        user_name = f"{user_name} {peer['last_name']}"
                    break
            if user_name:
                break
        if user_name:
            n = user_name.lower()
            chats = {
                cid: c
                for cid, c in chats.items()
                if n in (c.get("name") or "").lower()
            }

    return sorted(chats.values(), key=lambda x: x.get("message_count", 0), reverse=True)
