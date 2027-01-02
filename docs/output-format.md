# Output format

Layout of `parsed_data/` and the JSON shape of messages and media catalog entries.

## Directory tree

```
parsed_data/
  summary.json                     # Export metadata
  account-{id}/
    peers.json                     # All peers with names, usernames, phones
    messages.json                  # All t7 messages with timestamps + media refs
    messages_fts.json              # Cached/deleted messages from full-text index
    all_messages.json              # t7 + FTS combined and deduplicated
    media_key.json                 # Secret: key for encrypted media, mode 0600, only when the account has one
    media_catalog.json             # All media files with MIME, size, dimensions, conversation links
    conversations_index.json       # Conversation list sorted by message count
    conversations/
      {username_or_name}.json      # Individual conversation with full history
```

## Offline presentation export

From the repository root, select one local JSON array of message objects and a new output file:

```sh
PYTHONPATH=apps python3 -m tg_core.offline_export messages.json --format html --output report.html
PYTHONPATH=apps python3 -m tg_core.offline_export messages.json --format md --output report.md
PYTHONPATH=apps python3 -m tg_core.offline_export messages.json --format csv --output report.csv
```

All three preserve input order and display `peer_id`, `peer_name`, `timestamp`, `date`, `outgoing` and `text`. Missing or null fields display as blank. The exporter does not follow attachment paths or URLs. HTML contains static inline CSS and escaped text, without scripts or external assets. Markdown places field values in literal code blocks. CSV quotes fields and prefixes potentially active spreadsheet values with an apostrophe; that apostrophe is part of the exported data. For downstream spreadsheet imports, choose text columns to avoid automatic type conversions. Keep the original JSON for lossless use.

The command reads the array into memory, does not discover accounts, and will not replace an existing file. It has no parser, backup, server or O5 dependency. A future O5 producer or adapter must supply the documented message-array shape before its output can use this presentation path.

## Export one message's archive observations

```sh
PYTHONPATH=apps python3 -m tg_core.observation_export synthetic.sqlite \
  --account demo --peer sample --message-id 7 --output observations.json
```

This offline command opens an existing supported archive read-only. It writes a private, create-only JSON object tagged `archive_observations`, with `account`, `peer_id`, `message_id` and an `observations` array. Each entry contains `text`, `source`, `observed_at` and `current`. Prior entries follow the archive's recorded sequence, not timestamp order. The last entry is the current local value. Empty text is a valid observation; a missing message fails without creating a report.

These are locally observed changes in text, **not server edit history**. Repeated identical text is not recorded again, and unobserved changes are unknown. An unfinished import can yield observations already committed at the time of export. The command does not resume imports, read client sessions or contact a server.

## Example message JSON

```json
{
  "peer_id": 11049657091,
  "text": "Message content here",
  "outgoing": true,
  "timestamp": 1764974409,
  "date": "2025-12-05T22:40:09+00:00",
  "peer_name": "Channel Name",
  "peer_username": "channel_handle",
  "media": [
    {"file_id": 5203996991054432397, "dc_id": 2, "width": 128, "height": 128,
     "filename": "telegram-cloud-document-2-5203996991054432397"}
  ]
}
```

`outgoing: true` means you sent it; `false` means you received it. For channels, `outgoing` is always `false`. Cached/FTS-only entries set `outgoing: null` (direction not recoverable).

## Example media catalog entry

```json
{
  "filename": "telegram-cloud-photo-size-4-5962787772773288034-y",
  "mime_type": "image/jpeg",
  "size": 487231,
  "media_type": "photo",
  "width": 1280,
  "height": 720,
  "thumbnail": "telegram-cloud-photo-size-4-5962787772773288034-s",
  "linked_message": {
    "peer_id": 10005541293,
    "peer_name": "Group name",
    "timestamp": 1759000793,
    "date": "2025-09-27T19:19:53+00:00"
  }
}
```

`media_type` is one of: `photo`, `video`, `audio`, `gif`, `sticker`, `document`, `avatar`, `deleted`. `linked_message` is null when the file can't be cross-referenced to a parsed message. When present, `linked_message.filename` records the attachment name used by the message, which can differ from the displayed file after folding sizes or aliases. Older catalogs may omit it.

`deleted` marks a tombstone for media Telegram has purged. Telegram gives a cached file a second, extension-bearing name by symlinking `<name>.jpg` at it; when the bytes are dropped the link is left dangling. Such an entry has `size: null` (there is nothing to serve — `/api/media/...` answers `410 Gone`) and a `deleted_target` naming the cache file it pointed at. Its `mime_type` comes from the extension in the dangling name, which is the **only** surviving record of the media's real type: the bare-suffix cache files carry no extension at all. Links whose target is still present in the backup are duplicate views and are not catalogued twice. Like `avatar`, tombstones are excluded from the unfiltered gallery and requested with `?type=deleted`.

`avatar` marks a peer profile picture (`telegram-peer-photo-size-*`) — catalogued for completeness but excluded from the unfiltered `/api/media` gallery, since avatars outnumber conversation photos several times over (3,422 vs 483 in the reference backup). Request them explicitly with `?type=avatar`.

Telegram writes a low-resolution preview alongside every cloud document (`telegram-cloud-document-size-{dc}-{id}-{suffix}`). Those are folded into the full file's `thumbnail` rather than catalogued as separate items; a preview only gets its own entry when the full document is absent from the backup.
