"""Bounded trusted-SSH transport for one claimed Dawn AutoDL job.

The caller supplies trusted connection settings and local paths.  This module
opens one strict SSH session, uploads only the fixed executor, claimed job and
ordinary experiment files, runs the existing executor in a new private remote
directory, and verifies every downloaded artifact before returning its report.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import math
import os
import re
import shlex
import shutil
import stat
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO

MAGIC = b"VIBELUTION-R4-TRANSPORT-V1\n"
DEFAULT_REMOTE_PYTHON = "/root/miniconda3/bin/python"
EXECUTOR_MEMBER = "runner/research_dawn_gpu_exec.py"
CLAIMED_MEMBER = "claimed.json"
REPORT_NAME = "report.json"
LOG_NAME = "execution.log"
CHECKPOINT_MEMBER = "result/checkpoint.pt"

MAX_CLAIMED_BYTES = 1 << 20
MAX_EXECUTOR_BYTES = 16 << 20
MAX_REPORT_BYTES = 1 << 20
MAX_LOG_BYTES = 64 << 20
MAX_CHECKPOINT_BYTES = 32 << 30
MAX_INPUT_BYTES = 32 << 30
MAX_INPUT_FILES = 4096
MAX_WIRE_HEADER = 4 << 20

UPLOAD_TIMEOUT_SECONDS = 60.0
STARTUP_TIMEOUT_SECONDS = 10.0
EXECUTION_GRACE_SECONDS = 1.0
STOP_GRACE_SECONDS = 2.0
PROCESS_KILL_GRACE_SECONDS = 0.25
TRANSFER_TIMEOUT_SECONDS = 300.0

_HEX64 = re.compile(r"[0-9a-f]{64}\Z")
_WORKER = re.compile(r"msa2-autodl-([0-9a-f]{64})\Z")
_USER = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}\Z")
_HOST_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z")
_METRIC_KEY = re.compile(r"[a-zA-Z0-9_./-]{1,96}\Z")
_REMOTE_PYTHON = re.compile(r"/[A-Za-z0-9._/-]{1,512}\Z")


class ResearchTransportError(RuntimeError):
    """Sanitized transport failure; raw SSH output and secrets are never kept."""

    code = "transport_failed"

    def __init__(self, message: str | None = None, *, code: str | None = None) -> None:
        super().__init__(message or "remote execution failed")
        if code is not None:
            self.code = code


class ResearchTransportTimeout(ResearchTransportError):
    code = "timeout"


class ResearchTransportCancelled(ResearchTransportError):
    code = "cancelled"


class ResearchTransportVerificationError(ResearchTransportError):
    code = "verification_failed"


class _ProtocolError(Exception):
    pass


class _VerificationError(Exception):
    pass


@dataclass(frozen=True)
class _TrustedTarget:
    host: str
    port: int
    user: str
    identity_file: Path
    known_hosts: Path
    python: str


@dataclass(frozen=True)
class _Upload:
    name: str
    size: int
    sha256: str
    data: bytes | None = None
    path: Path | None = None


def _resolve_ssh_command() -> tuple[str, ...]:
    if os.name == "nt":
        root = os.environ.get("SystemRoot")
        if root:
            candidate = Path(root) / "System32" / "OpenSSH" / "ssh.exe"
            if candidate.is_file():
                return (str(candidate),)
    else:
        for candidate in (Path("/usr/bin/ssh"), Path("/bin/ssh")):
            if candidate.is_file():
                return (str(candidate),)
    found = shutil.which("ssh")
    if found:
        return (os.path.abspath(found),)
    return ()


# Fixed command prefix. Tests may replace this tuple with a local Python fake.
SSH_COMMAND = _resolve_ssh_command()


def _is_reparse(path: Path, mode: int | None = None) -> bool:
    if mode is None:
        try:
            mode = path.lstat().st_mode
        except OSError:
            return False
    if stat.S_ISLNK(mode):
        return True
    junction = getattr(path, "is_junction", None)
    try:
        return bool(junction and junction())
    except OSError:
        return True


def _strict_json(raw: bytes) -> Any:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        value: dict[str, Any] = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("duplicate key")
            value[key] = item
        return value

    return json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=unique,
        parse_constant=lambda value: (_ for _ in ()).throw(ValueError(value)),
    )


def _canonical_sha256(value: Any) -> str:
    raw = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _target_path(value: Any) -> Path:
    if isinstance(value, bytes):
        raise ResearchTransportError("invalid trusted SSH target")
    try:
        raw = os.fspath(value)
    except TypeError:
        raise ResearchTransportError("invalid trusted SSH target") from None
    if type(raw) is not str or not raw or "\x00" in raw or any(ord(ch) < 32 for ch in raw):
        raise ResearchTransportError("invalid trusted SSH target")
    path = Path(raw)
    if not path.is_absolute():
        raise ResearchTransportError("invalid trusted SSH target")
    try:
        resolved = path.resolve(strict=True)
        info = resolved.stat()
    except (OSError, RuntimeError, ValueError):
        raise ResearchTransportError("trusted SSH file unavailable") from None
    if not stat.S_ISREG(info.st_mode):
        raise ResearchTransportError("trusted SSH file unavailable")
    return resolved


def _validate_target(raw: Any) -> _TrustedTarget:
    if type(raw) is not dict:
        raise ResearchTransportError("invalid trusted SSH target")
    required = {"host", "port", "user", "identity_file", "known_hosts"}
    allowed = required | {"python"}
    if not required <= set(raw) or not set(raw) <= allowed:
        raise ResearchTransportError("invalid trusted SSH target")

    host = raw["host"]
    valid_host = type(host) is str and 0 < len(host) <= 253 and host.strip() == host
    if valid_host:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            labels = host.split(".")
            valid_host = bool(labels) and all(_HOST_LABEL.fullmatch(label) for label in labels)
    if not valid_host:
        raise ResearchTransportError("invalid trusted SSH target")

    port = raw["port"]
    if type(port) is not int or not 1 <= port <= 65535:
        raise ResearchTransportError("invalid trusted SSH target")
    user = raw["user"]
    if type(user) is not str or _USER.fullmatch(user) is None:
        raise ResearchTransportError("invalid trusted SSH target")

    python = raw.get("python", DEFAULT_REMOTE_PYTHON)
    if (
        type(python) is not str
        or _REMOTE_PYTHON.fullmatch(python) is None
        or PurePosixPath(python).is_absolute() is False
        or str(PurePosixPath(python)) != python
        or python == "/"
        or any(part in {"", ".", ".."} for part in PurePosixPath(python).parts)
    ):
        raise ResearchTransportError("invalid trusted SSH target")

    return _TrustedTarget(
        host=host,
        port=port,
        user=user,
        identity_file=_target_path(raw["identity_file"]),
        known_hosts=_target_path(raw["known_hosts"]),
        python=python,
    )


def _safe_ssh_env() -> dict[str, str]:
    if os.name == "nt":
        allowed = {"SystemRoot", "SystemDrive", "WINDIR", "TEMP", "TMP"}
        env = {key: value for key, value in os.environ.items() if key in allowed}
        root = env.get("SystemRoot")
        if root:
            env["PATH"] = os.pathsep.join(
                [str(Path(root) / "System32" / "OpenSSH"), str(Path(root) / "System32"), root]
            )
        return env
    return {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "LANG": "C"}


def _option_path(path: Path) -> str:
    value = path.as_posix()
    if any(ch.isspace() for ch in value):
        if "\"" in value:
            raise ResearchTransportError("invalid trusted SSH target")
        value = f'"{value}"'
    return value


def _ssh_arguments(target: _TrustedTarget, remote_command: str) -> list[str]:
    options = [
        ("-F", os.devnull),
        ("-o", "BatchMode=yes"),
        ("-o", "StrictHostKeyChecking=yes"),
        ("-o", f"UserKnownHostsFile={_option_path(target.known_hosts)}"),
        ("-o", f"GlobalKnownHostsFile={os.devnull}"),
        ("-o", "UpdateHostKeys=no"),
        ("-o", "IdentitiesOnly=yes"),
        ("-o", "PasswordAuthentication=no"),
        ("-o", "KbdInteractiveAuthentication=no"),
        ("-o", "HostbasedAuthentication=no"),
        ("-o", "GSSAPIAuthentication=no"),
        ("-o", "PreferredAuthentications=publickey"),
        ("-o", "ForwardAgent=no"),
        ("-o", "ForwardX11=no"),
        ("-o", "ForwardX11Trusted=no"),
        ("-o", "ClearAllForwardings=yes"),
        ("-o", "Tunnel=no"),
        ("-o", "ProxyCommand=none"),
        ("-o", "ProxyJump=none"),
        ("-o", "PermitLocalCommand=no"),
        ("-o", "ControlMaster=no"),
        ("-o", "ControlPath=none"),
        ("-o", "ControlPersist=no"),
        ("-o", "RequestTTY=no"),
        ("-o", "CanonicalizeHostname=no"),
        ("-o", "ConnectTimeout=10"),
        ("-o", "ConnectionAttempts=1"),
        ("-o", "ServerAliveInterval=5"),
        ("-o", "ServerAliveCountMax=3"),
        ("-o", "SendEnv=__VIBELUTION_NO_ENV__"),
        ("-i", str(target.identity_file)),
        ("-l", target.user),
        ("-p", str(target.port)),
        "--",
        target.host,
        remote_command,
    ]
    result: list[str] = []
    for item in options:
        if isinstance(item, tuple):
            result.extend(item)
        else:
            result.append(item)
    return result


def _remote_command(target: _TrustedTarget) -> str:
    payload = base64.b64encode(_REMOTE_PROGRAM.encode("utf-8")).decode("ascii")
    bootstrap = (
        'import base64;exec(compile(base64.b64decode("'+payload+'").decode(),"'
        '<vibelution-r4-transport>","exec"))'
    )
    return f"{shlex.quote(target.python)} -E -B -c {shlex.quote(bootstrap)}"


def _read_regular_bytes(path: Path, limit: int, message: str) -> bytes:
    try:
        info = path.lstat()
        if _is_reparse(path, info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(path), flags)
        with os.fdopen(fd, "rb") as handle:
            opened = os.fstat(handle.fileno())
            if not stat.S_ISREG(opened.st_mode) or opened.st_size > limit:
                raise ValueError
            data = handle.read(limit + 1)
        if len(data) > limit:
            raise ValueError
        return data
    except (OSError, ValueError):
        raise ResearchTransportError(message) from None


def _load_claimed(path: Path) -> tuple[bytes, dict[str, str]]:
    raw = _read_regular_bytes(path, MAX_CLAIMED_BYTES, "claimed snapshot is invalid")
    try:
        data = _strict_json(raw)
        if type(data) is not dict or data.get("status") != "running" or type(data.get("spec")) is not dict:
            raise ValueError
        spec_hash = data.get("specHash")
        if type(spec_hash) is not str or _HEX64.fullmatch(spec_hash) is None:
            raise ValueError
        if _canonical_sha256(data["spec"]) != spec_hash:
            raise ValueError
        worker = data.get("workerId")
        match = _WORKER.fullmatch(worker) if type(worker) is str else None
        if match is None:
            raise ValueError
        team, job = data.get("teamId"), data.get("jobId")
        if (
            type(team) is not str
            or not team
            or type(job) is not str
            or not job
            or data["spec"].get("teamId") != team
        ):
            raise ValueError
        return raw, {"spec_hash": spec_hash, "quote_digest": match.group(1)}
    except (UnicodeDecodeError, ValueError, TypeError, KeyError, RecursionError):
        raise ResearchTransportError("claimed snapshot is invalid") from None


def _unsafe_directory(path: Path) -> bool:
    try:
        home = Path.home().resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        home = None
    if path == Path(path.anchor) or (home is not None and (path == home or path in home.parents)):
        return True
    if os.name == "nt":
        roots = [
            Path(value).resolve(strict=False)
            for key in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData")
            if (value := os.environ.get(key))
        ]
    else:
        roots = [
            Path(value)
            for value in ("/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/proc", "/run", "/sbin", "/sys", "/usr", "/var")
        ]
    return any(path == root or root in path.parents for root in roots)


def _validate_experiment(raw: Path) -> Path:
    try:
        raw_info = raw.lstat()
    except OSError:
        raise ResearchTransportError("experiment directory is missing") from None
    if _is_reparse(raw, raw_info.st_mode) or not stat.S_ISDIR(raw_info.st_mode):
        raise ResearchTransportError("experiment directory must be a real directory")
    try:
        resolved = raw.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise ResearchTransportError("experiment directory is missing") from None
    if _unsafe_directory(resolved) or not resolved.is_dir():
        raise ResearchTransportError("experiment directory is unsafe")
    return resolved


def _validate_output(raw: Path, experiment: Path) -> Path:
    if os.path.lexists(raw):
        raise ResearchTransportError("output directory already exists")
    try:
        resolved = raw.resolve(strict=False)
    except (OSError, RuntimeError, ValueError):
        raise ResearchTransportError("output directory is invalid") from None
    if (
        resolved.parent == resolved
        or os.path.lexists(resolved)
        or not resolved.parent.is_dir()
        or _unsafe_directory(resolved)
        or resolved == experiment
        or resolved in experiment.parents
        or experiment in resolved.parents
    ):
        raise ResearchTransportError("output directory is unsafe")
    return resolved


def _validate_stop(raw: Path, experiment: Path, output: Path) -> Path:
    try:
        resolved = raw.resolve(strict=False)
        parent = resolved.parent.resolve(strict=True)
    except (OSError, RuntimeError, ValueError):
        raise ResearchTransportError("stop file path is invalid") from None
    stop = parent / resolved.name
    if (
        not parent.is_dir()
        or stop == experiment
        or experiment in stop.parents
        or stop == output
        or output in stop.parents
    ):
        raise ResearchTransportError("stop file path is unsafe")
    return stop


def _valid_component(name: str) -> bool:
    return bool(
        name
        and name not in {".", ".."}
        and "\\" not in name
        and not any(ord(ch) < 32 or ord(ch) == 127 for ch in name)
    )


def _hash_regular_path(path: Path) -> tuple[int, str]:
    try:
        info = path.lstat()
        if _is_reparse(path, info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise ValueError
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(path), flags)
        with os.fdopen(fd, "rb") as handle:
            opened = os.fstat(handle.fileno())
            if not stat.S_ISREG(opened.st_mode):
                raise ValueError
            digest = hashlib.sha256()
            size = 0
            while chunk := handle.read(1 << 20):
                size += len(chunk)
                if size > MAX_INPUT_BYTES:
                    raise ValueError
                digest.update(chunk)
            if size != opened.st_size:
                raise ValueError
            return size, digest.hexdigest()
    except (OSError, ValueError):
        raise ResearchTransportError("experiment file is invalid or unreadable") from None


def _scan_experiment(root: Path) -> list[tuple[str, Path]]:
    found: list[tuple[str, Path]] = []

    def walk(directory: Path, parts: tuple[str, ...]) -> None:
        try:
            with os.scandir(directory) as iterator:
                entries = sorted(iterator, key=lambda item: item.name)
        except OSError:
            raise ResearchTransportError("experiment directory is unreadable") from None
        for entry in entries:
            name = entry.name
            if not _valid_component(name):
                raise ResearchTransportError("experiment contains an unsafe path")
            path = Path(entry.path)
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                raise ResearchTransportError("experiment file is invalid or unreadable") from None
            if _is_reparse(path, info.st_mode):
                raise ResearchTransportError("experiment cannot contain symlinks")
            child = (*parts, name)
            if stat.S_ISDIR(info.st_mode):
                walk(path, child)
            elif stat.S_ISREG(info.st_mode):
                relative = "/".join(child)
                found.append((f"experiment/{relative}", path))
                if len(found) > MAX_INPUT_FILES - 2:
                    raise ResearchTransportError("experiment contains too many files")
            else:
                raise ResearchTransportError("experiment contains a non-regular file")

    walk(root, ())
    return found


def _collect_uploads(experiment: Path, claimed_raw: bytes) -> list[_Upload]:
    executor = Path(__file__).resolve().with_name("research_dawn_gpu_exec.py")
    runner = _read_regular_bytes(executor, MAX_EXECUTOR_BYTES, "executor script is invalid")
    uploads = [
        _Upload(EXECUTOR_MEMBER, len(runner), hashlib.sha256(runner).hexdigest(), data=runner),
        _Upload(CLAIMED_MEMBER, len(claimed_raw), hashlib.sha256(claimed_raw).hexdigest(), data=claimed_raw),
    ]
    for name, path in _scan_experiment(experiment):
        size, digest = _hash_regular_path(path)
        uploads.append(_Upload(name, size, digest, path=path))
    total = sum(item.size for item in uploads)
    if len(uploads) > MAX_INPUT_FILES or total > MAX_INPUT_BYTES:
        raise ResearchTransportError("experiment upload exceeds transport bounds")
    return uploads


def _write_all(stream: BinaryIO, data: bytes | bytearray | memoryview) -> None:
    view = memoryview(data)
    while view:
        written = stream.write(view)
        if written is None or written <= 0:
            raise OSError("short write")
        view = view[written:]


def _read_exact(stream: BinaryIO, amount: int) -> bytes:
    result = bytearray()
    while len(result) < amount:
        chunk = stream.read(amount - len(result))
        if not chunk:
            raise EOFError
        result.extend(chunk)
    return bytes(result)


def _read_magic(stream: BinaryIO) -> None:
    result = bytearray()
    while len(result) <= len(MAGIC):
        byte = stream.read(1)
        if not byte:
            raise EOFError
        result.extend(byte)
        if byte == b"\n":
            break
    if bytes(result) != MAGIC:
        raise _ProtocolError


def _frame_bytes(payload: dict[str, Any]) -> bytes:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return len(raw).to_bytes(8, "big") + raw


def _read_remote_frame(stream: BinaryIO) -> dict[str, Any]:
    amount = int.from_bytes(_read_exact(stream, 8), "big")
    if not 0 < amount <= MAX_WIRE_HEADER:
        raise _ProtocolError
    raw = _read_exact(stream, amount)
    try:
        value = _strict_json(raw)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise _ProtocolError from None
    if type(value) is not dict:
        raise _ProtocolError
    return value


def _write_upload(writer: BinaryIO, uploads: list[_Upload], max_seconds: int) -> None:
    header = {
        "maxSeconds": max_seconds,
        "files": [
            {"name": item.name, "size": item.size, "sha256": item.sha256}
            for item in uploads
        ],
    }
    _write_all(writer, MAGIC + _frame_bytes(header))
    for item in uploads:
        if item.data is not None:
            _write_all(writer, item.data)
            continue
        assert item.path is not None
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(str(item.path), flags)
            with os.fdopen(fd, "rb") as handle:
                info = os.fstat(handle.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_size != item.size:
                    raise OSError("changed")
                digest = hashlib.sha256()
                sent = 0
                while chunk := handle.read(1 << 20):
                    sent += len(chunk)
                    if sent > item.size:
                        raise OSError("changed")
                    digest.update(chunk)
                    _write_all(writer, chunk)
                if sent != item.size or digest.hexdigest() != item.sha256:
                    raise OSError("changed")
        except OSError:
            raise ResearchTransportError("input file changed during upload") from None


def _download_one(stream: BinaryIO, path: Path, size: int, expected: str) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags, 0o600)
    except OSError:
        raise ResearchTransportError("output file cannot be created") from None
    digest = hashlib.sha256()
    remaining = size
    with os.fdopen(fd, "wb") as handle:
        while remaining:
            chunk = stream.read(min(1 << 20, remaining))
            if not chunk:
                raise _ProtocolError
            handle.write(chunk)
            digest.update(chunk)
            remaining -= len(chunk)
        handle.flush()
    if digest.hexdigest() != expected:
        raise _VerificationError


def _download_result(stream: BinaryIO, frame: dict[str, Any], output: Path) -> None:
    if set(frame) != {"type", "files"} or type(frame.get("files")) is not list:
        raise _ProtocolError
    expected = [
        (REPORT_NAME, REPORT_NAME, 0, MAX_REPORT_BYTES),
        (LOG_NAME, LOG_NAME, 0, MAX_LOG_BYTES),
        (CHECKPOINT_MEMBER, "result/checkpoint.pt", 1, MAX_CHECKPOINT_BYTES),
    ]
    items = frame["files"]
    if len(items) != len(expected):
        raise _ProtocolError
    checked: list[tuple[Path, int, str]] = []
    for item, (name, relative, low, high) in zip(items, expected):
        if type(item) is not dict or set(item) != {"name", "size", "sha256"} or item.get("name") != name:
            raise _ProtocolError
        size, digest = item.get("size"), item.get("sha256")
        if type(size) is not int or not low <= size <= high or type(digest) is not str or _HEX64.fullmatch(digest) is None:
            raise _ProtocolError
        checked.append((output / relative, size, digest))
    try:
        os.mkdir(output, 0o700)
        os.mkdir(output / "result", 0o700)
    except OSError:
        raise ResearchTransportError("output directory cannot be created") from None
    for path, size, digest in checked:
        _download_one(stream, path, size, digest)


def _hash_downloaded(path: Path, *, nonempty: bool, maximum: int) -> str:
    try:
        info = path.lstat()
        if (
            _is_reparse(path, info.st_mode)
            or not stat.S_ISREG(info.st_mode)
            or info.st_size > maximum
            or (nonempty and info.st_size == 0)
        ):
            raise ValueError
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(path), flags)
        with os.fdopen(fd, "rb") as handle:
            opened = os.fstat(handle.fileno())
            if not stat.S_ISREG(opened.st_mode) or opened.st_size != info.st_size:
                raise ValueError
            digest = hashlib.sha256()
            while chunk := handle.read(1 << 20):
                digest.update(chunk)
            return digest.hexdigest()
    except (OSError, ValueError):
        raise _VerificationError from None


def _verify_result(output: Path, claimed: dict[str, str]) -> dict[str, Any]:
    try:
        raw = _read_regular_bytes(output / REPORT_NAME, MAX_REPORT_BYTES, "verification")
        report = _strict_json(raw)
    except (ResearchTransportError, UnicodeDecodeError, ValueError, RecursionError):
        raise _VerificationError from None
    keys = {"specHash", "quoteDigest", "checkpointHash", "logHash", "metrics"}
    if type(report) is not dict or set(report) != keys:
        raise _VerificationError
    if report.get("specHash") != claimed["spec_hash"] or report.get("quoteDigest") != claimed["quote_digest"]:
        raise _VerificationError
    checkpoint_hash, log_hash = report.get("checkpointHash"), report.get("logHash")
    if (
        type(checkpoint_hash) is not str
        or _HEX64.fullmatch(checkpoint_hash) is None
        or type(log_hash) is not str
        or _HEX64.fullmatch(log_hash) is None
    ):
        raise _VerificationError
    metrics = report.get("metrics")
    if type(metrics) is not dict or not 1 <= len(metrics) <= 128:
        raise _VerificationError
    for key, value in metrics.items():
        numeric = type(value) is float and math.isfinite(value) or (
            type(value) is int and -(2**63) <= value <= 2**63 - 1
        )
        if type(key) is not str or _METRIC_KEY.fullmatch(key) is None or not numeric:
            raise _VerificationError
    log_digest = _hash_downloaded(output / LOG_NAME, nonempty=False, maximum=MAX_LOG_BYTES)
    checkpoint_digest = _hash_downloaded(
        output / "result" / "checkpoint.pt", nonempty=True, maximum=MAX_CHECKPOINT_BYTES
    )
    if log_digest != log_hash or checkpoint_digest != checkpoint_hash:
        raise _VerificationError
    return {
        "specHash": report["specHash"],
        "quoteDigest": report["quoteDigest"],
        "checkpointHash": checkpoint_hash,
        "logHash": log_hash,
        "metrics": metrics,
    }


def _launch_ssh(arguments: list[str]) -> subprocess.Popen[bytes]:
    if not SSH_COMMAND or not os.path.isabs(SSH_COMMAND[0]):
        raise ResearchTransportError("SSH executable unavailable")
    options: dict[str, Any] = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.DEVNULL,
        "shell": False,
        "env": _safe_ssh_env(),
        "bufsize": 0,
    }
    if os.name == "nt":
        options["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        return subprocess.Popen([*SSH_COMMAND, *arguments], **options)
    except (OSError, ValueError):
        raise ResearchTransportError("SSH transport unavailable") from None


def _exchange(
    process: subprocess.Popen[bytes],
    uploads: list[_Upload],
    max_seconds: int,
    output: Path,
    stop_path: Path,
    claimed: dict[str, str],
) -> dict[str, Any]:
    assert process.stdin is not None and process.stdout is not None
    stdin, stdout = process.stdin, process.stdout
    done = threading.Event()
    lock = threading.Lock()
    state: dict[str, Any] = {
        "upload_done": False,
        "upload_done_at": None,
        "upload_error": False,
        "started_at": None,
        "final_kind": None,
        "download_deadline": None,
        "termination": None,
        "stop_sent": False,
    }

    def update(**values: Any) -> None:
        with lock:
            state.update(values)

    def snapshot() -> dict[str, Any]:
        with lock:
            return dict(state)

    def writer() -> None:
        try:
            _write_upload(stdin, uploads, max_seconds)
            update(upload_done_at=time.monotonic(), upload_done=True)
        except ResearchTransportError:
            update(upload_error=True)
        except (OSError, ValueError):
            update(upload_error=True)

    def stop_remote() -> None:
        with lock:
            if state["stop_sent"]:
                return
            state["stop_sent"] = True
        try:
            _write_all(stdin, b"\x01")
        except (OSError, ValueError):
            pass

    def kill_process() -> None:
        if process.poll() is None:
            try:
                process.kill()
            except OSError:
                pass

    def controller() -> None:
        spawned = time.monotonic()
        stop_kill_at: float | None = None
        timeout_kill_at: float | None = None
        while not done.is_set():
            now = time.monotonic()
            current = snapshot()
            if current["termination"] is not None:
                return
            cancel_present = os.path.lexists(stop_path)
            if cancel_present:
                if not current["upload_done"]:
                    update(termination="cancel")
                    kill_process()
                    return
                if current["final_kind"] is not None:
                    update(termination="cancel")
                    kill_process()
                    return
                stop_remote()
                if stop_kill_at is None:
                    stop_kill_at = now + STOP_GRACE_SECONDS
                elif now >= stop_kill_at:
                    update(termination="cancel")
                    kill_process()
                    return
            if current["upload_error"]:
                update(termination="input_failed")
                kill_process()
                return
            if not current["upload_done"] and now - spawned > UPLOAD_TIMEOUT_SECONDS:
                update(termination="timeout")
                kill_process()
                return
            if (
                current["upload_done"]
                and current["started_at"] is None
                and current["final_kind"] is None
                and now - current["upload_done_at"] > STARTUP_TIMEOUT_SECONDS
            ):
                update(termination="timeout")
                kill_process()
                return
            if (
                current["started_at"] is not None
                and current["final_kind"] is None
                and now - current["started_at"] > max_seconds + EXECUTION_GRACE_SECONDS
            ):
                stop_remote()
                if timeout_kill_at is None:
                    timeout_kill_at = now + PROCESS_KILL_GRACE_SECONDS
                elif now >= timeout_kill_at:
                    update(termination="timeout")
                    kill_process()
                    return
            if (
                current["final_kind"] == "ok"
                and current["download_deadline"] is not None
                and now > current["download_deadline"]
            ):
                update(termination="timeout")
                kill_process()
                return
            done.wait(0.03)

    writer_thread = threading.Thread(target=writer, name="r4-upload", daemon=True)
    controller_thread = threading.Thread(target=controller, name="r4-control", daemon=True)
    writer_thread.start()
    controller_thread.start()

    result: dict[str, Any] | None = None
    remote_code: str | None = None
    protocol_failed = False
    verification_failed = False
    try:
        _read_magic(stdout)
        first = _read_remote_frame(stdout)
        if first == {"type": "started"}:
            update(started_at=time.monotonic())
            second = _read_remote_frame(stdout)
        elif first.get("type") == "error":
            second = first
        else:
            raise _ProtocolError
        if second.get("type") == "error":
            code = second.get("code")
            remote_code = code if type(code) is str and code in {"cancelled", "timeout", "failed"} else "failed"
            update(final_kind="error")
        elif second.get("type") == "files":
            update(final_kind="ok", download_deadline=time.monotonic() + TRANSFER_TIMEOUT_SECONDS)
            _download_result(stdout, second, output)
            result = _verify_result(output, claimed)
            update(final_kind="done")
        else:
            raise _ProtocolError
    except _VerificationError:
        verification_failed = True
    except (_ProtocolError, EOFError, OSError, ResearchTransportError):
        protocol_failed = True
    finally:
        final_state = snapshot()
        normal_completion = result is not None or remote_code is not None
        done.set()
        try:
            stdin.close()
        except OSError:
            pass
        if not normal_completion and process.poll() is None:
            kill_process()
        try:
            return_code = process.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            kill_process()
            return_code = process.wait(timeout=2.0)
        writer_thread.join(timeout=2.0)
        controller_thread.join(timeout=2.0)
        try:
            stdout.close()
        except OSError:
            pass

    termination = final_state["termination"]
    if termination == "cancel" or remote_code == "cancelled":
        raise ResearchTransportCancelled("remote execution cancelled")
    if termination == "timeout" or remote_code == "timeout":
        raise ResearchTransportTimeout("remote execution timed out")
    if verification_failed:
        raise ResearchTransportVerificationError("remote result verification failed")
    if final_state["upload_error"] or termination == "input_failed":
        raise ResearchTransportError("input file changed during upload")
    if remote_code is not None:
        raise ResearchTransportError("remote execution failed")
    if protocol_failed or return_code != 0 or result is None:
        raise ResearchTransportError("SSH transport failed")
    return result


def run_remote(
    *,
    target: dict[str, Any],
    claimed_file: Path,
    experiment_dir: Path,
    output_dir: Path,
    stop_file: Path,
    max_seconds: int,
) -> dict[str, Any]:
    """Run one claimed job over strict SSH and return its verified report."""

    if type(max_seconds) is not int or not 0 < max_seconds <= 2**31 - 1:
        raise ResearchTransportError("max_seconds must be a positive integer")
    trusted = _validate_target(target)
    claimed_raw, claimed_info = _load_claimed(Path(claimed_file))
    experiment = _validate_experiment(Path(experiment_dir))
    output = _validate_output(Path(output_dir), experiment)
    stop_path = _validate_stop(Path(stop_file), experiment, output)
    if os.path.lexists(stop_path):
        raise ResearchTransportCancelled("remote execution cancelled")
    uploads = _collect_uploads(experiment, claimed_raw)
    arguments = _ssh_arguments(trusted, _remote_command(trusted))
    process = _launch_ssh(arguments)
    return _exchange(process, uploads, max_seconds, output, stop_path, claimed_info)


_REMOTE_PROGRAM = r'''
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time

MAGIC = b"VIBELUTION-R4-TRANSPORT-V1\n"
EXECUTOR = "runner/research_dawn_gpu_exec.py"
CLAIMED = "claimed.json"
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
MAX_HEADER = 4 << 20
MAX_INPUT = 32 << 30
MAX_FILES = 4096
MAX_REPORT = 1 << 20
MAX_LOG = 64 << 20
MAX_CHECKPOINT = 32 << 30


class FdSource:
    def __init__(self, fd):
        self.fd = fd

    def read(self, amount):
        return os.read(self.fd, amount)


def read_exact(stream, amount):
    data = bytearray()
    while len(data) < amount:
        chunk = stream.read(amount - len(data))
        if not chunk:
            raise EOFError
        data.extend(chunk)
    return bytes(data)


def write_all(stream, data):
    view = memoryview(data)
    while view:
        written = stream.write(view)
        if written is None or written <= 0:
            raise OSError("short write")
        view = view[written:]


def send_frame(stream, payload):
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    write_all(stream, len(raw).to_bytes(8, "big") + raw)
    stream.flush()


def valid_name(name):
    if type(name) is not str or not name or "\\" in name:
        return False
    if name in (EXECUTOR, CLAIMED):
        return True
    if not name.startswith("experiment/"):
        return False
    parts = name[len("experiment/"):].split("/")
    if not parts:
        return False
    for part in parts:
        if part in ("", ".", "..") or any(ord(ch) < 32 or ord(ch) == 127 for ch in part):
            return False
    return True


def write_stop(path):
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(b"stop\n")
    except FileExistsError:
        pass


def inspect_file(path, minimum, maximum):
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags)
    handle = os.fdopen(fd, "rb")
    info = os.fstat(handle.fileno())
    if not stat.S_ISREG(info.st_mode) or not minimum <= info.st_size <= maximum:
        handle.close()
        raise ValueError("artifact invalid")
    digest = hashlib.sha256()
    while chunk := handle.read(1 << 20):
        digest.update(chunk)
    handle.seek(0)
    return handle, info.st_size, digest.hexdigest()


def main():
    source = FdSource(sys.stdin.fileno())
    sink = sys.stdout.buffer
    try:
        magic = bytearray()
        while len(magic) <= len(MAGIC):
            byte = source.read(1)
            if not byte:
                raise EOFError
            magic.extend(byte)
            if byte == b"\n":
                break
        if bytes(magic) != MAGIC:
            raise ValueError("magic")
        amount = int.from_bytes(read_exact(source, 8), "big")
        if not 0 < amount <= MAX_HEADER:
            raise ValueError("header")
        header = json.loads(read_exact(source, amount).decode("utf-8"))
        if type(header) is not dict or set(header) != {"maxSeconds", "files"}:
            raise ValueError("header shape")
        max_seconds = header["maxSeconds"]
        specs = header["files"]
        if type(max_seconds) is not int or not 0 < max_seconds <= 2 ** 31 - 1:
            raise ValueError("limit")
        if type(specs) is not list or not 1 <= len(specs) <= MAX_FILES:
            raise ValueError("files")
        names = set()
        total = 0
        clean = []
        for spec in specs:
            if type(spec) is not dict or set(spec) != {"name", "size", "sha256"}:
                raise ValueError("file spec")
            name, size, digest = spec["name"], spec["size"], spec["sha256"]
            if not valid_name(name) or name in names:
                raise ValueError("file name")
            if type(size) is not int or not 0 <= size <= MAX_INPUT:
                raise ValueError("file size")
            if type(digest) is not str or HEX64.fullmatch(digest) is None:
                raise ValueError("file digest")
            total += size
            if total > MAX_INPUT:
                raise ValueError("total size")
            names.add(name)
            clean.append((name, size, digest))
        if EXECUTOR not in names or CLAIMED not in names or not any(name.startswith("experiment/") for name in names):
            raise ValueError("required files")

        root = tempfile.mkdtemp(prefix="vibelution-r4-")
        try:
            os.chmod(root, 0o700)
        except OSError:
            pass
        for name, size, digest in clean:
            path = os.path.join(root, *name.split("/"))
            parent = os.path.dirname(path)
            os.makedirs(parent, mode=0o700, exist_ok=True)
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            fd = os.open(path, flags, 0o600)
            hashing = hashlib.sha256()
            remaining = size
            with os.fdopen(fd, "wb") as handle:
                while remaining:
                    chunk = source.read(min(1 << 20, remaining))
                    if not chunk:
                        raise EOFError
                    handle.write(chunk)
                    hashing.update(chunk)
                    remaining -= len(chunk)
            if hashing.hexdigest() != digest:
                raise ValueError("upload digest")

        write_all(sink, MAGIC)
        sink.flush()
        send_frame(sink, {"type": "started"})
        stop_event = threading.Event()

        def watch_stdin():
            try:
                os.read(source.fd, 1)
            except Exception:
                pass
            finally:
                stop_event.set()

        threading.Thread(target=watch_stdin, daemon=True).start()
        stop_path = os.path.join(root, "stop.request")
        result_root = os.path.join(root, "fresh-output")
        runner = os.path.join(root, *EXECUTOR.split("/"))
        claimed = os.path.join(root, CLAIMED)
        experiment = os.path.join(root, "experiment")
        if not os.path.isabs(sys.executable):
            raise ValueError("python")
        command = [
            sys.executable, "-E", "-B", "-X", "utf8", runner,
            "--job-json", claimed, "--experiment-dir", experiment,
            "--output-root", result_root, "--max-seconds", str(max_seconds),
            "--stop-file", stop_path,
        ]
        options = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "cwd": root}
        child = subprocess.Popen(command, **options)
        stop_written = False
        while child.poll() is None:
            if stop_event.is_set() and not stop_written:
                write_stop(stop_path)
                stop_written = True
            time.sleep(0.03)
        return_code = child.wait()
        if stop_event.is_set() and return_code == 0:
            return_code = 4
        if return_code == 4 or (stop_event.is_set() and return_code != 0):
            send_frame(sink, {"type": "error", "code": "cancelled"})
            return
        if return_code == 124:
            send_frame(sink, {"type": "error", "code": "timeout"})
            return
        if return_code != 0:
            send_frame(sink, {"type": "error", "code": "failed"})
            return

        artifacts = [
            ("report.json", os.path.join(result_root, "report.json"), 0, MAX_REPORT),
            ("execution.log", os.path.join(result_root, "execution.log"), 0, MAX_LOG),
            ("result/checkpoint.pt", os.path.join(result_root, "result", "checkpoint.pt"), 1, MAX_CHECKPOINT),
        ]
        opened = []
        try:
            for name, path, minimum, maximum in artifacts:
                handle, size, digest = inspect_file(path, minimum, maximum)
                opened.append((name, handle, size, digest))
            send_frame(sink, {"type": "files", "files": [
                {"name": name, "size": size, "sha256": digest} for name, handle, size, digest in opened
            ]})
            for name, handle, size, digest in opened:
                hashing = hashlib.sha256()
                sent = 0
                while chunk := handle.read(1 << 20):
                    sent += len(chunk)
                    hashing.update(chunk)
                    write_all(sink, chunk)
                sink.flush()
                if sent != size or hashing.hexdigest() != digest:
                    raise ValueError("artifact changed")
        finally:
            for _, handle, _, _ in opened:
                handle.close()
    except BaseException:
        try:
            send_frame(sink, {"type": "error", "code": "failed"})
        except BaseException:
            pass


main()
'''
