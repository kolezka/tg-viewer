"""Decode message records."""

import struct
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, TypeVar

from tg_core.models import Message

from .media import build_media_index, extract_media_refs, resolve_media_files

METADATA_STRINGS = frozenset({
    '_rawValue', 'entities', 'src', 'content', 'discriminator',
    'fileId', 'title', 'slug', 'innerColor', 'outerColor',
    'patternColor', 'textColor', 'patternFileId',
    'uns', 'sth', 'clclr', 'nclr', 'bgem', 'pclr', 'pgem',
    'ssc', 'vfid', 'emjs', 'biri', 'fl',
})

# Metadata field names that indicate serialized Postbox data when found as substrings
_METADATA_SUBSTRINGS = (
    '_rawValue', 'entities', 'channelId', 'fileId', 'discriminator',
    'patternColor', 'textColor', 'innerColor', 'outerColor',
    'patternFileId', 'bubbleUpEmojiOrStickersets', 'cidbubbleUp',
)


def _looks_like_metadata(text: str) -> bool:
    """Return True if text looks like serialized metadata, not a real message."""
    stripped = text.strip()
    if stripped in METADATA_STRINGS:
        return True
    # Filter short strings that are just field tags with padding
    if len(stripped) < 4 and not any(c.isalpha() for c in stripped):
        return True
    # Text containing null bytes is binary data, not a real message
    if '\x00' in stripped:
        return True
    # Check for metadata field names embedded in binary-mixed text
    for substr in _METADATA_SUBSTRINGS:
        if substr in stripped:
            return True
    return False


def extract_text_from_message(value: bytes) -> Optional[str]:
    """Extract message text from t7 serialized value.

    Postbox uses length-prefixed strings in little-endian uint32 format.
    The main message text is typically the longest printable string found
    in the first 100 bytes of the value, excluding known metadata fields.
    """
    best_text = None
    best_len = 0

    for offset in range(4, min(100, len(value) - 4)):
        try:
            strlen = struct.unpack('<I', value[offset:offset + 4])[0]
        except struct.error:
            continue

        if strlen < 2 or strlen > 100000 or offset + 4 + strlen > len(value):
            continue

        try:
            decoded = value[offset + 4:offset + 4 + strlen].decode('utf-8')
        except (UnicodeDecodeError, ValueError):
            continue

        printable_count = sum(1 for c in decoded if c.isprintable() or c in '\n\r\t')
        if printable_count / max(len(decoded), 1) < 0.5:
            continue

        stripped = decoded.strip()
        if _looks_like_metadata(stripped):
            continue

        if len(stripped) > best_len:
            best_text = stripped
            best_len = len(stripped)

    return best_text


def parse_message_key(key: bytes) -> Dict[str, Any]:
    """Parse t7 message key (20 bytes).

    Format: namespace_hi(4b BE) + peer_id_lo(4b BE) + padding(4b) + timestamp(4b BE) + msg_tag(4b BE)
    - Bytes 0-7: peer_id as big-endian int64
    - Bytes 8-11: zero padding
    - Bytes 12-15: Unix timestamp (big-endian uint32)
    - Bytes 16-19: message namespace/tag
    """
    result = {}
    if len(key) >= 8:
        result['peer_id'] = struct.unpack('>q', key[:8])[0]
    if len(key) >= 16:
        ts = struct.unpack('>I', key[12:16])[0]
        if 1000000000 < ts < 2000000000:
            result['timestamp'] = ts
    if len(key) >= 20:
        result['namespace'] = struct.unpack('>I', key[16:20])[0]
    return result


# Postbox MessageFlags bit (Message.swift): set on messages received from the
# peer, clear on messages sent by the local user.
MESSAGE_FLAG_INCOMING = 0x04

# MessageDataFlags optional fields, in serialization order, with the byte size
# each writes when its bit is set in the dataFlags byte (MessageHistoryTable.swift).
_MESSAGE_OPTIONAL_FIELDS = (
    (0x01, 8),  # hasGloballyUniqueId -> Int64
    (0x02, 4),  # hasGlobalTags       -> UInt32
    (0x04, 8),  # hasGroupingKey      -> Int64
    (0x08, 4),  # hasGroupInfo        -> UInt32 (stableId)
    (0x10, 4),  # hasLocalTags        -> UInt32
    (0x20, 8),  # hasThreadId         -> Int64
)


def decode_message_flags(value: bytes) -> Optional[int]:
    """Decode the Postbox MessageFlags UInt32 from a serialized t7 message value.

    Layout (MessageHistoryTable.swift justInsertMessage):
        type Int8 (1) | stableId UInt32 (4) | stableVersion UInt32 (4) |
        dataFlags Int8 (1) | <optional fields per dataFlags bits> |
        flags UInt32 | tags UInt32

    The optional block between `dataFlags` (offset 9) and `flags` is
    variable-length, so the flags field is at offset 10 only when dataFlags == 0.
    Earlier builds hardcoded offset 10 and therefore read direction from random
    id bytes for every message carrying a globallyUniqueId, threadId, grouping
    key, etc. — mixing sent and received messages.

    Returns the MessageFlags value, or None if the value is too short to contain it.
    """
    if len(value) < 14:
        return None
    offset = 10
    data_flags = value[9]
    for bit, size in _MESSAGE_OPTIONAL_FIELDS:
        if data_flags & bit:
            offset += size
    if offset + 4 > len(value):
        return None
    return struct.unpack('<I', value[offset:offset + 4])[0]


def message_is_outgoing(peer_id: int, value: bytes) -> bool:
    """Decide whether a t7 message was sent by the local user (vs received).

    Channels/broadcast (peer hi-word == 2) are stored from the subscriber's
    perspective and treated as incoming. Everything else (users, bots, groups,
    secret chats) reads the authoritative MessageFlags.Incoming bit, decoded at
    the correct, dataFlags-dependent offset.
    """
    hi = (peer_id >> 32) & 0xFFFFFFFF
    if hi == 2:
        return False
    flags = decode_message_flags(value)
    if flags is None:
        return False
    return not bool(flags & MESSAGE_FLAG_INCOMING)


_Row = TypeVar('_Row')


def read_messages_from_t7(
    conn, peers: Dict[int, Dict], media_dir: Optional[Path] = None
) -> list[Message]:
    """Return the existing validated message records, without serializing them."""
    return _read_messages(conn, peers, media_dir, lambda msg: msg)


def parse_messages_from_t7(
    conn, peers: Dict[int, Dict], media_dir: Optional[Path] = None
) -> List[Dict[str, Any]]:
    """Compatibility adapter. Keep serialization inside the per-row error boundary."""
    return _read_messages(conn, peers, media_dir, lambda msg: msg.model_dump(exclude_unset=True))


def _read_messages(conn, peers: Dict[int, Dict], media_dir: Optional[Path], emit: Callable[[Message], _Row]) -> list[_Row]:
    messages: list[_Row] = []
    batch_size = 10000

    media_index = build_media_index(media_dir) if media_dir else set()
    if media_index:
        print(f"    Media index: {len(media_index)} files")

    # Keyset pagination on rowid. LIMIT/OFFSET re-scans every skipped row each
    # batch (O(n^2) on 100k+ message tables); `rowid > last` is linear.
    last_rowid = 0
    processed = 0
    parse_errors = 0
    while True:
        rows = conn.execute(
            'SELECT rowid, key, value FROM t7 '
            'WHERE length(value) > 20 AND rowid > ? ORDER BY rowid LIMIT ?',
            (last_rowid, batch_size),
        ).fetchall()

        if not rows:
            break

        for rowid, key, value in rows:
            last_rowid = rowid
            processed += 1
            # One malformed row must never abort the whole account export — a
            # single bad serialized value used to take down all 100k+ messages.
            try:
                if len(key) < 16:
                    continue

                key_info = parse_message_key(key)
                peer_id = key_info.get('peer_id')
                if not peer_id:
                    continue

                text = extract_text_from_message(value)
                media = resolve_media_files(extract_media_refs(value), media_index) if media_index else []

                # For media-only messages, clear garbage text (binary noise)
                if text:
                    printable = sum(1 for c in text if c.isprintable() or c in '\n\r\t')
                    if printable / max(len(text), 1) < 0.5:
                        text = None

                # Skip messages with no text and no media
                if not text and not media:
                    continue

                # Direction from the authoritative Postbox MessageFlags.Incoming
                # bit, decoded at its real (dataFlags-dependent) offset. See
                # decode_message_flags / message_is_outgoing. This also covers
                # secret chats correctly — their value byte 10 is a random id
                # byte, which is exactly why the prior byte-10 heuristic mixed
                # sent/received messages.
                is_outgoing = message_is_outgoing(peer_id, value)

                msg = {
                    'peer_id': peer_id,
                    'text': text or '',
                    'outgoing': is_outgoing,
                }

                if media:
                    msg['media'] = media

                timestamp = key_info.get('timestamp')
                if timestamp:
                    msg['timestamp'] = timestamp
                    msg['date'] = datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()

                peer_info = peers.get(peer_id)

                if peer_info:
                    name_parts = []
                    if 'first_name' in peer_info:
                        name_parts.append(peer_info['first_name'])
                    if 'last_name' in peer_info:
                        name_parts.append(peer_info['last_name'])
                    if name_parts:
                        msg['peer_name'] = ' '.join(name_parts)
                    if 'username' in peer_info:
                        msg['peer_username'] = peer_info['username']

                    # For secret chats: resolve remote peer name
                    hi = (peer_id >> 32) & 0xFFFFFFFF
                    if hi == 3 and not msg.get('peer_name'):
                        remote_id = peer_info.get('_remote_peer_id_lo4')
                        remote_le8 = peer_info.get('_remote_peer_id_le8')
                        remote_peer = peers.get(remote_id) if remote_id else None
                        if not remote_peer and remote_le8:
                            remote_peer = peers.get(remote_le8)
                        if remote_peer:
                            rname = remote_peer.get('first_name', '')
                            if 'last_name' in remote_peer:
                                rname += ' ' + remote_peer['last_name']
                            msg['peer_name'] = rname.strip()
                            if 'username' in remote_peer:
                                msg['peer_username'] = remote_peer['username']
                            msg['secret_chat'] = True

                messages.append(emit(Message.model_validate(msg)))
            except Exception as e:
                parse_errors += 1
                if parse_errors <= 5:
                    print(f"    t7 row parse error (rowid {rowid}): {e}")
                continue

        if processed % 50000 == 0:
            print(f"    Processed {processed:,} rows, {len(messages):,} messages extracted...")

    if parse_errors:
        print(f"    Skipped {parse_errors:,} unparseable t7 row(s)")

    return messages
