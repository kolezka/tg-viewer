from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import create_app


@pytest.mark.parametrize(('case', 'expected'), [
    ('valid', b'explicit'), ('missing', b'parent'), ('valid-object', b'parent'),
    ('syntax', None), ('encoding', None), ('shape', None), ('bad-path', None),
    ('denied', None), ('dangling', None),
])
def test_summary_controls_only_file_location(tmp_path, monkeypatch, case, expected):
    parsed = tmp_path / 'parsed_data'
    account = parsed / 'account-42'
    account.mkdir(parents=True)
    (account / 'messages.json').write_text('[{"text":"healthy"}]')
    (account / 'media_catalog.json').write_text('[{"filename":"sample.jpg"}]')
    for base, data in [(tmp_path, b'parent'), (tmp_path / 'explicit', b'explicit')]:
        media = base / 'account-42/postbox/media'
        media.mkdir(parents=True)
        (media / 'sample.jpg').write_bytes(data)
    summary = parsed / 'summary.json'
    contents = {'valid': b'{"backup_dir":"../explicit"}', 'valid-object': b'{}', 'syntax': b'{private-marker',
                'encoding': b'\xff', 'shape': b'[]', 'bad-path': b'{"backup_dir":42}', 'denied': b'{}'}
    if case in contents:
        summary.write_bytes(contents[case])
    if case == 'dangling':
        summary.symlink_to(parsed / 'missing-target')
    if case == 'denied':
        original = Path.read_bytes
        def deny(path):
            if path == summary:
                raise PermissionError('private-marker')
            return original(path)
        monkeypatch.setattr(Path, 'read_bytes', deny)
    with TestClient(create_app(parsed)) as client:
        assert client.get('/api/messages').json()['messages'][0]['text'] == 'healthy'
        assert client.get('/api/media').json()['total'] == 1
        response = client.get('/api/media/account-42/sample.jpg')
        if expected is None:
            assert response.status_code == 422
            assert response.json() == {'detail': 'Media location unavailable: invalid or unreadable export summary'}
            assert client.app.state.app_state.backup_dir is None
        else:
            assert response.status_code == 200
            assert response.content == expected
