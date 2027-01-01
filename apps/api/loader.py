"""Loads parsed_data JSON files into an AppState.

Pulled from the renamed Flask app (webui_flask.py) with one change: returns an
AppState instead of mutating module-level globals.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, TypeAdapter, ValidationError

from api.models import GhostEntry
from api.state import AppState
from tg_core.export_json import ExportReadError, Missing, read_export_json
from tg_core.media_cipher import load_media_key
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


def _validate_legacy_database(value: Any) -> None:
    db = _OBJECT.validate_python(value, strict=True)
    for filename, adapter in _RECORDS.items():
        key = 'conversations' if filename == 'conversations_index.json' else filename.removesuffix('.json')
        if key in db:
            adapter.validate_python(db[key], strict=True)
    if 'schema' in db:
        schema = _OBJECT.validate_python(db['schema'], strict=True)
        TypeAdapter(list[str]).validate_python(schema.get('tables', []), strict=True)
    if 'ghosts_history' in db:
        _History.model_validate(db['ghosts_history'], strict=True)
    if 'forensic_index' in db:
        _ROWS.validate_python(db['forensic_index'], strict=True)


def _load_legacy(root: Path, state: AppState) -> None:
    master = root / 'telegram_export.json'
    try:
        master.lstat()  # Only a genuinely absent master permits split-file loading.
    except FileNotFoundError:
        pass
    except OSError:
        state.invalid_legacy_master = True
        return
    else:
        try:
            payload = read_export_json(master, _OBJECT)
            databases = _OBJECT.validate_python(payload.get('databases', {}), strict=True)
            for db in databases.values():
                _validate_legacy_database(db)
        except (ExportReadError, ValidationError):
            state.invalid_legacy_master = True
        else:
            state.telegram_data = payload
        return

    state.telegram_data = {'databases': {}}
    for path in root.glob('*_export.json'):
        name = path.stem.replace('_export', '')
        try:
            db = read_export_json(path, _OBJECT)
            _validate_legacy_database(db)
        except (ExportReadError, ValidationError):
            state.invalid_legacy_databases.add(name)
        else:
            state.databases[name] = db


def _parsed_at(raw: Any) -> datetime | None:
    """summary.json `timestamp` as an aware datetime; None rather than a guess."""
    if not isinstance(raw, str):
        return None
    try:
        value = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return value if value.tzinfo is not None else None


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

    summary_file = state.export_dir / "summary.json"
    try:
        summary_file.lstat()  # A dangling link is present but unreadable, not absent.
    except FileNotFoundError:
        state.backup_dir = state.export_dir.parent
    except OSError:
        state.invalid_media_location = True
    else:
        try:
            summary = read_export_json(summary_file, TypeAdapter(dict[str, Any]))
            state.parsed_at = _parsed_at(summary.get("timestamp"))
            if "backup_dir" not in summary:
                state.backup_dir = state.export_dir.parent
            else:
                raw = summary["backup_dir"]
                if not isinstance(raw, str) or not raw:
                    raise ValueError("Invalid backup directory")
                state.backup_dir = (state.export_dir / raw).resolve()
        except (ExportReadError, OSError, ValueError, RuntimeError):
            state.invalid_media_location = True

    has_account_dirs = any(state.export_dir.glob("account-*"))

    if has_account_dirs or summary_file.exists():
        print("Detected parsed_data format (postbox_parser.py)")
        state.telegram_data = load_parsed_data(state.export_dir, account=account, invalid_accounts=state.invalid_accounts)
        for account_id in state.databases:
            try:
                key = load_media_key(state.export_dir / account_id)
            except (OSError, ValueError, TypeError, KeyError):
                print("  WARNING: unreadable media key; encrypted media will not open for one account")
            else:
                if key:
                    state.media_keys[account_id] = key
    else:
        _load_legacy(state.export_dir, state)

    db_count = len(state.databases)
    msg_count = sum(len(db.get("messages", [])) for db in state.databases.values())
    print(f"Loaded {db_count} databases with {msg_count} total messages")
    return state
