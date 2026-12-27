import type { SessionExternalToolApprovalPreview } from "../../api/chat";
import { TOOL_APPROVAL_LABELS, toolApprovalRiskLabel } from "./toolApprovalLabels";
import { ASSISTANT_ACTION_LABELS } from "../../components/conversation/assistantActionLabels";
import { autonomyActionIsKnown, autonomyApprovalText, dispatchRequiredToolLines,
  dispatchRequiredToolsAreValid, dispatchTitleIsValid } from "./autonomyApprovalPreview";
import { providerModelApprovalText } from "./providerApprovalPreview";
import { agentConfigurationApprovalActionIsKnown, agentConfigurationApprovalText } from "./agentConfigurationApprovalPreview";
export { providerModelApprovalPreviewIsValid } from "./providerApprovalPreview";
export { autonomyActionIsKnown, autonomyApprovalPreviewIsValid } from "./autonomyApprovalPreview";

const PLATFORM_MANAGE_ACTIONS = new Set(["dispatch_cancel", "runtime_command", "team_update", "agent_tool_policy_update",
  "knowledge_acl_grant", "knowledge_acl_revoke", "flow_save", "flow_start", "agent_dispatch_access_set",
  "session_create", "task_cleanup", "task_session_cleanup", "cli_terminal_start", "cli_terminal_task", "cli_terminal_stop"]);
type PreviewRule = (value: unknown) => boolean;
const previewRecord = (value: unknown): value is Record<string, unknown> => Boolean(value) && typeof value === "object" && !Array.isArray(value);
const previewText = (value: unknown, max = 160, empty = false) => typeof value === "string"
  && (empty || value.length > 0) && Array.from(value).length <= max && !/[\p{Cc}\p{Cf}\p{Cs}]/u.test(value);
const previewId = (value: unknown, max = 160) => typeof value === "string"
  && value.length <= max && /^[A-Za-z0-9][A-Za-z0-9_.:-]*(?![\s\S])/.test(value);
const previewDecimal = (value: unknown) => typeof value === "string" && /^(0|[1-9][0-9]*)(?![\s\S])/.test(value);
const previewDigest = (value: unknown) => typeof value === "string" && /^[a-f0-9]{64}(?![\s\S])/.test(value);
const previewOneOf = (...values: unknown[]): PreviewRule => value => values.includes(value);
const previewArray = (rule: PreviewRule, max = 512): PreviewRule => value => Array.isArray(value) && value.length <= max && value.every(item => rule(item));
const previewExact = (value: unknown, rules: Record<string, PreviewRule>) => previewRecord(value)
  && Object.keys(value).length === Object.keys(rules).length
  && Object.entries(rules).every(([key, rule]) => Object.hasOwn(value, key) && rule(value[key]));
const previewMap = (keyRule: PreviewRule, valueRule: PreviewRule): PreviewRule => value => previewRecord(value)
  && Object.keys(value).length <= 512 && Object.entries(value).every(([key, entry]) => keyRule(key) && valueRule(entry));
const previewInputId = (value: unknown) => typeof value === "string" && /^[A-Za-z0-9][A-Za-z0-9_-]{0,79}(?![\s\S])/.test(value);
const previewRequestId = (value: unknown) => typeof value === "string" && /^[A-Za-z0-9][A-Za-z0-9_-]{0,95}(?![\s\S])/.test(value);
const previewDispatchId = (value: unknown) => typeof value === "string" && /^[A-Za-z0-9][A-Za-z0-9_-]{0,119}(?![\s\S])/.test(value);
const previewTool = (value: unknown) => typeof value === "string" && /^[a-z][a-z0-9_.:-]{1,127}(?![\s\S])/.test(value);
const previewCount = (value: unknown) => previewDecimal(value) && (value as string).length <= 5 && BigInt(value as string) <= 10000n;

function cleanupTargetsAreValid(value: unknown): boolean {
  if (!Array.isArray(value) || value.length === 0 || value.length > 8) return false;
  const seen = new Set<string>();
  for (const target of value) {
    if (!previewRecord(target)) return false;
    const rules: Record<string, PreviewRule> = { kind: previewOneOf(target.kind), projectId: previewId };
    if (target.kind === "dispatch") {
      rules.dispatchId = previewDispatchId;
    } else if (target.kind === "team_run") {
      rules.requestId = previewRequestId;
      rules.originAction = previewOneOf("team_run", "flow_start");
      for (const field of ["teamId", "flowId", "runId"]) {
        if (Object.hasOwn(target, field)) rules[field] = previewId;
      }
    } else {
      return false;
    }
    if (!previewExact(target, rules)) return false;
    const key = JSON.stringify([target.kind, target.projectId, target.dispatchId, target.originAction, target.requestId]);
    if (seen.has(key)) return false;
    seen.add(key);
  }
  return true;
}

export function platformManagementActionIsKnown(value: unknown): boolean {
  return typeof value === "string" && PLATFORM_MANAGE_ACTIONS.has(value);
}

/** Only complete server-produced platform metadata can enable manual approval. */
export function platformManagementPreviewIsValid(summary: Record<string, unknown> | null | undefined): boolean {
  if (!summary || !platformManagementActionIsKnown(summary.assistantAction) || summary.assistantPlatformPreviewVersion !== 1
    || summary.assistantArgumentsInvalid || summary.assistantDetailsOmitted !== false
    || typeof summary.assistantContentOmitted !== "boolean" || !previewDigest(summary.assistantParametersDigest)) return false;
  const permitted = new Set(["argumentKeys", "assistantPlatformPreviewVersion", "assistantAction", "assistantTargets", "assistantParametersDigest",
    "assistantChangedFields", "assistantDelta", "assistantContentOmitted", "assistantDetailsOmitted", "assistantPermissions"]);
  try { if (Object.keys(summary).some(key => !permitted.has(key)) || JSON.stringify(summary).length > 16000) return false; } catch { return false; }
  const action = summary.assistantAction as string;
  if (Object.hasOwn(summary, "assistantPermissions") && !action.startsWith("knowledge_acl_")
    || Object.hasOwn(summary, "argumentKeys") && !previewArray(value => previewText(value, 160), 24)(summary.argumentKeys)) return false;
  const targets = summary.assistantTargets;
  const delta = summary.assistantDelta;
  const fields = summary.assistantChangedFields;
  if (!previewRecord(targets) || !previewRecord(delta) || !Array.isArray(fields) || !fields.length
    || !fields.every(value => typeof value === "string") || new Set(fields).size !== fields.length
    || fields.join("\n") !== [...fields].sort().join("\n")) return false;
  const targetRules: Record<string, PreviewRule> = { project_id: previewId };
  if (action !== "dispatch_cancel" && action !== "task_session_cleanup") targetRules.request_id = previewRequestId;
  const sameFields = (...expected: string[]) => fields.join("\n") === expected.sort().join("\n");
  if (action === "agent_dispatch_access_set") {
    Object.assign(targetRules, { agent_id: (value: unknown) => previewId(value, 128),
      expected_public_config_hash: previewDigest, expected_eligibility_fingerprint: previewDigest });
    return previewExact(targets, targetRules) && sameFields("enabled")
      && previewExact(delta, { enabled: value => typeof value === "boolean" }) && summary.assistantContentOmitted === false;
  }
  if (action === "dispatch_cancel") {
    targetRules.dispatch_id = previewDispatchId;
    targetRules.native_task_id = previewId;
    return previewExact(targets, targetRules) && sameFields("stopRequested")
      && previewExact(delta, { operation: previewOneOf("request_stop") }) && summary.assistantContentOmitted === false;
  }
  if (action === "session_create") {
    targetRules.agent_id = previewId;
    return previewExact(targets, targetRules) && sameFields("session") && summary.assistantContentOmitted === false
      && previewExact(delta, {
        title: value => typeof value === "string" && previewText(value, 120) && value.trim() === value && !/[\p{Zl}\p{Zp}]/u.test(value),
        activate: previewOneOf(false),
      });
  }
  if (action === "task_cleanup") {
    return previewExact(targets, {}) && sameFields("task") && summary.assistantContentOmitted === false
      && previewExact(delta, { operation: previewOneOf("delete_tasks"), targets: cleanupTargetsAreValid });
  }
  if (action === "task_session_cleanup") {
    Object.assign(targetRules, { dispatch_id: previewDispatchId, native_task_id: previewId, session_id: previewId,
      expected_revision: (value: unknown) => previewDecimal(value) && value !== "0" });
    return previewExact(targets, targetRules) && sameFields("session") && summary.assistantContentOmitted === false
      && previewExact(delta, { operation: previewOneOf("delete_task_session"),
        preserveTaskReceipt: previewOneOf(true), preserveWorkspace: previewOneOf(true) });
  }
  if (action === "cli_terminal_start") {
    targetRules.source_session_id = previewId;
    return previewExact(targets, targetRules) && sameFields("terminal") && summary.assistantContentOmitted === false
      && previewExact(delta, {
        operation: previewOneOf("start"),
        agentType: previewOneOf("codex_code"),
        mode: previewOneOf("readonly", "worktree"),
        cwd: value => typeof value === "string" && previewText(value, 512, delta.mode === "readonly")
          && value.trim() === value,
      });
  }
  if (action === "cli_terminal_task" || action === "cli_terminal_stop") {
    targetRules.source_session_id = previewId;
    targetRules.terminal_session_id = previewId;
    if (!previewExact(targets, targetRules)) return false;
    if (action === "cli_terminal_task") {
      return sameFields("task") && summary.assistantContentOmitted === true && previewExact(delta, {
        operation: previewOneOf("submit_task"),
        taskChars: value => previewDecimal(value) && Number(value) >= 1 && Number(value) <= 4000,
        taskDigest: previewDigest,
      });
    }
    return sameFields("terminal") && summary.assistantContentOmitted === false
      && previewExact(delta, { operation: previewOneOf("stop") });
  }
  if (action === "runtime_command") {
    targetRules.kind = previewOneOf("session_turn", "runtime_task", "external_task", "team_run", "supervised_run", "self_evolution_run", "research_run");
    targetRules.resource_id = previewId;
    targetRules.expected_revision = value => typeof value === "string" && /^[A-Za-z0-9_.:-]{1,160}(?![\s\S])/.test(value);
    if (targets.kind === "session_turn") targetRules.session_id = previewId;
    if (targets.kind === "team_run" || targets.kind === "research_run") targetRules.team_id = previewId;
    if (targets.kind === "research_run" || targets.kind === "team_run" && Object.hasOwn(targets, "flow_id")) targetRules.flow_id = previewId;
    return previewExact(targets, targetRules) && sameFields("command")
      && previewExact(delta, { command: previewOneOf("stop", "pause", "resume", "retry", "confirm") })
      && summary.assistantContentOmitted === false;
  }
  if (action.startsWith("knowledge_acl_")) {
    targetRules.knowledge_base_id = value => typeof value === "string" && value.length <= 390
      && /^(?:(?:team|agent):[A-Za-z0-9][A-Za-z0-9_.-]{0,127}:)?[A-Za-z0-9][A-Za-z0-9_.-]{0,127}(?![\s\S])/.test(value);
    targetRules.target_agent_id = previewId;
    targetRules.expected_acl_fingerprint = previewDigest;
    const permissions = delta.permissions;
    return previewExact(targets, targetRules) && sameFields("permissions")
      && previewExact(delta, { permissions: previewArray(previewOneOf("read", "propose", "review"), 3) })
      && Array.isArray(permissions) && permissions.length > 0 && new Set(permissions).size === permissions.length
      && JSON.stringify(summary.assistantPermissions) === JSON.stringify(permissions) && summary.assistantContentOmitted === false;
  }
  if (action === "agent_tool_policy_update") {
    Object.assign(targetRules, { agent_id: previewId, expected_config_revision: previewDecimal,
      expected_agent_updated_at: (value: unknown) => previewText(value, 80), expected_policy_fingerprint: previewDigest,
      expected_registry_version: (value: unknown) => previewText(value, 160), expected_registry_fingerprint: (value: unknown) => previewText(value, 160) });
    const approval = previewOneOf("never", "on_request", "always");
    const scope = previewOneOf("private", "shared", "team_workflow_ledger");
    const rules: Record<string, PreviewRule> = { allowedTools: previewArray(previewTool), preferredTools: previewArray(previewTool), blockedTools: previewArray(previewTool),
      readScopes: previewArray(scope, 256), writeScopes: previewArray(scope, 256), allowedCommandKinds: previewArray(value => previewText(value, 80), 128),
      networkAccess: previewOneOf("none", "restricted", "full", "inherit", "controlled"), mutationAccess: previewOneOf("none", "workspace", "controlled", "inherit", "restricted"),
      delegationAccess: previewOneOf("none", "assigned_only"), approvalOverrides: previewMap(previewTool, approval), maxCallsPerTurn: previewCount,
      maxCallsPerTurnByModelFamily: previewMap(value => previewText(value, 64), previewCount),
      perToolRules: previewMap(previewTool, value => previewExact(value, { approval })) };
    return previewExact(targets, targetRules) && fields.every(key => Object.hasOwn(rules, key))
      && previewExact(delta, Object.fromEntries(fields.map(key => [key, rules[key]]))) && summary.assistantContentOmitted === false;
  }
  if (action === "team_update") {
    Object.assign(targetRules, { team_id: previewId, expected_team_fingerprint: previewDigest });
    if (!fields.every(key => ["name", "description", "purpose", "members"].includes(key))) return false;
    const rules: Record<string, PreviewRule> = {};
    for (const field of fields) {
      if (field === "name") rules.name = value => previewText(value, 160);
      else if (field === "members") Object.assign(rules, { memberAgentIds: previewArray(previewId, 120),
        memberIds: previewArray(value => previewText(value, 96, true), 120), membersMode: previewOneOf("replace"),
        memberRoles: previewArray(value => previewExact(value, { memberId: item => previewText(item, 96, true), agentId: previewId,
          role: item => previewText(item, 160, true), effectiveRole: item => previewText(item, 320),
          knowledgeReviewEligible: item => typeof item === "boolean" }), 120),
        membersDigest: previewDigest, memberCount: previewDecimal });
      else { rules[field + "Chars"] = previewDecimal; rules[field + "Digest"] = previewDigest; }
    }
    if (!previewExact(targets, targetRules) || !previewExact(delta, rules)) return false;
    if (fields.includes("members")) {
      const ids = delta.memberAgentIds as string[];
      const roles = delta.memberRoles as Record<string, unknown>[];
      if ((delta.memberIds as string[]).length !== ids.length || new Set(ids).size !== ids.length
        || BigInt(delta.memberCount as string) !== BigInt(ids.length) || roles.length !== ids.length
        || roles.some((row, index) => row.agentId !== ids[index] || row.memberId !== (delta.memberIds as string[])[index]
          || row.effectiveRole !== ((row.role as string).trim().toLowerCase() || "member"))) return false;
    }
    return true;
  }
  Object.assign(targetRules, { team_id: (value: unknown) => previewId(value, 96), flow_id: previewInputId, expectedRevision: previewDecimal });
  if (!previewExact(targets, targetRules)) return false;
  if (action === "flow_save") {
    if (!sameFields("flow") || summary.assistantContentOmitted !== true || !previewExact(delta, {
      fieldIds: previewArray(previewInputId, 40), fieldKinds: previewArray(previewOneOf("text", "paragraph", "select"), 40),
      requiredFieldIds: previewArray(previewInputId, 40), optionCounts: previewArray(previewDecimal, 40),
      nodeIds: previewArray(previewInputId, 60), nodeKinds: previewArray(previewOneOf("input", "agent", "human", "output", "research", "session"), 60),
      nodeOwners: previewArray(value => previewText(value, 128, true), 60), nodeSourceRefs: previewArray(previewRecord, 60), instructionNodeIds: previewArray(previewInputId, 60),
      definitionDigest: previewDigest, recoveryPolicyDigest: previewDigest })) return false;
    const ids = delta.fieldIds as string[], nodes = delta.nodeIds as string[];
    const sources = delta.nodeSourceRefs as Record<string, unknown>[];
    return new Set(ids).size === ids.length && new Set(nodes).size === nodes.length
      && (delta.fieldKinds as unknown[]).length === ids.length && (delta.optionCounts as unknown[]).length === ids.length
      && (delta.nodeKinds as unknown[]).length === nodes.length && (delta.nodeOwners as unknown[]).length === nodes.length
      && sources.length === nodes.length && sources.every((source, index) => (delta.nodeKinds as string[])[index] === "research"
        ? previewExact(source, { runId: previewId, nodeId: value => previewId(value, 128) })
        : (delta.nodeKinds as string[])[index] === "session" ? previewExact(source, { sessionId: previewId, turnId: previewId, agentId: value => previewText(value, 128) })
        : Object.keys(source).length === 0)
      && (delta.requiredFieldIds as string[]).every(id => ids.includes(id))
      && (delta.instructionNodeIds as string[]).every(id => nodes.includes(id));
  }
  if (!sameFields("values") || BigInt(targets.expectedRevision as string) < 1n || !previewExact(delta, {
    inputIds: previewArray(previewInputId, 40), inputValueLengths: previewMap(previewInputId, previewDecimal),
    inputsDigest: previewDigest, localIntegration: previewOneOf(false) })) return false;
  const ids = delta.inputIds as string[];
  return new Set(ids).size === ids.length && Object.keys(delta.inputValueLengths as object).length === ids.length
    && ids.every(id => Object.hasOwn(delta.inputValueLengths as object, id)) && summary.assistantContentOmitted === (ids.length > 0);
}

/**
 * Codex-style approval preview helpers.
 * Codex CLI prompts "Allow command?" with Yes / Always / No and shows the action body.
 */

export function toolApprovalDisplayName(toolName: string | undefined | null, lang: "zh" | "en") {
  const key = String(toolName || "").trim();
  if (key === "desktop_control_tool") return lang === "zh" ? "电脑操作" : "Desktop control";
  if (key === "personal_assistant_manage_tool") return lang === "zh" ? "平台管理" : "Platform management";
  if (!key) {
    return lang === "zh" ? "工具操作" : "tool action";
  }
  return TOOL_APPROVAL_LABELS[key] ?? key;
}

/** Launcher Agent creation grants no tools; require the complete warning. */
export function launcherAgentCreatePreviewIsValid(summary: Record<string, unknown> | null | undefined): boolean {
  if (!summary || summary.assistantAction !== "agent_create" || summary.assistantArgumentsInvalid) return false;
  const preset = summary.assistantCreatePreset;
  const noTools = preset === undefined && summary.assistantOperationDescription === "新 Agent 默认没有工具和读写范围，不能保证读取或修改项目；派遣写任务不会自动增加工具权限。";
  const expected = ["glob_tool", "grep_search_tool", "read_file_tool", "apply_diff_edit_tool", "write_file_tool"];
  const fileTools = preset === "project_files_v1" && summary.assistantOperationDescription === "固定文件工具权限持续生效；写入按当前权限和协作模式审批，edit/yolo 等模式可能自动批准。目标派遣任务的审批只有在完整预览、版本和执行参数均可验证时才能批准。平台允许的动态目录包括项目、Agent 工作区、项目存储、工具目录、系统临时目录和用户配置允许目录，未来可能变化。不能执行命令或测试。"
    && Array.isArray(summary.assistantCreateTools) && summary.assistantCreateTools.length === expected.length
    && expected.every((name, index) => (summary.assistantCreateTools as unknown[])[index] === name);
  if (!noTools && !fileTools) return false;
  const targets = summary.assistantTargets;
  if (!targets || typeof targets !== "object" || Array.isArray(targets)) return false;
  const { project_id: project, display_name: name, model_id: model } = targets as Record<string, unknown>;
  const displayable = (value: unknown, max: number) => typeof value === "string"
    && Array.from(value).length > 0 && Array.from(value).length <= max && !/[\p{Cc}\p{Cf}\p{Cs}]/u.test(value);
  return Object.keys(targets).length === 3
    && typeof project === "string" && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}(?![\s\S])/.test(project)
    && displayable(name, 120) && displayable(model, 200);
}

const CLEANUP_APPROVAL_FIELDS = new Set(["argumentKeys", "assistantAction", "assistantTargets", "assistantOperationDescription"]);

function cleanupApprovalShapeIsValid(summary: Record<string, unknown> | null | undefined, action: string): summary is Record<string, unknown> {
  if (!summary || summary.assistantAction !== action || summary.assistantArgumentsInvalid || summary.assistantDetailsOmitted) return false;
  if (Object.keys(summary).some(key => !CLEANUP_APPROVAL_FIELDS.has(key))) return false;
  if (summary.argumentKeys !== undefined && !previewArray(value => typeof value === "string" && value.length <= 160, 24)(summary.argumentKeys)) return false;
  if (typeof summary.assistantOperationDescription !== "string" || !summary.assistantOperationDescription
    || Array.from(summary.assistantOperationDescription).length > 512) return false;
  try { return JSON.stringify(summary).length <= 16000; } catch { return false; }
}

/** Only a complete cleanup plan identity can make the destructive action approvable. */
export function platformCleanupExecutePreviewIsValid(summary: Record<string, unknown> | null | undefined): boolean {
  if (!cleanupApprovalShapeIsValid(summary, "platform_cleanup_execute")) return false;
  const targets = summary.assistantTargets;
  return previewRecord(targets) && Object.keys(targets).length === 2
    && typeof targets.planId === "string" && /^pcp_[0-9a-f]{32}(?![\s\S])/.test(targets.planId)
    && typeof targets.fingerprint === "string" && /^[0-9a-f]{64}(?![\s\S])/.test(targets.fingerprint);
}

/** Branch cleanup must show every selected instance and both override flags. */
export function branchCleanupExecutePreviewIsValid(summary: Record<string, unknown> | null | undefined): boolean {
  if (!cleanupApprovalShapeIsValid(summary, "branch_cleanup_execute")) return false;
  const targets = summary.assistantTargets;
  return previewRecord(targets) && Object.keys(targets).length === 3
    && previewArray(value => previewText(value, 300), 50)(targets.instanceIds)
    && (targets.instanceIds as unknown[]).length > 0
    && previewOneOf(true, false)(targets.allowUnmerged) && previewOneOf(true, false)(targets.allowDirty);
}

/** Archive approval binds project, target, stable request and lossless CAS. */
export function agentArchivePreviewIsValid(summary: Record<string, unknown> | null | undefined): boolean {
  if (!summary || summary.assistantAction !== "agent_archive" || summary.assistantArgumentsInvalid
    || summary.assistantDetailsOmitted !== false || summary.assistantPurgeIrreversible) return false;
  return previewExact(summary.assistantTargets, { project_id: previewId, agent_id: value => previewId(value, 128),
    request_id: previewRequestId, expected_config_revision: previewDecimal });
}

/** Purge approval requires the complete identity and fixed irreversible effects. */
export function agentPurgePreviewIsValid(summary: Record<string, unknown> | null | undefined): boolean {
  if (!summary || summary.assistantAction !== "agent_purge" || summary.assistantArgumentsInvalid || summary.assistantDetailsOmitted
    || summary.assistantPurgeIrreversible !== true) return false;
  const targets = summary.assistantTargets;
  if (!targets || typeof targets !== "object" || Array.isArray(targets)) return false;
  const values = targets as Record<string, unknown>;
  const keys = ["project_id", "agent_id", "expected_config_revision", "request_id"];
  const idPattern = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}(?![\s\S])/;
  const effects = ["agent", "sessions", "private_workspace", "team_room_mode_references"];
  return Object.keys(values).length === keys.length && keys.every(key => Object.hasOwn(values, key))
    && typeof values.project_id === "string" && idPattern.test(values.project_id)
    && typeof values.agent_id === "string" && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}(?![\s\S])/.test(values.agent_id)
    && typeof values.request_id === "string" && /^[A-Za-z0-9][A-Za-z0-9_-]{0,95}(?![\s\S])/.test(values.request_id)
    && typeof values.expected_config_revision === "string" && /^(0|[1-9][0-9]*)(?![\s\S])/.test(values.expected_config_revision)
    && Array.isArray(summary.assistantPurgeEffects) && summary.assistantPurgeEffects.length === effects.length
    && effects.every((effect, index) => (summary.assistantPurgeEffects as unknown[])[index] === effect);
}

function authorizationScopesAreDisplayable(scopes: unknown): boolean {
  // Keep identifiers single-line and unambiguous without truncating them.
  return Array.isArray(scopes) && scopes.length > 0
    && Array.from(scopes).every((scope) => typeof scope === "string" && /^[A-Za-z0-9][A-Za-z0-9_.:-]*(?![\s\S])/.test(scope));
}

/** Validate the exact authorization details before rendering or enabling approval. */
export function authorizationUpgradePreviewIsValid(summary: Record<string, unknown> | null | undefined): boolean {
  if (!summary || summary.assistantAction !== "authorization_upgrade" || summary.assistantArgumentsInvalid) return false;
  return previewRecord(summary.assistantTargets) && previewId(summary.assistantTargets.project_id)
    && authorizationScopesAreDisplayable(summary.assistantAddedScopes);
}

export function authorizationRecoverPreviewIsValid(summary: Record<string, unknown> | null | undefined): boolean {
  return previewExact(summary, {
    assistantAction: previewOneOf("authorization_recover"),
    assistantRecoveryVersion: previewOneOf(1),
    assistantTargets: targets => previewExact(targets, { project_id: previewId }),
    assistantAddedScopes: authorizationScopesAreDisplayable,
  });
}

/** Lifecycle approval must show the complete bound request. */
export function projectLifecyclePreviewIsValid(summary: Record<string, unknown> | null | undefined): boolean {
  if (!summary || summary.assistantAction !== "project_lifecycle" || summary.assistantArgumentsInvalid) return false;
  const targets = summary.assistantTargets;
  if (!targets || typeof targets !== "object" || Array.isArray(targets)) return false;
  const values = targets as Record<string, unknown>;
  if (Object.keys(values).length !== 3) return false;
  return typeof values.project_id === "string" && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}(?![\s\S])/.test(values.project_id)
    && typeof values.request_id === "string" && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}(?![\s\S])/.test(values.request_id)
    && (values.operation === "start" || values.operation === "stop" || values.operation === "restart");
}

/** Image approval must identify exactly the reviewed destination. */
export function operatorImageUploadPreviewIsValid(summary: Record<string, unknown> | null | undefined): boolean {
  if (!summary || summary.assistantAction !== "operator_image_upload" || summary.assistantArgumentsInvalid) return false;
  const targets = summary.assistantTargets;
  if (!targets || typeof targets !== "object" || Array.isArray(targets)) return false;
  const values = targets as Record<string, unknown>;
  return Object.keys(values).length === 1 && (values.kind === "avatar" || values.kind === "background");
}

export function browserInteractPreviewIsValid(summary: Record<string, unknown> | null | undefined): boolean {
  if (!summary || summary.assistantAction !== "browser_interact" || summary.assistantArgumentsInvalid || summary.assistantDetailsOmitted) return false;
  const targets = summary.assistantTargets;
  if (!targets || typeof targets !== "object" || Array.isArray(targets)) return false;
  const values = targets as Record<string, unknown>;
  const keys = ["page_id", "snapshot_id", "element_ref", "url", "element_name", "operation", ...(values.operation === "fill" ? ["value"] : [])];
  const uuid = (value: unknown) => typeof value === "string" && /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(value);
  if (Object.keys(values).length !== keys.length || !keys.every(key => Object.hasOwn(values, key))
    || !uuid(values.page_id) || !uuid(values.snapshot_id) || typeof values.element_ref !== "string" || !/^[1-9][0-9]{0,2}$/.test(values.element_ref)
    || typeof values.element_name !== "string" || values.element_name.length > 160 || /\p{Cs}/u.test(values.element_name)
    || typeof values.url !== "string" || values.url.length > 8192 || /[\u0000-\u0020\u007f]/.test(values.url)) return false;
  try { const url = new URL(values.url); if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) return false; } catch { return false; }
  if (values.operation === "fill") return typeof values.value === "string" && Array.from(values.value).length <= 2000 && !/\p{Cs}/u.test(values.value)
    && summary.assistantOperationDescription === "向网页上的所选元素填写所示内容。";
  return values.operation === "click" && summary.assistantOperationDescription === "点击网页上的所选元素。";
}

/** A write dispatch must show the same complete request that approval binds. */
export function dispatchWritePreviewIsValid(summary: Record<string, unknown> | null | undefined): boolean {
  if (!summary || summary.assistantAction !== "dispatch_write" || summary.assistantArgumentsInvalid
    || summary.assistantDetailsOmitted || summary.assistantRequestedPermission !== "workspace_write") return false;
  const permitted = new Set(["argumentKeys", "assistantAction", "assistantTargets", "assistantRequestedPermission",
    "assistantTask", "assistantTitle", "assistantRequiredTools", "assistantArgumentsInvalid", "assistantDetailsOmitted"]);
  if (Object.keys(summary).some(key => !permitted.has(key)) || !previewExact(summary.assistantTargets, {
    project_id: previewId, agent_id: previewId, dispatch_id: previewDispatchId,
  })) return false;
  if (Object.hasOwn(summary, "assistantTitle") && (!dispatchTitleIsValid(summary.assistantTitle) || !summary.assistantTitle)) return false;
  if (Object.hasOwn(summary, "assistantRequiredTools")
    && (!dispatchRequiredToolsAreValid(summary.assistantRequiredTools) || !summary.assistantRequiredTools.length)) return false;
  const task = summary.assistantTask;
  return typeof task === "string" && !!task && task === task.trim()
    && Array.from(task).length <= 12000
    && !/[\p{Cc}\p{Cf}\p{Cs}]/u.test(task.replace(/[\n\t]/g, ""));
}

/** Recovery approval binds the complete source and original authorization. */
export function recoveryPreviewIsValid(summary: Record<string, unknown> | null | undefined): boolean {
  if (!summary || summary.assistantAction !== "reminder_handoff_recover" || summary.assistantArgumentsInvalid || summary.assistantDetailsOmitted
    || summary.assistantOperationDescription !== "重新审批当前来源快照并继续原编号交接；原记录保留。旧进程实际权限与发送者停止尚未证明；不重放已开始或未知的写入。") return false;
  const targets = summary.assistantTargets;
  if (!targets || typeof targets !== "object" || Array.isArray(targets)) return false;
  const values = targets as Record<string, unknown>;
  const keys = ["sourceProjectId", "instanceId", "assistantAgentId", "operationId", "syncId", "sourceSnapshotDigest", "previousAuthorizationHead"];
  if (Object.keys(values).length !== keys.length || !keys.every(key => Object.hasOwn(values, key))) return false;
  const opaque = (value: unknown) => typeof value === "string" && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}(?![\s\S])/.test(value);
  const digest = (value: unknown) => typeof value === "string" && /^[0-9a-f]{64}(?![\s\S])/.test(value);
  const operation = values.operationId;
  return opaque(values.sourceProjectId) && opaque(values.instanceId) && opaque(values.assistantAgentId)
    && typeof operation === "string" && /^initial-[0-9a-f]{40}(?![\s\S])/.test(operation)
    && values.syncId === `affairs-${operation.slice("initial-".length)}`
    && digest(values.sourceSnapshotDigest) && digest(values.previousAuthorizationHead);
}

/** Only a complete native snapshot can authorize a specific preference decision. */
export function preferenceProposalPreviewIsValid(summary: Record<string, unknown> | null | undefined): boolean {
  if (!summary || typeof summary.assistantAction !== "string" || !["preference_proposal_accept", "preference_proposal_reject"].includes(summary.assistantAction)
    || summary.assistantArgumentsInvalid || summary.assistantDetailsOmitted) return false;
  const targets = summary.assistantTargets;
  const preference = summary.assistantPreference;
  if (!targets || typeof targets !== "object" || Array.isArray(targets)
    || !preference || typeof preference !== "object" || Array.isArray(preference)) return false;
  const ids = targets as Record<string, unknown>, values = preference as Record<string, unknown>;
  if (Object.keys(ids).length !== 2 || !Object.hasOwn(ids, "proposal_id") || !Object.hasOwn(ids, "expected_fingerprint")
    || typeof ids.proposal_id !== "string" || !/^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}(?![\s\S])/.test(ids.proposal_id)
    || typeof ids.expected_fingerprint !== "string" || !/^[0-9a-f]{64}(?![\s\S])/.test(ids.expected_fingerprint)
    || Object.keys(values).length !== 3 || !["preferenceType", "candidateValue", "status"].every(key => Object.hasOwn(values, key))
    || values.status !== "pending" || typeof values.preferenceType !== "string" || typeof values.candidateValue !== "string") return false;
  const kind = values.preferenceType, value = values.candidateValue;
  if (!value || Array.from(value).length > 40 || /\p{Cs}/u.test(value)) return false;
  const enums: Record<string, string[]> = { verbosity: ["brief", "compact", "balanced", "detailed"],
    question_initiative: ["low", "normal", "high"], humor: ["off", "light", "natural"], proactive_contact: ["low", "normal", "high"] };
  return kind === "address" ? value.trim().replace(/\s+/gu, " ") === value : (Object.hasOwn(enums, kind) && enums[kind].includes(value));
}

// Managed-write approval labels share the single assistant action table with
// the process labels (conversationToolSemanticLabel) so wording cannot drift;
// read-only actions included there never reach this managed-approval path.
const MANAGE_ACTIONS: Record<string, readonly [string, string]> = ASSISTANT_ACTION_LABELS;

export function managementApprovalActionIsKnown(value: unknown): boolean {
  return typeof value === "string" && Object.hasOwn(MANAGE_ACTIONS, value);
}

export function conversationSubscriptionActionIsKnown(value: unknown): boolean {
  return value === "conversation_subscribe" || value === "conversation_control";
}

type ConversationAcceptanceCriterion = { id: string; description: string };

function conversationAcceptanceCriteriaAreValid(value: unknown): boolean {
  if (!Array.isArray(value) || !value.length || value.length > 8) return false;
  const seen = new Set<string>();
  for (const item of value) {
    if (!previewRecord(item) || Object.keys(item).length !== 2
      || !Object.hasOwn(item, "id") || !Object.hasOwn(item, "description")) return false;
    const { id, description } = item;
    if (typeof id !== "string" || !previewId(id, 64) || seen.has(id)
      || typeof description !== "string" || !description.trim()
      || !previewText(description, 400) || /[\p{Zl}\p{Zp}]/u.test(description)) return false;
    seen.add(id);
  }
  return true;
}

export function conversationSubscriptionPreviewIsValid(summary: Record<string, unknown> | null | undefined): boolean {
  if (!summary || summary.assistantConversationPreviewVersion !== 1 || !conversationSubscriptionActionIsKnown(summary.assistantAction)
    || Object.keys(summary).some(key => !["argumentKeys", "assistantConversationPreviewVersion", "assistantAction", "assistantTargets"].includes(key))
    || !Array.isArray(summary.argumentKeys) || summary.argumentKeys.length !== 2
    || summary.argumentKeys[0] !== "action" || summary.argumentKeys[1] !== "arguments_json"
    || !previewRecord(summary.assistantTargets)) return false;
  const values = summary.assistantTargets;
  const id = (value: unknown) => typeof value === "string" && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}(?![\s\S])/.test(value);
  const text = (value: unknown, max: number, options: { empty?: boolean; multiline?: boolean } = {}) =>
    typeof value === "string" && Array.from(value).length <= max && (options.empty || Boolean(value.trim()))
    && !(options.multiline ? /[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f\p{Cs}]/u : /[\u0000-\u001f\u007f\p{Cs}]/u).test(value);
  if (!id(values.subscription_id)) return false;
  if (summary.assistantAction === "conversation_control") return Object.keys(values).length === 2
    && typeof values.command === "string" && ["pause", "resume", "cancel"].includes(values.command);
  const hasCriteria = Object.hasOwn(values, "acceptance_criteria");
  if (Object.keys(values).length !== (hasCriteria ? 4 : 3)
    || !Object.hasOwn(values, "subscription_id") || !Object.hasOwn(values, "goal") || !Object.hasOwn(values, "target")
    || !text(values.goal, 2000, { multiline: true }) || !previewRecord(values.target)
    || (hasCriteria && !conversationAcceptanceCriteriaAreValid(values.acceptance_criteria))) return false;
  const target = values.target as Record<string, unknown>;
  if (target.kind === "cli_terminal") return Object.keys(target).length === 4
    && ["projectId", "sessionId", "terminalSessionId"].every(key => id(target[key]));
  if (target.kind === "native_session") return Object.keys(target).length === 4
    && ["projectId", "agentId", "sessionId"].every(key => id(target[key]));
  return target.kind === "codex_desktop" && target.app === "codex"
    && Object.keys(target).every(key => ["kind", "app", "project", "title", "anchor", "windowHint"].includes(key))
    && text(target.project, 512, { empty: true }) && text(target.title, 512) && text(target.anchor, 512)
    && (target.windowHint === undefined || text(target.windowHint, 512));
}

type TeamBlueprintPreviewMember = {
  memberKey: string;
  displayName: string;
  role: string;
  modelId: string;
  capabilityPreset: string;
  tools: string[];
  permissionPreset: string;
  maxCallsPerTurn: number;
  approvalOverrides: Record<string, "never">;
};

const teamPreviewText = (value: unknown, max: number): value is string => typeof value === "string"
  && value.trim() === value && previewText(value, max) && !/[\p{Zl}\p{Zp}]/u.test(value);

function teamBlueprintMemberIsValid(member: unknown): member is TeamBlueprintPreviewMember {
  if (!previewRecord(member) || !Array.isArray(member.tools) || !previewRecord(member.approvalOverrides)) return false;
  const tools = new Set(Array.from(member.tools));
  const overrides = Object.entries(member.approvalOverrides);
  return previewExact(member, {
    memberKey: value => typeof value === "string" && /^[a-z][a-z0-9_]{0,47}(?![\s\S])/.test(value),
    displayName: value => teamPreviewText(value, 120),
    role: value => teamPreviewText(value, 80),
    modelId: value => teamPreviewText(value, 200),
    capabilityPreset: previewOneOf("analysis_v1", "research_v1", "workspace_execution_v1"),
    tools: value => Array.isArray(value) && value.length > 0 && value.length <= 32
      && Array.from(value).every(previewTool) && tools.size === value.length,
    permissionPreset: previewOneOf("auto_review"),
    maxCallsPerTurn: value => typeof value === "number" && Number.isInteger(value) && value >= 1 && value <= 32,
    approvalOverrides: () => overrides.length === (member.capabilityPreset === "research_v1" ? 3 : 0)
      && overrides.every(([tool, approval]) => tools.has(tool) && approval === "never"),
  });
}

export function teamRunPreviewIsValid(summary: Record<string, unknown> | null | undefined): boolean {
  if (!summary || summary.assistantAction !== "team_run" || summary.assistantArgumentsInvalid) return false;
  const { assistantPlan: plan, assistantTargets: targets } = summary;
  if (!previewRecord(plan) || !previewRecord(targets) || !teamPreviewText(plan.goalPreview, 160)
    || plan.startsImmediately !== true || plan.automaticRecovery !== false || plan.localIntegration !== false) return false;
  if (!Object.hasOwn(plan, "blueprintVersion") && !Object.hasOwn(plan, "members")) {
    return plan.memberCount === 4 && targets.template_id === "dev-team" && teamPreviewText(targets.name, 120)
      && (!Object.hasOwn(plan, "workflow") || plan.workflow === "planner, developer_a, developer_b, reviewer");
  }
  if (plan.blueprintVersion !== 1 || Object.keys(plan).length !== 8 || !Array.isArray(plan.members)) return false;
  const members: unknown[] = Array.from(plan.members);
  if (members.length < 1 || members.length > 8 || !members.every(teamBlueprintMemberIsValid)
    || plan.memberCount !== members.length || new Set(members.map(member => member.memberKey)).size !== members.length
    || plan.workflow !== members.map(member => member.role).join(" → ")) return false;
  const allowed = new Set(["argumentKeys", "assistantAction", "assistantPlan", "assistantTargets", "assistantDetailsOmitted"]);
  return Object.keys(summary).every(key => allowed.has(key)) && summary.assistantDetailsOmitted === true
    && (!Object.hasOwn(summary, "argumentKeys") || Array.isArray(summary.argumentKeys) && summary.argumentKeys.length === 2
      && summary.argumentKeys[0] === "action" && summary.argumentKeys[1] === "arguments_json")
    && previewExact(targets, { project_id: previewId, request_id: previewRequestId, name: value => teamPreviewText(value, 120) });
}

function teamRunPreviewLines(plan: Record<string, unknown>, lang: "zh" | "en"): string[] {
  const zh = lang === "zh";
  if (plan.blueprintVersion !== 1) return [
    `${zh ? "目标" : "Goal"}: ${plan.goalPreview}`,
    zh ? "创建 4 名成员：规划师 → 开发 A → 开发 B → 评审员；立即启动原生工作流。"
      : "Create 4 members: planner → developer A → developer B → reviewer; start the native workflow immediately.",
    zh ? "沿用模板权限；不启用自动恢复、自动合入或部署。"
      : "Keep template permissions; no automatic recovery, integration, or deployment.",
  ];
  const members = plan.members as TeamBlueprintPreviewMember[];
  return [
    `${zh ? "目标摘要" : "Goal preview"}: ${plan.goalPreview}`,
    zh ? `新建 ${members.length} 名成员并立即启动原生工作流，按下列顺序执行。`
      : `Create ${members.length} new members and start the native workflow in the order below.`,
    `${zh ? "职责顺序" : "Role order"}: ${plan.workflow}`,
    ...members.flatMap((member, index) => [
      `${index + 1}. ${JSON.stringify(member.displayName)} (${member.memberKey})`,
      `${zh ? "职责" : "Role"}: ${JSON.stringify(member.role)}`,
      `${zh ? "模型" : "Model"}: ${member.modelId}`,
      `${zh ? "工具预设" : "Capability preset"}: ${member.capabilityPreset}`,
      `${zh ? "工具" : "Tools"}: ${member.tools.join(", ")}`,
      `${zh ? "权限" : "Permission"}: ${member.permissionPreset} (${zh ? "自动审查" : "automatic review"})`,
      ...(Object.keys(member.approvalOverrides).length ? [
        `${zh ? "自动执行，无需逐次确认" : "Run without per-call confirmation"}: ${Object.keys(member.approvalOverrides).join(", ")}`,
      ] : []),
      `${zh ? "每轮工具调用上限" : "Calls per turn"}: ${member.maxCallsPerTurn}`,
    ]),
    zh ? "最后一名成员交付最终结果；不启用工作流失败自动修复、自动合入或部署。"
      : "The last member delivers the final result. Automatic workflow failure repair, integration, and deployment are disabled.",
  ];
}

const desktopActionLabels: Record<string, [string, string]> = {
  browser: ["浏览器网页操作", "Browser page"],
  observe: ["查看窗口", "Inspect window"], click: ["点击控件", "Click control"],
  click_at: ["按坐标点击", "Click point"], right_click: ["右键点击", "Right-click"],
  double_click: ["双击", "Double-click"], drag: ["拖拽", "Drag"],
  set_value: ["替换文本", "Replace text"], type_text: ["追加文本", "Append text"],
  hotkey: ["发送快捷键", "Send shortcut"], launch: ["启动应用", "Launch application"],
  scroll: ["滚动", "Scroll"], sequence: ["连续操作", "Run sequence"],
  skydive_observe: ["查看 Open Skydive 共享区", "Inspect Open Skydive share"],
  skydive_mark: ["在共享区标注", "Mark shared area"], skydive_arrow: ["画引导箭头", "Draw an arrow"],
  skydive_clear: ["清除标注", "Clear annotations"], skydive_stop: ["停止 Open Skydive 操作", "Stop Open Skydive"],
};

function desktopApprovalPreview(raw: unknown, lang: "zh" | "en"): string {
  const zh = lang === "zh";
  const clean = (text: unknown) => String(text ?? "").replace(/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/gu, " ").trim();
  const label = (name: string) => Object.hasOwn(desktopActionLabels, name)
    ? desktopActionLabels[name][zh ? 0 : 1] : (zh ? "未知操作" : "Unknown action");
  if (!previewRecord(raw) || !Object.hasOwn(desktopActionLabels, String(raw.action))) {
    return zh ? "电脑操作\n无法核对动作，请拒绝本次请求。" : "Desktop control\nUnknown action. Decline this request.";
  }
  const action = String(raw.action);
  const steps = Array.isArray(raw.steps) ? raw.steps.slice(0, 6).filter(previewRecord) : [];
  const lines = [label(action)];
  const batch = action === "sequence" || action === "browser";
  if (batch && steps.length) lines[0] += zh ? "（" + steps.length + " 步）" : " (" + steps.length + " steps)";
  if (clean(raw.window)) lines.push((zh ? "窗口名称或匹配条件  " : "Window or match  ") + clean(raw.window));
  else if (action === "observe" || action === "hotkey") lines.push(zh ? "自动匹配唯一可用窗口" : "Select the only available window");
  if (action === "launch") lines.push(clean(raw.target));
  if (action === "browser") lines.push(raw.screenshot
    ? (zh ? "先读网页控件，仅在没有可用控件时将窗口截图发送给当前模型。" : "Read page controls first. Send a window image to the current model only if controls are unavailable.")
    : (zh ? "读取网页控件和执行结果，不截图。" : "Read page controls and results without screenshots."));
  if (action === "observe") lines.push(raw.screenshot
    ? (zh ? "将窗口截图发送给当前模型，并读取控件文字。" : "Send the window image to the current model and read controls.")
    : (zh ? "只读取控件文字，不截取窗口画面。" : "Read controls only, without capturing an image."));
  if (action === "skydive_observe") lines.push(zh ? "将共享画面发送给当前模型。" : "Send the shared image to the current model.");
  for (const [i, step] of steps.entries()) {
    const parts = batch ? [String(i + 1) + ". " + label(String(step.action))] : [];
    if (step.element != null) parts.push((zh ? "控件 " : "Control ") + clean(step.element));
    if (step.chars != null) parts.push(clean(step.chars) + (zh ? " 个字符" : " characters"));
    if (step.keys) parts.push(clean(step.keys));
    if (step.x != null) parts.push("(" + clean(step.x) + ", " + clean(step.y) + ")");
    if (step.to_x != null) parts.push("→ (" + clean(step.to_x) + ", " + clean(step.to_y) + ")");
    if (parts.length) lines.push(parts.join(" · "));
  }
  return lines.join("\n");
}

export function toolApprovalActionPreview(
  argumentSummary: Record<string, unknown> | null | undefined,
  toolName?: string | null,
  lang: "zh" | "en" = "zh",
): string {
  const summary = argumentSummary && typeof argumentSummary === "object" ? argumentSummary : {};
  if (toolName === "desktop_control_tool") return desktopApprovalPreview(summary.desktop, lang);
  if (toolName === "personal_assistant_manage_tool") {
    const action = String(summary.assistantAction || "");
    const title = MANAGE_ACTIONS[action]?.[lang === "zh" ? 0 : 1] ?? toolApprovalDisplayName(toolName, lang);
    if (summary.assistantArgumentsInvalid || !managementApprovalActionIsKnown(action)) {
      return `${title}\n${lang === "zh" ? "参数无法核对，请拒绝并重新发起。" : "Arguments cannot be verified. Decline and request again."}`;
    }
    if (conversationSubscriptionActionIsKnown(action)) {
      if (!conversationSubscriptionPreviewIsValid(summary)) return `${title}\n${lang === "zh" ? "目标范围无法核对，不能批准。" : "Target scope cannot be verified."}`;
      const { acceptance_criteria: criteria, ...targets } = summary.assistantTargets as Record<string, unknown> & {
        acceptance_criteria?: ConversationAcceptanceCriterion[];
      };
      const scope = JSON.stringify(targets, null, 2).replace(/[\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/gu,
        char => `\\u${char.charCodeAt(0).toString(16).padStart(4, "0")}`);
      const note = action === "conversation_subscribe"
        ? lang === "zh" ? "持续托管所示目标和任务。后续在此范围内自动跟进、核验和汇报，可请个人助理暂停或取消。" : "Standing consent for the shown target and goal. Follow-up and reporting stay within this scope. Ask the personal assistant to pause or cancel."
        : lang === "zh" ? "操作所示订阅。恢复后会先重新核对已绑定的会话，再按原范围继续。" : "Apply the shown operation to the existing subscription. On resume, the assistant rechecks the original target and continues within its existing scope.";
      const criteriaLines = criteria ? [
        "",
        lang === "zh" ? "验收条件" : "Acceptance criteria",
        ...criteria.map(({ id, description }, index) => `${index + 1}. ${id} — ${description}`),
        "",
      ] : [];
      return [title, note, ...criteriaLines, scope].join("\n");
    }
    if (["provider_model_resolve", "provider_test_batch"].includes(action) || Object.hasOwn(summary, "assistantProviderPreviewVersion")) {
      return providerModelApprovalText(summary, lang);
    }
    if (agentConfigurationApprovalActionIsKnown(action)) return agentConfigurationApprovalText(summary, lang);
    if (autonomyActionIsKnown(action) || Object.hasOwn(summary, "assistantAutonomyPreviewVersion")) {
      return autonomyApprovalText(summary, lang);
    }
    const targets = summary.assistantTargets;
    if (platformManagementActionIsKnown(action) && (summary.assistantPlatformPreviewVersion !== undefined
      || !["team_update", "knowledge_acl_grant"].includes(action))) {
      if (!platformManagementPreviewIsValid(summary)) return `${title}\n${lang === "zh"
        ? "参数无法核对，请拒绝并重新发起。关键权限缺失或未完整展示时不能批准。"
        : "Arguments cannot be verified. Decline and request again; missing or omitted permissions cannot be approved."}`;
      const targetLabels: Record<string, [string, string]> = { project_id: ["项目", "Project"], request_id: ["请求 ID", "Request ID"],
        dispatch_id: ["原派遣 ID", "Original dispatch ID"], native_task_id: ["原生任务 ID", "Native task ID"],
        agent_id: ["Agent", "Agent"], team_id: ["团队", "Team"], flow_id: ["Flow", "Flow"], kind: ["运行类型", "Run kind"],
        resource_id: ["运行 ID", "Run ID"], session_id: ["会话 ID", "Session ID"],
        source_session_id: ["来源会话 ID", "Source session ID"], terminal_session_id: ["终端会话 ID", "Terminal session ID"],
        knowledge_base_id: ["知识库", "Knowledge base"],
        target_agent_id: ["目标 Agent", "Target agent"], expected_revision: ["预期版本", "Expected revision"], expectedRevision: ["Flow 预期版本", "Expected Flow revision"],
        expected_config_revision: ["预期配置版本", "Expected config revision"], expected_agent_updated_at: ["Agent 原更新时间", "Previous agent update"],
        expected_policy_fingerprint: ["原工具策略指纹", "Previous policy fingerprint"], expected_registry_version: ["工具注册表版本", "Tool registry version"],
        expected_registry_fingerprint: ["工具注册表指纹", "Tool registry fingerprint"], expected_team_fingerprint: ["原团队指纹", "Previous team fingerprint"],
        expected_acl_fingerprint: ["原 ACL 指纹", "Previous ACL fingerprint"],
        expected_public_config_hash: ["原配置快照", "Previous config snapshot"],
        expected_eligibility_fingerprint: ["原接单资格快照", "Previous eligibility snapshot"] };
      const quote = (value: unknown) => JSON.stringify(value, null, 2).replace(/[\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/gu,
        char => `\\u${char.charCodeAt(0).toString(16).padStart(4, "0")}`);
      const deltaLabels: Record<string, [string, string]> = { operation: ["操作", "Operation"], command: ["控制命令", "Control command"],
        targets: ["任务", "Tasks"],
        agentType: ["CLI 类型", "CLI type"], mode: ["权限模式", "Access mode"], cwd: ["工作目录", "Working directory"],
        taskChars: ["任务字符数", "Task character count"], taskDigest: ["任务摘要", "Task digest"],
        title: ["会话标题", "Session title"], activate: ["切换到新会话", "Switch to the new session"],
        preserveTaskReceipt: ["保留任务回执", "Keep task receipt"], preserveWorkspace: ["保留工作区", "Keep workspace"],
        enabled: ["允许所示 Agent 接单", "Allow this agent to receive tasks"],
        allowedTools: ["允许工具", "Allowed tools"], preferredTools: ["优先工具", "Preferred tools"], blockedTools: ["禁用工具", "Blocked tools"],
        readScopes: ["读取范围", "Read scopes"], writeScopes: ["写入范围", "Write scopes"], allowedCommandKinds: ["允许命令类别", "Allowed command kinds"],
        networkAccess: ["联网权限", "Network access"], mutationAccess: ["修改权限", "Mutation access"], delegationAccess: ["转派权限", "Delegation access"],
        approvalOverrides: ["审批策略", "Approval overrides"], maxCallsPerTurn: ["每轮调用上限", "Calls per turn"],
        maxCallsPerTurnByModelFamily: ["各模型调用上限", "Calls by model family"], perToolRules: ["单工具审批", "Per-tool approvals"],
        permissions: ["访问权限", "Access permissions"], name: ["团队名称", "Team name"], descriptionChars: ["说明字符数", "Description character count"],
        descriptionDigest: ["说明摘要", "Description digest"], purposeChars: ["用途字符数", "Purpose character count"], purposeDigest: ["用途摘要", "Purpose digest"],
        memberAgentIds: ["成员 Agent ID", "Member agent IDs"], memberIds: ["成员记录 ID", "Membership IDs"], membersMode: ["成员变更方式", "Membership change"],
        memberRoles: ["成员角色与知识资格", "Member roles and knowledge eligibility"],
        membersDigest: ["成员元数据摘要", "Membership digest"], memberCount: ["成员数", "Member count"], fieldIds: ["输入字段 ID", "Input field IDs"],
        fieldKinds: ["输入类型", "Input kinds"], requiredFieldIds: ["必填字段 ID", "Required input IDs"], optionCounts: ["选择项数量", "Option counts"],
        nodeIds: ["节点 ID", "Node IDs"], nodeKinds: ["节点类型", "Node kinds"], nodeOwners: ["节点负责人", "Node owners"],
        nodeSourceRefs: ["原生来源引用", "Native source references"],
        instructionNodeIds: ["含指令节点", "Nodes with instructions"], definitionDigest: ["定义摘要", "Definition digest"], recoveryPolicyDigest: ["恢复策略摘要", "Recovery policy digest"],
        inputIds: ["本次输入 ID", "Submitted input IDs"], inputValueLengths: ["输入字符数", "Input character counts"], inputsDigest: ["输入摘要", "Inputs digest"],
        localIntegration: ["本地合入", "Local integration"] };
      let scopeText = lang === "zh" ? "对象、版本和权限变化绑定本次原生请求；控制受理不代表任务完成。"
        : "Targets, revisions and permission changes bind this native request; acceptance does not prove completion.";
      if (action === "cli_terminal_start") scopeText = lang === "zh"
        ? "在所示会话启动 Codex CLI。工作目录留空时使用项目目录。"
        : "Start Codex CLI in this session. A blank working directory uses the project directory.";
      if (action === "session_create") scopeText = lang === "zh" ? "为所示 Agent 创建会话，保持当前会话。"
        : "Create a session for this agent and keep the current session active.";
      if (action === "task_session_cleanup") scopeText = lang === "zh" ? "仅删除所示任务的会话，保留任务回执和工作区。"
        : "Delete only this task's session and keep the task receipt and workspace.";
      if (action === "task_cleanup") scopeText = lang === "zh"
        ? "按预览清理所示任务及其可确认的独占资源。团队运行仅移除助理中的关联。"
        : "Clean up the selected tasks and their verified exclusive resources. Team runs keep their source resources.";
      return [title, scopeText,
        ...Object.entries(targets as Record<string, string>).map(([key, value]) => `${targetLabels[key]?.[lang === "zh" ? 0 : 1] ?? key}: ${value}`),
        `${lang === "zh" ? "修改字段" : "Changed fields"}: ${(summary.assistantChangedFields as string[]).join(", ")}`,
        `${lang === "zh" ? "范围与权限变化" : "Scope and permission changes"}:`,
        ...(action === "team_update" && previewRecord(summary.assistantDelta) && Object.hasOwn(summary.assistantDelta, "memberRoles")
          ? [lang === "zh" ? "成员角色逐项绑定成员记录与 Agent；knowledgeReviewEligible 仅表示知识审核、评分及 ACL 管理的角色资格。实际访问仍受原生 ACL、owner、团队及工具策略限制。"
            : "Each role binds its membership and agent. knowledgeReviewEligible denotes role eligibility for knowledge review, rating and ACL management; actual access remains subject to native ACL, owner, team and tool policies."] : []),
        ...Object.entries(summary.assistantDelta as Record<string, unknown>).map(([key, value]) =>
          `${deltaLabels[key]?.[lang === "zh" ? 0 : 1] ?? key} (${key}): ${quote(value)}`),
        `${lang === "zh" ? "参数摘要" : "Parameter digest"}: ${summary.assistantParametersDigest}`,
        summary.assistantContentOmitted ? (lang === "zh" ? "用户正文未记录；此处仅展示完整对象、结构和权限范围。"
          : "User content is not recorded; complete targets, structure and permission scope are shown here.") : ""].filter(Boolean).join("\n");
    }
    if (action === "agent_archive" && summary.assistantDetailsOmitted === false) {
      if (!agentArchivePreviewIsValid(summary)) return `${title}\n${lang === "zh"
        ? "参数无法核对，请拒绝并重新发起。" : "Arguments cannot be verified. Decline and request again."}`;
      const identity = targets as Record<string, string>;
      return [title, `${lang === "zh" ? "项目" : "Project"}: ${identity.project_id}`, `Agent: ${identity.agent_id}`,
        `${lang === "zh" ? "配置版本" : "Config revision"}: ${identity.expected_config_revision}`,
        `${lang === "zh" ? "请求 ID" : "Request ID"}: ${identity.request_id}`].join("\n");
    }
    if (action === "agent_purge") {
      if (!agentPurgePreviewIsValid(summary)) {
        return `${title}\n${lang === "zh" ? "参数无法核对，请拒绝并重新发起。" : "Arguments cannot be verified. Decline and request again."}`;
      }
      const identity = targets as Record<string, string>;
      return [title, `${lang === "zh" ? "项目" : "Project"}: ${identity.project_id}`,
        `Agent: ${identity.agent_id}`,
        `${lang === "zh" ? "配置版本" : "Config revision"}: ${identity.expected_config_revision}`,
        `${lang === "zh" ? "请求 ID" : "Request ID"}: ${identity.request_id}`,
        lang === "zh" ? "此操作不可恢复：删除 Agent 记录、会话和私有工作区，并清理团队、群聊和模式引用。"
          : "This action is irreversible: delete the agent record, sessions, and private workspace, and clear team, chat room, and mode references."].join("\n");
    }
    if (action === "preference_proposal_accept" || action === "preference_proposal_reject") {
      if (!preferenceProposalPreviewIsValid(summary)) return `${title}\n${lang === "zh" ? "建议内容无法核对，请拒绝并重新查询。" : "The suggestion cannot be verified. Decline and query again."}`;
      const preference = summary.assistantPreference as Record<string, string>;
      const identity = targets as Record<string, string>;
      const labels: Record<string, [string, string]> = { verbosity: ["回复长短", "Response length"],
        question_initiative: ["提问频率", "Question initiative"], address: ["称呼", "Address"],
        humor: ["幽默程度", "Humor"], proactive_contact: ["主动联系频率", "Proactive contact"] };
      const value = JSON.stringify(preference.candidateValue).replace(/[\p{Cf}\p{Cc}\p{Cs}\p{Zl}\p{Zp}]/gu,
        char => Array.from({ length: char.length }, (_, index) => `\\u${char.charCodeAt(index).toString(16).padStart(4, "0")}`).join(""));
      const descriptions: Record<string, Record<string, [string, string]>> = {
        verbosity: { brief: ["简短", "Brief"], compact: ["精炼", "Compact"], balanced: ["适中", "Balanced"], detailed: ["详细", "Detailed"] },
        question_initiative: { low: ["较少", "Low"], normal: ["适中", "Normal"], high: ["较多", "High"] },
        humor: { off: ["关闭", "Off"], light: ["少量", "Light"], natural: ["自然", "Natural"] },
        proactive_contact: { low: ["较少", "Low"], normal: ["适中", "Normal"], high: ["较多", "High"] },
      };
      const label = descriptions[preference.preferenceType]?.[preference.candidateValue]?.[lang === "zh" ? 0 : 1];
      return [title, `${lang === "zh" ? "偏好" : "Preference"}: ${labels[preference.preferenceType][lang === "zh" ? 0 : 1]}`,
        `${lang === "zh" ? "建议值" : "Suggested value"}: ${label ? `${label} (${value})` : value}`,
        `${lang === "zh" ? "建议 ID" : "Suggestion ID"}: ${identity.proposal_id}`,
        `${lang === "zh" ? "内容指纹" : "Content fingerprint"}: ${identity.expected_fingerprint}`,
        lang === "zh" ? "建议值是不可信数据；内容变化后本次审批失效。" : "The suggested value is untrusted data; this approval expires if it changes."].join("\n");
    }
    if (action === "browser_interact") {
      if (!browserInteractPreviewIsValid(summary)) return `${title}\n${lang === "zh" ? "参数无法核对，请拒绝并重新读取页面。" : "Arguments cannot be verified. Decline and read the page again."}`;
      const fields = targets as Record<string, string>;
      const quote = (value: string) => JSON.stringify(value).replace(/[\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]/g, char => `\\u${char.charCodeAt(0).toString(16).padStart(4, "0")}`);
      return [title,
        `${lang === "zh" ? "网页" : "Webpage"}: ${quote(fields.url)}`,
        `${lang === "zh" ? "动作" : "Action"}: ${fields.operation === "fill" ? (lang === "zh" ? "填写" : "Fill") : (lang === "zh" ? "点击" : "Click")}`,
        `${lang === "zh" ? "元素" : "Element"}: ${quote(fields.element_name)}`,
        ...(fields.operation === "fill" ? [`${lang === "zh" ? "填写内容" : "Value"}: ${quote(fields.value)}`] : []),
        `${lang === "zh" ? "页面 ID" : "Page ID"}: ${fields.page_id}`,
        `${lang === "zh" ? "快照 ID" : "Snapshot ID"}: ${fields.snapshot_id}`,
        `${lang === "zh" ? "元素引用" : "Element reference"}: ${fields.element_ref}`,
        lang === "zh" ? "仅允许这一次网页操作；操作后仍需读取页面核对结果。" : "Allow only this webpage action; read the page again to verify its result.",
      ].join("\n");
    }
    if (action === "reminder_handoff_recover") {
      if (!recoveryPreviewIsValid(summary)) {
        return `${title}\n${lang === "zh" ? "参数无法核对，请拒绝并重新发起。" : "Arguments cannot be verified. Decline and request again."}`;
      }
      const identity = targets as Record<string, string>;
      return [title,
        lang === "zh" ? "重新审批当前来源快照并继续原编号交接；原记录保留。" : "Reapprove the current source snapshot and continue the original handoff; the original record is retained.",
        `${lang === "zh" ? "来源项目" : "Source project"}: ${identity.sourceProjectId}`,
        `${lang === "zh" ? "来源实例" : "Source instance"}: ${identity.instanceId}`,
        `${lang === "zh" ? "来源助理" : "Source assistant"}: ${identity.assistantAgentId}`,
        `${lang === "zh" ? "原操作 ID" : "Original operation ID"}: ${identity.operationId}`,
        `${lang === "zh" ? "原同步 ID" : "Original sync ID"}: ${identity.syncId}`,
        `${lang === "zh" ? "当前来源快照摘要" : "Current source snapshot digest"}: ${identity.sourceSnapshotDigest}`,
        `${lang === "zh" ? "原授权 head" : "Previous authorization head"}: ${identity.previousAuthorizationHead}`,
        lang === "zh" ? "旧进程实际权限与发送者停止尚未证明；不重放已开始或未知的写入。"
          : "The old process's effective permissions and sender shutdown have not been proven; started or unknown writes will not be replayed."].join("\n");
    }
    if (action === "agent_create" && (summary.assistantCreatePreset !== undefined || summary.assistantOperationDescription === "新 Agent 默认没有工具和读写范围，不能保证读取或修改项目；派遣写任务不会自动增加工具权限。")) {
      if (!launcherAgentCreatePreviewIsValid(summary)) {
        return `${title}\n${lang === "zh" ? "参数无法核对，请拒绝并重新发起。" : "Arguments cannot be verified. Decline and request again."}`;
      }
      const identity = targets as Record<string, string>;
      const lines = [title, `${lang === "zh" ? "项目" : "Project"}: ${identity.project_id}`,
        `${lang === "zh" ? "名称" : "Name"}: ${identity.display_name}`,
        `${lang === "zh" ? "模型" : "Model"}: ${identity.model_id}`];
      if (summary.assistantCreatePreset === "project_files_v1") return [...lines,
        `${lang === "zh" ? "工具预设" : "Tool preset"}: project_files_v1`,
        ...(summary.assistantCreateTools as string[]).map(name => `- ${name}`),
        lang === "zh" ? "固定文件工具权限持续生效；写入按当前权限和协作模式审批，edit/yolo 等模式可能自动批准。目标派遣任务的审批只有在完整预览、版本和执行参数均可验证时才能批准。平台允许的动态目录包括项目、Agent 工作区、项目存储、工具目录、系统临时目录和用户配置允许目录，未来可能变化。不能执行命令或测试。"
          : "The file tool permission persists; write approval depends on current permissions and collaboration mode. Edit/yolo modes may approve automatically. Target task approval requires a verifiable complete preview, revision, and execution arguments. Platform allowed directories can include the project, agent workspace, project storage, tools directory, system temporary directories, and user-configured allowed directories; they may change. No command execution or tests."].join("\n");
      return [...lines,
        lang === "zh" ? "新 Agent 默认没有工具和读写范围，不能保证读取或修改项目；派遣写任务不会自动增加工具权限。"
          : "The new agent has no tools or read/write scopes by default, so it cannot be assumed to read or modify the project. Dispatching a write task does not grant tools."].join("\n");
    }
    if (action === "operator_image_upload") {
      if (!operatorImageUploadPreviewIsValid(summary)) {
        return `${title}\n${lang === "zh" ? "参数无法核对，请拒绝并重新发起。" : "Arguments cannot be verified. Decline and request again."}`;
      }
      const kind = (targets as Record<string, unknown>).kind;
      return lang === "zh"
        ? `${title}\n选择图片后上传并应用为${kind === "avatar" ? "头像" : "壁纸"}；取消不修改。`
        : `${title}\nChoose an image to upload and apply as your ${kind === "avatar" ? "avatar" : "background"}. Cancel to leave it unchanged.`;
    }
    if (action === "project_lifecycle") {
      if (!projectLifecyclePreviewIsValid(summary)) {
        return `${title}\n${lang === "zh" ? "参数无法核对，请拒绝并重新发起。" : "Arguments cannot be verified. Decline and request again."}`;
      }
      const identity = targets as Record<string, string>;
      const operations: Record<string, [string, string]> = { start: ["启动", "Start"], stop: ["停止", "Stop"], restart: ["重启", "Restart"] };
      return [title, `${lang === "zh" ? "项目" : "Project"}: ${identity.project_id}`,
        `${lang === "zh" ? "操作" : "Operation"}: ${operations[identity.operation][lang === "zh" ? 0 : 1]}`,
        `${lang === "zh" ? "请求 ID" : "Request ID"}: ${identity.request_id}`].join("\n");
    }
    if (action === "platform_cleanup_execute") {
      if (!platformCleanupExecutePreviewIsValid(summary)) {
        return `${title}\n${lang === "zh" ? "参数无法核对，请拒绝并重新发起。" : "Arguments cannot be verified. Decline and request again."}`;
      }
      const identity = targets as Record<string, string>;
      return [title,
        lang === "zh" ? "执行一次性平台清理计划；计划过期、指纹不符或条目已受保护时不会执行。" : "Run the one-shot platform cleanup plan; expired plans, mismatched fingerprints, or newly protected items are not cleaned.",
        `${lang === "zh" ? "计划 ID" : "Plan ID"}: ${identity.planId}`,
        `${lang === "zh" ? "计划指纹" : "Plan fingerprint"}: ${identity.fingerprint}`,
        ...(summary.assistantOperationDescription ? [summary.assistantOperationDescription as string] : []),
      ].join("\n");
    }
    if (action === "branch_cleanup_execute") {
      if (!branchCleanupExecutePreviewIsValid(summary)) {
        return `${title}\n${lang === "zh" ? "参数无法核对，请拒绝并重新发起。" : "Arguments cannot be verified. Decline and request again."}`;
      }
      const scope = targets as { instanceIds: string[]; allowUnmerged: boolean; allowDirty: boolean };
      return [title,
        ...(summary.assistantOperationDescription ? [summary.assistantOperationDescription as string] : []),
        `${lang === "zh" ? "待清理实例" : "Instances to clean up"}:`,
        ...scope.instanceIds.map(id => `- ${id}`),
        `${lang === "zh" ? "允许未合入 main" : "Allow unmerged"}: ${scope.allowUnmerged ? (lang === "zh" ? "是" : "yes") : (lang === "zh" ? "否" : "no")}`,
        `${lang === "zh" ? "允许存在未提交改动" : "Allow uncommitted changes"}: ${scope.allowDirty ? (lang === "zh" ? "是" : "yes") : (lang === "zh" ? "否" : "no")}`,
      ].join("\n");
    }
    if (action === "dispatch_write") {
      if (!dispatchWritePreviewIsValid(summary)) {
        return `${title}\n${lang === "zh" ? "参数无法核对，请拒绝并重新发起。" : "Arguments cannot be verified. Decline and request again."}`;
      }
      const identity = targets as Record<string, string>;
      return [title, `${lang === "zh" ? "项目" : "Project"}: ${identity.project_id}`,
        `Agent: ${identity.agent_id}`, `${lang === "zh" ? "派遣 ID" : "Dispatch ID"}: ${identity.dispatch_id}`,
        `${lang === "zh" ? "申请权限" : "Requested permission"}: workspace_write`,
        ...(summary.assistantTitle ? [`${lang === "zh" ? "任务标题" : "Task title"}: ${summary.assistantTitle}`] : []),
        ...dispatchRequiredToolLines((summary.assistantRequiredTools as string[] | undefined) ?? [], lang),
        lang === "zh" ? "目标项目可能限制实际权限，请以回执为准。" : "The project may restrict effective permission; check the receipt.",
        `${lang === "zh" ? "任务原文" : "Original task"}:`, summary.assistantTask as string].join("\n");
    }
    if (action === "authorization_upgrade" || action === "authorization_recover") {
      const recovering = action === "authorization_recover";
      const valid = recovering ? authorizationRecoverPreviewIsValid(summary) : authorizationUpgradePreviewIsValid(summary);
      if (!valid) {
        return `${title}\n${lang === "zh" ? "参数无法核对，请拒绝并重新发起。" : "Arguments cannot be verified. Decline and request again."}`;
      }
      const { project_id: projectId } = targets as Record<string, string>;
      const scopeLines = (summary.assistantAddedScopes as string[]).map((scope) => `- ${scope}`);
      const project = `${lang === "zh" ? "项目" : "Project"}: ${projectId}`;
      if (recovering) {
        const description = lang === "zh" ? "批准后会为此项目建立新的助理授权身份，仅授予下列权限。"
          : "Approval creates a new assistant authorization identity for this project and grants it only the permissions listed below.";
        return [title, project, description, ...scopeLines].join("\n");
      }
      return [title, project, lang === "zh" ? "新增权限:" : "Added permissions:", ...scopeLines].join("\n");
    }
    const targetLines = targets && typeof targets === "object" && !Array.isArray(targets)
      ? Object.entries(targets).filter(([, value]) => typeof value === "string")
        .slice(0, 20).map(([key, value]) => {
          const historyLabels: Record<string, [string, string]> = {
            sourceProjectId: ["项目", "Project"], instanceId: ["实例", "Instance"], assistantAgentId: ["旧助理", "Previous assistant"], syncId: ["原回执", "Original receipt"],
          };
          const label = (action === "history_import" || action === "affairs_sync") && historyLabels[key] ? historyLabels[key][lang === "zh" ? 0 : 1] : key;
          return `${label}: ${String(value).slice(0, key === "base_url" ? 512 : 160)}`;
        }) : [];
    const fields = Array.isArray(summary.assistantChangedFields) ? summary.assistantChangedFields.slice(0, 20) : [];
    const permissions = Array.isArray(summary.assistantPermissions) ? summary.assistantPermissions.slice(0, 3) : [];
    const plan = summary.assistantPlan;
    const teamPlan = plan && typeof plan === "object" && !Array.isArray(plan)
      ? plan as Record<string, unknown> : null;
    if (action === "team_run" && !teamRunPreviewIsValid(summary)) {
      return `${title}\n${lang === "zh" ? "运行范围无法核对，请拒绝并重新发起。" : "Run scope cannot be verified. Decline and request again."}`;
    }
    const teamLines = action === "team_run" && teamPlan ? teamRunPreviewLines(teamPlan, lang) : [];
    const operationDescription = typeof summary.assistantOperationDescription === "string"
      ? summary.assistantOperationDescription.slice(0, 300) : "";
    return [title, operationDescription, ...targetLines, ...teamLines,
      permissions.length ? `${lang === "zh" ? "授予权限" : "Grant permissions"}: ${permissions.join(", ")}` : "",
      fields.length ? `${lang === "zh" ? "修改字段" : "Changed fields"}: ${fields.join(", ")}` : "",
      summary.assistantDetailsOmitted ? (lang === "zh" ? "部分参数值未展示，请核对本次指令。" : "Values omitted; verify the requested scope.") : "",
    ].filter(Boolean).join("\n");
  }
  const command = String(summary.commandPreview || summary.command || summary.cmd || "").trim();
  const cwd = String(summary.cwdPreview || summary.cwd || "").trim();
  const terminalSessionId = String(summary.terminalSessionId || "").trim();
  const stdinPreview = String(summary.stdinPreview ?? "");
  const stdinChars = Number(summary.stdinChars ?? stdinPreview.length);
  if (command) {
    return [`$ ${command}`, cwd ? `cwd: ${cwd}` : ""].filter(Boolean).join("\n");
  }
  if (terminalSessionId || "stdinPreview" in summary) {
    return [
      terminalSessionId ? `terminal: ${terminalSessionId}` : "",
      `stdin (${Number.isFinite(stdinChars) ? stdinChars : stdinPreview.length} chars):`,
      stdinPreview || "(empty)",
    ].filter(Boolean).join("\n");
  }
  const path = String(summary.pathPreview || summary.file_path || summary.path || "").trim();
  if (path) {
    return path;
  }
  const keys = Array.isArray(summary.argumentKeys)
    ? summary.argumentKeys.map((item) => String(item || "").trim()).filter(Boolean)
    : [];
  if (keys.length) {
    return keys.slice(0, 8).join(", ");
  }
  return toolApprovalDisplayName(toolName, "en");
}

export function toolApprovalSessionGrantDescription(
  scope: Record<string, unknown> | null | undefined,
  lang: "zh" | "en",
  toolName?: string | null,
) {
  // A2b: for shell/file development tools the "A" button grants the tool-level
  // session tier (this tool, this session) — the copy must say exactly that.
  if (approvalGrantMapsToSessionTool(toolName)) {
    return lang === "zh"
      ? "始终：本会话内此工具不再询问"
      : "Always: stop asking for this tool for the rest of this session";
  }
  const kind = String(scope?.kind || "").trim();
  if (kind === "terminal_session") {
    return lang === "zh"
      ? "始终：永久允许此 Agent 对同一终端的后续输入（跨会话、重启后仍有效）"
      : "Always: permanently allow later input for this terminal on this agent (survives sessions and restarts)";
  }
  if (String(toolName || "").trim() === "web_fetch_tool") {
    return lang === "zh"
      ? "始终：永久允许此 Agent 访问同一来源（协议+域名+端口）的网页（跨会话、重启后仍有效）"
      : "Always: permanently allow pages from this origin (scheme+host+port) on this agent (survives sessions and restarts)";
  }
  return lang === "zh"
    ? "始终：永久允许此 Agent 参数完全相同的调用（跨会话、重启后仍有效）"
    : "Always: permanently allow identical-argument calls on this agent (survives sessions and restarts)";
}

/**
 * Shell/file development tools whose always-tier is the tool-level session
 * grant (A2b): exact-args and durable grants never repeat-hit for them, so the
 * "A" button maps to acceptForSessionTool. web_fetch keeps its durable
 * origin-level grant; CUA/network/destructive tools are excluded server-side.
 */
export const APPROVAL_DEV_TOOL_BUNDLE_TOOLS: ReadonlySet<string> = new Set([
  "cli_tool",
  "exec_command",
  "write_stdin",
  "apply_diff_edit_tool",
  "apply_patch_tool",
  "write_file_tool",
]);

export function approvalGrantMapsToSessionTool(toolName: string | null | undefined): boolean {
  return APPROVAL_DEV_TOOL_BUNDLE_TOOLS.has(String(toolName || "").trim());
}

// Decode only JSON string tokens: parsing and reserializing the whole object
// would round large integers. Escape invisible direction controls for review.
export function readableToolApprovalJson(source: string): string {
  return source.replace(/"(?:\\.|[^"\\])*"/g, (token) => {
    try {
      return JSON.stringify(JSON.parse(token)).replace(
        /[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff\u2028\u2029]/g,
        (char) => `\\u${char.charCodeAt(0).toString(16).padStart(4, "0")}`,
      );
    } catch {
      return token;
    }
  });
}

/** Full frozen original/execution arguments for a bound external-task approval. */
export function externalToolApprovalPreviewText(
  preview: SessionExternalToolApprovalPreview,
  lang: "zh" | "en",
): string {
  const zh = lang === "zh";
  return [
    `${zh ? "任务 ID" : "Task ID"}: ${preview.taskId}`,
    `Agent: ${preview.agentId}`,
    `${zh ? "轮次" : "Turn"}: ${preview.turnId}`,
    `${zh ? "调用" : "Call"}: ${preview.callId}`,
    `${zh ? "权限模式" : "Permission preset"}: ${preview.permissionPreset}`,
    `${zh ? "审批要求" : "Approval requirement"}: ${preview.approval}`,
    `${zh ? "风险" : "Risk"}: ${toolApprovalRiskLabel(preview.risk, lang)}`,
    zh ? "完整原始参数:" : "Complete original arguments:",
    readableToolApprovalJson(preview.argumentsJson),
    zh ? "完整执行参数（含默认值）:" : "Complete execution arguments (including defaults):",
    readableToolApprovalJson(preview.executionArgumentsJson),
  ].join("\n");
}

export function toolApprovalCodexTitle(lang: "zh" | "en") {
  return lang === "zh" ? "允许执行？" : "Allow this action?";
}

export function toolApprovalCodexButtonLabels(lang: "zh" | "en") {
  if (lang === "zh") {
    return {
      yes: "是",
      always: "始终（此 Agent）",
      toolSession: "本会话此工具",
      actionWindow: "同意并授权 4 小时",
      no: "否",
      resolving: "处理中…",
    };
  }
  return {
    yes: "Yes",
    always: "Always (this agent)",
    toolSession: "This tool, this session",
    actionWindow: "Allow for 4 hours",
    no: "No",
    resolving: "Resolving…",
  };
}

/** Human-readable remaining authorization window, e.g. "2 小时 13 分". */
export function formatActionWindowRemaining(seconds: number, lang: "zh" | "en") {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  if (lang === "zh") {
    if (hours > 0) return minutes > 0 ? `${hours} 小时 ${minutes} 分` : `${hours} 小时`;
    if (minutes > 0) return `${minutes} 分钟`;
    return "不足 1 分钟";
  }
  if (hours > 0) return minutes > 0 ? `${hours}h ${minutes}m` : `${hours}h`;
  if (minutes > 0) return `${minutes} min`;
  return "<1 min";
}

/** One line per already-delegated low-risk manage action for the approval card. */
export function assistantActionWindowSummary(
  window: {
    eligible?: boolean;
    durationSeconds?: number;
    activeWindows?: Array<{ action: string; remainingSeconds: number }>;
  } | null | undefined,
  lang: "zh" | "en",
): string {
  const active = Array.isArray(window?.activeWindows) ? window!.activeWindows : [];
  if (!active.length) return "";
  const labels: Record<string, [string, string]> = {
    session_create: ["创建会话", "Create session"],
    session_stop: ["停止会话任务", "Stop session turn"],
    session_update: ["更新会话", "Update session"],
  };
  return active
    .map((item) => {
      const label = labels[item.action]?.[lang === "zh" ? 0 : 1] ?? item.action;
      return lang === "zh"
        ? `${label}：授权剩余 ${formatActionWindowRemaining(item.remainingSeconds, lang)}`
        : `${label}: ${formatActionWindowRemaining(item.remainingSeconds, lang)} left`;
    })
    .join("\n");
}
