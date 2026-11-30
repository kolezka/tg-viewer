"""Read synthetic metadata only. Do not include its values in diagnostics."""
import errno
import traceback

import pytest
from pydantic import TypeAdapter

from tg_core.export_json import ExportReadError, Missing, read_export_json

ROWS = TypeAdapter(list[dict[str, str]])


def test_missing_is_not_empty(tmp_path):
    path = tmp_path / 'rows.json'
    assert isinstance(read_export_json(path, ROWS, optional=True), Missing)
    with pytest.raises(ExportReadError) as exc:
        read_export_json(path, ROWS)
    assert exc.value.kind == 'missing'
    path.write_text('[]')
    assert read_export_json(path, ROWS, optional=True) == []
    path.write_text('{}')
    assert read_export_json(path, TypeAdapter(dict[str, str])) == {}


@pytest.mark.parametrize(('contents', 'kind'), [
    (b'', 'syntax'), (b'[{"text":"sensitive-value"}', 'syntax'),
    (b'"sensitive-value\xff"', 'encoding'), (b'"sensitive-value"', 'shape'),
    (b'[{"sensitive-value": 42}]', 'shape'), (b'[NaN]', 'syntax'),
])
def test_invalid_optional_is_not_missing(tmp_path, contents, kind):
    path = tmp_path / 'rows.json'
    path.write_bytes(contents)
    with pytest.raises(ExportReadError) as exc:
        read_export_json(path, ROWS, optional=True)
    assert exc.value.kind == kind
    diagnostic = ''.join(traceback.format_exception(exc.value))
    assert 'rows.json' in str(exc.value)
    assert 'sensitive-value' not in diagnostic


def test_os_read_failure_not_absence(tmp_path):
    with pytest.raises(ExportReadError) as exc:
        read_export_json(tmp_path, ROWS, optional=True)
    assert exc.value.kind == 'io'
    assert exc.value.errno == errno.EISDIR


def test_permission_error_is_redacted_even_when_optional(tmp_path, monkeypatch):
    path = tmp_path / 'rows.json'

    def denied(_):
        raise PermissionError(errno.EACCES, 'sensitive-value')

    monkeypatch.setattr(type(path), 'read_bytes', denied)
    with pytest.raises(ExportReadError) as exc:
        read_export_json(path, ROWS, optional=True)
    assert exc.value.kind == 'io'
    assert exc.value.errno == errno.EACCES
    assert 'sensitive-value' not in ''.join(traceback.format_exception(exc.value))


def test_decoder_limit_not_invalid_shape(tmp_path):
    path = tmp_path / 'rows.json'
    path.write_text('[' * 10000 + ']' * 10000)
    with pytest.raises(ExportReadError) as exc:
        read_export_json(path, ROWS)
    assert exc.value.kind == 'limit'


def test_nonempty_typed_result(tmp_path):
    path = tmp_path / 'rows.json'
    path.write_text('[{"text":"fixture"}]')
    assert read_export_json(path, ROWS) == [{'text': 'fixture'}]
