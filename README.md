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

## How it works

The pipeline has two stages:

1. **Extract** (`apps/tool/`) — copy Telegram's data, decrypt the SQLCipher databases, parse the Postbox binary format into JSON.
2. **View** (`apps/api/` + `apps/web/`) — a FastAPI backend serves the parsed JSON; a React + Bun frontend renders it in the browser.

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

`./tg-viewer setup` handles everything: a project-local `.venv/` for the
Python backend (`apps/api`) and extraction tool (`apps/tool`), plus
`bun install && bun run build` for the React frontend (`apps/web`).
On a fresh clone you only need Python 3.11+, Bun, and a working Telegram
install — `setup` does the rest.

## Commands

| Command | Description |
|---------|-------------|
| `./tg-viewer full [DIR]` | Run complete workflow: backup, decrypt, parse, web UI |
| `./tg-viewer backup [DIR]` | Create backup of Telegram data |
| `./tg-viewer decrypt DIR` | Decrypt databases (App Store `.tempkeyEncrypted`) |
| `./tg-viewer parse DIR` | Parse Postbox binary format into messages/peers/conversations |
| `./tg-viewer webui DIR` | Start web UI to browse parsed data |
| `./tg-viewer clean` | Remove all backup, decrypted, and parsed data |
| `./tg-viewer setup` | Create `.venv/`, install Python + Bun deps, build the frontend |

## Web UI

Served at `http://127.0.0.1:5000`. The FastAPI app at `apps/api/` mounts the
React bundle from `apps/web/dist/` and serves the JSON-over-HTTP API at
`/api/*`.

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
- Bun (for the React frontend) — install from [bun.sh](https://bun.sh)

## Documentation

- [docs/usage.md](docs/usage.md) — step-by-step usage and common scenarios (re-parse, custom passcode, `--redact`, multi-account, jq queries)
- [docs/architecture.md](docs/architecture.md) — subsystem layout, scripts table, decryption flow, key derivation, Postbox schema
- [docs/output-format.md](docs/output-format.md) — `parsed_data/` tree and JSON shape of messages and media entries
- [docs/api.md](docs/api.md) — Swagger / ReDoc / OpenAPI schema endpoints
- [docs/troubleshooting.md](docs/troubleshooting.md) — common failure modes and fixes

## License

MIT — see [LICENSE](LICENSE).
