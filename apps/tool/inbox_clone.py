"""Copy-on-write snapshot of a live Postbox db + WAL pair.

Telegram's files are never opened for writing; clonefile(2) makes an APFS
clone in constant time, so a pass can run on every WAL write.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import os
import struct
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

DB_NAME = "db_sqlite"
WAL_NAME = "db_sqlite-wal"

_libc = ctypes.CDLL(ctypes.util.find_library("c"), use_errno=True)
_clonefile = _libc.clonefile
_clonefile.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint32]
_clonefile.restype = ctypes.c_int


class CloneError(OSError):
    pass


def clone_file(src: Path, dst: Path) -> None:
    if _clonefile(os.fsencode(src), os.fsencode(dst), 0) != 0:
        err = ctypes.get_errno()
        raise CloneError(err, f"clonefile {src} -> {dst}: {os.strerror(err)}")


@dataclass(frozen=True)
class DbStamp:
    db_size: int
    db_mtime_ns: int
    change_counter: int
    wal_salts: bytes | None


def read_stamp(db_dir: Path) -> DbStamp:
    db = Path(db_dir) / DB_NAME
    try:
        st = db.stat()
        with open(db, "rb") as f:
            header = f.read(28)
    except OSError as exc:
        raise CloneError(exc.errno or 0, f"cannot read {db}: {exc}") from exc
    counter = struct.unpack(">I", header[24:28])[0] if len(header) >= 28 else 0
    salts = None
    try:
        with open(Path(db_dir) / WAL_NAME, "rb") as f:
            wal_header = f.read(24)
        if len(wal_header) == 24:
            salts = wal_header[16:24]
    except FileNotFoundError:
        pass
    # mtime catches a checkpoint writing pages into the db; WAL mode does not
    # reliably bump the header change counter.
    return DbStamp(st.st_size, st.st_mtime_ns, counter, salts)


def _log(msg: str) -> None:
    print(f"[inbox {datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def clone_pair(db_dir: Path, staging: Path, attempts: int = 5) -> tuple[Path, bool]:
    db_dir, staging = Path(db_dir), Path(staging)
    staging.mkdir(parents=True, exist_ok=True)
    target = staging
    for _ in range(max(1, attempts)):
        target = staging / uuid.uuid4().hex
        target.mkdir(mode=0o700)
        before = read_stamp(db_dir)
        clone_file(db_dir / DB_NAME, target / DB_NAME)
        if (db_dir / WAL_NAME).exists():
            try:
                clone_file(db_dir / WAL_NAME, target / WAL_NAME)
            except CloneError as exc:
                if (db_dir / WAL_NAME).exists():
                    raise
                _log(f"WAL vanished during clone: {exc}")
        if read_stamp(db_dir) == before:
            return target, True
        for p in target.iterdir():
            p.unlink()
        target.rmdir()
    target = staging / uuid.uuid4().hex
    target.mkdir(mode=0o700)
    clone_file(db_dir / DB_NAME, target / DB_NAME)
    if (db_dir / WAL_NAME).exists():
        clone_file(db_dir / WAL_NAME, target / WAL_NAME)
    _log(f"possible gap: db/WAL kept changing during {attempts} clone attempt(s)")
    return target, False
