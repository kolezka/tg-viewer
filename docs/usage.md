# Usage

Detailed step-by-step usage and common workflows for `tg-viewer`.

## Background runs

`./tg-viewer webui` (or `make webui`) starts the API and viewer without copying anything. Visit <http://127.0.0.1:5000> on this Mac. A supplied archive loads in the background; `--first` still allows an empty or missing directory. `./tg-viewer webui --run` instead requests a new backup of all accounts on startup. Add `--account ID` to restrict the server and its runs to one numeric local account. Do not combine `--run` with an archive path.

1. On **Dashboard** or **Settings**, click **Choose accounts**. These are local database folders, not identities from Telegram account sync. If the list is empty, check the native Telegram installation, macOS folder access and the server's `--account` filter. Refreshing clears the selection.
2. Quit Telegram, check one or more accounts, and choose **Run in background**. Only checked account folders are copied and processed. Shared files, including account metadata and logs, are not per-account. Keep the entire snapshot private. A run selection does not filter the independent Inbox or account sync archives.
3. Follow Backup, Decrypt, Parse and Load archive on the panel. Keep the **server** running; you can close the browser. Approve a macOS Keychain prompt on this Mac if needed. The panel never accepts keys or passwords. If your setup requires a passcode or protected key file, use the [interactive CLI](#step-by-step-usage) and open its exported directory.
4. A successful run replaces the local view without restarting the server. Failure or **Stop run** keeps the previous view. Subprocesses stop as a group. If an archive read is in progress it can finish before the stop takes effect, but its result is discarded. Files already written remain on disk. A stopped run does not resume automatically.

Use the viewer on this Mac to control runs. Remote clients and separately hosted cross-origin builds cannot start or stop them. Run history is in memory. When alternating selections, the parser compares each account to its own earlier completed export.

Runs write fresh snapshots under `$TG_VIEWER_BACKUP_ROOT` (default `apps/tg_pipeline` with the launcher). To reopen one later, pass the inner snapshot or `parsed_data` path. `./tg-viewer full` remains the separate interactive, process-first workflow.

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

The server answers only to known `Host` header names, which blocks DNS rebinding from a web page you visit. Other names get `400 Invalid host header`. The allowed list is:

- always `127.0.0.1`, `localhost` and `[::1]`, with any port;
- the `--host` value when it names one address or host (`--host 192.168.1.5`);
- every name in `TG_VIEWER_ALLOWED_HOSTS`, comma-separated, without ports.

A wildcard bind such as `--host 0.0.0.0` does not say which name clients use, so it adds nothing. Set the names yourself, for example `TG_VIEWER_ALLOWED_HOSTS=192.168.1.5,mymac.local ./tg-viewer webui DIR --host 0.0.0.0`. Wildcard entries such as `*` are refused. Independently, `POST` and `PUT` requests whose `Origin` header is present and is not the server's own origin get `403`. The server still has no authentication: anyone who can reach an allowed name can read the archive.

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

### Telegram account sync

Settings, "Telegram account sync", copies your own account over the Telegram API into a local archive store. It never reads the Telegram app's own session or data: it logs in through a new session that only this app uses.

1. Open <https://my.telegram.org/apps>, log in with your phone number and create an app under "API development tools". Copy `api_id` (a number) and `api_hash` (32 hex characters). Treat `api_hash` as a password.
2. In Settings, enter `api_id`, `api_hash` and your phone number, then "Send login code". Telegram sends a code to your Telegram app or by SMS.
3. Enter the code. If the account has two-step verification, enter its password next.
4. Turn the switch on (or press "Sync now"). Each chat is fetched page by page from newest to oldest; progress shows per chat. A stopped run resumes where it left off. Turning the switch off cancels a running sync. With the switch on, `python -m api` starts a sync again at boot.

Files live next to the settings file (`$TG_VIEWER_SETTINGS` or `~/.config/tg-viewer/settings.json`) in `telegram-account/`, a 0700 folder:

| File | Contents |
|------|----------|
| `credentials.json` (0600) | api_id, api_hash, phone |
| `account.session` (0600) | the Telethon session; anyone holding it can act as your account |
| `archive.sqlite3` (0600) | synced messages in the v2 archive store (`tg_core.archive_store`) |

These values never appear in API responses or logs, and error reasons are redacted. "Log out" stops any sync, asks Telegram to end the session (`log_out`) and deletes `credentials.json` and `account.session`, even when Telegram cannot be reached; the archive stays. You can also end the session from Telegram, Settings, Devices.

Use `./tg-viewer webui --first` to read the saved archive without a new login. Choose **View online messages** in Settings or filter Search by **Online**. Dashboard, Search and Conversation work before a parsed snapshot is available. Local results, People and Media still require a snapshot. The viewer shows both sources when available and refreshes after a successful pipeline run. With one local database and one synced account, a matching dialog and Postbox peer share a conversation. This groups by the other participant, not by verified ownership: even different owners can have the same peer. Rows from both sources are retained and counted separately, even if text and time match. Use the Local or Online filter to inspect them separately. With multiple local or synced accounts, synced conversations stay separate. A listening heartbeat does not reset your place. If synced data changes while you read a conversation, use **Refresh conversation** to see it. `--account` selects a local account folder, not a Telegram API identity, so a scoped view omits the separate sync archive.

The [Inbox](inbox.md) is a different, read-only archive. To open it without loading a snapshot, use `./tg-viewer webui --first --inbox DIR`. An empty start does not select `dm_inbox` automatically.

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
