from contextlib import closing

import pytest

from tg_core.archive_store import apply_page, create_archive


def test_changed_observations_preserve_previous_text_and_provenance(tmp_path):
    with closing(create_archive(tmp_path / 'archive.sqlite')) as db:
        def page(before, after, rows, source, time):
            apply_page(db, 'a', 'p', before, after, rows, source=source, observed_at=time)

        page(None, 'one', [(7, 'A')], 'first', 100)
        page('one', 'two', [(7, 'A'), (7, 'B')], 'second', 101)
        assert db.execute('SELECT text, source, observed_at FROM messages').fetchall() == [('B', 'second', 101)]
        with pytest.raises(ValueError, match='invalid message row'):
            page('two', None, [(7, 'discarded'), (8, b'invalid')], 'failed', 102)
        page('two', None, [(7, 'B'), (7, 'A')], 'third', 101)
        assert db.execute('SELECT account, peer, message_id, text, source, observed_at FROM prior_observations ORDER BY sequence').fetchall() == [
            ('a', 'p', 7, 'A', 'first', 100), ('a', 'p', 7, 'B', 'second', 101)]
        assert db.execute('SELECT text, source, observed_at FROM messages').fetchall() == [('A', 'third', 101)]
