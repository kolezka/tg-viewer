"""Public CLI contract of ./tg-viewer, run against stub tools in a synthetic tree.

Each test copies the launcher next to stub `tool`/`api` modules that record
their argv and environment, so no real profile, Keychain or launchd is touched.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
# Lets a red/green check run these unchanged tests against another revision.
LAUNCHER = Path(os.environ.get("TG_LAUNCHER_UNDER_TEST") or REPO / "tg-viewer")

RECORDER = """\
import json, os, sys
from pathlib import Path
log = Path(os.environ['TG_TEST_LOG'])
with log.open('a') as f:
    f.write(json.dumps({'module': %r, 'argv': sys.argv[1:],
                        'inbox': os.environ.get('TG_VIEWER_INBOX'),
                        'python': os.environ.get('TG_TEST_PYTHON_MARK')}) + '\\n')
"""

STUB_MODULES = {
    "tool/tg_inbox.py": "tool.tg_inbox",
    "tool/launchd_install.py": "tool.launchd_install",
    "tool/tg_appstore_decrypt.py": "tool.tg_appstore_decrypt",
    "tool/postbox_parser.py": "tool.postbox_parser",
    "tool/tg_daemon.py": "tool.tg_daemon",
    "tool/tg_watcher.py": "tool.tg_watcher",
    "api/__main__.py": "api",
}


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "repo"
    apps = root / "apps"
    for rel, name in STUB_MODULES.items():
        path = apps / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        (path.parent / "__init__.py").touch()
        path.write_text(RECORDER % name)
    backup = apps / "tool" / "tg-backup.sh"
    backup.write_text("#!/bin/sh\nexit 0\n")
    backup.chmod(0o755)
    (apps / "web" / "dist").mkdir(parents=True)
    shutil.copy(LAUNCHER, root / "tg-viewer")
    # A venv outside the tree, so a hardcoded ./.venv cannot be found.
    venv_bin = tmp_path / "selected venv" / "bin"
    venv_bin.mkdir(parents=True)
    python = venv_bin / "python3"
    python.write_text(f'#!/bin/sh\nTG_TEST_PYTHON_MARK=selected exec "{sys.executable}" "$@"\n')
    python.chmod(0o755)
    return root


def run(tree: Path, *args: str, env_extra: dict[str, str] | None = None):
    log = tree.parent / "calls.jsonl"
    log.unlink(missing_ok=True)
    env = {k: v for k, v in os.environ.items()
           if k not in {"TG_REDACT", "TG_VIEWER_INBOX", "TG_DEVICE_KEY", "TG_ACCOUNT_RAW"}}
    env.update(TG_TEST_LOG=str(log), TG_VENV_DIR=str(tree.parent / "selected venv"))
    env.update(env_extra or {})
    proc = subprocess.run(["bash", str(tree / "tg-viewer"), *args], capture_output=True, text=True,
                          cwd=tree.parent, env=env, stdin=subprocess.DEVNULL, timeout=60)
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    return proc, calls


# ── inbox / install-inbox refusals: nothing may be invoked ─────────────────────

@pytest.mark.parametrize("command", ["inbox", "install-inbox"])
def test_account_is_refused_for_all_account_commands(tree, command):
    proc, calls = run(tree, command, "--account", "1")
    assert proc.returncode != 0
    assert "does not support --account" in proc.stderr
    assert calls == []


def test_probe_outside_inbox_refused_before_install(tree):
    proc, calls = run(tree, "install-inbox", "--probe")
    assert proc.returncode != 0
    assert "--probe works only with 'inbox'" in proc.stderr
    assert calls == []


@pytest.mark.parametrize("command", ["daemon", "watcher", "webui"])
def test_probe_refused_on_other_commands(tree, command, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    proc, calls = run(tree, command, str(data), "--probe")
    assert proc.returncode != 0
    assert "--probe works only with 'inbox'" in proc.stderr
    assert calls == []


@pytest.mark.parametrize("args", [["inbox", "--probe"], ["inbox"], ["install-inbox"]])
def test_redact_flag_refused_for_unmaskable_inbox_output(tree, args):
    proc, calls = run(tree, *args, "--redact")
    assert proc.returncode != 0
    assert "cannot mask its output" in proc.stderr
    assert calls == []


@pytest.mark.parametrize("args", [["inbox", "--probe"], ["install-inbox"]])
def test_inherited_tg_redact_refused_for_inbox(tree, args):
    proc, calls = run(tree, *args, env_extra={"TG_REDACT": "1"})
    assert proc.returncode != 0
    assert "cannot mask its output" in proc.stderr
    assert calls == []


@pytest.mark.parametrize("flag", [["--device-key", "file:/nonexistent"], ["--password", "x"],
                                  ["--password-file", "/nonexistent"]])
@pytest.mark.parametrize("command", ["inbox", "install-inbox", "watcher", "webui", "ghosts"])
def test_credential_flags_refused_where_unused(tree, tmp_path, command, flag):
    data = tmp_path / "data"
    data.mkdir()
    extra = [str(data)] if command == "webui" else []
    proc, calls = run(tree, command, *extra, *flag)
    assert proc.returncode != 0
    assert "does not use --device-key" in proc.stderr
    assert calls == []


def test_install_inbox_refuses_custom_inbox_dir(tree, tmp_path):
    proc, calls = run(tree, "install-inbox", "--inbox", str(tmp_path / "elsewhere"))
    assert proc.returncode != 0
    assert "does not take --inbox" in proc.stderr
    assert calls == []


# ── positive controls: allowed invocations still reach the tool ────────────────

def test_inbox_probe_uses_selected_python(tree):
    proc, calls = run(tree, "inbox", "--probe")
    assert proc.returncode == 0, proc.stderr
    assert [c["module"] for c in calls] == ["tool.tg_inbox"]
    assert calls[0]["python"] == "selected"
    assert "--probe" in calls[0]["argv"]


def test_install_inbox_uses_selected_python(tree):
    proc, calls = run(tree, "install-inbox")
    assert proc.returncode == 0, proc.stderr
    assert calls == [{"module": "tool.launchd_install", "argv": ["install-inbox"],
                      "inbox": None, "python": "selected"}]


def test_decrypt_still_takes_credentials_and_account(tree, tmp_path):
    backup = tmp_path / "backup"
    backup.mkdir()
    key = tmp_path / "key.txt"
    key.write_text("00")
    proc, calls = run(tree, "decrypt", str(backup), "--account", "42", "--device-key", f"file:{key}",
                      "--password-file", str(key), "--redact")
    assert proc.returncode == 0, proc.stderr
    argv = calls[0]["argv"]
    assert calls[0]["module"] == "tool.tg_appstore_decrypt"
    assert argv[argv.index("--account") + 1] == "42"
    assert argv[argv.index("--device-key") + 1] == f"file:{key}"
    assert "--password-file" in argv and "--redact" in argv


def test_webui_still_passes_host_port_account(tree, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    proc, calls = run(tree, "webui", str(data), "--port", "5123", "--host", "127.0.0.2", "--account", "7")
    assert proc.returncode == 0, proc.stderr
    argv = calls[0]["argv"]
    assert argv[argv.index("--port") + 1] == "5123"
    assert argv[argv.index("--host") + 1] == "127.0.0.2"
    assert argv[argv.index("--account") + 1] == "7"


# ── default DM archive exposure in the web UI ─────────────────────────────────

def test_default_inbox_not_exposed_for_unrelated_export(tree, tmp_path):
    (tree / "dm_inbox").mkdir()
    export = tmp_path / "someone-elses-export" / "parsed_data"
    export.mkdir(parents=True)
    proc, calls = run(tree, "webui", str(export))
    assert proc.returncode == 0, proc.stderr
    assert calls[0]["inbox"] is None


def test_default_inbox_exposed_for_daemon_snapshot(tree):
    (tree / "dm_inbox").mkdir()
    snap = tree / "tg_continuous" / "tg_2026" / "parsed_data"
    snap.mkdir(parents=True)
    proc, calls = run(tree, "webui", str(snap))
    assert proc.returncode == 0, proc.stderr
    assert calls[0]["inbox"] == str(tree / "dm_inbox")


def test_explicit_inbox_is_honoured_for_any_export(tree, tmp_path):
    archive = tmp_path / "chosen_inbox"
    archive.mkdir()
    export = tmp_path / "export"
    export.mkdir()
    proc, calls = run(tree, "webui", str(export), "--inbox", str(archive))
    assert proc.returncode == 0, proc.stderr
    assert calls[0]["inbox"] == str(archive)


def test_inherited_tg_viewer_inbox_is_honoured(tree, tmp_path):
    export = tmp_path / "export"
    export.mkdir()
    proc, calls = run(tree, "webui", str(export), env_extra={"TG_VIEWER_INBOX": "/x/inbox"})
    assert proc.returncode == 0, proc.stderr
    assert calls[0]["inbox"] == "/x/inbox"


def test_webui_first_keeps_account_interpreter_and_explicit_inbox(tree, tmp_path):
    (tree / 'dm_inbox').mkdir()
    proc, calls = run(tree, 'webui', '--first', '--account', 'account-7', '--inbox', 'chosen inbox')
    assert proc.returncode == 0, proc.stderr
    assert calls == [{'module': 'api', 'python': 'selected', 'inbox': str(tmp_path / 'chosen inbox'),
                      'argv': ['--webui-first', '--host', '127.0.0.1', '--port', '5000', '--account', '7']}]
    proc, calls = run(tree, 'webui', '--first')
    assert proc.returncode == 0 and calls[0]['inbox'] is None


def test_webui_first_rejects_unresolved_scope_instead_of_showing_every_account(tree):
    proc, calls = run(tree, 'webui', '--first', '--account', 'unknown')
    assert proc.returncode != 0 and 'numeric --account' in proc.stderr
    assert calls == []


def test_inherited_relative_inbox_is_resolved_before_chdir(tree, tmp_path):
    proc, calls = run(tree, 'webui', '--first', env_extra={'TG_VIEWER_INBOX': 'saved inbox'})
    assert proc.returncode == 0, proc.stderr
    assert calls[0]['inbox'] == str(tmp_path / 'saved inbox')


def test_upgrade_replaces_the_react_bundle_once(tree, tmp_path):
    index = tree / 'apps/web/dist/index.html'
    index.write_text('<div id="root"></div>')
    bun = tmp_path / 'bun'
    bun.write_text('#!/bin/sh\nif [ "$1" = run ]; then echo \'<div id="app"></div>\' > dist/index.html; fi\n')
    bun.chmod(0o755)
    proc, _ = run(tree, 'webui', '--first', env_extra={'PATH': f'{tmp_path}:{os.environ["PATH"]}'})
    assert proc.returncode == 0, proc.stderr
    assert 'id="app"' in index.read_text()
    bun.write_text('#!/bin/sh\nexit 1\n')
    proc, _ = run(tree, 'webui', '--first', env_extra={'PATH': f'{tmp_path}:{os.environ["PATH"]}'})
    assert proc.returncode == 0, proc.stderr
