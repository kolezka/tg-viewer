"""People search, profile and recorded memberships on the ui-parsed fixture."""
from __future__ import annotations

SECRET_CHAT = str((3 << 32) | 700)
GROUP = str((1 << 32) | 500)


def _names(data):
    return [u["name"] for u in data["users"]]


def test_people_excludes_groups_and_channels(ui_client):
    data = ui_client.get("/api/users").json()
    assert "Garden Club" not in _names(data)
    assert "Harbour Notices" not in _names(data)
    assert data["total"] == 7


def test_search_by_handle_with_or_without_at(ui_client):
    for q in ("dvale", "@dvale"):
        data = ui_client.get("/api/users", params={"search": q}).json()
        assert _names(data) == ["Dmitri Vale"]


def test_bot_flag_is_exposed(ui_client):
    data = ui_client.get("/api/users", params={"search": "weather"}).json()
    assert data["users"][0]["is_bot"] is True


def test_direct_and_secret_chats_are_recorded_memberships(ui_client):
    user = ui_client.get("/api/users/105").json()
    chats = {m["chat_id"]: m for m in user["memberships"]}
    assert set(chats) == {"105", SECRET_CHAT}
    assert chats[SECRET_CHAT]["type"] == "secret"
    assert all(m["source"] == "direct_chat" for m in user["memberships"])


def test_group_conversations_are_never_memberships(ui_client):
    # The archive has no sender data, so group membership must not be guessed.
    data = ui_client.get("/api/users", params={"per_page": 100}).json()
    for user in data["users"]:
        assert all(m["type"] in {"user", "bot", "secret"} for m in user["memberships"])
    assert ui_client.get("/api/users", params={"conversation": GROUP}).json()["total"] == 0


def test_filter_by_conversation(ui_client):
    data = ui_client.get("/api/users", params={"conversation": SECRET_CHAT}).json()
    assert _names(data) == ["Eun Park"]


def test_search_matches_membership_kind(ui_client):
    # Only Eun has a recorded secret chat; the label is searchable like the UI chip.
    data = ui_client.get("/api/users", params={"search": "secret chat"}).json()
    assert _names(data) == ["Eun Park"]
    data = ui_client.get("/api/users", params={"search": "bot chat"}).json()
    assert _names(data) == ["Weather Bot"]


def test_profile_missing_user_is_404(ui_client):
    assert ui_client.get("/api/users/999999").status_code == 404


def test_filter_by_several_conversations(ui_client):
    data = ui_client.get("/api/users", params={"conversation": f"101,{SECRET_CHAT}"}).json()
    assert _names(data) == ["Ada Fernsby", "Eun Park"]


def test_empty_conversation_filter_is_the_default(ui_client):
    assert ui_client.get("/api/users", params={"conversation": ""}).json() == ui_client.get("/api/users").json()


def test_invalid_conversation_filter_is_rejected(ui_client):
    for bad in ("abc", "101,", "101;102", ",101"):
        assert ui_client.get("/api/users", params={"conversation": bad}).status_code == 422
