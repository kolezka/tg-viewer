# Encrypted Telegram Database Cheat Sheet (macOS App Store)

Quick reference for working with Telegram macOS App Store data: decryption, Postbox binary format, peer/message layout, and known gotchas. All references point to files in this repo.

---

## 0. Terminology

| Term | Definition |
|------|------------|
| **MTProto** | Telegram's wire protocol — defines transport-layer encryption, RPC framing, and the secret-chat E2EE handshake. Not used by this toolkit (we read on-disk artifacts), but secret-chat keys originated from it. |
| **Postbox** | Telegram's local storage layer (a custom key-value engine on top of SQLite + binary blobs). The "Postbox format" is the binary serialization Postbox writes inside `t2`, `t7`, etc. — proprietary, no public spec. |
| **SQLCipher** | A drop-in SQLite fork that encrypts pages with AES-256. Telegram uses raw-key mode (no PBKDF2). |
| **DC / dc_id** | **Data Center ID.** Telegram operates ~5 numbered datacenters (`1`–`5` in production, code defensively allows `1`–`10`). Every cloud-stored file is pinned to the DC that holds it; `dc_id` is part of the file URL and is stored next to `file_id` in message blobs so the client knows where to fetch from. |
| **peer_id** | **Composite int64 identifier** for any conversation endpoint (user, group, channel, secret-chat session, bot). Encoded as `(type_hi << 32) \| id_lo` — see §5. The same human user can appear under different `peer_id`s (e.g. user vs. secret chat with that user). |
| **file_id** | **Postbox-internal numeric ID** for a media file, unique within a DC. Reused by Telegram to deduplicate uploads. Sanity-checked as `> 1_000_000_000` to avoid false-positive matches in binary scans. Distinct from the API-level `file_reference` (not stored locally). |
| **access_hash** | API-level int64 token Telegram requires to fetch a peer/file from the network. Largely irrelevant for offline forensics — backups already contain the bytes. |
| **namespace** | Postbox concept for partitioning messages within a peer (e.g. cloud messages vs. scheduled vs. secret). Stored in t7 key bytes 16–19. Most regular messages use namespace `0`. |
| **tempkey** | The contents of `.tempkeyEncrypted` — the AES-CBC-encrypted blob holding `dbKey + dbSalt + verification hash`. "Decrypting the tempkey" yields the SQLCipher raw key. |
| **dbKey / dbSalt** | The 32-byte AES key and 16-byte salt that together (concatenated) form the 48-byte SQLCipher raw key. |
| **t2 / t7 / t12 / t62** | Postbox tables — see §3 for the inventory. Naming is internal; numbers are stable across versions. |
| **ft41** | The FTS5 (full-text search) virtual table backing message search. `ft41_content` is the content table — often the **only** place "deleted" message text survives because FTS rows aren't always pruned with the source row. |
| **secret chat** | Telegram's E2EE 1:1 chat. Identified by `peer_id` hi32 = `0x03`. Direction lives in the t7 key, not the value. Media is symlinked into the live app's directory and uses a different filename scheme (`secret-file-*`). |
| **service message** | Auto-generated message (joins, leaves, title/photo changes, pinned-message events). Currently **not** parsed by this toolkit — the binary tags are unknown. |
| **Saved Messages** | Telegram's per-user "notes to self" chat. Conventionally `peer_id == own_user_id`. Not specially handled; appears as a regular user-type peer pointing at the account owner. |
| **Group Container** | macOS sandbox-shared directory under `~/Library/Group Containers/`. Telegram App Store uses `6N38VWS5BX.ru.keepcoder.Telegram` (Team ID + bundle ID) so its main app and extensions can share data. |
| **`.tempkeyEncrypted`** | The on-disk file holding the encrypted tempkey. Lives at the root of `appstore/`. |
| **`.tempkeyEncrypted.v2`** | The v2 key envelope (magic `TGKEY003`, 145 bytes) written by newer builds. It is sealed with a device key from the macOS Keychain, so a container copy alone cannot be decrypted. Format in `telegram-13.5-direct-download.md`. |

---

## 1. File paths

```
~/Library/Group Containers/6N38VWS5BX.ru.keepcoder.Telegram/
└── appstore/
    ├── .tempkeyEncrypted         # AES-CBC encrypted db key (~52 bytes)
    ├── .tempkeyEncrypted.v2      # newer builds: device-bound envelope (145 bytes)
    ├── accounts-shared-data      # JSON: account_id ↔ peerName
    ├── accounts-metadata/        # login tokens, guard DB
    └── account-{id}/
        ├── postbox/
        │   ├── db/db_sqlite      # encrypted SQLCipher DB
        │   └── media/            # cached media files
        ├── cached/               # peer-specific cached blobs
        ├── network-stats
        └── notificationsKey
```

Legacy variants (backup-only support):
- `~/Library/Application Support/Telegram Desktop/`
- `~/Library/Application Support/Telegram/`

Ref: `apps/tool/tg-backup.sh:79-83` (`TG_PATHS`).

### `accounts-shared-data` JSON shape

```json
{ "accounts": [ { "id": <int64>, "peerName": "<str>" }, ... ] }
```

The backup script matches `account-{id % 2^64}` to `peerName` before decryption. This is a local folder label, not a verified mapping to a Telegram account sync user ID.

Ref: `apps/tool/tg-backup.sh` (account labels) and `apps/api/account_scope.py` (scoped views).

---

## 2. Cryptography

### `.tempkeyEncrypted` → raw db key

| Step | Value |
|------|-------|
| Cipher | AES-256-CBC |
| Password (default) | `"no-matter-key"` (when no local passcode set) |
| Key derivation | `SHA-512(password)` → first 32 bytes = AES key, last 16 bytes = IV |
| Plaintext layout | `dbKey(32) ‖ dbSalt(16) ‖ hash(4) ‖ padding` |

Refs: `apps/tool/tg_appstore_decrypt.py:96-98` (`decrypt_tempkey`).

### `.tempkeyEncrypted.v2` (`TGKEY003`) to raw db key

The envelope holds the iteration count, a version byte, a device key check, salt, IV, the AES-256-CBC ciphertext of the 48-byte key and salt, and an HMAC-SHA256. Without a local passcode the key material is `HMAC-SHA256(deviceKey, "telegram.database.kek.v3")`. The app takes the device key, a 32-byte Keychain generic password (service `org.telegram.database.device-key.v1`, account `profile.<lane>`), and `tool.tg_appstore_decrypt --device-key file:PATH` opens the envelope. The layout, the passcode branch and the limits of the evidence are in [telegram-13.5-direct-download.md](telegram-13.5-direct-download.md).

### Key verification (MurmurHash3 x86 32-bit)

| Constant | Value |
|----------|-------|
| Seed | `0xF7CA7FD2` |
| c1 | `0xCC9E2D51` |
| c2 | `0x1B873593` |
| fmix1 | `0x85EBCA6B` |
| fmix2 | `0xC2B2AE35` |
| body increment | `h1 * 5 + 0xE6546B64` |

Input: `dbKey ‖ dbSalt` (48 bytes). Compare 32-bit output to the trailing 4 bytes of the decrypted tempkey.

Ref: `apps/tool/tg_appstore_decrypt.py:35-80,121` (`murmurhash3_x86_32`, `decrypt_tempkey`).

### Opening SQLCipher

Order matters — set the header pragma **before** the key.

```sql
PRAGMA cipher_default_plaintext_header_size = 32;
PRAGMA key = "x'<96-hex-chars>'";   -- hex(dbKey ‖ dbSalt), 48 bytes → 96 hex
PRAGMA cipher_memory_security = OFF;
```

No PBKDF2: raw key mode. Ref: `open_database` in `apps/tg_core/postbox/database.py:6-36`.

---

## 3. Database tables

| Table | Key | Value | Purpose |
|-------|-----|-------|---------|
| `t2` | int64 peer_id | binary peer record | Users, channels, groups |
| `t3` | — | — | Peer presence/status |
| `t4` | peer + msg_id | small metadata | Message index |
| `t6` | — | file refs + dc_id | Media references |
| `t7` | **20-byte composite** | binary message + text + media refs | **Full messages** |
| `t12` | — | — | Message tags / labels |
| `t62` | — | — | Global message index |
| `ft41_content` | rowid | c0=peer_ref, c1=msg_ref, c2=text, c3=extra | FTS5 full-text index (also surfaces deleted rows) |

Ref: module docstring of `apps/tool/postbox_parser.py:1-15`.

A live Postbox DB contains many additional `t*` tables (`t0`, `t1`, `t3`, …, `t80` and beyond) that this toolkit doesn't decode yet. `tg_appstore_decrypt.py` enumerates them via `sqlite_master` and dumps each as `tN.json` (`extract_all_data`, `apps/tool/tg_appstore_decrypt.py:187-240`), but only `t2`, `t7`, and `ft41_content` are decoded end-to-end.

**Schema is sparse:** the table set varies per account. A heavily-used account in the sample backup carries 53 `t*` tables; a less-used one only 41. Tables only materialise when their feature is touched — absence of `tN` for one account does not mean it's deprecated.

### Live-DB inventory (sample: 1 account, ~750 messages, ~1600 peers)

Row-count and shape observations from `tg_2026-04-27_02-27-12/.../account-<redacted-account-id>/`. **Purpose** marked *(parsed)* is what this toolkit decodes; everything else is inferred from key shape, value size, and Postbox conventions — unverified.

| Table | Rows | Key | Value | Likely purpose |
|-------|-----:|-----|-------|----------------|
| `t0` | 5 | int | 4 B | DB schema/version markers |
| `t1` | 8 | string `primes:...` | 138 B | MTProto DH primes cache (secret-chat handshake) |
| `t2` | 1 631 | int64 user_id | tagged binary | **Peers (parsed)** |
| `t3` | 231 | int | 12 B | Peer presence / last-seen status |
| `t4` | 748 | 16 B | 5 B | Message metadata index (mirrors t7 row count) |
| `t6` | 1 266 | 12 B | 21 B | Media reference index |
| `t7` | 748 | 20 B (peer+ts+ns) | tagged binary | **Messages (parsed)** |
| `t8` | 60 | int64 user_id | 21 B | Per-peer notification settings |
| `t9` | 24 | 24 B | 12 B | Per-thread / topic state |
| `t10` | 766 | 1 B | NULL | Bitset / feature-flag set |
| `t12` | 438 | 24 B | NULL | Message tag/label set (key-only) |
| `t13` | 13 | int64 | 40 B | Cached chat-list summary entries |
| `t14` | 36 | int64 | 29 B | Per-peer secondary state |
| `t15` | 1 | int | 2 B | Singleton (sync cursor?) |
| `t16` | 78 | 8 B | NULL | int64 set (read msg ids?) |
| `t18` | 75 | int64 user_id | ~1.4 KB | Large per-peer state blob (chat list pin?) |
| `t19` | 45 | int64 | 95 B | Per-peer config |
| `t20` | 1 570 | int64 user_id | 30 B | Small per-peer record |
| `t21` | 9 | 16 B | 197 B | Folder / filter definitions |
| `t22` | **8 224** | 24 B | ~1 KB | **Largest table** — likely cloud message timeline / sparse history index |
| `t25`–`t29` | 2–239 | mixed | small | Tag indices / per-peer feeds |
| `t31`, `t32` | 1–2 | — | — | Singleton config |
| `t35`–`t38` | 49–6 182 | mixed | mixed | t36 (6 182 rows, 24 B values) likely reactions or read-state index per message |
| `t40` | 6 | int64 user_id | 8 B | Mapping (peer → counter) |
| `t44`, `t45`, `t47` | 8–238 | mixed | 4–12 B | Index/counter tables |
| `t56` | 155 | 20 B (t7-shaped) | 4 B | Per-message read marker |
| `t58`, `t59` | 1 | — | — | Singleton config |
| `t62` | 516 | 28 B | NULL | Message global index (key-only set) |
| `t63` | 30 | 28 B | 4 B | Index sibling of t62 |
| `t65` | 2 | 5 B | 90 B | Sticker-set / config |
| `t67` | 33 | int64 user_id | 239 B | Per-peer detailed settings (themes?) |
| `t68` | 7 | 16 B | 157 B | Persistent payload |
| `t70` | 13 | 12 B | ~1.7 KB | Large per-row blobs (call history?) |
| `t71` | 427 | 32 B | NULL | Set (hashes?) |
| `t72`, `t73` | 7 | mixed | up to 503 B | Peer/message structures |
| `t75`–`t80` | 1–45 | mixed | small | Index / counter tables |
| `ft41` | — | FTS5 virtual | — | Message search front-end |
| `ft41_content` | varies | rowid | c0..c3 | **FTS rows (parsed)** — also surfaces deleted message text |
| `ft41_config`, `ft41_data`, `ft41_docsize`, `ft41_idx` | — | — | — | Standard FTS5 shadow tables (don't query directly) |

`__meta_fulltext_tables.json` lists which `ftN` virtual tables exist (only `ft41` in current builds).

To map any unknown table: open the JSON dump in `decrypted_data/account-{id}/tN.json`, look at key/value sizes for hints (8 B = int64 ID, 20 B = t7-shaped key, NULL value = set semantics), then sample-decode a few values with `python -c "print(bytes.fromhex('...'))"`.

---

## 4. Postbox binary format

### Tag template

```
<tag bytes> 04 <uint32 LE length> <utf-8 string>
```

- `01 XX` — single-byte tag (XX is ASCII for the field letter)
- `02 XX YY` — two-byte tag
- `04` — string length-prefix marker
- Lengths are uint32 LE; reject if > ~500 bytes (heuristic).

### Peer field tags (`t2` value)

| Bytes | ASCII | Field |
|-------|-------|-------|
| `02 66 6E 04` | `fn` | first_name |
| `02 6C 6E 04` | `ln` | last_name |
| `02 75 6E 04` | `un` | username |
| `01 70 04` | `p` | phone (validated 6–15 digits) |
| `01 74 04` | `t` | title (channel/group) |
| `01 72 01` | `r` | secret-chat remote peer (8b LE int follows) |
| `02 62 69 05` | `bi` | bot_info struct present → peer is a bot |
| `02 62 69 0b` | `bi` | bot_info nil → peer is a non-bot user |

Ref: `parse_peer_from_t2` in `apps/tg_core/postbox/peers.py:20-99`.

#### Bot vs user — type tag on `bi`

Bot/user is **not** encoded in `peer_id`. Both legacy 32-bit (`hi=0`) and modern 64-bit (`hi=8`) IDs hold a mix of users and bots. The signal is the type byte after `02 62 69`:

- `05` = struct present — Telegram only fills `BotInfo` for bots, so the field is non-nil iff the peer is a bot.
- `0b` = nil — non-bot user.
- field absent — record is a channel or group (no `BotInfo` in those types).

Validated across 84,429 t2 records in one snapshot: 969 `bi=05`, 78,435 `bi=0b`, 5,025 absent, zero rows with both. Catches bots whose username doesn't end in `bot` (`@stickers`, `@botfather`, `@gif`, `@gamee`, `@ifttt`) and excludes users whose username does (`@user949929_bot`, `@i3n1bot`).

#### Known-but-unparsed peer field shortenings

The parser's metadata-noise filter (`METADATA_STRINGS`, `apps/tg_core/postbox/messages.py:12-18`) lists short field names that appear inside `t2` values but are **not** currently decoded into peer records. They are Telegram premium / cosmetic fields; exact byte tags are not yet mapped:

| Shortening | Likely meaning |
|------------|----------------|
| `uns` | user notification settings |
| `sth` | sticker-set / status hash |
| `clclr` / `nclr` | accent / name color |
| `pclr` / `pgem` | profile color / premium-emoji background |
| `bgem` | background emoji (chat wallpaper) |
| `ssc` | secret-chat session counter |
| `vfid` | verification / verified-by file id |
| `emjs` | emoji status |
| `biri` | bio-related ref |
| `fl` | flags |

Mapping any of these requires sampling t2 rows for accounts known to have that feature enabled and hex-diffing.

### Message key (`t7`, 20 bytes, big-endian unless noted)

```
[ 0..7 ]  peer_id        int64 BE (composite, see §5)
[ 8..11 ] secret tag/ns  uint32 BE   (1 = outgoing, 2 = incoming for secret chats)
[12..15 ] timestamp      uint32 BE   (Unix seconds; sanity: 1e9 < ts < 2e9)
[16..19 ] namespace      uint32 BE
```

Ref: `parse_message_key` in `apps/tg_core/postbox/messages.py:85-103`.

---

## 5. Peer ID encoding

`peer_id` is a composite int64 (read big-endian from the t7 key, native int from t2):

| Hi 32 bits | Type |
|-----------:|------|
| `0x00000000` | User / bot — legacy 32-bit ID |
| `0x00000001` | Group |
| `0x00000002` | Channel |
| `0x00000003` | Secret chat |
| `0x00000008` | User / bot — modern 64-bit ID (post-2021 Telegram migration) |

Lo 32 bits = the actual user / chat / channel ID. Bots and users share the same namespace — distinguish them via the `bi` tag in §4, not the hi byte.

Other hi values seen in live data (`0x09`, `0x10`, `0x7CA`, `0x7D2`) are unmapped; they account for <0.5% of peers.

Ref: `apps/api/peer.py:5-22`.

---

## 6. Direction detection

```python
if peer_hi == 0x02:                              # Channels: always incoming
    is_outgoing = False
else:                                            # Users, groups, bots, secret chats
    flags = decode_message_flags(value)          # MessageFlags UInt32 LE
    is_outgoing = flags is not None and not (flags & 0x04)   # 0x04 = Incoming bit
```

The value layout is `type(1) | stableId(4) | stableVersion(4) | dataFlags(1) | optional fields | flags(4) | tags(4)`. `MessageFlags` sits at offset 10 only when `dataFlags == 0`; each set `dataFlags` bit inserts an optional field first (`0x01` +8, `0x02` +4, `0x04` +8, `0x08` +4, `0x10` +4, `0x20` +8 bytes).

Refs: `decode_message_flags` and `message_is_outgoing` in `apps/tg_core/postbox/messages.py:122-167`.

**Gotcha:** older builds read a fixed byte 10 and used the key tag for secret chats. Byte 10 falls inside a random id whenever `dataFlags != 0`, which flipped about 8% of regular-chat messages (commit `72d9973`). The real offset also covers secret chats.

---

## 7. Media

### Filename schemes

| Pattern | Source |
|---------|--------|
| `telegram-cloud-photo-size-{dc_id}-{file_id}-{suffix}` | Cloud photos. Suffix = `y` (largest), `x`, `w`, `m`, `c`, `s` |
| `telegram-cloud-document-{dc_id}-{file_id}` | Cloud documents |
| `secret-file-{file_id}-{dc_id}[.ext]` | Secret chat media (note flipped order). ext ∈ `.jpg .mp4 .mp3 .webm .ogg .png` or none |

Ref: `resolve_media_files` in `apps/tg_core/postbox/media.py:254-338`.

### Media references inside `t7` values

**Form 1** (regular):
```
01 69 01 <file_id LE int64>
…elsewhere…
01 64 00 <dc_id LE int32>
```

**Form 2** (bytes blob — secret chats):
```
01 69 0a 0c <dc_id BE int32> <4 bytes 00> <file_id LE int64>
```

Marker breakdown: `01 69` = field `i`, `0a` = BYTES type, `0c` = 12-byte payload length.

**Don't miss Form 2** — older parsers skipped it and silently produced zero secret-chat media hits. Sanity check: `file_id > 1_000_000_000` to avoid false positives.

Ref: `extract_media_refs` in `apps/tg_core/postbox/media.py:111-251`.

### Adjacent media sub-tags

| Bytes | ASCII | Field | Format | Sanity |
|-------|-------|-------|--------|--------|
| `01 64 00` | `d` | dc_id | LE uint32 | 1 ≤ x ≤ 10 |
| `02 64 78 00` | `dx` | width | LE uint32 | x ≤ 10000 |
| `02 64 79 00` | `dy` | height | LE uint32 | x ≤ 10000 |

The width/height markers live within ±80 bytes of the file_id marker — scan a window, don't assume fixed offset.

Ref: `_scan_dimensions` in `apps/tg_core/postbox/media.py:158-172`.

#### Media type classification

After resolving a file on disk, the parser sniffs MIME from header bytes (§7) and then buckets it (`classify_media_type`, `apps/tg_core/postbox/media.py:89-108`):

| Output type | Rule |
|-------------|------|
| `sticker` | `application/x-tgsticker`, filename contains `-tgs`, ends `.tgs`, `image/svg+xml`, `image/icns`, **or** `image/webp` without `photo-size` in filename |
| `gif` | `image/gif` |
| `photo` | any other `image/*` |
| `video` | `video/*` |
| `audio` | `audio/*` |
| `document` | everything else |

#### Known-but-unparsed media sub-tags

These exist in `t6` / `t7` payloads but are **not** decoded today: `duration`, `file_size`, `mime_type` (the catalog's `mime_type` is sniffed from disk, not parsed from binary), thumbnail size, `caption`, voice-note waveform, video round-message flag, sticker-set ref, document filename. The Postbox blob carries them; the byte tags just haven't been reverse-engineered. Same status as the missing reply / forward / reaction tags noted in §12.

### MIME sniffing

Recognises gzip-wrapped Lottie/SVG/ICNS, RIFF/WebP, MP4 `ftyp`, PDF, OGG, MP3. Returns one of: `image/jpeg`, `image/png`, `image/webp`, `audio/mpeg`, `audio/ogg`, `video/webm`, `application/x-tgsticker`, `application/gzip`, …

Ref: `detect_mime_type` in `apps/tg_core/postbox/media.py:28-86`.

---

## 8. Timestamps

- Format: Unix seconds since 1970-01-01 UTC.
- Validation range: `1_000_000_000 < ts < 2_000_000_000` (Sept 2001 – May 2033) — anything outside is parser noise.
- JS convention: multiply by 1000 for `new Date(ts * 1000)`.

Refs: `apps/tg_core/postbox/messages.py:97-100`, `apps/web/src/lib/format.ts:10`.

---

## 9. Text extraction filters

When pulling text out of message values, drop strings that look like embedded metadata. Common substrings to skip:

```
_rawValue, fileId, discriminator,
patternColor, textColor, innerColor, outerColor, patternFileId
```

Heuristics: reject if length > 100 KB or printable-ratio < 50 %.

Ref: `_looks_like_metadata` and `extract_text_from_message` in `apps/tg_core/postbox/messages.py:12-82`.

---

## 10. Backup hygiene (rsync)

Telegram writes continuously, so ordinary backups and the daemon tolerate partial transfers.
The viewer passes `--only-account` even for an all-accounts run. In that mode a nonzero
rsync status for a selected Postbox database or media directory stops the backup before
it writes a manifest or replaces the loaded view. For ordinary backups:

| Exit code | Meaning | Action |
|----------:|---------|--------|
| 23 | Partial transfer | Ignore |
| 24 | Source vanished mid-copy | Ignore |

Exclude only `*_partial.*` (transient download metadata). **Keep `-wal` and
`-shm`** — SQLCipher runs in WAL mode and the most recent writes (new
messages, secret-chat tombstones, media refs) live in `db_sqlite-wal`
until a checkpoint merges them. Dropping the WAL silently loses the last
few megabytes of activity, including photos deleted seconds before backup.

Ref: `RSYNC_OPTS` in `apps/tool/tg-backup.sh:52-70`.

---

## 11. Forensic gotchas (collected)

- **Secret-chat filename order is reversed** vs. cloud media (`{file_id}-{dc_id}` instead of `{dc_id}-{file_id}`).
- **Symlinks in `media/`** point into the live Telegram install. The webui's `serve_media` had to drop a `Path.resolve().relative_to(backup_dir)` check because resolved paths leave the backup root — filename-level validation is enough.
- **Channels are always "incoming"** — architectural, not a data quirk. Don't try to detect outgoing channel posts.
- **`ft41_content` is the only place "deleted" rows survive** — the live message row may already be gone from `t7`.
- **`accounts-shared-data` is the only place to map account_id → human peerName** before parsing per-account postboxes.
- **Secret-chat remote peer** (`01 72 01`) sometimes uses LE int32 vs. LE int64 — try both.
- **Reply / forward / reaction tags are not yet mapped.** Deep-grep on the parser turns up no markers for `reply_to_msg_id`, fwd headers, reactions, edits, view counts, or message entities — they're either stored as opaque chunks inside the value or simply not extracted. Hex-dump messages with known replies/reactions to find them.

---

## 12. Parser output (per-account)

After `./tg-viewer parse` runs, each `parsed_data/account-{id}/` contains:

| File | Contents |
|------|----------|
| `messages.json` | All extracted messages from `t7` |
| `peers.json` | Peer records from `t2` |
| `conversations_index.json` | `[{peer_id, all_peer_ids, peer_name, peer_username, message_count, messages: [...]}]` |
| `messages_fts.json` | Rows from `ft41_content` (often the only place deleted messages survive) |
| `media_catalog.json` | File inventory with `linked_message: {peer_id, peer_name, timestamp, date, width?, height?, thumbnail?}` (null when uncorrelated) |
| `storage_catalog.json` | Rows from the plaintext storage sidecar DBs, including tombstones (`on_disk=false`) |
| `log_events.json` | MTProto log events cross-referenced against `t7` |
| `ghosts_history.json` | Run-vs-run diff against the previous snapshot |

`parsed_data/summary.json` sits one level up: `{ "backup_dir": <str>, ... }` plus per-account counts.

Refs: `apps/api/loader.py:68-116`, `docs/output-format.md`.

---

## 13. Quick command reference

```bash
# Full pipeline (backup + decrypt + parse + webui)
./tg-viewer full

# Individual stages
./tg-viewer backup  ./data
./tg-viewer decrypt ./data/tg_*/
./tg-viewer parse   ./data/tg_*/
./tg-viewer webui   ./data/tg_*/parsed_data
```

Useful flags:
- `--redact` — masks account IDs and paths in CLI output (handy for screenshots)
- `--host` / `--port` — webui binding (default `127.0.0.1:5000`)
- `apps/tool/tg-backup.sh --batch` — non-interactive mode for scripted runs

API: FastAPI mounted at `/api/*`, Svelte bundle from `apps/web/dist/`, OpenAPI schema at `/openapi.json`. See [`docs/api.md`](api.md).
