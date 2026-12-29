// @vitest-environment happy-dom
import React, { act, createRef } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AgentInstance, SessionSummary } from "../../api/types";
import { VuiProvider } from "../../components/vui";
import { markSessionActivitySeen, sessionActivityStamp } from "../sessionActivityIndicator";
import styles from "./ChatSessionBrowser.styles";
import {
  ChatSessionBrowser,
  type ChatSessionBrowserProps,
  type TaskCenterView,
} from "./ChatSessionBrowser";

type Receipt = { passed?: number; failed?: number; degraded?: number };
type SessionFixture = SessionSummary & { toolReceipt?: Receipt | null };

function session(id: string, patch: Partial<SessionSummary> & { toolReceipt?: Receipt | null } = {}): SessionFixture {
  const updatedAt = patch.updatedAt ?? new Date().toISOString();
  return {
    id,
    title: id,
    agentId: "agent-a",
    agentCode: "A-01",
    agentDisplayName: "Research Agent",
    status: "ready",
    taskSummary: `Summary for ${id}`,
    lastActive: updatedAt,
    updatedAt,
    currentPhase: "ready",
    ...patch,
  };
}

const agent = {
  agentId: "agent-a",
  agentCode: "A-01",
  displayName: "Research Agent",
  primaryMode: "research",
  roleKey: "research-agent",
  llmBindings: { dialogue: { modelId: "model-a" } },
  metadata: {},
  avatarImageUrl: "/agent-a.png",
} as AgentInstance;

function props(patch: Partial<ChatSessionBrowserProps> = {}): ChatSessionBrowserProps {
  return {
    sessions: [session("session-a")],
    agentsById: new Map([[agent.agentId, agent]]),
    activeSessionId: null,
    lang: "zh",
    resolveModelLabel: (modelId) => modelId === "model-a" ? "Model A" : undefined,
    onOpen: () => undefined,
    onCreate: () => undefined,
    onRetry: () => undefined,
    ...patch,
  };
}

async function mount(initialProps: ChatSessionBrowserProps) {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const host = document.createElement("div");
  document.body.append(host);
  const root: Root = createRoot(host);
  await act(async () => {
    root.render(<VuiProvider><ChatSessionBrowser {...initialProps} /></VuiProvider>);
  });
  return {
    host,
    update: async (nextProps: ChatSessionBrowserProps) => act(async () => {
      root.render(<VuiProvider><ChatSessionBrowser {...nextProps} /></VuiProvider>);
    }),
    unmount: async () => {
      await act(async () => root.unmount());
      host.remove();
    },
  };
}

function changeInput(input: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
  setter?.call(input, value);
  input.dispatchEvent(new Event("input", { bubbles: true }));
}

async function pressEnter(input: HTMLInputElement, init: KeyboardEventInit = {}) {
  const event = new KeyboardEvent("keydown", {
    key: "Enter",
    bubbles: true,
    cancelable: true,
    ...init,
  });
  await act(async () => {
    input.dispatchEvent(event);
  });
  return event;
}

function toolsFor(host: HTMLElement) {
  return host.querySelector<HTMLInputElement>('input[type="search"]')!.closest("label")!.parentElement!;
}

function clearFiltersButton(host: HTMLElement) {
  return [...host.querySelectorAll<HTMLButtonElement>("button")]
    .find((button) => button.textContent?.trim() === "清除筛选");
}

function filterButton(host: HTMLElement, id: string) {
  return host.querySelector<HTMLButtonElement>(`[data-session-status-filter="${id}"]`)!;
}

function visibleRowIds(host: HTMLElement) {
  return [...host.querySelectorAll<HTMLElement>("[data-session-browser-id]")]
    .map((row) => row.dataset.sessionBrowserId)
    .filter(Boolean)
    .sort();
}

afterEach(() => {
  sessionStorage.removeItem("vibelution.briefing.v1");
  document.body.innerHTML = "";
  vi.restoreAllMocks();
});

describe("ChatSessionBrowser task center", () => {
  it("avoids a premature all-clear while receipts load or fail", async () => {
    const data = props({ sessions: [session("quiet", { taskSummary: "" })] });
    const preview = await mount({ ...data, receiptsLoading: true });
    await act(async () => preview.host.querySelector<HTMLButtonElement>("[data-task-briefing-toggle]")!.click());
    expect(preview.host.textContent).toContain("正在加载任务");
    await preview.update({ ...data, receiptsUnavailable: true });
    expect(preview.host.textContent).toContain("数据不完整");
    expect(preview.host.textContent).not.toContain("待处理 0");
    expect(preview.host.textContent).not.toContain("该时段没有更新");
    const button = (text: string) => [...preview.host.querySelectorAll("button")].find(item => item.textContent === text)!;
    await act(async () => button("12 小时").click());
    await act(async () => button("仅待处理").click());
    await preview.update({ ...data, receiptsLoading: true });
    await preview.update(data);
    expect(button("12 小时").getAttribute("aria-pressed")).toBe("true");
    expect(button("仅待处理").getAttribute("aria-pressed")).toBe("true");
    expect(JSON.parse(sessionStorage.getItem("vibelution.briefing.v1")!)).toMatchObject({actionOnly:true});
    expect(preview.host.textContent).toContain("没有待处理事项");
    await preview.unmount();
  });

  it("opens a read-only briefing, follows source IDs and preserves list filters", async () => {
    const onOpen = vi.fn();
    const preview = await mount(props({
      sessions: [
        session("approval"), session("ended", { lastTurnStatus: "completed" }),
        session("old", { status: "paused", updatedAt: "2019-01-01T00:00:00Z" }),
      ],
      sessionIdsNeedingApproval: ["approval"], onOpen,
    }));
    const toggle = () => preview.host.querySelector<HTMLButtonElement>("[data-task-briefing-toggle]")!;
    await act(async () => filterButton(preview.host, "ended").click());
    await act(async () => toggle().click());
    expect(preview.host.textContent).toContain("需要我决定");
    expect(preview.host.textContent).toContain("范围外仍需跟进");
    expect(preview.host.querySelectorAll("[data-briefing-id]")).toHaveLength(3);
    expect(onOpen).not.toHaveBeenCalled();
    await act(async () => preview.host.querySelector<HTMLButtonElement>('[data-briefing-id="old"] button')!.click());
    expect(onOpen).toHaveBeenCalledWith("old");
    await act(async () => toggle().click());
    expect(visibleRowIds(preview.host)).toEqual(["ended"]);
    await preview.unmount();
  });

  it("renders the task center with an all-sessions entry and mutually exclusive group counts", async () => {
    const preview = await mount(props({
      sessions: [
        session("approval", { status: "running" }),
        session("continue", { status: "paused" }),
        session("issue", { lastTurnStatus: "failed_runtime" }),
        session("running", { status: "running" }),
        session("ended", { lastTurnStatus: "completed" }),
        session("ready"),
      ],
      runtimeRunningSessionIds: ["running"],
      sessionIdsNeedingApproval: ["approval"],
    }));
    try {
      expect(preview.host.querySelector("#chat-session-browser-title")?.textContent).toBe("任务中心");
      expect(preview.host.textContent).toContain("任务总览");
      expect(filterButton(preview.host, "all").textContent).toContain("全部会话");
      expect([...preview.host.querySelectorAll<HTMLElement>("[data-session-status-filter]")]
        .map((button) => button.dataset.sessionStatusFilter))
        .toEqual(["all", "approval", "needs_continue", "tool_issue", "running", "ended", "ready"]);
      expect(filterButton(preview.host, "all").dataset.taskCount).toBe("6");
      expect(filterButton(preview.host, "approval").dataset.taskCount).toBe("1");
      expect(filterButton(preview.host, "needs_continue").dataset.taskCount).toBe("1");
      expect(filterButton(preview.host, "tool_issue").dataset.taskCount).toBe("1");
      expect(filterButton(preview.host, "running").dataset.taskCount).toBe("1");
      expect(filterButton(preview.host, "ended").dataset.taskCount).toBe("1");
      expect(filterButton(preview.host, "ready").dataset.taskCount).toBe("1");
    } finally {
      await preview.unmount();
    }
  });

  it("refreshes running membership immediately without waiting for a server list refresh", async () => {
    const completed = session("session-a", {
      status: "completed",
      currentPhase: "completed",
      lastTurnStatus: "completed",
    });
    const base = props({
      sessions: [completed],
      runtimeRunningSessionIds: [],
      optimisticRunningSessionIds: [],
      sessionIdsNeedingApproval: [],
    });
    const preview = await mount(base);
    try {
      await act(async () => filterButton(preview.host, "ended").click());
      expect(visibleRowIds(preview.host)).toEqual(["session-a"]);

      await act(async () => filterButton(preview.host, "running").click());
      expect(visibleRowIds(preview.host)).toEqual([]);

      await preview.update({ ...base, optimisticRunningSessionIds: ["session-a"] });
      expect(visibleRowIds(preview.host)).toEqual(["session-a"]);
      expect(preview.host.querySelector('[data-session-browser-id="session-a"]')?.getAttribute("data-task-state")).toBe("running");
      expect(filterButton(preview.host, "ended").dataset.taskCount).toBe("0");

      await act(async () => filterButton(preview.host, "ended").click());
      expect(visibleRowIds(preview.host)).toEqual([]);
      await act(async () => filterButton(preview.host, "running").click());
      expect(visibleRowIds(preview.host)).toEqual(["session-a"]);

      await preview.update({
        ...base,
        sessions: [session("session-a", { status: "running", currentPhase: "tooling", lastTurnStatus: "running" })],
        runtimeRunningSessionIds: ["session-a"],
      });
      expect(visibleRowIds(preview.host)).toEqual(["session-a"]);

      await preview.update(base);
      expect(visibleRowIds(preview.host)).toEqual([]);
      await act(async () => filterButton(preview.host, "ended").click());
      expect(visibleRowIds(preview.host)).toEqual(["session-a"]);
    } finally {
      await preview.unmount();
    }
  });

  it("moves a task between running and approval as approval state refreshes", async () => {
    const running = session("session-a", { status: "running", currentPhase: "tooling" });
    const base = props({
      sessions: [running],
      runtimeRunningSessionIds: ["session-a"],
      sessionIdsNeedingApproval: [],
    });
    const preview = await mount(base);
    try {
      expect(filterButton(preview.host, "running").dataset.taskCount).toBe("1");
      expect(filterButton(preview.host, "approval").dataset.taskCount).toBe("0");

      await act(async () => filterButton(preview.host, "running").click());
      expect(visibleRowIds(preview.host)).toEqual(["session-a"]);

      await preview.update({ ...base, sessionIdsNeedingApproval: ["session-a"] });
      expect(visibleRowIds(preview.host)).toEqual([]);
      expect(filterButton(preview.host, "approval").dataset.taskCount).toBe("1");
      expect(filterButton(preview.host, "running").dataset.taskCount).toBe("0");

      await act(async () => filterButton(preview.host, "approval").click());
      expect(visibleRowIds(preview.host)).toEqual(["session-a"]);
      expect(preview.host.querySelector('[data-session-browser-id="session-a"]')?.textContent).toContain("待审批");
      expect(preview.host.textContent).toContain("处理待审批操作");

      await preview.update(base);
      expect(visibleRowIds(preview.host)).toEqual([]);
      await act(async () => filterButton(preview.host, "running").click());
      expect(visibleRowIds(preview.host)).toEqual(["session-a"]);
    } finally {
      await preview.unmount();
    }
  });

  it("keeps ended tasks in their group after read or open and separates every attention state", async () => {
    const timestamp = "2026-10-12T10:00:00.000Z";
    const activeCompleted = session("active-completed", {
      title: "Completed active session",
      status: "completed",
      currentPhase: "completed",
      updatedAt: timestamp,
      lastActive: timestamp,
    });
    const readCompleted = session("read-completed", {
      title: "Completed read session",
      status: "done",
      currentPhase: "done",
      updatedAt: timestamp,
      lastActive: timestamp,
    });
    const stillRunning = session("running-stale-completion", {
      title: "Running session with stale completion status",
      status: "completed",
      currentPhase: "running",
      lastTurnStatus: "running",
      updatedAt: timestamp,
      lastActive: timestamp,
    });
    const failedResting = session("failed-resting", {
      status: "ready",
      currentPhase: "ready",
      lastTurnStatus: "failed_runtime",
    });
    const paused = session("paused", { status: "paused", currentPhase: "paused" });
    markSessionActivitySeen(readCompleted.id, sessionActivityStamp(readCompleted));

    const preview = await mount(props({
      sessions: [
        activeCompleted,
        readCompleted,
        stillRunning,
        failedResting,
        session("ready-without-result"),
        paused,
      ],
      activeSessionId: activeCompleted.id,
    }));
    try {
      await act(async () => filterButton(preview.host, "ended").click());
      expect(visibleRowIds(preview.host)).toEqual([activeCompleted.id, readCompleted.id].sort());
      expect(preview.host.querySelector(`[data-session-browser-id="${readCompleted.id}"]`)?.textContent).toContain("回合已结束");

      await act(async () => filterButton(preview.host, "running").click());
      expect(visibleRowIds(preview.host)).toEqual([stillRunning.id]);

      await act(async () => filterButton(preview.host, "tool_issue").click());
      expect(visibleRowIds(preview.host)).toEqual([failedResting.id]);

      await act(async () => filterButton(preview.host, "needs_continue").click());
      expect(visibleRowIds(preview.host)).toEqual([paused.id]);

      await act(async () => filterButton(preview.host, "ready").click());
      expect(visibleRowIds(preview.host)).toEqual(["ready-without-result"]);
    } finally {
      await preview.unmount();
    }
  });

  it("shows result summary, understandable next step, acceptance caveat, and opens the original session", async () => {
    const onOpen = vi.fn();
    const ended = session("ended-default", {
      title: "旧标题",
      taskTitle: "核对季度报表",
      status: "completed",
      currentPhase: "completed",
      lastTurnStatus: "completed",
      resultCard: {
        status: "completed",
        summary: "已生成 3 份报表并整理差异。",
        changedFiles: ["report.csv", "notes.md"],
        validations: ["unit tests", "schema check"],
      },
    });
    const customNext = session("ended-custom", {
      taskTitle: "复核数据源",
      status: "completed",
      lastTurnStatus: "completed",
      resultCard: {
        status: "completed",
        summary: "已核对来源。",
        nextStep: "先核对数据源与交付物，再确认是否继续。",
      },
    });
    const preview = await mount(props({ sessions: [ended, customNext], onOpen }));
    try {
      const row = preview.host.querySelector<HTMLButtonElement>('[data-session-browser-id="ended-default"]')!;
      expect(row.getAttribute("data-task-state")).toBe("ended");
      expect(row.textContent).toContain("核对季度报表");
      expect(row.textContent).toContain("结果摘要");
      expect(row.textContent).toContain("已生成 3 份报表并整理差异。");
      expect(row.textContent).toContain("下一步");
      expect(row.textContent).toContain("回合已结束");
      expect(row.textContent).toContain("确认目标是否通过验收");
      expect(row.textContent).toContain("2 个变更文件 · 2 项验证");
      expect(row.textContent).toContain("打开原会话");
      expect(preview.host.textContent).not.toContain("目标成功");
      expect(preview.host.textContent).not.toContain("任务成功");

      const search = preview.host.querySelector<HTMLInputElement>('input[type="search"]')!;
      await act(async () => changeInput(search, "数据源"));
      expect(visibleRowIds(preview.host)).toEqual(["ended-custom"]);
      const customRow = preview.host.querySelector<HTMLButtonElement>('[data-session-browser-id="ended-custom"]')!;
      expect(customRow.textContent).toContain("先核对数据源与交付物，再确认是否继续。");
      await act(async () => customRow.click());
      expect(onOpen).toHaveBeenCalledWith("ended-custom");
    } finally {
      await preview.unmount();
    }
  });

  it("surfaces tool receipt failures and degraded results as tool issues", async () => {
    const preview = await mount(props({
      sessions: [session("tool-issue", {
        lastTurnStatus: "completed",
        toolReceipt: { passed: 2, failed: 1, degraded: 1 },
      })],
    }));
    try {
      const row = preview.host.querySelector<HTMLElement>('[data-session-browser-id="tool-issue"]')!;
      expect(row.dataset.taskState).toBe("tool_issue");
      expect(row.textContent).toContain("工具调用失败");
      expect(row.textContent).toContain("工具结果：2 通过 / 1 失败 / 1 降级");
      expect(row.textContent).toContain("1 项失败");
      expect(row.textContent).toContain("1 项降级");
      expect(filterButton(preview.host, "tool_issue").dataset.taskCount).toBe("1");
      expect(filterButton(preview.host, "ended").dataset.taskCount).toBe("0");
    } finally {
      await preview.unmount();
    }
  });

  it("filters by session content and task state, then opens the selected result", async () => {
    const onOpen = vi.fn();
    const preview = await mount(props({
      sessions: [
        session("compile-report", { title: "Review report", taskSummary: "Compile the final schedule", status: "running" }),
        session("other", { title: "Browse references", taskSummary: "Source notes", status: "ready" }),
      ],
      runtimeRunningSessionIds: ["compile-report"],
      onOpen,
    }));
    try {
      const search = preview.host.querySelector<HTMLInputElement>('input[type="search"]')!;
      await act(async () => changeInput(search, "compile"));
      expect(visibleRowIds(preview.host)).toEqual(["compile-report"]);

      await act(async () => filterButton(preview.host, "running").click());
      const result = preview.host.querySelector<HTMLButtonElement>('[data-session-browser-id="compile-report"]')!;
      await act(async () => result.click());
      expect(onOpen).toHaveBeenCalledOnce();
      expect(onOpen).toHaveBeenCalledWith("compile-report");
    } finally {
      await preview.unmount();
    }
  });

  it("keeps centered desktop layout, responsive task grid, and narrow-screen touch targets", async () => {
    const preview = await mount(props());
    try {
      const root = preview.host.querySelector<HTMLElement>("main.chatSessionBrowser")!;
      const tools = root.querySelector<HTMLInputElement>('input[type="search"]')!.closest("label")!.parentElement!;
      const filter = filterButton(preview.host, "all");
      const filters = root.querySelector<HTMLElement>('[role="group"]')!;

      expect(root.classList.contains("!mx-auto")).toBe(true);
      expect(root.classList.contains("!max-w-[960px]")).toBe(true);
      expect(tools.nextElementSibling?.contains(filters)).toBe(true);
      expect(styles.filterAction).toContain("max-sm:!min-h-11");
      expect(filters.classList.contains("grid-cols-2")).toBe(true);
      expect(filters.classList.contains("sm:!grid-cols-4")).toBe(true);
      expect(filter.classList.contains("!min-h-11")).toBe(true);
      expect(styles.root).toContain("sm:!px-[clamp(16px,4vw,44px)]");
      expect(styles.root).toContain("max-[390px]:!px-[13px]");
    } finally {
      await preview.unmount();
    }
  });

  it("supports English task center copy and completion wording without claiming success", async () => {
    const preview = await mount(props({
      lang: "en",
      sessions: [
        session("approve", { status: "running" }),
        session("continue", { status: "paused" }),
        session("issue", { lastTurnStatus: "failed_runtime" }),
        session("ended", { lastTurnStatus: "completed" }),
      ],
      sessionIdsNeedingApproval: ["approve"],
      runtimeRunningSessionIds: ["approve"],
    }));
    try {
      expect(preview.host.querySelector("#chat-session-browser-title")?.textContent).toBe("Task center");
      expect(filterButton(preview.host, "all").textContent).toContain("All sessions");
      expect(preview.host.textContent).toContain("Approval needed");
      expect(preview.host.textContent).toContain("Paused, needs continuation");
      expect(preview.host.textContent).toContain("Run failed");
      expect(preview.host.textContent).toContain("Turn ended");
      expect(preview.host.textContent).toContain("The turn has ended. Review the result summary and deliverables");
      expect(preview.host.textContent).toContain("Open original session");
      expect(preview.host.textContent).not.toContain("success");
      expect(preview.host.querySelector<HTMLInputElement>('input[type="search"]')?.placeholder)
        .toContain("Search tasks");
    } finally {
      await preview.unmount();
    }
  });

  it("groups by local day and orders recent sessions first", async () => {
    const now = new Date();
    const todayNewest = new Date(now); todayNewest.setHours(23, 0, 0, 0);
    const todayOlder = new Date(now); todayOlder.setHours(18, 0, 0, 0);
    const yesterday = new Date(now); yesterday.setDate(yesterday.getDate() - 1); yesterday.setHours(15, 0, 0, 0);
    const preview = await mount(props({
      sessions: [
        session("today-older", { updatedAt: todayOlder.toISOString(), lastActive: todayOlder.toISOString() }),
        session("yesterday", { updatedAt: yesterday.toISOString(), lastActive: yesterday.toISOString() }),
        session("today-newest", { updatedAt: todayNewest.toISOString(), lastActive: todayNewest.toISOString() }),
      ],
    }));
    try {
      const today = preview.host.querySelector('[data-session-group="today"]')!;
      expect([...today.querySelectorAll<HTMLElement>("[data-session-browser-id]")].map((row) => row.dataset.sessionBrowserId))
        .toEqual(["today-newest", "today-older"]);
      expect(preview.host.querySelectorAll('[data-session-group="yesterday"] [data-session-browser-id]')).toHaveLength(1);
    } finally {
      await preview.unmount();
    }
  });

  it("shows clear beside search only for an active query or status filter and clears both", async () => {
    const preview = await mount(props({
      sessions: [session("ended", { lastTurnStatus: "completed" }), session("ready")],
    }));
    try {
      const search = preview.host.querySelector<HTMLInputElement>('input[type="search"]')!;
      expect(clearFiltersButton(preview.host)).toBeUndefined();

      await act(async () => changeInput(search, "no-such-session"));
      expect(preview.host.textContent).toContain("没有找到匹配的任务会话");
      const queryClear = clearFiltersButton(preview.host);
      expect(queryClear).toBeDefined();
      expect(toolsFor(preview.host).contains(queryClear!)).toBe(true);
      expect([...preview.host.querySelectorAll<HTMLButtonElement>("button")]
        .filter((button) => button.textContent?.trim() === "清除筛选")).toHaveLength(1);
      await act(async () => queryClear!.click());
      expect(search.value).toBe("");
      expect(filterButton(preview.host, "all").getAttribute("aria-pressed")).toBe("true");
      expect(visibleRowIds(preview.host)).toEqual(["ended", "ready"]);

      await act(async () => filterButton(preview.host, "ended").click());
      expect(toolsFor(preview.host).contains(clearFiltersButton(preview.host)!)).toBe(true);
      await act(async () => changeInput(search, "no-such-session"));
      expect(preview.host.textContent).toContain("没有找到匹配的任务会话");
      expect([...preview.host.querySelectorAll<HTMLButtonElement>("button")]
        .filter((button) => button.textContent?.trim() === "清除筛选")).toHaveLength(1);
      await act(async () => clearFiltersButton(preview.host)!.click());
      expect(search.value).toBe("");
      expect(filterButton(preview.host, "all").getAttribute("aria-pressed")).toBe("true");
      expect(visibleRowIds(preview.host)).toEqual(["ended", "ready"]);
    } finally {
      await preview.unmount();
    }
  });

  it("restores a workbench's view after opening a result without leaking into a new workbench", async () => {
    const viewRef = createRef<TaskCenterView>();
    const data = props({ sessions: [session("ready"), session("ended", { lastTurnStatus: "completed" })], viewRef });
    const first = await mount(data);
    await act(async () => filterButton(first.host, "ready").click());
    await act(async () => changeInput(first.host.querySelector("input")!, "rea"));
    await act(async () => first.host.querySelector<HTMLButtonElement>("[data-task-briefing-toggle]")!.click());
    await first.unmount();

    const back = await mount(data);
    expect(back.host.textContent).toContain("返回任务列表");
    await act(async () => back.host.querySelector<HTMLButtonElement>("[data-task-briefing-toggle]")!.click());
    expect(back.host.querySelector("input")!.value).toBe("rea");
    expect(filterButton(back.host, "ready").getAttribute("aria-pressed")).toBe("true");
    expect(visibleRowIds(back.host)).toEqual(["ready"]);
    const fresh = await mount({ ...data, viewRef: createRef<TaskCenterView>() });
    expect(fresh.host.querySelector("input")!.value).toBe("");
    expect(visibleRowIds(fresh.host)).toEqual(["ended", "ready"]);
    await fresh.unmount();
    await act(async () => clearFiltersButton(back.host)!.click());
    expect(viewRef.current).toMatchObject({ query: "", statusFilter: "all", briefing: false });
    await back.unmount();
  });

  it("only opens an unambiguous, fully loaded search on plain Enter", async () => {
    const onOpen = vi.fn();
    const data = props({ sessions: [session("one"), session("two")], onOpen });
    const preview = await mount(data);
    const input = preview.host.querySelector("input")!;
    try {
      for (const term of [" ", "summary", "absent"]) {
        await act(async () => changeInput(input, term));
        await pressEnter(input);
      }
      await act(async () => changeInput(input, "one"));
      for (const init of [
        { shiftKey: true }, { ctrlKey: true }, { metaKey: true }, { altKey: true },
        { repeat: true }, { isComposing: true }, { keyCode: 229 }, { key: "Escape" },
      ]) {
        expect((await pressEnter(input, init)).defaultPrevented).toBe(false);
      }
      for (const state of [{ loading: true }, { error: "offline" }]) {
        await preview.update({ ...data, ...state });
        await pressEnter(input);
        await act(async () => changeInput(input, "absent"));
        expect(preview.host.textContent).not.toContain("没有找到匹配的任务会话");
        expect(preview.host.textContent).not.toContain("显示 0 / 2 个会话");
        await act(async () => changeInput(input, "one"));
      }
      expect(onOpen).not.toHaveBeenCalled();
      await preview.update(data);
      expect(input.getAttribute("aria-keyshortcuts")).toBe("Enter");
      expect((await pressEnter(input)).defaultPrevented).toBe(true);
      expect(onOpen).toHaveBeenCalledOnce();
      expect(onOpen).toHaveBeenCalledWith("one");
    } finally {
      await preview.unmount();
    }
  });

  it("renders loading and retryable error states", async () => {
    const onRetry = vi.fn();
    const preview = await mount(props({ sessions: [], loading: true, onRetry }));
    try {
      expect(preview.host.querySelector('[data-tone="loading"]')).not.toBeNull();
      expect(preview.host.textContent).toContain("正在加载任务…");
      await preview.update(props({ sessions: [], error: "Temporary catalog error", onRetry }));
      expect(preview.host.textContent).toContain("Temporary catalog error");
      expect(preview.host.textContent).toContain("任务暂时无法加载");
      const retry = [...preview.host.querySelectorAll<HTMLButtonElement>("button")]
        .find((button) => button.textContent?.includes("重试"));
      expect(retry).toBeDefined();
      await act(async () => retry!.click());
      expect(onRetry).toHaveBeenCalledOnce();
    } finally {
      await preview.unmount();
    }
  });

  it("keeps rendered rows mounted with an inline refreshing banner during loading pulses", async () => {
    const preview = await mount(props());
    try {
      expect(preview.host.querySelector('[data-session-browser-id="session-a"]')).not.toBeNull();
      await preview.update(props({ loading: true }));
      expect(preview.host.querySelector('[data-session-browser-id="session-a"]')).not.toBeNull();
      expect(preview.host.textContent).toContain("正在更新任务列表…");
      expect(preview.host.textContent).not.toContain("正在加载任务…");
    } finally {
      await preview.unmount();
    }
  });

  it("renders long results progressively but searches and counts every task", async () => {
    const onOpen = vi.fn();
    const sessions = Array.from({ length: 131 }, (_, i) => session("row-" + i, {
      updatedAt: new Date(Date.now() - i * 86400000).toISOString(),
      title: i === 130 ? "很久以前的唯一任务" : "测试任务 " + i,
    }));
    const preview = await mount(props({ sessions, onOpen }));
    try {
      const { host } = preview;
      const input = host.querySelector<HTMLInputElement>('input[type="search"]')!;
      const first = visibleRowIds(host);
      expect(first.length).toBeLessThan(sessions.length);
      expect(first).toContain("row-0");
      expect(first).not.toContain("row-130");
      expect(filterButton(host, "all").dataset.taskCount).toBe("131");
      await act(async () => changeInput(input, "很久以前"));
      expect(visibleRowIds(host)).toEqual(["row-130"]);
      await pressEnter(input);
      expect(onOpen).toHaveBeenCalledWith("row-130");
      await act(async () => changeInput(input, ""));
      expect(visibleRowIds(host)).toEqual(first);
      const main = host.querySelector("main")!;
      await act(async () => main.dispatchEvent(new Event("scroll")));
      expect(visibleRowIds(host).length).toBeGreaterThan(first.length);
      const more = host.querySelector<HTMLButtonElement>("[data-task-show-more]")!;
      await act(async () => more.click());
      expect(visibleRowIds(host)).toHaveLength(131);
      expect(host.querySelector("[data-task-show-more]")).toBeNull();
    } finally {
      await preview.unmount();
    }
  });

  it("shows the empty state only after loading completes without sessions", async () => {
    const preview = await mount(props({ sessions: [], loading: true }));
    try {
      expect(preview.host.querySelector('[data-tone="loading"]')).not.toBeNull();
      expect(preview.host.querySelector('[data-tone="empty"]')).toBeNull();
      await preview.update(props({ sessions: [] }));
      expect(preview.host.querySelector('[data-tone="empty"]')).not.toBeNull();
      expect(preview.host.textContent).toContain("还没有任务会话");
    } finally {
      await preview.unmount();
    }
  });
});
