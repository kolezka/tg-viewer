"""Pytest fixtures shared across tests."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest


# apps/api/tests/conftest.py → parents: apps/api/tests/, apps/api/, apps/, <repo root>
APPS_DIR = Path(__file__).resolve().parent.parent.parent
REPO_ROOT = APPS_DIR.parent
FIXTURE_DIR = APPS_DIR / "api" / "tests" / "fixtures" / "mini-parsed"

# Make `api` and `tool` importable (both live as top-level packages under apps/).
for path in (str(APPS_DIR), str(REPO_ROOT)):
    if path not in sys.path:
        sys.path.insert(0, path)


@pytest.fixture
def mini_data_dir() -> Path:
    """Path to the tiny parsed_data fixture used by all parity tests."""
    return FIXTURE_DIR


@pytest.fixture
def fastapi_client(mini_data_dir: Path):
    """FastAPI TestClient with the mini-parsed fixture loaded."""
    from fastapi.testclient import TestClient

    from api.app import create_app

    app = create_app(str(mini_data_dir))
    with TestClient(app) as client:
        # Same Task 1 follow-up applies here: summary.json's relative backup_dir
        # would point outside the fixture; pin it absolute so /api/media works
        # regardless of pytest's CWD. The lifespan has already run by the time
        # we enter the `with` block.
        client.app.state.app_state.backup_dir = mini_data_dir
        yield client


UI_FIXTURE_DIR = APPS_DIR / "api" / "tests" / "fixtures" / "ui-parsed"


@pytest.fixture
def ui_client():
    """TestClient on the synthetic `ui-parsed` fixture (groups, secret chat, media, traces)."""
    from fastapi.testclient import TestClient

    from api.app import create_app

    app = create_app(str(UI_FIXTURE_DIR))
    with TestClient(app) as client:
        client.app.state.app_state.backup_dir = UI_FIXTURE_DIR
        yield client


class _InertCaptureLauncher:
    """Default for every test app: reports no launchd agent and refuses to start."""

    def launchd_running(self) -> bool:
        return False

    def start(self):
        raise AssertionError("a test reached the default capture launcher; inject a fake")

    def last_event_at(self):
        return None


@pytest.fixture(autouse=True)
def _no_real_capture(monkeypatch):
    """No test may query launchctl or start tool.tg_watcher through the default launcher."""
    import api.app

    monkeypatch.delenv("TG_VIEWER_TEST_FAKE_CAPTURE", raising=False)
    monkeypatch.setattr(api.app, "launcher_from_env", lambda vault_dir: _InertCaptureLauncher())


@pytest.fixture(autouse=True)
def _allow_testclient_host(monkeypatch):
    """TestClient sends Host: testserver. Allow it in tests through the same env
    knob users have, so the production default (loopback only) stays strict."""
    monkeypatch.setenv("TG_VIEWER_ALLOWED_HOSTS", "testserver")


def _refusing_telegram_factory(session_path, api_id, api_hash):
    raise AssertionError("a test reached the default Telegram client factory; inject a fake")


@pytest.fixture(autouse=True)
def _no_real_telegram(monkeypatch, tmp_path_factory):
    """No test may build a real Telethon client or read the user's account-sync files."""
    import api.app

    monkeypatch.delenv("TG_VIEWER_TEST_FAKE_TELEGRAM", raising=False)
    monkeypatch.setattr(api.app, "client_factory_from_env", lambda: (_refusing_telegram_factory, False))
    # Apps built without settings_path would otherwise read ~/.config/tg-viewer.
    monkeypatch.setenv("TG_VIEWER_SETTINGS", str(tmp_path_factory.mktemp("settings") / "settings.json"))
