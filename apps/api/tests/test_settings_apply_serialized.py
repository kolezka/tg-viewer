"""Concurrent settings PUTs: each save is applied before the next save starts."""
from __future__ import annotations

import threading

from fastapi.testclient import TestClient

from api.app import create_app
from api.tests.test_capture_control import FakeLauncher

JSON = {"Content-Type": "application/json"}


class _RecordingStore:
    """Wraps the real store; the first save waits (bounded) for a second save to begin."""

    def __init__(self, inner, events):
        self.inner, self.events = inner, events
        self.second_save_started = threading.Event()
        self.saves = 0
        self.guard = threading.Lock()

    def load(self):
        return self.inner.load()

    def save(self, settings):
        with self.guard:
            self.saves += 1
            nth = self.saves
        self.events.append(("save", settings.local_change_capture))
        if nth == 1:
            self.second_save_started.wait(1.0)  # times out when PUTs are serialized
        else:
            self.second_save_started.set()
        return self.inner.save(settings)


class _RecordingSupervisor:
    def __init__(self, inner, events):
        self.inner, self.events = inner, events

    def apply(self, enabled):
        self.events.append(("apply", enabled))
        return self.inner.apply(enabled)

    def __getattr__(self, name):
        return getattr(self.inner, name)


def test_concurrent_puts_never_interleave_save_and_apply(tmp_path, monkeypatch):
    monkeypatch.delenv("TG_VIEWER_WEB_DIST", raising=False)
    app = create_app(
        None,
        webui_first=True,
        backup_root=tmp_path / "runs",
        settings_path=tmp_path / "cfg" / "settings.json",
        capture_launcher=FakeLauncher(),
    )
    events: list[tuple[str, bool]] = []
    app.state.settings_store = _RecordingStore(app.state.settings_store, events)
    app.state.capture_supervisor = _RecordingSupervisor(app.state.capture_supervisor, events)
    with TestClient(app) as client:
        def put(value):
            body = {"local_change_capture": value, "telegram_account_sync": False}
            assert client.put("/api/settings/collection", headers=JSON, json=body).status_code == 200

        first = threading.Thread(target=put, args=(True,))
        first.start()
        while not events:
            pass
        second = threading.Thread(target=put, args=(False,))
        second.start()
        first.join(10)
        second.join(10)

    assert len(events) == 4
    for i in (0, 2):
        assert events[i][0] == "save" and events[i + 1] == ("apply", events[i][1]), events
    persisted = app.state.settings_store.load().local_change_capture
    assert persisted == events[-1][1]
