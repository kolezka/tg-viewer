"""Golden SHA-256 values from the synthetic account export at f00ba1b."""
import hashlib
import sqlite3
from contextlib import closing

import pytest

from tool.postbox.export import export_account


@pytest.mark.parametrize('populated', [False, True])
def test_conversation_artifact_bytes(tmp_path, populated):
    with closing(sqlite3.connect(':memory:')) as conn:
        conn.executescript('create table t2(key,value);create table t7(key,value);create table ft41_content(id,c0,c1,c2,c3);')
        if populated:
            for i, label in [(12, 'A.B'), (11, 'A B')]:
                conn.execute('insert into t2 values (?,?)', (i, b'\x02un\x04\x03\x00\x00\x00' + label.encode()))
                for j in (1, 2):
                    conn.execute('insert into ft41_content values(?,?,?,?,?)', (i*10+j, f'p{i}', str(j), f'Synthèse {j}', ''))
        export_account(conn, 'demo', tmp_path)
    account = tmp_path / 'account-demo'
    assert (account / 'conversations').is_dir()
    files = [account / 'conversations_index.json', *(account / 'conversations').iterdir()]
    actual = {p.relative_to(account).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    assert actual == EXPECTED[populated]


EXPECTED = {
    False: {'conversations_index.json': '4f53cda18c2baa0c0354bb5f9a3ecbe5ed12ab4d8e11ba873c2f11161202b945'},
    True: {
        'conversations_index.json': 'd60a63d1e10175e172ecda1c37f106d76d29ee2c404ee3caefe8b2491a8b90b3',
        'conversations/A_B-11.json': '33c15a31196bf32946aa3b9fd868d9468f96ea596245000dd872b8f1fea8e067',
        'conversations/A_B-12.json': 'a3a1a13593c47de435eeb2754ca4b16d79dda1c7e277180aed0c39dc3704b952',
    },
}


def test_projection_preserves_first_seen_order_for_ties():
    from tg_core.postbox.conversations import project_conversations

    rows = [{'peer_id': pid, 'peer_name': label, 'text': 'fixture'}
            for pid, label in [(12, 'A.B'), (11, 'A B')]]
    projection = project_conversations(rows)
    assert [row['peer_id'] for row in projection.index] == [12, 11]
    assert [filename for filename, _ in projection.details] == ['A_B-12.json', 'A_B-11.json']
