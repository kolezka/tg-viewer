import subprocess
from pathlib import Path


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
