"""Media that Telegram 13.5+ encrypts on disk must be catalogued and served as plaintext."""
from __future__ import annotations

import gzip
import hashlib
import hmac
import json
import os
import sqlite3
import stat
import struct

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from fastapi.testclient import TestClient

from api.app import create_app
from tg_core.media_cipher import MediaKey, MediaLockedError, load_media_key, open_media, save_media_key
from tool.postbox.export import export_account

ACCOUNT = "account-1"
KEY = MediaKey(7, bytes(range(32)))
JPEG = b"\xff\xd8\xff" + bytes(i * 7 % 251 for i in range(5000)) + b"\xff\xd9"


def encrypt(data: bytes, key: MediaKey = KEY, iv: bytes = b"\x11" * 16) -> bytes:
    def derive(label):
        return hmac.new(key.raw, label, hashlib.sha256).digest()

    head = b"TGMBENC1\x01\0\0\0" + struct.pack("<I", key.key_id) + iv
    tag = hmac.new(derive(b"telegram.mediabox.v1.header"), head, hashlib.sha256).digest()
    body = Cipher(algorithms.AES(derive(b"telegram.mediabox.v1.content")), modes.CTR(iv)).encryptor().update(data)
    return head + tag + body


@pytest.fixture
def backup(tmp_path):
    media = tmp_path / ACCOUNT / "postbox" / "media"
    media.mkdir(parents=True)
    (media / "secret-file-5-4").write_bytes(encrypt(JPEG))
    (media / "sticker").write_bytes(encrypt(gzip.compress(b'{"tgs":1,"fr":60,"ip":0,"op":1}')))
    (media / "plain").write_bytes(JPEG)
    os.symlink("/nonexistent/live/secret-file-5-4", media / "secret-file-5-4.jpg")
    return tmp_path


def export(backup, record=struct.pack("<I", KEY.key_id) + KEY.raw):
    conn = sqlite3.connect(":memory:")
    for table in ("t0", "t2", "t7"):
        conn.execute(f"CREATE TABLE {table} (key, value)")
    if record is not None:
        conn.execute("INSERT INTO t0 VALUES (8, ?)", (record,))
    out = backup / "parsed_data"
    export_account(conn, "1", out, backup)
    (out / "summary.json").write_text(json.dumps({"backup_dir": str(backup)}))
    return out


def test_parse_then_serve_encrypted_photo(backup):
    media = backup / ACCOUNT / "postbox" / "media"
    before = {p.name: p.read_bytes() for p in media.iterdir() if p.is_file()}
    out = export(backup)
    catalog = {e["filename"]: e for e in json.loads((out / ACCOUNT / "media_catalog.json").read_text())}

    assert set(catalog) == {"secret-file-5-4", "sticker", "plain"}
    assert catalog["secret-file-5-4"]["media_type"] == "photo"
    assert catalog["secret-file-5-4"]["size"] == len(JPEG)
    assert catalog["sticker"]["media_type"] == "sticker"
    assert stat.S_IMODE((out / ACCOUNT / "media_key.json").stat().st_mode) == 0o600

    with TestClient(create_app(str(out))) as client:
        for name in ("secret-file-5-4", "secret-file-5-4.jpg", "plain"):
            r = client.get(f"/api/media/{ACCOUNT}/{name}")
            assert (r.status_code, r.headers["content-type"], r.content) == (200, "image/jpeg", JPEG)
    assert {p.name: p.read_bytes() for p in media.iterdir() if p.is_file()} == before


@pytest.mark.parametrize("header, start, end", [
    ("bytes=0-1", 0, 2), ("bytes=17-4000", 17, 4001), ("bytes=33-", 33, len(JPEG)), ("bytes=-5", len(JPEG) - 5, len(JPEG)),
])
def test_ranges(backup, header, start, end):
    with TestClient(create_app(str(export(backup)))) as client:
        r = client.get(f"/api/media/{ACCOUNT}/secret-file-5-4", headers={"Range": header})
        assert (r.status_code, r.content) == (206, JPEG[start:end])
        assert r.headers["content-range"] == f"bytes {start}-{end - 1}/{len(JPEG)}"
        past = client.get(f"/api/media/{ACCOUNT}/secret-file-5-4", headers={"Range": "bytes=999999-"})
        assert past.status_code == 416


def test_missing_key_is_an_error_not_ciphertext(backup):
    with TestClient(create_app(str(export(backup, record=None)))) as client:
        r = client.get(f"/api/media/{ACCOUNT}/secret-file-5-4")
        assert r.status_code == 422
        assert client.get(f"/api/media/{ACCOUNT}/plain").content == JPEG


@pytest.mark.parametrize("key", [None, MediaKey(8, KEY.raw), MediaKey(7, b"\0" * 32)])
def test_wrong_key_is_rejected(tmp_path, key):
    path = tmp_path / "f"
    path.write_bytes(encrypt(JPEG))
    with pytest.raises(MediaLockedError):
        open_media(path, key)


def test_counter_carries_past_the_low_64_bits(tmp_path):
    path = tmp_path / "f"
    path.write_bytes(encrypt(JPEG, iv=b"\x22" * 8 + b"\x7f" + b"\xff" * 7))
    with open_media(path, KEY) as f:
        assert f.read() == JPEG
        f.seek(1003)
        assert f.read(50) == JPEG[1003:1053]


def test_key_round_trip_and_no_leak(tmp_path):
    save_media_key(tmp_path, KEY)
    assert load_media_key(tmp_path) == KEY
    assert KEY.raw.hex() not in repr(KEY) and str(KEY.raw) not in repr(KEY)
