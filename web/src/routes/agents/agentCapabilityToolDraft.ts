import type { AgentCapabilityTool } from "../../api/agentCapabilities";
import type { AgentInstance } from "../../api/types";
import { sortedIds, type AgentToolPolicyDraft } from "./agentRouteDraftModel";

export type AgentCapabilityToolDraftPlan = {
  additions: string[];
  nextDraft: AgentToolPolicyDraft;
};

export type AgentCapabilityToolNameDraftPlan = AgentCapabilityToolDraftPlan & {
  skippedBlocked: string[];
};

export const AGENT_CAPABILITY_TOOL_DRAFT_HANDOFF_KEY = "agentCapabilityToolDraft";

export type AgentCapabilityToolDraftHandoff = {
  version: 1;
  agentId: string;
  expectedUpdatedAt: string;
  expectedConfigRevision: number;
  toolNames: string[];
};

type CapabilityToolDraftAgent = Pick<AgentInstance, "agentId" | "updatedAt" | "configRevision">;

export function isCapabilityToolAllowlistDraftCandidate(
  tool: AgentCapabilityTool,
  draft: AgentToolPolicyDraft,
): boolean {
  if (!tool.draftAllowlistEligible || tool.state !== "policy_not_granted") return false;
  if (!tool.registered || !tool.enabled || !tool.runtimeActive || !tool.llmVisible) return false;
  const name = String(tool.name || "").trim();
  if (!name) return false;
  const allowed = new Set(sortedIds(draft.allowedTools));
  const blocked = new Set(sortedIds(draft.blockedTools));
  return !allowed.has(name) && !blocked.has(name);
}

export function listCapabilityToolsForAllowlistDraft(
  draft: AgentToolPolicyDraft,
  tools: readonly AgentCapabilityTool[],
): AgentCapabilityTool[] {
  return tools.filter((tool) => isCapabilityToolAllowlistDraftCandidate(tool, draft));
}

export function stageCapabilityToolNamesInAllowlistDraft(
  draft: AgentToolPolicyDraft,
  toolNames: readonly string[],
): AgentCapabilityToolNameDraftPlan {
  const names = sortedIds(toolNames.map((name) => String(name || "")));
  const allowed = new Set(sortedIds(draft.allowedTools));
  const blocked = new Set(sortedIds(draft.blockedTools));
  const additions = names.filter((name) => !allowed.has(name) && !blocked.has(name));
  const skippedBlocked = names.filter((name) => blocked.has(name));

  if (!additions.length) {
    return { additions: [], skippedBlocked, nextDraft: draft };
  }

  return {
    additions,
    skippedBlocked,
    nextDraft: {
      ...draft,
      // Preserve the explicit whitelist semantics, including allowedTools=[]:
      // only existing and explicitly selected names are allowed.
      allowedTools: sortedIds([...allowed, ...additions]),
    },
  };
}

export function stageCapabilityToolsInAllowlistDraft(
  draft: AgentToolPolicyDraft,
  tools: readonly AgentCapabilityTool[],
): AgentCapabilityToolDraftPlan {
  const candidates = tools
    .filter((tool) => isCapabilityToolAllowlistDraftCandidate(tool, draft))
    .map((tool) => tool.name);
  const plan = stageCapabilityToolNamesInAllowlistDraft(draft, candidates);
  return { additions: plan.additions, nextDraft: plan.nextDraft };
}

export function createAgentCapabilityToolDraftHandoff(
  agent: CapabilityToolDraftAgent | null | undefined,
  toolNames: readonly string[],
): AgentCapabilityToolDraftHandoff | null {
  const agentId = String(agent?.agentId || "").trim();
  const expectedUpdatedAt = String(agent?.updatedAt || "").trim();
  const expectedConfigRevision = Number(agent?.configRevision);
  const normalizedToolNames = sortedIds(toolNames.map((name) => String(name || "")));
  if (!agentId || !expectedUpdatedAt || !Number.isInteger(expectedConfigRevision) || expectedConfigRevision < 0 || !normalizedToolNames.length) {
    return null;
  }
  return {
    version: 1,
    agentId,
    expectedUpdatedAt,
    expectedConfigRevision,
    toolNames: normalizedToolNames,
  };
}

export function parseAgentCapabilityToolDraftHandoff(value: unknown): AgentCapabilityToolDraftHandoff | null {
  if (!value || typeof value !== "object" || Array.isArray(value)) return null;
  const record = value as Record<string, unknown>;
  if (record.version !== 1) return null;
  if (typeof record.agentId !== "string" || typeof record.expectedUpdatedAt !== "string") return null;
  if (typeof record.expectedConfigRevision !== "number" || !Number.isInteger(record.expectedConfigRevision) || record.expectedConfigRevision < 0) return null;
  if (!Array.isArray(record.toolNames) || record.toolNames.some((name) => typeof name !== "string")) return null;
  return createAgentCapabilityToolDraftHandoff({
    agentId: record.agentId,
    updatedAt: record.expectedUpdatedAt,
    configRevision: record.expectedConfigRevision,
  }, record.toolNames as string[]);
}

export function readAgentCapabilityToolDraftHandoffFromRouteState(state: unknown): AgentCapabilityToolDraftHandoff | null {
  if (!state || typeof state !== "object" || Array.isArray(state)) return null;
  return parseAgentCapabilityToolDraftHandoff((state as Record<string, unknown>)[AGENT_CAPABILITY_TOOL_DRAFT_HANDOFF_KEY]);
}

export function withoutAgentCapabilityToolDraftHandoffRouteState(state: unknown): Record<string, unknown> | null {
  if (!state || typeof state !== "object" || Array.isArray(state)) return null;
  const next = { ...(state as Record<string, unknown>) };
  delete next[AGENT_CAPABILITY_TOOL_DRAFT_HANDOFF_KEY];
  return Object.keys(next).length ? next : null;
}

export function isAgentCapabilityToolDraftHandoffCurrent(
  handoff: AgentCapabilityToolDraftHandoff,
  agent: CapabilityToolDraftAgent | null | undefined,
): boolean {
  return Boolean(
    agent
    && agent.agentId === handoff.agentId
    && String(agent.updatedAt || "").trim() === handoff.expectedUpdatedAt
    && Number(agent.configRevision) === handoff.expectedConfigRevision,
  );
}
