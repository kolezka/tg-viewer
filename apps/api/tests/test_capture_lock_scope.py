"""Slow launcher calls must not block status readers on the supervisor lock."""
from __future__ import annotations

import threading
import time

from api.capture import CaptureSupervisor
from api.tests.test_capture_control import FakeHandle, FakeLauncher


def _status_returns_quickly(sup, limit=1.0) -> bool:
    done = threading.Event()
    threading.Thread(target=lambda: (sup.status(), done.set()), daemon=True).start()
    return done.wait(limit)


def test_status_is_not_blocked_by_a_slow_stop():
    release = threading.Event()

    class _SlowHandle(FakeHandle):
        def stop(self, timeout):
            release.wait(10)
            super().stop(timeout)

    class _Launcher(FakeLauncher):
        def start(self):
            handle = _SlowHandle()
            self.handles.append(handle)
            return handle

    sup = CaptureSupervisor(_Launcher(), startup_grace=0.0, poll_interval=0.01)
    sup.start()
    sup.wait_settled()
    stopper = threading.Thread(target=sup.stop)
    stopper.start()
    time.sleep(0.1)
    try:
        assert _status_returns_quickly(sup), "status() waited for handle.stop()"
    finally:
        release.set()
        stopper.join(10)
    assert sup.status().state.value == "stopped"


def test_status_is_not_blocked_by_a_slow_launchctl_probe():
    entered, release = threading.Event(), threading.Event()

    class _Launcher(FakeLauncher):
        calls = 0

        def launchd_running(self):
            type(self).calls += 1
            if type(self).calls == 1:
                entered.set()
                release.wait(10)
            return False

    sup = CaptureSupervisor(_Launcher(), startup_grace=0.0, poll_interval=0.01)
    starter = threading.Thread(target=sup.start)
    starter.start()
    assert entered.wait(5)
    try:
        assert _status_returns_quickly(sup), "status() waited for a launchctl call in start()"
    finally:
        release.set()
        starter.join(10)
    sup.stop()


def test_start_during_a_slow_stop_waits_and_then_starts():
    release = threading.Event()

    class _SlowHandle(FakeHandle):
        def stop(self, timeout):
            release.wait(10)
            super().stop(timeout)

    class _Launcher(FakeLauncher):
        def start(self):
            handle = _SlowHandle()
            self.handles.append(handle)
            return handle

    launcher = _Launcher()
    sup = CaptureSupervisor(launcher, startup_grace=0.0, poll_interval=0.01)
    sup.start()
    sup.wait_settled()
    stopper = threading.Thread(target=sup.stop)
    stopper.start()
    time.sleep(0.1)
    starter = threading.Thread(target=sup.start)
    starter.start()
    time.sleep(0.1)
    assert launcher.starts == 1  # no second process while the first is still stopping
    release.set()
    stopper.join(10)
    starter.join(10)
    assert launcher.starts == 2
    assert sup.wait_settled().state.value == "running"
    sup.stop()
