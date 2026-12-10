"""DM inbox service: scheduling, backfill, CLI failure modes."""
from __future__ import annotations

import json
import sqlite3
import threading
import time

import pytest

sqlcipher3 = pytest.importorskip("sqlcipher3")

from api.tests import inbox_vectors as v
from api.tests.test_inbox_pass import KEY, SALT, _open_source
from tg_core.inbox_store import get_cursor, open_store
from tool import tg_inbox
from tool.inbox_clone import DB_NAME
from tool.tg_inbox import AccountCtx, PassScheduler, backfill_chunk, run_pass, start_backfill


def _run(sched, stop, tick_s=60.0):
    t = threading.Thread(target=sched.run_forever, args=(stop,), kwargs={"tick_s": tick_s}, daemon=True)
    t.start()
    return t


def _wait_for(pred, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.01)
    return False


def test_scheduler_coalesces():
    calls = []
    gate = threading.Event()

    def pass_fn(event_at):
        calls.append(event_at)
        if len(calls) == 1:
            gate.wait(5)

    sched = PassScheduler(pass_fn)
    stop = threading.Event()
    t = _run(sched, stop)
    sched.request(1.0)
    assert _wait_for(lambda: len(calls) == 1)
    for i in range(50):
        sched.request(2.0 + i)
    gate.set()
    assert _wait_for(lambda: len(calls) == 2)
    time.sleep(0.2)
    stop.set()
    sched.request(None)
    t.join(2)
    assert len(calls) == 2
    assert calls[1] == 2.0  # lag is measured from the first unserved event


def test_live_event_preempts_backfill():
    order = []
    sched = None

    def chunk(i):
        def run():
            order.append(f"chunk{i}")
            if i == 1:
                sched.request(9.0)
            time.sleep(0.01)
        return run

    sched = PassScheduler(lambda e: order.append("pass"), backfill=[chunk(i) for i in range(1, 6)])
    stop = threading.Event()
    t = _run(sched, stop)
    assert _wait_for(lambda: len(order) >= 6)
    stop.set()
    sched.request(None)
    t.join(2)
    assert order[:3] == ["chunk1", "pass", "chunk2"]


def test_safety_tick_runs_pass():
    calls = []
    sched = PassScheduler(lambda e: calls.append(e))
    stop = threading.Event()
    t = _run(sched, stop, tick_s=0.05)
    assert _wait_for(lambda: len(calls) >= 2)
    stop.set()
    t.join(2)
    assert calls[0] is None


def test_scheduler_propagates_pass_error():
    def boom(event_at):
        raise sqlite3.OperationalError("database or disk is full")

    sched = PassScheduler(boom)
    sched.request(1.0)
    with pytest.raises(sqlite3.OperationalError):
        sched.run_forever(threading.Event(), tick_s=60.0)


@pytest.fixture
def appstore(tmp_path):
    root = tmp_path / "appstore"
    acc = root / "account-4242"
    db_dir = acc / "postbox" / "db"
    db_dir.mkdir(parents=True)
    (acc / "postbox" / "media").mkdir()
    (acc / "postbox" / "media" / f"secret-file-{v.MEDIA_FILE_ID}-4").write_bytes(b"photo bytes")
    (root / "accounts-shared-data").write_text(json.dumps({"accounts": [{"id": 4242, "peerName": "me"}]}))
    conn = _open_source(db_dir / DB_NAME)
    v.create_tables(conn)
    v.standard_peers(conn)
    v.standard_messages(conn)
    yield root, conn
    conn.close()


def test_backfill_then_live(appstore, tmp_path):
    root, conn = appstore
    ctx = AccountCtx("4242", root / "account-4242" / "postbox" / "db", KEY, SALT, {v.OWN})
    store = open_store(tmp_path / "inbox.sqlite")
    staging = tmp_path / "staging"
    start_backfill(ctx, store, staging)
    conn.execute("INSERT INTO t7(key, value) VALUES (?,?)",
                 (v.key(v.USER, tag=9), v.message_value("live one", incoming=True)))
    res = run_pass(ctx, store, staging)
    assert v.key(v.USER, tag=9) in res.new_keys  # live pass does not wait for history
    assert get_cursor(store, "4242#backfill_pos") == 0  # history not imported yet
    while backfill_chunk(ctx, store, staging, size=2):
        pass
    texts = sorted(t for (t,) in store.execute("SELECT text FROM messages"))
    assert texts == ["hello from Noe", "live one", "secret hello"]


def test_main_once_end_to_end(appstore, tmp_path, monkeypatch):
    root, _ = appstore
    monkeypatch.setattr(tg_inbox, "decrypt_key", lambda appstore_dir: (KEY, SALT))
    inbox = tmp_path / "dm_inbox"
    tg_inbox.main(["--appstore", str(root), "--inbox", str(inbox), "--once"])
    db = open_store(inbox / "inbox.sqlite")
    assert db.execute("SELECT count(*) FROM messages").fetchone()[0] == 2
    assert db.execute("SELECT count(*) FROM objects").fetchone()[0] == 1
    assert (inbox.stat().st_mode & 0o777) == 0o700


def test_main_fails_loud_on_missing_container(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        tg_inbox.main(["--appstore", str(tmp_path / "nope"), "--inbox", str(tmp_path / "i"), "--once"])
    assert exc.value.code != 0
    assert "nope" in capsys.readouterr().err


def test_disk_full_exits_nonzero(appstore, tmp_path, monkeypatch, capsys):
    root, _ = appstore
    monkeypatch.setattr(tg_inbox, "decrypt_key", lambda appstore_dir: (KEY, SALT))

    def full(*a, **kw):
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(tg_inbox, "upsert_rows", full)
    with pytest.raises(SystemExit) as exc:
        tg_inbox.main(["--appstore", str(root), "--inbox", str(tmp_path / "i"), "--once"])
    assert exc.value.code != 0
    assert "disk is full" in capsys.readouterr().err


def test_probe_lists_kept_and_dropped(appstore, monkeypatch, capsys):
    root, _ = appstore
    monkeypatch.setattr(tg_inbox, "decrypt_key", lambda appstore_dir: (KEY, SALT))
    assert tg_inbox.probe(root) == 0
    out = capsys.readouterr().out
    assert "hello from Noe" in out and "secret hello" in out
    assert "my own reply" in out and "outgoing" in out
    assert "group chatter" in out
    assert "own peer ids" in out


def test_service_captures_on_fsevent_and_marks_gone(appstore, tmp_path):
    root, conn = appstore
    ctx = AccountCtx("4242", root / "account-4242" / "postbox" / "db", KEY, SALT, {v.OWN})
    inbox = tmp_path / "dm_inbox"
    stop = threading.Event()
    errors = []

    def serve():
        try:
            tg_inbox.run_service([ctx], inbox, [], stop, tick_s=30.0)
        except BaseException as exc:
            errors.append(exc)

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    try:
        assert _wait_for(lambda: (inbox / "inbox.sqlite").exists())
        reader = sqlite3.connect(inbox / "inbox.sqlite")

        def text_row(text):
            return reader.execute("SELECT gone_at FROM messages WHERE text=?", (text,)).fetchone()

        assert _wait_for(lambda: text_row("hello from Noe") is not None)  # history import
        k = v.key(v.USER, tag=77)
        conn.execute("INSERT INTO t7(key, value) VALUES (?,?)",
                     (k, v.message_value("deleted one second later", incoming=True)))
        assert _wait_for(lambda: text_row("deleted one second later") is not None, timeout=1.5)
        conn.execute("DELETE FROM t7 WHERE key=?", (k,))
        assert _wait_for(lambda: (text_row("deleted one second later") or [None])[0] is not None, timeout=1.5)
    finally:
        stop.set()
        t.join(10)
    assert errors == []
