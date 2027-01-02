"""Exercise the backup script against a synthetic Telegram container only."""

import json
import os
import subprocess
from pathlib import Path

import pytest

BACKUP = Path(__file__).resolve().parents[2] / "tool/tg-backup.sh"
DB = "postbox/db/db_sqlite"
LONG_ID = "9" * 20
IDS = ("0", "1", "01", LONG_ID)


@pytest.fixture
def appstore(tmp_path):
    root = tmp_path / "home/Library/Group Containers/6N38VWS5BX.ru.keepcoder.Telegram/appstore"
    for account in IDS:
        db = root / f"account-{account}" / DB
        db.parent.mkdir(parents=True)
        db.write_text(account)
        (db.parent / "db_sqlite-wal").touch()
    (root / "accounts-shared-data").write_text('{"accounts": []}')
    (root / "accounts-metadata").mkdir()
    (root / "accounts-metadata/marker").touch()
    # Keep even the process check local to this fixture.
    probe = tmp_path / "pgrep"
    probe.write_text("#!/bin/sh\nexit 1\n")
    probe.chmod(0o700)
    return root


def backup(tmp_path, *args):
    return subprocess.run(
        [BACKUP, tmp_path / "backups", "--batch", *args],
        cwd=tmp_path,
        env={"HOME": str(tmp_path / "home"), "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30, check=False,
    )


@pytest.mark.parametrize("selection", [("01",), ("0", "1", "01", LONG_ID), ("1", LONG_ID), ()])
def test_backup_selection(tmp_path, appstore, selection):
    result = backup(tmp_path, *(f"--only-account={value}" for value in selection))
    assert result.returncode == 0, result.stderr
    snapshot, = (tmp_path / "backups").glob("tg_*")
    expected = {f"account-{value}" for value in selection or IDS}
    assert {p.name for p in snapshot.glob("account-*")} == expected
    files = json.loads((snapshot / "snapshot-manifest.json").read_bytes())["files"]
    assert set(files) == {"accounts-shared-data", "accounts-metadata/marker"} | {
        f"{account}/{DB}{suffix}" for account in expected for suffix in ("", "-wal")
    }
    for account in expected:
        assert (snapshot / account / DB).read_bytes() == (appstore / account / DB).read_bytes()


def assert_refused(tmp_path, *args):
    result = backup(tmp_path, *args)
    assert result.returncode != 0
    assert result.stderr
    assert not (tmp_path / "backups").exists()
    return result.stderr


@pytest.mark.parametrize("value", [
    "", "-1", "+1", " 1", "1\n", "١", "account-1", "../1", "*", LONG_ID + "0",
])
def test_invalid_id_is_rejected_before_lookup(tmp_path, appstore, value):
    assert "--only-account" in assert_refused(tmp_path, f"--only-account={value}")


@pytest.mark.parametrize("args", [
    ("--only-account",), ("--only-account", "1"),
    ("--only-account=1", "--only-account=1"), ("--link-dest", "--only-account=1"),
])
def test_invalid_options_never_fall_back_to_all(tmp_path, appstore, args):
    assert "--only-account" in assert_refused(tmp_path, *args)


def test_missing_selection_never_falls_back_to_all(tmp_path, appstore):
    assert_refused(tmp_path, "--only-account=2")


@pytest.mark.parametrize("problem", ["missing-account", "missing-file", "directory"])
def test_preflight_requires_every_database_before_copying(tmp_path, appstore, problem):
    db = appstore / "account-2" / DB
    if problem != "missing-account":
        db.parent.mkdir(parents=True)
    if problem == "directory":
        db.mkdir()
    assert_refused(tmp_path, "--only-account=1", "--only-account=2")


@pytest.mark.parametrize("part", [".", "postbox", "postbox/db", DB])
def test_preflight_refuses_symlinks_even_to_valid_data(tmp_path, appstore, part):
    path = appstore / "account-1" / part
    target = path.rename(tmp_path / "other")
    path.symlink_to(target, target_is_directory=target.is_dir())
    assert_refused(tmp_path, "--only-account=0", "--only-account=1")


@pytest.mark.parametrize("code", [23, 24])
def test_partial_selected_database_transfer_is_not_sealed(tmp_path, appstore, code):
    import shutil
    rsync = tmp_path / "rsync"
    rsync.write_text(f'#!/bin/bash\ncase "$*" in *postbox/db*) exit {code};; esac\n'
                     f'exec "{shutil.which("rsync")}" "$@"\n')
    rsync.chmod(0o700)
    result = backup(tmp_path, "--only-account=1")
    assert result.returncode != 0
    assert str(code) in result.stderr
    assert not list((tmp_path / "backups").rglob("snapshot-manifest.json"))


def test_invalid_optional_labels_do_not_block_selected_database(tmp_path, appstore):
    (appstore / "accounts-shared-data").write_text("{")
    result = backup(tmp_path, "--only-account=1")
    assert result.returncode == 0, result.stderr
    snapshot, = (tmp_path / "backups").glob("tg_*")
    assert (snapshot / "account-1" / DB).is_file()


@pytest.mark.parametrize('code', [23, 24])
def test_legacy_backup_still_tolerates_partial_media(tmp_path, appstore, code):
    import shutil

    (appstore / 'account-1/postbox/media').mkdir()
    rsync = tmp_path / 'rsync'
    rsync.write_text(f'#!/bin/bash\ncase "$*" in *postbox/media/*) touch media-attempted; exit {code};; esac\n'
                     f'exec "{shutil.which("rsync")}" "$@"\n')
    rsync.chmod(0o700)
    result = backup(tmp_path)
    assert (tmp_path / 'media-attempted').exists()
    assert result.returncode == 0, result.stderr
    assert len(list((tmp_path / 'backups').rglob('snapshot-manifest.json'))) == 1


def test_selected_media_disappearing_during_database_copy_is_not_sealed(tmp_path, appstore):
    import shutil

    media = appstore / 'account-1/postbox/media'
    media.mkdir()
    rsync = tmp_path / 'rsync'
    rsync.write_text('#!/bin/bash\nset -e\n'
                     f'case "$*" in *account-1/postbox/db/*) mv "{media}" moved;; esac\n'
                     f'exec "{shutil.which("rsync")}" "$@"\n')
    rsync.chmod(0o700)
    result = backup(tmp_path, '--only-account=0', '--only-account=1')
    assert (tmp_path / 'moved').is_dir()
    assert result.returncode != 0
    assert 'media' in result.stderr.lower()
    assert not list((tmp_path / 'backups').rglob('snapshot-manifest.json'))
