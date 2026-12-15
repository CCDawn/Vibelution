"""Single source of truth for fixed-role Agent tool profiles."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any


ROLE_TOOL_PROFILE_VERSION = 2

FORMAL_KNOWLEDGE_INGESTION_TOOLS = (
    "knowledge_proposal_tool",
    "knowledge_proposal_review_tool",
    "knowledge_ingestion_tool",
)
KNOWLEDGE_LIFECYCLE_TOOLS = (
    "knowledge_source_lifecycle_tool",
    "knowledge_index_build_tool",
)
FORMAL_KNOWLEDGE_WRITE_TOOLS = FORMAL_KNOWLEDGE_INGESTION_TOOLS + KNOWLEDGE_LIFECYCLE_TOOLS
KNOWLEDGE_GOVERNANCE_TOOLS = (
    "knowledge_governance_tasks_tool",
    "knowledge_operations_health_tool",
    "knowledge_governance_plan_tool",
    "knowledge_steward_recommendations_tool",
    "knowledge_steward_workbench_tool",
    "knowledge_rating_suggestion_tool",
)
KNOWLEDGE_STEWARD_TOOLS = FORMAL_KNOWLEDGE_WRITE_TOOLS + KNOWLEDGE_GOVERNANCE_TOOLS
KNOWLEDGE_INGESTION_TOOLS = FORMAL_KNOWLEDGE_INGESTION_TOOLS + KNOWLEDGE_GOVERNANCE_TOOLS
SEARCH_DISABLED_TOOLS = ("web_search_tool",)
CODE_MUTATION_TOOLS = (
    "cli_tool",
    "cli_agent_run_tool",
    "apply_patch_tool",
    "write_file_tool",
    "run_test_for_tool",
    "commit_changes_tool",
)
RESEARCH_FORBIDDEN_TOOLS = KNOWLEDGE_STEWARD_TOOLS

RESEARCH_STAGE_TOOLS = (
    "agent_message_tool",
    "unified_memory_search_tool",
    "github_project_library_search_tool",
    "research_knowledge_query_tool",
    "task_list_tool",
    "task_create_tool",
    "task_update_tool",
    "source_collection_context_tool",
    "source_collection_stage_writeback_tool",
)
SEARCH_TOOLS = (
    "batch_web_search_tool",
    "paper_search_tool",
    "project_search_tool",
    "news_search_tool",
    "search_summarize_sources_tool",
)
SEARCH_DISCOVERY_TOOLS = SEARCH_TOOLS[:-1]
FETCH_TOOLS = ("web_fetch_tool",)
RESEARCH_GOVERNANCE_TOOLS = (
    "agent_message_tool",
    "research_agent_creation_proposal_tool",
    "research_communication_edge_proposal_tool",
    "research_proposal_apply_tool",
)
CHALLENGE_CUP_EXPERIMENT_TOOLS = (
    "agent_message_tool",
    "unified_memory_search_tool",
    "research_knowledge_query_tool",
    "challenge_cup_experiment_context_tool",
    "challenge_cup_experiment_writeback_tool",
)
CHALLENGE_CUP_ITERATION_TOOLS = (
    "agent_message_tool",
    "unified_memory_search_tool",
    "research_knowledge_query_tool",
    "challenge_cup_iteration_context_tool",
    "challenge_cup_iteration_writeback_tool",
)
CHALLENGE_CUP_VERSIONING_TOOLS = (
    "agent_message_tool",
    "unified_memory_search_tool",
    "research_knowledge_query_tool",
    "challenge_cup_versioning_context_tool",
    "challenge_cup_versioning_writeback_tool",
)
CHALLENGE_CUP_LEDGER_SURFACE_TOOLS = (
    "challenge_cup_experiment_context_tool",
    "challenge_cup_experiment_writeback_tool",
    "challenge_cup_iteration_context_tool",
    "challenge_cup_iteration_writeback_tool",
    "challenge_cup_versioning_context_tool",
    "challenge_cup_versioning_writeback_tool",
)
CHALLENGE_CUP_OPERATION_FORBIDDEN_TOOLS = (
    *RESEARCH_FORBIDDEN_TOOLS,
    *SEARCH_DISABLED_TOOLS,
    *CODE_MUTATION_TOOLS,
    *SEARCH_TOOLS,
    *FETCH_TOOLS,
)
KNOWLEDGE_COLLECTION_FACADE_TOOL = "research_knowledge_collection_tool"
# Narrow hypothesis-side knowledge provisioning wrapper over the same facade:
# request/status/preview with advisory, non-blocking semantics. Only the
# experiment planner role may see it; the raw facade stays collector-only.
HYPOTHESIS_KNOWLEDGE_REQUEST_TOOL = "research_knowledge_request_tool"
# Internal provider/writeback tools are never exposed to any fixed role; they are
# explicitly denied below and only reachable through the single facade.
INTERNAL_PROVIDER_TOOLS = (*SEARCH_TOOLS, *FETCH_TOOLS)
INTERNAL_SOURCE_COLLECTION_TOOLS = (
    "source_collection_context_tool",
    "source_collection_stage_writeback_tool",
)


def _unique(values: Any) -> tuple[str, ...]:
    result: list[str] = []
    seen: set[str] = set()
    raw_values = [values] if isinstance(values, str) else list(values or [])
    for item in raw_values:
        value = str(item or "").strip()
        if not value or value in seen:
            continue
        result.append(value)
        seen.add(value)
    return tuple(result)


def role_tool_profile_fingerprint(profile: dict[str, Any]) -> str:
    relevant = {
        key: profile.get(key)
        for key in (
            "profileId",
            "profileVersion",
            "allowedTools",
            "preferredTools",
            "forbiddenTools",
            "readScopes",
            "writeScopes",
            "networkAccess",
            "mutationAccess",
            "maxCallsPerTurn",
        )
    }
    data = json.dumps(relevant, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()[:16]


def _profile(
    profile_id: str,
    *,
    allowed_tools: Any,
    preferred_tools: Any | None = None,
    forbidden_tools: Any = (),
    read_scopes: Any = ("private", "shared"),
    write_scopes: Any = (),
    network_access: str = "controlled",
    mutation_access: str = "none",
    max_calls_per_turn: int = 8,
    role_family: str = "research",
    description: str = "",
) -> dict[str, Any]:
    allowed = _unique(allowed_tools)
    preferred = tuple(tool for tool in _unique(preferred_tools or allowed) if tool in allowed)
    payload = {
        "profileId": str(profile_id or "").strip(),
        "profileVersion": ROLE_TOOL_PROFILE_VERSION,
        "roleFamily": str(role_family or "").strip(),
        "description": str(description or "").strip(),
        "allowedTools": list(allowed),
        "preferredTools": list(preferred),
        "forbiddenTools": list(_unique(forbidden_tools)),
        "readScopes": list(_unique(read_scopes)),
        "writeScopes": list(_unique(write_scopes)),
        "networkAccess": str(network_access or "inherit").strip(),
        "mutationAccess": str(mutation_access or "inherit").strip(),
        "maxCallsPerTurn": max(0, int(max_calls_per_turn or 0)),
    }
    payload["profileFingerprint"] = role_tool_profile_fingerprint(payload)
    return payload


ROLE_TOOL_PROFILES: dict[str, dict[str, Any]] = {
    "ai_search_scope_lead": _profile(
        "ai_search_scope_lead",
        allowed_tools=(
            "agent_message_tool",
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "batch_web_search_tool",
            "paper_search_tool",
            "project_search_tool",
            "news_search_tool",
            "search_summarize_sources_tool",
            "search_memory_tool",
        ),
        preferred_tools=(
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "batch_web_search_tool",
            "paper_search_tool",
            "search_summarize_sources_tool",
            "agent_message_tool",
        ),
        mutation_access="restricted",
        forbidden_tools=(*RESEARCH_FORBIDDEN_TOOLS, *SEARCH_DISABLED_TOOLS),
        description="Coordinate AI search source scope and quality gates without code or knowledge writes.",
    ),
    "global_primary_sources": _profile(
        "global_primary_sources",
        allowed_tools=(
            "agent_message_tool",
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "web_fetch_tool",
            "batch_web_search_tool",
            "paper_search_tool",
            "project_search_tool",
            "search_summarize_sources_tool",
            "search_memory_tool",
        ),
        preferred_tools=(
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "batch_web_search_tool",
            "paper_search_tool",
            "web_fetch_tool",
            "search_summarize_sources_tool",
            "agent_message_tool",
        ),
        mutation_access="restricted",
        forbidden_tools=(*RESEARCH_FORBIDDEN_TOOLS, *SEARCH_DISABLED_TOOLS),
        description="Find global first-party AI sources and verify primary evidence.",
    ),
    "cn_primary_sources": _profile(
        "cn_primary_sources",
        allowed_tools=(
            "agent_message_tool",
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "web_fetch_tool",
            "batch_web_search_tool",
            "project_search_tool",
            "news_search_tool",
            "search_summarize_sources_tool",
            "search_memory_tool",
        ),
        preferred_tools=(
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "batch_web_search_tool",
            "news_search_tool",
            "web_fetch_tool",
            "search_summarize_sources_tool",
            "agent_message_tool",
        ),
        mutation_access="restricted",
        forbidden_tools=(*RESEARCH_FORBIDDEN_TOOLS, *SEARCH_DISABLED_TOOLS),
        description="Find Chinese first-party AI sources and verify entity/source ownership.",
    ),
    "signal_quality_gate": _profile(
        "signal_quality_gate",
        allowed_tools=(
            "agent_message_tool",
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "web_fetch_tool",
            "batch_web_search_tool",
            "paper_search_tool",
            "project_search_tool",
            "news_search_tool",
            "search_summarize_sources_tool",
            "search_memory_tool",
        ),
        preferred_tools=(
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "web_fetch_tool",
            "search_summarize_sources_tool",
            "batch_web_search_tool",
            "agent_message_tool",
        ),
        mutation_access="restricted",
        forbidden_tools=(*RESEARCH_FORBIDDEN_TOOLS, *SEARCH_DISABLED_TOOLS),
        description="Review AI search signals and reject low-quality or non-primary evidence.",
    ),
    "research_source_default": _profile(
        "research_source_default",
        allowed_tools=(
            "agent_message_tool",
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "web_fetch_tool",
            *SEARCH_TOOLS,
            "search_memory_tool",
        ),
        preferred_tools=(
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "batch_web_search_tool",
            "paper_search_tool",
            "search_summarize_sources_tool",
            "agent_message_tool",
        ),
        forbidden_tools=(*RESEARCH_FORBIDDEN_TOOLS, *SEARCH_DISABLED_TOOLS),
    ),
    "research_role_default": _profile(
        "research_role_default",
        allowed_tools=(
            "agent_message_tool",
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "batch_web_search_tool",
            "paper_search_tool",
            "web_fetch_tool",
            "search_summarize_sources_tool",
        ),
        preferred_tools=(
            "unified_memory_search_tool",
            "agent_message_tool",
            "batch_web_search_tool",
            "paper_search_tool",
            "web_fetch_tool",
            "research_knowledge_query_tool",
        ),
        forbidden_tools=(*RESEARCH_FORBIDDEN_TOOLS, *SEARCH_DISABLED_TOOLS),
    ),
    "source_finder": _profile(
        "source_finder",
        allowed_tools=(*RESEARCH_STAGE_TOOLS, *SEARCH_TOOLS, *FETCH_TOOLS, "github_project_library_clone_tool"),
        preferred_tools=(
            "task_list_tool",
            "task_create_tool",
            "task_update_tool",
            "source_collection_context_tool",
            "source_collection_stage_writeback_tool",
            "unified_memory_search_tool",
            "github_project_library_search_tool",
            "batch_web_search_tool",
            "paper_search_tool",
            "project_search_tool",
            "search_summarize_sources_tool",
            "web_fetch_tool",
            "agent_message_tool",
        ),
        forbidden_tools=(*RESEARCH_FORBIDDEN_TOOLS, *CODE_MUTATION_TOOLS, *SEARCH_DISABLED_TOOLS),
        write_scopes=("private", "team_workflow_ledger"),
        mutation_access="restricted",
        max_calls_per_turn=32,
        description="Find, fetch, download, and register traceable source records for a source collection run.",
    ),
    "source_extractor": _profile(
        "source_extractor",
        allowed_tools=(*RESEARCH_STAGE_TOOLS, *FETCH_TOOLS, "search_summarize_sources_tool"),
        preferred_tools=(
            "task_list_tool",
            "task_create_tool",
            "task_update_tool",
            "source_collection_context_tool",
            "source_collection_stage_writeback_tool",
            "unified_memory_search_tool",
            "web_fetch_tool",
            "search_summarize_sources_tool",
            "research_knowledge_query_tool",
            "agent_message_tool",
        ),
        forbidden_tools=(
            *RESEARCH_FORBIDDEN_TOOLS,
            *CODE_MUTATION_TOOLS,
            "batch_web_search_tool",
            "paper_search_tool",
            "project_search_tool",
            "news_search_tool",
            *SEARCH_DISABLED_TOOLS,
        ),
        write_scopes=("private", "team_workflow_ledger"),
        mutation_access="restricted",
        max_calls_per_turn=32,
        description="Extract useful source content and make source-quality decisions in one pass.",
    ),
    "source_relation_mapper": _profile(
        "source_relation_mapper",
        allowed_tools=RESEARCH_STAGE_TOOLS,
        preferred_tools=(
            "task_list_tool",
            "task_create_tool",
            "task_update_tool",
            "source_collection_context_tool",
            "source_collection_stage_writeback_tool",
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "agent_message_tool",
        ),
        forbidden_tools=(
            *RESEARCH_FORBIDDEN_TOOLS,
            *CODE_MUTATION_TOOLS,
            *SEARCH_TOOLS,
            *FETCH_TOOLS,
            *SEARCH_DISABLED_TOOLS,
        ),
        write_scopes=("private", "team_workflow_ledger"),
        network_access="none",
        mutation_access="restricted",
        max_calls_per_turn=32,
        description="Build candidate-only topic, source, and evidence relationships without writing the official graph.",
    ),
    "source_ingestor": _profile(
        "source_ingestor",
        allowed_tools=(
            "agent_message_tool",
            "task_list_tool",
            "task_create_tool",
            "task_update_tool",
            "source_collection_context_tool",
            "source_collection_stage_writeback_tool",
            "unified_memory_search_tool",
            *KNOWLEDGE_INGESTION_TOOLS,
        ),
        preferred_tools=(
            "task_list_tool",
            "task_create_tool",
            "task_update_tool",
            "source_collection_context_tool",
            "source_collection_stage_writeback_tool",
            "unified_memory_search_tool",
            "knowledge_governance_tasks_tool",
            "knowledge_operations_health_tool",
            "knowledge_governance_plan_tool",
            "knowledge_proposal_tool",
            "knowledge_ingestion_tool",
        ),
        forbidden_tools=(*CODE_MUTATION_TOOLS, *SEARCH_TOOLS, *FETCH_TOOLS, *SEARCH_DISABLED_TOOLS),
        write_scopes=("private", "team_workflow_ledger"),
        network_access="none",
        mutation_access="restricted",
        max_calls_per_turn=32,
        role_family="knowledge",
        description="Perform governed final source review and formal Team Knowledge ingestion.",
    ),
    "challenge_cup_search": _profile(
        "challenge_cup_search",
        allowed_tools=(
            *RESEARCH_STAGE_TOOLS,
            *SEARCH_TOOLS,
            *FETCH_TOOLS,
            "challenge_cup_experiment_writeback_tool",
        ),
        preferred_tools=(
            "source_collection_context_tool",
            "batch_web_search_tool",
            "paper_search_tool",
            "project_search_tool",
            "search_summarize_sources_tool",
            "web_fetch_tool",
            "source_collection_stage_writeback_tool",
            "challenge_cup_experiment_writeback_tool",
            "agent_message_tool",
        ),
        forbidden_tools=(
            *KNOWLEDGE_STEWARD_TOOLS,
            *CODE_MUTATION_TOOLS,
            *SEARCH_DISABLED_TOOLS,
            HYPOTHESIS_KNOWLEDGE_REQUEST_TOOL,
            "challenge_cup_experiment_context_tool",
            "challenge_cup_iteration_context_tool",
            "challenge_cup_iteration_writeback_tool",
            "challenge_cup_versioning_context_tool",
            "challenge_cup_versioning_writeback_tool",
        ),
        write_scopes=("private", "team_workflow_ledger"),
        network_access="controlled",
        mutation_access="restricted",
        max_calls_per_turn=32,
        description="Turn knowledge gaps into traceable searches and register valid and invalid sources.",
    ),
    "challenge_cup_extractor": _profile(
        "challenge_cup_extractor",
        allowed_tools=(
            "agent_message_tool",
            "task_list_tool",
            "task_create_tool",
            "task_update_tool",
            "source_collection_context_tool",
            "source_collection_stage_writeback_tool",
            "search_summarize_sources_tool",
            # Evidence remediation contracts require the extractor to attempt
            # fetching existing DOI/URL locators and record honest fetched/
            # failed results; discovery search stays forbidden, same contract
            # as the source_extractor alias this role consolidated from.
            "web_fetch_tool",
        ),
        preferred_tools=(
            "source_collection_context_tool",
            "search_summarize_sources_tool",
            "source_collection_stage_writeback_tool",
            "agent_message_tool",
        ),
        forbidden_tools=(
            *KNOWLEDGE_STEWARD_TOOLS,
            *CODE_MUTATION_TOOLS,
            *SEARCH_DISCOVERY_TOOLS,
            *SEARCH_DISABLED_TOOLS,
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            HYPOTHESIS_KNOWLEDGE_REQUEST_TOOL,
            *CHALLENGE_CUP_LEDGER_SURFACE_TOOLS,
        ),
        write_scopes=("private", "team_workflow_ledger"),
        network_access="controlled",
        mutation_access="restricted",
        max_calls_per_turn=32,
        description="Extract locatable evidence, limitations, and counter-evidence from sources already registered and cached by search.",
    ),
    "challenge_cup_knowledge_manager": _profile(
        "challenge_cup_knowledge_manager",
        allowed_tools=(
            "agent_message_tool",
            "task_list_tool",
            "task_create_tool",
            "task_update_tool",
            "source_collection_context_tool",
            "source_collection_stage_writeback_tool",
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            *KNOWLEDGE_INGESTION_TOOLS,
        ),
        preferred_tools=(
            "source_collection_context_tool",
            "source_collection_stage_writeback_tool",
            "unified_memory_search_tool",
            "knowledge_governance_tasks_tool",
            "knowledge_governance_plan_tool",
            "knowledge_proposal_tool",
            "knowledge_ingestion_tool",
            "agent_message_tool",
        ),
        forbidden_tools=(
            *CODE_MUTATION_TOOLS,
            *SEARCH_TOOLS,
            *FETCH_TOOLS,
            *SEARCH_DISABLED_TOOLS,
            HYPOTHESIS_KNOWLEDGE_REQUEST_TOOL,
            *CHALLENGE_CUP_LEDGER_SURFACE_TOOLS,
        ),
        write_scopes=("private", "team_workflow_ledger"),
        network_access="none",
        mutation_access="restricted",
        max_calls_per_turn=32,
        role_family="knowledge",
        description="Govern evidence relationships, lineage, scopes, and controlled promotion into formal Team Knowledge.",
    ),
    "challenge_cup_execution_steward": _profile(
        "challenge_cup_execution_steward",
        allowed_tools=CHALLENGE_CUP_EXPERIMENT_TOOLS,
        preferred_tools=(
            "challenge_cup_experiment_context_tool",
            "challenge_cup_experiment_writeback_tool",
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "agent_message_tool",
        ),
        forbidden_tools=(
            *KNOWLEDGE_STEWARD_TOOLS,
            *CODE_MUTATION_TOOLS,
            *SEARCH_TOOLS,
            *FETCH_TOOLS,
            *SEARCH_DISABLED_TOOLS,
            HYPOTHESIS_KNOWLEDGE_REQUEST_TOOL,
            KNOWLEDGE_COLLECTION_FACADE_TOOL,
            *INTERNAL_SOURCE_COLLECTION_TOOLS,
            "challenge_cup_iteration_context_tool",
            "challenge_cup_iteration_writeback_tool",
            "challenge_cup_versioning_context_tool",
            "challenge_cup_versioning_writeback_tool",
        ),
        write_scopes=("team_workflow_ledger",),
        network_access="none",
        mutation_access="restricted",
        max_calls_per_turn=8,
        description="Submit frozen protocol records and register immutable run artifact locators without invoking runners.",
    ),
    "challenge_cup_experiment_revision": _profile(
        "challenge_cup_experiment_revision",
        allowed_tools=(
            *CHALLENGE_CUP_EXPERIMENT_TOOLS,
            *CHALLENGE_CUP_ITERATION_TOOLS,
            HYPOTHESIS_KNOWLEDGE_REQUEST_TOOL,
        ),
        preferred_tools=(
            "challenge_cup_experiment_context_tool",
            "challenge_cup_experiment_writeback_tool",
            "challenge_cup_iteration_context_tool",
            "challenge_cup_iteration_writeback_tool",
            HYPOTHESIS_KNOWLEDGE_REQUEST_TOOL,
            "unified_memory_search_tool",
            "agent_message_tool",
        ),
        forbidden_tools=(
            *KNOWLEDGE_STEWARD_TOOLS,
            *CODE_MUTATION_TOOLS,
            *SEARCH_TOOLS,
            *FETCH_TOOLS,
            *SEARCH_DISABLED_TOOLS,
            KNOWLEDGE_COLLECTION_FACADE_TOOL,
            *INTERNAL_SOURCE_COLLECTION_TOOLS,
            "challenge_cup_versioning_context_tool",
            "challenge_cup_versioning_writeback_tool",
        ),
        write_scopes=("team_workflow_ledger",),
        network_access="none",
        mutation_access="restricted",
        max_calls_per_turn=16,
        description="Generate and revise hypotheses, protocols, iteration proposals, and stop recommendations without real execution.",
    ),
    "challenge_cup_evaluator": _profile(
        "challenge_cup_evaluator",
        allowed_tools=(
            *CHALLENGE_CUP_EXPERIMENT_TOOLS,
            *CHALLENGE_CUP_ITERATION_TOOLS,
        ),
        preferred_tools=(
            "challenge_cup_experiment_context_tool",
            "challenge_cup_iteration_context_tool",
            "challenge_cup_experiment_writeback_tool",
            "challenge_cup_iteration_writeback_tool",
            "unified_memory_search_tool",
            "agent_message_tool",
        ),
        forbidden_tools=(
            *KNOWLEDGE_STEWARD_TOOLS,
            *CODE_MUTATION_TOOLS,
            *SEARCH_TOOLS,
            *FETCH_TOOLS,
            *SEARCH_DISABLED_TOOLS,
            HYPOTHESIS_KNOWLEDGE_REQUEST_TOOL,
            KNOWLEDGE_COLLECTION_FACADE_TOOL,
            *INTERNAL_SOURCE_COLLECTION_TOOLS,
            "challenge_cup_versioning_context_tool",
            "challenge_cup_versioning_writeback_tool",
        ),
        write_scopes=("team_workflow_ledger",),
        network_access="none",
        mutation_access="restricted",
        max_calls_per_turn=12,
        description="Independently review protocol, metrics, robustness, negative results, and claim boundaries.",
    ),
    "challenge_cup_coordinator": _profile(
        "challenge_cup_coordinator",
        allowed_tools=(
            "agent_message_tool",
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "source_collection_context_tool",
            "challenge_cup_experiment_context_tool",
            "challenge_cup_iteration_context_tool",
            "challenge_cup_versioning_context_tool",
        ),
        preferred_tools=(
            "agent_message_tool",
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "source_collection_context_tool",
            "challenge_cup_experiment_context_tool",
            "challenge_cup_iteration_context_tool",
            "challenge_cup_versioning_context_tool",
        ),
        forbidden_tools=CHALLENGE_CUP_OPERATION_FORBIDDEN_TOOLS,
        network_access="none",
        mutation_access="restricted",
        description="Coordinate Challenge Cup stages with read-only context tools and Agent messaging.",
    ),
    "challenge_cup_experiment_planner": _profile(
        "challenge_cup_experiment_planner",
        allowed_tools=(*CHALLENGE_CUP_EXPERIMENT_TOOLS, HYPOTHESIS_KNOWLEDGE_REQUEST_TOOL),
        preferred_tools=(
            "challenge_cup_experiment_context_tool",
            "challenge_cup_experiment_writeback_tool",
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "research_knowledge_request_tool",
            "agent_message_tool",
        ),
        forbidden_tools=CHALLENGE_CUP_OPERATION_FORBIDDEN_TOOLS,
        write_scopes=("team_workflow_ledger",),
        network_access="none",
        mutation_access="restricted",
        max_calls_per_turn=8,
    ),
    "challenge_cup_experiment_ledger": _profile(
        "challenge_cup_experiment_ledger",
        allowed_tools=CHALLENGE_CUP_EXPERIMENT_TOOLS,
        preferred_tools=(
            "challenge_cup_experiment_context_tool",
            "challenge_cup_experiment_writeback_tool",
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "agent_message_tool",
        ),
        forbidden_tools=(*CHALLENGE_CUP_OPERATION_FORBIDDEN_TOOLS, HYPOTHESIS_KNOWLEDGE_REQUEST_TOOL),
        write_scopes=("team_workflow_ledger",),
        network_access="none",
        mutation_access="restricted",
        max_calls_per_turn=8,
    ),
    "challenge_cup_iteration_planner": _profile(
        "challenge_cup_iteration_planner",
        allowed_tools=(*CHALLENGE_CUP_ITERATION_TOOLS, "challenge_cup_experiment_context_tool"),
        preferred_tools=(
            "challenge_cup_iteration_context_tool",
            "challenge_cup_iteration_writeback_tool",
            "challenge_cup_experiment_context_tool",
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "agent_message_tool",
        ),
        forbidden_tools=(*CHALLENGE_CUP_OPERATION_FORBIDDEN_TOOLS, HYPOTHESIS_KNOWLEDGE_REQUEST_TOOL),
        write_scopes=("team_workflow_ledger",),
        network_access="none",
        mutation_access="restricted",
        max_calls_per_turn=8,
    ),
    "challenge_cup_versioning": _profile(
        "challenge_cup_versioning",
        allowed_tools=(*CHALLENGE_CUP_VERSIONING_TOOLS, "challenge_cup_iteration_context_tool"),
        preferred_tools=(
            "challenge_cup_versioning_context_tool",
            "challenge_cup_versioning_writeback_tool",
            "challenge_cup_iteration_context_tool",
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "agent_message_tool",
        ),
        forbidden_tools=(*CHALLENGE_CUP_OPERATION_FORBIDDEN_TOOLS, HYPOTHESIS_KNOWLEDGE_REQUEST_TOOL),
        write_scopes=("team_workflow_ledger",),
        network_access="none",
        mutation_access="restricted",
        max_calls_per_turn=8,
    ),
    "research_knowledge_collector": _profile(
        "research_knowledge_collector",
        allowed_tools=(KNOWLEDGE_COLLECTION_FACADE_TOOL,),
        forbidden_tools=(
            *CHALLENGE_CUP_OPERATION_FORBIDDEN_TOOLS,
            *INTERNAL_SOURCE_COLLECTION_TOOLS,
            HYPOTHESIS_KNOWLEDGE_REQUEST_TOOL,
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "challenge_cup_experiment_context_tool",
            "challenge_cup_experiment_writeback_tool",
            "challenge_cup_iteration_context_tool",
            "challenge_cup_iteration_writeback_tool",
            "challenge_cup_versioning_context_tool",
            "challenge_cup_versioning_writeback_tool",
        ),
        network_access="none",
        mutation_access="restricted",
        max_calls_per_turn=16,
        role_family="knowledge_collection",
        description="D03 stage-1 knowledge collection through the single research_knowledge_collection_tool facade only.",
    ),
    "research_paper_reader": _profile(
        "research_paper_reader",
        allowed_tools=(
            "agent_message_tool",
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "web_fetch_tool",
            "batch_web_search_tool",
            "paper_search_tool",
            "search_summarize_sources_tool",
        ),
        preferred_tools=(
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "paper_search_tool",
            "web_fetch_tool",
            "search_summarize_sources_tool",
            "agent_message_tool",
        ),
        forbidden_tools=(*RESEARCH_FORBIDDEN_TOOLS, *SEARCH_DISABLED_TOOLS),
    ),
    "knowledge_steward": _profile(
        "knowledge_steward",
        allowed_tools=(
            "agent_message_tool",
            "source_collection_context_tool",
            "source_collection_stage_writeback_tool",
            "knowledge_stage_session_attachment_tool",
            "skill_library_search_tool",
            "github_project_library_search_tool",
            "unified_memory_search_tool",
            "read_knowledge_item_tool",
            *KNOWLEDGE_STEWARD_TOOLS,
        ),
        preferred_tools=(
            "source_collection_context_tool",
            "source_collection_stage_writeback_tool",
            "knowledge_governance_tasks_tool",
            "knowledge_operations_health_tool",
            "knowledge_governance_plan_tool",
            "knowledge_steward_workbench_tool",
            "knowledge_steward_recommendations_tool",
            "skill_library_search_tool",
            "github_project_library_search_tool",
            "unified_memory_search_tool",
            "read_knowledge_item_tool",
            "knowledge_rating_suggestion_tool",
        ),
        forbidden_tools=SEARCH_DISABLED_TOOLS,
        write_scopes=("private",),
        network_access="none",
        mutation_access="restricted",
        max_calls_per_turn=12,
        role_family="knowledge",
    ),
    "research_org_ceo": _profile(
        "research_org_ceo",
        allowed_tools=(*RESEARCH_GOVERNANCE_TOOLS, "batch_web_search_tool", "paper_search_tool", "web_fetch_tool"),
        preferred_tools=("agent_message_tool", "research_agent_creation_proposal_tool", "research_proposal_apply_tool"),
        forbidden_tools=(*FORMAL_KNOWLEDGE_WRITE_TOOLS, *SEARCH_DISABLED_TOOLS),
        mutation_access="restricted",
        role_family="research_governance",
    ),
    "research_org_organization_advisor": _profile(
        "research_org_organization_advisor",
        allowed_tools=(
            "agent_message_tool",
            "agent_tool_permission_request_tool",
            "research_agent_creation_proposal_tool",
            "research_communication_edge_proposal_tool",
            "research_proposal_apply_tool",
            "batch_web_search_tool",
            "paper_search_tool",
            "web_fetch_tool",
        ),
        preferred_tools=("agent_message_tool", "research_agent_creation_proposal_tool", "research_communication_edge_proposal_tool"),
        forbidden_tools=(*FORMAL_KNOWLEDGE_WRITE_TOOLS, *SEARCH_DISABLED_TOOLS),
        mutation_access="restricted",
        role_family="research_governance",
    ),
    "research_org_capability_steward": _profile(
        "research_org_capability_steward",
        allowed_tools=(
            "agent_message_tool",
            "agent_tool_permission_request_tool",
            "research_agent_creation_proposal_tool",
            "research_communication_edge_proposal_tool",
            "research_proposal_apply_tool",
            "batch_web_search_tool",
            "paper_search_tool",
            "web_fetch_tool",
            "read_memory_tool",
            "get_memory_summary_tool",
            "search_memory_tool",
            "read_dynamic_prompt_tool",
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
        ),
        preferred_tools=("agent_message_tool", "agent_tool_permission_request_tool", "unified_memory_search_tool", "research_knowledge_query_tool"),
        forbidden_tools=(*FORMAL_KNOWLEDGE_WRITE_TOOLS, *SEARCH_DISABLED_TOOLS),
        mutation_access="restricted",
        role_family="research_governance",
    ),
}

RESEARCH_SOURCE_ROLE_KEYS = {
    "source_finder",
    "source_extractor",
    "source_relation_mapper",
    "source_ingestor",
}
AI_SEARCH_ROLE_PROMPT_TEMPLATE_IDS = {
    "ai_search_scope_lead": "prompt-ai-search-scope-lead",
    "global_primary_sources": "prompt-ai-search-global-primary-sources",
    "cn_primary_sources": "prompt-ai-search-cn-primary-sources",
    "signal_quality_gate": "prompt-ai-search-signal-quality-gate",
}
CHALLENGE_CUP_ROLE_PROMPT_TEMPLATE_IDS = {
    "challenge_cup_coordinator": "prompt-challenge-cup-coordinator",
    "challenge_cup_search": "prompt-challenge-cup-search",
    "challenge_cup_extractor": "prompt-challenge-cup-extractor",
    "challenge_cup_knowledge_manager": "prompt-challenge-cup-knowledge-manager",
    "challenge_cup_execution_steward": "prompt-challenge-cup-execution-steward",
    "challenge_cup_experiment_revision": "prompt-challenge-cup-experiment-revision",
    "challenge_cup_evaluator": "prompt-challenge-cup-evaluator",
    "source_finder": "prompt-source-finder",
    "source_extractor": "prompt-source-extractor",
    "source_relation_mapper": "prompt-source-relation-mapper",
    "source_ingestor": "prompt-source-ingestor",
    "challenge_cup_experiment_planner": "prompt-challenge-cup-experiment-planner",
    "challenge_cup_experiment_ledger": "prompt-challenge-cup-experiment-ledger",
    "challenge_cup_iteration_planner": "prompt-challenge-cup-iteration-planner",
    "challenge_cup_versioning": "prompt-challenge-cup-versioning",
}
KNOWLEDGE_EXPANSION_ROLE_PROMPT_TEMPLATE_IDS = {
    "source_finder": "prompt-source-finder",
    "source_extractor": "prompt-source-extractor",
    "source_relation_mapper": "prompt-source-relation-mapper",
    "source_ingestor": "prompt-source-ingestor",
    "knowledge_steward": "prompt-knowledge-steward",
}
RESEARCH_ORG_ROLE_PROMPT_TEMPLATE_IDS = {
    "ceo": "prompt-research-ceo",
    "organization_advisor": "prompt-research-organization-advisor",
    "capability_steward": "prompt-research-capability-steward",
}
ROLE_PROMPT_TEMPLATE_IDS = {
    **AI_SEARCH_ROLE_PROMPT_TEMPLATE_IDS,
    **CHALLENGE_CUP_ROLE_PROMPT_TEMPLATE_IDS,
    **KNOWLEDGE_EXPANSION_ROLE_PROMPT_TEMPLATE_IDS,
    "knowledge_steward": "prompt-knowledge-steward",
}
DEFAULT_RESEARCH_TOOL_PROFILE_IDS = {
    "research_source_default",
    "research_role_default",
}

# ============================================================================
# RoleCapabilityContract
# ============================================================================
# Each fixed role binds its prompt responsibility to an explicit allow/deny tool
# set.  Internal provider/writeback tools are never exposed directly; the D03
# stage-1 collection role sees exactly the single facade tool.
# ============================================================================

ROLE_CAPABILITY_CONTRACT_VERSION = 2

ROLE_CAPABILITY_CONTRACTS: dict[str, dict[str, Any]] = {
    "challenge_cup_search": {
        "roleKey": "challenge_cup_search",
        "promptTemplateId": "prompt-challenge-cup-search",
        "promptResponsibility": "搜索：把知识缺口转为可追溯检索计划，登记有效与无效来源；只允许受控联网，不做提炼、知识入库、实验或代码执行。",
        "allowedTools": tuple(ROLE_TOOL_PROFILES["challenge_cup_search"]["allowedTools"]),
        "deniedTools": tuple(ROLE_TOOL_PROFILES["challenge_cup_search"]["forbiddenTools"]),
        "networkAccess": "controlled",
        "mutationAccess": "restricted",
        "writesFormalKnowledge": False,
        "singleVisibleInterface": False,
    },
    "challenge_cup_extractor": {
        "roleKey": "challenge_cup_extractor",
        "promptTemplateId": "prompt-challenge-cup-extractor",
        "promptResponsibility": "提炼：仅从搜索 Agent 已登记、下载或缓存的来源提取可定位证据、限制与反证；仅可为证据补救契约抓取既有 DOI/URL 定位符，不搜索发现、不写正式知识、不执行代码。",
        "allowedTools": tuple(ROLE_TOOL_PROFILES["challenge_cup_extractor"]["allowedTools"]),
        "deniedTools": tuple(ROLE_TOOL_PROFILES["challenge_cup_extractor"]["forbiddenTools"]),
        "networkAccess": "controlled",
        "mutationAccess": "restricted",
        "writesFormalKnowledge": False,
        "singleVisibleInterface": False,
    },
    "challenge_cup_knowledge_manager": {
        "roleKey": "challenge_cup_knowledge_manager",
        "promptTemplateId": "prompt-challenge-cup-knowledge-manager",
        "promptResponsibility": "知识管理：治理证据关系、作用域和 lineage，并通过正式提案/摄取治理候选提升；不联网搜索、不执行代码或实验。",
        "allowedTools": tuple(ROLE_TOOL_PROFILES["challenge_cup_knowledge_manager"]["allowedTools"]),
        "deniedTools": tuple(ROLE_TOOL_PROFILES["challenge_cup_knowledge_manager"]["forbiddenTools"]),
        "networkAccess": "none",
        "mutationAccess": "restricted",
        "writesFormalKnowledge": True,
        "singleVisibleInterface": False,
    },
    "challenge_cup_execution_steward": {
        "roleKey": "challenge_cup_execution_steward",
        "promptTemplateId": "prompt-challenge-cup-execution-steward",
        "promptResponsibility": "执行：提交冻结协议并登记受控运行状态与不可变 artifact locator；只写实验账本，不直接调用 runner、Shell、代码或网络工具。",
        "allowedTools": tuple(ROLE_TOOL_PROFILES["challenge_cup_execution_steward"]["allowedTools"]),
        "deniedTools": tuple(ROLE_TOOL_PROFILES["challenge_cup_execution_steward"]["forbiddenTools"]),
        "networkAccess": "none",
        "mutationAccess": "restricted",
        "writesFormalKnowledge": False,
        "singleVisibleInterface": False,
    },
    "challenge_cup_experiment_revision": {
        "roleKey": "challenge_cup_experiment_revision",
        "promptTemplateId": "prompt-challenge-cup-experiment-revision",
        "promptResponsibility": "实验修订：生成与修订假说、协议、迭代提案和停止建议；只写实验/迭代账本，可请求知识补给但不真实执行或正式入库。",
        "allowedTools": tuple(ROLE_TOOL_PROFILES["challenge_cup_experiment_revision"]["allowedTools"]),
        "deniedTools": tuple(ROLE_TOOL_PROFILES["challenge_cup_experiment_revision"]["forbiddenTools"]),
        "networkAccess": "none",
        "mutationAccess": "restricted",
        "writesFormalKnowledge": False,
        "singleVisibleInterface": False,
    },
    "challenge_cup_evaluator": {
        "roleKey": "challenge_cup_evaluator",
        "promptTemplateId": "prompt-challenge-cup-evaluator",
        "promptResponsibility": "评估：独立审查协议、指标、稳健性、负结果和主张边界；只读评审上下文并写必要评估记录，不搜索、不入库、不改版本。",
        "allowedTools": tuple(ROLE_TOOL_PROFILES["challenge_cup_evaluator"]["allowedTools"]),
        "deniedTools": tuple(ROLE_TOOL_PROFILES["challenge_cup_evaluator"]["forbiddenTools"]),
        "networkAccess": "none",
        "mutationAccess": "restricted",
        "writesFormalKnowledge": False,
        "singleVisibleInterface": False,
    },
    "research_knowledge_collector": {
        "roleKey": "research_knowledge_collector",
        "promptTemplateId": "",
        "promptResponsibility": (
            "D03 阶段一知识搜集：校验研究范围与搜索信封，通过唯一接口 "
            "research_knowledge_collection_tool 复用现有 source collection 状态并"
            "返回提炼摘要/状态/locator；绝不执行联网检索、绝不写正式知识、绝不调用"
            "内部 provider/writeback 工具。"
        ),
        "allowedTools": (KNOWLEDGE_COLLECTION_FACADE_TOOL,),
        "deniedTools": (
            *INTERNAL_PROVIDER_TOOLS,
            *INTERNAL_SOURCE_COLLECTION_TOOLS,
            *KNOWLEDGE_STEWARD_TOOLS,
            HYPOTHESIS_KNOWLEDGE_REQUEST_TOOL,
            "unified_memory_search_tool",
            "research_knowledge_query_tool",
            "challenge_cup_experiment_context_tool",
            "challenge_cup_experiment_writeback_tool",
            "challenge_cup_iteration_context_tool",
            "challenge_cup_iteration_writeback_tool",
            "challenge_cup_versioning_context_tool",
            "challenge_cup_versioning_writeback_tool",
        ),
        "networkAccess": "none",
        "mutationAccess": "restricted",
        "writesFormalKnowledge": False,
        "singleVisibleInterface": True,
    },
    "challenge_cup_experiment_planner": {
        "roleKey": "challenge_cup_experiment_planner",
        "promptTemplateId": "prompt-challenge-cup-experiment-planner",
        "promptResponsibility": (
            "实验修订：基于已审资料修订实验计划与协议；只见实验账本上下文/回写最小工具与"
            "假说侧知识请求工具（advisory、不阻断、不作为正式证据），不直接接触知识搜集 "
            "facade，不执行训练或联网检索。"
        ),
        "allowedTools": (*CHALLENGE_CUP_EXPERIMENT_TOOLS, HYPOTHESIS_KNOWLEDGE_REQUEST_TOOL),
        "deniedTools": (
            *CHALLENGE_CUP_OPERATION_FORBIDDEN_TOOLS,
            KNOWLEDGE_COLLECTION_FACADE_TOOL,
            *INTERNAL_SOURCE_COLLECTION_TOOLS,
            "challenge_cup_iteration_writeback_tool",
            "challenge_cup_versioning_writeback_tool",
        ),
        "networkAccess": "none",
        "mutationAccess": "restricted",
        "writesFormalKnowledge": False,
        "singleVisibleInterface": False,
    },
    "challenge_cup_experiment_ledger": {
        "roleKey": "challenge_cup_experiment_ledger",
        "promptTemplateId": "prompt-challenge-cup-experiment-ledger",
        "promptResponsibility": (
            "实验执行：登记实验执行证据（baseline/smoke/full-run）与入库申请；只见实验账本"
            "最小工具，不接触知识搜集 facade 与假说侧知识请求工具，不执行训练或联网检索。"
        ),
        "allowedTools": CHALLENGE_CUP_EXPERIMENT_TOOLS,
        "deniedTools": (
            *CHALLENGE_CUP_OPERATION_FORBIDDEN_TOOLS,
            KNOWLEDGE_COLLECTION_FACADE_TOOL,
            HYPOTHESIS_KNOWLEDGE_REQUEST_TOOL,
            *INTERNAL_SOURCE_COLLECTION_TOOLS,
            "challenge_cup_iteration_writeback_tool",
            "challenge_cup_versioning_writeback_tool",
        ),
        "networkAccess": "none",
        "mutationAccess": "restricted",
        "writesFormalKnowledge": False,
        "singleVisibleInterface": False,
    },
    "challenge_cup_iteration_planner": {
        "roleKey": "challenge_cup_iteration_planner",
        "promptTemplateId": "prompt-challenge-cup-iteration-planner",
        "promptResponsibility": (
            "实验评估：基于证据记录 Research Loop 决策与迭代规划；只见迭代/实验上下文最小"
            "工具，不接触知识搜集 facade 与假说侧知识请求工具，不执行训练或联网检索。"
        ),
        "allowedTools": (*CHALLENGE_CUP_ITERATION_TOOLS, "challenge_cup_experiment_context_tool"),
        "deniedTools": (
            *CHALLENGE_CUP_OPERATION_FORBIDDEN_TOOLS,
            KNOWLEDGE_COLLECTION_FACADE_TOOL,
            HYPOTHESIS_KNOWLEDGE_REQUEST_TOOL,
            *INTERNAL_SOURCE_COLLECTION_TOOLS,
            "challenge_cup_experiment_writeback_tool",
            "challenge_cup_versioning_writeback_tool",
        ),
        "networkAccess": "none",
        "mutationAccess": "restricted",
        "writesFormalKnowledge": False,
        "singleVisibleInterface": False,
    },
    "challenge_cup_versioning": {
        "roleKey": "challenge_cup_versioning",
        "promptTemplateId": "prompt-challenge-cup-versioning",
        "promptResponsibility": (
            "候选版本治理：登记候选版本历史与关系；只见版本/迭代上下文最小工具，"
            "不接触知识搜集 facade 与假说侧知识请求工具，不执行训练或联网检索。"
        ),
        "allowedTools": (*CHALLENGE_CUP_VERSIONING_TOOLS, "challenge_cup_iteration_context_tool"),
        "deniedTools": (
            *CHALLENGE_CUP_OPERATION_FORBIDDEN_TOOLS,
            KNOWLEDGE_COLLECTION_FACADE_TOOL,
            HYPOTHESIS_KNOWLEDGE_REQUEST_TOOL,
            *INTERNAL_SOURCE_COLLECTION_TOOLS,
            "challenge_cup_experiment_writeback_tool",
            "challenge_cup_iteration_writeback_tool",
        ),
        "networkAccess": "none",
        "mutationAccess": "restricted",
        "writesFormalKnowledge": False,
        "singleVisibleInterface": False,
    },
}

ALL_INTERNAL_PROVIDER_WRITEBACK_TOOLS = tuple(
    sorted(
        set(INTERNAL_PROVIDER_TOOLS)
        | set(INTERNAL_SOURCE_COLLECTION_TOOLS)
        | set(FORMAL_KNOWLEDGE_WRITE_TOOLS)
    )
)


def role_capability_contract_for_role(role_key: str) -> dict[str, Any] | None:
    normalized_role = normalize_role_key(role_key)
    contract = ROLE_CAPABILITY_CONTRACTS.get(normalized_role)
    return dict(contract) if isinstance(contract, dict) else None


def role_capability_contract_allows(role_key: str, tool_name: str) -> bool:
    contract = role_capability_contract_for_role(role_key)
    if not contract:
        return False
    normalized_tool = str(tool_name or "").strip()
    return normalized_tool in set(contract["allowedTools"])


def role_capability_contract_denies(role_key: str, tool_name: str) -> bool:
    contract = role_capability_contract_for_role(role_key)
    if not contract:
        return False
    normalized_tool = str(tool_name or "").strip()
    return normalized_tool in set(contract["deniedTools"])


def role_capability_contract_snapshot() -> list[dict[str, Any]]:
    """Deterministic snapshot of role/prompt-responsibility/allow-deny bindings."""
    snapshot: list[dict[str, Any]] = []
    for contract in ROLE_CAPABILITY_CONTRACTS.values():
        snapshot.append(
            {
                "roleKey": contract["roleKey"],
                "promptTemplateId": contract["promptTemplateId"],
                "promptResponsibility": contract["promptResponsibility"],
                "allowedTools": sorted(contract["allowedTools"]),
                "deniedTools": sorted(contract["deniedTools"]),
                "networkAccess": contract["networkAccess"],
                "mutationAccess": contract["mutationAccess"],
                "writesFormalKnowledge": contract["writesFormalKnowledge"],
                "singleVisibleInterface": contract["singleVisibleInterface"],
            }
        )
    snapshot.sort(key=lambda item: item["roleKey"])
    return snapshot


def role_capability_contract_fingerprint() -> str:
    """Stable fingerprint for the RoleCapabilityContract snapshot."""
    from core.research.workflow.contracts import sha256_hex

    return sha256_hex(
        {
            "contractVersion": ROLE_CAPABILITY_CONTRACT_VERSION,
            "contracts": role_capability_contract_snapshot(),
        }
    )


def normalize_role_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", str(value or "").strip().lower()).strip("_")


def get_role_tool_profile(profile_id: str) -> dict[str, Any] | None:
    profile = ROLE_TOOL_PROFILES.get(str(profile_id or "").strip())
    return dict(profile) if isinstance(profile, dict) else None


def role_tool_profile_for_role(role_key: str, *, primary_mode: str = "", metadata: dict[str, Any] | None = None) -> dict[str, Any] | None:
    normalized_role = normalize_role_key(role_key)
    normalized_mode = normalize_role_key(primary_mode)
    raw_metadata = metadata if isinstance(metadata, dict) else {}
    research_org_role = normalize_role_key(raw_metadata.get("researchOrgRole") or raw_metadata.get("systemRole") or "")
    if normalized_role == "knowledge_steward" or research_org_role == "knowledge_steward":
        return get_role_tool_profile("knowledge_steward")
    if research_org_role in {"ceo", "organization_advisor", "capability_steward"}:
        return get_role_tool_profile(f"research_org_{research_org_role}")
    if normalized_role in ROLE_TOOL_PROFILES:
        return get_role_tool_profile(normalized_role)
    if normalized_mode == "research" and normalized_role in RESEARCH_SOURCE_ROLE_KEYS:
        return get_role_tool_profile("research_source_default")
    if normalized_mode == "research":
        return get_role_tool_profile("research_role_default")
    return None


def role_has_explicit_tool_profile(
    role_key: str,
    *,
    primary_mode: str = "",
    metadata: dict[str, Any] | None = None,
) -> bool:
    profile = role_tool_profile_for_role(role_key, primary_mode=primary_mode, metadata=metadata)
    profile_id = str((profile or {}).get("profileId") or "").strip()
    return bool(profile_id and profile_id not in DEFAULT_RESEARCH_TOOL_PROFILE_IDS)


def role_prompt_template_id(role_key: str, *, metadata: dict[str, Any] | None = None) -> str:
    normalized_role = normalize_role_key(role_key)
    raw_metadata = metadata if isinstance(metadata, dict) else {}
    research_org_role = normalize_role_key(raw_metadata.get("researchOrgRole") or raw_metadata.get("systemRole") or "")
    if research_org_role in RESEARCH_ORG_ROLE_PROMPT_TEMPLATE_IDS:
        return RESEARCH_ORG_ROLE_PROMPT_TEMPLATE_IDS[research_org_role]
    return ROLE_PROMPT_TEMPLATE_IDS.get(normalized_role, "")


def role_governance_profile(
    *,
    role_key: str,
    primary_mode: str = "",
    metadata: dict[str, Any] | None = None,
    policy_id: str = "",
) -> dict[str, Any] | None:
    normalized_role = normalize_role_key(role_key)
    prompt_template_id = role_prompt_template_id(normalized_role, metadata=metadata)
    tool_profile = role_tool_profile_for_role(normalized_role, primary_mode=primary_mode, metadata=metadata)
    explicit_tool_profile = role_has_explicit_tool_profile(normalized_role, primary_mode=primary_mode, metadata=metadata)
    if not prompt_template_id and not explicit_tool_profile:
        return None
    normalized_policy_id = str(policy_id or "").strip() or f"tool-{normalized_role or 'role'}"
    tool_policy = build_policy_from_role_profile(tool_profile, normalized_policy_id) if tool_profile else None
    return {
        "roleKey": normalized_role,
        "primaryMode": normalize_role_key(primary_mode),
        "promptTemplateId": prompt_template_id,
        "toolProfile": dict(tool_profile or {}),
        "toolPolicy": tool_policy,
        "toolProfileId": str((tool_profile or {}).get("profileId") or "").strip(),
        "toolProfileFingerprint": str((tool_profile or {}).get("profileFingerprint") or "").strip(),
        "forbiddenTools": list((tool_profile or {}).get("forbiddenTools") or []),
        "enforceToolPolicy": bool(explicit_tool_profile),
    }


def build_policy_from_role_profile(profile: dict[str, Any], policy_id: str) -> dict[str, Any]:
    return {
        "policyId": str(policy_id or "").strip(),
        "allowedTools": list(profile.get("allowedTools") or []),
        "preferredTools": list(profile.get("preferredTools") or []),
        "blockedTools": [],
        "readScopes": list(profile.get("readScopes") or []),
        "writeScopes": list(profile.get("writeScopes") or []),
        "allowedCommandKinds": [],
        "blockedCommandPatterns": [],
        "networkAccess": str(profile.get("networkAccess") or "inherit"),
        "mutationAccess": str(profile.get("mutationAccess") or "inherit"),
        "maxCallsPerTurn": max(0, int(profile.get("maxCallsPerTurn") or 0)),
        "perToolRules": {},
        "roleToolProfileId": str(profile.get("profileId") or "").strip(),
        "roleToolProfileVersion": int(profile.get("profileVersion") or ROLE_TOOL_PROFILE_VERSION),
        "roleToolProfileFingerprint": str(profile.get("profileFingerprint") or role_tool_profile_fingerprint(profile)),
    }


def build_policy_v2_from_role_profile(
    profile: dict[str, Any],
    policy_id: str,
    *,
    registered_tool_names,
):
    """Materialize fixed-role allow and forbid facts as one ordinary v2 policy."""

    from core.authorization.tool_policy_evaluator import normalize_legacy_tool_policy

    legacy = build_policy_from_role_profile(profile, policy_id)
    blocked_tools = list(profile.get("forbiddenTools") or [])
    if str(profile.get("mutationAccess") or "").strip() == "none":
        blocked_tools.extend(CODE_MUTATION_TOOLS)
    legacy["blockedTools"] = list(_unique(blocked_tools))
    legacy["policyVersion"] = int(profile.get("profileVersion") or ROLE_TOOL_PROFILE_VERSION)
    return normalize_legacy_tool_policy(
        legacy,
        registered_tool_names=registered_tool_names,
        policy_id=policy_id,
    )


def resolve_role_tool_policy_v2(
    *,
    role_key: str,
    primary_mode: str = "",
    metadata: dict[str, Any] | None = None,
    policy_id: str,
    registered_tool_names,
):
    profile = role_tool_profile_for_role(role_key, primary_mode=primary_mode, metadata=metadata)
    if not profile:
        return None
    return build_policy_v2_from_role_profile(
        profile,
        policy_id,
        registered_tool_names=registered_tool_names,
    )


def resolve_role_tool_policy(
    *,
    role_key: str,
    primary_mode: str = "",
    metadata: dict[str, Any] | None = None,
    policy_id: str,
) -> dict[str, Any] | None:
    profile = role_tool_profile_for_role(role_key, primary_mode=primary_mode, metadata=metadata)
    if not profile:
        return None
    return build_policy_from_role_profile(profile, policy_id)


def forbidden_tools_for_role(
    role_key: str,
    *,
    primary_mode: str = "",
    metadata: dict[str, Any] | None = None,
) -> list[str]:
    profile = role_tool_profile_for_role(role_key, primary_mode=primary_mode, metadata=metadata)
    if not profile:
        return []
    return list(profile.get("forbiddenTools") or [])


def role_forbids_tool(
    role_key: str,
    tool_name: str,
    *,
    primary_mode: str = "",
    metadata: dict[str, Any] | None = None,
) -> bool:
    normalized_tool = str(tool_name or "").strip()
    if not normalized_tool:
        return False
    return normalized_tool in set(forbidden_tools_for_role(role_key, primary_mode=primary_mode, metadata=metadata))
