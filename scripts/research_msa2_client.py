#!/usr/bin/env python3
"""Loopback-only transfer and lease client for the msa2 research AutoDL API.

A trusted local operator prepares the private work directory and 127.0.0.1
tunnel, provisions the instance, reconciles its real shutdown and supplies the
receipt, and relays the local stop flag through a trusted channel. This client
only transfers JSON and renews/fails/completes an existing lease.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import math
import os
import re
import secrets
import stat
import sys
import time
from pathlib import Path
from typing import Any

API = "/api/teams/{team}/research-r4/autodl"
CONTROL_ENV, WORKER_ENV = "VIBELUTION_MSA2_CONTROL_TOKEN", "VIBELUTION_MSA2_WORKER_TOKEN"
MAX_REQUEST_BYTES, MAX_RESPONSE_BYTES = 64 * 1024, 512 * 1024
MAX_JSON_BYTES, MAX_RECEIPT_BYTES = 1024 * 1024, 16 * 1024 * 1024
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}\Z")
HEX64_RE = re.compile(r"[0-9a-f]{64}\Z")
WORKER_RE = re.compile(r"msa2-autodl-([0-9a-f]{64})\Z")
BASE_IMAGE_RE = re.compile(r"([A-Za-z0-9][A-Za-z0-9._:-]{0,127})?\Z")
METRIC_RE = re.compile(r"[a-zA-Z0-9_./-]{1,96}\Z")
QUOTE_TOP = {"schema_version", "team_id", "batch_id", "jobs"}
QUOTE_REQ = {"job_id", "experiment_spec_summary", "gpu_model", "region", "image", "duration_hours", "max_hourly_cents"}
QUOTE_OPT = {"base_image_uuid", "gpu_count"}
REPORT_KEYS = {"specHash", "quoteDigest", "checkpointHash", "logHash", "metrics"}


class ClientError(Exception):
    def __init__(self, code: str, exit_code: int = 2) -> None:
        super().__init__(code)
        self.code, self.exit_code = code, exit_code


def _int(value: Any, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ClientError("response_invalid")
    return value


def _text(value: Any, maximum: int, pattern: re.Pattern[str] | None = None) -> str:
    if (type(value) is not str or not 0 < len(value) <= maximum or value.strip() != value
            or any(ord(ch) < 32 or 127 <= ord(ch) <= 159 for ch in value)
            or (pattern is not None and pattern.fullmatch(value) is None)):
        raise ClientError("response_invalid")
    return value


def _hex64(value: Any, code: str = "response_invalid") -> str:
    if type(value) is not str or HEX64_RE.fullmatch(value) is None:
        raise ClientError(code)
    return value


def _id(value: Any, code: str = "invalid_identifier") -> str:
    if type(value) is not str or ID_RE.fullmatch(value) is None:
        raise ClientError(code)
    return value


def _sha256_json(value: Any) -> str:
    try:
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()
    except (TypeError, ValueError, RecursionError):
        raise ClientError("response_invalid") from None


def _reparse(path: Path) -> bool:
    junction = getattr(path, "is_junction", None)
    return path.is_symlink() or bool(junction and junction())


def _workdir(raw: str) -> Path:
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise ClientError("invalid_work_dir")
    path = Path(raw)
    if not path.is_absolute() or _reparse(path):
        raise ClientError("invalid_work_dir")
    try:
        root = path.resolve(strict=True)
    except OSError:
        raise ClientError("invalid_work_dir") from None
    if not root.is_dir() or _reparse(root):
        raise ClientError("invalid_work_dir")
    if os.name == "posix" and root.stat().st_mode & 0o077:
        raise ClientError("work_dir_not_private")
    return root


def _under(root: Path, raw: str) -> Path:
    if not isinstance(raw, str) or not raw or "\x00" in raw:
        raise ClientError("invalid_path")
    path = Path(raw)
    if ".." in path.parts:
        raise ClientError("path_escape")
    if path.is_absolute():
        try:
            rel = path.resolve(strict=False).relative_to(root)
        except (OSError, ValueError):
            raise ClientError("path_escape") from None
    else:
        rel = path
    if not rel.parts or rel == Path("."):
        raise ClientError("invalid_path")
    current = root
    for part in rel.parts:
        current = current / part
        if os.path.lexists(current) and _reparse(current):
            raise ClientError("path_escape")
    try:
        parent = current.parent.resolve(strict=True)
    except OSError:
        raise ClientError("path_parent_unavailable") from None
    if parent != root and root not in parent.parents:
        raise ClientError("path_escape")
    if not parent.is_dir():
        raise ClientError("path_parent_unavailable")
    target = parent / current.name
    if target == root:
        raise ClientError("invalid_path")
    return target


def _new_path(root: Path, raw: str) -> Path:
    target = _under(root, raw)
    if os.path.lexists(target):
        raise ClientError("file_exists")
    return target


def _read_file(root: Path, raw: str, limit: int) -> tuple[Path, bytes]:
    target = _under(root, raw)
    try:
        info = target.lstat()
        if _reparse(target) or not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ClientError("file_invalid")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        with os.fdopen(os.open(str(target), flags), "rb") as handle:
            opened = os.fstat(handle.fileno())
            if not stat.S_ISREG(opened.st_mode) or opened.st_size > limit:
                raise ClientError("file_invalid")
            data = handle.read(limit + 1)
    except ClientError:
        raise
    except OSError:
        raise ClientError("file_unavailable") from None
    if len(data) > limit:
        raise ClientError("file_too_large")
    return target, data


def _write_new(path: Path, data: bytes) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags, 0o600)
    except FileExistsError:
        raise ClientError("file_exists") from None
    except OSError:
        raise ClientError("file_write_failed") from None
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise ClientError("file_write_failed") from None


def _write_stop(path: Path, reason: str) -> None:
    data = (json.dumps({"schema": 1, "reason": reason}, separators=(",", ":")) + "\n").encode()
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(8)}.tmp")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    try:
        with os.fdopen(os.open(str(temporary), flags, 0o600), "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(temporary), str(path))
    except OSError:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        raise ClientError("stop_write_failed") from None


def _strict_json(raw: bytes) -> Any:
    def no_dup(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ClientError("json_invalid")
            result[key] = value
        return result

    def no_const(_: str) -> Any:
        raise ClientError("json_invalid")

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=no_dup, parse_constant=no_const)
    except ClientError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError):
        raise ClientError("json_invalid") from None


def _json_bytes(value: Any, *, pretty: bool = False) -> bytes:
    try:
        if pretty:
            text = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False) + "\n"
        else:
            text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return text.encode("utf-8")
    except (TypeError, ValueError, RecursionError):
        raise ClientError("json_invalid") from None


def _check_secret(data: bytes) -> bytes:
    tokens = (os.environ.get(CONTROL_ENV, ""), os.environ.get(WORKER_ENV, ""))
    if any(token and token.encode("utf-8") in data for token in tokens):
        raise ClientError("secret_blocked")
    return data


def _emit(payload: dict[str, Any]) -> None:
    sys.stdout.buffer.write(_check_secret(_json_bytes(payload)) + b"\n")
    sys.stdout.buffer.flush()


def _token(env_name: str, *, worker: bool = False) -> str:
    value = os.environ.get(env_name, "")
    if (not value or len(value) > 4096 or any(ord(ch) < 33 or ord(ch) > 126 for ch in value)
            or (worker and len(value) < 32)):
        raise ClientError("worker_token_unavailable" if worker else "control_token_unavailable")
    return value


def _port(raw: str) -> int:
    try:
        value = int(raw)
    except (TypeError, ValueError):
        raise ClientError("invalid_port") from None
    if not 1 <= value <= 65535:
        raise ClientError("invalid_port")
    return value


def _timeout(raw: str, maximum: float) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ClientError("invalid_timeout") from None
    if not math.isfinite(value) or not 0 < value <= maximum:
        raise ClientError("invalid_timeout")
    return value


def _transport(args: argparse.Namespace) -> tuple[Path, int, float]:
    return _workdir(args.work_dir), _port(args.port), _timeout(args.http_timeout, 30)


def _post(port: int, path: str, payload: dict[str, Any], *, worker: bool = False, timeout: float) -> Any:
    headers = {"Content-Type": "application/json", "Accept": "application/json",
               "X-Vibelution-Control-Token": _token(CONTROL_ENV)}
    if worker:
        headers["X-MSA2-Worker-Token"] = _token(WORKER_ENV, worker=True)
    body = _json_bytes(payload)
    if len(body) > MAX_REQUEST_BYTES:
        raise ClientError("request_too_large")
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        connection.request("POST", path, body=body, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise ClientError(f"http_{int(response.status)}")
        length = response.getheader("Content-Length")
        if length is not None:
            try:
                if int(length) > MAX_RESPONSE_BYTES:
                    raise ClientError("response_too_large")
            except ValueError:
                pass
        raw = response.read(MAX_RESPONSE_BYTES + 1)
    except ClientError:
        raise
    except (OSError, http.client.HTTPException, TimeoutError, ValueError):
        raise ClientError("transport_error") from None
    finally:
        connection.close()
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ClientError("response_too_large")
    return _strict_json(raw)


def _validate_quote(data: Any, team: str, job_ids: list[str]) -> dict[str, Any]:
    if type(data) is not dict or set(data) != QUOTE_TOP or type(data.get("schema_version")) is not int:
        raise ClientError("quote_response_invalid")
    if data["schema_version"] != 1 or data.get("team_id") != team:
        raise ClientError("quote_response_invalid")
    try:
        batch_id, raw_jobs = _hex64(data.get("batch_id"), "quote_response_invalid"), data["jobs"]
        if type(raw_jobs) is not list or len(raw_jobs) != len(job_ids):
            raise ClientError("quote_response_invalid")
        jobs, seen = [], set()
        for item in raw_jobs:
            if type(item) is not dict or not QUOTE_REQ <= set(item) <= QUOTE_REQ | QUOTE_OPT:
                raise ClientError("quote_response_invalid")
            job_id = _id(item["job_id"])
            if job_id in seen or job_id not in job_ids:
                raise ClientError("quote_response_invalid")
            seen.add(job_id)
            base, gpu_count = item.get("base_image_uuid", ""), item.get("gpu_count", 1)
            if (type(base) is not str or BASE_IMAGE_RE.fullmatch(base) is None
                    or type(gpu_count) is not int or gpu_count != 1):
                raise ClientError("quote_response_invalid")
            jobs.append({
                "job_id": job_id, "experiment_spec_summary": _hex64(item["experiment_spec_summary"]),
                "gpu_model": _text(item["gpu_model"], 80), "gpu_count": 1,
                "region": _text(item["region"], 80), "image": _text(item["image"], 120),
                "base_image_uuid": base, "duration_hours": _int(item["duration_hours"], 1, 720),
                "max_hourly_cents": _int(item["max_hourly_cents"], 1, 10_000_000),
            })
    except ClientError:
        raise ClientError("quote_response_invalid") from None
    if seen != set(job_ids):
        raise ClientError("quote_response_invalid")
    return {"schema_version": 1, "team_id": team, "batch_id": batch_id, "jobs": jobs}


def _claim_info(data: Any, team: str | None = None, job: str | None = None,
                spec_hash: str | None = None, quote: str | None = None) -> dict[str, Any]:
    if type(data) is not dict or data.get("status") != "running" or type(data.get("spec")) is not dict:
        raise ClientError("claim_mismatch")
    try:
        team = _id(data.get("teamId"), "claim_mismatch") if team is None else team
        job = _id(data.get("jobId"), "claim_mismatch") if job is None else job
        if data.get("teamId") != team or data.get("jobId") != job:
            raise ClientError("claim_mismatch")
        match = WORKER_RE.fullmatch(data.get("workerId")) if type(data.get("workerId")) is str else None
        if match is None or (quote is not None and match.group(1) != quote):
            raise ClientError("claim_mismatch")
        spec = _hex64(data.get("specHash"), "claim_mismatch")
        if spec_hash is not None and spec != spec_hash:
            raise ClientError("claim_mismatch")
        if data["spec"].get("teamId") != team or _sha256_json(data["spec"]) != spec:
            raise ClientError("claim_mismatch")
        lease, epoch = _text(data.get("leaseId"), 256), _int(data.get("fencingEpoch"), 1, 2**63 - 1)
        expires = _int(data.get("leaseExpiresAtMs"), 1, 2**63 - 1)
        _text(data.get("leaseExpiresAt"), 64)
    except ClientError:
        raise ClientError("claim_mismatch") from None
    return {"team": team, "job": job, "worker": data["workerId"], "quote": match.group(1),
            "spec": spec, "lease": lease, "epoch": epoch, "expires": expires}


def _load_claimed(root: Path, raw_name: str) -> dict[str, Any]:
    _, raw = _read_file(root, raw_name, MAX_JSON_BYTES)
    try:
        return _claim_info(_strict_json(raw))
    except ClientError:
        raise ClientError("claimed_invalid") from None


def _validate_terminal(data: Any, info: dict[str, Any], status: str, code: str) -> None:
    expected = {"teamId": info["team"], "jobId": info["job"], "workerId": info["worker"],
                "specHash": info["spec"], "status": status}
    if type(data) is not dict or any(data.get(k) != v for k, v in expected.items()):
        raise ClientError(code)
    if type(data.get("spec")) is not dict or _sha256_json(data["spec"]) != info["spec"]:
        raise ClientError(code)


def _cmd_quote(args: argparse.Namespace) -> int:
    root, port, http_timeout = _transport(args)
    team, job_ids = _id(args.team_id), list(args.job_id or [])
    if not 1 <= len(job_ids) <= 16 or len(set(job_ids)) != len(job_ids):
        raise ClientError("invalid_job_ids")
    for job_id in job_ids:
        _id(job_id)
    out = _new_path(root, args.out)
    data = _post(port, API.format(team=team) + "/quote-request", {"jobIds": job_ids}, timeout=http_timeout)
    request = _validate_quote(data, team, job_ids)
    _write_new(out, _check_secret(_json_bytes(request, pretty=True)))
    _emit({"ok": True, "command": "quote-request", "teamId": team, "batchId": request["batch_id"],
           "jobCount": len(request["jobs"]), "file": args.out})
    return 0


def _cmd_claim(args: argparse.Namespace) -> int:
    root, port, http_timeout = _transport(args)
    team, job = _id(args.team_id), _id(args.job_id)
    spec_hash, quote = _hex64(args.spec_hash, "invalid_digest"), _hex64(args.quote_digest, "invalid_digest")
    out = _new_path(root, args.out)
    data = _post(port, f"{API.format(team=team)}/jobs/{job}/claim",
                 {"specHash": spec_hash, "quoteDigest": quote}, worker=True, timeout=http_timeout)
    info = _claim_info(data, team, job, spec_hash, quote)
    if info["expires"] <= int(time.time() * 1000):
        raise ClientError("lease_expired")
    _write_new(out, _check_secret(_json_bytes(data, pretty=True)))
    _emit({"ok": True, "command": "claim", "teamId": team, "jobId": job, "workerId": info["worker"],
           "status": "running", "specHash": spec_hash, "fencingEpoch": info["epoch"],
           "leaseExpiresAt": data["leaseExpiresAt"], "file": args.out})
    return 0


def _cmd_keepalive(args: argparse.Namespace) -> int:
    root, port, http_timeout = _transport(args)
    interval, total = _timeout(args.interval, 30), _timeout(args.timeout, 720 * 3600)
    info = _load_claimed(root, args.claimed_file)
    done, stop = _under(root, args.done_file), _under(root, args.stop_file)
    deadline, beats, next_beat = time.monotonic() + total, 0, time.monotonic()
    while True:
        if os.path.lexists(done):
            _emit({"ok": True, "command": "keepalive", "status": "done", "teamId": info["team"],
                   "jobId": info["job"], "heartbeatCount": beats})
            return 0
        if os.path.lexists(stop):
            _emit({"ok": False, "error": {"code": "stop_present"}})
            return 4
        now = time.monotonic()
        if now >= deadline:
            _write_stop(stop, "keepalive_timeout")
            _emit({"ok": False, "error": {"code": "keepalive_timeout"}})
            return 3
        if now >= next_beat:
            started = now
            body = {"quoteDigest": info["quote"], "leaseId": info["lease"], "fencingEpoch": info["epoch"]}
            path = f"{API.format(team=info['team'])}/jobs/{info['job']}/heartbeat"
            try:
                response = _post(port, path, body, worker=True, timeout=min(http_timeout, max(0.001, deadline - started)))
                if (type(response) is not dict or response.get("teamId") != info["team"]
                        or response.get("jobId") != info["job"] or response.get("workerId") != info["worker"]
                        or response.get("leaseId") != info["lease"] or type(response.get("fencingEpoch")) is not int
                        or response.get("fencingEpoch") != info["epoch"]):
                    raise ClientError("lease_lost")
                if _int(response.get("expiresAtMs"), 1, 2**63 - 1) <= int(time.time() * 1000):
                    raise ClientError("lease_expired")
                _text(response.get("expiresAt"), 64)
            except ClientError:
                _write_stop(stop, "lease_lost")
                _emit({"ok": False, "error": {"code": "lease_lost"}})
                return 4
            beats += 1
            next_beat = started + interval
            continue
        time.sleep(max(0.0, min(0.05, next_beat - now, deadline - now)))


def _report(info: dict[str, Any], raw: Any) -> dict[str, Any]:
    if type(raw) is not dict or set(raw) != REPORT_KEYS:
        raise ClientError("report_invalid")
    if raw.get("specHash") != info["spec"] or raw.get("quoteDigest") != info["quote"]:
        raise ClientError("report_binding_mismatch")
    checkpoint = _hex64(raw.get("checkpointHash"), "report_invalid")
    log_hash = _hex64(raw.get("logHash"), "report_invalid")
    metrics = raw.get("metrics")
    if type(metrics) is not dict or not 1 <= len(metrics) <= 128:
        raise ClientError("report_invalid")
    for key, value in metrics.items():
        if (type(key) is not str or METRIC_RE.fullmatch(key) is None or type(value) is bool
                or type(value) not in (int, float)
                or (type(value) is int and not -(2**63) <= value <= 2**63 - 1)
                or (type(value) is float and not math.isfinite(value))):
            raise ClientError("report_invalid")
    return {"specHash": info["spec"], "quoteDigest": info["quote"], "checkpointHash": checkpoint,
            "logHash": log_hash, "metrics": metrics}


def _receipt_hash(root: Path, raw_name: str) -> str:
    target = _under(root, raw_name)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        info = target.lstat()
        if _reparse(target) or not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_RECEIPT_BYTES:
            raise ClientError("receipt_invalid")
        with os.fdopen(os.open(str(target), flags), "rb") as handle:
            opened = os.fstat(handle.fileno())
            if not stat.S_ISREG(opened.st_mode) or not 0 < opened.st_size <= MAX_RECEIPT_BYTES:
                raise ClientError("receipt_invalid")
            digest, total = hashlib.sha256(), 0
            while chunk := handle.read(65536):
                total += len(chunk)
                if total > MAX_RECEIPT_BYTES:
                    raise ClientError("file_too_large")
                digest.update(chunk)
    except ClientError:
        raise
    except OSError:
        raise ClientError("receipt_unavailable") from None
    if total == 0:
        raise ClientError("receipt_invalid")
    return digest.hexdigest()


def _cmd_submit(args: argparse.Namespace) -> int:
    root, port, http_timeout = _transport(args)
    info = _load_claimed(root, args.claimed_file)
    if type(args.cost_cents) is not str or re.fullmatch(r"0|[1-9][0-9]{0,12}", args.cost_cents) is None:
        raise ClientError("invalid_cost_cents")
    cost = int(args.cost_cents)
    if cost > 10**12:
        raise ClientError("invalid_cost_cents")
    _, raw_report = _read_file(root, args.report_file, MAX_JSON_BYTES)
    report, receipt_hash = _report(info, _strict_json(raw_report)), _receipt_hash(root, args.receipt_file)
    body = {"quoteDigest": info["quote"], "leaseId": info["lease"], "fencingEpoch": info["epoch"],
            "report": {**report, "shutdownReceiptHash": receipt_hash, "costCents": cost}}
    data = _post(port, f"{API.format(team=info['team'])}/jobs/{info['job']}/submit",
                 body, worker=True, timeout=http_timeout)
    _validate_terminal(data, info, "succeeded", "submit_response_invalid")
    _emit({"ok": True, "command": "submit", "teamId": info["team"], "jobId": info["job"],
           "status": "succeeded", "costCents": cost, "shutdownReceiptHash": receipt_hash,
           "checkpointHash": report["checkpointHash"], "logHash": report["logHash"]})
    return 0


def _cmd_fail(args: argparse.Namespace) -> int:
    root, port, http_timeout = _transport(args)
    info, reason = _load_claimed(root, args.claimed_file), args.reason
    if (type(reason) is not str or not 1 <= len(reason) <= 500 or reason.strip() != reason
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in reason)):
        raise ClientError("invalid_reason")
    body = {"quoteDigest": info["quote"], "leaseId": info["lease"], "fencingEpoch": info["epoch"], "reason": reason}
    data = _post(port, f"{API.format(team=info['team'])}/jobs/{info['job']}/fail",
                 body, worker=True, timeout=http_timeout)
    _validate_terminal(data, info, "failed", "fail_response_invalid")
    _emit({"ok": True, "command": "fail", "teamId": info["team"], "jobId": info["job"], "status": "failed"})
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    specs = {
        "quote-request": (_cmd_quote, {"--team-id": {"required": True}, "--job-id": {"action": "append", "required": True},
                                       "--out": {"default": "quote-request.json"}}),
        "claim": (_cmd_claim, {"--team-id": {"required": True}, "--job-id": {"required": True}, "--spec-hash": {"required": True},
                               "--quote-digest": {"required": True}, "--out": {"default": "claimed.json"}}),
        "keepalive": (_cmd_keepalive, {"--claimed-file": {"default": "claimed.json"}, "--done-file": {"default": "done.flag"},
                                       "--stop-file": {"default": "stop.flag"}, "--interval": {"default": "20"}, "--timeout": {"default": "1800"}}),
        "submit": (_cmd_submit, {"--claimed-file": {"default": "claimed.json"}, "--report-file": {"required": True},
                                 "--receipt-file": {"required": True}, "--cost-cents": {"required": True}}),
        "fail": (_cmd_fail, {"--claimed-file": {"default": "claimed.json"}, "--reason": {"required": True}}),
    }
    for name, (handler, options) in specs.items():
        cmd = sub.add_parser(name)
        for option, keyword in (("--port", {"required": True}), ("--work-dir", {"required": True}),
                                ("--http-timeout", {"default": "10"})):
            cmd.add_argument(option, **keyword)
        for option, keyword in options.items():
            cmd.add_argument(option, **keyword)
        cmd.set_defaults(func=handler)
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        args = _parser().parse_args(argv)
        return args.func(args)
    except ClientError as exc:
        _emit({"ok": False, "error": {"code": exc.code}})
        return exc.exit_code
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001
        _emit({"ok": False, "error": {"code": "internal_error"}})
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
