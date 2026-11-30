from pathlib import Path
import shutil

import pytest
from fastapi.testclient import TestClient

from api.app import create_app

GOOD = 'account-1000000001'
BAD = 'account-22'
AGGREGATES = ('stats', 'databases', 'users', 'chats', 'messages', 'media', 'storage', 'ghosts', 'logs', 'forensics', 'export-data')
FILTERS = {'messages': 'database', 'media': 'account', 'logs': 'account', 'ghosts': 'account', 'forensics': 'account'}


def test_mixed_accounts_never_return_partial_aggregates(tmp_path, mini_data_dir):
    root = tmp_path / 'parsed_data'
    shutil.copytree(mini_data_dir, root)
    (root / 'summary.json').write_text('{"backup_dir":"."}')
    invalid = root / BAD
    invalid.mkdir()
    (invalid / 'peers.json').write_text('{secret-test-marker')
    with TestClient(create_app(root)) as client:
        for endpoint in AGGREGATES:
            response = client.get('/api/' + endpoint)
            assert response.status_code == 422, endpoint
            assert response.json() == {'detail': 'Invalid or unreadable account export'}
        for endpoint, param in FILTERS.items():
            assert client.get('/api/' + endpoint, params={param: GOOD}).status_code == 200
            assert client.get('/api/' + endpoint, params={param: BAD}).status_code == 422
        assert client.get('/api/messages', params={'database': GOOD}).json()['total'] == 4
        assert client.get('/api/database/' + GOOD).status_code == 200
        assert client.get('/api/database/' + BAD).status_code == 422
        assert client.get('/api/database/account-999').status_code == 404
        assert client.get(f'/api/media/{GOOD}/test.jpg').status_code == 200
        assert client.get(f'/api/media/{BAD}/absent').status_code == 422
        assert client.get(f'/api/media/{GOOD}/absent').status_code == 404
        # An unsupported account parameter must not narrow an aggregate.
        assert client.get('/api/stats', params={'account': GOOD}).status_code == 422
        assert client.get('/openapi.json').status_code == 200
    for selected, expected in [(GOOD, 200), (BAD, 422)]:
        with TestClient(create_app(root, account=selected)) as client:
            assert client.get('/api/stats').status_code == expected


@pytest.mark.parametrize(('filename', 'value'), [('messages.json', b'\xff'), ('peers.json', b'[1]'), ('log_events.json', b'{}'), ('ghosts_history.json', b'[]'), ('ghosts_history.json', b'{"modified":[null]}'), ('storage_catalog.json', b'[{"filename":42}]')])
def test_invalid_metadata_returns_422_then_repaired_account_works(tmp_path, filename, value):
    account = tmp_path / BAD
    account.mkdir()
    path = account / filename
    path.write_bytes(value)
    with TestClient(create_app(tmp_path)) as client:
        assert client.get('/api/stats').status_code == 422
    path.write_text('{}' if filename == 'ghosts_history.json' else '[]')
    with TestClient(create_app(tmp_path)) as client:
        assert client.get('/api/stats').json()['total_databases'] == 1
        assert client.get('/api/messages').json()['total'] == 0


def test_os_failure_not_optional_absence(tmp_path, monkeypatch):
    account = tmp_path / BAD
    account.mkdir()
    path = account / 'media_catalog.json'
    original = Path.read_bytes

    def denied(target):
        if target == path:
            raise PermissionError('private OS details')
        return original(target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, 'read_bytes', denied)
        with TestClient(create_app(tmp_path)) as client:
            result = client.get('/api/media')
            assert result.status_code == 422
            assert 'private' not in result.text
    with TestClient(create_app(tmp_path)) as client:
        assert client.get('/api/media').json()['total'] == 0
