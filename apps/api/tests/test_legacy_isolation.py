import builtins
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import create_app


GOOD = {'messages': [{'text': 'healthy fixture'}], 'decrypted': True,
        'peers': [], 'conversations': [], 'media_catalog': []}


@pytest.mark.parametrize('master', [False, True])
@pytest.mark.parametrize('failure', ['syntax', 'denied', 'dangling', 'shape'])
def test_corrupt_legacy_scope(tmp_path, monkeypatch, capsys, master, failure):
    (tmp_path / 'good_export.json').write_text(json.dumps(GOOD))
    bad = tmp_path / ('telegram_export.json' if master else 'private-marker_export.json')
    if failure == 'dangling':
        bad.symlink_to(tmp_path / 'private-marker')
    else:
        bad.write_text({'syntax': '{private-marker', 'denied': '{}', 'shape':
                        '{"databases":[]}' if master else '{"messages":null}'}[failure])
    if failure == 'denied':
        original = Path.read_bytes
        def deny(path):
            if path == bad:
                raise PermissionError('private-marker')
            return original(path)
        monkeypatch.setattr(Path, 'read_bytes', deny)
        original_open = builtins.open
        def deny_open(path, *args, **kwargs):
            if path == bad:
                raise PermissionError('private-marker')
            return original_open(path, *args, **kwargs)
        monkeypatch.setattr(builtins, 'open', deny_open)
    with TestClient(create_app(tmp_path)) as client:
        paths = ['/api/stats', '/api/messages', '/api/export-data', '/api/database/private-marker']
        if master:
            paths += ['/api/database/good', '/api/messages?database=good']
        else:
            assert client.get('/api/database/good').json()['messages'] == GOOD['messages']
            assert client.get('/api/messages?database=good').json()['messages'][0]['text'] == 'healthy fixture'
            assert client.get('/api/database/absent').status_code == 404
        for path in paths:
            response = client.get(path)
            assert response.status_code == 422
            assert response.json() == {'detail': 'Invalid or unreadable legacy export'}
        if master:
            assert not client.app.state.app_state.databases
    output = capsys.readouterr()
    assert 'private-marker' not in output.out + output.err


def test_master_precedence_and_missing_exports(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        assert client.get('/api/databases').json() == []
    (tmp_path / 'broken_export.json').write_text('{')
    (tmp_path / 'telegram_export.json').write_text(json.dumps({'databases': {'good': GOOD}}))
    with TestClient(create_app(tmp_path)) as client:
        assert [row['name'] for row in client.get('/api/databases').json()] == ['good']
        assert client.get('/api/database/good').json()['messages'] == GOOD['messages']
