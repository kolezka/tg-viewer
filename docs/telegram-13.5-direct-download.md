# Telegram 13.5 direct-download compatibility

**Status: the owner viewed a known test message from build 283726. Keychain lookup without a key file was verified in a separate run.** This note tracks [issue #47](https://github.com/kolezka/tg-viewer/issues/47) for the direct-download macOS build. It does not establish when the format changed or what the App Store build does.

## Target and evidence

The input was `Telegram-13.5.0.283726.app.zip`, SHA-256 `22d3f1f6af7a04841829d4dc6ee3b05731d20d7d6d2bb412c9e58c4ba650e75a`. REA 7.0.0 inspected the extracted bundle locally on macOS, without opening Telegram or reading an account. The commands below take the path to the extracted app as `$APP`.

| REA command | Observation | Evidence ID |
| --- | --- | --- |
| `rea inspect-plist "$APP" --json` | `ru.keepcoder.Telegram`, version `13.5.0`, build `283726`, `SOURCE=STABLE`, `TGLoomFlavour=stable`. | `ev_2c38b71d49cd003fca36d90cce7124106234b774669fda605ee91879295cff3b` |
| `rea inspect-signature "$APP" --json` | The inspected arm64 slice identifies a Developer ID Application signer and declares the `6N38VWS5BX.ru.keepcoder.Telegram` app group. This inspection is not certificate trust validation. | `ev_5f18d895cd9f1d7d5bc66b19801f48c82fdee38bc1c22087699200f9b7683f18` |
| `rea inspect-plist "$APP" --relative-path Contents/Resources/en.lproj/Localizable.strings --json` | The shipped English resources name “Export Chat History…” and “Export Telegram Data”. The latter has a “Machine-readable JSON” format label. | `ev_9662b6785200091ea83b8d4a6b603926cb15ceec3edc01994a3ffd15bc7a00a3` |

A flavour name is not an observed filesystem write. An export menu label does not establish that the action is enabled for a given account, what JSON it produces, or that `tg-viewer` can import it.

## Historical directory and backup checks

Tested at `723949d` with synthetic files and no live account:

| Input and operation | Observed result |
| --- | --- |
| Container with a `stable/` directory but no `appstore/`; run `tool.lane_preflight` on its root | `appstore: missing`, `stable: accessible`, exit 0. This checks directory access only. |
| Same synthetic home, with `stable/account-1/postbox/db/` and a marker named `stable/.tempkeyEncrypted.v2`; run `apps/tool/tg-backup.sh DEST --batch` | `Expected appstore directory not found`, exit 1. Backup fails before it examines a key file. |
| Existing `appstore/` layout with a synthetic v2 envelope, alone or alongside the legacy file | Backup preserves the original filenames and bytes, `tg-viewer verify` checks the manifest, and an in-progress `.writing-` file is not copied. The v2-only case prints how to export the device key and pass it with `--device-key`. |

For the last row, run `uv run --frozen python -m pytest -q apps/api/tests/test_snapshot_manifest.py`. The synthetic envelope is a copy test, not a valid decryption vector. Do not rename a v2 envelope to the legacy filename or move a live account between lanes to work around discovery.

## Installed build: directory check (2026-12-12)

On one Mac, the installed bundle reported `ru.keepcoder.Telegram`, `13.5.0`, build `283726`, and `SOURCE=STABLE`. In its app group, `stable` was a symbolic link naming the sibling `appstore` directory. This check read the installed plist, directory entry types and link text only. It did not enumerate accounts, open key files or read a database.

The `stable`-only failure above does **not** describe this installation: `appstore` exists. To separate directory discovery from decryption, we reproduced the observed layout locally with `stable -> appstore`, a synthetic WAL marker and a dummy `.tempkeyEncrypted.v2` in `appstore/`. The batch backup and `tg-viewer verify` both succeeded. The saved marker matched the input bytes and its manifest hash. This is not a successful backup of the live profile or a test of a real v2 envelope. Do not change the live symlink on the basis of the `stable`-only fixture.

## v2 key envelope (2026-12-12)

Ghidra 12.2 decompiled the arm64 slice of `SharedCore.framework` (`AppEncryptionParameters`) and the device key provider in the main executable. The layout and key schedule below were then confirmed on a real 145-byte envelope from the test Mac: the device key check matched, the HMAC matched and decryption produced 48 bytes with valid padding. The database opened with the recovered key and salt. Only the no-passcode case was confirmed on real data. The passcode branch follows the decompiled code and is covered by synthetic tests only.

Layout of a 145-byte `TGKEY003` envelope, as built by the function at `0x4394` in the arm64 slice:

| Offset | Length | Content |
| --- | --- | --- |
| 0 | 8 | `TGKEY003` |
| 8 | 4 | PBKDF2 iteration count, big-endian. `0` when no local passcode is set. |
| 12 | 1 | Version byte. Bit 0 is set when the passcode differs from the default. Bit 1 is copied from a builder flag whose meaning is unknown. |
| 13 | 4 | Device key check |
| 17 | 16 | Salt |
| 33 | 16 | AES IV |
| 49 | 64 | AES-256-CBC ciphertext of the 48-byte key and salt, with PKCS7 padding |
| 113 | 32 | HMAC-SHA256 over bytes 0 to 112 |

In the device-bound `TGKEY003` builder, the default passcode produces a zero iteration count and clears bit 0. Any other passcode produces 600000 iterations and sets bit 0. The viewer rejects a disagreement before PBKDF2 and does not interpret bit 1. This check is specific to `TGKEY003`, not the app's separate non-device-bound format.

Key schedule, from `envelopeKeyLocked:passcode:` and its helpers:

- No local passcode: `keyMaterial = HMAC-SHA256(deviceKey, "telegram.database.kek.v3")`.
- With a local passcode: `keyMaterial = HMAC-SHA256(deviceKey, "telegram.database.kek.v3" || PBKDF2-HMAC-SHA256(passcode, salt, iterations))`. The decompiled app helper builds the message as the label with the derived bytes appended and keys the HMAC with the device key. The viewer accepts only the two counts emitted by this builder, 0 and 600000. An unauthenticated header cannot request more work.
- `encKey = HMAC-SHA256(keyMaterial, "telegram.database.encryption.v2")`
- `authKey = HMAC-SHA256(keyMaterial, "telegram.database.authentication.v2")`
- The device key check holds the first 4 bytes of `HMAC-SHA256(deviceKey, "telegram.database.device-key-check.v3")`, so a candidate key can be tested without decrypting anything.

The device key is 32 random bytes that Telegram stores as a generic password in the macOS Keychain: service `org.telegram.database.device-key.v1`, account `profile.<last path component of the app base path>` (`profile.stable` on the checked Mac). The app queries it with `kSecUseDataProtectionKeychain` set, `kSecAttrSynchronizable` unset, and its shared access group, and adds new items with `kSecAttrAccessibleAfterFirstUnlock`. A consequence for the viewer: a container copy alone cannot decrypt a `TGKEY003` envelope. The keychain entry from the same Mac is also required.

Normally no export is needed: approve the Keychain prompt in a logged-in Terminal on the source Mac. Treat a separately supplied key file as a secret for all accounts in the container.

Observed on the test Mac (macOS 27.0.1): the keychain item exists (created 2026-12-10 02:38 UTC). Reading its value with `security find-generic-password -w` from an SSH session failed with error 36. In a GUI session the owner exported it successfully. The export was deleted from the Mac after the check.

## Encrypted media files (2026-12-30)

This build also encrypts files in `postbox/media`. They start with `TGMBENC1`. The format is public in Telegram-iOS (`submodules/Postbox/Sources/MediaBoxFileCipher.swift`).

| Offset | Length | Content |
| --- | --- | --- |
| 0 | 8 | `TGMBENC1` |
| 8 | 4 | Version byte `1`, then three zero bytes |
| 12 | 4 | Key id, little-endian |
| 16 | 16 | AES-CTR IV |
| 32 | 32 | HMAC-SHA256 over bytes 0 to 31 |
| 64 | rest | AES-256-CTR data |

The account database holds the key in table `t0`, key `8`: a 4-byte little-endian key id and a 32-byte raw key. The content key is `HMAC-SHA256(rawKey, "telegram.mediabox.v1.content")` and the header key is `HMAC-SHA256(rawKey, "telegram.mediabox.v1.header")`. The file data itself carries no MAC, so a damaged file is not detected.

`parse` saves the key as `media_key.json` (mode 0600) next to the account's export, and the web UI decrypts files when they are requested. Files in the backup are not modified. Exports made before this change must be parsed again. Anyone with both `media_key.json` and the backup can read the media.

The DM inbox and the media watcher still store encrypted files as they are, without decrypting them.

## Result on the test account

A run with a protected key file opened the SQLCipher database, parsed 29 messages across four conversations, and showed the expected test message in the web UI. A separate no-key-argument run in a logged-in Terminal parsed 29 messages across four conversations. The second run did not independently recheck the message text in the browser.

These checks cover the direct-download build, the observed `stable -> appstore` layout, and a profile without a local passcode. A real passcode-protected v2 envelope and a current App Store build were not part of those checks. The tests use synthetic passcode and legacy fixtures; they do not establish compatibility with every Telegram version or layout.
