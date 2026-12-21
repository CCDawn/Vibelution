"""Regression tests for personal assistant tool policy auto-upgrade and DEV_TOOLS approval."""

from __future__ import annotations

import copy
import pytest

from core.authorization.tool_policy_evaluator import (
    evaluate_tool_policy,
    normalize_legacy_tool_policy,
)
from core.authorization.tool_policy_models import TurnToolGrant
from core.web.services import agent_directory_service as directory
from core.web.services import personal_assistant_service as service
from core.web.services import session_service, tool_catalog
from core.web.services.session import directory_runtime, tool_approvals
from tests.test_assistant_runtime_native import _run as _run_native_isolated
from tests.test_financial_knowledge_service import finance_env as _finance_env

finance_env = _finance_env

_LEGACY_NINE_TOOLS = [
    "personal_assistant_action_tool",
    "personal_assistant_manage_tool",
    "personal_affairs_tool",
    "append_personal_memory_tool",
    "supersede_personal_memory_tool",
    "search_agent_private_memory_tool",
    "compress_context_tool",
    "personal_assistant_computer_observe_tool",
    "personal_assistant_computer_action_tool",
]
_LEGACY_801_DEFAULT_TOOLS = [
    "personal_assistant_overview_tool",
    "personal_assistant_manage_tool",
    "append_personal_memory_tool",
    "supersede_personal_memory_tool",
    "personal_assistant_desktop_observe_tool",
    "personal_assistant_desktop_action_tool",
    "search_agent_private_memory_tool",
    "compress_context_tool",
    "personal_assistant_computer_observe_tool",
    "personal_assistant_computer_action_tool",
    "personal_assistant_query_tool",
    "personal_affairs_tool",
    "personal_assistant_platform_api_tool",
    "agent_message_tool",
    "personal_assistant_action_tool",
    "grep_search_tool",
    "glob_tool",
    "code_symbol_tool",
    "read_file_tool",
    "apply_patch_tool",
    "apply_diff_edit_tool",
    "write_file_tool",
    "cli_tool",
    "python_lint_tool",
    "run_test_for_tool",
    "dev_task_board_tool",
    "get_git_status_summary_tool",
    "get_recent_changes_tool",
    "personal_assistant_git_tool",
    "personal_assistant_startup_diagnosis_tool",
    "unified_memory_search_tool",
    "read_knowledge_item_tool",
    "knowledge_ingestion_tool",
]


@pytest.fixture
def personal_env(finance_env, monkeypatch):
    root = finance_env["root"]
    monkeypatch.setattr(session_service, "PROJECT_ROOT", root)
    monkeypatch.setattr(directory, "CONFIG_PATH", root / "developer-off.toml")
    monkeypatch.setattr(directory_runtime, "get_open_directory_store", lambda: None)
    monkeypatch.setattr(directory_runtime, "is_directory_store_open", lambda: False)
    monkeypatch.setattr(session_service, "default_session_llm_bindings", dict)
    monkeypatch.setattr(service, "get_web_language", lambda: "zh")
    return finance_env


def _stored_fifteen_key_legacy_policy(policy_id: str) -> dict:
    """Synthetic replica of the persisted 15-key, 9-tool, budget-16 policy."""
    return {
        "policyId": policy_id,
        "allowedTools": list(_LEGACY_NINE_TOOLS),
        "preferredTools": list(_LEGACY_NINE_TOOLS),
        "blockedTools": [],
        "readScopes": [],
        "writeScopes": ["private"],
        "allowedCommandKinds": [],
        "blockedCommandPatterns": [],
        "networkAccess": "restricted",
        "mutationAccess": "controlled",
        "maxCallsPerTurn": 16,
        "maxCallsPerTurnByModelFamily": {},
        "perToolRules": {},
        "approvalOverrides": {},
        "policyVersion": 2,
    }


def _stored_801_default_policy(policy_id: str) -> dict:
    """Synthetic replica of the untouched 8.0.1 private assistant default."""
    return {
        "policyId": policy_id,
        "allowedTools": list(_LEGACY_801_DEFAULT_TOOLS),
        "preferredTools": list(_LEGACY_801_DEFAULT_TOOLS),
        "blockedTools": [],
        "readScopes": [],
        "writeScopes": ["private"],
        "allowedCommandKinds": [],
        "blockedCommandPatterns": [],
        "networkAccess": "restricted",
        "mutationAccess": "controlled",
        "maxCallsPerTurn": 16,
        "maxCallsPerTurnByModelFamily": {},
        "perToolRules": {},
        "approvalOverrides": {
            "agent_message_tool": "never",
            "run_test_for_tool": "on_request",
        },
        "policyVersion": 2,
    }


def _persist_policy(agent_id: str, policy: dict) -> None:
    state = directory.load_state()
    policy_id = f"tool-{agent_id}"
    for row in state["agents"]:
        if row["agentId"] == agent_id:
            row["toolPolicyId"] = policy_id
            row["toolPolicy"] = copy.deepcopy(policy)
    state["toolPolicies"][policy_id] = copy.deepcopy(policy)
    directory.save_state(state)


def test_persisted_fifteen_key_nine_tool_policy_upgrades_to_current_policy(
    personal_env, monkeypatch
):
    row = service.create_personal_assistant()["assistant"]
    agent_id = row["agentId"]
    policy_id = f"tool-{agent_id}"
    legacy_policy = _stored_fifteen_key_legacy_policy(policy_id)
    assert len(legacy_policy) == 15
    assert len(legacy_policy["allowedTools"]) == 9
    assert legacy_policy["maxCallsPerTurn"] == 16

    _persist_policy(agent_id, legacy_policy)
    agent = directory.get_agent(agent_id)
    assert service._needs_default_policy_upgrade(agent) is True
    assert service.get_personal_assistant()["assistant"]["setupStatus"] == "setup_required"

    captured_fingerprints: list[str | None] = []
    real_update = directory.update_agent_instance

    def observe_update(target_id, **kwargs):
        if "tool_policy" in kwargs:
            captured_fingerprints.append(kwargs.get("expected_tool_policy_fingerprint"))
        return real_update(target_id, **kwargs)

    monkeypatch.setattr(directory, "update_agent_instance", observe_update)

    upgraded_row = service.create_personal_assistant()["assistant"]
    assert upgraded_row["setupStatus"] == "ready"
    assert captured_fingerprints == [directory.tool_policy_fingerprint(legacy_policy)]

    upgraded_agent = directory.get_agent(agent_id)
    upgraded_policy = upgraded_agent["toolPolicy"]
    expected = directory.normalize_tool_policy(service.current_policy(), policy_id)
    assert {k: v for k, v in upgraded_policy.items() if k != "policyVersion"} == {
        k: v for k, v in expected.items() if k != "policyVersion"
    }
    assert len(upgraded_policy["allowedTools"]) == len(service.TOOLS) == 33
    assert set(service.DEV_TOOLS) <= set(upgraded_policy["allowedTools"])
    assert upgraded_policy["maxCallsPerTurn"] == service.current_policy()["maxCallsPerTurn"]
    assert service._needs_default_policy_upgrade(upgraded_agent) is False


def test_801_default_private_writer_upgrade_is_explicit_and_preserves_search_read(
    personal_env,
):
    row = service.create_personal_assistant()["assistant"]
    agent_id = row["agentId"]
    policy_id = f"tool-{agent_id}"
    legacy_801 = _stored_801_default_policy(policy_id)

    _persist_policy(agent_id, legacy_801)
    before = directory.load_state()
    agent = directory.get_agent(agent_id)
    assert service._needs_default_policy_upgrade(agent) is True
    assert service.get_personal_assistant()["assistant"]["setupStatus"] == "setup_required"
    assert directory.load_state() == before

    assert service.create_personal_assistant()["assistant"]["setupStatus"] == "ready"
    upgraded_agent = directory.get_agent(agent_id)
    upgraded = upgraded_agent["toolPolicy"]
    expected = directory.normalize_tool_policy(service.current_policy(), policy_id)
    assert {k: v for k, v in upgraded.items() if k != "policyVersion"} == {
        k: v for k, v in expected.items() if k != "policyVersion"
    }
    assert "write_agent_private_knowledge_tool" in upgraded["allowedTools"]
    assert "knowledge_ingestion_tool" not in upgraded["allowedTools"]
    assert {"unified_memory_search_tool", "read_knowledge_item_tool"} <= set(
        upgraded["allowedTools"]
    )
    assert upgraded["writeScopes"] == ["private"]
    assert service._needs_default_policy_upgrade(upgraded_agent) is False

    after = directory.load_state()
    service.create_personal_assistant()
    assert directory.load_state() == after


def test_normalized_compare_handles_minimal_unnormalized_and_budget_variants(personal_env):
    row = service.create_personal_assistant()["assistant"]
    agent_id = row["agentId"]
    policy_id = f"tool-{agent_id}"

    # Unnormalized legacy dict (missing optional keys, extra model-family budget)
    sparse_legacy = {
        "policyId": policy_id,
        "allowedTools": list(_LEGACY_NINE_TOOLS),
        "preferredTools": list(_LEGACY_NINE_TOOLS),
        "writeScopes": ["private"],
        "networkAccess": "restricted",
        "mutationAccess": "controlled",
        "maxCallsPerTurn": 24,
        "maxCallsPerTurnByModelFamily": {"openai": 12},
    }
    _persist_policy(agent_id, sparse_legacy)
    assert service._needs_default_policy_upgrade(directory.get_agent(agent_id)) is True
    assert service.create_personal_assistant()["assistant"]["setupStatus"] == "ready"
    assert directory.get_agent(agent_id)["toolPolicy"]["allowedTools"] == list(service.TOOLS)


def test_all_historical_provisioning_bases_upgrade_after_normalization(personal_env):
    bases = service._provisioning_snapshot_bases()
    assert len(bases) >= 12
    row = service.create_personal_assistant()["assistant"]
    agent_id = row["agentId"]
    policy_id = f"tool-{agent_id}"
    expected_current = directory.normalize_tool_policy(service.current_policy(), policy_id)

    for index, base in enumerate(bases):
        stored = directory.normalize_tool_policy(base, policy_id)
        stored["policyVersion"] = 2
        stored["maxCallsPerTurn"] = 16
        _persist_policy(agent_id, stored)
        agent = directory.get_agent(agent_id)
        assert service._needs_default_policy_upgrade(agent) is True, (
            f"base[{index}] with {len(stored['allowedTools'])} tools was not recognized"
        )
        assert service.create_personal_assistant()["assistant"]["setupStatus"] == "ready"
        upgraded = directory.get_agent(agent_id)["toolPolicy"]
        assert {k: v for k, v in upgraded.items() if k != "policyVersion"} == {
            k: v for k, v in expected_current.items() if k != "policyVersion"
        }


@pytest.mark.parametrize(
    "mutation_name,mutate",
    [
        (
            "add_tool_to_legacy",
            lambda p: {
                **p,
                "allowedTools": [*p["allowedTools"], "shell_tool"],
                "preferredTools": [*p["preferredTools"], "shell_tool"],
            },
        ),
        (
            "remove_tool_from_legacy",
            lambda p: {
                **p,
                "allowedTools": p["allowedTools"][:-1],
                "preferredTools": p["preferredTools"][:-1],
            },
        ),
        (
            "change_write_scopes",
            lambda p: {**p, "writeScopes": ["private", "shared"]},
        ),
        (
            "change_read_scopes",
            lambda p: {**p, "readScopes": ["shared"]},
        ),
        (
            "add_blocked_tools",
            lambda p: {**p, "blockedTools": ["cli_tool"]},
        ),
        (
            "add_per_tool_rules",
            lambda p: {**p, "perToolRules": {"personal_assistant_manage_tool": {"approval": "always"}}},
        ),
        (
            "change_approval_overrides",
            lambda p: {**p, "approvalOverrides": {"personal_assistant_manage_tool": "never"}},
        ),
    ],
)
def test_user_edited_policies_never_upgrade(personal_env, mutation_name, mutate):
    row = service.create_personal_assistant()["assistant"]
    agent_id = row["agentId"]
    policy_id = f"tool-{agent_id}"

    # Verify protection for legacy, 8.0.1, and current defaults.
    for seed in (
        _stored_fifteen_key_legacy_policy(policy_id),
        _stored_801_default_policy(policy_id),
        directory.normalize_tool_policy(service.current_policy(), policy_id),
    ):
        edited = mutate(copy.deepcopy(seed))
        _persist_policy(agent_id, edited)
        before = copy.deepcopy(directory.get_agent(agent_id)["toolPolicy"])
        assert service._needs_default_policy_upgrade(directory.get_agent(agent_id)) is False, (
            f"user edit {mutation_name} must not trigger upgrade"
        )
        assert service.get_personal_assistant()["assistant"]["setupStatus"] == "ready"
        service.create_personal_assistant()
        assert directory.get_agent(agent_id)["toolPolicy"] == before


def test_current_default_does_not_need_upgrade_unless_budget_changed(personal_env):
    row = service.create_personal_assistant()["assistant"]
    agent_id = row["agentId"]
    agent = directory.get_agent(agent_id)
    assert service._needs_default_policy_upgrade(agent) is False
    before_state = directory.load_state()
    assert service.create_personal_assistant()["assistant"]["setupStatus"] == "ready"
    assert directory.load_state() == before_state

    # Same current shape with a stale turn budget still refreshes budget.
    stale_budget = copy.deepcopy(agent["toolPolicy"])
    stale_budget["maxCallsPerTurn"] = 16
    _persist_policy(agent_id, stale_budget)
    assert service._needs_default_policy_upgrade(directory.get_agent(agent_id)) is True
    service.create_personal_assistant()
    assert (
        directory.get_agent(agent_id)["toolPolicy"]["maxCallsPerTurn"]
        == service.current_policy()["maxCallsPerTurn"]
    )


def test_native_bootstrap_upgrades_normalized_nine_tool_default_and_preserves_user_edits(tmp_path):
    _run_native_isolated(
        tmp_path,
        """
        import copy, os
        from pathlib import Path
        from core.assistant_runtime import native
        from core.web.services import agent_directory_service as directory
        from core.web.services import personal_assistant_service as personal

        root = Path(os.environ['VIBELUTION_ASSISTANT_NATIVE_ROOT'])
        legacy_nine = [
            *native._LEGACY_LAUNCHER_TOOLS,
            'personal_assistant_computer_observe_tool',
            'personal_assistant_computer_action_tool',
        ]
        expected_tools = list(native._initial_tools())
        try:
            first = native.bootstrap(root)['assistant']
            agent_id = first['agentId']
            policy_id = f'tool-{agent_id}'

            # Seed exact 15-key normalized 9-tool policy with stale budget 16.
            stored_nine = {
                'policyId': policy_id,
                'allowedTools': list(legacy_nine),
                'preferredTools': list(legacy_nine),
                'blockedTools': [],
                'readScopes': [],
                'writeScopes': ['private'],
                'allowedCommandKinds': [],
                'blockedCommandPatterns': [],
                'networkAccess': 'restricted',
                'mutationAccess': 'controlled',
                'maxCallsPerTurn': 16,
                'maxCallsPerTurnByModelFamily': {},
                'perToolRules': {},
                'approvalOverrides': {},
                'policyVersion': 2,
            }
            state = directory.load_state()
            for row in state['agents']:
                if row['agentId'] == agent_id:
                    row['toolPolicy'] = copy.deepcopy(stored_nine)
            state['toolPolicies'][policy_id] = copy.deepcopy(stored_nine)
            directory.save_state(state)

            assert native.shutdown()['closed']
            policy_writes = []
            real_update = directory.update_agent_instance
            def count_policy_writes(target_id, **kwargs):
                if 'tool_policy' in kwargs:
                    policy_writes.append(copy.deepcopy(kwargs['tool_policy']))
                return real_update(target_id, **kwargs)
            directory.update_agent_instance = count_policy_writes
            try:
                native.bootstrap(root)
            finally:
                directory.update_agent_instance = real_update

            # Single write convergence: native.py upgrades once with current_policy's
            # approvalOverrides and budget; personal.create_personal_assistant() does
            # not write a second time, and _needs_default_policy_upgrade is False.
            assert len(policy_writes) == 1
            upgraded_agent = directory.get_agent(agent_id)
            upgraded = upgraded_agent['toolPolicy']
            expected_policy = directory.normalize_tool_policy(
                {
                    **personal.current_policy(),
                    'allowedTools': expected_tools,
                    'preferredTools': expected_tools,
                },
                policy_id,
            )
            assert {k: v for k, v in upgraded.items() if k != 'policyVersion'} == {
                k: v for k, v in expected_policy.items() if k != 'policyVersion'
            }
            assert upgraded['approvalOverrides'] == personal.current_policy()['approvalOverrides']
            assert set(personal.DEV_TOOLS) <= set(upgraded['allowedTools'])
            assert upgraded['maxCallsPerTurn'] == personal.current_policy()['maxCallsPerTurn']
            assert personal._needs_default_policy_upgrade(upgraded_agent) is False

            # A subsequent bootstrap performs zero tool_policy writes.
            assert native.shutdown()['closed']
            second_writes = []
            def count_second_writes(target_id, **kwargs):
                if 'tool_policy' in kwargs:
                    second_writes.append(kwargs['tool_policy'])
                return real_update(target_id, **kwargs)
            directory.update_agent_instance = count_second_writes
            try:
                native.bootstrap(root)
            finally:
                directory.update_agent_instance = real_update
            assert second_writes == []

            # User-edited 9-tool policy (e.g. extra blockedTools or approvalOverrides) stays untouched.
            for mutation in (
                {'blockedTools': ['cli_tool']},
                {'approvalOverrides': {'personal_assistant_manage_tool': 'never'}},
                {'allowedTools': legacy_nine[:-1], 'preferredTools': legacy_nine[:-1]},
            ):
                custom = {**copy.deepcopy(stored_nine), **mutation}
                state = directory.load_state()
                for row in state['agents']:
                    if row['agentId'] == agent_id:
                        row['toolPolicy'] = copy.deepcopy(custom)
                state['toolPolicies'][policy_id] = copy.deepcopy(custom)
                directory.save_state(state)

                assert native.shutdown()['closed']
                native.bootstrap(root)
                after = directory.get_agent(agent_id)['toolPolicy']
                assert after['allowedTools'] == custom['allowedTools']
                assert after['blockedTools'] == custom['blockedTools']
                assert after.get('approvalOverrides', {}) == custom.get('approvalOverrides', {})
        finally:
            native.shutdown()
        """,
    )


def test_dev_tools_approval_classification_under_current_policy():
    policy = service.current_policy()
    assert policy["mutationAccess"] == "controlled"

    descriptors = [
        tool_catalog.build_tool_descriptor(name, args_schema={})
        for name in service.TOOLS
    ]
    grant = TurnToolGrant(
        turn_id="dev-tools-approval-check",
        source="session",
        allowed_capabilities=tuple({cap for desc in descriptors for cap in desc.capabilities}),
        denied_tools=(),
        approval_mode="on_request",
    )
    decision = evaluate_tool_policy(
        agent_id="agent-personal-test",
        policy=normalize_legacy_tool_policy(
            policy,
            registered_tool_names=service.TOOLS,
            policy_id="tool-agent-personal-test",
        ),
        grant=grant,
        descriptors=descriptors,
        registry_version=1,
        registry_fingerprint="test-dev-tools",
    )

    assert set(service.DEV_TOOLS) <= set(decision.visible_tools)
    assert set(service.DEV_TOOLS) <= set(decision.executable_tools)
    approvals = {name: (mode, risk) for name, mode, risk in decision.approval_requirements}

    readonly_no_approval = {
        "grep_search_tool",
        "glob_tool",
        "code_symbol_tool",
        "read_file_tool",
        "python_lint_tool",
        "dev_task_board_tool",
        "get_git_status_summary_tool",
        "get_recent_changes_tool",
        "personal_assistant_startup_diagnosis_tool",
    }
    for name in readonly_no_approval:
        mode, _risk = approvals[name]
        assert mode == "never", f"{name} should run without per-call approval"

    write_or_exec_approval = {
        "apply_patch_tool": {"patch_text": "*** Begin Patch\n*** End Patch"},
        "apply_diff_edit_tool": {"file_path": "README.md"},
        "write_file_tool": {"file_path": "README.md", "content": "x"},
        "cli_tool": {"command": "python -c 'print(1)'"},
        "run_test_for_tool": {"source_path": "core/web/services/personal_assistant_service.py"},
        "personal_assistant_git_tool": {"action": "commit", "args_json": '{"message":"test"}'},
    }
    for name, sample_args in write_or_exec_approval.items():
        mode, risk = approvals[name]
        assert mode == "on_request", f"{name} must require approval under controlled mutationAccess"
        assert (
            tool_approvals._can_auto_approve(
                permission_preset="request_approval",
                tool_name=name,
                tool_args=sample_args,
                approval=mode,
                risk=risk,
            )
            is False
        ), f"{name} must not auto-approve under request_approval preset"

    assert set(service.DEV_TOOLS) == readonly_no_approval | set(write_or_exec_approval)
