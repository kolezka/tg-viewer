# Check native-client directory lanes

From `apps/`, run `python3 -m tool.lane_preflight /explicit/container/root`. Pass the parent of `appstore` and `stable`, not a lane itself. The command has no default path and never searches the home directory.

It reports exactly one status per lane: `accessible` (the process can open and traverse the directory), `missing`, `denied`, `not-directory` (including a refused final symlink), or `unreadable` (other OS error). If the named root cannot be opened, its status applies to both lanes. No paths or exception text appear in the report. Directory contents are not enumerated and no files below either lane are opened. An empty accessible directory counts as accessible. This is not a test of account data, capture support, client identity, or decryption compatibility.

Exit 0 means at least one lane is accessible and the other is accessible or missing. Exit 1 means neither is accessible or at least one could not be checked cleanly. Missing command arguments return 2.
