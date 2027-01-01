"""Real child processes through the production process code.

Every command is injected: a fake `tool/` package in a tmp apps_dir stands in
for the decrypt/parse modules and the backup script, and the capture launcher
runs a sleeper instead of tool.tg_watcher. Nothing touches Telegram data, the
real tg-backup.sh or launchctl.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.capture import CaptureState, CaptureSupervisor, SubprocessCaptureLauncher, _PopenHandle
from api.pipeline import (
    PipelineRunner,
    RunContext,
    StageFailed,
    StageName,
    SubprocessStageExecutor,
)

from api.tests._procs import SLEEPER, kill_all
from api.tests._procs import read_pids as _read_pids
from api.tests._procs import wait_gone as _wait_gone

JSON = {"Content-Type": "application/json"}

# A stage module that starts a grandchild, records both pids, then sleeps.
# The grandchild proves the whole process group is stopped, not only the leader.
_SLEEP_WITH_GRANDCHILD = textwrap.dedent(
    """
    import os, subprocess, sys, time
    from pathlib import Path
    grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    import tempfile
    marker = Path(os.environ["TGV_TEST_PIDS"])
    scratch = tempfile.mkdtemp(prefix="tg-postbox-")
    marker.with_suffix(".scratch").write_text(scratch)
    tmp = marker.with_suffix(".tmp")
    tmp.write_text(f"{os.getpid()} {grandchild.pid}")
    os.replace(tmp, marker)
    time.sleep(60)
    """
)


@pytest.fixture
def reaper():
    """Kills anything a failing test left behind so no sleeper outlives the suite."""
    pids: list[int] = []
    yield pids
    kill_all(pids)


@pytest.fixture
def fake_apps(tmp_path, monkeypatch) -> Path:
    """apps_dir whose tool/ package holds harmless stand-ins for the stage commands."""
    apps = tmp_path / "apps"
    tool = apps / "tool"
    tool.mkdir(parents=True)
    (tool / "__init__.py").write_text("")
    (tool / "tg_appstore_decrypt.py").write_text(_SLEEP_WITH_GRANDCHILD)
    (tool / "postbox_parser.py").write_text("import sys\nsys.exit(3)\n")
    # Stand-in for the backup script (never the real tg-backup.sh): exits 0.
    backup = tool / "tg-backup.sh"
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    db = tmp_path / "Library/Application Support/Telegram/appstore/account-1/postbox/db/db_sqlite"
    db.parent.mkdir(parents=True)
    db.touch()
    backup.write_text(f"#!{sys.executable}\nimport sys, pathlib\n"
                      "(pathlib.Path(sys.argv[1]) / 'account-1').mkdir(parents=True)\n")
    backup.chmod(0o755)
    monkeypatch.setenv("TGV_TEST_PIDS", str(tmp_path / "pids"))
    return apps


def _context(tmp_path: Path) -> RunContext:
    backup = tmp_path / "backup" / "tg_x"
    backup.mkdir(parents=True)
    return RunContext(backup_root=tmp_path / "backup", backup_dir=backup)


# ── SubprocessStageExecutor ─────────────────────────────────────────────────


def test_stage_exiting_non_zero_raises_stage_failed(fake_apps, tmp_path):
    executor = SubprocessStageExecutor(apps_dir=fake_apps)
    with pytest.raises(StageFailed) as exc:
        executor.run(StageName.PARSE, _context(tmp_path))
    assert exc.value.reason == "Parse command exited with status 3"


def test_executor_timeout_stops_process_group(fake_apps, tmp_path, reaper):
    executor = SubprocessStageExecutor(apps_dir=fake_apps, timeout=1.0, terminate_timeout=2.0)
    with pytest.raises(StageFailed) as exc:
        executor.run(StageName.DECRYPT, _context(tmp_path))
    assert exc.value.reason == "Decrypt command timed out"
    pids = _read_pids(tmp_path / "pids")
    reaper.extend(pids)
    assert _wait_gone(pids) == []


def test_runner_shutdown_stops_running_stage(fake_apps, tmp_path, reaper):
    executor = SubprocessStageExecutor(apps_dir=fake_apps)
    runner = PipelineRunner(
        executor=executor,
        backup_root=tmp_path / "runs",
        archive_loader=lambda path, acct: pytest.fail("load must not run"),
        on_archive_loaded=lambda state: None,
    )
    runner.start()
    pids = _read_pids(tmp_path / "pids")
    reaper.extend(pids)

    runner.shutdown(timeout=10)

    assert _wait_gone(pids) == []
    run = runner.current()
    assert run.state.value == "failed"
    states = [(s.name.value, s.state.value) for s in run.stages]
    assert states == [("backup", "done"), ("decrypt", "failed"), ("parse", "skipped"), ("load_archive", "skipped")]
    assert run.stages[1].failure_reason == "Decrypt cancelled because the server is shutting down"
    assert not runner.is_running()


def test_runner_refuses_new_runs_after_shutdown(fake_apps, tmp_path):
    runner = PipelineRunner(
        executor=SubprocessStageExecutor(apps_dir=fake_apps),
        backup_root=tmp_path / "runs",
        archive_loader=lambda path, acct: None,
        on_archive_loaded=lambda state: None,
    )
    runner.shutdown(timeout=1)
    with pytest.raises(RuntimeError):
        runner.start()


def test_app_shutdown_stops_pipeline_child(fake_apps, tmp_path, reaper, monkeypatch):
    monkeypatch.delenv("TG_VIEWER_WEB_DIST", raising=False)
    app = create_app(
        None,
        webui_first=True,
        backup_root=tmp_path / "runs",
        stage_executor=SubprocessStageExecutor(apps_dir=fake_apps),
        settings_path=tmp_path / "cfg" / "settings.json",
    )
    client = TestClient(app, client=("127.0.0.1", 12345))
    client.__enter__()
    try:
        assert client.post("/api/pipeline/runs", headers=JSON, json={}).status_code == 202
        pids = _read_pids(tmp_path / "pids")
        reaper.extend(pids)
    finally:
        client.__exit__(None, None, None)

    assert _wait_gone(pids, timeout=3.0) == [], "pipeline stage outlived server shutdown"
    run = app.state.pipeline_runner.current()
    assert run.state.value == "failed"
    assert run.stages[1].failure_reason == "Decrypt cancelled because the server is shutting down"


# ── capture: _PopenHandle and SubprocessCaptureLauncher ─────────────────────


def test_popen_handle_stop_ends_real_child(reaper):
    proc = subprocess.Popen(SLEEPER, stdin=subprocess.DEVNULL)
    reaper.append(proc.pid)
    handle = _PopenHandle(proc)
    assert handle.poll() is None
    handle.stop(5.0)
    assert proc.poll() is not None
    assert _wait_gone([proc.pid]) == []


def test_popen_handle_kills_child_that_ignores_sigterm(reaper):
    stubborn = [
        sys.executable,
        "-c",
        "import signal, sys, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('ready', flush=True); time.sleep(60)",
    ]
    proc = subprocess.Popen(stubborn, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, text=True)
    reaper.append(proc.pid)
    assert proc.stdout.readline().strip() == "ready"
    _PopenHandle(proc).stop(0.5)
    assert proc.poll() == -signal.SIGKILL


class _SleeperLauncher(SubprocessCaptureLauncher):
    """Real launcher code path with the watcher command swapped for a sleeper."""

    def watcher_command(self) -> list[str]:
        return list(SLEEPER)

    def launchd_running(self) -> bool:
        return False


def _real_launcher(tmp_path) -> _SleeperLauncher:
    # Safety: without the injection seam start() would build the real watcher command.
    assert "watcher_command" in vars(SubprocessCaptureLauncher), "launcher has no command seam; refusing to start"
    return _SleeperLauncher(tmp_path / "vault")


def test_supervisor_stop_ends_real_capture_process(tmp_path, reaper):
    launcher = _real_launcher(tmp_path)
    sup = CaptureSupervisor(launcher, startup_grace=0.2, poll_interval=0.02, stop_timeout=5.0)
    sup.start()
    assert sup.wait_settled().state is CaptureState.RUNNING
    pid = sup._handle.proc.pid
    reaper.append(pid)
    assert sup.stop().state is CaptureState.STOPPED
    assert _wait_gone([pid]) == []


def test_app_shutdown_ends_real_capture_process(tmp_path, reaper, monkeypatch):
    monkeypatch.delenv("TG_VIEWER_WEB_DIST", raising=False)
    app = create_app(
        None,
        webui_first=True,
        backup_root=tmp_path / "runs",
        settings_path=tmp_path / "cfg" / "settings.json",
        capture_launcher=_real_launcher(tmp_path),
    )
    app.state.capture_supervisor.startup_grace = 0.2
    app.state.capture_supervisor.poll_interval = 0.02
    with TestClient(app) as client:
        put = client.put("/api/settings/collection", headers=JSON, json={"local_change_capture": True, "telegram_account_sync": False})
        assert put.status_code == 200
        assert app.state.capture_supervisor.wait_settled().state is CaptureState.RUNNING
        pid = app.state.capture_supervisor._handle.proc.pid
        reaper.append(pid)
    assert _wait_gone([pid]) == []


def test_real_capture_process_exit_is_reported(tmp_path, reaper):
    class _Exiting(_SleeperLauncher):
        def watcher_command(self):
            return [sys.executable, "-c", "import sys, time; time.sleep(0.3); sys.exit(4)"]

    _real_launcher(tmp_path)  # same safety guard
    sup = CaptureSupervisor(_Exiting(tmp_path / "vault"), startup_grace=0.05, poll_interval=0.02)
    sup.start()
    reaper.append(sup._handle.proc.pid)
    deadline = time.monotonic() + 10
    while sup.status().state is not CaptureState.FAILED and time.monotonic() < deadline:
        time.sleep(0.02)
    status = sup.status()
    assert status.state is CaptureState.FAILED
    assert status.failure_reason == "Capture process exited unexpectedly (status 4)"


def test_default_watcher_command_is_the_real_watcher(tmp_path):
    # Built only, never started: the seam must not change what production runs.
    cmd = SubprocessCaptureLauncher(tmp_path / "vault", python="/py").watcher_command()
    assert cmd == ["/py", "-m", "tool.tg_watcher", "--vault", str((tmp_path / "vault").resolve())]


def test_user_stop_terminates_process_group_and_allows_next_run(fake_apps, tmp_path, reaper):
    app = create_app(webui_first=True, backup_root=tmp_path / "runs", stage_executor=SubprocessStageExecutor(fake_apps))
    with TestClient(app, client=("127.0.0.1", 12345)) as client:
        for _ in range(2):
            marker = tmp_path / "pids"
            marker.unlink(missing_ok=True)
            run_id = client.post("/api/pipeline/runs", json={}).json()["id"]
            pids = _read_pids(marker)
            reaper.extend(pids)
            assert client.post(f"/api/pipeline/runs/{run_id}/cancel", json={}).status_code == 202
            assert app.state.pipeline_runner.wait(10)
            assert not _wait_gone(pids)
            assert not Path(marker.with_suffix(".scratch").read_text()).exists()
            run = client.get("/api/pipeline/status").json()["run"]
            assert run["state"] == "cancelled"
            assert [s["state"] for s in run["stages"]] == ["done", "cancelled", "skipped", "skipped"]
