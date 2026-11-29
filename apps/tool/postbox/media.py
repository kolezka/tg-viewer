"""Compatibility imports; the implementation lives in tg_core.postbox."""

from tg_core.postbox.media import (
    MIME_SIGNATURES as MIME_SIGNATURES,
    build_media_catalog as build_media_catalog,
    build_media_index as build_media_index,
    classify_media_type as classify_media_type,
    detect_mime_type as detect_mime_type,
    extract_media_refs as extract_media_refs,
    resolve_media_files as resolve_media_files,
)
