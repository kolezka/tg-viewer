"""DNS rebinding and cross-site write protection. Synthetic only."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from api.app import create_app

JSON = {"Content-Type": "application/json"}
BODY = {"local_change_capture": False, "telegram_account_sync": False}


class _Launcher:
    def launchd_running(self):
        return False

    def start(self):
        raise AssertionError("capture must not start in this test")

    def last_event_at(self):
        return None


@pytest.fixture
def make_client(tmp_path, monkeypatch, mini_data_dir):
    monkeypatch.delenv("TG_VIEWER_WEB_DIST", raising=False)
    monkeypatch.delenv("TG_VIEWER_ALLOWED_HOSTS", raising=False)
    clients = []

    def factory(base_url="http://127.0.0.1:5077", **kw):
        app = create_app(
            str(mini_data_dir),
            backup_root=tmp_path / "runs",
            settings_path=tmp_path / "cfg" / "settings.json",
            capture_launcher=_Launcher(),
            **kw,
        )
        client = TestClient(app, base_url=base_url)
        client.__enter__()
        clients.append(client)
        return client

    yield factory
    for client in clients:
        client.__exit__(None, None, None)


# ── Host header (DNS rebinding) ─────────────────────────────────────────────


@pytest.mark.parametrize("host", ["127.0.0.1:5077", "localhost:5077", "[::1]:5077", "127.0.0.1", "LOCALHOST:1"])
def test_loopback_hosts_are_allowed_by_default(make_client, host):
    client = make_client()
    assert client.get("/api/stats", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("host", ["evil.example:5077", "evil.example", "127.0.0.1.evil.example", "192.168.1.5:5077"])
def test_foreign_host_is_rejected_on_read(make_client, host):
    client = make_client()
    response = client.get("/api/stats", headers={"Host": host})
    assert response.status_code == 400


def test_foreign_host_cannot_change_settings(make_client, tmp_path):
    client = make_client()
    response = client.put(
        "/api/settings/collection",
        headers={**JSON, "Host": "evil.example:5077"},
        json={"local_change_capture": True, "telegram_account_sync": False},
    )
    assert response.status_code == 400
    assert not (tmp_path / "cfg" / "settings.json").exists()
    assert client.get("/api/capture/status").json()["state"] == "stopped"


def test_testserver_host_is_not_allowed_without_configuration(make_client):
    client = make_client(base_url="http://testserver")
    assert client.get("/api/stats").status_code == 400


def test_explicit_allowed_hosts_argument(make_client):
    client = make_client(base_url="http://viewer.lan:5077", allowed_hosts=["viewer.lan"])
    assert client.get("/api/stats").status_code == 200
    assert client.get("/api/stats", headers={"Host": "127.0.0.1:5077"}).status_code == 200


def test_env_extends_allowed_hosts(make_client, monkeypatch):
    monkeypatch.setenv("TG_VIEWER_ALLOWED_HOSTS", " viewer.lan , 10.0.0.2 ")
    client = make_client(base_url="http://viewer.lan:5077")
    assert client.get("/api/stats").status_code == 200
    assert client.get("/api/stats", headers={"Host": "10.0.0.2:5077"}).status_code == 200
    assert client.get("/api/stats", headers={"Host": "evil.example"}).status_code == 400


@pytest.mark.parametrize(
    ("bind", "expected"),
    [
        ("127.0.0.1", {"127.0.0.1", "localhost", "[::1]"}),
        ("localhost", {"127.0.0.1", "localhost", "[::1]"}),
        ("::1", {"127.0.0.1", "localhost", "[::1]"}),
        ("192.168.1.5", {"127.0.0.1", "localhost", "[::1]", "192.168.1.5"}),
        ("fe80::1", {"127.0.0.1", "localhost", "[::1]", "[fe80::1]"}),
        ("Viewer.LAN", {"127.0.0.1", "localhost", "[::1]", "viewer.lan"}),
        # Wildcard binds cannot name the address clients use: only the env list widens them.
        ("0.0.0.0", {"127.0.0.1", "localhost", "[::1]"}),
        ("::", {"127.0.0.1", "localhost", "[::1]"}),
    ],
)
def test_resolve_allowed_hosts_from_bind_host(bind, expected):
    from api.app import resolve_allowed_hosts

    assert set(resolve_allowed_hosts(bind, env_value="")) == expected


def test_resolve_allowed_hosts_adds_env_entries():
    from api.app import resolve_allowed_hosts

    hosts = set(resolve_allowed_hosts("0.0.0.0", env_value="viewer.lan,192.168.1.5,fe80::2"))
    assert {"viewer.lan", "192.168.1.5", "[fe80::2]"} <= hosts


# ── Origin header on state-changing requests ────────────────────────────────


def test_cross_origin_put_is_rejected(make_client, tmp_path):
    client = make_client()
    response = client.put("/api/settings/collection", headers={**JSON, "Origin": "http://evil.example"}, json=BODY)
    assert response.status_code == 403
    assert not (tmp_path / "cfg" / "settings.json").exists()


def test_cross_origin_post_is_rejected(make_client):
    client = make_client()
    response = client.post("/api/pipeline/runs", headers={**JSON, "Origin": "http://evil.example"}, json={})
    assert response.status_code == 403
    assert client.app.state.pipeline_runner.current() is None


@pytest.mark.parametrize(
    "origin",
    ["null", "http://127.0.0.1:5078", "https://127.0.0.1:5077", "http://localhost:5077", "http://127.0.0.1"],
)
def test_origin_must_match_scheme_host_and_port(make_client, origin):
    client = make_client()
    response = client.put("/api/settings/collection", headers={**JSON, "Origin": origin}, json=BODY)
    assert response.status_code == 403


def test_same_origin_put_is_allowed(make_client):
    client = make_client()
    response = client.put("/api/settings/collection", headers={**JSON, "Origin": "http://127.0.0.1:5077"}, json=BODY)
    assert response.status_code == 200


def test_default_port_origin_matches_hostless_port(make_client):
    client = make_client(base_url="http://localhost")
    response = client.put("/api/settings/collection", headers={**JSON, "Origin": "http://localhost:80"}, json=BODY)
    assert response.status_code == 200


def test_put_without_origin_is_allowed(make_client):
    # Non-browser clients (curl, tests) send no Origin; the Host check still applies.
    client = make_client()
    assert client.put("/api/settings/collection", headers=JSON, json=BODY).status_code == 200


def test_cross_origin_get_is_not_blocked_by_origin_guard(make_client):
    client = make_client()
    assert client.get("/api/stats", headers={"Origin": "http://evil.example"}).status_code == 200
