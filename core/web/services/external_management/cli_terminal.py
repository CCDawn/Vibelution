"""Project-side PA bridge to the existing CLI terminal and task owners."""
from __future__ import annotations

from pathlib import Path

from .cli_terminal_contracts import CLI_AGENT_TYPE
from .store import digest


def _owners(gateway, source_session_id):
    from core.web.services import cli_agent_task_kernel as tasks
    from core.web.services import cli_agent_terminal_service as terminals
    from .service import ManagementError

    if any(Path(owner.PROJECT_ROOT).resolve() != gateway.project_root for owner in (terminals, tasks)):
        raise ManagementError("TARGET_BINDING_CHANGED", 409)
    gateway.read_session(source_session_id)
    return terminals, tasks


def _target(terminals, source_session_id, terminal_session_id, *, content=False):
    from .service import ManagementError

    try:
        raw = terminals.get_cli_agent_terminal_session(
            terminal_session_id, include_transcript_tail=content, expected_source_session_id=source_session_id,
        )
    except terminals.CliAgentTerminalError as exc:
        if exc.code in {"TERMINAL_SESSION_NOT_FOUND", "TERMINAL_SOURCE_CONFLICT"}:
            raise ManagementError("CLI_TERMINAL_NOT_FOUND", 404) from None
        raise
    if (raw.get("terminalSessionId"), raw.get("sourceSessionId"), raw.get("adapterId")) != (
            terminal_session_id, source_session_id, CLI_AGENT_TYPE):
        raise ManagementError("CLI_TERMINAL_NOT_FOUND", 404)
    return raw


def _identity(raw):
    return {key: raw[key] for key in ("sourceSessionId", "terminalSessionId", "mode", "status", "alive")} | {
        "agentType": CLI_AGENT_TYPE}


def _matched_task(task, *, source, terminal, request_key):
    return bool(task and (task.get("sourceSessionId"), task.get("terminalSessionId"), task.get("adapterId"),
                          task.get("clientRequestId"), task.get("source"))
                == (source, terminal, CLI_AGENT_TYPE, request_key, "pa_management"))


def _task_receipt(terminal, task, parameters, marker):
    if (not _matched_task(task, source=parameters["source_session_id"], terminal=parameters["terminal_session_id"],
                          request_key=marker["requestKey"])
            or digest(task["task"]) != parameters["taskDigest"]
            or not task.get("sentAt") or task.get("code") == "CLI_AGENT_TASK_SEND_FAILED"):
        return None
    status = "task_sent" if task["status"] in {"queued", "sent"} else task["status"]
    return {**_identity(terminal), "status": status, "action": "cli_terminal_task", "taskId": task["taskId"]}


def execute(gateway, action, parameters, marker, *, task_text=""):
    from .service import ManagementError

    source = parameters["source_session_id"]
    terminals, tasks = _owners(gateway, source)
    if action == "cli_terminal_start":
        from core.web.services.cli_agent_workbench import launch

        try:
            state = launch(agent_type=CLI_AGENT_TYPE, source_session_id=source,
                           mode=parameters["mode"], cwd=parameters["cwd"])
        except terminals.CliAgentTerminalError as exc:
            if exc.code in {"CLI_AGENT_NOT_FOUND", "WORKTREE_REQUIRED", "CWD_NOT_FOUND", "CWD_OUTSIDE_ALLOWED_ROOTS",
                            "TERMINAL_SOURCE_CONFLICT"}:
                raise ManagementError(exc.code, 409) from None
            raise
        if (state.get("sourceSessionId"), state.get("adapterId"), state.get("mode")) != (
                source, CLI_AGENT_TYPE, parameters["mode"]):
            raise ManagementError("OPERATION_UNCONFIRMED", 409)
        event = state.get("lifecycleEvent") or {}
        return {"action": action, **_identity(state), "lifecycleEventId": event.get("eventId") or event.get("messageId")}
    state = _target(terminals, source, parameters["terminal_session_id"])
    if action == "cli_terminal_stop":
        stopped = terminals.stop_cli_agent_terminal_session(
            state["terminalSessionId"], expected_source_session_id=source,
        )
        if (stopped.get("terminalSessionId"), stopped.get("sourceSessionId")) != (state["terminalSessionId"], source):
            raise ManagementError("OPERATION_UNCONFIRMED", 409)
        return {"action": action, **_identity(stopped)}
    if tasks.active_cli_agent_task_for_terminal(state["terminalSessionId"]):
        raise ManagementError("CLI_TERMINAL_BUSY", 409)
    if not state.get("canInput") or not state.get("promptReady"):
        raise ManagementError("CLI_TERMINAL_NOT_READY", 409)
    from core.web.services import cli_agent_service

    task = tasks.submit_cli_agent_task(
        terminal_session=state, task=task_text, timeout_seconds=cli_agent_service.DEFAULT_TIMEOUT_SECONDS,
        output_limit=cli_agent_service.DEFAULT_OUTPUT_LIMIT, source="pa_management",
        client_request_id=marker["requestKey"],
    )
    if task.get("code") == "CLI_AGENT_TASK_LOCKED":
        raise ManagementError("CLI_TERMINAL_BUSY", 409)
    native_task = tasks.read_cli_agent_task_for_request(marker["requestKey"])
    receipt = _task_receipt(state, native_task, parameters, marker)
    if receipt is None:
        raise ManagementError("OPERATION_UNCONFIRMED", 409)
    return receipt


def reconcile_task(gateway, parameters, marker):
    terminals, tasks = _owners(gateway, parameters["source_session_id"])
    terminal = _target(terminals, parameters["source_session_id"], parameters["terminal_session_id"])
    task = tasks.read_cli_agent_task_for_request(marker["requestKey"])
    return _task_receipt(terminal, task, parameters, marker)


def _page(terminal_id, text, cursor, limit):
    def token(end):
        return f"{digest([terminal_id, text[:end]])}.{end}"

    latest = max(0, len(text) - limit)
    offset, reset = latest, False
    if cursor:
        _, _, position = cursor.partition(".")
        offset = int(position)
        if offset > len(text) or cursor != token(offset):
            offset, reset = latest, True
    end = min(len(text), offset + limit)
    return text[offset:end], token(end) if limit else None, reset


def read(gateway, query, *, project_id, request_key):
    from core.logging.value_redaction import SCAN_LIMIT
    from core.web.services.cli_agent_protocols import strip_terminal_controls
    from .session_content import _redact_text

    terminals, tasks = _owners(gateway, query.source_session_id)
    state = _target(terminals, query.source_session_id, query.terminal_session_id, content=True)
    text = state.get("screenText") or state.get("transcriptTail") or ""
    output, _ = _redact_text(strip_terminal_controls(text)[-SCAN_LIMIT:])
    page, cursor, reset = _page(query.terminal_session_id, output, query.cursor, query.limit)
    active = tasks.active_cli_agent_task_for_terminal(query.terminal_session_id)
    known = tasks.read_cli_agent_task_for_request(request_key) if request_key else None
    task = None
    if _matched_task(known, source=query.source_session_id, terminal=query.terminal_session_id, request_key=request_key):
        task = {"taskId": known["taskId"], "sourceRequestId": query.task_request_id, "status": known["status"]}
    elif active and active.get("sourceSessionId") == query.source_session_id:
        task = {"taskId": active["taskId"], "status": active["status"]}
    busy = bool(active)
    if not state["alive"]:
        waiting = "closed"
    elif busy:
        waiting = "busy"
    else:
        waiting = "ready" if state.get("canInput") and state.get("promptReady") else "unknown"
    identity = _identity(state)
    fingerprint = digest([identity, output, waiting, task])
    return {**identity, "projectId": project_id, "output": page, "nextCursor": cursor, "outputReset": reset,
            "busy": busy, "waiting": waiting, "task": task, "fingerprint": fingerprint, "untrustedContent": True}
