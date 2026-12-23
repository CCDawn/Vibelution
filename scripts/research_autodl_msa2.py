#!/usr/bin/env python3
"""Offline-approval bridge for the AutoDL AutoGrab scheduler on msa2.

The bridge owns only quote capture, local batch authorization and the scheduler
lifecycle. It never executes research workloads, manages SSH, stores account
credentials or forwards child-process output.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import math
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from pathlib import Path
from typing import Any, Sequence


SCHEMA_VERSION = 1
MAX_REQUEST_BYTES = 64 * 1024
MAX_STATE_BYTES = 512 * 1024
MAX_CHILD_STDOUT_BYTES = 64 * 1024
MAX_CHILD_STDERR_BYTES = 8 * 1024
MAX_JOBS = 16
MAX_TIMEOUT_SECONDS = 300
MAX_QUOTE_TTL_SECONDS = 3600
MAX_AUTHORIZATION_TTL_SECONDS = 86_400
MAX_HOURLY_CENTS = 10_000_000
MAX_DURATION_HOURS = 720
MAX_BATCH_TOTAL_CENTS = MAX_JOBS * MAX_HOURLY_CENTS * MAX_DURATION_HOURS
LOCK_WAIT_SECONDS = 30.0
ADAPTER_FILENAME = "research_autodl_once.mjs"
ADAPTER_SAFETY_MARGIN_MS = 250
MIN_EXECUTION_WINDOW_MS = 750

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
OPERATOR_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._@:-]{0,63}$")
SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
INSTANCE_UUID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{3,63}$")
UTC_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
DECIMAL_RE = re.compile(r"^[0-9]{1,12}(?:\.[0-9]{1,30})?(?:[eE][+-]?[0-9]{1,3})?$")
TIMESTAMP_PREFIX_RE = re.compile(r"^\[[^\]\r\n]{1,80} America/New_York\] ")
QUOTE_LINE_RE = re.compile(
    r"^发现 ([A-Za-z0-9_-]{1,64})/([A-Za-z0-9_-]{1,64})："
    r"GPU ¥([0-9]{1,12}(?:\.[0-9]{1,30})?(?:[eE][+-]?[0-9]{1,3})?)/小时；"
    r"镜像 (.+?) / CUDA ([0-9]{1,3}(?:\.[0-9]{1,3})?)。$"
)

REQUEST_KEYS = frozenset({"schema_version", "team_id", "batch_id", "jobs"})
JOB_REQUIRED_KEYS = frozenset(
    {
        "job_id",
        "experiment_spec_summary",
        "gpu_model",
        "region",
        "image",
        "duration_hours",
        "max_hourly_cents",
    }
)
JOB_OPTIONAL_KEYS = frozenset({"base_image_uuid", "gpu_count"})
STATE_KEYS = frozenset(
    {
        "schema_version",
        "team_id",
        "batch_id",
        "batch_key",
        "sub_user",
        "spec",
        "spec_digest",
        "status",
        "latest_quote_digest",
        "active_authorization_id",
        "active_authorization_digest",
        "jobs",
        "created_at",
        "updated_at",
    }
)
STATE_JOB_KEYS = frozenset(
    {
        "job_id",
        "job_key",
        "job_directory",
        "experiment_spec_summary",
        "initialized",
        "status",
        "quote_digest",
        "pid",
        "mode",
        "started_at",
        "error_code",
    }
)
AUTHORIZATION_RECORD_KEYS = frozenset(
    {
        "authorization_id",
        "team_id",
        "batch_id",
        "quote_digest",
        "batch_spec_digest",
        "operator",
        "authorized_at",
        "expires_at",
        "status",
        "consumed_at",
        "invalidated_at",
        "invalidated_reason",
        "concurrency",
        "total_cents",
        "max_total_cents",
        "job_caps",
        "estimate_variance_acknowledged",
        "job_ids",
    }
)
AUTHORIZATION_JOB_CAP_KEYS = frozenset({"job_id", "max_hourly_cents", "duration_hours", "max_total_cents"})
STATE_STATUSES = frozenset(
    {
        "initializing",
        "initialized",
        "quoting",
        "quoted",
        "authorized",
        "starting",
        "started",
        "unknown",
    }
)
STATE_JOB_STATUSES = frozenset(
    {"new", "initialized", "quoted", "starting", "started", "unknown", "blocked"}
)
AUTH_STATUSES = frozenset({"active", "consumed", "superseded", "expired"})
ADAPTER_RESULT_KEYS = frozenset(
    {
        "schema_version",
        "ok",
        "job_id",
        "outcome",
        "order_state",
        "instance_uuid",
        "machine_id",
        "region",
        "image_uuid",
        "paid_submission_attempted",
        "requires_manual_reconciliation",
        "error_code",
    }
)
ADAPTER_OUTCOMES = frozenset({"completed", "pending", "rejected_stock", "no_purchase", "blocked", "unknown"})
ADAPTER_ERROR_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")


class BridgeError(Exception):
    """A sanitized error that is safe to place in JSON output."""

    def __init__(
        self,
        code: str,
        detail: str = "",
        *,
        exit_code: int = 2,
        next_action: str = "",
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail
        self.exit_code = exit_code
        self.next_action = next_action
        self.extra = extra or {}

    def payload(self) -> dict[str, Any]:
        error: dict[str, Any] = {"code": self.code}
        if self.detail:
            error["detail"] = self.detail
        if self.next_action:
            error["next_action"] = self.next_action
        result: dict[str, Any] = {"ok": False, "error": error}
        result.update(self.extra)
        return result


def _canonical_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _sha256_json(value: Any) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _format_utc(value: datetime) -> str:
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc(value: Any) -> datetime:
    if not isinstance(value, str) or not UTC_RE.fullmatch(value):
        raise BridgeError("state_invalid", "invalid_timestamp")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise BridgeError("state_invalid", "invalid_timestamp") from exc


def _is_expired(now: datetime, timestamp: str) -> bool:
    return now >= _parse_utc(timestamp)


def _strict_json_bytes(raw: bytes, max_bytes: int, *, code: str = "json_invalid") -> Any:
    if len(raw) > max_bytes:
        raise BridgeError(code, "json_too_large")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BridgeError(code, "invalid_utf8") from exc

    def no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise BridgeError(code, "duplicate_json_key")
            result[key] = value
        return result

    def reject_constant(_: str) -> Any:
        raise BridgeError(code, "non_finite_number")

    try:
        return json.loads(
            text,
            object_pairs_hook=no_duplicates,
            parse_constant=reject_constant,
        )
    except BridgeError:
        raise
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise BridgeError(code, "invalid_json") from exc


def _read_bounded_file(path: Path, max_bytes: int, *, code: str) -> bytes:
    try:
        with path.open("rb") as handle:
            data = handle.read(max_bytes + 1)
    except OSError as exc:
        raise BridgeError(code, "read_failed") from exc
    if len(data) > max_bytes:
        raise BridgeError(code, "json_too_large")
    return data


def _bounded_text(value: Any, *, field: str, limit: int, code: str = "request_invalid") -> str:
    if not isinstance(value, str) or not value or len(value) > limit or value.strip() != value:
        raise BridgeError(code, f"invalid_{field}")
    if any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in value):
        raise BridgeError(code, f"invalid_{field}")
    return value


def _identifier(value: Any, *, field: str, code: str = "request_invalid") -> str:
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise BridgeError(code, f"invalid_{field}")
    return value


def _digest(value: Any, *, field: str = "quote_digest", code: str = "request_invalid") -> str:
    if not isinstance(value, str) or not DIGEST_RE.fullmatch(value):
        raise BridgeError(code, f"invalid_{field}")
    return value


def _integer(value: Any, *, field: str, low: int, high: int, code: str = "request_invalid") -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise BridgeError(code, f"invalid_{field}")
    return value


def _normalize_request(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise BridgeError("request_invalid", "request_must_be_object")
    if set(raw) != REQUEST_KEYS:
        raise BridgeError("request_invalid", "unexpected_or_missing_field")
    if raw.get("schema_version") != SCHEMA_VERSION or isinstance(raw.get("schema_version"), bool):
        raise BridgeError("request_invalid", "unsupported_schema_version")
    team_id = _identifier(raw.get("team_id"), field="team_id")
    batch_id = _identifier(raw.get("batch_id"), field="batch_id")
    raw_jobs = raw.get("jobs")
    if not isinstance(raw_jobs, list) or not 1 <= len(raw_jobs) <= MAX_JOBS:
        raise BridgeError("request_invalid", "invalid_jobs")

    jobs: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for raw_job in raw_jobs:
        if not isinstance(raw_job, dict):
            raise BridgeError("request_invalid", "job_must_be_object")
        keys = set(raw_job)
        if not JOB_REQUIRED_KEYS.issubset(keys) or not keys.issubset(JOB_REQUIRED_KEYS | JOB_OPTIONAL_KEYS):
            raise BridgeError("request_invalid", "unexpected_or_missing_job_field")
        job_id = _identifier(raw_job.get("job_id"), field="job_id")
        if job_id in seen_ids:
            raise BridgeError("request_invalid", "duplicate_job_id")
        seen_ids.add(job_id)
        summary = _bounded_text(
            raw_job.get("experiment_spec_summary"),
            field="experiment_spec_summary",
            limit=500,
        )
        gpu_model = _bounded_text(raw_job.get("gpu_model"), field="gpu_model", limit=80)
        region = _bounded_text(raw_job.get("region"), field="region", limit=80)
        image = _bounded_text(raw_job.get("image"), field="image", limit=120)
        base_image_uuid = raw_job.get("base_image_uuid", "")
        if base_image_uuid != "" and (
            not isinstance(base_image_uuid, str) or not SAFE_TOKEN_RE.fullmatch(base_image_uuid)
        ):
            raise BridgeError("request_invalid", "invalid_base_image_uuid")
        gpu_count = raw_job.get("gpu_count", 1)
        if isinstance(gpu_count, bool) or not isinstance(gpu_count, int):
            raise BridgeError("request_invalid", "invalid_gpu_count")
        if gpu_count != 1:
            raise BridgeError("unsupported_gpu_count", "only_single_gpu_machines_supported")
        duration = _integer(
            raw_job.get("duration_hours"),
            field="duration_hours",
            low=1,
            high=MAX_DURATION_HOURS,
        )
        cap = _integer(
            raw_job.get("max_hourly_cents"),
            field="max_hourly_cents",
            low=1,
            high=MAX_HOURLY_CENTS,
        )
        jobs.append(
            {
                "job_id": job_id,
                "experiment_spec_summary": summary,
                "gpu_model": gpu_model,
                "region": region,
                "image": image,
                "base_image_uuid": base_image_uuid,
                "duration_hours": duration,
                "max_hourly_cents": cap,
                "gpu_count": 1,
            }
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "team_id": team_id,
        "batch_id": batch_id,
        "jobs": jobs,
    }


def _read_request(source: str) -> dict[str, Any]:
    if source == "-":
        try:
            raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
        except OSError as exc:
            raise BridgeError("request_invalid", "stdin_read_failed") from exc
    else:
        path = Path(source)
        if not path.is_absolute():
            raise BridgeError("request_invalid", "request_path_must_be_absolute")
        try:
            resolved = path.resolve(strict=True)
        except OSError as exc:
            raise BridgeError("request_invalid", "request_file_unavailable") from exc
        if not resolved.is_file():
            raise BridgeError("request_invalid", "request_file_unavailable")
        raw = _read_bounded_file(resolved, MAX_REQUEST_BYTES, code="request_invalid")
    return _normalize_request(_strict_json_bytes(raw, MAX_REQUEST_BYTES, code="request_invalid"))


def _batch_key(team_id: str, batch_id: str) -> str:
    return hashlib.sha256(f"{team_id}\0{batch_id}".encode("utf-8")).hexdigest()[:32]


def _job_key(job_id: str) -> str:
    return hashlib.sha256(job_id.encode("utf-8")).hexdigest()[:24]


def _state_root(raw: str, *, create: bool, missing_code: str = "invalid_state_dir") -> Path:
    path = Path(raw)
    if not path.is_absolute():
        raise BridgeError("invalid_state_dir", "absolute_path_required")
    try:
        if create:
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
        elif not path.exists():
            raise BridgeError(missing_code, "directory_unavailable")
        resolved = path.resolve(strict=True)
    except BridgeError:
        raise
    except OSError as exc:
        raise BridgeError("invalid_state_dir", "directory_unavailable") from exc
    if not resolved.is_dir():
        raise BridgeError("invalid_state_dir", "not_a_directory")
    return resolved


def _scripts_root(raw: str) -> Path:
    path = Path(raw)
    if not path.is_absolute():
        raise BridgeError("invalid_scripts_dir", "absolute_path_required")
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise BridgeError("invalid_scripts_dir", "directory_unavailable") from exc
    if not resolved.is_dir():
        raise BridgeError("invalid_scripts_dir", "not_a_directory")
    for filename in ("job.mjs", "grab.mjs"):
        candidate = resolved / filename
        try:
            file_resolved = candidate.resolve(strict=True)
            file_resolved.relative_to(resolved)
        except (OSError, ValueError) as exc:
            raise BridgeError("invalid_scripts_dir", "required_script_missing") from exc
        if not file_resolved.is_file():
            raise BridgeError("invalid_scripts_dir", "required_script_missing")
    return resolved


def _node_path() -> str:
    candidate = shutil.which("node")
    if not candidate:
        raise BridgeError("node_unavailable", exit_code=3)
    return candidate


def _batch_dir(root: Path, key: str) -> Path:
    return root / "batches" / key


def _atomic_write_json(path: Path, value: Any) -> bytes:
    data = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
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
        except Exception:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
            raise
    except OSError as exc:
        raise BridgeError("state_io_error", "atomic_write_failed", exit_code=3) from exc
    return data


class _StateLock:
    def __init__(self, root: Path) -> None:
        self.path = root / "bridge.lock"
        self._handle: Any = None

    def __enter__(self) -> "_StateLock":
        try:
            handle = self.path.open("a+b")
        except OSError as exc:
            raise BridgeError("state_unavailable", "lock_open_failed", exit_code=3) from exc
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b"\0")
                    handle.flush()
                deadline = time.monotonic() + LOCK_WAIT_SECONDS
                while True:
                    handle.seek(0)
                    try:
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError as exc:
                        if time.monotonic() >= deadline:
                            raise BridgeError("state_busy", exit_code=3) from exc
                        time.sleep(0.02)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        except Exception:
            handle.close()
            raise
        self._handle = handle
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        handle = self._handle
        if handle is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            handle.close()
            self._handle = None


def _new_state(request: dict[str, Any], now: datetime, sub_user: bool) -> dict[str, Any]:
    key = _batch_key(request["team_id"], request["batch_id"])
    timestamp = _format_utc(now)
    jobs = []
    for spec in request["jobs"]:
        job_key = _job_key(spec["job_id"])
        jobs.append(
            {
                "job_id": spec["job_id"],
                "job_key": job_key,
                "job_directory": f"jobs/{job_key}/autodl",
                "experiment_spec_summary": spec["experiment_spec_summary"],
                "initialized": False,
                "status": "new",
                "quote_digest": None,
                "pid": None,
                "mode": None,
                "started_at": None,
                "error_code": "",
            }
        )
    return {
        "schema_version": SCHEMA_VERSION,
        "team_id": request["team_id"],
        "batch_id": request["batch_id"],
        "batch_key": key,
        "sub_user": sub_user,
        "spec": request,
        "spec_digest": _sha256_json(request),
        "status": "initializing",
        "latest_quote_digest": None,
        "active_authorization_id": None,
        "active_authorization_digest": None,
        "jobs": jobs,
        "created_at": timestamp,
        "updated_at": timestamp,
    }


def _state_path(batch_dir: Path) -> Path:
    return batch_dir / "state.json"


def _authorization_path(batch_dir: Path) -> Path:
    return batch_dir / "authorization.json"


def _load_state(path: Path, root: Path) -> dict[str, Any]:
    doc = _strict_json_bytes(
        _read_bounded_file(path, MAX_STATE_BYTES, code="state_invalid"),
        MAX_STATE_BYTES,
        code="state_invalid",
    )
    if not isinstance(doc, dict) or set(doc) != STATE_KEYS or doc.get("schema_version") != SCHEMA_VERSION:
        raise BridgeError("state_invalid", "state_schema_invalid")
    try:
        request = _normalize_request(doc["spec"])
    except BridgeError as exc:
        raise BridgeError("state_invalid", "state_spec_invalid") from exc
    team_id = _identifier(doc.get("team_id"), field="team_id", code="state_invalid")
    batch_id = _identifier(doc.get("batch_id"), field="batch_id", code="state_invalid")
    if team_id != request["team_id"] or batch_id != request["batch_id"]:
        raise BridgeError("state_invalid", "state_identity_mismatch")
    if not isinstance(doc.get("sub_user"), bool):
        raise BridgeError("state_invalid", "state_account_invalid")
    expected_key = _batch_key(team_id, batch_id)
    if doc.get("batch_key") != expected_key or doc.get("spec_digest") != _sha256_json(request):
        raise BridgeError("state_invalid", "state_digest_mismatch")
    if doc.get("status") not in STATE_STATUSES:
        raise BridgeError("state_invalid", "state_status_invalid")
    latest = doc.get("latest_quote_digest")
    if latest is not None:
        _digest(latest, code="state_invalid")
    active_id = doc.get("active_authorization_id")
    active_digest = doc.get("active_authorization_digest")
    if active_id is not None:
        _identifier(active_id, field="authorization_id", code="state_invalid")
    if active_digest is not None:
        _digest(active_digest, field="authorization_digest", code="state_invalid")
    _parse_utc(doc.get("created_at"))
    _parse_utc(doc.get("updated_at"))
    jobs = doc.get("jobs")
    if not isinstance(jobs, list) or len(jobs) != len(request["jobs"]):
        raise BridgeError("state_invalid", "state_jobs_invalid")
    expected_jobs = {item["job_id"]: item for item in request["jobs"]}
    seen_jobs: set[str] = set()
    for job in jobs:
        if not isinstance(job, dict) or set(job) != STATE_JOB_KEYS:
            raise BridgeError("state_invalid", "state_job_schema_invalid")
        job_id = job.get("job_id")
        if job_id not in expected_jobs or job_id in seen_jobs:
            raise BridgeError("state_invalid", "state_job_identity_invalid")
        seen_jobs.add(job_id)
        expected_key_value = _job_key(job_id)
        if (
            job.get("job_key") != expected_key_value
            or job.get("job_directory") != f"jobs/{expected_key_value}/autodl"
            or job.get("experiment_spec_summary") != expected_jobs[job_id]["experiment_spec_summary"]
        ):
            raise BridgeError("state_invalid", "state_job_binding_invalid")
        if not isinstance(job.get("initialized"), bool) or job.get("status") not in STATE_JOB_STATUSES:
            raise BridgeError("state_invalid", "state_job_status_invalid")
        if job.get("quote_digest") is not None:
            _digest(job["quote_digest"], code="state_invalid")
        if job.get("pid") is not None:
            _integer(job["pid"], field="pid", low=1, high=2_147_483_647, code="state_invalid")
        if job.get("mode") not in (None, "buy"):
            raise BridgeError("state_invalid", "state_job_mode_invalid")
        if job.get("started_at") is not None:
            _parse_utc(job["started_at"])
        if not isinstance(job.get("error_code"), str) or len(job["error_code"]) > 64:
            raise BridgeError("state_invalid", "state_job_error_invalid")
    if seen_jobs != set(expected_jobs):
        raise BridgeError("state_invalid", "state_job_set_invalid")
    batch_dir = path.parent.resolve()
    try:
        batch_dir.relative_to(root)
    except ValueError as exc:
        raise BridgeError("state_invalid", "state_path_escape") from exc
    return doc


def _load_quote(path: Path) -> tuple[str, dict[str, Any]]:
    doc = _strict_json_bytes(
        _read_bounded_file(path, MAX_STATE_BYTES, code="quote_invalid"),
        MAX_STATE_BYTES,
        code="quote_invalid",
    )
    if not isinstance(doc, dict) or set(doc) != {"schema_version", "quote_digest", "quote"}:
        raise BridgeError("quote_invalid", "quote_envelope_invalid")
    if doc.get("schema_version") != SCHEMA_VERSION:
        raise BridgeError("quote_invalid", "quote_schema_invalid")
    digest = _digest(doc.get("quote_digest"), code="quote_invalid")
    quote = doc.get("quote")
    if not isinstance(quote, dict) or _sha256_json(quote) != digest:
        raise BridgeError("quote_digest_mismatch")
    if not isinstance(quote.get("sub_user"), bool):
        raise BridgeError("quote_invalid", "quote_account_missing")
    return digest, quote


def _quote_job_caps(quote: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "job_id": item["job_id"],
            "max_hourly_cents": item["max_hourly_cents"],
            "duration_hours": item["duration_hours"],
            "max_total_cents": item["max_total_cents"],
        }
        for item in quote["jobs"]
    ]


def _new_authorization(
    state: dict[str, Any],
    quote_digest: str,
    quote: dict[str, Any],
    operator: str,
    expires_at: str,
    now: datetime,
) -> dict[str, Any]:
    return {
        "authorization_id": f"auth-{secrets.token_hex(12)}",
        "team_id": state["team_id"],
        "batch_id": state["batch_id"],
        "quote_digest": quote_digest,
        "batch_spec_digest": state["spec_digest"],
        "operator": operator,
        "authorized_at": _format_utc(now),
        "expires_at": expires_at,
        "status": "active",
        "consumed_at": None,
        "invalidated_at": None,
        "invalidated_reason": "",
        "concurrency": quote["concurrency"],
        "total_cents": quote["total_cents"],
        "max_total_cents": quote["max_total_cents"],
        "job_caps": _quote_job_caps(quote),
        "estimate_variance_acknowledged": True,
        "job_ids": [item["job_id"] for item in quote["jobs"]],
    }


def _authorization_envelope(record: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "authorization_digest": _sha256_json(record),
        "authorization": record,
    }


def _write_authorization(path: Path, record: dict[str, Any]) -> dict[str, Any]:
    envelope = _authorization_envelope(record)
    _atomic_write_json(path, envelope)
    return envelope


def _load_authorization(path: Path) -> tuple[str, dict[str, Any]]:
    doc = _strict_json_bytes(
        _read_bounded_file(path, MAX_STATE_BYTES, code="authorization_invalid"),
        MAX_STATE_BYTES,
        code="authorization_invalid",
    )
    if not isinstance(doc, dict) or set(doc) != {"schema_version", "authorization_digest", "authorization"}:
        raise BridgeError("authorization_invalid", "authorization_envelope_invalid")
    if doc.get("schema_version") != SCHEMA_VERSION:
        raise BridgeError("authorization_invalid", "authorization_schema_invalid")
    digest = _digest(doc.get("authorization_digest"), field="authorization_digest", code="authorization_invalid")
    record = doc.get("authorization")
    if not isinstance(record, dict) or set(record) != AUTHORIZATION_RECORD_KEYS:
        raise BridgeError("authorization_invalid", "authorization_schema_invalid")
    if _sha256_json(record) != digest:
        raise BridgeError("authorization_invalid", "authorization_digest_mismatch")
    if record.get("status") not in AUTH_STATUSES:
        raise BridgeError("authorization_invalid", "authorization_status_invalid")
    _parse_utc(record.get("authorized_at"))
    _parse_utc(record.get("expires_at"))
    if record.get("consumed_at") is not None:
        _parse_utc(record["consumed_at"])
    if record.get("invalidated_at") is not None:
        _parse_utc(record["invalidated_at"])
    if record.get("estimate_variance_acknowledged") is not True:
        raise BridgeError("authorization_invalid", "estimate_variance_acknowledgement_missing")
    _integer(
        record.get("max_total_cents"),
        field="max_total_cents",
        low=1,
        high=MAX_BATCH_TOTAL_CENTS,
        code="authorization_invalid",
    )
    job_caps = record.get("job_caps")
    if not isinstance(job_caps, list) or not 1 <= len(job_caps) <= MAX_JOBS:
        raise BridgeError("authorization_invalid", "authorization_job_caps_invalid")
    for cap in job_caps:
        if not isinstance(cap, dict) or set(cap) != AUTHORIZATION_JOB_CAP_KEYS:
            raise BridgeError("authorization_invalid", "authorization_job_cap_schema_invalid")
        _identifier(cap.get("job_id"), field="job_id", code="authorization_invalid")
        _integer(
            cap.get("max_hourly_cents"),
            field="max_hourly_cents",
            low=1,
            high=MAX_HOURLY_CENTS,
            code="authorization_invalid",
        )
        _integer(
            cap.get("duration_hours"),
            field="duration_hours",
            low=1,
            high=MAX_DURATION_HOURS,
            code="authorization_invalid",
        )
        _integer(
            cap.get("max_total_cents"),
            field="max_total_cents",
            low=1,
            high=MAX_BATCH_TOTAL_CENTS,
            code="authorization_invalid",
        )
    return digest, record


def _child_environment() -> dict[str, str]:
    if os.name == "nt":
        names = (
            "PATH",
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "COMSPEC",
            "PATHEXT",
            "USERPROFILE",
            "APPDATA",
            "LOCALAPPDATA",
            "OS",
            "NUMBER_OF_PROCESSORS",
            "PROCESSOR_ARCHITECTURE",
        )
    else:
        names = ("PATH", "LANG", "LC_ALL", "TZ", "TMPDIR", "HOME")
    env = {name: os.environ[name] for name in names if name in os.environ}
    if "PATH" not in env:
        env["PATH"] = os.defpath
    return env


def _run_node(
    node: str,
    scripts_dir: Path,
    script_name: str,
    args: Sequence[str],
    *,
    cwd: Path,
    timeout_seconds: int,
) -> tuple[int, bytes]:
    return _run_node_file(
        node,
        scripts_dir / script_name,
        args,
        cwd=cwd,
        timeout_seconds=timeout_seconds,
    )


def _run_node_file(
    node: str,
    script: Path,
    args: Sequence[str],
    *,
    cwd: Path,
    timeout_seconds: int,
) -> tuple[int, bytes]:
    argv = [node, str(script), *args]
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        process = subprocess.Popen(
            argv,
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            shell=False,
            env=_child_environment(),
            close_fds=True,
            creationflags=creationflags,
        )
    except OSError as exc:
        raise BridgeError("subprocess_failed", exit_code=3) from exc

    buffers = [bytearray(), bytearray()]
    limits = [MAX_CHILD_STDOUT_BYTES, MAX_CHILD_STDERR_BYTES]
    overflow = [False, False]

    def drain(stream: Any, index: int) -> None:
        try:
            while True:
                chunk = stream.read(4096)
                if not chunk:
                    break
                remaining = limits[index] - len(buffers[index])
                if remaining > 0:
                    buffers[index].extend(chunk[:remaining])
                if len(chunk) > remaining:
                    overflow[index] = True
        except (OSError, ValueError):
            return

    import threading

    readers = [
        threading.Thread(target=drain, args=(process.stdout, 0), daemon=True),
        threading.Thread(target=drain, args=(process.stderr, 1), daemon=True),
    ]
    for reader in readers:
        reader.start()

    deadline = time.monotonic() + timeout_seconds

    def stop_child() -> None:
        try:
            process.kill()
        except OSError:
            pass
        try:
            process.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            pass

    try:
        while True:
            try:
                returncode = process.wait(timeout=min(0.05, max(0.0, deadline - time.monotonic())))
                break
            except subprocess.TimeoutExpired:
                if any(overflow):
                    stop_child()
                    raise BridgeError("subprocess_output_too_large", exit_code=3)
                if time.monotonic() >= deadline:
                    stop_child()
                    raise BridgeError("subprocess_timeout", exit_code=3)
    finally:
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        for reader in readers:
            reader.join(timeout=1)
    if any(overflow):
        raise BridgeError("subprocess_output_too_large", exit_code=3)
    return returncode, bytes(buffers[0])


def _init_payload(spec: dict[str, Any], sub_user: bool) -> dict[str, Any]:
    return {
        "operation": "create",
        "regionName": spec["region"],
        "gpuModel": spec["gpu_model"],
        "gpuCount": 1,
        "extraDataDiskGb": 0,
        "maxGpuHourlyCny": spec["max_hourly_cents"] / 100,
        "maxDiskDailyCny": 0,
        "imagePreference": spec["image"],
        "baseImageUuid": spec["base_image_uuid"],
        "sourceInstanceUuid": "",
        "subUser": sub_user,
        "minGpuMemoryGb": 0,
        "minCpuCores": 0,
        "minMemoryGb": 0,
        "machineIds": [],
        "copyDataDisk": True,
        "optimizeSparseFiles": True,
        "pollIntervalMs": 2000,
        "requestTimeoutMs": 15000,
        "createTimeoutMs": 30000,
    }


def _safe_job_dir(batch_dir: Path, job: dict[str, Any]) -> Path:
    candidate = batch_dir / job["job_directory"]
    try:
        resolved = candidate.resolve(strict=True)
        resolved.relative_to(batch_dir.resolve(strict=True))
    except (OSError, ValueError) as exc:
        raise BridgeError("state_invalid", "job_directory_invalid") from exc
    if candidate.is_symlink() or not resolved.is_dir():
        raise BridgeError("state_invalid", "job_directory_invalid")
    return resolved


def _verify_job_config_file(job_dir: Path, spec_job: dict[str, Any], sub_user: bool) -> None:
    path = job_dir / "config.json"
    try:
        raw = _read_bounded_file(path, MAX_STATE_BYTES, code="job_config_mismatch")
        config = _strict_json_bytes(raw, MAX_STATE_BYTES, code="job_config_mismatch")
    except BridgeError as exc:
        if exc.detail == "read_failed":
            raise BridgeError("job_config_mismatch", "config_file_unavailable") from exc
        raise BridgeError("job_config_mismatch", "config_document_invalid") from exc
    if not _config_matches(config, spec_job, sub_user):
        raise BridgeError("job_config_mismatch", "current_job_config_differs_from_approved_spec")


def _verify_job_account(job_dir: Path, sub_user: bool) -> None:
    path = job_dir / "account.json"
    try:
        raw = _read_bounded_file(path, 4096, code="job_account_mismatch")
        account = _strict_json_bytes(raw, 4096, code="job_account_mismatch")
    except BridgeError as exc:
        if exc.detail == "read_failed":
            raise BridgeError("job_account_mismatch", "account_file_unavailable") from exc
        raise BridgeError("job_account_mismatch", "account_document_invalid") from exc
    if not isinstance(account, dict) or set(account) != {"subUser"}:
        raise BridgeError("job_account_mismatch", "account_schema_mismatch")
    if account.get("subUser") is not sub_user:
        raise BridgeError("job_account_mismatch", "account_mode_mismatch")


def _parse_check_output(raw: bytes, spec: dict[str, Any]) -> dict[str, Any]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BridgeError("quote_invalid", "non_utf8_output") from exc
    if "\x00" in text:
        raise BridgeError("quote_invalid", "invalid_output")
    lines: list[str] = []
    for raw_line in text.splitlines():
        if len(raw_line) > 2048:
            raise BridgeError("quote_invalid", "line_too_long")
        match = TIMESTAMP_PREFIX_RE.match(raw_line)
        lines.append(raw_line[match.end() :] if match else raw_line)
    if any("自动租用已启用" in line for line in lines):
        raise BridgeError("quote_invalid", "non_read_only_output")
    readonly_seen = "只读检查：本次不提交租用。" in lines
    if not readonly_seen:
        raise BridgeError("quote_invalid", "read_only_confirmation_missing")

    matches = []
    for line in lines:
        match = QUOTE_LINE_RE.fullmatch(line)
        if match:
            matches.append(match)
    if not matches:
        raise BridgeError("quote_unavailable", "no_matching_offer_observed")
    if len(matches) != 1:
        raise BridgeError("quote_invalid", "ambiguous_offer")
    match = matches[0]
    region_sign, machine_id, price_text, image_text, cuda = match.groups()
    image_text = image_text.strip()
    if not image_text or len(image_text) > 160 or any(ord(c) < 32 or 127 <= ord(c) <= 159 for c in image_text):
        raise BridgeError("quote_invalid", "invalid_image_observation")
    if "数据盘不额外扩容，下单扩容参数为0。" not in lines:
        raise BridgeError("quote_invalid", "zero_expansion_confirmation_missing")
    if not DECIMAL_RE.fullmatch(price_text):
        raise BridgeError("quote_invalid", "invalid_price")
    try:
        price = Decimal(price_text)
    except InvalidOperation as exc:
        raise BridgeError("quote_invalid", "invalid_price") from exc
    if not price.is_finite() or price <= 0:
        raise BridgeError("quote_invalid", "invalid_price")
    price_cents = price * Decimal(100)
    if price_cents > Decimal(spec["max_hourly_cents"]):
        raise BridgeError("hourly_cap_exceeded", "quote_above_job_cap")
    cost_exact = price_cents * Decimal(spec["duration_hours"])
    max_total_cents = spec["max_hourly_cents"] * spec["duration_hours"]
    return {
        "job_id": spec["job_id"],
        "experiment_spec_summary": spec["experiment_spec_summary"],
        "gpu_count": 1,
        "gpu_model": spec["gpu_model"],
        "region": spec["region"],
        "region_sign": region_sign,
        "machine_id": machine_id,
        "image": {
            "preference": spec["image"],
            "base_image_uuid": spec["base_image_uuid"],
            "observed": image_text,
            "cuda": cuda,
        },
        "duration_hours": spec["duration_hours"],
        "max_hourly_cents": spec["max_hourly_cents"],
        "max_hourly_cny": _cents_to_cny(spec["max_hourly_cents"]),
        "hourly_price_cny": price_text,
        "hourly_price_cents_exact": _decimal_plain(price_cents),
        "disk_daily_cny": "0",
        "estimated_cents_exact": _decimal_plain(cost_exact),
        "max_total_cents": max_total_cents,
        "max_total_cny": _cents_to_cny(max_total_cents),
    }


def _decimal_plain(value: Decimal) -> str:
    if value == 0:
        return "0"
    return format(value.normalize(), "f")


def _cents_to_cny(cents: int) -> str:
    return f"{cents // 100}.{cents % 100:02d}"


def _find_state_job(state: dict[str, Any], job_id: str) -> dict[str, Any]:
    for job in state["jobs"]:
        if job["job_id"] == job_id:
            return job
    raise BridgeError("state_invalid", "state_job_missing")


def _init_command(args: argparse.Namespace) -> dict[str, Any]:
    sub_user = args.sub_user is True
    timeout_seconds = _integer(
        args.timeout_seconds,
        field="timeout_seconds",
        low=1,
        high=MAX_TIMEOUT_SECONDS,
        code="cli_invalid",
    )
    request = _read_request(args.request)
    scripts_dir = _scripts_root(args.scripts_dir)
    node = _node_path()
    root = _state_root(args.state_dir, create=True)
    now = _utc_now()
    key = _batch_key(request["team_id"], request["batch_id"])
    batch_dir = _batch_dir(root, key)
    state_path = _state_path(batch_dir)

    with _StateLock(root):
        if state_path.exists():
            state = _load_state(state_path, root)
            if state["spec_digest"] != _sha256_json(request):
                raise BridgeError("batch_identity_conflict", "batch_request_immutable")
            if state["sub_user"] is not sub_user:
                raise BridgeError("batch_identity_conflict", "batch_account_mode_immutable")
        else:
            if batch_dir.exists() and any(batch_dir.iterdir()):
                raise BridgeError("state_invalid", "unmanaged_batch_directory")
            try:
                batch_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            except OSError as exc:
                raise BridgeError("state_io_error", "batch_directory_create_failed", exit_code=3) from exc
            state = _new_state(request, now, sub_user)
            _atomic_write_json(state_path, state)

        if state["status"] in {"starting", "started", "unknown"}:
            raise BridgeError(
                "manual_reconciliation_required",
                "batch_already_submitted",
                next_action="inspect_autodl_console_and_local_job_state_manually",
            )

        for spec in request["jobs"]:
            state_job = _find_state_job(state, spec["job_id"])
            job_parent = batch_dir / "jobs" / state_job["job_key"]
            job_dir = job_parent / "autodl"
            init_path = job_parent / "init-input.json"
            if state_job["initialized"]:
                existing_dir = _safe_job_dir(batch_dir, state_job)
                _verify_job_config_file(existing_dir, spec, state["sub_user"])
                _verify_job_account(existing_dir, state["sub_user"])
                continue
            if job_dir.exists() or job_dir.is_symlink():
                state_job["status"] = "blocked"
                state_job["error_code"] = "unverified_job_directory"
                state["status"] = "initializing"
                state["updated_at"] = _format_utc(_utc_now())
                _atomic_write_json(state_path, state)
                raise BridgeError(
                    "init_unverified",
                    "job_directory_exists_without_verified_state",
                    exit_code=3,
                    next_action="inspect_job_directory_manually",
                )
            try:
                job_parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            except OSError as exc:
                raise BridgeError("state_io_error", "job_directory_create_failed", exit_code=3) from exc
            _atomic_write_json(init_path, _init_payload(spec, state["sub_user"]))

            failure: BridgeError | None = None
            try:
                returncode, _ = _run_node(
                    node,
                    scripts_dir,
                    "job.mjs",
                    ["init", str(job_dir), str(init_path)],
                    cwd=job_parent,
                    timeout_seconds=timeout_seconds,
                )
                if returncode != 0:
                    failure = BridgeError("init_failed", "job_initialization_failed", exit_code=3)
                elif job_dir.is_symlink() or not job_dir.is_dir():
                    failure = BridgeError(
                        "init_unverified",
                        "job_directory_missing_after_init",
                        exit_code=3,
                        next_action="inspect_job_directory_manually",
                    )
                else:
                    _verify_job_config_file(job_dir, spec, state["sub_user"])
                    _verify_job_account(job_dir, state["sub_user"])
            except BridgeError as exc:
                failure = exc

            if failure is not None:
                directory_exists = job_dir.exists() or job_dir.is_symlink()
                state_job["status"] = "blocked" if directory_exists else "new"
                state_job["error_code"] = "init_unverified" if directory_exists else failure.code
                state["status"] = "initializing"
                state["updated_at"] = _format_utc(_utc_now())
                _atomic_write_json(state_path, state)
                if directory_exists and failure.code != "init_unverified":
                    raise BridgeError(
                        "init_unverified",
                        "job_directory_created_despite_failure",
                        exit_code=3,
                        next_action="inspect_job_directory_manually",
                    ) from failure
                raise failure

            state_job["initialized"] = True
            state_job["status"] = "initialized"
            state_job["error_code"] = ""
            state["updated_at"] = _format_utc(_utc_now())
            _atomic_write_json(state_path, state)

        if not all(job["initialized"] for job in state["jobs"]):
            raise BridgeError("init_incomplete", "not_all_jobs_initialized", exit_code=3)
        if state["status"] == "initializing":
            state["status"] = "initialized"
            state["updated_at"] = _format_utc(_utc_now())
            _atomic_write_json(state_path, state)

    return {
        "ok": True,
        "command": "init",
        "status": state["status"],
        "team_id": state["team_id"],
        "batch_id": state["batch_id"],
        "sub_user": state["sub_user"],
        "batch_spec_digest": state["spec_digest"],
        "jobs": [
            {
                "team_id": state["team_id"],
                "batch_id": state["batch_id"],
                "job_id": job["job_id"],
                "initialized": job["initialized"],
                "status": job["status"],
            }
            for job in state["jobs"]
        ],
    }


def _quote_command(args: argparse.Namespace) -> dict[str, Any]:
    timeout_seconds = _integer(
        args.timeout_seconds,
        field="timeout_seconds",
        low=1,
        high=MAX_TIMEOUT_SECONDS,
        code="cli_invalid",
    )
    quote_ttl_seconds = _integer(
        args.quote_ttl_seconds,
        field="quote_ttl_seconds",
        low=1,
        high=MAX_QUOTE_TTL_SECONDS,
        code="cli_invalid",
    )
    scripts_dir = _scripts_root(args.scripts_dir)
    request = _read_request(args.request)
    root = _state_root(args.state_dir, create=False, missing_code="state_not_found")
    node = _node_path()
    now = _utc_now()
    key = _batch_key(request["team_id"], request["batch_id"])
    batch_dir = _batch_dir(root, key)
    state_path = _state_path(batch_dir)
    auth_path = _authorization_path(batch_dir)

    with _StateLock(root):
        if not state_path.exists():
            raise BridgeError("state_not_found")
        state = _load_state(state_path, root)
        if state["spec_digest"] != _sha256_json(request):
            raise BridgeError("batch_identity_conflict", "batch_request_immutable")
        if state["status"] in {"starting", "started", "unknown"}:
            raise BridgeError(
                "manual_reconciliation_required",
                "batch_already_submitted",
                next_action="inspect_autodl_console_and_local_job_state_manually",
            )
        if state["status"] == "initializing" or not all(job["initialized"] for job in state["jobs"]):
            raise BridgeError("init_required", "run_init_before_quote")
        for state_job in state["jobs"]:
            job_dir = _safe_job_dir(batch_dir, state_job)
            spec_job = next(item for item in state["spec"]["jobs"] if item["job_id"] == state_job["job_id"])
            _verify_job_config_file(job_dir, spec_job, state["sub_user"])
            _verify_job_account(job_dir, state["sub_user"])

        if auth_path.exists():
            _, existing_auth = _load_authorization(auth_path)
            if existing_auth["status"] == "consumed":
                raise BridgeError("authorization_consumed", "start_already_attempted")
            if existing_auth["status"] == "active":
                existing_auth["status"] = "superseded"
                existing_auth["invalidated_at"] = _format_utc(now)
                existing_auth["invalidated_reason"] = "new_quote_requested"
                _write_authorization(auth_path, existing_auth)

        timestamp = _format_utc(now)
        state["status"] = "quoting"
        state["latest_quote_digest"] = None
        state["active_authorization_id"] = None
        state["active_authorization_digest"] = None
        state["updated_at"] = timestamp
        for job in state["jobs"]:
            job["status"] = "initialized"
            job["quote_digest"] = None
            job["pid"] = None
            job["mode"] = None
            job["started_at"] = None
            job["error_code"] = ""
        _atomic_write_json(state_path, state)
        batch_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

        quoted_jobs: list[dict[str, Any]] = []
        exact_costs: list[Decimal] = []
        for spec in request["jobs"]:
            state_job = _find_state_job(state, spec["job_id"])
            job_dir = _safe_job_dir(batch_dir, state_job)
            returncode, stdout = _run_node(
                node,
                scripts_dir,
                "grab.mjs",
                ["check", "--job", str(job_dir)],
                cwd=job_dir,
                timeout_seconds=timeout_seconds,
            )
            if returncode != 0:
                raise BridgeError("quote_failed", "read_only_check_failed", exit_code=3)
            quoted = _parse_check_output(stdout, spec)
            quoted_jobs.append(quoted)
            exact_costs.append(Decimal(quoted["estimated_cents_exact"]))

        exact_total = sum(exact_costs, Decimal(0))
        total_cents = int(exact_total.to_integral_value(rounding=ROUND_CEILING))
        max_total_cents = sum(item["max_total_cents"] for item in quoted_jobs)
        quote = {
            "schema_version": SCHEMA_VERSION,
            "team_id": request["team_id"],
            "batch_id": request["batch_id"],
            "batch_spec_digest": state["spec_digest"],
            "sub_user": state["sub_user"],
            "concurrency": len(quoted_jobs),
            "total_cents": total_cents,
            "total_cny": _cents_to_cny(total_cents),
            "estimated_total_cents": total_cents,
            "estimated_total_cny": _cents_to_cny(total_cents),
            "max_total_cents": max_total_cents,
            "max_total_cny": _cents_to_cny(max_total_cents),
            "actual_charge_may_differ_from_estimate": True,
            "quoted_at": timestamp,
            "expires_at": _format_utc(now + timedelta(seconds=quote_ttl_seconds)),
            "jobs": quoted_jobs,
        }
        quote_digest = _sha256_json(quote)
        quote_path = batch_dir / "quotes" / f"{quote_digest}.json"
        _atomic_write_json(
            quote_path,
            {"schema_version": SCHEMA_VERSION, "quote_digest": quote_digest, "quote": quote},
        )
        state["status"] = "quoted"
        state["latest_quote_digest"] = quote_digest
        state["active_authorization_id"] = None
        state["active_authorization_digest"] = None
        state["updated_at"] = _format_utc(_utc_now())
        for job in state["jobs"]:
            job["status"] = "quoted"
            job["quote_digest"] = quote_digest
            job["pid"] = None
            job["mode"] = None
            job["started_at"] = None
            job["error_code"] = ""
        _atomic_write_json(state_path, state)

    result: dict[str, Any] = {"ok": True, "command": "quote", "status": "quoted"}
    result.update(quote)
    result["quote_digest"] = quote_digest
    result["paid_start_available"] = False
    result["purchase_window_bounded"] = True
    return result


def _authorize_command(args: argparse.Namespace) -> dict[str, Any]:
    ttl_seconds = _integer(
        args.ttl_seconds,
        field="ttl_seconds",
        low=1,
        high=MAX_AUTHORIZATION_TTL_SECONDS,
        code="cli_invalid",
    )
    team_id = _identifier(args.team_id, field="team_id", code="cli_invalid")
    batch_id = _identifier(args.batch_id, field="batch_id", code="cli_invalid")
    quote_digest = _digest(args.quote_digest, code="cli_invalid")
    requested_max_total_cents = _integer(
        args.max_total_cents,
        field="max_total_cents",
        low=1,
        high=MAX_BATCH_TOTAL_CENTS,
        code="cli_invalid",
    )
    if not isinstance(args.operator, str) or not OPERATOR_RE.fullmatch(args.operator):
        raise BridgeError("cli_invalid", "invalid_operator")
    if not args.acknowledge_estimate_variance:
        raise BridgeError(
            "pricing_disclosure_not_acknowledged",
            "explicit_estimate_variance_acknowledgement_required",
            exit_code=2,
        )
    root = _state_root(args.state_dir, create=False, missing_code="state_not_found")
    key = _batch_key(team_id, batch_id)
    batch_dir = _batch_dir(root, key)
    state_path = _state_path(batch_dir)
    auth_path = _authorization_path(batch_dir)
    now = _utc_now()

    with _StateLock(root):
        if not state_path.exists():
            raise BridgeError("state_not_found")
        state = _load_state(state_path, root)
        if state["status"] in {"starting", "started", "unknown"}:
            raise BridgeError("manual_reconciliation_required", "batch_already_submitted")
        if state["status"] == "quoting" or not state.get("latest_quote_digest"):
            raise BridgeError("quote_required")
        if state["status"] != "quoted":
            raise BridgeError("authorization_already_exists", "batch_not_ready_for_authorization")
        if state["latest_quote_digest"] != quote_digest:
            raise BridgeError("quote_digest_mismatch", "not_current_batch_quote")
        quote_path = batch_dir / "quotes" / f"{quote_digest}.json"
        if not quote_path.is_file():
            raise BridgeError("quote_digest_mismatch", "quote_missing")
        loaded_digest, quote = _load_quote(quote_path)
        if loaded_digest != quote_digest or quote.get("team_id") != team_id or quote.get("batch_id") != batch_id:
            raise BridgeError("quote_digest_mismatch")
        if quote.get("batch_spec_digest") != state["spec_digest"]:
            raise BridgeError("quote_digest_mismatch", "batch_spec_changed")
        if quote.get("sub_user") is not state["sub_user"]:
            raise BridgeError("quote_digest_mismatch", "quote_account_mismatch")
        if any(
            not job["initialized"] or job["status"] != "quoted" or job["quote_digest"] != quote_digest
            for job in state["jobs"]
        ):
            raise BridgeError("state_invalid", "job_quote_binding_mismatch")
        for state_job in state["jobs"]:
            spec_job = next(item for item in state["spec"]["jobs"] if item["job_id"] == state_job["job_id"])
            job_dir = _safe_job_dir(batch_dir, state_job)
            _verify_job_config_file(job_dir, spec_job, state["sub_user"])
            _verify_job_account(job_dir, state["sub_user"])
        if quote.get("max_total_cents") != requested_max_total_cents:
            raise BridgeError("authorization_limit_mismatch", "batch_max_total_cents_must_match_quote")
        if _is_expired(now, quote.get("expires_at")):
            raise BridgeError("quote_expired")
        expires_at = now + timedelta(seconds=ttl_seconds)
        if expires_at > _parse_utc(quote["expires_at"]):
            raise BridgeError("authorization_ttl_exceeds_quote", "authorization_must_expire_with_quote")

        if auth_path.exists():
            _, existing = _load_authorization(auth_path)
            if existing["status"] == "active":
                raise BridgeError("authorization_already_exists")
            if existing["status"] == "consumed":
                raise BridgeError("authorization_consumed")
            if existing["status"] == "expired" and existing["quote_digest"] == quote_digest:
                raise BridgeError("authorization_already_exists", "expired_authorization_present")

        record = _new_authorization(state, quote_digest, quote, args.operator, _format_utc(expires_at), now)
        envelope = _write_authorization(auth_path, record)
        state["status"] = "authorized"
        state["active_authorization_id"] = record["authorization_id"]
        state["active_authorization_digest"] = envelope["authorization_digest"]
        state["updated_at"] = _format_utc(now)
        _atomic_write_json(state_path, state)

    return {
        "ok": True,
        "command": "authorize",
        "status": "authorized",
        "authorization_id": record["authorization_id"],
        "authorization_digest": envelope["authorization_digest"],
        "team_id": team_id,
        "batch_id": batch_id,
        "sub_user": state["sub_user"],
        "quote_digest": quote_digest,
        "operator": record["operator"],
        "authorized_at": record["authorized_at"],
        "expires_at": record["expires_at"],
        "concurrency": record["concurrency"],
        "total_cents": record["total_cents"],
        "total_cny": _cents_to_cny(record["total_cents"]),
        "max_total_cents": record["max_total_cents"],
        "max_total_cny": _cents_to_cny(record["max_total_cents"]),
        "job_caps": record["job_caps"],
        "estimate_variance_acknowledged": record["estimate_variance_acknowledged"],
        "paid_start_available": True,
        "purchase_window_bounded": True,
    }


def _batch_summary(state: dict[str, Any], quote_digest: str) -> dict[str, Any]:
    return {
        "team_id": state["team_id"],
        "batch_id": state["batch_id"],
        "status": state["status"],
        "quote_digest": quote_digest,
        "requires_manual_reconciliation": state["status"] in {"starting", "unknown"},
        "power_state_known": False,
        "jobs": [
            {
                "job_id": job["job_id"],
                "status": job["status"],
                "pid": job["pid"] if job["status"] == "started" else None,
                "mode": job["mode"] if job["status"] == "started" else None,
            }
            for job in state["jobs"]
        ],
    }


def _paid_start_ready(
    state: dict[str, Any],
    quote_digest: Any,
    quote: dict[str, Any] | None,
    auth: dict[str, Any] | None,
    auth_digest: str | None,
    now: datetime,
) -> bool:
    try:
        if state.get("status") != "authorized":
            return False
        if not isinstance(quote_digest, str) or quote is None or auth is None or auth_digest is None:
            return False
        if auth.get("status") != "active" or _is_expired(now, auth.get("expires_at")):
            return False
        if _is_expired(now, quote.get("expires_at")):
            return False
        if state.get("latest_quote_digest") != quote_digest or auth.get("quote_digest") != quote_digest:
            return False
        if auth.get("authorization_id") != state.get("active_authorization_id"):
            return False
        if auth_digest != state.get("active_authorization_digest"):
            return False
        if quote.get("batch_spec_digest") != state["spec_digest"] or auth.get("batch_spec_digest") != state["spec_digest"]:
            return False
        if quote.get("team_id") != state["team_id"] or quote.get("batch_id") != state["batch_id"]:
            return False
        if quote.get("sub_user") is not state.get("sub_user"):
            return False
        if auth.get("team_id") != state["team_id"] or auth.get("batch_id") != state["batch_id"]:
            return False
        return all(
            job.get("initialized")
            and job.get("status") == "quoted"
            and job.get("quote_digest") == quote_digest
            for job in state.get("jobs", [])
        )
    except (BridgeError, KeyError, TypeError):
        return False


def _expire_authorization(
    state_path: Path,
    state: dict[str, Any],
    auth_path: Path,
    auth: dict[str, Any],
    reason: str,
    now: datetime,
) -> None:
    if auth.get("status") != "active":
        return
    auth["status"] = "expired"
    auth["invalidated_at"] = _format_utc(now)
    auth["invalidated_reason"] = reason
    envelope = _write_authorization(auth_path, auth)
    if state.get("active_authorization_id") == auth.get("authorization_id"):
        state["active_authorization_digest"] = envelope["authorization_digest"]
        state["updated_at"] = _format_utc(now)
        _atomic_write_json(state_path, state)


def _require_once_runtime(scripts_dir: Path) -> Path:
    lib_path = scripts_dir / "lib.mjs"
    try:
        resolved = lib_path.resolve(strict=True)
        resolved.relative_to(scripts_dir)
    except (OSError, ValueError) as exc:
        raise BridgeError("invalid_scripts_dir", "autograb_library_missing") from exc
    if lib_path.is_symlink() or not resolved.is_file():
        raise BridgeError("invalid_scripts_dir", "autograb_library_missing")
    adapter = Path(__file__).resolve().with_name(ADAPTER_FILENAME)
    if not adapter.is_file():
        raise BridgeError("adapter_unavailable", exit_code=3)
    return adapter


def _price_mills(price_text: Any) -> int:
    if not isinstance(price_text, str) or not DECIMAL_RE.fullmatch(price_text):
        raise BridgeError("quote_invalid", "invalid_quote_price")
    try:
        price = Decimal(price_text)
    except InvalidOperation as exc:
        raise BridgeError("quote_invalid", "invalid_quote_price") from exc
    if not price.is_finite() or price <= 0:
        raise BridgeError("quote_invalid", "invalid_quote_price")
    mills = price * Decimal(1000)
    if mills != mills.to_integral_value():
        raise BridgeError("paid_start_price_precision_unsupported", "quote_price_must_have_at_most_three_decimals")
    return int(mills)


def _build_once_plan(
    *,
    state: dict[str, Any],
    quote_digest: str,
    quote_job: Any,
    spec_job: dict[str, Any],
    auth: dict[str, Any],
    authorization_digest: str,
    authorization_expires_epoch_ms: int,
    quote_expires_epoch_ms: int,
    deadline_epoch_ms: int,
    created_at: str,
) -> dict[str, Any]:
    sub_user = state.get("sub_user")
    if not isinstance(sub_user, bool):
        raise BridgeError("state_invalid", "state_account_invalid")
    if not isinstance(quote_job, dict):
        raise BridgeError("quote_invalid", "quote_job_missing")
    machine_id = quote_job.get("machine_id")
    region_sign = quote_job.get("region_sign")
    image = quote_job.get("image")
    if not isinstance(machine_id, str) or not SAFE_TOKEN_RE.fullmatch(machine_id):
        raise BridgeError("quote_invalid", "invalid_machine_id")
    if not isinstance(region_sign, str) or not SAFE_TOKEN_RE.fullmatch(region_sign):
        raise BridgeError("quote_invalid", "invalid_region_sign")
    if not isinstance(image, dict) or image.get("preference") != spec_job["image"] or image.get("base_image_uuid") != spec_job["base_image_uuid"]:
        raise BridgeError("quote_invalid", "quote_image_binding_mismatch")
    observed_image = image.get("observed")
    if (
        not isinstance(observed_image, str)
        or not observed_image
        or len(observed_image) > 160
        or any(ord(char) < 32 or 127 <= ord(char) <= 159 for char in observed_image)
    ):
        raise BridgeError("quote_invalid", "invalid_observed_image")
    base_image_uuid = spec_job["base_image_uuid"]
    if not isinstance(base_image_uuid, str) or not base_image_uuid or not SAFE_TOKEN_RE.fullmatch(base_image_uuid):
        raise BridgeError("paid_start_requires_base_image_uuid", "explicit_base_image_uuid_required")
    price_mills = _price_mills(quote_job.get("hourly_price_cny"))
    max_hourly_cents = spec_job["max_hourly_cents"]
    if quote_job.get("max_hourly_cents") != max_hourly_cents or quote_job.get("duration_hours") != spec_job["duration_hours"]:
        raise BridgeError("quote_invalid", "quote_job_cap_mismatch")
    if price_mills > max_hourly_cents * 10:
        raise BridgeError("hourly_cap_exceeded", "quote_above_job_cap")
    max_total_cents = max_hourly_cents * spec_job["duration_hours"]
    if quote_job.get("max_total_cents") != max_total_cents:
        raise BridgeError("quote_invalid", "quote_job_max_total_mismatch")
    plan = {
        "schema_version": SCHEMA_VERSION,
        "team_id": state["team_id"],
        "batch_id": state["batch_id"],
        "job_id": spec_job["job_id"],
        "authorization_id": auth["authorization_id"],
        "authorization_digest": authorization_digest,
        "quote_digest": quote_digest,
        "machine_id": machine_id,
        "region": spec_job["region"],
        "region_sign": region_sign,
        "gpu_model": spec_job["gpu_model"],
        "image_preference": spec_job["image"],
        "base_image_uuid": base_image_uuid,
        "observed_image": observed_image,
        "observed_price_cny": _decimal_plain(Decimal(price_mills) / Decimal(1000)),
        "observed_price_mills": price_mills,
        "max_hourly_cents": max_hourly_cents,
        "duration_hours": spec_job["duration_hours"],
        "max_total_cents": max_total_cents,
        "authorization_expires_epoch_ms": authorization_expires_epoch_ms,
        "quote_expires_epoch_ms": quote_expires_epoch_ms,
        "deadline_epoch_ms": deadline_epoch_ms,
        "created_at": created_at,
    }
    if sub_user:
        plan["sub_user"] = True
    return plan


def _adapter_failure_result(plan: dict[str, Any], error_code: str, *, paid_submission_attempted: bool | None = None) -> dict[str, Any]:
    safe_code = error_code if ADAPTER_ERROR_RE.fullmatch(error_code) else "adapter_failed"
    return {
        "job_id": plan["job_id"],
        "outcome": "unknown",
        "order_state": None,
        "instance_uuid": None,
        "machine_id": plan["machine_id"],
        "region": plan["region"],
        "image_uuid": plan["base_image_uuid"],
        "paid_submission_attempted": paid_submission_attempted,
        "requires_manual_reconciliation": True,
        "error_code": safe_code,
    }


def _parse_adapter_result(raw: bytes, plan: dict[str, Any]) -> dict[str, Any]:
    doc = _strict_json_bytes(raw, MAX_CHILD_STDOUT_BYTES, code="adapter_result_invalid")
    if not isinstance(doc, dict) or set(doc) != ADAPTER_RESULT_KEYS or doc.get("schema_version") != SCHEMA_VERSION:
        raise BridgeError("adapter_result_invalid")
    for field in ("ok", "paid_submission_attempted", "requires_manual_reconciliation"):
        if not isinstance(doc.get(field), bool):
            raise BridgeError("adapter_result_invalid")
    if doc.get("job_id") != plan["job_id"] or doc.get("machine_id") != plan["machine_id"] or doc.get("region") != plan["region"]:
        raise BridgeError("adapter_result_invalid")
    if doc.get("image_uuid") != plan["base_image_uuid"]:
        raise BridgeError("adapter_result_invalid")
    outcome = doc.get("outcome")
    if outcome not in ADAPTER_OUTCOMES:
        raise BridgeError("adapter_result_invalid")
    order_state = doc.get("order_state")
    if order_state not in (None, "pending", "accepted", "confirmed", "rejected-stock"):
        raise BridgeError("adapter_result_invalid")
    instance_uuid = doc.get("instance_uuid")
    if instance_uuid is not None and (not isinstance(instance_uuid, str) or not INSTANCE_UUID_RE.fullmatch(instance_uuid)):
        raise BridgeError("adapter_result_invalid")
    error_code = doc.get("error_code")
    if not isinstance(error_code, str) or len(error_code) > 64 or (error_code and not ADAPTER_ERROR_RE.fullmatch(error_code)):
        raise BridgeError("adapter_result_invalid")
    if outcome == "completed":
        if not doc["ok"] or order_state not in {"accepted", "confirmed"} or instance_uuid is None or not doc["paid_submission_attempted"] or doc["requires_manual_reconciliation"] or error_code:
            raise BridgeError("adapter_result_invalid")
    elif outcome == "pending":
        if doc["ok"] or order_state != "pending" or instance_uuid is not None or not doc["paid_submission_attempted"] or not doc["requires_manual_reconciliation"] or not error_code:
            raise BridgeError("adapter_result_invalid")
    elif outcome == "rejected_stock":
        if doc["ok"] or order_state != "rejected-stock" or instance_uuid is not None or not doc["paid_submission_attempted"] or not error_code:
            raise BridgeError("adapter_result_invalid")
    elif outcome == "unknown":
        if doc["ok"] or not doc["requires_manual_reconciliation"] or not error_code:
            raise BridgeError("adapter_result_invalid")
    else:
        if doc["ok"] or doc["paid_submission_attempted"] or doc["requires_manual_reconciliation"] or order_state is not None or instance_uuid is not None or not error_code:
            raise BridgeError("adapter_result_invalid")
    return {
        "job_id": doc["job_id"],
        "outcome": outcome,
        "order_state": order_state,
        "instance_uuid": instance_uuid,
        "machine_id": doc["machine_id"],
        "region": doc["region"],
        "image_uuid": doc["image_uuid"],
        "paid_submission_attempted": doc["paid_submission_attempted"],
        "requires_manual_reconciliation": doc["requires_manual_reconciliation"],
        "error_code": error_code,
    }


def _run_once_adapter(
    node: str,
    adapter: Path,
    scripts_dir: Path,
    job_dir: Path,
    plan_path: Path,
    plan_digest: str,
    plan: dict[str, Any],
    timeout_seconds: int,
) -> dict[str, Any]:
    args = [
        "--scripts-dir",
        str(scripts_dir),
        "--job-dir",
        str(job_dir),
        "--plan",
        str(plan_path),
        "--plan-digest",
        plan_digest,
    ]
    try:
        returncode, stdout = _run_node_file(
            node,
            adapter,
            args,
            cwd=job_dir,
            timeout_seconds=timeout_seconds,
        )
    except BridgeError as exc:
        code = "adapter_timeout" if exc.code == "subprocess_timeout" else exc.code
        return _adapter_failure_result(plan, code)
    if returncode not in {0, 3}:
        return _adapter_failure_result(plan, "adapter_failed")
    try:
        result = _parse_adapter_result(stdout, plan)
    except BridgeError:
        return _adapter_failure_result(plan, "adapter_result_invalid")
    if (returncode == 0) != (result["outcome"] == "completed"):
        return _adapter_failure_result(plan, "adapter_result_invalid")
    return result


def _prepare_paid_attempt(
    *,
    state: dict[str, Any],
    quote: dict[str, Any],
    quote_digest: str,
    auth: dict[str, Any],
    auth_path: Path,
    state_path: Path,
    batch_dir: Path,
    preflight_jobs: list[tuple[dict[str, Any], dict[str, Any], Path]],
    timeout_seconds: int,
    now_dt: datetime,
) -> tuple[list[dict[str, Any]], str, int]:
    if _is_expired(now_dt, quote.get("expires_at")) or _is_expired(now_dt, auth.get("expires_at")):
        raise BridgeError("quote_or_authorization_expired", "reauthorization_required", exit_code=3)
    if quote.get("sub_user") is not state.get("sub_user"):
        raise BridgeError("quote_digest_mismatch", "quote_account_mismatch")
    now_ms = int(time.time() * 1000)
    authorization_expires_ms = int(_parse_utc(auth["expires_at"]).timestamp() * 1000)
    quote_expires_ms = int(_parse_utc(quote["expires_at"]).timestamp() * 1000)
    deadline_ms = min(
        now_ms + timeout_seconds * 1000 - ADAPTER_SAFETY_MARGIN_MS,
        authorization_expires_ms,
        quote_expires_ms,
    )
    if deadline_ms - now_ms < MIN_EXECUTION_WINDOW_MS:
        raise BridgeError(
            "execution_window_too_short",
            "insufficient_time_before_authorization_or_quote_expiry",
            exit_code=3,
        )

    timestamp = _format_utc(now_dt)
    auth["status"] = "consumed"
    auth["consumed_at"] = timestamp
    auth_envelope = _authorization_envelope(auth)
    state["status"] = "starting"
    state["active_authorization_digest"] = auth_envelope["authorization_digest"]
    state["updated_at"] = timestamp
    for job in state["jobs"]:
        job["status"] = "starting"
        job["mode"] = "buy"
        job["pid"] = None
        job["started_at"] = timestamp
        job["error_code"] = ""

    attempts_dir = batch_dir / "attempts"
    if attempts_dir.is_symlink():
        raise BridgeError("state_invalid", "attempt_directory_invalid")
    try:
        attempts_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        attempts_resolved = attempts_dir.resolve(strict=True)
        attempts_resolved.relative_to(batch_dir.resolve(strict=True))
    except (OSError, ValueError) as exc:
        raise BridgeError("state_invalid", "attempt_directory_invalid") from exc
    if not attempts_resolved.is_dir():
        raise BridgeError("state_invalid", "attempt_directory_invalid")

    quote_jobs: dict[str, dict[str, Any]] = {}
    for item in quote.get("jobs", []):
        if isinstance(item, dict) and isinstance(item.get("job_id"), str):
            if item["job_id"] in quote_jobs:
                raise BridgeError("quote_invalid", "duplicate_quote_job")
            quote_jobs[item["job_id"]] = item
    if list(quote_jobs) != [state_job["job_id"] for state_job, _, _ in preflight_jobs]:
        raise BridgeError("quote_invalid", "quote_job_set_mismatch")

    tasks: list[dict[str, Any]] = []
    for state_job, spec_job, job_dir in preflight_jobs:
        plan = _build_once_plan(
            state=state,
            quote_digest=quote_digest,
            quote_job=quote_jobs[state_job["job_id"]],
            spec_job=spec_job,
            auth=auth,
            authorization_digest=auth_envelope["authorization_digest"],
            authorization_expires_epoch_ms=authorization_expires_ms,
            quote_expires_epoch_ms=quote_expires_ms,
            deadline_epoch_ms=deadline_ms,
            created_at=timestamp,
        )
        plan_path = attempts_dir / f"{state_job['job_key']}.json"
        raw = _atomic_write_json(plan_path, plan)
        tasks.append(
            {
                "job_id": state_job["job_id"],
                "job_dir": job_dir,
                "plan_path": plan_path,
                "plan_digest": hashlib.sha256(raw).hexdigest(),
                "plan": plan,
            }
        )

    # Both durable latches are written before any adapter can start. State first,
    # then the consumed authorization. A crash between the two leaves `starting`
    # persisted and any later start fail-closed for manual reconciliation.
    _atomic_write_json(state_path, state)
    _atomic_write_json(auth_path, auth_envelope)
    return tasks, timestamp, deadline_ms


def _run_paid_attempts(
    *,
    node: str,
    adapter: Path,
    scripts_dir: Path,
    root: Path,
    state_path: Path,
    quote_digest: str,
    auth: dict[str, Any],
    tasks: list[dict[str, Any]],
    timestamp: str,
    deadline_ms: int,
) -> dict[str, Any]:
    remaining_ms = max(0, deadline_ms - int(time.time() * 1000))
    wait_seconds = max(1, math.ceil(remaining_ms / 1000) + 2)

    def run_one(task: dict[str, Any]) -> dict[str, Any]:
        return _run_once_adapter(
            node,
            adapter,
            scripts_dir,
            task["job_dir"],
            task["plan_path"],
            task["plan_digest"],
            task["plan"],
            wait_seconds,
        )

    if len(tasks) == 1:
        results = [run_one(tasks[0])]
    else:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(len(tasks), MAX_JOBS)) as pool:
            results = list(pool.map(run_one, tasks))
    by_id = {item["job_id"]: item for item in results}

    with _StateLock(root):
        state = _load_state(state_path, root)
        if state["status"] != "starting":
            raise BridgeError(
                "manual_reconciliation_required",
                "attempt_state_changed",
                exit_code=3,
                next_action="inspect_autodl_console_and_local_job_state_manually",
            )
        expected_ids = {job["job_id"] for job in state["jobs"]}
        if set(by_id) != expected_ids or len(results) != len(tasks):
            raise BridgeError("state_invalid", "attempt_result_set_mismatch")
        for job in state["jobs"]:
            result = by_id[job["job_id"]]
            job["mode"] = "buy"
            job["pid"] = None
            job["started_at"] = timestamp
            if result["outcome"] == "completed":
                job["status"] = "started"
                job["error_code"] = ""
            elif result["outcome"] == "pending":
                job["status"] = "unknown"
                job["error_code"] = "paid_submission_pending"
            elif result["outcome"] == "unknown":
                job["status"] = "unknown"
                job["error_code"] = result["error_code"] or "paid_submission_uncertain"
            else:
                job["status"] = "blocked"
                job["error_code"] = result["error_code"] or result["outcome"]
        all_completed = all(result["outcome"] == "completed" for result in results)
        state["status"] = "started" if all_completed else "unknown"
        state["updated_at"] = _format_utc(_utc_now())
        _atomic_write_json(state_path, state)

    ordered_results: list[dict[str, Any]] = []
    for task in tasks:
        item = dict(by_id[task["job_id"]])
        item["duration_hours"] = task["plan"]["duration_hours"]
        item["duration_is_estimate"] = True
        item["automatic_shutdown"] = False
        ordered_results.append(item)
    if any(item["paid_submission_attempted"] is None for item in ordered_results):
        paid_attempted: bool | None = None
    else:
        paid_attempted = any(item["paid_submission_attempted"] for item in ordered_results)

    common = {
        "team_id": state["team_id"],
        "batch_id": state["batch_id"],
        "sub_user": state["sub_user"],
        "quote_digest": quote_digest,
        "authorization_id": auth["authorization_id"],
        "paid_start_available": False,
        "purchase_window_bounded": True,
        "max_polls": 1,
        "paid_submission_attempted": paid_attempted,
        "power_state_known": False,
        "automatic_shutdown": False,
        "duration_is_estimate": True,
        "jobs": ordered_results,
    }
    if all_completed:
        return {
            "ok": True,
            "command": "start",
            "status": "started",
            "requires_manual_reconciliation": False,
            **common,
        }
    raise BridgeError(
        "manual_reconciliation_required",
        "one_or_more_jobs_not_completed",
        exit_code=3,
        next_action="inspect_autodl_console_and_local_job_state_manually",
        extra={
            "requires_manual_reconciliation": True,
            "batch": _batch_summary(state, quote_digest),
            **common,
        },
    )


def _start_command(args: argparse.Namespace) -> dict[str, Any]:
    timeout_seconds = _integer(
        args.timeout_seconds,
        field="timeout_seconds",
        low=1,
        high=MAX_TIMEOUT_SECONDS,
        code="cli_invalid",
    )
    team_id = _identifier(args.team_id, field="team_id", code="cli_invalid")
    batch_id = _identifier(args.batch_id, field="batch_id", code="cli_invalid")
    quote_digest = _digest(args.quote_digest, code="cli_invalid")
    scripts_dir = _scripts_root(args.scripts_dir)
    node = _node_path()
    root = _state_root(args.state_dir, create=False, missing_code="state_not_found")
    key = _batch_key(team_id, batch_id)
    batch_dir = _batch_dir(root, key)
    state_path = _state_path(batch_dir)
    auth_path = _authorization_path(batch_dir)
    now = _utc_now()

    with _StateLock(root):
        if not state_path.exists():
            raise BridgeError("state_not_found")
        state = _load_state(state_path, root)
        if state["status"] == "started":
            raise BridgeError("start_duplicate_rejected", "start_already_completed")
        if state["status"] in {"starting", "unknown"}:
            raise BridgeError(
                "manual_reconciliation_required",
                "start_already_attempted",
                next_action="inspect_autodl_console_and_local_job_state_manually",
            )
        if state["status"] != "authorized" or not state.get("active_authorization_id"):
            raise BridgeError("approval_required", "manual_batch_authorization_missing")
        if state["latest_quote_digest"] != quote_digest:
            raise BridgeError("quote_digest_mismatch", "approval_bound_to_another_quote")
        quote_path = batch_dir / "quotes" / f"{quote_digest}.json"
        if not quote_path.is_file():
            raise BridgeError("quote_digest_mismatch", "quote_missing")
        loaded_digest, quote = _load_quote(quote_path)
        if loaded_digest != quote_digest:
            raise BridgeError("quote_digest_mismatch")
        if quote.get("team_id") != team_id or quote.get("batch_id") != batch_id:
            raise BridgeError("quote_digest_mismatch")
        if quote.get("batch_spec_digest") != state["spec_digest"]:
            raise BridgeError("quote_digest_mismatch", "batch_spec_changed")
        if quote.get("sub_user") is not state["sub_user"]:
            raise BridgeError("quote_digest_mismatch", "quote_account_mismatch")
        if not auth_path.exists():
            raise BridgeError("approval_required", "authorization_file_missing")
        auth_digest, auth = _load_authorization(auth_path)
        if auth.get("team_id") != team_id or auth.get("batch_id") != batch_id:
            raise BridgeError("authorization_invalid", "authorization_identity_mismatch")
        if auth.get("quote_digest") != quote_digest or auth.get("batch_spec_digest") != state["spec_digest"]:
            raise BridgeError("quote_digest_mismatch", "authorization_bound_to_another_quote")
        if (
            auth.get("authorization_id") != state["active_authorization_id"]
            or auth_digest != state["active_authorization_digest"]
        ):
            raise BridgeError("authorization_state_inconsistent")
        if auth.get("status") == "consumed":
            raise BridgeError("authorization_consumed", "start_already_attempted")
        if auth.get("status") != "active":
            raise BridgeError("approval_required", "authorization_not_active")
        if auth.get("concurrency") != quote.get("concurrency") or auth.get("total_cents") != quote.get("total_cents"):
            raise BridgeError("authorization_invalid", "authorization_quote_binding_mismatch")
        if auth.get("max_total_cents") != quote.get("max_total_cents"):
            raise BridgeError("authorization_invalid", "authorization_max_total_binding_mismatch")
        try:
            expected_job_caps = _quote_job_caps(quote)
        except (KeyError, TypeError) as exc:
            raise BridgeError("quote_invalid", "quote_jobs_invalid") from exc
        if auth.get("job_caps") != expected_job_caps:
            raise BridgeError("authorization_invalid", "authorization_job_caps_binding_mismatch")
        if auth.get("job_ids") != [item.get("job_id") for item in quote.get("jobs", [])]:
            raise BridgeError("authorization_invalid", "authorization_job_binding_mismatch")
        if _is_expired(now, quote.get("expires_at")):
            _expire_authorization(state_path, state, auth_path, auth, "quote_expired", now)
            raise BridgeError("quote_expired")
        if _is_expired(now, auth.get("expires_at")):
            _expire_authorization(state_path, state, auth_path, auth, "authorization_expired", now)
            raise BridgeError("authorization_expired")

        preflight_jobs: list[tuple[dict[str, Any], dict[str, Any], Path]] = []
        for state_job in state["jobs"]:
            if not state_job["initialized"] or state_job["status"] != "quoted" or state_job["quote_digest"] != quote_digest:
                raise BridgeError("state_invalid", "job_quote_binding_mismatch")
            spec_job = next(item for item in state["spec"]["jobs"] if item["job_id"] == state_job["job_id"])
            preflight_jobs.append((state_job, spec_job, _safe_job_dir(batch_dir, state_job)))

        for state_job, spec_job, job_dir in preflight_jobs:
            before_checks = _utc_now()
            if _is_expired(before_checks, quote.get("expires_at")):
                _expire_authorization(state_path, state, auth_path, auth, "quote_expired", before_checks)
                raise BridgeError("quote_expired")
            if _is_expired(before_checks, auth.get("expires_at")):
                _expire_authorization(state_path, state, auth_path, auth, "authorization_expired", before_checks)
                raise BridgeError("authorization_expired")
            try:
                returncode, stdout = _run_node(
                    node,
                    scripts_dir,
                    "job.mjs",
                    ["status", str(job_dir)],
                    cwd=job_dir,
                    timeout_seconds=timeout_seconds,
                )
            except BridgeError as exc:
                raise BridgeError(
                    "job_preflight_failed",
                    exc.code,
                    exit_code=3,
                    extra={"job_id": state_job["job_id"]},
                ) from exc
            if returncode != 0:
                raise BridgeError(
                    "job_preflight_failed",
                    "status_command_failed",
                    exit_code=3,
                    extra={"job_id": state_job["job_id"]},
                )
            checked = _validate_status_document(stdout, spec_job, state["sub_user"])
            if checked["verification"] == "config_mismatch":
                raise BridgeError(
                    "job_config_mismatch",
                    "current_job_config_differs_from_approved_spec",
                    exit_code=3,
                    extra={"job_id": state_job["job_id"]},
                )
            if checked["verification"] != "verified":
                if checked["error_code"] == "manual_reconciliation_required":
                    raise BridgeError(
                        "manual_reconciliation_required",
                        "job_state_unknown_or_pending",
                        exit_code=3,
                        next_action="inspect_autodl_console_and_local_job_state_manually",
                        extra={"job_id": state_job["job_id"]},
                    )
                raise BridgeError(
                    "job_preflight_failed",
                    checked["error_code"] or "status_unverified",
                    exit_code=3,
                    extra={"job_id": state_job["job_id"]},
                )
            try:
                _verify_job_config_file(job_dir, spec_job, state["sub_user"])
                _verify_job_account(job_dir, state["sub_user"])
            except BridgeError as exc:
                raise BridgeError(
                    exc.code,
                    exc.detail,
                    exit_code=3,
                    extra={"job_id": state_job["job_id"]},
                ) from exc
            if checked["job_state"] != "none":
                raise BridgeError(
                    "manual_reconciliation_required",
                    "existing_order_state",
                    exit_code=3,
                    next_action="inspect_autodl_console_and_local_job_state_manually",
                    extra={"job_id": state_job["job_id"], "job_state": checked["job_state"]},
                )
            after_checks = _utc_now()
            if _is_expired(after_checks, quote.get("expires_at")):
                _expire_authorization(state_path, state, auth_path, auth, "quote_expired", after_checks)
                raise BridgeError("quote_expired")
            if _is_expired(after_checks, auth.get("expires_at")):
                _expire_authorization(state_path, state, auth_path, auth, "authorization_expired", after_checks)
                raise BridgeError("authorization_expired")

        if not getattr(args, "execute_approved", False):
            summary = _batch_summary(state, quote_digest)
            raise BridgeError(
                "paid_start_blocked",
                "purchase_window_unbounded",
                exit_code=3,
                next_action="do_not_start_until_autograb_supports_a_bounded_purchase_window",
                extra={
                    "authorization_id": auth["authorization_id"],
                    "paid_submission_attempted": False,
                    "purchase_window_bounded": False,
                    "verified_job_ids": [item[0]["job_id"] for item in preflight_jobs],
                    "batch": summary,
                },
            )

        launch_now = _utc_now()
        if _is_expired(launch_now, quote.get("expires_at")):
            _expire_authorization(state_path, state, auth_path, auth, "quote_expired", launch_now)
            raise BridgeError("quote_expired")
        if _is_expired(launch_now, auth.get("expires_at")):
            _expire_authorization(state_path, state, auth_path, auth, "authorization_expired", launch_now)
            raise BridgeError("authorization_expired")
        adapter = _require_once_runtime(scripts_dir)
        tasks, timestamp, deadline_ms = _prepare_paid_attempt(
            state=state,
            quote=quote,
            quote_digest=quote_digest,
            auth=auth,
            auth_path=auth_path,
            state_path=state_path,
            batch_dir=batch_dir,
            preflight_jobs=preflight_jobs,
            timeout_seconds=timeout_seconds,
            now_dt=launch_now,
        )

    return _run_paid_attempts(
        node=node,
        adapter=adapter,
        scripts_dir=scripts_dir,
        root=root,
        state_path=state_path,
        quote_digest=quote_digest,
        auth=auth,
        tasks=tasks,
        timestamp=timestamp,
        deadline_ms=deadline_ms,
    )


def _decimal_number(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _config_matches(config: Any, spec_job: dict[str, Any], sub_user: bool) -> bool:
    if not isinstance(config, dict):
        return False
    expected_keys = {
        "operation": "create",
        "sourceInstanceUuid": "",
        "copyDataDisk": True,
        "optimizeSparseFiles": True,
        "regionName": spec_job["region"],
        "gpuModel": spec_job["gpu_model"],
        "gpuCount": 1,
        "extraDataDiskGb": 0,
        "minGpuMemoryGb": 0,
        "minCpuCores": 0,
        "minMemoryGb": 0,
        "pollIntervalMs": 2000,
        "requestTimeoutMs": 15000,
        "createTimeoutMs": 30000,
        "imagePreference": spec_job["image"],
        "baseImageUuid": spec_job["base_image_uuid"],
        "subUser": sub_user,
    }
    if set(config) != set(expected_keys) | {"maxGpuHourlyCny", "maxDiskDailyCny", "machineIds"}:
        return False
    for key, value in expected_keys.items():
        if isinstance(value, bool):
            if config.get(key) is not value:
                return False
        elif isinstance(value, int):
            actual = config.get(key)
            if isinstance(actual, bool) or not isinstance(actual, int) or actual != value:
                return False
        elif config.get(key) != value:
            return False
    if not isinstance(config.get("machineIds"), list) or config.get("machineIds") != []:
        return False
    cap = _decimal_number(config.get("maxGpuHourlyCny"))
    disk = _decimal_number(config.get("maxDiskDailyCny"))
    if cap != Decimal(spec_job["max_hourly_cents"]) / Decimal(100) or disk != Decimal(0):
        return False
    return True


def _safe_instance_uuid(value: Any) -> str | None:
    if isinstance(value, str) and INSTANCE_UUID_RE.fullmatch(value):
        return value
    return None


def _safe_token_field(value: Any, limit: int = 64) -> str | None:
    if isinstance(value, str) and len(value) <= limit and SAFE_TOKEN_RE.fullmatch(value):
        return value
    return None


def _validate_status_document(raw: bytes, spec_job: dict[str, Any], sub_user: bool) -> dict[str, Any]:
    try:
        doc = _strict_json_bytes(raw, MAX_CHILD_STDOUT_BYTES, code="status_invalid")
    except BridgeError:
        return {
            "verification": "unavailable",
            "job_state": "unknown",
            "instance_uuid": None,
            "machine_id": None,
            "region": None,
            "image_uuid": None,
            "requires_manual_reconciliation": True,
            "error_code": "status_invalid",
        }
    if not isinstance(doc, dict) or set(doc) != {"config", "state"}:
        return {
            "verification": "unavailable",
            "job_state": "unknown",
            "instance_uuid": None,
            "machine_id": None,
            "region": None,
            "image_uuid": None,
            "requires_manual_reconciliation": True,
            "error_code": "status_invalid",
        }
    if not _config_matches(doc.get("config"), spec_job, sub_user):
        return {
            "verification": "config_mismatch",
            "job_state": "unknown",
            "instance_uuid": None,
            "machine_id": None,
            "region": None,
            "image_uuid": None,
            "requires_manual_reconciliation": True,
            "error_code": "job_config_mismatch",
        }
    state = doc.get("state")
    if state is None:
        return {
            "verification": "verified",
            "job_state": "none",
            "instance_uuid": None,
            "machine_id": None,
            "region": None,
            "image_uuid": None,
            "requires_manual_reconciliation": False,
            "error_code": "",
        }
    if not isinstance(state, dict):
        return {
            "verification": "unavailable",
            "job_state": "unknown",
            "instance_uuid": None,
            "machine_id": None,
            "region": None,
            "image_uuid": None,
            "requires_manual_reconciliation": True,
            "error_code": "status_invalid",
        }
    extra_disk = state.get("extraDataDiskGb")
    source_uuid = state.get("sourceInstanceUuid")
    copy_data_disk = state.get("copyDataDisk")
    if (
        state.get("operation") not in (None, "create")
        or (extra_disk is not None and (isinstance(extra_disk, bool) or not isinstance(extra_disk, (int, float)) or extra_disk != 0))
        or source_uuid not in (None, "")
        or (copy_data_disk is not None and copy_data_disk is not False)
    ):
        return {
            "verification": "config_mismatch",
            "job_state": "unknown",
            "instance_uuid": None,
            "machine_id": None,
            "region": None,
            "image_uuid": None,
            "requires_manual_reconciliation": True,
            "error_code": "job_state_binding_mismatch",
        }
    allowed = {"pending", "accepted", "rejected-stock", "confirmed"}
    raw_status = state.get("status")
    job_state = raw_status if raw_status in allowed else "unknown"
    instance_uuid = _safe_instance_uuid(state.get("instanceUuid")) if job_state in {"accepted", "confirmed"} else None
    if job_state in {"accepted", "confirmed"} and instance_uuid is None:
        job_state = "unknown"
    manual = job_state in {"pending", "unknown"}
    return {
        "verification": "verified" if job_state != "unknown" else "unavailable",
        "job_state": job_state,
        "instance_uuid": instance_uuid,
        "machine_id": _safe_token_field(state.get("machineId")),
        "region": _safe_token_field(state.get("region")),
        "image_uuid": _safe_token_field(state.get("imageUuid"), 128),
        "requires_manual_reconciliation": manual,
        "error_code": "" if not manual else "manual_reconciliation_required",
    }


def _status_command(args: argparse.Namespace) -> dict[str, Any]:
    timeout_seconds = _integer(
        args.timeout_seconds,
        field="timeout_seconds",
        low=1,
        high=MAX_TIMEOUT_SECONDS,
        code="cli_invalid",
    )
    team_id = _identifier(args.team_id, field="team_id", code="cli_invalid")
    batch_id = _identifier(args.batch_id, field="batch_id", code="cli_invalid")
    scripts_dir = _scripts_root(args.scripts_dir)
    root = _state_root(args.state_dir, create=False, missing_code="state_not_found")
    key = _batch_key(team_id, batch_id)
    batch_dir = _batch_dir(root, key)
    state_path = _state_path(batch_dir)
    auth_path = _authorization_path(batch_dir)
    now = _utc_now()

    with _StateLock(root):
        if not state_path.exists():
            raise BridgeError("state_not_found")
        state = _load_state(state_path, root)
        auth_summary: dict[str, Any] | None = None
        auth_record: dict[str, Any] | None = None
        auth_digest: str | None = None
        if auth_path.exists():
            auth_digest, auth_record = _load_authorization(auth_path)
            auth_status = auth_record["status"]
            if auth_status == "active" and _is_expired(now, auth_record["expires_at"]):
                auth_status = "expired"
            auth_summary = {
                "authorization_id": auth_record["authorization_id"],
                "status": auth_status,
                "expires_at": auth_record["expires_at"],
            }
        quote_digest = state.get("latest_quote_digest")
        quote: dict[str, Any] | None = None
        if isinstance(quote_digest, str) and DIGEST_RE.fullmatch(quote_digest):
            quote_path = batch_dir / "quotes" / f"{quote_digest}.json"
            if quote_path.is_file():
                try:
                    loaded_digest, candidate_quote = _load_quote(quote_path)
                    if loaded_digest == quote_digest and candidate_quote.get("sub_user") is state["sub_user"]:
                        quote = candidate_quote
                except BridgeError:
                    quote = None
        snapshot_jobs = []
        for state_job in state["jobs"]:
            spec_job = next(item for item in state["spec"]["jobs"] if item["job_id"] == state_job["job_id"])
            job_dir: Path | None = None
            if state_job["initialized"]:
                try:
                    job_dir = _safe_job_dir(batch_dir, state_job)
                except BridgeError:
                    job_dir = None
            snapshot_jobs.append((dict(state_job), dict(spec_job), job_dir))

    node = _node_path()
    output_jobs: list[dict[str, Any]] = []
    for state_job, spec_job, job_dir in snapshot_jobs:
        base = {
            "team_id": state["team_id"],
            "batch_id": state["batch_id"],
            "job_id": state_job["job_id"],
            "bridge_status": state_job["status"],
            "monitor_pid": state_job["pid"],
            "power_state_known": False,
        }
        if job_dir is None:
            uninitialized = not state_job["initialized"]
            base.update(
                {
                    "verification": "verified" if uninitialized else "unavailable",
                    "job_state": "uninitialized" if uninitialized else "unknown",
                    "instance_uuid": None,
                    "machine_id": None,
                    "region": None,
                    "image_uuid": None,
                    "requires_manual_reconciliation": (not uninitialized) or state_job["status"] in {"starting", "unknown", "blocked"},
                    "error_code": "" if uninitialized else "job_directory_unavailable",
                }
            )
            output_jobs.append(base)
            continue
        try:
            returncode, stdout = _run_node(
                node,
                scripts_dir,
                "job.mjs",
                ["status", str(job_dir)],
                cwd=job_dir,
                timeout_seconds=timeout_seconds,
            )
            if returncode != 0:
                raise BridgeError("status_failed", exit_code=3)
            verified = _validate_status_document(stdout, spec_job, state["sub_user"])
            if verified["verification"] == "verified":
                _verify_job_config_file(job_dir, spec_job, state["sub_user"])
                _verify_job_account(job_dir, state["sub_user"])
        except BridgeError as exc:
            verified = {
                "verification": "unavailable",
                "job_state": "unknown",
                "instance_uuid": None,
                "machine_id": None,
                "region": None,
                "image_uuid": None,
                "requires_manual_reconciliation": True,
                "error_code": exc.code,
            }
        if state_job["status"] in {"starting", "unknown", "blocked"}:
            verified["requires_manual_reconciliation"] = True
            if not verified["error_code"]:
                verified["error_code"] = "bridge_submission_uncertain"
        base.update(verified)
        output_jobs.append(base)

    manual = bool(output_jobs) and any(item["requires_manual_reconciliation"] for item in output_jobs)
    return {
        "ok": True,
        "command": "status",
        "status": state["status"],
        "team_id": state["team_id"],
        "batch_id": state["batch_id"],
        "sub_user": state["sub_user"],
        "quote_digest": state["latest_quote_digest"],
        "authorization": auth_summary,
        "requires_manual_reconciliation": manual or state["status"] in {"starting", "unknown"},
        "next_action": "manual_reconcile" if (manual or state["status"] in {"starting", "unknown"}) else None,
        "power_state_known": False,
        "paid_start_available": _paid_start_ready(state, quote_digest, quote, auth_record, auth_digest, _utc_now()),
        "purchase_window_bounded": True,
        "jobs": output_jobs,
    }


class _JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise BridgeError("cli_invalid", "invalid_arguments", exit_code=2)


def _build_parser() -> argparse.ArgumentParser:
    parser = _JsonArgumentParser(prog="research_autodl_msa2.py")
    subparsers = parser.add_subparsers(dest="command", required=True)

    init = subparsers.add_parser("init")
    init.add_argument("--state-dir", required=True)
    init.add_argument("--scripts-dir", required=True)
    init.add_argument("--request", required=True)
    init.add_argument("--sub-user", action="store_true")
    init.add_argument("--timeout-seconds", type=int, default=30)
    init.set_defaults(handler=_init_command)

    quote = subparsers.add_parser("quote")
    quote.add_argument("--state-dir", required=True)
    quote.add_argument("--scripts-dir", required=True)
    quote.add_argument("--request", required=True)
    quote.add_argument("--timeout-seconds", type=int, default=30)
    quote.add_argument("--quote-ttl-seconds", type=int, default=600)
    quote.set_defaults(handler=_quote_command)

    authorize = subparsers.add_parser("authorize")
    authorize.add_argument("--state-dir", required=True)
    authorize.add_argument("--team-id", required=True)
    authorize.add_argument("--batch-id", required=True)
    authorize.add_argument("--quote-digest", required=True)
    authorize.add_argument("--operator", required=True)
    authorize.add_argument("--max-total-cents", required=True, type=int)
    authorize.add_argument("--acknowledge-estimate-variance", action="store_true")
    authorize.add_argument("--ttl-seconds", type=int, default=300)
    authorize.set_defaults(handler=_authorize_command)

    start = subparsers.add_parser("start")
    start.add_argument("--state-dir", required=True)
    start.add_argument("--scripts-dir", required=True)
    start.add_argument("--team-id", required=True)
    start.add_argument("--batch-id", required=True)
    start.add_argument("--quote-digest", required=True)
    start.add_argument("--timeout-seconds", type=int, default=30)
    start.add_argument("--execute-approved", action="store_true")
    start.set_defaults(handler=_start_command)

    status = subparsers.add_parser("status")
    status.add_argument("--state-dir", required=True)
    status.add_argument("--scripts-dir", required=True)
    status.add_argument("--team-id", required=True)
    status.add_argument("--batch-id", required=True)
    status.add_argument("--timeout-seconds", type=int, default=15)
    status.set_defaults(handler=_status_command)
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
        arguments = _build_parser().parse_args(argv)
        command_name = str(arguments.command)
        payload = arguments.handler(arguments)
        _emit_json(payload)
        return 0
    except BridgeError as exc:
        payload = exc.payload()
        if command_name:
            payload["command"] = command_name
        _emit_json(payload)
        return exc.exit_code
    except KeyboardInterrupt:
        _emit_json({"ok": False, "error": {"code": "interrupted"}})
        return 130
    except Exception:
        _emit_json({"ok": False, "error": {"code": "internal_error"}})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
