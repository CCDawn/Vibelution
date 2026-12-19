import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it, vi } from "vitest";

import {
  DEFERRED_RESTART_CLAIMED_STALE_MS,
  DEFERRED_RESTART_INTENT_MAX_AGE_MS,
  DEFERRED_RESTART_MAX_BOUNCED_SUBMISSIONS,
  DEFERRED_RESTART_RETRY_BASE_DELAY_MS,
  deferredRestartWaitsForIdle,
  fulfillDeferredRestartIntentOnce,
  findReusableDeferredRestartIntentById,
  listDeferredRestartIntents,
  pruneTerminalDeferredRestartIntents,
  supersedePendingDeferredRestartIntents,
  upsertPendingDeferredRestartIntent,
  type DeferredRestartIntent
} from "../src/lifecycle/deferredRestartIntents.js";

const NOW_MS = Date.parse("2026-09-16T02:00:00.000Z");

function makeWorkspace(): { root: string; runtimeManagerDir: string; intentsDir: string } {
  const root = mkdtempSync(join(tmpdir(), "vibelution-deferred-restart-"));
  const runtimeManagerDir = join(root, ".runtime", "runtime-manager");
  const intentsDir = join(runtimeManagerDir, "restart-intents");
  mkdirSync(intentsDir, { recursive: true });
  return { root, runtimeManagerDir, intentsDir };
}

function intentPayload(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  const createdAt = new Date(NOW_MS - 60_000).toISOString();
  return {
    intentId: "intent_20260916T015900Z_aaaaaaaa",
    target: "workbench_restart",
    reason: "1 active work item(s) block lifecycle commands.",
    requestedBy: "electron_main",
    sourceCommandId: "cmd-1",
    status: "pending",
    createdAt,
    updatedAt: createdAt,
    attempts: 0,
    failureCount: 0,
    lastError: "",
    nextAllowedAt: "",
    payload: { action: "restart_workbench" },
    ...overrides
  };
}

function writeIntent(intentsDir: string, payload: Record<string, unknown>): string {
  const path = join(intentsDir, `${String(payload.intentId)}.json`);
  writeFileSync(path, JSON.stringify(payload, null, 2), "utf8");
  return path;
}

function readIntent(intentsDir: string, intentId: string): DeferredRestartIntent {
  return JSON.parse(readFileSync(join(intentsDir, `${intentId}.json`), "utf8")) as DeferredRestartIntent;
}

describe("fulfillDeferredRestartIntentOnce", () => {
  it("excludes pre-attachment requests from fulfillment admission and accepts a fresh restart", async () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      const old = writeIntent(intentsDir, intentPayload({ intentId: "old" }));
      const invalid = writeIntent(intentsDir, intentPayload({ intentId: "unknown-date", createdAt: "unknown" }));
      const before = [readFileSync(old, "utf8"), readFileSync(invalid, "utf8")];
      const submitRestart = vi.fn(async () => ({ accepted: true }));
      const input = { workspaceRoot: root, runtimeManagerDir, listActiveWork: () => [], submitRestart,
        now: () => NOW_MS + 1000, notBefore: NOW_MS };
      await expect(fulfillDeferredRestartIntentOnce(input)).resolves.toEqual({ status: "none" });
      expect(submitRestart).not.toHaveBeenCalled();
      writeIntent(intentsDir, intentPayload({ intentId: "fresh", createdAt: new Date(NOW_MS + 1).toISOString() }));
      await expect(fulfillDeferredRestartIntentOnce(input)).resolves.toEqual({ status: "fulfilled", intentId: "fresh" });
      expect(submitRestart).toHaveBeenCalledOnce();
      expect([readFileSync(old, "utf8"), readFileSync(invalid, "utf8")]).toEqual(before);
    } finally { rmSync(root, { recursive: true, force: true }); }
  });
  it("does nothing when no intents are queued", async () => {
    const { root, runtimeManagerDir } = makeWorkspace();
    try {
      const submitRestart = vi.fn();
      const outcome = await fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: () => [],
        submitRestart,
        now: () => NOW_MS
      });
      expect(outcome).toEqual({ status: "none" });
      expect(submitRestart).not.toHaveBeenCalled();
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("expires intents older than the fulfilment window without restarting", async () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      const createdAt = new Date(NOW_MS - DEFERRED_RESTART_INTENT_MAX_AGE_MS - 60_000).toISOString();
      writeIntent(intentsDir, intentPayload({ intentId: "intent_expired", createdAt, updatedAt: createdAt }));
      const submitRestart = vi.fn();
      const outcome = await fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: () => [],
        submitRestart,
        now: () => NOW_MS
      });
      expect(outcome).toEqual({ status: "expired", intentIds: ["intent_expired"] });
      expect(submitRestart).not.toHaveBeenCalled();
      expect(readIntent(intentsDir, "intent_expired").status).toBe("expired");
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("keeps the intent pending while active work still blocks", async () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      writeIntent(intentsDir, intentPayload());
      const submitRestart = vi.fn();
      const outcome = await fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: async () => [{ kind: "chat_turn", runId: "run-1" }],
        submitRestart,
        now: () => NOW_MS
      });
      expect(outcome).toEqual({ status: "blocked", activeWorkCount: 1 });
      expect(submitRestart).not.toHaveBeenCalled();
      expect(readIntent(intentsDir, "intent_20260916T015900Z_aaaaaaaa").status).toBe("pending");
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it.each([false, true])("does not claim a superseded intent after the work probe settles (pruned=%s)", async prune => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      const path = writeIntent(intentsDir, intentPayload({ intentId: "old" }));
      const submitRestart = vi.fn();
      let confirmIdle!: (items: readonly unknown[]) => void;
      const listActiveWork = vi.fn(() => new Promise<readonly unknown[]>(resolve => { confirmIdle = resolve; }));
      const outcome = fulfillDeferredRestartIntentOnce({ workspaceRoot: root, runtimeManagerDir,
        listActiveWork, submitRestart, now: () => NOW_MS });
      await vi.waitFor(() => expect(listActiveWork).toHaveBeenCalledOnce());
      supersedePendingDeferredRestartIntents({ workspaceRoot: root, runtimeManagerDir, reason: "Explicit stop completed." });
      if (prune) pruneTerminalDeferredRestartIntents({ runtimeManagerDir });
      writeIntent(intentsDir, intentPayload({ intentId: "new" }));
      confirmIdle([]);

      await expect(outcome).resolves.toEqual({ status: "none" });
      expect(submitRestart).not.toHaveBeenCalled();
      if (prune) expect(existsSync(path)).toBe(false);
      else expect(readIntent(intentsDir, "old").status).toBe("superseded");
      expect(readIntent(intentsDir, "new").status).toBe("pending");
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("restarts through the injected submit and settles the oldest intent", async () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      writeIntent(intentsDir, intentPayload());
      writeIntent(
        intentsDir,
        intentPayload({ intentId: "intent_20260916T015910Z_bbbbbbbb", sourceCommandId: "cmd-2" })
      );
      const submitRestart = vi.fn().mockResolvedValue({
        accepted: true,
        operation: "restart",
        commandId: "cmd_deferred"
      });
      const outcome = await fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: () => [],
        submitRestart,
        now: () => NOW_MS
      });
      expect(outcome).toEqual({ status: "fulfilled", intentId: "intent_20260916T015900Z_aaaaaaaa" });
      expect(submitRestart).toHaveBeenCalledTimes(1);
      const settled = readIntent(intentsDir, "intent_20260916T015900Z_aaaaaaaa");
      expect(settled).toMatchObject({
        status: "completed",
        attempts: 1,
        claimedBy: "electron_main"
      });
      expect(readIntent(intentsDir, "intent_20260916T015910Z_bbbbbbbb").status).toBe("pending");
      expect(listDeferredRestartIntents(runtimeManagerDir)).toHaveLength(2);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("puts the intent back to pending when the restart raced back into the guard", async () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      writeIntent(intentsDir, intentPayload());
      const outcome = await fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: () => [],
        submitRestart: async () => ({ accepted: true, code: "restart_queued", message: "still blocked" }),
        now: () => NOW_MS
      });
      expect(outcome).toEqual({ status: "requeued", intentId: "intent_20260916T015900Z_aaaaaaaa" });
      const settled = readIntent(intentsDir, "intent_20260916T015900Z_aaaaaaaa");
      expect(settled.status).toBe("pending");
      expect(settled.attempts).toBe(1);
      expect(String(settled.message || "")).toContain("queued");
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("fails the intent when the restart command throws", async () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      writeIntent(intentsDir, intentPayload());
      const outcome = await fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: () => [],
        submitRestart: async () => {
          throw new Error("launcher backend is not available");
        },
        now: () => NOW_MS
      });
      expect(outcome).toEqual({
        status: "failed",
        intentId: "intent_20260916T015900Z_aaaaaaaa",
        message: "launcher backend is not available"
      });
      const settled = readIntent(intentsDir, "intent_20260916T015900Z_aaaaaaaa");
      expect(settled.status).toBe("failed");
      expect(settled.attempts).toBe(1);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("fails unsupported intent actions without restarting", async () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      writeIntent(intentsDir, intentPayload({ payload: { action: "reopen_after_close" } }));
      const submitRestart = vi.fn();
      const outcome = await fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: () => [],
        submitRestart,
        now: () => NOW_MS
      });
      expect(outcome).toMatchObject({ status: "failed", intentId: "intent_20260916T015900Z_aaaaaaaa" });
      expect(submitRestart).not.toHaveBeenCalled();
      expect(readIntent(intentsDir, "intent_20260916T015900Z_aaaaaaaa").status).toBe("failed");
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("ignores intents that target other supervisors", async () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      writeIntent(intentsDir, intentPayload({ target: "self_evolution_run", payload: { action: "restart_self_evolution" } }));
      const submitRestart = vi.fn();
      const outcome = await fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: () => [],
        submitRestart,
        now: () => NOW_MS
      });
      expect(outcome).toEqual({ status: "none" });
      expect(submitRestart).not.toHaveBeenCalled();
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });
});

describe("supersedePendingDeferredRestartIntents", () => {
  it("supersedes only pending restart intents", () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      writeIntent(intentsDir, intentPayload());
      writeIntent(intentsDir, intentPayload({ intentId: "intent_claimed", status: "claimed" }));
      writeIntent(intentsDir, intentPayload({ intentId: "intent_done", status: "completed" }));
      writeIntent(intentsDir, intentPayload({ intentId: "intent_foreign", target: "other_target" }));
      const superseded = supersedePendingDeferredRestartIntents({
        workspaceRoot: root,
        runtimeManagerDir,
        reason: "Superseded by accepted restart command.",
        now: () => NOW_MS
      });
      expect(superseded).toEqual(["intent_20260916T015900Z_aaaaaaaa"]);
      expect(readIntent(intentsDir, "intent_20260916T015900Z_aaaaaaaa").status).toBe("superseded");
      expect(readIntent(intentsDir, "intent_claimed").status).toBe("claimed");
      expect(readIntent(intentsDir, "intent_done").status).toBe("completed");
      expect(readIntent(intentsDir, "intent_foreign").status).toBe("pending");
      expect(readdirSync(intentsDir).filter((name) => name.endsWith(".tmp"))).toEqual([]);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });
});

describe("pruneTerminalDeferredRestartIntents", () => {
  it("deletes settled restart intents and keeps live or foreign-target ones", () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      // Distinct creation times fix the list order the prune reports.
      writeIntent(intentsDir, intentPayload({ intentId: "intent_done", status: "completed", createdAt: "2026-09-16T01:56:00.000Z" }));
      writeIntent(intentsDir, intentPayload({ intentId: "intent_failed", status: "failed", createdAt: "2026-09-16T01:57:00.000Z" }));
      writeIntent(intentsDir, intentPayload({ intentId: "intent_expired", status: "expired", createdAt: "2026-09-16T01:58:00.000Z" }));
      writeIntent(intentsDir, intentPayload({ intentId: "intent_superseded", status: "superseded", createdAt: "2026-09-16T01:55:00.000Z" }));
      writeIntent(intentsDir, intentPayload({ intentId: "intent_pending", status: "pending" }));
      writeIntent(intentsDir, intentPayload({ intentId: "intent_claimed", status: "claimed" }));
      writeIntent(intentsDir, intentPayload({ intentId: "intent_foreign", target: "other_target", status: "failed" }));
      const pruned = pruneTerminalDeferredRestartIntents({ runtimeManagerDir });
      expect(pruned).toEqual([
        "intent_superseded", "intent_done", "intent_failed", "intent_expired"
      ]);
      expect(existsSync(join(intentsDir, "intent_done.json"))).toBe(false);
      expect(existsSync(join(intentsDir, "intent_failed.json"))).toBe(false);
      expect(existsSync(join(intentsDir, "intent_expired.json"))).toBe(false);
      expect(existsSync(join(intentsDir, "intent_superseded.json"))).toBe(false);
      expect(readIntent(intentsDir, "intent_pending").status).toBe("pending");
      expect(readIntent(intentsDir, "intent_claimed").status).toBe("claimed");
      // Another supervisor's terminal intents are not ours to collect.
      expect(existsSync(join(intentsDir, "intent_foreign.json"))).toBe(true);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("is empty and silent when the intents directory is absent", () => {
    const { root, runtimeManagerDir } = makeWorkspace();
    try {
      expect(pruneTerminalDeferredRestartIntents({ runtimeManagerDir: join(runtimeManagerDir, "missing") })).toEqual([]);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });
});
it("hands the interrupt decision and the claimed intent id to submitRestart", async () => {
  const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
  try {
    writeIntent(intentsDir, intentPayload());
    const submitRestart = vi.fn().mockResolvedValue({ accepted: true });
    const outcome = await fulfillDeferredRestartIntentOnce({
      workspaceRoot: root,
      runtimeManagerDir,
      listActiveWork: async () => [{ kind: "chat_turn", runId: "run-1" }],
      submitRestart,
      interruptActiveWorkFor: (intent) =>
        String((intent as Record<string, unknown>).requestedBy || "").trim().toLowerCase() !== "self_evolution",
      now: () => NOW_MS
    });
    expect(outcome).toEqual({ status: "fulfilled", intentId: "intent_20260916T015900Z_aaaaaaaa" });
    expect(submitRestart).toHaveBeenCalledWith(true, "intent_20260916T015900Z_aaaaaaaa");
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

it("waits for idle when assistant runtime maintenance owns the intent", async () => {
  const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
  try {
    writeIntent(intentsDir, intentPayload({ requestedBy: "assistant" }));
    const submitRestart = vi.fn().mockResolvedValue({ accepted: true });
    const outcome = await fulfillDeferredRestartIntentOnce({
      workspaceRoot: root,
      runtimeManagerDir,
      listActiveWork: async () => [{ kind: "chat_turn", runId: "run-1" }],
      submitRestart,
      interruptActiveWorkFor: intent => !deferredRestartWaitsForIdle(intent.requestedBy),
      now: () => NOW_MS
    });
    expect(outcome).toEqual({ status: "blocked", activeWorkCount: 1 });
    expect(submitRestart).not.toHaveBeenCalled();
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

it("still waits for idle when the intent keeps its idle promise", async () => {
  const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
  try {
    writeIntent(intentsDir, intentPayload({ requestedBy: "self_evolution" }));
    const submitRestart = vi.fn().mockResolvedValue({ accepted: true });
    const outcome = await fulfillDeferredRestartIntentOnce({
      workspaceRoot: root,
      runtimeManagerDir,
      listActiveWork: async () => [{ kind: "chat_turn", runId: "run-1" }],
      submitRestart,
      interruptActiveWorkFor: (intent) =>
        String((intent as Record<string, unknown>).requestedBy || "").trim().toLowerCase() !== "self_evolution",
      now: () => NOW_MS
    });
    expect(outcome).toEqual({ status: "blocked", activeWorkCount: 1 });
    expect(submitRestart).not.toHaveBeenCalled();
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

describe("single-pending coalescing (upsertPendingDeferredRestartIntent)", () => {
  it("reuses the existing pending intent and refreshes only the mutable fields", () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      const first = upsertPendingDeferredRestartIntent({
        runtimeManagerDir,
        reason: "first reason",
        sourceCommandId: "cmd-1",
        now: () => NOW_MS
      });
      expect(first).not.toBeNull();
      const created = readIntent(intentsDir, first!.intentId);
      // Simulate a bounced, retried registration before the next queue attempt.
      writeIntent(intentsDir, { ...created, attempts: 2, failureCount: 1, nextAllowedAt: "2026-09-16T02:00:10.000Z" });

      const second = upsertPendingDeferredRestartIntent({
        runtimeManagerDir,
        reason: "second reason",
        sourceCommandId: "cmd-2",
        requestedBy: "electron_main",
        now: () => NOW_MS + 5_000
      });
      expect(second?.intentId).toBe(first?.intentId);
      expect(second?.path).toBe(first?.path);
      expect(listDeferredRestartIntents(runtimeManagerDir)).toHaveLength(1);
      const updated = readIntent(intentsDir, first!.intentId);
      expect(updated).toMatchObject({
        reason: "second reason",
        sourceCommandId: "cmd-2",
        requestedBy: "electron_main",
        status: "pending",
        createdAt: created.createdAt,
        attempts: 2,
        failureCount: 1,
        nextAllowedAt: "2026-09-16T02:00:10.000Z"
      });
      expect(updated.updatedAt).toBe(new Date(NOW_MS + 5_000).toISOString());
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("classifies only wait-for-idle requesters as non-interrupting", () => {
  expect(deferredRestartWaitsForIdle("self_evolution")).toBe(true);
  expect(deferredRestartWaitsForIdle("assistant")).toBe(true);
  expect(deferredRestartWaitsForIdle("ASSISTANT")).toBe(true);
  expect(deferredRestartWaitsForIdle("electron_main")).toBe(false);
  expect(deferredRestartWaitsForIdle("")).toBe(false);
});

it("never downgrades requestedBy from electron_main to assistant while allowing the upgrade", () => {
  const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
  try {
    const first = upsertPendingDeferredRestartIntent({
      runtimeManagerDir,
      reason: "operator queued",
      sourceCommandId: "cmd-op",
      requestedBy: "electron_main",
      now: () => NOW_MS
    });
    expect(first).not.toBeNull();
    const downgraded = upsertPendingDeferredRestartIntent({
      runtimeManagerDir,
      reason: "assistant maintenance queued",
      sourceCommandId: "cmd-assistant",
      requestedBy: "assistant",
      now: () => NOW_MS + 2_000
    });
    expect(downgraded?.intentId).toBe(first?.intentId);
    expect(readIntent(intentsDir, first!.intentId)).toMatchObject({
      requestedBy: "electron_main",
      reason: "assistant maintenance queued",
      sourceCommandId: "cmd-assistant"
    });

    const assistantRoot = makeWorkspace();
    try {
      const assistantFirst = upsertPendingDeferredRestartIntent({
        runtimeManagerDir: assistantRoot.runtimeManagerDir,
        reason: "assistant maintenance queued",
        sourceCommandId: "cmd-assistant-1",
        requestedBy: "assistant",
        now: () => NOW_MS
      });
      upsertPendingDeferredRestartIntent({
        runtimeManagerDir: assistantRoot.runtimeManagerDir,
        reason: "operator queued",
        sourceCommandId: "cmd-op-2",
        requestedBy: "electron_main",
        now: () => NOW_MS + 3_000
      });
      expect(readIntent(assistantRoot.intentsDir, assistantFirst!.intentId)).toMatchObject({
        requestedBy: "electron_main",
        reason: "operator queued",
        sourceCommandId: "cmd-op-2"
      });
    } finally {
      rmSync(assistantRoot.root, { recursive: true, force: true });
    }
  } finally {
    rmSync(root, { recursive: true, force: true });
  }
});

it("never downgrades requestedBy from electron_main to self_evolution while allowing upgrades", () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      const first = upsertPendingDeferredRestartIntent({
        runtimeManagerDir,
        reason: "operator queued",
        sourceCommandId: "cmd-op",
        requestedBy: "electron_main",
        now: () => NOW_MS
      });
      expect(first).not.toBeNull();
      const downgraded = upsertPendingDeferredRestartIntent({
        runtimeManagerDir,
        reason: "self evolution queued",
        sourceCommandId: "cmd-evo",
        requestedBy: "self_evolution",
        now: () => NOW_MS + 2_000
      });
      expect(downgraded?.intentId).toBe(first?.intentId);
      expect(readIntent(intentsDir, first!.intentId)).toMatchObject({
        requestedBy: "electron_main",
        reason: "self evolution queued",
        sourceCommandId: "cmd-evo",
        updatedAt: new Date(NOW_MS + 2_000).toISOString()
      });

      // Reverse direction: self_evolution may upgrade to electron_main.
      const evoRoot = makeWorkspace();
      try {
        const evoFirst = upsertPendingDeferredRestartIntent({
          runtimeManagerDir: evoRoot.runtimeManagerDir,
          reason: "self evolution queued",
          sourceCommandId: "cmd-evo-1",
          requestedBy: "self_evolution",
          now: () => NOW_MS
        });
        upsertPendingDeferredRestartIntent({
          runtimeManagerDir: evoRoot.runtimeManagerDir,
          reason: "operator queued",
          sourceCommandId: "cmd-op-2",
          requestedBy: "electron_main",
          now: () => NOW_MS + 3_000
        });
        expect(readIntent(evoRoot.intentsDir, evoFirst!.intentId)).toMatchObject({
          requestedBy: "electron_main",
          reason: "operator queued",
          sourceCommandId: "cmd-op-2"
        });
      } finally {
        rmSync(evoRoot.root, { recursive: true, force: true });
      }
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("creates a fresh intent when the only pending one is expired, and never reuses terminal ones", () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      const expiredAt = new Date(NOW_MS - DEFERRED_RESTART_INTENT_MAX_AGE_MS - 60_000).toISOString();
      writeIntent(intentsDir, intentPayload({ intentId: "intent_expired_pending", createdAt: expiredAt, updatedAt: expiredAt }));
      writeIntent(intentsDir, intentPayload({ intentId: "intent_claimed", status: "claimed" }));
      const queued = upsertPendingDeferredRestartIntent({ runtimeManagerDir, reason: "r", sourceCommandId: "cmd-9", now: () => NOW_MS });
      expect(queued?.intentId).not.toBe("intent_expired_pending");
      expect(queued?.intentId).not.toBe("intent_claimed");
      expect(listDeferredRestartIntents(runtimeManagerDir)).toHaveLength(3);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("finds a pending or claimed intent by id and rejects terminal or foreign ones", () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      writeIntent(intentsDir, intentPayload());
      writeIntent(intentsDir, intentPayload({ intentId: "intent_claimed", status: "claimed" }));
      writeIntent(intentsDir, intentPayload({ intentId: "intent_done", status: "completed" }));
      expect(findReusableDeferredRestartIntentById(runtimeManagerDir, "intent_20260916T015900Z_aaaaaaaa")?.status).toBe("pending");
      expect(findReusableDeferredRestartIntentById(runtimeManagerDir, "intent_claimed")?.status).toBe("claimed");
      expect(findReusableDeferredRestartIntentById(runtimeManagerDir, "intent_done")).toBeNull();
      expect(findReusableDeferredRestartIntentById(runtimeManagerDir, "missing")).toBeNull();
      expect(findReusableDeferredRestartIntentById(runtimeManagerDir, "../escape")).toBeNull();
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });
});

describe("bounce accounting and backoff (R4)", () => {
  function bouncedSubmit() {
    return vi.fn(async () => ({ accepted: true, code: "restart_queued", message: "still blocked by active work" }));
  }

  it("records failureCount 1 and a 10s backoff after the first bounce", async () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      writeIntent(intentsDir, intentPayload());
      const outcome = await fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: () => [],
        submitRestart: bouncedSubmit(),
        now: () => NOW_MS
      });
      expect(outcome).toEqual({ status: "requeued", intentId: "intent_20260916T015900Z_aaaaaaaa" });
      const settled = readIntent(intentsDir, "intent_20260916T015900Z_aaaaaaaa");
      expect(settled.status).toBe("pending");
      expect(settled.failureCount).toBe(1);
      expect(settled.attempts).toBe(1);
      expect(settled.nextAllowedAt).toBe(new Date(NOW_MS + DEFERRED_RESTART_RETRY_BASE_DELAY_MS).toISOString());
      expect(String(settled.message || "")).toContain("bounce 1 of 3");
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("doubles the backoff to 20s after the second bounce", async () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      writeIntent(intentsDir, intentPayload({ failureCount: 1, attempts: 1 }));
      const outcome = await fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: () => [],
        submitRestart: bouncedSubmit(),
        now: () => NOW_MS + DEFERRED_RESTART_RETRY_BASE_DELAY_MS
      });
      expect(outcome).toEqual({ status: "requeued", intentId: "intent_20260916T015900Z_aaaaaaaa" });
      const settled = readIntent(intentsDir, "intent_20260916T015900Z_aaaaaaaa");
      expect(settled.failureCount).toBe(2);
      expect(settled.nextAllowedAt)
        .toBe(new Date(NOW_MS + DEFERRED_RESTART_RETRY_BASE_DELAY_MS + 2 * DEFERRED_RESTART_RETRY_BASE_DELAY_MS).toISOString());
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it(`fails the intent after ${DEFERRED_RESTART_MAX_BOUNCED_SUBMISSIONS} bounced submissions`, async () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      writeIntent(intentsDir, intentPayload({ failureCount: 2, attempts: 2 }));
      const outcome = await fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: () => [],
        submitRestart: bouncedSubmit(),
        now: () => NOW_MS + 3 * DEFERRED_RESTART_RETRY_BASE_DELAY_MS
      });
      expect(outcome.status).toBe("failed");
      expect(outcome).toMatchObject({ intentId: "intent_20260916T015900Z_aaaaaaaa" });
      expect(String((outcome as { message: string }).message))
        .toContain(`gave up after ${DEFERRED_RESTART_MAX_BOUNCED_SUBMISSIONS} bounced submissions`);
      const settled = readIntent(intentsDir, "intent_20260916T015900Z_aaaaaaaa");
      expect(settled.status).toBe("failed");
      expect(settled.failureCount).toBe(3);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("skips pending intents inside their backoff window and claims them once it elapses", async () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      writeIntent(intentsDir, intentPayload({
        failureCount: 1,
        attempts: 1,
        nextAllowedAt: new Date(NOW_MS + DEFERRED_RESTART_RETRY_BASE_DELAY_MS).toISOString()
      }));
      const submitRestart = vi.fn(async () => ({ accepted: true }));
      const blockedOutcome = await fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: () => [],
        submitRestart,
        now: () => NOW_MS
      });
      expect(blockedOutcome).toEqual({ status: "none" });
      expect(submitRestart).not.toHaveBeenCalled();
      expect(readIntent(intentsDir, "intent_20260916T015900Z_aaaaaaaa").status).toBe("pending");

      await expect(fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: () => [],
        submitRestart,
        now: () => NOW_MS + DEFERRED_RESTART_RETRY_BASE_DELAY_MS + 1
      })).resolves.toEqual({ status: "fulfilled", intentId: "intent_20260916T015900Z_aaaaaaaa" });
      expect(submitRestart).toHaveBeenCalledOnce();
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("does not burn failureCount when plain active work keeps the pass blocked", async () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      writeIntent(intentsDir, intentPayload({ failureCount: 1, attempts: 1 }));
      const submitRestart = vi.fn();
      const outcome = await fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: async () => [{ kind: "chat_turn", runId: "run-1" }],
        submitRestart,
        now: () => NOW_MS
      });
      expect(outcome).toEqual({ status: "blocked", activeWorkCount: 1 });
      expect(submitRestart).not.toHaveBeenCalled();
      const settled = readIntent(intentsDir, "intent_20260916T015900Z_aaaaaaaa");
      expect(settled.status).toBe("pending");
      expect(settled.failureCount).toBe(1);
      expect(settled.attempts).toBe(1);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });
});

describe("shared guard decision deps (R3)", () => {
  it("releases the block through the dead-backend escape and settles once", async () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      writeIntent(intentsDir, intentPayload());
      let runs = 1;
      const settleActiveWorkOnDeadBackend = vi.fn(() => { runs = 0; });
      const submitRestart = vi.fn(async () => ({ accepted: true }));
      const outcome = await fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: async () => (runs > 0 ? [{ kind: "chat_turn", runId: "run-1" }] : []),
        readRegisteredBackendPids: () => [4242],
        pidAlive: () => false,
        settleActiveWorkOnDeadBackend,
        submitRestart,
        now: () => NOW_MS
      });
      expect(outcome).toEqual({ status: "fulfilled", intentId: "intent_20260916T015900Z_aaaaaaaa" });
      expect(settleActiveWorkOnDeadBackend).toHaveBeenCalledOnce();
      expect(submitRestart).toHaveBeenCalledWith(false, "intent_20260916T015900Z_aaaaaaaa");
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("keeps the pass blocked while a registered backend handle is alive", async () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      writeIntent(intentsDir, intentPayload());
      const settleActiveWorkOnDeadBackend = vi.fn();
      const submitRestart = vi.fn();
      const outcome = await fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: async () => [{ kind: "chat_turn", runId: "run-1" }],
        readRegisteredBackendPids: () => [4242],
        pidAlive: (pid) => pid === 4242,
        settleActiveWorkOnDeadBackend,
        submitRestart,
        now: () => NOW_MS
      });
      expect(outcome).toEqual({ status: "blocked", activeWorkCount: 1 });
      expect(settleActiveWorkOnDeadBackend).not.toHaveBeenCalled();
      expect(submitRestart).not.toHaveBeenCalled();
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });
});

describe("stale claim reclamation (R4b)", () => {
  const staleMessage = "Deferred restart fulfilment owner vanished: claimed for more than 20 minutes without settling.";

  it("fails a claimed intent whose owner vanished more than 20 minutes ago", async () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      const claimedAt = new Date(NOW_MS - DEFERRED_RESTART_CLAIMED_STALE_MS - 1_000).toISOString();
      writeIntent(intentsDir, intentPayload({ intentId: "intent_stale_claim", status: "claimed", updatedAt: claimedAt }));
      const outcome = await fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: () => [],
        submitRestart: vi.fn(async () => ({ accepted: true })),
        now: () => NOW_MS
      });
      expect(outcome).toMatchObject({ staleClaimedIds: ["intent_stale_claim"] });
      const settled = readIntent(intentsDir, "intent_stale_claim");
      expect(settled.status).toBe("failed");
      expect(settled.message).toBe(staleMessage);
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("keeps a claimed intent that is younger than the stale window", async () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      const claimedAt = new Date(NOW_MS - DEFERRED_RESTART_CLAIMED_STALE_MS / 2).toISOString();
      writeIntent(intentsDir, intentPayload({ intentId: "intent_fresh_claim", status: "claimed", updatedAt: claimedAt }));
      const outcome = await fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: () => [],
        submitRestart: vi.fn(async () => ({ accepted: true })),
        now: () => NOW_MS
      });
      expect(outcome).toEqual({ status: "none" });
      expect(readIntent(intentsDir, "intent_fresh_claim").status).toBe("claimed");
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("never reclaims an assistant claim, even a stale one", async () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      const claimedAt = new Date(NOW_MS - DEFERRED_RESTART_CLAIMED_STALE_MS - 60_000).toISOString();
      writeIntent(intentsDir, intentPayload({
        intentId: "intent_assistant_claim",
        status: "claimed",
        requestedBy: "assistant",
        updatedAt: claimedAt
      }));
      const outcome = await fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: () => [],
        submitRestart: vi.fn(async () => ({ accepted: true })),
        now: () => NOW_MS
      });
      expect(outcome).toEqual({ status: "none" });
      expect(readIntent(intentsDir, "intent_assistant_claim").status).toBe("claimed");
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("never reclaims a self_evolution claim, even a stale one", async () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      const claimedAt = new Date(NOW_MS - DEFERRED_RESTART_CLAIMED_STALE_MS - 60_000).toISOString();
      writeIntent(intentsDir, intentPayload({
        intentId: "intent_evolution_claim",
        status: "claimed",
        requestedBy: "self_evolution",
        updatedAt: claimedAt
      }));
      const outcome = await fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: () => [],
        submitRestart: vi.fn(async () => ({ accepted: true })),
        now: () => NOW_MS
      });
      expect(outcome).toEqual({ status: "none" });
      expect(readIntent(intentsDir, "intent_evolution_claim").status).toBe("claimed");
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });

  it("falls back to createdAt when a stale claim has no readable updatedAt", async () => {
    const { root, runtimeManagerDir, intentsDir } = makeWorkspace();
    try {
      const createdAt = new Date(NOW_MS - DEFERRED_RESTART_CLAIMED_STALE_MS - 1_000).toISOString();
      writeIntent(intentsDir, intentPayload({
        intentId: "intent_no_updated_at",
        status: "claimed",
        updatedAt: "",
        createdAt
      }));
      const outcome = await fulfillDeferredRestartIntentOnce({
        workspaceRoot: root,
        runtimeManagerDir,
        listActiveWork: () => [],
        submitRestart: vi.fn(async () => ({ accepted: true })),
        now: () => NOW_MS
      });
      expect(outcome).toMatchObject({ staleClaimedIds: ["intent_no_updated_at"] });
      expect(readIntent(intentsDir, "intent_no_updated_at").status).toBe("failed");
    } finally {
      rmSync(root, { recursive: true, force: true });
    }
  });
});
