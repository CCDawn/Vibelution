// @vitest-environment happy-dom
import React, { act } from "react";
import { QueryClient, QueryClientProvider, type InfiniteData } from "@tanstack/react-query";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { LauncherAssistantDispatch, LauncherAssistantStatus, LauncherAssistantTeamRun, LauncherAssistantTeamRunsPage } from "../../../api/launcherAssistant";
import { LauncherNotificationProvider, useLauncherNotices, type LauncherNotice } from "../../../app/LauncherNotifications";
import { LauncherNotificationTopbar } from "../../../app/LauncherNotificationTopbar";
import { LauncherAssistantTaskCards } from "./LauncherAssistantTaskCards";
import { postBrowserTelemetry } from "../../../app/browserTelemetry";
vi.mock("../../../app/browserTelemetry", async importOriginal => {
const actual = await importOriginal<typeof import("../../../app/browserTelemetry")>();
return { ...actual, postBrowserTelemetry: vi.fn() };
});
import { LauncherAssistantTaskSidebar } from "./LauncherAssistantTaskSidebar";
import { LauncherTaskModelControls } from "./__fixtures__/LauncherTaskModelControls";
import { useLauncherTasks, type LauncherTaskModel } from "./LauncherTaskContext";
import type { AssistantTeamRunObservationPage } from "./assistantTeamRunTasks";

const STATUS: LauncherAssistantStatus = { teamRunsVersion: 1,
  assistant: { agentId: "assistant-1", directSessionId: "session-1", displayName: "助理" } };
const TEAM_KEY = ["launcher-assistant", "team-task-cards", "assistant-1", "session-1"];
function team(overrides: Partial<LauncherAssistantTeamRun> = {}): LauncherAssistantTeamRun {
  return { projectId: "project-1", requestId: "request-1", originAction: "team_run", teamId: "team-1", flowId: "flow-1",
    runId: "run-1", status: "completed", revision: "r1", title: "已完成团队任务", readState: "ready",
    observedAt: "2026-11-05T03:00:00Z", businessAcceptance: "not_evaluated", ...overrides };
}
function page(teamRuns: LauncherAssistantTeamRun[] = []): LauncherAssistantTeamRunsPage {
  return { schemaVersion: 1, assistant: { agentId: "assistant-1", directSessionId: "session-1" }, teamRuns,
    offset: 0, total: teamRuns.length, nextCursor: null,
    state: teamRuns.some(row => row.readState === "unknown") ? "partial" : "ready",
    coverage: { kind: "local_associations", historyComplete: false, legacyUnrecoverable: 0, invalidRecords: 0 } };
}
function terminalDispatches(): LauncherAssistantDispatch[] {
  return ["succeeded", "succeeded", "timed_out", "failed"].map((status, index) => ({
    dispatchId: `dispatch-${index}`, projectId: "project-1", agentId: "worker-1", nativeTaskId: `native-${index}`,
    title: `现场任务 ${index + 1}`, receipt: { taskId: `native-${index}`, status, shouldPoll: false },
  }));
}

let root: Root, host: HTMLDivElement, client: QueryClient;
let invoke: ReturnType<typeof vi.fn>, teamReply: (cursor?: string) => Promise<LauncherAssistantTeamRunsPage>;
let currentPage: LauncherAssistantTeamRunsPage, rows: LauncherAssistantDispatch[];
let currentStatus: LauncherAssistantStatus;
let visibility: DocumentVisibilityState;
let notices: LauncherNotice[], model: LauncherTaskModel | null;
function Observe() { notices = useLauncherNotices(); model = useLauncherTasks(); return null; }
async function settle() {
  for (let index = 0; index < 5; index += 1) await act(async () => { await vi.advanceTimersByTimeAsync(1); });
}
async function render(showTopbar = false, includeTestControls = true) {
  await act(async () => root.render(<QueryClientProvider client={client}><LauncherNotificationProvider>
    <LauncherAssistantTaskCards>{includeTestControls && <LauncherTaskModelControls/>}<LauncherAssistantTaskSidebar/><Observe/></LauncherAssistantTaskCards>
    {showTopbar ? <LauncherNotificationTopbar lang="zh"/> : null}
  </LauncherNotificationProvider></QueryClientProvider>));
  await settle();
}
async function refresh() {
  await act(async () => host.querySelector<HTMLButtonElement>("[data-task-model-refresh]")!.click());
  await settle();
}
function operations() { return invoke.mock.calls.map(([request]) => request.operation as string); }
function teamReads() { return operations().filter(operation => operation === "teamRuns").length; }
function cachedPage() { return client.getQueryData<InfiniteData<AssistantTeamRunObservationPage>>(TEAM_KEY)!.pages[0]; }
function expectReadOnly() {
  expect(operations().every(operation => ["status", "dispatches", "teamRuns"].includes(operation))).toBe(true);
}
function expectConflictWarning() {
  expect(notices).toHaveLength(1);
  expect(notices[0]).toMatchObject({ kind: "task-progress", features: ["tasks"], title: "部分任务进度待核对" });
  expect(model!.partial).toBe(true);
  const tasks = model!.tasks.filter(task => task.kind === "team_run");
  expect(tasks).toHaveLength(1);
  expect(tasks[0]).toMatchObject({ state: "unknown", conflictingObservations: true, receiptBound: false });
  expect(tasks[0].sourceRefs).toHaveLength(2);
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  visibility = "visible";
  vi.spyOn(document, "visibilityState", "get").mockImplementation(() => visibility);
  rows = terminalDispatches(); currentPage = page(); notices = []; model = null;
  currentStatus = structuredClone(STATUS);
  teamReply = async () => currentPage;
  invoke = vi.fn(async (request: { operation: string; cursor?: string }) => {
    if (request.operation === "status") return currentStatus;
    if (request.operation === "dispatches") return { dispatches: rows };
    if (request.operation === "teamRuns") return teamReply(request.cursor);
    throw new Error(`Unexpected mutation: ${request.operation}`);
  });
  vi.stubGlobal("vibelutionLauncherAssistant", { invoke });
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove(); client.clear(); vi.restoreAllMocks(); vi.unstubAllGlobals(); vi.useRealTimers();
});

describe("task progress recovery", () => {
  it("does not offer an empty task list or a retry for a missing assistant runtime", async () => {
    invoke.mockRejectedValue(new Error("ASSISTANT_PLATFORM_UNSUPPORTED"));
    await render(true, false);
    expect(model).toBeNull();
    expect(notices).toHaveLength(0);
    expect(host.querySelector("[data-assistant-task-cards]")).toBeNull();
    expectReadOnly();
  });

it("records one bounded telemetry event per failed feed read", async () => {
invoke.mockImplementation(async (request: { operation: string }) => {
if (request.operation === "status") return currentStatus;
if (request.operation === "dispatches") throw new Error("bridge unavailable");
if (request.operation === "teamRuns") return currentPage;
throw new Error(`Unexpected mutation: ${request.operation}`);
});
await render();
const dispatchFailures = vi.mocked(postBrowserTelemetry).mock.calls
.filter(([payload]) => payload.fields?.operation === "dispatches");
expect(dispatchFailures).toHaveLength(1);
const [payload] = dispatchFailures[0];
expect(payload.eventCode).toBe("assistant_read.failed");
expect(payload.level).toBe("warning");
expect(payload.fields?.hasData).toBe(false);
expect(String(payload.fields?.error)).toContain("bridge unavailable");
// Re-rendering with the same failure count must not duplicate the event.
await settle();
expect(vi.mocked(postBrowserTelemetry).mock.calls
.filter(([event]) => event.fields?.operation === "dispatches")).toHaveLength(1);
});

  it.each([
    { source: "dispatches", cached: false }, { source: "teamRuns", cached: false },
    { source: "dispatches", cached: true }, { source: "teamRuns", cached: true },
  ] as const)("cancels a healthy late $source read on hide without a false warning (cached=$cached)", async ({ source, cached }) => {
    let resolveRead!: () => void;
    const pending = new Promise<void>(resolve => { resolveRead = resolve; });
    let pause = !cached;
    invoke.mockImplementation(async (request: { operation: string }) => {
      if (request.operation === "status") return currentStatus;
      if (request.operation === source && pause) { pause = false; await pending; }
      if (request.operation === "dispatches") return { dispatches: rows };
      if (request.operation === "teamRuns") return currentPage;
      throw new Error(`Unexpected mutation: ${request.operation}`);
    });
    await render();
    if (cached) {
      pause = true;
      await act(async () => { void model!.refresh(); });
      await settle();
    }
    expect(operations()).toContain(source);
    visibility = "hidden";
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    await act(async () => { resolveRead(); });
    await settle();
    expect(notices).toEqual([]);
    visibility = "visible";
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    await settle();
    expect(notices).toEqual([]);
    expect(model!.tasks).toHaveLength(4);
    expectReadOnly();
  });

  it("takes a fresh receipt after reopening before the cancelled native read drains", async () => {
    const obsolete = rows;
    let resolveRead!: () => void;
    const pending = new Promise<void>(resolve => { resolveRead = resolve; });
    let first = true;
    invoke.mockImplementation(async (request: { operation: string }) => {
      if (request.operation === "status") return currentStatus;
      if (request.operation === "dispatches") {
        if (first) { first = false; await pending; return { dispatches: obsolete }; }
        return { dispatches: rows };
      }
      if (request.operation === "teamRuns") return currentPage;
      throw new Error(`Unexpected mutation: ${request.operation}`);
    });
    await render();
    visibility = "hidden";
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    rows = rows.map(row => ({ ...row, dispatchId: `fresh-${row.dispatchId}` }));
    visibility = "visible";
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    await settle();
    expect(notices).toEqual([]);
    expect(operations().filter(operation => operation === "dispatches")).toHaveLength(1);
    await act(async () => { resolveRead(); });
    await settle();
    expect(notices).toEqual([]);
    expect(model!.tasks).toHaveLength(rows.length);
    expect(model!.tasks).toEqual(expect.arrayContaining(rows.map(row =>
      expect.objectContaining({ kind: "dispatch", dispatchId: row.dispatchId }))));
    expectReadOnly();
  });

  it("keeps a genuine read failure when hiding cancels its in-flight recovery", async () => {
    let resolveRead!: () => void;
    const pending = new Promise<void>(resolve => { resolveRead = resolve; });
    let failed = true, hold = true;
    invoke.mockImplementation(async (request: { operation: string }) => {
      if (request.operation === "status") return currentStatus;
      if (request.operation === "dispatches") {
        if (failed) throw new Error("Task source unavailable");
        if (hold) { hold = false; await pending; }
        return { dispatches: rows };
      }
      if (request.operation === "teamRuns") return currentPage;
      throw new Error(`Unexpected mutation: ${request.operation}`);
    });
    await render();
    expect(notices).toHaveLength(1);
    failed = false;
    await act(async () => { void model!.refresh(); });
    await settle();
    visibility = "hidden";
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    await act(async () => { resolveRead(); });
    await settle();
    expect(notices).toHaveLength(1);
    visibility = "visible";
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    await settle();
    expect(notices).toEqual([]);
    expect(model!.tasks).toHaveLength(4);
    expectReadOnly();
  });

  it.each(["dispatches", "teamRuns"] as const)("gives a new identity its own %s probes and clears the warning on recovery", async source => {
    let failed = true;
    invoke.mockImplementation(async (request: { operation: string; cursor?: string }) => {
      if (request.operation === source && failed) throw new Error("Task read temporarily unavailable");
      if (request.operation === "status") return currentStatus;
      if (request.operation === "dispatches") return { dispatches: rows };
      if (request.operation === "teamRuns") return currentPage;
      throw new Error(`Unexpected mutation: ${request.operation}`);
    });
    const reads = () => operations().filter(operation => operation === source).length;
    await render();
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); }); await settle();
    expect(reads()).toBe(6);
    expect(notices).toHaveLength(1);

    currentStatus = { ...currentStatus, assistant: { ...currentStatus.assistant, agentId: "assistant-2", directSessionId: "session-2" } };
    currentPage = { ...currentPage, assistant: { agentId: "assistant-2", directSessionId: "session-2" } };
    await act(async () => { await client.refetchQueries({ queryKey: ["launcher-assistant", "status"], exact: true }); });
    await settle();
    expect(reads()).toBe(7);
    expect(notices).toHaveLength(1);

    failed = false;
    await act(async () => { await vi.advanceTimersByTimeAsync(3_000); }); await settle();
    expect(reads()).toBe(8);
    expect(notices).toEqual([]);
    expect(model!.unavailable).toBe(false);
    expect(model!.teamUnavailable).toBe(false);
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); }); await settle();
    expect(reads()).toBe(8);
    expectReadOnly();
  });

  it("keeps a legacy-only coverage gap quiet without hiding terminal dispatches or starting probes", async () => {
    currentPage.state = "partial";
    currentPage.coverage.legacyUnrecoverable = 2;
    const original = structuredClone(currentPage);
    await render();
    expect(notices).toEqual([]);
    expect(model).toMatchObject({ partial: false, historyIncomplete: true, legacyUnrecoverable: 2 });
    expect(cachedPage()).toEqual(original);
    expect(currentPage).toEqual(original);
    expect(host.querySelector('[data-task-group="ended"]')).toBeTruthy();
    expect(host.textContent).toContain("已结束 4");
    expect(host.querySelectorAll('article[data-task-state="awaiting_verification"]')).toHaveLength(2);
    expect(host.querySelectorAll('article[data-task-state="failed"]')).toHaveLength(2);
    expect(model!.tasks.map(task => task.nativeStatus)).toEqual(["succeeded", "succeeded", "timed_out", "failed"]);

    invoke.mockClear();
    await refresh();
    expect(operations().sort()).toEqual(["dispatches", "status", "teamRuns"]);
    expectReadOnly();
    expect(notices).toEqual([]);
    expect(cachedPage()).toEqual(original);
    expect(host.querySelectorAll("article")).toHaveLength(4);
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); }); await settle();
    expect(teamReads()).toBe(1);
  });

  it("does not warn when a legacy gap accompanies a ready team observation", async () => {
    currentPage = page([team()]);
    currentPage.state = "partial";
    currentPage.coverage.legacyUnrecoverable = 2;
    await render();
    expect(notices).toEqual([]);
    expect(model!.partial).toBe(false);
    expect(cachedPage()).toEqual(currentPage);
    expect(host.querySelector('article[data-task-kind="team_run"]')?.getAttribute("data-task-state")).toBe("awaiting_verification");
    expect(host.textContent).toContain("已结束 5");
  });

  it("labels a successful partial snapshot in the actual topbar and preserves its original task rows", async () => {
    const originalRequests = ["request-1", "request-2", "request-3", "request-4"];
    currentPage = page(originalRequests.map(requestId => team({ requestId, readState: "unknown",
      status: null, observedAt: null, teamId: null, flowId: null, runId: null, revision: null })));
    currentPage.coverage.legacyUnrecoverable = 2;
    await render(true);

    expect(client.getQueryState(TEAM_KEY)?.status).toBe("success");
    const trigger = host.querySelector<HTMLButtonElement>('button[aria-label*="查看详情"]')!;
    expect(trigger.textContent?.trim()).toBe("部分任务进度待核对");
    expect(trigger.getAttribute("aria-label")).toContain("1 项提醒");
    expect(notices[0].description).toContain("部分旧任务缺少关联记录");
    expect(model!.tasks.filter(task => task.kind === "team_run").map(task => task.requestId).sort()).toEqual(originalRequests);
    expect(model!.tasks.filter(task => task.state === "unknown")).toHaveLength(4);
    expect(model!.tasks.filter(task => task.kind === "dispatch")).toHaveLength(4);
    expectReadOnly();
  });

  it("keeps same-page ready aliases with conflicting statuses visible until a consistent manual refresh", async () => {
    currentPage = page([team(), team({ requestId: "request-2", originAction: "flow_start", status: "failed", revision: "r2" })]);
    await render();
    expect(cachedPage()).toEqual(currentPage);
    expect(cachedPage().teamRuns.every(row => row.readState === "ready")).toBe(true);
    expectConflictWarning();
    await act(async () => { await notices[0].actions![0].run(); }); await settle();
    expectConflictWarning();
    expectReadOnly();

    currentPage = page([team(), team({ requestId: "request-2", originAction: "flow_start" })]);
    invoke.mockClear();
    await refresh();
    expect(operations().sort()).toEqual(["dispatches", "status", "teamRuns"]);
    expectReadOnly();
    expect(notices).toEqual([]);
    expect(model!.partial).toBe(false);
    expect(model!.tasks.filter(task => task.kind === "team_run")).toHaveLength(1);
    expect(model!.tasks.find(task => task.kind === "team_run")).toMatchObject({
      state: "awaiting_verification", conflictingObservations: false, receiptBound: true,
      sourceRefs: [{ requestId: "request-1", originAction: "team_run" }, { requestId: "request-2", originAction: "flow_start" }],
    });
    expect(cachedPage()).toEqual(currentPage);
  });

  it("detects conflicting revisions across native cursor pages and clears them only after consistent refresh", async () => {
    const nextCursor = btoa(JSON.stringify({ snapshot: "a".repeat(64), offset: 1 }))
      .replace(/=+$/, "").replace(/\+/g, "-").replace(/\//g, "_");
    const firstPage = { ...page([team()]), total: 2, nextCursor };
    let secondPage = { ...page([team({ requestId: "request-2", originAction: "flow_start", revision: "r2" })]), offset: 1, total: 2 };
    teamReply = async cursor => {
      if (cursor === undefined) return firstPage;
      if (cursor !== nextCursor) throw new Error("Unexpected team cursor");
      return secondPage;
    };
    await render();
    expect(notices).toEqual([]);
    expect(model!.hasNextPage).toBe(true);
    const more = [...host.querySelectorAll<HTMLButtonElement>("button")].find(button => button.textContent === "显示更多");
    expect(more).toBeTruthy();
    await act(async () => more!.click()); await settle();
    expect(invoke).toHaveBeenCalledWith({ operation: "teamRuns", cursor: nextCursor });
    expect(client.getQueryState(TEAM_KEY)?.status).toBe("success");
    expect(client.getQueryData<InfiniteData<AssistantTeamRunObservationPage>>(TEAM_KEY)?.pages).toEqual([firstPage, secondPage]);
    expectConflictWarning();
    await refresh();
    expectConflictWarning();
    expectReadOnly();

    secondPage = { ...page([team({ requestId: "request-2", originAction: "flow_start" })]), offset: 1, total: 2 };
    invoke.mockClear();
    await refresh();
    expect(operations().sort()).toEqual(["dispatches", "status", "teamRuns", "teamRuns"]);
    expectReadOnly();
    expect(notices).toEqual([]);
    expect(model!.partial).toBe(false);
    expect(model!.tasks.filter(task => task.kind === "team_run")).toHaveLength(1);
    expect(model!.tasks.find(task => task.kind === "team_run")).toMatchObject({
      state: "awaiting_verification", conflictingObservations: false, receiptBound: true,
    });
    expect(client.getQueryData<InfiniteData<AssistantTeamRunObservationPage>>(TEAM_KEY)?.pages).toEqual([firstPage, secondPage]);
  });

  it("keeps invalid records visible for a read-only manual refresh", async () => {
    currentPage = page();
    currentPage.state = "partial";
    currentPage.coverage.invalidRecords = 1;
    await render();
    expect(notices).toHaveLength(1);
    expect(notices[0]).toMatchObject({ kind: "task-progress", features: ["tasks"], title: "部分任务进度待核对" });
    expect(model!.partial).toBe(true);
    expect(cachedPage()).toEqual(currentPage);
    await act(async () => { await vi.advanceTimersByTimeAsync(9_000); }); await settle();
    expect(teamReads()).toBe(1);
    await refresh();
    expect(teamReads()).toBe(2);
    expect(notices).toHaveLength(1);
    expect(model!.partial).toBe(true);

    currentPage = page([team()]);
    await refresh();
    expect(teamReads()).toBe(3);
    expect(notices).toEqual([]);
    expect(model!.partial).toBe(false);
    expect(cachedPage()).toEqual(currentPage);
    expect(model!.tasks.find(task => task.kind === "team_run")).toMatchObject({ state: "awaiting_verification", receiptBound: true });
    expectReadOnly();
  });

  it("automatically rereads unknown rows and recovers within the original backoff window", async () => {
    currentPage = page([team()]);
    await render();
    const originalId = model!.tasks.find(task => task.kind === "team_run")!.id;
    currentPage = page([team({ readState: "unknown", status: null, observedAt: null,
      teamId: null, flowId: null, runId: null, revision: null })]);
    await refresh();
    expect(notices[0]).toMatchObject({ kind: "task-progress", title: "部分任务进度待核对" });
    expect(model!.tasks).toContainEqual(expect.objectContaining({ id: originalId, state: "unknown",
      lastKnown: expect.objectContaining({ runId: "run-1" }) }));
    await act(async () => { await vi.advanceTimersByTimeAsync(3_000); }); await settle();
    expect(teamReads()).toBe(3);
    expect(notices).toHaveLength(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(3_000); }); await settle();
    expect(teamReads()).toBe(3);
    currentPage = page([team()]);
    await act(async () => { await vi.advanceTimersByTimeAsync(3_000); }); await settle();
    expect(teamReads()).toBe(4);
    expect(notices).toEqual([]);
    expect(model!.tasks).toContainEqual(expect.objectContaining({ id: originalId, state: "awaiting_verification" }));
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); }); await settle();
    expect(teamReads()).toBe(4);
    expectReadOnly();
  });

  it("stops unknown-row probes after five unsuccessful rereads", async () => {
    currentPage = page([team({ readState: "unknown", status: null, observedAt: null })]);
    await render();
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); }); await settle();
    expect(teamReads()).toBe(6);
    expect(notices[0]).toMatchObject({ kind: "task-progress" });
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); }); await settle();
    expect(teamReads()).toBe(6);
    expectReadOnly();
  });

  it("rechecks the native registry on suspension and clears only after team progress recovers", async () => {
    const refreshLauncherState = vi.fn(async () => ({}));
    vi.stubGlobal("vibelutionLauncher", { launcherInvoke: vi.fn(), refreshLauncherState });
    teamReply = async () => { throw new Error("Error invoking remote method: ASSISTANT_PROJECTS_SUSPENDED"); };
    await render(true);
    expect(notices[0]).toMatchObject({ kind: "project-connection", title: "项目连接异常" });
    expect(notices[0].actions![0].label).toBe("重新连接");
    await act(async () => { await notices[0].actions![0].run(); }); await settle();
    expect(refreshLauncherState).toHaveBeenCalledOnce();
    expect(notices[0].kind).toBe("project-connection");
    teamReply = async () => currentPage;
    await act(async () => { await notices[0].actions![0].run(); }); await settle();
    expect(notices).toEqual([]);
    expectReadOnly();
  });

  it.each(["transport", "contract"])("withdraws a real %s warning on the first successful probe", async failure => {
    teamReply = async () => {
      if (failure === "transport") throw new Error("team transport unavailable");
      return { ...currentPage, total: -1 };
    };
    await render(true);
    expect(teamReads()).toBe(1);
    expect(notices).toHaveLength(1);
    expect(notices[0]).toMatchObject({ kind: "task-progress" });
    expect(host.querySelector('button[aria-label*="查看详情"]')?.textContent?.trim()).toBe("团队任务进度未更新");
    expect(model!.teamUnavailable).toBe(true);
    teamReply = async () => currentPage;
    await act(async () => { await vi.advanceTimersByTimeAsync(3_000); }); await settle();
    expect(teamReads()).toBe(2);
    expect(notices).toEqual([]);
    expect(model!.teamUnavailable).toBe(false);
    expect(cachedPage()).toEqual(currentPage);
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); }); await settle();
    expect(teamReads()).toBe(2);
    expectReadOnly();
  });

  it("stops failed transport probes after the existing five-attempt budget", async () => {
    teamReply = async () => { throw new Error("team transport unavailable"); };
    await render();
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); }); await settle();
    expect(teamReads()).toBe(6);
    expect(notices).toHaveLength(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); }); await settle();
    expect(teamReads()).toBe(6);
    expect(notices).toHaveLength(1);
    expectReadOnly();
  });

  it("keeps a degraded receipt row polling at the low-speed keepalive and refreshes it on reopen", async () => {
    rows = [{ dispatchId: "dispatch-degraded", projectId: "project-1", agentId: "worker-1", nativeTaskId: "native-9",
      receipt: { taskId: "native-9", status: "running", shouldPoll: true },
      lastError: { code: "BACKEND_UNAVAILABLE", message: "暂不可用" } }];
    const dispatchReads = () => operations().filter(operation => operation === "dispatches").length;
    await render();
    expect(dispatchReads()).toBe(1);
    expect(notices).toEqual([]);
    expect(model!.tasks[0]).toMatchObject({ state: "unknown", shouldPoll: false, sourceAvailable: false });
    // No fast cadence for a degraded row: it is not a healthy polling task.
    await act(async () => { await vi.advanceTimersByTimeAsync(3_000); }); await settle();
    expect(dispatchReads()).toBe(1);
    // The keepalive still polls past the single observation failure...
    await act(async () => { await vi.advanceTimersByTimeAsync(12_100); }); await settle();
    expect(dispatchReads()).toBe(2);
    await act(async () => { await vi.advanceTimersByTimeAsync(15_100); }); await settle();
    expect(dispatchReads()).toBe(3);
    // ...and one hide/show cycle refreshes the degraded feed immediately.
    invoke.mockClear();
    visibility = "hidden";
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    visibility = "visible";
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    await settle();
    expect(dispatchReads()).toBe(1);
    // Once the receipt stops asking for polling, the feed goes quiet again.
    rows = rows.map(row => ({ ...row, receipt: { taskId: "native-9", status: "succeeded", shouldPoll: false } }));
    invoke.mockClear();
    // The next keepalive tick observes the settled receipt before it can stop.
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); }); await settle();
    expect(dispatchReads()).toBe(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); }); await settle();
    expect(dispatchReads()).toBe(1);
    expectReadOnly();
  });
});

it("announces a new completion once, without treating old receipts as changes", async () => {
  rows[0].receipt = {taskId:"native-0", status:"running", shouldPoll:true};
  await render();
  expect(notices).toEqual([]);
  rows = terminalDispatches();
  await refresh();
  expect(notices).toHaveLength(1);
  expect(notices[0].description).toContain("1 项待验收");
  await refresh();
  expect(notices).toHaveLength(1);
  await act(async()=>{notices[0].actions![0].run();});
  expect(document.querySelector("[data-project-task-center]")).toBeTruthy();
  expectReadOnly();
});
