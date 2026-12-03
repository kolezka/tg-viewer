"""Date range, ordering, offset and anchor windows on /api/messages, and the
chat filters the search page uses (multi-type, ids, date range)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import create_app

DAY = 86400


# --- date range on the mini fixture (t7 times 1700000005/10/20) ----------------


def test_since_until_are_inclusive(fastapi_client):
    r = fastapi_client.get("/api/messages?since=1700000010&until=1700000020")
    assert r.status_code == 200
    times = sorted(m["timestamp"] for m in r.json()["messages"])
    assert times == [1700000010, 1700000020]


def test_date_filter_excludes_undated_fts_rows(fastapi_client):
    r = fastapi_client.get("/api/messages?since=0")
    assert all(m.get("source") != "fts" for m in r.json()["messages"])
    assert r.json()["total"] == 3


def test_since_only_and_until_only(fastapi_client):
    assert fastapi_client.get("/api/messages?since=1700000011").json()["total"] == 1
    assert fastapi_client.get("/api/messages?until=1700000005").json()["total"] == 1


def test_latest_timestamp_ignores_filters(fastapi_client):
    r = fastapi_client.get("/api/messages?search=bob&until=1700000005")
    assert r.json()["latest_timestamp"] == 1700000020


def test_order_asc_is_reverse_of_desc(fastapi_client):
    asc = [m["key"] for m in fastapi_client.get("/api/messages?order=asc").json()["messages"]]
    desc = [m["key"] for m in fastapi_client.get("/api/messages?order=desc").json()["messages"]]
    assert asc == list(reversed(desc))


def test_every_row_has_unique_key(fastapi_client):
    keys = [m["key"] for m in fastapi_client.get("/api/messages").json()["messages"]]
    assert all(keys)
    assert len(set(keys)) == len(keys)


def test_unknown_anchor_is_404(fastapi_client):
    r = fastapi_client.get("/api/messages?anchor=account-1000000001:t7:111:1:deadbeef0000")
    assert r.status_code == 404


def test_invalid_order_rejected(fastapi_client):
    assert fastapi_client.get("/api/messages?order=sideways").status_code == 422


# --- larger synthetic archive for windows -------------------------------------


@pytest.fixture
def big_client(tmp_path: Path, mini_data_dir: Path):
    root = tmp_path / "parsed"
    shutil.copytree(mini_data_dir, root)
    acct = root / "account-1000000001"
    msgs = [
        {"peer_id": 111, "text": f"line {i:03d}", "timestamp": 1_700_000_000 + i * 60, "outgoing": i % 2 == 0}
        for i in range(200)
    ]
    # Two byte-identical rows must still get distinct keys.
    msgs.append({"peer_id": 111, "text": "dup", "timestamp": 1_700_100_000, "outgoing": False})
    msgs.append({"peer_id": 111, "text": "dup", "timestamp": 1_700_100_000, "outgoing": False})
    (acct / "messages.json").write_text(json.dumps(msgs))
    app = create_app(str(root))
    with TestClient(app) as client:
        client.app.state.app_state.backup_dir = root
        yield client, acct, msgs


def test_identical_rows_get_distinct_keys(big_client):
    client, _, _ = big_client
    rows = client.get("/api/messages?search=dup").json()["messages"]
    assert len(rows) == 2
    assert rows[0]["key"] != rows[1]["key"]


def test_anchor_centers_window(big_client):
    client, _, _ = big_client
    asc = client.get("/api/messages?peer_id=111&order=asc&per_page=1000").json()["messages"]
    target = asc[100]["key"]
    page = client.get(f"/api/messages?peer_id=111&order=asc&per_page=20&anchor={target}").json()
    assert page["anchor_offset"] == 100
    assert page["offset"] == 90
    assert page["messages"][10]["key"] == target


def test_offset_windows_tile_without_gaps_or_duplicates(big_client):
    client, _, _ = big_client
    full = [m["key"] for m in client.get("/api/messages?peer_id=111&order=asc&per_page=1000").json()["messages"]]
    seen: list[str] = []
    off = 0
    while off < len(full):
        page = client.get(f"/api/messages?peer_id=111&order=asc&per_page=37&offset={off}").json()
        assert page["offset"] == off
        seen += [m["key"] for m in page["messages"]]
        off += 37
    assert seen == full


def test_key_survives_reload_and_stale_key_is_404(big_client, tmp_path):
    client, acct, msgs = big_client
    rows = client.get("/api/messages?search=line 150").json()["messages"]
    key = rows[0]["key"]
    # Reload with an extra older row prepended: array positions shift, key must not.
    shifted = [{"peer_id": 111, "text": "older", "timestamp": 1_600_000_000, "outgoing": True}] + msgs
    (acct / "messages.json").write_text(json.dumps(shifted))
    with TestClient(create_app(str(acct.parent))) as reloaded:
        page = reloaded.get(f"/api/messages?peer_id=111&order=asc&per_page=10&anchor={key}").json()
        assert page["messages"][page["anchor_offset"] - page["offset"]]["text"] == "line 150"
    # Reload with that row's text changed: the old key now points nowhere.
    edited = [dict(m, text="changed") if m["text"] == "line 150" else m for m in msgs]
    (acct / "messages.json").write_text(json.dumps(edited))
    with TestClient(create_app(str(acct.parent))) as reloaded:
        assert reloaded.get(f"/api/messages?anchor={key}").status_code == 404


def test_date_window_on_big_archive_is_inclusive(big_client):
    client, _, _ = big_client
    lo, hi = 1_700_000_000 + 10 * 60, 1_700_000_000 + 19 * 60
    page = client.get(f"/api/messages?since={lo}&until={hi}&per_page=100").json()
    assert page["total"] == 10


# --- chats filters (mini fixture indexes one conversation: Alice, 111) -------


def test_chats_multi_type(fastapi_client):
    assert [c["id"] for c in fastapi_client.get("/api/chats?type=channel,user").json()] == ["111"]
    assert fastapi_client.get("/api/chats?type=channel,group").json() == []


def test_chats_fts_type_combines_with_others(fastapi_client):
    # Alice has no FTS rows, so "secret,fts" keeps nothing; "user,fts" keeps her.
    assert fastapi_client.get("/api/chats?type=secret,fts").json() == []
    assert [c["id"] for c in fastapi_client.get("/api/chats?type=user,fts").json()] == ["111"]


def test_chats_ids_filter(fastapi_client):
    assert [c["id"] for c in fastapi_client.get("/api/chats?ids=999,111").json()] == ["111"]
    assert fastapi_client.get("/api/chats?ids=999").json() == []


def test_chats_date_range_inclusive(fastapi_client):
    # Alice's dated messages are at 1700000010 and 1700000020.
    assert [c["id"] for c in fastapi_client.get("/api/chats?since=1700000020").json()] == ["111"]
    assert [c["id"] for c in fastapi_client.get("/api/chats?until=1700000010").json()] == ["111"]
    assert fastapi_client.get("/api/chats?since=1700000021").json() == []
    assert fastapi_client.get("/api/chats?since=1700000011&until=1700000019").json() == []


def test_peer_totals_count_filtered_matches(fastapi_client):
    # Totals cover the whole filtered set, not just the returned page.
    page = fastapi_client.get("/api/messages?search=alice&per_page=1").json()
    assert len(page["messages"]) == 1
    assert page["peer_totals"] == {"111": 2}
