```text
  ████████╗ ██████╗       ██╗   ██╗██╗███████╗██╗    ██╗███████╗██████╔╗
  ╚══██╔══╝██╔════╝       ██║   ██║██║██╔════╝██║    ██║██╔════╝██╔══██╗
     ██║   ██║  ███╗█████╗ ██║   ██║██║█████╗  ██║ █╗ ██║█████╗  ██████╔╝
     ██║   ██║   ██║╚════╝ ╚██╗ ██╔╝██║██╔══╝  ██║███╗██║██╔══╝  ██╔══██╗
     ██║   ╚██████╔╝        ╚████╔╝ ██║███████╗╚███╔███╔╝███████╗██║  ██║
     ╚═╝    ╚═════╝          ╚═══╝  ╚═╝╚══════╝ ╚══╝╚══╝ ╚══════╝╚═╝  ╚═╝
```

# Telegram Data Viewer

[![Project checks](https://github.com/kolezka/tg-viewer/actions/workflows/project-checks.yml/badge.svg)](https://github.com/kolezka/tg-viewer/actions/workflows/project-checks.yml)

macOS toolkit for extracting, decrypting, and browsing Telegram messages — including deleted messages and secret chats.

> All processing is local and offline. No network connections, no API calls.

## Search synthetic parsed messages offline

`tg-viewer-search` is installed with the viewer Python package. It needs standard Python SQLite with FTS5 enabled, not SQLCipher or a running server. From a checkout, use `PYTHONPATH=apps python3 -m tg_core.offline_search` in place of `tg-viewer-search`.

```sh
# Example input: synthetic-a.json contains [{"text":"Fold a paper lantern"}].
tg-viewer-search build demo.sqlite synthetic-a.json
tg-viewer-search search demo.sqlite 'paper lantern' --limit 5
```

`build OUTPUT INPUT [INPUT ...]` reads only the named UTF-8 JSON files, one whole array at a time. Each element must be an object with a string `text`; all other fields are ignored. Empty arrays are valid. Malformed input fails the entire build. The plaintext index stores message text and absolute input paths. The output must not exist; publishing requires hard-link support in its parent directory. To rebuild, choose a new output name.

`search INDEX PHRASE` opens the finished index read-only and prints a JSON array of `{source, offset, text}` matches (or `[]`). A phrase matches adjacent tokens under SQLite's default `unicode61` tokenizer, not arbitrary substrings or FTS operators. Results are ranked by relevance, then insertion order. The limit defaults to 20 (range 1 to 1000). `offset` is the zero-based position in that input array, not a stable message ID. Duplicate inputs and duplicate records are not merged. There is no history or revision tracking.

## Search one imported archive conversation

```sh
tg-viewer-archive-search ./archive.sqlite '50%_off' --account demo --peer group-a --limit 10
```

This separate command reads an explicitly named v2 SQLite archive, without opening a client session or building a second plaintext index. From a checkout, use `PYTHONPATH=apps python3 -m tg_core.archive_search`. Both scope flags are required. Matching is a case-sensitive literal substring of **current text**: `%` and `_` have no special meaning. Prior observations are not searched.

JSON output includes `account`, `peer`, `backfill_finished` and `matches`. Each match contains the stable `message_id` within that account and peer, `text`, `source` and `observed_at`. Results are ordered by ascending message ID; `--limit` defaults to 20 and accepts 1 to 1000. An empty list means no match in the imported rows. When `backfill_finished` is false, further imports may add matches. A missing or unsupported archive or a scope never imported is an error, not an empty result.

A rare or absent substring can require scanning the whole selected conversation even with a small limit. FTS could be a future option for larger archives; this command neither requires FTS nor writes an index.

## How it works

The pipeline has two stages:

1. **Extract** (`apps/tool/`) — copy Telegram's data, decrypt the SQLCipher databases, parse the Postbox binary format into JSON.
2. **View** (`apps/api/` + `apps/web/`): a FastAPI backend serves the parsed JSON; a Svelte frontend (built with Vite and Bun) renders it in the browser.

```mermaid
flowchart LR
    A["<b>apps/tool/tg-backup.sh</b><br/>Copy app data"] --> B["<b>apps/tool/tg_appstore_decrypt.py</b><br/>Decrypt SQLCipher"]
    B --> C["<b>apps/tool/postbox_parser.py</b><br/>Parse messages"]
    C --> D["<b>apps/api</b> + <b>apps/web</b><br/>Browse in browser"]

    style A fill:#4a9eff,color:#fff,stroke:none
    style B fill:#ff6b6b,color:#fff,stroke:none
    style C fill:#ffa94d,color:#fff,stroke:none
    style D fill:#51cf66,color:#fff,stroke:none
```

`./tg-viewer full` runs the entire pipeline in one command.

## Snapshot integrity

Every new backup records a `snapshot-manifest.json` before decrypt or parse. Pass the **inner snapshot directory** containing that file, not the destination enclosing it:

```bash
./tg-viewer verify "$snapshot"
```

Exit 0 means the recorded paths, regular-file SHA-256 digests and media link targets match. Under `account-*/postbox/media/`, a file symlink is recorded as `{"symlink": "<target>"}` without opening its target. A dangling link records the link text, not evidence that the photo exists. Directory links and symlinks elsewhere in the evidence tree are still rejected. Verification also fails on missing, added or changed evidence, unreadable files, special files, or an absent manifest (including old backups). It ignores the manifest itself and the top-level `decrypted_data/` and `parsed_data/` output directories. It does not check empty directories, ownership, permissions, timestamps or hardlink identity. Keep the snapshot stationary during hashing. Every scan reads every evidence file, including hardlinked files in successive captures.

This checks the bytes **copied**, not whether Telegram's live database was consistent, whether rsync missed a file, or who captured it. Someone able to replace both files and manifest can pass an unanchored check. Keep a protected copy of the original manifest outside the snapshot; its paths may be sensitive.

### Optional RFC 3161 timestamp

With `openssl ts` on PATH, create a binary request outside the snapshot. Nothing contacts a timestamp authority automatically:

```bash
./tg-viewer timestamp-request "$snapshot" > capture.tsq
```

Have a trusted TSA sign the query locally, or explicitly send **only the query** to your chosen TSA (HTTP content type `application/timestamp-query`). The query includes the manifest digest and a nonce, not file names or contents. An external TSA sees that digest and your connection details. Retain its DER timestamp response, the request and an independently trusted CA bundle outside the snapshot.

```bash
./tg-viewer verify-timestamp "$snapshot" capture.tsr trusted-tsa-ca.pem
openssl ts -verify -queryfile capture.tsq -in capture.tsr -CAfile trusted-tsa-ca.pem
```

The first command checks the snapshot and binds the signed time to the exact manifest bytes; the second also checks the original request nonce. The TSA must include any required intermediate certificates in its response. A valid timestamp establishes that the digest existed by the TSA's stated time, not when acquisition happened. Offline verification does not fetch revocation information or establish a full chain of custody.

## Quick start

```bash
# 1. One-shot setup: creates .venv/, installs Python + Bun deps, builds the frontend
./tg-viewer setup
source .venv/bin/activate

# 2. Full pipeline: backup → decrypt → parse → web UI on http://127.0.0.1:5000
./tg-viewer full

# 3. Clean up when done
./tg-viewer clean
```

> Quit Telegram before running backup to avoid database locks.

`./tg-viewer setup` handles everything: `uv sync --locked` builds a
project-local `.venv/` from `uv.lock` for the Python backend (`apps/api`)
and extraction tool (`apps/tool`), plus `bun install && bun run build`
for the Svelte frontend (`apps/web`). On a fresh clone you only need
Python 3.11+, [uv](https://docs.astral.sh/uv/), Bun, and a working
Telegram install. Setup stops with an install hint if uv is missing.

## Commands

| Command | Description |
|---------|-------------|
| `./tg-viewer full [DIR]` | Run complete workflow: backup, decrypt, parse, web UI |
| `./tg-viewer backup [DIR]` | Create backup of Telegram data |
| `./tg-viewer decrypt DIR` | Decrypt databases (App Store `.tempkeyEncrypted`) |
| `./tg-viewer parse DIR` | Parse Postbox binary format into messages/peers/conversations |
| `./tg-viewer webui DIR` | Start web UI to browse parsed data |
| `./tg-viewer webui --first [DIR]` | Start web UI before any archive exists; run Backup, Decrypt, Parse and Load archive from Settings and watch them on the Dashboard |
| `./tg-viewer clean` | Remove all backup, decrypted, and parsed data |
| `./tg-viewer setup` | Create `.venv/`, install Python + Bun deps, build the frontend |

## Web UI

Served at `http://127.0.0.1:5000`. The FastAPI app at `apps/api/` mounts the
Svelte bundle from `apps/web/dist/` and serves the JSON-over-HTTP API at
`/api/*`.

### WebUI-first startup

`./tg-viewer webui --first` (optionally with a `DIR` that may be missing or
empty) starts the server with no archive. Every data page shows "Archive not
loaded yet, see pipeline status" instead of errors. The header Pipeline button
and the Dashboard pipeline panel show each stage (Backup, Decrypt, Parse, Load
archive) as Waiting, Running, Done, Failed or Skipped with start time, duration
and a redacted failure reason. Settings has "Run full pipeline again" (disabled
while a run is active; a second start gets 409 and a message) and two
independent switches, Local change capture and Telegram account sync. Both are
off by default. Turning Local change capture on starts the FSEvents file watcher
(`tool.tg_watcher`, vault in `./tg_vault` or `$TG_VIEWER_VAULT`) under the
server; turning it off stops it. With the flag on, `python -m api` starts the
watcher again at boot. If the launchd watcher agent from `install-launchd` is
already running, the server starts nothing and shows "Managed by launchd". The
Dashboard and Settings show the capture state, start time, last captured event
and a redacted failure reason. Telegram account sync logs in to
your own account through a new session this app creates and copies your chats
into a local archive store; see [docs/usage.md](docs/usage.md#telegram-account-sync).

| Tab | What it shows |
|-----|---------------|
| **Messages** | Flat list of all messages, search across all conversations |
| **Chats** | Conversation list with type filters (Secret, Cached/Deleted, Users, Channels, Bots, Groups) |
| **Media** | Grid of every cached file with thumbnails, type filters, and lightbox preview |
| **Users** | All peers with names, usernames, and phone numbers |
| **Databases** | Per-account decryption status |

## Supported Telegram versions

| Version | Location | Status |
|---------|----------|--------|
| App Store | `~/Library/Group Containers/6N38VWS5BX.ru.keepcoder.Telegram` | Full support |
| Desktop | `~/Library/Application Support/Telegram Desktop` | Backup only |
| Standalone | `~/Library/Application Support/Telegram` | Backup only |

## Roadmap

Planned sources beyond the macOS App Store client:

- **iPhone (iOS)** — extract Telegram data from local iTunes/Finder backups (`~/Library/Application Support/MobileSync/Backup/`), or from a jailbroken device's app container. Targets the same Postbox database format that ships with the iOS app, so most of the existing decrypt + parse pipeline should apply with adjusted paths and a different keychain unwrap step.
- **Android** — pull Telegram's app data via ADB on rooted devices (`/data/data/org.telegram.messenger/`) or from a full device backup. Android uses a different on-disk schema (SQLite + `cache4.db`, not Postbox), so this needs a separate parser alongside the existing one.
- **Telegram Desktop (tdesktop)** — the official cross-platform desktop client (distinct from the macOS App Store build that's already supported). Stores data under `tdata/` with its own MTProto-based encryption scheme. Currently `tg-viewer` only backs these directories up; full decrypt + parse support is on the roadmap.

Contributions welcome — see [docs/architecture.md](docs/architecture.md) for the decryption and parsing flow that any new source would need to plug into.

## Requirements

- macOS with Telegram installed
- Python 3.7+
- Dependencies: `sqlcipher3`, `cryptography`, `fastapi`, `uvicorn`, `pydantic`
- Bun (for the Svelte frontend), install from [bun.sh](https://bun.sh)

## Documentation

- [docs/usage.md](docs/usage.md) — step-by-step usage and common scenarios (re-parse, custom passcode, `--redact`, multi-account, jq queries)
- [docs/architecture.md](docs/architecture.md) — subsystem layout, scripts table, decryption flow, key derivation, Postbox schema
- [docs/output-format.md](docs/output-format.md) — `parsed_data/` tree and JSON shape of messages and media entries
- [docs/api.md](docs/api.md) — Swagger / ReDoc / OpenAPI schema endpoints
- [docs/troubleshooting.md](docs/troubleshooting.md) — common failure modes and fixes

## License

MIT — see [LICENSE](LICENSE).
