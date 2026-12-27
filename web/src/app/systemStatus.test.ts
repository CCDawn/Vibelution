import { describe, expect, it } from "vitest";

import {
  applyRuntimeSummaryOutage,
  backendSystemTone,
  codeFreshnessCardOverride,
  codeFreshnessStale,
  deriveActiveWorkIndicator,
  deriveBackendSystemState,
  deriveFrontendSystemState,
  deriveRuntimeControllerState,
  deriveStartupDisconnectedState,
  deriveStartupLoadingState,
  deriveStartupProgressState,
  frontendSystemTone,
  lifecycleStateLabel,
  lifecycleStateTone,
  pickPrimarySystemStatusCard,
  runtimeControllerTone,
  shouldRenderStartupOverlay,
} from "./systemStatus";

const runtimeWorkbenchBase = {
  backendAlive: true,
  backendHealthy: true,
  backendObserved: true,
  backendPort: 8000,
  backendPortListening: true,
  backendPortOwnerPid: 222,
  backendPortOwnerTrusted: true,
  backendPortConflict: false,
  backendMissing: false,
  browserWindowAlive: true,
  frontendOrphaned: false,
  lifecycleConsistency: "consistent",
};

function runtimeWithActiveWork(active: {
  chat_turn?: Record<string, unknown> | null;
  chat_room_round?: Record<string, unknown> | null;
  self_evolution_run?: Record<string, unknown> | null;
  self_evolution_autonomous_loop?: Record<string, unknown> | null;
  supervised_evolution_run?: Record<string, unknown> | null;
  supervised_worktree_evolution_run?: Record<string, unknown> | null;
  source_collection_run?: Record<string, unknown> | null;
  formal_review?: Record<string, unknown> | null;
}, extras: Record<string, unknown> = {}) {
  const { activeItems, ...runtimeExtras } = extras;
  return {
    workRuns: {
      active: {
        chat_turn: null,
        self_evolution_run: null,
        self_evolution_autonomous_loop: null,
        supervised_evolution_run: null,
        source_collection_run: null,
        formal_review: null,
        ...active,
      },
      ...(activeItems && typeof activeItems === "object" ? { activeItems } : {}),
    },
    taskSummary: "",
    sessionTitle: "",
    currentPhase: "",
    ...runtimeExtras,
  };
}

describe("systemStatus", () => {
  it("keeps a mounted workbench interactive when only the desktop window is missing", () => {
    const partial = {
      active: true,
      title: "工作台窗口未打开",
      detail: "后端仍在运行，但工作台窗口缺失。",
      stage: "部分运行",
      tone: "caution" as const,
    };

    expect(shouldRenderStartupOverlay(partial, false)).toBe(false);
    expect(shouldRenderStartupOverlay(partial, true)).toBe(false);
    expect(shouldRenderStartupOverlay({ ...partial, tone: "running" }, false)).toBe(true);
    expect(shouldRenderStartupOverlay({ ...partial, tone: "running" }, true)).toBe(true);
    expect(shouldRenderStartupOverlay({ ...partial, tone: "failed" }, false)).toBe(false);
    expect(shouldRenderStartupOverlay({ ...partial, tone: "failed" }, true)).toBe(false);
    expect(shouldRenderStartupOverlay({ ...partial, active: false }, false)).toBe(false);
  });

  it("derives frontend state from browser visibility and connectivity", () => {
    expect(deriveFrontendSystemState({ online: true, visible: true })).toBe("connected");
    expect(deriveFrontendSystemState({ online: true, visible: false })).toBe("background");
    expect(deriveFrontendSystemState({ online: false, visible: true })).toBe("offline");
  });

  it("derives backend state from the health query snapshot", () => {
    expect(
      deriveBackendSystemState({
        isPending: true,
        hasData: false,
        isError: false,
        health: null,
      }),
    ).toBe("checking");

    expect(
      deriveBackendSystemState({
        isPending: false,
        hasData: true,
        isError: false,
        health: { status: "ok" },
      }),
    ).toBe("healthy");

    expect(
      deriveBackendSystemState({
        isPending: false,
        hasData: false,
        isError: true,
        health: null,
      }),
    ).toBe("offline");

    expect(
      deriveBackendSystemState({
        isPending: false,
        hasData: true,
        isError: false,
        health: { status: "degraded" },
      }),
    ).toBe("unhealthy");
  });

  it("derives runtime controller state from runtime manager and workbench snapshots", () => {
    expect(
      deriveRuntimeControllerState({
        runtimeManager: {
          running: true,
          runtimeState: "running",
          managerPid: 1001,
          stateVersion: 3,
        },
        workbench: {
          ...runtimeWorkbenchBase,
          desiredState: "open",
          observedState: "open",
          phase: "steady",
          backendPid: 222,
          browserWindowPid: 333,
          browserManaged: true,
          url: "http://127.0.0.1:8000",
          lastReason: "",
          statusLine: "Workbench is open.",
          failureMessage: "",
        },
      }),
    ).toBe("managed");

    expect(
      deriveRuntimeControllerState({
        runtimeManager: {
          running: true,
          runtimeState: "running",
          managerPid: 1001,
          stateVersion: 3,
        },
        workbench: {
          ...runtimeWorkbenchBase,
          browserWindowAlive: false,
          desiredState: "open",
          observedState: "partial",
          phase: "steady",
          backendPid: 222,
          browserWindowPid: 333,
          browserManaged: true,
          lifecycleConsistency: "browser_missing",
          url: "http://127.0.0.1:8000",
          lastReason: "",
          statusLine: "Workbench window is closed; backend is still running.",
          failureMessage: "",
        },
      }),
    ).toBe("failed");

    expect(
      deriveRuntimeControllerState({
        runtimeManager: {
          running: true,
          runtimeState: "running",
          managerPid: 1001,
          stateVersion: 3,
        },
        workbench: {
          ...runtimeWorkbenchBase,
          desiredState: "closed",
          observedState: "open",
          phase: "closing",
          backendPid: 222,
          browserWindowPid: 333,
          browserManaged: true,
          url: "http://127.0.0.1:8000",
          lastReason: "",
          statusLine: "Closing workbench.",
          failureMessage: "",
        },
      }),
    ).toBe("closing");

    expect(
      deriveRuntimeControllerState({
        runtimeManager: {
          running: true,
          runtimeState: "running",
          managerPid: 1001,
          stateVersion: 4,
        },
        workbench: {
          ...runtimeWorkbenchBase,
          backendAlive: false,
          backendHealthy: false,
          backendObserved: false,
          backendPortListening: false,
          backendPortOwnerPid: 0,
          backendPortOwnerTrusted: false,
          browserWindowAlive: false,
          desiredState: "closed",
          observedState: "closed",
          phase: "steady",
          backendPid: 0,
          browserWindowPid: 0,
          browserManaged: false,
          url: "http://127.0.0.1:8000",
          lastReason: "launcher_stop",
          statusLine: "Workbench is closed.",
          failureMessage: "",
        },
      }),
    ).toBe("unmanaged");

    expect(
      deriveRuntimeControllerState({
        runtimeManager: {
          running: true,
          runtimeState: "running",
          managerPid: 1001,
          stateVersion: 3,
        },
        workbench: {
          ...runtimeWorkbenchBase,
          desiredState: "open",
          observedState: "open",
          phase: "failed",
          backendPid: 222,
          browserWindowPid: 333,
          browserManaged: true,
          url: "http://127.0.0.1:8000",
          lastReason: "",
          statusLine: "Failed.",
          failureMessage: "boom",
        },
      }),
    ).toBe("failed");

    expect(
      deriveRuntimeControllerState({
        runtimeManager: {
          running: true,
          runtimeState: "running",
          managerPid: 1001,
          stateVersion: 3,
        },
        workbench: {
          ...runtimeWorkbenchBase,
          backendAlive: false,
          backendHealthy: false,
          backendObserved: false,
          backendPortListening: false,
          backendPortOwnerPid: 0,
          backendPortOwnerTrusted: false,
          desiredState: "closed",
          observedState: "open",
          phase: "steady",
          backendPid: 0,
          browserWindowPid: 333,
          browserManaged: true,
          backendMissing: true,
          frontendOrphaned: true,
          lifecycleConsistency: "orphaned_browser",
          url: "http://127.0.0.1:8000",
          lastReason: "",
          statusLine: "Frontend is orphaned.",
          failureMessage: "",
        },
      }),
    ).toBe("failed");

    expect(
      deriveRuntimeControllerState({
        runtimeManager: {
          running: false,
          runtimeState: "idle",
          managerPid: 0,
          stateVersion: 3,
        },
        workbench: {
          ...runtimeWorkbenchBase,
          desiredState: "open",
          observedState: "open",
          phase: "steady",
          backendPid: 222,
          browserWindowPid: 333,
          browserManaged: false,
          url: "http://127.0.0.1:8000",
          lastReason: "",
          statusLine: "Workbench is open.",
          failureMessage: "",
        },
      }),
    ).toBe("unmanaged");
  });

  it("treats an Electron-managed open window as hosted when legacy browserManaged is false", () => {
    expect(
      deriveRuntimeControllerState({
        runtimeManager: {
          running: true,
          runtimeState: "running",
          managerPid: 1001,
          stateVersion: 3,
        },
        workbench: {
          ...runtimeWorkbenchBase,
          desiredState: "open",
          observedState: "open",
          phase: "steady",
          backendPid: 222,
          browserWindowPid: 333,
          windowProvider: "electron",
          windowManaged: true,
          browserManaged: false,
          url: "http://127.0.0.1:8000",
          lastReason: "",
          statusLine: "Workbench is open.",
          failureMessage: "",
        },
      }),
    ).toBe("managed");
  });

  it("treats an aligned Electron open window as managed even without window flags or a manager daemon", () => {
    // The backend lifecycle proof already counts electron management as
    // verified runtime-manager evidence; the top bar must not read
    // "unmanaged" for a hosted Electron session whose window flags lagged.
    expect(
      deriveRuntimeControllerState({
        runtimeManager: {
          running: false,
          runtimeState: "idle",
          managerPid: 0,
          stateVersion: 3,
        },
        workbench: {
          ...runtimeWorkbenchBase,
          desiredState: "open",
          observedState: "open",
          phase: "steady",
          windowProvider: "electron",
          windowManaged: false,
          browserManaged: false,
          url: "http://127.0.0.1:8000",
          lastReason: "",
          statusLine: "Workbench is open.",
          failureMessage: "",
        },
      }),
    ).toBe("managed");
    // Without the electron provider the same unflagged snapshot stays idle.
    expect(
      deriveRuntimeControllerState({
        runtimeManager: {
          running: true,
          runtimeState: "running",
          managerPid: 1001,
          stateVersion: 3,
        },
        workbench: {
          ...runtimeWorkbenchBase,
          desiredState: "open",
          observedState: "open",
          phase: "steady",
          windowProvider: "none",
          windowManaged: false,
          browserManaged: false,
          url: "http://127.0.0.1:8000",
          lastReason: "",
          statusLine: "Workbench is open.",
          failureMessage: "",
        },
      }),
    ).toBe("unmanaged");
  });

  it("flags a missing Electron-owned window as failed even without the Edge browserManaged alias", () => {
    expect(
      deriveRuntimeControllerState({
        runtimeManager: {
          running: true,
          runtimeState: "running",
          managerPid: 1001,
          stateVersion: 3,
        },
        workbench: {
          ...runtimeWorkbenchBase,
          browserWindowAlive: false,
          desiredState: "open",
          observedState: "partial",
          phase: "steady",
          backendPid: 222,
          browserWindowPid: 0,
          windowProvider: "electron",
          windowManaged: true,
          browserManaged: false,
          url: "http://127.0.0.1:8000",
          lastReason: "",
          statusLine: "Workbench window is closed; backend is still running.",
          failureMessage: "",
        },
      }),
    ).toBe("failed");
  });

  it("maps system states to stable visual tones", () => {
    expect(frontendSystemTone("connected")).toBe("running");
    expect(frontendSystemTone("background")).toBe("idle");
    expect(frontendSystemTone("offline")).toBe("failed");

    expect(backendSystemTone("healthy")).toBe("running");
    expect(backendSystemTone("checking")).toBe("idle");
    expect(backendSystemTone("offline")).toBe("failed");

    expect(runtimeControllerTone("managed")).toBe("running");
    expect(runtimeControllerTone("unmanaged")).toBe("idle");
    expect(runtimeControllerTone("failed")).toBe("failed");
  });

  it("derives startup loading stages before runtime data is settled", () => {
    expect(
      deriveStartupLoadingState({
        configPending: true,
        runtimePending: true,
        backendPending: true,
        configError: false,
        runtimeError: false,
        backendError: false,
      }),
    ).toMatchObject({
      active: true,
      stage: "加载配置",
      tone: "running",
    });

    expect(
      deriveStartupLoadingState({
        configPending: false,
        runtimePending: true,
        backendPending: true,
        configError: false,
        runtimeError: false,
        backendError: false,
      }),
    ).toMatchObject({
      active: true,
      stage: "读取运行状态",
      tone: "running",
    });

    expect(
      deriveStartupLoadingState({
        configPending: false,
        runtimePending: false,
        backendPending: false,
        configError: false,
        runtimeError: false,
        backendError: false,
      }).active,
    ).toBe(false);
  });

  it("derives startup progress only while the workbench is opening or failed", () => {
    const opening = deriveStartupProgressState({
      runtimeManager: {
        running: true,
        runtimeState: "running",
        managerPid: 1001,
        stateVersion: 3,
      },
      workbench: {
        ...runtimeWorkbenchBase,
        desiredState: "open",
        observedState: "closed",
        phase: "opening",
        backendPid: 0,
        browserWindowPid: 0,
        browserManaged: true,
        url: "http://127.0.0.1:8000",
        lastReason: "launcher_start",
        statusLine: "正在打开工作台。",
        failureMessage: "",
      },
      lifecycleProof: {
        overallState: "starting",
        overallLabel: "正在开启",
        summary: "Desired state is open, but components are not fully observed yet.",
        verifiedAt: "2026-05-24T13:00:00Z",
        desiredState: "open",
        observedState: "closed",
        phase: "opening",
        browserManaged: true,
        projectRootMatches: true,
        components: [],
        activeWorkRuns: { count: 0, kinds: [], items: [] },
        residualProcesses: { count: 0, items: [] },
      },
    });

    expect(opening).toMatchObject({
      active: true,
      title: "正在启动 Vibelution",
      stage: "打开运行器",
      tone: "running",
    });

    const steady = deriveStartupProgressState({
      runtimeManager: {
        running: true,
        runtimeState: "running",
        managerPid: 1001,
        stateVersion: 4,
      },
      workbench: {
        ...runtimeWorkbenchBase,
        desiredState: "open",
        observedState: "open",
        phase: "steady",
        backendPid: 222,
        browserWindowPid: 333,
        browserManaged: true,
        url: "http://127.0.0.1:8000",
        lastReason: "launcher_start",
        statusLine: "工作台正在运行。",
        failureMessage: "",
      },
      lifecycleProof: {
        overallState: "ready",
        overallLabel: "已真正开启",
        summary: "Runtime manager, backend, window, and project root all agree.",
        verifiedAt: "2026-05-24T13:00:05Z",
        desiredState: "open",
        observedState: "open",
        phase: "steady",
        browserManaged: true,
        projectRootMatches: true,
        components: [],
        activeWorkRuns: { count: 0, kinds: [], items: [] },
        residualProcesses: { count: 0, items: [] },
      },
    });

    expect(steady.active).toBe(false);

    const partial = deriveStartupProgressState({
      runtimeManager: {
        running: true,
        runtimeState: "running",
        managerPid: 1001,
        stateVersion: 5,
      },
      workbench: {
        ...runtimeWorkbenchBase,
        browserWindowAlive: false,
        desiredState: "open",
        observedState: "partial",
        phase: "steady",
        backendPid: 222,
        browserWindowPid: 333,
        browserManaged: true,
        lifecycleConsistency: "browser_missing",
        url: "http://127.0.0.1:8000",
        lastReason: "launcher_start",
        statusLine: "工作台窗口已关闭，后端仍在运行。",
        failureMessage: "",
      },
      lifecycleProof: {
        overallState: "partial",
        overallLabel: "部分运行",
        summary: "工作台窗口已关闭，后端仍在运行。",
        verifiedAt: "2026-05-24T13:00:05Z",
        desiredState: "open",
        observedState: "partial",
        phase: "steady",
        browserManaged: true,
        projectRootMatches: true,
        components: [],
        activeWorkRuns: { count: 0, kinds: [], items: [] },
        residualProcesses: { count: 0, items: [] },
      },
    });

    expect(partial).toMatchObject({
      active: true,
      title: "工作台窗口未打开",
      stage: "部分运行",
      tone: "caution",
    });

    const advisoryFailureAfterReady = deriveStartupProgressState({
      runtimeManager: {
        running: true,
        runtimeState: "running",
        managerPid: 1001,
        stateVersion: 5,
      },
      workbench: {
        ...runtimeWorkbenchBase,
        desiredState: "open",
        observedState: "open",
        phase: "steady",
        backendPid: 222,
        browserWindowPid: 0,
        browserManaged: true,
        browserWindowAlive: false,
        url: "http://127.0.0.1:8000",
        lastReason: "launcher_start",
        statusLine: "工作台正在运行。",
        failureMessage: "",
      },
      lifecycleProof: {
        overallState: "failed",
        overallLabel: "异常",
        summary: "运行器源码签名已过期，下一次控制命令需要换代。",
        verifiedAt: "2026-05-24T13:00:05Z",
        desiredState: "open",
        observedState: "open",
        phase: "steady",
        browserManaged: true,
        projectRootMatches: true,
        components: [
          {
            id: "source_freshness",
            label: "运行器源码",
            state: "failed",
            ok: false,
            requiredForOpen: false,
            requiredForClosed: false,
            detail: "运行器源码签名已过期，下一次控制命令需要换代。",
            pid: 0,
            verifiedAt: "2026-05-24T13:00:05Z",
          },
        ],
        activeWorkRuns: { count: 0, kinds: [], items: [] },
        residualProcesses: { count: 0, items: [] },
      },
    });

    expect(advisoryFailureAfterReady.active).toBe(false);
  });

  it("switches a stale startup overlay to a disconnected stopped state", () => {
    expect(
      deriveStartupDisconnectedState({
        startupActive: true,
        runtimeUnavailable: true,
        backendUnavailable: true,
      }),
    ).toMatchObject({
      active: true,
      title: "工作台已停止",
      stage: "连接已断开",
      tone: "failed",
    });

    expect(
      deriveStartupDisconnectedState({
        startupActive: true,
        runtimeUnavailable: false,
        backendUnavailable: false,
      }).active,
    ).toBe(false);
    expect(
      deriveStartupDisconnectedState({
        startupActive: false,
        runtimeUnavailable: true,
        backendUnavailable: true,
      }).active,
    ).toBe(false);
  });

  it("summarizes frontend build failures with the first TypeScript error", () => {
    const failed = deriveStartupProgressState({
      runtimeManager: {
        running: true,
        runtimeState: "running",
        managerPid: 1001,
        stateVersion: 5,
      },
      workbench: {
        ...runtimeWorkbenchBase,
        desiredState: "open",
        observedState: "closed",
        phase: "failed",
        backendPid: 0,
        browserWindowPid: 0,
        browserManaged: true,
        url: "http://127.0.0.1:8000",
        lastReason: "launcher_start",
        statusLine: "Workbench hit a lifecycle error.",
        failureMessage: [
          "frontend.build.failed",
          "npm run build failed with exit code 2.",
          "web/src/routes/ToolsRoute.tsx(476,49): error TS2322: Type mismatch.",
          "At scripts/vibelution_launcher.ps1:2616 char:13",
        ].join("\n"),
      },
      lifecycleProof: {
        overallState: "failed",
        overallLabel: "异常",
        summary: "Frontend build failed.",
        verifiedAt: "2026-05-24T13:00:05Z",
        desiredState: "open",
        observedState: "closed",
        phase: "failed",
        browserManaged: true,
        projectRootMatches: true,
        components: [],
        activeWorkRuns: { count: 0, kinds: [], items: [] },
        residualProcesses: { count: 0, items: [] },
      },
    });

    expect(failed).toMatchObject({
      active: true,
      title: "前端构建失败",
      stage: "前端构建",
      tone: "failed",
      detail: "src/routes/ToolsRoute.tsx(476,49): error TS2322: Type mismatch.",
    });
  });

  it("maps lifecycle proof states to stable visual tones and labels", () => {
    expect(lifecycleStateTone("ready")).toBe("running");
    expect(lifecycleStateTone("running")).toBe("running");
    expect(lifecycleStateTone("closed")).toBe("idle");
    expect(lifecycleStateTone("failed")).toBe("failed");
    expect(lifecycleStateTone("partial")).toBe("caution");

    expect(lifecycleStateLabel("ready", "zh")).toBe("已开启");
    expect(lifecycleStateLabel("running", "zh")).toBe("运行中");
    expect(lifecycleStateLabel("closed", "en")).toBe("Closed");
    expect(lifecycleStateLabel("partial", "en")).toBe("Partial");
    expect(lifecycleStateLabel("custom-state", "en")).toBe("custom-state");
  });

  it("does not show an active work indicator when no active run exists", () => {
    expect(deriveActiveWorkIndicator(runtimeWithActiveWork({}))).toBeNull();
  });

  it("keeps active-work detail free of raw status and session id dumps", () => {
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork({
        chat_turn: {
          runId: "session-20260805-102605-207995-20260805132010054846",
          runKind: "chat_turn",
          status: "running",
          userMessage: "为什么不会主动进行获取校验",
        },
      }),
    );
    expect(indicator?.detail).toBe("对话 · 为什么不会主动进行获取校验");
    expect(indicator?.detail).not.toContain("id=");
    expect(indicator?.detail).not.toMatch(/\brunning\b/i);
    expect(indicator?.runId).toContain("session-20260805");
  });

  it("compacts raw chat failure dumps into a short summary", () => {
    const rawFailure = "工具失败：cli_tool! [EXEC FAILURE | Exit Code: 1] RUN v5.0.0 C:/Users/Administrator/Desktop/Vibelution/.worktrees/queue-image-attachments";
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork({
        chat_turn: {
          runId: "session-20260915-000000-000000",
          runKind: "chat_turn",
          status: "running",
          summary: rawFailure,
        },
      }),
    );
    expect(indicator?.summary).toBe("工具失败：cli_tool");
    expect(indicator?.fullSummary).toBe(rawFailure);
    expect(indicator?.detail).toBe("对话 · 工具失败：cli_tool");
  });

  it("prioritizes supervised evolution over self-evolution and chat work", () => {
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork({
        supervised_evolution_run: {
          runId: "supervised-1",
          runKind: "supervised_evolution_run",
          status: "running",
          currentTask: "review proposal safety",
        },
        self_evolution_run: {
          runId: "self-1",
          runKind: "self_evolution_run",
          status: "running",
          currentGoal: "tighten tests",
        },
        chat_turn: {
          runId: "chat-1",
          runKind: "chat_turn",
          status: "answering",
          userMessage: "继续",
        },
      }),
    );

    expect(indicator).toMatchObject({
      kind: "supervised",
      label: "监督进化",
      summary: "review proposal safety",
      status: "running",
      runId: "supervised-1",
      count: 3,
      overflowCount: 2,
      tone: "running",
    });
    expect(indicator?.items).toMatchObject([
      {
        kind: "supervised",
        summary: "review proposal safety",
      },
      {
        kind: "self",
        summary: "tighten tests",
      },
      {
        kind: "chat",
        summary: "继续",
      },
    ]);
  });

  it("classifies a supervised child conversation under its parent worktree run", () => {
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork({
        supervised_worktree_evolution_run: {
          runId: "swte-candidate-1",
          runKind: "supervised_worktree_evolution_run",
          status: "running",
          currentPhase: "candidate_worktree",
          latestMessage: "正在创建候选隔离工作树。",
          workflowSteps: [
            {
              id: "baseline_eval",
              conversationSessionId: "session-supervised-baseline",
            },
          ],
        },
        chat_turn: {
          runId: "turn-supervised-baseline",
          runKind: "chat_turn",
          status: "running",
          sessionId: "session-supervised-baseline",
          userMessage: "Run this supervised baseline",
        },
      }),
    );

    expect(indicator).toMatchObject({
      kind: "supervised",
      label: "监督进化",
      summary: "正在创建候选隔离工作树。",
      status: "running",
      runId: "swte-candidate-1",
      count: 1,
      overflowCount: 0,
      href: "/supervised-evolution",
    });
    expect(indicator?.items).toHaveLength(1);
  });

  it.each(["failed", "force_stopped", "aborted", "canceled", "succeeded", "partial", "routed"])("keeps a live child visible after parent outcome %s", (status) => {
    // A terminal parent is a leftover (or gone), not a live supervisor: the
    // hidden child-session set must come from live candidates only, or a
    // surviving child would vanish from the top bar entirely.
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork({
        supervised_worktree_evolution_run: {
          runId: "swte-candidate-1",
          runKind: "supervised_worktree_evolution_run",
          status,
          workflowSteps: [
            {
              id: "baseline_eval",
              conversationSessionId: "session-supervised-baseline",
            },
          ],
        },
        chat_turn: {
          runId: "turn-supervised-baseline",
          runKind: "chat_turn",
          status: "running",
          sessionId: "session-supervised-baseline",
          userMessage: "Run this supervised baseline",
        },
      }),
    );

    expect(indicator).not.toBeNull();
    expect(indicator?.count).toBe(1);
    expect(indicator?.items.map((item) => item.kind)).toEqual(["chat"]);
    expect(indicator?.items[0]?.runId).toBe("turn-supervised-baseline");
    // The failed parent still surfaces as a stale leftover beside it.
    expect(indicator?.staleFailures.map((item) => item.kind)).toEqual(status === "failed" ? ["supervised"] : []);
  });

  it("hides a child conversation while its supervised parent is genuinely live", () => {
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork({
        supervised_worktree_evolution_run: {
          runId: "swte-candidate-1",
          runKind: "supervised_worktree_evolution_run",
          status: "running",
          workflowSteps: [
            {
              id: "baseline_eval",
              conversationSessionId: "session-supervised-baseline",
            },
          ],
        },
        chat_turn: {
          runId: "turn-supervised-baseline",
          runKind: "chat_turn",
          status: "running",
          sessionId: "session-supervised-baseline",
          userMessage: "Run this supervised baseline",
        },
      }),
    );

    expect(indicator?.count).toBe(1);
    expect(indicator?.items.map((item) => item.kind)).toEqual(["supervised"]);
  });

  it("uses self-evolution goals as summaries and marks queued work as caution", () => {
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork({
        self_evolution_run: {
          runId: "self-queued",
          runKind: "self_evolution_run",
          status: "queued",
          currentGoal: "improve lifecycle recovery",
        },
      }),
    );

    expect(indicator).toMatchObject({
      kind: "self",
      label: "自进化",
      summary: "improve lifecycle recovery",
      status: "queued",
      tone: "caution",
      // The chip deep-links to the owning self-evolution board.
      href: "/self-evolution",
    });
  });

  it("shows a running formal review as counted active work linked to the teams board", () => {
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork({
        formal_review: {
          runId: "formal-review-abc123",
          runKind: "formal_review",
          status: "running",
          currentPhase: "team_workflow_review",
        },
      }),
    );

    expect(indicator).toMatchObject({
      kind: "formal_review",
      label: "正式评审",
      href: "/teams",
      status: "running",
      runId: "formal-review-abc123",
      count: 1,
      overflowCount: 0,
    });
    // The snapshot only carries invocation metadata; raw purpose ids must not
    // leak into the chip copy.
    expect(indicator?.summary).toBe("正式评审正在进行");
    expect(indicator?.detail).not.toContain("team_workflow_review");
  });

  it("localizes the formal review label in English", () => {
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork({
        formal_review: {
          runId: "formal-review-abc123",
          runKind: "formal_review",
          status: "running",
        },
      }),
      "en",
    );

    expect(indicator).toMatchObject({ kind: "formal_review", label: "Formal review" });
  });

  it("shows an autonomous self-evolution loop with its request goal and evolution route", () => {
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork({
        self_evolution_autonomous_loop: {
          runId: "auto-loop-1",
          runKind: "self_evolution_autonomous_loop",
          status: "running",
          phase: "evolving",
          request: { goal: "improve startup recovery", maxIterations: 1 },
        },
      }),
    );

    expect(indicator).toMatchObject({
      kind: "self_evolution_autonomous_loop",
      label: "自主进化",
      summary: "improve startup recovery",
      href: "/self-evolution",
      status: "running",
      runId: "auto-loop-1",
      count: 1,
    });
  });

  it("localizes the autonomous loop label in English", () => {
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork({
        self_evolution_autonomous_loop: {
          runId: "auto-loop-1",
          runKind: "self_evolution_autonomous_loop",
          status: "running",
        },
      }),
      "en",
    );

    expect(indicator).toMatchObject({
      kind: "self_evolution_autonomous_loop",
      label: "Self evolution",
      summary: "Autonomous self-evolution loop is active",
    });
  });

  it.each([
    "failed",
    "failed_runtime",
    "error",
  ])(
    "keeps a %s formal review in the stale failure lane without counting it",
    (status) => {
      const indicator = deriveActiveWorkIndicator(
        runtimeWithActiveWork({
          formal_review: {
            runId: `formal-review-${status}`,
            runKind: "formal_review",
            status,
          },
        }),
      );

      expect(indicator?.count).toBe(0);
      expect(indicator?.items).toHaveLength(0);
      expect(indicator?.staleFailures).toHaveLength(1);
      const stale = indicator?.staleFailures[0];
      expect(stale?.staleFailure).toBe(true);
      expect(stale?.kind).toBe("formal_review");
      expect(stale?.label).toContain("正式评审失败");
      expect(stale?.tone).toBe("caution");
      expect(stale?.href).toBe("/teams");
    },
  );

  it("keeps a failed autonomous loop as a stale failure while preserving its goal", () => {
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork({
        self_evolution_autonomous_loop: {
          runId: "auto-loop-dead",
          runKind: "self_evolution_autonomous_loop",
          status: "failed",
          request: { goal: "improve startup recovery" },
        },
      }),
    );

    expect(indicator?.count).toBe(0);
    expect(indicator?.items).toHaveLength(0);
    expect(indicator?.staleFailures).toHaveLength(1);
    const stale = indicator?.staleFailures[0];
    expect(stale?.staleFailure).toBe(true);
    expect(stale?.kind).toBe("self_evolution_autonomous_loop");
    expect(stale?.label).toContain("自主进化失败");
    expect(stale?.summary).toBe("improve startup recovery");
    expect(stale?.tone).toBe("caution");
  });

  it("counts both new work kinds alongside ordinary chat work", () => {
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork(
        {
          chat_turn: {
            runId: "chat-1",
            runKind: "chat_turn",
            status: "running",
            userMessage: "继续",
          },
          self_evolution_autonomous_loop: {
            runId: "auto-loop-1",
            runKind: "self_evolution_autonomous_loop",
            status: "running",
            request: { goal: "improve startup recovery" },
          },
        },
        {
          activeItems: {
            formal_review: [
              {
                runId: "formal-review-a",
                runKind: "formal_review",
                status: "running",
              },
            ],
          },
        },
      ),
    );

    expect(indicator).toMatchObject({ count: 3, overflowCount: 2 });
    expect(indicator?.items.map((item) => item.kind)).toEqual([
      "self_evolution_autonomous_loop",
      "formal_review",
      "chat",
    ]);
  });

  it("shows research source collection before ordinary chat work", () => {
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork({
        source_collection_run: {
          runId: "dprun-20260613-source",
          runKind: "source_collection_run",
          status: "running",
          topic: "neural predictive coding",
          summary: "正在执行资料搜集，搜索来源元数据并写入候选资料库。",
        },
        chat_turn: {
          runId: "chat-2",
          runKind: "chat_turn",
          status: "answering",
          userMessage: "继续",
        },
      }),
    );

    expect(indicator).toMatchObject({
      kind: "source_collection",
      label: "资料搜集",
      status: "running",
      runId: "dprun-20260613-source",
      count: 2,
      overflowCount: 1,
    });
    expect(indicator?.summary).toContain("neural predictive coding");
    expect(indicator?.summary).toContain("正在执行资料搜集");
    expect(indicator?.items[1]).toMatchObject({ kind: "chat", summary: "继续" });
  });

  it("shows research source collection before an active agent room round", () => {
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork(
        {
          source_collection_run: {
            runId: "dprun-20260614-source",
            runKind: "source_collection_run",
            status: "queued",
            topic: "神经预测编码",
            summary: "后台搜索已排队",
          },
          chat_room_round: {
            runId: "room-compat",
            runKind: "chat_room_round",
            status: "running",
            topic: "知识搜集团队沟通",
          },
        },
        {
          activeItems: {
            chat_room_round: [
              {
                runId: "room-active",
                runKind: "chat_room_round",
                status: "running",
                topic: "知识搜集团队沟通",
              },
            ],
            source_collection_run: [
              {
                runId: "dprun-20260614-source",
                runKind: "source_collection_run",
                status: "queued",
                topic: "神经预测编码",
                summary: "后台搜索已排队",
              },
            ],
          },
        },
      ),
    );

    expect(indicator).toMatchObject({
      kind: "source_collection",
      label: "资料搜集",
      runId: "dprun-20260614-source",
      status: "queued",
      tone: "caution",
      count: 2,
    });
    expect(indicator?.items[1]).toMatchObject({ kind: "chat_room", runId: "room-active" });
  });

  it("falls back to the runtime task summary for chat work", () => {
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork(
        {
          chat_turn: {
            runId: "chat-2",
            runKind: "chat_turn",
            status: "tooling",
          },
        },
        { taskSummary: "audit launcher shutdown" },
      ),
      "en",
    );

    expect(indicator).toMatchObject({
      kind: "chat",
      label: "Chat",
      summary: "audit launcher shutdown",
      status: "running",
    });
  });

  it("prefers live chat work summaries over the original user prompt", () => {
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork({
        chat_turn: {
          runId: "chat-writeback",
          runKind: "chat_turn",
          status: "running",
          userMessage: "## 资料搜集阶段任务：资料提炼任务\n这是一段很长的原始阶段 prompt。",
          summary: "source_collection_stage_writeback_tool 失败：执行超时 (30秒)",
        },
      }),
    );

    expect(indicator).toMatchObject({
      kind: "chat",
      summary: "source_collection_stage_writeback_tool 失败",
      status: "running",
    });
    expect(indicator?.detail).toContain("source_collection_stage_writeback_tool");
    expect(indicator?.detail).not.toContain("资料搜集阶段任务");
  });

  it("does not reuse the global runtime task summary across parallel chat turns", () => {
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork(
        {
          chat_turn: {
            runId: "chat-compat",
            runKind: "chat_turn",
            status: "running",
          },
        },
        {
          taskSummary: "修复完成并已合入本地 main",
          sessionTitle: "OpenCode DeepSeek Pro",
          activeItems: {
            chat_turn: [
              {
                runId: "chat-alpha",
                runKind: "chat_turn",
                status: "running",
                sessionId: "session-alpha",
              },
              {
                runId: "chat-beta",
                runKind: "chat_turn",
                status: "running",
                sessionId: "session-beta",
              },
            ],
          },
        },
      ),
    );

    expect(indicator).toMatchObject({
      kind: "chat",
      count: 2,
      summary: "对话正在运行",
    });
    expect(indicator?.items.map((item) => item.summary)).toEqual([
      "对话正在运行",
      "对话正在运行",
    ]);
    expect(indicator?.detail).not.toContain("修复完成并已合入本地 main");
    expect(indicator?.detail).not.toContain("OpenCode DeepSeek Pro");
  });

  it("uses activeItems to show multiple parallel chat turns", () => {
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork(
        {
          chat_turn: {
            runId: "chat-compat",
            runKind: "chat_turn",
            status: "running",
            userMessage: "兼容位",
          },
        },
        {
          activeItems: {
            chat_turn: [
              {
                runId: "chat-alpha",
                runKind: "chat_turn",
                status: "running",
                sessionId: "session-alpha",
                userMessage: "alpha 并行任务",
              },
              {
                runId: "chat-beta",
                runKind: "chat_turn",
                status: "queued",
                sessionId: "session beta",
                userMessage: "beta 排队任务",
              },
            ],
          },
        },
      ),
    );

    expect(indicator).toMatchObject({
      kind: "chat",
      count: 2,
      overflowCount: 1,
      summary: "alpha 并行任务",
    });
    expect(indicator?.items).toMatchObject([
      {
        kind: "chat",
        runId: "chat-alpha",
        href: "/chat?session=session-alpha",
        status: "running",
        summary: "alpha 并行任务",
      },
      {
        kind: "chat",
        runId: "chat-beta",
        href: "/chat?session=session%20beta",
        status: "queued",
        summary: "beta 排队任务",
        tone: "caution",
      },
    ]);
  });

  it("does not fabricate chat deep links when a running turn has no session id", () => {
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork({
        chat_turn: {
          runId: "chat-missing-session",
          runKind: "chat_turn",
          status: "running",
          userMessage: "missing session id",
        },
      }),
    );

    expect(indicator).toMatchObject({
      kind: "chat",
      href: "",
      runId: "chat-missing-session",
      summary: "missing session id",
    });
  });

  it("uses activeItems to show multiple parallel chat room rounds", () => {
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork(
        {
          chat_room_round: {
            runId: "room-compat",
            runKind: "chat_room_round",
            status: "running",
            topic: "兼容群聊",
          },
        },
        {
          activeItems: {
            chat_room_round: [
              {
                runId: "room-alpha",
                runKind: "chat_room_round",
                status: "running",
                roomId: "room-alpha-id",
                topic: "科研群聊 A",
              },
              {
                runId: "room-beta",
                runKind: "chat_room_round",
                status: "queued",
                roomId: "room beta id",
                topic: "科研群聊 B",
              },
            ],
          },
        },
      ),
    );

    expect(indicator).toMatchObject({
      kind: "chat_room",
      count: 2,
      overflowCount: 1,
      summary: "科研群聊 A",
    });
    expect(indicator?.items).toMatchObject([
      {
        kind: "chat_room",
        runId: "room-alpha",
        href: "/chat?room=room-alpha-id",
        status: "running",
        summary: "科研群聊 A",
      },
      {
        kind: "chat_room",
        runId: "room-beta",
        href: "/chat?room=room%20beta%20id",
        status: "queued",
        summary: "科研群聊 B",
        tone: "caution",
      },
    ]);
  });

  it("keeps non-failure room topics whole within the budget and truncates by length only", () => {
    // Content colons (title separators, URLs) are no longer sentence
    // boundaries: only a known leading failure label may cut early.
    const fullTopic = "假说评审第 3 轮（批评与修订）：逐条批评上一轮观点、补充证据或新分歧；没有新内容请回复 pass。";
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork({
        chat_room_round: {
          runId: "room-review-r3",
          runKind: "chat_room_round",
          status: "running",
          roomId: "room-review",
          topic: fullTopic,
        },
      }),
    );

    expect(indicator?.summary).toBe(fullTopic);
    expect(indicator?.fullSummary).toBe(fullTopic);
    expect(indicator?.items[0]?.fullSummary).toBe(fullTopic);

    const longTopic = "跨团队联调排期讨论：先对齐后端接口字段命名，再确认前端轮询与退避策略，最后核对回归清单与发布顺序，避免再次出现联调窗口互相等待的情况；同时把每一步的结论沉淀到共享文档里，方便缺席的同学会后补齐上下文。";
    const longIndicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork({
        chat_room_round: {
          runId: "room-review-r4",
          runKind: "chat_room_round",
          status: "running",
          roomId: "room-review",
          topic: longTopic,
        },
      }),
    );
    expect(longTopic.length).toBeGreaterThan(72);
    expect(longIndicator?.summary).toBe(`${longTopic.slice(0, 71).trimEnd()}…`);
    expect(longIndicator?.fullSummary).toBe(longTopic);
  });

  it("never lets an English error colon or a URL colon act as a summary boundary", () => {
    const rawError = "TypeError: Cannot read properties of undefined — see http://127.0.0.1:8000/api";
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork({
        chat_turn: {
          runId: "turn-typeerror",
          runKind: "chat_turn",
          status: "running",
          summary: rawError,
        },
      }),
    );

    // No failure label at the head, so the whole text fits the 96-char chat
    // budget and must come through uncut at "TypeError:" or the URL colon.
    expect(rawError.length).toBeLessThan(96);
    expect(indicator?.summary).toBe(rawError);
    expect(indicator?.summary).toContain("Cannot read properties");
    expect(indicator?.summary).toContain("http://127.0.0.1:8000/api");
  });

  it("ignores terminal active work snapshots", () => {
    expect(
      deriveActiveWorkIndicator(
        runtimeWithActiveWork({
          supervised_evolution_run: {
            runId: "supervised-done",
            runKind: "supervised_evolution_run",
            status: "completed",
            currentTask: "finished already",
          },
        }),
      ),
    ).toBeNull();
  });

  it.each([
    "stopped",
    "closed",
    "needs_continue",
    "paused_limit",
    "stopped_by_user",
    "superseded",
  ])(
    "ignores %s active work snapshots left behind by shutdown",
    (status) => {
      expect(
        deriveActiveWorkIndicator(
          runtimeWithActiveWork({
            chat_turn: {
              runId: `chat-${status}`,
              runKind: "chat_turn",
              status,
              userMessage: "continue after shutdown",
            },
          }),
        ),
      ).toBeNull();
    },
  );

  it.each(["", "future_status", "terminated"])("preserves unproven WorkRun status %s as caution instead of running or success", (status) => {
    const indicator = deriveActiveWorkIndicator(runtimeWithActiveWork({
      chat_turn: { runId: "unknown-turn", runKind: "chat_turn", status },
    }));
    expect(indicator?.items[0]).toMatchObject({ status: "unknown", tone: "caution" });
    expect(indicator?.staleFailures).toHaveLength(0);
  });

  it("releases a stale active projection with an authoritative end receipt", () => {
    const indicator = deriveActiveWorkIndicator(runtimeWithActiveWork({
      chat_turn: { runId: "ended-turn", runKind: "chat_turn", status: "running", finishedAt: "2026-10-24T00:00:00Z" },
    }));
    expect(indicator).toBeNull();
  });

  it.each([
    "failed",
    "failed_provider",
    "failed_runtime",
    "error",
  ])(
    "surfaces a %s snapshot as a stale failure without counting it as active work",
    (status) => {
      const indicator = deriveActiveWorkIndicator(
        runtimeWithActiveWork({
          chat_turn: {
            runId: `chat-${status}`,
            runKind: "chat_turn",
            status,
            sessionId: "sess-stale",
            userMessage: "帮我总结这份报表",
          },
        }),
      );
      expect(indicator).not.toBeNull();
      expect(indicator?.count).toBe(0);
      expect(indicator?.items).toHaveLength(0);
      expect(indicator?.staleFailures).toHaveLength(1);
      const stale = indicator?.staleFailures[0];
      expect(stale?.staleFailure).toBe(true);
      expect(stale?.tone).toBe("caution");
      expect(stale?.href).toBe("/chat?session=sess-stale");
      expect(stale?.label).toContain("失败");
      expect(stale?.summary).toContain("报表");
    },
  );

  it("keeps live runs counted while a leftover failure rides along in its own list", () => {
    const indicator = deriveActiveWorkIndicator(
      runtimeWithActiveWork(
        { chat_turn: null },
        {
          activeItems: {
            chat_turn: [
              {
                runId: "chat-live",
                runKind: "chat_turn",
                status: "answering",
                sessionId: "sess-live",
                userMessage: "正在生成结论",
              },
              {
                runId: "chat-dead",
                runKind: "chat_turn",
                status: "failed_provider",
                sessionId: "sess-dead",
                summary: "模型调用超时",
              },
            ],
          },
        },
      ),
    );
    expect(indicator?.count).toBe(1);
    expect(indicator?.items).toHaveLength(1);
    expect(indicator?.items[0]?.runId).toBe("chat-live");
    expect(indicator?.staleFailures).toHaveLength(1);
    expect(indicator?.staleFailures[0]?.runId).toBe("chat-dead");
    expect(indicator?.staleFailures[0]?.tone).toBe("caution");
  });
});

describe("system status cards", () => {
  const healthyCards = [
    { id: "frontend", label: "前端", value: "已连接", tone: "running" },
    { id: "backend", label: "后端", value: "正常", tone: "running" },
    { id: "runtime", label: "运行器", value: "托管中", tone: "running" },
  ] as const;

  it("keeps the frontend card winning while every feed is healthy", () => {
    expect(pickPrimarySystemStatusCard([...healthyCards]).id).toBe("frontend");
  });

  it("never keeps a pure green connected status when health passes but the runtime summary feed keeps failing", () => {
    const cards = healthyCards.map((card) =>
      card.id === "runtime"
        ? applyRuntimeSummaryOutage({ ...card }, true, "状态不可用")
        : card);
    const primary = pickPrimarySystemStatusCard(cards);
    expect(primary.id).toBe("runtime");
    expect(primary.tone).toBe("caution");
    expect(primary.value).toBe("状态不可用");
    expect(primary.tone === "running" && primary.value === "已连接").toBe(false);
  });

  it("treats a refetch failure beside cached data as the half-dead outage shape", () => {
    // TanStack v5 keeps the previous data when a refetch fails, so the real
    // half-dead backend looks like isError=true WITH stale cache. The outage
    // must still apply: the presence of cached data says nothing about the
    // feed being alive. (The shell derives unavailable from
    // runtimeQuery.isError alone; see the AppShell layout contract.)
    const cachedButFailing = healthyCards.map((card) =>
      card.id === "runtime"
        ? applyRuntimeSummaryOutage(
          // Card value/tone derived from the cached snapshot (managed, running).
          { ...card },
          true,
          "状态不可用",
        )
        : card);
    const primary = pickPrimarySystemStatusCard(cachedButFailing);
    expect(primary.tone).toBe("caution");
    expect(primary.value).toBe("状态不可用");
    expect(primary.tone === "running" && primary.value === "已连接").toBe(false);
  });

  it("keeps a failed primary status when the backend is offline, outage or not", () => {
    const primary = pickPrimarySystemStatusCard([
      { id: "frontend", label: "前端", value: "已连接", tone: "running" },
      { id: "backend", label: "后端", value: "离线", tone: "failed" },
      applyRuntimeSummaryOutage(
        { id: "runtime", label: "运行器", value: "未接管", tone: "idle" },
        true,
        "状态不可用",
      ),
    ]);
    expect(primary.id).toBe("backend");
    expect(primary.tone).toBe("failed");
  });

  it("leaves cards untouched when the runtime summary feed is fine", () => {
    const card = { id: "runtime" as const, label: "运行器", value: "托管中", tone: "running" as const };
    expect(applyRuntimeSummaryOutage(card, false, "状态不可用")).toEqual(card);
  });
});

describe("codeFreshnessStale", () => {
  it("treats every behind verdict as a caution-grade stale condition", () => {
    expect(codeFreshnessStale("backend_behind")).toBe(true);
    expect(codeFreshnessStale("frontend_behind")).toBe(true);
    expect(codeFreshnessStale("backend_and_frontend_behind")).toBe(true);
  });

  it("never treats current or unknown verdicts as stale", () => {
    // 2026-09-11: "unknown" used to render as a neutral chip while the
    // serving backend was two days behind checkout main.
    expect(codeFreshnessStale("current")).toBe(false);
    expect(codeFreshnessStale("unknown")).toBe(false);
    expect(codeFreshnessStale(undefined)).toBe(false);
    expect(codeFreshnessStale(null)).toBe(false);
  });
});

describe("codeFreshnessCardOverride", () => {
  it("speaks the behind verdict and wears caution instead of only tinting the card", () => {
    for (const verdict of ["backend_behind", "frontend_behind", "backend_and_frontend_behind"] as const) {
      expect(codeFreshnessCardOverride(verdict)).toEqual({
        valueKey: "codeFreshnessBehind",
        tone: "caution",
      });
    }
  });

  it("says when the code version cannot be measured without forcing a tone", () => {
    expect(codeFreshnessCardOverride("unknown")).toEqual({
      valueKey: "codeFreshnessUnknown",
      tone: null,
    });
  });

  it("leaves current and missing verdicts untouched", () => {
    expect(codeFreshnessCardOverride("current")).toBeNull();
    expect(codeFreshnessCardOverride(undefined)).toBeNull();
    expect(codeFreshnessCardOverride(null)).toBeNull();
  });
});

it("counts active research alongside chats and links to the team board without leaking ids", () => {
  const result = deriveActiveWorkIndicator({ workRuns: { active: {}, activeItems: {
    research_round: [{ status: "running", runId: "internal-round" }],
    chat_turn: [{ status: "running", runId: "chat" }],
  } } });
  expect(result?.count).toBe(2);
  expect(result?.items).toContainEqual(expect.objectContaining({
    label: "科研轮次", href: "/teams", detail: expect.not.stringContaining("internal-round"),
  }));
});
