"""Hidden independent Sessions bound to one preformal candidate review.

A preformal review room carries a ``PreformalCandidateReviewScopeV1`` instead
of a ``WorkflowDiscussionScopeV1``. Its speakers use a hidden independent
discussion Session rather than an Agent's long-lived direct Session, because a
group round must not overwrite the direct conversation history. The resolver
accepts legacy hidden Child Sessions by their exact scope binding, never
falls back to ``directSessionId`` or an unbound ordinary Session, and creates
new discussion Sessions as ordinary hidden Sessions.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from core.research.workflow.contracts._validation import ContractValidationError
from core.research.workflow.contracts.discussion_scope import (
    PREFORMAL_CANDIDATE_REVIEW_SCOPE_KIND,
    PreformalCandidateReviewScopeV1,
    session_scope_key,
)
SESSION_SOURCE = "challenge_preformal_review_session"


class PreformalReviewSessionError(RuntimeError):
    """Raised when a preformal review Session cannot be resolved safely."""


def resolve_preformal_review_session(
    team_id: str,
    *,
    discussion_scope: PreformalCandidateReviewScopeV1 | Mapping[str, Any],
    agent_id: str,
    role_key: str = "",
    role_label: str = "",
    created_from_task_id: str = "",
    bound_session_id: str = "",
) -> dict[str, Any]:
    """Return the one hidden Session bound to this room scope and Agent.

    ``bound_session_id`` is the participant Session the caller read from the
    room; it is reused only when its canonical detail is a hidden independent
    discussion Session (or a legacy hidden Child Session) carrying this exact
    scope binding. Anything else creates a fresh hidden independent Session,
    and a direct or unbound Session is never returned.
    """

    scope = _normalize_scope(discussion_scope)
    normalized_team_id = _text(team_id)
    normalized_agent_id = _text(agent_id)
    if not normalized_agent_id:
        raise PreformalReviewSessionError("preformal review session requires an agentId")
    if scope.teamId != normalized_team_id:
        raise PreformalReviewSessionError(
            "preformal review scope does not match the meeting team"
        )
    normalized_role_key = _text(role_key, limit=80)
    normalized_role_label = _text(role_label, limit=80)

    session_scope = session_scope_key(scope, normalized_agent_id)
    existing_id = _text(bound_session_id)
    if existing_id:
        detail = _service().session_service.get_session_detail(existing_id)
        if _discussion_detail_matches_scope(
            detail,
            scope=scope,
            agent_id=normalized_agent_id,
        ):
            return _result_payload(
                scope=scope,
                session_id=existing_id,
                detail=detail,
                agent_id=normalized_agent_id,
                role_key=normalized_role_key,
                session_scope=session_scope,
                created=False,
            )

    title = _discussion_session_title(scope, normalized_role_label)
    created_at = _service().utc_now_iso()
    binding = {
        "teamId": normalized_team_id,
        "agentId": normalized_agent_id,
        "roleKey": normalized_role_key,
        "roleLabel": normalized_role_label,
        "attempt": 1,
        "retryOfSessionId": "",
        "createdFromTaskId": _text(created_from_task_id),
        "createdAt": created_at,
        "selectionId": scope.selectionId,
        "candidateId": scope.candidateId,
        "discussionScope": scope.to_dict(),
        "discussionScopeHash": scope.scope_hash,
    }
    s = _service()
    session = s.session_service.create_chat_session(
        agent_id=normalized_agent_id,
        title=title,
        created_by=SESSION_SOURCE,
        conversation_index_kind=s.agent_directory_service.CONVERSATION_INDEX_KIND_HIDDEN,
        activate=False,
        experiment_binding=binding,
    )
    created_session_id = _text(session.get("id"))
    canonical_detail = (
        s.session_service.get_session_detail(created_session_id)
        if created_session_id
        else None
    )
    if not _discussion_detail_matches_scope(
        canonical_detail,
        scope=scope,
        agent_id=normalized_agent_id,
    ):
        raise PreformalReviewSessionError(
            "New preformal review Session is missing its canonical hidden scope."
        )
    return _result_payload(
        scope=scope,
        session_id=created_session_id,
        detail=canonical_detail,
        agent_id=normalized_agent_id,
        role_key=normalized_role_key,
        session_scope=session_scope,
        created=True,
    )


def _normalize_scope(
    value: PreformalCandidateReviewScopeV1 | Mapping[str, Any],
) -> PreformalCandidateReviewScopeV1:
    if isinstance(value, PreformalCandidateReviewScopeV1):
        return value
    if not isinstance(value, Mapping):
        raise PreformalReviewSessionError("preformal review requires a discussion scope")
    try:
        scope = PreformalCandidateReviewScopeV1.from_mapping(value)
    except ContractValidationError as exc:
        raise PreformalReviewSessionError(str(exc)) from exc
    if scope.kind != PREFORMAL_CANDIDATE_REVIEW_SCOPE_KIND:
        raise PreformalReviewSessionError(
            "preformal review session requires a preformal candidate review scope"
        )
    return scope


def _discussion_session_title(
    scope: PreformalCandidateReviewScopeV1, role_label: str
) -> str:
    parts = [scope.questionId, "候选预评审", scope.candidateId]
    if role_label:
        parts.append(role_label)
    return "｜".join(parts)[:120]


def _discussion_detail_matches_scope(
    detail: Any,
    *,
    scope: PreformalCandidateReviewScopeV1,
    agent_id: str,
) -> bool:
    if not isinstance(detail, Mapping):
        return False
    if _text(detail.get("agentId")) != agent_id:
        return False
    if detail.get("hiddenFromIndex") is not True:
        return False
    if not _detail_bound_to_scope(detail, scope, agent_id=agent_id):
        return False
    session_id = _text(detail.get("id") or detail.get("sessionId"))
    if not session_id:
        return False
    session_kind = _text(
        detail.get("sessionKind") or detail.get("session_kind"), limit=40
    ).lower()
    parent_session_id = _text(
        detail.get("parentSessionId") or detail.get("parent_session_id")
    )
    root_session_id = _text(
        detail.get("rootSessionId") or detail.get("root_session_id")
    )
    if session_kind == "child":
        return bool(
            parent_session_id
            and root_session_id
            and parent_session_id == root_session_id
            and parent_session_id != session_id
        )
    if session_kind == "main":
        return not parent_session_id and (
            not root_session_id or root_session_id == session_id
        )
    return False


def _detail_bound_to_scope(
    detail: Mapping[str, Any],
    scope: PreformalCandidateReviewScopeV1,
    *,
    agent_id: str,
) -> bool:
    binding = detail.get("experimentBinding")
    if not isinstance(binding, Mapping):
        binding = detail.get("experiment_binding")
    if not isinstance(binding, Mapping):
        return False
    if (
        _text(binding.get("teamId")) != scope.teamId
        or _text(binding.get("agentId")) != agent_id
        or _text(binding.get("selectionId")) != scope.selectionId
        or _text(binding.get("candidateId")) != scope.candidateId
    ):
        return False
    if any(
        _text(binding.get(key))
        for key in ("researchProjectId", "workflowRunId", "workflowNodeId")
    ):
        return False
    raw_scope = binding.get("discussionScope")
    if not isinstance(raw_scope, Mapping):
        return False
    try:
        bound = PreformalCandidateReviewScopeV1.from_mapping(raw_scope)
    except ContractValidationError:
        return False
    return bool(
        bound.key == scope.key
        and _text(binding.get("discussionScopeHash"), limit=64).lower()
        == scope.scope_hash
    )


def _result_payload(
    *,
    scope: PreformalCandidateReviewScopeV1,
    session_id: str,
    detail: Mapping[str, Any] | None,
    agent_id: str,
    role_key: str,
    session_scope: str,
    created: bool,
) -> dict[str, Any]:
    payload = detail if isinstance(detail, Mapping) else {}
    return {
        "sessionId": session_id,
        "sessionKind": _text(
            payload.get("sessionKind") or payload.get("session_kind"), limit=40
        ).lower()
        or "main",
        "hiddenFromIndex": payload.get("hiddenFromIndex") is True,
        "sessionCreated": created,
        "title": _text(payload.get("title"), limit=120),
        "agentId": agent_id,
        "roleKey": role_key,
        "parentSessionId": _text(
            payload.get("parentSessionId") or payload.get("parent_session_id")
        ),
        "rootSessionId": _text(
            payload.get("rootSessionId") or payload.get("root_session_id")
        ),
        "discussionScope": scope.to_dict(),
        "discussionScopeHash": scope.scope_hash,
        "discussionSessionScopeKey": session_scope,
    }


def _service():
    from core.web.services import team_workflow_orchestration_service

    return team_workflow_orchestration_service


def _text(value: Any, *, limit: int = 160) -> str:
    return str(value or "").strip()[:limit]


__all__ = [
    "PreformalReviewSessionError",
    "SESSION_SOURCE",
    "resolve_preformal_review_session",
]
