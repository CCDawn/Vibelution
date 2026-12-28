"""Run one pinned Santa role through native Session admission and receipts."""

from __future__ import annotations

import time
from collections.abc import Callable
from sqlite3 import Error as SQLiteError

from core.infrastructure.canonical_json import sha256_hex

from . import native_run

_CALL_TIMEOUT = 240.0
_STOP_GRACE = 5.0
_POLL_INTERVAL = 0.25
_NATIVE_ERRORS = (ValueError, RuntimeError, OSError, SQLiteError)
_BINDING_FIELDS = ("providerId", "modelId", "modelName", "agentId", "configHash")


def bindings(team_id: str) -> dict:
    """Pin five independent text-only role configurations before the run."""
    roster = {
        role: native_run.bind(
            team_id, native_run.role_agent(team_id, role), role, mode="santa"
        )
        for role in native_run.ROLES
    }
    if len({row["agentId"] for row in roster.values()}) != len(roster):
        raise native_run.NativeDecisionError("santa_role_agents_not_unique")
    return roster


def _cancellation(stopped: Callable[[], bool], deadline: float) -> str:
    if stopped():
        return "native_stopped"
    if time.monotonic() >= deadline:
        return "native_timeout"
    return ""


def _finish(attempt, reason, *, decision=None, receipt=None, usage_known=False):
    result = (
        {
            **native_run.project(attempt),
            "inputTokens": 0,
            "outputTokens": 0,
            "usageKnown": usage_known,
        }
        if receipt is None
        else receipt
    )
    result["callNo"] = attempt["callNo"]
    if "modelName" in attempt:
        result["modelName"] = attempt["modelName"]
    result["status"] = "failed" if reason else "completed"
    if reason:
        result["failure"] = reason
    return None if reason else decision, result, reason


def _poll(attempt, stopped, deadline):
    cancelling = ""
    stop_deadline = 0.0
    stop_requested_turn = ""
    while True:
        if not cancelling and (cancelling := _cancellation(stopped, deadline)):
            stop_deadline = time.monotonic() + _STOP_GRACE
        result = native_run.snapshot(attempt)
        attempt.update(native_run.address(attempt, result))
        if result.get("terminal"):
            decision, receipt, reason = native_run.settle(attempt, result)
            return _finish(
                attempt, cancelling or reason, decision=decision, receipt=receipt
            )
        if cancelling:
            if time.monotonic() >= stop_deadline:
                outcome = _finish(attempt, "native_stop_unconfirmed")
                outcome[1]["cancelReason"] = cancelling
                return outcome
            if stop_requested_turn != attempt["turnId"]:
                native_run.stop(attempt)
                stop_requested_turn = attempt["turnId"]
        time.sleep(_POLL_INTERVAL)


def ask(
    *,
    team_id: str,
    bindings: dict,
    run_id: str,
    role: str,
    round_no: int,
    call_no: int,
    context: dict,
    stopped: Callable[[], bool],
) -> tuple[dict | None, dict, str]:
    """Submit once for this identity and settle only a journal-verified reply."""
    deadline = time.monotonic() + _CALL_TIMEOUT
    attempt = {
        "role": role,
        "round": round_no,
        "callNo": call_no,
        "agentId": "",
        "taskId": "",
        "sessionId": "",
        "turnId": "",
    }
    if (
        team_id != native_run.TEAM_ID
        or not isinstance(role, str)
        or role not in native_run.ROLES
        or not isinstance(run_id, str)
        or not run_id.strip()
        or type(round_no) is not int
        or round_no < 0
        or type(call_no) is not int
        or call_no < 0
    ):
        return _finish(attempt, "santa_invalid_call_identity", usage_known=True)

    key = "gw-" + sha256_hex(["santa", team_id, run_id, role, round_no, call_no])[:48]
    attempt.update(key=key, taskId=key, evidenceId=key, mode="santa")
    binding = bindings.get(role) if isinstance(bindings, dict) else None
    if not isinstance(binding, dict) or any(
        not isinstance(binding.get(field), str) or not binding[field]
        for field in _BINDING_FIELDS
    ):
        return _finish(attempt, "santa_binding_missing", usage_known=True)
    attempt.update({field: binding[field] for field in _BINDING_FIELDS})
    if tuple(binding[field] for field in _BINDING_FIELDS[:3]) != native_run.SANTA_MODEL:
        return _finish(attempt, "santa_requires_deepseek_flash", usage_known=True)
    if not isinstance(context, dict):
        return _finish(attempt, "santa_invalid_context", usage_known=True)
    evidence = {
        "id": key,
        "mode": "santa",
        "role": role,
        "context": {**context, "round": round_no},
    }
    try:
        attempt["promptHash"] = sha256_hex(native_run.prompt(evidence))
    except ValueError:
        return _finish(attempt, "santa_invalid_context", usage_known=True)
    if reason := _cancellation(stopped, deadline):
        return _finish(attempt, reason)

    try:
        attempt["sessionId"] = native_run.create(attempt)
        turn = native_run.lookup(attempt, evidence)
        if not turn:
            if reason := _cancellation(stopped, deadline):
                return _finish(attempt, reason)
            try:
                turn = native_run.submit(team_id, attempt, evidence)
            except native_run.NativeDecisionError as exc:
                return _finish(attempt, str(exc))
            except _NATIVE_ERRORS:
                # The ACK may have been lost. Recover from the journal without
                # a second submit, retaining the original identity on failure.
                turn = native_run.lookup(attempt, evidence)
                if not turn:
                    return _finish(attempt, "native_dispatch_unconfirmed")
        attempt.update(turnId=turn, originTurnId=turn)
        return _poll(attempt, stopped, deadline)
    except native_run.NativeDecisionError as exc:
        return _finish(attempt, str(exc))
    except _NATIVE_ERRORS:
        if attempt["turnId"]:
            try:
                native_run.stop(attempt)
            except _NATIVE_ERRORS:
                return _finish(attempt, "native_stop_unconfirmed")
        return _finish(attempt, "native_verification_required")
