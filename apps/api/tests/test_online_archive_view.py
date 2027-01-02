"""The account sync archive shown next to the local export (synthetic data only)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.account_sync import ACCOUNT_DIR_NAME, ARCHIVE_NAME
from api.app import create_app
from api.online_archive import postbox_peer_id, read_archive
from tg_core.archive_store import apply_page, create_archive

from .conftest import UI_FIXTURE_DIR

ACCOUNT = "777000111"
SRC = "telegram-account-sync"
# Dialog 103 is the local "Clara Moss" user, -500 the local basic group 4294967796
# ("Garden Club"); -1000009990001 exists only online.
SHARED_USER, SHARED_GROUP, ONLINE_ONLY = "103", "-500", "-1000009990001"
BASE = 1767400000  # newer than every local row (local newest is 1767376500)


def _archive_path(settings: Path) -> Path:
    return settings.parent / ACCOUNT_DIR_NAME / ARCHIVE_NAME


def build_archive(path: Path, *, version: int | None = None) -> None:
    """A v2 archive via archive_store, plus the v3 side tables the live sync adds."""
    path.parent.mkdir(parents=True, exist_ok=True)
    db = create_archive(path)
    try:
        apply_page(db, ACCOUNT, SHARED_USER, None, None, [(1, "online hello clara"), (2, "zebra online second")],
                   source=SRC, observed_at=BASE)
        apply_page(db, ACCOUNT, SHARED_GROUP, None, None, [(10, "garden online note")], source=SRC, observed_at=BASE)
        apply_page(db, ACCOUNT, ONLINE_ONLY, None, None, [(5, "channel post zebra"), (6, "channel removed post")],
                   source=SRC, observed_at=BASE)
        # An edit: the trigger keeps the earlier text in prior_observations.
        db.execute("UPDATE messages SET text='zebra online second (edited)', observed_at=? WHERE message_id=2",
                   (BASE + 50,))
        db.executescript("""
            CREATE TABLE IF NOT EXISTS message_meta(account TEXT NOT NULL, peer TEXT NOT NULL, message_id INTEGER NOT NULL,
                date INTEGER, outgoing INTEGER, edit_date INTEGER, media_type TEXT, media_name TEXT,
                media_size INTEGER, media_mime TEXT, PRIMARY KEY(account,peer,message_id));
            CREATE TABLE IF NOT EXISTS message_deletions(account TEXT NOT NULL, peer TEXT NOT NULL, message_id INTEGER NOT NULL,
                observed_at INTEGER NOT NULL, source TEXT NOT NULL, resolution TEXT NOT NULL,
                PRIMARY KEY(account,peer,message_id));
            CREATE TABLE IF NOT EXISTS peers(account TEXT NOT NULL, peer TEXT NOT NULL, title TEXT NOT NULL, kind TEXT,
                PRIMARY KEY(account,peer));
        """)
        db.executemany("INSERT INTO message_meta(account,peer,message_id,date,outgoing,edit_date) VALUES (?,?,?,?,?,?)", [
            (ACCOUNT, SHARED_USER, 1, BASE + 10, 0, None),
            (ACCOUNT, SHARED_USER, 2, BASE + 20, 1, BASE + 50),
            (ACCOUNT, SHARED_GROUP, 10, BASE + 30, 0, None),
            (ACCOUNT, ONLINE_ONLY, 5, BASE + 40, 0, None),
            (ACCOUNT, ONLINE_ONLY, 6, BASE + 60, 0, None),
        ])
        db.execute("INSERT INTO message_deletions VALUES (?,?,?,?,?,?)",
                   (ACCOUNT, ONLINE_ONLY, 6, BASE + 70, "live", "chat_id"))
        db.execute("INSERT INTO peers VALUES (?,?,?,?)", (ACCOUNT, ONLINE_ONLY, "Synthetic Channel", "channel"))
        if version is not None:
            db.execute(f"PRAGMA user_version={version}")
        db.commit()
    finally:
        db.close()


def _client(settings: Path) -> TestClient:
    return TestClient(create_app(str(UI_FIXTURE_DIR), settings_path=settings))


@pytest.fixture
def settings(tmp_path: Path) -> Path:
    return tmp_path / "settings.json"


@pytest.fixture
def online_client(settings: Path):
    build_archive(_archive_path(settings))
    with _client(settings) as client:
        yield client


def _all(client: TestClient, **params) -> list[dict]:
    return client.get("/api/messages", params={"per_page": 1000, **params}).json()["messages"]


def test_postbox_peer_id_maps_marked_dialog_ids():
    assert postbox_peer_id("103") == 103
    assert postbox_peer_id("-500") == (1 << 32) | 500
    assert postbox_peer_id("-1000009990001") == (2 << 32) | 9990001
    assert postbox_peer_id("x") is None


def test_chats_include_online_conversations_with_origin(online_client):
    chats = {c["id"]: c for c in online_client.get("/api/chats").json()}
    clara = chats["103"]
    assert clara["origin"] == "both" and clara["online_count"] == 2
    assert clara["message_count"] == 13 + 2
    assert f"online:{ACCOUNT}" in clara["databases"]
    assert chats["4294967796"]["origin"] == "both"
    only = chats[f"online:{ACCOUNT}:{ONLINE_ONLY}"]
    assert only["origin"] == "online" and only["name"] == "Synthetic Channel" and only["type"] == "channel"
    assert only["message_count"] == 2 and only["last_message"] == BASE + 60
    assert chats["102"]["origin"] == "local"
    online_ids = {c["id"] for c in online_client.get("/api/chats", params={"source": "online"}).json()}
    assert online_ids == {"103", "4294967796", f"online:{ACCOUNT}:{ONLINE_ONLY}"}
    local_ids = {c["id"] for c in online_client.get("/api/chats", params={"source": "local"}).json()}
    assert f"online:{ACCOUNT}:{ONLINE_ONLY}" not in local_ids and "103" in local_ids


def test_message_pages_mix_sources_in_time_order(online_client):
    rows = _all(online_client, order="desc")
    assert [r["origin"] for r in rows[:5]] == ["online"] * 5
    assert [r["message_id"] for r in rows[:5]] == [6, 5, 10, 2, 1]
    ts = [r["timestamp"] for r in rows if r["timestamp"]]
    assert ts == sorted(ts, reverse=True)
    assert {r["origin"] for r in rows} == {"local", "online"}
    # One conversation, both sources, per-row origin.
    clara = _all(online_client, peer_id="103", order="asc")
    assert len(clara) == 15
    assert [r["origin"] for r in clara[-2:]] == ["online", "online"]
    assert all(r["origin"] == "local" for r in clara[:-2])
    page = online_client.get("/api/messages", params={"peer_id": "103", "per_page": 50}).json()
    assert page["peer_totals"] == {"103": 15}
    only = _all(online_client, source="online")
    assert len(only) == 5 and all(r["origin"] == "online" for r in only)
    assert all(r["origin"] == "local" for r in _all(online_client, source="local"))
    hits = _all(online_client, search="zebra")
    assert {r["origin"] for r in hits} == {"online"} and len(hits) == 2
    dated = _all(online_client, since=BASE + 15, until=BASE + 45)
    assert [r["message_id"] for r in dated] == [5, 10, 2]


def test_online_keys_are_stable_and_anchor(online_client, settings):
    rows = _all(online_client, source="online", order="asc")
    keys = [r["key"] for r in rows]
    assert keys[0] == f"online:{ACCOUNT}:{SHARED_USER}:1"
    page = online_client.get("/api/messages", params={"peer_id": "103", "order": "asc", "per_page": 4,
                                                       "anchor": keys[1]}).json()
    assert page["anchor_offset"] == 14
    assert keys[1] in [m["key"] for m in page["messages"]]
    # Same keys after a reload of the archive file.
    with _client(settings) as again:
        assert [r["key"] for r in _all(again, source="online", order="asc")] == keys
    stale = online_client.get("/api/messages", params={"anchor": f"online:{ACCOUNT}:{SHARED_USER}:999"})
    assert stale.status_code == 404


def test_removed_online_row_key_goes_stale(online_client, settings):
    key = f"online:{ACCOUNT}:{SHARED_USER}:1"
    assert online_client.get("/api/messages", params={"anchor": key}).status_code == 200
    db = sqlite3.connect(_archive_path(settings))
    db.execute("DELETE FROM messages WHERE message_id=1")
    db.commit()
    db.close()
    online_client.app.state.online_source.invalidate()
    assert online_client.get("/api/messages", params={"anchor": key}).status_code == 404


def test_deleted_and_edited_badges_data(online_client):
    rows = {r["message_id"]: r for r in _all(online_client, source="online")}
    assert rows[6]["deleted"] is True and rows[6]["deleted_at"] == BASE + 70
    assert rows[6]["text"] == "channel removed post"
    assert rows[5]["deleted"] is False
    assert rows[2]["edited"] is True
    assert rows[2]["prior_versions"] == [{"text": "zebra online second", "observed_at": BASE}]
    assert rows[1]["edited"] is False
    assert rows[2]["outgoing"] is True and rows[1]["outgoing"] is False


def test_missing_archive_is_an_empty_online_source(settings):
    with _client(settings) as client:
        page = client.get("/api/messages").json()
        assert page["online_status"]["state"] == "absent"
        assert all(r["origin"] == "local" for r in page["messages"])
        assert client.get("/api/messages", params={"source": "online"}).json()["total"] == 0
        assert client.get("/api/chats", params={"source": "online"}).json() == []
        stats = client.get("/api/stats").json()
        assert stats["online_messages"] == 0 and stats["online"]["state"] == "absent"


@pytest.mark.parametrize("damage", ["garbage", "version"])
def test_malformed_archive_is_an_explicit_error(settings, damage):
    path = _archive_path(settings)
    if damage == "garbage":
        path.parent.mkdir(parents=True)
        path.write_bytes(b"this is not a sqlite archive" * 200)
    else:
        build_archive(path, version=99)
    with _client(settings) as client:
        page = client.get("/api/messages").json()
        assert page["online_status"]["state"] == "error" and page["online_status"]["error"]
        assert all(r["origin"] == "local" for r in page["messages"])
        only = client.get("/api/messages", params={"source": "online"})
        assert only.status_code == 503 and only.json()["detail"]["code"] == "online_archive_error"
        assert client.get("/api/chats", params={"source": "online"}).status_code == 503
        stats = client.get("/api/stats").json()
        assert stats["online"]["state"] == "error"


def test_version_3_archive_is_read(settings):
    build_archive(_archive_path(settings), version=3)
    snap = read_archive(_archive_path(settings))
    assert snap.state == "ok" and len(snap.messages) == 5


def test_stats_include_online_rows(online_client, tmp_path):
    stats = online_client.get("/api/stats").json()
    assert stats["online_messages"] == 5
    assert stats["total_messages"] == 90 + 5
    # 10 local conversations; two online ones merge, one is new.
    assert stats["total_chats"] == 11 and stats["online_chats"] == 1
    flow = stats["weekly_flow"]
    sent = sum(w["sent"] for w in flow["weeks"]) + flow["undated_sent"]
    with _client(tmp_path / "no-archive" / "settings.json") as local_only:
        base = local_only.get("/api/stats").json()["weekly_flow"]
    base_sent = sum(w["sent"] for w in base["weeks"]) + base["undated_sent"]
    assert sent == base_sent + 1


def test_archive_change_hook_refreshes_the_index(online_client, settings):
    before = online_client.get("/api/messages", params={"source": "online"}).json()["total"]
    db = sqlite3.connect(_archive_path(settings))
    apply_page(db, ACCOUNT, "424242", None, None, [(1, "fresh online row")], source=SRC, observed_at=BASE)
    db.close()
    online_client.app.state.account_sync.on_archive_changed()
    assert online_client.get("/api/messages", params={"source": "online"}).json()["total"] == before + 1


def test_webui_first_browses_existing_sync_without_a_local_snapshot(settings, tmp_path):
    from .test_pipeline_api import FakeExecutor, _wait_finished

    build_archive(_archive_path(settings))
    executor = FakeExecutor(parsed_source=UI_FIXTURE_DIR)
    gate = executor.block('parse')
    with TestClient(create_app(webui_first=True, settings_path=settings, stage_executor=executor,
                               backup_root=tmp_path / 'runs'), client=("127.0.0.1", 12345)) as client:
        response = client.get('/api/messages', params={'source': 'online', 'search': 'zebra'})
        assert response.status_code == 200, response.text
        assert response.json()['total'] == 2
        assert client.get('/api/stats').json()['total_messages'] == 5
        assert len(client.get('/api/chats').json()) == 3
        status = client.get('/api/pipeline/status').json()
        assert status['archive_loaded'] is False
        assert status['online']['messages'] == 5
        for path in ('/api/users', '/api/media', '/api/export-data', '/api/messages?source=local'):
            assert client.get(path).json()['detail']['code'] == 'archive_not_loaded'
        key = f'online:{ACCOUNT}:{SHARED_USER}:2'
        assert client.post('/api/pipeline/runs', json={}).status_code == 202
        try:
            assert executor.entered['parse'].wait(5)
            row = client.get('/api/messages', params={'anchor': key, 'per_page': 1}).json()['messages'][0]
            assert row['key'] == key and row['peer_id'] == f'online:{ACCOUNT}:103'
        finally:
            gate.set()
        assert _wait_finished(client)['archive_loaded'] is True
        row = client.get('/api/messages', params={'anchor': key, 'per_page': 1}).json()['messages'][0]
        assert row['key'] == key and str(row['peer_id']) == '103'
        assert client.get('/api/stats').json()['total_messages'] == 95


def test_webui_first_distinguishes_broken_sync_from_missing_snapshot(settings):
    build_archive(_archive_path(settings), version=99)
    with TestClient(create_app(webui_first=True, settings_path=settings)) as client:
        for path in ('/api/messages', '/api/chats?source=online', '/api/stats'):
            result = client.get(path)
            assert result.status_code == 503
            assert result.json()['detail']['code'] == 'online_archive_error'
        assert client.get('/api/pipeline/status').json()['online']['state'] == 'error'


def test_scoped_snapshot_does_not_mix_an_unrelated_sync(settings):
    build_archive(_archive_path(settings))
    with TestClient(create_app(str(UI_FIXTURE_DIR), account='2000000002', settings_path=settings)) as client:
        assert client.get('/api/stats').json()['online_messages'] == 0
        assert client.get('/api/messages?source=online').json()['total'] == 0
        assert client.get('/api/stats').json()['total_messages'] == 90


def test_pipeline_view_detects_repeat_edits_with_unchanged_counts(online_client, settings):
    before = online_client.get('/api/pipeline/status').json()
    assert online_client.get('/api/pipeline/status').json() == before
    db = sqlite3.connect(_archive_path(settings))
    try:
        with db:
            db.execute("UPDATE messages SET text='revised again', observed_at=? WHERE message_id=2", (BASE + 75,))
    finally:
        db.close()
    online_client.app.state.account_sync.on_archive_changed()
    after = online_client.get('/api/pipeline/status').json()
    assert after['online'] == before['online']
    assert after.get('online_revision') != before.get('online_revision')


def test_listener_heartbeat_keeps_visible_revision(online_client, settings):
    from tg_core.archive_store import set_listening_mark

    before = online_client.get('/api/pipeline/status').json()
    db = sqlite3.connect(_archive_path(settings))
    try:
        set_listening_mark(db, ACCOUNT, BASE + 90)
    finally:
        db.close()
    online_client.app.state.online_source.invalidate()
    assert online_client.get('/api/pipeline/status').json() == before


def test_merged_chat_keeps_the_old_filter_id(online_client):
    get = online_client.get
    old = f'online:{ACCOUNT}:{SHARED_USER}'
    merged = get('/api/chats', params={'ids': old}).json()
    assert [c['id'] for c in merged] == ['103']
    assert merged[0]['online_ids'] == [old]
    assert get('/api/chats', params={'ids': 'online:88:103'}).json() == []


@pytest.mark.parametrize('source,include,exclude', [('online', 'since', 'until'), ('local', 'until', 'since')])
def test_merged_chat_dates_use_only_the_selected_source(online_client, source, include, exclude):
    scope = {'ids': '103', 'source': source}
    assert len(online_client.get('/api/chats', params={**scope, include: BASE}).json()) == 1
    assert online_client.get('/api/chats', params={**scope, exclude: BASE}).json() == []


def test_multiple_synced_accounts_never_join_the_same_local_conversation(online_client, settings):
    db = sqlite3.connect(_archive_path(settings))
    try:
        apply_page(db, '88', SHARED_USER, None, None, [(1, 'another account')], source=SRC, observed_at=BASE)
    finally:
        db.close()
    online_client.app.state.online_source.invalidate()
    chats = {c['id'] for c in online_client.get('/api/chats').json()}
    assert {'103', f'online:{ACCOUNT}:103', 'online:88:103'} <= chats
    assert len(_all(online_client, peer_id='103')) == 13
    assert len(_all(online_client, peer_id=f'online:{ACCOUNT}:103')) == 2
    assert [r['text'] for r in _all(online_client, peer_id='online:88:103')] == ['another account']


def test_damaged_local_export_does_not_block_explicit_online_requests(settings, tmp_path):
    build_archive(_archive_path(settings))
    directory = tmp_path / 'parsed' / 'account-7'
    directory.mkdir(parents=True)
    (directory / 'messages.json').write_text('not json')
    with TestClient(create_app(directory.parent, settings_path=settings)) as client:
        for path in ('/api/messages', '/api/chats'):
            assert client.get(path).status_code == 422
            assert client.get(path, params={'source': 'local'}).status_code == 422
            assert client.get(path, params={'source': 'online'}).status_code == 200
        assert client.get('/api/messages?source=online').json()['total'] == 5
        assert client.get('/api/pipeline/status').json()['local_error']


def test_matching_text_time_and_direction_keep_independent_source_rows(tmp_path, settings):
    import json
    from contextlib import closing

    local = tmp_path / 'parsed' / 'account-101'
    local.mkdir(parents=True)
    (local / 'messages.json').write_text(json.dumps([
        {'peer_id': 42, 'timestamp': BASE, 'outgoing': True, 'text': 'same text'},
    ]))
    path = _archive_path(settings)
    path.parent.mkdir(parents=True)
    with closing(create_archive(path)) as db:
        apply_page(db, '202', '42', None, None, [(7, 'same text')], source=SRC, observed_at=BASE,
                   meta={7: {'date': BASE, 'outgoing': 1}})
    with TestClient(create_app(local.parent, settings_path=settings)) as client:
        rows = _all(client, search='same text')
        assert len(rows) == 2
        assert {r['origin'] for r in rows} == {'local', 'online'}
        assert len({r['key'] for r in rows}) == 2
        for row in rows:
            assert _all(client, source=row['origin'], anchor=row['key']) == [row]
        stats = client.get('/api/stats').json()
        assert stats['total_messages'] == 2 and stats['online_messages'] == 1
