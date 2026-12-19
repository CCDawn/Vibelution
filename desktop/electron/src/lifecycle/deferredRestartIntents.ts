import { randomUUID } from "node:crypto";
import { mkdirSync, readFileSync, readdirSync, renameSync, unlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import {
  evaluateLifecycleActiveWorkBlock,
  type ActiveWorkRun
} from "../process/activeWorkGuard.js";
import { appendSupervisorEventFallback } from "./supervisorEventFallback.js";

export const DEFERRED_RESTART_INTENTS_DIR_NAME = "restart-intents";
export const DEFERRED_RESTART_INTENT_TARGET = "workbench_restart";
export const DEFERRED_RESTART_INTENT_ACTION = "restart_workbench";
export const DEFERRED_RESTART_FULFILLED_BY = "electron_main";

/**
 * The Python runtime-manager daemon that used to consume these intents is not
 * part of the Electron-owned product path (ADR 0009 I6), so Electron main owns
 * fulfilment now. A pending intent is the durable form of "restart when the
 * active work ends"; honour it while that promise is still meaningful, expire
 * it once it is old enough that firing would surprise the operator.
 */
export const DEFERRED_RESTART_INTENT_MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000;

/** Bounced submissions (restart_queued) tolerated before the intent gives up. */
export const DEFERRED_RESTART_MAX_BOUNCED_SUBMISSIONS = 3;

/**
 * Requesters whose restart is an "when idle" promise, never an operator
 * interrupt. The assistant's host-owned runtime maintenance asks for the same
 * non-interrupting restart that self-evolution already relied on.
 */
export function deferredRestartWaitsForIdle(requestedBy: unknown): boolean {
  const value = String(requestedBy || "").trim().toLowerCase();
  return value === "self_evolution" || value === "assistant";
}

/** Retry delay after the first bounce; doubled per further bounce (10s, 20s). */
export const DEFERRED_RESTART_RETRY_BASE_DELAY_MS = 10_000;

/**
 * A claimed intent whose owner vanished (main process crashed after claiming,
 * before settling) would otherwise stay claimed forever: neither the pending
 * scan nor the terminal prune touches it. Must stay above the main-line
 * command deadline (MAIN_LINE_COMMAND_DEADLINE_MS, 900s) so a live, slow
 * fulfilment command is never reclaimed mid-flight; wait-for-idle claims
 * (self_evolution and assistant) are exempt because they legitimately wait.
 */
export const DEFERRED_RESTART_CLAIMED_STALE_MS = 20 * 60 * 1000;

export type DeferredRestartIntent = Record<string, unknown> & {
  intentId: string;
  status: string;
};

type DeferredRestartFulfillmentStatus =
  | { status: "none" }
  | { status: "expired"; intentIds: string[] }
  | { status: "blocked"; activeWorkCount: number }
  | { status: "fulfilled"; intentId: string }
  | { status: "requeued"; intentId: string }
  | { status: "failed"; intentId: string; message: string };

export type DeferredRestartFulfillmentOutcome = DeferredRestartFulfillmentStatus & {
  /** Claims reclaimed as failed in this same pass (owner vanished). */
  staleClaimedIds?: string[];
};

export type FulfillDeferredRestartIntentInput = {
  workspaceRoot: string;
  runtimeManagerDir: string;
  listActiveWork: () => readonly unknown[] | Promise<readonly unknown[]>;
  submitRestart: (
    interruptActiveWork: boolean,
    /** The claimed intent id, so a bounced submission never queues a duplicate. */
    deferredRestartIntentId: string
  ) => Promise<{ accepted: boolean; code?: string; message?: string }>;
  now?: () => number;
  /** Management-only attachment may fulfil new requests without replaying old ones. */
  notBefore?: number;
  /**
   * Operator-initiated restarts must not queue behind running work. The caller
   * decides per intent which requests may interrupt; self-evolution keeps its
   * "restart when idle" promise, everything else runs now.
   */
  interruptActiveWorkFor?: (intent: DeferredRestartIntent) => boolean;
  /**
   * Shared active-work guard observations: the fulfilment pass must answer
   * "is this restart still blocked" exactly like the restart guard does,
   * including the dead-backend escape that settles stale snapshots when every
   * registered backend handle is verifiably gone.
   */
  readRegisteredBackendPids?: () => readonly number[];
  pidAlive?: (pid: number) => boolean;
  settleActiveWorkOnDeadBackend?: () => void;
};

type IntentStatus = "pending" | "claimed" | "completed" | "failed" | "expired" | "superseded";

/** Terminal intents keep no durable promise; their settle events are already
 * recorded in the supervisor event fallback, so the files are garbage. */
const TERMINAL_INTENT_STATUSES: ReadonlySet<string> = new Set<IntentStatus>([
  "completed", "failed", "expired", "superseded"
]);

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function deferredRestartIntentsDir(runtimeManagerDir: string): string {
  return join(runtimeManagerDir, DEFERRED_RESTART_INTENTS_DIR_NAME);
}

function deferredRestartIntentPath(runtimeManagerDir: string, intentId: string): string {
  return join(deferredRestartIntentsDir(runtimeManagerDir), `${intentId}.json`);
}

function readDeferredRestartIntent(path: string): DeferredRestartIntent | null {
  try {
    const parsed = JSON.parse(readFileSync(path, "utf8")) as unknown;
    if (!isRecord(parsed)) {
      return null;
    }
    const intentId = String(parsed.intentId || "").trim();
    if (!intentId) {
      return null;
    }
    return { ...parsed, intentId, status: String(parsed.status || "").trim().toLowerCase() };
  } catch {
    return null;
  }
}

function writeDeferredRestartIntent(runtimeManagerDir: string, intent: DeferredRestartIntent): void {
  const target = deferredRestartIntentPath(runtimeManagerDir, intent.intentId);
  const temporary = `${target}.${process.pid}.tmp`;
  try {
    mkdirSync(deferredRestartIntentsDir(runtimeManagerDir), { recursive: true });
    writeFileSync(temporary, `${JSON.stringify(intent, null, 2)}\n`, "utf8");
    renameSync(temporary, target);
  } catch {
    // Intent bookkeeping is crash-recovery assistance; it must never break a
    // lifecycle command or the fulfilment poll.
  }
}

function recordIntentEvent(
  workspaceRoot: string,
  intent: DeferredRestartIntent,
  eventCode: string,
  message: string,
  fields: Record<string, unknown> = {}
): void {
  appendSupervisorEventFallback(workspaceRoot, {
    eventCode,
    message,
    fields: {
      intentId: intent.intentId,
      target: String(intent.target || ""),
      status: String(intent.status || ""),
      attempts: Number(intent.attempts || 0),
      ...fields
    }
  });
}

function settleDeferredRestartIntent(input: {
  workspaceRoot: string;
  runtimeManagerDir: string;
  intent: DeferredRestartIntent;
  status: IntentStatus;
  message?: string;
  eventCode?: string;
  eventMessage?: string;
  extra?: Record<string, unknown>;
  now?: () => number;
}): DeferredRestartIntent {
  const now = input.now ?? Date.now;
  const updated: DeferredRestartIntent = {
    ...input.intent,
    ...(input.extra ?? {}),
    status: input.status,
    updatedAt: new Date(now()).toISOString(),
    ...(input.message ? { message: input.message.slice(0, 500) } : {})
  };
  writeDeferredRestartIntent(input.runtimeManagerDir, updated);
  if (input.eventCode) {
    recordIntentEvent(
      input.workspaceRoot,
      updated,
      input.eventCode,
      input.eventMessage || input.message || input.eventCode,
      input.message ? { message: input.message.slice(0, 240) } : {}
    );
  }
  return updated;
}

export function listDeferredRestartIntents(runtimeManagerDir: string): DeferredRestartIntent[] {
  let names: string[] = [];
  try {
    names = readdirSync(deferredRestartIntentsDir(runtimeManagerDir));
  } catch {
    return [];
  }
  const intents: DeferredRestartIntent[] = [];
  for (const name of names) {
    if (!name.endsWith(".json")) {
      continue;
    }
    const intent = readDeferredRestartIntent(join(deferredRestartIntentsDir(runtimeManagerDir), name));
    if (intent) {
      intents.push(intent);
    }
  }
  return intents.sort((left, right) =>
    String(left.createdAt || "").localeCompare(String(right.createdAt || ""))
  );
}

function pendingIntentIsExpired(intent: DeferredRestartIntent, nowMs: number): boolean {
  const createdAtMs = Date.parse(String(intent.createdAt || ""));
  return Number.isFinite(createdAtMs) && nowMs - createdAtMs > DEFERRED_RESTART_INTENT_MAX_AGE_MS;
}

function intentTargetMatches(intent: DeferredRestartIntent): boolean {
  return String(intent.target || "") === DEFERRED_RESTART_INTENT_TARGET;
}

/** A pending intent in its exponential backoff window must not be claimed yet. */
function pendingIntentBackoffNotElapsed(intent: DeferredRestartIntent, nowMs: number): boolean {
  const nextAllowedAtMs = Date.parse(String(intent.nextAllowedAt || ""));
  return Number.isFinite(nextAllowedAtMs) && nowMs < nextAllowedAtMs;
}

/** Claim time for staleness: updatedAt, falling back to createdAt; null when neither parses. */
function claimedIntentTimestampMs(intent: DeferredRestartIntent): number | null {
  const updatedAtMs = Date.parse(String(intent.updatedAt || ""));
  if (Number.isFinite(updatedAtMs)) {
    return updatedAtMs;
  }
  const createdAtMs = Date.parse(String(intent.createdAt || ""));
  return Number.isFinite(createdAtMs) ? createdAtMs : null;
}

/**
 * Reclaim claims whose fulfilment owner vanished: a main-process crash between
 * claiming and settling leaves the intent claimed forever (the pending scan and
 * the terminal prune both skip it). Only clearly stale claims are failed, so a
 * live but slow fulfilment command is never reclaimed mid-flight.
 */
function reclaimStaleClaimedDeferredRestartIntents(input: {
  workspaceRoot: string;
  runtimeManagerDir: string;
  now: () => number;
}): string[] {
  const reclaimed: string[] = [];
  for (const intent of listDeferredRestartIntents(input.runtimeManagerDir)) {
    if (intent.status !== "claimed" || !intentTargetMatches(intent)) {
      continue;
    }
    // self_evolution and assistant claims legitimately wait for idle.
    if (deferredRestartWaitsForIdle(intent.requestedBy)) {
      continue;
    }
    const claimedAtMs = claimedIntentTimestampMs(intent);
    if (claimedAtMs === null || input.now() - claimedAtMs <= DEFERRED_RESTART_CLAIMED_STALE_MS) {
      continue;
    }
    const message = "Deferred restart fulfilment owner vanished: claimed for more than 20 minutes without settling.";
    settleDeferredRestartIntent({
      workspaceRoot: input.workspaceRoot,
      runtimeManagerDir: input.runtimeManagerDir,
      intent,
      status: "failed",
      message,
      eventCode: "restart.intent.failed",
      now: input.now
    });
    reclaimed.push(intent.intentId);
  }
  return reclaimed;
}

/**
 * Persist the "restart when active work ends" request with single-pending
 * coalescing: a repeated blocked restart refreshes the one existing pending
 * intent (reason/source/requestedBy/updatedAt) instead of stacking duplicates,
 * keeping createdAt, attempts, failureCount and nextAllowedAt untouched.
 */
export function upsertPendingDeferredRestartIntent(input: {
  runtimeManagerDir: string;
  reason: string;
  sourceCommandId: string;
  requestedBy?: string;
  now?: () => number;
}): { intentId: string; path: string } | null {
  const now = input.now ?? Date.now;
  const reason = String(input.reason || "").trim();
  const sourceCommandId = String(input.sourceCommandId || "").trim();
  const requestedBy = String(input.requestedBy || "electron_main").trim() || "electron_main";
  try {
    const existing = listDeferredRestartIntents(input.runtimeManagerDir).find(
      (intent) => intent.status === "pending" && intentTargetMatches(intent)
        && !pendingIntentIsExpired(intent, now())
    );
    if (existing) {
      // Never downgrade an operator-originated request to a wait-for-idle
      // requester: an operator restart outranks running work while
      // self_evolution and assistant wait for idle. Upgrading either to
      // electron_main stays allowed.
      const existingRequestedBy = String(existing.requestedBy || "").trim();
      const preserveExistingRequestedBy =
        Boolean(existingRequestedBy)
        && !deferredRestartWaitsForIdle(existingRequestedBy)
        && deferredRestartWaitsForIdle(requestedBy);
      const updated: DeferredRestartIntent = {
        ...existing,
        reason,
        sourceCommandId,
        requestedBy: preserveExistingRequestedBy ? existingRequestedBy : requestedBy,
        updatedAt: new Date(now()).toISOString()
      };
      writeDeferredRestartIntent(input.runtimeManagerDir, updated);
      return { intentId: updated.intentId, path: deferredRestartIntentPath(input.runtimeManagerDir, updated.intentId) };
    }
    const intentId = `intent_ts_${now().toString(36)}_${randomUUID().slice(0, 8)}`;
    const timestamp = new Date(now()).toISOString();
    const created: DeferredRestartIntent = {
      intentId,
      target: DEFERRED_RESTART_INTENT_TARGET,
      reason,
      requestedBy,
      sourceCommandId,
      status: "pending",
      createdAt: timestamp,
      updatedAt: timestamp,
      attempts: 0,
      failureCount: 0,
      lastError: "",
      nextAllowedAt: "",
      payload: { action: DEFERRED_RESTART_INTENT_ACTION }
    };
    writeDeferredRestartIntent(input.runtimeManagerDir, created);
    return { intentId, path: deferredRestartIntentPath(input.runtimeManagerDir, created.intentId) };
  } catch {
    // Intent bookkeeping must never break the lifecycle command that queues it.
    return null;
  }
}

/**
 * Find an intent by id for the bounce path: the fulfilment pass claimed this
 * intent and its restart submission was refused, so the restart guard must
 * point back at this exact intent instead of queueing a fresh duplicate.
 * Only pending or claimed intents qualify; terminal ones stay untouched.
 */
export function findReusableDeferredRestartIntentById(
  runtimeManagerDir: string,
  intentId: string
): DeferredRestartIntent | null {
  const normalized = String(intentId || "").trim();
  if (!normalized || /[/\\]|\.\./.test(normalized)) {
    return null;
  }
  const intent = readDeferredRestartIntent(deferredRestartIntentPath(runtimeManagerDir, normalized));
  if (!intent || !intentTargetMatches(intent) || !["pending", "claimed"].includes(intent.status)) {
    return null;
  }
  return intent;
}

function withStaleClaims(
  outcome: DeferredRestartFulfillmentOutcome,
  staleClaimedIds: string[]
): DeferredRestartFulfillmentOutcome {
  return staleClaimedIds.length > 0 ? { ...outcome, staleClaimedIds } : outcome;
}

/**
 * One fulfilment pass for the durable "restart when the active work ends"
 * requests. Mirrors the retired daemon loop: reclaim stale claims, then claim
 * the oldest pending intent, execute through the Electron main-line restart,
 * settle the intent either way. Blocking uses the same guard decision as the
 * restart path (including the dead-backend escape), a bounced submission is
 * retried with exponential backoff up to the bounce limit, and a bounce never
 * queues a duplicate because the claimed intent id rides along.
 */
export async function fulfillDeferredRestartIntentOnce(
  input: FulfillDeferredRestartIntentInput
): Promise<DeferredRestartFulfillmentOutcome> {
  const now = input.now ?? Date.now;
  const staleClaimedIds = reclaimStaleClaimedDeferredRestartIntents({
    workspaceRoot: input.workspaceRoot,
    runtimeManagerDir: input.runtimeManagerDir,
    now
  });
  const pending = listDeferredRestartIntents(input.runtimeManagerDir).filter(
    (intent) => intent.status === "pending" && intentTargetMatches(intent)
      && (input.notBefore === undefined || Date.parse(String(intent.createdAt || "")) >= input.notBefore)
      && !pendingIntentBackoffNotElapsed(intent, now())
  );
  const expiredIds: string[] = [];
  const fresh: DeferredRestartIntent[] = [];
  for (const intent of pending) {
    if (pendingIntentIsExpired(intent, now())) {
      settleDeferredRestartIntent({
        workspaceRoot: input.workspaceRoot,
        runtimeManagerDir: input.runtimeManagerDir,
        intent,
        status: "expired",
        message: "Pending deferred restart expired without restarting the workbench.",
        eventCode: "restart.intent.expired",
        now
      });
      expiredIds.push(intent.intentId);
      continue;
    }
    fresh.push(intent);
  }
  const noFreshIntent: DeferredRestartFulfillmentOutcome = expiredIds.length > 0
    ? { status: "expired", intentIds: expiredIds } : { status: "none" };
  const candidate = fresh[0];
  if (!candidate) return withStaleClaims(noFreshIntent, staleClaimedIds);
  // Same guard decision the restart path makes, including the dead-backend
  // escape: a submission the guard would bounce is never even attempted.
  const decision = await evaluateLifecycleActiveWorkBlock({
    operation: "restart",
    listActiveWork: async () => (await input.listActiveWork()) as ActiveWorkRun[],
    ...(input.readRegisteredBackendPids ? { readRegisteredBackendPids: input.readRegisteredBackendPids } : {}),
    ...(input.pidAlive ? { pidAlive: input.pidAlive } : {}),
    ...(input.settleActiveWorkOnDeadBackend ? { settleActiveWorkOnDeadBackend: input.settleActiveWorkOnDeadBackend } : {})
  });
  const activeWorkCount = decision.activeWorkRuns.length;
  const interruptActiveWork = activeWorkCount > 0 && input.interruptActiveWorkFor?.(candidate) === true;
  if (decision.blocked && !interruptActiveWork) {
    return withStaleClaims({ status: "blocked", activeWorkCount }, staleClaimedIds);
  }
  if (interruptActiveWork) {
    // Explicit operator restarts stop the running work instead of waiting. The
    // interrupted turns are recovered by the existing restart reconciliation,
    // so this only records why the work was cut short.
    recordIntentEvent(
      input.workspaceRoot,
      candidate,
      "workbench.restart_intent_force_interrupt",
      `Deferred restart interrupted ${activeWorkCount} active work run(s) at operator request.`,
      { activeWorkCount }
    );
  }
  // A newer lifecycle command can supersede or prune the selected request
  // during the asynchronous work read. Never claim a replacement by accident.
  const intent = listDeferredRestartIntents(input.runtimeManagerDir).find(item => item.intentId === candidate.intentId);
  if (!intent || JSON.stringify(intent) !== JSON.stringify(candidate) || pendingIntentIsExpired(intent, now())) {
    return withStaleClaims(noFreshIntent, staleClaimedIds);
  }
  const claimed = settleDeferredRestartIntent({
    workspaceRoot: input.workspaceRoot,
    runtimeManagerDir: input.runtimeManagerDir,
    intent,
    status: "claimed",
    eventCode: "restart.intent.claimed",
    eventMessage: "Deferred restart intent claimed by Electron main.",
    extra: {
      attempts: Math.max(0, Number(intent.attempts || 0)) + 1,
      claimedBy: DEFERRED_RESTART_FULFILLED_BY
    },
    now
  });
  const payload = isRecord(intent.payload) ? intent.payload : {};
  if (String(payload.action || "") !== DEFERRED_RESTART_INTENT_ACTION) {
    const message = "Unsupported workbench restart intent action.";
    settleDeferredRestartIntent({
      workspaceRoot: input.workspaceRoot,
      runtimeManagerDir: input.runtimeManagerDir,
      intent: claimed,
      status: "failed",
      message,
      eventCode: "restart.intent.failed",
      now
    });
    recordIntentEvent(input.workspaceRoot, claimed, "workbench.restart_intent_failed", message);
    return withStaleClaims({ status: "failed", intentId: intent.intentId, message }, staleClaimedIds);
  }
  let result: { accepted: boolean; code?: string; message?: string };
  try {
    result = await input.submitRestart(interruptActiveWork, intent.intentId);
  } catch (error: unknown) {
    const message = error instanceof Error ? error.message : String(error);
    settleDeferredRestartIntent({
      workspaceRoot: input.workspaceRoot,
      runtimeManagerDir: input.runtimeManagerDir,
      intent: claimed,
      status: "failed",
      message,
      eventCode: "restart.intent.failed",
      now
    });
    recordIntentEvent(input.workspaceRoot, claimed, "workbench.restart_intent_failed", message);
    return withStaleClaims({ status: "failed", intentId: intent.intentId, message }, staleClaimedIds);
  }
  if (result.accepted && result.code !== "restart_queued") {
    const message = String(result.message || "Deferred workbench restart fulfilled.");
    settleDeferredRestartIntent({
      workspaceRoot: input.workspaceRoot,
      runtimeManagerDir: input.runtimeManagerDir,
      intent: claimed,
      status: "completed",
      message,
      eventCode: "restart.intent.completed",
      now
    });
    recordIntentEvent(input.workspaceRoot, claimed, "workbench.restart_fulfilled_from_intent", message);
    return withStaleClaims({ status: "fulfilled", intentId: intent.intentId }, staleClaimedIds);
  }
  if (result.code === "restart_queued") {
    // Active work resumed between the idle check and the queued command and
    // the guard bounced this exact intent (no duplicate was queued). Bounce
    // accounting: give up after the limit, otherwise retry with backoff.
    // Blocking observed before the claim never reaches this branch, so plain
    // active work never burns failureCount.
    const failureCount = Math.max(0, Number(claimed.failureCount || 0)) + 1;
    const bounceReason = String(result.message || result.code || "active work resumed");
    if (failureCount >= DEFERRED_RESTART_MAX_BOUNCED_SUBMISSIONS) {
      const message = `Deferred restart gave up after ${DEFERRED_RESTART_MAX_BOUNCED_SUBMISSIONS} bounced submissions: ${bounceReason}`;
      settleDeferredRestartIntent({
        workspaceRoot: input.workspaceRoot,
        runtimeManagerDir: input.runtimeManagerDir,
        intent: claimed,
        status: "failed",
        message,
        eventCode: "restart.intent.failed",
        extra: { failureCount },
        now
      });
      recordIntentEvent(input.workspaceRoot, claimed, "workbench.restart_intent_failed", message);
      return withStaleClaims({ status: "failed", intentId: intent.intentId, message }, staleClaimedIds);
    }
    const nextAllowedAt = new Date(
      now() + DEFERRED_RESTART_RETRY_BASE_DELAY_MS * 2 ** (failureCount - 1)
    ).toISOString();
    settleDeferredRestartIntent({
      workspaceRoot: input.workspaceRoot,
      runtimeManagerDir: input.runtimeManagerDir,
      intent: claimed,
      status: "pending",
      message: `Active work resumed before the deferred restart executed; request stays queued `
        + `(bounce ${failureCount} of ${DEFERRED_RESTART_MAX_BOUNCED_SUBMISSIONS}, next attempt not before ${nextAllowedAt}).`,
      extra: { failureCount, nextAllowedAt },
      now
    });
    return withStaleClaims({ status: "requeued", intentId: intent.intentId }, staleClaimedIds);
  }
  const message = String(result.message || result.code || "deferred restart command was not accepted");
  settleDeferredRestartIntent({
    workspaceRoot: input.workspaceRoot,
    runtimeManagerDir: input.runtimeManagerDir,
    intent: claimed,
    status: "failed",
    message,
    eventCode: "restart.intent.failed",
    now
  });
  recordIntentEvent(input.workspaceRoot, claimed, "workbench.restart_intent_failed", message);
  return withStaleClaims({ status: "failed", intentId: intent.intentId, message }, staleClaimedIds);
}

/**
 * Any executed lifecycle command settles the queued restart requests: the
 * operator already got a (re)start or a stop, so a later idle pass must not
 * restart the product again on an old promise.
 */
export function supersedePendingDeferredRestartIntents(input: {
  workspaceRoot: string;
  runtimeManagerDir: string;
  reason: string;
  now?: () => number;
}): string[] {
  const superseded: string[] = [];
  for (const intent of listDeferredRestartIntents(input.runtimeManagerDir)) {
    if (intent.status !== "pending" || !intentTargetMatches(intent)) {
      continue;
    }
    settleDeferredRestartIntent({
      workspaceRoot: input.workspaceRoot,
      runtimeManagerDir: input.runtimeManagerDir,
      intent,
      status: "superseded",
      message: input.reason,
      eventCode: "restart.intent.superseded",
      now: input.now
    });
    superseded.push(intent.intentId);
  }
  return superseded;
}

/**
 * Restart rejections persist (at most one, coalesced) pending intent(s) and
 * fulfilment settles them failed/expired/completed/superseded — but nothing
 * removed the settled files, so a restart-happy operator accumulated intents
 * forever. Their settle events are durably recorded in the supervisor event
 * fallback, so the terminal files are garbage collected here; pending/claimed
 * files are never touched here (stale claims are reclaimed by the fulfilment
 * pass itself).
 */
export function pruneTerminalDeferredRestartIntents(input: {
  runtimeManagerDir: string;
}): string[] {
  const pruned: string[] = [];
  for (const intent of listDeferredRestartIntents(input.runtimeManagerDir)) {
    if (!TERMINAL_INTENT_STATUSES.has(intent.status) || !intentTargetMatches(intent)) {
      continue;
    }
    try {
      unlinkSync(deferredRestartIntentPath(input.runtimeManagerDir, intent.intentId));
      pruned.push(intent.intentId);
    } catch {
      // Best-effort GC: a locked or already-deleted file must not fail the
      // lifecycle command or the fulfilment poll this runs behind.
    }
  }
  return pruned;
}
