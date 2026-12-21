import json

import pytest

from core.web.services import (
    agent_directory_service,
    agent_role_tool_profile_service,
    chat_room_service,
    team_knowledge_service,
    team_service,
)
from tools import team_knowledge_tools
from tools.Key_Tools import create_llm_facing_tools


@pytest.fixture(autouse=True)
def _isolate_data_home(tmp_path, monkeypatch):
    monkeypatch.setenv("VIBELUTION_DATA_HOME", str(tmp_path))


def _seed_team_knowledge(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(chat_room_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_knowledge_service, "PROJECT_ROOT", tmp_path)
    lead = agent_directory_service.create_agent_instance(display_name="Knowledge Lead")
    member = agent_directory_service.create_agent_instance(display_name="Knowledge Member")
    team = team_service.create_team(
        name="Tool Knowledge Team",
        members=[
            {"agentId": lead["agentId"], "role": "lead"},
            {"agentId": member["agentId"], "role": "member"},
        ],
    )
    base = team_knowledge_service.create_knowledge_base(team["teamId"], name="Tool KB", actor_agent_id=lead["agentId"])
    base_ref = base.get("scopedKnowledgeBaseId") or base["knowledgeBaseId"]
    agent_directory_service.update_agent_instance(
        member["agentId"],
        tool_policy={
            "allowedTools": [
                "unified_memory_search_tool",
                "knowledge_proposal_tool",
                "knowledge_ingestion_tool",
                "knowledge_governance_tasks_tool",
                "knowledge_operations_health_tool",
                "knowledge_governance_plan_tool",
                "knowledge_steward_recommendations_tool",
                "knowledge_steward_workbench_tool",
            ]
        },
        memory_policy={
            "readKnowledgeBaseIds": [base_ref],
            "proposeKnowledgeBaseIds": [base_ref],
            "rateKnowledgeBaseIds": [base_ref],
        },
    )
    return {"lead": lead, "member": member, "team": team, "base": base}


def _promote_central_source(env: dict, *, source_type: str = "manual_user_entry", title: str = "Tool source", source_ref: dict | None = None) -> dict:
    inbox_source = team_knowledge_service.collect_source_to_inbox(
        "team",
        env["team"]["teamId"],
        source_type=source_type,
        source_ref=source_ref or {"note": title},
        original_content="Tool test source content.",
        original_filename="tool-source.txt",
        title=title,
        actor_agent_id=env["member"]["agentId"],
    )
    reviewed = team_knowledge_service.review_owner_inbox_source(
        "team",
        env["team"]["teamId"],
        inbox_source["inboxSourceId"],
        decision="accepted",
        reviewed_by_agent_id=env["lead"]["agentId"],
    )
    return reviewed["centralSource"]


def _source_artifact(env: dict, *, title: str = "Tool source", knowledge_base_id: str = "") -> dict:
    central_source = _promote_central_source(env, title=title)
    return team_knowledge_service.create_source_artifact_from_central_source(
        knowledge_base_id or _kb_ref(env),
        central_source["centralSourceId"],
        actor_agent_id=env["member"]["agentId"],
        title=title,
    )


def _source_ids(env: dict, *, title: str = "Tool source", knowledge_base_id: str = "") -> list[str]:
    source = _source_artifact(env, title=title, knowledge_base_id=knowledge_base_id)
    return [source["sourceArtifactId"]]


def _kb_ref(env: dict) -> str:
    return str(env["base"].get("scopedKnowledgeBaseId") or env["base"]["knowledgeBaseId"])


def _create_approved_owner_knowledge_item(
    *,
    owner_type: str,
    owner_id: str,
    knowledge_base_id: str,
    actor_agent_id: str,
    reviewer_agent_id: str,
    title: str,
    content: str,
) -> dict:
    source_type = "agent_authored" if owner_type == "agent" else "manual_user_entry"
    inbox_source = team_knowledge_service.collect_source_to_inbox(
        owner_type,
        owner_id,
        source_type=source_type,
        source_ref={"note": title},
        original_content=content,
        original_filename=f"{title}.txt",
        title=title,
        actor_agent_id=actor_agent_id,
    )
    reviewed_source = team_knowledge_service.review_owner_inbox_source(
        owner_type,
        owner_id,
        inbox_source["inboxSourceId"],
        decision="accepted",
        reviewed_by_agent_id=reviewer_agent_id,
    )
    artifact = team_knowledge_service.create_source_artifact_from_central_source(
        knowledge_base_id,
        reviewed_source["centralSource"]["centralSourceId"],
        actor_agent_id=actor_agent_id,
        title=title,
    )
    proposal = team_knowledge_service.create_refinement_proposal(
        knowledge_base_id,
        source_artifact_ids=[artifact["sourceArtifactId"]],
        proposed_by_agent_id=actor_agent_id,
        title=title,
        content=content,
    )
    return team_knowledge_service.review_refinement_proposal(
        knowledge_base_id,
        proposal["proposalId"],
        status="approved",
        reviewed_by_agent_id=reviewer_agent_id,
    )["item"]


_LLM_FACING_KNOWLEDGE_TOOL_NAMES = {
    "knowledge_ingestion_tool",
    "unified_memory_search_tool",
    "read_knowledge_item_tool",
    "knowledge_proposal_tool",
    "knowledge_proposal_review_tool",
    "knowledge_rating_suggestion_tool",
    "knowledge_operations_health_tool",
    "knowledge_governance_plan_tool",
    "knowledge_steward_recommendations_tool",
    "knowledge_steward_workbench_tool",
}
_LLM_FACING_PRIVATE_MEMORY_TOOL_NAMES = {
    "search_agent_private_memory_tool",
    "write_agent_private_knowledge_tool",
}
_LLM_FACING_ATTACHMENT_STAGE_TOOL_NAMES = {"knowledge_stage_session_attachment_tool"}
_LLM_FACING_COMMUNICATION_TOOL_NAMES = {
    "agent_message_tool",
}
_LLM_FACING_TOOL_NAMES = _LLM_FACING_KNOWLEDGE_TOOL_NAMES | _LLM_FACING_COMMUNICATION_TOOL_NAMES
_LLM_FACING_TOOL_NAMES |= _LLM_FACING_PRIVATE_MEMORY_TOOL_NAMES
_LLM_FACING_TOOL_NAMES |= _LLM_FACING_ATTACHMENT_STAGE_TOOL_NAMES


def _llm_facing_knowledge_tools():
    return [
        tool
        for tool in create_llm_facing_tools()
        if tool.name in _LLM_FACING_TOOL_NAMES
    ]


def test_default_session_exposes_personal_write_but_not_team_ingestion_or_governance_tools(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.create_agent_instance(display_name="Default Agent")
    tools = _llm_facing_knowledge_tools()

    with agent_directory_service.active_agent_runtime(agent["agentId"], session_id="session-tools"):
        visible = agent_directory_service.filter_llm_tools_for_current_agent(tools)

    assert {tool.name for tool in tools} == _LLM_FACING_TOOL_NAMES
    visible_names = {tool.name for tool in visible}
    assert visible_names == (
        _LLM_FACING_COMMUNICATION_TOOL_NAMES
        | _LLM_FACING_PRIVATE_MEMORY_TOOL_NAMES
        | _LLM_FACING_ATTACHMENT_STAGE_TOOL_NAMES
        | {"unified_memory_search_tool", "read_knowledge_item_tool"}
    )
    assert "write_agent_private_knowledge_tool" in visible_names
    assert "knowledge_ingestion_tool" not in visible_names


def test_private_write_and_team_ingestion_tool_contracts_are_split():
    import inspect

    write_parameters = inspect.signature(team_knowledge_tools.write_agent_private_knowledge_tool).parameters
    assert list(write_parameters) == ["title", "content", "knowledge_base_id", "tags"]
    assert write_parameters["title"].default is inspect.Parameter.empty
    assert write_parameters["content"].default is inspect.Parameter.empty
    assert write_parameters["knowledge_base_id"].default == ""
    assert write_parameters["tags"].default == ""
    assert not {"agent_id", "owner_type", "owner_id", "session_id", "personal"} & set(write_parameters)

    ingest_parameters = inspect.signature(team_knowledge_tools.knowledge_ingestion_tool).parameters
    assert "personal" not in ingest_parameters

    tools_by_name = {tool.name: tool for tool in create_llm_facing_tools()}
    write_schema = tools_by_name["write_agent_private_knowledge_tool"].args_schema.model_json_schema()
    ingest_schema = tools_by_name["knowledge_ingestion_tool"].args_schema.model_json_schema()
    assert set(write_schema["properties"]) == {"title", "content", "knowledge_base_id", "tags"}
    assert set(write_schema.get("required") or ()) == {"title", "content"}
    assert "personal" not in ingest_schema["properties"]


def test_search_agent_private_memory_tool_reads_only_current_agents_private_knowledge(tmp_path, monkeypatch):
    from core.web.services import user_content_markdown_service

    env = _seed_team_knowledge(tmp_path, monkeypatch)
    owner_id = env["member"]["agentId"]
    other = agent_directory_service.create_agent_instance(display_name="Private Memory Other Agent")
    own_base = team_knowledge_service.create_agent_knowledge_base(
        owner_id,
        name="Current Agent Private Knowledge",
        actor_agent_id=owner_id,
    )
    other_base = team_knowledge_service.create_agent_knowledge_base(
        other["agentId"],
        name="Other Agent Private Knowledge",
        actor_agent_id=other["agentId"],
    )
    query_text = "cobalt archive private retrieval"
    own_item = _create_approved_owner_knowledge_item(
        owner_type="agent",
        owner_id=owner_id,
        knowledge_base_id=own_base["knowledgeBaseId"],
        actor_agent_id=owner_id,
        reviewer_agent_id=owner_id,
        title="Current Agent Private Note",
        content=f"{query_text}: this belongs to the current Agent.",
    )
    other_item = _create_approved_owner_knowledge_item(
        owner_type="agent",
        owner_id=other["agentId"],
        knowledge_base_id=other_base["knowledgeBaseId"],
        actor_agent_id=other["agentId"],
        reviewer_agent_id=other["agentId"],
        title="Other Agent Private Note",
        content=f"{query_text}: this belongs to another Agent.",
    )
    team_item = _create_approved_owner_knowledge_item(
        owner_type="team",
        owner_id=env["team"]["teamId"],
        knowledge_base_id=_kb_ref(env),
        actor_agent_id=owner_id,
        reviewer_agent_id=env["lead"]["agentId"],
        title="Team Shared Note",
        content=f"{query_text}: this belongs to the Team.",
    )
    episode = agent_directory_service.append_episodic_event(
        owner_id,
        kind="note",
        text=f"{query_text}: this is a private episodic note.",
    )

    monkeypatch.setattr(user_content_markdown_service, "PROJECT_ROOT", tmp_path / "project")
    user_source = tmp_path / "user-source"
    user_source.mkdir()
    (user_source / "user-note.md").write_text(f"# User note\n{query_text}: user content.", encoding="utf-8")
    user_space = user_content_markdown_service.import_markdown_space(str(user_source), space_name="Private Search User Notes")
    agent_directory_service.update_agent_instance(
        owner_id,
        memory_policy={
            "readKnowledgeBaseIds": [_kb_ref(env)],
            "readUserContentSpaceIds": [user_space["space"]["spaceId"]],
        },
    )

    with agent_directory_service.active_agent_runtime(owner_id, session_id="session-private-search"):
        payload = json.loads(
            team_knowledge_tools.search_agent_private_memory_tool(
                query=query_text,
                query_mode="hybrid",
                limit=10,
            )
        )

    result_ids = {item.get("knowledgeItemId") for item in payload["results"]}
    assert payload["ok"] is True
    assert payload["summary"]["userContentResultCount"] == 0
    assert result_ids == {own_item["knowledgeItemId"]}
    assert other_item["knowledgeItemId"] not in result_ids
    assert team_item["knowledgeItemId"] not in result_ids
    assert payload["summary"]["episodicResultCount"] == 0
    assert episode["episodeId"] not in json.dumps(payload, ensure_ascii=False)
    assert all(item.get("ownerType") == "agent" and item.get("ownerId") == owner_id for item in payload["results"])


def test_search_agent_private_memory_tool_descriptions_define_auto_explicit_modes_and_scope():
    from core.web.services.tool_registry_service import MAX_DESCRIPTION_CHARS

    tool = next(
        item for item in create_llm_facing_tools()
        if getattr(item, "name", "") == "search_agent_private_memory_tool"
    )
    descriptions = (
        str(tool.description or ""),
        str(team_knowledge_tools.search_agent_private_memory_tool.__doc__ or ""),
    )
    assert len(descriptions[0]) <= MAX_DESCRIPTION_CHARS
    for description in descriptions:
        for expected in (
            "正式私有知识",
            "情景记忆",
            "既有策略限制",
            "默认 query_mode=auto",
            "非空查询同时检索本人正式私有知识库和情景记忆",
            "空查询仅检索本人正式私有知识库",
            "显式指定其他 query_mode",
            "只查本人正式私有知识库",
            "不混入情景记忆",
            "个人记录",
            "不代表正式引用",
            "当前有效",
            "未被替代",
            "未失效",
            "通用情景记忆",
            "金融验证类记录除外",
            "Team 知识库",
            "其他 Agent",
            "用户内容",
        ):
            assert expected in description


def test_write_agent_private_knowledge_tool_descriptions_cover_proactive_save_and_constraints():
    from core.web.services.tool_registry_service import MAX_DESCRIPTION_CHARS

    tool = next(
        item for item in create_llm_facing_tools()
        if getattr(item, "name", "") == "write_agent_private_knowledge_tool"
    )
    descriptions = (
        str(tool.description or ""),
        str(team_knowledge_tools.write_agent_private_knowledge_tool.__doc__ or ""),
    )
    assert len(descriptions[0]) <= MAX_DESCRIPTION_CHARS
    for description in descriptions:
        assert "主动调用保存" in description and "跨会话复用" in description
        assert "临时信息" in description and "敏感信息" in description
        assert "不能代写他人或团队知识库" in description
        assert "重复内容" in description and "回执不回显正文" in description


def test_search_agent_private_memory_tool_empty_message_mentions_personal_records(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_knowledge_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.create_agent_instance(display_name="Empty Private Memory")

    with agent_directory_service.active_agent_runtime(agent["agentId"], session_id="session-private-empty"):
        payload = json.loads(
            team_knowledge_tools.search_agent_private_memory_tool(query="missing-private-memory")
        )

    assert payload["ok"] is True
    assert payload["status"] == "empty"
    assert payload["results"] == []
    assert payload["citations"] == []
    assert "情景记忆" in payload["message"]
    assert "个人记录" in payload["message"]
    assert "正式引用" in payload["message"]
    assert "未匹配到有效的个人情景记忆" in payload["message"]


@pytest.mark.parametrize(
    ("query", "query_mode"),
    [
        ("episodic-only", "literal"),
        ("episodic-only", "exact"),
        ("episodic-only", "semantic"),
        ("episodic-only", "hybrid"),
        ("episodic-only", "bm25"),
        ("episodic-only", "metadata"),
        ("episodic-only", "regex"),
        ("episodic-only", "rg"),
        ("episodic-only", "grep"),
        ("episodic-only", "rag"),
        ("", "auto"),
    ],
)
def test_search_agent_private_memory_tool_skips_episodes_unless_auto_query_nonempty(
    tmp_path,
    monkeypatch,
    query,
    query_mode,
):
    from core.web.services.agent_directory import episodic_memory

    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_knowledge_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.create_agent_instance(display_name="No Episodic Fallback")

    def fail_list(*args, **kwargs):
        raise AssertionError("episodic memory must not be read for this query")

    monkeypatch.setattr(episodic_memory, "list_episodic_events", fail_list)
    with agent_directory_service.active_agent_runtime(agent["agentId"], session_id=f"session-no-episode-{query_mode}"):
        payload = json.loads(
            team_knowledge_tools.search_agent_private_memory_tool(query=query, query_mode=query_mode)
        )

    assert payload["ok"] is True
    assert payload["status"] == "empty"
    assert payload["results"] == []
    assert payload["citations"] == []
    assert "没有可检索的私有正式知识库" in payload["message"]
    assert "未检索情景记忆" in payload["message"]
    assert "未匹配到" not in payload["message"]


@pytest.mark.parametrize("query_mode", ["regex", "rg", "grep"])
def test_search_agent_private_memory_tool_pattern_modes_do_not_mix_episodic_matches(
    tmp_path,
    monkeypatch,
    query_mode,
):
    from core.web.services.agent_directory import episodic_memory

    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_knowledge_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.create_agent_instance(display_name=f"Pattern Mode {query_mode}")
    owner_id = agent["agentId"]
    own_base = team_knowledge_service.create_agent_knowledge_base(
        owner_id,
        name="Pattern Mode Private Knowledge",
        actor_agent_id=owner_id,
    )
    query = r"cobalt\s+formal\s+socket"
    item = _create_approved_owner_knowledge_item(
        owner_type="agent",
        owner_id=owner_id,
        knowledge_base_id=own_base["knowledgeBaseId"],
        actor_agent_id=owner_id,
        reviewer_agent_id=owner_id,
        title="Pattern Mode Formal Note",
        content="cobalt formal socket: formal knowledge match only.",
    )
    episode = agent_directory_service.append_episodic_event(
        owner_id,
        kind="note",
        text="socket archived cobalt formal episodic mode canary",
    )

    def fail_list(*args, **kwargs):
        raise AssertionError("explicit pattern modes must not read episodic memory")

    monkeypatch.setattr(episodic_memory, "list_episodic_events", fail_list)
    with agent_directory_service.active_agent_runtime(owner_id, session_id=f"session-pattern-{query_mode}"):
        payload = json.loads(
            team_knowledge_tools.search_agent_private_memory_tool(
                query=query,
                query_mode=query_mode,
                limit=5,
            )
        )

    assert payload["ok"] is True
    assert payload["request"]["queryMode"] == query_mode
    assert payload["request"]["effectiveQueryMode"] == query_mode
    assert payload["request"]["backend"] == "local_regex"
    assert payload["summary"]["formalResultCount"] == 1
    assert payload["summary"]["episodicResultCount"] == 0
    assert [row.get("knowledgeItemId") for row in payload["results"]] == [item["knowledgeItemId"]]
    assert all(row.get("kind") != "episodic_memory" for row in payload["results"])
    assert episode["episodeId"] not in json.dumps(payload, ensure_ascii=False)


def _seed_private_memory_mix(
    tmp_path,
    monkeypatch,
    *,
    formal_count=3,
    episode_count=2,
    query="cobalt relay quota",
):
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_knowledge_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.create_agent_instance(display_name="Mixed Private Memory")
    owner_id = agent["agentId"]
    base = team_knowledge_service.create_agent_knowledge_base(
        owner_id,
        name="Mixed Private Knowledge",
        actor_agent_id=owner_id,
    )
    formal_items = [
        _create_approved_owner_knowledge_item(
            owner_type="agent",
            owner_id=owner_id,
            knowledge_base_id=base["knowledgeBaseId"],
            actor_agent_id=owner_id,
            reviewer_agent_id=owner_id,
            title=f"Formal quota note {index}",
            content=f"{query}: formal quota result {index}.",
        )
        for index in range(formal_count)
    ]
    episodes = [
        agent_directory_service.append_episodic_event(
            owner_id,
            kind="note",
            text=f"{query}: episodic note {index}.",
        )
        for index in range(episode_count)
    ]
    return {
        "agentId": owner_id,
        "base": base,
        "formalItems": formal_items,
        "episodes": episodes,
        "query": query,
    }


def test_search_agent_private_memory_tool_auto_mix_trims_full_formal_results_and_citations(tmp_path, monkeypatch):
    from core.web.services import unified_knowledge_search_service

    env = _seed_private_memory_mix(tmp_path, monkeypatch, formal_count=3, episode_count=2)
    owner_id = env["agentId"]
    query = env["query"]
    formal_calls = []
    original_search = unified_knowledge_search_service.search_unified_memory

    def tracked_search(**kwargs):
        result = original_search(**kwargs)
        formal_calls.append({
            "limit": kwargs.get("limit"),
            "resultCount": len(result.get("results") or []),
            "citationCount": len(result.get("citations") or []),
        })
        return result

    monkeypatch.setattr(unified_knowledge_search_service, "search_unified_memory", tracked_search)
    with agent_directory_service.active_agent_runtime(owner_id, session_id="session-auto-mix-full"):
        payload = json.loads(
            team_knowledge_tools.search_agent_private_memory_tool(query=query, limit=3)
        )

    seeded_formal_ids = {item["knowledgeItemId"] for item in env["formalItems"]}
    seeded_episode_ids = {item["episodeId"] for item in env["episodes"]}
    results = payload["results"]
    formal_results = results[:2]
    episodic_results = results[2:]
    kept_formal_ids = [item["knowledgeItemId"] for item in formal_results]
    citation_ids = [item.get("knowledgeItemId") for item in payload["citations"]]
    omitted_formal_ids = seeded_formal_ids - set(kept_formal_ids)

    assert formal_calls == [{"limit": 3, "resultCount": 3, "citationCount": 3}]
    assert payload["ok"] is True
    assert payload["request"]["queryMode"] == "auto"
    assert payload["request"]["limit"] == 3
    assert [item.get("resultType") or item.get("kind") for item in results] == [
        "knowledge_item",
        "knowledge_item",
        "episodic_memory",
    ]
    assert len(formal_results) == 2
    assert len(set(kept_formal_ids)) == 2
    assert set(kept_formal_ids) <= seeded_formal_ids
    assert len(omitted_formal_ids) == 1
    assert len(episodic_results) == 1
    assert episodic_results[0]["resultId"] in seeded_episode_ids
    assert episodic_results[0]["source"] == "personal"
    assert episodic_results[0]["untrusted"] is True
    summary = payload["summary"]
    assert summary["resultCount"] == len(results) == 3
    assert summary["formalResultCount"] == len(formal_results) == 2
    assert summary["episodicResultCount"] == len(episodic_results) == 1
    assert summary["omittedEpisodicResultCount"] == len(env["episodes"]) - len(episodic_results) == 1
    assert summary["citationCount"] == len(payload["citations"]) == 2
    assert summary["userContentResultCount"] == 0
    assert citation_ids == kept_formal_ids
    assert omitted_formal_ids.isdisjoint(citation_ids)


def test_search_agent_private_memory_tool_limit_one_prefers_formal_and_reports_omitted_episodes(tmp_path, monkeypatch):
    env = _seed_private_memory_mix(tmp_path, monkeypatch, formal_count=2, episode_count=2)
    seeded_formal_ids = {item["knowledgeItemId"] for item in env["formalItems"]}

    with agent_directory_service.active_agent_runtime(env["agentId"], session_id="session-auto-mix-one"):
        payload = json.loads(
            team_knowledge_tools.search_agent_private_memory_tool(query=env["query"], limit=1)
        )

    assert payload["ok"] is True
    assert payload["request"]["queryMode"] == "auto"
    assert payload["request"]["limit"] == 1
    assert len(payload["results"]) == 1
    result = payload["results"][0]
    assert result["resultType"] == "knowledge_item"
    assert result["knowledgeItemId"] in seeded_formal_ids
    assert [item.get("knowledgeItemId") for item in payload["citations"]] == [result["knowledgeItemId"]]
    assert payload["summary"]["resultCount"] == 1
    assert payload["summary"]["formalResultCount"] == 1
    assert payload["summary"]["episodicResultCount"] == 0
    assert payload["summary"]["omittedEpisodicResultCount"] == len(env["episodes"]) == 2
    assert payload["summary"]["citationCount"] == 1


def test_search_agent_private_memory_tool_blocks_when_memory_disabled_during_formal_query(tmp_path, monkeypatch):
    from core.web.services import unified_knowledge_search_service
    from core.web.services.agent_directory import episodic_memory

    env = _seed_private_memory_mix(tmp_path, monkeypatch, formal_count=1, episode_count=1)
    owner_id = env["agentId"]
    original_search = unified_knowledge_search_service.search_unified_memory
    completed_formal_queries = []
    episode_reads = []

    def slow_search(**kwargs):
        result = original_search(**kwargs)
        completed_formal_queries.append(len(result.get("results") or []))
        agent_directory_service.update_agent_instance(owner_id, memory_policy={"enabled": False})
        return result

    def fail_episode_read(*args, **kwargs):
        episode_reads.append(True)
        raise AssertionError("episodic memory must not be read after the switch is disabled")

    monkeypatch.setattr(unified_knowledge_search_service, "search_unified_memory", slow_search)
    monkeypatch.setattr(episodic_memory, "list_episodic_events", fail_episode_read)
    with agent_directory_service.active_agent_runtime(owner_id, session_id="session-disabled-during-query"):
        payload = json.loads(
            team_knowledge_tools.search_agent_private_memory_tool(query=env["query"], limit=5)
        )

    serialized = json.dumps(payload, ensure_ascii=False)
    assert completed_formal_queries == [1]
    assert episode_reads == []
    assert agent_directory_service.resolve_memory_policy_for_agent(owner_id)["enabled"] is False
    assert payload["ok"] is False
    assert payload["status"] == "blocked"
    assert payload["error"] == "personal_memory_disabled"
    for hidden in (
        *[item["knowledgeItemId"] for item in env["formalItems"]],
        *[item["episodeId"] for item in env["episodes"]],
    ):
        assert hidden not in serialized


def test_search_agent_private_memory_tool_blocks_when_memory_disabled_during_episodic_read(tmp_path, monkeypatch):
    from core.web.services.agent_directory import episodic_memory

    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(team_knowledge_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.create_agent_instance(display_name="Disabled During Episode Read")
    owner_id = agent["agentId"]
    query = "cobalt relay quota"
    episode = agent_directory_service.append_episodic_event(
        owner_id,
        kind="note",
        text=f"{query}: episodic note before disable.",
    )
    original_list = episodic_memory.list_episodic_events
    observed_read_ids = []

    def slow_list(*args, **kwargs):
        events = original_list(*args, **kwargs)
        observed_read_ids.extend(str(item.get("episodeId") or "") for item in events)
        agent_directory_service.update_agent_instance(owner_id, memory_policy={"enabled": False})
        return events

    monkeypatch.setattr(episodic_memory, "list_episodic_events", slow_list)
    with agent_directory_service.active_agent_runtime(owner_id, session_id="session-disabled-during-episode"):
        payload = json.loads(team_knowledge_tools.search_agent_private_memory_tool(query=query))

    serialized = json.dumps(payload, ensure_ascii=False)
    assert observed_read_ids == [episode["episodeId"]]
    assert payload["ok"] is False
    assert payload["status"] == "blocked"
    assert payload["error"] == "personal_memory_disabled"
    assert episode["episodeId"] not in serialized
    assert episode["text"] not in serialized


def test_search_agent_private_memory_tool_hides_internal_errors(monkeypatch):
    monkeypatch.setattr(team_knowledge_tools, "_current_runtime", lambda: {"agentId": "agent-private"})
    monkeypatch.setattr(team_knowledge_tools, "_record_event", lambda *args, **kwargs: None)

    def fail_list(*args, **kwargs):
        raise FileNotFoundError("C:/private/runtime/knowledge.json")

    monkeypatch.setattr(team_knowledge_service, "list_agent_knowledge_bases", fail_list)
    payload = json.loads(team_knowledge_tools.search_agent_private_memory_tool(query="fact"))

    assert payload["ok"] is False
    assert payload["error"] == "private_memory_search_failed"
    assert "C:/private/runtime" not in json.dumps(payload)


def test_session_attachment_stage_tool_binds_agent_and_session_from_runtime(monkeypatch):
    from core.web.services import runtime_scene_service

    calls = []
    events = []
    monkeypatch.setattr(runtime_scene_service, "record_runtime_scene_event", lambda *args, **kwargs: events.append(kwargs))

    def collect(owner_type, owner_id, **kwargs):
        calls.append({"ownerType": owner_type, "ownerId": owner_id, **kwargs})
        return {
            "inboxSourceId": "inbox-staged",
            "sourceType": "manual_user_entry",
            "status": "pending",
            "originalPath": "private/hidden-document.txt",
            "localCopies": ["private/hidden-document.txt"],
            "sourceRef": {"localCopies": ["private/hidden-document.txt"]},
        }

    monkeypatch.setattr(
        team_knowledge_tools,
        "_current_runtime",
        lambda: {"agentId": "agent-current", "sessionId": "session-current"},
    )
    monkeypatch.setattr(team_knowledge_service, "collect_session_attachment_to_inbox", collect)

    private_result = json.loads(
        team_knowledge_tools.knowledge_stage_session_attachment_tool(attachment_id="attachment-1")
    )
    team_result = json.loads(
        team_knowledge_tools.knowledge_stage_session_attachment_tool(
            attachment_id="attachment-2",
            team_id="team-authorized-by-service",
            title="Team source",
            summary="A staged team source.",
        )
    )
    titled_result = json.loads(
        team_knowledge_tools.knowledge_stage_session_attachment_tool(
            attachment_id="attachment-1", title="Updated source title"
        )
    )

    assert private_result["ok"] is True
    assert private_result["ownerType"] == "agent"
    assert private_result["ownerId"] == "agent-current"
    assert private_result["reviewStatus"] == "pending"
    assert "source" not in private_result
    assert "private/hidden-document.txt" not in json.dumps(private_result)
    assert "sessionId" not in private_result
    assert events and all("sessionId" not in event["fields"] for event in events)
    assert team_result["ok"] is True
    assert team_result["ownerType"] == "team"
    assert team_result["ownerId"] == "team-authorized-by-service"
    stage_keys = [call.pop("idempotency_key") for call in calls]
    assert all(key.startswith("agent-stage-") and len(key) == 76 for key in stage_keys)
    assert stage_keys[0] != stage_keys[1]
    assert stage_keys[0] != stage_keys[2]
    assert all("idempotency_key" not in json.dumps(result) for result in (private_result, team_result))
    assert calls == [
        {
            "ownerType": "agent",
            "ownerId": "agent-current",
            "session_id": "session-current",
            "attachment_id": "attachment-1",
            "actor_agent_id": "agent-current",
            "title": "",
            "summary": "",
        },
        {
            "ownerType": "team",
            "ownerId": "team-authorized-by-service",
            "session_id": "session-current",
            "attachment_id": "attachment-2",
            "actor_agent_id": "agent-current",
            "title": "Team source",
            "summary": "A staged team source.",
        },
        {
            "ownerType": "agent",
            "ownerId": "agent-current",
            "session_id": "session-current",
            "attachment_id": "attachment-1",
            "actor_agent_id": "agent-current",
            "title": "Updated source title",
            "summary": "",
        },
    ]
    assert titled_result["reviewStatus"] == "pending"

    import inspect

    parameters = inspect.signature(team_knowledge_tools.knowledge_stage_session_attachment_tool).parameters
    assert not {"owner_type", "owner_id", "agent_id", "session_id", "actor_agent_id", "path"} & set(parameters)


def test_session_attachment_stage_tool_requires_bound_runtime_session(monkeypatch):
    calls = []
    monkeypatch.setattr(team_knowledge_tools, "_current_runtime", lambda: {"agentId": "agent-current"})
    monkeypatch.setattr(
        team_knowledge_service,
        "collect_session_attachment_to_inbox",
        lambda *args, **kwargs: calls.append((args, kwargs)),
    )

    payload = json.loads(team_knowledge_tools.knowledge_stage_session_attachment_tool(attachment_id="attachment-1"))

    assert payload["ok"] is False
    assert payload["error"] == "agent_session_identity_required"
    assert calls == []


def test_session_attachment_stage_tool_redacts_sensitive_error_details(monkeypatch):
    from core.web.services import runtime_scene_service

    events = []
    monkeypatch.setattr(runtime_scene_service, "record_runtime_scene_event", lambda *args, **kwargs: events.append(kwargs))
    monkeypatch.setattr(
        team_knowledge_tools,
        "_current_runtime",
        lambda: {"agentId": "agent-current", "sessionId": "session-secret"},
    )

    def fail(*args, **kwargs):
        raise ValueError("private/path/session-secret")

    monkeypatch.setattr(team_knowledge_service, "collect_session_attachment_to_inbox", fail)
    payload = json.loads(team_knowledge_tools.knowledge_stage_session_attachment_tool(attachment_id="attachment-1"))
    assert payload["ok"] is False
    assert "private/path" not in json.dumps(payload)
    assert "session-secret" not in json.dumps(payload)
    assert events and all("sessionId" not in event["fields"] for event in events)


def test_disabled_private_memory_blocks_default_search_and_private_attachment_stage(monkeypatch):
    monkeypatch.setattr(
        team_knowledge_tools,
        "_current_runtime",
        lambda: {
            "agentId": "agent-current",
            "sessionId": "session-current",
            "memoryPolicy": {"enabled": False},
        },
    )
    search = json.loads(team_knowledge_tools.search_agent_private_memory_tool(query="private fact"))
    stage = json.loads(
        team_knowledge_tools.knowledge_stage_session_attachment_tool(attachment_id="attachment-1")
    )
    assert search["ok"] is False and search["error"] == "personal_memory_disabled"
    assert stage["ok"] is False and stage["error"] == "personal_memory_disabled"


def test_proposal_review_tool_uses_runtime_reviewer_and_returns_bounded_result(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    base_ref = _kb_ref(env)
    proposal = team_knowledge_service.create_refinement_proposal(
        base_ref,
        source_artifact_ids=_source_ids(env),
        proposed_by_agent_id=env["member"]["agentId"],
        title="Reviewed fact",
        content="A reviewed fact.",
    )
    reviewer_id = env["lead"]["agentId"]
    monkeypatch.setattr(
        team_knowledge_tools,
        "_current_runtime",
        lambda: {
            "agentId": reviewer_id,
            "memoryPolicy": {"reviewKnowledgeBaseIds": [base_ref]},
        },
    )

    payload = json.loads(
        team_knowledge_tools.knowledge_proposal_review_tool(
            base_ref, proposal["proposalId"], "applied"
        )
    )

    assert payload["ok"] is True
    assert payload["status"] == "applied"
    assert payload["knowledgeItemId"]
    assert "proposal" not in payload and "item" not in payload
    reviewed = team_knowledge_service.list_knowledge_items(base_ref, agent_id=reviewer_id)
    assert any(item["knowledgeItemId"] == payload["knowledgeItemId"] for item in reviewed["items"])

    import inspect

    parameters = inspect.signature(team_knowledge_tools.knowledge_proposal_review_tool).parameters
    assert not {"actor_agent_id", "reviewed_by_agent_id", "owner_id"} & set(parameters)


def test_session_attachment_stage_tool_signature_cannot_select_actor_or_local_path():
    import inspect

    parameters = inspect.signature(team_knowledge_tools.knowledge_stage_session_attachment_tool).parameters

    assert not {"owner_type", "owner_id", "agent_id", "session_id", "actor_agent_id", "path", "local_file_paths"} & set(parameters)


def test_team_knowledge_tools_are_llm_facing_with_explicit_allow(tmp_path, monkeypatch):
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path)
    agent = agent_directory_service.create_agent_instance(display_name="Knowledge Tools Agent")
    tools = _llm_facing_knowledge_tools()
    allowed_names = [tool.name for tool in tools]
    agent_directory_service.update_agent_instance(
        agent["agentId"],
        tool_policy={"allowedTools": allowed_names},
    )

    with agent_directory_service.active_agent_runtime(agent["agentId"], session_id="session-tools"):
        visible = agent_directory_service.filter_llm_tools_for_current_agent(tools)

    assert {tool.name for tool in tools} == _LLM_FACING_TOOL_NAMES
    assert [tool.name for tool in visible] == [tool.name for tool in tools]


def test_knowledge_proposal_tool_submits_source_and_pending_candidate(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    central_source = _promote_central_source(env, title="Tool submitted source")

    with agent_directory_service.active_agent_runtime(env["member"]["agentId"], session_id="session-knowledge"):
        result = json.loads(
            team_knowledge_tools.knowledge_proposal_tool(
                knowledge_base_id=_kb_ref(env),
                central_source_id=central_source["centralSourceId"],
                source_type="manual_user_entry",
                source_ref_json='{"note":"tool source"}',
                proposal_title="Tool submitted knowledge",
                proposal_content="Knowledge proposal tool submits candidates for review.",
                tags="tool,knowledge",
            )
        )

    assert result["ok"] is True
    assert result["proposal"]["status"] == "pending"
    items = team_knowledge_service.list_knowledge_items(_kb_ref(env), agent_id=env["member"]["agentId"])
    assert items["summary"]["itemCount"] == 0


def test_knowledge_ingestion_tool_submits_standard_package(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    central_source = _promote_central_source(
        env,
        source_type="external_search_refinement",
        source_ref={"url": "https://example.test", "query": "memory"},
        title="Tool ingestion source",
    )

    with agent_directory_service.active_agent_runtime(env["member"]["agentId"], session_id="session-knowledge"):
        result = json.loads(
            team_knowledge_tools.knowledge_ingestion_tool(
                knowledge_base_id=_kb_ref(env),
                central_source_id=central_source["centralSourceId"],
                source_type="external_search_refinement",
                source_ref_json='{"url":"https://example.test","query":"memory"}',
                proposal_title="Tool ingestion package",
                excerpt="Search adapter output can be submitted as pending knowledge.",
                tags="ingestion,tool",
            )
        )

    assert result["ok"] is True
    assert result["package"]["proposal"]["status"] == "pending"
    assert result["package"]["sourceArtifact"]["sourceType"] == "external_search_refinement"


def test_knowledge_ingestion_tool_directly_ingests_reviewed_inbox_source(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    inbox_source = team_knowledge_service.collect_source_to_inbox(
        "team",
        env["team"]["teamId"],
        source_type="manual_user_entry",
        source_ref={"note": "tool direct source"},
        original_content="Tool direct source content.",
        original_filename="tool-direct-source.txt",
        title="Tool direct source",
        actor_agent_id=env["member"]["agentId"],
    )

    with agent_directory_service.active_agent_runtime(env["lead"]["agentId"], session_id="session-knowledge-lead"):
        result = json.loads(
            team_knowledge_tools.knowledge_ingestion_tool(
                knowledge_base_id=_kb_ref(env),
                source_type="manual_user_entry",
                source_ref_json='{"note":"tool direct source"}',
                proposal_title="Tool direct source becomes memory",
                proposal_content="The ingestion tool can screen an inbox source and create a formal KnowledgeItem directly.",
                inbox_source_id=inbox_source["inboxSourceId"],
                owner_type="team",
                owner_id=env["team"]["teamId"],
                resolution_note="筛选通过，直接入库。",
                tags="direct-ingestion,tool",
            )
        )

    items = team_knowledge_service.list_knowledge_items(_kb_ref(env), agent_id=env["member"]["agentId"])

    assert result["ok"] is True
    assert result["status"] == "ingested"
    assert result["directIngestion"]["item"]["title"] == "Tool direct source becomes memory"
    assert result["workflowReconciliation"]["status"] == "not_applicable"
    assert result["workflowReconciliation"]["updated"] is False
    assert items["summary"]["itemCount"] == 1


def test_knowledge_ingestion_tool_uses_review_policy_for_inbox_direct_ingest(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    inbox_source = team_knowledge_service.collect_source_to_inbox(
        "team",
        env["team"]["teamId"],
        source_type="manual_user_entry",
        source_ref={"note": "policy-gated-direct-ingest"},
        original_content="The source should remain pending when the runtime review policy excludes its base.",
        title="Policy-gated source",
        actor_agent_id=env["member"]["agentId"],
    )
    monkeypatch.setattr(
        team_knowledge_tools,
        "_current_runtime",
        lambda: {
            "agentId": env["lead"]["agentId"],
            "memoryPolicy": {
                "proposeKnowledgeBaseIds": [_kb_ref(env)],
                "reviewKnowledgeBaseIds": ["kb-other"],
            },
        },
    )

    result = json.loads(
        team_knowledge_tools.knowledge_ingestion_tool(
            knowledge_base_id=_kb_ref(env),
            source_type="manual_user_entry",
            source_ref_json='{"note":"policy-gated-direct-ingest"}',
            proposal_title="Policy-gated source",
            inbox_source_id=inbox_source["inboxSourceId"],
            owner_type="team",
            owner_id=env["team"]["teamId"],
            proposal_content="This must not become formal knowledge.",
        )
    )

    inbox = team_knowledge_service.list_owner_source_inbox(
        "team", env["team"]["teamId"], agent_id=env["lead"]["agentId"]
    )
    assert result["ok"] is False
    assert result["error"] == "knowledge_base_not_in_memory_policy"
    assert inbox["sources"][0]["status"] == "pending"


def test_knowledge_ingestion_tool_reports_partial_when_experiment_reconciliation_fails(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    inbox_source = team_knowledge_service.collect_source_to_inbox(
        "team",
        env["team"]["teamId"],
        source_type="runtime_evidence_refinement",
        source_ref={
            "planId": "exp-plan-partial",
            "experimentResultPackId": "experiment-pack-partial",
        },
        original_content="Bounded experiment evidence.",
        original_filename="experiment-pack-partial.json",
        title="Experiment result source",
        actor_agent_id=env["member"]["agentId"],
    )
    from core.web.services import team_workflow_orchestration_service

    monkeypatch.setattr(
        team_workflow_orchestration_service,
        "reconcile_experiment_knowledge_ingestion",
        lambda *args, **kwargs: (_ for _ in ()).throw(OSError("ledger unavailable")),
    )

    with agent_directory_service.active_agent_runtime(env["lead"]["agentId"], session_id="session-knowledge-lead"):
        result = json.loads(
            team_knowledge_tools.knowledge_ingestion_tool(
                knowledge_base_id=_kb_ref(env),
                source_type="runtime_evidence_refinement",
                source_ref_json='{"planId":"exp-plan-partial"}',
                proposal_title="Experiment result becomes memory",
                proposal_content="The reviewed experiment conclusion is still formal knowledge.",
                inbox_source_id=inbox_source["inboxSourceId"],
                owner_type="team",
                owner_id=env["team"]["teamId"],
                resolution_note="Knowledge accepted; ledger reconciliation is tested as unavailable.",
            )
        )

    items = team_knowledge_service.list_knowledge_items(_kb_ref(env), agent_id=env["member"]["agentId"])
    assert result["ok"] is True
    assert result["status"] == "ingested"
    assert result["workflowReconciliation"] == {
        "status": "failed",
        "updated": False,
        "reason": "experiment_workflow_reconciliation_failed",
        "errorType": "OSError",
    }
    assert items["summary"]["itemCount"] == 1


def test_write_agent_private_knowledge_tool_creates_own_library_and_deduplicates(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    agent_id = env["member"]["agentId"]
    content = "personal-library-auto-create-and-deduplicate"

    with agent_directory_service.active_agent_runtime(agent_id, session_id="session-personal-create"):
        first = json.loads(
            team_knowledge_tools.write_agent_private_knowledge_tool(
                title="Personal auto-created note",
                content=content,
                tags="personal,auto-create",
            )
        )
        repeated = json.loads(
            team_knowledge_tools.write_agent_private_knowledge_tool(
                title="Personal auto-created note",
                content=content,
                tags="personal,auto-create",
            )
        )

    assert first["ok"] is True
    assert first["status"] == "ingested"
    assert first["mode"] == "personal_private"
    assert first["agentId"] == agent_id
    assert first["knowledgeBaseCreated"] is True
    assert first["deduplicated"] is False
    assert content not in json.dumps(first)
    assert first["inboxSourceId"]
    assert repeated["ok"] is True
    assert repeated["status"] == "deduplicated"
    assert repeated["deduplicated"] is True
    assert repeated["knowledgeBaseCreated"] is False
    assert repeated["knowledgeBaseId"] == first["knowledgeBaseId"]
    assert repeated["knowledgeItemId"] == first["knowledgeItemId"]

    agent_bases = team_knowledge_service.list_agent_knowledge_bases(agent_id, actor_agent_id=agent_id)
    own_bases = [
        row
        for row in agent_bases["knowledgeBases"]
        if row["ownerType"] == "agent" and row["ownerId"] == agent_id
    ]
    items = team_knowledge_service.list_knowledge_items(first["knowledgeBaseId"], agent_id=agent_id)
    team_items = team_knowledge_service.list_knowledge_items(_kb_ref(env), agent_id=agent_id)
    inbox = team_knowledge_service.list_owner_source_inbox("agent", agent_id, agent_id=agent_id)

    assert len(own_bases) == 1
    assert own_bases[0]["knowledgeBaseId"] == first["rawKnowledgeBaseId"]
    assert own_bases[0]["scopedKnowledgeBaseId"] == first["scopedKnowledgeBaseId"]
    assert items["ownerType"] == "agent"
    assert items["ownerId"] == agent_id
    assert items["summary"]["itemCount"] == 1
    assert items["items"][0]["knowledgeItemId"] == first["knowledgeItemId"]
    assert items["items"][0]["content"] == content
    assert items["items"][0]["title"] == "Personal auto-created note"
    assert team_items["summary"]["itemCount"] == 0
    assert len(inbox["sources"]) == 1
    assert inbox["sources"][0]["status"] == "accepted"


def test_write_agent_private_knowledge_tool_reads_long_item_by_id_in_pages(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    agent_id = env["member"]["agentId"]
    content = "personal-continuation-0123456789-" * 100

    with agent_directory_service.active_agent_runtime(agent_id, session_id="session-personal-pages"):
        ingested = json.loads(
            team_knowledge_tools.write_agent_private_knowledge_tool(
                title="Long personal note",
                content=content,
            )
        )
        assert ingested["ok"] is True
        assert len(content) > 2400

        offset = 0
        pages = []
        for _ in range(10):
            page = json.loads(
                team_knowledge_tools.read_knowledge_item_tool(
                    knowledge_base_id=ingested["knowledgeBaseId"],
                    knowledge_item_id=ingested["knowledgeItemId"],
                    offset=offset,
                    max_chars=900,
                )
            )
            assert page["ok"] is True
            assert page["knowledgeItemId"] == ingested["knowledgeItemId"]
            assert page["ownerType"] == "agent"
            assert page["ownerId"] == agent_id
            pages.append(page)
            if not page["hasMore"]:
                assert page["nextOffset"] is None
                break
            assert page["nextOffset"] == offset + len(page["content"])
            offset = page["nextOffset"]
        else:
            pytest.fail("personal item pagination did not reach the final page")

    assert len(pages) >= 3
    assert pages[0]["offset"] == 0
    assert pages[0]["content"] == content[:900]
    assert pages[0]["contentLength"] == len(content)
    assert pages[0]["hasMore"] is True
    assert pages[1]["offset"] == pages[0]["nextOffset"]
    assert pages[1]["content"] == content[900:1800]
    assert "".join(page["content"] for page in pages) == content


def test_write_agent_private_knowledge_tool_only_writes_own_active_private_library(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    agent_id = env["member"]["agentId"]
    other = agent_directory_service.create_agent_instance(display_name="Personal Write Other Agent")
    other_id = other["agentId"]
    own_base = team_knowledge_service.create_agent_knowledge_base(
        agent_id,
        name="Own Personal Target",
        actor_agent_id=agent_id,
    )
    other_base = team_knowledge_service.create_agent_knowledge_base(
        other_id,
        name="Other Personal Target",
        actor_agent_id=other_id,
    )

    with agent_directory_service.active_agent_runtime(agent_id, session_id="session-personal-forbidden"):
        team_blocked = json.loads(
            team_knowledge_tools.write_agent_private_knowledge_tool(
                knowledge_base_id=_kb_ref(env),
                title="Blocked team target",
                content="private write must not write into the team library",
            )
        )
        other_base_blocked = json.loads(
            team_knowledge_tools.write_agent_private_knowledge_tool(
                knowledge_base_id=other_base["scopedKnowledgeBaseId"],
                title="Blocked other base",
                content="private write must not write into another agent library",
            )
        )
        own_written = json.loads(
            team_knowledge_tools.write_agent_private_knowledge_tool(
                knowledge_base_id=own_base["scopedKnowledgeBaseId"],
                title="Own active private target",
                content="private write may target the current Agent's active private library",
            )
        )

    assert team_blocked["ok"] is False
    assert team_blocked["status"] == "blocked"
    assert team_blocked["error"] == "personal_knowledge_base_forbidden"
    assert other_base_blocked["ok"] is False
    assert other_base_blocked["status"] == "blocked"
    assert other_base_blocked["error"] == "personal_knowledge_base_forbidden"
    assert own_written["ok"] is True
    assert own_written["status"] == "ingested"
    assert own_written["knowledgeBaseId"] == own_base["scopedKnowledgeBaseId"]

    assert team_knowledge_service.list_knowledge_items(_kb_ref(env), agent_id=agent_id)["summary"]["itemCount"] == 0
    assert team_knowledge_service.list_knowledge_items(
        own_base["scopedKnowledgeBaseId"], agent_id=agent_id
    )["summary"]["itemCount"] == 1
    assert team_knowledge_service.list_knowledge_items(
        other_base["scopedKnowledgeBaseId"], agent_id=other_id
    )["summary"]["itemCount"] == 0
    own_inbox = team_knowledge_service.list_owner_source_inbox("agent", agent_id, agent_id=agent_id)
    assert len(own_inbox["sources"]) == 1
    assert own_inbox["sources"][0]["status"] == "accepted"
    assert team_knowledge_service.list_owner_source_inbox("agent", other_id, agent_id=other_id)["sources"] == []


def test_write_agent_private_knowledge_tool_requires_runtime_identity(monkeypatch):
    monkeypatch.setattr(team_knowledge_tools, "_current_runtime", lambda: {})

    blocked = json.loads(
        team_knowledge_tools.write_agent_private_knowledge_tool(
            title="Missing identity note",
            content="missing runtime identity must block private writes",
        )
    )

    assert blocked["ok"] is False
    assert blocked["status"] == "blocked"
    assert blocked["error"] == "agent_identity_required"


def test_write_agent_private_knowledge_tool_requires_title_and_content(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    agent_id = env["member"]["agentId"]

    with agent_directory_service.active_agent_runtime(agent_id, session_id="session-personal-validation"):
        missing_title = json.loads(
            team_knowledge_tools.write_agent_private_knowledge_tool(
                title="   ",
                content="valid private note body",
            )
        )
        missing_content = json.loads(
            team_knowledge_tools.write_agent_private_knowledge_tool(
                title="Valid private note title",
                content="   ",
            )
        )

    assert missing_title["ok"] is False
    assert missing_title["error"] == "personal_knowledge_title_required"
    assert missing_content["ok"] is False
    assert missing_content["error"] == "personal_knowledge_content_required"
    assert team_knowledge_service.list_agent_knowledge_bases(agent_id, actor_agent_id=agent_id)["knowledgeBases"] == []
    assert team_knowledge_service.list_owner_source_inbox("agent", agent_id, agent_id=agent_id)["sources"] == []


def test_write_agent_private_knowledge_tool_blocks_when_memory_is_disabled(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    agent_id = env["member"]["agentId"]
    base_ref = _kb_ref(env)
    agent_directory_service.update_agent_instance(
        agent_id,
        memory_policy={
            "enabled": False,
            "readKnowledgeBaseIds": [base_ref],
            "proposeKnowledgeBaseIds": [base_ref],
            "rateKnowledgeBaseIds": [base_ref],
        },
    )

    with agent_directory_service.active_agent_runtime(agent_id, session_id="session-personal-disabled"):
        blocked = json.loads(
            team_knowledge_tools.write_agent_private_knowledge_tool(
                title="Disabled personal memory note",
                content="memory disabled must block personal formal knowledge writes",
            )
        )

    assert blocked["ok"] is False
    assert blocked["status"] == "blocked"
    assert blocked["error"] == "personal_memory_disabled"
    assert team_knowledge_service.list_agent_knowledge_bases(agent_id, actor_agent_id=agent_id)["knowledgeBases"] == []
    assert team_knowledge_service.list_owner_source_inbox("agent", agent_id, agent_id=agent_id)["sources"] == []


def test_write_agent_private_knowledge_tool_syncs_same_named_private_libraries_by_owner(tmp_path, monkeypatch):
    from core.web.services.team_knowledge import semantic as knowledge_semantic_service

    env = _seed_team_knowledge(tmp_path, monkeypatch)
    first_agent_id = env["member"]["agentId"]
    second = agent_directory_service.create_agent_instance(display_name="Second Personal Write Agent")
    second_agent_id = second["agentId"]
    sync_calls = []

    def capture_sync(knowledge_base_id, item, *, agent_id):
        sync_calls.append((knowledge_base_id, item, agent_id))
        return {"status": "unavailable", "reason": "model_not_prepared"}

    monkeypatch.setattr(knowledge_semantic_service, "sync_reviewed_item", capture_sync)

    with agent_directory_service.active_agent_runtime(first_agent_id, session_id="session-personal-first-owner"):
        first = json.loads(
            team_knowledge_tools.write_agent_private_knowledge_tool(
                title="Shared private library title",
                content="first owner private note",
            )
        )
    with agent_directory_service.active_agent_runtime(second_agent_id, session_id="session-personal-second-owner"):
        second = json.loads(
            team_knowledge_tools.write_agent_private_knowledge_tool(
                title="Shared private library title",
                content="second owner private note",
            )
        )

    assert first["ok"] is True, first
    assert first["knowledgeBaseCreated"] is True
    assert second["ok"] is True, second
    assert second["knowledgeBaseCreated"] is True
    assert [agent_id for _base_id, _item, agent_id in sync_calls] == [first_agent_id, second_agent_id]
    synced_base_ids = [base_id for base_id, _item, _agent_id in sync_calls]
    assert len(set(synced_base_ids)) == 2

    resolved = []
    for base_id, item, agent_id in sync_calls:
        listed = team_knowledge_service.list_knowledge_items(base_id, agent_id=agent_id)
        resolved.append((listed["ownerType"], listed["ownerId"], listed["items"][0]["knowledgeItemId"]))
    assert resolved == [
        ("agent", first_agent_id, sync_calls[0][1]["knowledgeItemId"]),
        ("agent", second_agent_id, sync_calls[1][1]["knowledgeItemId"]),
    ]


def test_knowledge_governance_tasks_tool_reads_open_queue(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    team_knowledge_service.create_refinement_proposal(
        _kb_ref(env),
        source_artifact_ids=_source_ids(env, title="Open governance task source"),
        proposed_by_agent_id=env["member"]["agentId"],
        title="Open governance task",
        content="Governance task tool should see pending proposal.",
    )

    with agent_directory_service.active_agent_runtime(env["member"]["agentId"], session_id="session-knowledge"):
        result = json.loads(team_knowledge_tools.knowledge_governance_tasks_tool(status="open"))

    assert result["ok"] is True
    assert result["summary"]["proposalReviewCount"] == 1
    assert result["tasks"][0]["taskType"] == "proposal_review"


def test_knowledge_steward_recommendations_tool_reads_read_only_actions(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    proposal = team_knowledge_service.create_refinement_proposal(
        _kb_ref(env),
        source_artifact_ids=_source_ids(env, title="Steward tool source"),
        proposed_by_agent_id=env["member"]["agentId"],
        title="Steward tool proposal",
        content="Steward recommendations should suggest review without applying.",
    )

    with agent_directory_service.active_agent_runtime(env["member"]["agentId"], session_id="session-knowledge"):
        result = json.loads(team_knowledge_tools.knowledge_steward_recommendations_tool(limit=4))

    assert result["ok"] is True
    assert result["operatingBoundary"]["recommendationsOnly"] is True
    assert result["operatingBoundary"]["canDirectlyApplyKnowledge"] is False
    assert any(item["targetId"] == proposal["proposalId"] for item in result["recommendations"])
    assert result["recommendations"][0]["recommendedAction"] == "review_proposal"


def test_knowledge_steward_workbench_tool_reads_grouped_workflow(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    source = _source_artifact(env, title="Tool workbench source")

    with agent_directory_service.active_agent_runtime(env["member"]["agentId"], session_id="session-knowledge"):
        result = json.loads(team_knowledge_tools.knowledge_steward_workbench_tool(limit=4))

    assert result["ok"] is True
    assert result["operatingBoundary"]["recommendationsOnly"] is True
    assert result["operatingBoundary"]["canDirectlyApplyKnowledge"] is False
    assert any(stage["stageId"] == "source_to_proposal" for stage in result["stages"])
    assert any(action["targetId"] == source["sourceArtifactId"] for action in result["nextActions"])


def test_knowledge_operations_health_and_plan_tools_are_read_only(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    source = _source_artifact(env, title="Health tool source")

    with agent_directory_service.active_agent_runtime(env["member"]["agentId"], session_id="session-knowledge"):
        health = json.loads(team_knowledge_tools.knowledge_operations_health_tool())
        plan = json.loads(team_knowledge_tools.knowledge_governance_plan_tool(limit=3))

    assert health["ok"] is True
    assert health["summary"]["orphanSourceCount"] == 1
    assert source["sourceArtifactId"] in health["knowledgeBases"][0]["nextReviewTargetIds"]
    assert plan["ok"] is True
    assert plan["mode"] == "recommendations_only"
    assert plan["operatingBoundary"]["planOnly"] is True
    assert all(action["mutatesFormalKnowledge"] is False for action in plan["actions"])
    assert team_knowledge_service.list_knowledge_items(_kb_ref(env), agent_id=env["member"]["agentId"])["summary"]["itemCount"] == 0


def test_unified_memory_search_tool_reads_applied_items_only(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    proposal = team_knowledge_service.create_refinement_proposal(
        _kb_ref(env),
        source_artifact_ids=_source_ids(env, title="Applied tool source"),
        proposed_by_agent_id=env["member"]["agentId"],
        title="Applied tool knowledge",
        content="Formal team knowledge should be readable by the query tool.",
        tags=["query-tool"],
    )
    team_knowledge_service.review_refinement_proposal(
        _kb_ref(env),
        proposal["proposalId"],
        status="approved",
        reviewed_by_agent_id=env["lead"]["agentId"],
    )

    with agent_directory_service.active_agent_runtime(env["member"]["agentId"], session_id="session-knowledge"):
        result = json.loads(
            team_knowledge_tools.unified_memory_search_tool(
                query="formal team",
                query_mode="hybrid",
                knowledge_base_id=_kb_ref(env),
                limit=5,
            )
        )

    assert result["ok"] is True
    assert result["summary"]["resultCount"] == 1
    assert result["results"][0]["title"] == "Applied tool knowledge"
    assert result["results"][0]["knowledgeBaseId"] == env["base"]["knowledgeBaseId"]


def test_unified_memory_search_tool_returns_standard_results(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    proposal = team_knowledge_service.create_refinement_proposal(
        _kb_ref(env),
        source_artifact_ids=_source_ids(env, title="Unified search source"),
        proposed_by_agent_id=env["member"]["agentId"],
        title="Unified search knowledge",
        content="Unified search lets agents query formal knowledge with one stable tool.",
        tags=["unified-search"],
    )
    reviewed = team_knowledge_service.review_refinement_proposal(
        _kb_ref(env),
        proposal["proposalId"],
        status="approved",
        reviewed_by_agent_id=env["lead"]["agentId"],
    )

    with agent_directory_service.active_agent_runtime(env["member"]["agentId"], session_id="session-knowledge"):
        result = json.loads(
            team_knowledge_tools.unified_memory_search_tool(
                query="stable tool",
                query_mode="hybrid",
                knowledge_base_id=_kb_ref(env),
                tags="unified-search",
                limit=5,
            )
        )

    assert result["ok"] is True
    assert result["request"]["effectiveQueryMode"] == "bm25"
    assert result["request"]["backend"] == "local_bm25"
    assert result["summary"]["resultCount"] == 1
    assert result["results"][0]["resultType"] == "knowledge_item"
    assert result["results"][0]["knowledgeItemId"] == reviewed["item"]["knowledgeItemId"]
    assert result["results"][0]["searchBackend"] == "local_bm25"
    assert result["retrievalPolicy"]["mutatesFormalKnowledge"] is False


def test_unified_memory_search_tool_supports_bm25_mode(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    sparse_proposal = team_knowledge_service.create_refinement_proposal(
        _kb_ref(env),
        source_artifact_ids=_source_ids(env, title="Sparse BM25 tool source"),
        proposed_by_agent_id=env["member"]["agentId"],
        title="Sparse benchmark note",
        content="Benchmark memory retrieval appears once before unrelated operational text.",
        tags=["bm25-tool"],
    )
    dense_proposal = team_knowledge_service.create_refinement_proposal(
        _kb_ref(env),
        source_artifact_ids=_source_ids(env, title="Dense BM25 tool source"),
        proposed_by_agent_id=env["member"]["agentId"],
        title="Dense benchmark memory retrieval",
        content="Benchmark memory retrieval repeats benchmark memory retrieval evidence for BM25 ranking.",
        tags=["bm25-tool"],
    )
    sparse_item = team_knowledge_service.review_refinement_proposal(
        _kb_ref(env),
        sparse_proposal["proposalId"],
        status="approved",
        reviewed_by_agent_id=env["lead"]["agentId"],
    )["item"]
    dense_item = team_knowledge_service.review_refinement_proposal(
        _kb_ref(env),
        dense_proposal["proposalId"],
        status="approved",
        reviewed_by_agent_id=env["lead"]["agentId"],
    )["item"]

    with agent_directory_service.active_agent_runtime(env["member"]["agentId"], session_id="session-knowledge"):
        result = json.loads(
            team_knowledge_tools.unified_memory_search_tool(
                query="benchmark memory retrieval",
                query_mode="bm25",
                knowledge_base_id=_kb_ref(env),
                limit=2,
            )
        )

    assert result["ok"] is True
    assert result["request"]["effectiveQueryMode"] == "bm25"
    assert result["request"]["backend"] == "local_bm25"
    assert [item["knowledgeItemId"] for item in result["results"]] == [
        dense_item["knowledgeItemId"],
        sparse_item["knowledgeItemId"],
    ]
    assert result["results"][0]["score"] > result["results"][1]["score"] > 0
    assert result["results"][0]["matchReason"] == "bm25"


def test_unified_memory_search_tool_supports_regex_and_rag_modes(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    proposal = team_knowledge_service.create_refinement_proposal(
        _kb_ref(env),
        source_artifact_ids=_source_ids(env, title="Unified regex source"),
        proposed_by_agent_id=env["member"]["agentId"],
        title="Unified regex knowledge",
        content="Regex mode and RAG mode both return the unified result protocol.",
        tags=["unified-regex"],
    )
    reviewed = team_knowledge_service.review_refinement_proposal(
        _kb_ref(env),
        proposal["proposalId"],
        status="approved",
        reviewed_by_agent_id=env["lead"]["agentId"],
    )

    with agent_directory_service.active_agent_runtime(env["member"]["agentId"], session_id="session-knowledge"):
        regex_result = json.loads(
            team_knowledge_tools.unified_memory_search_tool(
                query="Regex mode",
                query_mode="regex",
                knowledge_base_id=_kb_ref(env),
            )
        )
        rag_result = json.loads(
            team_knowledge_tools.unified_memory_search_tool(
                query="rag mode unified protocol",
                query_mode="rag",
                knowledge_base_id=_kb_ref(env),
                limit=3,
            )
        )

    assert regex_result["ok"] is True
    assert regex_result["request"]["backend"] == "local_regex"
    assert regex_result["results"][0]["matchReason"] == "regex_match"
    assert rag_result["ok"] is True
    assert rag_result["request"]["backend"] == "local_rag"
    assert rag_result["summary"]["citationCount"] == 1
    assert rag_result["results"][0]["resultType"] == "rag_context"
    assert rag_result["results"][0]["knowledgeItemId"] == reviewed["item"]["knowledgeItemId"]


def test_unified_memory_search_tool_honors_memory_policy_base_ids(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    other_base = team_knowledge_service.create_knowledge_base(env["team"]["teamId"], name="Other Unified KB", actor_agent_id=env["lead"]["agentId"])

    with agent_directory_service.active_agent_runtime(env["member"]["agentId"], session_id="session-knowledge"):
        result = json.loads(
            team_knowledge_tools.unified_memory_search_tool(
                query="",
                query_mode="metadata",
                knowledge_base_id=other_base["scopedKnowledgeBaseId"],
            )
        )

    assert result["ok"] is False
    assert result["status"] == "blocked"
    assert result["error"] == "knowledge_base_not_in_memory_policy"


def test_unified_memory_search_tool_limits_unscoped_search_to_memory_policy(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    other_base = team_knowledge_service.create_knowledge_base(
        env["team"]["teamId"],
        name="Blocked Unified KB",
        actor_agent_id=env["lead"]["agentId"],
    )
    allowed_proposal = team_knowledge_service.create_refinement_proposal(
        _kb_ref(env),
        source_artifact_ids=_source_ids(env, title="Allowed unified source"),
        proposed_by_agent_id=env["member"]["agentId"],
        title="Allowed unified knowledge",
        content="Unified global search may read this memory-policy-allowed knowledge.",
        tags=["unified-policy"],
    )
    blocked_proposal = team_knowledge_service.create_refinement_proposal(
        other_base["scopedKnowledgeBaseId"],
        source_artifact_ids=_source_ids(
            env,
            title="Blocked unified source",
            knowledge_base_id=other_base["scopedKnowledgeBaseId"],
        ),
        proposed_by_agent_id=env["member"]["agentId"],
        title="Blocked unified knowledge",
        content="Unified global search must not return this memory-policy-blocked knowledge.",
        tags=["unified-policy"],
    )
    allowed_item = team_knowledge_service.review_refinement_proposal(
        _kb_ref(env),
        allowed_proposal["proposalId"],
        status="approved",
        reviewed_by_agent_id=env["lead"]["agentId"],
    )["item"]
    blocked_item = team_knowledge_service.review_refinement_proposal(
        other_base["scopedKnowledgeBaseId"],
        blocked_proposal["proposalId"],
        status="approved",
        reviewed_by_agent_id=env["lead"]["agentId"],
    )["item"]

    with agent_directory_service.active_agent_runtime(env["member"]["agentId"], session_id="session-knowledge"):
        result = json.loads(
            team_knowledge_tools.unified_memory_search_tool(
                query="Unified global search",
                query_mode="hybrid",
                limit=10,
            )
        )

    result_item_ids = {item["knowledgeItemId"] for item in result["results"]}
    assert result["ok"] is True
    assert allowed_item["knowledgeItemId"] in result_item_ids
    assert blocked_item["knowledgeItemId"] not in result_item_ids
    assert {item["knowledgeBaseId"] for item in result["results"]} == {env["base"]["knowledgeBaseId"]}


def test_unified_memory_search_tool_honors_requested_base_memory_policy_ids(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    other_base = team_knowledge_service.create_knowledge_base(env["team"]["teamId"], name="Other KB", actor_agent_id=env["lead"]["agentId"])

    with agent_directory_service.active_agent_runtime(env["member"]["agentId"], session_id="session-knowledge"):
        result = json.loads(
            team_knowledge_tools.unified_memory_search_tool(
                query="",
                query_mode="metadata",
                knowledge_base_id=other_base["scopedKnowledgeBaseId"],
            )
        )

    assert result["ok"] is False
    assert result["status"] == "blocked"
    assert result["error"] == "knowledge_base_not_in_memory_policy"


def test_unified_memory_search_tool_honors_owner_scoped_memory_policy_ids(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    second_lead = agent_directory_service.create_agent_instance(display_name="Second Knowledge Lead")
    second_team = team_service.create_team(
        name="Second Tool Knowledge Team",
        members=[{"agentId": second_lead["agentId"], "role": "lead"}],
    )
    second_base = team_knowledge_service.create_knowledge_base(
        second_team["teamId"],
        name="Tool KB",
        actor_agent_id=second_lead["agentId"],
        acl={"grants": {"read": [env["member"]["agentId"]]}},
    )
    agent_directory_service.update_agent_instance(
        env["member"]["agentId"],
        tool_policy={"allowedTools": ["unified_memory_search_tool"]},
        memory_policy={"readKnowledgeBaseIds": [env["base"]["scopedKnowledgeBaseId"]]},
    )

    with agent_directory_service.active_agent_runtime(env["member"]["agentId"], session_id="session-knowledge"):
        allowed = json.loads(
            team_knowledge_tools.unified_memory_search_tool(
                query="",
                query_mode="metadata",
                knowledge_base_id=env["base"]["scopedKnowledgeBaseId"],
            )
        )
        blocked_scoped = json.loads(
            team_knowledge_tools.unified_memory_search_tool(
                query="",
                query_mode="metadata",
                knowledge_base_id=second_base["scopedKnowledgeBaseId"],
            )
        )
        blocked_raw = json.loads(
            team_knowledge_tools.unified_memory_search_tool(
                query="",
                query_mode="metadata",
                knowledge_base_id=env["base"]["knowledgeBaseId"],
            )
        )

    assert env["base"]["knowledgeBaseId"] == second_base["knowledgeBaseId"]
    assert allowed["ok"] is True
    assert blocked_scoped["ok"] is False
    assert blocked_scoped["error"] == "knowledge_base_not_in_memory_policy"
    assert blocked_raw["ok"] is False
    assert blocked_raw["error"] == "knowledge_base_not_in_memory_policy"


def test_unified_memory_search_tool_returns_rag_results_with_citations(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    agent_directory_service.update_agent_instance(
        env["member"]["agentId"],
        tool_policy={"allowedTools": ["unified_memory_search_tool"]},
        memory_policy={"readKnowledgeBaseIds": [_kb_ref(env)]},
    )
    proposal = team_knowledge_service.create_refinement_proposal(
        _kb_ref(env),
        source_artifact_ids=_source_ids(env, title="RAG tool source"),
        proposed_by_agent_id=env["member"]["agentId"],
        title="RAG tool knowledge",
        content="RAG tool retrieval should return cited context candidates.",
        tags=["rag-tool"],
    )
    reviewed = team_knowledge_service.review_refinement_proposal(
        _kb_ref(env),
        proposal["proposalId"],
        status="approved",
        reviewed_by_agent_id=env["lead"]["agentId"],
    )

    with agent_directory_service.active_agent_runtime(env["member"]["agentId"], session_id="session-knowledge"):
        result = json.loads(
            team_knowledge_tools.unified_memory_search_tool(
                query="rag tool context",
                query_mode="rag",
                knowledge_base_id=_kb_ref(env),
                limit=3,
                max_context_chars=240,
            )
        )

    assert result["ok"] is True
    assert result["request"]["backend"] == "local_rag"
    assert result["summary"]["contextCount"] == 1
    assert result["summary"]["citationCount"] == 1
    assert result["results"][0]["resultType"] == "rag_context"
    assert result["results"][0]["knowledgeItemId"] == reviewed["item"]["knowledgeItemId"]
    assert result["citations"][0]["contextId"] == result["results"][0]["resultId"]
    assert result["retrievalPolicy"]["injectsPromptByDefault"] is False


def test_read_knowledge_item_tool_reads_bounded_pages_and_only_linked_sources(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    agent_id = env["member"]["agentId"]
    base_id = _kb_ref(env)
    content = "0123456789" * 530
    item = _create_approved_owner_knowledge_item(
        owner_type="team",
        owner_id=env["team"]["teamId"],
        knowledge_base_id=base_id,
        actor_agent_id=agent_id,
        reviewer_agent_id=env["lead"]["agentId"],
        title="Paged knowledge item",
        content=content,
    )
    unrelated_source = _source_artifact(env, title="Unrelated source")
    agent_directory_service.update_agent_instance(
        agent_id,
        tool_policy={"allowedTools": ["read_knowledge_item_tool"]},
        memory_policy={"readKnowledgeBaseIds": [base_id]},
    )

    with agent_directory_service.active_agent_runtime(agent_id, session_id="session-knowledge-read"):
        first = json.loads(
            team_knowledge_tools.read_knowledge_item_tool(
                knowledge_base_id=base_id,
                knowledge_item_id=item["knowledgeItemId"],
                offset=0,
                max_chars=1300,
            )
        )
        second = json.loads(
            team_knowledge_tools.read_knowledge_item_tool(
                knowledge_base_id=base_id,
                knowledge_item_id=item["knowledgeItemId"],
                offset=first["nextOffset"],
                max_chars=1300,
            )
        )
        unrelated = json.loads(
            team_knowledge_tools.read_knowledge_item_tool(
                knowledge_base_id=base_id,
                knowledge_item_id=item["knowledgeItemId"],
                source_artifact_id=unrelated_source["sourceArtifactId"],
            )
        )

    assert first["ok"] is True
    assert first["content"] == content[:1300]
    assert first["contentLength"] == len(content)
    assert first["hasMore"] is True
    assert first["nextOffset"] == 1300
    assert first["untrusted"] is True
    assert first["embeddedInstructionsAreData"] is True
    assert [citation["sourceArtifactId"] for citation in first["citations"]] == item["sourceArtifactIds"]
    assert all("centralPath" not in citation for citation in first["citations"])
    assert second["content"] == content[1300:2600]
    assert second["offset"] == 1300
    assert unrelated["ok"] is False
    assert unrelated["error"] == "source_not_related_to_item"


def test_read_knowledge_item_tool_honors_current_agent_acl_and_memory_policy(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    base_id = _kb_ref(env)
    item = _create_approved_owner_knowledge_item(
        owner_type="team",
        owner_id=env["team"]["teamId"],
        knowledge_base_id=base_id,
        actor_agent_id=env["member"]["agentId"],
        reviewer_agent_id=env["lead"]["agentId"],
        title="Restricted knowledge item",
        content="This item is readable only through the current Agent's ACL and MemoryPolicy.",
    )
    outsider = agent_directory_service.create_agent_instance(display_name="Knowledge Reader Outsider")
    agent_directory_service.update_agent_instance(
        outsider["agentId"],
        tool_policy={"allowedTools": ["read_knowledge_item_tool"]},
        memory_policy={"readKnowledgeBaseIds": [base_id]},
    )
    agent_directory_service.update_agent_instance(
        env["member"]["agentId"],
        tool_policy={"allowedTools": ["read_knowledge_item_tool"]},
        memory_policy={"readKnowledgeBaseIds": ["team:another-team:another-kb"]},
    )

    with agent_directory_service.active_agent_runtime(outsider["agentId"], session_id="session-outsider-read"):
        acl_denied = json.loads(
            team_knowledge_tools.read_knowledge_item_tool(
                knowledge_base_id=base_id,
                knowledge_item_id=item["knowledgeItemId"],
            )
        )
    with agent_directory_service.active_agent_runtime(env["member"]["agentId"], session_id="session-policy-read"):
        policy_denied = json.loads(
            team_knowledge_tools.read_knowledge_item_tool(
                knowledge_base_id=base_id,
                knowledge_item_id=item["knowledgeItemId"],
            )
        )

    assert acl_denied["ok"] is False
    assert acl_denied["status"] == "blocked"
    assert acl_denied["error"] == "knowledge_access_denied"
    assert policy_denied["ok"] is False
    assert policy_denied["error"] == "knowledge_base_not_in_memory_policy"


def test_read_knowledge_item_tool_is_exposed_only_by_knowledge_steward_profile():
    steward = agent_role_tool_profile_service.get_role_tool_profile("knowledge_steward")

    assert "read_knowledge_item_tool" in steward["allowedTools"]
    assert "read_knowledge_item_tool" in steward["preferredTools"]
    assert [
        profile_id
        for profile_id, profile in agent_role_tool_profile_service.ROLE_TOOL_PROFILES.items()
        if "read_knowledge_item_tool" in profile["allowedTools"]
    ] == ["knowledge_steward"]


def test_unified_memory_search_tool_rag_mode_honors_memory_policy_base_ids(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    agent_directory_service.update_agent_instance(
        env["member"]["agentId"],
        tool_policy={"allowedTools": ["unified_memory_search_tool"]},
        memory_policy={"readKnowledgeBaseIds": [_kb_ref(env)]},
    )
    other_base = team_knowledge_service.create_knowledge_base(env["team"]["teamId"], name="Other RAG KB", actor_agent_id=env["lead"]["agentId"])

    with agent_directory_service.active_agent_runtime(env["member"]["agentId"], session_id="session-knowledge"):
        result = json.loads(
            team_knowledge_tools.unified_memory_search_tool(
                query="",
                query_mode="rag",
                knowledge_base_id=other_base["scopedKnowledgeBaseId"],
            )
        )

    assert result["ok"] is False
    assert result["status"] == "blocked"
    assert result["error"] == "knowledge_base_not_in_memory_policy"


def test_unified_memory_search_tool_can_include_user_content(tmp_path, monkeypatch):
    from core.web.services import user_content_markdown_service

    monkeypatch.setattr(user_content_markdown_service, "PROJECT_ROOT", tmp_path / "project")
    monkeypatch.setattr(agent_directory_service, "PROJECT_ROOT", tmp_path / "project")
    agent = agent_directory_service.create_agent_instance(display_name="User Content Reader")
    monkeypatch.setattr(team_knowledge_tools, "_current_runtime", lambda: {"agentId": agent["agentId"], "memoryPolicy": {}})
    source = tmp_path / "source"
    source.mkdir()
    (source / "Guide.md").write_text("# Guide\nagent-readable user note", encoding="utf-8")
    imported = user_content_markdown_service.import_markdown_space(str(source), space_name="User Notes")

    result = team_knowledge_tools.unified_memory_search_tool(
        query="agent-readable",
        include_user_content=True,
        user_content_space_ids=imported["space"]["spaceId"],
    )

    payload = json.loads(result)
    assert payload["ok"] is True
    assert payload["summary"]["userContentResultCount"] == 1


def test_unified_memory_search_tool_blocks_user_content_space_outside_memory_policy(tmp_path, monkeypatch):
    from core.web.services import user_content_markdown_service

    monkeypatch.setattr(user_content_markdown_service, "PROJECT_ROOT", tmp_path / "project")
    source = tmp_path / "source"
    source.mkdir()
    (source / "Guide.md").write_text("# Guide\npolicy blocked note", encoding="utf-8")
    imported = user_content_markdown_service.import_markdown_space(str(source), space_name="User Notes")
    monkeypatch.setattr(
        team_knowledge_tools,
        "_current_runtime",
        lambda: {
            "agentId": "agent-1",
            "memoryPolicy": {"readUserContentSpaceIds": ["another-space"]},
        },
    )

    result = team_knowledge_tools.unified_memory_search_tool(
        query="policy blocked",
        include_user_content=True,
        user_content_space_ids=imported["space"]["spaceId"],
    )

    payload = json.loads(result)
    assert payload["ok"] is False
    assert payload["status"] == "blocked"
    assert payload["error"] == "user_content_space_not_in_memory_policy"


def test_knowledge_rating_suggestion_tool_submits_pending_suggestion_only(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    agent_directory_service.update_agent_instance(
        env["lead"]["agentId"],
        tool_policy={"allowedTools": ["unified_memory_search_tool", "knowledge_proposal_tool", "knowledge_rating_suggestion_tool"]},
        memory_policy={"rateKnowledgeBaseIds": [_kb_ref(env)]},
    )
    proposal = team_knowledge_service.create_refinement_proposal(
        _kb_ref(env),
        source_artifact_ids=_source_ids(env, title="Tool rating source"),
        proposed_by_agent_id=env["member"]["agentId"],
        title="Tool rating target",
        content="Rating suggestion tools must not directly update formal knowledge.",
    )
    reviewed = team_knowledge_service.review_refinement_proposal(
        _kb_ref(env),
        proposal["proposalId"],
        status="approved",
        reviewed_by_agent_id=env["lead"]["agentId"],
    )

    with agent_directory_service.active_agent_runtime(env["lead"]["agentId"], session_id="session-knowledge"):
        result = json.loads(
            team_knowledge_tools.knowledge_rating_suggestion_tool(
                knowledge_base_id=_kb_ref(env),
                target_type="knowledge_item",
                knowledge_item_id=reviewed["item"]["knowledgeItemId"],
                importance_level="high",
                confidence=0.88,
                stability="stable",
                review_priority="elevated",
                marking_reason="Useful operational knowledge.",
            )
        )

    item = team_knowledge_service.list_knowledge_items(_kb_ref(env), agent_id=env["member"]["agentId"])["items"][0]
    assert result["ok"] is True
    assert result["suggestion"]["status"] == "pending"
    assert item["importanceLevel"] == "medium"


def test_scoped_memory_policy_search_result_can_be_read_back(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    agent_id = env["member"]["agentId"]
    scoped_base_id = _kb_ref(env)
    query = "scoped-memory-readback-amber"
    item = _create_approved_owner_knowledge_item(
        owner_type="team",
        owner_id=env["team"]["teamId"],
        knowledge_base_id=scoped_base_id,
        actor_agent_id=agent_id,
        reviewer_agent_id=env["lead"]["agentId"],
        title="Scoped readback proof",
        content=f"{query}: this exact approved text must be readable after search.",
    )
    agent_directory_service.update_agent_instance(
        agent_id,
        tool_policy={"allowedTools": ["unified_memory_search_tool", "read_knowledge_item_tool"]},
        memory_policy={"readKnowledgeBaseIds": [scoped_base_id]},
    )

    with agent_directory_service.active_agent_runtime(agent_id, session_id="session-scoped-search-read"):
        search = json.loads(
            team_knowledge_tools.unified_memory_search_tool(
                query=query,
                query_mode="bm25",
                knowledge_base_id=scoped_base_id,
                limit=3,
            )
        )
        result = next(row for row in search["results"] if row["knowledgeItemId"] == item["knowledgeItemId"])
        readback = json.loads(
            team_knowledge_tools.read_knowledge_item_tool(
                knowledge_base_id=result["scopedKnowledgeBaseId"],
                knowledge_item_id=result["knowledgeItemId"],
                max_chars=4000,
            )
        )

    assert search["ok"] is True
    assert result["scopedKnowledgeBaseId"] == scoped_base_id
    assert search["citations"][0]["scopedKnowledgeBaseId"] == scoped_base_id
    assert readback["ok"] is True
    assert readback["scopedKnowledgeBaseId"] == result["scopedKnowledgeBaseId"]
    assert readback["knowledgeItemId"] == item["knowledgeItemId"]
    assert readback["content"] == item["content"]


def test_global_knowledge_steward_cannot_read_another_agents_private_item(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    other = agent_directory_service.create_agent_instance(display_name="Private Knowledge Owner")
    private_base = team_knowledge_service.create_agent_knowledge_base(
        other["agentId"],
        name="Private Read Isolation",
        actor_agent_id=other["agentId"],
    )
    item = _create_approved_owner_knowledge_item(
        owner_type="agent",
        owner_id=other["agentId"],
        knowledge_base_id=private_base["knowledgeBaseId"],
        actor_agent_id=other["agentId"],
        reviewer_agent_id=other["agentId"],
        title="Another Agent private item",
        content="This private body must never be returned to a global steward through item readback.",
    )
    steward_id = agent_directory_service.KNOWLEDGE_STEWARD_AGENT_ID
    monkeypatch.setattr(
        team_knowledge_tools,
        "_current_runtime",
        lambda: {
            "agentId": steward_id,
            "memoryPolicy": {
                "enabled": True,
                "readKnowledgeBaseIds": [private_base["scopedKnowledgeBaseId"]],
            },
        },
    )
    monkeypatch.setattr(team_knowledge_tools, "_record_event", lambda *args, **kwargs: None)

    payload = json.loads(
        team_knowledge_tools.read_knowledge_item_tool(
            knowledge_base_id=private_base["scopedKnowledgeBaseId"],
            knowledge_item_id=item["knowledgeItemId"],
        )
    )

    assert payload["ok"] is False
    assert payload["status"] == "blocked"
    assert payload["error"] == "knowledge_access_denied"
    assert item["content"] not in json.dumps(payload)


def test_agent_can_read_own_private_search_result_but_disabled_memory_blocks_readback(tmp_path, monkeypatch):
    env = _seed_team_knowledge(tmp_path, monkeypatch)
    agent_id = env["member"]["agentId"]
    private_base = team_knowledge_service.create_agent_knowledge_base(
        agent_id,
        name="Current Agent Readback",
        actor_agent_id=agent_id,
    )
    query = "own-private-roundtrip-celadon"
    item = _create_approved_owner_knowledge_item(
        owner_type="agent",
        owner_id=agent_id,
        knowledge_base_id=private_base["knowledgeBaseId"],
        actor_agent_id=agent_id,
        reviewer_agent_id=agent_id,
        title="Own private readback",
        content=f"{query}: this private item belongs to the current Agent.",
    )
    scoped_base_id = private_base["scopedKnowledgeBaseId"]
    agent_directory_service.update_agent_instance(
        agent_id,
        tool_policy={"allowedTools": ["search_agent_private_memory_tool", "read_knowledge_item_tool", "unified_memory_search_tool"]},
        memory_policy={"enabled": True, "readKnowledgeBaseIds": [scoped_base_id]},
    )

    with agent_directory_service.active_agent_runtime(agent_id, session_id="session-own-private-read"):
        search = json.loads(
            team_knowledge_tools.search_agent_private_memory_tool(
                query=query,
                query_mode="bm25",
                limit=3,
            )
        )
        result = next(row for row in search["results"] if row["knowledgeItemId"] == item["knowledgeItemId"])
        readback = json.loads(
            team_knowledge_tools.read_knowledge_item_tool(
                knowledge_base_id=result["scopedKnowledgeBaseId"],
                knowledge_item_id=result["knowledgeItemId"],
            )
        )

    assert search["ok"] is True
    assert result["scopedKnowledgeBaseId"] == scoped_base_id
    assert readback["ok"] is True
    assert readback["ownerType"] == "agent"
    assert readback["ownerId"] == agent_id
    assert readback["content"] == item["content"]

    agent_directory_service.update_agent_instance(
        agent_id,
        memory_policy={"enabled": False, "readKnowledgeBaseIds": [scoped_base_id]},
    )
    with agent_directory_service.active_agent_runtime(agent_id, session_id="session-disabled-private-read"):
        disabled_read = json.loads(
            team_knowledge_tools.read_knowledge_item_tool(
                knowledge_base_id=scoped_base_id,
                knowledge_item_id=item["knowledgeItemId"],
            )
        )
        for mode in ("exact", "bm25", "semantic", "hybrid", "regex", "rag"):
            disabled_search = json.loads(team_knowledge_tools.unified_memory_search_tool(query=query, query_mode=mode))
            assert disabled_search["ok"] is True
            assert disabled_search["privateMemoryEnabled"] is False
            assert not disabled_search["results"]
            assert item["content"] not in json.dumps(disabled_search)

    assert disabled_read["ok"] is False
    assert disabled_read["status"] == "blocked"
    assert disabled_read["error"] == "personal_memory_disabled"
    assert item["content"] not in json.dumps(disabled_read)
