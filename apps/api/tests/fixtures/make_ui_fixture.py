"""Regenerate the synthetic `ui-parsed` fixture used for UI checks and tests.

Every name, id, number and byte here is invented. Run from the repo root:

    python3 apps/api/tests/fixtures/make_ui_fixture.py

Video and audio samples need ffmpeg on PATH; existing samples are kept when
ffmpeg is missing so the JSON can still be regenerated.
"""
from __future__ import annotations

import json
import shutil
import struct
import subprocess
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "ui-parsed"
ACCOUNT = "account-2000000002"
ACCOUNT_DIR = ROOT / ACCOUNT
MEDIA_DIR = ACCOUNT_DIR / "postbox" / "media"

BASE_TS = 1767225600  # 2026-01-01T00:00:00Z

# Postbox namespaces live in the high 32 bits of a peer id.
GROUP = (1 << 32) | 500
CHANNEL = (2 << 32) | 600
SECRET = (3 << 32) | 700

PEOPLE = [
    {"id": 101, "first_name": "Ada", "last_name": "Fernsby", "username": "ada_f", "phone": "+15550100101"},
    {"id": 102, "first_name": "Bruno", "last_name": "Kettle", "username": "bkettle", "phone": ""},
    {"id": 103, "first_name": "Clara", "last_name": "Moss", "username": "", "phone": "+15550100103"},
    {"id": 104, "first_name": "Dmitri", "last_name": "Vale", "username": "dvale", "phone": ""},
    {"id": 105, "first_name": "Eun", "last_name": "Park", "username": "eunpark", "phone": ""},
    {"id": 106, "first_name": "Weather", "last_name": "Bot", "username": "weather_sample_bot", "phone": "", "is_bot": True},
    {"id": 107, "first_name": "Farid", "last_name": "Osei", "username": "farid", "phone": ""},
]
CHATS = [
    {"id": GROUP, "first_name": "Garden Club", "title": "Garden Club"},
    {"id": CHANNEL, "first_name": "Harbour Notices", "title": "Harbour Notices", "username": "harbour_notices"},
    {"id": SECRET, "first_name": "", "last_name": ""},
]


def person(pid: int) -> dict:
    return next(p for p in PEOPLE if p["id"] == pid)


def full_name(p: dict) -> str:
    return f"{p['first_name']} {p.get('last_name', '')}".strip()


def png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    row = b"\x00" + bytes(rgb) * width
    raw = row * height

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def ffmpeg(args: list[str], target: Path) -> bool:
    if target.exists():
        return True
    if not shutil.which("ffmpeg"):
        return False
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *args, str(target)], check=True)
    return True


def main() -> None:
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)

    messages: list[dict] = []
    media_catalog: list[dict] = []
    storage: list[dict] = []
    log_events: list[dict] = []

    def message(peer_id: int, name: str, username: str, ts: int, text: str, outgoing: bool, media=None, secret=False):
        row = {
            "peer_id": peer_id,
            "peer_name": name,
            "peer_username": username,
            "text": text,
            "timestamp": ts,
            "date": f"2026-01-{1 + (ts - BASE_TS) // 86400:02d}T00:00:00+00:00",
            "outgoing": outgoing,
        }
        if media:
            row["media"] = media
        if secret:
            row["secret_chat"] = True
        messages.append(row)
        return row

    # Direct conversations: one per person, a few messages each.
    for i, p in enumerate(PEOPLE):
        for j in range(3 + i % 3):
            ts = BASE_TS + i * 3600 + j * 60
            message(p["id"], full_name(p), p["username"], ts, f"Sample note {j + 1} with {p['first_name']}", j % 2 == 1)

    # Group and channel conversations. Sender ids are not recorded.
    for j in range(6):
        message(GROUP, "Garden Club", "", BASE_TS + 50000 + j * 90, f"Seed swap item {j + 1}", j == 2)
    for j in range(4):
        message(CHANNEL, "Harbour Notices", "harbour_notices", BASE_TS + 60000 + j * 90, f"Tide table {j + 1}", False)

    # Secret chat with Eun: the parser resolves the remote peer's name and username.
    eun = person(105)
    for j in range(2):
        message(SECRET, full_name(eun), eun["username"], BASE_TS + 70000 + j * 30, f"Private sample {j + 1}", j == 0, secret=True)

    # Gallery: photos linked to conversations, newest first in the API.
    senders = [p for p in PEOPLE if not p.get("is_bot")]
    for n in range(48):
        owner = senders[n % len(senders)]
        file_id = 900000 + n
        name = f"telegram-cloud-photo-size-2-{file_id}-y"
        colour = ((n * 53) % 200 + 30, (n * 97) % 200 + 30, (n * 31) % 200 + 30)
        (MEDIA_DIR / name).write_bytes(png(48, 32, colour))
        ts = BASE_TS + 100000 + n * 600
        message(owner["id"], full_name(owner), owner["username"], ts, f"Photo {n + 1}", n % 3 == 0,
                media=[{"file_id": file_id, "dc_id": 2, "width": 48, "height": 32, "filename": name}])
        media_catalog.append({"filename": name, "mime_type": "image/png", "media_type": "photo",
                              "width": 48, "height": 32, "size": (MEDIA_DIR / name).stat().st_size,
                              "linked_message": {"peer_id": owner["id"], "peer_name": full_name(owner), "timestamp": ts}})

    # One sample of each other kind.
    extras = [
        ("sample-clip.mp4", "video/mp4", "video",
         ["-f", "lavfi", "-i", "testsrc=size=160x120:rate=10:duration=2", "-pix_fmt", "yuv420p"]),
        ("sample-tone.m4a", "audio/mp4", "audio",
         ["-f", "lavfi", "-i", "sine=frequency=440:duration=2"]),
    ]
    for i, (name, mime, kind, args) in enumerate(extras):
        if not ffmpeg(args, MEDIA_DIR / name):
            continue
        ts = BASE_TS + 140000 + i * 60
        media_catalog.append({"filename": name, "mime_type": mime, "media_type": kind, "duration": 2.0,
                              "size": (MEDIA_DIR / name).stat().st_size,
                              "linked_message": {"peer_id": GROUP, "peer_name": "Garden Club", "timestamp": ts}})

    doc = MEDIA_DIR / "harbour-schedule.txt"
    doc.write_text("Synthetic harbour schedule\nPier 1: 06:00\nPier 2: 07:30\n")
    media_catalog.append({"filename": doc.name, "mime_type": "text/plain", "media_type": "document",
                          "size": doc.stat().st_size,
                          "linked_message": {"peer_id": CHANNEL, "peer_name": "Harbour Notices",
                                             "timestamp": BASE_TS + 141000}})

    sticker = MEDIA_DIR / "sample-sticker.webp.png"
    sticker.write_bytes(png(24, 24, (240, 180, 40)))
    media_catalog.append({"filename": sticker.name, "mime_type": "image/png", "media_type": "sticker",
                          "size": sticker.stat().st_size, "linked_message": None})

    avatar = MEDIA_DIR / "telegram-peer-photo-size-1-101-a"
    avatar.write_bytes(png(32, 32, (90, 140, 200)))
    media_catalog.append({"filename": avatar.name, "mime_type": "image/png", "media_type": "avatar",
                          "size": avatar.stat().st_size, "linked_message": None})

    media_catalog.append({"filename": "telegram-cloud-document-2-880001", "mime_type": "video/mp4",
                          "media_type": "deleted", "deleted_target": "cache/880001.mp4",
                          "linked_message": {"peer_id": 102, "peer_name": full_name(person(102)),
                                             "timestamp": BASE_TS + 142000}})

    # File traces: storage rows, log envelopes and message references.
    traces = [
        # file_id, on_disk, size, with_message, with_log
        (700001, False, 81234, True, True),
        (700002, False, 4096, False, True),
        (700003, False, 15000, True, False),
        (700004, True, 22000, True, False),
        (700005, True, 512, False, False),
    ]
    for k, (fid, on_disk, size, with_msg, with_log) in enumerate(traces):
        name = f"secret-file-{fid}-4"
        storage.append({"filename": name, "size_bytes": size, "source": "storage", "on_disk": on_disk,
                        "absolute_path": None})
        ts = BASE_TS + 150000 + k * 300
        if with_msg:
            message(SECRET, full_name(eun), eun["username"], ts, "", k % 2 == 0, secret=True,
                    media=[{"file_id": fid, "dc_id": 4, "filename": name}])
        if with_log:
            log_events.append({
                "event": "encrypted_message", "source_file": "log-sample-1.txt", "source_line": 40 + k,
                "log_timestamp": "2026-01-02 17:40:00",
                "data": {"chatId": 7001, "date": ts, "file": {"id": fid, "dcId": 4, "accessHash": 1000 + k,
                                                               "size": size + 4, "keyFingerprint": 2000 + k}},
            })
    storage.append({"filename": "cache-blob-sample", "size_bytes": 3000, "source": "cache-storage",
                    "on_disk": False, "absolute_path": None})

    # Conversation index mirrors tg_core.postbox.conversations grouping.
    convs: dict[int, dict] = {}
    for m in messages:
        c = convs.setdefault(m["peer_id"], {"peer_id": m["peer_id"], "all_peer_ids": [m["peer_id"]],
                                            "peer_name": m["peer_name"], "peer_username": m["peer_username"],
                                            "message_count": 0, "last_message": 0})
        c["message_count"] += 1
        c["last_message"] = max(c["last_message"], m["timestamp"])
    index = sorted(convs.values(), key=lambda c: -c["message_count"])

    messages.sort(key=lambda m: -m["timestamp"])

    def dump(name: str, value) -> None:
        (ACCOUNT_DIR / name).write_text(json.dumps(value, indent=1) + "\n")

    dump("peers.json", PEOPLE + CHATS)
    dump("messages.json", messages)
    dump("conversations_index.json", index)
    dump("messages_fts.json", [])
    dump("media_catalog.json", media_catalog)
    dump("storage_catalog.json", storage)
    dump("log_events.json", log_events)
    ada, bruno = person(101), person(102)
    dump("ghosts_history.json", {
        "previous_snapshot": "../ui-parsed-previous/parsed_data",
        "removed": [
            {"peer_id": 102, "peer_name": full_name(bruno), "timestamp": BASE_TS + 20000,
             "date": "2026-01-01T05:33:20+00:00", "text": "Sample note that was present in the earlier capture",
             "media": [], "outgoing": False},
        ],
        "added": [
            {"peer_id": 101, "peer_name": full_name(ada), "timestamp": BASE_TS + 200,
             "date": "2026-01-01T00:03:20+00:00", "text": "Sample note 4 with Ada", "media": [], "outgoing": True},
        ],
        "modified": [
            {"old": {"peer_id": 101, "peer_name": full_name(ada), "timestamp": BASE_TS + 60,
                     "text": "Sample note 2 with Ada (first wording)", "media": []},
             "new": {"peer_id": 101, "peer_name": full_name(ada), "timestamp": BASE_TS + 60,
                     "text": "Sample note 2 with Ada", "media": []}},
        ],
    })
    (ROOT / "summary.json").write_text(json.dumps({"backup_dir": ".", "accounts": [ACCOUNT]}, indent=2) + "\n")


if __name__ == "__main__":
    main()
