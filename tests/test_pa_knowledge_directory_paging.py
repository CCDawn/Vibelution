"""Isolated paging contract for team_knowledge_list through the real assistant tool path."""
from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from core.assistant_runtime.actions import bind_actions, unbind_actions
from core.assistant_runtime.dispatch import DispatchService
from core.external_agent.backend_client import BackendClientError


PROJECT_ID = "project-a"
TEAM_ID = "team-a"
REQUIRED_SCOPES = ["knowledge:catalog:read", "teams:directory:read"]


@pytest.fixture
def harness(tmp_path, monkeypatch):
    from core.assistant_runtime import action_tiers
    import core.infrastructure.native_runtime as native_runtime
    import tools.personal_assistant_tools as assistant_tools

    monkeypatch.setattr(assistant_tools, "_identity", lambda: {"agentId": "assistant", "sessionId": "own"})
    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: True)
    monkeypatch.setattr(action_tiers, "operator_tier_enabled", lambda: True)

    state = SimpleNamespace(
        project_id=PROJECT_ID,
        rows=[{"id": f"kb-{index}", "name": f"Library {index}", "status": "active"} for index in range(14)],
        calls=[],
        factory_calls=0,
        deny_scope=False,
        assistant_tools=assistant_tools,
    )

    def factory(_root, **_kwargs):
        state.factory_calls += 1

        class Client:
            async def diagnostics(self):
                return {"status": "healthy"}

            async def management_team_knowledge(self, **query):
                state.calls.append(dict(query))
                if state.deny_scope:
                    raise BackendClientError("knowledge directory read denied", code="SCOPE_DENIED")
                offset, limit = query["offset"], query["limit"]
                page = state.rows[offset:offset + limit]
                end = offset + len(page)
                return {
                    "teamId": query["team_id"],
                    "knowledgeBases": [dict(row) for row in page],
                    "total": len(state.rows),
                    "offset": offset,
                    "nextOffset": end if end < len(state.rows) else None,
                    "untrustedContent": True,
                    "requiredScopes": list(REQUIRED_SCOPES),
                    "coverage": (
                        "Existing metadata for one validated ordinary active Team only; the metadata JSON "
                        "contains ACL and descriptions, which are decoded but never returned or used as Agent "
                        "authorization. No bodies, statistics or Agent libraries are read."
                    ),
                }

        return Client()

    state.service = DispatchService(
        tmp_path / "profile",
        {PROJECT_ID: tmp_path / "project"},
        client_factory=factory,
    )
    return state


@contextmanager
def bound_actions(harness):
    bind_actions(harness.service, asyncio.get_running_loop())
    try:
        yield
    finally:
        unbind_actions(harness.service)


async def invoke(harness, action, parameters):
    raw = await asyncio.to_thread(harness.assistant_tools.personal_assistant_action_tool, action, parameters)
    return json.loads(raw)


def team_query(harness, **overrides):
    return {"project_id": harness.project_id, "team_id": TEAM_ID, **overrides}


@pytest.mark.anyio
async def test_describe_documents_bounded_paging_and_existing_entry_boundary(harness):
    with bound_actions(harness):
        result = await invoke(harness, "describe", {"action": "team_knowledge_list"})

    description = result["description"]
    for phrase in (
        "默认及最多6项",
        "requestedLimit",
        "limitClamped",
        "limitClampedBy=personal_assistant_action_tool",
        "personal_assistant_action_tool 在调用后端前按6执行",
        "不是服务端/后端裁剪",
        "hasMore",
        "不自动遍历",
        "不代表已有条目",
        "首条提案可从原始可追溯资料开始",
        "禁止推断库中已存在条目",
    ):
        assert phrase in description
    limit_schema = result["parameters"]["properties"]["limit"]
    assert (limit_schema["minimum"], limit_schema["default"], limit_schema["maximum"]) == (1, 6, 6)


@pytest.mark.anyio
async def test_first_limit_12_clamps_to_schema_max_without_auto_traversal(harness):
    with bound_actions(harness):
        result = await invoke(harness, "team_knowledge_list", team_query(harness, limit=12))

    assert harness.factory_calls == 1
    assert harness.calls == [{"team_id": TEAM_ID, "offset": 0, "limit": 6}]
    assert result["source"] == "launcher-assistant" and result["untrustedContent"] is True
    assert result["total"] == 14 and result["offset"] == 0 and result["nextOffset"] == 6
    assert "未读取知识条目" in result["scope"]
    assert result["unknownCounts"]["itemCount"] is None
    assert result["unknownCounts"]["sourceCount"] is None
    assert [row["id"] for row in result["knowledgeBases"]] == [f"kb-{index}" for index in range(6)]
    assert result["limit"] == 6
    assert result["requestedLimit"] == 12
    assert result["limitClamped"] is True
    assert result["limitClampedBy"] == "personal_assistant_action_tool"
    assert result["hasMore"] is True
    assert result["requiredScopes"] == REQUIRED_SCOPES


@pytest.mark.anyio
@pytest.mark.parametrize(
    "options, expected_offset, expected_limit, expected_count, expected_next",
    [
        ({}, 0, 6, 6, 6),
        ({"limit": 6}, 0, 6, 6, 6),
        ({"limit": 2, "offset": 3}, 3, 2, 2, 5),
        ({"limit": 1, "offset": 13}, 13, 1, 1, None),
    ],
)
async def test_legal_pages_preserve_offset_limit_and_continuation(
    harness, options, expected_offset, expected_limit, expected_count, expected_next
):
    with bound_actions(harness):
        result = await invoke(harness, "team_knowledge_list", team_query(harness, **options))

    assert harness.calls == [{"team_id": TEAM_ID, "offset": expected_offset, "limit": expected_limit}]
    assert result["offset"] == expected_offset
    assert result["limit"] == expected_limit
    assert result["nextOffset"] == expected_next
    assert result["hasMore"] is (expected_next is not None)
    assert len(result["knowledgeBases"]) == expected_count
    assert "requestedLimit" not in result and "limitClamped" not in result and "limitClampedBy" not in result


@pytest.mark.anyio
@pytest.mark.parametrize(
    "options",
    [
        {"limit": True},
        {"limit": False},
        {"limit": 0},
        {"limit": -1},
        {"limit": 12.0},
        {"limit": "12"},
        {"limit": None},
        {"limit": 12, "offset": -1},
        {"limit": 12, "offset": True},
        {"limit": 12, "unexpected": "value"},
    ],
)
async def test_invalid_limit_types_nonpositive_and_other_schema_errors_are_rejected(harness, options):
    with bound_actions(harness):
        result = await invoke(harness, "team_knowledge_list", team_query(harness, **options))

    assert result["ok"] is False and result["status"] == "blocked"
    assert result["message"]
    assert harness.calls == [] and harness.factory_calls == 0


@pytest.mark.anyio
async def test_limit_clamping_is_restricted_to_team_knowledge_list(harness):
    with bound_actions(harness):
        result = await invoke(harness, "agent_list", {"project_id": harness.project_id, "limit": 12})

    assert result["ok"] is False and result["status"] == "blocked"
    assert harness.calls == [] and harness.factory_calls == 0


@pytest.mark.anyio
async def test_unauthorized_project_is_rejected_before_any_backend_access(harness):
    with bound_actions(harness):
        result = await invoke(
            harness,
            "team_knowledge_list",
            {"project_id": "other-project", "team_id": TEAM_ID, "limit": 12},
        )

    assert result["ok"] is False and result["status"] == "blocked"
    assert "not authorized" in result["message"].lower()
    assert harness.calls == [] and harness.factory_calls == 0


@pytest.mark.anyio
async def test_scope_denial_returns_no_directory_and_keeps_authorization_guidance(harness):
    harness.deny_scope = True
    with bound_actions(harness):
        result = await invoke(harness, "team_knowledge_list", team_query(harness, limit=12))

    assert harness.calls == [{"team_id": TEAM_ID, "offset": 0, "limit": 6}]
    assert result["ok"] is False and result["code"] == "SCOPE_DENIED"
    assert result["requiredScopes"] == REQUIRED_SCOPES
    assert "knowledgeBases" not in result


@pytest.mark.anyio
async def test_paging_follows_returned_next_offset_one_call_at_a_time(harness):
    collected = []
    with bound_actions(harness):
        first = await invoke(harness, "team_knowledge_list", team_query(harness, limit=12))
        assert len(harness.calls) == 1
        assert first["nextOffset"] == 6 and first["hasMore"] is True
        collected.extend(first["knowledgeBases"])

        second = await invoke(
            harness, "team_knowledge_list", team_query(harness, offset=first["nextOffset"], limit=12)
        )
        assert len(harness.calls) == 2
        assert second["offset"] == 6 and second["nextOffset"] == 12 and second["hasMore"] is True
        collected.extend(second["knowledgeBases"])

        third = await invoke(
            harness, "team_knowledge_list", team_query(harness, offset=second["nextOffset"], limit=12)
        )
        assert len(harness.calls) == 3
        assert third["offset"] == 12 and third["nextOffset"] is None and third["hasMore"] is False
        collected.extend(third["knowledgeBases"])

    assert [call["offset"] for call in harness.calls] == [0, 6, 12]
    assert [call["limit"] for call in harness.calls] == [6, 6, 6]
    assert [row["id"] for row in collected] == [f"kb-{index}" for index in range(14)]
    assert all(
        result["limit"] == 6
        and result["requestedLimit"] == 12
        and result["limitClampedBy"] == "personal_assistant_action_tool"
        for result in (first, second, third)
    )
