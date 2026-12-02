import { describe, expect, it, vi } from "vitest";

import {
  retireBackendOnDeadline,
  type DeadlineRetirementDecision
} from "../src/lifecycle/mainLine/deadlineRetirement.js";
import type { PythonProcessIdentity } from "../src/process/pythonJsonBridge.js";

const REGISTERED_IDENTITY: PythonProcessIdentity = {
  pid: 4242,
  createTime: 100,
  executable: "C:/Python/pythonw.exe"
};

/** All process operations are injected fakes; no real pid is ever signalled. */
function baseInput(overrides: Partial<Parameters<typeof retireBackendOnDeadline>[0]> = {}) {
  let alive = true;
  return {
    operation: "stop",
    commandId: "cmd_deadline_1",
    operatorInitiated: true,
    registeredPid: 4242,
    expectedIdentity: REGISTERED_IDENTITY,
    port: 8000,
    host: "127.0.0.1",
    // Port answers TCP so the health decision comes from fetchHealth.
    connect: async () => true,
    fetchHealth: async () => ({
      status: 503,
      json: async () => ({ status: "shutting_down" })
    }),
    pidAlive: () => alive,
    captureProcessIdentity: async () => REGISTERED_IDENTITY,
    killPid: () => { alive = false; },
    now: (() => { let tick = 0; return () => (tick += 1_000); })(),
    delay: async () => undefined,
    ...overrides
  };
}

function assertDecisionShape(decision: DeadlineRetirementDecision): void {
  expect(decision).toMatchObject({ pid: expect.any(Number), reason: expect.any(String) });
  expect(String(decision.reason).length).toBeGreaterThan(0);
}

describe("retireBackendOnDeadline", () => {
  it("never touches a process for non-operator commands", async () => {
    const killPid = vi.fn();
    const decision = await retireBackendOnDeadline(baseInput({
      operatorInitiated: false,
      killPid
    }));
    assertDecisionShape(decision);
    expect(decision).toMatchObject({ retired: false, attempted: false, operatorInitiated: false });
    expect(decision.reason).toContain("operator-initiated");
    expect(killPid).not.toHaveBeenCalled();
  });

  it("skips when the launcher state registers no backend pid", async () => {
    const killPid = vi.fn();
    const decision = await retireBackendOnDeadline(baseInput({ registeredPid: 0, killPid }));
    expect(decision.retired).toBe(false);
    expect(decision.reason).toContain("no backend pid");
    expect(killPid).not.toHaveBeenCalled();
  });

  it("skips when the registered pid has already exited", async () => {
    const killPid = vi.fn();
    const decision = await retireBackendOnDeadline(baseInput({ pidAlive: () => false, killPid }));
    expect(decision.retired).toBe(false);
    expect(decision.reason).toContain("already exited");
    expect(killPid).not.toHaveBeenCalled();
  });

  it("never kills a backend whose health check still answers", async () => {
    const killPid = vi.fn();
    const decision = await retireBackendOnDeadline(baseInput({
      fetchHealth: async () => ({
        status: 200,
        json: async () => ({ status: "ok", routesReady: true })
      }),
      killPid
    }));
    expect(decision).toMatchObject({ retired: false, healthConfirmed: true });
    expect(decision.reason).toContain("stays untouched");
    expect(killPid).not.toHaveBeenCalled();
  });

  it("does not kill when the health probe cannot reach the port either without a registration match", async () => {
    // Port unreachable AND identity capture fails: fail closed.
    const killPid = vi.fn();
    const decision = await retireBackendOnDeadline(baseInput({
      connect: async () => false,
      captureProcessIdentity: async () => null,
      killPid
    }));
    expect(decision.retired).toBe(false);
    expect(decision.identityVerified).toBe(false);
    expect(decision.reason).toContain("could not be captured");
    expect(killPid).not.toHaveBeenCalled();
  });

  it("refuses to kill an unregistered port occupant whose identity mismatches the registration", async () => {
    const killPid = vi.fn();
    const decision = await retireBackendOnDeadline(baseInput({
      connect: async () => false,
      captureProcessIdentity: async () => ({
        pid: 4242,
        createTime: 999,
        executable: "C:/Windows/System32/cmd.exe"
      }),
      killPid
    }));
    expect(decision.retired).toBe(false);
    expect(decision.reason).toContain("does not match the registered backend identity");
    expect(killPid).not.toHaveBeenCalled();
  });

  it("terminates the registered pid after verification and confirms its exit", async () => {
    let alive = true;
    const killPid = vi.fn(() => { alive = false; });
    const decision = await retireBackendOnDeadline(baseInput({
      connect: async () => false,
      pidAlive: () => alive,
      killPid
    }));
    expect(killPid).toHaveBeenCalledTimes(1);
    expect(killPid).toHaveBeenCalledWith(4242);
    expect(decision).toMatchObject({
      retired: true,
      attempted: true,
      identityVerified: true,
      healthConfirmed: false,
      operatorInitiated: true
    });
    expect(decision.reason).toContain("terminated the registered backend pid 4242");
  });

  it("reports an unconfirmed kill instead of claiming success", async () => {
    const killPid = vi.fn(() => undefined);
    const decision = await retireBackendOnDeadline(baseInput({
      connect: async () => false,
      killPid,
      pidAlive: () => true
    }));
    expect(killPid).toHaveBeenCalledTimes(1);
    expect(decision).toMatchObject({ retired: false, attempted: true, identityVerified: true });
    expect(decision.reason).toContain("could not confirm its exit");
  });

  it("respects an abort raised before the kill", async () => {
    const controller = new AbortController();
    const killPid = vi.fn(() => undefined);
    const promise = retireBackendOnDeadline(baseInput({
      connect: async () => false,
      signal: controller.signal,
      killPid
    }));
    controller.abort(new Error("caller cancelled"));
    await expect(promise).rejects.toThrow("caller cancelled");
    expect(killPid).not.toHaveBeenCalled();
  });
});
