"""FTS row keys stay bound to the same message across reloads (synthetic data only).

ft41_content.id is INTEGER PRIMARY KEY without AUTOINCREMENT: SQLite reuses a
freed id for the next insert, so the same fts_id can name different text in two
snapshots. Keys must follow content, never the rowid.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import create_app


@pytest.fixture
def fts_archive(tmp_path: Path, mini_data_dir: Path):
    root = tmp_path / "parsed"
    shutil.copytree(mini_data_dir, root)
    fts_path = root / "account-1000000001" / "messages_fts.json"

    def load(rows: list[dict]) -> TestClient:
        fts_path.write_text(json.dumps(rows))
        return TestClient(create_app(str(root)))

    return load


def _fts_key(client: TestClient, text: str) -> str:
    rows = client.get("/api/messages", params={"search": text}).json()["messages"]
    (row,) = [r for r in rows if r.get("source") == "fts" and r["text"] == text]
    return row["key"]


def test_fts_key_does_not_follow_reused_rowid(fts_archive):
    first = [{"peer_ref": "p222", "text": "draft one", "fts_id": 7, "msg_ref": "a"}]
    with fts_archive(first) as client:
        key = _fts_key(client, "draft one")
    # Row 7 deleted, a different message inserted and handed the freed id.
    reused = [{"peer_ref": "p222", "text": "something else", "fts_id": 7, "msg_ref": "b"}]
    with fts_archive(reused) as client:
        assert client.get("/api/messages", params={"anchor": key}).status_code == 404


def test_fts_key_does_not_follow_reused_rowid_with_same_msg_ref(fts_archive):
    first = [{"peer_ref": "p222", "text": "draft one", "fts_id": 7, "msg_ref": "a"}]
    with fts_archive(first) as client:
        key = _fts_key(client, "draft one")
    # Same rowid and msg_ref, different text: the key must not resolve to it.
    edited = [{"peer_ref": "p222", "text": "something else", "fts_id": 7, "msg_ref": "a"}]
    with fts_archive(edited) as client:
        assert client.get("/api/messages", params={"anchor": key}).status_code == 404


def test_fts_key_survives_rowid_renumbering(fts_archive):
    row = {"peer_ref": "p222", "text": "draft one", "msg_ref": "a"}
    with fts_archive([dict(row, fts_id=7)]) as client:
        key = _fts_key(client, "draft one")
    # Table rebuilt: same row, new rowid, another row ahead of it.
    rebuilt = [{"peer_ref": "p222", "text": "first", "fts_id": 1, "msg_ref": "z"}, dict(row, fts_id=2)]
    with fts_archive(rebuilt) as client:
        page = client.get("/api/messages", params={"anchor": key}).json()
        assert page["messages"][page["anchor_offset"] - page["offset"]]["text"] == "draft one"


def test_identical_fts_rows_get_distinct_keys(fts_archive):
    dup = {"peer_ref": "p222", "text": "twin", "msg_ref": "a"}
    with fts_archive([dict(dup, fts_id=1), dict(dup, fts_id=2)]) as client:
        rows = client.get("/api/messages", params={"search": "twin"}).json()["messages"]
        assert len({r["key"] for r in rows}) == 2
