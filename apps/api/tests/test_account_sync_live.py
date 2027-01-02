"""Live updates after the account backfill. Synthetic only.

The fake client delivers new, edited and deleted messages to the handlers the
manager registers, and simulates lost connections. No network, no real account.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from contextlib import closing
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from api.account_sync import ACCOUNT_DIR_NAME, AccountSyncManager, LIVE_SOURCE, SYNC_SOURCE
from api.account_sync_fake import FakeDialog, FakeTelegramClient, FakeTelegramWorld
from api.app import create_app
from tg_core import archive_store as store

JSON = {"Content-Type": "application/json"}
API_ID = "1234567"
API_HASH = FakeTelegramWorld().api_hash  # synthetic fixture value, defined once in the fake
PHONE = "+48500600700"
PASSWORD = "test-password-not-real"
FRIEND, OTHER, GROUP, CHANNEL = 101, 102, -5, -1000000000777


def world(**kw) -> FakeTelegramWorld:
    kw.setdefault("dialogs", [
        FakeDialog(FRIEND, "Friend", list(range(1, 8))),
        FakeDialog(GROUP, "Group", [20, 21, 22]),
        FakeDialog(CHANNEL, "Channel", [1, 2, 3]),
    ])
    return FakeTelegramWorld(**kw)


@pytest.fixture
def mk(tmp_path):
    made = []

    def build(w, **kw):
        kw.setdefault("page_size", 3)
        kw.setdefault("connection_check_interval", 0.05)
        kw.setdefault("reconnect_delays", (0.01, 0.01))
        m = AccountSyncManager(tmp_path / ACCOUNT_DIR_NAME, w.factory, **kw)
        made.append(m)
        return m

    yield build
    for m in made:
        m.shutdown()


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not reached")


def login(m, w):
    m.start_login(API_ID, API_HASH, PHONE)
    status = m.submit_code(w.code)
    if w.password is not None:
        status = m.submit_password(w.password)
    return status


def listen(m, w):
    login(m, w)
    m.apply(True)
    wait_for(lambda: m.status().state == "listening")


def q(m, sql, *args):
    with closing(sqlite3.connect(m.archive_path)) as db:
        return db.execute(sql, args).fetchall()


def text_of(m, peer, msg_id):
    rows = q(m, "SELECT text FROM messages WHERE peer=? AND message_id=?", str(peer), msg_id)
    return rows[0][0] if rows else None


def wait_updates(m, n):
    wait_for(lambda: m.status().live_updates >= n)


# ── new, edit, delete ────────────────────────────────────────────────────────


def test_backfill_then_listening_status(mk):
    w = world()
    m = mk(w)
    listen(m, w)
    status = m.status()
    assert status.listening_since is not None and status.last_update_at is None and status.live_updates == 0
    assert status.observation_gaps == 0  # first run: nothing was ever observed before
    assert len(q(m, "SELECT * FROM messages")) == 13
    assert q(m, "SELECT peer, title, kind FROM peers ORDER BY peer") == [
        (str(CHANNEL), "Channel", None), (str(GROUP), "Group", None), (str(FRIEND), "Friend", None)]
    assert q(m, "PRAGMA user_version") == [(3,)]


def test_new_message_is_appended(mk):
    w = world()
    m = mk(w)
    listen(m, w)
    w.send(FRIEND, 8, "hello live")
    wait_updates(m, 1)
    assert q(m, "SELECT text, source FROM messages WHERE peer=? AND message_id=8", str(FRIEND)) == [("hello live", LIVE_SOURCE)]
    status = m.status()
    assert status.last_update_at is not None and status.archived_messages == 14
    date, outgoing = q(m, "SELECT date, outgoing FROM message_meta WHERE peer=? AND message_id=8", str(FRIEND))[0]
    assert date == 1_700_000_000 + 60 * 8 and outgoing == 0


def test_edit_keeps_the_prior_version(mk):
    w = world()
    m = mk(w)
    listen(m, w)
    original = text_of(m, FRIEND, 3)
    w.edit(FRIEND, 3, "edited once")
    w.edit(FRIEND, 3, "edited twice")
    wait_updates(m, 2)
    assert text_of(m, FRIEND, 3) == "edited twice"
    prior = q(m, "SELECT text FROM prior_observations WHERE peer=? AND message_id=3 ORDER BY sequence", str(FRIEND))
    assert prior == [(original,), ("edited once",)]
    assert q(m, "SELECT edit_date FROM message_meta WHERE peer=? AND message_id=3", str(FRIEND)) == [(1_800_000_003,)]


@pytest.mark.parametrize("kind, edit_date", [("new", None), ("edit", 1_800_000_000), ("edit", 1_800_000_003)])
def test_queued_message_cannot_undo_newer_history(mk, monkeypatch, kind, edit_date):
    w = world(dialogs=[FakeDialog(FRIEND, "Friend", [3])], texts={(FRIEND, 3): "snapshot"},
              media={(FRIEND, 3): {"kind": "document", "name": "current.pdf"}})
    m = mk(w)
    old = w.message(FRIEND, 3)
    old.message, old.edit_date, old.file.name = "queued", edit_date, "obsolete.pdf"
    original = FakeTelegramClient.get_messages

    async def get_messages(client, entity, limit, **kw):
        # A delayed event during the request is drained after the response.
        monkeypatch.setattr(FakeTelegramClient, "get_messages", original)
        handler = dict(client.handlers)[kind]
        await handler(SimpleNamespace(chat_id=FRIEND, message=old))
        return await original(client, entity, limit, **kw)

    monkeypatch.setattr(FakeTelegramClient, "get_messages", get_messages)
    listen(m, w)
    w.send(FRIEND, 4, "barrier")
    wait_for(lambda: text_of(m, FRIEND, 4) == "barrier")
    assert q(m, "SELECT text, source, edit_date, media_name FROM messages JOIN message_meta "
                "USING(account,peer,message_id) WHERE message_id=3") == [
        ("snapshot", SYNC_SOURCE, 1_800_000_003, "current.pdf")]
    assert q(m, "SELECT text FROM prior_observations") == [("queued",)]

    # A subsequent same-second edit is legitimate. A delayed older edit is not.
    w.edit(FRIEND, 3, "after snapshot")
    old.edit_date = 1_800_000_001
    w.clients[-1].emit("edit", SimpleNamespace(chat_id=FRIEND, message=old))
    w.send(FRIEND, 5, "second barrier")
    wait_for(lambda: text_of(m, FRIEND, 5) == "second barrier")
    assert text_of(m, FRIEND, 3) == "after snapshot"
    assert q(m, "SELECT text FROM prior_observations ORDER BY sequence") == [("queued",), ("snapshot",)]


def test_deletion_is_marked_not_removed(mk):
    w = world()
    m = mk(w)
    listen(m, w)
    before = text_of(m, CHANNEL, 2)
    w.delete(CHANNEL, [2])
    wait_updates(m, 1)
    assert text_of(m, CHANNEL, 2) == before
    assert q(m, "SELECT peer, message_id, source, resolution FROM message_deletions") == [
        (str(CHANNEL), 2, LIVE_SOURCE, "chat_id")]


def test_private_delete_without_chat_id_is_resolved_by_message_id(mk):
    w = world()
    m = mk(w)
    listen(m, w)
    w.delete(GROUP, [21], with_chat=False)  # only the group holds id 21
    wait_updates(m, 1)
    assert q(m, "SELECT peer, message_id, resolution FROM message_deletions") == [(str(GROUP), 21, "message_id_lookup")]
    assert text_of(m, GROUP, 21) is not None
    assert q(m, "SELECT COUNT(*) FROM unresolved_deletions") == [(0,)]


def test_private_delete_without_chat_id_is_ambiguous_not_guessed(mk):
    w = world(dialogs=[FakeDialog(FRIEND, "Friend", [1, 2, 3]), FakeDialog(OTHER, "Other", [2, 9]),
                       FakeDialog(CHANNEL, "Channel", [2])])
    m = mk(w)
    listen(m, w)
    w.delete(FRIEND, [2], with_chat=False)  # 2 exists in two private chats (channel ids do not count)
    w.delete(FRIEND, [55], with_chat=False)  # never archived
    wait_updates(m, 2)
    assert q(m, "SELECT COUNT(*) FROM message_deletions") == [(0,)]
    rows = q(m, "SELECT message_id, reason, candidates FROM unresolved_deletions ORDER BY sequence")
    assert [(i, r, json.loads(c)) for i, r, c in rows] == [
        (2, "ambiguous", [str(FRIEND), str(OTHER)]), (55, "not_found", [])]
    assert m.status().unresolved_deletions == 2


# ── media ────────────────────────────────────────────────────────────────────


def test_media_metadata_is_stored_without_download(mk):
    w = world(media={(FRIEND, 7): {"kind": "photo", "name": None, "size": 48213, "mime": "image/jpeg"}})
    m = mk(w)
    listen(m, w)
    w.send(FRIEND, 8, "", media={"kind": "document", "name": "notes.pdf", "size": 1200, "mime": "application/pdf"})
    wait_updates(m, 1)
    rows = q(m, "SELECT message_id, media_type, media_name, media_size, media_mime FROM message_meta "
                "WHERE peer=? AND media_type IS NOT NULL ORDER BY message_id", str(FRIEND))
    assert rows == [(7, "photo", None, 48213, "image/jpeg"), (8, "document", "notes.pdf", 1200, "application/pdf")]
    assert q(m, "SELECT COUNT(*) FROM message_meta WHERE media_type IS NULL") == [(12,)]
    assert not any(c[0].startswith("download") for c in w.calls)


# ── gaps and catch-up ────────────────────────────────────────────────────────


def test_messages_missed_while_disconnected_are_caught_up(mk):
    w = world()
    m = mk(w)
    listen(m, w)
    w.drop_connection()
    w.send(FRIEND, 8, "sent while offline")  # no event reaches the client
    w.send(GROUP, 23, "also offline")
    wait_for(lambda: text_of(m, FRIEND, 8) == "sent while offline" and text_of(m, GROUP, 23) == "also offline")
    assert ("catch_up",) in w.calls
    assert m.status().state == "listening" and not m.status().reconnecting
    w.send(FRIEND, 9, "after reconnect")
    wait_for(lambda: text_of(m, FRIEND, 9) == "after reconnect")
    assert q(m, "SELECT COUNT(*) FROM observation_gaps") == [(0,)]


def test_telethon_auto_reconnect_triggers_catch_up(mk):
    w = world()
    m = mk(w, connection_check_interval=60)  # only the auto-reconnect signal can notice
    listen(m, w)
    w.drop_connection()
    w.send(FRIEND, 8, "missed")
    w.auto_reconnect()
    wait_for(lambda: text_of(m, FRIEND, 8) == "missed")


def test_reconnect_resumes_below_partial_page_despite_live_message(mk, monkeypatch):
    w = world(dialogs=[FakeDialog(FRIEND, "Friend", [1, 2, 3]), FakeDialog(GROUP, "Empty", [])])
    m = mk(w, connection_check_interval=60)
    listen(m, w)
    client = w.clients[-1]
    original = client.get_messages

    async def get_messages(entity, limit, *, offset_id=0, min_id=0):
        if entity.id == FRIEND and offset_id == 7:
            w.flood_once[FRIEND] = 10_000
            monkeypatch.setattr(client, "get_messages", original)
        return await original(entity, limit, offset_id=offset_id, min_id=min_id)

    monkeypatch.setattr(client, "get_messages", get_messages)
    w.drop_connection()
    for i in range(4, 10):
        w.send(FRIEND, i)
    w.send(GROUP, 8)
    w.auto_reconnect()
    wait_for(lambda: m.status().observation_gaps == 1 and not m.status().reconnecting)
    gap = q(m, "SELECT reason, peer, after_message_id FROM observation_gaps")
    w.send(FRIEND, 11, "live")
    wait_for(lambda: text_of(m, FRIEND, 11) == "live")
    w.drop_connection()
    w.auto_reconnect()
    w.send(FRIEND, 12, "barrier")
    wait_for(lambda: text_of(m, FRIEND, 12) == "barrier")
    assert q(m, "SELECT message_id FROM messages WHERE peer=? ORDER BY message_id", str(FRIEND)) == [
        (i,) for i in [1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12]]
    assert gap == [("catch_up_failed", str(FRIEND), 3)]
    assert text_of(m, GROUP, 8) == w.text(GROUP, 8)


def test_reconnect_resumes_new_chat_and_does_not_count_replayed_rows(mk):
    w = world(dialogs=[FakeDialog(FRIEND, "Friend", [1, 2, 3])])
    m = mk(w, connection_check_interval=60)
    listen(m, w)
    w.send(FRIEND, 5)
    w.dialogs.append(FakeDialog(OTHER, "While listening", []))
    w.send(OTHER, 1)
    wait_updates(m, 2)
    w.drop_connection()
    w.auto_reconnect()
    w.delete(FRIEND, [1])  # FIFO barrier, not a row history might fetch
    wait_for(lambda: q(m, "SELECT message_id FROM message_deletions") == [(1,)])
    wait_updates(m, 3)
    assert m.status().live_updates == 3
    w.drop_connection()
    w.send(OTHER, 2, "offline")
    w.auto_reconnect()
    w.delete(FRIEND, [2])
    wait_for(lambda: q(m, "SELECT COUNT(*) FROM message_deletions") == [(2,)])
    assert text_of(m, OTHER, 2) == "offline"


def test_failed_catch_up_is_recorded_as_a_gap(mk):
    w = world()
    m = mk(w)
    listen(m, w)
    w.catch_up_fails = True
    w.drop_connection()
    wait_for(lambda: m.status().observation_gaps >= 1)
    reason, start, end = q(m, "SELECT reason, gap_start, gap_end FROM observation_gaps")[0]
    assert reason == "catch_up_failed" and start <= end


def test_reconnect_that_never_succeeds_ends_the_run_with_a_gap(mk):
    w = world()
    m = mk(w)
    listen(m, w)
    w.connect_failures = 99
    w.drop_connection()
    wait_for(lambda: m.status().state == "error")
    assert "could not reconnect" in m.status().last_error
    assert q(m, "SELECT reason, gap_end FROM observation_gaps") == [("disconnected", None)]


def test_restart_records_the_offline_window_and_catches_up(mk):
    w = world()
    m = mk(w)
    listen(m, w)
    m.apply(False)
    (mark,) = q(m, "SELECT listening_until FROM live_sync_state")[0]
    w.send(FRIEND, 8, "while switched off")
    m.apply(True)
    wait_for(lambda: m.status().state == "listening")
    assert text_of(m, FRIEND, 8) == "while switched off"
    rows = q(m, "SELECT reason, gap_start FROM observation_gaps")
    assert rows == [("offline", mark)]  # edits and deletions in that window were not observable


def test_live_event_for_a_chat_missing_from_dialogs_is_still_stored(mk):
    w = world()
    m = mk(w)
    listen(m, w)
    w.dialogs.append(FakeDialog(OTHER, "New chat", []))
    w.send(OTHER, 1, "first message in a new chat")
    wait_updates(m, 1)
    assert text_of(m, OTHER, 1) == "first message in a new chat"


# ── stopping ─────────────────────────────────────────────────────────────────


def _stopped(m, w):
    assert not m.running and m.status().state != "listening"
    count = len(q(m, "SELECT * FROM messages"))
    w.send(FRIEND, 50, "after stop")
    time.sleep(0.1)
    assert len(q(m, "SELECT * FROM messages")) == count
    assert not any(c.connected for c in w.clients)


def test_switch_off_stops_listening(mk):
    w = world()
    m = mk(w)
    listen(m, w)
    m.apply(False)
    assert m.status().state == "idle"
    _stopped(m, w)


def test_logout_stops_listening(mk):
    w = world()
    m = mk(w)
    listen(m, w)
    status = m.logout()
    assert status.state == "needs_login" and not status.logged_in
    _stopped(m, w)


def test_shutdown_stops_listening(tmp_path):
    w = world()
    settings = tmp_path / "settings.json"
    app = create_app(settings_path=settings, telegram_client_factory=w.factory)
    with TestClient(app) as client:
        m = app.state.account_sync
        m.connection_check_interval = 0.05
        login(m, w)
        on = client.put("/api/settings/collection", headers=JSON,
                        json={"local_change_capture": False, "telegram_account_sync": True})
        assert on.status_code == 200
        wait_for(lambda: client.get("/api/account-sync/status").json()["state"] == "listening")
        worker = m._worker
    assert not worker.is_alive()
    _stopped(m, w)


def test_no_second_run_while_listening(mk):
    w = world()
    m = mk(w)
    listen(m, w)
    with pytest.raises(Exception) as second:
        m.start_sync()
    assert second.value.http_status == 409 and second.value.code == "sync_running"


def test_archive_change_hook_is_called_and_cannot_break_the_run(mk):
    w = world()
    m = mk(w)
    calls = []

    def hook():
        calls.append(1)
        raise RuntimeError("reader broke")

    m.on_archive_changed = hook
    listen(m, w)
    assert calls
    w.send(FRIEND, 8, "still written")
    wait_for(lambda: text_of(m, FRIEND, 8) == "still written")
    assert m.status().state == "listening"


def test_no_secrets_in_logs_during_live_updates(mk, caplog):
    caplog.set_level(logging.DEBUG)
    w = world(password=PASSWORD, catch_up_fails=True)
    m = mk(w)
    listen(m, w)
    w.send(FRIEND, 8, "hi")
    w.edit(FRIEND, 8, "hi again")
    w.delete(FRIEND, [8], with_chat=False)
    w.drop_connection()
    wait_for(lambda: m.status().observation_gaps >= 1)
    m.logout()
    text = caplog.text + json.dumps(m.status().model_dump(mode="json"))
    for secret in (API_HASH, PHONE, PHONE.lstrip("+"), PASSWORD, w.code):
        assert secret not in text
    assert "listening for updates" in caplog.text


# ── schema v2 -> v3 ──────────────────────────────────────────────────────────


def _v2_archive(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.executescript(f"BEGIN; PRAGMA application_id={store._APPLICATION_ID}; PRAGMA user_version=2;"
                         f"{store._V2_SCHEMA} COMMIT;")
        db.execute("INSERT INTO messages VALUES ('4242', ?, 1, 'old text', 'telegram-account-sync', 10)", (str(FRIEND),))
        db.execute("INSERT INTO history VALUES ('4242', ?, NULL)", (str(FRIEND),))
        db.commit()


def test_v2_archive_is_migrated_in_place(mk):
    w = world(dialogs=[FakeDialog(FRIEND, "Friend", [1, 2])])
    m = mk(w)
    _v2_archive(m.archive_path)
    listen(m, w)
    assert q(m, "PRAGMA user_version") == [(3,)]
    assert q(m, "SELECT message_id, text FROM messages ORDER BY message_id") == [(1, "old text"), (2, w.text(FRIEND, 2))]
    tables = {r[0] for r in q(m, "SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"message_meta", "message_deletions", "unresolved_deletions", "observation_gaps", "peers",
            "live_sync_state"} <= tables
    # Chats observed before the upgrade: the offline window is an explicit gap.
    assert [r[0] for r in q(m, "SELECT reason FROM observation_gaps")] == ["offline"]


def test_migration_is_one_transaction_and_idempotent(tmp_path):
    path = tmp_path / ACCOUNT_DIR_NAME / "archive.sqlite3"
    _v2_archive(path)
    with closing(sqlite3.connect(path)) as db:
        assert store.migrate_archive(db) == 2
        assert store.migrate_archive(db) == 3
        db.execute("PRAGMA user_version=7")
        with pytest.raises(ValueError, match="unsupported"):
            store.migrate_archive(db)
    path.unlink()
    _v2_archive(path)
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE peers(x)")  # a conflicting table makes the upgrade fail
        db.commit()
        with pytest.raises(sqlite3.OperationalError):
            store.migrate_archive(db)
        assert db.execute("PRAGMA user_version").fetchone() == (2,)
        assert db.execute("SELECT name FROM sqlite_master WHERE name='message_meta'").fetchone() is None


def test_live_writes_refuse_a_v2_archive(tmp_path):
    path = tmp_path / ACCOUNT_DIR_NAME / "archive.sqlite3"
    _v2_archive(path)
    with closing(sqlite3.connect(path)) as db, pytest.raises(ValueError, match="version 3"):
        store.mark_deleted(db, "4242", str(FRIEND), [1], source=LIVE_SOURCE, observed_at=1)
