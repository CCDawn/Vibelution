import type { QueryClient } from "@tanstack/react-query";

import { fetchSessionDetail, isSessionNotFoundError } from "../../api/chat";
import { evictUnopenableSessionFromCaches } from "../chatSessionIndexQuery";
import { queryKeys } from "../../api/queryKeys";
import type {
  ChatRoomDetail,
  ConversationMessage,
  SessionDetail,
  SessionSummary,
} from "../../api/types";
import {
  assistantFinalAnswerText,
  assistantStatusTurnItems,
  assistantTurnIsStreaming,
  assistantTurnItemsForMessage,
} from "../chatTurnProtocol";
import { isTurnErrorMessage } from "../../components/conversation/conversationMessagePredicates";
import { isTempSessionId } from "../sessionOptimisticIds";
import { sessionDetailStopSnapshotFields } from "../chatSessionState";

/**
 * First-paint window for a session switch. One assistant turn carries its whole
 * turnItems payload (reasoning + tool_call); a 40-message window measured
 * ~1.5 MB / 0.5-0.8 s on a long session, so the first paint stays small (dify
 * pages chat history at 10) and older history arrives through the history page.
 */
export const SESSION_DETAIL_INITIAL_MESSAGE_LIMIT = 10;
export const SESSION_DETAIL_HISTORY_PAGE_SIZE = 40;
/** Idle session detail stays fresh across tab switches; running turns refresh via the live policy. */
export const SESSION_DETAIL_SWITCH_STALE_MS = 30_000;/** Cursor/ChatGPT-style idle warm of a few nearby chats without thrashing the network. */
export const SESSION_DETAIL_NEIGHBOR_PREFETCH_COUNT = 3;
export const SESSION_DETAIL_PREFETCH_STALE_MS = 30_000;

export type SessionDetailWindowOptions = {
  messageLimit?: number;
  beforeMessageIndex?: number;
  transcriptScope?: "all" | "window" | "none";
  /**
   * When false, backend skips expensive side lists (inbox / governance / group /
   * next-state). Use for high-frequency poll while SSE owns live transcript.
   */
  includeSecondary?: boolean;
  signal?: AbortSignal;
};

export function fetchSessionDetailWindow(
  sessionId: string | null | undefined,
  options: SessionDetailWindowOptions = {},
) {
  const normalizedSessionId = String(sessionId || "").trim();
  return fetchSessionDetail(normalizedSessionId, {
    messageLimit: options.messageLimit ?? SESSION_DETAIL_INITIAL_MESSAGE_LIMIT,
    transcriptScope: options.transcriptScope ?? "window",
    beforeMessageIndex: options.beforeMessageIndex,
    includeSecondary: options.includeSecondary,
    signal: options.signal,
  });
}

/** True while the detail payload still carries tool-governance work for the user. */
export function sessionDetailHasPendingToolApproval(
  detail: SessionDetail | null | undefined,
): boolean {
  return (detail?.pendingToolGovernanceRequests ?? []).some((request) => {
    const status = String(request?.status ?? "").trim().toLowerCase();
    return status === "pending_review" || status === "pending";
  });
}

function conversationMessagePollingFingerprint(message: ConversationMessage | undefined): string {
  if (!message) {
    return "";
  }
  const base = [
    message.id ?? "",
    message.role ?? "",
    message.timestamp ?? "",
    message.nodeId ?? "",
  ];
  if (message.role === "user") {
    return [...base, message.content ?? ""].join(":");
  }
  const items = Array.isArray(message.turnItems) ? message.turnItems : [];
  const itemKeys = items.map((item) => {
    let bodyLength = 0;
    if (item.type === "agent_message" || item.type === "reasoning" || item.type === "status" || item.type === "error") {
      bodyLength = item.text?.length ?? 0;
    } else if (item.type === "tool_call") {
      bodyLength = (item.toolName?.length ?? 0) + (item.input?.length ?? 0) + (item.output?.length ?? 0);
    } else if (item.type === "retry") {
      bodyLength = item.reason?.length ?? 0;
    }
    return [
      item.id ?? "",
      item.status ?? "",
      item.revision ?? 0,
      item.updatedAt ?? "",
      item.contentLength ?? 0,
      bodyLength,
    ].join(":");
  }).join(",");
  return [
    ...base,
    message.turnId ?? "",
    message.status ?? "",
    message.usageStats?.recordedAt ?? "",
    message.usageStats?.totalTokens ?? 0,
    items.length,
    itemKeys,
  ].join(":");
}

/**
 * Cheap polling fingerprint for the session detail query. Its custom structural
 * sharing always rebuilds an object, so reference identity alone would never
 * back off; this projection tracks the fields that visibly move on polls
 * without serializing/deep-comparing the whole transcript.
 */
export function sessionDetailPollingFingerprint(detail: SessionDetail | undefined): string {
  if (!detail) {
    return "";
  }
  const messages = Array.isArray(detail.messages) ? detail.messages : [];
  const lastMessage = messages[messages.length - 1];
  const window = detail.messageWindow;
  const pending = Array.isArray(detail.pendingToolGovernanceRequests)
    ? detail.pendingToolGovernanceRequests
    : [];
  const queued = Array.isArray(detail.queuedTurns) ? detail.queuedTurns : [];
  const pendingQuestion = detail.pendingQuestion;
  const activeTask = detail.activeTask;
  const resultCard = detail.resultCard;
  return [
    detail.id ?? "",
    detail.title ?? "",
    detail.status ?? "",
    detail.currentPhase ?? "",
    detail.childStatus ?? "",
    detail.sessionKind ?? "",
    detail.activeTurnId ?? "",
    detail.lastTurnTerminalTurnId ?? "",
    detail.terminalReason ?? "",
    detail.ledgerSeq ?? 0,
    detail.updatedAt ?? "",
    detail.lastActive ?? "",
    detail.stopRequested ? "stop" : "",
    detail.stopRequestedAt ?? "",
    detail.taskSummary ?? "",
    detail.selectedLightweight ? "light" : "",
    detail.secondaryHydrated === false ? "unhydrated" : "",
    messages.length,
    conversationMessagePollingFingerprint(lastMessage),
    window?.mode ?? "",
    window?.totalMessages ?? 0,
    window?.returnedMessages ?? 0,
    window?.oldestMessageIndex ?? 0,
    window?.newestMessageIndex ?? 0,
    window?.hasEarlier ? "earlier" : "",
    window?.hasLater ? "later" : "",
    pendingQuestion?.id ?? "",
    pendingQuestion?.turnId ?? "",
    pending.map((request) => `${request.requestId ?? ""}:${request.status ?? ""}`).join(","),
    queued.map((turn) => `${turn.id ?? ""}:${turn.status ?? ""}`).join(","),
    activeTask?.taskId ?? "",
    activeTask?.status ?? "",
    activeTask?.updatedAt ?? "",
    resultCard?.status ?? "",
    resultCard?.updatedAt ?? "",
    detail.agentInboxPendingCount ?? 0,
    detail.agentInboxMessages?.length ?? 0,
    detail.runtimeNotices?.length ?? 0,
    detail.nextStateSignals?.length ?? 0,
    detail.groupContextEvents?.length ?? 0,
    detail.contextUsage?.used ?? 0,
    detail.cacheUsage?.updatedAt ?? "",
    detail.llmUsage?.source ?? "",
    detail.llmUsage?.recordedAt ?? "",
    detail.llmUsage?.totalTokens ?? 0,
  ].join("|");
}

/**
 * Warm a session detail window into React Query so switching chats reuses cache
 * (Cursor hover/open prefetch pattern). Deduped by query key with the live query.
 */
export function prefetchSessionDetailWindow(
  queryClient: QueryClient,
  sessionId: string | null | undefined,
  options: Pick<SessionDetailWindowOptions, "messageLimit"> = {},
): Promise<SessionDetail | undefined> {
  const normalizedSessionId = String(sessionId || "").trim();
  // A temp id is a local create shell. Prefetching it 404s and the not-found
  // path tombstones the row, which removes the tab and blocks the composer.
  if (!normalizedSessionId || isTempSessionId(normalizedSessionId)) {
    return Promise.resolve(undefined);
  }
  return queryClient.prefetchQuery({
    queryKey: queryKeys.session(normalizedSessionId),
    queryFn: ({ signal }) => fetchSessionDetailWindow(normalizedSessionId, {
      signal,
      messageLimit: options.messageLimit,
    }),
    staleTime: SESSION_DETAIL_PREFETCH_STALE_MS,
  }).then(() => {
    const state = queryClient.getQueryState<SessionDetail>(queryKeys.session(normalizedSessionId));
    if (state?.status === "error" && isSessionNotFoundError(state.error)) {
      evictUnopenableSessionFromCaches(queryClient, normalizedSessionId);
      return undefined;
    }
    return queryClient.getQueryData<SessionDetail>(queryKeys.session(normalizedSessionId));
  }).catch((error: unknown) => {
    if (isSessionNotFoundError(error)) {
      evictUnopenableSessionFromCaches(queryClient, normalizedSessionId);
    }
    return undefined;
  });
}

/** Release only a neighbor warmup with no current consumer or selected target. */
export function cancelUnobservedSessionPrefetches(
  queryClient: QueryClient,
  sessionIds: Iterable<string>,
  activeSessionId = "",
): Promise<void> {
  const pendingIds = new Set(sessionIds);
  return queryClient.cancelQueries({
    predicate: (query) => query.queryKey.length === 2
      && query.queryKey[0] === "sessions"
      && pendingIds.has(String(query.queryKey[1]))
      && query.queryKey[1] !== activeSessionId
      && query.getObserversCount() === 0,
  });
}

/** Prefer recently updated sessions other than the active one (list order as-is). */
export function resolveNeighborSessionIdsForPrefetch(input: {
  sessions: Array<Pick<SessionSummary, "id">> | null | undefined;
  activeSessionId?: string | null;
  limit?: number;
}): string[] {
  const activeSessionId = String(input.activeSessionId || "").trim();
  const limit = Math.max(0, input.limit ?? SESSION_DETAIL_NEIGHBOR_PREFETCH_COUNT);
  if (!input.sessions?.length || limit === 0) {
    return [];
  }
  const ids: string[] = [];
  for (const session of input.sessions) {
    const id = String(session.id || "").trim();
    if (!id || id === activeSessionId || isTempSessionId(id) || ids.includes(id)) {
      continue;
    }
    ids.push(id);
    if (ids.length >= limit) {
      break;
    }
  }
  return ids;
}


export { isSessionNotFoundError } from "../../api/chat";

/**
 * Minimal SessionDetail shell from list summary so session switches can paint
 * title/status immediately while the full detail window loads.
 */
export function buildSessionDetailShellFromSummary(
  summary: SessionSummary | null | undefined,
): SessionDetail | undefined {
  if (!summary?.id) {
    return undefined;
  }
  return {
    ...summary,
    defaultFileContext: "",
    previewTabs: [],
    activePreviewPath: "",
    changedFiles: [],
    readFiles: [],
    messages: [],
    // Empty messages here mean "still loading", not "truly empty session".
    provisionalTranscript: true,
    stopRequested: false,
    stopRequestedAt: "",
    stopReason: "",
    messageWindow: {
      mode: "window",
      totalMessages: 0,
      returnedMessages: 0,
      oldestMessageIndex: 0,
      newestMessageIndex: 0,
      hasEarlier: false,
      hasLater: false,
      transcriptScope: "window",
    },
  };
}

/** True when UI is painting a list-summary shell before the message window hydrates. */
export function isProvisionalSessionTranscript(detail: SessionDetail | null | undefined): boolean {
  return Boolean(detail?.provisionalTranscript);
}

/**
 * Prefer cached full detail for the active session; otherwise summary shell.
 * Never return another session's detail as placeholder (avoids flash of wrong chat).
 */
export function resolveSessionDetailPlaceholder(options: {
  activeSessionId: string | null | undefined;
  cachedDetail: SessionDetail | undefined;
  summary: SessionSummary | null | undefined;
}): SessionDetail | undefined {
  const activeSessionId = String(options.activeSessionId || "").trim();
  if (!activeSessionId) {
    return undefined;
  }
  if (options.cachedDetail && options.cachedDetail.id === activeSessionId) {
    return options.cachedDetail;
  }
  const summary = options.summary?.id === activeSessionId ? options.summary : undefined;
  return buildSessionDetailShellFromSummary(summary);
}

/**
 * Resolve what the chat center should paint for the active session.
 * Combines live query data, RQ cache (including optimistic temp shells), and list summary.
 * Disabled queries (temp ids) often omit `queryData` even after setQueryData — always
 * re-read the cache so create/switch never falls back to a full loading shell.
 */
export function resolveActiveSessionDetailForUi(options: {
  activeSessionId: string | null | undefined;
  queryData: SessionDetail | undefined;
  cachedDetail: SessionDetail | undefined;
  summary: SessionSummary | null | undefined;
}): SessionDetail | undefined {
  const activeSessionId = String(options.activeSessionId || "").trim();
  if (!activeSessionId) {
    return undefined;
  }
  if (options.queryData?.id === activeSessionId) {
    return options.queryData;
  }
  return resolveSessionDetailPlaceholder({
    activeSessionId,
    cachedDetail: options.cachedDetail,
    summary: options.summary,
  });
}

/**
 * Hard loading shell only when we have nothing usable to paint.
 * - Temp shells stay interactive.
 * - Summary shells (`provisionalTranscript`) are soft-pending: keep the conversation
 *   frame (composer) but the transcript should show a loading state, not "no messages".
 * - Missing detail while a real fetch is in flight is hard loading.
 */
export function isSessionDetailHardLoading(options: {
  activeSessionId: string | null | undefined;
  detail: SessionDetail | undefined;
  isFetching: boolean;
  isTempSession?: boolean;
}): boolean {
  const activeSessionId = String(options.activeSessionId || "").trim();
  if (!activeSessionId || options.isTempSession) {
    return false;
  }
  if (options.detail?.id === activeSessionId) {
    // Provisional shells keep the frame; transcript pending is handled separately.
    return false;
  }
  return Boolean(options.isFetching);
}

/**
 * Transcript should show a loading/skeleton state instead of the empty-session copy.
 */
export function shouldShowSessionTranscriptPending(options: {
  activeSessionId: string | null | undefined;
  detail: SessionDetail | undefined;
  isFetching: boolean;
  isTempSession?: boolean;
}): boolean {
  const activeSessionId = String(options.activeSessionId || "").trim();
  if (!activeSessionId || options.isTempSession) {
    return false;
  }
  if (options.detail?.id === activeSessionId && options.detail.provisionalTranscript) {
    return true;
  }
  if (options.detail?.id === activeSessionId) {
    return false;
  }
  return Boolean(options.isFetching);
}

export function isForeignSessionDetailQueryKey(
  queryKey: readonly unknown[],
  activeSessionId: string,
): boolean {
  if (queryKey[0] !== "sessions" || queryKey.length !== 2) {
    return false;
  }
  const sessionId = String(queryKey[1] ?? "").trim();
  if (!sessionId || sessionId === "none") {
    return false;
  }
  return sessionId !== activeSessionId;
}




export function latestVisibleTurnErrorMessage(messages: ConversationMessage[] | undefined) {
  const latestMessage = messages?.[messages.length - 1];
  if (!latestMessage || !isTurnErrorMessage(latestMessage)) {
    return "";
  }
  const statusItems = assistantStatusTurnItems(latestMessage);
  for (let index = statusItems.length - 1; index >= 0; index -= 1) {
    const item = statusItems[index];
    if (item?.type === "error") {
      return item.text;
    }
  }
  return "";
}


export function latestSessionMessageId(detail: SessionDetail): string {
  const messages = detail.messages ?? [];
  return messages[messages.length - 1]?.id ?? "";
}


export function latestSessionMessageSignal(detail: SessionDetail): string {
  const messages = detail.messages ?? [];
  const message = messages[messages.length - 1];
  if (!message) {
    return "";
  }
  return [
    message.id ?? "",
    assistantTurnIsStreaming(message) ? "streaming" : "settled",
    message.role === "user" ? message.content.length : assistantFinalAnswerText(message).length,
    assistantTurnItemsForMessage(message).filter((item) => item.type === "tool_call").length,
    assistantStatusTurnItems(message).length,
  ].join(":");
}


export function sessionDetailSnapshotKey(detail: SessionDetail): string {
  return [
    detail.id,
    detail.status ?? "",
    detail.currentPhase ?? "",
    detail.updatedAt ?? "",
    detail.messages?.length ?? 0,
    latestSessionMessageId(detail),
    latestSessionMessageSignal(detail),
    normalizedLedgerSeq(detail.ledgerSeq),
    // Worker owner release and terminal identity can change after the journal
    // watermark, without changing transcript text or its timestamp.
    JSON.stringify([
      detail.activeTurnId ?? "",
      detail.lastTurnTerminalTurnId ?? "",
      detail.terminalReason ?? "",
      detail.lastTurnStatus ?? "",
      ...sessionDetailStopSnapshotFields(detail),
    ]),
    // Queue writes may share the same second and do not change the transcript.
    // Their exact control facts must still pass the SSE snapshot fast path.
    JSON.stringify(detail.queuedTurns ?? []),
  ].join("|");
}


export function normalizedLedgerSeq(value: unknown): number {
  const numeric = Number(value ?? 0);
  return Number.isFinite(numeric) && numeric > 0 ? numeric : 0;
}


export function isStaleLedgerUpdate(currentSeq: unknown, incomingSeq: unknown): boolean {
  const current = normalizedLedgerSeq(currentSeq);
  const incoming = normalizedLedgerSeq(incomingSeq);
  return current > 0 && incoming > 0 && incoming < current;
}


export function latestMentalSnapshot(_messages: ConversationMessage[] | undefined) {
  // Mental snapshots were a parallel mutable message field. Canonical turns do
  // not transport it, so callers deliberately receive no synthetic fallback.
  return undefined;
}


export function latestChatRoomRound(room: ChatRoomDetail | null | undefined) {
  const rounds = room?.rounds ?? [];
  return rounds.length ? rounds[rounds.length - 1] : null;
}
