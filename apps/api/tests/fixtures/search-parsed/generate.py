"""Regenerate the synthetic search-parsed fixture (no real data).

Run from the repo root: python3 apps/api/tests/fixtures/search-parsed/generate.py
Deterministic: the same script always writes the same files.
"""
from __future__ import annotations

import json
import shutil
import struct
import zlib
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ACCOUNT = HERE / "account-2000000002"

LATEST = int(datetime(2025, 11, 12, 10, 0, tzinfo=timezone.utc).timestamp())
DAY = 86400


def utc(y: int, mo: int, d: int, h: int = 0, mi: int = 0, s: int = 0) -> int:
    return int(datetime(y, mo, d, h, mi, s, tzinfo=timezone.utc).timestamp())


PEOPLE = [
    (1001, "Maya", "Lind", "maya.sketch"),
    (1002, "Oliver", "Grant", "ollie.maps"),
    (1003, "Iris", "Novak", "iris.notes"),
    (1004, "Tomas", "Berg", "tberg"),
    (1005, "Lena", "Okafor", ""),
    (1006, "Pavel", "", "pavel.field"),
    (1007, "Station", "Bot", "station_bot"),
]
BOT_ID = 1007
GROUPS = [((1 << 32) | 501, "Atlas Studio"), ((1 << 32) | 502, "Field Team"), ((1 << 32) | 503, "Night Shift")]
CHANNELS = [((2 << 32) | 601, "Atlas Bulletin"), ((2 << 32) | 602, "Route Notices")]
SECRET = ((3 << 32) | 77, "Iris Novak")

TOPICS = ["entrance sketch", "field notes", "handover sheet", "route plan", "revised schedule", "workshop brief"]
VERBS = ["Reviewed the", "Please check the", "Updated the", "Shared the"]


def tiny_png(w: int = 64, h: int = 40) -> bytes:
    # Two-tone synthetic image so the inline <img> path renders something real.
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(
        b"\x00" + b"".join(bytes((38, 89, 202) if x < w // 2 else (234, 241, 255)) for x in range(w)) for _ in range(h)
    )
    header = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")


def name_of(pid: int) -> tuple[str, str]:
    for i, f, l, u in PEOPLE:
        if i == pid:
            return f"{f} {l}".strip(), u
    raise KeyError(pid)


def main() -> None:
    if ACCOUNT.exists():
        shutil.rmtree(ACCOUNT)
    (ACCOUNT / "postbox" / "media").mkdir(parents=True)
    photo = tiny_png()
    (ACCOUNT / "postbox" / "media" / "sample-photo.png").write_bytes(photo)

    convs: list[tuple[int, str, str]] = [(pid, *name_of(pid)) for pid, *_ in PEOPLE if pid != 1003]
    convs.append((1003, *name_of(1003)))
    convs += [(gid, title, "") for gid, title in GROUPS]
    convs += [(cid, title, "") for cid, title in CHANNELS]
    convs.append((SECRET[0], SECRET[1], "iris.notes"))

    messages: list[dict] = []
    n = 0
    # 900 messages, one every ~72 minutes back from LATEST, round-robin over conversations.
    for i in range(900):
        pid, pname, puser = convs[i % len(convs)]
        ts = LATEST - i * 4320
        is_channel = (pid >> 32) == 2
        text = f"{VERBS[i % 4]} {TOPICS[(i // 4) % 6]} for station {1 + i // 30}."
        if i % 37 == 0:
            text = f"Invitation link for the team: t.me/+DEMO{i}"
        msg = {
            "peer_id": pid,
            "text": text,
            "timestamp": ts,
            "date": datetime.fromtimestamp(ts, tz=timezone.utc).isoformat(),
            "outgoing": False if is_channel else i % 3 == 0,
            "peer_name": pname,
        }
        if puser:
            msg["peer_username"] = puser
        if pid == SECRET[0]:
            msg["secret_chat"] = True
        if i % 45 == 5:
            msg["media"] = [{"filename": "sample-photo.png", "width": 64, "height": 64}]
            msg["text"] = f"Photo of station {1 + i // 30}" if i % 2 else ""
        if i % 90 == 20:
            msg["media"] = [{"filename": "clip-missing.mp4"}]
        messages.append(msg)
        n += 1

    # Inclusive date boundary probes in Field Team.
    field = GROUPS[1][0]
    for ts, label in [
        (utc(2025, 10, 31, 23, 59, 59), "boundary outside before"),
        (utc(2025, 11, 1, 0, 0, 0), "boundary start marker"),
        (utc(2025, 11, 3, 23, 59, 59), "boundary end marker"),
        (utc(2025, 11, 4, 0, 0, 0), "boundary outside after"),
    ]:
        messages.append({"peer_id": field, "text": label, "timestamp": ts, "outgoing": False, "peer_name": "Field Team"})

    messages.sort(key=lambda m: m["timestamp"])

    counts: dict[int, list[int]] = {}
    for m in messages:
        counts.setdefault(m["peer_id"], []).append(m["timestamp"])
    index = [
        {
            "peer_id": pid,
            "all_peer_ids": [pid],
            "peer_name": pname,
            "peer_username": puser,
            "message_count": len(counts[pid]),
            "last_message": max(counts[pid]),
        }
        for pid, pname, puser in convs
    ]
    index.sort(key=lambda c: c["message_count"], reverse=True)

    peers = [
        {"id": pid, "first_name": f, "last_name": l, "username": u, "phone": "", **({"is_bot": True} if pid == BOT_ID else {})}
        for pid, f, l, u in PEOPLE
    ]
    fts = [
        {"peer_ref": "p1002", "text": "Recovered draft about the station route plan", "fts_id": 9001, "msg_ref": "r1"},
        {"peer_ref": "p601", "text": "Recovered bulletin: station closed for maintenance", "fts_id": 9002, "msg_ref": "r2"},
    ]
    catalog = [
        {"filename": "sample-photo.png", "mime_type": "image/png", "media_type": "photo", "size": len(photo)},
        {"filename": "clip-missing.mp4", "mime_type": "video/mp4", "media_type": "video", "size": None},
    ]

    def dump(name: str, value: object) -> None:
        (ACCOUNT / name).write_text(json.dumps(value, indent=1) + "\n")

    dump("messages.json", messages)
    dump("peers.json", peers)
    dump("conversations_index.json", index)
    dump("messages_fts.json", fts)
    dump("media_catalog.json", catalog)
    dump("storage_catalog.json", [])
    (HERE / "summary.json").write_text(json.dumps({"backup_dir": ".", "accounts": [ACCOUNT.name]}, indent=1) + "\n")


if __name__ == "__main__":
    main()
