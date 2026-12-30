# Offline search and snapshot verification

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
