import type { SessionStreamEvent } from "../api/types";
import {
  createSessionTurnItemsAccumulator,
  type SessionTurnItemsAccumulator,
} from "./chatTurnProtocol";
import type { SessionStreamProtocolTrace } from "./chatSessionStreamProtocol";

export type SessionAssistantDeltaPayload = Extract<SessionStreamEvent, { type: "assistant_delta" }>;
export type SessionAssistantDeltaDrainReason = "frame" | "close" | "final";
export type SessionAssistantDeltaDrainMode = "smooth" | "catch_up" | "final";

export type QueuedSessionAssistantDelta = {
  payload: SessionAssistantDeltaPayload;
  payloadLength: number;
  receivedAtMs: number;
  protocolTrace?: SessionStreamProtocolTrace;
  /** Number of source frames coalesced into this entry (1 when omitted). */
  coalescedCount?: number;
  /** Newest receive time among coalesced source frames (defaults to receivedAtMs). */
  newestReceivedAtMs?: number;
  /** Telemetry text lengths accumulated over coalesced source frames. */
  contentDeltaLength?: number;
  thoughtDeltaLength?: number;
};

type InternalQueuedSessionAssistantDelta = QueuedSessionAssistantDelta & {
  /**
   * Deferred canonical item merge used while a burst is coalesced (hidden
   * pages, backlog, slow-apply pacing). Materialized once when drained or when
   * the page becomes visible again.
   */
  deferredTurnItems?: SessionTurnItemsAccumulator;
};

export type SessionAssistantDeltaDrainTelemetry = {
  payloadLength: number;
  turnId: string;
  stage: string;
  contentDeltaLength: number;
  thoughtDeltaLength: number;
  batchSize: number;
  done: boolean;
  oldestReceivedAtMs: number;
  newestReceivedAtMs: number;
  frameScheduledAtMs: number;
  turnRenderProtocol: string;
};

export type SessionAssistantDeltaDrainResult = {
  reason: SessionAssistantDeltaDrainReason;
  mode: SessionAssistantDeltaDrainMode;
  entries: QueuedSessionAssistantDelta[];
  pendingBefore: number;
  pendingAfter: number;
  batchSize: number;
  oldestQueuedAgeMs: number;
  shouldContinue: boolean;
  telemetry: SessionAssistantDeltaDrainTelemetry;
};

type SessionAssistantDeltaSchedulerOptions = {
  nowMs?: () => number;
  /** Queue entries retained before contiguous compatible frames are coalesced. */
  maxPendingEntries?: number;
  /** Maximum entries drained in one catch-up frame; the remainder stays queued. */
  maxCatchUpDrainEntries?: number;
  /** Target per-frame apply budget used to detect slow frames. */
  frameBudgetMs?: number;
};

type SessionAssistantDeltaDrainOptions = {
  frameScheduledAtMs?: number;
};

const ENTER_CATCH_UP_QUEUE_DEPTH = 8;
const ENTER_CATCH_UP_OLDEST_AGE_MS = 120;
const DEFAULT_MAX_PENDING_ENTRIES = 8;
const DEFAULT_MAX_CATCH_UP_DRAIN_ENTRIES = 4;
export const DEFAULT_SESSION_ASSISTANT_DELTA_FRAME_BUDGET_MS = 12;
export const SESSION_ASSISTANT_DELTA_SLOW_APPLY_FACTOR = 2;
const SLOW_APPLY_DRAIN_LIMIT = 1;

/**
 * A frame apply is "slow" once it exceeds twice the per-frame budget. The
 * threshold stays conservative so normal lightweight streams keep the regular
 * smooth/catch-up cadence instead of being throttled by a single noisy frame.
 */
export function sessionAssistantDeltaApplyIsSlow(
  applyElapsedMs: number,
  frameBudgetMs = DEFAULT_SESSION_ASSISTANT_DELTA_FRAME_BUDGET_MS,
) {
  const elapsed = Number(applyElapsedMs);
  if (!Number.isFinite(elapsed) || elapsed <= 0) {
    return false;
  }
  const budget = Number.isFinite(frameBudgetMs) && frameBudgetMs > 0
    ? frameBudgetMs
    : DEFAULT_SESSION_ASSISTANT_DELTA_FRAME_BUDGET_MS;
  return elapsed > budget * SESSION_ASSISTANT_DELTA_SLOW_APPLY_FACTOR;
}

/**
 * Cost-aware drain budget: slow frames stay at one entry per frame (the
 * scheduler keeps coalescing the tail) instead of stacking a full catch-up
 * batch on top of an already expensive apply. `final`/`close` never wait.
 */
export function resolveSessionAssistantDeltaDrainLimit(input: {
  mode: SessionAssistantDeltaDrainMode;
  pendingCount: number;
  maxCatchUpDrainEntries: number;
  lastApplyElapsedMs?: number;
  frameBudgetMs?: number;
}) {
  const pending = Math.max(0, Math.floor(Number(input.pendingCount) || 0));
  if (pending === 0) {
    return 0;
  }
  if (input.mode === "final") {
    return pending;
  }
  if (input.mode === "smooth") {
    return 1;
  }
  if (sessionAssistantDeltaApplyIsSlow(input.lastApplyElapsedMs ?? 0, input.frameBudgetMs)) {
    return SLOW_APPLY_DRAIN_LIMIT;
  }
  const maxCatchUp = Math.max(1, Math.floor(Number(input.maxCatchUpDrainEntries) || 1));
  return Math.min(pending, maxCatchUp);
}

export function createSessionAssistantDeltaScheduler(
  options: SessionAssistantDeltaSchedulerOptions = {},
) {
  return new SessionAssistantDeltaScheduler(options);
}

class SessionAssistantDeltaScheduler {
  private readonly nowMs: () => number;
  private readonly maxPendingEntries: number;
  private readonly maxCatchUpDrainEntries: number;
  private readonly frameBudgetMs: number;
  private queue: InternalQueuedSessionAssistantDelta[] = [];
  private hidden = false;
  private backlog = false;
  private lastApplyElapsedMs = 0;

  constructor(options: SessionAssistantDeltaSchedulerOptions) {
    this.nowMs = options.nowMs ?? Date.now;
    this.maxPendingEntries = Math.max(1, Math.floor(options.maxPendingEntries ?? DEFAULT_MAX_PENDING_ENTRIES));
    this.maxCatchUpDrainEntries = Math.max(
      1,
      Math.floor(options.maxCatchUpDrainEntries ?? DEFAULT_MAX_CATCH_UP_DRAIN_ENTRIES),
    );
    const frameBudget = Number(options.frameBudgetMs ?? DEFAULT_SESSION_ASSISTANT_DELTA_FRAME_BUDGET_MS);
    this.frameBudgetMs = Number.isFinite(frameBudget) && frameBudget > 0
      ? frameBudget
      : DEFAULT_SESSION_ASSISTANT_DELTA_FRAME_BUDGET_MS;
  }

  enqueue(
    payload: SessionAssistantDeltaPayload,
    payloadLength: number,
    protocolTrace?: SessionStreamProtocolTrace,
  ) {
    const receivedAtMs = this.nowMs();
    const entry: QueuedSessionAssistantDelta = { payload, payloadLength, receivedAtMs, protocolTrace };
    if (this.hidden) {
      this.backlog = true;
      this.appendDeferredEntry(entry);
    } else {
      this.queue.push(entry);
      const slowApply = this.isSlowApply();
      if (this.queue.length >= this.maxPendingEntries) {
        // Frames are queuing faster than drains can run (or rAF is stalled):
        // stay in tail-coalescing mode until the queue empties.
        this.backlog = true;
        this.compactQueue();
      } else if (this.backlog || slowApply) {
        if (slowApply) {
          this.backlog = true;
        }
        this.coalesceTail();
      }
    }
    return {
      receivedAtMs,
      pendingCount: this.queue.length,
      // Text lengths are telemetry-only; compute them when the caller emits a
      // telemetry event instead of walking turn items on every received frame.
      get contentDeltaLength() {
        return assistantDeltaContentLength(payload);
      },
      get thoughtDeltaLength() {
        return assistantDeltaThoughtLength(payload);
      },
      done: payload.done,
    };
  }

  /**
   * Feedback from the apply/commit path: the next frame's catch-up budget is
   * derived from the most recent apply cost. A slow apply keeps the queue in
   * tail-coalescing mode and limits the next frame to one entry.
   */
  noteApplyElapsedMs(elapsedMs: number) {
    const numeric = Number(elapsedMs);
    this.lastApplyElapsedMs = Number.isFinite(numeric) && numeric > 0 ? numeric : 0;
  }

  /**
   * Hidden pages throttle or stop requestAnimationFrame entirely. Incoming
   * frames are accumulated as a lightweight per-identity item map so retained
   * state stays bounded to the latest revisions without consolidating every
   * frame; the canonical array is materialized on visibility restore or drain.
   */
  setHidden(hidden: boolean) {
    if (this.hidden === hidden) {
      return;
    }
    this.hidden = hidden;
    if (hidden) {
      this.compactQueue();
    } else {
      this.queue = this.queue.map(finalizeQueuedDelta);
    }
  }

  drain(
    reason: SessionAssistantDeltaDrainReason,
    options: SessionAssistantDeltaDrainOptions = {},
  ): SessionAssistantDeltaDrainResult {
    const pendingBefore = this.queue.length;
    const nowMs = this.nowMs();
    const oldestQueuedAgeMs = oldestQueuedAge(this.queue, nowMs);
    const catchUp = reason === "frame" && this.shouldCatchUp(nowMs);
    const mode: SessionAssistantDeltaDrainMode = reason === "frame"
      ? (catchUp ? "catch_up" : "smooth")
      : "final";
    const drainLimit = resolveSessionAssistantDeltaDrainLimit({
      mode,
      pendingCount: pendingBefore,
      maxCatchUpDrainEntries: this.maxCatchUpDrainEntries,
      lastApplyElapsedMs: this.lastApplyElapsedMs,
      frameBudgetMs: this.frameBudgetMs,
    });
    const drainCount = Math.min(drainLimit, pendingBefore);
    const entries = drainCount > 0
      ? this.queue.splice(0, drainCount).map(finalizeQueuedDelta)
      : [];
    const pendingAfter = this.queue.length;
    if (pendingAfter === 0) {
      this.backlog = false;
    }

    return {
      reason,
      mode,
      entries,
      pendingBefore,
      pendingAfter,
      batchSize: entries.length,
      oldestQueuedAgeMs,
      shouldContinue: pendingAfter > 0,
      telemetry: assistantDeltaDrainTelemetry(entries, options.frameScheduledAtMs ?? 0),
    };
  }

  cancel() {
    this.queue = [];
    this.backlog = false;
    this.lastApplyElapsedMs = 0;
  }

  get pendingCount() {
    return this.queue.length;
  }

  /** Number of received frames still represented by the queue. */
  get pendingFrameCount() {
    return this.queue.reduce((total, entry) => total + (entry.coalescedCount ?? 1), 0);
  }

  private isSlowApply() {
    return sessionAssistantDeltaApplyIsSlow(this.lastApplyElapsedMs, this.frameBudgetMs);
  }

  private shouldCatchUp(nowMs: number) {
    return this.queue.length >= ENTER_CATCH_UP_QUEUE_DEPTH
      || oldestQueuedAge(this.queue, nowMs) >= ENTER_CATCH_UP_OLDEST_AGE_MS;
  }

  private appendDeferredEntry(entry: InternalQueuedSessionAssistantDelta) {
    const lastIndex = this.queue.length - 1;
    const previous = lastIndex >= 0 ? this.queue[lastIndex] : undefined;
    if (!previous || !canCoalesce(previous.payload, entry.payload)) {
      this.queue.push(createDeferredEntry(entry));
      return;
    }
    this.queue[lastIndex] = mergeDeferredEntries(previous, entry);
  }

  private coalesceTail() {
    if (this.queue.length < 2) {
      return;
    }
    const lastIndex = this.queue.length - 1;
    const previous = this.queue[lastIndex - 1];
    const next = this.queue[lastIndex];
    if (!previous || !next || !canCoalesce(previous.payload, next.payload)) {
      return;
    }
    this.queue[lastIndex - 1] = mergeDeferredEntries(previous, next);
    this.queue.pop();
  }

  private compactQueue() {
    if (this.queue.length < 2) {
      return;
    }
    const compacted: InternalQueuedSessionAssistantDelta[] = [];
    for (const entry of this.queue) {
      const previous = compacted[compacted.length - 1];
      if (previous && canCoalesce(previous.payload, entry.payload)) {
        compacted[compacted.length - 1] = mergeDeferredEntries(previous, entry);
      } else {
        compacted.push(entry);
      }
    }
    this.queue = compacted;
  }
}

function createDeferredEntry(
  entry: InternalQueuedSessionAssistantDelta,
): InternalQueuedSessionAssistantDelta {
  if (entry.deferredTurnItems) {
    return entry;
  }
  const deferredTurnItems = createSessionTurnItemsAccumulator();
  deferredTurnItems.add(entry.payload.turnItems);
  return {
    ...entry,
    payload: { ...entry.payload, turnItems: [] },
    deferredTurnItems,
  };
}

function finalizeQueuedDelta(
  entry: InternalQueuedSessionAssistantDelta,
): QueuedSessionAssistantDelta {
  if (!entry.deferredTurnItems) {
    return entry;
  }
  const { deferredTurnItems, ...rest } = entry;
  return {
    ...rest,
    payload: { ...rest.payload, turnItems: deferredTurnItems.toArray() },
  };
}

function normalizedSequence(value: unknown) {
  const numeric = Number(value ?? 0);
  return Number.isFinite(numeric) && numeric > 0 ? Math.floor(numeric) : 0;
}

function coveredDeltaSeqFrom(payload: SessionAssistantDeltaPayload) {
  const seq = normalizedSequence(payload.deltaSeq);
  if (seq <= 0) {
    return 0;
  }
  const from = normalizedSequence(payload.deltaSeqFrom);
  return from > 0 ? from : seq;
}

function canCoalesce(
  previous: SessionAssistantDeltaPayload,
  next: SessionAssistantDeltaPayload,
) {
  const left = previous;
  const right = next;
  if (left.sessionId !== right.sessionId || left.turnId !== right.turnId) {
    return false;
  }
  // Unexpanded append frames need their connection-scoped reassembler context.
  if (left.turnItemAppends?.length || right.turnItemAppends?.length) {
    return false;
  }
  const leftLedger = normalizedSequence(left.ledgerSeq);
  const rightLedger = normalizedSequence(right.ledgerSeq);
  if (leftLedger > 0 && rightLedger > 0 && rightLedger < leftLedger) {
    // Sequential apply drops a lower journal watermark for the same turn.
    return false;
  }
  const leftSeq = normalizedSequence(left.deltaSeq);
  const rightSeq = normalizedSequence(right.deltaSeq);
  if ((leftSeq > 0) !== (rightSeq > 0)) {
    return false;
  }
  if (leftSeq > 0) {
    if (rightSeq < leftSeq) {
      // Stale/out-of-order frames must stay separate gate inputs.
      return false;
    }
    if (coveredDeltaSeqFrom(right) > leftSeq + 1) {
      // Preserve a genuine transport gap so the continuity gate can hold it.
      return false;
    }
  }
  return true;
}

function mergeDeferredEntries(
  previous: InternalQueuedSessionAssistantDelta,
  next: InternalQueuedSessionAssistantDelta,
): InternalQueuedSessionAssistantDelta {
  const base = createDeferredEntry(previous);
  const accumulator = base.deferredTurnItems!;
  if (next.deferredTurnItems) {
    accumulator.add(next.deferredTurnItems.toArray());
  } else {
    accumulator.add(next.payload.turnItems);
  }
  return {
    ...mergeQueuedDeltaMetadata(base, next, []),
    deferredTurnItems: accumulator,
  };
}

function mergeQueuedDeltaMetadata(
  previous: QueuedSessionAssistantDelta,
  next: QueuedSessionAssistantDelta,
  turnItems: SessionAssistantDeltaPayload["turnItems"],
): QueuedSessionAssistantDelta {
  const left = previous.payload;
  const right = next.payload;
  const leftLedger = normalizedSequence(left.ledgerSeq);
  const rightLedger = normalizedSequence(right.ledgerSeq);
  const maxLedger = Math.max(leftLedger, rightLedger);
  const stage = pickCoalescedStage(left.stage, right.stage);
  const mergedPayload: SessionAssistantDeltaPayload = {
    ...right,
    stage,
    updatedAt: right.updatedAt,
    done: Boolean(left.done || right.done),
    turnItems,
    ...(maxLedger > 0 ? { ledgerSeq: maxLedger } : {}),
  };
  const leftSeq = normalizedSequence(left.deltaSeq);
  const rightSeq = normalizedSequence(right.deltaSeq);
  if (leftSeq > 0 && rightSeq > 0) {
    mergedPayload.deltaSeq = rightSeq;
    // Keep the first gate input's coverage start so an earlier gap cannot be
    // papered over by a later overlapping range.
    mergedPayload.deltaSeqFrom = coveredDeltaSeqFrom(left);
  } else {
    delete mergedPayload.deltaSeq;
    delete mergedPayload.deltaSeqFrom;
  }
  const contentDeltaLength = previous.contentDeltaLength !== undefined || next.contentDeltaLength !== undefined
    ? (previous.contentDeltaLength ?? assistantDeltaContentLength(left))
      + (next.contentDeltaLength ?? assistantDeltaContentLength(right))
    : undefined;
  const thoughtDeltaLength = previous.thoughtDeltaLength !== undefined || next.thoughtDeltaLength !== undefined
    ? (previous.thoughtDeltaLength ?? assistantDeltaThoughtLength(left))
      + (next.thoughtDeltaLength ?? assistantDeltaThoughtLength(right))
    : undefined;
  return {
    payload: mergedPayload,
    payloadLength: previous.payloadLength + next.payloadLength,
    receivedAtMs: previous.receivedAtMs,
    protocolTrace: next.protocolTrace,
    coalescedCount: (previous.coalescedCount ?? 1) + (next.coalescedCount ?? 1),
    newestReceivedAtMs: Math.max(
      previous.newestReceivedAtMs ?? previous.receivedAtMs,
      next.newestReceivedAtMs ?? next.receivedAtMs,
    ),
    ...(contentDeltaLength !== undefined ? { contentDeltaLength } : {}),
    ...(thoughtDeltaLength !== undefined ? { thoughtDeltaLength } : {}),
  };
}

function pickCoalescedStage(previous: string, next: string) {
  if (typeof next === "string" && next.trim()) {
    return next;
  }
  if (typeof previous === "string" && previous.trim()) {
    return previous;
  }
  return next;
}

function assistantDeltaDrainTelemetry(
  entries: QueuedSessionAssistantDelta[],
  frameScheduledAtMs: number,
): SessionAssistantDeltaDrainTelemetry {
  const lastEntry = entries[entries.length - 1];
  const lastPayload = lastEntry?.payload;
  return {
    payloadLength: sum(entries, (entry) => entry.payloadLength),
    turnId: lastPayload?.turnId ?? "",
    stage: lastPayload?.stage ?? "",
    // Telemetry-only text lengths stay lazy: normal drains only read the cheap
    // scalar fields (e.g. done) and sampled log lines resolve these on demand.
    get contentDeltaLength() {
      return sum(
        entries,
        (entry) => entry.contentDeltaLength ?? assistantDeltaContentLength(entry.payload),
      );
    },
    get thoughtDeltaLength() {
      return sum(
        entries,
        (entry) => entry.thoughtDeltaLength ?? assistantDeltaThoughtLength(entry.payload),
      );
    },
    batchSize: entries.length,
    done: entries.some((entry) => entry.payload.done),
    oldestReceivedAtMs: entries.length > 0 ? Math.min(...entries.map((entry) => entry.receivedAtMs)) : 0,
    newestReceivedAtMs: entries.length > 0
      ? Math.max(...entries.map((entry) => entry.newestReceivedAtMs ?? entry.receivedAtMs))
      : 0,
    frameScheduledAtMs,
    get turnRenderProtocol() {
      return lastEntry?.protocolTrace?.turnRenderProtocol ?? "";
    },
  };
}

function assistantDeltaContentLength(payload: SessionAssistantDeltaPayload) {
  return (payload.turnItems ?? [])
    .filter((item) => item.type === "agent_message")
    .reduce((total, item) => total + streamedTextLength(item.text), 0);
}

function assistantDeltaThoughtLength(payload: SessionAssistantDeltaPayload) {
  return (payload.turnItems ?? [])
    .filter((item) => item.type === "reasoning")
    .reduce((total, item) => total + streamedTextLength(item.text), 0);
}

function streamedTextLength(value: unknown) {
  return typeof value === "string" ? value.length : 0;
}

function oldestQueuedAge(queue: QueuedSessionAssistantDelta[], nowMs: number) {
  const oldest = queue[0];
  return oldest ? Math.max(0, nowMs - oldest.receivedAtMs) : 0;
}

function sum<T>(items: T[], mapper: (item: T) => number) {
  return items.reduce((total, item) => total + mapper(item), 0);
}
