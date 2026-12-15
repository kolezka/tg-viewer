"""Coherent APFS clone of db_sqlite + db_sqlite-wal."""
from __future__ import annotations

import errno
import struct

import pytest

from tool import inbox_clone
from tool.inbox_clone import CloneError, clone_file, clone_pair, read_stamp


def _wal_header(salts: bytes) -> bytes:
    return struct.pack(">IIII", 0x377F0682, 3007000, 4096, 0) + salts + b"\x00" * 8


@pytest.fixture
def db_dir(tmp_path):
    d = tmp_path / "db"
    d.mkdir()
    header = b"SQLite format 3\x00" + b"\x00" * 8 + struct.pack(">I", 5) + b"\x00" * 4
    (d / "db_sqlite").write_bytes(header + b"\x11" * 4064)
    (d / "db_sqlite-wal").write_bytes(_wal_header(b"AAAABBBB") + b"\x22" * 100)
    return d


def _require_clonefile(tmp_path):
    src = tmp_path / "probe-src"
    src.write_bytes(b"x")
    try:
        clone_file(src, tmp_path / "probe-dst")
    except CloneError as exc:
        if exc.errno == errno.ENOTSUP:
            pytest.skip("filesystem does not support clonefile")
        raise


def test_clone_file_copies_bytes(tmp_path):
    _require_clonefile(tmp_path)
    src = tmp_path / "src"
    src.write_bytes(b"payload" * 1000)
    clone_file(src, tmp_path / "dst")
    assert (tmp_path / "dst").read_bytes() == b"payload" * 1000


def test_read_stamp(db_dir):
    s = read_stamp(db_dir)
    assert s.change_counter == 5
    assert s.wal_salts == b"AAAABBBB"
    assert s.db_size == 4096


def test_clone_pair_coherent(db_dir, tmp_path):
    _require_clonefile(tmp_path)
    path, verified = clone_pair(db_dir, tmp_path / "staging")
    assert verified is True
    assert (path / "db_sqlite").read_bytes() == (db_dir / "db_sqlite").read_bytes()
    assert (path / "db_sqlite-wal").read_bytes() == (db_dir / "db_sqlite-wal").read_bytes()


def _reset_wal_once(monkeypatch, db_dir, times):
    real = inbox_clone.clone_file
    state = {"left": times}

    def racing(src, dst):
        real(src, dst)
        if src.name == "db_sqlite" and state["left"]:
            state["left"] -= 1
            # Telegram checkpoints and restarts the WAL between our two clones.
            (db_dir / "db_sqlite-wal").write_bytes(_wal_header(b"CCCC" + bytes([state["left"]]) * 4))

    monkeypatch.setattr(inbox_clone, "clone_file", racing)


def test_clone_pair_detects_wal_reset(db_dir, tmp_path, monkeypatch):
    _require_clonefile(tmp_path)
    _reset_wal_once(monkeypatch, db_dir, times=1)
    _, verified = clone_pair(db_dir, tmp_path / "staging", attempts=1)
    assert verified is False


def test_clone_pair_retries_after_wal_reset(db_dir, tmp_path, monkeypatch):
    _require_clonefile(tmp_path)
    _reset_wal_once(monkeypatch, db_dir, times=1)
    _, verified = clone_pair(db_dir, tmp_path / "staging", attempts=2)
    assert verified is True


def test_clone_missing_source_raises(tmp_path):
    with pytest.raises(CloneError):
        clone_file(tmp_path / "nope", tmp_path / "dst")
