"""Read the full-text index."""

from typing import Literal, NotRequired, TypedDict


class FullTextRow(TypedDict):
    """SQLite references and extra data pass through without coercion."""

    fts_id: object
    peer_ref: object
    msg_ref: object
    text: str | bytes
    source: Literal["fts"]
    extra: NotRequired[object]


def parse_messages_from_fts(conn) -> list[FullTextRow]:
    """Parse messages from full-text search index (ft41_content)."""
    messages = []

    try:
        rows = conn.execute('SELECT id, c0, c1, c2, c3 FROM ft41_content WHERE c2 != ""').fetchall()
        for row_id, peer_ref, msg_ref, text, extra in rows:
            if not text or len(text.strip()) < 1:
                continue

            msg: FullTextRow = {
                'fts_id': row_id,
                'peer_ref': peer_ref,
                'msg_ref': msg_ref,
                'text': text.strip(),
                'source': 'fts'
            }
            if extra:
                msg['extra'] = extra
            messages.append(msg)

    except Exception as e:
        print(f"    FTS extraction error: {e}")

    return messages
