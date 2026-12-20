import type { AssistantConversationTurn, ConversationMessage, SessionTurnItem } from "../../api/types/chat";
import { assistantTurnIsInFlight } from "../../routes/chatTurnProtocol";
import { sessionTurnItemOrderSequence } from "../../agent-thread/turnItemOrder";
import { isSteerGuidanceMessage } from "./conversationMessagePredicates";

type Guide = Extract<ConversationMessage, { role: "user" }>;
type Boundary = { guide: Guide; sequence: number; itemId?: string; offset?: number };

function positiveSequence(value: unknown): number | undefined {
  const sequence = typeof value === "number" ? value : Number(value);
  return Number.isSafeInteger(sequence) && sequence > 0 ? sequence : undefined;
}

function guidanceTurnId(message: ConversationMessage): string {
  return String(message.metadata?.turnId ?? "").trim();
}

export function guidanceDeliveryLabel(
  message: ConversationMessage,
  lang: "zh" | "en",
): string {
  const delivery = message.metadata?.guidanceDelivery ?? message.metadata?.turnSteerDelivery;
  if (delivery === "guide") return lang === "zh" ? "内联当前轮" : "In this turn";
  if (delivery === "queue") return lang === "zh" ? "排队下一轮" : "Queued next";
  return "";
}

export function guidanceDisplayState(message: ConversationMessage): "pending" | "drained" | "received" | "queued" | "promoted" {
  const submitted = positiveSequence(message.metadata?.guidanceSequence);
  const consumed = positiveSequence(message.metadata?.guidanceConsumedSequence);
  if (message.metadata?.guidanceState === "drained" && submitted && consumed && consumed > submitted) {
    return "drained";
  }
  // The current turn moved this input onto the next-turn queue. That is a
  // settled answer for this row, not a row still waiting to be picked up.
  if (message.metadata?.guidanceState === "queued") {
    return "queued";
  }
  if (message.metadata?.guidanceState === "promoted") {
    return "promoted";
  }
  if (message.metadata?.guidanceState === "pending") {
    return "pending";
  }
  // An optimistic stand-in has no server acknowledgement yet, so it must not
  // claim receipt; only a settled row may read as received.
  return message.metadata?.optimistic === true ? "pending" : "received";
}

function segmentMessage(
  source: AssistantConversationTurn,
  turnItems: SessionTurnItem[],
  key: string,
  last: boolean,
): AssistantConversationTurn {
  return {
    ...source,
    // Only the final segment is an actionable canonical message. Its node/id
    // still target the original backend answer; the other ids are view-only.
    id: last ? source.id : `${source.turnId}-guidance-segment:${key}`,
    status: last ? source.status : "completed",
    nodeId: last ? source.nodeId : undefined,
    branch: last ? source.branch : undefined,
    usageStats: last ? source.usageStats : undefined,
    turnItems,
    metadata: {
      ...source.metadata,
      ...(!last ? { kind: "guidance_work_segment" } : {}),
      // A tail shell without items exists only after a guide was consumed.
      // Inheriting the turn's pre-guide "queued" stage paints 排队中 under
      // the guide that already landed, which reads as if it were still waiting.
      ...(last && !turnItems.length ? { processStage: "running" } : {}),
      guidanceSegmentKey: key,
      guidanceSegmentIsLast: last,
    },
  };
}

type SplitTurnCacheEntry = {
  guides: readonly Guide[];
  messages: ConversationMessage[];
};

const splitTurnCache = new WeakMap<AssistantConversationTurn, SplitTurnCacheEntry>();

function splitTurn(source: AssistantConversationTurn, guides: Guide[]): ConversationMessage[] {
  const cached = splitTurnCache.get(source);
  if (
    cached
    && cached.guides.length === guides.length
    && cached.guides.every((guide, index) => guide === guides[index])
  ) {
    return cached.messages;
  }
  const messages = splitTurnUncached(source, guides);
  splitTurnCache.set(source, { guides: guides.slice(), messages });
  return messages;
}

function splitTurnUncached(source: AssistantConversationTurn, guides: Guide[]): ConversationMessage[] {
  const running = assistantTurnIsInFlight(source);
  const boundaries: Boundary[] = [];
  const waiting: Guide[] = [];
  const lastSequence = source.turnItems.reduce((max, item) => Math.max(max, sessionTurnItemOrderSequence(item)), 0);
  for (const guide of guides) {
    // Acknowledgement changes the badge, never the position of a submitted message.
    // Until work actually follows a pending guide, keep the preceding row live.
    const sequence = positiveSequence(guide.metadata?.guidanceSequence);
    const anchor = guide.metadata?.guidanceAnchor as { itemId?: string; offset?: number } | undefined;
    const offset = positiveSequence(anchor?.offset);
    const anchored = offset && anchor?.itemId && source.turnItems.some(
      item => item.type === "agent_message" && item.itemId === anchor.itemId && item.text.length > offset,
    );
    if (sequence === undefined || (!anchored && guidanceDisplayState(guide) !== "drained"
      && lastSequence <= sequence)) waiting.push(guide);
    else boundaries.push({ guide, sequence, itemId: anchor?.itemId, offset });
  }
  if (!boundaries.length) return [source, ...waiting];

  const buckets: SessionTurnItem[][] = Array.from({ length: boundaries.length + 1 }, () => []);
  for (const item of source.turnItems) {
    // Revisions update content/status without changing where work began. The
    // server persists creation anchors for provisional as well as native items.
    const sequence = sessionTurnItemOrderSequence(item);
    let index = 0;
    let start = 0;
    for (const [i, boundary] of boundaries.entries()) {
      if (item.type === "agent_message" && boundary.itemId === item.itemId && boundary.offset) {
        // The same streamed item may span several user submissions. Keep
        // each completed prefix in its original slot across revisions.
        const end = Math.max(start, Math.min(boundary.offset, item.text.length));
        if (end > start) {
          buckets[index].push({ ...item, text: item.text.slice(start, end), status: "completed", terminal: true });
        }
        start = end;
        index = i + 1;
      } else if (sequence > boundary.sequence) index = i + 1;
    }
    if (start && item.type === "agent_message") {
      if (start < item.text.length) buckets[index].push({ ...item, text: item.text.slice(start) });
    } else buckets[index].push(item);
  }
  // A stop/failure can settle after the guide was drained but before another
  // item arrived. Keep the canonical actions/status on the last real segment.
  const lastVisibleIndex = running ? buckets.length - 1
    : buckets.reduce((last, items, index) => items.length ? index : last, -1);
  const result: ConversationMessage[] = [];
  buckets.forEach((items, index) => {
    if (index > 0) result.push(boundaries[index - 1].guide);
    const last = index === lastVisibleIndex;
    if (!items.length && !(last && running)) return;
    const trigger = boundaries[index - 1]?.guide;
    const key = trigger ? String(trigger.metadata?.guidanceEventId ?? trigger.id) : "initial";
    result.push(segmentMessage(source, items, key, last));
  });
  return [...result, ...waiting];
}

/**
 * Render-only work segments (Codex committed input / ZCode workSegments).
 * Fold item revisions first, then cut on durable guide boundaries. No Session,
 * Turn, Journal item, or model-history message is created or changed here.
 */
export function projectGuidanceWorkSegments(messages: ConversationMessage[]): ConversationMessage[] {
  const guidesByTurn = new Map<string, Guide[]>();
  for (const message of messages) {
    if (message.role !== "user" || !isSteerGuidanceMessage(message)) continue;
    // Only a pending insert belongs in the waiting slot without an anchor.
    // Preserve recorded order for already received legacy rows.
    if (!positiveSequence(message.metadata?.guidanceSequence) && guidanceDisplayState(message) !== "pending") continue;
    const turnId = guidanceTurnId(message);
    if (!turnId) continue;
    const guides = guidesByTurn.get(turnId) ?? [];
    guides.push(message);
    guidesByTurn.set(turnId, guides);
  }
  if (!guidesByTurn.size) return messages;

  const replacements = new Map<ConversationMessage, ConversationMessage[]>();
  const removed = new Set<ConversationMessage>();
  for (const source of messages) {
    if (source.role !== "assistant") continue;
    const guides = guidesByTurn.get(source.turnId);
    if (!guides?.length) continue;
    // Unsequenced guides wait after the current work and any earlier submissions,
    // until the Journal supplies their split boundary.
    guides.sort((left, right) =>
      (positiveSequence(left.metadata?.guidanceSequence) ?? Number.POSITIVE_INFINITY)
      - (positiveSequence(right.metadata?.guidanceSequence) ?? Number.POSITIVE_INFINITY));
    // Anchor on the assistant turn itself: the guide row may sit anywhere
    // in the array, and splitting from that slot would lift the guide above
    // work that happened earlier in the same turn.
    const first = source;
    replacements.set(first, splitTurn(source, guides));
    removed.add(source);
    guides.forEach((guide) => removed.add(guide));
  }
  return messages.flatMap((message) => replacements.get(message) ?? (removed.has(message) ? [] : [message]));
}

/** Waiting guides share the live region so they cannot virtualize growing work. */
export function conversationLiveTailStartIndex(messages: ConversationMessage[]): number {
  let index = messages.length;
  let turnId = "";
  let hasTailAssistant = false;
  while (index > 0) {
    const message = messages[index - 1];
    if (isSteerGuidanceMessage(message)) {
      // 尾部等待行和紧贴最后工作段之前的同轮插入行一起留在普通流；
      // 更早的工作段仍是边界，避免把前面的历史段一起拉进 live 区。
      if (!turnId || turnId === guidanceTurnId(message)) {
        turnId = guidanceTurnId(message) || turnId;
        index -= 1;
        continue;
      }
      break;
    }
    const nextTurn = message.role === "assistant" ? message.turnId : "";
    if (!nextTurn || (turnId && turnId !== nextTurn)) break;
    // Keep the latest answer in normal flow on settlement. Moving it into
    // the measured host here would remount the whole Markdown subtree.
    if (!assistantTurnIsInFlight(message) && hasTailAssistant) break;
    turnId = nextTurn;
    hasTailAssistant = true;
    index -= 1;
  }
  return hasTailAssistant ? index : messages.length;
}
