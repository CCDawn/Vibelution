import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it, vi } from "vitest";

import { createMainLineCommandQueue } from "../src/lifecycle/mainLine/commandQueue.js";
import { mainLineCommandResultPath } from "../src/lifecycle/mainLine/commandEvidence.js";
import { PythonJsonBridgeError } from "../src/process/pythonJsonBridge.js";
import {
  MAIN_LINE_COMMAND_DEADLINE_MS,
  parseWorkbenchLifecycleResult,
  runWorkbenchLifecycle
} from "../src/process/workbenchLifecycle.js";

describe("parseWorkbenchLifecycleResult", () => {
  it("validates the bridge schema", () => {
    expect(() => parseWorkbenchLifecycleResult("{}")).toThrow();
    expect(() =>
      parseWorkbenchLifecycleResult(JSON.stringify({ schemaVersion: 2, accepted: true, operation: "start" }))
    ).toThrow();
    expect(() => parseWorkbenchLifecycleResult("{}")).toThrow(PythonJsonBridgeError);
  });

  it("accepts a schemaVersion 1 result", () => {
    expect(
      parseWorkbenchLifecycleResult(
        JSON.stringify({ schemaVersion: 1, accepted: true, operation: "start", commandId: "cmd-1" })
      )
    ).toEqual({
      schemaVersion: 1,
      accepted: true,
      operation: "start",
      commandId: "cmd-1"
    });
  });
});

describe("runWorkbenchLifecycle command settlement evidence", () => {
  function makeWorkspace(): { root: string; runtimeManagerDir: string } {
    const root = mkdtempSync(join(tmpdir(), "vibelution-workbench-lifecycle-"));
    const runtimeManagerDir = join(root, ".runtime", "runtime-manager");
    mkdirSync(runtimeManagerDir, { recursive: true });
    // The daemon state fingerprint gates evidence writes.
    writeFileSync(join(runtimeManagerDir, "state.json"), "{}", "utf8");
    return { root, runtimeManagerDir };
  }

  function baseInput(root: string) {
    return {
      workspaceRoot: root,
      pythonPath: join(root, ".venv", "Scripts", "python.exe"),
      operatorConfigPath: join(root, "config.toml"),
      spawnImpl: () => {
        throw new Error("spawn must not run in this test");
      },
      readState: () => ({ backendPid: 0, backendPort: 8000 }),
      writeState: () => undefined,
      listActiveWork: () => [],
      connect: async () => false,
      pidAlive: () => false
    };
  }

  it("records durable evidence when the active-work guard rejects a stop", async () => {
    const { root, runtimeManagerDir } = makeWorkspace();
    try {
      const queue = createMainLineCommandQueue();
      const result = await runWorkbenchLifecycle({
        ...baseInput(root),
        operation: "stop",
        queue,
        listActiveWork: () => [{ kind: "chat_turn", runId: "run-1", status: "running", sessionId: "s1" }]
      });
      expect(result).toMatchObject({ accepted: false, code: "active_work_blocked" });
      const resultPath = mainLineCommandResultPath(runtimeManagerDir, result.commandId || "");
      await queue.captureExecutionDrain!();
      expect(existsSync(resultPath)).toBe(true);
      const evidence = JSON.parse(readFileSync(resultPath, "utf8"));
      expect(evidence).toMatchObject({
        source: "electron_main",
        operation: "stop",
        accepted: false,
        code: "active_work_blocked"
      });
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("associates the exact admitted command before frontend or backend effects", async () => {
    const { root } = makeWorkspace();
    let abortBuild!: (reason: Error) => void;
    const admitted: string[] = [];
    try {
      const queue = createMainLineCommandQueue();
      const ensureFrontend = vi.fn(() => new Promise<void>((_resolve, reject) => { abortBuild = reject; }));
      const pending = runWorkbenchLifecycle({ ...baseInput(root), operation: "restart", queue,
        onCommand: commandId => { admitted.push(commandId); expect(ensureFrontend).not.toHaveBeenCalled(); }, ensureFrontend });
      await vi.waitFor(() => expect(ensureFrontend).toHaveBeenCalledOnce());
      expect(admitted).toEqual([queue.snapshot().active?.commandId]);
      const failure = expect(pending).rejects.toThrow("test build failure");
      abortBuild(new Error("test build failure")); await failure;
      await queue.captureExecutionDrain!();
    } finally { rmSync(root, { recursive: true, force: true }); }
  });

  it("aborts a command that exceeds its execution deadline and records the timeout", async () => {
    const { root, runtimeManagerDir } = makeWorkspace();
    try {
      const queue = createMainLineCommandQueue();
      const resultPromise = runWorkbenchLifecycle({
        ...baseInput(root),
        operation: "restart",
        queue,
        commandDeadlineMs: 1_000,
        ensureFrontend: ({ signal }) =>
          new Promise<void>((_resolve, reject) => {
            signal?.addEventListener("abort", () => reject(signal.reason), { once: true });
          })
      });
      await expect(resultPromise).rejects.toThrow(/execution deadline/);
      const submitted = queue.snapshot().pending;
      expect(submitted).toEqual([]);
      // The deadline settlement becomes durable evidence once the fire-and-forget
      // record resolves.
      await vi.waitFor(() => {
        const files = existsSync(join(runtimeManagerDir, "results"))
          ? readdirSync(join(runtimeManagerDir, "results"))
          : [];
        expect(files.length).toBe(1);
        const evidence = JSON.parse(readFileSync(join(runtimeManagerDir, "results", files[0] || ""), "utf8"));
        expect(evidence).toMatchObject({ operation: "restart", accepted: false, timedOut: true });
      });
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("keeps the legacy pre-spawn abort behaviour", async () => {
    const { root } = makeWorkspace();
    try {
      const controller = new AbortController();
      controller.abort();
      await expect(
        runWorkbenchLifecycle({
          ...baseInput(root),
          operation: "restart",
          queue: createMainLineCommandQueue(),
          signal: controller.signal
        })
      ).rejects.toThrow("workbench lifecycle was aborted before spawn");
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("supersedes pending deferred restart intents and prunes the settled file after an accepted lifecycle command", async () => {
    const { root, runtimeManagerDir } = makeWorkspace();
    const intentsDir = join(runtimeManagerDir, "restart-intents");
    mkdirSync(intentsDir, { recursive: true });
    const intentPath = join(intentsDir, "intent_20260916T015900Z_aaaaaaaa.json");
    writeFileSync(
      intentPath,
      JSON.stringify({
        intentId: "intent_20260916T015900Z_aaaaaaaa",
        target: "workbench_restart",
        requestedBy: "electron_main",
        status: "pending",
        createdAt: new Date(Date.now() - 60_000).toISOString(),
        updatedAt: new Date(Date.now() - 60_000).toISOString(),
        attempts: 0,
        payload: { action: "restart_workbench" }
      }),
      "utf8"
    );
    try {
      const result = await runWorkbenchLifecycle({
        ...baseInput(root),
        operation: "stop",
        queue: createMainLineCommandQueue()
      });
      expect(result).toMatchObject({ accepted: true, operation: "stop" });
      // The accepted command superseded the pending intent and the same
      // boundary garbage-collects the settled file: repeated rejections must
      // not accumulate settled intents forever (their settle event stays in
      // the supervisor event fallback).
      expect(existsSync(intentPath)).toBe(false);
      // The settlement evidence write is fire-and-forget; let it land before
      // the temp workspace is removed or Windows fails the recursive delete.
      const resultPath = mainLineCommandResultPath(runtimeManagerDir, result.commandId || "");
      await vi.waitFor(() => expect(existsSync(resultPath)).toBe(true));
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("defaults the command deadline to 15 minutes", () => {
    expect(MAIN_LINE_COMMAND_DEADLINE_MS).toBe(900_000);
  });

  // Deadline retirement wiring (R5): an operator command whose execution
  // deadline fires may verify-and-terminate the registered backend. All
  // process operations below are injected fakes; no real pid is signalled.
  const registeredBackendIdentity = {
    pid: 4242,
    createTime: 1,
    executable: "C:/Python/pythonw.exe"
  };
  type ActiveWorkItem = { kind: string; runId: string; status: string; sessionId: string };

  function hangUntilDeadline(signal?: AbortSignal): Promise<ActiveWorkItem[]> {
    return new Promise((_resolve, reject) => {
      signal?.addEventListener("abort", () => reject(signal.reason), { once: true });
    });
  }

  function deadlineRetirementInput(root: string) {
    let alive = true;
    let activeWorkCalls = 0;
    const killPid = vi.fn(() => { alive = false; });
    const input = {
      ...baseInput(root),
      operation: "stop" as const,
      queue: createMainLineCommandQueue(),
      commandDeadlineMs: 1_000,
      operatorInitiated: true,
      readState: () => ({
        backendPid: 4242,
        backendCreateTime: 1,
        backendExecutable: registeredBackendIdentity.executable,
        backendPort: 8000
      }),
      // First read hangs until the deadline aborts it; the retry reads idle.
      listActiveWork: (signal?: AbortSignal): Promise<ActiveWorkItem[]> | ActiveWorkItem[] => {
        activeWorkCalls += 1;
        return activeWorkCalls === 1 ? hangUntilDeadline(signal) : Promise.resolve([]);
      },
      pidAlive: () => alive,
      // Registered backend is unreachable: the state cannot be confirmed.
      connect: async () => false,
      killPid,
      captureProcessIdentity: async () => registeredBackendIdentity,
      gracefulShutdown: async () => ({ requested: true, completed: true, status: 202, reason: "graceful" }),
      terminateProcessTree: async () => true
    };
    return { input, killPid };
  }

  function readSupervisorEvents(root: string): Array<Record<string, unknown>> {
    return readFileSync(join(root, ".runtime", "launcher", "electron-supervisor-events.jsonl"), "utf8")
      .trim()
      .split("\n")
      .map((line) => JSON.parse(line) as Record<string, unknown>);
  }

  it("retires the registered backend after an operator stop deadline and completes the stop", async () => {
    const { root } = makeWorkspace();
    const { input, killPid } = deadlineRetirementInput(root);
    try {
      const result = await runWorkbenchLifecycle({ ...input, workspaceRoot: root });
      expect(killPid).toHaveBeenCalledWith(4242);
      expect(result).toMatchObject({ accepted: true, operation: "stop" });
      expect(result.deadlineRetirement).toMatchObject({ pid: 4242 });
      // Durable evidence names the decision for the control plane.
      const events = readSupervisorEvents(root);
      const retirementEvents = events.filter((event) => event.eventCode === "workbench.backend_deadline_retirement");
      expect(retirementEvents).toHaveLength(1);
      expect(retirementEvents[0]).toMatchObject({
        message: expect.stringContaining("terminated the registered backend pid 4242"),
        fields: {
          operation: "stop",
          operatorInitiated: true,
          trigger: "execution_deadline",
          pid: 4242,
          identityVerified: true,
          healthConfirmed: false,
          retired: true,
          commandId: expect.any(String)
        }
      });
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("keeps the plain timeout settlement for non-operator commands and never kills", async () => {
    const { root } = makeWorkspace();
    const { input, killPid } = deadlineRetirementInput(root);
    try {
      await expect(runWorkbenchLifecycle({ ...input, workspaceRoot: root, operatorInitiated: undefined }))
        .rejects.toThrow(/execution deadline/);
      expect(killPid).not.toHaveBeenCalled();
      const events = readSupervisorEvents(root);
      const retirementEvents = events.filter((event) => event.eventCode === "workbench.backend_deadline_retirement");
      expect(retirementEvents).toHaveLength(1);
      expect(retirementEvents[0]).toMatchObject({
        message: expect.stringContaining("reserved for operator-initiated commands"),
        fields: { operatorInitiated: false, retired: false, pid: 4242 }
      });
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("retires the old backend on an operator restart stop-phase deadline and continues starting", async () => {
    const { root } = makeWorkspace();
    const { input, killPid } = deadlineRetirementInput(root);
    let spawned = false;
    const spawnImpl = vi.fn(() => {
      spawned = true;
      return {
        pid: 5151,
        exitCode: null,
        killed: false,
        once: () => undefined,
        unref: () => undefined,
        kill: () => true
      } as never;
    });
    try {
      const result = await runWorkbenchLifecycle({
        ...input,
        workspaceRoot: root,
        operation: "restart",
        spawnImpl,
        ensureFrontend: async () => undefined,
        connect: async () => spawned,
        fetchHealth: async () => ({
          status: 200,
          json: async () => ({ status: "ok", routesReady: true, pid: 5151, workspaceRoot: root })
        }),
        captureProcessIdentity: async ({ pid }) => ({
          pid,
          createTime: 1,
          executable: registeredBackendIdentity.executable
        })
      });
      expect(killPid).toHaveBeenCalledWith(4242);
      expect(spawnImpl).toHaveBeenCalledTimes(1);
      expect(result).toMatchObject({
        accepted: true,
        operation: "restart",
        deadlineRetirement: { pid: 4242 }
      });
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("retires the registered backend on an operator start-phase deadline and settles failure", async () => {
    const { root } = makeWorkspace();
    const { input, killPid } = deadlineRetirementInput(root);
    try {
      await expect(runWorkbenchLifecycle({
        ...input,
        workspaceRoot: root,
        operation: "start",
        ensureFrontend: ({ signal }) =>
          new Promise<void>((_resolve, reject) => {
            signal?.addEventListener("abort", () => reject(signal.reason), { once: true });
          })
      })).rejects.toThrow(/terminated the registered backend pid 4242/);
      expect(killPid).toHaveBeenCalledWith(4242);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("never kills when the deadline fires but the backend health still answers", async () => {
    const { root } = makeWorkspace();
    const { input, killPid } = deadlineRetirementInput(root);
    try {
      await expect(runWorkbenchLifecycle({
        ...input,
        workspaceRoot: root,
        connect: async () => true,
        fetchHealth: async () => ({ status: 200, json: async () => ({ status: "ok", routesReady: true }) })
      })).rejects.toThrow(/stays untouched/);
      expect(killPid).not.toHaveBeenCalled();
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("attaches the deadline retirement to the durable command settlement", async () => {
    const { root, runtimeManagerDir } = makeWorkspace();
    const { input } = deadlineRetirementInput(root);
    try {
      const result = await runWorkbenchLifecycle({ ...input, workspaceRoot: root });
      expect(result.deadlineRetirement).toMatchObject({ pid: 4242, reason: expect.any(String) });
      const resultPath = mainLineCommandResultPath(runtimeManagerDir, result.commandId || "");
      await vi.waitFor(() => expect(existsSync(resultPath)).toBe(true));
      const evidence = JSON.parse(readFileSync(resultPath, "utf8")) as Record<string, unknown>;
      expect(evidence).toMatchObject({
        accepted: true,
        deadlineRetirement: { pid: 4242 }
      });
      await vi.waitFor(() => {
        const events = readSupervisorEvents(root);
        expect(events.some((event) => event.eventCode === "electron.main_line_command.settled"
          && (event.fields as Record<string, unknown>).deadlineRetirementPid === 4242)).toBe(true);
      });
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("spawns the backend exactly once per queued start command and settles evidence", async () => {
    // Protocol guard against the "double backend spawn" misdiagnosis of the
    // Windows venv launcher pair: one queued start must issue exactly one
    // spawn request (the .venv launcher plus its base-interpreter child are a
    // single spawn, not two competing owners).
    const { root, runtimeManagerDir } = makeWorkspace();
    let spawned = false;
    const spawnImpl = vi.fn((_command: string, args: string[]) => {
      spawned = true;
      return {
        pid: 4242,
        exitCode: null,
        killed: false,
        once: () => undefined,
        unref: () => undefined
      } as never;
    });
    try {
      const result = await runWorkbenchLifecycle({
        ...baseInput(root),
        operation: "start",
        queue: createMainLineCommandQueue(),
        spawnImpl,
        ensureFrontend: async () => undefined,
        connect: async () => spawned,
        fetchHealth: async () => ({
          status: 200,
          json: async () => ({ status: "ok", routesReady: true, pid: 4242, workspaceRoot: root })
        }),
        captureProcessIdentity: async ({ pid }) => ({ pid, createTime: 1, executable: "C:/Python/pythonw.exe" })
      });
      expect(result).toMatchObject({ accepted: true, operation: "start", commandId: expect.stringMatching(/^cmd_/) });
      expect(spawnImpl).toHaveBeenCalledTimes(1);
      const resultPath = mainLineCommandResultPath(runtimeManagerDir, result.commandId || "");
      await vi.waitFor(() => expect(existsSync(resultPath)).toBe(true));
      const evidence = JSON.parse(readFileSync(resultPath, "utf8"));
      expect(evidence).toMatchObject({ source: "electron_main", operation: "start", accepted: true });
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });
});
