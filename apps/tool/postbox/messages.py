"""Compatibility imports; the implementation lives in tg_core.postbox."""

from tg_core.postbox.messages import (
    _MESSAGE_OPTIONAL_FIELDS as _MESSAGE_OPTIONAL_FIELDS,
    _METADATA_SUBSTRINGS as _METADATA_SUBSTRINGS,
    MESSAGE_FLAG_INCOMING as MESSAGE_FLAG_INCOMING,
    METADATA_STRINGS as METADATA_STRINGS,
    _looks_like_metadata as _looks_like_metadata,
    decode_message_flags as decode_message_flags,
    extract_text_from_message as extract_text_from_message,
    message_is_outgoing as message_is_outgoing,
    parse_message_key as parse_message_key,
    parse_messages_from_t7 as parse_messages_from_t7,
)
