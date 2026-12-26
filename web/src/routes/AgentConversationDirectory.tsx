import { LoaderCircle } from "lucide-react";
import { lazy, Suspense, useEffect, useMemo, useRef, useState, type MouseEvent as ReactMouseEvent } from "react";
import { useNavigate } from "react-router-dom";

import type { AgentInstance, ConversationSummary, SessionSummary, Team } from "../api/types";
import { VButton, VDialog } from "../components/vui";
import { agentDisplayInfo } from "./agentDisplay";
import {
  agentDirectoryBucket,
  agentDirectorySection,
  buildAgentDirectoryPartition,
  buildAgentDirectoryTeamRoomHistoryGroups,
  isConversationDirectoryAgent,
  isEligibleDirectoryAgent,
  isVisibleFlatDirectoryAgent,
  readDirectoryCollapsedSections,
  writeDirectoryCollapsedSections,
} from "./agentConversationDirectoryModel";
import { ConversationIndexSection } from "./ConversationIndexSection";
import { GroupConversationIndexItem, TeamConversationIndexItem } from "./GroupSessionIndexItems";
import {
  resolveAgentActivityTone,
  resolveSessionActivityTone,
  sessionActivityLabel,
  type SessionActivityTone,
} from "./sessionActivityIndicator";
import styles from "./AgentConversationDirectory.styles";
import { teamWorkspaceRoute } from "./teams/researchWorkspaceModel";
import { TeamContextMenu } from "./teams/TeamContextMenu";
import { useTeamDirectoryManagement } from "./chat/useTeamDirectoryManagement";
import { useReadCursors } from "./chat/useReadCursors";
import { countTeamUnread } from "./chat/teamUnreadModel";
import type { MarkReadEntry } from "../api/readCursors";

const TeamDirectoryManagementOverlay = lazy(() => import("./chat/TeamDirectoryManagementOverlay").then((module) => ({
  default: module.TeamDirectoryManagementOverlay,
})));

export type AgentConversationDirectoryProps = {
  activeAgentId: string;
  activeSessionId?: string | null;
  activeGroupRoomId?: string;
  agents: AgentInstance[];
  avatarInitials: (agentCode?: string, name?: string, fallback?: string) => string;
  filterText: string;
  formatTime: (value: string) => string;
  lang: "zh" | "en";
  resolveModelLabel: (modelId: string) => string | undefined;
  /** Session ids with an active runtime chat_turn (green spinner). */
  runtimeRunningSessionIds?: readonly string[];
  /** Fresh local optimistic turns; outranks a summary stuck on ``ready``. */
  optimisticRunningSessionIds?: readonly string[];
  sessions: SessionSummary[];
  /** Session ids waiting on tool/permission approval (yellow spinner). */
  sessionIdsNeedingApproval?: readonly string[];
  statusLabel: (status: string) => string;
  teams?: Team[];
  /** Group rooms per team backing the team-block history fold (linked room is filtered at render). */
  teamRoomsByTeamId?: ReadonlyMap<string, readonly ConversationSummary[]>;
  onContextMenu: (
    event: ReactMouseEvent<HTMLElement>,
    agent: AgentInstance,
    latestSession: SessionSummary | null,
  ) => void;
  onOpenAgent: (agent: AgentInstance, latestSession: SessionSummary | null) => void;
  onOpenGroupRoom?: (roomId: string) => void;
};

export type AgentDirectorySection = "conversation" | "special";

const DEFAULT_COLLAPSED_DIRECTORY_SECTIONS: Record<AgentDirectorySection, boolean> = {
  conversation: false,
  special: true,
};

// Re-export model helpers so existing imports from this module keep working.
export {
  agentDirectoryBucket,
  agentDirectorySection,
  buildAgentDirectoryPartition,
  isConversationDirectoryAgent,
  isEligibleDirectoryAgent,
  isVisibleFlatDirectoryAgent,
};

/**
 * Agents that appear in the flat (non-team) directory list historically.
 * Team members now live under team blocks; experiment-backed team_agent rows
 * remain discoverable via partition special orphans if needed.
 */
export function visibleDirectoryAgents(
  agents: AgentInstance[],
  sessions: SessionSummary[],
) {
  void sessions;
  return agents.filter((agent) => isVisibleFlatDirectoryAgent(agent));
}

function sessionRecencyTimestamp(session: Pick<SessionSummary, "updatedAt" | "lastActive">): number {
  const rawTimestamp = String(session.updatedAt || session.lastActive || "").trim();
  if (!rawTimestamp) {
    return Number.NEGATIVE_INFINITY;
  }
  const parsedTimestamp = Date.parse(rawTimestamp);
  return Number.isFinite(parsedTimestamp) ? parsedTimestamp : Number.NEGATIVE_INFINITY;
}

export function isSessionMoreRecent(
  candidate: Pick<SessionSummary, "id" | "updatedAt" | "lastActive">,
  previous: Pick<SessionSummary, "id" | "updatedAt" | "lastActive">,
  activeSessionId = "",
): boolean {
  const normalizedActiveSessionId = activeSessionId.trim();
  if (normalizedActiveSessionId) {
    if (candidate.id === normalizedActiveSessionId && previous.id !== normalizedActiveSessionId) {
      return true;
    }
    if (previous.id === normalizedActiveSessionId) {
      return false;
    }
  }
  const candidateTimestamp = sessionRecencyTimestamp(candidate);
  const previousTimestamp = sessionRecencyTimestamp(previous);
  if (candidateTimestamp !== previousTimestamp) {
    return candidateTimestamp > previousTimestamp;
  }
  return String(candidate.updatedAt || candidate.lastActive || "")
    > String(previous.updatedAt || previous.lastActive || "");
}

function agentActivityClass(tone: SessionActivityTone) {
  if (tone === "running") {
    return styles.agentActivityRunning;
  }
  if (tone === "approval") {
    return styles.agentActivityApproval;
  }
  if (tone === "error") {
    return styles.agentActivityError;
  }
  if (tone === "completed") {
    return styles.agentActivityCompleted;
  }
  return "";
}

function teamRouteFor(team: Team) {
  return teamWorkspaceRoute(team.teamId);
}

export function AgentConversationDirectory({
  activeAgentId,
  activeSessionId = null,
  activeGroupRoomId = "",
  agents,
  avatarInitials,
  filterText,
  formatTime,
  lang,
  resolveModelLabel,
  runtimeRunningSessionIds = [],
  optimisticRunningSessionIds = [],
  sessions,
  sessionIdsNeedingApproval = [],
  statusLabel,
  teams = [],
  teamRoomsByTeamId,
  onContextMenu,
  onOpenAgent,
  onOpenGroupRoom,
}: AgentConversationDirectoryProps) {
  const management = useTeamDirectoryManagement(teams);
  const readCursors = useReadCursors();
  const initializedSnapshot = useRef<number | null>(null);
  const unreadReady = readCursors.loaded && readCursors.cursors.length > 0;
  const partition = useMemo(
    () => buildAgentDirectoryPartition({ agents, teams, sessions, filterText, lang, resolveModelLabel }),
    [agents, teams, sessions, filterText, lang, resolveModelLabel],
  );
  const { conversationAgents, specialAgents, teamBlocks } = partition;
  const visibleTeamBlocks = teamBlocks.filter((block) => !management.hiddenTeamIds.includes(block.team.teamId));
  useEffect(() => {
    if (!readCursors.loaded || readCursors.cursors.length || initializedSnapshot.current === readCursors.updatedAt) return;
    const ids = new Set<string>();
    for (const session of sessions) {
      const id = String(session.id || "").trim();
      if (id) ids.add(id);
    }
    teamRoomsByTeamId?.forEach((rooms) => {
      for (const room of rooms) {
        const id = String(room.roomId || room.conversationId || "").trim();
        if (id) ids.add(id);
      }
    });
    if (!ids.size) return;
    // Claim this empty snapshot before dispatch, including StrictMode replays.
    // A failed write can retry on the next actual read, never on every paint.
    initializedSnapshot.current = readCursors.updatedAt;
    readCursors.markRead(Array.from(ids, scopeId => ({ scopeKind: "conversation", scopeId })));
  }, [readCursors.loaded, readCursors.updatedAt, readCursors.cursors.length, readCursors.markRead, sessions, teamRoomsByTeamId]);

  const [collapsedSections, setCollapsedSections] = useState<Record<string, boolean>>(() => ({
    ...DEFAULT_COLLAPSED_DIRECTORY_SECTIONS,
    ...readDirectoryCollapsedSections(),
  }));
  const activeSectionKey = useMemo(() => {
    const all = buildAgentDirectoryPartition({ agents, teams });
    const team = all.teamBlocks.find((block) => (
      Boolean(activeGroupRoomId && block.roomId === activeGroupRoomId)
      || block.agents.some((agent) => agent.agentId === activeAgentId)
    ));
    if (team) return `team:${team.team.teamId}`;
    if (all.specialAgents.some((agent) => agent.agentId === activeAgentId)) return "special";
    return all.conversationAgents.some((agent) => agent.agentId === activeAgentId) ? "conversation" : "";
  }, [agents, teams, activeAgentId, activeGroupRoomId]);
  useEffect(() => {
    if (activeSectionKey) {
      setCollapsedSections((current) => current[activeSectionKey] === false ? current : { ...current, [activeSectionKey]: false });
    }
  }, [activeSectionKey]);
  useEffect(() => writeDirectoryCollapsedSections(collapsedSections), [collapsedSections]);
  const approvalSessionIds = new Set(
    sessionIdsNeedingApproval.map((id) => String(id || "").trim()).filter(Boolean),
  );
  const runtimeSessionIds = new Set(
    runtimeRunningSessionIds.map((id) => String(id || "").trim()).filter(Boolean),
  );
  const optimisticSessionIds = new Set(
    optimisticRunningSessionIds.map((id) => String(id || "").trim()).filter(Boolean),
  );
  const sessionsByAgentId = new Map<string, SessionSummary[]>();
  const latestSessionByAgentId = new Map<string, SessionSummary>();
  for (const session of sessions) {
    const agentId = String(session.agentId || "").trim();
    if (!agentId) {
      continue;
    }
    const agentSessions = sessionsByAgentId.get(agentId) || [];
    agentSessions.push(session);
    sessionsByAgentId.set(agentId, agentSessions);
    const previous = latestSessionByAgentId.get(agentId);
    if (!previous || isSessionMoreRecent(session, previous, String(activeSessionId || ""))) {
      latestSessionByAgentId.set(agentId, session);
    }
  }

  const isSectionExpanded = (sectionKey: string, defaultCollapsed = false) => {
    if (filterText.trim()) return true;
    if (Object.prototype.hasOwnProperty.call(collapsedSections, sectionKey)) {
      return !collapsedSections[sectionKey];
    }
    return !defaultCollapsed;
  };

  const toggleSection = (sectionKey: string, defaultCollapsed = false) => {
    setCollapsedSections((current) => {
      const currentlyCollapsed = Object.prototype.hasOwnProperty.call(current, sectionKey)
        ? Boolean(current[sectionKey])
        : defaultCollapsed;
      return { ...current, [sectionKey]: !currentlyCollapsed };
    });
  };

  const activityByAgentId = new Map<string, SessionActivityTone>();
  for (const agent of agents) {
    const tones = (sessionsByAgentId.get(agent.agentId) || []).map((session) => resolveSessionActivityTone(session, {
      needsApproval: approvalSessionIds.has(session.id),
      isRuntimeRunning: runtimeSessionIds.has(session.id),
      isOptimisticRunning: optimisticSessionIds.has(session.id),
      isActive: session.id === activeSessionId,
    }));
    activityByAgentId.set(agent.agentId, resolveAgentActivityTone(tones));
  }
  const renderActivity = (tone: SessionActivityTone) => tone === "none" ? null : (
    <span className={[styles.agentActivity, agentActivityClass(tone)].filter(Boolean).join(" ")} aria-label={sessionActivityLabel(tone, lang)} title={sessionActivityLabel(tone, lang)}>
      {tone === "running" || tone === "approval" ? <LoaderCircle size={11} aria-hidden="true" className={styles.agentActivitySpinner} /> : null}
    </span>
  );
  const sectionActivity = (sectionAgents: AgentInstance[], expanded: boolean) => expanded ? undefined : renderActivity(
    resolveAgentActivityTone(sectionAgents.map((agent) => activityByAgentId.get(agent.agentId) || "none")),
  );

  // Shared default portraits provide no identity cue. Keep distinct portraits
  // and use readable initials for rows sharing the same asset.
  const { repeatedPortraits, repeatedNames } = useMemo(() => {
    const names = new Set<string>();
    const repeatedNames = new Set<string>();
    const seen = new Set<string>();
    const duplicates = new Set<string>();
    for (const agent of agents) {
      const prefix = Array.from((agent.displayName || "").trim()).slice(0, 2).join("");
      if (names.has(prefix)) repeatedNames.add(prefix);
      names.add(prefix);
      const url = agent.avatarImageUrl?.trim();
      if (!url) continue;
      if (seen.has(url)) duplicates.add(url);
      seen.add(url);
    }
    return { repeatedPortraits: duplicates, repeatedNames };
  }, [agents]);

  const renderAgent = (agent: AgentInstance, showRole: boolean) => {
    const agentId = String(agent.agentId || "").trim();
    const latestSession = latestSessionByAgentId.get(agentId);
    const display = agentDisplayInfo(agent, lang, { resolveModelLabel });
    const active = agentId === activeAgentId;
    const portrait = String(agent.avatarImageUrl || "").trim();
    const avatarUrl = repeatedPortraits.has(portrait) ? "" : portrait;
    const letters = Array.from(display.name.trim());
    const prefix = letters.slice(0, 2).join("");
    const initials = (letters.length >= 4 && repeatedNames.has(prefix) && /^\p{Script=Han}+$/u.test(display.name)
      ? letters.slice(-2).join("") : prefix).toLocaleUpperCase()
      || avatarInitials(agent.agentCode, display.name, agentId);
    const activityTone = activityByAgentId.get(agentId) || "none";
    const activityLabel = sessionActivityLabel(activityTone, lang);
    const modelLabel = display.modelLabel || (lang === "zh" ? "未配置模型" : "No model");
    const subtitle = !showRole && !latestSession
      ? (lang === "zh" ? `0 个会话 · ${modelLabel}` : `0 sessions · ${modelLabel}`)
      : showRole && display.functionLabel !== display.name ? display.functionLabel : modelLabel;
    const details = [display.name, display.functionLabel, modelLabel,
      latestSession ? formatTime(latestSession.updatedAt || latestSession.lastActive) : "",
      activityTone !== "none" ? activityLabel : "",
    ].filter(Boolean).filter((value, index, values) => values.indexOf(value) === index).join(" · ");
    return (
      <VButton
        key={agentId}
        type="button"
        variant="ghost"
        contentLayout="plain"
        className={[styles.agentRow, active ? styles.agentRowActive : ""].filter(Boolean).join(" ")}
        data-selected={active ? "true" : undefined}
        aria-current={active ? "page" : undefined}
        tooltip={details}
        onContextMenu={(event) => { management.setMenu(null); onContextMenu(event, agent, latestSession ?? null); }}
        onPress={() => onOpenAgent(agent, latestSession ?? null)}
      >
        <span className={avatarUrl ? styles.agentAvatar : styles.agentMonogram} aria-hidden="true">
          {avatarUrl ? (
            <img
              className={styles.agentAvatarImage}
              src={avatarUrl}
              alt=""
              onError={(event) => {
                const image = event.currentTarget;
                image.style.display = "none";
                const parent = image.parentElement;
                if (parent && !parent.dataset.avatarFallback) {
                  parent.dataset.avatarFallback = "1";
                  parent.textContent = initials;
                }
              }}
            />
          ) : (
            initials
          )}
        </span>
        <span className={styles.agentCopy}>
          <span className={styles.agentTitleRow}>
            <span className={styles.agentTitle}>{display.name}</span>
          </span>
          <span className={styles.agentMeta}>
            <span className={styles.agentMetaItem}>{subtitle}</span>
          </span>
        </span>
        <span
          className={styles.agentStatusSlot}
          data-agent-status-slot
          aria-label={activityTone !== "none" ? activityLabel : undefined}
          title={activityTone !== "none" ? activityLabel : undefined}
          aria-hidden={activityTone === "none" ? true : undefined}
        >
          {renderActivity(activityTone)}
        </span>
      </VButton>
    );
  };

  const renderAgentSection = (section: AgentDirectorySection, sectionAgents: AgentInstance[]) => {
    if (!sectionAgents.length && (section !== "conversation" || filterText.trim())) {
      return null;
    }
    const label = section === "conversation"
      ? (lang === "zh" ? "会话 Agent" : "Conversation Agents")
      : (lang === "zh" ? "特殊 Agent" : "Special Agents");
    const expanded = isSectionExpanded(section, DEFAULT_COLLAPSED_DIRECTORY_SECTIONS[section]);
    return (
      <ConversationIndexSection
        className={styles.agentSection}
        count={sectionAgents.length}
        compactCount
        countLabel={lang === "zh" ? `${sectionAgents.length} 个 Agent` : `${sectionAgents.length} Agents`}
        activity={sectionActivity(sectionAgents, expanded)}
        expanded={expanded}
        label={label}
        onToggle={() => toggleSection(section, DEFAULT_COLLAPSED_DIRECTORY_SECTIONS[section])}
      >
        <div className={styles.agentDirectoryList}>
          {sectionAgents.map((agent) => renderAgent(agent, section === "special"))}
        </div>
      </ConversationIndexSection>
    );
  };

  const renderTeamBlock = (block: (typeof teamBlocks)[number]) => {
    const teamId = String(block.team.teamId || "").trim();
    const sectionKey = `team:${teamId}`;
    const defaultCollapsed = true;
    const expanded = isSectionExpanded(sectionKey, defaultCollapsed);
    const count = block.agents.length;
    const filterTerm = filterText.trim().toLowerCase();
    const teamRooms = teamRoomsByTeamId?.get(teamId) ?? [];
    const memberSessions = block.agents.flatMap((agent) => sessionsByAgentId.get(agent.agentId) ?? []);
    const unreadCount = unreadReady
      ? countTeamUnread({ team: block.team, sessions: memberSessions, rooms: teamRooms, index: readCursors.index })
      : 0;
    const historyRooms = filterTerm
      ? teamRooms.filter((room) => `${room.title} ${room.summary}`.toLowerCase().includes(filterTerm))
      : teamRooms;
    const historyGroups = historyRooms.length
      ? buildAgentDirectoryTeamRoomHistoryGroups(historyRooms, {
          linkedRoomId: block.roomId,
          otherLabel: lang === "zh" ? "其他群聊" : "Other chats",
        })
      : [];
    const historyCount = historyGroups.reduce((total, group) => total + group.items.length, 0);
    const historyKey = `team-room-history:${teamId}`;
    const historyExpanded = isSectionExpanded(historyKey, true);
    return (
      <ConversationIndexSection
        key={sectionKey}
        className={styles.agentSection}
        count={count}
        countLabel={lang === "zh" ? `${count} 个 Agent` : `${count} Agents`}
        activity={unreadCount > 0
          ? <span className={styles.teamUnreadBadge} aria-label={lang === "zh" ? `${unreadCount} 条未读` : `${unreadCount} unread`}>{unreadCount}</span>
          : undefined}
        expanded={expanded}
        label={block.team.name || teamId}
        onToggle={() => toggleSection(sectionKey, defaultCollapsed)}
        onContextMenu={(event) => management.openMenu(event, block.team)}
        onKeyDown={(event) => {
          if (event.key === "ContextMenu" || (event.shiftKey && event.key === "F10")) management.openMenu(event, block.team);
        }}
      >
        <div className={styles.agentDirectoryList}>
          <TeamConversationIndexItem
            active={Boolean(block.roomId && activeGroupRoomId === block.roomId)}
            displayTitle={lang === "zh" ? "团队群聊" : "Team chat"}
            lang={lang}
            roomId={block.roomId}
            team={block.team}
            teamRoute={teamRouteFor(block.team)}
            statusLabel={statusLabel}
            onOpen={(roomId) => onOpenGroupRoom?.(roomId)}
          />
          {historyCount ? (
            <ConversationIndexSection
              className={styles.agentRoomHistory}
              count={historyCount}
              countLabel={lang === "zh" ? `${historyCount} 个历史群聊` : `${historyCount} past chats`}
              expanded={historyExpanded}
              label={lang === "zh" ? "历史群聊" : "Chat history"}
              onToggle={() => toggleSection(historyKey, true)}
            >
              <div className={styles.agentDirectoryList}>
                {historyGroups.map((group) => {
                  const groupKey = `team-room-topic:${teamId}:${group.key}`;
                  return (
                    <ConversationIndexSection
                      key={group.key}
                      className={styles.agentRoomHistoryTopic}
                      count={group.items.length}
                      countLabel={lang === "zh" ? `${group.items.length} 个群聊` : `${group.items.length} chats`}
                      expanded={isSectionExpanded(groupKey, true)}
                      label={group.label || (lang === "zh" ? "其他" : "Other")}
                      onToggle={() => toggleSection(groupKey, true)}
                    >
                      <div className={styles.agentDirectoryList}>
                        {group.items.map((room) => {
                          const roomId = String(room.roomId || room.conversationId || "").trim();
                          return (
                            <GroupConversationIndexItem
                              key={roomId}
                              active={Boolean(activeGroupRoomId && roomId === activeGroupRoomId)}
                              conversation={room}
                              kindLabel={lang === "zh" ? "群聊" : "Group"}
                              fallbackSummary={lang === "zh" ? "群聊" : "Group chat"}
                              lang={lang}
                              roomId={roomId}
                              statusLabel={statusLabel}
                              formatTime={formatTime}
                              onOpen={(targetRoomId) => onOpenGroupRoom?.(targetRoomId)}
                            />
                          );
                        })}
                      </div>
                    </ConversationIndexSection>
                  );
                })}
              </div>
            </ConversationIndexSection>
          ) : null}
          {block.agents.map((agent) => renderAgent(agent, true))}
        </div>
      </ConversationIndexSection>
    );
  };

  const hasContent = conversationAgents.length > 0 || specialAgents.length > 0 || visibleTeamBlocks.length > 0;

  return (
    <nav className={styles.agentDirectory} aria-label={lang === "zh" ? "Agent 目录" : "Agent directory"}>
      {hasContent || !filterText.trim() ? (
        <>
          {renderAgentSection("conversation", conversationAgents)}
          {visibleTeamBlocks.map(renderTeamBlock)}
          {renderAgentSection("special", specialAgents)}
        </>
      ) : (
        <p className={styles.agentEmpty}>
          {lang === "zh" ? "没有匹配的 Agent 或团队" : "No matching Agents or teams"}
        </p>
      )}
      {management.hiddenTeams.length ? <VButton variant="ghost" density="compact" className={styles.hiddenTeamEntry}
        onPress={() => management.setRestoreOpen(true)}>
        {lang === "zh" ? `已隐藏团队（${management.hiddenTeams.length}）` : `Hidden teams (${management.hiddenTeams.length})`}
      </VButton> : null}
      {management.restoreOpen ? <VDialog open title={lang === "zh" ? "已隐藏团队" : "Hidden teams"}
        description={lang === "zh" ? "仅在当前浏览器的左栏隐藏，团队、成员和全部记录均保留。" : "Hidden only from this browser's rail. Teams, members and records are preserved."}
        size="sm" onOpenChange={management.setRestoreOpen}>
        <div className={styles.hiddenTeamList}>
          {management.hiddenTeams.length ? management.hiddenTeams.map((team) => <div key={team.teamId} className={styles.hiddenTeamRow}>
            <span className={styles.hiddenTeamName} title={team.name}>{team.name}</span>
            <VButton variant="secondary" density="compact" onPress={() => management.restore(team.teamId)}
              aria-label={lang === "zh" ? `恢复 ${team.name}` : `Restore ${team.name}`}>{lang === "zh" ? "恢复" : "Restore"}</VButton>
          </div>) : <p>{lang === "zh" ? "没有隐藏的团队。" : "No hidden teams."}</p>}
        </div>
      </VDialog> : null}
      {management.menu ? <TeamDirectoryContextMenu lang={lang} management={management}
        sessions={sessions} teamRoomsByTeamId={teamRoomsByTeamId} readCursors={readCursors} unreadReady={unreadReady}
        onOpenChat={(roomId) => { management.setMenu(null); onOpenGroupRoom?.(roomId); }} /> : null}
      {management.action ? <Suspense fallback={null}>
        <TeamDirectoryManagementOverlay key={`${management.action.teamId}:${management.action.mode}`}
          action={management.action} team={teams.find((team) => team.teamId === management.action?.teamId) ?? null}
          teams={teams} lang={lang} onClose={() => management.setAction(null)} />
      </Suspense> : null}
    </nav>
  );
}

/** Navigation is mounted only with an open menu; static directory consumers need no Router. */
function TeamDirectoryContextMenu({ lang, management, sessions, teamRoomsByTeamId, readCursors, unreadReady, onOpenChat }: {
  lang: "zh" | "en";
  management: ReturnType<typeof useTeamDirectoryManagement>;
  sessions: SessionSummary[];
  teamRoomsByTeamId?: ReadonlyMap<string, readonly ConversationSummary[]>;
  readCursors: ReturnType<typeof useReadCursors>;
  unreadReady: boolean;
  onOpenChat: (roomId: string) => void;
}) {
  const navigate = useNavigate();
  const menuTeam = management.menu?.team;
  const teamRooms = menuTeam ? (teamRoomsByTeamId?.get(menuTeam.teamId) ?? []) : [];
  const memberAgentIds = new Set((menuTeam?.members ?? []).map((member) => String(member.agentId || "").trim()).filter(Boolean));
  const memberSessions = menuTeam ? sessions.filter((session) => memberAgentIds.has(String(session.agentId || "").trim())) : [];
  const unreadCount = menuTeam && unreadReady
    ? countTeamUnread({ team: menuTeam, sessions: memberSessions, rooms: teamRooms, index: readCursors.index })
    : 0;
  const markTeamRead = (team: Team) => {
    const readAt = new Date().toISOString();
    const entries: MarkReadEntry[] = [];
    const agentIds = new Set((team.members ?? []).map((member) => String(member.agentId || "").trim()).filter(Boolean));
    for (const session of sessions) {
      const scopeId = String(session.id || "").trim();
      if (scopeId && agentIds.has(String(session.agentId || "").trim())) {
        entries.push({ scopeKind: "conversation", scopeId, readAt });
      }
    }
    for (const room of (teamRoomsByTeamId?.get(team.teamId) ?? [])) {
      const scopeId = String(room.roomId || room.conversationId || "").trim();
      if (scopeId) entries.push({ scopeKind: "conversation", scopeId, readAt });
    }
    const linkedRoomId = String(team.linkedChatRoomId || team.linkedChatRoom?.roomId || "").trim();
    if (linkedRoomId) entries.push({ scopeKind: "conversation", scopeId: linkedRoomId, readAt });
    readCursors.markRead(entries);
    management.setMenu(null);
  };
  return management.menu ? <TeamContextMenu lang={lang} state={management.menu}
    unreadCount={unreadCount}
    onRename={(team) => management.begin(team, "rename")} onManage={(team) => management.begin(team, "settings")}
    onArchive={(team) => management.begin(team, "archive")} onHide={management.hide}
    onMarkRead={markTeamRead}
    onOpenChat={(team) => {
      const roomId = String(team.linkedChatRoomId || team.linkedChatRoom?.roomId || "").trim();
      if (roomId) onOpenChat(roomId);
    }}
    onOpenWorkspace={(team) => { management.setMenu(null); navigate(teamWorkspaceRoute(team.teamId)); }}
    onDismiss={() => management.setMenu(null)} /> : null;
}
