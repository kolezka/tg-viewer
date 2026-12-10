"""Read-only Inbox API over the DM archive."""
from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from tg_core.inbox_store import InboxRow, mark_gone, open_store, upsert_rows

LOCAL = ("127.0.0.1", 5555)
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 20


def _row(account, key, peer, text, value=b"v", refs=None, secret=False):
    return InboxRow(account=account, key=key, peer_id=peer, peer_name=f"peer{peer}", secret=secret,
                    direction="incoming", timestamp=1700000000 + len(key), text=text,
                    media_refs=refs or [], raw_value=value)


@pytest.fixture
def inbox(tmp_path):
    d = tmp_path / "dm_inbox"
    (d / "objects").mkdir(parents=True)
    db = open_store(d / "inbox.sqlite")
    upsert_rows(db, [
        _row("1", b"a1", 258, "hello", refs=[{"file_id": 77}]),
        _row("1", b"a22", 258, "bye"),
        _row("1", b"b1", (3 << 32) | 7, "secret hi", secret=True),
        _row("2", b"c1", 999, "other account"),
    ], seen_at=10.0, wal_event_at=9.9, source="db")
    upsert_rows(db, [_row("1", b"a1", 258, "hello edited", value=b"v2", refs=[{"file_id": 77}])],
                seen_at=11.0, wal_event_at=None, source="db")
    mark_gone(db, "1", [b"a22"], at=12.0)
    sha = "ab" * 32
    (d / "objects" / sha).write_bytes(JPEG)
    with db:
        db.execute("INSERT INTO objects VALUES (?,?,?,?,?,?,?)",
                   (sha, len(JPEG), "secret-file-77-4.jpg", "/x", 10.0, 1, 77))
        db.execute("INSERT INTO links VALUES (?,?,?,?)", ("1", b"a1", 77, sha))
    db.close()
    return d


def _client(inbox_dir=None, account=None, client=LOCAL):
    app = create_app(None, account=account, inbox_dir=inbox_dir)
    return TestClient(app, client=client)


def test_not_configured_503(monkeypatch):
    monkeypatch.delenv("TG_VIEWER_INBOX", raising=False)
    with _client() as c:
        r = c.get("/api/inbox/conversations")
        assert r.status_code == 503
        assert r.json()["detail"] == "inbox not configured"
        assert c.get("/api/inbox/status").json()["configured"] is False


def test_env_configures_inbox(monkeypatch, inbox):
    monkeypatch.setenv("TG_VIEWER_INBOX", str(inbox))
    with _client() as c:
        assert c.get("/api/inbox/conversations").status_code == 200


def test_corrupt_archive_500_not_empty(tmp_path):
    d = tmp_path / "dm_inbox"
    d.mkdir()
    (d / "inbox.sqlite").write_bytes(os.urandom(4096))
    with _client(d) as c:
        r = c.get("/api/inbox/conversations")
        assert r.status_code == 500
        assert "inbox" in r.json()["detail"]
        s = c.get("/api/inbox/status").json()
        assert s["configured"] is True and s["ok"] is False and s["error"]


def test_missing_archive_500(tmp_path):
    with _client(tmp_path / "nothing") as c:
        assert c.get("/api/inbox/conversations").status_code == 500


@pytest.mark.parametrize("path", ["/api/inbox/status", "/api/inbox/conversations",
                                  "/api/inbox/messages?account=1&peer_id=258",
                                  "/api/inbox/object/" + "ab" * 32])
def test_non_loopback_403(inbox, path):
    with _client(inbox, client=("203.0.113.5", 5555)) as c:
        assert c.get(path).status_code == 403
    with _client(inbox) as c:
        assert c.get(path).status_code == 200


def test_conversations_and_messages(inbox):
    with _client(inbox) as c:
        convs = c.get("/api/inbox/conversations").json()
        by_peer = {(x["account"], x["peer_id"]): x for x in convs}
        dm = by_peer[("1", "258")]
        assert dm["count"] == 2 and dm["gone_count"] == 1 and dm["secret"] is False
        assert by_peer[("1", str((3 << 32) | 7))]["secret"] is True
        msgs = c.get("/api/inbox/messages", params={"account": "1", "peer_id": "258"}).json()
        by_text = {m["text"]: m for m in msgs}
        assert by_text["bye"]["gone_at"] == 12.0
        edited = by_text["hello edited"]
        assert [r["text"] for r in edited["revisions"]] == ["hello"]
        assert edited["media"][0]["sha256"] == "ab" * 32
        assert edited["media"][0]["mime"] == "image/jpeg"
        assert edited["media"][0]["complete"] is True


def test_pending_media_listed(tmp_path):
    d = tmp_path / "dm_inbox"
    d.mkdir()
    db = open_store(d / "inbox.sqlite")
    upsert_rows(db, [_row("1", b"p1", 258, "", refs=[{"file_id": 5}])],
                seen_at=1.0, wal_event_at=None, source="db")
    db.close()
    with _client(d) as c:
        m = c.get("/api/inbox/messages", params={"account": "1", "peer_id": "258"}).json()[0]
        assert m["media"] == [{"file_id": "5", "sha256": None, "name": None, "size": None,
                               "complete": False, "mime": None}]


def test_object_served_and_path_safe(inbox):
    with _client(inbox) as c:
        r = c.get("/api/inbox/object/" + "ab" * 32)
        assert r.status_code == 200 and r.content == JPEG
        assert r.headers["content-type"] == "image/jpeg"
        assert c.get("/api/inbox/object/" + "AB" * 32).status_code in (404, 422)
        assert c.get("/api/inbox/object/..%2Finbox.sqlite").status_code in (404, 422)
        assert c.get("/api/inbox/object/" + "cd" * 32).status_code == 404


def test_account_scope(inbox):
    with _client(inbox, account="1") as c:
        accounts = {x["account"] for x in c.get("/api/inbox/conversations").json()}
        assert accounts == {"1"}
        assert c.get("/api/inbox/messages", params={"account": "2", "peer_id": "999"}).status_code == 404
        assert c.get("/api/inbox/status").json()["accounts"] == ["1"]
