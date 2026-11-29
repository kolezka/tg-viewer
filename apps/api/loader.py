"""Loads parsed_data JSON files into an AppState.

Pulled from the renamed Flask app (webui_flask.py) with one change: returns an
AppState instead of mutating module-level globals.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, TypeAdapter, ValidationError

from api.models import GhostEntry
from api.state import AppState
from tg_core.export_json import ExportReadError, Missing, read_export_json
from tg_core.models import LogEvent, MediaItem, Message, StorageEntry
from tg_core import build_forensic_index


class _Peer(BaseModel):
    id: int | str | None = None
    first_name: str = ''
    last_name: str = ''
    username: str = ''
    phone: str = ''


class _Conversation(BaseModel):
    peer_id: int | str | None = None
    all_peer_ids: list[int | str] = []
    peer_name: str | None = None
    peer_username: str | None = None
    message_count: int = 0
    last_message: int | float | str | None = None


class _FullText(BaseModel):
    text: str = ''


class _Message(Message):
    media: list[dict[str, Any]] | None = None
    peer_name: str | None = None
    peer_username: str | None = None


class _LinkedMessage(BaseModel):
    peer_name: str | None = None
    timestamp: int | float | None = None


class _CatalogMedia(MediaItem):
    linked_message: _LinkedMessage | None = None


class _Modified(BaseModel):
    old: GhostEntry
    new: GhostEntry


class _History(BaseModel):
    removed: list[GhostEntry] = []
    added: list[GhostEntry] = []
    modified: list[_Modified] = []
    previous_snapshot: str | None = None


_ROWS = TypeAdapter(list[dict[str, Any]])
_OBJECT = TypeAdapter(dict[str, Any])
_RECORDS = {name: TypeAdapter(list[model]) for name, model in (
    ('messages.json', _Message), ('log_events.json', LogEvent),
    ('media_catalog.json', _CatalogMedia), ('storage_catalog.json', StorageEntry),
    ('peers.json', _Peer), ('conversations_index.json', _Conversation), ('messages_fts.json', _FullText),
)}


def _read(account_dir: Path, name: str) -> Any:
    path = account_dir / name
    history = name == 'ghosts_history.json'
    if path.is_symlink():
        raise ExportReadError(name, 'io', 'unexpected metadata link')
    value = read_export_json(path, _OBJECT if history else _ROWS, optional=True)
    if isinstance(value, Missing):
        return {} if history else []
    # Validate known fields but keep the original sparse dictionaries and extra fields.
    if history:
        _History.model_validate(value, strict=True)
    elif name in _RECORDS:
        _RECORDS[name].validate_python(value, strict=True)
    return value


def load_parsed_data(data_dir: Path, account: str | None = None, *, invalid_accounts: set[str] | None = None) -> dict[str, Any]:
    databases: dict[str, Any] = {}

    all_dirs = sorted(data_dir.glob("account-*"))
    if account:
        wanted = account if account.startswith("account-") else f"account-{account}"
        all_dirs = [d for d in all_dirs if d.name == wanted]
        if not all_dirs:
            raise SystemExit('ERROR: requested account was not found in the export.')

    for account_dir in all_dirs:
        account_id = account_dir.name

        try:
            if account_dir.is_symlink() or not account_dir.is_dir():
                raise ExportReadError('account', 'io', 'not an account directory')
            messages = _read(account_dir, 'messages.json')
            peers = _read(account_dir, 'peers.json')
            conversations = _read(account_dir, 'conversations_index.json')
            messages_fts = _read(account_dir, 'messages_fts.json')
            media_catalog = _read(account_dir, 'media_catalog.json')
            storage_catalog = _read(account_dir, 'storage_catalog.json')
            log_events = _read(account_dir, 'log_events.json')
            ghosts_history = _read(account_dir, 'ghosts_history.json')
            forensic_index = build_forensic_index(storage_catalog, log_events, messages, account_id=account_id)
        except (ExportReadError, ValidationError, OSError, ValueError, TypeError, AttributeError, KeyError):
            if invalid_accounts is None:
                raise ValueError('Invalid or unreadable account export') from None
            invalid_accounts.add(account_id)
            continue

        databases[account_id] = {
            "decrypted": True,
            "messages": messages,
            "messages_fts": messages_fts,
            "peers": peers,
            "conversations": conversations,
            "media_catalog": media_catalog,
            "storage_catalog": storage_catalog,
            "log_events": log_events,
            "ghosts_history": ghosts_history,
            "forensic_index": forensic_index,
            "schema": {"tables": ["t2 (peers)", "t7 (messages)"]},
        }

        tombstones = sum(1 for e in storage_catalog if not e.get("on_disk"))
        removed_count = len(ghosts_history.get("removed", []))
        print(
            f"  Account: {len(messages)} messages, {len(peers)} peers, "
            f"{len(conversations)} conversations, {len(messages_fts)} fts, "
            f"{len(media_catalog)} media, "
            f"{len(storage_catalog)} storage ({tombstones} tombstones), "
            f"{len(log_events)} log events, "
            f"{removed_count} historical ghosts"
        )

    return {"databases": databases}


def load_telegram_data(data_dir: str | Path, account: str | None = None) -> AppState:
    state = AppState()
    state.export_dir = Path(data_dir)

    nested = state.export_dir / "parsed_data"
    if nested.is_dir() and (
        (nested / "summary.json").exists()
        or any(nested.glob("account-*/messages.json"))
    ):
        print("Auto-detected parsed_data subdirectory")
        state.export_dir = nested

    state.backup_dir = state.export_dir.parent
    summary_file = state.export_dir / "summary.json"
    if summary_file.exists():
        try:
            with open(summary_file) as f:
                summary = json.load(f)
            if "backup_dir" in summary:
                raw = Path(summary["backup_dir"])
                # summary.json may carry a relative backup_dir (fixtures do);
                # resolve it against the directory summary.json was loaded from.
                # Always normalize to an absolute resolved path so the media
                # route can perform a containment check. A backup_dir outside
                # export_dir is a legitimate sibling layout, so don't reject it.
                if not raw.is_absolute():
                    raw = state.export_dir / raw
                state.backup_dir = raw.resolve()
        except Exception:
            pass

    has_account_dirs = any(state.export_dir.glob("account-*"))

    if summary_file.exists() or has_account_dirs:
        print("Detected parsed_data format (postbox_parser.py)")
        state.telegram_data = load_parsed_data(state.export_dir, account=account, invalid_accounts=state.invalid_accounts)
    else:
        master_file = state.export_dir / "telegram_export.json"
        if master_file.exists():
            with open(master_file) as f:
                state.telegram_data = json.load(f)
        else:
            state.telegram_data = {"databases": {}}
            for export_file in state.export_dir.glob("*_export.json"):
                db_name = export_file.stem.replace("_export", "")
                with open(export_file) as f:
                    state.telegram_data["databases"][db_name] = json.load(f)

    db_count = len(state.databases)
    msg_count = sum(len(db.get("messages", [])) for db in state.databases.values())
    print(f"Loaded {db_count} databases with {msg_count} total messages")
    return state
