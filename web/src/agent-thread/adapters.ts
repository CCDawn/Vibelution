import type { ConversationMessage, SessionTurnItem } from "../api/types";
import { parseToolCallInput } from "../api/toolCallInput";
import { sessionTurnItemOrderSequence } from "./turnItemOrder";
import type {
  AgentMentalPart,
  AgentMentalSnapshot,
  AgentMessage,
  AgentMessagePart,
  AgentRuntimeEventPart,
  AgentThoughtPart,
  AgentToolCallPart,
} from "./types";
import { isInternalStreamingStatusContent, isInternalStreamingStatusStage } from "../components/conversation/conversationInternalStatus";

/**
 * Reference-stable adapter output: the timeline projection reruns on every
 * streaming drain, and downstream operation/timeline-item caches key on the
 * AgentMessage identity. Unchanged immutable inputs must keep returning the
 * same object or those caches miss every frame.
 */
const agentMessageAdapterCache = new WeakMap<ConversationMessage, AgentMessage>();

/**
 * Item objects are preserved by `consolidateSessionTurnItemsV2` across frames,
 * while the enclosing message object is recreated on every stream revision.
 * Cache each converted part by item reference so unchanged thoughts/tools are
 * not re-read or re-normalized every frame; WeakMap entries die with the item.
 */
const agentItemPartCache = new WeakMap<SessionTurnItem, AgentMessagePart | null>();

export function conversationMessageToAgentMessage(message: ConversationMessage): AgentMessage {
  const cached = agentMessageAdapterCache.get(message);
  if (cached) {
    return cached;
  }
  const parts = conversationMessageToAgentParts(message);
  const agentMessage: AgentMessage = {
    id: message.id,
    role: message.role,
    createdAt: message.timestamp,
    streaming: message.role === "assistant" && message.status === "running",
    turnId: message.role === "assistant" ? message.turnId : messageTurnId(message),
    branchId: message.branch?.branchId,
    source: {
      kind: "conversation-message",
      id: message.id,
      metadata: message.metadata,
    },
    parts,
    metadata: message.metadata,
  };
  agentMessageAdapterCache.set(message, agentMessage);
  return agentMessage;
}

export function conversationMessageToAgentParts(message: ConversationMessage): AgentMessagePart[] {
  if (message.role === "user") {
    return [
      ...textPartForMessage(message),
      ...attachmentPartsForMessage(message),
      ...referencePartsForMessage(message),
    ];
  }

  return assistantTurnItemsToAgentParts(message.turnItems);
}

function assistantTurnItemsToAgentParts(items: readonly SessionTurnItem[]): AgentMessagePart[] {
  if (items.length === 0) {
    return [];
  }
  const ordered = items.length === 1
    ? items
    : [...items].sort((left, right) => (
      sessionTurnItemOrderSequence(left) - sessionTurnItemOrderSequence(right)
      || normalizedSequence(left.revision) - normalizedSequence(right.revision)
    ));
  const parts: AgentMessagePart[] = [];
  for (const item of ordered) {
    const part = assistantTurnItemToAgentPart(item);
    if (part) {
      parts.push(part);
    }
  }
  return parts;
}

function assistantTurnItemToAgentPart(item: SessionTurnItem): AgentMessagePart | null {
  if (agentItemPartCache.has(item)) {
    return agentItemPartCache.get(item) ?? null;
  }
  const part = buildAssistantTurnItemAgentPart(item);
  agentItemPartCache.set(item, part);
  return part;
}

function buildAssistantTurnItemAgentPart(item: SessionTurnItem): AgentMessagePart | null {
  if (item.type === "status" && (
    isInternalStreamingStatusStage(item.code)
    || isInternalStreamingStatusContent(item.text)
  )) {
    return null;
  }
  if (item.type === "agent_message") {
    const text = compactText(item.text);
    return text ? {
      id: item.id,
      type: "text",
      channel: "answer",
      text,
    } : null;
  }
  if (item.type === "reasoning") {
    const text = compactText(item.text);
    const summary = compactText(item.summary);
    return text && !isInternalThoughtPlaceholder(text, summary) ? {
      id: item.id,
      type: "thought",
      text,
      summary,
      status: item.status,
      sequence: sessionTurnItemOrderSequence(item),
      timestamp: item.updatedAt ?? item.createdAt,
      createdAt: item.createdAt,
      updatedAt: item.updatedAt,
      contentTruncated: item.contentTruncated,
      contentLength: item.contentLength,
    } satisfies AgentThoughtPart : null;
  }
  if (item.type === "status" && item.code === "mental_snapshot") {
    return {
      id: item.id,
      type: "mental",
      status: item.status,
      snapshot: mentalSnapshotFromTurnItem(item.metadata?.mentalSnapshot),
      summary: compactText(item.text || item.summary),
      sequence: sessionTurnItemOrderSequence(item),
      timestamp: item.updatedAt ?? item.createdAt,
    } satisfies AgentMentalPart;
  }
  if (item.type === "tool_call") {
    // Failed tool calls carry structured journal facts ({code, message});
    // the view already renders `part.error`, so only the message (code as
    // fallback) needs to arrive here. Legacy items without `error` keep
    // `undefined`, matching the previous output exactly.
    const structuredError = compactText(item.error?.message) || compactText(item.error?.code);
    return {
      id: item.id,
      type: "tool-call",
      name: compactText(item.toolName) || "tool",
      status: item.status,
      summary: compactText(item.summary),
      // The canonical tool input is what lets a *running* tool row name its
      // target; result-derived summaries do not exist until it finishes.
      arguments: parseToolCallInput(item.input),
      resultPreview: compactText(item.output),
      error: structuredError || undefined,
      sequence: sessionTurnItemOrderSequence(item),
      timestamp: item.updatedAt ?? item.createdAt,
      source: "feedback-event",
    } satisfies AgentToolCallPart;
  }
  const retry = item.type === "retry";
  return {
    id: item.id,
    type: "runtime-event",
    kind: "status",
    name: retry ? "model_retry" : item.type === "error" ? item.code : item.code,
    status: item.status,
    summary: retry ? item.reason : item.text,
    error: item.type === "error" ? item.text : undefined,
    sequence: sessionTurnItemOrderSequence(item),
    timestamp: item.updatedAt ?? item.createdAt,
  } satisfies AgentRuntimeEventPart;
}

function mentalSnapshotFromTurnItem(value: unknown): AgentMentalSnapshot | undefined {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return undefined;
  }
  const snapshot = value as Record<string, unknown>;
  const number = (raw: unknown) => {
    const parsed = Number(raw ?? 0);
    return Number.isFinite(parsed) ? parsed : 0;
  };
  return {
    mood: String(snapshot.mood ?? ""),
    feeling: String(snapshot.feeling ?? ""),
    whisper: String(snapshot.whisper ?? ""),
    summary: String(snapshot.summary ?? ""),
    cognitiveState: String(snapshot.cognitiveState ?? ""),
    confidence: number(snapshot.confidence),
    sampleSize: number(snapshot.sampleSize),
    interventionCount: number(snapshot.interventionCount),
    updatedAt: String(snapshot.updatedAt ?? ""),
    source: String(snapshot.source ?? ""),
    intervention: typeof snapshot.intervention === "string" ? snapshot.intervention : undefined,
    metrics: snapshot.metrics && typeof snapshot.metrics === "object" && !Array.isArray(snapshot.metrics)
      ? snapshot.metrics as Record<string, unknown>
      : undefined,
    historyTail: Array.isArray(snapshot.historyTail)
      ? snapshot.historyTail.flatMap((entry) => {
        if (!entry || typeof entry !== "object" || Array.isArray(entry)) {
          return [];
        }
        const item = entry as Record<string, unknown>;
        return [{
          cognitiveState: String(item.cognitiveState ?? ""),
          confidence: number(item.confidence),
          timestamp: String(item.timestamp ?? ""),
        }];
      })
      : undefined,
  };
}

function textPartForMessage(message: ConversationMessage): AgentMessagePart[] {
  if (message.role !== "user") {
    return [];
  }
  const text = compactText(message.content);
  if (!text) {
    return [];
  }
  return [{
    id: `${message.id}-text`,
    type: "text",
    channel: "user",
    text,
  }];
}

function attachmentPartsForMessage(message: ConversationMessage): AgentMessagePart[] {
  if (message.role !== "user") {
    return [];
  }
  return (message.attachments ?? []).map((attachment, index) => ({
    id: `${message.id}-attachment-${attachment.artifactId || index}`,
    type: "attachment",
    attachment,
  }));
}

function referencePartsForMessage(message: ConversationMessage): AgentMessagePart[] {
  if (message.role !== "user") {
    return [];
  }
  return (message.references ?? []).map((reference, index) => ({
    id: `${message.id}-reference-${reference.referenceId || reference.sessionId || index}`,
    type: "reference",
    reference,
  }));
}

function messageTurnId(message: ConversationMessage) {
  const value = message.metadata?.turnId;
  if (typeof value !== "string") {
    return undefined;
  }
  const trimmed = value.trim();
  if (!trimmed) {
    return undefined;
  }
  return trimmed.startsWith("live:") ? trimmed.slice("live:".length) : trimmed;
}

function normalizedSequence(value: unknown) {
  const numeric = Number(value ?? 0);
  return Number.isFinite(numeric) ? numeric : 0;
}

function compactText(value: unknown) {
  return String(value ?? "").trim();
}

const INTERNAL_THOUGHT_PLACEHOLDERS = new Set([
  "internal",
  "internal_thought",
  "internal reasoning",
  "internal process",
]);
const INTERNAL_THOUGHT_PREFIX = "internal";
const INTERNAL_THOUGHT_EXACT_LIMIT = 64;
const INTERNAL_THOUGHT_PREFIX_SCAN = 32;

function isInternalThoughtPlaceholder(text: string, summary: string) {
  const trimmedText = text.trim();
  if (!trimmedText) {
    return true;
  }
  if (trimmedText.length <= INTERNAL_THOUGHT_EXACT_LIMIT) {
    const normalizedText = trimmedText.toLowerCase();
    if (INTERNAL_THOUGHT_PLACEHOLDERS.has(normalizedText)) {
      return true;
    }
    const normalizedSummary = summary.trim().toLowerCase();
    return normalizedText === normalizedSummary && normalizedText.startsWith(INTERNAL_THOUGHT_PREFIX);
  }
  // A long thought can only be hidden by the exact "text === summary" rule.
  // Scan a tiny prefix instead of lowercasing the whole body; the long form
  // requires an identical raw body, so the common huge-thought case exits here.
  if (!trimmedText.slice(0, INTERNAL_THOUGHT_PREFIX_SCAN).toLowerCase().startsWith(INTERNAL_THOUGHT_PREFIX)) {
    return false;
  }
  const trimmedSummary = summary.trim();
  return trimmedSummary.length === trimmedText.length && trimmedSummary === trimmedText;
}
