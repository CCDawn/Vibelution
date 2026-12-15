import type { AgentConfigWorkspace, AgentConfigWorkspaceAgent } from "../../api/types";
import { agentFunctionalLabel } from "./agentRouteListModel";

type PolicyField = "toolPolicyId" | "memoryPolicyId";
type Lang = "zh" | "en";
type Option = { value: string; label: string };

function policyOwnerLabel(
  owners: AgentConfigWorkspaceAgent[],
  selectedAgentId: string | undefined,
  lang: Lang,
) {
  if (owners.some((owner) => owner.agentId === selectedAgentId)) {
    if (owners.length === 1) {
      return lang === "zh" ? "当前 Agent 使用" : "Used by this Agent";
    }
    return lang === "zh" ? `当前 Agent 与另外 ${owners.length - 1} 个共用` : `Shared with ${owners.length - 1} other Agents`;
  }
  const owner = owners[0];
  if (!owner) {
    return lang === "zh" ? "暂无 Agent 使用" : "Unused";
  }
  const name = owner.displayName?.trim() || agentFunctionalLabel(owner, lang);
  if (owners.length === 1) return name;
  return lang === "zh" ? `${name} 等 ${owners.length} 个 Agent` : `${name} and ${owners.length - 1} more`;
}

export function distinguishAgentConfigOptions(options: Option[], lang: Lang): Option[] {
  const labels = new Map<string, number>();
  const occurrences = new Map<string, number>();
  for (const { label } of options) labels.set(label, (labels.get(label) ?? 0) + 1);
  return options.map((option) => {
    if (labels.get(option.label) === 1) return option;
    const index = (occurrences.get(option.label) ?? 0) + 1;
    occurrences.set(option.label, index);
    return { ...option, label: lang === "zh" ? `${option.label}（${index}）` : `${option.label} (${index})` };
  });
}

export function buildAgentPolicyOptions(
  workspace: Pick<AgentConfigWorkspace, "agents" | "toolPolicies" | "memoryPolicies"> | undefined,
  selectedAgentId: string | undefined,
  lang: Lang,
) {
  const owners = (field: PolicyField) => {
    const byPolicy = new Map<string, AgentConfigWorkspaceAgent[]>();
    for (const agent of workspace?.agents ?? []) {
      const policyId = agent[field];
      const agents = byPolicy.get(policyId);
      if (agents) agents.push(agent);
      else byPolicy.set(policyId, [agent]);
    }
    return (policyId: string) => policyOwnerLabel(byPolicy.get(policyId) ?? [], selectedAgentId, lang);
  };
  const toolsOwner = owners("toolPolicyId");
  const memoryOwner = owners("memoryPolicyId");
  const tools = (workspace?.toolPolicies ?? []).map((policy) => ({
    value: policy.policyId,
    label: [
      policy.policyId === "default" ? (lang === "zh" ? "默认工具策略" : "Default tool policy") : "",
      toolsOwner(policy.policyId),
      lang === "zh"
        ? `允许 ${policy.allowedToolCount} 项，阻止 ${policy.blockedToolCount} 项`
        : `${policy.allowedToolCount} allowed, ${policy.blockedToolCount} blocked`,
    ].filter(Boolean).join(" · "),
  }));
  const memory = (workspace?.memoryPolicies ?? []).map((policy) => {
    if ("enabled" in policy && policy.enabled === false) {
      return { value: policy.policyId, label: `${memoryOwner(policy.policyId)} · ${lang === "zh" ? "记忆已停用" : "Memory disabled"}` };
    }
    const scopes = [
      policy.privateMemoryRoot ? (lang === "zh" ? "私人记忆" : "Private memory") : "",
      lang === "zh"
        ? `共享组读 ${policy.readSharedGroupCount} / 写 ${policy.writeSharedGroupCount}`
        : `Shared groups: ${policy.readSharedGroupCount} read / ${policy.writeSharedGroupCount} write`,
      lang === "zh" ? `可读知识库 ${policy.readKnowledgeBaseCount} 个` : `${policy.readKnowledgeBaseCount} readable knowledge bases`,
    ].filter(Boolean);
    return { value: policy.policyId, label: [memoryOwner(policy.policyId), ...scopes].join(" · ") };
  });
  return {
    tools: distinguishAgentConfigOptions(tools, lang),
    memory: distinguishAgentConfigOptions(memory, lang),
  };
}
