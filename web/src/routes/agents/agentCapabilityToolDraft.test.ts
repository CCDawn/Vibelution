import { describe, expect, it } from "vitest";

import type { AgentCapabilityTool } from "../../api/agentCapabilities";
import type { AgentToolPolicyDraft } from "./agentRouteDraftModel";
import {
  AGENT_CAPABILITY_TOOL_DRAFT_HANDOFF_KEY,
  createAgentCapabilityToolDraftHandoff,
  isAgentCapabilityToolDraftHandoffCurrent,
  listCapabilityToolsForAllowlistDraft,
  parseAgentCapabilityToolDraftHandoff,
  readAgentCapabilityToolDraftHandoffFromRouteState,
  stageCapabilityToolNamesInAllowlistDraft,
  stageCapabilityToolsInAllowlistDraft,
  withoutAgentCapabilityToolDraftHandoffRouteState,
} from "./agentCapabilityToolDraft";

function tool(name: string, overrides: Partial<AgentCapabilityTool> = {}): AgentCapabilityTool {
  return {
    name,
    role: "required",
    state: "policy_not_granted",
    ready: false,
    registered: true,
    source: "builtin",
    enabled: true,
    runtimeActive: true,
    llmVisible: true,
    permissionTier: "read",
    requiresExplicitAllow: true,
    dependency: { available: true },
    detail: "Tool is not assigned to the Agent",
    actionKind: "review_permissions",
    draftAllowlistEligible: true,
    ...overrides,
  };
}

function draft(overrides: Partial<AgentToolPolicyDraft> = {}): AgentToolPolicyDraft {
  return {
    allowedTools: [],
    preferredTools: ["preferred_existing_tool"],
    blockedTools: ["blocked_tool"],
    readScopes: ["workspace"],
    writeScopes: ["workspace/artifacts"],
    ...overrides,
  };
}

describe("agent capability tool policy draft staging", () => {
  it("keeps an explicit empty allowlist explicit and adds only selected eligible tools", () => {
    const current = draft();
    const plan = stageCapabilityToolsInAllowlistDraft(current, [
      tool("grep_search_tool"),
      tool("grep_search_tool"),
      tool("blocked_tool"),
      tool("glob_tool", { state: "policy_restricted", draftAllowlistEligible: false }),
      tool("read_file_tool", { registered: false }),
    ]);

    expect(plan.additions).toEqual(["grep_search_tool"]);
    expect(plan.nextDraft.allowedTools).toEqual(["grep_search_tool"]);
    expect(plan.nextDraft.blockedTools).toBe(current.blockedTools);
    expect(plan.nextDraft.preferredTools).toBe(current.preferredTools);
    expect(plan.nextDraft.readScopes).toBe(current.readScopes);
    expect(plan.nextDraft.writeScopes).toBe(current.writeScopes);
  });

  it("merges into an existing allowlist, excludes already allowed tools, and deduplicates", () => {
    const current = draft({ allowedTools: ["zeta_tool", "grep_search_tool"] });
    const plan = stageCapabilityToolsInAllowlistDraft(current, [
      tool("grep_search_tool"),
      tool("zeta_tool"),
      tool("alpha_tool"),
      tool("alpha_tool"),
    ]);

    expect(plan.additions).toEqual(["alpha_tool"]);
    expect(plan.nextDraft.allowedTools).toEqual(["alpha_tool", "grep_search_tool", "zeta_tool"]);
    expect(plan.nextDraft.blockedTools).toEqual(["blocked_tool"]);
  });

  it("lists only active registered tools denied solely by the allowlist and not blocked in the draft", () => {
    const current = draft({ blockedTools: ["blocked_tool"] });
    const candidates = listCapabilityToolsForAllowlistDraft(current, [
      tool("grep_search_tool"),
      tool("blocked_tool"),
      tool("network_restricted_tool", { state: "policy_restricted", draftAllowlistEligible: false }),
      tool("external_binding_tool", { draftAllowlistEligible: false }),
      tool("disabled_tool", { enabled: false, draftAllowlistEligible: false }),
      tool("already_allowed_tool", { state: "ready", ready: true }),
    ]);

    expect(candidates.map((item) => item.name)).toEqual(["grep_search_tool"]);
  });

  it("returns the existing draft unchanged when nothing new can be staged", () => {
    const current = draft({ allowedTools: ["grep_search_tool"] });
    const plan = stageCapabilityToolsInAllowlistDraft(current, [
      tool("grep_search_tool"),
      tool("blocked_tool"),
    ]);

    expect(plan.additions).toEqual([]);
    expect(plan.nextDraft).toBe(current);
  });

  it("merges handed-off tool names without overwriting existing draft edits or unblocking tools", () => {
    const current = draft({ allowedTools: ["existing_tool"] });
    const plan = stageCapabilityToolNamesInAllowlistDraft(current, [
      "grep_search_tool",
      "grep_search_tool",
      "existing_tool",
      "blocked_tool",
    ]);

    expect(plan.additions).toEqual(["grep_search_tool"]);
    expect(plan.skippedBlocked).toEqual(["blocked_tool"]);
    expect(plan.nextDraft.allowedTools).toEqual(["existing_tool", "grep_search_tool"]);
    expect(plan.nextDraft.preferredTools).toBe(current.preferredTools);
    expect(plan.nextDraft.blockedTools).toBe(current.blockedTools);
    expect(plan.nextDraft.readScopes).toBe(current.readScopes);
    expect(plan.nextDraft.writeScopes).toBe(current.writeScopes);
  });

  it("builds and reads a versioned one-shot handoff bound to the Agent revision", () => {
    const agent = {
      agentId: "agent-research",
      updatedAt: "2026-12-26T08:00:00Z",
      configRevision: 7,
    };
    const handoff = createAgentCapabilityToolDraftHandoff(agent, ["grep_search_tool", "grep_search_tool"]);

    expect(handoff).toEqual({
      version: 1,
      agentId: "agent-research",
      expectedUpdatedAt: "2026-12-26T08:00:00Z",
      expectedConfigRevision: 7,
      toolNames: ["grep_search_tool"],
    });
    expect(readAgentCapabilityToolDraftHandoffFromRouteState({
      [AGENT_CAPABILITY_TOOL_DRAFT_HANDOFF_KEY]: handoff,
      returnFocus: "policy",
    })).toEqual(handoff);
    expect(isAgentCapabilityToolDraftHandoffCurrent(handoff, agent)).toBe(true);
    expect(isAgentCapabilityToolDraftHandoffCurrent(handoff, { ...agent, agentId: "agent-other" })).toBe(false);
    expect(isAgentCapabilityToolDraftHandoffCurrent(handoff, { ...agent, updatedAt: "2026-12-26T08:01:00Z" })).toBe(false);
    expect(isAgentCapabilityToolDraftHandoffCurrent(handoff, { ...agent, configRevision: 8 })).toBe(false);
  });

  it("drops malformed handoff state and removes only its own route-state key", () => {
    expect(parseAgentCapabilityToolDraftHandoff({ version: 2, agentId: "agent-a" })).toBeNull();
    expect(parseAgentCapabilityToolDraftHandoff({
      version: 1,
      agentId: "agent-a",
      expectedUpdatedAt: "2026-12-26T08:00:00Z",
      expectedConfigRevision: 1,
      toolNames: ["grep_search_tool", 7],
    })).toBeNull();
    expect(parseAgentCapabilityToolDraftHandoff({
      version: 1,
      agentId: "agent-a",
      expectedUpdatedAt: "2026-12-26T08:00:00Z",
      expectedConfigRevision: 1.5,
      toolNames: ["grep_search_tool"],
    })).toBeNull();
    expect(createAgentCapabilityToolDraftHandoff({
      agentId: "agent-a",
      updatedAt: "2026-12-26T08:00:00Z",
      configRevision: 1.5,
    }, ["grep_search_tool"])).toBeNull();
    expect(withoutAgentCapabilityToolDraftHandoffRouteState({
      [AGENT_CAPABILITY_TOOL_DRAFT_HANDOFF_KEY]: { version: 1 },
      returnFocus: "policy",
    })).toEqual({ returnFocus: "policy" });
    expect(withoutAgentCapabilityToolDraftHandoffRouteState({
      [AGENT_CAPABILITY_TOOL_DRAFT_HANDOFF_KEY]: { version: 1 },
    })).toBeNull();
  });
});
