# Synthetic history adapter harness

This is an offline test harness for archive pagination, not live Telegram sync. It accepts an explicitly named local JSON fixture. It does not contact Telegram, discover sessions, or use credentials.

```sh
tg-viewer-synthetic-import init --archive demo.sqlite
tg-viewer-synthetic-import resume --archive demo.sqlite --account demo --peer alpha --synthetic-pages pages.json
```

`init` creates an empty archive and refuses existing paths. `resume` requires an existing supported archive and both scope values. A fixture for the example:

```json
{"format":"synthetic-history-v1","account":"demo","peer":"alpha","pages":[{"cursor":null,"next":"page2","rows":[[1,"synthetic first"]]},{"cursor":"page2","next":null,"rows":[[2,"synthetic second"]]}]}
```

Each row contains a signed SQLite integer ID and a text string. Cursor strings are nonempty. `cursor: null` denotes the initial request; `next: null` marks completion. A scope mismatch fails. The fixture is validated before its first page is applied. If a requested cursor is missing or the run is interrupted, earlier committed pages remain in the archive. Supply the remaining pages and repeat `resume` for the same account and peer. A completed scope makes no fetch, even if the fixture is no longer present.
