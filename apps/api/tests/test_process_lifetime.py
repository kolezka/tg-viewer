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
    marker = Path(os.environ["TGV_TEST_PIDS"])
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
    backup.write_text(f"#!{sys.executable}\nimport sys, pathlib\npathlib.Path(sys.argv[1]).mkdir(parents=True)\n")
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
    client = TestClient(app)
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
