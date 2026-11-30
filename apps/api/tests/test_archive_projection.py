import csv
import io
import json
from contextlib import closing

import pytest

from tg_core import offline_export, offline_search
from tg_core.archive_store import apply_page, create_archive


def test_selected_scope_projects_to_existing_offline_tools(tmp_path):
    from tg_core.archive_projection import project

    archive = tmp_path / 'history.sqlite'
    output = tmp_path / 'conversation.json'
    text = 'needle <example>'
    with closing(create_archive(archive)) as db:
        for account, peer, message in [('a', 'p', text), ('a', 'q', 'another peer'), ('b', 'p', 'another account')]:
            apply_page(db, account, peer, None, None, [(7, message)], source='synthetic', observed_at=100)
    project(archive, 'a', 'p', output)
    assert json.loads(output.read_text()) == [{'account': 'a', 'peer_id': 'p', 'message_id': 7, 'text': text,
                                              'source': 'synthetic', 'observed_at': 100}]
    assert output.stat().st_mode & 0o077 == 0
    index = tmp_path / 'search.sqlite'
    assert offline_search.build(index, [output]) == 1
    assert offline_search.search(index, 'needle', 10) == [{'source': str(output), 'offset': 0, 'text': text}]
    rows = offline_export.load_rows(output)
    html, md, sheet = (io.StringIO() for _ in range(3))
    offline_export.html_report(rows, html)
    offline_export.markdown_report(rows, md)
    offline_export.csv_report(rows, sheet)
    assert 'needle &lt;example&gt;' in html.getvalue()
    assert '    ' + text in md.getvalue()
    assert list(csv.DictReader(io.StringIO(sheet.getvalue())))[0]['text'] == text
    before = output.read_bytes()
    with pytest.raises(FileExistsError):
        project(archive, 'b', 'p', output)
    assert output.read_bytes() == before


def test_projection_requires_finished_backfill_of_selected_peer(tmp_path):
    from tg_core.archive_projection import project

    archive = tmp_path / 'archive.sqlite'
    output = tmp_path / 'report.json'
    with closing(create_archive(archive)) as db:
        apply_page(db, 'a', 'other', None, None, [], source='synthetic', observed_at=10)
        apply_page(db, 'a', 'p', None, 'older', [(2, 'newer')], source='synthetic', observed_at=10)
        with pytest.raises(ValueError, match='history import incomplete'):
            project(archive, 'a', 'p', output)
        assert not output.exists()
        apply_page(db, 'a', 'p', 'older', None, [(1, 'older')], source='synthetic', observed_at=11)
    project(archive, 'a', 'p', output)
    assert [r['message_id'] for r in json.loads(output.read_text())] == [1, 2]
