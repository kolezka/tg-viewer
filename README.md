# Telegram Data Viewer

[![Tested with Telegram for macOS 13.5.0 (direct download)](https://img.shields.io/badge/Telegram_for_macOS-13.5.0_tested-1683B5)](docs/telegram-13.5-direct-download.md) [![Project checks](https://github.com/kolezka/tg-viewer/actions/workflows/project-checks.yml/badge.svg?branch=main)](https://github.com/kolezka/tg-viewer/actions/workflows/project-checks.yml)

Browse the Telegram history stored on your Mac. `tg-viewer` copies the local app data into a snapshot, reads the messages and media it contains, and opens a searchable archive in your browser. You can reopen that archive later, even when Telegram is closed. Browsing a snapshot needs no Telegram login or API credentials.

[Get started](#quick-start) · [Check your Telegram client](#compatibility) · [Read the usage guide](docs/usage.md)

## Quick start

You need macOS, Python **3.11 or newer**, [uv](https://docs.astral.sh/uv/), [Bun](https://bun.sh), and a [supported Telegram client](#compatibility) with local data. Run these commands in Terminal on the Mac that holds the account. You can open the UI before creating any snapshot. Quit Telegram before starting a new backup so its databases do not change during the copy.

```bash
git clone https://github.com/kolezka/tg-viewer.git
cd tg-viewer
./tg-viewer setup
./tg-viewer webui
```

Open <http://127.0.0.1:5000> on this Mac. On **Dashboard** or **Settings**, click **Choose accounts**, check the local accounts you want to copy and decrypt, then **Run in background**. Nothing is selected by default. You can browse the previous snapshot during the run, reload the page or use **Stop run**. Only a complete result replaces the local view. Shared metadata and logs can still include other accounts.

- To open a saved archive, run `./tg-viewer webui /path/to/parsed_data`. It loads in the background. Add `--port 5001` if needed.
- To start a new backup immediately while serving the UI, use `./tg-viewer webui --run` (all local accounts) or `./tg-viewer webui --run --account ID` (one local account). See [background runs](docs/usage.md#background-runs) for requirements and limits. The existing interactive `./tg-viewer full` still processes first.
- A saved [Telegram account sync](docs/usage.md#telegram-account-sync) archive or a separate [Inbox](docs/inbox.md) (`--inbox DIR`) is independent of local snapshots. The watcher and sync remain opt-in.

## What you can do with a snapshot

| Task | Where to start |
| --- | --- |
| Find a message without remembering the chat | Use **Search** to find messages, people, conversations or files. Select a result to open the conversation. |
| Find a cached attachment | Browse thumbnails in **Media**. A storage record can remain after the file itself is gone. |
| See what changed between two captures | Run `./tg-viewer ghosts OLD NEW` with two `parsed_data` directories. A message missing from the second snapshot is a difference, not proof of who removed it or why. |
| Check that a copy still matches the capture | Run `./tg-viewer verify /path/to/snapshot` on the inner directory containing `snapshot-manifest.json`. Keep a protected copy of the original manifest separately. |
| Use the data outside the viewer | Read the [per-account JSON exports](docs/output-format.md), query the [local API](docs/api.md), or [search from the command line](docs/search-and-integrity.md). |

The archive reflects **what the Mac retained**. It can include cached secret-chat messages or text left in the local search index. It cannot reconstruct a conversation or attachment that is absent from all available sources.

## Compatibility

| Telegram client on macOS | What works | Verification scope |
| --- | --- | --- |
| **Native direct download, 13.5.0 (build 283726)** | Backup, decrypt, parse and browse with the device-bound `.tempkeyEncrypted.v2` format. | A known message was read in the viewer using a protected key file. A separate run read the key automatically from the logged-in user's Keychain. A real profile with a local passcode was not tested. |
| **Native Mac App Store, legacy format** | Backup, decrypt, parse and browse snapshots using `.tempkeyEncrypted`. | The legacy path has automated coverage. The 13.5.0 result above is not a test of the current App Store binary. |
| **Telegram Desktop (`tdata`) and standalone Application Support directories** | Backup only. | Copying these directories does not make their contents browsable. |

For a v2 snapshot, copying the container alone is not enough. See the [13.5.0 compatibility notes](docs/telegram-13.5-direct-download.md) for the tested configuration and the [usage guide](docs/usage.md) for authorized key files, local passcodes and unattended runs.

## Working with private data

Use `tg-viewer` only with accounts and data you are authorized to access. The viewer listens on loopback by default. Keep snapshots, decrypted databases, search indexes and JSON exports in a private location: they can contain readable messages and media. `--redact` masks diagnostic output, **not** the archive or what appears in the browser.

A one-time capture does not require a background service. For recurring snapshots, `./tg-viewer daemon` runs a foreground capture loop. The separate `watcher` command saves newly observed media to a local vault. Run `./tg-viewer help` for capture options before enabling either one. `--account` narrows decryption, parsing and browsing. The traditional `full` workflow still copies all accounts. Runs started through the viewer also limit which account directories are copied.

## Documentation

- [Usage and troubleshooting](docs/usage.md) · [Common errors and fixes](docs/troubleshooting.md)
- [Offline search, snapshot verification and optional timestamps](docs/search-and-integrity.md)
- [System architecture](docs/architecture.md) · [JSON output format](docs/output-format.md) · [HTTP API](docs/api.md)

[MIT license](LICENSE)
