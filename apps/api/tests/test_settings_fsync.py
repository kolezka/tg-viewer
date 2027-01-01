"""SettingsStore.save flushes the temp file to disk before renaming it into place."""
from __future__ import annotations

import os

from api.settings import CollectionSettings, SettingsStore


def test_save_fsyncs_temp_file_before_replace(tmp_path, monkeypatch):
    calls: list[tuple] = []
    real_fsync, real_replace = os.fsync, os.replace

    def fsync(fd):
        calls.append(("fsync", os.fstat(fd).st_ino))
        return real_fsync(fd)

    def replace(src, dst):
        calls.append(("replace", os.stat(src).st_ino))
        return real_replace(src, dst)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(os, "replace", replace)
    store = SettingsStore(tmp_path / "cfg" / "settings.json")
    store.save(CollectionSettings(local_change_capture=True, telegram_account_sync=False))

    replaces = [i for i, c in enumerate(calls) if c[0] == "replace"]
    assert len(replaces) == 1
    temp_inode = calls[replaces[0]][1]
    assert ("fsync", temp_inode) in calls[: replaces[0]], calls
    assert store.load().local_change_capture is True
