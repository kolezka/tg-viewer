# Offline synthetic archive updates

`tg_core.archive_store.apply_synthetic_updates` applies one caller-supplied fixture batch to a completed v2 backfill. It is a library call, never part of normal history sync. The caller supplies an idle SQLite connection, an exact account and peer, an iterable of `(integer message_id, string text)` pairs in observation order, a nonblank source label, and a nonnegative integer observation time. Use synthetic data only.

```python
apply_synthetic_updates(db, 'fixture-account', 'fixture-peer', expected=0,
                        next_cursor=1, rows=[(7, 'revised fixture text')],
                        source='fixture-batch-1', observed_at=20)
```

The two cursors are fixture sequence numbers, not message IDs, timestamps, history page tokens or Telegram protocol state. Start with `expected=0` for each scope; thereafter pass its last committed cursor. `next_cursor` must be larger and fit a signed SQLite integer. An empty batch may advance the checkpoint. A stale or repeated batch is rejected even if its text matches.

The first successful batch adds `synthetic_update_checkpoints(account, peer, cursor)` without changing the v2 version or touching `history`. Missing and unfinished backfills cannot start an update stream. A transaction checks and advances the scoped checkpoint, upserts current text, and uses the existing trigger to preserve prior text and provenance. Repeated text keeps its previous provenance. A failure during iteration or writing rolls the entire batch back; retry from the last committed cursor.

Missing rows do not imply deletion. There is no client, session, network access, scheduler, or discovery of fixture data in this reader.
