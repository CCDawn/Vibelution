#!/usr/bin/env python3
"""Two-phase msa2 scheduler for one approved, already-purchased R4 AutoDL job.

``run`` verifies the local accepted-order evidence, binds the rental to its
approved quote, arms platform shutdown, transfers one experiment, and always
stops and reads back the instance in ``finally``.  ``settle`` waits for (or
receives later) an offline-verified settled statement and submits a fresh
claim for the original quote plus the saved report and whole receipt.

This module uses only the Python standard library.  It never creates orders,
never calls AutoDL itself, and never prints credentials or raw SSH output.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import ipaddress
import json
import math
import os
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath
from typing import Any, Sequence


SCHEMA_VERSION = 1
MAX_JSON_BYTES = 512 * 1024
MAX_ORDER_BYTES = 256 * 1024
MAX_STATEMENT_BYTES = 4 * 1024 * 1024
MAX_SOURCE_BYTES = 64 * 1024 * 1024
MAX_BILLING_WINDOW_BYTES = 64 * 1024
MAX_CHILD_OUTPUT = 256 * 1024
DEFAULT_SHUTDOWN_RESERVE_SECONDS = 120
TRANSPORT_GRACE_ALLOWANCE_SECONDS = 2
MAX_SAFE_MS = 9_000_000_000_000
MAX_TOTAL_CENTS = 1_000_000_000_000

HEX64 = re.compile(r"[0-9a-f]{64}\Z")
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}\Z")
MACHINE_RE = re.compile(r"[a-z0-9]{8,24}\Z")
INSTANCE_RE = re.compile(r"[a-z0-9]{8,24}-[a-z0-9]{6,24}\Z")
REGION_RE = re.compile(r"[A-Za-z0-9_-]{1,40}\Z")
ATTEMPT_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z", re.IGNORECASE)
ISO_MS_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z\Z")
HOST_LABEL_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\Z")
USER_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}\Z")
BRIDGE_UTC_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
HOST_NUMBER_RE = re.compile(r"[0-9A-Za-z]+机\Z")

BINDING_FIELDS = (
    "jobId",
    "teamId",
    "specHash",
    "quoteDigest",
    "instanceUuid",
    "machineId",
    "startedAtMs",
    "deadlineMs",
    "hourlyMills",
    "maxTotalCents",
)
BINDING_KEYS = frozenset(BINDING_FIELDS)
SHUTDOWN_FIELDS = ("instanceUuid", "machineId", "status", "stoppedAtMs", "observedAtMs", "sourceSha256")
SHUTDOWN_KEYS = frozenset(SHUTDOWN_FIELDS)
ORDER_ALLOWED = frozenset(
    {
        "status",
        "operation",
        "sourceInstanceUuid",
        "copyDataDisk",
        "optimizeSparseFiles",
        "attempt",
        "name",
        "machineId",
        "region",
        "imageUuid",
        "extraDataDiskGb",
        "quote",
        "createdAt",
        "instanceUuid",
        "acceptedAt",
        "secret",
    }
)
ORDER_REQUIRED = ORDER_ALLOWED - {"sourceInstanceUuid", "secret"}
REPORT_KEYS = frozenset({"specHash", "quoteDigest", "checkpointHash", "logHash", "metrics"})
BILLING_WINDOW_KIND = "research-r4-billing-window"
BILLING_WINDOW_KEYS = frozenset(
    {
        "schemaVersion",
        "kind",
        "instanceUuid",
        "machineId",
        "billingStartMs",
        "billingEndMs",
        "statementSha256",
        "statementSourceSha256",
    }
)
SCHEDULER_AUDIT_KEYS = frozenset(
    {
        "mode",
        "shutdownStoppedAtBasis",
        "originalBindingSha256",
        "originalShutdownSha256",
        "verificationBindingSha256",
        "verificationShutdownSha256",
        "originalInterval",
        "verificationInterval",
        "statementPeriod",
        "statementSha256",
        "statementSourceSha256",
        "billingWindowSha256",
    }
)
MANAGED_RUN_FILES = (
    "binding.json",
    "run-state.json",
    "claimed-run.json",
    "stop.flag",
    "done.flag",
    "shutdown.json",
    "power-order.json",
    "power-arm.json",
    "power-stop.json",
    "power-status.json",
    "output",
)


class SchedulerError(Exception):
    """Sanitized failure with a stable code and optional detail."""

    def __init__(self, code: str, detail: str = "", *, exit_code: int = 2, extra: dict[str, Any] | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail
        self.exit_code = exit_code
        self.extra = extra or {}

    def payload(self) -> dict[str, Any]:
        error: dict[str, Any] = {"code": self.code}
        if self.detail:
            error["detail"] = self.detail
        result: dict[str, Any] = {"ok": False, "error": error}
        result.update(self.extra)
        return result


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _sha256_json(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _strict_json(raw: bytes, *, code: str) -> Any:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SchedulerError(code, "invalid_utf8") from exc

    def no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise SchedulerError(code, "duplicate_json_key")
            result[key] = value
        return result

    def reject_constant(_: str) -> Any:
        raise SchedulerError(code, "non_finite_number")

    try:
        return json.loads(text, object_pairs_hook=no_duplicates, parse_constant=reject_constant)
    except SchedulerError:
        raise
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise SchedulerError(code, "invalid_json") from exc


def _reject_remote(raw: str, *, code: str) -> Path:
    if type(raw) is not str or not raw or "\x00" in raw:
        raise SchedulerError(code, "invalid_path")
    if raw.startswith("\\\\") or raw.startswith("//"):
        raise SchedulerError(code, "remote_path_rejected")
    path = Path(raw)
    if not path.is_absolute():
        raise SchedulerError(code, "absolute_path_required")
    return path


def _private_workdir(raw: str) -> Path:
    path = _reject_remote(raw, code="invalid_work_dir")
    try:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise SchedulerError("invalid_work_dir", "real_directory_required")
        resolved = path.resolve(strict=True)
        info = resolved.lstat()
    except SchedulerError:
        raise
    except OSError as exc:
        raise SchedulerError("invalid_work_dir", "directory_unavailable") from exc
    if resolved == Path(resolved.anchor):
        raise SchedulerError("invalid_work_dir", "unsafe_directory")
    if os.name == "posix":
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise SchedulerError("work_dir_not_private", "mode_0700_required")
    return resolved


def _local_regular_file(raw: str, *, code: str, max_bytes: int) -> tuple[Path, bytes]:
    path = _reject_remote(raw, code=code)
    try:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise SchedulerError(code, "regular_file_required")
        if info.st_size > max_bytes:
            raise SchedulerError(code, "file_too_large")
        with path.open("rb") as handle:
            data = handle.read(max_bytes + 1)
    except SchedulerError:
        raise
    except OSError as exc:
        raise SchedulerError(code, "file_unavailable") from exc
    if len(data) > max_bytes:
        raise SchedulerError(code, "file_too_large")
    return path.resolve(strict=True), data


def _local_dir(raw: str, *, code: str) -> Path:
    path = _reject_remote(raw, code=code)
    try:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise SchedulerError(code, "real_directory_required")
        return path.resolve(strict=True)
    except SchedulerError:
        raise
    except OSError as exc:
        raise SchedulerError(code, "directory_unavailable") from exc


def _atomic_write_json(path: Path, value: Any, *, exclusive: bool = False) -> bytes:
    data = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if exclusive:
            if os.path.lexists(path):
                temporary.unlink(missing_ok=True)
                raise SchedulerError("file_exists", "new_file_required")
            os.link(temporary, path)
            temporary.unlink(missing_ok=True)
        else:
            os.replace(temporary, path)
        if os.name != "nt":
            try:
                dir_fd = os.open(path.parent, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass
    except SchedulerError:
        raise
    except OSError as exc:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise SchedulerError("state_io_error", "atomic_write_failed", exit_code=3) from exc
    return data


def _write_new_json(path: Path, value: Any) -> bytes:
    if os.path.lexists(path):
        raise SchedulerError("file_exists", "new_file_required")
    return _atomic_write_json(path, value, exclusive=True)


def _read_work_json(work: Path, name: str, *, max_bytes: int = MAX_JSON_BYTES, code: str = "state_invalid") -> Any:
    return _strict_json(_read_work_bytes(work, name, max_bytes=max_bytes, code=code), code=code)


def _read_work_bytes(work: Path, name: str, *, max_bytes: int = MAX_JSON_BYTES, code: str = "state_invalid") -> bytes:
    if "/" in name or "\\" in name or name in {"", ".", ".."}:
        raise SchedulerError(code, "invalid_state_name")
    path = work / name
    try:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
            raise SchedulerError(code, "state_file_invalid")
        with path.open("rb") as handle:
            data = handle.read(max_bytes + 1)
    except SchedulerError:
        raise
    except OSError as exc:
        raise SchedulerError(code, "state_file_unavailable") from exc
    if len(data) > max_bytes:
        raise SchedulerError(code, "state_file_invalid")
    return data


class _WorkLock:
    def __init__(self, work: Path) -> None:
        self.path = work / "r4.lock"
        self._owned = False

    def __enter__(self) -> "_WorkLock":
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        except FileExistsError as exc:
            raise SchedulerError("work_dir_busy", "existing_lock_requires_reconciliation", exit_code=3) from exc
        except OSError as exc:
            raise SchedulerError("state_io_error", "lock_failed", exit_code=3) from exc
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(f"pid={os.getpid()}\n".encode("ascii"))
                handle.flush()
                os.fsync(handle.fileno())
            self._owned = True
        except OSError as exc:
            raise SchedulerError("state_io_error", "lock_failed", exit_code=3) from exc
        return self

    def __exit__(self, *_: Any) -> None:
        if self._owned:
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass
            self._owned = False


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def _default_client() -> Path:
    return _repo_root() / "scripts" / "research_msa2_client.py"


def _default_transport_module() -> Path:
    return _repo_root() / "scripts" / "research_msa2_transport.py"


def _default_billing_module() -> Path:
    return _repo_root() / "scripts" / "research_autodl_billing.py"


def _default_power_script() -> Path:
    return _repo_root() / "scripts" / "research_autodl_power.mjs"


def _load_python_module(path: Path, *, label: str) -> Any:
    try:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise SchedulerError(f"{label}_unavailable", "regular_file_required", exit_code=3)
        resolved = path.resolve(strict=True)
    except SchedulerError:
        raise
    except OSError as exc:
        raise SchedulerError(f"{label}_unavailable", "file_unavailable", exit_code=3) from exc
    module_name = f"_r4_scheduler_{label}_{hashlib.sha256(str(resolved).encode()).hexdigest()[:16]}"
    try:
        spec = importlib.util.spec_from_file_location(module_name, resolved)
        if spec is None or spec.loader is None:
            raise SchedulerError(f"{label}_unavailable", "module_load_failed", exit_code=3)
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        spec.loader.exec_module(module)
        return module
    except SchedulerError:
        raise
    except Exception as exc:
        sys.modules.pop(module_name, None)
        raise SchedulerError(f"{label}_unavailable", "module_load_failed", exit_code=3) from exc


def _bridge_module() -> Any:
    path = _repo_root() / "scripts" / "research_autodl_msa2.py"
    return _load_python_module(path, label="bridge")


def _validate_ssh_target(raw: Any) -> dict[str, Any]:
    if type(raw) is not dict:
        raise SchedulerError("ssh_config_invalid", "target_must_be_object")
    required = {"host", "port", "user", "identity_file", "known_hosts"}
    allowed = required | {"python"}
    if not required <= set(raw) or not set(raw) <= allowed:
        raise SchedulerError("ssh_config_invalid", "unexpected_or_missing_field")
    host = raw["host"]
    valid_host = type(host) is str and 0 < len(host) <= 253 and host.strip() == host
    if valid_host:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            labels = host.split(".")
            valid_host = bool(labels) and all(HOST_LABEL_RE.fullmatch(label) for label in labels)
    if not valid_host:
        raise SchedulerError("ssh_config_invalid", "invalid_host")
    port = raw["port"]
    if type(port) is not int or not 1 <= port <= 65535:
        raise SchedulerError("ssh_config_invalid", "invalid_port")
    user = raw["user"]
    if type(user) is not str or not USER_RE.fullmatch(user):
        raise SchedulerError("ssh_config_invalid", "invalid_user")
    identity = _reject_remote(raw["identity_file"], code="ssh_config_invalid")
    known = _reject_remote(raw["known_hosts"], code="ssh_config_invalid")
    python = raw.get("python", "/root/miniconda3/bin/python")
    if (
        type(python) is not str
        or not python.startswith("/")
        or python == "/"
        or not PurePosixPath(python).is_absolute()
        or str(PurePosixPath(python)) != python
        or any(part in {"", ".", ".."} for part in PurePosixPath(python).parts)
        or not re.fullmatch(r"/[A-Za-z0-9._/-]{1,512}", python)
    ):
        raise SchedulerError("ssh_config_invalid", "invalid_remote_python")
    return {
        "host": host,
        "port": port,
        "user": user,
        "identity_file": str(identity),
        "known_hosts": str(known),
        "python": python,
    }


def _load_ssh_config(path_raw: str) -> tuple[dict[str, Any], str]:
    path, raw = _local_regular_file(path_raw, code="ssh_config_invalid", max_bytes=64 * 1024)
    target = _validate_ssh_target(_strict_json(raw, code="ssh_config_invalid"))
    return target, _sha256_bytes(raw)


def _parse_canonical_ms(value: Any, *, code: str) -> int:
    if type(value) is not str or not ISO_MS_RE.fullmatch(value):
        raise SchedulerError(code, "invalid_timestamp")
    from datetime import datetime, timezone

    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise SchedulerError(code, "invalid_timestamp") from exc
    ms = int(parsed.timestamp() * 1000)
    if parsed.strftime("%Y-%m-%dT%H:%M:%S.") + f"{parsed.microsecond // 1000:03d}Z" != value:
        raise SchedulerError(code, "invalid_timestamp")
    return ms


def _parse_bridge_utc(value: Any, *, code: str) -> int:
    if type(value) is not str or not BRIDGE_UTC_RE.fullmatch(value):
        raise SchedulerError(code, "invalid_timestamp")
    from datetime import datetime, timezone

    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise SchedulerError(code, "invalid_timestamp") from exc
    return int(parsed.timestamp() * 1000)


def _require_id(value: Any, *, field: str, code: str = "binding_invalid") -> str:
    if type(value) is not str or not ID_RE.fullmatch(value):
        raise SchedulerError(code, f"invalid_{field}")
    return value


def _require_hex(value: Any, *, field: str, code: str = "binding_invalid") -> str:
    if type(value) is not str or not HEX64.fullmatch(value):
        raise SchedulerError(code, f"invalid_{field}")
    return value


def _require_int(value: Any, *, field: str, low: int, high: int, code: str = "binding_invalid") -> int:
    if type(value) is not int or not low <= value <= high:
        raise SchedulerError(code, f"invalid_{field}")
    return value


def validate_binding(binding: Any) -> dict[str, Any]:
    if type(binding) is not dict or set(binding) != BINDING_KEYS:
        raise SchedulerError("binding_invalid", "schema_invalid")
    _require_id(binding["jobId"], field="jobId")
    _require_id(binding["teamId"], field="teamId")
    _require_hex(binding["specHash"], field="specHash")
    _require_hex(binding["quoteDigest"], field="quoteDigest")
    instance = binding["instanceUuid"]
    machine = binding["machineId"]
    if type(instance) is not str or not INSTANCE_RE.fullmatch(instance):
        raise SchedulerError("binding_identity_invalid", "invalid_instance")
    if type(machine) is not str or not MACHINE_RE.fullmatch(machine) or instance.split("-")[0] != machine:
        raise SchedulerError("binding_identity_invalid", "machine_instance_mismatch")
    started = _require_int(binding["startedAtMs"], field="startedAtMs", low=1, high=MAX_SAFE_MS)
    deadline = _require_int(binding["deadlineMs"], field="deadlineMs", low=1, high=MAX_SAFE_MS)
    if deadline <= started:
        raise SchedulerError("binding_time_invalid", "deadline_before_start")
    hourly = _require_int(binding["hourlyMills"], field="hourlyMills", low=1, high=MAX_SAFE_MS)
    total = _require_int(binding["maxTotalCents"], field="maxTotalCents", low=1, high=MAX_TOTAL_CENTS)
    if hourly > total * 10:
        raise SchedulerError("binding_money_invalid", "hourly_exceeds_total")
    return binding


def validate_shutdown(shutdown: Any, binding: dict[str, Any]) -> dict[str, Any]:
    if type(shutdown) is not dict:
        raise SchedulerError("shutdown_invalid", "schema_invalid")
    if set(shutdown) == SHUTDOWN_KEYS:
        projected = {key: shutdown[key] for key in SHUTDOWN_FIELDS}
    elif SHUTDOWN_KEYS <= set(shutdown):
        projected = {key: shutdown[key] for key in SHUTDOWN_FIELDS}
    else:
        raise SchedulerError("shutdown_invalid", "schema_invalid")
    if projected["status"] != "shutdown":
        raise SchedulerError("shutdown_unconfirmed", "status_not_shutdown")
    if projected["instanceUuid"] != binding["instanceUuid"] or projected["machineId"] != binding["machineId"]:
        raise SchedulerError("shutdown_mismatch", "identity_mismatch")
    stopped = _require_int(projected["stoppedAtMs"], field="stoppedAtMs", low=1, high=MAX_SAFE_MS, code="shutdown_invalid")
    observed = _require_int(projected["observedAtMs"], field="observedAtMs", low=1, high=MAX_SAFE_MS, code="shutdown_invalid")
    _require_hex(projected["sourceSha256"], field="sourceSha256", code="shutdown_invalid")
    if not binding["startedAtMs"] < stopped <= binding["deadlineMs"]:
        raise SchedulerError("shutdown_invalid", "stopped_outside_binding")
    if observed < stopped:
        raise SchedulerError("shutdown_invalid", "observed_before_stopped")
    return projected


def _validate_report(report: Any, binding: dict[str, Any], *, code: str = "report_invalid") -> dict[str, Any]:
    if type(report) is not dict or set(report) != REPORT_KEYS:
        raise SchedulerError(code, "schema_invalid")
    if report.get("specHash") != binding["specHash"] or report.get("quoteDigest") != binding["quoteDigest"]:
        raise SchedulerError(code, "binding_mismatch")
    _require_hex(report.get("checkpointHash"), field="checkpointHash", code=code)
    _require_hex(report.get("logHash"), field="logHash", code=code)
    metrics = report.get("metrics")
    if type(metrics) is not dict or not 1 <= len(metrics) <= 128:
        raise SchedulerError(code, "metrics_invalid")
    for key, value in metrics.items():
        if type(key) is not str or not re.fullmatch(r"[a-zA-Z0-9_./-]{1,96}", key):
            raise SchedulerError(code, "metrics_invalid")
        if type(value) is bool or type(value) not in (int, float):
            raise SchedulerError(code, "metrics_invalid")
        if type(value) is float and not math.isfinite(value):
            raise SchedulerError(code, "metrics_invalid")
        if type(value) is int and not -(2**63) <= value <= 2**63 - 1:
            raise SchedulerError(code, "metrics_invalid")
    return report


def verify_order_and_build_binding(
    *, state_dir: Path, team_id: str, batch_id: str, job_id: str, now_ms: int
) -> dict[str, Any]:
    bridge = _bridge_module()
    try:
        root = state_dir.resolve(strict=True)
        if not root.is_dir():
            raise SchedulerError("state_invalid", "not_a_directory")
        batch_dir = root / "batches" / bridge._batch_key(team_id, batch_id)
        state = bridge._load_state(batch_dir / "state.json", root)
        auth_digest, auth = bridge._load_authorization(batch_dir / "authorization.json")
    except SchedulerError:
        raise
    except Exception as exc:
        detail = getattr(exc, "detail", "") or getattr(exc, "code", "state_invalid")
        raise SchedulerError("binding_invalid", str(detail) or "bridge_state_invalid") from exc
    if state["status"] != "started":
        raise SchedulerError("order_not_confirmed", "batch_not_started")
    if state.get("team_id") != team_id or state.get("batch_id") != batch_id:
        raise SchedulerError("binding_invalid", "batch_identity_mismatch")
    state_jobs = [job for job in state["jobs"] if job["job_id"] == job_id]
    spec_jobs = [job for job in state["spec"]["jobs"] if job["job_id"] == job_id]
    if len(state_jobs) != 1 or len(spec_jobs) != 1:
        raise SchedulerError("order_not_confirmed", "job_missing")
    state_job, spec_job = state_jobs[0], spec_jobs[0]
    if (
        state_job["status"] != "started"
        or state_job["mode"] != "buy"
        or state_job["error_code"]
        or not state_job["initialized"]
        or state_job["started_at"] is None
    ):
        raise SchedulerError("order_not_confirmed", "job_not_started")
    if (
        auth.get("status") != "consumed"
        or auth.get("consumed_at") is None
        or auth.get("invalidated_at") is not None
        or auth.get("invalidated_reason") != ""
    ):
        raise SchedulerError("authorization_not_consumed", "consumed_authorization_required")
    if (
        auth_digest != state.get("active_authorization_digest")
        or auth.get("authorization_id") != state.get("active_authorization_id")
        or auth.get("team_id") != team_id
        or auth.get("batch_id") != batch_id
        or auth.get("batch_spec_digest") != state["spec_digest"]
        or job_id not in auth.get("job_ids", [])
        or auth.get("estimate_variance_acknowledged") is not True
    ):
        raise SchedulerError("authorization_invalid", "authorization_binding_mismatch")
    quote_digest = state.get("latest_quote_digest")
    if (
        type(quote_digest) is not str
        or not HEX64.fullmatch(quote_digest)
        or state_job.get("quote_digest") != quote_digest
        or auth.get("quote_digest") != quote_digest
    ):
        raise SchedulerError("authorization_invalid", "quote_digest_mismatch")
    quote_path = batch_dir / "quotes" / f"{quote_digest}.json"
    try:
        loaded_digest, quote = bridge._load_quote(quote_path)
    except Exception as exc:
        detail = getattr(exc, "detail", "") or getattr(exc, "code", "quote_invalid")
        raise SchedulerError("quote_invalid", str(detail) or "quote_invalid") from exc
    if loaded_digest != quote_digest:
        raise SchedulerError("quote_invalid", "quote_digest_mismatch")
    if (
        quote.get("team_id") != team_id
        or quote.get("batch_id") != batch_id
        or quote.get("batch_spec_digest") != state["spec_digest"]
    ):
        raise SchedulerError("quote_invalid", "quote_binding_mismatch")
    if quote.get("sub_user") is not state.get("sub_user"):
        raise SchedulerError("quote_invalid", "quote_account_mismatch")
    if (
        auth.get("job_caps") != bridge._quote_job_caps(quote)
        or auth.get("job_ids") != [item.get("job_id") for item in quote.get("jobs", [])]
        or auth.get("concurrency") != quote.get("concurrency")
        or auth.get("total_cents") != quote.get("total_cents")
    ):
        raise SchedulerError("authorization_invalid", "authorized_quote_mismatch")
    qjobs = [item for item in quote.get("jobs", []) if item.get("job_id") == job_id]
    if len(qjobs) != 1 or len(quote.get("jobs", [])) != len(state["spec"]["jobs"]):
        raise SchedulerError("quote_invalid", "quote_job_set_mismatch")
    qjob = qjobs[0]
    caps = [item for item in auth.get("job_caps", []) if item.get("job_id") == job_id]
    if len(caps) != 1:
        raise SchedulerError("authorization_invalid", "job_cap_missing")
    cap = caps[0]
    spec_hash = spec_job.get("experiment_spec_summary")
    if type(spec_hash) is not str or not HEX64.fullmatch(spec_hash):
        raise SchedulerError("binding_invalid", "invalid_spec_hash")
    if (
        qjob.get("experiment_spec_summary") != spec_hash
        or qjob.get("gpu_model") != spec_job.get("gpu_model")
        or qjob.get("region") != spec_job.get("region")
        or qjob.get("gpu_count") != 1
        or qjob.get("duration_hours") != spec_job.get("duration_hours")
        or qjob.get("max_hourly_cents") != spec_job.get("max_hourly_cents")
        or qjob.get("max_total_cents") != spec_job.get("max_hourly_cents") * spec_job.get("duration_hours")
        or cap.get("duration_hours") != qjob.get("duration_hours")
        or cap.get("max_hourly_cents") != qjob.get("max_hourly_cents")
        or cap.get("max_total_cents") != qjob.get("max_total_cents")
        or auth.get("max_total_cents") != quote.get("max_total_cents")
    ):
        raise SchedulerError("quote_invalid", "approved_cap_mismatch")
    image = qjob.get("image")
    if (
        type(image) is not dict
        or image.get("preference") != spec_job.get("image")
        or image.get("base_image_uuid") != spec_job.get("base_image_uuid")
        or not image.get("base_image_uuid")
    ):
        raise SchedulerError("quote_invalid", "quote_image_binding_mismatch")
    machine_id = qjob.get("machine_id")
    if type(machine_id) is not str or not MACHINE_RE.fullmatch(machine_id):
        raise SchedulerError("quote_invalid", "invalid_machine_id")
    try:
        hourly_mills = bridge._price_mills(qjob.get("hourly_price_cny"))
    except Exception as exc:
        raise SchedulerError("quote_invalid", "invalid_quote_price") from exc
    if not 0 < hourly_mills <= spec_job["max_hourly_cents"] * 10:
        raise SchedulerError("quote_invalid", "quote_above_approved_cap")
    max_total_cents = qjob["max_total_cents"]
    if not 0 < max_total_cents <= MAX_TOTAL_CENTS or hourly_mills > max_total_cents * 10:
        raise SchedulerError("quote_invalid", "invalid_approved_total")
    duration_hours = qjob["duration_hours"]
    job_dir = batch_dir / state_job["job_directory"]
    try:
        resolved_job_dir = job_dir.resolve(strict=True)
        resolved_job_dir.relative_to(batch_dir.resolve(strict=True))
        if job_dir.is_symlink() or not resolved_job_dir.is_dir():
            raise ValueError
    except (OSError, ValueError) as exc:
        raise SchedulerError("order_invalid", "job_directory_invalid") from exc
    try:
        bridge._verify_job_config_file(resolved_job_dir, spec_job, state["sub_user"])
        bridge._verify_job_account(resolved_job_dir, state["sub_user"])
    except Exception as exc:
        detail = getattr(exc, "detail", "") or getattr(exc, "code", "")
        raise SchedulerError("binding_invalid", str(detail) or "job_account_config_mismatch") from exc
    order_path = resolved_job_dir / "state.json"
    try:
        order_info = order_path.lstat()
        if stat.S_ISLNK(order_info.st_mode) or not stat.S_ISREG(order_info.st_mode) or order_info.st_size > MAX_ORDER_BYTES:
            raise SchedulerError("order_not_accepted", "order_state_file_invalid")
        order_raw = order_path.read_bytes()
    except SchedulerError:
        raise
    except OSError as exc:
        raise SchedulerError("order_not_accepted", "order_state_unavailable") from exc
    order = _strict_json(order_raw, code="order_invalid")
    if type(order) is not dict:
        raise SchedulerError("order_invalid", "order_must_be_object")
    if set(order) - ORDER_ALLOWED or not ORDER_REQUIRED <= set(order):
        raise SchedulerError("order_invalid", "schema_invalid")
    if order.get("status") != "accepted":
        raise SchedulerError("order_not_accepted", "accepted_status_required")
    if order.get("operation") != "create":
        raise SchedulerError("order_invalid", "create_operation_required")
    if order.get("sourceInstanceUuid") not in (None, ""):
        raise SchedulerError("order_invalid", "source_instance_forbidden")
    if (
        order.get("copyDataDisk") is not False
        or order.get("optimizeSparseFiles") is not False
        or type(order.get("extraDataDiskGb")) not in (int, float)
        or isinstance(order.get("extraDataDiskGb"), bool)
        or order.get("extraDataDiskGb") != 0
    ):
        raise SchedulerError("order_invalid", "order_shape_invalid")
    if type(order.get("attempt")) is not str or not ATTEMPT_RE.fullmatch(order["attempt"]):
        raise SchedulerError("order_invalid", "invalid_attempt")
    if type(order.get("name")) is not str or order["name"] != f"autodl-new-{order['attempt'][:8]}":
        raise SchedulerError("order_invalid", "invalid_order_name")
    if order.get("machineId") != machine_id:
        raise SchedulerError("order_binding_mismatch", "machine_id_mismatch")
    instance_uuid = order.get("instanceUuid")
    if (
        type(instance_uuid) is not str
        or not INSTANCE_RE.fullmatch(instance_uuid)
        or instance_uuid.split("-")[0] != machine_id
    ):
        raise SchedulerError("order_binding_mismatch", "instance_identity_mismatch")
    region = order.get("region")
    if (
        type(region) is not str
        or not REGION_RE.fullmatch(region)
        or region != qjob.get("region_sign")
        or order.get("imageUuid") != spec_job["base_image_uuid"]
    ):
        raise SchedulerError("order_binding_mismatch", "region_or_image_mismatch")
    order_quote = order.get("quote")
    if type(order_quote) is not dict or set(order_quote) != {"gpuHourlyCny", "diskDailyCny"}:
        raise SchedulerError("order_invalid", "quote_schema_invalid")
    gpu_hourly = order_quote.get("gpuHourlyCny")
    if type(gpu_hourly) is bool or type(gpu_hourly) not in (int, float) or not math.isfinite(gpu_hourly) or gpu_hourly <= 0:
        raise SchedulerError("order_invalid", "invalid_order_price")
    try:
        scaled = Decimal(str(gpu_hourly)) * Decimal(1000)
    except InvalidOperation as exc:
        raise SchedulerError("order_invalid", "invalid_order_price") from exc
    if scaled != scaled.to_integral_value() or int(scaled) != hourly_mills:
        raise SchedulerError("order_binding_mismatch", "order_price_mismatch")
    if order_quote.get("diskDailyCny") not in (None, 0) or isinstance(order_quote.get("diskDailyCny"), bool):
        raise SchedulerError("order_invalid", "disk_cost_unverified")
    started_at_ms = _parse_canonical_ms(order.get("createdAt"), code="order_invalid")
    accepted_at_ms = _parse_canonical_ms(order.get("acceptedAt"), code="order_invalid")
    if accepted_at_ms < started_at_ms or accepted_at_ms > now_ms:
        raise SchedulerError("order_invalid", "accepted_time_invalid")
    bridge_started_ms = _parse_bridge_utc(state_job["started_at"], code="order_invalid")
    if started_at_ms < bridge_started_ms or started_at_ms > now_ms:
        raise SchedulerError("order_invalid", "order_time_outside_attempt")
    if auth.get("consumed_at") != state_job["started_at"]:
        raise SchedulerError("authorization_invalid", "consumption_time_mismatch")
    if _parse_bridge_utc(auth.get("authorized_at"), code="authorization_invalid") > bridge_started_ms:
        raise SchedulerError("authorization_invalid", "authorized_after_consumption")
    if bridge_started_ms >= _parse_bridge_utc(auth.get("expires_at"), code="authorization_invalid"):
        raise SchedulerError("authorization_invalid", "consumed_after_expiry")
    if bridge_started_ms >= _parse_bridge_utc(quote.get("expires_at"), code="quote_invalid"):
        raise SchedulerError("quote_invalid", "consumed_after_quote_expiry")
    plan_path = batch_dir / "attempts" / f"{state_job['job_key']}.json"
    try:
        plan_info = plan_path.lstat()
        if stat.S_ISLNK(plan_info.st_mode) or not stat.S_ISREG(plan_info.st_mode) or plan_info.st_size > MAX_JSON_BYTES:
            raise SchedulerError("plan_invalid", "plan_file_invalid")
        plan = _strict_json(plan_path.read_bytes(), code="plan_invalid")
    except SchedulerError:
        raise
    except OSError as exc:
        raise SchedulerError("plan_invalid", "plan_unavailable") from exc
    required_plan_keys = {
        "schema_version",
        "team_id",
        "batch_id",
        "job_id",
        "authorization_id",
        "authorization_digest",
        "quote_digest",
        "machine_id",
        "region",
        "region_sign",
        "gpu_model",
        "image_preference",
        "base_image_uuid",
        "observed_image",
        "observed_price_cny",
        "observed_price_mills",
        "max_hourly_cents",
        "duration_hours",
        "max_total_cents",
        "authorization_expires_epoch_ms",
        "quote_expires_epoch_ms",
        "deadline_epoch_ms",
        "created_at",
    }
    if state["sub_user"]:
        required_plan_keys.add("sub_user")
    if type(plan) is not dict or set(plan) != required_plan_keys:
        raise SchedulerError("plan_invalid", "schema_invalid")
    if state["sub_user"] and plan.get("sub_user") is not True:
        raise SchedulerError("plan_invalid", "plan_account_mismatch")
    try:
        expected_plan = bridge._build_once_plan(
            state=state,
            quote_digest=quote_digest,
            quote_job=qjob,
            spec_job=spec_job,
            auth=auth,
            authorization_digest=auth_digest,
            authorization_expires_epoch_ms=plan["authorization_expires_epoch_ms"],
            quote_expires_epoch_ms=plan["quote_expires_epoch_ms"],
            deadline_epoch_ms=plan["deadline_epoch_ms"],
            created_at=plan["created_at"],
        )
    except Exception as exc:
        raise SchedulerError("plan_invalid", "plan_reconstruction_failed") from exc
    if expected_plan != plan or plan.get("created_at") != state_job["started_at"]:
        raise SchedulerError("plan_invalid", "plan_mismatch")
    if (
        plan["observed_price_mills"] != hourly_mills
        or plan["max_total_cents"] != max_total_cents
        or order["region"] != plan["region_sign"]
        or plan["deadline_epoch_ms"] <= bridge_started_ms
        or plan["deadline_epoch_ms"] > min(plan["authorization_expires_epoch_ms"], plan["quote_expires_epoch_ms"])
    ):
        raise SchedulerError("plan_invalid", "plan_budget_mismatch")
    deadline_ms = started_at_ms + duration_hours * 3_600_000
    if deadline_ms > MAX_SAFE_MS:
        raise SchedulerError("binding_time_invalid", "deadline_out_of_range")
    binding = {
        "jobId": job_id,
        "teamId": team_id,
        "specHash": spec_hash,
        "quoteDigest": quote_digest,
        "instanceUuid": instance_uuid,
        "machineId": machine_id,
        "startedAtMs": started_at_ms,
        "deadlineMs": deadline_ms,
        "hourlyMills": hourly_mills,
        "maxTotalCents": max_total_cents,
    }
    validate_binding(binding)
    power_order = {key: value for key, value in order.items() if key != "secret"}
    return {
        "binding": binding,
        "orderPath": order_path.resolve(strict=True),
        "powerOrder": power_order,
        "powerOrderProjected": "secret" in order,
        "orderSha256": _sha256_bytes(order_raw),
        "quotePath": quote_path.resolve(strict=True),
        "quoteSha256": _sha256_bytes(quote_path.read_bytes()),
        "batchDir": str(batch_dir.resolve(strict=True)),
        "planPath": str(plan_path.resolve(strict=True)),
    }


def _write_stop_flag(path: Path, reason: str) -> bool:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:
        return False
    except OSError:
        return False
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write((reason + "\n").encode("ascii", "replace"))
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        return False
    return True


class _DeadlineSignal:
    def __init__(self, stop_path: Path, delay_seconds: float) -> None:
        self.stop_path = stop_path
        self.delay_seconds = max(0.0, delay_seconds)
        self._cancel = threading.Event()
        self._thread = threading.Thread(target=self._run, name="r4-deadline-signal", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def cancel(self) -> None:
        self._cancel.set()
        if self._thread.is_alive():
            self._thread.join(timeout=1.0)

    def _run(self) -> None:
        if self._cancel.wait(self.delay_seconds):
            return
        _write_stop_flag(self.stop_path, "shutdown_reserve_reached")


class _CancelSignals:
    """Turn orchestrator termination into cancellation that still runs cleanup."""

    def __init__(self) -> None:
        self._installed: list[tuple[int, Any]] = []
        self._triggered = False

    def install(self) -> None:
        if threading.current_thread() is not threading.main_thread():
            return
        names = ["SIGINT", "SIGTERM"]
        if os.name == "posix":
            names.append("SIGHUP")
        handler = self._handle
        for name in names:
            number = getattr(signal, name, None)
            if number is None:
                continue
            try:
                previous = signal.getsignal(number)
                signal.signal(number, handler)
            except (OSError, ValueError):
                continue
            self._installed.append((number, previous))

    def restore(self) -> None:
        while self._installed:
            number, previous = self._installed.pop()
            try:
                signal.signal(number, previous)
            except (OSError, ValueError):
                pass

    def disarm(self) -> None:
        self._triggered = True

    def _handle(self, _signum: int, _frame: Any) -> None:
        if self._triggered:
            return
        self._triggered = True
        raise KeyboardInterrupt


def _terminate_child_process(process: subprocess.Popen[bytes]) -> None:
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            pass
    try:
        process.kill()
    except OSError:
        pass


def _run_process(
    argv: Sequence[str], *, cwd: Path, env: dict[str, str], timeout: float
) -> dict[str, Any]:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    popen_extra: dict[str, Any] = {"start_new_session": True} if os.name == "posix" else {}
    try:
        process = subprocess.Popen(
            list(argv),
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            env=env,
            close_fds=True,
            creationflags=creationflags,
            **popen_extra,
        )
    except OSError as exc:
        return {"returncode": None, "stdout": b"", "stderr": b"", "timedOut": False, "launchError": "launch_failed"}
    try:
        stdout, stderr = process.communicate(timeout=timeout)
        timed_out = False
        returncode: int | None = process.returncode
    except subprocess.TimeoutExpired:
        timed_out = True
        _terminate_child_process(process)
        try:
            stdout, stderr = process.communicate(timeout=2.0)
        except subprocess.TimeoutExpired:
            stdout, stderr = b"", b""
        returncode = process.returncode
    except BaseException:
        _terminate_child_process(process)
        try:
            process.communicate(timeout=2.0)
        except (OSError, subprocess.TimeoutExpired):
            pass
        raise
    return {
        "returncode": returncode,
        "stdout": stdout[:MAX_CHILD_OUTPUT],
        "stderr": stderr[:MAX_CHILD_OUTPUT],
        "timedOut": timed_out,
        "launchError": None,
    }


def _parse_last_json(raw: bytes, *, code: str) -> Any:
    lines = [line.strip() for line in raw.splitlines() if line.strip()]
    if not lines:
        raise SchedulerError(code, "empty_output")
    return _strict_json(lines[-1], code=code)


def _python_child_argv(script: Path, args: Sequence[str]) -> list[str]:
    return [sys.executable, str(script), *args]


def _run_python_component(script: Path, args: Sequence[str], *, cwd: Path, timeout: float) -> dict[str, Any]:
    env = dict(os.environ)
    return _run_process(_python_child_argv(script, args), cwd=cwd, env=env, timeout=timeout)


class _ProfileLock:
    """Cross-process advisory lock serializing browser work on one runtime profile."""

    def __init__(self, runtime_dir: Path, *, timeout: float) -> None:
        self.path = runtime_dir / ".research-r4-power.lock"
        self.timeout = max(1.0, float(timeout))
        self._fd: int | None = None

    def __enter__(self) -> "_ProfileLock":
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        try:
            fd = os.open(self.path, flags, 0o600)
        except OSError as exc:
            raise SchedulerError("power_profile_lock_failed", "lock_file_unavailable", exit_code=3) from exc
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                if os.name == "posix":
                    import fcntl

                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    import msvcrt

                    if os.fstat(fd).st_size == 0:
                        os.write(fd, b"\x00")
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                self._fd = fd
                return self
            except OSError:
                if time.monotonic() >= deadline:
                    os.close(fd)
                    raise SchedulerError("power_profile_busy", "profile_lock_timeout", exit_code=3) from None
                time.sleep(0.05)

    def __exit__(self, *_: Any) -> None:
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        try:
            if os.name == "posix":
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
            else:
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        finally:
            os.close(fd)


class _PowerClient:
    def __init__(
        self,
        *,
        script: Path,
        node: str,
        binding_path: Path,
        order_path: Path,
        adapter_dir: Path,
        runtime_dir: Path,
        work: Path,
        timeout: float,
    ) -> None:
        self.script = script
        self.node = node
        self.binding_path = binding_path
        self.order_path = order_path
        self.adapter_dir = adapter_dir
        self.runtime_dir = runtime_dir
        self.work = work
        self.timeout = timeout

    def invoke(self, action: str) -> tuple[dict[str, Any] | None, SchedulerError | None, int | None]:
        argv = [
            self.node,
            str(self.script),
            action,
            "--adapter-dir",
            str(self.adapter_dir),
            "--runtime-dir",
            str(self.runtime_dir),
            "--binding",
            str(self.binding_path),
            "--order",
            str(self.order_path),
        ]
        if os.name == "posix":
            xvfb = shutil.which("xvfb-run")
            if not xvfb:
                return None, SchedulerError("xvfb_run_unavailable", "xvfb_run_required", exit_code=3), None
            argv = [xvfb, "-a", *argv]
        env = dict(os.environ)
        env["AUTODL_BROWSER_CHANNEL"] = "chrome"
        try:
            with _ProfileLock(self.runtime_dir, timeout=self.timeout):
                result = _run_process(argv, cwd=self.work, env=env, timeout=self.timeout)
        except SchedulerError as exc:
            return None, exc, None
        if result.get("launchError"):
            return None, SchedulerError("power_unavailable", "launch_failed", exit_code=3), None
        receipts_file = self.work / f"power-{action}.json"
        raw: Any = None
        try:
            raw = _parse_last_json(result["stdout"], code="power_response_invalid")
        except SchedulerError as exc:
            raw = {"ok": False, "status": "invalid", "error": {"code": exc.detail or exc.code}}
        try:
            _atomic_write_json(receipts_file, raw)
        except SchedulerError:
            pass
        if result["timedOut"]:
            return raw if isinstance(raw, dict) else None, SchedulerError("power_timeout", "command_timed_out", exit_code=3), result["returncode"]
        if result["returncode"] != 0:
            code = None
            detail = "power_command_failed"
            if type(raw) is dict and type(raw.get("error")) is dict:
                code = raw["error"].get("code")
                if type(code) is str and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", code):
                    detail = code
            return raw if isinstance(raw, dict) else None, SchedulerError("power_failed", detail, exit_code=3), result["returncode"]
        if type(raw) is not dict:
            return None, SchedulerError("power_response_invalid", "object_required", exit_code=3), result["returncode"]
        return raw, None, result["returncode"]


def _validate_armed(receipt: Any, binding: dict[str, Any], now_ms: int) -> dict[str, Any]:
    if type(receipt) is not dict:
        raise SchedulerError("arm_invalid", "object_required")
    if receipt.get("status") != "armed":
        raise SchedulerError("arm_invalid", "armed_status_required")
    if receipt.get("instanceUuid") != binding["instanceUuid"] or receipt.get("machineId") != binding["machineId"]:
        raise SchedulerError("arm_invalid", "identity_mismatch")
    if receipt.get("deadlineMs") != binding["deadlineMs"]:
        raise SchedulerError("arm_invalid", "deadline_readback_mismatch")
    host_number = receipt.get("hostNumber")
    if type(host_number) is not str or not HOST_NUMBER_RE.fullmatch(host_number):
        raise SchedulerError("arm_invalid", "host_number_invalid")
    source_sha256 = receipt.get("sourceSha256")
    _require_hex(source_sha256, field="sourceSha256", code="arm_invalid")
    observed = _require_int(
        receipt.get("observedAtMs"), field="observedAtMs", low=1, high=MAX_SAFE_MS, code="arm_invalid"
    )
    scheduled = receipt.get("scheduledForMs")
    if type(scheduled) is not int or not now_ms < scheduled <= binding["deadlineMs"]:
        raise SchedulerError("arm_invalid", "scheduled_time_invalid")
    return {
        "status": "armed",
        "instanceUuid": receipt["instanceUuid"],
        "machineId": receipt["machineId"],
        "hostNumber": host_number,
        "deadlineMs": receipt["deadlineMs"],
        "scheduledForMs": scheduled,
        "observedAtMs": observed,
        "sourceSha256": source_sha256,
    }


def _shutdown_from_receipt(receipt: Any, binding: dict[str, Any]) -> dict[str, Any] | None:
    if type(receipt) is not dict or receipt.get("status") != "shutdown":
        return None
    try:
        return validate_shutdown(receipt, binding)
    except SchedulerError:
        return None


def _validate_claim_response(raw: bytes, binding: dict[str, Any], now_ms: int) -> dict[str, Any]:
    data = _strict_json(raw, code="claimed_invalid")
    if type(data) is not dict:
        raise SchedulerError("claimed_invalid", "object_required")
    if (
        data.get("teamId") != binding["teamId"]
        or data.get("jobId") != binding["jobId"]
        or data.get("specHash") != binding["specHash"]
        or data.get("status") != "running"
        or data.get("workerId") != f"msa2-autodl-{binding['quoteDigest']}"
    ):
        raise SchedulerError("claimed_invalid", "claim_binding_mismatch")
    spec = data.get("spec")
    if type(spec) is not dict or spec.get("teamId") != binding["teamId"] or _sha256_json(spec) != binding["specHash"]:
        raise SchedulerError("claimed_invalid", "spec_hash_mismatch")
    lease = data.get("leaseId")
    epoch = data.get("fencingEpoch")
    expires = data.get("leaseExpiresAtMs")
    if type(lease) is not str or not 1 <= len(lease) <= 256:
        raise SchedulerError("claimed_invalid", "lease_invalid")
    if type(epoch) is not int or not 1 <= epoch <= 2**63 - 1:
        raise SchedulerError("claimed_invalid", "fencing_epoch_invalid")
    if type(expires) is not int or expires <= now_ms:
        raise SchedulerError("lease_expired", "lease_already_expired")
    return {
        "teamId": binding["teamId"],
        "jobId": binding["jobId"],
        "specHash": binding["specHash"],
        "quoteDigest": binding["quoteDigest"],
        "workerId": data["workerId"],
        "fencingEpoch": epoch,
        "leaseExpiresAtMs": expires,
    }


def _result_error(exc: BaseException) -> dict[str, Any]:
    code = getattr(exc, "code", None)
    detail = getattr(exc, "detail", None)
    if isinstance(exc, KeyboardInterrupt):
        return {"code": "cancelled", "detail": "keyboard_interrupt"}
    if isinstance(exc, SchedulerError):
        result = {"code": exc.code}
        if exc.detail:
            result["detail"] = exc.detail
        return result
    if type(code) is str and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,63}", code):
        return {"code": code}
    return {"code": "failed", "detail": type(exc).__name__}


def _reserve_window(binding: dict[str, Any], *, now_ms: int, reserve_seconds: int, max_seconds: int) -> tuple[int, int]:
    reserved_shutdown_at_ms = binding["deadlineMs"] - reserve_seconds * 1000
    if reserved_shutdown_at_ms <= binding["startedAtMs"]:
        raise SchedulerError("insufficient_time", "reserve_consumes_full_quote", exit_code=3)
    required_ms = (max_seconds + TRANSPORT_GRACE_ALLOWANCE_SECONDS) * 1000
    if reserved_shutdown_at_ms - now_ms < required_ms:
        raise SchedulerError("insufficient_time", "max_seconds_exceeds_reserved_window", exit_code=3)
    timer_target_ms = (binding["deadlineMs"] // 60_000) * 60_000
    if timer_target_ms <= now_ms + 1000:
        raise SchedulerError("insufficient_time", "deadline_not_armable", exit_code=3)
    return reserved_shutdown_at_ms, min(max_seconds, max(0, (reserved_shutdown_at_ms - now_ms) // 1000 - TRANSPORT_GRACE_ALLOWANCE_SECONDS))


def _transport_budget(binding: dict[str, Any], *, reserved_shutdown_at_ms: int, now_ms: int, max_seconds: int) -> int:
    remaining_ms = reserved_shutdown_at_ms - now_ms
    if remaining_ms <= TRANSPORT_GRACE_ALLOWANCE_SECONDS * 1000:
        raise SchedulerError("insufficient_time", "reserved_window_exhausted_before_transport", exit_code=3)
    budget = remaining_ms // 1000 - TRANSPORT_GRACE_ALLOWANCE_SECONDS
    if budget < 1:
        raise SchedulerError("insufficient_time", "reserved_window_exhausted_before_transport", exit_code=3)
    return min(max_seconds, budget)


def _managed_files_present(work: Path) -> bool:
    return any(os.path.lexists(work / name) for name in MANAGED_RUN_FILES)


def _execute_run(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    work = _private_workdir(args.work_dir)
    if type(args.max_seconds) is not int or args.max_seconds <= 0:
        raise SchedulerError("cli_invalid", "max_seconds_must_be_positive")
    if type(args.shutdown_reserve_seconds) is not int or not 1 <= args.shutdown_reserve_seconds <= 3600:
        raise SchedulerError("cli_invalid", "shutdown_reserve_out_of_range")
    if type(args.port) is not int or not 1 <= args.port <= 65535:
        raise SchedulerError("cli_invalid", "invalid_port")
    if type(args.power_timeout_seconds) is not int or not 1 <= args.power_timeout_seconds <= 3600:
        raise SchedulerError("cli_invalid", "power_timeout_out_of_range")
    state_dir = _local_dir(args.state_dir, code="invalid_state_dir")
    for value, field in ((args.team_id, "team_id"), (args.batch_id, "batch_id"), (args.job_id, "job_id")):
        _require_id(value, field=field, code="cli_invalid")
    now_ms = int(time.time() * 1000)
    with _WorkLock(work):
        if _managed_files_present(work):
            raise SchedulerError("replay_rejected", "work_dir_already_contains_run_artifacts", exit_code=3)
        try:
            context = verify_order_and_build_binding(
                state_dir=state_dir,
                team_id=args.team_id,
                batch_id=args.batch_id,
                job_id=args.job_id,
                now_ms=now_ms,
            )
        except SchedulerError:
            raise
        except Exception as exc:
            raise SchedulerError("binding_invalid", "order_verification_failed") from exc
        binding = context["binding"]
        binding_path = work / "binding.json"
        state_path = work / "run-state.json"
        _write_new_json(binding_path, binding)
        state: dict[str, Any] = {
            "schemaVersion": SCHEMA_VERSION,
            "phase": "verified_order",
            "ok": None,
            "workDir": str(work),
            "bindingSha256": _sha256_json(binding),
            "job": {
                "teamId": binding["teamId"],
                "batchId": args.batch_id,
                "jobId": binding["jobId"],
                "stateDir": str(state_dir),
                "batchDir": str(context["batchDir"]),
                "orderPath": str(context["orderPath"]),
                "orderSha256": context["orderSha256"],
                "quotePath": str(context["quotePath"]),
                "quoteSha256": context["quoteSha256"],
                "planPath": str(context["planPath"]),
            },
            "budget": {
                "requestedMaxSeconds": args.max_seconds,
                "effectiveMaxSeconds": None,
                "shutdownReserveSeconds": args.shutdown_reserve_seconds,
                "reservedShutdownAtMs": None,
            },
            "arm": {"status": "not_attempted"},
            "claim": {"status": "not_attempted"},
            "keepalive": {"status": "not_attempted"},
            "transport": {"started": False, "ok": False, "error": None, "reportSha256": None},
            "experiment": "not_started",
            "powerState": "not_contacted",
            "shutdownConfirmed": False,
            "shutdown": None,
            "shutdownStoppedAtBasis": None,
            "stop": {"ok": False, "error": None},
            "readback": {"ok": False, "error": None},
            "error": None,
            "nextAction": None,
            "startedAtMs": now_ms,
            "finishedAtMs": None,
        }
        _atomic_write_json(state_path, state)

        primary_error: dict[str, Any] | None = None
        transport_module: Any = None
        client_script = Path(args.client_script).resolve(strict=False) if args.client_script else _default_client()
        transport_path = Path(args.transport_module).resolve(strict=False) if args.transport_module else _default_transport_module()
        power_script = Path(args.power_script).resolve(strict=False) if args.power_script else _default_power_script()
        power_client: _PowerClient | None = None
        keepalive_proc: subprocess.Popen[bytes] | None = None
        keepalive_thread: threading.Thread | None = None
        keepalive_info: dict[str, Any] = {"status": "not_started", "returncode": None, "errorCode": None}
        keepalive_lock = threading.Lock()
        deadline_signal: _DeadlineSignal | None = None
        stop_path = work / "stop.flag"
        done_path = work / "done.flag"
        output_dir = work / "output"
        claim_path = work / "claimed-run.json"
        cancel_signals = _CancelSignals()
        cancel_signals.install()

        try:
            adapter_dir = _local_dir(args.adapter_dir, code="adapter_dir_invalid")
            runtime_dir = _local_dir(args.runtime_dir, code="runtime_dir_invalid")
            node = args.node or shutil.which("node")
            if not node:
                raise SchedulerError("node_unavailable", "node_required", exit_code=3)
            if not power_script.is_file():
                raise SchedulerError("power_unavailable", "power_script_missing", exit_code=3)
            power_order_path = Path(context["orderPath"])
            if context["powerOrderProjected"]:
                power_order_path = work / "power-order.json"
                _atomic_write_json(power_order_path, context["powerOrder"])
            power_client = _PowerClient(
                script=power_script,
                node=node,
                binding_path=binding_path,
                order_path=power_order_path,
                adapter_dir=adapter_dir,
                runtime_dir=runtime_dir,
                work=work,
                timeout=float(args.power_timeout_seconds),
            )
            state["job"]["adapterDir"] = str(adapter_dir)
            state["job"]["runtimeDir"] = str(runtime_dir)
            _atomic_write_json(state_path, state)
            reserved_shutdown_at_ms, effective_max_seconds = _reserve_window(
                binding,
                now_ms=int(time.time() * 1000),
                reserve_seconds=args.shutdown_reserve_seconds,
                max_seconds=args.max_seconds,
            )
            state["budget"]["reservedShutdownAtMs"] = reserved_shutdown_at_ms
            state["budget"]["effectiveMaxSeconds"] = effective_max_seconds
            _atomic_write_json(state_path, state)

            state["phase"] = "arming"
            state["arm"] = {"status": "attempted", "atMs": int(time.time() * 1000)}
            _atomic_write_json(state_path, state)
            arm_raw, arm_error, _ = power_client.invoke("arm")
            if arm_error is not None:
                state["arm"] = {"status": "failed", "error": _result_error(arm_error)}
                raise SchedulerError("arm_failed", arm_error.detail or arm_error.code, exit_code=3)
            if type(arm_raw) is dict and arm_raw.get("status") == "shutdown":
                already = _shutdown_from_receipt(arm_raw, binding)
                if already is None:
                    state["arm"] = {"status": "failed", "error": {"code": "arm_shutdown_receipt_invalid"}}
                    raise SchedulerError("arm_failed", "shutdown_receipt_invalid", exit_code=3)
                state["arm"] = {"status": "already_shutdown", "observedAtMs": already["observedAtMs"]}
                state["experiment"] = "not_started"
                raise SchedulerError("instance_already_shutdown", "armed_readback_returned_shutdown", exit_code=3)
            try:
                armed = _validate_armed(arm_raw, binding, int(time.time() * 1000))
            except SchedulerError as exc:
                state["arm"] = {"status": "failed", "error": _result_error(exc)}
                raise SchedulerError("arm_failed", exc.detail or exc.code, exit_code=3) from exc
            state["arm"] = {"status": "armed", **armed}
            _atomic_write_json(state_path, state)

            client_path, _ = _local_regular_file(str(client_script), code="client_unavailable", max_bytes=4 * 1024 * 1024)
            target, ssh_sha = _load_ssh_config(args.ssh_config)
            experiment_dir = _local_dir(args.experiment_dir, code="experiment_dir_invalid")
            state["job"]["sshConfigSha256"] = ssh_sha
            state["job"]["experimentDir"] = str(experiment_dir)
            _atomic_write_json(state_path, state)

            state["phase"] = "claiming"
            state["claim"] = {"status": "attempted", "atMs": int(time.time() * 1000), "file": claim_path.name}
            _atomic_write_json(state_path, state)
            claim_result = _run_python_component(
                client_path,
                [
                    "claim",
                    "--port",
                    str(args.port),
                    "--work-dir",
                    str(work),
                    "--team-id",
                    binding["teamId"],
                    "--job-id",
                    binding["jobId"],
                    "--spec-hash",
                    binding["specHash"],
                    "--quote-digest",
                    binding["quoteDigest"],
                    "--out",
                    claim_path.name,
                    "--http-timeout",
                    str(args.http_timeout),
                ],
                cwd=work,
                timeout=max(30.0, float(args.http_timeout) + 15.0),
            )
            claim_error_code = None
            if claim_result.get("launchError") or claim_result["timedOut"] or claim_result["returncode"] != 0:
                try:
                    failure = _parse_last_json(claim_result["stdout"], code="claim_failed")
                    if type(failure) is dict and type(failure.get("error")) is dict:
                        code = failure["error"].get("code")
                        if type(code) is str and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", code):
                            claim_error_code = code
                except SchedulerError:
                    pass
                detail = "timeout" if claim_result["timedOut"] else (claim_error_code or "claim_command_failed")
                state["claim"] = {"status": "failed", "error": {"code": "claim_failed", "detail": detail}}
                raise SchedulerError("claim_failed", detail, exit_code=3)
            try:
                claim_info = _validate_claim_response(claim_path.read_bytes(), binding, int(time.time() * 1000))
            except SchedulerError as exc:
                state["claim"] = {"status": "failed", "error": _result_error(exc)}
                raise SchedulerError("claim_failed", exc.detail or exc.code, exit_code=3) from exc
            state["claim"] = {"status": "claimed", "file": claim_path.name, **claim_info}
            _atomic_write_json(state_path, state)

            keepalive_timeout = max(1, math.ceil((reserved_shutdown_at_ms - int(time.time() * 1000)) / 1000))
            keepalive_argv = _python_child_argv(
                client_path,
                [
                    "keepalive",
                    "--port",
                    str(args.port),
                    "--work-dir",
                    str(work),
                    "--claimed-file",
                    claim_path.name,
                    "--done-file",
                    done_path.name,
                    "--stop-file",
                    stop_path.name,
                    "--interval",
                    str(args.keepalive_interval),
                    "--timeout",
                    str(keepalive_timeout),
                    "--http-timeout",
                    str(args.http_timeout),
                ],
            )
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            try:
                keepalive_proc = subprocess.Popen(
                    keepalive_argv,
                    cwd=str(work),
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    shell=False,
                    env=dict(os.environ),
                    close_fds=True,
                    creationflags=creationflags,
                )
            except OSError as exc:
                state["keepalive"] = {"status": "failed", "error": {"code": "keepalive_unavailable"}}
                raise SchedulerError("keepalive_failed", "launch_failed", exit_code=3) from exc

            def watch_keepalive() -> None:
                assert keepalive_proc is not None
                try:
                    stdout, _ = keepalive_proc.communicate()
                    returncode = keepalive_proc.returncode
                except Exception:
                    stdout, returncode = b"", -1
                error_code = None
                try:
                    doc = _parse_last_json(stdout, code="keepalive_output")
                    if type(doc) is dict and type(doc.get("error")) is dict and type(doc["error"].get("code")) is str:
                        error_code = doc["error"]["code"]
                except SchedulerError:
                    pass
                if returncode != 0:
                    _write_stop_flag(stop_path, error_code or "keepalive_lost")
                with keepalive_lock:
                    keepalive_info.update(
                        {"status": "exited", "returncode": returncode, "errorCode": error_code}
                    )

            keepalive_thread = threading.Thread(target=watch_keepalive, name="r4-keepalive-watch", daemon=True)
            keepalive_thread.start()
            state["keepalive"] = {"status": "running"}
            state["phase"] = "running"
            state["transport"]["startedAtMs"] = int(time.time() * 1000)
            _atomic_write_json(state_path, state)

            grace_deadline = time.monotonic() + 0.25
            while time.monotonic() < grace_deadline and keepalive_proc.poll() is None:
                time.sleep(0.01)
            if keepalive_proc.poll() is not None:
                with keepalive_lock:
                    exited = dict(keepalive_info)
                state["keepalive"] = exited
                _write_stop_flag(stop_path, exited.get("errorCode") or "keepalive_lost")
                detail = exited.get("errorCode") or "keepalive_failed"
                raise SchedulerError("lease_lost" if detail in {"lease_lost", "lease_expired", "keepalive_timeout"} else "keepalive_failed", detail, exit_code=3)

            transport_started_at_ms = int(time.time() * 1000)
            effective_max_seconds = _transport_budget(
                binding,
                reserved_shutdown_at_ms=reserved_shutdown_at_ms,
                now_ms=transport_started_at_ms,
                max_seconds=args.max_seconds,
            )
            remaining_ms = reserved_shutdown_at_ms - transport_started_at_ms
            state["budget"]["effectiveMaxSeconds"] = effective_max_seconds
            deadline_signal = _DeadlineSignal(stop_path, remaining_ms / 1000.0)
            deadline_signal.start()
            state["transport"]["started"] = True
            state["transport"]["stopFile"] = str(stop_path)
            state["transport"]["maxSeconds"] = effective_max_seconds
            _atomic_write_json(state_path, state)
            transport_module = _load_python_module(transport_path, label="transport")
            if not callable(getattr(transport_module, "run_remote", None)):
                raise SchedulerError("transport_unavailable", "run_remote_missing", exit_code=3)
            report = transport_module.run_remote(
                target=target,
                claimed_file=claim_path,
                experiment_dir=experiment_dir,
                output_dir=output_dir,
                stop_file=stop_path,
                max_seconds=effective_max_seconds,
            )
            report = _validate_report(report, binding, code="transport_report_invalid")
            report_path = output_dir / "report.json"
            try:
                report_info = report_path.lstat()
                if stat.S_ISLNK(report_info.st_mode) or not stat.S_ISREG(report_info.st_mode) or report_info.st_size > MAX_JSON_BYTES:
                    raise SchedulerError("transport_report_invalid", "report_file_invalid")
                report_bytes = report_path.read_bytes()
                report_file = _strict_json(report_bytes, code="transport_report_invalid")
            except SchedulerError:
                raise
            except OSError as exc:
                raise SchedulerError("transport_report_invalid", "report_file_unavailable") from exc
            if _validate_report(report_file, binding, code="transport_report_invalid") != report:
                raise SchedulerError("transport_report_invalid", "report_file_mismatch")
            state["transport"]["ok"] = True
            state["transport"]["reportSha256"] = _sha256_bytes(report_bytes)
            state["transport"]["finishedAtMs"] = int(time.time() * 1000)
            state["experiment"] = "succeeded"
            _atomic_write_json(state_path, state)
        except BaseException as exc:
            primary_error = _result_error(exc)
            if error_code := primary_error.get("code"):
                if error_code == "cancelled":
                    state["experiment"] = "cancelled" if state["experiment"] == "not_started" or state["transport"]["started"] else state["experiment"]
                elif state["experiment"] == "succeeded":
                    pass
                elif state["transport"]["started"]:
                    state["experiment"] = "cancelled" if error_code in {"cancelled", "lease_lost", "keepalive_timeout"} else "failed"
                else:
                    state["experiment"] = "not_started" if state["experiment"] == "not_started" else "failed"
            if primary_error.get("code") == "instance_already_shutdown":
                state["experiment"] = "not_started"
        finally:
            cancel_signals.disarm()
            if deadline_signal is not None:
                deadline_signal.cancel()
            if state["transport"]["started"] and not state["transport"].get("finishedAtMs"):
                state["transport"]["finishedAtMs"] = int(time.time() * 1000)
                state["transport"]["error"] = primary_error
            if state["transport"].get("error") is None and primary_error and state["transport"]["started"]:
                state["transport"]["error"] = primary_error

            if power_client is not None:
                state["phase"] = "stopping"
                try:
                    _atomic_write_json(state_path, state)
                except SchedulerError:
                    pass
                try:
                    stop_raw, stop_error, _ = power_client.invoke("stop")
                except BaseException as exc:
                    stop_raw, stop_error = None, SchedulerError("power_failed", "stop_internal_error", exit_code=3)
                stop_shutdown = _shutdown_from_receipt(stop_raw, binding)
                state["stop"] = {
                    "ok": stop_error is None and stop_shutdown is not None,
                    "error": _result_error(stop_error) if stop_error is not None else (
                        None if stop_shutdown is not None else {"code": "stop_receipt_invalid"}
                    ),
                }
                try:
                    status_raw, status_error, _ = power_client.invoke("status")
                except BaseException:
                    status_raw, status_error = None, SchedulerError("power_failed", "status_internal_error", exit_code=3)
                readback_shutdown = _shutdown_from_receipt(status_raw, binding)
                if type(status_raw) is dict and type(status_raw.get("stoppedAtBasis")) is str:
                    state["shutdownStoppedAtBasis"] = status_raw["stoppedAtBasis"]
                else:
                    state["shutdownStoppedAtBasis"] = None
                state["readback"] = {
                    "ok": status_error is None and readback_shutdown is not None,
                    "error": _result_error(status_error) if status_error is not None else (
                        None if readback_shutdown is not None else {"code": "readback_not_shutdown"}
                    ),
                }
                if readback_shutdown is not None:
                    state["shutdownConfirmed"] = True
                    state["shutdown"] = readback_shutdown
                    state["powerState"] = "shutdown"
                    try:
                        _write_new_json(work / "shutdown.json", readback_shutdown)
                    except SchedulerError:
                        pass
                else:
                    state["shutdownConfirmed"] = False
                    state["shutdown"] = None
                    state["powerState"] = "uncertain"
                if keepalive_proc is not None:
                    _write_stop_flag(done_path, "run_finished")
                    try:
                        keepalive_proc.wait(timeout=0.5)
                    except subprocess.TimeoutExpired:
                        try:
                            keepalive_proc.terminate()
                        except OSError:
                            pass
                        try:
                            keepalive_proc.wait(timeout=1.0)
                        except subprocess.TimeoutExpired:
                            try:
                                keepalive_proc.kill()
                            except OSError:
                                pass
                            try:
                                keepalive_proc.wait(timeout=1.0)
                            except subprocess.TimeoutExpired:
                                pass
                if keepalive_thread is not None:
                    keepalive_thread.join(timeout=1.0)
                if keepalive_proc is not None:
                    with keepalive_lock:
                        state["keepalive"] = dict(keepalive_info)
                        state["keepalive"]["stopFile"] = stop_path.name
            if power_client is None and state["powerState"] == "not_contacted":
                # The paid order was already verified, so an unfinished setup is
                # an uncertain stop state rather than a harmless preflight error.
                state["powerState"] = "uncertain"
            state["phase"] = "finished"
            state["finishedAtMs"] = int(time.time() * 1000)
            ok = (
                primary_error is None
                and state["experiment"] == "succeeded"
                and state["transport"]["ok"] is True
                and state["shutdownConfirmed"] is True
                and state["powerState"] == "shutdown"
            )
            state["ok"] = ok
            if ok:
                state["error"] = None
                state["nextAction"] = "settle"
            else:
                if primary_error is None:
                    if not state["shutdownConfirmed"]:
                        primary_error = {"code": "shutdown_unconfirmed", "detail": "readback_not_shutdown"}
                    else:
                        primary_error = {"code": "failed"}
                state["error"] = primary_error
                if not state["shutdownConfirmed"]:
                    state["nextAction"] = "reconcile_shutdown"
                elif state["experiment"] == "succeeded":
                    state["nextAction"] = "reconcile_run"
                else:
                    state["nextAction"] = "reconcile_failed_run"
            try:
                _atomic_write_json(state_path, state)
            except SchedulerError:
                pass
            cancel_signals.restore()

        payload = {
            "ok": state["ok"] is True,
            "command": "run",
            "status": (
                "completed"
                if state["ok"] is True
                else ("shutdown_uncertain" if not state["shutdownConfirmed"] else state["experiment"])
            ),
            "jobId": binding["jobId"],
            "teamId": binding["teamId"],
            "bindingSha256": state["bindingSha256"],
            "experiment": state["experiment"],
            "powerState": state["powerState"],
            "shutdownConfirmed": state["shutdownConfirmed"],
            "shutdown": state["shutdown"],
            "stateFile": state_path.name,
            "nextAction": state["nextAction"],
        }
        if state["error"] is not None:
            payload["error"] = state["error"]
        return (0 if state["ok"] is True else 3), payload


SETTLE_REQUIRED_RECEIPT_KEYS = frozenset(
    {
        "schemaVersion",
        "ok",
        "verified",
        "jobId",
        "teamId",
        "specHash",
        "quoteDigest",
        "instanceUuid",
        "machineId",
        "costCents",
        "costMills",
        "rounding",
        "currency",
        "amountUnit",
        "bindingSha256",
        "shutdownSha256",
        "statementSha256",
    }
)


def _validate_settlement_receipt(
    receipt: Any, *, binding: dict[str, Any], shutdown: dict[str, Any], statement: dict[str, Any]
) -> dict[str, Any]:
    if type(receipt) is not dict or not SETTLE_REQUIRED_RECEIPT_KEYS <= set(receipt):
        raise SchedulerError("billing_receipt_invalid", "schema_invalid")
    if (
        receipt.get("schemaVersion") != 1
        or receipt.get("ok") is not True
        or receipt.get("verified") is not True
        or receipt.get("jobId") != binding["jobId"]
        or receipt.get("teamId") != binding["teamId"]
        or receipt.get("specHash") != binding["specHash"]
        or receipt.get("quoteDigest") != binding["quoteDigest"]
        or receipt.get("instanceUuid") != binding["instanceUuid"]
        or receipt.get("machineId") != binding["machineId"]
        or receipt.get("currency") != "CNY"
        or receipt.get("amountUnit") != "milliCNY"
        or receipt.get("rounding") != "ROUND_HALF_UP"
    ):
        raise SchedulerError("billing_receipt_invalid", "binding_mismatch")
    cost_cents = receipt.get("costCents")
    cost_mills = receipt.get("costMills")
    if (
        type(cost_cents) is not int
        or type(cost_mills) is not int
        or cost_cents < 0
        or cost_mills < 0
        or cost_cents != (cost_mills + 5) // 10
        or cost_cents > binding["maxTotalCents"]
    ):
        raise SchedulerError("billing_receipt_invalid", "cost_invalid")
    if (
        receipt.get("bindingSha256") != _sha256_json(binding)
        or receipt.get("shutdownSha256") != _sha256_json(shutdown)
        or receipt.get("statementSha256") != _sha256_json(statement)
    ):
        raise SchedulerError("billing_receipt_invalid", "digest_mismatch")
    return receipt


def _shutdown_stop_basis(
    work: Path, run_state: dict[str, Any], binding: dict[str, Any], shutdown: dict[str, Any]
) -> str | None:
    recorded = run_state.get("shutdownStoppedAtBasis")
    recorded = recorded if type(recorded) is str and recorded else None
    try:
        raw = _read_work_json(work, "power-status.json", code="power_status_invalid")
    except SchedulerError:
        return None
    if type(raw) is not dict or _shutdown_from_receipt(raw, binding) != shutdown:
        return None
    basis = raw.get("stoppedAtBasis")
    if type(basis) is not str or not basis:
        return None
    if recorded is not None and recorded != basis:
        return None
    return basis


def _load_billing_window(path_raw: str) -> tuple[dict[str, Any], bytes]:
    _, raw = _local_regular_file(path_raw, code="billing_window_invalid", max_bytes=MAX_BILLING_WINDOW_BYTES)
    document = _strict_json(raw, code="billing_window_invalid")
    if type(document) is not dict or set(document) != BILLING_WINDOW_KEYS:
        raise SchedulerError("billing_window_invalid", "schema_invalid")
    return document, raw


def _validate_billing_window(
    window: dict[str, Any],
    *,
    binding: dict[str, Any],
    shutdown: dict[str, Any],
    statement: dict[str, Any],
    statement_sha256: str,
    statement_source_sha256: str,
    shutdown_basis: str | None,
) -> dict[str, Any]:
    if type(window.get("schemaVersion")) is not int or window["schemaVersion"] != 1:
        raise SchedulerError("billing_window_invalid", "schema_version_invalid")
    if window.get("kind") != BILLING_WINDOW_KIND:
        raise SchedulerError("billing_window_invalid", "kind_invalid")
    if window.get("instanceUuid") != binding["instanceUuid"] or window.get("machineId") != binding["machineId"]:
        raise SchedulerError("billing_window_invalid", "identity_mismatch")
    window_statement_sha = _require_hex(
        window.get("statementSha256"), field="statementSha256", code="billing_window_invalid"
    )
    window_source_sha = _require_hex(
        window.get("statementSourceSha256"), field="statementSourceSha256", code="billing_window_invalid"
    )
    if window_statement_sha != statement_sha256 or window_source_sha != statement_source_sha256:
        raise SchedulerError("billing_window_invalid", "statement_digest_mismatch")
    if shutdown_basis != "first_observed_upper_bound":
        detail = "precise_stop_requires_strict" if shutdown_basis == "platform_reported" else "stop_basis_unverifiable"
        raise SchedulerError("billing_window_rejected", detail)
    if shutdown["stoppedAtMs"] != shutdown["observedAtMs"]:
        raise SchedulerError("billing_window_rejected", "stop_time_not_observation_upper_bound")
    start = _require_int(
        window.get("billingStartMs"), field="billingStartMs", low=1, high=MAX_SAFE_MS, code="billing_window_invalid"
    )
    end = _require_int(
        window.get("billingEndMs"), field="billingEndMs", low=1, high=MAX_SAFE_MS, code="billing_window_invalid"
    )
    if start < binding["startedAtMs"]:
        raise SchedulerError("billing_window_rejected", "billing_start_before_creation")
    if start >= end:
        raise SchedulerError("billing_window_rejected", "billing_interval_empty")
    if end > shutdown["observedAtMs"]:
        raise SchedulerError("billing_window_rejected", "billing_end_after_observation")
    if end > binding["deadlineMs"]:
        raise SchedulerError("billing_window_rejected", "billing_end_after_deadline")
    if statement.get("status") != "settled":
        raise SchedulerError("billing_window_rejected", "statement_not_settled")
    if (
        statement.get("instanceUuid") != binding["instanceUuid"]
        or statement.get("machineId") != binding["machineId"]
    ):
        raise SchedulerError("billing_window_rejected", "statement_identity_mismatch")
    period_start = _require_int(
        statement.get("periodStartMs"), field="periodStartMs", low=0, high=MAX_SAFE_MS, code="billing_window_invalid"
    )
    period_end = _require_int(
        statement.get("periodEndMs"), field="periodEndMs", low=0, high=MAX_SAFE_MS, code="billing_window_invalid"
    )
    if period_start > binding["startedAtMs"] or period_end < shutdown["observedAtMs"]:
        raise SchedulerError("billing_window_rejected", "statement_period_not_complete")
    return window


def _scheduler_audit(
    *,
    mode: str,
    original_binding: dict[str, Any],
    original_shutdown: dict[str, Any],
    verification_binding: dict[str, Any],
    verification_shutdown: dict[str, Any],
    statement: dict[str, Any],
    statement_source_sha256: str,
    shutdown_basis: str | None,
    billing_window_sha256: str | None,
) -> dict[str, Any]:
    def interval(binding: dict[str, Any], shutdown: dict[str, Any]) -> dict[str, int]:
        return {
            "startedAtMs": binding["startedAtMs"],
            "stoppedAtMs": shutdown["stoppedAtMs"],
            "observedAtMs": shutdown["observedAtMs"],
            "deadlineMs": binding["deadlineMs"],
        }

    return {
        "mode": mode,
        "shutdownStoppedAtBasis": shutdown_basis,
        "originalBindingSha256": _sha256_json(original_binding),
        "originalShutdownSha256": _sha256_json(original_shutdown),
        "verificationBindingSha256": _sha256_json(verification_binding),
        "verificationShutdownSha256": _sha256_json(verification_shutdown),
        "originalInterval": interval(original_binding, original_shutdown),
        "verificationInterval": interval(verification_binding, verification_shutdown),
        "statementPeriod": {
            "startedAtMs": statement["periodStartMs"],
            "endedAtMs": statement["periodEndMs"],
        },
        "statementSha256": _sha256_json(statement),
        "statementSourceSha256": statement_source_sha256,
        "billingWindowSha256": billing_window_sha256,
    }


def _audit_verification_receipt(
    receipt: dict[str, Any],
    *,
    mode: str,
    original_binding: dict[str, Any],
    original_shutdown: dict[str, Any],
    verification_binding: dict[str, Any],
    verification_shutdown: dict[str, Any],
    statement: dict[str, Any],
    statement_source_sha256: str,
    shutdown_basis: str | None,
    billing_window_sha256: str | None,
) -> dict[str, Any]:
    augmented = dict(receipt)
    augmented["schedulerAudit"] = _scheduler_audit(
        mode=mode,
        original_binding=original_binding,
        original_shutdown=original_shutdown,
        verification_binding=verification_binding,
        verification_shutdown=verification_shutdown,
        statement=statement,
        statement_source_sha256=statement_source_sha256,
        shutdown_basis=shutdown_basis,
        billing_window_sha256=billing_window_sha256,
    )
    return augmented


def _validate_scheduler_audit(
    receipt: dict[str, Any],
    *,
    mode: str,
    original_binding: dict[str, Any],
    original_shutdown: dict[str, Any],
    verification_binding: dict[str, Any],
    verification_shutdown: dict[str, Any],
    statement: dict[str, Any],
    statement_source_sha256: str,
    shutdown_basis: str | None,
    billing_window_sha256: str | None,
) -> None:
    audit = receipt.get("schedulerAudit")
    if type(audit) is not dict or set(audit) != SCHEDULER_AUDIT_KEYS:
        raise SchedulerError("billing_receipt_invalid", "scheduler_audit_invalid")
    expected = _scheduler_audit(
        mode=mode,
        original_binding=original_binding,
        original_shutdown=original_shutdown,
        verification_binding=verification_binding,
        verification_shutdown=verification_shutdown,
        statement=statement,
        statement_source_sha256=statement_source_sha256,
        shutdown_basis=shutdown_basis,
        billing_window_sha256=billing_window_sha256,
    )
    if audit != expected:
        raise SchedulerError("billing_receipt_invalid", "scheduler_audit_mismatch")


def _next_settle_paths(work: Path, start: int) -> tuple[int, str, str]:
    attempt = max(1, start)
    while True:
        claim_name = f"claimed-settle-{attempt}.json"
        receipt_name = f"settlement-receipt-{attempt}.json"
        if not os.path.lexists(work / claim_name) and not os.path.lexists(work / receipt_name):
            return attempt, claim_name, receipt_name
        attempt += 1


def _execute_settle(args: argparse.Namespace) -> tuple[int, dict[str, Any]]:
    work = _private_workdir(args.work_dir)
    if type(args.port) is not int or not 1 <= args.port <= 65535:
        raise SchedulerError("cli_invalid", "invalid_port")
    client_script = Path(args.client_script).resolve(strict=False) if args.client_script else _default_client()
    billing_path = Path(args.billing_module).resolve(strict=False) if args.billing_module else _default_billing_module()
    with _WorkLock(work):
        settle_state_path = work / "settle-state.json"
        prior: dict[str, Any] | None = None
        if os.path.lexists(settle_state_path):
            prior = _read_work_json(work, "settle-state.json", code="settle_state_invalid")
            if type(prior) is not dict:
                raise SchedulerError("settle_state_invalid", "object_required")
            if prior.get("submitted") is True or prior.get("phase") == "submitted":
                raise SchedulerError("replay_rejected", "settlement_already_submitted", exit_code=3)
            if prior.get("submitAttempted") is True:
                raise SchedulerError("submit_uncertain_reconciliation_required", "submit_attempt_already_latched", exit_code=3)
        binding = validate_binding(_read_work_json(work, "binding.json", code="binding_invalid"))
        run_state = _read_work_json(work, "run-state.json", code="run_state_invalid")
        if type(run_state) is not dict or run_state.get("phase") != "finished":
            raise SchedulerError("run_state_invalid", "finished_run_required")
        if (
            run_state.get("ok") is not True
            or run_state.get("experiment") != "succeeded"
            or run_state.get("shutdownConfirmed") is not True
            or type(run_state.get("transport")) is not dict
            or run_state["transport"].get("ok") is not True
        ):
            raise SchedulerError("run_not_successful", "successful_shutdown_and_transport_required")
        if run_state.get("bindingSha256") != _sha256_json(binding):
            raise SchedulerError("binding_invalid", "run_binding_digest_mismatch")
        shutdown = validate_shutdown(_read_work_json(work, "shutdown.json", code="shutdown_invalid"), binding)
        if run_state.get("shutdown") != shutdown:
            raise SchedulerError("shutdown_invalid", "run_shutdown_mismatch")
        report_path = work / "output" / "report.json"
        try:
            report_info = report_path.lstat()
            if stat.S_ISLNK(report_info.st_mode) or not stat.S_ISREG(report_info.st_mode) or report_info.st_size > MAX_JSON_BYTES:
                raise SchedulerError("report_invalid", "report_file_invalid")
            report_bytes = report_path.read_bytes()
        except SchedulerError:
            raise
        except OSError as exc:
            raise SchedulerError("report_invalid", "report_file_unavailable") from exc
        if run_state["transport"].get("reportSha256") != _sha256_bytes(report_bytes):
            raise SchedulerError("report_invalid", "report_file_hash_mismatch")
        _validate_report(_strict_json(report_bytes, code="report_invalid"), binding, code="report_invalid")

        attempt, claim_name, receipt_name = _next_settle_paths(work, 1)
        settle_state: dict[str, Any] = {
            "schemaVersion": SCHEMA_VERSION,
            "phase": "validating",
            "attempt": attempt,
            "submitted": False,
            "submitAttempted": False,
            "submittedAtMs": None,
            "claimFile": None,
            "receiptFile": None,
            "costCents": None,
            "costMills": None,
            "shutdownReceiptHash": None,
            "verificationMode": None,
            "billingWindowSha256": None,
            "originalBindingSha256": None,
            "originalShutdownSha256": None,
            "verificationBindingSha256": None,
            "verificationShutdownSha256": None,
            "error": None,
            "nextAction": None,
            "attempts": list(prior.get("attempts", [])) if prior and isinstance(prior.get("attempts"), list) else [],
        }

        def block(code: str, detail: str = "") -> None:
            error = {"code": code}
            if detail:
                error["detail"] = detail
            settle_state["phase"] = "blocked"
            settle_state["error"] = error
            settle_state["nextAction"] = (
                "reclaim_same_quote"
                if code == "claim_failed"
                else ("retry_with_verified_settlement" if code.startswith("statement_") or code.startswith("billing_") else "reconcile_settle")
            )
            settle_state["attempts"].append({"attempt": attempt, "atMs": int(time.time() * 1000), "phase": settle_state["phase"], **error})
            _atomic_write_json(settle_state_path, settle_state)
            raise SchedulerError(code, detail, exit_code=3)

        try:
            try:
                statement_path, statement_raw = _local_regular_file(args.statement, code="statement_invalid", max_bytes=MAX_STATEMENT_BYTES)
                _, source_raw = _local_regular_file(args.statement_source, code="statement_source_invalid", max_bytes=MAX_SOURCE_BYTES)
            except SchedulerError as exc:
                block(exc.code, exc.detail)
            statement = _strict_json(statement_raw, code="statement_invalid")
            if type(statement) is not dict:
                block("statement_invalid", "object_required")
            source_digest = statement.get("sourceSha256")
            if type(source_digest) is not str or not HEX64.fullmatch(source_digest):
                block("statement_invalid", "source_digest_invalid")
            if not source_raw:
                block("statement_source_invalid", "empty_source")
            statement_source_sha256 = _sha256_bytes(source_raw)
            if statement_source_sha256 != source_digest:
                block("statement_source_hash_mismatch", "raw_statement_hash_mismatch")
            try:
                client_path, _ = _local_regular_file(str(client_script), code="client_unavailable", max_bytes=4 * 1024 * 1024)
                billing_module = _load_python_module(billing_path, label="billing")
                verifier = getattr(billing_module, "verify_settlement", None)
                if not callable(verifier):
                    raise SchedulerError("billing_unavailable", "verify_settlement_missing", exit_code=3)
            except SchedulerError as exc:
                block(exc.code, exc.detail)
            shutdown_basis = _shutdown_stop_basis(work, run_state, binding, shutdown)
            strict_failure: SchedulerError | None = None
            try:
                strict_verified = verifier(binding=binding, shutdown=shutdown, statement=statement)
            except Exception as exc:
                code = getattr(exc, "code", "billing_verification_failed")
                strict_verified = None
                strict_failure = SchedulerError(
                    "billing_rejected", code if type(code) is str and code else "verification_failed"
                )
            else:
                if strict_verified is None:
                    strict_failure = SchedulerError("billing_rejected", "verification_failed")
            verification_binding = binding
            verification_shutdown = shutdown
            billing_window_sha256: str | None = None
            if strict_verified is not None:
                try:
                    receipt = _validate_settlement_receipt(
                        strict_verified, binding=binding, shutdown=shutdown, statement=statement
                    )
                except SchedulerError as exc:
                    block(exc.code, exc.detail)
                verification_mode = "strict"
            else:
                if not args.billing_window:
                    failure = strict_failure or SchedulerError("billing_rejected", "verification_failed")
                    block(failure.code, failure.detail)
                try:
                    window, window_raw = _load_billing_window(args.billing_window)
                    _validate_billing_window(
                        window,
                        binding=binding,
                        shutdown=shutdown,
                        statement=statement,
                        statement_sha256=_sha256_json(statement),
                        statement_source_sha256=statement_source_sha256,
                        shutdown_basis=shutdown_basis,
                    )
                except SchedulerError as exc:
                    block(exc.code, exc.detail)
                billing_window_sha256 = _sha256_bytes(window_raw)
                verification_binding = dict(binding)
                verification_binding["startedAtMs"] = window["billingStartMs"]
                verification_shutdown = dict(shutdown)
                verification_shutdown["stoppedAtMs"] = window["billingEndMs"]
                try:
                    verified = verifier(
                        binding=verification_binding,
                        shutdown=verification_shutdown,
                        statement=statement,
                    )
                except Exception as exc:
                    code = getattr(exc, "code", "billing_verification_failed")
                    block("billing_rejected", code if type(code) is str and code else "verification_failed")
                try:
                    receipt = _validate_settlement_receipt(
                        verified,
                        binding=verification_binding,
                        shutdown=verification_shutdown,
                        statement=statement,
                    )
                except SchedulerError as exc:
                    block(exc.code, exc.detail)
                try:
                    _atomic_write_json(work / "verification-binding.json", verification_binding)
                    _atomic_write_json(work / "verification-shutdown.json", verification_shutdown)
                except SchedulerError as exc:
                    block(exc.code, exc.detail)
                verification_mode = "billing_window"
            receipt = _audit_verification_receipt(
                receipt,
                mode=verification_mode,
                original_binding=binding,
                original_shutdown=shutdown,
                verification_binding=verification_binding,
                verification_shutdown=verification_shutdown,
                statement=statement,
                statement_source_sha256=statement_source_sha256,
                shutdown_basis=shutdown_basis,
                billing_window_sha256=billing_window_sha256,
            )
            try:
                _validate_scheduler_audit(
                    receipt,
                    mode=verification_mode,
                    original_binding=binding,
                    original_shutdown=shutdown,
                    verification_binding=verification_binding,
                    verification_shutdown=verification_shutdown,
                    statement=statement,
                    statement_source_sha256=statement_source_sha256,
                    shutdown_basis=shutdown_basis,
                    billing_window_sha256=billing_window_sha256,
                )
            except SchedulerError as exc:
                block(exc.code, exc.detail)
            receipt_bytes = _write_new_json(work / receipt_name, receipt)
            _atomic_write_json(work / "verification-receipt.json", receipt)
            settle_state["receiptFile"] = receipt_name
            settle_state["costCents"] = receipt["costCents"]
            settle_state["costMills"] = receipt["costMills"]
            settle_state["verificationMode"] = verification_mode
            settle_state["billingWindowSha256"] = billing_window_sha256
            settle_state["originalBindingSha256"] = _sha256_json(binding)
            settle_state["originalShutdownSha256"] = _sha256_json(shutdown)
            settle_state["verificationBindingSha256"] = receipt["bindingSha256"]
            settle_state["verificationShutdownSha256"] = receipt["shutdownSha256"]
            settle_state["phase"] = "claiming"
            settle_state["claimFile"] = claim_name
            _atomic_write_json(settle_state_path, settle_state)
            claim_result = _run_python_component(
                client_path,
                [
                    "claim",
                    "--port",
                    str(args.port),
                    "--work-dir",
                    str(work),
                    "--team-id",
                    binding["teamId"],
                    "--job-id",
                    binding["jobId"],
                    "--spec-hash",
                    binding["specHash"],
                    "--quote-digest",
                    binding["quoteDigest"],
                    "--out",
                    claim_name,
                    "--http-timeout",
                    str(args.http_timeout),
                ],
                cwd=work,
                timeout=max(30.0, float(args.http_timeout) + 15.0),
            )
            if claim_result.get("launchError") or claim_result["timedOut"] or claim_result["returncode"] != 0:
                detail = "timeout" if claim_result["timedOut"] else "claim_command_failed"
                try:
                    failure = _parse_last_json(claim_result["stdout"], code="claim_failed")
                    if type(failure) is dict and type(failure.get("error")) is dict and type(failure["error"].get("code")) is str:
                        detail = failure["error"]["code"]
                except SchedulerError:
                    pass
                block("claim_failed", detail)
            try:
                _validate_claim_response((work / claim_name).read_bytes(), binding, int(time.time() * 1000))
            except SchedulerError as exc:
                block("claim_failed", exc.detail or exc.code)
            except OSError:
                block("claim_failed", "claim_file_unavailable")
            settle_state["phase"] = "submitting"
            settle_state["submitAttempted"] = True
            settle_state["submitAttemptedAtMs"] = int(time.time() * 1000)
            _atomic_write_json(settle_state_path, settle_state)
            submit_result = _run_python_component(
                client_path,
                [
                    "submit",
                    "--port",
                    str(args.port),
                    "--work-dir",
                    str(work),
                    "--claimed-file",
                    claim_name,
                    "--report-file",
                    "output/report.json",
                    "--receipt-file",
                    receipt_name,
                    "--cost-cents",
                    str(receipt["costCents"]),
                    "--http-timeout",
                    str(args.http_timeout),
                ],
                cwd=work,
                timeout=max(30.0, float(args.http_timeout) + 15.0),
            )
            expected_hash = _sha256_bytes(receipt_bytes)
            submit_error: SchedulerError | None = None
            if submit_result.get("launchError"):
                submit_error = SchedulerError("submit_failed", "launch_failed")
            elif submit_result["timedOut"]:
                submit_error = SchedulerError("submit_failed", "timeout")
            elif submit_result["returncode"] != 0:
                submit_error = SchedulerError("submit_failed", "client_rejected")
            if submit_error is None:
                try:
                    payload = _parse_last_json(submit_result["stdout"], code="submit_response_invalid")
                    if (
                        type(payload) is not dict
                        or payload.get("ok") is not True
                        or payload.get("command") != "submit"
                        or payload.get("teamId") != binding["teamId"]
                        or payload.get("jobId") != binding["jobId"]
                        or payload.get("status") != "succeeded"
                        or payload.get("costCents") != receipt["costCents"]
                        or payload.get("shutdownReceiptHash") != expected_hash
                    ):
                        raise SchedulerError("submit_response_invalid", "response_mismatch")
                except SchedulerError as exc:
                    submit_error = exc
            if submit_error is not None:
                settle_state["phase"] = "submit_uncertain"
                settle_state["error"] = _result_error(submit_error)
                settle_state["nextAction"] = "reconcile_submit"
                settle_state["attempts"].append(
                    {"attempt": attempt, "atMs": int(time.time() * 1000), "phase": "submit_uncertain", **_result_error(submit_error)}
                )
                _atomic_write_json(settle_state_path, settle_state)
                raise SchedulerError("submit_uncertain", submit_error.detail or submit_error.code, exit_code=3)
            settle_state["phase"] = "submitted"
            settle_state["submitted"] = True
            settle_state["submittedAtMs"] = int(time.time() * 1000)
            settle_state["shutdownReceiptHash"] = expected_hash
            settle_state["error"] = None
            settle_state["nextAction"] = "verify_platform_report"
            _atomic_write_json(settle_state_path, settle_state)
            result_payload = {
                "ok": True,
                "command": "settle",
                "status": "submitted",
                "jobId": binding["jobId"],
                "teamId": binding["teamId"],
                "costCents": receipt["costCents"],
                "costMills": receipt["costMills"],
                "claimFile": claim_name,
                "receiptFile": receipt_name,
                "shutdownReceiptHash": expected_hash,
                "stateFile": settle_state_path.name,
            }
            try:
                _write_new_json(work / "submit-result.json", result_payload)
            except SchedulerError:
                pass
            return 0, result_payload
        except SchedulerError:
            raise
        except BaseException as exc:
            error = _result_error(exc)
            settle_state["phase"] = "blocked"
            settle_state["error"] = error
            settle_state["nextAction"] = "reconcile_settle"
            settle_state["attempts"].append({"attempt": attempt, "atMs": int(time.time() * 1000), **error})
            try:
                _atomic_write_json(settle_state_path, settle_state)
            except SchedulerError:
                pass
            raise SchedulerError(error["code"], error.get("detail", ""), exit_code=3) from exc


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise SchedulerError("cli_invalid", "invalid_arguments")


def _build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="research_r4_scheduler.py", description="Run and settle one approved R4 AutoDL job on msa2.")
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--work-dir", required=True)
    run.add_argument("--state-dir", required=True)
    run.add_argument("--team-id", required=True)
    run.add_argument("--batch-id", required=True)
    run.add_argument("--job-id", required=True)
    run.add_argument("--ssh-config", required=True)
    run.add_argument("--experiment-dir", required=True)
    run.add_argument("--max-seconds", type=int, required=True)
    run.add_argument("--port", type=int, required=True)
    run.add_argument("--adapter-dir", required=True)
    run.add_argument("--runtime-dir", required=True)
    run.add_argument("--shutdown-reserve-seconds", type=int, default=DEFAULT_SHUTDOWN_RESERVE_SECONDS)
    run.add_argument("--transport-module")
    run.add_argument("--power-script")
    run.add_argument("--node")
    run.add_argument("--power-timeout-seconds", type=int, default=300)
    run.add_argument("--client-script")
    run.add_argument("--keepalive-interval", default="20")
    run.add_argument("--http-timeout", default="30")
    settle = sub.add_parser("settle")
    settle.add_argument("--work-dir", required=True)
    settle.add_argument("--port", type=int, required=True)
    settle.add_argument("--statement", required=True)
    settle.add_argument("--statement-source", required=True)
    settle.add_argument("--billing-window")
    settle.add_argument("--billing-module")
    settle.add_argument("--client-script")
    settle.add_argument("--http-timeout", default="30")
    return parser


def _emit_json(payload: dict[str, Any]) -> None:
    data = (json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    try:
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
    except AttributeError:
        sys.stdout.write(data.decode("utf-8"))
        sys.stdout.flush()


def main(argv: Sequence[str] | None = None) -> int:
    command_name = ""
    try:
        args = _build_parser().parse_args(argv)
        command_name = str(args.command)
        if command_name == "run":
            returncode, payload = _execute_run(args)
        else:
            returncode, payload = _execute_settle(args)
        _emit_json(payload)
        return returncode
    except SchedulerError as exc:
        payload = exc.payload()
        if command_name:
            payload["command"] = command_name
        _emit_json(payload)
        return exc.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
