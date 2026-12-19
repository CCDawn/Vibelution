import type { SessionSecondaryLists } from "../api/chat";
import { ConversationAttachment, ConversationMessage, SessionDetail, SessionMessageWindow, SessionReferenceAttachment, SessionStreamEvent, SessionSummary } from "../api/types";
import { postBrowserTelemetry } from "../app/browserTelemetry";
import { sessionActivityPolicy } from "./sessionActivityState";
import { hasTerminalCanonicalTurnOutcome } from "./chatTurnProtocol";
import {  editMessageIndex,
  editMessageTurnId,
  mergeEditResubmitDetailWithOutcome,
} from "./chat/chatEditResubmitState";
import { isSessionDeleteTombstoned, sessionDeleteTombstoneOrigin } from "./sessionDeleteTombstone";
import { messageSequenceOrder } from "../components/conversation/conversationMessageOrder";
import { isLiveOverlayMessage } from "../components/conversation/conversationMessagePredicates";

export type OptimisticUserMessageInput = {
  sessionId: string;
  clientSubmissionId: string;
  content: string;
  attachmentIds?: string[];
  attachments?: ConversationAttachment[];
  references?: SessionReferenceAttachment[];
  createdAt?: string;
};

const OPTIMISTIC_USER_MESSAGE_METADATA_KEY = "optimisticUserMessage";
const CLIENT_SUBMISSION_ID_METADATA_KEY = "clientSubmissionId";
let fallbackSubmissionSequence = 0;

/**
 * Tail sequence for a locally appended user row. The journal numbers durable
 * messages, so a fresh row parks one past the highest sequenced entry; the next
 * optimistic send sees the index already written on its predecessor and steps
 * again. That keeps local order on the same sequence axis as the journal
 * instead of leaving the row unsequenced for the renderer to guess.
 */
function nextOptimisticMessageIndex(detail: SessionDetail): number {
  return (detail.messages ?? []).reduce((highest, message) => {
    if (isLiveOverlayMessage(message)) {
      return highest;
    }
    const order = messageSequenceOrder(message);
    return Number.isFinite(order) ? Math.max(highest, order) : highest;
  }, 0) + 1;
}

export function createClientSubmissionId(sessionId: string): string {
  const randomUuid = globalThis.crypto?.randomUUID?.();
  if (randomUuid) {
    return `submission-${randomUuid}`;
  }
  fallbackSubmissionSequence += 1;
  const sessionToken = String(sessionId || "session").replace(/[^a-zA-Z0-9_-]/g, "_");
  return `submission-${sessionToken}-${Date.now().toString(36)}-${fallbackSubmissionSequence.toString(36)}`;
}

function optimisticUserMessageId(input: OptimisticUserMessageInput): string {
  return `optimistic-user-${input.clientSubmissionId}`;
}

function conversationMessageClientSubmissionId(message: ConversationMessage): string {
  return String(message.metadata?.[CLIENT_SUBMISSION_ID_METADATA_KEY] ?? "").trim();
}

function isMatchingUserSubmission(message: ConversationMessage, input: OptimisticUserMessageInput): boolean {
  return message.role === "user"
    && conversationMessageClientSubmissionId(message) === input.clientSubmissionId;
}

function isMatchingOptimisticUserMessage(message: ConversationMessage, input: OptimisticUserMessageInput): boolean {
  return isMatchingUserSubmission(message, input)
    && message.metadata?.[OPTIMISTIC_USER_MESSAGE_METADATA_KEY] === true;
}

function isOptimisticUserMessage(message: ConversationMessage): boolean {
  return message.role === "user" && message.metadata?.[OPTIMISTIC_USER_MESSAGE_METADATA_KEY] === true;
}

function isCommittedUserMessage(message: ConversationMessage): boolean {
  return message.role === "user" && message.metadata?.[OPTIMISTIC_USER_MESSAGE_METADATA_KEY] !== true;
}

export type UnsettledOptimisticUserWindow = {
  optimisticCount: number;
  canonicalUserCount: number;
  reason: "canonical_user_absent" | "client_submission_id_missing";
};

/**
 * Diagnosis for a window where an optimistic user row never settles. The
 * canonical row only clears its optimistic twin when it carries the same
 * `clientSubmissionId`, so "canonical row not merged yet" and "canonical row
 * merged without that metadata" look identical on screen but need different
 * fixes. Measured here instead of guessing after the duplicate disappears.
 */
export function describeUnsettledOptimisticUserWindow(
  messages: ConversationMessage[],
): UnsettledOptimisticUserWindow | undefined {
  const optimisticCount = messages.filter(isOptimisticUserMessage).length;
  if (optimisticCount === 0) {
    return undefined;
  }
  const committedUserMessages = messages.filter(isCommittedUserMessage);
  if (committedUserMessages.some(conversationMessageClientSubmissionId)) {
    return undefined;
  }
  return {
    optimisticCount,
    canonicalUserCount: committedUserMessages.length,
    reason: committedUserMessages.length > 0 ? "client_submission_id_missing" : "canonical_user_absent",
  };
}

// The merge path runs on every detail/SSE apply, so one report per submission is
// enough; an unfixed duplicate would otherwise flood the runtime scene.
const reportedUnsettledOptimisticWindows = new Set<string>();

function reportUnsettledOptimisticUserWindow(
  messages: ConversationMessage[],
  sessionId: string | undefined,
) {
  const diagnosis = describeUnsettledOptimisticUserWindow(messages);
  if (!diagnosis) {
    return;
  }
  const clientSubmissionId = messages
    .filter(isOptimisticUserMessage)
    .map(conversationMessageClientSubmissionId)
    .find(Boolean) ?? "";
  const reportKey = `${sessionId ?? ""}\u001f${clientSubmissionId || diagnosis.reason}`;
  if (reportedUnsettledOptimisticWindows.has(reportKey)) {
    return;
  }
  reportedUnsettledOptimisticWindows.add(reportKey);
  postBrowserTelemetry({
    phase: "chat_session_state",
    eventCode: "browser.chat_session_state.optimistic_user_row_unsettled",
    message: "Optimistic user row is still rendered next to its canonical row.",
    level: "warning",
    fields: {
      sessionId: sessionId ?? "",
      clientSubmissionId,
      optimisticCount: diagnosis.optimisticCount,
      canonicalUserCount: diagnosis.canonicalUserCount,
      reason: diagnosis.reason,
    },
  });
}

// A merge runs on every detail apply and SSE frame, so only one that costs more
// than a frame is worth reporting, and at most once per throttle window;
// otherwise a slow transcript floods the runtime scene.
const TRANSCRIPT_MERGE_SLOW_MS = 16;
const TRANSCRIPT_MERGE_REPORT_THROTTLE_MS = 2000;
let lastTranscriptMergeReportAtMs = 0;

function transcriptMergeNowMs(): number {
  return typeof performance !== "undefined" && typeof performance.now === "function"
    ? performance.now()
    : Date.now();
}

function reportSlowTranscriptMerge(
  path: "append" | "merge",
  previousCount: number,
  nextCount: number,
  durationMs: number,
): void {
  if (durationMs < TRANSCRIPT_MERGE_SLOW_MS) {
    return;
  }
  const nowMs = Date.now();
  if (nowMs - lastTranscriptMergeReportAtMs < TRANSCRIPT_MERGE_REPORT_THROTTLE_MS) {
    return;
  }
  lastTranscriptMergeReportAtMs = nowMs;
  try {
    postBrowserTelemetry({
      phase: "chat_session_state",
      eventCode: "browser.chat_session_state.transcript_merge_slow",
      message: "Transcript window merge exceeded one frame.",
      level: "info",
      fields: {
        path,
        previousCount,
        nextCount,
        durationMs: Math.round(durationMs),
      },
    });
  } catch {
    // Telemetry must never break the apply path.
  }
}

/** Canonical user rows can lose `clientSubmissionId` on the way through the
 * server projection. Falling back to the turn binding and then to a bounded
 * content+time pairing keeps the optimistic twin from surviving forever, while
 * one canonical row can only ever settle one optimistic row. */
const OPTIMISTIC_SETTLE_TIME_WINDOW_MS = 2 * 60 * 1000;

function optimisticMessageTurnId(message: ConversationMessage): string {
  return String(message.metadata?.turnId ?? message.metadata?.turn_id ?? "")
    .replace(/^live:/, "")
    .trim();
}

function optimisticMessageContentKey(message: ConversationMessage): string {
  if (message.role !== "user") {
    return "";
  }
  return String(message.content ?? "").replace(/\s+/g, " ").trim();
}
function optimisticMessageTimestampMs(message: ConversationMessage): number {
  const parsed = Date.parse(String(message.timestamp ?? ""));
  return Number.isFinite(parsed) ? parsed : Number.NaN;
}

function settlesOptimisticByContent(
  committed: ConversationMessage,
  optimistic: ConversationMessage,
): boolean {
  // A canonical row that still carries its own submission id belongs to a
  // different submission: only metadata loss justifies content pairing, so two
  // identical prompts sent back to back both stay visible.
  if (conversationMessageClientSubmissionId(committed)) {
    return false;
  }
  const optimisticText = optimisticMessageContentKey(optimistic);  if (!optimisticText || optimisticMessageContentKey(committed) !== optimisticText) {
    return false;
  }
  const committedAt = optimisticMessageTimestampMs(committed);
  const optimisticAt = optimisticMessageTimestampMs(optimistic);
  if (!Number.isFinite(committedAt) || !Number.isFinite(optimisticAt)) {
    return false;
  }
  return Math.abs(committedAt - optimisticAt) <= OPTIMISTIC_SETTLE_TIME_WINDOW_MS;
}

export function removeSettledOptimisticUserMessages(messages: ConversationMessage[]): ConversationMessage[] {
  const optimisticMessages = messages.filter(isOptimisticUserMessage);
  if (optimisticMessages.length === 0) {
    return messages;
  }
  const committedMessages = messages.filter(isCommittedUserMessage);
  const committedSubmissionIds = new Set(
    committedMessages.map(conversationMessageClientSubmissionId).filter(Boolean),
  );
  const committedTurnIds = new Set(committedMessages.map(optimisticMessageTurnId).filter(Boolean));
  // Each canonical row settles at most one optimistic row, so a user who sends
  // the same text twice never loses the second optimistic row to the first.
  const claimedCommitted = new Set<ConversationMessage>();
  const settled = new Set<ConversationMessage>();
  for (const optimistic of optimisticMessages) {
    const clientSubmissionId = conversationMessageClientSubmissionId(optimistic);
    if (clientSubmissionId && committedSubmissionIds.has(clientSubmissionId)) {
      settled.add(optimistic);
      continue;
    }
    const turnId = optimisticMessageTurnId(optimistic);
    if (turnId && committedTurnIds.has(turnId)) {
      settled.add(optimistic);
      continue;
    }
    const contentMatch = committedMessages.find((candidate) => (
      !claimedCommitted.has(candidate) && settlesOptimisticByContent(candidate, optimistic)
    ));
    if (contentMatch) {
      claimedCommitted.add(contentMatch);
      settled.add(optimistic);
    }
  }
  if (settled.size === 0) {
    return messages;
  }
  return messages.filter((message) => !settled.has(message));
}
const TRANSIENT_LIVE_OVERLAY_KIND = "session_live_overlay";

type AssistantConversationTurnMessage = Extract<ConversationMessage, { role: "assistant" }>;

/**
 * Backend live overlays project an executing turn (`<sessionId>-message-live-<turnId>`).
 * They are transient UI state, not durable transcript entries.
 */
function isTransientLiveOverlayMessage(message: ConversationMessage): message is AssistantConversationTurnMessage {
  if (message.role !== "assistant") {
    return false;
  }
  if (String(message.metadata?.kind ?? "").trim() === TRANSIENT_LIVE_OVERLAY_KIND) {
    return true;
  }
  return /-message-live-/.test(String(message.id || ""));
}

function removeSupersededTransientLiveOverlays(
  messages: ConversationMessage[],
): ConversationMessage[] {
  const terminalAssistantTurnIds = new Set(
    messages
      .filter((message): message is AssistantConversationTurnMessage => (
        message.role === "assistant"
        && !isTransientLiveOverlayMessage(message)
        && hasTerminalCanonicalTurnOutcome(message)
      ))
      .map((message) => String(message.turnId ?? "").trim())
      .filter(Boolean),
  );
  if (terminalAssistantTurnIds.size === 0) {
    return messages;
  }
  return messages.filter((message) => {
    if (!isTransientLiveOverlayMessage(message)) {
      return true;
    }
    const turnId = String(message.turnId ?? "").trim();
    return !turnId || !terminalAssistantTurnIds.has(turnId);
  });
}

/**
 * A newest-tail snapshot that no longer carries a live overlay proves the
 * server removed it; earlier-page windows and older windows prove nothing.
 * A strictly newer ledger sequence is authoritative even when the tail shrank,
 * because edit-resubmit truncation shortens the transcript on purpose.
 */
function reconcileTransientLiveOverlays(
  previous: SessionDetail,
  next: SessionDetail,
  messages: ConversationMessage[],
  authoritativeTail = false,
): ConversationMessage[] {
  const nextMessageIds = new Set(
    (next.messages ?? [])
      .map((message) => String(message.id || "").trim())
      .filter(Boolean),
  );
  const coversNewestTail = authoritativeTail
    || (next.messageWindow?.hasLater === false
      && (next.messageWindow?.newestMessageIndex ?? 0) >= (previous.messageWindow?.newestMessageIndex ?? 0));
  return removeSupersededTransientLiveOverlays(messages).filter((message) => {
    if (!isTransientLiveOverlayMessage(message)) {
      return true;
    }
    const id = String(message.id || "").trim();
    return !(coversNewestTail && id && !nextMessageIds.has(id));
  });
}

export function appendOptimisticUserMessage(
  detail: SessionDetail | undefined,
  input: OptimisticUserMessageInput,
): SessionDetail | undefined {
  if (!detail) {
    return detail;
  }

  if (detail.messages.some((message) => isMatchingUserSubmission(message, input))) {
    return detail;
  }

  const createdAt = input.createdAt ?? new Date().toISOString();
  const messageIndex = nextOptimisticMessageIndex(detail);
  const optimisticMessage: ConversationMessage = {
    id: optimisticUserMessageId(input),
    role: "user",
    content: input.content,
    attachments: input.attachments ?? [],
    timestamp: createdAt,
    metadata: {
      [OPTIMISTIC_USER_MESSAGE_METADATA_KEY]: true,
      [CLIENT_SUBMISSION_ID_METADATA_KEY]: input.clientSubmissionId,
      messageIndex,
      pending: true,
      attachmentIds: input.attachmentIds ?? [],
      references: input.references ?? [],
    },
    references: input.references ?? [],
  };

  return {
    ...detail,
    messages: [...detail.messages, optimisticMessage],
    updatedAt: createdAt,
  };
}

export function markOptimisticUserMessageAccepted(
  detail: SessionDetail | undefined,
  input: OptimisticUserMessageInput,
  turnId: string | undefined,
): SessionDetail | undefined {
  const normalizedTurnId = String(turnId ?? "").trim();
  if (!detail || !normalizedTurnId) {
    return detail;
  }
  let changed = false;
  const messages = detail.messages.map((message) => {
    if (!isMatchingOptimisticUserMessage(message, input)) {
      return message;
    }
    changed = true;
    return {
      ...message,
      metadata: {
        ...(message.metadata ?? {}),
        [OPTIMISTIC_USER_MESSAGE_METADATA_KEY]: true,
        pending: false,
        turnId: normalizedTurnId,
      },
    };
  });
  if (!changed) {
    return detail;
  }
  return {
    ...detail,
    messages,
  };
}

export function removeOptimisticUserMessage(
  detail: SessionDetail | undefined,
  input: OptimisticUserMessageInput,
): SessionDetail | undefined {
  if (!detail) {
    return detail;
  }

  const nextMessages = detail.messages.filter((message) => !isMatchingOptimisticUserMessage(message, input));
  if (nextMessages.length === detail.messages.length) {
    return detail;
  }

  return {
    ...detail,
    messages: nextMessages,
    updatedAt: new Date().toISOString(),
  };
}

export type OptimisticEditResubmitInput = {
  messageId: string;
  content: string;
  clientSubmissionId?: string;
  supersededTurnId?: string;
};

/**
 * Branch-mode edit-resubmit: immediately rewrite the target user message and
 * hide the superseded tail. The marker prevents stale detail/SSE/paint merges
 * from resurrecting that tail until the server acknowledges the new branch.
 * Callers should snapshot the previous detail for rollback.
 */
export function applyOptimisticEditResubmit(
  detail: SessionDetail | undefined,
  input: OptimisticEditResubmitInput,
): SessionDetail | undefined {
  if (!detail) {
    return detail;
  }

  const messageId = String(input.messageId || "").trim();
  const content = String(input.content ?? "");
  const clientSubmissionId = String(input.clientSubmissionId ?? "").trim();
  const messages = detail.messages ?? [];
  const targetIndex = messageId
    ? messages.findIndex((message) => String(message.id || "").trim() === messageId)
    : -1;

  if (targetIndex < 0) {
    return markSessionDetailRunning(detail);
  }

  const target = messages[targetIndex];
  if (target.role !== "user") {
    return markSessionDetailRunning(detail);
  }

  const nextTarget: ConversationMessage = {
    ...target,
    content,
    metadata: {
      ...(target.metadata ?? {}),
      pending: true,
      ...(clientSubmissionId
        ? {
            [CLIENT_SUBMISSION_ID_METADATA_KEY]: clientSubmissionId,
            [OPTIMISTIC_USER_MESSAGE_METADATA_KEY]: true,
          }
        : {}),
    },
  };
  if (clientSubmissionId) {
    nextTarget.references = target.references;
  }

  const nextMessages = messages.slice(0, targetIndex + 1);
  nextMessages[targetIndex] = nextTarget;
  const protection = {
    targetMessageId: messageId,
    clientSubmissionId,
    baseLedgerSeq: Number(detail.ledgerSeq ?? 0) || undefined,
    phase: "pending" as const,
    targetMessageIndex: Number.isFinite(editMessageIndex(target)) ? editMessageIndex(target) : undefined,
    supersededTurnIds: [...new Set(messages.slice(targetIndex).map(editMessageTurnId).filter(Boolean))],
    ...(input.supersededTurnId ? { supersededTurnId: input.supersededTurnId } : {}),
  };

  return markSessionDetailRunning({
    ...detail,
    messages: nextMessages,
    editResubmitProtection: protection,
    updatedAt: new Date().toISOString(),
  });
}

export type SessionDetailLoadState = {
  blockingError: boolean;
  transientError: boolean;
  backgroundError: boolean;
};

export type OptimisticRegenerateInput = {
  messageId: string;
};

/**
 * Branch-mode regenerate: mark the session running and keep the timeline.
 * The superseded answer stays visible until the server snapshot swaps the
 * active path; local truncation would drop the branch that the journal keeps.
 * Callers should snapshot the previous detail for rollback.
 */
export function applyOptimisticRegenerate(
  detail: SessionDetail | undefined,
  _input: OptimisticRegenerateInput,
): SessionDetail | undefined {
  return detail ? markSessionDetailRunning(detail) : detail;
}

function messageWindowIndex(message: ConversationMessage): number {
  const match = String(message.id || "").match(/-message-(\d+)$/);
  const index = match ? Number(match[1]) : 0;
  return Number.isFinite(index) && index > 0 ? index : Number.POSITIVE_INFINITY;
}

function messageLedgerSeq(detail: SessionDetail | undefined): number {
  const value = Number(detail?.ledgerSeq ?? 0);
  return Number.isFinite(value) && value > 0 ? value : 0;
}

function isOlderSessionDetail(previous: SessionDetail | undefined, next: SessionDetail): boolean {
  if (!previous || previous.id !== next.id) {
    return false;
  }
  const previousSeq = messageLedgerSeq(previous);
  const nextSeq = messageLedgerSeq(next);
  return previousSeq > 0 && nextSeq > 0 && nextSeq < previousSeq;
}

/**
 * Branch rebase and head switch re-project the transcript from the fork point,
 * which shortens the active tail. When the incoming detail carries a strictly
 * newer ledger sequence and claims the newest tail (`hasLater === false`), the
 * server rebuilt the window: windowed messages it no longer carries were
 * superseded and must not be resurrected from accumulated client state. Equal
 * or unknown sequences keep union semantics so stale or out-of-order responses
 * cannot delete live history.
 */
function authoritativeTruncationTail(previous: SessionDetail, next: SessionDetail): boolean {
  const nextWindow = next.messageWindow;
  if (!nextWindow || nextWindow.hasLater !== false) {
    return false;
  }
  if (next.provisionalTranscript === true) {
    return false;
  }
  if (!(Number(nextWindow.oldestMessageIndex ?? 0) > 0)) {
    return false;
  }
  const previousSeq = messageLedgerSeq(previous);
  const nextSeq = messageLedgerSeq(next);
  return previousSeq > 0 && nextSeq > 0 && nextSeq > previousSeq;
}

function reconcileAuthoritativeTailMessages(
  next: SessionDetail,
  messages: ConversationMessage[],
  authoritativeTail: boolean,
): ConversationMessage[] {
  if (!authoritativeTail) {
    return messages;
  }
  const nextIds = new Set(
    (next.messages ?? [])
      .map((message) => String(message.id || "").trim())
      .filter(Boolean),
  );
  const coveredFrom = Number(next.messageWindow?.oldestMessageIndex ?? 0);
  return messages.filter((message) => {
    const id = String(message.id || "").trim();
    if (!id || nextIds.has(id)) {
      return true;
    }
    const index = messageWindowIndex(message);
    // Messages outside the covered range are older pages the snapshot never
    // claimed; non-windowed entries (optimistic shells) settle elsewhere.
    return !Number.isFinite(index) || index < coveredFrom;
  });
}

/**
 * Whether two poll snapshots describe the same message.
 *
 * Every poll lands as freshly parsed JSON, so an unchanged message still
 * arrives as a brand new object. Comparing content lets the merge keep the
 * object that is already painted, which is the identity the transcript memo
 * compares - without it every row re-renders on every tick.
 *
 * Structural comparison keeps the JSON-object semantics while avoiding the
 * allocation of serializing a 900KB thought body on every readback. Object
 * keys whose values JSON would omit are ignored so an in-memory object with
 * `key: undefined` still matches the parsed object that lacks the key.
 */
function isJsonIgnoredValue(value: unknown): boolean {
  return value === undefined || typeof value === "function" || typeof value === "symbol";
}

function sameMessageValue(left: unknown, right: unknown, depth: number): boolean {
  if (left === right) {
    return true;
  }
  if (left === null || right === null || typeof left !== typeof right) {
    return false;
  }
  if (typeof left !== "object") {
    return typeof left === "number" && Number.isNaN(left) && Number.isNaN(right);
  }
  // Local DTOs are acyclic JSON trees. A cycle is not equal to a poll snapshot
  // (JSON.stringify would have thrown), so fail closed after a bounded walk.
  if (depth > 32) {
    return false;
  }
  if (Array.isArray(left) || Array.isArray(right)) {
    if (!Array.isArray(left) || !Array.isArray(right) || left.length !== right.length) {
      return false;
    }
    for (let index = 0; index < left.length; index += 1) {
      if (!sameMessageValue(left[index], right[index], depth + 1)) {
        return false;
      }
    }
    return true;
  }
  const leftPrototype = Object.getPrototypeOf(left);
  if (leftPrototype !== Object.getPrototypeOf(right)) {
    return false;
  }
  if (leftPrototype !== Object.prototype && leftPrototype !== null) {
    // Message DTOs are plain JSON trees; exotic values (Date, Map, ...) keep
    // their precise comparison instead of being mistaken for empty objects.
    try {
      return JSON.stringify(left) === JSON.stringify(right);
    } catch {
      return false;
    }
  }
  const leftKeys = Object.keys(left as Record<string, unknown>).filter(
    (key) => !isJsonIgnoredValue((left as Record<string, unknown>)[key]),
  );
  const rightKeys = Object.keys(right as Record<string, unknown>).filter(
    (key) => !isJsonIgnoredValue((right as Record<string, unknown>)[key]),
  );
  if (leftKeys.length !== rightKeys.length) {
    return false;
  }
  for (const key of leftKeys) {
    if (!Object.prototype.hasOwnProperty.call(right, key)) {
      return false;
    }
    if (!sameMessageValue(
      (left as Record<string, unknown>)[key],
      (right as Record<string, unknown>)[key],
      depth + 1,
    )) {
      return false;
    }
  }
  return true;
}

function sameMessageContent(left: ConversationMessage, right: ConversationMessage): boolean {
  if (left === right) {
    return true;
  }
  return sameMessageValue(left, right, 0);
}

function tailAppendOnlyMerge(
  previousMessages: ConversationMessage[],
  nextMessages: ConversationMessage[],
): ConversationMessage[] | null {
  // A poll or SSE frame usually only appends to the tail. Walking the shared
  // prefix is O(n) and allocates nothing, while the general path below builds
  // two Maps, a double-length array and a full sort to reach the same result.
  // Any divergence - a rewritten message, a confirmed optimistic id, a shrunken
  // window - returns null and falls back to the general merge.
  if (previousMessages.length === 0 || nextMessages.length <= previousMessages.length) {
    return null;
  }
  for (let index = 0; index < previousMessages.length; index += 1) {
    const previous = previousMessages[index];
    const candidate = nextMessages[index];
    if (previous === candidate) {
      continue;
    }
    if (String(previous.id || "").trim() !== String(candidate.id || "").trim()) {
      return null;
    }
    if (!sameMessageContent(previous, candidate)) {
      return null;
    }
  }
  return [...previousMessages, ...nextMessages.slice(previousMessages.length)];
}

function mergeConversationMessageWindows(
  previousMessages: ConversationMessage[],
  nextMessages: ConversationMessage[],
  sessionId?: string,
): ConversationMessage[] {
  const startedAtMs = transcriptMergeNowMs();
  const appended = tailAppendOnlyMerge(previousMessages, nextMessages);
  if (appended) {
    reportUnsettledOptimisticUserWindow(appended, sessionId);
    reportSlowTranscriptMerge(
      "append",
      previousMessages.length,
      nextMessages.length,
      transcriptMergeNowMs() - startedAtMs,
    );
    return appended;
  }
  const orderById = new Map<string, number>();
  const mergedById = new Map<string, ConversationMessage>();
  const previousById = new Map<string, ConversationMessage>();
  for (const message of previousMessages) {
    const id = String(message.id || "").trim();
    if (id) {
      previousById.set(id, message);
    }
  }
  // Two passes over the inputs instead of one pass over their concatenation:
  // the old form allocated a double-length array on every merge.
  for (const message of previousMessages) {
    const id = String(message.id || "").trim();
    if (!id) {
      continue;
    }
    if (!orderById.has(id)) {
      orderById.set(id, orderById.size);
    }
    mergedById.set(id, message);
  }
  for (const message of nextMessages) {
    const id = String(message.id || "").trim();
    if (!id) {
      continue;
    }
    if (!orderById.has(id)) {
      orderById.set(id, orderById.size);
    }
    const previous = previousById.get(id);
    mergedById.set(id, previous && sameMessageContent(previous, message) ? previous : message);
  }
  const settledMessages = removeSettledOptimisticUserMessages([...mergedById.values()]);
  reportUnsettledOptimisticUserWindow(settledMessages, sessionId);
  const ordered = settledMessages.sort((left, right) => {
    const leftIndex = messageWindowIndex(left);
    const rightIndex = messageWindowIndex(right);
    if (leftIndex !== rightIndex) {
      return leftIndex - rightIndex;
    }
    return (orderById.get(left.id) ?? 0) - (orderById.get(right.id) ?? 0);
  });
  // Element identity alone is not enough: a fresh array reference still
  // invalidates every consumer that memoizes on the transcript array.
  reportSlowTranscriptMerge(
    "merge",
    previousMessages.length,
    nextMessages.length,
    transcriptMergeNowMs() - startedAtMs,
  );
  if (ordered.length === previousMessages.length
    && ordered.every((message, index) => message === previousMessages[index])) {
    return previousMessages;
  }
  return ordered;
}

function mergedMessageWindow(
  previous: SessionMessageWindow,
  next: SessionMessageWindow,
  messages: ConversationMessage[],
  options: { authoritativeTotal?: boolean } = {},
): SessionMessageWindow {
  const finiteIndexes = messages
    .map(messageWindowIndex)
    .filter((index) => Number.isFinite(index));
  // A strictly newer authoritative tail owns the transcript length even when
  // it shrank; otherwise keep the union floor so windowed GETs accumulate.
  const totalMessages = options.authoritativeTotal
    ? Math.max(next.totalMessages || 0, finiteIndexes.length ? Math.max(...finiteIndexes) : 0)
    : Math.max(previous.totalMessages || 0, next.totalMessages || 0);
  const oldestCandidates = [
    ...finiteIndexes,
    ...(options.authoritativeTotal
      ? [next.oldestMessageIndex || 0]
      : [previous.oldestMessageIndex || 0, next.oldestMessageIndex || 0]),
  ].filter((index) => index > 0);
  const newestCandidates = [
    ...finiteIndexes,
    ...(options.authoritativeTotal
      ? [next.newestMessageIndex || 0]
      : [previous.newestMessageIndex || 0, next.newestMessageIndex || 0]),
  ].filter((index) => index > 0);
  const oldestMessageIndex = finiteIndexes.length
    ? Math.min(...oldestCandidates)
    : Math.min(previous.oldestMessageIndex || 0, next.oldestMessageIndex || 0);
  const newestMessageIndex = finiteIndexes.length
    ? Math.max(...newestCandidates)
    : Math.max(previous.newestMessageIndex || 0, next.newestMessageIndex || 0);
  const hasEarlier = oldestMessageIndex > 1 && (previous.hasEarlier || next.hasEarlier || oldestMessageIndex > 1);
  const hasLater = totalMessages > 0 && newestMessageIndex < totalMessages;
  return {
    ...next,
    totalMessages,
    returnedMessages: messages.length,
    oldestMessageIndex,
    newestMessageIndex,
    hasEarlier,
    hasLater,
    nextBeforeMessageIndex: hasEarlier ? oldestMessageIndex : null,
  };
}

function withPreservedSecondaryLists(
  previous: SessionDetail | undefined,
  next: SessionDetail,
): SessionDetail {
  if (next.secondaryHydrated !== false || !previous || previous.id !== next.id) {
    return next;
  }
  return {
    ...next,
    nextStateSignals: previous.nextStateSignals ?? next.nextStateSignals,
    groupContextEvents: previous.groupContextEvents ?? next.groupContextEvents,
    agentInboxMessages: previous.agentInboxMessages ?? next.agentInboxMessages,
    pendingToolGovernanceRequests:
      previous.pendingToolGovernanceRequests ?? next.pendingToolGovernanceRequests,
    // Keep prior "full" secondaryHydrated so UI knows we still have side data.
    secondaryHydrated: previous.secondaryHydrated === true ? true : next.secondaryHydrated,
  };
}

/**
 * Fold a trailing full hydration onto an already painted detail. The switch
 * path fetches light (includeSecondary=false) so inbox / governance / group /
 * next-state reads never gate first paint; this writes only those side lists
 * back and leaves the transcript and window untouched.
 */
export function mergeSessionDetailSecondaryLists(
  previous: SessionDetail | undefined,
  hydrated: SessionSecondaryLists,
): SessionDetail | undefined {
  if (!previous || previous.id !== hydrated.id) return previous;
  return {
    ...previous,
    nextStateSignals: hydrated.nextStateSignals ?? previous.nextStateSignals,
    groupContextEvents: hydrated.groupContextEvents ?? previous.groupContextEvents,
    agentInboxMessages: hydrated.agentInboxMessages ?? previous.agentInboxMessages,
    pendingToolGovernanceRequests:
      hydrated.pendingToolGovernanceRequests ?? previous.pendingToolGovernanceRequests,
    secondaryHydrated: hydrated.secondaryHydrated === true ? true : previous.secondaryHydrated,
  };
}

export function mergeSessionDetailMessageWindow(
  previous: SessionDetail | undefined,
  next: SessionDetail,
): SessionDetail {
  return mergeSessionDetailMessageWindowWithOutcome(previous, next).detail;
}

export type SessionDetailMergeOutcome = {
  detail: SessionDetail;
  /** Whether this snapshot was allowed to replace authoritative control fields. */
  authorityAccepted: boolean;
  /** True when a stale, same-branch history page added earlier canonical messages. */
  historyMerged: boolean;
};

/**
 * Merge a session detail while keeping the ledger watermark authoritative.
 * A lower-watermark snapshot may contribute only a provably earlier page from
 * the active branch; its control fields can never replace the current detail.
 */
export function mergeSessionDetailMessageWindowWithOutcome(
  previous: SessionDetail | undefined,
  next: SessionDetail,
): SessionDetailMergeOutcome {
  const stale = isOlderSessionDetail(previous, next);
  let historyMerged = false;
  const editOutcome = mergeEditResubmitDetailWithOutcome(previous, next, (before, incoming) => {
    if (stale) {
      const history = mergeOlderSessionHistoryPage(before, incoming);
      historyMerged ||= history.historyMerged;
      return history.detail;
    }
    return preserveSessionDetailStopIntent(before, mergeSessionDetailMessageWindowInner(before, incoming), incoming);
  });
  const detail = editOutcome.detail;
  if (!historyMerged && previous && detail !== previous) {
    const knownIds = new Set(previous.messages.map((message) => String(message.id || "").trim()));
    const previousOldest = Number(previous.messageWindow?.oldestMessageIndex ?? 0);
    historyMerged = previousOldest > 0 && detail.messages.some((message) => (
      !knownIds.has(String(message.id || "").trim()) && messageWindowIndex(message) < previousOldest
    ));
  }
  return {
    detail: stale ? preserveSessionDetailStopIntent(previous, detail) : detail,
    authorityAccepted: !stale && editOutcome.authorityAccepted,
    historyMerged,
  };
}

function mergeOlderSessionHistoryPage(
  previous: SessionDetail | undefined,
  next: SessionDetail,
): { detail: SessionDetail; historyMerged: boolean } {
  const previousWindow = previous?.messageWindow;
  const nextWindow = next.messageWindow;
  if (
    !previous
    || previous.id !== next.id
    || !Array.isArray(previous.messages)
    || !Array.isArray(next.messages)
    || !previousWindow
    || !nextWindow
    || nextWindow.hasLater !== true
  ) {
    return { detail: previous ?? next, historyMerged: false };
  }

  const previousBranchId = String(previous.activeBranchId ?? "").trim();
  const nextBranchId = String(next.activeBranchId ?? "").trim();
  if ((previousBranchId || nextBranchId) && previousBranchId !== nextBranchId) {
    return { detail: previous, historyMerged: false };
  }

  const previousOldest = Number(previousWindow.oldestMessageIndex ?? 0);
  const nextOldest = Number(nextWindow.oldestMessageIndex ?? 0);
  const nextNewest = Number(nextWindow.newestMessageIndex ?? 0);
  if (
    !Number.isFinite(previousOldest)
    || previousOldest <= 1
    || !Number.isFinite(nextOldest)
    || nextOldest <= 0
    || !Number.isFinite(nextNewest)
    || nextNewest < nextOldest
    || nextOldest >= previousOldest
  ) {
    return { detail: previous, historyMerged: false };
  }

  const existingIds = new Set(previous.messages.map((message) => String(message.id || "").trim()));
  const earlierMessages = next.messages.filter((message) => {
    const id = String(message.id || "").trim();
    const index = messageWindowIndex(message);
    const messageBranchId = String(message.branch?.branchId ?? "").trim();
    return Boolean(id)
      && !existingIds.has(id)
      && Number.isFinite(index)
      && index >= nextOldest
      && index <= nextNewest
      && index < previousOldest
      && !(previousBranchId && message.branch?.active === true && messageBranchId && messageBranchId !== previousBranchId);
  });
  if (earlierMessages.length === 0) {
    return { detail: previous, historyMerged: false };
  }

const messages = mergeConversationMessageWindows(previous.messages, earlierMessages, previous.id);
  return {    detail: {
      ...previous,
      messages,
      messageWindow: mergedMessageWindow(previousWindow, nextWindow, messages),
    },
    historyMerged: messages.length > previous.messages.length,
  };
}

/**
 * Fold a select handoff (``selectedLightweight``) into the cache.
 *
 * The handoff carries summary/control fields with an empty ``messages`` list by
 * design, so it must never replace a cached transcript: keep the known messages
 * and message window, and let the windowed GET/SSE hydrate them. Without cached
 * messages the handoff paints as a pending transcript shell instead of the
 * empty-session copy.
 */
export function mergeSessionDetailHandoff(
  previous: SessionDetail | undefined,
  handoff: SessionDetail,
): SessionDetail {
  return mergeSessionDetailHandoffWithOutcome(previous, handoff).detail;
}

export function mergeSessionDetailHandoffWithOutcome(
  previous: SessionDetail | undefined,
  handoff: SessionDetail,
): SessionDetailMergeOutcome {
  if (isOlderSessionDetail(previous, handoff)) {
    return { detail: previous!, authorityAccepted: false, historyMerged: false };
  }
  if (!previous || previous.id !== handoff.id) {
    return { detail: { ...handoff, provisionalTranscript: true }, authorityAccepted: true, historyMerged: false };
  }
  const {
    messages: _handoffMessages,
    messageWindow: _handoffMessageWindow,
    provisionalTranscript: _handoffProvisional,
    ...handoffFields
  } = handoff;
  const editOutcome = mergeEditResubmitDetailWithOutcome(previous, handoff, (before) =>
    preserveSessionDetailStopIntent(before, {
      ...before!,
      ...handoffFields,
    }, handoff),
  );
  return {
    detail: editOutcome.detail,
    authorityAccepted: editOutcome.authorityAccepted,
    historyMerged: false,
  };
}

type LocalSessionStop = {
  requestedAt: string;
  turnId: string;
  previousPhase: string;
  cancelled?: true;
};
type SessionDetailWithLocalStop = SessionDetail & { localStopIntent?: LocalSessionStop };

export function sessionDetailStopSnapshotFields(detail: SessionDetailWithLocalStop) {
  const intent = detail.localStopIntent;
  return [Boolean(detail.stopRequested), detail.stopRequestedAt ?? "", detail.stopReason ?? "",
    intent?.requestedAt ?? "", intent?.turnId ?? "", intent?.previousPhase ?? "", Boolean(intent?.cancelled)];
}

function sameLocalStop(left: LocalSessionStop | undefined, right: LocalSessionStop | undefined): boolean {
  return Boolean(left && right && left.requestedAt === right.requestedAt && left.turnId === right.turnId);
}

/**
 * A requested stop is a client-owned intent until the worker publishes a
 * terminal snapshot. Running snapshots emitted before the worker observes the
 * request must not flip the UI back out of "stopping".
 */
function preserveSessionDetailStopIntent(
  previous: SessionDetailWithLocalStop | undefined,
  next: SessionDetailWithLocalStop,
  incoming: SessionDetailWithLocalStop = next,
): SessionDetailWithLocalStop {
  if (!previous || previous.id !== next.id) {
    return next;
  }
  const previousIntent = previous.localStopIntent;
  const nextIntent = incoming.localStopIntent;
  // Only our rollback carries this marker. An unmarked running snapshot may
  // have been emitted before the stop request reached the worker.
  if (nextIntent?.cancelled && sameLocalStop(previousIntent, nextIntent)) return next;
  if (!previous.stopRequested) return next;
  const previousTurnId = String(previous.activeTurnId ?? "").trim();
  const nextTurnId = String(next.activeTurnId ?? "").trim();
  const nextOwnsNewStopIntent = Boolean(
    incoming.stopRequested && ((incoming.stopRequestedAt && incoming.stopRequestedAt !== previous.stopRequestedAt)
      || (previousIntent && !nextIntent && (!previousTurnId || !nextTurnId || previousTurnId === nextTurnId))),
  );
  if (nextOwnsNewStopIntent) {
    return { ...next, localStopIntent: nextIntent };
  }
  if (previousTurnId && nextTurnId && previousTurnId !== nextTurnId) {
    return {
      ...next,
      stopRequested: false,
      stopRequestedAt: "",
      stopReason: "",
      localStopIntent: undefined,
    };
  }
  if (!sessionActivityPolicy(next).executionOwned) {
    return previousIntent ? { ...next, localStopIntent: undefined } : next;
  }
  const intent = nextIntent ?? previousIntent;
  const previousPhase = incoming.currentPhase;
  return {
    ...next,
    currentPhase: "stopping",
    stopRequested: true,
    stopRequestedAt: previous.stopRequestedAt || next.stopRequestedAt,
    localStopIntent: intent && {
      ...intent,
      turnId: intent.turnId || nextTurnId,
      previousPhase: previousPhase && previousPhase !== "stopping" ? previousPhase : intent.previousPhase,
    },
  };
}

function mergeSessionDetailMessageWindowInner(
  previous: SessionDetail | undefined,
  next: SessionDetail,
): SessionDetail {
  if (!Array.isArray(next.messages)) {
    if (!previous || previous.id !== next.id) {
      return next;
    }
    // Control acks (stop / guidance interrupt) patch phase fields without
    // carrying a transcript; never let them replace the known message list.
    return {
      ...previous,
      ...next,
      messages: previous.messages,
      messageWindow: next.messageWindow ?? previous.messageWindow,
      provisionalTranscript: previous.provisionalTranscript,
    };
  }
  // Light poll responses omit expensive secondary lists; keep prior values so
  // inbox / governance UI does not flash empty while SSE owns the transcript.
  const merged = withPreservedSecondaryLists(previous, next);
  // Real select/GET/SSE payloads never set provisionalTranscript; clear sticky shell flag.
  const provisionalTranscript = next.provisionalTranscript === true ? true : undefined;
  if (!previous || previous.id !== merged.id || !previous.messageWindow || !merged.messageWindow) {
    return provisionalTranscript
      ? { ...merged, provisionalTranscript: true }
      : { ...merged, provisionalTranscript: undefined };
  }
  const authoritativeTail = authoritativeTruncationTail(previous, merged);
  const messages = reconcileTransientLiveOverlays(
    previous,
    merged,
    reconcileAuthoritativeTailMessages(
      merged,
mergeConversationMessageWindows(previous.messages ?? [], merged.messages ?? [], previous.id),
      authoritativeTail,    ),
    authoritativeTail,
  );
  const base = merged.messageWindow.hasLater ? previous : merged;
  // The reconcilers above rebuild the array through filter(), so element
  // identity alone does not survive. Hand back the painted array when nothing
  // in it actually moved: the transcript memo compares this reference, and a
  // fresh array re-renders every row on a poll that changed nothing.
  const previousMessages = previous.messages ?? [];
  const messagesUnchanged = messages.length === previousMessages.length
    && messages.every((message, index) => message === previousMessages[index]);
  return {
    ...base,
    ...merged,
    messages: messagesUnchanged ? previousMessages : messages,
    provisionalTranscript,
    messageWindow: mergedMessageWindow(previous.messageWindow, merged.messageWindow, messages, {
      authoritativeTotal: authoritativeTail,
    }),
  };
}

export function sessionSummaryFromDetail(detail: SessionDetail): SessionSummary {
  const summary: SessionSummary = {
    id: detail.id,
    title: detail.title,
    workspacePath: detail.workspacePath,
    status: detail.status,
    taskSummary: detail.taskSummary,
    lastActive: detail.lastActive,
    updatedAt: detail.updatedAt,
    currentPhase: detail.currentPhase,
    sessionKind: detail.sessionKind,
    parentSessionId: detail.parentSessionId,
    rootSessionId: detail.rootSessionId,
    childSessionIds: detail.childSessionIds,
    activeChildSessionId: detail.activeChildSessionId,
    childStatus: detail.childStatus,
    taskTitle: detail.taskTitle,
    resultCard: detail.resultCard,
  };
  if (detail.agentId !== undefined) {
    summary.agentId = detail.agentId;
  }
  if (detail.agentCode !== undefined) {
    summary.agentCode = detail.agentCode;
  }
  if (detail.agentDisplayName !== undefined) {
    summary.agentDisplayName = detail.agentDisplayName;
  }
  if (detail.agentAvatarImagePath !== undefined) {
    summary.agentAvatarImagePath = detail.agentAvatarImagePath;
  }
  if (detail.agentAvatarImageUrl !== undefined) {
    summary.agentAvatarImageUrl = detail.agentAvatarImageUrl;
  }
  if (detail.agentPrimaryMode !== undefined) {
    summary.agentPrimaryMode = detail.agentPrimaryMode;
  }
  if (detail.agentRoleKey !== undefined) {
    summary.agentRoleKey = detail.agentRoleKey;
  }
  if (detail.agentPromptTemplateId !== undefined) {
    summary.agentPromptTemplateId = detail.agentPromptTemplateId;
  }
  if (detail.agentPromptSnapshot !== undefined) {
    summary.agentPromptSnapshot = detail.agentPromptSnapshot;
  }
  if (detail.dialogueModelId !== undefined) {
    summary.dialogueModelId = detail.dialogueModelId;
  }
  if (detail.agentInboxPendingCount !== undefined) {
    summary.agentInboxPendingCount = detail.agentInboxPendingCount;
  }
  if (detail.agentWorkspacePath !== undefined) {
    summary.agentWorkspacePath = detail.agentWorkspacePath;
  }
  if (detail.agentMissingId !== undefined) {
    summary.agentMissingId = detail.agentMissingId;
  }
  if (detail.agentPrimaryDirectSessionId !== undefined) {
    summary.agentPrimaryDirectSessionId = detail.agentPrimaryDirectSessionId;
  }
  if (detail.agentDirectSessionMismatch !== undefined) {
    summary.agentDirectSessionMismatch = detail.agentDirectSessionMismatch;
  }
  if (detail.agentMissing !== undefined) {
    summary.agentMissing = detail.agentMissing;
  }
  if (detail.agentStatusCode !== undefined) {
    summary.agentStatusCode = detail.agentStatusCode;
  }
  if (detail.agentStatusMessage !== undefined) {
    summary.agentStatusMessage = detail.agentStatusMessage;
  }
  if (detail.sourceRef !== undefined) {
    summary.sourceRef = detail.sourceRef;
  }
  if (detail.projectionEdit !== undefined) {
    summary.projectionEdit = detail.projectionEdit;
  }
  if (detail.agentSourceRef !== undefined) {
    summary.agentSourceRef = detail.agentSourceRef;
  }
  if (detail.conversationIndexVisibility !== undefined) {
    summary.conversationIndexVisibility = detail.conversationIndexVisibility;
  }
  if (detail.conversationIndexKind !== undefined) {
    summary.conversationIndexKind = detail.conversationIndexKind;
  }
  if (detail.conversationIndexErrors !== undefined) {
    summary.conversationIndexErrors = detail.conversationIndexErrors;
  }
  if (detail.archiveState !== undefined) {
    summary.archiveState = detail.archiveState;
  }
  if (detail.readOnly !== undefined) {
    summary.readOnly = detail.readOnly;
  }
  if (detail.externalTaskSession !== undefined) {
    summary.externalTaskSession = detail.externalTaskSession;
  }
  if (detail.hiddenFromIndex !== undefined) {
    summary.hiddenFromIndex = detail.hiddenFromIndex;
  }
  // Pin stamp convergence: detail snapshots (GET/SSE/select handoff) carry the
  // authoritative pinned_at_ms; without it a summary folded from a stream detail
  // permanently shows a stale pin state, and `null` (explicitly unpinned) must
  // still overwrite a previously pinned row.
  if (detail.pinnedAtMs !== undefined) {
    summary.pinnedAtMs = detail.pinnedAtMs;
  }
  return summary;
}

export function mergeSessionDetailIntoSummaries(
  sessions: SessionSummary[] | undefined,
  detail: SessionDetail,
): SessionSummary[] {
  const nextSummary = sessionSummaryFromDetail(detail);
  const currentSessions = sessions ?? [];
  const index = currentSessions.findIndex((session) => session.id === detail.id);
  if (index < 0) {
    return [nextSummary, ...currentSessions];
  }

  return currentSessions.map((session, sessionIndex) =>
    sessionIndex === index
      ? {
          ...session,
          ...nextSummary,
        }
      : session,
  );
}

export function removeDeletedSessionFromSummaries(
  sessions: SessionSummary[] | undefined,
  deletedSessionId: string,
  nextDetail: SessionDetail,
): SessionSummary[] {
  const currentSessions = sessions ?? [];
  return mergeSessionDetailIntoSummaries(
    currentSessions.filter((session) => session.id !== deletedSessionId),
    nextDetail,
  );
}

/**
 * Delete-fallback policy for the active session tab.
 *
 * Deleting a background tab keeps the current focus. When the deleted tab was
 * focused, the next active session must come from the same Agent; otherwise the
 * caller opens the bare Agent surface. A delete must never steal a session from
 * another Agent just because it sits first in the recency-ordered list.
 */
export function pickOptimisticNextActiveSessionId(
  remainingSessions: SessionSummary[] | undefined,
  deletedSessionId: string,
  previousActiveSessionId: string,
  deletedAgentId: string = "",
): string {
  const deletedId = String(deletedSessionId || "").trim();
  const previousActiveId = String(previousActiveSessionId || "").trim();
  if (previousActiveId && previousActiveId !== deletedId) {
    return previousActiveId;
  }
  const remaining = (Array.isArray(remainingSessions) ? remainingSessions : [])
    .filter((session) => session.id !== deletedId);
  const preferredAgentId = String(deletedAgentId || "").trim();
  if (preferredAgentId) {
    const sameAgent = remaining.find(
      (session) => String(session.agentId || "").trim() === preferredAgentId,
    );
    return String(sameAgent?.id || "").trim();
  }
  // No Agent context (e.g. the row was already missing from caches): fall back
  // to the first remaining tab, which is usually recency-ordered by backend.
  return String(remaining[0]?.id || "").trim();
}

export function renameSessionInSummaries(
  sessions: SessionSummary[] | undefined,
  sessionId: string,
  title: string,
  updatedAt: string,
): SessionSummary[] | undefined {
  if (!sessions || !sessionId) {
    return sessions;
  }

  return sessions.map((session) => {
    if (session.id !== sessionId) {
      return session;
    }
    if (isRootAgentSession(session)) {
      return {
        ...session,
        title,
        agentDisplayName: title,
        updatedAt,
      };
    }
    if (session.sessionKind === "child") {
      return {
        ...session,
        title,
        taskTitle: title,
        updatedAt,
      };
    }
    return {
      ...session,
      title,
      updatedAt,
    };
  });
}

export function renameSessionDetail(
  detail: SessionDetail | undefined,
  sessionId: string,
  title: string,
  updatedAt: string,
): SessionDetail | undefined {
  if (!detail || detail.id !== sessionId) {
    return detail;
  }

  if (isRootAgentSession(detail)) {
    return {
      ...detail,
      title,
      agentDisplayName: title,
      updatedAt,
    };
  }
  if (detail.sessionKind === "child") {
    return {
      ...detail,
      title,
      taskTitle: title,
      updatedAt,
    };
  }
  return {
    ...detail,
    title,
    updatedAt,
  };
}

function isRootAgentSession(session: Pick<SessionSummary, "agentId" | "sessionKind">): boolean {
  return Boolean(String(session.agentId ?? "").trim()) && String(session.sessionKind ?? "main").trim() !== "child";
}

export function markSessionSummaryRunning(
  sessions: SessionSummary[] | undefined,
  sessionId: string,
): SessionSummary[] | undefined {
  if (!sessions || !sessionId) {
    return sessions;
  }

  return sessions.map((session) =>
    session.id === sessionId
      ? {
          ...session,
          status: "running",
          currentPhase: "running",
          updatedAt: new Date().toISOString(),
        }
      : session,
  );
}

export function markSessionDetailRunning(detail: SessionDetail | undefined): SessionDetail | undefined {
  if (!detail) {
    return detail;
  }

  return {
    ...detail,
    status: "running",
    currentPhase: "running",
    lastTurnError: null,
    updatedAt: new Date().toISOString(),
  };
}

let lastLocalStopRequestTime = 0;

export function createLocalStopRequestTime(): string {
  lastLocalStopRequestTime = Math.max(Date.now(), lastLocalStopRequestTime + 1);
  return new Date(lastLocalStopRequestTime).toISOString();
}

export function markSessionDetailStopping(
  detail: SessionDetailWithLocalStop | undefined,
  options: { requestedAt: string; previousPhase?: string },
): SessionDetail | undefined {
  if (!detail) {
    return detail;
  }
  const turnId = String(detail.activeTurnId ?? "").trim();
  const intent = detail.localStopIntent;
  if (detail.stopRequested) {
    if (!turnId || !intent || intent.requestedAt !== options.requestedAt || intent.turnId) return detail;
    const bound: SessionDetailWithLocalStop = {
      ...detail,
      localStopIntent: { ...intent, turnId, previousPhase: options.previousPhase || intent.previousPhase },
    };
    return bound;
  }

  const stopping: SessionDetailWithLocalStop = {
    ...detail,
    currentPhase: "stopping",
    stopRequested: true,
    stopRequestedAt: options.requestedAt,
    updatedAt: new Date().toISOString(),
    localStopIntent: {
      requestedAt: options.requestedAt,
      turnId,
      previousPhase: detail.currentPhase,
    },
  };
  return stopping;
}

export function clearSessionDetailStopping(
  detail: SessionDetailWithLocalStop,
  options: { requestedAt: string; previous?: SessionDetail },
): SessionDetail {
  const intent = detail.localStopIntent;
  const turnId = String(detail.activeTurnId ?? "").trim();
  if (!detail.stopRequested || !intent || intent.cancelled || intent.requestedAt !== options.requestedAt
    || (intent.turnId && turnId !== intent.turnId)) {
    return detail;
  }
  const rolledBack: SessionDetailWithLocalStop = {
    ...detail,
    currentPhase: intent.previousPhase || options.previous?.currentPhase || "running",
    stopRequested: false,
    stopRequestedAt: "",
    localStopIntent: { ...intent, cancelled: true },
  };
  return rolledBack;
}

export function deriveSessionDetailQueryErrorState(
  detail: SessionDetail | undefined,
  isError: boolean,
  options: {
    dataUpdatedAt?: number;
    errorUpdatedAt?: number;
    streamConnected?: boolean;
    /** Optimistic create shells are local. A detail 404 must not replace them. */
    localOnlySession?: boolean;
  } = {},
): SessionDetailLoadState {
  // A definitive not-found response marks the existing deletion tombstone.
  // Cached/placeholder detail must not turn that failure into a writable shell.
  if (detail && isSessionDeleteTombstoned(detail.id)) {
    // A deliberate delete is a handoff, not a failure: the route is already
    // moving to the next session, so never paint the blocking unavailable UI
    // for it. Externally confirmed absence still deserves that surface.
    if (sessionDeleteTombstoneOrigin(detail.id) === "user") {
      return { blockingError: false, transientError: false, backgroundError: false };
    }
    return { blockingError: true, transientError: false, backgroundError: false };
  }
  if (options.localOnlySession) {
    return { blockingError: false, transientError: false, backgroundError: false };
  }
  const hasDetail = Boolean(detail);
  const dataUpdatedAt = Number(options.dataUpdatedAt ?? 0);
  const errorUpdatedAt = Number(options.errorUpdatedAt ?? 0);
  const streamConnected = Boolean(options.streamConnected);
  const dataIsNewerThanError =
    hasDetail
    && dataUpdatedAt > 0
    && errorUpdatedAt > 0
    && dataUpdatedAt >= errorUpdatedAt;
  const activeQueryError = isError && !dataIsNewerThanError;

  return {
    blockingError: activeQueryError && !hasDetail,
    transientError: activeQueryError && hasDetail && !streamConnected,
    backgroundError: activeQueryError && hasDetail && streamConnected,
  };
}

export function deriveSessionListQueryErrorState(
  sessions: SessionSummary[] | undefined,
  isError: boolean,
  options: {
    emptyNotFoundAsEmpty?: boolean;
    error?: unknown;
  } = {},
): { blockingError: boolean; transientError: boolean } {
  const hasUsableData = Boolean(sessions?.length);
  const message = options.error instanceof Error ? options.error.message : String(options.error ?? "");
  const treatAsEmpty = Boolean(options.emptyNotFoundAsEmpty && /not found|404|未找到/i.test(message));
  return {
    blockingError: isError && !hasUsableData && !treatAsEmpty,
    transientError: isError && hasUsableData && !treatAsEmpty,
  };
}

export function shouldAcceptSessionStreamEvent(
  payload: SessionStreamEvent | undefined,
  activeSessionId: string | null | undefined,
): payload is SessionStreamEvent {
  if (!payload || payload.sessionId !== activeSessionId) {
    return false;
  }
  if (payload.type === "session_detail") {
    return Boolean(payload.detail && payload.detail.id === activeSessionId);
  }
  return payload.type === "assistant_delta"
    || payload.type === "session_initial"
    || payload.type === "session_journal_event"
    || payload.type === "stream_resume";
}
