"""Pipeline run, WebUI-first startup and collection settings. Synthetic only.

No test runs the real backup or decrypt: every app gets a fake StageExecutor.
"""
from __future__ import annotations

import json
import shutil
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.pipeline import RunContext, StageFailed, StageName, redact_reason

JSON = {"Content-Type": "application/json"}
STOPPED = {"state": "stopped", "started_at": None, "last_event_at": None, "failure_reason": None}
DATA_ENDPOINTS = [
    "/api/databases",
    "/api/users",
    "/api/chats",
    "/api/stats",
    "/api/media",
    "/api/storage",
    "/api/logs",
    "/api/ghosts",
    "/api/forensics",
    "/api/export-data",
    "/api/messages",
]


class FakeExecutor:
    """Records stage calls; optionally fails a stage or blocks on a gate."""

    def __init__(self, parsed_source: Path | None = None, fail: StageName | None = None, reason: str = "boom"):
        self.parsed_source = parsed_source
        self.fail = fail
        self.reason = reason
        self.calls: list[StageName] = []
        self.gates: dict[StageName, threading.Event] = {}
        self.entered: dict[StageName, threading.Event] = {s: threading.Event() for s in StageName}

    def block(self, stage: StageName) -> threading.Event:
        self.gates[stage] = threading.Event()
        return self.gates[stage]

    def run(self, stage: StageName, context: RunContext) -> None:
        self.calls.append(stage)
        self.entered[stage].set()
        gate = self.gates.get(stage)
        if gate is not None:
            assert gate.wait(10), "test gate never released"
        if stage is self.fail:
            raise StageFailed(self.reason)
        if stage is StageName.BACKUP:
            context.backup_dir = context.backup_root / "tg_synthetic"
            context.backup_dir.mkdir(parents=True, exist_ok=True)
        elif stage is StageName.PARSE and self.parsed_source is not None:
            target = context.backup_dir / "parsed_data"
            shutil.copytree(self.parsed_source, target)
            context.parsed_dir = target


def _wait_finished(client: TestClient, timeout: float = 10) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        body = client.get("/api/pipeline/status").json()
        if body["run"] and body["run"]["state"] != "running":
            return body
        time.sleep(0.01)
    raise AssertionError("pipeline run did not finish")


def _stage_states(run: dict) -> list[tuple[str, str]]:
    return [(s["name"], s["state"]) for s in run["stages"]]


@pytest.fixture
def make_client(tmp_path, monkeypatch):
    monkeypatch.delenv("TG_VIEWER_WEB_DIST", raising=False)
    clients = []

    def factory(executor, data_dir=None, webui_first=True, settings_path=None):
        app = create_app(
            data_dir,
            webui_first=webui_first,
            backup_root=tmp_path / "runs",
            stage_executor=executor,
            settings_path=settings_path or tmp_path / "config" / "settings.json",
        )
        client = TestClient(app, client=("127.0.0.1", 12345))
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for client in clients:
        client.app.state.pipeline_runner.wait(10)
        client.__exit__(None, None, None)


# ── stage ordering and failure ──────────────────────────────────────────────


def test_successful_run_executes_stages_in_order(make_client, mini_data_dir):
    executor = FakeExecutor(parsed_source=mini_data_dir)
    client = make_client(executor)

    started = client.post("/api/pipeline/runs", headers=JSON, json={})
    assert started.status_code == 202
    body = _wait_finished(client)

    assert executor.calls == [StageName.BACKUP, StageName.DECRYPT, StageName.PARSE]
    run = body["run"]
    assert run["id"] == started.json()["id"]
    assert run["state"] == "succeeded"
    assert [s["label"] for s in run["stages"]] == ["Backup", "Decrypt", "Parse", "Load archive"]
    assert all(s["state"] == "done" for s in run["stages"])
    starts = [s["started_at"] for s in run["stages"]]
    finishes = [s["finished_at"] for s in run["stages"]]
    assert all(starts) and all(finishes)
    for i in range(3):
        assert finishes[i] <= starts[i + 1]


@pytest.mark.parametrize("failing", [StageName.BACKUP, StageName.DECRYPT, StageName.PARSE])
def test_failure_stops_later_stages(make_client, mini_data_dir, failing):
    executor = FakeExecutor(parsed_source=mini_data_dir, fail=failing)
    client = make_client(executor)

    client.post("/api/pipeline/runs", headers=JSON, json={})
    run = _wait_finished(client)["run"]

    order = list(StageName)
    cut = order.index(failing)
    assert executor.calls == order[: cut + 1]
    assert run["state"] == "failed"
    states = _stage_states(run)
    assert states[:cut] == [(s.value, "done") for s in order[:cut]]
    assert states[cut] == (failing.value, "failed")
    assert states[cut + 1 :] == [(s.value, "skipped") for s in order[cut + 1 :]]
    for later in run["stages"][cut + 1 :]:
        assert later["started_at"] is None and later["finished_at"] is None
    # The archive must stay unloaded after a failed run.
    assert client.get("/api/stats").status_code == 503


def test_failure_reason_is_redacted(make_client):
    secret = "decrypt failed for /Users/someone/tg_2026-01-01_00-00-00/account-123456789 key=00112233445566778899aabbccddeeff"
    client = make_client(FakeExecutor(fail=StageName.DECRYPT, reason=secret))
    client.post("/api/pipeline/runs", headers=JSON, json={})
    stage = _wait_finished(client)["run"]["stages"][1]
    reason = stage["failure_reason"]
    assert stage["state"] == "failed"
    assert "/Users" not in reason and "someone" not in reason
    assert "123456789" not in reason and "aabbccdd" not in reason
    assert reason.startswith("decrypt failed for")


def test_unexpected_exception_is_reported_without_its_message(make_client):
    class Exploding(FakeExecutor):
        def run(self, stage, context):
            raise RuntimeError("message text: hello from a private chat")

    client = make_client(Exploding())
    client.post("/api/pipeline/runs", headers=JSON, json={})
    stage = _wait_finished(client)["run"]["stages"][0]
    assert stage["state"] == "failed"
    assert stage["failure_reason"] == "Unexpected error in Backup stage (RuntimeError)"


def test_redact_reason_strips_paths_ids_and_hex():
    assert redact_reason("x C:\\Users\\a\\b y") == "x <path> y"
    assert redact_reason("id 1234567 ok") == "id <number> ok"
    assert redact_reason("k deadbeefdeadbeef00") == "k <hex>"
    assert len(redact_reason("z" * 500)) == 160


def test_redact_reason_hides_every_part_of_spaced_paths():
    out = redact_reason("cannot open /Users/Jan Maria Kowalski/tg vault/x now")
    assert "Jan" not in out and "Maria" not in out and "Kowalski" not in out and "vault" not in out
    assert out.startswith("cannot open <path>")
    quoted = redact_reason("[Errno 2] No such file or directory: '/Users/Jan/Secret Project Files/a b.db'")
    assert quoted == "[Errno 2] No such file or directory: <path>"
    assert redact_reason('x "C:\\Users\\Jan K\\a b" y') == "x <path> y"


# ── concurrency and status transitions ──────────────────────────────────────


def test_concurrent_start_returns_409(make_client, mini_data_dir):
    executor = FakeExecutor(parsed_source=mini_data_dir)
    gate = executor.block(StageName.BACKUP)
    client = make_client(executor)

    first = client.post("/api/pipeline/runs", headers=JSON, json={})
    assert first.status_code == 202
    assert executor.entered[StageName.BACKUP].wait(5)

    second = client.post("/api/pipeline/runs", headers=JSON, json={})
    assert second.status_code == 409
    assert second.json()["detail"] == "A pipeline run is already in progress"

    gate.set()
    _wait_finished(client)
    history = client.get("/api/pipeline/runs").json()["runs"]
    assert len(history) == 1
    assert executor.calls.count(StageName.BACKUP) == 1

    # Once finished, a new run is accepted again.
    assert client.post("/api/pipeline/runs", headers=JSON, json={}).status_code == 202
    _wait_finished(client)
    assert len(client.get("/api/pipeline/runs").json()["runs"]) == 2


def test_status_transitions_observed_through_api(make_client, mini_data_dir):
    executor = FakeExecutor(parsed_source=mini_data_dir)
    gates = {s: executor.block(s) for s in (StageName.BACKUP, StageName.DECRYPT, StageName.PARSE)}
    client = make_client(executor)

    idle = client.get("/api/pipeline/status").json()
    assert idle == {"archive_loaded": False, "archive": None, "run": None, "capture": STOPPED}

    client.post("/api/pipeline/runs", headers=JSON, json={})
    expected = {
        StageName.BACKUP: ["running", "waiting", "waiting", "waiting"],
        StageName.DECRYPT: ["done", "running", "waiting", "waiting"],
        StageName.PARSE: ["done", "done", "running", "waiting"],
    }
    for stage, states in expected.items():
        assert executor.entered[stage].wait(5)
        run = client.get("/api/pipeline/status").json()["run"]
        assert run["state"] == "running"
        assert [s["state"] for s in run["stages"]] == states
        assert client.get("/api/stats").status_code == 503
        gates[stage].set()

    body = _wait_finished(client)
    assert body["archive_loaded"] is True
    assert [s["state"] for s in body["run"]["stages"]] == ["done"] * 4


def test_start_requires_json_content_type(make_client):
    client = make_client(FakeExecutor())
    response = client.post("/api/pipeline/runs", content="x", headers={"Content-Type": "text/plain"})
    assert response.status_code == 415
    assert client.get("/api/pipeline/status").json()["run"] is None


# ── archive loading and not-loaded responses ────────────────────────────────


@pytest.mark.parametrize("path", DATA_ENDPOINTS)
def test_data_endpoints_report_archive_not_loaded(make_client, path):
    client = make_client(FakeExecutor())
    response = client.get(path)
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "archive_not_loaded"


def test_more_data_endpoints_report_archive_not_loaded(make_client):
    client = make_client(FakeExecutor())
    for path in ("/api/database/account-1000000001", "/api/media/account-1000000001/test.jpg"):
        response = client.get(path)
        assert response.status_code == 503, path
        assert response.json()["detail"]["code"] == "archive_not_loaded"


def test_load_archive_reloads_state_without_restart(make_client, mini_data_dir):
    client = make_client(FakeExecutor(parsed_source=mini_data_dir))
    app = client.app
    before = app.state.app_state
    assert client.get("/api/stats").status_code == 503

    client.post("/api/pipeline/runs", headers=JSON, json={})
    _wait_finished(client)

    assert app.state.app_state is not before
    assert client.get("/api/pipeline/status").json()["archive"] == {"name": "tg_synthetic", "parsed_at": None}
    stats = client.get("/api/stats")
    assert stats.status_code == 200
    assert stats.json()["total_messages"] > 0
    assert client.get("/api/users").json()["total"] > 0


def test_second_run_replaces_loaded_archive(make_client, mini_data_dir, tmp_path):
    client = make_client(FakeExecutor(parsed_source=mini_data_dir))
    client.post("/api/pipeline/runs", headers=JSON, json={})
    _wait_finished(client)
    first_state = client.app.state.app_state

    shutil.rmtree(tmp_path / "runs" / "tg_synthetic")
    client.post("/api/pipeline/runs", headers=JSON, json={})
    _wait_finished(client)
    assert client.app.state.app_state is not first_state
    assert client.get("/api/stats").status_code == 200


def test_load_archive_fails_when_parse_produced_nothing(make_client):
    client = make_client(FakeExecutor(parsed_source=None))
    client.post("/api/pipeline/runs", headers=JSON, json={})
    run = _wait_finished(client)["run"]
    assert _stage_states(run)[-1] == ("load_archive", "failed")
    assert run["stages"][-1]["failure_reason"] == "Parsed data directory is missing"
    assert client.get("/api/stats").status_code == 503


def test_load_archive_fails_on_empty_parsed_dir(make_client, tmp_path):
    empty = tmp_path / "empty-parsed"
    empty.mkdir()
    client = make_client(FakeExecutor(parsed_source=empty))
    client.post("/api/pipeline/runs", headers=JSON, json={})
    run = _wait_finished(client)["run"]
    assert run["stages"][-1]["failure_reason"] == "Parsed data contains no accounts"
    assert client.get("/api/pipeline/status").json()["archive_loaded"] is False


# ── WebUI-first startup and unchanged loaded behavior ───────────────────────


def test_webui_first_with_missing_or_empty_dir(make_client, tmp_path):
    empty = tmp_path / "nothing-here"
    empty.mkdir()
    for data_dir in (None, tmp_path / "missing", empty):
        client = make_client(FakeExecutor(), data_dir=data_dir)
        assert client.get("/api/pipeline/status").json()["archive_loaded"] is False
        assert client.get("/api/stats").status_code == 503


def test_webui_first_with_existing_data_loads_it(make_client, mini_data_dir):
    client = make_client(FakeExecutor(), data_dir=mini_data_dir)
    assert client.get("/api/pipeline/status").json()["archive_loaded"] is True
    assert client.get("/api/stats").status_code == 200


def test_loaded_archive_behavior_unchanged(fastapi_client):
    assert fastapi_client.app.state.app_state.archive_loaded is True
    assert fastapi_client.get("/api/stats").status_code == 200
    status = fastapi_client.get("/api/pipeline/status").json()
    assert status == {
        "archive_loaded": True,
        "archive": {"name": "mini-parsed", "parsed_at": None},
        "run": None,
        "capture": STOPPED,
    }


def test_default_app_without_data_keeps_empty_success(monkeypatch):
    # create_app() without webui_first keeps the previous empty-state behavior.
    monkeypatch.delenv("TG_VIEWER_WEB_DIST", raising=False)
    with TestClient(create_app()) as client:
        assert client.get("/api/stats").status_code == 200


def test_cli_without_archive_starts_idle(monkeypatch):
    import api.__main__ as entry

    seen = {}
    monkeypatch.setattr("sys.argv", ["api"])
    monkeypatch.setattr(entry.uvicorn, "run", lambda app, **kw: seen.setdefault("app", app))
    entry.main()
    with TestClient(seen["app"]) as client:
        status = client.get("/api/pipeline/status").json()
        assert not status["archive_loaded"] and status["run"] is None


def test_cli_webui_first_starts_without_data_dir(monkeypatch, tmp_path):
    import api.__main__ as entry

    seen = {}
    monkeypatch.setattr("sys.argv", ["api", "--webui-first", "--backup-root", str(tmp_path)])
    monkeypatch.setattr(entry.uvicorn, "run", lambda app, **kw: seen.setdefault("app", app))
    entry.main()
    with TestClient(seen["app"]) as client:
        assert client.get("/api/pipeline/status").json()["archive_loaded"] is False


# ── collection settings ─────────────────────────────────────────────────────


def test_settings_default_false_and_no_file_written(make_client, tmp_path):
    path = tmp_path / "cfg" / "settings.json"
    client = make_client(FakeExecutor(), settings_path=path)
    assert client.get("/api/settings/collection").json() == {
        "local_change_capture": False,
        "telegram_account_sync": False,
    }
    assert not path.exists()


def test_settings_persist_across_app_instances(make_client, tmp_path):
    path = tmp_path / "cfg" / "settings.json"
    client = make_client(FakeExecutor(), settings_path=path)
    put = client.put("/api/settings/collection", json={"local_change_capture": True, "telegram_account_sync": False})
    assert put.status_code == 200
    assert json.loads(path.read_text()) == {"local_change_capture": True, "telegram_account_sync": False}

    fresh = make_client(FakeExecutor(), settings_path=path)
    assert fresh.get("/api/settings/collection").json() == {
        "local_change_capture": True,
        "telegram_account_sync": False,
    }


def test_settings_are_independent(make_client, tmp_path):
    client = make_client(FakeExecutor(), settings_path=tmp_path / "s.json")
    for local, sync in ((False, True), (True, False), (True, True), (False, False)):
        client.put("/api/settings/collection", json={"local_change_capture": local, "telegram_account_sync": sync})
        assert client.get("/api/settings/collection").json() == {
            "local_change_capture": local,
            "telegram_account_sync": sync,
        }


def test_settings_put_rejects_non_boolean(make_client, tmp_path):
    path = tmp_path / "s.json"
    client = make_client(FakeExecutor(), settings_path=path)
    bad = client.put("/api/settings/collection", json={"local_change_capture": "yes", "telegram_account_sync": False})
    assert bad.status_code == 422
    assert not path.exists()


@pytest.mark.parametrize(
    "content",
    ["{not json", "[]", '{"local_change_capture": "true", "telegram_account_sync": false}', '{"surprise": true}'],
)
def test_malformed_settings_file_is_explicit_error(make_client, tmp_path, content):
    path = tmp_path / "s.json"
    path.write_text(content)
    client = make_client(FakeExecutor(), settings_path=path)
    response = client.get("/api/settings/collection")
    assert response.status_code == 500
    assert response.json()["detail"]["code"] == "settings_invalid"
    assert path.read_text() == content


def test_telegram_sync_setting_starts_nothing(make_client, tmp_path, monkeypatch):
    import subprocess

    def forbidden(*args, **kwargs):
        raise AssertionError("telegram_account_sync must not start any process")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    executor = FakeExecutor()
    client = make_client(executor, settings_path=tmp_path / "s.json")
    response = client.put("/api/settings/collection", json={"local_change_capture": False, "telegram_account_sync": True})
    assert response.status_code == 200
    assert executor.calls == []
    status = client.get("/api/pipeline/status").json()
    assert status["run"] is None
    assert status["capture"]["state"] == "stopped"
