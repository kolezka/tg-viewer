"""Read media files that Telegram 13.5 and later encrypts on disk (`TGMBENC1`).

Layout and key schedule follow MediaBoxFileCipher.swift in Telegram-iOS: a
64-byte header (magic, version, key id, IV, HMAC) followed by AES-256-CTR data.
Source files are only ever opened for reading.
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

MAGIC = b"TGMBENC1"
HEADER_SIZE = 64
METADATA_KEY = 8  # MetadataKey.MediaEncryptionKey in table t0
KEY_FILE = "media_key.json"


class MediaLockedError(ValueError):
    """The file is encrypted and the available key does not open it."""


@dataclass(frozen=True)
class MediaKey:
    key_id: int
    raw: bytes = field(repr=False)

    def __post_init__(self) -> None:
        if len(self.raw) != 32:
            raise ValueError("Media key must be 32 bytes")

    def derive(self, label: bytes) -> bytes:
        return hmac.new(self.raw, label, hashlib.sha256).digest()

    @classmethod
    def from_record(cls, value: bytes) -> MediaKey:
        if len(value) != 36:
            raise ValueError("Unexpected media key record length")
        return cls(struct.unpack("<I", value[:4])[0], value[4:])


def read_media_key(conn: Any) -> MediaKey | None:
    """Return the account's media key, or None for databases that predate it."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='t0'").fetchone():
        return None
    row = conn.execute("SELECT value FROM t0 WHERE key = ?", (METADATA_KEY,)).fetchone()
    return MediaKey.from_record(bytes(row[0])) if row else None


def save_media_key(account_dir: Path, key: MediaKey) -> None:
    path = account_dir / KEY_FILE
    temporary = path.with_name(path.name + ".tmp")
    temporary.unlink(missing_ok=True)
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"key_id": key.key_id, "key": key.raw.hex()}, f)
    os.replace(temporary, path)


def load_media_key(account_dir: Path) -> MediaKey | None:
    path = account_dir / KEY_FILE
    if path.is_symlink():
        raise ValueError("Unexpected media key link")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    return MediaKey(int(data["key_id"]), bytes.fromhex(data["key"]))


class _DecryptingReader(io.RawIOBase):
    def __init__(self, source: BinaryIO, content_key: bytes, iv: bytes):
        self._source = source
        self._key = content_key
        self._iv = int.from_bytes(iv, "big")
        self._size = max(0, os.fstat(source.fileno()).st_size - HEADER_SIZE)
        self.seek(0)

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._position

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: getattr(self, "_position", 0), io.SEEK_END: self._size}[whence]
        position = base + offset
        if position < 0:
            raise ValueError("Negative seek position")
        block, skip = divmod(position, 16)
        counter = ((self._iv + block) % (1 << 128)).to_bytes(16, "big")
        self._cipher = Cipher(algorithms.AES(self._key), modes.CTR(counter)).decryptor()
        self._cipher.update(b"\0" * skip)
        self._source.seek(HEADER_SIZE + position)
        self._position = position
        return position

    def readinto(self, buffer) -> int:
        data = self._cipher.update(self._source.read(len(buffer)))
        buffer[:len(data)] = data
        self._position += len(data)
        return len(data)

    def close(self) -> None:
        if not self.closed:
            self._source.close()
        super().close()


def is_encrypted(path: Path) -> bool:
    with open(path, "rb") as f:
        return f.read(len(MAGIC)) == MAGIC


def open_media(path: Path, key: MediaKey | None = None) -> BinaryIO:
    """Open a media file as plaintext, whether or not it is encrypted on disk."""
    source = open(path, "rb")
    try:
        header = source.read(HEADER_SIZE)
        if not header.startswith(MAGIC):
            source.seek(0)
            return source
        if key is None:
            raise MediaLockedError("Encrypted media, and no media key was exported")
        if len(header) < HEADER_SIZE or header[8:12] != b"\x01\0\0\0":
            raise MediaLockedError("Unsupported encrypted media header")
        if struct.unpack("<I", header[12:16])[0] != key.key_id:
            raise MediaLockedError("Encrypted media uses a different key")
        expected = hmac.new(key.derive(b"telegram.mediabox.v1.header"), header[:32], hashlib.sha256).digest()
        if not hmac.compare_digest(expected, header[32:]):
            raise MediaLockedError("Encrypted media header failed authentication")
        reader = _DecryptingReader(source, key.derive(b"telegram.mediabox.v1.content"), header[16:32])
        return io.BufferedReader(reader)
    except BaseException:
        source.close()
        raise
