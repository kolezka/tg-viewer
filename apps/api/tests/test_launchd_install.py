"""Tests for apps/tool/launchd_install.py."""
import pytest
from pathlib import Path
from shlex import quote

from tool import launchd_install


def test_render_info_plist_contains_required_keys():
    out = launchd_install.render_info_plist("dev.test.x", "Test X")
    assert "<key>CFBundleIdentifier</key><string>dev.test.x</string>" in out
    assert "<key>CFBundleExecutable</key><string>launcher</string>" in out
    assert "<key>CFBundleName</key><string>Test X</string>" in out
    assert "<key>CFBundleDisplayName</key><string>Test X</string>" in out
    assert "<key>LSBackgroundOnly</key><true/>" in out
    assert "<key>LSUIElement</key><true/>" in out
    assert out.startswith('<?xml version="1.0"')


def test_render_launcher_script_quotes_args_and_appends_dollar_at():
    out = launchd_install.render_launcher_script(
        "/usr/bin/python3", ["-m", "tool.x", "--flag", "value"]
    )
    lines = out.splitlines()
    assert lines[0] == "#!/bin/bash"
    # shlex.quote leaves shell-safe tokens unquoted.
    assert lines[1] == "exec /usr/bin/python3 \\"
    assert "    -m \\" in lines
    assert "    tool.x \\" in lines
    assert "    --flag \\" in lines
    assert "    value \\" in lines
    assert '    "$@"' in lines


def test_render_launcher_script_quotes_unsafe_values():
    """A path containing an apostrophe must be shell-safely quoted, not
    naively wrapped in single quotes (which would break/inject)."""
    import subprocess

    out = launchd_install.render_launcher_script(
        "/weird path/python", ["-m", "tool.x", "--dest", "/repo's dir/x"]
    )
    # Must be syntactically valid bash despite the embedded apostrophe.
    r = subprocess.run(["bash", "-n"], input=out, text=True, capture_output=True)
    assert r.returncode == 0, r.stderr


def test_render_launcher_script_is_byte_stable():
    """TCC remembers consent against the bundle's CDHash, which depends on
    byte-stable launcher contents. Two calls with identical args must
    produce identical bytes."""
    a = launchd_install.render_launcher_script("/p", ["-m", "tool.x"])
    b = launchd_install.render_launcher_script("/p", ["-m", "tool.x"])
    assert a == b


def test_render_launchagent_plist_includes_label_paths_and_keepalive(tmp_path):
    launcher = tmp_path / "App.app" / "Contents" / "MacOS" / "launcher"
    log_file = tmp_path / "x.log"
    out = launchd_install.render_launchagent_plist(
        label="com.test.x",
        launcher_path=launcher,
        working_dir=tmp_path / "apps",
        log_file=log_file,
    )
    assert "<key>Label</key><string>com.test.x</string>" in out
    assert f"<string>{launcher}</string>" in out
    assert f"<string>{tmp_path / 'apps'}</string>" in out
    assert f"<key>StandardOutPath</key><string>{log_file}</string>" in out
    assert f"<key>StandardErrorPath</key><string>{log_file}</string>" in out
    assert "<key>KeepAlive</key><true/>" in out
    assert "<key>RunAtLoad</key><true/>" in out
    assert "<key>ThrottleInterval</key><integer>10</integer>" in out


from unittest.mock import patch, MagicMock


def test_build_app_bundle_creates_layout_and_signs(tmp_path):
    app = tmp_path / "Test.app"
    with patch.object(launchd_install.subprocess, "run") as run:
        run.return_value = MagicMock(returncode=0)
        launchd_install.build_app_bundle(
            app_path=app,
            bundle_id="dev.test.x",
            display_name="Test",
            python_path=Path("/usr/bin/python3"),
            exec_args=["-m", "tool.x"],
        )

    info_plist = app / "Contents" / "Info.plist"
    launcher = app / "Contents" / "MacOS" / "launcher"
    assert info_plist.exists()
    assert "dev.test.x" in info_plist.read_text()
    assert launcher.exists()
    assert launcher.stat().st_mode & 0o111  # executable bit set
    assert "tool.x" in launcher.read_text()
    run.assert_called_once_with(
        ["codesign", "--force", "--deep", "--sign", "-", str(app)],
        check=True,
    )


def test_build_app_bundle_is_reproducible(tmp_path):
    """Same inputs → identical launcher bytes (load-bearing for TCC consent)."""
    app = tmp_path / "Test.app"
    with patch.object(launchd_install.subprocess, "run"):
        launchd_install.build_app_bundle(
            app, "dev.test.x", "Test", Path("/p/python3"), ["-m", "tool.x"]
        )
        first = (app / "Contents" / "MacOS" / "launcher").read_bytes()
        launchd_install.build_app_bundle(
            app, "dev.test.x", "Test", Path("/p/python3"), ["-m", "tool.x"]
        )
        second = (app / "Contents" / "MacOS" / "launcher").read_bytes()
    assert first == second


def test_install_builds_bundles_writes_plists_and_calls_launchctl(
    tmp_path, monkeypatch
):
    repo = tmp_path / "repo"
    (repo / ".venv" / "bin").mkdir(parents=True)
    (repo / ".venv" / "bin" / "python3").touch()

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))

    with patch.object(launchd_install.subprocess, "run") as run:
        run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        launchd_install.install(repo)

    daemon_plist = fake_home / "Library" / "LaunchAgents" / "com.tg-viewer.daemon.plist"
    watcher_plist = (
        fake_home / "Library" / "LaunchAgents" / "com.tg-viewer.watcher.plist"
    )
    assert daemon_plist.exists()
    assert watcher_plist.exists()
    assert "com.tg-viewer.daemon" in daemon_plist.read_text()
    assert "com.tg-viewer.watcher" in watcher_plist.read_text()

    daemon_app = repo / "apps" / "launchd-bundles" / "TG Capture Daemon.app"
    watcher_app = repo / "apps" / "launchd-bundles" / "TG Capture Watcher.app"
    assert (daemon_app / "Contents" / "Info.plist").exists()
    assert (watcher_app / "Contents" / "Info.plist").exists()

    bootstrap_calls = [
        c for c in run.call_args_list if c.args[0][:2] == ["launchctl", "bootstrap"]
    ]
    assert len(bootstrap_calls) == 2
    # bootout fires before bootstrap so reinstall is idempotent (otherwise
    # bootstrap returns EIO when the label is already loaded).
    bootout_calls = [
        c for c in run.call_args_list if c.args[0][:2] == ["launchctl", "bootout"]
    ]
    assert len(bootout_calls) == 2


def test_install_warns_when_bootstrap_and_load_both_fail(
    tmp_path, monkeypatch, capsys
):
    repo = tmp_path / "repo"
    (repo / ".venv" / "bin").mkdir(parents=True)
    (repo / ".venv" / "bin" / "python3").touch()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))

    def fake_run(cmd, **kwargs):
        if cmd[0] == "codesign":
            return MagicMock(returncode=0, stdout="", stderr="")
        if cmd[:2] == ["launchctl", "bootout"]:
            return MagicMock(returncode=0, stdout="", stderr="")
        if cmd[:2] == ["launchctl", "bootstrap"]:
            return MagicMock(returncode=5, stdout="", stderr="Input/output error")
        if cmd[:2] == ["launchctl", "load"]:
            return MagicMock(returncode=5, stdout="", stderr="load failed")
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch.object(launchd_install.subprocess, "run", side_effect=fake_run):
        with pytest.raises(SystemExit) as ei:
            launchd_install.install(repo)
    assert ei.value.code != 0

    err = capsys.readouterr().err
    assert err.count("Warning: failed to load") == 2
    assert "Input/output error" in err


def test_install_exits_when_venv_missing(tmp_path, capsys):
    repo = tmp_path / "repo"
    repo.mkdir()
    with patch.object(launchd_install.subprocess, "run"):
        with pytest.raises(SystemExit) as ei:
            launchd_install.install(repo)
    assert ei.value.code != 0
    assert ".venv missing" in capsys.readouterr().err


def test_uninstall_removes_plists_and_calls_bootout(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    launch_agents = fake_home / "Library" / "LaunchAgents"
    launch_agents.mkdir(parents=True)
    daemon_plist = launch_agents / "com.tg-viewer.daemon.plist"
    watcher_plist = launch_agents / "com.tg-viewer.watcher.plist"
    daemon_plist.write_text("<plist/>")
    watcher_plist.write_text("<plist/>")

    monkeypatch.setenv("HOME", str(fake_home))

    with patch.object(launchd_install.subprocess, "run") as run:
        run.return_value = MagicMock(returncode=0)
        launchd_install.uninstall()

    assert not daemon_plist.exists()
    assert not watcher_plist.exists()

    bootout_calls = [
        c for c in run.call_args_list if c.args[0][:2] == ["launchctl", "bootout"]
    ]
    assert len(bootout_calls) == 3
    pkill_calls = [c for c in run.call_args_list if c.args[0][0] == "pkill"]
    assert len(pkill_calls) == 3


def test_uninstall_is_idempotent_when_plists_already_gone(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    (fake_home / "Library" / "LaunchAgents").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(fake_home))
    with patch.object(launchd_install.subprocess, "run") as run:
        run.return_value = MagicMock(returncode=1)  # bootout fails (not loaded)
        launchd_install.uninstall()  # must not raise


def test_status_prints_per_label_and_filters_launchctl_output(capsys):
    fake_output = (
        "    state = running\n"
        "    pid = 12345\n"
        "    path = /Users/x/Library/...\n"
        "    program = /Users/x/.../launcher\n"  # filtered out
        "    last exit code = 0\n"
    )
    with patch.object(launchd_install.subprocess, "run") as run:
        run.return_value = MagicMock(returncode=0, stdout=fake_output, stderr="")
        launchd_install.status()

    out = capsys.readouterr().out
    assert "── com.tg-viewer.daemon ──" in out
    assert "── com.tg-viewer.watcher ──" in out
    assert "state = running" in out
    assert "pid = 12345" in out
    assert "last exit code = 0" in out
    assert "program = /Users/x/.../launcher" not in out  # not in keyword filter


def test_status_reports_not_loaded_when_launchctl_fails(capsys):
    with patch.object(launchd_install.subprocess, "run") as run:
        run.return_value = MagicMock(returncode=1, stdout="", stderr="not found")
        launchd_install.status()
    out = capsys.readouterr().out
    assert out.count("  not loaded") == 3


import subprocess as _sp
import sys as _sys


def test_module_help_lists_three_subcommands():
    """Sanity: `python -m tool.launchd_install --help` lists install/uninstall/status."""
    result = _sp.run(
        [_sys.executable, "-m", "tool.launchd_install", "--help"],
        capture_output=True,
        text=True,
        cwd=str(Path(__file__).resolve().parents[2]),  # repo/apps
    )
    assert result.returncode == 0, result.stderr
    assert "install" in result.stdout
    assert "uninstall" in result.stdout
    assert "status" in result.stdout


def test_main_dispatches_to_install(monkeypatch):
    called = {}
    monkeypatch.setattr(launchd_install, "install", lambda repo, daemon_args=None: called.setdefault("repo", repo))
    monkeypatch.setattr(_sys, "argv", ["tool.launchd_install", "install"])
    launchd_install.main()
    assert "repo" in called


def test_main_dispatches_to_uninstall(monkeypatch):
    called = {"v": False}
    monkeypatch.setattr(launchd_install, "uninstall", lambda: called.__setitem__("v", True))
    monkeypatch.setattr(_sys, "argv", ["tool.launchd_install", "uninstall"])
    launchd_install.main()
    assert called["v"]


def test_main_dispatches_to_status(monkeypatch):
    called = {"v": False}
    monkeypatch.setattr(launchd_install, "status", lambda: called.__setitem__("v", True))
    monkeypatch.setattr(_sys, "argv", ["tool.launchd_install", "status"])
    launchd_install.main()
    assert called["v"]


def test_install_adds_inbox_agent(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / ".venv" / "bin").mkdir(parents=True)
    (repo / ".venv" / "bin" / "python3").touch()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    with patch.object(launchd_install.subprocess, "run") as run:
        run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        launchd_install.install_inbox(repo)
    plist = fake_home / "Library" / "LaunchAgents" / "com.tg-viewer.inbox.plist"
    text = plist.read_text()
    assert "<string>com.tg-viewer.inbox</string>" in text
    assert "<key>KeepAlive</key><true/>" in text and "<key>RunAtLoad</key><true/>" in text
    assert "tg-viewer-inbox.log" in text
    launcher = repo / "apps" / "launchd-bundles" / "TG Capture Inbox.app" / "Contents" / "MacOS" / "launcher"
    body = launcher.read_text()
    assert "tool.tg_inbox" in body and "--inbox" in body and str(repo / "dm_inbox") in body
    info = (launcher.parents[1] / "Info.plist").read_text()
    assert "dev.tg-viewer.inbox" in info


def test_uninstall_stops_inbox(tmp_path, monkeypatch):
    fake_home = tmp_path / "home"
    agents = fake_home / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    (agents / "com.tg-viewer.inbox.plist").write_text("<plist/>")
    monkeypatch.setenv("HOME", str(fake_home))
    with patch.object(launchd_install.subprocess, "run") as run:
        run.return_value = MagicMock(returncode=0)
        launchd_install.uninstall()
    assert not (agents / "com.tg-viewer.inbox.plist").exists()
    assert any(c.args[0] == ["pkill", "-9", "-f", "tool.tg_inbox"] for c in run.call_args_list)


def test_install_leaves_inbox_for_explicit_opt_in(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / ".venv" / "bin").mkdir(parents=True)
    (repo / ".venv" / "bin" / "python3").touch()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    with patch.object(launchd_install.subprocess, "run") as run:
        run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        launchd_install.install(repo)
    assert not (fake_home / "Library" / "LaunchAgents" / "com.tg-viewer.inbox.plist").exists()
    assert not any("com.tg-viewer.inbox" in " ".join(map(str, c.args[0])) for c in run.call_args_list)


def test_install_inbox_fails_loud_when_not_loaded(tmp_path, monkeypatch, capsys):
    repo = tmp_path / "repo"
    (repo / ".venv" / "bin").mkdir(parents=True)
    (repo / ".venv" / "bin" / "python3").touch()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))

    def fake_run(cmd, **kwargs):
        if cmd[:2] in (["launchctl", "bootstrap"], ["launchctl", "load"]):
            return MagicMock(returncode=5, stdout="", stderr="denied")
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch.object(launchd_install.subprocess, "run", side_effect=fake_run):
        with pytest.raises(SystemExit) as ei:
            launchd_install.install_inbox(repo)
    assert ei.value.code != 0
    assert "Loaded" not in capsys.readouterr().out


def _install_into_fake_home(tmp_path, *cli_args):
    """Run an install with launchctl and codesign stubbed; return the daemon launcher text."""
    repo = tmp_path / "repo"
    (repo / ".venv" / "bin").mkdir(parents=True)
    (repo / ".venv" / "bin" / "python3").touch()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkey_home = patch.object(launchd_install.Path, "home", return_value=fake_home)
    monkey_run = patch.object(launchd_install.subprocess, "run")
    with monkey_home, monkey_run as run:
        run.return_value = MagicMock(returncode=0, stdout="", stderr="")
        argv = ["tool.launchd_install", "install", *cli_args, "--repo", str(repo)]
        with patch.object(launchd_install.sys, "argv", argv):
            launchd_install.main()
    launcher = repo / "apps" / "launchd-bundles" / "TG Capture Daemon.app"
    return (launcher / "Contents" / "MacOS" / "launcher").read_text()


def test_install_forwards_a_device_key_file_to_the_daemon(tmp_path):
    key_file = tmp_path / "device key's.txt"
    key_file.write_text("01" * 32)

    launcher = _install_into_fake_home(tmp_path, "--device-key", f"file:{key_file}")

    lines = launcher.splitlines()
    position = lines.index("    --device-key \\")
    assert lines[position + 1] == f"    {quote(f'file:{key_file}')} \\"
    assert "01" * 32 not in launcher


def test_install_makes_a_relative_device_key_file_absolute(tmp_path):
    key_file = tmp_path / "device key.txt"
    key_file.write_text("02" * 32)
    monkey_cwd = patch.object(launchd_install.os, "getcwd", return_value=str(tmp_path))
    monkey_path = patch.object(launchd_install.Path, "cwd", lambda: Path(tmp_path))

    with monkey_cwd, monkey_path:
        launcher = _install_into_fake_home(tmp_path, "--device-key", "file:device key.txt")

    lines = launcher.splitlines()
    position = lines.index("    --device-key \\")
    assert lines[position + 1] == f"    {quote(f'file:{key_file}')} \\"
    assert "02" * 32 not in launcher


def test_install_forwards_a_passcode_file_and_redaction(tmp_path):
    passcode_file = tmp_path / "pass code.txt"
    passcode_file.write_text("synthetic passcode")

    launcher = _install_into_fake_home(tmp_path, "--password-file", str(passcode_file), "--redact")

    lines = launcher.splitlines()
    position = lines.index("    --password-file \\")
    assert lines[position + 1] == f"    {quote(str(passcode_file))} \\"
    assert "synthetic passcode" not in launcher
    assert "--redact" in launcher


def test_install_without_key_arguments_adds_none(tmp_path):
    launcher = _install_into_fake_home(tmp_path)

    assert "--device-key" not in launcher
    assert "--password-file" not in launcher
    assert "--redact" not in launcher


@pytest.mark.parametrize(('option', 'value'), [
    ("--device-key", "ab" * 32), ("--password", "inline-passcode-9c1d"),
])
def test_install_refuses_an_inline_secret(tmp_path, option, value, capsys):
    """The bundle launcher is readable by every user, so no secret may reach its arguments."""
    repo = tmp_path / "repo"
    (repo / ".venv" / "bin").mkdir(parents=True)
    (repo / ".venv" / "bin" / "python3").touch()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkey_home = patch.object(launchd_install.Path, "home", return_value=fake_home)
    monkey_run = patch.object(launchd_install.subprocess, "run")
    argv = ["tool.launchd_install", "install", option, value, "--repo", str(repo)]
    with monkey_home, monkey_run as run, patch.object(launchd_install.sys, "argv", argv):
        with pytest.raises(SystemExit) as exit_info:
            launchd_install.main()

    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert exit_info.value.code == 2
    assert value not in output
    assert "PATH" in output
    run.assert_not_called()
    assert not (repo / "apps" / "launchd-bundles").exists()


@pytest.mark.parametrize('option', ['--password', '--device-key'])
def test_install_refuses_an_option_joined_to_its_value_without_printing_the_value(tmp_path, option, capsys):
    """`--password=value` has a name argparse does not know. The refusal names the
    option and nothing else: the value would otherwise reach the terminal and the logs."""
    repo = tmp_path / "repo"
    (repo / ".venv" / "bin").mkdir(parents=True)
    (repo / ".venv" / "bin" / "python3").touch()
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkey_home = patch.object(launchd_install.Path, "home", return_value=fake_home)
    monkey_run = patch.object(launchd_install.subprocess, "run")
    value = 'synthetic-inline-secret-5b7e'
    argv = ["tool.launchd_install", "install", f"{option}={value}", "--repo", str(repo)]
    with monkey_home, monkey_run as run, patch.object(launchd_install.sys, "argv", argv):
        with pytest.raises(SystemExit) as exit_info:
            launchd_install.main()

    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert exit_info.value.code == 2
    assert value not in output
    assert "use --password-file" in output or "must be file:" in output
    run.assert_not_called()
    assert not (repo / "apps" / "launchd-bundles").exists()


@pytest.mark.parametrize(('argv', 'diagnostic'), [
    (['install', '--password', '-synthetic-marker'], 'use --password-file'),
    (['install', '--device-key', '-synthetic-marker'], 'invalid arguments'),
    (['install', '--password-file', '-synthetic-marker'], 'invalid arguments'),
    (['install', '--password-file', '~synthetic-marker/passcode'], '--password-file path could not be resolved'),
    (['install', 'synthetic-marker'], 'invalid arguments'),
    (['install', '--synthetic-marker=value'], 'invalid arguments'),
    (['synthetic-marker'], 'invalid arguments'),
    (['status', 'synthetic-marker'], 'invalid arguments'),
    (['uninstall', '-synthetic-marker'], 'invalid arguments'),
])
def test_launchd_cli_argument_errors_do_not_echo_input(monkeypatch, capsys, argv, diagnostic):
    called = []
    for command in ('install', 'status', 'uninstall'):
        monkeypatch.setattr(launchd_install, command, lambda *args: called.append(args))
    monkeypatch.setattr(_sys, 'argv', ['tool.launchd_install', *argv])

    with pytest.raises(SystemExit) as exit_info:
        launchd_install.main()

    captured = capsys.readouterr()
    assert exit_info.value.code == 2
    assert 'synthetic-marker' not in captured.out + captured.err
    assert diagnostic in captured.err
    assert called == []
