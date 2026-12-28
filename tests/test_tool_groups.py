"""Per-attempt model tools must not become a second source of authority."""

from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from core.llm.schema import sanitize_tool_schema
from core.llm.types import CanonicalItemIdentity, CanonicalToolCall, TurnOutcome
from core.orchestration.tool_authorization_binding import EXECUTION_DENY_HINT_PREFIX
from core.orchestration.tool_groups import group_attempt_tools
from tools.Key_Tools import create_key_tools


@pytest.fixture(scope="module")
def native():
    return {t.name: t for t in create_key_tools()}


def outcome(name, args):
    identity = CanonicalItemIdentity("s", "t", "i", 0, "item")
    call = CanonicalToolCall(identity, "id", name, args, "provider-id")
    return TurnOutcome(
        kind="tool_calls",
        identity=identity,
        tool_calls=(call,),
        pending_tool_call_ids=("id",),
        terminal_event_seen=True,
    )


def test_catalog_and_round_trip(native):
    tools = list(native.values())
    original = SimpleNamespace(bound_tools=tools)
    client, groups = group_attempt_tools(original)
    assert original.bound_tools is tools and client is not original
    schemas = [
        sanitize_tool_schema(t)["function"]
        for t in client.bound_tools
        if isinstance(t, dict)
    ]
    expected = {
        "terminal_tool": 3,
        "workspace_edit_tool": 3,
        "git_inspect_tool": 3,
        "knowledge_governance_tool": 5,
        "memory_lookup_tool": 4,
        "public_search_tool": 5,
    }
    assert {s["name"]: len(s["parameters"]["properties"]) for s in schemas} == expected
    assert len(client.bound_tools) == len(tools) - 17
    assert native["web_fetch_tool"] in client.bound_tools
    for schema in schemas:
        for action, spec in schema["parameters"]["properties"].items():
            name = groups.routes[schema["name"]][action]
            original_schema = native[name].args_schema.model_json_schema()
            assert spec["properties"].keys() == original_schema["properties"].keys()
            assert spec.get("required", []) == original_schema.get("required", [])
            args = {"sample": [{"nested": True}]}
            raw = outcome(schema["name"], {action: args})
            decoded = groups.restore(raw)
            (call,) = decoded.tool_calls
            assert (call.name, call.copy_arguments()) == (name, args)
            assert (call.call_id, call.provider_item_id) == ("id", "provider-id")
            assert decoded.pending_tool_call_ids == ("id",)
            assert raw.tool_calls[0].name == schema["name"]


@pytest.mark.parametrize(
    "args",
    [
        {},
        {"private": {}},
        {"lookup": "bad"},
        {"lookup": {}, "private": {}},
        {"search_memory_tool": {}},
    ],
)
def test_only_selected_operation_can_decode(native, args):
    client, groups = group_attempt_tools(
        SimpleNamespace(bound_tools=[native["unified_memory_search_tool"]])
    )
    assert set(client.bound_tools[0]["function"]["parameters"]["properties"]) == {
        "lookup"
    }
    raw = outcome("memory_lookup_tool", args)
    assert groups.restore(raw).tool_calls[0].name == "memory_lookup_tool"


def test_no_cross_attempt_grant_or_collision(native):
    private = native["search_agent_private_memory_tool"]
    denied = private.model_copy(
        update={"description": "private" + EXECUTION_DENY_HINT_PREFIX + "blocked"}
    )
    collision = {"type": "function", "function": {"name": "memory_lookup_tool"}}
    for tools in ([], [collision, private], [native["web_fetch_tool"]]):
        original = SimpleNamespace(bound_tools=tools)
        assert group_attempt_tools(original)[0] is original
    _, first = group_attempt_tools(SimpleNamespace(bound_tools=[private]))
    _, second = group_attempt_tools(
        SimpleNamespace(bound_tools=[denied, native["search_memory_tool"]])
    )
    raw = outcome("memory_lookup_tool", {"private": {"query": "test"}})
    assert first.restore(raw).tool_calls[0].name == private.name
    assert second.restore(raw).tool_calls[0].name == "memory_lookup_tool"


def test_history_projection_preserves_native_transcript(native):
    name = "get_recent_changes_tool"
    _, groups = group_attempt_tools(SimpleNamespace(bound_tools=[native[name]]))
    messages = [
        AIMessage(
            content="", tool_calls=[{"id": "i", "name": name, "args": {"limit": 1}}]
        ),
        ToolMessage(content="ok", name=name, tool_call_id="i"),
    ]
    ai, tool = groups.history(messages)
    assert ai.tool_calls[0]["args"] == {"changes": {"limit": 1}}
    assert ai.tool_calls[0]["name"] == tool.name == "git_inspect_tool"
    assert ai.tool_calls[0]["id"] == tool.tool_call_id == "i"
    assert messages[0].tool_calls[0]["name"] == messages[1].name == name


def test_visible_but_denied_edits_are_not_model_choices(native):
    denied = [
        native[name].model_copy(
            update={"description": "edit" + EXECUTION_DENY_HINT_PREFIX + "blocked"}
        )
        for name in ("write_file_tool", "apply_patch_tool", "apply_diff_edit_tool")
    ]
    original = SimpleNamespace(bound_tools=[*denied, native["web_fetch_tool"]])
    client, groups = group_attempt_tools(original)
    assert client.bound_tools == [native["web_fetch_tool"]]
    assert not groups.routes and len(original.bound_tools) == 4


@pytest.mark.parametrize("streaming", [False, True])
def test_adapter_restores_before_execution_and_preserves_cached_client(
    native, streaming
):
    from contextlib import nullcontext

    from core.orchestration.turn_llm_adapter import (
        AgentLlmTurnHooks,
        invoke_agent_llm_turn,
    )

    name = "get_recent_changes_tool"
    client = SimpleNamespace(
        bound_tools=[native[name]],
        stream=True,
        profile_id="primary",
        project_outcome_message=lambda result, **kw: result.tool_calls[0].name,
    )

    def invoke(view, messages, **kwargs):
        assert view.bound_tools[0]["function"]["name"] == "git_inspect_tool"
        assert ("on_event" in kwargs) == streaming
        return outcome("git_inspect_tool", {"changes": {"limit": 2}})

    def noop(*args, **kwargs):
        return None

    hooks = AgentLlmTurnHooks(
        get_ui=lambda: SimpleNamespace(
            thinking=lambda label: nullcontext(), add_log=noop
        ),
        llm_cancel_context=lambda checker: nullcontext(),
        raise_if_stop=noop,
        current_stop_reason=lambda: "",
        get_llm_for_mode=lambda **kw: client,
        should_stream=lambda _: streaming,
        build_invocation_context=lambda **kw: SimpleNamespace(
            to_metadata=lambda client=None: {"invocationId": "i"}
        ),
        invoke_outcome=invoke,
        run_streaming_outcome=invoke,
        canonicalize=lambda raw: raw,
        plan_recovery=lambda *a, **kw: pytest.fail("unexpected recovery"),
        record_scene_event=noop,
        record_route_success=noop,
        request_compression=noop,
        debug_logger=SimpleNamespace(error=noop),
        error_logger=SimpleNamespace(log_error=noop),
        config=None,
        force_disable_tools=False,
        stop_error_cls=KeyboardInterrupt,
    )
    result = invoke_agent_llm_turn(messages=[AIMessage(content="hello")], hooks=hooks)
    decoded, execution = result.payload
    assert execution == name and decoded.tool_calls[0].copy_arguments() == {"limit": 2}
    assert client.bound_tools[0] is native[name]


def test_invalid_envelope_gets_actionable_feedback_without_inventing_a_grant(native):
    from core.orchestration.tool_authorization_binding import hidden_tool_call_message

    view, groups = group_attempt_tools(
        SimpleNamespace(bound_tools=[native["unified_memory_search_tool"]])
    )
    schema = view.bound_tools[0]["function"]
    assert '{"lookup":' in schema["description"]
    assert "private" not in schema["description"]
    malformed = outcome(schema["name"], {"query": "wrong level"})
    blocked = groups.restore(malformed).tool_calls[0]
    assert blocked.name == schema["name"]
    hint = hidden_tool_call_message(blocked.name)
    assert "操作对象" in hint and "ToolPolicy" not in hint
    assert "ToolPolicy" in hidden_tool_call_message("unknown_tool")
