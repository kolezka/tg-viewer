"""Local change capture: one supervised FSEvents watcher process.

The Settings switch `local_change_capture` maps to `tool.tg_watcher`, the
process that watches local file changes on this Mac and copies new media into
the vault. The periodic daemon is not started from here. Processes go through
an injectable CaptureLauncher (a subprocess in production, fakes in tests and
in browser checks). Failure reasons are redacted before they are stored.
"""
from __future__ import annotations

import fcntl
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Callable, Protocol

from pydantic import BaseModel


# Defined before the api.pipeline import below: pipeline imports CaptureStatus
# at its end, so importing this module first must already find these names.
class CaptureState(str, Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    FAILED = "failed"
    MANAGED_BY_LAUNCHD = "managed_by_launchd"
    RUNNING_ELSEWHERE = "running_elsewhere"


class CaptureStatus(BaseModel):
    state: CaptureState
    started_at: datetime | None = None
    last_event_at: datetime | None = None
    failure_reason: str | None = None


from api.pipeline import APPS_DIR, redact_reason  # noqa: E402 - see the comment above

WATCHER_LAUNCHD_LABEL = "com.tg-viewer.watcher"  # matches tool.launchd_install.WATCHER_LABEL
VAULT_ENV = "TG_VIEWER_VAULT"
# Test-only: selects an in-process fake launcher so browser checks never start
# the real watcher. Values: "ok", "fail", "launchd", "elsewhere". Never set it for real use.
FAKE_LAUNCHER_ENV = "TG_VIEWER_TEST_FAKE_CAPTURE"
# Contract with tool.tg_watcher: the watcher holds an flock on this file in the
# vault for its whole life and exits with this status when it is already held.
WATCHER_LOCK_NAME = ".tg_watcher.lock"
WATCHER_LOCKED_EXIT = 75


class CaptureHandle(Protocol):
    def poll(self) -> int | None:
        """None while the process runs, else its exit status."""

    def stop(self, timeout: float) -> None:
        """Ask the process to exit; force it after timeout."""


class CaptureLauncher(Protocol):
    def launchd_running(self) -> bool:
        """True when the launchd watcher agent is already running."""

    # Optional: `lock_held_elsewhere() -> bool`, True when another process
    # holds the vault lock. Launchers without it are treated as "not held".

    def start(self) -> CaptureHandle:
        """Start the capture process; raise on failure."""

    def last_event_at(self) -> datetime | None:
        """Time of the newest captured event, if known."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def default_vault_dir() -> Path:
    # Same vault as the launchd watcher agent: <repo root>/tg_vault.
    override = os.environ.get(VAULT_ENV)
    return Path(override) if override else APPS_DIR.parent / "tg_vault"


def vault_lock_held(vault_dir: Path) -> bool:
    """True when some process holds the watcher lock on this vault.

    Probes by trying the lock and releasing it at once. Never creates the vault
    or the lock file.
    """
    try:
        fd = os.open(Path(vault_dir) / WATCHER_LOCK_NAME, os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        os.close(fd)  # closing also drops the probe's own lock
    return False


class _PopenHandle:
    def __init__(self, proc: subprocess.Popen):
        self.proc = proc

    def poll(self) -> int | None:
        return self.proc.poll()

    def stop(self, timeout: float) -> None:
        if self.proc.poll() is not None:
            return
        self.proc.terminate()  # tg_watcher handles SIGTERM and stops its observer
        try:
            self.proc.wait(timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout)


class SubprocessCaptureLauncher:
    """Starts `python -m tool.tg_watcher --vault VAULT` and asks launchctl about the agent."""

    def __init__(self, vault_dir: Path, apps_dir: Path = APPS_DIR, python: str = sys.executable):
        self.vault_dir = Path(vault_dir)
        self.apps_dir = apps_dir
        self.python = python

    def launchd_running(self) -> bool:
        if sys.platform != "darwin":
            return False
        try:
            result = subprocess.run(
                ["launchctl", "print", f"gui/{os.getuid()}/{WATCHER_LAUNCHD_LABEL}"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0 and "state = running" in result.stdout

    def lock_held_elsewhere(self) -> bool:
        return vault_lock_held(self.vault_dir)

    def watcher_command(self) -> list[str]:
        """Command for the capture process; tests override it with a harmless child."""
        return [self.python, "-m", "tool.tg_watcher", "--vault", str(self.vault_dir.resolve())]

    def start(self) -> CaptureHandle:
        if not (self.apps_dir / "tool" / "tg_watcher.py").is_file():
            raise RuntimeError("Watcher is not available in this installation")
        proc = subprocess.Popen(self.watcher_command(), cwd=self.apps_dir, stdin=subprocess.DEVNULL)
        return _PopenHandle(proc)

    def last_event_at(self) -> datetime | None:
        try:
            mtime = (self.vault_dir / "index.jsonl").stat().st_mtime
        except OSError:
            return None
        return datetime.fromtimestamp(mtime, timezone.utc)


class _FakeHandle:
    def __init__(self):
        self.code: int | None = None

    def poll(self) -> int | None:
        return self.code

    def stop(self, timeout: float) -> None:
        self.code = -15


class EnvFakeCaptureLauncher:
    """Test-only launcher selected by TG_VIEWER_TEST_FAKE_CAPTURE. Starts nothing."""

    def __init__(self, mode: str):
        if mode not in ("ok", "fail", "launchd", "elsewhere"):
            raise ValueError(f"{FAKE_LAUNCHER_ENV} must be ok, fail, launchd or elsewhere")
        self.mode = mode
        self._started: datetime | None = None

    def launchd_running(self) -> bool:
        return self.mode == "launchd"

    def lock_held_elsewhere(self) -> bool:
        return self.mode == "elsewhere"

    def start(self) -> CaptureHandle:
        if self.mode == "fail":
            raise RuntimeError("Fake capture launcher refused to start (test mode)")
        self._started = _now()
        return _FakeHandle()

    def last_event_at(self) -> datetime | None:
        return self._started


def launcher_from_env(vault_dir: Path) -> CaptureLauncher:
    mode = os.environ.get(FAKE_LAUNCHER_ENV)
    if mode:
        print(f"WARNING: {FAKE_LAUNCHER_ENV}={mode}: test-only fake capture launcher, no watcher runs", file=sys.stderr)
        return EnvFakeCaptureLauncher(mode)
    return SubprocessCaptureLauncher(vault_dir)


class CaptureSupervisor:
    """Owns at most one capture process and reports its state."""

    def __init__(
        self,
        launcher: CaptureLauncher,
        *,
        startup_grace: float = 1.0,
        poll_interval: float = 1.0,
        stop_timeout: float = 5.0,
        clock: Callable[[], datetime] = _now,
    ):
        self.launcher = launcher
        self.startup_grace = startup_grace
        self.poll_interval = poll_interval
        self.stop_timeout = stop_timeout
        self._clock = clock
        # _lock guards the fields below and is only held for quick reads and
        # writes. _transition serializes start() and stop(); it is the one held
        # across launchctl calls, process start and the stop() wait, so status
        # readers and the monitor never block on them.
        self._lock = threading.RLock()
        self._transition = threading.Lock()
        self._state = CaptureState.STOPPED
        self._handle: CaptureHandle | None = None
        self._started_at: datetime | None = None
        self._reason: str | None = None
        self._generation = 0
        self._monitor: threading.Thread | None = None

    # ── transitions ────────────────────────────────────────────────────────

    def apply(self, enabled: bool) -> CaptureStatus:
        return self.start() if enabled else self.stop()

    def start(self) -> CaptureStatus:
        with self._transition:
            with self._lock:
                if self._state in (CaptureState.STARTING, CaptureState.RUNNING):
                    return self._snapshot()
            if self._launchd_running():
                with self._lock:
                    self._set(CaptureState.MANAGED_BY_LAUNCHD)
                    return self._snapshot()
            if self._lock_held_elsewhere():
                with self._lock:
                    self._set(CaptureState.RUNNING_ELSEWHERE)
                    return self._snapshot()
            try:
                handle = self.launcher.start()
            except Exception as exc:  # noqa: BLE001 - the message may hold paths; keep only the type
                with self._lock:
                    self._set(CaptureState.FAILED, reason=f"Capture process could not be started ({type(exc).__name__})")
                    return self._snapshot()
            with self._lock:
                self._generation += 1
                generation = self._generation
                self._handle = handle
                self._started_at = self._clock()
                self._set(CaptureState.STARTING, keep_started=True)
                self._monitor = threading.Thread(
                    target=self._watch, args=(handle, generation), name="capture-monitor", daemon=True
                )
                self._monitor.start()
                return self._snapshot()

    def stop(self) -> CaptureStatus:
        with self._transition:
            with self._lock:
                self._generation += 1  # retires the monitor before the process exits
                handle, self._handle = self._handle, None
            if handle is not None:
                try:
                    handle.stop(self.stop_timeout)
                except Exception as exc:  # noqa: BLE001 - reported as a redacted failure
                    with self._lock:
                        self._set(CaptureState.FAILED, reason=f"Capture process did not stop cleanly ({type(exc).__name__})")
                        return self._snapshot()
            with self._lock:
                self._set(CaptureState.STOPPED)
                return self._snapshot()

    def mark_failed(self, reason: str) -> None:
        with self._lock:
            self._set(CaptureState.FAILED, reason=reason)

    def wait_settled(self, timeout: float = 5.0) -> CaptureStatus:
        """Test helper: wait until the state leaves STARTING."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with self._lock:
                if self._state is not CaptureState.STARTING:
                    return self._snapshot()
            time.sleep(0.005)
        raise TimeoutError("capture did not settle")

    # ── reporting ──────────────────────────────────────────────────────────

    def status(self) -> CaptureStatus:
        with self._lock:
            seen = self._state
        # Probes run without the lock: launchctl can take seconds.
        launchd = self._launchd_running() if seen in (CaptureState.STOPPED, CaptureState.MANAGED_BY_LAUNCHD) else False
        elsewhere = (
            self._lock_held_elsewhere() if seen in (CaptureState.STOPPED, CaptureState.RUNNING_ELSEWHERE) else False
        )
        with self._lock:
            if self._state is not seen:
                return self._snapshot()  # a transition won the race; report it as is
            if seen is CaptureState.STOPPED and launchd:
                return CaptureStatus(state=CaptureState.MANAGED_BY_LAUNCHD, last_event_at=self._last_event())
            if seen is CaptureState.STOPPED and elsewhere:
                return CaptureStatus(state=CaptureState.RUNNING_ELSEWHERE, last_event_at=self._last_event())
            if seen is CaptureState.MANAGED_BY_LAUNCHD and not launchd:
                self._set(CaptureState.STOPPED)
            if seen is CaptureState.RUNNING_ELSEWHERE and not elsewhere:
                self._set(CaptureState.STOPPED)
            return self._snapshot()

    # ── internals ──────────────────────────────────────────────────────────

    def _launchd_running(self) -> bool:
        try:
            return bool(self.launcher.launchd_running())
        except Exception:  # noqa: BLE001 - unknown launchd state never blocks a start
            return False

    def _lock_held_elsewhere(self) -> bool:
        probe = getattr(self.launcher, "lock_held_elsewhere", None)
        if probe is None:
            return False
        try:
            return bool(probe())
        except Exception:  # noqa: BLE001 - an unreadable lock never blocks a start
            return False

    def _last_event(self) -> datetime | None:
        try:
            return self.launcher.last_event_at()
        except Exception:  # noqa: BLE001 - optional detail
            return None

    def _set(self, state: CaptureState, *, reason: str | None = None, keep_started: bool = False) -> None:
        self._state = state
        self._reason = redact_reason(reason) if reason else None
        if not keep_started and state is not CaptureState.RUNNING:
            self._started_at = None

    def _snapshot(self) -> CaptureStatus:
        active = self._state in (
            CaptureState.RUNNING,
            CaptureState.STARTING,
            CaptureState.MANAGED_BY_LAUNCHD,
            CaptureState.RUNNING_ELSEWHERE,
        )
        return CaptureStatus(
            state=self._state,
            started_at=self._started_at,
            last_event_at=self._last_event() if active else None,
            failure_reason=self._reason,
        )

    def _watch(self, handle: CaptureHandle, generation: int) -> None:
        began = time.monotonic()
        while True:
            code = handle.poll()
            with self._lock:
                if generation != self._generation:
                    return  # stopped or restarted by a newer transition
                if code == WATCHER_LOCKED_EXIT:
                    # Lost a start race: another watcher took the vault lock first.
                    self._handle = None
                    self._set(CaptureState.RUNNING_ELSEWHERE)
                    return
                if code is not None:
                    self._handle = None
                    self._set(CaptureState.FAILED, reason=f"Capture process exited unexpectedly (status {code})")
                    return
                if self._state is CaptureState.STARTING and time.monotonic() - began >= self.startup_grace:
                    self._set(CaptureState.RUNNING)
            time.sleep(self.poll_interval if self._state is CaptureState.RUNNING else min(0.05, self.poll_interval))
