# API documentation

The web UI exposes a FastAPI backend. Once running, interactive API docs are at:

- Swagger UI: http://127.0.0.1:5000/docs
- ReDoc: http://127.0.0.1:5000/redoc
- OpenAPI schema: http://127.0.0.1:5000/openapi.json

The OpenAPI schema is the source of truth for the Svelte frontend's TypeScript types: generate client types from `/openapi.json` rather than hand-rolling them.


## Local pipeline

`python -m api` from `apps/` serves without a local archive. Give an archive path for a background load, or `--run-pipeline` for a fresh background run. Local-only data endpoints return 503 `archive_not_loaded` until the first load succeeds. Status, settings and independent data sources remain available.

- `GET /api/pipeline/accounts` lists local `{id, name}` choices on request. IDs are decimal **strings**, not JavaScript numbers. The server's `--account` filter is an upper bound.
- `POST /api/pipeline/runs` with `{"accounts":["1","2"]}` starts one job (202). Empty, repeated, unknown or stale selections are rejected (422). Legacy `{}` or a zero-byte JSON request body means all local databases allowed by the server, not an empty selection. Explicit `null` is rejected. The viewer always sends an explicit nonempty list.
- `GET /api/pipeline/status` shows the current archive, latest run, stages and any stop request. An initial archive open has just the load stage. `GET /api/pipeline/runs` returns up to 20 runs since startup, newest first. Identifiers of selected accounts are not in run history.
- `POST /api/pipeline/runs/{run_id}/cancel` with `{}` requests cancellation (202). Keep polling until the state is `cancelled`. A second start while busy, or a stop for an inactive run, returns 409. Shutdown stops the active job.

Account discovery and both POSTs require a local client (loopback, or this machine connecting directly to its own listening IP). Use `Content-Type: application/json` for writes. Keep the unauthenticated API local.
