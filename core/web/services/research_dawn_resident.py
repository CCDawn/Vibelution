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
import bisect
import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import stat
import struct
import subprocess
import sys
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self

PROTOCOL_SCHEMA = "vibelution-dawn-resident-protocol-v1"

MAX_PROTOCOL_LINE_BYTES = 16 * 1024
MAX_JOURNAL_LINE_BYTES = 4 * 1024
MAX_ERROR_DETAIL = 2000
MAX_STDERR_BYTES = 8192
MAX_STDOUT_QUEUE = 64
MAX_RETAINED_EVENTS = 256
MAX_JOURNAL_PAGE_SIZE = 1000
MAX_CALLBACK_BATCH_SIZE = 1024
READER_JOIN_TIMEOUT = 2.0
TERMINATE_GRACE_SECONDS = 1.5
KILL_GRACE_SECONDS = 5.0

JOURNAL_FILENAME = "resident-journal.jsonl"
JOURNAL_INDEX_FILENAME = "resident-journal.idx"
JOURNAL_LOCK_FILENAME = ".resident-journal.lock"
SUPERVISOR_LOCK_FILENAME = ".resident-supervisor.lock"
STOP_FILENAME = "resident.stop"
OWNER_FILENAME = ".resident-owner.json"
APPLIED_FILENAME = "resident-applied.json"
APPLIED_LOCK_FILENAME = ".resident-applied.lock"
OWNER_SCHEMA = "vibelution-dawn-resident-workspace-v1"
APPLIED_SCHEMA = "vibelution-dawn-resident-applied-v1"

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
_SNAPSHOT_RE = re.compile(r"[0-9]{8}-[0-9a-f]{32}\.pt\Z")
_VIEW_RE = re.compile(r"[0-9a-f]{64}\.json\Z")
_GENERATION_RE = re.compile(r"[0-9a-f]{64}\.pt\Z")
_PENDING_GENERATION_RE = re.compile(r"\.pending-generation-[0-9a-f]{32}\.pt\Z")
_SESSION_OPERATION_RE = re.compile(r"local-harness/[0-9a-f]{64}\Z")
JOURNAL_INDEX_MAGIC = b"VDRJIDX1"
JOURNAL_INDEX_HEADER = struct.Struct("<8sQ")
_INDEX_ENTRY = struct.Struct("<QI")
_JOURNAL_INDEX_TEMP_RE = re.compile(
    r"\.resident-journal-index-[0-9a-f]{32}\.tmp\Z"
)
_JOURNAL_FIELDS = frozenset(
    {
        "local_sequence",
        "event_id",
        "kind",
        "session_revision",
        "neural_head_revision",
        "applied_step_revision",
        "previous_neural_head_revision",
        "recovery_step",
        "neural_advanced",
        "session_operation",
        "dawn_receipt_sha256",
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
_AUTHORIZED_JOURNAL_LOCKS: dict[int, tuple[object, Any]] = {}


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


class DawnResidentReapError(DawnResidentError):
    """Raised when a process or its readers cannot yet be fully reclaimed."""

    def __init__(
        self,
        message: str,
        *,
        pid: int | None = None,
        reaped: bool = False,
        finalized: bool = False,
    ) -> None:
        super().__init__(message)
        self.pid = pid
        self.reaped = reaped
        self.finalized = finalized


@dataclass(frozen=True, slots=True)
class JournalScan:
    """Recovered journal prefix and bytes truncated from an incomplete tail."""

    count: int
    last_record: dict[str, Any] | None
    last_valid_offset: int
    truncated_bytes: int


@dataclass(frozen=True, slots=True)
class ResidentJournalPage:
    """One bounded, read-only page of complete fsynced journal records."""

    journal_path: str
    after_sequence: int
    records: tuple[dict[str, Any], ...]
    next_after_sequence: int
    has_more: bool
    total_records: int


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
    applied_step_revision: int = 0
    recovery_step_count: int = 0
    events_truncated: bool = False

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
            "applied_step_revision": self.applied_step_revision,
            "session_revision": self.session_revision,
            "neural_state_sha256": self.neural_state_sha256,
            "stderr_tail": self.stderr_tail,
            "elapsed_ms": self.elapsed_ms,
            "recovery_step_count": self.recovery_step_count,
            "events_truncated": self.events_truncated,
        }


def _json_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return value


def _reject_json_constant(value: str) -> Any:
    raise ValueError(f"non-finite JSON constant: {value}")


class _DuplicateJSONKeyError(ValueError):
    """Raised when a JSON object repeats a member name."""


def _strict_object_pairs(pairs: Sequence[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateJSONKeyError(f"duplicate JSON object key: {key}")
        result[key] = value
    return result


def _strict_json_loads(raw: str | bytes) -> Any:
    text = raw.decode("utf-8", errors="strict") if isinstance(raw, bytes) else raw
    return json.loads(
        text,
        parse_constant=_reject_json_constant,
        object_pairs_hook=_strict_object_pairs,
    )


def _utc_timestamp() -> str:
    return (
        datetime.now(UTC)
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


_WINDOWS_REPARSE_ATTRIBUTE = 0x0400


def _normalized_path_text(path: Path) -> str:
    value = os.path.abspath(str(path))
    if os.name == "nt":
        return os.path.normcase(value)
    return value


def _is_junction(path: Path) -> bool:
    checker = getattr(path, "is_junction", None)
    return bool(checker is not None and checker())


def _is_reparse_point(path: Path) -> bool:
    """Reject links, junctions, and every Windows reparse-point tag."""

    try:
        info = os.lstat(path)
    except OSError:
        return path.is_symlink() or _is_junction(path)
    if stat.S_ISLNK(info.st_mode):
        return True
    if getattr(info, "st_file_attributes", 0) & _WINDOWS_REPARSE_ATTRIBUTE:
        return True
    if getattr(info, "st_reparse_tag", 0) not in (0, None):
        return True
    return _is_junction(path)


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


def _path_identity(path: str | os.PathLike[str]) -> tuple[int, int]:
    candidate = Path(path)
    try:
        info = os.lstat(candidate)
    except OSError as exc:
        raise DawnResidentValidationError(
            f"workspace path identity is unavailable: {candidate}"
        ) from exc
    if _is_reparse_point(candidate):
        raise DawnResidentValidationError(
            f"workspace path must not be a symlink or reparse point: {candidate}"
        )
    return int(info.st_dev), int(info.st_ino)


def _windows_final_path(handle: int) -> str:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_final = kernel32.GetFinalPathNameByHandleW
    get_final.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
    get_final.restype = wintypes.DWORD
    size = 1024
    while size <= 32768:
        buffer = ctypes.create_unicode_buffer(size)
        written = get_final(handle, buffer, size, 0)
        if written == 0:
            raise ctypes.WinError(ctypes.get_last_error())
        if written < size:
            value = buffer.value
            if value.startswith("\\\\?\\UNC\\"):
                value = "\\\\" + value[8:]
            elif value.startswith("\\\\?\\"):
                value = value[4:]
            return value
        size = int(written) + 1
    raise OSError("Windows final path exceeds supported length")


def _windows_handle_identity(
    handle: int, *, require_single_link: bool = False
) -> tuple[int, int]:
    import ctypes
    from ctypes import wintypes

    class ByHandleFileInformation(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", wintypes.FILETIME),
            ("ftLastAccessTime", wintypes.FILETIME),
            ("ftLastWriteTime", wintypes.FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_info = kernel32.GetFileInformationByHandle
    get_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(ByHandleFileInformation)]
    get_info.restype = wintypes.BOOL
    info = ByHandleFileInformation()
    if not get_info(handle, ctypes.byref(info)):
        raise ctypes.WinError(ctypes.get_last_error())
    if info.dwFileAttributes & _WINDOWS_REPARSE_ATTRIBUTE:
        raise DawnResidentValidationError("path must not be a Windows reparse point")
    if require_single_link and int(info.nNumberOfLinks) != 1:
        raise DawnResidentValidationError(
            "regular file must not have additional hard links"
        )
    file_index = (int(info.nFileIndexHigh) << 32) | int(info.nFileIndexLow)
    return int(info.dwVolumeSerialNumber), file_index


def _open_nofollow_fd(
    path: str | os.PathLike[str],
    *,
    read: bool = False,
    write: bool = False,
    create: bool = False,
    exclusive: bool = False,
    expected_parent: Path | None = None,
    write_dac: bool = False,
) -> int:
    """Open a regular file and verify the opened object's identity.

    On Windows the handle is opened with FILE_FLAG_OPEN_REPARSE_POINT and any
    reparse attribute on the returned object is rejected.  The opened identity
    is then compared with the directory entry instead of trusting a prior
    path-only check.
    """

    candidate = Path(path)
    if any(part == ".." for part in candidate.parts):
        raise DawnResidentValidationError("file path must not contain traversal")
    _reject_reparse_components(candidate, label="file")
    if expected_parent is not None:
        parent_texts = {_normalized_path_text(candidate.parent)}
        expected_texts = {_normalized_path_text(expected_parent)}
        try:
            parent_texts.add(
                _normalized_path_text(candidate.parent.resolve(strict=False))
            )
        except OSError:
            pass
        try:
            expected_texts.add(
                _normalized_path_text(expected_parent.resolve(strict=False))
            )
        except OSError:
            pass
        if parent_texts.isdisjoint(expected_texts):
            raise DawnResidentValidationError("file path escapes its owner directory")

    if os.name != "nt":
        flags = os.O_RDWR if write else os.O_RDONLY
        if create:
            flags |= os.O_CREAT
        if exclusive:
            flags |= os.O_EXCL
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        try:
            fd = os.open(candidate, flags, 0o600)
        except OSError as exc:
            raise DawnResidentValidationError(
                f"file cannot be opened safely: {candidate}"
            ) from exc
        try:
            opened = os.fstat(fd)
            if not stat.S_ISREG(opened.st_mode):
                raise DawnResidentValidationError("file must be a regular file")
            entry = os.lstat(candidate)
            if not os.path.samestat(opened, entry) or _is_reparse_point(candidate):
                raise DawnResidentValidationError(
                    "file identity changed while it was opened"
                )
        except BaseException:
            os.close(fd)
            raise
        return fd

    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    create_file = kernel32.CreateFileW
    create_file.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    create_file.restype = wintypes.HANDLE
    desired = 0
    if read or not write:
        desired |= 0x80000000
    if write:
        desired |= 0x40000000
    if write_dac:
        desired |= 0x00040000
    disposition = 1 if (create and exclusive) else (4 if create else 3)
    handle = create_file(
        str(candidate),
        desired,
        0x00000007,
        None,
        disposition,
        0x80 | 0x00200000,
        None,
    )
    invalid = ctypes.c_void_p(-1).value
    if handle in (None, invalid):
        raise DawnResidentValidationError(
            f"file cannot be opened safely: {candidate}"
        )
    try:
        _windows_handle_identity(int(handle), require_single_link=True)
        actual = Path(_windows_final_path(int(handle)))
        actual_text = _normalized_path_text(actual)
        candidate_text = _normalized_path_text(candidate)
        try:
            resolved_candidate_text = _normalized_path_text(
                candidate.resolve(strict=False)
            )
        except OSError:
            resolved_candidate_text = candidate_text
        if actual_text not in (candidate_text, resolved_candidate_text):
            raise DawnResidentValidationError(
                "opened file path differs from its requested location"
            )
        if expected_parent is not None:
            parent_texts = {_normalized_path_text(expected_parent)}
            try:
                parent_texts.add(
                    _normalized_path_text(expected_parent.resolve(strict=False))
                )
            except OSError:
                pass
            if _normalized_path_text(actual.parent) not in parent_texts:
                raise DawnResidentValidationError(
                    "opened file escaped its owner directory"
                )
        mode = (os.O_RDWR if write else os.O_RDONLY) | getattr(os, "O_BINARY", 0)
        fd = msvcrt.open_osfhandle(int(handle), mode)
    except BaseException:
        kernel32.CloseHandle(int(handle))
        raise
    try:
        opened = os.fstat(fd)
        entry = os.lstat(candidate)
        if not stat.S_ISREG(opened.st_mode):
            raise DawnResidentValidationError("file must be a regular file")
        if int(opened.st_nlink) != 1:
            raise DawnResidentValidationError(
                "regular file must not have additional hard links"
            )
        if not os.path.samestat(opened, entry) or _is_reparse_point(candidate):
            raise DawnResidentValidationError(
                "file identity changed while it was opened"
            )
    except BaseException:
        os.close(fd)
        raise
    return fd


class _PinnedDirectory:
    """Hold a directory handle and its identity for an owner lifetime."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._handle: int | None = None
        self._fd: int | None = None
        self.identity: tuple[int, int] | None = None

    def open(self) -> tuple[int, int]:
        _reject_reparse_components(self.path, label="workspace")
        if self.path.exists() and _is_reparse_point(self.path):
            raise DawnResidentValidationError(
                "workspace must not be a symlink or reparse point"
            )
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            create_file = kernel32.CreateFileW
            create_file.argtypes = [
                wintypes.LPCWSTR,
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.LPVOID,
                wintypes.DWORD,
                wintypes.DWORD,
                wintypes.HANDLE,
            ]
            create_file.restype = wintypes.HANDLE
            handle = create_file(
                str(self.path),
                0x80 | 0x00020000 | 0x00040000,
                0x00000003,
                None,
                3,
                0x02000000 | 0x00200000,
                None,
            )
            invalid = ctypes.c_void_p(-1).value
            if handle in (None, invalid):
                raise DawnResidentValidationError(
                    f"workspace directory cannot be pinned: {self.path}"
                )
            try:
                _, handle_index = _windows_handle_identity(int(handle))
                final_path = Path(_windows_final_path(int(handle)))
                if _normalized_path_text(final_path) != _normalized_path_text(
                    self.path
                ):
                    raise DawnResidentValidationError(
                        "workspace changed identity while it was pinned"
                    )
                info = os.lstat(self.path)
                if not stat.S_ISDIR(info.st_mode) or _is_reparse_point(self.path):
                    raise DawnResidentValidationError(
                        "workspace must be a regular directory"
                    )
                if int(info.st_ino) != handle_index:
                    raise DawnResidentValidationError(
                        "workspace directory identity changed"
                    )
                self.identity = (int(info.st_dev), int(info.st_ino))
                self._handle = int(handle)
            except BaseException:
                kernel32.CloseHandle(int(handle))
                raise
            return self.identity

        flags = os.O_RDONLY
        if hasattr(os, "O_DIRECTORY"):
            flags |= os.O_DIRECTORY
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        if hasattr(os, "O_CLOEXEC"):
            flags |= os.O_CLOEXEC
        fd = os.open(self.path, flags)
        try:
            opened = os.fstat(fd)
            entry = os.lstat(self.path)
            if not stat.S_ISDIR(opened.st_mode) or not os.path.samestat(opened, entry):
                raise DawnResidentValidationError(
                    "workspace directory identity changed"
                )
            self._fd = fd
            self.identity = (int(opened.st_dev), int(opened.st_ino))
            return self.identity
        except BaseException:
            os.close(fd)
            raise

    def verify(self) -> None:
        if self.identity is None:
            raise DawnResidentValidationError("workspace directory is not pinned")
        if _is_reparse_point(self.path) or _path_identity(self.path) != self.identity:
            raise DawnResidentValidationError("workspace directory identity changed")

    def native_handle(self) -> int:
        if os.name != "nt" or self._handle is None:
            raise DawnResidentValidationError(
                "workspace directory does not expose a pinned Windows handle"
            )
        return int(self._handle)

    def close(self) -> None:
        handle = self._handle
        fd = self._fd
        self._handle = None
        self._fd = None
        if handle is not None:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle(handle)
        if fd is not None:
            os.close(fd)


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
    stop_file: str | os.PathLike[str] | None = None,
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
    allowed_stop_name: str | None = None
    if stop_file is not None:
        raw_stop = Path(stop_file).expanduser()
        if not any(part == ".." for part in raw_stop.parts):
            try:
                candidate_stop = raw_stop.resolve(strict=False)
            except OSError:
                candidate_stop = raw_stop.absolute()
            if candidate_stop.parent == resolved:
                allowed_stop_name = candidate_stop.name
    if create:
        try:
            resolved.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise DawnResidentValidationError(
                f"workspace is not usable: {resolved}"
            ) from exc
        resolved = raw_workspace.resolve(strict=True)
        if (
            _is_reparse_point(resolved)
            or not resolved.is_dir()
            or not _is_within(resolved, root_path or resolved.parent)
        ):
            raise DawnResidentValidationError(
                "workspace must not be a symlink or junction"
            )
        _precheck_workspace_trust(resolved, allowed_stop_name=allowed_stop_name)
    return resolved


_APPLIED_TEMP_RE = re.compile(r"\.resident-applied\.[0-9a-f]{32}\.tmp\Z")
_SOURCE_PENDING_RE = re.compile(r"\.pending-[0-9a-f]{32}\Z")
_SNAPSHOT_TEMP_RE = re.compile(
    r"\.source-agent-checkpoint-[A-Za-z0-9_-]{6,32}\.tmp\Z"
)
_SESSION_FILES = frozenset(
    {
        ".source-session.lock",
        "harness.sqlite3",
        "harness.sqlite3-wal",
        "harness.sqlite3-shm",
        "harness.sqlite3-journal",
        "session.sqlite3",
        "session.sqlite3-wal",
        "session.sqlite3-shm",
        "session.sqlite3-journal",
    }
)
_ARCHIVE_FILES = frozenset(
    {
        "source-archive.sqlite3",
        "source-archive.sqlite3-wal",
        "source-archive.sqlite3-shm",
        "source-archive.sqlite3-journal",
    }
)
_TOP_FILES = frozenset(
    {
        OWNER_FILENAME,
        JOURNAL_FILENAME,
        JOURNAL_INDEX_FILENAME,
        JOURNAL_LOCK_FILENAME,
        SUPERVISOR_LOCK_FILENAME,
        STOP_FILENAME,
        APPLIED_FILENAME,
        APPLIED_LOCK_FILENAME,
    }
)


def _check_regular_entry(path: Path, *, want_dir: bool) -> None:
    if _is_reparse_point(path):
        raise DawnResidentValidationError(
            f"workspace entry must not be a symlink or reparse point: {path}"
        )
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise DawnResidentValidationError(
            f"workspace entry cannot be inspected: {path}"
        ) from exc
    if want_dir and not stat.S_ISDIR(info.st_mode):
        raise DawnResidentValidationError(f"workspace entry is not a directory: {path}")
    if not want_dir and not stat.S_ISREG(info.st_mode):
        raise DawnResidentValidationError(f"workspace entry is not a regular file: {path}")
    if not want_dir and int(info.st_nlink) != 1:
        raise DawnResidentValidationError(
            f"workspace file must not have additional hard links: {path}"
        )


def _validate_generation_directory(
    generations: Path, *, allow_publication_pairs: bool
) -> list[tuple[Path, Path]]:
    """Validate Dawn generation files and recognize only its crash-publish pair.

    ``GenerationCheckpointStore`` publishes a new immutable generation with
    ``os.link(pending, final)`` followed by unlinking ``pending``.  A crash in
    that narrow interval leaves exactly those two names sharing one inode with
    ``st_nlink == 2``.  Every other multiply-linked generation file is rejected.
    """

    hardlinked: dict[tuple[int, int], list[tuple[Path, str]]] = {}
    with os.scandir(generations) as entries:
        for entry in entries:
            name = entry.name
            if (
                _GENERATION_RE.fullmatch(name) is None
                and _PENDING_GENERATION_RE.fullmatch(name) is None
            ):
                raise DawnResidentValidationError(
                    f"generations contains an unowned entry: {name}"
                )
            path = Path(entry.path)
            if _is_reparse_point(path):
                raise DawnResidentValidationError(
                    f"workspace entry must not be a symlink or reparse point: {path}"
                )
            try:
                info = os.lstat(path)
            except OSError as exc:
                raise DawnResidentValidationError(
                    f"workspace entry cannot be inspected: {path}"
                ) from exc
            if not stat.S_ISREG(info.st_mode):
                raise DawnResidentValidationError(
                    f"workspace entry is not a regular file: {path}"
                )
            links = int(info.st_nlink)
            if links == 1:
                continue
            if links != 2:
                raise DawnResidentValidationError(
                    f"workspace file must not have additional hard links: {path}"
                )
            if not allow_publication_pairs:
                raise DawnResidentValidationError(
                    f"workspace file must not have additional hard links: {path}"
                )
            identity = (int(info.st_dev), int(info.st_ino))
            hardlinked.setdefault(identity, []).append((path, name))
    pairs: list[tuple[Path, Path]] = []
    for group in hardlinked.values():
        if len(group) != 2:
            raise DawnResidentValidationError(
                "generation publication hard link is not a two-name pair"
            )
        pending = [path for path, name in group if _PENDING_GENERATION_RE.fullmatch(name)]
        final = [path for path, name in group if _GENERATION_RE.fullmatch(name)]
        if len(pending) != 1 or len(final) != 1:
            raise DawnResidentValidationError(
                "generation publication hard link has non-paired names"
            )
        try:
            same = os.path.samefile(pending[0], final[0])
        except OSError as exc:
            raise DawnResidentValidationError(
                "generation publication hard link cannot be inspected"
            ) from exc
        if not same:
            raise DawnResidentValidationError(
                "generation publication hard link names different objects"
            )
        pairs.append((pending[0], final[0]))
    if len(pairs) > 1:
        raise DawnResidentValidationError(
            "workspace contains more than one generation publication pair"
        )
    return pairs


def _workspace_owner_payload(workspace: Path, identity: tuple[int, int]) -> dict[str, Any]:
    return {
        "schema": OWNER_SCHEMA,
        "workspace": _normalized_path_text(workspace),
        "device": str(identity[0]),
        "file_id": str(identity[1]),
        "created_at": _utc_timestamp(),
    }


_WINDOWS_EXCLUSIVE_WORKSPACE_SDDL = (
    "D:P(A;OICI;FA;;;OW)(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)"
)


def _normalize_windows_workspace_dacl_sddl(value: str) -> str:
    # SetSecurityInfo marks explicit ACEs auto-inherited (D:PAI) while the DACL
    # remains protected.  Both forms express the same protected explicit DACL.
    if value.startswith("D:PAI("):
        return "D:P(" + value[6:]
    return value


def _windows_workspace_dacl_sddl(workspace: Path) -> str:
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_info = advapi32.GetNamedSecurityInfoW
    get_info.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    get_info.restype = wintypes.DWORD
    convert = advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW
    convert.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(wintypes.ULONG),
    ]
    convert.restype = wintypes.BOOL
    local_free = kernel32.LocalFree
    local_free.argtypes = [ctypes.c_void_p]
    local_free.restype = ctypes.c_void_p
    dacl = ctypes.c_void_p()
    descriptor = ctypes.c_void_p()
    error = get_info(
        str(workspace),
        1,
        0x00000004,
        None,
        None,
        ctypes.byref(dacl),
        None,
        ctypes.byref(descriptor),
    )
    if error:
        raise DawnResidentValidationError(
            "workspace DACL cannot be inspected: " + ctypes.FormatError(error).strip()
        )
    text = wintypes.LPWSTR()
    length = wintypes.ULONG()
    try:
        if not convert(
            descriptor,
            1,
            0x00000004,
            ctypes.byref(text),
            ctypes.byref(length),
        ):
            raise DawnResidentValidationError(
                "workspace DACL cannot be converted to SDDL"
            )
        try:
            return _normalize_windows_workspace_dacl_sddl(str(text.value))
        finally:
            local_free(ctypes.cast(text, ctypes.c_void_p))
    finally:
        if descriptor.value:
            local_free(descriptor)


def _set_windows_exclusive_workspace_acl(workspace: Path) -> None:
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    convert = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.ULONG),
    ]
    convert.restype = wintypes.BOOL
    set_security = advapi32.SetFileSecurityW
    set_security.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
    set_security.restype = wintypes.BOOL
    local_free = kernel32.LocalFree
    local_free.argtypes = [ctypes.c_void_p]
    local_free.restype = ctypes.c_void_p
    descriptor = ctypes.c_void_p()
    length = wintypes.ULONG()
    if not convert(
        _WINDOWS_EXCLUSIVE_WORKSPACE_SDDL,
        1,
        ctypes.byref(descriptor),
        ctypes.byref(length),
    ):
        raise DawnResidentValidationError(
            "exclusive workspace DACL cannot be constructed"
        )
    try:
        if not set_security(
            str(workspace),
            0x00000004 | 0x10000000,
            descriptor,
        ):
            raise DawnResidentValidationError(
                "workspace exclusive DACL cannot be applied: "
                + ctypes.FormatError(ctypes.get_last_error()).strip()
            )
    finally:
        local_free(descriptor)


def _windows_handle_dacl_sddl(handle: int) -> str:
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    get_info = advapi32.GetSecurityInfo
    get_info.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    get_info.restype = wintypes.DWORD
    convert = advapi32.ConvertSecurityDescriptorToStringSecurityDescriptorW
    convert.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(wintypes.ULONG),
    ]
    convert.restype = wintypes.BOOL
    local_free = kernel32.LocalFree
    local_free.argtypes = [ctypes.c_void_p]
    local_free.restype = ctypes.c_void_p
    dacl = ctypes.c_void_p()
    descriptor = ctypes.c_void_p()
    error = get_info(
        handle,
        1,
        0x00000004,
        None,
        None,
        ctypes.byref(dacl),
        None,
        ctypes.byref(descriptor),
    )
    if error:
        raise DawnResidentValidationError(
            "workspace DACL cannot be inspected through its pinned handle: "
            + ctypes.FormatError(error).strip()
        )
    text = wintypes.LPWSTR()
    length = wintypes.ULONG()
    try:
        if not convert(
            descriptor,
            1,
            0x00000004,
            ctypes.byref(text),
            ctypes.byref(length),
        ):
            raise DawnResidentValidationError(
                "pinned workspace DACL cannot be converted to SDDL"
            )
        try:
            return _normalize_windows_workspace_dacl_sddl(str(text.value))
        finally:
            local_free(ctypes.cast(text, ctypes.c_void_p))
    finally:
        if descriptor.value:
            local_free(descriptor)


def _set_windows_exclusive_acl_on_handle(handle: int) -> None:
    import ctypes
    from ctypes import wintypes

    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ntdll = ctypes.WinDLL("ntdll", use_last_error=True)
    convert = advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.ULONG),
    ]
    convert.restype = wintypes.BOOL
    set_security = ntdll.NtSetSecurityObject
    set_security.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    set_security.restype = ctypes.c_long
    status_to_error = ntdll.RtlNtStatusToDosError
    status_to_error.argtypes = [ctypes.c_long]
    status_to_error.restype = wintypes.ULONG
    local_free = kernel32.LocalFree
    local_free.argtypes = [ctypes.c_void_p]
    local_free.restype = ctypes.c_void_p
    descriptor = ctypes.c_void_p()
    length = wintypes.ULONG()
    if not convert(
        _WINDOWS_EXCLUSIVE_WORKSPACE_SDDL,
        1,
        ctypes.byref(descriptor),
        ctypes.byref(length),
    ):
        raise DawnResidentValidationError(
            "exclusive workspace DACL cannot be constructed"
        )
    try:
        # SetSecurityInfo automatically propagates inheritable ACEs to every
        # existing child.  NtSetSecurityObject is the documented handle-only
        # operation and changes just the object pinned by this verified handle.
        status = set_security(
            handle,
            0x00000004 | 0x80000000,
            descriptor,
        )
        if status < 0:
            error = int(status_to_error(status))
            raise DawnResidentValidationError(
                "workspace exclusive DACL cannot be applied through its pinned handle: "
                + ctypes.FormatError(error).strip()
            )
    finally:
        local_free(descriptor)


def _ensure_windows_exclusive_workspace_acl(
    workspace: Path,
    *,
    newly_owned: bool,
    lock: DawnResidentWorkspaceLock | None,
    prevalidated_entries: Sequence[Path] = (),
) -> None:
    if os.name != "nt":
        return
    if lock is None or lock._pinned is None or not lock.held:
        raise DawnResidentValidationError(
            "Windows workspace ACL handling requires the pinned workspace lock"
        )
    pinned = lock._pinned
    pinned.verify()
    directory_handle = pinned.native_handle()
    if newly_owned:
        import msvcrt

        opened: list[int] = []
        snapshots: dict[str, tuple[int, int]] = {}
        try:
            for path in prevalidated_entries:
                entry_info = os.lstat(path)
                fd = _open_nofollow_fd(
                    path,
                    read=True,
                    expected_parent=workspace,
                    write_dac=True,
                )
                opened_info = os.fstat(fd)
                if (
                    not os.path.samestat(entry_info, opened_info)
                    or int(opened_info.st_nlink) != 1
                ):
                    os.close(fd)
                    raise DawnResidentValidationError(
                        "workspace entry identity changed before ACL application"
                    )
                opened.append(fd)
                snapshots[path.name] = (int(opened_info.st_dev), int(opened_info.st_ino))
            _set_windows_exclusive_acl_on_handle(directory_handle)
            with os.scandir(workspace) as entries:
                observed_names = {entry.name for entry in entries}
            if observed_names != set(snapshots):
                raise DawnResidentValidationError(
                    "workspace entries changed while its ACL was applied"
                )
            for path in prevalidated_entries:
                info = os.lstat(path)
                if (int(info.st_dev), int(info.st_ino)) != snapshots[path.name]:
                    raise DawnResidentValidationError(
                        "workspace entry identity changed while its ACL was applied"
                    )
            for fd in opened:
                os_handle = msvcrt.get_osfhandle(fd)
                if os_handle < 0:
                    raise DawnResidentValidationError(
                        "workspace entry handle is unavailable for ACL application"
                    )
                _set_windows_exclusive_acl_on_handle(int(os_handle))
        finally:
            for fd in opened:
                with contextlib.suppress(OSError):
                    os.close(fd)
    observed = _windows_handle_dacl_sddl(directory_handle)
    if observed != _WINDOWS_EXCLUSIVE_WORKSPACE_SDDL:
        raise DawnResidentValidationError(
            "owned workspace must keep its service-exclusive DACL"
        )


def _read_workspace_owner(workspace: Path) -> dict[str, Any]:
    marker = workspace / OWNER_FILENAME
    fd = _open_nofollow_fd(marker, read=True, expected_parent=workspace)
    try:
        chunks: list[bytes] = []
        remaining = 4097
        while remaining > 0:
            chunk = os.read(fd, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
    finally:
        os.close(fd)
    if not raw or len(raw) > 4096:
        raise DawnResidentValidationError("workspace ownership marker is oversized or empty")
    try:
        payload = _strict_json_loads(raw)
    except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
        raise DawnResidentValidationError(
            "workspace ownership marker is not valid JSON"
        ) from exc
    expected = {"schema", "workspace", "device", "file_id", "created_at"}
    if type(payload) is not dict or set(payload) != expected:
        raise DawnResidentValidationError(
            "workspace ownership marker schema differs"
        )
    identity = _path_identity(workspace)
    if (
        payload["schema"] != OWNER_SCHEMA
        or type(payload["workspace"]) is not str
        or payload["workspace"] != _normalized_path_text(workspace)
        or payload["device"] != str(identity[0])
        or payload["file_id"] != str(identity[1])
        or type(payload["created_at"]) is not str
    ):
        raise DawnResidentValidationError(
            "workspace ownership marker does not match this directory identity"
        )
    return payload


def _validate_workspace_tree(
    workspace: Path,
    *,
    require_marker: bool = True,
    allowed_stop_name: str | None = None,
    allow_generation_publication_pairs: bool = False,
) -> None:
    _check_regular_entry(workspace, want_dir=True)
    marker = workspace / OWNER_FILENAME
    if require_marker or marker.exists():
        _read_workspace_owner(workspace)

    scanned = 0
    with os.scandir(workspace) as entries:
        top_entries = list(entries)
    for entry in top_entries:
        scanned += 1
        if scanned > 200000:
            raise DawnResidentValidationError("workspace contains too many entries")
        path = Path(entry.path)
        if entry.name in ("archive", "session"):
            _check_regular_entry(path, want_dir=True)
            continue
        if (
            entry.name not in _TOP_FILES
            and entry.name != allowed_stop_name
            and _APPLIED_TEMP_RE.fullmatch(entry.name) is None
            and _JOURNAL_INDEX_TEMP_RE.fullmatch(entry.name) is None
        ):
            raise DawnResidentValidationError(
                f"workspace contains an unowned top-level entry: {entry.name}"
            )
        _check_regular_entry(path, want_dir=False)

    archive = workspace / "archive"
    if archive.exists():
        with os.scandir(archive) as entries:
            for entry in entries:
                path = Path(entry.path)
                if entry.name not in _ARCHIVE_FILES:
                    raise DawnResidentValidationError(
                        f"archive contains an unowned entry: {entry.name}"
                    )
                _check_regular_entry(path, want_dir=False)

    session = workspace / "session"
    if session.exists():
        with os.scandir(session) as entries:
            for entry in entries:
                path = Path(entry.path)
                if entry.name in ("snapshots", "views", "generations"):
                    _check_regular_entry(path, want_dir=True)
                    continue
                if entry.name not in _SESSION_FILES:
                    raise DawnResidentValidationError(
                        f"session contains an unowned entry: {entry.name}"
                    )
                _check_regular_entry(path, want_dir=False)
        snapshots = session / "snapshots"
        if snapshots.exists():
            with os.scandir(snapshots) as entries:
                for entry in entries:
                    if (
                        _SNAPSHOT_RE.fullmatch(entry.name) is None
                        and _SNAPSHOT_TEMP_RE.fullmatch(entry.name) is None
                    ):
                        raise DawnResidentValidationError(
                            f"snapshots contains an unowned entry: {entry.name}"
                        )
                    _check_regular_entry(Path(entry.path), want_dir=False)
        views = session / "views"
        if views.exists():
            with os.scandir(views) as entries:
                for entry in entries:
                    if (
                        _VIEW_RE.fullmatch(entry.name) is None
                        and _SOURCE_PENDING_RE.fullmatch(entry.name) is None
                    ):
                        raise DawnResidentValidationError(
                            f"views contains an unowned entry: {entry.name}"
                        )
                    _check_regular_entry(Path(entry.path), want_dir=False)
        generations = session / "generations"
        if generations.exists():
            _validate_generation_directory(
                generations,
                allow_publication_pairs=allow_generation_publication_pairs,
            )


def _dawn_session_has_committed_head(workspace: Path) -> bool:
    """Inspect Dawn's committed head under the exclusive workspace lock."""

    database = workspace / "session" / "session.sqlite3"
    if not database.exists():
        return False
    _check_regular_entry(database, want_dir=False)
    connection: sqlite3.Connection | None = None
    try:
        connection = sqlite3.connect(
            _sqlite_read_write_uri(database),
            uri=True,
        )
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        if "head" not in tables:
            return False
        row = connection.execute(
            "SELECT revision, path, sha256 FROM head WHERE slot=1"
        ).fetchone()
        if row is None:
            return False
        revision, snapshot_path, snapshot_sha256 = row
        if (
            type(revision) is not int
            or revision < 0
            or type(snapshot_path) is not str
            or type(snapshot_sha256) is not str
        ):
            raise DawnResidentValidationError(
                "Dawn session head row is malformed"
            )
        return True
    except sqlite3.Error as exc:
        raise DawnResidentValidationError(
            "Dawn session head cannot be inspected during publication recovery"
        ) from exc
    finally:
        if connection is not None:
            connection.close()


def _sqlite_read_write_uri(database: Path) -> str:
    """Encode a literal filesystem path as a SQLite read-write file URI."""

    return database.absolute().as_uri() + "?mode=rw"


def _reset_uncommitted_initial_dawn_session(workspace: Path) -> None:
    """Reopen Dawn's initial head creation after its first checkpoint crash.

    ``SourceSession`` saves its revision-0 checkpoint before inserting the first
    ``head`` row.  If that first ``os.link`` publish crashes, no committed head
    exists to restore.  Reset only the proven-uncommitted session database when
    no snapshot was written, leaving the validated final generation bundle and
    empty archive for Dawn to reuse.
    """

    session_root = workspace / "session"
    for directory_name in ("snapshots", "views"):
        directory = session_root / directory_name
        if directory.exists():
            _check_regular_entry(directory, want_dir=True)
            with os.scandir(directory) as entries:
                if any(True for _ in entries):
                    raise DawnResidentValidationError(
                        "uncommitted Dawn session has unexpected snapshot/view files"
                    )
    for name in (
        "session.sqlite3",
        "session.sqlite3-wal",
        "session.sqlite3-shm",
        "session.sqlite3-journal",
    ):
        path = session_root / name
        if path.exists():
            _check_regular_entry(path, want_dir=False)
            os.unlink(path)


def _recover_dawn_generation_publication(
    workspace: Path, lock: DawnResidentWorkspaceLock
) -> int:
    """Finish Dawn's interrupted publish by removing only its staging alias."""

    if not lock.held:
        raise DawnResidentValidationError(
            "generation publication recovery requires the held workspace lock"
        )
    lock.verify_workspace()
    generations = workspace / "session" / "generations"
    if not generations.exists():
        return 0
    _check_regular_entry(generations, want_dir=True)
    pairs = _validate_generation_directory(
        generations, allow_publication_pairs=True
    )
    if not pairs:
        return 0
    if lock.path.name != JOURNAL_LOCK_FILENAME:
        raise DawnResidentValidationError(
            "generation publication recovery requires the journal writer lock"
        )
    pending, final = pairs[0]
    before_pending = os.lstat(pending)
    before_final = os.lstat(final)
    identity = (int(before_pending.st_dev), int(before_pending.st_ino))
    if (
        identity != (int(before_final.st_dev), int(before_final.st_ino))
        or int(before_pending.st_nlink) != 2
        or int(before_final.st_nlink) != 2
    ):
        raise DawnResidentValidationError(
            "generation publication pair changed before recovery"
        )

    # SourceSession creates its database before the initial generation link.
    # Inspect and, only when proven uncommitted, reset the session while the
    # pending alias still exists.  An interruption at any later point then
    # leaves a retryable crash shape instead of an orphaned unusable database.
    if not _dawn_session_has_committed_head(workspace):
        _reset_uncommitted_initial_dawn_session(workspace)
    recheck_pending = os.lstat(pending)
    recheck_final = os.lstat(final)
    if (
        (int(recheck_pending.st_dev), int(recheck_pending.st_ino)) != identity
        or (int(recheck_final.st_dev), int(recheck_final.st_ino)) != identity
        or int(recheck_pending.st_nlink) != 2
        or int(recheck_final.st_nlink) != 2
    ):
        raise DawnResidentValidationError(
            "generation publication pair changed during session recovery"
        )

    os.unlink(pending)
    after_final = os.lstat(final)
    if (
        (int(after_final.st_dev), int(after_final.st_ino)) != identity
        or int(after_final.st_nlink) != 1
    ):
        raise DawnResidentValidationError(
            "generation publication recovery did not leave the final alias alone"
        )
    lock.verify_workspace()
    return 1


def _precheck_workspace_trust(
    workspace: Path, *, allowed_stop_name: str | None = None
) -> None:
    if not workspace.exists():
        return
    _check_regular_entry(workspace, want_dir=True)
    entries = {entry.name for entry in os.scandir(workspace)}
    if OWNER_FILENAME in entries:
        _read_workspace_owner(workspace)
        _validate_workspace_tree(
            workspace,
            require_marker=True,
            allowed_stop_name=allowed_stop_name,
            allow_generation_publication_pairs=True,
        )
        return
    allowed_startup = {JOURNAL_LOCK_FILENAME, SUPERVISOR_LOCK_FILENAME}
    if allowed_stop_name is not None:
        allowed_startup.add(allowed_stop_name)
    unexpected = entries - allowed_startup
    if unexpected:
        raise DawnResidentValidationError(
            "existing workspace has no ownership marker; refusing untrusted tree"
        )


def _ensure_owned_workspace(
    workspace: Path,
    lock: DawnResidentWorkspaceLock | None = None,
    *,
    allowed_stop_name: str | None = None,
) -> dict[str, Any]:
    """Establish or verify service ownership while the workspace lock is held."""

    if lock is not None:
        lock.verify_workspace()
        identity = lock.directory_identity
        assert identity is not None
    else:
        identity = _path_identity(workspace)
    marker = workspace / OWNER_FILENAME
    newly_owned = not marker.exists()
    if newly_owned:
        entries = {entry.name for entry in os.scandir(workspace)}
        allowed_startup = {JOURNAL_LOCK_FILENAME, SUPERVISOR_LOCK_FILENAME}
        if allowed_stop_name is not None:
            allowed_startup.add(allowed_stop_name)
        if entries - allowed_startup:
            raise DawnResidentValidationError(
                "refusing to claim a nonempty unowned workspace"
            )
        prevalidated_entries = [workspace / name for name in sorted(entries)]
        for path in prevalidated_entries:
            _check_regular_entry(path, want_dir=False)
        _ensure_windows_exclusive_workspace_acl(
            workspace,
            newly_owned=True,
            lock=lock,
            prevalidated_entries=prevalidated_entries,
        )
        payload = _workspace_owner_payload(workspace, identity)
        encoded = (
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            + "\n"
        ).encode("utf-8")
        fd = _open_nofollow_fd(
            marker,
            write=True,
            create=True,
            exclusive=True,
            expected_parent=workspace,
        )
        try:
            view = memoryview(encoded)
            while view:
                written = os.write(fd, view)
                if written <= 0:
                    raise OSError("short ownership marker write")
                view = view[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
    else:
        _validate_workspace_tree(
            workspace,
            require_marker=True,
            allowed_stop_name=allowed_stop_name,
            allow_generation_publication_pairs=lock is not None,
        )
        _ensure_windows_exclusive_workspace_acl(
            workspace,
            newly_owned=False,
            lock=lock,
        )
    if lock is not None:
        _recover_dawn_generation_publication(workspace, lock)
    payload = _read_workspace_owner(workspace)
    _validate_workspace_tree(
        workspace,
        require_marker=True,
        allowed_stop_name=allowed_stop_name,
    )
    if lock is not None:
        lock.verify_workspace()
    return payload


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
    """Validate every Dawn-owned directory, database sidecar, and lock path."""

    _check_regular_entry(workspace, want_dir=True)
    for name in ("archive", "session"):
        child = workspace / name
        if child.exists():
            _check_regular_entry(child, want_dir=True)
            if not _is_within(child.resolve(strict=True), workspace):
                raise DawnResidentValidationError(
                    f"workspace {name} directory escapes its root"
                )
    protected = (
        workspace / JOURNAL_FILENAME,
        workspace / JOURNAL_INDEX_FILENAME,
        workspace / JOURNAL_LOCK_FILENAME,
        workspace / STOP_FILENAME,
        workspace / APPLIED_FILENAME,
        workspace / APPLIED_LOCK_FILENAME,
        workspace / "archive" / "source-archive.sqlite3",
        workspace / "archive" / "source-archive.sqlite3-wal",
        workspace / "archive" / "source-archive.sqlite3-shm",
        workspace / "archive" / "source-archive.sqlite3-journal",
        workspace / "session" / ".source-session.lock",
        workspace / "session" / "harness.sqlite3",
        workspace / "session" / "harness.sqlite3-wal",
        workspace / "session" / "harness.sqlite3-shm",
        workspace / "session" / "harness.sqlite3-journal",
        workspace / "session" / "session.sqlite3",
        workspace / "session" / "session.sqlite3-wal",
        workspace / "session" / "session.sqlite3-shm",
        workspace / "session" / "session.sqlite3-journal",
    )
    for path in protected:
        if path.exists() or path.is_symlink():
            _check_regular_entry(path, want_dir=False)
            if not _is_within(path.resolve(strict=True), workspace):
                raise DawnResidentValidationError(
                    f"Dawn-owned file escapes workspace: {path}"
                )


class DawnResidentWorkspaceLock:
    """Process-lifetime exclusive lock so only one child writes a workspace."""

    def __init__(self, path: str | os.PathLike[str]) -> None:
        self.path = Path(path)
        self.workspace = self.path.parent
        self._fd: int | None = None
        self._pinned: _PinnedDirectory | None = None
        self.directory_identity: tuple[int, int] | None = None
        self._lock_key: str | None = None
        self._journal_capability: object | None = None

    @property
    def held(self) -> bool:
        return self._fd is not None

    def verify_workspace(self) -> None:
        if self._pinned is None or self._fd is None:
            raise DawnResidentValidationError("workspace lock is not held")
        self._pinned.verify()
        self.directory_identity = self._pinned.identity

    def __enter__(self) -> Self:
        lock_key = _normalized_path_text(self.path)
        with _LOCKED_PATHS_GUARD:
            if lock_key in _LOCKED_PATHS:
                raise DawnResidentWorkspaceBusy(
                    f"workspace is already owned by another resident: {self.path.parent}"
                )
            _LOCKED_PATHS.add(lock_key)
        self._lock_key = lock_key
        pinned = _PinnedDirectory(self.workspace)
        try:
            self.directory_identity = pinned.open()
            fd = _open_nofollow_fd(
                self.path,
                read=True,
                write=True,
                create=True,
                expected_parent=self.workspace,
            )
            self._fd = fd
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
                os.fsync(fd)
            os.lseek(fd, 0, os.SEEK_SET)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            pinned.verify()
            self._pinned = pinned
            capability = object()
            with _LOCKED_PATHS_GUARD:
                _AUTHORIZED_JOURNAL_LOCKS[id(capability)] = (capability, self)
            self._journal_capability = capability
            return self
        except OSError as exc:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None
            pinned.close()
            with _LOCKED_PATHS_GUARD:
                _LOCKED_PATHS.discard(lock_key)
            raise DawnResidentWorkspaceBusy(
                f"workspace is already owned by another resident: {self.path.parent}"
            ) from exc
        except BaseException:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None
            pinned.close()
            with _LOCKED_PATHS_GUARD:
                _LOCKED_PATHS.discard(lock_key)
            raise

    def __exit__(self, *unused: object) -> None:
        fd = self._fd
        pinned = self._pinned
        self._fd = None
        self._pinned = None
        lock_key = self._lock_key
        capability = self._journal_capability
        self._journal_capability = None
        if capability is not None:
            with _LOCKED_PATHS_GUARD:
                _AUTHORIZED_JOURNAL_LOCKS.pop(id(capability), None)
        if lock_key is not None:
            with _LOCKED_PATHS_GUARD:
                _LOCKED_PATHS.discard(lock_key)
            self._lock_key = None
        if fd is None:
            if pinned is not None:
                pinned.close()
            return
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            os.close(fd)
            if pinned is not None:
                pinned.close()


def _is_sha256_text(value: Any) -> bool:
    return type(value) is str and _SHA256_RE.fullmatch(value) is not None


def _validate_timestamp_text(value: Any, *, label: str = "journal timestamp") -> None:
    if type(value) is not str or len(value) > 64 or not value.endswith("Z"):
        raise ValueError(f"{label} is invalid")
    try:
        datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{label} is not ISO-8601 UTC") from exc


def _validate_journal_record(
    record: Any,
    *,
    expected_sequence: int,
    previous_record: dict[str, Any] | None = None,
) -> None:
    if type(record) is not dict:
        raise ValueError("journal record must be an object")
    if set(record) != _JOURNAL_FIELDS:
        raise ValueError("journal record fields differ from the fixed small schema")
    integer_fields = (
        "local_sequence",
        "applied_step_revision",
        "session_revision",
        "neural_head_revision",
        "previous_neural_head_revision",
        "parameter_epoch",
        "completed_reads",
    )
    for name in integer_fields:
        value = record[name]
        if type(value) is not int or value < 0:
            raise ValueError(f"journal {name} must be a nonnegative integer")
    for name in ("recovery_step", "neural_advanced", "sleep_requested"):
        if type(record[name]) is not bool:
            raise ValueError(f"journal {name} must be boolean")
    sequence = record["local_sequence"]
    if sequence < 1 or sequence != expected_sequence:
        raise ValueError("journal local_sequence is not contiguous")
    if record["applied_step_revision"] != sequence:
        raise ValueError("journal applied_step_revision disagrees with local_sequence")
    neural_head = record["neural_head_revision"]
    if record["session_revision"] != neural_head:
        raise ValueError("journal session_revision must equal neural_head_revision")
    previous_neural_head = record["previous_neural_head_revision"]
    if neural_head < previous_neural_head:
        raise ValueError("journal neural head revision regressed")
    advanced = neural_head > previous_neural_head
    if record["neural_advanced"] != advanced:
        raise ValueError("journal neural_advanced disagrees with revisions")
    if record["recovery_step"] != (not advanced):
        raise ValueError("journal recovery_step disagrees with revisions")
    if previous_record is not None:
        prior_head = previous_record.get("neural_head_revision")
        if type(prior_head) is not int or neural_head < prior_head:
            raise ValueError("journal neural head regressed below the prior record")
        if not record["recovery_step"] and previous_neural_head != prior_head:
            raise ValueError("journal neural head chain is discontinuous")
        if record["recovery_step"] and neural_head == prior_head:
            prior_digest = previous_record.get("neural_state_sha256")
            if prior_digest is not None and record["neural_state_sha256"] != prior_digest:
                raise ValueError(
                    "recovery step changed neural_state_sha256 without advancing "
                    "the neural head"
                )
            prior_epoch = previous_record.get("parameter_epoch")
            if prior_epoch is not None and record["parameter_epoch"] != prior_epoch:
                raise ValueError(
                    "recovery step changed parameter_epoch without advancing the "
                    "neural head"
                )
    else:
        expected_previous = neural_head if record["recovery_step"] else 0
        if previous_neural_head != expected_previous:
            raise ValueError("first journal record has an invalid previous neural head")
    if not _is_sha256_text(record["neural_state_sha256"]):
        raise ValueError("journal neural_state_sha256 is invalid")
    if not _is_sha256_text(record["dawn_receipt_sha256"]):
        raise ValueError("journal dawn_receipt_sha256 is invalid")
    operation = record["session_operation"]
    if (
        type(operation) is not str
        or _SESSION_OPERATION_RE.fullmatch(operation) is None
    ):
        raise ValueError("journal session_operation is invalid")
    if type(record["event_id"]) is not str or not record["event_id"] or len(record["event_id"]) > 512:
        raise ValueError("journal event_id is invalid")
    if record["kind"] not in ("material", "wake"):
        raise ValueError("journal kind is invalid")
    if (
        type(record["result_status"]) is not str
        or not record["result_status"]
        or len(record["result_status"]) > 256
    ):
        raise ValueError("journal result_status is invalid")
    _validate_timestamp_text(record["timestamp"])


def _decode_journal_line(
    line: bytes,
    *,
    line_start: int,
    expected_sequence: int,
    previous_record: dict[str, Any] | None,
    standalone: bool = False,
) -> dict[str, Any]:
    if len(line) > MAX_JOURNAL_LINE_BYTES:
        raise DawnResidentJournalError(
            f"resident journal line exceeds the limit at byte {line_start}"
        )
    if line in (b"\n", b"\r\n"):
        raise DawnResidentJournalError(
            f"resident journal blank line at byte {line_start}"
        )
    try:
        candidate = _strict_json_loads(line[:-1])
    except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
        raise DawnResidentJournalError(
            f"complete resident journal record is invalid JSON at byte {line_start}"
        ) from exc
    try:
        _validate_journal_record(
            candidate,
            expected_sequence=expected_sequence,
            previous_record=(
                {
                    "neural_head_revision": candidate.get(
                        "previous_neural_head_revision"
                    )
                }
                if standalone and type(candidate) is dict
                else previous_record
            ),
        )
    except ValueError as exc:
        raise DawnResidentJournalError(
            f"complete resident journal record is invalid at byte {line_start}: {exc}"
        ) from exc
    return candidate


def _scan_resident_journal(
    path: str | os.PathLike[str],
    *,
    repair_tail: bool = False,
    on_line: Callable[[int, int], None] | None = None,
) -> JournalScan:
    """Scan journal bytes; only the locked recovery path may trim a tail."""

    journal_path = Path(path)
    if not journal_path.exists():
        return JournalScan(0, None, 0, 0)
    if _is_reparse_point(journal_path) or not journal_path.is_file():
        raise DawnResidentValidationError(
            "resident journal must be a regular non-reparse file"
        )
    fd = _open_nofollow_fd(
        journal_path,
        read=True,
        write=repair_tail,
        expected_parent=journal_path.parent,
    )
    try:
        count = 0
        previous_record: dict[str, Any] | None = None
        last_record: dict[str, Any] | None = None
        last_valid_offset = 0
        position = 0
        buffer = bytearray()
        oversized_incomplete_tail = False
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            buffer.extend(chunk)
            if oversized_incomplete_tail:
                if b"\n" in buffer:
                    raise DawnResidentJournalError(
                        "resident journal line exceeds the limit at byte "
                        f"{last_valid_offset}"
                    )
                buffer.clear()
                continue
            while True:
                newline_index = buffer.find(b"\n")
                if newline_index < 0:
                    break
                line = bytes(buffer[: newline_index + 1])
                del buffer[: newline_index + 1]
                candidate = _decode_journal_line(
                    line,
                    line_start=position,
                    expected_sequence=count + 1,
                    previous_record=previous_record,
                )
                line_start = position
                position += len(line)
                count += 1
                previous_record = candidate
                last_record = candidate
                last_valid_offset = position
                if on_line is not None:
                    on_line(line_start, len(line))
            if len(buffer) > MAX_JOURNAL_LINE_BYTES:
                oversized_incomplete_tail = True
                buffer.clear()
        truncated_bytes = os.fstat(fd).st_size - last_valid_offset
        if truncated_bytes and repair_tail:
            os.ftruncate(fd, last_valid_offset)
            os.fsync(fd)
    except OSError as exc:
        raise DawnResidentJournalError(
            f"resident journal cannot be read: {journal_path}"
        ) from exc
    finally:
        os.close(fd)
    return JournalScan(count, last_record, last_valid_offset, truncated_bytes)


def scan_resident_journal(path: str | os.PathLike[str]) -> JournalScan:
    """Read-only scan of the durable prefix; never modifies the journal file."""

    return _scan_resident_journal(path, repair_tail=False)


def _iter_resident_journal_records(path: str | os.PathLike[str]):
    journal_path = Path(path)
    if not journal_path.exists():
        return
    if _is_reparse_point(journal_path) or not journal_path.is_file():
        raise DawnResidentJournalError(
            "resident journal must be a regular non-reparse file"
        )
    fd = _open_nofollow_fd(
        journal_path,
        read=True,
        expected_parent=journal_path.parent,
    )
    try:
        count = 0
        previous_record: dict[str, Any] | None = None
        position = 0
        buffer = bytearray()
        oversized_incomplete_tail = False
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            buffer.extend(chunk)
            if oversized_incomplete_tail:
                if b"\n" in buffer:
                    raise DawnResidentJournalError(
                        "resident journal line exceeds the limit at byte "
                        f"{position}"
                    )
                buffer.clear()
                continue
            while True:
                newline_index = buffer.find(b"\n")
                if newline_index < 0:
                    break
                line = bytes(buffer[: newline_index + 1])
                del buffer[: newline_index + 1]
                candidate = _decode_journal_line(
                    line,
                    line_start=position,
                    expected_sequence=count + 1,
                    previous_record=previous_record,
                )
                position += len(line)
                count += 1
                previous_record = candidate
                yield candidate
            if len(buffer) > MAX_JOURNAL_LINE_BYTES:
                oversized_incomplete_tail = True
                buffer.clear()
        # A trailing fragment without a newline is an uncommitted partial
        # write.  Public readers ignore it without modifying the file.
    except OSError as exc:
        raise DawnResidentJournalError(
            f"resident journal cannot be read: {journal_path}"
        ) from exc
    finally:
        os.close(fd)


class _JournalIndexInvalid(ValueError):
    pass


def _write_all_fd(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("short resident journal index write")
        view = view[written:]


def _read_at_fd(fd: int, offset: int, size: int) -> bytes:
    os.lseek(fd, offset, os.SEEK_SET)
    chunks: list[bytes] = []
    remaining = size
    while remaining > 0:
        chunk = os.read(fd, remaining)
        if not chunk:
            raise _JournalIndexInvalid("resident journal index is truncated")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _validate_journal_index_fd(
    fd: int,
    *,
    expected_count: int | None,
    journal_size: int,
    full_validate: bool = True,
) -> int:
    size = os.fstat(fd).st_size
    if size < JOURNAL_INDEX_HEADER.size:
        raise _JournalIndexInvalid("resident journal index lacks its header")
    raw_header = _read_at_fd(fd, 0, JOURNAL_INDEX_HEADER.size)
    magic, reserved = JOURNAL_INDEX_HEADER.unpack(raw_header)
    if magic != JOURNAL_INDEX_MAGIC or reserved != 0:
        raise _JournalIndexInvalid("resident journal index header is invalid")
    payload_size = size - JOURNAL_INDEX_HEADER.size
    if payload_size % _INDEX_ENTRY.size:
        raise _JournalIndexInvalid("resident journal index has a partial entry")
    count = payload_size // _INDEX_ENTRY.size
    if expected_count is not None and count != expected_count:
        raise _JournalIndexInvalid("resident journal index count disagrees")
    if count == 0:
        if journal_size != 0:
            raise _JournalIndexInvalid(
                "resident journal index does not cover the journal"
            )
        return 0
    if not full_validate:
        first_offset, first_length = _INDEX_ENTRY.unpack(
            _read_at_fd(fd, JOURNAL_INDEX_HEADER.size, _INDEX_ENTRY.size)
        )
        last_offset, last_length = _INDEX_ENTRY.unpack(
            _read_at_fd(
                fd,
                JOURNAL_INDEX_HEADER.size + (count - 1) * _INDEX_ENTRY.size,
                _INDEX_ENTRY.size,
            )
        )
        if (
            first_offset != 0
            or first_length < 1
            or first_length > MAX_JOURNAL_LINE_BYTES
            or last_length < 1
            or last_length > MAX_JOURNAL_LINE_BYTES
            or last_offset + last_length != journal_size
        ):
            raise _JournalIndexInvalid(
                "resident journal index endpoints do not cover the journal"
            )
        return count
    expected_offset = 0
    for index in range(count):
        raw = _read_at_fd(
            fd,
            JOURNAL_INDEX_HEADER.size + index * _INDEX_ENTRY.size,
            _INDEX_ENTRY.size,
        )
        offset, length = _INDEX_ENTRY.unpack(raw)
        if (
            offset != expected_offset
            or length < 1
            or length > MAX_JOURNAL_LINE_BYTES
            or offset + length > journal_size
        ):
            raise _JournalIndexInvalid(
                "resident journal index entries are not contiguous"
            )
        expected_offset = offset + length
    if expected_offset != journal_size:
        raise _JournalIndexInvalid("resident journal index does not cover the journal")
    return count


def _verify_journal_index_matches_journal(
    index_fd: int,
    journal_path: Path,
    *,
    journal_size: int,
) -> None:
    """Compare every derived index entry with authoritative journal lines."""

    count = (
        os.fstat(index_fd).st_size - JOURNAL_INDEX_HEADER.size
    ) // _INDEX_ENTRY.size
    observed = 0

    def compare_entry(offset: int, length: int) -> None:
        nonlocal observed
        if observed >= count:
            raise _JournalIndexInvalid(
                "resident journal index has fewer entries than the journal"
            )
        raw = _read_at_fd(
            index_fd,
            JOURNAL_INDEX_HEADER.size + observed * _INDEX_ENTRY.size,
            _INDEX_ENTRY.size,
        )
        indexed_offset, indexed_length = _INDEX_ENTRY.unpack(raw)
        if indexed_offset != offset or indexed_length != length:
            raise _JournalIndexInvalid(
                "resident journal index disagrees with authoritative line boundaries"
            )
        observed += 1

    scanned = _scan_resident_journal(
        journal_path,
        repair_tail=False,
        on_line=compare_entry,
    )
    if (
        observed != count
        or scanned.count != count
        or scanned.last_valid_offset != journal_size
    ):
        raise _JournalIndexInvalid(
            "resident journal index does not match the authoritative journal prefix"
        )


def _rebuild_journal_index(journal_path: Path, index_path: Path) -> None:
    temp_path = index_path.parent / (
        ".resident-journal-index-" + uuid.uuid4().hex + ".tmp"
    )
    fd: int | None = None
    try:
        fd = _open_nofollow_fd(
            temp_path,
            write=True,
            create=True,
            exclusive=True,
            expected_parent=index_path.parent,
        )
        _write_all_fd(
            fd,
            JOURNAL_INDEX_HEADER.pack(JOURNAL_INDEX_MAGIC, 0),
        )

        def write_entry(offset: int, length: int) -> None:
            _write_all_fd(fd, _INDEX_ENTRY.pack(offset, length))

        _scan_resident_journal(
            journal_path,
            repair_tail=False,
            on_line=write_entry,
        )
        os.fsync(fd)
        os.close(fd)
        fd = None
        if (index_path.exists() or index_path.is_symlink()) and (
            _is_reparse_point(index_path) or not index_path.is_file()
        ):
            raise DawnResidentValidationError(
                "resident journal index must be a regular file"
            )
        os.replace(temp_path, index_path)
    finally:
        if fd is not None:
            os.close(fd)
        with contextlib.suppress(OSError):
            if temp_path.exists():
                temp_path.unlink()


def _open_existing_index_validated(
    index_path: Path,
    *,
    expected_count: int | None,
    journal_size: int,
    full_validate: bool = True,
    authoritative_journal: Path | None = None,
) -> int | None:
    if not index_path.exists():
        return None
    if _is_reparse_point(index_path) or not index_path.is_file():
        raise DawnResidentValidationError(
            "resident journal index must be a regular non-reparse file"
        )
    fd = _open_nofollow_fd(
        index_path,
        read=True,
        expected_parent=index_path.parent,
    )
    try:
        _validate_journal_index_fd(
            fd,
            expected_count=expected_count,
            journal_size=journal_size,
            full_validate=full_validate,
        )
        if full_validate and authoritative_journal is not None:
            _verify_journal_index_matches_journal(
                fd,
                authoritative_journal,
                journal_size=journal_size,
            )
        return fd
    except (_JournalIndexInvalid, OSError):
        os.close(fd)
        return None
    except BaseException:
        os.close(fd)
        raise


def _decode_indexed_journal_record(
    journal_fd: int,
    index_fd: int,
    *,
    index: int,
    expected_sequence: int,
    previous_record: dict[str, Any] | None,
    standalone: bool = False,
) -> dict[str, Any]:
    raw_entry = _read_at_fd(
        index_fd,
        JOURNAL_INDEX_HEADER.size + index * _INDEX_ENTRY.size,
        _INDEX_ENTRY.size,
    )
    offset, length = _INDEX_ENTRY.unpack(raw_entry)
    journal_size = os.fstat(journal_fd).st_size
    if (
        offset < 0
        or length < 1
        or length > MAX_JOURNAL_LINE_BYTES
        or offset + length > journal_size
    ):
        raise DawnResidentJournalError(
            "resident journal index entry exceeds the durable journal bounds"
        )
    line = _read_at_fd(journal_fd, offset, length)
    if not line.endswith(b"\n"):
        raise DawnResidentJournalError(
            f"resident journal record at byte {offset} lacks a newline"
        )
    return _decode_journal_line(
        line,
        line_start=offset,
        expected_sequence=expected_sequence,
        previous_record=previous_record,
        standalone=standalone,
    )


class DawnResidentJournal:
    """Small fsync-before-visible JSONL journal with one writer per workspace."""

    def __init__(
        self,
        path: Path,
        fd: int,
        scan: JournalScan,
        *,
        recovery_lock: DawnResidentWorkspaceLock,
        index_fd: int,
    ) -> None:
        self.path = path
        self._fd = fd
        self._index_fd = index_fd
        self._recovery_lock = recovery_lock
        self.count = scan.count
        self.last_record = scan.last_record
        self.last_valid_offset = scan.last_valid_offset
        self.truncated_bytes = scan.truncated_bytes

    @classmethod
    def open(
        cls,
        path: str | os.PathLike[str],
        *,
        recovery_lock: DawnResidentWorkspaceLock,
    ) -> DawnResidentJournal:
        journal_path = Path(path)
        if (
            not isinstance(recovery_lock, DawnResidentWorkspaceLock)
            or not recovery_lock.held
            or not _is_authorized_journal_lock(recovery_lock)
        ):
            raise DawnResidentWorkspaceBusy(
                "resident journal requires the held workspace writer lock"
            )
        if _normalized_path_text(journal_path.parent) != _normalized_path_text(
            recovery_lock.workspace
        ):
            raise DawnResidentValidationError(
                "resident journal lock does not own the journal directory"
            )
        if _normalized_path_text(recovery_lock.path) != _normalized_path_text(
            journal_path.parent / JOURNAL_LOCK_FILENAME
        ):
            raise DawnResidentValidationError(
                "resident journal requires its dedicated writer lock path"
            )
        recovery_lock.verify_workspace()
        scan = _scan_resident_journal(journal_path, repair_tail=True)
        if journal_path.exists() and _is_reparse_point(journal_path):
            raise DawnResidentValidationError(
                "resident journal must not be a symlink or junction"
            )
        try:
            fd = _open_nofollow_fd(
                journal_path,
                read=True,
                write=True,
                create=True,
                expected_parent=journal_path.parent,
            )
            os.lseek(fd, 0, os.SEEK_END)
        except OSError as exc:
            raise DawnResidentJournalError(
                f"resident journal cannot be opened: {journal_path}"
            ) from exc
        index_path = journal_path.parent / JOURNAL_INDEX_FILENAME
        try:
            existing_index = _open_existing_index_validated(
                index_path,
                expected_count=scan.count,
                journal_size=scan.last_valid_offset,
                authoritative_journal=journal_path,
            )
            if existing_index is not None:
                os.close(existing_index)
            else:
                _rebuild_journal_index(journal_path, index_path)
            index_fd = _open_nofollow_fd(
                index_path,
                read=True,
                write=True,
                expected_parent=journal_path.parent,
            )
            os.lseek(index_fd, 0, os.SEEK_END)
        except BaseException:
            os.close(fd)
            raise
        recovery_lock.verify_workspace()
        return cls(
            journal_path,
            fd,
            scan,
            recovery_lock=recovery_lock,
            index_fd=index_fd,
        )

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
        previous_neural_head_revision: int,
        session_operation: str,
        dawn_receipt_sha256: str,
        recovery_step: bool = False,
        timestamp: str | None = None,
    ) -> dict[str, Any]:
        if not _is_authorized_journal_lock(self._recovery_lock):
            raise DawnResidentWorkspaceBusy(
                "resident journal writer lock is no longer held"
            )
        advanced = session_revision > previous_neural_head_revision
        record = {
            "local_sequence": self.next_sequence,
            "event_id": event_id,
            "kind": kind,
            "session_revision": session_revision,
            "neural_head_revision": session_revision,
            "applied_step_revision": self.next_sequence,
            "previous_neural_head_revision": previous_neural_head_revision,
            "recovery_step": recovery_step,
            "neural_advanced": advanced,
            "session_operation": session_operation,
            "dawn_receipt_sha256": dawn_receipt_sha256,
            "neural_state_sha256": neural_state_sha256,
            "parameter_epoch": parameter_epoch,
            "completed_reads": completed_reads,
            "sleep_requested": sleep_requested,
            "result_status": result_status,
            "timestamp": timestamp or _utc_timestamp(),
        }
        try:
            _validate_journal_record(
                record,
                expected_sequence=self.next_sequence,
                previous_record=self.last_record,
            )
        except ValueError as exc:
            raise DawnResidentJournalError(str(exc)) from exc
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
        record_offset = self.last_valid_offset
        try:
            written_total = 0
            while view:
                written = os.write(self._fd, view)
                if written <= 0:
                    raise OSError("short journal write")
                written_total += written
                view = view[written:]
            os.fsync(self._fd)
        except OSError as exc:
            try:
                os.ftruncate(self._fd, self.last_valid_offset)
                os.fsync(self._fd)
                os.lseek(self._fd, 0, os.SEEK_END)
            except OSError:
                pass
            raise DawnResidentJournalError(
                "resident journal append/fsync failed"
            ) from exc
        if self._index_fd >= 0:
            try:
                _write_all_fd(
                    self._index_fd,
                    _INDEX_ENTRY.pack(record_offset, len(encoded)),
                )
                os.fsync(self._index_fd)
            except OSError:
                # The journal is authoritative and already durable.  A stale
                # derived index is rebuilt under the writer lock on recovery.
                with contextlib.suppress(OSError):
                    os.close(self._index_fd)
                self._index_fd = -1
        self.count += 1
        self.last_record = record
        self.last_valid_offset += written_total
        return record

    def close(self) -> None:
        fd = self._fd
        index_fd = self._index_fd
        self._fd = -1
        self._index_fd = -1
        if fd is not None and fd >= 0:
            try:
                os.close(fd)
            except OSError:
                pass
        if index_fd is not None and index_fd >= 0:
            try:
                os.close(index_fd)
            except OSError:
                pass

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *unused: object) -> None:
        self.close()


def _existing_resident_workspace_dir(
    workspace: str | os.PathLike[str],
) -> Path:
    raw = Path(workspace).expanduser()
    _reject_reparse_components(raw, label="workspace")
    try:
        root = raw.resolve(strict=True)
    except OSError as exc:
        raise DawnResidentValidationError(
            f"resident workspace does not exist: {raw}"
        ) from exc
    if _is_reparse_point(root) or not root.is_dir():
        raise DawnResidentValidationError(
            "resident workspace must be an existing regular directory"
        )
    return root


def _is_authorized_journal_lock(lock: Any) -> bool:
    capability = getattr(lock, "_journal_capability", None)
    if capability is None or not getattr(lock, "held", False):
        return False
    with _LOCKED_PATHS_GUARD:
        registered = _AUTHORIZED_JOURNAL_LOCKS.get(id(capability))
    return (
        registered is not None
        and registered[0] is capability
        and registered[1] is lock
    )


def read_resident_journal_page(
    workspace: str | os.PathLike[str],
    *,
    after_sequence: int = 0,
    limit: int = 100,
) -> ResidentJournalPage:
    """Return one bounded page of complete fsynced journal records."""

    if type(after_sequence) is not int or after_sequence < 0:
        raise DawnResidentValidationError(
            "after_sequence must be a nonnegative integer"
        )
    if type(limit) is not int or not 1 <= limit <= MAX_JOURNAL_PAGE_SIZE:
        raise DawnResidentValidationError(
            f"limit must be an integer between 1 and {MAX_JOURNAL_PAGE_SIZE}"
        )
    root = _existing_resident_workspace_dir(workspace)
    journal_path = root / JOURNAL_FILENAME
    if journal_path.exists():
        journal_fd = _open_nofollow_fd(
            journal_path,
            read=True,
            expected_parent=root,
        )
        try:
            journal_size = os.fstat(journal_fd).st_size
            index_path = root / JOURNAL_INDEX_FILENAME
            index_fd = _open_existing_index_validated(
                index_path,
                expected_count=None,
                journal_size=journal_size,
                full_validate=False,
            )
            if index_fd is not None:
                try:
                    total = (os.fstat(index_fd).st_size - JOURNAL_INDEX_HEADER.size) // _INDEX_ENTRY.size
                    if after_sequence > total:
                        raise DawnResidentValidationError(
                            f"after_sequence {after_sequence} exceeds journal count {total}"
                        )
                    previous: dict[str, Any] | None = None
                    if after_sequence > 0:
                        previous = _decode_indexed_journal_record(
                            journal_fd,
                            index_fd,
                            index=after_sequence - 1,
                            expected_sequence=after_sequence,
                            previous_record=None,
                            standalone=True,
                        )
                    start = after_sequence
                    stop = min(total, start + limit)
                    page_records: list[dict[str, Any]] = []
                    for zero_index in range(start, stop):
                        record = _decode_indexed_journal_record(
                            journal_fd,
                            index_fd,
                            index=zero_index,
                            expected_sequence=zero_index + 1,
                            previous_record=previous,
                        )
                        page_records.append(record)
                        previous = record
                    next_after = (
                        page_records[-1]["local_sequence"]
                        if page_records
                        else after_sequence
                    )
                    return ResidentJournalPage(
                        journal_path=str(journal_path),
                        after_sequence=after_sequence,
                        records=tuple(page_records),
                        next_after_sequence=next_after,
                        has_more=total > next_after,
                        total_records=total,
                    )
                finally:
                    os.close(index_fd)
        except _JournalIndexInvalid as exc:
            raise DawnResidentJournalError(
                "resident journal changed while reading its durable index"
            ) from exc
        finally:
            os.close(journal_fd)
    page: list[dict[str, Any]] = []
    total = 0
    for record in _iter_resident_journal_records(journal_path):
        total = record["local_sequence"]
        if record["local_sequence"] > after_sequence and len(page) < limit:
            page.append(record)
    if after_sequence > total:
        raise DawnResidentValidationError(
            f"after_sequence {after_sequence} exceeds journal count {total}"
        )
    next_after = page[-1]["local_sequence"] if page else after_sequence
    return ResidentJournalPage(
        journal_path=str(journal_path),
        after_sequence=after_sequence,
        records=tuple(page),
        next_after_sequence=next_after,
        has_more=total > next_after,
        total_records=total,
    )


def read_resident_applied_watermark(workspace: str | os.PathLike[str]) -> int:
    """Read the durable control-plane applied sequence for a workspace."""

    root = _existing_resident_workspace_dir(workspace)
    applied_path = root / APPLIED_FILENAME
    if not applied_path.exists():
        return 0
    if _is_reparse_point(applied_path) or not applied_path.is_file():
        raise DawnResidentValidationError(
            "resident applied watermark must be a regular file"
        )
    fd = _open_nofollow_fd(applied_path, read=True, expected_parent=root)
    try:
        chunks: list[bytes] = []
        remaining = 4097
        while remaining > 0:
            chunk = os.read(fd, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        raw = b"".join(chunks)
    finally:
        os.close(fd)
    if not raw or len(raw) > 4096:
        raise DawnResidentValidationError(
            "resident applied watermark is oversized or empty"
        )
    try:
        payload = _strict_json_loads(raw)
    except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
        raise DawnResidentValidationError(
            "resident applied watermark is not valid JSON"
        ) from exc
    expected = {"schema", "workspace", "applied_sequence", "updated_at"}
    if type(payload) is not dict or set(payload) != expected:
        raise DawnResidentValidationError(
            "resident applied watermark schema differs"
        )
    if (
        payload["schema"] != APPLIED_SCHEMA
        or type(payload["workspace"]) is not str
        or payload["workspace"] != _normalized_path_text(root)
        or type(payload["applied_sequence"]) is not int
        or payload["applied_sequence"] < 0
        or type(payload["updated_at"]) is not str
    ):
        raise DawnResidentValidationError(
            "resident applied watermark fields are invalid"
        )
    return payload["applied_sequence"]


def _resident_journal_record_count(root: Path) -> int:
    journal_path = root / JOURNAL_FILENAME
    if not journal_path.exists():
        return 0
    if _is_reparse_point(journal_path) or not journal_path.is_file():
        raise DawnResidentJournalError(
            "resident journal must be a regular non-reparse file"
        )
    journal_fd = _open_nofollow_fd(
        journal_path,
        read=True,
        expected_parent=root,
    )
    try:
        journal_size = os.fstat(journal_fd).st_size
        index_fd = _open_existing_index_validated(
            root / JOURNAL_INDEX_FILENAME,
            expected_count=None,
            journal_size=journal_size,
            full_validate=False,
        )
        if index_fd is not None:
            try:
                return (
                    os.fstat(index_fd).st_size - JOURNAL_INDEX_HEADER.size
                ) // _INDEX_ENTRY.size
            finally:
                os.close(index_fd)
    finally:
        os.close(journal_fd)
    return sum(1 for _ in _iter_resident_journal_records(journal_path))


def mark_resident_applied(
    workspace: str | os.PathLike[str], sequence: int
) -> int:
    """Advance the durable applied watermark for idempotent replay."""

    if type(sequence) is not int or sequence < 0:
        raise DawnResidentValidationError(
            "applied sequence must be a nonnegative integer"
        )
    root = _existing_resident_workspace_dir(workspace)
    lock_path = root / APPLIED_LOCK_FILENAME
    with DawnResidentWorkspaceLock(lock_path):
        current = read_resident_applied_watermark(root)
        if sequence < current:
            raise DawnResidentValidationError(
                "applied watermark cannot move backwards"
            )
        total = _resident_journal_record_count(root)
        if sequence > total:
            raise DawnResidentJournalError(
                f"applied sequence {sequence} exceeds durable journal count {total}"
            )
        if sequence == current:
            return current
        payload = {
            "schema": APPLIED_SCHEMA,
            "workspace": _normalized_path_text(root),
            "applied_sequence": sequence,
            "updated_at": _utc_timestamp(),
        }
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
        temp_path = root / (".resident-applied." + uuid.uuid4().hex + ".tmp")
        fd = _open_nofollow_fd(
            temp_path,
            write=True,
            create=True,
            exclusive=True,
            expected_parent=root,
        )
        try:
            view = memoryview(encoded)
            while view:
                written = os.write(fd, view)
                if written <= 0:
                    raise OSError("short applied watermark write")
                view = view[written:]
            os.fsync(fd)
        finally:
            os.close(fd)
        target = root / APPLIED_FILENAME
        if target.exists() and _is_reparse_point(target):
            raise DawnResidentValidationError(
                "resident applied watermark must not be a reparse point"
            )
        os.replace(temp_path, target)
        return read_resident_applied_watermark(root)


_UNSET = object()


def _validate_state_object(value: Any, *, label: str) -> dict[str, Any]:
    if type(value) is not dict:
        raise DawnResidentProtocolError(f"{label} state must be an object")
    required = {
        "local_sequence",
        "applied_step_revision",
        "applied_neural_head_revision",
        "session_revision",
        "neural_head_revision",
        "neural_state_sha256",
        "parameter_epoch",
        "completed_reads",
    }
    if set(value) != required:
        raise DawnResidentProtocolError(
            f"{label} state fields differ from the fixed protocol"
        )
    for name in (
        "local_sequence",
        "applied_step_revision",
        "applied_neural_head_revision",
        "session_revision",
        "neural_head_revision",
        "parameter_epoch",
        "completed_reads",
    ):
        if type(value[name]) is not int or value[name] < 0:
            raise DawnResidentProtocolError(
                f"{label}.{name} must be a nonnegative integer"
            )
    if value["local_sequence"] != value["applied_step_revision"]:
        raise DawnResidentProtocolError(
            f"{label} applied_step_revision disagrees with local_sequence"
        )
    if value["session_revision"] != value["neural_head_revision"]:
        raise DawnResidentProtocolError(
            f"{label} session_revision must equal neural_head_revision"
        )
    if value["applied_neural_head_revision"] > value["neural_head_revision"]:
        raise DawnResidentProtocolError(
            f"{label} applied_neural_head_revision exceeds Dawn's committed head"
        )
    if not _is_sha256_text(value["neural_state_sha256"]):
        raise DawnResidentProtocolError(
            f"{label}.neural_state_sha256 must be 64 lowercase hex characters"
        )
    return dict(value)


class ResidentProtocolValidator:
    """Strictly validate ordered child frames before they reach callbacks."""

    def __init__(
        self,
        *,
        expected_workspace: str | os.PathLike[str] | None = None,
        expected_instance_id: str | None = None,
        expected_max_events: Any = _UNSET,
        expected_actor_segment_tokens: int | None = None,
    ) -> None:
        self.expected_workspace = (
            None
            if expected_workspace is None
            else _normalized_path_text(Path(expected_workspace))
        )
        self.expected_instance_id = expected_instance_id
        self.expected_max_events = expected_max_events
        self.expected_actor_segment_tokens = expected_actor_segment_tokens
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

    def _validate_ready_identity(self, event: dict[str, Any]) -> None:
        for field in (
            "instance_id",
            "workspace",
            "identity",
            "runtime",
            "real_ling",
            "synthetic_fixture",
            "bootstrap_injected",
            "journal_path",
            "journal_recovered_bytes",
            "journal_recovered_record",
            "max_events",
            "actor_segment_tokens",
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
        if (
            type(event["instance_id"]) is not str
            or _INSTANCE_ID_RE.fullmatch(event["instance_id"]) is None
        ):
            raise DawnResidentProtocolError("ready instance_id is invalid")
        if (
            type(event["workspace"]) is not str
            or not event["workspace"]
            or len(event["workspace"]) > 4096
        ):
            raise DawnResidentProtocolError("ready workspace is invalid")
        if (
            self.expected_workspace is not None
            and _normalized_path_text(Path(event["workspace"])) != self.expected_workspace
        ):
            raise DawnResidentProtocolError(
                "ready workspace does not match the launched workspace"
            )
        if (
            self.expected_instance_id is not None
            and event["instance_id"] != self.expected_instance_id
        ):
            raise DawnResidentProtocolError(
                "ready instance_id does not match the launched instance"
            )
        max_events = event["max_events"]
        if max_events is not None and (
            type(max_events) is not int or max_events < 1
        ):
            raise DawnResidentProtocolError("ready max_events is invalid")
        if self.expected_max_events is not _UNSET and max_events != self.expected_max_events:
            raise DawnResidentProtocolError(
                "ready max_events does not match the launched budget"
            )
        actor_tokens = event["actor_segment_tokens"]
        if type(actor_tokens) is not int or actor_tokens < 1:
            raise DawnResidentProtocolError(
                "ready actor_segment_tokens is invalid"
            )
        if (
            self.expected_actor_segment_tokens is not None
            and actor_tokens != self.expected_actor_segment_tokens
        ):
            raise DawnResidentProtocolError(
                "ready actor_segment_tokens does not match the launched budget"
            )
        if event["journal_path"] != JOURNAL_FILENAME:
            raise DawnResidentProtocolError("ready journal_path is invalid")
        if (
            type(event["journal_recovered_bytes"]) is not int
            or event["journal_recovered_bytes"] < 0
        ):
            raise DawnResidentProtocolError(
                "ready journal_recovered_bytes is invalid"
            )
        if type(event["journal_recovered_record"]) is not bool:
            raise DawnResidentProtocolError(
                "ready journal_recovered_record must be boolean"
            )
        if type(event["timestamp"]) is not str:
            raise DawnResidentProtocolError("ready timestamp is invalid")
        identity = event["identity"]
        runtime_info = event["runtime"]
        if type(identity) is not dict:
            raise DawnResidentProtocolError("ready fixture identity is invalid")
        if (
            identity.get("real_ling") is not False
            or identity.get("synthetic_fixture") is not True
            or type(identity.get("fixture")) is not str
            or not identity["fixture"]
        ):
            raise DawnResidentProtocolError("ready fixture identity is invalid")
        if type(runtime_info) is not dict:
            raise DawnResidentProtocolError("ready runtime identity is invalid")
        if (
            runtime_info.get("device") != "cpu"
            or runtime_info.get("allow_gpu") is not False
        ):
            raise DawnResidentProtocolError(
                "resident runtime must be cpu with allow_gpu=false"
            )
        if type(event["bootstrap_injected"]) is not bool:
            raise DawnResidentProtocolError("bootstrap_injected must be boolean")

    def accept(self, event: Any) -> dict[str, Any]:
        if type(event) is not dict:
            raise DawnResidentProtocolError("protocol line must be a JSON object")
        if event.get("schema") != PROTOCOL_SCHEMA:
            raise DawnResidentProtocolError("protocol schema differs")
        event_type = event.get("type")
        if type(event_type) is not str:
            raise DawnResidentProtocolError("protocol type is missing")
        if self.stopped is not None:
            raise DawnResidentProtocolError("protocol frame arrived after stopped")

        if event_type == "error":
            if type(event.get("code")) is not str or type(event.get("message")) is not str:
                raise DawnResidentProtocolError("error protocol frame is malformed")
            return dict(event)

        if event_type == "ready":
            if self.ready is not None:
                raise DawnResidentProtocolError("duplicate ready frame")
            self._validate_ready_identity(event)
            state = _validate_state_object(event.get("state"), label="ready")
            self.ready = dict(event)
            self.current_state = state
            return dict(event)

        self._require_ready(event_type)
        assert self.current_state is not None

        if event_type == "step":
            ready_max_events = self.ready.get("max_events") if self.ready else None
            if (
                ready_max_events is not None
                and self.steps_this_run >= ready_max_events
            ):
                raise DawnResidentProtocolError(
                    "Dawn resident exceeded its declared max_events budget"
                )
            required = _JOURNAL_FIELDS | {"schema", "type"}
            if not required <= set(event):
                raise DawnResidentProtocolError(
                    "step missing fields: "
                    + ", ".join(sorted(required - set(event)))
                )
            allowed = _JOURNAL_FIELDS | {
                "schema",
                "type",
                "activity",
                "successor_event_id",
            }
            if not set(event) <= allowed:
                raise DawnResidentProtocolError(
                    "step has unexpected fields: "
                    + ", ".join(sorted(set(event) - allowed))
                )
            if event.get("activity") is not None and type(event["activity"]) is not str:
                raise DawnResidentProtocolError("step activity must be string or null")
            if (
                event.get("successor_event_id") is not None
                and type(event["successor_event_id"]) is not str
            ):
                raise DawnResidentProtocolError(
                    "step successor_event_id must be string or null"
                )
            inline_record = {name: event[name] for name in _JOURNAL_FIELDS}
            previous_record = {
                "neural_head_revision": self.current_state[
                    "applied_neural_head_revision"
                ],
            }
            if (
                self.current_state["applied_neural_head_revision"]
                == self.current_state["neural_head_revision"]
            ):
                previous_record.update(
                    neural_state_sha256=self.current_state["neural_state_sha256"],
                    parameter_epoch=self.current_state["parameter_epoch"],
                )
            try:
                _validate_journal_record(
                    inline_record,
                    expected_sequence=self.current_state["local_sequence"] + 1,
                    previous_record=previous_record,
                )
            except ValueError as exc:
                raise DawnResidentProtocolError(str(exc)) from exc
            if (
                event["event_id"] == (self.last_step or {}).get("event_id")
            ):
                raise DawnResidentProtocolError(
                    "step event_id duplicates the previous step"
                )
            if event["recovery_step"] and self.steps_this_run != 0:
                raise DawnResidentProtocolError(
                    "recovery step is only valid as the first step after ready"
                )
            if event["recovery_step"] and (
                event["neural_head_revision"]
                != self.current_state["neural_head_revision"]
            ):
                raise DawnResidentProtocolError(
                    "recovery step must bind Dawn's already-committed neural head"
                )
            if event["recovery_step"] and any(
                event[field] != self.current_state[field]
                for field in (
                    "neural_state_sha256",
                    "parameter_epoch",
                    "completed_reads",
                )
            ):
                raise DawnResidentProtocolError(
                    "recovery step changed neural state without advancing its head"
                )
            self.current_state = {
                "local_sequence": event["local_sequence"],
                "applied_step_revision": event["applied_step_revision"],
                "applied_neural_head_revision": event["neural_head_revision"],
                "session_revision": event["session_revision"],
                "neural_head_revision": event["neural_head_revision"],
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
            if type(resumed) is not bool or event.get("waiting") is not True:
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
            requests = event.get("requests")
            if type(requests) is not list or not requests:
                raise DawnResidentProtocolError(
                    "sleep_request must list at least one pending request"
                )
            for request in requests:
                if type(request) is not dict:
                    raise DawnResidentProtocolError(
                        "sleep_request entries must be objects"
                    )
                allowed_request = {
                    "decision_id",
                    "activity",
                    "parameter_epoch",
                    "source_revision",
                    "qualification",
                    "resolution",
                }
                if not {"decision_id", "activity", "parameter_epoch", "resolution"} <= set(request):
                    raise DawnResidentProtocolError(
                        "sleep_request entry is missing fields"
                    )
                if not set(request) <= allowed_request:
                    raise DawnResidentProtocolError(
                        "sleep_request entry has unexpected fields"
                    )
                if (
                    type(request["decision_id"]) is not str
                    or not request["decision_id"]
                    or request["activity"] not in ("sleep", "learn")
                    or type(request["parameter_epoch"]) is not int
                    or request["parameter_epoch"] < 0
                    or request["resolution"] is not None
                ):
                    raise DawnResidentProtocolError(
                        "sleep_request contains an invalid or resolved request"
                    )
                source_revision = request.get("source_revision")
                if source_revision is not None and (
                    type(source_revision) is not int or source_revision < 0
                ):
                    raise DawnResidentProtocolError(
                        "sleep_request source_revision is invalid"
                    )
                qualification = request.get("qualification")
                if qualification is not None and type(qualification) is not str:
                    raise DawnResidentProtocolError(
                        "sleep_request qualification is invalid"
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
            if self.ready is None:
                raise DawnResidentProtocolError("stopped arrived before ready")
            ready_sequence = self.ready["state"]["local_sequence"]
            if state["local_sequence"] - ready_sequence != self.steps_this_run:
                raise DawnResidentProtocolError(
                    "stopped state disagrees with the number of committed steps"
                )
            if reason == "max_events" and (
                self.ready is None or self.ready.get("max_events") is None
            ):
                raise DawnResidentProtocolError(
                    "max_events stop arrived without a configured event budget"
                )
            if (
                reason == "max_events"
                and self.steps_this_run != self.ready["max_events"]
            ):
                raise DawnResidentProtocolError(
                    "stopped(max_events) requires exactly max_events committed steps"
                )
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
    except (OSError, TypeError, ValueError, DawnResidentProtocolError):
        return


@dataclass(frozen=True, slots=True)
class _DawnAuthority:
    """Dawn's committed head plus bounded, forward-only authority cursors."""

    all_rows: tuple[dict[str, Any], ...] = ()
    committed: tuple[tuple[dict[str, Any], dict[str, Any], str], ...] | None = None
    active: bool = False
    head_revision: int = 0
    head_state_digest: str = ""
    head_parameter_epoch: int = 0
    neural_rows: dict[int, tuple[str, int]] | None = None
    read_boundaries: dict[str, int] | None = None
    view_start_revisions: dict[str, int] | None = None
    covered_boundaries: tuple[int, ...] = ()
    cursor_operations: dict[str, Any] | None = None
    event_rows_factory: Callable[[], Any] | None = None
    neural_table_rows_factory: Callable[[], Any] | None = None
    committed_count: int = 0
    event_count: int = 0
    active_event_id: str | None = None
    cursor: dict[str, Any] | None = None

    def completed_reads_at(self, revision: int) -> int:
        return bisect.bisect_right(self.covered_boundaries, revision)


def _receipt_result_fields(receipt: Any, label: str) -> tuple[str, bool]:
    if type(receipt) is not dict:
        raise DawnResidentJournalError(f"{label} is not a JSON object")
    result = receipt.get("result")
    if type(result) is not dict:
        raise DawnResidentJournalError(f"{label} lacks a result object")
    status = result.get("status")
    if type(status) is not str or not status or len(status) > 256:
        raise DawnResidentJournalError(f"{label} has an invalid result status")
    sleep_requested = receipt.get("sleep_requested", False)
    if type(sleep_requested) is not bool:
        raise DawnResidentJournalError(
            f"{label} sleep_requested must be boolean"
        )
    return status, sleep_requested


def _load_dawn_authority(runtime: Any, session: Any) -> _DawnAuthority:
    """Build bounded SQLite iterators; no Dawn history is materialized in RAM."""

    try:
        cursor = session.cursor
    except Exception as exc:
        raise DawnResidentJournalError("Dawn source cursor cannot be read") from exc
    if type(cursor) is not dict or type(cursor.get("operations")) is not dict:
        raise DawnResidentJournalError("Dawn source cursor is invalid")
    head_revision = cursor.get("revision")
    if type(head_revision) is not int or head_revision < 0:
        raise DawnResidentJournalError("Dawn cursor revision is invalid")
    try:
        counts = runtime._db.execute(
            "SELECT COUNT(*), "
            "COALESCE(SUM(CASE WHEN receipt IS NOT NULL THEN 1 ELSE 0 END), 0) "
            "FROM events"
        ).fetchone()
        active_rows = runtime._db.execute(
            "SELECT event_id FROM events "
            "WHERE receipt IS NULL AND started_at IS NOT NULL ORDER BY sequence LIMIT 2"
        ).fetchall()
        head_row = session._db.execute(
            "SELECT revision,state_digest,parameter_epoch FROM neural_journal "
            "ORDER BY revision DESC LIMIT 1"
        ).fetchone()
    except Exception as exc:
        raise DawnResidentJournalError(
            "Dawn event or neural journal tables cannot be read"
        ) from exc
    if len(active_rows) > 1:
        raise DawnResidentJournalError(
            "Dawn has more than one active committed event"
        )
    active_event_id = (
        active_rows[0][0]
        if active_rows
        else None
    )
    if active_event_id is not None and (
        type(active_event_id) is not str or not active_event_id
    ):
        raise DawnResidentJournalError("Dawn active event identity is invalid")
    if head_row is None:
        if head_revision != 0:
            raise DawnResidentJournalError(
                "Dawn cursor revision disagrees with an empty neural journal"
            )
        head_digest = "0" * 64
        head_epoch = 0
    else:
        row_revision, head_digest, head_epoch = (
            head_row[0],
            head_row[1],
            head_row[2],
        )
        if (
            row_revision != head_revision
            or not _is_sha256_text(head_digest)
            or type(head_epoch) is not int
            or head_epoch < 0
        ):
            raise DawnResidentJournalError(
                "Dawn cursor revision disagrees with its neural journal head"
            )
    if type(counts[0]) is not int or type(counts[1]) is not int:
        raise DawnResidentJournalError("Dawn event counts are invalid")

    def event_rows() -> Any:
        last_sequence = 0
        while True:
            try:
                rows = runtime._db.execute(
                    "SELECT e.sequence,e.event_id,e.kind,e.started_at,e.receipt,"
                    "c.context AS runtime_context "
                    "FROM events e LEFT JOIN runtime_context c "
                    "ON c.event_id=e.event_id "
                    "WHERE e.sequence>? ORDER BY e.sequence LIMIT ?",
                    (last_sequence, 128),
                ).fetchall()
            except Exception as exc:
                raise DawnResidentJournalError(
                    "Dawn event authority stream cannot be read"
                ) from exc
            if not rows:
                return
            for raw in rows:
                row = dict(raw)
                last_sequence = row["sequence"]
                yield row

    def neural_rows() -> Any:
        last_revision = -1
        while True:
            try:
                rows = session._db.execute(
                    "SELECT revision,transition_json,state_digest,parameter_epoch "
                    "FROM neural_journal WHERE revision>? "
                    "ORDER BY revision LIMIT ?",
                    (last_revision, 128),
                ).fetchall()
            except Exception as exc:
                raise DawnResidentJournalError(
                    "Dawn neural journal authority stream cannot be read"
                ) from exc
            if not rows:
                return
            for raw in rows:
                row = dict(raw)
                last_revision = row["revision"]
                yield row

    return _DawnAuthority(
        committed=None,
        active=active_event_id is not None,
        head_revision=head_revision,
        head_state_digest=head_digest,
        head_parameter_epoch=head_epoch,
        neural_rows=None,
        read_boundaries=None,
        view_start_revisions=None,
        covered_boundaries=(),
        cursor_operations=cursor["operations"],
        event_rows_factory=event_rows,
        neural_table_rows_factory=neural_rows,
        committed_count=counts[1],
        event_count=counts[0],
        active_event_id=active_event_id,
        cursor=cursor,
    )


def _material_operation_boundary(
    authority: _DawnAuthority, session_operation: str
) -> int:
    operation = authority.cursor_operations.get(session_operation)
    if type(operation) is not dict or operation.get("complete") is not True:
        raise DawnResidentJournalError(
            "Dawn material operation lacks a completed source cursor"
        )
    read_event_id = operation.get("event_id")
    boundary = (
        authority.read_boundaries.get(read_event_id)
        if type(read_event_id) is str
        else None
    )
    if boundary is None:
        view_id = operation.get("view_id")
        if type(view_id) is str:
            boundary = authority.view_start_revisions.get(view_id)
    if boundary is None:
        raise DawnResidentJournalError(
            "Dawn material operation has no committed neural boundary"
        )
    return boundary


def _validate_record_against_authority(
    record: dict[str, Any],
    *,
    index: int,
    authority: _DawnAuthority,
) -> None:
    row, receipt, receipt_sha256 = authority.committed[index]
    status, sleep_requested = _receipt_result_fields(
        receipt, f"Dawn receipt {row['event_id']}"
    )
    expected = {
        "event_id": row["event_id"],
        "kind": row["kind"],
        "result_status": status,
        "session_operation": receipt["session_operation"],
        "dawn_receipt_sha256": receipt_sha256,
        "sleep_requested": sleep_requested,
    }
    for name, value in expected.items():
        if record[name] != value:
            raise DawnResidentJournalError(
                f"journal record {record['local_sequence']} {name} disagrees "
                "with Dawn's committed authority"
            )
    revision = record["neural_head_revision"]
    neural = authority.neural_rows.get(revision)
    if neural is None:
        raise DawnResidentJournalError(
            f"journal record {record['local_sequence']} revision is absent "
            "from Dawn's neural journal"
        )
    if record["neural_state_sha256"] != neural[0]:
        raise DawnResidentJournalError(
            f"journal record {record['local_sequence']} neural_state_sha256 "
            "disagrees with Dawn's neural journal"
        )
    if record["parameter_epoch"] != neural[1]:
        raise DawnResidentJournalError(
            f"journal record {record['local_sequence']} parameter_epoch "
            "disagrees with Dawn's neural journal"
        )
    expected_reads = authority.completed_reads_at(revision)
    if record["completed_reads"] != expected_reads:
        raise DawnResidentJournalError(
            f"journal record {record['local_sequence']} completed_reads "
            "disagrees with Dawn's ordered covered reads"
        )
    if row["kind"] == "material":
        boundary = _material_operation_boundary(
            authority, receipt["session_operation"]
        )
        if revision != boundary:
            raise DawnResidentJournalError(
                f"journal record {record['local_sequence']} revision is not "
                "Dawn's committed material boundary"
            )


class _DawnCursorBindings:
    """Identity lookups derived once from Dawn's final committed cursor."""

    def __init__(self, cursor: Mapping[str, Any]) -> None:
        operations = cursor.get("operations")
        actors = cursor.get("actors")
        decisions = cursor.get("decisions")
        covered = cursor.get("covered")
        if (
            type(operations) is not dict
            or type(actors) is not dict
            or type(decisions) is not dict
            or type(covered) is not list
        ):
            raise DawnResidentJournalError("Dawn cursor indexes are invalid")
        self.operations = operations
        self.decisions = decisions
        segments: dict[str, tuple[str, str, int]] = {}
        for actor in actors.values():
            if type(actor) is not dict:
                raise DawnResidentJournalError("Dawn actor cursor entry is invalid")
            decision_id = actor.get("decision_id")
            actor_segments = actor.get("segments")
            if (
                type(decision_id) is not str
                or not decision_id
                or type(actor_segments) is not dict
            ):
                raise DawnResidentJournalError("Dawn actor cursor entry is invalid")
            for segment_id, segment in actor_segments.items():
                if type(segment_id) is not str or type(segment) is not dict:
                    raise DawnResidentJournalError(
                        "Dawn actor segment cursor entry is invalid"
                    )
                prefix = segment.get("prefix")
                tokens = segment.get("tokens")
                if type(prefix) is not str or not prefix or type(tokens) is not list:
                    raise DawnResidentJournalError(
                        "Dawn actor segment identity is invalid"
                    )
                previous_segment = segments.get(segment_id)
                value = (decision_id, prefix, len(tokens))
                if previous_segment is not None and previous_segment != value:
                    raise DawnResidentJournalError(
                        "Dawn actor segment identity is duplicated"
                    )
                segments[segment_id] = value
        self.segments = segments
        covered_ids: set[str] = set()
        zero_views: dict[str, str] = {}
        for entry in covered:
            if type(entry) is not dict:
                raise DawnResidentJournalError("Dawn covered read entry is invalid")
            read_event_id = entry.get("read_event_id")
            operation_id = entry.get("operation_id")
            if (
                type(read_event_id) is not str
                or not read_event_id
                or type(operation_id) is not str
                or not operation_id
            ):
                raise DawnResidentJournalError("Dawn covered read identity is invalid")
            operation = operations.get(operation_id)
            if (
                type(operation) is not dict
                or operation.get("complete") is not True
                or operation.get("event_id") != read_event_id
            ):
                raise DawnResidentJournalError(
                    "Dawn covered read lacks its completed operation"
                )
            covered_ids.add(read_event_id)
            if operation.get("token_offset") == 0:
                view_id = operation.get("view_id")
                if type(view_id) is str and view_id:
                    zero_views[view_id] = read_event_id
        self.covered_ids = frozenset(covered_ids)
        self.zero_views = zero_views

    def event_segment(self, event_id: str) -> tuple[str, str, int] | None:
        segment_id = "event/" + hashlib.sha256(event_id.encode("utf-8")).hexdigest()
        return self.segments.get(segment_id)


class _NeuralEventWalker:
    """Forward-only validator for Dawn's ordered neural journal rows."""

    def __init__(
        self,
        rows: Any,
        bindings: _DawnCursorBindings,
        expected_head: int,
    ) -> None:
        self._rows = iter(rows)
        self._bindings = bindings
        self._expected_head = expected_head
        self._expected_revision = 0
        self.completed_reads = 0
        self._completed_ids: set[str] = set()
        self.current_revision = -1
        self.current_digest = ""
        self.current_epoch = -1
        self.current_events: list[dict[str, Any]] = []
        self.previous_digest = ""
        if not self.advance():
            raise DawnResidentJournalError("Dawn neural journal lacks revision zero")

    def _apply_row(self, row: Mapping[str, Any]) -> None:
        revision = row.get("revision")
        digest = row.get("state_digest")
        epoch = row.get("parameter_epoch")
        transition_raw = row.get("transition_json")
        if (
            type(revision) is not int
            or revision != self._expected_revision
            or not _is_sha256_text(digest)
            or type(epoch) is not int
            or epoch < 0
            or type(transition_raw) is not str
        ):
            raise DawnResidentJournalError(
                "Dawn neural journal row fields are invalid or non-contiguous"
            )
        try:
            transition = _strict_json_loads(transition_raw)
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
            raise DawnResidentJournalError(
                "Dawn neural journal transition is invalid JSON"
            ) from exc
        if type(transition) is not dict or type(transition.get("events")) is not list:
            raise DawnResidentJournalError(
                "Dawn neural journal transition schema is invalid"
            )
        events: list[dict[str, Any]] = []
        for raw_event in transition["events"]:
            if (
                type(raw_event) is not dict
                or type(raw_event.get("operation")) is not str
                or type(raw_event.get("payload")) is not dict
            ):
                raise DawnResidentJournalError(
                    "Dawn neural journal transition event is invalid"
                )
            events.append(raw_event)
            operation = raw_event["operation"]
            payload = raw_event["payload"]
            if operation == "core_agent":
                kwargs = payload.get("kwargs")
                tokens = payload.get("tokens")
                if type(kwargs) is not dict or type(tokens) is not list:
                    raise DawnResidentJournalError(
                        "Dawn core_agent transition lacks tokens or kwargs"
                    )
                event_id = kwargs.get("event_id")
                offset = kwargs.get("offset")
                total_tokens = kwargs.get("total_tokens")
                if (
                    type(event_id) is str
                    and type(offset) is int
                    and offset >= 0
                    and type(total_tokens) is int
                    and total_tokens >= 0
                    and event_id in self._bindings.covered_ids
                    and event_id not in self._completed_ids
                    and offset + len(tokens) >= total_tokens
                ):
                    self._completed_ids.add(event_id)
                    self.completed_reads += 1
            elif operation == "begin_source":
                view_id = payload.get("view_id")
                if type(view_id) is str:
                    read_event_id = self._bindings.zero_views.get(view_id)
                    if (
                        read_event_id is not None
                        and read_event_id not in self._completed_ids
                    ):
                        self._completed_ids.add(read_event_id)
                        self.completed_reads += 1
        self.previous_digest = self.current_digest
        self.current_revision = revision
        self.current_digest = digest
        self.current_epoch = epoch
        self.current_events = events
        self._expected_revision = revision + 1

    def advance(self) -> bool:
        try:
            raw = next(self._rows)
        except StopIteration:
            return False
        if type(raw) is not dict:
            raise DawnResidentJournalError(
                "Dawn neural journal stream row is invalid"
            )
        self._apply_row(raw)
        return True

    def scan_until(
        self,
        predicate: Callable[[Mapping[str, Any], list[dict[str, Any]]], bool],
        *,
        label: str,
    ) -> dict[str, Any]:
        while self.advance():
            if predicate(self._row(), self.current_events):
                return self._row()
        raise DawnResidentJournalError(
            f"cannot uniquely bind Dawn event to neural {label}"
        )

    def require_next_empty(self, *, label: str) -> dict[str, Any]:
        previous_revision = self.current_revision
        previous_digest = self.current_digest
        previous_epoch = self.current_epoch
        if not self.advance():
            raise DawnResidentJournalError(
                f"cannot uniquely bind Dawn {label}: missing cursor commit"
            )
        if (
            self.current_revision != previous_revision + 1
            or self.current_events
            or self.current_digest != previous_digest
            or self.current_epoch != previous_epoch
        ):
            raise DawnResidentJournalError(
                f"cannot uniquely bind Dawn {label}: expected one pure cursor commit"
            )
        return self._row()

    def _row(self) -> dict[str, Any]:
        return {
            "revision": self.current_revision,
            "state_digest": self.current_digest,
            "parameter_epoch": self.current_epoch,
        }

    def drain(self, *, allow_remaining: bool) -> None:
        remaining = 0
        while self.advance():
            remaining += 1
        if self.current_revision != self._expected_head:
            raise DawnResidentJournalError(
                "Dawn neural journal final revision disagrees with its cursor"
            )
        if self._completed_ids != self._bindings.covered_ids:
            raise DawnResidentJournalError(
                "Dawn completed read boundaries cannot be reconstructed from "
                "the neural journal"
            )
        if remaining and not allow_remaining:
            raise DawnResidentJournalError(
                "Dawn neural journal has revisions not owned by a committed receipt"
            )


def _parse_dawn_event_row(
    row: Mapping[str, Any], *, expected_sequence: int
) -> dict[str, Any]:
    sequence = row.get("sequence")
    event_id = row.get("event_id")
    kind = row.get("kind")
    started_at = row.get("started_at")
    if (
        type(sequence) is not int
        or sequence != expected_sequence
        or type(event_id) is not str
        or not event_id
        or kind not in ("material", "wake")
    ):
        raise DawnResidentJournalError(
            "Dawn event sequence, identity, or kind is invalid"
        )
    if started_at is not None and (
        type(started_at) not in (int, float)
        or not math.isfinite(float(started_at))
    ):
        raise DawnResidentJournalError("Dawn event started_at is invalid")
    runtime_context_raw = row.get("runtime_context")
    runtime_context: dict[str, Any] = {}
    if runtime_context_raw is not None:
        if type(runtime_context_raw) is not str:
            raise DawnResidentJournalError("Dawn runtime context is not text")
        try:
            parsed_context = _strict_json_loads(runtime_context_raw)
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
            raise DawnResidentJournalError(
                "Dawn runtime context is invalid JSON"
            ) from exc
        if type(parsed_context) is not dict:
            raise DawnResidentJournalError("Dawn runtime context is invalid")
        runtime_context = parsed_context
    receipt_raw = row.get("receipt")
    if receipt_raw is None:
        return {
            "sequence": sequence,
            "event_id": event_id,
            "kind": kind,
            "started_at": started_at,
            "receipt": None,
            "runtime_context": runtime_context,
        }
    if type(receipt_raw) is not str:
        raise DawnResidentJournalError("Dawn receipt is not text")
    try:
        receipt = _strict_json_loads(receipt_raw)
    except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
        raise DawnResidentJournalError(
            f"Dawn receipt for event {event_id} is not valid JSON"
        ) from exc
    if type(receipt) is not dict:
        raise DawnResidentJournalError("Dawn receipt is not an object")
    if receipt.get("event_id") != event_id or receipt.get("kind") != kind:
        raise DawnResidentJournalError(
            "Dawn receipt identity disagrees with its event row"
        )
    operation = receipt.get("session_operation")
    expected_operation = (
        "local-harness/" + hashlib.sha256(event_id.encode("utf-8")).hexdigest()
    )
    if operation != expected_operation:
        raise DawnResidentJournalError(
            "Dawn receipt session_operation is not bound to its event identity"
        )
    _receipt_result_fields(receipt, f"Dawn receipt {event_id}")
    successor = receipt.get("successor_event_id")
    if successor is not None and type(successor) is not str:
        raise DawnResidentJournalError(
            "Dawn receipt successor_event_id is invalid"
        )
    receipt_sha256 = hashlib.sha256(receipt_raw.encode("utf-8")).hexdigest()
    return {
        "sequence": sequence,
        "event_id": event_id,
        "kind": kind,
        "started_at": started_at,
        "receipt": receipt,
        "receipt_sha256": receipt_sha256,
        "runtime_context": runtime_context,
    }


def _core_agent_completes(
    event: Mapping[str, Any], *, read_event_id: str
) -> bool:
    if event.get("operation") != "core_agent":
        return False
    payload = event.get("payload")
    if type(payload) is not dict:
        return False
    kwargs = payload.get("kwargs")
    tokens = payload.get("tokens")
    if type(kwargs) is not dict or type(tokens) is not list:
        return False
    return (
        kwargs.get("event_id") == read_event_id
        and type(kwargs.get("offset")) is int
        and type(kwargs.get("total_tokens")) is int
        and kwargs["offset"] + len(tokens) >= kwargs["total_tokens"]
    )


def _bind_event_to_neural_boundary(
    walker: _NeuralEventWalker,
    event: Mapping[str, Any],
    bindings: _DawnCursorBindings,
    *,
    previous_boundary: int,
) -> dict[str, Any]:
    receipt = event["receipt"]
    result_status, _ = _receipt_result_fields(
        receipt, f"Dawn receipt {event['event_id']}"
    )
    if event["kind"] == "material":
        operation = bindings.operations.get(receipt["session_operation"])
        if (
            type(operation) is not dict
            or operation.get("complete") is not True
            or type(operation.get("event_id")) is not str
            or type(operation.get("view_id")) is not str
        ):
            raise DawnResidentJournalError(
                "Dawn material receipt lacks a completed source operation"
            )
        read_event_id = operation["event_id"]
        view_id = operation["view_id"]
        token_offset = operation.get("token_offset")
        if type(token_offset) is not int or token_offset < 0:
            raise DawnResidentJournalError(
                "Dawn material operation token offset is invalid"
            )
        if token_offset == 0:
            boundary = walker.scan_until(
                lambda _row, events: any(
                    item["operation"] == "begin_source"
                    and item["payload"].get("view_id") == view_id
                    for item in events
                ),
                label="material source start",
            )
        else:
            boundary = walker.scan_until(
                lambda _row, events: any(
                    _core_agent_completes(item, read_event_id=read_event_id)
                    for item in events
                ),
                label="material read completion",
            )
        if boundary["revision"] <= previous_boundary:
            raise DawnResidentJournalError(
                "Dawn material receipt boundary is duplicated or reversed"
            )
        return boundary

    segment = bindings.event_segment(event["event_id"])
    context_decision = event["runtime_context"].get("decision_id")
    if context_decision is not None and (
        type(context_decision) is not str or not context_decision
    ):
        raise DawnResidentJournalError(
            "Dawn runtime context decision_id is invalid"
        )
    if segment is not None:
        decision_id, actor_prefix, actor_token_count = segment
        if context_decision is not None and context_decision != decision_id:
            raise DawnResidentJournalError(
                "Dawn actor segment and runtime context disagree on decision_id"
            )
    else:
        decision_id = context_decision or receipt["session_operation"]
        actor_prefix = None
        actor_token_count = 0

    actor_boundary: dict[str, Any] | None = None
    if actor_prefix is not None:
        last_seen_index = -1

        def actor_complete(
            _row: Mapping[str, Any], events: list[dict[str, Any]]
        ) -> bool:
            nonlocal last_seen_index
            for item in events:
                if item.get("operation") != "core":
                    continue
                payload = item.get("payload")
                kwargs = payload.get("kwargs") if type(payload) is dict else None
                event_id_value = (
                    kwargs.get("event_id") if type(kwargs) is dict else None
                )
                if type(event_id_value) is not str:
                    continue
                prefix = actor_prefix + "/"
                if not event_id_value.startswith(prefix):
                    continue
                suffix = event_id_value[len(prefix):]
                if suffix.isdecimal():
                    last_seen_index = max(last_seen_index, int(suffix))
            return last_seen_index >= actor_token_count - 1

        actor_boundary = walker.scan_until(
            actor_complete,
            label="actor segment boundary",
        )

    if result_status == "actor_partial":
        if actor_boundary is None:
            raise DawnResidentJournalError(
                "Dawn actor_partial receipt lacks its actor segment boundary"
            )
        boundary = actor_boundary
    elif result_status == "internal_successor":
        boundary = walker.scan_until(
            lambda _row, events: any(
                item.get("operation") == "agent_tick" for item in events
            ),
            label="internal successor tick",
        )
    elif result_status == "read_complete":
        read_operation = bindings.operations.get(decision_id + "/read")
        if (
            type(read_operation) is not dict
            or read_operation.get("complete") is not True
            or type(read_operation.get("event_id")) is not str
        ):
            raise DawnResidentJournalError(
                "Dawn wake read_complete receipt lacks its source operation"
            )
        read_event_id = read_operation["event_id"]
        walker.scan_until(
            lambda _row, events: any(
                _core_agent_completes(item, read_event_id=read_event_id)
                for item in events
            ),
            label="wake read completion",
        )
        boundary = walker.require_next_empty(label="wake read result")
    elif result_status in ("invalid_actor_text", "scope_required"):
        failure_operation = bindings.operations.get(
            decision_id + "/delivery/failure"
        )
        if (
            type(failure_operation) is not dict
            or failure_operation.get("complete") is not True
            or type(failure_operation.get("event_id")) is not str
        ):
            raise DawnResidentJournalError(
                "Dawn failed action lacks its public failure read"
            )
        read_event_id = failure_operation["event_id"]
        walker.scan_until(
            lambda _row, events: any(
                _core_agent_completes(item, read_event_id=read_event_id)
                for item in events
            ),
            label="failed action observation",
        )
        boundary = walker.require_next_empty(label="failed action result")
    elif result_status in (
        "local_expression_artifact",
        "DEFER",
        "needs_actor_text",
        "needs_query_actor",
        "needs_actor_completion",
    ):
        if actor_boundary is not None:
            boundary = walker.require_next_empty(label="actor action result")
        elif result_status in ("DEFER", "local_expression_artifact"):
            walker.require_next_empty(label="decision choice cursor")
            boundary = walker.require_next_empty(label="deferred decision result")
        else:
            raise DawnResidentJournalError(
                "Dawn wake receipt has no uniquely attributable neural boundary"
            )
    elif result_status == "selector_rejects_all":
        if actor_boundary is not None:
            boundary = walker.require_next_empty(label="selector result")
        else:
            walker.require_next_empty(label="selector choice cursor")
            boundary = walker.require_next_empty(label="selector result")
    elif result_status == "catalog":
        metadata_operation = bindings.operations.get(
            decision_id + "/delivery/metadata"
        )
        if (
            type(metadata_operation) is not dict
            or metadata_operation.get("complete") is not True
            or type(metadata_operation.get("event_id")) is not str
        ):
            raise DawnResidentJournalError(
                "Dawn catalog receipt lacks its delivery operation"
            )
        read_event_id = metadata_operation["event_id"]
        walker.scan_until(
            lambda _row, events: any(
                _core_agent_completes(item, read_event_id=read_event_id)
                for item in events
            ),
            label="catalog delivery",
        )
        boundary = walker.require_next_empty(label="catalog result")
    else:
        raise DawnResidentJournalError(
            "Dawn wake receipt cannot be uniquely bound to one neural post-state: "
            + str(result_status)
        )
    if boundary["revision"] <= previous_boundary:
        raise DawnResidentJournalError(
            "Dawn committed receipt boundary is duplicated, jumped, or reversed"
        )
    return boundary


def _validate_record_at_boundary(
    record: Mapping[str, Any],
    *,
    event: Mapping[str, Any],
    boundary: Mapping[str, Any],
    completed_reads: int,
    previous_head: int,
) -> None:
    receipt = event["receipt"]
    status, sleep_requested = _receipt_result_fields(
        receipt, f"Dawn receipt {event['event_id']}"
    )
    boundary_revision = boundary["revision"]
    if previous_head >= boundary_revision:
        raise DawnResidentJournalError(
            f"journal record {record['local_sequence']} does not advance beyond "
            "the previously applied Dawn neural head"
        )
    # A recovery step applies a receipt whose neural commit already existed in
    # Dawn before this journal write.  Its recorded previous head is therefore
    # the committed boundary itself; ordinary steps advance from the prior
    # journal record's head.  The journal validator requires these two fields
    # to agree with recovery_step/neural_advanced, so this accepts exactly the
    # two canonical transitions determined by the Dawn receipt boundary.
    expected_previous_head = (
        boundary_revision if record["recovery_step"] else previous_head
    )
    expected = {
        "local_sequence": record["local_sequence"],
        "event_id": event["event_id"],
        "kind": event["kind"],
        "session_revision": boundary_revision,
        "neural_head_revision": boundary_revision,
        "applied_step_revision": record["local_sequence"],
        "previous_neural_head_revision": expected_previous_head,
        "session_operation": receipt["session_operation"],
        "dawn_receipt_sha256": event["receipt_sha256"],
        "neural_state_sha256": boundary["state_digest"],
        "parameter_epoch": boundary["parameter_epoch"],
        "completed_reads": completed_reads,
        "sleep_requested": sleep_requested,
        "result_status": status,
    }
    for name, value in expected.items():
        if record.get(name) != value:
            raise DawnResidentJournalError(
                f"journal record {record['local_sequence']} {name} disagrees "
                "with Dawn's unique committed receipt boundary"
            )


def _reconcile_journal_with_dawn(
    journal: DawnResidentJournal,
    authority: _DawnAuthority,
) -> bool:
    """Validate journal against Dawn using bounded forward-only cursors."""

    if authority.committed is not None:
        return _reconcile_legacy_authority(journal, authority)
    if (
        authority.event_rows_factory is None
        or authority.neural_table_rows_factory is None
        or authority.cursor is None
    ):
        raise DawnResidentJournalError("Dawn authority cursors are unavailable")
    bindings = _DawnCursorBindings(authority.cursor)
    walker = _NeuralEventWalker(
        authority.neural_table_rows_factory(),
        bindings,
        authority.head_revision,
    )
    records_iter = iter(_iter_resident_journal_records(journal.path))
    record_count = 0
    previous_journal_head = 0
    expected_sequence = 1
    committed_seen = 0
    active_seen = False
    last_boundary = 0
    missing: tuple[dict[str, Any], dict[str, Any], int] | None = None
    for raw_row in authority.event_rows_factory():
        event = _parse_dawn_event_row(
            raw_row, expected_sequence=expected_sequence
        )
        expected_sequence += 1
        if event["started_at"] is not None and event["receipt"] is None:
            if active_seen:
                raise DawnResidentJournalError(
                    "Dawn has more than one active uncommitted event"
                )
            active_seen = True
            continue
        if event["receipt"] is None:
            continue
        if active_seen:
            raise DawnResidentJournalError(
                "Dawn committed a receipt after an active uncommitted event"
            )
        committed_seen += 1
        boundary = _bind_event_to_neural_boundary(
            walker,
            event,
            bindings,
            previous_boundary=last_boundary,
        )
        last_boundary = boundary["revision"]
        record = next(records_iter, None)
        if record is None:
            if missing is not None:
                raise DawnResidentJournalError(
                    "resident journal is missing more than one Dawn committed receipt"
                )
            missing = (event, boundary, walker.completed_reads)
            continue
        _validate_record_at_boundary(
            record,
            event=event,
            boundary=boundary,
            completed_reads=walker.completed_reads,
            previous_head=previous_journal_head,
        )
        previous_journal_head = record["neural_head_revision"]
        record_count += 1
    if next(records_iter, None) is not None:
        raise DawnResidentJournalError(
            "resident journal contains records ahead of Dawn's committed receipts"
        )
    if record_count != journal.count:
        raise DawnResidentJournalError(
            "resident journal scan disagrees with its recovered record count"
        )
    if committed_seen != authority.committed_count:
        raise DawnResidentJournalError(
            "Dawn committed receipt count disagrees with its event stream"
        )
    walker.drain(allow_remaining=authority.active)
    if not authority.active and walker.current_revision != last_boundary:
        raise DawnResidentJournalError(
            "Dawn neural head has uncommitted revisions without an active event"
        )
    if authority.active and walker.current_revision < last_boundary:
        raise DawnResidentJournalError(
            "Dawn active event neural state regressed behind committed receipts"
        )
    if missing is not None:
        if authority.active:
            raise DawnResidentJournalError(
                "resident journal is missing a receipt while a later Dawn "
                "event remains active; the recovery boundary is not unique"
            )
        event, boundary, completed_reads = missing
        status, sleep_requested = _receipt_result_fields(
            event["receipt"], f"Dawn receipt {event['event_id']}"
        )
        journal.append_step(
            event_id=event["event_id"],
            kind=event["kind"],
            session_revision=boundary["revision"],
            neural_state_sha256=boundary["state_digest"],
            parameter_epoch=boundary["parameter_epoch"],
            completed_reads=completed_reads,
            sleep_requested=sleep_requested,
            result_status=status,
            previous_neural_head_revision=previous_journal_head,
            session_operation=event["receipt"]["session_operation"],
            dawn_receipt_sha256=event["receipt_sha256"],
            recovery_step=boundary["revision"] <= previous_journal_head,
        )
        return True
    return False


def _reconcile_legacy_authority(
    journal: DawnResidentJournal,
    authority: _DawnAuthority,
) -> bool:
    """Validate every durable journal record against Dawn and close one gap.

    Dawn commits its harness receipt before this external journal can fsync.
    A kill in that window leaves exactly one committed receipt after the
    journal prefix and no active dispatch.  Only then, and only when the
    current committed post-state uniquely determines every record field, one
    recovery record is appended.  Any other difference preserves the files
    and raises DawnResidentJournalError.
    """

    committed = authority.committed
    records_iter = iter(_iter_resident_journal_records(journal.path))
    count = 0
    previous_head = 0
    for index in range(len(committed)):
        record = next(records_iter, None)
        if record is None:
            break
        _validate_record_against_authority(record, index=index, authority=authority)
        count += 1
        previous_head = record["neural_head_revision"]
    if next(records_iter, None) is not None:
        raise DawnResidentJournalError(
            "resident journal is ahead of Dawn's committed receipts"
        )
    if count != journal.count:
        raise DawnResidentJournalError(
            "resident journal scan disagrees with its recovered record count"
        )
    if count < len(committed) - 1:
        raise DawnResidentJournalError(
            "resident journal is missing more than one Dawn committed receipt: "
            f"journal={count}, dawn={len(committed)}"
        )

    if count == len(committed):
        if authority.active:
            if authority.head_revision < previous_head:
                raise DawnResidentJournalError(
                    "Dawn neural head regressed behind the journal prefix"
                )
            return False
        if authority.head_revision != previous_head:
            raise DawnResidentJournalError(
                "journal tail revision disagrees with Dawn's committed neural "
                f"head: journal={previous_head}, dawn={authority.head_revision}"
            )
        return False

    # Exactly one committed receipt is missing from the journal.
    if authority.active:
        raise DawnResidentJournalError(
            "resident journal is missing a receipt while another Dawn event "
            "is active; the post-state is not unique"
        )
    row, receipt, receipt_sha256 = committed[-1]
    status, sleep_requested = _receipt_result_fields(
        receipt, f"Dawn receipt {row['event_id']}"
    )
    head = authority.head_revision
    if head <= previous_head:
        raise DawnResidentJournalError(
            "missing Dawn receipt cannot be uniquely placed after the journal "
            "because no new neural revision was committed"
        )
    if row["kind"] == "material":
        boundary = _material_operation_boundary(
            authority, receipt["session_operation"]
        )
        if boundary != head:
            raise DawnResidentJournalError(
                "missing Dawn material receipt is not the current committed "
                "neural boundary"
            )
    journal.append_step(
        event_id=row["event_id"],
        kind=row["kind"],
        session_revision=head,
        neural_state_sha256=authority.head_state_digest,
        parameter_epoch=authority.head_parameter_epoch,
        completed_reads=authority.completed_reads_at(head),
        sleep_requested=sleep_requested,
        result_status=status,
        previous_neural_head_revision=previous_head,
        session_operation=receipt["session_operation"],
        dawn_receipt_sha256=receipt_sha256,
        recovery_step=head <= previous_head,
    )
    return True


def _state_object(
    session: Any, journal: DawnResidentJournal, digest_fn: Any
) -> dict[str, Any]:
    cursor = session.cursor
    head_revision = cursor["revision"]
    applied_neural_head = (
        0
        if journal.last_record is None
        else journal.last_record["neural_head_revision"]
    )
    return {
        "local_sequence": journal.count,
        "applied_step_revision": journal.count,
        "applied_neural_head_revision": applied_neural_head,
        "session_revision": head_revision,
        "neural_head_revision": head_revision,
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


def _dawn_receipt_sha256(receipt: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        dict(receipt), ensure_ascii=False, sort_keys=True, allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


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
    fault_point: str | None = None,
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

    def injected_fault(point: str) -> None:
        if fault_point is not None and point == fault_point:
            raise RuntimeError(f"injected Dawn fault at {point}")

    session_root = workspace / "session"
    archive_root = workspace / "archive"
    if fault_point == "after_checkpoint_hardlink_before_pending_unlink":
        original_link = os.link
        generation_root = session_root / "generations"

        def crash_after_generation_link(source: Any, target: Any, *args: Any, **kwargs: Any) -> Any:
            result = original_link(source, target, *args, **kwargs)
            source_path = Path(source)
            target_path = Path(target)
            if (
                source_path.parent == generation_root
                and target_path.parent == generation_root
                and _PENDING_GENERATION_RE.fullmatch(source_path.name) is not None
                and _GENERATION_RE.fullmatch(target_path.name) is not None
            ):
                os._exit(70)
            return result

        os.link = crash_after_generation_link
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
                fault=injected_fault if fault_point is not None else None,
            )
        )

        authority = _load_dawn_authority(runtime, session)
        pending = _pending_sleep_requests(runtime)
        recovered_record = _reconcile_journal_with_dawn(journal, authority)
        fresh = authority.event_count == 0 and journal.count == 0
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
                "actor_segment_tokens": actor_segment_tokens,
                "timestamp": _utc_timestamp(),
            },
        )

        def emit_stopped(reason: str) -> None:
            current = _state_object(session, journal, stream_state_digest)
            _write_protocol_line(
                protocol_out,
                {
                    "schema": PROTOCOL_SCHEMA,
                    "type": "stopped",
                    "reason": reason,
                    "state": current,
                    "timestamp": _utc_timestamp(),
                },
            )

        if stop_file.exists():
            emit_stopped("stop_file")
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
            emit_stopped("sleep_blocked")
            return

        steps_this_run = 0
        applied_neural_head_before_resume = (
            0
            if journal.last_record is None
            else journal.last_record["neural_head_revision"]
        )
        active_neural_recovery = (
            authority.active
            and authority.head_revision > applied_neural_head_before_resume
        )
        while True:
            if max_events is not None and steps_this_run >= max_events:
                emit_stopped("max_events")
                return
            if stop_file.exists():
                emit_stopped("stop_file")
                return

            previous_head = (
                0
                if journal.last_record is None
                else journal.last_record["neural_head_revision"]
            )
            receipt = await runtime.run_next()
            state = _state_object(session, journal, stream_state_digest)
            pending = _pending_sleep_requests(runtime)
            status, receipt_sleep = _receipt_result_fields(
                receipt, "Dawn runtime receipt"
            )
            sleep_requested = receipt_sleep or bool(pending)
            recovery_step = (
                steps_this_run == 0
                and active_neural_recovery
                and receipt.get("event_id") == authority.active_event_id
                and state["neural_head_revision"] == authority.head_revision
            )
            previous_neural_head = (
                authority.head_revision if recovery_step else previous_head
            )
            record = journal.append_step(
                event_id=receipt["event_id"],
                kind=receipt["kind"],
                session_revision=state["neural_head_revision"],
                neural_state_sha256=state["neural_state_sha256"],
                parameter_epoch=state["parameter_epoch"],
                completed_reads=state["completed_reads"],
                sleep_requested=sleep_requested,
                result_status=status,
                previous_neural_head_revision=previous_neural_head,
                session_operation=receipt["session_operation"],
                dawn_receipt_sha256=_dawn_receipt_sha256(receipt),
                recovery_step=recovery_step,
            )
            state["local_sequence"] = journal.count
            state["applied_step_revision"] = journal.count
            state["applied_neural_head_revision"] = record["neural_head_revision"]
            result = receipt.get("result") if type(receipt.get("result")) is dict else {}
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

            if receipt_sleep or pending:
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
                emit_stopped("sleep_blocked")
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
    parser.add_argument(
        "--fault-point",
        default=None,
        choices=(
            "after_neural_before_runtime_commit",
            "after_runtime_commit",
            "after_checkpoint_hardlink_before_pending_unlink",
        ),
        help="Test-only deterministic Dawn fault injection point.",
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
    fault_point = getattr(args, "fault_point", None)
    if fault_point not in (
        None,
        "after_neural_before_runtime_commit",
        "after_runtime_commit",
        "after_checkpoint_hardlink_before_pending_unlink",
    ):
        raise DawnResidentValidationError("fault_point is invalid")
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
    workspace = validate_resident_workspace(
        args.workspace,
        dawn_root,
        stop_file=args.stop_file,
        create=True,
    )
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

    with DawnResidentWorkspaceLock(lock_path) as workspace_lock:
        allowed_stop_name = stop_file.name if stop_file.parent == workspace else None
        _ensure_owned_workspace(
            workspace,
            workspace_lock,
            allowed_stop_name=allowed_stop_name,
        )
        _validate_child_workspace_entries(workspace)
        with DawnResidentJournal.open(
            journal_path, recovery_lock=workspace_lock
        ) as journal:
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
                    fault_point=fault_point,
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
    except Exception as exc:  # noqa: BLE001 - child process boundary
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
    fault_point: str | None = None


class _ResidentLaunchControl:
    """Coordinate explicit termination across a pending launch and its session."""

    def __init__(self) -> None:
        self._cond = threading.Condition(threading.Lock())
        self._termination_requested = False
        self._pending_owner = False
        self._pending_reap_in_progress = False
        self._raw_reaped = False
        self._handoff_ready = False
        self._returncode: int | None = None
        self._session: DawnResidentSession | None = None
        self.reclaim_lock = threading.Lock()

    @property
    def termination_requested(self) -> bool:
        with self._cond:
            return self._termination_requested

    @property
    def session(self) -> DawnResidentSession | None:
        with self._cond:
            return self._session

    @property
    def raw_reaped(self) -> bool:
        with self._cond:
            return self._raw_reaped

    def attach_session(self, session: DawnResidentSession) -> None:
        with self._cond:
            self._session = session

    def detach_session(self, session: DawnResidentSession) -> None:
        with self._cond:
            if self._session is session:
                self._session = None

    def request_termination(self) -> None:
        with self._cond:
            self._termination_requested = True
            self._cond.notify_all()

    def begin_pending_reclaim(self) -> bool:
        with self._cond:
            if self._session is not None:
                return False
            self._termination_requested = True
            self._pending_owner = True
            self._pending_reap_in_progress = True
            self._cond.notify_all()
            return True

    def complete_pending_reclaim(self, returncode: int) -> None:
        with self._cond:
            self._pending_reap_in_progress = False
            self._raw_reaped = True
            self._returncode = returncode
            self._cond.notify_all()

    def abandon_pending_reclaim(self) -> None:
        with self._cond:
            self._pending_reap_in_progress = False
            self._pending_owner = False
            self._cond.notify_all()

    def handoff_pending_owner(self) -> None:
        with self._cond:
            if self._pending_owner and self._raw_reaped:
                self._handoff_ready = True
                self._cond.notify_all()

    def await_termination_adoption(
        self, *, handoff: bool = False
    ) -> tuple[bool, int | None]:
        with self._cond:
            while self._pending_reap_in_progress and not self._raw_reaped:
                self._cond.wait()
            if self._raw_reaped:
                if handoff:
                    self._handoff_ready = True
                    self._cond.notify_all()
                while self._pending_owner and not self._handoff_ready:
                    self._cond.wait()
                return True, self._returncode
            self._pending_owner = False
            return False, None


_SAFE_CHILD_ENV_KEYS = (
    "SYSTEMROOT",
    "SYSTEMDRIVE",
    "WINDIR",
    "COMSPEC",
    "PATHEXT",
    "TEMP",
    "TMP",
    "TMPDIR",
    "USERPROFILE",
    "HOME",
    "APPDATA",
    "LOCALAPPDATA",
    "PROGRAMDATA",
    "PROGRAMFILES",
    "PROGRAMFILES(X86)",
    "COMMONPROGRAMFILES",
    "NUMBER_OF_PROCESSORS",
    "PROCESSOR_ARCHITECTURE",
    "OS",
    "LANG",
    "LC_ALL",
)


def _child_environment(python_executable: Path) -> dict[str, str]:
    environment: dict[str, str] = {}
    for key in _SAFE_CHILD_ENV_KEYS:
        value = os.environ.get(key)
        if value:
            environment[key] = value
    python_dir = str(python_executable.parent)
    existing_path = os.environ.get("PATH", "")
    environment["PATH"] = (
        python_dir + os.pathsep + existing_path if existing_path else python_dir
    )
    environment.update(
        {
            "CUDA_VISIBLE_DEVICES": "",
            "OMP_NUM_THREADS": "1",
            "MKL_NUM_THREADS": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1",
            "PYTHONUTF8": "1",
            "PYTHONIOENCODING": "utf-8",
        }
    )
    return environment


class DawnResidentSession:
    """Live supervised child stream with an independent lifecycle owner."""

    def __init__(
        self,
        supervisor: DawnResidentSupervisor,
        process: subprocess.Popen[bytes],
        plan: _ChildLaunchPlan,
        *,
        workspace: Path,
        stop_file: Path,
        total_timeout: float | None,
        idle_timeout: float,
        stop_event: threading.Event | None,
        cancel_event: threading.Event | None,
        supervisor_lock: DawnResidentWorkspaceLock,
        validator: ResidentProtocolValidator,
        launch_token: str | None = None,
        launch_control: _ResidentLaunchControl | None = None,
    ) -> None:
        self._supervisor = supervisor
        self._process = process
        self.pid = process.pid
        self.workspace = workspace
        self.stop_file = stop_file
        self._plan = plan
        self._total_timeout = total_timeout
        self._idle_timeout = idle_timeout
        self._stop_event = stop_event
        self._cancel_event = cancel_event
        self._supervisor_lock: DawnResidentWorkspaceLock | None = supervisor_lock
        self._launch_token = launch_token
        self._launch_control = launch_control
        self._started_at = time.monotonic()
        self._last_activity = self._started_at
        self._total_deadline = (
            None if total_timeout is None else self._started_at + total_timeout
        )
        self._cond = threading.Condition(threading.RLock())
        self._completion_lock = threading.RLock()
        self._reap_lock = threading.RLock()
        self._queue: deque[dict[str, Any]] = deque()
        self._events: deque[dict[str, Any]] = deque(maxlen=MAX_RETAINED_EVENTS)
        self._queue_limit = MAX_STDOUT_QUEUE
        self._seen_events = 0
        self._events_truncated = False
        self._recovery_steps = 0
        self._stderr_bytes = bytearray()
        self._stderr_lock = threading.Lock()
        self._reader_threads: list[threading.Thread] = []
        self._monitor_thread: threading.Thread | None = None
        self._validator = validator
        self._stdout_done = False
        self._terminal_seen = False
        self._error_frame: dict[str, Any] | None = None
        self._abort_reason: str | None = None
        self._abort_message = ""
        self._terminal_exc: BaseException | None = None
        self._terminal_exc_set = False
        self._terminate_requested = threading.Event()
        self._process_reaped = False
        self._readers_reclaimed = False
        self._finalized = False
        self._returncode: int | None = None
        self._result: DawnResidentResult | None = None
        self._streams_closed = False
        self._terminate_timeout = TERMINATE_GRACE_SECONDS
        self._kill_timeout = KILL_GRACE_SECONDS
        self._reader_join_timeout = READER_JOIN_TIMEOUT
        self._reader_abort = False
        if launch_control is not None and launch_control.termination_requested:
            self._abort_reason = "terminated"
            self._terminate_requested.set()
        self._start_readers()
        if launch_control is not None:
            launch_control.attach_session(self)

    # -- readers ---------------------------------------------------------

    def _start_readers(self) -> None:
        stdout_thread = threading.Thread(
            target=self._stdout_reader_loop,
            name="dawn-resident-stdout",
            daemon=True,
        )
        stderr_thread = threading.Thread(
            target=self._stderr_reader_loop,
            name="dawn-resident-stderr",
            daemon=True,
        )
        self._reader_threads = [stdout_thread, stderr_thread]
        for thread in self._reader_threads:
            thread.start()
        self._monitor_thread = threading.Thread(
            target=self._monitor_loop,
            name="dawn-resident-lifecycle",
            daemon=True,
        )
        self._monitor_thread.start()

    def _stdout_reader_loop(self) -> None:
        stream = self._process.stdout
        buffer = bytearray()
        try:
            while True:
                chunk = stream.read(4096)
                if not chunk:
                    break
                buffer.extend(chunk)
                with self._cond:
                    self._last_activity = time.monotonic()
                while True:
                    newline_index = buffer.find(b"\n")
                    if newline_index < 0:
                        if len(buffer) > MAX_PROTOCOL_LINE_BYTES:
                            self._set_abort(
                                "protocol_error",
                                "Dawn resident exceeded the protocol line length limit",
                            )
                            return
                        break
                    line = bytes(buffer[: newline_index + 1])
                    del buffer[: newline_index + 1]
                    if len(line) > MAX_PROTOCOL_LINE_BYTES:
                        self._set_abort(
                            "protocol_error",
                            "Dawn resident exceeded the protocol line length limit",
                        )
                        return
                    if not self._ingest_line(line):
                        return
            if buffer:
                self._set_abort(
                    "protocol_error",
                    "Dawn resident sent an incomplete protocol line",
                )
                return
        except (OSError, TypeError, ValueError, DawnResidentError) as exc:
            self._set_abort(
                "protocol_error",
                "Dawn resident stdout reader failed: " + type(exc).__name__,
            )
            return
        with self._cond:
            self._stdout_done = True
            self._cond.notify_all()

    def _stderr_reader_loop(self) -> None:
        stream = self._process.stderr
        try:
            while True:
                chunk = stream.read(1024)
                if not chunk:
                    return
                with self._stderr_lock:
                    self._stderr_bytes.extend(chunk)
                    if len(self._stderr_bytes) > MAX_STDERR_BYTES:
                        del self._stderr_bytes[: len(self._stderr_bytes) - MAX_STDERR_BYTES]
        except (OSError, ValueError):
            return

    def _inherit_launch_termination_locked(self) -> None:
        control = self._launch_control
        if (
            self._abort_reason is None
            and not self._finalized
            and control is not None
            and control.termination_requested
        ):
            self._abort_reason = "terminated"
            self._terminate_requested.set()
            self._cond.notify_all()

    def _set_abort(self, reason: str, message: str = "") -> bool:
        with self._cond:
            if self._abort_reason is None and not self._finalized:
                self._abort_reason = reason
                self._abort_message = message
                self._cond.notify_all()
        return True

    def _ingest_line(self, line: bytes) -> bool:
        if line in (b"\n", b"\r\n"):
            self._set_abort(
                "protocol_error", "Dawn resident sent a blank protocol line"
            )
            return False
        try:
            parsed = _strict_json_loads(line[:-1])
        except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
            self._set_abort(
                "protocol_error",
                "Dawn resident sent invalid JSON: " + type(exc).__name__,
            )
            return False
        with self._cond:
            if self._abort_reason is not None or self._finalized:
                return False
            if self._validator.stopped is not None:
                self._abort_reason = "protocol_error"
                self._abort_message = "Dawn resident sent a frame after stopped"
                self._cond.notify_all()
                return False
            try:
                event = self._validator.accept(parsed)
            except DawnResidentProtocolError as exc:
                self._abort_reason = "protocol_error"
                self._abort_message = str(exc)
                self._cond.notify_all()
                return False
            if event["type"] == "stopped":
                self._terminal_seen = True
            if event["type"] == "error":
                self._error_frame = event
            while (
                len(self._queue) >= self._queue_limit
                and self._abort_reason is None
                and not self._finalized
            ):
                self._cond.wait(timeout=0.05)
            if self._abort_reason is not None or self._finalized:
                return False
            self._last_activity = time.monotonic()
            self._queue.append(event)
            self._seen_events += 1
            if self._seen_events > MAX_RETAINED_EVENTS:
                self._events_truncated = True
            self._events.append(event)
            if event["type"] == "step" and event.get("recovery_step") is True:
                self._recovery_steps += 1
            self._cond.notify_all()
        return True
    # -- lifecycle monitor ----------------------------------------------

    def _monitor_loop(self) -> None:
        action: str | None = None
        while True:
            with self._cond:
                if self._finalized:
                    return
                self._inherit_launch_termination_locked()
                if self._abort_reason is not None:
                    action = self._abort_reason
                    break
                now = time.monotonic()
                if self._cancel_event is not None and self._cancel_event.is_set():
                    self._abort_reason = "cancelled"
                    action = "cancelled"
                    self._cond.notify_all()
                    break
                if self._stop_event is not None and self._stop_event.is_set():
                    self._abort_reason = "stop_requested"
                    action = "stop_requested"
                    self._cond.notify_all()
                    break
                if self._total_deadline is not None and now >= self._total_deadline:
                    self._abort_reason = "timeout_total"
                    action = "timeout_total"
                    self._cond.notify_all()
                    break
                process_exited = self._process.poll() is not None
                if not process_exited and now - self._last_activity >= self._idle_timeout:
                    self._abort_reason = "timeout_idle"
                    action = "timeout_idle"
                    self._cond.notify_all()
                    break
            time.sleep(0.02)
        if action is None:
            return
        self._complete_abort()

    # -- bounded process and reader reclamation -------------------------

    def _reap_process_bounded(self) -> bool:
        with self._reap_lock:
            if self._process_reaped:
                return True
            proc = self._process
            try:
                polled = proc.poll()
            except OSError:
                polled = None
            if polled is None:
                try:
                    proc.terminate()
                except OSError:
                    pass
                try:
                    rc = proc.wait(timeout=self._terminate_timeout)
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    try:
                        rc = proc.wait(timeout=self._kill_timeout)
                    except (subprocess.TimeoutExpired, OSError):
                        return False
                except OSError:
                    return False
            else:
                try:
                    rc = proc.wait(timeout=1.0)
                except (subprocess.TimeoutExpired, OSError):
                    return False
            self._returncode = rc if rc is not None else polled
            self._process_reaped = True
            return True

    def _join_readers_bounded(self) -> list[threading.Thread]:
        deadline = time.monotonic() + self._reader_join_timeout
        for thread in self._reader_threads:
            remaining = deadline - time.monotonic()
            thread.join(timeout=max(0.0, remaining))
        alive = [thread for thread in self._reader_threads if thread.is_alive()]
        if not alive:
            self._close_streams()
        return alive

    def _close_streams(self) -> None:
        if self._streams_closed:
            return
        self._streams_closed = True
        for stream in (self._process.stdout, self._process.stderr):
            try:
                if stream is not None and not stream.closed:
                    stream.close()
            except OSError:
                pass

    def _terminate_and_reap_bounded(self) -> bool:
        with self._reap_lock:
            process_ok = self._reap_process_bounded()
            with self._cond:
                self._reader_abort = True
                self._cond.notify_all()
            if not process_ok:
                return False
            alive = self._join_readers_bounded()
            if alive:
                self._readers_reclaimed = False
                return False
            self._readers_reclaimed = True
            return True

    def _wait_process_exit_bounded(self, timeout: float) -> int | None:
        with self._reap_lock:
            if self._process_reaped:
                return self._returncode
            proc = self._process
            try:
                rc = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                return None
            except OSError:
                rc = proc.poll()
                if rc is None:
                    return None
            self._returncode = rc
            self._process_reaped = True
            return rc

    # -- public state ----------------------------------------------------

    @property
    def finished(self) -> bool:
        with self._cond:
            return self._finalized

    @property
    def reaped(self) -> bool:
        with self._cond:
            return self._process_reaped and self._readers_reclaimed and self._finalized

    @property
    def steps(self) -> tuple[dict[str, Any], ...]:
        return self._completed_steps()

    @property
    def result(self) -> DawnResidentResult | None:
        with self._cond:
            return self._result

    @property
    def ready(self) -> dict[str, Any] | None:
        with self._cond:
            return None if self._validator.ready is None else dict(self._validator.ready)

    @property
    def sleep_request(self) -> dict[str, Any] | None:
        with self._cond:
            return (
                None
                if self._validator.sleep_request is None
                else dict(self._validator.sleep_request)
            )

    def _completed_steps(self) -> tuple[dict[str, Any], ...]:
        with self._cond:
            return tuple(
                dict(event)
                for event in self._events
                if event.get("type") == "step"
            )

    def _stderr_tail(self) -> str:
        with self._stderr_lock:
            raw = bytes(self._stderr_bytes)
        return _error_detail(raw, limit=MAX_ERROR_DETAIL)

    def _current_state(self) -> dict[str, Any]:
        with self._cond:
            state = self._validator.current_state
            if state is not None:
                return dict(state)
        return {
            "local_sequence": 0,
            "applied_step_revision": 0,
            "session_revision": 0,
            "neural_head_revision": 0,
            "neural_state_sha256": None,
            "parameter_epoch": 0,
            "completed_reads": 0,
        }

    def _result_for(self, status: str) -> DawnResidentResult:
        state = self._current_state()
        with self._cond:
            ready = None if self._validator.ready is None else dict(self._validator.ready)
            sleep_request = (
                None
                if self._validator.sleep_request is None
                else dict(self._validator.sleep_request)
            )
            events = tuple(dict(event) for event in self._events)
            recovery_steps = self._recovery_steps
            events_truncated = self._events_truncated
        return DawnResidentResult(
            status=status,
            returncode=self._returncode if self._returncode is not None else -1,
            pid=self.pid,
            workspace=str(self.workspace),
            ready=ready,
            steps=self._completed_steps(),
            sleep_request=sleep_request,
            events=events,
            journal_sequence=int(state["local_sequence"]),
            session_revision=int(state["neural_head_revision"]),
            neural_state_sha256=state["neural_state_sha256"],
            stderr_tail=self._stderr_tail(),
            elapsed_ms=max(0, round((time.monotonic() - self._started_at) * 1000)),
            applied_step_revision=int(state["applied_step_revision"]),
            recovery_step_count=recovery_steps,
            events_truncated=events_truncated,
        )

    def _finalize(
        self,
        status: str,
        *,
        terminal_exception: BaseException | None | object = _UNSET,
    ) -> DawnResidentResult:
        with self._completion_lock:
            with self._cond:
                if self._finalized and self._result is not None:
                    return self._result
                if not (self._process_reaped and self._readers_reclaimed):
                    error = DawnResidentReapError(
                        "Dawn resident cannot be finalized before process and reader reclamation",
                        pid=self.pid,
                        reaped=self._process_reaped,
                        finalized=False,
                    )
                    self._terminal_exc = error
                    self._terminal_exc_set = True
                    self._cond.notify_all()
                    raise error
                result = self._result_for(status)
                self._result = result
                if terminal_exception is not _UNSET:
                    self._terminal_exc = terminal_exception
                    self._terminal_exc_set = True
                self._finalized = True
                self._cond.notify_all()
            lock = self._supervisor_lock
            self._supervisor_lock = None
            try:
                if lock is not None:
                    lock.__exit__(None, None, None)
            finally:
                self._supervisor._clear_session(self)
            return result
    # -- explicit conclusions -------------------------------------------

    def _fully_reaped(self) -> bool:
        return self._process_reaped and self._readers_reclaimed

    def _build_abort_exception(
        self, reason: str, message: str
    ) -> BaseException | None:
        reaped = self._fully_reaped()
        steps = self._completed_steps()
        if reason == "cancelled":
            return DawnResidentCancelled(
                message
                or "Dawn resident was cancelled by its parent (for example lease loss)",
                pid=self.pid,
                partial_steps=steps,
                reaped=reaped,
            )
        if reason == "timeout_total":
            return DawnResidentTimeout(
                f"Dawn resident exceeded total timeout of {self._total_timeout:g}s",
                kind="total",
                timeout_seconds=float(self._total_timeout or 0.0),
                pid=self.pid,
                partial_steps=steps,
                reaped=reaped,
            )
        if reason == "timeout_idle":
            idle_elapsed = time.monotonic() - self._last_activity
            return DawnResidentTimeout(
                f"Dawn resident was idle for {idle_elapsed:.3f}s "
                f"(limit {self._idle_timeout:g}s)",
                kind="idle",
                timeout_seconds=self._idle_timeout,
                pid=self.pid,
                partial_steps=steps,
                reaped=reaped,
            )
        if reason == "terminal_timeout":
            return DawnResidentTimeout(
                "Dawn resident did not exit after its terminal frame",
                kind="terminal",
                timeout_seconds=self._terminate_timeout,
                pid=self.pid,
                partial_steps=steps,
                reaped=reaped,
            )
        if reason == "protocol_error":
            return DawnResidentProtocolError(
                message or "Dawn resident violated the protocol",
                pid=self.pid,
                partial_steps=steps,
                reaped=reaped,
            )
        if reason in ("stop_requested", "terminated"):
            return None
        return DawnResidentProcessError(
            message or "Dawn resident failed",
            returncode=self._returncode,
            stderr_tail=self._stderr_tail(),
            child_code=None,
            pid=self.pid,
            partial_steps=steps,
            reaped=reaped,
        )

    def _status_for_reason(self, reason: str) -> str:
        if reason in ("cancelled", "stop_requested", "terminated", "protocol_error"):
            return reason
        if reason in ("timeout_total", "timeout_idle", "terminal_timeout"):
            return "timeout"
        return "process_error"

    def _complete_abort(self, *, handoff_external: bool = False) -> None:
        control = self._launch_control
        external_reaped = False
        external_returncode: int | None = None
        if control is not None:
            external_reaped, external_returncode = (
                control.await_termination_adoption(handoff=handoff_external)
            )
        with self._completion_lock:
            with self._cond:
                if self._finalized:
                    return
                reason = self._abort_reason or "terminated"
                message = self._abort_message
            if external_reaped:
                with self._reap_lock:
                    if not self._process_reaped:
                        self._returncode = external_returncode
                        self._process_reaped = True
            reaped_ok = self._terminate_and_reap_bounded()
            if not reaped_ok:
                error = DawnResidentReapError(
                    f"Dawn resident could not be fully reclaimed while aborting ({reason})",
                    pid=self.pid,
                    reaped=self._fully_reaped(),
                    finalized=False,
                )
                with self._cond:
                    self._terminal_exc = error
                    self._terminal_exc_set = True
                    self._cond.notify_all()
                return
            exception = self._build_abort_exception(reason, message)
            self._finalize(
                self._status_for_reason(reason),
                terminal_exception=exception,
            )

    def _raise_terminal_exception(self) -> None:
        with self._cond:
            exception = self._terminal_exc
        if exception is None:
            raise StopIteration
        raise exception

    def _finish_eof(self) -> None:
        with self._completion_lock:
            with self._cond:
                self._inherit_launch_termination_locked()
                if self._terminal_exc_set:
                    exception = self._terminal_exc
                    raise StopIteration if exception is None else exception
                if self._finalized:
                    raise StopIteration
                aborted = self._abort_reason is not None
            if aborted:
                self._complete_abort()
                self._raise_terminal_exception()
            rc = self._wait_process_exit_bounded(self._terminate_timeout)
            if rc is None:
                with self._cond:
                    if self._abort_reason is None:
                        self._abort_reason = "terminal_timeout"
                        self._cond.notify_all()
                self._complete_abort()
                self._raise_terminal_exception()
            alive = self._join_readers_bounded()
            if alive:
                error = DawnResidentReapError(
                    "Dawn resident process exited but its reader threads are still alive",
                    pid=self.pid,
                    reaped=True,
                    finalized=False,
                )
                with self._cond:
                    self._terminal_exc = error
                    self._terminal_exc_set = True
                    self._cond.notify_all()
                raise error
            self._readers_reclaimed = True
            with self._cond:
                aborted = self._abort_reason is not None
                error_frame = self._error_frame
                terminal_seen = self._terminal_seen
                stopped = (
                    None
                    if self._validator.stopped is None
                    else dict(self._validator.stopped)
                )
            if aborted:
                self._complete_abort()
                self._raise_terminal_exception()
            if error_frame is not None:
                self._finalize("process_error")
                raise DawnResidentProcessError(
                    "Dawn resident reported an error",
                    returncode=self._returncode,
                    stderr_tail=self._stderr_tail(),
                    child_code=error_frame.get("code"),
                    pid=self.pid,
                    partial_steps=self._completed_steps(),
                    reaped=True,
                )
            if self._returncode != 0:
                detail = f"Dawn resident exited with code {self._returncode}"
                stderr = self._stderr_tail()
                if stderr and stderr not in detail:
                    detail += "; stderr: " + stderr
                self._finalize("process_error")
                raise DawnResidentProcessError(
                    detail,
                    returncode=self._returncode,
                    stderr_tail=stderr,
                    child_code=None,
                    pid=self.pid,
                    partial_steps=self._completed_steps(),
                    reaped=True,
                )
            if not terminal_seen or stopped is None:
                self._finalize("protocol_error")
                raise DawnResidentProtocolError(
                    "Dawn resident stdout ended without a terminal frame",
                    pid=self.pid,
                    partial_steps=self._completed_steps(),
                    reaped=True,
                )
            self._finalize(str(stopped["reason"]))
            raise StopIteration

    def next_event(self) -> dict[str, Any]:
        while True:
            with self._cond:
                self._inherit_launch_termination_locked()
                if self._terminal_exc_set:
                    exception = self._terminal_exc
                    raise StopIteration if exception is None else exception
                if self._finalized:
                    raise StopIteration
                if self._abort_reason is not None:
                    event = None
                    need_abort = True
                else:
                    need_abort = False
                    if self._queue:
                        event = self._queue.popleft()
                        self._cond.notify_all()
                    else:
                        event = None
                        if self._stdout_done:
                            break
                        self._cond.wait(timeout=0.05)
                        continue
            if need_abort:
                self._complete_abort()
                self._raise_terminal_exception()
            if event is not None:
                return dict(event)
        self._finish_eof()
        raise StopIteration

    def __iter__(self) -> DawnResidentSession:
        return self

    def __next__(self) -> dict[str, Any]:
        return self.next_event()

    def terminate(self) -> None:
        """Hard-stop and reclaim the child from any thread."""

        self._terminate_requested.set()
        if self._launch_control is not None:
            self._launch_control.request_termination()
        with self._cond:
            if self._finalized:
                if self._terminal_exc_set and isinstance(
                    self._terminal_exc, DawnResidentReapError
                ):
                    raise self._terminal_exc
                return
            if self._abort_reason is None:
                self._abort_reason = "terminated"
            self._cond.notify_all()
        self._complete_abort(handoff_external=True)
        with self._cond:
            exception = self._terminal_exc if self._terminal_exc_set else None
        if isinstance(exception, DawnResidentReapError):
            raise exception

    def wait(self) -> DawnResidentResult:
        """Drain protocol until terminal and return the explicit result."""

        while True:
            try:
                self.next_event()
            except StopIteration:
                result = self.result
                if result is None:
                    raise DawnResidentError(
                        "resident session ended without a finalized result"
                    )
                return result

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *unused: object) -> None:
        if not self.finished:
            self.terminate()

    def __del__(self) -> None:
        if not getattr(self, "_finalized", True):
            with contextlib.suppress(DawnResidentError, OSError):
                self.terminate()

class _ResidentProjection:
    """Replay durable gaps and acknowledge only completed callback units.

    When both callbacks are supplied, a record is acknowledged only after
    ``on_step`` handled it and the batch containing it completed in
    ``on_batch``.  Callbacks therefore observe at-least-once delivery across
    failures, while the durable watermark never skips an unprocessed sequence.
    """

    def __init__(
        self,
        workspace: Path,
        *,
        on_step: Callable[[dict[str, Any]], None] | None,
        on_batch: Callable[[list[dict[str, Any]]], None] | None,
        batch_size: int,
    ) -> None:
        self.workspace = workspace
        self._on_step = on_step
        self._on_batch = on_batch
        self._batch_size = batch_size
        self._pending: list[dict[str, Any]] = []
        self._applied = 0
        self._highest_fed = 0

    @property
    def enabled(self) -> bool:
        return self._on_step is not None or self._on_batch is not None

    def compensate_durable_prefix(self, *, ready_sequence: int | None = None) -> None:
        if not self.enabled:
            return
        self._applied = read_resident_applied_watermark(self.workspace)
        self._highest_fed = self._applied
        if ready_sequence is not None and (
            type(ready_sequence) is not int or ready_sequence < self._applied
        ):
            raise DawnResidentJournalError(
                "ready journal sequence disagrees with durable replay bounds"
            )
        replay_limit = (
            MAX_JOURNAL_PAGE_SIZE
            if ready_sequence is None
            else max(1, min(MAX_JOURNAL_PAGE_SIZE, ready_sequence - self._applied))
        )
        page = read_resident_journal_page(
            self.workspace,
            after_sequence=self._applied,
            limit=replay_limit,
        )
        total = page.total_records
        if ready_sequence is not None and ready_sequence > total:
            raise DawnResidentJournalError(
                "ready journal sequence disagrees with durable replay bounds"
            )
        target = total if ready_sequence is None else ready_sequence
        cursor = self._applied
        while cursor < target:
            if not page.records:
                raise DawnResidentJournalError(
                    "durable journal ended before the callback replay target"
                )
            progressed = False
            for record in page.records:
                sequence = record.get("local_sequence")
                if type(sequence) is not int or sequence > target:
                    break
                self.accept(record)
                cursor = sequence
                progressed = True
            if not progressed:
                raise DawnResidentJournalError(
                    "durable journal did not advance before the callback replay target"
                )
            if cursor < target:
                page = read_resident_journal_page(
                    self.workspace,
                    after_sequence=cursor,
                    limit=min(MAX_JOURNAL_PAGE_SIZE, target - cursor),
                )

    def accept(self, record: Mapping[str, Any]) -> None:
        if not self.enabled:
            return
        sequence = record.get("local_sequence")
        if type(sequence) is not int or sequence < 1:
            raise DawnResidentJournalError(
                "callback projection received an invalid journal sequence"
            )
        if sequence <= self._highest_fed:
            return
        if sequence != self._highest_fed + 1:
            raise DawnResidentJournalError(
                "callback projection cannot skip an unacknowledged durable record: "
                f"expected {self._highest_fed + 1}, got {sequence}"
            )
        event = dict(record)
        if self._on_step is not None:
            self._on_step(event)
        if self._on_batch is None:
            self._acknowledge(sequence)
            self._highest_fed = sequence
            return
        self._pending.append(event)
        self._highest_fed = sequence
        if len(self._pending) >= self._batch_size:
            self._flush_batch()

    def _acknowledge(self, sequence: int) -> None:
        self._applied = mark_resident_applied(self.workspace, sequence)

    def _flush_batch(self) -> None:
        if not self._pending:
            return
        batch = list(self._pending)
        assert self._on_batch is not None
        self._on_batch(batch)
        self._acknowledge(batch[-1]["local_sequence"])
        self._pending.clear()

    def flush(self) -> None:
        if self.enabled and self._on_batch is not None:
            self._flush_batch()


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
        self._pending_session: DawnResidentSession | None = None
        self._pending_session_token: str | None = None
        self._pending_process: subprocess.Popen[bytes] | None = None
        self._pending_process_token: str | None = None
        self._pending_process_lock: DawnResidentWorkspaceLock | None = None
        self._pending_process_control: _ResidentLaunchControl | None = None
        self._reserved_token: str | None = None
        self._launch_generation = 0
        self._retained_sessions: list[DawnResidentSession] = []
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
        if plan.fault_point is not None:
            command.extend(["--fault-point", plan.fault_point])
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
        fault_point: str | None = None,
    ) -> DawnResidentSession:
        reservation = uuid.uuid4().hex
        with self._active_lock:
            if (
                self._active_session is not None
                or self._pending_session is not None
                or self._pending_process is not None
                or self._reserved_token is not None
            ):
                raise DawnResidentError(
                    "this supervisor already has an active or starting resident session"
                )
            self._reserved_token = reservation
            self._launch_generation += 1
            launch_generation = self._launch_generation

        supervisor_lock: DawnResidentWorkspaceLock | None = None
        process: subprocess.Popen[bytes] | None = None
        session: DawnResidentSession | None = None
        launch_control = _ResidentLaunchControl()
        try:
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
            if fault_point not in (
                None,
                "after_neural_before_runtime_commit",
                "after_runtime_commit",
                "after_checkpoint_hardlink_before_pending_unlink",
            ):
                raise DawnResidentValidationError("fault_point is invalid")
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
                stop_file=stop_file,
                create=True,
            )
            _validate_child_workspace_entries(resolved_workspace)

            supervisor_lock = DawnResidentWorkspaceLock(
                resolved_workspace / SUPERVISOR_LOCK_FILENAME
            )
            supervisor_lock.__enter__()
            resolved_stop_file = (
                _validate_contained_file(
                    resolved_workspace / STOP_FILENAME,
                    resolved_workspace,
                    label="stop_file",
                )
                if stop_file is None
                else _validate_contained_file(
                    stop_file, resolved_workspace, label="stop_file"
                )
            )
            allowed_stop_name = (
                resolved_stop_file.name
                if resolved_stop_file.parent == resolved_workspace
                else None
            )
            journal_recovery_lock = DawnResidentWorkspaceLock(
                resolved_workspace / JOURNAL_LOCK_FILENAME
            )
            journal_recovery_lock.__enter__()
            try:
                _ensure_owned_workspace(
                    resolved_workspace,
                    journal_recovery_lock,
                    allowed_stop_name=allowed_stop_name,
                )
            finally:
                journal_recovery_lock.__exit__(None, None, None)
            _validate_child_workspace_entries(resolved_workspace)
            plan = _ChildLaunchPlan(
                dawn_root=resolved_dawn,
                python_executable=resolved_python,
                workspace=resolved_workspace,
                instance_id=instance_id,
                max_events=max_events,
                actor_segment_tokens=actor_segment_tokens,
                bootstrap_text=bootstrap_text,
                stop_file=resolved_stop_file,
                fault_point=fault_point,
            )
            command = self._build_child_command(plan)
            popen_kwargs: dict[str, Any] = {
                "cwd": str(resolved_workspace),
                "env": _child_environment(resolved_python),
                "stdin": subprocess.DEVNULL,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "bufsize": 0,
            }
            if os.name == "nt":
                popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
            try:
                process = subprocess.Popen(command, **popen_kwargs)
            except OSError as exc:
                raise DawnResidentProcessError(
                    f"failed to start Dawn resident child: {exc}"
                ) from exc
            with self._active_lock:
                if self._reserved_token != reservation:
                    raise DawnResidentError("supervisor reservation was lost")
                self._pending_process = process
                self._pending_process_token = reservation
                self._pending_process_lock = supervisor_lock
                self._pending_process_control = launch_control

            validator = ResidentProtocolValidator(
                expected_workspace=resolved_workspace,
                expected_instance_id=instance_id,
                expected_max_events=max_events,
                expected_actor_segment_tokens=actor_segment_tokens,
            )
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
                supervisor_lock=supervisor_lock,
                validator=validator,
                launch_token=reservation,
                launch_control=launch_control,
            )
            supervisor_lock = None
            with self._active_lock:
                launch_terminated = launch_control.termination_requested
                reservation_superseded = (
                    self._launch_generation != launch_generation
                )
                if self._reserved_token != reservation and (
                    not launch_terminated or reservation_superseded
                ):
                    raise DawnResidentError("supervisor reservation was lost")
                owns_reservation = self._reserved_token == reservation
                with session._cond:
                    early_exception = (
                        session._terminal_exc
                        if session._terminal_exc_set
                        else None
                    )
                if session.finished:
                    if owns_reservation:
                        self._reserved_token = None
                    if (
                        self._pending_process is process
                        and self._pending_process_token == reservation
                    ):
                        self._pending_process = None
                        self._pending_process_token = None
                        self._pending_process_lock = None
                        self._pending_process_control = None
                    if self._pending_session is session:
                        self._pending_session = None
                        self._pending_session_token = None
                    if early_exception is not None:
                        raise early_exception
                    early_result = session.result
                    if early_result is not None and early_result.status in (
                        "stop_requested",
                        "terminated",
                    ):
                        return session
                    raise DawnResidentError(
                        "Dawn resident finished before start completed"
                    )
                if owns_reservation:
                    if (
                        self._pending_process is process
                        and self._pending_process_token == reservation
                    ):
                        self._pending_process = None
                        self._pending_process_token = None
                        self._pending_process_lock = None
                        self._pending_process_control = None
                    if self._pending_session is session:
                        self._pending_session = None
                        self._pending_session_token = None
                    self._active_session = session
                    self._reserved_token = None
            return session
        except BaseException:
            if session is not None:
                try:
                    session.terminate()
                except BaseException as exc:
                    self._retain_unreaped_session(session, reservation, process)
                    if isinstance(exc, DawnResidentReapError):
                        raise DawnResidentReapError(
                            "Dawn resident start rollback could not reclaim the child process",
                            pid=process.pid,
                            reaped=False,
                            finalized=False,
                        ) from exc
                    raise
                with self._active_lock:
                    if self._reserved_token == reservation:
                        self._reserved_token = None
                    if (
                        process is not None
                        and self._pending_process is process
                        and self._pending_process_token == reservation
                    ):
                        self._pending_process = None
                        self._pending_process_token = None
                        self._pending_process_lock = None
                        self._pending_process_control = None
                    if self._pending_session is session:
                        self._pending_session = None
                        self._pending_session_token = None
            elif process is not None:
                reclaimed = self._reap_unmanaged_process(process)
                if not reclaimed:
                    with self._active_lock:
                        still_owned = (
                            self._pending_process is process
                            and self._pending_process_token == reservation
                        )
                    if not still_owned and process.poll() is not None:
                        reclaimed = True
                if not reclaimed:
                    raise DawnResidentReapError(
                        "Dawn resident start rollback could not reclaim the child process",
                        pid=process.pid,
                        reaped=False,
                        finalized=False,
                    )
                with self._active_lock:
                    if (
                        self._pending_process is process
                        and self._pending_process_token == reservation
                    ):
                        self._pending_process = None
                        self._pending_process_token = None
                        self._pending_process_lock = None
                        self._pending_process_control = None
                    if self._reserved_token == reservation:
                        self._reserved_token = None
            else:
                with self._active_lock:
                    if self._reserved_token == reservation:
                        self._reserved_token = None
            with self._active_lock:
                # A rollback invalidates an overlapping launch's pre-rollback
                # reservation decision instead of letting a stale handoff win.
                self._launch_generation += 1
            if supervisor_lock is not None:
                supervisor_lock.__exit__(None, None, None)
                supervisor_lock = None
            raise

    def _retain_unreaped_session(
        self,
        session: DawnResidentSession,
        reservation: str,
        process: subprocess.Popen[bytes] | None,
    ) -> None:
        with self._active_lock:
            if not any(item is session for item in self._retained_sessions):
                self._retained_sessions.append(session)
            if self._reserved_token == reservation:
                self._pending_session = session
                self._pending_session_token = reservation
                if (
                    process is not None
                    and self._pending_process is process
                    and self._pending_process_token == reservation
                ):
                    self._pending_process = None
                    self._pending_process_token = None
                    self._pending_process_control = None

    @staticmethod
    def _reap_unmanaged_process(process: subprocess.Popen[bytes]) -> bool:
        try:
            if process.poll() is None:
                try:
                    process.terminate()
                except OSError:
                    pass
                try:
                    process.wait(timeout=TERMINATE_GRACE_SECONDS)
                except subprocess.TimeoutExpired:
                    try:
                        process.kill()
                    except OSError:
                        pass
                    try:
                        process.wait(timeout=KILL_GRACE_SECONDS)
                    except subprocess.TimeoutExpired:
                        return False
            else:
                try:
                    process.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    return False
        except OSError:
            return False
        return process.poll() is not None

    def iter_events(
        self, workspace: str | os.PathLike[str], **kwargs: Any
    ) -> DawnResidentSession:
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
        if batch_size > MAX_CALLBACK_BATCH_SIZE:
            raise DawnResidentValidationError(
                f"batch_size must not exceed {MAX_CALLBACK_BATCH_SIZE}"
            )
        projection = _ResidentProjection(
            Path(workspace),
            on_step=on_step,
            on_batch=on_batch,
            batch_size=batch_size,
        )
        with self.start(workspace, **start_kwargs) as session:
            projection.workspace = session.workspace
            try:
                first_event = next(session)
            except StopIteration:
                result = session.result
                if result is not None and result.status in (
                    "stop_requested",
                    "terminated",
                ):
                    projection.flush()
                    return result
                raise DawnResidentError(
                    "resident session ended before its first protocol frame"
                ) from None
            if first_event.get("type") == "ready":
                ready_state = first_event.get("state")
                ready_sequence = (
                    ready_state.get("local_sequence")
                    if type(ready_state) is dict
                    else None
                )
                projection.compensate_durable_prefix(
                    ready_sequence=ready_sequence
                )
            if first_event.get("type") == "step":
                projection.accept(first_event)
            for event in session:
                if event["type"] != "step":
                    continue
                projection.accept(event)
            projection.flush()
            if session.result is None:
                raise DawnResidentError("resident session ended without a result")
            return session.result

    def terminate(self) -> bool:
        """Terminate the currently active child, if any."""

        while True:
            with self._active_lock:
                sessions: list[DawnResidentSession] = []
                for candidate in (
                    self._active_session,
                    self._pending_session,
                    *self._retained_sessions,
                ):
                    if (
                        candidate is not None
                        and not candidate.finished
                        and not any(item is candidate for item in sessions)
                    ):
                        sessions.append(candidate)
                pending_process = self._pending_process
                pending_token = self._pending_process_token
                pending_control = self._pending_process_control
                if pending_control is not None:
                    controlled_session = pending_control.session
                    if (
                        controlled_session is not None
                        and not controlled_session.finished
                        and not any(
                            item is controlled_session for item in sessions
                        )
                    ):
                        sessions.append(controlled_session)
            if sessions:
                first_error: DawnResidentReapError | None = None
                for candidate in sessions:
                    try:
                        candidate.terminate()
                    except DawnResidentReapError as exc:
                        if first_error is None:
                            first_error = exc
                if first_error is not None:
                    raise first_error
                return True
            if pending_process is None:
                return False
            if pending_control is None:
                if not self._reap_unmanaged_process(pending_process):
                    raise DawnResidentReapError(
                        "Dawn resident pending child could not be reclaimed",
                        pid=pending_process.pid,
                        reaped=False,
                        finalized=False,
                    )
                with self._active_lock:
                    if (
                        self._pending_process is pending_process
                        and self._pending_process_token == pending_token
                    ):
                        self._pending_process = None
                        self._pending_process_token = None
                        self._pending_process_lock = None
                        if self._reserved_token == pending_token:
                            self._reserved_token = None
                return True

            with pending_control.reclaim_lock:
                with self._active_lock:
                    current_sessions: list[DawnResidentSession] = []
                    for candidate in (
                        self._active_session,
                        self._pending_session,
                        *self._retained_sessions,
                    ):
                        if (
                            candidate is not None
                            and not candidate.finished
                            and not any(
                                item is candidate for item in current_sessions
                            )
                        ):
                            current_sessions.append(candidate)
                    controlled_session = pending_control.session
                    if (
                        controlled_session is not None
                        and not controlled_session.finished
                        and not any(
                            item is controlled_session
                            for item in current_sessions
                        )
                    ):
                        current_sessions.append(controlled_session)
                    current_pending = self._pending_process
                    current_token = self._pending_process_token
                    current_control = self._pending_process_control
                if current_sessions:
                    continue
                if (
                    current_pending is not pending_process
                    or current_token != pending_token
                    or current_control is not pending_control
                ):
                    continue
                if pending_control.raw_reaped:
                    pending_control.handoff_pending_owner()
                    return True
                if (
                    not pending_control.termination_requested
                    and pending_process.poll() is not None
                ):
                    # The child exited before this call could claim the
                    # termination.  Leave normal handoff intact so a real
                    # nonzero exit is still reported as a process failure.
                    return True
                if not pending_control.begin_pending_reclaim():
                    continue
                if not self._reap_unmanaged_process(pending_process):
                    pending_control.abandon_pending_reclaim()
                    raise DawnResidentReapError(
                        "Dawn resident pending child could not be reclaimed",
                        pid=pending_process.pid,
                        reaped=False,
                        finalized=False,
                    )
                returncode = pending_process.poll()
                if returncode is None:
                    pending_control.abandon_pending_reclaim()
                    raise DawnResidentReapError(
                        "Dawn resident pending child was not reaped",
                        pid=pending_process.pid,
                        reaped=False,
                        finalized=False,
                    )
                pending_control.complete_pending_reclaim(returncode)
                late_owner: DawnResidentSession | None = None
                with self._active_lock:
                    for candidate in (
                        self._active_session,
                        self._pending_session,
                        *self._retained_sessions,
                    ):
                        if (
                            candidate is not None
                            and candidate._launch_token == pending_token
                            and not candidate.finished
                        ):
                            late_owner = candidate
                            break
                    controlled_session = pending_control.session
                    if (
                        late_owner is None
                        and controlled_session is not None
                        and not controlled_session.finished
                    ):
                        late_owner = controlled_session
                    if (
                        self._pending_process is pending_process
                        and self._pending_process_token == pending_token
                    ):
                        self._pending_process = None
                        self._pending_process_token = None
                        self._pending_process_lock = None
                        self._pending_process_control = None
                        if self._reserved_token == pending_token:
                            self._reserved_token = None
                # The pending side has already reclaimed the process.  A
                # session that owns this launch now records the explicit stop
                # and finishes with its lock still held; otherwise it inherits
                # the recorded result when it is constructed.
                if late_owner is not None:
                    late_owner.terminate()
                else:
                    pending_control.handoff_pending_owner()
                return True

    def _clear_session(self, session: DawnResidentSession) -> None:
        token = session._launch_token
        control = session._launch_control
        with self._active_lock:
            if self._active_session is session:
                self._active_session = None
            if self._pending_session is session:
                pending_token = self._pending_session_token
                self._pending_session = None
                self._pending_session_token = None
                if pending_token == token:
                    self._pending_process_lock = None
                    if token is not None and self._reserved_token == token:
                        self._reserved_token = None
            if (
                self._pending_process is session._process
                and token is not None
                and self._pending_process_token == token
            ):
                self._pending_process = None
                self._pending_process_token = None
                self._pending_process_lock = None
                self._pending_process_control = None
            self._retained_sessions = [
                item for item in self._retained_sessions if item is not session
            ]
            if control is not None:
                control.detach_session(session)


if __name__ == "__main__":
    raise SystemExit(_main())
