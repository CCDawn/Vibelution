/**
 * Codex/ChatGPT-style session switch paint cache.
 *
 * Codex keeps side conversations open when switching threads and paints from
 * local session state first. We mirror the "sticky last-good transcript" half:
 * once a session has a real (non-provisional) detail window, remember it so
 * revisiting the tab never flashes an empty shell while GET/select re-hydrates.
 *
 * Critical: a thin live window (e.g. last 4 of 151 messages while a turn is
 * still "running") must never replace a richer sticky snapshot, or the UI looks
 * like "running with almost no content".
 */

import type { ConversationMessage, SessionDetail } from "../../api/types";
import { forgetSessionTimelineScroll } from "../../components/conversation/conversationSessionScrollMemory";
import { mergeSessionDetailMessageWindow, removeOptimisticUserMessage, type OptimisticUserMessageInput } from "../chatSessionState";
import { mergeEditResubmitDetail } from "./chatEditResubmitState";

/**
 * Sticky paint ceiling. A tab-thrashing user walks a dozen threads back and
 * forth; a ceiling that low evicts a thread they are about to return to, and
 * the revisit then paints an empty shell until the GET re-hydrates.
 */
const MAX_LAST_GOOD_SESSIONS = 24;
/** Recent switches protected from eviction even at the ceiling. */
export const SESSION_PAINT_KEEP_ALIVE_LIMIT = 8;
const lastGoodBySessionId = new Map<string, SessionDetail>();
/** Active-first keep-alive ring for recent session ids (switch resume). */
let keepAliveSessionIds: string[] = [];

function messageCount(detail: SessionDetail | null | undefined) {
  return Array.isArray(detail?.messages) ? detail.messages.length : 0;
}

function messageIndexHint(message: ConversationMessage) {
  const meta = message.metadata?.messageIndex;
  if (typeof meta === "number" && Number.isFinite(meta)) {
    return meta;
  }
  const match = /-message-(\d+)$/.exec(String(message.id || ""));
  if (match) {
    const parsed = Number(match[1]);
    if (Number.isFinite(parsed)) {
      return parsed;
    }
  }
  return Number.POSITIVE_INFINITY;
}

function mergeMessageLists(
  stickyMessages: ConversationMessage[] | undefined,
  liveMessages: ConversationMessage[] | undefined,
): ConversationMessage[] {
  const byId = new Map<string, ConversationMessage>();
  for (const message of [...(stickyMessages ?? []), ...(liveMessages ?? [])]) {
    const id = String(message?.id || "").trim();
    if (!id) {
      continue;
    }
    byId.set(id, message);
  }
  return [...byId.values()].sort((left, right) => {
    const leftIndex = messageIndexHint(left);
    const rightIndex = messageIndexHint(right);
    if (leftIndex !== rightIndex) {
      return leftIndex - rightIndex;
    }
    return String(left.id).localeCompare(String(right.id));
  });
}

function touchOrder(sessionId: string, detail: SessionDetail) {
  if (lastGoodBySessionId.has(sessionId)) {
    lastGoodBySessionId.delete(sessionId);
  }
  lastGoodBySessionId.set(sessionId, detail);
  evictColdSessionPaints();
}

/**
 * Evict the oldest paints, but never the keep-alive ring: those ids are the
 * threads a switch is about to come back to, and dropping one makes the
 * return paint an empty shell before the GET lands.
 */
function evictColdSessionPaints() {
  while (lastGoodBySessionId.size > MAX_LAST_GOOD_SESSIONS) {
    const protectedIds = new Set(keepAliveSessionIds);
    const victim = [...lastGoodBySessionId.keys()].find((id) => !protectedIds.has(id))
      ?? lastGoodBySessionId.keys().next().value;
    if (victim == null) {
      break;
    }
    lastGoodBySessionId.delete(victim);
  }
}

/**
 * Merge sticky + live so windowed GETs accumulate rather than erase history.
 * Live wins on id collisions (newer content); sticky keeps earlier turns.
 */
export function mergeStickySessionDetailPaint(
  sticky: SessionDetail | undefined,
  live: SessionDetail,
): SessionDetail {
  if (!sticky || sticky.id !== live.id) {
    return { ...live, provisionalTranscript: undefined };
  }
  if (sticky === live) {
    return { ...live, provisionalTranscript: undefined };
  }
  // Prefer full window merge when both sides carry messageWindow metadata.
  return mergeEditResubmitDetail(sticky, live, (before, incoming) => ({
    ...(before?.messageWindow && incoming.messageWindow
      ? mergeSessionDetailMessageWindow(before, incoming)
      : { ...before, ...incoming, messages: mergeMessageLists(before?.messages, incoming.messages),
          messageWindow: incoming.messageWindow ?? before?.messageWindow }),
    provisionalTranscript: undefined,
  }));
}

/**
 * Store a paint that is already the merged sticky+live view.
 * rememberSessionDetailPaint would merge it a second time: the merged detail
 * always carries at least the sticky message count, so the extra merge pass is
 * pure work on the streaming hot path.
 */
function rememberMergedSessionDetailPaint(sessionId: string, merged: SessionDetail) {
  if (!sessionId || merged.provisionalTranscript) {
    return;
  }
  touchOrder(sessionId, merged);
}

/** Store a hydrated detail for instant re-paint on tab return. */
export function rememberSessionDetailPaint(detail: SessionDetail | null | undefined) {
  const sessionId = String(detail?.id || "").trim();
  if (!sessionId || !detail || detail.provisionalTranscript) {
    return;
  }
  const existing = lastGoodBySessionId.get(sessionId);
  if (existing && messageCount(existing) > messageCount(detail)) {
    // Never clobber a richer sticky with a thinner live window.
    const merged = mergeStickySessionDetailPaint(existing, detail);
    touchOrder(sessionId, merged);
    return;
  }
  if (existing && existing.id === sessionId) {
    touchOrder(sessionId, mergeStickySessionDetailPaint(existing, detail));
    return;
  }
  touchOrder(sessionId, { ...detail, provisionalTranscript: undefined });
}

/** A failed submission is an explicit removal, not a thin transcript window.
 * Remove only its optimistic row so sticky paint cannot resurrect it. */
export function removeOptimisticUserMessagePaint(sessionId: string, input: OptimisticUserMessageInput) {
  const existing = lastGoodBySessionId.get(sessionId);
  const next = removeOptimisticUserMessage(existing, input);
  if (next && next !== existing) {
    touchOrder(sessionId, next);
  }
}

export function removeOptimisticGuidancePaint(sessionId: string, messageId: string) {
  const existing = lastGoodBySessionId.get(sessionId);
  if (!existing) return;
  const next = removeOptimisticGuidanceMessage(existing, messageId);
  if (next !== existing) touchOrder(sessionId, next);
}

export function removeOptimisticGuidanceMessage(detail: SessionDetail, messageId: string): SessionDetail {
  const messages = detail.messages?.filter(message => message.id !== messageId || message.metadata?.optimistic !== true);
  return messages && messages.length !== detail.messages.length ? { ...detail, messages } : detail;
}

/** Drop cache entry when a session is deleted / cleared. */
export function forgetSessionDetailPaint(sessionId: string | null | undefined) {
  const normalized = String(sessionId || "").trim();
  if (!normalized) {
    return;
  }
  lastGoodBySessionId.delete(normalized);
  keepAliveSessionIds = keepAliveSessionIds.filter((id) => id !== normalized);
  // C5/C6: paint + scroll memory share session lifetime.
  forgetSessionTimelineScroll(normalized);
}

/**
 * Prefer merged sticky+live when both exist; never paint a foreign session.
 * Thin non-provisional live windows keep sticky history for display.
 */
export function resolveStickySessionDetailPaint(options: {
  activeSessionId: string | null | undefined;
  detail: SessionDetail | undefined;
}): SessionDetail | undefined {
  const activeSessionId = String(options.activeSessionId || "").trim();
  if (!activeSessionId) {
    return undefined;
  }
  const live = options.detail;
  const sticky = lastGoodBySessionId.get(activeSessionId);
  if (live?.id === activeSessionId && !live.provisionalTranscript) {
    if (sticky?.id === activeSessionId) {
      const merged = mergeStickySessionDetailPaint(sticky, live);
      rememberMergedSessionDetailPaint(activeSessionId, merged);
      return merged;
    }
    rememberSessionDetailPaint(live);
    return live;
  }
  if (sticky?.id === activeSessionId) {
    // While provisional/loading, still fold any live shell fields if present.
    if (live?.id === activeSessionId) {
      return mergeStickySessionDetailPaint(sticky, { ...live, provisionalTranscript: true });
    }
    return sticky;
  }
  return live?.id === activeSessionId ? live : undefined;
}

/**
 * Transcript loading chrome only when we have nothing usable to show.
 * Sticky last-good messages suppress the empty/loading flash (Codex resume feel).
 */
export function shouldShowStickyTranscriptPending(options: {
  paintDetail: SessionDetail | undefined;
  liveDetail: SessionDetail | undefined;
  isFetching: boolean;
  isTempSession?: boolean;
  activeSessionId?: string | null;
}): boolean {
  const activeSessionId = String(options.activeSessionId || "").trim();
  if (!activeSessionId || options.isTempSession) {
    return false;
  }
  const paintMessages = options.paintDetail?.messages?.length ?? 0;
  if (paintMessages > 0) {
    return false;
  }
  if (options.paintDetail?.id === activeSessionId && !options.paintDetail.provisionalTranscript) {
    // Truly empty hydrated session.
    return false;
  }
  if (options.liveDetail?.provisionalTranscript) {
    return true;
  }
  if (options.paintDetail?.id === activeSessionId) {
    return Boolean(options.liveDetail?.provisionalTranscript || options.isFetching);
  }
  return Boolean(options.isFetching);
}

/** Test helper — clear module cache between cases. */
export function clearSessionDetailPaintCacheForTests() {
  lastGoodBySessionId.clear();
  keepAliveSessionIds = [];
}

/** Codex-style keep-alive window: active first, then recent previous ids. */
export function nextSessionKeepAliveIds(options: {
  activeSessionId: string | null | undefined;
  previousIds: readonly string[];
  limit?: number;
}): string[] {
  const activeSessionId = String(options.activeSessionId || "").trim();
  const limit = Math.max(1, options.limit ?? 2);
  if (!activeSessionId) {
    return options.previousIds.slice(0, limit);
  }
  return [activeSessionId, ...options.previousIds.filter((id) => id !== activeSessionId)].slice(0, limit);
}

/**
 * Record the active session into the keep-alive ring so sticky paint for the
 * previous thread remains warm while the user thrash-switches tabs.
 */
export function touchSessionKeepAlive(sessionId: string | null | undefined, limit = 3): string[] {
  keepAliveSessionIds = nextSessionKeepAliveIds({
    activeSessionId: sessionId,
    previousIds: keepAliveSessionIds,
    limit,
  });
  return keepAliveSessionIds.slice();
}

export function listSessionKeepAliveIds(): string[] {
  return keepAliveSessionIds.slice();
}
