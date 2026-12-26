// @vitest-environment happy-dom
/**
 * Behavior contract for direct-session stream lifecycle stability (perf root cause:
 * shouldConnect flapping on route settling must not close/reopen the guarded stream
 * and must not trigger authoritative session detail refreshes). Unmount no longer
 * closes the stream: it parks it in the keep-warm registry for
 * SESSION_STREAM_WARM_MS, drops pending projections, and a remount reuses the
 * live connection with an authoritative re-baseline when the parked watermark
 * advanced.
 */
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { postBrowserTelemetry } from "../../app/browserTelemetry";
import { queryKeys } from "../../api/queryKeys";
import type { SessionDetail } from "../../api/types";
import { applyOptimisticEditResubmit, mergeSessionDetailMessageWindow } from "../chatSessionState";
import { SESSION_STREAM_ERROR_REFRESH_MIN_INTERVAL_MS, SESSION_STREAM_ROUTE_SWITCH_GRACE_MS } from "./chatSessionStreamConnect";
import {
  disposeSessionStreams,
  peekParkedSessionStreamLedgerSeq,
  SESSION_STREAM_WARM_MS,
} from "./sessionStreamWarmRegistry";
import {
  useSessionDetailStream,
  type UseSessionDetailStreamOptions,
} from "./useSessionDetailStream";

vi.mock("../../app/browserTelemetry", () => ({
  collectBrowserPageSnapshot: () => ({}),
  postBrowserTelemetry: vi.fn(),
}));

class FakeEventSource {
  static instances: FakeEventSource[] = [];
  static reset() {
    FakeEventSource.instances = [];
  }

  readonly listeners = new Map<string, Set<(event: { data: string }) => void>>();
  closed = false;
  readyState = 1;
  onopen: ((event: Event) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;

  constructor(public url: string) {
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, callback: (event: { data: string }) => void) {
    if (!this.listeners.has(type)) {
      this.listeners.set(type, new Set());
    }
    this.listeners.get(type)!.add(callback);
  }

  removeEventListener(type: string, callback: (event: { data: string }) => void) {
    this.listeners.get(type)?.delete(callback);
  }

  emit(type: string, data: string) {
    const listeners = this.listeners.get(type);
    if (!listeners) {
      return;
    }
    for (const listener of listeners) {
      listener({ data });
    }
  }

  close() {
    this.closed = true;
    this.readyState = 2;
  }

  open() {
    this.readyState = 1;
    this.onopen?.(new Event("open"));
  }

  fail() {
    this.onerror?.(new Event("error"));
  }
}

let hookResults: ReturnType<typeof useSessionDetailStream>[] = [];

function Host({ props }: { props: UseSessionDetailStreamOptions }) {
  hookResults.push(useSessionDetailStream(props));
  return null;
}

function baseOptions(overrides: Partial<UseSessionDetailStreamOptions> = {}): {
  options: UseSessionDetailStreamOptions;
  queryClient: QueryClient;
  invalidateSpy: ReturnType<typeof vi.spyOn>;
  decisionSnapshotRef: { current: SessionStreamDecisionSnapshotShape };
} {
  const queryClient = new QueryClient();
  const invalidateSpy = vi.spyOn(queryClient, "invalidateQueries");
  const decisionSnapshotRef = {
    current: {
      sessionId: String(overrides.activeSessionId ?? "s1"),
      shouldConnect: overrides.sessionStreamShouldConnect ?? true,
      pageVisible: true,
      chatStartupWarmupActive: false,
      chatPollingVisible: true,
      directSessionBackgroundSyncActive: false,
      routeTargetMatches: true,
      routeSettling: false,
      routeSwitchGraceActive: false,
      routeSwitchGraceMsRemaining: 0,
    },
  };
  const options: UseSessionDetailStreamOptions = {
    activeSessionId: "s1",
    sessionStreamShouldConnect: true,
    queryClient,
    syncSessionDetail: vi.fn(),
    setActiveTurnLayersBySession: vi.fn(),
    activeTurnLayersBySessionRef: { current: {} },
    lastAssistantDeltaAppliedAtRef: { current: {} },
    lastStreamActivityAppliedAtRef: { current: {} },
    sessionStreamDecisionSnapshotRef: decisionSnapshotRef as never,
    desktopConversationNotifierRef: {
      current: { handleSessionDetail: vi.fn(), handleAssistantDelta: vi.fn() },
    },
    createSessionEventStream: () => new FakeEventSource("/api/sessions/s1/events?initial=none") as never,
    sessionTitleForNotifications: "title",
    ...overrides,
  };
  return { options, queryClient, invalidateSpy, decisionSnapshotRef };
}

type SessionStreamDecisionSnapshotShape = {
  sessionId: string;
  shouldConnect: boolean;
  pageVisible: boolean;
  chatStartupWarmupActive: boolean;
  chatPollingVisible: boolean;
  directSessionBackgroundSyncActive: boolean;
  routeTargetMatches: boolean;
  routeSettling: boolean;
  routeSwitchGraceActive: boolean;
  routeSwitchGraceMsRemaining: number;
};

function sessionDetailEvent(overrides: Partial<SessionDetail> = {}) {
  const id = overrides.id ?? "s1";
  const ledgerSeq = overrides.ledgerSeq ?? 1;
  return JSON.stringify({
    type: "session_detail",
    sessionId: id,
    ledgerSeq,
    detail: {
      id,
      ledgerSeq,
      currentPhase: "running",
      title: "Session 1",
      messages: [],
      ...overrides,
    },
  });
}

function assistantTurnItem(patch: Record<string, unknown> = {}) {
  return {
    id: "answer-r1",
    itemId: "answer",
    version: 3,
    sessionId: "s1",
    turnId: "turn-1",
    type: "agent_message",
    phase: "final_answer",
    text: "完成。",
    status: "running",
    revision: 1,
    sequence: 1,
    ...patch,
  };
}

function assistantDeltaEvent(
  overrides: { done?: boolean; ledgerSeq?: number; deltaSeq?: number; turnId?: string } = {},
) {
  const done = overrides.done ?? false;
  const turnId = overrides.turnId ?? "turn-1";
  return JSON.stringify({
    type: "assistant_delta",
    sessionId: "s1",
    turnId,
    ledgerSeq: overrides.ledgerSeq ?? 1,
    // deltaSeq is the frame's transport-continuity sequence; omit it for
    // legacy ungated frames.
    ...(overrides.deltaSeq === undefined
      ? {}
      : { deltaSeq: overrides.deltaSeq, deltaSeqFrom: overrides.deltaSeq }),
    stage: "responding",
    updatedAt: "2026-08-09T00:00:00Z",
    done,
    turnItems: [assistantTurnItem({ turnId, ...(done ? { status: "completed" } : {}) })],
  });
}

function mount(options: UseSessionDetailStreamOptions): Root {
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);
  act(() => {
    root.render(<Host props={options} />);
  });
  return root;
}

function rerender(root: Root, options: UseSessionDetailStreamOptions) {
  act(() => {
    root.render(<Host props={options} />);
  });
}

function unmount(root: Root) {
  act(() => {
    root.unmount();
  });
  document.body.textContent = "";
}

describe("useSessionDetailStream stream lifecycle stability", () => {
  beforeEach(() => {
    FakeEventSource.reset();
    hookResults = [];
    disposeSessionStreams();
  });

  afterEach(() => {
    disposeSessionStreams();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it("reads back a terminal turn missed between the initial snapshot and subscribing", async () => {
    const { options, queryClient } = baseOptions({});
    const sessionKey = queryKeys.session("s1");
    const completed = {
      id: "s1", ledgerSeq: 11, currentPhase: "completed",
      messages: [{ id: "answer", role: "assistant", content: "Done" }],
    } as SessionDetail;
    const readDetail = vi.fn().mockResolvedValue(completed);
    const observer = new QueryObserver(queryClient, {
      queryKey: sessionKey,
      queryFn: readDetail,
      initialData: { id: "s1", ledgerSeq: 10, currentPhase: "running", messages: [] } as SessionDetail,
      staleTime: Infinity,
      refetchInterval: false,
    });
    const unsubscribe = observer.subscribe(() => {});
    const root = mount(options);
    try {
      act(() => FakeEventSource.instances[0].open());
      // The HTTP bootstrap was captured before the terminal journal write.
      // Its stale state is delivered only after the subscription is ready;
      // there is no later delta/detail event to rescue this client.
      act(() => FakeEventSource.instances[0].emit("session_initial", JSON.stringify({
        type: "session_initial", sessionId: "s1", ledgerSeq: 10,
        running: true, currentPhase: "running",
      })));
      await vi.waitFor(() => {
        expect(queryClient.getQueryData<SessionDetail>(sessionKey)?.currentPhase).toBe("completed");
      });
      expect(readDetail).toHaveBeenCalledTimes(1);
      expect(queryClient.getQueryData<SessionDetail>(sessionKey)?.messages).toEqual(completed.messages);
      expect(hookResults.at(-1)?.sessionStreamConnected).toBe(true);
      expect(FakeEventSource.instances).toHaveLength(1);
    } finally {
      unmount(root);
      unsubscribe();
      queryClient.clear();
    }
  });

  it("replaces an in-flight first detail fetch captured before subscribing", async () => {
    const { options, queryClient } = baseOptions({});
    const sessionKey = queryKeys.session("s1");
    let preConnectSignal: AbortSignal | undefined;
    const completed = { id: "s1", ledgerSeq: 11, currentPhase: "completed", messages: [] } as SessionDetail;
    const readDetail = vi.fn(({ signal }: { signal: AbortSignal }) => {
      if (readDetail.mock.calls.length === 1) {
        preConnectSignal = signal;
        return new Promise<SessionDetail>(() => {});
      }
      return Promise.resolve(completed);
    });
    const observer = new QueryObserver(queryClient, {
      queryKey: sessionKey, queryFn: readDetail, refetchInterval: false,
    });
    const unsubscribe = observer.subscribe(() => {});
    const root = mount(options);
    try {
      act(() => FakeEventSource.instances[0].emit("session_initial", JSON.stringify({
        type: "session_initial", sessionId: "s1", ledgerSeq: 10, running: true,
      })));
      await vi.waitFor(() => {
        expect(queryClient.getQueryData<SessionDetail>(sessionKey)?.currentPhase).toBe("completed");
      });
      expect(preConnectSignal?.aborted).toBe(true);
      expect(readDetail).toHaveBeenCalledTimes(2);
    } finally {
      unmount(root);
      unsubscribe();
      queryClient.clear();
    }
  });

  it("refreshes on reconnect initial state but rejects another session's initial", async () => {
    const { options, invalidateSpy } = baseOptions({});
    const root = mount(options);
    const stream = FakeEventSource.instances[0];
    const emitInitial = (sessionId: string) => stream.emit("session_initial", JSON.stringify({
      type: "session_initial", sessionId, ledgerSeq: 10, running: false,
    }));
    act(() => emitInitial("foreign"));
    expect(invalidateSpy).not.toHaveBeenCalled();
    act(() => { stream.open(); emitInitial("s1"); });
    await vi.waitFor(() => expect(invalidateSpy).toHaveBeenCalledTimes(1));
    act(() => { stream.open(); emitInitial("s1"); });
    await vi.waitFor(() => expect(invalidateSpy).toHaveBeenCalledTimes(2));
    expect(invalidateSpy).toHaveBeenLastCalledWith({ queryKey: queryKeys.session("s1"), exact: true });
    unmount(root);
  });

  it("does not start a queued initial readback after leaving the session", async () => {
    const { options, invalidateSpy } = baseOptions({});
    const root = mount(options);
    act(() => FakeEventSource.instances[0].emit("session_initial", JSON.stringify({
      type: "session_initial", sessionId: "s1", ledgerSeq: 10, running: true,
    })));
    unmount(root);
    await Promise.resolve();
    await Promise.resolve();
    expect(invalidateSpy).not.toHaveBeenCalled();
  });

  it("enters a cold session with one stream effect and no warm readback", () => {
    vi.useFakeTimers();
    const { options, invalidateSpy, decisionSnapshotRef, queryClient } =
      baseOptions({ activeSessionId: null, sessionStreamShouldConnect: false });
    decisionSnapshotRef.current = {
      ...decisionSnapshotRef.current,
      sessionId: "",
      shouldConnect: false,
    };
    const telemetry = vi.mocked(postBrowserTelemetry);
    telemetry.mockClear();
    const root = mount(options);
    try {
      expect(FakeEventSource.instances).toHaveLength(0);
      decisionSnapshotRef.current = {
        ...decisionSnapshotRef.current,
        sessionId: "s1",
        shouldConnect: true,
      };
      rerender(root, {
        ...options,
        activeSessionId: "s1",
        sessionStreamShouldConnect: true,
      });

      const eventCodes = telemetry.mock.calls.map(([payload]) => payload.eventCode);
      expect(eventCodes.filter((code) => code === "browser.session_stream.effect_started")).toHaveLength(1);
      expect(eventCodes.filter((code) => code === "browser.session_stream.parked")).toHaveLength(0);
      expect(eventCodes.filter((code) => code === "browser.session_stream.warm_readback_requested")).toHaveLength(0);
      expect(invalidateSpy).not.toHaveBeenCalled();
      expect(FakeEventSource.instances).toHaveLength(1);
    } finally {
      unmount(root);
      queryClient.clear();
    }
  });

  it("opens a deferred session and honors manual reconnect without a second live owner", () => {
    const { options, decisionSnapshotRef, invalidateSpy } = baseOptions({ sessionStreamShouldConnect: false });
    const root = mount(options);
    try {
      expect(FakeEventSource.instances).toHaveLength(0);
      decisionSnapshotRef.current.shouldConnect = true;
      rerender(root, { ...options, sessionStreamShouldConnect: true });
      expect(FakeEventSource.instances).toHaveLength(1);
      act(() => hookResults.at(-1)!.reconnectSessionStream());
      expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: queryKeys.session("s1"), exact: true });
      expect(FakeEventSource.instances.map((item) => item.closed)).toEqual([true, false]);
    } finally {
      unmount(root);
    }
  });

  it("keeps the open stream across shouldConnect flapping on the same session", () => {
    const { options, decisionSnapshotRef } = baseOptions({});
    const root = mount(options);
    expect(FakeEventSource.instances).toHaveLength(1);
    act(() => {
      FakeEventSource.instances[0].open();
    });
    expect(hookResults.at(-1)?.sessionStreamConnected).toBe(true);

    decisionSnapshotRef.current = { ...decisionSnapshotRef.current, shouldConnect: false };
    rerender(root, { ...options, sessionStreamShouldConnect: false });
    expect(FakeEventSource.instances).toHaveLength(1);
    expect(FakeEventSource.instances[0].closed).toBe(false);
    expect(hookResults.at(-1)?.sessionStreamConnected).toBe(true);

    decisionSnapshotRef.current = { ...decisionSnapshotRef.current, shouldConnect: true };
    rerender(root, { ...options, sessionStreamShouldConnect: true });
    expect(FakeEventSource.instances).toHaveLength(1);
    expect(FakeEventSource.instances[0].closed).toBe(false);
    unmount(root);
  });

  it("closes the stream only after grace when shouldConnect stays false", () => {
    vi.useFakeTimers();
    const { options, decisionSnapshotRef } = baseOptions({});
    const root = mount(options);
    act(() => {
      FakeEventSource.instances[0].open();
    });

    decisionSnapshotRef.current = { ...decisionSnapshotRef.current, shouldConnect: false };
    rerender(root, { ...options, sessionStreamShouldConnect: false });
    expect(FakeEventSource.instances[0].closed).toBe(false);

    act(() => {
      vi.advanceTimersByTime(SESSION_STREAM_ROUTE_SWITCH_GRACE_MS + 1_500);
    });
    expect(FakeEventSource.instances[0].closed).toBe(true);
    unmount(root);
  });

  it("reopens a fresh stream after a grace close when shouldConnect recovers", () => {
    vi.useFakeTimers();
    const { options, decisionSnapshotRef } = baseOptions({});
    const root = mount(options);
    act(() => {
      FakeEventSource.instances[0].open();
    });

    decisionSnapshotRef.current = { ...decisionSnapshotRef.current, shouldConnect: false };
    rerender(root, { ...options, sessionStreamShouldConnect: false });
    act(() => {
      vi.advanceTimersByTime(SESSION_STREAM_ROUTE_SWITCH_GRACE_MS + 1_500);
    });
    expect(FakeEventSource.instances[0].closed).toBe(true);

    decisionSnapshotRef.current = { ...decisionSnapshotRef.current, shouldConnect: true };
    rerender(root, { ...options, sessionStreamShouldConnect: true });
    expect(FakeEventSource.instances).toHaveLength(2);
    expect(FakeEventSource.instances[1].closed).toBe(false);
    unmount(root);
  });

  it("does not invalidate the session on lifecycle cleanup but does on stream error", () => {
    const { options, invalidateSpy } = baseOptions({ activeSessionId: "s1" });
    const root = mount(options);
    act(() => {
      FakeEventSource.instances[0].open();
    });

    const switchOptions = {
      ...options,
      activeSessionId: "s2",
    } as UseSessionDetailStreamOptions;
    rerender(root, switchOptions);
    expect(invalidateSpy).not.toHaveBeenCalled();

    expect(FakeEventSource.instances).toHaveLength(2);
    act(() => {
      FakeEventSource.instances[1].fail();
    });
    expect(invalidateSpy).toHaveBeenCalledWith(
      expect.objectContaining({ queryKey: queryKeys.session("s2") }),
    );
    unmount(root);
  });

  it("rate limits authoritative refresh across repeated stream errors", () => {
    vi.useFakeTimers();
    const { options, invalidateSpy } = baseOptions({ activeSessionId: "s1" });
    const root = mount(options);
    act(() => {
      FakeEventSource.instances[0].open();
    });

    // First error refreshes once so missed events are recovered.
    act(() => {
      FakeEventSource.instances[0].fail();
    });
    expect(invalidateSpy).toHaveBeenCalledTimes(1);

    // A flapping stream re-fails every reconnect attempt; those must not keep
    // rewriting the session cache.
    act(() => {
      vi.advanceTimersByTime(SESSION_STREAM_ERROR_REFRESH_MIN_INTERVAL_MS - 1_000);
      FakeEventSource.instances[0].fail();
    });
    expect(invalidateSpy).toHaveBeenCalledTimes(1);

    act(() => {
      vi.advanceTimersByTime(2_000);
      FakeEventSource.instances[0].fail();
    });
    expect(invalidateSpy).toHaveBeenCalledTimes(2);
    unmount(root);
    vi.useRealTimers();
  });

  it("tracks the reconnect-loop start across repeated errors and clears on open", () => {
    vi.useFakeTimers();
    const { options } = baseOptions({ activeSessionId: "s1" });
    const root = mount(options);
    expect(hookResults.at(-1)?.streamDisconnectedSinceMs).toBeNull();
    act(() => {
      FakeEventSource.instances[0].open();
    });
    expect(hookResults.at(-1)?.sessionStreamConnected).toBe(true);
    expect(hookResults.at(-1)?.streamDisconnectedSinceMs).toBeNull();

    act(() => {
      vi.advanceTimersByTime(1_000);
      FakeEventSource.instances[0].fail();
    });
    const firstDropAt = hookResults.at(-1)?.streamDisconnectedSinceMs;
    expect(hookResults.at(-1)?.sessionStreamConnected).toBe(false);
    expect(firstDropAt).toBeTypeOf("number");

    // Every failed reconnect attempt re-fires onerror; the outage start stays sticky.
    act(() => {
      vi.advanceTimersByTime(3_000);
      FakeEventSource.instances[0].fail();
    });
    expect(hookResults.at(-1)?.streamDisconnectedSinceMs).toBe(firstDropAt);

    // A recovered stream clears the advisory clock.
    act(() => {
      vi.advanceTimersByTime(3_000);
      FakeEventSource.instances[0].emit("session_detail", sessionDetailEvent({ ledgerSeq: 1 }));
    });
    expect(hookResults.at(-1)?.sessionStreamConnected).toBe(true);
    expect(hookResults.at(-1)?.streamDisconnectedSinceMs).toBeNull();
    unmount(root);
    vi.useRealTimers();
  });

  it("parks the old stream on route switch so the same session can reuse it", () => {
    vi.useFakeTimers();
    const { options } = baseOptions({});
    const root = mount(options);
    act(() => {
      FakeEventSource.instances[0].open();
    });

    // Route switch to a different session releases the old stream. Keep-warm
    // parks it inside the same commit instead of tearing it down, so a switch
    // back within SESSION_STREAM_WARM_MS reuses the live connection instead of
    // paying a cold reconnect. Only the oldest parked entry is evicted past
    // SESSION_STREAM_WARM_MAX_ENTRIES.
    rerender(root, { ...options, activeSessionId: "s2" } as UseSessionDetailStreamOptions);
    expect(FakeEventSource.instances[0].closed).toBe(false);
    expect(FakeEventSource.instances).toHaveLength(2);
    expect(FakeEventSource.instances[1].closed).toBe(false);
    unmount(root);
  });

  it("discards a queued session detail snapshot after a route switch cleanup", () => {
    vi.useFakeTimers();
    const { options } = baseOptions({});
    const syncSessionDetailSpy = options.syncSessionDetail as ReturnType<typeof vi.fn>;
    const handleSessionDetailNotifierSpy =
      options.desktopConversationNotifierRef.current.handleSessionDetail as ReturnType<typeof vi.fn>;
    const root = mount(options);
    act(() => {
      FakeEventSource.instances[0].open();
    });

    // First running snapshot is applied through the coalesce timer and stamps lastAppliedAt.
    act(() => {
      FakeEventSource.instances[0].emit("session_detail", sessionDetailEvent({ ledgerSeq: 1 }));
      vi.advanceTimersByTime(0);
    });
    expect(syncSessionDetailSpy).toHaveBeenCalledTimes(1);

    // Second running snapshot stays queued inside the 350ms coalesce window.
    act(() => {
      FakeEventSource.instances[0].emit("session_detail", sessionDetailEvent({ ledgerSeq: 2 }));
    });
    expect(syncSessionDetailSpy).toHaveBeenCalledTimes(1);

    // Route switch cleanup must discard the pending snapshot, not apply it.
    // The old stream is parked rather than closed, but it stops projecting.
    rerender(root, { ...options, activeSessionId: "s2" } as UseSessionDetailStreamOptions);
    expect(FakeEventSource.instances[0].closed).toBe(false);
    act(() => {
      vi.advanceTimersByTime(100_000);
    });
    expect(syncSessionDetailSpy).toHaveBeenCalledTimes(1);
    expect(handleSessionDetailNotifierSpy).toHaveBeenCalledTimes(1);
    unmount(root);
  });

  it("discards pending assistant delta frames after a route switch cleanup", () => {
    vi.useFakeTimers();
    const { options } = baseOptions({});
    const setActiveTurnLayersBySessionSpy = options.setActiveTurnLayersBySession as ReturnType<typeof vi.fn>;
    const handleAssistantDeltaNotifierSpy =
      options.desktopConversationNotifierRef.current.handleAssistantDelta as ReturnType<typeof vi.fn>;
    const root = mount(options);
    act(() => {
      FakeEventSource.instances[0].open();
    });

    // Streaming delta schedules an animation frame; nothing is committed yet.
    act(() => {
      FakeEventSource.instances[0].emit("assistant_delta", assistantDeltaEvent({ ledgerSeq: 1 }));
    });
    expect(setActiveTurnLayersBySessionSpy).not.toHaveBeenCalled();
    expect(handleAssistantDeltaNotifierSpy).not.toHaveBeenCalled();

    // Switch before the frame runs: the old stream is parked and the frame is cancelled.
    rerender(root, { ...options, activeSessionId: "s2" } as UseSessionDetailStreamOptions);
    expect(FakeEventSource.instances[0].closed).toBe(false);
    act(() => {
      vi.advanceTimersByTime(64);
    });
    expect(setActiveTurnLayersBySessionSpy).not.toHaveBeenCalled();
    expect(handleAssistantDeltaNotifierSpy).not.toHaveBeenCalled();
    unmount(root);
  });

  it("parks the stream on unmount instead of closing it and hard-closes after the warm window", () => {
    vi.useFakeTimers();
    const { options } = baseOptions({});
    const root = mount(options);
    act(() => {
      FakeEventSource.instances[0].open();
    });

    unmount(root);
    // Keep-warm: unmount parks the live connection instead of tearing it down.
    expect(FakeEventSource.instances[0].closed).toBe(false);

    act(() => {
      vi.advanceTimersByTime(SESSION_STREAM_WARM_MS + 1);
    });
    expect(FakeEventSource.instances[0].closed).toBe(true);
  });

  it("remount inside the warm window reuses the parked stream and re-baselines with an authoritative refresh", () => {
    vi.useFakeTimers();
    const { options, queryClient, invalidateSpy } = baseOptions({});
    const root = mount(options);
    act(() => {
      FakeEventSource.instances[0].open();
    });
    unmount(root);

    // Journal replay frames arriving while parked only advance the ledger watermark.
    act(() => {
      FakeEventSource.instances[0].emit("session_journal_event", JSON.stringify({
        type: "session_journal_event",
        sessionId: "s1",
        seq: 9,
      }));
    });
    expect(peekParkedSessionStreamLedgerSeq("s1")).toBe(9);

    // The cached detail still sits at the last applied snapshot.
    queryClient.setQueryData(queryKeys.session("s1"), { id: "s1", ledgerSeq: 5, messages: [] });

    const remounted = mount(options);
    // The same live stream is handed back — no cold reconnect.
    expect(FakeEventSource.instances).toHaveLength(1);
    expect(FakeEventSource.instances[0].closed).toBe(false);
    // Watermark advanced over the cache: one authoritative refresh + re-baseline.
    expect(invalidateSpy).toHaveBeenCalledWith(
      expect.objectContaining({ queryKey: queryKeys.session("s1") }),
    );
    expect(hookResults.at(-1)?.sessionStreamConnected).toBe(true);
    unmount(remounted);
  });

  it("remount inside the warm window without a watermark advance skips the authoritative refresh", () => {
    vi.useFakeTimers();
    const { options, queryClient, invalidateSpy } = baseOptions({});
    queryClient.setQueryData(queryKeys.session("s1"), { id: "s1", ledgerSeq: 10, messages: [] });
    const root = mount(options);
    act(() => {
      FakeEventSource.instances[0].open();
    });
    unmount(root);

    const remounted = mount(options);
    expect(FakeEventSource.instances).toHaveLength(1);
    expect(FakeEventSource.instances[0].closed).toBe(false);
    expect(invalidateSpy).not.toHaveBeenCalled();
    unmount(remounted);
  });

  it.each([
    ["missing", undefined],
    ["foreign", { id: "another-session", ledgerSeq: 10, messages: [] }],
    ["provisional", { id: "s1", ledgerSeq: 10, messages: [], provisionalTranscript: true }],
  ] as const)("requests a canonical read on warm remount with %s detail", (_label, cachedDetail) => {
    vi.useFakeTimers();
    const { options, queryClient, invalidateSpy } = baseOptions({});
    const root = mount(options);
    act(() => FakeEventSource.instances[0].open());
    unmount(root);
    if (cachedDetail) queryClient.setQueryData(queryKeys.session("s1"), cachedDetail);

    const remounted = mount(options);
    try {
      expect(FakeEventSource.instances).toHaveLength(1);
      expect(hookResults.at(-1)?.sessionStreamConnected).toBe(true);
      expect(invalidateSpy).toHaveBeenCalledExactlyOnceWith({ queryKey: queryKeys.session("s1"), exact: true });
    } finally {
      unmount(remounted);
      queryClient.clear();
    }
  });

  it("hydrates a fresh select shell after its first detail fetch was aborted on unmount", async () => {
    const { options, queryClient } = baseOptions({});
    const sessionKey = queryKeys.session("s1");
    let firstSignal: AbortSignal | undefined;
    const completed = {
      id: "s1", ledgerSeq: 10, currentPhase: "completed",
      messages: [{ id: "answer", role: "assistant", content: "Done" }],
    } as SessionDetail;
    const readDetail = vi.fn(({ signal }: { signal: AbortSignal }) => {
      if (readDetail.mock.calls.length === 1) {
        firstSignal = signal;
        return new Promise<SessionDetail>(() => {});
      }
      return Promise.resolve(completed);
    });
    const queryOptions = { queryKey: sessionKey, queryFn: readDetail, staleTime: 1_500, refetchInterval: false as const };
    const firstObserver = new QueryObserver(queryClient, queryOptions);
    const unsubscribeFirst = firstObserver.subscribe(() => {});
    const root = mount(options);
    act(() => FakeEventSource.instances[0].open());
    // The lightweight select writes a fresh cache entry while GET is pending.
    queryClient.setQueryData(sessionKey, { id: "s1", ledgerSeq: 10, messages: [], provisionalTranscript: true });
    unmount(root);
    unsubscribeFirst();
    expect(firstSignal?.aborted).toBe(true);
    // An initial frame received without a mounted owner records only its
    // watermark. Reusing this stream will not replay that initial frame.
    FakeEventSource.instances[0].emit("session_initial", JSON.stringify({
      type: "session_initial", sessionId: "s1", ledgerSeq: 10, running: false,
    }));
    expect(peekParkedSessionStreamLedgerSeq("s1")).toBe(10);
    const observer = new QueryObserver(queryClient, queryOptions);
    const unsubscribe = observer.subscribe(() => {});
    expect(readDetail).toHaveBeenCalledTimes(1);
    const remounted = mount(options);
    try {
      await vi.waitFor(() => {
        expect(queryClient.getQueryData<SessionDetail>(sessionKey)?.messages).toEqual(completed.messages);
      });
      expect(readDetail).toHaveBeenCalledTimes(2);
      expect(queryClient.getQueryData<SessionDetail>(sessionKey)?.provisionalTranscript).toBeFalsy();
      expect(FakeEventSource.instances).toHaveLength(1);
      expect(hookResults.at(-1)?.sessionStreamConnected).toBe(true);
    } finally {
      unmount(remounted);
      unsubscribe();
      queryClient.clear();
    }
  });

  it("drops parked delta and detail projections while no owner is mounted", () => {
    vi.useFakeTimers();
    const { options } = baseOptions({});
    const syncSessionDetailSpy = options.syncSessionDetail as ReturnType<typeof vi.fn>;
    const setActiveTurnLayersBySessionSpy = options.setActiveTurnLayersBySession as ReturnType<typeof vi.fn>;
    const handleSessionDetailNotifierSpy =
      options.desktopConversationNotifierRef.current.handleSessionDetail as ReturnType<typeof vi.fn>;
    const handleAssistantDeltaNotifierSpy =
      options.desktopConversationNotifierRef.current.handleAssistantDelta as ReturnType<typeof vi.fn>;
    const root = mount(options);
    act(() => {
      FakeEventSource.instances[0].open();
    });
    act(() => {
      FakeEventSource.instances[0].emit("session_detail", sessionDetailEvent({ ledgerSeq: 1 }));
      vi.advanceTimersByTime(0);
    });
    expect(syncSessionDetailSpy).toHaveBeenCalledTimes(1);
    unmount(root);

    act(() => {
      FakeEventSource.instances[0].emit("assistant_delta", assistantDeltaEvent({ ledgerSeq: 2 }));
      FakeEventSource.instances[0].emit("session_detail", sessionDetailEvent({ ledgerSeq: 3 }));
      vi.advanceTimersByTime(1_000);
    });
    // Parked frames only record the watermark: no projection, cache write or
    // desktop notification fires while nobody is mounted.
    expect(syncSessionDetailSpy).toHaveBeenCalledTimes(1);
    expect(handleSessionDetailNotifierSpy).toHaveBeenCalledTimes(1);
    expect(handleAssistantDeltaNotifierSpy).toHaveBeenCalledTimes(0);
    expect(setActiveTurnLayersBySessionSpy).not.toHaveBeenCalled();
    expect(peekParkedSessionStreamLedgerSeq("s1")).toBe(3);
  });

  it("keeps the previous session warm while the warm-entry cap allows it", () => {
    vi.useFakeTimers();
    const { options } = baseOptions({});
    const root = mount(options);
    act(() => {
      FakeEventSource.instances[0].open();
    });
    unmount(root);
    expect(FakeEventSource.instances[0].closed).toBe(false);

    const second = baseOptions({ activeSessionId: "s2" });
    const root2 = mount(second.options);
    // One more session still fits under SESSION_STREAM_WARM_MAX_ENTRIES, so the
    // parked stream survives and switching back reuses it.
    expect(FakeEventSource.instances[0].closed).toBe(false);
    expect(FakeEventSource.instances).toHaveLength(2);
    expect(FakeEventSource.instances[1].closed).toBe(false);
    unmount(root2);
  });

  it("applies the current session final assistant delta and final session detail immediately", () => {
    const committedLayers: unknown[] = [];
    const setActiveTurnLayersBySession = vi.fn((updater) => {
      const next = (updater as (current: Record<string, unknown>) => Record<string, unknown>)({});
      committedLayers.push(next["s1"]);
    });
    const { options } = baseOptions({
      setActiveTurnLayersBySession: setActiveTurnLayersBySession as never,
    });
    const syncSessionDetailSpy = options.syncSessionDetail as ReturnType<typeof vi.fn>;
    const root = mount(options);
    act(() => {
      FakeEventSource.instances[0].open();
    });

    act(() => {
      FakeEventSource.instances[0].emit("assistant_delta", assistantDeltaEvent({ done: true, ledgerSeq: 2 }));
      FakeEventSource.instances[0].emit(
        "session_detail",
        sessionDetailEvent({ ledgerSeq: 3, currentPhase: "completed" }),
      );
    });

    // done assistant_delta commits the completed active-turn layer synchronously.
    expect(setActiveTurnLayersBySession).toHaveBeenCalledTimes(1);
    expect(committedLayers[0]).toMatchObject({ sessionId: "s1", turnId: "turn-1", status: "completed" });
    // final (non-busy) session_detail is applied immediately to the UI cache.
    expect(syncSessionDetailSpy).toHaveBeenCalledWith(
      expect.objectContaining({ id: "s1", ledgerSeq: 3, currentPhase: "completed" }),
    );
    unmount(root);
  });

  it("keeps Companion detail projection while its ordinary notification path is disabled", () => {
    const { options } = baseOptions({ ordinarySessionNotificationsEnabled: false });
    const detailNotifier = options.desktopConversationNotifierRef.current.handleSessionDetail as ReturnType<typeof vi.fn>;
    const sync = options.syncSessionDetail as ReturnType<typeof vi.fn>;
    const root = mount(options);
    const stream = FakeEventSource.instances[0];
    act(() => {
      stream.emit("session_detail", sessionDetailEvent({
        ledgerSeq: 40, status: "ready", currentPhase: "ready", terminalReason: "success",
        activeTurnId: "settled", lastTurnTerminalTurnId: "settled",
      }));
    });
    expect(sync).toHaveBeenCalledTimes(1);
    expect(detailNotifier).not.toHaveBeenCalled();
    unmount(root);
  });

  it("rejects a stale detail before notification but still accepts the cached ledger", () => {
    const { options, queryClient } = baseOptions({});
    queryClient.setQueryData(queryKeys.session("s1"), {
      id: "s1",
      ledgerSeq: 40,
      activeTurnId: "turn-1",
      currentPhase: "running",
      messages: [],
    } as SessionDetail);
    const syncSessionDetailSpy = options.syncSessionDetail as ReturnType<typeof vi.fn>;
    const detailNotifier = options.desktopConversationNotifierRef.current.handleSessionDetail as ReturnType<typeof vi.fn>;
    const setLayersSpy = options.setActiveTurnLayersBySession as ReturnType<typeof vi.fn>;
    const root = mount(options);
    const stream = FakeEventSource.instances[0];

    act(() => {
      stream.emit("session_detail", sessionDetailEvent({ ledgerSeq: 19, currentPhase: "completed" }));
    });

    expect(syncSessionDetailSpy).not.toHaveBeenCalled();
    expect(detailNotifier).not.toHaveBeenCalled();
    expect(setLayersSpy).not.toHaveBeenCalled();

    act(() => {
      stream.emit("session_detail", sessionDetailEvent({
        ledgerSeq: 40,
        activeTurnId: "turn-1",
        lastTurnTerminalTurnId: "turn-1",
        terminalReason: "success",
        currentPhase: "completed",
      }));
    });

    expect(syncSessionDetailSpy).toHaveBeenCalledTimes(1);
    expect(syncSessionDetailSpy).toHaveBeenCalledWith(expect.objectContaining({ ledgerSeq: 40 }));
    expect(detailNotifier).toHaveBeenCalledTimes(1);
    unmount(root);
  });

  it("drops queued stale-turn deltas before projection and notification", () => {
    vi.useFakeTimers();
    const { options, queryClient } = baseOptions({});
    const setLayersSpy = options.setActiveTurnLayersBySession as ReturnType<typeof vi.fn>;
    const deltaNotifier = options.desktopConversationNotifierRef.current.handleAssistantDelta as ReturnType<typeof vi.fn>;
    const root = mount(options);
    const stream = FakeEventSource.instances[0];

    act(() => {
      stream.emit("assistant_delta", assistantDeltaEvent({ ledgerSeq: 40, turnId: "turn-1" }));
    });
    expect(deltaNotifier).not.toHaveBeenCalled();

    queryClient.setQueryData(queryKeys.session("s1"), {
      id: "s1",
      ledgerSeq: 41,
      activeTurnId: "turn-2",
      currentPhase: "running",
      messages: [],
    } as SessionDetail);
    act(() => {
      vi.advanceTimersByTime(64);
    });
    expect(setLayersSpy).not.toHaveBeenCalled();
    expect(deltaNotifier).not.toHaveBeenCalled();

    act(() => {
      stream.emit("assistant_delta", assistantDeltaEvent({ ledgerSeq: 42, turnId: "turn-2" }));
      vi.advanceTimersByTime(64);
    });
    expect(setLayersSpy).toHaveBeenCalledTimes(1);
    expect(deltaNotifier).toHaveBeenCalledTimes(1);
    expect(deltaNotifier.mock.calls[0][0]).toMatchObject({ turnId: "turn-2", ledgerSeq: 42 });
    unmount(root);
  });

  it("seeds append-only deltas from the cached authoritative transcript", () => {
    vi.useFakeTimers();
    const { options, queryClient } = baseOptions({});
    queryClient.setQueryData(queryKeys.session("s1"), {
      id: "s1",
      ledgerSeq: 40,
      activeTurnId: "turn-1",
      currentPhase: "running",
      messages: [{
        id: "s1-message-2",
        role: "assistant",
        turnId: "turn-1",
        content: "hello",
        timestamp: "2026-08-09T00:00:00Z",
        metadata: { turnId: "turn-1" },
        turnItems: [assistantTurnItem({ text: "hello" })],
      }],
    } as SessionDetail);
    const deltaNotifier = options.desktopConversationNotifierRef.current.handleAssistantDelta as ReturnType<typeof vi.fn>;
    const root = mount(options);

    act(() => {
      FakeEventSource.instances[0].emit("assistant_delta", JSON.stringify({
        type: "assistant_delta",
        sessionId: "s1",
        turnId: "turn-1",
        ledgerSeq: 41,
        stage: "responding",
        turnItems: [],
        turnItemAppends: [{
          kind: "append",
          itemId: "answer",
          itemType: "agent_message",
          baseLength: 5,
          appendedLength: 6,
          appendedText: " world",
        }],
        updatedAt: "2026-08-09T00:00:01Z",
        done: false,
      }));
      vi.advanceTimersByTime(64);
    });

    expect(deltaNotifier).toHaveBeenCalledTimes(1);
    expect(deltaNotifier.mock.calls[0][0].turnItems[0]).toMatchObject({ text: "hello world" });
    unmount(root);
  });
});

describe("useSessionDetailStream stop intent freeze", () => {
  beforeEach(() => {
    FakeEventSource.reset();
    hookResults = [];
    disposeSessionStreams();
  });

  afterEach(() => {
    disposeSessionStreams();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  function seedStopIntent(queryClient: QueryClient, stopRequested: boolean) {
    queryClient.setQueryData(queryKeys.session("s1"), {
      id: "s1",
      currentPhase: stopRequested ? "stopping" : "running",
      stopRequested,
      stopRequestedAt: stopRequested ? "2026-01-01T00:00:05Z" : "",
      messages: [],
    });
  }

  it("drops assistant deltas while the session stop intent is active", () => {
    vi.useFakeTimers();
    const { options, queryClient } = baseOptions({});
    seedStopIntent(queryClient, true);
    const setActiveTurnLayersBySessionSpy = options.setActiveTurnLayersBySession as ReturnType<typeof vi.fn>;
    const root = mount(options);
    act(() => {
      FakeEventSource.instances[0].open();
    });

    act(() => {
      FakeEventSource.instances[0].emit("assistant_delta", assistantDeltaEvent({ ledgerSeq: 1 }));
      vi.advanceTimersByTime(64);
    });

    expect(setActiveTurnLayersBySessionSpy).not.toHaveBeenCalled();
    unmount(root);
  });

  it("discards queued old edit frames and keeps rejecting them after the new branch is acknowledged", () => {
    vi.useFakeTimers();
    const { options, queryClient } = baseOptions({});
    const original = { id: "s1", ledgerSeq: 10, currentPhase: "ready", messages: [
      { id: "s1-message-1", role: "user", content: "old", metadata: { turnId: "turn-1" } },
      { id: "s1-message-2", role: "assistant", content: "stopped", metadata: { turnId: "turn-1" } },
    ] } as SessionDetail;
    queryClient.setQueryData(queryKeys.session("s1"), original);
    const root = mount(options);
    const setLayer = options.setActiveTurnLayersBySession as ReturnType<typeof vi.fn>;
    const stream = FakeEventSource.instances[0];
    act(() => {
      stream.emit("assistant_delta", assistantDeltaEvent({ ledgerSeq: 10 }));
      queryClient.setQueryData(queryKeys.session("s1"), applyOptimisticEditResubmit(original, {
        messageId: "s1-message-1", content: "edited", clientSubmissionId: "edit-1",
      }));
      vi.advanceTimersByTime(64);
    });
    expect(setLayer).not.toHaveBeenCalled();
    const accepted = mergeSessionDetailMessageWindow(
      queryClient.getQueryData<SessionDetail>(queryKeys.session("s1")),
      { ...original, ledgerSeq: 12, currentPhase: "running", messages: [{
        id: "s1-message-1", role: "user", content: "edited",
        metadata: { clientSubmissionId: "edit-1", turnId: "turn-new" },
      }] },
    );
    queryClient.setQueryData(queryKeys.session("s1"), accepted);
    act(() => {
      stream.emit("assistant_delta", assistantDeltaEvent({ done: true, ledgerSeq: 10 }));
      const next = JSON.parse(assistantDeltaEvent({ done: true, ledgerSeq: 13 }));
      next.turnId = "turn-new";
      next.turnItems[0].turnId = "turn-new";
      stream.emit("assistant_delta", JSON.stringify(next));
    });
    expect(setLayer).toHaveBeenCalledTimes(1);
    expect(setLayer.mock.calls[0][0]({}).s1.turnId).toBe("turn-new");
    unmount(root);
  });

  it("applies assistant deltas again after the stop intent clears", () => {
    vi.useFakeTimers();
    const { options, queryClient } = baseOptions({});
    seedStopIntent(queryClient, true);
    const setActiveTurnLayersBySessionSpy = options.setActiveTurnLayersBySession as ReturnType<typeof vi.fn>;
    const root = mount(options);
    act(() => {
      FakeEventSource.instances[0].open();
    });

    act(() => {
      FakeEventSource.instances[0].emit("assistant_delta", assistantDeltaEvent({ ledgerSeq: 1 }));
      vi.advanceTimersByTime(64);
    });
    expect(setActiveTurnLayersBySessionSpy).not.toHaveBeenCalled();

    seedStopIntent(queryClient, false);
    act(() => {
      FakeEventSource.instances[0].emit("assistant_delta", assistantDeltaEvent({ ledgerSeq: 2 }));
      vi.advanceTimersByTime(64);
    });
    expect(setActiveTurnLayersBySessionSpy).toHaveBeenCalledTimes(1);
    unmount(root);
  });

  it("stamps stream activity only for frames the projection gate applies", () => {
    vi.useFakeTimers();
    const { options } = baseOptions({});
    const activityRef = options.lastStreamActivityAppliedAtRef;
    const root = mount(options);
    act(() => {
      FakeEventSource.instances[0].open();
    });

    // Applied frame stamps activity, keyed by session. The journal watermark
    // jumps between frames by design; only deltaSeq gates continuity.
    act(() => {
      FakeEventSource.instances[0].emit(
        "assistant_delta",
        assistantDeltaEvent({ deltaSeq: 1, ledgerSeq: 30 }),
      );
      vi.advanceTimersByTime(64);
    });
    const appliedStamp = activityRef.current.s1;
    expect(appliedStamp).toBeTypeOf("number");

    // deltaSeq-gap frame is held by the continuity gate: received is not
    // applied, so the no-output baseline must not reset.
    act(() => {
      vi.advanceTimersByTime(1_000);
      FakeEventSource.instances[0].emit(
        "assistant_delta",
        assistantDeltaEvent({ deltaSeq: 9, ledgerSeq: 31 }),
      );
      vi.advanceTimersByTime(64);
    });
    expect(activityRef.current.s1).toBe(appliedStamp);
    unmount(root);
  });
});
