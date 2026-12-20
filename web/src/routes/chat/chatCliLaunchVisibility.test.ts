import { describe, expect, it } from "vitest";

import type { SessionDetail } from "../../api/types";
import {
  isChatCliLaunchVisible,
  isCliAgentLaunchExcludedRole,
  type ChatCliLaunchAgentSnapshot,
} from "./chatCliLaunchVisibility";

function agentSnapshot(overrides: Partial<ChatCliLaunchAgentSnapshot> = {}): ChatCliLaunchAgentSnapshot {
  return {
    kind: "persistent",
    roleKey: "",
    status: "active",
    createdBy: "user",
    metadata: {},
    ...overrides,
  };
}

function sessionDetail(overrides: Partial<SessionDetail> = {}): SessionDetail {
  return {
    id: "session-1",
    title: "Session",
    status: "ready",
    taskSummary: "",
    lastActive: "",
    updatedAt: "",
    currentPhase: "ready",
    defaultFileContext: "",
    previewTabs: [],
    activePreviewPath: "",
    changedFiles: [],
    readFiles: [],
    messages: [],
    stopRequested: false,
    stopRequestedAt: "",
    stopReason: "",
    sessionKind: "main",
    conversationIndexKind: "personal_agent",
    conversationIndexVisibility: "user_visible",
    ...overrides,
  } as SessionDetail;
}

describe("chatCliLaunchVisibility", () => {
  it("shows the launch entry for an ordinary personal session", () => {
    expect(isChatCliLaunchVisible(sessionDetail())).toBe(true);
    expect(isChatCliLaunchVisible(sessionDetail({
      agentRoleKey: "",
      conversationIndexKind: "user_chat",
    }))).toBe(true);
    expect(isChatCliLaunchVisible(sessionDetail({
      agentRoleKey: "research_assistant",
      conversationIndexKind: undefined,
      conversationIndexVisibility: undefined,
    }))).toBe(true);
  });

  const hiddenCases: Array<[string, Partial<SessionDetail> | undefined]> = [
    ["missing detail", undefined],
    ["read-only manual session", { readOnly: true }],
    ["archived status row", { status: "archived" }],
    ["user-archived session (still writable)", {
      readOnly: false,
      archiveState: { status: "archived", source: "session_archive" },
    }],
    ["agent-archived session", {
      readOnly: true,
      archiveState: { status: "archived", source: "agent_archive" },
    }],
    ["hidden from index", { hiddenFromIndex: true }],
    ["team session", { teamId: "team-1" }],
    ["team agent index kind", { conversationIndexKind: "team_agent" }],
    ["hidden index kind", { conversationIndexKind: "hidden" }],
    ["system entry index kind", { conversationIndexKind: "system_entry" }],
    ["hidden visibility", { conversationIndexVisibility: "hidden" }],
    ["team private visibility", { conversationIndexVisibility: "team_private" }],
    ["internal recovery visibility", { conversationIndexVisibility: "internal_recovery" }],
    ["personal assistant role", { agentRoleKey: "personal_assistant" }],
    ["challenge cup role", { agentRoleKey: "challenge_cup_search" }],
    ["knowledge expansion role", { agentRoleKey: "knowledge_expansion_curator" }],
    ["direct session mismatch", { agentDirectSessionMismatch: true }],
    ["missing agent", { agentMissing: true }],
    ["archived agent status", { agentStatusCode: "archived_agent" }],
    ["deleted agent status", { agentStatusCode: "deleted_agent" }],
    ["conversation index errors", { conversationIndexErrors: ["invalid_conversation_index_kind"] }],
  ];
  it.each(hiddenCases)("hides the launch entry for %s", (_name, patch) => {
    expect(isChatCliLaunchVisible(patch ? sessionDetail(patch) : undefined)).toBe(false);
  });

  it("keeps legacy child and supervised session records eligible for CLI launch", () => {
    expect(isChatCliLaunchVisible(sessionDetail({
      parentSessionId: "parent-1",
      sessionKind: "child",
    }))).toBe(true);
    expect(isChatCliLaunchVisible(sessionDetail({ sessionKind: "supervised" }))).toBe(true);
  });

  it("treats only explicit private agent roles as excluded", () => {
    expect(isCliAgentLaunchExcludedRole(undefined)).toBe(false);
    expect(isCliAgentLaunchExcludedRole("")).toBe(false);
    expect(isCliAgentLaunchExcludedRole("research_assistant")).toBe(false);
    expect(isCliAgentLaunchExcludedRole("personal_assistant")).toBe(true);
    expect(isCliAgentLaunchExcludedRole("challenge_cup_coordinator")).toBe(true);
    expect(isCliAgentLaunchExcludedRole("knowledge_expansion_writer")).toBe(true);
  });

  it("shows the launch entry for an ordinary persistent personal agent snapshot", () => {
    expect(isChatCliLaunchVisible(sessionDetail(), agentSnapshot())).toBe(true);
  });

  it.each([
    ["personal assistant role", agentSnapshot({ roleKey: "personal_assistant" })],
    ["archived agent status", agentSnapshot({ status: "archived" })],
    ["non-persistent kind", agentSnapshot({ kind: "ephemeral" })],
    ["PA metadata profile", agentSnapshot({ metadata: { personalAssistantProfile: "personal_assistant_v1" } })],
    ["protected metadata", agentSnapshot({ metadata: { protected: true } })],
    ["system role metadata", agentSnapshot({ metadata: { systemRole: "platform" } })],
    ["research org role metadata", agentSnapshot({ metadata: { researchOrgRole: "lead" } })],
    ["team metadata", agentSnapshot({ metadata: { teamId: "team-1" } })],
    ["challenge cup team metadata", agentSnapshot({ metadata: { challengeCupTeamId: "cup-1" } })],
    ["knowledge expansion team metadata", agentSnapshot({ metadata: { knowledgeExpansionTeamId: "ke-1" } })],
    ["companion metadata", agentSnapshot({ metadata: { virtualHumanCompanion: "companion-1" } })],
    ["self wake metadata", agentSnapshot({ metadata: { virtualHumanSelfWake: true } })],
    ["life steward metadata", agentSnapshot({ metadata: { lifeStewardForAgentId: "agent-1" } })],
    ["team-created agent", agentSnapshot({ createdBy: "challenge_cup_team" })],
    ["internal recovery agent", agentSnapshot({ createdBy: "system_repair" })],
  ] as Array<[string, ChatCliLaunchAgentSnapshot]>)("hides the launch entry for %s", (_name, agent) => {
    expect(isChatCliLaunchVisible(sessionDetail(), agent)).toBe(false);
  });
});
