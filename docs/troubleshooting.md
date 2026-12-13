# Troubleshooting

For `.tempkeyEncrypted.v2` or a missing `appstore` directory on the Telegram 13.5.0 direct-download build, see [verified behavior and open compatibility gaps](telegram-13.5-direct-download.md). The legacy decryption advice below does not establish v2 support.

<details>
<summary><b>Decryption fails with "file is not a database"</b></summary>

- Ensure `PRAGMA cipher_default_plaintext_header_size = 32` is set BEFORE the key
- Check that `.tempkeyEncrypted` or `.tempkeyEncrypted.v2` exists in the backup directory

</details>

<details>
<summary><b>Database locked</b></summary>

- Quit Telegram completely: `killall Telegram`

</details>

<details>
<summary><b>Custom passcode set</b></summary>

- Use `./tg-viewer decrypt ./data --password-file "$HOME/.tg-viewer/passcode.txt"`. The file must contain the exact UTF-8 passcode, with no added newline.
- For a `TGKEY003` envelope, approve the Keychain prompt on the source Mac. If using a protected export instead, pass `--device-key "file:$HOME/.tg-viewer/device-key.txt"`. The file forms keep the secrets out of the shell history and the process list.

</details>
