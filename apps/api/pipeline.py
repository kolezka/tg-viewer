"""Pipeline run model and runner: Backup, Decrypt, Parse, Load archive.

The runner owns at most one active run. Backup, Decrypt and Parse go through an
injectable StageExecutor (subprocesses in production, fakes in tests). Load
archive is done in-process so the server swaps in the new AppState without a
restart. Failure reasons are redacted before they are stored: they never carry
paths, ids, message content or keys.
"""
from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import threading
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Callable, Protocol
from uuid import uuid4

from pydantic import BaseModel, Field

from api.models import OnlineStatus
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
    SKIPPED = "skipped"


class RunState(str, Enum):
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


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
    account: str | None = None
    backup_dir: Path | None = None
    parsed_dir: Path | None = None


class StageExecutor(Protocol):
    def run(self, stage: StageName, context: RunContext) -> None:
        """Run one subprocess stage; raise StageFailed on failure.

        An executor may also define cancel(): stop the running stage and make
        later run() calls fail. PipelineRunner.shutdown() calls it if present.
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

    Each command runs in its own session (process group) so cancel() and a
    timeout stop the command and everything it spawned.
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
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._cancelled = False

    def cancel(self) -> None:
        """Stop the running command, if any, and refuse to start new ones."""
        with self._lock:
            self._cancelled = True
            proc = self._proc
        if proc is not None:
            stop_process_group(proc, self.terminate_timeout)

    def run(self, stage: StageName, context: RunContext) -> None:
        if stage is StageName.BACKUP:
            script = self.apps_dir / "tool" / "tg-backup.sh"
            if not script.is_file():
                raise StageFailed("Backup script is not available in this installation")
            context.backup_root.mkdir(parents=True, exist_ok=True)
            dest = context.backup_root / f"tg_{_now().astimezone().strftime('%Y-%m-%d_%H-%M-%S')}"
            self._call(stage, [str(script), str(dest), "--batch"])
            context.backup_dir = find_inner_backup_dir(dest)
            return
        if context.backup_dir is None or not context.backup_dir.is_dir():
            raise StageFailed("Backup directory from the previous stage is missing")
        module = {StageName.DECRYPT: "tool.tg_appstore_decrypt", StageName.PARSE: "tool.postbox_parser"}.get(stage)
        if module is None:
            raise StageFailed("Stage is not run as a subprocess")
        if not (self.apps_dir / "tool").is_dir():
            raise StageFailed("Pipeline tools are not available in this installation")
        cmd = [self.python, "-m", module, str(context.backup_dir.resolve())]
        if context.account:
            cmd += ["--account", context.account]
        self._call(stage, cmd)
        if stage is StageName.PARSE:
            context.parsed_dir = context.backup_dir / "parsed_data"

    def _call(self, stage: StageName, cmd: list[str]) -> None:
        label = STAGE_LABELS[stage]
        with self._lock:
            if self._cancelled:
                raise StageFailed(f"{label} cancelled") from None
            try:
                # Output goes to the server console like the CLI; stdin is closed so
                # an unexpected prompt fails fast instead of hanging the run.
                proc = subprocess.Popen(cmd, cwd=self.apps_dir, stdin=subprocess.DEVNULL, start_new_session=True)
            except OSError as exc:
                raise StageFailed(f"{label} command could not be started ({type(exc).__name__})") from None
            self._proc = proc
        try:
            try:
                returncode = proc.wait(self.timeout)
            except subprocess.TimeoutExpired:
                stop_process_group(proc, self.terminate_timeout)
                raise StageFailed(f"{label} command timed out") from None
        finally:
            with self._lock:
                self._proc = None
        if returncode != 0:
            raise StageFailed(f"{label} command exited with status {returncode}")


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
        self.account = account
        self._lock = threading.Lock()
        self._runs: deque[PipelineRun] = deque(maxlen=history_limit)
        self._active: PipelineRun | None = None
        self._thread: threading.Thread | None = None
        self._shutting_down = False

    def start(self) -> PipelineRun:
        with self._lock:
            if self._shutting_down:
                raise RunnerShutDownError("The server is shutting down")
            if self._active is not None:
                raise RunInProgressError("A pipeline run is already in progress")
            run = PipelineRun(
                id=uuid4().hex,
                state=RunState.RUNNING,
                started_at=_now(),
                stages=[StageStatus(name=s, label=STAGE_LABELS[s]) for s in STAGE_ORDER],
            )
            self._active = run
            self._runs.append(run)
            snapshot = run.model_copy(deep=True)
            self._thread = threading.Thread(target=self._execute, args=(run,), name="pipeline-run", daemon=True)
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

    def shutdown(self, timeout: float = 15.0) -> bool:
        """Cancel the active run (terminate, wait, kill its process group) and
        refuse new runs. The run ends failed with a cancellation reason.
        True when the run thread has exited."""
        with self._lock:
            self._shutting_down = True
        cancel = getattr(self.executor, "cancel", None)
        if cancel is not None:
            cancel()
        return self.wait(timeout)

    def _set(self, run: PipelineRun, index: int, **changes) -> None:
        with self._lock:
            stage = run.stages[index]
            for key, value in changes.items():
                setattr(stage, key, value)

    def _execute(self, run: PipelineRun) -> None:
        context = RunContext(backup_root=self.backup_root, account=self.account)
        failed = False
        try:
            for index, stage in enumerate(STAGE_ORDER):
                if failed:
                    self._set(run, index, state=StageState.SKIPPED)
                    continue
                self._set(run, index, state=StageState.RUNNING, started_at=_now())
                try:
                    if stage is StageName.LOAD_ARCHIVE:
                        self._load_archive(context)
                    else:
                        self.executor.run(stage, context)
                except StageFailed as exc:
                    reason = exc.reason
                    failed = True
                except Exception as exc:  # noqa: BLE001 - recorded as a redacted stage failure
                    reason = f"Unexpected error in {STAGE_LABELS[stage]} stage ({type(exc).__name__})"
                    failed = True
                if failed and self._shutting_down:
                    reason = f"{STAGE_LABELS[stage]} cancelled because the server is shutting down"
                if failed:
                    self._set(run, index, state=StageState.FAILED, finished_at=_now(), failure_reason=redact_reason(reason))
                else:
                    self._set(run, index, state=StageState.DONE, finished_at=_now())
        finally:
            with self._lock:
                run.state = RunState.FAILED if failed else RunState.SUCCEEDED
                run.finished_at = _now()
                self._active = None

    def _load_archive(self, context: RunContext) -> None:
        parsed = context.parsed_dir
        if parsed is None and context.backup_dir is not None:
            parsed = context.backup_dir / "parsed_data"
        if parsed is None or not parsed.is_dir():
            raise StageFailed("Parsed data directory is missing")
        state = self.archive_loader(parsed, self.account)
        if not _archive_has_content(state):
            raise StageFailed("Parsed data contains no accounts")
        self.on_archive_loaded(state)


from api.capture import CaptureStatus  # noqa: E402 - capture imports helpers from this module

PipelineStatus.model_rebuild()
