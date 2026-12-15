import { describe, expect, it } from "vitest";

import type { AgentConfigWorkspaceAgent, AgentMemoryPolicyOption, AgentToolPolicyOption } from "../../api/types";
import { buildAgentPolicyOptions, distinguishAgentConfigOptions } from "./agentConfigOptionPresentation";

const tool = (policyId: string): AgentToolPolicyOption => ({
  policyId,
  agentCount: 1,
  allowedToolCount: 41,
  preferredToolCount: 0,
  blockedToolCount: 2,
  networkAccess: "inherit",
  mutationAccess: "inherit",
  maxCallsPerTurn: 0,
});
const memory = (policyId: string): AgentMemoryPolicyOption => ({
  policyId,
  agentCount: 1,
  privateMemoryRoot: "workspace/internal/private-memory",
  readSharedGroupCount: 2,
  writeSharedGroupCount: 1,
  readKnowledgeBaseCount: 3,
  proposeKnowledgeBaseCount: 0,
  reviewKnowledgeBaseCount: 0,
  hasInboxPath: false,
});

function owner(agentId: string, displayName: string, toolPolicyId: string, memoryPolicyId: string) {
  return { agentId, displayName, toolPolicyId, memoryPolicyId } as AgentConfigWorkspaceAgent;
}

describe("Agent configuration selector labels", () => {
  it("shows ownership and explicit tool and memory scope while preserving the stored IDs", () => {
    const options = buildAgentPolicyOptions({
      agents: [owner("agent-current", "编辑", "tool-agent-123", "memory-agent-123")],
      toolPolicies: [tool("tool-agent-123")],
      memoryPolicies: [memory("memory-agent-123")],
    }, "agent-current", "zh");

    expect(options.tools).toEqual([{ value: "tool-agent-123", label: "当前 Agent 使用 · 允许 41 项，阻止 2 项" }]);
    expect(options.memory).toEqual([{
      value: "memory-agent-123",
      label: "当前 Agent 使用 · 私人记忆 · 共享组读 2 / 写 1 · 可读知识库 3 个",
    }]);
  });

  it("distinguishes same-name Agents with identical scope without showing policy identifiers", () => {
    const options = buildAgentPolicyOptions({
      agents: [owner("agent-a", "Editor", "tool-a", "memory-a"), owner("agent-b", "Editor", "tool-b", "memory-b")],
      toolPolicies: [tool("tool-a"), tool("tool-b")],
      memoryPolicies: [memory("memory-a"), memory("memory-b")],
    }, "agent-current", "en");

    expect(options.tools).toEqual([
      { value: "tool-a", label: "Editor · 41 allowed, 2 blocked (1)" },
      { value: "tool-b", label: "Editor · 41 allowed, 2 blocked (2)" },
    ]);
    expect(options.memory.map(({ label }) => label)).toEqual([
      "Editor · Private memory · Shared groups: 2 read / 1 write · 3 readable knowledge bases (1)",
      "Editor · Private memory · Shared groups: 2 read / 1 write · 3 readable knowledge bases (2)",
    ]);
  });

  it("labels duplicate templates and leaves unique choices unchanged", () => {
    expect(distinguishAgentConfigOptions([
      { value: "alpha", label: "编辑" },
      { value: "beta", label: "编辑" },
      { value: "gamma", label: "翻译" },
    ], "zh")).toEqual([
      { value: "alpha", label: "编辑（1）" },
      { value: "beta", label: "编辑（2）" },
      { value: "gamma", label: "翻译" },
    ]);
  });
});
