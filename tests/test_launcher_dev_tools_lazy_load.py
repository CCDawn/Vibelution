"""Launcher personal-assistant lazy loading for the 15 development tools."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import agent as agent_module
from agent import AgentRuntime
from core.authorization.tool_authorization_service import install_execution_authorization
from core.authorization.tool_policy_evaluator import evaluate_tool_policy, normalize_legacy_tool_policy
from core.authorization.tool_policy_models import TurnToolGrant
from core.orchestration import dev_tool_lazy_loading as lazy
from core.orchestration.tool_lifecycle import ToolLifecycleBridge
from core.web.services import agent_directory_service
from core.web.services import personal_assistant_service as personal
from core.web.services import tool_catalog
from core.web.services.session import tool_approvals
from tests.test_assistant_runtime_native import TEST_MODEL_CONFIG, _run as _run_native_isolated


LAUNCHER_BASE_TOOLS = (
    "personal_assistant_action_tool",
    "personal_assistant_manage_tool",
    "personal_affairs_tool",
    "append_personal_memory_tool",
    "supersede_personal_memory_tool",
    "search_agent_private_memory_tool",
    "compress_context_tool",
    "personal_assistant_computer_observe_tool",
    "personal_assistant_computer_action_tool",
)
LOADER_NAME = lazy.LAUNCHER_DEV_TOOLBOX_TOOL_NAME


@pytest.fixture(autouse=True)
def _reset_lazy_state():
    lazy.reset_lazy_dev_tool_state()
    yield
    lazy.reset_lazy_dev_tool_state()


@pytest.fixture
def turn_env(monkeypatch):
    state = {
        "agentId": "agent-launcher",
        "sessionId": "session-launcher",
        "turnId": "turn-1",
        "executableTools": tuple([*LAUNCHER_BASE_TOOLS, *lazy.LAZY_DEV_TOOL_NAMES, LOADER_NAME]),
    }
    monkeypatch.setattr(agent_directory_service, "current_agent_runtime", lambda: dict(state))
    from core.authorization import tool_authorization_service

    monkeypatch.setattr(
        tool_authorization_service,
        "current_execution_authorization",
        lambda: SimpleNamespace(
            agent_id=state["agentId"],
            turn_id=state["turnId"],
            executable_tools=tuple(state["executableTools"]),
            decision_fingerprint="decision-lazy-test",
            approval_requirements=(),
        ),
    )
    return state


def _launcher_tool_names() -> list[str]:
    return [*LAUNCHER_BASE_TOOLS, LOADER_NAME, *lazy.LAZY_DEV_TOOL_NAMES]


class _RecordingLLM:
    profile_id = "primary"

    def __init__(self):
        self.bound = []

    def bind_tools(self, tools):
        names = [str(getattr(tool, "name", "") or "") for tool in tools]
        self.bound.append(names)
        return SimpleNamespace(names=names, tools=list(tools), profile_id="primary")


def _runtime_with_tools(
    *, binding: dict[str, str], turn_id: str, lazy_enabled: bool = True
) -> tuple[AgentRuntime, _RecordingLLM]:
    instance = AgentRuntime.__new__(AgentRuntime)
    instance.runtime_agent_binding = dict(binding)
    instance._active_turn_identity = turn_id
    instance.key_tools = [SimpleNamespace(name=name) for name in _launcher_tool_names()]
    instance._key_tool_map = {tool.name: tool for tool in instance.key_tools}
    instance.key_tool_maps = set(instance._key_tool_map)
    instance._lazy_dev_tools_enabled = lazy_enabled
    instance._turn_allowed_tool_names = None
    instance._active_goal = ""
    instance._allow_session_subagent_auto_delegation = False
    instance.config = SimpleNamespace(llm=SimpleNamespace(model_dump=lambda *args, **kwargs: {}))
    llm = _RecordingLLM()
    instance._get_or_create_agent_llm_client_by_key = lambda key, factory=None: llm
    instance._init_llm()
    return instance, llm


def test_lazy_dev_tool_catalog_matches_personal_assistant_dev_tools():
    assert tuple(lazy.LAZY_DEV_TOOL_NAMES) == tuple(personal.DEV_TOOLS)
    assert len(lazy.LAZY_DEV_TOOL_NAMES) == 15
    for name, metadata in lazy.DEV_TOOL_CATALOG.items():
        assert set(metadata) == {"group", "purpose", "risk"}, name
        assert metadata["risk"] in {"read", "write", "execute"}, name
        assert 0 < len(metadata["purpose"]) <= 120, name
        assert name in tool_catalog.TOOL_CATALOG
    assert LOADER_NAME in tool_catalog.TOOL_CATALOG
    assert LOADER_NAME in tool_catalog.EXPLICIT_ALLOW_TOOLS
    assert tool_catalog.TOOL_CATALOG[LOADER_NAME]["permissionTier"] == tool_catalog.LOW_PERMISSION_TIER


def test_index_returns_concise_catalog_without_full_schema(turn_env):
    payload = lazy.execute_dev_toolbox_tool("index", [])
    assert payload["ok"] is True and payload["status"] == "index"
    entries = payload["tools"]
    assert len(entries) == 15
    assert {entry["name"] for entry in entries} == set(personal.DEV_TOOLS)
    for entry in entries:
        assert set(entry) == {"name", "group", "purpose", "risk", "loaded"}
        assert entry["loaded"] is False
        assert not ({"parameters", "properties", "schema", "args", "args_schema"} & set(entry))
    assert payload["activeTools"] == []


def test_load_activates_only_executable_subset_and_rejects_removed_tools(turn_env):
    turn_env["executableTools"] = (
        "read_file_tool",
        "write_file_tool",
        "personal_assistant_dev_toolbox_tool",
    )

    rejected = lazy.execute_dev_toolbox_tool("load", ["cli_tool"])
    assert rejected["ok"] is False and rejected["status"] == "rejected"
    assert rejected["loaded"] == []
    assert rejected["rejected"] == [{"name": "cli_tool", "reason": "not_executable_this_turn"}]
    assert lazy.active_dev_tool_names(("agent-launcher", "session-launcher", "turn-1")) == frozenset()

    result = lazy.execute_dev_toolbox_tool(
        "load",
        ["read_file_tool", "write_file_tool", "cli_tool", "not_a_tool"],
    )
    assert result["status"] == "partial" and result["ok"] is False
    assert result["loaded"] == ["read_file_tool", "write_file_tool"]
    assert {item["name"]: item["reason"] for item in result["rejected"]} == {
        "cli_tool": "not_executable_this_turn",
        "not_a_tool": "unknown_tool",
    }
    assert result["activeTools"] == ["read_file_tool", "write_file_tool"]
    index = lazy.execute_dev_toolbox_tool("index", [])
    loaded_flags = {entry["name"]: entry["loaded"] for entry in index["tools"]}
    assert loaded_flags["read_file_tool"] is True
    assert loaded_flags["write_file_tool"] is True
    assert loaded_flags["cli_tool"] is False
    # Loading the same turn again merges rather than replacing.
    merged = lazy.execute_dev_toolbox_tool("load", ["read_file_tool"])
    assert merged["ok"] is True and merged["status"] == "loaded"
    assert merged["activeTools"] == ["read_file_tool", "write_file_tool"]


def test_activation_expires_next_turn_and_store_is_bounded(turn_env, monkeypatch):
    lazy.execute_dev_toolbox_tool("load", ["read_file_tool"])
    assert lazy.active_dev_tool_names(("agent-launcher", "session-launcher", "turn-1")) == frozenset(
        {"read_file_tool"}
    )
    turn_env["turnId"] = "turn-2"
    index = lazy.execute_dev_toolbox_tool("index", [])
    assert index["activeTools"] == []
    assert all(not entry["loaded"] for entry in index["tools"])

    monkeypatch.setattr(lazy, "_LAZY_ACTIVATION_MAX_ENTRIES", 2)
    for slot in ("slot-1", "slot-2", "slot-3"):
        lazy.load_dev_tools(
            ["read_file_tool"],
            executable_tools=("read_file_tool",),
            identity=("agent-bound", slot, "turn-1"),
        )
    assert len(lazy._LAZY_ACTIVATIONS) == 2
    assert lazy.active_dev_tool_names(("agent-bound", "slot-3", "turn-1")) == frozenset(
        {"read_file_tool"}
    )
    assert lazy.active_dev_tool_names(("agent-bound", "slot-1", "turn-1")) == frozenset()


def test_default_binding_hides_dev_tools_and_updates_per_active_subset(turn_env, monkeypatch):
    monkeypatch.setattr(agent_module, "client_supports_tool_calling", lambda _llm: True)
    binding = {"agentId": "agent-launcher", "directSessionId": "session-launcher"}
    runtime, llm = _runtime_with_tools(binding=binding, turn_id="turn-1")

    assert len(llm.bound) == 1
    initial = set(llm.bound[0])
    assert initial == set(LAUNCHER_BASE_TOOLS) | {LOADER_NAME}
    assert set(lazy.LAZY_DEV_TOOL_NAMES).isdisjoint(initial)
    first = runtime._get_llm_for_current_mode()
    assert first is runtime.llm_with_tools
    assert set(first.names) == initial

    loaded = lazy.execute_dev_toolbox_tool("load", ["read_file_tool", "write_file_tool"])
    assert loaded["ok"] is True
    rebound = runtime._get_llm_for_current_mode()
    assert rebound is not runtime.llm_with_tools
    assert len(llm.bound) == 2
    expected = set(initial) | {"read_file_tool", "write_file_tool"}
    assert set(rebound.names) == expected
    assert (set(lazy.LAZY_DEV_TOOL_NAMES) - {"read_file_tool", "write_file_tool"}).isdisjoint(
        rebound.names
    )
    cached = runtime._get_llm_for_current_mode()
    assert cached is rebound
    assert len(llm.bound) == 2

    # Next turn loses the activation; the same runtime falls back to defaults.
    turn_env["turnId"] = "turn-2"
    runtime.set_turn_identity("turn-2")
    next_turn = runtime._get_llm_for_current_mode()
    assert next_turn is runtime.llm_with_tools
    assert set(next_turn.names) == initial

    # A brand-new runtime does not inherit previous turn activation.
    fresh, fresh_llm = _runtime_with_tools(binding=binding, turn_id="turn-2")
    assert len(fresh_llm.bound) == 1
    assert set(fresh_llm.bound[0]) == initial
    assert fresh._get_llm_for_current_mode() is fresh.llm_with_tools


def test_unloaded_direct_call_is_blocked_before_executor_without_approval(turn_env, monkeypatch):
    binding = {"agentId": "agent-launcher", "directSessionId": "session-launcher"}
    runtime, _llm = _runtime_with_tools(binding=binding, turn_id="turn-1")
    approvals = []
    monkeypatch.setattr(
        tool_approvals,
        "authorize_or_wait",
        lambda **kwargs: approvals.append(kwargs),
    )

    assert runtime._is_tool_visible_to_current_agent("write_file_tool") is False
    assert runtime._is_tool_visible_to_current_agent(LOADER_NAME) is True
    hidden = runtime._guard_tool_execution(
        "write_file_tool", {"file_path": "README.md", "content": "x"}
    )
    assert hidden and "未暴露" in hidden

    executed = []
    bridge = ToolLifecycleBridge(
        tool_executor_execute=lambda *args, **kwargs: executed.append((args, kwargs)) or ("ran", None),
        tool_guard=runtime._guard_tool_execution,
    )
    result, action = bridge.execute_tool(
        {
            "id": "call-hidden-write",
            "name": "write_file_tool",
            "args": {"file_path": "README.md", "content": "x"},
        },
        [],
    )
    assert "未暴露" in result and action is None
    assert executed == []
    assert approvals == []

    assert lazy.execute_dev_toolbox_tool("load", ["write_file_tool"])["loaded"] == [
        "write_file_tool"
    ]
    assert runtime._is_tool_visible_to_current_agent("write_file_tool") is True
    assert runtime._is_tool_visible_to_current_agent("cli_tool") is False
    assert runtime._guard_tool_execution(
        "write_file_tool", {"file_path": "README.md", "content": "x"}
    ) is None
    visible_result, _action = bridge.execute_tool(
        {
            "id": "call-loaded-write",
            "name": "write_file_tool",
            "args": {"file_path": "README.md", "content": "x"},
        },
        [],
    )
    assert visible_result == "ran"
    assert len(executed) == 1
    assert approvals == []


def test_dev_toolbox_tool_only_registered_for_launcher_process():
    import core.infrastructure.native_runtime as native_runtime
    import tools.Key_Tools as key_tools

    original = native_runtime.is_launcher_assistant_process
    try:
        native_runtime.is_launcher_assistant_process = lambda: False
        key_tools._cached_key_tools.cache_clear()
        ordinary = {tool.name for tool in key_tools.create_key_tools()}
        native_runtime.is_launcher_assistant_process = lambda: True
        key_tools._cached_key_tools.cache_clear()
        launcher = {tool.name for tool in key_tools.create_key_tools()}
    finally:
        native_runtime.is_launcher_assistant_process = original
        key_tools._cached_key_tools.cache_clear()

    assert LOADER_NAME not in ordinary
    assert LOADER_NAME in launcher
    assert set(lazy.LAZY_DEV_TOOL_NAMES) <= ordinary
    assert set(lazy.LAZY_DEV_TOOL_NAMES) <= launcher


def test_ordinary_agent_binding_keeps_full_authorized_tool_list(turn_env, monkeypatch):
    monkeypatch.setattr(agent_module, "client_supports_tool_calling", lambda _llm: True)
    binding = {"agentId": "agent-ordinary", "directSessionId": "session-ordinary"}
    runtime, llm = _runtime_with_tools(
        binding=binding, turn_id="turn-1", lazy_enabled=False
    )
    assert len(llm.bound) == 1
    assert set(llm.bound[0]) == set(_launcher_tool_names())
    resolved = runtime._get_llm_for_current_mode()
    assert resolved is runtime.llm_with_tools
    assert set(resolved.names) == set(_launcher_tool_names())
    assert runtime._is_tool_visible_to_current_agent("write_file_tool") is True
    assert runtime._guard_tool_execution("write_file_tool", {}) is None


def test_loaded_dev_tool_keeps_original_policy_and_approval_classification(turn_env):
    launcher_tools = _launcher_tool_names()
    policy = {
        **personal.current_policy(),
        "allowedTools": list(launcher_tools),
        "preferredTools": list(launcher_tools),
        "approvalOverrides": {"run_test_for_tool": "on_request"},
    }
    descriptors = [
        tool_catalog.build_tool_descriptor(name, args_schema={}) for name in launcher_tools
    ]
    grant = TurnToolGrant(
        turn_id="turn-1",
        source="session",
        allowed_capabilities=tuple(
            sorted({cap for descriptor in descriptors for cap in descriptor.capabilities})
        ),
        denied_tools=(),
        approval_mode="on_request",
    )
    policy_id = "tool-agent-launcher"
    decision = evaluate_tool_policy(
        agent_id="agent-launcher",
        policy=normalize_legacy_tool_policy(
            policy,
            registered_tool_names=launcher_tools,
            policy_id=policy_id,
        ),
        grant=grant,
        descriptors=descriptors,
        registry_version=1,
        registry_fingerprint="test-lazy-policy",
    )
    approvals_before = {
        name: (mode, risk) for name, mode, risk in decision.approval_requirements
    }
    assert set(lazy.LAZY_DEV_TOOL_NAMES) <= set(decision.executable_tools)
    assert approvals_before["write_file_tool"][0] == "on_request"
    assert approvals_before["run_test_for_tool"][0] == "on_request"

    turn_env["executableTools"] = tuple(decision.executable_tools)
    loaded = lazy.execute_dev_toolbox_tool("load", ["write_file_tool"])
    assert loaded["ok"] is True and loaded["loaded"] == ["write_file_tool"]
    approvals_after = {
        name: (mode, risk) for name, mode, risk in decision.approval_requirements
    }
    assert approvals_after == approvals_before
    mode, risk = approvals_before["write_file_tool"]
    assert (
        tool_approvals._can_auto_approve(
            permission_preset="request_approval",
            tool_name="write_file_tool",
            tool_args={"file_path": "README.md", "content": "x"},
            approval=mode,
            risk=risk,
        )
        is False
    )


def test_launcher_bootstrap_registers_loader_and_upgrades_old_24_tool_default(tmp_path):
    _run_native_isolated(
        tmp_path,
        """
        import copy, json, os
        from pathlib import Path
        from core.assistant_runtime import native
        from core.authorization.tool_authorization_service import (
            install_execution_authorization,
            resolve_enforced_authorization,
        )
        from core.orchestration import dev_tool_lazy_loading as lazy
        from core.web.services import agent_directory_service as directory
        from core.web.services import personal_assistant_service as personal
        from core.web.services.session import tool_approvals
        from tools.Key_Tools import create_key_tools

        root = Path(os.environ['VIBELUTION_ASSISTANT_NATIVE_ROOT'])
        old_24 = [
            *native._LEGACY_LAUNCHER_TOOLS,
            'personal_assistant_computer_observe_tool',
            'personal_assistant_computer_action_tool',
            *personal.DEV_TOOLS,
        ]
        old_801 = [
            *old_24,
            lazy.LAUNCHER_DEV_TOOLBOX_TOOL_NAME,
            'unified_memory_search_tool',
            'read_knowledge_item_tool',
            'knowledge_ingestion_tool',
        ]
        expected_tools = list(native._initial_tools())
        try:
            first = native.bootstrap(root)['assistant']
            agent_id = first['agentId']
            session_id = first['directSessionId']
            policy_id = f'tool-{agent_id}'
            tools = {tool.name: tool for tool in create_key_tools()}
            assert lazy.LAUNCHER_DEV_TOOLBOX_TOOL_NAME in tools
            for name in personal.DEV_TOOLS:
                assert name in tools
            agent = directory.get_agent(agent_id)
            assert agent['toolPolicy']['allowedTools'] == expected_tools
            initial_target_policy = copy.deepcopy(agent['toolPolicy'])
            assert set(personal.DEV_TOOLS) <= set(agent['toolPolicy']['allowedTools'])
            assert lazy.LAUNCHER_DEV_TOOLBOX_TOOL_NAME in agent['toolPolicy']['allowedTools']
            assert 'personal_assistant_dev_toolbox_tool' in agent['taskProfile']['responsibilities']

            # Untouched 24-tool and 8.0.1 defaults upgrade to the current toolset.
            assert set(personal.KNOWLEDGE_TOOLS) <= set(expected_tools)
            for previous, overrides in (
                (old_24, {}), (old_24, None), (old_24, {'agent_message_tool': 'never'}),
                ((*old_24, lazy.LAUNCHER_DEV_TOOLBOX_TOOL_NAME), None),
                (old_801, None),
            ):
                old_policy = {**personal.current_policy(), 'allowedTools': list(previous),
                              'preferredTools': list(previous)}
                if overrides is not None:
                    old_policy['approvalOverrides'] = dict(overrides)
                old_policy = directory.normalize_tool_policy(old_policy, policy_id)
                state = directory.load_state()
                for row in state['agents']:
                    if row['agentId'] == agent_id:
                        row['toolPolicy'] = copy.deepcopy(old_policy)
                state['toolPolicies'][policy_id] = copy.deepcopy(old_policy)
                directory.save_state(state)
                assert native.shutdown()['closed']
                native.bootstrap(root)
                upgraded = directory.get_agent(agent_id)['toolPolicy']
                assert upgraded['allowedTools'] == expected_tools
                assert 'write_agent_private_knowledge_tool' in upgraded['allowedTools']
                assert 'knowledge_ingestion_tool' not in upgraded['allowedTools']
                assert {'unified_memory_search_tool', 'read_knowledge_item_tool'} <= set(upgraded['allowedTools'])
                assert personal._needs_default_policy_upgrade(directory.get_agent(agent_id)) is False

            # User-edited old snapshots stay byte-for-byte intact.
            edited_tools = [name for name in old_24 if name != 'cli_tool']
            edited = directory.normalize_tool_policy(
                {**personal.current_policy(), 'allowedTools': edited_tools,
                 'preferredTools': edited_tools},
                policy_id,
            )
            edited_801_tools = [name for name in old_801 if name != 'cli_tool']
            edited_801 = directory.normalize_tool_policy(
                {**personal.current_policy(), 'allowedTools': edited_801_tools,
                 'preferredTools': edited_801_tools},
                policy_id,
            )
            edited_801_overrides = directory.normalize_tool_policy(
                {**personal.current_policy(), 'allowedTools': list(old_801),
                 'preferredTools': list(old_801),
                 'approvalOverrides': {'agent_message_tool': 'never'}},
                policy_id,
            )
            for custom_tools, custom_policy in (
                (edited_tools, edited),
                (edited_801_tools, edited_801),
                (old_801, edited_801_overrides),
            ):
                state = directory.load_state()
                for row in state['agents']:
                    if row['agentId'] == agent_id:
                        row['toolPolicy'] = copy.deepcopy(custom_policy)
                state['toolPolicies'][policy_id] = copy.deepcopy(custom_policy)
                directory.save_state(state)
                assert native.shutdown()['closed']
                native.bootstrap(root)
                preserved = directory.get_agent(agent_id)['toolPolicy']
                assert preserved['allowedTools'] == custom_tools
                assert preserved['approvalOverrides'] == custom_policy['approvalOverrides']

            # Restore the default target snapshot before exercising the loader
            # against a real authorization decision.
            directory.update_agent_instance(agent_id, tool_policy=copy.deepcopy(initial_target_policy))
            assert native.shutdown()['closed']
            native.bootstrap(root)
            assert directory.get_agent(agent_id)['toolPolicy']['allowedTools'] == expected_tools

            # Real loader tool + real authorization decision: index/load works,
            # rejects removed tools, and keeps original approval requirements.
            with directory.active_agent_runtime(agent_id, session_id=session_id, turn_id='lazy-e2e-turn') as runtime:
                report = resolve_enforced_authorization(runtime=runtime)
                install_execution_authorization(report, runtime=runtime)
                decision_before = report.decision
                approvals_before = tuple(decision_before.approval_requirements)
                assert set(personal.DEV_TOOLS) <= set(decision_before.executable_tools)
                tool = tools['personal_assistant_dev_toolbox_tool']
                index = json.loads(tool.invoke({'action': 'index', 'tools': []}))
                assert index['ok'] is True and len(index['tools']) == 15
                loaded = json.loads(tool.invoke({
                    'action': 'load', 'tools': ['read_file_tool', 'write_file_tool'],
                }))
                assert loaded['ok'] is True
                assert loaded['loaded'] == ['read_file_tool', 'write_file_tool']
                assert lazy.active_dev_tool_names(
                    (agent_id, session_id, 'lazy-e2e-turn')
                ) == frozenset({'read_file_tool', 'write_file_tool'})
                assert tuple(decision_before.approval_requirements) == approvals_before
                modes = {name: (mode, risk) for name, mode, risk in approvals_before}
                assert modes['write_file_tool'][0] == 'on_request'

                # Removing cli_tool from the persisted policy removes it from the
                # executable decision; the loader must refuse to activate it.
                current_policy = copy.deepcopy(directory.get_agent(agent_id)['toolPolicy'])
                without_cli = [name for name in current_policy['allowedTools'] if name != 'cli_tool']
                directory.update_agent_instance(
                    agent_id,
                    tool_policy={**current_policy, 'allowedTools': without_cli, 'preferredTools': without_cli},
                )
                assert native.shutdown()['closed']
                native.bootstrap(root)
                with directory.active_agent_runtime(agent_id, session_id=session_id, turn_id='lazy-e2e-removed') as runtime:
                    report = resolve_enforced_authorization(runtime=runtime)
                    install_execution_authorization(report, runtime=runtime)
                    assert 'cli_tool' not in report.decision.executable_tools
                    tool = {item.name: item for item in create_key_tools()}['personal_assistant_dev_toolbox_tool']
                    rejected = json.loads(tool.invoke({'action': 'load', 'tools': ['cli_tool']}))
                    assert rejected['ok'] is False and rejected['loaded'] == []
                    assert rejected['rejected'] == [{'name': 'cli_tool', 'reason': 'not_executable_this_turn'}]
                    assert lazy.active_dev_tool_names(
                        (agent_id, session_id, 'lazy-e2e-removed')
                    ) == frozenset()
        finally:
            native.shutdown()
        """,
        config_text=TEST_MODEL_CONFIG,
    )


def test_launcher_offline_migration_keeps_old_801_default_policy_read_only(tmp_path):
    _run_native_isolated(
        tmp_path,
        """
        import copy, os
        from pathlib import Path
        from core.assistant_runtime import native
        from core.orchestration import dev_tool_lazy_loading as lazy
        from core.web.services import agent_directory_service as directory
        from core.web.services import personal_assistant_service as personal

        root = Path(os.environ['VIBELUTION_ASSISTANT_NATIVE_ROOT'])
        old_801 = [
            *native._LEGACY_LAUNCHER_TOOLS,
            'personal_assistant_computer_observe_tool',
            'personal_assistant_computer_action_tool',
            *personal.DEV_TOOLS,
            lazy.LAUNCHER_DEV_TOOLBOX_TOOL_NAME,
            'unified_memory_search_tool',
            'read_knowledge_item_tool',
            'knowledge_ingestion_tool',
        ]
        expected_tools = list(native._initial_tools())
        try:
            first = native.bootstrap(root)['assistant']
            agent_id = first['agentId']
            policy_id = f'tool-{agent_id}'
            old_policy = directory.normalize_tool_policy(
                {**personal.current_policy(), 'allowedTools': old_801,
                 'preferredTools': old_801},
                policy_id,
            )
            state = directory.load_state()
            for row in state['agents']:
                if row['agentId'] == agent_id:
                    row['metadata']['taskProfile']['responsibilities'] = '保留配置。' + native._LEGACY_WRITE_INSTRUCTION
                    row['toolPolicy'] = copy.deepcopy(old_policy)
            state['toolPolicies'][policy_id] = copy.deepcopy(old_policy)
            directory.save_state(state)
            assert native.shutdown()['closed']

            native.bootstrap_for_offline_migration(root)
            observed = directory.get_agent(agent_id)['toolPolicy']
            assert observed == old_policy
            assert 'knowledge_ingestion_tool' in observed['allowedTools']
            assert 'write_agent_private_knowledge_tool' not in observed['allowedTools']
            assert native.shutdown()['closed']

            # The same untouched 8.0.1 snapshot upgrades on the next normal bootstrap.
            native.bootstrap(root)
            task = directory.get_agent(agent_id)['taskProfile']
            assert task['responsibilities'] == '保留配置。' + native._PRIVATE_WRITE_INSTRUCTION
            upgraded = directory.get_agent(agent_id)['toolPolicy']
            assert upgraded['allowedTools'] == expected_tools
            assert 'knowledge_ingestion_tool' not in upgraded['allowedTools']
            assert 'write_agent_private_knowledge_tool' in upgraded['allowedTools']
        finally:
            native.shutdown()
        """,
        config_text=TEST_MODEL_CONFIG,
    )
