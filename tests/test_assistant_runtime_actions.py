"""Launcher model actions use only registered project IDs and stable task keys."""

import asyncio
import json
import os
import subprocess
from types import SimpleNamespace

import pytest

from core.assistant_runtime.actions import authorization_upgrade_approval_summary, bind_actions, execute_action, unbind_actions
from core.assistant_runtime.dispatch import DispatchError


@pytest.fixture(autouse=True)
def isolated_action_result_budget(monkeypatch):
    from core.infrastructure import tool_result_budget
    monkeypatch.setattr(tool_result_budget, "_TOOL_RESULT_BUDGETS", dict(tool_result_budget._TOOL_RESULT_BUDGETS))


class Dispatch:
    projects = {"test-project": "/private/source/path"}

    def project_ids(self):
        return list(self.projects)

    async def available_projects(self, **_kwargs):
        return {"projects": [{"projectId": key} for key in self.projects], "skippedProjects": []}

    async def discover(self, project_id):
        return {"agents": [{"agentId": "agent-1"}], "projectId": project_id}

    async def dispatch(self, project_id, **kwargs):
        return {"dispatchId": kwargs["dispatch_id"], "taskId": "native-1"}

    async def dispatch_from_source(self, project_id, **kwargs):
        return await self.dispatch(project_id, **kwargs)


_FLOW_QUERY = {
    "project_id": "test-project", "request_id": "original", "team_id": "team",
    "flow_id": "flow", "run_id": "run",
}
_RUNNING_FLOW = {"status": "partial", "runStatus": "running", "terminal": False}
_FLOW_PAGE = {"status": "available", "runStatus": "completed", "terminal": True,
              "text": "first page", "nextOffset": 10, "resultHash": "a" * 64,
              "businessAcceptance": "not_evaluated"}


@pytest.fixture
def flow_action(monkeypatch):
    service = None

    def bind(read, binding=lambda _project_id: (1, "original-project")):
        from core.assistant_runtime import actions

        nonlocal service
        monkeypatch.setattr(actions, "_FLOW_RESULT_POLL_SECONDS", 0.001, raising=False)
        service = Dispatch()
        service.management = SimpleNamespace(flow_result=read, _read_binding=binding)
        bind_actions(service, asyncio.get_running_loop())

    yield bind
    if service is not None:
        unbind_actions(service)


@pytest.mark.asyncio
@pytest.mark.parametrize("run_status", ["running", "queued"])
async def test_flow_result_polls_the_original_read_until_delivery(flow_action, run_status):
    calls = []

    async def read(project_id, **query):
        calls.append({"project_id": project_id, **query})
        return {**_RUNNING_FLOW, "runStatus": run_status} if len(calls) <= 4 else _FLOW_PAGE

    flow_action(read)
    assert await asyncio.to_thread(execute_action, "flow_result", _FLOW_QUERY) == _FLOW_PAGE
    assert calls == [{**_FLOW_QUERY, "offset": 0, "expected_hash": None}] * 5


@pytest.mark.asyncio
@pytest.mark.parametrize(("page", "pagination"), [
    (_FLOW_PAGE, {}),
    (_FLOW_PAGE, {"offset": 10, "expected_hash": "a" * 64}),
    ({"status": "partial", "runStatus": "waiting", "terminal": False}, {}),
    ({"status": "partial", "runStatus": "failed", "terminal": True}, {}),
    ({"status": "unavailable", "runStatus": "unknown", "terminal": False}, {}),
    (_RUNNING_FLOW, {"offset": 0, "expected_hash": "a" * 64}),
])
async def test_flow_result_returns_immediate_and_hash_bound_reads(flow_action, page, pagination):
    calls = []

    async def read(project_id, **query):
        calls.append({"project_id": project_id, **query})
        assert len(calls) == 1
        return page

    flow_action(read)
    assert await asyncio.to_thread(execute_action, "flow_result", {**_FLOW_QUERY, **pagination}) == page
    assert calls == [{**_FLOW_QUERY, "offset": 0, "expected_hash": None, **pagination}]


@pytest.mark.asyncio
async def test_flow_result_stops_when_the_original_authorization_is_denied(flow_action):
    calls = 0

    async def read(_project_id, **_query):
        nonlocal calls
        calls += 1
        if calls == 1:
            return _RUNNING_FLOW
        raise DispatchError("Original authorization expired.", code="ORIGINAL_MANAGEMENT_IDENTITY_UNAVAILABLE")

    flow_action(read)
    result = await asyncio.to_thread(execute_action, "flow_result", _FLOW_QUERY)
    assert result["code"] == "ORIGINAL_MANAGEMENT_IDENTITY_UNAVAILABLE"
    assert calls == 2


@pytest.mark.asyncio
async def test_flow_result_stops_before_reading_a_different_binding(flow_action):
    generation = 1

    async def read(_project_id, **_query):
        nonlocal generation
        assert generation == 1
        asyncio.get_running_loop().call_soon(change_binding)
        return _RUNNING_FLOW

    def change_binding():
        nonlocal generation
        generation = 2

    flow_action(read, binding=lambda _project_id: (generation, "project"))
    result = await asyncio.to_thread(execute_action, "flow_result", _FLOW_QUERY)
    assert result["code"] == "PROJECT_REGISTRY_RECONCILE_REQUIRED"


@pytest.mark.asyncio
async def test_flow_result_budget_cancels_slow_retry_and_preserves_partial(flow_action, monkeypatch):
    from core.assistant_runtime import actions

    calls = 0
    retry_ended = asyncio.Event()

    async def read(_project_id, **_query):
        nonlocal calls
        calls += 1
        if calls == 1:
            return _RUNNING_FLOW
        try:
            await asyncio.Event().wait()
        finally:
            retry_ended.set()

    flow_action(read)
    monkeypatch.setattr(actions, "_FLOW_RESULT_WAIT_SECONDS", 0.1)
    result = await asyncio.wait_for(asyncio.to_thread(execute_action, "flow_result", _FLOW_QUERY), timeout=2)
    assert result == _RUNNING_FLOW
    assert calls == 2 and retry_ended.is_set()


@pytest.mark.asyncio
async def test_launcher_flow_result_tool_cancels_an_inflight_retry(flow_action, monkeypatch):
    from core.assistant_runtime import actions
    from core.infrastructure import native_runtime
    from tools import Key_Tools, personal_assistant_tools

    calls = 0
    retry_started, retry_ended, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def read(_project_id, **_query):
        nonlocal calls
        calls += 1
        if calls == 1:
            return _RUNNING_FLOW
        try:
            retry_started.set()
            await asyncio.Event().wait()
        finally:
            retry_ended.set()

    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: True)
    monkeypatch.setattr(personal_assistant_tools, "_identity", lambda: {"agentId": "assistant"})
    flow_action(read)
    monkeypatch.setattr(actions, "_FLOW_RESULT_WAIT_SECONDS", 5)
    Key_Tools._cached_key_tools.cache_clear()
    try:
        tool = next(tool for tool in Key_Tools.create_key_tools() if tool.name == "personal_assistant_action_tool")
        assert set(tool.args_schema.model_fields) == {"action", "parameters"}
        pending = asyncio.create_task(asyncio.to_thread(
            tool.func, action="flow_result", parameters=_FLOW_QUERY, _cancel_checker=cancelled.is_set))
        try:
            await asyncio.wait_for(retry_started.wait(), timeout=2)
        finally:
            cancelled.set()
        assert json.loads(await asyncio.wait_for(pending, timeout=2))["code"] == "FLOW_RESULT_CANCELLED"
        assert calls == 2 and retry_ended.is_set()
    finally:
        Key_Tools._cached_key_tools.cache_clear()


@pytest.mark.asyncio
async def test_authorization_status_plans_all_missing_scopes_in_one_read():
    calls = []

    async def status(project_id, *, planned_scopes):
        calls.append((project_id, planned_scopes))
        return {"scopes": ["teams:directory:read"], "grantRevision": 2}

    service = Dispatch()
    service.management = SimpleNamespace(authorization_status=status)
    bind_actions(service, asyncio.get_running_loop())
    try:
        result = await asyncio.to_thread(execute_action, "authorization_status", {
            "project_id": "test-project",
            "actions": ["team_list", "agent_list", "source_read", "source_search", "dispatch", "dispatch_list", "receipt"],
        })
        assert calls == [("test-project", ["agents:directory:read", "source:read", "teams:directory:read"])]
        assert result["missingScopes"] == ["agents:directory:read", "source:read"]
        upgrade = result["upgradeArguments"]
        assert upgrade["expected_scopes"] == ["teams:directory:read"]
        assert authorization_upgrade_approval_summary(upgrade)["assistantAddedScopes"] == result["missingScopes"]
        assert result["blockedActions"] == {
            "agent_list": ["agents:directory:read"], "source_read": ["source:read"], "source_search": ["source:read"],
        }
    finally:
        unbind_actions(service)


@pytest.mark.asyncio
@pytest.mark.parametrize("operator_open", [False, True])
async def test_recovery_plan_explains_original_references_and_respects_operator_tier(monkeypatch, operator_open):
    from core.assistant_runtime import action_tiers

    monkeypatch.setattr(action_tiers, "operator_tier_enabled", lambda: operator_open)
    calls = []

    async def status(project_id, *, planned_scopes, turn_id):
        calls.append((project_id, planned_scopes, turn_id))
        return {"status": "recovery_required", "scopes": [], "recoveryPlanAvailable": True}

    service = Dispatch()
    service.management = SimpleNamespace(authorization_status=status)
    bind_actions(service, asyncio.get_running_loop())
    try:
        result = await asyncio.to_thread(execute_action, "authorization_status", {
            "project_id": "test-project",
            "actions": ["management_receipt", "management_reconcile", "agent_list", "team_archive"],
        }, runtime={"turnId": "current"})
        scopes = ["agents:archive", "agents:directory:read", "teams:archive"] if operator_open else ["agents:directory:read"]
        assert calls == [("test-project", scopes, "current")]
        assert "upgradeArguments" not in result
        assert result["missingScopes"] == result["recoveryArguments"]["scopes"] == scopes
        assert result["originalReferenceRequiredActions"] == ["management_receipt", "management_reconcile"]
        assert result["operatorTierRequiredActions"] == ([] if operator_open else ["team_archive"])
        assert result["blockedActions"] == {"agent_list": ["agents:directory:read"], **(
            {"team_archive": ["agents:archive", "teams:archive"]} if operator_open else {})}
    finally:
        unbind_actions(service)


@pytest.mark.asyncio
async def test_scope_denial_points_to_one_batch_plan_without_replaying(monkeypatch):
    from core.assistant_runtime import action_tiers
    monkeypatch.setattr(action_tiers, "operator_tier_enabled", lambda: True)
    calls = []

    async def runtime(*args, **kwargs):
        calls.append("read")
        raise DispatchError("denied", code="SCOPE_DENIED")

    async def status(project_id, **kwargs):
        return {"scopes": ["teams:run"], "grantRevision": 1}

    service = Dispatch()
    service.management = SimpleNamespace(runtime=runtime, authorization_status=status)
    bind_actions(service, asyncio.get_running_loop())
    try:
        failure = await asyncio.to_thread(execute_action, "runtime_list", {"project_id": "test-project"})
        plan = failure["nextAction"]["parameters"]
        assert failure["nextAction"]["action"] == "authorization_status"
        assert plan == {"project_id": "test-project", "actions": ["runtime_list"]}
        plan.update(actions=["runtime_list", "team_run"], action_variants={"team_run": "blueprint"})
        result = await asyncio.to_thread(execute_action, "authorization_status", plan)
        assert result["upgradeArguments"]["add_scopes"] == ["operations:read", "teams:run:blueprint"]
        assert calls == ["read"]
    finally:
        unbind_actions(service)


@pytest.mark.asyncio
async def test_denied_active_list_reuses_only_the_authorized_overview():
    calls = []

    async def runtime(*args, **kwargs):
        raise DispatchError("missing", code="SCOPE_DENIED")

    async def overview(project_id, **kwargs):
        calls.append((project_id, kwargs))
        return {"inventory": {"activeOperations": {"partial": True, "total": 0}}}

    service = Dispatch()
    service.management = SimpleNamespace(runtime=runtime, platform_overview=overview)
    bind_actions(service, asyncio.get_running_loop())
    try:
        result = await asyncio.to_thread(execute_action, "runtime_list", {"project_id": "test-project"})
        assert result["code"] == "SCOPE_DENIED" and result["complete"] is False
        assert result["overview"]["inventory"]["activeOperations"]["partial"] is True
        for extra in ({"kind": "team_run"}, {"offset": 3}, {"state": "terminal"}):
            denied = await asyncio.to_thread(execute_action, "runtime_list", {"project_id": "test-project", **extra})
            assert denied["code"] == "SCOPE_DENIED" and "overview" not in denied
        assert calls == [("test-project", {"sections": ["inventory", "dispatches"]})]
    finally:
        unbind_actions(service)


def test_combined_file_agent_and_custom_team_plan_uses_all_scope_variants():
    from core.assistant_runtime.actions import AuthorizationStatus
    from core.assistant_runtime.management_scopes import plan_project_scopes

    plan = AuthorizationStatus(project_id="test-project", actions=["agent_create", "team_run"],
                               action_variants={"agent_create": "project_files_v1", "team_run": "blueprint"})
    assert plan_project_scopes(plan.actions, plan.action_variants) == {
        "agent_create": ["agents:create", "agents:create:files"],
        "team_run": ["teams:run", "teams:run:blueprint"]}
    with pytest.raises(ValueError):
        AuthorizationStatus(project_id="test-project", actions=["team_run"], action_variants={"team_run": "project_files_v1"})


@pytest.mark.asyncio
async def test_closed_operator_action_alone_does_not_offer_recovery_approval(monkeypatch):
    from core.assistant_runtime import action_tiers

    monkeypatch.setattr(action_tiers, "operator_tier_enabled", lambda: False)

    async def status(project_id, *, turn_id):
        return {"status": "recovery_required", "scopes": []}

    service = Dispatch()
    service.management = SimpleNamespace(authorization_status=status)
    bind_actions(service, asyncio.get_running_loop())
    try:
        result = await asyncio.to_thread(execute_action, "authorization_status", {
            "project_id": "test-project", "actions": ["runtime_command"],
        }, runtime={"turnId": "current"})
        assert result["operatorTierRequiredActions"] == ["runtime_command"]
        assert result["missingScopes"] == [] and result["blockedActions"] == {}
        assert "recoveryArguments" not in result
    finally:
        unbind_actions(service)


@pytest.mark.parametrize(("action", "scope"), [("task_list", "tasks:read"), ("source_read", "source:read"), ("source_search", "source:read")])
def test_denied_requested_query_explains_native_approval_without_granting_it(monkeypatch, action, scope):
    from core.infrastructure import native_runtime
    from core.assistant_runtime import actions
    from tools import personal_assistant_tools as tool

    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: True)
    monkeypatch.setattr(tool, "_identity", lambda: {"agentId": "assistant", "turnId": "turn"})
    monkeypatch.setattr(actions, "execute_action", lambda *_args, **_kwargs: {"ok": False, "code": "SCOPE_DENIED"})
    result = json.loads(tool.personal_assistant_action_tool(action, {"project_id": "project"}))
    assert result["code"] == "SCOPE_DENIED" and result["requiredScope"] == scope
    assert result["requiredScopes"] == [scope]
    assert "authorization_status" in result["nextStep"] and "personal_assistant_manage_tool" in result["nextStep"]
    assert "不自行宣称已授权" in result["nextStep"]


def test_denied_parameter_query_names_both_required_read_scopes(monkeypatch):
    from core.infrastructure import native_runtime
    from core.assistant_runtime import actions
    from tools import personal_assistant_tools as tool

    monkeypatch.setattr(native_runtime, "is_launcher_assistant_process", lambda: True)
    monkeypatch.setattr(tool, "_identity", lambda: {"agentId": "assistant", "turnId": "turn"})
    monkeypatch.setattr(actions, "execute_action", lambda *_args, **_kwargs: {"ok": False, "code": "SCOPE_DENIED"})
    result = json.loads(tool.personal_assistant_action_tool("session_parameters_get", {"project_id": "project"}))
    assert result["requiredScopes"] == ["sessions:parameters:read", "sessions:read"]
    assert "requiredScope" not in result and "缺失的权限" in result["nextStep"]


def _through_native_model_budget(payload):
    from core.infrastructure.tool_result_budget import apply_tool_result_budget, get_tool_result_budget
    from core.infrastructure.tool_result import package_tool_result_facts, render_tool_result_for_model
    from core.assistant_runtime.actions import configure_action_result_budget
    configure_action_result_budget()
    budget = get_tool_result_budget("personal_assistant_action_tool").packaging_max_chars
    raw = json.dumps({"source": "launcher-assistant", "untrustedContent": True, **payload}, ensure_ascii=False)
    result, outcome = apply_tool_result_budget(raw, tool_name="personal_assistant_action_tool")
    facts = package_tool_result_facts(result, tool_name="personal_assistant_action_tool", action="index", max_chars=budget)
    rendered = render_tool_result_for_model(facts, max_chars=budget)
    return raw, outcome, facts, rendered


def _assert_only_title_annotations_removed(original, projected):
    """Generic structural diff; deliberately does not traverse by schema keywords."""
    if isinstance(original, dict):
        assert isinstance(projected, dict) and projected.keys() <= original.keys()
        for key, value in original.items():
            if key not in projected:
                assert key == "title" and isinstance(value, str)
            else:
                _assert_only_title_annotations_removed(value, projected[key])
    elif isinstance(original, list):
        assert isinstance(projected, list) and len(original) == len(projected)
        for left, right in zip(original, projected):
            _assert_only_title_annotations_removed(left, right)
    else:
        assert type(original) is type(projected) and original == projected


def test_schema_title_compaction_preserves_business_keys_and_literal_data():
    from copy import deepcopy
    from core.assistant_runtime.actions import _schema_without_titles
    schema = {"title": "Root display", "type": "object", "required": ["title"],
        "properties": {"title": {"title": "Business title label", "type": "string", "maxLength": 120},
                       "nested": {"items": {"title": "Item label", "anyOf": [{"title": "Alt", "type": "integer"}]}}},
        "$defs": {"title": {"title": "Definition label", "type": "string"}},
        "default": {"title": "literal default", "nested": {"title": "literal nested"}},
        "examples": [{"title": "literal example"}], "x-extension": {"title": "unknown data"}}
    before = deepcopy(schema)
    compact = _schema_without_titles(schema)
    _assert_only_title_annotations_removed(schema, compact)
    assert compact["properties"]["title"] == {"type": "string", "maxLength": 120}
    assert compact["$defs"]["title"] == {"type": "string"}
    assert compact["default"] == schema["default"] and compact["examples"] == schema["examples"]
    assert compact["x-extension"] == schema["x-extension"]
    assert compact["required"] == ["title"] and schema == before


def test_management_navigation_builds_each_source_contract_registry_once_per_call(monkeypatch):
    from core.assistant_runtime import actions
    from core.web.services.external_management import contracts as source
    calls = []
    for name in ("contracts", "pa_managed_write_contracts"):
        original = getattr(source, name)
        def counted(original=original, name=name):
            calls.append(name)
            return original()
        monkeypatch.setattr(source, name, counted)

    first = actions._management_contracts()
    assert calls == ["contracts", "pa_managed_write_contracts"]
    calls.clear()
    second = actions._management_contracts()
    assert calls == ["contracts", "pa_managed_write_contracts"]
    assert {name: item[1] for name, item in first.items()} == {name: item[1] for name, item in second.items()}


@pytest.mark.anyio
async def test_launcher_index_remains_complete_json_through_native_budget():
    dispatch = Dispatch()
    bind_actions(dispatch, asyncio.get_running_loop())
    try:
        page = await asyncio.to_thread(execute_action, "index", {})
        assert all(type(row["required"]) is list for row in page["actions"])
        raw, outcome, facts, rendered = _through_native_model_budget(page)
        assert not facts.truncated, f"{len(page['actions'])} actions serialized to {len(raw)} chars"
        assert outcome is None and "truncated: false" in rendered
        assert json.loads(rendered.split("\nResult:\n", 1)[1]) == json.loads(raw)
    finally:
        unbind_actions(dispatch)


@pytest.mark.anyio
async def test_index_pages_cover_every_existing_contract_without_duplicate_or_schema_loss():
    from core.assistant_runtime import actions, local_actions
    dispatch = Dispatch()
    bind_actions(dispatch, asyncio.get_running_loop())
    try:
        expected = set(actions._SCHEMAS) | set(actions._documentation_contracts()) | set(actions._project_read_contracts())
        expected |= set(local_actions.contracts()) | set(actions._management_contracts())
        raw_contracts = {key: cls.model_json_schema() for key, cls in {
            **actions._SCHEMAS, **actions._documentation_contracts(), **actions._project_read_contracts()}.items()}
        raw_contracts.update({key: value["parameters"] for key, value in local_actions.contracts().items()})
        raw_contracts.update({key: value[1]["parameters"] for key, value in actions._management_contracts().items()})
        names, offset = [], 0
        while True:
            page = await asyncio.to_thread(execute_action, "index", {"offset": offset, "limit": 5})
            assert page["total"] == len(expected) and page["offset"] == offset
            assert len(page["actions"]) <= 5
            for row in page["actions"]:
                assert set(row) <= {"action", "description", "governed", "required", "available", "unavailableReason", "scope"}
                assert "parameters" not in row and type(row["governed"]) is bool and type(row["available"]) is bool
                assert type(row["required"]) is list and all(isinstance(name, str) for name in row["required"])
                assert row["required"] == (raw_contracts[row["action"]].get("required") or [])
                names.append(row["action"])
                description = await asyncio.to_thread(execute_action, "describe", {"action": row["action"]})
                assert description["parameters"]["additionalProperties"] is False
                _assert_only_title_annotations_removed(raw_contracts[row["action"]], description["parameters"])
                raw_description, outcome, facts, rendered = _through_native_model_budget(description)
                assert outcome is None and not facts.truncated and "truncated: false" in rendered, row["action"]
                assert json.loads(rendered.split("\nResult:\n", 1)[1]) == json.loads(raw_description)
                assert row["governed"] == description.get("governed", False)
                assert row["available"] == description.get("available", True)
                assert row["unavailableReason"] == description.get("unavailableReason", "")
            raw, outcome, facts, rendered = _through_native_model_budget(page)
            assert outcome is None and not facts.truncated and "truncated: false" in rendered
            assert json.loads(rendered.split("\nResult:\n", 1)[1]) == json.loads(raw)
            if page["nextOffset"] is None:
                break
            assert page["nextOffset"] == offset + len(page["actions"])
            offset = page["nextOffset"]
        assert len(names) == len(set(names)) and set(names) == expected and names == sorted(names)
        # Every permitted full-size window, not just default page boundaries,
        # must survive both native packaging and the model-visible facts header.
        for offset in range(len(names) + 1):
            page = await asyncio.to_thread(execute_action, "index", {"offset": offset, "limit": 12})
            raw, outcome, facts, rendered = _through_native_model_budget(page)
            assert outcome is None and not facts.truncated and "truncated: false" in rendered, (offset, len(raw))
            assert json.loads(rendered.split("\nResult:\n", 1)[1]) == json.loads(raw)
        beyond = await asyncio.to_thread(execute_action, "index", {"offset": 999999})
        assert beyond["actions"] == [] and beyond["nextOffset"] is None and beyond["total"] == len(expected)
        full_dispatch = await asyncio.to_thread(execute_action, "describe", {"action": "dispatch"})
        assert full_dispatch["description"] == actions._HELP["dispatch"]
        _assert_only_title_annotations_removed(actions.Dispatch.model_json_schema(), full_dispatch["parameters"])
        assert full_dispatch["parameters"]["properties"]["title"]["maxLength"] == 120
        valid = {"project_id": "p", "agent_id": "a", "dispatch_id": "d", "task": "literal", "title": "kept business field"}
        assert actions.Dispatch.model_validate(valid).title == "kept business field"
        with pytest.raises(ValueError):
            actions.Dispatch.model_validate({**valid, "title": "x" * 121})
    finally:
        unbind_actions(dispatch)


@pytest.mark.anyio
async def test_index_rows_expose_top_level_required_parameters():
    dispatch = Dispatch()
    bind_actions(dispatch, asyncio.get_running_loop())
    try:
        async def row_for(action):
            offset = 0
            while True:
                page = await asyncio.to_thread(execute_action, "index", {"query": action, "offset": offset})
                row = next((row for row in page["actions"] if row["action"] == action), None)
                if row is not None:
                    detail = await asyncio.to_thread(execute_action, "describe", {"action": action})
                    assert row["required"] == (detail["parameters"].get("required") or [])
                    return row
                offset = page["nextOffset"]
                assert offset is not None, action

        assert set((await row_for("agent_create"))["required"]) == {
            "project_id", "request_id", "display_name", "model_id"}
        dispatch_row = await row_for("dispatch")
        assert {"project_id", "agent_id", "dispatch_id"} <= set(dispatch_row["required"])
        assert "task" not in dispatch_row["required"]  # top-level only, not anyOf
        assert (await row_for("receipt"))["required"] == ["dispatch_id"]
        assert (await row_for("settings_catalog"))["required"] == []
    finally:
        unbind_actions(dispatch)


@pytest.mark.anyio
async def test_index_query_search_and_unavailable_reasons_remain_visible():
    from core.assistant_runtime import local_actions
    dispatch = Dispatch()
    bind_actions(dispatch, asyncio.get_running_loop())
    try:
        async def matching_actions(query):
            names, offset = set(), 0
            while offset is not None:
                page = await asyncio.to_thread(execute_action, "index", {"query": query, "offset": offset})
                names.update(row["action"] for row in page["actions"])
                offset = page["nextOffset"]
            return names

        assert await matching_actions("SESSION") >= {"session_get", "session_config_get"}
        assert "session_config_get" in await matching_actions("历史")
        for name in ("provider_remove", "model_remove"):
            page = await asyncio.to_thread(execute_action, "index", {"query": name})
            row = next(r for r in page["actions"] if r["action"] == name)
            assert row["available"] is False
            assert row["unavailableReason"] == local_actions.contracts()[name]["unavailableReason"]
            _raw, _outcome, facts, rendered = _through_native_model_budget(page)
            assert not facts.truncated and row["unavailableReason"] in rendered
        none = await asyncio.to_thread(execute_action, "index", {"query": "definitely_unknown_action"})
        assert none["total"] == 0 and none["actions"] == [] and none["nextOffset"] is None
        schema = await asyncio.to_thread(execute_action, "describe", {"action": "index"})
        assert schema["parameters"]["additionalProperties"] is False
        assert set(schema["parameters"]["properties"]) == {"query", "offset", "limit"}
        assert schema["parameters"]["properties"]["limit"]["maximum"] == 12
        for unknown in ("agent_sessions", "workspace_list", "sessions", "nonexistent"):
            with pytest.raises(ValueError, match="Unknown Launcher action"):
                await asyncio.to_thread(execute_action, "describe", {"action": unknown})
            with pytest.raises(ValueError, match="Unknown Launcher action"):
                await asyncio.to_thread(execute_action, unknown, {})
    finally:
        unbind_actions(dispatch)


@pytest.mark.anyio
@pytest.mark.parametrize("parameters", [{"query": True}, {"query": None}, {"query": "x" * 65},
    {"offset": -1}, {"offset": True}, {"offset": "1"}, {"offset": 1_000_001},
    {"limit": 0}, {"limit": 13}, {"limit": False}, {"limit": "12"}, {"url": "http://unused"}])
async def test_index_query_is_strict_bounded_and_closed(parameters):
    dispatch = Dispatch()
    bind_actions(dispatch, asyncio.get_running_loop())
    try:
        with pytest.raises(ValueError, match="Index parameters"):
            await asyncio.to_thread(execute_action, "index", parameters)
    finally:
        unbind_actions(dispatch)


@pytest.mark.anyio
async def test_avatar_catalog_action_uses_registered_project_and_strict_native_query():
    from types import SimpleNamespace
    calls = []
    async def avatar_options(project_id, **query):
        calls.append((project_id, query))
        return {'options': [], 'total': 0, 'offset': query.get('offset', 0), 'nextOffset': None, 'untrustedContent': True}
    dispatch = Dispatch(); dispatch.management = SimpleNamespace(avatar_options=avatar_options)
    bind_actions(dispatch, asyncio.get_running_loop())
    try:
        index = await asyncio.to_thread(execute_action, 'index', {"query": "avatar_options"})
        assert 'avatar_options' in {row['action'] for row in index['actions']}
        contract = await asyncio.to_thread(execute_action, 'describe', {'action': 'avatar_options'})
        assert contract['parameters']['additionalProperties'] is False
        assert await asyncio.to_thread(execute_action, 'avatar_options', {'project_id': 'test-project', 'offset': 2, 'limit': 3}) == {
            'options': [], 'total': 0, 'offset': 2, 'nextOffset': None, 'untrustedContent': True}
        for patch in ({'project_id': 'other'}, {'offset': True}, {'limit': 31}, {'path': '/private'}):
            with pytest.raises(ValueError):
                await asyncio.to_thread(execute_action, 'avatar_options', {'project_id': 'test-project', **patch})
        assert calls == [('test-project', {'offset': 2, 'limit': 3})]
    finally:
        unbind_actions(dispatch)


def test_actions_default_deny_without_owner_loop():
    with pytest.raises(ValueError, match="not running"):
        execute_action("projects", {})


@pytest.mark.anyio
async def test_session_metadata_action_requires_registered_project_and_closed_query():
    from types import SimpleNamespace
    observed = []

    async def session(project_id, **parameters):
        observed.append((project_id, parameters))
        return {"session": {"id": parameters["session_id"]}, "untrustedContent": True}

    dispatch = Dispatch()
    dispatch.management = SimpleNamespace(session=session)
    bind_actions(dispatch, asyncio.get_running_loop())
    try:
        schema = await asyncio.to_thread(execute_action, "describe", {"action": "session_get"})
        assert schema["parameters"]["additionalProperties"] is False
        result = await asyncio.to_thread(execute_action, "session_get", {
            "project_id": "test-project", "session_id": "session-1"})
        assert result["session"]["id"] == "session-1" and result["untrustedContent"] is True
        for parameters in (
            {"project_id": "unregistered", "session_id": "session-1"},
            {"project_id": "test-project", "session_id": "../session-1"},
            {"project_id": "test-project", "session_id": "session-1", "project_root": "/arbitrary"},
        ):
            with pytest.raises(ValueError):
                await asyncio.to_thread(execute_action, "session_get", parameters)
        assert observed == [("test-project", {"session_id": "session-1"})]
    finally:
        unbind_actions(dispatch)


@pytest.mark.anyio
async def test_session_config_is_neutral_closed_read_with_explicit_historical_description():
    from types import SimpleNamespace
    from core.web.services.external_management.contracts import ACTION_MODELS
    observed = []
    async def session_config(project_id, **parameters):
        observed.append((project_id, parameters))
        return {"source": "session_agent_config_revision", "untrustedContent": True,
                "config": {"sessionId": parameters["session_id"]}}
    dispatch = Dispatch()
    dispatch.management = SimpleNamespace(session_config=session_config)
    bind_actions(dispatch, asyncio.get_running_loop())
    try:
        index = await asyncio.to_thread(execute_action, "index", {"query": "session_config_get"})
        assert "session_config_get" in {r["action"] for r in index["actions"]}
        assert "session_config_get" not in ACTION_MODELS
        schema = await asyncio.to_thread(execute_action, "describe", {"action": "session_config_get"})
        assert schema["parameters"]["additionalProperties"] is False
        assert "历史" in schema["description"] and "active Turn" in schema["description"] and "不返回预算" in schema["description"]
        result = await asyncio.to_thread(execute_action, "session_config_get", {"project_id": "test-project", "session_id": "session-1"})
        assert result["source"] == "session_agent_config_revision"
        for patch in ({"project_id": "other"}, {"session_id": "../session"}, {"effective": True}, {"agent_id": "other"}):
            with pytest.raises(ValueError):
                await asyncio.to_thread(execute_action, "session_config_get", {"project_id": "test-project", "session_id": "session-1", **patch})
        assert observed == [("test-project", {"session_id": "session-1"})]
    finally:
        unbind_actions(dispatch)


@pytest.mark.anyio
async def test_session_config_compare_action_preserves_read_scope_and_explicit_comparison_contract():
    from types import SimpleNamespace
    from core.web.services.external_management.contracts import ACTION_MODELS, SCOPES
    calls = []
    async def compare(project_id, **parameters):
        calls.append((project_id, parameters))
        return {"source": "session_agent_config_comparison", "sessionId": parameters["session_id"], "sameRevision": False}
    dispatch = Dispatch()
    dispatch.management = SimpleNamespace(session_config_compare=compare)
    bind_actions(dispatch, asyncio.get_running_loop())
    try:
        page = await asyncio.to_thread(execute_action, "index", {"query": "session_config_compare"})
        assert {r["action"] for r in page["actions"]} >= {"session_config_compare", "session_config_get"}
        assert next(r for r in page["actions"] if r["action"] == "session_config_compare")["governed"] is False
        assert "session_config_compare" not in ACTION_MODELS and "sessions:read" in SCOPES
        assert "legacy:receipts:read" in SCOPES
        description = await asyncio.to_thread(execute_action, "describe", {"action": "session_config_compare"})
        assert description["parameters"]["additionalProperties"] is False
        assert set(description["parameters"]["properties"]) == {"session_id", "project_id"}
        assert "同一 Agent 当前 compiled" in description["description"] and "不根据时间戳" in description["description"]
        history = await asyncio.to_thread(execute_action, "describe", {"action": "session_config_get"})
        assert "不能据时间戳" in history["description"] and "session_config_compare" in history["description"]
        raw, outcome, facts, rendered = _through_native_model_budget(description)
        assert outcome is None and not facts.truncated and "truncated: false" in rendered
        assert json.loads(rendered.split("\nResult:\n", 1)[1]) == json.loads(raw)
        result = await asyncio.to_thread(execute_action, "session_config_compare", {"project_id": "test-project", "session_id": "session-1"})
        assert result["source"] == "session_agent_config_comparison"
        for patch in ({"project_id": "other"}, {"session_id": "../bad"}, {"current": True}, {"expected_agent_id": "other"}):
            with pytest.raises(ValueError):
                await asyncio.to_thread(execute_action, "session_config_compare", {"project_id": "test-project", "session_id": "session-1", **patch})
        assert calls == [("test-project", {"session_id": "session-1"})]
    finally:
        unbind_actions(dispatch)


@pytest.mark.anyio
async def test_registered_project_discovery_and_native_dispatch_reuse():
    dispatch = Dispatch()
    bind_actions(dispatch, asyncio.get_running_loop())
    try:
        projects = await asyncio.to_thread(execute_action, "projects", {})
        assert projects == {"projects": [{"projectId": "test-project"}], "skippedProjects": []}
        result = await asyncio.to_thread(execute_action, "dispatch", {
            "project_id": "test-project", "agent_id": "agent-1", "task": "查项目状态",
            "dispatch_id": "dispatch-1"}, runtime={"agentId": "assistant", "sessionId": "own", "turnId": "turn"})
        assert result["taskId"] == "native-1"
        with pytest.raises(ValueError):
            await asyncio.to_thread(execute_action, "dispatch", {"project_root": "/arbitrary"})
        with pytest.raises(ValueError):
            await asyncio.to_thread(execute_action, "agents", {"project_id": "unregistered"})
        with pytest.raises(ValueError):
            await asyncio.to_thread(execute_action, "approve", {"decision": "accept"})
    finally:
        unbind_actions(dispatch)


@pytest.mark.anyio
async def test_offline_error_stays_a_bounded_tool_receipt():
    class Offline(Dispatch):
        async def discover(self, project_id):
            raise DispatchError("Native task operation failed", code="BACKEND_UNAVAILABLE")
    dispatch = Offline()
    bind_actions(dispatch, asyncio.get_running_loop())
    try:
        result = await asyncio.to_thread(execute_action, "agents", {"project_id": "test-project"})
        assert result == {"ok": False, "code": "BACKEND_UNAVAILABLE", "message": "Native task operation failed"}
    finally:
        unbind_actions(dispatch)


@pytest.mark.anyio
async def test_management_wait_includes_native_write_timeout_and_original_receipt(tmp_path, monkeypatch):
    from core.assistant_runtime import actions
    from core.assistant_runtime.dispatch import DispatchService
    from core.external_agent.backend_client import BackendClientError

    calls, waits = [], []

    class Client:
        async def diagnostics(self):
            return {"status": "healthy"}

        async def management_action(self, **values):
            calls.append(("write", values))
            error = BackendClientError("slow native write", code="BACKEND_TIMEOUT")
            error.management_action = values["action"]
            error.management_request_id = values["request_id"]
            raise error

        async def management_receipt(self, **values):
            calls.append(("receipt", values))
            return {"status": "completed", "action": values["action"], "requestId": values["request_id"],
                "verified": True, "reused": True, "agent": {"agentId": "agent-a"}}

    submit = asyncio.run_coroutine_threadsafe

    def observe_wait(coroutine, loop):
        pending = submit(coroutine, loop)

        class Future:
            def result(self, timeout):
                waits.append(timeout)
                assert timeout == 125, "25s POST plus receipt recovery must fit inside the tool wait"
                return pending.result(timeout=2)

            def cancel(self):
                return pending.cancel()

        return Future()

    service = DispatchService(tmp_path / "profile", {"p": tmp_path / "project"},
        client_factory=lambda *_args, **_kwargs: Client())
    bind_actions(service, asyncio.get_running_loop())
    monkeypatch.setattr(actions.asyncio, "run_coroutine_threadsafe", observe_wait)
    try:
        result = await asyncio.to_thread(execute_action, "agent_archive", {
            "project_id": "p", "request_id": "slow-1", "agent_id": "agent-a", "expected_config_revision": 3},
            governed=True)
    finally:
        unbind_actions(service)
    assert result["status"] == "completed" and result["reconciledAfterTimeout"] is True
    assert waits == [125] and [kind for kind, _ in calls] == ["write", "receipt"]
    assert calls[1][1] == {"action": "agent_archive", "request_id": "slow-1"}


@pytest.mark.anyio
async def test_expired_management_wait_releases_local_locks_and_preserves_native_writer(tmp_path, monkeypatch):
    from threading import Event
    from core.assistant_runtime import actions
    from core.assistant_runtime.dispatch import DispatchService

    entered, cancelled = Event(), asyncio.Event()
    finish_native = asyncio.Event()
    native_writes, lookups, remote_tasks = [], [], []

    async def native_write():
        native_writes.append("agent-a")
        entered.set()
        await finish_native.wait()
        return {"agentId": "agent-a"}

    class Client:
        async def diagnostics(self):
            return {"status": "healthy"}

        async def management_action(self, **values):
            # An accepted server request outlives its disconnected client.
            remote = asyncio.create_task(native_write())
            remote_tasks.append(remote)
            try:
                return await asyncio.shield(remote)
            finally:
                cancelled.set()

        async def management_receipt(self, **values):
            lookups.append(values)
            done = bool(remote_tasks) and remote_tasks[0].done()
            return {"status": "completed" if done else "unknown", "action": values["action"],
                "requestId": values["request_id"], "verified": done, "reused": True,
                **({"agent": remote_tasks[0].result()} if done else {})}

    service = DispatchService(tmp_path / "profile", {"p": tmp_path / "project"},
        client_factory=lambda *_args, **_kwargs: Client())
    submit = asyncio.run_coroutine_threadsafe
    local_futures = []

    def expire_wait(coroutine, loop):
        pending = submit(coroutine, loop)
        local_futures.append(pending)

        class Future:
            def result(self, timeout):
                assert timeout == 125
                # Startup includes persisted management admission. Give that
                # readiness barrier its own budget under parallel Windows I/O;
                # the operation timeout below remains deliberately short.
                assert entered.wait(10), "native writer did not reach the readiness barrier"
                return pending.result(timeout=0.03)

            def cancel(self):
                return pending.cancel()

        return Future()

    parameters = {"project_id": "p", "request_id": "slow-1", "agent_id": "agent-a", "expected_config_revision": 3}
    bind_actions(service, asyncio.get_running_loop())
    try:
        with monkeypatch.context() as patch:
            patch.setattr(actions.asyncio, "run_coroutine_threadsafe", expire_wait)
            with pytest.raises(ValueError, match="原生请求尚未确认"):
                await asyncio.to_thread(execute_action, "agent_archive", parameters, governed=True)
        await asyncio.wait_for(cancelled.wait(), timeout=1)
        assert local_futures[0].cancelled()
        assert not service._project_locks["p"].locked()
        assert all(not lock.locked() for lock in service.management._locks.values())
        assert not remote_tasks[0].done()
        reference = {"project_id": "p", "action": "agent_archive", "request_id": "slow-1"}
        progress = await asyncio.wait_for(asyncio.to_thread(execute_action, "management_receipt", reference), timeout=1)
        assert progress["status"] == "unknown"
        finish_native.set()
        await remote_tasks[0]
        final = await asyncio.to_thread(execute_action, "management_receipt", reference)
        assert final["status"] == "completed" and final["agent"]["agentId"] == "agent-a"
        assert await asyncio.to_thread(execute_action, "agent_archive", parameters, governed=True) == final
        assert native_writes == ["agent-a"] and len(lookups) == 3
    finally:
        finish_native.set()
        if remote_tasks:
            await asyncio.gather(*remote_tasks)
        unbind_actions(service)


@pytest.mark.anyio
async def test_quote_mode_without_operator_basis_fails_before_record_or_network(tmp_path, monkeypatch):
    from core.assistant_runtime import native
    from core.assistant_runtime.dispatch import DispatchService
    runtime = {"agentId": "assistant-a", "sessionId": "assistant-session", "turnId": "turn-a"}
    monkeypatch.setattr(native, "read_recent_operator_messages", lambda *_args, **_kwargs: [], raising=False)
    service = DispatchService(tmp_path / "profile", {"test-project": tmp_path / "project"},
        client_factory=lambda *_args, **_kwargs: pytest.fail("basis-less quote reached network"))
    bind_actions(service, asyncio.get_running_loop())
    try:
        result = await asyncio.to_thread(execute_action, "dispatch", {
            "project_id": "test-project", "agent_id": "agent-1", "task_source": {"start_after": "只回复"},
            "dispatch_id": "source-1"}, runtime=runtime)
        assert result["ok"] is False and result["code"] == "TASK_SOURCE_NO_OPERATOR_MESSAGE"
        assert not list(tmp_path.rglob("*.json"))
    finally:
        unbind_actions(service)


@pytest.mark.anyio
async def test_dispatch_accepts_assistant_authored_task_without_any_marker_binding(tmp_path, monkeypatch):
    from core.assistant_runtime import native
    from core.assistant_runtime.dispatch import DispatchService
    marker = "E3_RECEIPT_3E159D2DFC294ED1"
    runtime = {"agentId": "assistant-a", "sessionId": "assistant-session", "turnId": "turn-a"}
    started = []

    class Client:
        async def diagnostics(self):
            return {}

        async def start_task(self, **kwargs):
            started.append(kwargs)
            return {"taskId": "native-free", "status": "running"}

    monkeypatch.setattr(native, "read_recent_operator_messages", lambda *_args, **_kwargs: [
        {**runtime, "eventId": "user-a", "content": "只回复 " + marker, "sequence": 2,
         "timestampMs": 0}], raising=False)
    service = DispatchService(tmp_path / "profile", {"test-project": tmp_path / "project"},
        client_factory=lambda *_args, **_kwargs: Client())
    bind_actions(service, asyncio.get_running_loop())
    try:
        result = await asyncio.to_thread(execute_action, "dispatch", {
            "project_id": "test-project", "agent_id": "agent-1", "task": "只回复 " + marker[:-1] + "4",
            "dispatch_id": "source-1"}, runtime=runtime)
        assert result["nativeTaskId"] == "native-free"
        assert started[0]["task"] == "只回复 " + marker[:-1] + "4"
    finally:
        unbind_actions(service)


@pytest.mark.parametrize("source", [{}, {"task": "x", "task_source": {}}, {"task": None}, {"task_source": None},
    {"task_source": {"start_after": "x" * 257}}, {"task_source": {"sessionId": "other"}},
    {"task_source": {}, "source_ref": {"turnId": "model-selected"}},
    {"retry_of": "model-retry-1", "task_source": {}},
    {"retry_of": "model-retry-1", "task": "x", "task_source": {}}],
    ids=["missing", "both", "null_raw", "null_selector", "long_anchor", "target_identity", "forged_ref",
         "retry_with_selector", "retry_with_all"])
def test_dispatch_model_schema_keeps_closed_source_combinations(source):
    from pydantic import ValidationError
    from core.assistant_runtime.actions import Dispatch as Schema
    with pytest.raises(ValidationError):
        Schema.model_validate({"project_id": "project", "agent_id": "agent", "dispatch_id": "request", **source})
    schema = Schema.model_json_schema()
    assert {tuple(item["required"]) for item in schema["anyOf"]} == {("task",), ("task_source",), ("retry_of",)}
    assert "oneOf" not in schema
    assert schema["additionalProperties"] is False
    assert schema["$defs"]["TaskSelector"]["additionalProperties"] is False


@pytest.mark.parametrize("source", [{"task": "x"}, {"task_source": {}}, {"retry_of": "model-retry-1"},
    {"retry_of": "model-retry-1", "task": "x"}],
    ids=["raw", "selector", "retry_only", "retry_with_task"])
def test_dispatch_model_schema_accepts_closed_source_combinations(source):
    from core.assistant_runtime.actions import Dispatch as Schema
    values = Schema.model_validate({"project_id": "project", "agent_id": "agent", "dispatch_id": "request", **source})
    assert values.retry_of == source.get("retry_of")
    assert values.task == source.get("task")


@pytest.mark.anyio
async def test_api_describe_exposes_only_local_pointer_view_fields_within_native_budget():
    dispatch = Dispatch()
    bind_actions(dispatch, asyncio.get_running_loop())
    try:
        description = execute_action("describe", {"action": "api_describe"})
        assert set(description["parameters"]["properties"]) == {
            "project_id", "operation_id", "document_pointer", "offset", "limit", "expected_document_digest"}
        assert description["parameters"]["properties"]["document_pointer"]["default"] == ""
        raw, outcome, facts, rendered = _through_native_model_budget(description)
        assert len(raw) <= 3400 and outcome is None and not facts.truncated
        assert json.loads(rendered.split("\nResult:\n", 1)[1]) == json.loads(raw)
    finally:
        unbind_actions(dispatch)


# --- project_lifecycle restart out-of-process escape hatch ------------------

_RESTART_PARAMS = {"project_id": "p:main", "operation": "restart", "request_id": "request-1"}


class Registry:
    """Minimal dispatch-side surface: registry membership plus root lookup."""

    def __init__(self, tmp_path):
        self.root = tmp_path / "project"
        self.root.mkdir(exist_ok=True)
        self.skipped = []
        self.discover_error = None

    def project_ids(self):
        return ("p:main",)

    def _project(self, project_id, require_available=True):
        if project_id != "p:main":
            raise DispatchError("Project is not in the host-authorized registry.", code="PROJECT_NOT_AUTHORIZED")
        return self.root

    async def available_projects(self, **_kwargs):
        return {"projects": [{"projectId": "p:main"}], "skippedProjects": list(self.skipped),
                "total": 1, "offset": 0, "registryRevision": 1, "nextOffset": None, "message": "本页可调用 1 个项目。"}

    async def discover(self, project_id):
        if self.discover_error is not None:
            raise self.discover_error
        return {"agents": [{"agentId": "agent-1"}], "projectId": project_id}


class UnknownBroker:
    """Electron-main claim queue that never admits a delivery."""

    def __init__(self):
        self.calls = []

    async def invoke(self, action, request, **kwargs):
        self.calls.append((action, request))
        return {"schemaVersion": 1, **request, "state": "unknown", "code": "control_unavailable"}


def _drift_skip(project_id="p:main"):
    return {"projectId": project_id, "code": "RUNTIME_IDENTITY_MISMATCH", "message": "项目后端的版本或项目身份校验失败。",
            "recovery": {"action": "project_lifecycle", "operation": "restart", "projectId": project_id,
                         "tool": "personal_assistant_manage_tool", "receiptAction": "project_lifecycle_receipt",
                         "bypassesProjectBackend": True}}


def _mock_launcher_spawn(monkeypatch, calls, *, returncode=0):
    from scripts.windowless_subprocess import no_window_subprocess_kwargs

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(returncode=returncode)

    monkeypatch.setattr("core.assistant_runtime.actions.subprocess.run", fake_run)
    return {"shell": False, "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL, "timeout": 240.0, **no_window_subprocess_kwargs()}


def _armed_registry(tmp_path):
    registry = Registry(tmp_path)
    registry.skipped = [_drift_skip()]
    return registry


@pytest.mark.anyio
async def test_plain_claim_failure_without_drift_evidence_never_spawns_a_restart(tmp_path, monkeypatch):
    spawn_calls = []
    expected_kwargs = _mock_launcher_spawn(monkeypatch, spawn_calls)
    monkeypatch.setattr("core.assistant_runtime.actions._launcher_executable",
                        lambda: tmp_path / "VibelutionLauncher.exe")
    (tmp_path / "VibelutionLauncher.exe").write_bytes(b"")
    registry, broker = Registry(tmp_path), UnknownBroker()
    bind_actions(registry, asyncio.get_running_loop(), main_control=broker)
    try:
        result = await asyncio.to_thread(execute_action, "project_lifecycle", dict(_RESTART_PARAMS), governed=True)
    finally:
        unbind_actions(registry)
    # The native unknown stays verbatim: no degraded marker, no subprocess.
    assert result == {"schemaVersion": 1, "projectId": "p:main", "operation": "restart",
                      "requestId": "request-1", "state": "unknown", "code": "control_unavailable"}
    assert "degraded" not in result and "launcherFallbackHint" not in result
    assert spawn_calls == []


@pytest.mark.anyio
async def test_skipped_project_recovery_arms_the_restart_escape(tmp_path, monkeypatch):
    spawn_calls = []
    expected_kwargs = _mock_launcher_spawn(monkeypatch, spawn_calls)
    exe = tmp_path / "VibelutionLauncher.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr("core.assistant_runtime.actions._launcher_executable", lambda: exe)
    registry = _armed_registry(tmp_path)
    broker = UnknownBroker()
    bind_actions(registry, asyncio.get_running_loop(), main_control=broker)
    try:
        # The recovery-carrying skip arms this session for the escape hatch.
        projects = await asyncio.to_thread(execute_action, "projects", {})
        assert projects["skippedProjects"][0]["recovery"]["operation"] == "restart"
        result = await asyncio.to_thread(execute_action, "project_lifecycle", dict(_RESTART_PARAMS), governed=True)
    finally:
        unbind_actions(registry)
    assert broker.calls == [("project_lifecycle", {"projectId": "p:main", "operation": "restart",
                                                   "requestId": "request-1"})]
    assert len(spawn_calls) == 1
    argv, kwargs = spawn_calls[0]
    assert argv == [str(exe), "--project", str(registry.root), "restart"]
    # STARTUPINFO objects compare by identity; assert the rest exactly and the
    # window-hiding flags by value.
    assert ({key: value for key, value in kwargs.items() if key != "startupinfo"}
            == {key: value for key, value in expected_kwargs.items() if key != "startupinfo"})
    if os.name == "nt":
        # 无控制台红线：CREATE_NO_WINDOW + 隐藏窗口 STARTUPINFO，且绝不走 shell。
        assert kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW
        assert kwargs["startupinfo"].dwFlags & subprocess.STARTF_USESHOWWINDOW
        assert kwargs["startupinfo"].wShowWindow == subprocess.SW_HIDE
    else:
        assert "startupinfo" not in kwargs and "creationflags" not in kwargs
    assert result["code"] == "launcher_restart_fallback" and result["degraded"] is True
    assert result["fallback"] == "launcher" and result["state"] == "unknown"
    assert result["nativeState"] == "unknown" and result["nativeCode"] == "control_unavailable"
    assert result["launcherExitCode"] == 0
    assert "request-1" in result["message"] and "project_lifecycle_receipt" in result["message"]


@pytest.mark.anyio
async def test_identity_mismatch_from_a_popped_project_action_arms_the_escape(tmp_path, monkeypatch):
    spawn_calls = []
    _mock_launcher_spawn(monkeypatch, spawn_calls)
    exe = tmp_path / "VibelutionLauncher.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr("core.assistant_runtime.actions._launcher_executable", lambda: exe)
    registry = Registry(tmp_path)
    # ``task_list`` pops project_id from args before the coroutine runs, so the
    # arm must survive on the pre-pop capture.
    async def drift(*_args, **_kwargs):
        raise DispatchError("项目后端的版本或项目身份校验失败。", code="RUNTIME_IDENTITY_MISMATCH")
    registry.management = SimpleNamespace(active_tasks=drift)
    broker = UnknownBroker()
    bind_actions(registry, asyncio.get_running_loop(), main_control=broker)
    try:
        denied = await asyncio.to_thread(execute_action, "task_list", {"project_id": "p:main"})
        assert denied["code"] == "RUNTIME_IDENTITY_MISMATCH"
        result = await asyncio.to_thread(execute_action, "project_lifecycle", dict(_RESTART_PARAMS), governed=True)
    finally:
        unbind_actions(registry)
    assert result["code"] == "launcher_restart_fallback" and len(spawn_calls) == 1


@pytest.mark.anyio
async def test_escape_ignores_plain_skips_stop_operations_and_repeat_request_ids(tmp_path, monkeypatch):
    spawn_calls = []
    _mock_launcher_spawn(monkeypatch, spawn_calls)
    exe = tmp_path / "VibelutionLauncher.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr("core.assistant_runtime.actions._launcher_executable", lambda: exe)
    registry = Registry(tmp_path)
    registry.skipped = [{"projectId": "p:main", "code": "BACKEND_UNAVAILABLE", "message": "无法连接该项目后端。"}]
    broker = UnknownBroker()
    bind_actions(registry, asyncio.get_running_loop(), main_control=broker)
    try:
        # A plain offline skip (no recovery) must not arm the escape.
        await asyncio.to_thread(execute_action, "projects", {})
        stop_params = {**_RESTART_PARAMS, "operation": "stop"}
        plain = await asyncio.to_thread(execute_action, "project_lifecycle", dict(stop_params), governed=True)
        assert "degraded" not in plain
        # Arming now covers the restart operation; stop stays native even armed.
        registry.skipped = [_drift_skip()]
        await asyncio.to_thread(execute_action, "projects", {})
        stopped = await asyncio.to_thread(execute_action, "project_lifecycle", dict(stop_params), governed=True)
        assert "degraded" not in stopped
        first = await asyncio.to_thread(execute_action, "project_lifecycle", dict(_RESTART_PARAMS), governed=True)
        assert first["code"] == "launcher_restart_fallback" and len(spawn_calls) == 1
        # The same requestId never falls back twice.
        second = await asyncio.to_thread(execute_action, "project_lifecycle", dict(_RESTART_PARAMS), governed=True)
        assert second["code"] == "control_unavailable" and "degraded" not in second
    finally:
        unbind_actions(registry)
    assert len(spawn_calls) == 1


@pytest.mark.anyio
async def test_escape_never_stacks_while_a_restart_is_in_flight(tmp_path, monkeypatch):
    from core.assistant_runtime import actions
    spawn_calls = []
    _mock_launcher_spawn(monkeypatch, spawn_calls)
    exe = tmp_path / "VibelutionLauncher.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr("core.assistant_runtime.actions._launcher_executable", lambda: exe)
    registry = _armed_registry(tmp_path)
    broker = UnknownBroker()
    bind_actions(registry, asyncio.get_running_loop(), main_control=broker)
    try:
        await asyncio.to_thread(execute_action, "projects", {})
        assert actions._fallback_in_flight.acquire(blocking=False)
        try:
            result = await asyncio.to_thread(execute_action, "project_lifecycle", dict(_RESTART_PARAMS), governed=True)
        finally:
            actions._fallback_in_flight.release()
    finally:
        unbind_actions(registry)
    assert spawn_calls == []
    assert result["code"] == "launcher_restart_fallback" and result["degraded"] is True
    assert result["launcherError"] == "另一个进程外重启正在执行，本次未叠加"


@pytest.mark.anyio
async def test_missing_launcher_executable_keeps_the_native_outcome_with_a_hint(tmp_path, monkeypatch):
    spawn_calls = []
    _mock_launcher_spawn(monkeypatch, spawn_calls)
    monkeypatch.setattr("core.assistant_runtime.actions._launcher_executable",
                        lambda: tmp_path / "absent" / "VibelutionLauncher.exe")
    registry = _armed_registry(tmp_path)
    broker = UnknownBroker()
    bind_actions(registry, asyncio.get_running_loop(), main_control=broker)
    try:
        await asyncio.to_thread(execute_action, "projects", {})
        result = await asyncio.to_thread(execute_action, "project_lifecycle", dict(_RESTART_PARAMS), governed=True)
    finally:
        unbind_actions(registry)
    assert spawn_calls == []
    assert result["code"] == "control_unavailable" and "degraded" not in result
    assert "VibelutionLauncher.exe" in result["launcherFallbackHint"]


@pytest.mark.anyio
async def test_registry_resolution_failure_keeps_the_original_error(tmp_path, monkeypatch):
    spawn_calls = []
    _mock_launcher_spawn(monkeypatch, spawn_calls)
    exe = tmp_path / "VibelutionLauncher.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr("core.assistant_runtime.actions._launcher_executable", lambda: exe)
    registry = _armed_registry(tmp_path)
    broker = UnknownBroker()
    bind_actions(registry, asyncio.get_running_loop(), main_control=broker)
    try:
        await asyncio.to_thread(execute_action, "projects", {})
        registry.skipped = []

        def broken(project_id, require_available=True):
            raise DispatchError("Project is not in the host-authorized registry.", code="PROJECT_NOT_AUTHORIZED")

        registry._project = broken
        result = await asyncio.to_thread(execute_action, "project_lifecycle", dict(_RESTART_PARAMS), governed=True)
    finally:
        unbind_actions(registry)
    assert spawn_calls == []
    assert result == {"schemaVersion": 1, "projectId": "p:main", "operation": "restart",
                      "requestId": "request-1", "state": "unknown", "code": "control_unavailable"}


@pytest.mark.anyio
async def test_unclaimed_restart_wait_timeout_degrades_instead_of_raising(tmp_path, monkeypatch):
    from core.assistant_runtime import actions
    spawn_calls = []
    _mock_launcher_spawn(monkeypatch, spawn_calls)
    exe = tmp_path / "VibelutionLauncher.exe"
    exe.write_bytes(b"")
    monkeypatch.setattr("core.assistant_runtime.actions._launcher_executable", lambda: exe)
    registry = _armed_registry(tmp_path)
    broker = UnknownBroker()
    bind_actions(registry, asyncio.get_running_loop(), main_control=broker)

    def expire(coroutine, loop):
        class Future:
            def result(self, timeout):
                raise TimeoutError()

            def cancel(self):
                return False
        return Future()

    monkeypatch.setattr(actions.asyncio, "run_coroutine_threadsafe", expire)
    try:
        # Arming hooks have their own tests; arm directly so the expire wrapper
        # (which fails every submitted coroutine) only serves the restart call.
        actions._arm_identity_drift("p:main")
        result = await asyncio.to_thread(execute_action, "project_lifecycle", dict(_RESTART_PARAMS), governed=True)
    finally:
        unbind_actions(registry)
    assert len(spawn_calls) == 1
    assert result["code"] == "launcher_restart_fallback" and result["degraded"] is True
    assert result["nativeState"] == "unknown" and result["nativeCode"] == "timeout"


@pytest.mark.anyio
async def test_timeout_with_missing_executable_raises_the_original_error_plus_hint(tmp_path, monkeypatch):
    from core.assistant_runtime import actions
    spawn_calls = []
    _mock_launcher_spawn(monkeypatch, spawn_calls)
    monkeypatch.setattr("core.assistant_runtime.actions._launcher_executable",
                        lambda: tmp_path / "absent" / "VibelutionLauncher.exe")
    registry = _armed_registry(tmp_path)
    broker = UnknownBroker()
    bind_actions(registry, asyncio.get_running_loop(), main_control=broker)

    def expire(coroutine, loop):
        class Future:
            def result(self, timeout):
                raise TimeoutError()

            def cancel(self):
                return False
        return Future()

    monkeypatch.setattr(actions.asyncio, "run_coroutine_threadsafe", expire)
    try:
        actions._arm_identity_drift("p:main")
        with pytest.raises(ValueError, match="原生请求尚未确认") as excinfo:
            await asyncio.to_thread(execute_action, "project_lifecycle", dict(_RESTART_PARAMS), governed=True)
    finally:
        unbind_actions(registry)
    assert spawn_calls == []
    assert "VibelutionLauncher.exe" in str(excinfo.value)
