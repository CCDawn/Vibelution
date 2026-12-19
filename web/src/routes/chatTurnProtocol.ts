import type {
  CodexTranscriptProjection,
  ConversationMessage,
  SessionTurnItem,
} from "../api/types/chat";
import { parseToolCallInput } from "../api/toolCallInput";
import { sessionTurnItemOrderSequence } from "../agent-thread/turnItemOrder";

/** The transport label is retained; the render protocol is now only TurnItems. */
export type ChatTurnRenderProtocol = "turn_items" | "empty";

export type ChatTurnProtocolSurface = {
  turnItems?: readonly SessionTurnItem[];
};

type CanonicalTurnRenderSurface = {
  protocol: ChatTurnRenderProtocol;
  answerContent: string;
  thoughtContent: string;
  codexTranscript: CodexTranscriptProjection;
  turnItems: SessionTurnItem[];
};

function compactText(value: unknown) {
  return String(value ?? "").trim();
}

const canonicalItemIdentity = (item: SessionTurnItem): string => [
  item.sessionId,
  item.turnId,
  item.type === "tool_call" ? `call:${item.callId}` : `item:${item.itemId}`,
].join("\u001f");

const shouldReplaceCanonicalItem = (current: SessionTurnItem, candidate: SessionTurnItem) => (
  candidate.revision > current.revision
  || (candidate.revision === current.revision && candidate.sequence >= current.sequence)
);

const preserveExactToolStartMetadata = (
  selected: SessionTurnItem,
  alternate: SessionTurnItem,
): SessionTurnItem => {
  if (selected.type !== "tool_call" || alternate.type !== "tool_call") {
    return selected;
  }
  const selectedStart = Number(selected.metadata?.executionStartedAtEpochMs);
  const alternateStart = Number(alternate.metadata?.executionStartedAtEpochMs);
  if (Number.isFinite(selectedStart) && selectedStart > 0) {
    return selected;
  }
  if (!Number.isFinite(alternateStart) || alternateStart <= 0) {
    return selected;
  }
  return {
    ...selected,
    metadata: {
      ...(selected.metadata ?? {}),
      executionStartedAtEpochMs: alternateStart,
    },
  };
};

export const isSessionTurnItemV2 = (item: SessionTurnItem): boolean => (
  item.version === 3
  && Boolean(item.id)
  && Boolean(item.itemId)
  && Boolean(item.sessionId)
  && Boolean(item.turnId)
);

export type SessionTurnItemsAccumulator = {
  add: (items: readonly SessionTurnItem[] | undefined) => void;
  toArray: () => SessionTurnItem[];
};

/**
 * Incremental canonical merge for long-lived coalescing (hidden pages and
 * backlog tail-coalescing): each added group updates only the latest revision
 * per identity instead of rebuilding and sorting the full canonical array on
 * every stream frame. Call `toArray()` once when the merged payload is needed.
 */
export function createSessionTurnItemsAccumulator(): SessionTurnItemsAccumulator {
  const byIdentity = new Map<string, { item: SessionTurnItem; firstIndex: number }>();
  let nextIndex = 0;
  return {
    add(items) {
      for (const item of items ?? []) {
        if (!isSessionTurnItemV2(item)) {
          continue;
        }
        const identity = canonicalItemIdentity(item);
        const firstIndex = nextIndex;
        nextIndex += 1;
        const current = byIdentity.get(identity);
        if (!current) {
          byIdentity.set(identity, { item, firstIndex });
          continue;
        }
        const replace = shouldReplaceCanonicalItem(current.item, item);
        const selected = preserveExactToolStartMetadata(
          replace ? item : current.item,
          replace ? current.item : item,
        );
        byIdentity.set(identity, { item: selected, firstIndex: current.firstIndex });
      }
    },
    toArray() {
      return [...byIdentity.entries()]
        .sort(([leftIdentity, left], [rightIdentity, right]) => (
          sessionTurnItemOrderSequence(left.item) - sessionTurnItemOrderSequence(right.item)
          || left.firstIndex - right.firstIndex
          || leftIdentity.localeCompare(rightIdentity)
        ))
        .map(([, entry]) => entry.item);
    },
  };
}

// Single-group consolidation is called from every derived selector
// (streaming/in-flight gates, status predicates, display plan, row render).
// Messages carry immutable turnItems arrays, so memoizing by array identity
// turns those repeated full-accumulator sorts into one pass per revision.
const consolidatedSingleGroupCache = new WeakMap<readonly SessionTurnItem[], SessionTurnItem[]>();

function consolidateSessionTurnItemsUncached(
  groups: Array<readonly SessionTurnItem[] | undefined>,
): SessionTurnItem[] {
  const accumulator = createSessionTurnItemsAccumulator();
  for (const group of groups) {
    accumulator.add(group);
  }
  return accumulator.toArray();
}

/**
 * Merge stream frames by stable item identity.  A later revision replaces one
 * item only; no text field is concatenated outside the item that owns it.
 */
export const consolidateSessionTurnItemsV2 = (
  ...groups: Array<readonly SessionTurnItem[] | undefined>
): SessionTurnItem[] => {
  if (groups.length === 1) {
    const group = groups[0];
    if (group && typeof group === "object") {
      const cached = consolidatedSingleGroupCache.get(group);
      if (cached) {
        return cached;
      }
      const consolidated = consolidateSessionTurnItemsUncached(groups);
      consolidatedSingleGroupCache.set(group, consolidated);
      return consolidated;
    }
  }
  return consolidateSessionTurnItemsUncached(groups);
};

export const isFinalAnswerTurnItem = (
  item: SessionTurnItem,
): item is Extract<SessionTurnItem, { type: "agent_message" }> => (
  item.type === "agent_message" && item.phase === "final_answer"
);

export const finalAnswerTextFromTurnItems = (items: readonly SessionTurnItem[]) => (
  items
    .filter(isFinalAnswerTurnItem)
    .map((item) => compactText(item.text))
    .filter(Boolean)
    .join("\n\n")
);

export const reasoningTextFromTurnItems = (items: readonly SessionTurnItem[]) => (
  items
    .filter((item) => item.type === "reasoning")
    .map((item) => compactText(item.text))
    .filter(Boolean)
    .join("\n\n")
);

/** The only ConversationMessage selector for assistant-owned process data. */
export const assistantTurnItemsForMessage = (message: ConversationMessage): SessionTurnItem[] => (
  message.role === "assistant" ? consolidateSessionTurnItemsV2(message.turnItems) : []
);

/** Real turn outcomes only: committed final answer or failed error item. */
export const hasTerminalTurnOutcomeItems = (items: readonly SessionTurnItem[]) => (
  items.some((item) => (
    item.terminal === true
    && (
      (isFinalAnswerTurnItem(item) && (item.status === "completed" || item.status === "failed"))
      || (item.type === "error" && item.status === "failed")
    )
  ))
);

const assistantTerminalOutcomeCache = new WeakMap<ConversationMessage, boolean>();
const assistantFinalAnswerTextCache = new WeakMap<ConversationMessage, string>();
const assistantReasoningTextCache = new WeakMap<ConversationMessage, string>();
const assistantStatusTurnItemsCache = new WeakMap<
  ConversationMessage,
  Array<Extract<SessionTurnItem, { type: "status" | "retry" | "error" }>>
>();
const assistantToolCallTurnItemsCache = new WeakMap<
  ConversationMessage,
  Array<Extract<SessionTurnItem, { type: "tool_call" }>>
>();

const assistantTurnHasTerminalItemOutcome = (message: ConversationMessage): boolean => {
  const cached = assistantTerminalOutcomeCache.get(message);
  if (cached !== undefined) {
    return cached;
  }
  const outcome = hasTerminalTurnOutcomeItems(assistantTurnItemsForMessage(message));
  assistantTerminalOutcomeCache.set(message, outcome);
  return outcome;
};

/** Token-streaming behaviors: answer text is actively revising. */
export const assistantTurnIsStreaming = (message: ConversationMessage): boolean => (
  message.role === "assistant"
  && message.status === "running"
  && !assistantTurnHasTerminalItemOutcome(message)
);

/** Pending or running — waiting shell / Thinking placeholder gate (broader than streaming). */
export const assistantTurnIsInFlight = (message: ConversationMessage): boolean => (
  message.role === "assistant"
  && (message.status === "pending" || message.status === "running")
  && !assistantTurnHasTerminalItemOutcome(message)
);

export const assistantFinalAnswerText = (message: ConversationMessage): string => {
  if (message.role !== "assistant") {
    return "";
  }
  const cached = assistantFinalAnswerTextCache.get(message);
  if (cached !== undefined) {
    return cached;
  }
  const text = finalAnswerTextFromTurnItems(message.turnItems);
  assistantFinalAnswerTextCache.set(message, text);
  return text;
};

export const assistantReasoningText = (message: ConversationMessage): string => {
  if (message.role !== "assistant") {
    return "";
  }
  const cached = assistantReasoningTextCache.get(message);
  if (cached !== undefined) {
    return cached;
  }
  const text = reasoningTextFromTurnItems(message.turnItems);
  assistantReasoningTextCache.set(message, text);
  return text;
};

export const assistantStatusTurnItems = (message: ConversationMessage): Array<Extract<SessionTurnItem, { type: "status" | "retry" | "error" }>> => {
  if (message.role !== "assistant") {
    return [];
  }
  const cached = assistantStatusTurnItemsCache.get(message);
  if (cached) {
    return cached;
  }
  const items = assistantTurnItemsForMessage(message).filter((item): item is Extract<SessionTurnItem, { type: "status" | "retry" | "error" }> => (
    item.type === "status" || item.type === "retry" || item.type === "error"
  ));
  assistantStatusTurnItemsCache.set(message, items);
  return items;
};

export const assistantToolCallTurnItems = (message: ConversationMessage): Array<Extract<SessionTurnItem, { type: "tool_call" }>> => {
  if (message.role !== "assistant") {
    return [];
  }
  const cached = assistantToolCallTurnItemsCache.get(message);
  if (cached) {
    return cached;
  }
  const items = assistantTurnItemsForMessage(message).filter((item): item is Extract<SessionTurnItem, { type: "tool_call" }> => item.type === "tool_call");
  assistantToolCallTurnItemsCache.set(message, items);
  return items;
};

function cellTone(item: SessionTurnItem): "neutral" | "running" | "warning" | "error" {
  if (item.status === "failed" || item.type === "error") return "error";
  if (item.status === "pending" || item.status === "running") return "running";
  return "neutral";
}

/** Semantic tool outcomes that render as a warning on a completed call. */
const DEGRADED_TOOL_SEMANTIC_STATUSES = new Set(["degraded", "fallback", "partial"]);

function toolSemanticStatus(item: Extract<SessionTurnItem, { type: "tool_call" }>) {
  return compactText(item.semanticStatus).toLowerCase();
}

export function toolTurnItemIsDegraded(item: SessionTurnItem): boolean {
  return item.type === "tool_call"
    && item.status === "completed"
    && DEGRADED_TOOL_SEMANTIC_STATUSES.has(toolSemanticStatus(item));
}

/** A local renderer projection. It is never stored back on ConversationMessage. */
export function codexTranscriptFromTurnItems(
  items: readonly SessionTurnItem[],
): CodexTranscriptProjection {
  const cells = items.flatMap<CodexTranscriptProjection["cells"][number]>((item) => {
    const base = {
      // Revisions replace one logical row; the renderer key must stay on the
      // stable item identity instead of remounting for every streamed frame.
      id: item.itemId,
      messageId: item.itemId,
      status: item.status,
      tone: cellTone(item),
      phase: item.type === "agent_message" ? item.phase : undefined,
      terminal: item.terminal,
      diagnosticSummary: item.diagnosticSummary,
      sourceItemId: item.itemId,
      originType: item.type,
      // Canonical stamps ride along untouched; the conversation layer derives
      // the reasoning duration from them (see conversationThoughtDuration.ts).
      createdAt: item.createdAt,
      updatedAt: item.updatedAt,
    };
    if (item.type === "agent_message") {
      const text = compactText(item.text);
      return text ? [{ ...base, kind: "assistant_markdown", text }] : [];
    }
    if (item.type === "reasoning") {
      const text = compactText(item.text);
      return text ? [{ ...base, kind: "reasoning_summary", text }] : [];
    }
    if (item.type === "tool_call") {
      const degraded = toolTurnItemIsDegraded(item);
      const cancelled = item.status === "completed" && toolSemanticStatus(item) === "cancelled";
      return [{
        ...base,
        kind: "tool_call",
        status: cancelled ? "cancelled" : degraded ? "degraded" : base.status,
        tone: degraded ? "warning" : base.tone,
        title: item.toolName,
        text: item.output,
        summary: item.summary,
        // The canonical input is what can name a *running* tool's target; output
        // and summary stay empty until it finishes, which left the row showing a
        // bare action label with nothing to identify the file or query.
        toolArguments: parseToolCallInput(item.input),
      }];
    }
    if (item.type === "retry") {
      return [{ ...base, kind: "status", title: "model_retry", text: item.reason, summary: item.reason }];
    }
    if (item.type === "status") {
      return [{ ...base, kind: "status", title: item.title || item.code, text: item.text, summary: item.summary }];
    }
    return [{ ...base, kind: "error_notice", tone: "error", title: item.code, text: item.text, summary: item.summary }];
  });
  return {
    version: 1,
    source: "native",
    messageId: items[0]?.itemId || "turn-items",
    cells,
    toolCalls: [],
    terminalOperations: [],
    terminalSessions: [],
    modelObservations: [],
  };
}

export const resolveAssistantTurnRenderSurface = (
  input: ChatTurnProtocolSurface,
): CanonicalTurnRenderSurface => {
  const turnItems = consolidateSessionTurnItemsV2(input.turnItems);
  return {
    protocol: turnItems.length > 0 ? "turn_items" : "empty",
    answerContent: finalAnswerTextFromTurnItems(turnItems),
    thoughtContent: reasoningTextFromTurnItems(turnItems),
    codexTranscript: codexTranscriptFromTurnItems(turnItems),
    turnItems,
  };
};

export function resolveAssistantTurnRenderProtocol(surface: ChatTurnProtocolSurface): ChatTurnRenderProtocol {
  // `consolidateSessionTurnItemsV2` filters with `isSessionTurnItemV2` and only
  // deduplicates, so the canonical array is non-empty iff at least one valid
  // item exists. Avoid building the full render surface (answer/thought joins
  // and transcript cells) just to answer "turn_items" vs "empty".
  return surface.turnItems?.some(isSessionTurnItemV2) ? "turn_items" : "empty";
}

export function activeTurnProtocolTextLength(surface: ChatTurnProtocolSurface) {
  const turnItems = consolidateSessionTurnItemsV2(surface.turnItems);
  return compactedTextGroupLength(turnItems, isFinalAnswerTurnItem)
    + compactedTextGroupLength(turnItems, (item) => item.type === "reasoning");
}

function compactedTextGroupLength(
  items: readonly SessionTurnItem[],
  predicate: (item: SessionTurnItem) => boolean,
) {
  let total = 0;
  let count = 0;
  for (const item of items) {
    if (!predicate(item)) continue;
    const text = "text" in item ? compactText(item.text) : "";
    if (!text) continue;
    total += text.length;
    count += 1;
  }
  // Matches finalAnswerTextFromTurnItems/reasoningTextFromTurnItems join("\n\n").
  return count === 0 ? 0 : total + (count - 1) * 2;
}

export function hasVisibleActiveTurnProtocolContent(surface: ChatTurnProtocolSurface) {
  return Boolean(surface.turnItems?.some(isSessionTurnItemV2));
}

export function hasCommittedAssistantProtocolAnswer(message: ConversationMessage) {
  if (message.role !== "assistant" || message.status !== "completed") return false;
  return consolidateSessionTurnItemsV2(message.turnItems).some((item) => (
    isFinalAnswerTurnItem(item)
    && item.status === "completed"
    && item.terminal === true
    && Boolean(compactText(item.text))
  ));
}

/**
 * True only when the message carries a real terminal turn outcome (committed
 * final answer or failed error). Terminal tool/reasoning items belong to
 * intermediate segments of a still-running turn and must not settle live UI.
 */
export const hasTerminalCanonicalTurnOutcome = (message: ConversationMessage): boolean => (
  message.role === "assistant"
  && (message.status === "completed" || message.status === "failed")
  && assistantTurnHasTerminalItemOutcome(message)
);

/**
 * Streaming frames recreate the active turn message object every drain; keeping
 * the projection reference-stable for unchanged (immutable) messages is what
 * lets downstream row-level memo skip history rows during streaming.
 */
const conversationMessageProjectionCache = new WeakMap<ConversationMessage, ConversationMessage>();

/** Normalize only the canonical item sequence; never create legacy display fields. */
export const projectConversationMessageFromTurnItemsV2 = (
  message: ConversationMessage,
): ConversationMessage => {
  if (message.role !== "assistant") {
    return message;
  }
  const cached = conversationMessageProjectionCache.get(message);
  if (cached) {
    return cached;
  }
  const projected: ConversationMessage = {
    ...message,
    turnItems: consolidateSessionTurnItemsV2(message.turnItems),
  };
  conversationMessageProjectionCache.set(message, projected);
  return projected;
};
