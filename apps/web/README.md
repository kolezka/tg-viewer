# tg-viewer web

React + Bun frontend for the tg-viewer FastAPI backend.

## Scripts

- `bun run dev` — start dev server on http://localhost:5173 (proxies API to localhost:5000)
- `bun run build` — produce `web/dist/` for production
- `bun run codegen`: refresh `src/api/types.ts` from the repository's `openapi.json` without starting an API.
- `bun run typecheck` — `tsc --noEmit`

For development, run `tg-viewer dev` from the repo root — it starts FastAPI on 5000 and Bun on 5173 together.

For combined hosting, `./tg-viewer webui DIR` from the repo root builds the frontend if needed and passes its path to the API via `TG_VIEWER_WEB_DIST`. With that variable unset, the API never mounts a frontend.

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
