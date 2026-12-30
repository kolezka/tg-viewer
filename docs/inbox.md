# DM inbox capture

`./tg-viewer inbox` keeps a permanent copy of every message sent to you in a one-to-one conversation (regular private chats and secret chats), with its attachments, the moment Telegram for macOS writes it to disk. The goal is that a message deleted for everyone about a second after it was sent is still in the archive, marked "disappeared". Whether phase 1 reaches that on a real Mac is what the measurement below establishes; until then treat it as the target, not a guarantee.

## What it captures and what it cannot

Captured:

- Incoming messages in private chats with people and in secret chats on this Mac.
- Text, edits (older versions are kept), and every attachment Telegram saves to disk: photos, videos, voice notes, files.
- The time a message disappeared from Telegram's database, as first noticed.

Not captured:

- Groups, channels, bots, Saved Messages, and your own outgoing messages.
- Anything Telegram on this Mac never received. If the Mac is asleep, offline or Telegram is closed while a message is sent and deleted, the server never delivers it, and nothing can recover it.
- Secret chats created on another device. A secret chat exists only on the device it was started on.
- Attachments Telegram did not download. Set Telegram > Settings > Data and Storage > Automatic media download, for private chats, to all media types with the maximum file size.

"Disappeared, first noticed at" means the message vanished from the local database at that time. The database does not say why: a sender delete, a self-destruct timer and a cleared cache look the same.

## How it works

1. A trigger thread checks `stat()` of `account-*/postbox/db/db_sqlite` and `db_sqlite-wal` every 25 ms (about 10 microseconds per check) and wakes a pass on any change. FSEvents is not used here: macOS reports no FSEvents for writes to a WAL that is held open, which is how Telegram uses its database (verified locally and on a CI runner).
2. The service makes an APFS copy-on-write clone of `db_sqlite` and `db_sqlite-wal` (milliseconds, any size). Telegram's own files are never opened.
3. It checks the clone pair is coherent (WAL salts, db size, mtime and change counter unchanged across the clone) and retries if Telegram checkpointed in between. An unverified pass only adds rows it has never seen: it never advances a cursor, records an edit, or marks anything as disappeared.
4. It opens the clone with SQLCipher and reads new t7 rows through the filter: user peers that are not bots and not you, or secret chats; direction incoming or undecodable ("direction unknown" is kept rather than lost).
5. Rows go into `dm_inbox/inbox.sqlite` (plain SQLite, mode 0600, directory 0700). On a verified pass, rows from the last 7 days that are missing from the clone get `gone_at`, and rows whose stored bytes changed get an edit revision. Rows first stored after the clone was taken are never judged by it.
6. Media files are copied into `dm_inbox/objects/<sha256>` as soon as they appear, on their own event thread so a large video never delays a message pass, then linked to messages by `file_id`. Each attachment is labelled full, partial (`_partial`, still downloading) or preview (document thumbnail only). Files never linked to a captured message are pruned after 24 hours.

Use a new directory or an existing Inbox archive, not a general-purpose destination. One writer holds `dm_inbox/.capture.lock` before creating its private staging directory. A refused second writer leaves staging untouched. Completed runs clean only their own scratch space; a crash may leave private data in an abandoned run directory. The archive may not live inside a `tg_*` directory because the daemon prunes and `clean` deletes those.

Inbox schema v2 links attachments only when the file was observed in the same account's media directory. Identical bytes can still share storage. Files seen only in shared directories are not attributed to any account. The viewer refuses v1 archives until the writer upgrades them. Back up the archive before upgrading: old links lack account provenance and are quarantined, not served. Their bytes are retained, but the viewer cannot show those attachments unless their account can be established independently.

Inbox supports legacy key envelopes with the default local passcode. It refuses v2 envelopes, including mixed v1/v2 profiles, rather than silently using a stale key. The normal offline decrypt command is separate. Inbox also refuses `--account` and `--redact` rather than ignoring them. A probe prints private text and identifiers; do not share its output. Do not expose the Inbox routes through a reverse proxy: a loopback address identifies the proxy, not the original caller.

On first start, live capture begins at the current end of the message table and the existing history (and the existing media cache, on its own thread) is imported behind it, so a new message never waits for the import.

Phase 2 (planned): when a message is inserted and deleted faster than one pass, its page still sits in an older WAL frame until Telegram checkpoints. Scavenging those frames closes that gap.

## Setup on the Mac running Telegram

```bash
./tg-viewer setup && source .venv/bin/activate
./tg-viewer inbox --probe          # read-only: what would be kept and dropped
```

Compare the probe output with the Telegram app: the kept list must be your incoming private and secret messages, the dropped list your own messages, groups, channels and bots, and "own peer ids" must be your account. If any of that is wrong, stop and report it before enabling capture.

```bash
./tg-viewer install-inbox          # only after the probe matched the app
./tg-viewer install-launchd        # optional: the periodic daemon and media watcher
./tg-viewer launchd-status
tail -f ~/Library/Logs/tg-viewer-inbox.log
./tg-viewer webui ./tg_continuous/tg_*/parsed_data   # Inbox tab reads ./dm_inbox
```

macOS asks once for permission for "TG Capture Inbox" to read Telegram's data. Allow it. If the service cannot read the container or decrypt the key it exits with an `ERROR:` line in the log and launchd restarts it; it never runs idle silently.

The archive is the only copy of what it holds. `./tg-viewer clean` refuses to delete any directory containing `inbox.sqlite`. Back up `dm_inbox/` to a second disk.

## Phase 1 measurement (owner runs this)

From a second Telegram account, run each case 10 times and record the result:

| Case | Action | Captured (decoded text or playable media) | Latency from log |
|---|---|---|---|
| a | text DM, delete for everyone after about 1 s | | |
| b | secret chat text with a 1 s self-destruct timer | | |
| c | photo, deleted after about 1 s | | |
| d | short video, deleted after about 1 s | | |

A case counts as captured only if the Inbox tab shows the decoded text or a playable attachment, marked disappeared. A log line or a WAL change alone does not count. The log prints `lag=<ms>` per pass with new messages: the time from the trigger noticing the WAL change to the rows being read, before the archive commit. It leaves out up to 25 ms of polling delay and the commit, so it is a lower bound; the send-to-archive time on the real Mac is what the table above measures.
