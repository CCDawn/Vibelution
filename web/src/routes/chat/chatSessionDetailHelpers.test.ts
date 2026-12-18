import { describe, expect, it } from "vitest";

import {
  buildSessionDetailShellFromSummary,
  cancelUnobservedSessionPrefetches,
  fetchSessionDetailWindow,
  isForeignSessionDetailQueryKey,
  isProvisionalSessionTranscript,
  isSessionDetailHardLoading,
  isSessionNotFoundError,
  isStaleLedgerUpdate,
  prefetchSessionDetailWindow,
  resolveNeighborSessionIdsForPrefetch,
  resolveSessionDetailPlaceholder,
  sessionDetailHasPendingToolApproval,
  sessionDetailPollingFingerprint,
  sessionDetailSnapshotKey,
  shouldShowSessionTranscriptPending,
} from "./chatSessionDetailHelpers";
import type { SessionDetail, SessionSummary } from "../../api/types";
import * as client from "../../api/client";
import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { queryKeys } from "../../api/queryKeys";
import { vi } from "vitest";
import { resolveAssistantTurnRenderSurface } from "../chatTurnProtocol";
import { isSessionDeleteTombstoned, resetSessionDeleteTombstonesForTests } from "../sessionDeleteTombstone";
import { clearSessionDetailStopping, markSessionDetailStopping, mergeSessionDetailMessageWindowWithOutcome } from "../chatSessionState";
import { sessionOwnsExecution } from "../sessionActivityState";
import { sessionDetailStructuralSharing } from "./chatSessionQuerySeams";

describe("chatSessionDetailHelpers", () => {
  it.each(["native stop", "running phase"] as const)("keeps a same-sequence %s update through the workbench dedupe", update => {
    const queryClient = new QueryClient();
    const key = queryKeys.session("session-1");
    queryClient.setQueryDefaults(key, { structuralSharing: sessionDetailStructuralSharing });
    const requestedAt = "2026-12-03T04:00:00Z";
    const running = {
      id: "session-1", status: "running", currentPhase: "thinking", activeTurnId: "turn-1", ledgerSeq: 31, messages: [],
    } as SessionDetail;
    const local = markSessionDetailStopping(running, { requestedAt })!;
    queryClient.setQueryData(key, local);

    const incoming = update === "native stop"
      ? { ...running, updatedAt: local.updatedAt, currentPhase: "stopping", stopRequested: true, stopRequestedAt: requestedAt }
      : { ...running, updatedAt: local.updatedAt, currentPhase: "responding", stopRequested: false };
    queryClient.setQueryData<SessionDetail>(key, previous => {
      const merged = mergeSessionDetailMessageWindowWithOutcome(previous, incoming).detail;
      return previous && sessionDetailSnapshotKey(previous) === sessionDetailSnapshotKey(merged) ? previous : merged;
    });
    queryClient.setQueryData<SessionDetail>(key, previous => previous && clearSessionDetailStopping(previous, { requestedAt }));

    expect(queryClient.getQueryData(key)).toMatchObject(update === "native stop"
      ? { currentPhase: "stopping", stopRequested: true }
      : { currentPhase: "responding", stopRequested: false });
  });

  it.each([
    { activeTurnId: "" },
    { lastTurnTerminalTurnId: "turn-1" },
  ])("accepts same-sequence provider settlement control facts: %j", change => {
    const previous = {
      id: "session-1", status: "failed", currentPhase: "failed", terminalReason: "failed_provider",
      activeTurnId: "turn-1", updatedAt: "2026-12-03T04:00:00Z", ledgerSeq: 31, messages: [],
    } as SessionDetail;
    expect(sessionOwnsExecution(previous)).toBe(true);
    const outcome = mergeSessionDetailMessageWindowWithOutcome(previous, { ...previous, ...change });
    expect(outcome.authorityAccepted).toBe(true);
    const cached = sessionDetailSnapshotKey(previous) === sessionDetailSnapshotKey(outcome.detail) ? previous : outcome.detail;
    expect(sessionOwnsExecution(cached)).toBe(false);
  });

  it.each([
    { stopRequested: true },
    { terminalReason: "failed_provider" },
    { lastTurnStatus: "paused_limit" },
  ])("preserves control feedback when the transcript has not changed: %j", change => {
    const previous = { id: "session-1", status: "ready", ledgerSeq: 31, messages: [] } as SessionDetail;
    const outcome = mergeSessionDetailMessageWindowWithOutcome(previous, { ...previous, ...change });
    const cached = sessionDetailSnapshotKey(previous) === sessionDetailSnapshotKey(outcome.detail) ? previous : outcome.detail;
    expect(cached).toMatchObject(change);
  });

  it("keeps a newer turn running when an older turn has a terminal identity", () => {
    const current = {
      id: "session-1", status: "running", currentPhase: "running", activeTurnId: "turn-2",
      lastTurnTerminalTurnId: "turn-1", terminalReason: "failed_provider", ledgerSeq: 32, messages: [],
    } as SessionDetail;
    const stale = { ...current, status: "failed", currentPhase: "failed", activeTurnId: "", ledgerSeq: 31 };
    const outcome = mergeSessionDetailMessageWindowWithOutcome(current, stale);
    expect(outcome.authorityAccepted).toBe(false);
    expect(outcome.detail.activeTurnId).toBe("turn-2");
    expect(sessionOwnsExecution(outcome.detail)).toBe(true);
  });

  it.each([
    { id: "q-1", position: 1, status: "paused", content: "甲", sendNow: false },
    { id: "q-1", position: 1, status: "queued", content: "乙", sendNow: false },
    { id: "q-1", position: 1, status: "queued", content: "甲", sendNow: true },
    { id: "q-2", position: 1, status: "queued", content: "甲", sendNow: false },
  ])("accepts a same-second authoritative queue change through the SSE merge guard: %j", row => {
    const previous = {
      id: "session-1", status: "ready", updatedAt: "2026-10-13T08:00:00Z", ledgerSeq: 10, messages: [],
      queuedTurns: [{ id: "q-1", position: 1, status: "queued", content: "甲", sendNow: false }],
    } as SessionDetail;
    const outcome = mergeSessionDetailMessageWindowWithOutcome(previous, { ...previous, queuedTurns: [row] } as SessionDetail);
    expect(outcome.authorityAccepted).toBe(true);
    // This is the workbench's snapshot fast path after the real SSE merge.
    const cached = sessionDetailSnapshotKey(previous) === sessionDetailSnapshotKey(outcome.detail) ? previous : outcome.detail;
    expect(cached.queuedTurns).toEqual([row]);
  });

  it("accepts a new ledger event while the wall-clock timestamp and messages are unchanged", () => {
    const detail = { id: "session-1", updatedAt: "2026-10-13T08:00:00Z", ledgerSeq: 10, messages: [] } as SessionDetail;
    expect(sessionDetailSnapshotKey({ ...detail, ledgerSeq: 11 })).not.toBe(sessionDetailSnapshotKey(detail));
    expect(sessionDetailSnapshotKey({ ...detail, queuedTurns: [] })).toBe(sessionDetailSnapshotKey(detail));
  });
  it("aborts an owned unobserved neighbor warmup on page exit", async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    let signal: AbortSignal | undefined;
    const fetch = vi.spyOn(client, "fetchJson").mockImplementation((_url, options) => {
      signal = options?.signal ?? undefined;
      return new Promise(() => {});
    });
    try {
      const warmup = prefetchSessionDetailWindow(queryClient, "neighbor");
      await vi.waitFor(() => expect(signal).toBeDefined());
      await cancelUnobservedSessionPrefetches(queryClient, ["neighbor"]);
      expect(signal!.aborted).toBe(true);
      await warmup;
    } finally {
      queryClient.clear();
      fetch.mockRestore();
    }
  });

  it("preserves a warmup adopted by a visible query or selected target", async () => {
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const signals: AbortSignal[] = [];
    const fetch = vi.spyOn(client, "fetchJson").mockImplementation((_url, options) => {
      if (options?.signal) signals.push(options.signal);
      return new Promise(() => {});
    });
    let unsubscribe = () => {};
    try {
      const visible = prefetchSessionDetailWindow(queryClient, "visible");
      const selected = prefetchSessionDetailWindow(queryClient, "selected");
      await vi.waitFor(() => expect(signals).toHaveLength(2));
      const observer = new QueryObserver(queryClient, { queryKey: queryKeys.session("visible") });
      unsubscribe = observer.subscribe(() => {});
      await cancelUnobservedSessionPrefetches(queryClient, ["visible", "selected"], "selected");
      expect(signals.every((signal) => !signal.aborted)).toBe(true);
      unsubscribe();
      await queryClient.cancelQueries();
      await Promise.all([visible, selected]);
    } finally {
      unsubscribe();
      queryClient.clear();
      fetch.mockRestore();
    }
  });

  it("detects session-not-found errors across locales", () => {
    expect(isSessionNotFoundError(new Error("Session not found"))).toBe(true);
    expect(isSessionNotFoundError(new Error("会话不存在"))).toBe(true);
    expect(isSessionNotFoundError(new Error("未找到当前会话"))).toBe(true);
    expect(isSessionNotFoundError(new Error("network down"))).toBe(false);
  });

  it("safely renders a deep-linked persisted turn item whose text is absent", () => {
    const surface = resolveAssistantTurnRenderSurface({
      turnItems: [{
        id: "item-1-rev-1",
        itemId: "item-1",
        sessionId: "session-1",
        turnId: "turn-1",
        version: 3,
        revision: 1,
        sequence: 1,
        type: "reasoning",
        status: "running",
        terminal: false,
        // Persisted legacy frames can omit text while the item is still live.
      }] as unknown as SessionDetail["messages"][number]["turnItems"],
    });

    expect(surface.thoughtContent).toBe("");
    expect(surface.codexTranscript.cells).toEqual([]);
  });

  it("treats only strictly lower ledger seq as stale", () => {
    expect(isStaleLedgerUpdate(5, 4)).toBe(true);
    expect(isStaleLedgerUpdate(5, 5)).toBe(false);
    expect(isStaleLedgerUpdate(5, 6)).toBe(false);
    expect(isStaleLedgerUpdate(0, 1)).toBe(false);
  });
  it("builds an empty detail shell from summary for optimistic switches", () => {
    const summary = {
      id: "s2",
      title: "Hello",
      status: "idle",
      currentPhase: "ready",
    } as SessionSummary;
    const shell = buildSessionDetailShellFromSummary(summary);
    expect(shell?.id).toBe("s2");
    expect(shell?.title).toBe("Hello");
    expect(shell?.messages).toEqual([]);
    expect(shell?.provisionalTranscript).toBe(true);
    expect(isProvisionalSessionTranscript(shell)).toBe(true);
    expect(shell?.messageWindow?.hasEarlier).toBe(false);
  });

  it("treats provisional shells as transcript-pending instead of empty-session hard loading", () => {
    const provisional = buildSessionDetailShellFromSummary({
      id: "s2",
      title: "Hello",
      status: "idle",
      currentPhase: "ready",
    } as SessionSummary);
    expect(
      isSessionDetailHardLoading({
        activeSessionId: "s2",
        detail: provisional,
        isFetching: true,
      }),
    ).toBe(false);
    expect(
      shouldShowSessionTranscriptPending({
        activeSessionId: "s2",
        detail: provisional,
        isFetching: true,
      }),
    ).toBe(true);
    expect(
      shouldShowSessionTranscriptPending({
        activeSessionId: "s2",
        detail: { id: "s2", messages: [], provisionalTranscript: false } as SessionDetail,
        isFetching: false,
      }),
    ).toBe(false);
    expect(
      shouldShowSessionTranscriptPending({
        activeSessionId: "s2",
        detail: undefined,
        isFetching: true,
      }),
    ).toBe(true);
  });

  it("prefers cached detail over summary shell and rejects foreign sessions", () => {
    const cached = { id: "s2", title: "Cached", messages: [{ id: "m" }] } as SessionDetail;
    const summary = { id: "s2", title: "Summary" } as SessionSummary;
    expect(
      resolveSessionDetailPlaceholder({
        activeSessionId: "s2",
        cachedDetail: cached,
        summary,
      })?.title,
    ).toBe("Cached");
    expect(
      resolveSessionDetailPlaceholder({
        activeSessionId: "s2",
        cachedDetail: { id: "other", title: "Nope" } as SessionDetail,
        summary,
      })?.title,
    ).toBe("Summary");
    expect(
      resolveSessionDetailPlaceholder({
        activeSessionId: "s2",
        cachedDetail: undefined,
        summary: { id: "other", title: "Nope" } as SessionSummary,
      }),
    ).toBeUndefined();
  });

  it("passes includeSecondary=false for light session detail polls", async () => {
    const spy = vi.spyOn(client, "fetchJson").mockResolvedValue({ id: "s1" } as SessionDetail);
    await fetchSessionDetailWindow("s1", { includeSecondary: false });
    expect(spy).toHaveBeenCalled();
    const url = String(spy.mock.calls[0]?.[0] || "");
    expect(url).toContain("includeSecondary=false");
    spy.mockRestore();
  });

  it("detects foreign session detail query keys for cancel-on-switch", () => {
    expect(isForeignSessionDetailQueryKey(["sessions", "old"], "new")).toBe(true);
    expect(isForeignSessionDetailQueryKey(["sessions", "new"], "new")).toBe(false);
    expect(isForeignSessionDetailQueryKey(["sessions", "new", "child-sessions"], "new")).toBe(false);
    expect(isForeignSessionDetailQueryKey(["sessions", "none"], "new")).toBe(false);
  });

  it("resolves neighbor session ids for idle prefetch without the active session", () => {
    expect(
      resolveNeighborSessionIdsForPrefetch({
        sessions: [{ id: "a" }, { id: "b" }, { id: "c" }, { id: "d" }],
        activeSessionId: "b",
        limit: 2,
      }),
    ).toEqual(["a", "c"]);
    expect(
      resolveNeighborSessionIdsForPrefetch({
        sessions: [{ id: "a" }],
        activeSessionId: "a",
      }),
    ).toEqual([]);
    expect(
      resolveNeighborSessionIdsForPrefetch({
        sessions: [{ id: "temp-session-local" }, { id: "a" }, { id: "b" }],
        activeSessionId: "real-open",
        limit: 2,
      }),
    ).toEqual(["a", "b"]);
  });

  it("does not prefetch or tombstone a temporary create shell", async () => {
    resetSessionDeleteTombstonesForTests();
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const fetch = vi.spyOn(client, "fetchJson").mockRejectedValue(new Error("Session not found"));
    try {
      await expect(prefetchSessionDetailWindow(queryClient, "temp-session-local")).resolves.toBeUndefined();
      expect(fetch).not.toHaveBeenCalled();
      expect(isSessionDeleteTombstoned("temp-session-local")).toBe(false);
    } finally {
      queryClient.clear();
      fetch.mockRestore();
      resetSessionDeleteTombstonesForTests();
    }
  });

  it("evicts neighbor 404s from list caches during prefetch without throwing", async () => {
    resetSessionDeleteTombstonesForTests();
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    queryClient.setQueryData(queryKeys.sessions(), [{
      id: "ghost",
      title: "Ghost",
      status: "idle",
      taskSummary: "",
      lastActive: "",
      updatedAt: "",
      currentPhase: "ready",
    }]);
    const spy = vi.spyOn(client, "fetchJson").mockRejectedValue(new Error("Session not found"));
    await expect(prefetchSessionDetailWindow(queryClient, "ghost")).resolves.toBeUndefined();
    expect(queryClient.getQueryData<SessionSummary[]>(queryKeys.sessions())?.some((item) => item.id === "ghost")).toBe(false);
    expect(isSessionDeleteTombstoned("ghost")).toBe(true);
    spy.mockRestore();
    resetSessionDeleteTombstonesForTests();
  });

  it("detects pending tool approvals that pin session detail polling", () => {
    const pending = {
      id: "session-approval",
      pendingToolGovernanceRequests: [{ requestId: "gov-1", status: "pending_review" }],
    } as SessionDetail;
    const settled = {
      id: "session-approval",
      pendingToolGovernanceRequests: [{ requestId: "gov-1", status: "applied" }],
    } as SessionDetail;
    expect(sessionDetailHasPendingToolApproval(pending)).toBe(true);
    expect(sessionDetailHasPendingToolApproval(settled)).toBe(false);
    expect(sessionDetailHasPendingToolApproval({ id: "session-empty" } as SessionDetail)).toBe(false);
  });

  it("fingerprints last-message and approval changes without touching earlier transcripts", () => {
    const base = {
      id: "session-fingerprint",
      messages: [{
        id: "msg-1",
        timestamp: "2026-12-18T00:00:00Z",
        role: "user",
        content: "hello",
      }],
      pendingToolGovernanceRequests: [{ requestId: "gov-1", status: "pending_review" }],
    } as SessionDetail;
    const rebuiltSame = {
      ...base,
      messages: [{ ...base.messages[0] }],
    } as SessionDetail;
    expect(sessionDetailPollingFingerprint(rebuiltSame)).toBe(sessionDetailPollingFingerprint(base));

    const changedMessage = {
      ...base,
      messages: [{ ...(base.messages[0] as { content: string }), content: "hello world" }],
    } as SessionDetail;
    expect(sessionDetailPollingFingerprint(changedMessage)).not.toBe(sessionDetailPollingFingerprint(base));

    const approved = {
      ...base,
      pendingToolGovernanceRequests: [{ requestId: "gov-1", status: "applied" }],
    } as SessionDetail;
    expect(sessionDetailPollingFingerprint(approved)).not.toBe(sessionDetailPollingFingerprint(base));
  });
});
