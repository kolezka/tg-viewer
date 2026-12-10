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
