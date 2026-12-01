"""One watcher per vault, enforced by a lock the watcher process holds.

The real tool.tg_watcher runs here only against tmp directories (never a
Telegram container); everything else uses a lock-holding sleeper.
"""
from __future__ import annotations

import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

import api.pipeline  # noqa: F401 - must load before api.capture (circular import)
from api import capture
from api.capture import CaptureSupervisor, _PopenHandle
from api.tests._procs import SLEEPER, kill_all, wait_gone

APPS_DIR = Path(__file__).resolve().parents[2]
# Fixed contract with tool/tg_watcher.py, written out so a drift on either side fails.
WATCHER_LOCK_NAME = ".tg_watcher.lock"
WATCHER_LOCKED_EXIT = 75


def vault_lock_held(vault: Path) -> bool:
    """Independent probe, not the production helper: is the vault lock taken?"""
    import fcntl
    import os

    path = vault / WATCHER_LOCK_NAME
    if not path.exists():
        return False
    fd = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def _hold_lock(vault: Path) -> subprocess.Popen:
    """A stand-in process that holds the vault lock like a running watcher."""
    code = textwrap.dedent(
        f"""
        import fcntl, os, time
        os.makedirs({str(vault)!r}, exist_ok=True)
        fd = os.open(os.path.join({str(vault)!r}, {WATCHER_LOCK_NAME!r}), os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        print("locked", flush=True)
        time.sleep(60)
        """
    )
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "locked"
    return proc


def _watcher(vault: Path, watch: Path) -> subprocess.Popen:
    return subprocess.Popen(
        [sys.executable, "-m", "tool.tg_watcher", "--vault", str(vault), "--watch", str(watch)],
        cwd=APPS_DIR,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )


def _wait_until(predicate, timeout=15.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


@pytest.fixture
def reaper():
    procs: list[subprocess.Popen] = []
    yield procs
    kill_all([p.pid for p in procs])
    for p in procs:
        p.wait(5)


# ── the watcher process itself ──────────────────────────────────────────────


def test_second_real_watcher_on_same_vault_refuses_to_start(tmp_path, reaper):
    vault, watch = tmp_path / "vault", tmp_path / "watched"
    watch.mkdir()
    first = _watcher(vault, watch)
    reaper.append(first)
    assert _wait_until(lambda: vault_lock_held(vault)), "first watcher never took the vault lock"

    second = _watcher(vault, watch)
    reaper.append(second)
    try:
        code = second.wait(10)
    except subprocess.TimeoutExpired:
        code = None
    assert code == WATCHER_LOCKED_EXIT, "second watcher on the same vault kept running"
    assert "already running" in second.stdout.read()
    assert first.poll() is None

    first.terminate()
    assert first.wait(10) == 0
    assert not vault_lock_held(vault)


def test_watcher_lock_is_released_by_a_hard_crash(tmp_path, reaper):
    vault, watch = tmp_path / "vault", tmp_path / "watched"
    watch.mkdir()
    crashed = _watcher(vault, watch)
    reaper.append(crashed)
    assert _wait_until(lambda: vault_lock_held(vault))
    crashed.kill()  # SIGKILL: no cleanup code runs
    crashed.wait(10)
    assert not vault_lock_held(vault)
    assert (vault / WATCHER_LOCK_NAME).exists()  # stale file is harmless

    again = _watcher(vault, watch)
    reaper.append(again)
    assert _wait_until(lambda: vault_lock_held(vault))
    assert again.poll() is None
    again.terminate()
    again.wait(10)


def test_watchers_on_different_vaults_do_not_conflict(tmp_path, reaper):
    watch = tmp_path / "watched"
    watch.mkdir()
    a = _watcher(tmp_path / "a", watch)
    b = _watcher(tmp_path / "b", watch)
    reaper.extend([a, b])
    assert _wait_until(lambda: vault_lock_held(tmp_path / "a") and vault_lock_held(tmp_path / "b"))
    assert a.poll() is None and b.poll() is None
    for p in (a, b):
        p.terminate()
        p.wait(10)


# ── probe ───────────────────────────────────────────────────────────────────


def test_production_probe_has_no_side_effects_on_missing_vault(tmp_path):
    vault = tmp_path / "nope"
    assert capture.vault_lock_held(vault) is False
    assert not vault.exists()


def test_production_probe_sees_lock_held_by_other_process(tmp_path, reaper):
    assert capture.WATCHER_LOCK_NAME == WATCHER_LOCK_NAME
    holder = _hold_lock(tmp_path / "vault")
    reaper.append(holder)
    assert capture.vault_lock_held(tmp_path / "vault") is True
    holder.kill()
    holder.wait(5)
    assert capture.vault_lock_held(tmp_path / "vault") is False


def test_subprocess_launcher_uses_the_lock_probe(tmp_path, reaper):
    holder = _hold_lock(tmp_path / "vault")
    reaper.append(holder)
    launcher = capture.SubprocessCaptureLauncher(tmp_path / "vault")
    assert launcher.lock_held_elsewhere() is True  # constructed only, never started
    holder.kill()
    holder.wait(5)
    assert launcher.lock_held_elsewhere() is False


# ── supervisor ──────────────────────────────────────────────────────────────


class _CountingLauncher:
    """Real lock probe on a tmp vault; start() runs a sleeper and is counted."""

    def __init__(self, vault: Path):
        self.vault = vault
        self.starts = 0
        self.procs: list[subprocess.Popen] = []

    def launchd_running(self):
        return False

    def lock_held_elsewhere(self):
        return vault_lock_held(self.vault)

    def start(self):
        self.starts += 1
        proc = subprocess.Popen(SLEEPER, stdin=subprocess.DEVNULL)
        self.procs.append(proc)
        return _PopenHandle(proc)

    def last_event_at(self):
        return None


def test_supervisor_reports_running_elsewhere_and_starts_nothing(tmp_path, reaper):
    holder = _hold_lock(tmp_path / "vault")
    reaper.append(holder)
    launcher = _CountingLauncher(tmp_path / "vault")
    sup = CaptureSupervisor(launcher, startup_grace=0.0, poll_interval=0.01)
    try:
        assert sup.status().state.value == "running_elsewhere"
        assert sup.start().state.value == "running_elsewhere"
        assert launcher.starts == 0

        holder.kill()
        holder.wait(5)
        assert sup.status().state.value == "stopped"
        sup.start()
        assert sup.wait_settled().state.value == "running"
        assert launcher.starts == 1
    finally:
        sup.stop()
        reaper.extend(launcher.procs)
    assert wait_gone([p.pid for p in launcher.procs]) == []


def test_watcher_exit_on_lock_is_reported_as_running_elsewhere(tmp_path):
    class _Racing(_CountingLauncher):
        def lock_held_elsewhere(self):
            return False  # lost the race: probe says free, the watcher then finds it held

        def start(self):
            self.starts += 1
            proc = subprocess.Popen([sys.executable, "-c", f"import sys; sys.exit({WATCHER_LOCKED_EXIT})"])
            self.procs.append(proc)
            return _PopenHandle(proc)

    sup = CaptureSupervisor(_Racing(tmp_path / "vault"), startup_grace=5.0, poll_interval=0.01)
    sup.start()
    assert sup.wait_settled().state.value == "running_elsewhere"
    assert sup.status().failure_reason is None
