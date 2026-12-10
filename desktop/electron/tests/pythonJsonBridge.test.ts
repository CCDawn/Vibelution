import { describe, expect, it, vi } from "vitest";

import {
  DEFAULT_PYTHON_JSON_BRIDGE_MAX_BYTES,
  LAUNCHER_API_JSON_BRIDGE_MAX_BYTES,
  createPythonOwnedProcessTreeTerminator,
  capturePythonProcessIdentity,
  launcherApiBridgeTimeoutMs,
  parsePythonJsonBridgePayload,
  pythonJsonBridgeFailureMessage,
  PythonJsonBridgeError,
  runPythonJsonBridge,
  PYTHON_JSON_BRIDGE_COMMAND_TIMEOUT_MS,
  PYTHON_JSON_BRIDGE_ISOLATED_STOP_TIMEOUT_MS,
  PYTHON_JSON_BRIDGE_MAINTENANCE_TIMEOUT_MS,
  PYTHON_JSON_BRIDGE_QUERY_TIMEOUT_MS,
} from "../src/process/pythonJsonBridge.js";

it("cancels a wedged process identity query when a close supersedes startup", async () => {
  const controller = new AbortController();
  const { spawnImpl, kill } = hangingSpawn({ exitOnKill: true });
  const pending = capturePythonProcessIdentity({ pythonPath: "pythonw.exe", workspaceRoot: "C:/repo",
    pid: 123, spawnImpl, signal: controller.signal });
  controller.abort(new Error("launcher lifecycle intent superseded for main"));
  await expect(pending).resolves.toBeNull();
  expect(kill).toHaveBeenCalled();
});

function fakeSpawnWithOutput(output: string, exitCode = 0, delayMs = 0) {
  const dispatch = (listener: () => void) => delayMs > 0 ? setTimeout(listener, delayMs) : queueMicrotask(listener);
  const kill = vi.fn();
  const spawnImpl = vi.fn().mockImplementation(() => ({
    pid: 42,
    kill,
    once: (event: string, listener: (...args: unknown[]) => void) => {
      if (event !== "error") {
        dispatch(() => listener(exitCode));
      }
      return undefined;
    },
    stdout: {
      on: (_event: string, listener: (chunk: Buffer) => void) => {
        dispatch(() => listener(Buffer.from(output, "utf8")));
        return undefined;
      },
    },
    stderr: { on: () => undefined },
  }));
  return { kill, spawnImpl };
}

function hangingSpawn(options: { exitOnKill?: boolean } = {}) {
  const listeners = new Map<string, (...args: unknown[]) => void>();
  const kill = vi.fn(() => {
    if (options.exitOnKill) {
      queueMicrotask(() => listeners.get("close")?.(null));
    }
    return true;
  });
  const child = {
    pid: 43,
    kill,
    once: (event: string, listener: (...args: unknown[]) => void) => {
      listeners.set(event, listener);
      return child;
    },
    stdout: { on: () => child.stdout },
    stderr: { on: () => child.stderr },
  };
  return { child, kill, spawnImpl: vi.fn(() => child) };
}

describe("runPythonJsonBridge", () => {
  it("uses a direct hidden Python bridge for an explicitly allowed owned tree", async () => {
    const { spawnImpl } = fakeSpawnWithOutput(JSON.stringify({ status: "terminated", pid: 42 }));
    const terminateOwnedTree = createPythonOwnedProcessTreeTerminator({
      pythonPath: "python",
      workspaceRoot: "C:/repo",
      allowedKinds: ["managed_workbench_backend", "runtime_manager_daemon"],
      spawnImpl,
    });

    const expectedIdentity = { pid: 42, createTime: 123.456, executable: "C:/Python/python.exe" };
    await expect(terminateOwnedTree(42, expectedIdentity)).resolves.toBe(true);
    expect(spawnImpl).toHaveBeenCalledWith(
      "python",
      ["-c", expect.stringContaining("repo_runtime_process_for_pid"), "42", "C:/repo", JSON.stringify([
        "managed_workbench_backend",
        "runtime_manager_daemon",
      ]), JSON.stringify(expectedIdentity)],
      expect.objectContaining({ cwd: "C:/repo", windowsHide: true, stdio: ["ignore", "pipe", "pipe"] })
    );
  });

  it("fails closed when the helper cannot prove ownership or complete the tree kill", async () => {
    const { spawnImpl } = fakeSpawnWithOutput(JSON.stringify({
      status: "not_owned",
      pid: 42,
      reason: "process_identity_unconfirmed",
    }));
    const terminateOwnedTree = createPythonOwnedProcessTreeTerminator({
      pythonPath: "python",
      workspaceRoot: "C:/repo",
      allowedKinds: ["managed_workbench_backend"],
      spawnImpl,
    });

    await expect(terminateOwnedTree(42, {
      pid: 42,
      createTime: 123.456,
      executable: "C:/Python/python.exe"
    })).resolves.toBe(false);
  });

  it("does not treat an unverified tree result as successful retirement", async () => {
    const { spawnImpl } = fakeSpawnWithOutput(JSON.stringify({
      status: "unverified",
      pid: 42,
      reason: "child_enumeration_unstable",
    }));
    const terminateOwnedTree = createPythonOwnedProcessTreeTerminator({
      pythonPath: "python",
      workspaceRoot: "C:/repo",
      allowedKinds: ["managed_workbench_backend"],
      spawnImpl,
    });

    await expect(terminateOwnedTree(42, {
      pid: 42,
      createTime: 123.456,
      executable: "C:/Python/python.exe"
    })).resolves.toBe(false);
  });

  it("rejects null, array, and unknown-status tree payloads without throwing", async () => {
    const payloads: unknown[] = [
      null,
      [],
      { status: "future_status", pid: 42 },
      { status: {}, pid: 42 },
    ];
    for (const payload of payloads) {
      const { spawnImpl } = fakeSpawnWithOutput(JSON.stringify(payload));
      const terminateOwnedTree = createPythonOwnedProcessTreeTerminator({
        pythonPath: "python",
        workspaceRoot: "C:/repo",
        allowedKinds: ["managed_workbench_backend"],
        spawnImpl,
      });

      await expect(terminateOwnedTree(42, {
        pid: 42,
        createTime: 123.456,
        executable: "C:/Python/python.exe"
      })).resolves.toBe(false);
    }
  });

  it("requires two stable descendant snapshots before killing the owned tree", async () => {
    const { spawnImpl } = fakeSpawnWithOutput(JSON.stringify({ status: "unverified", pid: 42 }));
    const terminateOwnedTree = createPythonOwnedProcessTreeTerminator({
      pythonPath: "python",
      workspaceRoot: "C:/repo",
      allowedKinds: ["managed_workbench_backend"],
      spawnImpl,
    });

    await expect(terminateOwnedTree(42, {
      pid: 42,
      createTime: 123.456,
      executable: "C:/Python/python.exe"
    })).resolves.toBe(false);

    const script = String(spawnImpl.mock.calls[0]?.[1]?.[1] ?? "");
    expect(script).toContain("def descendants_snapshot(root_process):");
    expect(script).toContain("processes, process_fingerprints = descendants_snapshot(root)");
    expect(script).toContain("verification_processes, verification_fingerprints = descendants_snapshot(root)");
    expect(script).toContain("processes = verification_processes");
    expect(script).toContain("float(process.create_time())");
    expect(script).toContain("process_fingerprints");
    expect(script).toContain("verification_fingerprints");
    expect(script).toContain("if process_fingerprints != verification_fingerprints:");
    expect(script).toContain('emit("unverified", kind=kind, reason="child_enumeration_unstable")');
    expect(script).toContain("fresh_root = psutil.Process(pid)");
    expect(script).toContain("if not identity_matches(fresh_root):");
    expect(script).toContain("root = fresh_root");
    expect(script).toContain("if not process.is_running():");
    expect(script).toContain('emit("unverified", kind=kind, reason="root_identity_changed_before_termination")');
    const unstableIndex = script.indexOf('emit("unverified", kind=kind, reason="child_enumeration_unstable")');
    const freshProcessesIndex = script.indexOf("processes = verification_processes");
    const freshRootIndex = script.indexOf("fresh_root = psutil.Process(pid)");
    const rootRecheckIndex = script.indexOf('emit("unverified", kind=kind, reason="root_identity_changed_before_termination")');
    const rootReplaceIndex = script.indexOf("root = fresh_root");
    const runningCheckIndex = script.indexOf("if not process.is_running():");
    const terminateIndex = script.indexOf("process.terminate()");
    expect(unstableIndex).toBeGreaterThanOrEqual(0);
    expect(freshProcessesIndex).toBeGreaterThan(unstableIndex);
    expect(freshRootIndex).toBeGreaterThan(freshProcessesIndex);
    expect(rootRecheckIndex).toBeGreaterThan(unstableIndex);
    expect(rootReplaceIndex).toBeGreaterThan(rootRecheckIndex);
    expect(runningCheckIndex).toBeGreaterThan(rootReplaceIndex);
    expect(terminateIndex).toBeGreaterThan(rootRecheckIndex);
    expect(terminateIndex).toBeGreaterThan(runningCheckIndex);
  });

  it("does not treat a still-alive tree result as successful retirement", async () => {
    const { spawnImpl } = fakeSpawnWithOutput(JSON.stringify({
      status: "still_alive",
      pid: 42,
      remainingPids: [43]
    }));
    const terminateOwnedTree = createPythonOwnedProcessTreeTerminator({
      pythonPath: "python",
      workspaceRoot: "C:/repo",
      allowedKinds: ["managed_workbench_backend"],
      spawnImpl
    });

    await expect(terminateOwnedTree(42, {
      pid: 42,
      createTime: 123.456,
      executable: "C:/Python/python.exe"
    })).resolves.toBe(false);
  });

  it("accepts launcher-api sized payloads that exceed the default 64KB cap", async () => {
    const payload = "x".repeat(DEFAULT_PYTHON_JSON_BRIDGE_MAX_BYTES + 1024);
    const { spawnImpl } = fakeSpawnWithOutput(payload);
    const raw = await runPythonJsonBridge({
      pythonPath: "python",
      args: ["--action", "launcher-api"],
      cwd: "C:/repo",
      spawnImpl,
      failureLabel: "launcher api bridge",
      maxBytes: LAUNCHER_API_JSON_BRIDGE_MAX_BYTES,
      timeoutMs: 5_000,
      killPolicy: "child",
    });
    expect(raw).toHaveLength(payload.length);
    expect(LAUNCHER_API_JSON_BRIDGE_MAX_BYTES).toBeGreaterThan(DEFAULT_PYTHON_JSON_BRIDGE_MAX_BYTES);
  });

  it("kills the directly-owned child and rejects payloads over the default cap", async () => {
    const payload = "x".repeat(DEFAULT_PYTHON_JSON_BRIDGE_MAX_BYTES + 1024);
    const { kill, spawnImpl } = fakeSpawnWithOutput(payload);
    await expect(
      runPythonJsonBridge({
        pythonPath: "python",
        args: ["--action", "status"],
        cwd: "C:/repo",
        spawnImpl,
        failureLabel: "launcher api bridge",
        timeoutMs: 5_000,
        killPolicy: "child",
      })
    ).rejects.toMatchObject({ code: "output_limit" });
    expect(kill).toHaveBeenCalledTimes(1);
  });

  it("bounds a child that never exits after timeout", async () => {
    vi.useFakeTimers();
    try {
      const { kill, spawnImpl } = hangingSpawn();
      const result = runPythonJsonBridge({
        pythonPath: "python",
        args: ["--action", "status"],
        cwd: "C:/repo",
        spawnImpl,
        failureLabel: "status bridge",
        timeoutMs: 20,
        terminationGraceMs: 10,
        killPolicy: "child",
      });
      const rejection = expect(result).rejects.toMatchObject({ code: "timeout" });
      await vi.advanceTimersByTimeAsync(30);
      await rejection;
      expect(kill).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("marks a timed-out mutation as uncertain instead of retryable timeout", async () => {
    vi.useFakeTimers();
    try {
      const { spawnImpl } = hangingSpawn({ exitOnKill: true });
      const result = runPythonJsonBridge({
        pythonPath: "python",
        args: ["--action", "mutation"],
        cwd: "C:/repo",
        spawnImpl,
        failureLabel: "mutation bridge",
        timeoutMs: 20,
        killPolicy: "child",
        mutation: true,
      });
      const rejection = expect(result).rejects.toMatchObject({
        code: "uncertain_mutation",
        causeCode: "timeout",
      });
      await vi.advanceTimersByTimeAsync(20);
      await rejection;
    } finally {
      vi.useRealTimers();
    }
  });

  it("supports external abort and settles once after the child exits", async () => {
    const controller = new AbortController();
    const { kill, spawnImpl } = hangingSpawn({ exitOnKill: true });
    const result = runPythonJsonBridge({
      pythonPath: "python",
      args: ["--action", "status"],
      cwd: "C:/repo",
      spawnImpl,
      failureLabel: "status bridge",
      timeoutMs: 5_000,
      signal: controller.signal,
      killPolicy: "child",
    });
    controller.abort();
    await expect(result).rejects.toMatchObject({ code: "aborted" });
    expect(kill).toHaveBeenCalledTimes(1);
  });

  it("requires an explicit terminator for owned-tree policy", async () => {
    const { spawnImpl } = hangingSpawn();
    await expect(
      runPythonJsonBridge({
        pythonPath: "python",
        args: ["--action", "status"],
        cwd: "C:/repo",
        spawnImpl,
        failureLabel: "status bridge",
        timeoutMs: 5_000,
        killPolicy: "owned-tree",
      })
    ).rejects.toThrow(/requires an explicit owned-tree terminator/);
    expect(spawnImpl).not.toHaveBeenCalled();
  });

  it("uses only the injected terminator for an owned tree", async () => {
    vi.useFakeTimers();
    try {
      const { child, kill, spawnImpl } = hangingSpawn();
      const terminateOwnedTree = vi.fn();
      const result = runPythonJsonBridge({
        pythonPath: "python",
        args: ["--action", "status"],
        cwd: "C:/repo",
        spawnImpl,
        failureLabel: "status bridge",
        timeoutMs: 20,
        terminationGraceMs: 10,
        killPolicy: "owned-tree",
        terminateOwnedTree,
      });
      const rejection = expect(result).rejects.toMatchObject({ code: "timeout" });
      await vi.advanceTimersByTimeAsync(30);
      await rejection;
      expect(terminateOwnedTree).toHaveBeenCalledTimes(1);
      expect(terminateOwnedTree).toHaveBeenCalledWith(child);
      expect(kill).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("keeps a no-kill policy bounded without terminating the child", async () => {
    vi.useFakeTimers();
    try {
      const { kill, spawnImpl } = hangingSpawn();
      const result = runPythonJsonBridge({
        pythonPath: "python",
        args: ["--action", "status"],
        cwd: "C:/repo",
        spawnImpl,
        failureLabel: "status bridge",
        timeoutMs: 20,
        terminationGraceMs: 10,
        killPolicy: "none",
      });
      const rejection = expect(result).rejects.toMatchObject({ code: "timeout" });
      await vi.advanceTimersByTimeAsync(29);
      expect(kill).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(1);
      await rejection;
    } finally {
      vi.useRealTimers();
    }
  });

  it("classifies child process errors instead of leaking raw errors", async () => {
    const child = {
      pid: 44,
      kill: vi.fn(),
      once: (event: string, listener: (...args: unknown[]) => void) => {
        if (event === "error") {
          queueMicrotask(() => listener(new Error("spawn failed")));
        }
        return child;
      },
      stdout: { on: () => child.stdout },
      stderr: { on: () => child.stderr },
    };
    await expect(
      runPythonJsonBridge({
        pythonPath: "python",
        args: ["--action", "status"],
        cwd: "C:/repo",
        spawnImpl: vi.fn(() => child),
        failureLabel: "status bridge",
        timeoutMs: 5_000,
        killPolicy: "child",
      })
    ).rejects.toMatchObject({ code: "nonzero_exit" });
  });

  it("surfaces a JSON failure message from a nonzero exit", async () => {
    const { spawnImpl } = fakeSpawnWithOutput(JSON.stringify({
      schemaVersion: 1,
      ok: false,
      message: "EBUSY stale-launcher.lock",
    }), 1);
    await expect(
      runPythonJsonBridge({
        pythonPath: "python",
        args: ["--action", "ensure-latest-launcher"],
        cwd: "C:/repo",
        spawnImpl,
        failureLabel: "latest launcher ensure",
        timeoutMs: 5_000,
        killPolicy: "child",
      })
    ).rejects.toThrow("EBUSY stale-launcher.lock");
  });

  it("keeps a stderr tail when a nonzero exit has no JSON message", () => {
    expect(pythonJsonBridgeFailureMessage("", "copyfile EBUSY", "exited with code 1")).toBe("copyfile EBUSY");
    expect(pythonJsonBridgeFailureMessage("not-json", "", "exited with code 1")).toBe("exited with code 1");
  });

  it("classifies nonzero exit and malformed JSON", async () => {
    const { spawnImpl } = fakeSpawnWithOutput("", 7);
    await expect(
      runPythonJsonBridge({
        pythonPath: "python",
        args: ["--action", "status"],
        cwd: "C:/repo",
        spawnImpl,
        failureLabel: "status bridge",
        timeoutMs: 5_000,
        killPolicy: "child",
      })
    ).rejects.toMatchObject({ code: "nonzero_exit" });
    expect(() => parsePythonJsonBridgePayload("{", "status bridge")).toThrowError(PythonJsonBridgeError);
    try {
      parsePythonJsonBridgePayload("{", "status bridge");
    } catch (error: unknown) {
      expect(error).toMatchObject({ code: "invalid_payload" });
    }
  });
});

describe("launcherApiBridgeTimeoutMs", () => {
  it("allows the native build metadata read without widening ordinary freshness requests", () => {
    expect(launcherApiBridgeTimeoutMs("freshness?shellKind=packaged", "GET")).toBe(PYTHON_JSON_BRIDGE_COMMAND_TIMEOUT_MS);
    expect(launcherApiBridgeTimeoutMs("freshness?shellKind=unpackaged", "GET")).toBe(PYTHON_JSON_BRIDGE_COMMAND_TIMEOUT_MS);
    expect(launcherApiBridgeTimeoutMs("freshness", "GET")).toBe(PYTHON_JSON_BRIDGE_QUERY_TIMEOUT_MS);
    expect(launcherApiBridgeTimeoutMs("freshness?shellKind=invalid", "GET")).toBe(PYTHON_JSON_BRIDGE_QUERY_TIMEOUT_MS);
  });
  it("keeps ordinary reads on the query budget", () => {
    expect(launcherApiBridgeTimeoutMs("status", "GET")).toBe(PYTHON_JSON_BRIDGE_QUERY_TIMEOUT_MS);
  });

  it.each(["branch-instances", "branch-instances?runtimeOnly=true"])("allows %s to finish after the ordinary query deadline", async path => {
    vi.useFakeTimers();
    try {
      const output = JSON.stringify({ ok: true, payload: { items: [{ id: "worktree:target" }] } });
      const { kill, spawnImpl } = fakeSpawnWithOutput(output, 0, 6_000);
      const result = runPythonJsonBridge({
        pythonPath: "python",
        args: ["--action", "launcher-api", "--launcher-api-path", path],
        cwd: "C:/repo",
        spawnImpl,
        failureLabel: "launcher inventory bridge",
        timeoutMs: launcherApiBridgeTimeoutMs(path, "GET"),
        killPolicy: "child",
      });
      const outcome = result.then(value => value, error => error);
      await vi.advanceTimersByTimeAsync(6_000);
      expect(await outcome).toBe(output);
      expect(kill).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it("still terminates an inventory bridge that exceeds the bounded command budget", async () => {
    vi.useFakeTimers();
    try {
      const { kill, spawnImpl } = hangingSpawn({ exitOnKill: true });
      const result = runPythonJsonBridge({
        pythonPath: "python",
        args: ["--action", "launcher-api", "--launcher-api-path", "branch-instances"],
        cwd: "C:/repo",
        spawnImpl,
        failureLabel: "launcher inventory bridge",
        timeoutMs: launcherApiBridgeTimeoutMs("branch-instances", "GET"),
        killPolicy: "child",
      });
      const outcome = result.then(value => value, error => error);
      await vi.advanceTimersByTimeAsync(PYTHON_JSON_BRIDGE_COMMAND_TIMEOUT_MS - 1);
      expect(kill).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(1);
      expect(await outcome).toMatchObject({ code: "timeout" });
      expect(kill).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("gives the cleanup-metadata read the command budget", () => {
    // Spawning a fresh bridge plus the git ancestry scan exceeds the 5s
    // query budget on real repos and dead-ends the cleanup confirm dialog.
    expect(launcherApiBridgeTimeoutMs("branch-instances?cleanupMetadata=1", "GET")).toBe(
      PYTHON_JSON_BRIDGE_COMMAND_TIMEOUT_MS
    );
    expect(launcherApiBridgeTimeoutMs("branch-instances/cleanup-metadata", "POST")).toBe(
      PYTHON_JSON_BRIDGE_COMMAND_TIMEOUT_MS
    );
  });

  it.each([
    "branch-instances?runtimeOnly=true",
    "branch-instances?runtimeOnly=true&cleanupMetadata=1",
    "branch-instances?cleanupMetadata=1&runtimeOnly=true",
  ])("keeps the inventory budget for query variants: %s", path => {
    expect(launcherApiBridgeTimeoutMs(path, "GET")).toBe(PYTHON_JSON_BRIDGE_COMMAND_TIMEOUT_MS);
    expect(launcherApiBridgeTimeoutMs("status?runtimeOnly=true", "GET")).toBe(PYTHON_JSON_BRIDGE_QUERY_TIMEOUT_MS);
  });

  it("keeps the heavy launcher mutations on their own budgets", () => {
    expect(launcherApiBridgeTimeoutMs("branch-instances/cleanup", "POST")).toBe(
      PYTHON_JSON_BRIDGE_ISOLATED_STOP_TIMEOUT_MS
    );
    expect(launcherApiBridgeTimeoutMs("maintenance/reset/apply", "POST")).toBe(
      PYTHON_JSON_BRIDGE_MAINTENANCE_TIMEOUT_MS
    );
    expect(launcherApiBridgeTimeoutMs("branch-instances/start", "POST")).toBe(
      PYTHON_JSON_BRIDGE_COMMAND_TIMEOUT_MS
    );
  });
});
