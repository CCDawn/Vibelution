"""Session submit entrypoints (Chat message / guidance / edit-resubmit).

Claim scope: user-turn acceptance path only — validate input, open turn,
write initial journal markers, publish first snapshot, schedule worker.
Do not put turn worker loop, stream capture, or team workflow here.

Bodies late-bind ``session_service`` for private helpers so import cycles are
avoided and the public facade can re-export these symbols unchanged.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, nullcontext
from typing import Any

from core.chat.session_catalog import notify_session_catalog_dirty
from core.infrastructure.developer_sandbox import snapshot_formal_workspace_paths
from core.chat.turn_journal import (
    TERMINAL_EVENTS,
    TurnJournalPostTerminalWriteError,
    append_turn_events,
)

from . import conversation_references
from . import document_attachments
from . import journal_bridge
from . import queued_turns
from .admission_lock import (
    SessionAdmissionLock,
    mark_native_admission_rejected,
    session_active_work_run_owner_alive,
    session_foreign_work_run_block,
)
from .retry import validate_safe_retry, with_retry_receipt
from .continuation import (
    continuation_fingerprint_base,
    normalize_continuation_expected,
    validate_continuation,
)
from .limits import RECOVERY_TURN_MODE, RECOVERY_TURN_SCHEDULER_PRIORITY
from .turn_model_parameters import capture_model_parameters, pin_agent_model_parameters
from .accepted_prompt_config import (
    capture_accepted_prompt_config,
    load_accepted_prompt_config,
    recovered_prompt_config_reference,
)
from .admission import (
    DevelopmentSubmissionAdmissionConfigurationError,
    get_development_submission_admission_runtime,
)


def _service():
    """Late-bound facade module (avoids import cycles at package import time)."""

    from core.web.services import session_service

    return session_service


def _normalize_trace_context_carrier(value: object) -> dict[str, str]:
    from core.logging.trace_context import TraceContext, get_current_trace_context

    context = TraceContext.from_carrier(value)
    if context is None:
        context = get_current_trace_context()
    return context.to_carrier() if context is not None else {}


def _challenge_deadline_scope_metadata(
    message_metadata: Mapping[str, Any] | None,
) -> Mapping[str, Any] | None:
    """Resolve workflow scope from top-level or server-owned stage metadata.

    Source-collection stage messages predate the generic workflow metadata and
    keep their formal node binding inside ``challengeTaskContract``. The
    nested object in a client-visible message is only a locator/cache; read the
    canonical stage task before allowing it to arm the Challenge deadline.
    """

    metadata = message_metadata if isinstance(message_metadata, Mapping) else {}
    if (
        str(metadata.get("workflowRunId") or "").strip()
        and str(metadata.get("nodeRunId") or "").strip()
    ):
        return metadata

    source_task_id = str(metadata.get("sourceCollectionStageTaskId") or "").strip()
    team_id = str(metadata.get("teamId") or "").strip()
    if not source_task_id or not team_id:
        return None
    try:
        from core.web.services.team_workflow.source_collection.stage_session import (
            _read_source_collection_stage_session_task_record,
        )

        task = _read_source_collection_stage_session_task_record(team_id, source_task_id)
    except (AttributeError, ImportError, OSError, RuntimeError, TypeError, ValueError):
        return None
    if not isinstance(task, Mapping):
        return None
    if str(task.get("taskId") or "").strip() != source_task_id:
        return None
    contract = task.get("challengeTaskContract")
    if not isinstance(contract, Mapping):
        return None
    if not (
        str(contract.get("workflowRunId") or "").strip()
        and str(contract.get("nodeRunId") or "").strip()
    ):
        return None
    return contract


def _challenge_deadline_at_ms_for_submit(message_metadata: Mapping[str, Any] | None) -> int | None:
    """Copy an active workflow deadline into the executor-bound context only."""

    scope_metadata = _challenge_deadline_scope_metadata(message_metadata)
    if scope_metadata is None:
        return None
    try:
        from core.web.services.team_workflow.research_runtime.challenge_turn_policy import (
            current_challenge_task_deadline_at_ms,
        )

        deadline_at_ms = current_challenge_task_deadline_at_ms()
    except (ImportError, AttributeError):
        return None
    if isinstance(deadline_at_ms, int) and not isinstance(deadline_at_ms, bool) and deadline_at_ms > 0:
        return deadline_at_ms
    return None


def _session_submit_admit_lock(session_id: str) -> SessionAdmissionLock:
    """Serialize admission across threads and backends for this project/session."""

    return SessionAdmissionLock(_service().PROJECT_ROOT, str(session_id or "").strip())


@contextmanager
def _release_acquired_lock(lock: SessionAdmissionLock) -> Iterator[SessionAdmissionLock]:
    try:
        yield lock
    finally:
        lock.release()


def _session_still_running_error(service: Any, lang: str) -> Any:
    return mark_native_admission_rejected(service.SessionBusyError(
        service.text_for(
            lang,
            zh="当前会话仍在运行，请等这一轮结束后再继续发送。",
            en="This session is still running. Wait for the current turn to finish before sending again.",
        )
    ))


class _SessionTurnQueued(Exception):
    """Internal signal: the turn was queued instead of started."""

    def __init__(self, payload: dict[str, Any]) -> None:
        super().__init__("queued")
        self.payload = dict(payload or {})


def _submission_fingerprint_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _submission_fingerprint_value(item)
            for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))
        }
    if isinstance(value, (list, tuple)):
        return [_submission_fingerprint_value(item) for item in value]
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    return str(value)


def _session_submission_fingerprint(
    *,
    content: str,
    attachment_ids: list[str] | None,
    references: list[dict[str, Any]] | None,
    mental_model_enabled: bool | None,
    runtime_status_enabled: bool | None,
    turn_mode: str,
    write_intent: bool | None,
    message_metadata: Mapping[str, Any] | None,
    message_source: str,
    turn_status_tail: Mapping[str, Any] | None,
    model_selection: Mapping[str, Any] | None,
) -> str:
    """Hash the semantic submit request without retaining its message payload."""

    fingerprint_base = _session_submission_fingerprint_base(
        attachment_ids=attachment_ids,
        references=references,
        mental_model_enabled=mental_model_enabled,
        runtime_status_enabled=runtime_status_enabled,
        turn_mode=turn_mode,
        write_intent=write_intent,
        message_metadata=message_metadata,
        message_source=message_source,
        turn_status_tail=turn_status_tail,
        model_selection=model_selection,
    )
    return _session_submission_fingerprint_from_base(content, fingerprint_base)


def _session_submission_fingerprint_base(
    *,
    attachment_ids: list[str] | None,
    references: list[dict[str, Any]] | None,
    mental_model_enabled: bool | None,
    runtime_status_enabled: bool | None,
    turn_mode: str,
    write_intent: bool | None,
    message_metadata: Mapping[str, Any] | None,
    message_source: str,
    turn_status_tail: Mapping[str, Any] | None,
    model_selection: Mapping[str, Any] | None,
) -> str:
    payload = _submission_fingerprint_value(
        {
            "attachmentIds": list(attachment_ids or []),
            "references": list(references or []),
            "mentalModelEnabled": mental_model_enabled,
            "runtimeStatusEnabled": runtime_status_enabled,
            "turnMode": str(turn_mode or ""),
            "writeIntent": write_intent,
            "messageMetadata": dict(message_metadata or {}) if isinstance(message_metadata, Mapping) else {},
            "messageSource": str(message_source or "raw"),
            "turnStatusTail": dict(turn_status_tail or {}) if isinstance(turn_status_tail, Mapping) else None,
            "modelSelection": dict(model_selection or {}) if isinstance(model_selection, Mapping) else None,
        }
    )
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _session_submission_fingerprint_from_base(content: str, fingerprint_base: str) -> str:
    encoded = json.dumps(
        {
            "content": str(content or ""),
            "base": str(fingerprint_base or ""),
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _raise_submission_identity_conflict(service: Any, lang: str) -> None:
    raise service.SessionValidationError(
        service.text_for(
            lang,
            zh="此提交标识已用于不同内容，请使用新的提交标识重试。",
            en="This submission id was already used for different content. Retry with a new submission id.",
        )
    )


def _validate_submission_event_fingerprint(
    service: Any,
    event: Any,
    *,
    expected_fingerprint: str,
    lang: str,
    content: str,
    attachment_ids: list[str] | None,
    references: list[dict[str, Any]] | None,
    mental_model_enabled: bool | None,
    runtime_status_enabled: bool | None,
    turn_mode: str,
    write_intent: bool | None,
    message_metadata: Mapping[str, Any] | None,
    message_source: str,
    model_selection: Mapping[str, Any] | None,
    turn_status_tail: Mapping[str, Any] | None,
    allow_legacy_replay: bool = True,
) -> None:
    payload = getattr(event, "payload", {})
    payload = payload if isinstance(payload, Mapping) else {}
    metadata = payload.get("metadata")
    metadata = metadata if isinstance(metadata, Mapping) else {}
    stored_fingerprint = str(metadata.get("clientSubmissionFingerprint") or "").strip()
    if stored_fingerprint:
        if stored_fingerprint != expected_fingerprint:
            _raise_submission_identity_conflict(service, lang)
        return

    # Older journals predate request fingerprints. Only replay a plainly
    # equivalent text-only request; other legacy payloads do not carry enough
    # facts to prove that a reused ID means the same submission.
    legacy_text_only_match = (
        allow_legacy_replay
        and str(payload.get("content") or "") == str(content or "")
        and not list(payload.get("attachments") or [])
        and not list(payload.get("references") or [])
        and not list(attachment_ids or [])
        and not list(references or [])
        and mental_model_enabled is None
        and runtime_status_enabled is None
        and not str(turn_mode or "")
        and write_intent is None
        and not (message_metadata or {})
        and str(payload.get("source") or "raw") == str(message_source or "raw")
        and not model_selection
        and not turn_status_tail
    )
    if not legacy_text_only_match:
        _raise_submission_identity_conflict(service, lang)


def _existing_submission_replay(
    service: Any,
    *,
    session_id: str,
    client_submission_id: str,
    submission_fingerprint: str,
    lang: str,
    content: str,
    attachment_ids: list[str] | None,
    references: list[dict[str, Any]] | None,
    mental_model_enabled: bool | None,
    runtime_status_enabled: bool | None,
    turn_mode: str,
    write_intent: bool | None,
    message_metadata: Mapping[str, Any] | None,
    message_source: str,
    model_selection: Mapping[str, Any] | None,
    turn_status_tail: Mapping[str, Any] | None,
    allow_legacy_replay: bool = True,
) -> dict[str, Any] | None:
    events = journal_bridge.load_session_conversation_events_by_correlation(
        session_id,
        event_type=service.EVENT_USER_MESSAGE,
        correlation_id=client_submission_id,
        project_root=service.PROJECT_ROOT,
    )
    if not events:
        return None
    event = events[-1]
    _validate_submission_event_fingerprint(
        service,
        event,
        expected_fingerprint=submission_fingerprint,
        lang=lang,
        content=content,
        attachment_ids=attachment_ids,
        references=references,
        mental_model_enabled=mental_model_enabled,
        runtime_status_enabled=runtime_status_enabled,
        turn_mode=turn_mode,
        write_intent=write_intent,
        message_metadata=message_metadata,
        message_source=message_source,
        model_selection=model_selection,
        turn_status_tail=turn_status_tail,
        allow_legacy_replay=allow_legacy_replay,
    )
    turn_id = str(getattr(event, "turn_id", "") or "").strip()
    if not turn_id:
        _raise_submission_identity_conflict(service, lang)
    all_events = journal_bridge.load_session_conversation_events_cached(
        session_id,
        project_root=service.PROJECT_ROOT,
    )
    terminal = next(
        (
            candidate
            for candidate in reversed(all_events)
            if str(getattr(candidate, "turn_id", "") or "").strip() == turn_id
            and str(getattr(candidate, "event_type", "") or "").strip() in TERMINAL_EVENTS
        ),
        None,
    )
    status = str(getattr(terminal, "status", "") or "").strip() if terminal is not None else "running"
    return _accepted_session_turn_payload(
        session_id,
        turn_id,
        status=status or ("completed" if terminal is not None else "running"),
        client_submission_id=client_submission_id,
    )


def _queued_submission_retry_state(
    service: Any, *, session_id: str, client_submission_id: str, expected_turn_id: str = "",
) -> str:
    """Probe native journal/admission authority before replacing a dispatch identity."""
    if not client_submission_id:
        return "unaccepted"
    turn_ids: set[str] = set()
    for event_type in (service.EVENT_USER_MESSAGE, service.EVENT_TURN_STARTED):
        events = journal_bridge.load_session_conversation_events_by_correlation(
            session_id, event_type=event_type, correlation_id=client_submission_id,
            project_root=service.PROJECT_ROOT,
        )
        for event in events:
            turn_id = str(getattr(event, "turn_id", "") or "").strip()
            if not turn_id:
                return "unknown"
            turn_ids.add(turn_id)
    runtime = get_development_submission_admission_runtime(service.PROJECT_ROOT)
    if runtime is not None:
        receipt = runtime.existing(session_id=session_id, client_submission_id=client_submission_id)
        if receipt is not None:
            turn_id = str(receipt.get("turnId") or "").strip()
            if not turn_id:
                return "unknown"
            turn_ids.add(turn_id)
    if not turn_ids:
        return "unaccepted"
    if expected_turn_id and turn_ids != {expected_turn_id}:
        return "unknown"
    events = journal_bridge.load_session_conversation_events_cached(
        session_id, project_root=service.PROJECT_ROOT,
    )
    for turn_id in turn_ids:
        terminal = next(
            (
                event for event in reversed(events)
                if str(getattr(event, "turn_id", "") or "").strip() == turn_id
                and getattr(event, "event_type", "") in TERMINAL_EVENTS
            ),
            None,
        )
        if terminal is None or getattr(terminal, "event_type", "") != service.EVENT_TURN_FAILED:
            return "unknown"
    return "failed"


def _existing_partial_submission_turn_id(
    service: Any,
    *,
    session_id: str,
    client_submission_id: str,
) -> str:
    """Return an open TURN_STARTED identity that has no accepted user event."""

    started_events = journal_bridge.load_session_conversation_events_by_correlation(
        session_id,
        event_type=service.EVENT_TURN_STARTED,
        correlation_id=client_submission_id,
        project_root=service.PROJECT_ROOT,
    )
    if not started_events:
        return ""
    user_events = journal_bridge.load_session_conversation_events_by_correlation(
        session_id,
        event_type=service.EVENT_USER_MESSAGE,
        correlation_id=client_submission_id,
        project_root=service.PROJECT_ROOT,
    )
    if user_events:
        return ""
    events = journal_bridge.load_session_conversation_events_cached(
        session_id,
        project_root=service.PROJECT_ROOT,
    )
    terminal_turn_ids = {
        str(getattr(event, "turn_id", "") or "").strip()
        for event in events
        if str(getattr(event, "event_type", "") or "").strip() in TERMINAL_EVENTS
    }
    return next(
        (
            str(getattr(event, "turn_id", "") or "").strip()
            for event in reversed(started_events)
            if str(getattr(event, "turn_id", "") or "").strip()
            and str(getattr(event, "turn_id", "") or "").strip() not in terminal_turn_ids
        ),
        "",
    )


class SessionModelSelectionError(ValueError):
    """Raised when a per-turn model override names a model outside llm-options.

    Deliberately a ``ValueError`` sibling of ``SessionValidationError`` (same
    user-input failure family) but a distinct type so the route can answer the
    documented 400 instead of the generic 422 payload-validation status.
    """


def _normalize_turn_model_selection(value: Any, lang: str) -> dict[str, Any] | None:
    """Validate a per-turn model override against the session llm-options list.

    Returns the canonical persisted shape ``{modelId, modelRef, providerId,
    reasoningEffort}`` (reasoningEffort omitted when not pinned), or ``None``
    when the caller did not ask for an override. Unknown model ids and
    unsupported reasoning efforts fail closed with a localized message: a
    silently ignored override would run the turn on a model the user did not
    choose.
    """

    s = _service()
    if value is None:
        return None
    if not isinstance(value, dict):
        raise SessionModelSelectionError(
            s.text_for(
                lang,
                zh="本轮模型选择的格式无效。",
                en="The per-turn model selection payload is invalid.",
            )
        )
    raw_model_id = str(value.get("modelId") or value.get("modelRef") or "").strip()
    if not raw_model_id:
        raise SessionModelSelectionError(
            s.text_for(
                lang,
                zh="本轮模型选择缺少模型 ID。",
                en="The per-turn model selection is missing a model id.",
            )
        )
    raw_reasoning_effort = str(value.get("reasoningEffort") or "").strip().lower()
    candidates = s._session_llm_model_choices()
    candidate = next(
        (
            choice
            for choice in candidates
            if raw_model_id
            in {
                str(choice.get("modelRef") or "").strip(),
                str(choice.get("modelId") or "").strip(),
            }
        ),
        None,
    )
    if candidate is None:
        raise SessionModelSelectionError(
            s.text_for(
                lang,
                zh=f"本轮模型 `{raw_model_id}` 不在当前可选模型列表中，请刷新模型选项后重试。",
                en=f"Model `{raw_model_id}` is not in the selectable model list for this session; refresh the model options and retry.",
            )
        )
    model_ref = str(candidate.get("modelRef") or candidate.get("modelId") or raw_model_id).strip()
    normalized: dict[str, Any] = {
        "modelId": str(candidate.get("modelId") or model_ref).strip(),
        "modelRef": model_ref,
        "providerId": str(candidate.get("providerId") or "").strip(),
    }
    if raw_reasoning_effort:
        effort_values = [
            str(item or "").strip().lower()
            for item in list(candidate.get("reasoningEffortValues") or [])
        ]
        if effort_values and raw_reasoning_effort not in effort_values:
            raise SessionModelSelectionError(
                s.text_for(
                    lang,
                    zh=f"模型 `{model_ref}` 不支持推理强度 `{raw_reasoning_effort}`。",
                    en=f"Model `{model_ref}` does not support reasoning effort `{raw_reasoning_effort}`.",
                )
            )
        normalized["reasoningEffort"] = raw_reasoning_effort
    return normalized


def _active_session_turn_id_for_submit(service: Any, session_id: str) -> str:
    """Best-effort active turn id the queued turn will wait behind (diagnostics only)."""

    try:
        controller = service._get_session_turn_control(session_id)
    except Exception:
        return ""
    return str(getattr(controller, "turn_id", "") or "").strip()


def _record_busy_session_turn_queued_events(
    service: Any,
    session_id: str,
    *,
    queued_turn_id: str,
    queue_position: int,
    queued_behind_turn_id: str,
    message: str,
    client_submission_id: str,
) -> None:
    """Make a busy-session queue acceptance visible (defect-① observability).

    The queue semantics are unchanged: these are pure diagnostics plus one
    projectable session lifecycle event, so a queued turn can never land
    without a trace while the session is busy.
    """

    try:
        content_preview = service.trim_lines(str(message or ""), max_lines=1)[:120]
    except Exception:
        content_preview = ""
    fields: dict[str, Any] = {
        "sessionId": session_id,
        "turnId": queued_turn_id,
        "queuePosition": queue_position,
        "queuedBehindTurnId": queued_behind_turn_id,
        "clientSubmissionId": client_submission_id,
        "contentLength": len(str(message or "")),
    }
    if content_preview:
        fields["contentPreview"] = content_preview
    try:
        service.record_runtime_scene_event(
            "conversation",
            "busy_turn_queued",
            "conversation.submit.busy_turn_queued",
            level="info",
            outcome="queued",
            message="A user turn was accepted into the session queue while another turn was still running.",
            fields=fields,
        )
    except Exception:
        pass
    try:
        service._record_session_turn_lifecycle_event(
            session_id,
            "busy_turn_queued",
            turn_id=queued_turn_id,
            outcome="queued",
            fields=fields,
        )
    except Exception:
        pass


def _enqueue_busy_session_turn(
    service: Any,
    session_id: str,
    *,
    message: str,
    attachment_ids: list[str] | None,
    references: list[dict[str, Any]] | None,
    resolved_attachments: list[dict[str, Any]] | None,
    resolved_references: list[dict[str, Any]] | None,
    mental_model_enabled: bool | None,
    runtime_status_enabled: bool | None,
    turn_mode: str,
    write_intent: bool | None,
    client_submission_id: str,
    client_submission_fingerprint: str,
    client_submission_fingerprint_base: str,
    lang: str,
    model_selection: dict[str, Any] | None = None,
    model_parameters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Accept a user turn that arrived while the session still had an active turn."""

    conversation = service.load_session_chat_state(service.PROJECT_ROOT, session_id)
    if conversation is None:
        raise service.SessionNotFoundError(
            service.text_for(lang, zh="未找到当前会话。", en="Session not found.")
        )
    turn_attachment_ids, secret_attachment_ids = _partition_secret_attachment_ids(attachment_ids)
    image_ids, document_ids = document_attachments.partition_session_attachment_ids(
        conversation,
        turn_attachment_ids,
    )
    attachments = (
        list(resolved_attachments)
        if resolved_attachments is not None
        else [
            *service._resolve_session_image_attachments(
                session_id,
                image_ids,
                conversation=conversation,
            ),
            *document_attachments._resolve_session_document_attachments(
                session_id,
                document_ids,
                conversation=conversation,
            ),
        ]
    )
    # Privacy rows are value-free and PA-gated via the queued conversation's
    # agent. artifactId is added so queue normalization keeps the row and the
    # drain re-submits the token through the full resolve pipeline (which
    # re-peeks the store and re-applies the personal-assistant gate).
    queue_agent_id = str(conversation.get("agent_id") or conversation.get("agentId") or "").strip()
    queue_agent = service.get_agent(queue_agent_id, include_archived=False) if queue_agent_id else None
    secret_attachment_rows = _resolve_secret_attachment_rows(secret_attachment_ids, agent=queue_agent)
    attachments = [
        *attachments,
        *({**row, "artifactId": row["attachmentId"]} for row in secret_attachment_rows),
    ]
    session_reference_rows, knowledge_file_rows = conversation_references.partition_conversation_references(
        references or []
    )
    session_references = (
        list(resolved_references)
        if resolved_references is not None
        else service._resolve_session_references(
            session_id,
            session_reference_rows,
            conversations=_session_reference_conversation_rows(
                service,
                session_id,
                conversation,
                session_reference_rows,
            ),
            lang=lang,
        )
    )
    knowledge_file_references = conversation_references.normalize_knowledge_file_references(knowledge_file_rows)
    all_references = [
        *session_references,
        # keep_quote: queued message references must survive dequeue, which
        # re-submits them through the full resolve pipeline (quote is the
        # re-resolution key; knowledge/file ids re-resolve without content).
        *conversation_references.strip_reference_content(
            knowledge_file_references,
            keep_quote=True,
        ),
    ]
    if not message and not attachments and not all_references:
        raise _empty_session_submit_error(service, lang)
    queued_row = service.enqueue_session_queued_turn(
        session_id,
        content=message,
        attachments=attachments,
        references=all_references,
        mental_model_enabled=mental_model_enabled,
        runtime_status_enabled=runtime_status_enabled,
        turn_mode=turn_mode,
        write_intent=write_intent,
        client_submission_id=client_submission_id,
        client_submission_fingerprint=client_submission_fingerprint,
        client_submission_fingerprint_base=client_submission_fingerprint_base,
        model_selection=model_selection,
        model_parameters=model_parameters,
        lang=lang,
    )
    payload = _accepted_session_turn_payload(
        session_id,
        "",
        status="queued",
        client_submission_id=client_submission_id,
    )
    # Queue facts ride in the response so the client can project "queued"
    # instead of pretending the turn was sent (defect-① observability).
    payload["queued"] = True
    payload["queuedTurnId"] = str(queued_row.get("id") or "")
    try:
        payload["queuePosition"] = int(queued_row.get("position") or 0)
    except (TypeError, ValueError):
        payload["queuePosition"] = 0
    payload["queuedAt"] = str(queued_row.get("createdAt") or "")
    payload["queuedBehindTurnId"] = _active_session_turn_id_for_submit(service, session_id)
    _record_busy_session_turn_queued_events(
        service,
        session_id,
        queued_turn_id=str(payload["queuedTurnId"]),
        queue_position=int(payload["queuePosition"]),
        queued_behind_turn_id=str(payload["queuedBehindTurnId"]),
        message=message,
        client_submission_id=client_submission_id,
    )
    return payload


def _session_reference_conversation_rows(
    service: Any,
    conversation_id: str,
    conversation: dict[str, Any],
    references: Any,
) -> list[dict[str, Any]]:
    """Load only the current session and referenced session runtime rows."""

    rows = [conversation]
    seen = {str(conversation_id or "").strip()}
    for reference in service._normalize_session_references(references):
        target_id = str(reference.get("sessionId") or "").strip()
        if not target_id or target_id in seen:
            continue
        target = service.load_session_chat_state(service.PROJECT_ROOT, target_id)
        if target is None:
            continue
        rows.append(target)
        seen.add(target_id)
    return rows


def _require_positive_context_limit(service: Any, conversation: dict[str, Any], lang: str) -> dict[str, Any]:
    context_limit_payload = service._session_context_limit_payload(conversation)
    if int(context_limit_payload.get("limit") or 0) <= 0:
        detail = str(context_limit_payload.get("error") or "").strip()
        if not detail:
            detail = service.text_for(
                lang,
                zh="未配置模型 max 上下文窗口（禁止默认兜底）。请在设置中为对话模型填写 context_window，或先运行模型发现。",
                en="Model max context window is not configured (silent defaults are disabled). Set context_window for the dialogue model in settings, or run model discovery first.",
            )
        raise service.SessionValidationError(detail)
    return context_limit_payload


def _append_turn_steer_promotion(
    *,
    session_id: str,
    turn_id: str,
    client_submission_id: str,
    promotion: dict[str, Any] | None,
    matching_events,
) -> None:
    """Close a queued steer in the same journal append as its user message.

    A missing promotion must not fail the turn: the user message is already
    the transcript. A later retry with the same submission id writes the
    promotion once the user message is already present.
    """

    if not isinstance(promotion, dict):
        return
    steer_id = str(promotion.get("steerId") or "").strip()
    if not steer_id:
        return
    from core.chat.turn_journal import EVENT_TURN_STEER

    from . import turn_steer

    s = _service()
    if client_submission_id and matching_events(EVENT_TURN_STEER):
        return
    delivery = str(promotion.get("delivery") or "").strip() or turn_steer.DELIVERY_QUEUE
    try:
        turn_steer.record_promoted(
            session_id,
            steer_id=steer_id,
            turn_id=turn_id,
            delivery=delivery,
            correlation_id=client_submission_id,
        )
    except Exception as exc:
        try:
            s.record_runtime_scene_event(
                "conversation",
                "turn_steer_promotion_failed",
                "conversation.turn_steer.promotion_failed",
                level="warning",
                outcome="failed",
                message="The queued input was journaled, but its promotion event was not.",
                fields={
                    "sessionId": session_id,
                    "turnId": turn_id,
                    "steerId": steer_id,
                    "errorType": type(exc).__name__,
                },
            )
        except Exception:
            pass


def _record_journal_append_failure(
    s: Any,
    session_id: str,
    turn_id: str,
    event_type: str,
    exc: BaseException,
    *,
    started_at: float | None = None,
) -> None:
    """Mirror journal_bridge's append_failed scene event for direct batch appends.

    The acceptance scaffold appends through :func:`append_turn_events` directly
    (one lock section for both markers), so journal_bridge's own failure
    recording does not run. Keep the same funnel and field shape so the scene
    log cannot tell the two append paths apart.
    """

    try:
        fields = {
            "sessionId": str(session_id or "").strip()[:80],
            "turnId": str(turn_id or "").strip()[:80],
            "eventType": str(event_type or "").strip()[:80],
            "errorType": type(exc).__name__,
            "errorMessageLength": len(str(exc)),
        }
        if started_at is not None:
            try:
                fields["durationMs"] = s._elapsed_ms(started_at)
            except Exception:
                pass
        s.record_runtime_scene_event(
            "conversation",
            "conversation_ledger",
            "conversation.ledger.append_failed",
            level="warning",
            outcome="failed",
            message="Failed to append a chat conversation ledger event.",
            fields=fields,
            lifecycle=True,
        )
    except Exception:
        pass


def _append_initial_session_journal_markers(
    *,
    session_id: str,
    turn_id: str,
    client_submission_id: str,
    agent: dict[str, Any],
    conversation: dict[str, Any],
    source: str,
    leases: list[str],
    user_payload: dict[str, Any],
    client_submission_fingerprint: str = "",
    turn_steer_promotion: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Append/recover one journal-backed user submission.

    SQLite is only consulted when an explicit development data root is set.
    Its receipt prevents duplicate journal writes for a retried browser
    submission; it never stores message text, reasoning, tools, or results.
    """

    s = _service()
    normalized_session_id = str(session_id or "").strip()
    normalized_turn_id = str(turn_id or "").strip()
    normalized_submission_id = str(client_submission_id or "").strip()
    resolved_journal_turn_id = ""

    def matching_events(event_type: str) -> list[Any]:
        if not normalized_submission_id:
            return []
        return journal_bridge.load_session_conversation_events_by_correlation(
            normalized_session_id,
            event_type=event_type,
            correlation_id=normalized_submission_id,
            project_root=s.PROJECT_ROOT,
        )

    def validate_existing_user_event(event: Any) -> None:
        if not normalized_submission_id or not client_submission_fingerprint:
            return
        _validate_submission_event_fingerprint(
            s,
            event,
            expected_fingerprint=client_submission_fingerprint,
            lang=s.get_web_language(),
            content=str(user_payload.get("content") or ""),
            attachment_ids=[
                str(item.get("artifactId") or "").strip()
                for item in (user_payload.get("attachments") or [])
                if isinstance(item, Mapping) and str(item.get("artifactId") or "").strip()
            ],
            references=[
                dict(item)
                for item in (user_payload.get("references") or [])
                if isinstance(item, Mapping)
            ],
            mental_model_enabled=None,
            runtime_status_enabled=None,
            turn_mode="",
            write_intent=None,
            message_metadata={},
            message_source=str(user_payload.get("source") or source or "raw"),
            model_selection=None,
            turn_status_tail=None,
        )

    def lookup(record: dict[str, Any]) -> dict[str, Any] | None:
        nonlocal resolved_journal_turn_id
        if not normalized_submission_id:
            return None
        events = matching_events(s.EVENT_USER_MESSAGE)
        if not events:
            return None
        event = events[-1]
        validate_existing_user_event(event)
        resolved_journal_turn_id = str(getattr(event, "turn_id", "") or "").strip()
        return {
            "journalSequence": int(getattr(event, "sequence", 0) or 0),
            "journalEventId": str(getattr(event, "event_id", "") or "").strip(),
        }

    def append(record: dict[str, Any]) -> dict[str, Any]:
        nonlocal resolved_journal_turn_id
        existing_user_events = matching_events(s.EVENT_USER_MESSAGE)
        if existing_user_events:
            user_event = existing_user_events[-1]
            validate_existing_user_event(user_event)
            record_turn_id = str(getattr(user_event, "turn_id", "") or "").strip()
            if not record_turn_id:
                record_turn_id = str(record.get("turnId") or normalized_turn_id).strip()
            resolved_journal_turn_id = record_turn_id
            return {
                "journalSequence": int(getattr(user_event, "sequence", 0) or 0),
                "journalEventId": str(getattr(user_event, "event_id", "") or "").strip(),
                "turnId": record_turn_id,
            }

        partial_turn_id = _existing_partial_submission_turn_id(
            s,
            session_id=normalized_session_id,
            client_submission_id=normalized_submission_id,
        )
        record_turn_id = partial_turn_id or str(record.get("turnId") or normalized_turn_id).strip()
        timings: dict[str, float] = {}
        event_payload = dict(user_payload)
        event_metadata = event_payload.get("metadata")
        event_metadata = dict(event_metadata) if isinstance(event_metadata, Mapping) else {}
        if normalized_submission_id:
            event_metadata.setdefault("clientSubmissionId", normalized_submission_id)
        if client_submission_fingerprint:
            event_metadata["clientSubmissionFingerprint"] = client_submission_fingerprint
        if event_metadata:
            event_payload["metadata"] = event_metadata
        if not partial_turn_id:
            # One journal lock section for the acceptance scaffold: the
            # turn_started and user_message appends land back to back inside a
            # single acquisition (same append order and per-event durability
            # as the previous two sequential appends, half the lock round
            # trips on the hot submit path).
            batch_started_at = s._perf_counter()
            try:
                acceptance_events = append_turn_events(
                    s.PROJECT_ROOT,
                    normalized_session_id,
                    record_turn_id,
                    (
                        {
                            "event_type": s.EVENT_TURN_STARTED,
                            "status": "running",
                            "payload": {
                                "agentId": str(record.get("agentId") or agent.get("agentId") or "").strip(),
                                "leases": list(leases),
                                "source": source,
                            },
                            "source": "submit_session_message",
                            "visible_in_model": False,
                            "correlation_id": normalized_submission_id,
                        },
                        {
                            "event_type": s.EVENT_USER_MESSAGE,
                            "status": "recorded",
                            "payload": event_payload,
                            "source": "submit_session_message",
                            "correlation_id": normalized_submission_id,
                        },
                    ),
                )
            except Exception as exc:
                _record_journal_append_failure(
                    s,
                    normalized_session_id,
                    record_turn_id,
                    f"{s.EVENT_TURN_STARTED}+{s.EVENT_USER_MESSAGE}",
                    exc,
                    started_at=batch_started_at,
                )
                raise
            timings["turnStartedJournalMs"] = s._elapsed_ms(batch_started_at)
            # Both markers share the one batch span above; report the elapsed
            # total once so consumers summing the two fields keep their meaning.
            timings["userMessageJournalMs"] = 0.0
            user_event = acceptance_events[-1]
            journal_bridge.invalidate_session_conversation_events_cache(normalized_session_id)
            try:
                sequence = journal_bridge.session_ledger_sequence(
                    normalized_session_id,
                    project_root=s.PROJECT_ROOT,
                )
            except Exception:
                sequence = 0
            notify_session_catalog_dirty(
                s.PROJECT_ROOT,
                normalized_session_id,
                f"journal:{sequence}",
            )
        else:
            user_message_started_at = s._perf_counter()
            user_event = s._append_session_conversation_event(
                normalized_session_id,
                record_turn_id,
                s.EVENT_USER_MESSAGE,
                status="recorded",
                payload=event_payload,
                source="submit_session_message",
                correlation_id=normalized_submission_id,
            )
            timings["userMessageJournalMs"] = s._elapsed_ms(user_message_started_at)
        resolved_journal_turn_id = record_turn_id
        _append_turn_steer_promotion(
            session_id=normalized_session_id,
            turn_id=record_turn_id,
            client_submission_id=normalized_submission_id,
            promotion=turn_steer_promotion,
            matching_events=matching_events,
        )
        return {
            "journalSequence": int(getattr(user_event, "sequence", 0) or 0),
            "journalEventId": str(getattr(user_event, "event_id", "") or "").strip(),
            "turnId": record_turn_id,
            **timings,
        }

    runtime = get_development_submission_admission_runtime(s.PROJECT_ROOT)
    if runtime is None or not normalized_submission_id:
        receipt = append(
            {
                "sessionId": normalized_session_id,
                "turnId": normalized_turn_id,
                "agentId": str(agent.get("agentId") or agent.get("agent_id") or "").strip(),
            }
        )
        return {
            **receipt,
            "turnId": str(receipt.get("turnId") or normalized_turn_id).strip(),
            "admissionDisposition": "disabled",
        }

    admission = runtime.admit(
        session_id=normalized_session_id,
        agent=agent,
        conversation=conversation,
        client_submission_id=normalized_submission_id,
        turn_id=normalized_turn_id,
        journal_lookup=lookup,
        journal_append=append,
    )
    return {
        "journalSequence": int(admission.get("journalSequence") or 0),
        "journalEventId": str(admission.get("journalEventId") or "").strip(),
        "turnId": resolved_journal_turn_id or str(admission.get("turnId") or "").strip(),
        "admissionDisposition": str(admission.get("journalDisposition") or ""),
    }


def submit_session_guidance(
    session_id: str,
    content: str,
    *,
    mode: str = "safe",
    attachment_ids: list[str] | None = None,
    references: list[dict[str, Any]] | None = None,
    client_submission_id: str = "",
    steered_queued_turn_id: str = "",
) -> dict:
    """Serialize queue claims and insert retries with ordinary turn admission."""
    with _session_submit_admit_lock(session_id):
        return _submit_session_guidance_locked(
            session_id, content, mode=mode, attachment_ids=attachment_ids, references=references,
            client_submission_id=client_submission_id, steered_queued_turn_id=steered_queued_turn_id,
        )


def _submit_session_guidance_locked(
    session_id: str,
    content: str,
    *,
    mode: str = "safe",
    attachment_ids: list[str] | None = None,
    references: list[dict[str, Any]] | None = None,
    client_submission_id: str = "",
    steered_queued_turn_id: str = "",
) -> dict:
    """Record operator guidance for a running turn, optionally interrupting it.

    Text can join an iteration. Rich input uses the native queue so that
    model assembly can resolve all attachments and references together.
    """

    s = _service()
    lang = s.get_web_language()
    conversation_id = str(session_id or "").strip()
    if not conversation_id:
        raise s.SessionNotFoundError(s.text_for(lang, zh="未找到当前会话。", en="Session not found."))

    def session_detail(**kwargs: Any) -> dict:
        # Project the transcript only where it is consumed, after signalling
        # a live turn. The admission lock already protects the durable write.
        detail = s.get_session_detail(conversation_id, **kwargs)
        if detail is None:
            raise s.SessionNotFoundError(s.text_for(lang, zh="未找到当前会话。", en="Session not found."))
        return detail

    guidance_text = str(content or "").strip()
    normalized_attachment_ids = [
        str(item).strip() for item in (attachment_ids or []) if str(item or "").strip()
    ]
    normalized_references = [dict(item) for item in (references or []) if isinstance(item, dict)]
    if not guidance_text and not normalized_attachment_ids and not normalized_references:
        raise s.SessionValidationError(s.text_for(lang, zh="引导内容不能为空。", en="Guidance content cannot be empty."))

    normalized_mode = str(mode or "").strip().lower().replace("-", "_")
    if normalized_mode not in {"safe", "interrupt"}:
        raise s.SessionValidationError(s.text_for(lang, zh="引导模式无效。", en="Invalid guidance mode."))

    queued_id = str(steered_queued_turn_id or "").strip()
    submission_id = str(client_submission_id or "").strip()
    events = s._load_session_conversation_events_cached(conversation_id)
    if submission_id:
        for event in reversed(events):
            if event.event_type != "turn_steer" or event.payload.get("steerId") != submission_id:
                continue
            delivery = event.payload.get("delivery")
            if delivery not in {"guide", "queue"}:
                continue
            if event.payload.get("content") and event.payload["content"] != guidance_text:
                raise s.SessionValidationError(s.text_for(lang, zh="这次提交的内容已改变。", en="Submission content changed."))
            return {**session_detail(), "guidanceDelivery": delivery}

    with s._CHAT_STATE_LOCK:
        s._ensure_session_mutable(conversation_id)
        if queued_id:
            original = next((r for r in s.list_session_queued_turns(conversation_id) if r["id"] == queued_id), None)
            if (not original or original.get("status") != "queued" or original.get("content") != guidance_text
                    or original.get("attachments") or original.get("references") or original.get("kind", "user") != "user"):
                return {**session_detail(), "guidanceDelivery": "dropped"}
        controller = s._get_session_turn_control(conversation_id)
        active_turn_id = ""
        if controller is not None:
            active_turn_id = str(controller.turn_id or "").strip()
        guidance_event = getattr(controller, "guidance_event", None) if active_turn_id else None
        if not active_turn_id:
            for run in s.list_active_session_work_runs():
                if str(run.get("sessionId") or "").strip() == conversation_id:
                    active_turn_id = str(run.get("runId") or "").strip()
                    break

        running = s._is_session_running(conversation_id)
        # 会话级准入序号：drain 与前端按它解释"谁先提交"。journal sequence
        # 仍是写入顺序；这个序号只表达操作人的提交顺序。
        guidance_admission_sequence = 1
        for _previous in events:
            if str(getattr(_previous, "event_type", "") or "").strip() != "turn_steer":
                continue
            _previous_payload = dict(getattr(_previous, "payload", None) or {})
            if str(_previous_payload.get("disposition") or "").strip() != "admitted":
                continue
            guidance_admission_sequence = max(
                guidance_admission_sequence,
                int(_previous_payload.get("admissionSequence") or 0) + 1,
            )
        signal = s._record_chat_next_state_signal(
            session_id=conversation_id,
            turn_id=active_turn_id,
            source="user",
            kind="user_interrupt_guidance" if normalized_mode == "interrupt" else "user_guidance",
            polarity="neutral",
            mode="directive",
            related_event_code=(
                "conversation.user_interrupt_guidance_submitted"
                if normalized_mode == "interrupt"
                else "conversation.user_guidance_submitted"
            ),
            summary=guidance_text,
            metadata={
                "guidanceMode": normalized_mode,
                "guidanceLength": len(guidance_text),
                "sessionRunning": running,
                "willRequestStop": normalized_mode == "interrupt" and running,
            },
        )
        s._record_session_guidance_event(
            conversation_id,
            mode=normalized_mode,
            turn_id=active_turn_id,
            signal_id=str((signal or {}).get("signalId") or ""),
            guidance_length=len(guidance_text),
            running=running,
        )

    guidance_kind = "user_interrupt_guidance" if normalized_mode == "interrupt" else "user_guidance"
    guidance_attachments: list[dict[str, Any]] = []
    guidance_references: list[dict[str, Any]] = []
    if normalized_attachment_ids or normalized_references:
        guidance_conversation = s.load_session_chat_state(s.PROJECT_ROOT, conversation_id)
        if guidance_conversation is None:
            raise s.SessionNotFoundError(
                s.text_for(lang, zh="未找到当前会话。", en="Session not found.")
            )
        turn_attachment_ids, secret_attachment_ids = _partition_secret_attachment_ids(
            normalized_attachment_ids
        )
        image_ids, document_ids = document_attachments.partition_session_attachment_ids(
            guidance_conversation,
            turn_attachment_ids,
        )
        guidance_attachments = [
            *s._resolve_session_image_attachments(
                conversation_id,
                image_ids,
                conversation=guidance_conversation,
            ),
            *document_attachments._resolve_session_document_attachments(
                conversation_id,
                document_ids,
                conversation=guidance_conversation,
            ),
        ]
        guidance_agent_id = str(
            guidance_conversation.get("agent_id") or guidance_conversation.get("agentId") or ""
        ).strip()
        guidance_agent = (
            s.get_agent(guidance_agent_id, include_archived=False) if guidance_agent_id else None
        )
        guidance_attachments = [
            *guidance_attachments,
            *(
                {**row, "artifactId": row["attachmentId"]}
                for row in _resolve_secret_attachment_rows(secret_attachment_ids, agent=guidance_agent)
            ),
        ]
        session_reference_rows, knowledge_file_rows = (
            conversation_references.partition_conversation_references(normalized_references)
        )
        guidance_references = [
            *s._resolve_session_references(
                conversation_id,
                session_reference_rows,
                conversations=_session_reference_conversation_rows(
                    s,
                    conversation_id,
                    guidance_conversation,
                    session_reference_rows,
                ),
                lang=lang,
            ),
            *conversation_references.strip_reference_content(
                conversation_references.normalize_knowledge_file_references(knowledge_file_rows),
                keep_quote=True,
            ),
        ]
    if normalized_mode == "safe" and not queued_id and (
        guidance_attachments or guidance_references or (not active_turn_id and submission_id)
    ):
        # A late submit may arrive just after the last streamed token. Never
        # acknowledge it without a durable owner. Queue assembly also supports
        # multimodal payloads that the running text-only drain cannot send.
        s.enqueue_session_queued_turn(
            conversation_id, content=guidance_text, attachments=guidance_attachments,
            references=guidance_references, mental_model_enabled=None,
            runtime_status_enabled=None, turn_mode="", write_intent=None,
            client_submission_id=f"steer:{submission_id}" if submission_id else "",
            steer_id=submission_id, lang=lang,
        )
        return {**session_detail(), "guidanceDelivery": "queue"}

    guidance_delivery = "dropped"
    if active_turn_id:
        from . import turn_steer

        # 前端生成的身份优先：提交时的乐观行和这里的 journal 行必须共享
        # 同一个 id，否则前端只能按文本猜回显，重复内容会画出两行。
        steer_id = str(client_submission_id or "").strip() or turn_steer.new_steer_id()
        admitted_payload = {
            "schema": turn_steer.TURN_STEER_SCHEMA,
            "steerId": steer_id,
            "delivery": turn_steer.DELIVERY_GUIDE,
            "disposition": turn_steer.DISPOSITION_ADMITTED,
            "targetTurnId": active_turn_id,
            "content": guidance_text,
            "admissionSequence": guidance_admission_sequence,
        }
        message_metadata = {
            "kind": guidance_kind,
            "source": "steer",
            "guidanceMode": normalized_mode,
            "turnSteerDelivery": "guide",
            "turnId": active_turn_id,
            "steerId": steer_id,
            "clientSubmissionId": f"steer:{steer_id}",
            "admissionSequence": guidance_admission_sequence,
        }
        # A live guidance signal cuts the current response into separate items,
        # so their stable order boundary is exact. Only legacy controllers that
        # keep revising one item need the UTF-16 text offset.
        if not callable(getattr(guidance_event, "set", None)):
            anchor_detail = session_detail()
            for message in reversed(anchor_detail.get("messages") or []):
                if message.get("role") != "assistant" or message.get("turnId") != active_turn_id:
                    continue
                for item in reversed(message.get("turnItems") or []):
                    if item.get("type") == "status":
                        continue
                    if item.get("type") == "agent_message" and item.get("text") and item.get("itemId"):
                        message_metadata["guidanceAnchor"] = {
                            "itemId": item["itemId"],
                            "offset": len(item["text"].encode("utf-16-le")) // 2,
                        }
                    break
                break
        try:
            # 准入事实与用户消息同一批写入：半对事实会让引导失去可纳入的
            # 身份，或留下一条没有对应消息的准入记录。
            s._append_session_conversation_events_batch(
                conversation_id,
                active_turn_id,
                [
                    {
                        "event_type": turn_steer.EVENT_TURN_STEER,
                        "status": turn_steer.DISPOSITION_ADMITTED,
                        "payload": admitted_payload,
                        "source": "turn_steer",
                        "visible_in_model": False,
                        "projection_kind": "turn_steer",
                        "correlation_id": steer_id,
                    },
                    {
                        "event_type": s.EVENT_USER_MESSAGE,
                        "status": "recorded",
                        "payload": {
                            "content": guidance_text,
                            "attachments": guidance_attachments,
                            "references": guidance_references,
                            "metadata": message_metadata,
                            "source": "steer",
                        },
                        "source": "submit_session_guidance",
                        "visible_in_model": True,
                    },
                ],
            )
            guidance_delivery = "guide"
            if callable(getattr(guidance_event, "set", None)):
                guidance_event.set()
            if queued_id:
                s.remove_session_queued_turn(conversation_id, queued_id)
        except TurnJournalPostTerminalWriteError:
            # The turn settled while the guide was being journaled. The text
            # must not disappear: retarget the same steer id onto the next-turn
            # queue. Only a retarget that itself fails keeps the old drop trace.
            if queued_id:
                # The original is still durable and will be drained normally.
                return {**session_detail(), "guidanceDelivery": "queue"}
            retargeted = False
            if steer_id:
                try:
                    turn_steer.retarget_unjournaled_guide(
                        conversation_id,
                        steer_id=steer_id,
                        turn_id=active_turn_id,
                        content=guidance_text,
                        attachments=guidance_attachments,
                        references=guidance_references,
                        lang=lang,
                    )
                    retargeted = True
                    guidance_delivery = "queue"
                except Exception as exc:
                    try:
                        s.record_runtime_scene_event(
                            "conversation",
                            "guidance_retarget_failed",
                            "chat.guidance.retarget_failed",
                            level="warning",
                            outcome="failed",
                            message="Guide missed the running turn and could not be moved onto the queue.",
                            fields={
                                "reason": "post_terminal_write",
                                "sessionId": conversation_id,
                                "turnId": active_turn_id,
                                "steerId": steer_id,
                                "errorType": type(exc).__name__,
                            },
                        )
                    except Exception:
                        pass
            if retargeted:
                try:
                    s.record_runtime_scene_event(
                        "conversation",
                        "guidance_retargeted",
                        "chat.guidance.retargeted_to_queue",
                        level="info",
                        outcome="queued",
                        message="Guide missed the running turn and was queued for the next turn.",
                        fields={
                            "reason": "post_terminal_write",
                            "sessionId": conversation_id,
                            "turnId": active_turn_id,
                            "steerId": steer_id,
                            "guidanceMode": normalized_mode,
                        },
                    )
                except Exception:
                    pass
            else:
                try:
                    s.record_runtime_scene_event(
                        "conversation",
                        "guidance_write_dropped",
                        "chat.guidance.write_dropped",
                        level="warning",
                        outcome="discarded",
                        message="Guidance write arrived after the turn terminal event and was dropped.",
                        fields={
                            "reason": "post_terminal_write",
                            "sessionId": conversation_id,
                            "turnId": active_turn_id,
                            "eventType": s.EVENT_USER_MESSAGE,
                            "guidanceMode": normalized_mode,
                            "source": "submit_session_guidance",
                        },
                    )
                except Exception:
                    pass

    if normalized_mode == "interrupt" and running and guidance_delivery == "guide":
        stopped = s.request_stop_session_turn(conversation_id, fast_ack=True)
        if isinstance(stopped, dict):
            stopped["guidanceDelivery"] = "interrupt"
        return stopped

    # Build the bounded receipt once after the durable write and guide signal,
    # then reuse it for stream publication and the HTTP response.
    detail = session_detail(
        message_limit=s._SESSION_STREAM_DETAIL_MESSAGE_LIMIT,
        transcript_scope=s._SESSION_STREAM_DETAIL_TRANSCRIPT_SCOPE,
    )
    s._publish_session_detail_snapshot(conversation_id, detail=detail)
    return {**detail, "guidanceDelivery": guidance_delivery}


def _settle_session_submit_admission_failure(
    *,
    session_id: str,
    turn_id: str,
    leases: list[str],
    user_message: str,
    exc: Exception,
    stage: str,
    context: dict[str, Any] | None = None,
) -> None:
    """Settle a turn that failed inside the submit acceptance window.

    The window opens once the turn is flagged running and closes when the
    worker is scheduled. A failure during preparation or scheduling must clear
    the running flag so later turns can start. The failure persist must run
    while the turn is still current, because clearing the turn control or
    flagging the session not-running drops the active-turn
    identity the runtime-state commit gate requires. Every settlement step is
    defensive: a step that raises (the journal may still be locked) is
    swallowed and reported, so running is always cleared and the original
    submission error reaches the caller.
    """

    s = _service()

    def _record_settlement_step_failure(step: str, settle_exc: Exception) -> None:
        try:
            s.record_runtime_scene_event(
                "conversation",
                "submit_admission_settle_failed",
                "conversation.submit.admission_settle_step_failed",
                level="warning",
                outcome="failed",
                message="Turn settlement step raised during admission failure handling; continuing with the remaining steps.",
                fields={
                    "sessionId": session_id,
                    "turnId": turn_id,
                    "settlementStep": step,
                    "failedStage": stage,
                    "errorType": type(settle_exc).__name__,
                    "errorPreview": str(settle_exc)[:200],
                },
            )
        except Exception:
            pass

    def _settlement_step(step: str, action) -> None:
        try:
            action()
        except Exception as settle_exc:
            _record_settlement_step_failure(step, settle_exc)

    try:
        s.record_runtime_scene_event(
            "conversation",
            "submit_admission_failed",
            "conversation.submit.admission_window_failed",
            level="error",
            outcome="failed",
            message="Turn submission failed after running was set but before the worker was scheduled; settling the turn as failed.",
            fields={
                "sessionId": session_id,
                "turnId": turn_id,
                "failedStage": stage,
                "errorType": type(exc).__name__,
                "errorPreview": str(exc)[:200],
            },
        )
    except Exception:
        pass
    _settlement_step(
        "persist_work_run_failed",
        lambda: s._persist_chat_turn_work_run(
            session_id=session_id,
            turn_id=turn_id,
            status="failed",
            leases=leases,
            user_message=user_message,
            summary=f"{type(exc).__name__}: {exc}",
        ),
    )
    # Persist while this turn is still current: both clearing the turn
    # control and flagging the session not-running drop the active-turn
    # identity the runtime-state commit gate requires.
    # Earlier preparation can fail before the final scheduler context exists.
    failure_context = context if context is not None else {"turn_id": turn_id}
    _settlement_step("persist_turn_failure", lambda: s._persist_session_turn_failure(session_id, failure_context, exc))
    # Clearing with the accepted turn's identity lets _set_session_running run
    # its turn-scoped settle hook: a failure here is a terminal settle for this
    # turn, so a queued follow-up must be released instead of stranded until
    # some unrelated trigger fires.
    _settlement_step(
        "clear_running",
        lambda: s._set_session_running(session_id, False, turn_id=turn_id),
    )
    _settlement_step("clear_turn_control", lambda: s._clear_session_turn_control(session_id, turn_id=turn_id))
    _settlement_step("publish_snapshot", lambda: s._publish_session_detail_snapshot(session_id))


def _partition_secret_attachment_ids(attachment_ids: Any) -> tuple[list[str], list[str]]:
    """Split raw submit ids into (artifact ids, privacy-attachment tokens).

    ``sec_``-prefixed ids belong to the in-process privacy store and must
    never reach the image/document artifact resolvers, which would hard-reject
    them as missing files.
    """

    if not attachment_ids:
        return [], []

    from core.assistant_runtime import secret_attachments

    artifact_ids: list[str] = []
    secret_ids: list[str] = []
    for raw_id in attachment_ids:
        artifact_id = str(raw_id or "").strip()
        if not artifact_id:
            continue
        if secret_attachments.is_secret_attachment_id(artifact_id):
            secret_ids.append(artifact_id)
        else:
            artifact_ids.append(artifact_id)
    return artifact_ids, secret_ids


def _agent_has_personal_assistant_profile(agent: Any) -> bool:
    metadata = agent.get("metadata") if isinstance(agent, dict) else None
    return isinstance(metadata, dict) and bool(metadata.get("personalAssistantProfile"))


def _peek_secret_attachment_rows(secret_ids: list[str]) -> list[dict[str, str]]:
    """Value-free metadata rows for live privacy tokens (no pop, no values)."""

    if not secret_ids:
        return []

    from core.assistant_runtime import secret_attachments

    rows: list[dict[str, str]] = []
    seen: set[str] = set()
    for token in secret_ids:
        if token in seen:
            continue
        seen.add(token)
        row = secret_attachments.secret_attachment_metadata(token)
        if row is not None:
            rows.append(row)
    return rows


def _resolve_secret_attachment_rows(secret_ids: list[str], *, agent: Any) -> list[dict[str, str]]:
    """Personal-assistant-only metadata rows; ordinary sessions see none."""

    if not secret_ids or not _agent_has_personal_assistant_profile(agent):
        # Ordinary sessions treat privacy attachment ids as nonexistent so
        # their observable behavior stays unchanged.
        return []
    return _peek_secret_attachment_rows(secret_ids)


def _secret_attachment_prompt_block(rows: list[dict[str, Any]]) -> str:
    """Model-facing presence marker for privacy attachments.

    Mirrors the document prompt block shape (a data marker, never content):
    one line per attachment, naming the one-shot token so configuration tools
    can consume it, and stating that the model cannot see the value. The
    display label (bubble name) is echoed when present, otherwise「未命名」;
    the attachment kind is no longer part of the marker.
    """

    lines: list[str] = []
    for row in rows:
        token = str(row.get("attachmentId") or "").strip()
        if not token:
            continue
        label = str(row.get("label") or "").strip() or "未命名"
        lines.append(
            f'[隐私附件] {token}（{label}）已附加，模型不可见其内容；'
            f'可在配置类工具（如 provider_add）中用 credential_token="{token}" 引用'
        )
    return "\n".join(lines)


def _session_task_dispatch_prompt(message_metadata: Mapping[str, Any] | None) -> str:
    """Render real task/session identities from structured dispatch metadata."""
    metadata = message_metadata if isinstance(message_metadata, Mapping) else {}
    task_id = str(metadata.get("sessionTaskId") or "").strip()
    source_session_id = str(metadata.get("sessionTaskSourceSessionId") or "").strip()
    if not task_id or not source_session_id:
        return ""
    return "\n".join([
        "## 会话任务",
        f"- 真实任务ID：`{task_id}`",
        f"- 发起会话ID：`{source_session_id}`",
        (
            "- 需要主动报进度、提问或请求决策时，调用 "
            f"`agent_message_tool(target_session=\"{source_session_id}\", "
            f"thread_id=\"{task_id}\", content=\"...\")`，并在 `content` 中写明 "
            f"`任务ID: {task_id}`。纯进度留痕可设 `wake_target=false`；需要发起方回答或决策时保持唤醒。"
        ),
        (
            f"- 发起方会用 `dispatch_task_tool(task_id=\"{task_id}\", instruction=\"...\")` "
            "回复和推进同一任务（可多轮）；收到新引导后继续原任务，不要另建任务。"
        ),
        (
            "- 最终结果由正常结束本轮交给任务登记表自动回传一次；不要再用 "
            "`agent_message_tool` 发送最终结果、确认或致谢，避免重复回信与来回自动唤醒。"
        ),
    ])


def _with_session_task_dispatch_prompt(
    effective_user_message: str,
    message_metadata: Mapping[str, Any] | None,
) -> str:
    prompt = _session_task_dispatch_prompt(message_metadata)
    if not prompt:
        return effective_user_message
    return "\n\n".join(part for part in (effective_user_message, prompt) if part)


def _empty_session_submit_error(s: Any, lang: str) -> Any:
    return s.SessionValidationError(
        s.text_for(
            lang,
            zh="请输入本轮消息、添加图片或引用会话后再发送。",
            en="Enter a message, attach an image, or reference a session before sending.",
        )
    )


@snapshot_formal_workspace_paths()
def submit_session_message(
    session_id: str,
    content: str,
    content_utf8_base64: str = "",
    mental_model_enabled: bool | None = None,
    runtime_status_enabled: bool | None = None,
    turn_status_tail: dict[str, Any] | None = None,
    *,
    client_submission_id: str = "",
    attachment_ids: list[str] | None = None,
    references: list[dict[str, Any]] | None = None,
    turn_mode: str = "",
    write_intent: bool | None = None,
    message_metadata: dict[str, Any] | None = None,
    message_source: str = "raw",
    include_started_turn_id: bool = False,
    lightweight_response: bool = False,
    queue_if_busy: bool = False,
    model_selection: Mapping[str, Any] | None = None,
    trace_context_carrier: Mapping[str, Any] | None = None,
    turn_steer_promotion: dict[str, Any] | None = None,
    _client_submission_fingerprint: str = "",
    _client_submission_fingerprint_base: str = "",
    _model_parameters_snapshot: dict[str, Any] | None = None,
    _accepted_prompt_config_ref: dict[str, Any] | None = None,
    _accepted_prompt_submission_id: str = "",
    _accepted_prompt_config_source: str = "admission",
    _continuation_expected: dict[str, Any] | None = None,
    _resume_queue_after_stop: bool = False,
) -> dict:
    """Persist a user message and start a single web chat turn.

    ``queue_if_busy`` accepts the turn into the session queue instead of
    rejecting it when another turn of the same session is still running
    (Codex ``thread/queue`` parity). The queued turn starts once the active
    turn settles.

    ``model_selection`` is a one-shot per-turn override
    (``{modelId, reasoningEffort?}``): it changes only this turn's dialogue
    model, never the session default. It is validated against the session
    llm-options list, persisted with the turn record, and survives the busy
    queue.
    """

    s = _service()
    submit_started_at = s._perf_counter()
    submit_timing_fields: dict[str, Any] = {}
    normalized_trace_context_carrier = _normalize_trace_context_carrier(trace_context_carrier)
    deferred_kernel_trace: dict[str, Any] | None = None
    lang = s.get_web_language()
    conversation_id = str(session_id or "").strip()
    normalized_client_submission_id = str(client_submission_id or "").strip()
    # Validate before the busy/queue branch so a queued turn also refuses an
    # unknown model up front instead of failing only when it drains.
    normalized_model_selection = _normalize_turn_model_selection(
        dict(model_selection) if isinstance(model_selection, Mapping) else None,
        lang,
    )
    development_admission_runtime = None
    existing_development_admission: dict[str, Any] | None = None
    # Conditional sends must reject stale snapshots before opening the optional
    # SQLite control store. Their accepted identity still comes from the native
    # journal bridge below; a control-only receipt cannot bypass their CAS.
    if normalized_client_submission_id and _continuation_expected is None:
        try:
            development_admission_runtime = get_development_submission_admission_runtime(
                s.PROJECT_ROOT
            )
        except DevelopmentSubmissionAdmissionConfigurationError as exc:
            raise s.SessionValidationError(str(exc)) from exc
        if development_admission_runtime is not None:
            existing_development_admission = development_admission_runtime.existing(
                session_id=conversation_id,
                client_submission_id=normalized_client_submission_id,
            )
    message = _resolve_user_message_content(content, content_utf8_base64=content_utf8_base64)
    continuation_expected = normalize_continuation_expected(s, _continuation_expected)
    if continuation_expected is not None and (
        message != "继续" or attachment_ids or references or queue_if_busy
        or not normalized_client_submission_id or str(message_source or "raw") != "raw"
    ):
        raise s.SessionValidationError("继续只接受固定消息、提交标识和会话快照，不能附加内容或入队。")
    normalized_message_source = str(message_source or "").strip() or "raw"
    client_submission_fingerprint_base = str(_client_submission_fingerprint_base or "").strip()
    if not client_submission_fingerprint_base:
        client_submission_fingerprint_base = _session_submission_fingerprint_base(
            attachment_ids=attachment_ids,
            references=references,
            mental_model_enabled=mental_model_enabled,
            runtime_status_enabled=runtime_status_enabled,
            turn_mode=turn_mode,
            write_intent=write_intent,
            message_metadata=message_metadata,
            message_source=normalized_message_source,
            turn_status_tail=turn_status_tail,
            model_selection=normalized_model_selection,
        )
        if continuation_expected is not None:
            client_submission_fingerprint_base = continuation_fingerprint_base(
                client_submission_fingerprint_base, continuation_expected,
            )
    client_submission_fingerprint = str(_client_submission_fingerprint or "").strip()
    if not client_submission_fingerprint:
        client_submission_fingerprint = _session_submission_fingerprint_from_base(
            message,
            client_submission_fingerprint_base,
        )
    # A pinned research decision is text only. Its evidence can mention a
    # previous round and a graph without referring to a chat attachment.
    from .worker import _is_research_decision

    research_decision = _is_research_decision({
        "user_message_source": normalized_message_source,
        "message_metadata": message_metadata if isinstance(message_metadata, Mapping) else {},
    })
    recent_image_reference_routing_enabled = not research_decision and normalized_message_source not in {
        "supervised_evolution",
        "self_observation",
    }
    if not conversation_id:
        raise s.SessionNotFoundError(s.text_for(lang, zh="未找到当前会话。", en="Session not found."))
    s._validate_user_message_not_encoding_replacement(message, lang=lang)

    # Ledger I/O is per-session. Holding _CHAT_STATE_LOCK across it serializes
    # every other session's 202 accept (measured 6-way wait ~20s).
    admit_lock = _session_submit_admit_lock(conversation_id)
    admit_lock_wait_started_at = s._perf_counter()
    admit_lock.acquire()
    admit_lock_held = True

    def release_admit_lock() -> None:
        nonlocal admit_lock_held
        if admit_lock_held:
            admit_lock.release()
            admit_lock_held = False

    submit_timing_fields["sessionAdmissionLockWaitMs"] = s._elapsed_ms(admit_lock_wait_started_at)
    # This path acquires session admission, not the global chat-state lock.
    submit_timing_fields["chatStateLockWaitMs"] = 0
    prepared_agent: dict[str, Any] | None = None
    prepared_agent_id = ""
    prepared_context_limit_ok = False
    accepted_model_parameters = dict(_model_parameters_snapshot) if _model_parameters_snapshot else None
    accepted_prompt_reference = _accepted_prompt_config_ref
    accepted_prompt_submission_id = str(_accepted_prompt_submission_id or "")
    accepted_prompt_source = _accepted_prompt_config_source
    try:
        from core.web.services.external_agent.approval_binding import ApprovalBindingError, validate_external_session_submit
        try:
            validate_external_session_submit(
                conversation=s.load_session_chat_state(s.PROJECT_ROOT, conversation_id),
                session_id=conversation_id, message_source=normalized_message_source,
                message_metadata=message_metadata,
            )
        except ApprovalBindingError as exc:
            raise s.SessionValidationError("外部任务会话身份不可验证，不能提交新轮次。") from exc
        if normalized_client_submission_id:
            replay = _existing_submission_replay(
                s,
                session_id=conversation_id,
                client_submission_id=normalized_client_submission_id,
                submission_fingerprint=client_submission_fingerprint,
                lang=lang,
                content=message,
                attachment_ids=attachment_ids,
                references=references,
                mental_model_enabled=mental_model_enabled,
                runtime_status_enabled=runtime_status_enabled,
                turn_mode=turn_mode,
                write_intent=write_intent,
                message_metadata=message_metadata,
                message_source=normalized_message_source,
                model_selection=normalized_model_selection,
                turn_status_tail=turn_status_tail,
                allow_legacy_replay=continuation_expected is None,
            )
            if replay is not None:
                release_admit_lock()
                return replay
        if continuation_expected is not None:
            validate_continuation(s, conversation_id, continuation_expected)
        # Busy admission follows snapshot ownership, not mere snapshot
        # existence: on-disk work-run snapshots outlive their writer, so a
        # blocking snapshot only proves a busy session when its writer is a
        # live foreign process.  Own-pid residue defers to this process's
        # running registry (already consulted above), and a dead or unstamped
        # writer is abandoned residue — a normal submit must recover from a
        # crashed turn thread instead of wedging busy until the reconcile
        # sweep, while a hot-restart resume still refuses to fork a second
        # parallel resume into the same journal when the backend startup
        # sweep already owns the turn (split-brain; SessionBusyError stays
        # transient for the daemon wake retry).
        foreign_work_running = False
        work_run_index_unreadable = False
        if not s._is_session_running(conversation_id):
            foreign_work_running, work_run_index_unreadable = session_foreign_work_run_block(
                s, conversation_id
            )
        if s._is_session_running(conversation_id) or foreign_work_running:
            if queue_if_busy:
                raise _SessionTurnQueued(
                    _enqueue_busy_session_turn(
                        s,
                        conversation_id,
                        message=message,
                        attachment_ids=attachment_ids,
                        references=references,
                        resolved_attachments=None,
                        resolved_references=None,
                        mental_model_enabled=mental_model_enabled,
                        runtime_status_enabled=runtime_status_enabled,
                        turn_mode=turn_mode,
                        write_intent=write_intent,
                        client_submission_id=normalized_client_submission_id,
                        client_submission_fingerprint=client_submission_fingerprint,
                        client_submission_fingerprint_base=client_submission_fingerprint_base,
                        model_selection=normalized_model_selection,
                        model_parameters=accepted_model_parameters,
                        lang=lang,
                    )
                )
            if work_run_index_unreadable:
                # The self-heal read could not attribute the work-run index:
                # this busy is about unreadable evidence, not a live turn, so
                # the message must point at the recovery path instead of the
                # "wait for the current turn" loop that wedged the session.
                raise mark_native_admission_rejected(s.SessionBusyError(
                    s.text_for(
                        lang,
                        zh="会话工作索引暂时无法读取，无法确认是否仍有进行中的一轮；请稍后重试。"
                           "若持续失败，请检查项目 work-runs/chat_turn/index.json.lock 是否被残留锁占用。",
                        en="The session work-run index could not be read, so an in-flight turn cannot be "
                           "ruled out. Retry in a moment; if it keeps failing, inspect the project's "
                           "work-runs/chat_turn/index.json.lock sidecar for a stale or stuck lock.",
                    )
                ))
            raise _session_still_running_error(s, lang)
        partial_submission_turn_id = (
            _existing_partial_submission_turn_id(
                s,
                session_id=conversation_id,
                client_submission_id=normalized_client_submission_id,
            )
            if normalized_client_submission_id
            else ""
        )
        existing_admission_turn_id = str(
            (existing_development_admission or {}).get("turnId") or ""
        ).strip()
        if existing_admission_turn_id and not partial_submission_turn_id:
            # A control receipt cannot reopen a terminal, unaccepted turn.
            # Accepted user events have already returned through journal replay.
            receipt_turn_ended = any(
                str(getattr(event, "turn_id", "") or "").strip() == existing_admission_turn_id
                and str(getattr(event, "event_type", "") or "").strip() in TERMINAL_EVENTS
                for event in journal_bridge.load_session_conversation_events_cached(
                    conversation_id, project_root=s.PROJECT_ROOT,
                )
            )
            if receipt_turn_ended:
                raise s.SessionValidationError(s.text_for(
                    lang,
                    zh="先前提交在消息接受前已结束，请重新发送消息（使用新的提交标识）。",
                    en="The previous turn ended before accepting this message. Send again with a new submission id.",
                ))
        ledger_started_at = s._perf_counter()
        if continuation_expected is None:
            s._reconcile_stale_session_ledger(
                conversation_id,
                active_turn_id=partial_submission_turn_id,
                reason="new_turn_submitted",
            )
        previous_messages = s._session_ledger_visible_messages(conversation_id, for_runtime=True)
        submit_timing_fields["ledgerReconcileMs"] = s._elapsed_ms(ledger_started_at)
        prepare_started_at = s._perf_counter()
        conversation = s.load_session_chat_state(s.PROJECT_ROOT, conversation_id)
        if conversation is None:
            current_active = str(s.load_active_conversation_id(s.PROJECT_ROOT) or "").strip()
            if s._ensure_agent_directory_conversation_materialized(
                conversation_id,
                source="submit_session_message",
                activate=not current_active,
            ):
                conversation = s.load_session_chat_state(s.PROJECT_ROOT, conversation_id)
        if conversation is not None:
            s._ensure_session_mutable(
                conversation_id,
                conversation=conversation,
            )
            prepared_agent_id = str(
                conversation.get("agent_id") or conversation.get("agentId") or ""
            ).strip()
            if prepared_agent_id:
                prepared_agent = s._resolve_active_agent_for_turn(
                    conversation_id,
                    prepared_agent_id,
                    lang=lang,
                )
                if accepted_model_parameters is None:
                    accepted_model_parameters = capture_model_parameters(s, conversation, agent=prepared_agent)
                prepared_agent = pin_agent_model_parameters(prepared_agent, accepted_model_parameters)
            _require_positive_context_limit(s, {**conversation, "_agent": prepared_agent}, lang)
            prepared_context_limit_ok = True
        submit_timing_fields["submitPrepareMs"] = s._elapsed_ms(prepare_started_at)
    except _SessionTurnQueued as queued:
        release_admit_lock()
        return queued.payload
    except BaseException:
        release_admit_lock()
        raise

    persist_started_at = s._perf_counter()
    try:
        if conversation is None:
            raise s.SessionNotFoundError(s.text_for(lang, zh="未找到当前会话。", en="Session not found."))
        # Fail closed: never run a turn with an invented context window.
        if not prepared_context_limit_ok:
            _require_positive_context_limit(s, conversation, lang)
        s._ensure_session_mutable(
            conversation_id,
            conversation=conversation,
        )
        if continuation_expected is None:
            s._ensure_conversation_workspace_metadata(conversation)
        turn_attachment_ids, secret_attachment_ids = _partition_secret_attachment_ids(attachment_ids)
        image_ids, document_ids = document_attachments.partition_session_attachment_ids(
            conversation,
            turn_attachment_ids,
        )
        image_attachments = s._resolve_session_image_attachments(
            conversation_id,
            image_ids,
            conversation=conversation,
        )
        document_attachments_list = document_attachments._resolve_session_document_attachments(
            conversation_id,
            document_ids,
            conversation=conversation,
        )
        attachments = [*image_attachments, *document_attachments_list]
        # Privacy (sec_) attachments validate against the in-process store and
        # never enter image/document resolution or file prompt blocks.
        secret_attachment_rows = _peek_secret_attachment_rows(secret_attachment_ids)
        session_reference_rows, knowledge_file_rows = conversation_references.partition_conversation_references(
            references or []
        )
        session_references = s._resolve_session_references(
            conversation_id,
            session_reference_rows,
            conversations=_session_reference_conversation_rows(
                s,
                conversation_id,
                conversation,
                session_reference_rows,
            ),
            lang=lang,
        )
        knowledge_file_reference_rows = conversation_references.normalize_knowledge_file_references(knowledge_file_rows)
        all_references = [
            *session_references,
            *conversation_references.strip_reference_content(knowledge_file_reference_rows),
        ]
        active_task = s._normalize_session_active_task(conversation.get("active_task") or conversation.get("activeTask"))
        if not s._is_task_tool_backed_active_task(active_task):
            active_task = None
        recent_image_reference_requested = (
            recent_image_reference_routing_enabled
            and not attachments
            and s._has_recent_image_attachment_reference(message)
        )
        recent_image_reference_missing = False
        if recent_image_reference_requested:
            recent_attachment = s._find_recent_user_image_attachment(conversation)
            if recent_attachment:
                image_attachments = s._resolve_session_image_attachments(
                    conversation_id,
                    [str(recent_attachment.get("artifactId") or "").strip()],
                    conversation=conversation,
                )
            recent_image_reference_missing = not bool(image_attachments)
            attachments = [*image_attachments, *document_attachments_list]
        if not message and not attachments and not secret_attachment_rows and not all_references:
            raise _empty_session_submit_error(s, lang)

        # An idle session can still hold stranded queued rows (e.g. enqueued
        # by a concurrent submit that lost the acceptance window). A direct
        # send must not jump the queue ahead of them: route it into the queue
        # so drain preserves submission order. Rows that never drain
        # ("paused"/"blocked") do not block a direct send.
        queued_rows_stranded = (
            queue_if_busy
            and not s._is_session_running(conversation_id)
            and not foreign_work_running
            and any(
                row.get("status") == "queued"
                for row in s._session_queued_turn_rows(conversation)
            )
        )
        if s._is_session_running(conversation_id) or foreign_work_running or queued_rows_stranded:
            if queue_if_busy:
                queued_payload = _enqueue_busy_session_turn(
                    s,
                    conversation_id,
                    message=message,
                    attachment_ids=attachment_ids,
                    references=references,
                    resolved_attachments=attachments,
                    resolved_references=all_references,
                    mental_model_enabled=mental_model_enabled,
                    runtime_status_enabled=runtime_status_enabled,
                    turn_mode=turn_mode,
                    write_intent=write_intent,
                    client_submission_id=normalized_client_submission_id,
                    client_submission_fingerprint=client_submission_fingerprint,
                    client_submission_fingerprint_base=client_submission_fingerprint_base,
                    model_selection=normalized_model_selection,
                    model_parameters=accepted_model_parameters,
                    lang=lang,
                )
                release_admit_lock()
                return queued_payload
            raise _session_still_running_error(s, lang)

        if normalized_message_source == "supervised_evolution":
            requested_leases = [s.SUPERVISED_EVALUATION_CHAT_LEASE]
        else:
            requested_leases = s.infer_chat_turn_leases(
                {
                    "content": message,
                    "mode": turn_mode,
                    "writeIntent": write_intent,
                    "activeTask": active_task,
                }
            )
        lease_decision = s._check_chat_turn_lease_decision(requested_leases)
        if not lease_decision.allowed:
            localized_reason = s._localize_lease_conflict(lease_decision.reason, lang=lang)
            if continuation_expected is not None:
                raise s.SessionLeaseConflictError(localized_reason)
            s._persist_session_preflight_rejection(
                conversation,
                message=message,
                reason=localized_reason,
                error_type="resource_lease_conflict",
                http_status=409,
                source="conversation.turn.lease_conflict",
                requested_leases=requested_leases,
                lease_conflicts=lease_decision.conflicts,
                lang=lang,
            )
            s.save_session_chat_state(s.PROJECT_ROOT, conversation_id, conversation)
            # Subclass, not plain SessionBusyError: this conflict survives turn
            # settlement (the lease holder is another run), so the queue drain
            # must treat it as a persistent rejection instead of a busy race.
            raise s.SessionLeaseConflictError(localized_reason)

        if continuation_expected is not None:
            s._ensure_conversation_workspace_metadata(conversation)
        if prepared_agent is None:
            s._ensure_conversation_agent_metadata(conversation)
            agent_id = str(conversation.get("agent_id") or conversation.get("agentId") or "").strip()
            agent = s._resolve_active_agent_for_turn(conversation_id, agent_id, lang=lang)
        else:
            agent_id = str(
                conversation.get("agent_id") or conversation.get("agentId") or prepared_agent_id
            ).strip() or prepared_agent_id
            agent = prepared_agent
        # Privacy attachments are a personal-assistant-only channel: ordinary
        # sessions drop the rows entirely (ids treated as nonexistent).
        secret_attachment_rows = _resolve_secret_attachment_rows(secret_attachment_ids, agent=agent)
        if not secret_attachment_rows and secret_attachment_ids and not message and not attachments and not all_references:
            raise _empty_session_submit_error(s, lang)
        if normalized_message_source == "hot_restart_resume" and accepted_prompt_reference is None:
            recovered_turn_id = str((message_metadata or {}).get("recoveredTurnId") or "").strip()
            if recovered_turn_id:
                accepted_prompt_reference, accepted_prompt_submission_id = recovered_prompt_config_reference(
                    s, conversation_id, recovered_turn_id,
                )
                accepted_prompt_source = "legacy_restart_resume"
        if accepted_prompt_reference is None:
            accepted_prompt_submission_id = normalized_client_submission_id or f"accepted-{uuid.uuid4().hex}"
            accepted_prompt_reference = capture_accepted_prompt_config(
                s, conversation_id, conversation,
                submission_id=accepted_prompt_submission_id,
                source=accepted_prompt_source,
            )
        if accepted_prompt_reference is not None:
            load_accepted_prompt_config(
                s, conversation_id, accepted_prompt_reference,
                agent_id=agent_id, submission_id=accepted_prompt_submission_id,
            )
        if knowledge_file_reference_rows:
            # Resolve content after the turn agent is known: KB retrieval is
            # governed per agent and file references read session artifacts.
            knowledge_file_reference_rows = conversation_references.resolve_knowledge_file_references(
                conversation_id,
                knowledge_file_reference_rows,
                agent_id=agent_id,
                query=message,
                memory_policy=agent.get("memoryPolicy") or {},
                lang=lang,
            )
            all_references = [
                *session_references,
                *conversation_references.strip_reference_content(knowledge_file_reference_rows),
            ]
        persist_resolve_finished_at = s._perf_counter()
        submit_timing_fields["persistResolveMs"] = s._elapsed_ms_between(
            persist_started_at,
            persist_resolve_finished_at,
        )
        skill_command = s.parse_skill_slash_command(message)
        skill_invocation = s._skill_invocation_payload(skill_command) if skill_command is not None else None
        reserved_turn_id = partial_submission_turn_id or str(
            (existing_development_admission or {}).get("turnId") or ""
        ).strip()
        turn_control = s._create_session_turn_control(
            conversation_id,
            turn_id=reserved_turn_id,
        )
        active_skill_contract = (
            s._active_skill_contract_from_invocation(skill_invocation, turn_id=turn_control.turn_id)
            if skill_invocation
            else s._active_skill_contract_from_conversation(conversation)
        )
        persisted_message_metadata = dict(message_metadata or {}) if isinstance(message_metadata, dict) else {}
        if continuation_expected is not None:
            persisted_message_metadata["continuationOfTurnId"] = continuation_expected["turnId"]
        if persisted_message_metadata.get("continuationOfTurnId"):
            inherited_stage_task_metadata = s._source_collection_stage_task_continuation_metadata(previous_messages)
            if inherited_stage_task_metadata and persisted_message_metadata.get("kind") in {
                None, "", s.SOURCE_COLLECTION_STAGE_SESSION_TASK_KIND,
            }:
                persisted_message_metadata = {
                    **inherited_stage_task_metadata,
                    **persisted_message_metadata,
                    "sourceCollectionStageContinuation": True,
                }
        if normalized_client_submission_id:
            persisted_message_metadata["clientSubmissionId"] = normalized_client_submission_id
        persisted_message_metadata.setdefault("turnId", turn_control.turn_id)
        if normalized_model_selection:
            # Admission record: the per-turn override rides the user message
            # payload so the turn record shows which model this turn asked for
            # even before (and independent of) the worker executing it.
            persisted_message_metadata["modelSelection"] = dict(normalized_model_selection)
        if accepted_model_parameters:
            persisted_message_metadata["modelParameters"] = dict(accepted_model_parameters)
        if accepted_prompt_reference is not None:
            persisted_message_metadata["acceptedPromptConfig"] = dict(accepted_prompt_reference)
        # Kernel bridge is audit/traceOnly: never hold CHAT_STATE_LOCK or block
        # Prefer: respond-async accept on its latency (measured cold path ~5s).
        deferred_kernel_trace = {
            "conversationId": conversation_id,
            "agent": dict(agent) if isinstance(agent, dict) else {},
            "turnId": turn_control.turn_id,
            "message": message,
            "source": normalized_message_source,
        }
        conversation_snapshot_for_kernel = {
            "id": conversation_id,
            "conversation_id": conversation_id,
            "agent_id": agent_id,
            "agentId": agent_id,
        }
        deferred_kernel_trace["conversation"] = conversation_snapshot_for_kernel
        if all_references:
            persisted_message_metadata["sessionReferences"] = all_references
        if skill_invocation:
            persisted_message_metadata["slashSkillCommand"] = {
                "command": skill_invocation.get("command", ""),
                "skillName": skill_invocation.get("skillName", ""),
                "skillHash": skill_invocation.get("skillHash", ""),
            }
            if active_skill_contract is not None:
                conversation["active_skill_contract"] = active_skill_contract
        user_entry = s._make_chat_message(
            "user",
            message,
            metadata=persisted_message_metadata,
            attachments=attachments,
            references=all_references,
        )
        if recent_image_reference_requested:
            user_entry.setdefault("metadata", {})
            user_entry["metadata"]["resolvedRecentImageReference"] = {
                "status": "missing" if recent_image_reference_missing else "resolved",
                "source": "explicit",
                "prompt": s.trim_lines(message, max_lines=3),
                "artifactIds": [
                    str(item.get("artifactId") or "").strip()
                    for item in s._normalize_message_attachments(attachments)
                    if str(item.get("artifactId") or "").strip()
                ],
            }
        persisted_message_metadata = {
            **persisted_message_metadata,
            **(user_entry.get("metadata") if isinstance(user_entry.get("metadata"), dict) else {}),
        }
        conversation.pop("messages", None)
        conversation.pop("last_turn_error", None)
        conversation.pop("lastTurnError", None)
        conversation["last_turn_status"] = "running"
        conversation["updated_at"] = user_entry["timestamp"]
        persist_message_build_finished_at = s._perf_counter()
        submit_timing_fields["persistMessageBuildMs"] = s._elapsed_ms_between(
            persist_resolve_finished_at,
            persist_message_build_finished_at,
        )
        chat_state_save_started_at = s._perf_counter()
        s.save_session_chat_state(s.PROJECT_ROOT, conversation_id, conversation)
        submit_timing_fields["chatStateSaveMs"] = s._elapsed_ms(chat_state_save_started_at)
        set_running_started_at = s._perf_counter()
        s._set_session_running(conversation_id, True, turn_id=turn_control.turn_id, leases=requested_leases)
        submit_timing_fields["setSessionRunningMs"] = s._elapsed_ms(set_running_started_at)
        work_run_persist_started_at = s._perf_counter()
        acceptance_stage = "work_run_running"
        try:
            s._persist_chat_turn_work_run(
                session_id=conversation_id,
                turn_id=turn_control.turn_id,
                status="running",
                agent_id=agent_id,
                leases=requested_leases,
                user_message=message,
                started_at=user_entry["timestamp"],
                updated_at=user_entry["timestamp"],
            )
        except Exception as exc:
            _settle_session_submit_admission_failure(
                session_id=conversation_id,
                turn_id=turn_control.turn_id,
                leases=requested_leases,
                user_message=message,
                exc=exc,
                stage=acceptance_stage,
            )
            raise
        submit_timing_fields["workRunPersistMs"] = s._elapsed_ms(work_run_persist_started_at)
        submit_timing_fields["chatStateLockedMs"] = s._elapsed_ms_between(persist_started_at)
    except BaseException:
        release_admit_lock()
        raise
    # Acceptance window: the turn is already flagged running here, so any
    # failure before the worker is scheduled (journal lock timeout, disk I/O,
    # ...) must settle the turn exactly like a schedule failure below;
    # otherwise running is never cleared and the session looks stuck until the
    # stale-turn sweeper reaps it.
    acceptance_stage = "directory_sync"
    try:
        from . import directory_bridge

        directory_bridge.sync_conversation_record(
            conversation,
            last_preview=message,
            status="running",
            wait=False,
        )
        acceptance_stage = "initial_journal_markers"
        stage_started_at = s._perf_counter()
        journal_receipt = _append_initial_session_journal_markers(
            session_id=conversation_id,
            turn_id=turn_control.turn_id,
            client_submission_id=normalized_client_submission_id,
            agent=dict(agent) if isinstance(agent, dict) else {"agentId": agent_id},
            conversation=dict(conversation) if isinstance(conversation, dict) else {},
            source=normalized_message_source,
            leases=requested_leases,
            user_payload={
                "content": message,
                "attachments": [
                    *s._normalize_message_attachments(attachments),
                    # Privacy rows carry only {attachmentId, kind, label?}:
                    # the generic normalizer would drop them (no artifactId),
                    # and the plaintext value must never be journaled.
                    *secret_attachment_rows,
                ],
                "references": [
                    *s._normalize_session_references(all_references),
                    # Re-normalize the resolved rows (not the stripped
                    # all_references): message-kind rows need their quote to
                    # survive this journal sanitize pass.
                    *conversation_references.normalize_knowledge_file_references(knowledge_file_reference_rows),
                ],
                "metadata": persisted_message_metadata,
                "source": normalized_message_source,
            },
            client_submission_fingerprint=client_submission_fingerprint,
            turn_steer_promotion=turn_steer_promotion,
        )
        admitted_turn_id = str(journal_receipt.get("turnId") or "").strip()
        if admitted_turn_id and admitted_turn_id != turn_control.turn_id:
            raise RuntimeError("Submission admission turn identity changed during journal append.")
        submit_timing_fields["initialJournalMarkersMs"] = s._elapsed_ms(stage_started_at)
        # Only a newly accepted direct user message releases the previous stop.
        # A concurrent stop for this turn must keep its own marker.
        previous_hold = queued_turns.session_queue_hold_marker(conversation)
        if _resume_queue_after_stop and normalized_message_source == "raw" and previous_hold is not None:
            acceptance_stage = "resume_queue_after_stop"
            with s._CHAT_STATE_LOCK:
                current_conversation = s.load_session_chat_state(s.PROJECT_ROOT, conversation_id)
                if (
                    current_conversation is not None
                    and queued_turns.session_queue_hold_marker(current_conversation) == previous_hold
                    and queued_turns.clear_session_queue_hold_in_conversation(current_conversation, s)
                ):
                    s.save_session_chat_state(s.PROJECT_ROOT, conversation_id, current_conversation)
        release_admit_lock()
        submit_timing_fields.setdefault("turnStartedJournalMs", 0)
        submit_timing_fields.setdefault("userMessageJournalMs", 0)
        for journal_timing_field in ("turnStartedJournalMs", "userMessageJournalMs"):
            if journal_timing_field in journal_receipt:
                submit_timing_fields[journal_timing_field] = journal_receipt[journal_timing_field]
        submit_timing_fields["sessionAdmissionDisposition"] = str(
            journal_receipt.get("admissionDisposition") or "disabled"
        )
        if normalized_message_source == "raw":
            # waitsForPerson pendingQuestion one-time consumption: an accepted
            # person message is the only unlock, so it stamps consumedAt on
            # the slot (idempotent; absent/consumed slots are no-ops). The
            # rail's kill switch skips the hook entirely.
            from core.web.services.session.managed_continuation import waits_for_person_rail_enabled
            from . import pending_question

            if waits_for_person_rail_enabled():
                try:
                    pending_question.consume_session_pending_question(conversation_id)
                except Exception:  # noqa: BLE001 - consumption must never fail the submit
                    pass
        try:
            from . import title_generation

            from .session_ops import session_title_is_placeholder

            title_generation.maybe_schedule_session_title_generation(
                conversation_id,
                turn_id=turn_control.turn_id,
                message=message,
                message_source=normalized_message_source,
                had_previous_user_message=s._latest_user_message_index(previous_messages) >= 0,
                title_still_placeholder=session_title_is_placeholder(conversation),
            )
        except Exception as exc:
            s._debug_logger.warning(
                f"session title scheduling skipped: {type(exc).__name__}: {exc}",
                tag="LOGS",
            )
        acceptance_stage = "turn_start_projection"
        live_publish_started_at = s._perf_counter()
        s._set_session_waiting_live_output(conversation_id, turn_id=turn_control.turn_id)
        submit_timing_fields["initialLiveDeltaPublishMs"] = s._elapsed_ms(live_publish_started_at)
        submit_timing_fields["initialLivePublishMode"] = "assistant_delta"
        stage_started_at = s._perf_counter()
        s._submit_session_cycle_message_projection(
            conversation_id,
            user_entry,
            event="user_message",
            status="running",
            turn_id=turn_control.turn_id,
        )
        submit_timing_fields["cycleMessageDispatchMs"] = s._elapsed_ms(stage_started_at)
        submit_timing_fields["cycleMessageProjectionMode"] = "background_ordered"
        stage_started_at = s._perf_counter()
        s._record_session_turn_started_event(
            conversation_id,
            turn_id=turn_control.turn_id,
            leases=requested_leases,
            user_message=message,
            raw_user_message=message,
            user_message_source=normalized_message_source,
            attachments=attachments,
            trace_context_carrier=normalized_trace_context_carrier,
        )
        submit_timing_fields["turnStartedSceneLogMs"] = s._elapsed_ms(stage_started_at)
        if all_references:
            s._record_session_turn_lifecycle_event(
                conversation_id,
                "session_references_attached",
                turn_id=turn_control.turn_id,
                outcome="recorded",
                fields={
                    "referenceCount": len(all_references),
                    "sessionReferenceCount": len(session_references),
                    "knowledgeFileReferenceCount": len(knowledge_file_reference_rows),
                    "targetSessionIds": [str(item.get("sessionId") or "").strip() for item in session_references],
                    "queryAllowed": True,
                    "sendRequiresExplicitUserIntent": True,
                },
            )
        if recent_image_reference_missing and normalized_message_source != "agent_inbox":
            visible = s._recent_image_attachment_missing_message(lang)
            s._finish_image_attachment_preflight_turn(
                conversation_id,
                turn_control.turn_id,
                {
                    "status": "completed",
                    "summary": visible,
                    "raw_output": visible,
                    "outcome": "needs_input",
                    "metadata": {
                        "imageAttachmentPreflight": "missing_recent_image",
                    },
                },
                decision="blocked",
                reason="missing_recent_image",
                agent_id=agent_id,
                attachments=[],
                leases=requested_leases,
                raw_user_message=message,
                fields={
                    "recentImageReference": True,
                    "resolvedRecentImageReference": False,
                },
                outcome="needs_input",
            )
            detail = s.get_session_detail(conversation_id) or {}
            if include_started_turn_id:
                detail["startedTurnId"] = turn_control.turn_id
            return detail
        if image_attachments and normalized_message_source != "agent_inbox":
            image_capability = s._resolve_image_attachment_capability(agent_instance=agent)
            image_capability_log_fields = {
                "supportsImageInput": image_capability.get("supports_image_input"),
                "llmSlot": s.SESSION_LLM_SLOT_DIALOGUE,
                "llmModelId": str(image_capability.get("model_id") or "").strip(),
                "dialogueModelId": s.agent_dialogue_model_id(agent),
                "visionModelId": s.agent_llm_model_id(agent, s.SESSION_LLM_SLOT_VISION),
                "modelName": image_capability.get("model_name") or "",
                "recentImageReference": bool(recent_image_reference_requested),
                "resolvedRecentImageReference": bool(recent_image_reference_requested and not recent_image_reference_missing),
                "recentImageReferenceSource": "explicit" if recent_image_reference_requested else "",
            }
            if image_capability["supports_image_input"] is False:
                visible = s._image_input_unsupported_message(
                    lang,
                    model_name=str(image_capability.get("model_name") or "").strip(),
                )
                s._finish_image_attachment_preflight_turn(
                    conversation_id,
                    turn_control.turn_id,
                    {
                        "status": "failed_runtime",
                        "summary": visible,
                        "raw_output": visible,
                        "error": visible,
                        "outcome": "blocked",
                        "metadata": {
                            "imageAttachmentPreflight": "unsupported_image_input",
                            "supportsImageInput": False,
                        },
                    },
                    decision="blocked",
                    reason="unsupported_image_input",
                    agent_id=agent_id,
                    attachments=attachments,
                    leases=requested_leases,
                    raw_user_message=message,
                    fields=image_capability_log_fields,
                    outcome="blocked",
                    level="warning",
                )
                detail = s.get_session_detail(conversation_id) or {}
                if include_started_turn_id:
                    detail["startedTurnId"] = turn_control.turn_id
                return detail
            s._record_image_attachment_capability_event(
                conversation_id,
                turn_id=turn_control.turn_id,
                decision="forwarded",
                reason="supported" if image_capability["supports_image_input"] is True else "unknown_fail_open",
                outcome="scheduled",
                agent_id=agent_id,
                attachments=attachments,
                fields=image_capability_log_fields,
            )

        acceptance_stage = "prompt_resolve"
        prompt_resolve_started_at = s._perf_counter()
        if normalized_message_source == "hot_restart_resume" and not attachments and any(
            item.get("role") == "user" and (item.get("metadata") or {}).get("turnId") == persisted_message_metadata.get("recoveredTurnId")
            and item.get("content") == message for item in previous_messages
        ):
            # The journal already supplies the original request and its steers.
            effective_user_message = s.text_for(
                lang, zh="请接着上次中断处继续，遵循期间的补充要求，跳过已完成的操作。",
                en="Resume the interrupted task, including follow-up instructions. Skip completed actions.",
            )
            user_message_source = normalized_message_source
        elif normalized_message_source == "agent_inbox":
            effective_user_message, user_message_source = message, normalized_message_source
        elif attachments:
            effective_user_message = message
            user_message_source = "raw_with_attachments" if message else "attachments_only"
        elif normalized_message_source == "supervised_evolution":
            effective_user_message, user_message_source = message, normalized_message_source
        else:
            effective_user_message, user_message_source = s._resolve_session_user_prompt(
                conversation_id,
                message,
                previous_messages,
                existing_task=active_task,
            )
            if effective_user_message == message and normalized_message_source != "raw":
                user_message_source = normalized_message_source
        stage_task_continuation_prompt = s._source_collection_stage_task_continuation_prompt(persisted_message_metadata)
        if stage_task_continuation_prompt:
            effective_user_message = "\n\n".join(
                part for part in (effective_user_message, stage_task_continuation_prompt) if part
            )
        effective_user_message = _with_session_task_dispatch_prompt(
            effective_user_message,
            persisted_message_metadata,
        )
        reference_prompt_block = s._session_reference_prompt_block(session_references)
        knowledge_prompt_block = conversation_references.knowledge_file_reference_prompt_block(
            knowledge_file_reference_rows,
            lang=lang,
        )
        document_prompt_block = document_attachments.build_session_document_prompt_block(
            conversation_id,
            document_attachments_list,
            lang=lang,
        )
        secret_prompt_block = _secret_attachment_prompt_block(secret_attachment_rows)
        reference_prompt_block = "\n\n".join(
            block
            for block in (reference_prompt_block, knowledge_prompt_block, document_prompt_block, secret_prompt_block)
            if block
        )
        if reference_prompt_block:
            effective_user_message = "\n\n".join(part for part in [effective_user_message or message, reference_prompt_block] if part).strip()
            if not user_message_source or user_message_source == "raw":
                user_message_source = "raw_with_session_references" if message else "session_references_only"
        submit_timing_fields["userPromptResolveMs"] = s._elapsed_ms(prompt_resolve_started_at)
        if continuation_expected is not None:
            s._record_chat_next_state_signal(
                session_id=conversation_id,
                turn_id=turn_control.turn_id,
                source="user",
                kind="user_continues",
                polarity="neutral",
                mode="directive",
                related_event_code="conversation.user_continue_requested",
                summary=s.text_for(
                    lang,
                    zh="用户请求继续上一轮未完成任务。",
                    en="The user requested continuation of the unfinished task.",
                ),
                metadata={
                    "userMessageSource": user_message_source,
                    "effectivePromptLength": len(effective_user_message),
                },
            )

        acceptance_stage = "context_assembly"
        context = {
            "session_id": conversation_id,
            "turn_id": turn_control.turn_id,
            "turn_control": turn_control,
            "user_message": effective_user_message,
            "raw_user_message": message,
            "raw_user_message_source": normalized_message_source,
            "user_message_source": user_message_source,
            "attachments": attachments,
            "session_references": session_references,
            "history_messages": previous_messages,
            "mental_model_enabled": mental_model_enabled,
            "runtime_status_enabled": runtime_status_enabled,
            "turn_status_tail": dict(turn_status_tail) if isinstance(turn_status_tail, dict) else None,
            "active_task": active_task,
            "agent_id": agent_id,
            "agent_snapshot": dict(agent) if isinstance(agent, dict) else {},
            "accepted_prompt_config_ref": accepted_prompt_reference,
            "accepted_prompt_submission_id": accepted_prompt_submission_id,
            "agent_prompt_snapshot": dict(conversation.get("agentPromptSnapshot") or {})
            if isinstance(conversation.get("agentPromptSnapshot"), dict)
            else {},
            "leases": requested_leases,
            "message_metadata": dict(persisted_message_metadata),
            "client_submission_id": normalized_client_submission_id,
            "supervised_context": dict(conversation.get("supervised_context") or {})
            if isinstance(conversation.get("supervised_context"), dict)
            else {},
            "skill_invocation": skill_invocation,
            "active_skill_contract": active_skill_contract,
            "llm_slot": s.SESSION_LLM_SLOT_DIALOGUE,
            "model_selection": dict(normalized_model_selection) if normalized_model_selection else None,
            "model_parameters": accepted_model_parameters,
            "trace_context_carrier": dict(normalized_trace_context_carrier),
            "submit_timing_fields": dict(submit_timing_fields),
            "submit_started_at_monotonic": submit_started_at,
        }
        if turn_mode == RECOVERY_TURN_MODE:
            # 启动恢复的 turn 是后台补偿：它已经错过了用户眼前这一轮，
            # 不能再把新的交互式消息挤到队列后面（调度器按该值升序插队）。
            context["_scheduler_priority"] = RECOVERY_TURN_SCHEDULER_PRIORITY
        # ContextVars do not cross SESSION_EXECUTOR threads.  Carry the Ledger
        # deadline only as an ephemeral scheduler field for workflow-scoped
        # Challenge turns; it must never enter message metadata, the turn journal,
        # or chat state. Continuation metadata intentionally has no ``kind``.
        deadline_at_ms = _challenge_deadline_at_ms_for_submit(persisted_message_metadata)
        if deadline_at_ms is not None:
            context["_challenge_task_deadline_at_ms"] = deadline_at_ms
        acceptance_stage = "scheduling_prepare"
        stage_started_at = s._perf_counter()
        s._record_session_turn_scheduled_event(context)
        submit_timing_fields["scheduledSceneLogMs"] = s._elapsed_ms(stage_started_at)
    except Exception as exc:
        release_admit_lock()
        _settle_session_submit_admission_failure(
            session_id=conversation_id,
            turn_id=turn_control.turn_id,
            leases=requested_leases,
            user_message=message,
            exc=exc,
            stage=acceptance_stage,
        )
        raise
    try:
        schedule_started_at = s._perf_counter()
        s._schedule_session_turn(context)
        submit_timing_fields["scheduleSubmitMs"] = s._elapsed_ms(schedule_started_at)
    except Exception as exc:
        _settle_session_submit_admission_failure(
            session_id=conversation_id,
            turn_id=turn_control.turn_id,
            leases=requested_leases,
            user_message=message,
            exc=exc,
            stage="scheduling",
            context=context,
        )
        raise
    # Defer kernel audit after schedule so accept latency is not gated by Kernel I/O.
    kernel_enqueue_started_at = s._perf_counter()
    if deferred_kernel_trace is not None:
        s._enqueue_direct_session_submit_kernel_trace(
            conversation=deferred_kernel_trace.get("conversation") or {},
            agent=deferred_kernel_trace.get("agent") or {},
            turn_id=str(deferred_kernel_trace.get("turnId") or ""),
            message=str(deferred_kernel_trace.get("message") or ""),
            source=str(deferred_kernel_trace.get("source") or ""),
        )
    submit_timing_fields["kernelTraceMs"] = 0
    submit_timing_fields["kernelTraceDeferred"] = True
    submit_timing_fields["kernelTraceEnqueueMs"] = s._elapsed_ms(kernel_enqueue_started_at)
    s._record_session_turn_accepted_event(context, submit_timing_fields)
    if lightweight_response:
        return _accepted_session_turn_payload(
            conversation_id,
            turn_control.turn_id,
            status="running",
            client_submission_id=normalized_client_submission_id,
        )
    detail = s.get_session_detail(conversation_id) or {}
    if include_started_turn_id:
        detail["startedTurnId"] = turn_control.turn_id
    return detail

def _accepted_session_turn_payload(
    session_id: str,
    turn_id: str,
    *,
    status: str = "running",
    client_submission_id: str = "",
) -> dict[str, Any]:
    s = _service()
    payload = {
        "accepted": True,
        "sessionId": str(session_id or "").strip(),
        "turnId": str(turn_id or "").strip(),
        "status": str(status or "running").strip() or "running",
        "acceptedAt": s._now_timestamp(),
    }
    normalized_client_submission_id = str(client_submission_id or "").strip()
    if normalized_client_submission_id:
        payload["clientSubmissionId"] = normalized_client_submission_id
    return payload

def submit_session_message_lightweight(
    session_id: str,
    content: str,
    content_utf8_base64: str = "",
    mental_model_enabled: bool | None = None,
    runtime_status_enabled: bool | None = None,
    turn_status_tail: dict[str, Any] | None = None,
    *,
    client_submission_id: str = "",
    attachment_ids: list[str] | None = None,
    references: list[dict[str, Any]] | None = None,
    turn_mode: str = "",
    write_intent: bool | None = None,
    queue_if_busy: bool = False,
    model_selection: Mapping[str, Any] | None = None,
    trace_context_carrier: Mapping[str, Any] | None = None,
    _continuation_expected: dict[str, Any] | None = None,
    _resume_queue_after_stop: bool = False,
) -> dict[str, Any]:
    """Submit a user message and return the smallest accepted-turn payload."""

    detail = submit_session_message(
        session_id,
        content,
        client_submission_id=client_submission_id,
        content_utf8_base64=content_utf8_base64,
        mental_model_enabled=mental_model_enabled,
        runtime_status_enabled=runtime_status_enabled,
        turn_status_tail=turn_status_tail,
        attachment_ids=attachment_ids,
        references=references,
        turn_mode=turn_mode,
        write_intent=write_intent,
        queue_if_busy=queue_if_busy,
        model_selection=model_selection,
        trace_context_carrier=trace_context_carrier,
        _continuation_expected=_continuation_expected,
        _resume_queue_after_stop=_resume_queue_after_stop,
        include_started_turn_id=True,
        lightweight_response=True,
    )
    return detail

def edit_and_resubmit_session_message(
    session_id: str,
    message_id: str,
    content: str,
    content_utf8_base64: str = "",
    mental_model_enabled: bool | None = None,
    runtime_status_enabled: bool | None = None,
    turn_status_tail: dict[str, Any] | None = None,
    *,
    client_submission_id: str = "",
    turn_mode: str = "",
    write_intent: bool | None = None,
    trace_context_carrier: Mapping[str, Any] | None = None,
    base_message_id: str = "",
    attachment_ids: list[str] | None = None,
) -> dict:
    """Replace a user message, branch at its turn, and start a new turn."""

    return _resubmit_session_user_message(
        session_id,
        message_id,
        content=content,
        content_utf8_base64=content_utf8_base64,
        mental_model_enabled=mental_model_enabled,
        runtime_status_enabled=runtime_status_enabled,
        turn_status_tail=turn_status_tail,
        client_submission_id=client_submission_id,
        turn_mode=turn_mode,
        write_intent=write_intent,
        trace_context_carrier=trace_context_carrier,
        operation="edit",
        base_message_id=base_message_id,
        attachment_ids=attachment_ids,
    )


def regenerate_session_message(
    session_id: str,
    message_id: str,
    mental_model_enabled: bool | None = None,
    runtime_status_enabled: bool | None = None,
    turn_status_tail: dict[str, Any] | None = None,
    *,
    client_submission_id: str = "",
    turn_mode: str = "",
    write_intent: bool | None = None,
    trace_context_carrier: Mapping[str, Any] | None = None,
    base_message_id: str = "",
) -> dict:
    """Rerun a user message after branching at its turn."""

    return _resubmit_session_user_message(
        session_id,
        message_id,
        content="",
        content_utf8_base64="",
        mental_model_enabled=mental_model_enabled,
        runtime_status_enabled=runtime_status_enabled,
        turn_status_tail=turn_status_tail,
        client_submission_id=client_submission_id,
        turn_mode=turn_mode,
        write_intent=write_intent,
        trace_context_carrier=trace_context_carrier,
        operation="regenerate",
        base_message_id=base_message_id,
    )


def _resubmit_session_user_message(
    session_id: str,
    message_id: str,
    *,
    content: str,
    content_utf8_base64: str,
    mental_model_enabled: bool | None,
    runtime_status_enabled: bool | None,
    turn_status_tail: dict[str, Any] | None,
    client_submission_id: str,
    turn_mode: str,
    write_intent: bool | None,
    trace_context_carrier: Mapping[str, Any] | None,
    operation: str,
    base_message_id: str = "",
    attachment_ids: list[str] | None = None,
    _safe_retry_expected: dict[str, Any] | None = None,
) -> dict:
    """Shared edit/regenerate body: truncate from the target user message and rerun it."""

    s = _service()
    lang = s.get_web_language()
    conversation_id = str(session_id or "").strip()
    normalized_trace_context_carrier = _normalize_trace_context_carrier(trace_context_carrier)
    target_message_id = str(message_id or "").strip()
    normalized_base_message_id = str(base_message_id or "").strip()
    normalized_client_submission_id = str(client_submission_id or "").strip()
    is_regenerate = str(operation or "").strip() == "regenerate"
    rerun_request_payload = {
        "operation": operation,
        "messageId": target_message_id,
        "baseMessageId": normalized_base_message_id,
        "content": content,
        "contentUtf8Base64": content_utf8_base64,
        "attachmentIds": list(attachment_ids or []),
        "mentalModelEnabled": mental_model_enabled,
        "runtimeStatusEnabled": runtime_status_enabled,
        "turnStatusTail": turn_status_tail,
        "turnMode": turn_mode,
        "writeIntent": write_intent,
    }
    if _safe_retry_expected is not None:
        rerun_request_payload["safeRetry"] = _safe_retry_expected
    rerun_request_fingerprint = hashlib.sha256(json.dumps(
        rerun_request_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
    rerun_prepared = False
    message = "" if is_regenerate else _resolve_user_message_content(content, content_utf8_base64=content_utf8_base64)
    if not conversation_id:
        raise s.SessionNotFoundError(s.text_for(lang, zh="未找到当前会话。", en="Session not found."))
    if not target_message_id and not normalized_base_message_id:
        raise s.SessionValidationError(
            s.text_for(lang, zh="请选择要重新生成的回答。", en="Choose an answer to regenerate.")
            if is_regenerate
            else s.text_for(lang, zh="请选择要重新编辑的消息。", en="Choose a message to edit.")
        )
    if not is_regenerate and not message and not any(str(item or "").strip() for item in (attachment_ids or [])):
        raise s.SessionValidationError(
            s.text_for(lang, zh="请输入重新发送的消息或图片。", en="Enter the edited message or attach an image before sending.")
        )
    if not is_regenerate:
        s._validate_user_message_not_encoding_replacement(message, lang=lang)

    admit_lock = _session_submit_admit_lock(conversation_id)
    admit_lock.acquire()
    try:
        with (s._CHAT_STATE_LOCK if _safe_retry_expected is not None else nullcontext()):
            if normalized_client_submission_id:
                accepted_events = journal_bridge.load_session_conversation_events_by_correlation(
                    conversation_id, event_type=s.EVENT_USER_MESSAGE,
                    correlation_id=normalized_client_submission_id, project_root=s.PROJECT_ROOT,
                )
                if accepted_events:
                    accepted_metadata = (accepted_events[-1].payload or {}).get("metadata") or {}
                    if accepted_metadata.get("rerunRequestFingerprint") != rerun_request_fingerprint:
                        _raise_submission_identity_conflict(s, lang)
                    detail = s.get_session_detail(conversation_id) or {}
                    return (with_retry_receipt(s, conversation_id, detail, normalized_client_submission_id)
                            if _safe_retry_expected is not None else detail)
            conversation = s.load_session_chat_state(s.PROJECT_ROOT, conversation_id)
            if conversation is None:
                raise s.SessionNotFoundError(s.text_for(lang, zh="未找到当前会话。", en="Session not found."))
            s._ensure_session_mutable(
                conversation_id,
                conversation=conversation,
            )
            if _safe_retry_expected is not None:
                validate_safe_retry(s, conversation_id, conversation, _safe_retry_expected, normalized_base_message_id)
            if _safe_retry_expected is None:
                s._ensure_conversation_workspace_metadata(conversation)

            previous_messages = s._session_ledger_visible_messages(conversation_id)
            if normalized_base_message_id:
                events = s._load_session_conversation_events_cached(conversation_id)
                branch_view = s.analyze_conversation_branches(events)
                target_user_node_id = s.resolve_active_user_node_id(branch_view, normalized_base_message_id)
                if not target_user_node_id:
                    raise s.SessionBusyError(
                        s.text_for(
                            lang,
                            zh="该消息不在当前对话分支上，请刷新后重试。",
                            en="That message is not on the active conversation branch; refresh and try again.",
                        )
                    )
                target_node = branch_view.nodes[target_user_node_id]
                target_index = -1
                for index, item in enumerate(previous_messages):
                    item_metadata = item.get("metadata") if isinstance(item.get("metadata"), dict) else {}
                    item_node_id = str(item.get("nodeId") or "").strip() or str(item_metadata.get("eventId") or "").strip()
                    if item_node_id in {target_user_node_id, target_node.event_id}:
                        target_index = index
                        break
                if target_index < 0:
                    raise s.SessionValidationError(
                        s.text_for(
                            lang,
                            zh="找不到要重新编辑的消息，请刷新后重试。",
                            en="The message to edit was not found; refresh and try again.",
                        )
                    )
            else:
                target_index = s._find_user_message_index_by_api_id(conversation_id, previous_messages, target_message_id)
                if target_index < 0:
                    raise s.SessionValidationError(
                        s.text_for(
                            lang,
                            zh="只能重新生成最新一条用户消息的回答。",
                            en="Only the latest user message answer can be regenerated.",
                        )
                        if is_regenerate
                        else s.text_for(lang, zh="只能重新编辑历史用户消息。", en="Only historical user messages can be edited and resent.")
                    )
                latest_user_index = s._latest_user_message_index(previous_messages)
                if target_index != latest_user_index:
                    latest_message_id = ""
                    if latest_user_index >= 0:
                        latest_message_id = str(previous_messages[latest_user_index].get("id") or "").strip()
                    s._record_session_message_edit_resubmit_rejected_event(
                        conversation_id,
                        target_message_id=target_message_id,
                        reason="not_latest_user_message",
                        latest_message_id=latest_message_id,
                        target_preview=previous_messages[target_index].get("content") or "",
                        operation=operation,
                    )
                    raise s.SessionValidationError(
                        s.text_for(
                            lang,
                            zh="只能重新生成最新一条用户消息的回答。",
                            en="Only the latest user message answer can be regenerated.",
                        )
                        if is_regenerate
                        else s.text_for(lang, zh="只能重新编辑最新一条用户消息。", en="Only the latest user message can be edited and resent.")
                    )

            attachments: list[dict[str, Any]] = []
            session_references: list[dict[str, Any]] = []
            if is_regenerate:
                message = str(previous_messages[target_index].get("content") or "").strip()
                stored_attachments = previous_messages[target_index].get("attachments")
                if isinstance(stored_attachments, list):
                    attachments = s._normalize_message_attachments(stored_attachments)
                stored_references = previous_messages[target_index].get("references")
                if isinstance(stored_references, list):
                    session_references = [
                        *s._normalize_session_references(stored_references),
                        *conversation_references.normalize_knowledge_file_references(stored_references),
                    ]
                if not message and not attachments:
                    raise s.SessionValidationError(
                        s.text_for(
                            lang,
                            zh="找不到可重新生成的用户消息。",
                            en="No user message is available to regenerate.",
                        )
                    )
                s._validate_user_message_not_encoding_replacement(message, lang=lang)
            else:
                edit_image_ids, edit_document_ids = document_attachments.partition_session_attachment_ids(
                    conversation,
                    attachment_ids or [],
                )
                attachments = [
                    *s._resolve_session_image_attachments(
                        conversation_id,
                        edit_image_ids,
                        conversation=conversation,
                    ),
                    *document_attachments._resolve_session_document_attachments(
                        conversation_id,
                        edit_document_ids,
                        conversation=conversation,
                    ),
                ]
                if not message and not attachments:
                    raise s.SessionValidationError(
                        s.text_for(
                            lang,
                            zh="请输入重新发送的消息或图片。",
                            en="Enter the edited message or attach an image before sending.",
                        )
                    )
            skill_command = s.parse_skill_slash_command(message)
            skill_invocation = s._skill_invocation_payload(skill_command) if skill_command is not None else None

            active_task = s._normalize_session_active_task(conversation.get("active_task") or conversation.get("activeTask"))
            if not s._is_task_tool_backed_active_task(active_task):
                active_task = None
            requested_leases = s.infer_chat_turn_leases(
                {
                    "content": message,
                    "mode": turn_mode,
                    "writeIntent": write_intent,
                    "activeTask": active_task,
                }
            )
            lease_decision = s._check_chat_turn_lease_decision(requested_leases)
            if not lease_decision.allowed:
                localized_reason = s._localize_lease_conflict(lease_decision.reason, lang=lang)
                if _safe_retry_expected is not None:
                    raise s.SessionLeaseConflictError(localized_reason)
                s._persist_session_preflight_rejection(
                    conversation,
                    message=message,
                    reason=localized_reason,
                    error_type="resource_lease_conflict",
                    http_status=409,
                    source="conversation.turn.lease_conflict",
                    requested_leases=requested_leases,
                    lease_conflicts=lease_decision.conflicts,
                    lang=lang,
                )
                s.save_session_chat_state(s.PROJECT_ROOT, conversation_id, conversation)
                raise s.SessionLeaseConflictError(localized_reason)

            # Same ownership-based busy semantics as first-submit admission:
            # a rerun must recover past this process's own crashed-turn
            # residue and only block on a live foreign writer.
            if not s._is_session_running(conversation_id) and session_active_work_run_owner_alive(
                s, conversation_id
            ):
                raise _session_still_running_error(s, lang)
            if _safe_retry_expected is not None:
                s._ensure_conversation_workspace_metadata(conversation)
            s._ensure_conversation_agent_metadata(conversation)
            agent_id = str(conversation.get("agent_id") or conversation.get("agentId") or "").strip()
            rerun_agent = s._resolve_active_agent_for_turn(conversation_id, agent_id, lang=lang)
            accepted_prompt_submission_id = normalized_client_submission_id or f"accepted-{uuid.uuid4().hex}"
            accepted_prompt_reference = capture_accepted_prompt_config(
                s, conversation_id, conversation, submission_id=accepted_prompt_submission_id,
            )
            accepted_model_parameters = capture_model_parameters(s, conversation, agent=rerun_agent)
            rerun_agent = pin_agent_model_parameters(rerun_agent, accepted_model_parameters)
            original_entry = dict(previous_messages[target_index])
            history_before_target = previous_messages[:target_index]
            original_metadata = original_entry.get("metadata") if isinstance(original_entry.get("metadata"), dict) else {}
            original_was_slash_skill = isinstance(original_metadata.get("slashSkillCommand"), dict)
            superseded_turn_id = ""
            if s._is_session_running(conversation_id):
                superseded_turn_id = s._supersede_active_session_turn_for_edit(
                    conversation_id,
                    lang=lang,
                    operation=operation,
                )
            turn_control = s._create_session_turn_control(conversation_id)
            active_skill_contract = (
                s._active_skill_contract_from_invocation(skill_invocation, turn_id=turn_control.turn_id)
                if skill_invocation
                else s._active_skill_contract_from_conversation(conversation)
            )
            user_metadata = {}
            user_metadata["rerunRequestFingerprint"] = rerun_request_fingerprint
            if accepted_model_parameters:
                user_metadata["modelParameters"] = dict(accepted_model_parameters)
            if accepted_prompt_reference is not None:
                user_metadata["acceptedPromptConfig"] = dict(accepted_prompt_reference)
            if normalized_client_submission_id:
                user_metadata["clientSubmissionId"] = normalized_client_submission_id
            if skill_invocation:
                user_metadata["slashSkillCommand"] = {
                    "command": skill_invocation.get("command", ""),
                    "skillName": skill_invocation.get("skillName", ""),
                    "skillHash": skill_invocation.get("skillHash", ""),
                }
                if active_skill_contract is not None:
                    conversation["active_skill_contract"] = active_skill_contract
            elif original_was_slash_skill:
                active_skill_contract = None
                conversation.pop("active_skill_contract", None)
                conversation.pop("activeSkillContract", None)
            user_metadata.setdefault("turnId", turn_control.turn_id)
            user_entry = s._make_chat_message(
                "user",
                message,
                metadata=user_metadata,
                attachments=attachments,
                references=session_references,
            )
            conversation.pop("messages", None)
            conversation.pop("last_turn_error", None)
            conversation.pop("lastTurnError", None)
            conversation["last_turn_status"] = "running"
            conversation["updated_at"] = user_entry["timestamp"]
            s.save_session_chat_state(s.PROJECT_ROOT, conversation_id, conversation)
            s._set_session_running(conversation_id, True, turn_id=turn_control.turn_id, leases=requested_leases)
            # Acceptance window (resubmit): the turn is already flagged running
            # here, so any failure before the worker is scheduled (journal lock
            # timeout, disk I/O, ...) must settle the turn exactly like the
            # schedule-failure handler below; otherwise running is never cleared
            # and the session looks stuck until the stale-turn sweeper reaps it.
            acceptance_stage = "work_run_running"
            try:
                s._persist_chat_turn_work_run(
                    session_id=conversation_id,
                    turn_id=turn_control.turn_id,
                    status="running",
                    agent_id=agent_id,
                    leases=requested_leases,
                    user_message=message,
                    started_at=user_entry["timestamp"],
                    updated_at=user_entry["timestamp"],
                )
                acceptance_stage = "branch_rebase_event"
                s._append_session_branch_rebase_event(
                    conversation_id,
                    original_entry,
                    operation=operation,
                    turn_id=turn_control.turn_id,
                    base_message_id=normalized_base_message_id or target_message_id,
                )
            except Exception as exc:
                _settle_session_submit_admission_failure(
                    session_id=conversation_id,
                    turn_id=turn_control.turn_id,
                    leases=requested_leases,
                    user_message=message,
                    exc=exc,
                    stage=acceptance_stage,
                )
                raise
            rerun_prepared = True
    finally:
        if not rerun_prepared:
            admit_lock.release()
    # Acceptance window (resubmit): running is already set, so any failure
    # before the worker is scheduled (journal lock timeout, disk I/O, ...)
    # must settle the turn exactly like the schedule-failure handler below;
    # otherwise running is never cleared and the session looks stuck until
    # the stale-turn sweeper reaps it.
    acceptance_stage = "user_message_journal"
    try:
        user_payload: dict[str, Any] = {
            "content": message,
            "source": "regenerated_user_message" if is_regenerate else "edited_user_message",
            "metadata": user_entry.get("metadata") if isinstance(user_entry.get("metadata"), dict) else user_metadata,
        }
        if attachments:
            user_payload["attachments"] = attachments
        if session_references:
            user_payload["references"] = session_references
        s._append_session_conversation_event(
            conversation_id,
            turn_control.turn_id,
            s.EVENT_USER_MESSAGE,
            status="recorded",
            payload=user_payload,
            source="regenerate_session_message" if is_regenerate else "edit_and_resubmit_session_message",
            correlation_id=normalized_client_submission_id,
        )

        acceptance_stage = "turn_start_projection"
        s._set_session_waiting_live_output(conversation_id, turn_id=turn_control.turn_id)
        if is_regenerate:
            s._record_session_message_regenerate_event(
                conversation_id,
                target_message_id=target_message_id,
                turn_id=turn_control.turn_id,
                truncated_count=max(0, len(previous_messages) - target_index - 1),
                attachment_count=len(attachments),
            )
        else:
            s._record_session_message_edit_resubmit_event(
                conversation_id,
                target_message_id=target_message_id,
                turn_id=turn_control.turn_id,
                truncated_count=max(0, len(previous_messages) - target_index - 1),
                original_content=original_entry.get("content") or "",
                edited_content=message,
            )
        s._record_chat_next_state_signal(
            session_id=conversation_id,
            turn_id=turn_control.turn_id,
            source="user",
            kind="assistant_output_edited",
            polarity="neutral",
            mode="directive",
            related_event_code=(
                "conversation.message_regenerated" if is_regenerate else "conversation.message_edited_resubmitted"
            ),
            summary=(
                s.text_for(
                    lang,
                    zh="用户要求重新生成最新回答，旧 assistant 输出被截断重跑。",
                    en="The user asked to regenerate the latest answer, truncating the previous assistant output.",
                )
                if is_regenerate
                else s.text_for(
                    lang,
                    zh="用户编辑最新消息并重新提交，后续 assistant 输出被截断重跑。",
                    en="The user edited the latest message and resubmitted, truncating later assistant output.",
                )
            ),
            metadata={
                "messageId": target_message_id,
                "truncatedMessageCount": max(0, len(previous_messages) - target_index - 1),
                "originalLength": len(str(original_entry.get("content") or "")),
                "editedLength": len(message),
                "supersededTurnId": superseded_turn_id,
                "regenerated": is_regenerate,
                "preservedAttachmentCount": len(attachments),
            },
        )
        s._record_session_cycle_message(
            conversation_id,
            user_entry,
            event="user_message_regenerated" if is_regenerate else "user_message_edited_resubmitted",
            status="running",
        )
        s._record_session_turn_started_event(
            conversation_id,
            turn_id=turn_control.turn_id,
            leases=requested_leases,
            user_message=message,
            raw_user_message=message,
            user_message_source="raw",
            attachments=attachments,
            trace_context_carrier=normalized_trace_context_carrier,
        )
        s._publish_session_detail_snapshot(conversation_id)

        acceptance_stage = "prompt_resolve"
        effective_user_message, user_message_source = s._resolve_session_user_prompt(
            conversation_id,
            message,
            history_before_target,
            existing_task=active_task,
        )
        edit_document_prompt_block = document_attachments.build_session_document_prompt_block(
            conversation_id,
            attachments,
            lang=lang,
        )
        if edit_document_prompt_block:
            effective_user_message = "\n\n".join(
                part for part in [effective_user_message or message, edit_document_prompt_block] if part
            ).strip()

        acceptance_stage = "context_assembly"
        context = {
            "session_id": conversation_id,
            "turn_id": turn_control.turn_id,
            "turn_control": turn_control,
            "user_message": effective_user_message,
            "raw_user_message": message,
            "raw_user_message_source": "raw",
            "user_message_source": user_message_source,
            "attachments": attachments,
            "session_references": session_references,
            "history_messages": history_before_target,
            "model_parameters": accepted_model_parameters,
            "agent_snapshot": rerun_agent,
            "accepted_prompt_config_ref": accepted_prompt_reference,
            "accepted_prompt_submission_id": accepted_prompt_submission_id,
            "mental_model_enabled": mental_model_enabled,
            "runtime_status_enabled": runtime_status_enabled,
            "turn_status_tail": dict(turn_status_tail) if isinstance(turn_status_tail, dict) else None,
            "active_task": active_task,
            "agent_id": agent_id,
            "skill_invocation": skill_invocation,
            "active_skill_contract": active_skill_contract,
            "llm_slot": s.SESSION_LLM_SLOT_DIALOGUE,
            "trace_context_carrier": dict(normalized_trace_context_carrier),
        }
        acceptance_stage = "scheduling_prepare"
        s._record_session_turn_scheduled_event(context)
    except Exception as exc:
        _settle_session_submit_admission_failure(
            session_id=conversation_id,
            turn_id=turn_control.turn_id,
            leases=requested_leases,
            user_message=message,
            exc=exc,
            stage=acceptance_stage,
        )
        raise
    finally:
        # Keep the admission lock until the accepted user journal marker exists:
        # a concurrent transport retry must replay it, never supersede this turn.
        admit_lock.release()
    try:
        s._schedule_session_turn(context)
    except Exception as exc:
        _settle_session_submit_admission_failure(
            session_id=conversation_id, turn_id=turn_control.turn_id,
            leases=requested_leases, user_message=message, exc=exc, stage="scheduling",
        )
        raise
    detail = s.get_session_detail(conversation_id) or {}
    return (with_retry_receipt(s, conversation_id, detail, normalized_client_submission_id)
            if _safe_retry_expected is not None else detail)

def _resolve_user_message_content(content: str, *, content_utf8_base64: str = "") -> str:
    encoded = str(content_utf8_base64 or "").strip()
    if not encoded:
        return str(content or "").strip()
    try:
        raw = base64.b64decode(encoded, validate=True)
        decoded = raw.decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return str(content or "").strip()
    return decoded.strip()
