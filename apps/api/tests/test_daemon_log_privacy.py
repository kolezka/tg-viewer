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
        ("ERROR: Keychain approval timed out after 120 seconds", "Keychain approval timed out"),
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


def test_redacted_backup_full_output_hides_spaced_home_and_snapshot(tmp_path):
    source = tmp_path / "home with spaces" / "Library/Group Containers/6N38VWS5BX.ru.keepcoder.Telegram/appstore"
    (source / "account-123" / "postbox" / "db").mkdir(parents=True)
    (source / "account-123" / "postbox" / "db" / "db_sqlite").write_bytes(b"synthetic db")
    (source / ".tempkeyEncrypted.v2").write_bytes(b"synthetic envelope")
    dest = tmp_path / "backup parent with spaces"
    backup_script = Path(__file__).resolve().parents[3] / "apps/tool/tg-backup.sh"

    result = subprocess.run(
        [str(backup_script), str(dest), "--batch"],
        env={**os.environ, "HOME": str(tmp_path / "home with spaces"), "TG_REDACT": "1"},
        capture_output=True,
        text=True,
        check=False,
    )
    output = result.stdout + result.stderr

    assert result.returncode == 0, output
    assert "Found Telegram data at: <path>" in output
    assert "Location: <path>" in output
    assert "Saved .tempkeyEncrypted.v2" in output
    assert "./tg-viewer decrypt '<path>'" in output
    assert "./tg-viewer parse '<path>'" in output
    assert "./tg-viewer webui '<path>/parsed_data'" in output
    for secret_marker in (str(tmp_path), "home with spaces", "backup parent with spaces", "account-123", "2026-"):
        assert secret_marker not in output, output
