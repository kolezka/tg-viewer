# tg-viewer web

Svelte 5 + TypeScript frontend for the tg-viewer FastAPI backend, built with Vite. Bun is the package manager and script runner. Styling is plain CSS with design tokens in `src/styles.css`; components keep their own scoped styles.

## Scripts

- `bun run dev`: Vite dev server on http://127.0.0.1:5173. Proxies `/api`, `/docs`, `/redoc` and `/openapi.json` to `http://127.0.0.1:5000`, or to `TG_VIEWER_DEV_API` when set.
- `bun run build`: production bundle in `apps/web/dist/`.
- `bun run codegen`: refresh `src/api/types.ts` from the repository's `openapi.json` without starting an API.
- `bun run typecheck`: `svelte-check` over `.svelte` and `.ts` files, warnings fail the check.

For development, run `./tg-viewer dev DIR` from the repo root. It starts FastAPI on 5000 and Vite on 5173 together. On macOS, AirPlay Receiver may hold port 5000; turn it off or run the API on another port and start `TG_VIEWER_DEV_API=http://127.0.0.1:PORT bun run dev`.

For combined hosting, `./tg-viewer webui DIR` from the repo root builds the frontend if needed and passes its path to the API via `TG_VIEWER_WEB_DIST`. With that variable unset, the API never mounts a frontend.

## Layout

- `src/App.svelte`: shell (sidebar, header, routed page).
- `src/lib/router.svelte.ts`: hash routes (`#/`, `#/search`, `#/people`, `#/media`, `#/traces`, `#/logs`, `#/databases`, `#/tools`, `#/settings`).
- `src/lib/prefs.svelte.ts`: theme and compact sidebar, persisted in `localStorage` under `tg-viewer:prefs`. `index.html` applies them before first paint.
- `src/pages/`: one component per route. Search, People, Media, File traces and Archive tools are placeholders that list the endpoints they will use.
- `src/api/client.ts`: typed fetch wrapper over the generated `src/api/types.ts`.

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

Open `http://127.0.0.1:8000`. `TG_VIEWER_API_BASE` is the API origin, without `/api`. Omit it for same-origin builds. Rebuild when changing origins or switching back to combined hosting. `TG_VIEWER_CORS_ORIGINS` accepts comma-separated exact frontend origins and defaults to none. CORS is not authentication: keep the API on loopback when viewing private exports.

## Contract checks

From the repo root, `uv run tg-viewer-openapi` regenerates `openapi.json`. `uv run tg-viewer-openapi --check` compares without writing. Run `bun run codegen` in `apps/web` after contract changes. Neither command needs a running backend.
