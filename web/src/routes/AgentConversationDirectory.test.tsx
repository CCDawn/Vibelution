import { describe, expect, it } from "vitest";
import React from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderToStaticMarkup } from "react-dom/server";

import type { AgentInstance, ConversationSummary, Team } from "../api/types";
import {
  AgentConversationDirectory,
  agentDirectorySection,
  isSessionMoreRecent,
  visibleDirectoryAgents,
} from "./AgentConversationDirectory";
import { buildAgentDirectoryPartition, isVisibleFlatDirectoryAgent } from "./agentConversationDirectoryModel";
import directorySource from "./AgentConversationDirectory.tsx?raw";
import styles from "./AgentConversationDirectory.styles";

function agent(overrides: Partial<AgentInstance> = {}): AgentInstance {
  return {
    agentId: "agent-1",
    agentCode: "A001",
    displayName: "会话 Agent",
    kind: "persistent",
    primaryMode: "chat",
    roleKey: "",
    llmBindings: { dialogue: { modelId: "model-primary" } },
    promptTemplateId: "prompt-chat-default",
    directSessionId: "",
    workspacePath: "workspace/agents/agent-1",
    toolPolicyId: "tool-agent-1",
    memoryPolicyId: "memory-agent-1",
    createdBy: "user",
    status: "active",
    metadata: { conversationIndexKind: "personal_agent" },
    createdAt: "2026-07-21T00:00:00Z",
    updatedAt: "2026-07-21T00:00:00Z",
    ...overrides,
  };
}

function team(overrides: Partial<Team> = {}): Team {
  return {
    teamId: "team-1",
    name: "SCI-009 科研团队",
    description: "",
    purpose: "科研",
    status: "active",
    teamKind: "research",
    teamCategory: "research",
    teamSource: "manual",
    members: [],
    memberCount: 0,
    linkedChatRoomId: "room-linked",
    linkedChatRoom: {
      roomId: "room-linked",
      title: "SCI-009 科研团队 团队群聊",
      status: "active",
      mode: "group",
      purpose: "team",
      participantCount: 2,
      updatedAt: "2026-09-11T09:00:00Z",
    },
    canvasPath: "",
    createdAt: "2026-07-01T00:00:00Z",
    updatedAt: "2026-09-11T09:00:00Z",
    canvas: { path: "", nodeCount: 0, edgeCount: 0 },
    ...overrides,
  };
}

function room(overrides: Partial<ConversationSummary> = {}): ConversationSummary {
  return {
    conversationId: "room-1",
    roomId: "room-1",
    type: "group_room",
    teamId: "team-1",
    teamName: "SCI-009 科研团队",
    title: "SCI-009 | 候选评审 | sci-009-abc",
    status: "ready",
    summary: "",
    updatedAt: "2026-09-10T12:00:00Z",
    workspacePath: "",
    ...overrides,
  };
}

function renderWithQuery(node: React.ReactElement) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, enabled: false } } });
  return renderToStaticMarkup(<QueryClientProvider client={client}>{node}</QueryClientProvider>);
}

describe("AgentConversationDirectory", () => {
  it("uses names for repeated placeholder portraits but retains a distinct portrait", () => {
    const agents = ["资料翻译", "资料审阅", "写作"].map((displayName, i) => agent({
      agentId: "person-" + i, agentCode: "A10" + i, displayName,
      avatarImageUrl: i === 2 ? "/my-photo.png" : "/placeholder.png",
    }));
    const html = renderWithQuery(<AgentConversationDirectory
      activeAgentId="" agents={agents} avatarInitials={() => "A"}
      filterText="" formatTime={() => ""} lang="zh" resolveModelLabel={() => "GPT"}
      sessions={[]} statusLabel={value => value} onContextMenu={() => undefined} onOpenAgent={() => undefined}
    />);
    expect(html).not.toContain("/placeholder.png");
    expect(html).toContain("/my-photo.png");
    expect(html).toContain(">翻译</span>");
    expect(html).toContain(">审阅</span>");
  });

  it("keeps zero-session Agents visible without adding counts to populated rows", () => {
    const sessions = ["s1", "s2"].map((id) => ({ id, title: id, agentId: "agent-1", status: "idle", taskSummary: "", lastActive: "", updatedAt: "", currentPhase: "" }));
    const render = (count: number) => renderWithQuery(<AgentConversationDirectory
      activeAgentId="" agents={[agent({ displayName: "gpt-pix" })]} avatarInitials={() => "G"}
      filterText="" formatTime={() => "12:00"} lang="zh" resolveModelLabel={() => "GPT-5.6 Luna"}
      sessions={sessions.slice(0, count)} statusLabel={(value) => value} onContextMenu={() => undefined} onOpenAgent={() => undefined}
    />);
    expect(render(0)).toContain("0 个会话");
    expect(render(0)).toContain("gpt-pix");
    const single = render(1);
    expect(single.match(/gpt-pix/g)).toHaveLength(1);
    expect(single).toContain("GPT-5.6 Luna");
    expect(single).not.toContain("1 个会话");
    expect(single).not.toContain("12:00");
    expect(render(2)).not.toContain("2 个会话");
    expect(render(2)).not.toContain("agentMetaCount");
  });

  it("reveals searched special Agents even though their section defaults collapsed", () => {
    const render = (filterText: string) => renderWithQuery(<AgentConversationDirectory
      activeAgentId="" agents={[agent({ displayName: "资料员", primaryMode: "research", roleKey: "source_finder" })]}
      avatarInitials={() => "R"} filterText={filterText} formatTime={() => ""} lang="zh" resolveModelLabel={() => "GPT"}
      sessions={[]} statusLabel={(value) => value} onContextMenu={() => undefined} onOpenAgent={() => undefined}
    />);
    expect(render("")).not.toContain("资料员");
    expect(render("资料员")).toContain("资料员");
    expect(render("does-not-exist")).toContain("没有匹配的 Agent 或团队");
  });
  it("shows the empty conversation section without reviving archived Agents", () => {
    for (const agents of [[], [agent({ displayName: "已归档助手", status: "archived" })]]) {
      const markup = renderWithQuery(<AgentConversationDirectory
        activeAgentId="" agents={agents} avatarInitials={() => "G"} filterText="" formatTime={() => ""}
        lang="zh" resolveModelLabel={() => ""} sessions={[]} statusLabel={(value) => value}
        onContextMenu={() => undefined} onOpenAgent={() => undefined}
      />);
      expect(markup).toContain("会话 Agent");
      expect(markup).toContain("0 个 Agent");
      expect(markup).toContain(">0</span>");
      expect(markup).not.toContain(">0 个 Agent<");
      expect(markup).not.toContain("点击上方");
      expect(markup).not.toContain("aria-expanded");
      expect(markup).not.toContain("已归档助手");
    }
  });
  it("renders Agent identity as the left navigation item with its model", () => {
    expect(directorySource).toContain('aria-label={lang === "zh" ? "Agent 目录" : "Agent directory"}');
    expect(directorySource).toContain("agentDisplayInfo(agent, lang, { resolveModelLabel })");
    expect(directorySource).toContain("display.functionLabel");
    expect(directorySource).toContain("display.modelLabel");
    expect(directorySource).not.toContain("sessionCountByAgentId");
    expect(directorySource).toContain('aria-current={active ? "page" : undefined}');
    expect(directorySource).toContain('data-selected={active ? "true" : undefined}');
    expect(directorySource).toContain("onContextMenu(event, agent, latestSession ?? null)");
    expect(directorySource).toContain("onPress={() => onOpenAgent(agent, latestSession ?? null)}");
  });

  it("aggregates session activity into agent row indicators without gray idle dots", () => {
    expect(directorySource).toContain("resolveAgentActivityTone");
    expect(directorySource).toContain("resolveSessionActivityTone");
    expect(directorySource).toContain("sessionIdsNeedingApproval");
    expect(directorySource).toContain("runtimeRunningSessionIds");
    expect(directorySource).toContain("LoaderCircle");
    expect(directorySource).toContain("agentActivityRunning");
    expect(directorySource).toContain("agentActivityApproval");
    expect(directorySource).toContain("agentActivityError");
    expect(directorySource).toContain("agentActivityCompleted");
    expect(directorySource).not.toContain("agentStatusRunning");
    expect(styles.agentActivityRunning).toContain("state-success");
    expect(styles.agentActivityApproval).toContain("state-warning");
    expect(styles.agentActivityError).toContain("state-error");
    expect(styles.agentActivityCompleted).toContain("accent-cool");
  });

  it("orders mixed server-local and optimistic ISO timestamps by actual time", () => {
    const optimisticLocalTime = new Date(2026, 7, 10, 2, 52, 48).toISOString();

    expect(isSessionMoreRecent(
      { id: "session-current", updatedAt: optimisticLocalTime, lastActive: "" },
      { id: "session-older", updatedAt: "2026-08-10T00:59:41", lastActive: "" },
    )).toBe(true);
  });

  it("keeps the active session as the Agent row projection while its optimistic clock is mixed", () => {
    expect(isSessionMoreRecent(
      { id: "session-current", updatedAt: "2026-08-09T19:01:34.000Z", lastActive: "" },
      { id: "session-older", updatedAt: "2026-08-10T00:59:41", lastActive: "" },
      "session-current",
    )).toBe(true);
  });

  it("nests team chat and member agents under collapsible team blocks", () => {
    expect(directorySource).toContain("buildAgentDirectoryPartition");
    expect(directorySource).toContain("visibleTeamBlocks.map(renderTeamBlock)");
    expect(directorySource).toContain("TeamConversationIndexItem");
    expect(directorySource).toContain('displayTitle={lang === "zh" ? "团队群聊" : "Team chat"}');
    expect(directorySource).toContain("onOpenGroupRoom");
    expect(directorySource).toContain("teams = []");
  });

  it("folds a team's past group rooms under its block and keeps the linked room separate", () => {
    const html = renderWithQuery(<AgentConversationDirectory
      activeAgentId="" agents={[agent()]} avatarInitials={() => "A"}
      filterText="SCI-009" formatTime={() => "12:00"} lang="zh" resolveModelLabel={() => "GPT"}
      sessions={[]} statusLabel={(value) => value}
      teams={[team()]}
      teamRoomsByTeamId={new Map([["team-1", [
        room({ roomId: "room-linked", title: "SCI-009 科研团队 团队群聊" }),
        room({ roomId: "room-sci-009", title: "SCI-009 | 候选评审 | sci-009-abc" }),
      ]]])}
      onContextMenu={() => undefined} onOpenAgent={() => undefined}
    />);

    expect(html).toContain("历史群聊");
    expect(html).toContain('title="1 个历史群聊"');
    expect(html).toContain("候选评审");
  });

  it("sources the team room history fold from the workbench room map", () => {
    expect(directorySource).toContain("buildAgentDirectoryTeamRoomHistoryGroups");
    expect(directorySource).toContain("teamRoomsByTeamId");
    expect(directorySource).toContain('lang === "zh" ? "历史群聊" : "Chat history"');
    expect(directorySource).toContain("GroupConversationIndexItem");
  });

  it("uses plain multi-line button layout so avatar/title/meta are not crushed into a nowrap label", () => {
    expect(directorySource).toContain('contentLayout="plain"');
    expect(styles.agentRow).toContain("!grid");
    expect(styles.agentRow).toContain("!h-auto");
    expect(styles.agentRow).toContain("!min-h-[52px]");
    expect(styles.agentRow).toContain("!w-full");
    expect(styles.agentRow).toContain("grid-cols-[36px_minmax(0,1fr)_auto]");
    expect(styles.agentRow).toContain("!items-stretch");
    expect(styles.agentStatusSlot).toContain("h-full");
    expect(styles.agentStatusSlot).toContain("min-w-3.5");
    expect(styles.agentStatusSlot).toContain("self-stretch");
    expect(styles.agentStatusSlot).toContain("items-center");
    expect(directorySource).toContain("data-agent-status-slot");
    expect(styles.agentTitle).toContain("[font-size:var(--vui-type-control-size)]");
    expect(styles.agentTitle).toContain("[color:var(--fg-primary)]");
    expect(styles.agentMeta).toContain("[font-size:var(--vui-font-2xs)]");
    expect(styles.agentMeta).toContain("font-normal");
    expect(styles.agentMeta).not.toContain("vui-routes-");
    expect(styles.agentMetaItem).not.toContain("vui-routes-");
    expect(styles.agentMeta).not.toContain("text-[var(--vui-font-xs)]");
  });

  it("keeps the selected Agent row visible above the transparent base fill", () => {
    expect(styles.agentRow).toContain("!bg-transparent");
    expect(styles.agentRowActive).toContain("!bg-[color-mix(in_srgb,var(--accent-cool)_10%,var(--vui-surface-row))]");
    expect(styles.agentRowActive).toContain("data-[selected=true]:!bg-[color-mix(in_srgb,var(--accent-cool)_10%,var(--vui-surface-row))]");
    expect(styles.agentRowActive).not.toContain("shadow-[var(--vui-shadow-inset-accent)]");
  });

  it("keeps active no-session chat Agents visible and separates special Agents from team members", () => {
    const noSessionChatAgent = agent();
    const specialAgent = agent({
      agentId: "agent-observer",
      displayName: "观察员",
      primaryMode: "self_evolution",
      roleKey: "observer",
      directSessionId: "session-observer",
      conversationIndexKind: "hidden",
      conversationIndexVisibility: "hidden",
      metadata: { conversationIndexKind: "hidden" },
    });
    const teamAgent = agent({
      agentId: "agent-team",
      displayName: "团队成员",
      primaryMode: "research",
      roleKey: "source_finder",
      directSessionId: "session-team",
      conversationIndexKind: "team_agent",
      conversationIndexVisibility: "team_private",
      metadata: { conversationIndexKind: "team_agent" },
    });

    expect(isVisibleFlatDirectoryAgent(noSessionChatAgent)).toBe(true);
    expect(agentDirectorySection(noSessionChatAgent)).toBe("conversation");
    expect(isVisibleFlatDirectoryAgent(specialAgent)).toBe(true);
    expect(agentDirectorySection(specialAgent)).toBe("special");
    expect(isVisibleFlatDirectoryAgent(teamAgent)).toBe(false);
  });

  it("no longer dumps all team members into the flat special section", () => {
    const personalAgent = agent();
    const teamMember = agent({
      agentId: "agent-team-member",
      displayName: "资料寻找",
      primaryMode: "research",
      roleKey: "source_finder",
      conversationIndexKind: "team_agent",
      conversationIndexVisibility: "team_private",
      metadata: { conversationIndexKind: "team_agent" },
    });
    const partition = buildAgentDirectoryPartition({
      agents: [personalAgent, teamMember],
      teams: [{
        teamId: "research-team",
        name: "科研团队",
        description: "",
        purpose: "",
        status: "active",
        teamKind: "research",
        teamCategory: "research",
        teamSource: "manual",
        members: [{
          memberId: "m1",
          agentId: "agent-team-member",
          agentCode: "T1",
          agentName: "资料寻找",
          role: "source_finder",
          purpose: "",
          agentStatus: "active",
        }],
        memberCount: 1,
        linkedChatRoomId: "room-1",
        canvasPath: "",
        createdAt: "",
        updatedAt: "",
        canvas: { path: "", nodeCount: 0, edgeCount: 0 },
      }],
    });

    expect(partition.conversationAgents.map((item) => item.agentId)).toEqual(["agent-1"]);
    expect(partition.specialAgents).toEqual([]);
    expect(partition.teamBlocks[0]?.agents.map((item) => item.agentId)).toEqual(["agent-team-member"]);
    // Flat helper no longer auto-promotes experiment team agents into the flat list.
    expect(visibleDirectoryAgents([personalAgent, teamMember], []).map((item) => item.agentId)).toEqual(["agent-1"]);
  });

  it("renders separate conversation and special Agent section labels and team blocks", () => {
    expect(directorySource).toContain('lang === "zh" ? "会话 Agent" : "Conversation Agents"');
    expect(directorySource).toContain('lang === "zh" ? "特殊 Agent" : "Special Agents"');
    expect(directorySource).toContain("visibleTeamBlocks.map(renderTeamBlock)");
  });

  it("keeps each Agent directory section independently collapsible and accessible", () => {
    expect(directorySource).toContain("DEFAULT_COLLAPSED_DIRECTORY_SECTIONS");
    expect(directorySource).toContain("const [collapsedSections, setCollapsedSections]");
    expect(directorySource).toContain('import { ConversationIndexSection } from "./ConversationIndexSection"');
    expect(directorySource).toContain("<ConversationIndexSection");
    expect(directorySource).toContain("expanded={expanded}");
    expect(directorySource).toContain("toggleSection");
    expect(styles.agentSection).toContain("gap-0.5");
    expect(styles.agentDirectoryList).toContain("gap-0.5");
  });
});
