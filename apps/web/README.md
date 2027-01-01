# tg-viewer web

Svelte 5 + TypeScript frontend for the tg-viewer FastAPI backend, built with Vite. Bun is the package manager and script runner. Styling is plain CSS with design tokens in `src/styles.css`; components keep their own scoped styles.

## Scripts

- `bun run dev`: Vite dev server on http://127.0.0.1:5173. Proxies `/api`, `/docs`, `/redoc` and `/openapi.json` to `http://127.0.0.1:5000`, or to `TG_VIEWER_DEV_API` when set.
- `bun run build`: production bundle in `apps/web/dist/`.
- `bun run codegen`: refresh `src/api/types.ts` from the repository's `openapi.json` without starting an API.
- `bun test tests/inbox.test.ts`: paging, polling and thread changes on synthetic data.
- `bun run build && node --test tests/browser.mjs`: the built UI in headless Chrome with mocked requests. Set `CHROME_BIN` for another Chromium executable.
- `bun run typecheck`: `svelte-check` over `.svelte` and `.ts` files, warnings fail the check.

For development, run `./tg-viewer dev DIR` from the repo root. It starts FastAPI on 5000 and Vite on 5173 together. On macOS, AirPlay Receiver may hold port 5000; turn it off or run the API on another port and start `TG_VIEWER_DEV_API=http://127.0.0.1:PORT bun run dev`.

For combined hosting, `./tg-viewer webui DIR` from the repo root builds the frontend if needed and passes its path to the API via `TG_VIEWER_WEB_DIST`. With that variable unset, the API never mounts a frontend.

`./tg-viewer webui` starts without a local snapshot. An optional directory loads in the background; `--first` tolerates an empty or missing directory. `webui --run` explicitly starts a fresh background run. Local-only endpoints answer 503 `archive_not_loaded`. Dashboard, Search and Conversation can read an existing account sync archive. Inbox uses its own `--inbox DIR` or `TG_VIEWER_INBOX` and never starts a capture.

The launcher rebuilds older bundles without account selection on upgrade. To rebuild manually, run `bun install --frozen-lockfile && bun run build` in `apps/web`.

## Layout

- `src/App.svelte`: shell (sidebar, header, routed page).
- `src/lib/router.svelte.ts`: hash routes (`#/`, `#/inbox`, `#/search`, `#/conversation`, `#/people`, `#/media`, `#/traces`, `#/logs`, `#/databases`, `#/tools`, `#/settings`).
- `src/lib/prefs.svelte.ts`: theme and compact sidebar, persisted in `localStorage` under `tg-viewer:prefs`. `index.html` applies them before first paint.
- `src/pages/`: one component per route.
- `src/lib/pipeline.svelte.ts`: pipeline store. Polls `GET /api/pipeline/status` every 1.5 s while a run is active and every 15 s otherwise; feeds the header Pipeline button, `src/components/PipelinePanel.svelte` on the Dashboard and Settings. `PipelineControls.svelte` lists local account folders on demand and supports explicit selection and stopping the active run. `POST /api/pipeline/runs` answering 409 becomes a message, not an error page.
- `src/components/ArchiveNotLoaded.svelte`: shown for missing data, not for Settings or Inbox. `online` and `online_revision` on pipeline status let the UI refresh even when the number of messages is unchanged. `src/api/client.ts` and `src/api/archive.ts` report any 503 `archive_not_loaded` to the store through `onArchiveNotLoaded`.
- Settings reads and writes `GET/PUT /api/settings/collection`. Each switch sends the full object so the two flags stay independent. Turning Local change capture on starts the file watcher on the server and off stops it; Telegram account sync is driven by `src/components/AccountSync.svelte`: login form (api_id, api_hash, phone, then code and optional 2FA password), per-chat progress, Sync now and Log out, all through `/api/account-sync/*`. `src/components/CaptureStatus.svelte` shows the `capture` field of `/api/pipeline/status` (Stopped, Starting, Running, Failed with a redacted reason, Managed by launchd) on the Dashboard panel and in Settings.
- `src/api/client.ts`: typed fetch wrapper over the generated `src/api/types.ts`.

## WebUI-first without real data

Never trigger a real run while checking the UI: `POST /api/pipeline/runs` executes `tg-backup.sh`. To see the not-loaded state safely, start the API on an empty directory with a throwaway settings file:

```sh
mkdir -p /tmp/tgv-empty
cd apps && TG_VIEWER_SETTINGS=/tmp/tgv-settings.json TG_VIEWER_WEB_DIST=$PWD/web/dist uv run python -m api /tmp/tgv-empty --webui-first --port 5180
```

Running, done, failed and skipped stage states need a stubbed `/api/pipeline/status` (mocked fetch or a stub server); there is no env-gated fake executor.

Flipping Local change capture in that setup would start the real `tool.tg_watcher`. For UI checks, add the test-only `TG_VIEWER_TEST_FAKE_CAPTURE` variable: `ok` reports a running watcher, `fail` reports a start failure, `launchd` reports "Managed by launchd". It starts no process and never reads Telegram data. Do not set it for real use:

```sh
cd apps && TG_VIEWER_TEST_FAKE_CAPTURE=ok TG_VIEWER_SETTINGS=/tmp/tgv-settings.json TG_VIEWER_WEB_DIST=$PWD/web/dist uv run python -m api /tmp/tgv-empty --webui-first --port 5180
```

## Separate static host and API

From the repo root, start the API against a parsed export. This example uses the synthetic test fixture. No capture or decryption is involved.

```sh
uv sync --locked --no-dev
TG_VIEWER_CORS_ORIGINS=http://127.0.0.1:8000 uv run --no-dev tg-viewer-api apps/api/tests/fixtures/mini-parsed
```

In another shell, build and serve the frontend:

```sh
cd apps/web
bun install --frozen-lockfile
TG_VIEWER_API_BASE=http://127.0.0.1:5000 bun run build
python3 -m http.server 8000 --bind 127.0.0.1 --directory dist
```

Open `http://127.0.0.1:8000`. Pipeline controls are read-only across origins. To control a run, use combined hosting or the same-origin Vite proxy. `TG_VIEWER_API_BASE` is the API origin, without `/api`. Omit it for same-origin builds. Rebuild when changing origins or switching back to combined hosting. `TG_VIEWER_CORS_ORIGINS` accepts comma-separated exact frontend origins and defaults to none. CORS is not authentication: keep the API on loopback when viewing private exports.

## Contract checks

From the repo root, `uv run tg-viewer-openapi` regenerates `openapi.json`. `uv run tg-viewer-openapi --check` compares without writing. Run `bun run codegen` in `apps/web` after contract changes. Neither command needs a running backend.
