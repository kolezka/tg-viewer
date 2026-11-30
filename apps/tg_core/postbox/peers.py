"""Decode peer records."""

import re
import struct
from typing import Literal, Required, TypedDict


class PeerRow(TypedDict, total=False):
    id: Required[int]
    first_name: str
    last_name: str
    username: str
    phone: str
    title: str
    is_bot: bool
    _remote_peer_id_lo4: int
    _remote_peer_id_le8: int


def parse_peer_from_t2(key: int, value: bytes) -> PeerRow | None:
    """Parse peer info from t2 table.

    Postbox binary format uses tagged fields:
      String fields: 02 + tag(2b) + 04 + length(uint32 LE) + utf-8 string
      Phone field:   01 + 'p' + 04 + length(uint32 LE) + utf-8 string

    Bot detection: User records carry a `bi` (bot_info) field whose type tag
    is 0x05 (struct present) for bots and 0x0b (nil) for non-bot users.
    Channels and groups omit the field entirely. Verified across 84k peers
    in the live snapshot — clean signal, including bots with non-"bot"
    usernames like @stickers, @botfather, @gif, @gamee.
    """
    peer: PeerRow = {'id': key}

    if b'\x02\x62\x69\x05' in value:
        peer['is_bot'] = True
    elif b'\x02\x62\x69\x0b' in value:
        peer['is_bot'] = False

    # Tag -> field name mapping for 02-prefixed string fields
    field_map: dict[bytes, Literal['first_name', 'last_name', 'username']] = {
        b'fn': 'first_name',
        b'ln': 'last_name',
        b'un': 'username',
    }

    pos = 0
    val = value
    while pos < len(val) - 6:
        if val[pos] == 0x02:
            tag = val[pos + 1:pos + 3]
            if tag in field_map and val[pos + 3] == 0x04:
                if pos + 8 <= len(val):
                    strlen = struct.unpack('<I', val[pos + 4:pos + 8])[0]
                    if 0 < strlen < 500 and pos + 8 + strlen <= len(val):
                        try:
                            s = val[pos + 8:pos + 8 + strlen].decode('utf-8').strip()
                            if s:
                                peer[field_map[tag]] = s
                            pos += 8 + strlen
                            continue
                        except (UnicodeDecodeError, ValueError):
                            pass
        # Fields with 01 prefix: 01 + tag(1b) + 04 + length(uint32 LE) + string
        # 01 + 'p' = phone, 01 + 't' = title (channel/group name)
        elif val[pos] == 0x01 and pos + 2 < len(val) and val[pos + 2] == 0x04:
            tag_byte = val[pos + 1]
            if pos + 7 <= len(val):
                strlen = struct.unpack('<I', val[pos + 3:pos + 7])[0]
                if 0 < strlen < 500 and pos + 7 + strlen <= len(val):
                    try:
                        s = val[pos + 7:pos + 7 + strlen].decode('utf-8').strip()
                        if tag_byte == ord('p') and s and re.match(r'^\d{6,15}$', s):
                            peer['phone'] = s
                        elif tag_byte == ord('t') and s:
                            peer['title'] = s
                            if 'first_name' not in peer:
                                peer['first_name'] = s
                        pos += 7 + strlen
                        continue
                    except (UnicodeDecodeError, ValueError):
                        pass
        pos += 1

    # For secret chats (namespace=3): extract remote peer from 'r' field
    # Format: 01 72 01 <user_id as LE int32/int64>
    r_pos = value.find(b'\x01r\x01')
    if r_pos >= 0 and r_pos + 11 <= len(value):
        r_chunk = value[r_pos + 3:r_pos + 11]
        if len(r_chunk) >= 8:
            # Try 4-byte LE first, then 8-byte LE as composite PeerId
            lo4 = struct.unpack('<I', r_chunk[:4])[0]
            le8 = struct.unpack('<q', r_chunk[:8])[0]
            peer['_remote_peer_id_lo4'] = lo4
            peer['_remote_peer_id_le8'] = le8

    if len(peer) > 1:
        return peer
    return None
