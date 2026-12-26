import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const here = import.meta.dirname;

function read(relativePath: string) {
  return readFileSync(resolve(here, relativePath), "utf-8");
}

describe("Agent capability entry contract", () => {
  it("uses VUI actions and an explicit confirmation that cannot grant permissions", () => {
    const panel = read("./AgentCapabilityEntryPanel.tsx");

    expect(panel).not.toMatch(/<button[\s>]/);
    expect(panel).not.toContain("renderers/shadcn");
    expect(panel).toContain("<VDialog");
    expect(panel).toContain("<VConfirmDialog");
    expect(panel).toContain("metadata: { capabilityTemplateId: templateId }");
    expect(panel).toContain("expectedUpdatedAt");
    expect(panel).toContain("expectedConfigRevision");
    expect(panel).toContain("不会授予新工具");
    expect(panel).toContain("executedAgentTools");
    expect(panel).toContain("networkRequests");
    expect(panel).toContain("<VCheckbox");
    expect(panel).toContain("onStageMissingTools");
    expect(panel).toContain("仅填草稿");
    expect(panel).toContain("不会保存或授权");
    expect(panel).toContain("保存工具配置");
    expect(panel).not.toContain("配置 → 工具与记忆 → 工具");
    expect(panel).not.toContain("updateToolPolicyMutation");
    expect(panel).not.toContain("saveToolPolicy");
    expect(panel).not.toContain("/tool-policy");
  });

  it("stages tools only through a pure allowedTools draft helper", () => {
    const helper = read("./agentCapabilityToolDraft.ts");

    expect(helper).toContain("stageCapabilityToolsInAllowlistDraft");
    expect(helper).toContain("allowedTools: sortedIds");
    expect(helper).toContain("blockedTools");
    expect(helper).not.toMatch(/blockedTools:\s*\[/);
    expect(helper).not.toContain("fetch(");
    expect(helper).not.toContain("updateAgent");
  });

  it("calls the read-only diagnostics and bounded probe endpoints", () => {
    const api = read("../../api/agentCapabilities.ts");

    expect(api).toContain("/api/agents/capabilities/templates");
    expect(api).toContain("/capabilities");
    expect(api).toContain("/capabilities/probe");
    expect(api).toContain("fetchJsonWithTimeout");
    expect(api).toContain("draftAllowlistEligible");
  });

  it("presents diagnostics in user-facing language", () => {
    const panel = read("./AgentCapabilityEntryPanel.tsx");

    expect(panel).toContain("probeStatusLabel");
    expect(panel).toContain("probeCheckLabel");
    expect(panel).toContain("permissionPresetLabel");
    expect(panel).toContain("只保存能力模板选择");
    expect(panel).not.toContain("仅写入 Agent metadata.capabilityTemplateId");
    expect(panel).not.toContain("PATCH");
    expect(panel).not.toContain("raw log");
    expect(panel).not.toContain("WorkRun 快照");
  });

  it("hands staged tools to the real Tools editor without saving or mutating the legacy AgentsRoute draft", () => {
    const route = read("../AgentsRoute.tsx");
    const toolsRoute = read("../ToolsRoute.tsx");

    expect(route).toContain("<AgentCapabilityEntryPanel");
    expect(route).toContain("updatedAgentWorkspaceCache(current, updated)");
    expect(route).toContain("configDirty || configDraftPresenceDirty");
    expect(route).toContain("stageCapabilityToolsInAllowlistDraft");
    expect(route).toContain("onStageMissingTools");
    expect(route).toContain("createAgentCapabilityToolDraftHandoff(selectedAgent, plan.additions)");
    expect(route).toContain("AGENT_CAPABILITY_TOOL_DRAFT_HANDOFF_KEY");
    expect(route).toContain("navigate(selectedAgentToolConfigRoute, {");
    expect(route).not.toContain("setToolPolicyDraft((current) => stageCapabilityToolsInAllowlistDraft(current, tools).nextDraft)");
    expect(toolsRoute).toContain("readAgentCapabilityToolDraftHandoffFromRouteState(location.state)");
    expect(toolsRoute).toContain("stageCapabilityToolNamesInAllowlistDraft(current, eligibleNames).nextDraft");
    expect(toolsRoute).toContain("toolPolicyDraftEqualsDraft(current, previous.baseline)");
    expect(toolsRoute).toContain("saveToolPolicy");
  });
});
