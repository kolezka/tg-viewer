import json
from pathlib import Path
import subprocess
import sys

import pytest


MODULE = Path(__file__).resolve().parents[2] / 'tg_core' / 'offline_search.py'


def cli(*args):
    return subprocess.run([sys.executable, str(MODULE), *map(str, args)], capture_output=True, text=True)


def test_search_selected_arrays(tmp_path):
    first, second, db = (tmp_path / name for name in ('a.json', 'b.json', 'index.db'))
    first.write_text('[{"text":"not this"},{"text":"Paper lantern"}]')
    second.write_text('[{"text":"Fold a PAPER lantern"}]')
    (tmp_path / 'unselected.json').write_text('[{"text":"Paper lantern"}]')
    built = cli('build', db, first, second)
    assert built.returncode == 0, built.stderr
    hits = cli('search', db, 'paper lantern')
    assert hits.returncode == 0, hits.stderr
    assert sorted(json.loads(hits.stdout), key=lambda h: h['source']) == [
        {'source': str(first), 'offset': 1, 'text': 'Paper lantern'},
        {'source': str(second), 'offset': 0, 'text': 'Fold a PAPER lantern'},
    ]
    assert json.loads(cli('search', db, 'paper OR missing').stdout) == []
    assert len(json.loads(cli('search', db, 'lantern', '--limit', '1').stdout)) == 1


@pytest.mark.parametrize('bad', ['', '{}', '[false]', '[{}]', '[{"text":null}]', '[{"text":"x","n":NaN}]'])
def test_invalid_is_not_empty(tmp_path, bad):
    source, db = tmp_path / 'source.json', tmp_path / 'index.db'
    source.write_text(bad)
    result = cli('build', db, source)
    assert result.returncode != 0 and str(source) in result.stderr
    assert not db.exists()
    source.write_text('[]')
    assert cli('build', db, source).returncode == 0
    assert json.loads(cli('search', db, 'absent').stdout) == []


def test_preserve_existing_paths(tmp_path):
    source, db = tmp_path / 'source.json', tmp_path / 'index.db'
    source.write_text('[{"text":"a"}]')
    db.write_bytes(b'existing output')
    for target in (source, db):
        result = cli('build', target, source)
        assert result.returncode != 0 and 'exist' in result.stderr.lower()
    assert source.read_text() == '[{"text":"a"}]'
    assert db.read_bytes() == b'existing output'
    missing = tmp_path / 'missing'
    assert cli('search', missing, 'a').returncode != 0
    assert not missing.exists()
