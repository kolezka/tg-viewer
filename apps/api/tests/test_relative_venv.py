import os
import shlex
import subprocess
import sys
from pathlib import Path

from .test_launchd_install import _install_into_fake_home
from .test_tempkey_v2 import DEVICE_KEY, REPO_ROOT, make_v2_backup


def test_relative_venv_survives_launcher_chdir(tmp_path):
    venv = tmp_path / 'custom env'
    venv.symlink_to(Path(sys.prefix), target_is_directory=True)
    backup = make_v2_backup(tmp_path)
    key_file = tmp_path / 'fixture.txt'
    key_file.write_text(DEVICE_KEY.hex())
    result = subprocess.run([str(REPO_ROOT / 'tg-viewer'), 'decrypt', str(backup), '--redact',
                             '--device-key', f'file:{key_file}'], cwd=tmp_path, capture_output=True, text=True,
                            env={**os.environ, 'TG_VENV_DIR': venv.name})
    assert result.returncode == 0, result.stderr
    assert 'Database opened successfully' in result.stdout


def test_installed_launcher_uses_configured_interpreter(tmp_path, monkeypatch):
    venv = tmp_path / 'custom env'
    (venv / 'bin').mkdir(parents=True)
    interpreter = venv / 'bin/python3'
    interpreter.touch()
    monkeypatch.setenv('TG_VENV_DIR', str(venv))
    launcher = _install_into_fake_home(tmp_path)
    assert f'exec {shlex.quote(str(interpreter))} ' in launcher
