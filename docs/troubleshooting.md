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

- Pass it as an argument: `(cd apps && python3 -m tool.tg_appstore_decrypt ../data --password "your_passcode")`
- Pass it through the launcher: `./tg-viewer --password your_passcode decrypt ./data/tg_*/`
- The passcode stays visible in the process list and in the shell history, so prefer a private shell variable for real passcodes.

</details>
