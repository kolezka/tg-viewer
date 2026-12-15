from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from tool.tg_daemon import _safe_diagnostic


@pytest.mark.parametrize(
    ("child_line", "expected"),
    [
        ("ERROR: Keychain item not found", "Keychain item not found"),
        ("ERROR: Keychain interaction is not allowed", "Keychain interaction is not allowed"),
        ("ERROR: .tempkeyEncrypted.v2 needs the device key: Keychain approval timed out after 120 seconds.", "Keychain approval timed out"),
        ("ERROR: v2 envelope does not belong to this device key", "v2 envelope does not belong to this device key"),
        ("ERROR: v2 envelope authentication failed (wrong passcode or corrupt file)", "v2 envelope authentication failed"),
        ("ERROR: key envelope at /secret/private.key is a truncated v2 envelope: 17 bytes, the magic alone needs 8", "truncated v2 envelope"),
        ("ERROR: Cannot read --password-file file '/private/passcode file.txt': Permission denied", "Cannot read --password-file file: Permission denied"),
        ("No account-* directories found", "No account directories found"),
        ("ERROR: No accounts completed both decrypt and parse", "No accounts completed both decrypt and parse"),
        ("WARNING: Some accounts did not complete both decrypt and parse", "Some accounts did not complete both decrypt and parse"),
    ],
)
def test_diagnostic_uses_fixed_allowlisted_reason(child_line, expected):
    assert _safe_diagnostic(child_line) == expected


def test_diagnostic_never_copies_arbitrary_numeric_status_or_path_tail():
    line = "ERROR: Keychain tool exited with status 7392 at /Users/secret/private"
    appended_tail = "WARNING: Some accounts did not complete both decrypt and parse: /Users/private account-123"
    arbitrary_status = "Keychain tool exited with status 7392"

    assert _safe_diagnostic(line) is None
    assert _safe_diagnostic(appended_tail) is None
    assert _safe_diagnostic(arbitrary_status) is None


def test_redacted_real_child_keychain_reason_contains_no_temp_path(tmp_path, capsys, monkeypatch):
    from tool.tg_daemon import _run_decrypt_and_parse

    backup = tmp_path / "private snapshots" / "tg_2026-01-02_03-04-05"
    backup.mkdir(parents=True)
    (backup / ".tempkeyEncrypted.v2").write_bytes(b"TGKEY003 synthetic")
    security = tmp_path / "fake security"
    security.write_text("#!/bin/sh\nexit 44\n")
    security.chmod(0o700)
    monkeypatch.setenv("TG_SECURITY_TOOL", str(security))
    repo_root = Path(__file__).resolve().parents[3]

    assert not _run_decrypt_and_parse(repo_root, backup, ["--redact"], redact=True)
    output = capsys.readouterr().out

    assert "Keychain item not found" in output
    assert "Cannot read --device-key file" not in output
    assert str(tmp_path) not in output
    assert "private snapshots" not in output
    assert "2026-01-02_03-04-05" not in output
    assert "tool.tg_appstore_decrypt failed (rc=1)" in output


def _backup_layout(tmp_path: Path, layout: str) -> Path:
    home = tmp_path / f"synthetic {layout} home"
    root = home / "Library/Group Containers/6N38VWS5BX.ru.keepcoder.Telegram"
    if layout in {"missing-appstore", "missing-account"}:
        (root / "appstore" if layout == "missing-account" else root).mkdir(parents=True)
    if layout == "success":
        appstore = root / "appstore"
        db = appstore / "account-123/postbox/db"
        db.mkdir(parents=True)
        (db / "db_sqlite").write_bytes(b"synthetic db")
        (appstore / ".tempkeyEncrypted.v2").write_bytes(b"synthetic key envelope")
    return home


def _fake_rsync(tmp_path: Path):
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    log_path = tmp_path / "rsync argv.log"
    executable = bin_dir / "rsync"
    executable.write_text(
        '#!/bin/bash\n'
        'printf \'%s\\n\' "$*" >> "$RSYNC_LOG"\n'
        'exit 0\n'
    )
    executable.chmod(0o700)
    return bin_dir, log_path


def _run_backup_script_at_home(
    tmp_path: Path, home: Path, *, redact: bool, batch: bool = True, fake_rsync=None
):
    backup_script = Path(__file__).resolve().parents[3] / "apps/tool/tg-backup.sh"
    argv = [str(backup_script), str(tmp_path / "backup parent with spaces")]
    if batch:
        argv.append("--batch")
    real_path = os.environ.get("PATH", "/usr/bin:/bin")
    env = {**os.environ, "HOME": str(home), "TG_REDACT": "1" if redact else "0"}
    env["PATH"] = f"{fake_rsync[0]}:{real_path}" if fake_rsync else real_path
    if fake_rsync:
        env["RSYNC_LOG"] = str(fake_rsync[1])
    return subprocess.run(argv, env=env, capture_output=True, text=True, input="n\n", check=False)


@pytest.mark.parametrize(
    ("layout", "expected_error"),
    [
        ("missing-source", "No Telegram data directory found"),
        ("missing-appstore", "Expected appstore directory not found"),
        ("missing-account", "No account directories found"),
    ],
)
def test_redacted_backup_source_discovery_errors_hide_private_paths(tmp_path, layout, expected_error):
    home = _backup_layout(tmp_path, layout)
    result = _run_backup_script_at_home(tmp_path, home, redact=True)
    output = result.stdout + result.stderr

    assert result.returncode != 0
    assert expected_error in output, output
    assert str(tmp_path) not in output, output
    assert home.name not in output, output


def test_unredacted_backup_source_error_keeps_path(tmp_path):
    home = _backup_layout(tmp_path, "missing-source")
    result = _run_backup_script_at_home(tmp_path, home, redact=False)
    output = result.stdout + result.stderr

    assert result.returncode != 0
    assert str(home) in output


def test_redacted_backup_success_keeps_saved_backup_hint_and_hides_paths(tmp_path):
    home = _backup_layout(tmp_path, "success")
    result = _run_backup_script_at_home(tmp_path, home, redact=True)
    output = result.stdout + result.stderr

    assert result.returncode == 0, output
    assert "Found Telegram data at: <path>" in output
    assert "Location: <path>" in output
    assert "Saved .tempkeyEncrypted.v2" in output
    assert "./tg-viewer decrypt '<path>'" in output
    assert "./tg-viewer parse '<path>'" in output
    assert "./tg-viewer webui '<path>/parsed_data'" in output
    for private_path in (str(tmp_path), home.name, "backup parent with spaces", "account-123", "2026-"):
        assert private_path not in output, output


@pytest.mark.parametrize(
    ("batch", "redact", "expect_progress"),
    [(False, False, True), (False, True, False), (True, False, False), (True, True, False)],
)
def test_rsync_progress_flag_matches_interactive_and_redacted_mode(tmp_path, batch, redact, expect_progress):
    home = _backup_layout(tmp_path, "success")
    fake_rsync = _fake_rsync(tmp_path)
    result = _run_backup_script_at_home(
        tmp_path, home, redact=redact, batch=batch, fake_rsync=fake_rsync,
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    argv_log = fake_rsync[1].read_text()
    assert "--ignore-errors" in argv_log, argv_log
    assert ("--progress" in argv_log) is expect_progress, argv_log
