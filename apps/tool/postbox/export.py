"""Orchestrate the per-account export."""

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .. import log_parser
from .fts import parse_messages_from_fts
from .media import build_media_catalog
from .messages import parse_messages_from_t7
from .peers import parse_peer_from_t2


def export_account(
    conn,
    account_id: str,
    output_dir: Path,
    backup_dir: Optional[Path] = None,
    log_events: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Export all data from one account database.

    `log_events` is the pre-parsed output of `log_parser.parse_logs_dir`
    against `<backup>/logs/`. Logs are shared across the whole backup, but
    cross-reference is per-account (we match each `encrypted_message`
    against the account's own t7 dump), so we accept the raw list here and
    deep-copy + annotate inside.
    """
    account_dir = output_dir / f"account-{account_id}"
    account_dir.mkdir(parents=True, exist_ok=True)

    result = {
        'account_id': account_id,
        'peers': 0,
        'messages_t7': 0,
        'messages_fts': 0,
    }

    # Step 1: Parse peers from t2
    print("  Parsing peers (t2)...")
    peers = {}
    try:
        rows = conn.execute('SELECT key, value FROM t2').fetchall()
        for key, value in rows:
            peer = parse_peer_from_t2(key, value)
            if peer:
                peers[peer['id']] = peer
        print(f"    Found {len(peers)} peers with names")
        result['peers'] = len(peers)
    except Exception as e:
        print(f"    Peer parsing error: {e}")

    # Save peers
    if peers:
        with open(account_dir / 'peers.json', 'w', encoding='utf-8') as f:
            json.dump(list(peers.values()), f, indent=2, ensure_ascii=False)

    # Step 2: Parse messages from t7
    print("  Parsing messages (t7)...")
    media_dir = None
    if backup_dir:
        media_dir = backup_dir / f"account-{account_id}" / "postbox" / "media"
        if not media_dir.is_dir():
            media_dir = None
    messages_t7 = parse_messages_from_t7(conn, peers, media_dir)
    media_count = sum(1 for m in messages_t7 if m.get('media'))
    print(f"    Extracted {len(messages_t7):,} messages from t7 ({media_count:,} with media)")
    result['messages_t7'] = len(messages_t7)

    # Save t7 messages
    if messages_t7:
        with open(account_dir / 'messages.json', 'w', encoding='utf-8') as f:
            json.dump(messages_t7, f, indent=2, ensure_ascii=False)

    # Step 2b: Cross-reference forensic log events against this account's t7.
    # Logs are shared across the backup so we receive them pre-parsed; the
    # cross-reference is per-account because only the local t7 rows tell us
    # whether a message survived. Deep-copy the event dicts before annotating
    # so a second account doesn't inherit the first account's `in_db` flags.
    if log_events is not None:
        per_account_events = [dict(ev) for ev in log_events]
        log_parser.cross_reference_with_messages(per_account_events, messages_t7)
        with open(account_dir / 'log_events.json', 'w', encoding='utf-8') as f:
            json.dump(per_account_events, f, indent=2, ensure_ascii=False)
        ghosts = sum(
            1 for ev in per_account_events
            if ev['event'] == 'encrypted_message' and ev.get('in_db') is False
        )
        print(
            f"    Log events: {len(per_account_events)} "
            f"({ghosts} ghost messages flagged)"
        )
        result['log_events'] = len(per_account_events)
        result['ghost_messages'] = ghosts

    # Step 3: Parse FTS messages
    print("  Parsing full-text search index (ft41)...")
    messages_fts = parse_messages_from_fts(conn)
    print(f"    Extracted {len(messages_fts):,} messages from FTS")
    result['messages_fts'] = len(messages_fts)

    if messages_fts:
        with open(account_dir / 'messages_fts.json', 'w', encoding='utf-8') as f:
            json.dump(messages_fts, f, indent=2, ensure_ascii=False)

    # Step 3b: Build media catalog (full scan of media/ directory)
    if media_dir and media_dir.is_dir():
        print("  Building media catalog...")
        catalog = build_media_catalog(media_dir, messages_t7)
        if catalog:
            with open(account_dir / 'media_catalog.json', 'w', encoding='utf-8') as f:
                json.dump(catalog, f, indent=2, ensure_ascii=False)
        result['media_files'] = len(catalog)

    # Step 3c: Build storage catalog (plaintext sidecar DBs — surfaces tombstones)
    if backup_dir is not None:
        from ..storage_db_parser import build_storage_catalog
        src_account_dir = backup_dir / f"account-{account_id}"
        try:
            storage_catalog = build_storage_catalog(src_account_dir, media_dir or Path())
        except Exception as e:
            print(f"    Storage catalog error: {e}")
            storage_catalog = []
        if storage_catalog:
            with open(account_dir / 'storage_catalog.json', 'w', encoding='utf-8') as f:
                json.dump(storage_catalog, f, indent=2, ensure_ascii=False)
        tombstones = sum(1 for e in storage_catalog if not e.get('on_disk'))
        print(f"    Storage catalog: {len(storage_catalog)} entries ({tombstones} tombstones)")
        result['storage_entries'] = len(storage_catalog)
        result['storage_tombstones'] = tombstones

    # Step 3d: History diff vs the previous parsed snapshot (run-vs-run drift).
    # Identifies messages that were in t7 last run but are gone now — independent
    # forensic signal alongside the in-process WAL detection.
    if backup_dir is not None:
        from .. import ghost_detector
        try:
            prev = ghost_detector.find_previous_snapshot(
                output_dir.resolve(), backup_dir.parent.parent.resolve()
            )
            if prev is not None and (prev / f"account-{account_id}" / "messages.json").exists():
                with open(prev / f"account-{account_id}" / "messages.json", encoding='utf-8') as fh:
                    prev_msgs = json.load(fh)
                history_diff = ghost_detector.diff_snapshots(prev_msgs, messages_t7)
                history_diff['previous_snapshot'] = str(prev)
                with open(account_dir / 'ghosts_history.json', 'w', encoding='utf-8') as f:
                    json.dump(history_diff, f, indent=2, ensure_ascii=False)
                print(
                    f"    History diff vs {prev.parent.name}: "
                    f"{len(history_diff['removed'])} removed, "
                    f"{len(history_diff['added'])} added, "
                    f"{len(history_diff['modified'])} modified"
                )
                result['history_removed'] = len(history_diff['removed'])
                result['history_added'] = len(history_diff['added'])
                result['history_modified'] = len(history_diff['modified'])
        except Exception as e:
            print(f"    History diff error: {e}")

    # Step 4: Create combined export, deduping FTS entries that already exist in
    # t7 and attributing each surviving FTS row to its peer.
    #
    # FTS `peer_ref` carries the *bare* peer id ("p<id>") without the namespace
    # hi-word, while t7 `peer_id` is the composite (namespace<<32 | id). Index
    # peers by both forms so a bare FTS ref resolves to the same composite id t7
    # uses: that lets dedup match across the namespace boundary AND lets
    # conversation grouping attribute FTS-only rows (the deleted-message gold)
    # to a real peer instead of a single 'unknown' bucket.
    peers_by_bare: Dict[int, Dict] = {}
    for pid, prec in peers.items():
        if isinstance(pid, int):
            peers_by_bare.setdefault(pid & 0xFFFFFFFF, prec)

    def _resolve_fts_peer(peer_ref: Any) -> Tuple[Optional[int], Optional[Dict]]:
        raw = str(peer_ref if peer_ref is not None else '').lstrip('p')
        try:
            bare = int(raw) if raw else None
        except ValueError:
            return None, None
        if bare is None:
            return None, None
        prec = peers.get(bare) or peers_by_bare.get(bare)
        return (prec['id'] if prec else bare), prec

    # Dedup key carries both the composite peer_id and its bare lower-32-bit
    # form so a bare FTS ref matches a namespaced t7 peer.
    seen = set()
    for m in messages_t7:
        if not m.get('text'):
            continue
        pid = m.get('peer_id')
        seen.add((pid, m['text']))
        if isinstance(pid, int):
            seen.add((pid & 0xFFFFFFFF, m['text']))

    fts_dedup = []
    for m in messages_fts:
        text = m.get('text', '')
        resolved_id, prec = _resolve_fts_peer(m.get('peer_ref'))
        if (resolved_id, text) in seen:
            continue
        enriched = dict(m)
        if resolved_id is not None:
            enriched['peer_id'] = resolved_id
        if prec:
            name_parts = [prec[k] for k in ('first_name', 'last_name') if prec.get(k)]
            if name_parts:
                enriched['peer_name'] = ' '.join(name_parts)
            if prec.get('username'):
                enriched['peer_username'] = prec['username']
        fts_dedup.append(enriched)
    all_messages = messages_t7 + fts_dedup

    all_messages.sort(key=lambda m: m.get('timestamp', 0), reverse=True)

    with open(account_dir / 'all_messages.json', 'w', encoding='utf-8') as f:
        json.dump(all_messages, f, indent=2, ensure_ascii=False)

    # Step 5: Group by conversation
    print("  Grouping into conversations...")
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

    # Save conversations index
    convo_index = [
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

    with open(account_dir / 'conversations_index.json', 'w', encoding='utf-8') as f:
        json.dump(convo_index, f, indent=2, ensure_ascii=False)

    # Save individual conversations
    convos_dir = account_dir / 'conversations'
    convos_dir.mkdir(exist_ok=True)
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
        with open(convos_dir / f'{safe_name}.json', 'w', encoding='utf-8') as f:
            json.dump(export_convo, f, indent=2, ensure_ascii=False)

    print(f"    {len(conversations)} conversations saved")
    print(f"    Total combined: {len(all_messages):,} messages")
    result['total_messages'] = len(all_messages)
    result['conversations'] = len(conversations)

    return result
