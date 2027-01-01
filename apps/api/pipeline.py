"""Pipeline run model and runner: Backup, Decrypt, Parse, Load archive.

The runner owns at most one active run. Backup, Decrypt and Parse go through an
injectable StageExecutor (subprocesses in production, fakes in tests). Load
archive is done in-process so the server swaps in the new AppState without a
restart. Failure reasons are redacted before they are stored: they never carry
paths, ids, message content or keys.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Callable, Protocol
from uuid import uuid4

from pydantic import BaseModel, Field

from api.models import OnlineStatus
from api.pipeline_accounts import local_accounts
from api.state import AppState

APPS_DIR = Path(__file__).resolve().parent.parent


class StageName(str, Enum):
    BACKUP = "backup"
    DECRYPT = "decrypt"
    PARSE = "parse"
    LOAD_ARCHIVE = "load_archive"


STAGE_LABELS = {
    StageName.BACKUP: "Backup",
    StageName.DECRYPT: "Decrypt",
    StageName.PARSE: "Parse",
    StageName.LOAD_ARCHIVE: "Load archive",
}
STAGE_ORDER = (StageName.BACKUP, StageName.DECRYPT, StageName.PARSE, StageName.LOAD_ARCHIVE)


class StageState(str, Enum):
    WAITING = "waiting"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"


class RunState(str, Enum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class StageStatus(BaseModel):
    name: StageName
    label: str
    state: StageState = StageState.WAITING
    started_at: datetime | None = None
    finished_at: datetime | None = None
    failure_reason: str | None = None


class PipelineRun(BaseModel):
    id: str
    state: RunState
    started_at: datetime
    finished_at: datetime | None = None
    stages: list[StageStatus]
    account_count: int | None = None
    cancel_requested: bool = False


class ArchiveInfo(BaseModel):
    """The loaded archive, for the header caption. Paths stay server-side."""

    # Folder name of the snapshot (the parent of parsed_data/), not a path.
    name: str
    # summary.json `timestamp` written by the parser; null when absent or invalid.
    parsed_at: datetime | None = None


class PipelineStatus(BaseModel):
    archive_loaded: bool
    archive: ArchiveInfo | None = None
    # Keep the existing response shape when no separate sync archive exists.
    online: OnlineStatus | None = Field(default=None, exclude_if=lambda value: value is None)
    online_revision: str | None = Field(default=None, exclude_if=lambda value: value is None)
    local_error: str | None = Field(default=None, exclude_if=lambda value: value is None)
    run: PipelineRun | None
    capture: "CaptureStatus"


class PipelineHistory(BaseModel):
    runs: list[PipelineRun]


class StageFailed(Exception):
    """Raised by an executor with a short reason safe to show in the UI."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class RunInProgressError(Exception):
    pass


class RunnerShutDownError(RuntimeError):
    """start() after shutdown(): the server is stopping."""


def stop_process_group(proc: subprocess.Popen, timeout: float) -> None:
    """SIGTERM the child's process group, wait, then SIGKILL it.

    The child must have been started with start_new_session=True so its pid is
    also its group id; the group covers grandchildren (rsync, sqlcipher...).
    """
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return  # leader and every group member already gone
    try:
        proc.wait(timeout)
    except subprocess.TimeoutExpired:
        pass
    # Grandchildren can outlive a leader that exited on SIGTERM; kill what is left.
    # EPERM here was seen intermittently on CI Linux after SIGTERM; callers and tests
    # still check that every group member is gone, so a real survivor stays visible.
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        proc.wait(timeout)
    except subprocess.TimeoutExpired:
        pass


@dataclass
class RunContext:
    """Mutable per-run paths. Never exposed through the API."""

    backup_root: Path
    accounts: tuple[str, ...] = ()
    stop: threading.Event = field(default_factory=threading.Event)
    backup_dir: Path | None = None
    parsed_dir: Path | None = None


class StageExecutor(Protocol):
    def run(self, stage: StageName, context: RunContext) -> None:
        """Run one subprocess stage; raise StageFailed on failure.

        Long-running stages should honour context.stop. A stopped run never
        publishes an archive, even if a stage cannot be interrupted.
        """


# A quoted path is redacted whole, spaces included. An unquoted one runs from the
# first token with a separator to the last such token, so inner words of a spaced
# path never survive (two separate paths merge into one <path>, which is safe).
_QUOTED_PATH = re.compile(r"(['\"])[^'\"]*[/\\][^'\"]*\1")
_PATH_TOKEN = re.compile(r"\S*[/\\](?:.*[/\\])?\S*")
_LONG_NUMBER = re.compile(r"\d{6,}")
_HEX_RUN = re.compile(r"\b[0-9a-fA-F]{16,}\b")
_MAX_REASON = 160


def redact_reason(reason: str) -> str:
    """Strip anything path-, id- or key-shaped and cap the length."""
    text = " ".join(str(reason).split())
    text = _QUOTED_PATH.sub("<path>", text)
    text = _PATH_TOKEN.sub("<path>", text)
    text = _HEX_RUN.sub("<hex>", text)
    text = _LONG_NUMBER.sub("<number>", text)
    if len(text) > _MAX_REASON:
        text = text[: _MAX_REASON - 3] + "..."
    return text or "Stage failed"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def find_inner_backup_dir(dest: Path) -> Path:
    """Mirror tg-viewer's find_inner_backup_dir: tg-backup.sh nests a tg_* dir."""
    if any(dest.glob("account-*")):
        return dest
    inner = sorted(p for p in dest.glob("tg_*") if p.is_dir())
    return inner[-1] if inner else dest


class SubprocessStageExecutor:
    """Runs the real tg-backup.sh, decrypt and parse commands.

    Each command runs in its own process group. Only the worker that spawned
    it handles stop requests, so a late cancellation cannot kill a later run.
    """

    def __init__(
        self,
        apps_dir: Path = APPS_DIR,
        python: str = sys.executable,
        timeout: float | None = None,
        terminate_timeout: float = 5.0,
    ):
        self.apps_dir = apps_dir
        self.python = python
        self.timeout = timeout
        self.terminate_timeout = terminate_timeout

    def run(self, stage: StageName, context: RunContext) -> None:
        if stage is StageName.BACKUP:
            script = self.apps_dir / "tool" / "tg-backup.sh"
            if not script.is_file():
                raise StageFailed("Backup script is not available in this installation")
            # Freeze "all" before copying. Neither a vanished database nor
            # an incomplete summary may silently narrow a background run.
            if not context.accounts:
                context.accounts = tuple(a.id for a in local_accounts(None))
                if not context.accounts:
                    raise StageFailed("No local account databases found")
            context.backup_root.mkdir(parents=True, exist_ok=True)
            # Separate rapid retries and different server instances, even in the same second.
            dest = context.backup_root.resolve() / f"tg_{_now().astimezone():%Y-%m-%d_%H-%M-%S}_{uuid4().hex[:8]}"
            selection = [f"--only-account={account}" for account in context.accounts]
            self._call(stage, [str(script), str(dest), "--batch", *selection], context.stop)
            context.backup_dir = find_inner_backup_dir(dest)
            return
        if context.backup_dir is None or not context.backup_dir.is_dir():
            raise StageFailed("Backup directory from the previous stage is missing")
        module = {StageName.DECRYPT: "tool.tg_appstore_decrypt", StageName.PARSE: "tool.postbox_parser"}.get(stage)
        if module is None:
            raise StageFailed("Stage is not run as a subprocess")
        if not (self.apps_dir / "tool").is_dir():
            raise StageFailed("Pipeline tools are not available in this installation")
        # Process the isolated snapshot as a set so both tools produce one
        # complete summary, not one overwritten summary per account.
        if context.accounts:
            folders = list(context.backup_dir.glob("account-*"))
            if ({p.name for p in folders} != {f"account-{a}" for a in context.accounts}
                    or any(p.is_symlink() or not p.is_dir() for p in folders)):
                raise StageFailed("Backup does not match the selected accounts")
        cmd = [self.python, "-m", module, str(context.backup_dir.resolve()), "--redact"]
        self._call(stage, cmd, context.stop)
        if stage is StageName.PARSE:
            context.parsed_dir = context.backup_dir / "parsed_data"
        # Both CLIs can exit zero after individual account failures.
        summary = "decrypted_data/decrypt_summary.json" if stage is StageName.DECRYPT else "parsed_data/summary.json"
        try:
            results = json.loads((context.backup_dir / summary).read_bytes())["accounts"]
        except (OSError, ValueError, KeyError, TypeError):
            raise StageFailed(f"{STAGE_LABELS[stage]} did not produce a readable summary") from None
        if (not isinstance(results, dict) or not results
                or (context.accounts and set(results) != set(context.accounts))
                or any(not isinstance(r, dict) or "error" in r or
                       (stage is StageName.DECRYPT and r.get("status") != "success") for r in results.values())):
            raise StageFailed(f"{STAGE_LABELS[stage]} did not complete for every account")

    def _call(self, stage: StageName, cmd: list[str], stop: threading.Event) -> None:
        label = STAGE_LABELS[stage]
        if stop.is_set():
            raise StageFailed(f"{label} cancelled")
        # SIGTERM cannot unwind the tools' TemporaryDirectory blocks. Own
        # their scratch parent here so cancellation cleans up database copies.
        with tempfile.TemporaryDirectory(prefix="tg-stage-") as scratch:
            self._run_child(cmd, stop, label, scratch)

    def _run_child(self, cmd: list[str], stop: threading.Event, label: str, scratch: str) -> None:
        try:
            proc = subprocess.Popen(cmd, cwd=self.apps_dir, stdin=subprocess.DEVNULL, start_new_session=True,
                                    env={**os.environ, "TG_REDACT": "1", "TMPDIR": scratch})
        except OSError as exc:
            raise StageFailed(f"{label} command could not be started ({type(exc).__name__})") from None
        deadline = time.monotonic() + self.timeout if self.timeout is not None else None
        while proc.poll() is None:
            remaining = deadline - time.monotonic() if deadline is not None else 0.25
            if remaining <= 0 or stop.wait(min(remaining, 0.25)):
                stop_process_group(proc, self.terminate_timeout)
                raise StageFailed(f"{label} cancelled" if stop.is_set() else f"{label} command timed out")
        if proc.returncode != 0:
            raise StageFailed(f"{label} command exited with status {proc.returncode}")


def _archive_has_content(state: AppState) -> bool:
    return bool(
        state.databases
        or state.invalid_accounts
        or state.invalid_legacy_master
        or state.invalid_legacy_databases
    )


class PipelineRunner:
    """Runs one pipeline at a time on a background thread."""

    def __init__(
        self,
        executor: StageExecutor,
        backup_root: Path,
        archive_loader: Callable[[Path, str | None], AppState],
        on_archive_loaded: Callable[[AppState], None],
        account: str | None = None,
        history_limit: int = 20,
    ):
        self.executor = executor
        self.backup_root = Path(backup_root)
        self.archive_loader = archive_loader
        self.on_archive_loaded = on_archive_loaded
        self.account = account.removeprefix("account-") if account else None
        self._lock = threading.Lock()
        self._runs: deque[PipelineRun] = deque(maxlen=history_limit)
        self._active: PipelineRun | None = None
        self._thread: threading.Thread | None = None
        self._shutting_down = False
        self._stop = threading.Event()

    def start(self, accounts: tuple[str, ...] = (), *, archive: Path | None = None) -> PipelineRun:
        if self.account is not None:
            if accounts and accounts != (self.account,):
                raise ValueError("Selection outside the server account scope")
            accounts = (self.account,)
        stages = STAGE_ORDER if archive is None else (StageName.LOAD_ARCHIVE,)
        with self._lock:
            if self._shutting_down:
                raise RunnerShutDownError("The server is shutting down")
            if self._active is not None:
                raise RunInProgressError("A pipeline run is already in progress")
            run = PipelineRun(
                id=uuid4().hex,
                state=RunState.RUNNING,
                started_at=_now(),
                stages=[StageStatus(name=s, label=STAGE_LABELS[s]) for s in stages],
                account_count=len(accounts) or None,
            )
            self._active = run
            self._runs.append(run)
            snapshot = run.model_copy(deep=True)
            context = RunContext(self.backup_root, accounts, parsed_dir=archive)
            self._stop = context.stop
            self._thread = threading.Thread(target=self._execute, args=(run, context), name="pipeline-run", daemon=True)
            self._thread.start()
        return snapshot

    def current(self) -> PipelineRun | None:
        with self._lock:
            return self._runs[-1].model_copy(deep=True) if self._runs else None

    def history(self) -> list[PipelineRun]:
        with self._lock:
            return [run.model_copy(deep=True) for run in reversed(self._runs)]

    def is_running(self) -> bool:
        with self._lock:
            return self._active is not None

    def wait(self, timeout: float | None = None) -> bool:
        """Block until the current run thread exits. True when it finished."""
        thread = self._thread
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def cancel(self, run_id: str) -> PipelineRun | None:
        with self._lock:
            if self._active is None or self._active.id != run_id:
                return None
            self._active.cancel_requested = True
            self._stop.set()
            return self._active.model_copy(deep=True)

    def shutdown(self, timeout: float = 15.0) -> bool:
        with self._lock:
            self._shutting_down = True
            self._stop.set()
        return self.wait(timeout)

    def _execute(self, run: PipelineRun, context: RunContext) -> None:
        opening = context.parsed_dir is not None
        for index, stage in enumerate(run.stages):
            with self._lock:
                stage.state = StageState.RUNNING
                stage.started_at = _now()
            reason = None
            candidate = None
            try:
                if not context.stop.is_set():
                    if stage.name is StageName.LOAD_ARCHIVE:
                        candidate = self._load_archive(context, opening)
                    else:
                        self.executor.run(stage.name, context)
            except StageFailed as exc:
                reason = exc.reason
            except (Exception, SystemExit) as exc:
                reason = f"Unexpected error in {stage.label} stage ({type(exc).__name__})"

            # Cancellation, publishing and marking a run finished share one
            # lock. Once cancellation is accepted the old archive must win.
            with self._lock:
                if context.stop.is_set() and self._shutting_down:
                    reason = f"{stage.label} cancelled because the server is shutting down"
                stage.finished_at = _now()
                if run.cancel_requested:
                    stage.state = StageState.CANCELLED
                    run.state = RunState.CANCELLED
                elif reason is not None:
                    stage.state = StageState.FAILED
                    stage.failure_reason = redact_reason(reason)
                    run.state = RunState.FAILED
                else:
                    stage.state = StageState.DONE
                    if stage.name is StageName.BACKUP and context.accounts:
                        run.account_count = len(context.accounts)
                    if candidate is None:
                        continue
                    self.on_archive_loaded(candidate)
                    run.state = RunState.SUCCEEDED
                for later in run.stages[index + 1:]:
                    later.state = StageState.SKIPPED
                run.finished_at = stage.finished_at
                self._active = None
                return

    def _load_archive(self, context: RunContext, opening: bool) -> AppState:
        parsed = context.parsed_dir
        if parsed is None and context.backup_dir is not None:
            parsed = context.backup_dir / "parsed_data"
        if parsed is None or not parsed.is_dir():
            raise StageFailed("Parsed data directory is missing")
        try:
            state = self.archive_loader(parsed, self.account)
        except SystemExit:
            if self.account is not None:
                raise StageFailed("The requested account was not found in this archive") from None
            raise StageFailed("The archive could not be opened") from None
        if not _archive_has_content(state):
            raise StageFailed("Parsed data contains no accounts")
        # Opening a supplied export keeps the usual per-account diagnostics;
        # a new run may only replace the current view with a complete result.
        if not opening:
            if (state.invalid_accounts or state.invalid_legacy_master or state.invalid_legacy_databases
                    or state.invalid_media_location):
                raise StageFailed("Parsed archive is incomplete or unreadable")
            if context.accounts and set(state.databases) != {f"account-{a}" for a in context.accounts}:
                raise StageFailed("Parsed archive does not match the selected accounts")
        return state


from api.capture import CaptureStatus  # noqa: E402 - capture imports helpers from this module

PipelineStatus.model_rebuild()
