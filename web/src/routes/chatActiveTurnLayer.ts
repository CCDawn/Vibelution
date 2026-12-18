import type { ConversationMessage, SessionDetail, SessionStreamEvent, SessionTurnItem } from "../api/types";
import { activityOutcome, resolveSessionActivity, sessionIsAtRest } from "./sessionActivityState";
import {
  activeTurnProtocolTextLength,
  consolidateSessionTurnItemsV2,
  hasCommittedAssistantProtocolAnswer,
  hasTerminalCanonicalTurnOutcome,
  hasVisibleActiveTurnProtocolContent,
} from "./chatTurnProtocol";

export type AssistantDeltaEvent = Extract<SessionStreamEvent, { type: "assistant_delta" }>;

export type ActiveTurnLayerState = {
  id: string;
  renderKey?: string;
  clientSubmissionId?: string;
  sessionId: string;
  turnId: string;
  /** First observed start of this turn; preserved across assistant delta frames. */
  startedAt?: string;
  updatedAt: string;
  status: "pending" | "running" | "completed" | "failed";
  processStage?: string;
  turnItems: SessionTurnItem[];
  ledgerSeq: number;
  /** Ephemeral performance-clock anchor for this exact locally committed frame. */
  clientDeltaTiming?: { turnId: string; ledgerSeq: number; appliedAtMs: number };
};

/** The session authority can end execution before its message window hydrates. */
export type ActiveTurnAuthority = Pick<SessionDetail,
  "id" | "currentPhase" | "activeTurnId" | "lastTurnTerminalTurnId" | "terminalReason" | "ledgerSeq"
> & { status?: string };

export type OptimisticActiveTurnLayerInput = {
  sessionId: string;
  turnId?: string;
  clientSubmissionId?: string;
  updatedAt?: string;
  summary?: string;
  accepted?: boolean;
};

function compactText(value: unknown) {
  return String(value ?? "").trim();
}

function deltaTurnStartedAt(payload: AssistantDeltaEvent) {
  return compactText((payload as AssistantDeltaEvent & { turnStartedAt?: unknown }).turnStartedAt);
}

function isOptimisticTurnId(turnId: string) {
  return turnId === "optimistic" || turnId.startsWith("optimistic-");
}

function normalizedLedgerSeq(value: unknown): number {
  const numeric = Number(value ?? 0);
  return Number.isFinite(numeric) && numeric > 0 ? numeric : 0;
}

function activeTurnMessageId(sessionId: string, turnId: string) {
  return `${sessionId}-message-active-${turnId || "current"}`;
}

function activeTurnRenderKey(sessionId: string) {
  return `${sessionId}-active`;
}

export function createOptimisticActiveTurnLayer(
  input: OptimisticActiveTurnLayerInput,
): ActiveTurnLayerState | undefined {
  const sessionId = compactText(input.sessionId);
  if (!sessionId) return undefined;
  const turnId = compactText(input.turnId) || "optimistic";
  const updatedAt = compactText(input.updatedAt) || new Date().toISOString();
  // Optimistic layer keeps processStage + pending status; do not seed status-only
  // turnItems as a fake package (turnItems remain the answer SSOT).
  return {
    id: activeTurnMessageId(sessionId, turnId),
    renderKey: activeTurnRenderKey(sessionId),
    clientSubmissionId: compactText(input.clientSubmissionId) || undefined,
    sessionId,
    turnId,
    startedAt: updatedAt,
    updatedAt,
    status: "pending",
    processStage: input.accepted === false ? "sending" : "user_submit",
    turnItems: [],
    ledgerSeq: 0,
  };
}

export function setActiveTurnLayerForSession(
  current: Record<string, ActiveTurnLayerState>,
  sessionId: string,
  layer: ActiveTurnLayerState | undefined,
) {
  const normalizedSessionId = compactText(sessionId);
  if (!normalizedSessionId) return current;
  if (!layer) {
    if (!current[normalizedSessionId]) return current;
    const next = { ...current };
    delete next[normalizedSessionId];
    return next;
  }
  return current[normalizedSessionId] === layer ? current : { ...current, [normalizedSessionId]: layer };
}

export function bindActiveTurnLayerToTurnId(
  layer: ActiveTurnLayerState | undefined,
  turnId: string,
): ActiveTurnLayerState | undefined {
  const normalizedTurnId = compactText(turnId);
  if (!layer || !normalizedTurnId || layer.turnId === normalizedTurnId) return layer;
  return {
    ...layer,
    clientDeltaTiming: undefined,
    id: activeTurnMessageId(layer.sessionId, normalizedTurnId),
    turnId: normalizedTurnId,
  };
}

export function latestUserTurnId(detail: SessionDetail | undefined) {
  const messages = detail?.messages ?? [];
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index];
    if (message?.role !== "user") continue;
    const turnId = compactText(message.metadata?.turnId ?? message.metadata?.turn_id);
    if (turnId) return turnId.startsWith("live:") ? turnId.slice("live:".length) : turnId;
  }
  return "";
}

/** Every stream frame is a replacement/revision of turn items; no parallel text rail exists. */
export function mergeAssistantDeltaIntoActiveTurnLayer(
  previous: ActiveTurnLayerState | undefined,
  payload: AssistantDeltaEvent,
): ActiveTurnLayerState | undefined {
  const sessionId = compactText(payload.sessionId);
  const turnId = compactText(payload.turnId);
  if (!sessionId) return previous;
  const incomingLedgerSeq = normalizedLedgerSeq(payload.ledgerSeq);
  if (previous && previous.ledgerSeq > 0 && incomingLedgerSeq > 0 && incomingLedgerSeq < previous.ledgerSeq) {
    return previous;
  }
  const sameTurn = previous?.turnId === turnId;
  const base = sameTurn ? previous : undefined;
  const updatedAt = compactText(payload.updatedAt) || new Date().toISOString();
  // Binding an optimistic shell to its canonical turn is still the same logical
  // turn, so keep the submission clock; a real different turn starts fresh.
  const optimisticBase = !base && previous && previous.ledgerSeq === 0
    && isOptimisticTurnId(previous.turnId)
    ? previous
    : undefined;
  const startedAt = compactText(base?.startedAt)
    || deltaTurnStartedAt(payload)
    || compactText(optimisticBase?.startedAt)
    || updatedAt;
  const stage = compactText(payload.stage) || base?.processStage || "running";
  const status: ActiveTurnLayerState["status"] = payload.done ? "completed" : "running";
  const turnItems = consolidateSessionTurnItemsV2(base?.turnItems, payload.turnItems);
  // Empty after merge: keep processStage on the layer; do not inject a status-only TurnItem.
  if (payload.done && !hasVisibleActiveTurnProtocolContent({ turnItems })) {
    // A terminal frame whose items were already reconciled into the canonical
    // transcript must not delete the layer: the authoritative session_detail
    // lands later through the throttled apply path (planQueuedSessionDetail),
    // and deleting here reopens the 30-60ms+ projection gap this module's
    // reconcile shell contract (see reconcileActiveTurnLayerItemsWithMessages)
    // exists to close. Keep the overlay shell instead, mirroring the optimistic
    // waiting shell. A done frame for a turn this store never held has nothing
    // to preserve, so it still drops.
    if (!base) {
      return undefined;
    }
    return {
      id: activeTurnMessageId(sessionId, turnId),
      renderKey: base.renderKey || activeTurnRenderKey(sessionId),
      clientSubmissionId: base.clientSubmissionId,
      sessionId,
      turnId,
      startedAt,
      updatedAt,
      // Stay in-flight: the empty-shell projection gate renders only in-flight
      // rows, and stream-level done is not authoritative until the canonical
      // transcript settles the turn through the whole-layer path.
      status: "running",
      processStage: stage,
      turnItems,
      ledgerSeq: Math.max(base.ledgerSeq ?? 0, incomingLedgerSeq),
    };
  }
  return {
    id: activeTurnMessageId(sessionId, turnId),
    renderKey: previous?.renderKey || activeTurnRenderKey(sessionId),
    clientSubmissionId: previous?.clientSubmissionId,
    sessionId,
    turnId,
    startedAt,
    updatedAt,
    status,
    processStage: stage,
    turnItems,
    ledgerSeq: Math.max(base?.ledgerSeq ?? 0, incomingLedgerSeq),
  };
}

export function activeTurnLayerToConversationMessage(
  layer: ActiveTurnLayerState | undefined,
): ConversationMessage | undefined {
  if (!layer) return undefined;
  return {
    id: layer.id,
    role: "assistant",
    timestamp: layer.updatedAt,
    turnStartedAt: layer.startedAt || layer.updatedAt,
    turnId: layer.turnId,
    status: layer.status,
    turnItems: layer.turnItems,
    metadata: {
      kind: "session_active_turn_layer",
      sessionId: layer.sessionId,
      renderKey: layer.renderKey || activeTurnRenderKey(layer.sessionId),
      clientSubmissionId: layer.clientSubmissionId,
      ledgerSeq: layer.ledgerSeq,
      assistantDeltaTiming: layer.clientDeltaTiming,
      processStage: layer.processStage,
      activeStatusSource: layer.ledgerSeq > 0 ? "assistant_delta" : "optimistic_submit",
    },
  };
}

export function activeTurnLayerTextLength(layer: ActiveTurnLayerState | undefined): number {
  return activeTurnProtocolTextLength({ turnItems: layer?.turnItems });
}

type RunningToolTurnItem = SessionTurnItem & { type: "tool_call" };

function runningToolPaintId(item: RunningToolTurnItem) {
  return compactText(item.callId) || compactText(item.itemId) || compactText(item.id);
}

export function runningToolPaintKeys(layer: ActiveTurnLayerState | undefined) {
  const occurrences = new Map<string, number>();
  let toolOrdinal = 0;
  return (layer?.turnItems ?? []).flatMap((item) => {
    if (item.type !== "tool_call") {
      return [];
    }
    const toolName = compactText(item.toolName) || "tool";
    const occurrence = occurrences.get(toolName) ?? 0;
    occurrences.set(toolName, occurrence + 1);
    const ordinalKey = `tool-ordinal:${toolOrdinal}`;
    toolOrdinal += 1;
    if (item.status !== "pending" && item.status !== "running") {
      return [];
    }
    return [{
      toolId: runningToolPaintId(item),
      fallbackKey: `tool:${toolName}:${occurrence}`,
      ordinalKey,
    }];
  });
}

export function runningToolStartedAtEpochMs(item: RunningToolTurnItem): number {
  const exactStart = Number(item.metadata?.executionStartedAtEpochMs);
  if (Number.isFinite(exactStart) && exactStart > 0) {
    return exactStart;
  }
  // `createdAt` can precede execution while the model is still streaming the
  // tool call.  The running revision's `updatedAt` is the canonical moment the
  // executor projected the start into the live turn layer, but remains only a
  // coarse fallback for legacy packets without the exact epoch value.
  return Date.parse(item.updatedAt || item.createdAt || "");
}

export function toolStartToFirstPaintMs(
  item: RunningToolTurnItem,
  firstPaintedAtEpochMs: number | undefined,
  observedAtEpochMs: number,
) {
  const toolStartEpochMs = runningToolStartedAtEpochMs(item);
  if (!Number.isFinite(toolStartEpochMs)) {
    return 0;
  }
  const firstPaintEpochMs = Number.isFinite(firstPaintedAtEpochMs)
    ? Number(firstPaintedAtEpochMs)
    : observedAtEpochMs;
  // `0` is reserved for "not measured". A row painted in the same
  // millisecond as (or just before) executor start is still an observed paint.
  return Math.max(1, Math.round(firstPaintEpochMs - toolStartEpochMs));
}

export function selectFirstUnpaintedRunningTool(
  layer: ActiveTurnLayerState | undefined,
  paintedToolIds: readonly string[],
): {
  tool: RunningToolTurnItem | undefined;
  toolId: string;
  tools: RunningToolTurnItem[];
  toolIds: string[];
  runningToolIds: string[];
} {
  const painted = new Set(paintedToolIds.map(compactText).filter(Boolean));
  const paintKeysByToolId = new Map(
    runningToolPaintKeys(layer).map(({ toolId, fallbackKey, ordinalKey }) => [
      toolId,
      [fallbackKey, ordinalKey],
    ]),
  );
  const runningTools = (layer?.turnItems ?? []).filter((item): item is RunningToolTurnItem => (
    item.type === "tool_call" && (item.status === "pending" || item.status === "running")
  ));
  const runningToolIds = runningTools.map(runningToolPaintId).filter(Boolean);
  const tools = runningTools.filter((item) => {
    const id = runningToolPaintId(item);
    const fallbackKeys = paintKeysByToolId.get(id) ?? [];
    // A model-call placeholder can paint before the executor publishes the
    // canonical start revision.  Do not consume the one-shot measurement until
    // that revision carries a usable start time; otherwise the exact start
    // update is incorrectly treated as already painted.
    return Boolean(id)
      && !painted.has(id)
      && fallbackKeys.every((key) => !painted.has(key))
      && Number.isFinite(runningToolStartedAtEpochMs(item));
  });
  const toolIds = tools.map(runningToolPaintId).filter(Boolean);
  const tool = tools[0];
  return {
    tool,
    toolId: tool ? runningToolPaintId(tool) : "",
    tools,
    toolIds,
    runningToolIds,
  };
}

export function activeTurnTerminalRefreshKey(
  layer: ActiveTurnLayerState | undefined,
  detail?: SessionDetail,
) {
  if (!layer || !layer.turnId) {
    return "";
  }
  // A provider terminal frame can arrive before the canonical session summary
  // is persisted. Give the persisted detail its own later refresh key so the
  // directory cannot remain stuck on the earlier optimistic running summary.
  if (isActiveTurnSettledByDetail(layer, detail)) {
    return `${layer.turnId}:detail:${normalizedLedgerSeq(detail?.ledgerSeq)}`;
  }
  if (layer.status === "completed" || layer.status === "failed") {
    return `${layer.turnId}:${layer.status}:${layer.ledgerSeq}`;
  }
  return "";
}

export function isActiveTurnSettledByDetail(
  layer: ActiveTurnLayerState | undefined,
  detail: SessionDetail | undefined,
) {
  return isActiveTurnSettledByMessages(layer, detail?.messages);
}

/**
 * Settle projection over the message window alone: consumers that only hold
 * `detail.messages` (streaming-layer projection) share the exact rule without
 * needing the full detail object.
 */
export function isActiveTurnSettledByMessages(
  layer: ActiveTurnLayerState | undefined,
  messages: ConversationMessage[] | undefined,
) {
  if (!layer || !messages || !layer.turnId) return false;
  const layerUpdatedAt = Date.parse(layer.updatedAt);
  return messages.some((message) => {
    if (
      message.role !== "assistant"
      || message.metadata?.kind === "session_active_turn_layer"
      || (!hasTerminalCanonicalTurnOutcome(message) && !hasCommittedAssistantProtocolAnswer(message))
    ) {
      return false;
    }
    if (message.turnId === layer.turnId) {
      return true;
    }
    const messageTimestamp = Date.parse(message.timestamp);
    // A session has only one executing turn at a time. Once a different,
    // newer assistant turn has committed, an older live layer cannot still be
    // the active turn; keeping it would append stale process UI after the new
    // answer. Invalid or equal timestamps fail closed to the exact-turn rule.
    return Number.isFinite(layerUpdatedAt)
      && Number.isFinite(messageTimestamp)
      && messageTimestamp > layerUpdatedAt;
  });
}

/**
 * The one ConversationView-facing projection of a live active-turn layer:
 * settled layers hide the streaming message (the canonical transcript is the
 * authority), everything else renders as the in-flight assistant message.
 *
 * This hide is the atomic settle handoff, not an early deletion: it fires only
 * once the committed canonical answer is already inside the same `messages`
 * window, so the canonical row replaces the overlay in one render pass. Overlay
 * shells (including post-reconcile empty shells) therefore stay visible until
 * this rule — or the authoritative-detail apply in useSessionDetailStream —
 * retires them; nothing may delete the layer earlier.
 */
export function projectActiveTurnLayerMessage(
  layer: ActiveTurnLayerState | undefined,
  messages: ConversationMessage[] | undefined,
  authority?: ActiveTurnAuthority,
): ConversationMessage | undefined {
  if (isActiveTurnSettledByMessages(layer, messages)) return undefined;
  const message = activeTurnLayerToConversationMessage(layer);
  if (!message || message.role !== "assistant" || !layer || !isActiveTurnExecutionEnded(layer, authority)) return message;
  // Keep partial output until the canonical message window replaces it. A
  // terminal session receipt ends the activity affordance, not the transcript.
  return {
    ...message,
    status: "completed",
    metadata: {
      ...message.metadata,
      interrupted: activityOutcome(authority?.terminalReason) !== "completed",
      processStage: authority?.terminalReason,
    },
  };
}

function isActiveTurnExecutionEnded(layer: ActiveTurnLayerState, authority?: ActiveTurnAuthority) {
  if (!authority || authority.id !== layer.sessionId || !layer.turnId) return false;
  if (compactText(authority.lastTurnTerminalTurnId) !== layer.turnId) return false;
  if (!activityOutcome(authority.terminalReason)) return false;
  if (!compactText(authority.currentPhase) && !compactText(authority.status)) return false;
  if (!sessionIsAtRest(authority)) return false;
  const sequence = normalizedLedgerSeq(authority.ledgerSeq);
  return sequence > 0 && sequence >= normalizedLedgerSeq(layer.ledgerSeq);
}

export function settleActiveTurnLayerFromDetail(
  layer: ActiveTurnLayerState | undefined,
  detail: SessionDetail | undefined,
): ActiveTurnLayerState | undefined {
  return isActiveTurnSettledByDetail(layer, detail) ? undefined : layer;
}

/**
 * Settle a local optimistic layer from an index frame alone.
 *
 * The index stream is the only carrier that reaches a window which is not
 * showing the session: with its detail stream closed, a background turn that
 * already ended would otherwise keep the tab and rail spinner lit until the
 * session is opened and the detail snapshot settles the layer.
 *
 * Only a terminal for *this* layer may settle it. A receipt that cannot name
 * its turn (provider failures persist no terminal turn id) falls back to its
 * own clock and fails closed, because a late frame from an earlier turn must
 * never stop a newer local turn.
 */
export function settleActiveTurnLayerFromIndexFrame(
  layer: ActiveTurnLayerState | undefined,
  patch: Record<string, unknown> | undefined,
): ActiveTurnLayerState | undefined {
  if (!layer || !patch) return layer;
  if (layer.status !== "pending" && layer.status !== "running") return layer;
  const text = (value: unknown) => (typeof value === "string" ? value : "");
  const state = resolveSessionActivity({
    status: text(patch.status),
    currentPhase: text(patch.currentPhase),
    lastTurnStatus: text(patch.lastTurnStatus),
    terminalReason: text(patch.terminalReason),
  });
  if (state.execution !== "settled") return layer;
  const terminalTurnId = compactText(patch.lastTurnTerminalTurnId);
  if (terminalTurnId) {
    if (terminalTurnId !== compactText(layer.turnId)) return layer;
  } else {
    const receiptAt = Date.parse(text(patch.updatedAt) || text(patch.lastActive));
    const layerAt = Date.parse(layer.updatedAt);
    if (!Number.isFinite(receiptAt) || !Number.isFinite(layerAt)) return layer;
    if (receiptAt < layerAt) return layer;
  }
  // The early return above already dropped every terminal layer, so this
  // always changes status: the comparison it used to guard could not be true.
  return { ...layer, status: state.outcome === "failed" ? "failed" : "completed" };
}

type OverlayReconcileItem = {
  type: string;
  itemKey: string;
  revision: number;
};

function overlayItemIdentity(item: SessionTurnItem): OverlayReconcileItem {
  const itemKey = compactText(
    ("callId" in item && item.callId)
    || ("itemId" in item && item.itemId)
    || ("id" in item && item.id)
    || "",
  );
  const revision = Number(item.revision ?? 0);
  return {
    type: compactText(item.type),
    itemKey,
    revision: Number.isFinite(revision) && revision > 0 ? revision : 0,
  };
}

function overlayItemSortKey(item: OverlayReconcileItem) {
  return `${item.type}\u001f${item.itemKey}`;
}

/**
 * Per-item reconciliation between the optimistic/active overlay and the
 * authoritative projection (pattern: zai-org/ZCode conversationProjectionStore,
 * Apache-2.0 — refined from whole-turn settlement to item granularity).
 *
 * An overlay turn item is dropped once the canonical transcript carries an
 * item with the same identity (type + call/item id) at an equal or newer
 * revision (and, for text items at equal revision, covers its text): the
 * authoritative copy paints instead of a duplicated overlay copy, while items
 * the authority has not committed yet keep rendering from
 * the overlay. An overlay with nothing left to show is cleared entirely
 * (same contract as the whole-turn settle path).
 */
export function reconcileActiveTurnLayerItemsWithMessages(
  layer: ActiveTurnLayerState | undefined,
  messages: ConversationMessage[] | undefined,
): ActiveTurnLayerState | undefined {
  if (!layer || !layer.turnId || !messages?.length || !layer.turnItems.length) {
    return layer;
  }
  const authoritative = new Map<string, SessionTurnItem[]>();
  for (const message of messages) {
    if (message.role !== "assistant") continue;
    if (message.metadata?.kind === "session_active_turn_layer") continue;
    if (String(message.turnId || "").trim() !== layer.turnId) continue;
    for (const item of message.turnItems ?? []) {
      const identity = overlayItemIdentity(item);
      if (!identity.itemKey) continue;
      const sortKey = overlayItemSortKey(identity);
      const items = authoritative.get(sortKey) ?? [];
      items.push(item);
      authoritative.set(sortKey, items);
    }
  }
  if (authoritative.size === 0) {
    return layer;
  }
  let removed = 0;
  const remainingItems = layer.turnItems.filter((item) => {
    const identity = overlayItemIdentity(item);
    if (!identity.itemKey) {
      return true;
    }
    const candidates = authoritative.get(overlayItemSortKey(identity));
    if (!candidates) return true;
    const covered = candidates.some((candidate) => {
      const candidateRevision = overlayItemIdentity(candidate).revision;
      if (candidateRevision > identity.revision) return true;
      if (candidateRevision < identity.revision) return false;
      if (item.type === "agent_message" || item.type === "reasoning") {
        return (candidate.type === "agent_message" || candidate.type === "reasoning")
          && typeof candidate.text === "string" && typeof item.text === "string"
          && candidate.text.startsWith(item.text);
      }
      return true;
    });
    if (!covered) return true;
    removed += 1;
    return false;
  });
  if (removed === 0) {
    return layer;
  }
  // Fully reconciled but not yet settled turns keep their (now empty) overlay
  // shell so stage/status UI survives until the canonical transcript settles
  // the turn through the whole-layer path.
  return { ...layer, turnItems: remainingItems, clientDeltaTiming: undefined };
}
