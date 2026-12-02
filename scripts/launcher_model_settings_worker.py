"""Private stdio model settings worker owned by the Electron Launcher."""

from __future__ import annotations

import argparse
from concurrent.futures import Future, ThreadPoolExecutor, wait
import json
import os
from pathlib import Path
from queue import Full, Queue
import re
import sys
from threading import BoundedSemaphore, Event, Lock, Thread
from typing import Any, BinaryIO


_INPUT_BYTES = 2 * 1024 * 1024
_OUTPUT_BYTES = 8 * 1024 * 1024
_MAX_IN_FLIGHT = 8
_MAX_PROBES = 4
_REPLY_DRAIN_SECONDS = 0.25
_ID = re.compile(r"[A-Za-z0-9_-]{1,96}")
_PROBE_ACTIONS = {"discoverProvider", "testLlm", "testDecisionModel", "checkModelCapabilities"}


def _error(request_id: str | None, status: int, message: str) -> dict[str, Any]:
    return {
        "id": request_id,
        "ok": False,
        "error": {"code": f"LAUNCHER_IPC_HTTP_{status}", "message": message},
    }


def _reject_constant(_value: str) -> None:
    raise ValueError("Non-JSON value")


def _operation_failure(request_id: str | None, lane: str | None) -> dict[str, Any]:
    if lane == "apply":
        return _error(request_id, 500, "Model settings save result is unknown. Reload model settings before retrying.")
    return _error(request_id, 500, "Model settings action failed")


def _serve(reader: BinaryIO, writer: BinaryIO) -> None:
    from fastapi import HTTPException
    from pydantic import ValidationError

    from core.launcher.model_settings import ModelSettingsRequest, launcher_model_settings

    available = BoundedSemaphore(_MAX_IN_FLIGHT)
    available_probes = BoundedSemaphore(_MAX_PROBES)
    admission = Lock()
    closing = Event()
    output_failed = Event()
    output_drained = Event()
    replies: Queue[tuple[dict[str, Any], str | None] | None] = Queue(maxsize=_MAX_IN_FLIGHT)
    probes = ThreadPoolExecutor(max_workers=_MAX_PROBES, thread_name_prefix="model-settings-probe")
    local_actions = ThreadPoolExecutor(max_workers=1, thread_name_prefix="model-settings-local")
    accepted_applies: set[Future[None]] = set()

    def stop_receiving() -> None:
        with admission:
            closing.set()

    def release_slot(lane: str | None) -> None:
        if lane == "probe":
            available_probes.release()
        if lane is not None:
            available.release()

    def reply(result: dict[str, Any], lane: str | None = None) -> None:
        if not output_failed.is_set() and (lane == "apply" or not closing.is_set()):
            try:
                replies.put_nowait((result, lane))
                return
            except Full:
                output_failed.set()
                stop_receiving()
        release_slot(lane)

    def write_reply(result: dict[str, Any], lane: str | None) -> None:
        try:
            frame = json.dumps(result, ensure_ascii=True, allow_nan=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError, RecursionError):
            frame = b""
        if not frame or len(frame) + 1 > _OUTPUT_BYTES:
            frame = json.dumps(
                _operation_failure(result["id"], lane),
                separators=(",", ":"),
            ).encode("utf-8")
        writer.write(frame + b"\n")
        writer.flush()

    def write_responses() -> None:
        try:
            while (entry := replies.get()) is not None:
                result, lane = entry
                write_reply(result, lane)
                release_slot(lane)
        except OSError:
            output_failed.set()
            stop_receiving()
        finally:
            output_drained.set()

    def handle(request_id: str, payload: Any, lane: str) -> None:
        if closing.is_set() and lane != "apply":
            release_slot(lane)
            return
        try:
            request = ModelSettingsRequest.model_validate(payload)
            result = launcher_model_settings(request)
            response = {"id": request_id, "ok": True, "payload": result}
        except ValidationError:
            response = _error(request_id, 422, "Invalid model settings request")
        except HTTPException as exc:
            if lane == "apply" and exc.status_code >= 500:
                response = _operation_failure(request_id, lane)
            elif isinstance(exc.detail, dict):
                try:
                    message = json.dumps(exc.detail, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                    response = _error(request_id, exc.status_code, message)
                except (TypeError, ValueError, RecursionError):
                    response = _operation_failure(request_id, lane)
            else:
                message = exc.detail if isinstance(exc.detail, str) else "Model settings action failed"
                response = _error(request_id, exc.status_code, message)
        except Exception:
            response = _operation_failure(request_id, lane)
        reply(response, lane)

    def read_requests() -> None:
        try:
            while not closing.is_set():
                line = reader.readline(_INPUT_BYTES + 1)
                if not line:
                    return
                if not line.endswith(b"\n"):
                    while line and not line.endswith(b"\n") and not closing.is_set():
                        line = reader.readline(64 * 1024)
                    if not line:
                        return
                    reply(_error(None, 413, "Model settings request is too large"))
                    continue
                if len(line) > _INPUT_BYTES:
                    reply(_error(None, 413, "Model settings request is too large"))
                    continue
                try:
                    request = json.loads(line.decode("utf-8"), parse_constant=_reject_constant)
                except (ValueError, RecursionError):
                    reply(_error(None, 422, "Invalid model settings request"))
                    continue
                request_id = request.get("id") if isinstance(request, dict) else None
                if not isinstance(request_id, str) or not _ID.fullmatch(request_id):
                    reply(_error(None, 422, "Invalid model settings request"))
                    continue
                if request.keys() != {"id", "payload"}:
                    reply(_error(request_id, 422, "Invalid model settings request"))
                    continue
                payload = request["payload"]
                action = payload.get("action") if isinstance(payload, dict) else None
                lane = "probe" if isinstance(action, str) and action in _PROBE_ACTIONS else (
                    "apply" if action == "apply" else "local"
                )
                executor = probes if lane == "probe" else local_actions
                with admission:
                    if closing.is_set():
                        return
                    if available.acquire(blocking=False):
                        if lane == "probe" and not available_probes.acquire(blocking=False):
                            available.release()
                        else:
                            future = executor.submit(handle, request_id, payload, lane)
                            if lane == "apply":
                                # A local draft edit can replace a pending key.
                                # It shares this lane with the file and key write.
                                completed = {item for item in accepted_applies if item.done()}
                                accepted_applies.difference_update(completed)
                                accepted_applies.add(future)
                            continue
                reply(_error(request_id, 429, "Model settings worker is busy"))
        finally:
            stop_receiving()

    Thread(target=write_responses, name="model-settings-output", daemon=True).start()
    Thread(target=read_requests, name="model-settings-input", daemon=True).start()
    closing.wait()
    # Accepted applies include credential persistence after the atomic TOML
    # write. Finish that lane even if the reply pipe has closed. Neither
    # network probes nor a stalled reader may block the worker's exit.
    wait(accepted_applies)
    if not output_failed.is_set():
        try:
            replies.put_nowait(None)
        except Full:
            return
        output_drained.wait(_REPLY_DRAIN_SECONDS)


def main() -> int:
    # Keep a private protocol handle. Redirect the original descriptors before
    # application imports so neither printing nor native diagnostics reach IPC.
    writer = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    with open(os.devnull, "wb") as sink:
        os.dup2(sink.fileno(), sys.stdout.fileno())
        if sys.stderr is not None:
            os.dup2(sink.fileno(), sys.stderr.fileno())

    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    args = parser.parse_args()
    if not args.workspace.is_absolute() or not args.config.is_absolute():
        return 2
    workspace = args.workspace.resolve()
    os.chdir(workspace)
    sys.path.insert(0, str(workspace))
    os.environ["VIBELUTION_CONFIG_PATH"] = str(args.config.resolve())
    os.environ.pop("VIBELUTION_PROCESS_ROLE", None)
    os.environ.pop("VIBELUTION_ASSISTANT_NATIVE_ROOT", None)
    _serve(sys.stdin.buffer, writer)
    return 0


if __name__ == "__main__":
    try:
        status = main()
    except Exception:
        status = 1
    os._exit(status)
