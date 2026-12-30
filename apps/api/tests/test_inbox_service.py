"""DM inbox service: scheduling, backfill, CLI failure modes."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import closing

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


def test_service_captures_on_wal_write_and_marks_gone(appstore, tmp_path):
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
        assert _wait_for(lambda: _captured(inbox, "hello from Noe"))  # history import
        k = v.key(v.USER, tag=77)
        text = "deleted one second later"
        conn.execute("INSERT INTO t7(key, value) VALUES (?,?)",
                     (k, v.message_value(text, incoming=True)))
        assert _wait_for(lambda: _captured(inbox, text), timeout=1.5)
        conn.execute("DELETE FROM t7 WHERE key=?", (k,))
        assert _wait_for(lambda: _captured(inbox, text, require_gone=True), timeout=1.5)
    finally:
        stop.set()
        t.join(10)
    assert errors == []


def test_second_capture_process_refused(appstore, tmp_path, monkeypatch, capsys):
    root, _ = appstore
    monkeypatch.setattr(tg_inbox, "decrypt_key", lambda appstore_dir: (KEY, SALT))
    inbox = tmp_path / "dm_inbox"
    inbox.mkdir()
    held = tg_inbox.acquire_lock(inbox)
    try:
        with pytest.raises(SystemExit) as exc:
            tg_inbox.main(["--appstore", str(root), "--inbox", str(inbox), "--once"])
        assert exc.value.code != 0
        assert "another capture process" in capsys.readouterr().err
    finally:
        held.close()


@pytest.mark.parametrize('service', [False, True])
def test_rejected_writer_preserves_active_staging(tmp_path, service):
    inbox = tmp_path / 'inbox'
    inbox.mkdir(mode=0o700)
    open_store(inbox / 'inbox.sqlite').close()
    marker = inbox / 'staging' / 'active' / 'keep'
    marker.parent.mkdir(parents=True)
    marker.write_bytes(b'active writer')
    with tg_inbox.acquire_lock(inbox):
        with pytest.raises(tg_inbox.InboxError, match='another capture process'):
            if service:
                tg_inbox.run_service([], inbox, [], threading.Event())
            else:
                tg_inbox.run_once([], inbox)
    assert marker.exists() and marker.read_bytes() == b'active writer'


def test_refuse_unrelated_archive_root_without_changes(tmp_path):
    inbox = tmp_path / 'not-an-archive'
    marker = inbox / 'staging' / 'project' / 'keep'
    marker.parent.mkdir(parents=True)
    marker.write_bytes(b'other project')
    inbox.chmod(0o755)
    with pytest.raises(tg_inbox.InboxError, match='not an inbox'):
        tg_inbox.run_once([], inbox)
    assert marker.read_bytes() == b'other project'
    assert inbox.stat().st_mode & 0o777 == 0o755
    assert {p.name for p in inbox.iterdir()} == {'staging'}


@pytest.mark.parametrize('has_legacy', [False, True])
def test_v2_inbox_explicitly_refused_before_legacy_read(tmp_path, has_legacy):
    (tmp_path / '.tempkeyEncrypted.v2').touch()
    if has_legacy:
        (tmp_path / '.tempkeyEncrypted').touch()
    with pytest.raises(tg_inbox.InboxError, match='v2.*not supported'):
        tg_inbox.decrypt_key(tmp_path)


def test_existing_archive_only_cleans_current_run_scratch(tmp_path):
    inbox = tmp_path / 'archive'
    tg_inbox.run_once([], inbox)
    marker = inbox / 'staging' / 'other-run' / 'keep'
    marker.parent.mkdir()
    marker.write_bytes(b'not owned by this run')
    tg_inbox.run_once([], inbox)
    assert list(marker.parent.parent.iterdir()) == [marker.parent]
    assert marker.read_bytes() == b'not owned by this run'


@pytest.mark.parametrize('flag,value', [('TG_REDACT', '1'), ('TG_ACCOUNT_RAW', 'requested')])
def test_direct_worker_fails_closed_on_unsupported_privacy_flags(tmp_path, monkeypatch, capsys, flag, value):
    monkeypatch.setenv(flag, value)
    with pytest.raises(SystemExit) as exc:
        tg_inbox.main(['--probe', '--appstore', str(tmp_path / 'sensitive-name')])
    err = capsys.readouterr().err
    assert exc.value.code != 0 and 'not supported' in err
    assert 'sensitive-name' not in err


def test_inbox_inside_pruned_snapshot_tree_refused(appstore, tmp_path, monkeypatch, capsys):
    root, _ = appstore
    monkeypatch.setattr(tg_inbox, "decrypt_key", lambda appstore_dir: (KEY, SALT))
    with pytest.raises(SystemExit) as exc:
        tg_inbox.main(["--appstore", str(root), "--inbox", str(tmp_path / "tg_continuous" / "dm_inbox"), "--once"])
    assert exc.value.code != 0
    assert "tg_" in capsys.readouterr().err


def _serve(ctx, inbox, stop, extra=()):
    errors = []

    def serve():
        try:
            tg_inbox.run_service([ctx], inbox, list(extra), stop, tick_s=30.0)
        except BaseException as exc:
            errors.append(exc)

    t = threading.Thread(target=serve, daemon=True)
    t.start()
    return t, errors


def _captured(inbox, text, *, require_gone=False):
    path = inbox / "inbox.sqlite"
    if not path.exists():
        return False
    with closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True)) as db:
        # The file is visible before the writer commits the schema.
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages'").fetchone() is None:
            return False
        query = "SELECT 1 FROM messages WHERE text=?"
        if require_gone:
            query += " AND gone_at IS NOT NULL"
        return db.execute(query, (text,)).fetchone() is not None


def test_captured_waits_for_committed_schema(tmp_path):
    path = tmp_path / "inbox.sqlite"
    assert _captured(tmp_path, "hello") is False
    assert not path.exists()

    path.touch()  # The store reserves the file before opening SQLite.
    assert _captured(tmp_path, "hello") is False
    with closing(sqlite3.connect(path)) as writer:
        writer.execute("BEGIN")
        writer.execute("CREATE TABLE messages(text TEXT, gone_at REAL)")
        assert _captured(tmp_path, "hello") is False
        writer.commit()
        assert _captured(tmp_path, "hello") is False
        writer.execute("INSERT INTO messages(text) VALUES ('hello')")
        writer.commit()
        assert _captured(tmp_path, "hello") is True
        assert _captured(tmp_path, "hello", require_gone=True) is False


def test_captured_propagates_query_errors(tmp_path):
    with closing(sqlite3.connect(tmp_path / "inbox.sqlite")) as db:
        db.execute("CREATE TABLE messages(wrong_column TEXT)")
    with pytest.raises(sqlite3.OperationalError, match="no such column: text"):
        _captured(tmp_path, "hello")


def test_live_message_not_blocked_by_media_backfill(appstore, tmp_path, monkeypatch):
    root, conn = appstore
    ctx = AccountCtx("4242", root / "account-4242" / "postbox" / "db", KEY, SALT, {v.OWN})
    gate = threading.Event()
    real = tg_inbox.backfill_media
    monkeypatch.setattr(tg_inbox, "backfill_media", lambda *a, **kw: (gate.wait(10), real(*a, **kw))[1])
    inbox, stop = tmp_path / "dm_inbox", threading.Event()
    t, errors = _serve(ctx, inbox, stop)
    try:
        assert _wait_for(lambda: _captured(inbox, "hello from Noe"))
        conn.execute("INSERT INTO t7(key, value) VALUES (?,?)",
                     (v.key(v.USER, tag=91), v.message_value("during media import", incoming=True)))
        assert _wait_for(lambda: _captured(inbox, "during media import"), timeout=1.5)
    finally:
        gate.set()
        stop.set()
        t.join(10)
    assert errors == []


def test_live_message_not_blocked_by_slow_media_copy(appstore, tmp_path, monkeypatch):
    root, conn = appstore
    ctx = AccountCtx("4242", root / "account-4242" / "postbox" / "db", KEY, SALT, {v.OWN})
    gate = threading.Event()
    real = tg_inbox.capture_file
    monkeypatch.setattr(tg_inbox, "capture_file", lambda *a, **kw: (gate.wait(10), real(*a, **kw))[1])
    inbox, stop = tmp_path / "dm_inbox", threading.Event()
    t, errors = _serve(ctx, inbox, stop)
    try:
        assert _wait_for(lambda: _captured(inbox, "hello from Noe"))
        media = root / "account-4242" / "postbox" / "media"
        (media / f"secret-file-{v.MEDIA_FILE_ID + 5}-4").write_bytes(b"big video")
        time.sleep(0.2)
        conn.execute("INSERT INTO t7(key, value) VALUES (?,?)",
                     (v.key(v.USER, tag=92), v.message_value("while copying media", incoming=True)))
        assert _wait_for(lambda: _captured(inbox, "while copying media"), timeout=1.5)
    finally:
        gate.set()
        stop.set()
        t.join(10)
    assert errors == []


def test_write_through_open_connection_wakes_scheduler(tmp_path):
    """Telegram keeps its database open. On macOS, FSEvents reports nothing
    for writes to an open WAL until the connection closes, so the trigger must
    see such writes some other way."""
    db_dir = tmp_path / "db"
    db_dir.mkdir()
    conn = sqlite3.connect(db_dir / "db_sqlite", isolation_level=None)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t7(key BLOB PRIMARY KEY, value BLOB)")
    requests = []

    class Recorder:
        def request(self, event_at):
            requests.append(event_at)

    stop = threading.Event()
    trigger = tg_inbox.start_db_trigger(db_dir, Recorder(), stop)
    try:
        time.sleep(0.3)
        requests.clear()
        conn.execute("INSERT INTO t7 VALUES (?, ?)", (b"k", b"v" * 100))
        assert _wait_for(lambda: requests, timeout=1.0)
    finally:
        stop.set()
        trigger.stop()
        conn.close()
