import { existsSync, mkdtempSync, mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { basename, dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { PassThrough } from "node:stream";
import { describe, expect, it, vi } from "vitest";

import { probeBackendHealthy, waitForBackendHealthy, workbenchHealthUrl } from "../src/process/workbenchBackendHealth.js";
import {
  collectRegisteredHandles,
  reconcileDeadRegisteredHandles,
  requestGracefulWorkbenchShutdown,
  retireRegisteredHandles,
  waitForPortRelease
} from "../src/process/workbenchBackendRetire.js";
import {
  queueDeferredRestartIntent,
  adoptBackendRegistrationOwner,
  classifyWorkbenchPortOccupant,
  clearStaleRuntimeManagerDaemonRecords,
  clearWorkbenchLauncherRuntimeState,
  executableLooksLikePythonDaemon,
  executeMainLineWorkbench,
  ensureFrontendRelease,
  defaultEnsureFrontend,
  launcherLifecycleBlockedResultPath,
  mainLineBackendIsReachable,
  mainLineBackendIsReusable,
  mainLineRunningCodeIsCurrent,
  readRunningCodeFingerprint,
  recordBlockedLifecycleDiagnostic,
  resolveBindableWorkbenchPort,
  reclaimStaleWorkbenchBackend,
  resolveNoConsolePython,
  runtimeManagerDaemonLockPath,
  runtimeManagerDaemonPidPath,
  runningCodeFingerprintReadPaths,
  sameProjectRoot,
  spawnWorkbenchBackend,
  waitForWorkbenchBackendLogDrain,
  writeLauncherStateFile,
  workbenchBackendArgs,
  workbenchBackendEnv
} from "../src/process/workbenchBackend.js";
import { instanceIdForProject, resolveCanonicalRuntimeHome } from "../src/lifecycle/projectStoragePaths.js";
import { ACTIVE_WORK_BLOCK_MESSAGE_STOP, blockLifecycleIfActiveWork } from "../src/process/activeWorkGuard.js";
import { PythonJsonBridgeError } from "../src/process/pythonJsonBridge.js";
import { createMainLineCommandQueue, trackMainLineBackgroundWork } from "../src/lifecycle/mainLine/commandQueue.js";
import { runWorkbenchLifecycle, parseWorkbenchLifecycleResult } from "../src/process/workbenchLifecycle.js";
import { __setWorkbenchJobNativeForTests, hasTrackedWorkbenchJob, spawnTrackedWorkbenchProcess } from "../src/process/workbenchJob.js";
import { BoundedStdioSink } from "../src/process/boundedStdio.js";

function fakeBackendChild(pid = 4242) {
  return {
    pid,
    exitCode: null as number | null,
    killed: false,
    unref: () => undefined,
    kill: () => true
  };
}

describe("workbench backend pipe ownership", () => {
  it("leaves injected spawn seams file-free", () => {
    const root = mkdtempSync(join(tmpdir(), "vibelution-stdio-seam-"));
    try {
      const spawnImpl = vi.fn(() => fakeBackendChild());
      spawnWorkbenchBackend({ workspaceRoot: root, pythonPath: "python", port: 8000, spawnImpl });
      expect(spawnImpl.mock.calls[0][2].stdio).toEqual(["ignore", "ignore", "ignore"]);
      expect(readdirSync(root)).toEqual([]);
    } finally { rmSync(root, { recursive: true, force: true }); }
  });

  it("keeps exclusive admission fenced after a log drain timeout", async () => {
    const root = mkdtempSync(join(tmpdir(), "vibelution-stdio-exclusive-"));
    const stdout = new PassThrough(), stderr = new PassThrough(), queue = createMainLineCommandQueue();
    try {
      spawnWorkbenchBackend({ workspaceRoot: root, pythonPath: "python", port: 8000,
        spawnImpl: () => ({ ...fakeBackendChild(), stdout, stderr }),
        logSinkFactory: path => new BoundedStdioSink(join(root, basename(path))) });
      const result = await queue.submit({ operation: "stop", execute: async command => {
        const closed = await waitForWorkbenchBackendLogDrain(root, 4242, 5,
          work => trackMainLineBackgroundWork(command, work));
        return { schemaVersion: 1, accepted: closed, operation: "stop" };
      }});
      expect(result.accepted).toBe(false);
      await vi.waitFor(() => expect(queue.snapshot().active).toBeNull());
      const execute = vi.fn(async () => ({ schemaVersion: 1 as const, accepted: true, operation: "start" }));
      const safe = queue.submitExclusive!({ operation: "start", execute });
      await Promise.resolve(); expect(execute).not.toHaveBeenCalled();
      stdout.end(); await Promise.resolve(); expect(execute).not.toHaveBeenCalled();
      stderr.end(); await safe; expect(execute).toHaveBeenCalledOnce();
    } finally {
      stdout.end(); stderr.end(); await waitForWorkbenchBackendLogDrain(root, 4242, 1000);
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("keeps ownership until both log streams drain and then permits a replacement", async () => {
    const root = mkdtempSync(join(tmpdir(), "vibelution-stdio-owner-"));
    const stdout = new PassThrough();
    const stderr = new PassThrough();
    try {
      const input = {
        workspaceRoot: root, pythonPath: "python", port: 8000,
        spawnImpl: vi.fn(() => ({ ...fakeBackendChild(), stdout, stderr })),
        logSinkFactory: (path: string) => new BoundedStdioSink(join(root, basename(path)), { maxBytes: 16 })
      };
      const spawned = spawnWorkbenchBackend(input);
      expect(input.spawnImpl.mock.calls[0][2].stdio).toEqual(["ignore", "pipe", "pipe"]);
      stdout.write("latest stdout");
      stderr.write("latest stderr");
      expect(await waitForWorkbenchBackendLogDrain(root, 4242, 5)).toBe(false);
      expect(() => spawnWorkbenchBackend(input)).toThrow("log pipes have not drained");
      expect(input.spawnImpl).toHaveBeenCalledOnce();
      stdout.end();
      expect(await waitForWorkbenchBackendLogDrain(root, 4242, 5)).toBe(false);
      stderr.end();
      expect(await waitForWorkbenchBackendLogDrain(root, 4242, 1000)).toBe(true);
      expect(spawned.logStatus?.().every((status) => status.complete)).toBe(true);
      expect(readFileSync(join(root, "backend.stdout.log"), "utf8")).toBe("latest stdout");
      expect(() => spawnWorkbenchBackend({ ...input, spawnImpl: () => fakeBackendChild(), logSinkFactory: undefined })).not.toThrow();
    } finally {
      stdout.end(); stderr.end();
      await waitForWorkbenchBackendLogDrain(root, 4242, 1000);
      rmSync(root, { recursive: true, force: true });
    }
  });
});

describe("blocked lifecycle diagnostics", () => {
  it("persists the blocked reason so an operator can see why a restart was refused", () => {
    const workspaceRoot = mkdtempSync(join(tmpdir(), "vibelution-blocked-"));
    try {
      recordBlockedLifecycleDiagnostic(workspaceRoot, {
        operation: "restart",
        commandId: "cmd-1",
        code: "active_work_blocked",
        message: ACTIVE_WORK_BLOCK_MESSAGE_STOP,
        activeWorkRuns: [
          { kind: "chat_turn", runId: "run-1", status: "running", sessionId: "session-1" }
        ]
      });

      const target = launcherLifecycleBlockedResultPath(workspaceRoot);
      expect(existsSync(target)).toBe(true);
      const payload = JSON.parse(readFileSync(target, "utf-8")) as Record<string, unknown>;
      expect(payload.code).toBe("active_work_blocked");
      expect(payload.operation).toBe("restart");
      expect(payload.activeWorkCount).toBe(1);
      expect(payload.retryMode).toBe("after_active_work");
      const runs = payload.activeWorkRuns as Array<Record<string, unknown>>;
      expect(runs[0].kind).toBe("chat_turn");
      expect(runs[0].sessionId).toBe("session-1");
    } finally {
      rmSync(workspaceRoot, { recursive: true, force: true });
    }
  });
});

describe("workbenchBackendHealth", () => {
  it("skips HTTP when the TCP connect gate fails", async () => {
    const fetchHealth = vi.fn();
    await expect(
      probeBackendHealthy({
        port: 8000,
        connect: async () => false,
        fetchHealth
      })
    ).resolves.toBe(false);
    expect(fetchHealth).not.toHaveBeenCalled();
  });

  it("requires /api/health 200 with routesReady:true after the TCP gate", async () => {
    const fetchHealth = vi.fn().mockResolvedValue({
      status: 200,
      json: async () => ({ status: "ok", routesReady: true })
    });
    await expect(
      probeBackendHealthy({
        port: 8011,
        host: "127.0.0.1",
        connect: async () => true,
        fetchHealth
      })
    ).resolves.toBe(true);
    expect(fetchHealth).toHaveBeenCalledWith(workbenchHealthUrl(8011, "127.0.0.1"));
  });

  it("treats 200 with routesReady:false as not ready so the window never opens early", async () => {
    await expect(
      probeBackendHealthy({
        port: 8000,
        connect: async () => true,
        fetchHealth: async () => ({ status: 200, json: async () => ({ status: "ok", routesReady: false }) })
      })
    ).resolves.toBe(false);
  });

  it("treats a non-200 health response as not ready", async () => {
    await expect(
      probeBackendHealthy({
        port: 8000,
        connect: async () => true,
        fetchHealth: async () => ({ status: 503 })
      })
    ).resolves.toBe(false);
  });

  it("can wait for verified shell readiness while functional routes keep warming", async () => {
    const base = {
      port: 8000,
      connect: async () => true,
      fetchHealth: async () => ({ status: 200, json: async () => ({ status: "ok", shellReady: true, routesReady: false }) })
    };
    await expect(probeBackendHealthy(base)).resolves.toBe(false);
    await expect(probeBackendHealthy({ ...base, readiness: "shell" })).resolves.toBe(true);
    await expect(probeBackendHealthy({ ...base, readiness: "shell", fetchHealth: async () => ({
      status: 200, json: async () => ({ status: "ok", shellReady: false, routesReady: true })
    }) })).resolves.toBe(false);
  });

  it("treats a 200 response without a health payload as not ready", async () => {
    await expect(
      probeBackendHealthy({
        port: 8000,
        connect: async () => true,
        fetchHealth: async () => ({ status: 200 })
      })
    ).resolves.toBe(false);
  });

  it("waits until the spawned child owns a healthy listener", async () => {
    const fetchHealth = vi.fn()
      .mockResolvedValueOnce({ status: 503 })
      .mockResolvedValueOnce({ status: 200, json: async () => ({ status: "ok", routesReady: true }) });
    await waitForBackendHealthy({
      port: 8000,
      timeoutMs: 50,
      pollIntervalMs: 0,
      connect: async () => true,
      fetchHealth
    });
    expect(fetchHealth).toHaveBeenCalledTimes(2);
  });

  it("fails immediately when the spawned child reports an error", async () => {
    const connect = vi.fn(async () => true);
    await expect(
      waitForBackendHealthy({
        port: 8000,
        timeoutMs: 45_000,
        childError: () => new Error("spawn ENOENT"),
        connect,
        fetchHealth: async () => ({ status: 503 })
      })
    ).rejects.toThrow("spawn ENOENT");
    expect(connect).not.toHaveBeenCalled();
  });
});

describe("workbenchBackendRetire", () => {
  it("waits for both the listener and backend pid after an accepted graceful shutdown", async () => {
    const connect = vi.fn()
      .mockResolvedValueOnce(true)
      .mockResolvedValueOnce(false);
    const pidAlive = vi.fn()
      .mockReturnValueOnce(true)
      .mockReturnValueOnce(false);
    const request = vi.fn().mockResolvedValue({ status: 202 });

    await expect(
      requestGracefulWorkbenchShutdown({
        port: 8000,
        backendPid: 4242,
        controlToken: "test-control-token",
        request,
        connect,
        pidAlive,
        delay: async () => undefined
      })
    ).resolves.toMatchObject({ requested: true, completed: true, status: 202 });
    expect(request).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/api/runtime/shutdown",
      expect.objectContaining({
        method: "POST",
        signal: expect.any(AbortSignal),
        headers: { "X-Vibelution-Control-Token": "test-control-token" }
      })
    );
    expect(request.mock.calls[0]?.[1]).not.toHaveProperty("body");
  });

  it("sends the explicit user-restart pause authorization only when requested", async () => {
    const request = vi.fn().mockResolvedValue({ status: 202 });
    await expect(requestGracefulWorkbenchShutdown({
      port: 8000,
      controlToken: "test-control-token",
      interruptActiveWork: true,
      request,
      connect: async () => false
    })).resolves.toMatchObject({ requested: true, completed: true, status: 202 });
    expect(request).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/api/runtime/shutdown",
      expect.objectContaining({
        method: "POST",
        headers: {
          "X-Vibelution-Control-Token": "test-control-token",
          "Content-Type": "application/json"
        },
        body: JSON.stringify({
          source: "electron_user_restart",
          reason: "user_restart",
          interruptActiveWork: true
        })
      })
    );
  });

  it("keeps a 20s graceful window for persisting interrupted work", async () => {
    vi.useFakeTimers();
    let settled = false;
    const request = vi.fn((_url: string, options: { signal: AbortSignal }) => new Promise<{ status: number }>((_resolve, reject) => {
      options.signal.addEventListener("abort", () => reject(options.signal.reason), { once: true });
    }));
    const shutdown = requestGracefulWorkbenchShutdown({
      port: 8000,
      controlToken: "test-control-token",
      interruptActiveWork: true,
      request,
      connect: async () => true
    }).then((result) => {
      settled = true;
      return result;
    });

    await vi.advanceTimersByTimeAsync(19_999);
    expect(settled).toBe(false);
    await vi.advanceTimersByTimeAsync(1);
    await expect(shutdown).resolves.toMatchObject({
      requested: false,
      completed: false,
      reason: "graceful shutdown timed out"
    });
    vi.useRealTimers();
  });

  it("shares the 12s graceful deadline with a slow accepted shutdown response", async () => {
    vi.useFakeTimers();
    try {
      let settled = false;
      const startedAt = Date.now();
      const shutdown = requestGracefulWorkbenchShutdown({
        port: 8000,
        backendPid: 4242,
        controlToken: "test-control-token",
        request: async () => {
          await new Promise<void>((resolve) => setTimeout(resolve, 11_000));
          return { status: 202 };
        },
        connect: async () => true,
        pidAlive: () => true
      }).then((result) => { settled = true; return result; });

      await vi.advanceTimersByTimeAsync(11_999);
      expect(settled).toBe(false);
      await vi.advanceTimersByTimeAsync(1);
      expect(settled).toBe(true);
      await expect(shutdown).resolves.toMatchObject({ requested: true, completed: false, status: 202 });
      expect(Date.now() - startedAt).toBe(12_000);
    } finally {
      vi.useRealTimers();
    }
  });

  it("settles an accepted graceful shutdown at its internal deadline while a port probe is pending", async () => {
    vi.useFakeTimers();
    try {
      let settled = false;
      let requestSignal: AbortSignal | undefined;
      const connect = vi.fn(() => new Promise<boolean>(() => undefined));
      const shutdown = requestGracefulWorkbenchShutdown({
        port: 8000,
        controlToken: "test-control-token",
        request: async (_url, options) => { requestSignal = options.signal; return { status: 202 }; },
        connect
      }).then((result) => { settled = true; return result; });

      await vi.advanceTimersByTimeAsync(11_999);
      expect(connect).toHaveBeenCalledOnce();
      expect(settled).toBe(false);
      await vi.advanceTimersByTimeAsync(1);
      expect(requestSignal?.aborted).toBe(true);
      expect(settled).toBe(true);
      await expect(shutdown).resolves.toMatchObject({ requested: true, completed: false, status: 202 });
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([
    { acknowledgementMs: 0, timeoutMs: undefined, expectedMs: 2_000 },
    { acknowledgementMs: 15_000, timeoutMs: undefined, expectedMs: 17_000 },
    { acknowledgementMs: 19_500, timeoutMs: undefined, expectedMs: 20_000 },
    { acknowledgementMs: 100, timeoutMs: 750, expectedMs: 750 }
  ])("bounds explicit restart exit after acknowledgement without extending the total budget: %j", async ({ acknowledgementMs, timeoutMs, expectedMs }) => {
    vi.useFakeTimers();
    try {
      let settled = false;
      let requestSignal: AbortSignal | undefined;
      const startedAt = Date.now();
      const shutdown = requestGracefulWorkbenchShutdown({
        port: 8000,
        backendPid: 4242,
        controlToken: "test-control-token",
        interruptActiveWork: true,
        timeoutMs,
        request: async (_url, options) => {
          requestSignal = options.signal;
          await new Promise<void>((resolve) => setTimeout(resolve, acknowledgementMs));
          return { status: 202 };
        },
        connect: () => new Promise<boolean>(() => undefined),
        pidAlive: () => true
      }).then((result) => { settled = true; return result; });

      await vi.advanceTimersByTimeAsync(expectedMs - 1);
      expect(settled).toBe(false);
      await vi.advanceTimersByTimeAsync(1);
      await expect(shutdown).resolves.toMatchObject({ requested: true, completed: false, status: 202 });
      expect(Date.now() - startedAt).toBe(expectedMs);
      expect(requestSignal?.aborted).toBe(true);
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it("clears the explicit restart exit timer when both process and port disappear", async () => {
    vi.useFakeTimers();
    try {
      const startedAt = Date.now();
      const shutdown = requestGracefulWorkbenchShutdown({
        port: 8000,
        backendPid: 4242,
        controlToken: "test-control-token",
        interruptActiveWork: true,
        request: async () => ({ status: 202 }),
        connect: async () => Date.now() - startedAt < 500,
        pidAlive: () => Date.now() - startedAt < 400
      });
      await vi.advanceTimersByTimeAsync(500);
      await expect(shutdown).resolves.toMatchObject({ requested: true, completed: true, status: 202 });
      expect(vi.getTimerCount()).toBe(0);
    } finally {
      vi.useRealTimers();
    }
  });

  it.each([false, true])("preserves an external abort after a graceful shutdown was accepted (explicit restart: %s)", async (interruptActiveWork) => {
    vi.useFakeTimers();
    try {
      const controller = new AbortController();
      const abortReason = new Error("operator cancelled graceful shutdown");
      const shutdown = requestGracefulWorkbenchShutdown({
        port: 8000,
        controlToken: "test-control-token",
        signal: controller.signal,
        interruptActiveWork,
        request: async () => ({ status: 202 }),
        connect: async () => true
      });
      const rejected = expect(shutdown).rejects.toBe(abortReason);
      await vi.advanceTimersByTimeAsync(50);
      controller.abort(abortReason);
      await rejected;
    } finally {
      vi.useRealTimers();
    }
  });

  it("counts token acquisition and its response body toward the graceful deadline", async () => {
    vi.useFakeTimers();
    try {
      let settled = false;
      const request = vi.fn(async (_url: string, options: { method: string; signal: AbortSignal }) => {
        if (options.method === "GET") {
          await new Promise<void>((resolve) => setTimeout(resolve, 7_000));
          return { status: 200, json: async () => {
            await new Promise<void>((resolve) => setTimeout(resolve, 2_000));
            return { controlToken: "backend-control-token" };
          } };
        }
        await new Promise<void>((resolve) => setTimeout(resolve, 2_000));
        return { status: 202 };
      });
      const shutdown = requestGracefulWorkbenchShutdown({
        port: 8000,
        controlToken: "",
        healthVerified: true,
        request,
        connect: async () => true
      }).then((result) => { settled = true; return result; });

      await vi.advanceTimersByTimeAsync(11_999);
      expect(request).toHaveBeenCalledTimes(2);
      expect(request.mock.calls[0][1].signal).toBe(request.mock.calls[1][1].signal);
      expect(settled).toBe(false);
      await vi.advanceTimersByTimeAsync(1);
      expect(settled).toBe(true);
      await expect(shutdown).resolves.toMatchObject({ requested: true, completed: false, status: 202 });
    } finally {
      vi.useRealTimers();
    }
  });

  it("treats active-work refusal as a fallback signal without polling", async () => {
    const connect = vi.fn().mockResolvedValue(true);
    await expect(
      requestGracefulWorkbenchShutdown({
        port: 8000,
        controlToken: "test-control-token",
        request: async () => ({ status: 409 }),
        connect,
        delay: async () => undefined
      })
    ).resolves.toMatchObject({ requested: false, completed: false, status: 409 });
    expect(connect).not.toHaveBeenCalled();
  });

it("treats an already-closing backend 503 as acceptance and waits for exit", async () => {
  // A backend that already started shutting down answers the duplicate
  // request with 503. Reporting that as a failed cleanup aborted the
  // operator restart before a new backend could bind, so it has to count
  // as accepted and fall through to the exit wait.
  const connect = vi.fn().mockResolvedValueOnce(true).mockResolvedValue(false);
  await expect(
    requestGracefulWorkbenchShutdown({
      port: 8000,
      controlToken: "test-control-token",
      request: async () => ({ status: 503 }),
      connect,
      pidAlive: () => true,
      delay: async () => undefined
    })
  ).resolves.toMatchObject({ requested: true, completed: true, status: 503 });
  expect(connect).toHaveBeenCalledTimes(2);
});

  it("uses the existing Electron control token when no override is supplied", async () => {
    const previousToken = process.env.VIBELUTION_WEB_CONTROL_TOKEN;
    process.env.VIBELUTION_WEB_CONTROL_TOKEN = "environment-control-token";
    const request = vi.fn().mockResolvedValue({ status: 409 });
    try {
      await requestGracefulWorkbenchShutdown({
        port: 8000,
        request,
        delay: async () => undefined
      });
    } finally {
      if (previousToken === undefined) {
        delete process.env.VIBELUTION_WEB_CONTROL_TOKEN;
      } else {
        process.env.VIBELUTION_WEB_CONTROL_TOKEN = previousToken;
      }
    }
    expect(request).toHaveBeenCalledWith(
      "http://127.0.0.1:8000/api/runtime/shutdown",
      expect.objectContaining({
        headers: { "X-Vibelution-Control-Token": "environment-control-token" }
      })
    );
  });

  it("bootstraps a backend token only after health identity is verified", async () => {
    const previousToken = process.env.VIBELUTION_WEB_CONTROL_TOKEN;
    delete process.env.VIBELUTION_WEB_CONTROL_TOKEN;
    const request = vi.fn()
      .mockResolvedValueOnce({ status: 200, json: async () => ({ controlToken: "backend-control-token" }) })
      .mockResolvedValueOnce({ status: 202 });
    const connect = vi.fn()
      .mockResolvedValueOnce(true)
      .mockResolvedValueOnce(false);
    const pidAlive = vi.fn()
      .mockReturnValueOnce(true)
      .mockReturnValueOnce(false);
    try {
      await expect(
        requestGracefulWorkbenchShutdown({
          port: 8000,
          backendPid: 4242,
          healthVerified: true,
          request,
          connect,
          pidAlive,
          delay: async () => undefined
        })
      ).resolves.toMatchObject({ requested: true, completed: true, status: 202 });
    } finally {
      if (previousToken === undefined) {
        delete process.env.VIBELUTION_WEB_CONTROL_TOKEN;
      } else {
        process.env.VIBELUTION_WEB_CONTROL_TOKEN = previousToken;
      }
    }
    expect(request).toHaveBeenNthCalledWith(
      1,
      "http://127.0.0.1:8000/api/control-token",
      expect.objectContaining({ method: "GET", signal: expect.any(AbortSignal) })
    );
    expect(request).toHaveBeenNthCalledWith(
      2,
      "http://127.0.0.1:8000/api/runtime/shutdown",
      expect.objectContaining({
        method: "POST",
        headers: { "X-Vibelution-Control-Token": "backend-control-token" }
      })
    );
  });

  it("fails closed instead of bootstrapping a token without verified backend identity", async () => {
    const previousToken = process.env.VIBELUTION_WEB_CONTROL_TOKEN;
    delete process.env.VIBELUTION_WEB_CONTROL_TOKEN;
    const request = vi.fn();
    try {
      await expect(
        requestGracefulWorkbenchShutdown({
          port: 8000,
          request,
          delay: async () => undefined
        })
      ).resolves.toMatchObject({
        requested: false,
        completed: false,
        reason: expect.stringContaining("control token is unavailable")
      });
    } finally {
      if (previousToken === undefined) {
        delete process.env.VIBELUTION_WEB_CONTROL_TOKEN;
      } else {
        process.env.VIBELUTION_WEB_CONTROL_TOKEN = previousToken;
      }
    }
    expect(request).not.toHaveBeenCalled();
  });

  it("collects registered launcher handles without scanning the process table", () => {
    expect(
      collectRegisteredHandles({
        backendPid: 11,
        backendLaunchPid: 12,
        spawnPid: 12,
        browserLaunchPid: 0
      }, [99, 11])
    ).toEqual([99, 12, 11]);
  });

  it("reconciles a dead registered handle only after its identity and port are proven safe", async () => {
    await expect(
      reconcileDeadRegisteredHandles({
        pids: [11],
        port: 8000,
        expectedIdentities: {
          "11": { pid: 11, createTime: 123, executable: "C:/Python/python.exe" }
        },
        pidAlive: () => false,
        connect: async () => false
      })
    ).resolves.toEqual({
      reconciledPids: [11],
      retainedPids: [],
      reason: "reconciled 1 dead registered handle(s) after port 8000 was released"
    });
  });

  it("retains a dead handle when its persisted identity does not bind to that pid", async () => {
    await expect(
      reconcileDeadRegisteredHandles({
        pids: [11],
        port: 8000,
        expectedIdentities: {
          "11": { pid: 12, createTime: 123, executable: "C:/Python/python.exe" }
        },
        pidAlive: () => false,
        connect: async () => false
      })
    ).resolves.toMatchObject({ reconciledPids: [], retainedPids: [11] });
  });

  it("retains a handle when the pid is alive, even if the listener is released", async () => {
    await expect(
      reconcileDeadRegisteredHandles({
        pids: [11],
        port: 8000,
        expectedIdentities: {
          "11": { pid: 11, createTime: 123, executable: "C:/Python/python.exe" }
        },
        pidAlive: () => true,
        connect: async () => false
      })
    ).resolves.toMatchObject({ reconciledPids: [], retainedPids: [11] });
  });

  it("retains every registered handle while the owned backend port is still listening", async () => {
    await expect(
      reconcileDeadRegisteredHandles({
        pids: [11, 12],
        port: 8000,
        expectedIdentities: {
          "11": { pid: 11, createTime: 123, executable: "C:/Python/python.exe" },
          "12": { pid: 12, createTime: 456, executable: "C:/Python/python.exe" }
        },
        pidAlive: () => false,
        connect: async () => true
      })
    ).resolves.toMatchObject({ reconciledPids: [], retainedPids: [11, 12] });
  });

  it("terminates registered pids and waits for the port to drop", async () => {
    const killed: number[] = [];
    const alive = new Set([11, 12]);
    let listening = true;
    await retireRegisteredHandles({
      pids: [11, 12],
      port: 8000,
      pidAlive: (pid) => alive.has(pid),
      ownedDirectPids: [11, 12],
      killPid: (pid) => {
        killed.push(pid);
        alive.delete(pid);
      },
      connect: async () => {
        if (alive.size === 0) {
          listening = false;
        }
        return listening;
      },
      delay: async () => undefined
    });
    expect(killed).toEqual([12, 11]);
    await expect(waitForPortRelease({ port: 8000, connect: async () => false })).resolves.toBe(true);
  });

  it("fails retirement when the workbench port remains bound", async () => {
    let now = 0;
    await expect(
      retireRegisteredHandles({
        pids: [],
        port: 8000,
        connect: async () => true,
        now: () => now,
        delay: async (ms) => {
          now += ms;
        }
      })
    ).rejects.toThrow("Failed to release workbench port 8000");
  });

  it("refuses to kill a live registered browser handle without ownership evidence", async () => {
    const killPid = vi.fn();
    await expect(
      retireRegisteredHandles({
        pids: [9911],
        pidAlive: () => true,
        killPid,
        connect: async () => false
      })
    ).rejects.toThrow("unverified registered process handles: 9911");
    expect(killPid).not.toHaveBeenCalled();
  });

  it("propagates a failed owned-tree result instead of accepting root-pid death", async () => {
    const reported: number[] = [];
    await expect(
      retireRegisteredHandles({
        pids: [11, 9911],
        pidAlive: () => true,
        treePids: [11],
        terminateProcessTree: async () => false,
        reportUnverified: (pids) => reported.push(...pids),
        connect: async () => false
      })
    ).rejects.toThrow("process tree 11");
    expect(reported).toEqual([9911]);
  });

  it("does not accept a dead tree root as proof that its descendants are gone", async () => {
    const terminateProcessTree = vi.fn(async () => false);
    await expect(
      retireRegisteredHandles({
        pids: [11],
        pidAlive: () => false,
        treePids: [11],
        expectedIdentities: {
          "11": { pid: 11, createTime: 1, executable: "C:/Python/python.exe" }
        },
        terminateProcessTree
      })
    ).rejects.toThrow("process tree 11");
    expect(terminateProcessTree).toHaveBeenCalledWith(11, expect.objectContaining({ pid: 11 }));
  });
});

describe("classifyWorkbenchPortOccupant", () => {
  it("reports free when nothing listens on the port", async () => {
    await expect(
      classifyWorkbenchPortOccupant({
        port: 8000,
        workspaceRoot: "C:/repo",
        connect: async () => false
      })
    ).resolves.toEqual({ kind: "free" });
  });

  it("identifies a same-project stale backend by health identity", async () => {
    await expect(
      classifyWorkbenchPortOccupant({
        port: 8002,
        workspaceRoot: "C:/repo",
        connect: async () => true,
        fetchHealth: async () => ({
          status: 200,
          json: async () => ({ status: "ok", routesReady: true, pid: 34652, workspaceRoot: "C:\\repo\\" })
        })
      })
    ).resolves.toEqual({ kind: "same-project-backend", pid: 34652 });
  });

  it("flags a same-project backend without a reported pid as legacy", async () => {
    await expect(
      classifyWorkbenchPortOccupant({
        port: 8002,
        workspaceRoot: "C:/repo",
        connect: async () => true,
        fetchHealth: async () => ({
          status: 200,
          json: async () => ({ status: "ok", routesReady: true, workspaceRoot: "C:/repo" })
        })
      })
    ).resolves.toEqual({ kind: "same-project-legacy-backend" });
  });

  it("classifies a different workspaceRoot as another project", async () => {
    await expect(
      classifyWorkbenchPortOccupant({
        port: 8000,
        workspaceRoot: "C:/repo",
        connect: async () => true,
        fetchHealth: async () => ({
          status: 200,
          json: async () => ({ status: "ok", routesReady: true, pid: 11, workspaceRoot: "D:/other" })
        })
      })
    ).resolves.toEqual({ kind: "other-project-backend", workspaceRoot: "D:/other" });
  });

  it("classifies a non-Vibelution listener as unknown after bounded retries", async () => {
    const fetchHealth = vi.fn().mockResolvedValue({ status: 404 });
    await expect(
      classifyWorkbenchPortOccupant({
        port: 8000,
        workspaceRoot: "C:/repo",
        connect: async () => true,
        fetchHealth
      })
    ).resolves.toEqual({ kind: "unknown" });
    expect(fetchHealth).toHaveBeenCalledTimes(3);
  });

  it("adopts an inventory-verified backend when health never answers", async () => {
    const resolvePortOwner = vi.fn(async () => ({
      pid: 4242,
      kind: "managed_workbench_backend",
      alive: true,
      trusted: true,
      residual: false,
      conflict: false
    }));
    await expect(
      classifyWorkbenchPortOccupant({
        port: 8012,
        workspaceRoot: "C:/repo",
        connect: async () => true,
        fetchHealth: async () => {
          throw new Error("health timeout");
        },
        resolvePortOwner
      })
    ).resolves.toEqual({ kind: "same-project-backend", pid: 4242, healthVerified: false });
    expect(resolvePortOwner).toHaveBeenCalledWith(8012);
  });

  it("keeps an unresponsive occupant unknown when inventory cannot prove it", async () => {
    await expect(
      classifyWorkbenchPortOccupant({
        port: 8012,
        workspaceRoot: "C:/repo",
        connect: async () => true,
        fetchHealth: async () => ({ status: 404 }),
        resolvePortOwner: async () => ({
          pid: 4242,
          kind: "unmanaged_workbench",
          alive: true,
          trusted: false,
          residual: true,
          conflict: false
        })
      })
    ).resolves.toEqual({ kind: "unknown" });
  });
});

describe("reclaimStaleWorkbenchBackend", () => {
  it.each(["root_exited", "empty_listener"] as const)("keeps registered trees without a saved pause when %s", async (scene) => {
    const terminateProcessTree = vi.fn(async () => true);
    const gracefulShutdown = vi.fn();
    const result = await reclaimStaleWorkbenchBackend({
      port: 8012,
      workspaceRoot: "C:/repo",
      interruptActiveWork: true,
      registeredPids: [4242],
      connect: async () => scene === "root_exited",
      fetchHealth: async () => ({
        status: 200,
        json: async () => ({ status: "ok", routesReady: true, pid: 4242, workspaceRoot: "C:/repo" })
      }),
      pidAlive: () => false,
      expectedIdentities: { "4242": { pid: 4242, createTime: 1, executable: "C:/Python/pythonw.exe" } },
      terminateProcessTree,
      gracefulShutdown
    });
    expect(result).toMatchObject({ reclaimed: false, reason: expect.stringContaining("explicit user restart shutdown was not confirmed") });
    expect(gracefulShutdown).not.toHaveBeenCalled();
    expect(terminateProcessTree).not.toHaveBeenCalled();
  });

  it("prefers graceful shutdown after health identity is verified", async () => {
    const alive = new Set([4242]);
    const terminateProcessTree = vi.fn();
    const gracefulShutdown = vi.fn(async () => {
      alive.delete(4242);
      return { requested: true, completed: true, status: 202, reason: "closed" };
    });
    const result = await reclaimStaleWorkbenchBackend({
      port: 8012,
      workspaceRoot: "C:/repo",
      connect: async () => alive.has(4242),
      fetchHealth: async () => ({
        status: 200,
        json: async () => ({ status: "ok", routesReady: true, pid: 4242, workspaceRoot: "C:/repo" })
      }),
      pidAlive: (pid) => alive.has(pid),
      terminateProcessTree,
      expectedIdentities: {
        "4242": { pid: 4242, createTime: 1, executable: "C:/Python/python.exe" }
      },
      gracefulShutdown,
      delay: async () => undefined
    });

    expect(result).toMatchObject({ reclaimed: true, verifiedPid: 4242 });
    expect(gracefulShutdown).toHaveBeenCalledOnce();
    expect(terminateProcessTree).not.toHaveBeenCalled();
  });

  it("captures a health-verified orphan backend identity before fallback retirement", async () => {
    const alive = new Set([4242]);
    const identity = { pid: 4242, createTime: 1, executable: "C:/Python/pythonw.exe" };
    const terminateProcessTree = vi.fn(async (pid: number, expectedIdentity?: typeof identity) => {
      expect(expectedIdentity).toEqual(identity);
      alive.delete(pid);
      return true;
    });
    const captureProcessIdentity = vi.fn(async () => identity);

    const result = await reclaimStaleWorkbenchBackend({
      port: 8012,
      workspaceRoot: "C:/repo",
      connect: async () => alive.has(4242),
      fetchHealth: async () => ({
        status: 200,
        json: async () => ({ status: "ok", routesReady: true, pid: 4242, workspaceRoot: "C:/repo" })
      }),
      pidAlive: (pid) => alive.has(pid),
      terminateProcessTree,
      captureProcessIdentity,
      gracefulShutdown: async () => ({ requested: false, completed: false, reason: "graceful shutdown timed out" }),
      delay: async () => undefined
    });

    expect(result).toMatchObject({ reclaimed: true, verifiedPid: 4242 });
    expect(captureProcessIdentity).toHaveBeenCalledWith(4242);
    expect(terminateProcessTree).toHaveBeenCalledWith(4242, identity);
  });

  it("only falls back to the owned process tree after an explicit force authorization", async () => {
    const alive = new Set([4242]);
    const terminateProcessTree = vi.fn(async (pid: number) => {
      alive.delete(pid);
      return true;
    });
    const gracefulShutdown = vi.fn(async () => ({
      requested: false,
      completed: false,
      status: 409,
      reason: "active work"
    }));
    const result = await reclaimStaleWorkbenchBackend({
      port: 8012,
      workspaceRoot: "C:/repo",
      connect: async () => alive.has(4242),
      fetchHealth: async () => ({
        status: 200,
        json: async () => ({ status: "ok", routesReady: true, pid: 4242, workspaceRoot: "C:/repo" })
      }),
      pidAlive: (pid) => alive.has(pid),
      terminateProcessTree,
      expectedIdentities: {
        "4242": { pid: 4242, createTime: 1, executable: "C:/Python/python.exe" }
      },
      gracefulShutdown,
      forceRetireOnActiveWorkRefusal: true,
      delay: async () => undefined
    });

    expect(result).toMatchObject({ reclaimed: true, verifiedPid: 4242 });
    expect(gracefulShutdown).toHaveBeenCalledOnce();
    expect(terminateProcessTree).toHaveBeenCalledWith(4242, expect.objectContaining({ pid: 4242 }));
  });

  it("preserves the backend tree when graceful shutdown is refused by active work", async () => {
    const alive = new Set([4242]);
    const terminateProcessTree = vi.fn(async () => {
      alive.delete(4242);
      return true;
    });
    const gracefulShutdown = vi.fn(async () => ({
      requested: false,
      completed: false,
      status: 409,
      reason: "backend refused graceful shutdown because active work is running"
    }));
    const result = await reclaimStaleWorkbenchBackend({
      port: 8012,
      workspaceRoot: "C:/repo",
      connect: async () => alive.has(4242),
      fetchHealth: async () => ({
        status: 200,
        json: async () => ({ status: "ok", routesReady: true, pid: 4242, workspaceRoot: "C:/repo" })
      }),
      pidAlive: (pid) => alive.has(pid),
      terminateProcessTree,
      expectedIdentities: {
        "4242": { pid: 4242, createTime: 1, executable: "C:/Python/python.exe" }
      },
      gracefulShutdown,
      delay: async () => undefined
    });

    expect(result).toMatchObject({
      reclaimed: false,
      activeWorkBlocked: true,
      verifiedPid: 4242
    });
    expect(result.reason).toContain("active work");
    expect(gracefulShutdown).toHaveBeenCalledOnce();
    expect(terminateProcessTree).not.toHaveBeenCalled();
    expect(alive.has(4242)).toBe(true);
  });

  it("does not claim a registered pid is safe when the health identity is not confirmed", async () => {
    const result = await reclaimStaleWorkbenchBackend({
      port: 8012,
      workspaceRoot: "C:/repo",
      connect: async () => true,
      fetchHealth: async () => ({ status: 404 }),
      pidAlive: () => true,
      killPid: vi.fn()
    });

    expect(result.reclaimed).toBe(false);
    expect(result.reason).toContain("unknown");
  });

  it("treats an already released port as a confirmed close", async () => {
    await expect(
      reclaimStaleWorkbenchBackend({
        port: 8012,
        workspaceRoot: "C:/repo",
        connect: async () => false
      })
    ).resolves.toMatchObject({ reclaimed: true });
  });

  it("does not confirm close when a registered backend pid is alive before listen", async () => {
    await expect(
      reclaimStaleWorkbenchBackend({
        port: 8012,
        workspaceRoot: "C:/repo",
        connect: async () => false,
        registeredPids: [4242],
        pidAlive: () => true
      })
    ).resolves.toMatchObject({
      reclaimed: false,
      reason: expect.stringContaining("registered backend pid 4242")
    });
  });

  it("does not reclaim a released port when the registered tree root is gone but descendants are unverified", async () => {
    const terminateProcessTree = vi.fn(async () => false);
    await expect(
      reclaimStaleWorkbenchBackend({
        port: 8012,
        workspaceRoot: "C:/repo",
        connect: async () => false,
        registeredPids: [4242],
        expectedIdentities: {
          "4242": { pid: 4242, createTime: 1, executable: "C:/Python/python.exe" }
        },
        pidAlive: () => false,
        terminateProcessTree
      })
    ).resolves.toMatchObject({
      reclaimed: false,
      reason: expect.stringContaining("retirement was not verified")
    });
    expect(terminateProcessTree).toHaveBeenCalledWith(4242, expect.objectContaining({ pid: 4242 }));
  });

  it("retires a dead registered pid that predates identity capture on a released port", async () => {
    const terminateProcessTree = vi.fn(async () => true);
    const result = await reclaimStaleWorkbenchBackend({
      port: 8012,
      workspaceRoot: "C:/repo",
      connect: async () => false,
      registeredPids: [4242],
      pidAlive: () => false,
      terminateProcessTree
    });

    expect(result).toMatchObject({
      reclaimed: true,
      reason: expect.stringContaining("already released"),
      verifiedPid: 4242
    });
    expect(terminateProcessTree).not.toHaveBeenCalled();
  });

  it("keeps failing a live registered pid that has no persisted identity on a released port", async () => {
    const terminateProcessTree = vi.fn(async () => true);
    const result = await reclaimStaleWorkbenchBackend({
      port: 8012,
      workspaceRoot: "C:/repo",
      connect: async () => false,
      registeredPids: [4242],
      pidAlive: () => true,
      terminateProcessTree
    });

    expect(result).toMatchObject({
      reclaimed: false,
      reason: expect.stringContaining("retirement was not verified")
    });
    expect(terminateProcessTree).not.toHaveBeenCalled();
  });

  it("captures a live legacy pid identity and retires it through the tree verifier", async () => {
    const identity = { pid: 4242, createTime: 3, executable: "C:/Python/pythonw.exe" };
    let alive = true;
    const terminateProcessTree = vi.fn(async () => {
      alive = false;
      return true;
    });
    const result = await reclaimStaleWorkbenchBackend({
      port: 8012,
      workspaceRoot: "C:/repo",
      connect: async () => false,
      registeredPids: [4242],
      pidAlive: () => alive,
      terminateProcessTree,
      captureProcessIdentity: async () => identity
    });

    expect(result).toMatchObject({
      reclaimed: true,
      reason: expect.stringContaining("already released"),
      verifiedPid: 4242
    });
    expect(terminateProcessTree).toHaveBeenCalledWith(4242, identity);
  });

  it("clears a registration whose pid Windows reused for an unrelated process once the port is free", async () => {
    // Regression 10-25: the registered backend pid was handed to an unrelated
    // process while the owned port stayed free; the identity-checked verifier
    // failed closed forever and every stop burned its budget on the same
    // "retirement was not verified" wedge. The captured foreign executable is
    // disproof of ownership, so the registration is released without
    // signalling anything and the stop converges.
    const reusedIdentity = { pid: 4242, createTime: 999_999, executable: "C:/Windows/system32/conhost.exe" };
    const terminateProcessTree = vi.fn(async () => false);
    const result = await reclaimStaleWorkbenchBackend({
      port: 8012,
      workspaceRoot: "C:/repo",
      connect: async () => false,
      registeredPids: [4242],
      pidAlive: () => true,
      expectedIdentities: { "4242": { pid: 4242, createTime: 1, executable: "C:/Python/pythonw.exe" } },
      terminateProcessTree,
      captureProcessIdentity: async () => reusedIdentity
    });

    expect(result).toMatchObject({
      reclaimed: true,
      foreignReusePids: [4242],
      verifiedPid: 4242,
      reason: expect.stringContaining("conhost.exe")
    });
    expect(result.reason).toContain("without terminating any process");
    // The reused pid belongs to an unrelated process: the terminator must
    // never be aimed at it.
    expect(terminateProcessTree).not.toHaveBeenCalled();
  });

  it("keeps the conservative verified-retirement requirement when a reused pid identity cannot be captured", async () => {
    const terminateProcessTree = vi.fn(async () => false);
    const result = await reclaimStaleWorkbenchBackend({
      port: 8012,
      workspaceRoot: "C:/repo",
      connect: async () => false,
      registeredPids: [4242],
      pidAlive: () => true,
      expectedIdentities: { "4242": { pid: 4242, createTime: 1, executable: "C:/Python/pythonw.exe" } },
      terminateProcessTree,
      captureProcessIdentity: async () => null
    });

    expect(result).toMatchObject({
      reclaimed: false,
      reason: expect.stringContaining("retirement was not verified")
    });
    expect(terminateProcessTree).toHaveBeenCalledWith(4242, expect.objectContaining({ pid: 4242 }));
  });

  it("does not falsify a python-family pid as foreign reuse", async () => {
    const identity = { pid: 4242, createTime: 777, executable: "C:/Python/pythonw.exe" };
    const terminateProcessTree = vi.fn(async () => false);
    const result = await reclaimStaleWorkbenchBackend({
      port: 8012,
      workspaceRoot: "C:/repo",
      connect: async () => false,
      registeredPids: [4242],
      pidAlive: () => true,
      expectedIdentities: { "4242": { pid: 4242, createTime: 1, executable: "C:/Python/pythonw.exe" } },
      terminateProcessTree,
      captureProcessIdentity: async () => identity
    });

    expect(result).toMatchObject({
      reclaimed: false,
      reason: expect.stringContaining("retirement was not verified")
    });
    expect(terminateProcessTree).toHaveBeenCalledWith(4242, expect.objectContaining({ pid: 4242 }));
  });

  it("records an unregistered orphan server retirement with a dedicated note", async () => {
    let orphanAlive = true;
    let orphanListening = true;
    const written: Record<string, unknown>[] = [];
    const orphanIdentity = { pid: 56756, createTime: 7, executable: "C:/Programs/Python/Python312/pythonw.exe" };
    const terminateProcessTree = vi.fn(async () => true);
    const gracefulShutdown = vi.fn(async () => {
      orphanAlive = false;
      orphanListening = false;
      return { requested: true, completed: true, status: 202, reason: "closed" };
    });
    const result = await executeMainLineWorkbench({
      workspaceRoot: "C:/repo",
      pythonPath: "C:/repo/.venv/Scripts/python.exe",
      operation: "stop",
      command: { commandId: "cmd_orphan_stop", type: "close", operation: "stop", noBrowser: true },
      readState: () => ({
        backendPid: 4242,
        backendCreateTime: 1,
        backendExecutable: "C:/Python/pythonw.exe",
        backendPort: 8000
      }),
      writeState: (state) => written.push(state),
      listActiveWork: () => [],
      connect: async () => orphanListening,
      fetchHealth: async () => ({
        status: 200,
        json: async () => ({ status: "ok", routesReady: true, pid: 56756, workspaceRoot: "C:/repo" })
      }),
      pidAlive: (pid) => pid === 56756 && orphanAlive,
      terminateProcessTree,
      gracefulShutdown,
      captureProcessIdentity: async ({ pid }) => (pid === 56756 ? orphanIdentity : { pid, createTime: 1, executable: "C:/Python/pythonw.exe" })
    });

    expect(result).toMatchObject({ accepted: true, operation: "stop" });
    // The retired server was never in the launcher registry (pythonw stub
    // split or a lost generation); it must stay distinguishable from a
    // registered stale reclaim.
    expect(written.at(-1)).toMatchObject({
      orphanBackendRetirementNote: expect.stringContaining("unregistered same-project backend pid 56756")
    });
    expect(written.at(-1)).not.toHaveProperty("staleReclaimNote");
    expect(gracefulShutdown).toHaveBeenCalledWith(expect.objectContaining({ backendPid: 56756 }));
  });

  it("does not confirm close when a verified backend pid survives port release", async () => {
    let clock = 0;
    let listening = true;
    await expect(
      reclaimStaleWorkbenchBackend({
        port: 8012,
        workspaceRoot: "C:/repo",
        connect: async () => {
          const current = listening;
          listening = false;
          return current;
        },
        fetchHealth: async () => ({
          status: 200,
          json: async () => ({ status: "ok", routesReady: true, pid: 4242, workspaceRoot: "C:/repo" })
        }),
        pidAlive: () => true,
        killPid: () => undefined,
        now: () => (clock += 10_000),
        delay: async () => undefined
      })
    ).resolves.toMatchObject({
      reclaimed: false,
      reason: expect.stringContaining("remains alive after port")
    });
  });

  it("does not confirm stale reclaim when the owned tree helper reports failure", async () => {
    const result = await reclaimStaleWorkbenchBackend({
      port: 8012,
      workspaceRoot: "C:/repo",
      connect: async () => true,
      fetchHealth: async () => ({
        status: 200,
        json: async () => ({ status: "ok", routesReady: true, pid: 4242, workspaceRoot: "C:/repo" })
      }),
      pidAlive: () => true,
      terminateProcessTree: async () => false,
      gracefulShutdown: async () => ({ requested: false, completed: false, reason: "refused" })
    });
    expect(result).toMatchObject({ reclaimed: false, verifiedPid: 4242 });
    expect(result.reason).toContain("not verified");
  });

  it("fails closed when a health-identified backend exits before tree retirement", async () => {
    const terminateProcessTree = vi.fn(async () => false);
    const result = await reclaimStaleWorkbenchBackend({
      port: 8012,
      workspaceRoot: "C:/repo",
      connect: async () => true,
      fetchHealth: async () => ({
        status: 200,
        json: async () => ({ status: "ok", routesReady: true, pid: 4242, workspaceRoot: "C:/repo" })
      }),
      pidAlive: () => false,
      terminateProcessTree,
      expectedIdentities: {
        "4242": { pid: 4242, createTime: 1, executable: "C:/Python/python.exe" }
      }
    });

    expect(result).toMatchObject({ reclaimed: false, verifiedPid: 4242 });
    expect(result.reason).toContain("retirement was not verified");
    expect(terminateProcessTree).toHaveBeenCalledWith(4242, expect.objectContaining({ pid: 4242 }));
  });

  it("marks the same-project health identity before graceful token bootstrap", async () => {
    const request = vi.fn()
      .mockResolvedValueOnce({ status: 200, json: async () => ({ controlToken: "backend-control-token" }) })
      .mockResolvedValueOnce({ status: 202 });
    const connect = vi.fn()
      .mockResolvedValueOnce(true)
      .mockResolvedValue(false);
    const pidAlive = vi.fn()
      .mockReturnValueOnce(true)
      .mockReturnValue(false);
    const gracefulShutdown = (input: Parameters<typeof requestGracefulWorkbenchShutdown>[0]) =>
      requestGracefulWorkbenchShutdown({ ...input, request });

    await expect(
      reclaimStaleWorkbenchBackend({
        port: 8012,
        workspaceRoot: "C:/repo",
        connect,
        fetchHealth: async () => ({
          status: 200,
          json: async () => ({ status: "ok", routesReady: true, pid: 4242, workspaceRoot: "C:/repo" })
        }),
        pidAlive,
        gracefulShutdown,
        delay: async () => undefined
      })
    ).resolves.toMatchObject({ reclaimed: true });

    expect(request).toHaveBeenNthCalledWith(
      1,
      "http://127.0.0.1:8012/api/control-token",
      expect.objectContaining({ method: "GET" })
    );
    expect(request).toHaveBeenNthCalledWith(
      2,
      "http://127.0.0.1:8012/api/runtime/shutdown",
      expect.objectContaining({
        method: "POST",
        headers: { "X-Vibelution-Control-Token": "backend-control-token" }
      })
    );
  });

  it("retires an inventory-adopted occupant with captured identity and no graceful request", async () => {
    const alive = new Set([4242]);
    const identity = { pid: 4242, createTime: 1, executable: "C:/Python/pythonw.exe" };
    const terminateProcessTree = vi.fn(async (pid: number, expectedIdentity?: typeof identity) => {
      expect(expectedIdentity).toEqual(identity);
      alive.delete(pid);
      return true;
    });
    const captureProcessIdentity = vi.fn(async () => identity);
    const gracefulShutdown = vi.fn();

    const result = await reclaimStaleWorkbenchBackend({
      port: 8012,
      workspaceRoot: "C:/repo",
      connect: async () => alive.has(4242),
      fetchHealth: async () => {
        throw new Error("health timeout");
      },
      resolvePortOwner: async () => ({
        pid: 4242,
        kind: "managed_workbench_backend",
        alive: true,
        trusted: true,
        residual: false,
        conflict: false
      }),
      pidAlive: (pid) => alive.has(pid),
      terminateProcessTree,
      captureProcessIdentity,
      gracefulShutdown,
      delay: async () => undefined
    });

    expect(result).toMatchObject({ reclaimed: true, verifiedPid: 4242 });
    expect(gracefulShutdown).not.toHaveBeenCalled();
    expect(captureProcessIdentity).toHaveBeenCalledWith(4242);
    expect(terminateProcessTree).toHaveBeenCalledWith(4242, identity);
  });

  it("fails closed for an inventory-adopted occupant without identity capture", async () => {
    const result = await reclaimStaleWorkbenchBackend({
      port: 8012,
      workspaceRoot: "C:/repo",
      connect: async () => true,
      fetchHealth: async () => {
        throw new Error("health timeout");
      },
      resolvePortOwner: async () => ({
        pid: 4242,
        kind: "managed_workbench_backend",
        alive: true,
        trusted: true,
        residual: false,
        conflict: false
      }),
      pidAlive: () => true,
      terminateProcessTree: async () => true
    });

    expect(result).toMatchObject({ reclaimed: false, verifiedPid: 4242 });
    expect(result.reason).toContain("no identity capture");
  });
});

describe("resolveBindableWorkbenchPort", () => {
  it("binds the preferred port when it is free", async () => {
    await expect(
      resolveBindableWorkbenchPort({
        preferred: 8000,
        workspaceRoot: "C:/repo",
        connect: async () => false
      })
    ).resolves.toEqual({ port: 8000, note: "" });
  });

  it("reclaims a stale same-project backend and rebinds the preferred port", async () => {
    const alive = new Set([34652]);
    let listening = true;
    const result = await resolveBindableWorkbenchPort({
      preferred: 8002,
      workspaceRoot: "C:/repo",
      connect: async (port) => port === 8002 && listening,
      fetchHealth: async () => ({
        status: 200,
        json: async () => ({ status: "ok", routesReady: true, pid: 34652, workspaceRoot: "C:\\repo" })
      }),
      pidAlive: (pid) => alive.has(pid),
      killPid: (pid) => {
        alive.delete(pid);
        listening = false;
      },
      delay: async () => undefined
    });
    expect(result.port).toBe(8002);
    expect(result.note).toContain("reclaimed");
  });

  it("fails loudly when a stale same-project backend does not release the port", async () => {
    let clock = 0;
    await expect(
      resolveBindableWorkbenchPort({
        preferred: 8002,
        workspaceRoot: "C:/repo",
        connect: async () => true,
        fetchHealth: async () => ({
          status: 200,
          json: async () => ({ status: "ok", routesReady: true, pid: 34652, workspaceRoot: "C:/repo" })
        }),
        pidAlive: () => true,
        killPid: () => undefined,
        now: () => (clock += 10_000),
        delay: async () => undefined
      })
    ).rejects.toThrow("still held by stale backend pid 34652");
  });

  it("relocates when another Vibelution project holds the preferred port", async () => {
    const result = await resolveBindableWorkbenchPort({
      preferred: 8000,
      workspaceRoot: "C:/repo",
      connect: async (port) => port === 8000,
      fetchHealth: async () => ({
        status: 200,
        json: async () => ({ status: "ok", routesReady: true, pid: 11, workspaceRoot: "D:/other" })
      })
    });
    expect(result.port).toBe(8001);
    expect(result.note).toContain("another Vibelution project");
  });

  it("relocates when an unidentifiable process holds the preferred port", async () => {
    const fetchHealth = vi.fn().mockRejectedValue(new Error("fetch failed"));
    const result = await resolveBindableWorkbenchPort({
      preferred: 8000,
      workspaceRoot: "C:/repo",
      connect: async (port) => port === 8000,
      fetchHealth
    });
    expect(result.port).toBe(8001);
    expect(result.note).toContain("unidentifiable process");
  });

  it("fails when an unknown occupant leaves no free port nearby", async () => {
    const fetchHealth = vi.fn().mockRejectedValue(new Error("fetch failed"));
    await expect(
      resolveBindableWorkbenchPort({
        preferred: 8000,
        workspaceRoot: "C:/repo",
        connect: async () => true,
        fetchHealth
      })
    ).rejects.toThrow("No free workbench backend port");
  });
});

describe("resolveNoConsolePython", () => {
  it("prefers the pythonw sibling so DETACHED spawn does not flash a console", () => {
    expect(
      resolveNoConsolePython("C:/repo/.venv/Scripts/python.exe", (path) => path.endsWith("pythonw.exe"))
    ).toBe("C:/repo/.venv/Scripts/pythonw.exe");
  });

  it("keeps the console executable when the caller already suppresses the window", () => {
    expect(
      resolveNoConsolePython(
        "C:/repo/.venv/Scripts/python.exe",
        (path) => path.endsWith("pythonw.exe"),
        { consoleSuppressedByCaller: true }
      )
    ).toBe("C:/repo/.venv/Scripts/python.exe");
  });

  it("back-resolves a configured pythonw to its python sibling for a window-suppressed caller", () => {
    expect(
      resolveNoConsolePython(
        "C:/repo/.venv/Scripts/pythonw.exe",
        (path) => path.endsWith("python.exe"),
        { consoleSuppressedByCaller: true }
      )
    ).toBe("C:/repo/.venv/Scripts/python.exe");
  });

  it("keeps pythonw when no python sibling exists for a window-suppressed caller", () => {
    expect(
      resolveNoConsolePython("C:/repo/.venv/Scripts/pythonw.exe", () => false, { consoleSuppressedByCaller: true })
    ).toBe("C:/repo/.venv/Scripts/pythonw.exe");
  });
});

describe("workbench backend spawn executable selection", () => {
  it.runIf(process.platform === "win32")("spawns the plain venv python.exe through the tracked no-console Job", () => {
    const dir = mkdtempSync(join(tmpdir(), "vibelution-workbench-spawn-selection-"));
    const previousProjectsHome = process.env.VIBELUTION_PROJECTS_HOME;
    const nativeSpawn = vi.fn(() => ({ pid: 4242, job: {} }));
    try {
      process.env.VIBELUTION_PROJECTS_HOME = join(dir, "projects");
      mkdirSync(join(dir, ".vibelution"), { recursive: true });
      writeFileSync(join(dir, ".vibelution", "project.json"), JSON.stringify({ projectId: "spawn-selection" }), "utf8");
      __setWorkbenchJobNativeForTests({
        spawn: nativeSpawn,
        terminate: () => true,
        activeCount: () => 0,
        drainStatus: () => ({ complete: true, channels: [] }),
        exitCode: () => null,
        close: () => undefined
      });
      const pythonPath = join(dir, ".venv", "Scripts", "python.exe");
      const spawned = spawnWorkbenchBackend({ workspaceRoot: dir, pythonPath, port: 8012 });
      expect(spawned.pythonPath).toBe(pythonPath);
      expect(nativeSpawn).toHaveBeenCalledTimes(1);
      // The tracked native spawn (CREATE_NO_WINDOW + Job + file-redirected
      // stdio) must receive the console executable: a venv pythonw stub would
      // delegate the real server to an unregistered base-Python child.
      expect(nativeSpawn.mock.calls[0][0].executable).toBe(pythonPath);
      expect(nativeSpawn.mock.calls[0][0].executable.toLowerCase()).not.toContain("pythonw.exe");
    } finally {
      __setWorkbenchJobNativeForTests(undefined);
      if (previousProjectsHome === undefined) {
        delete process.env.VIBELUTION_PROJECTS_HOME;
      } else {
        process.env.VIBELUTION_PROJECTS_HOME = previousProjectsHome;
      }
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it("keeps CREATE_NO_WINDOW console suppression in the tracked spawn source", () => {
    const source = readFileSync(
      fileURLToPath(new URL("../src/process/win32/workbenchJobNative.ts", import.meta.url)),
      "utf8"
    );
    // §8.0 no visible console: the tracked spawn that now launches the plain
    // console executable must keep hiding the console window and redirecting
    // stdio to files, otherwise python.exe would flash a console.
    expect(source).toMatch(/CREATE_SUSPENDED\s*\|\s*CREATE_NO_WINDOW\s*\|\s*CREATE_NEW_PROCESS_GROUP/);
    expect(source).toContain("STARTF_USESTDHANDLES");
    expect(source).toContain("CreateProcessW");
  });
});

describe("adoptBackendRegistrationOwner", () => {
  const ownerResolution = (pid: number, kind = "managed_workbench_backend") => ({
    pid,
    kind,
    alive: true,
    trusted: kind === "managed_workbench_backend",
    residual: false,
    conflict: false
  });

  it("skips the inventory roundtrip when health self-reports the registered spawn pid", async () => {
    const resolvePortOwner = vi.fn();
    const result = await adoptBackendRegistrationOwner({
      port: 8000,
      spawnPid: 4242,
      healthPid: 4242,
      resolvePortOwner,
      captureIdentity: async () => null
    });
    expect(result).toEqual({ ownerPid: 0, ownerIdentity: null, note: "" });
    expect(resolvePortOwner).not.toHaveBeenCalled();
  });

  it("adopts the verified socket owner when the launch pid is a pythonw stub", async () => {
    const ownerIdentity = { pid: 4243, createTime: 20, executable: "C:/Programs/Python/Python312/pythonw.exe" };
    const captureIdentity = vi.fn(async (pid: number) =>
      pid === 4243 ? ownerIdentity : { pid, createTime: 1, executable: "C:/repo/.venv/Scripts/pythonw.exe" });
    const result = await adoptBackendRegistrationOwner({
      port: 8000,
      spawnPid: 4242,
      healthPid: 4243,
      resolvePortOwner: async () => ownerResolution(4243),
      captureIdentity
    });
    expect(result.ownerPid).toBe(4243);
    expect(result.ownerIdentity).toEqual(ownerIdentity);
    expect(result.note).toContain("adopted the verified socket owner pid 4243");
    expect(result.note).toContain("pythonw launcher delegation");
  });

  it("keeps the launch registration without adoption for a foreign occupant kind", async () => {
    const result = await adoptBackendRegistrationOwner({
      port: 8000,
      spawnPid: 4242,
      healthPid: 4243,
      resolvePortOwner: async () => ownerResolution(4243, "unmanaged_workbench"),
      captureIdentity: async () => ({ pid: 4243, createTime: 2, executable: "C:/x/python.exe" })
    });
    expect(result.ownerPid).toBe(4243);
    expect(result.ownerIdentity).toBeNull();
    expect(result.note).toContain("without adoption");
  });

  it("keeps the launch registration when the owner identity cannot be captured", async () => {
    const result = await adoptBackendRegistrationOwner({
      port: 8000,
      spawnPid: 4242,
      healthPid: 4243,
      resolvePortOwner: async () => ownerResolution(4243),
      captureIdentity: async () => null
    });
    expect(result.ownerPid).toBe(4243);
    expect(result.ownerIdentity).toBeNull();
    expect(result.note).toContain("without adoption");
  });

  it("keeps the launch registration when the inventory cannot confirm the socket owner", async () => {
    const result = await adoptBackendRegistrationOwner({
      port: 8000,
      spawnPid: 4242,
      healthPid: 4243,
      resolvePortOwner: async () => null,
      captureIdentity: async () => null
    });
    expect(result.ownerPid).toBe(0);
    expect(result.note).toContain("could not confirm the socket owner");
  });

  it("stays silent when the inventory confirms the registered pid owns the socket", async () => {
    const result = await adoptBackendRegistrationOwner({
      port: 8000,
      spawnPid: 4242,
      healthPid: 4243,
      resolvePortOwner: async () => ownerResolution(4242),
      captureIdentity: async () => null
    });
    expect(result).toEqual({ ownerPid: 0, ownerIdentity: null, note: "" });
  });
});

describe("workbenchBackendEnv", () => {
  it("injects slot data home and shared operator config", () => {
    const env = workbenchBackendEnv({
      workspaceRoot: "C:/wt",
      port: 8011,
      dataHome: "C:/slots/ab/data",
      configHome: "C:/Users/op/Documents/Vibelution/config",
      controlPort: 8766,
      allowDirty: true,
      allowNonMain: true
    });
    expect(env.VIBELUTION_DATA_HOME).toBe("C:/slots/ab/data");
    expect(env.VIBELUTION_CONFIG_HOME).toBe("C:/Users/op/Documents/Vibelution/config");
    expect(env.VIBELUTION_LAUNCHER_PORT).toBe("8766");
    expect(env.VIBELUTION_ALLOW_DIRTY_LAUNCH).toBe("1");
  });
});

describe("writeLauncherStateFile", () => {
  it("publishes complete JSON without leaving a shared temp file", async () => {
    const dir = mkdtempSync(join(tmpdir(), "vibelution-workbench-state-"));
    try {
      const path = join(dir, "state.json");
      const sharedTempPath = `${path}.tmp`;
      writeFileSync(sharedTempPath, "sentinel", "utf8");
      await writeLauncherStateFile(path, { backendPort: 8011, phase: "steady" });

      expect(JSON.parse(readFileSync(path, "utf8"))).toEqual({
        backendPort: 8011,
        phase: "steady"
      });
      expect(readFileSync(sharedTempPath, "utf8")).toBe("sentinel");
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });
});

describe("clearWorkbenchLauncherRuntimeState", () => {
  it("removes both checkout and canonical launcher state after close", () => {
    const dir = mkdtempSync(join(tmpdir(), "vibelution-workbench-runtime-clear-"));
    const previousProjectsHome = process.env.VIBELUTION_PROJECTS_HOME;
    try {
      process.env.VIBELUTION_PROJECTS_HOME = join(dir, "projects");
      mkdirSync(join(dir, ".vibelution"), { recursive: true });
      writeFileSync(join(dir, ".vibelution", "project.json"), JSON.stringify({ projectId: "project-clear" }), "utf8");
      const runtimeDir = join(dir, ".runtime", "launcher");
      const canonicalRuntimeDir = join(resolveCanonicalRuntimeHome(dir) || "", "launcher");
      mkdirSync(runtimeDir, { recursive: true });
      mkdirSync(canonicalRuntimeDir, { recursive: true });
      const paths = [
        join(runtimeDir, "state.json"),
        join(runtimeDir, "ports.json"),
        join(canonicalRuntimeDir, "state.json"),
        join(canonicalRuntimeDir, "ports.json")
      ];
      writeFileSync(paths[0], JSON.stringify({ backendPid: 41, backendPort: 8012 }), "utf8");
      writeFileSync(paths[1], JSON.stringify({ backendPort: 8012 }), "utf8");
      writeFileSync(paths[2], JSON.stringify({ backendPid: 42, backendPort: 8012 }), "utf8");
      writeFileSync(paths[3], JSON.stringify({ backendPort: 8012 }), "utf8");

      expect(clearWorkbenchLauncherRuntimeState(dir)).toMatchObject({ cleared: true, removedCount: 4 });
      expect(paths.every((path) => !existsSync(path))).toBe(true);
    } finally {
      if (previousProjectsHome === undefined) {
        delete process.env.VIBELUTION_PROJECTS_HOME;
      } else {
        process.env.VIBELUTION_PROJECTS_HOME = previousProjectsHome;
      }
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it("clears main-line ports after a verified stop before writing closed state", async () => {
    const dir = mkdtempSync(join(tmpdir(), "vibelution-main-line-runtime-clear-"));
    const previousProjectsHome = process.env.VIBELUTION_PROJECTS_HOME;
    try {
      process.env.VIBELUTION_PROJECTS_HOME = join(dir, "projects");
      mkdirSync(join(dir, ".vibelution"), { recursive: true });
      writeFileSync(join(dir, ".vibelution", "project.json"), JSON.stringify({ projectId: "project-main-clear" }), "utf8");
      const runtimeDir = join(dir, ".runtime", "launcher");
      const canonicalRuntimeDir = join(resolveCanonicalRuntimeHome(dir) || "", "launcher");
      mkdirSync(runtimeDir, { recursive: true });
      mkdirSync(canonicalRuntimeDir, { recursive: true });
      const ports = [join(runtimeDir, "ports.json"), join(canonicalRuntimeDir, "ports.json")];
      ports.forEach((path) => writeFileSync(path, JSON.stringify({ backendPort: 8012 }), "utf8"));
      let written: Record<string, unknown> = {};

      const result = await executeMainLineWorkbench({
        workspaceRoot: dir,
        pythonPath: "C:/repo/.venv/Scripts/python.exe",
        operation: "stop",
        command: { commandId: "cmd_clear_ports", type: "close", operation: "stop", noBrowser: true },
        readState: () => ({ backendPort: 8012 }),
        writeState: (state) => {
          written = state;
        },
        listActiveWork: () => [],
        connect: async () => false,
        pidAlive: () => false,
      });

      expect(result).toMatchObject({ accepted: true, operation: "stop" });
      expect(ports.every((path) => !existsSync(path))).toBe(true);
      expect(written).toMatchObject({ observedState: "closed", backendPid: 0 });
    } finally {
      if (previousProjectsHome === undefined) {
        delete process.env.VIBELUTION_PROJECTS_HOME;
      } else {
        process.env.VIBELUTION_PROJECTS_HOME = previousProjectsHome;
      }
      rmSync(dir, { recursive: true, force: true });
    }
  });
});

describe("frontend build supervision", () => {
  it.skipIf(process.platform !== "win32")("routes release preparation through the shared Python builder", async () => {
    const runBridge = vi.fn(async (input) => {
      expect(input.pythonPath).toBe("C:/repo/.venv/Scripts/python.exe");
      expect(input.cwd).toBe("C:/repo");
      expect(input.args).toEqual([
        "C:\\repo\\scripts\\vibelution_desktop_entry.py",
        "--action",
        "ensure-frontend-build",
        "--workspace",
        "C:/repo",
        "--output",
        "json"
      ]);
      expect(input.mutation).toBe(true);
      return JSON.stringify({
        ok: true,
        skipped: false,
        rebuilt: true,
        buildKey: "build-key",
        release: "C:/repo/web/.vibelution-builds/release-build-key"
      });
    });

    await expect(ensureFrontendRelease({
      workspaceRoot: "C:/repo",
      pythonPath: "C:/repo/.venv/Scripts/python.exe",
      runBridge
    })).resolves.toEqual({
      skipped: false,
      rebuilt: true,
      buildKey: "build-key",
      release: "C:/repo/web/.vibelution-builds/release-build-key"
    });
    expect(runBridge).toHaveBeenCalledOnce();
  });

  it("fails fast when pythonPath is missing instead of serving an unverified frontend", async () => {
    await expect(defaultEnsureFrontend("C:/repo", { force: false })).rejects.toThrow(
      "pythonPath is required to verify the frontend build fingerprint"
    );
    await expect(defaultEnsureFrontend("C:/repo", { force: true }, "   ")).rejects.toThrow(
      "pythonPath is required to verify the frontend build fingerprint"
    );
  });
});

describe("runWorkbenchLifecycle", () => {
  function harness() {
    let spawned = false;
    const spawnImpl = vi.fn().mockImplementation((command: string, args: string[], options: Record<string, unknown>) => {
      spawned = true;
      expect(command.toLowerCase().endsWith("pythonw.exe") || command.includes("python")).toBe(true);
      expect(args[0]).toContain("web_workbench.py");
      expect(args).toEqual([
        args[0],
        ...workbenchBackendArgs({ host: "127.0.0.1", port: 8000 })
      ]);
      expect(options.windowsHide).toBe(true);
      expect(options.detached).toBe(true);
      expect(String(args)).not.toContain("vibelution_desktop_entry.py");
      expect(String(args)).not.toContain("lifecycle");
      return fakeBackendChild();
    });
    const written: Record<string, unknown>[] = [];
    return {
      spawnImpl,
      written,
      input: {
        workspaceRoot: "C:/repo",
        pythonPath: "C:/repo/.venv/Scripts/python.exe",
        operatorConfigPath: "C:/Users/op/config.toml",
        spawnImpl,
        fileExists: (path: string) => path.endsWith("pythonw.exe") || path.endsWith("index.html"),
        readState: () => ({ backendPid: 0, backendPort: 8000 }),
        writeState: (state: Record<string, unknown>) => {
          written.push(state);
        },
        listActiveWork: () => [],
        ensureFrontend: async () => undefined,
        connect: async () => spawned,
        fetchHealth: async () => ({
          status: 200,
          json: async () => ({ status: "ok", routesReady: true, pid: 4242, workspaceRoot: "C:/repo" })
        }),
        pidAlive: () => false,
        killPid: () => undefined,
        captureProcessIdentity: async ({ pid }) => ({
          pid,
          createTime: 1,
          executable: "C:/Python/python.exe"
        })
      }
    };
  }

  it.each(["missing", "rejected", "cancelled"])("retires the owned spawn when identity capture is %s", async (failure) => {
    const { input, written } = harness();
    let active = 1;
    let listening = false;
    const terminate = vi.fn(() => { active = 0; listening = false; return true; });
    const controller = new AbortController();
    __setWorkbenchJobNativeForTests({
      spawn: () => ({ pid: 4242, job: {} }), terminate,
      activeCount: () => active, close: () => undefined,
      drainStatus: () => ({ complete: active === 0, channels: [] })
    });
    try {
      await expect(runWorkbenchLifecycle({
        ...input, operation: "start", signal: controller.signal,
        spawnImpl: () => {
          spawnTrackedWorkbenchProcess("C:/repo", {
            executable: "pythonw.exe", arguments: [], cwd: "C:/repo", env: {}, stdoutPath: "out", stderrPath: "err"
          });
          listening = true;
          return fakeBackendChild();
        },
        connect: async () => listening,
        captureProcessIdentity: async () => {
          if (failure === "rejected") throw new Error("identity probe failed");
          if (failure === "cancelled") controller.abort(new Error("start cancelled"));
          return null;
        }
      })).rejects.toThrow(failure === "cancelled" ? "start cancelled"
        : failure === "rejected" ? "identity probe failed" : "identity could not be captured");
      // Cancellation frees the queue immediately; exact-spawn cleanup still
      // finishes independently and cannot publish into the successor's state.
      await vi.waitFor(() => expect(hasTrackedWorkbenchJob("C:/repo")).toBe(false));
      expect(terminate).toHaveBeenCalledOnce();
      expect(hasTrackedWorkbenchJob("C:/repo")).toBe(false);
      if (failure === "cancelled") expect(written).toEqual([]);
      else expect(written.at(-1)).toMatchObject({ backendPid: 0, spawnPid: 0, lastReason: "electron_main_start_failed_retired" });
    } finally {
      __setWorkbenchJobNativeForTests(undefined);
    }
  });

  it("retains a failed startup registration when cleanup cannot be verified", async () => {
    const { input, written } = harness();
    const killPid = vi.fn(() => { throw new Error("owned cleanup failed"); });
    await expect(runWorkbenchLifecycle({
      ...input, operation: "start", captureProcessIdentity: async () => null, killPid
    })).rejects.toThrow("process tree remains registered");
    expect(killPid).toHaveBeenCalledWith(4242);
    expect(written.at(-1)).toMatchObject({ backendPid: 4242, lastReason: "electron_main_start_retirement_pending" });
  });

  it("spawns pythonw web_workbench.py instead of the lifecycle CLI", async () => {
    const { spawnImpl, input, written } = harness();
    const result = await runWorkbenchLifecycle({
      ...input,
      operation: "start"
    });
    expect(result.accepted).toBe(true);
    expect(result.operation).toBe("start");
    expect(spawnImpl).toHaveBeenCalledTimes(1);
    expect(written.at(-1)).toMatchObject({
      backendPid: 4242,
      backendPort: 8000,
      lastSource: "electron_main"
    });
  });

  it("starts on a relocated port without waiting for a foreign preferred port", async () => {
    let spawned = false;
    const written: Record<string, unknown>[] = [];
    const spawnImpl = vi.fn((command: string, args: string[]) => {
      expect(command.toLowerCase()).toContain("python");
      expect(args).toContain("8001");
      spawned = true;
      return fakeBackendChild(4242);
    });
    const result = await executeMainLineWorkbench({
      workspaceRoot: "C:/repo",
      pythonPath: "C:/repo/.venv/Scripts/python.exe",
      operation: "start",
      command: { commandId: "cmd_foreign_port", type: "open", operation: "start", noBrowser: true },
      readState: () => ({ backendPort: 8000 }),
      writeState: (state) => written.push(state),
      ensureFrontend: async () => undefined,
      connect: async (port) => port === 8000 || (port === 8001 && spawned),
      fetchHealth: async (url) => {
        const port = Number(new URL(url).port);
        return {
          status: 200,
          json: async () => port === 8000
            ? { status: "ok", routesReady: true, pid: 99, workspaceRoot: "D:/other" }
            : { status: "ok", routesReady: true, pid: 4242, workspaceRoot: "C:/repo" }
        };
      },
      pidAlive: () => false,
      spawnImpl,
      fileExists: (path) => path.endsWith("pythonw.exe"),
      captureProcessIdentity: async ({ pid }) => ({
        pid,
        createTime: 1,
        executable: "C:/Python/pythonw.exe"
      })
    });

    expect(result).toMatchObject({ accepted: true, operation: "start" });
    expect(spawnImpl).toHaveBeenCalledOnce();
    expect(written.at(-1)).toMatchObject({
      backendPort: 8001,
      port: 8001,
      portRelocationNote: expect.stringContaining("another Vibelution project")
    });
  });

  it("reclaims a health-verified orphan backend before starting a replacement", async () => {
    let orphanListening = true;
    let spawned = false;
    const orphanIdentity = { pid: 3020, createTime: 11, executable: "C:/Python/pythonw.exe" };
    const spawnedIdentity = { pid: 4242, createTime: 12, executable: "C:/Python/pythonw.exe" };
    const captureProcessIdentity = vi.fn(async ({ pid }: { pid: number }) =>
      pid === orphanIdentity.pid ? orphanIdentity : spawnedIdentity
    );
    const terminateProcessTree = vi.fn(async (pid: number, identity?: typeof orphanIdentity) => {
      if (pid === orphanIdentity.pid) {
        expect(identity).toEqual(orphanIdentity);
        orphanListening = false;
      }
      return true;
    });
    const spawnImpl = vi.fn(() => {
      spawned = true;
      return fakeBackendChild(spawnedIdentity.pid);
    });

    const result = await executeMainLineWorkbench({
      workspaceRoot: "C:/repo",
      pythonPath: "C:/repo/.venv/Scripts/python.exe",
      operation: "start",
      command: { commandId: "cmd_orphan_recovery", type: "open", operation: "start", noBrowser: true },
      readState: () => ({ backendPid: 6712, backendPort: 8000 }),
      writeState: () => undefined,
      ensureFrontend: async () => undefined,
      connect: async () => orphanListening || spawned,
      fetchHealth: async () => ({
        status: 200,
        json: async () => spawned
          ? { status: "ok", routesReady: true, pid: spawnedIdentity.pid, workspaceRoot: "C:/repo" }
          : { status: "ok", routesReady: true, pid: orphanIdentity.pid, workspaceRoot: "C:/repo" }
      }),
      pidAlive: (pid) => pid === orphanIdentity.pid,
      terminateProcessTree,
      gracefulShutdown: async () => ({ requested: false, completed: false, reason: "orphan does not accept shutdown" }),
      spawnImpl,
      fileExists: (path) => path.endsWith("pythonw.exe"),
      captureProcessIdentity
    });

    expect(result).toMatchObject({ accepted: true, operation: "start" });
    expect(captureProcessIdentity).toHaveBeenCalledWith(expect.objectContaining({ pid: orphanIdentity.pid }));
    expect(terminateProcessTree).toHaveBeenCalledWith(orphanIdentity.pid, orphanIdentity);
    expect(spawnImpl).toHaveBeenCalledOnce();
  });

  it("re-registers the real socket owner when health proves a pythonw stub delegation", async () => {
    const { input, written } = harness();
    const stubIdentity = { pid: 4242, createTime: 1, executable: "C:/repo/.venv/Scripts/pythonw.exe" };
    const ownerIdentity = { pid: 4243, createTime: 20, executable: "C:/Programs/Python/Python312/pythonw.exe" };
    const result = await runWorkbenchLifecycle({
      ...input,
      operation: "start",
      fetchHealth: async () => ({
        status: 200,
        json: async () => ({ status: "ok", shellReady: true, routesReady: true, pid: 4243, workspaceRoot: "C:/repo" })
      }),
      resolvePortOwner: async () => ({
        pid: 4243,
        kind: "managed_workbench_backend",
        alive: true,
        trusted: true,
        residual: false,
        conflict: false
      }),
      captureProcessIdentity: async ({ pid }) => (pid === 4243 ? ownerIdentity : stubIdentity)
    });

    expect(result).toMatchObject({ accepted: true, operation: "start" });
    // The stub pid stays registered as the launch handle (job/tree retirement
    // authority) while backendPid carries the verified socket owner so stop
    // and graceful shutdown target the real server.
    expect(written.at(-1)).toMatchObject({
      backendPid: 4243,
      backendCreateTime: 20,
      backendExecutable: ownerIdentity.executable,
      backendLaunchPid: 4242,
      backendLaunchCreateTime: 1,
      backendLaunchExecutable: stubIdentity.executable,
      spawnPid: 4242,
      spawnCreateTime: 1,
      spawnExecutable: stubIdentity.executable,
      lifecycleWarning: expect.stringContaining("adopted the verified socket owner pid 4243")
    });
  });

  it("keeps the spawn registration when the inventory confirms the spawn pid owns the port", async () => {
    const { input, written } = harness();
    const result = await runWorkbenchLifecycle({
      ...input,
      operation: "start",
      resolvePortOwner: async () => ({
        pid: 4242,
        kind: "managed_workbench_backend",
        alive: true,
        trusted: true,
        residual: false,
        conflict: false
      })
    });

    expect(result).toMatchObject({ accepted: true, operation: "start" });
    expect(written.at(-1)).toMatchObject({ backendPid: 4242, backendLaunchPid: 4242, spawnPid: 4242 });
  });

  it("rejects a live unverified browser handle before graceful backend shutdown", async () => {
    const gracefulShutdown = vi.fn(async () => ({
      requested: true,
      completed: true,
      status: 202,
      reason: "closed"
    }));
    const terminateProcessTree = vi.fn(async () => true);
    let written: Record<string, unknown> = {};
    await expect(executeMainLineWorkbench({
      workspaceRoot: "C:/repo",
      pythonPath: "C:/repo/.venv/Scripts/python.exe",
      operation: "start",
      command: { commandId: "cmd_unverified_browser", type: "open", operation: "start", noBrowser: true },
      readState: () => ({
        backendPid: 51,
        backendPort: 8000,
        backendCreateTime: 1,
        backendExecutable: "C:/Python/python.exe",
        browserWindowPid: 9911
      }),
      writeState: (state) => {
        written = state;
      },
      ensureFrontend: async () => undefined,
      connect: async () => true,
      fetchHealth: async () => ({
        status: 200,
        json: async () => ({ status: "ok", routesReady: true, pid: 51, workspaceRoot: "C:/repo" })
      }),
      pidAlive: (pid) => pid === 51 || pid === 9911,
      // Identity capture cannot establish the handle's owner, so the handle
      // keeps the conservative refusal instead of being falsified.
      captureProcessIdentity: async () => null,
      terminateProcessTree,
      gracefulShutdown
    })).rejects.toThrow("unverified browser/window handles");

    expect(gracefulShutdown).not.toHaveBeenCalled();
    expect(terminateProcessTree).not.toHaveBeenCalled();
    expect(written).toMatchObject({
      backendPid: 51,
      browserWindowPid: 9911,
      observedState: "failed"
    });
  });

  it("clears a stale browser window handle whose pid has exited and starts", async () => {
    const { spawnImpl, input, written } = harness();
    const result = await executeMainLineWorkbench({
      ...input,
      operation: "start",
      command: { commandId: "cmd_dead_browser_handle", type: "open", operation: "start", noBrowser: true },
      readState: () => ({ backendPid: 0, backendPort: 8000, browserWindowPid: 9911 }),
      pidAlive: () => false
    });
    expect(result.accepted).toBe(true);
    expect(spawnImpl).toHaveBeenCalledOnce();
    expect(written.at(-1)).toMatchObject({
      observedState: "open",
      browserWindowPid: 0,
      lifecycleWarning: expect.stringContaining("9911")
    });
  });

  it("clears a browser window handle whose pid was reused by a foreign process and starts", async () => {
    const { spawnImpl, input, written } = harness();
    const result = await executeMainLineWorkbench({
      ...input,
      operation: "start",
      command: { commandId: "cmd_reused_browser_handle", type: "open", operation: "start", noBrowser: true },
      readState: () => ({ backendPid: 0, backendPort: 8000, browserWindowPid: 9911 }),
      pidAlive: (pid) => pid === 9911,
      captureProcessIdentity: async ({ pid }) => ({
        pid,
        createTime: 1,
        executable: "C:/Windows/System32/notepad.exe"
      })
    });
    expect(result.accepted).toBe(true);
    expect(spawnImpl).toHaveBeenCalledOnce();
    expect(written.at(-1)).toMatchObject({
      observedState: "open",
      browserWindowPid: 0,
      lifecycleWarning: expect.stringContaining("notepad.exe")
    });
  });

  it("keeps refusing to start while a genuine managed-browser pid holds the handle", async () => {
    const { spawnImpl, input } = harness();
    await expect(executeMainLineWorkbench({
      ...input,
      operation: "start",
      command: { commandId: "cmd_live_browser_handle", type: "open", operation: "start", noBrowser: true },
      readState: () => ({ backendPid: 0, backendPort: 8000, browserWindowPid: 9911 }),
      pidAlive: (pid) => pid === 9911,
      captureProcessIdentity: async ({ pid }) => ({
        pid,
        createTime: 1,
        executable: "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"
      })
    })).rejects.toThrow("unverified browser/window handles");
    expect(spawnImpl).not.toHaveBeenCalled();
  });

  it("starts when a stale dead Runtime Manager PID has no identity", async () => {
    const { spawnImpl, input, written } = harness();
    const result = await executeMainLineWorkbench({
      ...input,
      operation: "start",
      command: { commandId: "cmd_stale_daemon", type: "open", operation: "start", noBrowser: true },
      readDaemonPid: () => 7788,
      readDaemonIdentity: () => null,
      pidAlive: () => false,
    });
    expect(result.accepted).toBe(true);
    expect(spawnImpl).toHaveBeenCalledOnce();
    expect(written.at(-1)).toMatchObject({
      observedState: "open",
      lifecycleWarning: expect.stringContaining("7788"),
    });
  });

  it("reconciles a dead backend handle before start instead of invoking the tree terminator", async () => {
    const { spawnImpl, input, written } = harness();
    const terminateProcessTree = vi.fn(async () => false);
    let listening = false;
    const wrappedSpawn = vi.fn((...args: Parameters<typeof spawnImpl>) => {
      listening = true;
      return spawnImpl(...args);
    });
    const result = await executeMainLineWorkbench({
      ...input,
      operation: "start",
      command: { commandId: "cmd_reconcile_dead_backend", type: "open", operation: "start", noBrowser: true },
      spawnImpl: wrappedSpawn,
      readState: () => ({
        backendPid: 51,
        backendLaunchPid: 51,
        spawnPid: 51,
        backendPort: 8000,
        backendCreateTime: 123,
        backendExecutable: "C:/Python/python.exe",
        backendLaunchCreateTime: 123,
        backendLaunchExecutable: "C:/Python/python.exe",
        spawnCreateTime: 123,
        spawnExecutable: "C:/Python/python.exe"
      }),
      pidAlive: () => false,
      connect: async () => listening,
      terminateProcessTree
    });
    expect(result.accepted).toBe(true);
    expect(spawnImpl).toHaveBeenCalledOnce();
    expect(terminateProcessTree).not.toHaveBeenCalled();
    expect(written.at(-1)).toMatchObject({
      observedState: "open",
      lifecycleWarning: expect.stringContaining("reconciled 1 dead registered handle")
    });
  });

  function registeredRestartHarness() {
    const base = harness();
    const alive = new Set([51, 52]);
    const state: Record<string, unknown> = {
      backendPid: 51, backendLaunchPid: 52, spawnPid: 52, backendPort: 8000,
      backendCreateTime: 1, backendExecutable: "C:/Python/pythonw.exe",
      backendLaunchCreateTime: 2, backendLaunchExecutable: "C:/repo/.venv/Scripts/pythonw.exe",
      spawnCreateTime: 2, spawnExecutable: "C:/repo/.venv/Scripts/pythonw.exe"
    };
    let spawned = false;
    const spawnImpl = vi.fn((...args: Parameters<typeof base.spawnImpl>) => {
      spawned = true;
      return base.spawnImpl(...args);
    });
    const terminateProcessTree = vi.fn(async () => false);
    const gracefulShutdown = vi.fn(async () => {
      alive.clear();
      return { requested: true, completed: true, status: 202, reason: "closed" };
    });
    const input: Parameters<typeof executeMainLineWorkbench>[0] = {
      ...base.input,
      operation: "restart",
      interruptActiveWork: true,
      command: { commandId: "cmd_registered_restart", type: "restart", operation: "restart", noBrowser: true },
      readState: () => state,
      spawnImpl,
      pidAlive: (pid) => alive.has(pid),
      connect: async () => alive.has(51) || spawned,
      fetchHealth: async () => ({
        status: 200,
        json: async () => ({ status: "ok", routesReady: true, pid: alive.has(51) ? 51 : 4242, workspaceRoot: "C:/repo" })
      }),
      gracefulShutdown,
      terminateProcessTree
    };
    return { input, state, alive, spawnImpl, terminateProcessTree, gracefulShutdown, written: base.written };
  }

  it("does not re-retire distinct backend and launch-wrapper handles after graceful restart", async () => {
    const { input, spawnImpl, terminateProcessTree, written } = registeredRestartHarness();
    const result = await executeMainLineWorkbench(input);
    expect(result.accepted).toBe(true);
    expect(spawnImpl).toHaveBeenCalledOnce();
    expect(terminateProcessTree).not.toHaveBeenCalled();
    expect(written.at(-1)).toMatchObject({
      backendPid: 4242,
      lifecycleWarning: expect.stringContaining("reconciled 2 dead registered handle(s) after port 8000 was released")
    });
    expect(written.at(-1)?.lifecycleWarning).not.toContain("still listening");
  });

  it.each(["live", "missing identity"] as const)("keeps a %s launch wrapper on the verified retirement path", async (scene) => {
    const { input, state, alive, spawnImpl, terminateProcessTree, written } = registeredRestartHarness();
    if (scene === "live") {
      input.gracefulShutdown = async () => {
        alive.delete(51);
        return { requested: true, completed: true, status: 202, reason: "backend closed" };
      };
    } else {
      delete state.backendLaunchCreateTime;
      delete state.spawnCreateTime;
    }
    expect((await executeMainLineWorkbench(input)).accepted).toBe(true);
    expect(terminateProcessTree).toHaveBeenCalledOnce();
    expect(terminateProcessTree).toHaveBeenCalledWith(...(scene === "live"
      ? [52, expect.objectContaining({ pid: 52, createTime: 2 })]
      : [52]));
    expect(spawnImpl).toHaveBeenCalledOnce();
    expect(written.at(-1)?.lifecycleWarning).toContain("registered handle retirement stayed unverified");
  });

  it("retains dead restart handles when their original port is occupied again", async () => {
    const { input, alive, spawnImpl, terminateProcessTree, written } = registeredRestartHarness();
    let releasedProbes = 0;
    // Reclaim and the resolver each see the released port; it is rebound before
    // the subsequent dead-handle reconciliation can release registrations.
    input.connect = async () => alive.has(51) || ++releasedProbes >= 3;
    await expect(executeMainLineWorkbench(input)).rejects.toThrow("Failed to verify retirement of owned process tree 52");
    expect(terminateProcessTree).toHaveBeenCalledWith(52, expect.objectContaining({ pid: 52 }));
    expect(spawnImpl).not.toHaveBeenCalled();
    expect(written.at(-1)).toMatchObject({ backendPid: 51, backendLaunchPid: 52, spawnPid: 52, observedState: "failed" });
  });

  it("does not release historical handles using a relocated free port", async () => {
    const { input, alive, terminateProcessTree, written } = registeredRestartHarness();
    alive.clear();
    let spawned = false;
    const spawnImpl = vi.fn(() => {
      spawned = true;
      return fakeBackendChild();
    });
    input.interruptActiveWork = false;
    input.spawnImpl = spawnImpl;
    input.connect = async (port) => port === 8000 || spawned;
    input.fetchHealth = async (url) => ({
      status: 200,
      json: async () => ({ status: "ok", routesReady: true, pid: 4242, workspaceRoot: url.includes(":8000/") ? "C:/other" : "C:/repo" })
    });
    expect((await executeMainLineWorkbench(input)).accepted).toBe(true);
    expect(terminateProcessTree).toHaveBeenCalledWith(52, expect.objectContaining({ pid: 52 }));
    expect(spawnImpl).toHaveBeenCalledOnce();
    expect(written.at(-1)).toMatchObject({ backendPort: 8001 });
    expect(written.at(-1)?.lifecycleWarning).not.toContain("reconciled");
  });

  it("does not restore post-reclaim handles when a later retirement check fails", async () => {
    const { input, spawnImpl, written } = registeredRestartHarness();
    input.readDaemonPid = () => 77;
    input.readDaemonIdentity = () => ({ pid: 77, createTime: 3, executable: "C:/Python/pythonw.exe" });
    let closed = false;
    input.gracefulShutdown = async () => {
      closed = true;
      return { requested: true, completed: true, status: 202, reason: "closed" };
    };
    input.pidAlive = (pid) => pid === 77 || (!closed && (pid === 51 || pid === 52));
    // Keep the failure fatal through the unchanged free-port fallback check.
    let retirementFailed = false;
    input.terminateProcessTree = async () => {
      retirementFailed = true;
      throw new Error("daemon retirement failed");
    };
    input.connect = async () => !closed || retirementFailed;
    await expect(executeMainLineWorkbench(input)).rejects.toThrow("daemon retirement failed");
    expect(spawnImpl).not.toHaveBeenCalled();
    expect(written.at(-1)).toMatchObject({
      observedState: "failed", backendPid: 0, backendLaunchPid: 0, spawnPid: 0,
      backendCreateTime: 0, backendExecutable: "", backendLaunchCreateTime: 0,
      backendLaunchExecutable: "", spawnCreateTime: 0, spawnExecutable: ""
    });
  });

  it("keeps the user pause confirmation gate before reconciling newly dead restart handles", async () => {
    const { input, spawnImpl, terminateProcessTree, gracefulShutdown, written } = registeredRestartHarness();
    let probes = 0;
    // The old listener disappears between initial reconciliation and port
    // resolution, without this restart receiving a saved-pause acknowledgement.
    input.connect = async () => ++probes === 1;
    input.pidAlive = () => false;
    await expect(executeMainLineWorkbench(input)).rejects.toThrow("explicit user restart shutdown was not confirmed");
    expect(gracefulShutdown).not.toHaveBeenCalled();
    expect(terminateProcessTree).not.toHaveBeenCalled();
    expect(spawnImpl).not.toHaveBeenCalled();
    expect(written.at(-1)).toMatchObject({ backendPid: 51, backendLaunchPid: 52, spawnPid: 52 });
  });

  it("restarts despite a pid-reused registered handle while the backend port is free", async () => {
    const { spawnImpl, input, written } = harness();
    let listening = false;
    const wrappedSpawn = vi.fn((...args: Parameters<typeof spawnImpl>) => {
      listening = true;
      return spawnImpl(...args);
    });
    const terminateProcessTree = vi.fn(async () => false);
    const result = await executeMainLineWorkbench({
      ...input,
      operation: "restart",
      command: { commandId: "cmd_pid_reuse_restart", type: "restart", operation: "restart", noBrowser: true },
      spawnImpl: wrappedSpawn,
      readState: () => ({
        backendPid: 51,
        backendLaunchPid: 51,
        spawnPid: 51,
        backendPort: 8000,
        backendCreateTime: 123,
        backendExecutable: "C:/Python/python.exe",
        backendLaunchCreateTime: 123,
        backendLaunchExecutable: "C:/Python/python.exe",
        spawnCreateTime: 123,
        spawnExecutable: "C:/Python/python.exe"
      }),
      pidAlive: (pid) => pid === 51,
      connect: async () => listening,
      terminateProcessTree
    });
    expect(result.accepted).toBe(true);
    expect(spawnImpl).toHaveBeenCalledOnce();
    expect(terminateProcessTree).toHaveBeenCalledWith(51, expect.objectContaining({ pid: 51 }));
    expect(written.at(-1)).toMatchObject({
      observedState: "open",
      lifecycleWarning: expect.stringContaining("registered handle retirement stayed unverified while port 8000 was released")
    });
  });

  it("still refuses to start when retirement fails while the port is held again", async () => {
    const { spawnImpl, input, written } = harness();
    let retireAttempted = false;
    const terminateProcessTree = vi.fn(async () => {
      retireAttempted = true;
      return false;
    });
    await expect(executeMainLineWorkbench({
      ...input,
      operation: "restart",
      command: { commandId: "cmd_retire_fail_port_held", type: "restart", operation: "restart", noBrowser: true },
      readState: () => ({
        backendPid: 51,
        backendLaunchPid: 51,
        spawnPid: 51,
        backendPort: 8000,
        backendCreateTime: 123,
        backendExecutable: "C:/Python/python.exe",
        backendLaunchCreateTime: 123,
        backendLaunchExecutable: "C:/Python/python.exe",
        spawnCreateTime: 123,
        spawnExecutable: "C:/Python/python.exe"
      }),
      pidAlive: (pid) => pid === 51,
      connect: async (port) => port === 8000 && retireAttempted,
      terminateProcessTree
    })).rejects.toThrow("Failed to verify retirement of owned process tree 51");
    expect(spawnImpl).not.toHaveBeenCalled();
    expect(written.at(-1)).toMatchObject({ observedState: "failed" });
  });

  it("does not re-persist reconciled backend handles when a later start preflight fails", async () => {
    const { spawnImpl, input } = harness();
    let written: Record<string, unknown> = {};
    await expect(executeMainLineWorkbench({
      ...input,
      operation: "start",
      command: { commandId: "cmd_reconcile_then_fail", type: "open", operation: "start", noBrowser: true },
      spawnImpl,
      readState: () => ({
        backendPid: 51,
        backendLaunchPid: 51,
        spawnPid: 51,
        backendPort: 8000,
        backendCreateTime: 123,
        backendExecutable: "C:/Python/python.exe",
        backendLaunchCreateTime: 123,
        backendLaunchExecutable: "C:/Python/python.exe",
        spawnCreateTime: 123,
        spawnExecutable: "C:/Python/python.exe",
        browserWindowPid: 9911
      }),
      writeState: (state) => {
        written = state;
      },
      connect: async () => false,
      pidAlive: (pid) => pid === 9911,
      // A live Edge-family pid keeps the conservative unverified-handle refusal.
      captureProcessIdentity: async ({ pid }) => ({
        pid,
        createTime: 1,
        executable: "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"
      })
    })).rejects.toThrow("unverified browser/window handles");
    expect(spawnImpl).not.toHaveBeenCalled();
    expect(written).toMatchObject({
      desiredState: "closed",
      observedState: "failed",
      backendPid: 0,
      backendLaunchPid: 0,
      spawnPid: 0,
      backendCreateTime: 0,
      backendExecutable: "",
      backendLaunchCreateTime: 0,
      backendLaunchExecutable: "",
      spawnCreateTime: 0,
      spawnExecutable: "",
      browserWindowPid: 9911
    });
  });

  it("persists a visible failure when an unverified Runtime Manager PID is still live", async () => {
    const { spawnImpl, input, written } = harness();
    await expect(executeMainLineWorkbench({
      ...input,
      operation: "start",
      command: { commandId: "cmd_live_unverified_daemon", type: "open", operation: "start", noBrowser: true },
      readDaemonPid: () => 7788,
      readDaemonIdentity: () => null,
      pidAlive: (pid) => pid === 7788,
      captureProcessIdentity: async () => null,
    })).rejects.toThrow("Runtime Manager daemon pid 7788 is live but has no verifiable identity");
    expect(spawnImpl).not.toHaveBeenCalled();
    expect(written.at(-1)).toMatchObject({
      desiredState: "closed",
      observedState: "failed",
      phase: "failed",
      lifecycleWarning: expect.stringContaining("7788"),
      lastReason: "electron_main_start_preflight_failed",
    });
  });

  it("clears a stale failureMessage when a start settles steady", async () => {
    const { input, written } = harness();
    const result = await executeMainLineWorkbench({
      ...input,
      operation: "start",
      command: { commandId: "cmd_clear_failure_start", type: "open", operation: "start", noBrowser: true },
      readState: () => ({
        backendPort: 8000,
        phase: "failed",
        failureMessage: "RuntimeError: Unsupported launcher action: status"
      })
    });
    expect(result.accepted).toBe(true);
    expect(written.at(-1)).toMatchObject({
      phase: "steady",
      failureMessage: "",
      backendPid: 4242
    });
  });

  it("clears a stale failureMessage when a verified stop settles closed", async () => {
    const { input, written } = harness();
    const result = await executeMainLineWorkbench({
      ...input,
      operation: "stop",
      command: { commandId: "cmd_clear_failure_stop", type: "close", operation: "stop", noBrowser: true },
      readState: () => ({
        backendPort: 8000,
        phase: "failed",
        failureMessage: "backend retirement remains unverified: graceful shutdown timed out"
      }),
      connect: async () => false,
      pidAlive: () => false
    });
    expect(result.accepted).toBe(true);
    expect(written.at(-1)).toMatchObject({
      desiredState: "closed",
      observedState: "closed",
      phase: "steady",
      failureMessage: ""
    });
  });

  it("does not persist a preflight failure when a newer intent supersedes the command", async () => {
    const { spawnImpl, input, written } = harness();
    const controller = new AbortController();
    await expect(executeMainLineWorkbench({
      ...input,
      operation: "restart",
      command: { commandId: "cmd_superseded_restart", type: "restart", operation: "restart", noBrowser: true },
      signal: controller.signal,
      ensureFrontend: async () => {
        // A newer intent aborts this lease mid-flight, exactly like
        // launcherLifecycleSupervisor.beginIntent does.
        controller.abort(new Error("launcher lifecycle intent superseded for main"));
        controller.signal.throwIfAborted();
      }
    })).rejects.toThrow("launcher lifecycle intent superseded for main");
    expect(spawnImpl).not.toHaveBeenCalled();
    expect(written).toEqual([]);
  });

  it("coalesces a 1s restart storm into one backend spawn", async () => {
    const { spawnImpl, input } = harness();
    const queue = createMainLineCommandQueue();
    const results = await Promise.all(
      Array.from({ length: 10 }, () =>
        runWorkbenchLifecycle({
          ...input,
          operation: "restart",
          queue
        })
      )
    );
    expect(spawnImpl).toHaveBeenCalledTimes(1);
    expect(new Set(results.map((result) => result.commandId)).size).toBe(1);
    expect(results.every((result) => result.accepted)).toBe(true);
  });

  it("surfaces active-work blocks as structured results without spawning", async () => {
    const { spawnImpl, input } = harness();
    const result = await runWorkbenchLifecycle({
      ...input,
      operation: "stop",
      listActiveWork: () => [{ kind: "chat_turn", runId: "run-1", status: "running", sessionId: "s1" }]
    });
    expect(result).toMatchObject({
      accepted: false,
      code: "active_work_blocked",
      message: ACTIVE_WORK_BLOCK_MESSAGE_STOP
    });
    expect(spawnImpl).not.toHaveBeenCalled();
  });

  it("lets force-stop retire registered handles even when work is active", async () => {
    const killed: number[] = [];
    const alive = new Set([77, 76]);
    const { spawnImpl, input } = harness();
    const result = await runWorkbenchLifecycle({
      ...input,
      operation: "force-stop",
      readState: () => ({ backendPid: 77, backendLaunchPid: 76, backendPort: 8000 }),
      listActiveWork: () => [{ kind: "chat_turn", runId: "run-1", status: "running", sessionId: "s1" }],
      pidAlive: (pid) => alive.has(pid),
      killPid: (pid) => {
        killed.push(pid);
        alive.delete(pid);
      },
      connect: async () => false
    });
    expect(result.accepted).toBe(true);
    expect(spawnImpl).not.toHaveBeenCalled();
    expect(killed).toEqual([77, 76]);
  });

  it("blocks shutdown before retiring handles when work is active", async () => {
    const killed: number[] = [];
    const { signal } = new AbortController();
    const listActiveWork = vi.fn(async () => [{ kind: "chat_turn", runId: "run-1", status: "running", sessionId: "s1" }]);
    const result = await executeMainLineWorkbench({
      workspaceRoot: "C:/repo",
      pythonPath: "C:/repo/.venv/Scripts/python.exe",
      operation: "shutdown",
      command: { commandId: "cmd_shutdown", type: "close", operation: "shutdown", noBrowser: true },
      readState: () => ({ backendPid: 51, backendPort: 8000 }),
      writeState: () => undefined,
      listActiveWork, signal,
      pidAlive: () => true,
      killPid: (pid) => killed.push(pid),
    });
    expect(result).toMatchObject({
      accepted: false,
      code: "active_work_blocked",
      message: ACTIVE_WORK_BLOCK_MESSAGE_STOP
    });
    expect(killed).toEqual([]);
    expect(listActiveWork).toHaveBeenCalledExactlyOnceWith(signal);
  });

  it.each([
    { operation: "shutdown", interruptActiveWork: false },
    { operation: "restart", interruptActiveWork: false },
    { operation: "restart", interruptActiveWork: true },
    { operation: "rebuild-and-start", interruptActiveWork: false }
  ] as const)("carries the recoverable owner proof to the $operation finalizer (interrupt=$interruptActiveWork)", async ({ operation, interruptActiveWork }) => {
    const workspaceRoot = mkdtempSync(join(tmpdir(), "vibelution-recoverable-owner-"));
    try {
      const { input, spawnImpl } = harness();
      const settle = vi.fn();
      const proof = [{ runId: "recover-on-startup", ownerPid: 1234, ownerCreateTime: 456.78 }];
      const observe = vi.fn(async () => ({ activeWorkRuns: [], recoverableChatTurnOwners: proof }));
      const readState = vi.fn(input.readState);
      const result = await executeMainLineWorkbench({
        ...input,
        workspaceRoot,
        operation,
        interruptActiveWork,
        command: { commandId: "cmd_owner_proof", type: operation === "shutdown" ? "close" : "restart", operation, noBrowser: true },
        listActiveWork: observe,
        readState,
        fetchHealth: async () => ({ status: 200, json: async () => ({ status: "ok", routesReady: true, pid: 4242, workspaceRoot }) }),
        settleActiveWorkOnStop: settle
      });

      expect(result).toMatchObject({ accepted: true });
      expect(settle).toHaveBeenCalledExactlyOnceWith(workspaceRoot, proof);
      expect(observe.mock.invocationCallOrder[0]).toBeLessThan(readState.mock.invocationCallOrder[0]);
      if (operation !== "shutdown") {
        expect(settle.mock.invocationCallOrder[0]).toBeLessThan(spawnImpl.mock.invocationCallOrder[0]);
      } else expect(spawnImpl).not.toHaveBeenCalled();
    } finally {
      rmSync(workspaceRoot, { recursive: true, force: true });
    }
  });

  it("keeps registered backend handles when HTTP shutdown reports active work", async () => {
    const terminateProcessTree = vi.fn(async () => false);
    let written: Record<string, unknown> = {};
    const result = await executeMainLineWorkbench({
      workspaceRoot: "C:/repo",
      pythonPath: "C:/repo/.venv/Scripts/python.exe",
      operation: "shutdown",
      command: { commandId: "cmd_shutdown_http_active", type: "close", operation: "shutdown", noBrowser: true },
      readState: () => ({
        backendPid: 51,
        backendLaunchPid: 51,
        spawnPid: 51,
        backendPort: 8000,
        backendCreateTime: 1,
        backendExecutable: "C:/Python/python.exe",
        backendLaunchCreateTime: 1,
        backendLaunchExecutable: "C:/Python/python.exe",
        spawnCreateTime: 1,
        spawnExecutable: "C:/Python/python.exe"
      }),
      writeState: (state) => {
        written = state;
      },
      listActiveWork: () => [],
      connect: async () => true,
      fetchHealth: async () => ({
        status: 200,
        json: async () => ({ status: "ok", routesReady: true, pid: 51, workspaceRoot: "C:/repo" })
      }),
      pidAlive: () => true,
      terminateProcessTree,
      gracefulShutdown: async () => ({
        requested: false,
        completed: false,
        status: 409,
        reason: "backend refused graceful shutdown because active work is running"
      })
    });

    expect(result).toMatchObject({ accepted: false, code: "active_work_blocked" });
    expect(result.message).toContain("active work");
    expect(terminateProcessTree).not.toHaveBeenCalled();
    expect(written).toMatchObject({
      backendPid: 51,
      backendLaunchPid: 51,
      spawnPid: 51,
      observedState: "failed"
    });
  });

  it("allows an explicit force-stop to retire a backend after HTTP active-work refusal", async () => {
    const alive = new Set([51]);
    const terminateProcessTree = vi.fn(async (pid: number) => {
      alive.delete(pid);
      return true;
    });
    const result = await executeMainLineWorkbench({
      workspaceRoot: "C:/repo",
      pythonPath: "C:/repo/.venv/Scripts/python.exe",
      operation: "force-stop",
      command: { commandId: "cmd_force_http_active", type: "close", operation: "force-stop", noBrowser: true },
      readState: () => ({
        backendPid: 51,
        backendLaunchPid: 51,
        spawnPid: 51,
        backendPort: 8000,
        backendCreateTime: 1,
        backendExecutable: "C:/Python/python.exe",
        backendLaunchCreateTime: 1,
        backendLaunchExecutable: "C:/Python/python.exe",
        spawnCreateTime: 1,
        spawnExecutable: "C:/Python/python.exe"
      }),
      writeState: () => undefined,
      connect: async () => alive.has(51),
      fetchHealth: async () => ({
        status: 200,
        json: async () => ({ status: "ok", routesReady: true, pid: 51, workspaceRoot: "C:/repo" })
      }),
      pidAlive: (pid) => alive.has(pid),
      terminateProcessTree,
      gracefulShutdown: async () => ({
        requested: false,
        completed: false,
        status: 409,
        reason: "backend refused graceful shutdown because active work is running"
      })
    });

    expect(result).toMatchObject({ accepted: true, operation: "force-stop" });
    expect(terminateProcessTree).toHaveBeenCalledWith(51, expect.objectContaining({ pid: 51 }));
    expect(alive.has(51)).toBe(false);
  });

  it("does not re-retire launch-wrapper handles after graceful backend shutdown", async () => {
    const alive = new Set([51, 52]);
    const terminateProcessTree = vi.fn(async () => false);
    const result = await executeMainLineWorkbench({
      workspaceRoot: "C:/repo",
      pythonPath: "C:/repo/.venv/Scripts/python.exe",
      operation: "force-stop",
      command: { commandId: "cmd_force_distinct_launch_pid", type: "close", operation: "force-stop", noBrowser: true },
      readState: () => ({
        backendPid: 51,
        backendLaunchPid: 52,
        spawnPid: 52,
        backendPort: 8000,
        backendCreateTime: 1,
        backendExecutable: "C:/Python/pythonw.exe",
        backendLaunchCreateTime: 1,
        backendLaunchExecutable: "C:/repo/.venv/Scripts/pythonw.exe",
        spawnCreateTime: 1,
        spawnExecutable: "C:/repo/.venv/Scripts/pythonw.exe"
      }),
      writeState: () => undefined,
      connect: async () => alive.has(51),
      fetchHealth: async () => ({
        status: 200,
        json: async () => ({ status: "ok", routesReady: true, pid: 51, workspaceRoot: "C:/repo" })
      }),
      pidAlive: (pid) => alive.has(pid),
      terminateProcessTree,
      gracefulShutdown: async () => {
        alive.delete(51);
        alive.delete(52);
        return { requested: true, completed: true, status: 202, reason: "closed" };
      }
    });

    expect(result).toMatchObject({ accepted: true, operation: "force-stop" });
    expect(terminateProcessTree).not.toHaveBeenCalled();
  });

  it("reconciles a stale dead Runtime Manager daemon after the backend releases its port", async () => {
    const alive = new Set([51, 52]);
    const terminateProcessTree = vi.fn(async (pid: number) => {
      if (!alive.has(pid)) {
        return false;
      }
      alive.delete(pid);
      return true;
    });
    const result = await executeMainLineWorkbench({
      workspaceRoot: "C:/repo",
      pythonPath: "C:/repo/.venv/Scripts/python.exe",
      operation: "stop",
      command: { commandId: "cmd_stop_distinct_daemon_pid", type: "close", operation: "stop", noBrowser: true },
      readState: () => ({
        backendPid: 51,
        backendLaunchPid: 52,
        spawnPid: 52,
        backendPort: 8000,
        backendCreateTime: 1,
        backendExecutable: "C:/Python/pythonw.exe",
        backendLaunchCreateTime: 1,
        backendLaunchExecutable: "C:/repo/.venv/Scripts/pythonw.exe",
        spawnCreateTime: 1,
        spawnExecutable: "C:/repo/.venv/Scripts/pythonw.exe"
      }),
      writeState: () => undefined,
      listActiveWork: () => [],
      connect: async () => alive.has(51),
      fetchHealth: async () => ({
        status: 200,
        json: async () => ({ status: "ok", routesReady: true, pid: 51, workspaceRoot: "C:/repo" })
      }),
      pidAlive: (pid) => alive.has(pid),
      readDaemonPid: () => 77,
      readDaemonIdentity: () => ({
        pid: 77,
        createTime: 1,
        executable: "C:/repo/.venv/Scripts/pythonw.exe"
      }),
      terminateProcessTree,
      gracefulShutdown: async () => {
        alive.delete(51);
        alive.delete(52);
        return { requested: true, completed: true, status: 202, reason: "closed" };
      }
    });

    expect(result).toMatchObject({ accepted: true, operation: "stop" });
    expect(terminateProcessTree).toHaveBeenCalledTimes(1);
    expect(terminateProcessTree).toHaveBeenCalledWith(77, expect.objectContaining({ pid: 77 }));
  });

  it.each(["active", "unavailable"])("does not defer an authorized restart when the recovery observer reports %s", async state => {
    const { spawnImpl, input } = harness();
    const listActiveWork = vi.fn(async () => {
      if (state === "unavailable") throw new Error("TEST_PROJECTION_UNAVAILABLE");
      return [{ kind: "chat_turn", runId: "run-user-restart", status: "running", sessionId: "s1" }];
    });
    const result = await runWorkbenchLifecycle({
      ...input,
      operation: "restart",
      interruptActiveWork: true,
      listActiveWork
    });

    expect(result).toMatchObject({ accepted: true, operation: "restart" });
    expect(result.code).not.toBe("restart_queued");
    expect(listActiveWork).toHaveBeenCalledOnce();
    expect(spawnImpl).toHaveBeenCalledOnce();
  });

  it("leaves forwarded and automatic restarts deferred while work is active", async () => {
    const root = mkdtempSync(join(tmpdir(), "vibelution-forwarded-restart-"));
    const { spawnImpl, input } = harness();
    try {
      const result = await runWorkbenchLifecycle({
        ...input,
        workspaceRoot: root,
        operation: "restart",
        queue: createMainLineCommandQueue(),
        listActiveWork: async () => [{ kind: "chat_turn", runId: "run-forwarded-restart", status: "running", sessionId: "s1" }]
      });

      expect(result).toMatchObject({ accepted: true, code: "restart_queued" });
      expect(spawnImpl).not.toHaveBeenCalled();
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("does not kill a backend during ordinary restart when its HTTP shutdown is protected", async () => {
    const terminateProcessTree = vi.fn(async () => false);
    let written: Record<string, unknown> = {};
    await expect(executeMainLineWorkbench({
      workspaceRoot: "C:/repo",
      pythonPath: "C:/repo/.venv/Scripts/python.exe",
      operation: "restart",
      command: { commandId: "cmd_restart_http_active", type: "open", operation: "restart", noBrowser: true },
      readState: () => ({
        backendPid: 51,
        backendLaunchPid: 51,
        spawnPid: 51,
        backendPort: 8000,
        backendCreateTime: 1,
        backendExecutable: "C:/Python/python.exe",
        backendLaunchCreateTime: 1,
        backendLaunchExecutable: "C:/Python/python.exe",
        spawnCreateTime: 1,
        spawnExecutable: "C:/Python/python.exe"
      }),
      writeState: (state) => {
        written = state;
      },
      ensureFrontend: async () => undefined,
      listActiveWork: () => [],
      connect: async () => true,
      fetchHealth: async () => ({
        status: 200,
        json: async () => ({ status: "ok", routesReady: true, pid: 51, workspaceRoot: "C:/repo" })
      }),
      pidAlive: () => true,
      terminateProcessTree,
      gracefulShutdown: async () => ({
        requested: false,
        completed: false,
        status: 409,
        reason: "backend refused graceful shutdown because active work is running"
      })
    })).rejects.toThrow("still held by stale backend pid 51");

    expect(terminateProcessTree).not.toHaveBeenCalled();
    expect(written).toMatchObject({ backendPid: 51, observedState: "failed" });
  });

  it.each(["restart", "shutdown"] as const)("passes user interruption through to graceful backend cleanup during %s", async (operation) => {
    let oldBackendAlive = true;
    let newBackendSpawned = false;
    const gracefulShutdown = vi.fn(async (_shutdownInput: Parameters<typeof requestGracefulWorkbenchShutdown>[0]) => {
      oldBackendAlive = false;
      return { requested: true, completed: true, status: 202, reason: "active work paused and backend closed" };
    });
    const spawnImpl = vi.fn(() => {
      newBackendSpawned = true;
      return fakeBackendChild(4242);
    });
    const terminateProcessTree = vi.fn(async () => false);
    const result = await executeMainLineWorkbench({
      workspaceRoot: "C:/repo",
      pythonPath: "C:/repo/.venv/Scripts/python.exe",
      operation,
      interruptActiveWork: true,
      command: { commandId: "cmd_user_restart", type: "restart", operation: "restart", noBrowser: true },
      readState: () => ({ backendPort: 8000 }),
      writeState: () => undefined,
      ensureFrontend: async () => undefined,
      listActiveWork: () => [{ kind: "chat_turn", runId: "run-user-restart", status: "running", sessionId: "s1" }],
      connect: async () => oldBackendAlive || newBackendSpawned,
      fetchHealth: async () => ({
        status: 200,
        json: async () => oldBackendAlive
          ? { status: "ok", routesReady: true, pid: 51, workspaceRoot: "C:/repo" }
          : { status: "ok", routesReady: true, pid: 4242, workspaceRoot: "C:/repo" }
      }),
      pidAlive: (pid) => pid === 51 && oldBackendAlive,
      gracefulShutdown,
      terminateProcessTree,
      spawnImpl,
      fileExists: (path) => path.endsWith("pythonw.exe") || path.endsWith("index.html"),
      captureProcessIdentity: async ({ pid }) => ({
        pid,
        createTime: 1,
        executable: "C:/Python/pythonw.exe"
      })
    });

    expect(result).toMatchObject({ accepted: true, operation });
    expect(gracefulShutdown).toHaveBeenCalledWith(expect.objectContaining({ interruptActiveWork: true }));
    expect(terminateProcessTree).not.toHaveBeenCalled();
    expect(spawnImpl).toHaveBeenCalledTimes(operation === "restart" ? 1 : 0);
  });

  it.each(["restart", "shutdown"] as const)("does not retire the process tree when an authorized user pause is not confirmed during %s", async (operation) => {
    let listening = true;
    const terminateProcessTree = vi.fn(async () => false);
    const gracefulShutdown = vi.fn(async () => {
      listening = false;
      return {
        requested: false,
        completed: false,
        status: 503,
        reason: "user_restart_pause_failed"
      };
    });
    const spawnImpl = vi.fn(() => fakeBackendChild(4242));
    const task = executeMainLineWorkbench({
      workspaceRoot: "C:/repo",
      pythonPath: "C:/repo/.venv/Scripts/python.exe",
      operation,
      interruptActiveWork: true,
      command: { commandId: "cmd_user_restart_pause_failed", type: "restart", operation: "restart", noBrowser: true },
      readState: () => ({ backendPort: 8000 }),
      writeState: () => undefined,
      ensureFrontend: async () => undefined,
      listActiveWork: () => [{ kind: "chat_turn", runId: "run-user-restart", status: "running", sessionId: "s1" }],
      connect: async () => listening,
      fetchHealth: async () => ({
        status: 200,
        json: async () => ({ status: "ok", routesReady: true, pid: 51, workspaceRoot: "C:/repo" })
      }),
      pidAlive: () => true,
      gracefulShutdown,
      terminateProcessTree,
      spawnImpl
    });
    if (operation === "restart") {
      await expect(task).rejects.toThrow(/explicit user restart shutdown was not confirmed.*user_restart_pause_failed/);
    } else {
      expect(await task).toMatchObject({ accepted: false, code: "user_restart_pause_failed" });
    }

    expect(gracefulShutdown).toHaveBeenCalledWith(expect.objectContaining({ interruptActiveWork: true }));
    expect(terminateProcessTree).not.toHaveBeenCalled();
    expect(spawnImpl).not.toHaveBeenCalled();
  });

  it.each(["restart", "shutdown"] as const)("does not kill a live registered tree behind an empty listener during user %s", async (operation) => {
    const terminateProcessTree = vi.fn(async () => true);
    const gracefulShutdown = vi.fn();
    const spawnImpl = vi.fn(() => fakeBackendChild(4242));
    const task = executeMainLineWorkbench({
      workspaceRoot: "C:/repo",
      pythonPath: "C:/repo/.venv/Scripts/python.exe",
      operation,
      interruptActiveWork: true,
      command: { commandId: "cmd-empty-listener", type: "restart", operation: "restart", noBrowser: true },
      readState: () => ({ backendPort: 8000, backendPid: 51, backendCreateTime: 1, backendExecutable: "C:/Python/pythonw.exe" }),
      writeState: () => undefined,
      ensureFrontend: async () => undefined,
      listActiveWork: () => [{ kind: "chat_turn", runId: "run-empty-listener", status: "running", sessionId: "s1" }],
      connect: async () => false,
      pidAlive: () => true,
      gracefulShutdown,
      terminateProcessTree,
      spawnImpl
    });
    if (operation === "restart") {
      await expect(task).rejects.toThrow("explicit user restart shutdown was not confirmed");
    } else {
      expect(await task).toMatchObject({ accepted: false, code: "user_restart_pause_failed" });
    }
    expect(gracefulShutdown).not.toHaveBeenCalled();
    expect(terminateProcessTree).not.toHaveBeenCalled();
    expect(spawnImpl).not.toHaveBeenCalled();
  });

  it("ordinary stop also retires the Runtime Manager daemon pid", async () => {
    const killed: number[] = [];
    const alive = new Set([51, 77]);
    const result = await executeMainLineWorkbench({
      workspaceRoot: "C:/repo",
      pythonPath: "C:/repo/.venv/Scripts/python.exe",
      operation: "stop",
      command: { commandId: "cmd_stop", type: "close", operation: "stop", noBrowser: true },
      readState: () => ({ backendPid: 51, backendPort: 8000 }),
      writeState: () => undefined,
      listActiveWork: () => [],
      pidAlive: (pid) => alive.has(pid),
      killPid: (pid) => {
        killed.push(pid);
        alive.delete(pid);
      },
      connect: async () => false,
      readDaemonPid: () => 77,
      readDaemonIdentity: () => ({
        pid: 77,
        createTime: 1,
        executable: "C:/repo/.venv/Scripts/pythonw.exe"
      })
    });
    expect(result.accepted).toBe(true);
    expect(killed).toEqual([77, 51]);
  });

  it("shutdown ignores a stale Runtime Manager PID without an identity", async () => {
    const alive = new Set([51]);
    const terminateProcessTree = vi.fn(async (pid: number) => {
      alive.delete(pid);
      return true;
    });
    let written: Record<string, unknown> = {};
    const result = await executeMainLineWorkbench({
      workspaceRoot: "C:/repo",
      pythonPath: "C:/repo/.venv/Scripts/python.exe",
      operation: "shutdown",
      command: { commandId: "cmd_shutdown_stale_daemon", type: "close", operation: "shutdown", noBrowser: true },
      readState: () => ({
        backendPid: 51,
        backendPort: 8000,
        backendCreateTime: 1,
        backendExecutable: "C:/repo/.venv/Scripts/pythonw.exe"
      }),
      writeState: (state) => {
        written = state;
      },
      pidAlive: (pid) => alive.has(pid),
      connect: async () => false,
      readDaemonPid: () => 7788,
      readDaemonIdentity: () => null,
      terminateProcessTree
    });

    expect(result.accepted).toBe(true);
    expect(terminateProcessTree).toHaveBeenCalledWith(51, expect.objectContaining({ pid: 51 }));
    expect(terminateProcessTree).not.toHaveBeenCalledWith(7788, expect.anything());
    expect(written).toMatchObject({
      observedState: "closed",
      lifecycleWarning: expect.stringContaining("7788")
    });
  });

  it("retains an unverified browser handle while allowing stop cleanup to finish", async () => {
    const killPid = vi.fn();
    let written: Record<string, unknown> = {};
    await expect(executeMainLineWorkbench({
      workspaceRoot: "C:/repo",
      pythonPath: "C:/repo/.venv/Scripts/python.exe",
      operation: "force-stop",
      command: { commandId: "cmd_force_stop", type: "close", operation: "force-stop", noBrowser: true },
      readState: () => ({ browserWindowPid: 9911, backendPort: 8000 }),
      writeState: (state) => {
        written = state;
      },
      pidAlive: () => true,
      killPid,
      connect: async () => false,
      readDaemonPid: () => 0
    })).resolves.toMatchObject({ accepted: true, message: expect.stringContaining("9911") });
    expect(killPid).not.toHaveBeenCalled();
    expect(written).toMatchObject({ browserWindowPid: 9911, backendPid: 0 });
  });

  it("rejects with the bounded-helper abort classification before spawning", async () => {
    const { spawnImpl, input } = harness();
    const controller = new AbortController();
    controller.abort();
    await expect(
      runWorkbenchLifecycle({
        ...input,
        operation: "start",
        signal: controller.signal
      })
    ).rejects.toMatchObject({ code: "aborted" });
    expect(spawnImpl).not.toHaveBeenCalled();
  });

  it("surfaces a backend spawn error before waiting for health", async () => {
    const spawnError = new Error("spawn ENOENT");
    const child = {
      pid: 5151,
      exitCode: null as number | null,
      killed: false,
      unref: () => undefined,
      kill: vi.fn(() => true),
      once: (_event: "error", listener: (error: Error) => void) => {
        listener(spawnError);
      }
    };
    const spawned = spawnWorkbenchBackend({
      workspaceRoot: "C:/repo",
      pythonPath: "C:/repo/.venv/Scripts/python.exe",
      port: 8000,
      spawnImpl: () => child,
      fileExists: (path: string) => path.endsWith("pythonw.exe")
    });
    expect(spawned.spawnError()).toBe(spawnError);
  });

  it("does not double-kill when an injected killPid returns void", async () => {
    const { spawnImpl, input } = harness();
    const childKill = vi.fn(() => true);
    const child = {
      ...fakeBackendChild(5252),
      kill: childKill
    };
    const killPid = vi.fn(() => undefined);
    await expect(
      runWorkbenchLifecycle({
        ...input,
        spawnImpl: () => child,
        connect: async () => {
          child.exitCode = 1;
          return false;
        },
        fetchHealth: async () => ({ status: 503 }),
        killPid
      })
    ).rejects.toThrow("exited before it became healthy");
    expect(killPid).toHaveBeenCalledWith(5252);
    expect(childKill).not.toHaveBeenCalled();
  });
});

describe("stale Runtime Manager daemon pid reuse records", () => {
  function staleDaemonFixture() {
    const workspaceRoot = mkdtempSync(join(tmpdir(), "vibelution-daemon-pid-reuse-"));
    const pidPath = runtimeManagerDaemonPidPath(workspaceRoot);
    const lockPath = runtimeManagerDaemonLockPath(workspaceRoot);
    mkdirSync(dirname(pidPath), { recursive: true });
    writeFileSync(pidPath, "7788\n", "utf8");
    writeFileSync(lockPath, "7788\n", "utf8");
    const written: Record<string, unknown>[] = [];
    const base = {
      workspaceRoot,
      pythonPath: "C:/repo/.venv/Scripts/python.exe",
      command: { commandId: "cmd_daemon_pid_reuse", type: "open", operation: "start", noBrowser: true },
      readState: () => ({ backendPid: 0, backendPort: 8000 }),
      writeState: (state: Record<string, unknown>) => {
        written.push(state);
      },
      listActiveWork: () => [],
      ensureFrontend: async () => undefined
    };
    return { workspaceRoot, pidPath, lockPath, written, base };
  }

  it("classifies only the python/pythonw family as a plausible daemon executable", () => {
    for (const executable of [
      "C:/repo/.venv/Scripts/python.exe",
      "C:/Python312/pythonw.exe",
      "/usr/bin/python3",
      "C:/Python/python3.12.exe",
      "pythonw3.12"
    ]) {
      expect(executableLooksLikePythonDaemon(executable)).toBe(true);
    }
    for (const executable of [
      "C:/Windows/System32/conhost.exe",
      "C:/Program Files/nodejs/node.exe",
      "C:/Windows/System32/cmd.exe",
      "py.exe",
      "pythonista.exe",
      ""
    ]) {
      expect(executableLooksLikePythonDaemon(executable)).toBe(false);
    }
  });

  it("starts after clearing records when a live unverified daemon pid was reused by a foreign process", async () => {
    const f = staleDaemonFixture();
    try {
      let spawned = false;
      const spawnImpl = vi.fn(() => {
        spawned = true;
        return fakeBackendChild();
      });
      const result = await executeMainLineWorkbench({
        ...f.base,
        operation: "start",
        spawnImpl,
        connect: async () => spawned,
        fetchHealth: async () => ({
          status: 200,
          json: async () => ({ status: "ok", routesReady: true, pid: 4242, workspaceRoot: f.workspaceRoot })
        }),
        pidAlive: (pid) => pid === 7788,
        captureProcessIdentity: async ({ pid }) => ({
          pid,
          createTime: 1,
          executable: "C:/Windows/System32/conhost.exe"
        })
      });
      expect(result.accepted).toBe(true);
      expect(spawned).toBe(true);
      expect(existsSync(f.pidPath)).toBe(false);
      expect(existsSync(f.lockPath)).toBe(false);
      expect(f.written.at(-1)).toMatchObject({
        observedState: "open",
        lifecycleWarning: expect.stringContaining("reused by conhost.exe")
      });
    } finally {
      rmSync(f.workspaceRoot, { recursive: true, force: true });
    }
  });

  it("still refuses to start when the live unverified daemon pid belongs to a python process", async () => {
    const f = staleDaemonFixture();
    try {
      const spawnImpl = vi.fn(() => fakeBackendChild());
      await expect(executeMainLineWorkbench({
        ...f.base,
        operation: "start",
        spawnImpl,
        connect: async () => false,
        fetchHealth: async () => ({ status: 503 }),
        pidAlive: (pid) => pid === 7788,
        captureProcessIdentity: async ({ pid }) => ({
          pid,
          createTime: 1,
          executable: "C:/repo/.venv/Scripts/pythonw.exe"
        })
      })).rejects.toThrow("Runtime Manager daemon pid 7788 is live but has no verifiable identity");
      expect(spawnImpl).not.toHaveBeenCalled();
      expect(existsSync(f.pidPath)).toBe(true);
      expect(existsSync(f.lockPath)).toBe(true);
      expect(f.written.at(-1)).toMatchObject({ observedState: "failed", lastReason: "electron_main_start_preflight_failed" });
    } finally {
      rmSync(f.workspaceRoot, { recursive: true, force: true });
    }
  });

  it("still refuses to start when the live unverified daemon pid identity cannot be captured", async () => {
    const f = staleDaemonFixture();
    try {
      const spawnImpl = vi.fn(() => fakeBackendChild());
      await expect(executeMainLineWorkbench({
        ...f.base,
        operation: "start",
        spawnImpl,
        connect: async () => false,
        fetchHealth: async () => ({ status: 503 }),
        pidAlive: (pid) => pid === 7788,
        captureProcessIdentity: async () => null
      })).rejects.toThrow("Runtime Manager daemon pid 7788 is live but has no verifiable identity");
      expect(spawnImpl).not.toHaveBeenCalled();
      expect(existsSync(f.pidPath)).toBe(true);
    } finally {
      rmSync(f.workspaceRoot, { recursive: true, force: true });
    }
  });

  it("clears stale daemon records when a force-stop completes with the recorded pid dead", async () => {
    const f = staleDaemonFixture();
    try {
      const result = await executeMainLineWorkbench({
        ...f.base,
        operation: "force-stop",
        command: { commandId: "cmd_force_stop_stale_daemon", type: "close", operation: "force-stop", noBrowser: true },
        pidAlive: () => false,
        killPid: () => undefined,
        connect: async () => false,
        captureProcessIdentity: async () => {
          throw new Error("must not capture identity for a dead pid");
        }
      });
      expect(result.accepted).toBe(true);
      expect(existsSync(f.pidPath)).toBe(false);
      expect(existsSync(f.lockPath)).toBe(false);
    } finally {
      rmSync(f.workspaceRoot, { recursive: true, force: true });
    }
  });

  it("keeps daemon records when a force-stop skips a live python daemon without an identity", async () => {
    const f = staleDaemonFixture();
    try {
      const result = await executeMainLineWorkbench({
        ...f.base,
        operation: "force-stop",
        command: { commandId: "cmd_force_stop_live_daemon", type: "close", operation: "force-stop", noBrowser: true },
        pidAlive: (pid) => pid === 7788,
        killPid: () => undefined,
        connect: async () => false,
        captureProcessIdentity: async ({ pid }) => ({
          pid,
          createTime: 1,
          executable: "C:/repo/.venv/Scripts/python.exe"
        })
      });
      expect(result.accepted).toBe(true);
      expect(result.message).toContain("Skipped unverified Runtime Manager daemon pid 7788");
      expect(existsSync(f.pidPath)).toBe(true);
      expect(existsSync(f.lockPath)).toBe(true);
    } finally {
      rmSync(f.workspaceRoot, { recursive: true, force: true });
    }
  });

  it("clears nothing when no daemon pid is recorded", () => {
    const workspaceRoot = mkdtempSync(join(tmpdir(), "vibelution-daemon-pid-empty-"));
    try {
      const cleanup = clearStaleRuntimeManagerDaemonRecords(workspaceRoot);
      expect(cleanup.removedPaths).toEqual([]);
      expect(cleanup.failedPaths).toEqual([]);
    } finally {
      rmSync(workspaceRoot, { recursive: true, force: true });
    }
  });
});

describe("mainLineBackendIsReachable", () => {
  it("reuses a live backend when the known pid is alive or the port listens", async () => {
    await expect(
      mainLineBackendIsReachable("C:/repo", {
        readState: () => ({ backendPid: 4242, backendPort: 8002, host: "127.0.0.1" }),
        pidAlive: (pid) => pid === 4242,
        connect: async () => false
      })
    ).resolves.toBe(true);
    await expect(
      mainLineBackendIsReachable("C:/repo", {
        readState: () => ({ backendPid: 9, backendPort: 8002 }),
        pidAlive: () => false,
        connect: async () => true
      })
    ).resolves.toBe(true);
  });

  it("does not reuse a dead backend with a closed port", async () => {
    await expect(
      mainLineBackendIsReachable("C:/repo", {
        readState: () => ({ backendPid: 9, backendPort: 8002 }),
        pidAlive: () => false,
        connect: async () => false
      })
    ).resolves.toBe(false);
  });
});

describe("mainLineBackendIsReusable", () => {
  const live = {
    readState: () => ({ backendPid: 4242, backendPort: 8002, host: "127.0.0.1" }),
    pidAlive: (pid: number) => pid === 4242,
    connect: async () => true
  };
  const fingerprint = {
    schemaVersion: 1,
    projectRoot: "C:/repo",
    runningHead: "abc123def456"
  };

  it("reuses only when the live backend was started from this checkout HEAD", async () => {
    await expect(
      mainLineBackendIsReusable("C:/repo", {
        ...live,
        fingerprint,
        diskHead: "abc123def456"
      })
    ).resolves.toBe(true);
  });

  it("does not reuse a live backend from another project root", async () => {
    await expect(
      mainLineBackendIsReusable("C:/repo", {
        ...live,
        fingerprint: { ...fingerprint, projectRoot: "D:/other" },
        diskHead: "abc123def456"
      })
    ).resolves.toBe(false);
  });

  it("does not reuse a live backend that is behind disk HEAD", async () => {
    await expect(
      mainLineBackendIsReusable("C:/repo", {
        ...live,
        fingerprint,
        diskHead: "fff000111222"
      })
    ).resolves.toBe(false);
  });

  it("does not reuse when the running-code fingerprint is missing", async () => {
    await expect(
      mainLineBackendIsReusable("C:/repo", {
        ...live,
        fingerprint: null,
        diskHead: "abc123def456"
      })
    ).resolves.toBe(false);
  });

  it("treats slash and case differences as the same Windows project root", () => {
    expect(sameProjectRoot("C:\\repo\\", "c:/repo")).toBe(true);
    expect(mainLineRunningCodeIsCurrent({
      workspaceRoot: "C:\\repo",
      fingerprint: { schemaVersion: 1, projectRoot: "c:/repo", runningHead: "abc" },
      diskHead: "abc"
    })).toBe(true);
  });
});

describe("parseWorkbenchLifecycleResult", () => {
  it("validates the bridge schema", () => {
    expect(() => parseWorkbenchLifecycleResult("{}")).toThrow();
    expect(() =>
      parseWorkbenchLifecycleResult(JSON.stringify({ schemaVersion: 2, accepted: true, operation: "start" }))
    ).toThrow();
    expect(() => parseWorkbenchLifecycleResult("{}")).toThrow(PythonJsonBridgeError);
  });
});

describe("blockLifecycleIfActiveWork", () => {
  it("does not block when the snapshot list is empty", () => {
    expect(blockLifecycleIfActiveWork("stop", [])).toBeNull();
  });
});

describe("running code fingerprint governed read paths", () => {
  function writeGovernedWorkspace(dir: string, projectId: string): string {
    process.env.VIBELUTION_PROJECTS_HOME = join(dir, "projects");
    mkdirSync(join(dir, ".vibelution"), { recursive: true });
    writeFileSync(join(dir, ".vibelution", "project.json"), JSON.stringify({ schemaVersion: 1, projectId }), "utf8");
    const canonicalHome = resolveCanonicalRuntimeHome(dir) || "";
    mkdirSync(dirname(canonicalHome), { recursive: true });
    writeFileSync(
      join(dirname(canonicalHome), "storage-migration.json"),
      JSON.stringify({ schemaVersion: 1, status: "completed", projectId, instanceId: instanceIdForProject(dir) }),
      "utf8"
    );
    return canonicalHome;
  }

  function withProjectsHome(body: (dir: string) => void): void {
    const dir = mkdtempSync(join(tmpdir(), "vibelution-fingerprint-reads-"));
    const previousProjectsHome = process.env.VIBELUTION_PROJECTS_HOME;
    try {
      body(dir);
    } finally {
      if (previousProjectsHome === undefined) {
        delete process.env.VIBELUTION_PROJECTS_HOME;
      } else {
        process.env.VIBELUTION_PROJECTS_HOME = previousProjectsHome;
      }
      rmSync(dir, { recursive: true, force: true });
    }
  }

  it("reads the governed copy first when governed and checkout copies both exist", () => {
    withProjectsHome((dir) => {
      const canonicalHome = writeGovernedWorkspace(dir, "fingerprint-project");
      const legacyPath = join(dir, ".runtime", "running-code-fingerprint.json");
      mkdirSync(dirname(legacyPath), { recursive: true });
      writeFileSync(legacyPath, JSON.stringify({ schemaVersion: 1, runningHead: "legacy-head" }), "utf8");
      const governedPath = join(canonicalHome, "running-code-fingerprint.json");
      mkdirSync(canonicalHome, { recursive: true });
      writeFileSync(governedPath, JSON.stringify({ schemaVersion: 1, runningHead: "governed-head" }), "utf8");

      expect(readRunningCodeFingerprint(dir)).toMatchObject({ runningHead: "governed-head" });
      expect(runningCodeFingerprintReadPaths(dir)[0]).toBe(governedPath);
    });
  });

  it("falls back to the checkout copy for a migrated project before its first governed snapshot", () => {
    withProjectsHome((dir) => {
      writeGovernedWorkspace(dir, "fingerprint-migrating");
      const legacyPath = join(dir, ".runtime", "running-code-fingerprint.json");
      mkdirSync(dirname(legacyPath), { recursive: true });
      writeFileSync(legacyPath, JSON.stringify({ schemaVersion: 1, runningHead: "pre-migration-head" }), "utf8");

      expect(readRunningCodeFingerprint(dir)).toMatchObject({ runningHead: "pre-migration-head" });
    });
  });

  it("keeps reading the checkout copy for a pre-governance project", () => {
    withProjectsHome((dir) => {
      const legacyPath = join(dir, ".runtime", "running-code-fingerprint.json");
      mkdirSync(dirname(legacyPath), { recursive: true });
      writeFileSync(legacyPath, JSON.stringify({ schemaVersion: 1, runningHead: "identity-less-head" }), "utf8");

      expect(readRunningCodeFingerprint(dir)).toMatchObject({ runningHead: "identity-less-head" });
    });
  });

  it("returns nothing on an invalid migration marker instead of falling back to checkout storage", () => {
    withProjectsHome((dir) => {
      const canonicalHome = writeGovernedWorkspace(dir, "fingerprint-broken-marker");
      // Present but not completed: fail closed on both runtimes.
      writeFileSync(
        join(dirname(canonicalHome), "storage-migration.json"),
        JSON.stringify({ schemaVersion: 1, status: "pending", projectId: "fingerprint-broken-marker", instanceId: instanceIdForProject(dir) }),
        "utf8"
      );
      const legacyPath = join(dir, ".runtime", "running-code-fingerprint.json");
      mkdirSync(dirname(legacyPath), { recursive: true });
      writeFileSync(legacyPath, JSON.stringify({ schemaVersion: 1, runningHead: "untrusted-head" }), "utf8");

      expect(runningCodeFingerprintReadPaths(dir)).toEqual([]);
      expect(readRunningCodeFingerprint(dir)).toBeNull();
    });
  });
});


describe("queueDeferredRestartIntent", () => {
  it("persists a pending runtime-manager restart intent for blocked restarts", () => {
    const dir = mkdtempSync(join(tmpdir(), "vibelution-deferred-restart-"));
    try {
      const queued = queueDeferredRestartIntent(dir, {
        reason: "1 active work item(s) block lifecycle commands.",
        sourceCommandId: "cmd-42"
      });
      expect(queued).not.toBeNull();
      const target = queued?.path ?? "";
      expect(existsSync(target)).toBe(true);
      const payload = JSON.parse(readFileSync(target, "utf-8")) as Record<string, unknown>;
      expect(payload.target).toBe("workbench_restart");
      expect(payload.status).toBe("pending");
      expect(payload.sourceCommandId).toBe("cmd-42");
      expect(payload.payload).toEqual({ action: "restart_workbench" });
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });

  it("coalesces a repeated blocked restart into the single existing pending intent", () => {
    const dir = mkdtempSync(join(tmpdir(), "vibelution-deferred-restart-coalesce-"));
    try {
      const first = queueDeferredRestartIntent(dir, {
        reason: "first blocked restart",
        sourceCommandId: "cmd-1"
      });
      expect(first).not.toBeNull();
      const firstPath = first!.path;
      const created = JSON.parse(readFileSync(firstPath, "utf-8")) as Record<string, unknown>;
      expect(created.attempts).toBe(0);

      const second = queueDeferredRestartIntent(dir, {
        reason: "second blocked restart",
        sourceCommandId: "cmd-2",
        requestedBy: "electron_main"
      });
      expect(second?.intentId).toBe(first?.intentId);
      expect(second?.path).toBe(first?.path);
      // Exactly one registration remains for this workspace.
      expect(readdirSync(join(dir, ".runtime", "runtime-manager", "restart-intents"))
        .filter((name) => name.endsWith(".json"))).toHaveLength(1);
      const updated = JSON.parse(readFileSync(firstPath, "utf-8")) as Record<string, unknown>;
      expect(updated).toMatchObject({
        reason: "second blocked restart",
        sourceCommandId: "cmd-2",
        status: "pending",
        createdAt: created.createdAt,
        attempts: 0,
        failureCount: 0
      });
    } finally {
      rmSync(dir, { recursive: true, force: true });
    }
  });
});

describe("restart bounce points back at the fulfilment pass's own intent (R2)", () => {
  function bounceHarness(workspaceRoot: string) {
    return {
      workspaceRoot,
      pythonPath: join(workspaceRoot, ".venv", "Scripts", "python.exe"),
      operation: "restart" as const,
      command: { commandId: "cmd_bounced_restart", type: "restart" as const, operation: "restart" as const, noBrowser: true },
      spawnImpl: () => {
        throw new Error("spawn must not run for a bounced restart");
      },
      readState: () => ({ backendPid: 51, backendCreateTime: 1, backendExecutable: "C:/Python/pythonw.exe", backendPort: 8000 }),
      writeState: () => undefined,
      ensureFrontend: async () => undefined,
      listActiveWork: async () => [{ kind: "chat_turn", runId: "run-bounce", status: "running", sessionId: "s1" }],
      connect: async () => true,
      fetchHealth: async () => ({ status: 200, json: async () => ({ status: "ok", routesReady: true }) }),
      // The registered backend handle stays alive, so the guard keeps vetoing.
      pidAlive: (pid: number) => pid === 51,
      killPid: () => undefined,
      captureProcessIdentity: async ({ pid }: { pid: number }) => ({
        pid,
        createTime: 1,
        executable: "C:/Python/pythonw.exe"
      })
    };
  }

  it("returns restart_queued on the claimed intent without queueing a duplicate", async () => {
    const root = mkdtempSync(join(tmpdir(), "vibelution-restart-bounce-"));
    try {
      const intentsDir = join(root, ".runtime", "runtime-manager", "restart-intents");
      mkdirSync(intentsDir, { recursive: true });
      const claimedId = "intent_ts_claimed_bounce";
      writeFileSync(join(intentsDir, `${claimedId}.json`), JSON.stringify({
        intentId: claimedId,
        target: "workbench_restart",
        status: "claimed",
        createdAt: new Date().toISOString(),
        updatedAt: new Date().toISOString(),
        attempts: 1,
        payload: { action: "restart_workbench" }
      }), "utf8");

      const result = await executeMainLineWorkbench({
        ...bounceHarness(root),
        deferredRestartIntentId: claimedId
      });
      expect(result).toMatchObject({ accepted: true, code: "restart_queued", restartIntentId: claimedId });
      // The claimed registration is still the only one: no duplicate was queued.
      expect(readdirSync(intentsDir).filter((name) => name.endsWith(".json"))).toHaveLength(1);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("records the trusted assistant requester on a bounced restart intent", async () => {
    const root = mkdtempSync(join(tmpdir(), "vibelution-restart-assistant-"));
    try {
      const result = await executeMainLineWorkbench({
        ...bounceHarness(root),
        deferredRestartRequestedBy: "assistant"
      });
      expect(result).toMatchObject({ accepted: true, code: "restart_queued" });
      const intentId = String(result.restartIntentId || "");
      expect(intentId).not.toBe("");
      const intent = JSON.parse(readFileSync(
        join(root, ".runtime", "runtime-manager", "restart-intents", `${intentId}.json`), "utf8"
      )) as Record<string, unknown>;
      expect(intent.requestedBy).toBe("assistant");
      expect(intent.status).toBe("pending");
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("queues a fresh intent when no bounce id is supplied", async () => {
    const root = mkdtempSync(join(tmpdir(), "vibelution-restart-queue-"));
    try {
      const result = await executeMainLineWorkbench(bounceHarness(root));
      expect(result).toMatchObject({ accepted: true, code: "restart_queued" });
      expect(String(result.restartIntentId || "")).not.toBe("");
      expect(readdirSync(join(root, ".runtime", "runtime-manager", "restart-intents"))
        .filter((name) => name.endsWith(".json"))).toHaveLength(1);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("falls back to queueing when the bounce id points at a terminal intent", async () => {
    const root = mkdtempSync(join(tmpdir(), "vibelution-restart-bounce-terminal-"));
    try {
      const intentsDir = join(root, ".runtime", "runtime-manager", "restart-intents");
      mkdirSync(intentsDir, { recursive: true });
      const doneId = "intent_ts_done";
      writeFileSync(join(intentsDir, `${doneId}.json`), JSON.stringify({
        intentId: doneId,
        target: "workbench_restart",
        status: "completed",
        createdAt: new Date().toISOString(),
        updatedAt: new Date().toISOString(),
        payload: { action: "restart_workbench" }
      }), "utf8");
      const result = await executeMainLineWorkbench({
        ...bounceHarness(root),
        deferredRestartIntentId: doneId
      });
      expect(result).toMatchObject({ accepted: true, code: "restart_queued" });
      expect(result.restartIntentId).not.toBe(doneId);
      expect(readdirSync(intentsDir).filter((name) => name.endsWith(".json"))).toHaveLength(2);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });
});

describe("stop-phase unconfirmed backend retirement (R5b)", () => {
  function stopPhaseHarness(workspaceRoot: string, options: {
    registeredPid?: number;
    occupantPid?: number;
    healthVerified?: boolean;
    gracefulResult?: { requested: boolean; completed: boolean; status?: number; reason: string };
    operatorInitiated?: boolean;
    interruptActiveWork?: boolean;
    deferredRestartIntentId?: string;
  } = {}) {
    const registeredPid = options.registeredPid ?? 51;
    const occupantPid = options.occupantPid ?? 51;
    let oldAlive = true;
    let listening = true;
    let spawned = false;
    const terminateProcessTree = vi.fn(async (pid: number) => {
      if (pid === occupantPid) {
        oldAlive = false;
        listening = false;
      }
      return true;
    });
    const gracefulShutdown = vi.fn(async () => (
      options.gracefulResult ?? { requested: false, completed: false, reason: "graceful shutdown request timed out" }
    ));
    const spawnImpl = vi.fn(() => {
      spawned = true;
      listening = true;
      return {
        pid: 4242,
        exitCode: null,
        killed: false,
        unref: () => undefined,
        kill: () => true
      };
    });
    const stateRecord: Record<string, unknown> = {
      backendPort: 8000,
      ...(registeredPid > 0
        ? {
            backendPid: registeredPid,
            backendCreateTime: 1,
            backendExecutable: "C:/Python/pythonw.exe"
          }
        : {})
    };
    const input = {
      workspaceRoot,
      pythonPath: join(workspaceRoot, ".venv", "Scripts", "python.exe"),
      operation: "restart" as const,
      interruptActiveWork: options.interruptActiveWork ?? true,
      operatorInitiated: options.operatorInitiated,
      deferredRestartIntentId: options.deferredRestartIntentId,
      command: { commandId: "cmd_r5b_restart", type: "restart" as const, operation: "restart" as const, noBrowser: true },
      fileExists: (path: string) => path.endsWith("pythonw.exe") || path.endsWith("index.html"),
      readState: () => stateRecord,
      writeState: () => undefined,
      ensureFrontend: async () => undefined,
      listActiveWork: () => [{ kind: "chat_turn", runId: "run-r5b", status: "running", sessionId: "s1" }],
      connect: async () => listening,
      fetchHealth: async () => {
        if (spawned) {
          return {
            status: 200,
            json: async () => ({ status: "ok", routesReady: true, pid: 4242, workspaceRoot })
          };
        }
        if (options.healthVerified === false) {
          throw new Error("health probe timed out");
        }
        return {
          status: 200,
          json: async () => ({ status: "ok", routesReady: true, pid: occupantPid, workspaceRoot })
        };
      },
      resolvePortOwner: async () => {
        if (spawned) {
          return { pid: 4242, alive: true, kind: "managed_workbench_backend", trusted: true, residual: false, conflict: false };
        }
        return { pid: occupantPid, alive: oldAlive, kind: "managed_workbench_backend", trusted: true, residual: false, conflict: false };
      },
      pidAlive: (pid: number) => (pid === occupantPid ? oldAlive : pid === 4242 && spawned),
      captureProcessIdentity: async ({ pid }: { pid: number }) => ({
        pid,
        createTime: 1,
        executable: "C:/Python/pythonw.exe"
      }),
      gracefulShutdown,
      terminateProcessTree,
      spawnImpl
    };
    return { input, terminateProcessTree, gracefulShutdown, spawnImpl };
  }

  function readSupervisorFallbackEvents(root: string): Array<Record<string, unknown>> {
    return readFileSync(join(root, ".runtime", "launcher", "electron-supervisor-events.jsonl"), "utf8")
      .trim()
      .split("\n")
      .map((line) => JSON.parse(line) as Record<string, unknown>);
  }

  it("retires a registered wedged backend (healthVerified=false) during an operator restart, spawns replacement and records stop_phase_unconfirmed evidence", async () => {
    const root = mkdtempSync(join(tmpdir(), "vibelution-r5b-health-unverified-"));
    try {
      const { input, terminateProcessTree, gracefulShutdown, spawnImpl } = stopPhaseHarness(root, {
        healthVerified: false,
        operatorInitiated: true
      });
      const result = await executeMainLineWorkbench(input);
      expect(result).toMatchObject({
        accepted: true,
        operation: "restart",
        deadlineRetirement: { pid: 51 }
      });
      expect(gracefulShutdown).not.toHaveBeenCalled();
      expect(terminateProcessTree).toHaveBeenCalledWith(51, expect.objectContaining({ pid: 51 }));
      expect(spawnImpl).toHaveBeenCalledTimes(1);
      const events = readSupervisorFallbackEvents(root).filter(
        (event) => event.eventCode === "workbench.backend_deadline_retirement"
      );
      expect(events).toHaveLength(1);
      expect(events[0]).toMatchObject({
        fields: {
          commandId: "cmd_r5b_restart",
          operation: "restart",
          operatorInitiated: true,
          trigger: "stop_phase_unconfirmed",
          pid: 51,
          retired: true
        }
      });
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("retires a registered backend when graceful shutdown gets no HTTP status during an operator restart, spawns replacement and records evidence", async () => {
    const root = mkdtempSync(join(tmpdir(), "vibelution-r5b-no-http-status-"));
    try {
      const { input, terminateProcessTree, gracefulShutdown, spawnImpl } = stopPhaseHarness(root, {
        healthVerified: true,
        gracefulResult: { requested: false, completed: false, reason: "fetch failed: ECONNRESET" },
        operatorInitiated: true
      });
      const result = await executeMainLineWorkbench(input);
      expect(result).toMatchObject({
        accepted: true,
        operation: "restart",
        deadlineRetirement: { pid: 51 }
      });
      expect(gracefulShutdown).toHaveBeenCalledOnce();
      expect(terminateProcessTree).toHaveBeenCalledWith(51, expect.objectContaining({ pid: 51 }));
      expect(spawnImpl).toHaveBeenCalledTimes(1);
      const events = readSupervisorFallbackEvents(root).filter(
        (event) => event.eventCode === "workbench.backend_deadline_retirement"
      );
      expect(events).toHaveLength(1);
      expect(events[0]).toMatchObject({
        fields: { trigger: "stop_phase_unconfirmed", pid: 51, retired: true }
      });
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("never retires when the backend answers graceful shutdown with an HTTP status (409)", async () => {
    const root = mkdtempSync(join(tmpdir(), "vibelution-r5b-http-409-"));
    try {
      const { input, terminateProcessTree, spawnImpl } = stopPhaseHarness(root, {
        healthVerified: true,
        gracefulResult: { requested: false, completed: false, status: 409, reason: "active work refused shutdown" },
        operatorInitiated: true
      });
      await expect(executeMainLineWorkbench(input)).rejects.toThrow(/explicit user restart shutdown was not confirmed/);
      expect(terminateProcessTree).not.toHaveBeenCalled();
      expect(spawnImpl).not.toHaveBeenCalled();
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("never retires an unconfirmed backend for non-operator commands", async () => {
    const root = mkdtempSync(join(tmpdir(), "vibelution-r5b-non-operator-"));
    try {
      const { input, terminateProcessTree, spawnImpl } = stopPhaseHarness(root, {
        healthVerified: false,
        operatorInitiated: false
      });
      await expect(executeMainLineWorkbench(input)).rejects.toThrow(/explicit user restart shutdown was not confirmed/);
      expect(terminateProcessTree).not.toHaveBeenCalled();
      expect(spawnImpl).not.toHaveBeenCalled();
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("never retires a same-project occupant that is not a registered backend handle", async () => {
    const root = mkdtempSync(join(tmpdir(), "vibelution-r5b-unregistered-"));
    try {
      const { input, terminateProcessTree, spawnImpl } = stopPhaseHarness(root, {
        registeredPid: 99,
        occupantPid: 51,
        healthVerified: false,
        operatorInitiated: true
      });
      await expect(executeMainLineWorkbench(input)).rejects.toThrow(/not a registered backend handle/);
      expect(terminateProcessTree).not.toHaveBeenCalled();
      expect(spawnImpl).not.toHaveBeenCalled();
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("never retires when a deferred-restart fulfilment carries deferredRestartIntentId with operatorInitiated false", async () => {
    const root = mkdtempSync(join(tmpdir(), "vibelution-r5b-deferred-fulfilment-"));
    try {
      const { input, terminateProcessTree, spawnImpl } = stopPhaseHarness(root, {
        healthVerified: false,
        operatorInitiated: false,
        interruptActiveWork: true,
        deferredRestartIntentId: "intent_ts_from_fulfilment"
      });
      await expect(executeMainLineWorkbench(input)).rejects.toThrow(/explicit user restart shutdown was not confirmed/);
      expect(terminateProcessTree).not.toHaveBeenCalled();
      expect(spawnImpl).not.toHaveBeenCalled();
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });
});
