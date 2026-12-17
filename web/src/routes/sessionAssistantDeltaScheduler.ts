import type { SessionStreamEvent } from "../api/types";
import { consolidateSessionTurnItemsV2 } from "./chatTurnProtocol";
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
};

type SessionAssistantDeltaDrainOptions = {
  frameScheduledAtMs?: number;
};

const ENTER_CATCH_UP_QUEUE_DEPTH = 8;
const ENTER_CATCH_UP_OLDEST_AGE_MS = 120;
const DEFAULT_MAX_PENDING_ENTRIES = 8;
const DEFAULT_MAX_CATCH_UP_DRAIN_ENTRIES = 4;

export function createSessionAssistantDeltaScheduler(
  options: SessionAssistantDeltaSchedulerOptions = {},
) {
  return new SessionAssistantDeltaScheduler(options);
}

class SessionAssistantDeltaScheduler {
  private readonly nowMs: () => number;
  private readonly maxPendingEntries: number;
  private readonly maxCatchUpDrainEntries: number;
  private queue: QueuedSessionAssistantDelta[] = [];
  private hidden = false;
  private backlog = false;

  constructor(options: SessionAssistantDeltaSchedulerOptions) {
    this.nowMs = options.nowMs ?? Date.now;
    this.maxPendingEntries = Math.max(1, Math.floor(options.maxPendingEntries ?? DEFAULT_MAX_PENDING_ENTRIES));
    this.maxCatchUpDrainEntries = Math.max(
      1,
      Math.floor(options.maxCatchUpDrainEntries ?? DEFAULT_MAX_CATCH_UP_DRAIN_ENTRIES),
    );
  }

  enqueue(
    payload: SessionAssistantDeltaPayload,
    payloadLength: number,
    protocolTrace?: SessionStreamProtocolTrace,
  ) {
    const receivedAtMs = this.nowMs();
    this.queue.push({ payload, payloadLength, receivedAtMs, protocolTrace });
    if (this.hidden) {
      this.backlog = true;
      this.coalesceTail();
    } else if (this.queue.length >= this.maxPendingEntries) {
      // Frames are queuing faster than drains can run (or rAF is stalled):
      // stay in tail-coalescing mode until the queue empties.
      this.backlog = true;
      this.compactQueue();
    } else if (this.backlog) {
      this.coalesceTail();
    }
    return {
      receivedAtMs,
      pendingCount: this.queue.length,
      contentDeltaLength: assistantDeltaContentLength(payload),
      thoughtDeltaLength: assistantDeltaThoughtLength(payload),
      done: payload.done,
    };
  }

  /**
   * Hidden pages throttle or stop requestAnimationFrame entirely. Coalescing
   * incoming frames into the tail aggregate keeps retained payloads bounded to
   * the latest item revisions instead of one full snapshot per received frame.
   */
  setHidden(hidden: boolean) {
    if (this.hidden === hidden) {
      return;
    }
    this.hidden = hidden;
    if (hidden) {
      this.compactQueue();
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
    const drainLimit = mode === "smooth"
      ? 1
      : mode === "catch_up"
        ? this.maxCatchUpDrainEntries
        : pendingBefore;
    const drainCount = Math.min(drainLimit, pendingBefore);
    const entries = drainCount > 0 ? this.queue.splice(0, drainCount) : [];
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
  }

  get pendingCount() {
    return this.queue.length;
  }

  /** Number of received frames still represented by the queue. */
  get pendingFrameCount() {
    return this.queue.reduce((total, entry) => total + (entry.coalescedCount ?? 1), 0);
  }

  private shouldCatchUp(nowMs: number) {
    return this.queue.length >= ENTER_CATCH_UP_QUEUE_DEPTH
      || oldestQueuedAge(this.queue, nowMs) >= ENTER_CATCH_UP_OLDEST_AGE_MS;
  }

  private coalesceTail() {
    if (this.queue.length < 2) {
      return;
    }
    const lastIndex = this.queue.length - 1;
    const previous = this.queue[lastIndex - 1];
    const next = this.queue[lastIndex];
    if (!previous || !next || !canCoalesce(previous, next)) {
      return;
    }
    this.queue[lastIndex - 1] = coalesceEntries(previous, next);
    this.queue.pop();
  }

  private compactQueue() {
    if (this.queue.length < 2) {
      return;
    }
    const compacted: QueuedSessionAssistantDelta[] = [];
    for (const entry of this.queue) {
      const previous = compacted[compacted.length - 1];
      if (previous && canCoalesce(previous, entry)) {
        compacted[compacted.length - 1] = coalesceEntries(previous, entry);
      } else {
        compacted.push(entry);
      }
    }
    this.queue = compacted;
  }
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
  previous: QueuedSessionAssistantDelta,
  next: QueuedSessionAssistantDelta,
) {
  const left = previous.payload;
  const right = next.payload;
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

function coalesceEntries(
  previous: QueuedSessionAssistantDelta,
  next: QueuedSessionAssistantDelta,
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
    turnItems: consolidateSessionTurnItemsV2(left.turnItems, right.turnItems),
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
    contentDeltaLength: (previous.contentDeltaLength ?? assistantDeltaContentLength(left))
      + (next.contentDeltaLength ?? assistantDeltaContentLength(right)),
    thoughtDeltaLength: (previous.thoughtDeltaLength ?? assistantDeltaThoughtLength(left))
      + (next.thoughtDeltaLength ?? assistantDeltaThoughtLength(right)),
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
  const lastPayload = entries[entries.length - 1]?.payload;
  const lastProtocolTrace = entries[entries.length - 1]?.protocolTrace;
  return {
    payloadLength: sum(entries, (entry) => entry.payloadLength),
    turnId: lastPayload?.turnId ?? "",
    stage: lastPayload?.stage ?? "",
    contentDeltaLength: sum(
      entries,
      (entry) => entry.contentDeltaLength ?? assistantDeltaContentLength(entry.payload),
    ),
    thoughtDeltaLength: sum(
      entries,
      (entry) => entry.thoughtDeltaLength ?? assistantDeltaThoughtLength(entry.payload),
    ),
    batchSize: entries.length,
    done: entries.some((entry) => entry.payload.done),
    oldestReceivedAtMs: entries.length > 0 ? Math.min(...entries.map((entry) => entry.receivedAtMs)) : 0,
    newestReceivedAtMs: entries.length > 0
      ? Math.max(...entries.map((entry) => entry.newestReceivedAtMs ?? entry.receivedAtMs))
      : 0,
    frameScheduledAtMs,
    turnRenderProtocol: lastProtocolTrace?.turnRenderProtocol ?? "",
  };
}

function assistantDeltaContentLength(payload: SessionAssistantDeltaPayload) {
  return payload.turnItems
    .filter((item) => item.type === "agent_message")
    .reduce((total, item) => total + streamedTextLength(item.text), 0);
}

function assistantDeltaThoughtLength(payload: SessionAssistantDeltaPayload) {
  return payload.turnItems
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
