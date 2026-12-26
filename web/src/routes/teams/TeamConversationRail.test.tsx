/** @vitest-environment happy-dom */
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import type { ChatRoomDetail, Team } from "../../api/types";
import { TeamConversationRail } from "./TeamConversationRail";
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

it("keeps team and canonical members in one actionable list, disabling unlinked members", () => {
  const team = { name: "开发团队", members: [
    { memberId: "one", agentId: "a", agentName: "林舟", role: "协调", agentStatus: "active" },
    { memberId: "two", agentId: "b", agentName: "顾言", role: "实现", agentStatus: "active" },
  ] } as Team;
  const room = { participants: [{ kind: "agent", agentId: "a", sessionId: "native-a" }] } as ChatRoomDetail;
  const group = vi.fn(), member = vi.fn();
  const host = document.createElement("div"); document.body.append(host); const root = createRoot(host);
  try {
    act(() => root.render(<TeamConversationRail team={team} room={room} lang="zh" selectedMemberId="one" groupSelected={false} onOpenGroup={group} onOpenMember={member} />));
    const entries = host.querySelectorAll<HTMLButtonElement>("nav button");
    expect(entries).toHaveLength(3); expect(entries[0].textContent).toContain("开发团队");
    expect(entries[1].getAttribute("aria-pressed")).toBe("true"); expect(entries[2].disabled).toBe(true);
    expect(entries[2].textContent).toContain("未同步");
    act(() => { entries[0].click(); entries[1].click(); entries[2].click(); });
    expect(group).toHaveBeenCalledOnce(); expect(member).toHaveBeenCalledExactlyOnceWith(team.members[0], "native-a");
  } finally { act(() => root.unmount()); host.remove(); }
});

it("routes missing sessions to one room-level sync action and stale members to their own configuration, retaining busy and error state", () => {
  const team = { name: "开发团队", members: [
    { memberId: "missing", agentId: "a", agentName: "林舟", role: "协调", agentStatus: "active" },
    { memberId: "stale", agentId: "b", agentName: "顾言", role: "实现", agentStatus: "stale" },
  ] } as Team;
  const room = { participants: [{ kind: "agent", agentId: "b", sessionId: "stale-native" }] } as ChatRoomDetail;
  const sync = vi.fn(), configure = vi.fn(), member = vi.fn();
  const host = document.createElement("div"); document.body.append(host); const root = createRoot(host);
  const render = (pending = false, disabledReason = "") => act(() => root.render(<TeamConversationRail team={team} room={room} lang="zh"
    selectedMemberId="" groupSelected={false} onOpenGroup={vi.fn()} onOpenMember={member}
    onSyncRoom={sync} onConfigureMember={configure} syncPending={pending} syncDisabledReason={disabledReason} syncError="同步失败，请重试" />));
  try {
    render();
    const syncButton = host.querySelector<HTMLButtonElement>('[aria-label="同步成员会话"]')!;
    const configureButton = host.querySelector<HTMLButtonElement>('[aria-label="顾言 · 配置成员"]')!;
    expect(host.querySelectorAll<HTMLButtonElement>('[aria-label$="· 同步会话"]')).toHaveLength(0);
    expect(host.textContent).toContain("1 位成员的会话尚未同步");
    expect(host.textContent).toContain("未同步");
    expect(host.textContent).toContain("成员配置不可用");
    act(() => { syncButton.click(); configureButton.click(); });
    expect(sync).toHaveBeenCalledOnce();
    expect(configure).toHaveBeenCalledExactlyOnceWith("stale");
    expect(member).not.toHaveBeenCalled();
    expect(host.querySelector('[role="alert"]')?.textContent).toBe("同步失败，请重试");
    render(false, "请先配置可用成员");
    const disabledSyncButton = host.querySelector<HTMLButtonElement>('[aria-label="同步成员会话"]')!;
    expect(disabledSyncButton.disabled).toBe(true);
    expect(host.querySelector('[role="note"]')?.getAttribute("aria-label")).toContain("请先配置可用成员");
    act(() => disabledSyncButton.click());
    expect(sync).toHaveBeenCalledOnce();
    render(true);
    const pendingSyncButton = host.querySelector<HTMLButtonElement>('[aria-label="同步成员会话"]')!;
    expect(pendingSyncButton.disabled).toBe(true);
    expect(host.querySelector<HTMLButtonElement>('[aria-label="顾言 · 配置成员"]')!.disabled).toBe(false);
    act(() => pendingSyncButton.click());
    expect(sync).toHaveBeenCalledOnce();
  } finally { act(() => root.unmount()); host.remove(); }
});

it("shows one sync prompt for several unsynced members instead of repeating it on every row, in both languages", () => {
  const team = { name: "开发团队", members: [
    { memberId: "m1", agentId: "a", agentName: "林舟", role: "协调", agentStatus: "active" },
    { memberId: "m2", agentId: "b", agentName: "顾言", role: "实现", agentStatus: "active" },
    { memberId: "m3", agentId: "c", agentName: "沈青", role: "评审", agentStatus: "active" },
    { memberId: "m4", agentId: "d", agentName: "周行", role: "测试", agentStatus: "active" },
  ] } as Team;
  const sync = vi.fn();
  const host = document.createElement("div"); document.body.append(host); const root = createRoot(host);
  try {
    act(() => root.render(<TeamConversationRail team={team} room={null} lang="zh" selectedMemberId="" groupSelected={false}
      onOpenGroup={vi.fn()} onOpenMember={vi.fn()} onSyncRoom={sync} />));
    const syncButtons = [...host.querySelectorAll<HTMLButtonElement>("button")].filter((button) => button.textContent === "同步会话");
    expect(syncButtons).toHaveLength(1);
    expect(syncButtons[0].getAttribute("aria-label")).toBe("同步成员会话");
    expect(host.textContent).toContain("4 位成员的会话尚未同步");
    expect([...host.querySelectorAll("span")].filter((span) => span.textContent === "未同步")).toHaveLength(4);
    act(() => { syncButtons[0].focus(); expect(document.activeElement).toBe(syncButtons[0]); syncButtons[0].click(); });
    expect(sync).toHaveBeenCalledOnce();
    act(() => root.render(<TeamConversationRail team={team} room={null} lang="en" selectedMemberId="" groupSelected={false}
      onOpenGroup={vi.fn()} onOpenMember={vi.fn()} onSyncRoom={sync} />));
    expect(host.textContent).toContain("4 member sessions are not synced yet");
    expect(host.querySelectorAll<HTMLButtonElement>('[aria-label="Sync member sessions"]')).toHaveLength(1);
    expect(host.querySelectorAll<HTMLButtonElement>('[aria-label="Sync member sessions"]')[0].textContent).toBe("Sync sessions");
  } finally { act(() => root.unmount()); host.remove(); }
});

it("keeps long member identities readable in place and in their member-level actions", () => {
  const longName = "跨学科用户研究与实证分析负责人";
  const longRole = "连接计算化学、统计建模、数据工程与科研写作的跨阶段协调与质量审查";
  const team = { name: "长期科研协作团队", members: [
    { memberId: "long", agentId: "a", agentName: longName, role: longRole, agentStatus: "stale" },
  ] } as Team;
  const configure = vi.fn();
  const host = document.createElement("div"); document.body.append(host); const root = createRoot(host);
  try {
    act(() => root.render(<TeamConversationRail team={team} room={null} lang="zh" selectedMemberId="" groupSelected={false}
      onOpenGroup={vi.fn()} onOpenMember={vi.fn()} onConfigureMember={configure} />));
    const row = host.querySelector<HTMLButtonElement>('[aria-label$=" · 成员对话"]')!;
    expect(row.textContent).toContain(longName);
    expect(row.textContent).toContain(longRole);
    expect([...row.querySelectorAll<HTMLElement>("[title]")].map((node) => node.title)).toEqual([longName, longRole]);
    const configureButton = host.querySelector<HTMLButtonElement>(`[aria-label="${longName} · 配置成员"]`)!;
    expect(configureButton.textContent).toBe("配置成员");
    act(() => configureButton.click());
    expect(configure).toHaveBeenCalledExactlyOnceWith("long");
  } finally { act(() => root.unmount()); host.remove(); }
});
