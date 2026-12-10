"""Select incoming one-to-one messages from a decrypted Postbox connection."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from tg_core.inbox_store import InboxRow
from tg_core.postbox.media import extract_media_refs
from tg_core.postbox.messages import (
    MESSAGE_FLAG_INCOMING,
    decode_message_flags,
    extract_text_from_message,
    parse_message_key,
)
from tg_core.postbox.peers import parse_peer_from_t2

_PAGE = 10000
_KEY_BATCH = 500


class InboxReaderError(Exception):
    pass


def _hi(peer_id: int) -> int:
    return (peer_id >> 32) & 0xFFFFFFFF


def peer_kind(peer_id: int, peers: dict[int, dict], own_ids: set[int]) -> Literal["dm", "secret", "skip"]:
    hi = _hi(peer_id)
    if hi == 3:
        return "secret"
    if hi in (0, 8):
        if peer_id in own_ids or peers.get(peer_id, {}).get("is_bot"):
            return "skip"
        return "dm"
    return "skip"


def direction(value: bytes) -> Literal["incoming", "outgoing", "unknown"]:
    flags = decode_message_flags(value)
    if flags is None:
        return "unknown"
    return "incoming" if flags & MESSAGE_FLAG_INCOMING else "outgoing"


def load_peers(conn) -> dict[int, dict]:
    peers: dict[int, dict] = {}
    for k, value in conn.execute("SELECT key, value FROM t2"):
        if not isinstance(value, (bytes, bytearray)):
            continue
        p = parse_peer_from_t2(k, bytes(value))
        if p:
            peers[k] = dict(p)
    return peers


def _display_name(p: dict | None) -> str | None:
    if not p:
        return None
    name = " ".join(x for x in (p.get("first_name"), p.get("last_name")) if x).strip()
    return name or p.get("username")


def _peer_name(peer_id: int, peers: dict[int, dict]) -> str | None:
    p = peers.get(peer_id)
    if _hi(peer_id) == 3 and p:
        remote = peers.get(p.get("_remote_peer_id_lo4")) or peers.get(p.get("_remote_peer_id_le8"))
        if remote:
            return _display_name(remote)
    return _display_name(p)


def _clean_text(value: bytes) -> str:
    text = extract_text_from_message(value) or ""
    if text:
        printable = sum(1 for c in text if c.isprintable() or c in "\n\r\t")
        if printable / len(text) < 0.5:
            return ""
    return text


def read_dm_rows(conn, account: str, after_rowid: int | None, peers: dict[int, dict],
                 own_ids: set[int], until_rowid: int | None = None) -> tuple[list[InboxRow], int | None]:
    rows: list[InboxRow] = []
    last = after_rowid if after_rowid is not None else 0
    max_rowid = after_rowid
    upper = until_rowid if until_rowid is not None else 2**63 - 1
    errors = 0
    while True:
        page = conn.execute(
            "SELECT rowid, key, value FROM t7 WHERE rowid > ? AND rowid <= ? ORDER BY rowid LIMIT ?",
            (last, upper, _PAGE),
        ).fetchall()
        if not page:
            break
        for rowid, key, value in page:
            last = max_rowid = rowid
            try:
                row = decode_row(account, bytes(key), bytes(value), peers, own_ids)
                if row is not None:
                    rows.append(row)
            except Exception as exc:
                errors += 1
                if errors <= 5:
                    print(f"[inbox] t7 row {rowid} skipped: {exc}", flush=True)
    return rows, max_rowid


def decode_row(account: str, key: bytes, value: bytes, peers: dict[int, dict],
               own_ids: set[int]) -> InboxRow | None:
    """The DM filter for one t7 row: None when the row is not kept."""
    info = parse_message_key(key)
    peer_id = info.get("peer_id")
    if not peer_id:
        return None
    kind = peer_kind(peer_id, peers, own_ids)
    if kind == "skip":
        return None
    d = direction(value)
    if d == "outgoing":
        return None
    text = _clean_text(value)
    media = extract_media_refs(value)
    if not text and not media:
        return None
    return InboxRow(
        account=account, key=key, peer_id=peer_id,
        peer_name=_peer_name(peer_id, peers), secret=kind == "secret",
        direction=d, timestamp=info.get("timestamp"), text=text,
        media_refs=media, raw_value=value,
    )


def values_for_keys(conn, keys: list[bytes]) -> dict[bytes, bytes]:
    found: dict[bytes, bytes] = {}
    for i in range(0, len(keys), _KEY_BATCH):
        batch = keys[i:i + _KEY_BATCH]
        marks = ",".join("?" * len(batch))
        found.update((bytes(k), bytes(v)) for k, v in
                     conn.execute(f"SELECT key, value FROM t7 WHERE key IN ({marks})", batch))
    return found


def keys_present(conn, keys: list[bytes]) -> set[bytes]:
    return set(values_for_keys(conn, keys))


def own_peer_ids(appstore_dir: Path, account_dir: Path) -> set[int]:
    shared = Path(appstore_dir) / "accounts-shared-data"
    try:
        data = json.loads(shared.read_text())
    except (OSError, ValueError) as exc:
        raise InboxReaderError(f"cannot read {shared}: {exc}") from exc
    suffix = Path(account_dir).name.removeprefix("account-")
    for acc in data.get("accounts", []):
        acc_id = acc.get("id")
        if isinstance(acc_id, int) and str(acc_id % 2**64) == suffix:
            ids = {acc_id}
            if 0 <= acc_id < 2**32:
                ids.add((8 << 32) | acc_id)
            return ids
    raise InboxReaderError(f"no entry for {Path(account_dir).name} in {shared}")
