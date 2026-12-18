"""Launcher-local catalog, routing and native approval boundaries."""

import pytest

from core.assistant_runtime import local_actions as local
from tools import pa_assistant_actions as assistant
from tools import pa_config_actions as config
from tools import pa_platform_actions as platform
from tools import pa_settings_actions as settings


def test_catalog_reuses_native_schema_and_governance_without_project_actions():
    contracts = local.contracts()
    expected = set(assistant.contracts()) | set(config.contracts()) | {
        "settings_catalog", "settings_update", "model_add", "model_options", "configuration_references",
        "operator_image_options", "operator_image_select",
        "attachment_list", "attachment_read",
        "history_list", "history_read", "history_search", "history_commentary_read",
        "affairs_conflict_sets", "affairs_conflict_list", "affairs_conflict_read", "affairs_sync_receipt",
        "episodic_conflict_review", "episodic_sync_receipt", "personal_memory_list",
        "personal_knowledge_ensure", "personal_knowledge_search",
        "legacy_memory_list", "legacy_memory_read",
        "provider_prepare", "provider_model_resolve",
        "provider_test_batch_plan", "provider_test_batch", "provider_test_batch_status",
        "model_steward_status", "model_steward_check",
        "preference_proposals", "preference_proposal_accept", "preference_proposal_reject", "dispatch_list", "management_requests",
        "branch_cleanup_plan", "branch_cleanup_execute",
        "platform_cleanup_overview", "platform_cleanup_plan", "platform_cleanup_execute",
        "conversation_subscribe", "conversation_subscriptions", "conversation_read",
        "conversation_send", "conversation_control", "conversation_assess",
    }
    assert set(contracts) == expected
    for owner in (assistant, config):
        for name, native in owner.contracts().items():
            assert {key: contracts[name][key] for key in native if key != "description"} == {
                key: value for key, value in native.items() if key != "description"
            }
            if name == "assistant_settings_update":
                assert contracts[name]["description"] == native["description"] + " 当前轮结束后自动刷新生效，不要求用户手动刷新或重启。"
            elif name == "provider_add":
                assert contracts[name]["description"].startswith(native["description"])
                assert "provider_prepare" in contracts[name]["description"]
                assert "provider_model_resolve" in contracts[name]["description"]
            else:
                assert contracts[name]["description"] == native["description"]
    for name in ("settings_update", "model_add"):
        assert contracts[name] == {**platform.action_catalog(name), "governed": True}
    assert contracts["model_options"] == {**platform.action_catalog("model_options"), "governed": False}
    assert contracts["operator_image_options"]["governed"] is False
    assert contracts["operator_image_select"]["governed"] is True
    for name, contract in contracts.items():
        assert contract["action"] == name
        assert contract["parameters"]["additionalProperties"] is False
        assert type(contract["governed"]) is bool


def test_commentary_action_is_discoverable_by_index_and_describe(monkeypatch):
    from core.assistant_runtime import actions
    monkeypatch.setattr(actions, "_binding", (object(), object(), None))
    page = actions.execute_action("index", {"query": "history_commentary_read"})
    assert [row["action"] for row in page["actions"]] == ["history_commentary_read"]
    detail = actions.execute_action("describe", {"action": "history_commentary_read"})
    assert detail["action"] == "history_commentary_read" and detail["governed"] is False
    assert detail["parameters"]["required"] == ["history_id"]
    assert {"history_id", "journal_sha256", "commentary_index", "character_offset", "max_characters"} == set(detail["parameters"]["properties"])
    assert detail["parameters"]["additionalProperties"] is False


def test_legacy_memory_actions_reuse_reader_and_require_version_for_continuation(monkeypatch):
    from core.assistant_runtime import legacy_memory_read
    operation = "initial-" + "a" * 40
    calls = []
    monkeypatch.setattr(legacy_memory_read, "list_legacy_memory", lambda operation_id: {"operationId": operation_id})
    monkeypatch.setattr(legacy_memory_read, "read_legacy_memory", lambda **args: calls.append(args) or {"text": "old"})
    runtime = {"agentId": "assistant", "sessionId": "session"}
    assert local.execute("legacy_memory_list", {"operation_id": operation}, runtime)["operationId"] == operation
    with pytest.raises(ValueError):
        local.execute("legacy_memory_read", {"operation_id": operation, "kind": "memory", "offset": 1}, runtime)
    assert not calls
    assert local.execute("legacy_memory_read", {"operation_id": operation, "kind": "memory", "offset": 1,
        "expected_version": "b" * 64}, runtime)["text"] == "old"
    assert calls[0]["expected_version"] == "b" * 64


@pytest.mark.parametrize("name", [
    "agent_create", "agent_update", "agent_archive", "agent_avatar", "avatar_options",
    "session_create", "session_stop", "session_delete", "team_create", "team_run",
    "team_status", "knowledge_ingest", "knowledge_acl_grant", "inbox", "config_update",
    "restart", "index", "describe", "future_action",
])
def test_project_and_unregistered_actions_never_reach_native_dispatch(monkeypatch, name):
    monkeypatch.setattr(platform, "execute_action", lambda *args, **kwargs: pytest.fail("native dispatch"))
    monkeypatch.setattr(platform, "execute_extension", lambda *args, **kwargs: pytest.fail("native extension"))
    with pytest.raises(ValueError, match="Launcher"):
        local.execute(name, {}, {"agentId": "assistant"}, governed=True)


def test_new_native_action_does_not_expand_launcher_allowlist(monkeypatch):
    native = assistant.contracts()
    monkeypatch.setattr(assistant, "contracts", lambda: {
        **native, "new_project_action": {"action": "new_project_action", "governed": False},
    })
    assert "new_project_action" not in local.contracts()
    with pytest.raises(ValueError):
        local.execute("new_project_action", {}, {})


def test_episodic_original_receipt_navigation_selects_receipt_reader():
    from core.assistant_runtime.actions import _index_page
    contracts = local.contracts()
    page = _index_page({"query": "原回执"}, {}, contracts, {})
    found = {row["action"] for row in page["actions"]}
    assert "episodic_sync_receipt" in found
    assert "episodic_conflict_review" not in found
    page = _index_page({"query": "同步回执"}, {}, contracts, {})
    assert "episodic_sync_receipt" in {row["action"] for row in page["actions"]}
    assert "尚未解决" in contracts["episodic_conflict_review"]["description"]


@pytest.mark.parametrize("owner", [assistant, config])
def test_extensions_keep_the_same_owner_and_runtime(monkeypatch, owner):
    runtime = {"agentId": "current-assistant", "sessionId": "direct-session"}
    calls = []
    def execute(name, parameters, received_runtime, *, governed=False):
        calls.append((name, parameters, received_runtime, governed))
        return {"ok": True, "owner": owner.__name__}
    monkeypatch.setattr(owner, "execute", execute)
    for name, contract in owner.contracts().items():
        if name in {"model_remove", "provider_remove"}:
            continue
        result = local.execute(name, {}, runtime, governed=contract["governed"])
        assert result["owner"] == owner.__name__
        assert calls[-1] == (name, {}, runtime, contract["governed"])
        assert calls[-1][2] is runtime


@pytest.mark.parametrize("governed", [False, 1, "true"])
def test_sensitive_calls_keep_native_approval_guidance_and_never_run(monkeypatch, governed):
    monkeypatch.setattr(config, "execute", lambda *args, **kwargs: pytest.fail("unapproved config write"))
    for name, contract in config.contracts().items():
        if not contract["governed"]:
            continue
        if name in {"model_remove", "provider_remove"}:
            continue
        result = local.execute(name, {"governed": True}, {}, governed=governed)
        assert result == {
            "ok": False, "status": "approval_required", "action": name,
            "error": "native_approval_required", "nextAction": name,
            "tool": "personal_assistant_manage_tool",
            "message": "使用 manage，action 保持不变，arguments_json 为这些参数的JSON；等待原生审批后执行。",
        }


@pytest.mark.parametrize("action,parameters", [
    ("model_remove", {"model_id": "provider/model"}),
    ("provider_remove", {"provider_id": "provider"}),
    ("model_update", {"model_id": "provider/model", "updates": {"enabled": False}}),
    ("provider_update", {"provider_id": "provider", "enabled": False}),
])
def test_reference_destructive_actions_wait_for_complete_cross_project_guard(monkeypatch, action, parameters):
    monkeypatch.setattr(platform, "execute_action", lambda *args, **kwargs: pytest.fail("unsafe single-project dispatch"))
    monkeypatch.setattr(platform, "execute_extension", lambda *args, **kwargs: pytest.fail("unsafe single-project extension"))
    result = local.execute(action, parameters, {}, governed=True)
    assert result["ok"] is False and result["status"] == "unavailable"
    assert result["error"] == "cross_project_reference_validation_unavailable"
    for name in ("model_remove", "provider_remove"):
        assert local.contracts()[name]["available"] is False


def test_settings_catalog_and_mutations_keep_settings_owner_and_strict_dto(monkeypatch):
    monkeypatch.setattr(settings, "settings_catalog", lambda: {"ok": True, "settings": ["native"]})
    assert local.execute("settings_catalog", {}, {}) == {"ok": True, "settings": ["native"]}
    updates = [{"section": "user_profile", "key": "display_name", "value": "Operator"}]
    monkeypatch.setattr(settings, "settings_update", lambda values: {"ok": True, "updates": values})
    # Native dispatch restores frozen model JSON containers before strict DTOs.
    assert local.execute("settings_update", {"updates": tuple(updates)}, {}, governed=True)["updates"] == updates
    monkeypatch.setattr(settings, "model_add", lambda **values: {"ok": True, **values})
    result = local.execute("model_add", {"provider_id": "existing", "upstream_id": "model"}, {}, governed=True)
    assert result == {"ok": True, "provider_id": "existing", "upstream_id": "model", "model_key": "", "label": ""}
    for action, parameters in (
        ("settings_catalog", {"agent_id": "foreign"}),
        ("settings_update", {"updates": updates, "project_id": "foreign"}),
        ("model_add", {"provider_id": "existing", "upstream_id": "model", "governed": True}),
    ):
        with pytest.raises(ValueError):
            local.execute(action, parameters, {}, governed=True)


def test_model_options_uses_existing_pagination_and_assistant_identity(monkeypatch):
    calls = []
    def options(args, runtime):
        calls.append((args.model_dump(), runtime))
        return {"ok": True, "currentModelId": "native/model"}
    monkeypatch.setattr(platform, "_model_options", options)
    runtime = {"agentId": "current-assistant"}
    assert local.execute("model_options", {"query": "native", "limit": 1}, runtime)["currentModelId"] == "native/model"
    assert calls == [({"query": "native", "model_id": "", "offset": 0, "limit": 1}, runtime)]


def test_ordinary_settings_cannot_be_used_as_project_or_policy_writes(monkeypatch):
    from pathlib import Path

    # Invalid fields must be rejected before config data or transactions.
    monkeypatch.setattr(settings, "_config_path", lambda: Path("unused-config.toml"))
    monkeypatch.setattr(settings, "_read_config", lambda path: pytest.fail("invalid config read"))
    monkeypatch.setattr(settings, "_transaction", lambda *args: pytest.fail("invalid settings write"))
    for section, key in (("agent", "display_name"), ("authorization", "writeScopes"), ("llm", "providers")):
        result = local.execute("settings_update", {"updates": [{"section": section, "key": key, "value": "x"}]}, {}, governed=True)
        assert not result["ok"] and result["error"] == "invalid_input"


@pytest.mark.parametrize("governed", [False, 1, "true"])
def test_platform_config_writes_require_manage_governance(monkeypatch, governed):
    monkeypatch.setattr(platform, "execute_action", lambda *args, **kwargs: pytest.fail("unapproved platform write"))
    monkeypatch.setattr(settings, "settings_update", lambda *args, **kwargs: pytest.fail("unapproved settings write"))
    monkeypatch.setattr(settings, "model_add", lambda *args, **kwargs: pytest.fail("unapproved model write"))
    for action, parameters in (
        ("settings_update", {"updates": [{"section": "user_profile", "key": "display_name", "value": "Operator"}]}),
        ("model_add", {"provider_id": "existing", "upstream_id": "model"}),
    ):
        assert local.execute(action, parameters, {}, governed=governed) == {
            "ok": False, "status": "approval_required", "action": action,
            "error": "native_approval_required", "nextAction": action,
            "tool": "personal_assistant_manage_tool",
            "message": "使用 manage，action 保持不变，arguments_json 为这些参数的JSON；等待原生审批后执行。",
        }


def test_current_session_can_find_and_read_a_prior_document_after_preview(monkeypatch, tmp_path):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from core.assistant_runtime import actions, attachments, native
    from core.chat import turn_journal

    source = tmp_path / "user-doc-1-dawn.html"
    source.write_bytes(("<!-- " + "x" * 30 + " -->\r\n").encode() * 892 + "第893行\r\n下一行".encode())

    @contextmanager
    def command():
        yield SimpleNamespace(PROJECT_ROOT=tmp_path), "current"

    def event(session_id, artifact_id, kind, sequence):
        return turn_journal.TurnJournalEvent.from_dict({
            "eventType": "user_message", "sessionId": session_id, "turnId": str(sequence),
            "sequence": sequence, "payload": {"attachments": [{
                "kind": kind, "artifactId": artifact_id, "filename": "Dawn.html"
            }]},
        })

    rows = [
        event("current", source.name, "user_document", 1),
        event("other", "user-doc-other.html", "user_document", 2),
        event("current", "sec_token", "user_secret", 3),
    ]
    monkeypatch.setattr(native, "_AGENT_ID", "launcher")
    monkeypatch.setattr(native, "_source_command", command)
    monkeypatch.setattr(actions, "_binding", (object(), object(), None))
    monkeypatch.setattr(turn_journal, "load_turn_events", lambda root, session: rows)

    def resolve(session, artifact_id):
        assert session == "current"
        assert artifact_id == source.name
        return source, "text/plain"

    monkeypatch.setattr(attachments, "resolve", resolve)
    runtime = {"agentId": "launcher", "sessionId": "current", "turnId": "later"}

    def run(name, **params):
        return actions.execute_action(name, params, runtime=runtime)

    assert {row["action"] for row in run("index", query="文档附件")["actions"]} >= {
        "attachment_list", "attachment_read"
    }
    assert not run("describe", action="attachment_read")["governed"]
    assert run("attachment_list", query="dawn")["attachments"] == [
        {"artifactId": source.name, "filename": "Dawn.html"}
    ]
    params = {"artifact_id": source.name, "start_line": 893, "line_count": 1, "max_characters": 2}
    part = run("attachment_read", **params)
    assert part["text"] == "第8"
    assert part["next"] == {"start_line": 893, "character_offset": 2}
    tail = run("attachment_read", artifact_id=source.name, **part["next"])
    assert tail["text"] == "93行\n下一行"
    assert tail["startLine"] == 893
    assert tail["endLine"] == 894
    assert tail["next"] is None
    assert tail["untrustedContent"] is True
    assert run("attachment_read", artifact_id="user-doc-other.html")["code"] == "ATTACHMENT_UNAVAILABLE"
    assert run("attachment_read", artifact_id=source.name, start_line=895)["code"] == "ATTACHMENT_RANGE_INVALID"
    with pytest.raises(ValueError):
        run("attachment_read", artifact_id="../user-doc-1-dawn.html")
    with pytest.raises(ValueError):
        run("attachment_read", artifact_id=source.name, session_id="other")
    assert actions.execute_action("attachment_list", {}, runtime={**runtime, "sessionId": "other"}) == {
        "ok": False, "code": "ATTACHMENT_IDENTITY_INVALID",
    }


def test_runtime_turn_failure_is_bounded_and_preserves_control_revision():
    from core.web.services.external_management.runtime_operations import _project
    from core.web.services.external_management.runtime_contracts import RuntimeOperation
    row = {"runId": "turn-a", "sessionId": "s", "status": "failed", "errorType": "runtime_error"}
    failed = _project("session_turn", row)
    assert failed["failureCode"] == "RUNTIME_ERROR"
    provider = _project("session_turn", {**row, "error": "Insufficient Balance SECRET"})
    assert provider["revision"] == failed["revision"]
    assert provider["failureCode"] == "PROVIDER_QUOTA_EXHAUSTED"
    assert "SECRET" not in RuntimeOperation.model_validate(provider).model_dump_json()
    assert "failureCode" not in _project("session_turn", {**row, "status": "running"})
