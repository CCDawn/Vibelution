import { mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterEach, describe, expect, it, vi } from "vitest";
import workRunCases from "../../../tests/fixtures/work_run_activity_cases.json";

import {
  ACTIVE_WORK_STALE_SNAPSHOT_GRACE_MS,
  activeWorkPayloadBlocks,
  evaluateLifecycleActiveWorkBlock,
  finalizeWorkRunsForStoppedBackend,
  listActiveWorkRuns,
  registeredBackendTreePids
} from "../src/process/activeWorkGuard.js";

const tempRoots: string[] = [];

afterEach(() => {
  while (tempRoots.length > 0) {
    rmSync(tempRoots.pop() as string, { recursive: true, force: true });
  }
});

function makeWorkspaceRoot(): string {
  const root = mkdtempSync(join(tmpdir(), "vibelution-active-work-"));
  tempRoots.push(root);
  return root;
}

function writeRun(
  workspaceRoot: string,
  runId: string,
  payload: Record<string, unknown>,
  activeRunId: string,
  kind = "chat_turn"
): void {
  const kindDir = join(workspaceRoot, ".runtime", "runtime-manager", "work_runs", kind);
  mkdirSync(join(kindDir, "runs"), { recursive: true });
  writeFileSync(join(kindDir, "index.json"), JSON.stringify({ activeRunId }), "utf8");
  writeFileSync(join(kindDir, "runs", `${runId}.json`), JSON.stringify({
    runKind: "chat_turn",
    runId,
    status: "running",
    ...payload
  }), "utf8");
}

describe("activeWorkGuard", () => {
  it.each(workRunCases)("matches backend lifecycle protection: $name", ({ snapshot, expected }) => {
    expect(activeWorkPayloadBlocks(snapshot, { ignoreStale: true })).toBe(expected.blocksLifecycle);
  });

  it.each(["force_stopped", "aborted", "canceled", "success", "succeeded", "failure", "error"])("releases settled alias %s without requiring a timestamp", (status) => {
    expect(activeWorkPayloadBlocks({ status }, { ignoreStale: true })).toBe(false);
  });

  it("decodes whitespace and independent end receipts without washing out unknown state", () => {
    expect(activeWorkPayloadBlocks({ status: " ", currentPhase: " completed " })).toBe(false);
    expect(activeWorkPayloadBlocks({ status: "future_status", currentPhase: "completed" })).toBe(true);
    expect(activeWorkPayloadBlocks({ status: "running", finishedAt: " ", endedAt: "2026-10-24T00:00:00Z" })).toBe(false);
  });
  it("ignores blocking snapshots older than the six-hour crash-recovery grace", () => {
    const nowMs = Date.parse("2026-08-21T00:00:00.000Z");
    const stale = new Date(nowMs - ACTIVE_WORK_STALE_SNAPSHOT_GRACE_MS - 1).toISOString();
    const fresh = new Date(nowMs - 60 * 60 * 1000).toISOString();

    expect(activeWorkPayloadBlocks({ status: "running", updatedAt: stale }, { nowMs })).toBe(false);
    expect(activeWorkPayloadBlocks({ status: "running", updatedAt: fresh }, { nowMs })).toBe(true);
    expect(activeWorkPayloadBlocks({ status: "running", startedAt: stale }, { nowMs })).toBe(false);
    expect(activeWorkPayloadBlocks({ status: "running", updatedAt: "not-a-timestamp" }, { nowMs })).toBe(true);
  });

  it("keeps the indexed current run blocking while ignoring stale historical runs", () => {
    const workspaceRoot = makeWorkspaceRoot();
    const stale = new Date(Date.now() - ACTIVE_WORK_STALE_SNAPSHOT_GRACE_MS - 1).toISOString();
    writeRun(workspaceRoot, "old-run", { updatedAt: stale }, "current-run");
    writeRun(workspaceRoot, "current-run", { updatedAt: stale }, "current-run");

    expect(listActiveWorkRuns(workspaceRoot)).toEqual([
      { kind: "chat_turn", runId: "current-run", status: "running", sessionId: "" }
    ]);
  });

  it.each(["formal_run", "source_collection_run"])("includes active %s work in branch update checks", kind => {
    const root = makeWorkspaceRoot();
    writeRun(root, "active", { runKind: kind, updatedAt: new Date().toISOString() }, "active", kind);
    writeRun(root, "finished", { runKind: kind, status: "completed" }, "active", kind);
    expect(listActiveWorkRuns(root)).toEqual([{ kind, runId: "active", status: "running", sessionId: "" }]);
  });

  it("does not let stale historical supervised worktree runs block lifecycle", () => {
    const workspaceRoot = makeWorkspaceRoot();
    const stale = new Date(Date.now() - ACTIVE_WORK_STALE_SNAPSHOT_GRACE_MS - 1).toISOString();
    const kind = "supervised_worktree_evolution_run";

    writeRun(workspaceRoot, "old-run", { runKind: kind, updatedAt: stale }, "current-run", kind);
    writeRun(workspaceRoot, "current-run", { runKind: kind, updatedAt: stale }, "current-run", kind);

    expect(listActiveWorkRuns(workspaceRoot)).toEqual([
      { kind, runId: "current-run", status: "running", sessionId: "" }
    ]);
  });

  it("leaves the crashed chat turn and its active index available to startup recovery", () => {
    const workspaceRoot = makeWorkspaceRoot();
    const kindDir = join(workspaceRoot, ".runtime", "runtime-manager", "work_runs", "chat_turn");
    const recoverable = { runId: "crashed-turn", ownerPid: 1234, ownerCreateTime: 321.5 };
    writeRun(workspaceRoot, "other-turn", { ownerPid: 1234, ownerCreateTime: 999.5 }, recoverable.runId);
    writeRun(workspaceRoot, recoverable.runId, recoverable, recoverable.runId);
    const indexPath = join(kindDir, "index.json");
    const runPath = join(kindDir, "runs", `${recoverable.runId}.json`);
    const indexBefore = readFileSync(indexPath, "utf8");
    const runBefore = readFileSync(runPath, "utf8");

    expect(finalizeWorkRunsForStoppedBackend({
      workspaceRoot,
      recoverableChatTurnOwners: [recoverable, { ...recoverable, runId: "other-turn" }]
    })).toEqual({ settledRunIds: ["other-turn"], clearedIndexKinds: [] });

    expect(readFileSync(indexPath, "utf8")).toBe(indexBefore);
    expect(readFileSync(runPath, "utf8")).toBe(runBefore);
  });
});

describe("registeredBackendTreePids", () => {
  it("collects only the positive backend tree handles", () => {
    expect(registeredBackendTreePids({
      backendPid: 51,
      backendLaunchPid: "not-a-number",
      spawnPid: 0,
      browserWindowPid: 77
    })).toEqual([51]);
  });
});

describe("evaluateLifecycleActiveWorkBlock", () => {
  const blockingRun = { kind: "chat_turn", runId: "run-1", status: "running", sessionId: "s1" };

  it("blocks on active work and stays blocked without guard observations", async () => {
    const decision = await evaluateLifecycleActiveWorkBlock({
      operation: "restart",
      listActiveWork: async () => [blockingRun]
    });
    expect(decision).toMatchObject({
      blocked: true,
      code: "active_work_blocked",
      activeWorkRuns: [blockingRun]
    });
    await expect(evaluateLifecycleActiveWorkBlock({
      operation: "stop",
      listActiveWork: async () => []
    })).resolves.toEqual({ blocked: false, activeWorkRuns: [] });
  });

  it("releases the block through the dead-backend escape and settles the snapshots once", async () => {
    let runs = [blockingRun];
    const settle = vi.fn(() => { runs = []; });
    const decision = await evaluateLifecycleActiveWorkBlock({
      operation: "restart",
      listActiveWork: async () => runs,
      readRegisteredBackendPids: () => [4242, 4243],
      pidAlive: () => false,
      settleActiveWorkOnDeadBackend: settle
    });
    expect(decision).toEqual({ blocked: false, activeWorkRuns: [] });
    expect(settle).toHaveBeenCalledExactlyOnceWith();
  });

  it("keeps the veto while any registered backend handle is alive", async () => {
    const settle = vi.fn();
    const decision = await evaluateLifecycleActiveWorkBlock({
      operation: "stop",
      listActiveWork: async () => [blockingRun],
      readRegisteredBackendPids: () => [4242],
      pidAlive: (pid) => pid === 4242,
      settleActiveWorkOnDeadBackend: settle
    });
    expect(decision.blocked).toBe(true);
    expect(settle).not.toHaveBeenCalled();
  });

  it("keeps the veto when there is no registered handle to prove death", async () => {
    const settle = vi.fn();
    const decision = await evaluateLifecycleActiveWorkBlock({
      operation: "stop",
      listActiveWork: async () => [blockingRun],
      readRegisteredBackendPids: () => [],
      pidAlive: () => false,
      settleActiveWorkOnDeadBackend: settle
    });
    expect(decision.blocked).toBe(true);
    expect(settle).not.toHaveBeenCalled();
  });

  it("keeps the veto when the launcher state cannot be read", async () => {
    const settle = vi.fn();
    const decision = await evaluateLifecycleActiveWorkBlock({
      operation: "stop",
      listActiveWork: async () => [blockingRun],
      readRegisteredBackendPids: () => { throw new Error("state unavailable"); },
      pidAlive: () => false,
      settleActiveWorkOnDeadBackend: settle
    });
    expect(decision.blocked).toBe(true);
    expect(settle).not.toHaveBeenCalled();
  });

  it("stays blocked when the post-escape re-read still reports active work", async () => {
    const settle = vi.fn();
    const decision = await evaluateLifecycleActiveWorkBlock({
      operation: "restart",
      listActiveWork: async () => [blockingRun],
      readRegisteredBackendPids: () => [4242],
      pidAlive: () => false,
      settleActiveWorkOnDeadBackend: settle
    });
    expect(decision.blocked).toBe(true);
    expect(settle).toHaveBeenCalledOnce();
  });
});
