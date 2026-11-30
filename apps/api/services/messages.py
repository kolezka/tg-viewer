"""Query loaded messages data."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from api.models import Message, MessagesPage
from api.state import AppState

Row = dict[str, Any]


@dataclass(slots=True)
class Entry:
    row: Row
    account: str
    searchable: str


@dataclass
class MessageIndex:
    snapshot: Row
    entries: list[Entry]
    catalogs: dict[str, dict[str, Row]]

    @classmethod
    def build(cls, snapshot: Row, database: str, peers: set[str]) -> MessageIndex:
        entries = []
        catalogs = {}
        databases = snapshot.get('databases', {})
        for account in ([database] if database else databases):
            data = databases.get(account, {})
            catalogs[account] = {c['filename']: c for c in data.get('media_catalog', []) if c.get('filename')}
            fts = data.get('messages_fts', [])
            keys = set()
            for row in data.get('messages', []):
                pid = row.get('peer_id', '')
                if peers and str(pid) not in peers:
                    continue
                text = row.get('text', '')
                if fts and text:
                    keys.add((str(pid), text))
                    if isinstance(pid, int):
                        keys.add((str(pid & 0xffffffff), text))
                hay = ' '.join(str(row.get(k, '')) for k in ('text', 'peer_name', 'peer_username')).lower()
                entries.append(Entry(row, account, hay))
            refs = {'p' + p for p in peers}
            for item in fts:
                ref = str(item.get('peer_ref', ''))
                pid = ref.lstrip('p')
                text = item.get('text', '')
                if (refs and ref not in refs) or (pid, text) in keys:
                    continue
                row = dict(text=text, peer_id=pid, source='fts', fts_id=item.get('fts_id'),
                           msg_ref=item.get('msg_ref', ''), timestamp=0, outgoing=None)
                entries.append(Entry(row, account, text.lower()))
        def timestamp(entry: Entry):
            ts = entry.row.get('timestamp')
            return ts if isinstance(ts, (int, float)) else 0
        entries.sort(key=timestamp, reverse=True)
        return cls(snapshot, entries, catalogs)

    def materialize(self, entry: Entry) -> Message:
        row = dict(entry.row, _database=entry.account, _account=entry.account)
        if isinstance(row.get('media'), list) and row['media']:
            media = []
            for item in row['media']:
                if isinstance(item, dict) and (cat := self.catalogs[entry.account].get(item.get('filename') or '')):
                    item = dict(item, media_type=item.get('media_type') or cat.get('media_type'),
                                mime_type=item.get('mime_type') or cat.get('mime_type'))
                media.append(item)
            row['media'] = media
        return Message(**row)


def list_messages(state: AppState, *, page: int, per_page: int, database: str, search: str,
                  peer_id: str) -> MessagesPage:
    snapshot = state.telegram_data
    if database or peer_id:
        # Deduplication depends on the selected peers, not just the final rows.
        index = MessageIndex.build(snapshot, database, set(peer_id.split(',')) if peer_id else set())
    else:
        with state._message_lock:
            index = state._message_index
            if index is None or index.snapshot is not snapshot:
                index = state._message_index = MessageIndex.build(snapshot, '', set())
    needle = search.lower()
    entries = index.entries
    if needle:
        entries = [e for e in entries if needle in e.searchable]
    start = (page - 1) * per_page
    total = len(entries)
    return MessagesPage(messages=[index.materialize(e) for e in entries[start:start + per_page]],
                        total=total, page=page, per_page=per_page,
                        total_pages=(total + per_page - 1) // per_page if per_page else 1)
