# -*- coding: utf-8 -*-
"""ADR 0002: agent collaboration lands on explicit target sessions."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from tools import agent_message_tools


def test_agent_message_tool_signature_requires_target_session() -> None:
    import inspect

    signature = inspect.signature(agent_message_tools.agent_message_tool)
    assert signature.parameters["content"].default is inspect.Parameter.empty
    assert signature.parameters["target_session"].default is inspect.Parameter.empty
    doc = agent_message_tools.agent_message_tool.__doc__ or ""
    assert "target_session" in doc
    assert "sessionReferences" in doc or "sessionId" in doc
    assert "session_reference_query_tool" in doc


def test_agent_message_tool_requires_target_session(monkeypatch) -> None:
    # Patch runtime via directory service imports inside the tool.
    import core.web.services.agent_directory_service as ads

    monkeypatch.setattr(ads, "current_agent_runtime", lambda: {"agentId": "agent-source", "sessionId": "session-source"})
    # Empty string still blocked by runtime guard (schema also marks param required).
    result = json.loads(agent_message_tools.agent_message_tool(content="hello", target_session=""))
    assert result["ok"] is False
    assert result["error"] == "target_session_required"


def test_agent_message_tool_session_not_found(monkeypatch) -> None:
    import core.web.services.agent_directory_service as ads
    import core.web.services.session_service as session_service

    monkeypatch.setattr(ads, "current_agent_runtime", lambda: {"agentId": "agent-source", "sessionId": "session-source"})
    monkeypatch.setattr(
        session_service,
        "get_session_detail",
        lambda *args, **kwargs: None,
    )
    result = json.loads(
        agent_message_tools.agent_message_tool(
            content="hello",
            target_session="session-missing",
        )
    )
    assert result["ok"] is False
    assert result["error"] == "session_not_found"


def test_agent_message_tool_session_agent_mismatch(monkeypatch) -> None:
    import core.web.services.agent_directory_service as ads
    import core.web.services.session_service as session_service

    monkeypatch.setattr(ads, "current_agent_runtime", lambda: {"agentId": "agent-source", "sessionId": "session-source"})
    monkeypatch.setattr(
        session_service,
        "get_session_detail",
        lambda *args, **kwargs: {"id": "session-target", "agentId": "agent-owner"},
    )
    monkeypatch.setattr(
        ads,
        "list_agents",
        lambda include_archived=False: [
            {"agentId": "agent-other", "agentCode": "A099", "displayName": "Other"},
            {"agentId": "agent-owner", "agentCode": "A001", "displayName": "Owner"},
        ],
    )
    result = json.loads(
        agent_message_tools.agent_message_tool(
            content="hello",
            target_session="session-target",
            target_agent="A099",
        )
    )
    assert result["ok"] is False
    assert result["error"] == "session_agent_mismatch"


def test_agent_message_tool_delivers_with_target_session_metadata(monkeypatch) -> None:
    import core.web.services.agent_directory_service as ads
    import core.web.services.session_service as session_service

    monkeypatch.setattr(ads, "current_agent_runtime", lambda: {"agentId": "agent-source", "sessionId": "session-source"})
    monkeypatch.setattr(
        session_service,
        "get_session_detail",
        lambda *args, **kwargs: {"id": "session-target", "agentId": "agent-source"},
    )
    monkeypatch.setattr(
        ads,
        "list_agents",
        lambda include_archived=False: [
            {"agentId": "agent-source", "agentCode": "A001", "displayName": "Source", "directSessionId": "session-source"},
        ],
    )
    monkeypatch.setattr(
        ads,
        "get_agent",
        lambda agent_id, include_archived=False: {
            "agentId": agent_id,
            "agentCode": "A001",
            "displayName": "Source",
            "directSessionId": "session-source",
            "metadata": {},
        },
    )

    captured: dict = {}

    def fake_submit(**kwargs):
        captured.update(kwargs)
        return {
            "outcome": {
                "deliveries": [
                    {
                        "targetAgentId": "agent-source",
                        "status": "delivered",
                        "inboxMessageId": "agentmsg-1",
                        "targetSessionId": "session-target",
                        "wake": {
                            "wakeRequested": True,
                            "wakeStatus": "started",
                            "messageId": "agentmsg-1",
                            "targetSessionId": "session-target",
                            "turnId": "turn-1",
                            "reason": "",
                        },
                    }
                ]
            },
            "event": {"eventId": "evt-1", "idempotencyKey": "k1"},
            "task": {"taskId": "task-1"},
            "execution": {"workRunId": "run-1"},
            "adapter": {"adapterVersion": "1", "eventId": "evt-1", "idempotencyKey": "k1"},
            "reused": False,
        }

    monkeypatch.setattr(
        "core.agent_kernel.adapters.submit_agent_message_event",
        fake_submit,
    )
    monkeypatch.setattr(agent_message_tools, "_try_send_research_org_message", lambda **kwargs: None)
    monkeypatch.setattr(agent_message_tools, "_record_agent_message_tool_event", lambda *a, **k: None)

    result = json.loads(
        agent_message_tools.agent_message_tool(
            content="please review",
            target_session="session-target",
            summary="review",
        )
    )
    assert result["ok"] is True
    assert result["status"] == "sent"
    assert result["targetSessionId"] == "session-target"
    assert result["targetAgentId"] == "agent-source"
    assert result["wakeStatus"] == "started"
    assert captured["metadata"]["targetSessionId"] == "session-target"
    assert captured["wake_target"] is True


def test_agent_message_tool_delivers_ordinary_cross_agent_without_team(monkeypatch) -> None:
    import core.web.services.agent_directory_service as ads
    from core.agent_kernel import adapters
    from core.web.services import session_service

    monkeypatch.setattr(ads, "current_agent_runtime", lambda: {"agentId": "agent-source", "sessionId": "session-source"})
    monkeypatch.setattr(
        session_service,
        "get_session_detail",
        lambda *args, **kwargs: {"id": "session-target", "agentId": "agent-target"},
    )
    monkeypatch.setattr(
        ads,
        "list_agents",
        lambda include_archived=False: [
            {"agentId": "agent-source", "agentCode": "A001", "displayName": "Source", "directSessionId": "session-source"},
            {"agentId": "agent-target", "agentCode": "A002", "displayName": "Target", "directSessionId": "session-direct"},
        ],
    )
    monkeypatch.setattr(
        ads,
        "get_agent",
        lambda agent_id, include_archived=False: {
            "agentId": agent_id,
            "agentCode": "A002" if agent_id == "agent-target" else "A001",
            "displayName": "Target" if agent_id == "agent-target" else "Source",
            "directSessionId": "session-direct" if agent_id == "agent-target" else "session-source",
            "metadata": {},
        },
    )
    kernel_calls: list[dict] = []

    def fake_submit(**kwargs):
        kernel_calls.append(kwargs)
        return {
            "outcome": {
                "deliveries": [
                    {
                        "targetAgentId": "agent-target",
                        "status": "delivered",
                        "inboxMessageId": "agentmsg-direct-1",
                        "targetSessionId": "session-target",
                        "wake": {
                            "wakeRequested": True,
                            "wakeStatus": "started",
                            "messageId": "agentmsg-direct-1",
                            "targetSessionId": "session-target",
                            "turnId": "turn-direct-1",
                            "reason": "",
                        },
                    }
                ]
            },
            "event": {"eventId": "evt-direct-1", "idempotencyKey": "k-direct"},
            "task": {"taskId": "task-direct-1"},
            "execution": {"workRunId": "run-direct-1"},
            "adapter": {"adapterVersion": "1", "eventId": "evt-direct-1", "idempotencyKey": "k-direct"},
            "reused": False,
        }

    monkeypatch.setattr(adapters, "submit_agent_message_event", fake_submit)
    monkeypatch.setattr(agent_message_tools, "_try_send_research_org_message", lambda **kwargs: None)
    monkeypatch.setattr(agent_message_tools, "_record_agent_message_tool_event", lambda *args, **kwargs: None)

    result = json.loads(
        agent_message_tools.agent_message_tool(
            content="please review",
            target_session="session-target",
            wake_target=True,
        )
    )

    assert result["ok"] is True
    assert result["status"] == "sent"
    assert result["route"] == "direct_agent"
    assert result["wakeStatus"] == "started"
    assert result["targetSessionId"] == "session-target"
    assert len(kernel_calls) == 1
    assert kernel_calls[0]["metadata"]["route"] == "direct_agent"
    assert kernel_calls[0]["metadata"]["targetSessionId"] == "session-target"


def test_agent_message_tool_allows_ordinary_cross_agent_without_team_membership(monkeypatch) -> None:
    import core.web.services.agent_directory_service as ads
    from core.web.services import session_service, team_service

    monkeypatch.setattr(ads, "current_agent_runtime", lambda: {"agentId": "agent-source", "sessionId": "session-source"})
    monkeypatch.setattr(
        session_service,
        "get_session_detail",
        lambda *args, **kwargs: {"id": "session-target", "agentId": "agent-target"},
    )
    monkeypatch.setattr(
        ads,
        "list_agents",
        lambda include_archived=False: [
            {"agentId": "agent-source", "agentCode": "A001", "displayName": "Source", "directSessionId": "session-source"},
            {"agentId": "agent-target", "agentCode": "A002", "displayName": "Target", "directSessionId": "session-target"},
        ],
    )
    monkeypatch.setattr(
        ads,
        "get_agent",
        lambda agent_id, include_archived=False: {
            "agentId": agent_id,
            "agentCode": "A002" if agent_id == "agent-target" else "A001",
            "displayName": "Target" if agent_id == "agent-target" else "Source",
            "directSessionId": "session-target" if agent_id == "agent-target" else "session-source",
            "metadata": {},
        },
    )
    recorded: list[dict] = []
    monkeypatch.setattr(
        team_service,
        "shared_active_team_for_agents",
        lambda source_agent_id, target_agent_id: {"teamId": "team-alpha", "name": "Alpha"},
    )
    monkeypatch.setattr(
        team_service,
        "record_team_member_message",
        lambda team_id, **kwargs: recorded.append({"teamId": team_id, **kwargs}) or {"teamId": team_id, **kwargs},
    )
    captured: dict = {}

    def fake_submit(**kwargs):
        captured.update(kwargs)
        return {
            "outcome": {
                "deliveries": [
                    {
                        "targetAgentId": "agent-target",
                        "status": "delivered",
                        "inboxMessageId": "agentmsg-team-1",
                        "targetSessionId": "session-target",
                        "wake": {
                            "wakeRequested": True,
                            "wakeStatus": "started",
                            "messageId": "agentmsg-team-1",
                            "targetSessionId": "session-target",
                            "turnId": "turn-1",
                            "reason": "",
                        },
                    }
                ]
            },
            "event": {"eventId": "evt-team-1", "idempotencyKey": "k-team"},
            "task": {"taskId": "task-team-1"},
            "execution": {"workRunId": "run-team-1"},
            "adapter": {"adapterVersion": "1", "eventId": "evt-team-1", "idempotencyKey": "k-team"},
            "reused": False,
        }

    monkeypatch.setattr("core.agent_kernel.adapters.submit_agent_message_event", fake_submit)
    monkeypatch.setattr(agent_message_tools, "_try_send_research_org_message", lambda **kwargs: None)
    monkeypatch.setattr(agent_message_tools, "_record_agent_message_tool_event", lambda *a, **k: None)

    result = json.loads(
        agent_message_tools.agent_message_tool(
            content="full body must stay in session",
            target_session="session-target",
            summary="handoff note",
        )
    )
    assert result["ok"] is True
    assert result["route"] == "direct_agent"
    assert "teamId" not in result
    assert result["targetSessionId"] == "session-target"
    assert captured["metadata"]["targetSessionId"] == "session-target"
    assert captured["metadata"]["route"] == "direct_agent"
    assert captured["wake_target"] is True
    assert recorded == []


def _patch_cross_agent_same_team_runtime(monkeypatch, *, agent_metadata: dict):
    import core.web.services.agent_directory_service as ads
    from core.web.services import session_service, team_service

    monkeypatch.setattr(ads, "current_agent_runtime", lambda: {"agentId": "agent-source", "sessionId": "session-source"})
    monkeypatch.setattr(
        session_service,
        "get_session_detail",
        lambda *args, **kwargs: {"id": "session-target", "agentId": "agent-target"},
    )
    monkeypatch.setattr(
        ads,
        "list_agents",
        lambda include_archived=False: [
            {"agentId": "agent-source", "agentCode": "A001", "displayName": "Source", "directSessionId": "session-source"},
            {"agentId": "agent-target", "agentCode": "A002", "displayName": "Target", "directSessionId": "session-target"},
        ],
    )
    monkeypatch.setattr(
        ads,
        "get_agent",
        lambda agent_id, include_archived=False: {
            "agentId": agent_id,
            "agentCode": "A002" if agent_id == "agent-target" else "A001",
            "displayName": "Target" if agent_id == "agent-target" else "Source",
            "directSessionId": "session-target" if agent_id == "agent-target" else "session-source",
            "metadata": dict(agent_metadata),
        },
    )
    recorded: list[dict] = []
    monkeypatch.setattr(
        team_service,
        "shared_active_team_for_agents",
        lambda source_agent_id, target_agent_id: {"teamId": "team-alpha", "name": "Alpha"},
    )
    monkeypatch.setattr(
        team_service,
        "record_team_member_message",
        lambda team_id, **kwargs: recorded.append({"teamId": team_id, **kwargs}) or {"teamId": team_id, **kwargs},
    )
    captured: dict = {}

    def fake_submit(**kwargs):
        captured.update(kwargs)
        return {
            "outcome": {
                "deliveries": [
                    {
                        "targetAgentId": "agent-target",
                        "status": "delivered",
                        "inboxMessageId": "agentmsg-team-org-1",
                        "targetSessionId": "session-target",
                        "wake": {
                            "wakeRequested": False,
                            "wakeStatus": "not_requested",
                            "messageId": "agentmsg-team-org-1",
                            "targetSessionId": "session-target",
                            "turnId": "",
                            "reason": "",
                        },
                    }
                ]
            },
            "event": {"eventId": "evt-team-org-1", "idempotencyKey": "k-team-org"},
            "task": {"taskId": "task-team-org-1"},
            "execution": {"workRunId": "run-team-org-1"},
            "adapter": {"adapterVersion": "1", "eventId": "evt-team-org-1", "idempotencyKey": "k-team-org"},
            "reused": False,
        }

    monkeypatch.setattr("core.agent_kernel.adapters.submit_agent_message_event", fake_submit)
    monkeypatch.setattr(agent_message_tools, "_record_agent_message_tool_event", lambda *a, **k: None)
    return captured, recorded


def test_plain_same_team_send_ignores_missing_research_org_intent(monkeypatch) -> None:
    from core.web.services import research_organization_service

    captured, recorded = _patch_cross_agent_same_team_runtime(
        monkeypatch,
        agent_metadata={"researchOrgRole": "member"},
    )
    monkeypatch.setattr(
        research_organization_service,
        "get_research_organization",
        lambda: {"agents": [{"agentId": "agent-source"}, {"agentId": "agent-target"}]},
    )
    monkeypatch.setattr(
        research_organization_service,
        "send_research_org_message",
        lambda payload: (_ for _ in ()).throw(AssertionError("research org send should not run")),
    )

    result = json.loads(
        agent_message_tools.agent_message_tool(
            content="peer handoff without org metadata",
            target_session="session-target",
            summary="peer note",
            wake_target=False,
        )
    )
    assert result["ok"] is True
    assert result["route"] == "direct_agent"
    assert "teamId" not in result
    assert captured["wake_target"] is False
    assert captured["metadata"]["route"] == "direct_agent"
    assert recorded == []


def test_research_org_typed_message_without_intent_still_blocked_on_same_team(monkeypatch) -> None:
    from core.web.services import research_organization_service

    captured, recorded = _patch_cross_agent_same_team_runtime(
        monkeypatch,
        agent_metadata={"researchOrgRole": "member"},
    )
    monkeypatch.setattr(
        research_organization_service,
        "get_research_organization",
        lambda: {"agents": [{"agentId": "agent-source"}, {"agentId": "agent-target"}]},
    )
    org_sends: list[dict] = []
    monkeypatch.setattr(
        research_organization_service,
        "send_research_org_message",
        lambda payload: org_sends.append(payload) or payload,
    )

    result = json.loads(
        agent_message_tools.agent_message_tool(
            content="please review",
            target_session="session-target",
            summary="org task",
            metadata_json=json.dumps({"researchOrgMessageType": "task"}),
        )
    )
    assert result["ok"] is False
    assert result["route"] == "research_org"
    assert result["reason"] == "research_org_intent_required"
    assert captured == {}
    assert recorded == []
    assert org_sends == []


def test_write_agent_inbox_message_respects_explicit_target_session(tmp_path, monkeypatch) -> None:
    from core.web.services.agent_directory import ops_residual

    agent = {
        "agentId": "agent-target",
        "agentCode": "A002",
        "displayName": "Target",
        "directSessionId": "session-direct",
        "workspacePath": str(tmp_path / "ws"),
    }
    (tmp_path / "ws" / "events").mkdir(parents=True)
    written: list[dict] = []

    service = SimpleNamespace(
        get_agent=lambda agent_id, include_archived=False: agent if agent_id == "agent-target" else None,
        AgentNotFoundError=ValueError,
        AgentDirectoryError=ValueError,
        utc_now_iso=lambda: "2026-08-03T00:00:00+00:00",
        _new_event_id=lambda prefix: f"{prefix}-fixed",
        _agent_inbox_thread_id=lambda src, tgt: "thread-1",
        trim_lines=lambda text, max_lines=4: str(text or "")[:200],
        _safe_metadata=lambda metadata: dict(metadata or {}),
        _agent_workspace_event_path=lambda target_agent, name: tmp_path / "ws" / "events" / name,
        _append_jsonl=lambda path, payload: written.append(payload) or path.write_text(
            json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8"
        ),
        _record_memory_event=lambda *a, **k: None,
        _resolve_project_path=lambda p: tmp_path / "ws",
    )
    monkeypatch.setattr(ops_residual, "_service", lambda: service)
    full_body = "line1\nline2\nline3\nline4\nline5 full collab body"
    message = ops_residual.write_agent_inbox_message(
        "agent-target",
        content=full_body,
        summary="short preview",
        source_agent_id="",
        target_session_id="session-collab-tab",
        metadata={"ssot": "session", "bodyPreviewOnly": True},
    )
    assert message["targetSessionId"] == "session-collab-tab"
    assert message["messageId"] == "agentmsg-fixed"
    # SSOT: inbox must not keep full body when bodyPreviewOnly/ssot=session.
    assert message["content"] == "short preview"
    assert message["summary"] == "short preview"
    assert full_body not in message["content"]


def test_wake_prefers_persisted_target_session(monkeypatch) -> None:
    from core.web.services.session import agent_sessions

    calls: list[tuple] = []

    class FakeService:
        _AGENT_INBOX_WAKE_STATE_LOCK = __import__("threading").Lock()
        _AGENT_INBOX_WAKE_IN_FLIGHT_MESSAGE_IDS: set[str] = set()

        def get_agent(self, agent_id, include_archived=False):
            return {
                "agentId": "agent-target",
                "directSessionId": "session-direct",
                "metadata": {},
                "status": "active",
            }

        def get_session_detail(self, session_id, **kwargs):
            if session_id == "session-collab-tab":
                return {"id": session_id, "agentId": "agent-target"}
            return None

        def evaluate_delegation_wake_policy(self, policy, agent_id=""):
            return SimpleNamespace(allowed=True, reason="")

        def _is_session_running(self, session_id):
            return False

        # Batch-4 waitsForPerson gate parity: the fake must expose the same
        # chat-state surface the busy gate's neighbors read. A ready session
        # keeps this wake ungated.
        PROJECT_ROOT = None

        def load_session_chat_state(self, project_root, session_id):
            return {"conversation_id": session_id, "last_turn_status": "ready"}

        def _format_agent_inbox_wake_prompt(self, message):
            return "wake-prompt"

        def submit_session_message(self, session_id, prompt, **kwargs):
            calls.append((session_id, prompt, kwargs))
            return {"startedTurnId": "turn-xyz"}

        def consume_agent_inbox_message(self, *a, **k):
            return {}

        def _record_agent_inbox_wake_event(self, *a, **k):
            return None

    monkeypatch.setattr(agent_sessions, "_service", lambda: FakeService())
    delivery = agent_sessions.wake_agent_for_inbox_message(
        {
            "messageId": "msg-1",
            "targetAgentId": "agent-target",
            "targetSessionId": "session-collab-tab",
            "content": "hello",
            "kind": "agent_direct_message",
        }
    )
    assert delivery["targetSessionId"] == "session-collab-tab"
    assert delivery["wakeStatus"] in {"started", "succeeded", "ok"} or calls
    assert calls and calls[0][0] == "session-collab-tab"


# ---------------------------------------------------------------------------
# Kernel delivery historyStatus contract (ADR 0002 amended 2026-09-28):
# appended | pending | deferred | rejected; skipped_busy lands the full body on
# the busy session without waking and consumes the inbox row afterwards.
# ---------------------------------------------------------------------------


def _kernel_delivery_event(**overrides) -> dict:
    event = {
        "eventId": "evt-deliv-1",
        "recipients": ["agent-target"],
        "senderAgentId": "agent-source",
        "correlationId": "thread-deliv-1",
        "semanticPayload": {"semanticType": "agent.message", "payload": {"content": "full body"}},
        "deliveryPolicy": {"wakeTarget": True},
        "metadata": {"targetSessionId": "session-target"},
    }
    event.update(overrides)
    return event


def _kernel_delivery_task() -> dict:
    return {"taskId": "task-deliv-1", "goal": "deliver"}


def _patch_kernel_delivery(
    monkeypatch,
    *,
    wake: dict | None = None,
    wake_raises: Exception | None = None,
    append_result: dict | None = None,
    inbox_row: dict | None = None,
    promote_raises: Exception | None = None,
) -> SimpleNamespace:
    from core.agent_kernel import service as kernel_service
    import core.web.services.agent_directory_service as ads
    from core.web.services import session_service

    calls = SimpleNamespace(wake=[], append=[], consume=[], inbox=[], promote=[], scenes=[])

    monkeypatch.setattr(kernel_service, "_ensure_session_root", lambda: None)
    monkeypatch.setattr(
        kernel_service,
        "record_runtime_scene_event",
        lambda *a, **k: calls.scenes.append({"args": a, "kwargs": k}),
    )

    def fake_write_inbox(agent_id, **kwargs):
        calls.inbox.append({"agentId": agent_id, **kwargs})
        if inbox_row is not None:
            return dict(inbox_row)
        return {"messageId": "agentmsg-k1", "targetSessionId": kwargs.get("target_session_id") or ""}

    monkeypatch.setattr(ads, "write_agent_inbox_message", fake_write_inbox)

    if promote_raises is not None:
        def fake_promote(*a, **k):
            calls.promote.append({"args": a, "kwargs": k})
            raise promote_raises
    else:
        def fake_promote(*a, **k):
            calls.promote.append({"args": a, "kwargs": k})
            return {}

    monkeypatch.setattr(ads, "promote_agent_inbox_message_body", fake_promote)

    def fake_consume(*a, **k):
        calls.consume.append({"args": a, "kwargs": k})
        return {}

    monkeypatch.setattr(ads, "consume_agent_inbox_message", fake_consume)

    if wake_raises is not None:
        def fake_wake(message):
            calls.wake.append(dict(message))
            raise wake_raises
    else:
        def fake_wake(message):
            calls.wake.append(dict(message))
            merged = {
                "wakeRequested": True,
                "messageId": "agentmsg-k1",
                "targetAgentId": "agent-target",
                "targetSessionId": "session-target",
                "turnId": "",
                "reason": "",
            }
            merged.update(wake or {})
            return merged

    monkeypatch.setattr(session_service, "wake_agent_for_inbox_message", fake_wake)

    def fake_append(**kwargs):
        calls.append.append(dict(kwargs))
        if append_result is not None:
            return dict(append_result)
        return {"historyStatus": "appended", "historyMessageId": str(kwargs.get("message_id") or "")}

    monkeypatch.setattr(kernel_service, "_append_collab_body_to_session", fake_append)
    return calls


@pytest.mark.parametrize(
    "wake_status,expected_history_status",
    [
        ("started", "appended"),
        ("started_consume_failed", "appended"),
        ("skipped_busy", "deferred"),
        ("skipped_in_flight", "deferred"),
        ("skipped_invalid_session", "rejected"),
        ("skipped_policy_blocked", "rejected"),
        ("failed", "pending"),
    ],
)
def test_kernel_wake_status_maps_to_history_status(monkeypatch, wake_status, expected_history_status) -> None:
    from core.agent_kernel import service as kernel_service

    calls = _patch_kernel_delivery(monkeypatch, wake={"wakeStatus": wake_status, "turnId": "turn-9"})
    deliveries = kernel_service._deliver_event_to_recipients(
        _kernel_delivery_event(), _kernel_delivery_task()
    )
    assert len(deliveries) == 1
    delivery = deliveries[0]
    assert delivery["historyStatus"] == expected_history_status
    if wake_status != "skipped_busy":
        assert delivery["historyMessageId"] == "agentmsg-k1"
    # Only the wake path persists the body for these statuses; the kernel must
    # not double-land it through the busy/SSOT landing helper.
    assert calls.append == []


def test_kernel_skipped_busy_promotes_row_body_without_touching_session(monkeypatch) -> None:
    from core.agent_kernel import service as kernel_service

    calls = _patch_kernel_delivery(monkeypatch, wake={"wakeStatus": "skipped_busy", "reason": "session running"})
    deliveries = kernel_service._deliver_event_to_recipients(
        _kernel_delivery_event(), _kernel_delivery_task()
    )
    delivery = deliveries[0]
    assert delivery["historyStatus"] == "deferred"
    # Summary-only SSOT row is promoted to the full body so the idle drain
    # lands it verbatim after the busy session releases.
    assert len(calls.promote) == 1
    assert calls.promote[0]["args"][0] == "agent-target"
    assert calls.promote[0]["args"][1] == "agentmsg-k1"
    assert calls.promote[0]["kwargs"] == {"content": "full body"}
    # The busy session must not be mutated mid-turn, and the pending row must
    # survive to drive the drain wake.
    assert calls.append == []
    assert calls.consume == []


def test_kernel_skipped_busy_promote_failure_still_defers(monkeypatch) -> None:
    from core.agent_kernel import service as kernel_service

    calls = _patch_kernel_delivery(
        monkeypatch,
        wake={"wakeStatus": "skipped_busy"},
        promote_raises=RuntimeError("promote boom"),
    )
    deliveries = kernel_service._deliver_event_to_recipients(
        _kernel_delivery_event(), _kernel_delivery_task()
    )
    assert deliveries[0]["historyStatus"] == "deferred"
    assert len(calls.promote) == 1
    promote_scenes = [
        scene for scene in calls.scenes
        if "busy_promote_failed" in str(scene["kwargs"].get("message", ""))
    ]
    assert promote_scenes and promote_scenes[0]["kwargs"].get("outcome") == "drain_wakes_with_summary"


def test_kernel_skipped_busy_without_session_skips_promote(monkeypatch) -> None:
    from core.agent_kernel import service as kernel_service

    event = _kernel_delivery_event()
    event["metadata"] = {}
    calls = _patch_kernel_delivery(
        monkeypatch,
        wake={"wakeStatus": "skipped_busy", "targetSessionId": ""},
        inbox_row={"messageId": "agentmsg-k1"},
    )
    deliveries = kernel_service._deliver_event_to_recipients(event, _kernel_delivery_task())
    assert deliveries[0]["historyStatus"] == "deferred"
    # Non-SSOT rows already carry the full body; nothing to promote.
    assert calls.promote == []
    assert calls.append == []
    assert calls.consume == []


def test_kernel_wake_exception_maps_to_pending(monkeypatch) -> None:
    from core.agent_kernel import service as kernel_service

    calls = _patch_kernel_delivery(monkeypatch, wake_raises=RuntimeError("wake boom"))
    deliveries = kernel_service._deliver_event_to_recipients(
        _kernel_delivery_event(), _kernel_delivery_task()
    )
    delivery = deliveries[0]
    assert delivery["wake"]["wakeStatus"] == "failed"
    assert delivery["historyStatus"] == "pending"
    assert calls.append == []


def test_kernel_no_wake_lands_body_on_session_ssot(monkeypatch) -> None:
    from core.agent_kernel import service as kernel_service

    calls = _patch_kernel_delivery(
        monkeypatch,
        append_result={"historyStatus": "appended", "historyMessageId": "agentmsg-k1"},
    )
    event = _kernel_delivery_event(deliveryPolicy={"wakeTarget": False})
    deliveries = kernel_service._deliver_event_to_recipients(event, _kernel_delivery_task())
    delivery = deliveries[0]
    assert delivery["historyStatus"] == "appended"
    assert delivery["historyMessageId"] == "agentmsg-k1"
    assert len(calls.append) == 1
    assert calls.append[0]["content"] == "full body"
    assert calls.wake == []


# ---------------------------------------------------------------------------
# Tool-level receipt: flat historyStatus must mirror the kernel authority.
# ---------------------------------------------------------------------------


def test_agent_message_tool_flat_history_status_follows_kernel(monkeypatch) -> None:
    import core.web.services.agent_directory_service as ads
    import core.web.services.session_service as session_service

    monkeypatch.setattr(ads, "current_agent_runtime", lambda: {"agentId": "agent-source", "sessionId": "session-source"})
    monkeypatch.setattr(
        session_service,
        "get_session_detail",
        lambda *args, **kwargs: {"id": "session-target", "agentId": "agent-source"},
    )
    monkeypatch.setattr(
        ads,
        "list_agents",
        lambda include_archived=False: [
            {"agentId": "agent-source", "agentCode": "A001", "displayName": "Source", "directSessionId": "session-source"},
        ],
    )
    monkeypatch.setattr(
        ads,
        "get_agent",
        lambda agent_id, include_archived=False: {
            "agentId": agent_id,
            "agentCode": "A001",
            "displayName": "Source",
            "directSessionId": "session-source",
            "metadata": {},
        },
    )

    def fake_submit(**kwargs):
        return {
            "outcome": {
                "deliveries": [
                    {
                        "targetAgentId": "agent-source",
                        "status": "delivered",
                        "inboxMessageId": "agentmsg-flat-1",
                        "targetSessionId": "session-target",
                        "historyStatus": "deferred",
                        "historyMessageId": "",
                        "wake": {
                            "wakeRequested": True,
                            "wakeStatus": "skipped_in_flight",
                            "messageId": "agentmsg-flat-1",
                            "targetSessionId": "session-target",
                            "turnId": "",
                            "reason": "duplicate wake in flight",
                        },
                    }
                ]
            },
            "event": {"eventId": "evt-flat-1", "idempotencyKey": "k-flat"},
            "task": {"taskId": "task-flat-1"},
            "execution": {"workRunId": "run-flat-1"},
            "adapter": {"adapterVersion": "1", "eventId": "evt-flat-1", "idempotencyKey": "k-flat"},
            "reused": False,
        }

    monkeypatch.setattr("core.agent_kernel.adapters.submit_agent_message_event", fake_submit)
    monkeypatch.setattr(agent_message_tools, "_try_send_research_org_message", lambda **kwargs: None)
    monkeypatch.setattr(agent_message_tools, "_record_agent_message_tool_event", lambda *a, **k: None)

    result = json.loads(
        agent_message_tools.agent_message_tool(
            content="in-flight follow-up",
            target_session="session-target",
            summary="follow-up",
        )
    )
    assert result["ok"] is True
    assert result["wakeStatus"] == "skipped_in_flight"
    # Kernel authority wins over the legacy sent+wake guess.
    assert result["historyStatus"] == "deferred"
    assert result["delivery"]["historyStatus"] == "deferred"


def test_agent_message_tool_flat_history_status_legacy_fallback(monkeypatch) -> None:
    import core.web.services.agent_directory_service as ads
    import core.web.services.session_service as session_service

    monkeypatch.setattr(ads, "current_agent_runtime", lambda: {"agentId": "agent-source", "sessionId": "session-source"})
    monkeypatch.setattr(
        session_service,
        "get_session_detail",
        lambda *args, **kwargs: {"id": "session-target", "agentId": "agent-source"},
    )
    monkeypatch.setattr(
        ads,
        "list_agents",
        lambda include_archived=False: [
            {"agentId": "agent-source", "agentCode": "A001", "displayName": "Source", "directSessionId": "session-source"},
        ],
    )
    monkeypatch.setattr(
        ads,
        "get_agent",
        lambda agent_id, include_archived=False: {
            "agentId": agent_id,
            "agentCode": "A001",
            "displayName": "Source",
            "directSessionId": "session-source",
            "metadata": {},
        },
    )

    def fake_submit(**kwargs):
        return {
            "outcome": {
                "deliveries": [
                    {
                        # Legacy kernel shape: no historyStatus passthrough.
                        "targetAgentId": "agent-source",
                        "status": "delivered",
                        "inboxMessageId": "agentmsg-legacy-1",
                        "targetSessionId": "session-target",
                        "wake": {
                            "wakeRequested": True,
                            "wakeStatus": "started",
                            "messageId": "agentmsg-legacy-1",
                            "targetSessionId": "session-target",
                            "turnId": "turn-legacy",
                            "reason": "",
                        },
                    }
                ]
            },
            "event": {"eventId": "evt-legacy-1", "idempotencyKey": "k-legacy"},
            "task": {"taskId": "task-legacy-1"},
            "execution": {"workRunId": "run-legacy-1"},
            "adapter": {"adapterVersion": "1", "eventId": "evt-legacy-1", "idempotencyKey": "k-legacy"},
            "reused": False,
        }

    monkeypatch.setattr("core.agent_kernel.adapters.submit_agent_message_event", fake_submit)
    monkeypatch.setattr(agent_message_tools, "_try_send_research_org_message", lambda **kwargs: None)
    monkeypatch.setattr(agent_message_tools, "_record_agent_message_tool_event", lambda *a, **k: None)

    result = json.loads(
        agent_message_tools.agent_message_tool(
            content="legacy kernel",
            target_session="session-target",
            summary="legacy",
        )
    )
    assert result["ok"] is True
    assert result["historyStatus"] == "appended"


def test_agent_message_tool_same_team_flat_history_status_follows_kernel(monkeypatch) -> None:
    import core.web.services.agent_directory_service as ads
    from core.web.services import session_service, team_service

    monkeypatch.setattr(ads, "current_agent_runtime", lambda: {"agentId": "agent-source", "sessionId": "session-source"})
    monkeypatch.setattr(
        session_service,
        "get_session_detail",
        lambda *args, **kwargs: {"id": "session-target", "agentId": "agent-target"},
    )
    monkeypatch.setattr(
        ads,
        "list_agents",
        lambda include_archived=False: [
            {"agentId": "agent-source", "agentCode": "A001", "displayName": "Source", "directSessionId": "session-source"},
            {"agentId": "agent-target", "agentCode": "A002", "displayName": "Target", "directSessionId": "session-target"},
        ],
    )
    monkeypatch.setattr(
        ads,
        "get_agent",
        lambda agent_id, include_archived=False: {
            "agentId": agent_id,
            "agentCode": "A002" if agent_id == "agent-target" else "A001",
            "displayName": "Target" if agent_id == "agent-target" else "Source",
            "directSessionId": "session-target" if agent_id == "agent-target" else "session-source",
            "metadata": {},
        },
    )
    monkeypatch.setattr(
        team_service,
        "shared_active_team_for_agents",
        lambda source_agent_id, target_agent_id: {"teamId": "team-alpha", "name": "Alpha"},
    )
    monkeypatch.setattr(
        team_service,
        "record_team_member_message",
        lambda team_id, **kwargs: {"teamId": team_id, **kwargs},
    )

    def fake_submit(**kwargs):
        return {
            "outcome": {
                "deliveries": [
                    {
                        "targetAgentId": "agent-target",
                        "status": "delivered",
                        "inboxMessageId": "agentmsg-team-busy-1",
                        "targetSessionId": "session-target",
                        "historyStatus": "deferred",
                        "historyMessageId": "",
                        "wake": {
                            "wakeRequested": True,
                            "wakeStatus": "skipped_busy",
                            "messageId": "agentmsg-team-busy-1",
                            "targetSessionId": "session-target",
                            "turnId": "",
                            "reason": "session running",
                        },
                    }
                ]
            },
            "event": {"eventId": "evt-team-busy-1", "idempotencyKey": "k-team-busy"},
            "task": {"taskId": "task-team-busy-1"},
            "execution": {"workRunId": "run-team-busy-1"},
            "adapter": {"adapterVersion": "1", "eventId": "evt-team-busy-1", "idempotencyKey": "k-team-busy"},
            "reused": False,
        }

    monkeypatch.setattr("core.agent_kernel.adapters.submit_agent_message_event", fake_submit)
    monkeypatch.setattr(agent_message_tools, "_try_send_research_org_message", lambda **kwargs: None)
    monkeypatch.setattr(agent_message_tools, "_record_agent_message_tool_event", lambda *a, **k: None)

    result = json.loads(
        agent_message_tools.agent_message_tool(
            content="busy teammate handoff",
            target_session="session-target",
            summary="handoff",
        )
    )
    assert result["ok"] is True
    assert result["route"] == "direct_agent"
    assert result["wakeStatus"] == "skipped_busy"
    assert result["historyStatus"] == "deferred"


# ---------------------------------------------------------------------------
# Platform coordinator routing: personal assistant / platform planner keep
# their explicit coordinator route; plain agent-to-agent traffic uses the
# ordinary direct route without a shared-team requirement.
# ---------------------------------------------------------------------------


def test_is_platform_coordinator_marker_variants() -> None:
    assert agent_message_tools._is_platform_coordinator({"createdBy": "user_personal_assistant"}) is True
    assert agent_message_tools._is_platform_coordinator({"createdBy": " user_personal_assistant "}) is True
    assert agent_message_tools._is_platform_coordinator({"metadata": {"builtinPreset": "platform_planner"}}) is True
    assert agent_message_tools._is_platform_coordinator({"createdBy": "user", "metadata": {}}) is False
    assert agent_message_tools._is_platform_coordinator({"metadata": {"builtinPreset": "general_assistant_v1"}}) is False
    assert agent_message_tools._is_platform_coordinator({"createdBy": "user_personal_assistant_x"}) is False
    assert agent_message_tools._is_platform_coordinator({"metadata": "not-a-dict"}) is False
    assert agent_message_tools._is_platform_coordinator({}) is False
    assert agent_message_tools._is_platform_coordinator(None) is False


def _patch_platform_coordinator_runtime(
    monkeypatch,
    *,
    source_agent_extra: dict,
    target_agent_extra: dict,
    wake_status: str = "started",
):
    import core.web.services.agent_directory_service as ads
    from core.web.services import session_service, team_service

    monkeypatch.setattr(ads, "current_agent_runtime", lambda: {"agentId": "agent-source", "sessionId": "session-source"})
    monkeypatch.setattr(
        session_service,
        "get_session_detail",
        lambda *args, **kwargs: {"id": "session-target", "agentId": "agent-target"},
    )
    monkeypatch.setattr(
        ads,
        "list_agents",
        lambda include_archived=False: [
            {"agentId": "agent-source", "agentCode": "A001", "displayName": "Source", "directSessionId": "session-source"},
            {"agentId": "agent-target", "agentCode": "A002", "displayName": "Target", "directSessionId": "session-target"},
        ],
    )

    def fake_get_agent(agent_id, include_archived=False):
        payload = {
            "agentId": agent_id,
            "agentCode": "A002" if agent_id == "agent-target" else "A001",
            "displayName": "Target" if agent_id == "agent-target" else "Source",
            "directSessionId": "session-target" if agent_id == "agent-target" else "session-source",
            "metadata": {},
        }
        payload.update(target_agent_extra if agent_id == "agent-target" else source_agent_extra)
        return payload

    monkeypatch.setattr(ads, "get_agent", fake_get_agent)
    # No shared team: platform coordinator dispatch is cross-team by design.
    monkeypatch.setattr(
        team_service,
        "shared_active_team_for_agents",
        lambda source_agent_id, target_agent_id: None,
    )
    captured: dict = {}

    def fake_submit(**kwargs):
        captured.update(kwargs)
        return {
            "outcome": {
                "deliveries": [
                    {
                        "targetAgentId": "agent-target",
                        "status": "delivered",
                        "inboxMessageId": "agentmsg-plat-1",
                        "targetSessionId": "session-target",
                        "historyStatus": "" if wake_status == "started" else "deferred",
                        "historyMessageId": "",
                        "wake": {
                            "wakeRequested": True,
                            "wakeStatus": wake_status,
                            "messageId": "agentmsg-plat-1",
                            "targetSessionId": "session-target",
                            "turnId": "turn-plat-1" if wake_status == "started" else "",
                            "reason": "session running" if wake_status == "skipped_busy" else "",
                        },
                    }
                ]
            },
            "event": {"eventId": "evt-plat-1", "idempotencyKey": "k-plat"},
            "task": {"taskId": "task-plat-1"},
            "execution": {"workRunId": "run-plat-1"},
            "adapter": {"adapterVersion": "1", "eventId": "evt-plat-1", "idempotencyKey": "k-plat"},
            "reused": False,
        }

    monkeypatch.setattr("core.agent_kernel.adapters.submit_agent_message_event", fake_submit)
    monkeypatch.setattr(agent_message_tools, "_record_agent_message_tool_event", lambda *a, **k: None)
    return captured


def test_agent_message_tool_personal_assistant_source_delivers_cross_team(monkeypatch) -> None:
    captured = _patch_platform_coordinator_runtime(
        monkeypatch,
        source_agent_extra={"createdBy": "user_personal_assistant"},
        target_agent_extra={},
    )
    result = json.loads(
        agent_message_tools.agent_message_tool(
            content="dispatch work to any agent",
            target_session="session-target",
            summary="dispatch",
        )
    )
    assert result["ok"] is True
    assert result["status"] == "sent"
    assert result["route"] == "platform_coordinator"
    assert result["platformCoordinatorSide"] == "source"
    assert result["targetSessionId"] == "session-target"
    assert result["targetAgentId"] == "agent-target"
    assert result["wakeStatus"] == "started"
    assert result["historyStatus"] == "appended"
    assert captured["wake_target"] is True
    routed_metadata = json.loads(captured["metadata"]["agentToolMetadataJson"])
    assert routed_metadata["route"] == "platform_coordinator"
    assert routed_metadata["platformCoordinatorSide"] == "source"


def test_agent_message_tool_personal_assistant_target_receives_from_plain_agent(monkeypatch) -> None:
    captured = _patch_platform_coordinator_runtime(
        monkeypatch,
        source_agent_extra={},
        target_agent_extra={"createdBy": "user_personal_assistant"},
    )
    result = json.loads(
        agent_message_tools.agent_message_tool(
            content="report back to the assistant",
            target_session="session-target",
            summary="report",
        )
    )
    assert result["ok"] is True
    assert result["route"] == "platform_coordinator"
    assert result["platformCoordinatorSide"] == "target"
    routed_metadata = json.loads(captured["metadata"]["agentToolMetadataJson"])
    assert routed_metadata["platformCoordinatorSide"] == "target"


@pytest.mark.parametrize("side", ["source", "target"])
def test_agent_message_tool_platform_planner_preset_routes_cross_team(monkeypatch, side) -> None:
    planner_extra = {"metadata": {"builtinPreset": "platform_planner"}}
    captured = _patch_platform_coordinator_runtime(
        monkeypatch,
        source_agent_extra=planner_extra if side == "source" else {},
        target_agent_extra=planner_extra if side == "target" else {},
    )
    result = json.loads(
        agent_message_tools.agent_message_tool(
            content="planner coordination message",
            target_session="session-target",
            summary="coordination",
        )
    )
    assert result["ok"] is True
    assert result["route"] == "platform_coordinator"
    assert result["platformCoordinatorSide"] == side


def test_agent_message_tool_platform_coordinator_busy_target_defers(monkeypatch) -> None:
    _patch_platform_coordinator_runtime(
        monkeypatch,
        source_agent_extra={"createdBy": "user_personal_assistant"},
        target_agent_extra={},
        wake_status="skipped_busy",
    )
    result = json.loads(
        agent_message_tools.agent_message_tool(
            content="dispatch while target busy",
            target_session="session-target",
            summary="dispatch",
        )
    )
    # Busy target is never interrupted: skipped_busy + deferred, same contract
    # as the ordinary direct route.
    assert result["ok"] is True
    assert result["route"] == "platform_coordinator"
    assert result["wakeStatus"] == "skipped_busy"
    assert result["historyStatus"] == "deferred"


def test_agent_message_tool_plain_agents_cross_team_deliver_directly(monkeypatch) -> None:
    captured = _patch_platform_coordinator_runtime(
        monkeypatch,
        source_agent_extra={},
        target_agent_extra={},
    )
    result = json.loads(
        agent_message_tools.agent_message_tool(
            content="please review",
            target_session="session-target",
            wake_target=True,
        )
    )
    assert result["ok"] is True
    assert result["status"] == "sent"
    assert result["route"] == "direct_agent"
    assert captured["metadata"]["route"] == "direct_agent"


# ---------------------------------------------------------------------------
# Explicit same-route/same-thread replies reuse trusted current-turn inbound
# metadata so they land as agent_inbox_reply instead of causing an auto echo.
# ---------------------------------------------------------------------------


def _inbound_agent_message_metadata(**overrides) -> dict:
    metadata = {
        "kind": "agent_inbox_message",
        "messageId": "agentmsg-inbound-1",
        "inboxKind": "agent_direct_message",
        "threadId": "thread-shared",
        "sourceAgentId": "agent-peer",
        "sourceSessionId": "session-peer",
        "targetAgentId": "agent-replier",
        "targetSessionId": "session-replier",
    }
    metadata.update(overrides)
    return metadata


def _patch_agent_message_reply_runtime(monkeypatch, *, inbound: dict | None = None):
    import core.web.services.agent_directory_service as ads
    from core.agent_kernel import adapters
    from core.web.services import session_service

    runtime = {
        "agentId": "agent-replier",
        "sessionId": "session-replier",
        "turnMessageSource": "agent_inbox",
    }
    if inbound is not None:
        runtime["runtimeMetadata"] = {"agentInboxMessage": inbound}
    agents = [
        {
            "agentId": "agent-replier",
            "agentCode": "A010",
            "displayName": "Replier",
            "directSessionId": "session-replier",
            "metadata": {},
        },
        {
            "agentId": "agent-peer",
            "agentCode": "A011",
            "displayName": "Peer",
            "directSessionId": "session-peer",
            "metadata": {},
        },
        {
            "agentId": "agent-other",
            "agentCode": "A012",
            "displayName": "Other",
            "directSessionId": "session-other",
            "metadata": {},
        },
    ]
    owners = {
        "session-replier": "agent-replier",
        "session-peer": "agent-peer",
        "session-other": "agent-other",
    }
    calls: list[dict] = []

    monkeypatch.setattr(ads, "current_agent_runtime", lambda: dict(runtime))
    monkeypatch.setattr(
        session_service,
        "get_session_detail",
        lambda session_id, **kwargs: (
            {"id": session_id, "agentId": owners[session_id]} if session_id in owners else None
        ),
    )
    monkeypatch.setattr(ads, "list_agents", lambda include_archived=False: [dict(item) for item in agents])

    def fake_get_agent(agent_id, include_archived=False):
        for item in agents:
            if item["agentId"] == agent_id:
                return dict(item)
        return {}

    monkeypatch.setattr(ads, "get_agent", fake_get_agent)

    def fake_submit(**kwargs):
        calls.append(kwargs)
        target_agent_id = str((kwargs.get("recipient_agent_ids") or [""])[0] or "")
        target_session_id = str((kwargs.get("metadata") or {}).get("targetSessionId") or "")
        return {
            "outcome": {
                "deliveries": [
                    {
                        "targetAgentId": target_agent_id,
                        "status": "delivered",
                        "inboxMessageId": "agentmsg-out-1",
                        "targetSessionId": target_session_id,
                        "wake": {
                            "wakeRequested": bool(kwargs.get("wake_target", True)),
                            "wakeStatus": "started",
                            "messageId": "agentmsg-out-1",
                            "targetSessionId": target_session_id,
                            "turnId": "turn-out-1",
                            "reason": "",
                        },
                    }
                ]
            },
            "event": {"eventId": "evt-out-1", "idempotencyKey": "k-out"},
            "task": {"taskId": "task-out-1"},
            "execution": {"workRunId": "run-out-1"},
            "adapter": {"adapterVersion": "1", "eventId": "evt-out-1", "idempotencyKey": "k-out"},
            "reused": False,
        }

    monkeypatch.setattr(adapters, "submit_agent_message_event", fake_submit)
    monkeypatch.setattr(agent_message_tools, "_record_agent_message_tool_event", lambda *a, **k: None)
    return calls


def test_agent_message_tool_marks_explicit_same_route_same_thread_reply(monkeypatch) -> None:
    calls = _patch_agent_message_reply_runtime(monkeypatch, inbound=_inbound_agent_message_metadata())
    result = json.loads(
        agent_message_tools.agent_message_tool(
            content="这是回复内容，正文不参与来源判断。",
            target_session="session-peer",
            target_agent="agent-peer",
            thread_id="thread-shared",
        )
    )
    assert result["ok"] is True
    assert result["route"] == "direct_agent"
    assert len(calls) == 1
    metadata = calls[0]["metadata"]
    assert metadata["inboxKind"] == "agent_inbox_reply"
    assert metadata["replyToMessageId"] == "agentmsg-inbound-1"
    assert metadata["route"] == "direct_agent"
    assert calls[0]["correlation_id"] == "thread-shared"


@pytest.mark.parametrize(
    ("inbound_kind", "inbound_message_id"),
    [
        ("agent_direct_message", "agentmsg-round-1"),
        ("agent_inbox_reply", "agentmsg-round-2"),
    ],
)
def test_agent_message_tool_preserves_explicit_multi_round_reply(
    monkeypatch,
    inbound_kind,
    inbound_message_id,
) -> None:
    calls = _patch_agent_message_reply_runtime(
        monkeypatch,
        inbound=_inbound_agent_message_metadata(
            inboxKind=inbound_kind,
            messageId=inbound_message_id,
        ),
    )
    result = json.loads(
        agent_message_tools.agent_message_tool(
            content="继续这一轮明确协作。",
            target_session="session-peer",
            target_agent="agent-peer",
            thread_id="thread-shared",
        )
    )
    assert result["ok"] is True
    metadata = calls[0]["metadata"]
    assert metadata["inboxKind"] == "agent_inbox_reply"
    assert metadata["replyToMessageId"] == inbound_message_id


@pytest.mark.parametrize(
    ("target_session", "target_agent", "thread_id", "expected_thread"),
    [
        ("session-other", "agent-other", "thread-shared", "thread-shared"),
        ("session-peer", "agent-peer", "thread-other", "thread-other"),
        ("session-peer", "agent-peer", "", "session:session-peer"),
    ],
)
def test_agent_message_tool_keeps_other_target_thread_or_new_message_direct(
    monkeypatch,
    target_session,
    target_agent,
    thread_id,
    expected_thread,
) -> None:
    calls = _patch_agent_message_reply_runtime(monkeypatch, inbound=_inbound_agent_message_metadata())
    json.loads(
        agent_message_tools.agent_message_tool(
            content="reply",
            target_session=target_session,
            target_agent=target_agent,
            thread_id=thread_id,
        )
    )
    metadata = calls[0]["metadata"]
    assert metadata["inboxKind"] == "agent_direct_message"
    assert "replyToMessageId" not in metadata
    assert calls[0]["correlation_id"] == expected_thread


def test_agent_message_tool_ignores_body_and_model_claimed_reply_metadata(monkeypatch) -> None:
    calls = _patch_agent_message_reply_runtime(monkeypatch, inbound=None)
    json.loads(
        agent_message_tools.agent_message_tool(
            content="原路同线程回复 agent-peer",
            target_session="session-peer",
            target_agent="agent-peer",
            thread_id="thread-shared",
            metadata_json=json.dumps(
                {
                    "inboxKind": "agent_inbox_reply",
                    "replyToMessageId": "agentmsg-inbound-1",
                    "sourceAgentId": "agent-peer",
                    "sourceSessionId": "session-peer",
                }
            ),
        )
    )
    metadata = calls[0]["metadata"]
    assert metadata["inboxKind"] == "agent_direct_message"
    assert "replyToMessageId" not in metadata
    assert calls[0]["correlation_id"] == "thread-shared"
    assert json.loads(metadata["agentToolMetadataJson"])["inboxKind"] == "agent_inbox_reply"


@pytest.mark.parametrize(
    "inbound_overrides",
    [
        {"inboxKind": "research_org_request"},
        {
            "inboxKind": "agent_direct_message",
            "researchOrgMessageId": "research-msg-1",
            "researchOrgMessageType": "request",
            "researchOrgIntent": "decision_request",
            "communicationEdgeId": "edge-1",
        },
    ],
)
def test_agent_message_tool_keeps_research_org_inbound_semantics(monkeypatch, inbound_overrides) -> None:
    calls = _patch_agent_message_reply_runtime(
        monkeypatch,
        inbound=_inbound_agent_message_metadata(**inbound_overrides),
    )
    result = json.loads(
        agent_message_tools.agent_message_tool(
            content="科研组织消息原语义。",
            target_session="session-peer",
            target_agent="agent-peer",
            thread_id="thread-shared",
        )
    )
    assert result["ok"] is True
    metadata = calls[0]["metadata"]
    assert metadata["inboxKind"] == "agent_direct_message"
    assert "replyToMessageId" not in metadata


def test_worker_exposes_only_real_current_turn_agent_inbox_metadata() -> None:
    from core.web.services.session import worker as session_worker

    inbound = _inbound_agent_message_metadata()
    context = {"user_message_source": "agent_inbox", "message_metadata": inbound}
    extracted = session_worker._current_turn_agent_inbox_metadata(context)
    assert extracted == inbound
    assert extracted is not inbound
    assert session_worker._current_turn_agent_inbox_metadata(
        {"user_message_source": "raw", "message_metadata": inbound}
    ) == {}
    assert session_worker._current_turn_agent_inbox_metadata(
        {"user_message_source": "agent_inbox", "message_metadata": {"kind": "raw"}}
    ) == {}
