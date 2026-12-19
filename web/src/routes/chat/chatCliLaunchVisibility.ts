import type { AgentInstance, SessionDetail } from "../../api/types";
import { isSessionArchived } from "../conversationIndexModel";

/**
 * UI visibility parity for the CLI launch entry on the workbench.
 *
 * Mirrors the explicit session rejections in
 * `core/web/services/external_management/workspace.py` (`_ordinary`,
 * `_agent_visibility`, `_validated_session_snapshot`) that the session detail
 * payload and loaded Agent snapshot actually expose. It is only a fast path:
 * the launch endpoint still revalidates the full authority snapshot atomically.
 */

/** Backend denies these agent role keys for CLI launch. Ordinary personal agents usually have roleKey "". */
const EXCLUDED_CLI_AGENT_ROLE_KEYS = new Set(["personal_assistant"]);
const EXCLUDED_CLI_AGENT_ROLE_PREFIXES = ["challenge_cup_", "knowledge_expansion_"];
const EXCLUDED_CLI_AGENT_CREATED_BY = new Set([
  "ai_search_team",
  "challenge_cup_team",
  "knowledge_expansion_team",
  "research_organization",
  "self_evolution",
  "supervised_evolution",
  "system_repair",
]);
const EXCLUDED_CLI_AGENT_METADATA_KEYS = [
  "personalAssistantProfile",
  "protected",
  "systemRole",
  "researchOrgRole",
  "teamId",
  "challengeCupTeamId",
  "knowledgeExpansionTeamId",
  "virtualHumanCompanion",
  "virtualHumanSelfWake",
  "lifeStewardForAgentId",
];

export type ChatCliLaunchAgentSnapshot = Pick<
  AgentInstance,
  "kind" | "roleKey" | "status" | "createdBy" | "metadata"
>;

export function isCliAgentLaunchExcludedRole(roleKey: string | null | undefined): boolean {
  const normalized = String(roleKey ?? "").trim();
  if (!normalized) {
    return false;
  }
  return EXCLUDED_CLI_AGENT_ROLE_KEYS.has(normalized)
    || EXCLUDED_CLI_AGENT_ROLE_PREFIXES.some((prefix) => normalized.startsWith(prefix));
}

function agentBlocksCliLaunch(agent: ChatCliLaunchAgentSnapshot | null | undefined): boolean {
  if (!agent) {
    return false;
  }
  if (String(agent.status ?? "").trim().toLowerCase() !== "active") {
    return true;
  }
  if (String(agent.kind ?? "").trim() !== "persistent") {
    return true;
  }
  if (isCliAgentLaunchExcludedRole(agent.roleKey)) {
    return true;
  }
  if (EXCLUDED_CLI_AGENT_CREATED_BY.has(String(agent.createdBy ?? "").trim())) {
    return true;
  }
  const metadata = agent.metadata && typeof agent.metadata === "object"
    ? agent.metadata as Record<string, unknown>
    : {};
  return EXCLUDED_CLI_AGENT_METADATA_KEYS.some((key) => Boolean(metadata[key]));
}

export function isChatCliLaunchVisible(
  detail: SessionDetail | null | undefined,
  agent?: ChatCliLaunchAgentSnapshot | null,
): boolean {
  if (!detail) {
    return false;
  }
  return !detail.readOnly
    && String(detail.status ?? "").trim().toLowerCase() !== "archived"
    && !detail.teamId
    && !detail.hiddenFromIndex
    && !detail.parentSessionId
    && (!detail.sessionKind || detail.sessionKind === "main")
    && (
      !detail.conversationIndexKind
      || detail.conversationIndexKind === "user_chat"
      || detail.conversationIndexKind === "personal_agent"
    )
    && (!detail.conversationIndexVisibility || detail.conversationIndexVisibility === "user_visible")
    // Archived sessions stay hidden even when user-archived rows are writable:
    // the CLI endpoint validates through `_ordinary`, which rejects archived.
    && !isSessionArchived(detail)
    && !detail.agentDirectSessionMismatch
    && !detail.agentMissing
    && !String(detail.agentStatusCode ?? "").trim()
    && !detail.conversationIndexErrors?.length
    && !isCliAgentLaunchExcludedRole(detail.agentRoleKey)
    && !agentBlocksCliLaunch(agent);
}
