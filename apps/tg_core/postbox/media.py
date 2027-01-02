"""Resolve media references and build the export catalog."""

import mimetypes
import os
import re
import struct
from pathlib import Path
from typing import Any, Dict, List, Tuple

from tg_core.media_cipher import MediaKey, MediaLockedError, open_media
from tg_core.models import MediaItem

MIME_SIGNATURES = [
    (b'\xff\xd8\xff', 'image/jpeg'),
    (b'\x89PNG\r\n\x1a\n', 'image/png'),
    (b'GIF87a', 'image/gif'),
    (b'GIF89a', 'image/gif'),
    (b'\x1a\x45\xdf\xa3', 'video/webm'),
    (b'OggS', 'audio/ogg'),
    (b'\xff\xfb', 'audio/mpeg'),
    (b'\xff\xf3', 'audio/mpeg'),
    (b'\xff\xf2', 'audio/mpeg'),
    (b'ID3', 'audio/mpeg'),
    (b'%PDF', 'application/pdf'),
    (b'\x1f\x8b', 'application/gzip'),
]


def detect_mime_type(filepath: Path, media_key: MediaKey | None = None) -> str:
    """Detect MIME type from file magic bytes.

    Telegram caches a lot of media without explicit filename suffixes —
    Lottie stickers go in as gzip(JSON) with no `.tgs` extension, SVG
    icons go in as gzip(XML), macOS app icons as `icns`. We peek inside
    these wrappers so the catalog doesn't misclassify them as documents.
    """
    try:
        with open_media(filepath, media_key) as f:
            header = f.read(12)
    except (OSError, MediaLockedError):
        return 'application/octet-stream'

    # Gzip wrapper: decompress a slice to identify the real format.
    if header[:2] == b'\x1f\x8b':
        try:
            import gzip
            with open_media(filepath, media_key) as raw, gzip.open(raw, 'rb') as gh:
                inner = gh.read(256)
            stripped = inner.lstrip()
            # Lottie / TGS animated stickers — JSON object with the
            # frame-rate / in-point / out-point triple, often (but not
            # always) tagged with "tgs":.
            if (b'"tgs":' in inner) or (
                stripped[:1] == b'{'
                and b'"fr":' in inner
                and b'"ip":' in inner
                and b'"op":' in inner
            ):
                return 'application/x-tgsticker'
            # SVG (Telegram caches sticker pack thumbnails as gzipped SVG)
            if b'<svg' in inner or stripped[:5] == b'<?xml':
                return 'image/svg+xml'
        except Exception:
            pass
        return 'application/gzip'

    return detect_mime_header(header)


def detect_mime_header(header: bytes) -> str:
    """Classify the first 12 bytes without reopening a file or unpacking it."""
    # macOS icon resource (.icns): app/sticker pack icons cached by Telegram.
    # The IconUtilities embed PNGs inside; treat the whole file as image.
    if header[:4] == b'icns':
        return 'image/icns'

    for sig, mime in MIME_SIGNATURES:
        if header.startswith(sig):
            return mime

    # RIFF container: check for WEBP at offset 8
    if header[:4] == b'RIFF' and len(header) >= 12 and header[8:12] == b'WEBP':
        return 'image/webp'

    # ftyp container (MP4/M4A/MOV): check subtype at offset 8
    if len(header) >= 12 and header[4:8] == b'ftyp':
        subtype = header[8:12]
        if subtype == b'M4A ':
            return 'audio/mp4'
        return 'video/mp4'

    return 'application/octet-stream'


def classify_media_type(mime: str, filename: str) -> str:
    """Classify a file into a media type category."""
    if mime == 'application/x-tgsticker' or '-tgs' in filename or filename.endswith('.tgs'):
        return 'sticker'
    if mime.startswith('image/gif'):
        return 'gif'
    if mime.startswith('image/'):
        # WebP files cached by Telegram are almost always static stickers
        # (real photos are stored as JPEG via the photo-size pipeline).
        # SVG and icns files are sticker-pack/app-icon assets, not user photos.
        if mime == 'image/webp' and 'photo-size' not in filename:
            return 'sticker'
        if mime in ('image/svg+xml', 'image/icns'):
            return 'sticker'
        return 'photo'
    if mime.startswith('video/'):
        return 'video'
    if mime.startswith('audio/'):
        return 'audio'
    return 'document'


def extract_media_refs(value: bytes) -> List[Dict[str, Any]]:
    """Extract media file references from a serialized message/media value.

    Telegram serializes file references in two encodings, both of which appear
    in t7 message values and t6 media metadata:

    1. Int64 form (regular chats):
         01 69 01 <8b LE file_id>
       Adjacent fields hold dc_id (`01 64 00 <4b LE>`) and dimensions
       (`02 64 78/79 00 <4b LE>`).

    2. Bytes-blob form (t6 entries; secret chats; newer message variants):
         01 69 0a 0c <4b BE dc_id> <4b zero pad> <8b LE file_id>
       This is a length-prefixed bytes field where the embedded blob carries
       the dc_id and file_id together. Older parser builds missed this and
       therefore failed to link any secret-chat media to its on-disk file.

    3. Cloud-resource form — by far the most common (field `f` inside an `s`
       container), which every cloud photo/document in a regular chat uses:
         01 73 0b 01 66 01 <8b LE file_id>
       Forms 1 and 2 alone linked 1.2% of a 14k-file backup: form 1's `01 69 01`
       marker mostly matches random byte alignments, and its ids never hit disk.
       Derived by locating known on-disk file_ids inside real t7 blobs and
       histogramming the preceding bytes — `01 66 01` preceded 376,594 of them.

    Returns a deduplicated list with keys: file_id, dc_id, width, height.
    """
    refs = []

    def _add(file_id: int, dc_id: int, w: int = 0, h: int = 0) -> None:
        if file_id == 0:
            return
        # A genuine file_id is a full-width 64-bit value. Ids whose low 32 bits
        # are all zero (0x12_00000000 and friends) are a small integer read from
        # a misaligned offset — an artifact of scanning for short byte markers,
        # never something Telegram put on disk.
        if not (file_id & 0xFFFFFFFF):
            return
        if any(r['file_id'] == file_id for r in refs):
            return
        ref = {'file_id': file_id, 'dc_id': dc_id}
        if w:
            ref['width'] = w
        if h:
            ref['height'] = h
        refs.append(ref)

    def _scan_dimensions(idx: int) -> tuple:
        """Look up dx/dy Int32 fields in a 80-byte window around idx."""
        window = value[max(0, idx - 80):min(len(value), idx + 80)]
        w = h = 0
        dx = window.find(b'\x02\x64\x78\x00')
        if 0 <= dx and dx + 8 <= len(window):
            w = struct.unpack('<I', window[dx + 4:dx + 8])[0]
            if w > 10000:
                w = 0
        dy = window.find(b'\x02\x64\x79\x00')
        if 0 <= dy and dy + 8 <= len(window):
            h = struct.unpack('<I', window[dy + 4:dy + 8])[0]
            if h > 10000:
                h = 0
        return w, h

    # --- Form 1: Int64 file_id with separate dc_id ---
    pos = 0
    while pos < len(value) - 10:
        idx = value.find(b'\x01\x69\x01', pos)
        if idx < 0:
            break
        if idx + 11 > len(value):  # marker too close to EOF for a full int64
            break
        file_id = struct.unpack('<q', value[idx + 3:idx + 11])[0]
        if file_id == 0:
            pos = idx + 11
            continue

        dc_id = 0
        window = value[max(0, idx - 80):min(len(value), idx + 80)]
        d_pos = window.find(b'\x01\x64\x00')
        if 0 <= d_pos and d_pos + 7 <= len(window):
            dc_id = struct.unpack('<I', window[d_pos + 3:d_pos + 7])[0]
            if dc_id > 10:
                dc_id = 0

        w, h = _scan_dimensions(idx)
        _add(file_id, dc_id, w, h)
        pos = idx + 11

    # --- Form 2: Bytes-blob form (i Bytes 0x0c) ---
    # Pattern: 01 69 0a 0c <dc_id 4 BE> <3b pad> <file_id 8 LE>
    # The file_id is *signed* int64 — outgoing secret-chat local refs use
    # negative ids (e.g. -1155884980421330152 → local-file--1155884980421330152
    # on disk). Verified empirically against:
    #   • xan-lover incoming `secret-file-5809961205153930870-4`
    #   • czarnetlo outgoing `local-file--1155884980421330152`
    # Earlier versions read file_id at idx+12, which is off by one and yielded
    # nonsense ids that never matched disk — the incoming xan-lover case still
    # worked only because Form 1 (`01 69 01`) also fired with the right id.
    pos = 0
    while pos < len(value) - 18:
        idx = value.find(b'\x01\x69\x0a\x0c', pos)
        if idx < 0:
            break
        if idx + 19 > len(value):
            break
        try:
            dc_id = struct.unpack('>I', value[idx + 4:idx + 8])[0]
            file_id = struct.unpack('<q', value[idx + 11:idx + 19])[0]
        except struct.error:
            pos = idx + 4
            continue

        # File IDs are large 64-bit numbers; small values here are just
        # random byte alignments. The dc_id sanity is loose — resolve()
        # will iterate DCs anyway if our guess doesn't match disk.
        if abs(file_id) > 1_000_000_000:
            if not (1 <= dc_id <= 10):
                dc_id = 0
            w, h = _scan_dimensions(idx)
            _add(file_id, dc_id, w, h)
        pos = idx + 4

    # --- Form 3: cloud-resource field `f` (01 66 01 + int64 LE) ---
    # dc_id is not adjacent here, so leave it at 0 and let resolve_media_files
    # sweep DCs 1..10 against the on-disk index.
    pos = 0
    while pos < len(value) - 10:
        idx = value.find(b'\x01\x66\x01', pos)
        if idx < 0 or idx + 11 > len(value):
            break
        try:
            file_id = struct.unpack('<q', value[idx + 3:idx + 11])[0]
        except struct.error:
            pos = idx + 3
            continue
        if abs(file_id) > 1_000_000_000:
            w, h = _scan_dimensions(idx)
            _add(file_id, 0, w, h)
        pos = idx + 11

    return refs


def resolve_media_files(refs: List[Dict], media_index: set) -> List[Dict[str, Any]]:
    """Resolve media refs to actual filenames on disk.

    Telegram caches media under five naming schemes depending on origin:
      • `telegram-cloud-photo-size-{dc}-{fid}-{suffix}` — multi-size cloud photos
      • `telegram-cloud-document-{dc}-{fid}`           — cloud documents
      • `telegram-cloud-document-size-{dc}-{fid}-{s}`  — that document's preview,
                                                        tried last: when Telegram
                                                        has purged the full file
                                                        the preview is the only
                                                        surviving copy (231 such
                                                        orphans in the reference
                                                        backup, 133 of them still
                                                        referenced by a message)
      • `secret-file-{fid}-{dc}[.ext]`                 — secret-chat E2E media
                                                        (incoming from peer)
      • `local-file-{fid}` / `local-file--{abs}`       — outgoing photos before
                                                        upload completes (and
                                                        often kept after); the
                                                        signed file_id appears
                                                        as `local-file--<abs>`
                                                        when negative

    Secret chat media uses a flipped dc/fid order and an optional extension
    suffix (`.jpg`, `.mp3`, etc.). We try each scheme in turn; if dc_id was
    not pinned during extraction we sweep DCs 1..10. local-file is dc-less.
    """
    resolved = []
    # Largest first, so a message points at the best copy on disk. `p`/`u` are
    # rarer variants that also occur in real caches.
    photo_suffixes = ['y', 'x', 'w', 'm', 'c', 's', 'a', 'b', 'p', 'u']
    # Common extensions Telegram appends to secret-file caches (and the
    # bare-no-extension form which is most common).
    secret_ext_suffixes = ['', '.jpg', '.mp4', '.mp3', '.webm', '.ogg', '.png']

    def _try_dc(fid, dc):
        for suffix in photo_suffixes:
            cand = f"telegram-cloud-photo-size-{dc}-{fid}-{suffix}"
            if cand in media_index:
                return cand
        cand = f"telegram-cloud-document-{dc}-{fid}"
        if cand in media_index:
            return cand
        for ext in secret_ext_suffixes:
            cand = f"secret-file-{fid}-{dc}{ext}"
            if cand in media_index:
                return cand
        # Last resort: the document's preview. Only reached when the full file
        # is absent, so a live document is never shadowed by its own stub.
        for suffix in photo_suffixes:
            cand = f"telegram-cloud-document-size-{dc}-{fid}-{suffix}"
            if cand in media_index:
                return cand
        return None

    def _try_local(fid):
        # Outgoing local files don't use dc_id. Negative ids are rendered
        # with a double dash because the dash is both a separator and part
        # of the negative sign: local-file--1155884980421330152.
        if fid < 0:
            cand = f"local-file--{abs(fid)}"
        else:
            cand = f"local-file-{fid}"
        return cand if cand in media_index else None

    for ref in refs:
        fid = ref['file_id']
        dc = ref.get('dc_id', 0)
        matched = _try_dc(fid, dc) if dc else None

        if not matched:
            for try_dc in range(1, 11):
                matched = _try_dc(fid, try_dc)
                if matched:
                    break

        if not matched:
            matched = _try_local(fid)

        if matched:
            entry = dict(ref)
            entry['filename'] = matched
            resolved.append(entry)

    return resolved


def build_media_index(media_dir: Path) -> set:
    """Build a set of media filenames for fast lookup."""
    if not media_dir.is_dir():
        return set()
    index = set()
    for f in media_dir.iterdir():
        if f.is_file() and not f.name.endswith('_partial.meta') and not f.name.endswith('_partial'):
            index.add(f.name)
    return index


def read_media_catalog(
    media_dir: Path,
    messages: List[Dict[str, Any]],
    media_key: MediaKey | None = None,
) -> list[MediaItem]:
    """Build a full media catalog by scanning the media directory.

    Cross-references files against parsed messages to link media to conversations.
    Returns a list of catalog entries with MIME type, size, dimensions, and linkage.
    """
    if not media_dir.is_dir():
        return []

    # Telegram stores a low-resolution preview of every cloud document next to
    # the document itself (`-size-` infix, ~3 KB against ~75 KB). Listing both
    # made 5,077 of 14,457 gallery items 3 KB stubs. Fold each preview into its
    # full file's `thumbnail`; keep only the ones whose full file is absent,
    # since there the preview is the sole surviving copy.
    doc_preview_re = re.compile(r'^telegram-cloud-document-size-(\d+)-(-?\d+)-([a-z])$')
    on_disk = {f.name for f in media_dir.iterdir() if f.is_file()}
    doc_previews: Dict[str, str] = {}
    for name in on_disk:
        m = doc_preview_re.match(name)
        if m and f"telegram-cloud-document-{m.group(1)}-{m.group(2)}" in on_disk:
            doc_previews[f"telegram-cloud-document-{m.group(1)}-{m.group(2)}"] = name

    # A cloud photo is cached at several sizes under one file_id, and each size
    # was its own gallery item. Keep the largest copy and hang the smallest off
    # it as the thumbnail. Ranking by byte size rather than by suffix letter is
    # deliberate: the suffix alphabet (y/x/w/m/c/s/a/b/p/u) has no documented
    # total order, but the bytes on disk are unambiguous.
    photo_re = re.compile(r'^telegram-cloud-photo-size-(\d+)-(-?\d+)-([a-z]+)$')
    photo_sizes: Dict[tuple, List[Tuple[int, str]]] = {}
    for name in on_disk:
        m = photo_re.match(name)
        if not m:
            continue
        try:
            nbytes = (media_dir / name).stat().st_size
        except OSError:
            continue
        photo_sizes.setdefault((m.group(1), m.group(2)), []).append((nbytes, name))

    photo_thumbs: Dict[str, str] = {}
    superseded_photos: set = set()
    # kept filename -> the variants it absorbed, so linkage can be inherited
    folded_into: Dict[str, List[str]] = {}
    for variants in photo_sizes.values():
        if len(variants) < 2:
            continue
        variants.sort()
        largest = variants[-1][1]
        photo_thumbs[largest] = variants[0][1]
        dropped = [n for _, n in variants[:-1]]
        superseded_photos.update(dropped)
        folded_into[largest] = dropped

    for full, preview in doc_previews.items():
        folded_into.setdefault(full, []).append(preview)

    # A link to a file we hold is a second view of it, whether or not the link
    # itself still resolves into the live container.
    aliases: set = set()
    for name in on_disk:
        path = media_dir / name
        if path.is_symlink():
            target = os.path.basename(os.readlink(path))
            if target != name and target in on_disk:
                aliases.add(name)
                folded_into.setdefault(target, []).append(name)

    covered_previews = set(doc_previews.values()) | superseded_photos | aliases

    # Telegram gives a cached file a second, extension-bearing name by
    # symlinking `<name>.jpg` at it. When the bytes are later purged the link
    # is left dangling — and because `is_file()` is False for a broken symlink,
    # every one of them used to fall out of the catalog unseen. They are the
    # only surviving record that the media existed, and the extension they
    # carry is the only place its real type is written down (the bare-suffix
    # files have none). Links whose target we still hold are just duplicate
    # views and stay out.
    tombstones: List[Tuple[str, str]] = []
    for f in media_dir.iterdir():
        if not f.is_symlink() or f.exists():
            continue
        if f.name.endswith('_partial') or f.name.endswith('_partial.meta'):
            continue
        try:
            target = os.path.basename(os.readlink(f))
        except OSError:
            continue
        if target not in on_disk:
            tombstones.append((f.name, target))

    # Build filename -> message media info lookup from messages.json
    filename_to_msg: Dict[str, Dict[str, Any]] = {}
    for msg in messages:
        for m in msg.get('media', []):
            fname = m.get('filename')
            if fname and fname not in filename_to_msg:
                filename_to_msg[fname] = {
                    'filename': fname,
                    'peer_id': msg.get('peer_id'),
                    'peer_name': msg.get('peer_name'),
                    'timestamp': msg.get('timestamp'),
                    'date': msg.get('date'),
                    'width': m.get('width'),
                    'height': m.get('height'),
                }

    catalog = []
    file_count = 0
    locked = 0

    for filepath in sorted(media_dir.iterdir()):
        if not filepath.is_file():
            continue
        if filepath.name.endswith('_partial') or filepath.name.endswith('_partial.meta'):
            continue
        if filepath.name in covered_previews:
            continue

        file_count += 1
        if file_count % 500 == 0:
            print(f"    Scanning media: {file_count} files...")

        try:
            size = filepath.stat().st_size
            with open_media(filepath, media_key) as f:
                size = f.seek(0, os.SEEK_END)
        except MediaLockedError:
            locked += 1
        except OSError:
            continue
        mime = detect_mime_type(filepath, media_key)
        media_type = classify_media_type(mime, filepath.name)

        # Peer avatars are not chat media. They outnumbered real photos 7:1 in
        # the gallery; give them their own type so the UI can filter them into
        # a dedicated tab instead of burying conversation media.
        if filepath.name.startswith('telegram-peer-photo-size-'):
            media_type = 'avatar'

        entry = MediaItem(
            filename=filepath.name,
            mime_type=mime,
            size=size,
            width=None,
            height=None,
            media_type=media_type,
            thumbnail=doc_previews.get(filepath.name) or photo_thumbs.get(filepath.name),
            linked_message=None,
        )

        # Link to message if available. A message may have resolved to a size
        # variant that folding just superseded, so fall back to any sibling's
        # linkage — otherwise collapsing the duplicates would lose the caption.
        msg_info = filename_to_msg.get(filepath.name)
        if not msg_info:
            for sibling in folded_into.get(filepath.name, ()):
                msg_info = filename_to_msg.get(sibling)
                if msg_info:
                    break
        if msg_info:
            entry.width = msg_info.get('width')
            entry.height = msg_info.get('height')
            entry.linked_message = {
                'filename': msg_info['filename'],
                'peer_id': msg_info['peer_id'],
                'peer_name': msg_info.get('peer_name'),
                'timestamp': msg_info.get('timestamp'),
                'date': msg_info.get('date'),
            }

        catalog.append(entry)

    for name, target in sorted(tombstones):
        # The message referenced the target (the real cache name), not the
        # extension-bearing alias, so linkage is looked up under the target.
        msg_info = filename_to_msg.get(target)
        entry = MediaItem(
            filename=name,
            mime_type=mimetypes.guess_type(name)[0] or 'application/octet-stream',
            # No bytes survive. 0 would read as a legitimately empty file.
            size=None,
            width=None,
            height=None,
            media_type='deleted',
            thumbnail=None,
            deleted_target=target,
            linked_message={
                'peer_id': msg_info['peer_id'],
                'peer_name': msg_info.get('peer_name'),
                'timestamp': msg_info.get('timestamp'),
                'date': msg_info.get('date'),
            } if msg_info else None,
        )
        catalog.append(entry)

    if locked:
        print(f"    WARNING: {locked} encrypted media files could not be opened with this account's media key")
    print(f"    Media catalog: {len(catalog)} files "
          f"({file_count} scanned, {len(tombstones)} deleted-media tombstones)")
    return catalog


def build_media_catalog(
    media_dir: Path, messages: List[Dict[str, Any]], media_key: MediaKey | None = None,
) -> List[Dict[str, Any]]:
    """Compatibility view of the typed stage, retaining explicit null fields."""
    return [item.model_dump(exclude_unset=True) for item in read_media_catalog(media_dir, messages, media_key)]
