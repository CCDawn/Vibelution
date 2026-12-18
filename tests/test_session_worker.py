"""Focused tests for session worker slice."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from core.infrastructure.event_bus import EventBus, EventNames
from core.logging.trace_context import (
    bind_trace_context,
    get_current_trace_context,
    new_trace_context,
)
from core.web.services import session_service
from core.web.services.session import stream_capture, submit, worker


def test_facade_reexports_worker_entrypoints() -> None:
    assert session_service._run_session_turn is worker._run_session_turn
    assert session_service._run_session_continuation_loop is worker._run_session_continuation_loop
    assert (
        session_service._session_context_allows_internal_auto_continue
        is worker._session_context_allows_internal_auto_continue
    )


def test_internal_auto_continue_context_helpers() -> None:
    assert worker._session_context_allows_internal_auto_continue({}) is False
    assert worker._session_context_allows_internal_auto_continue(
        {"allow_internal_auto_continue": True}
    ) is True
    assert worker._session_context_internal_auto_continue_max_turns({}) == 3
    assert worker._session_context_internal_auto_continue_max_turns(
        {"max_internal_auto_continue_turns": 7}
    ) == 7


def test_supervised_judge_execution_is_limited_to_the_judge_harness_turn() -> None:
    assert worker._is_supervised_judge_execution(
        {"user_message_source": "supervised_evolution"},
        "judge",
    ) is True
    assert worker._is_supervised_judge_execution(
        {"user_message_source": "supervised_evolution"},
        "baseline",
    ) is False
    assert worker._is_supervised_judge_execution(
        {"user_message_source": "agent_inbox"},
        "judge",
    ) is False


def test_research_project_agent_task_gets_bounded_internal_continuation() -> None:
    context = {
        "user_message_source": "agent_inbox",
        "message_metadata": {"kind": "research_project_agent_task"},
    }

    assert worker._session_context_allows_internal_auto_continue(context) is True
    assert (
        worker._session_context_internal_auto_continue_max_turns(context)
        == session_service.SOURCE_COLLECTION_STAGE_TASK_AUTO_CONTINUE_MAX_TURNS
    )


def test_ordinary_agent_inbox_does_not_gain_internal_continuation() -> None:
    context = {
        "user_message_source": "agent_inbox",
        "message_metadata": {"kind": "agent_inbox_message"},
    }

    assert worker._session_context_allows_internal_auto_continue(context) is False
    assert (
        worker._session_context_internal_auto_continue_max_turns(context)
        == session_service.INTERNAL_AUTO_CONTINUE_MAX_TURNS
    )


def test_challenge_deadline_is_executor_ephemeral_and_continuation_safe() -> None:
    from core.web.services.team_workflow.research_runtime.challenge_turn_policy import (
        CHALLENGE_LOGICAL_TASK_TIMEOUT_MS,
        challenge_task_deadline_scope,
    )

    continuation_metadata = {
        "sourceSurface": "team_workflow_agent_turn_continuation",
        "workflowRunId": "run-1",
        "nodeRunId": "node-1",
    }
    with challenge_task_deadline_scope(1_000):
        expected_deadline = 1_000 + CHALLENGE_LOGICAL_TASK_TIMEOUT_MS
        assert (
            submit._challenge_deadline_at_ms_for_submit(continuation_metadata)
            == expected_deadline
        )
        assert (
            submit._challenge_deadline_at_ms_for_submit(
                {"kind": "research_project_agent_task", **continuation_metadata}
            )
            == expected_deadline
        )

    assert submit._challenge_deadline_at_ms_for_submit(continuation_metadata) is None
    assert submit._challenge_deadline_at_ms_for_submit(
        {"kind": "research_project_agent_task"}
    ) is None


def test_source_stage_deadline_uses_canonical_task_contract(monkeypatch) -> None:
    from core.web.services.team_workflow.research_runtime.challenge_turn_policy import (
        challenge_task_deadline_scope,
    )
    from core.web.services.team_workflow.source_collection import stage_session

    monkeypatch.setattr(
        stage_session,
        "_read_source_collection_stage_session_task_record",
        lambda team_id, task_id: {
            "taskId": task_id,
            "teamId": team_id,
            "challengeTaskContract": {
                "workflowRunId": "workflow-1",
                "nodeRunId": "node-1",
            },
        },
    )
    metadata = {
        "kind": "source_collection_stage_session_task",
        "teamId": "team-1",
        "sourceCollectionStageTaskId": "stage-task-1",
        # The initial stage message intentionally has no generic node fields.
    }
    from core.web.services.team_workflow.research_runtime.challenge_turn_policy import (
        CHALLENGE_LOGICAL_TASK_TIMEOUT_MS,
    )

    with challenge_task_deadline_scope(1_000):
        assert (
            submit._challenge_deadline_at_ms_for_submit(metadata)
            == 1_000 + CHALLENGE_LOGICAL_TASK_TIMEOUT_MS
        )


def test_source_stage_deadline_does_not_trust_message_contract(monkeypatch) -> None:
    from core.web.services.team_workflow.research_runtime.challenge_turn_policy import (
        challenge_task_deadline_scope,
    )
    from core.web.services.team_workflow.source_collection import stage_session

    monkeypatch.setattr(
        stage_session,
        "_read_source_collection_stage_session_task_record",
        lambda *_args: None,
    )
    metadata = {
        "kind": "source_collection_stage_session_task",
        "teamId": "team-1",
        "sourceCollectionStageTaskId": "stage-task-1",
        "challengeTaskContract": {
            "workflowRunId": "forged-workflow",
            "nodeRunId": "forged-node",
        },
    }
    with challenge_task_deadline_scope(1_000):
        assert submit._challenge_deadline_at_ms_for_submit(metadata) is None


def test_challenge_deadline_checker_isolated_from_ordinary_chat() -> None:
    assert worker._challenge_deadline_stop_reason(
        300_000,
        turn_id="turn-1",
        now_ms=299_999,
    ) == ""
    assert worker._challenge_deadline_stop_reason(
        300_000,
        turn_id="turn-1",
        now_ms=300_001,
    ) == "challenge_logical_task_deadline_exhausted"
    assert worker._challenge_deadline_stop_reason(
        None,
        turn_id="ordinary-chat",
        now_ms=999_999,
    ) == ""


def test_challenge_deadline_cancel_is_not_provider_retry_failure() -> None:
    class CancelledError(Exception):
        category = "cancelled"

    class ProviderError(Exception):
        category = "provider_error"

    cancelled = CancelledError("cancelled")
    assert worker._is_challenge_deadline_cancelled(
        {"_challenge_task_deadline_at_ms": 1},
        cancelled,
        turn_id="turn-expired",
    ) is True
    assert worker._is_challenge_deadline_cancelled(
        {"_challenge_task_deadline_at_ms": 9_999_999_999_999},
        cancelled,
        turn_id="turn-live",
    ) is False
    provider_error = ProviderError("provider failed")
    assert worker._is_challenge_deadline_cancelled(
        {"_challenge_task_deadline_at_ms": 1},
        provider_error,
        turn_id="turn-expired",
    ) is False


@pytest.mark.parametrize(
    ("error_category", "expected_persistence"),
    [("cancelled", "stopped"), ("provider_error", "failure")],
)
def test_run_session_turn_impl_routes_provider_error_by_category(
    monkeypatch,
    tmp_path,
    error_category: str,
    expected_persistence: str,
) -> None:
    """Only deadline-triggered provider cancellation uses stopped persistence."""

    from pathlib import Path

    from core.llm.types import LLMError

    calls: list[str] = []
    lifecycle: list[tuple[str, dict]] = []
    control = session_service.SessionTurnControl(session_id="session-1", turn_id="turn-1")
    context = {
        "session_id": "session-1",
        "turn_id": "turn-1",
        "turn_control": control,
        "user_message": "run challenge task",
        "_challenge_task_deadline_at_ms": 1,
    }

    class _Decision:
        effective_enabled = False

    class _Assembly:
        def __init__(self) -> None:
            self.history_messages: list[dict] = []
            self.events: list = []
            self.included_event_ids: list[str] = []
            self.omitted_event_count = 0
            self.checkpoint_event_id = ""

        @staticmethod
        def to_composition_patch() -> dict:
            return {}

    runtime_agent = SimpleNamespace()

    monkeypatch.setattr(session_service, "_is_session_turn_current", lambda *_args: True)
    monkeypatch.setattr(session_service, "_normalize_optional_bool", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(session_service, "resolve_feature_decision", lambda *_args, **_kwargs: _Decision())
    monkeypatch.setattr(session_service, "_ensure_session_workspace", lambda *_args: tmp_path)
    monkeypatch.setattr(session_service, "_sync_agent_directory_project_root", lambda: None)
    monkeypatch.setattr(session_service, "_supervised_role_for_runtime_context", lambda *_args: "")
    monkeypatch.setattr(session_service, "_supervised_runtime_tool_grants_for_context", lambda *_args: None)
    monkeypatch.setattr(session_service, "_supervised_workspace_override_path", lambda *_args: None)
    monkeypatch.setattr(session_service, "_normalize_message_attachments", lambda *_args: [])
    monkeypatch.setattr(
        session_service,
        "_lightweight_chat_payload_decision",
        lambda *_args, **_kwargs: (False, "unified_conversation_chain"),
    )
    monkeypatch.setattr(session_service, "sync_llm_key_env_from_persisted_user_env", lambda **_kwargs: {"ok": True})
    monkeypatch.setattr(session_service, "_source_collection_stage_task_context_metadata", lambda *_args: {})
    monkeypatch.setattr(session_service, "_source_collection_stage_task_required_tool_names", lambda *_args: [])
    monkeypatch.setattr(session_service, "_session_task_workspace_for_turn", lambda *_args, **_kwargs: Path(tmp_path))
    monkeypatch.setattr(session_service, "_session_tool_workspace_override", lambda *_args, **_kwargs: nullcontext())
    monkeypatch.setattr(session_service, "active_agent_runtime", lambda *_args, **_kwargs: nullcontext())
    monkeypatch.setattr(session_service, "mental_model_enabled_override", lambda *_args, **_kwargs: nullcontext())
    monkeypatch.setattr(
        session_service,
        "_acquire_chat_agent_for_session",
        lambda *_args, **_kwargs: (runtime_agent, {}),
    )
    monkeypatch.setattr(session_service, "_capture_session_ui_stream", lambda *_args, **_kwargs: nullcontext())
    monkeypatch.setattr(session_service, "_history_messages_for_agent_seed", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(session_service, "_load_session_conversation_events_cached", lambda *_args: [])
    monkeypatch.setattr(session_service, "assemble_conversation_context", lambda *_args, **_kwargs: _Assembly())
    monkeypatch.setattr(session_service, "_session_context_segments_without_prompt_template", lambda *_args: [])
    monkeypatch.setattr(session_service, "_prompt_snapshot_context_segment", lambda *_args: None)
    monkeypatch.setattr(session_service, "_session_context_segments_block", lambda *_args: "")
    monkeypatch.setattr(session_service, "_recent_session_guidance_context_block", lambda *_args: "")
    monkeypatch.setattr(session_service, "_skill_runtime_context_from_invocation", lambda *_args: "")
    monkeypatch.setattr(session_service, "refresh_active_skill_contract_status", lambda value: value)
    monkeypatch.setattr(session_service, "_active_skill_runtime_context_from_contract", lambda *_args: "")
    monkeypatch.setattr(session_service, "_build_last_context_composition", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(session_service, "_append_session_conversation_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(session_service, "_set_session_live_context_composition", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(session_service, "_session_workspace_relative_path", lambda *_args: "session-1")
    monkeypatch.setattr(session_service, "_session_prompt_cache_partition", lambda *_args, **_kwargs: "partition")
    monkeypatch.setattr(session_service, "_session_prompt_cache_scope", lambda *_args, **_kwargs: "chat_session")
    monkeypatch.setattr(session_service, "_session_prompt_cache_log_fields", lambda **_kwargs: {})
    monkeypatch.setattr(session_service, "_record_session_turn_lifecycle_event", lambda _sid, phase, **kwargs: lifecycle.append((phase, kwargs)))
    monkeypatch.setattr(session_service, "_record_session_execution_registry_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(session_service, "_record_session_turn_trace_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(session_service, "_set_session_turn_progress_live_output", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(session_service, "_set_session_model_thinking_live_output", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(session_service, "_get_turn_control_stop_reason", lambda *_args: "")
    monkeypatch.setattr(session_service, "_get_session_stop_reason", lambda *_args: "")
    monkeypatch.setattr(worker, "build_research_thinking_budget_segment", lambda *_args, **_kwargs: "")
    monkeypatch.setattr(
        worker,
        "_run_session_continuation_loop",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            LLMError(error_category, "provider outcome", retryable=False)
        ),
    )
    monkeypatch.setattr(worker, "_wait_for_tool_execution_quiescence", lambda *_args: None)
    monkeypatch.setattr(worker, "_finish_session_turn_worker", lambda *_args: None)
    monkeypatch.setattr(
        session_service,
        "_persist_session_turn_result",
        lambda *_args, **_kwargs: calls.append("stopped"),
    )
    monkeypatch.setattr(
        session_service,
        "_persist_session_turn_failure",
        lambda *_args, **_kwargs: calls.append("failure"),
    )

    worker._run_session_turn_impl(context)

    assert calls == [expected_persistence], lifecycle
    assert not [phase for phase, _kwargs in lifecycle if phase == "user_visible_finished"]
    exception_events = [kwargs for phase, kwargs in lifecycle if phase == "exception"]
    assert exception_events
    if error_category == "cancelled":
        assert exception_events[-1]["outcome"] == "stopped"
        assert exception_events[-1]["fields"]["reasonCode"] == "challenge_logical_task_deadline_exhausted"
    else:
        assert exception_events[-1]["outcome"] == "failed"
        assert exception_events[-1]["fields"]["reasonCode"] == ""


@pytest.mark.parametrize(("failure_source", "expected_reason", "expected_status"), [
    ("provider_result", "failed_provider", "failed"),
    ("provider_exception", "failed_provider", "failed"),
    ("runtime_exception", "failed_runtime", "failed"),
    ("local_runtime_error", "failed_runtime", "failed_runtime"),
])
@pytest.mark.parametrize("ownership", ["current", "superseded", "unidentified"])
def test_worker_failure_is_anchored_to_the_owning_turn(
    tmp_path, monkeypatch, failure_source: str, expected_reason: str, expected_status: str, ownership: str,
) -> None:
    from core.infrastructure import developer_sandbox
    from core.llm.types import LLMError
    from core.web.services.session import persist

    session_id = "worker-failure-session"
    turn_id = "" if ownership == "unidentified" else "worker-failure-turn"
    provider_error = "provider_protocol_error: HTTP 429 rate limit exceeded"
    runtime_error = "worker preparation failed"
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path / "operator-data"))
    monkeypatch.setattr(developer_sandbox, "is_developer_mode_enabled", lambda: False)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setitem(session_service._SESSION_ACTIVE_TURN_IDS, session_id, "worker-failure-turn")
    session_service.save_session_chat_state(
        tmp_path,
        session_id,
        {
            "conversation_id": session_id,
            "last_turn_status": "running",
            "last_turn_terminal_turn_id": "prior-turn",
            "lastTurnTerminalTurnId": "prior-turn",
        },
    )
    original_state = session_service.load_session_chat_state(tmp_path, session_id)

    if ownership == "superseded":
        commit_runtime_state = persist._commit_session_turn_runtime_state

        def supersede_before_commit(*args, **kwargs):
            session_service._SESSION_ACTIVE_TURN_IDS[session_id] = "new-turn"
            return commit_runtime_state(*args, **kwargs)

        monkeypatch.setattr(persist, "_commit_session_turn_runtime_state", supersede_before_commit)

    if failure_source == "provider_result":
        session_service._persist_session_turn_result(
            session_id, {"status": "failed", "error": provider_error}, turn_id=turn_id,
        )
    elif failure_source == "provider_exception":
        session_service._persist_session_turn_failure(
            session_id, {"turn_id": turn_id}, LLMError("provider_error", provider_error, retryable=False),
        )
    elif failure_source == "runtime_exception":
        session_service._persist_session_turn_failure(
            session_id, {"turn_id": turn_id}, RuntimeError(runtime_error),
        )
    else:
        session_service._persist_session_turn_runtime_error(
            session_id, {"message": runtime_error}, raw_error=runtime_error, turn_id=turn_id,
        )

    stored = session_service.load_session_chat_state(tmp_path, session_id)
    events = session_service._load_session_conversation_events_cached(session_id)
    failures = [event for event in events if event.event_type == session_service.EVENT_TURN_FAILED]
    if ownership == "superseded":
        assert session_service._is_session_turn_current(session_id, "new-turn")
        assert stored == original_state
        assert failures == []
        return

    assert stored is not None
    assert stored["last_turn_status"] == expected_status
    assert stored["last_turn_terminal_reason"] == expected_reason
    if ownership == "current":
        assert [(event.turn_id, event.status) for event in failures] == [(turn_id, expected_reason)]
        assert stored.get("last_turn_terminal_turn_id") == turn_id
    else:
        assert not (stored.get("last_turn_terminal_turn_id") or stored.get("lastTurnTerminalTurnId"))
        assert all(not event.turn_id for event in failures)


def test_receipt_context_accepts_binding_without_research_project_id(
    monkeypatch,
) -> None:
    task = {
        "taskId": "task-1",
        "sessionId": "session-1",
        "researchProjectId": "project-1",
        "turn": {"turnId": "turn-1"},
        "modelInvocationReceiptBinding": {
            "questionStage": "generation",
            "questionId": "SCI-096",
            "questionRunId": "run-1",
            "workflowRunId": "run-1",
            "workflowId": "challenge-cup-research",
            "workflowVersionId": "v3.0",
            "formalNodeId": "hypothesis_design",
            "formalNodeRunId": "node-run-1",
            "formalNodeAttempt": 1,
            "taskId": "task-1",
            "sessionId": "session-1",
            "turnId": "turn-1",
            "modelPolicySha256": "a" * 64,
            "outcomeKinds": ["candidate"],
        },
        "challengeTaskContract": {
            "questionId": "SCI-096",
            "workflowRunId": "run-1",
            "workflowId": "challenge-cup-research",
            "workflowVersionId": "v3.0",
            "workflowNodeId": "hypothesis_design",
            "nodeRunId": "node-run-1",
            "nodeAttempt": 1,
            "modelPolicySha256": "a" * 64,
            "effectiveRoute": {
                "modelRef": "default/qwen-alias",
                "providerId": "default",
                "modelId": "qwen-plus",
            },
        },
    }
    monkeypatch.setattr(
        "core.web.services.team_workflow.research_project_agent_tasks._read_research_project_agent_task_record",
        lambda *_args, **_kwargs: task,
    )

    context = worker._model_invocation_receipt_context(
        {
            "message_metadata": {
                "teamId": "team-1",
                "researchProjectId": "project-1",
                "taskId": "task-1",
            }
        },
        session_id="session-1",
        turn_id="turn-1",
    )

    assert context is not None
    assert context["teamId"] == "team-1"
    assert context["questionStageBinding"]["formalNodeRunId"] == "node-run-1"
    assert context["modelPolicySha256"] == "a" * 64
    assert context["expectedModelRoute"]["modelRef"] == "default/qwen-alias"


def test_receipt_context_accepts_continuation_turn_of_stage_task(
    monkeypatch,
) -> None:
    """A "继续" continuation turn keeps leaving model invocation receipts.

    The orchestration-driven continuation runs on the same stage task and
    session under a new turn id while the task record still pins the parked
    turn, and its inherited metadata carries no researchProjectId. Without
    the receipt context the whole turn runs receipt-less and the node's
    completion dependency terminally blocks on a turn that actually
    succeeded.
    """
    task = {
        "taskId": "stagetask-1",
        "sessionId": "session-1",
        "researchProjectId": "project-1",
        "turn": {"turnId": "turn-1", "turnIds": ["turn-1", "turn-2"]},
        "modelInvocationReceiptBinding": None,
        "challengeTaskContract": {
            "stageId": "generation",
            "questionId": "SCI-009",
            "workflowRunId": "run-1",
            "workflowId": "challenge-cup-knowledge-sideflow",
            "workflowVersionId": "wv-1",
            "workflowNodeId": "source_finding",
            "nodeRunId": "node-run-1",
            "nodeAttempt": 2,
            "modelPolicySha256": "b" * 64,
            "effectiveRoute": {
                "modelRef": "dashscope_main/qwen3.8-flash",
                "providerId": "dashscope_main",
                "modelId": "qwen3.8-flash",
            },
        },
    }
    monkeypatch.setattr(
        "core.web.services.team_workflow.source_collection.stage_session._read_source_collection_stage_session_task_record",
        lambda *_args, **_kwargs: task,
    )

    context = worker._model_invocation_receipt_context(
        {
            "message_metadata": {
                "kind": "source_collection_stage_session_task",
                "sourceSurface": "team_workflow_agent_turn_continuation",
                "teamId": "team-1",
                "taskId": "stagetask-1",
                "sourceCollectionStageTaskId": "stagetask-1",
                "continuationOfTurnId": "turn-1",
            }
        },
        session_id="session-1",
        turn_id="turn-2",
    )

    assert context is not None
    assert context["teamId"] == "team-1"
    binding = context["questionStageBinding"]
    assert binding["formalNodeRunId"] == "node-run-1"
    assert binding["turnId"] == "turn-2"
    assert binding["taskId"] == "stagetask-1"

    # A turn id that neither matches the stored turn nor continues it stays
    # rejected: the strict single-turn pin must survive this change.
    stranger = worker._model_invocation_receipt_context(
        {
            "message_metadata": {
                "teamId": "team-1",
                "taskId": "stagetask-1",
                "sourceCollectionStageTaskId": "stagetask-1",
                "continuationOfTurnId": "turn-9",
            }
        },
        session_id="session-1",
        turn_id="turn-3",
    )
    assert stranger is None

    # Without any continuation claim, a differing turn id is still rejected.
    unclaimed = worker._model_invocation_receipt_context(
        {
            "message_metadata": {
                "teamId": "team-1",
                "researchProjectId": "project-1",
                "taskId": "stagetask-1",
                "sourceCollectionStageTaskId": "stagetask-1",
            }
        },
        session_id="session-1",
        turn_id="turn-3",
    )
    assert unclaimed is None


def test_challenge_receipt_sink_enqueues_durable_registry_intent(monkeypatch) -> None:
    recorded: list[dict] = []
    runtime = SimpleNamespace(store=object())
    monkeypatch.setattr(
        "core.web.services.team_workflow.research_runtime.runtime_factory.production_workflow_runtime",
        lambda: runtime,
    )
    monkeypatch.setattr(
        "core.web.services.team_workflow.research_runtime.runtime_factory.wake_production_workflow_runtime",
        lambda: recorded.append({"woke": True}) or True,
    )
    monkeypatch.setattr(
        "core.web.services.team_workflow.research_runtime.receipt_persistence.enqueue_question_model_invocation_receipt",
        lambda store, **kwargs: recorded.append({"store": store, **kwargs})
        or {"created": True},
    )
    capture = stream_capture.SessionTurnCapture(
        session_id="session-1",
        turn_id="turn-1",
        model_invocation_receipt_context={
            "teamId": "team-1",
            "questionStageBinding": {
                "questionId": "SCI-096",
                "workflowRunId": "run-1",
            },
        },
    )
    outcome = SimpleNamespace(model_invocation_receipt={"receiptId": "receipt-1"})

    assert stream_capture._persist_challenge_model_invocation_receipt(capture, outcome) is True
    assert recorded == [
        {
            "store": runtime.store,
            "team_id": "team-1",
            "question_id": "SCI-096",
            "workflow_run_id": "run-1",
            "receipt": {"receiptId": "receipt-1"},
        },
        {"woke": True},
    ]


def test_ordinary_session_does_not_enqueue_challenge_receipt(monkeypatch) -> None:
    monkeypatch.setattr(
        "core.web.services.team_workflow.research_runtime.receipt_persistence.enqueue_question_model_invocation_receipt",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("ordinary chat must not enqueue challenge receipts")
        ),
    )
    capture = stream_capture.SessionTurnCapture(session_id="session-chat", turn_id="turn-chat")
    outcome = SimpleNamespace(model_invocation_receipt={"receiptId": "receipt-chat"})

    assert stream_capture._persist_challenge_model_invocation_receipt(capture, outcome) is False


def test_challenge_receipt_durable_enqueue_failure_marks_formal_turn_fail_closed(
    monkeypatch,
) -> None:
    diagnostics: list[dict] = []
    monkeypatch.setattr(
        "core.web.services.team_workflow.research_runtime.runtime_factory.production_workflow_runtime",
        lambda: SimpleNamespace(store=object()),
    )
    monkeypatch.setattr(
        "core.web.services.team_workflow.research_runtime.receipt_persistence.enqueue_question_model_invocation_receipt",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            OSError("ledger unavailable")
        ),
    )
    monkeypatch.setattr(
        "core.web.services.runtime_scene_service.record_runtime_scene_event_quietly",
        lambda component, phase, event_code, **kwargs: diagnostics.append(
            {
                "component": component,
                "phase": phase,
                "eventCode": event_code,
                **kwargs,
            }
        ),
    )
    capture = stream_capture.SessionTurnCapture(
        session_id="session-1",
        turn_id="turn-1",
        model_invocation_receipt_context={
            "teamId": "team-1",
            "questionStageBinding": {
                "questionId": "SCI-096",
                "workflowRunId": "run-1",
            },
        },
    )
    outcome = SimpleNamespace(model_invocation_receipt={"receiptId": "receipt-1"})

    assert stream_capture._persist_challenge_model_invocation_receipt(capture, outcome) is False
    assert (
        capture.challenge_receipt_failure_code
        == "challenge_receipt_durable_enqueue_failed"
    )
    assert diagnostics[0]["eventCode"] == (
        "challenge_model_invocation_receipt_durable_enqueue_failed"
    )
    assert diagnostics[0]["fields"] == {
        "teamId": "team-1",
        "questionId": "SCI-096",
        "workflowRunId": "run-1",
        "errorType": "OSError",
    }


def test_challenge_receipt_enqueue_failure_never_commits_success_outcome(
    monkeypatch,
) -> None:
    event_bus = EventBus()
    committed: list[object] = []
    monkeypatch.setattr("core.ui.get_ui", lambda: object())
    monkeypatch.setattr(stream_capture, "_ensure_session_ui_capture_hooks", lambda _ui: None)
    monkeypatch.setattr(
        stream_capture,
        "_seed_capture_from_live_feedback_events",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        stream_capture,
        "_commit_session_capture_reasoning_segments",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        stream_capture,
        "_commit_session_capture_assistant_segment",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(session_service, "get_event_bus", lambda: event_bus)
    monkeypatch.setattr(session_service, "llm_status_context", lambda **_kwargs: nullcontext())
    monkeypatch.setattr(session_service, "_set_session_live_output", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(
        session_service,
        "append_conversation_turn_outcome",
        lambda *_args, **_kwargs: committed.append(_args[-1]),
    )
    monkeypatch.setattr(
        session_service,
        "_invalidate_session_conversation_events_cache",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "core.web.services.team_workflow.research_runtime.runtime_factory.production_workflow_runtime",
        lambda: SimpleNamespace(store=object()),
    )
    monkeypatch.setattr(
        "core.web.services.team_workflow.research_runtime.receipt_persistence.enqueue_question_model_invocation_receipt",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("ledger unavailable")),
    )
    monkeypatch.setattr(
        "core.web.services.runtime_scene_service.record_runtime_scene_event_quietly",
        lambda *_args, **_kwargs: None,
    )
    capture = stream_capture.SessionTurnCapture(
        session_id="session-1",
        turn_id="turn-1",
        model_invocation_receipt_context={
            "teamId": "team-1",
            "questionStageBinding": {
                "questionId": "SCI-096",
                "workflowRunId": "run-1",
            },
        },
    )
    outcome = SimpleNamespace(model_invocation_receipt={"receiptId": "receipt-1"})

    with stream_capture._capture_session_ui_stream("session-1", capture):
        event_bus.publish(EventNames.LLM_RESPONSE, {"turn_outcome": outcome})

    assert committed == []
    with pytest.raises(RuntimeError, match="challenge_receipt_durable_enqueue_failed"):
        worker._raise_for_challenge_receipt_failure(capture)


def test_receipt_context_rejects_mismatched_project_metadata(monkeypatch) -> None:
    task = {
        "taskId": "task-1",
        "sessionId": "session-1",
        "researchProjectId": "project-authoritative",
        "turn": {"turnId": "turn-1"},
        "modelInvocationReceiptBinding": {},
    }
    monkeypatch.setattr(
        "core.web.services.team_workflow.research_project_agent_tasks._read_research_project_agent_task_record",
        lambda *_args, **_kwargs: task,
    )

    assert (
        worker._model_invocation_receipt_context(
            {
                "message_metadata": {
                    "teamId": "team-1",
                    "researchProjectId": "project-client",
                    "taskId": "task-1",
                }
            },
            session_id="session-1",
            turn_id="turn-1",
        )
        is None
    )


def test_run_session_turn_binds_child_trace_span_and_restores_context(monkeypatch) -> None:
    root = new_trace_context(request_id="worker-request")
    observed: list[tuple[dict, object]] = []

    def fake_impl(context: dict) -> None:
        observed.append((dict(context), get_current_trace_context()))

    monkeypatch.setattr(worker, "_run_session_turn_impl", fake_impl)

    outer = new_trace_context(request_id="outer-request")
    with bind_trace_context(outer):
        worker._run_session_turn({"trace_context_carrier": root.to_carrier()})
        assert get_current_trace_context() is outer

    assert observed
    child_context, bound = observed[0]
    assert bound is not None
    assert bound.trace_id == root.trace_id
    assert bound.parent_span_id == root.span_id
    assert bound.span_id != root.span_id
    assert child_context["trace_context_carrier"] == bound.to_carrier()
    assert get_current_trace_context() is None


def test_run_session_turn_skips_stale_turn(monkeypatch) -> None:
    """Stale turn_id must exit without running agent."""

    calls: list[str] = []

    monkeypatch.setattr(session_service, "_is_session_turn_current", lambda sid, tid: False)
    monkeypatch.setattr(
        session_service,
        "_record_session_turn_lifecycle_event",
        lambda *args, **kwargs: calls.append("lifecycle"),
    )
    monkeypatch.setattr(
        session_service,
        "_persist_session_turn_result",
        lambda *args, **kwargs: calls.append("persist"),
    )

    worker._run_session_turn(
        {
            "session_id": "worker-s1",
            "turn_id": "stale-turn",
            "user_message": "hello",
        }
    )
    assert "lifecycle" in calls
    assert "persist" not in calls


def test_run_session_turn_aborts_prepare_when_stop_already_requested(monkeypatch) -> None:
    """A user stop during prepare must not wait for agent context / prompt snapshot."""

    calls: list[str] = []
    control = session_service.SessionTurnControl(session_id="worker-s1", turn_id="turn-stop")
    control.request_stop("operator requested stop")

    class _Decision:
        effective_enabled = False

    monkeypatch.setattr(session_service, "_is_session_turn_current", lambda sid, tid: True)
    monkeypatch.setattr(session_service, "_normalize_optional_bool", lambda value: False)
    monkeypatch.setattr(session_service, "resolve_feature_decision", lambda *args, **kwargs: _Decision())
    monkeypatch.setattr(
        session_service,
        "_ensure_session_workspace",
        lambda *args, **kwargs: calls.append("workspace") or (_ for _ in ()).throw(AssertionError("prepare continued")),
    )
    monkeypatch.setattr(
        session_service,
        "_persist_session_turn_result",
        lambda *args, **kwargs: calls.append("persist"),
    )
    monkeypatch.setattr(
        session_service,
        "_record_session_turn_lifecycle_event",
        lambda session_id, phase, **kwargs: calls.append(str(phase)),
    )
    monkeypatch.setattr(
        session_service,
        "_ensure_session_turn_terminal_fallback",
        lambda *args, **kwargs: calls.append("fallback"),
    )
    monkeypatch.setattr(
        session_service,
        "_record_session_execution_registry_event",
        lambda *args, **kwargs: calls.append("registry"),
    )
    monkeypatch.setattr(
        session_service,
        "_set_session_running",
        lambda *args, **kwargs: calls.append("running_cleared"),
    )
    monkeypatch.setattr(
        session_service,
        "_clear_session_turn_control",
        lambda *args, **kwargs: calls.append("control_cleared"),
    )
    monkeypatch.setattr(
        session_service,
        "_publish_session_detail_snapshot",
        lambda *args, **kwargs: calls.append("published"),
    )

    worker._run_session_turn(
        {
            "session_id": "worker-s1",
            "turn_id": "turn-stop",
            "turn_control": control,
            "user_message": "hello",
        }
    )

    assert "workspace" not in calls
    assert "persist" in calls
    assert "stop_observed" in calls
    assert "worker_finished" in calls
    assert "running_cleared" in calls


def test_run_session_turn_aborts_when_prepare_context_interrupted(monkeypatch, tmp_path):
    from core.orchestration.context_engine import AgentContextInterrupted

    calls: list[str] = []
    control = session_service.SessionTurnControl(session_id="worker-s1", turn_id="turn-stop")

    class _Decision:
        effective_enabled = False

    monkeypatch.setattr(session_service, "_is_session_turn_current", lambda sid, tid: True)
    monkeypatch.setattr(session_service, "_normalize_optional_bool", lambda value: False)
    monkeypatch.setattr(session_service, "resolve_feature_decision", lambda *args, **kwargs: _Decision())
    monkeypatch.setattr(session_service, "_ensure_session_workspace", lambda *args, **kwargs: tmp_path)
    monkeypatch.setattr(session_service, "_sync_agent_directory_project_root", lambda *args, **kwargs: None)
    monkeypatch.setattr(session_service, "get_agent", lambda *args, **kwargs: {"agentId": "agent-1"})
    monkeypatch.setattr(session_service, "_supervised_role_for_runtime_context", lambda *args, **kwargs: "")
    monkeypatch.setattr(session_service, "_supervised_runtime_tool_grants_for_context", lambda *args, **kwargs: None)
    monkeypatch.setattr(session_service, "_ensure_session_agent_prompt_snapshot", lambda *args, **kwargs: {})
    monkeypatch.setattr(session_service, "_render_agent_prompt_snapshot_block", lambda *args, **kwargs: "")
    monkeypatch.setattr(session_service, "_normalize_message_attachments", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        session_service,
        "_lightweight_chat_payload_decision",
        lambda *args, **kwargs: (False, "unified_conversation_chain"),
    )

    def fake_build(*args, **kwargs):
        calls.append("context")
        checker = kwargs.get("interrupt_checker")
        assert callable(checker)
        # Provider HTTP abort stays enabled for ordinary session turns so a user
        # stop interrupts an in-flight model stream instead of waiting for the
        # next cooperative checkpoint.
        assert getattr(checker, "_vibelution_chat_provider_abort_enabled", None) is True
        assert getattr(checker, "_vibelution_stop_event", None) is control.stop_event
        assert control.stop_event.is_set() is False
        control.request_stop("operator requested stop")
        assert control.stop_event.is_set() is True
        raise AgentContextInterrupted(
            "operator requested stop",
            stage="prepare_agent_context.group_context_events",
        )

    monkeypatch.setattr(session_service, "build_agent_context", fake_build)
    monkeypatch.setattr(
        session_service,
        "_persist_session_turn_result",
        lambda *args, **kwargs: calls.append("persist"),
    )
    monkeypatch.setattr(
        session_service,
        "_record_session_turn_lifecycle_event",
        lambda session_id, phase, **kwargs: calls.append(str(phase)),
    )
    monkeypatch.setattr(
        session_service,
        "_ensure_session_turn_terminal_fallback",
        lambda *args, **kwargs: calls.append("fallback"),
    )
    monkeypatch.setattr(
        session_service,
        "_record_session_execution_registry_event",
        lambda *args, **kwargs: calls.append("registry"),
    )
    monkeypatch.setattr(
        session_service,
        "_set_session_running",
        lambda *args, **kwargs: calls.append("running_cleared"),
    )
    monkeypatch.setattr(
        session_service,
        "_clear_session_turn_control",
        lambda *args, **kwargs: calls.append("control_cleared"),
    )
    monkeypatch.setattr(
        session_service,
        "_publish_session_detail_snapshot",
        lambda *args, **kwargs: calls.append("published"),
    )
    monkeypatch.setattr(
        session_service,
        "evaluate_agent_workspace_write",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("prepare continued after interrupt")),
    )

    worker._run_session_turn(
        {
            "session_id": "worker-s1",
            "turn_id": "turn-stop",
            "turn_control": control,
            "agent_id": "agent-1",
            "user_message": "hello",
        }
    )

    assert "context" in calls
    assert "persist" in calls
    assert "stop_observed" in calls
    assert "worker_finished" in calls
    assert "running_cleared" in calls


def test_run_session_turn_stop_during_agent_create_aborts_before_context_build(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(session_service, "sync_llm_key_env_from_persisted_user_env", lambda **_kwargs: {"ok": True})
    """A stop landing while the runtime agent is being built must not pay for context assembly."""

    calls: list[str] = []
    lifecycle: list[tuple[str, dict]] = []
    control = session_service.SessionTurnControl(session_id="worker-s1", turn_id="turn-stop")

    class _Decision:
        effective_enabled = False

    monkeypatch.setattr(session_service, "_is_session_turn_current", lambda sid, tid: True)
    monkeypatch.setattr(session_service, "_normalize_optional_bool", lambda value: False)
    monkeypatch.setattr(session_service, "resolve_feature_decision", lambda *args, **kwargs: _Decision())
    monkeypatch.setattr(session_service, "_ensure_session_workspace", lambda *args, **kwargs: tmp_path)
    monkeypatch.setattr(session_service, "_sync_agent_directory_project_root", lambda *args, **kwargs: None)
    monkeypatch.setattr(session_service, "get_agent", lambda *args, **kwargs: {"agentId": "agent-1"})
    monkeypatch.setattr(session_service, "_supervised_role_for_runtime_context", lambda *args, **kwargs: "")
    monkeypatch.setattr(session_service, "_supervised_runtime_tool_grants_for_context", lambda *args, **kwargs: None)
    monkeypatch.setattr(session_service, "_ensure_session_agent_prompt_snapshot", lambda *args, **kwargs: {})
    monkeypatch.setattr(session_service, "_render_agent_prompt_snapshot_block", lambda *args, **kwargs: "")
    monkeypatch.setattr(session_service, "_session_reasoning_effort_snapshot", lambda *args, **kwargs: "")
    monkeypatch.setattr(session_service, "_resolve_session_agent_llm", lambda *args, **kwargs: None)
    monkeypatch.setattr(session_service, "_normalize_message_attachments", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        session_service,
        "_lightweight_chat_payload_decision",
        lambda *args, **kwargs: (False, "unified_conversation_chain"),
    )

    def fake_acquire(*args, **kwargs):
        calls.append("agent_create")
        control.request_stop("operator requested stop")
        return SimpleNamespace(), {}

    monkeypatch.setattr(session_service, "_acquire_chat_agent_for_session", fake_acquire)
    # The context build at this point only feeds the early packet; returning
    # None keeps the historical-agent fallback path so the flow reaches the
    # agent-create stage where the stop lands.
    monkeypatch.setattr(session_service, "build_agent_context", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        session_service,
        "_persist_session_turn_result",
        lambda *args, **kwargs: calls.append("persist"),
    )
    monkeypatch.setattr(
        session_service,
        "_record_session_turn_lifecycle_event",
        lambda session_id, phase, **kwargs: calls.append(str(phase)) or lifecycle.append((str(phase), kwargs)),
    )
    monkeypatch.setattr(
        session_service,
        "_ensure_session_turn_terminal_fallback",
        lambda *args, **kwargs: calls.append("fallback"),
    )
    monkeypatch.setattr(
        session_service,
        "_record_session_execution_registry_event",
        lambda *args, **kwargs: calls.append("registry"),
    )
    monkeypatch.setattr(
        session_service,
        "_set_session_running",
        lambda *args, **kwargs: calls.append("running_cleared"),
    )
    monkeypatch.setattr(
        session_service,
        "_clear_session_turn_control",
        lambda *args, **kwargs: calls.append("control_cleared"),
    )
    monkeypatch.setattr(
        session_service,
        "_publish_session_detail_snapshot",
        lambda *args, **kwargs: calls.append("published"),
    )

    worker._run_session_turn(
        {
            "session_id": "worker-s1",
            "turn_id": "turn-stop",
            "turn_control": control,
            "agent_id": "agent-1",
            "user_message": "hello",
        }
    )

    stop_stages = [
        kwargs.get("fields", {}).get("stage")
        for phase, kwargs in lifecycle
        if phase == "stop_observed"
    ]
    assert stop_stages == ["prepare_agent_runtime"]
    assert "agent_create" in calls
    assert "persist" in calls
    assert "worker_finished" in calls
    assert "running_cleared" in calls


def _install_full_prepare_reach_harness(monkeypatch, tmp_path, *, calls, lifecycle) -> None:
    """Patch the whole prepare path so ``_run_session_turn_impl`` reaches the run handoff.

    Mirrors the provider-error routing harness: everything from workspace setup
    down to ``_run_session_continuation_loop`` is stubbed; individual tests
    decide where the user stop lands and what must not run afterwards.
    """

    from pathlib import Path

    from core.llm.types import LLMError

    runtime_agent = SimpleNamespace()

    class _Decision:
        effective_enabled = False

    class _Assembly:
        history_messages: list = []
        events: list = []
        included_event_ids: list = []
        omitted_event_count = 0
        checkpoint_event_id = ""

        @staticmethod
        def to_composition_patch() -> dict:
            return {}

    monkeypatch.setattr(session_service, "_is_session_turn_current", lambda *_args: True)
    monkeypatch.setattr(session_service, "_normalize_optional_bool", lambda *_args, **_kwargs: False)
    monkeypatch.setattr(session_service, "resolve_feature_decision", lambda *_args, **_kwargs: _Decision())
    monkeypatch.setattr(session_service, "_ensure_session_workspace", lambda *_args: tmp_path)
    monkeypatch.setattr(session_service, "_sync_agent_directory_project_root", lambda: None)
    monkeypatch.setattr(session_service, "_supervised_role_for_runtime_context", lambda *_args: "")
    monkeypatch.setattr(session_service, "_supervised_runtime_tool_grants_for_context", lambda *_args: None)
    monkeypatch.setattr(session_service, "_supervised_workspace_override_path", lambda *_args: None)
    monkeypatch.setattr(session_service, "_normalize_message_attachments", lambda *_args: [])
    monkeypatch.setattr(
        session_service,
        "_lightweight_chat_payload_decision",
        lambda *_args, **_kwargs: (False, "unified_conversation_chain"),
    )
    monkeypatch.setattr(session_service, "sync_llm_key_env_from_persisted_user_env", lambda **_kwargs: {"ok": True})
    monkeypatch.setattr(session_service, "_source_collection_stage_task_context_metadata", lambda *_args: {})
    monkeypatch.setattr(session_service, "_source_collection_stage_task_required_tool_names", lambda *_args: [])
    monkeypatch.setattr(session_service, "_session_task_workspace_for_turn", lambda *_args, **_kwargs: Path(tmp_path))
    monkeypatch.setattr(session_service, "_session_tool_workspace_override", lambda *_args, **_kwargs: nullcontext())
    monkeypatch.setattr(session_service, "active_agent_runtime", lambda *_args, **_kwargs: nullcontext())
    monkeypatch.setattr(session_service, "mental_model_enabled_override", lambda *_args, **_kwargs: nullcontext())
    monkeypatch.setattr(
        session_service,
        "_acquire_chat_agent_for_session",
        lambda *_args, **_kwargs: (runtime_agent, {}),
    )
    monkeypatch.setattr(session_service, "_capture_session_ui_stream", lambda *_args, **_kwargs: nullcontext())
    monkeypatch.setattr(session_service, "_history_messages_for_agent_seed", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(session_service, "_load_session_conversation_events_cached", lambda *_args: [])
    monkeypatch.setattr(session_service, "assemble_conversation_context", lambda *_args, **_kwargs: _Assembly())
    monkeypatch.setattr(session_service, "_session_context_segments_without_prompt_template", lambda *_args: [])
    monkeypatch.setattr(session_service, "_prompt_snapshot_context_segment", lambda *_args: None)
    monkeypatch.setattr(session_service, "_session_context_segments_block", lambda *_args: "")
    monkeypatch.setattr(session_service, "_recent_session_guidance_context_block", lambda *_args: "")
    monkeypatch.setattr(session_service, "_skill_runtime_context_from_invocation", lambda *_args: "")
    monkeypatch.setattr(session_service, "refresh_active_skill_contract_status", lambda value: value)
    monkeypatch.setattr(session_service, "_active_skill_runtime_context_from_contract", lambda *_args: "")
    monkeypatch.setattr(session_service, "_build_last_context_composition", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(session_service, "_append_session_conversation_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(session_service, "_set_session_live_context_composition", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(session_service, "_session_workspace_relative_path", lambda *_args: "session-1")
    monkeypatch.setattr(session_service, "_session_prompt_cache_partition", lambda *_args, **_kwargs: "partition")
    monkeypatch.setattr(session_service, "_session_prompt_cache_scope", lambda *_args, **_kwargs: "chat_session")
    monkeypatch.setattr(session_service, "_session_prompt_cache_log_fields", lambda **_kwargs: {})
    monkeypatch.setattr(session_service, "_record_session_turn_lifecycle_event", lambda _sid, phase, **kwargs: lifecycle.append((phase, kwargs)))
    monkeypatch.setattr(session_service, "_record_session_execution_registry_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(session_service, "_record_session_turn_trace_event", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(session_service, "_set_session_turn_progress_live_output", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(session_service, "_set_session_model_thinking_live_output", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(session_service, "_get_session_stop_reason", lambda *_args: "")
    monkeypatch.setattr(worker, "build_research_thinking_budget_segment", lambda *_args, **_kwargs: "")
    monkeypatch.setattr(worker, "_wait_for_tool_execution_quiescence", lambda *_args: None)
    monkeypatch.setattr(worker, "_finish_session_turn_worker", lambda *_args: None)
    monkeypatch.setattr(
        session_service,
        "_persist_session_turn_result",
        lambda *_args, **_kwargs: calls.append("stopped"),
    )
    monkeypatch.setattr(
        session_service,
        "_persist_session_turn_failure",
        lambda *_args, **_kwargs: calls.append("failure"),
    )

    def forbidden_continuation(*args, **kwargs):
        calls.append("continuation")
        raise LLMError("api_error", "model request must not start", retryable=False)

    monkeypatch.setattr(worker, "_run_session_continuation_loop", forbidden_continuation)


def test_run_session_turn_stop_during_history_assembly_aborts_before_run(monkeypatch, tmp_path) -> None:
    """A stop landing during the history ledger walk must not pay for the remaining seed stages."""

    class _Assembly:
        history_messages: list = []
        events: list = []
        included_event_ids: list = []
        omitted_event_count = 0
        checkpoint_event_id = ""

        @staticmethod
        def to_composition_patch() -> dict:
            return {}

    calls: list[str] = []
    lifecycle: list[tuple[str, dict]] = []
    control = session_service.SessionTurnControl(session_id="session-1", turn_id="turn-1")

    def stop_mid_assembly(*_args, **_kwargs):
        control.request_stop("operator requested stop")
        return _Assembly()

    _install_full_prepare_reach_harness(monkeypatch, tmp_path, calls=calls, lifecycle=lifecycle)
    monkeypatch.setattr(session_service, "assemble_conversation_context", stop_mid_assembly)
    stopped_results: list[dict] = []

    def persist_pre_model_stop(_session_id, result, **_kwargs):
        calls.append("stopped")
        stopped_results.append(result)

    monkeypatch.setattr(session_service, "_persist_session_turn_result", persist_pre_model_stop)

    worker._run_session_turn_impl(
        {
            "session_id": "session-1",
            "turn_id": "turn-1",
            "turn_control": control,
            "user_message": "hello",
        }
    )

    stop_stages = [
        kwargs.get("fields", {}).get("stage")
        for phase, kwargs in lifecycle
        if phase == "stop_observed"
    ]
    assert stop_stages == ["prepare_history_assembly"]
    assert "continuation" not in calls
    assert calls == ["stopped"]
    assert stopped_results[0]["llm_usage"] == {"source": "not_called"}


def test_run_session_turn_stop_after_history_seed_has_not_called_usage(monkeypatch, tmp_path) -> None:
    calls, lifecycle, results = [], [], []
    control = session_service.SessionTurnControl(session_id="session-1", turn_id="turn-1")
    _install_full_prepare_reach_harness(monkeypatch, tmp_path, calls=calls, lifecycle=lifecycle)

    def stop_after_seed(_session_id, phase, **kwargs):
        lifecycle.append((phase, kwargs))
        if phase == "history_assembled":
            control.request_stop("operator requested stop")

    monkeypatch.setattr(session_service, "_record_session_turn_lifecycle_event", stop_after_seed)
    monkeypatch.setattr(session_service, "_persist_session_turn_result", lambda _sid, result, **_kw: results.append(result))
    worker._run_session_turn_impl({
        "session_id": "session-1", "turn_id": "turn-1",
        "turn_control": control, "user_message": "hello",
    })

    assert "continuation" not in calls
    assert [kwargs["fields"]["stage"] for phase, kwargs in lifecycle if phase == "stop_observed"] == ["preflight"]
    assert len(results) == 1
    assert results[0]["llm_usage"] == {"source": "not_called"}


@pytest.mark.parametrize("receipt,record_fails", [
    ({"turnId": "receipt-turn", "finalStatus": "needs_continue", "terminalReason": "needs_continue"}, False),
    ({"turnId": "receipt-turn", "finalStatus": "paused_limit", "terminalReason": "paused_limit"}, False),
    ({"turnId": "receipt-turn", "finalStatus": "failed_provider", "terminalReason": "failed_provider"}, False),
    ({"turnId": "receipt-turn", "finalStatus": "completed", "terminalReason": "success"}, False),
    ({"turnId": "receipt-turn", "finalStatus": "completed", "terminalReason": "success"}, True),
    (None, False),
    ({"turnId": "other-turn", "finalStatus": "completed", "terminalReason": "success"}, False),
])
def test_worker_records_committed_agent_run_before_releasing_owner(monkeypatch, tmp_path, receipt, record_fails):
    from core.web.services.session import runtime_glue

    calls, lifecycle, recorded = [], [], []
    _install_full_prepare_reach_harness(monkeypatch, tmp_path, calls=calls, lifecycle=lifecycle)
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "get_agent", lambda *_args, **_kwargs: {"agentId": "agent-receipt", "status": "active"})
    monkeypatch.setattr(session_service, "_ensure_session_agent_prompt_snapshot", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(session_service, "_render_agent_prompt_snapshot_block", lambda *_args: "")
    monkeypatch.setattr(session_service, "_session_reasoning_effort_snapshot", lambda *_args: "")
    monkeypatch.setattr(session_service, "_resolve_session_agent_llm", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(session_service, "build_agent_context", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(session_service, "_is_session_turn_current", runtime_glue._is_session_turn_current)
    monkeypatch.setattr(session_service, "_schedule_session_queued_turn_drain", lambda *_args: None)
    monkeypatch.setattr(session_service, "notify_parent_session_of_child_return", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(session_service, "_publish_session_detail_snapshot", lambda *_args: None)
    raw = {"status": "completed", "summary": "已记录", "tool_call_count": 1}
    monkeypatch.setattr(worker, "_run_session_continuation_loop", lambda *_args, **_kwargs: raw)
    monkeypatch.setattr(session_service, "_persist_session_turn_result", lambda *_args, **_kwargs: receipt)

    def record(_agent_id, _session_id, result, *, run_id):
        assert runtime_glue._is_session_turn_current("receipt-session", run_id)
        recorded.append(result)
        if record_fails:
            raise OSError("history storage unavailable")

    monkeypatch.setattr(session_service, "record_agent_turn_result", record)
    runtime_glue._set_session_running("receipt-session", True, turn_id="receipt-turn")
    try:
        worker._run_session_turn_impl({"session_id": "receipt-session", "turn_id": "receipt-turn",
                                       "agent_id": "agent-receipt", "user_message": "keep progress"})
        assert "failure" not in calls
        expected = bool(receipt and receipt["turnId"] == "receipt-turn")
        assert len(recorded) == int(expected), (calls, lifecycle)
        if expected:
            assert recorded[0]["status"] == receipt["finalStatus"]
            assert recorded[0]["terminalReason"] == receipt["terminalReason"]
            assert recorded[0] is not raw
        assert raw["status"] == "completed"
        assert not runtime_glue._is_session_turn_current("receipt-session", "receipt-turn")
        assert ("agent_run_record_failed" in [phase for phase, _ in lifecycle]) == record_fails
    finally:
        runtime_glue._set_session_running("receipt-session", False, turn_id="receipt-turn")


def test_run_session_turn_stop_before_model_request_aborts_at_turn_start(monkeypatch, tmp_path) -> None:
    """The last pre-run checkpoint fires before the first model request handoff."""

    calls: list[str] = []
    lifecycle: list[tuple[str, dict]] = []
    control = session_service.SessionTurnControl(session_id="session-1", turn_id="turn-1")

    _install_full_prepare_reach_harness(monkeypatch, tmp_path, calls=calls, lifecycle=lifecycle)

    def stop_mid_redact(messages):
        control.request_stop("operator requested stop")
        return list(messages)

    monkeypatch.setattr(worker, "redact_research_history", stop_mid_redact)

    worker._run_session_turn_impl(
        {
            "session_id": "session-1",
            "turn_id": "turn-1",
            "turn_control": control,
            "user_message": "hello",
        }
    )

    stop_stages = [
        kwargs.get("fields", {}).get("stage")
        for phase, kwargs in lifecycle
        if phase == "stop_observed"
    ]
    assert stop_stages == ["prepare_turn_start"]
    assert "continuation" not in calls
    assert calls == ["stopped"]


def test_turn_llm_usage_tokens_extracts_provider_usage() -> None:
    assert worker._turn_llm_usage_tokens(
        {"llm_usage": {"input_tokens": 80, "output_tokens": 40}}
    ) == 120
    assert worker._turn_llm_usage_tokens(
        {"llm_usage": {"inputTokens": 80, "outputTokens": 40}}
    ) == 120
    assert worker._turn_llm_usage_tokens({"llm_usage": {"total_tokens": 70}}) == 70
    assert worker._turn_llm_usage_tokens({"llm_usage": {"source": "missing"}}) == 0
    assert worker._turn_llm_usage_tokens({"status": "completed"}) == 0
    assert worker._turn_llm_usage_tokens(None) == 0
    # Booleans are not token counts and must not poison the accumulator.
    assert worker._turn_llm_usage_tokens(
        {"llm_usage": {"input_tokens": True, "output_tokens": 3}}
    ) == 3


def test_formal_session_turn_uses_emergency_line_not_reservation_remaining(
    monkeypatch,
) -> None:
    receipt_context = {"questionStageBinding": {"workflowRunId": "run-1"}}
    monkeypatch.setattr(
        worker,
        "_challenge_budget_window",
        lambda _context: pytest.fail("soft reservation must not own turn termination"),
    )

    assert worker._session_turn_token_budget_line(receipt_context) == (
        worker.DEFAULT_SESSION_TOKEN_BUDGET,
        "challenge_emergency_default",
    )


def test_session_turn_token_budget_line_keeps_ordinary_chat_default() -> None:
    assert worker.DEFAULT_SESSION_TOKEN_BUDGET == 2_000_000
    assert worker._session_turn_token_budget_line(None) == (
        worker.DEFAULT_SESSION_TOKEN_BUDGET,
        "session_default",
    )


def test_continuation_loop_stops_when_token_budget_exhausted(tmp_path, monkeypatch) -> None:
    """Cumulative usage crossing the fuse line must stop the turn gracefully."""

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_publish_session_detail_snapshot", lambda _session_id: None)
    monkeypatch.setattr(
        worker, "_session_turn_token_budget_line", lambda _context: (100, "session_default")
    )
    lifecycle_events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        session_service,
        "_record_session_turn_lifecycle_event",
        lambda session_id, phase, **kwargs: lifecycle_events.append((str(phase), dict(kwargs))),
    )
    calls: list[int] = []

    def fake_run_existing_agent_single_turn(agent, **kwargs):
        calls.append(1)
        return {
            "status": "completed",
            "summary": "仍在推进，尚未收口。",
            "raw_output": "仍在推进，尚未收口。",
            "outcome": "progress",
            "tool_call_count": 1,
            "tool_trace": [{"name": "task_update_tool", "status": "done", "summary": "progress"}],
            "llm_usage": {"input_tokens": 80, "output_tokens": 40},
        }

    monkeypatch.setattr(session_service, "run_existing_agent_single_turn", fake_run_existing_agent_single_turn)

    turn_control = session_service._create_session_turn_control("session-token-fuse")
    try:
        result = worker._run_session_continuation_loop(
            object(),
            context={},
            session_id="session-token-fuse",
            turn_control=turn_control,
            initial_prompt="开始长任务",
            history_messages=[],
            allow_internal_auto_continue=True,
            max_internal_auto_continue_turns=5,
        )
    finally:
        session_service._clear_session_turn_control("session-token-fuse", turn_id=turn_control.turn_id)

    assert len(calls) == 1
    assert isinstance(result, dict)
    assert result["status"] == "paused_limit"
    assert result["metadata"]["continuation_pause_reason"] == "token_budget_exhausted"
    assert result["metadata"]["continuation_limit_reached"] is True
    fused_events = [
        fields
        for phase, kwargs in lifecycle_events
        if phase == "followup_prompt_blocked"
        for fields in [kwargs.get("fields") or {}]
    ]
    assert any(
        fields.get("reason") == "token_budget_exhausted"
        and fields.get("cumulativeSessionTokens") == 120
        and fields.get("tokenBudgetLine") == 100
        and fields.get("tokenBudgetSource") == "session_default"
        for fields in fused_events
    )


def test_continuation_loop_binds_turn_guidance_provider_before_agent_turn(tmp_path, monkeypatch) -> None:
    """Each agent turn in the loop must receive the host guidance provider."""

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_publish_session_detail_snapshot", lambda _session_id: None)
    bound: list[object] = []
    observed: dict[str, object] = {}

    class FakeAgent:
        def set_turn_guidance_provider(self, provider=None):
            bound.append(provider)

    def provider_source():
        return ["运行中引导"]

    def fake_run_existing_agent_single_turn(_agent, **_kwargs):
        observed["boundIsProvider"] = bool(bound) and bound[-1] is provider_source
        return {
            "status": "completed",
            "summary": "已按引导收口。",
            "raw_output": "已按引导收口。",
            "outcome": "done",
            "tool_call_count": 0,
            "tool_trace": [],
        }

    monkeypatch.setattr(
        session_service,
        "run_existing_agent_single_turn",
        fake_run_existing_agent_single_turn,
    )

    turn_control = session_service._create_session_turn_control("session-guidance-provider")
    try:
        result = worker._run_session_continuation_loop(
            FakeAgent(),
            context={},
            session_id="session-guidance-provider",
            turn_control=turn_control,
            initial_prompt="开始长任务",
            history_messages=[],
            guidance_provider=provider_source,
        )
    finally:
        session_service._clear_session_turn_control(
            "session-guidance-provider",
            turn_id=turn_control.turn_id,
        )

    assert result["status"] == "completed"
    assert observed["boundIsProvider"] is True


@pytest.mark.parametrize("guidance_texts", [["focus on tests"], ["focus on tests", "keep the history"]])
@pytest.mark.parametrize("with_history", [False, True])
def test_first_send_guidance_preserves_ledger_seed_and_is_injected_once(
    tmp_path, monkeypatch, guidance_texts, with_history
) -> None:
    """Exercise the worker -> runner -> real Agent send gate before any reply."""
    import agent as agent_module
    from core.chat import conversation_ledger
    from core.chat.turn_journal import TurnJournalEvent
    from core.infrastructure.runtime_input import build_chat_guidance_message, build_chat_user_message
    from core.orchestration.agent_modes import AgentMode

    session_id, turn_id = "session-first-guide", "turn-first-guide"
    history = (
        [{"role": "user", "content": "prior request"}, {"role": "assistant", "content": "prior answer"}]
        if with_history
        else []
    )
    rows = [
        {"turnId": "turn-prior", "eventType": f"{item['role']}_message", "payload": item}
        for item in history
    ] + [
        {"turnId": turn_id, "eventType": "user_message", "payload": {"content": "initial request"}},
        *[
            {"turnId": turn_id, "eventType": "user_message", "payload": {"content": text, "metadata": {"kind": "user_guidance"}}}
            for text in guidance_texts
        ],
    ]
    events = [TurnJournalEvent.from_dict({**row, "sequence": index}) for index, row in enumerate(rows, 1)]
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_load_session_conversation_events_cached", lambda _session_id: events)
    monkeypatch.setattr(conversation_ledger, "load_conversation_events", lambda *_args: events)
    monkeypatch.setattr(session_service, "_publish_session_detail_snapshot", lambda _session_id: None)
    monkeypatch.setattr(agent_module, "_record_agent_scene_event", lambda *_args, **_kwargs: None)

    runtime = agent_module.AgentRuntime.__new__(agent_module.AgentRuntime)
    runtime._active_turn_messages = None
    runtime._seeded_history_ledger_fingerprint = ""
    runtime._get_mode_policy = lambda: SimpleNamespace(mode=AgentMode.CHAT)
    runtime.is_mental_model_enabled_for_turn = lambda: False
    runtime._chat_ledger_identity = lambda: (tmp_path, session_id, turn_id)
    errors = []
    runtime._handle_turn_journal_replay_failure = lambda exc: errors.append(exc.error_type)
    payloads = []
    pending_guidance = list(guidance_texts)

    def guidance_provider():
        drained = list(pending_guidance)
        pending_guidance.clear()
        return drained

    def run_single_turn(initial_prompt=None, **_kwargs):
        messages = [*list(runtime._active_turn_messages or []), build_chat_user_message(initial_prompt)]
        messages = runtime._apply_turn_guidance_messages(messages)
        # The next boundary cannot inject the already-consumed guidance again.
        assert runtime._apply_turn_guidance_messages(messages) is messages
        messages, ok = runtime._reconcile_chat_conversation_before_llm(messages)
        if not ok:
            return {"status": "failed", "error": "journal reconciliation blocked"}
        payloads.append(messages)
        return {"status": "completed", "summary": "结论：已完成。", "outcome": "done"}

    runtime.run_single_turn = run_single_turn
    result = worker._run_session_continuation_loop(
        runtime,
        context={},
        session_id=session_id,
        turn_control=SimpleNamespace(turn_id=turn_id, snapshot=lambda: {}),
        initial_prompt="initial request",
        history_messages=history,
        guidance_provider=guidance_provider,
    )

    assert result["status"] == "completed", errors
    assert errors == []
    assert len(payloads) == 1
    from core.chat.conversation_invariant import conversation_layer_fingerprint, conversation_layer_messages

    dialogue = conversation_layer_messages(payloads[0])
    expected_history = [build_chat_user_message("prior request"), {"role": "assistant", "content": "prior answer"}] if with_history else []
    expected = [*expected_history, build_chat_user_message("initial request"), *[build_chat_guidance_message(text) for text in guidance_texts]]
    assert len(dialogue) == len(expected)
    assert conversation_layer_fingerprint(dialogue) == conversation_layer_fingerprint(expected)


def test_empty_history_cannot_receive_provenance_for_nonempty_ledger(tmp_path, monkeypatch) -> None:
    from core.chat.conversation_invariant import ConversationSeedInvariantError
    from core.chat.turn_journal import TurnJournalEvent

    events = [TurnJournalEvent.from_dict({"eventType": "user_message", "turnId": "turn-prior", "payload": {"content": "must survive"}})]
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_load_session_conversation_events_cached", lambda _session_id: events)
    calls = []
    monkeypatch.setattr(session_service, "run_existing_agent_single_turn", lambda *_args, **kwargs: calls.append(kwargs) or {"status": "completed", "summary": "结论：已完成。", "outcome": "done"})

    with pytest.raises(ConversationSeedInvariantError) as exc_info:
        worker._run_session_continuation_loop(
            object(),
            context={},
            session_id="session-empty-seed",
            turn_control=SimpleNamespace(turn_id="turn-current", snapshot=lambda: {}),
            initial_prompt="initial request",
            history_messages=[],
        )
    assert exc_info.value.error_type == "ledger_history_projection_mismatch"
    assert calls == []


def test_source_stage_required_tools_narrow_each_model_turn(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_publish_session_detail_snapshot", lambda _session_id: None)
    captured: list[dict[str, object]] = []

    def fake_run_existing_agent_single_turn(_agent, **kwargs):
        captured.append(dict(kwargs))
        return {
            "status": "completed",
            "summary": "已按正式写回完成。",
            "raw_output": "已按正式写回完成。",
            "outcome": "done",
            "tool_call_count": 2,
            "tool_trace": [
                {"name": "source_collection_context_tool", "status": "done"},
                {"name": "source_collection_stage_writeback_tool", "status": "done"},
            ],
        }

    monkeypatch.setattr(
        session_service,
        "run_existing_agent_single_turn",
        fake_run_existing_agent_single_turn,
    )
    required = [
        "source_collection_context_tool",
        "source_collection_stage_writeback_tool",
    ]

    result = worker._run_session_continuation_loop(
        object(),
        context={},
        session_id="session-stage-tools",
        initial_prompt="执行资料入库",
        history_messages=[],
        require_tool_progress=True,
        required_tool_names=required,
        allowed_tool_names=required,
    )

    assert result["status"] == "completed"
    assert len(captured) == 1
    assert captured[0]["allowed_tool_names"] == required


def test_source_stage_tool_allowlist_preserves_only_stage_needed_capabilities() -> None:
    def context(stage_id: str) -> dict[str, object]:
        return {
            "message_metadata": {
                "stageId": stage_id,
                "writebackContract": {
                    "toolName": "source_collection_stage_writeback_tool",
                    "taskChecklist": [
                        {"requiredTool": "source_collection_context_tool"},
                    ],
                },
            }
        }

    required = [
        "source_collection_context_tool",
        "source_collection_stage_writeback_tool",
    ]

    assert session_service._source_collection_stage_task_allowed_tool_names(
        context("ingestion")
    ) == required
    assert session_service._source_collection_stage_task_allowed_tool_names(
        context("relations")
    ) == required
    assert session_service._source_collection_stage_task_allowed_tool_names(
        context("extraction")
    ) == [*required, "web_fetch_tool"]
    assert session_service._source_collection_stage_task_allowed_tool_names(
        context("finding")
    ) == []


def test_continuation_loop_unaffected_below_token_budget(tmp_path, monkeypatch) -> None:
    """Usage below the default line must not alter the loop's normal flow."""

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_publish_session_detail_snapshot", lambda _session_id: None)
    calls: list[int] = []

    def fake_run_existing_agent_single_turn(agent, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            return {
                "status": "completed",
                "summary": "仍在推进，尚未收口。",
                "raw_output": "仍在推进，尚未收口。",
                "outcome": "progress",
                "tool_call_count": 1,
                "tool_trace": [{"name": "task_update_tool", "status": "done", "summary": "progress"}],
                "llm_usage": {"input_tokens": 30, "output_tokens": 20},
            }
        return {
            "status": "completed",
            "summary": "结论：任务已完成。",
            "raw_output": "结论：任务已完成。",
            "outcome": "done",
            "tool_call_count": 0,
            "tool_trace": [],
            "llm_usage": {"input_tokens": 40, "output_tokens": 10},
        }

    monkeypatch.setattr(session_service, "run_existing_agent_single_turn", fake_run_existing_agent_single_turn)

    turn_control = session_service._create_session_turn_control("session-token-under")
    try:
        # No budgetRequest metadata in the context: the conservative default
        # line must apply and stay far above this loop's small usage.
        result = worker._run_session_continuation_loop(
            object(),
            context={},
            session_id="session-token-under",
            turn_control=turn_control,
            initial_prompt="开始任务",
            history_messages=[],
            allow_internal_auto_continue=True,
            max_internal_auto_continue_turns=5,
        )
    finally:
        session_service._clear_session_turn_control("session-token-under", turn_id=turn_control.turn_id)

    assert len(calls) == 2
    assert isinstance(result, dict)
    assert result["status"] == "completed"
    assert result["metadata"].get("continuation_pause_reason") is None
    assert result["metadata"].get("continuation_limit_reached") is None


def _run_scripted_continuation_results(
    tmp_path,
    monkeypatch,
    results: list[dict],
    *,
    no_progress_limit: int,
):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(
        session_service,
        "_publish_session_detail_snapshot",
        lambda _session_id: None,
    )
    monkeypatch.setattr(
        worker,
        "_session_turn_token_budget_line",
        lambda _context: (10_000_000, "session_default"),
    )
    calls: list[int] = []

    def fake_run_existing_agent_single_turn(_agent, **_kwargs):
        calls.append(1)
        return dict(results[len(calls) - 1])

    monkeypatch.setattr(
        session_service,
        "run_existing_agent_single_turn",
        fake_run_existing_agent_single_turn,
    )
    turn_control = session_service._create_session_turn_control(
        "session-no-progress-guard"
    )
    try:
        result = worker._run_session_continuation_loop(
            object(),
            context={},
            session_id="session-no-progress-guard",
            turn_control=turn_control,
            initial_prompt="继续推进正式任务",
            history_messages=[],
            allow_internal_auto_continue=True,
            max_internal_auto_continue_turns=no_progress_limit,
        )
    finally:
        session_service._clear_session_turn_control(
            "session-no-progress-guard",
            turn_id=turn_control.turn_id,
        )
    return calls, result


def test_continuation_no_progress_limit_resets_after_new_successful_tool(
    tmp_path,
    monkeypatch,
) -> None:
    def progressing(tool_call: dict) -> dict:
        return {
            "status": "completed",
            "summary": "仍在推进。",
            "raw_output": "仍在推进。",
            "outcome": "progress",
            "tool_call_count": 1,
            "tool_trace": [tool_call],
        }

    calls, result = _run_scripted_continuation_results(
        tmp_path,
        monkeypatch,
        [
            progressing(
                {
                    "name": "source_writeback_tool",
                    "status": "done",
                    "args": {"result_json": {"batch": 1}},
                    "result": {"recorded": 1},
                }
            ),
            progressing(
                {
                    "name": "source_writeback_tool",
                    "status": "failed",
                    "args": {"payload_json": {"batch": 2}},
                    "errorCode": "unexpected_argument",
                    "error": "unexpected argument: payload_json",
                }
            ),
            progressing(
                {
                    "name": "source_writeback_tool",
                    "status": "done",
                    "args": {"result_json": {"batch": 2}},
                    "result": {"recorded": 2},
                }
            ),
            {
                "status": "completed",
                "summary": "结论：任务已完成。",
                "raw_output": "结论：任务已完成。",
                "outcome": "done",
                "tool_call_count": 0,
                "tool_trace": [],
            },
        ],
        no_progress_limit=2,
    )

    assert len(calls) == 4
    assert result["status"] == "completed"
    assert result["metadata"]["continuation_turn_count"] == 4
    assert "continuation_limit_reached" not in result["metadata"]


def test_continuation_pauses_with_stuck_reason_on_identical_repeated_tool_error(
    tmp_path,
    monkeypatch,
) -> None:
    repeated_error = {
        "status": "completed",
        "summary": "参数错误，准备重试。",
        "raw_output": "参数错误，准备重试。",
        "outcome": "progress",
        "tool_call_count": 1,
        "tool_trace": [
            {
                "name": "source_writeback_tool",
                "status": "failed",
                "args": {"payload_json": {"batch": 2}},
                "errorCode": "unexpected_argument",
                "error": "unexpected argument: payload_json",
            }
        ],
    }
    calls, result = _run_scripted_continuation_results(
        tmp_path,
        monkeypatch,
        [repeated_error, repeated_error, repeated_error],
        no_progress_limit=3,
    )

    # The turn-scoped stuck analyzer now preempts the generic no-progress
    # fuse with a more precise pause reason at the same round count.
    assert len(calls) == 3
    assert result["status"] == "paused_limit"
    assert result["metadata"]["continuation_pause_reason"] == "stuck_loop_detected"
    assert result["metadata"]["turn_stuck_pattern"] == "repeated_action_error"
    assert result["metadata"]["continuation_limit_reached"] is True
    assert "检测到重复动作" in result["summary"]
    assert "source_writeback_tool" in result["summary"]


def test_continuation_pauses_only_after_consecutive_varied_failures_hit_runaway_limit(
    tmp_path,
    monkeypatch,
) -> None:
    def varying_failure(batch: int) -> dict:
        return {
            "status": "completed",
            "summary": f"参数错误，准备重试（{batch}）。",
            "raw_output": f"参数错误，准备重试（{batch}）。",
            "outcome": "progress",
            "tool_call_count": 1,
            "tool_trace": [
                {
                    "name": "source_writeback_tool",
                    "status": "failed",
                    "args": {"payload_json": {"batch": batch}},
                    "errorCode": f"unexpected_argument_{batch}",
                    "error": f"unexpected argument: payload_json batch={batch}",
                }
            ],
        }

    # Distinct actions and distinct error texts per round: no stuck pattern
    # fires, so the generic runaway no-progress fuse stays the owner.
    calls, result = _run_scripted_continuation_results(
        tmp_path,
        monkeypatch,
        [varying_failure(2), varying_failure(3), varying_failure(4)],
        no_progress_limit=3,
    )

    assert len(calls) == 3
    assert result["status"] == "paused_limit"
    assert result["metadata"]["continuation_pause_reason"] == "runaway_no_progress"
    assert result["metadata"]["continuation_no_progress_count"] == 3
    assert result["metadata"]["continuation_progress_advanced"] is False


_UNIFIED_HISTORY = [
    {"role": "user", "content": "任务背景：搜集量子纠错方向的近期文献"},
    {"role": "assistant", "content": "已记录任务背景，等待执行。"},
]


class _TerminalLifecycleWipeAgent:
    """Mimic the real chat agent protocol, including the terminal wipe.

    A real chat agent that ends an iteration through its terminal lifecycle
    (``turn_complete`` carryover) clears ``_active_turn_messages`` before the
    session worker dispatches the next internal continuation iteration.
    """

    def __init__(self, *, wipe_after_first_run: bool = True) -> None:
        self.wipe_after_first_run = wipe_after_first_run
        self.seed_calls: list[list[dict]] = []
        self.fingerprints: list[str] = []
        self.static_seeds: list[str] = []
        self.volatile_seeds: list[str] = []
        self.context_present_at_run: list[bool] = []
        self.run_calls = 0
        self._active_messages: list[dict] = []
        self._wiped = False

    def set_turn_identity(self, turn_identity: str) -> None:
        return None

    def seed_chat_history(self, messages) -> None:
        self.seed_calls.append(list(messages or []))
        self._active_messages = list(messages or [])
        self._wiped = False

    def seed_chat_history_ledger_fingerprint(self, fingerprint: str) -> None:
        self.fingerprints.append(str(fingerprint or ""))

    def seed_static_runtime_context(self, block: str) -> None:
        self.static_seeds.append(str(block or ""))

    def seed_volatile_runtime_context(self, block: str) -> None:
        self.volatile_seeds.append(str(block or ""))

    def export_turn_carryover(self) -> dict:
        if self._wiped:
            return {
                "messages": [],
                "goal": "",
                "turnIdentity": "turn-wiped",
                "terminal": True,
            }
        if not self._active_messages:
            return {}
        return {
            "messages": list(self._active_messages),
            "goal": "任务背景",
            "turnIdentity": "turn-live",
            "terminal": False,
        }

    def run_single_turn(self, initial_prompt=None, **_kwargs):
        self.run_calls += 1
        self.context_present_at_run.append(bool(self._active_messages))
        if self.run_calls == 1:
            if self.wipe_after_first_run:
                # Terminal lifecycle: the conversation context is dropped.
                self._wiped = True
                self._active_messages = []
            return {
                "status": "completed",
                "summary": "仍在推进，尚未收口。",
                "raw_output": "仍在推进，尚未收口。",
                "outcome": "progress",
                "tool_call_count": 1,
                "tool_trace": [{"name": "task_update_tool", "status": "done", "summary": "progress"}],
            }
        return {
            "status": "completed",
            "summary": "结论：任务已完成。",
            "raw_output": "结论：任务已完成。",
            "outcome": "done",
            "tool_call_count": 0,
            "tool_trace": [],
        }


def _run_two_iteration_continuation_loop(agent, tmp_path, monkeypatch, **loop_kwargs):
    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_publish_session_detail_snapshot", lambda _session_id: None)
    monkeypatch.setattr(
        worker, "_session_turn_token_budget_line", lambda _context: (10_000_000, "session_default")
    )
    turn_control = session_service._create_session_turn_control("session-terminal-carryover")
    try:
        return worker._run_session_continuation_loop(
            agent,
            context={},
            session_id="session-terminal-carryover",
            turn_control=turn_control,
            initial_prompt="开始资料搜集阶段任务",
            history_messages=list(_UNIFIED_HISTORY),
            allow_internal_auto_continue=True,
            max_internal_auto_continue_turns=3,
            **loop_kwargs,
        )
    finally:
        session_service._clear_session_turn_control(
            "session-terminal-carryover", turn_id=turn_control.turn_id
        )


def test_continuation_loop_reseeds_unified_history_after_terminal_context_wipe(
    tmp_path, monkeypatch
) -> None:
    """A follow-up carryover after a terminal context wipe must not go out bare.

    The real chat agent clears its in-memory conversation when an iteration
    ends through the terminal lifecycle. The next internal continuation
    iteration must then be re-seeded through the same unified ledger assembly
    (history + provenance stamp) instead of dispatching an isolated prompt.
    """

    agent = _TerminalLifecycleWipeAgent(wipe_after_first_run=True)
    result = _run_two_iteration_continuation_loop(agent, tmp_path, monkeypatch)

    assert agent.run_calls == 2
    assert agent.context_present_at_run == [True, True]
    assert len(agent.seed_calls) == 2
    assert agent.seed_calls[0] == _UNIFIED_HISTORY
    assert agent.seed_calls[1] == _UNIFIED_HISTORY
    assert len(agent.fingerprints) == 2
    assert agent.fingerprints[0]
    assert agent.fingerprints[0] == agent.fingerprints[1]
    assert isinstance(result, dict)
    assert result["status"] == "completed"


def test_continuation_loop_keeps_in_memory_context_without_reseed(tmp_path, monkeypatch) -> None:
    """When the agent still holds same-turn context, the loop must not re-seed.

    Re-seeding a live in-memory continuation would replace it with the pre-turn
    ledger view and drop the in-flight run, so the loop must keep passing no
    chat history while the agent context stays present.
    """

    agent = _TerminalLifecycleWipeAgent(wipe_after_first_run=False)
    result = _run_two_iteration_continuation_loop(agent, tmp_path, monkeypatch)

    assert agent.run_calls == 2
    assert agent.context_present_at_run == [True, True]
    assert len(agent.seed_calls) == 1
    assert len(agent.fingerprints) == 1
    assert isinstance(result, dict)
    assert result["status"] == "completed"


def test_continuation_loop_reseeds_runtime_context_blocks_with_history(tmp_path, monkeypatch) -> None:
    """The re-seed must restore the host runtime context lost with the wipe."""

    agent = _TerminalLifecycleWipeAgent(wipe_after_first_run=True)
    _run_two_iteration_continuation_loop(
        agent,
        tmp_path,
        monkeypatch,
        static_runtime_context_block="## 静态运行上下文",
        volatile_runtime_context_block="## 本轮易变上下文",
    )

    assert agent.static_seeds == ["## 静态运行上下文"]
    assert agent.volatile_seeds == ["## 本轮易变上下文"]


def _pin_route_contract_task() -> dict:
    """A research project task whose run froze an explicit model route."""

    return {
        "taskId": "task-pin",
        "sessionId": "session-1",
        "researchProjectId": "project-1",
        "turn": {"turnId": "turn-1"},
        "modelInvocationReceiptBinding": {
            "questionStage": "generation",
            "questionId": "SCI-096",
            "questionRunId": "run-1",
            "workflowRunId": "run-1",
            "workflowId": "challenge-cup-research",
            "workflowVersionId": "v3.0",
            "formalNodeId": "hypothesis_design",
            "formalNodeRunId": "node-run-1",
            "formalNodeAttempt": 1,
            "taskId": "task-pin",
            "sessionId": "session-1",
            "turnId": "turn-1",
            "modelPolicySha256": "a" * 64,
            "outcomeKinds": ["candidate"],
        },
        "challengeTaskContract": {
            "questionId": "SCI-096",
            "workflowRunId": "run-1",
            "workflowId": "challenge-cup-research",
            "workflowVersionId": "v3.0",
            "workflowNodeId": "hypothesis_design",
            "nodeRunId": "node-run-1",
            "nodeAttempt": 1,
            "modelPolicySha256": "a" * 64,
            "effectiveRoute": {
                "modelRef": "dashscope_main/qwen3.6-plus",
                "providerId": "dashscope_main",
                "modelId": "qwen3.6-plus",
            },
        },
    }


def _resolved_llm_stub(model_ref: str):
    from core.llm.agent_runtime import ResolvedAgentLlm

    provider_id, _, model = str(model_ref).partition("/")
    return ResolvedAgentLlm(
        agent_id="agent-1",
        slot="dialogue",
        requested_slot="dialogue",
        model_id=str(model_ref),
        requested_model_ref=str(model_ref),
        model_ref=str(model_ref),
        provider_id=provider_id,
        model=model or str(model_ref),
        source="agent_llm_bindings",
    )


_PIN_CONTEXT = {
    "message_metadata": {
        "teamId": "team-1",
        "researchProjectId": "project-1",
        "taskId": "task-pin",
    }
}


def _patch_pin_collaborators(monkeypatch, *, resolve, task=None):
    monkeypatch.setattr(
        "core.web.services.team_workflow.research_project_agent_tasks._read_research_project_agent_task_record",
        lambda *_args, **_kwargs: task if task is not None else _pin_route_contract_task(),
    )
    lifecycle = []
    monkeypatch.setattr(
        session_service,
        "_record_session_turn_lifecycle_event",
        lambda _sid, phase, **kwargs: lifecycle.append((phase, kwargs)),
    )
    resolve_calls = []

    def _resolve(agent_instance, llm_slot, *, reasoning_effort=None):
        resolve_calls.append(
            (dict(agent_instance or {}), str(llm_slot), reasoning_effort)
        )
        return resolve(agent_instance, llm_slot, reasoning_effort=reasoning_effort)

    monkeypatch.setattr(session_service, "_resolve_session_agent_llm", _resolve)
    return lifecycle, resolve_calls


_PIN_AGENT = {
    "agentId": "agent-1",
    "llmBindings": {"dialogue": {"modelId": "autodl/GLM-5.3-flash"}},
}


def test_formal_turn_llm_pins_to_frozen_challenge_route(monkeypatch) -> None:
    """A formal turn with a frozen expectedModelRoute resolves its LLM to the
    route's modelRef instead of the Agent dialogue binding."""
    lifecycle, resolve_calls = _patch_pin_collaborators(
        monkeypatch,
        resolve=lambda _agent, _slot, *, reasoning_effort=None: _resolved_llm_stub(
            (_agent or {}).get("llmBindings", {}).get(_slot, {}).get("modelId", "")
        ),
    )

    pinned = worker._pin_resolved_agent_llm_to_challenge_route(
        _resolved_llm_stub("autodl/GLM-5.3-flash"),
        _PIN_CONTEXT,
        agent_instance=_PIN_AGENT,
        session_id="session-1",
        turn_id="turn-1",
        llm_slot="dialogue",
    )

    assert pinned.model_ref == "dashscope_main/qwen3.6-plus"
    assert pinned.model_id == "dashscope_main/qwen3.6-plus"
    assert pinned.source == "challenge_frozen_route"
    # Exactly one re-resolution happens, on a copy pinned to the frozen
    # modelRef; the caller's agent dict is never mutated.
    assert len(resolve_calls) == 1
    assert resolve_calls[0][0]["llmBindings"]["dialogue"]["modelId"] == (
        "dashscope_main/qwen3.6-plus"
    )
    assert _PIN_AGENT["llmBindings"]["dialogue"]["modelId"] == "autodl/GLM-5.3-flash"
    assert any(phase == "challenge_model_route_pinned" for phase, _ in lifecycle)


def test_formal_turn_pin_noop_when_route_already_matches(monkeypatch) -> None:
    """When the Agent binding already resolves to the frozen route the original
    resolution is returned untouched."""
    route_task = _pin_route_contract_task()
    route_task["challengeTaskContract"]["effectiveRoute"] = {
        "modelRef": "autodl/GLM-5.3-flash",
        "providerId": "autodl",
        "modelId": "GLM-5.3-flash",
    }
    lifecycle, resolve_calls = _patch_pin_collaborators(
        monkeypatch,
        resolve=lambda _agent, _slot, *, reasoning_effort=None: _resolved_llm_stub(
            (_agent or {}).get("llmBindings", {}).get(_slot, {}).get("modelId", "")
        ),
        task=route_task,
    )

    resolved = _resolved_llm_stub("autodl/GLM-5.3-flash")
    result = worker._pin_resolved_agent_llm_to_challenge_route(
        resolved,
        _PIN_CONTEXT,
        agent_instance=_PIN_AGENT,
        session_id="session-1",
        turn_id="turn-1",
        llm_slot="dialogue",
    )

    assert result is resolved
    assert resolve_calls == []
    assert lifecycle == []


def test_ordinary_session_llm_resolution_never_pinned(monkeypatch) -> None:
    """No frozen route (ordinary chat) keeps the resolution and logs nothing."""
    lifecycle, resolve_calls = _patch_pin_collaborators(
        monkeypatch,
        resolve=lambda _agent, _slot, *, reasoning_effort=None: _resolved_llm_stub(
            "autodl/GLM-5.3-flash"
        ),
    )

    resolved = _resolved_llm_stub("autodl/GLM-5.3-flash")
    result = worker._pin_resolved_agent_llm_to_challenge_route(
        resolved,
        {},
        agent_instance=_PIN_AGENT,
        session_id="session-1",
        turn_id="turn-1",
        llm_slot="dialogue",
    )

    assert result is resolved
    assert resolve_calls == []
    assert lifecycle == []


def test_formal_turn_pin_falls_back_when_frozen_model_unresolvable(
    monkeypatch,
) -> None:
    """A frozen model missing from the local library keeps the existing
    resolution (the receipt gate owns the mismatch) and records a warning."""

    def _resolve(_agent, _slot, *, reasoning_effort=None):
        binding = (_agent or {}).get("llmBindings", {}).get(_slot, {}).get("modelId", "")
        if binding == "dashscope_main/qwen3.6-plus":
            raise session_service.SessionValidationError(
                "Agent dialogue model not found in model library: dashscope_main/qwen3.6-plus"
            )
        return _resolved_llm_stub("autodl/GLM-5.3-flash")

    lifecycle, _resolve_calls = _patch_pin_collaborators(monkeypatch, resolve=_resolve)

    resolved = _resolved_llm_stub("autodl/GLM-5.3-flash")
    result = worker._pin_resolved_agent_llm_to_challenge_route(
        resolved,
        _PIN_CONTEXT,
        agent_instance=_PIN_AGENT,
        session_id="session-1",
        turn_id="turn-1",
        llm_slot="dialogue",
    )

    assert result is resolved
    warnings = [
        kwargs
        for phase, kwargs in lifecycle
        if phase == "challenge_model_route_pin_failed"
    ]
    assert len(warnings) == 1
    assert warnings[0]["fields"]["expectedModelRef"] == "dashscope_main/qwen3.6-plus"


def test_per_turn_model_selection_pins_dialogue_llm_for_one_turn(monkeypatch) -> None:
    """A user per-turn override rebinds only this turn's slot resolution."""

    def _resolve_by_binding(agent, slot, *, reasoning_effort=None):
        binding = (agent or {}).get("llmBindings", {}).get(slot, {}).get("modelId", "")
        return _resolved_llm_stub(binding or "autodl/GLM-5.3-flash")

    lifecycle, resolve_calls = _patch_pin_collaborators(
        monkeypatch,
        resolve=_resolve_by_binding,
    )

    resolved = _resolved_llm_stub("autodl/GLM-5.3-flash")
    result = worker._apply_per_turn_model_selection(
        resolved,
        {"modelId": "dashscope_main/qwen3.6-plus", "providerId": "dashscope_main"},
        {},
        agent_instance=_PIN_AGENT,
        session_id="session-1",
        turn_id="turn-1",
        llm_slot="dialogue",
        reasoning_effort="high",
    )

    assert result is not resolved
    assert result.model_ref == "dashscope_main/qwen3.6-plus"
    assert len(resolve_calls) == 1
    pinned_agent, pinned_slot, pinned_effort = resolve_calls[0]
    assert pinned_agent["llmBindings"]["dialogue"] == {"modelId": "dashscope_main/qwen3.6-plus"}
    assert pinned_slot == "dialogue"
    assert pinned_effort == "high"
    applied = [kwargs for phase, kwargs in lifecycle if phase == "per_turn_model_override_applied"]
    assert len(applied) == 1
    assert applied[0]["fields"]["requestedModelRef"] == "dashscope_main/qwen3.6-plus"
    # The Agent binding passed to the resolver is a throwaway copy: the
    # session default must stay untouched.
    assert _PIN_AGENT["llmBindings"]["dialogue"] == {"modelId": "autodl/GLM-5.3-flash"}


def test_per_turn_model_selection_noop_when_model_already_resolved(monkeypatch) -> None:
    lifecycle, resolve_calls = _patch_pin_collaborators(
        monkeypatch,
        resolve=lambda _agent, _slot, *, reasoning_effort=None: pytest.fail(
            "same-model override must not re-resolve"
        ),
    )

    resolved = _resolved_llm_stub("dashscope_main/qwen3.6-plus")
    result = worker._apply_per_turn_model_selection(
        resolved,
        {"modelId": "dashscope_main/qwen3.6-plus"},
        {},
        agent_instance=_PIN_AGENT,
        session_id="session-1",
        turn_id="turn-1",
        llm_slot="dialogue",
    )

    assert result is resolved
    assert resolve_calls == []
    noop = [kwargs for phase, kwargs in lifecycle if phase == "per_turn_model_override_noop"]
    assert len(noop) == 1
    assert noop[0]["outcome"] == "skipped"
    assert noop[0]["fields"]["reason"] == "already_resolved_to_requested_model"
    assert noop[0]["fields"]["requestedModelRef"] == "dashscope_main/qwen3.6-plus"
    assert noop[0]["fields"]["agentModelRef"] == "dashscope_main/qwen3.6-plus"
    assert noop[0]["fields"]["llmSlot"] == "dialogue"
    assert [phase for phase, _kwargs in lifecycle] == ["per_turn_model_override_noop"]


def test_per_turn_model_selection_yields_to_challenge_frozen_route(monkeypatch) -> None:
    """A formal research turn keeps its frozen route; the override is skipped."""

    lifecycle, resolve_calls = _patch_pin_collaborators(
        monkeypatch,
        resolve=lambda _agent, _slot, *, reasoning_effort=None: pytest.fail(
            "challenge route must outrank the user override"
        ),
    )

    resolved = _resolved_llm_stub("autodl/GLM-5.3-flash")
    result = worker._apply_per_turn_model_selection(
        resolved,
        {"modelId": "dashscope_main/qwen3.6-plus"},
        _PIN_CONTEXT,
        agent_instance=_PIN_AGENT,
        session_id="session-1",
        turn_id="turn-1",
        llm_slot="dialogue",
    )

    assert result is resolved
    assert resolve_calls == []
    skipped = [kwargs for phase, kwargs in lifecycle if phase == "per_turn_model_override_skipped"]
    assert len(skipped) == 1
    assert skipped[0]["fields"]["reason"] == "challenge_frozen_route_wins"


def test_continuation_loop_stop_at_agent_return_carries_usage(tmp_path, monkeypatch) -> None:
    """A cooperative stop must land the completed invocation's usage fact."""

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_publish_session_detail_snapshot", lambda _session_id: None)

    def fake_run_existing_agent_single_turn(_agent, **_kwargs):
        return {
            "status": "completed",
            "summary": "还在推进中",
            "raw_output": "还在推进中",
            "outcome": "progress",
            "tool_call_count": 1,
            "tool_trace": [{"name": "task_update_tool", "status": "done", "summary": "progress"}],
            "llm_usage": {"source": "provider_usage", "input_tokens": 80, "output_tokens": 40},
        }

    monkeypatch.setattr(
        session_service,
        "run_existing_agent_single_turn",
        fake_run_existing_agent_single_turn,
    )

    turn_control = session_service._create_session_turn_control("session-stop-usage")

    real_run = session_service.run_existing_agent_single_turn

    def stop_after_first_turn(agent, **kwargs):
        result = real_run(agent, **kwargs)
        turn_control.request_stop("user_requested")
        return result

    monkeypatch.setattr(session_service, "run_existing_agent_single_turn", stop_after_first_turn)

    try:
        result = worker._run_session_continuation_loop(
            object(),
            context={},
            session_id="session-stop-usage",
            turn_control=turn_control,
            initial_prompt="开始长任务",
            history_messages=[],
        )
    finally:
        session_service._clear_session_turn_control(
            "session-stop-usage",
            turn_id=turn_control.turn_id,
        )

    assert result["status"] == "stopped"
    assert result["llm_usage"]["input_tokens"] == 80
    assert result["llm_usage"]["output_tokens"] == 40
    from core.web.services.session import control

    stages = control._session_stop_stages_for_projection("session-stop-usage", turn_control.turn_id)
    assert any(row["stage"] == "stop_observed" and row.get("checkpoint") == "agent_return" for row in stages)
    control._clear_session_stop_stages("session-stop-usage", turn_control.turn_id)


def test_continuation_loop_preflight_stop_keeps_last_observed_usage(tmp_path, monkeypatch) -> None:
    """Preflight stop after a finished iteration carries that iteration's usage."""

    monkeypatch.setattr(session_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(session_service, "_publish_session_detail_snapshot", lambda _session_id: None)

    turn_control = session_service._create_session_turn_control("session-preflight-stop")

    def fake_run_existing_agent_single_turn(_agent, **_kwargs):
        turn_control.request_stop("user_requested")
        return {
            "status": "completed",
            "summary": "仍在推进",
            "raw_output": "仍在推进",
            "outcome": "progress",
            "tool_call_count": 1,
            "tool_trace": [{"name": "task_update_tool", "status": "done", "summary": "progress"}],
            "llm_usage": {"source": "provider_usage", "input_tokens": 10, "output_tokens": 5},
        }

    monkeypatch.setattr(
        session_service,
        "run_existing_agent_single_turn",
        fake_run_existing_agent_single_turn,
    )

    try:
        result = worker._run_session_continuation_loop(
            object(),
            context={},
            session_id="session-preflight-stop",
            turn_control=turn_control,
            initial_prompt="开始长任务",
            history_messages=[],
            allow_internal_auto_continue=True,
            max_internal_auto_continue_turns=5,
        )
    finally:
        session_service._clear_session_turn_control(
            "session-preflight-stop",
            turn_id=turn_control.turn_id,
        )

    assert result["status"] == "stopped"
    assert result["llm_usage"]["input_tokens"] == 10


def _continuity_reply(text, **fields):
    return {"status": "completed", "summary": text, "raw_output": text, **fields}


@pytest.mark.parametrize("text", [
    "我已定位到出错的函数，接下来会修改实现并运行回归测试。",
    "I found the cause. I'll patch the code and run tests next.",
])
def test_continuity_unfinished_commitment_is_resumable(tmp_path, monkeypatch, text):
    first = _continuity_reply(text, tool_call_count=1, read_files=["main.py"])
    assert session_service._chat_turn_result_status("completed", first, stop_requested=False) == "needs_continue"
    calls, result = _run_scripted_continuation_results(
        tmp_path, monkeypatch, [first, _continuity_reply("已修复并通过测试。", outcome="done")],
        no_progress_limit=3,
    )
    assert len(calls) == 2 and result["outcome"] == "done"


@pytest.mark.parametrize("fields", [
    {"summary": "建议下一步运行回归测试。"},
    {"summary": "如果你同意，我会继续修改。", "needs_user_input": True},
    {"summary": "接下来会修改实现。", "outcome": "blocked"},
    {"summary": "已完成修改。", "outcome": "needs_input", "verification_status": "failed"},
    {"summary": "只修改了文档。", "changed_files": ["README.md"]},
    {"summary": "代码未改动，测试失败。", "verification_status": "failed"},
])
def test_continuity_keeps_normal_terminal_replies(tmp_path, monkeypatch, fields):
    result = {"status": "completed", "tool_call_count": 1, **fields}
    calls, _ = _run_scripted_continuation_results(tmp_path, monkeypatch, [result], no_progress_limit=3)
    assert len(calls) == 1


@pytest.mark.parametrize("verification", ["failed", ""])
def test_continuity_unverified_changes_need_evidence_across_rounds(tmp_path, monkeypatch, verification):
    first = _continuity_reply("已完成修复。", changed_files=["main.py"], verification_status=verification)
    claims = _continuity_reply("任务已完成。", outcome="done", verification_status="passed")
    verified = _continuity_reply("测试通过。", verification_status="passed", outcome="done",
                                 tool_trace=[{"name": "run_test_for_tool", "result": "2 passed"}])
    calls, result = _run_scripted_continuation_results(
        tmp_path, monkeypatch, [first, claims, verified], no_progress_limit=3,
    )
    assert len(calls) == 3 and result["verification_status"] == "passed"


def test_continuity_pending_tick_does_not_reset_progress(tmp_path, monkeypatch):
    rows = [_continuity_reply("正在等待。", outcome="progress", tool_trace=[{
        "name": "read_file_tool", "args": {"path": "build.log"}, "status": "done",
        "result": f"pending tick {i}",
    }]) for i in range(8)]
    calls, result = _run_scripted_continuation_results(
        tmp_path, monkeypatch, rows + [_continuity_reply("已结束。", outcome="done")], no_progress_limit=3,
    )
    assert len(calls) == 4 and result["status"] == "paused_limit"


@pytest.mark.parametrize("message,source,expected", [
    ("自主执行：修复登录并验证", "raw", True),
    ("自主执行：修复登录并验证", "agent_inbox", False),
    ("帮我分析‘自主执行：修复登录’", "raw", False),
    ("自主执行：", "raw", False),
    ("查看项目", "raw", False),
])
def test_continuity_user_opt_in_is_local_to_direct_request(message, source, expected):
    ctx = {"raw_user_message": message, "raw_user_message_source": source,
           "user_message_source": "raw_meaningful"}
    assert worker._session_context_allows_internal_auto_continue(ctx) is expected
    ctx["allow_internal_auto_continue"] = False
    assert not worker._session_context_allows_internal_auto_continue(ctx)


def test_continuity_stale_pass_before_write_does_not_clear_check(tmp_path, monkeypatch):
    first = _continuity_reply("已修改。", outcome="done", verification_status="passed", tool_trace=[
        {"name": "run_test_for_tool", "result": "2 passed"},
        {"name": "write_file_tool", "args": {"path": "login.py"}, "status": "done"},
    ])
    blocked = _continuity_reply("缺少设备。", outcome="needs_input", required_user_input="请连接设备")
    calls, result = _run_scripted_continuation_results(
        tmp_path, monkeypatch, [first, blocked], no_progress_limit=3,
    )
    assert len(calls) == 2 and result["outcome"] == "needs_input"


def test_continuity_no_evidence_pauses_without_claiming_success(tmp_path, monkeypatch):
    claims = _continuity_reply("已完成修复。", outcome="done", changed_files=["main.py"])
    calls, result = _run_scripted_continuation_results(
        tmp_path, monkeypatch, [claims] * 4, no_progress_limit=3,
    )
    assert len(calls) == 3 and result["status"] == "paused_limit"
    assert "尚未验证" in result["summary"] and "已完成修复" not in result["summary"]


def test_continuity_real_progress_survives_clock_normalization(tmp_path, monkeypatch):
    series = [_continuity_reply("正在推进。", outcome="progress", tool_trace=[{
        "name": "read_file_tool", "args": {"path": "build.log"}, "status": "done",
        "result": f"pending tick {i} jobs completed {i}",
    }]) for i in range(6)]
    calls, result = _run_scripted_continuation_results(
        tmp_path, monkeypatch, series + [_continuity_reply("验证已通过。", outcome="done")],
        no_progress_limit=3,
    )
    assert len(calls) == 7 and result["outcome"] == "done"
