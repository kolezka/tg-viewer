"""Fixed synthetic vectors. Their provenance and scope are documented beside them."""
import json
from pathlib import Path

from tg_core.postbox.messages import decode_message_flags, message_is_outgoing, parse_message_key
from tg_core.postbox.peers import parse_peer_from_t2
from tg_core.storage_db_parser import decode_t15_value


FIXTURES = Path(__file__).parent / 'fixtures' / 'postbox-synthetic'
EXPECTED = json.loads((FIXTURES / 'expected.json').read_text(encoding='utf-8'))


def blob(name):
    return bytes.fromhex((FIXTURES / name).read_text(encoding='ascii'))


def test_peer_utf8_byte_length_and_nil_bot_info():
    assert parse_peer_from_t2(258, blob('peer.hex')) == EXPECTED['peer']


def test_key_under_current_layout_assumption():
    assert parse_message_key(blob('message-key.hex')) == EXPECTED['message_key']


def test_message_header_skips_optional_tags_before_flags():
    header = blob('message-header.hex')
    assert {'flags': decode_message_flags(header), 'is_outgoing': message_is_outgoing(258, header)} == EXPECTED['message_header']


def test_storage_size_follows_status_byte():
    name, size = decode_t15_value(blob('storage.hex'))
    assert {'filename': name, 'size_bytes': size} == EXPECTED['storage']
