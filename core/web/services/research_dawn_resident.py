"""Resident Dawn CPU fixture child and supervisor protocol.

The Vibelution parent launches this module with Dawn's virtual-environment
interpreter using ``-I -B -X utf8``.  The child loads Dawn's synthetic CPU
fixture exactly once, runs Dawn's :class:`PersistentRuntime` in an isolated
workspace, and streams bounded protocol JSONL records to stdout.  Dawn and
PyTorch are imported only inside the child so this module can also be imported
by Vibelution's interpreter without loading either dependency.

Only the first start of an empty workspace submits one minimal bootstrap
material event.  Thereafter Dawn's own durable ``continue/*`` wake events or
internal successors drive execution.  A pending ``runtime_sleep`` request is
reported as a separate boundary and the child exits without resolving it.

This is the real Dawn runtime and checkpoint state machine exercised with the
CPU synthetic fixture.  It is never a real Ling-weight or GPU-training run:
every protocol ready frame explicitly carries ``real_ling=false`` and
``synthetic_fixture=true``.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

PROTOCOL_SCHEMA = "vibelution-dawn-resident-protocol-v1"

MAX_PROTOCOL_LINE_BYTES = 16 * 1024
MAX_JOURNAL_LINE_BYTES = 4 * 1024
MAX_ERROR_DETAIL = 2000
MAX_STDERR_BYTES = 8192

JOURNAL_FILENAME = "resident-journal.jsonl"
JOURNAL_LOCK_FILENAME = ".resident-journal.lock"
STOP_FILENAME = "resident.stop"

BOOTSTRAP_EVENT_ID = "r4-bootstrap/initial-v1"
BOOTSTRAP_CORPUS = "resident-bootstrap"
BOOTSTRAP_DOCUMENT = "initial"
BOOTSTRAP_TEXT = "hello"
BOOTSTRAP_TITLE = "Resident bootstrap"

DEFAULT_ACTOR_SEGMENT_TOKENS = 32
DEFAULT_IDLE_TIMEOUT = 60.0

EXIT_OK = 0
EXIT_RUNTIME_ERROR = 1
EXIT_VALIDATION_ERROR = 2
EXIT_WORKSPACE_BUSY = 3

_INSTANCE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_JOURNAL_FIELDS = frozenset(
    {
        "local_sequence",
        "event_id",
        "kind",
        "session_revision",
        "neural_state_sha256",
        "parameter_epoch",
        "completed_reads",
        "sleep_requested",
        "result_status",
        "timestamp",
    }
)
_LOCKED_PATHS: set[str] = set()
_LOCKED_PATHS_GUARD = threading.Lock()


class DawnResidentError(RuntimeError):
    """Base error raised by the resident child or supervisor."""


class DawnResidentValidationError(ValueError):
    """Raised when inputs, paths, or protocol identities are unsafe."""


class DawnResidentProtocolError(DawnResidentError):
    """Raised when child protocol bytes or ordering are invalid."""

    def __init__(
        self,
        message: str,
        *,
        pid: int | None = None,
        partial_steps: Sequence[Mapping[str, Any]] = (),
        reaped: bool = False,
    ) -> None:
        super().__init__(message)
        self.pid = pid
        self.partial_steps = tuple(dict(item) for item in partial_steps)
        self.reaped = reaped


class DawnResidentProcessError(DawnResidentError):
    """Raised when the child exits unsuccessfully or reports an error."""

    def __init__(
        self,
        message: str,
        *,
        returncode: int | None = None,
        stderr_tail: str = "",
        child_code: str | None = None,
        pid: int | None = None,
        partial_steps: Sequence[Mapping[str, Any]] = (),
        reaped: bool = False,
    ) -> None:
        super().__init__(message)
        self.returncode = returncode
        self.stderr_tail = stderr_tail
        self.child_code = child_code
        self.pid = pid
        self.partial_steps = tuple(dict(item) for item in partial_steps)
        self.reaped = reaped


class DawnResidentTimeout(DawnResidentError):
    """Raised after the parent-owned total or idle deadline expires."""

    def __init__(
        self,
        message: str,
        *,
        kind: str,
        timeout_seconds: float,
        pid: int | None = None,
        partial_steps: Sequence[Mapping[str, Any]] = (),
        reaped: bool = False,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.timeout_seconds = timeout_seconds
        self.pid = pid
        self.partial_steps = tuple(dict(item) for item in partial_steps)
        self.reaped = reaped


class DawnResidentCancelled(DawnResidentError):
    """Raised when parent cancellation or lease loss stops a live child."""

    def __init__(
        self,
        message: str,
        *,
        pid: int | None = None,
        partial_steps: Sequence[Mapping[str, Any]] = (),
        reaped: bool = False,
    ) -> None:
        super().__init__(message)
        self.pid = pid
        self.partial_steps = tuple(dict(item) for item in partial_steps)
        self.reaped = reaped


class DawnResidentJournalError(DawnResidentError):
    """Raised when durable journal bytes disagree with Dawn's committed state."""


class DawnResidentWorkspaceBusy(DawnResidentError):
    """Raised when another live resident owns the workspace lock."""


@dataclass(frozen=True, slots=True)
class JournalScan:
    """Recovered journal prefix and bytes truncated from an incomplete tail."""

    count: int
    last_record: dict[str, Any] | None
    last_valid_offset: int
    truncated_bytes: int


@dataclass(frozen=True, slots=True)
class DawnResidentResult:
    """Explicit terminal conclusion for one supervised resident invocation."""

    status: str
    returncode: int
    pid: int
    workspace: str
    ready: dict[str, Any] | None
    steps: tuple[dict[str, Any], ...]
    sleep_request: dict[str, Any] | None
    events: tuple[dict[str, Any], ...]
    journal_sequence: int
    session_revision: int
    neural_state_sha256: str | None
    stderr_tail: str
    elapsed_ms: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "returncode": self.returncode,
            "pid": self.pid,
            "workspace": self.workspace,
            "ready": self.ready,
            "steps": list(self.steps),
            "sleep_request": self.sleep_request,
            "events": list(self.events),
            "journal_sequence": self.journal_sequence,
            "session_revision": self.session_revision,
            "neural_state_sha256": self.neural_state_sha256,
            "stderr_tail": self.stderr_tail,
            "elapsed_ms": self.elapsed_ms,
        }


def _json_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return value


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {value}")


def _utc_timestamp() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )


def _error_detail(value: str | bytes | None, *, limit: int = MAX_ERROR_DETAIL) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        text = value.decode("utf-8", errors="replace")
    else:
        text = value
    detail = " ".join(line.strip() for line in text.splitlines() if line.strip())
    if len(detail) > limit:
        detail = detail[-limit:]
    return detail


def _is_within(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _is_junction(path: Path) -> bool:
    checker = getattr(path, "is_junction", None)
    return bool(checker is not None and checker())


def _is_reparse_point(path: Path) -> bool:
    return path.is_symlink() or _is_junction(path)


def _reject_reparse_components(path: Path, *, label: str) -> None:
    current = path.absolute()
    while True:
        if _is_reparse_point(current):
            raise DawnResidentValidationError(
                f"{label} must not traverse a symlink or junction: {current}"
            )
        parent = current.parent
        if parent == current:
            return
        current = parent


def _validate_instance_id(instance_id: str) -> str:
    if (
        type(instance_id) is not str
        or ".." in instance_id
        or _INSTANCE_ID_RE.fullmatch(instance_id) is None
    ):
        raise DawnResidentValidationError(
            "instance_id must be a safe identifier of 1-128 ASCII letters, "
            "digits, dots, underscores, or hyphens"
        )
    return instance_id


def _validate_positive_int(value: Any, *, label: str) -> int:
    if type(value) is not int or value < 1:
        raise DawnResidentValidationError(f"{label} must be a positive integer")
    return value


def _validate_timeout(value: Any, *, label: str, allow_none: bool = False) -> float | None:
    if value is None and allow_none:
        return None
    if type(value) not in (int, float):
        raise DawnResidentValidationError(f"{label} must be a positive number")
    timeout = float(value)
    if not math.isfinite(timeout) or timeout <= 0:
        raise DawnResidentValidationError(
            f"{label} must be a finite positive number"
        )
    return timeout


def _default_dawn_root() -> Path:
    configured = os.environ.get("VIBELUTION_DAWN_ROOT") or os.environ.get("DAWN_ROOT")
    if configured:
        return Path(configured).expanduser()
    return Path.home() / "Desktop" / "Dawn"


def _default_dawn_python(dawn_root: Path) -> Path:
    configured = os.environ.get("VIBELUTION_DAWN_PYTHON")
    if configured:
        return Path(configured).expanduser()
    if os.name == "nt":
        return dawn_root / ".venv-dawn" / "Scripts" / "python.exe"
    return dawn_root / ".venv-dawn" / "bin" / "python"


def _require_dawn_installation(
    dawn_root: Path, python_executable: Path
) -> tuple[Path, Path]:
    try:
        dawn_root = dawn_root.expanduser().resolve(strict=True)
    except OSError as exc:
        raise DawnResidentValidationError(
            f"Dawn root does not exist: {dawn_root}"
        ) from exc
    required = (
        dawn_root / "dawn_core" / "persistent_runtime.py",
        dawn_root / "scripts" / "train_persistent_runtime.py",
    )
    if not dawn_root.is_dir() or any(not path.is_file() for path in required):
        raise DawnResidentValidationError(
            f"Dawn runtime files are missing under: {dawn_root}"
        )

    python_candidate = python_executable.expanduser()
    if not python_candidate.is_file():
        located = shutil.which(str(python_candidate))
        if located is None:
            raise DawnResidentValidationError(
                f"Dawn Python executable does not exist: {python_executable}"
            )
        python_candidate = Path(located)
    return dawn_root, python_candidate.absolute()


def validate_resident_workspace(
    workspace: str | os.PathLike[str],
    dawn_root: str | os.PathLike[str],
    *,
    workspace_root: str | os.PathLike[str] | None = None,
    create: bool = True,
) -> Path:
    """Validate and optionally create an isolated non-reparse workspace."""

    dawn_path = Path(dawn_root)
    try:
        resolved_dawn = dawn_path.expanduser().resolve(strict=True)
    except OSError as exc:
        raise DawnResidentValidationError(
            f"Dawn root does not exist: {dawn_path}"
        ) from exc

    root_path: Path | None = None
    if workspace_root is not None:
        raw_root = Path(workspace_root).expanduser()
        if any(part == ".." for part in raw_root.parts):
            raise DawnResidentValidationError(
                "workspace_root must not contain parent-directory traversal"
            )
        _reject_reparse_components(raw_root, label="workspace_root")
        root_path = raw_root.resolve(strict=False)
        if _is_within(root_path, resolved_dawn):
            raise DawnResidentValidationError(
                "workspace_root must be isolated from the Dawn source tree"
            )
        if create:
            try:
                raw_root.mkdir(parents=True, exist_ok=True)
                root_path = raw_root.resolve(strict=True)
            except OSError as exc:
                raise DawnResidentValidationError(
                    f"workspace_root is not usable: {raw_root}"
                ) from exc

    raw_workspace = Path(workspace).expanduser()
    if str(raw_workspace).strip() in ("", "."):
        raise DawnResidentValidationError(
            "workspace must name an isolated directory"
        )
    if any(part == ".." for part in raw_workspace.parts):
        raise DawnResidentValidationError(
            "workspace must not contain parent-directory traversal"
        )
    _reject_reparse_components(raw_workspace, label="workspace")
    resolved = raw_workspace.resolve(strict=False)
    if _is_within(resolved, resolved_dawn):
        raise DawnResidentValidationError(
            "workspace must not be inside the Dawn source tree"
        )
    if root_path is not None and not _is_within(resolved, root_path):
        raise DawnResidentValidationError(
            f"workspace escapes workspace_root: {resolved}"
        )
    if create:
        try:
            resolved.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise DawnResidentValidationError(
                f"workspace is not usable: {resolved}"
            ) from exc
        resolved = raw_workspace.resolve(strict=True)
        if _is_reparse_point(resolved) or not _is_within(resolved, root_path or resolved.parent):
            raise DawnResidentValidationError(
                "workspace must not be a symlink or junction"
            )
    return resolved


def _validate_contained_file(
    path: str | os.PathLike[str],
    workspace: Path,
    *,
    label: str,
) -> Path:
    raw = Path(path).expanduser()
    if any(part == ".." for part in raw.parts):
        raise DawnResidentValidationError(f"{label} must not contain traversal")
    _reject_reparse_components(raw, label=label)
    resolved = raw.resolve(strict=False)
    if resolved == workspace or not _is_within(resolved, workspace):
        raise DawnResidentValidationError(f"{label} escapes workspace")
    if resolved.exists() and _is_reparse_point(resolved):
        raise DawnResidentValidationError(
            f"{label} must not be a symlink or junction"
        )
    return resolved


def _validate_child_workspace_entries(workspace: Path) -> None:
    for name in ("archive", "session"):
        child = workspace / name
        if child.exists() and (
            _is_reparse_point(child)
            or not _is_within(child.resolve(strict=True), workspace)
        ):
            raise DawnResidentValidationError(
                f"workspace {name} directory escapes its root"
            )


class DawnResidentWorkspaceLock:
    """Process-lifetime exclusive lock so only one child writes a workspace."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self._stream: Any = None

    def __enter__(self) -> "DawnResidentWorkspaceLock":
        lock_key = str(self.path.absolute())
        if os.name == "nt":
            lock_key = lock_key.casefold()
        with _LOCKED_PATHS_GUARD:
            if lock_key in _LOCKED_PATHS:
                raise DawnResidentWorkspaceBusy(
                    f"workspace is already owned by another resident: {self.path.parent}"
                )
            _LOCKED_PATHS.add(lock_key)
        if self.path.exists() and _is_reparse_point(self.path):
            with _LOCKED_PATHS_GUARD:
                _LOCKED_PATHS.discard(lock_key)
            raise DawnResidentValidationError(
                "journal lock must not be a symlink or junction"
            )
        self._lock_key = lock_key
        try:
            self._stream = self.path.open("a+b")
            self._stream.seek(0, os.SEEK_END)
            if self._stream.tell() == 0:
                self._stream.write(b"\0")
                self._stream.flush()
            self._stream.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self._stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if self._stream is not None:
                self._stream.close()
                self._stream = None
            with _LOCKED_PATHS_GUARD:
                _LOCKED_PATHS.discard(lock_key)
            raise DawnResidentWorkspaceBusy(
                f"workspace is already owned by another resident: {self.path.parent}"
            ) from exc
        return self

    def __exit__(self, *unused: Any) -> None:
        stream = self._stream
        self._stream = None
        lock_key = getattr(self, "_lock_key", None)
        if lock_key is not None:
            with _LOCKED_PATHS_GUARD:
                _LOCKED_PATHS.discard(lock_key)
        if stream is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            stream.close()


def _validate_journal_record(
    record: Any,
    *,
    expected_sequence: int,
    previous_revision: int | None,
) -> None:
    if type(record) is not dict:
        raise ValueError("journal record must be an object")
    if set(record) != _JOURNAL_FIELDS:
        raise ValueError("journal record fields differ from the fixed small schema")
    sequence = record["local_sequence"]
    revision = record["session_revision"]
    digest = record["neural_state_sha256"]
    epoch = record["parameter_epoch"]
    reads = record["completed_reads"]
    sleep_requested = record["sleep_requested"]
    event_id = record["event_id"]
    kind = record["kind"]
    status = record["result_status"]
    timestamp = record["timestamp"]
    if type(sequence) is not int or sequence != expected_sequence or sequence < 1:
        raise ValueError("journal local_sequence is not contiguous")
    if type(revision) is not int or revision < 0:
        raise ValueError("journal session_revision is invalid")
    if previous_revision is not None and revision <= previous_revision:
        raise ValueError("journal session_revision did not advance")
    if type(digest) is not str or _SHA256_RE.fullmatch(digest) is None:
        raise ValueError("journal neural_state_sha256 is invalid")
    if type(epoch) is not int or epoch < 0:
        raise ValueError("journal parameter_epoch is invalid")
    if type(reads) is not int or reads < 0:
        raise ValueError("journal completed_reads is invalid")
    if type(sleep_requested) is not bool:
        raise ValueError("journal sleep_requested must be boolean")
    if type(event_id) is not str or not event_id or len(event_id) > 512:
        raise ValueError("journal event_id is invalid")
    if kind not in ("material", "wake"):
        raise ValueError("journal kind is invalid")
    if type(status) is not str or not status or len(status) > 256:
        raise ValueError("journal result_status is invalid")
    if type(timestamp) is not str or len(timestamp) > 64 or not timestamp.endswith("Z"):
        raise ValueError("journal timestamp is invalid")
    try:
        datetime.fromisoformat(timestamp[:-1] + "+00:00")
    except ValueError as exc:
        raise ValueError("journal timestamp is not ISO-8601 UTC") from exc


def scan_resident_journal(path: str | os.PathLike[str]) -> JournalScan:
    """Validate a journal prefix and truncate a damaged terminal record."""

    journal_path = Path(path)
    if not journal_path.exists():
        return JournalScan(0, None, 0, 0)
    if _is_reparse_point(journal_path) or not journal_path.is_file():
        raise DawnResidentValidationError(
            "resident journal must be a regular non-reparse file"
        )
    file_size = journal_path.stat().st_size
    count = 0
    previous_revision: int | None = None
    last_record: dict[str, Any] | None = None
    last_valid_offset = 0
    truncated_bytes = 0

    try:
        with journal_path.open("rb") as handle:
            while True:
                line_start = handle.tell()
                raw = handle.readline(MAX_JOURNAL_LINE_BYTES + 1)
                if not raw:
                    break
                line_end = handle.tell()
                valid = False
                parsed: dict[str, Any] | None = None
                if (
                    len(raw) <= MAX_JOURNAL_LINE_BYTES
                    and raw.endswith(b"\n")
                    and raw != b"\n"
                ):
                    try:
                        text_line = raw[:-1].decode("utf-8", errors="strict")
                        candidate = json.loads(
                            text_line, parse_constant=_reject_json_constant
                        )
                        _validate_journal_record(
                            candidate,
                            expected_sequence=count + 1,
                            previous_revision=previous_revision,
                        )
                    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
                        valid = False
                    else:
                        valid = True
                        parsed = candidate
                if valid and parsed is not None:
                    count += 1
                    previous_revision = parsed["session_revision"]
                    last_record = parsed
                    last_valid_offset = line_end
                    continue

                # Only the terminal bytes can be a partial write.  Corruption
                # before another record must never be silently discarded.
                next_byte = handle.read(1)
                if next_byte:
                    raise DawnResidentJournalError(
                        f"resident journal corruption before tail at byte {line_start}"
                    )
                truncated_bytes = file_size - last_valid_offset
                break
    except OSError as exc:
        raise DawnResidentJournalError(
            f"resident journal cannot be read: {journal_path}"
        ) from exc

    if truncated_bytes:
        try:
            with journal_path.open("r+b") as handle:
                handle.truncate(last_valid_offset)
                handle.flush()
                os.fsync(handle.fileno())
        except OSError as exc:
            raise DawnResidentJournalError(
                "resident journal partial tail could not be truncated"
            ) from exc
    return JournalScan(count, last_record, last_valid_offset, truncated_bytes)


class DawnResidentJournal:
    """Small fsync-before-visible JSONL journal with one writer per workspace."""

    def __init__(self, path: Path, stream: Any, scan: JournalScan) -> None:
        self.path = path
        self._stream = stream
        self.count = scan.count
        self.last_record = scan.last_record
        self.last_valid_offset = scan.last_valid_offset
        self.truncated_bytes = scan.truncated_bytes
        self._last_revision = (
            None if scan.last_record is None else scan.last_record["session_revision"]
        )

    @classmethod
    def open(cls, path: str | os.PathLike[str]) -> "DawnResidentJournal":
        journal_path = Path(path)
        scan = scan_resident_journal(journal_path)
        if journal_path.exists() and _is_reparse_point(journal_path):
            raise DawnResidentValidationError(
                "resident journal must not be a symlink or junction"
            )
        try:
            stream = journal_path.open("ab", buffering=0)
        except OSError as exc:
            raise DawnResidentJournalError(
                f"resident journal cannot be opened: {journal_path}"
            ) from exc
        return cls(journal_path, stream, scan)

    @property
    def next_sequence(self) -> int:
        return self.count + 1

    def append_step(
        self,
        *,
        event_id: str,
        kind: str,
        session_revision: int,
        neural_state_sha256: str,
        parameter_epoch: int,
        completed_reads: int,
        sleep_requested: bool,
        result_status: str,
        timestamp: str | None = None,
    ) -> dict[str, Any]:
        record = {
            "local_sequence": self.next_sequence,
            "event_id": event_id,
            "kind": kind,
            "session_revision": session_revision,
            "neural_state_sha256": neural_state_sha256,
            "parameter_epoch": parameter_epoch,
            "completed_reads": completed_reads,
            "sleep_requested": sleep_requested,
            "result_status": result_status,
            "timestamp": timestamp or _utc_timestamp(),
        }
        _validate_journal_record(
            record,
            expected_sequence=self.next_sequence,
            previous_revision=self._last_revision,
        )
        encoded = (
            json.dumps(
                record,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")
            + b"\n"
        )
        if len(encoded) > MAX_JOURNAL_LINE_BYTES:
            raise DawnResidentJournalError(
                "resident journal record exceeds the fixed line limit"
            )
        view = memoryview(encoded)
        try:
            while view:
                written = self._stream.write(view)
                if written is None or written <= 0:
                    raise OSError("short journal write")
                view = view[written:]
            os.fsync(self._stream.fileno())
        except OSError as exc:
            raise DawnResidentJournalError(
                "resident journal append/fsync failed"
            ) from exc
        self.count += 1
        self.last_record = record
        self._last_revision = record["session_revision"]
        return record

    def close(self) -> None:
        stream = self._stream
        self._stream = None
        if stream is not None:
            stream.close()

    def __enter__(self) -> "DawnResidentJournal":
        return self

    def __exit__(self, *unused: Any) -> None:
        self.close()


def _validate_state_object(value: Any, *, label: str) -> dict[str, Any]:
    if type(value) is not dict:
        raise DawnResidentProtocolError(f"{label} state must be an object")
    required = {
        "local_sequence",
        "session_revision",
        "neural_state_sha256",
        "parameter_epoch",
        "completed_reads",
    }
    if set(value) != required:
        raise DawnResidentProtocolError(
            f"{label} state fields differ from the fixed protocol"
        )
    for name in ("local_sequence", "session_revision", "parameter_epoch", "completed_reads"):
        if type(value[name]) is not int or value[name] < 0:
            raise DawnResidentProtocolError(f"{label}.{name} must be nonnegative integer")
    if (
        type(value["neural_state_sha256"]) is not str
        or _SHA256_RE.fullmatch(value["neural_state_sha256"]) is None
    ):
        raise DawnResidentProtocolError(
            f"{label}.neural_state_sha256 must be 64 lowercase hex characters"
        )
    return dict(value)


class ResidentProtocolValidator:
    """Strictly validate ordered child frames before they reach callbacks."""

    def __init__(self) -> None:
        self.ready: dict[str, Any] | None = None
        self.current_state: dict[str, Any] | None = None
        self.last_step: dict[str, Any] | None = None
        self.sleep_request: dict[str, Any] | None = None
        self.stopped: dict[str, Any] | None = None
        self.steps_this_run = 0

    def _require_ready(self, label: str) -> None:
        if self.ready is None or self.current_state is None:
            raise DawnResidentProtocolError(f"{label} arrived before ready")

    def _check_state_matches_current(self, state: dict[str, Any], *, label: str) -> None:
        if self.current_state is None or state != self.current_state:
            raise DawnResidentProtocolError(
                f"{label} state differs from the last committed protocol state"
            )

    def accept(self, event: Any) -> dict[str, Any]:
        if type(event) is not dict:
            raise DawnResidentProtocolError("protocol line must be a JSON object")
        if event.get("schema") != PROTOCOL_SCHEMA:
            raise DawnResidentProtocolError("protocol schema differs")
        event_type = event.get("type")
        if type(event_type) is not str:
            raise DawnResidentProtocolError("protocol type is missing")

        if event_type == "error":
            if type(event.get("code")) is not str or type(event.get("message")) is not str:
                raise DawnResidentProtocolError("error protocol frame is malformed")
            return dict(event)

        if event_type == "ready":
            if self.ready is not None:
                raise DawnResidentProtocolError("duplicate ready frame")
            for field in (
                "instance_id",
                "workspace",
                "identity",
                "runtime",
                "real_ling",
                "synthetic_fixture",
                "bootstrap_injected",
                "journal_path",
                "timestamp",
            ):
                if field not in event:
                    raise DawnResidentProtocolError(f"ready missing field: {field}")
            if event["real_ling"] is not False:
                raise DawnResidentProtocolError("resident must report real_ling=false")
            if event["synthetic_fixture"] is not True:
                raise DawnResidentProtocolError(
                    "resident must report synthetic_fixture=true"
                )
            identity = event["identity"]
            runtime_info = event["runtime"]
            if (
                type(identity) is not dict
                or identity.get("real_ling") is not False
                or identity.get("synthetic_fixture") is not True
                or type(identity.get("fixture")) is not str
                or not identity["fixture"]
            ):
                raise DawnResidentProtocolError("ready fixture identity is invalid")
            if (
                type(runtime_info) is not dict
                or runtime_info.get("device") != "cpu"
                or runtime_info.get("allow_gpu") is not False
            ):
                raise DawnResidentProtocolError(
                    "resident runtime must be cpu with allow_gpu=false"
                )
            if type(event["bootstrap_injected"]) is not bool:
                raise DawnResidentProtocolError("bootstrap_injected must be boolean")
            state = _validate_state_object(event.get("state"), label="ready")
            self.ready = dict(event)
            self.current_state = state
            return dict(event)

        self._require_ready(event_type)
        assert self.current_state is not None

        if event_type == "step":
            required = _JOURNAL_FIELDS | {"schema", "type"}
            missing = required - set(event)
            if missing:
                raise DawnResidentProtocolError(
                    "step missing fields: " + ", ".join(sorted(missing))
                )
            if event["local_sequence"] != self.current_state["local_sequence"] + 1:
                raise DawnResidentProtocolError(
                    "step local_sequence is not contiguous"
                )
            if event["session_revision"] <= self.current_state["session_revision"]:
                raise DawnResidentProtocolError(
                    "step session_revision did not advance"
                )
            if (
                type(event["event_id"]) is not str
                or not event["event_id"]
                or event["event_id"] == (self.last_step or {}).get("event_id")
            ):
                raise DawnResidentProtocolError(
                    "step event_id is empty or duplicates the previous step"
                )
            if event["kind"] not in ("material", "wake"):
                raise DawnResidentProtocolError("step kind is invalid")
            if (
                type(event["neural_state_sha256"]) is not str
                or _SHA256_RE.fullmatch(event["neural_state_sha256"]) is None
            ):
                raise DawnResidentProtocolError(
                    "step neural_state_sha256 is invalid"
                )
            if (
                type(event["parameter_epoch"]) is not int
                or event["parameter_epoch"] < 0
                or type(event["completed_reads"]) is not int
                or event["completed_reads"] < 0
                or type(event["sleep_requested"]) is not bool
                or type(event["result_status"]) is not str
                or not event["result_status"]
                or type(event["timestamp"]) is not str
            ):
                raise DawnResidentProtocolError("step state/result fields are invalid")
            self.current_state = {
                "local_sequence": event["local_sequence"],
                "session_revision": event["session_revision"],
                "neural_state_sha256": event["neural_state_sha256"],
                "parameter_epoch": event["parameter_epoch"],
                "completed_reads": event["completed_reads"],
            }
            self.last_step = dict(event)
            self.steps_this_run += 1
            return dict(event)

        if event_type == "sleep_request":
            if self.sleep_request is not None:
                raise DawnResidentProtocolError("duplicate sleep_request frame")
            state = _validate_state_object(event.get("state"), label="sleep_request")
            self._check_state_matches_current(state, label="sleep_request")
            resumed = event.get("resumed")
            waiting = event.get("waiting")
            requests = event.get("requests")
            if type(resumed) is not bool or waiting is not True:
                raise DawnResidentProtocolError(
                    "sleep_request waiting/resumed flags are invalid"
                )
            if resumed and self.steps_this_run != 0:
                raise DawnResidentProtocolError(
                    "resumed sleep_request cannot follow newly committed steps"
                )
            if not resumed and (
                self.last_step is None or self.last_step.get("sleep_requested") is not True
            ):
                raise DawnResidentProtocolError(
                    "new sleep_request lacks a sleep_requested step"
                )
            if type(requests) is not list or not requests:
                raise DawnResidentProtocolError(
                    "sleep_request must list at least one pending request"
                )
            for request in requests:
                if (
                    type(request) is not dict
                    or type(request.get("decision_id")) is not str
                    or not request["decision_id"]
                    or request.get("activity") not in ("sleep", "learn")
                    or type(request.get("parameter_epoch")) is not int
                    or request["parameter_epoch"] < 0
                    or request.get("resolution") is not None
                ):
                    raise DawnResidentProtocolError(
                        "sleep_request contains an invalid or resolved request"
                    )
            self.sleep_request = dict(event)
            return dict(event)

        if event_type == "stopped":
            if self.stopped is not None:
                raise DawnResidentProtocolError("duplicate stopped frame")
            reason = event.get("reason")
            if reason not in ("max_events", "stop_file", "sleep_blocked"):
                raise DawnResidentProtocolError("stopped reason is invalid")
            state = _validate_state_object(event.get("state"), label="stopped")
            self._check_state_matches_current(state, label="stopped")
            if reason == "sleep_blocked" and self.sleep_request is None:
                raise DawnResidentProtocolError(
                    "sleep_blocked stop lacks a sleep_request boundary"
                )
            if self.sleep_request is not None and reason != "sleep_blocked":
                raise DawnResidentProtocolError(
                    "sleep boundary only permits a sleep_blocked stop"
                )
            self.stopped = dict(event)
            return dict(event)

        raise DawnResidentProtocolError(f"unknown protocol type: {event_type}")


def _write_protocol_line(stream: Any, payload: Mapping[str, Any]) -> None:
    encoded = (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        + b"\n"
    )
    if len(encoded) > MAX_PROTOCOL_LINE_BYTES:
        raise DawnResidentProtocolError(
            "resident protocol frame exceeds the configured line limit"
        )
    stream.write(encoded.decode("utf-8"))
    stream.flush()


def _emit_child_error(stream: Any, *, code: str, exc: BaseException) -> None:
    try:
        message = _error_detail(str(exc)) or type(exc).__name__
        payload = {
            "schema": PROTOCOL_SCHEMA,
            "type": "error",
            "code": code,
            "message": message,
        }
        _write_protocol_line(stream, payload)
    except BaseException:
        pass


def _state_object(session: Any, journal: DawnResidentJournal, digest_fn: Any) -> dict[str, Any]:
    cursor = session.cursor
    return {
        "local_sequence": journal.count,
        "session_revision": cursor["revision"],
        "neural_state_sha256": digest_fn(session.state),
        "parameter_epoch": session.model.parameter_epoch,
        "completed_reads": len(cursor["covered"]),
    }


def _pending_sleep_requests(runtime: Any) -> list[dict[str, Any]]:
    requests: list[dict[str, Any]] = []
    for row in runtime.sleep_requests():
        if type(row) is not dict or row.get("resolution") is not None:
            continue
        activity = row.get("activity")
        decision_id = row.get("decision_id")
        epoch = row.get("parameter_epoch")
        if (
            activity not in ("sleep", "learn")
            or type(decision_id) is not str
            or not decision_id
            or type(epoch) is not int
            or epoch < 0
        ):
            raise RuntimeError("Dawn returned an invalid pending runtime_sleep request")
        requests.append(
            {
                "decision_id": decision_id,
                "activity": activity,
                "parameter_epoch": epoch,
                "source_revision": row.get("source_revision")
                if type(row.get("source_revision")) is int
                else None,
                "qualification": row.get("qualification")
                if type(row.get("qualification")) is str
                else None,
                "resolution": None,
            }
        )
    return requests


def _dawn_event_rows(runtime: Any) -> tuple[list[dict[str, Any]], list[tuple[dict[str, Any], dict[str, Any]]], bool]:
    rows = runtime._db.execute(
        "SELECT sequence,event_id,kind,started_at,receipt FROM events ORDER BY sequence"
    ).fetchall()
    all_rows: list[dict[str, Any]] = []
    committed: list[tuple[float, int, dict[str, Any], dict[str, Any]]] = []
    active = False
    for row in rows:
        item = dict(row)
        all_rows.append(item)
        if item["started_at"] is not None and item["receipt"] is None:
            active = True
        if item["receipt"] is not None:
            receipt = json.loads(item["receipt"])
            processed = receipt.get("processed_at")
            processed_at = float(processed) if type(processed) in (int, float) else 0.0
            committed.append((processed_at, int(item["sequence"]), item, receipt))
    committed.sort(key=lambda item: (item[0], item[1]))
    return all_rows, [(item[2], item[3]) for item in committed], active


def _reconcile_journal_with_dawn(
    journal: DawnResidentJournal,
    committed: Sequence[tuple[dict[str, Any], dict[str, Any]]],
    active: bool,
    session: Any,
    digest_fn: Any,
    pending_sleep: Sequence[Mapping[str, Any]],
) -> bool:
    """Append at most one vanished post-commit record before resuming.

    Dawn commits its harness receipt before our external journal can fsync.
    A process killed in that tiny window leaves exactly one committed event
    after the journal prefix and no active next event.  At startup the current
    committed state is still that event's post-state, so one honest recovery
    record can close the gap.  Larger gaps or a journal ahead of Dawn fail.
    """

    if journal.count == len(committed):
        if journal.count and journal.last_record is not None:
            last_event_id = journal.last_record["event_id"]
            if committed[-1][0]["event_id"] != last_event_id:
                raise DawnResidentJournalError(
                    "journal tail event does not match Dawn's last committed event"
                )
        return False

    if len(committed) == journal.count + 1 and not active:
        row, receipt = committed[-1]
        if journal.count and journal.last_record is not None:
            if row["event_id"] == journal.last_record["event_id"]:
                raise DawnResidentJournalError(
                    "journal tail duplicates the missing committed event"
                )
        state = _state_object(session, journal, digest_fn)
        result = receipt.get("result") if type(receipt.get("result")) is dict else {}
        status = result.get("status")
        if type(status) is not str or not status:
            status = "unknown"
        journal.append_step(
            event_id=row["event_id"],
            kind=row["kind"],
            session_revision=state["session_revision"],
            neural_state_sha256=state["neural_state_sha256"],
            parameter_epoch=state["parameter_epoch"],
            completed_reads=state["completed_reads"],
            sleep_requested=bool(receipt.get("sleep_requested"))
            or bool(pending_sleep),
            result_status=status,
        )
        return True

    raise DawnResidentJournalError(
        "resident journal and Dawn committed receipts are inconsistent: "
        f"journal={journal.count}, dawn={len(committed)}, active={bool(active)}"
    )


def _load_cpu_fixture(dawn_root: Path) -> tuple[Any, Any, dict[str, Any], Any, str]:
    if str(dawn_root) not in sys.path:
        sys.path.insert(0, str(dawn_root))
    with contextlib.redirect_stdout(sys.stderr):
        from scripts.train_persistent_runtime import load_runtime_model

        model_args = SimpleNamespace(
            cpu_fixture=True,
            device="cpu",
            allow_gpu=False,
            model_dir=None,
            tokenizer_dir=None,
            sources=None,
            stream_config=None,
            cognitive_config=None,
            cue_config=None,
            d_parent=None,
            gpu_settings=None,
            candidate=None,
            parent_source_identity=None,
            parent_qualification=None,
            d_parent_sha256=None,
            candidate_sha256=None,
            parent_manifest_sha256=None,
            parent_qualification_sha256=None,
            seed=None,
            trust_verified_local_code=False,
            checkpoint_layers=False,
        )
        model, codec, identity, model_context = load_runtime_model(model_args)
    if identity.get("cpu_synthetic_fixture") is not True:
        raise RuntimeError("Dawn did not return the synthetic CPU fixture identity")
    if identity.get("real_ling") is not False:
        raise RuntimeError("Dawn CPU fixture unexpectedly reported real_ling=true")
    fixture_name = identity.get("fixture")
    if type(fixture_name) is not str or not fixture_name:
        raise RuntimeError("Dawn CPU fixture identity lacks a fixture name")
    return model, codec, identity, model_context, fixture_name


async def _drive_resident(
    *,
    dawn_root: Path,
    workspace: Path,
    instance_id: str,
    max_events: int | None,
    actor_segment_tokens: int,
    bootstrap_text: str,
    stop_file: Path,
    journal: DawnResidentJournal,
    protocol_out: Any,
) -> None:
    with contextlib.redirect_stdout(sys.stderr):
        model, codec, identity, model_context, fixture_name = _load_cpu_fixture(
            dawn_root
        )

    import torch
    from dawn_core.persistent_runtime import PersistentRuntime
    from dawn_core.resident_checkpoint_store import GenerationCheckpointStore
    from dawn_core.source_addressing import SourceArchive
    from dawn_core.source_session import SourceSession
    from dawn_core.stream_state import stream_state_digest

    session_root = workspace / "session"
    archive_root = workspace / "archive"
    with contextlib.redirect_stdout(sys.stderr), contextlib.ExitStack() as stack:
        stack.enter_context(model_context)
        archive = stack.enter_context(
            SourceArchive(archive_root, instance_id=instance_id + "/archive")
        )
        committed_epoch = None
        if (session_root / "session.sqlite3").is_file():
            committed_epoch = SourceSession.committed_parameter_epoch(session_root)
        if committed_epoch is not None:
            model.parameter_epoch = committed_epoch
        checkpoint_store = GenerationCheckpointStore(session_root)
        session = stack.enter_context(
            SourceSession(
                session_root,
                model,
                archive,
                codec,
                instance_id=instance_id,
                source_identity=identity,
                checkpoint_store=checkpoint_store,
            )
        )
        runtime = stack.enter_context(
            PersistentRuntime(
                session,
                actor_segment_tokens=actor_segment_tokens,
                continuation_delay=0.0,
                expression_delay=0.0,
            )
        )

        all_rows, committed, active = _dawn_event_rows(runtime)
        pending = _pending_sleep_requests(runtime)
        recovered_record = _reconcile_journal_with_dawn(
            journal, committed, active, session, stream_state_digest, pending
        )
        fresh = not all_rows and journal.count == 0
        bootstrap_injected = False
        if fresh:
            ref = archive.register(
                corpus=BOOTSTRAP_CORPUS,
                document=BOOTSTRAP_DOCUMENT,
                revision="1",
                source_root=BOOTSTRAP_CORPUS + "/" + BOOTSTRAP_DOCUMENT,
                origin="user",
                author="vibelution-r4-bootstrap",
                text=bootstrap_text,
                title=BOOTSTRAP_TITLE,
                acquired_at="resident/bootstrap",
            )
            if not runtime.submit_material(BOOTSTRAP_EVENT_ID, ref):
                raise RuntimeError("fresh bootstrap event unexpectedly already existed")
            bootstrap_injected = True

        state = _state_object(session, journal, stream_state_digest)
        _write_protocol_line(
            protocol_out,
            {
                "schema": PROTOCOL_SCHEMA,
                "type": "ready",
                "instance_id": instance_id,
                "workspace": str(workspace),
                "identity": {
                    "real_ling": False,
                    "synthetic_fixture": True,
                    "fixture": fixture_name,
                },
                "real_ling": False,
                "synthetic_fixture": True,
                "runtime": {
                    "python": sys.version.split()[0],
                    "torch": torch.__version__,
                    "device": "cpu",
                    "allow_gpu": False,
                },
                "state": state,
                "bootstrap_injected": bootstrap_injected,
                "journal_path": JOURNAL_FILENAME,
                "journal_recovered_bytes": journal.truncated_bytes,
                "journal_recovered_record": recovered_record,
                "max_events": max_events,
                "timestamp": _utc_timestamp(),
            },
        )

        if stop_file.exists():
            _write_protocol_line(
                protocol_out,
                {
                    "schema": PROTOCOL_SCHEMA,
                    "type": "stopped",
                    "reason": "stop_file",
                    "state": state,
                    "timestamp": _utc_timestamp(),
                },
            )
            return

        if pending:
            _write_protocol_line(
                protocol_out,
                {
                    "schema": PROTOCOL_SCHEMA,
                    "type": "sleep_request",
                    "requests": pending,
                    "state": state,
                    "waiting": True,
                    "resumed": True,
                    "timestamp": _utc_timestamp(),
                },
            )
            _write_protocol_line(
                protocol_out,
                {
                    "schema": PROTOCOL_SCHEMA,
                    "type": "stopped",
                    "reason": "sleep_blocked",
                    "state": state,
                    "timestamp": _utc_timestamp(),
                },
            )
            return

        steps_this_run = 0
        while True:
            if max_events is not None and steps_this_run >= max_events:
                state = _state_object(session, journal, stream_state_digest)
                _write_protocol_line(
                    protocol_out,
                    {
                        "schema": PROTOCOL_SCHEMA,
                        "type": "stopped",
                        "reason": "max_events",
                        "state": state,
                        "timestamp": _utc_timestamp(),
                    },
                )
                return
            if stop_file.exists():
                state = _state_object(session, journal, stream_state_digest)
                _write_protocol_line(
                    protocol_out,
                    {
                        "schema": PROTOCOL_SCHEMA,
                        "type": "stopped",
                        "reason": "stop_file",
                        "state": state,
                        "timestamp": _utc_timestamp(),
                    },
                )
                return

            receipt = await runtime.run_next()
            state = _state_object(session, journal, stream_state_digest)
            pending = _pending_sleep_requests(runtime)
            result = receipt.get("result") if type(receipt.get("result")) is dict else {}
            status = result.get("status")
            if type(status) is not str or not status:
                status = "unknown"
            sleep_requested = bool(receipt.get("sleep_requested")) or bool(pending)
            record = journal.append_step(
                event_id=receipt["event_id"],
                kind=receipt["kind"],
                session_revision=state["session_revision"],
                neural_state_sha256=state["neural_state_sha256"],
                parameter_epoch=state["parameter_epoch"],
                completed_reads=state["completed_reads"],
                sleep_requested=sleep_requested,
                result_status=status,
            )
            state["local_sequence"] = journal.count
            activity = result.get("activity")
            successor = receipt.get("successor_event_id")
            _write_protocol_line(
                protocol_out,
                {
                    "schema": PROTOCOL_SCHEMA,
                    "type": "step",
                    **record,
                    "activity": activity if type(activity) is str else None,
                    "successor_event_id": successor
                    if type(successor) is str
                    else None,
                },
            )
            steps_this_run += 1

            if receipt.get("sleep_requested") or pending:
                if not pending:
                    raise RuntimeError(
                        "Dawn reported a sleep boundary without a pending runtime_sleep request"
                    )
                _write_protocol_line(
                    protocol_out,
                    {
                        "schema": PROTOCOL_SCHEMA,
                        "type": "sleep_request",
                        "requests": pending,
                        "state": state,
                        "waiting": True,
                        "resumed": False,
                        "timestamp": _utc_timestamp(),
                    },
                )
                _write_protocol_line(
                    protocol_out,
                    {
                        "schema": PROTOCOL_SCHEMA,
                        "type": "stopped",
                        "reason": "sleep_blocked",
                        "state": state,
                        "timestamp": _utc_timestamp(),
                    },
                )
                return


def _parse_cli(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dawn-root", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--instance-id", required=True)
    parser.add_argument("--max-events", type=int, default=None)
    parser.add_argument(
        "--actor-segment-tokens",
        type=int,
        default=DEFAULT_ACTOR_SEGMENT_TOKENS,
    )
    parser.add_argument("--stop-file", type=Path, default=None)
    parser.add_argument(
        "--bootstrap-text",
        default=BOOTSTRAP_TEXT,
        help="Bootstrap text used only when an empty workspace is first created.",
    )
    return parser.parse_args(argv)


def _run_child_cli(args: argparse.Namespace, protocol_out: Any) -> int:
    max_events = (
        None
        if args.max_events is None
        else _validate_positive_int(args.max_events, label="max_events")
    )
    actor_segment_tokens = _validate_positive_int(
        args.actor_segment_tokens, label="actor_segment_tokens"
    )
    instance_id = _validate_instance_id(args.instance_id)
    if type(args.bootstrap_text) is not str or not args.bootstrap_text.strip():
        raise DawnResidentValidationError("bootstrap_text must be nonempty")
    if len(args.bootstrap_text) > 512:
        raise DawnResidentValidationError("bootstrap_text is too long")
    if not args.dawn_root.is_dir():
        raise DawnResidentValidationError(
            f"Dawn root does not exist: {args.dawn_root}"
        )
    dawn_root = args.dawn_root.resolve(strict=True)
    required = (
        dawn_root / "dawn_core" / "persistent_runtime.py",
        dawn_root / "scripts" / "train_persistent_runtime.py",
    )
    if any(not path.is_file() for path in required):
        raise DawnResidentValidationError(
            f"Dawn runtime files are missing under: {dawn_root}"
        )
    workspace = validate_resident_workspace(args.workspace, dawn_root, create=True)
    _validate_child_workspace_entries(workspace)
    stop_file = (
        workspace / STOP_FILENAME
        if args.stop_file is None
        else _validate_contained_file(args.stop_file, workspace, label="stop_file")
    )
    if args.stop_file is None:
        _validate_contained_file(stop_file, workspace, label="stop_file")
    journal_path = _validate_contained_file(
        workspace / JOURNAL_FILENAME, workspace, label="journal"
    )
    lock_path = _validate_contained_file(
        workspace / JOURNAL_LOCK_FILENAME, workspace, label="journal lock"
    )

    with DawnResidentWorkspaceLock(lock_path):
        with DawnResidentJournal.open(journal_path) as journal:
            asyncio.run(
                _drive_resident(
                    dawn_root=dawn_root,
                    workspace=workspace,
                    instance_id=instance_id,
                    max_events=max_events,
                    actor_segment_tokens=actor_segment_tokens,
                    bootstrap_text=args.bootstrap_text,
                    stop_file=stop_file,
                    journal=journal,
                    protocol_out=protocol_out,
                )
            )
    return EXIT_OK


def _main(argv: Sequence[str] | None = None) -> int:
    protocol_out = sys.stdout
    # Python-level output from Dawn, PyTorch, or accidental prints is always
    # redirected away from the machine-only stdout protocol stream.
    sys.stdout = sys.stderr
    try:
        args = _parse_cli(argv)
        return _run_child_cli(args, protocol_out)
    except SystemExit:
        raise
    except DawnResidentValidationError as exc:
        _emit_child_error(protocol_out, code="validation_error", exc=exc)
        return EXIT_VALIDATION_ERROR
    except DawnResidentWorkspaceBusy as exc:
        _emit_child_error(protocol_out, code="workspace_busy", exc=exc)
        return EXIT_WORKSPACE_BUSY
    except DawnResidentJournalError as exc:
        _emit_child_error(protocol_out, code="journal_error", exc=exc)
        return EXIT_RUNTIME_ERROR
    except DawnResidentProtocolError as exc:
        _emit_child_error(protocol_out, code="protocol_error", exc=exc)
        return EXIT_RUNTIME_ERROR
    except BaseException as exc:
        _emit_child_error(protocol_out, code="runtime_error", exc=exc)
        return EXIT_RUNTIME_ERROR


@dataclass(frozen=True, slots=True)
class _ChildLaunchPlan:
    dawn_root: Path
    python_executable: Path
    workspace: Path
    instance_id: str
    max_events: int | None
    actor_segment_tokens: int
    bootstrap_text: str
    stop_file: Path


class DawnResidentSession:
    """Live supervised child stream; iterator and context manager."""

    def __init__(
        self,
        supervisor: "DawnResidentSupervisor",
        process: subprocess.Popen[str],
        plan: _ChildLaunchPlan,
        *,
        workspace: Path,
        stop_file: Path,
        total_timeout: float | None,
        idle_timeout: float,
        stop_event: threading.Event | None,
        cancel_event: threading.Event | None,
    ) -> None:
        self._supervisor = supervisor
        self._process = process
        self.pid = process.pid
        self.workspace = workspace
        self.stop_file = stop_file
        self._total_timeout = total_timeout
        self._idle_timeout = idle_timeout
        self._stop_event = stop_event
        self._cancel_event = cancel_event
        self._started_at = time.monotonic()
        self._last_activity = self._started_at
        self._total_deadline = (
            None if total_timeout is None else self._started_at + total_timeout
        )
        self._queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._stderr_bytes = bytearray()
        self._stderr_lock = threading.Lock()
        self._reader_threads: list[threading.Thread] = []
        self._state_lock = threading.RLock()
        self._terminate_requested = threading.Event()
        self._finished = False
        self._terminal_seen = False
        self._reaped = False
        self._returncode: int | None = None
        self._events: list[dict[str, Any]] = []
        self._validator = ResidentProtocolValidator()
        self._result: DawnResidentResult | None = None
        self._error_frame: dict[str, Any] | None = None
        self._start_readers()

    def _start_readers(self) -> None:
        def stdout_reader() -> None:
            try:
                while True:
                    line = self._process.stdout.readline(MAX_PROTOCOL_LINE_BYTES + 1)
                    if line == "":
                        self._queue.put(("eof", None))
                        return
                    self._queue.put(("line", line))
            except BaseException as exc:
                self._queue.put(("reader_error", exc))

        def stderr_reader() -> None:
            try:
                while True:
                    chunk = self._process.stderr.readline(1024)
                    if chunk == "":
                        return
                    data = chunk.encode("utf-8", errors="replace")
                    with self._stderr_lock:
                        self._stderr_bytes.extend(data)
                        if len(self._stderr_bytes) > MAX_STDERR_BYTES:
                            del self._stderr_bytes[: len(self._stderr_bytes) - MAX_STDERR_BYTES]
            except BaseException:
                return

        for target, name in (
            (stdout_reader, "dawn-resident-stdout"),
            (stderr_reader, "dawn-resident-stderr"),
        ):
            thread = threading.Thread(target=target, name=name, daemon=True)
            thread.start()
            self._reader_threads.append(thread)

    @property
    def finished(self) -> bool:
        return self._finished

    @property
    def steps(self) -> tuple[dict[str, Any], ...]:
        return self._completed_steps()

    @property
    def result(self) -> DawnResidentResult | None:
        return self._result

    @property
    def ready(self) -> dict[str, Any] | None:
        return None if self._validator.ready is None else dict(self._validator.ready)

    @property
    def sleep_request(self) -> dict[str, Any] | None:
        return (
            None
            if self._validator.sleep_request is None
            else dict(self._validator.sleep_request)
        )

    def _completed_steps(self) -> tuple[dict[str, Any], ...]:
        return tuple(
            dict(event) for event in self._events if event.get("type") == "step"
        )

    def _stderr_tail(self) -> str:
        with self._stderr_lock:
            raw = bytes(self._stderr_bytes)
        return _error_detail(raw, limit=MAX_ERROR_DETAIL)

    def _join_readers(self) -> None:
        for thread in self._reader_threads:
            thread.join(timeout=2.0)
        for stream in (self._process.stdout, self._process.stderr):
            try:
                if stream is not None and not stream.closed:
                    stream.close()
            except OSError:
                pass

    def _terminate_and_reap(self) -> None:
        with self._state_lock:
            proc = self._process
            if proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=1.5)
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    try:
                        proc.wait(timeout=5.0)
                    except subprocess.TimeoutExpired:
                        pass
            else:
                try:
                    proc.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    pass
            self._returncode = proc.poll()
            self._reaped = self._returncode is not None
        self._join_readers()

    def _wait_for_process_exit(self) -> None:
        while self._process.poll() is None:
            self._check_control_or_deadline()
            time.sleep(0.02)
        if not self._reaped:
            with self._state_lock:
                self._returncode = self._process.poll()
                self._reaped = self._returncode is not None
            self._join_readers()

    def _current_state(self) -> dict[str, Any]:
        state = self._validator.current_state
        if state is not None:
            return dict(state)
        return {
            "local_sequence": 0,
            "session_revision": 0,
            "neural_state_sha256": None,
            "parameter_epoch": 0,
            "completed_reads": 0,
        }

    def _result_for(self, status: str) -> DawnResidentResult:
        state = self._current_state()
        ready = None if self._validator.ready is None else dict(self._validator.ready)
        return DawnResidentResult(
            status=status,
            returncode=self._returncode if self._returncode is not None else -1,
            pid=self.pid,
            workspace=str(self.workspace),
            ready=ready,
            steps=self._completed_steps(),
            sleep_request=None
            if self._validator.sleep_request is None
            else dict(self._validator.sleep_request),
            events=tuple(dict(event) for event in self._events),
            journal_sequence=int(state["local_sequence"]),
            session_revision=int(state["session_revision"]),
            neural_state_sha256=state["neural_state_sha256"],
            stderr_tail=self._stderr_tail(),
            elapsed_ms=max(0, round((time.monotonic() - self._started_at) * 1000)),
        )

    def _finalize(self, status: str) -> DawnResidentResult:
        if self._result is None:
            self._result = self._result_for(status)
        self._finished = True
        self._supervisor._clear_session(self)
        return self._result

    def _protocol_error(self, message: str) -> DawnResidentProtocolError:
        self._terminate_and_reap()
        self._finalize("protocol_error")
        return DawnResidentProtocolError(
            message,
            pid=self.pid,
            partial_steps=self._completed_steps(),
            reaped=self._reaped,
        )

    def _raise_process_error(
        self,
        message: str,
        *,
        child_code: str | None = None,
        child_message: str | None = None,
    ) -> None:
        self._terminate_and_reap()
        self._finalize("process_error")
        detail = _error_detail(message)
        if child_message:
            detail += ": " + _error_detail(child_message)
        stderr = self._stderr_tail()
        if stderr and stderr not in detail:
            detail += "; stderr: " + stderr
        if len(detail) > MAX_ERROR_DETAIL + 800:
            detail = detail[-(MAX_ERROR_DETAIL + 800) :]
        if child_code == "workspace_busy":
            raise DawnResidentWorkspaceBusy(detail)
        if child_code == "journal_error":
            raise DawnResidentJournalError(detail)
        if child_code == "validation_error":
            raise DawnResidentValidationError(detail)
        if child_code == "protocol_error":
            raise DawnResidentProtocolError(
                detail,
                pid=self.pid,
                partial_steps=self._completed_steps(),
                reaped=self._reaped,
            )
        raise DawnResidentProcessError(
            detail,
            returncode=self._returncode,
            stderr_tail=stderr,
            child_code=child_code,
            pid=self.pid,
            partial_steps=self._completed_steps(),
            reaped=self._reaped,
        )

    def _check_control_or_deadline(self) -> None:
        if self._cancel_event is not None and self._cancel_event.is_set():
            self._terminate_and_reap()
            self._finalize("cancelled")
            raise DawnResidentCancelled(
                "Dawn resident was cancelled by its parent (for example lease loss)",
                pid=self.pid,
                partial_steps=self._completed_steps(),
                reaped=self._reaped,
            )
        if self._terminate_requested.is_set():
            self._terminate_and_reap()
            self._finalize("terminated")
            raise StopIteration
        if self._stop_event is not None and self._stop_event.is_set():
            self._terminate_and_reap()
            self._finalize("stop_requested")
            raise StopIteration
        if self.stop_file.exists():
            self._terminate_and_reap()
            self._finalize("stopped_by_marker")
            raise StopIteration
        now = time.monotonic()
        if self._total_deadline is not None and now >= self._total_deadline:
            self._terminate_and_reap()
            self._finalize("timeout")
            raise DawnResidentTimeout(
                f"Dawn resident exceeded total timeout of {self._total_timeout:g}s",
                kind="total",
                timeout_seconds=float(self._total_timeout or 0.0),
                pid=self.pid,
                partial_steps=self._completed_steps(),
                reaped=self._reaped,
            )
        idle_elapsed = now - self._last_activity
        if idle_elapsed >= self._idle_timeout:
            self._terminate_and_reap()
            self._finalize("timeout")
            raise DawnResidentTimeout(
                f"Dawn resident was idle for {idle_elapsed:.3f}s "
                f"(limit {self._idle_timeout:g}s)",
                kind="idle",
                timeout_seconds=self._idle_timeout,
                pid=self.pid,
                partial_steps=self._completed_steps(),
                reaped=self._reaped,
            )

    def _wait_timeout(self) -> float:
        now = time.monotonic()
        waits = [0.05]
        if self._total_deadline is not None:
            waits.append(max(0.005, self._total_deadline - now))
        waits.append(max(0.005, self._idle_timeout - (now - self._last_activity)))
        return min(waits)

    def _finish_after_terminal(self) -> None:
        assert self._validator.stopped is not None
        if self._error_frame is not None:
            self._raise_process_error(
                "Dawn resident reported an error",
                child_code=self._error_frame.get("code"),
                child_message=self._error_frame.get("message"),
            )
        self._wait_for_process_exit()
        self._join_readers()
        if self._error_frame is not None:
            self._raise_process_error(
                "Dawn resident reported an error",
                child_code=self._error_frame.get("code"),
                child_message=self._error_frame.get("message"),
            )
        if self._returncode != 0:
            self._raise_process_error(
                f"Dawn resident exited with code {self._returncode}"
            )
        self._finalize(self._validator.stopped["reason"])
        raise StopIteration

    def _handle_eof(self) -> None:
        if self._error_frame is not None:
            self._raise_process_error(
                "Dawn resident reported an error",
                child_code=self._error_frame.get("code"),
                child_message=self._error_frame.get("message"),
            )
        self._wait_for_process_exit()
        self._join_readers()
        if self._error_frame is not None:
            self._raise_process_error(
                "Dawn resident reported an error",
                child_code=self._error_frame.get("code"),
                child_message=self._error_frame.get("message"),
            )
        if self._returncode != 0:
            self._raise_process_error(
                f"Dawn resident exited with code {self._returncode}"
            )
        if not self._terminal_seen:
            self._finalize("protocol_error")
            raise DawnResidentProtocolError(
                "Dawn resident stdout ended without a terminal frame",
                pid=self.pid,
                partial_steps=self._completed_steps(),
                reaped=self._reaped,
            )
        raise StopIteration

    def _accept_line(self, line: str) -> dict[str, Any]:
        encoded = line.encode("utf-8", errors="strict")
        if len(encoded) > MAX_PROTOCOL_LINE_BYTES:
            raise self._protocol_error(
                "Dawn resident exceeded the protocol line length limit"
            )
        if not line.endswith("\n"):
            raise self._protocol_error(
                "Dawn resident sent an incomplete protocol line"
            )
        if not line.strip():
            raise self._protocol_error("Dawn resident sent a blank protocol line")
        try:
            parsed = json.loads(line, parse_constant=_reject_json_constant)
        except (json.JSONDecodeError, ValueError) as exc:
            raise self._protocol_error(
                f"Dawn resident sent invalid JSON: {type(exc).__name__}"
            ) from exc
        try:
            event = self._validator.accept(parsed)
        except DawnResidentProtocolError as exc:
            raise self._protocol_error(str(exc)) from exc
        if event["type"] == "error":
            self._error_frame = event
        if event["type"] == "stopped":
            self._terminal_seen = True
        return event

    def next_event(self) -> dict[str, Any]:
        while True:
            if self._finished:
                raise StopIteration
            if self._terminal_seen:
                self._finish_after_terminal()
            self._check_control_or_deadline()
            try:
                kind, payload = self._queue.get(timeout=self._wait_timeout())
            except queue.Empty:
                self._check_control_or_deadline()
                continue
            if kind == "reader_error":
                raise self._protocol_error(
                    "Dawn resident stdout reader failed: "
                    + type(payload).__name__
                )
            if kind == "eof":
                self._handle_eof()
            line = payload
            if type(line) is not str:
                raise self._protocol_error("Dawn resident sent a non-text line")
            event = self._accept_line(line)
            self._last_activity = time.monotonic()
            self._events.append(event)
            return dict(event)

    def __iter__(self) -> "DawnResidentSession":
        return self

    def __next__(self) -> dict[str, Any]:
        return self.next_event()

    def terminate(self) -> None:
        """Immediately terminate and reap the child from any thread."""

        self._terminate_requested.set()
        self._terminate_and_reap()

    def wait(self) -> DawnResidentResult:
        """Drain protocol until terminal and return the explicit result."""

        while True:
            try:
                self.next_event()
            except StopIteration:
                if self._result is None:
                    self._finalize("stopped")
                return self._result

    def __enter__(self) -> "DawnResidentSession":
        return self

    def __exit__(self, *unused: Any) -> None:
        if not self._finished:
            self._terminate_and_reap()
            self._finalize("terminated")

    def __del__(self) -> None:
        try:
            if not self._finished:
                self.terminate()
        except BaseException:
            pass


class DawnResidentSupervisor:
    """Launch, stream, callback, time out, and terminate resident children."""

    def __init__(
        self,
        *,
        dawn_root: str | os.PathLike[str] | None = None,
        python_executable: str | os.PathLike[str] | None = None,
        workspace_root: str | os.PathLike[str] | None = None,
        default_total_timeout: float | None = None,
        default_idle_timeout: float = DEFAULT_IDLE_TIMEOUT,
    ) -> None:
        self.dawn_root = Path(dawn_root) if dawn_root is not None else None
        self.python_executable = (
            Path(python_executable) if python_executable is not None else None
        )
        self.workspace_root = (
            Path(workspace_root) if workspace_root is not None else None
        )
        self.default_total_timeout = _validate_timeout(
            default_total_timeout, label="default_total_timeout", allow_none=True
        )
        self.default_idle_timeout = _validate_timeout(
            default_idle_timeout, label="default_idle_timeout"
        )
        self._active_session: DawnResidentSession | None = None
        self._active_lock = threading.RLock()

    def _build_child_command(self, plan: _ChildLaunchPlan) -> list[str]:
        command = [
            str(plan.python_executable),
            "-I",
            "-B",
            "-X",
            "utf8",
            str(Path(__file__).resolve()),
            "--dawn-root",
            str(plan.dawn_root),
            "--workspace",
            str(plan.workspace),
            "--instance-id",
            plan.instance_id,
            "--actor-segment-tokens",
            str(plan.actor_segment_tokens),
            "--stop-file",
            str(plan.stop_file),
            "--bootstrap-text",
            plan.bootstrap_text,
        ]
        if plan.max_events is not None:
            command.extend(["--max-events", str(plan.max_events)])
        return command

    def start(
        self,
        workspace: str | os.PathLike[str],
        *,
        instance_id: str = "vibelution-dawn-resident",
        max_events: int | None = None,
        actor_segment_tokens: int = DEFAULT_ACTOR_SEGMENT_TOKENS,
        bootstrap_text: str = BOOTSTRAP_TEXT,
        stop_file: str | os.PathLike[str] | None = None,
        total_timeout: float | None = None,
        idle_timeout: float | None = None,
        stop_event: threading.Event | None = None,
        cancel_event: threading.Event | None = None,
    ) -> DawnResidentSession:
        instance_id = _validate_instance_id(instance_id)
        if max_events is not None:
            max_events = _validate_positive_int(max_events, label="max_events")
        actor_segment_tokens = _validate_positive_int(
            actor_segment_tokens, label="actor_segment_tokens"
        )
        if type(bootstrap_text) is not str or not bootstrap_text.strip():
            raise DawnResidentValidationError("bootstrap_text must be nonempty")
        if len(bootstrap_text) > 512:
            raise DawnResidentValidationError("bootstrap_text is too long")
        selected_total = (
            self.default_total_timeout if total_timeout is None else total_timeout
        )
        selected_total = _validate_timeout(
            selected_total, label="total_timeout", allow_none=True
        )
        selected_idle = (
            self.default_idle_timeout if idle_timeout is None else idle_timeout
        )
        selected_idle = _validate_timeout(selected_idle, label="idle_timeout")
        assert selected_idle is not None

        selected_dawn_root = (
            self.dawn_root if self.dawn_root is not None else _default_dawn_root()
        )
        selected_python = (
            self.python_executable
            if self.python_executable is not None
            else _default_dawn_python(selected_dawn_root)
        )
        resolved_dawn, resolved_python = _require_dawn_installation(
            selected_dawn_root, selected_python
        )
        resolved_workspace = validate_resident_workspace(
            workspace,
            resolved_dawn,
            workspace_root=self.workspace_root,
            create=True,
        )
        _validate_child_workspace_entries(resolved_workspace)
        resolved_stop_file = (
            _validate_contained_file(
                resolved_workspace / STOP_FILENAME,
                resolved_workspace,
                label="stop_file",
            )
            if stop_file is None
            else _validate_contained_file(stop_file, resolved_workspace, label="stop_file")
        )

        plan = _ChildLaunchPlan(
            dawn_root=resolved_dawn,
            python_executable=resolved_python,
            workspace=resolved_workspace,
            instance_id=instance_id,
            max_events=max_events,
            actor_segment_tokens=actor_segment_tokens,
            bootstrap_text=bootstrap_text,
            stop_file=resolved_stop_file,
        )
        command = self._build_child_command(plan)
        environment = os.environ.copy()
        environment.update(
            {
                "CUDA_VISIBLE_DEVICES": "",
                "OMP_NUM_THREADS": "1",
                "MKL_NUM_THREADS": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONUNBUFFERED": "1",
            }
        )
        popen_kwargs: dict[str, Any] = {
            "cwd": str(resolved_workspace),
            "env": environment,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "strict",
            "bufsize": 1,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        try:
            process = subprocess.Popen(command, **popen_kwargs)
        except OSError as exc:
            raise DawnResidentProcessError(
                f"failed to start Dawn resident child: {exc}"
            ) from exc

        session = DawnResidentSession(
            self,
            process,
            plan,
            workspace=resolved_workspace,
            stop_file=resolved_stop_file,
            total_timeout=selected_total,
            idle_timeout=selected_idle,
            stop_event=stop_event,
            cancel_event=cancel_event,
        )
        with self._active_lock:
            if self._active_session is not None and not self._active_session.finished:
                session._terminate_and_reap()
                session._finalize("terminated")
                raise DawnResidentError(
                    "this supervisor already has an active resident session"
                )
            self._active_session = session
        return session

    def iter_events(self, workspace: str | os.PathLike[str], **kwargs: Any) -> DawnResidentSession:
        """Return a live iterator/context manager without running callbacks."""

        return self.start(workspace, **kwargs)

    def run(
        self,
        workspace: str | os.PathLike[str],
        *,
        on_step: Callable[[dict[str, Any]], None] | None = None,
        on_batch: Callable[[list[dict[str, Any]]], None] | None = None,
        batch_size: int = 1,
        **start_kwargs: Any,
    ) -> DawnResidentResult:
        if on_step is not None and not callable(on_step):
            raise DawnResidentValidationError("on_step must be callable")
        if on_batch is not None and not callable(on_batch):
            raise DawnResidentValidationError("on_batch must be callable")
        batch_size = _validate_positive_int(batch_size, label="batch_size")
        pending_batch: list[dict[str, Any]] = []
        with self.start(workspace, **start_kwargs) as session:
            for event in session:
                if event["type"] != "step":
                    continue
                if on_step is not None:
                    on_step(event)
                if on_batch is not None:
                    pending_batch.append(event)
                    if len(pending_batch) >= batch_size:
                        on_batch(list(pending_batch))
                        pending_batch.clear()
            if on_batch is not None and pending_batch:
                on_batch(list(pending_batch))
                pending_batch.clear()
            if session.result is None:
                raise DawnResidentError("resident session ended without a result")
            return session.result

    def terminate(self) -> bool:
        """Terminate the currently active child, if any."""

        with self._active_lock:
            session = self._active_session
        if session is None or session.finished:
            return False
        session.terminate()
        return True

    def _clear_session(self, session: DawnResidentSession) -> None:
        with self._active_lock:
            if self._active_session is session:
                self._active_session = None


if __name__ == "__main__":
    raise SystemExit(_main())
