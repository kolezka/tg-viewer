from __future__ import annotations

from types import SimpleNamespace

import tool.tg_daemon as tg_daemon


def _run_redacted_child(monkeypatch, capsys, lines):
    child = SimpleNamespace(stdout=iter(lines), returncode=1)

    def wait():
        return None

    child.wait = wait
    monkeypatch.setattr(tg_daemon.subprocess, "Popen", lambda *args, **kwargs: child)

    result = tg_daemon._run_decrypt_and_parse(
        repo_root=tg_daemon.Path("/synthetic/repo"),
        backup_dir=tg_daemon.Path("/Users/Alice Smith/private snapshots/tg_2026-01-02_03-04-05"),
        redact=True,
    )
    return result, capsys.readouterr().out


def test_redacted_daemon_keeps_failure_reason_without_spaced_path_tail(monkeypatch, capsys):
    private_path = "/Users/Alice Smith/private snapshots/tg_2026-01-02_03-04-05/account-123/device-key.txt"
    mixed_line = (
        f"ERROR: Cannot read --device-key file {private_path}: "
        "Permission denied (13)\n"
    )
    second_line = (
        "ERROR: Cannot read --device-key file /tmp/another private/path: "
        "No such file or directory (2)\n"
    )

    result, daemon_log = _run_redacted_child(monkeypatch, capsys, [mixed_line, second_line])

    assert result is False
    assert "Cannot read --device-key file: Permission denied (13)" in daemon_log
    assert "Cannot read --device-key file: No such file or directory (2)" in daemon_log
    for private_marker in (
        "Alice Smith",
        "private snapshots",
        "account-123",
        "device-key.txt",
        "another private",
    ):
        assert private_marker not in daemon_log, daemon_log
    assert "tool.tg_appstore_decrypt failed (rc=1)" in daemon_log


def test_redacted_daemon_drops_unrecognized_mixed_child_line(monkeypatch, capsys):
    mixed_line = "Traceback at /Users/Alice Smith/private/file.py with secret-value\n"

    result, daemon_log = _run_redacted_child(monkeypatch, capsys, [mixed_line])

    assert result is False
    assert "Traceback" not in daemon_log
    assert "Alice Smith" not in daemon_log
    assert "secret-value" not in daemon_log
    assert "tool.tg_appstore_decrypt failed (rc=1)" in daemon_log


def test_redacted_daemon_preserves_path_free_failure_reason(monkeypatch, capsys):
    result, daemon_log = _run_redacted_child(
        monkeypatch, capsys, ["ERROR: Invalid device key\n"]
    )

    assert result is False
    assert "Invalid device key" in daemon_log
    assert "tool.tg_appstore_decrypt failed (rc=1)" in daemon_log
