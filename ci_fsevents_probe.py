"""CI diagnostic: when does watchdog report writes to a SQLite WAL file?"""
import platform
import sqlite3
import sys
import tempfile
import threading
import time
from pathlib import Path

import watchdog
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

T0 = time.monotonic()


def ts() -> str:
    return f"{time.monotonic() - T0:7.3f}"


class H(FileSystemEventHandler):
    def on_any_event(self, e):
        print(f"{ts()} EVENT {e.event_type:9} {Path(e.src_path).name} thread={threading.current_thread().name}", flush=True)


def scenario(label: str, writes):
    d = Path(tempfile.mkdtemp())
    print(f"\n== {label} dir={d}", flush=True)
    obs = Observer()
    obs.schedule(H(), str(d), recursive=False)
    obs.start()
    time.sleep(0.5)
    writes(d)
    time.sleep(4)
    obs.stop()
    obs.join(2)


def sqlite_wal(d: Path):
    c = sqlite3.connect(d / "db_sqlite", isolation_level=None)
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("CREATE TABLE t(k BLOB PRIMARY KEY, v BLOB)")
    print(f"{ts()} WRITE create", flush=True)
    for i in range(5):
        time.sleep(0.5)
        c.execute("INSERT INTO t VALUES (?, ?)", (bytes([i]), b"x" * 200))
        print(f"{ts()} WRITE insert {i}", flush=True)
    time.sleep(0.5)
    c.execute("DELETE FROM t WHERE k=?", (bytes([1]),))
    print(f"{ts()} WRITE delete", flush=True)
    c.close()


def plain_append(d: Path):
    f = d / "db_sqlite-wal"
    for i in range(5):
        time.sleep(0.5)
        with open(f, "ab") as fh:
            fh.write(b"y" * 100)
        print(f"{ts()} WRITE append {i}", flush=True)


print(platform.platform(), sys.version.split()[0], "watchdog", watchdog.__version__ if hasattr(watchdog, "__version__") else "?", flush=True)
from watchdog.observers import Observer as _O
print("observer class:", _O.__name__, _O.__module__, flush=True)
scenario("sqlite WAL inserts", sqlite_wal)
scenario("plain appends to one file", plain_append)
