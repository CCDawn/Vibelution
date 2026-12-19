"""Session routes for the chat/coding shell."""

from __future__ import annotations

import asyncio
import json
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Header, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.responses import StreamingResponse

from core.web.routes.session_catalog_models import (
    ChatWorkbenchBootstrapResponse,
    SessionActiveResponse,
    SessionBulkDeletePayload,
    SessionBulkDeleteResponse,
    SessionCatalogItem,
    SessionDeleteResponse,
    SessionPinResponse,
    SessionQueryResponse,
)
from core.web.routes.session_detail_models import SessionDetailResponse
from core.web.routes.session_rewind_models import (
    SessionRewindApplyPayload,
    SessionRewindApplyResponse,
    SessionRewindPreviewResponse,
)
from core.web.routes.session_side_models import (
    SessionChatReviewCandidateResponse,
    SessionChildCreateResponse,
    SessionExternalToolApprovalPreviewResponse,
    SessionMessageCurationPayload,
    SessionMessageCurationResponse,
    SessionMessageCurationStateResponse,
    SessionToolApprovalItem,
    SessionToolBundleResponse,
)
from core.web.routes.session_turn_models import (
    SessionAttachmentResponse,
    SessionBudgetParametersPayload,
    SessionBudgetParametersResponse,
    SessionLlmOptionsResponse,
    SessionModelParametersPayload,
    SessionSecretAttachmentResponse,
    SessionTurnCommandResponse,
)
from core.web.services.runtime_scene_service import record_runtime_scene_event
from core.web.services import session_service
from core.web.services.external_agent.session_approval import (
    preview_session_external_task_approval,
    resolve_session_external_task_approval,
)
from core.web.services.session.session_pin_ops import set_chat_session_pinned
from core.web.services.session import document_attachments as session_document_attachments
from core.web.services.session import session_index_stream
from core.web.services.session.image_attachments import (
    LocalAttachmentReadError,
    read_local_attachment_bytes,
)
from core.web.services.session.composer_example_commands import (
    get_composer_starter_commands,
)
from core.web.services.session.prompt_suggestion import (
    PromptSuggestionError,
    generate_prompt_suggestion,
)
from core.web.services.session.tool_approvals import (
    ToolApprovalConflictError,
    ToolApprovalError,
    ToolApprovalNotFoundError,
    grant_session_development_tool_bundle,
    list_tool_approval_requests,
    resolve_tool_approval_request,
)
from core.web.services.session_service import (
    SESSION_USER_IMAGE_MAX_BYTES,
    SessionBusyError,
    SessionChatReviewCandidateExistsError,
    SessionBudgetParametersConflictError,
    SessionIdempotencyConflictError,
    SessionIdempotencyReplayGoneError,
    SessionMessageCurationStateError,
    SessionModelParametersConflictError,
    SessionModelSelectionError,
    SessionNotFoundError,
    SessionRewindConflictError,
    SessionValidationError,
    create_chat_review_candidate_from_session,
    create_chat_session,
    create_child_session,
    bulk_delete_chat_sessions,
    delete_chat_session,
    MAX_BULK_SESSION_IDS,
    edit_and_resubmit_session_message,
    fork_session_from_node,
    get_active_session_summary,
    get_session_budget_parameters_view,
    get_session_detail,
    get_session_turn_item,
    get_session_llm_options,
    get_session_message_curation,
    list_child_sessions,
    list_sessions,
    list_session_queued_turns,
    query_sessions,
    remove_session_queued_turn,
    send_now_session_queued_turn,
    update_session_queued_turn,
    regenerate_session_message,
    retry_session_message,
    request_stop_session_turn,
    resolve_session_image_artifact,
    resolve_session_stream_initial_payload,
    select_chat_session,
    set_session_message_curation,
    store_session_user_image_attachment,
    stream_session_events_async,
    submit_session_guidance,
    submit_session_message,
    submit_session_message_lightweight,
    switch_session_head,
    update_chat_session,
    update_chat_session_title,
    update_session_reasoning_effort,
    update_session_model_parameters,
    update_session_budget_parameters,
    preview_session_rewind,
    apply_session_rewind,
)

router = APIRouter(tags=["sessions"])


def _session_busy_conflict(exc: SessionBusyError) -> HTTPException:
    """Translate SessionBusyError to a 409 that carries the structured code."""
    return HTTPException(
        status_code=409,
        detail=str(exc),
        headers={
            "X-Vibelution-Error-Code": getattr(exc, "code", "") or "session_turn_in_progress",
        },
    )


# Initial session projection can perform filesystem work, so keep it off the
# event loop. Long-lived queue waits use the async subscriber and never occupy
# these workers.


@router.get("/sessions/events", response_class=StreamingResponse)
async def session_index_events() -> StreamingResponse:
    """Global session-index delta stream.

    Registered ahead of `/sessions/{session_id}` so the literal path wins the
    route match. Frames are summary-level only: a session id plus the kind of
    index change. Transcript delivery stays on the per-session stream.
    """
    return StreamingResponse(
        session_index_stream.stream_session_index_events_async(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )
_SESSION_STREAM_EXECUTOR = ThreadPoolExecutor(max_workers=8, thread_name_prefix="session-stream")


def _record_session_attachment_upload_rejected(
    session_id: str,
    *,
    content_length: int,
    received_bytes: int,
    reason: str,
) -> None:
    try:
        record_runtime_scene_event(
            "conversation",
            "attachment_upload",
            "conversation.attachment_upload.rejected",
            message="Session image attachment upload was rejected before storage.",
            level="warning",
            outcome="too_large",
            fields={
                "sessionId": str(session_id or "").strip(),
                "contentLength": max(0, int(content_length or 0)),
                "receivedBytes": max(0, int(received_bytes or 0)),
                "limitBytes": SESSION_USER_IMAGE_MAX_BYTES,
                "reason": str(reason or "").strip(),
            },
            lifecycle=True,
        )
    except Exception:
        return


def _content_length_from_request(request: Request) -> int | None:
    raw = str(request.headers.get("content-length") or "").strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value >= 0 else None


async def _read_session_attachment_payload(session_id: str, request: Request) -> bytes:
    content_length = _content_length_from_request(request)
    if content_length is not None and content_length > SESSION_USER_IMAGE_MAX_BYTES:
        _record_session_attachment_upload_rejected(
            session_id,
            content_length=content_length,
            received_bytes=0,
            reason="content_length_exceeded",
        )
        raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="Image attachment is too large.")

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        if not chunk:
            continue
        total += len(chunk)
        if total > SESSION_USER_IMAGE_MAX_BYTES:
            _record_session_attachment_upload_rejected(
                session_id,
                content_length=content_length or 0,
                received_bytes=total,
                reason="stream_limit_exceeded",
            )
            raise HTTPException(status_code=status.HTTP_413_CONTENT_TOO_LARGE, detail="Image attachment is too large.")
        chunks.append(bytes(chunk))
    return b"".join(chunks)


async def _read_session_attachment_registration(request: Request) -> dict:
    try:
        payload = await request.json()
    except Exception:
        payload = None
    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=422,
            detail="Invalid JSON attachment registration payload.",
        )
    return payload


_SESSION_SECRET_ATTACHMENT_MAX_BODY_BYTES = 64 * 1024


def _session_secret_attachment_error(status_code: int, detail: str) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail=detail,
        headers={"Cache-Control": "no-store"},
    )


def _session_agent_has_personal_assistant_profile(conversation: dict[str, Any]) -> bool:
    agent_id = str(conversation.get("agent_id") or conversation.get("agentId") or "").strip()
    if not agent_id:
        return False
    agent = session_service.get_agent(agent_id, include_archived=True, include_activity=False)
    metadata = agent.get("metadata") if isinstance(agent, dict) else None
    return isinstance(metadata, dict) and bool(metadata.get("personalAssistantProfile"))


async def _read_bounded_session_secret_attachment_body(request: Request) -> bytes:
    content_length = _content_length_from_request(request)
    if content_length is not None and content_length > _SESSION_SECRET_ATTACHMENT_MAX_BODY_BYTES:
        raise _session_secret_attachment_error(
            status.HTTP_413_CONTENT_TOO_LARGE,
            "Private attachment payload is too large.",
        )
    body = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        if len(body) + len(chunk) > _SESSION_SECRET_ATTACHMENT_MAX_BODY_BYTES:
            raise _session_secret_attachment_error(
                status.HTTP_413_CONTENT_TOO_LARGE,
                "Private attachment payload is too large.",
            )
        body.extend(chunk)
    return bytes(body)


def _parse_session_secret_attachment_payload(body: bytes) -> tuple[str, str]:
    """Strictly parse ``{value}`` / ``{value,label}`` without echoing the value.

    Hand-rolled (no Pydantic field validation on the secret value) so no
    validation error can embed the submitted plaintext in a 422 response.
    """

    from core.assistant_runtime import secret_attachments

    def reject() -> HTTPException:
        return _session_secret_attachment_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Invalid private attachment payload.",
        )

    def unique_object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    try:
        payload = json.loads(body, object_pairs_hook=unique_object_pairs)
    except (ValueError, UnicodeError, RecursionError):
        raise reject() from None
    if type(payload) is not dict:
        raise reject()
    if set(payload) not in ({"value"}, {"value", "label"}):
        raise reject()
    value = payload["value"]
    if (
        type(value) is not str
        or not value.strip()
        or len(value) > secret_attachments.SECRET_MAX_VALUE_CHARS
    ):
        raise reject()
    label = ""
    if "label" in payload:
        raw_label = payload["label"]
        if (
            type(raw_label) is not str
            or len(raw_label) > secret_attachments.SECRET_MAX_LABEL_CHARS
            or any(unicodedata.category(char) == "Cc" for char in raw_label)
        ):
            raise reject()
        label = raw_label
    return value, label


def _store_session_attachment_from_local_path(session_id: str, registration: dict) -> dict:
    """Zero-copy registration: read the referenced local file in place.

    The desktop shell resolves the real path of a drag/picker file so the
    bytes never travel through the renderer. Every read failure maps to 4xx
    so the client falls back to the binary upload transparently. The read
    bytes go through the same sniffing/size/whitelist gates as the binary
    upload, so storage behavior is identical.
    """
    local_path = str(registration.get("localPath") or "").strip()
    filename = str(registration.get("filename") or "").strip()
    content_type = str(registration.get("contentType") or "").strip()
    try:
        payload = read_local_attachment_bytes(local_path, max_bytes=SESSION_USER_IMAGE_MAX_BYTES)
    except LocalAttachmentReadError as exc:
        status_code = {
            "not_found": status.HTTP_404_NOT_FOUND,
            "too_large": status.HTTP_413_CONTENT_TOO_LARGE,
        }.get(exc.reason, 422)
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    # Same routing as the binary upload: images are identified by content
    # sniffing; anything else goes to the document store with its own
    # extension/size/payload gates.
    if session_service._sniff_image_extension(payload) or content_type.lower().startswith("image/"):
        return store_session_user_image_attachment(
            session_id,
            payload,
            filename=filename,
            content_type=content_type,
        )
    return session_document_attachments.store_session_user_document_attachment(
        session_id,
        payload,
        filename=filename,
        content_type=content_type,
    )


def _new_client_submission_id() -> str:
    return f"submission-{uuid4().hex}"


class SessionModelSelectionPayload(BaseModel):
    """One-shot per-turn model override (does not change the session default)."""

    modelId: str = ""
    reasoningEffort: str | None = None


class SessionContinuationPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turnId: str = Field(min_length=1, max_length=160, pattern=r"\S", strict=True)
    headId: str = Field(min_length=1, max_length=200, pattern=r"\S", strict=True)
    ledgerSeq: int = Field(ge=1, strict=True)
    agentId: str = Field(min_length=1, max_length=160, pattern=r"\S", strict=True)


class SessionMessagePayload(BaseModel):
    clientSubmissionId: str = Field(default_factory=_new_client_submission_id, max_length=128)
    content: str = ""
    contentUtf8Base64: str = ""
    attachmentIds: list[str] = []
    references: list[dict] = []
    mentalModelEnabled: bool | None = None
    runtimeStatusEnabled: bool | None = None
    turnStatusTail: dict | None = None
    turnMode: str = ""
    writeIntent: bool | None = None
    queueIfBusy: bool = False
    modelSelection: SessionModelSelectionPayload | None = None
    continuation: SessionContinuationPayload | None = None


class SessionMessageEditPayload(SessionMessagePayload):
    messageId: str = ""
    baseMessageId: str = ""


class SessionMessageRegeneratePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    clientSubmissionId: str = Field(default_factory=_new_client_submission_id, max_length=128)
    messageId: str = ""
    baseMessageId: str = ""
    mentalModelEnabled: bool | None = None
    runtimeStatusEnabled: bool | None = None
    turnStatusTail: dict | None = None
    turnMode: str = ""
    writeIntent: bool | None = None


class SessionHeadPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nodeId: str = Field(min_length=1, max_length=200)


class SessionMessageRetryPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    clientSubmissionId: str = Field(min_length=1, max_length=128, pattern=r"\S", strict=True)
    expectedTurnId: str = Field(min_length=1, max_length=160, pattern=r"\S", strict=True)
    expectedHeadId: str = Field(min_length=1, max_length=200, pattern=r"\S", strict=True)
    expectedLedgerSeq: int = Field(ge=1, strict=True)
    expectedAgentId: str = Field(min_length=1, max_length=160, pattern=r"\S", strict=True)
    baseMessageId: str = Field(min_length=1, max_length=200, pattern=r"\S", strict=True)


class SessionRetryReceipt(BaseModel):
    clientSubmissionId: str
    turnId: str
    journalEventId: str
    journalSequence: int


class SessionMessageRetryResponse(SessionCatalogItem):
    retryReceipt: SessionRetryReceipt


class SessionForkPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    nodeId: str = Field(min_length=1, max_length=200)
    scope: str = Field(default="visible_path", max_length=40)


class SessionStopPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # An empty turnId is a real caller: the composer stops a running turn it
    # has no id for yet (its optimistic layer owns the paint while the server
    # owns the live turn). Requiring min_length=1 rejected exactly that
    # request with 422, so pressing stop before acceptance landed did nothing.
    turnId: str = Field(default="", max_length=160)


class SessionGuidancePayload(BaseModel):
    steeredQueuedTurnId: str = Field(default="", max_length=160)
    content: str = ""
    mode: str = "safe"
    # 前端生成的身份，用于把提交时的乐观行和落地的 journal 行对上。
    # 没有它，前端只能靠文本猜测哪一行是回显，重复提交时永远猜不对。
    clientSubmissionId: str = ""
    attachmentIds: list[str] = Field(default_factory=list)
    references: list[dict[str, Any]] = Field(default_factory=list)


class SessionUpdatePayload(BaseModel):
    title: str | None = None
    agentId: str | None = None


class SessionCreatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agentId: str = ""
    title: str = ""


class SessionReasoningEffortPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reasoningEffort: str


class ChildSessionCreatePayload(BaseModel):
    userRequest: str = ""
    taskTitle: str = ""
    splitReason: str = ""
    inheritedFacts: list[str] = []
    relevantFiles: list[str] = []
    relevantLogs: list[str] = []
    constraints: list[str] = []
    excludedContextSummary: str = ""
    autoStart: bool = True
    switchToChild: bool = False
    source: str = "agent_auto_split"
    announceOnParent: bool = True


class SessionToolApprovalDecisionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal[
        "accept",
        "acceptForSession",
        "acceptForSessionTool",
        "acceptAlways",
        "acceptWithActionWindow",
        "decline",
        "cancel",
    ]


class SessionExternalToolApprovalDecisionPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["accept", "decline", "cancel"]
    expected_revision: str = Field(
        min_length=64,
        max_length=64,
        pattern=r"^[0-9a-f]{64}$",
    )


class SessionPromptSuggestionPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    afterTurnId: str = ""


class SessionPromptSuggestionResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    sessionId: str
    turnId: str = ""
    suggestion: str | None = None
    reason: str = ""


class SessionComposerStarterItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    heading: str
    command: str


class SessionComposerExampleResponse(BaseModel):
    model_config = ConfigDict(extra="ignore")

    command: str | None = None
    starters: list[SessionComposerStarterItem] = []


@router.get(
    "/sessions",
    response_model=list[SessionCatalogItem],
    response_model_exclude_unset=True,
)
def sessions() -> list[dict]:
    return list_sessions()


@router.get(
    "/sessions/active",
    response_model=SessionActiveResponse,
    response_model_exclude_unset=True,
)
def active_session() -> dict[str, str]:
    summary = get_active_session_summary() or {}
    return {"activeSessionId": str(summary.get("id") or "").strip()}


@router.get(
    "/sessions/query",
    response_model=SessionQueryResponse,
    response_model_exclude_unset=True,
)
def session_query(
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str = "",
    q: str = "",
    agentId: str = "",
    sessionKind: str = "",
    state: str = "",
    sort: str = "updatedAt_desc",
    teamId: str = "",
) -> dict:
    return query_sessions(
        limit=limit,
        cursor=cursor,
        q=q,
        agent_id=agentId,
        session_kind=sessionKind,
        state=state,
        sort=sort,
        team_id=teamId,
    )


@router.get(
    "/sessions/bootstrap",
    response_model=ChatWorkbenchBootstrapResponse,
    response_model_exclude_unset=True,
)
def session_bootstrap(
    limit: int = Query(default=50, ge=1, le=100),
    cursor: str = "",
    q: str = "",
) -> dict:
    """Return the first-paint chat catalog from one shared projection pass."""

    from core.web.services import conversation_service

    return conversation_service.build_chat_workbench_bootstrap(
        limit=limit,
        cursor=cursor,
        q=q,
    )


@router.post(
    "/sessions",
    status_code=status.HTTP_201_CREATED,
    response_model=SessionCatalogItem,
    response_model_exclude_unset=True,
    responses={
        status.HTTP_409_CONFLICT: {
            "description": "Idempotency-Key was already used for a different session create request."
        },
        status.HTTP_410_GONE: {
            "description": "The session previously created for this Idempotency-Key no longer exists."
        },
    },
)
def session_create(
    request: Request,
    payload: SessionCreatePayload | None = None,
    idempotency_key: str = Header(
        default="",
        alias="Idempotency-Key",
        description="Optional retry key for creating one session; maximum 200 characters.",
    ),
) -> dict:
    prefer = str(request.headers.get("prefer") or "").lower()
    lightweight = "respond-async" in prefer
    idempotency_key = str(idempotency_key or "").strip()
    started_at = time.perf_counter()
    if len(idempotency_key) > 200:
        _record_session_create_request_timing(
            started_at,
            lightweight=lightweight,
            idempotency_enabled=True,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            outcome="rejected",
            error_type="invalid_idempotency_key",
        )
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Idempotency-Key exceeds 200 characters.",
        )
    try:
        result = create_chat_session(
            agent_id=str(payload.agentId or "").strip() if payload is not None else "",
            title=str(payload.title or "").strip() if payload is not None else "",
            lightweight=lightweight,
            idempotency_key=idempotency_key,
        )
    except SessionIdempotencyConflictError as exc:
        _record_session_create_request_timing(
            started_at,
            lightweight=lightweight,
            idempotency_enabled=bool(idempotency_key),
            status_code=status.HTTP_409_CONFLICT,
            outcome="conflict",
            error_type=type(exc).__name__,
        )
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except SessionIdempotencyReplayGoneError as exc:
        _record_session_create_request_timing(
            started_at,
            lightweight=lightweight,
            idempotency_enabled=bool(idempotency_key),
            status_code=status.HTTP_410_GONE,
            outcome="gone",
            error_type=type(exc).__name__,
        )
        raise HTTPException(status_code=status.HTTP_410_GONE, detail=str(exc)) from exc
    except Exception as exc:
        _record_session_create_request_timing(
            started_at,
            lightweight=lightweight,
            idempotency_enabled=bool(idempotency_key),
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            outcome="failed",
            error_type=type(exc).__name__,
        )
        raise
    _record_session_create_request_timing(
        started_at,
        lightweight=lightweight,
        idempotency_enabled=bool(idempotency_key),
        status_code=status.HTTP_201_CREATED,
        outcome="succeeded",
        session_id=str(result.get("id") or ""),
    )
    return result


def _record_session_create_request_timing(
    started_at: float,
    *,
    lightweight: bool,
    idempotency_enabled: bool,
    status_code: int,
    outcome: str,
    session_id: str = "",
    error_type: str = "",
) -> None:
    fields: dict[str, object] = {
        "durationMs": max(0, int((time.perf_counter() - started_at) * 1000)),
        "lightweight": bool(lightweight),
        "idempotencyEnabled": bool(idempotency_enabled),
        "statusCode": int(status_code),
    }
    if session_id:
        fields["sessionId"] = session_id[:160]
    if error_type:
        fields["errorType"] = str(error_type)[:80]
    try:
        record_runtime_scene_event(
            "conversation",
            "session_lifecycle",
            "conversation.session.create.request",
            level="warning" if outcome not in {"succeeded"} else "info",
            outcome=outcome,
            message="Session create HTTP request timing.",
            fields=fields,
            lifecycle=True,
        )
    except Exception:
        pass


@router.get(
    "/sessions/{session_id}",
    response_model=SessionDetailResponse,
    response_model_exclude_unset=True,
)
def session_detail(
    session_id: str,
    messageLimit: int = Query(default=0, ge=0, le=200),
    beforeMessageIndex: int = Query(default=0, ge=0),
    transcriptScope: str = Query(default="all"),
    includeSecondary: bool = Query(default=True),
    secondaryOnly: bool = False,
) -> dict:
    detail = get_session_detail(
        session_id,
        message_limit=messageLimit,
        before_message_index=beforeMessageIndex,
        transcript_scope=transcriptScope,
        include_secondary=includeSecondary,
        secondary_only=secondaryOnly,
    )
    if detail is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return detail


@router.get(
    "/sessions/{session_id}/llm-options",
    response_model=SessionLlmOptionsResponse,
    response_model_exclude_unset=True,
)
def session_llm_options(session_id: str) -> dict:
    try:
        return get_session_llm_options(session_id)
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch(
    "/sessions/{session_id}/reasoning-effort",
    response_model=SessionLlmOptionsResponse,
    response_model_exclude_unset=True,
)
def session_reasoning_effort_update(session_id: str, payload: SessionReasoningEffortPayload) -> dict:
    try:
        return update_session_reasoning_effort(
            session_id,
            reasoning_effort=payload.reasoningEffort,
        )
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch(
    "/sessions/{session_id}/model-parameters",
    response_model=SessionLlmOptionsResponse,
    response_model_exclude_unset=True,
)
def session_model_parameters_update(
    session_id: str,
    payload: SessionModelParametersPayload,
) -> dict:
    try:
        return update_session_model_parameters(
            session_id,
            expected_agent_id=payload.expectedAgentId,
            expected_model_ref=payload.expectedModelRef,
            expected_config_revision=payload.expectedConfigRevision,
            context_window=payload.contextWindow,
            reasoning_effort=payload.reasoningEffort,
        )
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionModelParametersConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get(
    "/sessions/{session_id}/budget-parameters",
    response_model=SessionBudgetParametersResponse,
)
def session_budget_parameters_get(session_id: str) -> dict:
    try:
        return get_session_budget_parameters_view(session_id)
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch(
    "/sessions/{session_id}/budget-parameters",
    response_model=SessionBudgetParametersResponse,
)
def session_budget_parameters_update(
    session_id: str,
    payload: SessionBudgetParametersPayload,
) -> dict:
    provided = payload.model_dump(exclude_unset=True)
    field_kwargs = {}
    if "maxCallsPerTurn" in provided:
        field_kwargs["max_calls_per_turn"] = provided["maxCallsPerTurn"]
    try:
        return update_session_budget_parameters(
            session_id,
            expected_revision=payload.revision,
            **field_kwargs,
        )
    except SessionBudgetParametersConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/sessions/{session_id}/pin",
    response_model=SessionPinResponse,
    response_model_exclude_unset=True,
)
def session_pin(session_id: str) -> dict:
    try:
        return set_chat_session_pinned(session_id, pinned=True)
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/sessions/{session_id}/unpin",
    response_model=SessionPinResponse,
    response_model_exclude_unset=True,
)
def session_unpin(session_id: str) -> dict:
    try:
        return set_chat_session_pinned(session_id, pinned=False)
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/sessions/{session_id}/select",
    response_model=SessionCatalogItem,
    response_model_exclude_unset=True,
)
def session_select(session_id: str, request: Request) -> dict:
    try:
        prefer = str(request.headers.get("prefer") or "").lower()
        lightweight = "respond-async" in prefer
        return select_chat_session(session_id, lightweight=lightweight)
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get(
    "/sessions/{session_id}/child-sessions",
    response_model=list[SessionCatalogItem],
    response_model_exclude_unset=True,
)
def session_child_sessions(session_id: str) -> list[dict]:
    return list_child_sessions(session_id)


@router.post(
    "/sessions/{session_id}/child-sessions",
    status_code=status.HTTP_201_CREATED,
    response_model=SessionChildCreateResponse,
    response_model_exclude_unset=True,
)
def session_create_child_session(session_id: str, payload: ChildSessionCreatePayload) -> dict:
    try:
        return create_child_session(
            session_id,
            user_request=payload.userRequest,
            task_title=payload.taskTitle,
            split_reason=payload.splitReason,
            inherited_facts=payload.inheritedFacts,
            relevant_files=payload.relevantFiles,
            relevant_logs=payload.relevantLogs,
            constraints=payload.constraints,
            excluded_context_summary=payload.excludedContextSummary,
            auto_start=payload.autoStart,
            switch_to_child=payload.switchToChild,
            source=payload.source,
            announce_on_parent=payload.announceOnParent,
        )
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.patch(
    "/sessions/{session_id}",
    response_model=SessionCatalogItem,
    response_model_exclude_unset=True,
)
def session_update(session_id: str, payload: SessionUpdatePayload) -> dict:
    try:
        if payload.agentId is not None:
            return update_chat_session(
                session_id,
                title=payload.title,
                agent_id=payload.agentId,
            )
        return update_chat_session_title(session_id, payload.title or "")
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.delete(
    "/sessions/{session_id}",
    response_model=SessionDeleteResponse,
    response_model_exclude_unset=True,
)
def session_delete(session_id: str) -> dict:
    try:
        return delete_chat_session(session_id)
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/sessions/bulk-delete",
    response_model=SessionBulkDeleteResponse,
    response_model_exclude_unset=True,
)
def sessions_bulk_delete(payload: SessionBulkDeletePayload) -> dict:
    if len(payload.sessionIds) > MAX_BULK_SESSION_IDS:
        raise HTTPException(
            status_code=400,
            detail=f"Bulk session remove accepts at most {MAX_BULK_SESSION_IDS} session ids.",
        )
    try:
        return bulk_delete_chat_sessions(payload.sessionIds)
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/sessions/{session_id}/events", response_class=StreamingResponse)
async def session_events(
    session_id: str,
    initial: str = Query("light"),
    request: Request = None,
) -> StreamingResponse:
    raw_last_event_id = request.headers.get("last-event-id") if request is not None else None
    try:
        last_event_id = session_service.parse_session_stream_last_event_id(raw_last_event_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    try:
        initial_mode, detail, initial_state = await asyncio.get_running_loop().run_in_executor(
            _SESSION_STREAM_EXECUTOR,
            resolve_session_stream_initial_payload,
            session_id,
            initial,
        )
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Session not found") from exc
    return StreamingResponse(
        stream_session_events_async(
            session_id,
            initial_detail=detail,
            initial=initial_mode,
            initial_state=initial_state,
            last_event_id=last_event_id,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )


@router.get("/sessions/{session_id}/artifacts/{artifact_id}", response_class=FileResponse)
def session_image_artifact(
    session_id: str,
    artifact_id: str,
    download: bool = Query(default=False),
) -> FileResponse:
    try:
        path, content_type = resolve_session_image_artifact(session_id, artifact_id)
    except FileNotFoundError:
        # Document artifacts live beside images in the session workspace;
        # fall through to the document resolver before giving up.
        try:
            path, content_type = session_document_attachments.resolve_session_document_artifact(
                session_id,
                artifact_id,
            )
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="Session artifact not found") from exc
    filename = path.name if download else None
    return FileResponse(path, media_type=content_type, filename=filename)


@router.post(
    "/sessions/{session_id}/prompt-suggestion",
    response_model=SessionPromptSuggestionResponse,
    response_model_exclude_unset=True,
)
def session_prompt_suggestion(
    session_id: str,
    payload: SessionPromptSuggestionPayload,
) -> dict:
    try:
        result = generate_prompt_suggestion(session_id, after_turn_id=payload.afterTurnId)
    except PromptSuggestionError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"sessionId": session_id, **result}


def _composer_starters_for_detail(detail: dict | None) -> list[dict[str, str]]:
    agent_id = ""
    if isinstance(detail, dict):
        agent_id = str(detail.get("agentId") or "").strip()
    if agent_id:
        try:
            from core.web.services.financial_assistant_service import (
                composer_starters_for_agent,
            )

            specialized = composer_starters_for_agent(agent_id)
        except Exception:
            specialized = None
        if specialized:
            return specialized
        # A personal profile changes only empty-composer copy. Native admission,
        # queue, transcript and ordinary coding/finance starters remain intact.
        from core.web.services.personal_assistant_service import (
            composer_starters_for_agent as personal_starters,
        )
        specialized = personal_starters(agent_id, str((detail or {}).get("id") or ""))
        if specialized:
            return specialized
    return get_composer_starter_commands(session_service.PROJECT_ROOT)


@router.get(
    "/sessions/{session_id}/composer-example",
    response_model=SessionComposerExampleResponse,
    response_model_exclude_unset=True,
)
def session_composer_example(session_id: str) -> dict:
    try:
        detail = get_session_detail(session_id, message_limit=0, transcript_scope="none")
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if detail is None:
        raise HTTPException(status_code=404, detail="Session not found")
    starters = _composer_starters_for_detail(detail)
    return {
        "command": starters[0]["command"] if starters else None,
        "starters": starters,
    }


@router.post(
    "/sessions/{session_id}/attachments",
    status_code=status.HTTP_201_CREATED,
    response_model=SessionAttachmentResponse,
    response_model_exclude_unset=True,
)
async def session_upload_attachment(session_id: str, request: Request) -> dict:
    content_type = str(request.headers.get("content-type") or "").strip()
    filename = str(request.headers.get("x-vibelution-filename") or "").strip()
    try:
        if content_type.lower().startswith("application/json"):
            # Zero-copy registration variant: the desktop shell references a
            # real local path and the backend reads the file in place. Any
            # failure answers 4xx so the client falls back to the binary
            # upload transparently.
            registration = await _read_session_attachment_registration(request)
            return _store_session_attachment_from_local_path(session_id, registration)
        payload = await _read_session_attachment_payload(session_id, request)
        # Images are identified by content sniffing; anything that does not
        # sniff as png/jpeg/webp goes to the document store, which enforces
        # its own extension/size/payload gates.
        if session_service._sniff_image_extension(payload) or content_type.lower().startswith("image/"):
            return store_session_user_image_attachment(
                session_id,
                payload,
                filename=filename,
                content_type=content_type,
            )
        return session_document_attachments.store_session_user_document_attachment(
            session_id,
            payload,
            filename=filename,
            content_type=content_type,
        )
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/sessions/{session_id}/attachments/secret",
    status_code=status.HTTP_201_CREATED,
    response_model=SessionSecretAttachmentResponse,
    response_model_exclude_unset=True,
)
async def session_upload_secret_attachment(
    session_id: str,
    request: Request,
    response: Response,
) -> dict:
    """Stage one personal-assistant privacy attachment in process memory.

    Only personal-assistant sessions may call this endpoint. The plaintext goes
    straight into the in-process secret store and never appears in the response,
    logs, events, errors, or session state; only the one-shot ``sec_`` token and
    value-free metadata return.
    """

    response.headers["Cache-Control"] = "no-store"
    try:
        conversation = session_service._ensure_session_mutable(session_id)
    except SessionNotFoundError as exc:
        raise _session_secret_attachment_error(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except SessionValidationError as exc:
        raise _session_secret_attachment_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            str(exc),
        ) from exc
    if not _session_agent_has_personal_assistant_profile(conversation):
        raise _session_secret_attachment_error(
            status.HTTP_403_FORBIDDEN,
            "Private attachments are only available for personal assistant sessions.",
        )
    body = await _read_bounded_session_secret_attachment_body(request)
    value, label = _parse_session_secret_attachment_payload(body)

    from core.assistant_runtime import secret_attachments

    try:
        token = secret_attachments.issue_secret_attachment(value, "secret", label=label)
    except ValueError:
        raise _session_secret_attachment_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Invalid private attachment payload.",
        ) from None
    metadata = secret_attachments.secret_attachment_metadata(token) or {}
    result: dict[str, str] = {"attachmentId": token, "kind": "user_secret"}
    if metadata.get("label"):
        result["label"] = metadata["label"]
    return result


@router.post(
    "/sessions/{session_id}/messages",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=SessionTurnCommandResponse,
    response_model_exclude_unset=True,
)
def session_submit_message(session_id: str, payload: SessionMessagePayload, request: Request) -> dict:
    # 共有语义走单一契约层，wire 字段名仍由本入口保留。
    from core.chat.submit_command_contract import SubmitCommandError, from_platform_payload, validate_submit_command
    try:
        validate_submit_command(from_platform_payload(payload))
    except SubmitCommandError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    client_submission_id = str(payload.clientSubmissionId or "").strip() or _new_client_submission_id()
    model_selection = payload.modelSelection.model_dump() if payload.modelSelection is not None else None
    continuation = payload.continuation.model_dump() if payload.continuation is not None else None
    try:
        if "respond-async" in str(request.headers.get("prefer") or "").lower():
            return submit_session_message_lightweight(
                session_id,
                payload.content,
                client_submission_id=client_submission_id,
                content_utf8_base64=payload.contentUtf8Base64,
                attachment_ids=payload.attachmentIds,
                references=payload.references,
                mental_model_enabled=payload.mentalModelEnabled,
                runtime_status_enabled=payload.runtimeStatusEnabled,
                turn_status_tail=payload.turnStatusTail if isinstance(payload.turnStatusTail, dict) else None,
                turn_mode=payload.turnMode,
                write_intent=payload.writeIntent,
                queue_if_busy=payload.queueIfBusy,
                model_selection=model_selection,
                _continuation_expected=continuation,
                _resume_queue_after_stop=True,
            )
        return submit_session_message(
            session_id,
            payload.content,
            client_submission_id=client_submission_id,
            content_utf8_base64=payload.contentUtf8Base64,
            attachment_ids=payload.attachmentIds,
            references=payload.references,
            mental_model_enabled=payload.mentalModelEnabled,
            runtime_status_enabled=payload.runtimeStatusEnabled,
            turn_status_tail=payload.turnStatusTail if isinstance(payload.turnStatusTail, dict) else None,
            turn_mode=payload.turnMode,
            write_intent=payload.writeIntent,
            queue_if_busy=payload.queueIfBusy,
            model_selection=model_selection,
            _continuation_expected=continuation,
            _resume_queue_after_stop=True,
        )
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionModelSelectionError as exc:
        # Documented 400: the caller pinned a model outside the session
        # llm-options list; distinct from the generic 422 payload shape error.
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except SessionBusyError as exc:
        raise _session_busy_conflict(exc) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


class SessionQueuedTurnUpdatePayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content: str | None = None
    position: int | None = Field(default=None, ge=1)
    status: Literal["paused", "queued"] | None = None


class SessionQueuedTurnAttachmentResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    artifactId: str
    filename: str | None = None
    contentType: str | None = None
    imageUrl: str | None = None
    sizeBytes: int | None = None


class SessionQueuedTurnReferenceResponse(BaseModel):
    """Open reference object; reference kinds add their own fields over time."""

    model_config = ConfigDict(extra="allow")


class SessionQueuedTurnModelSelectionResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    modelId: str
    reasoningEffort: str | None = None


class SessionQueuedTurnResponse(BaseModel):
    """One public queue row, preserving extra runtime-notice fields."""

    model_config = ConfigDict(extra="allow")

    id: str
    position: int
    kind: str = "user"
    status: str = "queued"
    content: str = ""
    sendNow: bool | None = None
    attachments: list[SessionQueuedTurnAttachmentResponse] = Field(default_factory=list)
    references: list[SessionQueuedTurnReferenceResponse] = Field(default_factory=list)
    lastError: str | None = None
    clientSubmissionId: str | None = None
    mentalModelEnabled: bool | None = None
    runtimeStatusEnabled: bool | None = None
    turnMode: str | None = None
    writeIntent: bool | None = None
    modelSelection: SessionQueuedTurnModelSelectionResponse | None = None
    createdAt: str | None = None
    updatedAt: str | None = None
    branchGeneration: int | None = None


class SessionQueuedTurnsResponse(BaseModel):
    model_config = ConfigDict(extra="allow")

    queuedTurns: list[SessionQueuedTurnResponse]


class SessionQueuedTurnSendNowResponse(SessionQueuedTurnsResponse):
    stopRequested: bool


@router.get(
    "/sessions/{session_id}/queued-turns",
    response_model=SessionQueuedTurnsResponse,
    response_model_exclude_unset=True,
)
def session_list_queued_turns(session_id: str) -> dict:
    return {"queuedTurns": list_session_queued_turns(session_id)}


@router.patch(
    "/sessions/{session_id}/queued-turns/{queued_turn_id}",
    response_model=SessionQueuedTurnsResponse,
    response_model_exclude_unset=True,
)
def session_update_queued_turn(
    session_id: str,
    queued_turn_id: str,
    payload: SessionQueuedTurnUpdatePayload,
) -> dict:
    try:
        rows = update_session_queued_turn(
            session_id,
            queued_turn_id,
            content=payload.content,
            position=payload.position,
            status=payload.status,
        )
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"queuedTurns": rows}


@router.delete(
    "/sessions/{session_id}/queued-turns/{queued_turn_id}",
    response_model=SessionQueuedTurnsResponse,
    response_model_exclude_unset=True,
)
def session_remove_queued_turn(session_id: str, queued_turn_id: str) -> dict:
    try:
        rows = remove_session_queued_turn(session_id, queued_turn_id)
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionBusyError as exc:
        # Same contract as send-now: a row inside its claim->submit window is
        # temporarily untouchable, not missing (404) or invalid (422).
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"queuedTurns": rows}


class SessionQueuedTurnSendNowPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Identity of the running turn the caller saw; a mismatch (the turn
    # settled or was replaced meanwhile) rejects the stop so the promotion
    # rolls back instead of interrupting an unrelated newer turn.
    expectedTurnId: str | None = None


@router.post(
    "/sessions/{session_id}/queued-turns/{queued_turn_id}/send-now",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=SessionQueuedTurnSendNowResponse,
    response_model_exclude_unset=True,
)
def session_send_now_queued_turn(
    session_id: str,
    queued_turn_id: str,
    payload: SessionQueuedTurnSendNowPayload,
) -> dict:
    try:
        result = send_now_session_queued_turn(
            session_id,
            queued_turn_id,
            expected_turn_id=payload.expectedTurnId or "",
        )
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"queuedTurns": result["queuedTurns"], "stopRequested": bool(result["stopRequested"])}


@router.post(
    "/sessions/{session_id}/messages/edit-resubmit",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=SessionCatalogItem,
    response_model_exclude_unset=True,
)
def session_edit_resubmit_message(session_id: str, payload: SessionMessageEditPayload) -> dict:
    client_submission_id = str(payload.clientSubmissionId or "").strip() or _new_client_submission_id()
    try:
        return edit_and_resubmit_session_message(
            session_id,
            payload.messageId,
            payload.content,
            client_submission_id=client_submission_id,
            content_utf8_base64=payload.contentUtf8Base64,
            mental_model_enabled=payload.mentalModelEnabled,
            runtime_status_enabled=payload.runtimeStatusEnabled,
            turn_status_tail=payload.turnStatusTail if isinstance(payload.turnStatusTail, dict) else None,
            turn_mode=payload.turnMode,
            write_intent=payload.writeIntent,
            base_message_id=payload.baseMessageId,
            attachment_ids=payload.attachmentIds,
        )
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionBusyError as exc:
        raise _session_busy_conflict(exc) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/sessions/{session_id}/messages/regenerate",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=SessionCatalogItem,
    response_model_exclude_unset=True,
)
def session_regenerate_message(session_id: str, payload: SessionMessageRegeneratePayload) -> dict:
    client_submission_id = str(payload.clientSubmissionId or "").strip() or _new_client_submission_id()
    try:
        return regenerate_session_message(
            session_id,
            payload.messageId,
            client_submission_id=client_submission_id,
            mental_model_enabled=payload.mentalModelEnabled,
            runtime_status_enabled=payload.runtimeStatusEnabled,
            turn_status_tail=payload.turnStatusTail if isinstance(payload.turnStatusTail, dict) else None,
            turn_mode=payload.turnMode,
            write_intent=payload.writeIntent,
            base_message_id=payload.baseMessageId,
        )
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionBusyError as exc:
        raise _session_busy_conflict(exc) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/sessions/{session_id}/messages/retry",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=SessionMessageRetryResponse,
    response_model_exclude_unset=True,
)
def session_retry_message(session_id: str, payload: SessionMessageRetryPayload) -> dict:
    try:
        return retry_session_message(
            session_id, client_submission_id=payload.clientSubmissionId,
            expected_turn_id=payload.expectedTurnId, expected_head_id=payload.expectedHeadId,
            expected_ledger_seq=payload.expectedLedgerSeq, expected_agent_id=payload.expectedAgentId,
            base_message_id=payload.baseMessageId,
        )
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionBusyError as exc:
        raise _session_busy_conflict(exc) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/sessions/{session_id}/head",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=SessionCatalogItem,
    response_model_exclude_unset=True,
)
def session_switch_head(session_id: str, payload: SessionHeadPayload) -> dict:
    try:
        return switch_session_head(session_id, payload.nodeId)
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/sessions/{session_id}/fork",
    status_code=status.HTTP_201_CREATED,
    response_model=SessionCatalogItem,
    response_model_exclude_unset=True,
)
def session_fork_from_node(session_id: str, payload: SessionForkPayload) -> dict:
    try:
        return fork_session_from_node(session_id, payload.nodeId, scope=payload.scope)
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get(
    "/sessions/{session_id}/rewind/{turn_id}",
    response_model=SessionRewindPreviewResponse,
    response_model_exclude_unset=True,
)
def session_rewind_preview(session_id: str, turn_id: str) -> dict:
    try:
        preview = preview_session_rewind(session_id, turn_id)
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if preview is None:
        raise HTTPException(
            status_code=404,
            detail="该轮次没有可回退的文件检查点。",
        )
    return preview


@router.post(
    "/sessions/{session_id}/rewind",
    response_model=SessionRewindApplyResponse,
    response_model_exclude_unset=True,
)
def session_rewind_apply(session_id: str, payload: SessionRewindApplyPayload) -> dict:
    try:
        return apply_session_rewind(
            session_id,
            payload.turnId,
            force=payload.force,
        )
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except SessionRewindConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "message": str(exc),
                "unsafeFiles": list(exc.unsafe_files),
            },
        ) from exc


@router.get(
    "/sessions/{session_id}/turns/{turn_id}/items/{item_id}",
)
def session_turn_item(session_id: str, turn_id: str, item_id: str) -> dict:
    """Return one turn item at full length for a collapsed-body reader."""

    item = get_session_turn_item(session_id, turn_id, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Turn item not found")
    return {"item": item}

@router.post(
    "/sessions/{session_id}/stop",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=SessionCatalogItem,
    response_model_exclude_unset=True,
)
def session_stop_turn(session_id: str, payload: SessionStopPayload) -> dict:
    try:
        ack = request_stop_session_turn(
            session_id,
            expected_turn_id=payload.turnId,
            fast_ack=True,
            freeze_queue=True,
        )
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return ack


@router.get(
    "/sessions/{session_id}/tool-approvals",
    response_model=list[SessionToolApprovalItem],
    response_model_exclude_unset=True,
)
def session_tool_approvals(
    session_id: str,
    approval_status: str = Query("", alias="status"),
) -> list[dict]:
    try:
        return list_tool_approval_requests(session_id, status=approval_status)
    except ToolApprovalError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/sessions/{session_id}/tool-approvals/{request_id}/decision",
    response_model=SessionToolApprovalItem,
    response_model_exclude_unset=True,
)
def session_resolve_tool_approval(
    session_id: str,
    request_id: str,
    payload: SessionToolApprovalDecisionPayload,
) -> dict:
    try:
        return resolve_tool_approval_request(
            session_id,
            request_id,
            decision=payload.decision,
        )
    except ToolApprovalNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ToolApprovalConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ToolApprovalError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get(
    "/sessions/{session_id}/tool-approvals/{request_id}/external-preview",
    response_model=SessionExternalToolApprovalPreviewResponse,
    response_model_exclude_unset=True,
)
def session_external_tool_approval_preview(
    session_id: str,
    request_id: str,
    response: Response,
) -> dict:
    try:
        response.headers["Cache-Control"] = "no-store"
        return preview_session_external_task_approval(
            session_id=session_id,
            request_id=request_id,
        )
    except ToolApprovalNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ToolApprovalConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ToolApprovalError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/sessions/{session_id}/tool-approvals/{request_id}/external-decision",
    response_model=SessionToolApprovalItem,
    response_model_exclude_unset=True,
)
def session_resolve_external_tool_approval(
    session_id: str,
    request_id: str,
    payload: SessionExternalToolApprovalDecisionPayload,
    response: Response,
) -> dict:
    try:
        response.headers["Cache-Control"] = "no-store"
        return resolve_session_external_task_approval(
            session_id=session_id,
            request_id=request_id,
            decision=payload.decision,
            expected_revision=payload.expected_revision,
        )
    except ToolApprovalNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ToolApprovalConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ToolApprovalError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/sessions/{session_id}/tool-approvals/{request_id}/trust-development-session",
    response_model=SessionToolBundleResponse,
    response_model_exclude_unset=True,
)
def session_trust_development_tools(session_id: str, request_id: str) -> dict:
    """b3 one-click: trust the execute/write development tools for this session."""
    try:
        return grant_session_development_tool_bundle(session_id, request_id)
    except ToolApprovalNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ToolApprovalConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ToolApprovalError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/sessions/{session_id}/guidance",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=SessionCatalogItem,
    response_model_exclude_unset=True,
)
def session_submit_guidance(session_id: str, payload: SessionGuidancePayload) -> dict:
    try:
        return submit_session_guidance(
            session_id,
            payload.content,
            mode=payload.mode,
            attachment_ids=payload.attachmentIds,
            references=payload.references,
            steered_queued_turn_id=payload.steeredQueuedTurnId,
            client_submission_id=payload.clientSubmissionId,
        )
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/sessions/{session_id}/chat-review-candidate",
    status_code=status.HTTP_201_CREATED,
    response_model=SessionChatReviewCandidateResponse,
    response_model_exclude_unset=True,
)
def session_create_chat_review_candidate(session_id: str) -> dict:
    try:
        return create_chat_review_candidate_from_session(session_id)
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (SessionBusyError, SessionChatReviewCandidateExistsError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/sessions/{session_id}/messages/{message_id}/curation",
    status_code=status.HTTP_200_OK,
    response_model=SessionMessageCurationResponse,
    response_model_exclude_unset=True,
)
def session_set_message_curation(session_id: str, message_id: str, payload: SessionMessageCurationPayload) -> dict:
    try:
        return set_session_message_curation(session_id, message_id, action=payload.action)
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SessionMessageCurationStateError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except SessionValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get(
    "/sessions/{session_id}/curation",
    status_code=status.HTTP_200_OK,
    response_model=SessionMessageCurationStateResponse,
    response_model_exclude_unset=True,
)
def session_message_curation_state(session_id: str) -> dict:
    try:
        return get_session_message_curation(session_id)
    except SessionNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
