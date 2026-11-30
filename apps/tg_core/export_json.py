"""Typed UTF-8 export metadata reads, independent of API or startup policy."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NoReturn, TypeVar, overload

from pydantic import TypeAdapter, ValidationError

T = TypeVar('T')
ErrorKind = Literal['missing', 'io', 'encoding', 'syntax', 'shape', 'limit']


@dataclass(frozen=True)
class Missing:
    """Opening an optional path returned ENOENT. No default value was supplied."""


class ExportReadError(Exception):
    def __init__(self, name: str, kind: ErrorKind, detail: str, errno: int | None = None):
        self.kind = kind
        self.errno = errno
        super().__init__(f'{name}: {kind}: {detail}')


def _reject_constant(_: str) -> NoReturn:
    # Python accepts NaN and Infinity by default; JSON does not.
    raise json.JSONDecodeError('non-JSON constant', '', 0)


@overload
def read_export_json(path: Path, adapter: TypeAdapter[T], *, optional: Literal[False] = False) -> T: ...


@overload
def read_export_json(path: Path, adapter: TypeAdapter[T], *, optional: bool) -> T | Missing: ...


def read_export_json(path: Path, adapter: TypeAdapter[T], *, optional: bool = False) -> T | Missing:
    """Read and strictly validate one file. Optional suppresses only FileNotFoundError.

    Adapters define the schema; errors identify only the basename and failure category.
    An empty file is invalid JSON, whereas [] or {} can be valid schema values.
    """
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        if optional:
            return Missing()
        raise ExportReadError(path.name, 'missing', 'file not found') from None
    except OSError as exc:
        raise ExportReadError(path.name, 'io', 'read failed', exc.errno) from None

    try:
        value = json.loads(data.decode('utf-8'), parse_constant=_reject_constant)
    except UnicodeDecodeError as exc:
        raise ExportReadError(path.name, 'encoding', f'invalid UTF-8 at byte {exc.start}') from None
    except json.JSONDecodeError:
        raise ExportReadError(path.name, 'syntax', 'invalid JSON') from None
    except (ValueError, RecursionError):
        raise ExportReadError(path.name, 'limit', 'JSON decoder limit exceeded') from None

    try:
        return adapter.validate_python(value, strict=True)
    except ValidationError:
        raise ExportReadError(path.name, 'shape', 'does not match expected schema') from None
