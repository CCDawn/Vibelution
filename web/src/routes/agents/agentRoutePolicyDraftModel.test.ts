import { describe, expect, it } from "vitest";

import type { AgentConfigWorkspace, AgentConfigWorkspaceAgent } from "../../api/types";
import {
  applyBundleToPolicyDraft,
  defaultMemoryPolicy,
  defaultToolPolicy,
  delegationPolicyDraftEqualsAgent,
  delegationPolicyDraftEqualsDraft,
  delegationPolicyDraftFromAgent,
  membershipDraftEqualsWorkspace,
  membershipDraftFromWorkspace,
  memoryPolicyDraftEqualsAgent,
  memoryPolicyDraftEqualsDraft,
  memoryPolicyDraftFromAgent,
  supervisionPolicyDraftFromAgent,
  toolPolicyDeltaFromDraft,
  toolPolicyDraftEqualsAgent,
  toolPolicyDraftFromAgent,
  toolPolicyMode,
  toolPolicyModeLabel,
} from "./agentRoutePolicyDraftModel";

describe("agentRoutePolicyDraftModel", () => {
  it("maps membership from mode bindings", () => {
    const workspace = {
      modeBindings: {
        chat: { defaultAgentId: "a1", availableAgentIds: ["a1", "a2"] },
        research: { pool: ["a1"] },
        supervised_evolution: { slots: { reviewer: "a1" } },
        self_evolution: { slots: {} },
      },
    } as AgentConfigWorkspace;
    const agent = { agentId: "a1" } as AgentConfigWorkspaceAgent;
    const draft = membershipDraftFromWorkspace(workspace, agent);
    expect(draft.chatDefault).toBe(true);
    expect(draft.chatAvailable).toBe(true);
    expect(draft.researchPool).toBe(true);
    expect(draft.supervisedSlot).toBe("reviewer");
    expect(membershipDraftEqualsWorkspace(draft, workspace, agent)).toBe(true);
  });

  it("normalizes tool policy draft and computes deltas", () => {
    const agent = {
      agentId: "a1",
      toolPolicy: {
        allowedTools: ["read_file"],
        preferredTools: ["read_file"],
        blockedTools: ["shell"],
        readScopes: ["private"],
        writeScopes: ["private"],
      },
    } as AgentConfigWorkspaceAgent;
    const draft = toolPolicyDraftFromAgent(agent);
    expect(toolPolicyMode(draft, "read_file")).toBe("allowed");
    expect(toolPolicyMode(draft, "shell")).toBe("blocked");
    expect(toolPolicyModeLabel("allowed", "zh")).toBe("允许");

    const next = {
      ...draft,
      allowedTools: ["read_file", "write_file"],
      blockedTools: [],
    };
    const delta = toolPolicyDeltaFromDraft(next, agent);
    expect(delta.grantTools).toEqual(["write_file"]);
    expect(delta.unblockTools).toEqual(["shell"]);
    expect(toolPolicyDraftEqualsAgent(draft, agent)).toBe(true);
  });

  it("maps memory and runtime policy drafts", () => {
    const agent = {
      agentId: "a1",
      memoryPolicy: {
        readSharedGroups: ["project"],
        writeSharedGroups: [],
        readKnowledgeBaseIds: ["kb1"],
        proposeKnowledgeBaseIds: [],
        reviewKnowledgeBaseIds: [],
        rateKnowledgeBaseIds: [],
      },
      metadata: {
        delegationPolicy: {
          allowSubagents: true,
          maxConcurrent: 2,
          maxDepth: 1,
          allowWakeMessages: true,
          allowedContextModes: ["isolated", "fork"],
        },
        supervisionPolicy: {
          supervisionEnabled: true,
          requiresReview: true,
          reviewMode: "required",
          evidenceLevel: "strict",
        },
      },
    } as AgentConfigWorkspaceAgent;

    const memory = memoryPolicyDraftFromAgent(agent);
    expect(memory.readSharedGroups).toEqual(["project"]);
    expect(memory.readKnowledgeBaseIds).toEqual(["kb1"]);
    expect(memory.enabled).toBe(true);
    expect(memoryPolicyDraftEqualsAgent(memory, agent)).toBe(true);
    expect(memoryPolicyDraftEqualsAgent({ ...memory, enabled: false }, agent)).toBe(false);

    const disabledAgent = {
      ...agent,
      memoryPolicy: { ...agent.memoryPolicy, enabled: false },
    } as AgentConfigWorkspaceAgent;
    const disabledDraft = memoryPolicyDraftFromAgent(disabledAgent);
    expect(disabledDraft.enabled).toBe(false);
    expect(memoryPolicyDraftEqualsAgent(disabledDraft, disabledAgent)).toBe(true);
    expect(memoryPolicyDraftEqualsDraft(memory, disabledDraft)).toBe(false);
    expect(memoryPolicyDraftEqualsDraft(disabledDraft, disabledDraft)).toBe(true);

    const delegation = delegationPolicyDraftFromAgent(agent);
    expect(delegation).toEqual({ allowWakeMessages: true });
    expect(delegationPolicyDraftEqualsAgent({ allowWakeMessages: true }, agent)).toBe(true);
    expect(delegationPolicyDraftEqualsDraft({ allowWakeMessages: true }, { allowWakeMessages: false })).toBe(false);

    const supervision = supervisionPolicyDraftFromAgent(agent);
    expect(supervision.reviewMode).toBe("required");
    expect(supervision.evidenceLevel).toBe("strict");

    expect(defaultToolPolicy("x").policyId).toBe("x");
    expect(defaultMemoryPolicy("m").policyId).toBe("m");
    expect(defaultMemoryPolicy("m").enabled).toBe(true);
  });
});

describe("coding tool bundle", () => {
  const coding = {
    bundleId: "coding", toolNames: ["read_file_tool", "apply_patch_tool"],
    preferredToolNames: ["apply_patch_tool"],
  } as Parameters<typeof applyBundleToPolicyDraft>[1];
  const draft = {
    ...toolPolicyDraftFromAgent(null), readScopes: [], writeScopes: [],
    allowedTools: ["glob_tool"], blockedTools: ["apply_patch_tool"],
  };

  it("preserves blocked edits without granting write access during merge", () => {
    const merged = applyBundleToPolicyDraft(draft, coding, "merge");
    expect(merged.allowedTools).toEqual(["glob_tool", "read_file_tool"]);
    expect(merged.preferredTools).not.toContain("apply_patch_tool");
    expect(merged.writeScopes).toEqual([]);
  });

  it("adds private access for enabled edits and keeps existing scopes", () => {
    const merged = applyBundleToPolicyDraft({ ...draft, blockedTools: [], readScopes: ["shared"] }, coding, "merge");
    expect(merged.readScopes).toEqual(["private", "shared"]);
    expect(merged.writeScopes).toEqual(["private"]);
    const replaced = applyBundleToPolicyDraft(draft, coding, "replace");
    expect(replaced.allowedTools).toEqual(["apply_patch_tool", "read_file_tool"]);
    expect(replaced.blockedTools).toEqual([]);
    expect(replaced.writeScopes).toEqual(["private"]);
  });
});
