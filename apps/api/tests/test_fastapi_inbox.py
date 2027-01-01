"""Read-only Inbox API over the DM archive."""
from __future__ import annotations

import os
import threading

import anyio
import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.routers import inbox as inbox_router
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
        db.execute("INSERT INTO objects(sha256,size,first_seen_at) VALUES (?,?,?)", (sha, len(JPEG), 10.0))
        db.execute("INSERT INTO links(account,key,file_id,sha256,name,complete) VALUES (?,?,?,?,?,?)",
                   ("1", b"a1", 77, sha, "secret-file-77-4.jpg", 1))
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
                               "complete": False, "kind": None, "mime": None}]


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


def test_account_provenance_from_writer_through_api(tmp_path):
    from tool.inbox_media import backfill_media, link_pending

    archive = tmp_path / 'inbox'
    objects = archive / 'objects'
    objects.mkdir(parents=True)
    db = open_store(archive / 'inbox.sqlite')
    payloads = {'1': b'first', '2': b'second-account'}
    try:
        for account, payload in payloads.items():
            folder = tmp_path / account
            folder.mkdir()
            (folder / 'secret-file-77-4').write_bytes(payload)
            upsert_rows(db, [_row(account, b'm', 258, '', refs=[{'file_id': 77}])],
                        seen_at=1, wal_event_at=None, source='db')
            backfill_media(db, objects, folder, 1, account=account)
        for account in payloads:
            link_pending(db, account)
    finally:
        db.close()
    import hashlib
    for account, content in payloads.items():
        with _client(archive, account=account) as c:
            response = c.get('/api/inbox/messages', params={'account': account, 'peer_id': 258})
            assert response.status_code == 200
            digest = response.json()[0]['media'][0]['sha256']
            assert digest == hashlib.sha256(content).hexdigest()
            assert c.get('/api/inbox/object/' + digest).content == content
            other = next(data for owner, data in payloads.items() if owner != account)
            assert c.get('/api/inbox/object/' + hashlib.sha256(other).hexdigest()).status_code == 404


def test_object_requires_scoped_link(inbox):
    orphan = "ef" * 32
    (inbox / "objects" / orphan).write_bytes(JPEG)
    with _client(inbox) as c:
        assert c.get("/api/inbox/object/" + orphan).status_code == 404  # captured but not linked
    with _client(inbox, account="2") as c:
        assert c.get("/api/inbox/object/" + "ab" * 32).status_code == 404  # linked only in account 1
    with _client(inbox, account="1") as c:
        assert c.get("/api/inbox/object/" + "ab" * 32).status_code == 200


SHA = "ab" * 32
# Synthetic stand-in for any file outside the object store; PNG magic so a MIME
# leak would show up as "image/png".
OUTSIDE = b"\x89PNG\r\n\x1a\n" + b"outside-the-archive"


def _messages(c):
    return c.get("/api/inbox/messages", params={"account": "1", "peer_id": "258"})


def _assert_not_disclosed(c):
    r = c.get(f"/api/inbox/object/{SHA}")
    assert r.status_code == 500 and "inbox object" in r.json()["detail"]
    assert OUTSIDE not in r.content
    m = _messages(c)
    assert m.status_code == 500 and "inbox object" in m.json()["detail"]
    assert "image/png" not in m.text


def test_object_symlink_not_followed(inbox, tmp_path):
    outside = tmp_path / "outside.bin"
    outside.write_bytes(OUTSIDE)
    obj = inbox / "objects" / SHA
    obj.unlink()
    obj.symlink_to(outside)
    with _client(inbox) as c:
        _assert_not_disclosed(c)


def test_redirected_objects_root_rejected(inbox, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / SHA).write_bytes(OUTSIDE)
    (inbox / "objects" / SHA).unlink()
    (inbox / "objects").rmdir()
    (inbox / "objects").symlink_to(elsewhere, target_is_directory=True)
    with _client(inbox) as c:
        _assert_not_disclosed(c)


def test_symlinked_inbox_dir_is_allowed(inbox, tmp_path):
    # The configured inbox path is operator choice, not archive content.
    alias = tmp_path / "alias"
    alias.symlink_to(inbox, target_is_directory=True)
    with _client(alias) as c:
        r = c.get(f"/api/inbox/object/{SHA}")
        assert r.status_code == 200 and r.content == JPEG
        media = [x for m in _messages(c).json() for x in m["media"]]
        assert [x["mime"] for x in media] == ["image/jpeg"]


def test_archive_hash_with_path_is_rejected(inbox):
    (inbox / "outside.png").write_bytes(OUTSIDE)
    db = open_store(inbox / "inbox.sqlite")
    with db:
        db.execute("UPDATE links SET sha256='../outside.png'")
        db.execute("UPDATE objects SET sha256='../outside.png'")
    db.close()
    with _client(inbox) as c:
        r = _messages(c)
        assert r.status_code == 500 and "invalid object hash" in r.json()["detail"]
        assert "image/png" not in r.text


def test_fifo_object_rejected_without_blocking(inbox):
    obj = inbox / "objects" / SHA
    obj.unlink()
    os.mkfifo(obj)
    results = {}

    def run():
        with _client(inbox) as c:
            results["object"] = c.get(f"/api/inbox/object/{SHA}").status_code
            results["messages"] = _messages(c).status_code

    worker = threading.Thread(target=run, daemon=True)
    worker.start()
    worker.join(5)
    if worker.is_alive():  # unblock a reader stuck on open() so the suite can finish
        os.close(os.open(obj, os.O_WRONLY | os.O_NONBLOCK))
        worker.join(5)
        pytest.fail("reading a FIFO object blocked the request")
    assert results == {"object": 500, "messages": 500}


def test_object_swapped_after_check_serves_checked_bytes(inbox, tmp_path, monkeypatch):
    outside = tmp_path / "outside.bin"
    outside.write_bytes(OUTSIDE)
    obj = inbox / "objects" / SHA
    real_detect = inbox_router.detect_mime

    def detect_then_swap(arg):
        # Replace the object with a symlink between the server's check and its read.
        if obj.is_file() and not obj.is_symlink():
            obj.unlink()
            obj.symlink_to(outside)
        return real_detect(arg)

    monkeypatch.setattr(inbox_router, "detect_mime", detect_then_swap)
    with _client(inbox) as c:
        r = c.get(f"/api/inbox/object/{SHA}")
    assert obj.is_symlink()  # the swap really happened during the request
    assert r.status_code == 200 and r.content == JPEG
    assert r.headers["content-type"] == "image/jpeg"


def test_object_range_requests(inbox):
    with _client(inbox) as c:
        r = c.get(f"/api/inbox/object/{SHA}", headers={"Range": "bytes=1-3"})
        assert r.status_code == 206 and r.content == JPEG[1:4]
        assert r.headers["content-range"] == f"bytes 1-3/{len(JPEG)}"
        r = c.get(f"/api/inbox/object/{SHA}", headers={"Range": "bytes=0-1,4-5"})
        assert r.status_code == 206 and JPEG[0:2] in r.content and JPEG[4:6] in r.content
        r = c.get(f"/api/inbox/object/{SHA}")
        assert r.headers["content-length"] == str(len(JPEG)) and r.content == JPEG


def test_object_response_ignores_pathsend(inbox):
    # A server offering pathsend would reopen the path; the pinned fd must be used.
    fd = os.open(inbox / "objects" / SHA, os.O_RDONLY)
    response = inbox_router._OpenFileResponse(fd, media_type="image/jpeg")
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": "GET", "headers": [], "asgi": {"spec_version": "2.4"},
             "extensions": {"http.response.pathsend": {}}}
    anyio.run(response, scope, receive, send)
    assert sent[0]["type"] == "http.response.start"
    assert all(m["type"] != "http.response.pathsend" for m in sent)
    assert b"".join(m.get("body", b"") for m in sent) == JPEG


def test_pagination_with_equal_timestamps(tmp_path):
    d = tmp_path / "dm_inbox"
    d.mkdir()
    db = open_store(d / "inbox.sqlite")
    rows = [InboxRow("1", k, 258, "p", False, "incoming", 1700000000, k.decode(), [], b"v")
            for k in (b"x1", b"x2", b"x3")]
    upsert_rows(db, rows, seen_at=1.0, wal_event_at=None, source="db")
    db.close()
    seen = []
    with _client(d) as c:
        params = {"account": "1", "peer_id": "258", "limit": 2}
        while True:
            page = c.get("/api/inbox/messages", params=params).json()
            seen += [m["text"] for m in page]
            if len(page) < 2:
                break
            params = {**params, "before_ts": page[-1]["ts"], "before_key": page[-1]["key_hex"]}
    assert sorted(seen) == ["x1", "x2", "x3"] and len(seen) == 3


def test_corrupt_page_reported_not_healthy(tmp_path):
    d = tmp_path / "dm_inbox"
    d.mkdir()
    db = open_store(d / "inbox.sqlite")
    rows = [InboxRow("1", f"k{i}".encode(), 258, "p", False, "incoming", 1700000000 + i, "x" * 400, [], b"v" * 400)
            for i in range(400)]
    upsert_rows(db, rows, seen_at=1.0, wal_event_at=None, source="db")
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    db.close()
    raw = bytearray((d / "inbox.sqlite").read_bytes())
    for off in range(4096 * 6, min(len(raw), 4096 * 40), 4096):
        raw[off:off + 64] = b"\xff" * 64
    (d / "inbox.sqlite").write_bytes(bytes(raw))
    with _client(d) as c:
        s = c.get("/api/inbox/status").json()
        assert s["ok"] is False and s["error"]
        r = c.get("/api/inbox/conversations")
        assert r.status_code == 500 and "unreadable" in r.json()["detail"]


def test_inbox_is_independent_of_webui_first_snapshot(inbox):
    app = create_app(webui_first=True, inbox_dir=inbox, account='account-1')
    with TestClient(app, client=LOCAL) as client:
        assert client.get('/api/stats').status_code == 503
        assert client.get('/api/inbox/status').json()['accounts'] == ['1']
        assert [c['account'] for c in client.get('/api/inbox/conversations').json()] == ['1', '1']
        assert client.get('/api/inbox/messages?account=2&peer_id=999').status_code == 404
