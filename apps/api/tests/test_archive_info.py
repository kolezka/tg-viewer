"""Header caption data: loaded archive name and parser run time. Synthetic only."""
from __future__ import annotations

import json
import shutil

import pytest
from fastapi.testclient import TestClient

from api.app import create_app

from .conftest import UI_FIXTURE_DIR


def _snapshot(tmp_path, summary: dict | None):
    parsed = tmp_path / "tg_2026-11-12_10-00-00" / "parsed_data"
    shutil.copytree(UI_FIXTURE_DIR, parsed)
    if summary is None:
        (parsed / "summary.json").unlink()
    else:
        (parsed / "summary.json").write_text(json.dumps(summary))
    return parsed


def _archive(data_dir, **kwargs) -> dict | None:
    with TestClient(create_app(data_dir, **kwargs)) as client:
        return client.get("/api/pipeline/status").json()["archive"]


def test_archive_reports_snapshot_folder_and_parser_time(tmp_path):
    parsed = _snapshot(tmp_path, {"backup_dir": ".", "timestamp": "2026-11-12T10:04:05.123456+00:00"})
    assert _archive(parsed) == {"name": "tg_2026-11-12_10-00-00", "parsed_at": "2026-11-12T10:04:05.123456Z"}
    # Pointing at the snapshot folder auto-detects parsed_data and names the same folder.
    assert _archive(parsed.parent)["name"] == "tg_2026-11-12_10-00-00"


@pytest.mark.parametrize("summary", [
    None,
    {"backup_dir": "."},
    {"backup_dir": ".", "timestamp": "2026-11-12T10:04:05"},  # naive: zone unknown
    {"backup_dir": ".", "timestamp": "yesterday"},
    {"backup_dir": ".", "timestamp": 1762941845},
])
def test_archive_date_is_null_unless_summary_records_one(tmp_path, summary):
    archive = _archive(_snapshot(tmp_path, summary))
    assert archive == {"name": "tg_2026-11-12_10-00-00", "parsed_at": None}


def test_no_archive_when_none_is_loaded(tmp_path):
    assert _archive(None, webui_first=True, backup_root=tmp_path / "runs", settings_path=tmp_path / "s.json") is None
