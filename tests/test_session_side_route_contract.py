"""S5 contract: leftover session side routes are typed without rewriting documents."""

from __future__ import annotations

import ast
from pathlib import Path

from fastapi.testclient import TestClient

from core.web.app import create_app
from core.web.control import CONTROL_TOKEN_HEADER, get_control_token
from core.web.routes import sessions as session_routes
from core.web.routes.session_side_models import (
    SessionChatReviewCandidateResponse,
    SessionChildCreateResponse,
    SessionToolApprovalItem,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
SESSIONS_ROUTE = REPO_ROOT / "core" / "web" / "routes" / "sessions.py"

client = TestClient(create_app(), headers={CONTROL_TOKEN_HEADER: get_control_token()})

TYPED_SIDE_ROUTES = {
    "session_child_sessions",
    "session_create_child_session",
    "session_message_curation_state",
    "session_set_message_curation",
    "session_tool_approvals",
    "session_resolve_tool_approval",
    "session_external_tool_approval_preview",
    "session_resolve_external_tool_approval",
    "session_create_chat_review_candidate",
}


def _route_decorators() -> dict[str, ast.Call]:
    tree = ast.parse(SESSIONS_ROUTE.read_text(encoding="utf-8"))
    found: dict[str, ast.Call] = {}
    for node in tree.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for decorator in node.decorator_list:
            if isinstance(decorator, ast.Call):
                found[node.name] = decorator
    return found


def test_session_side_routes_declare_response_model() -> None:
    decorators = _route_decorators()
    missing = []
    for name in sorted(TYPED_SIDE_ROUTES):
        decorator = decorators.get(name)
        if decorator is None:
            missing.append(name)
            continue
        has_response_model = False
        for keyword in decorator.keywords:
            if keyword.arg != "response_model":
                continue
            if isinstance(keyword.value, ast.Constant) and keyword.value.value is None:
                continue
            has_response_model = True
        if not has_response_model:
            missing.append(name)
    assert missing == [], f"session side routes must declare response_model: {missing}"


def test_session_side_response_models_keep_unknown_fields(monkeypatch) -> None:
    created = SessionChildCreateResponse.model_validate(
        {
            "status": "created",
            "parentSessionId": "session-live",
            "childSessionId": "child-1",
            "childSession": {"id": "child-1", "customChild": True},
            "parentSession": {"id": "session-live", "customParent": True},
            "customCreate": True,
        }
    )
    created_dump = created.model_dump(exclude_unset=True)
    assert created_dump["childSession"]["customChild"] is True
    assert created_dump["customCreate"] is True

    approval = SessionToolApprovalItem.model_validate(
        {
            "requestId": "req-1",
            "sessionId": "session-live",
            "status": "pending",
            "customApproval": True,
        }
    )
    assert approval.model_dump(exclude_unset=True)["customApproval"] is True

    review = SessionChatReviewCandidateResponse.model_validate(
        {
            "candidateId": "cand-1",
            "sessionId": "session-live",
            "summary": "ok",
            "customReview": True,
        }
    )
    assert review.model_dump(exclude_unset=True)["customReview"] is True

    expected_children = [
        {
            "id": "child-1",
            "title": "child",
            "sessionKind": "child",
            "customChild": True,
        }
    ]
    monkeypatch.setattr(session_routes, "list_child_sessions", lambda *_args, **_kwargs: expected_children)
    listed = client.get("/api/sessions/session-live/child-sessions")
    assert listed.status_code == 200
    assert listed.json() == expected_children

    expected_created = {
        "status": "created",
        "parentSessionId": "session-live",
        "childSessionId": "child-1",
        "childSession": {"id": "child-1", "messages": [{"role": "user", "content": "hi"}]},
        "parentSession": {"id": "session-live", "customParent": True},
        "switched": False,
        "autoStarted": True,
        "customCreate": True,
    }
    monkeypatch.setattr(session_routes, "create_child_session", lambda *_args, **_kwargs: expected_created)
    created_response = client.post(
        "/api/sessions/session-live/child-sessions",
        json={"userRequest": "split", "taskTitle": "child", "autoStart": False},
    )
    assert created_response.status_code == 201
    assert created_response.json() == expected_created

    expected_approvals = [
        {
            "requestId": "req-1",
            "sessionId": "session-live",
            "status": "pending",
            "customApproval": True,
        }
    ]
    monkeypatch.setattr(
        session_routes,
        "list_tool_approval_requests",
        lambda *_args, **_kwargs: expected_approvals,
    )
    approvals = client.get("/api/sessions/session-live/tool-approvals?status=pending")
    assert approvals.status_code == 200
    assert approvals.json() == expected_approvals

    # b3 one-click trust endpoint: passes through the bundle projection and
    # maps approval errors to 404/409/422 like the per-request decision route.
    expected_bundle = {
        "sessionId": "session-live",
        "requestId": "req-1",
        "grantedTools": ["cli_tool", "exec_command"],
        "customBundle": True,
    }
    monkeypatch.setattr(
        session_routes,
        "grant_session_development_tool_bundle",
        lambda *_args, **_kwargs: expected_bundle,
    )
    bundle = client.post("/api/sessions/session-live/tool-approvals/req-1/trust-development-session")
    assert bundle.status_code == 200
    assert bundle.json() == expected_bundle

    def _raise_conflict(*_args, **_kwargs):
        raise session_routes.ToolApprovalConflictError("tool approval request is already accepted")

    monkeypatch.setattr(session_routes, "grant_session_development_tool_bundle", _raise_conflict)
    conflict = client.post("/api/sessions/session-live/tool-approvals/req-1/trust-development-session")
    assert conflict.status_code == 409

    def _raise_not_found(*_args, **_kwargs):
        raise session_routes.ToolApprovalNotFoundError("tool approval request does not exist")

    monkeypatch.setattr(session_routes, "grant_session_development_tool_bundle", _raise_not_found)
    missing = client.post("/api/sessions/session-live/tool-approvals/req-1/trust-development-session")
    assert missing.status_code == 404

    expected_review = {
        "candidateId": "cand-1",
        "sessionId": "session-live",
        "status": "queued",
        "topicSummary": "t",
        "turnCount": 2,
        "qualitySignals": ["ok"],
        "rawExcerptPath": "p",
        "summary": "s",
        "customReview": True,
    }
    monkeypatch.setattr(
        session_routes,
        "create_chat_review_candidate_from_session",
        lambda *_args, **_kwargs: expected_review,
    )
    review_response = client.post("/api/sessions/session-live/chat-review-candidate")
    assert review_response.status_code == 201
    assert review_response.json() == expected_review


def test_session_external_approval_preview_is_strict_and_no_store(monkeypatch):
    expected = {
        "taskId": "eat-task-1",
        "sessionId": "session-live",
        "agentId": "agent-a",
        "requestId": "req-1",
        "turnId": "turn-a",
        "callId": "call-1",
        "toolName": "exec_command",
        "revision": "a" * 64,
        "approval": "on_request",
        "risk": "execute",
        "permissionPreset": "request_approval",
        "decisionFingerprint": "decision-a",
        "configRevision": 3,
        "configHash": "config-hash-a",
        "argumentsJson": '{"command":"echo ready"}',
        "executionArgumentsJson": '{"command":"echo ready","timeoutSeconds":30}',
    }
    observed = []

    def preview(*, session_id, request_id):
        observed.append((session_id, request_id))
        return {**expected, "ownerSubjectHash": "secret-owner-hash"}

    monkeypatch.setattr(session_routes, "preview_session_external_task_approval", preview)
    response = client.get("/api/sessions/session-live/tool-approvals/req-1/external-preview")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json() == expected
    assert "ownerSubjectHash" not in response.text
    assert observed == [("session-live", "req-1")]

    for error_type, status_code in (
        (session_routes.ToolApprovalNotFoundError, 404),
        (session_routes.ToolApprovalConflictError, 409),
        (session_routes.ToolApprovalError, 422),
    ):
        def fail(*_args, _error_type=error_type, **_kwargs):
            raise _error_type("unavailable")

        monkeypatch.setattr(session_routes, "preview_session_external_task_approval", fail)
        failed = client.get("/api/sessions/session-live/tool-approvals/req-1/external-preview")
        assert failed.status_code == status_code


def test_session_external_approval_decision_payload_and_errors(monkeypatch):
    expected = {
        "requestId": "req-1",
        "sessionId": "session-live",
        "status": "accepted",
        "decision": "accept",
        "externalTaskApproval": True,
    }
    observed = []

    def decide(*, session_id, request_id, decision, expected_revision):
        observed.append((session_id, request_id, decision, expected_revision))
        return expected

    monkeypatch.setattr(session_routes, "resolve_session_external_task_approval", decide)
    ok = client.post(
        "/api/sessions/session-live/tool-approvals/req-1/external-decision",
        json={"decision": "accept", "expected_revision": "a" * 64},
    )
    assert ok.status_code == 200
    assert ok.headers["cache-control"] == "no-store"
    assert ok.json() == expected
    assert observed == [("session-live", "req-1", "accept", "a" * 64)]

    for payload in (
        {"decision": "acceptForSession", "expected_revision": "a" * 64},
        {"decision": "acceptAlways", "expected_revision": "a" * 64},
        {"decision": "acceptWithActionWindow", "expected_revision": "a" * 64},
        {"decision": "accept", "expected_revision": "a" * 63},
        {"decision": "accept", "expected_revision": "A" * 64},
        {"decision": "accept", "expected_revision": "a" * 64, "extra": True},
        {"decision": "accept"},
    ):
        rejected = client.post(
            "/api/sessions/session-live/tool-approvals/req-1/external-decision",
            json=payload,
        )
        assert rejected.status_code == 422

    for error_type, status_code in (
        (session_routes.ToolApprovalNotFoundError, 404),
        (session_routes.ToolApprovalConflictError, 409),
        (session_routes.ToolApprovalError, 422),
    ):
        def fail(*_args, _error_type=error_type, **_kwargs):
            raise _error_type("unavailable")

        monkeypatch.setattr(session_routes, "resolve_session_external_task_approval", fail)
        failed = client.post(
            "/api/sessions/session-live/tool-approvals/req-1/external-decision",
            json={"decision": "decline", "expected_revision": "a" * 64},
        )
        assert failed.status_code == status_code
