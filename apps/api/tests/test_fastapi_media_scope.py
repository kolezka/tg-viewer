"""Conversation and date scope on /api/media, on the synthetic ui-parsed fixture."""
from __future__ import annotations

import pytest

BASE_TS = 1767225600
GROUP = str((1 << 32) | 500)
# Photo n is linked to sender n % 6 at BASE_TS + 100000 + n * 600; Ada (101) owns n = 0, 6, ..., 42.
ADA_PHOTOS = 8


def _names(data):
    return [m["filename"] for m in data["media"]]


def test_default_response_is_unchanged_by_the_new_params(ui_client):
    plain = ui_client.get("/api/media", params={"per_page": 1000}).json()
    empty = ui_client.get("/api/media", params={"per_page": 1000, "peer_id": ""}).json()
    assert plain == empty
    assert plain["total"] == 52  # 48 photos, video, audio, document, sticker; avatar and tombstone hidden
    assert plain["counts"]["all"] == 52


def test_peer_id_keeps_only_files_linked_to_that_conversation(ui_client):
    data = ui_client.get("/api/media", params={"peer_id": "101", "per_page": 1000}).json()
    assert data["total"] == ADA_PHOTOS
    assert all(m["linked_message"]["peer_id"] == 101 for m in data["media"])
    assert data["counts"]["all"] == ADA_PHOTOS


def test_peer_id_accepts_a_list_and_reaches_group_media(ui_client):
    data = ui_client.get("/api/media", params={"peer_id": f"101,{GROUP}", "per_page": 1000}).json()
    assert data["total"] == ADA_PHOTOS + 2  # video and audio sample sit in the group
    assert {"sample-clip.mp4", "sample-tone.m4a"} <= set(_names(data))


def test_peer_id_with_hidden_type_still_needs_the_type(ui_client):
    # The tombstone is linked to Bruno (102) but stays out of the default gallery.
    data = ui_client.get("/api/media", params={"peer_id": "102", "per_page": 1000}).json()
    assert "telegram-cloud-document-2-880001" not in _names(data)
    data = ui_client.get("/api/media", params={"peer_id": "102", "type": "deleted"}).json()
    assert _names(data) == ["telegram-cloud-document-2-880001"]


def test_since_until_bound_the_linked_message_time(ui_client):
    since = BASE_TS + 100000
    until = since + 5 * 600  # photos 0..5
    data = ui_client.get("/api/media", params={"since": since, "until": until, "per_page": 1000}).json()
    assert data["total"] == 6
    assert all(since <= m["linked_message"]["timestamp"] <= until for m in data["media"])


def test_date_filter_excludes_unlinked_files(ui_client):
    data = ui_client.get("/api/media", params={"since": 0, "type": "sticker"}).json()
    assert data["total"] == 0
    assert ui_client.get("/api/media", params={"type": "sticker"}).json()["total"] == 1


def test_scope_combines_with_search(ui_client):
    data = ui_client.get("/api/media", params={"peer_id": "101", "search": "900006"}).json()
    assert _names(data) == ["telegram-cloud-photo-size-2-900006-y"]


def _linked_ts(item):
    return (item["linked_message"] or {}).get("timestamp")


def test_gallery_orders_by_linked_message_time_and_puts_unlinked_last(ui_client):
    media = ui_client.get("/api/media", params={"type": "", "per_page": 1000}).json()["media"]
    stamps = [_linked_ts(m) for m in media]
    linked = [ts for ts in stamps if ts is not None]
    assert linked == sorted(linked, reverse=True)
    first_unlinked = stamps.index(None)
    assert all(ts is None for ts in stamps[first_unlinked:])


# Catalog order, filenames and file ids all disagree with the linked message time,
# so only the linked message date can produce the expected order.
SHUFFLED_CATALOG = [
    {"filename": "a-unlinked", "media_type": "photo", "linked_message": None},
    {"filename": "b-oldest", "media_type": "photo", "linked_message": {"peer_id": 101, "timestamp": 1000}},
    {"filename": "c-no-time", "media_type": "photo", "linked_message": {"peer_id": 101}},
    {"filename": "d-newest", "media_type": "photo", "linked_message": {"peer_id": 101, "timestamp": 3000}},
    {"filename": "e-middle", "media_type": "photo", "linked_message": {"peer_id": 101, "timestamp": 2000}},
]


@pytest.fixture
def shuffled_client(ui_client):
    databases = ui_client.app.state.app_state.databases
    (account,) = databases
    original = databases[account]["media_catalog"]
    databases[account]["media_catalog"] = [dict(e) for e in SHUFFLED_CATALOG]
    yield ui_client
    databases[account]["media_catalog"] = original


def test_sort_uses_linked_message_date_not_catalog_order(shuffled_client):
    data = shuffled_client.get("/api/media", params={"per_page": 1000}).json()
    assert _names(data) == ["d-newest", "e-middle", "b-oldest", "a-unlinked", "c-no-time"]


def test_date_range_uses_linked_message_date_and_drops_undated(shuffled_client):
    data = shuffled_client.get("/api/media", params={"since": 1500, "until": 3000, "per_page": 1000}).json()
    assert _names(data) == ["d-newest", "e-middle"]
    data = shuffled_client.get("/api/media", params={"since": 0, "per_page": 1000}).json()
    assert _names(data) == ["d-newest", "e-middle", "b-oldest"]
    assert data["counts"]["all"] == 3


@pytest.mark.parametrize(
    "params",
    [
        {"peer_id": "abc"},
        {"peer_id": "101,"},
        {"peer_id": "101;102"},
        {"since": "yesterday"},
        {"until": "1.5"},
        {"since": BASE_TS + 10, "until": BASE_TS},
    ],
)
def test_invalid_scope_is_rejected(ui_client, params):
    assert ui_client.get("/api/media", params=params).status_code == 422


def test_mini_fixture_default_is_unchanged(fastapi_client):
    data = fastapi_client.get("/api/media").json()
    assert data["total"] == 1
    assert data["counts"] == {"all": 1, "photo": 1}
