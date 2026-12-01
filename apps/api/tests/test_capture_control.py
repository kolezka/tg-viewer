"""Local change capture control. Synthetic only.

Every app gets a fake CaptureLauncher: no test starts tool.tg_watcher,
tool.tg_daemon, queries launchctl or touches a Telegram container.
"""
from __future__ import annotations

import json
import threading
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.capture import CaptureState, CaptureSupervisor, EnvFakeCaptureLauncher

JSON = {"Content-Type": "application/json"}
EVENT_AT = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


class FakeHandle:
    def __init__(self):
        self.code: int | None = None
        self.stopped = threading.Event()

    def poll(self):
        return self.code

    def stop(self, timeout):
        self.stopped.set()
        self.code = -15


class FakeLauncher:
    def __init__(self, *, fail: str | None = None, launchd: bool = False):
        self.fail = fail
        self.launchd = launchd
        self.handles: list[FakeHandle] = []

    @property
    def starts(self) -> int:
        return len(self.handles)

    def launchd_running(self):
        return self.launchd

    def start(self):
        if self.fail:
            raise RuntimeError(self.fail)
        handle = FakeHandle()
        self.handles.append(handle)
        return handle

    def last_event_at(self):
        return EVENT_AT


def supervisor(launcher, **kw) -> CaptureSupervisor:
    return CaptureSupervisor(launcher, startup_grace=0.0, poll_interval=0.01, **kw)


@pytest.fixture
def make_client(tmp_path, monkeypatch):
    monkeypatch.delenv("TG_VIEWER_WEB_DIST", raising=False)
    clients = []

    def factory(launcher, settings_path=None, restore_capture=False):
        app = create_app(
            None,
            webui_first=True,
            backup_root=tmp_path / "runs",
            settings_path=settings_path or tmp_path / "cfg" / "settings.json",
            capture_launcher=launcher,
            restore_capture=restore_capture,
        )
        # Fast settle for tests; production keeps the 1 s startup grace.
        app.state.capture_supervisor.startup_grace = 0.0
        app.state.capture_supervisor.poll_interval = 0.01
        client = TestClient(app)
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for client in clients:
        client.__exit__(None, None, None)


def put(client, local, sync=False):
    response = client.put(
        "/api/settings/collection", headers=JSON, json={"local_change_capture": local, "telegram_account_sync": sync}
    )
    assert response.status_code == 200
    return response


def settled(client) -> dict:
    client.app.state.capture_supervisor.wait_settled()
    return client.get("/api/capture/status").json()


# ── on/off transitions ──────────────────────────────────────────────────────


def test_switch_on_starts_and_off_stops(make_client):
    launcher = FakeLauncher()
    client = make_client(launcher)
    assert client.get("/api/capture/status").json()["state"] == "stopped"

    put(client, True)
    body = settled(client)
    assert body["state"] == "running"
    assert body["started_at"] is not None
    assert body["last_event_at"] == "2026-01-02T03:04:05Z"
    assert launcher.starts == 1

    put(client, False)
    assert launcher.handles[0].stopped.is_set()
    body = client.get("/api/capture/status").json()
    assert body == {"state": "stopped", "started_at": None, "last_event_at": None, "failure_reason": None}


def test_pipeline_status_reports_capture(make_client):
    client = make_client(FakeLauncher())
    put(client, True)
    client.app.state.capture_supervisor.wait_settled()
    assert client.get("/api/pipeline/status").json()["capture"]["state"] == "running"


def test_repeated_on_does_not_start_twice(make_client):
    launcher = FakeLauncher()
    client = make_client(launcher)
    put(client, True)
    put(client, True)
    settled(client)
    put(client, True)
    assert launcher.starts == 1


def test_server_shutdown_stops_capture(make_client):
    launcher = FakeLauncher()
    client = make_client(launcher)
    put(client, True)
    client.__exit__(None, None, None)
    assert launcher.handles[0].stopped.is_set()


# ── independence from telegram_account_sync ─────────────────────────────────


@pytest.mark.parametrize("local", [False, True])
def test_telegram_sync_does_not_affect_capture(make_client, local):
    launcher = FakeLauncher()
    client = make_client(launcher)
    put(client, local, sync=False)
    before = settled(client)["state"]
    put(client, local, sync=True)
    put(client, local, sync=False)
    assert settled(client)["state"] == before
    assert launcher.starts == (1 if local else 0)


# ── failures ────────────────────────────────────────────────────────────────


def test_start_failure_is_reported_redacted(make_client):
    launcher = FakeLauncher(fail="cannot open /Users/someone/Library/Group Containers/x for 1234567890")
    client = make_client(launcher)
    put(client, True)
    body = settled(client)
    assert body["state"] == "failed"
    assert "Capture process could not be started" in body["failure_reason"]
    assert "/Users" not in body["failure_reason"]
    assert "1234567890" not in body["failure_reason"]
    assert body["started_at"] is None


def test_start_failure_stores_only_the_exception_type(make_client):
    launcher = FakeLauncher(fail="cannot open /Users/Jan Maria/Group Containers/x")
    client = make_client(launcher)
    put(client, True)
    body = settled(client)
    assert body["failure_reason"] == "Capture process could not be started (RuntimeError)"


def test_process_exit_after_start_is_reported(make_client):
    launcher = FakeLauncher()
    client = make_client(launcher)
    put(client, True)
    settled(client)
    launcher.handles[0].code = 2
    sup = client.app.state.capture_supervisor
    for _ in range(500):
        if sup.status().state is CaptureState.FAILED:
            break
        threading.Event().wait(0.01)
    body = client.get("/api/capture/status").json()
    assert body["state"] == "failed"
    assert body["failure_reason"] == "Capture process exited unexpectedly (status 2)"


def test_failed_capture_can_be_turned_off_and_on_again(make_client):
    launcher = FakeLauncher(fail="nope")
    client = make_client(launcher)
    put(client, True)
    assert settled(client)["state"] == "failed"
    put(client, False)
    assert settled(client)["state"] == "stopped"
    launcher.fail = None
    put(client, True)
    assert settled(client)["state"] == "running"


# ── launchd ─────────────────────────────────────────────────────────────────


def test_launchd_agent_running_prevents_duplicate(make_client):
    launcher = FakeLauncher(launchd=True)
    client = make_client(launcher)
    assert client.get("/api/capture/status").json()["state"] == "managed_by_launchd"
    put(client, True)
    assert settled(client)["state"] == "managed_by_launchd"
    assert launcher.starts == 0


def test_launchd_stop_returns_to_stopped():
    launcher = FakeLauncher(launchd=True)
    sup = supervisor(launcher)
    assert sup.start().state is CaptureState.MANAGED_BY_LAUNCHD
    launcher.launchd = False
    assert sup.status().state is CaptureState.STOPPED
    assert launcher.starts == 0


# ── boot restore ────────────────────────────────────────────────────────────


def test_boot_with_flag_true_starts_capture(make_client, tmp_path):
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"local_change_capture": True, "telegram_account_sync": False}))
    launcher = FakeLauncher()
    client = make_client(launcher, settings_path=path, restore_capture=True)
    assert settled(client)["state"] == "running"
    assert launcher.starts == 1


@pytest.mark.parametrize(
    "content",
    [None, json.dumps({"local_change_capture": False, "telegram_account_sync": True})],
)
def test_boot_with_flag_false_or_missing_starts_nothing(make_client, tmp_path, content):
    path = tmp_path / "s.json"
    if content is not None:
        path.write_text(content)
    launcher = FakeLauncher()
    client = make_client(launcher, settings_path=path, restore_capture=True)
    assert client.get("/api/capture/status").json()["state"] == "stopped"
    assert launcher.starts == 0


def test_app_without_restore_flag_never_autostarts(make_client, tmp_path):
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"local_change_capture": True, "telegram_account_sync": False}))
    launcher = FakeLauncher()
    client = make_client(launcher, settings_path=path, restore_capture=False)
    assert client.get("/api/capture/status").json()["state"] == "stopped"
    assert launcher.starts == 0


def test_boot_with_flag_true_and_launchd_does_not_duplicate(make_client, tmp_path):
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"local_change_capture": True, "telegram_account_sync": False}))
    launcher = FakeLauncher(launchd=True)
    client = make_client(launcher, settings_path=path, restore_capture=True)
    assert client.get("/api/capture/status").json()["state"] == "managed_by_launchd"
    assert launcher.starts == 0


@pytest.mark.parametrize("content", ["{not json", '{"local_change_capture": "true", "telegram_account_sync": false}'])
def test_boot_with_malformed_settings_reports_failure(make_client, tmp_path, content):
    path = tmp_path / "s.json"
    path.write_text(content)
    launcher = FakeLauncher()
    client = make_client(launcher, settings_path=path, restore_capture=True)
    body = client.get("/api/capture/status").json()
    assert body["state"] == "failed"
    assert body["failure_reason"].startswith("Settings could not be read at startup")
    assert launcher.starts == 0
    assert path.read_text() == content


def test_malformed_put_does_not_change_capture(make_client):
    launcher = FakeLauncher()
    client = make_client(launcher)
    bad = client.put("/api/settings/collection", headers=JSON, json={"local_change_capture": "yes", "telegram_account_sync": False})
    assert bad.status_code == 422
    assert launcher.starts == 0
    assert client.get("/api/capture/status").json()["state"] == "stopped"


# ── test-only env fake ──────────────────────────────────────────────────────


def test_env_fake_launcher_modes():
    assert supervisor(EnvFakeCaptureLauncher("ok")).start().state is CaptureState.STARTING
    assert supervisor(EnvFakeCaptureLauncher("fail")).start().state is CaptureState.FAILED
    assert supervisor(EnvFakeCaptureLauncher("launchd")).start().state is CaptureState.MANAGED_BY_LAUNCHD
    with pytest.raises(ValueError):
        EnvFakeCaptureLauncher("real")


def test_env_var_selects_fake_launcher(monkeypatch, tmp_path):
    from api.capture import FAKE_LAUNCHER_ENV, SubprocessCaptureLauncher, launcher_from_env

    monkeypatch.setenv(FAKE_LAUNCHER_ENV, "ok")
    assert isinstance(launcher_from_env(tmp_path), EnvFakeCaptureLauncher)
    monkeypatch.delenv(FAKE_LAUNCHER_ENV)
    real = launcher_from_env(tmp_path)
    assert isinstance(real, SubprocessCaptureLauncher)  # constructed only, never started
