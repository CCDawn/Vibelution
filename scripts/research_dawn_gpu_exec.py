"""Run one claimed Dawn AutoDL job through the fixed local ``run_dawn.py``.

Inputs: claimed Vibelution job snapshot, trusted experiment directory
(``run_dawn.py`` + ``deployment-manifest.json`` + base checkpoint) and a new
output root. msa2 owns leasing, cost and shutdown; output is the report fragment.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import signal
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from contextlib import suppress
from pathlib import Path
from typing import Any

DEPLOYMENT_SCHEMA = "vibelution-dawn-gpu-deployment-v1"
INPUT_SCHEMA = "vibelution-dawn-gpu-input-v1"
ENTRYPOINT, RUN_SCRIPT = "dawn-p13", "run_dawn.py"
MANIFEST_NAME, REPORT_NAME, LOG_NAME = "deployment-manifest.json", "report.json", "execution.log"
MAX_JSON_BYTES = 1 << 20
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_COMMIT = re.compile(r"[a-f0-9]{40,64}\Z")
_JOB_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}\Z")
_WORKER = re.compile(r"msa2-autodl-([0-9a-f]{64})\Z")
_BASE_IMAGE = re.compile(r"([A-Za-z0-9][A-Za-z0-9._:-]{0,127})?\Z")
_METRIC_KEY = re.compile(r"[a-zA-Z0-9_./-]{1,96}\Z")
_BUDGET_KEYS = {
    "gpu_model", "gpu_count", "region", "image", "base_image_uuid",
    "duration_hours", "max_hourly_cents",
}
_MANIFEST_KEYS = {
    "schema", "jobId", "teamId", "specHash", "quoteDigest", "codeCommit",
    "seed", "dataVersion", "baseCheckpointHash", "checkpointPath",
    "entrypointSha256", "image", "gpuModel", "gpuCount",
}


class DawnGpuExecError(RuntimeError):
    exit_code = 2


class DawnGpuExecChildError(DawnGpuExecError):
    exit_code = 3


class DawnGpuExecStopped(DawnGpuExecError):
    exit_code = 4


class DawnGpuExecTimeout(DawnGpuExecError):
    exit_code = 124


def _fail(message: str) -> None:
    raise DawnGpuExecError(message)


def _is_reparse(path: Path) -> bool:
    junction = getattr(path, "is_junction", None)
    return path.is_symlink() or bool(junction and junction())


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            _fail(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _read_json(path: Path | str, label: str) -> Any:
    path = Path(path).expanduser()
    try:
        info = path.stat()
        if _is_reparse(path) or not stat.S_ISREG(info.st_mode) or info.st_size > MAX_JSON_BYTES:
            _fail(f"{label} must be a small regular file")
        with path.open("rb") as handle:
            raw = handle.read(MAX_JSON_BYTES + 1)
        if len(raw) > MAX_JSON_BYTES:
            _fail(f"{label} must be a small regular file")
        return json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_unique_object,
            parse_constant=lambda value: _fail(f"non-finite JSON: {value}"),
        )
    except DawnGpuExecError:
        raise
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise DawnGpuExecError(f"{label} is invalid or unreadable: {exc}") from exc


def _sha256_file(
    path: Path,
    *,
    nonempty: bool = False,
    deadline: float | None = None,
    stop: Path | None = None,
) -> str:
    try:
        info = path.stat()
        if _is_reparse(path) or not stat.S_ISREG(info.st_mode) or (nonempty and not info.st_size):
            _fail(f"file is invalid: {path}")
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                if deadline is not None:
                    _remaining(deadline)
                if _stopped(stop):
                    raise DawnGpuExecStopped("execution stopped externally")
                digest.update(chunk)
        return digest.hexdigest()
    except DawnGpuExecError:
        raise
    except (OSError, ValueError) as exc:
        raise DawnGpuExecError(f"file is missing or unreadable: {path}") from exc


def _canonical_sha256(value: Any) -> str:
    try:
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise DawnGpuExecError("value is not canonical JSON") from exc
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _text(value: Any, label: str, maximum: int, pattern: re.Pattern[str] | None = None) -> str:
    if not (type(value) is str and 0 < len(value) <= maximum and value.strip() == value
            and (pattern is None or pattern.fullmatch(value) is not None)):
        _fail(f"{label} is invalid")
    return value


def _integer(value: Any, label: str, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        _fail(f"{label} is invalid")
    return value


def _validate_job(job: Any) -> dict[str, Any]:
    if type(job) is not dict or job.get("status") != "running":
        _fail("job must be a claimed running snapshot")
    job_id = _text(job.get("jobId"), "jobId", 64, _JOB_ID)
    team_id = _text(job.get("teamId"), "teamId", 128)
    experiment_id = _text(job.get("experimentId"), "experimentId", 128)
    revision = _integer(job.get("experimentRevision"), "experimentRevision", 1, 2**63 - 1)
    _text(job.get("leaseId"), "leaseId", 256)
    _integer(job.get("fencingEpoch"), "fencingEpoch", 1, 2**63 - 1)
    worker = job.get("workerId")
    match = _WORKER.fullmatch(worker) if type(worker) is str else None
    if match is None:
        _fail("workerId must be msa2-autodl- followed by 64 hex")
    quote_digest, spec_hash = match.group(1), _text(job.get("specHash"), "specHash", 64, _SHA256)
    spec = job.get("spec")
    if type(spec) is not dict or _canonical_sha256(spec) != spec_hash:
        _fail("job spec does not match specHash")
    if (spec.get("teamId"), spec.get("experimentId"), spec.get("experimentRevision")) != (team_id, experiment_id, revision):
        _fail("job identity does not match spec")
    if spec.get("entrypoint") != ENTRYPOINT or spec.get("config") != {"provider": "autodl", "scheduler": "msa2"}:
        _fail("job entrypoint or scheduler config is unsupported")
    code_commit = _text(spec.get("codeCommit"), "codeCommit", 64, _COMMIT)
    seed = _integer(spec.get("seed"), "seed", 0, 2**63 - 1)
    data_version = _text(spec.get("dataVersion"), "dataVersion", 128)
    base_hash = _text(spec.get("baseCheckpointHash"), "baseCheckpointHash", 64, _SHA256)
    budget = spec.get("resourceBudget")
    if type(budget) is not dict or set(budget) != _BUDGET_KEYS:
        _fail("resourceBudget shape is invalid")
    gpu_model = _text(budget.get("gpu_model"), "gpu_model", 80)
    gpu_count = _integer(budget.get("gpu_count"), "gpu_count", 1, 1)
    _text(budget.get("region"), "region", 80)
    image = _text(budget.get("image"), "image", 120)
    base_image_uuid = budget.get("base_image_uuid")
    if type(base_image_uuid) is not str or len(base_image_uuid) > 128 or _BASE_IMAGE.fullmatch(base_image_uuid) is None:
        _fail("base_image_uuid is invalid")
    duration_hours = _integer(budget.get("duration_hours"), "duration_hours", 1, 720)
    _integer(budget.get("max_hourly_cents"), "max_hourly_cents", 1, 10_000_000)
    if spec.get("environmentFingerprint") != {"image": image}:
        _fail("environmentFingerprint image differs from resourceBudget")
    report = {"kind": "dawn-gpu-report", "mediaType": "application/json", "required": True}
    if not isinstance(spec.get("expectedOutputs"), list) or report not in spec["expectedOutputs"]:
        _fail("expectedOutputs lacks the required Dawn GPU report")
    return {
        "team_id": team_id, "job_id": job_id, "experiment_id": experiment_id,
        "experiment_revision": revision, "spec_hash": spec_hash, "quote_digest": quote_digest,
        "code_commit": code_commit, "seed": seed, "data_version": data_version,
        "base_checkpoint_hash": base_hash, "image": image, "gpu_model": gpu_model,
        "gpu_count": gpu_count, "duration_hours": duration_hours,
    }


def _unsafe_dir(path: Path) -> bool:
    home = Path.home().resolve(strict=False)
    if path == Path(path.anchor) or path == home or path in home.parents:
        return True
    if os.name == "nt":
        roots = [Path(value).resolve(strict=False) for key in (
            "SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"
        ) if (value := os.environ.get(key))]
    else:
        roots = [Path(name) for name in (
            "/bin", "/boot", "/dev", "/etc", "/lib", "/lib64", "/proc", "/run",
            "/sbin", "/sys", "/usr", "/var",
        )]
    return any(path == root or root in path.parents for root in roots)


def _experiment_dir(raw: Path | str) -> Path:
    try:
        resolved = Path(raw).expanduser().resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise DawnGpuExecError(f"experiment directory is missing: {raw}") from exc
    if not resolved.is_dir() or _unsafe_dir(resolved):
        _fail(f"experiment directory is unsafe: {resolved}")
    return resolved


def _output_root(raw: Path | str, experiment: Path) -> Path:
    raw_path = Path(raw).expanduser()
    try:
        output = raw_path.resolve(strict=False)
    except (OSError, RuntimeError, ValueError) as exc:
        raise DawnGpuExecError(f"output root path is invalid: {exc}") from exc
    if output.parent == output or os.path.lexists(raw_path) or os.path.lexists(output):
        _fail("output root must not already exist")
    if (
        not output.parent.is_dir() or output == experiment or experiment in output.parents
        or _unsafe_dir(output)
    ):
        _fail("output root is unsafe or outside an existing parent")
    return output


def _verify_deployment(
    experiment: Path,
    job: dict[str, Any],
    deadline: float,
    stop: Path | None = None,
) -> tuple[Path, Path]:
    _remaining(deadline)
    if _stopped(stop):
        raise DawnGpuExecStopped("execution stopped externally")
    manifest = _read_json(experiment / MANIFEST_NAME, "deployment manifest")
    if type(manifest) is not dict or set(manifest) != _MANIFEST_KEYS or manifest.get("schema") != DEPLOYMENT_SCHEMA:
        _fail("deployment manifest shape or schema is invalid")
    expected = {
        "jobId": job["job_id"], "teamId": job["team_id"], "specHash": job["spec_hash"],
        "quoteDigest": job["quote_digest"], "codeCommit": job["code_commit"],
        "dataVersion": job["data_version"], "baseCheckpointHash": job["base_checkpoint_hash"],
        "image": job["image"], "gpuModel": job["gpu_model"],
    }
    mismatched = [key for key, value in expected.items() if manifest.get(key) != value]
    if mismatched:
        _fail(f"deployment manifest {mismatched[0]} does not match job")
    if _integer(manifest.get("seed"), "manifest seed", 0, 2**63 - 1) != job["seed"]:
        _fail("deployment manifest seed does not match job")
    if _integer(manifest.get("gpuCount"), "manifest gpuCount", 1, 1) != job["gpu_count"]:
        _fail("deployment manifest gpuCount does not match job")
    entry_hash = _text(manifest.get("entrypointSha256"), "entrypointSha256", 64, _SHA256)
    relative = manifest.get("checkpointPath")
    if type(relative) is not str or not relative:
        _fail("deployment manifest checkpointPath is invalid")
    parts = Path(relative)
    if parts.is_absolute() or parts.drive or ".." in parts.parts:
        _fail("deployment manifest checkpointPath escapes experiment")
    try:
        checkpoint = (experiment / parts).resolve(strict=True)
    except (OSError, RuntimeError, ValueError) as exc:
        raise DawnGpuExecError("deployed base checkpoint is missing") from exc
    if experiment not in checkpoint.parents:
        _fail("deployed base checkpoint escapes experiment")
    if _sha256_file(
        checkpoint, nonempty=True, deadline=deadline, stop=stop
    ) != job["base_checkpoint_hash"]:
        _fail("deployed base checkpoint hash differs from job")
    entrypoint = experiment / RUN_SCRIPT
    if _sha256_file(entrypoint, deadline=deadline, stop=stop) != entry_hash:
        _fail("deployed run_dawn.py differs from manifest")
    return checkpoint, entrypoint


def _gpu_name(value: str) -> str:
    return " ".join(p for p in value.strip().casefold().split() if p not in {"nvidia", "geforce"})


def _safe_env() -> dict[str, str]:
    allowed = {
        "COMSPEC", "HOME", "LD_LIBRARY_PATH", "LANG", "LC_ALL", "PATH", "PATHEXT",
        "SYSTEMDRIVE", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "USERPROFILE",
        "WINDIR", "CUDA_HOME", "CUDA_PATH",
    }
    env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    env.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"})
    return env


def _probe_gpu(expected_model: str, expected_count: int, *, timeout: float = 10.0) -> None:
    options: dict[str, Any] = {
        "stdin": subprocess.DEVNULL, "capture_output": True, "text": True, "encoding": "utf-8",
        "errors": "strict", "timeout": timeout, "env": _safe_env(),
    }
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        result = subprocess.run(["nvidia-smi", "--query-gpu=name", "--format=csv,noheader"], check=False, **options)
    except subprocess.TimeoutExpired as exc:
        raise DawnGpuExecTimeout(f"nvidia-smi probe timed out: {exc}") from exc
    except (OSError, UnicodeDecodeError) as exc:
        raise DawnGpuExecError(f"nvidia-smi probe failed: {exc}") from exc
    names = [line.strip() for line in result.stdout.splitlines() if line.strip()] if result.returncode == 0 else []
    if result.returncode != 0:
        _fail(f"nvidia-smi exited with code {result.returncode}")
    if len(names) != expected_count or any(_gpu_name(name) != _gpu_name(expected_model) for name in names):
        _fail(f"GPU inventory does not match {expected_model!r} x{expected_count}")


def _assign_windows_job(proc: subprocess.Popen[Any]) -> Any:
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes, kernel32.CreateJobObjectW.restype = [wintypes.LPVOID, wintypes.LPCWSTR], wintypes.HANDLE
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    job = kernel32.CreateJobObjectW(None, None)
    if job and kernel32.AssignProcessToJobObject(job, wintypes.HANDLE(int(proc._handle))):
        return kernel32, job
    error = ctypes.get_last_error()
    if job:
        kernel32.CloseHandle(job)
    raise ctypes.WinError(error)


def _terminate_group(proc: subprocess.Popen[Any], job: Any) -> None:
    if job is not None:
        job[0].TerminateJobObject(job[1], 1)
    elif os.name != "nt":
        with suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
    if proc.poll() is None:
        with suppress(OSError):
            proc.kill()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def _limit_seconds(operator_limit: Any, duration_hours: int) -> float:
    try:
        limit = float(operator_limit) if type(operator_limit) in (int, float) else -1.0
    except OverflowError:
        limit = -1.0
    if not math.isfinite(limit) or limit <= 0:
        _fail("max seconds must be a finite positive number")
    return min(limit, float(duration_hours) * 3600.0)


def _remaining(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise DawnGpuExecTimeout("effective time limit exceeded")
    return left


def _stopped(stop: Path | None) -> bool:
    return bool(stop and stop.exists())


def _write_json_atomic(path: Path, payload: Any) -> None:
    data = (json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2) + "\n").encode("utf-8")
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_bytes(data)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _load_metrics(path: Path) -> dict[str, int | float]:
    try:
        metrics = _read_json(path, "metrics.json")
    except DawnGpuExecError as exc:
        raise DawnGpuExecChildError(str(exc)) from exc
    if type(metrics) is not dict or not 1 <= len(metrics) <= 128:
        raise DawnGpuExecChildError("metrics.json must contain 1-128 metrics")
    for key, value in metrics.items():
        numeric = type(value) is float and math.isfinite(value) or (
            type(value) is int and -(2**63) <= value <= 2**63 - 1
        )
        if type(key) is not str or _METRIC_KEY.fullmatch(key) is None or not numeric:
            raise DawnGpuExecChildError("metrics.json contains invalid keys or values")
    return metrics


def execute_job(
    job_json: Path | str,
    experiment_dir: Path | str,
    output_root: Path | str,
    max_seconds: float,
    *,
    stop_file: Path | str | None = None,
    gpu_probe: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Run one verified claimed job and return its submit-ready report fragment."""
    started, probe = time.monotonic(), gpu_probe or _probe_gpu
    experiment = _experiment_dir(experiment_dir)
    output = _output_root(output_root, experiment)
    job = _validate_job(_read_json(job_json, "job snapshot"))
    deadline = started + _limit_seconds(max_seconds, job["duration_hours"])
    stop: Path | None = None
    if stop_file is not None:
        try:
            stop = Path(stop_file).expanduser().resolve(strict=False)
        except (OSError, RuntimeError, ValueError) as exc:
            raise DawnGpuExecError(f"stop file path is invalid: {exc}") from exc
        if not stop.parent.is_dir():
            _fail("stop file parent must exist")
        if stop == experiment or experiment in stop.parents or stop == output or output in stop.parents:
            _fail("stop file must stay outside experiment and output directories")
    _remaining(deadline)
    if _stopped(stop):
        raise DawnGpuExecStopped("execution stopped externally")
    checkpoint, entrypoint = _verify_deployment(experiment, job, deadline, stop)
    left = _remaining(deadline)
    if probe is _probe_gpu:
        probe(job["gpu_model"], job["gpu_count"], timeout=min(10.0, left))
    else:
        probe(job["gpu_model"], job["gpu_count"])
    _remaining(deadline)
    try:
        os.mkdir(output)
    except FileExistsError as exc:
        raise DawnGpuExecError("output root already exists; replay refused") from exc
    except OSError as exc:
        raise DawnGpuExecError(f"cannot create output root: {exc}") from exc
    input_payload = {
        "schema": INPUT_SCHEMA, "teamId": job["team_id"], "jobId": job["job_id"],
        "experimentId": job["experiment_id"], "experimentRevision": job["experiment_revision"],
        "specHash": job["spec_hash"], "quoteDigest": job["quote_digest"], "codeCommit": job["code_commit"],
        "seed": job["seed"], "dataVersion": job["data_version"], "baseCheckpointHash": job["base_checkpoint_hash"],
        "image": job["image"], "gpuModel": job["gpu_model"], "gpuCount": job["gpu_count"],
    }
    input_path, result_dir, log_path = output / "input.json", output / "result", output / LOG_NAME
    try:
        _write_json_atomic(input_path, input_payload)
        result_dir.mkdir()
    except OSError as exc:
        raise DawnGpuExecError(f"cannot prepare output root: {exc}") from exc
    if _stopped(stop):
        raise DawnGpuExecStopped("execution stopped externally")
    left = _remaining(deadline)
    command = [
        sys.executable, "-E", "-B", "-X", "utf8", str(entrypoint), "--input", str(input_path),
        "--output-dir", str(result_dir), "--checkpoint", str(checkpoint), "--max-seconds", f"{left:.6f}",
    ]
    options: dict[str, Any] = {"cwd": str(result_dir), "stdin": subprocess.DEVNULL, "env": _safe_env()}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    else:
        options["start_new_session"] = True
    proc: subprocess.Popen[Any] | None = None
    job_object: Any = None
    try:
        with log_path.open("xb") as log_handle:
            proc = subprocess.Popen(command, stdout=log_handle, stderr=subprocess.STDOUT, **options)
        try:
            job_object = _assign_windows_job(proc)
        except OSError as exc:
            raise DawnGpuExecChildError(f"cannot contain child process group: {exc}") from exc
        while not _stopped(stop):
            left = _remaining(deadline)
            if proc.poll() is not None:
                break
            time.sleep(min(0.05, left))
        else:
            raise DawnGpuExecStopped("execution stopped externally")
        if proc.returncode != 0:
            raise DawnGpuExecChildError(f"run_dawn.py exited with code {proc.returncode}")
    except OSError as exc:
        raise DawnGpuExecChildError(f"cannot start run_dawn.py: {exc}") from exc
    finally:
        if proc is not None:
            _terminate_group(proc, job_object)
            if job_object is not None:
                job_object[0].CloseHandle(job_object[1])
    if _stopped(stop):
        raise DawnGpuExecStopped("execution stopped externally")
    _remaining(deadline)
    if not result_dir.is_dir() or _is_reparse(result_dir):
        raise DawnGpuExecChildError("result directory is missing")
    metrics = _load_metrics(result_dir / "metrics.json")
    try:
        checkpoint_hash = _sha256_file(
            result_dir / "checkpoint.pt", nonempty=True, deadline=deadline, stop=stop
        )
    except (DawnGpuExecTimeout, DawnGpuExecStopped):
        raise
    except DawnGpuExecError as exc:
        raise DawnGpuExecChildError(f"checkpoint invalid: {exc}") from exc
    try:
        log_hash = _sha256_file(log_path, deadline=deadline, stop=stop)
    except (DawnGpuExecTimeout, DawnGpuExecStopped):
        raise
    except DawnGpuExecError as exc:
        raise DawnGpuExecChildError(f"execution log invalid: {exc}") from exc
    report = {
        "specHash": job["spec_hash"], "quoteDigest": job["quote_digest"],
        "checkpointHash": checkpoint_hash, "logHash": log_hash, "metrics": metrics,
    }
    _remaining(deadline)
    if _stopped(stop):
        raise DawnGpuExecStopped("execution stopped externally")
    try:
        _write_json_atomic(output / REPORT_NAME, report)
    except OSError as exc:
        raise DawnGpuExecChildError(f"cannot write report: {exc}") from exc
    return report


def main(argv: Sequence[str] | None = None, *, gpu_probe: Callable[..., Any] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job-json", required=True, type=Path)
    parser.add_argument("--experiment-dir", required=True, type=Path)
    parser.add_argument("--output-root", required=True, type=Path)
    parser.add_argument("--max-seconds", required=True, type=float)
    parser.add_argument("--stop-file", type=Path)
    args = parser.parse_args(argv)
    try:
        report = execute_job(
            args.job_json, args.experiment_dir, args.output_root, args.max_seconds,
            stop_file=args.stop_file, gpu_probe=gpu_probe,
        )
    except DawnGpuExecError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return exc.exit_code
    sys.stdout.write(json.dumps(report, ensure_ascii=False, allow_nan=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
