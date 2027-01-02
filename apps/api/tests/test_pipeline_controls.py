"""Local pipeline control, with isolated account folders and synthetic databases."""
import json
import os
import shutil
import sys
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api.__main__ as cli
import api.app as app_module
from api.app import create_app
from api.pipeline import StageName
from .test_pipeline_api import FakeExecutor, _wait_finished
from .test_tempkey_v2 import DEVICE_KEY, keychain_tool, make_v2_backup

LOCAL = ("127.0.0.1", 12345)
ACCOUNTS = "/api/pipeline/accounts"
RUNS = "/api/pipeline/runs"
STATUS = "/api/pipeline/status"
LARGE = "18446744073709551615"
SOURCE = "Library/Group Containers/6N38VWS5BX.ru.keepcoder.Telegram/appstore"


@pytest.fixture
def folders(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    root = tmp_path / SOURCE
    for key in ("1", "2", LARGE, "not-an-id"):
        db = root / f"account-{key}/postbox/db/db_sqlite"
        db.parent.mkdir(parents=True)
        db.touch()
    (root / "account-3").symlink_to(root / "account-2", target_is_directory=True)
    (root / "account-4").mkdir()
    (root / "accounts-shared-data").write_text(json.dumps({"accounts": [
        {"id": -1, "peerName": "Example", "phone": "private"}, {"id": 4, "peerName": "missing"},
    ]}))
    return root


def test_discover_only_available_local_databases(folders):
    app = create_app(webui_first=True, stage_executor=FakeExecutor())
    with TestClient(app, client=LOCAL) as client:
        response = client.get(ACCOUNTS)
        assert response.status_code == 200
        assert response.json() == [{"id": "1", "name": None}, {"id": LARGE, "name": "Example"},
                                   {"id": "2", "name": None}]
        assert response.headers["cache-control"] == "no-store"
        (folders / "accounts-shared-data").write_text("{")
        assert client.get(ACCOUNTS).json()[1]["name"] is None
        assert client.get(STATUS).json()["run"] is None
    with TestClient(create_app(webui_first=True, stage_executor=FakeExecutor()), client=("192.0.2.1", 4000)) as remote:
        assert remote.get(ACCOUNTS).status_code == 403
        assert remote.post(RUNS, json={}).status_code == 403
        assert remote.post(RUNS, json={"accounts": ["1"]}).status_code == 403
        assert remote.post(RUNS + "/old/cancel", json={}).status_code == 403


@pytest.mark.parametrize("body", [
    {"accounts": []}, {"accounts": None}, {"accounts": [1]}, {"accounts": ["1", "1"]},
    {"accounts": ["1", "3"]}, {"accounts": ["2", "private"]}, {"accounts": ["../private"]},
    {"accounts": ["not-an-id"]}, {"account": "private"}, {"accounts": ["1"], "source": "private"},
])
def test_invalid_selection_never_becomes_all(folders, tmp_path, body):
    executor = FakeExecutor()
    with TestClient(create_app(webui_first=True, stage_executor=executor, backup_root=tmp_path), client=LOCAL) as client:
        response = client.post(RUNS, json=body)
        assert response.status_code == 422
        assert "private" not in response.text
        assert client.get(RUNS).json()["runs"] == []
        assert not executor.calls


def test_scope_and_disappearing_selection_are_checked_again(folders, tmp_path):
    app = create_app(webui_first=True, account="account-1", stage_executor=FakeExecutor(), backup_root=tmp_path)
    with TestClient(app, client=LOCAL) as client:
        assert client.get(ACCOUNTS).json() == [{"id": "1", "name": None}]
        assert client.post(RUNS, json={"accounts": ["2"]}).status_code == 422
        (folders / "account-1/postbox/db/db_sqlite").unlink()
        assert client.post(RUNS, json={"accounts": ["1"]}).status_code == 422
        assert client.get(RUNS).json()["runs"] == []


def test_cli_serves_before_reading_existing_archive(monkeypatch, mini_data_dir):
    entered, release = threading.Event(), threading.Event()
    load = app_module.load_telegram_data

    def blocked(*args, **kwargs):
        entered.set()
        release.wait(5)
        return load(*args, **kwargs)

    def serve(app, **kwargs):
        with TestClient(app, client=LOCAL) as client:
            try:
                assert entered.wait(2)
                status = client.get(STATUS).json()
                assert status["archive_loaded"] is False
                assert [s["name"] for s in status["run"]["stages"]] == ["load_archive"]
                assert client.get("/api/settings/collection").status_code == 200
                assert client.post(RUNS, json={}).status_code == 409
            finally:
                release.set()
            assert _wait_finished(client)["archive_loaded"] is True
            assert client.get("/api/stats").json()["total_messages"] > 0

    monkeypatch.setattr(app_module, "load_telegram_data", blocked)
    monkeypatch.setattr(cli.uvicorn, "run", serve)
    monkeypatch.setattr(sys, "argv", ["api", str(mini_data_dir)])
    cli.main()


def test_auto_run_serves_before_backup_finishes(tmp_path, mini_data_dir):
    executor = FakeExecutor(mini_data_dir)
    gate = executor.block(StageName.BACKUP)
    app = create_app(run_pipeline=True, stage_executor=executor, backup_root=tmp_path)
    with TestClient(app, client=LOCAL) as client:
        try:
            assert executor.entered[StageName.BACKUP].wait(3)
            assert client.get(STATUS).json()["run"]["stages"][0]["state"] == "running"
            assert client.get("/api/settings/collection").status_code == 200
            assert client.get("/api/stats").status_code == 503
        finally:
            gate.set()
        assert _wait_finished(client)["archive_loaded"]
        assert executor.calls.count(StageName.BACKUP) == 1


@pytest.mark.parametrize("bad", ["extra", "missing", "invalid", "loader_exit"])
def test_failed_load_keeps_previous_view(folders, tmp_path, mini_data_dir, bad):
    parsed = tmp_path / "parsed"
    shutil.copytree(mini_data_dir, parsed)
    (parsed / "account-1000000001").rename(parsed / "account-1")
    if bad == "extra":
        shutil.copytree(parsed / "account-1", parsed / "account-2")
    if bad == "invalid":
        (parsed / "account-1/messages.json").write_text("{private")
    app = create_app(mini_data_dir, stage_executor=FakeExecutor(parsed), backup_root=tmp_path)
    with TestClient(app, client=LOCAL) as client:
        before = client.get("/api/stats").json()
        selection = ["1", "2"] if bad == "missing" else ["1"]
        if bad == "loader_exit":
            def exit_loader(*args):
                raise SystemExit("private")
            app.state.pipeline_runner.archive_loader = exit_loader
        assert client.post(RUNS, json={"accounts": selection}).status_code == 202
        run = _wait_finished(client)["run"]
        assert run["state"] == "failed"
        assert run["stages"][-1]["state"] == "failed"
        assert "private" not in json.dumps(run)
        assert client.get("/api/stats").json() == before


def test_cancel_during_load_and_retry_ignores_stale_stop(tmp_path, mini_data_dir):
    executor = FakeExecutor(mini_data_dir)
    app = create_app(mini_data_dir, stage_executor=executor, backup_root=tmp_path)
    runner = app.state.pipeline_runner
    load = runner.archive_loader
    entered, release = threading.Event(), threading.Event()

    def blocked(*args):
        state = load(*args)
        entered.set()
        assert release.wait(5)
        return state

    runner.archive_loader = blocked
    with TestClient(app, client=LOCAL) as client:
        previous = app.state.app_state
        first = client.post(RUNS, json={}).json()["id"]
        cancel = f"{RUNS}/{first}/cancel"
        try:
            assert entered.wait(3)
            assert client.get("/api/stats").status_code == 200
            assert client.post(cancel, headers={"Origin": "http://example.org"}, json={}).status_code == 403
            assert client.post(cancel, content="x").status_code == 415
            assert client.post(cancel, json={}).status_code == 202
            assert client.get(STATUS).json()["run"]["cancel_requested"]
            assert client.post(RUNS, json={}).status_code == 409
        finally:
            release.set()
        assert _wait_finished(client)["run"]["state"] == "cancelled"
        assert app.state.app_state is previous
        runner.backup_root = tmp_path / "retry"
        executor.entered[StageName.DECRYPT].clear()
        gate = executor.block(StageName.DECRYPT)
        try:
            assert client.post(RUNS, json={}).status_code == 202
            assert executor.entered[StageName.DECRYPT].wait(3)
            assert client.post(cancel, json={}).status_code == 409
        finally:
            gate.set()
        assert _wait_finished(client)["run"]["state"] == "succeeded"
        assert app.state.app_state is not previous


def test_real_stages_copy_and_load_only_selected_accounts(tmp_path, monkeypatch):
    # All subprocess inputs live under tmp_path, including the Keychain stand-in.
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TG_SECURITY_TOOL", keychain_tool(tmp_path, f"echo {DEVICE_KEY.hex()}\n"))
    probe = tmp_path / "pgrep"
    probe.write_text("#!/bin/sh\nexit 1\n")
    probe.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:{Path(sys.executable).parent}:{os.environ['PATH']}")
    source = tmp_path / SOURCE
    source.parent.mkdir(parents=True)
    make_v2_backup(tmp_path).rename(source)
    for key in ("2", LARGE):
        shutil.copytree(source / "account-1", source / f"account-{key}")
    app = create_app(webui_first=True, backup_root=tmp_path / "runs")
    with TestClient(app, client=LOCAL) as client:
        for selected in (["1", LARGE], ["2"], ["1"]):
            assert client.post(RUNS, json={"accounts": selected}).status_code == 202
            status = _wait_finished(client, timeout=30)
            assert status["run"]["state"] == "succeeded", status
            assert LARGE not in client.get(RUNS).text
            expected = {f"account-{key}" for key in selected}
            assert set(client.get("/api/stats").json()["databases"]) == expected
            backup = app.state.app_state.backup_dir
            assert {p.name for p in backup.glob("account-*")} == expected
            for report in ("decrypted_data/decrypt_summary.json", "parsed_data/summary.json"):
                assert set(json.loads((backup / report).read_bytes())["accounts"]) == set(selected)
            if LARGE in selected:
                # The synthetic DB has only an FTS row. Seed one prior parsed message.
                first = app.state.app_state.export_dir
                (first / "account-1/messages.json").write_text('[{"peer_id": 1, "message_id": 1, "timestamp": 1}]')
        history = app.state.app_state.export_dir / "account-1/ghosts_history.json"
        assert history.exists(), "alternating account selection lost the earlier account-1 baseline"
        previous = Path(json.loads(history.read_bytes())["previous_snapshot"])
        assert previous == first
        # Per-account failures can be reported by the tool even with exit code 0.
        (source / "account-1/postbox/db/db_sqlite").write_bytes(b"not a database")
        assert client.post(RUNS, json={"accounts": ["1", "2"]}).status_code == 202
        status = _wait_finished(client, timeout=30)
        assert status["run"]["stages"][1]["state"] == "failed"
        assert app.state.app_state.backup_dir == backup
        assert set(client.get("/api/stats").json()["databases"]) == {"account-1"}


def test_legacy_empty_body_but_never_null(folders, tmp_path, mini_data_dir):
    app = create_app(webui_first=True, stage_executor=FakeExecutor(mini_data_dir), backup_root=tmp_path)
    headers = {"Content-Type": "application/json"}
    with TestClient(app, client=LOCAL) as client:
        assert client.post(RUNS, headers=headers, content="null").status_code == 422
        assert client.get(RUNS).json()["runs"] == []
        assert client.post(RUNS, headers=headers).status_code == 202
        assert _wait_finished(client)["run"]["state"] == "succeeded"


def test_same_machine_explicit_bind_uses_socket_not_host(folders, tmp_path, mini_data_dir):
    executor = FakeExecutor(mini_data_dir)
    gate = executor.block(StageName.BACKUP)
    bind = "192.0.2.5"
    app = create_app(webui_first=True, stage_executor=executor, backup_root=tmp_path, allowed_hosts=[bind])

    async def bound(scope, receive, send):
        if scope["type"] == "http":
            scope["server"] = (bind, 5000)
        await app(scope, receive, send)

    with TestClient(bound, client=(bind, 31415), base_url=f"http://{bind}:5000") as client:
        assert client.get(ACCOUNTS).status_code == 200
        try:
            started = client.post(RUNS, json={"accounts": ["1"]})
            assert started.status_code == 202
            assert client.post(f"{RUNS}/{started.json()['id']}/cancel", json={}).status_code == 202
        finally:
            gate.set()
    remote = TestClient(bound, client=("192.0.2.6", 31415), base_url=f"http://{bind}:5000")
    assert remote.get(ACCOUNTS).status_code == 403
    assert remote.post(RUNS, json={}).status_code == 403
    remote.close()


def test_background_load_reports_missing_account_without_identity(mini_data_dir):
    app = create_app(mini_data_dir, background_load=True, account="99999", stage_executor=FakeExecutor())
    with TestClient(app, client=LOCAL) as client:
        run = _wait_finished(client)["run"]
        assert run["state"] == "failed"
        assert "account was not found" in run["stages"][0]["failure_reason"]
        assert "99999" not in run["stages"][0]["failure_reason"]


def test_failed_startup_shuts_down_worker(tmp_path, monkeypatch):
    app = create_app(run_pipeline=True, stage_executor=FakeExecutor(fail=StageName.BACKUP),
                     backup_root=tmp_path, restore_capture=True)
    runner = app.state.pipeline_runner
    def fail():
        raise RuntimeError("restore failed")
    monkeypatch.setattr(app.state.settings_store, "load", fail)
    with pytest.raises(RuntimeError, match="restore failed"), TestClient(app, client=LOCAL):
        pytest.fail("startup must fail")
    assert runner.wait(2)
    with pytest.raises(RuntimeError, match="shutting down"):
        runner.start()


def test_unscoped_run_cannot_publish_a_missing_database(tmp_path, monkeypatch, mini_data_dir):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("TG_SECURITY_TOOL", keychain_tool(tmp_path, f"echo {DEVICE_KEY.hex()}\n"))
    probe = tmp_path / "pgrep"
    probe.write_text("#!/bin/sh\nexit 1\n")
    probe.chmod(0o700)
    source = tmp_path / SOURCE
    source.parent.mkdir(parents=True)
    make_v2_backup(tmp_path).rename(source)
    shutil.copytree(source / "account-1", source / "account-2")
    rsync = tmp_path / "rsync"
    rsync.write_text(f'#!/bin/bash\ncase "$*" in *account-2/postbox/db*) exit 0;; esac\n'
                     f'exec "{shutil.which("rsync")}" "$@"\n')
    rsync.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tmp_path}:{Path(sys.executable).parent}:{os.environ['PATH']}")
    app = create_app(mini_data_dir, backup_root=tmp_path / "runs")
    with TestClient(app, client=LOCAL) as client:
        previous = app.state.app_state
        assert client.post(RUNS, json={}).status_code == 202
        status = _wait_finished(client, timeout=30)
        assert status["run"]["state"] == "failed"
        assert app.state.app_state is previous
        rsync.unlink()
        assert client.post(RUNS, json={}).status_code == 202
        assert _wait_finished(client, timeout=30)["run"]["state"] == "succeeded"
        assert set(client.get("/api/stats").json()["databases"]) == {"account-1", "account-2"}


@pytest.mark.parametrize(('body', 'code'), [({'accounts': ['1']}, 23), ({}, 24)])
def test_partial_media_cannot_replace_the_loaded_snapshot(tmp_path, monkeypatch, body, code):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('TG_SECURITY_TOOL', keychain_tool(tmp_path, f'echo {DEVICE_KEY.hex()}\n'))
    probe = tmp_path / 'pgrep'
    probe.write_text('#!/bin/sh\nexit 1\n')
    probe.chmod(0o700)
    source = tmp_path / SOURCE
    source.parent.mkdir(parents=True)
    make_v2_backup(tmp_path).rename(source)
    media = source / 'account-1/postbox/media'
    media.mkdir()
    (media / 'first.jpg').write_bytes(b'\xff\xd8\xffsynthetic sample')
    original = shutil.which('rsync')
    monkeypatch.setenv('PATH', f"{tmp_path}:{Path(sys.executable).parent}:{os.environ['PATH']}")
    root = tmp_path / 'runs'
    app = create_app(webui_first=True, backup_root=root)
    with TestClient(app, client=LOCAL) as client:
        def run():
            assert client.post(RUNS, json=body).status_code == 202
            return _wait_finished(client, timeout=30)['run']

        assert run()['state'] == 'succeeded'
        previous = app.state.app_state
        url = '/api/media/account-1/first.jpg'
        assert client.get(url).content == (media / 'first.jpg').read_bytes()
        (media / 'second.jpg').write_bytes(b'\xff\xd8\xffsecond sample')
        shim = tmp_path / 'rsync'
        shim.write_text('#!/bin/bash\nset -e\ncase "$*" in *account-1/postbox/media/*)\n'
                        f'  "{original}" --exclude=first.jpg "$@"\n  exit {code};;\nesac\n'
                        f'exec "{original}" "$@"\n')
        shim.chmod(0o700)
        failed = run()
        assert list(root.rglob('second.jpg')), 'the media transfer must actually start'
        assert (failed['state'], app.state.app_state is previous, client.get(url).status_code) == ('failed', True, 200)
        assert [s['state'] for s in failed['stages']] == ['failed', 'skipped', 'skipped', 'skipped']
        assert list(root.rglob('snapshot-manifest.json')) == [previous.backup_dir / 'snapshot-manifest.json']
        shim.unlink()
        assert run()['state'] == 'succeeded'
        assert {m['filename'] for m in client.get('/api/media').json()['media']} == {'first.jpg', 'second.jpg'}
