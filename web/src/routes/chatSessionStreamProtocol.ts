import type {
  SessionAssistantDeltaStreamEvent,
  SessionStreamAppendEntry,
  SessionStreamEvent,
  SessionTurnItem,
} from "../api/types";
import { shouldAcceptSessionStreamEvent } from "./chatSessionState";
import {
  consolidateSessionTurnItemsV2,
  resolveAssistantTurnRenderProtocol,
  type ChatTurnRenderProtocol,
} from "./chatTurnProtocol";

// Pure SSE router: keep parsing, session/type rejection, and protocol tracing out of React state code.
export type SessionStreamEventType = SessionStreamEvent["type"];
export type SessionStreamEventForType<T extends SessionStreamEventType> = Extract<SessionStreamEvent, { type: T }>;
export type SessionStreamProtocolEventRoute =
  | "session_detail"
  | "session_initial"
  | "assistant_delta"
  | "session_journal_event"
  | "stream_resume"
  | "rejected";

export type SessionStreamProtocolRejectReason =
  | "parse_error"
  | "session_mismatch"
  | "event_type_mismatch";

export type SessionStreamProtocolTrace = {
  expectedType: SessionStreamEventType;
  actualType: SessionStreamEventType | "unparseable" | "unknown";
  eventRoute: SessionStreamProtocolEventRoute;
  turnRenderProtocol?: ChatTurnRenderProtocol;
  rejectReason?: SessionStreamProtocolRejectReason;
  payloadLength: number;
  sessionId: string;
  ledgerSeq: number;
  /** assistant_delta transport-continuity sequence (0 on other event types). */
  deltaSeq: number;
  /** Journal sequence from the SSE id: line (Last-Event-ID resume cursor). */
  sseEventId: number;
  turnId: string;
  itemId: string;
  turnItemCount: number;
  turnItemAppendCount: number;
  finalAnswerItemCount: number;
  commentaryItemCount: number;
  toolItemCount: number;
  terminalErrorItemCount: number;
  stage: string;
  done: boolean;
};

export type AcceptedSessionStreamProtocolRoute<T extends SessionStreamEventType> = {
  accepted: true;
  payload: SessionStreamEventForType<T>;
  trace: SessionStreamProtocolTrace;
};

export type RejectedSessionStreamProtocolRoute = {
  accepted: false;
  payload?: SessionStreamEvent;
  trace: SessionStreamProtocolTrace;
};

export type SessionStreamProtocolRoute<T extends SessionStreamEventType> =
  | AcceptedSessionStreamProtocolRoute<T>
  | RejectedSessionStreamProtocolRoute;

export type RouteSessionStreamEventInput<T extends SessionStreamEventType> = {
  activeSessionId: string | null | undefined;
  expectedType: T;
  rawData: string;
  /** Journal sequence from the SSE frame's id: line, when the transport saw one. */
  eventId?: string | number | null;
};

export function routeSessionStreamEvent<T extends SessionStreamEventType>(
  input: RouteSessionStreamEventInput<T>,
): SessionStreamProtocolRoute<T> {
  let payload: SessionStreamEvent;
  try {
    payload = JSON.parse(input.rawData) as SessionStreamEvent;
  } catch {
    return {
      accepted: false,
      trace: rejectedTrace(input, undefined, "parse_error", "unparseable"),
    };
  }

  if (!shouldAcceptSessionStreamEvent(payload, input.activeSessionId)) {
    return {
      accepted: false,
      payload,
      trace: rejectedTrace(input, payload, "session_mismatch", eventType(payload)),
    };
  }

  if (payload.type !== input.expectedType) {
    return {
      accepted: false,
      payload,
      trace: rejectedTrace(input, payload, "event_type_mismatch", eventType(payload)),
    };
  }

  return {
    accepted: true,
    payload: payload as SessionStreamEventForType<T>,
    trace: acceptedTrace(input, payload as SessionStreamEventForType<T>),
  };
}

export function sessionStreamProtocolTelemetryFields(trace: SessionStreamProtocolTrace) {
  return {
    streamExpectedType: trace.expectedType,
    streamActualType: trace.actualType,
    streamEventRoute: trace.eventRoute,
    turnRenderProtocol: trace.turnRenderProtocol ?? "",
    streamRejectReason: trace.rejectReason ?? "",
    streamPayloadLength: trace.payloadLength,
    streamLedgerSeq: trace.ledgerSeq,
    streamDeltaSeq: trace.deltaSeq,
    streamSseEventId: trace.sseEventId,
    streamTurnId: trace.turnId,
    streamItemId: trace.itemId,
    streamTurnItemCount: trace.turnItemCount,
    streamTurnItemAppendCount: trace.turnItemAppendCount,
    streamFinalAnswerItemCount: trace.finalAnswerItemCount,
    streamCommentaryItemCount: trace.commentaryItemCount,
    streamToolItemCount: trace.toolItemCount,
    streamTerminalErrorItemCount: trace.terminalErrorItemCount,
    streamStage: trace.stage,
    streamDone: trace.done,
  };
}

function acceptedTrace<T extends SessionStreamEventType>(
  input: RouteSessionStreamEventInput<T>,
  payload: SessionStreamEventForType<T>,
): SessionStreamProtocolTrace {
  return buildTrace(input, payload, eventType(payload), payload.type);
}

function rejectedTrace<T extends SessionStreamEventType>(
  input: RouteSessionStreamEventInput<T>,
  payload: SessionStreamEvent | undefined,
  rejectReason: SessionStreamProtocolRejectReason,
  actualType: SessionStreamProtocolTrace["actualType"],
): SessionStreamProtocolTrace {
  return buildTrace(input, payload, actualType, "rejected", rejectReason);
}

function buildTrace<T extends SessionStreamEventType>(
  input: RouteSessionStreamEventInput<T>,
  payload: SessionStreamEvent | undefined,
  actualType: SessionStreamProtocolTrace["actualType"],
  eventRoute: SessionStreamProtocolEventRoute,
  rejectReason?: SessionStreamProtocolRejectReason,
): SessionStreamProtocolTrace {
  const assistantPayload = payload?.type === "assistant_delta" ? payload : undefined;
  const assistantTurnItems = assistantPayload?.turnItems;
  const seqCarrier = payload as { ledgerSeq?: number; seq?: number; toSeq?: number } | undefined;
  let itemCounts: ReturnType<typeof canonicalItemCounts> | undefined;
  const readItemCounts = () => {
    if (!itemCounts) {
      itemCounts = canonicalItemCounts(assistantTurnItems);
    }
    return itemCounts;
  };
  let renderProtocol: ChatTurnRenderProtocol | undefined;
  let renderProtocolResolved = false;
  const readRenderProtocol = () => {
    if (!renderProtocolResolved) {
      renderProtocol = resolveAssistantTurnRenderProtocol({ turnItems: assistantTurnItems });
      renderProtocolResolved = true;
    }
    return renderProtocol;
  };
  const trace: SessionStreamProtocolTrace = {
    expectedType: input.expectedType,
    actualType,
    eventRoute,
    payloadLength: input.rawData.length,
    sessionId: String(payload?.sessionId ?? input.activeSessionId ?? ""),
    // assistant_delta carries ledgerSeq; journal replays carry seq; the resume
    // marker's watermark is toSeq. All three are the same journal counter.
    ledgerSeq: normalizedNumber(seqCarrier?.ledgerSeq ?? seqCarrier?.seq ?? seqCarrier?.toSeq),
    deltaSeq: normalizedNumber(assistantPayload?.deltaSeq),
    sseEventId: normalizedNumber(input.eventId),
    turnId: String(assistantPayload?.turnId ?? ""),
    itemId: String(assistantTurnItems?.[0]?.itemId ?? ""),
    turnItemCount: Array.isArray(assistantTurnItems) ? assistantTurnItems.length : 0,
    turnItemAppendCount: Array.isArray(assistantPayload?.turnItemAppends) ? assistantPayload.turnItemAppends.length : 0,
    // Canonical counts and the render protocol walk every turn item and would
    // run on every stream frame even though telemetry only reads them on sampled
    // log lines. Resolve them lazily on first field access.
    get finalAnswerItemCount() {
      return readItemCounts().finalAnswerItemCount;
    },
    get commentaryItemCount() {
      return readItemCounts().commentaryItemCount;
    },
    get toolItemCount() {
      return readItemCounts().toolItemCount;
    },
    get terminalErrorItemCount() {
      return readItemCounts().terminalErrorItemCount;
    },
    stage: String(assistantPayload?.stage ?? ""),
    done: Boolean(assistantPayload?.done),
    ...(rejectReason !== undefined ? { rejectReason } : {}),
  };
  if (eventRoute === "assistant_delta") {
    Object.defineProperty(trace, "turnRenderProtocol", {
      enumerable: true,
      configurable: true,
      get: readRenderProtocol,
    });
  }
  return trace;
}

export function canonicalItemCounts(items: SessionAssistantDeltaStreamEvent["turnItems"] | undefined) {
  if (!Array.isArray(items) || items.length === 0) {
    return {
      finalAnswerItemCount: 0,
      commentaryItemCount: 0,
      toolItemCount: 0,
      terminalErrorItemCount: 0,
    };
  }
  const canonical = consolidateSessionTurnItemsV2(items);
  let finalAnswerItemCount = 0;
  let commentaryItemCount = 0;
  let toolItemCount = 0;
  let terminalErrorItemCount = 0;
  for (const item of canonical) {
    if (item.type === "agent_message" && item.phase === "final_answer") {
      finalAnswerItemCount += 1;
    } else if (item.type === "agent_message" && item.phase === "commentary") {
      commentaryItemCount += 1;
    } else if (item.type === "tool_call") {
      toolItemCount += 1;
    } else if (item.type === "error" && item.terminal === true) {
      terminalErrorItemCount += 1;
    }
  }
  return {
    finalAnswerItemCount,
    commentaryItemCount,
    toolItemCount,
    terminalErrorItemCount,
  };
}

function eventType(payload: SessionStreamEvent | undefined): SessionStreamProtocolTrace["actualType"] {
  const type = String(payload?.type ?? "").trim();
  return type === "session_detail"
    || type === "session_initial"
    || type === "assistant_delta"
    || type === "session_journal_event"
    || type === "stream_resume"
    ? type
    : "unknown";
}

function normalizedNumber(value: unknown) {
  const numeric = Number(value ?? 0);
  return Number.isFinite(numeric) ? numeric : 0;
}

const APPENDABLE_STREAM_ITEM_TYPES = new Set(["agent_message", "reasoning"]);

function itemText(item: SessionTurnItem): string {
  return "text" in item && typeof item.text === "string" ? item.text : "";
}

/** Why an append fragment could not splice onto the cached item. */
export type SessionStreamAppendGapReason = "unknown_item" | "length_mismatch" | "empty_text";

export type SessionStreamAppendGap = {
  itemId: string;
  baseLength: number;
  reason: SessionStreamAppendGapReason;
};

export type SessionStreamAppendExpansion = {
  /** Legacy-shaped delta: appends spliced into full turnItems, ready to apply. */
  payload: SessionAssistantDeltaStreamEvent;
  /** Non-empty when the append chain broke; the consumer must resnapshot. */
  gaps: SessionStreamAppendGap[];
};

/**
 * Connection-scoped reassembler for the append-only turn item channel
 * (protocol: `assistant_delta.turnItemAppends`, BE write edge
 * `SessionStreamItemDelta`). Full rows seed the per-item text cache exactly as
 * delivered; append fragments splice onto the cached text only when the cached
 * length equals `baseLength`. Any breakage is reported instead of guessed, so
 * the consumer can fall back to an authoritative snapshot + stream reconnect
 * (a fresh connection restarts the server cursor at full snapshots).
 */
export function createSessionStreamAppendReassembler() {
  let turnKey = "";
  let broken = false;
  const itemsByTextId = new Map<string, SessionTurnItem>();

  function reset(): void {
    itemsByTextId.clear();
    broken = false;
  }

  function rebase(
    sessionId: string,
    turnId: string,
    turnItems: SessionTurnItem[],
    preservePending = false,
  ): void {
    const nextTurnKey = `${String(sessionId || "").trim()}\u001f${String(turnId || "").trim()}`;
    // Queued frames have advanced the decoder before their layer is applied.
    const pending = preservePending && !broken && nextTurnKey === turnKey
      ? new Map(itemsByTextId)
      : new Map<string, SessionTurnItem>();
    turnKey = nextTurnKey;
    reset();
    for (const item of turnItems) {
      if (APPENDABLE_STREAM_ITEM_TYPES.has(item.type)) {
        const cached = pending.get(item.itemId);
        const sameItem = cached && cached.sessionId === item.sessionId && cached.turnId === item.turnId
          && cached.type === item.type;
        const cachedText = cached ? itemText(cached) : "";
        const detailText = itemText(item);
        const keepCached = sameItem && (cached.revision > item.revision
          || (cached.revision === item.revision && cached.id === item.id
            && cachedText.length > detailText.length && cachedText.startsWith(detailText)));
        itemsByTextId.set(item.itemId, keepCached ? cached : item);
        pending.delete(item.itemId);
      }
    }
    for (const [itemId, item] of pending) {
      itemsByTextId.set(itemId, item);
    }
  }

  function expand(payload: SessionAssistantDeltaStreamEvent): SessionStreamAppendExpansion {
    const nextTurnKey = `${payload.sessionId}\u001f${payload.turnId}`;
    if (nextTurnKey !== turnKey) {
      turnKey = nextTurnKey;
      reset();
    }
    // Full rows are the authority: seed/replace the cache before splicing.
    const fullRowIds = new Set<string>();
    for (const item of payload.turnItems ?? []) {
      if (APPENDABLE_STREAM_ITEM_TYPES.has(item.type)) {
        itemsByTextId.set(item.itemId, item);
        fullRowIds.add(item.itemId);
      }
    }
    const appends = Array.isArray(payload.turnItemAppends) ? payload.turnItemAppends : [];
    if (!appends.length) {
      return { payload, gaps: [] };
    }
    const gaps: SessionStreamAppendGap[] = [];
    const spliced = new Map<string, SessionTurnItem>();
    for (const entry of appends as SessionStreamAppendEntry[]) {
      // A full row in the same frame already covers this item; a redundant
      // fragment is skipped, never treated as a gap.
      if (fullRowIds.has(entry.itemId)) {
        continue;
      }
      const cached = itemsByTextId.get(entry.itemId);
      if (!cached) {
        gaps.push({ itemId: entry.itemId, baseLength: entry.baseLength, reason: "unknown_item" });
        continue;
      }
      const cachedText = itemText(cached);
      if (!entry.appendedText) {
        gaps.push({ itemId: entry.itemId, baseLength: entry.baseLength, reason: "empty_text" });
        continue;
      }
      if (cachedText.length !== entry.baseLength) {
        gaps.push({ itemId: entry.itemId, baseLength: entry.baseLength, reason: "length_mismatch" });
        continue;
      }
      const nextItem = { ...cached, text: cachedText + entry.appendedText } as SessionTurnItem;
      itemsByTextId.set(entry.itemId, nextItem);
      spliced.set(entry.itemId, nextItem);
    }
    if (gaps.length) {
      broken = true;
      // Broken chain: hand the payload back untouched so nothing partial is
      // applied; the consumer resnapshots and reconnects to reset the cursor.
      return { payload, gaps };
    }
    const expandedPayload: SessionAssistantDeltaStreamEvent = {
      ...payload,
      turnItems: [...(payload.turnItems ?? []), ...spliced.values()],
    };
    delete expandedPayload.turnItemAppends;
    return { payload: expandedPayload, gaps: [] };
  }

  return { expand, rebase };
}
