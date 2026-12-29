#!/usr/bin/env python3
"""One-shot recoverable scheduler for resident research rounds.

The supervisor reads only ``queue.json`` beside this file, validates the named
sibling round directory, and launches ``dispatch.py`` with the same interpreter there.  It
never schedules GPUs or requests rentals.  ``dispatch.py`` owns the exclusive
``.dispatch.lock`` while running and is responsible for resuming existing
shards and writing ``collected.json`` when the round is complete.
"""

from __future__ import annotations

import argparse
import dataclasses
import errno
import fcntl
import hashlib
import hmac
import json
import math
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple


ROUND_RE = re.compile(r"r[0-9]+-[0-9]{8}")
SHA256_RE = re.compile(r"[0-9a-f]{64}")
QUEUE_KEYS = frozenset(
    {"folder", "spec_sha256", "dispatch_sha256", "approved_sha256", "expires_epoch"}
)

MAX_QUEUE_BYTES = 64 * 1024
MAX_PINNED_BYTES = 8 * 1024 * 1024
LOCK_DIAGNOSTIC_BYTES = 4096

DEFAULT_TIMEOUT = 1800.0
DEFAULT_RETRIES = 1
DEFAULT_RETRY_DELAY = 30.0
DEFAULT_KILL_GRACE = 2.0

NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
CLOEXEC = getattr(os, "O_CLOEXEC", 0)
DIR_OPEN_FLAGS = os.O_RDONLY | os.O_DIRECTORY | NOFOLLOW | CLOEXEC
FILE_OPEN_FLAGS = os.O_RDONLY | NOFOLLOW | CLOEXEC

LOCK_BUSY = object()


class Rejected(Exception):
    """A queue or target invariant failed closed."""

    def __init__(self, reason: str, detail: Optional[str] = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


@dataclasses.dataclass(frozen=True)
class QueueSpec:
    folder: str
    spec_sha256: str
    dispatch_sha256: str
    approved_sha256: str
    expires_epoch: float


@dataclasses.dataclass
class TargetView:
    folder: str
    parent_path: Path
    target_path: Path
    parent_fd: int
    dir_fd: int
    parent_dev_ino: Tuple[int, int]
    target_dev_ino: Tuple[int, int]
    collected: bool

    def close(self) -> None:
        for fd in (self.dir_fd, self.parent_fd):
            try:
                os.close(fd)
            except OSError:
                pass


@dataclasses.dataclass(frozen=True)
class Claim:
    kind: str
    reason: Optional[str] = None
    target_path: Optional[Path] = None


def _unique_object(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    result: Dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON key")
        result[key] = value
    return result


def _base_dir(path: Optional[os.PathLike]) -> Path:
    if path is None:
        return Path(__file__).resolve().parent
    return Path(path).resolve()


def _open_dir(path: Path) -> int:
    try:
        return os.open(str(path), DIR_OPEN_FLAGS)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise Rejected("unsafe_directory", str(path)) from exc
        raise Rejected("directory_unavailable", exc.strerror or type(exc).__name__) from exc


def _read_file_at(dir_fd: int, name: str, max_bytes: int) -> bytes:
    try:
        fd = os.open(name, FILE_OPEN_FLAGS, dir_fd=dir_fd)
    except FileNotFoundError:
        raise
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise Rejected("unsafe_file", name) from exc
        raise Rejected("unreadable_file", name) from exc

    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise Rejected("unsafe_file", name)
        if info.st_size > max_bytes:
            raise Rejected("file_too_large", name)
        chunks: List[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise Rejected("file_too_large", name)
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError as exc:
        raise Rejected("unreadable_file", name) from exc
    finally:
        os.close(fd)


def _validate_queue_object(obj: Any) -> Optional[QueueSpec]:
    if obj is None or obj == {}:
        return None
    if not isinstance(obj, dict):
        raise Rejected("invalid_queue_shape")
    if set(obj) != QUEUE_KEYS:
        raise Rejected("invalid_queue_keys")

    folder = obj["folder"]
    if not isinstance(folder, str) or not ROUND_RE.fullmatch(folder):
        raise Rejected("invalid_folder", str(folder)[:120])

    digests: Dict[str, str] = {}
    for key in ("spec_sha256", "dispatch_sha256", "approved_sha256"):
        value = obj[key]
        if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
            raise Rejected("invalid_digest", key)
        digests[key] = value

    expires = obj["expires_epoch"]
    if isinstance(expires, bool) or not isinstance(expires, (int, float)):
        raise Rejected("invalid_expiry")
    try:
        expires_f = float(expires)
    except OverflowError as exc:
        raise Rejected("invalid_expiry") from exc
    if not math.isfinite(expires_f):
        raise Rejected("invalid_expiry")

    return QueueSpec(
        folder=folder,
        spec_sha256=digests["spec_sha256"],
        dispatch_sha256=digests["dispatch_sha256"],
        approved_sha256=digests["approved_sha256"],
        expires_epoch=expires_f,
    )


def load_queue(base_dir: Path) -> Optional[QueueSpec]:
    """Read only queue.json in the resident directory; None means idle."""
    base = Path(base_dir).resolve(strict=True)
    base_fd = _open_dir(base)
    try:
        try:
            raw = _read_file_at(base_fd, "queue.json", MAX_QUEUE_BYTES)
        except FileNotFoundError:
            return None
    finally:
        os.close(base_fd)

    if not raw.strip():
        return None
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
    except (UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
        raise Rejected("invalid_queue_json") from exc
    return _validate_queue_object(obj)


def _dev_ino(info: os.stat_result) -> Tuple[int, int]:
    return (int(info.st_dev), int(info.st_ino))


def _assert_contained(view: TargetView) -> None:
    try:
        parent_path_info = os.stat(view.parent_path)
        if _dev_ino(parent_path_info) != view.parent_dev_ino:
            raise Rejected("folder_escape", "parent directory replaced")

        lexical = view.parent_path / view.folder
        link_info = os.stat(view.folder, dir_fd=view.parent_fd, follow_symlinks=False)
        if not stat.S_ISDIR(link_info.st_mode):
            raise Rejected("folder_escape", view.folder)
        if _dev_ino(link_info) != view.target_dev_ino:
            raise Rejected("folder_escape", "target directory replaced")

        resolved = lexical.resolve(strict=True)
        if resolved.parent != view.parent_path:
            raise Rejected("folder_escape", view.folder)
        resolved_info = os.stat(resolved)
        if _dev_ino(resolved_info) != view.target_dev_ino:
            raise Rejected("folder_escape", "target directory replaced")
    except Rejected:
        raise
    except OSError as exc:
        raise Rejected("folder_escape", exc.strerror or type(exc).__name__) from exc


def _verify_pinned_files(dir_fd: int, queue: QueueSpec) -> None:
    checks = (
        ("spec.json", queue.spec_sha256),
        ("dispatch.py", queue.dispatch_sha256),
        ("approved.json", queue.approved_sha256),
    )
    for name, expected in checks:
        try:
            data = _read_file_at(dir_fd, name, MAX_PINNED_BYTES)
        except FileNotFoundError as exc:
            raise Rejected("missing_file", name) from exc
        actual = hashlib.sha256(data).hexdigest()
        if not hmac.compare_digest(actual, expected):
            raise Rejected("digest_mismatch", name)


def _collected_exists(dir_fd: int) -> bool:
    try:
        os.stat("collected.json", dir_fd=dir_fd, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            # Even an unsafe entry with this name must block duplicate launches.
            return True
        raise Rejected("collected_unreadable") from exc


def _inspect_target(
    base_dir: Path, queue: QueueSpec, clock: Optional[Callable[[], float]]
) -> TargetView:
    if clock is not None and clock() >= queue.expires_epoch:
        raise Rejected("expired")

    try:
        base = Path(base_dir).resolve(strict=True)
    except OSError as exc:
        raise Rejected("resident_unavailable") from exc
    parent_path = base.parent
    parent_fd = _open_dir(parent_path)
    dir_fd: Optional[int] = None
    try:
        parent_info = os.fstat(parent_fd)
        parent_dev_ino = _dev_ino(parent_info)

        try:
            link_info = os.stat(queue.folder, dir_fd=parent_fd, follow_symlinks=False)
        except FileNotFoundError as exc:
            raise Rejected("target_missing", queue.folder) from exc
        except OSError as exc:
            raise Rejected("target_unavailable", queue.folder) from exc
        if not stat.S_ISDIR(link_info.st_mode):
            raise Rejected("folder_escape", queue.folder)

        try:
            dir_fd = os.open(queue.folder, DIR_OPEN_FLAGS, dir_fd=parent_fd)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise Rejected("folder_escape", queue.folder) from exc
            raise Rejected("target_unavailable", queue.folder) from exc

        dir_info = os.fstat(dir_fd)
        target_dev_ino = _dev_ino(dir_info)
        if target_dev_ino != _dev_ino(link_info):
            raise Rejected("folder_escape", "target directory changed")

        view = TargetView(
            folder=queue.folder,
            parent_path=parent_path,
            target_path=parent_path / queue.folder,
            parent_fd=parent_fd,
            dir_fd=dir_fd,
            parent_dev_ino=parent_dev_ino,
            target_dev_ino=target_dev_ino,
            collected=False,
        )
        _assert_contained(view)
        _verify_pinned_files(dir_fd, queue)
        view.collected = _collected_exists(dir_fd)
        # The ownership of both descriptors moves into view.
        parent_fd = -1
        dir_fd = -1
        return view
    finally:
        if dir_fd is not None and dir_fd >= 0:
            try:
                os.close(dir_fd)
            except OSError:
                pass
        if parent_fd is not None and parent_fd >= 0:
            try:
                os.close(parent_fd)
            except OSError:
                pass


def _open_dispatch_lock(dir_fd: int) -> Any:
    """Return a held lock fd, None when absent, or LOCK_BUSY if another task owns it."""
    try:
        fd = os.open(".dispatch.lock", FILE_OPEN_FLAGS, dir_fd=dir_fd)
    except FileNotFoundError:
        return None
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise Rejected("unsafe_dispatch_lock", "symbolic link") from exc
        raise Rejected("dispatch_lock_unavailable", exc.strerror or type(exc).__name__) from exc

    acquired = False
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise Rejected("unsafe_dispatch_lock", "not a regular file")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                return LOCK_BUSY
            raise Rejected("dispatch_lock_unavailable", exc.strerror or type(exc).__name__) from exc
        acquired = True
        return fd
    finally:
        if not acquired:
            try:
                os.close(fd)
            except OSError:
                pass


def _claim(base_dir: Path, queue: QueueSpec, clock: Callable[[], float]) -> Claim:
    view = _inspect_target(base_dir, queue, clock)
    try:
        if view.collected:
            return Claim("complete", "collected_exists")

        lock_fd = _open_dispatch_lock(view.dir_fd)
        if lock_fd is LOCK_BUSY:
            return Claim("busy", "dispatch_lock_held")
        try:
            _assert_contained(view)
            if clock() >= queue.expires_epoch:
                raise Rejected("expired")
            _verify_pinned_files(view.dir_fd, queue)
            if _collected_exists(view.dir_fd):
                return Claim("complete", "collected_exists")
            _assert_contained(view)
        finally:
            if lock_fd is not None:
                try:
                    os.close(lock_fd)
                except OSError:
                    pass

        # Release before spawn because dispatch.py opens its own lock and
        # acquires it non-blockingly.  Its lock closes the remaining race.
        _assert_contained(view)
        if clock() >= queue.expires_epoch:
            raise Rejected("expired")
        return Claim("ready", target_path=view.target_path)
    finally:
        view.close()


def _probe_collected(base_dir: Path, queue: QueueSpec) -> bool:
    try:
        view = _inspect_target(base_dir, queue, None)
    except Rejected:
        return False
    try:
        return view.collected
    finally:
        view.close()


def _terminate_process_group(proc: subprocess.Popen, grace: float) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except OSError:
        try:
            proc.terminate()
        except OSError:
            return

    try:
        proc.wait(timeout=grace)
        return
    except subprocess.TimeoutExpired:
        pass

    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    except OSError:
        try:
            proc.kill()
        except OSError:
            return
    try:
        proc.wait(timeout=max(grace, 1.0))
    except subprocess.TimeoutExpired:
        pass


def _looks_like_lock_race(stderr: str) -> bool:
    return "BlockingIOError" in stderr and (
        "Resource temporarily unavailable" in stderr or "Errno 11" in stderr
    )


def _result(
    status: str,
    started: float,
    *,
    folder: Optional[str] = None,
    reason: Optional[str] = None,
    detail: Optional[str] = None,
    collected: bool = False,
    attempts: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    result: Dict[str, Any] = {
        "status": status,
        "folder": folder,
        "reason": reason,
        "collected": bool(collected),
        "attempts": attempts if attempts is not None else [],
        "elapsed_seconds": round(max(0.0, time.monotonic() - started), 3),
    }
    if detail is not None:
        result["detail"] = detail
    return result


def result_exit_code(result: Dict[str, Any]) -> int:
    return {
        "idle": 0,
        "busy": 0,
        "complete": 0,
        "dispatched": 0,
        "failed": 1,
        "rejected": 2,
        "timeout": 124,
    }.get(str(result.get("status")), 1)


def run_once(
    base_dir: Optional[os.PathLike] = None,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    retry_delay: float = DEFAULT_RETRY_DELAY,
    kill_grace: float = DEFAULT_KILL_GRACE,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """Validate the single queued round and run at most one dispatch child per attempt."""
    if isinstance(timeout, bool) or not math.isfinite(float(timeout)) or float(timeout) <= 0:
        raise ValueError("timeout must be a positive finite number")
    if isinstance(retries, bool) or not isinstance(retries, int) or retries < 0:
        raise ValueError("retries must be a non-negative integer")
    if isinstance(retry_delay, bool) or not math.isfinite(float(retry_delay)) or float(retry_delay) < 0:
        raise ValueError("retry_delay must be a non-negative finite number")
    if isinstance(kill_grace, bool) or not math.isfinite(float(kill_grace)) or float(kill_grace) < 0:
        raise ValueError("kill_grace must be a non-negative finite number")

    timeout_f = float(timeout)
    retry_delay_f = float(retry_delay)
    kill_grace_f = float(kill_grace)
    started = time.monotonic()
    resident = _base_dir(base_dir)
    attempts: List[Dict[str, Any]] = []
    folder: Optional[str] = None

    try:
        queue = load_queue(resident)
    except Rejected as exc:
        return _result("rejected", started, reason=exc.reason, detail=exc.detail)
    except OSError as exc:
        return _result("rejected", started, reason="queue_unavailable", detail=exc.strerror)

    if queue is None:
        return _result("idle", started, reason="queue_empty")
    folder = queue.folder

    for attempt_number in range(1, retries + 2):
        try:
            claim = _claim(resident, queue, clock)
        except Rejected as exc:
            return _result(
                "rejected",
                started,
                folder=folder,
                reason=exc.reason,
                detail=exc.detail,
                attempts=attempts,
            )

        if claim.kind == "complete":
            return _result(
                "complete",
                started,
                folder=folder,
                reason=claim.reason,
                collected=True,
                attempts=attempts,
            )
        if claim.kind == "busy":
            return _result(
                "busy",
                started,
                folder=folder,
                reason=claim.reason,
                attempts=attempts,
            )

        assert claim.target_path is not None
        attempt_started = time.monotonic()
        timed_out = False
        stderr_text = ""
        returncode: Optional[int] = None
        spawn_error: Optional[str] = None

        # Keep worker output out of the JSON receipt. Inspect only the final
        # diagnostic bytes for the lock race and never buffer a long run in RAM.
        with tempfile.TemporaryFile() as diagnostic:
            try:
                proc = subprocess.Popen(
                    [sys.executable, "-Bu", "dispatch.py"],
                    cwd=str(claim.target_path),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=diagnostic,
                    start_new_session=True,
                    close_fds=True,
                )
            except OSError as exc:
                spawn_error = "%s: %s" % (type(exc).__name__, exc.strerror or str(exc))
            else:
                try:
                    proc.wait(timeout=timeout_f)
                except subprocess.TimeoutExpired:
                    timed_out = True
                    _terminate_process_group(proc, kill_grace_f)
                    proc.wait()
                except BaseException:
                    _terminate_process_group(proc, kill_grace_f)
                    raise
                returncode = proc.returncode
                diagnostic.seek(max(0, diagnostic.tell() - LOCK_DIAGNOSTIC_BYTES))
                stderr_text = diagnostic.read(LOCK_DIAGNOSTIC_BYTES).decode("utf-8", errors="replace")

        attempt: Dict[str, Any] = {
            "attempt": attempt_number,
            "returncode": returncode,
            "timed_out": timed_out,
            "duration_seconds": round(max(0.0, time.monotonic() - attempt_started), 3),
        }
        if spawn_error is not None:
            attempt["error"] = spawn_error
        attempts.append(attempt)

        if not timed_out and returncode == 0:
            collected = _probe_collected(resident, queue)
            return _result(
                "complete" if collected else "dispatched",
                started,
                folder=folder,
                reason="collected_exists" if collected else "child_exit_0",
                collected=collected,
                attempts=attempts,
            )

        if not timed_out and _looks_like_lock_race(stderr_text):
            return _result(
                "busy",
                started,
                folder=folder,
                reason="dispatch_lock_held",
                attempts=attempts,
            )

        if attempt_number <= retries:
            if retry_delay_f:
                sleep(retry_delay_f)
            continue

        if timed_out:
            return _result(
                "timeout",
                started,
                folder=folder,
                reason="child_timeout",
                attempts=attempts,
            )
        return _result(
            "failed",
            started,
            folder=folder,
            reason="child_spawn_failed" if spawn_error else "child_failed",
            detail=spawn_error,
            attempts=attempts,
        )

    return _result("failed", started, folder=folder, reason="unreachable")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Wake once, validate resident/queue.json, and run dispatch.py if idle."
    )
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="seconds per dispatch attempt")
    parser.add_argument("--retries", type=int, default=DEFAULT_RETRIES, help="additional attempts per wake")
    parser.add_argument("--retry-delay", type=float, default=DEFAULT_RETRY_DELAY, help="seconds between attempts")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = run_once(
            None,
            timeout=args.timeout,
            retries=args.retries,
            retry_delay=args.retry_delay,
        )
    except ValueError as exc:
        result = _result("rejected", time.monotonic(), reason="invalid_arguments", detail=str(exc))
    except OSError as exc:
        result = _result("failed", time.monotonic(), reason="os_error", detail=exc.strerror)
    sys.stdout.write(json.dumps(result, ensure_ascii=True, sort_keys=True, separators=(",", ":")) + "\n")
    sys.stdout.flush()
    return result_exit_code(result)


if __name__ == "__main__":
    sys.exit(main())
