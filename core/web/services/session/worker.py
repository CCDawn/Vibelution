"""Session turn worker (run turn + internal continuation loop).

Claim scope: execute a scheduled session turn — prepare agent/context, run the
turn/continuation loop, and hand results to persist helpers. Do not put submit
validation, schedule queue policy, or SSE transport here.

Bodies late-bind ``session_service`` so facade monkeypatches (create agent,
persist, capture, live_output) remain effective.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

from core.chat.chat_task_types import trim_lines
from core.infrastructure.tool_execution_scope import (
    ToolExecutionScope,
    tool_execution_scope,
)
from core.web.services.financial_research.as_of import (
    redact_research_history,
    redact_research_prompt,
    research_analysis_date_context,
)
from core.llm.error_classification import PERMANENT
from .turn_model_parameters import pin_agent_model_parameters
from .accepted_prompt_config import load_accepted_prompt_config, pin_agent_prompt_profile
from . import control as _stop_control
from . import turn_safe_recovery
from core.orchestration.context_engine import AgentContextInterrupted
from core.orchestration.turn_stop_signal import attach_stop_event
from core.orchestration.verify_on_stop import reset_verify_on_stop_turn, update_pending_code_check
from core.web.services.session.research_thinking_budget import (
    build_research_thinking_budget_segment,
)
from core.web.services.session.turn_diagnostics import (
    _heartbeat_chat_turn_work_run,
)
from core.web.services.session import turn_stuck_analyzer
from core.web.services.session.managed_continuation import (
    MANAGED_CONTINUATION_MESSAGE_SOURCE,
)

_STRICT_RESEARCH_TASK_KINDS = frozenset(
    {"hypothesis_design", "protocol_review", "result_evaluation"}
)

# Conservative real-time circuit-breaker line for a session turn when no
# task-owned budget request is resolvable. It bounds input+output tokens
# accumulated across the turn's continuation loop: generous enough for normal
# tasks, far smaller than an unbounded runaway loop. Budget settlement at task
# terminal state remains the authoritative accounting; this constant only
# stops live overspend early.
DEFAULT_SESSION_TOKEN_BUDGET = 2_000_000

# Minimum usable output space for one formal invocation. Real node inputs are
# ~24K tokens and reasoning models spend the whole allowance on thinking
# first, so silently clamping max_output_tokens to a sliver below this floor
# makes the model spin and return an empty answer. The invocation preflight
# must reject fail-closed instead. Override with
# VIBELUTION_MIN_INVOCATION_OUTPUT_TOKENS.
MIN_INVOCATION_OUTPUT_TOKENS = 4_096
_MIN_INVOCATION_OUTPUT_TOKENS_ENV = "VIBELUTION_MIN_INVOCATION_OUTPUT_TOKENS"

# Total wall-clock budget for the turn-teardown wait on tool-execution
# quiescence. The wait loop has no cancellation checkpoints (executor threads
# are never force-killed), so a leaked tool thread would otherwise stall the
# turn's finally block indefinitely while the watchdog has already failed the
# turn. Once the budget elapses the wait is abandoned with a warning lifecycle
# event and teardown continues. Normal path (tools settle) is unaffected.
# Override with VIBELUTION_TOOL_QUIESCENCE_WAIT_BUDGET_SECONDS.
TOOL_QUIESCENCE_WAIT_BUDGET_SECONDS = 10.0
_TOOL_QUIESCENCE_WAIT_BUDGET_ENV = "VIBELUTION_TOOL_QUIESCENCE_WAIT_BUDGET_SECONDS"

# 用户主动停止时的 teardown 等待预算。正常结束仍用上面的完整预算等工具自然
# 收尾；但 stop 表示用户已经放弃这一轮，结算不该被在途工具拖住：只给短暂
# 宽限让已经响应取消的工具退出，其余线程被放弃，结果不再回灌到会话。
# Override with VIBELUTION_TOOL_QUIESCENCE_STOP_WAIT_BUDGET_SECONDS.
TOOL_QUIESCENCE_STOP_WAIT_BUDGET_SECONDS = 1.0
_TOOL_QUIESCENCE_STOP_WAIT_BUDGET_ENV = "VIBELUTION_TOOL_QUIESCENCE_STOP_WAIT_BUDGET_SECONDS"

_CONTINUATION_TOOL_FAILURE_STATUSES = frozenset(
    {"error", "failed", "failure", "timeout", "timed_out"}
)


def _is_research_decision(context: dict[str, Any]) -> bool:
    return (
        context.get("user_message_source") == "generic_team_workflow"
        and (context.get("message_metadata") or {}).get("kind") == "research_decision_v1"
    )


def _is_supervised_judge_execution(
    context: dict[str, Any],
    supervised_role: str,
) -> bool:
    """Keep the compact Judge transport isolated from every other session turn."""

    return (
        str(context.get("user_message_source") or "").strip().casefold()
        == "supervised_evolution"
        and str(supervised_role or "").strip().casefold() == "judge"
    )


def _normalized_tool_signature_value(value: Any) -> Any:
    """Build a stable, JSON-safe tool observation without call-local noise."""

    if isinstance(value, dict):
        return {
            str(key): _normalized_tool_signature_value(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
            if str(key) not in {"callId", "toolCallId", "tool_call_id", "durationMs"}
        }
    if isinstance(value, (list, tuple)):
        return [_normalized_tool_signature_value(item) for item in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    text = " ".join(str(value).split())
    if text.startswith(("{", "[")):
        try:
            return _normalized_tool_signature_value(json.loads(text))
        except (TypeError, ValueError, json.JSONDecodeError):
            pass
    return text


def _continuation_tool_observations(result: Any) -> list[tuple[str, bool]]:
    """Return ``(signature, succeeded)`` for each observable tool call.

    A signature deliberately binds the tool name, normalized arguments, and
    result/error code. Invocation ids and durations are excluded so retrying
    the same action remains detectable across model turns.
    """

    if not isinstance(result, dict):
        return []
    s = _service()
    observations: list[tuple[str, bool]] = []
    for raw in list(result.get("tool_trace") or result.get("tool_calls") or []):
        if not isinstance(raw, dict):
            continue
        name = s._tool_call_name(raw)
        if not name:
            continue
        function = raw.get("function") if isinstance(raw.get("function"), dict) else {}
        arguments = raw.get("arguments")
        if arguments is None:
            arguments = raw.get("args")
        if arguments is None:
            arguments = function.get("arguments")
        error_code = str(raw.get("errorCode") or raw.get("error_code") or "").strip()
        error = raw.get("error")
        result_value = raw.get("result")
        if result_value is None:
            result_value = raw.get("resultPreview") or raw.get("result_preview")
        if result_value is None:
            result_value = raw.get("summary")
        status = str(raw.get("semanticStatus") or raw.get("status") or "done").strip().lower()
        failed = bool(
            status in _CONTINUATION_TOOL_FAILURE_STATUSES
            or error_code
            or error
        )
        signature_payload = {
            "name": name,
            "arguments": _normalized_tool_signature_value(arguments),
            "status": status,
            "observation": turn_stuck_analyzer.normalize_observation(
                error_code or error or result_value
            ),
        }
        encoded = json.dumps(
            signature_payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        observations.append((hashlib.sha256(encoded).hexdigest(), not failed))
    return observations


def _evaluate_turn_stuck(result: Any, accumulated_records: list) -> Any:
    """Turn-scoped stuck-loop verdict for the continuation loop.

    Appends this round's tool-call records to ``accumulated_records`` (per
    turn only — the list is created fresh inside
    ``_run_session_continuation_loop``) and analyzes the trailing window.
    Fail-open by contract: with the switch off, on malformed results, or if
    the analyzer raises, the loop continues untouched (returns ``None``).
    """

    try:
        if not turn_stuck_analyzer.is_turn_stuck_detection_enabled():
            return None
        turn_stuck_analyzer.append_tool_call_records(result, accumulated_records)
        verdict = turn_stuck_analyzer.analyze_tool_call_records(accumulated_records)
        # Only a positive verdict pauses the loop; "not stuck" returns None.
        if verdict is not None and verdict.stuck:
            return verdict
        return None
    except Exception:
        return None


def _min_invocation_output_tokens() -> int:
    raw = os.environ.get(_MIN_INVOCATION_OUTPUT_TOKENS_ENV, "").strip()
    if raw:
        try:
            value = int(raw)
        except ValueError:
            return MIN_INVOCATION_OUTPUT_TOKENS
        if value > 0:
            return value
    return MIN_INVOCATION_OUTPUT_TOKENS


def _tool_quiescence_wait_budget_seconds() -> float:
    raw = os.environ.get(_TOOL_QUIESCENCE_WAIT_BUDGET_ENV, "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            return TOOL_QUIESCENCE_WAIT_BUDGET_SECONDS
        if value > 0:
            return value
    return TOOL_QUIESCENCE_WAIT_BUDGET_SECONDS


def _tool_quiescence_stop_wait_budget_seconds() -> float:
    """Budget applied once the user has stopped, including zero."""

    raw = os.environ.get(_TOOL_QUIESCENCE_STOP_WAIT_BUDGET_ENV, "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            return TOOL_QUIESCENCE_STOP_WAIT_BUDGET_SECONDS
        if value >= 0:
            return value
    return TOOL_QUIESCENCE_STOP_WAIT_BUDGET_SECONDS


def _challenge_deadline_stop_reason(
    deadline_at_ms: Any,
    *,
    turn_id: str = "",
    now_ms: int | None = None,
) -> str:
    """Return a stop code only for an expired executor-carried deadline."""

    if not (
        isinstance(deadline_at_ms, int)
        and not isinstance(deadline_at_ms, bool)
        and deadline_at_ms > 0
    ):
        return ""
    effective_now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    remaining_ms = deadline_at_ms - effective_now_ms
    if remaining_ms > 0:
        return ""
    from core.web.services.team_workflow.research_runtime.challenge_turn_policy import (
        challenge_deadline_problem,
    )

    return str(
        challenge_deadline_problem(
            waited_ms=max(0, -remaining_ms),
            turn_chain=[turn_id],
        ).get("code")
        or "challenge_logical_task_deadline_exhausted"
    )


def _is_challenge_deadline_cancelled(
    context: dict[str, Any],
    exc: Exception,
    *,
    turn_id: str,
) -> bool:
    """Recognize only provider cancellation caused by an expired Challenge deadline."""

    if not context.get("_challenge_task_deadline_at_ms"):
        return False
    category = str(getattr(exc, "category", "") or "").strip().lower()
    if category != "cancelled":
        return False
    return bool(
        _challenge_deadline_stop_reason(
            context.get("_challenge_task_deadline_at_ms"),
            turn_id=turn_id,
        )
    )


def _research_task_structured_output_contract(
    context: dict[str, Any],
    *,
    session_id: str,
    turn_id: str,
):
    """Resolve strict output only from the server-owned formal task record."""

    metadata = (
        context.get("message_metadata")
        if isinstance(context.get("message_metadata"), dict)
        else {}
    )
    if metadata.get("kind") == "operator_planning_task":
        from core.web.services.team_workflow.operator_optimization.planning_authority import task_for_turn
        from core.web.services.team_workflow.operator_optimization.planning_output import planning_output_contract
        from core.web.services.team_workflow.research_runtime.formal_write_runtime import get_write_store

        task_for_turn(get_write_store(), metadata, session_id, turn_id)
        return planning_output_contract()
    if metadata.get("kind") == "operator_decision_task":
        from core.web.services.team_workflow.operator_optimization.decision_authority import task_for_turn
        from core.web.services.team_workflow.operator_optimization.decision_output import decision_output_contract
        from core.web.services.team_workflow.research_runtime.formal_write_runtime import get_write_store

        task_for_turn(get_write_store(), metadata, session_id, turn_id)
        return decision_output_contract()
    if str(metadata.get("kind") or "").strip() != "research_project_agent_task":
        return None
    requested_task_kind = str(metadata.get("taskKind") or "").strip()
    if requested_task_kind not in _STRICT_RESEARCH_TASK_KINDS:
        return None
    task_id = str(metadata.get("taskId") or "").strip()
    team_id = str(metadata.get("teamId") or "").strip()
    project_id = str(metadata.get("researchProjectId") or "").strip()
    if not task_id or not team_id or not project_id:
        raise RuntimeError("strict research task output binding is incomplete")
    try:
        from core.web.services.team_workflow.research_project_agent_tasks import (
            _read_research_project_agent_task_record,
        )

        task = _read_research_project_agent_task_record(team_id, project_id, task_id)
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError) as exc:
        raise RuntimeError("strict research task output record is unavailable") from exc
    if not isinstance(task, dict):
        raise RuntimeError("strict research task output record is unavailable")
    task_kind = str(task.get("taskKind") or "").strip()
    task_turn = task.get("turn") if isinstance(task.get("turn"), dict) else {}
    stored_turn_id = str(task_turn.get("turnId") or "").strip()
    if (
        task_kind not in _STRICT_RESEARCH_TASK_KINDS
        or task_kind != requested_task_kind
        or str(task.get("taskId") or "").strip() != task_id
        or str(task.get("researchProjectId") or "").strip() != project_id
        or str(task.get("sessionId") or "").strip() != str(session_id or "").strip()
        or (stored_turn_id and stored_turn_id != str(turn_id or "").strip())
    ):
        raise RuntimeError("strict research task output binding does not match the turn")
    from core.llm.semantic_messages import SemanticOutputSchema
    from core.research.workflow.contracts import (
        RESEARCH_TASK_OUTPUT_SCHEMA_VERSION,
        canonical_research_task_output_schema_bundle,
        parse_research_task_output,
    )

    schema = canonical_research_task_output_schema_bundle()["schemas"][task_kind]
    return SemanticOutputSchema(
        name=f"research_{task_kind}_v{RESEARCH_TASK_OUTPUT_SCHEMA_VERSION}",
        schema=schema,
        validator=lambda payload: parse_research_task_output(task_kind, payload),
    )


def _model_invocation_receipt_context(
    context: dict[str, Any],
    *,
    session_id: str,
    turn_id: str,
) -> dict[str, Any] | None:
    """Complete a server-created binding seed with the canonical Task/Turn."""

    metadata = (
        context.get("message_metadata")
        if isinstance(context.get("message_metadata"), dict)
        else {}
    )
    task_id = str(metadata.get("taskId") or "").strip()
    team_id = str(metadata.get("teamId") or "").strip()
    project_id = str(metadata.get("researchProjectId") or "").strip()
    if not task_id or not team_id:
        return None
    if metadata.get("kind") == "operator_planning_task":
        from core.web.services.team_workflow.operator_optimization.planning_authority import task_for_turn, planning_receipt_context
        from core.web.services.team_workflow.research_runtime.formal_write_runtime import get_write_store

        store = get_write_store()
        return planning_receipt_context(store, task_for_turn(store, metadata, session_id, turn_id))
    if metadata.get("kind") == "operator_decision_task":
        from core.web.services.team_workflow.operator_optimization.decision_authority import decision_receipt_context, task_for_turn
        from core.web.services.team_workflow.research_runtime.formal_write_runtime import get_write_store

        store = get_write_store()
        return decision_receipt_context(
            store, task_for_turn(store, metadata, session_id, turn_id)
        )
    # Metadata is only a locator. The binding itself must be read back from
    # the server-owned project task record; a client-supplied metadata object
    # must never become receipt authority.
    source_task = str(metadata.get("sourceCollectionStageTaskId") or "").strip()
    if not project_id and not (source_task and source_task == task_id):
        # Only source-collection stage tasks may omit researchProjectId here
        # (their turn continuations inherit the stage-task metadata minus it);
        # the canonical task record supplies it after read-back below.
        return None
    try:
        if source_task and source_task == task_id:
            from core.web.services.team_workflow.source_collection.stage_session import (
                _read_source_collection_stage_session_task_record,
            )

            task = _read_source_collection_stage_session_task_record(
                team_id,
                task_id,
            )
        else:
            from core.web.services.team_workflow.research_project_agent_tasks import (
                _read_research_project_agent_task_record,
            )

            task = _read_research_project_agent_task_record(
                team_id,
                project_id,
                task_id,
            )
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
        return None
    if task is not None and source_task and isinstance(task.get("operatorSourceAuthority"), dict):
        task_turn = task.get("turn") or {}
        stored = str(task_turn.get("turnId") or "")
        if (task.get("taskId") != task_id or task.get("teamId") != team_id
                or task.get("sessionId") != session_id
                or (project_id and task.get("researchProjectId") != project_id)
                or (stored and stored != turn_id and stored != metadata.get("continuationOfTurnId"))):
            raise ValueError("Operator source receipt locator differs from its canonical task")
    if task is None or str(task.get("sessionId") or "").strip() != str(session_id or "").strip():
        return None
    if not project_id:
        # Turn continuations of source-collection stage tasks inherit the
        # stage-task metadata except researchProjectId; the canonical task
        # record owns that identity, so read it back instead of rejecting.
        if not (source_task and source_task == task_id):
            return None
        project_id = str(task.get("researchProjectId") or "").strip()
        if not project_id:
            return None
    if str(task.get("researchProjectId") or "").strip() != project_id:
        return None
    task_turn = task.get("turn") if isinstance(task.get("turn"), dict) else {}
    stored_turn_id = str(task_turn.get("turnId") or "").strip()
    if (
        stored_turn_id
        and stored_turn_id != str(turn_id or "").strip()
        # The orchestration-driven turn continuation ("继续" after a paused
        # turn) runs on the same task/session but under a new turn id while
        # the task record still pins the parked turn. Its model calls must
        # keep leaving receipts, or the completion dependency for the node
        # can never find a receipt scoped to the final turn and fails the
        # node terminally. Only the exact continuation of the stored turn is
        # accepted; every other turn id keeps the strict single-turn pin.
        and stored_turn_id
        != str(metadata.get("continuationOfTurnId") or "").strip()
    ):
        return None
    if source_task and isinstance(task.get("operatorSourceAuthority"), dict):
        from core.web.services.team_workflow.operator_optimization.source_authority import source_task_receipt_context
        from core.web.services.team_workflow.research_runtime.formal_write_runtime import get_write_store

        return source_task_receipt_context(get_write_store(), task, session_id=session_id, turn_id=turn_id)
    seed = task.get("modelInvocationReceiptBinding")
    if isinstance(seed, dict):
        binding = dict(seed)
    elif source_task:
        contract = (
            task.get("challengeTaskContract")
            if isinstance(task.get("challengeTaskContract"), dict)
            else {}
        )
        binding = {
            "questionStage": str(contract.get("stageId") or ""),
            "questionId": str(contract.get("questionId") or ""),
            "questionRunId": str(contract.get("workflowRunId") or ""),
            "workflowRunId": str(contract.get("workflowRunId") or ""),
            "workflowId": str(contract.get("workflowId") or ""),
            "workflowVersionId": str(contract.get("workflowVersionId") or ""),
            "formalNodeId": str(contract.get("workflowNodeId") or ""),
            "formalNodeRunId": str(contract.get("nodeRunId") or ""),
            "formalNodeAttempt": int(contract.get("nodeAttempt") or 0),
            "outcomeKinds": ["source_evidence"],
            "modelPolicySha256": str(contract.get("modelPolicySha256") or ""),
        }
    else:
        return None
    contract = task.get("challengeTaskContract") if isinstance(task.get("challengeTaskContract"), dict) else {}
    contract_fields = {
        "questionId": ("questionId", "questionId"),
        "workflowRunId": ("workflowRunId", "workflowRunId"),
        "workflowId": ("workflowId", "workflowId"),
        "workflowVersionId": ("workflowVersionId", "workflowVersionId"),
        "formalNodeId": ("workflowNodeId", "formalNodeId"),
        "formalNodeRunId": ("nodeRunId", "formalNodeRunId"),
        "formalNodeAttempt": ("nodeAttempt", "formalNodeAttempt"),
        "modelPolicySha256": ("modelPolicySha256", "modelPolicySha256"),
    }
    if not contract or any(
        not str(contract.get(contract_key) or "").strip()
        or str(binding.get(binding_key) or "").strip()
        != str(contract.get(contract_key) or "").strip()
        for contract_key, binding_key in contract_fields.values()
    ):
        return None
    effective_route = contract.get("effectiveRoute") if isinstance(contract.get("effectiveRoute"), dict) else {}
    expected_route = {
        "modelRef": str(effective_route.get("modelRef") or "").strip(),
        "providerId": str(effective_route.get("providerId") or "").strip(),
        "modelId": str(effective_route.get("modelId") or "").strip(),
    }
    if (
        not all(expected_route.values())
        or expected_route["modelRef"].partition("/")[0].lower()
        != expected_route["providerId"].lower()
    ):
        return None
    binding.update(
        {
            "sessionId": str(session_id or "").strip(),
            "turnId": str(turn_id or "").strip(),
            "taskId": task_id,
        }
    )
    try:
        from core.research.workflow.contracts.question_stage_binding import (
            QuestionStageBinding,
        )

        stage_binding = QuestionStageBinding.from_dict(binding).to_dict()
    except (TypeError, ValueError, KeyError):
        return None
    required = (
        "questionId",
        "workflowRunId",
        "workflowId",
        "workflowVersionId",
        "formalNodeId",
        "formalNodeRunId",
        "sessionId",
        "taskId",
        "turnId",
    )
    policy_sha256 = str(binding.pop("modelPolicySha256", "") or "").strip().lower()
    if (
        any(not str(binding.get(key) or "").strip() for key in required)
        or len(policy_sha256) != 64
        or any(char not in "0123456789abcdef" for char in policy_sha256)
    ):
        return None
    run_id = str(binding.get("workflowRunId") or "").strip()
    receipt_context: dict[str, Any] = {
        "receiptRunAuthority": "workflow_run",
        "receiptRunId": run_id,
        "teamId": team_id,
        "modelPolicySha256": policy_sha256,
        "questionStageBinding": stage_binding,
        "outcomeKinds": list(binding.get("outcomeKinds") or []),
        "expectedModelRoute": expected_route,
    }

    def invocation_budget_preflight(
        *, estimated_input_tokens: int, max_output_tokens: int
    ) -> dict[str, int]:
        return _challenge_invocation_budget_preflight(
            receipt_context,
            estimated_input_tokens=estimated_input_tokens,
            max_output_tokens=max_output_tokens,
        )

    # Ephemeral callable: it is bound only in the current ContextVar scope and
    # is never projected into the conversation journal or task record.
    receipt_context["invocationBudgetPreflight"] = invocation_budget_preflight
    return receipt_context


def _challenge_budget_window(receipt_context: dict[str, Any]) -> dict[str, Any]:
    binding = (
        receipt_context.get("questionStageBinding")
        if isinstance(receipt_context.get("questionStageBinding"), dict)
        else {}
    )
    run_id = str(binding.get("workflowRunId") or "").strip()
    node_run_id = str(binding.get("formalNodeRunId") or "").strip()
    if not run_id or not node_run_id:
        raise RuntimeError("challenge_budget_binding_missing")
    reservation_id = f"reservation-{node_run_id}"
    from core.web.services.team_workflow.research_runtime.budget_window_resolver import (
        injected_budget_window_resolver,
    )

    resolver = injected_budget_window_resolver()
    if resolver is not None:
        # The runtime that owns the Ledger injected this resolver at assembly
        # time: embedded runtimes never register the production singleton, and
        # reaching for a global from here would be the wrong dependency
        # direction.
        return resolver(run_id, node_run_id, reservation_id)
    from core.web.services.team_workflow.research_runtime.budget_authority_adapter import (
        read_node_budget_window,
    )
    from core.web.services.team_workflow.research_runtime.runtime_factory import (
        production_workflow_runtime,
    )

    runtime = production_workflow_runtime()
    if runtime is None:
        raise RuntimeError("challenge_budget_authority_unavailable")
    return read_node_budget_window(
        runtime.store,
        run_id,
        node_run_id,
        reservation_id,
    )


def _challenge_invocation_budget_preflight(
    receipt_context: dict[str, Any],
    *,
    estimated_input_tokens: int,
    max_output_tokens: int,
) -> dict[str, int | str | bool]:
    window = _challenge_budget_window(receipt_context)
    if str(window.get("status") or "") not in {"reserved", "consumed"}:
        raise RuntimeError("challenge_budget_reservation_terminal")
    remaining = max(0, int(window.get("remaining") or 0))
    estimated_input = max(0, int(estimated_input_tokens or 0))
    profile_limit = max(0, int(max_output_tokens or 0))
    headroom = remaining - estimated_input
    min_output = _min_invocation_output_tokens()
    budget_pressure = headroom < profile_limit
    decision: dict[str, int | str | bool] = {
        "remainingTokens": remaining,
        "estimatedInputTokens": estimated_input,
        # The reservation is an accounting/capacity signal. It must not revoke
        # a progressing formal Agent invocation by shrinking its model profile.
        "maxOutputTokens": profile_limit,
        "budgetPressure": budget_pressure,
        "softLimitExceeded": headroom < min_output,
        "requiredMinOutput": min_output,
    }
    if budget_pressure:
        decision["reason"] = (
            "input_exceeds_remaining" if headroom < 0 else "insufficient_budget"
        )
    return decision


def _challenge_expected_model_route(
    context: dict[str, Any],
    *,
    session_id: str,
    turn_id: str,
) -> dict[str, str]:
    """Read the run-frozen model route of a formal turn (empty when absent).

    The route authority is the server-owned challenge task contract read back
    through :func:`_model_invocation_receipt_context`; ordinary sessions have
    no contract and therefore no frozen route.
    """

    receipt_context = _model_invocation_receipt_context(
        context,
        session_id=session_id,
        turn_id=turn_id,
    )
    route = (
        receipt_context.get("expectedModelRoute")
        if isinstance(receipt_context, dict)
        else None
    )
    if not isinstance(route, dict):
        return {}
    normalized = {
        key: str(route.get(key) or "").strip()
        for key in ("modelRef", "providerId", "modelId")
    }
    if not all(normalized.values()):
        return {}
    return normalized


def _pin_resolved_agent_llm_to_challenge_route(
    resolved_agent_llm: Any,
    context: dict[str, Any],
    *,
    agent_instance: dict[str, Any] | None,
    session_id: str,
    turn_id: str,
    llm_slot: str,
    reasoning_effort: str | None = None,
) -> Any:
    """Pin a formal turn's LLM to the frozen workflow route.

    A formal run freezes ``expectedModelRoute`` in its challenge task
    contract, and the invocation receipt check rejects any other model.  The
    turn model otherwise comes only from the Agent ``llmBindings`` slot
    resolution, so a disagreement passes the provider call through and then
    fails the node opaquely with ``challenge_model_invocation_receipt_missing``.
    When the frozen route is resolvable it wins; ordinary sessions (no frozen
    route) keep the Agent-binding resolution unchanged.  If the frozen model
    cannot be resolved locally the turn keeps the existing resolution and the
    mismatch surfaces through the receipt gate instead of a new failure path.
    """

    s = _service()
    if resolved_agent_llm is None:
        return resolved_agent_llm
    expected_route = _challenge_expected_model_route(
        context,
        session_id=session_id,
        turn_id=turn_id,
    )
    expected_ref = expected_route.get("modelRef") or ""
    if not expected_ref:
        return resolved_agent_llm
    current_ref = str(getattr(resolved_agent_llm, "model_ref", "") or "").strip()
    if current_ref.casefold() == expected_ref.casefold():
        return resolved_agent_llm
    normalized_slot = str(llm_slot or s.SESSION_LLM_SLOT_DIALOGUE).strip() or s.SESSION_LLM_SLOT_DIALOGUE
    pinned_agent = dict(agent_instance or {})
    bindings = (
        dict(pinned_agent.get("llmBindings"))
        if isinstance(pinned_agent.get("llmBindings"), dict)
        else {}
    )
    bindings[normalized_slot] = {"modelId": expected_ref}
    pinned_agent["llmBindings"] = bindings
    try:
        pinned = s._resolve_session_agent_llm(
            pinned_agent,
            normalized_slot,
            reasoning_effort=reasoning_effort,
        )
    except s.SessionValidationError as exc:
        s._record_session_turn_lifecycle_event(
            session_id,
            "challenge_model_route_pin_failed",
            turn_id=turn_id,
            level="warning",
            outcome="failed",
            fields={
                "expectedModelRef": expected_ref,
                "agentModelRef": current_ref,
                "llmSlot": normalized_slot,
                "error": trim_lines(str(exc), max_lines=2),
            },
        )
        return resolved_agent_llm
    source = str(getattr(pinned, "source", "") or "").strip()
    if source:
        try:
            from dataclasses import replace as _dataclass_replace

            pinned = _dataclass_replace(
                pinned,
                source="challenge_frozen_route",
                warnings=[
                    *list(getattr(pinned, "warnings", None) or []),
                    f"pinned to frozen challenge route {expected_ref}",
                ],
            )
        except (TypeError, ValueError):
            pass
    s._record_session_turn_lifecycle_event(
        session_id,
        "challenge_model_route_pinned",
        turn_id=turn_id,
        outcome="completed",
        fields={
            "expectedModelRef": expected_ref,
            "expectedProviderId": expected_route.get("providerId") or "",
            "expectedModelId": expected_route.get("modelId") or "",
            "agentModelRef": current_ref,
            "llmSlot": normalized_slot,
        },
    )
    return pinned


def _apply_per_turn_model_selection(
    resolved_agent_llm: Any,
    model_selection: dict[str, Any] | None,
    context: dict[str, Any],
    *,
    agent_instance: dict[str, Any] | None,
    session_id: str,
    turn_id: str,
    llm_slot: str,
    reasoning_effort: str | None = None,
) -> Any:
    """Pin this single turn's dialogue LLM to the user's per-turn override.

    The override is one-shot submit-payload state (ZCode per-turn
    ``modelSelection``): it changes only the model slot binding for this turn
    and never writes back to the Agent binding or the session default. A formal
    research turn keeps its server-frozen challenge route — the challenge pin
    outranks the user override, so the override is skipped (never silently
    re-applied) whenever a frozen route is present. Resolution failures raise:
    failing open to the default model would run the turn on a model the user
    did not choose.
    """

    s = _service()
    if resolved_agent_llm is None or not isinstance(model_selection, dict) or not model_selection:
        return resolved_agent_llm
    expected_ref = str(model_selection.get("modelRef") or model_selection.get("modelId") or "").strip()
    if not expected_ref:
        return resolved_agent_llm
    # Challenge frozen route wins: research-turn model selection is
    # server-owned and user overrides must not divert formal evidence turns.
    if _challenge_expected_model_route(context, session_id=session_id, turn_id=turn_id):
        s._record_session_turn_lifecycle_event(
            session_id,
            "per_turn_model_override_skipped",
            turn_id=turn_id,
            outcome="skipped",
            fields={
                "reason": "challenge_frozen_route_wins",
                "requestedModelRef": expected_ref,
                "llmSlot": str(llm_slot or "").strip(),
            },
        )
        return resolved_agent_llm
    current_ref = str(getattr(resolved_agent_llm, "model_ref", "") or "").strip()
    if current_ref.casefold() == expected_ref.casefold():
        # The requested model is already this turn's resolved binding: record
        # the no-op so observability sees every override disposition, then
        # keep the resolved LLM untouched (no re-resolution, no rebind).
        s._record_session_turn_lifecycle_event(
            session_id,
            "per_turn_model_override_noop",
            turn_id=turn_id,
            outcome="skipped",
            fields={
                "reason": "already_resolved_to_requested_model",
                "requestedModelRef": expected_ref,
                "agentModelRef": current_ref,
                "llmSlot": str(llm_slot or "").strip(),
            },
        )
        return resolved_agent_llm
    normalized_slot = str(llm_slot or s.SESSION_LLM_SLOT_DIALOGUE).strip() or s.SESSION_LLM_SLOT_DIALOGUE
    pinned_agent = dict(agent_instance or {})
    bindings = (
        dict(pinned_agent.get("llmBindings"))
        if isinstance(pinned_agent.get("llmBindings"), dict)
        else {}
    )
    bindings[normalized_slot] = {"modelId": expected_ref}
    pinned_agent["llmBindings"] = bindings
    # Raises SessionValidationError on an unresolvable override model: the
    # surrounding resolve-stage handler persists it as the turn failure.
    pinned = s._resolve_session_agent_llm(
        pinned_agent,
        normalized_slot,
        reasoning_effort=reasoning_effort,
    )
    s._record_session_turn_lifecycle_event(
        session_id,
        "per_turn_model_override_applied",
        turn_id=turn_id,
        outcome="completed",
        fields={
            "requestedModelRef": expected_ref,
            "providerId": str(model_selection.get("providerId") or "").strip(),
            "resolvedModelId": str(getattr(pinned, "model_id", "") or "").strip(),
            "agentModelRef": current_ref,
            "llmSlot": normalized_slot,
            "reasoningEffort": str(reasoning_effort or "").strip(),
        },
    )
    return pinned


def _service():
    """Late-bound facade module (avoids import cycles at package import time)."""

    from core.web.services import session_service

    return session_service


class ChallengeReceiptFailureError(RuntimeError):
    """Challenge Cup 正式证据（model invocation receipt）fail-closed 失败。

    继承 RuntimeError 保持既有 ``except RuntimeError`` 与
    ``pytest.raises(RuntimeError)`` 兼容；携带集中分类器
    （``core.llm.error_classification``）的 category + disposition，receipt
    失败不再是无分类的裸异常。三类失败码（receipt 缺失 / 上下文无效 /
    持久入队失败）一律 ``permanent``：同样的请求重发无法让证据凭空出现，
    宁可让 turn 失败也不把无证据的成功持久化。
    """

    def __init__(self, failure_code: str) -> None:
        super().__init__(failure_code)
        self.failure_code = str(failure_code)
        self.category = "challenge_receipt_failure"
        self.disposition = PERMANENT


def _raise_for_challenge_receipt_failure(
    turn_capture: Any,
) -> None:
    failure_code = str(
        getattr(turn_capture, "challenge_receipt_failure_code", "") or ""
    ).strip()
    if failure_code:
        raise ChallengeReceiptFailureError(failure_code)


def _session_context_allows_internal_auto_continue(context: dict[str, Any]) -> bool:
    s = _service()
    explicit = s._normalize_optional_bool(context.get("allow_internal_auto_continue"))
    if explicit is not None:
        return bool(explicit)
    # Only the direct user's original message may opt this turn in. Never
    # inspect composed context, attachments, tool output or agent messages.
    if (context.get("raw_user_message_source") == "raw"
            and context.get("user_message_source") in {"raw_meaningful", "raw_dialogue", "raw_with_attachments"}):
        message = str(context.get("raw_user_message") or "").strip()
        if message.startswith(("自主执行：", "自主执行:")) and message[len("自主执行："):].strip():
            return True
    metadata = (
        context.get("message_metadata")
        if isinstance(context.get("message_metadata"), dict)
        else {}
    )
    if (
        str(context.get("user_message_source") or "").strip()
        == "external_agent_task"
        and str(metadata.get("source") or "").strip() == "external_agent_task"
    ):
        external_explicit = s._normalize_optional_bool(
            metadata.get("allowInternalAutoContinue")
        )
        if external_explicit is not None:
            return bool(external_explicit)
    if (
        str(context.get("user_message_source") or "").strip()
        == MANAGED_CONTINUATION_MESSAGE_SOURCE
        and str(metadata.get("kind") or "").strip() == MANAGED_CONTINUATION_MESSAGE_SOURCE
        and str(metadata.get("source") or "").strip()
    ):
        # Third wake signal: request_managed_continuation is the only sanctioned
        # entry that can produce this double-confirmed shape, and it already
        # passed the resting-phase / waitsForPerson / cap admission gates.
        return True
    if _is_research_project_agent_task_context(context):
        return str(context.get("user_message_source") or "").strip() == "agent_inbox"
    if not s._source_collection_stage_task_context_metadata(context):
        return False
    if str(context.get("user_message_source") or "").strip() == "agent_inbox":
        return True
    metadata = context.get("message_metadata") if isinstance(context.get("message_metadata"), dict) else {}
    return metadata.get("sourceCollectionStageContinuation") is True


def _is_research_project_agent_task_context(context: dict[str, Any]) -> bool:
    metadata = (
        context.get("message_metadata")
        if isinstance(context.get("message_metadata"), dict)
        else {}
    )
    return str(metadata.get("kind") or "").strip() == "research_project_agent_task"


def _current_turn_agent_inbox_metadata(context: dict[str, Any]) -> dict[str, Any]:
    """Return the real inbound agent-inbox metadata for this turn, if any."""

    metadata = context.get("message_metadata")
    if not isinstance(metadata, dict):
        return {}
    if str(context.get("user_message_source") or "").strip() != "agent_inbox":
        return {}
    if str(metadata.get("kind") or "").strip() != "agent_inbox_message":
        return {}
    return dict(metadata)


def _mark_agent_inbox_turn_messages_read(
    session_id: str,
    *,
    turn_id: str,
    context: dict[str, Any],
) -> None:
    """Inbox read receipt: sent (createdAt) -> read (readAt), consumed stays as-is.

    Runs right after context assembly survived the stop race, so the inbox
    message is genuinely part of this turn's model context. Best-effort: any
    failure is logged, never raised — the turn must not depend on the receipt.
    The rewrite reuses the consume mechanism's read/rewrite helpers beside it;
    no new lock semantics (write races are a tracked separate concern).
    """

    metadata = (
        context.get("message_metadata")
        if isinstance(context.get("message_metadata"), dict)
        else {}
    )
    if str(metadata.get("kind") or "").strip() != "agent_inbox_message":
        return
    agent_id = str(metadata.get("targetAgentId") or context.get("agent_id") or "").strip()
    if not agent_id:
        return
    message_id = str(metadata.get("messageId") or "").strip()
    try:
        from core.web.services.agent_directory.ops_residual import (
            mark_agent_inbox_messages_read,
        )

        mark_agent_inbox_messages_read(
            agent_id,
            [message_id] if message_id else None,
            read_by_session_id=session_id,
            read_by_turn_id=turn_id,
        )
    except Exception as exc:  # noqa: BLE001 - read receipt is best-effort
        try:
            _service().record_runtime_scene_event(
                "conversation",
                "session_turn",
                "conversation.turn.inbox_read_receipt_failed",
                level="warning",
                outcome="read_receipt_failed",
                message=f"Agent inbox read receipt failed: {type(exc).__name__}.",
                fields={
                    "sessionId": session_id,
                    "turnId": turn_id,
                    "agentId": agent_id,
                    "messageId": message_id,
                },
            )
        except Exception:
            pass


def _session_context_internal_auto_continue_max_turns(context: dict[str, Any]) -> int:
    s = _service()
    explicit = s._coerce_nonnegative_int(
        context.get("max_internal_auto_continue_turns") or context.get("internal_auto_continue_max_turns")
    )
    if explicit:
        return max(1, explicit)
    if s._source_collection_stage_task_context_metadata(
        context
    ) or _is_research_project_agent_task_context(context):
        return s.SOURCE_COLLECTION_STAGE_TASK_AUTO_CONTINUE_MAX_TURNS
    return s.INTERNAL_AUTO_CONTINUE_MAX_TURNS


def _is_external_agent_turn_context(context: dict[str, Any]) -> bool:
    return (
        str(context.get("user_message_source") or "").strip() == "external_agent_task"
        or str(context.get("raw_user_message_source") or "").strip() == "external_agent_task"
    )


def _external_agent_runtime_permission_profile(context: dict[str, Any]) -> str:
    if not _is_external_agent_turn_context(context):
        return ""
    metadata = context.get("message_metadata") if isinstance(context.get("message_metadata"), dict) else {}
    if str(metadata.get("source") or "").strip() != "external_agent_task":
        return ""
    profile = str(metadata.get("effectivePermissionProfile") or "").strip().lower()
    return profile if profile in {"read_only", "workspace_write", "full_access"} else ""


def _wait_for_tool_execution_quiescence(scope: ToolExecutionScope) -> None:
    """Keep the owning turn active until every scheduled tool physically exits."""

    s = _service()
    scope.seal()
    initial_snapshot = scope.snapshot()
    if scope.is_quiescent():
        return

    s._record_session_turn_lifecycle_event(
        scope.session_id,
        "tool_quiescence_wait_started",
        turn_id=scope.turn_id,
        outcome="waiting",
        fields=initial_snapshot,
    )
    extended_wait_recorded = False
    budget_seconds = _tool_quiescence_wait_budget_seconds()
    budget_deadline = time.monotonic() + budget_seconds
    stop_budget_applied = False

    def _apply_stop_budget_if_needed() -> None:
        """压短剩余等待：既覆盖进入 teardown 前已停止，也覆盖等待中途才停止。"""

        nonlocal budget_seconds, budget_deadline, stop_budget_applied
        if stop_budget_applied:
            return
        try:
            stop_requested = bool(s._is_session_stop_requested(scope.session_id))
        except Exception:
            stop_requested = False
        if not stop_requested:
            return
        stop_budget_applied = True
        stop_budget = _tool_quiescence_stop_wait_budget_seconds()
        budget_seconds = stop_budget
        budget_deadline = min(budget_deadline, time.monotonic() + stop_budget)
        s._record_session_turn_lifecycle_event(
            scope.session_id,
            "tool_quiescence_wait_stop_budget_applied",
            turn_id=scope.turn_id,
            outcome="stop_requested",
            fields={**scope.snapshot(), "budgetSeconds": round(stop_budget, 3)},
        )

    _apply_stop_budget_if_needed()
    while True:
        _apply_stop_budget_if_needed()
        remaining_budget = budget_deadline - time.monotonic()
        if remaining_budget <= 0:
            snapshot = scope.snapshot()
            s._record_session_turn_lifecycle_event(
                scope.session_id,
                "tool_quiescence_wait_budget_exhausted",
                turn_id=scope.turn_id,
                level="warning",
                outcome="abandoned_wait",
                fields={
                    **snapshot,
                    "budgetSeconds": round(budget_seconds, 3),
                },
            )
            # 停止阶段：teardown 兜底等待被放弃，工具执行按已取消收尾。
            try:
                if s._is_session_stop_requested(scope.session_id):
                    _stop_control._record_session_stop_stage(
                        scope.session_id,
                        scope.turn_id,
                        _stop_control.SESSION_STOP_STAGE_TOOLS_CANCELLED,
                        outcome="wait_abandoned",
                    )
            except Exception:
                pass
            return
        if scope.wait_for_quiescence(timeout=min(1.0, remaining_budget)):
            break
        snapshot = scope.snapshot()
        if not extended_wait_recorded and int(snapshot.get("ageMs") or 0) >= 30_000:
            extended_wait_recorded = True
            s._record_session_turn_lifecycle_event(
                scope.session_id,
                "tool_quiescence_wait_extended",
                turn_id=scope.turn_id,
                level="warning",
                outcome="waiting",
                fields=snapshot,
            )
    # 停止阶段：工具执行已全部退出（停止轮次的 teardown 观测点）。
    try:
        if s._is_session_stop_requested(scope.session_id):
            _stop_control._record_session_stop_stage(
                scope.session_id,
                scope.turn_id,
                _stop_control.SESSION_STOP_STAGE_TOOLS_CANCELLED,
                outcome="quiescent",
            )
    except Exception:
        pass
    s._record_session_turn_lifecycle_event(
        scope.session_id,
        "tool_quiescence_wait_finished",
        turn_id=scope.turn_id,
        outcome="quiescent",
        fields=scope.snapshot(),
    )


def _attach_runtime_prompt_assembly_manifest(result: Any, runtime_agent: Any) -> Any:
    if not isinstance(result, dict):
        return result
    prompt_manager = getattr(runtime_agent, "prompt_manager", None)
    get_manifest = getattr(prompt_manager, "get_last_assembly_manifest", None)
    if not callable(get_manifest):
        return result
    try:
        manifest = get_manifest()
    except Exception:
        return result
    if isinstance(manifest, dict) and manifest:
        result["prompt_assembly"] = manifest
    return result


def _inject_intent_alignment_packet(session_id: str, message_text: str, runtime_agent: Any) -> None:
    """意图对齐 gate（设计 §4.4 时点 1）：turn 前确定性 packet 注入。

    纯增量维护段：加载会话工件快照（无工件零开销直通）→ 规则预筛 → 组装
    packet → 注入本 agent 的 PromptManager（getattr 链与 T4 handler 的
    PromptManager 取法同构，不新造全局单例）。语义判定与产出全部归主 agent，
    本 gate 零语义分支。任何异常 fail-open：只记一条 warning，直通原链路且
    不注入 packet；不返回、不改 turn outcome（§6.2-4 红线）。
    """
    try:
        from core.orchestration.intent_alignment import (
            assemble_packet,
            get_intent_alignment_store,
            run_rule_prefilter,
        )

        snapshot = get_intent_alignment_store().get_current(session_id)
        if snapshot is None:
            return
        packet = assemble_packet(snapshot, run_rule_prefilter(message_text))
        if packet is None:
            return
        prompt_manager = getattr(runtime_agent, "prompt_manager", None)
        set_packet = getattr(prompt_manager, "set_intent_alignment_packet", None)
        if not callable(set_packet):
            raise RuntimeError("runtime agent prompt_manager unavailable")
        # P1: 确认卡回执的确定性落账在此接入——解析本 turn 用户消息携带的
        # kind="intent_alignment" 回执 references → apply_reply(...)（标 answered
        # 存原文、无结构化变更）→ 重跑本函数刷新 packet；语义归并仍归 agent。
        set_packet(packet)
    except Exception as exc:  # noqa: BLE001 - gate fail-open，直通原链路
        logging.getLogger(__name__).warning(
            "Intent alignment gate failed open (%s).", type(exc).__name__
        )


def _finish_session_turn_worker(
    session_id: str,
    turn_id: str,
    turn_control: Any,
) -> None:
    """Release running-turn bookkeeping after persist or an early stop abort."""

    s = _service()
    s._ensure_session_turn_terminal_fallback(
        session_id,
        turn_id,
        stop_reason=s._get_turn_control_stop_reason(turn_control),
    )
    try:
        from .turn_steer import fallback_pending_guides_to_queue

        reason = s._get_turn_control_stop_reason(turn_control) or s._get_turn_control_pause_reason(turn_control)
        if reason not in {"electron_user_restart", "electron_user_close", "runtime_shutdown"}:
            fallback_pending_guides_to_queue(
                session_id,
                turn_id,
                s._load_session_conversation_events_cached(session_id),
            )
    except Exception:
        pass
    s._record_session_turn_lifecycle_event(
        session_id,
        "worker_finished",
        turn_id=turn_id,
        outcome="finished",
        fields={
            "wasCurrentTurn": s._is_session_turn_current(session_id, turn_id),
        },
    )
    s._record_session_execution_registry_event(
        session_id,
        turn_id,
        "main_agent_loop",
        "finished",
        details={"wasCurrentTurn": s._is_session_turn_current(session_id, turn_id)},
    )
    # 轮次终局：先把停止分段耗时落日志，再释放阶段登记——登记一清，这段
    # 数据就再也拿不到了，所以顺序不能反。
    try:
        _stop_control.log_session_stop_breakdown(session_id, turn_id)
    except Exception:
        pass
    try:
        _stop_control._clear_session_stop_stages(session_id, turn_id)
    except Exception:
        pass
    s._set_session_running(session_id, False, turn_id=turn_id)
    s._clear_session_turn_control(session_id, turn_id=turn_id)
    s._publish_session_detail_snapshot(session_id)


def _proactive_turn_is_current(context: dict[str, Any]) -> bool:
    from core.agent_plugins.runtime_extensions import (
        agent_plugin_proactive_turn_is_current,
    )

    return bool(agent_plugin_proactive_turn_is_current(context))


def _cancel_stale_proactive_turn(context: dict[str, Any], *, reason: str) -> None:
    if str(context.get("origin") or "") != "proactive_plugin":
        return
    from core.web.services.session.proactive import cancel_proactive_turn_context

    cancel_proactive_turn_context(context, reason=reason)


def _finalize_proactive_delivery_after_persist(
    context: dict[str, Any],
) -> dict[str, Any] | None:
    """Best-effort plugin receipt after the assistant item is already durable.

    Receipt bookkeeping must never rewrite a successfully persisted Session turn as
    failed. A later heartbeat or operator action can inspect/reconcile the still-open
    delivery attempt without corrupting the conversation's terminal state.
    """

    if str(context.get("origin") or "") != "proactive_plugin":
        return None
    try:
        from core.agent_plugins.runtime_extensions import (
            finalize_agent_plugin_proactive_delivery,
        )

        return finalize_agent_plugin_proactive_delivery(context)
    except Exception:
        return None


def _abort_session_turn_for_stop(
    *,
    session_id: str,
    turn_id: str,
    turn_control: Any,
    stage: str,
    mental_model_enabled: bool,
    context: dict[str, Any],
    finish_worker: bool,
) -> bool:
    """Persist a user stop at a checkpoint before the first model request.

    ``finish_worker=True`` is for aborting *before* the main ``try/finally``
    so running-state cleanup still happens. Inside that ``try``, leave
    cleanup to ``finally``.
    """

    s = _service()
    stop_reason = s._get_turn_control_stop_reason(turn_control)
    if not stop_reason:
        return False
    # 停止阶段：协作检查点观察到停止（provider abort / 检查点到达后的统一
    # 收敛点；checkpoint 字段保留具体检查点名）。
    try:
        _stop_control._record_session_stop_stage(
            session_id,
            turn_id,
            _stop_control.SESSION_STOP_STAGE_STOP_OBSERVED,
            checkpoint=str(stage or "").strip(),
        )
    except Exception:
        pass
    s._record_session_turn_lifecycle_event(
        session_id,
        "stop_observed",
        turn_id=turn_id,
        outcome="stopped",
        fields={
            "stage": stage,
            "stopReason": trim_lines(stop_reason, max_lines=2),
        },
    )
    from core.agent_plugins.runtime_extensions import is_agent_plugin_proactive_turn

    if is_agent_plugin_proactive_turn(context):
        _cancel_stale_proactive_turn(context, reason=stop_reason or "proactive_turn_stopped")
        if finish_worker:
            _finish_session_turn_worker(session_id, turn_id, turn_control)
        return True
    stopped_result = s._build_stopped_turn_result(stop_reason)
    # These preparation checkpoints have not entered the model loop. Preserve
    # that provenance instead of reporting a missing provider usage receipt.
    stopped_result["llm_usage"] = {"source": "not_called"}
    s._persist_session_turn_result(
        session_id,
        stopped_result,
        mental_model_enabled=mental_model_enabled,
        active_task_hint=context.get("active_task"),
        user_message_source=str(context.get("user_message_source") or "").strip(),
        turn_id=turn_id,
    )
    if finish_worker:
        _finish_session_turn_worker(session_id, turn_id, turn_control)
    return True


def _run_session_turn(context: dict[str, Any]) -> None:
    """Run one scheduled turn inside a scoped child trace span."""

    s = _service()

    from core.logging.trace_context import (
        TraceContext,
        bind_trace_context,
        get_current_trace_context,
        new_trace_context,
    )

    if not _proactive_turn_is_current(context):
        _cancel_stale_proactive_turn(context, reason="binding_revision_fence_before_prepare")
        turn_control = context.get("turn_control")
        if not isinstance(turn_control, s.SessionTurnControl):
            turn_control = s._get_session_turn_control(str(context.get("session_id") or "").strip())
        _finish_session_turn_worker(
            str(context.get("session_id") or "").strip(),
            str(context.get("turn_id") or "").strip(),
            turn_control,
        )
        return

    parent_context = TraceContext.from_carrier(context.get("trace_context_carrier"))
    if parent_context is None:
        parent_context = get_current_trace_context() or new_trace_context()
    child_context = parent_context.child_span()
    worker_context = dict(context)
    worker_context["trace_context_carrier"] = child_context.to_carrier()
    with bind_trace_context(child_context):
        return _run_session_turn_impl(worker_context)


def _run_session_turn_impl(context: dict[str, Any]) -> None:
    s = _service()
    prepare_started_at = s._perf_counter()
    session_id = str(context.get("session_id") or "").strip()
    turn_id = str(context.get("turn_id") or "").strip()
    if turn_id and not s._is_session_turn_current(session_id, turn_id):
        s._record_session_turn_lifecycle_event(
            session_id,
            "skipped_stale",
            turn_id=turn_id,
            outcome="skipped",
            fields={
                "reason": "turn_id_not_current",
            },
        )
        # Superseded before the main try/finally: still release this turn's
        # worker bookkeeping (terminal fallback, running flags, snapshot),
        # mirroring the proactive fence branch above.  `_finish_session_turn_worker`
        # is turn-scoped and idempotent, so it cannot disturb a newer turn.
        stale_turn_control = context.get("turn_control")
        if not isinstance(stale_turn_control, s.SessionTurnControl):
            stale_turn_control = s._get_session_turn_control(session_id)
        _finish_session_turn_worker(session_id, turn_id, stale_turn_control)
        return
    turn_control = context.get("turn_control")
    if not isinstance(turn_control, s.SessionTurnControl):
        turn_control = s._get_session_turn_control(session_id)
    turn_capture = s.SessionTurnCapture(session_id=session_id, turn_id=turn_id)
    mental_model_requested = s._normalize_optional_bool(context.get("mental_model_enabled"))
    mental_model_decision = s.resolve_feature_decision(
        "mental_model",
        config=s.get_config(),
        requested=mental_model_requested,
    )
    mental_model_enabled = mental_model_decision.effective_enabled
    if _abort_session_turn_for_stop(
        session_id=session_id,
        turn_id=turn_id,
        turn_control=turn_control,
        stage="prepare",
        mental_model_enabled=mental_model_enabled,
        context=context,
        finish_worker=True,
    ):
        return
    runtime_status_requested = s._normalize_optional_bool(context.get("runtime_status_enabled"))
    llm_slot = str(context.get("llm_slot") or s.SESSION_LLM_SLOT_DIALOGUE).strip() or s.SESSION_LLM_SLOT_DIALOGUE
    prepare_timings: dict[str, Any] = {}
    stage_started_at = s._perf_counter()
    session_workspace = s._ensure_session_workspace(session_id)
    prepare_timings["sessionWorkspaceMs"] = s._elapsed_ms(stage_started_at)
    stage_started_at = s._perf_counter()
    s._sync_agent_directory_project_root()
    prepare_timings["agentDirectorySyncMs"] = s._elapsed_ms(stage_started_at)
    agent_id = str(context.get("agent_id") or context.get("agentId") or "").strip()
    stage_started_at = s._perf_counter()
    accepted_prompt_config = None
    if context.get("accepted_prompt_config_ref") is not None:
        accepted_prompt_config = load_accepted_prompt_config(
            s, session_id, context["accepted_prompt_config_ref"],
            agent_id=agent_id,
            submission_id=str(context.get("accepted_prompt_submission_id") or ""),
        )
    supplied_agent = context.get("agent_snapshot") if isinstance(context.get("agent_snapshot"), dict) else None
    if supplied_agent and str(supplied_agent.get("agentId") or "").strip() != agent_id:
        supplied_agent = None
    # One live projection supplies both authorization and lifecycle. Admission
    # freezes prompt fields only; a queued snapshot cannot revive an archive.
    historical_agent = s.get_agent(agent_id, include_archived=True) if agent_id else None
    agent_instance = historical_agent
    if not historical_agent or str(historical_agent.get("status") or "").strip().lower() == "archived":
        agent_instance = None
    elif accepted_prompt_config is not None:
        agent_instance = pin_agent_prompt_profile(historical_agent, accepted_prompt_config)
    elif supplied_agent:
        agent_instance = supplied_agent
    agent_instance = pin_agent_model_parameters(agent_instance, context.get("model_parameters"))
    current_agent_status = ""
    if agent_id:
        try:
            current_agent_status = str(
                (agent_instance or historical_agent or {}).get("status") or ""
            ).strip().lower()
        except Exception:
            current_agent_status = ""
    try:
        from core.runtime_status_flags import is_runtime_status_inject_enabled

        runtime_status_enabled = is_runtime_status_inject_enabled(
            agent=agent_instance if isinstance(agent_instance, dict) else None,
            requested=runtime_status_requested,
        )
    except Exception:
        runtime_status_enabled = runtime_status_requested is not False
    supervised_runtime_role = s._supervised_role_for_runtime_context(context, agent_instance)
    supervised_judge_execution = _is_supervised_judge_execution(
        context,
        supervised_runtime_role,
    )
    supervised_runtime_tool_grants = s._supervised_runtime_tool_grants_for_context(
        context,
        supervised_runtime_role,
    )
    runtime_tool_grants = supervised_runtime_tool_grants
    runtime_tool_source = (
        "supervised_baseline_self_edit"
        if supervised_runtime_tool_grants is not None
        else ""
    )
    external_turn_context = _is_external_agent_turn_context(context)
    external_runtime_permission_profile = _external_agent_runtime_permission_profile(context)
    normalized_turn_message_source = (
        "external_agent_task"
        if external_turn_context
        else str(context.get("user_message_source") or context.get("raw_user_message_source") or "").strip()
    )
    from core.web.services.external_agent.approval_binding import registered_launcher_session
    from core.web.services.local_assistant.runtime import task_assignment_context, verified_task_runtime
    local_assistant_task = verified_task_runtime(project_root=s.PROJECT_ROOT, session_id=session_id,
        agent_id=agent_id, metadata=context.get("message_metadata"))
    if external_runtime_permission_profile:
        from core.web.services.external_agent.policy import external_runtime_tool_grants

        runtime_tool_grants = list(external_runtime_tool_grants(external_runtime_permission_profile))
        runtime_tool_source = f"external_agent_task:{external_runtime_permission_profile}"
    if local_assistant_task:
        from core.web.services.local_assistant.policy import local_runtime_tool_grants, LOCAL_RUNTIME_SOURCE_PREFIX
        runtime_tool_grants = list(local_runtime_tool_grants(local_assistant_task["profile"]))
        runtime_tool_source = LOCAL_RUNTIME_SOURCE_PREFIX + local_assistant_task["profile"]
    elif external_turn_context and registered_launcher_session(session_id=session_id, agent_id=agent_id):
        from core.web.services.local_assistant.policy import LOCAL_RUNTIME_SOURCE_PREFIX

        # The task's identity survives a revoked lease or missing workspace.
        # Never recover the wider third-party grant when that local check fails.
        # Ordinary user turns in the same session keep the Agent's own policy.
        runtime_tool_grants = []
        runtime_tool_source = LOCAL_RUNTIME_SOURCE_PREFIX + "inactive"
    runtime_metadata: dict[str, Any] = {}
    from core.agent_plugins.runtime_extensions import (
        agent_plugin_proactive_runtime_metadata,
    )

    runtime_metadata.update(agent_plugin_proactive_runtime_metadata(context))
    agent_inbox_metadata = _current_turn_agent_inbox_metadata(context)
    if agent_inbox_metadata:
        runtime_metadata["agentInboxMessage"] = agent_inbox_metadata
    prepare_timings["agentLookupMs"] = s._elapsed_ms(stage_started_at)
    stage_started_at = s._perf_counter()
    prompt_snapshot_hint = (
        context.get("agent_prompt_snapshot")
        if isinstance(context.get("agent_prompt_snapshot"), dict)
        else None
    )
    challenge_deadline_at_ms = context.get("_challenge_task_deadline_at_ms")

    def interrupt_checker() -> str:
        manual_reason = s._get_turn_control_stop_reason(turn_control)
        if manual_reason:
            return manual_reason
        return _challenge_deadline_stop_reason(
            challenge_deadline_at_ms,
            turn_id=turn_id,
        )

    def pause_checker() -> str:
        """Boundary-pause reason for the operator-restart harvest.

        Kept strictly separate from ``interrupt_checker``: it never receives
        the stop event and never reaches the model-stream cancel probe or the
        tool cancel probe, so a pause only unwinds the turn at the agent's
        run_loop step boundaries while in-flight calls finish.
        """
        return s._get_turn_control_pause_reason(turn_control)

    consumed_guidance_keys: set[str] = set()
    guidance_event = getattr(turn_control, "guidance_event", None)

    def guidance_provider() -> list[str]:
        """Drain new operator steer guidance for the running turn.

        Polled by the agent at iteration boundaries so a mid-turn steer reaches
        the next model request of the same turn (Codex-style steer).

        Consumption dedup keys on journal submission identity (event id, with
        sequence/text fallbacks for degenerate rows), never on text content:
        two identical guidance submissions in one turn are two distinct
        interventions and both must reach the model.
        """
        if isinstance(guidance_event, threading.Event):
            guidance_event.clear()
        guidance_turn_id = str(getattr(turn_control, "turn_id", "") or turn_id).strip()
        if not guidance_turn_id:
            return []
        try:
            events = s._load_session_conversation_events_cached(session_id)
        except Exception:
            return []
        from .turn_steer import drain_guidance_events

        return drain_guidance_events(session_id, guidance_turn_id, events, consumed_guidance_keys)

    if isinstance(guidance_event, threading.Event):
        guidance_provider._vibelution_guidance_event = guidance_event

    # The LLM adapter receives a bound ``current_stop_reason`` method, so the
    # capability marker must live on the session-owned checker before the
    # Agent wraps it. Provider HTTP abort keeps a user stop responsive while a
    # Chat Completions stream is still in flight; Challenge turns additionally
    # abort on their deadline through the same checker.
    interrupt_checker._vibelution_chat_provider_abort_enabled = True
    attach_stop_event(interrupt_checker, getattr(turn_control, "stop_event", None))
    try:
        if accepted_prompt_config is not None:
            agent_prompt_snapshot = accepted_prompt_config["promptSnapshot"]
        else:
            agent_prompt_snapshot = s._ensure_session_agent_prompt_snapshot(
                session_id,
                agent_instance,
                snapshot_hint=prompt_snapshot_hint,
                interrupt_checker=interrupt_checker,
            ) if agent_instance else {}
        agent_prompt_snapshot_block = s._render_agent_prompt_snapshot_block(agent_prompt_snapshot)
        prepare_timings["promptSnapshotMs"] = s._elapsed_ms(stage_started_at)
        if _abort_session_turn_for_stop(
            session_id=session_id,
            turn_id=turn_id,
            turn_control=turn_control,
            stage="prepare_prompt_snapshot",
            mental_model_enabled=mental_model_enabled,
            context=context,
            finish_worker=True,
        ):
            return
        prepare_timings["promptSnapshotIncluded"] = bool(agent_prompt_snapshot_block)
        prepare_timings["promptSnapshotReason"] = str(agent_prompt_snapshot.get("reason") or "").strip() if isinstance(agent_prompt_snapshot, dict) else ""
        stage_started_at = s._perf_counter()
        turn_attachments = s._normalize_message_attachments(context.get("attachments") or [])
        lightweight_chat_payload, lightweight_chat_payload_reason = s._lightweight_chat_payload_decision(
            context,
            attachments=turn_attachments,
        )
        # The operator planner receives its complete frozen evidence and emits
        # decisions only. Candidate materialization/execution belongs to the
        # operator services, not arbitrary tools inside the planning turn.
        operator_control_turn = (context.get("message_metadata") or {}).get("kind") in {
            "operator_planning_task",
            "operator_decision_task",
        }
        research_decision = _is_research_decision(context)
        effective_disable_tools = (
            research_decision
            or lightweight_chat_payload
            or supervised_judge_execution
            or operator_control_turn
        )
        prepare_timings["lightweightChatDecisionMs"] = s._elapsed_ms(stage_started_at)
        prepare_timings["lightweightChatPayload"] = lightweight_chat_payload
        prepare_timings["lightweightChatPayloadReason"] = lightweight_chat_payload_reason
        stage_started_at = s._perf_counter()
        agent_context_packet = (
            s.build_agent_context(
                agent_id,
                session_id=session_id,
                run_id=turn_id,
                agent_snapshot=agent_instance,
                include_prompt_template_context=accepted_prompt_config is None and not bool(agent_prompt_snapshot_block),
                interrupt_checker=interrupt_checker,
            )
            if agent_id and not research_decision
            else None
        )
        prepare_timings["agentContextBuildMs"] = s._elapsed_ms(stage_started_at)
        prepare_timings["agentContextBuildSkipped"] = bool(agent_id and agent_context_packet is None)
        if agent_context_packet is not None:
            # 与 chat_room_service 的 agentContext. 前缀透出保持同一形态：
            # packet 内部子段（runtimeContextBlockMs 等）进 journal，线上可直接定位。
            for timing_key, timing_value in dict(getattr(agent_context_packet, "timings", {}) or {}).items():
                normalized_key = str(timing_key or "").strip()
                if normalized_key:
                    prepare_timings[f"agentContext.{normalized_key}"] = timing_value
        if _abort_session_turn_for_stop(
            session_id=session_id,
            turn_id=turn_id,
            turn_control=turn_control,
            stage="prepare_agent_context",
            mental_model_enabled=mental_model_enabled,
            context=context,
            finish_worker=True,
        ):
            return
    except AgentContextInterrupted as exc:
        _abort_session_turn_for_stop(
            session_id=session_id,
            turn_id=turn_id,
            turn_control=turn_control,
            stage=str(exc.stage or "").strip() or "prepare",
            mental_model_enabled=mental_model_enabled,
            context=context,
            finish_worker=True,
        )
        return
    agent_context_timings = (
        dict(getattr(agent_context_packet, "timings", {}) or {})
        if agent_context_packet is not None
        else {}
    )
    for timing_key, timing_value in agent_context_timings.items():
        normalized_key = str(timing_key or "").strip()
        if not normalized_key:
            continue
        prepare_timings[f"agentContext.{normalized_key}"] = timing_value
    agent_workspace = str((agent_instance or {}).get("workspacePath") or "").strip()
    memory_policy = (
        agent_context_packet.memory_policy
        if agent_context_packet is not None
        else (s.resolve_memory_policy_for_agent(agent_id) if agent_id else {})
    )
    memory_root = str(memory_policy.get("privateMemoryRoot") or "").strip()
    agent_workspace_path = (
        # _ensure_agent_workspace 已返回 resolve 后的绝对路径；再 .resolve() 是
        # 每回合一次的冗余 realpath（Windows 上是真实文件系统查询）。
        s.agent_directory_service._ensure_agent_workspace(str((agent_instance or {}).get("workspacePath") or ""))
        if agent_instance and str((agent_instance or {}).get("workspacePath") or "").strip()
        else session_workspace
    )
    supervised_workspace_override = s._supervised_workspace_override_path(context)
    stage_started_at = s._perf_counter()
    if local_assistant_task is not None:
        workspace_decision = None
        tool_workspace = local_assistant_task["workspace"]
    elif supervised_workspace_override is not None:
        workspace_decision = None
        tool_workspace = supervised_workspace_override
    else:
        workspace_decision = (
            s.evaluate_agent_workspace_write(
                agent_id,
                agent_workspace_path,
                purpose="chat_turn_tool_workspace",
                agent_snapshot=agent_instance,
            )
            if agent_id
            else None
        )
        tool_workspace = agent_workspace_path if not workspace_decision or workspace_decision.allowed else session_workspace
    prepare_timings["workspacePolicyMs"] = s._elapsed_ms(stage_started_at)
    prepare_timings["supervisedWorkspaceOverride"] = str(supervised_workspace_override or "")
    stage_started_at = s._perf_counter()
    llm_key_env_sync = s.sync_llm_key_env_from_persisted_user_env(context="chat_turn")
    prepare_timings["llmKeyEnvSyncMs"] = s._elapsed_ms(stage_started_at)
    prepare_timings["llmKeyEnvSyncOk"] = bool(llm_key_env_sync.get("ok"))
    prepare_timings["llmKeyEnvSyncedCount"] = int(llm_key_env_sync.get("syncedCount") or 0)
    prepare_timings["llmKeyEnvAlreadyPresentCount"] = int(llm_key_env_sync.get("alreadyPresentCount") or 0)
    prepare_timings["llmKeyEnvMissingCount"] = int(llm_key_env_sync.get("missingCount") or 0)
    if llm_key_env_sync.get("ok"):
        s._record_session_turn_lifecycle_event(
            session_id,
            "llm_key_env_synced",
            turn_id=turn_id,
            outcome="synced",
            fields=llm_key_env_sync,
        )
    else:
        s._record_session_turn_lifecycle_event(
            session_id,
            "llm_key_env_sync_failed",
            turn_id=turn_id,
            level="warning",
            outcome="failed",
            fields=llm_key_env_sync,
        )
    resolved_agent_llm = None
    if agent_instance:
        stage_started_at = s._perf_counter()
        try:
            per_turn_model_selection = context.get("model_selection")
            per_turn_model_selection = (
                dict(per_turn_model_selection)
                if isinstance(per_turn_model_selection, dict) and per_turn_model_selection
                else None
            )
            accepted_parameters = context.get("model_parameters")
            session_reasoning_effort = (
                str(accepted_parameters.get("reasoningEffort") or "")
                if isinstance(accepted_parameters, dict) and accepted_parameters
                else s._session_reasoning_effort_snapshot(session_id)
            )
            # A pinned per-turn reasoning effort outranks the session default;
            # an override without one keeps the session-level effort.
            turn_reasoning_effort = (
                str((per_turn_model_selection or {}).get("reasoningEffort") or "").strip()
                or session_reasoning_effort
            )
            resolved_agent_llm = s._resolve_session_agent_llm(
                agent_instance,
                llm_slot,
                reasoning_effort=turn_reasoning_effort,
            )
            resolved_agent_llm = _apply_per_turn_model_selection(
                resolved_agent_llm,
                per_turn_model_selection,
                context,
                agent_instance=agent_instance,
                session_id=session_id,
                turn_id=turn_id,
                llm_slot=llm_slot,
                reasoning_effort=turn_reasoning_effort,
            )
            resolved_agent_llm = _pin_resolved_agent_llm_to_challenge_route(
                resolved_agent_llm,
                context,
                agent_instance=agent_instance,
                session_id=session_id,
                turn_id=turn_id,
                llm_slot=llm_slot,
                reasoning_effort=session_reasoning_effort,
            )
        except s.SessionValidationError as exc:
            visible = str(exc)
            missing_model_id = s._extract_missing_agent_llm_model_id(visible)
            turn_error = s._make_local_runtime_turn_error(
                visible,
                lang=s.get_web_language(),
                error_type="agent_llm_resolution_failed",
                reason_code="agent_llm_model_missing" if missing_model_id else "agent_llm_resolution_failed",
                reason_summary=s.text_for(
                    s.get_web_language(),
                    zh="当前 Agent 绑定的对话模型不在模型库中",
                    en="The current Agent dialogue model is not present in the model library",
                )
                if missing_model_id
                else s.text_for(
                    s.get_web_language(),
                    zh="当前 Agent 的模型槽位无法解析",
                    en="The current Agent model slot could not be resolved",
                ),
                reason_detail=visible,
                turn_id=turn_id,
                model=missing_model_id,
                extra={"llmSlot": llm_slot, "agentId": agent_id},
            )
            s._record_session_turn_lifecycle_event(
                session_id,
                "agent_llm_resolve_failed",
                turn_id=turn_id,
                outcome="failed",
                fields={
                    "agentId": agent_id,
                    "llmSlot": llm_slot,
                    "errorType": type(exc).__name__,
                    "error": visible,
                },
            )
            s._persist_session_turn_runtime_error(
                session_id,
                turn_error,
                raw_error=visible,
                turn_id=turn_id,
                status="failed_runtime",
                work_run_summary=s.text_for(
                    s.get_web_language(),
                    zh="本轮在本地模型槽位解析阶段失败，未调用 provider。",
                    en="This turn failed while resolving the local model slot before any provider call.",
                ),
            )
            s._record_session_turn_lifecycle_event(
                session_id,
                "worker_finished",
                turn_id=turn_id,
                outcome="failed_runtime",
                fields={
                    "wasCurrentTurn": s._is_session_turn_current(session_id, turn_id),
                    "reason": "agent_llm_resolution_failed",
                },
            )
            s._set_session_running(session_id, False, turn_id=turn_id)
            s._clear_session_turn_control(session_id, turn_id=turn_id)
            s._publish_session_detail_snapshot(session_id)
            return
        prepare_timings["agentLlmResolveMs"] = s._elapsed_ms(stage_started_at)
    prepare_timings["totalPrepareMs"] = s._elapsed_ms(prepare_started_at)
    s._record_session_turn_lifecycle_event(
        session_id,
        "prepare_completed",
        turn_id=turn_id,
        outcome="completed",
        fields=s._session_turn_prepare_timing_log_fields(prepare_timings),
    )
    if _abort_session_turn_for_stop(
        session_id=session_id,
        turn_id=turn_id,
        turn_control=turn_control,
        stage="prepare_completed",
        mental_model_enabled=mental_model_enabled,
        context=context,
        finish_worker=True,
    ):
        return
    llm_model_id_for_turn = str(getattr(resolved_agent_llm, "model_id", "") or "") or s._session_agent_llm_slot_model_id(
        agent_instance or historical_agent,
        llm_slot,
    )
    llm_runtime_diagnostics = (
        resolved_agent_llm.log_fields()
        if resolved_agent_llm is not None
        else {"llmModelId": llm_model_id_for_turn}
    )
    source_collection_stage_task_auto_continue = s._source_collection_stage_task_context_metadata(context)
    # Native stage continuations carry the original task locator without the
    # stage name. The fetch reader validates that locator against the task.
    if (source_collection_stage_task_auto_continue
            and source_collection_stage_task_auto_continue.get("stageId") in {"", "extraction"}):
        runtime_metadata["sourceCollectionExtraction"] = source_collection_stage_task_auto_continue
    source_collection_stage_task_required_tools = s._source_collection_stage_task_required_tool_names(context)
    source_collection_stage_task_allowed_tools = s._source_collection_stage_task_allowed_tool_names(context)
    task_workspace = s._session_task_workspace_for_turn(
        context,
        session_workspace=session_workspace,
        default_workspace=tool_workspace,
    )
    task_workspace_context = (
        s._session_tool_workspace_override(
            tool_workspace,
            memory_workspace=agent_workspace_path if agent_instance else tool_workspace,
            task_workspace=task_workspace,
        )
        if task_workspace != Path(tool_workspace)
        else s._session_tool_workspace_override(
            tool_workspace,
            memory_workspace=agent_workspace_path if agent_instance else tool_workspace,
        )
    )
    allow_internal_auto_continue = _session_context_allows_internal_auto_continue(context)
    internal_auto_continue_max_turns = _session_context_internal_auto_continue_max_turns(context)
    prompt_cache_partition = s._session_prompt_cache_partition(
        session_id=session_id,
        agent_id=agent_id,
        llm_slot=llm_slot,
        model_id=llm_model_id_for_turn,
        prompt_template_id=str((agent_instance or {}).get("promptTemplateId") or "").strip(),
        prompt_snapshot_hash=str((agent_prompt_snapshot or {}).get("contentHash") or "").strip()
        if isinstance(agent_prompt_snapshot, dict)
        else "",
    )
    prompt_cache_scope = s._session_prompt_cache_scope(agent_id=agent_id)
    # postPrepareEventsMs：totalPrepareMs 之后、进入上下文管理器之前的一串
    # 同步遥测登记（worker_started/agent_runtime_resolved/prompt_cache_partition_bound/
    # execution registry×2/trace state/live output）。TTFT 批五实测这段占 96ms，
    # 需要独立锚点才能与 chatStateRead/contextManagers/agentCreate 分解对比。
    stage_started_at = s._perf_counter()
    s._record_session_turn_lifecycle_event(
        session_id,
        "worker_started",
        turn_id=turn_id,
        outcome="running",
        fields={
            "workspacePath": s._session_workspace_relative_path(session_id),
            "hasTurnControl": isinstance(turn_control, s.SessionTurnControl),
            "mentalModelEnabled": mental_model_enabled,
            "llmSlot": llm_slot,
            "llmModelId": llm_model_id_for_turn,
            "perTurnModelRef": str(
                ((context.get("model_selection") or {}) if isinstance(context.get("model_selection"), dict) else {}).get("modelRef") or ""
            ),
            "agentId": agent_id,
            "agentWorkspacePath": agent_workspace,
            "agentMemoryRoot": memory_root,
            "toolWorkspacePath": str(tool_workspace),
            "taskWorkspacePath": str(task_workspace),
            "taskWorkspaceIsolated": task_workspace != Path(tool_workspace),
            "toolWorkspaceScope": str(getattr(workspace_decision, "scope", "") or ""),
            "supervisedRuntimeRole": supervised_runtime_role,
            "supervisedRuntimeToolSource": (
                "supervised_baseline_self_edit"
                if supervised_runtime_tool_grants is not None
                else ("supervised_conversation_harness" if supervised_runtime_role else "")
            ),
            "externalRuntimePermissionProfile": external_runtime_permission_profile,
            **s._session_prompt_cache_log_fields(scope=prompt_cache_scope, partition=prompt_cache_partition),
            "executorWaitMs": s._elapsed_ms_between(context.get("_executor_submitted_at_monotonic"), prepare_started_at),
            "schedulerToWorkerStartedMs": s._elapsed_ms_between(
                context.get("_scheduler_started_at_monotonic") or context.get("_scheduler_scheduled_at_monotonic"),
                s._perf_counter(),
            ),
            "hasAgentContextPacket": agent_context_packet is not None,
            "lightweightChatPayload": lightweight_chat_payload,
            "lightweightChatPayloadReason": lightweight_chat_payload_reason,
            "disableTools": effective_disable_tools,
            "supervisedJudgeExecution": supervised_judge_execution,
            "compactResearchDecision": research_decision,
            "internalAutoContinueAllowed": allow_internal_auto_continue,
            "internalAutoContinueMaxTurns": internal_auto_continue_max_turns,
            "sourceCollectionStageTaskAutoContinue": bool(source_collection_stage_task_auto_continue),
            "sourceCollectionStageTaskId": source_collection_stage_task_auto_continue.get("taskId", ""),
            "sourceCollectionStageRunId": source_collection_stage_task_auto_continue.get("runId", ""),
            **prepare_timings,
        },
    )
    s._record_session_turn_lifecycle_event(
        session_id,
        "agent_runtime_resolved",
        turn_id=turn_id,
        outcome="resolved" if agent_instance else "fallback",
        fields={
            "mode": "chat",
            "agentId": agent_id,
            "agentCode": str((agent_instance or {}).get("agentCode") or "").strip(),
            "dialogueModelId": s.agent_dialogue_model_id(agent_instance),
            "llmSlot": llm_slot,
            "llmModelId": llm_model_id_for_turn,
            "promptTemplateId": str((agent_instance or {}).get("promptTemplateId") or "").strip(),
            "roleKey": str((agent_instance or {}).get("roleKey") or "").strip(),
            "source": "AgentLlmBindings" if agent_instance else "missing_agent",
            "acceptedModelParameters": dict(context.get("model_parameters") or {}),
            **s._session_prompt_cache_log_fields(scope=prompt_cache_scope, partition=prompt_cache_partition),
            **(resolved_agent_llm.log_fields() if resolved_agent_llm is not None else {}),
        },
    )
    s._record_session_turn_lifecycle_event(
        session_id,
        "prompt_cache_partition_bound",
        turn_id=turn_id,
        outcome="bound",
        fields={
            "scope": prompt_cache_scope,
            **s._session_prompt_cache_log_fields(scope=prompt_cache_scope, partition=prompt_cache_partition),
            "agentId": agent_id,
            "llmSlot": llm_slot,
            "llmModelId": llm_model_id_for_turn,
        },
    )
    s._record_session_execution_registry_event(
        session_id,
        turn_id,
        "main_agent_loop",
        "running",
        details={"workspacePath": s._session_workspace_relative_path(session_id)},
    )
    s._record_session_execution_registry_event(
        session_id,
        turn_id,
        "mental_model",
        "enabled" if mental_model_enabled else "disabled",
        details={"perTurnOption": mental_model_enabled},
    )
    s._record_session_turn_trace_event(
        session_id,
        turn_id,
        "state",
        {"phase": "worker_started", "workspacePath": s._session_workspace_relative_path(session_id)},
        status="running",
        summary="Chat turn worker started.",
    )
    s._set_session_turn_progress_live_output(session_id, "agent_prepare", turn_id=turn_id)
    prepare_timings["postPrepareEventsMs"] = s._elapsed_ms(stage_started_at)
    runtime_agent_cache: dict[str, Any] | None = None
    try:
        if agent_id and (not agent_instance or current_agent_status == "archived"):
            status = current_agent_status or str((historical_agent or {}).get("status") or "").strip().lower()
            reason = "archived_agent" if status == "archived" else "missing_agent"
            visible = s._session_agent_unavailable_message(reason, lang=s.get_web_language())
            s._record_session_agent_unavailable_event(
                session_id,
                agent_id=agent_id,
                reason=reason,
                agent_status=status,
            )
            s._persist_session_turn_result(
                session_id,
                {
                    "status": "failed_runtime",
                    "summary": visible,
                    "raw_output": visible,
                    "error": visible,
                    "outcome": "blocked",
                    "metadata": {"reason": reason},
                },
                mental_model_enabled=mental_model_enabled,
                session_workspace=session_workspace,
                active_task_hint=context.get("active_task"),
                user_message_source=str(context.get("user_message_source") or "").strip(),
                turn_id=turn_id,
            )
            return
        from core.web.services.agent_perception.access import host_user_sources, perception_turn_scope
        from core.web.services.agent_perception.runtime import bind_perception_turn

        # chatStateReadMs：perception 来源判定需要读一次 session chat state；
        # 批五前每次读都走 SQLite reader + JSON decode，是 C 段暗区之一。
        stage_started_at = s._perf_counter()
        perception_background = str(context.get("user_message_source") or "") == "agent_perception"
        if not perception_background:
            session_state = s.load_session_chat_state(s.PROJECT_ROOT, session_id) or {}
            session_metadata = session_state.get("metadata") or {}
            perception_background = (
                isinstance(session_metadata, dict)
                and session_metadata.get("source") == "agent_perception"
            )
        prepare_timings["chatStateReadMs"] = s._elapsed_ms(stage_started_at)
        # contextManagersMs：五个上下文管理器的 __enter__（active_agent_runtime/
        # mental override/task workspace/perception bind+scope）每轮执行的探测成本。
        stage_started_at = s._perf_counter()
        with (
            s.active_agent_runtime(
                agent_id,
                session_id=session_id,
                turn_id=turn_id,
                supervised_role=supervised_runtime_role,
                runtime_tool_grants=runtime_tool_grants,
                runtime_tool_source=runtime_tool_source,
                turn_message_source=normalized_turn_message_source,
                runtime_metadata=runtime_metadata,
            ),
            s.mental_model_enabled_override(mental_model_enabled),
            task_workspace_context,
            bind_perception_turn(session_id, turn_id, required=perception_background),
            perception_turn_scope(
                agent_id, requested_sources=host_user_sources(context),
                trigger="background" if perception_background else "task",
                session_id=session_id, turn_id=turn_id,
            ),
        ):
            prepare_timings["contextManagersMs"] = s._elapsed_ms(stage_started_at)
            if _abort_session_turn_for_stop(
                session_id=session_id,
                turn_id=turn_id,
                turn_control=turn_control,
                stage="initial",
                mental_model_enabled=mental_model_enabled,
                context=context,
                finish_worker=False,
            ):
                return

            with s._capture_session_ui_stream(session_id, turn_capture, mental_model_enabled=mental_model_enabled):
                s._record_session_turn_lifecycle_event(
                    session_id,
                    "ui_capture_started",
                    turn_id=turn_id,
                    outcome="running",
                    fields={
                        "mentalModelEnabled": mental_model_enabled,
                    },
                )
                agent_prompt_template_id = str((agent_instance or {}).get("promptTemplateId") or "").strip()
                stage_started_at = s._perf_counter()
                runtime_agent, runtime_agent_cache = s._acquire_chat_agent_for_session(
                    session_id,
                    tool_workspace,
                    agent_instance=agent_instance,
                    llm_slot=llm_slot,
                    resolved_llm=resolved_agent_llm,
                    mode="supervised_evolution" if supervised_runtime_role else "chat",
                    prompt_snapshot_hash=str((agent_prompt_snapshot or {}).get("contentHash") or "").strip()
                    if isinstance(agent_prompt_snapshot, dict)
                    else "",
                )
                structured_output_setter = getattr(
                    runtime_agent,
                    "set_turn_structured_output_contract",
                    None,
                )
                if callable(structured_output_setter):
                    structured_output_setter(
                        _research_task_structured_output_contract(
                            context,
                            session_id=session_id,
                            turn_id=turn_id,
                        )
                    )
                judge_execution_configurer = getattr(
                    runtime_agent,
                    "set_supervised_judge_execution_profile",
                    None,
                )
                if callable(judge_execution_configurer):
                    judge_execution_configurer(supervised_judge_execution)
                configure_research = getattr(runtime_agent, "set_research_decision_profile", None)
                if callable(configure_research):
                    configure_research(research_decision)
                agent_create_ms = s._elapsed_ms(stage_started_at)
                # agentCreateMs 透出到 journal prepareTimings（此前只在 agent_created
                # 事件里），与 postPrepareEvents/chatStateRead/contextManagers 同一
                # 时间线，便于重启后分解 D 段收益。
                prepare_timings["agentCreateMs"] = agent_create_ms
                if _abort_session_turn_for_stop(
                    session_id=session_id,
                    turn_id=turn_id,
                    turn_control=turn_control,
                    stage="prepare_agent_runtime",
                    mental_model_enabled=mental_model_enabled,
                    context=context,
                    finish_worker=False,
                ):
                    return
                attachments = s._normalize_message_attachments(context.get("attachments") or [])
                resolved_llm_model_id = str(getattr(resolved_agent_llm, "model_id", "") or "").strip() or s._session_agent_llm_slot_model_id(
                    agent_instance or historical_agent,
                    llm_slot,
                )
                prompt_cache_partition = s._session_prompt_cache_partition(
                    session_id=session_id,
                    agent_id=agent_id,
                    llm_slot=llm_slot,
                    llm_model_id=resolved_llm_model_id,
                    prompt_template_id=agent_prompt_template_id,
                    prompt_snapshot_hash=str((agent_prompt_snapshot or {}).get("contentHash") or "").strip()
                    if isinstance(agent_prompt_snapshot, dict)
                    else "",
                )
                prompt_cache_scope = s._session_prompt_cache_scope(agent_id=agent_id)
                s._record_session_turn_lifecycle_event(
                    session_id,
                    "agent_created",
                    turn_id=turn_id,
                    outcome="running",
                    fields={
                        "agentType": type(runtime_agent).__name__,
                        "workspacePath": s._session_workspace_relative_path(session_id),
                        "toolWorkspacePath": str(tool_workspace),
                        "dialogueModelId": s.agent_dialogue_model_id(agent_instance or historical_agent),
                        "llmSlot": llm_slot,
                        "llmModelId": resolved_llm_model_id,
                        "agentId": agent_id,
                        "promptTemplateId": agent_prompt_template_id,
                        "promptSnapshotIncluded": bool(agent_prompt_snapshot_block),
                        "promptSnapshotContentHash": str((agent_prompt_snapshot or {}).get("contentHash") or "").strip()
                        if isinstance(agent_prompt_snapshot, dict)
                        else "",
                        **s._session_prompt_cache_log_fields(scope=prompt_cache_scope, partition=prompt_cache_partition),
                        "attachmentCount": len(attachments),
                        "agentCreateMs": agent_create_ms,
                        "agentRuntimeCacheStatus": str(runtime_agent_cache.get("status") or ""),
                        "agentRuntimeCacheHit": bool(runtime_agent_cache.get("hit")),
                        "agentRuntimeCacheEntryCount": s._coerce_nonnegative_int(
                            runtime_agent_cache.get("entryCount") or 0
                        ),
                        "lightweightChatPayload": lightweight_chat_payload,
                        "lightweightChatPayloadReason": lightweight_chat_payload_reason,
                        "disableTools": effective_disable_tools,
                        "supervisedJudgeExecution": supervised_judge_execution,
                        **(resolved_agent_llm.log_fields() if resolved_agent_llm is not None else {}),
                    },
                )
                mental_override_configurer = getattr(runtime_agent, "set_mental_model_enabled_override", None)
                if callable(mental_override_configurer):
                    mental_override_configurer(mental_model_enabled)
                runtime_status_override_configurer = getattr(
                    runtime_agent,
                    "set_runtime_status_enabled_override",
                    None,
                )
                if callable(runtime_status_override_configurer):
                    runtime_status_override_configurer(runtime_status_enabled)
                tail_config_setter = getattr(runtime_agent, "set_turn_status_tail_config", None)
                if callable(tail_config_setter):
                    raw_tail = context.get("turn_status_tail")
                    tail_config_setter(raw_tail if isinstance(raw_tail, dict) else None)
                tail_context_setter = getattr(runtime_agent, "set_turn_status_tail_context", None)
                if callable(tail_context_setter):
                    active_task = context.get("active_task")
                    task_text = ""
                    if isinstance(active_task, dict):
                        task_text = str(
                            active_task.get("title")
                            or active_task.get("summary")
                            or active_task.get("goal")
                            or ""
                        ).strip()
                    user_message = str(context.get("user_message") or "").strip()
                    if not task_text and user_message:
                        task_text = user_message[:200]
                    tail_context_setter(
                        session_id=str(session_id or "").strip(),
                        agent_id=str(agent_id or "").strip(),
                        task=task_text,
                        worktree="",
                        cache_hint=None,
                    )
                static_runtime_context_seed = getattr(runtime_agent, "seed_static_runtime_context", None)
                runtime_context_seed = getattr(runtime_agent, "seed_runtime_context", None)
                volatile_runtime_context_seed = getattr(runtime_agent, "seed_volatile_runtime_context", None)
                stop_configurer = getattr(runtime_agent, "set_turn_interrupt_checker", None)
                if callable(stop_configurer):
                    stop_configurer(interrupt_checker)
                pause_configurer = getattr(runtime_agent, "set_turn_pause_checker", None)
                if callable(pause_configurer):
                    pause_configurer(pause_checker)
                history_assembly_started_at = s._perf_counter()
                raw_history_messages = list(context.get("history_messages") or [])
                seedable_history_messages = s._history_messages_for_agent_seed(
                    raw_history_messages,
                    exclude_turn_id=turn_id,
                )
                conversation_ledger_events = s._load_session_conversation_events_cached(session_id)
                conversation_context_events = [
                    event
                    for event in conversation_ledger_events
                    if str(getattr(event, "turn_id", "") or "").strip() != str(turn_id or "").strip()
                ]
                if not conversation_context_events:
                    conversation_context_events = None
                normalized_user_message_source = str(context.get("user_message_source") or "").strip()
                history_seed_profile = "agent_inbox" if normalized_user_message_source == "agent_inbox" else "full"
                context_assembly_kwargs = {
                    "session_id": session_id,
                    "current_turn_id": turn_id,
                    "ledger_events": conversation_context_events,
                    "history_seed_profile": history_seed_profile,
                    "tool_result_replacement_char_limit": 900 if history_seed_profile == "agent_inbox" else 12_000,
                }
                if history_seed_profile == "full":
                    context_assembly_kwargs["recent_message_limit"] = None
                    # Micro-compaction tier seed decision: only project old
                    # whitelisted tool results when the history alone already
                    # sits at or above the agent's micro trigger line (the
                    # full model input is strictly larger). Read-time only.
                    micro_assembly_kwargs_provider = getattr(
                        runtime_agent, "micro_compact_assembly_kwargs", None
                    )
                    if callable(micro_assembly_kwargs_provider):
                        micro_assembly_kwargs = micro_assembly_kwargs_provider(
                            seedable_history_messages
                        )
                        if micro_assembly_kwargs:
                            context_assembly_kwargs.update(micro_assembly_kwargs)
                context_assembly = s.assemble_conversation_context(
                    seedable_history_messages,
                    **context_assembly_kwargs,
                )
                history_messages = context_assembly.history_messages
                history_assembly_ms = s._elapsed_ms(history_assembly_started_at)
                # The ledger walk above is the heaviest pre-run stage on large
                # sessions; a stop that landed mid-assembly must not wait for
                # the remaining seed/composition stages too.
                if _abort_session_turn_for_stop(
                    session_id=session_id,
                    turn_id=turn_id,
                    turn_control=turn_control,
                    stage="prepare_history_assembly",
                    mental_model_enabled=mental_model_enabled,
                    context=context,
                    finish_worker=False,
                ):
                    return
                # Inbox read receipt (sent -> read): the assembly survived the
                # stop race, so this turn's context actually carries the inbox
                # message. Best-effort; never breaks the turn.
                _mark_agent_inbox_turn_messages_read(session_id, turn_id=turn_id, context=context)
                full_history_message_count = len(seedable_history_messages)
                runtime_context_segments = (
                    s._session_context_segments_without_prompt_template(
                        getattr(agent_context_packet, "context_segments", []) if agent_context_packet is not None else []
                    )
                    if agent_context_packet is not None
                    else []
                )
                prompt_snapshot_segment = s._prompt_snapshot_context_segment(agent_prompt_snapshot_block, agent_prompt_snapshot)
                if prompt_snapshot_segment:
                    runtime_context_segments.insert(0, prompt_snapshot_segment)
                # TTFT 批六 A8 暗区锚点：historyAssemblyMs 与 totalSeedMs 之间
                # 的三步（research budget 段会再读一次 chat state、guidance
                # 上下文、skill contract 刷新）。仅观测，不改变行为。
                stage_started_at = s._perf_counter()
                research_thinking_budget_segment = build_research_thinking_budget_segment(
                    session_id,
                    project_root=s.PROJECT_ROOT,
                    load_chat_state=s.load_session_chat_state,
                )
                prepare_timings["researchBudgetMs"] = s._elapsed_ms(stage_started_at)
                if research_thinking_budget_segment:
                    # Appended last so the hard budget line sits at the tail of
                    # the static system context (recency advantage).
                    runtime_context_segments.append(research_thinking_budget_segment)
                static_runtime_context_block = s._session_context_segments_block(runtime_context_segments, "cache_prefix")
                dynamic_runtime_context_block = s._session_context_segments_block(runtime_context_segments, "volatile_turn")
                runtime_context_block = (
                    str(getattr(agent_context_packet, "context_block", "") or "").strip()
                    if agent_context_packet is not None
                    else ""
                )
                if runtime_context_block and not static_runtime_context_block and not dynamic_runtime_context_block:
                    dynamic_runtime_context_block = runtime_context_block
                supervised_workspace_context_block = ""
                if supervised_workspace_override is not None:
                    resolved_tool_workspace = Path(tool_workspace).resolve()
                    supervised_workspace_context_block = "\n".join(
                        [
                            "## Supervised Execution Workspace",
                            f"RepositoryRoot: {resolved_tool_workspace}",
                            f"ToolWorkspace: {resolved_tool_workspace}",
                            "AgentWorkspace is identity/private-memory only; do not use it as CLI cwd.",
                            "Use RepositoryRoot or ToolWorkspace for repository commands and file operations.",
                        ]
                    )
                    dynamic_runtime_context_block = "\n\n".join(
                        part
                        for part in (dynamic_runtime_context_block, supervised_workspace_context_block)
                        if str(part or "").strip()
                    ).strip()
                if local_assistant_task is not None:
                    dynamic_runtime_context_block = "\n\n".join(filter(None, (
                        dynamic_runtime_context_block, task_assignment_context(local_assistant_task),
                    )))
                runtime_context_block = "\n\n".join(
                    part
                    for part in (static_runtime_context_block, dynamic_runtime_context_block)
                    if str(part or "").strip()
                ).strip()
                stage_started_at = s._perf_counter()
                guidance_context_block = s._recent_session_guidance_context_block(session_id)
                prepare_timings["guidanceContextMs"] = s._elapsed_ms(stage_started_at)
                skill_invocation = context.get("skill_invocation")
                skill_runtime_context_block = s._skill_runtime_context_from_invocation(skill_invocation)
                stage_started_at = s._perf_counter()
                active_skill_contract = s.refresh_active_skill_contract_status(context.get("active_skill_contract"))
                prepare_timings["skillContractMs"] = s._elapsed_ms(stage_started_at)
                active_skill_context_block = (
                    ""
                    if skill_runtime_context_block
                    else s._active_skill_runtime_context_from_contract(active_skill_contract)
                )
                skill_runtime_context_included = False
                active_skill_context_included = False
                dynamic_runtime_context_included = False
                seed_started_at = s._perf_counter()
                static_runtime_context_seed_ms = 0
                runtime_context_seed_ms = 0
                skill_context_seed_ms = 0
                active_skill_context_seed_ms = 0
                host_context_marker = getattr(runtime_agent, "mark_runtime_context_seeded_by_host", None)
                core_prompt_snapshot_marker = getattr(
                    runtime_agent,
                    "mark_core_prompt_snapshot_seeded_by_host",
                    None,
                )
                host_seeded_agent_context = False
                if static_runtime_context_block:
                    static_stage_started_at = s._perf_counter()
                    if callable(static_runtime_context_seed):
                        static_runtime_context_seed(static_runtime_context_block)
                        host_seeded_agent_context = True
                    elif callable(runtime_context_seed):
                        legacy_context_block = (
                            runtime_context_block
                            if dynamic_runtime_context_block and not callable(volatile_runtime_context_seed)
                            else static_runtime_context_block
                        )
                        runtime_context_seed(legacy_context_block)
                        host_seeded_agent_context = True
                        dynamic_runtime_context_included = legacy_context_block == runtime_context_block and bool(
                            dynamic_runtime_context_block
                        )
                    static_runtime_context_seed_ms = s._elapsed_ms(static_stage_started_at)
                if host_seeded_agent_context and callable(host_context_marker):
                    host_context_marker()
                core_prompt_snapshot_seeded = (
                    host_seeded_agent_context
                    and bool(prompt_snapshot_segment)
                    and int((agent_prompt_snapshot or {}).get("corePromptSchemaVersion") or 0) > 0
                )
                if callable(core_prompt_snapshot_marker):
                    core_prompt_snapshot_marker(core_prompt_snapshot_seeded)
                if dynamic_runtime_context_block and callable(volatile_runtime_context_seed):
                    runtime_stage_started_at = s._perf_counter()
                    volatile_runtime_context_seed(dynamic_runtime_context_block)
                    dynamic_runtime_context_included = True
                    runtime_context_seed_ms = s._elapsed_ms(runtime_stage_started_at)
                if skill_runtime_context_block:
                    skill_stage_started_at = s._perf_counter()
                    if callable(volatile_runtime_context_seed):
                        volatile_runtime_context_seed(skill_runtime_context_block)
                        skill_runtime_context_included = True
                    skill_context_seed_ms = s._elapsed_ms(skill_stage_started_at)
                    s._record_session_skill_command_event(
                        session_id,
                        turn_id=turn_id,
                        invocation=skill_invocation,
                        outcome="routed",
                    )
                if active_skill_context_block:
                    active_skill_stage_started_at = s._perf_counter()
                    if callable(volatile_runtime_context_seed):
                        volatile_runtime_context_seed(active_skill_context_block)
                        active_skill_context_included = True
                    active_skill_context_seed_ms = s._elapsed_ms(active_skill_stage_started_at)
                s._record_session_turn_lifecycle_event(
                    session_id,
                    "history_assembled",
                    turn_id=turn_id,
                    outcome="running",
                    fields={
                        "rawHistoryMessageCount": len(list(context.get("history_messages") or [])),
                        "fullSeedableHistoryMessageCount": full_history_message_count,
                        "assembledHistoryMessageCount": len(history_messages),
                        "historyLedgerEventCount": len(context_assembly.events),
                        "historyIncludedEventCount": len(context_assembly.included_event_ids),
                        "historyOmittedEventCount": context_assembly.omitted_event_count,
                        "historyCheckpointEventId": context_assembly.checkpoint_event_id,
                        "agentRuntimeContextIncluded": bool(static_runtime_context_block),
                        "staticRuntimeContextIncluded": bool(static_runtime_context_block),
                        "promptSnapshotIncluded": bool(agent_prompt_snapshot_block),
                        "promptSnapshotContentHash": str((agent_prompt_snapshot or {}).get("contentHash") or "").strip()
                        if isinstance(agent_prompt_snapshot, dict)
                        else "",
                        "corePromptSnapshotSeeded": core_prompt_snapshot_seeded,
                        "corePromptSchemaVersion": int(
                            (agent_prompt_snapshot or {}).get("corePromptSchemaVersion") or 0
                        ),
                        "dynamicRuntimeContextIncluded": dynamic_runtime_context_included,
                        "dynamicRuntimeContextAvailable": bool(dynamic_runtime_context_block),
                        "supervisedWorkspaceContextIncluded": bool(supervised_workspace_context_block),
                        "dynamicRuntimeContextOmittedFromModelInput": bool(dynamic_runtime_context_block)
                        and not dynamic_runtime_context_included,
                        "runtimeContextSegmentCount": len(runtime_context_segments),
                        "agentRuntimeContextSkipped": bool(lightweight_chat_payload),
                        "guidanceContextIncluded": False,
                        "guidanceContextAvailable": bool(guidance_context_block),
                        "guidanceContextOmittedFromModelInput": bool(guidance_context_block),
                        "skillRuntimeContextIncluded": skill_runtime_context_included,
                        "skillRuntimeContextAvailable": bool(skill_runtime_context_block),
                        "skillRuntimeContextOmittedFromModelInput": bool(skill_runtime_context_block)
                        and not skill_runtime_context_included,
                        "skillRuntimeContextPlacement": (
                            "before_current_user"
                            if skill_runtime_context_included
                            else "omitted_no_volatile_context_seed"
                            if skill_runtime_context_block
                            else ""
                        ),
                        "activeSkillContractAvailable": bool(active_skill_contract),
                        "activeSkillContextIncluded": active_skill_context_included,
                        "activeSkillContextAvailable": bool(active_skill_context_block),
                        "activeSkillContextOmittedFromModelInput": bool(active_skill_context_block)
                        and not active_skill_context_included,
                        "activeSkillContextPlacement": (
                            "before_current_user"
                            if active_skill_context_included
                            else "omitted_no_volatile_context_seed"
                            if active_skill_context_block
                            else ""
                        ),
                        "activeSkillContractStatus": str((active_skill_contract or {}).get("status") or "").strip(),
                        "activeSkillContractSkillHash": str((active_skill_contract or {}).get("skillHash") or "").strip(),
                        "lightweightChatPayload": lightweight_chat_payload,
                        "lightweightChatPayloadReason": lightweight_chat_payload_reason,
                        "disableTools": effective_disable_tools,
                        "supervisedJudgeExecution": supervised_judge_execution,
                        "restoreAvailable": callable(getattr(runtime_agent, "seed_chat_history", None)),
                        "staticRuntimeContextSeedAvailable": callable(static_runtime_context_seed),
                        "runtimeContextSeedAvailable": callable(runtime_context_seed),
                        "volatileRuntimeContextSeedAvailable": callable(volatile_runtime_context_seed),
                        "historyAssemblyMs": history_assembly_ms,
                        "staticRuntimeContextSeedMs": static_runtime_context_seed_ms,
                        "runtimeContextSeedMs": runtime_context_seed_ms,
                        "skillContextSeedMs": skill_context_seed_ms,
                        "activeSkillContextSeedMs": active_skill_context_seed_ms,
                        "totalSeedMs": s._elapsed_ms(seed_started_at),
                    },
                )

                preflight_stop_reason = s._get_turn_control_stop_reason(turn_control)
                if preflight_stop_reason:
                    s._record_session_turn_lifecycle_event(
                        session_id,
                        "stop_observed",
                        turn_id=turn_id,
                        outcome="stopped",
                        fields={
                            "stage": "preflight",
                            "stopReason": trim_lines(preflight_stop_reason, max_lines=2),
                        },
                    )
                    # History seeding still precedes the first model request.
                    stopped_result = s._build_stopped_turn_result(preflight_stop_reason)
                    stopped_result["llm_usage"] = {"source": "not_called"}
                    s._persist_session_turn_result(
                        session_id,
                        stopped_result,
                        mental_model_enabled=mental_model_enabled,
                        active_task_hint=context.get("active_task"),
                        user_message_source=str(context.get("user_message_source") or "").strip(),
                        turn_id=turn_id,
                    )
                    return

                user_message = str(context.get("user_message") or "").strip()
                # 意图对齐 gate（设计 §4.4 时点 1）：turn 前确定性 packet 注入。
                # 纯增量维护段：fail-open、不短路 turn、不产出 assistant 内容、
                # 不改 submit/admission/Journal 时序（§6.2-4）。
                _inject_intent_alignment_packet(session_id, user_message, runtime_agent)
                # TTFT 批六 B 段暗区锚点：totalSeedMs 之后、模型请求之前的
                # 逐段观测。仅观测，不改变行为；缺锚（提前返回）时省略。
                stage_started_at = s._perf_counter()
                llm_attachments = s._build_llm_image_attachments(session_id, attachments)
                prepare_timings["imageAttachmentsMs"] = s._elapsed_ms(stage_started_at)
                if attachments:
                    s._record_session_turn_trace_event(
                        session_id,
                        turn_id,
                        "attachments",
                        {
                            "attachmentCount": len(attachments),
                            "llmAttachmentCount": len(llm_attachments),
                            "attachments": s._safe_attachment_log_summary(attachments),
                        },
                        status="running",
                        summary="User image attachments prepared for this turn.",
                    )
                stage_started_at = s._perf_counter()
                context_composition = s._build_last_context_composition(
                    conversation={
                        "id": session_id,
                        "agentId": agent_id,
                        "_agent": agent_instance or historical_agent,
                    },
                    turn_id=turn_id,
                    user_message=user_message,
                    history_messages=history_messages,
                    active_task=context.get("active_task"),
                    runtime_context_block=static_runtime_context_block,
                    dynamic_runtime_context_block=dynamic_runtime_context_block,
                    dynamic_runtime_context_included=dynamic_runtime_context_included,
                    runtime_context_segments=runtime_context_segments,
                    guidance_context_block=guidance_context_block,
                    guidance_context_included=False,
                    skill_runtime_context_block=skill_runtime_context_block,
                    skill_runtime_context_included=skill_runtime_context_included,
                    active_skill_context_block=active_skill_context_block,
                    active_skill_context_included=active_skill_context_included,
                    attachments=attachments,
                    prompt_cache_partition=prompt_cache_partition,
                )
                prepare_timings["contextCompositionMs"] = s._elapsed_ms(stage_started_at)
                context_composition["contextAssembly"] = context_assembly.to_composition_patch()
                context_cache = (
                    context_composition.get("cache")
                    if isinstance(context_composition.get("cache"), dict)
                    else {}
                )
                stage_started_at = s._perf_counter()
                s._append_session_conversation_event(
                    session_id,
                    turn_id,
                    s.EVENT_TURN_CONTEXT,
                    status="recorded",
                    payload={
                        "historyMessageCount": len(history_messages),
                        "ledgerEventCount": len(conversation_ledger_events),
                        "historyLedgerEventCount": len(context_assembly.events),
                        "includedEventIds": list(context_assembly.included_event_ids),
                        "omittedEventCount": context_assembly.omitted_event_count,
                        "contextAssembly": context_assembly.to_composition_patch(),
                        # Pre-LLM latency decomposition; the runtime summary and
                        # conversation log can both go stale/missing for chat turns,
                        # but the turn journal is the durable per-turn authority.
                        "prepareTimings": s._session_turn_context_prepare_timings(
                            prepare_timings,
                            history_assembly_ms=history_assembly_ms,
                            executor_wait_ms=s._elapsed_ms_between(
                                context.get("_executor_submitted_at_monotonic"),
                                prepare_started_at,
                            ),
                        ),
                    },
                    source="session_context_assembler",
                )
                # journal 写的耗时只能在本 payload 之后测得（自引用进不了上面
                # 的 prepareTimings 快照），由尾部 prepare_tail_timings 事件透出。
                prepare_timings["turnContextJournalMs"] = s._elapsed_ms(stage_started_at)
                s._record_session_turn_lifecycle_event(
                    session_id,
                    "context_composition_recorded",
                    turn_id=turn_id,
                    outcome="recorded",
                    fields={
                        "segmentCount": len(context_composition.get("segments") or []),
                        "totalChars": s._coerce_nonnegative_int(context_composition.get("totalChars") or 0),
                        "totalTokens": s._coerce_nonnegative_int(context_composition.get("totalTokens") or 0),
                        "limitTokens": s._coerce_nonnegative_int(context_composition.get("limitTokens") or 0),
                        "limitSource": str(context_composition.get("limitSource") or "").strip(),
                        "limitModelId": str(context_composition.get("limitModelId") or "").strip(),
                        "limitAgentId": str(context_composition.get("limitAgentId") or "").strip(),
                        "schemaVersion": s._coerce_nonnegative_int(context_composition.get("schemaVersion") or 0),
                        "cacheableSegmentCount": s._coerce_nonnegative_int(
                            context_cache.get("cacheableSegmentCount") or 0
                        ),
                        "volatileSegmentCount": s._coerce_nonnegative_int(
                            context_cache.get("volatileSegmentCount") or 0
                        ),
                    },
                )
                s._set_session_live_context_composition(session_id, context_composition, turn_id=turn_id)
                # History image rebuild: retained-window user turns with image
                # attachments go out as multimodal content blocks so the model
                # can see prior-turn images. Runs after ledger windowing and
                # compaction (images follow the text history lifecycle) and
                # after every char/token telemetry snapshot above.
                stage_started_at = s._perf_counter()
                history_messages = s._seed_history_messages_with_image_attachments(
                    session_id,
                    history_messages,
                    agent_instance=agent_instance or historical_agent,
                )
                prepare_timings["seedImagesMs"] = s._elapsed_ms(stage_started_at)
                # Context composition is already available through live output and the
                # conversation journal.  A durable WorkRun rewrite here blocks the
                # imminent model request and is immediately superseded by model_request.
                if not _proactive_turn_is_current(context):
                    _cancel_stale_proactive_turn(
                        context,
                        reason="binding_revision_fence_before_model_request",
                    )
                    return
                tool_scope = ToolExecutionScope(session_id=session_id, turn_id=turn_id)
                model_prompt = redact_research_prompt(user_message)
                stage_started_at = s._perf_counter()
                model_history = redact_research_history(history_messages)
                prepare_timings["redactHistoryMs"] = s._elapsed_ms(stage_started_at)
                # 三个尾部锚点（turnContextJournal/seedImages/redactHistory）的
                # 测量都发生在 turn_context journal 的 prepareTimings 快照之后，
                # 那份 durable 载荷装不下它们；这里补一条轻量观测事件，让 B 段
                # 尾部也有可归属的 per-turn 记录。缺锚（如 fence 提前返回）时
                # 对应键省略，不造 0。
                s._record_session_turn_lifecycle_event(
                    session_id,
                    "prepare_tail_timings",
                    turn_id=turn_id,
                    outcome="completed",
                    fields={
                        key: prepare_timings[key]
                        for key in ("turnContextJournalMs", "seedImagesMs", "redactHistoryMs")
                        if isinstance(prepare_timings.get(key), (int, float))
                        and not isinstance(prepare_timings.get(key), bool)
                    },
                )
                # Last cooperative checkpoint before the first model request:
                # the agent loop's own head check only fires after this handoff.
                if _abort_session_turn_for_stop(
                    session_id=session_id,
                    turn_id=turn_id,
                    turn_control=turn_control,
                    stage="prepare_turn_start",
                    mental_model_enabled=mental_model_enabled,
                    context=context,
                    finish_worker=False,
                ):
                    return
                # TTFT 观测：把「受理/worker 开跑」锚点带给 LLM client，
                # 首 chunk 时聚合成一条 llm.stream.ttft_breakdown 事件。
                # 受理锚点缺失（continue 等旁路提交）时该段省略，不造 0。
                ttft_chain_kwargs: dict[str, Any] = {"worker_started_at_perf": prepare_started_at}
                submit_started_at = context.get("submit_started_at_monotonic")
                if submit_started_at is not None:
                    ttft_chain_kwargs["accepted_at_perf"] = submit_started_at
                    ttft_chain_kwargs["queue_wait_ms"] = s._elapsed_ms_between(
                        submit_started_at,
                        prepare_started_at,
                    )
                with (
                    s.session_reference_context(context.get("session_references") or []),
                    tool_execution_scope(tool_scope),
                    research_analysis_date_context(user_message, history_messages),
                    s.llm_ttft_chain_context(**ttft_chain_kwargs),
                ):
                    try:
                        result = _run_session_continuation_loop(
                            runtime_agent,
                            context=context,
                            session_id=session_id,
                            turn_control=turn_control,
                            initial_prompt=model_prompt,
                            history_messages=model_history,
                            attachments=llm_attachments,
                            turn_capture=turn_capture,
                            user_message_source=str(context.get("user_message_source") or "").strip(),
                            prompt_cache_partition=prompt_cache_partition,
                            prompt_cache_scope=prompt_cache_scope,
                            agent_id=agent_id,
                            llm_slot=llm_slot,
                            llm_model_id=llm_model_id_for_turn,
                            disable_tools=effective_disable_tools,
                            allow_internal_auto_continue=allow_internal_auto_continue,
                            max_internal_auto_continue_turns=internal_auto_continue_max_turns,
                            require_tool_progress=bool(source_collection_stage_task_auto_continue),
                            required_tool_names=source_collection_stage_task_required_tools,
                            allowed_tool_names=source_collection_stage_task_allowed_tools,
                            static_runtime_context_block=(
                                static_runtime_context_block if host_seeded_agent_context else ""
                            ),
                            volatile_runtime_context_block="\n\n".join(
                                part
                                for part in (
                                    dynamic_runtime_context_block if dynamic_runtime_context_included else "",
                                    skill_runtime_context_block if skill_runtime_context_included else "",
                                    active_skill_context_block if active_skill_context_included else "",
                                )
                                if str(part or "").strip()
                            ),
                            guidance_provider=guidance_provider,
                        )
                    finally:
                        _wait_for_tool_execution_quiescence(tool_scope)
                if isinstance(result, dict):
                    result = _attach_runtime_prompt_assembly_manifest(result, runtime_agent)
                    result["context_composition"] = context_composition
                    result = s._attach_session_llm_runtime_diagnostics(result, llm_runtime_diagnostics)
            result = s._attach_turn_capture_to_result(
                result,
                turn_capture,
                mental_model_enabled=mental_model_enabled,
            )
            s._record_session_turn_lifecycle_event(
                session_id,
                "capture_attached",
                turn_id=turn_id,
                outcome="recorded",
                fields={
                    "hasThought": bool(turn_capture.thought),
                    "hasContent": bool(turn_capture.content),
                    "hasMentalState": bool(turn_capture.mental_state),
                    "toolCallCount": len(turn_capture.tool_calls),
                },
            )
            if not _proactive_turn_is_current(context):
                _cancel_stale_proactive_turn(
                    context,
                    reason="binding_revision_fence_before_assistant_persist",
                )
                return
            terminal_receipt = s._persist_session_turn_result(
                session_id,
                result,
                mental_model_enabled=mental_model_enabled,
                session_workspace=session_workspace,
                active_task_hint=context.get("active_task"),
                user_message_source=str(context.get("user_message_source") or "").strip(),
                turn_id=turn_id,
            )
            _finalize_proactive_delivery_after_persist(context)
            if s._is_session_turn_current(session_id, turn_id):
                final_status = ""
                if (isinstance(terminal_receipt, dict) and turn_id
                        and terminal_receipt.get("turnId") == turn_id):
                    final_status = str(terminal_receipt.get("finalStatus") or "").strip()
                if agent_id and final_status:
                    # Record the Journal's verdict while this worker still owns
                    # the turn. Releasing ownership first makes the guard false;
                    # the raw model result can also differ from that verdict.
                    agent_result = {
                        **(result if isinstance(result, dict) else {}),
                        "status": final_status,
                        "terminalReason": terminal_receipt.get("terminalReason", ""),
                    }
                    try:
                        s.record_agent_turn_result(agent_id, session_id, agent_result, run_id=turn_id)
                    except Exception as exc:  # History failure cannot undo a committed native terminal.
                        s._record_session_turn_lifecycle_event(
                            session_id, "agent_run_record_failed", turn_id=turn_id,
                            level="warning", outcome="failed",
                            fields={"exceptionType": type(exc).__name__},
                        )
                s._set_session_running(session_id, False, turn_id=turn_id)
                s._publish_session_detail_snapshot(session_id)
                s._record_session_turn_lifecycle_event(
                    session_id,
                    "user_visible_finished",
                    turn_id=turn_id,
                    outcome=final_status or "completed",
                    fields={
                        "resultStatus": str(result.get("status") or "completed").strip()
                        if isinstance(result, dict)
                        else "completed",
                        "finalDetailPublished": True,
                        "finalStatus": final_status,
                    },
                )
    except Exception as exc:
        deadline_cancelled = _is_challenge_deadline_cancelled(
            context,
            exc,
            turn_id=turn_id,
        )
        s._record_session_turn_lifecycle_event(
            session_id,
            "exception",
            turn_id=turn_id,
            level="warning" if deadline_cancelled else "error",
            outcome="stopped" if deadline_cancelled else "failed",
            fields={
                "exceptionType": type(exc).__name__,
                "errorPreview": trim_lines(str(exc), max_lines=2),
                "reasonCode": (
                    "challenge_logical_task_deadline_exhausted"
                    if deadline_cancelled
                    else ""
                ),
            },
        )
        if s._is_session_turn_current(session_id, turn_id):
            if deadline_cancelled:
                s._persist_session_turn_result(
                    session_id,
                    s._build_stopped_turn_result(
                        "challenge_logical_task_deadline_exhausted"
                    ),
                    mental_model_enabled=mental_model_enabled,
                    active_task_hint=context.get("active_task"),
                    user_message_source=str(context.get("user_message_source") or "").strip(),
                    turn_id=turn_id,
                )
            else:
                s._persist_session_turn_failure(session_id, context, exc)
    finally:
        try:
            from core.agent_plugins.runtime_extensions import is_agent_plugin_proactive_turn

            if is_agent_plugin_proactive_turn(context):
                from core.web.services.session.proactive import (
                    release_proactive_turn_context,
                )

                release_proactive_turn_context(context)
        except Exception as exc:  # noqa: BLE001 - continue releasing independent turn owners
            logging.getLogger(__name__).warning(
                "Proactive turn context release failed (%s).", type(exc).__name__
            )
        try:
            if runtime_agent_cache is not None:
                s._release_chat_agent_runtime(runtime_agent_cache)
        except Exception as exc:  # noqa: BLE001 - worker bookkeeping must still finish
            logging.getLogger(__name__).warning(
                "Session Agent runtime lease release failed (%s).", type(exc).__name__
            )
        finally:
            _finish_session_turn_worker(session_id, turn_id, turn_control)


def _turn_llm_usage_tokens(result: Any) -> int:
    """Total input+output tokens reported by one LLM invocation receipt.

    Mirrors ``_normalize_turn_llm_usage`` key tolerance (snake/camel case) and
    falls back to the receipt's ``total_tokens`` when the split is missing.
    Non-dict or usage-less results simply contribute zero.
    """

    if not isinstance(result, dict):
        return 0
    usage = result.get("llm_usage") if isinstance(result.get("llm_usage"), dict) else {}

    def _usage_int(*keys: str) -> int:
        for key in keys:
            value = usage.get(key)
            if isinstance(value, int) and not isinstance(value, bool) and value > 0:
                return value
        return 0

    input_tokens = _usage_int("input_tokens", "inputTokens")
    output_tokens = _usage_int("output_tokens", "outputTokens")
    if input_tokens or output_tokens:
        return input_tokens + output_tokens
    return _usage_int("total_tokens", "totalTokens")


def _agent_active_turn_context_lost(agent: Any) -> bool:
    """True when the agent no longer holds same-turn conversation context.

    A chat agent that ends an iteration through its terminal lifecycle
    (``turn_complete`` carryover) wipes ``_active_turn_messages`` before the
    worker dispatches the next internal continuation prompt. That follow-up
    carryover must then be re-seeded from the unified ledger assembly;
    dispatching it while the agent context is gone sends a bare prompt
    (isolated message, no history/system context — amnesia-style replies).
    Agents without the export protocol keep the legacy in-memory behavior.
    """

    export = getattr(agent, "export_turn_carryover", None)
    if not callable(export):
        return False
    try:
        payload = export()
    except Exception:
        return False
    if not isinstance(payload, dict):
        return True
    if payload.get("terminal") is True:
        return True
    messages = payload.get("messages")
    if not isinstance(messages, list):
        return True
    return not messages


def _reseed_agent_turn_context_blocks(agent: Any, *, static_block: str, volatile_block: str) -> None:
    """Re-apply the host runtime context seeds lost with a terminal wipe."""

    static_block = str(static_block or "").strip()
    volatile_block = str(volatile_block or "").strip()
    if static_block:
        static_seed = getattr(agent, "seed_static_runtime_context", None)
        if callable(static_seed):
            static_seed(static_block)
    if volatile_block:
        volatile_seed = getattr(agent, "seed_volatile_runtime_context", None)
        if callable(volatile_seed):
            volatile_seed(volatile_block)


def _session_turn_token_budget_line(
    receipt_context: dict[str, Any] | None,
) -> tuple[int, str]:
    """Resolve the real-time token circuit-breaker line for one session turn.

    Workflow Ledger reservations are soft accounting signals and therefore do
    not own termination. Formal Challenge turns retain the session emergency
    line; ordinary chat keeps the same default under its existing source name.
    """

    if isinstance(receipt_context, dict):
        return DEFAULT_SESSION_TOKEN_BUDGET, "challenge_emergency_default"
    return DEFAULT_SESSION_TOKEN_BUDGET, "session_default"


def _sync_agent_turn_status_token_budget(agent: Any, *, used: int, total: int) -> None:
    """Push the session token-fuse counters into the agent's status-bar payload.

    The Turn Status Bar payload is rebuilt inside every agent iteration; the
    worker owns the cumulative session-token counter, so it refreshes the
    agent-side values before each continuation-loop invocation. Failures stay
    soft: the bar must never break the turn.
    """

    setter = getattr(agent, "set_session_token_budget", None)
    if not callable(setter):
        return
    try:
        setter(used=max(0, int(used or 0)), total=max(0, int(total or 0)))
    except Exception:  # noqa: BLE001 - status-bar data path is best-effort
        return


_PENDING_CHECK_GUIDANCE = (
    "上次代码改动后还缺少通过的检查。请在原授权内核对改动、修复失败并复验，"
    "不要重复已完成的操作。无法验证时说明具体阻碍并返回 blocked 或 needs_input。"
)


def _run_session_continuation_loop(
    agent: Any,
    *,
    context: dict[str, Any],
    session_id: str,
    turn_control: Any = None,
    initial_prompt: str,
    history_messages: list[dict[str, Any]],
    attachments: list[dict[str, Any]] | None = None,
    turn_capture: Any = None,
    user_message_source: str = "",
    prompt_cache_partition: str = "",
    prompt_cache_scope: str = "chat_session",
    agent_id: str = "",
    llm_slot: str = "dialogue",
    llm_model_id: str = "",
    disable_tools: bool = False,
    allow_internal_auto_continue: bool = False,
    max_internal_auto_continue_turns: int = 3,
    require_tool_progress: bool = False,
    required_tool_names: list[str] | None = None,
    allowed_tool_names: list[str] | None = None,
    static_runtime_context_block: str = "",
    volatile_runtime_context_block: str = "",
    guidance_provider: Any = None,
) -> Any:
    s = _service()
    prompt = str(initial_prompt or "").strip()
    normalized_user_message_source = str(user_message_source or "").strip()
    auto_continue_turn_limit = max(1, s._coerce_nonnegative_int(max_internal_auto_continue_turns) or s.INTERNAL_AUTO_CONTINUE_MAX_TURNS)
    # Real-time token fuse state: session-scoped counters for this turn's
    # continuation loop only (no cross-session or cross-turn shared state), so
    # concurrent sessions stay isolated and replays stay idempotent.
    canonical_turn_id = str(getattr(turn_control, "turn_id", "") or "").strip()
    receipt_context = _model_invocation_receipt_context(
        context,
        session_id=session_id,
        turn_id=canonical_turn_id,
    )
    token_budget_line, token_budget_source = _session_turn_token_budget_line(
        receipt_context
    )
    cumulative_session_tokens = 0
    normalized_required_tool_names = [
        str(item or "").strip()
        for item in list(required_tool_names or [])
        if str(item or "").strip()
    ]
    result: Any = None
    last_visible_result: dict[str, Any] | None = None
    observed_required_tool_names: set[str] = set()
    observed_tool_signatures: set[str] = set()
    turn_stuck_records: list = []
    consecutive_no_progress_turns = 0
    continuation_progress_advanced = False
    pending_code_check = False
    safe_recovery_retry_pending = False
    safe_recovery_attempt = 0
    safe_recovery_blocked_by_turn_activity = False
    if not history_messages:
        clear_provider_replay = getattr(agent, "clear_chat_provider_replay_state", None)
        if callable(clear_provider_replay):
            clear_provider_replay()
    turn_index = 0
    while True:
        is_safe_recovery_retry = safe_recovery_retry_pending
        safe_recovery_retry_pending = False
        if is_safe_recovery_retry:
            safe_recovery_attempt += 1
        else:
            turn_index += 1
            safe_recovery_attempt = 0
        stop_reason = s._get_turn_control_stop_reason(turn_control) or s._get_session_stop_reason(session_id)
        if stop_reason:
            s._record_session_turn_lifecycle_event(
                session_id,
                "stop_observed",
                turn_id=getattr(turn_control, "turn_id", ""),
                outcome="stopped",
                fields={
                    "stage": "continuation_preflight",
                    "turnIndex": turn_index,
                    "stopReason": trim_lines(stop_reason, max_lines=2),
                },
            )
            stopped_result = s._build_stopped_turn_result(stop_reason)
            # Preflight stop after an earlier continuation iteration: carry the
            # last observed invocation usage so the stopped turn still lands
            # its usage fact (no new attempt happened here).
            remembered_usage = (
                last_visible_result.get("llm_usage")
                if isinstance(last_visible_result, dict)
                else None
            )
            if isinstance(remembered_usage, dict) and remembered_usage:
                stopped_result["llm_usage"] = remembered_usage
            return stopped_result

        # Work-run heartbeat at the continuation-loop boundary (throttled
        # inside the helper): proves worker liveness so the stale sweep's
        # ``absolute_stale`` ceiling measures time since the last worker sign
        # of life instead of the last durable progress write.
        _heartbeat_chat_turn_work_run(
            session_id=session_id,
            turn_id=canonical_turn_id,
            stage="worker_loop",
        )

        s._record_session_turn_lifecycle_event(
            session_id,
            "agent_turn_started",
            turn_id=getattr(turn_control, "turn_id", ""),
            outcome="running",
            fields={
                "turnIndex": turn_index,
                "promptLength": len(prompt),
                "historyMessageCount": len(history_messages),
                "promptCacheScope": str(prompt_cache_scope or "").strip(),
                "promptCachePartition": str(prompt_cache_partition or "").strip(),
                "agentId": str(agent_id or "").strip(),
                "llmSlot": str(llm_slot or "").strip(),
                "llmModelId": str(llm_model_id or "").strip(),
                "disableTools": bool(disable_tools),
                "internalAutoContinueAllowed": bool(allow_internal_auto_continue),
                "internalAutoContinueMaxTurns": auto_continue_turn_limit,
                "tokenBudgetLine": token_budget_line,
                "tokenBudgetSource": token_budget_source,
                "cumulativeSessionTokens": cumulative_session_tokens,
                "modelAttempt": safe_recovery_attempt + 1,
                "safeRecoveryAttempt": safe_recovery_attempt,
                "safeRecoveryReason": "empty_response" if safe_recovery_attempt else "",
            },
        )
        s._record_session_execution_registry_event(
            session_id,
            getattr(turn_control, "turn_id", ""),
            "llm_turn",
            "running",
            details={
                "turnIndex": turn_index,
                "promptLength": len(prompt),
                "disableTools": bool(disable_tools),
                "modelAttempt": safe_recovery_attempt + 1,
            },
        )
        s._record_session_turn_trace_event(
            session_id,
            getattr(turn_control, "turn_id", ""),
            "state",
            {
                "phase": "agent_turn_started",
                "turnIndex": turn_index,
                "modelAttempt": safe_recovery_attempt + 1,
                "safeRecoveryAttempt": safe_recovery_attempt,
            },
            status="running",
            summary=(
                "Agent turn started."
                if not safe_recovery_attempt
                else "Agent turn safe empty-response retry started."
            ),
        )
        s._set_session_turn_progress_live_output(
            session_id,
            "model_request",
            turn_id=getattr(turn_control, "turn_id", ""),
        )
        turn_attachments = list(attachments or []) if turn_index == 1 else []
        llm_started_at = s._perf_counter()
        s._set_session_model_thinking_live_output(
            session_id,
            turn_id=getattr(turn_control, "turn_id", ""),
        )
        from core.llm.client import model_invocation_receipt_context_scope
        from core.llm.turn_request_capture import turn_request_capture_scope

        suggestion_capture: dict[str, Any] = {}
        if turn_capture is not None:
            turn_capture.model_invocation_receipt_context = receipt_context
        with model_invocation_receipt_context_scope(receipt_context), turn_request_capture_scope(suggestion_capture):
            chat_history_ledger_fingerprint = ""
            iteration_chat_history = history_messages if turn_index == 1 else None
            if (
                (is_safe_recovery_retry or (iteration_chat_history is None and history_messages))
                and _agent_active_turn_context_lost(agent)
            ):
                # The previous iteration ended through the agent's terminal
                # lifecycle, which wiped its in-memory conversation. The
                # follow-up carryover must go out through the same unified
                # ledger assembly as the first iteration instead of a bare
                # prompt; the host runtime context lost with the wipe is
                # re-seeded alongside the history.
                iteration_chat_history = history_messages
                _reseed_agent_turn_context_blocks(
                    agent,
                    static_block=static_runtime_context_block,
                    volatile_block=volatile_runtime_context_block,
                )
            if iteration_chat_history is not None:
                from core.orchestration.turn_message_assembly import (
                    ledger_seeded_history_fingerprint,
                )

                seed_events = s._load_session_conversation_events_cached(session_id)
                if not iteration_chat_history:
                    from core.chat.conversation_invariant import (
                        ConversationSeedInvariantError,
                        canonical_conversation_messages_from_events,
                    )

                    # Do not attest a missing history as an empty ledger seed.
                    # First-turn guidance adds more than one current user item,
                    # so a genuine empty seed still needs its provenance stamp.
                    if canonical_conversation_messages_from_events(
                        seed_events, current_turn_id=canonical_turn_id
                    ):
                        raise ConversationSeedInvariantError(
                            error_type="ledger_history_projection_mismatch",
                            message="Empty chat history seed does not match ConversationLedger reconstruction.",
                            details={"turnId": canonical_turn_id},
                        )
                # Provenance stamp for the send-time ledger gate: the seed
                # below is assembled from this ledger state, and windowing or
                # compaction may legally rewrite its contents.
                chat_history_ledger_fingerprint = ledger_seeded_history_fingerprint(
                    seed_events,
                    turn_id=canonical_turn_id,
                )
            guidance_configurer = getattr(agent, "set_turn_guidance_provider", None)
            if callable(guidance_configurer):
                # Rebinding per iteration: run_single_turn clears turn-local
                # callbacks in its finally block after every agent call.
                guidance_configurer(guidance_provider if callable(guidance_provider) else None)
            # Refresh the token_budget fields (used/total) the agent's Turn
            # Status Bar payload carries into every iteration of this call.
            _sync_agent_turn_status_token_budget(
                agent,
                used=cumulative_session_tokens,
                total=token_budget_line,
            )
            if allow_internal_auto_continue:
                reset_verify_on_stop_turn()
            result = s.run_existing_agent_single_turn(
                agent,
                initial_prompt=prompt + "\n" + _PENDING_CHECK_GUIDANCE if pending_code_check else prompt,
                attachments=turn_attachments,
                disable_tools=disable_tools,
                allowed_tool_names=allowed_tool_names or None,
                prompt_cache_partition=prompt_cache_partition,
                turn_identity=canonical_turn_id,
                chat_history=iteration_chat_history,
                chat_history_ledger_fingerprint=chat_history_ledger_fingerprint,
            )
            # Boundary-pause settlement (operator restart): the agent unwound
            # at a step boundary and every in-flight call has finished. Fold
            # the pause increment into the result before the stop observation
            # below — a stop that arrived meanwhile discards this result via
            # the plain stopped_result path, so stop keeps absolute priority.
            s.apply_session_turn_pause_settlement(
                session_id,
                result,
                turn_control=turn_control,
                turn_id=canonical_turn_id,
            )
            # 停止阶段：停止事件在本轮模型调用窗口内置位——provider abort
            # 观察器已切断在途 HTTP 流（Chat/Responses 取消监视共用该事件），
            # 迭代前的 preflight 检查未命中，说明停止落在流执行中途。
            try:
                iteration_stop_event = getattr(turn_control, "stop_event", None)
                if (
                    isinstance(iteration_stop_event, threading.Event)
                    and iteration_stop_event.is_set()
                ):
                    _stop_control._record_session_stop_stage(
                        session_id,
                        canonical_turn_id,
                        _stop_control.SESSION_STOP_STAGE_PROVIDER_ABORTED,
                        turnIndex=turn_index,
                    )
            except Exception:
                pass
            # The LLM response callback cannot raise through EventBus. Convert
            # its fail-closed marker into the normal worker exception path
            # before any continuation or success persist.
            _raise_for_challenge_receipt_failure(turn_capture)
        # LLM-attempt boundary heartbeat (throttled inside the helper): a long
        # think/stream stretch otherwise leaves the work-run updatedAt frozen
        # at the previous boundary.
        _heartbeat_chat_turn_work_run(
            session_id=session_id,
            turn_id=canonical_turn_id,
            stage="worker_loop",
        )
        result = s._attach_session_prompt_cache_metadata(
            result,
            prompt_cache_scope=prompt_cache_scope,
            prompt_cache_partition=prompt_cache_partition,
            llm_model_id=llm_model_id,
        )
        try:
            from core.web.services.session import prompt_suggestion as prompt_suggestion_service

            if prompt_suggestion_service.is_user_authored_source(normalized_user_message_source):
                prompt_suggestion_service.register_prompt_suggestion_capture(
                    session_id=session_id,
                    turn_id=canonical_turn_id,
                    capture=suggestion_capture,
                    reply=s._visible_reply_candidate(result) if isinstance(result, dict) else "",
                )
        except Exception as exc:
            s._debug_logger.warning(
                f"prompt suggestion capture registration failed: {type(exc).__name__}: {exc}",
                tag="SUGGEST",
            )
        llm_elapsed_ms = s._elapsed_ms(llm_started_at)
        return_stop_reason = s._get_turn_control_stop_reason(turn_control) or s._get_session_stop_reason(session_id)
        if return_stop_reason:
            try:
                _stop_control._record_session_stop_stage(
                    session_id,
                    str(getattr(turn_control, "turn_id", "") or ""),
                    _stop_control.SESSION_STOP_STAGE_STOP_OBSERVED,
                    checkpoint="agent_return",
                )
            except Exception:
                pass
            s._record_session_turn_lifecycle_event(
                session_id,
                "stop_observed",
                turn_id=getattr(turn_control, "turn_id", ""),
                outcome="stopped",
                fields={
                    "stage": "agent_return",
                    "turnIndex": turn_index,
                    "stopReason": trim_lines(return_stop_reason, max_lines=2),
                    "llmElapsedMs": llm_elapsed_ms,
                },
            )
            stopped_result = s._build_stopped_turn_result(return_stop_reason)
            # Cooperative stop must not lose the usage the completed invocation
            # already reported (ZCode usage fact on cancelled turns): fold it
            # into the stopped result so the persist path lands it on the turn
            # record and the usage aggregation still counts this attempt.
            stopped_usage = result.get("llm_usage") if isinstance(result, dict) else None
            if isinstance(stopped_usage, dict) and stopped_usage:
                stopped_result["llm_usage"] = stopped_usage
            return stopped_result

        # LLM receipt is in hand: fold this invocation's usage into the
        # session-turn token counter checked by the real-time fuse below.
        cumulative_session_tokens += _turn_llm_usage_tokens(result)

        result_status = str(result.get("status") or "").strip().lower() if isinstance(result, dict) else type(result).__name__
        result_visible_reply = s._visible_reply_candidate(result) if isinstance(result, dict) else ""
        result_contract = s.build_chat_coding_result_contract(result) if isinstance(result, dict) else {}
        observed_required_tool_names.update(
            name
            for name in s._result_tool_names(result)
            if name in normalized_required_tool_names
        )
        # Live tool events precede result attachment, which happens only after
        # this continuation loop exits. Include their names in the same gate.
        if turn_capture is not None:
            observed_required_tool_names.update(
                name
                for name in s._result_tool_names({"tool_trace": turn_capture.tool_calls})
                if name in normalized_required_tool_names
            )
        required_tool_progress_missing = s._required_tool_progress_missing(
            result,
            require_tool_progress=bool(require_tool_progress),
            required_tool_names=normalized_required_tool_names,
            observed_tool_names=observed_required_tool_names,
        )
        s._record_session_turn_lifecycle_event(
            session_id,
            "agent_turn_returned",
            turn_id=getattr(turn_control, "turn_id", ""),
            outcome=result_status or "returned",
            fields={
                "turnIndex": turn_index,
                "resultStatus": result_status,
                "toolCallCount": s._coerce_nonnegative_int(result.get("tool_call_count") or 0) if isinstance(result, dict) else 0,
                "hasVisibleReply": bool(result_visible_reply),
                "contractOutcome": str(result_contract.get("outcome") or "").strip().lower(),
                "explicitOutcome": s._explicit_chat_result_outcome(result) if isinstance(result, dict) else "",
                "outcomeSource": s._chat_result_outcome_source(result) if isinstance(result, dict) else "",
                "visibleHasConclusion": s.has_conclusion_signal(result_visible_reply),
                "visibleHasNextAction": s.has_next_action_signal(result_visible_reply),
                "isProviderFailed": s._is_provider_failed_result(result),
                "llmElapsedMs": llm_elapsed_ms,
                "promptCacheScope": str(prompt_cache_scope or "").strip(),
                "promptCachePartition": str(prompt_cache_partition or "").strip(),
                "llmModelId": str(llm_model_id or "").strip(),
                "requiredToolProgressMissing": bool(required_tool_progress_missing),
                "modelAttempt": safe_recovery_attempt + 1,
                "safeRecoveryAttempt": safe_recovery_attempt,
            },
        )
        s._record_session_execution_registry_event(
            session_id,
            getattr(turn_control, "turn_id", ""),
            "llm_turn",
            result_status or "returned",
            details={
                "turnIndex": turn_index,
                "resultStatus": result_status,
                "toolCallCount": s._coerce_nonnegative_int(result.get("tool_call_count") or 0) if isinstance(result, dict) else 0,
                "durationMs": llm_elapsed_ms,
                "modelAttempt": safe_recovery_attempt + 1,
            },
        )
        if not required_tool_progress_missing:
            last_visible_result = s._remember_continuation_visible_result(result, last_visible_result)
        invocation_binding = (receipt_context or {}).get("operatorInvocationBinding") or {}
        if invocation_binding.get("accountingKind") == "operator_knowledge" and result_status == "failed":
            failure = result.get("llm_failure")
            if isinstance(failure, dict) and failure.get("category") == "budget_exhausted":
                failure["reason_code"] = "operator_knowledge_budget_exhausted"
                return s._annotate_continuation_result(result, turn_index, reached_limit=False)
        if s._is_provider_failed_result(result):
            s._record_session_turn_circuit_breaker_event(
                session_id,
                result,
                turn_id=getattr(turn_control, "turn_id", ""),
                turn_index=turn_index,
            )
            return s._annotate_continuation_result(result, turn_index, reached_limit=False)
        safe_recovery_assessment = turn_safe_recovery.assess_safe_empty_response_recovery(
            result,
            turn_capture=turn_capture,
            blocked_by_turn_activity=safe_recovery_blocked_by_turn_activity,
        )
        if turn_safe_recovery.result_has_effective_activity(
            result,
            turn_capture=turn_capture,
        ):
            safe_recovery_blocked_by_turn_activity = True
        if (
            safe_recovery_attempt > 0
            and safe_recovery_assessment.reason
            in {
                turn_safe_recovery.SAFE_REASON_VISIBLE_OUTPUT,
                turn_safe_recovery.SAFE_REASON_STRUCTURED_OUTPUT,
                turn_safe_recovery.SAFE_REASON_TOOL_OR_SIDE_EFFECT,
                turn_safe_recovery.SAFE_REASON_INTENTIONAL_OUTCOME,
            }
            and isinstance(result, dict)
        ):
            metadata = (
                dict(result.get("metadata") or {})
                if isinstance(result.get("metadata"), dict)
                else {}
            )
            metadata["empty_response_recovery_attempted"] = True
            metadata["empty_response_recovery_attempts"] = safe_recovery_attempt
            metadata["empty_response_recovery_outcome"] = "recovered"
            result["metadata"] = metadata
        if allow_internal_auto_continue and not disable_tools and isinstance(result, dict):
            pending_code_check = update_pending_code_check(pending_code_check, result, result_contract)
        needs_check = (
            pending_code_check and isinstance(result, dict) and result_status == "completed"
            and not result.get("stop_requested")
            and not result_contract.get("required_user_input")
            and not result_contract.get("needs_user_input")
            and not (result.get("needs_user_input") or result.get("requires_user_input"))
            and not result.get("blocked_reason")
            and s._explicit_chat_result_outcome(result) not in {"blocked", "needs_input", "failed"}
        )
        if needs_check:
            # Budget and no-progress exits must not publish an unverified
            # completion claim as the last visible summary.
            notice = "代码改动尚未验证通过。"
            result = {**result, "summary": notice, "raw_output": notice,
                      "outcome": "progress", "task_outcome": "progress",
                      "recommended_next_action": "核对改动，修复失败项并复验。"}
        if s._is_session_turn_terminal(result) and not required_tool_progress_missing and not needs_check:
            result = s._merge_continuation_visible_result(result, last_visible_result)
            terminal_visible_reply = s._visible_reply_candidate(result) if isinstance(result, dict) else ""
            terminal_contract = s.build_chat_coding_result_contract(result) if isinstance(result, dict) else {}
            s._record_session_turn_lifecycle_event(
                session_id,
                "terminal_result",
                turn_id=getattr(turn_control, "turn_id", ""),
                outcome="completed",
                fields={
                    "turnIndex": turn_index,
                    "resultStatus": result_status,
                    "contractOutcome": str(terminal_contract.get("outcome") or "").strip().lower(),
                    "explicitOutcome": s._explicit_chat_result_outcome(result) if isinstance(result, dict) else "",
                    "outcomeSource": s._chat_result_outcome_source(result) if isinstance(result, dict) else "",
                    "visibleHasConclusion": s.has_conclusion_signal(terminal_visible_reply),
                    "visibleHasNextAction": s.has_next_action_signal(terminal_visible_reply),
                },
            )
            return s._annotate_continuation_result(result, turn_index, reached_limit=False)
        if cumulative_session_tokens >= token_budget_line:
            # Real-time token fuse: stop the turn through the same graceful
            # paused_limit path as the auto-continue ceiling so the model's
            # current text wraps the turn up instead of a hard kill mid-flight.
            paused_result = s._build_auto_continue_paused_result(
                result,
                last_visible_result,
                turn_index,
                pause_reason="token_budget_exhausted",
                status="paused_limit",
                fallback_visible="本轮 token 预算已达到熔断线，已保留当前执行进度；发送“继续”可衔接上一轮继续。",
                internal_auto_continue_blocked=False,
                reached_limit=True,
            )
            s._record_session_turn_lifecycle_event(
                session_id,
                "followup_prompt_blocked",
                turn_id=getattr(turn_control, "turn_id", ""),
                outcome="paused_limit",
                fields={
                    "turnIndex": turn_index,
                    "reason": "token_budget_exhausted",
                    "cumulativeSessionTokens": cumulative_session_tokens,
                    "tokenBudgetLine": token_budget_line,
                    "tokenBudgetSource": token_budget_source,
                },
            )
            return paused_result
        if safe_recovery_assessment.eligible:
            if safe_recovery_attempt >= turn_safe_recovery.EMPTY_RESPONSE_RECOVERY_MAX_ATTEMPTS:
                paused_result = s._build_auto_continue_paused_result(
                    result,
                    last_visible_result,
                    turn_index,
                    pause_reason=turn_safe_recovery.EMPTY_RESPONSE_RECOVERY_PAUSE_REASON,
                    status="needs_continue",
                    fallback_visible=turn_safe_recovery.EMPTY_RESPONSE_RECOVERY_MANUAL_CONTINUE_HINT,
                    internal_auto_continue_blocked=True,
                    reached_limit=True,
                )
                if isinstance(paused_result, dict):
                    metadata = (
                        dict(paused_result.get("metadata") or {})
                        if isinstance(paused_result.get("metadata"), dict)
                        else {}
                    )
                    metadata.update(
                        {
                            "empty_response_recovery_attempted": True,
                            "empty_response_recovery_attempts": safe_recovery_attempt,
                            "empty_response_recovery_max_attempts": (
                                turn_safe_recovery.EMPTY_RESPONSE_RECOVERY_MAX_ATTEMPTS
                            ),
                            "empty_response_recovery_outcome": "exhausted",
                            "empty_response_recovery_manual_continue": True,
                        }
                    )
                    paused_result["metadata"] = metadata
                    paused_result["recommended_next_action"] = (
                        turn_safe_recovery.EMPTY_RESPONSE_RECOVERY_NEXT_ACTION
                    )
                s._record_session_turn_lifecycle_event(
                    session_id,
                    "followup_prompt_blocked",
                    turn_id=getattr(turn_control, "turn_id", ""),
                    outcome="needs_continue",
                    fields={
                        "turnIndex": turn_index,
                        "reason": turn_safe_recovery.EMPTY_RESPONSE_RECOVERY_PAUSE_REASON,
                        "resultStatus": result_status,
                        "modelAttempts": safe_recovery_attempt + 1,
                        "safeRecoveryAttempts": safe_recovery_attempt,
                        "safeRecoveryMaxAttempts": (
                            turn_safe_recovery.EMPTY_RESPONSE_RECOVERY_MAX_ATTEMPTS
                        ),
                        "manualContinueRecommended": True,
                        "userMessageSource": normalized_user_message_source,
                    },
                )
                return paused_result

            retry_stop_reason = (
                s._get_turn_control_stop_reason(turn_control)
                or s._get_session_stop_reason(session_id)
            )
            retry_stop_event = getattr(turn_control, "stop_event", None)
            if (
                not retry_stop_reason
                and isinstance(retry_stop_event, threading.Event)
                and retry_stop_event.is_set()
            ):
                retry_stop_reason = "stop_requested"
            if retry_stop_reason:
                s._record_session_turn_lifecycle_event(
                    session_id,
                    "stop_observed",
                    turn_id=getattr(turn_control, "turn_id", ""),
                    outcome="stopped",
                    fields={
                        "stage": "safe_recovery_preflight",
                        "turnIndex": turn_index,
                        "stopReason": trim_lines(retry_stop_reason, max_lines=2),
                    },
                )
                stopped_result = s._build_stopped_turn_result(retry_stop_reason)
                stopped_usage = result.get("llm_usage") if isinstance(result, dict) else None
                if isinstance(stopped_usage, dict) and stopped_usage:
                    stopped_result["llm_usage"] = stopped_usage
                return stopped_result

            retry_pause_reason = s._get_turn_control_pause_reason(turn_control)
            if retry_pause_reason:
                paused_stop_result = s._build_stopped_turn_result(retry_pause_reason)
                paused_usage = result.get("llm_usage") if isinstance(result, dict) else None
                if isinstance(paused_usage, dict) and paused_usage:
                    paused_stop_result["llm_usage"] = paused_usage
                paused_stop_result["turn_pause"] = {
                    "reason": retry_pause_reason,
                    "iteration": 0,
                    "pendingToolCallIds": [],
                }
                s.apply_session_turn_pause_settlement(
                    session_id,
                    paused_stop_result,
                    turn_control=turn_control,
                    turn_id=canonical_turn_id,
                )
                s._record_session_turn_lifecycle_event(
                    session_id,
                    "stop_observed",
                    turn_id=getattr(turn_control, "turn_id", ""),
                    outcome="stopped",
                    fields={
                        "stage": "safe_recovery_preflight",
                        "turnIndex": turn_index,
                        "stopReason": trim_lines(retry_pause_reason, max_lines=2),
                    },
                )
                return paused_stop_result

            if turn_safe_recovery.safe_empty_response_retry_budget() > 0:
                safe_recovery_retry_pending = True
                continue
        if required_tool_progress_missing:
            s._record_session_turn_lifecycle_event(
                session_id,
                "required_tool_progress_missing",
                turn_id=getattr(turn_control, "turn_id", ""),
                outcome="needs_continue",
                fields={
                    "turnIndex": turn_index,
                    "resultStatus": result_status,
                    "requiredToolNames": normalized_required_tool_names[:12],
                    "visibleReplyLength": len(result_visible_reply),
                },
            )

        tool_observations = _continuation_tool_observations(result)
        canonical_progress_advanced = any(
            succeeded and signature not in observed_tool_signatures
            for signature, succeeded in tool_observations
        )
        repeated_tool_observation = any(
            signature in observed_tool_signatures
            for signature, _succeeded in tool_observations
        )
        observed_tool_signatures.update(
            signature for signature, _succeeded in tool_observations
        )
        stuck_verdict = _evaluate_turn_stuck(result, turn_stuck_records)
        if stuck_verdict is not None:
            user_notice = (
                f"检测到重复动作（工具 {stuck_verdict.tool_name} 重复 "
                f"{stuck_verdict.repeat_count} 次），已停止；可调整指令后重试。"
            )
            paused_result = s._build_auto_continue_paused_result(
                result,
                last_visible_result,
                turn_index,
                pause_reason=turn_stuck_analyzer.STUCK_LOOP_PAUSE_REASON,
                status="paused_limit",
                fallback_visible=user_notice,
                internal_auto_continue_blocked=False,
                reached_limit=True,
            )
            if isinstance(paused_result, dict):
                existing_visible = str(paused_result.get("summary") or "").strip()
                combined_visible = (
                    f"{user_notice}\n\n{existing_visible}"
                    if existing_visible and existing_visible != user_notice
                    else user_notice
                )
                paused_result["summary"] = combined_visible
                paused_result["raw_output"] = combined_visible
                stuck_metadata = (
                    dict(paused_result.get("metadata"))
                    if isinstance(paused_result.get("metadata"), dict)
                    else {}
                )
                stuck_metadata["turn_stuck_pattern"] = stuck_verdict.pattern
                stuck_metadata["turn_stuck_evidence"] = stuck_verdict.evidence
                paused_result["metadata"] = stuck_metadata
            stuck_fields = {
                "turnIndex": turn_index,
                "reason": turn_stuck_analyzer.STUCK_LOOP_PAUSE_REASON,
                "stuckPattern": stuck_verdict.pattern,
                "stuckTool": stuck_verdict.tool_name,
                "stuckRepeatCount": stuck_verdict.repeat_count,
                "stuckEvidence": trim_lines(stuck_verdict.evidence, max_lines=3),
            }
            # Durable authority: stuck-loop detection lands in the Session
            # Journal (llm_resilience/stuck_detected) so the verdict survives
            # process restarts; the scene event below stays diagnostics-only.
            try:
                from core.chat.llm_resilience_journal import record_llm_resilience_event

                record_llm_resilience_event(
                    s.PROJECT_ROOT,
                    session_id,
                    str(getattr(turn_control, "turn_id", "") or "").strip(),
                    stage="stuck_detected",
                    fields=stuck_fields,
                )
            except Exception:
                pass
            s._record_session_turn_lifecycle_event(
                session_id,
                "followup_prompt_blocked",
                turn_id=getattr(turn_control, "turn_id", ""),
                outcome="paused_limit",
                fields=stuck_fields,
            )
            try:
                s.record_runtime_scene_event(
                    "conversation",
                    "session_turn",
                    "conversation.turn.stuck_loop_detected",
                    level="warning",
                    outcome="paused_limit",
                    message="Turn stuck loop detected; continuation paused.",
                    fields=stuck_fields,
                    lifecycle=True,
                )
            except Exception:
                pass
            return paused_result
        if canonical_progress_advanced:
            continuation_progress_advanced = True
            consecutive_no_progress_turns = 0
        else:
            consecutive_no_progress_turns += 1

        if not allow_internal_auto_continue:
            paused_result = s._build_auto_continue_paused_result(result, last_visible_result, turn_index)
            s._record_session_turn_lifecycle_event(
                session_id,
                "followup_prompt_blocked",
                turn_id=getattr(turn_control, "turn_id", ""),
                outcome="paused",
                fields={
                    "turnIndex": turn_index,
                    "reason": "internal_auto_continue_not_authorized",
                    "userMessageSource": normalized_user_message_source,
                },
            )
            return paused_result

        if consecutive_no_progress_turns >= auto_continue_turn_limit:
            paused_result = s._build_auto_continue_paused_result(
                result,
                last_visible_result,
                turn_index,
                pause_reason="runaway_no_progress",
                status="paused_limit",
                fallback_visible="连续多轮没有产生新的任务进展，已保留当前执行进度；发送“继续”可在修正后衔接上一轮。",
                internal_auto_continue_blocked=False,
                reached_limit=True,
            )
            if isinstance(paused_result, dict):
                metadata = (
                    dict(paused_result.get("metadata") or {})
                    if isinstance(paused_result.get("metadata"), dict)
                    else {}
                )
                metadata["continuation_no_progress_count"] = (
                    consecutive_no_progress_turns
                )
                metadata["continuation_progress_advanced"] = (
                    continuation_progress_advanced
                )
                paused_result["metadata"] = metadata
            s._record_session_turn_lifecycle_event(
                session_id,
                "followup_prompt_blocked",
                turn_id=getattr(turn_control, "turn_id", ""),
                outcome="paused_limit",
                fields={
                    "turnIndex": turn_index,
                    "reason": "runaway_no_progress",
                    "userMessageSource": normalized_user_message_source,
                    "internalAutoContinueMaxTurns": auto_continue_turn_limit,
                    "consecutiveNoProgressTurns": consecutive_no_progress_turns,
                    "canonicalProgressAdvanced": canonical_progress_advanced,
                    "repeatedToolObservation": repeated_tool_observation,
                },
            )
            return paused_result

        required_tool_guidance = s._required_tool_progress_followup_guidance(normalized_required_tool_names)
        guidance_summaries = s._recent_session_guidance_summaries(
            session_id,
            turn_id=getattr(turn_control, "turn_id", ""),
            limit=3,
        )
        if required_tool_progress_missing and required_tool_guidance:
            guidance_summaries = [required_tool_guidance, *guidance_summaries]
        prompt = s._build_followup_prompt(
            original_prompt=initial_prompt,
            effective_prompt=prompt,
            latest_result=result,
            history_messages=history_messages,
            turn_index=turn_index,
            guidance_summaries=guidance_summaries,
        )
        s._set_session_turn_progress_live_output(
            session_id,
            "followup_prepare",
            turn_id=getattr(turn_control, "turn_id", ""),
        )
        s._record_session_turn_lifecycle_event(
            session_id,
            "followup_prompt_built",
            turn_id=getattr(turn_control, "turn_id", ""),
            outcome="running",
            fields={
                "turnIndex": turn_index,
                "nextPromptLength": len(prompt),
                "consecutiveNoProgressTurns": consecutive_no_progress_turns,
                "canonicalProgressAdvanced": canonical_progress_advanced,
                "repeatedToolObservation": repeated_tool_observation,
            },
        )
