"""Fixed-step Dawn CPU fixture execution for bounded research batches.

The Vibelution parent launches this module with Dawn's virtual-environment
interpreter. Only the child process imports torch and Dawn. Each child run owns
an isolated workspace, executes an exact number of ``PersistentRuntime.run_next``
calls, and writes one JSON evidence document before exiting.

The workload deliberately uses Dawn's synthetic CPU fixture. It exercises the
real Dawn runtime, state machine, checkpoint store, and persistence code, while
``real_ling`` remains false because no complete Ling weights are loaded.

Each fixed step enqueues one unique controlled material read instead of a wake.
The stock synthetic fixture can choose an unresolved ``sleep`` action from a
wake, which would make a subsequent fixed ``run_next`` wait indefinitely. A
material event remains immediately dispatchable and advances the same durable
session state without calling ``serve()``.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import errno
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

SCHEMA = "vibelution-dawn-cpu-fixture-run-v1"

_INSTANCE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_SHA256_RE = re.compile(r"[0-9a-f]{64}\Z")
_RESULT_PREFIX = ".dawn-cpu-fixture-result-"
_WORKSPACE_PREFIX = "dawn-cpu-fixture-"
_MAX_ERROR_DETAIL = 2000


WORKSPACE_RECOVERY_DIR = ".r3-coordinator"


class WorkspaceBusyError(BlockingIOError):
    """Another coordinator or an orphan child still owns the workspace."""


@contextlib.contextmanager
def exclusive_workspace_file(path: Path, *, create: bool = True):
    """Cross-process nonblocking lock. Closing the handle releases the lock."""
    flags = os.O_RDWR | (os.O_CREAT if create else 0)
    with os.fdopen(os.open(path, flags, 0o600), "r+b", buffering=0) as handle:
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EACCES, errno.EWOULDBLOCK):
                raise WorkspaceBusyError("workspace is already in use") from exc
            raise
        yield handle


def rotate_workspace_writer(state_dir: Path) -> str:
    """Invalidate delayed children before recovering a previous attempt."""
    generation = uuid.uuid4().hex
    with exclusive_workspace_file(state_dir / "writer.lock") as handle:
        if handle.write(generation.encode("ascii")) != len(generation):
            raise OSError("incomplete workspace writer generation")
        handle.truncate()
    return generation


@contextlib.contextmanager
def _child_writer_guard(workspace: Path, generation: str | None):
    if generation is None:  # Standalone fixture, outside R3 coordination.
        yield
        return
    lock_path = workspace.parent / WORKSPACE_RECOVERY_DIR / workspace.name / "writer.lock"
    with exclusive_workspace_file(lock_path, create=False) as handle:
        if handle.read(33) != generation.encode("ascii"):
            raise DawnCpuFixtureCancelled("workspace writer generation has changed")
        yield


class DawnCpuFixtureValidationError(ValueError):
    """Raised when a caller supplies an unsafe or invalid execution input."""


class DawnCpuFixtureTimeout(TimeoutError):
    """Raised after the worker process exceeds its parent-owned deadline."""


class DawnCpuFixtureProcessError(RuntimeError):
    """Raised when the child process cannot start or exits unsuccessfully."""


class DawnCpuFixtureCancelled(DawnCpuFixtureProcessError):
    """Raised after the parent cancels a running child (for example, lease loss)."""


class DawnCpuFixtureProtocolError(RuntimeError):
    """Raised when child output is missing, malformed, or inconsistent."""


@dataclass(frozen=True, slots=True)
class DawnCpuFixtureState:
    revision: int
    neural_state_sha256: str
    parameter_epoch: int
    completed_reads: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "revision": self.revision,
            "neural_state_sha256": self.neural_state_sha256,
            "parameter_epoch": self.parameter_epoch,
            "completed_reads": self.completed_reads,
        }


@dataclass(frozen=True, slots=True)
class DawnCpuFixtureArtifact:
    path: str
    sha256: str
    size: int

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "sha256": self.sha256, "size": self.size}


@dataclass(frozen=True, slots=True)
class DawnCpuFixtureRun:
    """Serializable evidence returned for one fixed-step child invocation."""

    schema: str
    instance_id: str
    steps: int
    steps_executed: int
    real_ling: bool
    synthetic_fixture: bool
    fixture: str
    before: DawnCpuFixtureState
    after: DawnCpuFixtureState
    event_ids: tuple[str, ...]
    step_evidence: tuple[dict[str, Any], ...]
    artifacts: tuple[DawnCpuFixtureArtifact, ...]
    runtime: dict[str, Any]
    elapsed_ms: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema": self.schema,
            "instance_id": self.instance_id,
            "steps": self.steps,
            "steps_executed": self.steps_executed,
            "real_ling": self.real_ling,
            "synthetic_fixture": self.synthetic_fixture,
            "fixture": self.fixture,
            "before": self.before.to_dict(),
            "after": self.after.to_dict(),
            "event_ids": list(self.event_ids),
            "step_evidence": [_json_value(item) for item in self.step_evidence],
            "artifacts": [item.to_dict() for item in self.artifacts],
            "runtime": _json_value(self.runtime),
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
            raise DawnCpuFixtureValidationError(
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
        raise DawnCpuFixtureValidationError(
            "instance_id must be a safe identifier of 1-128 ASCII letters, "
            "digits, dots, underscores, or hyphens"
        )
    return instance_id


def _validate_steps(steps: int) -> int:
    if type(steps) is not int or steps < 1:
        raise DawnCpuFixtureValidationError("steps must be a positive integer")
    return steps


def _validate_timeout(timeout_seconds: float) -> float:
    if type(timeout_seconds) not in (int, float):
        raise DawnCpuFixtureValidationError("timeout_seconds must be a positive number")
    timeout = float(timeout_seconds)
    if not math.isfinite(timeout) or timeout <= 0:
        raise DawnCpuFixtureValidationError(
            "timeout_seconds must be a finite positive number"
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
        raise DawnCpuFixtureValidationError(
            f"Dawn root does not exist: {dawn_root}"
        ) from exc
    required = (
        dawn_root / "dawn_core" / "persistent_runtime.py",
        dawn_root / "scripts" / "train_persistent_runtime.py",
    )
    if not dawn_root.is_dir() or any(not path.is_file() for path in required):
        raise DawnCpuFixtureValidationError(
            f"Dawn runtime files are missing under: {dawn_root}"
        )

    python_candidate = python_executable.expanduser()
    if not python_candidate.is_file():
        located = shutil.which(str(python_candidate))
        if located is None:
            raise DawnCpuFixtureValidationError(
                f"Dawn Python executable does not exist: {python_executable}"
            )
        python_candidate = Path(located)
    return dawn_root, python_candidate.absolute()


class DawnCpuFixtureRunner:
    """Run exact-step Dawn CPU fixture work in an isolated child process."""

    def __init__(
        self,
        *,
        dawn_root: str | os.PathLike[str] | None = None,
        python_executable: str | os.PathLike[str] | None = None,
        workspace_root: str | os.PathLike[str] | None = None,
    ) -> None:
        self.dawn_root = Path(dawn_root) if dawn_root is not None else None
        self.python_executable = (
            Path(python_executable) if python_executable is not None else None
        )
        self.workspace_root = (
            Path(workspace_root) if workspace_root is not None else None
        )

    def run(
        self,
        workspace: str | os.PathLike[str] | None,
        instance_id: str,
        steps: int,
        timeout_seconds: float = 60.0,
        *,
        dawn_root: str | os.PathLike[str] | None = None,
        python_executable: str | os.PathLike[str] | None = None,
        cancel_event: threading.Event | None = None,
        writer_generation: str | None = None,
    ) -> DawnCpuFixtureRun:
        """Execute exactly ``steps`` runtime boundaries and return evidence.

        Passing the same explicit workspace to a later call resumes the durable
        Dawn session. Passing ``None`` creates an isolated temporary workspace
        and removes it after collecting the evidence.
        """

        steps = _validate_steps(steps)
        timeout = _validate_timeout(timeout_seconds)
        instance_id = _validate_instance_id(instance_id)

        selected_dawn_root = (
            Path(dawn_root)
            if dawn_root is not None
            else self.dawn_root
            if self.dawn_root is not None
            else _default_dawn_root()
        )
        selected_python = (
            Path(python_executable)
            if python_executable is not None
            else self.python_executable
            if self.python_executable is not None
            else _default_dawn_python(selected_dawn_root)
        )
        selected_dawn_root, selected_python = _require_dawn_installation(
            selected_dawn_root, selected_python
        )
        workspace_path, ephemeral = self._prepare_workspace(
            workspace, selected_dawn_root, instance_id
        )

        result_file: Path | None = None
        try:
            result_file = self._create_result_file(workspace_path)
            _stdout, stderr = self._launch(
                selected_dawn_root,
                selected_python,
                workspace_path,
                instance_id,
                steps,
                timeout,
                result_file,
                cancel_event=cancel_event,
                writer_generation=writer_generation,
            )
            raw_result = self._read_result_file(result_file, stderr)
            payload = self._decode_json(raw_result)
            evidence = _parse_child_evidence(
                payload, instance_id=instance_id, steps=steps
            )
        except BaseException:
            self._cleanup(
                result_file, workspace_path if ephemeral else None, quiet=True
            )
            raise

        self._cleanup(result_file, workspace_path if ephemeral else None, quiet=False)
        return evidence

    def _prepare_workspace(
        self,
        workspace: str | os.PathLike[str] | None,
        dawn_root: Path,
        instance_id: str,
    ) -> tuple[Path, bool]:
        root: Path | None = None
        if self.workspace_root is not None:
            raw_root = self.workspace_root.expanduser()
            if any(part == ".." for part in raw_root.parts):
                raise DawnCpuFixtureValidationError(
                    "workspace_root must not contain parent-directory traversal"
                )
            _reject_reparse_components(raw_root, label="workspace_root")
            raw_root_resolved = raw_root.resolve(strict=False)
            self._validate_workspace_location(raw_root_resolved, dawn_root)
            try:
                raw_root.mkdir(parents=True, exist_ok=True)
                root = raw_root.resolve(strict=True)
            except OSError as exc:
                raise DawnCpuFixtureValidationError(
                    f"workspace_root is not usable: {raw_root}"
                ) from exc

        if workspace is None:
            base = root if root is not None else Path(tempfile.gettempdir()).resolve()
            self._validate_workspace_location(base, dawn_root)
            try:
                created = Path(
                    tempfile.mkdtemp(
                        prefix=f"{_WORKSPACE_PREFIX}{instance_id}-", dir=base
                    )
                )
            except OSError as exc:
                raise DawnCpuFixtureValidationError(
                    f"cannot create isolated Dawn workspace under: {base}"
                ) from exc
            path = created.resolve(strict=True)
            self._validate_workspace_location(path, dawn_root)
            return path, True

        raw_workspace = Path(workspace).expanduser()
        if str(raw_workspace).strip() in ("", "."):
            raise DawnCpuFixtureValidationError(
                "workspace must name an isolated directory"
            )
        if any(part == ".." for part in raw_workspace.parts):
            raise DawnCpuFixtureValidationError(
                "workspace must not contain parent-directory traversal"
            )
        _reject_reparse_components(raw_workspace, label="workspace")
        resolved = raw_workspace.resolve(strict=False)
        if root is not None and not _is_within(resolved, root):
            raise DawnCpuFixtureValidationError(
                f"workspace escapes workspace_root: {resolved}"
            )
        self._validate_workspace_location(resolved, dawn_root)
        try:
            resolved.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise DawnCpuFixtureValidationError(
                f"workspace is not usable: {resolved}"
            ) from exc
        if resolved.is_symlink() or _is_junction(resolved):
            raise DawnCpuFixtureValidationError(
                "workspace must not be a symlink or junction"
            )
        for name in ("archive", "session"):
            child = resolved / name
            if child.exists() and (
                _is_reparse_point(child) or not _is_within(child.resolve(), resolved)
            ):
                raise DawnCpuFixtureValidationError(
                    f"workspace {name} directory escapes its root"
                )
        return resolved, False

    @staticmethod
    def _validate_workspace_location(workspace: Path, dawn_root: Path) -> None:
        if _is_within(workspace, dawn_root):
            raise DawnCpuFixtureValidationError(
                "workspace must be isolated from the Dawn source tree"
            )

    @staticmethod
    def _create_result_file(workspace: Path) -> Path:
        try:
            descriptor, name = tempfile.mkstemp(
                prefix=_RESULT_PREFIX, suffix=".json", dir=workspace
            )
        except OSError as exc:
            raise DawnCpuFixtureProcessError(
                f"cannot create child result file in workspace: {workspace}"
            ) from exc
        os.close(descriptor)
        result_path = Path(name)
        if result_path.is_symlink() or not _is_within(result_path.resolve(), workspace):
            result_path.unlink(missing_ok=True)
            raise DawnCpuFixtureValidationError("child result file escaped workspace")
        return result_path

    @staticmethod
    def _launch(
        dawn_root: Path,
        python_executable: Path,
        workspace: Path,
        instance_id: str,
        steps: int,
        timeout_seconds: float,
        result_file: Path,
        *,
        cancel_event: threading.Event | None = None,
        writer_generation: str | None = None,
    ) -> tuple[str, str]:
        worker_path = Path(__file__).resolve()
        command = [
            str(python_executable),
            "-I",
            "-B",
            "-X",
            "utf8",
            str(worker_path),
            "--dawn-root",
            str(dawn_root),
            "--workspace",
            str(workspace),
            "--instance-id",
            instance_id,
            "--steps",
            str(steps),
            "--result-file",
            str(result_file),
        ]
        if writer_generation is not None:
            command.extend(["--writer-generation", writer_generation])
        environment = os.environ.copy()
        environment.update(
            {
                "CUDA_VISIBLE_DEVICES": "",
                "OMP_NUM_THREADS": "1",
                "MKL_NUM_THREADS": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
            }
        )
        popen_kwargs: dict[str, Any] = {
            "cwd": str(workspace),
            "env": environment,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        try:
            process = subprocess.Popen(command, **popen_kwargs)
        except OSError as exc:
            raise DawnCpuFixtureProcessError(
                f"failed to start Dawn CPU fixture worker: {exc}"
            ) from exc

        timed_out = False
        cancelled = False
        if cancel_event is None:
            try:
                stdout, stderr = process.communicate(timeout=timeout_seconds)
            except subprocess.TimeoutExpired:
                timed_out = True
                try:
                    if process.poll() is None:
                        process.kill()
                finally:
                    stdout, stderr = process.communicate()
            except BaseException:
                try:
                    if process.poll() is None:
                        process.kill()
                finally:
                    process.communicate()
                raise
        else:
            # A cancellable child is polled in short slices so lease loss can
            # stop it promptly instead of letting a stale epoch keep writing
            # into the shared Dawn workspace.
            deadline = time.monotonic() + timeout_seconds
            stdout, stderr = "", ""
            while True:
                if cancel_event.is_set():
                    cancelled = True
                    try:
                        if process.poll() is None:
                            process.kill()
                    finally:
                        stdout, stderr = process.communicate()
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    timed_out = True
                    try:
                        if process.poll() is None:
                            process.kill()
                    finally:
                        stdout, stderr = process.communicate()
                    break
                try:
                    stdout, stderr = process.communicate(timeout=min(0.1, remaining))
                    break
                except subprocess.TimeoutExpired:
                    continue
                except BaseException:
                    try:
                        if process.poll() is None:
                            process.kill()
                    finally:
                        process.communicate()
                    raise

        if timed_out:
            detail = _error_detail(stderr)
            message = f"Dawn CPU fixture worker timed out after {timeout_seconds:g}s"
            if detail:
                message += f": {detail}"
            raise DawnCpuFixtureTimeout(message)
        if cancelled:
            detail = _error_detail(stderr)
            message = "Dawn CPU fixture worker was cancelled by its parent"
            if detail:
                message += f": {detail}"
            raise DawnCpuFixtureCancelled(message)
        if process.returncode != 0:
            detail = _error_detail(stderr) or _error_detail(stdout)
            message = f"Dawn CPU fixture worker exited with code {process.returncode}"
            if detail:
                message += f": {detail}"
            raise DawnCpuFixtureProcessError(message)
        return stdout, stderr

    @staticmethod
    def _read_result_file(result_file: Path, stderr: str) -> str:
        try:
            return result_file.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            detail = _error_detail(stderr)
            message = "Dawn CPU fixture worker did not produce readable JSON evidence"
            if detail:
                message += f": {detail}"
            raise DawnCpuFixtureProtocolError(message) from exc

    @staticmethod
    def _decode_json(raw_result: str) -> Any:
        if not raw_result.strip():
            raise DawnCpuFixtureProtocolError(
                "Dawn CPU fixture worker returned empty JSON"
            )
        try:
            return json.loads(raw_result, parse_constant=_reject_json_constant)
        except (json.JSONDecodeError, ValueError) as exc:
            raise DawnCpuFixtureProtocolError(
                f"Dawn CPU fixture worker returned invalid JSON: {exc}"
            ) from exc

    @staticmethod
    def _cleanup(
        result_file: Path | None,
        ephemeral_workspace: Path | None,
        *,
        quiet: bool,
    ) -> None:
        cleanup_error: OSError | None = None
        if result_file is not None:
            try:
                result_file.unlink(missing_ok=True)
            except OSError as exc:
                cleanup_error = exc
        if ephemeral_workspace is not None:
            try:
                shutil.rmtree(ephemeral_workspace)
            except FileNotFoundError:
                pass
            except OSError as exc:
                cleanup_error = cleanup_error or exc
        if cleanup_error is not None and not quiet:
            raise DawnCpuFixtureProcessError(
                f"failed to clean Dawn fixture workspace: {cleanup_error}"
            ) from cleanup_error


def _error_detail(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        text = value.decode("utf-8", errors="replace")
    else:
        text = value
    detail = " ".join(line.strip() for line in text.splitlines() if line.strip())
    if len(detail) > _MAX_ERROR_DETAIL:
        detail = detail[-_MAX_ERROR_DETAIL:]
    return detail


def _parse_state(value: Any, *, label: str) -> DawnCpuFixtureState:
    if type(value) is not dict:
        raise DawnCpuFixtureProtocolError(f"{label} state must be an object")
    required = {
        "revision",
        "neural_state_sha256",
        "parameter_epoch",
        "completed_reads",
    }
    missing = required - set(value)
    if missing:
        raise DawnCpuFixtureProtocolError(
            f"{label} state is missing fields: {', '.join(sorted(missing))}"
        )
    revision = value["revision"]
    digest = value["neural_state_sha256"]
    epoch = value["parameter_epoch"]
    reads = value["completed_reads"]
    if type(revision) is not int or revision < 0:
        raise DawnCpuFixtureProtocolError(f"{label}.revision must be nonnegative")
    if type(digest) is not str or _SHA256_RE.fullmatch(digest) is None:
        raise DawnCpuFixtureProtocolError(f"{label}.neural_state_sha256 is invalid")
    if type(epoch) is not int or epoch < 0:
        raise DawnCpuFixtureProtocolError(
            f"{label}.parameter_epoch must be nonnegative"
        )
    if type(reads) is not int or reads < 0:
        raise DawnCpuFixtureProtocolError(
            f"{label}.completed_reads must be nonnegative"
        )
    return DawnCpuFixtureState(
        revision=revision,
        neural_state_sha256=digest,
        parameter_epoch=epoch,
        completed_reads=reads,
    )


def _parse_artifact(value: Any) -> DawnCpuFixtureArtifact:
    if type(value) is not dict:
        raise DawnCpuFixtureProtocolError("artifact entries must be objects")
    required = {"path", "sha256", "size"}
    if not required <= set(value):
        raise DawnCpuFixtureProtocolError("artifact entry is missing required fields")
    path = value["path"]
    digest = value["sha256"]
    size = value["size"]
    if type(path) is not str or not path or "\\" in path or ":" in path:
        raise DawnCpuFixtureProtocolError("artifact path is invalid")
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise DawnCpuFixtureProtocolError("artifact path escapes workspace")
    if parts[0] not in ("archive", "session"):
        raise DawnCpuFixtureProtocolError(
            "artifact path leaves the Dawn workspace stores"
        )
    if type(digest) is not str or _SHA256_RE.fullmatch(digest) is None:
        raise DawnCpuFixtureProtocolError("artifact sha256 is invalid")
    if type(size) is not int or size < 0:
        raise DawnCpuFixtureProtocolError("artifact size is invalid")
    return DawnCpuFixtureArtifact(path=path, sha256=digest, size=size)


def _parse_child_evidence(
    payload: Any, *, instance_id: str, steps: int
) -> DawnCpuFixtureRun:
    if type(payload) is not dict:
        raise DawnCpuFixtureProtocolError(
            "Dawn CPU fixture evidence must be a JSON object"
        )
    required = {
        "schema",
        "instance_id",
        "steps",
        "steps_executed",
        "real_ling",
        "synthetic_fixture",
        "fixture",
        "before",
        "after",
        "event_ids",
        "step_evidence",
        "artifacts",
        "runtime",
        "elapsed_ms",
    }
    missing = required - set(payload)
    if missing:
        raise DawnCpuFixtureProtocolError(
            f"Dawn CPU fixture evidence is missing fields: {', '.join(sorted(missing))}"
        )
    if payload["schema"] != SCHEMA:
        raise DawnCpuFixtureProtocolError("Dawn CPU fixture evidence schema differs")
    if payload["instance_id"] != instance_id:
        raise DawnCpuFixtureProtocolError("Dawn CPU fixture evidence instance differs")
    if type(payload["steps"]) is not int or payload["steps"] != steps:
        raise DawnCpuFixtureProtocolError(
            "Dawn CPU fixture evidence step count differs"
        )
    executed = payload["steps_executed"]
    if type(executed) is not int or executed != steps:
        raise DawnCpuFixtureProtocolError(
            "Dawn CPU fixture did not execute the exact step count"
        )
    if payload["real_ling"] is not False:
        raise DawnCpuFixtureProtocolError(
            "Dawn CPU fixture must report real_ling=false"
        )
    if payload["synthetic_fixture"] is not True:
        raise DawnCpuFixtureProtocolError("Dawn CPU fixture identity is missing")
    fixture = payload["fixture"]
    if type(fixture) is not str or not fixture.strip():
        raise DawnCpuFixtureProtocolError("Dawn CPU fixture name is invalid")

    before = _parse_state(payload["before"], label="before")
    after = _parse_state(payload["after"], label="after")
    if after.revision <= before.revision:
        raise DawnCpuFixtureProtocolError(
            "Dawn CPU fixture revision did not increase across fixed steps"
        )

    raw_event_ids = payload["event_ids"]
    if type(raw_event_ids) is not list or len(raw_event_ids) != steps:
        raise DawnCpuFixtureProtocolError("event_ids must contain one ID per step")
    if any(type(item) is not str or not item for item in raw_event_ids):
        raise DawnCpuFixtureProtocolError("event_ids contains an invalid identifier")
    event_ids = tuple(raw_event_ids)
    if len(set(event_ids)) != len(event_ids):
        raise DawnCpuFixtureProtocolError("event_ids must be unique")

    raw_step_evidence = payload["step_evidence"]
    if type(raw_step_evidence) is not list or len(raw_step_evidence) != steps:
        raise DawnCpuFixtureProtocolError(
            "step_evidence must contain one item per step"
        )
    if any(type(item) is not dict for item in raw_step_evidence):
        raise DawnCpuFixtureProtocolError("step_evidence entries must be objects")

    raw_artifacts = payload["artifacts"]
    if type(raw_artifacts) is not list or not raw_artifacts:
        raise DawnCpuFixtureProtocolError("artifact evidence is empty")
    artifacts = tuple(_parse_artifact(item) for item in raw_artifacts)
    paths = [item.path for item in artifacts]
    if len(set(paths)) != len(paths):
        raise DawnCpuFixtureProtocolError("artifact paths must be unique")
    snapshots = [
        item
        for item in artifacts
        if item.path.startswith("session/snapshots/") and item.path.endswith(".pt")
    ]
    if not snapshots or any(item.size < 1 for item in snapshots):
        raise DawnCpuFixtureProtocolError(
            "Dawn CPU fixture evidence lacks a nonempty committed snapshot"
        )
    if not any(item.path == "session/session.sqlite3" for item in artifacts):
        raise DawnCpuFixtureProtocolError(
            "Dawn CPU fixture evidence lacks session/session.sqlite3"
        )

    runtime = payload["runtime"]
    if type(runtime) is not dict:
        raise DawnCpuFixtureProtocolError("runtime metadata must be an object")
    elapsed_ms = payload["elapsed_ms"]
    if type(elapsed_ms) is not int or elapsed_ms < 0:
        raise DawnCpuFixtureProtocolError("elapsed_ms must be nonnegative")

    return DawnCpuFixtureRun(
        schema=SCHEMA,
        instance_id=instance_id,
        steps=steps,
        steps_executed=executed,
        real_ling=False,
        synthetic_fixture=True,
        fixture=fixture,
        before=before,
        after=after,
        event_ids=event_ids,
        step_evidence=tuple(_json_value(item) for item in raw_step_evidence),
        artifacts=artifacts,
        runtime=_json_value(runtime),
        elapsed_ms=elapsed_ms,
    )


def _validate_child_workspace(
    raw_workspace: Path,
    raw_result_file: Path | None,
    dawn_root: Path,
) -> tuple[Path, Path | None]:
    if any(part == ".." for part in raw_workspace.parts):
        raise DawnCpuFixtureValidationError(
            "workspace must not contain parent-directory traversal"
        )
    _reject_reparse_components(raw_workspace, label="workspace")
    workspace = raw_workspace.resolve(strict=False)
    if _is_within(workspace, dawn_root):
        raise DawnCpuFixtureValidationError(
            "workspace must not be inside the Dawn source tree"
        )
    try:
        workspace.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DawnCpuFixtureValidationError(
            f"workspace is not usable: {workspace}"
        ) from exc
    if workspace.is_symlink() or _is_junction(workspace):
        raise DawnCpuFixtureValidationError(
            "workspace must not be a symlink or junction"
        )
    for name in ("archive", "session"):
        child = workspace / name
        if child.exists() and (
            _is_reparse_point(child) or not _is_within(child.resolve(), workspace)
        ):
            raise DawnCpuFixtureValidationError(
                f"workspace {name} directory escapes its root"
            )

    result_file: Path | None = None
    if raw_result_file is not None:
        if any(part == ".." for part in raw_result_file.parts):
            raise DawnCpuFixtureValidationError(
                "result file must not contain parent-directory traversal"
            )
        _reject_reparse_components(raw_result_file, label="result file")
        result_file = raw_result_file.resolve(strict=False)
        if result_file == workspace or not _is_within(result_file, workspace):
            raise DawnCpuFixtureValidationError("result file escapes workspace")
        if result_file.exists() and _is_reparse_point(result_file):
            raise DawnCpuFixtureValidationError(
                "result file must not be a symlink or junction"
            )
    return workspace, result_file


def _state_evidence(session: Any, stream_state_digest: Any) -> dict[str, Any]:
    cursor = session.cursor
    return {
        "revision": cursor["revision"],
        "neural_state_sha256": stream_state_digest(session.state),
        "parameter_epoch": session.model.parameter_epoch,
        "completed_reads": len(cursor["covered"]),
    }


def _collect_artifacts(
    workspace: Path, session_root: Path, archive_root: Path
) -> list[dict[str, Any]]:
    workspace_resolved = workspace.resolve(strict=True)
    entries: list[dict[str, Any]] = []

    def add_file(path: Path) -> None:
        if _is_reparse_point(path) or not path.is_file():
            raise RuntimeError(f"persisted artifact is not a regular file: {path}")
        resolved = path.resolve(strict=True)
        if not _is_within(resolved, workspace_resolved):
            raise RuntimeError(f"persisted artifact escaped workspace: {path}")
        data = path.read_bytes()
        entries.append(
            {
                "path": path.relative_to(workspace_resolved).as_posix(),
                "sha256": hashlib.sha256(data).hexdigest(),
                "size": len(data),
            }
        )

    def collect_tree(root: Path, *, skip_lock: bool) -> None:
        if not root.is_dir() or _is_reparse_point(root):
            raise RuntimeError(f"persisted store is not a directory: {root}")
        for current, directories, filenames in os.walk(root, followlinks=False):
            current_path = Path(current)
            directories.sort()
            filenames.sort()
            for directory in directories:
                path = current_path / directory
                if _is_reparse_point(path) or not _is_within(
                    path.resolve(strict=True), workspace_resolved
                ):
                    raise RuntimeError(f"persisted directory escaped workspace: {path}")
            for filename in filenames:
                if skip_lock and filename == ".source-session.lock":
                    continue
                add_file(current_path / filename)

    collect_tree(session_root, skip_lock=True)
    if not archive_root.is_dir() or _is_reparse_point(archive_root):
        raise RuntimeError(f"archive store is not a directory: {archive_root}")
    for path in sorted(archive_root.iterdir()):
        if path.name.startswith("source-archive.sqlite3"):
            add_file(path)
    return sorted(entries, key=lambda item: item["path"])


def _run_fixed_steps(
    dawn_root: Path,
    workspace: Path,
    instance_id: str,
    steps: int,
) -> dict[str, Any]:
    if str(dawn_root) not in sys.path:
        sys.path.insert(0, str(dawn_root))

    started = time.perf_counter()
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

    import torch
    from dawn_core.persistent_runtime import PersistentRuntime
    from dawn_core.resident_checkpoint_store import GenerationCheckpointStore
    from dawn_core.source_addressing import SourceArchive
    from dawn_core.source_session import SourceSession
    from dawn_core.stream_state import stream_state_digest

    session_root = workspace / "session"
    archive_root = workspace / "archive"

    async def execute() -> tuple[
        dict[str, Any],
        dict[str, Any],
        list[dict[str, Any]],
        list[str],
    ]:
        with contextlib.ExitStack() as stack:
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
                    actor_segment_tokens=32,
                    continuation_delay=0.0,
                    expression_delay=0.0,
                )
            )
            before = _state_evidence(session, stream_state_digest)
            event_ids: list[str] = []
            step_evidence: list[dict[str, Any]] = []
            run_nonce = uuid.uuid4().hex
            for index in range(1, steps + 1):
                event_id = f"r3c-fixed-step-{uuid.uuid4().hex}"
                text = (
                    f"Dawn fixed-step CPU fixture observation {index}/{steps} "
                    f"for run {run_nonce}."
                )
                ref = archive.register(
                    corpus="r3c-fixed-step/" + instance_id,
                    document=event_id,
                    revision="1",
                    source_root="r3c-fixed-step/" + event_id,
                    origin="user",
                    author="vibelution-r3c-fixture",
                    text=text,
                    title=f"Fixed-step CPU fixture step {index}",
                    acquired_at="r3c/fixed-step",
                )
                accepted = runtime.submit_material(event_id, ref)
                if not accepted:
                    raise RuntimeError(
                        f"unique fixed-step event already exists: {event_id}"
                    )
                receipt = await runtime.run_next()
                after_step = _state_evidence(session, stream_state_digest)
                result = receipt.get("result", {})
                event_ids.append(event_id)
                step_evidence.append(
                    {
                        "index": index,
                        "submitted_event_id": event_id,
                        "processed_event_id": receipt.get("event_id"),
                        "event_kind": receipt.get("kind"),
                        "status": result.get("status")
                        if type(result) is dict
                        else None,
                        "tokens": result.get("tokens")
                        if type(result) is dict
                        else None,
                        "revision": after_step["revision"],
                        "neural_state_sha256": after_step["neural_state_sha256"],
                        "parameter_epoch": after_step["parameter_epoch"],
                        "completed_reads": after_step["completed_reads"],
                    }
                )
            after = _state_evidence(session, stream_state_digest)
            if after["revision"] <= before["revision"]:
                raise RuntimeError("Dawn session revision did not increase")
            return before, after, step_evidence, event_ids

    with contextlib.redirect_stdout(sys.stderr):
        before, after, step_evidence, event_ids = asyncio.run(execute())
    # SQLite connections own WAL/SHM files until ExitStack closes them. Collect
    # evidence only after close/checkpoint so every hash matches the files the
    # parent actually receives; otherwise the main database looks like a
    # 4 KiB WAL header and transient -wal/-shm files are reported as artifacts.
    artifacts = _collect_artifacts(workspace, session_root, archive_root)
    snapshots = [
        item
        for item in artifacts
        if item["path"].startswith("session/snapshots/")
        and item["path"].endswith(".pt")
    ]
    if not snapshots or any(item["size"] < 1 for item in snapshots):
        raise RuntimeError("Dawn did not persist a nonempty committed snapshot")
    if not any(item["path"] == "session/session.sqlite3" for item in artifacts):
        raise RuntimeError("Dawn did not persist session/session.sqlite3")
    elapsed_ms = max(0, round((time.perf_counter() - started) * 1000))
    return {
        "schema": SCHEMA,
        "instance_id": instance_id,
        "steps": steps,
        "steps_executed": steps,
        "real_ling": False,
        "synthetic_fixture": True,
        "fixture": fixture_name,
        "before": before,
        "after": after,
        "event_ids": event_ids,
        "step_evidence": step_evidence,
        "artifacts": artifacts,
        "runtime": {
            "python": sys.version.split()[0],
            "torch": torch.__version__,
            "device": "cpu",
            "allow_gpu": False,
        },
        "elapsed_ms": elapsed_ms,
    }


def _write_result_file(path: Path, payload: Mapping[str, Any]) -> None:
    encoded = (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            allow_nan=False,
            indent=2,
        )
        + "\n"
    )
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(encoded, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _parse_cli(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dawn-root", type=Path, required=True)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--instance-id", required=True)
    parser.add_argument("--steps", type=int, required=True)
    parser.add_argument("--result-file", type=Path)
    parser.add_argument("--writer-generation")
    return parser.parse_args(argv)


def _main(argv: Sequence[str] | None = None) -> int:
    args = _parse_cli(argv)
    steps = _validate_steps(args.steps)
    instance_id = _validate_instance_id(args.instance_id)
    if not args.dawn_root.is_dir():
        raise DawnCpuFixtureValidationError(
            f"Dawn root does not exist: {args.dawn_root}"
        )
    dawn_root = args.dawn_root.resolve(strict=True)
    required = (
        dawn_root / "dawn_core" / "persistent_runtime.py",
        dawn_root / "scripts" / "train_persistent_runtime.py",
    )
    if any(not path.is_file() for path in required):
        raise DawnCpuFixtureValidationError(
            f"Dawn runtime files are missing under: {dawn_root}"
        )
    # A backend crash does not necessarily terminate this process. Keep
    # ownership across all workspace I/O, including the final result write.
    with _child_writer_guard(args.workspace, args.writer_generation):
        workspace, result_file = _validate_child_workspace(
            args.workspace, args.result_file, dawn_root
        )
        payload = _run_fixed_steps(dawn_root, workspace, instance_id, steps)
        if result_file is not None:
            _write_result_file(result_file, payload)
        else:
            sys.stdout.write(
                json.dumps(
                    payload,
                    ensure_ascii=False,
                    sort_keys=True,
                    allow_nan=False,
                )
                + "\n"
            )
            sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
