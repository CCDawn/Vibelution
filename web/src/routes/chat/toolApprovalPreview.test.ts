import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";

import {
  agentArchivePreviewIsValid,
  agentPurgePreviewIsValid,
  autonomyActionIsKnown,
  autonomyApprovalPreviewIsValid,
  branchCleanupExecutePreviewIsValid,
  platformCleanupExecutePreviewIsValid,
  platformManagementActionIsKnown,
  platformManagementPreviewIsValid,
  preferenceProposalPreviewIsValid,
  managementApprovalActionIsKnown,
  authorizationRecoverPreviewIsValid,
  authorizationUpgradePreviewIsValid,
  browserInteractPreviewIsValid,
  conversationSubscriptionPreviewIsValid,
  dispatchWritePreviewIsValid,
  launcherAgentCreatePreviewIsValid,
  projectLifecyclePreviewIsValid,
  recoveryPreviewIsValid,
  teamRunPreviewIsValid,
  toolApprovalActionPreview,
  toolApprovalCodexButtonLabels,
  toolApprovalCodexTitle,
  toolApprovalDisplayName,
  toolApprovalSessionGrantDescription,
} from "./toolApprovalPreview";

function teamBlueprintSummary() {
  return {
    assistantAction: "team_run", assistantTargets: { project_id: "project-a", name: "验收团队", request_id: "run-a" },
    assistantDetailsOmitted: true,
    assistantPlan: { blueprintVersion: 1, memberCount: 2, workflow: "查证 → 汇总", goalPreview: "核对文档",
      startsImmediately: true, automaticRecovery: false, localIntegration: false,
      members: [
        { memberKey: "research", displayName: "Researcher", role: "查证", modelId: "provider/research-model",
          capabilityPreset: "research_v1", permissionPreset: "auto_review", maxCallsPerTurn: 12,
          tools: ["glob_tool", "grep_search_tool", "read_file_tool", "web_search_tool", "web_fetch_tool", "paper_search_tool"],
          approvalOverrides: { web_search_tool: "never", web_fetch_tool: "never", paper_search_tool: "never" } },
        { memberKey: "report", displayName: "Writer", role: "汇总", modelId: "provider/report-model",
          capabilityPreset: "analysis_v1", permissionPreset: "auto_review", maxCallsPerTurn: 1,
          tools: ["glob_tool", "grep_search_tool", "read_file_tool"], approvalOverrides: {} },
      ],
    },
  };
}

describe("Launcher exact Agent cleanup and dispatch access approvals", () => {
  const archive = { assistantAction: "agent_archive", assistantDetailsOmitted: false, assistantTargets: {
    project_id: "registered:1", agent_id: "agent-1", request_id: "archive-1", expected_config_revision: "9007199254740993" } };
  it("shows every archive identity and lossless revision, and refuses missing binding fields", () => {
    expect(agentArchivePreviewIsValid(archive)).toBe(true);
    for (const lang of ["zh", "en"] as const) {
      const text = toolApprovalActionPreview(archive, "personal_assistant_manage_tool", lang);
      for (const value of Object.values(archive.assistantTargets)) expect(text).toContain(value);
    }
    for (const key of Object.keys(archive.assistantTargets)) {
      const targets = { ...archive.assistantTargets } as Record<string, string>;
      delete targets[key];
      expect(agentArchivePreviewIsValid({ ...archive, assistantTargets: targets })).toBe(false);
    }
    expect(agentArchivePreviewIsValid({ ...archive, assistantDetailsOmitted: true })).toBe(false);
    expect(agentArchivePreviewIsValid({ ...archive, assistantTargets: { ...archive.assistantTargets, force: "true" } })).toBe(false);
    const source = readFileSync(new URL("../desktopPet/LauncherAssistantRoute.tsx", import.meta.url), "utf8");
    expect(source).toContain('summary?.assistantAction === "agent_archive" && !agentArchivePreviewIsValid(summary)');
  });
  it("preserves the legacy ordinary archive rendering", () => {
    const text = toolApprovalActionPreview({ assistantAction: "agent_archive", assistantDetailsOmitted: true,
      assistantTargets: { agent_id: "legacy-agent" } }, "personal_assistant_manage_tool", "zh");
    expect(text).toContain("legacy-agent");
    expect(text).not.toContain("参数无法核对");
  });
  it.each([true, false])("binds only one Agent and the exact requested access=%s", enabled => {
    const summary = { assistantPlatformPreviewVersion: 1, assistantAction: "agent_dispatch_access_set",
      assistantTargets: { project_id: "project-a", request_id: "request-a", agent_id: "agent-a",
        expected_public_config_hash: "a".repeat(64), expected_eligibility_fingerprint: "b".repeat(64) },
      assistantParametersDigest: "c".repeat(64), assistantChangedFields: ["enabled"], assistantDelta: { enabled },
      assistantContentOmitted: false, assistantDetailsOmitted: false };
    expect(managementApprovalActionIsKnown(summary.assistantAction)).toBe(true);
    expect(platformManagementPreviewIsValid(summary)).toBe(true);
    for (const lang of ["zh", "en"] as const) {
      const text = toolApprovalActionPreview(summary, "personal_assistant_manage_tool", lang);
      expect(text).toContain("agent-a");
      expect(text).toContain(String(enabled));
      expect(text).not.toContain("参数无法核对");
    }
    for (const patch of [{ enabled: String(enabled) }, { enabled, allowed_agent_ids: [] }, {}]) {
      expect(platformManagementPreviewIsValid({ ...summary, assistantDelta: patch })).toBe(false);
    }
    for (const key of Object.keys(summary.assistantTargets)) {
      const targets = { ...summary.assistantTargets } as Record<string, string>;
      delete targets[key];
      expect(platformManagementPreviewIsValid({ ...summary, assistantTargets: targets })).toBe(false);
    }
    expect(platformManagementPreviewIsValid({ ...summary, assistantDetailsOmitted: true })).toBe(false);
  });
});

describe("Launcher autonomy approvals use the existing complete VUI preview", () => {
  const actions = ["delegation_goal_create", "delegation_goal_revoke", "dispatch_derived", "research_command", "authorization_reduce", "authorization_revoke"];
  it.each(actions)("registers the exact native action %s and rejects incomplete previews", action => {
    expect(autonomyActionIsKnown(action)).toBe(true);
    expect(managementApprovalActionIsKnown(action)).toBe(true);
    expect(autonomyApprovalPreviewIsValid({ assistantAction: action })).toBe(false);
    expect(toolApprovalActionPreview({ assistantAction: action }, "personal_assistant_manage_tool", "zh")).toContain("无法核对");
  });
  it("renders the entire derived task through the ordinary formatter in both languages", () => {
    const task = "🧭".repeat(11999) + "终";
    const taskTitle = "断线恢复 🧭";
    const tools = Array.from({ length: 32 }, (_, i) => `${String(i).padStart(2, "0")}:-${"X".repeat(116)}`);
    const summary = { assistantAction: "dispatch_derived", assistantAutonomyPreviewVersion: 1, assistantParametersDigest: "a".repeat(64),
      assistantDetailsOmitted: false, assistantTargets: { goal_id: "goal-a", project_id: "project-a", agent_id: "agent-a",
        dispatch_id: "dispatch-a", permission_profile: "workspace_write", title: taskTitle, required_tools: tools }, assistantTask: task, assistantTaskChars: "12000",
      assistantTaskDigest: "b".repeat(64), assistantRequestedPermission: "workspace_write" };
    for (const lang of ["zh", "en"] as const) {
      const text = toolApprovalActionPreview(summary, "personal_assistant_manage_tool", lang);
      expect(text).toContain(task);
      expect(text).toContain(`${lang === "zh" ? "任务标题" : "Task title"}: ${taskTitle}`);
      expect(text).toContain([lang === "zh" ? "必需工具:" : "Required tools:", ...tools.map(name => `- ${name}`)].join("\n"));
      for (const value of ["goal-a", "project-a", "agent-a", "dispatch-a", "workspace_write"]) expect(text).toContain(value);
      expect(text).not.toContain("[object Object]");
    }
  });
  it("cannot disguise autonomy metadata as a legacy action or invent an action alias", () => {
    for (const action of ["agent_update", "delegated_goal_create"]) {
      const text = toolApprovalActionPreview({ assistantAction: action, assistantAutonomyPreviewVersion: 1,
        assistantTargets: { goal_id: "SECRET" } }, "personal_assistant_manage_tool", "zh");
      expect(text).toContain("无法核对");
      expect(text).not.toContain("SECRET");
    }
    expect(managementApprovalActionIsKnown("delegated_goal_create")).toBe(false);
  });
  it("wires completeness into the manual accept gate and full-action surface without altering native policy", () => {
    const source = readFileSync(new URL("../desktopPet/LauncherAssistantRoute.tsx", import.meta.url), "utf8");
    const guard = source.slice(source.indexOf("function approvalAcceptDisabled"), source.indexOf("// Decode only JSON string tokens"));
    expect(guard).toContain("autonomyActionIsKnown(summary?.assistantAction)");
    expect(guard).toContain('Object.hasOwn(summary || {}, "assistantAutonomyPreviewVersion")');
    expect(guard).toContain("!autonomyApprovalPreviewIsValid(summary)");
    expect(source).toContain("fullActionPreview={approval.toolName === \"personal_assistant_manage_tool\" && (autonomyActionIsKnown(");
    expect(source).toContain("approveDisabled={approvalAcceptDisabled(approval)}");
  });
});

describe("Launcher platform approval metadata", () => {
  const summary = { assistantPlatformPreviewVersion: 1, assistantAction: "dispatch_cancel",
    assistantTargets: { project_id: "project-a", dispatch_id: "dispatch-a", native_task_id: "task-a" },
    assistantParametersDigest: "a".repeat(64), assistantChangedFields: ["stopRequested"],
    assistantDelta: { operation: "request_stop" }, assistantContentOmitted: false, assistantDetailsOmitted: false };
  it("requires complete original native identity before reviewing a cancellation", () => {
    expect(platformManagementActionIsKnown("dispatch_cancel")).toBe(true);
    expect(platformManagementPreviewIsValid(summary)).toBe(true);
    for (const lang of ["zh", "en"] as const) {
      const preview = toolApprovalActionPreview(summary, "personal_assistant_manage_tool", lang);
      for (const value of ["project-a", "dispatch-a", "task-a", "a".repeat(64)]) expect(preview).toContain(value);
    }
    for (const invalid of [{ ...summary, assistantPlatformPreviewVersion: "1" },
      { ...summary, assistantPlatformPreviewVersion: 2 }, { ...summary, assistantPlatformPreviewVersion: undefined },
      { ...summary, assistantTargets: { ...summary.assistantTargets, approved: "true" } },
      { ...summary, assistantTargets: { project_id: "project-a", dispatch_id: "dispatch-a" } },
      { ...summary, assistantDetailsOmitted: true }, { ...summary, assistantParametersDigest: "bad" },
      { ...summary, assistantDelta: { operation: "request_stop", approved: true } }]) {
      expect(platformManagementPreviewIsValid(invalid)).toBe(false);
      expect(toolApprovalActionPreview(invalid, "personal_assistant_manage_tool", "zh")).toContain("参数无法核对");
    }
  });
  const platform = (action: string, targets: Record<string, string>, delta: Record<string, unknown>, fields: string[], content = false) => ({
    assistantPlatformPreviewVersion: 1, assistantAction: action, assistantTargets: { project_id: "project-a", request_id: "request-a", ...targets },
    assistantParametersDigest: "a".repeat(64), assistantChangedFields: [...fields].sort(), assistantDelta: delta,
    assistantContentOmitted: content, assistantDetailsOmitted: false });
  const cliSource = { source_session_id: "session-a" };
  const cliTerminal = { ...cliSource, terminal_session_id: "terminal-a" };
  const cliStart = platform("cli_terminal_start", cliSource, {
    operation: "start", agentType: "codex_code", mode: "readonly", cwd: "",
  }, ["terminal"]);
  const cliWorktree = platform("cli_terminal_start", cliSource, {
    ...cliStart.assistantDelta, mode: "worktree", cwd: "/project/.worktrees/codex",
  }, ["terminal"]);
  const cliTask = platform("cli_terminal_task", cliTerminal, {
    operation: "submit_task", taskChars: "22", taskDigest: "dd3d6d549713a87338b9cd4d837e2e7adf1b9f9384365d525f843f911e039e6a",
  }, ["task"], true);
  const cliStop = platform("cli_terminal_stop", cliTerminal, { operation: "stop" }, ["terminal"]);

  it.each([
    [cliStart, "启动 Codex CLI", ["来源会话 ID: session-a", '权限模式 (mode): "readonly"', "工作目录留空时使用项目目录"]],
    [cliWorktree, "启动 Codex CLI", ['权限模式 (mode): "worktree"', '工作目录 (cwd): "/project/.worktrees/codex"']],
    [cliTask, "提交 Codex 任务", ["终端会话 ID: terminal-a", '任务字符数 (taskChars): "22"', "任务摘要 (taskDigest)", "用户正文未记录"]],
    [cliStop, "停止 Codex CLI", ["终端会话 ID: terminal-a", '操作 (operation): "stop"']],
  ] as const)("accepts server-shaped CLI approval metadata for %#", (metadata, title, content) => {
    expect(platformManagementActionIsKnown(metadata.assistantAction)).toBe(true);
    expect(managementApprovalActionIsKnown(metadata.assistantAction)).toBe(true);
    expect(platformManagementPreviewIsValid(metadata)).toBe(true);
    const preview = toolApprovalActionPreview(metadata, "personal_assistant_manage_tool", "zh");
    expect(preview.split("\n")[0]).toBe(title);
    for (const fragment of content) expect(preview).toContain(fragment);
    expect(preview).not.toContain("Summarize the project.");
    expect(toolApprovalActionPreview(metadata, "personal_assistant_manage_tool", "en")).toContain("Source session ID: session-a");
  });

  it("rejects mismatched CLI target identities, permission modes, and task metadata", () => {
    const invalid = [
      { ...cliStart, assistantTargets: cliTask.assistantTargets },
      { ...cliStart, assistantTargets: { ...cliStart.assistantTargets, source_session_id: "session-a\n" } },
      { ...cliStart, assistantTargets: { ...cliStart.assistantTargets, request_id: "request:a" } },
      { ...cliStart, assistantDelta: { ...cliStart.assistantDelta, mode: "unrestricted" } },
      { ...cliStart, assistantDelta: { ...cliStart.assistantDelta, mode: "worktree" } },
      { ...cliStart, assistantDelta: { ...cliStart.assistantDelta, cwd: " /project" } },
      { ...cliStart, assistantDelta: { ...cliStart.assistantDelta, cwd: "/project\u202e" } },
      { ...cliStart, assistantDelta: { ...cliStart.assistantDelta, cwd: "a".repeat(513) } },
      { ...cliStart, assistantDelta: { ...cliStart.assistantDelta, agentType: "other_cli" } },
      { ...cliStart, assistantDelta: { ...cliStart.assistantDelta, operation: "stop" } },
      { ...cliStart, assistantChangedFields: ["task"] },
      { ...cliTask, assistantTargets: cliStart.assistantTargets },
      { ...cliTask, assistantContentOmitted: false },
      { ...cliTask, assistantDelta: { ...cliTask.assistantDelta, task: "hidden content" } },
      { ...cliTask, assistantDelta: { ...cliTask.assistantDelta, taskDigest: "invalid" } },
      ...["0", "01", "4001", 22].map(taskChars => ({ ...cliTask, assistantDelta: { ...cliTask.assistantDelta, taskChars } })),
      { ...cliStop, assistantContentOmitted: true },
      { ...cliStop, assistantDelta: { operation: "stop", cwd: "/project" } },
      { ...cliStop, assistantTargets: { ...cliStop.assistantTargets, terminal_session_id: "" } },
    ];
    for (const metadata of invalid) {
      expect(platformManagementPreviewIsValid(metadata)).toBe(false);
      expect(toolApprovalActionPreview(metadata, "personal_assistant_manage_tool", "zh")).toContain("参数无法核对");
    }
  });

  const sessionCreate = platform("session_create", { agent_id: "agent-a" }, { title: "验收会话", activate: false }, ["session"]);
  const sessionCleanup = { ...summary, assistantAction: "task_session_cleanup",
    assistantTargets: { ...summary.assistantTargets, session_id: "session-a", expected_revision: "9007199254740993" },
    assistantChangedFields: ["session"],
    assistantDelta: { operation: "delete_task_session", preserveTaskReceipt: true, preserveWorkspace: true } };

  it("displays the title and non-activating scope of the new session", () => {
    expect(platformManagementActionIsKnown("session_create")).toBe(true);
    expect(platformManagementPreviewIsValid(sessionCreate)).toBe(true);
    for (const [lang, title, scope] of [
      ["zh", "创建会话", "保持当前会话"],
      ["en", "Create session", "keep the current session active"],
    ] as const) {
      const preview = toolApprovalActionPreview(sessionCreate, "personal_assistant_manage_tool", lang);
      for (const value of [title, scope, "project-a", "request-a", "agent-a", "验收会话", "(activate): false"]) {
        expect(preview).toContain(value);
      }
    }
    expect(platformManagementPreviewIsValid({ ...sessionCreate, assistantDelta: { title: "😀".repeat(120), activate: false } })).toBe(true);
    for (const title of ["", " ", " 业务标题", "😀".repeat(121), "a\nb", "a\u2028b", "a\u2029b", "a\u202eb", "a\ud800b"]) {
      expect(platformManagementPreviewIsValid({ ...sessionCreate, assistantDelta: { title, activate: false } })).toBe(false);
    }
  });

  it("displays the dispatched task session and what cleanup preserves", () => {
    expect(platformManagementActionIsKnown("task_session_cleanup")).toBe(true);
    expect(platformManagementPreviewIsValid(sessionCleanup)).toBe(true);
    for (const [lang, title, scope] of [
      ["zh", "删除派遣任务会话", "仅删除所示任务的会话，保留任务回执和工作区。"],
      ["en", "Delete dispatched task session", "Delete only this task's session and keep the task receipt and workspace."],
    ] as const) {
      const preview = toolApprovalActionPreview(sessionCleanup, "personal_assistant_manage_tool", lang);
      for (const value of [title, scope, ...Object.values(sessionCleanup.assistantTargets), "delete_task_session",
        "(preserveTaskReceipt): true", "(preserveWorkspace): true"]) expect(preview).toContain(value);
    }
  });

  it("displays exact whole-task cleanup targets and rejects altered scope", () => {
    const dispatch = { kind: "dispatch", projectId: "project-a", dispatchId: "dispatch-a" };
    const teamRun = { kind: "team_run", projectId: "project-b", requestId: "request-b", originAction: "flow_start",
      teamId: "team-b", flowId: "flow-b", runId: "run-b" };
    const cleanup = { ...summary, assistantAction: "task_cleanup", assistantTargets: {}, assistantChangedFields: ["task"],
      assistantDelta: { operation: "delete_tasks", targets: [dispatch, teamRun] } };
    expect(platformManagementPreviewIsValid(cleanup)).toBe(true);
    const preview = toolApprovalActionPreview(cleanup, "personal_assistant_manage_tool", "zh");
    for (const value of ["清理助理任务", "独占资源", "dispatch-a", "request-b", "run-b"]) expect(preview).toContain(value);
    for (const targets of [[], [dispatch, { ...dispatch }], [teamRun, { ...teamRun, runId: "other" }],
      [{ ...dispatch, localOnly: true }], [{ ...dispatch, dispatchId: "invalid/id" }],
      [{ ...teamRun, originAction: "session_create" }]]) {
      expect(platformManagementPreviewIsValid({ ...cleanup, assistantDelta: { operation: "delete_tasks", targets } })).toBe(false);
    }
  });

  it("declines missing or altered native session targets and scopes", () => {
    for (const value of [sessionCreate, sessionCleanup]) {
      for (const patch of [{ assistantPlatformPreviewVersion: undefined }, { assistantContentOmitted: true },
        { assistantContentOmitted: undefined }, { assistantDetailsOmitted: true }, { assistantChangedFields: ["session", "workspace"] },
        { assistantDelta: { ...value.assistantDelta, approved: true } }]) {
        const invalid = { ...value, ...patch };
        expect(platformManagementPreviewIsValid(invalid)).toBe(false);
        expect(toolApprovalActionPreview(invalid, "personal_assistant_manage_tool", "en")).toContain("Arguments cannot be verified");
      }
    }
    for (const targets of [{ ...sessionCreate.assistantTargets, request_id: undefined },
      { ...sessionCreate.assistantTargets, session_id: "session-a" }, { ...sessionCreate.assistantTargets, agent_id: "other/agent" }]) {
      expect(platformManagementPreviewIsValid({ ...sessionCreate, assistantTargets: targets })).toBe(false);
    }
    for (const delta of [{ title: "验收会话" }, { title: "验收会话", activate: true }, { title: "验收会话", activate: "false" }]) {
      expect(platformManagementPreviewIsValid({ ...sessionCreate, assistantDelta: delta })).toBe(false);
    }
    for (const targetPatch of [{ session_id: undefined }, { native_task_id: undefined }, { request_id: "request-a" },
      { dispatch_id: "a.b" }, { expected_revision: "0" }, { expected_revision: "01" }, { expected_revision: 1 }]) {
      const invalid = { ...sessionCleanup, assistantTargets: { ...sessionCleanup.assistantTargets, ...targetPatch } };
      expect(platformManagementPreviewIsValid(invalid)).toBe(false);
    }
    for (const deltaPatch of [{ operation: "delete_task" }, { preserveTaskReceipt: false }, { preserveWorkspace: undefined }]) {
      expect(platformManagementPreviewIsValid({ ...sessionCleanup, assistantDelta: { ...sessionCleanup.assistantDelta, ...deltaPatch } })).toBe(false);
    }
  });
  const policyDelta = { allowedTools: ["read_file_tool", "write_file_tool"], preferredTools: ["read_file_tool"], blockedTools: ["exec_command"],
    readScopes: ["private", "shared"], writeScopes: ["private"], allowedCommandKinds: ["read"], networkAccess: "restricted",
    mutationAccess: "workspace", delegationAccess: "assigned_only", approvalOverrides: { write_file_tool: "always" },
    maxCallsPerTurn: "12", maxCallsPerTurnByModelFamily: { "model-family": "7" }, perToolRules: { read_file_tool: { approval: "never" } } };
  const policy = platform("agent_tool_policy_update", { agent_id: "agent-a", expected_config_revision: "9007199254740993",
    expected_agent_updated_at: "2026-11-02T00:00:00Z", expected_policy_fingerprint: "b".repeat(64),
    expected_registry_version: "registry-v1", expected_registry_fingerprint: "c".repeat(64) }, policyDelta, Object.keys(policyDelta));
  const flow = platform("flow_save", { team_id: "team-a", flow_id: "flow-a", expectedRevision: "9007199254740993" }, {
    fieldIds: ["goal"], fieldKinds: ["text"], requiredFieldIds: ["goal"], optionCounts: ["0"], nodeIds: ["work"],
    nodeKinds: ["agent"], nodeOwners: ["agent-a"], nodeSourceRefs: [{}], instructionNodeIds: ["work"], definitionDigest: "b".repeat(64),
    recoveryPolicyDigest: "c".repeat(64) }, ["flow"], true);
  const start = platform("flow_start", { team_id: "team-a", flow_id: "flow-a", expectedRevision: "9007199254740993" }, {
    inputIds: ["goal"], inputValueLengths: { goal: "17" }, inputsDigest: "d".repeat(64), localIntegration: false }, ["values"], true);
  const team = platform("team_update", { team_id: "team-a", expected_team_fingerprint: "b".repeat(64) }, {
    name: "Team", descriptionChars: "10", descriptionDigest: "c".repeat(64), memberAgentIds: ["member-a"], memberIds: [""],
    memberRoles: [{ memberId: "", agentId: "member-a", role: "member", effectiveRole: "member", knowledgeReviewEligible: false }],
    membersMode: "replace", membersDigest: "d".repeat(64), memberCount: "1" }, ["name", "description", "members"], true);
  const acl = (action: string) => ({ ...platform(action, { knowledge_base_id: "team:team-a:kb-a", target_agent_id: "agent-a",
    expected_acl_fingerprint: "c".repeat(64) }, { permissions: ["read", "review"] }, ["permissions"]), assistantPermissions: ["read", "review"] });
  const runtime = platform("runtime_command", { kind: "team_run", resource_id: "run-a", team_id: "team-a", flow_id: "flow-a",
    expected_revision: "9007199254740993" }, { command: "stop" }, ["command"]);
  it.each([runtime, team, policy, acl("knowledge_acl_grant"), acl("knowledge_acl_revoke"), flow, start])("verifies complete %j metadata and displays both languages", value => {
    expect(platformManagementPreviewIsValid(value)).toBe(true);
    for (const lang of ["zh", "en"] as const) {
      const preview = toolApprovalActionPreview(value, "personal_assistant_manage_tool", lang);
      expect(preview).not.toContain("参数无法核对");
      for (const target of Object.values(value.assistantTargets)) expect(preview).toContain(target);
      for (const field of Object.keys(value.assistantDelta)) expect(preview).toContain(field);
    }
  });
  it("keeps exact large revisions and every ToolPolicy permission field visible", () => {
    const zh = toolApprovalActionPreview(policy, "personal_assistant_manage_tool", "zh");
    const en = toolApprovalActionPreview(policy, "personal_assistant_manage_tool", "en");
    for (const text of ["9007199254740993", "read_file_tool", "write_file_tool", "exec_command", "private", "shared", "always", "never", "assigned_only"]) {
      expect(zh).toContain(text); expect(en).toContain(text);
    }
    expect(zh).toContain("联网权限"); expect(en).toContain("Network access");
    expect(zh).not.toContain("9007199254740992");
    expect(platformManagementPreviewIsValid({ ...policy, assistantTargets: { ...policy.assistantTargets, expected_config_revision: 9007199254740993 } })).toBe(false);
    for (const patch of [{ approvalGrants: ["forged"] }, { perToolRules: { read_file_tool: { approval: "never", approvalGrants: ["forged"] } } },
      { blockedCommandPatternsCount: "1", blockedCommandPatternsDigest: "a".repeat(64) }, { allowedTools: ["UNKNOWN TOOL"] },
      { maxCallsPerTurn: 12 }, { unexpectedPermission: "full" }]) {
      const invalid = { ...policy, assistantDelta: { ...policy.assistantDelta, ...patch } };
      expect(platformManagementPreviewIsValid(invalid)).toBe(false);
    }
  });
  it("permits fixed Flow content isolation but rejects missing structure, mismatched inputs or extra targets", () => {
    expect(toolApprovalActionPreview(flow, "personal_assistant_manage_tool", "zh")).toContain("用户正文未记录");
    for (const invalid of [{ ...flow, assistantDelta: { ...flow.assistantDelta, nodeOwners: [] } },
      { ...flow, assistantDelta: { ...flow.assistantDelta, instructionNodeIds: ["unknown"] } },
      { ...flow, assistantDelta: { ...flow.assistantDelta, fieldKinds: [] } },
      { ...flow, assistantContentOmitted: false }, { ...flow, assistantDetailsOmitted: true },
      { ...start, assistantDelta: { ...start.assistantDelta, inputValueLengths: {} } },
      { ...start, assistantDelta: { ...start.assistantDelta, localIntegration: true } },
      { ...team, assistantDelta: { ...team.assistantDelta, memberCount: "2" } },
      { ...runtime, assistantTargets: { ...runtime.assistantTargets, session_id: "extra-session" } },
      { ...runtime, assistantTargets: { ...runtime.assistantTargets, kind: "unknown" } },
      { ...start, assistantTargets: { ...start.assistantTargets, approved: "true" } }]) {
      expect(platformManagementPreviewIsValid(invalid)).toBe(false);
      expect(toolApprovalActionPreview(invalid, "personal_assistant_manage_tool", "en")).toContain("Arguments cannot be verified");
    }
  });
  it("keeps ordinary legacy Team and ACL preview paths without the Launcher marker", () => {
    for (const value of [{ assistantAction: "team_update", assistantTargets: { team_id: "team-a" }, assistantChangedFields: ["name"] },
      { assistantAction: "knowledge_acl_grant", assistantTargets: { knowledge_base_id: "kb-a" }, assistantPermissions: ["read"] }]) {
      expect(platformManagementPreviewIsValid(value)).toBe(false);
      expect(toolApprovalActionPreview(value, "personal_assistant_manage_tool", "zh")).not.toContain("参数无法核对");
    }
  });
  it("shows paired member and lead roles with native role eligibility, without claiming actual ACL access", () => {
    const member = { ...team, assistantDelta: { ...team.assistantDelta, memberIds: ["membership-a"],
      memberRoles: [{ memberId: "membership-a", agentId: "member-a", role: "member", effectiveRole: "member", knowledgeReviewEligible: false }] } };
    const lead = { ...member, assistantDelta: { ...member.assistantDelta,
      memberRoles: [{ memberId: "membership-a", agentId: "member-a", role: " LEAD ", effectiveRole: "lead", knowledgeReviewEligible: true }] } };
    expect(platformManagementPreviewIsValid(member)).toBe(true);
    expect(platformManagementPreviewIsValid(lead)).toBe(true);
    for (const lang of ["zh", "en"] as const) {
      const memberPreview = toolApprovalActionPreview(member, "personal_assistant_manage_tool", lang);
      const leadPreview = toolApprovalActionPreview(lead, "personal_assistant_manage_tool", lang);
      for (const value of ["membership-a", "member-a", "knowledgeReviewEligible"]) {
        expect(memberPreview).toContain(value); expect(leadPreview).toContain(value);
      }
      expect(memberPreview).toContain('"knowledgeReviewEligible": false');
      expect(leadPreview).toContain('"knowledgeReviewEligible": true');
      expect(leadPreview).toContain('"effectiveRole": "lead"');
      expect(leadPreview).not.toBe(memberPreview);
      expect(leadPreview).toContain(lang === "zh" ? "实际访问仍受原生 ACL" : "actual access remains subject to native ACL");
    }
    const role = lead.assistantDelta.memberRoles[0];
    for (const rows of [undefined, [], [{ ...role, memberId: "wrong-membership" }], [{ ...role, agentId: "wrong-agent" }],
      [{ ...role, role: "lead\u202e" }], [{ ...role, effectiveRole: "member" }],
      [{ ...role, knowledgeReviewEligible: "true" }], [{ ...role, extraPermission: true }]]) {
      const invalid = { ...lead, assistantDelta: { ...lead.assistantDelta, memberRoles: rows } };
      expect(platformManagementPreviewIsValid(invalid)).toBe(false);
      expect(toolApprovalActionPreview(invalid, "personal_assistant_manage_tool", "zh")).toContain("参数无法核对");
    }
    expect(platformManagementPreviewIsValid({ ...lead, assistantDetailsOmitted: true })).toBe(false);
  });
  it("requires every native Session, Turn or research source reference for a supervising Flow", () => {
    for (const [kind, source] of [["session", { sessionId: "session-a", turnId: "turn-a", agentId: "source-agent" }],
      ["research", { runId: "research-a", nodeId: "node-a" }]] as const) {
      const supervised = { ...flow, assistantDelta: { ...flow.assistantDelta, fieldIds: [], fieldKinds: [], requiredFieldIds: [], optionCounts: [],
        nodeKinds: [kind], nodeOwners: [""], nodeSourceRefs: [source], instructionNodeIds: [] } };
      expect(platformManagementPreviewIsValid(supervised)).toBe(true);
      for (const value of Object.values(source)) expect(toolApprovalActionPreview(supervised, "personal_assistant_manage_tool", "zh")).toContain(value);
      expect(platformManagementPreviewIsValid({ ...supervised, assistantDelta: { ...supervised.assistantDelta, nodeSourceRefs: [{}] } })).toBe(false);
      expect(platformManagementPreviewIsValid({ ...supervised, assistantDelta: { ...supervised.assistantDelta, nodeSourceRefs: [{ ...source, approved: true }] } })).toBe(false);
    }
  });
});

describe("toolApprovalPreview", () => {
  const purgeSummary = {
    assistantAction: "agent_purge",
    assistantTargets: { project_id: "project-1", agent_id: "agent-1", expected_config_revision: "42", request_id: "purge-1" },
    assistantPurgeIrreversible: true,
    assistantPurgeEffects: ["agent", "sessions", "private_workspace", "team_room_mode_references"],
  };

  it("shows the complete irreversible agent purge request and fixed effects", () => {
    expect(agentPurgePreviewIsValid(purgeSummary)).toBe(true);
    expect(managementApprovalActionIsKnown("agent_purge")).toBe(true);
    const zh = toolApprovalActionPreview(purgeSummary, "personal_assistant_manage_tool", "zh");
    const en = toolApprovalActionPreview(purgeSummary, "personal_assistant_manage_tool", "en");
    for (const value of ["永久删除 Agent", "项目: project-1", "Agent: agent-1", "配置版本: 42", "请求 ID: purge-1",
      "不可恢复", "Agent 记录", "会话", "私有工作区", "团队、群聊和模式引用"]) expect(zh).toContain(value);
    for (const value of ["Permanently delete agent", "Project: project-1", "Agent: agent-1", "Config revision: 42", "Request ID: purge-1",
      "irreversible", "agent record", "sessions", "private workspace", "team, chat room, and mode references"]) expect(en).toContain(value);
    for (const revision of ["0", "9007199254740993", "1".repeat(30)]) {
      const summary = { ...purgeSummary, assistantTargets: { ...purgeSummary.assistantTargets, expected_config_revision: revision } };
      expect(agentPurgePreviewIsValid(summary)).toBe(true);
      expect(toolApprovalActionPreview(summary, "personal_assistant_manage_tool")).toContain(`配置版本: ${revision}`);
    }
    const boundaryTargets = { project_id: "p".repeat(160), agent_id: "a".repeat(128), expected_config_revision: "0", request_id: "r".repeat(96) };
    const boundarySummary = { ...purgeSummary, assistantTargets: boundaryTargets };
    expect(agentPurgePreviewIsValid(boundarySummary)).toBe(true);
    for (const value of Object.values(boundaryTargets)) expect(toolApprovalActionPreview(boundarySummary, "personal_assistant_manage_tool")).toContain(value);
  });

  it("rejects incomplete or altered purge identities, revisions, and effects", () => {
    const targets = purgeSummary.assistantTargets;
    const invalid = [
      { ...purgeSummary, assistantTargets: undefined }, { ...purgeSummary, assistantTargets: [] },
      ...Object.keys(targets).map(key => ({ ...purgeSummary, assistantTargets: Object.fromEntries(Object.entries(targets).filter(([name]) => name !== key)) })),
      { ...purgeSummary, assistantTargets: { ...targets, extra: "forged" } },
      ...["purge.1", "purge:1"].map(request_id => ({ ...purgeSummary, assistantTargets: { ...targets, request_id } })),
      ...["project_id", "agent_id", "request_id"].flatMap(key => ["", "forged\n", "bad/id", "hidden\u202e", "x".repeat(key === "request_id" ? 97 : key === "agent_id" ? 129 : 161)]
        .map(value => ({ ...purgeSummary, assistantTargets: { ...targets, [key]: value } }))),
      ...[undefined, 42, -1, "-1", "+1", "01", "1.0", "1e3", " 1", "1\n", "", "NaN"]
        .map(value => ({ ...purgeSummary, assistantTargets: { ...targets, expected_config_revision: value } })),
      ...[undefined, false, "true"].map(value => ({ ...purgeSummary, assistantPurgeIrreversible: value })),
      ...[undefined, [], [...purgeSummary.assistantPurgeEffects].reverse(), purgeSummary.assistantPurgeEffects.slice(1),
        [...purgeSummary.assistantPurgeEffects, "all_history"], ["agent", "sessions", "private_workspace", "all_history"]]
        .map(value => ({ ...purgeSummary, assistantPurgeEffects: value })),
      { ...purgeSummary, assistantArgumentsInvalid: true }, { ...purgeSummary, assistantDetailsOmitted: true },
    ];
    expect(agentPurgePreviewIsValid(null)).toBe(false);
    expect(agentPurgePreviewIsValid(undefined)).toBe(false);
    expect(agentPurgePreviewIsValid({ ...purgeSummary, assistantAction: "agent_archive" })).toBe(false);
    for (const summary of invalid) {
      expect(agentPurgePreviewIsValid(summary)).toBe(false);
      expect(toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "zh")).toContain("参数无法核对");
      expect(toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "en")).toContain("Arguments cannot be verified");
    }
  });

  it("binds preference decisions to complete pending native values", () => {
    const summary = { assistantAction: "preference_proposal_accept", assistantTargets: { proposal_id: "companion-preference-proposal:123", expected_fingerprint: "a".repeat(64) },
      assistantPreference: { preferenceType: "address", candidateValue: "小明\u202e", status: "pending" } };
    expect(preferenceProposalPreviewIsValid(summary)).toBe(true);
    expect(managementApprovalActionIsKnown(summary.assistantAction)).toBe(true);
    const preview = toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "zh");
    expect(preview).toContain("接受偏好建议"); expect(preview).toContain("称呼"); expect(preview).toContain("\\u202e");
    expect(preview).not.toContain("\u202e"); expect(preview).toContain(summary.assistantTargets.expected_fingerprint);
    expect(toolApprovalActionPreview({ ...summary, assistantAction: "preference_proposal_reject" }, "personal_assistant_manage_tool", "zh")).toContain("拒绝偏好建议");
    for (const invalid of [{ ...summary, assistantArgumentsInvalid: true }, { ...summary, assistantPreference: undefined },
      { ...summary, assistantTargets: { ...summary.assistantTargets, extra: "x" } },
      { ...summary, assistantTargets: { ...summary.assistantTargets, expected_fingerprint: "x".repeat(64) } },
      { ...summary, assistantPreference: { ...summary.assistantPreference, extra: "x" } },
      { ...summary, assistantPreference: { ...summary.assistantPreference, status: "accepted" } },
      { ...summary, assistantPreference: { ...summary.assistantPreference, candidateValue: "x".repeat(41) } },
      { ...summary, assistantPreference: { ...summary.assistantPreference, preferenceType: "humor", candidateValue: "unapproved" } }]) {
      expect(preferenceProposalPreviewIsValid(invalid)).toBe(false);
      expect(toolApprovalActionPreview(invalid, "personal_assistant_manage_tool", "zh")).toMatch(/无法核对/);
    }
    expect(managementApprovalActionIsKnown("arbitrary_action")).toBe(false);
  });
  it("preserves the complete browser target and quotes untrusted page text", () => {
    const targets = { page_id: "8e2731f7-06a2-41db-bfa2-cbe76a099811", snapshot_id: "8e2731f7-06a2-41db-bfa2-cbe76a099812", element_ref: "1", url: "https://www.bilibili.com/", element_name: "搜索\u202e", operation: "fill", value: "机器学习\n第二行" };
    const summary = { assistantAction: "browser_interact", assistantTargets: targets, assistantOperationDescription: "向网页上的所选元素填写所示内容。" };
    expect(browserInteractPreviewIsValid(summary)).toBe(true);
    const preview = toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "zh");
    expect(preview).toContain(targets.page_id);
    expect(preview).toContain(targets.snapshot_id);
    expect(preview).toContain('"机器学习\\n第二行"');
    expect(preview).toContain('"搜索\\u202e"');
    expect(preview).not.toContain("\u202e");
    const fullUrl = "https://www.bilibili.com/?keyword=a%26b#results";
    expect(browserInteractPreviewIsValid({ ...summary, assistantTargets: { ...targets, url: fullUrl } })).toBe(true);
    expect(toolApprovalActionPreview({ ...summary, assistantTargets: { ...targets, url: fullUrl } }, "personal_assistant_manage_tool", "zh")).toContain(fullUrl);
    expect(browserInteractPreviewIsValid({ ...summary, assistantTargets: { ...targets, url: "https://example.com/?" + "x".repeat(8192) } })).toBe(false);
    expect(browserInteractPreviewIsValid({ ...summary, assistantTargets: { ...targets, operation: "click" } })).toBe(false);
    expect(browserInteractPreviewIsValid({ ...summary, assistantTargets: { ...targets, approved: true } })).toBe(false);
    expect(browserInteractPreviewIsValid({ ...summary, assistantTargets: { ...targets, url: "file:///private" } })).toBe(false);
    expect(browserInteractPreviewIsValid({ ...summary, assistantTargets: { ...targets, snapshot_id: "forged" } })).toBe(false);
  });
  it("binds and displays all recovery details without truncation", () => {
    const suffix = "a".repeat(40);
    const summary = { assistantAction: "reminder_handoff_recover", assistantOperationDescription: "重新审批当前来源快照并继续原编号交接；原记录保留。旧进程实际权限与发送者停止尚未证明；不重放已开始或未知的写入。",
      assistantTargets: { sourceProjectId: "p".repeat(160), instanceId: "instance:1", assistantAgentId: "agent-1",
        operationId: `initial-${suffix}`, syncId: `affairs-${suffix}`, sourceSnapshotDigest: "b".repeat(64), previousAuthorizationHead: "c".repeat(64) } };
    expect(recoveryPreviewIsValid(summary)).toBe(true);
    const zh = toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "zh");
    for (const value of Object.values(summary.assistantTargets)) expect(zh).toContain(value);
    for (const value of ["重新授权旧提醒交接", "来源项目", "来源实例", "来源助理", "原操作 ID", "原同步 ID", "当前来源快照摘要", "原授权 head", "旧进程实际权限与发送者停止尚未证明", "不重放已开始或未知的写入"]) expect(zh).toContain(value);
    expect(toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "en")).toContain("sender shutdown have not been proven");
    const invalid = [
      { ...summary, assistantTargets: undefined },
      ...Object.keys(summary.assistantTargets).map(key => ({ ...summary, assistantTargets: Object.fromEntries(Object.entries(summary.assistantTargets).filter(([name]) => name !== key)) })),
      { ...summary, assistantTargets: { ...summary.assistantTargets, extra: "forged" } },
      { ...summary, assistantTargets: { ...summary.assistantTargets, sourceProjectId: "p".repeat(161) } },
      { ...summary, assistantTargets: { ...summary.assistantTargets, instanceId: "instance\nforged" } },
      { ...summary, assistantTargets: { ...summary.assistantTargets, assistantAgentId: "agent\n" } },
      { ...summary, assistantTargets: { ...summary.assistantTargets, operationId: `initial-${"A".repeat(40)}` } },
      { ...summary, assistantTargets: { ...summary.assistantTargets, operationId: `initial-${suffix.slice(1)}` } },
      { ...summary, assistantTargets: { ...summary.assistantTargets, syncId: `affairs-${"d".repeat(40)}` } },
      { ...summary, assistantTargets: { ...summary.assistantTargets, sourceSnapshotDigest: "b".repeat(63) } },
      { ...summary, assistantTargets: { ...summary.assistantTargets, previousAuthorizationHead: `${"c".repeat(64)}\n` } },
      { ...summary, assistantTargets: { ...summary.assistantTargets, previousAuthorizationHead: 42 } },
      { ...summary, assistantOperationDescription: undefined },
      { ...summary, assistantOperationDescription: "重新审批当前来源快照并继续原编号交接；原记录保留。" },
      { ...summary, assistantOperationDescription: `${summary.assistantOperationDescription}\nforged` },
      { ...summary, assistantArgumentsInvalid: true }, { ...summary, assistantDetailsOmitted: true },
    ];
    expect(recoveryPreviewIsValid(null)).toBe(false);
    for (const value of invalid) {
      expect(recoveryPreviewIsValid(value)).toBe(false);
      const preview = toolApprovalActionPreview(value, "personal_assistant_manage_tool", "zh");
      expect(preview).toContain("参数无法核对");
      expect(preview).not.toContain(suffix);
    }
  });
  it("requires and displays every fixed file-tool permission and the dynamic directory boundary", () => {
    const summary = { assistantAction: "agent_create", assistantTargets: { project_id: "project:1", display_name: "Worker", model_id: "model-1" },
      assistantCreatePreset: "project_files_v1", assistantCreateTools: ["glob_tool", "grep_search_tool", "read_file_tool", "apply_diff_edit_tool", "write_file_tool"],
      assistantOperationDescription: "固定文件工具权限持续生效；写入按当前权限和协作模式审批，edit/yolo 等模式可能自动批准。目标派遣任务的审批只有在完整预览、版本和执行参数均可验证时才能批准。平台允许的动态目录包括项目、Agent 工作区、项目存储、工具目录、系统临时目录和用户配置允许目录，未来可能变化。不能执行命令或测试。" };
    expect(launcherAgentCreatePreviewIsValid(summary)).toBe(true);
    const zh = toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "zh");
    const en = toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "en");
    for (const name of summary.assistantCreateTools) { expect(zh).toContain(name); expect(en).toContain(name); }
    for (const value of ["项目存储", "工具目录", "系统临时目录", "用户配置允许目录", "协作模式审批", "edit/yolo", "可能自动批准", "完整预览", "版本和执行参数", "未来可能变化", "不能执行命令或测试"]) expect(zh).toContain(value);
    for (const value of ["project storage", "tools directory", "system temporary directories", "user-configured allowed directories", "collaboration mode", "approve automatically", "complete preview", "revision, and execution arguments", "may change"]) expect(en).toContain(value);
    for (const patch of [{ assistantCreateTools: undefined }, { assistantCreateTools: ["glob_tool"] },
      { assistantCreatePreset: "full_access" }, { assistantOperationDescription: "omitted" }]) {
      expect(launcherAgentCreatePreviewIsValid({ ...summary, ...patch })).toBe(false);
    }
  });
  it("shows the complete Launcher creation project and model in both languages and counts code points", () => {
    const summary = { assistantAction: "agent_create", assistantTargets: {
      project_id: "project:1", display_name: "😀".repeat(120), model_id: "m".repeat(200),
    }, assistantOperationDescription: "新 Agent 默认没有工具和读写范围，不能保证读取或修改项目；派遣写任务不会自动增加工具权限。" };
    expect(launcherAgentCreatePreviewIsValid(summary)).toBe(true);
    const zh = toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "zh");
    const en = toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "en");
    expect(zh).toContain(`模型: ${summary.assistantTargets.model_id}`);
    expect(en).toContain(`Model: ${summary.assistantTargets.model_id}`);
    expect(en).toContain("Project: project:1");
    expect(en).toContain("has no tools or read/write scopes by default");
    expect(en).not.toContain("新 Agent 默认");
    expect(launcherAgentCreatePreviewIsValid({ ...summary, assistantTargets: { ...summary.assistantTargets, display_name: "😀".repeat(121) } })).toBe(false);
    expect(launcherAgentCreatePreviewIsValid({ ...summary, assistantTargets: { ...summary.assistantTargets, model_id: "bad\u202evalue" } })).toBe(false);
    expect(launcherAgentCreatePreviewIsValid({ ...summary, assistantTargets: { project_id: "project:1", display_name: "Worker" } })).toBe(false);
  });
  it("shows the exact project lifecycle request and rejects incomplete details", () => {
    const summary = { assistantAction: "project_lifecycle", assistantTargets: {
      project_id: "project:1", operation: "start", request_id: "request-1",
    } };
    expect(projectLifecyclePreviewIsValid(summary)).toBe(true);
    expect(toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "zh"))
      .toBe("管理项目\n项目: project:1\n操作: 启动\n请求 ID: request-1");
    for (const targets of [undefined, { ...summary.assistantTargets, operation: "force-stop" },
      { ...summary.assistantTargets, project_id: "project\nforged" },
      { ...summary.assistantTargets, request_id: "x".repeat(129) },
      { ...summary.assistantTargets, extra: true }]) {
      const invalid = { ...summary, assistantTargets: targets };
      expect(projectLifecyclePreviewIsValid(invalid)).toBe(false);
      expect(toolApprovalActionPreview(invalid, "personal_assistant_manage_tool", "zh")).toContain("参数无法核对");
    }
  });
  it("shows the entire write dispatch request and rejects misleading or incomplete details", () => {
    const task = `修改这两个文件\n${"长任务".repeat(300)}\n保留其他内容。`;
    const summary = { assistantAction: "dispatch_write", assistantTargets: { project_id: "project-1", agent_id: "agent-1", dispatch_id: "dispatch-1" },
      assistantRequestedPermission: "workspace_write", assistantTask: task };
    expect(dispatchWritePreviewIsValid(summary)).toBe(true);
    const preview = toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "zh");
    expect(preview).toContain("项目: project-1");
    expect(preview).toContain("Agent: agent-1");
    expect(preview).toContain("派遣 ID: dispatch-1");
    expect(preview).toContain("申请权限: workspace_write");
    expect(preview.endsWith(task)).toBe(true);
    for (const invalid of [
      { ...summary, assistantTargets: { ...summary.assistantTargets, agent_id: "agent\nforged" } },
      { ...summary, assistantRequestedPermission: "full_access" },
      { ...summary, assistantTask: "altered\u202Etext" },
      { ...summary, assistantTask: "x".repeat(12001) },
      { ...summary, assistantTask: undefined },
      { ...summary, assistantArgumentsInvalid: true },
    ]) {
      expect(dispatchWritePreviewIsValid(invalid)).toBe(false);
      expect(toolApprovalActionPreview(invalid, "personal_assistant_manage_tool", "zh")).toContain("参数无法核对");
    }
  });
  it("shows the native write dispatch title and every required tool in both languages", () => {
    const task = `检查 🧭 与 e\u0301\n${"保留全文。".repeat(200)}`;
    const summary = { argumentKeys: ["action", "arguments_json"], assistantAction: "dispatch_write",
      assistantTargets: { project_id: "project-a", agent_id: "agent-a", dispatch_id: "dispatch-a" },
      assistantRequestedPermission: "workspace_write", assistantTask: task,
      assistantTitle: "断线恢复 🧭", assistantRequiredTools: ["cli_tool", "read_file_tool"] };
    expect(dispatchWritePreviewIsValid(summary)).toBe(true);
    for (const lang of ["zh", "en"] as const) {
      const text = toolApprovalActionPreview(summary, "personal_assistant_manage_tool", lang);
      expect(text).toContain(`${lang === "zh" ? "任务标题" : "Task title"}: 断线恢复 🧭`);
      expect(text).toContain(`${lang === "zh" ? "必需工具" : "Required tools"}:\n- cli_tool\n- read_file_tool`);
      expect(text.endsWith(task)).toBe(true);
    }
    for (const patch of [{ assistantTitle: "" }, { assistantTitle: "line\nforged" }, { assistantRequiredTools: [] },
      { assistantRequiredTools: ["x", "x"] }, { assistantRequiredTools: ["z", "a"] }, { assistantRequiredTools: ["x.y"] },
      { assistantRequiredTools: Array.from({ length: 33 }, (_, i) => `tool_${i}`) }, { unexpected: "unreviewable" },
      { assistantTargets: { ...summary.assistantTargets, unexpected: "unreviewable" } }]) {
      const invalid = { ...summary, ...patch };
      expect(dispatchWritePreviewIsValid(invalid)).toBe(false);
      expect(toolApprovalActionPreview(invalid, "personal_assistant_manage_tool", "en")).toContain("cannot be verified");
    }
  });
  it("names semantic API operations and shows concrete targets and impact", () => {
    const preview = toolApprovalActionPreview({ assistantAction: "provider_update",
      assistantTargets: { provider_id: "local-ai" }, assistantChangedFields: ["enabled"],
      assistantOperationDescription: "修改连接名称、启用状态或地址。", assistantDetailsOmitted: true,
    }, "personal_assistant_manage_tool", "zh");
    expect(preview).toContain("修改模型连接");
    expect(preview).toContain("provider_id: local-ai");
    expect(preview).toContain("修改字段: enabled");
    expect(preview).toContain("修改连接名称、启用状态或地址");
    expect(toolApprovalActionPreview({ assistantAction: "session_archive" }, "personal_assistant_manage_tool", "en"))
      .toContain("Archive session");
    expect(toolApprovalActionPreview({ assistantAction: "http_proxy" }, "personal_assistant_manage_tool", "zh"))
      .toContain("参数无法核对");
  });
  it("shows every authorization upgrade scope and exact project in both languages", () => {
    const scopes = ["knowledge:catalog:read", "teams:directory:read", ...Array.from({ length: 20 }, (_, i) => `scope:${i}`)];
    const summary = { assistantAction: "authorization_upgrade", assistantTargets: { project_id: "project-123" }, assistantAddedScopes: scopes };
    expect(authorizationUpgradePreviewIsValid(summary)).toBe(true);
    expect(toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "zh")).toBe(
      ["新增项目权限", "项目: project-123", "新增权限:", ...scopes.map((scope) => `- ${scope}`)].join("\n"));
    expect(toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "en")).toBe(
      ["Add project permissions", "Project: project-123", "Added permissions:", ...scopes.map((scope) => `- ${scope}`)].join("\n"));
  });
  it("rejects absent or unsafe authorization upgrade details", () => {
    const good = { assistantAction: "authorization_upgrade", assistantTargets: { project_id: "project-123" }, assistantAddedScopes: ["source:read"] };
    const invalid: Record<string, unknown>[] = [
      { ...good, assistantTargets: undefined }, { ...good, assistantTargets: { project_id: "" } },
      { ...good, assistantTargets: { project_id: "project\nforged" } },
      { ...good, assistantTargets: { project_id: "project\n" } },
      { ...good, assistantTargets: { project_id: "project\u202Eforged" } },
      { ...good, assistantAddedScopes: undefined }, { ...good, assistantAddedScopes: [] },
      { ...good, assistantAddedScopes: ["source:read", 3] }, { ...good, assistantAddedScopes: [""] },
      { ...good, assistantAddedScopes: ["source:read\nforged"] },
      { ...good, assistantAddedScopes: ["source:read\n"] },
      { ...good, assistantAddedScopes: ["source:read\u202E"] },
      { ...good, assistantAddedScopes: Array(1) },
    ];
    invalid.push({ ...good, assistantArgumentsInvalid: true });
    invalid.push({ ...good, assistantAction: "team_run" });
    expect(authorizationUpgradePreviewIsValid(null)).toBe(false);
    for (const summary of invalid) {
      expect(authorizationUpgradePreviewIsValid(summary)).toBe(false);
      if (summary.assistantAction !== "authorization_upgrade") continue;
      expect(toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "zh")).toContain("参数无法核对");
      expect(toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "en")).toContain("Arguments cannot be verified");
    }
  });
  it("explains that recovery authorizes a new identity with the exact listed scopes", () => {
    const scopes = ["source:read", "tasks:read"];
    const summary = { assistantAction: "authorization_recover", assistantRecoveryVersion: 1,
      assistantTargets: { project_id: "project-123" }, assistantAddedScopes: scopes };
    expect(authorizationRecoverPreviewIsValid(summary)).toBe(true);
    expect(toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "zh").split("\n")).toEqual([
      "恢复项目授权", "项目: project-123", "批准后会为此项目建立新的助理授权身份，仅授予下列权限。",
      ...scopes.map(scope => `- ${scope}`),
    ]);
    expect(toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "en").split("\n")).toEqual([
      "Recover project authorization", "Project: project-123",
      "Approval creates a new assistant authorization identity for this project and grants it only the permissions listed below.",
      ...scopes.map(scope => `- ${scope}`),
    ]);
    for (const malformed of [
      { ...summary, assistantRecoveryVersion: undefined }, { ...summary, assistantRecoveryVersion: 2 },
      { ...summary, assistantDetailsOmitted: true }, { ...summary, assistantArgumentsInvalid: true },
      { ...summary, assistantTargets: { project_id: "project-123", other: "hidden" } },
      { ...summary, assistantTargets: { project_id: "project-123\n" } },
      { ...summary, assistantAddedScopes: [] }, { ...summary, assistantAddedScopes: Array(1) },
      { ...summary, assistantAddedScopes: ["source:read\u202e"] },
    ]) {
      expect(authorizationRecoverPreviewIsValid(malformed)).toBe(false);
      expect(toolApprovalActionPreview(malformed, "personal_assistant_manage_tool", "en")).toContain("Arguments cannot be verified");
    }
  });
  it("explains the one-step team run and rejects an incomplete scope", () => {
    const summary = { assistantAction: "team_run", assistantTargets: { name: "验收团队", template_id: "dev-team" },
      assistantPlan: { memberCount: 4, goalPreview: "核对计算结果", startsImmediately: true, automaticRecovery: false, localIntegration: false } };
    const preview = toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "zh");
    expect(preview).toContain("创建团队并运行");
    expect(preview).toContain("核对计算结果");
    expect(preview).toContain("规划师 → 开发 A → 开发 B → 评审员");
    expect(preview).toContain("立即启动");
    expect(preview).toContain("不启用自动恢复、自动合入或部署");
    expect(toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "en")).toContain("Create 4 members");
    expect(toolApprovalActionPreview({ ...summary, assistantPlan: undefined }, "personal_assistant_manage_tool", "zh"))
      .toContain("运行范围无法核对");
  });
  it("previews the ordered blueprint members and their exact native configuration", () => {
    const summary = teamBlueprintSummary();
    expect(teamRunPreviewIsValid(summary)).toBe(true);
    const zh = toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "zh");
    const en = toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "en");
    expect(zh).toContain("核对文档");
    expect(zh).toContain("查证 → 汇总");
    expect(zh).toContain("权限: auto_review");
    expect(zh).toContain("每轮工具调用上限: 12");
    expect(zh).toContain("工具: glob_tool, grep_search_tool, read_file_tool, web_search_tool");
    expect(zh).toContain("自动执行，无需逐次确认: web_search_tool, web_fetch_tool, paper_search_tool");
    expect(zh).toContain("立即启动");
    expect(en).toContain("The last member delivers the final result");
    expect(en).toContain("provider/research-model");
    expect(en).toContain("provider/report-model");
    expect(en).toContain("Calls per turn: 1");
    expect(en.indexOf("Researcher")).toBeLessThan(en.indexOf("Writer"));
  });
  it("rejects incomplete or inconsistent blueprint approval facts", () => {
    const summary = teamBlueprintSummary();
    const plan = summary.assistantPlan;
    const [first, second] = plan.members;
    const withPlan = (patch: Record<string, unknown>) => ({ ...summary, assistantPlan: { ...plan, ...patch } });
    for (const invalid of [
      withPlan({ blueprintVersion: undefined }), withPlan({ blueprintVersion: 2 }),
      withPlan({ members: undefined }), withPlan({ members: [] }), withPlan({ members: Array(2) }),
      withPlan({ memberCount: 1 }), withPlan({ workflow: "汇总 → 查证" }),
      withPlan({ members: [second, first] }), withPlan({ members: [first, { ...second, memberKey: first.memberKey }] }),
      withPlan({ members: [{ ...first, tools: undefined }, second] }),
      withPlan({ members: [{ ...first, tools: ["read_file_tool", "read_file_tool"] }, second] }),
      withPlan({ members: [{ ...first, tools: "read_file_tool" }, second] }),
      withPlan({ members: [{ ...first, tools: ["read_file_tool\n"] }, second] }),
      withPlan({ members: [{ ...first, approvalOverrides: {} }, second] }),
      withPlan({ members: [{ ...first, approvalOverrides: { ...first.approvalOverrides, web_search_tool: "always" } }, second] }),
      withPlan({ members: [{ ...first, approvalOverrides: { web_fetch_tool: "never", paper_search_tool: "never", cli_tool: "never" } }, second] }),
      withPlan({ members: [first, { ...second, approvalOverrides: { read_file_tool: "never" } }] }),
      withPlan({ members: [{ ...first, permissionPreset: "full_access" }, second] }),
      withPlan({ members: [{ ...first, permissionPreset: "unknown" }, second] }),
      withPlan({ members: [{ ...first, modelId: "provider\u202eresearch" }, second] }),
      withPlan({ members: [{ ...first, capabilityPreset: "unbounded" }, second] }),
      withPlan({ members: [{ ...first, maxCallsPerTurn: true }, second] }),
      withPlan({ members: [{ ...first, maxCallsPerTurn: 33 }, second] }),
      withPlan({ members: [{ ...first, overwriteAgent: "agent-a" }, second] }),
      withPlan({ automaticRecovery: true }), withPlan({ localIntegration: true }),
      { ...summary, assistantTargets: { ...summary.assistantTargets, project_id: "project-a\n" } },
      { ...summary, assistantTargets: { ...summary.assistantTargets, template_id: "dev-team" } },
      { ...summary, assistantOperationDescription: "forged preview" },
    ]) {
      expect(teamRunPreviewIsValid(invalid)).toBe(false);
      expect(toolApprovalActionPreview(invalid, "personal_assistant_manage_tool", "zh")).toContain("运行范围无法核对");
    }
    const source = readFileSync(new URL("../desktopPet/LauncherAssistantRoute.tsx", import.meta.url), "utf8");
    expect(source).toContain('summary?.assistantAction === "team_run" && !teamRunPreviewIsValid(summary)');
    expect(source.split("\n").find(line => line.includes("fullActionPreview="))).toContain('"team_run"');
  });
  it("declines legacy session creation metadata without the frozen platform preview", () => {
    const summary = { assistantAction: "session_create", assistantTargets: { agent_id: "agent-a", title: "Acceptance" } };
    expect(toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "zh"))
      .toContain("参数无法核对");
    expect(toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "en"))
      .toContain("Arguments cannot be verified");
  });
  it("explains invalid or omitted legacy management arguments", () => {
    expect(toolApprovalActionPreview({ assistantAction: "session_delete", assistantArgumentsInvalid: true }, "personal_assistant_manage_tool", "zh"))
      .toContain("参数无法核对");
    expect(toolApprovalActionPreview({ assistantAction: "agent_update", assistantChangedFields: ["tool_policy_json"], assistantDetailsOmitted: true }, "personal_assistant_manage_tool", "en"))
      .toContain("Values omitted");
  });
  it("covers managed write actions with names, targets and changed fields", () => {
    expect(toolApprovalActionPreview(
      { assistantAction: "team_create", assistantTargets: { name: "交付团队", templateId: "dev-team" } },
      "personal_assistant_manage_tool", "zh",
    )).toBe("创建团队\nname: 交付团队\ntemplateId: dev-team");
    expect(toolApprovalActionPreview(
      { assistantAction: "knowledge_ingest", assistantTargets: { inboxSourceId: "isrc-1", ownerType: "team", ownerId: "team-1" } },
      "personal_assistant_manage_tool", "en",
    )).toContain("Ingest knowledge");
    expect(toolApprovalActionPreview(
      { assistantAction: "config_update", assistantChangedFields: ["ui.language", "llm.profiles.primary.model_ref"], assistantDetailsOmitted: true },
      "personal_assistant_manage_tool", "zh",
    )).toContain("修改字段: ui.language, llm.profiles.primary.model_ref");
    // An unknown manage action still renders the refuse-and-retry guidance.
    expect(toolApprovalActionPreview(
      { assistantAction: "config_write" }, "personal_assistant_manage_tool", "zh",
    )).toContain("参数无法核对");
  });

  it("prefers command preview for shell tools like Codex", () => {
    expect(toolApprovalActionPreview({
      commandPreview: "curl https://example.com",
      argumentKeys: ["cmd"],
    }, "web_fetch_tool")).toBe("$ curl https://example.com");
  });

  it("shows cwd and stdin while keeping session grants truthful", () => {
    expect(toolApprovalActionPreview({
      commandPreview: '.\\.venv\\Scripts\\python.exe -c "print(123)"',
      cwdPreview: "C:\\workspace\\repo",
    }, "exec_command")).toContain("cwd: C:\\workspace\\repo");
    expect(toolApprovalActionPreview({
      terminalSessionId: "sandbox-terminal-a",
      stdinPreview: "ORBIT-71\n",
      stdinChars: 9,
    }, "write_stdin")).toContain("stdin (9 chars):\nORBIT-71\n");
    expect(toolApprovalSessionGrantDescription({ kind: "terminal_session" }, "zh"))
      .toContain("同一终端");
  });

  it("falls back to path preview then tool label", () => {
    expect(toolApprovalActionPreview({
      pathPreview: "docs/readme.md",
    }, "read_file_tool")).toBe("docs/readme.md");
    expect(toolApprovalDisplayName("web_fetch_tool", "zh")).toBe("读取网页");
  });

  it("uses Codex-style title and Yes/Always/No labels", () => {
    expect(toolApprovalCodexTitle("zh")).toBe("允许执行？");
    expect(toolApprovalCodexTitle("en")).toBe("Allow this action?");
    expect(toolApprovalCodexButtonLabels("en")).toMatchObject({
      yes: "Yes",
      always: "Always (this agent)",
      no: "No",
    });
    expect(toolApprovalCodexButtonLabels("zh")).toMatchObject({
      yes: "是",
      always: "始终（此 Agent）",
      no: "否",
    });
    expect(toolApprovalSessionGrantDescription({ kind: "exact_arguments" }, "zh"))
      .toContain("永久");
  });
});
it("shows the verified previous assistant for a history import", () => {
  const preview = toolApprovalActionPreview({ assistantAction: "history_import",
    assistantTargets: { sourceProjectId: "fixture-project", instanceId: "fixture-instance", assistantAgentId: "old-pa" },
    assistantOperationDescription: "只读导入所选旧助理的历史会话和附件。" }, "personal_assistant_manage_tool", "zh");
  expect(preview).toContain("导入旧助理历史");
  expect(preview).toContain("项目: fixture-project");
  expect(preview).toContain("旧助理: old-pa");
});
it("shows the verified previous assistant for an affairs sync", () => {
  const preview = toolApprovalActionPreview({ assistantAction: "affairs_sync",
    assistantTargets: { sourceProjectId: "fixture-project", instanceId: "fixture-instance", assistantAgentId: "old-pa" },
    assistantOperationDescription: "同步所选旧助理的个人事务。" }, "personal_assistant_manage_tool", "zh");
  expect(preview).toContain("同步旧助理事务");
  expect(preview).toContain("旧助理: old-pa");
  const recovery = toolApprovalActionPreview({ assistantAction: "affairs_sync",
    assistantTargets: { assistantAgentId: "old-pa", syncId: "affairs-" + "f".repeat(40) },
    assistantOperationDescription: "核对原事务同步回执，不会重新写入事务。" }, "personal_assistant_manage_tool", "zh");
  expect(recovery).toContain("原回执: affairs-");
});

it.each([["avatar", "头像", "avatar"], ["background", "壁纸", "background"]])("shows the reviewed %s upload and cancellation effects", (kind, zhTarget, enTarget) => {
  const summary = { assistantAction: "operator_image_upload", assistantTargets: { kind } };
  const zh = toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "zh");
  const en = toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "en");
  expect(zh).toContain(zhTarget); expect(zh).toContain("上传并应用"); expect(zh).toContain("取消不修改");
  expect(en).toContain(enTarget); expect(en).toContain("upload and apply"); expect(en).toContain("Cancel");
});

it.each([undefined, {}, {kind: "other"}, {kind: "avatar", path: "secret"}, {kind: null}])("rejects unverifiable image upload target %j", assistantTargets => {
  const preview = toolApprovalActionPreview({assistantAction: "operator_image_upload", assistantTargets}, "personal_assistant_manage_tool", "zh");
  expect(preview).toContain("参数无法核对");
  expect(preview).not.toContain("secret");
});

it("requires the complete subscription consent scope and refuses unrecognized or misleading target fields", () => {
  const native = { kind: "native_session", projectId: "project-a", agentId: "agent-a", sessionId: "session-a" };
  const codex = { kind: "codex_desktop", app: "codex", project: "", title: "Research", anchor: "Pinned context" };
  const summary = { argumentKeys: ["action", "arguments_json"], assistantConversationPreviewVersion: 1,
    assistantAction: "conversation_subscribe", assistantTargets: { subscription_id: "watch-1", goal: "Verify the artifact", target: native } };
  expect(conversationSubscriptionPreviewIsValid(summary)).toBe(true);
  expect(toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "en")).toContain("Verify the artifact");
  for (const target of [{ ...native, sessionId: "session-a\n" }, { ...native, projectId: [] },
    { ...codex, title: "Next\nline" }, { ...codex, exec: "invalid" }, { ...codex, anchor: "" }]) {
    const injected = { ...summary, assistantTargets: { ...summary.assistantTargets, target } };
    expect(conversationSubscriptionPreviewIsValid(injected)).toBe(false);
    expect(toolApprovalActionPreview(injected, "personal_assistant_manage_tool", "en")).toContain("Target scope cannot be verified");
  }
  expect(conversationSubscriptionPreviewIsValid({ ...summary, assistantTargets: { ...summary.assistantTargets,
    target: codex, goal: "Verify the artifact\nThen report." } })).toBe(true);
  expect(conversationSubscriptionPreviewIsValid({ ...summary, assistantDetailsOmitted: true })).toBe(false);
});

it("requires the exact project, source session, and terminal for a CLI subscription", () => {
  const target = { kind: "cli_terminal", projectId: "project-a", sessionId: "session-a", terminalSessionId: "terminal-a" };
  const summary = { argumentKeys: ["action", "arguments_json"], assistantConversationPreviewVersion: 1,
    assistantAction: "conversation_subscribe", assistantTargets: { subscription_id: "watch-1", goal: "Verify the artifact", target } };
  expect(conversationSubscriptionPreviewIsValid(summary)).toBe(true);
  for (const identity of [target.projectId, target.sessionId, target.terminalSessionId]) {
    expect(toolApprovalActionPreview(summary, "personal_assistant_manage_tool", "en")).toContain(identity);
  }

  for (const invalid of [
    { kind: target.kind, projectId: target.projectId, terminalSessionId: target.terminalSessionId },
    { ...target, terminalSessionId: ["terminal-a"] },
    { ...target, sessionId: "session-a\n" },
    { ...target, projectId: "" },
    { ...target, agentId: "agent-a" },
  ]) {
    const metadata = { ...summary, assistantTargets: { ...summary.assistantTargets, target: invalid } };
    expect(conversationSubscriptionPreviewIsValid(metadata)).toBe(false);
    expect(toolApprovalActionPreview(metadata, "personal_assistant_manage_tool", "en")).toContain("Target scope cannot be verified");
  }
});

describe("Conversation subscription acceptance criteria", () => {
  const summary = {
    argumentKeys: ["action", "arguments_json"],
    assistantConversationPreviewVersion: 1,
    assistantAction: "conversation_subscribe",
    assistantTargets: {
      subscription_id: "watch-1",
      goal: "Verify the artifact",
      target: { kind: "native_session", projectId: "project-a", agentId: "agent-a", sessionId: "session-a" },
    },
  };
  const withCriteria = (acceptance_criteria: unknown) => ({ ...summary, assistantTargets: { ...summary.assistantTargets, acceptance_criteria } });
  const criterion = { id: "release.docs:v2_0", description: "查看发布文档中的变更列表" };

  it("renders every complete clause in the original order in both languages", () => {
    const criteria = [criterion, { ...criterion, id: criterion.id.toUpperCase() },
      ...Array.from({ length: 6 }, (_, index) => ({ id: `item-${index}`, description: "🧭".repeat(399) + "终" }))];
    const input = withCriteria(criteria);
    expect(conversationSubscriptionPreviewIsValid(input)).toBe(true);
    for (const [lang, header] of [["zh", "验收条件"], ["en", "Acceptance criteria"]] as const) {
      const preview = toolApprovalActionPreview(input, "personal_assistant_manage_tool", lang);
      expect(preview).toContain("Verify the artifact");
      expect(preview).toContain("session-a");
      expect(preview).toContain([header, ...criteria.map(({ id, description }, index) => `${index + 1}. ${id} — ${description}`)].join("\n"));
      expect(toolApprovalActionPreview(summary, "personal_assistant_manage_tool", lang)).not.toContain(header);
    }
  });

  it("rejects malformed clauses or extra parameters before approval", () => {
    for (const criteria of [
      undefined, null, [], ["criterion"], [null], Array(1), criterion,
      [criterion, criterion], [{ ...criterion, source: "hidden" }], [{ id: criterion.id }],
      Array.from({ length: 9 }, (_, index) => ({ ...criterion, id: `item-${index}` })),
      ...["", "a".repeat(65), "id\n", "release/criteria", "标准"].map(id => [{ ...criterion, id }]),
      ...[123, "", "\u00a0", "🧭".repeat(401), "a\nb", "a\u0085b", "a\u2028b", "a\u2029b", "a\u202eb", "a\ud800b"]
        .map(description => [{ ...criterion, description }]),
    ]) {
      expect(conversationSubscriptionPreviewIsValid(withCriteria(criteria))).toBe(false);
      expect(toolApprovalActionPreview(withCriteria(criteria), "personal_assistant_manage_tool", "en")).toContain("Target scope cannot be verified");
    }
    const control = { ...summary, assistantAction: "conversation_control",
      assistantTargets: { subscription_id: "watch-1", command: "pause" } };
    expect(conversationSubscriptionPreviewIsValid(control)).toBe(true);
    expect(conversationSubscriptionPreviewIsValid({ ...control, assistantTargets: { ...control.assistantTargets, acceptance_criteria: [criterion] } })).toBe(false);
  });
});

describe("cleanup approvals", () => {
  const planId = "pcp_" + "a".repeat(32);
  const fingerprint = "b".repeat(64);
  const platformSummary = {
    argumentKeys: ["action", "arguments_json"],
    assistantAction: "platform_cleanup_execute",
    assistantTargets: { planId, fingerprint },
    assistantOperationDescription: "执行个人助理制定的一次性平台清理计划。",
  };
  const branchSummary = {
    argumentKeys: ["action", "arguments_json"],
    assistantAction: "branch_cleanup_execute",
    assistantTargets: { instanceIds: ["worktree:clean", "worktree:dirty"], allowUnmerged: true, allowDirty: false },
    assistantOperationDescription: "删除选中的分支实例。",
  };

  it.each(["branch_cleanup_plan", "branch_cleanup_execute", "platform_cleanup_overview", "platform_cleanup_plan", "platform_cleanup_execute"])(
    "registers the native cleanup action %s",
    action => expect(managementApprovalActionIsKnown(action)).toBe(true),
  );

  it("renders complete platform cleanup approvals and blocks incomplete or forged scopes", () => {
    expect(platformCleanupExecutePreviewIsValid(platformSummary)).toBe(true);
    for (const lang of ["zh", "en"] as const) {
      const text = toolApprovalActionPreview(platformSummary, "personal_assistant_manage_tool", lang);
      expect(text).toContain(planId);
      expect(text).toContain(fingerprint);
      expect(text).not.toContain("无法核对");
      expect(text).not.toContain("cannot be verified");
    }
    for (const invalid of [
      { ...platformSummary, assistantTargets: { planId } },
      { ...platformSummary, assistantTargets: { ...platformSummary.assistantTargets, fingerprint: "f".repeat(63) } },
      { ...platformSummary, assistantTargets: { ...platformSummary.assistantTargets, extra: "x" } },
      { ...platformSummary, assistantDetailsOmitted: true },
      { ...platformSummary, assistantOperationDescription: "" },
      { ...platformSummary, extra: "forged" },
    ]) {
      expect(platformCleanupExecutePreviewIsValid(invalid)).toBe(false);
      expect(toolApprovalActionPreview(invalid, "personal_assistant_manage_tool", "zh")).toContain("参数无法核对");
    }
  });

  it("renders every branch instance and both cleanup overrides", () => {
    expect(branchCleanupExecutePreviewIsValid(branchSummary)).toBe(true);
    const zh = toolApprovalActionPreview(branchSummary, "personal_assistant_manage_tool", "zh");
    for (const value of ["worktree:clean", "worktree:dirty", "允许未合入 main: 是", "允许存在未提交改动: 否"]) expect(zh).toContain(value);
    const en = toolApprovalActionPreview(branchSummary, "personal_assistant_manage_tool", "en");
    expect(en).toContain("Allow unmerged: yes");
    expect(en).toContain("Allow uncommitted changes: no");
    for (const invalid of [
      { ...branchSummary, assistantTargets: { ...branchSummary.assistantTargets, instanceIds: [] } },
      { ...branchSummary, assistantTargets: { ...branchSummary.assistantTargets, allowUnmerged: "yes" } },
      { ...branchSummary, assistantTargets: { ...branchSummary.assistantTargets, allowDirty: null } },
      { ...branchSummary, assistantDetailsOmitted: true },
    ]) {
      expect(branchCleanupExecutePreviewIsValid(invalid)).toBe(false);
      expect(toolApprovalActionPreview(invalid, "personal_assistant_manage_tool", "zh")).toContain("参数无法核对");
    }
  });

  it("names an invalid cleanup plan action instead of showing the generic assistant label", () => {
    const invalid = { argumentKeys: ["action", "arguments_json"], assistantAction: "platform_cleanup_plan", assistantArgumentsInvalid: true };
    const text = toolApprovalActionPreview(invalid, "personal_assistant_manage_tool", "zh");
    expect(text).toContain("制定平台清理计划");
    expect(text).toContain("参数无法核对");
  });
});

describe("desktop approval preview", () => {
  it("separates UIA, model-bound images and local visual marks", () => {
    const preview = (action: string, screenshot = false) => toolApprovalActionPreview(
      { desktop: { action, window: "Editor", screenshot } }, "desktop_control_tool", "zh",
    );
    expect(preview("observe")).toContain("只读取控件文字");
    expect(preview("observe", true)).toContain("窗口截图发送给当前模型");
    expect(preview("skydive_observe")).toContain("共享画面发送给当前模型");
    expect(preview("skydive_mark")).toContain("标注");
    expect(preview("skydive_mark")).not.toContain("发送给");
  });

  it("shows the complete sequence without rendering input text or control characters", () => {
    const summary = { desktop: { action: "sequence", window: "Editor\n\u202Eaction",
      steps: [{ action: "set_value", element: "0", chars: 2 }, { action: "right_click", x: 10, y: 20 }] } };
    const text = toolApprovalActionPreview(summary, "desktop_control_tool", "zh");
    expect(text).toContain("2 步");
    expect(text).toContain("替换文本");
    expect(text).toContain("右键");
    expect(text).not.toContain("\u202E");
    expect(text).not.toContain("\naction");
    expect(toolApprovalDisplayName("desktop_control_tool", "en")).toBe("Desktop control");
  });
});

describe("browser approval", () => {
  it("lists semantic actions and distinguishes conditional image permission", () => {
    const preview = (desktop: Record<string, unknown>) =>
      toolApprovalActionPreview({ desktop: { action: "browser", window: "Chrome", ...desktop } }, "desktop_control_tool", "zh");
    const batch = preview({ steps: [
      { action: "set_value", element: "Search", chars: 7 }, { action: "click", element: "GO" },
    ] });
    expect(batch).toContain("2 步");
    expect(batch).toContain("替换文本 · 控件 Search · 7 个字符");
    expect(batch).toContain("点击控件 · 控件 GO");
    expect(batch).toContain("不截图");
    expect(preview({ screenshot: true })).toContain("仅在没有可用控件时");
  });
});
