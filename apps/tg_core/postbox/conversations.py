"""Project already ordered export rows into conversation index and detail records."""
import re
from dataclasses import dataclass
from typing import Any, TypedDict


class ConversationHeader(TypedDict):
    peer_id: int | str | None
    all_peer_ids: list[int | str]
    peer_name: str | None
    peer_username: str | None
    message_count: int


class ConversationIndexRow(ConversationHeader):
    first_message: str | None
    last_message: str | None


class ConversationMessage(TypedDict):
    text: str
    date: str
    timestamp: int | float


class ConversationDetail(ConversationHeader):
    messages: list[ConversationMessage]


@dataclass
class ConversationProjection:
    index: list[ConversationIndexRow]
    details: list[tuple[str, ConversationDetail]]


def project_conversations(all_messages: list[dict[str, Any]]) -> ConversationProjection:
    conversations = {}
    for msg in all_messages:
        peer_key = msg.get('peer_username') or msg.get('peer_name') or str(msg.get('peer_id', 'unknown'))
        if peer_key not in conversations:
            conversations[peer_key] = {
                'peer_id': msg.get('peer_id'),
                'all_peer_ids': set(),
                'peer_name': msg.get('peer_name'),
                'peer_username': msg.get('peer_username'),
                'message_count': 0,
                'messages': [],
            }
        mid = msg.get('peer_id')
        if mid is not None:
            conversations[peer_key]['all_peer_ids'].add(mid)
        conversations[peer_key]['message_count'] += 1
        conversations[peer_key]['messages'].append({
            'text': msg['text'],
            'date': msg.get('date', ''),
            'timestamp': msg.get('timestamp', 0),
        })

    # Sort conversations by message count
    sorted_convos = sorted(conversations.values(), key=lambda c: c['message_count'], reverse=True)

    # Keep index order aligned with the detail records.
    convo_index: list[ConversationIndexRow] = [
        {
            'peer_id': c['peer_id'],
            'all_peer_ids': sorted(c['all_peer_ids']),
            'peer_name': c['peer_name'],
            'peer_username': c['peer_username'],
            'message_count': c['message_count'],
            'first_message': c['messages'][-1]['date'] if c['messages'] else None,
            'last_message': c['messages'][0]['date'] if c['messages'] else None,
        }
        for c in sorted_convos
    ]

    details: list[tuple[str, ConversationDetail]] = []
    for convo in sorted_convos:
        export_convo = {**convo, 'all_peer_ids': sorted(convo['all_peer_ids'])}
        pid = convo.get('peer_id')
        label = convo.get('peer_username') or convo.get('peer_name') or (
            str(pid) if pid is not None else 'unknown'
        )
        safe_name = re.sub(r'[^\w\-]', '_', str(label))[:80]
        # Suffix with peer_id so two distinct peers whose names sanitize to the
        # same string don't overwrite each other's file.
        if pid is not None:
            safe_name = f"{safe_name}-{pid}"
        details.append((f'{safe_name}.json', export_convo))
    return ConversationProjection(convo_index, details)
