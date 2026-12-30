"""Capture pass over a real SQLCipher database built with test-only keys."""
from __future__ import annotations

import pytest

sqlcipher3 = pytest.importorskip("sqlcipher3")

from api.tests import inbox_vectors as v
from tg_core.inbox_store import get_cursor, open_store
from tool import tg_inbox
from tool.inbox_clone import DB_NAME
from tool.tg_inbox import AccountCtx, run_pass

KEY = bytes(range(32))
SALT = bytes(range(100, 116))


def _open_source(path):
    conn = sqlcipher3.connect(str(path))
    conn.execute("PRAGMA cipher_default_plaintext_header_size = 32")
    conn.execute(f"PRAGMA key = \"x'{(KEY + SALT).hex()}'\"")
    conn.execute("PRAGMA cipher_memory_security = OFF")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.isolation_level = None
    return conn


@pytest.fixture
def source(tmp_path):
    db_dir = tmp_path / "account-4242" / "postbox" / "db"
    db_dir.mkdir(parents=True)
    conn = _open_source(db_dir / DB_NAME)
    v.create_tables(conn)
    v.standard_peers(conn)
    kept = v.standard_messages(conn)
    yield db_dir, conn, kept
    conn.close()


@pytest.fixture
def ctx(source):
    db_dir, _, _ = source
    return AccountCtx(account="4242", db_dir=db_dir, key=KEY, salt=SALT, own_ids={v.OWN})


@pytest.fixture
def store(tmp_path):
    db = open_store(tmp_path / "inbox.sqlite")
    yield db
    db.close()


def _texts(store):
    return sorted(t for (t,) in store.execute("SELECT text FROM messages"))


def test_pass_captures_incoming_dm(ctx, store, tmp_path):
    res = run_pass(ctx, store, tmp_path / "staging")
    assert res.verified is True
    assert _texts(store) == ["hello from Noe", "secret hello"]
    assert get_cursor(store, "4242") == 6
    assert list((tmp_path / "staging").iterdir()) == []


def test_deleted_row_marked_gone(ctx, store, source, tmp_path):
    _, conn, kept = source
    run_pass(ctx, store, tmp_path / "staging")
    conn.execute("DELETE FROM t7 WHERE key=?", (kept[0],))
    res = run_pass(ctx, store, tmp_path / "staging")
    assert res.gone == 1
    gone_at, text = store.execute("SELECT gone_at, text FROM messages WHERE key=?", (kept[0],)).fetchone()
    assert gone_at is not None and text == "hello from Noe"


def test_unverified_pass_does_not_mark_gone(ctx, store, source, tmp_path, monkeypatch):
    _, conn, kept = source
    run_pass(ctx, store, tmp_path / "staging")
    conn.execute("DELETE FROM t7 WHERE key=?", (kept[0],))
    conn.execute("INSERT INTO t7(key, value) VALUES (?,?)",
                 (v.key(v.USER, tag=50), v.message_value("late arrival", incoming=True)))
    real = tg_inbox.clone_pair
    monkeypatch.setattr(tg_inbox, "clone_pair", lambda d, s, **kw: (real(d, s, **kw)[0], False))
    res = run_pass(ctx, store, tmp_path / "staging")
    assert res.verified is False and res.gone == 0
    assert store.execute("SELECT gone_at FROM messages WHERE key=?", (kept[0],)).fetchone()[0] is None
    assert get_cursor(store, "4242") == 6
    assert "late arrival" in _texts(store)  # rows are still kept; only cursor and gone wait


def test_second_pass_reads_only_new(ctx, store, source, tmp_path):
    _, conn, _ = source
    run_pass(ctx, store, tmp_path / "staging")
    conn.execute("INSERT INTO t7(key, value) VALUES (?,?)",
                 (v.key(v.USER, tag=7), v.message_value("second message", incoming=True)))
    res = run_pass(ctx, store, tmp_path / "staging")
    assert len(res.new_keys) == 1


def test_reused_rowid_after_delete_captured(ctx, store, source, tmp_path):
    _, conn, kept = source
    run_pass(ctx, store, tmp_path / "staging")
    # Deleting the max-rowid row lets SQLite hand the same rowid to the next insert.
    conn.execute("DELETE FROM t7 WHERE key=?", (kept[1],))
    conn.execute("INSERT INTO t7(key, value) VALUES (?,?)",
                 (v.key(v.USER, tag=8), v.message_value("reused rowid", incoming=True)))
    assert conn.execute("SELECT rowid FROM t7 WHERE key=?", (v.key(v.USER, tag=8),)).fetchone()[0] == 6
    run_pass(ctx, store, tmp_path / "staging")
    assert "reused rowid" in _texts(store)


def test_key_never_in_output(ctx, store, tmp_path, capfd):
    run_pass(ctx, store, tmp_path / "staging")
    out, err = capfd.readouterr()
    for secret in (KEY.hex(), SALT.hex(), (KEY + SALT).hex()):
        assert secret not in out and secret not in err


def _unverified(monkeypatch):
    real = tg_inbox.clone_pair
    monkeypatch.setattr(tg_inbox, "clone_pair", lambda d, s, **kw: (real(d, s, **kw)[0], False))


def test_unverified_start_backfill_sets_no_cursor(ctx, store, tmp_path, monkeypatch):
    _unverified(monkeypatch)
    assert tg_inbox.start_backfill(ctx, store, tmp_path / "staging") is False
    assert get_cursor(store, "4242") is None
    assert get_cursor(store, "4242#backfill_hi") is None


def test_unverified_backfill_chunk_does_not_advance(ctx, store, tmp_path, monkeypatch):
    assert tg_inbox.start_backfill(ctx, store, tmp_path / "staging") is True
    _unverified(monkeypatch)
    assert tg_inbox.backfill_chunk(ctx, store, tmp_path / "staging", size=2) is True
    assert get_cursor(store, "4242#backfill_pos") == 0


def test_row_captured_after_snapshot_not_marked_gone(ctx, store, source, tmp_path, monkeypatch):
    """Process A clones before a message arrives; process B captures it; A's
    later gone check must not call it gone just because A's clone lacks it."""
    _, conn, _ = source
    run_pass(ctx, store, tmp_path / "staging")
    other = open_store(tmp_path / "inbox.sqlite")
    real = tg_inbox.clone_pair
    late = v.key(v.USER, tag=60)

    def clone_then_race(d, s, **kw):
        result = real(d, s, **kw)
        monkeypatch.setattr(tg_inbox, "clone_pair", real)
        conn.execute("INSERT INTO t7(key, value) VALUES (?,?)", (late, v.message_value("raced in", incoming=True)))
        run_pass(ctx, other, tmp_path / "staging-b")
        return result

    monkeypatch.setattr(tg_inbox, "clone_pair", clone_then_race)
    run_pass(ctx, store, tmp_path / "staging")
    assert store.execute("SELECT gone_at FROM messages WHERE key=?", (late,)).fetchone()[0] is None
    other.close()


def test_old_edit_beyond_rescan_margin_recorded(ctx, store, source, tmp_path):
    _, conn, kept = source
    run_pass(ctx, store, tmp_path / "staging")
    conn.executemany("INSERT INTO t7(key, value) VALUES (?,?)",
                     [(v.key(v.GROUP, tag=1000 + i), v.message_value("filler", incoming=True))
                      for i in range(tg_inbox.RESCAN_MARGIN + 1)])
    run_pass(ctx, store, tmp_path / "staging")
    conn.execute("UPDATE t7 SET value=? WHERE key=?", (v.message_value("hello, edited", incoming=True), kept[0]))
    run_pass(ctx, store, tmp_path / "staging")
    assert store.execute("SELECT text FROM messages WHERE key=?", (kept[0],)).fetchone()[0] == "hello, edited"
    assert [t for (t,) in store.execute("SELECT text FROM revisions")] == ["hello from Noe"]


def test_pass_does_not_redirect_process_stdout(ctx, store, tmp_path, monkeypatch):
    import contextlib

    def forbidden(*a, **kw):
        raise AssertionError("redirect_stdout is process-wide; account threads would lose logs")

    monkeypatch.setattr(contextlib, "redirect_stdout", forbidden)
    assert run_pass(ctx, store, tmp_path / "staging").verified is True
