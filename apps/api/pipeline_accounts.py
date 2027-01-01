"""Local account choices for a new snapshot, independent of the loaded archive."""
from __future__ import annotations

import json
import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field


class PipelineAccount(BaseModel):
    id: str
    name: str | None = None


class PipelineStart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    # Only the legacy {} request omits a selection. An explicit [] is never "all".
    accounts: list[str] = Field(default_factory=list, min_length=1, max_length=100)


def _names(root: Path) -> dict[str, str]:
    shared = root / "accounts-shared-data"
    try:
        if shared.is_symlink() or not shared.is_file() or shared.stat().st_size > 1_000_000:
            return {}
        data = json.loads(shared.read_bytes())
    except (OSError, ValueError, RecursionError):
        # Labels are optional. Only the on-disk account directories define scope.
        return {}
    entries = data.get("accounts") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        return {}
    return {
        str(item["id"] % (1 << 64)): item["peerName"].strip()[:100]
        for item in entries
        if isinstance(item, dict) and type(item.get("id")) is int and isinstance(item.get("peerName"), str)
    }


def local_accounts(scope: str | None) -> list[PipelineAccount]:
    # Same source precedence as tg-backup.sh; never accept a filesystem path from HTTP.
    library = Path.home() / "Library"
    sources = (
        library / "Group Containers/6N38VWS5BX.ru.keepcoder.Telegram",
        library / "Application Support/Telegram Desktop",
        library / "Application Support/Telegram",
    )
    source = next((p for p in sources if p.is_dir()), None)
    if source is None or not (root := source / "appstore").is_dir():
        return []
    names = _names(root)
    accounts = []
    for folder in sorted(root.iterdir()):
        match = re.fullmatch(r"account-([0-9]{1,20})", folder.name)
        if not match or (scope is not None and match[1] != scope):
            continue
        db = folder / "postbox/db/db_sqlite"
        if not any(p.is_symlink() for p in (folder, db.parent.parent, db.parent, db)) and db.is_file():
            accounts.append(PipelineAccount(id=match[1], name=names.get(match[1]) or None))
    return accounts
