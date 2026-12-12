# Telegram 13.5 direct-download compatibility

**Status: the original backup, decrypt, parse and view workflow is not restored.** This note tracks [issue #47](https://github.com/kolezka/tg-viewer/issues/47) for the direct-download macOS build. It does not establish when the format changed or what the App Store build does.

## Target and evidence

The input was `Telegram-13.5.0.283726.app.zip`, SHA-256 `22d3f1f6af7a04841829d4dc6ee3b05731d20d7d6d2bb412c9e58c4ba650e75a`. REA 7.0.0 inspected the extracted bundle locally on macOS, without opening Telegram or reading an account. The commands below take the path to the extracted app as `$APP`.

| REA command | Observation | Evidence ID |
| --- | --- | --- |
| `rea inspect-plist "$APP" --json` | `ru.keepcoder.Telegram`, version `13.5.0`, build `283726`, `SOURCE=STABLE`, `TGLoomFlavour=stable`. | `ev_2c38b71d49cd003fca36d90cce7124106234b774669fda605ee91879295cff3b` |
| `rea inspect-signature "$APP" --json` | The inspected arm64 slice identifies a Developer ID Application signer and declares the `6N38VWS5BX.ru.keepcoder.Telegram` app group. This inspection is not certificate trust validation. | `ev_5f18d895cd9f1d7d5bc66b19801f48c82fdee38bc1c22087699200f9b7683f18` |
| `rea inspect-plist "$APP" --relative-path Contents/Resources/en.lproj/Localizable.strings --json` | The shipped English resources name “Export Chat History…” and “Export Telegram Data”. The latter has a “Machine-readable JSON” format label. | `ev_9662b6785200091ea83b8d4a6b603926cb15ceec3edc01994a3ffd15bc7a00a3` |

A flavour name is not an observed filesystem write. An export menu label does not establish that the action is enabled for a given account, what JSON it produces, or that `tg-viewer` can import it.

## What the viewer does today

Tested at `723949d` with synthetic files and no live account:

| Input and operation | Observed result |
| --- | --- |
| Container with a `stable/` directory but no `appstore/`; run `tool.lane_preflight` on its root | `appstore: missing`, `stable: accessible`, exit 0. This checks directory access only. |
| Same synthetic home, with `stable/account-1/postbox/db/` and a marker named `stable/.tempkeyEncrypted.v2`; run `apps/tool/tg-backup.sh DEST --batch` | `Expected appstore directory not found`, exit 1. Backup fails before it examines a key file. |
| Existing `appstore/` layout with a synthetic v2 envelope, alone or alongside the legacy file | Backup preserves the original filenames and bytes, `tg-viewer verify` checks the manifest, and an in-progress `.writing-` file is not copied. The v2-only case warns that the viewer cannot decrypt it. |

For the last row, run `uv run --frozen python -m pytest -q apps/api/tests/test_snapshot_manifest.py`. The synthetic envelope is a copy test, not a valid decryption vector. Do not rename a v2 envelope to the legacy filename or move a live account between lanes to work around discovery.

## Installed build: directory check (2026-12-12)

On one Mac, the installed bundle reported `ru.keepcoder.Telegram`, `13.5.0`, build `283726`, and `SOURCE=STABLE`. In its app group, `stable` was a symbolic link naming the sibling `appstore` directory. This check read the installed plist, directory entry types and link text only. It did not enumerate accounts, open key files or read a database.

The `stable`-only failure above does **not** describe this installation: `appstore` exists. To separate directory discovery from decryption, we reproduced the observed layout locally with `stable -> appstore`, a synthetic WAL marker and a dummy `.tempkeyEncrypted.v2` in `appstore/`. The batch backup and `tg-viewer verify` both succeeded. The saved marker matched the input bytes and its manifest hash. This is not a successful backup of the live profile or a test of a real v2 envelope. Do not change the live symlink on the basis of the `stable`-only fixture.

## Acceptance test still needed

1. On a disposable macOS profile, use this exact build with a dedicated test account and a chat containing one unique, non-personal message. Record the expected text and the lane used by the app. Do not use a production account or commit any profile, export, key, or binary.
2. Exercise the normal user-authorized workflow. For an independent reference, if Telegram offers a JSON export for the test account, export only the test conversation and verify that it contains the expected message. Respect any confirmation or delay Telegram requests.
3. Run the viewer's original backup, decrypt, parse and view workflow. In the viewer, verify the expected text **in the expected conversation**. Keep the issue open until that succeeds. A successful vendor export is a reference for comparison, not a replacement for this test.
