"""Persistent task broker for interactive CLI Agent terminal sessions."""

from __future__ import annotations

import hashlib
import json
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from core.infrastructure.file_lock import cross_process_file_lock

from . import cli_agent_protocols as protocols
from . import cli_agent_service
from . import runtime_task_registry as task_registry
from vibelution_storage import resolve_project_runtime_home


PROJECT_ROOT = cli_agent_service.PROJECT_ROOT
TASK_STATE_DIR = resolve_project_runtime_home(PROJECT_ROOT) / "cli_agents" / "tasks"
MAX_TASK_OUTPUT_CHARS = 180_000
WATCH_INTERVAL_SECONDS = 1.0
# The watchdog reconciles the active-task index from a full directory scan
# once per minute; every other tick reads only index-listed active tasks.
_RECONCILE_EVERY_TICKS = 60
_RESULT_RETRY_BASE_SECONDS = 5.0
_RESULT_RETRY_MAX_SECONDS = 300.0

ACTIVE_STATUSES = {"queued", "sent", "running"}
TERMINAL_CLOSED_STATUSES = {"closed", "stopped", "exited", "stale"}

_TASK_LOCK = threading.RLock()
# Recoverable delivery intents, backed by each task's resultDeliveryState.
# Access and removal share _TASK_LOCK with parent-stop notification sealing.
_PENDING_FINALIZATIONS: dict[str, str] = {}
_WATCHER_STARTED = False
_WATCH_MTIME_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_STORE_CACHE: dict[str, task_registry.RuntimeTaskStore] = {}
_STORE_CACHE_LOCK = threading.Lock()


def _task_store() -> task_registry.RuntimeTaskStore:
    """Store rooted at the current ``TASK_STATE_DIR`` (tests repoint it)."""

    root = str(TASK_STATE_DIR)
    with _STORE_CACHE_LOCK:
        store = _STORE_CACHE.get(root)
        if store is None:
            store = task_registry.RuntimeTaskStore(root)
            _STORE_CACHE[root] = store
        return store


def _request_task_id(client_request_id: str) -> str:
    if not isinstance(client_request_id, str) or not client_request_id.strip() or len(client_request_id) > 512:
        raise ValueError("Invalid CLI task request id")
    return "cli-request-" + hashlib.sha256(client_request_id.encode()).hexdigest()


def read_cli_agent_task_for_request(client_request_id: str) -> dict[str, Any]:
    """Read the original durable task; never dispatch input during recovery."""
    return _read_task_state(_request_task_id(client_request_id))


def submit_cli_agent_task(
    *, terminal_session: dict[str, Any], task: str, timeout_seconds: int,
    output_limit: int, source: str = "tool_call", client_request_id: str | None = None,
) -> dict[str, Any]:
    arguments = dict(terminal_session=terminal_session, task=task, timeout_seconds=timeout_seconds,
                     output_limit=output_limit, source=source)
    if client_request_id is None:
        return _submit_cli_agent_task(**arguments)
    task_id = _request_task_id(client_request_id)
    fingerprint = hashlib.sha256(json.dumps({
        "terminalSessionId": terminal_session.get("terminalSessionId"),
        "sourceSessionId": terminal_session.get("sourceSessionId"),
        "task": str(task or "").strip(), "source": source,
        "timeoutSeconds": timeout_seconds, "outputLimit": output_limit,
    }, sort_keys=True, ensure_ascii=True).encode()).hexdigest()
    with cross_process_file_lock(_task_store().task_state_path(task_id).with_suffix(".admission")):
        previous = _read_task_state(task_id)
        if previous:
            if previous.get("requestFingerprint") != fingerprint:
                return _error_result("CLI_AGENT_TASK_REQUEST_CONFLICT", "Request id is already bound to another task.")
            return _public_task_result(previous, terminal_session=terminal_session)
        return _submit_cli_agent_task(**arguments, request_identity={
            "taskId": task_id, "clientRequestId": client_request_id, "requestFingerprint": fingerprint,
        })


def _submit_cli_agent_task(
    *,
    terminal_session: dict[str, Any],
    task: str,
    timeout_seconds: int,
    output_limit: int,
    source: str = "tool_call",
    request_identity: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Send one logical task to a persistent terminal, respecting adapter+cwd task locks."""

    normalized_task = str(task or "").strip()
    terminal_session_id = str(terminal_session.get("terminalSessionId") or "").strip()
    adapter_id = cli_agent_service._normalize_id(terminal_session.get("adapterId") or terminal_session.get("agentType") or "")
    if not terminal_session_id:
        return _error_result("MISSING_TERMINAL_SESSION", "CLI Agent terminal session id is missing.", adapter_id=adapter_id)
    if not normalized_task:
        return _error_result("MISSING_TASK", "cli_agent_run_tool requires a non-empty task.", adapter_id=adapter_id)
    unavailable = _terminal_unavailable_result(
        terminal_session=terminal_session,
        task=normalized_task,
        timeout_seconds=timeout_seconds,
        output_limit=output_limit,
    )
    if unavailable:
        return unavailable

    _ensure_watcher_started()
    timeout = cli_agent_service._clamp_int(timeout_seconds, cli_agent_service.DEFAULT_TIMEOUT_SECONDS, 1, cli_agent_service.MAX_TIMEOUT_SECONDS)
    output_chars = cli_agent_service._clamp_int(output_limit, cli_agent_service.DEFAULT_OUTPUT_LIMIT, 1000, cli_agent_service.MAX_OUTPUT_LIMIT)
    now = _now_iso()
    with _TASK_LOCK:
        active = _active_task_for_terminal(terminal_session_id)
        if active:
            return _public_task_result(
                active,
                code="CLI_AGENT_TASK_LOCKED",
                message="同一 CLI Agent 终端已有任务在运行，请等待该任务完成或超时后再发送新任务。",
                terminal_session=terminal_session,
                output_limit=output_chars,
            )

        task_state = _initial_task_state(
            terminal_session=terminal_session,
            task=normalized_task,
            timeout_seconds=timeout,
            output_limit=output_chars,
            source=source,
            created_at=now,
            request_identity=request_identity,
        )
        # Registration goes through the unified runtime task registry: the
        # branchGeneration fencing stamp is mandatory there (missing session
        # stamps 0 instead of None), so late completions after a session
        # rewind can always be dropped deterministically.
        task_state = _task_store().register_task(task_state)

    payload = protocols.task_input_for_adapter(
        adapter_id,
        normalized_task,
        completion_marker=str(task_state.get("completionMarker") or ""),
    )
    with _TASK_LOCK:
        task_state = _read_task_state(str(task_state.get("taskId") or "")) or task_state
        task_state["sentInput"] = payload
        _write_task_state(task_state)
    try:
        from . import cli_agent_terminal_service

        if source == "pa_management":
            cli_agent_terminal_service.write_bound_codex_task_input(terminal_session, payload)
        else:
            cli_agent_terminal_service.write_cli_agent_terminal_input(terminal_session_id, payload)
    except Exception as exc:
        with _TASK_LOCK:
            task_state = _read_task_state(str(task_state.get("taskId") or "")) or task_state
            task_state["status"] = "failed"
            task_state["code"] = "CLI_AGENT_TASK_SEND_FAILED"
            task_state["message"] = str(exc)
            task_state["completedAt"] = _now_iso()
            task_state["updatedAt"] = task_state["completedAt"]
            _persist_task_for_finalization(task_state)
        _finalize_task_result(task_state, reason="send_failed")
        return _public_task_result(task_state, terminal_session=terminal_session, output_limit=output_chars)

    with _TASK_LOCK:
        task_state = _read_task_state(str(task_state.get("taskId") or "")) or task_state
        task_state.setdefault("sentAt", _now_iso())
        # The reader can publish progress or settle the task while input is
        # being written. An acknowledgement must not reopen that newer state.
        if task_state.get("status") == "queued":
            task_state["status"] = "sent"
            task_state["code"] = "CLI_AGENT_TASK_SENT"
            task_state["sentAt"] = _now_iso()
            task_state["updatedAt"] = task_state["sentAt"]
        _write_task_state(task_state)
    return _public_task_result(task_state, terminal_session=terminal_session, output_limit=output_chars)


def ingest_terminal_output(terminal_session: dict[str, Any], chunk: str) -> None:
    """Feed output chunks from a terminal runtime into the active task parser."""

    terminal_session_id = str(terminal_session.get("terminalSessionId") or "").strip()
    if not terminal_session_id or not str(chunk or ""):
        return
    finalized: dict[str, Any] | None = None
    with _TASK_LOCK:
        task_state = _active_task_for_terminal(terminal_session_id)
        if not task_state or not _same_terminal_generation(task_state, terminal_session):
            return
        adapter_id = str(task_state.get("adapterId") or terminal_session.get("adapterId") or "").strip()
        task_state["status"] = "running"
        task_state["updatedAt"] = _now_iso()
        task_state["lastOutputAt"] = task_state["updatedAt"]
        task_state["output"] = _bounded_output(str(task_state.get("output") or "") + str(chunk or ""))
        _capture_terminal_screen(task_state, terminal_session)
        marker = str(task_state.get("completionMarker") or "")
        if adapter_id == "codex_code" and terminal_session.get("transport") in {"conpty", "posix-pty"}:
            # ConPTY emits cursor moves and redraws, not a linear transcript.
            answer = protocols.codex_screen_answer(str(task_state.get("screenTextDelta") or ""), marker)
            detected = "completed" if answer is not None else ""
            if answer is not None:
                task_state["screenAnswer"] = cli_agent_service._clip(
                    answer, int(task_state.get("outputLimit") or cli_agent_service.DEFAULT_OUTPUT_LIMIT),
                )
        else:
            detected = protocols.detect_task_status(adapter_id, task_state["output"], completion_marker=marker)
        if detected:
            _complete_task_state(
                task_state,
                status=detected,
                code="CLI_AGENT_TASK_FAILED" if detected == "failed" else "CLI_AGENT_TASK_COMPLETED",
                reason="protocol_pattern",
            )
            finalized = dict(task_state)
        if finalized:
            _persist_task_for_finalization(task_state)
        else:
            segments = protocols.split_semantic_segments(adapter_id, _task_parse_text(task_state))
            task_state["segments"] = segments[-50:]
            _write_task_state(task_state)
    if finalized:
        _finalize_task_result(finalized, reason="protocol_pattern")


def mark_terminal_closed(terminal_session: dict[str, Any], *, status: str = "exited") -> None:
    """Fail any active task attached to a terminal that closed before task completion."""

    terminal_session_id = str(terminal_session.get("terminalSessionId") or "").strip()
    if not terminal_session_id:
        return
    finalized: dict[str, Any] | None = None
    with _TASK_LOCK:
        task_state = _active_task_for_terminal(terminal_session_id)
        if not task_state or not _same_terminal_generation(task_state, terminal_session):
            return
        _complete_task_state(
            task_state,
            status="failed",
            code="CLI_AGENT_TERMINAL_CLOSED",
            reason=str(status or "exited"),
        )
        _persist_task_for_finalization(task_state)
        finalized = dict(task_state)
    _finalize_task_result(finalized, reason=str(status or "terminal_closed"))


def active_cli_agent_task_for_terminal(terminal_session_id: str) -> dict[str, Any]:
    with _TASK_LOCK:
        return _active_task_for_terminal(terminal_session_id)


def task_state_path(task_id: str) -> Path:
    return _task_store().task_state_path(task_id)


def seal_cli_agent_task_notifications(
    owner_session_depths: dict[str, int], *, turn_id: str, cascaded_from: str,
) -> list[dict[str, Any]]:
    """Seal active CLI tasks owned by the stopped native Session subtree."""
    owners = {str(owner).strip(): depth for owner, depth in owner_session_depths.items() if str(owner).strip()}
    if not owners:
        return []
    report: list[dict[str, Any]] = []
    with _TASK_LOCK:
        store = _task_store()
        candidates = {str(task.get("taskId") or ""): task for task in store.active_task_states()}
        for task_id, owner in _PENDING_FINALIZATIONS.items():
            if owner in owners and task_id not in candidates:
                task = store.load_state(task_id)
                if task:
                    candidates[task_id] = task
        for task_id, task in candidates.items():
            owner = str(task.get("sourceSessionId") or "").strip()
            if (
                owner not in owners or task.get("kind") != task_registry.KIND_CLI_AGENT
                or (task.get("status") not in ACTIVE_STATUSES and task_id not in _PENDING_FINALIZATIONS)
            ):
                continue
            task_id = str(task.get("taskId") or "").strip()
            entry = {"taskId": task_id, "kind": task_registry.KIND_CLI_AGENT,
                     "cascadeDepth": owners[owner], "stopResult": "", "sealed": False, "error": ""}
            try:
                sealed = store.seal_and_request_stop(
                    task_id, reason=task_registry.SEAL_REASON_PARENT_TURN_CANCELLED,
                    turn_id=turn_id, cascaded_from=cascaded_from, initiator="user",
                )
                if not sealed:
                    raise LookupError("CLI task disappeared before notification sealing")
                entry["sealed"] = bool(sealed.get("notificationSealed"))
                entry["stopResult"] = "stop_intent_recorded"
            except Exception as exc:
                entry["error"] = type(exc).__name__
            report.append(entry)
    return report


def _ensure_watcher_started() -> None:
    global _WATCHER_STARTED
    with _TASK_LOCK:
        if _WATCHER_STARTED:
            return
        _WATCHER_STARTED = True
    thread = threading.Thread(target=_watch_active_tasks, name="cli-agent-task-watchdog", daemon=True)
    thread.start()
    # Restart recovery: tasks left active by a previous process only get a
    # backgrounded stamp if the sweeper is running even when no new task is
    # submitted. Disabled threshold -> strict no-op.
    try:
        from . import runtime_task_auto_background

        runtime_task_auto_background.ensure_auto_background_sweeper()
    except Exception:
        pass


def _restore_pending_finalizations() -> None:
    # Only explicitly pending receipts are recoverable. Legacy terminal tasks
    # have no durable acknowledgement, so replaying them could wake/charge twice.
    for state in _task_store().iter_task_states():
        if _result_delivery_pending(state):
            _PENDING_FINALIZATIONS[str(state["taskId"])] = str(state.get("sourceSessionId") or "").strip()


def recover_pending_cli_agent_task_results_on_startup() -> dict[str, Any]:
    """Reconcile lost owners before a reopened terminal can accept new work."""
    from . import cli_agent_terminal_service as terminals

    states = _task_store().active_task_states()
    for previous in states:
        if previous.get("status") not in ACTIVE_STATUSES:
            continue
        try:
            terminal = terminals.get_cli_agent_terminal_session(previous["terminalSessionId"])
        except terminals.CliAgentTerminalError:
            terminal = {}
        if terminal.get("alive") and _same_terminal_generation(previous, terminal):
            continue
        with _TASK_LOCK:
            current = _read_task_state(previous["taskId"])
            if current.get("status") in ACTIVE_STATUSES:
                _complete_task_state(current, status="failed", code="CLI_AGENT_TERMINAL_UNCONFIRMED",
                                     reason="runtime_owner_lost")
                _persist_task_for_finalization(current)
    with _TASK_LOCK:
        _restore_pending_finalizations()
        count = len(_PENDING_FINALIZATIONS)
        active_count = sum(state.get("status") in ACTIVE_STATUSES for state in _task_store().active_task_states())
    if count or active_count:
        _ensure_watcher_started()
    return {"pendingResultCount": count, "activeTaskCount": active_count}


def _same_terminal_generation(task: dict[str, Any], terminal: dict[str, Any]) -> bool:
    generation = task.get("terminalProcessStartedAt")
    return not generation or generation == terminal.get("processStartedAt")


def _result_delivery_pending(state: dict[str, Any]) -> bool:
    return (
        state.get("kind") == task_registry.KIND_CLI_AGENT
        and task_registry.is_terminal_status(str(state.get("status") or ""))
        and state.get("resultDeliveryState") == "pending"
    )


def _watch_active_tasks() -> None:
    tick = 0
    while True:
        finalized: list[dict[str, Any]] = []
        with _TASK_LOCK:
            now = time.time()
            if tick % _RECONCILE_EVERY_TICKS == 0:
                # Full directory scan (heals index drift, adopts legacy
                # snapshots); every other tick reads only active tasks.
                _WATCH_MTIME_CACHE.clear()
                task_states = _task_store().reconcile_index()
                _restore_pending_finalizations()
            else:
                task_states = _task_store().active_task_states(mtime_cache=_WATCH_MTIME_CACHE)
            for task_state in task_states:
                if str(task_state.get("status") or "").strip().lower() not in ACTIVE_STATUSES:
                    continue
                status = _task_timeout_or_idle_status(task_state, now=now)
                if not status:
                    continue
                if status == "timeout":
                    _complete_task_state(
                        task_state,
                        status="timeout",
                        code="CLI_AGENT_TASK_TIMEOUT",
                        reason="timeout",
                    )
                else:
                    _complete_task_state(
                        task_state,
                        status="completed",
                        code="CLI_AGENT_TASK_COMPLETED",
                        reason="idle_completion",
                    )
                _persist_task_for_finalization(task_state)
                finalized.append(dict(task_state))
            queued_ids = {str(state.get("taskId") or "") for state in finalized}
            for task_id in list(_PENDING_FINALIZATIONS):
                if task_id in queued_ids:
                    continue
                state = _task_store().load_state(task_id)
                if not _result_delivery_pending(state):
                    _PENDING_FINALIZATIONS.pop(task_id, None)
                    continue
                next_attempt = _parse_iso_epoch(str(state.get("resultDeliveryNextAttemptAt") or ""))
                if next_attempt is None or next_attempt <= now:
                    finalized.append(state)
        for task_state in finalized:
            _finalize_task_result(task_state, reason=str(task_state.get("completionReason") or "watchdog"))
        tick += 1
        time.sleep(WATCH_INTERVAL_SECONDS)


def _task_timeout_or_idle_status(task_state: dict[str, Any], *, now: float) -> str:
    created_epoch = _parse_iso_epoch(str(task_state.get("createdAt") or ""))
    last_output_epoch = _parse_iso_epoch(str(task_state.get("lastOutputAt") or task_state.get("sentAt") or task_state.get("createdAt") or ""))
    timeout_seconds = cli_agent_service._clamp_int(
        task_state.get("timeoutSeconds"),
        cli_agent_service.DEFAULT_TIMEOUT_SECONDS,
        1,
        cli_agent_service.MAX_TIMEOUT_SECONDS,
    )
    if created_epoch is not None and now - created_epoch >= timeout_seconds:
        return "timeout"
    adapter_id = str(task_state.get("adapterId") or "").strip()
    protocol = protocols.protocol_for_adapter(adapter_id)
    if not str(task_state.get("output") or "").strip():
        return ""
    if protocol.marker_completion_required and not protocol.allow_idle_completion_with_marker:
        return ""
    if protocol.marker_completion_required and not _task_has_non_echo_output(task_state):
        return ""
    if created_epoch is not None and now - created_epoch < protocol.min_completion_seconds:
        return ""
    if last_output_epoch is not None and now - last_output_epoch >= protocol.idle_completion_seconds:
        return "completed"
    return ""


def _initial_task_state(
    *,
    terminal_session: dict[str, Any],
    task: str,
    timeout_seconds: int,
    output_limit: int,
    source: str,
    created_at: str,
    request_identity: dict[str, str] | None = None,
) -> dict[str, Any]:
    adapter_id = cli_agent_service._normalize_id(terminal_session.get("adapterId") or terminal_session.get("agentType") or "")
    terminal_session_id = str(terminal_session.get("terminalSessionId") or "").strip()
    task_id = (request_identity or {}).get("taskId") or _stable_task_id(terminal_session_id=terminal_session_id, task=task, created_at=created_at)
    protocol = protocols.protocol_for_adapter(adapter_id)
    completion_marker = protocols.completion_marker_for_task(task_id) if protocol.marker_completion_required else ""
    return {
        **(request_identity or {}),
        "schemaVersion": 1,
        "taskId": task_id,
        "status": "queued",
        "code": "CLI_AGENT_TASK_QUEUED",
        "source": str(source or "tool_call").strip() or "tool_call",
        "adapterId": adapter_id,
        "label": str(terminal_session.get("label") or adapter_id or "CLI Agent").strip(),
        "terminalSessionId": terminal_session_id,
        "terminalProcessStartedAt": terminal_session.get("processStartedAt"),
        "cliRunId": str(terminal_session.get("cliRunId") or "").strip(),
        "lockKey": str(terminal_session.get("lockKey") or "").strip(),
        "sourceSessionId": str(terminal_session.get("sourceSessionId") or "").strip(),
        "sourceMessageId": str(terminal_session.get("sourceMessageId") or "").strip(),
        "sourceRunId": str(terminal_session.get("sourceRunId") or "").strip(),
        "cliSessionId": str(terminal_session.get("cliSessionId") or "").strip(),
        "cwd": str(terminal_session.get("cwd") or "").strip(),
        "mode": str(terminal_session.get("mode") or "readonly").strip() or "readonly",
        "task": task,
        "taskHash": cli_agent_service._task_hash(task),
        "taskPreview": cli_agent_service._clip(task, 500),
        "completionMarker": completion_marker,
        "screenTextBaseline": str(terminal_session.get("screenText") or "").strip(),
        "screenText": "",
        "screenTextDelta": "",
        "timeoutSeconds": timeout_seconds,
        "outputLimit": output_limit,
        "output": "",
        "segments": [],
        "createdAt": created_at,
        "updatedAt": created_at,
    }


def _complete_task_state(task_state: dict[str, Any], *, status: str, code: str, reason: str) -> None:
    now = _now_iso()
    task_state["status"] = status
    task_state["code"] = code
    task_state["completionReason"] = reason
    task_state["completedAt"] = now
    task_state["updatedAt"] = now
    adapter_id = str(task_state.get("adapterId") or "").strip()
    answer = task_state.get("screenAnswer")
    if answer is None:
        segments = protocols.tail_semantic_segments(adapter_id, _task_parse_text(task_state))
    else:
        segments = [{"index": 0, "kind": "answer", "text": answer}] if answer else []
    task_state["resultSegments"] = segments
    task_state["resultSummary"] = protocols.summarize_segments(segments)


def _persist_task_for_finalization(task_state: dict[str, Any]) -> None:
    """Persist a terminal result and register its callback before releasing the lock."""
    task_state.setdefault("resultDeliveryState", "pending")
    _write_task_state(task_state)
    _PENDING_FINALIZATIONS[str(task_state["taskId"])] = str(task_state.get("sourceSessionId") or "").strip()


def _finalize_task_result(task_state: dict[str, Any], *, reason: str) -> None:
    task_id = str(task_state.get("taskId") or "").strip()
    if not task_id:
        return
    # A separate per-task delivery lock serializes callbacks across processes
    # without holding the task snapshot lock or _TASK_LOCK during Session I/O.
    delivery_lock = _task_store().task_state_path(task_id).with_suffix(".delivery")
    try:
        with cross_process_file_lock(delivery_lock, timeout=0):
            _deliver_task_result(task_state, reason=reason)
    except TimeoutError:
        # Another owner is delivering; its persisted pending/ack state wins.
        return
    except Exception as exc:
        # A snapshot write/read failure must not kill the recovery watchdog.
        # The durable pending intent remains available for a later attempt.
        cli_agent_service._record_event(
            "cli_agent.task.result_delivery_failed", outcome="failed",
            fields={"taskId": task_id, "errorType": type(exc).__name__},
        )


def _deliver_task_result(task_state: dict[str, Any], *, reason: str) -> None:
    store = _task_store()
    # A completion copy may predate a parent stop. Preserve durable stop/seal
    # facts while serializing its decision and save with the owner stop helper.
    with _TASK_LOCK:
        task_id = str(task_state.get("taskId") or "").strip()
        latest = store.load_state(task_id)
        if latest.get("resultDeliveryState") in {"delivered", "dropped", "not_required"}:
            _PENDING_FINALIZATIONS.pop(task_id, None)
            return
        next_attempt = _parse_iso_epoch(str(latest.get("resultDeliveryNextAttemptAt") or ""))
        if next_attempt is not None and next_attempt > time.time():
            return
        outcome = ""
        allowed = True

        def prepare(current: dict[str, Any]) -> dict[str, Any]:
            nonlocal allowed, outcome
            task_state.update({
                key: value for key, value in current.items()
                if key.startswith(("notificationSealed", "resultDelivery"))
                or key in {"cascadeStop", "stopInitiator", "stopRequestedAt"}
            })
            allowed = store.apply_completion_fencing(task_state)
            if allowed and bool(task_state.get("notificationSealed")):
                allowed = False
                outcome = "sealed_dropped"
                task_state.update({"notificationDropAuditedAt": _now_iso(),
                                   "notificationDropDecision": "dropped", "notificationDropReason": "sealed"})
            session_id = str(task_state.get("sourceSessionId") or "").strip()
            if not allowed:
                task_state["resultDeliveryState"] = "dropped"
            else:
                task_state["resultDeliveryState"] = "pending" if session_id else "not_required"
            if task_state["resultDeliveryState"] == "pending":
                attempts = int(task_state.get("resultDeliveryAttempts") or 0) + 1
                delay = min(_RESULT_RETRY_MAX_SECONDS, _RESULT_RETRY_BASE_SECONDS * (2 ** min(attempts - 1, 10)))
                task_state.update({
                    "resultDeliveryAttempts": attempts,
                    "resultDeliveryLastAttemptAt": _now_iso(),
                    "resultDeliveryNextAttemptAt": datetime.fromtimestamp(time.time() + delay, timezone.utc).isoformat(),
                })
            return task_state

        # Rewind fencing and parent-stop sealing remain independent reasons
        # to drop completion delivery; each leaves its existing audit fields.
        if store.update_task(task_id, prepare) is None:
            return
        if task_state["resultDeliveryState"] == "pending":
            _PENDING_FINALIZATIONS[task_id] = str(task_state.get("sourceSessionId") or "").strip()
        else:
            _PENDING_FINALIZATIONS.pop(task_id, None)
    # Session events and notification delivery must stay outside _TASK_LOCK.
    if not allowed:
        cli_agent_service._record_event(
            "cli_agent.task.result_fenced",
            outcome=outcome or "fenced_dropped",
            fields={
                "taskId": str(task_state.get("taskId") or ""),
                "terminalSessionId": str(task_state.get("terminalSessionId") or ""),
                "adapterId": str(task_state.get("adapterId") or ""),
                "completionReason": str(task_state.get("completionReason") or reason or ""),
                "fencingReason": str(task_state.get("fencingReason") or ""),
                "taskBranchGeneration": task_state.get("fencingTaskBranchGeneration"),
                "currentBranchGeneration": task_state.get("fencingCurrentBranchGeneration"),
                "notificationSealedReason": str(task_state.get("notificationSealedReason") or ""),
                "notificationSealedByTurnId": str(task_state.get("notificationSealedByTurnId") or ""),
            },
        )
        return
    session_id = str(task_state.get("sourceSessionId") or "").strip()
    cli_agent_service._record_event(
        "cli_agent.task.result_ready",
        outcome=str(task_state.get("status") or "completed").strip() or "completed",
        fields={
            "taskId": str(task_state.get("taskId") or ""),
            "terminalSessionId": str(task_state.get("terminalSessionId") or ""),
            "adapterId": str(task_state.get("adapterId") or ""),
            "completionReason": str(task_state.get("completionReason") or reason or ""),
            "resultSegmentCount": len(list(task_state.get("resultSegments") or [])),
            "fencingDecision": str(task_state.get("fencingDecision") or ""),
        },
    )
    if not session_id:
        return
    try:
        from . import session_service

        receipt = session_service.append_cli_agent_task_result_event(
            session_id,
            task_result=_public_task_result(task_state, output_limit=int(task_state.get("outputLimit") or cli_agent_service.DEFAULT_OUTPUT_LIMIT)),
            # Managed CLI work is continued by the PA subscription owner.
            # Keep its result in the source Journal without waking a second controller.
            wake_agent=task_state.get("source") != "pa_management",
            wake_reason=reason,
        )
        if not isinstance(receipt, dict):
            raise RuntimeError("CLI parent Session did not acknowledge the result")
        with _TASK_LOCK:
            store.update_task(task_id, lambda current: {
                **current, "resultDeliveryState": "delivered", "resultDeliveryAcknowledgedAt": _now_iso(),
                "resultDeliveryNextAttemptAt": "", "resultDeliveryLastErrorType": "",
            })
            _PENDING_FINALIZATIONS.pop(task_id, None)
    except Exception as exc:
        error_type = type(exc).__name__
        with _TASK_LOCK:
            store.update_task(task_id, lambda current: {**current, "resultDeliveryLastErrorType": error_type})
        cli_agent_service._record_event(
            "cli_agent.task.result_delivery_failed",
            outcome="failed",
            fields={
                "taskId": str(task_state.get("taskId") or ""),
                "terminalSessionId": str(task_state.get("terminalSessionId") or ""),
                "adapterId": str(task_state.get("adapterId") or ""),
                "errorType": error_type,
            },
        )


def _terminal_unavailable_result(
    *,
    terminal_session: dict[str, Any],
    task: str,
    timeout_seconds: int,
    output_limit: int,
) -> dict[str, Any]:
    if _terminal_can_accept_task(terminal_session):
        return {}
    adapter_id = cli_agent_service._normalize_id(terminal_session.get("adapterId") or terminal_session.get("agentType") or "")
    terminal_status = str(terminal_session.get("status") or "").strip().lower()
    interaction_state = str(terminal_session.get("interactionState") or "").strip().lower()
    user_closed = bool(terminal_session.get("userClosed")) or terminal_status == "closed" or interaction_state == "closed"
    public_status = "closed" if user_closed else "failed"
    code = "CLI_AGENT_TERMINAL_CLOSED" if user_closed else "CLI_AGENT_TERMINAL_NOT_RUNNING"
    reason = (
        str(terminal_session.get("stateReason") or terminal_session.get("closeReason") or "").strip()
        or terminal_status
        or interaction_state
        or "not_running"
    )
    if user_closed:
        message = "CLI Agent 终端已关闭，本次任务没有发送。"
    elif bool(terminal_session.get("canResume")):
        message = "CLI Agent 终端当前未运行，需要先恢复会话后才能发送任务。"
    else:
        message = "CLI Agent 终端当前不可输入，本次任务没有发送。"
    segment_text = "；".join(
        part
        for part in [
            message,
            f"终端状态：{terminal_status or 'unknown'}",
            f"交互状态：{interaction_state or 'unknown'}",
            f"原因：{reason}" if reason else "",
        ]
        if part
    )
    limit = cli_agent_service._clamp_int(output_limit, cli_agent_service.DEFAULT_OUTPUT_LIMIT, 1000, cli_agent_service.MAX_OUTPUT_LIMIT)
    return {
        "status": public_status,
        "semanticStatus": public_status,
        "internalStatus": "terminal_unavailable",
        "code": code,
        "message": message,
        "taskId": "",
        "agentType": adapter_id,
        "adapterId": adapter_id,
        "label": str(terminal_session.get("label") or adapter_id or "CLI Agent").strip(),
        "mode": str(terminal_session.get("mode") or "readonly").strip() or "readonly",
        "cwd": str(terminal_session.get("cwd") or "").strip(),
        "taskHash": cli_agent_service._task_hash(task),
        "taskPreview": cli_agent_service._clip(task, 500),
        "timeoutSeconds": cli_agent_service._clamp_int(
            timeout_seconds,
            cli_agent_service.DEFAULT_TIMEOUT_SECONDS,
            1,
            cli_agent_service.MAX_TIMEOUT_SECONDS,
        ),
        "terminalSessionId": str(terminal_session.get("terminalSessionId") or "").strip(),
        "cliRunId": str(terminal_session.get("cliRunId") or "").strip(),
        "lockKey": str(terminal_session.get("lockKey") or "").strip(),
        "cliSessionId": str(terminal_session.get("cliSessionId") or "").strip(),
        "sourceSessionId": str(terminal_session.get("sourceSessionId") or "").strip(),
        "sourceMessageId": str(terminal_session.get("sourceMessageId") or "").strip(),
        "sourceRunId": str(terminal_session.get("sourceRunId") or "").strip(),
        "createdAt": "",
        "sentAt": "",
        "completedAt": _now_iso(),
        "completionReason": reason,
        "terminalAlive": bool(terminal_session.get("alive")),
        "terminalStatus": terminal_status,
        "interactionState": str(terminal_session.get("interactionState") or "").strip(),
        "terminalReuse": bool(terminal_session.get("reusedActiveLock")),
        "canInput": bool(terminal_session.get("canInput")),
        "canResume": bool(terminal_session.get("canResume")),
        "canStart": bool(terminal_session.get("canStart")),
        "resumeAction": str(terminal_session.get("resumeAction") or "").strip(),
        "displayMode": str(terminal_session.get("displayMode") or "").strip(),
        "stateReason": reason,
        "tuiState": str(terminal_session.get("tuiState") or "").strip(),
        "resultSegments": [{"index": 0, "kind": "status", "text": segment_text}],
        "resultSource": "terminal_state",
        "parserConfidence": "high",
        "stdoutPreview": cli_agent_service._clip(segment_text, limit),
        "stderrPreview": "",
        "exitCode": None,
        "timedOut": False,
        "logPath": "",
    }


def _terminal_can_accept_task(terminal_session: dict[str, Any]) -> bool:
    if not isinstance(terminal_session, dict) or not str(terminal_session.get("terminalSessionId") or "").strip():
        return False
    status = str(terminal_session.get("status") or "").strip().lower()
    interaction_state = str(terminal_session.get("interactionState") or "").strip().lower()
    if bool(terminal_session.get("userClosed")) or status in TERMINAL_CLOSED_STATUSES or interaction_state in {"closed", "resumable", "history"}:
        return False
    if "canInput" in terminal_session and not bool(terminal_session.get("canInput")):
        return False
    if not bool(terminal_session.get("alive")):
        return False
    return True


def _public_task_result(
    task_state: dict[str, Any],
    *,
    code: str = "",
    message: str = "",
    terminal_session: dict[str, Any] | None = None,
    output_limit: int | None = None,
) -> dict[str, Any]:
    terminal = dict(terminal_session or {}) if isinstance(terminal_session, dict) else {}
    limit = int(output_limit or task_state.get("outputLimit") or cli_agent_service.DEFAULT_OUTPUT_LIMIT)
    adapter_id = str(task_state.get("adapterId") or terminal.get("adapterId") or "").strip()
    screen_answer = task_state.get("screenAnswer")
    if screen_answer is not None:
        segments = list(task_state.get("resultSegments") or [])
        stdout_preview = screen_answer
    else:
        parse_text = _task_parse_text(task_state)
        segments = list(task_state.get("resultSegments") or protocols.tail_semantic_segments(adapter_id, parse_text))
        stdout_preview = protocols.summarize_segments(segments) or protocols.remove_protocol_markers(protocols.strip_terminal_controls(parse_text))
    result_source = _task_result_source(task_state)
    public_status = _semantic_task_status(str(task_state.get("status") or "").strip(), code or str(task_state.get("code") or "").strip())
    result = {
        "status": public_status,
        "semanticStatus": public_status,
        "internalStatus": str(task_state.get("status") or "").strip() or "unknown",
        "code": code or str(task_state.get("code") or "").strip() or "CLI_AGENT_TASK",
        "message": message or str(task_state.get("message") or "").strip(),
        "taskId": str(task_state.get("taskId") or "").strip(),
        "agentType": adapter_id,
        "adapterId": adapter_id,
        "label": str(task_state.get("label") or terminal.get("label") or adapter_id or "CLI Agent").strip(),
        "mode": str(task_state.get("mode") or terminal.get("mode") or "readonly").strip() or "readonly",
        "cwd": str(task_state.get("cwd") or terminal.get("cwd") or "").strip(),
        "taskHash": str(task_state.get("taskHash") or "").strip(),
        "taskPreview": str(task_state.get("taskPreview") or "").strip(),
        "timeoutSeconds": task_state.get("timeoutSeconds"),
        "terminalSessionId": str(task_state.get("terminalSessionId") or terminal.get("terminalSessionId") or "").strip(),
        "cliRunId": str(task_state.get("cliRunId") or terminal.get("cliRunId") or "").strip(),
        "lockKey": str(task_state.get("lockKey") or terminal.get("lockKey") or "").strip(),
        "cliSessionId": str(task_state.get("cliSessionId") or terminal.get("cliSessionId") or "").strip(),
        "sourceSessionId": str(task_state.get("sourceSessionId") or "").strip(),
        "branchGeneration": task_state.get("branchGeneration"),
        "sourceMessageId": str(task_state.get("sourceMessageId") or "").strip(),
        "sourceRunId": str(task_state.get("sourceRunId") or "").strip(),
        "createdAt": str(task_state.get("createdAt") or "").strip(),
        "sentAt": str(task_state.get("sentAt") or "").strip(),
        "completedAt": str(task_state.get("completedAt") or "").strip(),
        "completionReason": str(task_state.get("completionReason") or "").strip(),
        "terminalAlive": bool(terminal.get("alive")),
        "terminalStatus": str(terminal.get("status") or "").strip(),
        "interactionState": str(terminal.get("interactionState") or "").strip(),
        "terminalReuse": bool(terminal.get("reusedActiveLock")),
        "canInput": bool(terminal.get("canInput")),
        "canResume": bool(terminal.get("canResume")),
        "canStart": bool(terminal.get("canStart")),
        "resumeAction": str(terminal.get("resumeAction") or "").strip(),
        "displayMode": str(terminal.get("displayMode") or "").strip(),
        "stateReason": str(terminal.get("stateReason") or "").strip(),
        "tuiState": str(terminal.get("tuiState") or "").strip(),
        "resultSegments": segments,
        "resultSource": result_source,
        "parserConfidence": _parser_confidence(task_state, result_source),
        "stdoutPreview": stdout_preview if screen_answer is not None else cli_agent_service._clip(stdout_preview, limit),
        "stderrPreview": "",
        "exitCode": None,
        "timedOut": str(task_state.get("status") or "").strip().lower() == "timeout",
        "logPath": _relative_to_project(task_state_path(str(task_state.get("taskId") or ""))),
    }
    return result


def _capture_terminal_screen(task_state: dict[str, Any], terminal_session: dict[str, Any]) -> None:
    screen_text = str(terminal_session.get("screenText") or "").strip()
    if not screen_text:
        return
    baseline = str(task_state.get("screenTextBaseline") or "").strip()
    delta = _screen_delta_text(screen_text, baseline)
    task_state["screenText"] = screen_text
    task_state["screenTextDelta"] = delta
    task_state["screenQuality"] = str(terminal_session.get("screenQuality") or "").strip()


def _task_parse_text(task_state: dict[str, Any]) -> str:
    for key in ("output", "screenTextDelta", "screenText"):
        raw_value = str(task_state.get(key) or "")
        value = protocols.remove_protocol_markers(protocols.strip_terminal_controls(raw_value)).strip()
        if value:
            return raw_value
    return ""


def _task_result_source(task_state: dict[str, Any]) -> str:
    if "screenAnswer" in task_state:
        return "codex_screen_answer"
    if protocols.remove_protocol_markers(protocols.strip_terminal_controls(str(task_state.get("output") or ""))).strip():
        return "terminal_output"
    if str(task_state.get("screenTextDelta") or "").strip():
        return "screen_delta"
    if str(task_state.get("screenText") or "").strip():
        return "screen_buffer"
    return "terminal_output"


def _task_has_non_echo_output(task_state: dict[str, Any]) -> bool:
    output = _normalize_echo_comparison_text(str(task_state.get("output") or ""))
    if not output:
        return False
    sent_input = _normalize_echo_comparison_text(str(task_state.get("sentInput") or ""))
    if sent_input and (output == sent_input or output in sent_input):
        return False
    task = _normalize_echo_comparison_text(str(task_state.get("task") or ""))
    if task and output == task:
        return False
    return True


def _normalize_echo_comparison_text(text: str) -> str:
    cleaned = protocols.remove_protocol_markers(protocols.strip_terminal_controls(str(text or "")))
    return " ".join(cleaned.split()).strip()


def _semantic_task_status(status: str, code: str) -> str:
    normalized = str(status or "").strip().lower()
    normalized_code = str(code or "").strip()
    if normalized_code == "CLI_AGENT_TASK_LOCKED":
        return "task_locked"
    if normalized in {"queued", "sent"}:
        return "task_sent"
    if normalized in {"completed", "failed", "timeout", "running", "error", "closed"}:
        return normalized
    return normalized or "unknown"


def _parser_confidence(task_state: dict[str, Any], result_source: str) -> str:
    reason = str(task_state.get("completionReason") or "").strip()
    if reason == "protocol_pattern":
        return "high"
    if result_source == "terminal_output":
        return "medium"
    if result_source.startswith("screen"):
        return "low"
    return "medium"


def _screen_delta_text(current: str, baseline: str) -> str:
    current_text = str(current or "").strip()
    baseline_text = str(baseline or "").strip()
    if not current_text or not baseline_text:
        return current_text
    if current_text.startswith(baseline_text):
        return current_text[len(baseline_text):].strip()
    current_lines = current_text.splitlines()
    baseline_lines = baseline_text.splitlines()
    index = 0
    max_common = min(len(current_lines), len(baseline_lines))
    while index < max_common and current_lines[index].strip() == baseline_lines[index].strip():
        index += 1
    delta = "\n".join(current_lines[index:]).strip()
    return delta or current_text


def _active_task_for_terminal(terminal_session_id: str) -> dict[str, Any]:
    normalized = str(terminal_session_id or "").strip()
    if not normalized:
        return {}
    # Index-driven: only currently active tasks are read, never the full
    # task directory (which keeps complete task history).
    candidates = [
        task
        for task in _task_store().active_task_states()
        if str(task.get("terminalSessionId") or "").strip() == normalized
        and str(task.get("status") or "").strip().lower() in ACTIVE_STATUSES
    ]
    if not candidates:
        return {}
    candidates.sort(
        key=lambda item: _parse_iso_epoch(str(item.get("updatedAt") or item.get("createdAt") or "")) or 0.0,
        reverse=True,
    )
    return dict(candidates[0])


def _iter_task_states() -> list[dict[str, Any]]:
    return _task_store().iter_task_states()


def _read_task_state(task_id: str) -> dict[str, Any]:
    return _task_store().load_state(task_id)


def _write_task_state(task_state: dict[str, Any]) -> None:
    _task_store().save_state(task_state)


def _bounded_output(text: str) -> str:
    value = str(text or "")
    if len(value) <= MAX_TASK_OUTPUT_CHARS:
        return value
    return value[-MAX_TASK_OUTPUT_CHARS:]


def _stable_task_id(*, terminal_session_id: str, task: str, created_at: str) -> str:
    basis = "\n".join([str(terminal_session_id or ""), cli_agent_service._task_hash(task), str(created_at or ""), uuid.uuid4().hex[:8]])
    return f"cli-task-{hashlib.sha256(basis.encode('utf-8', errors='replace')).hexdigest()[:16]}"


def _error_result(code: str, message: str, *, adapter_id: str = "") -> dict[str, Any]:
    return {
        "status": "error",
        "semanticStatus": "error",
        "internalStatus": "error",
        "code": code,
        "message": message,
        "agentType": adapter_id,
        "adapterId": adapter_id,
    }


def _parse_iso_epoch(value: str) -> float | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _relative_to_project(path: Path) -> str:
    try:
        return path.resolve().relative_to(Path(PROJECT_ROOT).resolve()).as_posix()
    except ValueError:
        return str(path)
