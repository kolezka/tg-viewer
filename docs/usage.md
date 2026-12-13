# Usage

Detailed step-by-step usage and common workflows for `tg-viewer`.

## Step-by-step usage

```bash
./tg-viewer backup ./data           # Copy Telegram data
./tg-viewer decrypt ./data/tg_*/    # Decrypt databases
./tg-viewer parse ./data/tg_*/      # Parse messages into conversations
./tg-viewer webui ./data/tg_*/parsed_data   # Browse in web UI
```

Or call the scripts directly:

```bash
./apps/tool/tg-backup.sh ./data
(cd apps && python3 -m tool.tg_appstore_decrypt ../data/tg_*/)
(cd apps && python3 -m tool.postbox_parser ../data/tg_*/)
./tg-viewer webui ./data/tg_*/parsed_data    # or: (cd apps && python3 -m api ../data/tg_*/parsed_data)
```

## Common scenarios

### Compare one conversation in a v2 SQLite archive

From `apps/`, create a baseline on separate trusted storage, then compare it later using the same account and peer:

```bash
python3 -m tg_core.archive_receipt create /path/archive.sqlite --account ACCOUNT --peer PEER /trusted/chat.receipt
python3 -m tg_core.archive_receipt compare /path/archive.sqlite --account ACCOUNT --peer PEER /trusted/chat.receipt
```

Creation never replaces an existing file. Comparison returns 0 for an exact match, 1 for different receipt bytes, and 2 for a usage, archive or I/O error. A conversation with no import record is an error. An unfinished import produces a `partial` receipt; advancing its cursor or finishing the import changes the receipt. `complete` means only that the stored cursor is NULL.

The receipt contains a format label, import state and SHA-256 digest, not message text, sources, cursor or identifiers. In one read-only transaction, version 1 hashes compact UTF-8 JSON arrays, each followed by LF (no ASCII escaping or Unicode normalization). First comes `["tg-archive-v2-receipt-v1",account,peer]`, then `["history",cursor]`, then `[table,message_id,text,source,observed_at]` for current `messages` in ID order and `prior_observations` in sequence order. Global sequence numbers, SQLite layout, media and other conversations are outside the comparison.

This unkeyed comparison detects change relative to the receipt you kept. Someone who replaces both can generate a match. It does not authenticate authors, attest to anything on Telegram, or establish that the archive captured every message or edit.

### Browse a previously-extracted backup

If you've already run the pipeline and just want to open the web UI again, point it at the backup root or the `parsed_data/` directly — both work:

```bash
./tg-viewer webui ./tg_2026-04-26_01-26-40                  # auto-descends into parsed_data/
./tg-viewer webui ./tg_2026-04-26_01-26-40/parsed_data      # explicit form
./tg-viewer webui ./tg_2026-04-26_01-26-40 --port 5050      # custom port
./tg-viewer webui ./tg_2026-04-26_01-26-40 --host 0.0.0.0   # bind all interfaces (LAN access)
```

### Re-parse without re-backing-up

The parser is idempotent — re-running it overwrites `parsed_data/` in place. Useful after pulling parser updates or tweaking extraction logic:

```bash
./tg-viewer parse ./tg_2026-04-26_01-26-40
# then reload the web UI
./tg-viewer webui ./tg_2026-04-26_01-26-40
```

You can also call the parser directly to use extra flags:

```bash
(cd apps && python3 -m tool.postbox_parser ../tg_2026-04-26_01-26-40)                                # all accounts
(cd apps && python3 -m tool.postbox_parser ../tg_2026-04-26_01-26-40 --account 12103474868840298699) # one account
(cd apps && python3 -m tool.postbox_parser ../tg_2026-04-26_01-26-40 --output ../custom-out)         # custom output dir
(cd apps && python3 -m tool.postbox_parser ../tg_2026-04-26_01-26-40 --password-file "$HOME/.tg-viewer/passcode.txt")  # custom passcode
(cd apps && python3 -m tool.postbox_parser ../tg_2026-04-26_01-26-40 --device-key "file:$HOME/.tg-viewer/device-key.txt") # v2 key envelope
(cd apps && python3 -m tool.postbox_parser ../tg_2026-04-26_01-26-40 --redact)                       # mask paths/IDs in logs
```

### Re-decrypt only (faster than full pipeline)

If you only need fresh `decrypted_data/` (for example to inspect raw SQLite tables), skip the parser:

```bash
./tg-viewer decrypt ./tg_2026-04-26_01-26-40
# or directly:
(cd apps && python3 -m tool.tg_appstore_decrypt ../tg_2026-04-26_01-26-40 --output ../decrypted-out)
```

### Process an externally-imported account

If you copied an account directory from another machine and have its `.tempkeyEncrypted` (e.g. into `tg_imported_docs/`), the parser handles it the same way — just point at the wrapper directory containing both:

```
tg_imported_docs/
  .tempkeyEncrypted              # required to decrypt (legacy envelope)
  .tempkeyEncrypted.v2           # newer builds; reads the local Keychain by default, see below
  account-11371877790030934133/
    postbox/
      db/db_sqlite
      media/
```

```bash
(cd apps && python3 -m tool.postbox_parser ../tg_imported_docs --output ../tg_imported_docs/parsed_data)
./tg-viewer webui ./tg_imported_docs/parsed_data
```

With a v2 envelope, `make import` requests access to the source Mac's Keychain. If using a protected export instead, pass `DEVICE_KEY=file:PATH`.

If you have the raw `dbKey` + `dbSalt` instead of `.tempkeyEncrypted`, pass them explicitly:

```bash
(cd apps && python3 -m tool.postbox_parser ../tg_imported_docs \
    --db-key   <64-hex-chars> \
    --db-salt  <32-hex-chars>)
```

### Inspect parsed data without the web UI

Each account's JSON output is human-readable and can be queried with `jq`:

```bash
# All conversations sorted by message count
jq '.[] | {name: .peer_name, count: .message_count}' \
    tg_2026-04-26_01-26-40/parsed_data/account-*/conversations_index.json

# Outgoing-only messages from a specific peer
jq '.[] | select(.peer_id == 15868844285 and .outgoing == true) | .text' \
    tg_2026-04-26_01-26-40/parsed_data/account-*/messages.json

# Total media size by type
jq '[.[] | {type: .media_type, size: .size}] | group_by(.type)
    | map({type: .[0].type, count: length, mb: ([.[].size] | add / 1048576)})' \
    tg_2026-04-26_01-26-40/parsed_data/account-*/media_catalog.json
```

### Pass a local passcode or device key

Use the file forms to keep secrets out of the shell history and the process list. If Telegram has a local passcode, store exactly that passcode as UTF-8 in a file only you can read. Do not add a trailing newline unless it is part of the passcode.

```bash
./tg-viewer decrypt ./tg_2026-04-26_01-26-40 \
  --device-key "file:$HOME/.tg-viewer/device-key.txt" --password-file "$HOME/.tg-viewer/passcode.txt"
./tg-viewer parse ./tg_2026-04-26_01-26-40 \
  --device-key "file:$HOME/.tg-viewer/device-key.txt" --password-file "$HOME/.tg-viewer/passcode.txt"
```

Omit `--password-file` when no passcode is set and `--device-key` for legacy envelopes. The Python tools do not expand `~`, so write `$HOME` in their file paths. Both Python tools accept the same flags. Inline `--password` and hex `--device-key` still work, but expose the values on the command line.

### Telegram 13.3 and later: `.tempkeyEncrypted.v2`

Newer Telegram builds store the database key in `.tempkeyEncrypted.v2` (magic `TGKEY003`) instead of `.tempkeyEncrypted`. The envelope is sealed with a device key that Telegram keeps in the macOS Keychain, so a container copy alone cannot be decrypted. The format is documented in [telegram-13.5-direct-download.md](telegram-13.5-direct-download.md).

On the Mac that runs Telegram, start `./tg-viewer full` from a logged-in Terminal and approve the macOS Keychain prompt. No export is needed. `full` and each daemon cycle open the envelope once per snapshot. Standalone `decrypt` and `parse` each request access separately. Legacy snapshots do not request Keychain access.

For a saved snapshot, use its actual directory rather than starting another backup:

```bash
./tg-viewer decrypt "$SNAPSHOT"
./tg-viewer parse "$SNAPSHOT"
./tg-viewer webui "$SNAPSHOT/parsed_data"
```

The default lookup is for `profile.stable`. If you know your installation uses a different profile, set `TG_KEYCHAIN_PROFILE` to its suffix in the invoking environment. The viewer does not search other profiles. For an unattended agent, use an explicitly supplied, protected key file if a login-session prompt is unavailable. A file from the wrong profile does not work.

If you already have an authorized export, pass `--device-key "file:$HOME/.tg-viewer/device-key.txt"`, or `DEVICE_KEY="file:$HOME/.tg-viewer/device-key.txt"` with Make. Keep it outside the snapshot, readable only by you. When Telegram has a local passcode, also use `--password-file PATH` or `make full PASSWORD_FILE=PATH`. With no local passcode, omit that option.

`daemon` and `install-launchd` refuse inline keys and passcodes. File options refer to paths, not contents: an installed agent needs its configured files to remain available for as long as it runs. The v2 envelope is preferred if both formats exist.

### Privacy-preserving runs (`--redact`)

Mask account IDs, encryption keys, absolute paths, and personal names in console output — useful for sharing logs or screen-recording:

```bash
./tg-viewer --redact full
TG_REDACT=1 ./tg-viewer full              # equivalent via env var
(cd apps && python3 -m tool.postbox_parser ../data --redact)
(cd apps && python3 -m tool.tg_appstore_decrypt ../data --redact)
```

Redaction limits console and daemon diagnostics. It does **not** anonymize the exported messages, per-account JSON or the web UI. The decrypt summary also masks its source directory when redaction is on. Keep the entire snapshot private.

### Multiple accounts at once

The parser auto-discovers every `account-*/` directory under the backup root. If you only want one:

```bash
(cd apps && python3 -m tool.postbox_parser ../tg_2026-04-26_01-26-40 --account 12103474868840298699)
```

The web UI loads every account directory it finds in `parsed_data/`, so the Chats / Media / Users tabs aggregate across all accounts. Each result row carries the `_account` field so you can tell which account it came from.

### Cleaning up

```bash
./tg-viewer clean      # interactive: lists every tg_*/ directory at the project root and asks before deleting
```

Note: `clean` only touches `tg_*/` directories at the project root. Custom output paths or `tg_imported_docs/` are left alone — delete those manually if needed.

### Extraction results

From a real run on 4 accounts:

| Metric | Result |
|--------|--------|
| Databases decrypted | 4/4 (100%) |
| Messages extracted | 1,430,103 |
| Peers identified | 83,364 |
| Conversations | 402 |
| Media files catalogued | 27,595 (photos, videos, audio, stickers, documents) |
| Cached/deleted (FTS) | 588 |
| Metadata noise | 0% |
