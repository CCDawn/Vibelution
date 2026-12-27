// @vitest-environment happy-dom
import React, { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { LauncherTaskCleanupPreview, LauncherTaskCleanupResult, LauncherTaskCleanupScope } from "../../../api/launcherAssistantTaskCleanup";
import type { AssistantTask } from "./assistantTeamRunTasks";
import { taskCleanupKey, useAssistantTaskCleanup } from "./assistantTaskCleanup";

const { previewLauncherTaskCleanup, executeLauncherTaskCleanup } = vi.hoisted(() => ({
  previewLauncherTaskCleanup: vi.fn(),
  executeLauncherTaskCleanup: vi.fn(),
}));
vi.mock("../../../api/launcherAssistantTaskCleanup", () => ({
  previewLauncherTaskCleanup,
  executeLauncherTaskCleanup,
}));

type CleanupApi = ReturnType<typeof useAssistantTaskCleanup>;
type CleanupOptions = Parameters<typeof useAssistantTaskCleanup>[0];
let api: CleanupApi | null = null;
let host: HTMLDivElement | null = null;
let root: Root | null = null;
let options: CleanupOptions;
let visibility: DocumentVisibilityState;

function Probe({ value }: { value: CleanupOptions }) {
  api = useAssistantTaskCleanup(value);
  return null;
}

function previewFor(scope: LauncherTaskCleanupScope, blocked = false): LauncherTaskCleanupPreview {
  return {
    schemaVersion: 1,
    fingerprint: "frontend-preview",
    estimatedBytes: scope.targets.length * 128,
    items: scope.targets.map(target => ({
      key: taskCleanupKey(target),
      title: "任务",
      status: blocked ? "blocked" : "ready",
      estimatedBytes: 128,
      resources: [{ kind: "task_files", count: 1, bytes: 128 }],
      retained: [{ kind: "shared_project_source", reason: "shared_project_source" }],
      ...(blocked ? { reason: "cleanup_task_active" } : {}),
    })),
  };
}

function resultFor(scope: LauncherTaskCleanupScope, status: "deleted" | "partial" | "blocked" = "deleted"): LauncherTaskCleanupResult {
  return {
    schemaVersion: 1,
    releasedBytes: status === "deleted" ? scope.targets.length * 128 : 0,
    items: scope.targets.map(target => ({
      key: taskCleanupKey(target),
      status,
      releasedBytes: status === "deleted" ? 128 : 0,
      retained: [],
      failures: [],
    })),
  };
}

function mount(overrides: Partial<CleanupOptions> = {}): CleanupApi {
  options = {
    agentId: "assistant-1", sessionId: "session-1", identity: "assistant-1",
    canAct: true, lang: "zh", onChanged: vi.fn(async () => {}), ...overrides,
  };
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  act(() => { root!.render(createElement(Probe, { value: options })); });
  if (!api) throw new Error("cleanup api not captured");
  return api;
}

async function rerender(overrides: Partial<CleanupOptions>) {
  options = { ...options, ...overrides };
  await act(async () => { root!.render(createElement(Probe, { value: options })); });
  return api!;
}

async function flushMicrotasks() {
  await act(async () => { await Promise.resolve(); await Promise.resolve(); });
}

function dispatchTask(state: string, index = 0): AssistantTask {
  return {
    kind: "dispatch", id: "d-" + index, dispatchId: "dispatch-" + index, projectId: "project-1",
    agentId: null, nativeTaskId: null, nativeStatus: null, title: "整理资料", resultSummary: "", errorCode: "",
    state, shouldPoll: false, sourceAvailable: true, receiptBound: false, conflictingObservations: false,
    pendingApprovalCount: 0, businessAcceptance: "not_evaluated",
  } as unknown as AssistantTask;
}

function teamTask(state: string, index = 0): AssistantTask {
  return {
    kind: "team_run", id: "t-" + index, projectId: "project-1", requestId: "request-" + index,
    originAction: "team_run", sourceRefs: [{ requestId: "request-" + index, originAction: "team_run" as const }],
    teamId: null, flowId: null, runId: null, nativeStatus: null, revision: null, observedAt: null,
    title: "团队运行", lastKnown: null, state, shouldPoll: false, sourceAvailable: true,
    receiptBound: false, conflictingObservations: false, businessAcceptance: "not_evaluated",
  } as unknown as AssistantTask;
}

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  visibility = "visible";
  vi.spyOn(document, "visibilityState", "get").mockImplementation(() => visibility);
  previewLauncherTaskCleanup.mockReset();
  executeLauncherTaskCleanup.mockReset();
  previewLauncherTaskCleanup.mockImplementation(async (scope: LauncherTaskCleanupScope) => previewFor(scope));
  executeLauncherTaskCleanup.mockImplementation(async (scope: LauncherTaskCleanupScope) => resultFor(scope));
  api = null;
});

afterEach(async () => {
  if (root) await act(async () => { root!.unmount(); });
  host?.remove();
  root = null;
  host = null;
  api = null;
  vi.restoreAllMocks();
});

describe("assistant task cleanup scope selection", () => {
  it("degrades an unknown-state task to a record-only preview for a single item", async () => {
    const hook = mount();
    await act(async () => { await hook.open([dispatchTask("unknown")]); });
    expect(previewLauncherTaskCleanup.mock.calls[0][0].targets).toEqual([
      { kind: "dispatch", projectId: "project-1", dispatchId: "dispatch-0", localOnly: true },
    ]);
    expect(executeLauncherTaskCleanup).not.toHaveBeenCalled();
    expect(api!.state?.phase).toBe("review");
  });

  it("applies the same record-only degradation in a bulk preview for unknown-state targets", async () => {
    const hook = mount();
    const collect = async () => ({ tasks: [dispatchTask("unknown"), teamTask("unknown")], sourceErrors: [] });
    await act(async () => { await hook.open(collect, true); });
    expect(previewLauncherTaskCleanup.mock.calls[0][0].targets).toEqual([
      { kind: "dispatch", projectId: "project-1", dispatchId: "dispatch-0", localOnly: true },
      { kind: "team_run", projectId: "project-1", requestId: "request-0", originAction: "team_run", localOnly: true },
    ]);
    expect(executeLauncherTaskCleanup).not.toHaveBeenCalled();
  });

  it("keeps the strict verified path for ended states in a bulk preview", async () => {
    const hook = mount();
    const collect = async () => ({ tasks: [dispatchTask("failed"), teamTask("stopped")], sourceErrors: [] });
    await act(async () => { await hook.open(collect, true); });
    expect(previewLauncherTaskCleanup.mock.calls[0][0].targets).toEqual([
      { kind: "dispatch", projectId: "project-1", dispatchId: "dispatch-0" },
      { kind: "team_run", projectId: "project-1", requestId: "request-0", originAction: "team_run" },
    ]);
    expect(executeLauncherTaskCleanup).not.toHaveBeenCalled();
  });
});

describe("assistant task cleanup preview confirmation", () => {
  it("previews without deleting, then confirms the exact previewed scope and fingerprint", async () => {
    const hook = mount();
    await act(async () => { await hook.open([dispatchTask("failed")]); });
    expect(previewLauncherTaskCleanup).toHaveBeenCalledTimes(1);
    expect(executeLauncherTaskCleanup).not.toHaveBeenCalled();
    expect(api!.state?.phase).toBe("review");
    expect(api!.state?.preview?.fingerprint).toBe("frontend-preview");
    expect(api!.busy).toBe(true);
    expect(options.onChanged).not.toHaveBeenCalled();

    await act(async () => { await api!.confirm(); });
    expect(executeLauncherTaskCleanup).toHaveBeenCalledTimes(1);
    expect(executeLauncherTaskCleanup.mock.calls[0][0]).toEqual(previewLauncherTaskCleanup.mock.calls[0][0]);
    expect(executeLauncherTaskCleanup.mock.calls[0][1]).toBe("frontend-preview");
    expect(api!.state?.phase).toBe("result");
    expect(api!.state?.result?.items[0].status).toBe("deleted");
    expect(options.onChanged).toHaveBeenCalledTimes(1);
  });

  it("closes a prepared review without executing anything", async () => {
    const hook = mount();
    await act(async () => { await hook.open([dispatchTask("failed")]); });
    await act(async () => { api!.close(); });
    expect(api!.state).toBeNull();
    expect(executeLauncherTaskCleanup).not.toHaveBeenCalled();
  });

  it("aborts a pending preview on close and ignores its late result", async () => {
    const hook = mount();
    let finish!: (value: LauncherTaskCleanupPreview) => void;
    let signal: AbortSignal | undefined;
    previewLauncherTaskCleanup.mockImplementationOnce((_scope: LauncherTaskCleanupScope, opts?: { signal?: AbortSignal }) =>
      new Promise(resolve => { signal = opts?.signal; finish = resolve; }));
    let attempt!: Promise<void>;
    await act(async () => { attempt = hook.open([dispatchTask("failed")]); });
    await flushMicrotasks();
    expect(previewLauncherTaskCleanup).toHaveBeenCalledTimes(1);
    expect(api!.state?.phase).toBe("collecting");
    await act(async () => { api!.close(); });
    expect(signal?.aborted).toBe(true);
    expect(api!.state).toBeNull();
    await act(async () => { finish(previewFor({ agentId: "assistant-1", directSessionId: "session-1", targets: [
      { kind: "dispatch", projectId: "project-1", dispatchId: "dispatch-0" },
    ] })); await attempt; });
    expect(api!.state).toBeNull();
    expect(executeLauncherTaskCleanup).not.toHaveBeenCalled();
  });

  it("refuses to confirm after the view is hidden", async () => {
    const hook = mount();
    await act(async () => { await hook.open([dispatchTask("failed")]); });
    visibility = "hidden";
    await act(async () => { await api!.confirm(); });
    expect(executeLauncherTaskCleanup).not.toHaveBeenCalled();
    expect(api!.state?.phase).toBe("review");
  });

  it("closes an existing review and refuses confirmation after identity changes", async () => {
    const hook = mount();
    await act(async () => { await hook.open([dispatchTask("failed")]); });
    await rerender({ agentId: "assistant-2", sessionId: "session-2", identity: "assistant-2" });
    expect(api!.state).toBeNull();
    await act(async () => { await api!.confirm(); });
    expect(executeLauncherTaskCleanup).not.toHaveBeenCalled();
  });

  it("aborts an in-flight execution on close and never exposes a late result", async () => {
    const hook = mount();
    await act(async () => { await hook.open([dispatchTask("failed")]); });
    let finish!: (value: LauncherTaskCleanupResult) => void;
    let signal: AbortSignal | undefined;
    executeLauncherTaskCleanup.mockImplementationOnce((_scope: LauncherTaskCleanupScope, _fingerprint: string, opts?: { signal?: AbortSignal }) =>
      new Promise(resolve => { signal = opts?.signal; finish = resolve; }));
    let attempt!: Promise<void>;
    await act(async () => { attempt = api!.confirm(); });
    expect(api!.state?.phase).toBe("executing");
    await act(async () => { api!.close(); });
    expect(signal?.aborted).toBe(true);
    expect(api!.state).toBeNull();
    await act(async () => { finish(resultFor({ agentId: "assistant-1", directSessionId: "session-1", targets: [
      { kind: "dispatch", projectId: "project-1", dispatchId: "dispatch-0" },
    ] })); await attempt; });
    expect(api!.state).toBeNull();
    expect(executeLauncherTaskCleanup).toHaveBeenCalledTimes(1);
  });

  it("re-previews only unfinished targets on retry and requires a fresh confirmation", async () => {
    const hook = mount();
    const tasks = [dispatchTask("failed", 0), dispatchTask("failed", 1)];
    const firstTargets = [
      { kind: "dispatch" as const, projectId: "project-1", dispatchId: "dispatch-0" },
      { kind: "dispatch" as const, projectId: "project-1", dispatchId: "dispatch-1" },
    ];
    executeLauncherTaskCleanup.mockResolvedValueOnce({
      schemaVersion: 1, releasedBytes: 128,
      items: [
        { key: taskCleanupKey(firstTargets[0]), status: "deleted", releasedBytes: 128, retained: [], failures: [] },
        { key: taskCleanupKey(firstTargets[1]), status: "partial", releasedBytes: 0, retained: [], failures: [{ code: "FILE_BUSY", message: "文件正在使用" }] },
      ],
    });
    await act(async () => { await hook.open(tasks, true); });
    await act(async () => { await api!.confirm(); });
    expect(api!.state?.result?.items[1].status).toBe("partial");

    await act(async () => { await api!.retry(); });
    expect(previewLauncherTaskCleanup).toHaveBeenCalledTimes(2);
    expect(previewLauncherTaskCleanup.mock.calls[1][0].targets).toEqual([firstTargets[1]]);
    expect(executeLauncherTaskCleanup).toHaveBeenCalledTimes(1);
    expect(api!.state?.phase).toBe("review");

    await act(async () => { await api!.confirm(); });
    expect(executeLauncherTaskCleanup).toHaveBeenCalledTimes(2);
    expect(executeLauncherTaskCleanup.mock.calls[1][0].targets).toEqual([firstTargets[1]]);
  });

  it("keeps a failed source retryable across a fully blocked batch and a successful final batch", async () => {
    const hook = mount();
    const tasks = Array.from({ length: 33 }, (_, index) => dispatchTask("failed", index));
    const source = vi.fn(async () => ({ tasks, sourceErrors: [{ source: "team_run" as const, message: "offline" }] }));
    previewLauncherTaskCleanup.mockImplementationOnce(async (scope: LauncherTaskCleanupScope) => previewFor(scope, true));

    await act(async () => { await hook.open(source, true); });
    expect(api!.state?.remainingCount).toBe(1);
    await act(async () => { await api!.retry(); });
    expect(source).toHaveBeenCalledTimes(1);
    expect(api!.state?.sourceErrors).toEqual([{ source: "team_run", message: "offline" }]);
    expect(api!.state?.scope.targets).toEqual([{ kind: "dispatch", projectId: "project-1", dispatchId: "dispatch-32" }]);
    expect(executeLauncherTaskCleanup).not.toHaveBeenCalled();
    await act(async () => { await api!.confirm(); });
    await act(async () => { await api!.retry(); });
    expect(source).toHaveBeenCalledTimes(2);
    expect(api!.state?.scope.targets).toHaveLength(32);
    expect(api!.state?.remainingCount).toBe(0);
    expect(executeLauncherTaskCleanup).toHaveBeenCalledTimes(1);
  });

  it("recollects a failed source on retry without repeating already deleted targets", async () => {
    const hook = mount();
    let reads = 0;
    const source = async () => {
      reads += 1;
      return reads === 1
        ? { tasks: [dispatchTask("failed", 0)], sourceErrors: [{ source: "team_run" as const, message: "offline" }] }
        : { tasks: [dispatchTask("failed", 0), dispatchTask("failed", 1)], sourceErrors: [] };
    };
    await act(async () => { await hook.open(source, true); });
    await act(async () => { await api!.confirm(); });
    expect(executeLauncherTaskCleanup).toHaveBeenCalledTimes(1);

    await act(async () => { await api!.retry(); });
    expect(previewLauncherTaskCleanup).toHaveBeenCalledTimes(2);
    expect(previewLauncherTaskCleanup.mock.calls[1][0].targets).toEqual([
      { kind: "dispatch", projectId: "project-1", dispatchId: "dispatch-1" },
    ]);
    expect(executeLauncherTaskCleanup).toHaveBeenCalledTimes(1);
    expect(api!.state?.phase).toBe("review");

    await act(async () => { await api!.confirm(); });
    expect(executeLauncherTaskCleanup).toHaveBeenCalledTimes(2);
    expect(executeLauncherTaskCleanup.mock.calls[1][0].targets).toEqual([
      { kind: "dispatch", projectId: "project-1", dispatchId: "dispatch-1" },
    ]);
  });

  it("surfaces an over-limit preview failure without executing", async () => {
    const hook = mount();
    previewLauncherTaskCleanup.mockRejectedValueOnce(new Error("当前清理范围超过 512 条关联，请减少范围或逐项删除。"));
    await act(async () => { await hook.open([dispatchTask("failed")]); });
    expect(api!.state?.phase).toBe("result");
    expect(api!.state?.error).toContain("超过 512");
    expect(executeLauncherTaskCleanup).not.toHaveBeenCalled();
  });
});
