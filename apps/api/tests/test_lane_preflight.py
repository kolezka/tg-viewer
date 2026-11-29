import errno
import os
from pathlib import Path
import subprocess
import sys

import pytest

from tool import lane_preflight


@pytest.mark.parametrize('lanes', [[], ['appstore'], ['stable'], ['appstore', 'stable']])
def test_cli_reports_only_two_lane_statuses(tmp_path, lanes):
    for lane in lanes:
        (tmp_path / lane / 'private-account').mkdir(parents=True)
    proc = subprocess.run([sys.executable, '-m', 'tool.lane_preflight', str(tmp_path)],
                          cwd=Path(__file__).resolve().parents[2], capture_output=True, text=True)
    assert proc.stdout == ''.join(f'{name}: {"accessible" if name in lanes else "missing"}\n' for name in ('appstore', 'stable'))
    assert proc.returncode == (0 if lanes else 1)
    assert proc.stderr == ''


@pytest.mark.parametrize(('err', 'status'), [(errno.EACCES, 'denied'), (errno.EPERM, 'denied'), (errno.EIO, 'unreadable')])
def test_independent_errors_and_fixed_probe_budget(tmp_path, monkeypatch, err, status):
    (tmp_path / 'stable').mkdir()
    real_open = os.open
    calls = []

    def fake_open(path, flags, **kwargs):
        calls.append(path)
        if path == 'appstore':
            raise OSError(err, 'private')
        return real_open(path, flags, **kwargs)

    monkeypatch.setattr(os, 'open', fake_open)
    assert lane_preflight.inspect_lanes(tmp_path) == {'appstore': status, 'stable': 'accessible'}
    assert calls == [tmp_path, 'appstore', 'stable', '.']


def test_file_and_symlink_lanes_not_followed(tmp_path):
    (tmp_path / 'appstore').touch()
    (tmp_path / 'stable').symlink_to(tmp_path)
    assert set(lane_preflight.inspect_lanes(tmp_path).values()) == {'not-directory'}


def test_explicit_argument_required(tmp_path):
    proc = subprocess.run([sys.executable, '-m', 'tool.lane_preflight'], cwd=Path(__file__).resolve().parents[2],
                          env={**os.environ, 'HOME': str(tmp_path)}, capture_output=True, text=True)
    assert proc.returncode == 2
    assert proc.stdout == ''
