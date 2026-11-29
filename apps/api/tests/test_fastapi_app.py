def test_app_starts_and_serves_openapi(fastapi_client):
    r = fastapi_client.get("/openapi.json")
    assert r.status_code == 200
    assert r.json()["info"]["title"] == "tg-viewer"


def test_state_is_loaded(fastapi_client):
    # The TestClient context triggers lifespan startup, so app_state must exist.
    app = fastapi_client.app
    assert app.state.app_state.databases  # non-empty for the fixture


def test_split_and_combined_hosting(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from api.app import create_app

    monkeypatch.delenv('TG_VIEWER_WEB_DIST', raising=False)
    monkeypatch.setenv('TG_VIEWER_CORS_ORIGINS', 'http://viewer.example')
    with TestClient(create_app()) as client:
        assert client.get('/').status_code == 404
        response = client.get('/api/stats', headers={'Origin': 'http://viewer.example'})
        assert response.headers['access-control-allow-origin'] == 'http://viewer.example'
        denied = client.get('/api/stats', headers={'Origin': 'http://other.example'})
        assert 'access-control-allow-origin' not in denied.headers

    (tmp_path / 'index.html').write_text('synthetic viewer')
    monkeypatch.setenv('TG_VIEWER_WEB_DIST', str(tmp_path))
    with TestClient(create_app()) as client:
        assert client.get('/').text == 'synthetic viewer'
        assert client.get('/api/stats').json()['total_messages'] == 0
