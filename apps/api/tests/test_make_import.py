import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]


def test_make_import_forwards_device_key_to_all_steps(tmp_path):
    source = tmp_path / 'fixture container'
    (source / 'account-1').mkdir(parents=True)
    envelope = source / '.tempkeyEncrypted.v2'
    envelope.write_bytes(b'TGKEY003 synthetic envelope marker')
    key_file = tmp_path / 'fixture device key.txt'
    key_file.write_text('01' * 32)
    stage = tmp_path / 'stage'
    launcher = tmp_path / 'tg-viewer'
    launcher.write_text('#!/bin/bash\nprintf "%s\\n" "$@" >> "$0.args"\n')
    launcher.chmod(0o700)

    result = subprocess.run(
        ['make', '-s', '-f', str(REPO_ROOT / 'Makefile'), 'import', f'SRC={source}',
         f'TG_CONTAINER={source}', f'IMPORT_DEST={stage}', f'DEVICE_KEY=file:{key_file}',
         f'TG={launcher}'],
        cwd=tmp_path, capture_output=True, text=True,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert (stage / '.tempkeyEncrypted.v2').read_bytes() == envelope.read_bytes()
    assert (tmp_path / 'tg-viewer.args').read_text().splitlines() == [
        'decrypt', str(stage), '--device-key', f'file:{key_file}',
        'parse', str(stage), '--device-key', f'file:{key_file}',
        'webui', str(stage / 'parsed_data'), '--device-key', f'file:{key_file}',
    ]


def _import_fixture(tmp_path):
    source = tmp_path / 'fixture container'
    (source / 'account-1').mkdir(parents=True)
    envelope = source / '.tempkeyEncrypted.v2'
    envelope.write_bytes(b'TGKEY003 synthetic envelope marker')
    launcher = tmp_path / 'tg-viewer'
    launcher.write_text('#!/bin/bash\nprintf "%s\\n" "$@" >> "$0.args"\n')
    launcher.chmod(0o700)
    return source, envelope, launcher


def _run_import(*args, cwd):
    return subprocess.run(
        ['make', '-s', '-f', str(REPO_ROOT / 'Makefile'), 'import', *[f'{name}={value}' for name, value in args]],
        cwd=cwd, capture_output=True, text=True)


def test_make_import_refuses_a_stage_inside_the_live_container(tmp_path):
    """IMPORT_DEST and TG_CONTAINER must not name the same directory, directly
    or through a symlink: the staging step replaces the staged envelope, and
    inside the live container that is the only copy of the key envelope."""
    source, envelope, launcher = _import_fixture(tmp_path)
    alias = tmp_path / 'container-alias'
    alias.symlink_to(source, target_is_directory=True)
    before = envelope.read_bytes()

    for stage in (source, alias, alias / 'nested'):
        result = _run_import(('SRC', source), ('TG_CONTAINER', source), ('IMPORT_DEST', stage),
                             ('DEVICE_KEY', 'file:/nonexistent'), ('TG', launcher), cwd=tmp_path)

        output = result.stdout + result.stderr
        assert result.returncode != 0, output
        assert 'live Telegram container' in output, output
        assert envelope.read_bytes() == before, f'live envelope changed for stage {stage}'
        assert not (source / '.tempkeyEncrypted').exists(), f'legacy envelope created for stage {stage}'


def test_make_import_accepts_a_relative_stage(tmp_path):
    """The default stage `tg_imported` is relative to the caller's directory.
    The guard walk must reach the root from a relative path; an absolute
    stage is not the only spelling that reaches the staging step."""
    source, envelope, launcher = _import_fixture(tmp_path)
    runner_dir = tmp_path / 'runner'
    runner_dir.mkdir()

    result = subprocess.run(
        ['make', '-s', '-f', str(REPO_ROOT / 'Makefile'), 'import', f'SRC={source}',
         f'TG_CONTAINER={source}', 'IMPORT_DEST=tg_imported', f'DEVICE_KEY=file:/nonexistent',
         f'TG={launcher}'],
        cwd=runner_dir, capture_output=True, text=True, timeout=30,
    )

    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert (runner_dir / 'tg_imported' / '.tempkeyEncrypted.v2').read_bytes() == envelope.read_bytes()
    assert (runner_dir / 'tg_imported' / 'account-1').is_symlink()


def test_make_import_keeps_the_staged_envelope_when_the_copy_fails(tmp_path):
    """A failed copy of the live envelope must not leave the stage without one."""
    source, envelope, launcher = _import_fixture(tmp_path)
    stage = tmp_path / 'stage'
    stage.mkdir()
    staged = stage / '.tempkeyEncrypted.v2'
    staged.write_bytes(b'previously staged envelope')

    # The live container still reports the envelope, but it cannot be read.
    envelope.chmod(0o000)
    result = _run_import(('SRC', source), ('TG_CONTAINER', source), ('IMPORT_DEST', stage),
                         ('DEVICE_KEY', 'file:/nonexistent'), ('TG', launcher), cwd=tmp_path)
    envelope.chmod(0o600)

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert staged.read_bytes() == b'previously staged envelope', output
    assert envelope.read_bytes() == b'TGKEY003 synthetic envelope marker'


def _case_folded(path):
    """A different spelling of the same path on a case-insensitive volume."""
    import string
    table = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)
    return str(path).translate(table)


def test_make_import_refuses_a_stage_spelled_with_other_case(tmp_path):
    """The guard must compare directories, not path strings: on a case-insensitive
    volume another letter case names the same directory."""
    import os
    source, envelope, launcher = _import_fixture(tmp_path)
    folded = _case_folded(source)
    if not os.path.samefile(source, folded):
        pytest.skip('case-sensitive volume')
    before = envelope.read_bytes()

    result = _run_import(('SRC', source), ('TG_CONTAINER', source), ('IMPORT_DEST', folded),
                         ('DEVICE_KEY', 'file:/nonexistent'), ('TG', launcher), cwd=tmp_path)

    output = result.stdout + result.stderr
    assert result.returncode != 0, output
    assert 'live Telegram container' in output, output
    assert envelope.read_bytes() == before
    assert not (source / '.tempkeyEncrypted').exists()
    assert not (source / 'nested').exists()
