"""Read-only Agent capability templates, diagnostics, and bounded local probes."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time
from typing import Any, Callable

from core.authorization.tool_authorization_service import resolve_enforced_authorization
from core.authorization.tool_policy_models import ToolDenyCode
from core.web.services import agent_directory_service, tool_registry_service


CAPABILITY_SCHEMA_VERSION = 1
PROBE_TIMEOUT_SECONDS = 0.75

CAPABILITY_TEMPLATE_DEFINITIONS: tuple[dict[str, Any], ...] = (
    {
        "id": "general",
        "label": "通用",
        "labelEn": "General",
        "summary": "代码检索、任务规划和工作状态查看，适合日常对话与综合任务。",
        "summaryEn": "Code search, task planning, and work-state inspection for everyday Agents.",
        "requiredTools": [
            "grep_search_tool",
            "glob_tool",
            "task_list_tool",
            "get_git_status_summary_tool",
        ],
        "preferredTools": [
            "enter_plan_mode_tool",
            "exit_plan_mode_tool",
            "get_recent_changes_tool",
            "conversation_log_inspect_tool",
        ],
        "environmentExecutables": ["git"],
        "requiresNetwork": False,
        "requiresWorkspaceWrite": False,
    },
    {
        "id": "coding",
        "label": "编程",
        "labelEn": "Coding",
        "summary": "项目读取、补丁修改、测试和代码质量检查；运行命令仍需现有权限支持。",
        "summaryEn": "Project reading, patch edits, tests, and code-quality checks under the existing permissions.",
        "requiredTools": [
            "grep_search_tool",
            "glob_tool",
            "read_file_tool",
            "apply_patch_tool",
            "run_test_for_tool",
            "get_git_status_summary_tool",
        ],
        "preferredTools": [
            "code_symbol_tool",
            "write_file_tool",
            "apply_diff_edit_tool",
            "python_lint_tool",
            "get_recent_changes_tool",
            "explain_current_worktree_tool",
            "github_project_library_search_tool",
            "github_project_library_clone_tool",
            "enter_plan_mode_tool",
            "exit_plan_mode_tool",
        ],
        "environmentExecutables": ["git", "node", "rg"],
        "requiresNetwork": False,
        "requiresWorkspaceWrite": True,
    },
    {
        "id": "research",
        "label": "科研",
        "labelEn": "Research",
        "summary": "来源检索、论文搜索与证据整理，面向研究问题和结构化结论。",
        "summaryEn": "Source search, paper lookup, and evidence synthesis for research questions.",
        "requiredTools": [
            "grep_search_tool",
            "glob_tool",
            "web_fetch_tool",
            "batch_web_search_tool",
            "paper_search_tool",
            "search_summarize_sources_tool",
            "research_knowledge_query_tool",
        ],
        "preferredTools": [
            "unified_memory_search_tool",
            "project_search_tool",
            "news_search_tool",
            "get_session_files_tool",
        ],
        "environmentExecutables": ["git"],
        "requiresNetwork": True,
        "requiresWorkspaceWrite": False,
    },
    {
        "id": "documents",
        "label": "资料",
        "labelEn": "Documents",
        "summary": "读取资料、整理会话文件并检索记忆与知识，适合资料归纳和文档工作。",
        "summaryEn": "Read materials, organize session files, and search memory and knowledge.",
        "requiredTools": [
            "grep_search_tool",
            "glob_tool",
            "read_file_tool",
            "get_session_files_tool",
            "unified_memory_search_tool",
            "web_fetch_tool",
        ],
        "preferredTools": [
            "search_agent_private_memory_tool",
            "history_search_tool",
            "history_fetch_tool",
            "search_summarize_sources_tool",
            "research_knowledge_query_tool",
        ],
        "environmentExecutables": [],
        "requiresNetwork": True,
        "requiresWorkspaceWrite": False,
    },
    {
        "id": "operations",
        "label": "运维",
        "labelEn": "Operations",
        "summary": "任务观察与受控运行操作；高影响或重启类工具须单独审查和明确授权。",
        "summaryEn": "Task inspection and controlled runtime actions; high-impact tools require separate review.",
        "requiredTools": [
            "task_list_tool",
            "task_output_tool",
            "list_workspace_debris_tool",
        ],
        "preferredTools": [
            "task_start_tool",
            "task_stop_tool",
            "exec_command",
            "cli_tool",
            "computer_use_task_tool",
            "computer_use_session_tool",
            "get_evolution_fitness_tool",
            "trigger_self_restart_tool",
        ],
        "environmentExecutables": ["git", "node", "rg"],
        "requiresNetwork": False,
        "requiresWorkspaceWrite": False,
    },
)

_TEMPLATE_BY_ID = {
    str(item["id"]): item for item in CAPABILITY_TEMPLATE_DEFINITIONS
}

EXECUTABLE_SPECS: tuple[dict[str, Any], ...] = (
    {"id": "git", "label": "Git", "args": ("--version",)},
    {"id": "node", "label": "Node.js", "args": ("--version",)},
    {"id": "rg", "label": "ripgrep", "args": ("--version",)},
    {"id": "uv", "label": "uv", "args": ("--version",)},
    {"id": "docker", "label": "Docker CLI", "args": ("--version",)},
)
_EXECUTABLE_BY_ID = {str(item["id"]): item for item in EXECUTABLE_SPECS}


class AgentCapabilityError(ValueError):
    """Base error for read-only Agent capability operations."""


class AgentCapabilityNotFoundError(AgentCapabilityError):
    """Raised when the selected Agent does not exist."""


class AgentCapabilityTemplateNotFoundError(AgentCapabilityError):
    """Raised when a requested capability template is unknown."""


def list_capability_templates() -> list[dict[str, Any]]:
    return deepcopy([dict(item) for item in CAPABILITY_TEMPLATE_DEFINITIONS])


def capability_template(template_id: str) -> dict[str, Any]:
    normalized = str(template_id or "").strip()
    template = _TEMPLATE_BY_ID.get(normalized)
    if template is None:
        raise AgentCapabilityTemplateNotFoundError(
            f"Unknown capability template: {normalized}"
        )
    return deepcopy(dict(template))


def get_agent_capability_snapshot(
    agent_id: str,
    *,
    template_id: str = "",
    project_root: Path | str | None = None,
    registry: dict[str, Any] | None = None,
    environment: dict[str, Any] | None = None,
) -> dict[str, Any]:
    normalized_template_id = str(template_id or "").strip()
    if normalized_template_id:
        capability_template(normalized_template_id)
    normalized_agent_id = str(agent_id or "").strip()
    agent = agent_directory_service.get_agent(
        normalized_agent_id,
        include_archived=True,
        include_activity=False,
        project_root=Path(project_root) if project_root is not None else None,
    )
    if not agent:
        raise AgentCapabilityNotFoundError(f"Agent not found: {normalized_agent_id}")
    registry_payload = registry if registry is not None else _load_registry()
    environment_payload = (
        environment
        if environment is not None
        else build_machine_environment(agent, project_root=project_root)
    )
    return build_agent_capability_snapshot(
        agent,
        registry_payload,
        environment=environment_payload,
        diagnostic_template_id=normalized_template_id,
    )


def probe_agent_capabilities(
    agent_id: str,
    template_id: str = "",
    *,
    project_root: Path | str | None = None,
    registry: dict[str, Any] | None = None,
    environment: dict[str, Any] | None = None,
    which: Callable[[str], str | None] | None = None,
    version_runner: Callable[[list[str], float], tuple[str, str, str]] | None = None,
) -> dict[str, Any]:
    normalized_template_id = str(template_id or "").strip()
    if normalized_template_id:
        capability_template(normalized_template_id)
    snapshot = get_agent_capability_snapshot(
        agent_id,
        template_id=normalized_template_id,
        project_root=project_root,
        registry=registry,
        environment=environment,
    )
    active_template_id = normalized_template_id or str(snapshot.get("diagnosticTemplateId") or "general")
    template = capability_template(active_template_id)
    snapshot["probe"] = run_lightweight_probe(
        snapshot,
        template,
        which=which,
        version_runner=version_runner,
    )
    return snapshot


def build_agent_capability_snapshot(
    agent: dict[str, Any],
    registry: dict[str, Any],
    *,
    environment: dict[str, Any],
    diagnostic_template_id: str = "",
) -> dict[str, Any]:
    generated_at = _utc_now()
    agent_id = str(agent.get("agentId") or "").strip()
    metadata = agent.get("metadata") if isinstance(agent.get("metadata"), dict) else {}
    raw_applied = str(metadata.get("capabilityTemplateId") or "").strip()
    applied_template_id = raw_applied if raw_applied in _TEMPLATE_BY_ID else ""
    recommended_template_id = _recommended_template_for_agent(agent)
    normalized_diagnostic_id = str(diagnostic_template_id or "").strip()
    if normalized_diagnostic_id:
        if normalized_diagnostic_id not in _TEMPLATE_BY_ID:
            raise AgentCapabilityTemplateNotFoundError(
                f"Unknown capability template: {normalized_diagnostic_id}"
            )
        active_diagnostic_template_id = normalized_diagnostic_id
    else:
        active_diagnostic_template_id = applied_template_id or recommended_template_id

    registry_by_name = {
        str(item.get("name") or "").strip(): item
        for item in list(registry.get("tools") or [])
        if isinstance(item, dict) and str(item.get("name") or "").strip()
    }
    decision, authorization_error = _authorization_decision(agent, registry)
    executable_names = set(getattr(decision, "executable_tools", ()) or ()) if decision else set()
    denied_by_name = {
        str(name): reason
        for name, reason in (tuple(getattr(decision, "denied", ()) or ()) if decision else ())
    }
    active_diagnostic = _diagnose_template(
        _TEMPLATE_BY_ID[active_diagnostic_template_id],
        agent=agent,
        registry_by_name=registry_by_name,
        executable_names=executable_names,
        denied_by_name=denied_by_name,
        environment=environment,
        authorization_error=authorization_error,
    )

    # Keep web checks out of template requirements and permission drafts.
    web_tools = []
    for name in ("batch_web_search_tool", "web_fetch_tool", "web_search_tool"):
        item = registry_by_name.get(name)
        state, detail, _ = _tool_state(
            name, item, executable_names=executable_names, reason=denied_by_name.get(name),
            authorization_error=authorization_error,
        )
        dependency = (item or {}).get("dependencyStatus")
        web_tools.append({
            "name": name, "state": state, "detail": detail, "registered": item is not None,
            "dependencyAvailable": dependency.get("available") if isinstance(dependency, dict) else None,
        })

    return {
        "schemaVersion": CAPABILITY_SCHEMA_VERSION,
        "generatedAt": generated_at,
        "agentId": agent_id,
        "agent": {
            "agentId": agent_id,
            "agentCode": str(agent.get("agentCode") or ""),
            "displayName": str(agent.get("displayName") or ""),
            "primaryMode": str(agent.get("primaryMode") or ""),
            "status": str(agent.get("status") or "active"),
        },
        "appliedTemplateId": applied_template_id,
        "recommendedTemplateId": recommended_template_id,
        "diagnosticTemplateId": active_diagnostic_template_id,
        "templates": list_capability_templates(),
        "diagnostics": [active_diagnostic],
        "webTools": web_tools,
        "policy": _policy_snapshot(agent),
        "authority": {
            "updatedAt": str(agent.get("updatedAt") or ""),
            "configRevision": int(agent.get("configRevision") or 0),
            "policyId": str((agent.get("toolPolicy") or {}).get("policyId") or agent.get("toolPolicyId") or ""),
            "policyFingerprint": agent_directory_service.tool_policy_fingerprint(
                agent.get("toolPolicy") if isinstance(agent.get("toolPolicy"), dict) else {}
            ),
            "registryVersion": str(registry.get("registryVersion") or ""),
            "registryFingerprint": str(registry.get("registryFingerprint") or ""),
        },
        "environment": deepcopy(environment),
        "probe": None,
        "templateApplyContract": {
            "mode": "metadata_only",
            "metadataKey": "capabilityTemplateId",
            "grantsPermissions": False,
            "requiresExplicitConfirmation": True,
            "saveAuthority": "PATCH /api/agents/{agentId}",
            "preservedFields": [
                "toolPolicy",
                "toolPolicyId",
                "permissionPreset",
                "networkAccess",
                "mutationAccess",
                "writeScopes",
            ],
        },
    }


def build_machine_environment(
    agent: dict[str, Any] | None,
    *,
    project_root: Path | str | None = None,
) -> dict[str, Any]:
    workspace_path = _resolve_workspace_path(agent, project_root=project_root)
    workspace = _workspace_snapshot(workspace_path)
    return {
        "capturedAt": _utc_now(),
        "mode": "presence",
        "platform": {
            "system": platform.system() or os.name,
            "release": platform.release(),
            "machine": platform.machine(),
            "pythonVersion": platform.python_version(),
            "cpuCount": os.cpu_count() or 0,
        },
        "memory": _memory_snapshot(),
        "workspace": workspace,
        "executables": [
            _presence_for_executable(spec)
            for spec in EXECUTABLE_SPECS
        ],
    }


def run_lightweight_probe(
    snapshot: dict[str, Any],
    template: dict[str, Any],
    *,
    which: Callable[[str], str | None] | None = None,
    version_runner: Callable[[list[str], float], tuple[str, str, str]] | None = None,
) -> dict[str, Any]:
    started = time.perf_counter()
    resolver = which or shutil.which
    runner = version_runner or _run_version_command
    environment = snapshot.get("environment") if isinstance(snapshot.get("environment"), dict) else {}
    base_executables = {
        str(item.get("id") or ""): item
        for item in list(environment.get("executables") or [])
        if isinstance(item, dict)
    }
    executable_results: list[dict[str, Any]] = []
    for executable_id in list(template.get("environmentExecutables") or []):
        spec = _EXECUTABLE_BY_ID.get(str(executable_id))
        if spec is None:
            continue
        existing = base_executables.get(str(executable_id))
        if executable_id == "python":
            path = sys.executable
            available = bool(path)
        else:
            path = str((existing or {}).get("path") or resolver(str(executable_id)) or "")
            available = bool(path)
        version = platform.python_version() if executable_id == "python" and available else ""
        status = "ok" if available else "missing"
        error = ""
        duration_ms = 0
        if available and not version:
            command = [path, *list(spec.get("args") or ("--version",))]
            command_started = time.perf_counter()
            status, version, error = runner(command, PROBE_TIMEOUT_SECONDS)
            duration_ms = int((time.perf_counter() - command_started) * 1000)
        executable_results.append(
            {
                "id": str(executable_id),
                "label": str(spec.get("label") or executable_id),
                "available": available,
                "path": path,
                "version": version[:160],
                "status": status,
                "error": error[:240],
                "durationMs": duration_ms,
            }
        )

    workspace = environment.get("workspace") if isinstance(environment.get("workspace"), dict) else {}
    checks: list[dict[str, Any]] = [
        {
            "id": "workspace_readable",
            "status": "pass" if workspace.get("readable") else "fail",
            "observed": str(workspace.get("resolvedPath") or workspace.get("path") or ""),
        },
    ]
    if template.get("requiresWorkspaceWrite"):
        checks.append(
            {
                "id": "workspace_writable",
                "status": "pass" if workspace.get("writable") else "fail",
                "observed": str(workspace.get("resolvedPath") or workspace.get("path") or ""),
            }
        )
    for item in executable_results:
        checks.append(
            {
                "id": f"executable:{item['id']}",
                "status": "pass" if item["status"] == "ok" else ("warn" if item["status"] == "missing" else "fail"),
                "observed": item["version"] or item["error"] or item["path"],
            }
        )
    policy = snapshot.get("policy") if isinstance(snapshot.get("policy"), dict) else {}
    if template.get("requiresNetwork"):
        network_access = str(policy.get("networkAccess") or "inherit")
        checks.append(
            {
                "id": "policy_network",
                "status": "fail" if network_access == "none" else "pass",
                "observed": network_access,
            }
        )
    if template.get("requiresWorkspaceWrite"):
        write_scopes = list(policy.get("writeScopes") or [])
        checks.append(
            {
                "id": "policy_write_scope",
                "status": "pass" if write_scopes else "fail",
                "observed": ", ".join(str(item) for item in write_scopes),
            }
        )
    return {
        "probedAt": _utc_now(),
        "templateId": str(template.get("id") or ""),
        "durationMs": int((time.perf_counter() - started) * 1000),
        "readOnly": True,
        "executedAgentTools": False,
        "networkRequests": False,
        "executables": executable_results,
        "checks": checks,
    }


def _diagnose_template(
    template: dict[str, Any],
    *,
    agent: dict[str, Any],
    registry_by_name: dict[str, dict[str, Any]],
    executable_names: set[str],
    denied_by_name: dict[str, Any],
    environment: dict[str, Any],
    authorization_error: str,
) -> dict[str, Any]:
    tools: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    seen: set[str] = set()
    for role, field, severity in (
        ("required", "requiredTools", "warning"),
        ("preferred", "preferredTools", "info"),
    ):
        for raw_name in list(template.get(field) or []):
            name = str(raw_name or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            item = registry_by_name.get(name)
            reason = denied_by_name.get(name)
            state, detail, action_kind = _tool_state(
                name,
                item,
                executable_names=executable_names,
                reason=reason,
                authorization_error=authorization_error,
            )
            draft_allowlist_eligible = _draft_allowlist_eligible(
                state=state,
                item=item,
                reason=reason,
                authorization_error=authorization_error,
            )
            tool_row = {
                "name": name,
                "role": role,
                "state": state,
                "ready": state == "ready",
                "registered": item is not None,
                "source": str((item or {}).get("source") or ""),
                "enabled": bool((item or {}).get("enabled", False)),
                "runtimeActive": bool((item or {}).get("runtimeActive", False)),
                "llmVisible": bool((item or {}).get("llmVisible", False)),
                "permissionTier": str((item or {}).get("permissionTier") or ""),
                "requiresExplicitAllow": bool(
                    ((item or {}).get("permissionPolicy") or {}).get("requiresExplicitAllow")
                ),
                "dependency": deepcopy((item or {}).get("dependencyStatus") or {}),
                "detail": detail,
                "actionKind": action_kind,
                "draftAllowlistEligible": draft_allowlist_eligible,
            }
            tools.append(tool_row)
            if state != "ready":
                gaps.append(
                    {
                        "code": state,
                        "severity": severity,
                        "source": "tool",
                        "toolName": name,
                        "role": role,
                        "detail": detail,
                        "actionKind": action_kind,
                    }
                )

    policy = _policy_snapshot(agent)
    workspace = environment.get("workspace") if isinstance(environment.get("workspace"), dict) else {}
    if not workspace.get("exists"):
        gaps.append(
            {
                "code": "workspace_missing",
                "severity": "warning",
                "source": "environment",
                "detail": str(workspace.get("resolvedPath") or workspace.get("path") or ""),
                "actionKind": "review_workspace",
            }
        )
    elif not workspace.get("readable"):
        gaps.append(
            {
                "code": "workspace_unreadable",
                "severity": "warning",
                "source": "environment",
                "detail": str(workspace.get("resolvedPath") or workspace.get("path") or ""),
                "actionKind": "review_workspace",
            }
        )
    if template.get("requiresWorkspaceWrite") and not workspace.get("writable"):
        gaps.append(
            {
                "code": "workspace_readonly",
                "severity": "warning",
                "source": "environment",
                "detail": str(workspace.get("resolvedPath") or workspace.get("path") or ""),
                "actionKind": "review_workspace",
            }
        )
    if template.get("requiresNetwork") and str(policy.get("networkAccess") or "inherit") == "none":
        gaps.append(
            {
                "code": "policy_network_disabled",
                "severity": "warning",
                "source": "policy",
                "detail": "networkAccess=none",
                "actionKind": "review_permissions",
            }
        )
    if template.get("requiresWorkspaceWrite") and not list(policy.get("writeScopes") or []):
        gaps.append(
            {
                "code": "policy_write_scope_missing",
                "severity": "warning",
                "source": "policy",
                "detail": "writeScopes is empty",
                "actionKind": "review_permissions",
            }
        )
    executable_by_id = {
        str(item.get("id") or ""): item
        for item in list(environment.get("executables") or [])
        if isinstance(item, dict)
    }
    for executable_id in list(template.get("environmentExecutables") or []):
        item = executable_by_id.get(str(executable_id))
        if item and not item.get("available"):
            gaps.append(
                {
                    "code": "executable_missing",
                    "severity": "warning",
                    "source": "environment",
                    "toolName": str(executable_id),
                    "detail": str((_EXECUTABLE_BY_ID.get(str(executable_id)) or {}).get("label") or executable_id),
                    "actionKind": "install_dependency",
                }
            )

    required = [item for item in tools if item["role"] == "required"]
    preferred = [item for item in tools if item["role"] == "preferred"]
    required_ready = sum(1 for item in required if item["ready"])
    preferred_ready = sum(1 for item in preferred if item["ready"])
    blocking_gaps = [item for item in gaps if item.get("role") != "preferred"]
    return {
        "templateId": str(template.get("id") or ""),
        "status": "ready" if not blocking_gaps else "needs_attention",
        "readiness": {
            "requiredReady": required_ready,
            "requiredTotal": len(required),
            "preferredReady": preferred_ready,
            "preferredTotal": len(preferred),
        },
        "tools": tools,
        "gaps": gaps,
        "authorizationError": authorization_error,
    }


def _tool_state(
    name: str,
    item: dict[str, Any] | None,
    *,
    executable_names: set[str],
    reason: Any,
    authorization_error: str,
) -> tuple[str, str, str]:
    if item is None:
        return "missing_registration", "Tool is not present in the active registry.", "open_tool_center"
    dependency = item.get("dependencyStatus") if isinstance(item.get("dependencyStatus"), dict) else {}
    if dependency and dependency.get("available") is False:
        detail = str(dependency.get("blockReason") or dependency.get("status") or "Dependency unavailable")
        return "dependency_unavailable", detail, "fix_dependency"
    if (
        not bool(item.get("enabled", False))
        or not bool(item.get("runtimeActive", False))
        or not bool(item.get("llmVisible", False))
        or str(item.get("status") or "") == "invalid"
    ):
        detail = str(item.get("blockReason") or item.get("validationError") or item.get("status") or "Inactive registration")
        return "inactive_registration", detail, "open_tool_center"
    if reason is not None:
        code = getattr(reason, "code", "")
        code_value = str(getattr(code, "value", code) or "")
        detail = str(getattr(reason, "message", "") or code_value)
        if code_value == ToolDenyCode.AGENT_BLOCKED.value:
            return "policy_blocked", detail, "review_permissions"
        if code_value in {
            ToolDenyCode.NETWORK_DENIED.value,
            ToolDenyCode.MUTATION_DENIED.value,
            ToolDenyCode.WRITE_SCOPE_DENIED.value,
            ToolDenyCode.CAPABILITY_MISMATCH.value,
        }:
            return "policy_restricted", detail, "review_permissions"
        if code_value == ToolDenyCode.APPROVAL_REQUIRED.value:
            return "approval_required", detail, "review_permissions"
        if code_value == ToolDenyCode.TOOL_DISABLED.value:
            return "inactive_registration", detail, "open_tool_center"
        if code_value == ToolDenyCode.ENVIRONMENT_UNAVAILABLE.value:
            return "dependency_unavailable", detail, "fix_dependency"
        return "policy_not_granted", detail, "review_permissions"
    if authorization_error:
        return "policy_unavailable", authorization_error, "review_permissions"
    if name not in executable_names:
        return "policy_not_granted", "Tool is registered but not executable under the current policy.", "review_permissions"
    return "ready", "", ""


def _draft_allowlist_eligible(
    *,
    state: str,
    item: dict[str, Any] | None,
    reason: Any,
    authorization_error: str,
) -> bool:
    """Whether explicitly adding a tool to allowedTools can address this denial.

    Tools denied by blockedTools, availability, network/mutation/scope, approval,
    or a turn/plugin-binding restriction must stay out of the draft shortcut.
    """

    if state != "policy_not_granted" or item is None or authorization_error:
        return False
    dependency = item.get("dependencyStatus") if isinstance(item.get("dependencyStatus"), dict) else {}
    if dependency and dependency.get("available") is False:
        return False
    if (
        not bool(item.get("enabled", False))
        or not bool(item.get("runtimeActive", False))
        or not bool(item.get("llmVisible", False))
        or str(item.get("status") or "") == "invalid"
    ):
        return False
    gate_id = str(getattr(reason, "gate_id", "") or "")
    return gate_id in {"", "policy.allowedTools"}


def _authorization_decision(agent: dict[str, Any], registry: dict[str, Any]) -> tuple[Any, str]:
    agent_id = str(agent.get("agentId") or "").strip()
    try:
        report = resolve_enforced_authorization(
            runtime={
                "agentId": agent_id,
                "turnId": f"capability-diagnostics:{agent_id}",
                "agent": agent,
                "toolPolicy": agent.get("toolPolicy") if isinstance(agent.get("toolPolicy"), dict) else {},
            },
            registry_payload=registry,
        )
        return report.decision, ""
    except Exception as exc:  # Diagnostics must stay readable when policy evaluation fails.
        return None, f"{type(exc).__name__}: {exc}"


def _policy_snapshot(agent: dict[str, Any]) -> dict[str, Any]:
    policy = agent.get("toolPolicy") if isinstance(agent.get("toolPolicy"), dict) else {}
    return {
        "policyId": str(policy.get("policyId") or agent.get("toolPolicyId") or ""),
        "allowedTools": list(policy.get("allowedTools") or []),
        "preferredTools": list(policy.get("preferredTools") or []),
        "blockedTools": list(policy.get("blockedTools") or []),
        "readScopes": list(policy.get("readScopes") or []),
        "writeScopes": list(policy.get("writeScopes") or []),
        "networkAccess": str(policy.get("networkAccess") or "inherit"),
        "mutationAccess": str(policy.get("mutationAccess") or "inherit"),
        "maxCallsPerTurn": int(policy.get("maxCallsPerTurn") or 0),
        "permissionPreset": str(agent.get("permissionPreset") or ""),
        "runtimePermissions": deepcopy(agent.get("runtimePermissions") or {}),
        "toolPolicySource": deepcopy(agent.get("toolPolicySource") or {}),
    }


def _recommended_template_for_agent(agent: dict[str, Any]) -> str:
    primary_mode = str(agent.get("primaryMode") or "").strip().lower()
    if primary_mode == "research":
        return "research"
    if primary_mode in {"self_evolution", "supervised_evolution"}:
        return "operations"
    return "general"


def _load_registry() -> dict[str, Any]:
    return tool_registry_service.peek_cached_tool_registry() or tool_registry_service.get_tool_registry()


def _resolve_workspace_path(
    agent: dict[str, Any] | None,
    *,
    project_root: Path | str | None,
) -> Path:
    raw = ""
    if isinstance(agent, dict):
        territory = agent.get("workspaceTerritory") if isinstance(agent.get("workspaceTerritory"), dict) else {}
        raw = str(territory.get("privateRoot") or agent.get("workspacePath") or "").strip()
    root = Path(project_root) if project_root is not None else Path(agent_directory_service.PROJECT_ROOT)
    if not raw:
        return root
    path = Path(raw).expanduser()
    if project_root is None and path.parts and path.parts[0].lower() == "workspace":
        return agent_directory_service._workspace_path(*path.parts[1:], seed=False)
    return path if path.is_absolute() else root / path


def _workspace_snapshot(path: Path) -> dict[str, Any]:
    try:
        exists = path.exists() and path.is_dir()
    except OSError:
        exists = False
    readable = bool(exists and os.access(path, os.R_OK))
    writable = bool(exists and os.access(path, os.W_OK))
    disk = _disk_snapshot(path)
    return {
        "path": str(path),
        "resolvedPath": str(path.resolve()) if exists else str(path),
        "exists": exists,
        "readable": readable,
        "writable": writable,
        "totalBytes": disk.get("totalBytes"),
        "freeBytes": disk.get("freeBytes"),
    }


def _disk_snapshot(path: Path) -> dict[str, Any]:
    target = path
    try:
        while not target.exists() and target.parent != target:
            target = target.parent
        usage = shutil.disk_usage(target)
        return {"totalBytes": int(usage.total), "freeBytes": int(usage.free)}
    except OSError:
        return {"totalBytes": None, "freeBytes": None}


def _memory_snapshot() -> dict[str, Any] | None:
    try:
        import psutil

        usage = psutil.virtual_memory()
        return {
            "totalBytes": int(usage.total),
            "availableBytes": int(usage.available),
            "source": "psutil",
        }
    except Exception:
        return None


def _presence_for_executable(spec: dict[str, Any]) -> dict[str, Any]:
    executable_id = str(spec.get("id") or "")
    if executable_id == "python":
        return {
            "id": executable_id,
            "label": str(spec.get("label") or "Python"),
            "available": True,
            "path": sys.executable,
            "version": platform.python_version(),
        }
    path = shutil.which(executable_id)
    return {
        "id": executable_id,
        "label": str(spec.get("label") or executable_id),
        "available": bool(path),
        "path": str(path or ""),
        "version": "",
    }


def _run_version_command(command: list[str], timeout_seconds: float) -> tuple[str, str, str]:
    try:
        completed = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
            creationflags=int(getattr(subprocess, "CREATE_NO_WINDOW", 0)),
        )
    except subprocess.TimeoutExpired:
        return "timeout", "", f"Probe exceeded {timeout_seconds:g}s."
    except OSError as exc:
        return "error", "", f"{type(exc).__name__}: {exc}"
    output = (completed.stdout or completed.stderr or "").strip()
    first_line = next((line.strip() for line in output.splitlines() if line.strip()), "")
    if completed.returncode != 0:
        return "error", first_line, str(completed.stderr or "").strip()[:240]
    return "ok", first_line, ""


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()
