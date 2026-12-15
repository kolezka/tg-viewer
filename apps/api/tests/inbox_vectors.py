"""Hand-constructed Postbox byte vectors for the DM inbox tests.

Layouts follow apps/api/tests/fixtures/postbox-synthetic/README.md. No bytes
come from a real client.
"""
from __future__ import annotations

import struct

USER = 258
USER_HI8 = (8 << 32) | 1234
GROUP = (1 << 32) | 5
CHANNEL = (2 << 32) | 6
SECRET = (3 << 32) | 7
BOT = (8 << 32) | 99
OWN = 4242
MEDIA_FILE_ID = 5809961205153930870


def key(peer_id: int, ts: int = 1700000000, tag: int = 1) -> bytes:
    return struct.pack(">q", peer_id) + b"\x00" * 4 + struct.pack(">I", ts) + struct.pack(">I", tag)


def peer_value(first_name: str, bot: bool | None = False, remote: int | None = None) -> bytes:
    name = first_name.encode()
    out = b"\x02fn\x04" + struct.pack("<I", len(name)) + name
    if bot is not None:
        out += b"\x02bi" + (b"\x05" if bot else b"\x0b")
    if remote is not None:
        out += b"\x01r\x01" + struct.pack("<q", remote)
    return out


def message_value(text: str | None, incoming: bool, media_file_id: int | None = None) -> bytes:
    flags = 0x04 if incoming else 0
    out = b"\x00" + struct.pack("<I", 18) + struct.pack("<I", 1) + b"\x00"
    out += struct.pack("<I", flags) + struct.pack("<I", 0)
    if text is not None:
        t = text.encode()
        out += struct.pack("<I", len(t)) + t
    if media_file_id is not None:
        out += b"\x01s\x0b\x01f\x01" + struct.pack("<q", media_file_id)
    return out


# dataFlags 0x3F claims 36 optional bytes that are not there: flags undecodable.
UNDECODABLE_VALUE = b"\x00" + struct.pack("<I", 18) + struct.pack("<I", 1) + b"\x3f" + b"\x00" * 8


def create_tables(conn) -> None:
    conn.execute("CREATE TABLE t2(key INTEGER PRIMARY KEY, value BLOB)")
    conn.execute("CREATE TABLE t7(key BLOB PRIMARY KEY, value BLOB)")


def standard_peers(conn) -> None:
    rows = [
        (USER, peer_value("Noe")),
        (USER_HI8, peer_value("Ola")),
        (GROUP, b"\x01t\x04" + struct.pack("<I", 5) + b"Grupa"),
        (BOT, peer_value("Botty", bot=True)),
        (OWN, peer_value("Me")),
        (SECRET, peer_value("x", bot=None, remote=USER_HI8)),
    ]
    conn.executemany("INSERT INTO t2 VALUES (?,?)", rows)


def standard_messages(conn) -> list[bytes]:
    """Six rows in rowid order; returns the keys of the two that must be kept."""
    rows = [
        (key(USER, tag=1), message_value("hello from Noe", incoming=True)),
        (key(USER, tag=2), message_value("my own reply", incoming=False)),
        (key(GROUP, tag=3), message_value("group chatter", incoming=True)),
        (key(CHANNEL, tag=4), message_value("channel post", incoming=True)),
        (key(BOT, tag=5), message_value("bot spam here", incoming=True)),
        (key(SECRET, tag=6), message_value("secret hello", incoming=True)),
    ]
    conn.executemany("INSERT INTO t7(key, value) VALUES (?,?)", rows)
    return [rows[0][0], rows[5][0]]
