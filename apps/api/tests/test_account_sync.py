"""Telegram account sync. Synthetic only.

Every client is api.account_sync_fake.FakeTelegramClient injected at the
factory boundary: no test opens a network connection, logs in to a real
account or reads an existing Telegram session.
"""
from __future__ import annotations

import logging
import sqlite3
import stat
import threading
import time

import pytest
from fastapi.testclient import TestClient
from telethon import errors

from api.account_sync import (
    ACCOUNT_DIR_NAME,
    FAKE_CLIENT_ENV,
    AccountSyncManager,
    client_factory_from_env,
    map_messages,
)
from api.account_sync_fake import FakeDialog, FakeTelegramWorld
from api.app import create_app

JSON = {"Content-Type": "application/json"}
API_ID = "1234567"
API_HASH = "0123456789abcdef0123456789abcdef"
PHONE = "+48500600700"
PASSWORD = "correct horse battery"


def world(**kw) -> FakeTelegramWorld:
    kw.setdefault("dialogs", [FakeDialog(101, "Friend", list(range(1, 8))), FakeDialog(-5, "Group", [1, 2, 3])])
    return FakeTelegramWorld(**kw)


def manager(tmp_path, w, **kw) -> AccountSyncManager:
    kw.setdefault("page_size", 3)
    return AccountSyncManager(tmp_path / ACCOUNT_DIR_NAME, w.factory, **kw)


def login(m: AccountSyncManager, w: FakeTelegramWorld):
    m.start_login(API_ID, API_HASH, PHONE)
    status = m.submit_code(w.code)
    if w.password is not None:
        status = m.submit_password(w.password)
    return status


def archive_rows(m: AccountSyncManager):
    db = sqlite3.connect(m.archive_path)
    try:
        return db.execute("SELECT account, peer, message_id, text, source FROM messages ORDER BY peer, message_id").fetchall()
    finally:
        db.close()


@pytest.fixture
def mk(tmp_path):
    made = []

    def build(w, **kw):
        m = manager(tmp_path, w, **kw)
        made.append(m)
        return m

    yield build
    for m in made:
        m.shutdown()


# ── login state machine ──────────────────────────────────────────────────────


def test_login_state_machine_without_2fa(mk):
    w = world()
    m = mk(w)
    assert m.status().state == "needs_login" and m.status().login_step == "credentials"

    after_send = m.start_login(API_ID, API_HASH, PHONE)
    assert after_send.state == "needs_login" and after_send.login_step == "code"

    done = m.submit_code(w.code)
    assert done.state == "idle" and done.logged_in and done.login_step is None
    assert done.account_name == "Fixture Owner"
    assert m.session_path.is_file()


def test_login_with_2fa_requires_password_step(mk):
    w = world(password=PASSWORD)
    m = mk(w)
    m.start_login(API_ID, API_HASH, PHONE)
    needs_pw = m.submit_code(w.code)
    assert needs_pw.login_step == "password" and not needs_pw.logged_in

    with pytest.raises(Exception) as bad:
        m.submit_password("wrong")
    assert bad.value.code == "invalid_password"
    assert m.status().login_step == "password"  # a wrong password keeps the step

    ok = m.submit_password(PASSWORD)
    assert ok.logged_in and ok.state == "idle"


def test_invalid_code_keeps_code_step_and_valid_code_still_works(mk):
    w = world()
    m = mk(w)
    m.start_login(API_ID, API_HASH, PHONE)
    with pytest.raises(Exception) as bad:
        m.submit_code("99999")
    assert bad.value.code == "invalid_code"
    assert "not valid" in bad.value.message
    assert m.status().login_step == "code"
    assert m.submit_code(w.code).logged_in


def test_steps_out_of_order_are_refused(mk):
    m = mk(world())
    with pytest.raises(Exception) as early:
        m.submit_code("12345")
    assert early.value.code == "wrong_login_step" and early.value.http_status == 409


def test_wrong_api_hash_is_rejected_and_forgotten(mk):
    m = mk(world())
    with pytest.raises(Exception) as bad:
        m.start_login(API_ID, "f" * 32, PHONE)
    assert "api_id and api_hash" in bad.value.message
    assert not m.credentials_path.exists() and not m.session_path.exists()
    assert m.status().login_step == "credentials"


def test_input_validation_before_any_client_call(mk):
    w = world()
    m = mk(w)
    for args in (("abc", API_HASH, PHONE), (API_ID, "short", PHONE), (API_ID, API_HASH, "call me")):
        with pytest.raises(Exception):
            m.start_login(*args)
    assert w.calls == []


# ── files and secrets ────────────────────────────────────────────────────────


def test_credentials_and_session_are_0600_in_a_0700_dir(mk):
    m = mk(world(password=PASSWORD))
    login(m, m.client_factory.__self__)
    m.start_sync()
    m.wait_idle()
    for path in (m.credentials_path, m.session_path, m.archive_path):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600, path
    assert stat.S_IMODE(m.account_dir.stat().st_mode) == 0o700


def test_secrets_never_in_responses_or_logs(tmp_path, caplog):
    caplog.set_level(logging.DEBUG)
    w = world(password=PASSWORD)
    app = create_app(settings_path=tmp_path / "settings.json", telegram_client_factory=w.factory)
    bodies = []
    with TestClient(app) as client:
        r = client.post("/api/account-sync/login", headers=JSON, json={"api_id": API_ID, "api_hash": API_HASH, "phone": PHONE})
        bodies.append(r.text)
        assert r.status_code == 200 and r.json()["login_step"] == "code"
        bodies.append(client.post("/api/account-sync/login/code", headers=JSON, json={"code": "11111"}).text)
        bodies.append(client.post("/api/account-sync/login/code", headers=JSON, json={"code": w.code}).text)
        bodies.append(client.post("/api/account-sync/login/password", headers=JSON, json={"password": "nope " + PASSWORD}).text)
        r = client.post("/api/account-sync/login/password", headers=JSON, json={"password": PASSWORD})
        bodies.append(r.text)
        assert r.json()["logged_in"] is True
        # A malformed body must not be echoed back in the 422 either.
        bad = client.post("/api/account-sync/login", headers=JSON, json={"api_id": API_ID, "api_hash": API_HASH, "phone": PHONE, "x": PASSWORD})
        assert bad.status_code == 422
        bodies.append(bad.text)
        bodies.append(client.get("/api/account-sync/status").text)
        bodies.append(client.get("/api/settings/collection").text)
    text = "\n".join(bodies) + "\n" + caplog.text
    for secret in (API_HASH, PHONE, PHONE.lstrip("+"), PASSWORD, w.code, API_ID):
        assert secret not in text, secret


def test_error_reasons_are_fixed_and_redacted(mk):
    w = world()
    m = mk(w)
    login(m, w)

    class Leaky(errors.RPCError):
        def __init__(self):
            super().__init__(request=None, message=f"leak {API_HASH} /Users/someone/secret.session")

    w.broken[101] = Leaky()
    m.start_sync()
    status = m.wait_idle()
    friend = status.dialogs[0]
    assert friend.state == "error"
    assert friend.error == "Telegram returned an error (Leaky)."
    m._secrets.add("sekret-value")
    assert m._safe("x sekret-value /a/b/c 987654321") == "x <redacted> <path> <number>"


# ── adapter ──────────────────────────────────────────────────────────────────


def test_map_messages_keeps_ids_and_text_and_blanks_media_only():
    from types import SimpleNamespace as NS

    rows = map_messages([NS(id=5, message="hi"), NS(id=4, message=None), None, NS(id="x", message="skip"), NS(id=3)])
    assert rows == [(5, "hi"), (4, ""), (3, "")]


def test_sync_writes_every_dialog_into_the_archive_store(mk):
    w = world()
    m = mk(w)
    login(m, w)
    m.start_sync()
    status = m.wait_idle()
    assert status.state == "idle" and status.last_error is None
    assert [d.state for d in status.dialogs] == ["done", "done"]
    assert [d.messages for d in status.dialogs] == [7, 3]
    rows = archive_rows(m)
    assert len(rows) == 10
    assert ("4242", "101", 7, "synthetic message 7 in chat 101", "telegram-account-sync") in rows
    assert status.archived_messages == 10 and status.archived_conversations == 2
    # Pages walk backwards by offset_id: 0, then the smallest id of the previous page.
    offsets = [c[2] for c in w.calls if c[0] == "get_messages" and c[1] == 101]
    assert offsets == [0, 5, 2]


def test_resume_from_saved_cursor(mk):
    w = world(dialogs=[FakeDialog(101, "Friend", list(range(1, 11)))])
    m = mk(w)
    login(m, w)
    # Second page fails once with a flood wait above the limit: the run stops, page one is committed.
    original = w.factory

    calls = {"n": 0}

    def flaky_factory(*a):
        client = original(*a)
        real = client.get_messages

        async def get_messages(entity, limit, *, offset_id=0):
            calls["n"] += 1
            if calls["n"] == 2:
                raise errors.FloodWaitError(request=None, capture=10_000)
            return await real(entity, limit, offset_id=offset_id)

        client.get_messages = get_messages
        return client

    m.client_factory = flaky_factory
    m.start_sync()
    failed = m.wait_idle()
    assert failed.state == "error" and "flood wait" in failed.last_error
    db = sqlite3.connect(m.archive_path)
    assert db.execute("SELECT cursor FROM history").fetchone() == ("8",)
    db.close()

    m.client_factory = original
    w.calls.clear()
    m.start_sync()
    assert m.wait_idle().state == "idle"
    offsets = [c[2] for c in w.calls if c[0] == "get_messages"]
    assert offsets[0] == 8  # resumed at the saved cursor, not from the newest message
    assert len(archive_rows(m)) == 10


def test_short_flood_wait_is_waited_out(mk):
    w = world(flood_once={101: 0})
    m = mk(w)
    login(m, w)
    m.start_sync()
    assert m.wait_idle().state == "idle"
    assert len(archive_rows(m)) == 10


def test_completed_dialog_only_fetches_messages_newer_than_the_archive(mk):
    w = world()
    m = mk(w)
    login(m, w)
    m.start_sync()
    m.wait_idle()
    w.calls.clear()
    w.send(101, 8, "arrived while no run was active")
    m.start_sync()
    m.wait_idle()
    fetches = [c for c in w.calls if c[0] == "get_messages"]
    # No history page again: only a catch-up above the newest archived id per chat.
    assert fetches and all(c[3] > 0 for c in fetches)
    assert ("101", 8, "arrived while no run was active") in [(p, i, t) for _, p, i, t, _ in archive_rows(m)]


def test_revoked_session_goes_back_to_login(mk):
    w = world()
    m = mk(w)
    login(m, w)
    w.revoked = True
    m.start_sync()
    status = m.wait_idle()
    assert status.state == "needs_login" and status.login_step == "credentials" and not status.logged_in


# ── run control ──────────────────────────────────────────────────────────────


def slow_world():
    return world(page_delay=0.05, dialogs=[FakeDialog(101, "Friend", list(range(1, 200)))])


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached")


def test_no_concurrent_runs(mk):
    w = slow_world()
    m = mk(w)
    login(m, w)
    m.start_sync()
    with pytest.raises(Exception) as second:
        m.start_sync()
    assert second.value.http_status == 409 and second.value.code == "sync_running"
    m.stop_sync()


def test_api_answers_409_while_running(tmp_path):
    w = slow_world()
    app = create_app(settings_path=tmp_path / "settings.json", telegram_client_factory=w.factory)
    with TestClient(app) as client:
        m = app.state.account_sync
        m.page_size = 3
        login(m, w)
        assert client.post("/api/account-sync/runs", headers=JSON, json={}).status_code == 202
        again = client.post("/api/account-sync/runs", headers=JSON, json={})
        assert again.status_code == 409 and again.json()["detail"]["code"] == "sync_running"
        assert client.get("/api/account-sync/status").json()["state"] == "syncing"


def test_switch_off_cancels_the_run(tmp_path):
    w = slow_world()
    app = create_app(settings_path=tmp_path / "settings.json", telegram_client_factory=w.factory)
    with TestClient(app) as client:
        m = app.state.account_sync
        m.page_size = 3
        login(m, w)
        on = client.put("/api/settings/collection", headers=JSON, json={"local_change_capture": False, "telegram_account_sync": True})
        assert on.status_code == 200
        wait_for(lambda: client.get("/api/account-sync/status").json()["dialogs"] and m.status().dialogs[0].messages > 0)
        client.put("/api/settings/collection", headers=JSON, json={"local_change_capture": False, "telegram_account_sync": False})
        assert not m.running
        status = client.get("/api/account-sync/status").json()
        assert status["state"] == "idle"
        fetched = len([c for c in w.calls if c[0] == "get_messages"])
        time.sleep(0.2)
        assert len([c for c in w.calls if c[0] == "get_messages"]) == fetched
        assert fetched < 66  # far from the full 199-message backfill


def test_shutdown_stops_the_task(tmp_path):
    w = slow_world()
    app = create_app(settings_path=tmp_path / "settings.json", telegram_client_factory=w.factory)
    with TestClient(app):
        m = app.state.account_sync
        m.page_size = 3
        login(m, w)
        m.start_sync()
        wait_for(lambda: m.status().dialogs)
        worker = m._worker
    assert not worker.is_alive()
    with pytest.raises(Exception) as after:
        m.start_sync()
    assert after.value.http_status == 503


def test_switch_on_with_a_session_starts_sync_at_boot(tmp_path):
    w = world()
    settings = tmp_path / "settings.json"
    settings.write_text('{"local_change_capture": false, "telegram_account_sync": true}')
    first = create_app(settings_path=settings, telegram_client_factory=w.factory)
    with TestClient(first):
        login(first.state.account_sync, w)
        first.state.account_sync.stop_sync()
    w.calls.clear()
    app = create_app(settings_path=settings, telegram_client_factory=w.factory, restore_account_sync=True)
    with TestClient(app):
        # Switch on: after the backfill the run stays connected and listens.
        wait_for(lambda: app.state.account_sync.status().state == "listening")
        assert any(c[0] == "get_dialogs" for c in w.calls)
    w.calls.clear()
    quiet = create_app(settings_path=settings, telegram_client_factory=w.factory)
    with TestClient(quiet):
        assert w.calls == []


# ── logout ───────────────────────────────────────────────────────────────────


def test_logout_calls_log_out_and_deletes_local_secrets(mk):
    w = world()
    m = mk(w)
    login(m, w)
    status = m.logout()
    assert ("log_out",) in w.calls
    assert not m.session_path.exists() and not m.credentials_path.exists()
    assert status.state == "needs_login" and not status.logged_in and status.last_error is None


def test_logout_deletes_files_even_when_telegram_is_unreachable(mk):
    w = world()
    m = mk(w)
    login(m, w)

    def offline(*a):
        client = w.factory(*a)

        async def log_out():
            raise ConnectionError("network down")

        client.log_out = log_out
        return client

    m.client_factory = offline
    status = m.logout()
    assert not m.session_path.exists() and not m.credentials_path.exists()
    assert "could not revoke" in status.last_error


# ── test-only env switch ─────────────────────────────────────────────────────


def test_fake_env_needs_exact_value_and_explicit_settings(monkeypatch):
    monkeypatch.setenv(FAKE_CLIENT_ENV, "1")
    with pytest.raises(RuntimeError):
        client_factory_from_env()
    monkeypatch.setenv(FAKE_CLIENT_ENV, "synthetic-no-network")
    monkeypatch.delenv("TG_VIEWER_SETTINGS")
    with pytest.raises(RuntimeError):
        client_factory_from_env()
    monkeypatch.setenv("TG_VIEWER_SETTINGS", "/tmp/x/settings.json")
    factory, fake = client_factory_from_env()
    assert fake is True
    monkeypatch.delenv(FAKE_CLIENT_ENV)
    factory, fake = client_factory_from_env()
    assert fake is False and factory.__name__ == "telethon_client_factory"
