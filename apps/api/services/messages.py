"""Query loaded messages data."""

from __future__ import annotations

import hashlib
import heapq
from bisect import bisect_left, bisect_right
from dataclasses import dataclass, field
from itertools import islice
from typing import Any

from fastapi import HTTPException

from api.models import MessageRow, MessagesPage, OnlineStatus
from api.online_archive import EMPTY, ORIGIN_LOCAL, ORIGIN_ONLINE, OnlineSnapshot, chat_peer, local_peer_ids, online_db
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


def _fts_key(db: str, ref: str, msg_ref: Any, text: str) -> str:
    # Not the ft41_content rowid: it is an INTEGER PRIMARY KEY without
    # AUTOINCREMENT, so SQLite hands a freed id to the next row and a stale key
    # would open a different message after a reload.
    digest = _digest(f"{msg_ref}\x1f{text}")
    return f"{db}:fts:{ref}:{digest}"


def _unique(key: str, seen: dict[str, int]) -> str:
    # Byte-identical rows get an occurrence suffix in load order.
    n = seen.get(key, 0)
    seen[key] = n + 1
    return f"{key}~{n}" if n else key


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
    # Bucket in `peer_totals`: str(row["peer_id"]), which differs from `peer`
    # for FTS refs without a single "p" prefix.
    total_key: str
    pos: int = 0  # index in MessageIndex.entries


def _by_ts(e: Entry) -> int:
    return e.ts


def _by_pos(e: Entry) -> int:
    return e.pos


@dataclass(slots=True)
class Group:
    """Entries of one (account, peer filter value, totals bucket), ascending."""

    account: str
    total_key: str
    entries: list[Entry]


@dataclass
class MessageIndex:
    """Every account's rows for one loaded snapshot, deduped, keyed and sorted.

    Built once per snapshot object. Everything that depends only on the source
    rows (FTS dedup, content keys, occurrence suffixes, newest timestamp, per
    account and per peer runs, unfiltered peer totals) is computed here, so a
    page without a text search costs about its own size plus binary searches.
    """

    snapshot: Row
    entries: list[Entry]  # stable ascending by timestamp
    catalogs: dict[str, dict[str, Row]]
    latest: dict[str, int]
    online: OnlineSnapshot = EMPTY
    # Database labels of the synced online accounts (`online:<account>`).
    online_accounts: frozenset[str] = frozenset()
    by_key: dict[str, Entry] = field(default_factory=dict)
    by_account: dict[str, list[Entry]] = field(default_factory=dict)
    groups: list[Group] = field(default_factory=list)
    groups_by_peer: dict[str | None, list[Group]] = field(default_factory=dict)
    groups_by_account: dict[str, list[Group]] = field(default_factory=dict)
    totals: dict[str, int] = field(default_factory=dict)
    totals_by_account: dict[str, dict[str, int]] = field(default_factory=dict)

    @classmethod
    def build(cls, snapshot: Row, online: OnlineSnapshot = EMPTY) -> MessageIndex:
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
                key = _unique(_content_key(db, msg), seen_keys)
                text = msg.get("text", "")
                pid = msg.get("peer_id", "")
                if text:
                    t7_keys.add((str(pid), text))
                    # FTS peer_refs drop the namespace hi-word; key on the bare id too.
                    if isinstance(pid, int):
                        t7_keys.add((str(pid & 0xFFFFFFFF), text))
                # Search text and peer labels, not the serialized dict (structural noise).
                hay = " ".join(str(msg.get(k, "")) for k in ("text", "peer_name", "peer_username")).lower()
                entries.append(Entry(msg, db, key, ts, str(pid), hay, str(pid)))
            latest[db] = newest

            for fts_msg in data.get("messages_fts", []):
                ref = str(fts_msg.get("peer_ref", ""))
                fts_text = fts_msg.get("text", "")
                peer_str = ref.lstrip("p")
                if (peer_str, fts_text) in t7_keys:
                    continue
                fts_id = fts_msg.get("fts_id")
                key = _unique(_fts_key(db, ref, fts_msg.get("msg_ref", ""), fts_text), seen_keys)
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
                entries.append(Entry(row, db, key, 0, peer, fts_text.lower(), peer_str))

        # Online rows: keyed by Telegram ids, so keys survive any reload. They are
        # appended in (account, peer, message_id) order, which the stable sort
        # keeps for rows of equal date (and for undated rows of a v2 archive).
        online_accounts: set[str] = set()
        if online.messages:
            local_ids = local_peer_ids(snapshot)
            peers: dict[tuple[str, str], str] = {}
            for m in online.messages:
                db = online_db(m.account)
                online_accounts.add(db)
                pv = peers.get((m.account, m.peer))
                if pv is None:
                    pv = peers[(m.account, m.peer)] = chat_peer(m.account, m.peer, local_ids)
                title = online.titles.get((m.account, m.peer), ("", None))[0]
                row = m.row(pv)
                if title:
                    row["peer_name"] = title
                ts = m.date or 0
                latest[db] = max(latest.get(db, 0), ts)
                entries.append(Entry(row, db, m.key, ts, pv, f"{m.text} {title}".lower(), pv))

        entries.sort(key=_by_ts)
        index = cls(snapshot, entries, catalogs, latest, online, frozenset(online_accounts))
        index._link()
        return index

    def _link(self) -> None:
        group_map: dict[tuple[str, str | None, str], Group] = {}
        for pos, e in enumerate(self.entries):
            e.pos = pos
            self.by_key[e.key] = e
            self.by_account.setdefault(e.account, []).append(e)
            g = group_map.get((e.account, e.peer, e.total_key))
            if g is None:
                g = group_map[(e.account, e.peer, e.total_key)] = Group(e.account, e.total_key, [])
                self.groups.append(g)
                self.groups_by_peer.setdefault(e.peer, []).append(g)
                self.groups_by_account.setdefault(e.account, []).append(g)
            g.entries.append(e)
        for g in self.groups:
            n = len(g.entries)
            self.totals[g.total_key] = self.totals.get(g.total_key, 0) + n
            acct = self.totals_by_account.setdefault(g.account, {})
            acct[g.total_key] = acct.get(g.total_key, 0) + n

    def materialize(self, entry: Entry) -> MessageRow:
        # Copy so loaded data is never mutated.
        row = dict(entry.row, _database=entry.account, _account=entry.account, key=entry.key)
        row.setdefault("origin", ORIGIN_LOCAL)
        if row["origin"] == ORIGIN_ONLINE:
            row["prior_versions"] = list(row["prior_versions"])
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


# A half-open slice [lo, hi) of a list of entries sorted by `pos` (and so by ts).
Run = tuple[list[Entry], int, int]


def _date_runs(lst: list[Entry], since: int | None, until: int | None) -> list[Run]:
    if since is None and until is None:
        return [(lst, 0, len(lst))]
    lo = bisect_left(lst, since, key=_by_ts) if since is not None else 0
    hi = bisect_right(lst, until, key=_by_ts) if until is not None else len(lst)
    # FTS rows carry no time (ts 0), so any date filter excludes them.
    z0, z1 = bisect_left(lst, 0, key=_by_ts), bisect_right(lst, 0, key=_by_ts)
    return [(lst, a, b) for a, b in ((lo, min(hi, z0)), (max(lo, z1), hi)) if a < b]


def _iter_run(lst: list[Entry], a: int, b: int):
    return (lst[i] for i in range(a, b))


def _merge(runs: list[Run]) -> list[Entry]:
    if len(runs) == 1:
        lst, a, b = runs[0]
        return lst[a:b]
    return list(heapq.merge(*(_iter_run(*r) for r in runs), key=_by_pos))


def _rank(runs: list[Run], pos: int) -> int:
    """Number of entries in `runs` that come before index position `pos`."""
    return sum(bisect_left(lst, pos, a, b, key=_by_pos) - a for lst, a, b in runs)


def _select(runs: list[Run], lo: int, hi: int) -> list[Entry]:
    """Entries ranked [lo, hi) in the ascending merge of `runs`, in O(page + log)."""
    runs = [r for r in runs if r[1] < r[2]]
    if hi <= lo or not runs:
        return []
    if len(runs) == 1:
        lst, a, b = runs[0]
        return lst[a + lo : a + hi]
    # Smallest index position with more than `lo` entries at or before it.
    p, q = 0, max(lst[b - 1].pos for lst, _, b in runs) + 1
    while p < q:
        mid = (p + q) // 2
        if _rank(runs, mid + 1) > lo:
            q = mid
        else:
            p = mid + 1
    starts = [(lst, bisect_left(lst, p, a, b, key=_by_pos), b) for lst, a, b in runs]
    return list(islice(heapq.merge(*(_iter_run(*r) for r in starts), key=_by_pos), hi - lo))


def _index(state: AppState, online: OnlineSnapshot = EMPTY) -> MessageIndex:
    # Rebuilt when either source is replaced: a new local snapshot after a
    # pipeline load, or a new online snapshot after the archive file changed.
    snapshot = state.telegram_data
    with state._message_lock:
        index = state._message_index
        if index is None or index.snapshot is not snapshot or index.online is not online:
            index = state._message_index = MessageIndex.build(snapshot, online)
        return index


def online_status(online: OnlineSnapshot) -> OnlineStatus:
    return OnlineStatus(**online.status())


def selected_accounts(index: MessageIndex, database: str, source: str) -> list[str] | None:
    """Accounts a request reads, None for every account."""
    if not database and not source:
        return None
    every = list(index.latest)
    picked = [database] if database else every
    if source == ORIGIN_ONLINE:
        picked = [a for a in picked if a in index.online_accounts]
    elif source == ORIGIN_LOCAL:
        picked = [a for a in picked if a not in index.online_accounts]
    return picked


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
    source: str = "",
    online: OnlineSnapshot = EMPTY,
) -> MessagesPage:
    index = _index(state, online)
    needle = search.lower()
    peer_id_set: set[str] = {p for p in peer_id.split(",") if p} if peer_id else set()
    dated = since is not None or until is not None
    accounts = selected_accounts(index, database, source)
    allowed = None if accounts is None else set(accounts)

    def keep(e: Entry) -> bool:
        if allowed is not None and e.account not in allowed:
            return False
        if peer_id_set and e.peer not in peer_id_set:
            return False
        # FTS rows carry no time, so any date filter excludes them.
        if dated and (not e.ts or (since is not None and e.ts < since) or (until is not None and e.ts > until)):
            return False
        return not needle or needle in e.searchable

    # Candidate rows as sorted runs over index lists, narrowed by account, peer
    # and date with lookups and binary searches instead of a full scan.
    if peer_id_set:
        groups = [g for p in sorted(peer_id_set) for g in index.groups_by_peer.get(p, ())]
        if allowed is not None:
            groups = [g for g in groups if g.account in allowed]
        sources = [(g.entries, g.total_key) for g in groups]
    elif accounts is not None:
        sources = [(index.by_account.get(a, []), None) for a in accounts]
    else:
        sources = [(index.entries, None)]

    runs: list[Run] = [r for lst, _ in sources for r in _date_runs(lst, since, until)]
    if needle:
        # Text search has to look at every candidate row; collapse to one run.
        matched = [e for e in _merge(runs) if needle in e.searchable]
        runs = [(matched, 0, len(matched))]
        peer_totals: dict[str, int] = {}
        for e in matched:
            peer_totals[e.total_key] = peer_totals.get(e.total_key, 0) + 1
    elif peer_id_set or dated:
        peer_totals = {}
        if peer_id_set:
            per_group = [(tk, sum(b - a for _, a, b in _date_runs(lst, since, until))) for lst, tk in sources]
        else:
            per_group = [
                (g.total_key, sum(b - a for _, a, b in _date_runs(g.entries, since, until)))
                for g in (
                    [g for a in accounts for g in index.groups_by_account.get(a, [])]
                    if accounts is not None
                    else index.groups
                )
            ]
        for tk, n in per_group:
            if n:
                peer_totals[tk] = peer_totals.get(tk, 0) + n
    elif accounts is not None:
        peer_totals = {}
        for a in accounts:
            for tk, n in index.totals_by_account.get(a, {}).items():
                peer_totals[tk] = peer_totals.get(tk, 0) + n
    else:
        peer_totals = dict(index.totals)

    total = sum(b - a for _, a, b in runs)
    anchor_offset: int | None = None
    if anchor:
        entry = index.by_key.get(anchor)
        if entry is None or not keep(entry):
            raise HTTPException(status_code=404, detail="Unknown or stale message key")
        rank = _rank(runs, entry.pos)
        # Descending is the exact reverse of the stable ascending order, so offsets map 1:1.
        anchor_offset = total - 1 - rank if order == "desc" else rank
        if offset is None:
            offset = max(0, anchor_offset - per_page // 2)

    start = offset if offset is not None else (page - 1) * per_page
    latest = max((index.latest.get(a, 0) for a in (accounts if accounts is not None else index.latest)), default=0)

    if order == "desc":
        lo, hi = max(0, total - start - per_page), max(0, total - start)
        window = _select(runs, lo, hi)[::-1]
    else:
        window = _select(runs, start, min(total, start + per_page))

    return MessagesPage(
        messages=[index.materialize(e) for e in window],
        total=total,
        page=start // per_page + 1,
        per_page=per_page,
        total_pages=(total + per_page - 1) // per_page if per_page else 1,
        offset=start,
        anchor_offset=anchor_offset,
        latest_timestamp=latest or None,
        peer_totals=peer_totals,
        online_status=online_status(online),
    )
