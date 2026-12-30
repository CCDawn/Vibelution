// @vitest-environment happy-dom
import React, { act } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { LauncherAssistantDispatch, LauncherAssistantStatus, LauncherAssistantTeamRun, LauncherAssistantTeamRunsPage } from "../../../api/launcherAssistant";
import type { LauncherTaskCleanupPreview, LauncherTaskCleanupResult, LauncherTaskCleanupTarget } from "../../../api/launcherAssistantTaskCleanup";
import { LauncherAssistantTaskCards } from "./LauncherAssistantTaskCards";
import { LauncherAssistantTaskSidebar } from "./LauncherAssistantTaskSidebar";
import { LauncherTaskModelControls } from "./__fixtures__/LauncherTaskModelControls";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
type CleanupRequest = { targets: LauncherTaskCleanupTarget[] };
const cleanupKey = (target: LauncherTaskCleanupTarget) => JSON.stringify([target.kind, target.projectId,
  target.kind === "dispatch" ? target.dispatchId : target.originAction, target.kind === "team_run" ? target.requestId : null]);
const dispatch = (overrides: Partial<LauncherAssistantDispatch> = {}): LauncherAssistantDispatch => ({
  dispatchId: "dispatch-1", projectId: "project-1", nativeTaskId: "native-1", title: "委派周报",
  receipt: { taskId: "native-1", status: "succeeded" }, ...overrides,
});
const team = (overrides: Partial<LauncherAssistantTeamRun> = {}): LauncherAssistantTeamRun => ({
  projectId: "project-1", requestId: "request-1", originAction: "team_run", teamId: "team-1", flowId: "flow-1", runId: "run-1",
  title: "团队周报", status: "completed", readState: "ready", revision: "r1", observedAt: "2026-11-04T01:00:00Z",
  businessAcceptance: "not_evaluated", ...overrides,
});
const page = (teamRuns: LauncherAssistantTeamRun[], overrides: Partial<LauncherAssistantTeamRunsPage> = {}): LauncherAssistantTeamRunsPage => ({
  schemaVersion: 1, assistant: { agentId: status.assistant.agentId, directSessionId: status.assistant.directSessionId }, teamRuns, offset: 0, total: teamRuns.length, nextCursor: null, state: "ready",
  coverage: { kind: "local_associations", historyComplete: false, legacyUnrecoverable: 0, invalidRecords: 0 }, ...overrides,
});
const preview = ({ targets }: CleanupRequest, blocked = false): LauncherTaskCleanupPreview => ({
  schemaVersion: 1, fingerprint: "native-preview", estimatedBytes: targets.length * 4096,
  items: targets.map(target => ({ key: cleanupKey(target), title: "周报", status: blocked ? "blocked" : "ready", estimatedBytes: 4096,
    resources: [{ kind: "task_files", count: 2, bytes: 4096 }],
    retained: [{ kind: "project", reason: "shared_project_source" }],
    ...(blocked ? { reason: "工作区存在未提交改动" } : {}) })),
});
const outcome = ({ targets }: CleanupRequest, itemStatus: "deleted" | "partial" | "blocked" = "deleted"): LauncherTaskCleanupResult => ({
  schemaVersion: 1, releasedBytes: 0, items: targets.map(target => ({ key: cleanupKey(target), status: itemStatus,
    releasedBytes: 0, retained: [], failures: [] })),
});
let root: Root | null, container: HTMLDivElement, client: QueryClient, status: LauncherAssistantStatus;
let indexed: unknown[];
let rows: LauncherAssistantDispatch[], dispatchReply: () => Promise<LauncherAssistantDispatch[]>;
let teamReply: (cursor?: string) => Promise<LauncherAssistantTeamRunsPage>;
let previewReply: (request: CleanupRequest) => Promise<LauncherTaskCleanupPreview>;
let executeReply: (request: CleanupRequest) => Promise<LauncherTaskCleanupResult>;
let invoke: ReturnType<typeof vi.fn>, visibility: DocumentVisibilityState;

beforeEach(() => {
  vi.useFakeTimers(); visibility = "visible";
  vi.spyOn(document, "visibilityState", "get").mockImplementation(() => visibility);
  vi.spyOn(HTMLElement.prototype, "getClientRects").mockReturnValue([{ width: 100, height: 30 } as DOMRect] as unknown as DOMRectList);
  status = { teamRunsVersion: 1, assistant: { agentId: "assistant-1", directSessionId: "session-1", displayName: "助理" } };
  indexed = [{projectId:"project-1",projectName:"",state:"not_authorized",index:null}];
  rows = [dispatch()]; dispatchReply = async () => rows; teamReply = async () => page([team()]);
  previewReply = async request => preview(request); executeReply = async request => outcome(request);
  invoke = vi.fn(async (request: { operation: string; cursor?: string } & Partial<CleanupRequest>) => {
    if (request.operation === "status") return status;
    if (request.operation === "projectTasks") return { assistant: status.assistant, offset: 0, totalProjects: indexed.length,
      observedAt: new Date().toISOString(), projects: indexed };
    if (request.operation === "dispatches") return { dispatches: await dispatchReply() };
    if (request.operation === "teamRuns") return teamReply(request.cursor);
    if (request.operation === "previewTaskCleanup") return previewReply(request as CleanupRequest);
    if (request.operation === "executeTaskCleanup") return executeReply(request as CleanupRequest);
    throw new Error(`Unexpected operation: ${request.operation}`);
  });
  vi.stubGlobal("vibelutionLauncherAssistant", { invoke });
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  container = document.createElement("div"); document.body.appendChild(container); root = createRoot(container);
});
afterEach(async () => {
  await act(async () => { root?.unmount(); }); container.remove(); client.clear();
  vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers();
});
async function settle(milliseconds = 5) {
  for (let index = 0; index < milliseconds; index += 1) await act(async () => { await vi.advanceTimersByTimeAsync(1); });
}
async function render() {
  await act(async () => { root!.render(<QueryClientProvider client={client}><LauncherAssistantTaskCards>
    <LauncherTaskModelControls /><LauncherAssistantTaskSidebar />
  </LauncherAssistantTaskCards></QueryClientProvider>); });
  await settle();
}
function button(label: string): HTMLButtonElement {
  const node = [...document.body.querySelectorAll<HTMLButtonElement>("button")].find(candidate => candidate.textContent === label || candidate.getAttribute("aria-label") === label);
  if (!node) throw new Error(`Missing button: ${label}`); return node;
}
async function click(label: string) {
  await act(async () => {
    const node = button(label);
    if (node.getAttribute("role") === "tab") node.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, button: 0 }));
    node.click();
  }); await settle();
}
const requests = (operation: string) => invoke.mock.calls.map(([request]) => request).filter(request => request.operation === operation);
const executed = (): LauncherTaskCleanupTarget[] => requests("executeTaskCleanup").flatMap(request => request.targets ?? []);
const cleanupDialog = () => document.body.querySelector<HTMLElement>('[data-vui="launcher-task-cleanup"]')!;
async function confirmCleanup() { await click("确认清理", cleanupDialog()); }
async function openCleanupFromDetail() {
  const trigger = container.querySelector<HTMLButtonElement>('article button[aria-haspopup="dialog"]')!;
  await act(async () => { trigger.click(); }); await settle();
  await click("清理", document.body.querySelector('[data-vui="launcher-task-detail"]')!);
}

describe("independent cleanup sources", () => {
  it.each(["dispatch", "team_run"] as const)("cleans the healthy source when %s fails and discards incomplete team pagination", async failedSource => {
    await render();
    if (failedSource === "dispatch") dispatchReply = async () => { throw new Error("dispatch offline"); };
    else teamReply = async cursor => {
      if (cursor) throw new Error("team page offline");
      const nextCursor = btoa(JSON.stringify({ snapshot: "a".repeat(64), offset: 1 })).replace(/=+$/, "").replace(/\+/g, "-").replace(/\//g, "_");
      return page([team()], { total: 2, nextCursor });
    };
    await click("清理已结束");
    expect(requests("previewTaskCleanup")).toHaveLength(1);
    expect(executed()).toEqual([]);
    expect(cleanupDialog().textContent).toContain(failedSource === "dispatch" ? "普通委派来源未核验" : "团队运行来源未核验");
    expect(cleanupDialog().textContent).toContain("可清理 1 项");
    await confirmCleanup();
    expect(executed().map(target => target.kind)).toEqual([failedSource === "dispatch" ? "team_run" : "dispatch"]);
    expect(cleanupDialog().textContent).toContain("已清理 1 项");
    if (failedSource === "team_run") expect(requests("teamRuns").some(request => request.cursor)).toBe(true);
    expect(button("重试未核验来源与剩余项")).toBeTruthy();
  });

  it("recollects recovered sources on retry and uses the current list after a successful deletion", async () => {
    await render();
    let unavailable = true;
    dispatchReply = async () => { if (unavailable) throw new Error("offline"); return rows; };
    let teamRows = [team()]; teamReply = async () => page(teamRows);
    executeReply = async request => { if (request.targets.some(target => target.kind === "team_run")) teamRows = []; return outcome(request); };
    await click("清理已结束");
    await confirmCleanup();
    const previousDispatchReads = requests("dispatches").length, previousTeamReads = requests("teamRuns").length;
    unavailable = false;
    await click("重试未核验来源与剩余项");
    expect(requests("dispatches").length).toBeGreaterThan(previousDispatchReads);
    expect(requests("teamRuns").length).toBeGreaterThan(previousTeamReads);
    expect(requests("previewTaskCleanup").at(-1)?.targets?.map((target: LauncherTaskCleanupTarget) => target.kind)).toEqual(["dispatch"]);
    expect(executed().map(target => target.kind)).toEqual(["team_run"]);
    await confirmCleanup();
    expect(executed().map(target => target.kind)).toEqual(["team_run", "dispatch"]);
    expect(cleanupDialog().textContent).not.toContain("来源未核验");
  });

  it("reports both unverified sources instead of an empty task list and can retry them", async () => {
    await render();
    dispatchReply = async () => { throw new Error("dispatch offline"); };
    teamReply = async () => { throw new Error("team offline"); };
    await click("清理已结束");
    expect(requests("previewTaskCleanup")).toHaveLength(0);
    expect(cleanupDialog().textContent).toContain("普通委派来源未核验");
    expect(cleanupDialog().textContent).toContain("团队运行来源未核验");
    expect(cleanupDialog().textContent).not.toContain("当前没有可批量清理");
    dispatchReply = async () => rows; teamReply = async () => page([team()]);
    await click("重试未核验来源与剩余项");
    expect(requests("previewTaskCleanup")).toHaveLength(1);
    expect(executed()).toHaveLength(0);
    await confirmCleanup();
    expect(executed()).toHaveLength(2);
  });

  it("retries only unfinished targets when every source was verified", async () => {
    await render();
    executeReply = async request => ({ ...outcome(request), items: request.targets.map(target => ({
      key: cleanupKey(target), status: target.kind === "team_run" ? "blocked" as const : "deleted" as const, releasedBytes: 0, retained: [], failures: [],
    })) });
    await click("清理已结束");
    await confirmCleanup();
    const previousReads = requests("dispatches").length + requests("teamRuns").length;
    executeReply = async request => outcome(request);
    await click("重试清理");
    expect(requests("executeTaskCleanup")).toHaveLength(1);
    expect(requests("previewTaskCleanup").at(-1)?.targets?.map((target: LauncherTaskCleanupTarget) => target.kind)).toEqual(["team_run"]);
    await confirmCleanup();
    expect(requests("executeTaskCleanup").at(-1)?.targets?.map((target: LauncherTaskCleanupTarget) => target.kind)).toEqual(["team_run"]);
    // Post-action invalidation is the only reread; no extra collection pass.
    expect(requests("dispatches").length + requests("teamRuns").length - previousReads).toBe(2);
  });

  it.each(["identity", "hidden", "unmounted"] as const)("cancels every source before cleanup after %s changes", async change => {
    await render();
    let finish!: (value: LauncherAssistantDispatch[]) => void;
    const held = new Promise<LauncherAssistantDispatch[]>(resolve => { finish = resolve; });
    dispatchReply = () => held;
    await click("清理已结束");
    dispatchReply = async () => rows;
    if (change === "identity") {
      status = { ...status, assistant: { agentId: "assistant-2", directSessionId: "session-2", displayName: "新助理" } };
      await act(async () => { client.setQueryData(["launcher-assistant", "status"], status); }); await settle();
    } else if (change === "hidden") {
      visibility = "hidden"; await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    } else await act(async () => { root!.unmount(); root = null; });
    const teamReads = requests("teamRuns").length;
    await act(async () => { finish(rows); }); await settle();
    if (change !== "identity") expect(requests("teamRuns")).toHaveLength(teamReads);
    expect(requests("previewTaskCleanup")).toHaveLength(0);
    expect(requests("executeTaskCleanup")).toHaveLength(0);
  });
});

describe("stable grouping and readable results", () => {
  it("keeps the first default category through a valid unknown observation and recovery", async () => {
    rows = [dispatch({ receipt: { taskId: "native-1", status: "running" } })]; teamReply = async () => page([]);
    await render();
    expect(button("进行中 1").getAttribute("aria-selected")).toBe("true");
    rows = [dispatch({ lastError: { message: "temporarily unavailable" }, receipt: { taskId: "native-1", status: "running" } })];
    await click("刷新");
    expect(button("进行中 0").getAttribute("aria-selected")).toBe("true");
    expect(container.textContent).toContain("暂无此类任务");
    await click("待处理 1");
    rows = [dispatch({ receipt: { taskId: "native-1", status: "running" } })];
    await click("刷新");
    expect(button("待处理 0").getAttribute("aria-selected")).toBe("true");
  });

  it("chooses a new default for a different assistant identity", async () => {
    teamReply = async () => page([]); await render();
    expect(button("已结束 1").getAttribute("aria-selected")).toBe("true");
    status = { ...status, assistant: { agentId: "assistant-2", directSessionId: "session-2", displayName: "新助理" } };
    rows = [dispatch({ receipt: { taskId: "native-1", status: "running" } })];
    await act(async () => { client.setQueryData(["launcher-assistant", "status"], status); }); await settle();
    expect(button("进行中 1").getAttribute("aria-selected")).toBe("true");
  });

  it("shows the real preview scope and retained items before zero-byte success", async () => {
    await render(); await click("清理已结束");
    expect(executed()).toHaveLength(0);
    expect(cleanupDialog().textContent).toContain("可清理 2 项 · 受阻 0 项 · 预计释放 8,192 字节");
    expect(cleanupDialog().textContent).toContain("将清理：任务文件 × 2 · 4,096 字节");
    expect(cleanupDialog().textContent).toContain("将保留 项目 — 这是共享项目源码，保留工作区。");
    expect(cleanupDialog().textContent).toContain("专属会话内容、附件和可安全清理的独占文件");
    expect(cleanupDialog().textContent).toContain("团队运行仅移除关联");
    await confirmCleanup();
    expect(cleanupDialog().textContent).toContain("已清理 2 项 · 部分清理 0 项 · 受阻 0 项");
    expect(cleanupDialog().textContent).toContain("实际释放 0 字节");
  });

  it("omits permanent history caveats while retaining unavailable team state", async () => {
    teamReply = async () => page([team()], { coverage: { kind: "local_associations", historyComplete: false, legacyUnrecoverable: 2, invalidRecords: 0 } });
    await render();
    expect(container.textContent).not.toContain("可显示的历史有限");
    expect(container.textContent).not.toContain("部分旧关联无法恢复");
    expect(container.textContent).not.toContain("部分团队关联或状态暂无法核验");
    teamReply = async () => { throw new Error("offline"); }; await click("刷新");
    expect(container.textContent).toContain("团队运行状态暂不可用");
    expect(container.textContent).not.toContain("任务状态暂不可用");
  });
});

describe("cleanup focus recovery", () => {
  it("returns focus to the details trigger after closing a blocked preview opened from details", async () => {
    teamReply = async () => page([]); await render();
    const trigger = container.querySelector<HTMLButtonElement>('article button[aria-haspopup="dialog"]')!;
    expect(container.querySelector('[data-assistant-task-cleanup]')).toBeNull();
    let finish!: (value: LauncherTaskCleanupPreview) => void, request!: CleanupRequest;
    previewReply = async input => { request = input; return new Promise(resolve => { finish = resolve; }); };
    await act(async () => { trigger.focus(); trigger.click(); }); await settle();
    await click("清理", document.body.querySelector('[data-vui="launcher-task-detail"]')!);
    expect(cleanupDialog().textContent).toContain("正在准备清理");
    await act(async () => { finish(preview(request, true)); }); await settle();
    expect(cleanupDialog().textContent).toContain("受阻 1 项");
    await click("取消"); await settle(32);
    expect(document.activeElement).toBe(container.querySelector('article button[aria-haspopup="dialog"]'));
  });

  it("focuses the selected category tab after the cleaned task disappears", async () => {
    teamReply = async () => page([]); await render();
    executeReply = async request => { rows = []; return outcome(request); };
    await openCleanupFromDetail();
    expect(executed()).toHaveLength(0);
    await confirmCleanup();
    expect(container.querySelector("article")).toBeNull();
    await click("关闭"); await settle(32);
    const selectedTab = container.querySelector<HTMLButtonElement>('[role="tab"][aria-selected="true"]')!;
    expect(selectedTab).toBeTruthy();
    expect(selectedTab.textContent).toBe("已结束 0");
    expect(selectedTab.getClientRects().length).toBeGreaterThan(0);
    expect(selectedTab.closest('[hidden],[aria-hidden="true"],[inert]')).toBeNull();
    expect(document.activeElement).toBe(selectedTab);
  });

  it("returns focus to the bulk action when only some rows are removed", async () => {
    rows = [dispatch({ dispatchId: "dispatch-1", title: "甲", receipt: { taskId: "native-1", status: "succeeded" } }),
      dispatch({ dispatchId: "dispatch-2", title: "乙", receipt: { taskId: "native-2", status: "failed" } })];
    teamReply = async () => page([]);
    executeReply = async request => {
      rows = rows.slice(1);
      return { ...outcome(request), items: request.targets!.map((target, index) => ({
        key: cleanupKey(target), status: index === 0 ? "deleted" as const : "blocked" as const,
        releasedBytes: 0, retained: [], failures: [],
      })) };
    };
    await render();
    const bulk = button("清理已结束");
    await act(async () => { bulk.focus(); bulk.click(); }); await settle();
    await confirmCleanup();
    expect(container.querySelectorAll("article")).toHaveLength(1);
    await click("关闭"); await settle(32);
    expect(button("清理已结束")).toBe(bulk);
    expect(document.activeElement).toBe(bulk);
  });

  it.each(["identity", "hidden", "unmounted"] as const)("does not restore old task focus when %s changes", async change => {
    teamReply = async () => page([]); previewReply = async request => preview(request, true);
    await render(); await openCleanupFromDetail();
    const focus = vi.spyOn(HTMLElement.prototype, "focus"); focus.mockClear();
    if (change === "identity") {
      status = { ...status, assistant: { agentId: "assistant-2", directSessionId: "session-2", displayName: "新助理" } };
      await act(async () => { client.setQueryData(["launcher-assistant", "status"], status); });
    } else if (change === "hidden") {
      visibility = "hidden"; await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    } else await act(async () => { root!.unmount(); root = null; });
    await settle(32);
    expect(focus).not.toHaveBeenCalled();
  });
});

it("shares one visible project activity read and never executes when inspecting a task", async () => {
  status.projectTasksVersion = 1;
  await render();
  expect(requests("projectTasks")).toHaveLength(1);
  await click("跨项目任务中心");
  await settle();
  const center = document.querySelector("[data-project-task-center]")!;
  expect(requests("projectTasks")).toHaveLength(1);
  expect(center.textContent).toContain("缺少任务读取授权");
  expect(center.textContent).toContain("待验收 2");
  await act(async () => center.querySelector<HTMLButtonElement>("button[role=tab][aria-selected=true]")?.click());
  await click("完成");
  await settle();
  expect(document.querySelector("[data-project-task-center]")).toBeNull();
  expect(executed()).toEqual([]);
});

it("distinguishes disconnected from connected without activity, with no background reads", async () => {
  status.projectTasksVersion = 1;
  rows = []; teamReply = async()=>page([]); indexed = [];
  await render();
  expect(container.textContent).toContain("尚未连接项目");
  expect(container.textContent).toContain("进行中 —");
  const project = {projectId:"p", projectName:"Example", state:"ready", index:{total:0,tasks:[]}};
  indexed = [project];
  await click("跨项目任务中心");
  await click("刷新进度");
  expect(container.textContent).toContain("部分项目未接入流程监测");
  expect(container.textContent).toContain("进行中 —");
  indexed = [{...project,runs:["team_run","research_run"].map(kind=>({kind,state:"ready",total:0,items:[]}))}];
  await click("刷新进度");
  expect(container.textContent).toContain("1 个项目 · 自动更新");
  expect(container.textContent).toContain("进行中 0");
  const before = requests("projectTasks").length;
  visibility = "hidden";
  await act(async()=>{document.dispatchEvent(new Event("visibilitychange"));});
  await act(async()=>{await vi.advanceTimersByTimeAsync(61000);});
  expect(requests("projectTasks")).toHaveLength(before);
});
it("deduplicates native task ids by project without creating a second control", async () => {
  status.projectTasksVersion = 1;
  rows = [dispatch({receipt:{taskId:"native-1",status:"running"}})];
  const task = {taskId:"native-1", kind:"research_task",status:"running",updatedAt:new Date().toISOString()};
  indexed = ["project-1","project-2"].map(projectId=>({projectId,projectName:projectId,state:"ready",index:{total:1,tasks:[task]}}));
  await render();
  expect(container.textContent).toContain("进行中 2");
  expect(container.textContent).toContain("project-2");
  expect(container.textContent).toContain("科研任务 · 运行中");
  await click("跨项目任务中心");
  expect(document.querySelector("[data-project-task-center]")!.textContent).toContain("进行中 2");
  expect(executed()).toEqual([]);
});

it("discovers new work from history, tracks real changes and respects explicit filters", async () => {
  status.projectTasksVersion = 1;
  teamReply = async()=>page([]);
  const run = {teamId:"team-1",flowId:"flow-1",runId:"run-1",status:"running",nodeId:"",attempt:null,pending:null};
  const research = {...run, nodeId:"evaluation",attempt:2,progressFingerprint:"a".repeat(64)};
  const feeds = [{kind:"team_run",state:"ready",total:1,items:[run]},
    {kind:"research_run",state:"ready",total:1,items:[research]}];
  const project = {projectId:"project-1",projectName:"Example",state:"ready",index:{total:0,tasks:[]}};
  indexed = [project];
  await render();
  expect(button("已结束 1").getAttribute("aria-selected")).toBe("true");
  rows = [dispatch({receipt:{taskId:"native-1",status:"running"}})];
  teamReply = async()=>page([team({status:"running",current:1,stepCount:4})]);
  indexed = [{...project,runs:feeds}];
  const tick = async(ms:number) => {
    await act(async()=>{await vi.advanceTimersByTimeAsync(ms);});
    await settle();
  };
  await tick(12050);
  expect(button("进行中 3").getAttribute("aria-selected")).toBe("true");
  expect(container.textContent).toContain("第 2 / 4 步");
  expect(container.textContent).toContain("evaluation · 第 2 次");
  await tick(5100);
  expect(container.textContent).not.toContain("检测到进展");
  research.progressFingerprint = "b".repeat(64);
  research.status = "waiting_human";
  await tick(5100);
  expect(button("待处理 1").getAttribute("aria-selected")).toBe("true");
  expect(container.textContent).toContain("科研任务 · 待人工确认");
  expect(container.textContent).toContain("检测到进展");
  await click("进行中 2");
  await tick(5100);
  expect(button("进行中 2").getAttribute("aria-selected")).toBe("true");
  await click("跨项目任务中心");
  expect(document.querySelector("[data-project-task-center]")!.textContent).toContain("科研任务 · 待人工确认");
  expect(executed()).toEqual([]);
});
