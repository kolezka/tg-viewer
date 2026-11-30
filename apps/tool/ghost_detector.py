"""Compatibility imports for the read-only library implementation."""

from tg_core.ghost_detector import (
    message_key as message_key,
    _index_by_key as _index_by_key,
    _row as _row,
    diff_snapshots as diff_snapshots,
    find_previous_snapshot as find_previous_snapshot,
    _load_messages as _load_messages,
    compare_snapshots as compare_snapshots,
    _DIFF_FIELDS as _DIFF_FIELDS,
)
