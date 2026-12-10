"""`./tg-viewer clean` must never delete the permanent DM inbox."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]


def test_clean_skips_inbox(tmp_path):
    shutil.copy(REPO / "tg-viewer", tmp_path / "tg-viewer")
    (tmp_path / "tg_x").mkdir()
    (tmp_path / "tg_x" / "f").write_text("backup")
    (tmp_path / "tg_inbox_copy").mkdir()
    (tmp_path / "tg_inbox_copy" / "inbox.sqlite").write_text("archive")
    proc = subprocess.run(["bash", str(tmp_path / "tg-viewer"), "clean"], input="y\n",
                          capture_output=True, text=True, cwd=tmp_path, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert not (tmp_path / "tg_x").exists()
    assert (tmp_path / "tg_inbox_copy" / "inbox.sqlite").read_text() == "archive"
    assert "tg_inbox_copy" in proc.stdout + proc.stderr


def test_clean_skips_deeply_nested_inbox(tmp_path):
    shutil.copy(REPO / "tg-viewer", tmp_path / "tg-viewer")
    deep = tmp_path / "tg_snap" / "a" / "b" / "c"
    deep.mkdir(parents=True)
    (deep / "inbox.sqlite").write_text("archive")
    proc = subprocess.run(["bash", str(tmp_path / "tg-viewer"), "clean"], input="y\n",
                          capture_output=True, text=True, cwd=tmp_path, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert (deep / "inbox.sqlite").read_text() == "archive"


def test_clean_skips_dir_it_cannot_scan(tmp_path):
    shutil.copy(REPO / "tg-viewer", tmp_path / "tg-viewer")
    locked = tmp_path / "tg_locked" / "sub"
    locked.mkdir(parents=True)
    (locked / "inbox.sqlite").write_text("archive")
    locked.chmod(0o000)
    try:
        proc = subprocess.run(["bash", str(tmp_path / "tg-viewer"), "clean"], input="y\n",
                              capture_output=True, text=True, cwd=tmp_path, timeout=30)
    finally:
        locked.chmod(0o755)
    assert proc.returncode == 0, proc.stderr
    assert (locked / "inbox.sqlite").read_text() == "archive"
