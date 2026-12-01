"""Persisted collection settings, stored outside backup data.

This module only persists the flags. The router applies
`local_change_capture` to api.capture; `telegram_account_sync` has no
behavior behind it yet.
"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from pydantic import BaseModel, ConfigDict, StrictBool, ValidationError

SETTINGS_ENV = "TG_VIEWER_SETTINGS"


class CollectionSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    local_change_capture: StrictBool = False
    telegram_account_sync: StrictBool = False


class SettingsError(Exception):
    """The settings file exists but cannot be used. Never silently defaulted."""


def default_settings_path() -> Path:
    override = os.environ.get(SETTINGS_ENV)
    if override:
        return Path(override)
    base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "tg-viewer" / "settings.json"


class SettingsStore:
    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> CollectionSettings:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return CollectionSettings()
        except OSError as exc:
            raise SettingsError(f"Settings file is unreadable ({type(exc).__name__})") from None
        try:
            return CollectionSettings.model_validate(json.loads(raw))
        except json.JSONDecodeError:
            raise SettingsError("Settings file is not valid JSON") from None
        except ValidationError:
            raise SettingsError("Settings file has unexpected keys or non-boolean values") from None

    def save(self, settings: CollectionSettings) -> CollectionSettings:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(settings.model_dump(), indent=2, sort_keys=True) + "\n"
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".settings-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                # Without this a crash after the rename can leave an empty settings file.
                os.fsync(handle.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return settings
