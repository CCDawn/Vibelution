from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from config.models import AppConfig, LLMConfig, LLMProfile, ProviderConfig
from core.chat.conversation_store import ConversationStore
from core.llm.agent_runtime import AgentLlmResolutionError
from core.web.services import agent_directory_service, session_service, team_service
from core.web.services.session import directory_runtime
from core.web.services.team import kaggle_research, system_bootstrap
from core.web.services.team_workflow import research_projects
from core.web.services.team_workflow.kaggle import native_team
from core.web.services.team_workflow.research_runtime.operator_authorization import (
    server_operator_scope,
)
from tests.test_team_service import _use_tmp_project_root


@pytest.fixture
def isolated_store(tmp_path, monkeypatch):
    _use_tmp_project_root(tmp_path, monkeypatch)
    monkeypatch.setattr(research_projects, "_project_root", lambda: tmp_path)
    monkeypatch.setattr(session_service, "get_config", AppConfig)
    monkeypatch.setattr(agent_directory_service, "_configured_model_library_ids", set)


def test_bootstrap_installs_visible_team_with_independent_native_members(
    isolated_store, monkeypatch
):
    monkeypatch.setattr(team_service, "ai_search_system_team_missing", lambda: False)
    monkeypatch.setattr(
        team_service, "challenge_cup_research_team_missing", lambda: False
    )
    monkeypatch.setattr(
        team_service, "knowledge_expansion_team_agents_need_repair", lambda: False
    )
    monkeypatch.setattr(
        team_service, "challenge_cup_research_team_copy_outdated", lambda: False
    )
    monkeypatch.setattr(
        system_bootstrap,
        "_challenge_cup_context_policy_migration_needed",
        lambda: False,
    )
    monkeypatch.setattr(
        team_service,
        "_TEAM_SYSTEM_BOOTSTRAP_STATE",
        dict(team_service._TEAM_SYSTEM_BOOTSTRAP_STATE),
    )

    steps = system_bootstrap._system_team_bootstrap_required_steps()
    assert steps == ["kaggle_research_team"]
    system_bootstrap._run_system_team_bootstrap("kaggle", steps, "deployment_startup")
    assert system_bootstrap._system_team_bootstrap_required_steps() == []
    assert team_service._TEAM_SYSTEM_BOOTSTRAP_STATE["status"] == "ready"

    team = native_team.ensure_team()
    assert team["teamId"] == "kaggle-research"
    assert team["name"] == "Kaggle 科研团队"
    assert team["linkedChatRoomId"]
    assert {row["teamId"] for row in team_service.list_teams_compact()["teams"]} == {
        team["teamId"]
    }
    members = team["members"]
    assert {member["role"] for member in members} == {
        "kaggle_lead",
        "kaggle_method_researcher",
        "kaggle_critic",
        "kaggle_experiment_engineer",
        "kaggle_reviewer",
    }
    agents = [
        agent_directory_service.get_agent(member["agentId"]) for member in members
    ]
    assert all(agent["primaryMode"] == "research" for agent in agents)
    assert len({agent["agentId"] for agent in agents}) == 5
    assert (
        len({agent["workspacePath"] for agent in agents if agent["workspacePath"]}) == 5
    )
    assert (
        len({agent["directSessionId"] for agent in agents if agent["directSessionId"]})
        == 5
    )


def test_team_install_retries_and_preserves_user_edits_and_archive(
    isolated_store, monkeypatch
):
    ensure_session = session_service.ensure_agent_direct_session

    def fail_session(**kwargs):
        raise RuntimeError("first session write failed")

    monkeypatch.setattr(session_service, "ensure_agent_direct_session", fail_session)
    with pytest.raises(RuntimeError, match="first session write failed"):
        native_team.ensure_team()
    partially_installed = [
        agent["agentId"]
        for agent in agent_directory_service.list_agents(detail="summary")
        if agent["createdBy"] == kaggle_research.TEAM_SOURCE
    ]
    assert len(partially_installed) == 1
    monkeypatch.setattr(session_service, "ensure_agent_direct_session", ensure_session)

    team = native_team.ensure_team()
    assert partially_installed[0] in {member["agentId"] for member in team["members"]}
    members = team["members"][:-1]
    team_service.update_team(team["teamId"], name="自定义科研", members=members)
    changed = native_team.ensure_team()
    assert changed["name"] == "自定义科研"
    assert [member["agentId"] for member in changed["members"]] == [
        member["agentId"] for member in members
    ]

    team_service.archive_team(team["teamId"])
    assert native_team.ensure_team()["status"] == "archived"
    assert not kaggle_research.team_missing()
    with (
        server_operator_scope("local", roles=("operator",)),
        pytest.raises(team_service.TeamNotFoundError),
    ):
        native_team.resolve_project(team["teamId"], "santa-2026")


def test_project_resolution_converges_without_changing_active_or_custom_project(
    isolated_store,
):
    team_id = native_team.ensure_team()["teamId"]
    other = research_projects.create_research_project(team_id, {"name": "santa-2026"})[
        "project"
    ]["projectId"]
    research_projects.activate_research_project(team_id, other)
    workers = 8
    ready = Barrier(workers, timeout=15)

    def resolve(index):
        with server_operator_scope("local", roles=("operator",)):
            ready.wait()
            return native_team.resolve_project(
                team_id, " Santa-2026 " if index % 2 else "santa-2026"
            )

    with ThreadPoolExecutor(max_workers=workers) as executor:
        assert set(executor.map(resolve, range(workers))) == {"kaggle-santa-2026"}

    project_id = "kaggle-santa-2026"
    research_projects.update_research_project(
        team_id, project_id, {"name": "自定义比赛项目"}
    )
    with server_operator_scope("local", roles=("operator",)):
        assert native_team.resolve_project(team_id, "santa-2026") == project_id
        second = native_team.resolve_project(team_id, "another-competition")

    data = research_projects.list_research_projects(team_id)
    assert data["activeProjectId"] == other
    assert {item["projectId"] for item in data["projects"]} == {
        project_id,
        second,
        other,
        research_projects.LEGACY_PROJECT_ID,
    }
    assert (
        research_projects.get_research_project(team_id, project_id)["name"]
        == "自定义比赛项目"
    )


def test_project_resolution_requires_operator_and_native_team(isolated_store):
    foreign = team_service.create_team(name="Other team")["teamId"]
    occupied = team_service.create_team(name=native_team.TEAM_ID)["teamId"]
    assert occupied == native_team.TEAM_ID
    assert native_team.ensure_team()["name"] == native_team.TEAM_ID
    with pytest.raises(PermissionError, match="command_forbidden"):
        native_team.resolve_project(native_team.TEAM_ID, "santa-2026")
    with (
        server_operator_scope("local", roles=("viewer",)),
        pytest.raises(PermissionError, match="command_forbidden"),
    ):
        native_team.resolve_project(native_team.TEAM_ID, "santa-2026")
    with server_operator_scope("local", roles=("operator",)):
        for team_id in (foreign, occupied, "../kaggle-research"):
            with pytest.raises(team_service.TeamNotFoundError):
                native_team.resolve_project(team_id, "santa-2026")
        for slug in ("../santa-2026", "santa-2026/data", "santa-2026?data", ""):
            with pytest.raises(ValueError):
                native_team.resolve_project(occupied, slug)
    assert not research_projects.read_research_projects_snapshot(foreign)["projects"]
    assert not research_projects.read_research_projects_snapshot(occupied)["projects"]


def test_installed_lead_binds_its_text_only_compiled_config_without_fallback(
    isolated_store, tmp_path, monkeypatch
):
    from core.web.services.team_workflow.kaggle import native_run

    provider = ProviderConfig(
        provider_id="test",
        kind="openai",
        base_url="http://127.0.0.1:9/v1",
        requires_api_key=False,
        enabled=True,
    )
    primary = LLMProfile(
        profile_id="primary",
        provider_id="test",
        model_ref="test/local-chat",
        model="local-chat",
    )
    config = AppConfig(
        llm=LLMConfig(
            providers={"test": provider},
            profiles={"primary": primary},
            model_library={
                "test/unselected-model": {
                    "provider_id": "test",
                    "model": "unselected-model",
                },
                "test/local-chat": {"provider_id": "test", "model": "local-chat"},
            },
        )
    )
    monkeypatch.setattr(session_service, "get_config", lambda: config)
    monkeypatch.setattr(
        agent_directory_service,
        "_configured_model_library_ids",
        lambda: set(config.llm.model_library),
    )
    store = ConversationStore(tmp_path / "workspace/chat/conversations.sqlite3")
    store.open()
    monkeypatch.setattr(directory_runtime, "get_open_directory_store", lambda: store)
    monkeypatch.setattr(
        directory_runtime, "directory_store_project_root", lambda: tmp_path
    )
    monkeypatch.setattr(directory_runtime, "is_directory_store_open", lambda: True)
    try:
        team = native_team.ensure_team()
        lead_id = next(
            member["agentId"]
            for member in team["members"]
            if member["role"] == "kaggle_lead"
        )
        compiled = store.repository.get_current_agent_config(lead_id)["config"]
        assert compiled["toolPolicy"]["allowedTools"] == []
        assert compiled["toolPolicy"]["networkAccess"] == "none"
        assert not compiled["delegationPolicy"]["allowSubagents"]
        assert compiled["llmBindings"] == {"dialogue": {"modelId": "test/local-chat"}}
        binding = native_run.bind(team["teamId"], lead_id)
        assert binding["agentId"] == lead_id
        assert binding["modelId"] == "test/local-chat"
        assert binding["providerId"] == "test"

        config.llm.get_profile("primary").fallback = "test/unselected-model"
        with pytest.raises(
            native_run.NativeDecisionError, match="native_model_fallback_enabled"
        ):
            native_run.bind(team["teamId"], lead_id)

        config.llm.get_profile("primary").model_ref = "missing-model"
        assert kaggle_research._configured_dialogue_bindings() == {}
        config.llm.model_library.pop("test/local-chat")
        with pytest.raises(AgentLlmResolutionError, match="model not found"):
            native_run.bind(team["teamId"], lead_id)
    finally:
        store.close()
