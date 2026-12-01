"""Behavior kept when the duplicated open_database and MIME helpers merged into tg_core."""
from __future__ import annotations

import gzip
import json

import pytest

from tg_core.postbox.database import open_database
from tg_core.postbox.media import detect_mime_type

KEY = bytes(range(32))
SALT = bytes(range(100, 116))


def _make_encrypted_db(path):
    sqlcipher3 = pytest.importorskip("sqlcipher3")
    conn = sqlcipher3.connect(str(path))
    conn.execute("PRAGMA cipher_default_plaintext_header_size = 32")
    conn.execute(f'PRAGMA key = "x\'{(KEY + SALT).hex()}\'"')
    conn.execute("CREATE TABLE t2 (key BLOB, value BLOB)")
    conn.commit()
    conn.close()


def test_open_database_reads_raw_key_db_and_disables_memory_security(tmp_path):
    db = tmp_path / "db_sqlite"
    _make_encrypted_db(db)

    conn = open_database(str(db), KEY, SALT)
    try:
        assert conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 1
        assert conn.execute("PRAGMA cipher_memory_security").fetchone()[0] == "0"
    finally:
        conn.close()


def test_open_database_wrong_key_raises_runtime_error(tmp_path):
    # The parser copy leaked sqlcipher3.DatabaseError and left the handle open.
    db = tmp_path / "db_sqlite"
    _make_encrypted_db(db)

    with pytest.raises(RuntimeError, match="Failed to decrypt database"):
        open_database(str(db), bytes(32), bytes(16))


@pytest.mark.parametrize(
    ("name", "payload", "mime"),
    [
        ("voice", b"OggS\x00\x02" + bytes(10), "audio/ogg"),
        ("track", b"ID3\x04\x00" + bytes(10), "audio/mpeg"),
        ("doc", b"%PDF-1.7\n" + bytes(10), "application/pdf"),
        ("note", bytes(4) + b"ftypM4A " + bytes(4), "audio/mp4"),
        ("clip", bytes(4) + b"ftypisom" + bytes(4), "video/mp4"),
        ("anim", b"RIFF\x00\x00\x00\x00WEBPVP8 ", "image/webp"),
        ("sticker", gzip.compress(json.dumps({"tgs": 1, "fr": 60}).encode()), "application/x-tgsticker"),
    ],
)
def test_media_endpoint_uses_the_complete_sniffer(fastapi_client, tmp_path, name, payload, mime):
    # api/mime.py knew only images, webm and mp4; these all came back application/octet-stream.
    media_dir = tmp_path / "account-1000000001" / "postbox" / "media"
    media_dir.mkdir(parents=True)
    (media_dir / name).write_bytes(payload)
    fastapi_client.app.state.app_state.backup_dir = tmp_path

    assert detect_mime_type(media_dir / name) == mime
    r = fastapi_client.get(f"/api/media/account-1000000001/{name}")
    assert r.status_code == 200
    assert r.headers["content-type"].split(";")[0] == mime
