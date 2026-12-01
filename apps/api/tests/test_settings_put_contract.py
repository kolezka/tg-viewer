"""PUT /api/settings/collection: content type is checked before the body is parsed."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from api.tests.test_capture_control import FakeLauncher


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("TG_VIEWER_WEB_DIST", raising=False)
    app = create_app(
        None,
        webui_first=True,
        backup_root=tmp_path / "runs",
        settings_path=tmp_path / "cfg" / "settings.json",
        capture_launcher=FakeLauncher(),
    )
    with TestClient(app) as c:
        yield c


@pytest.mark.parametrize(
    "headers,body",
    [
        ({"Content-Type": "text/plain"}, "x"),
        ({"Content-Type": "text/plain"}, '{"local_change_capture": true, "telegram_account_sync": false}'),
        ({"Content-Type": "application/x-www-form-urlencoded"}, "local_change_capture=true"),
        ({}, '{"local_change_capture": true, "telegram_account_sync": false}'),
    ],
)
def test_put_settings_rejects_non_json_with_415(client, tmp_path, headers, body):
    response = client.put("/api/settings/collection", content=body, headers=headers)
    assert response.status_code == 415
    assert not (tmp_path / "cfg" / "settings.json").exists()
    assert client.app.state.capture_supervisor.status().state.value == "stopped"


def test_put_settings_json_still_validates_body(client):
    response = client.put("/api/settings/collection", content="x", headers={"Content-Type": "application/json"})
    assert response.status_code == 422
