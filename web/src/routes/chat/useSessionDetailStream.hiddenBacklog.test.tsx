// @vitest-environment happy-dom
import React, { act } from "react";
import { QueryClient } from "@tanstack/react-query";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { SessionDetail } from "../../api/types";
import { queryKeys } from "../../api/queryKeys";
import { postBrowserTelemetry } from "../../app/browserTelemetry";
import { disposeSessionStreams } from "./sessionStreamWarmRegistry";
import {
  useSessionDetailStream,
  type UseSessionDetailStreamOptions,
} from "./useSessionDetailStream";

vi.mock("../../app/browserTelemetry", () => ({
  collectBrowserPageSnapshot: () => ({}),
  postBrowserTelemetry: vi.fn(),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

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
    for (const listener of this.listeners.get(type) ?? []) {
      listener({ data });
    }
  }

  open() {
    this.readyState = 1;
    this.onopen?.(new Event("open"));
  }

  close() {
    this.closed = true;
    this.readyState = 2;
  }
}

function Host({ props }: { props: UseSessionDetailStreamOptions }) {
  useSessionDetailStream(props);
  return null;
}

function baseOptions(overrides: Partial<UseSessionDetailStreamOptions> = {}): {
  options: UseSessionDetailStreamOptions;
  queryClient: QueryClient;
} {
  const queryClient = new QueryClient();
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
  return { options, queryClient };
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

function unmount(root: Root) {
  act(() => {
    root.unmount();
  });
  document.body.replaceChildren();
}

function assistantDeltaEvent(input: {
  turnId?: string;
  ledgerSeq: number;
  deltaSeq?: number;
  revision: number;
  text: string;
  stage?: string;
  done?: boolean;
}) {
  const turnId = input.turnId ?? "turn-1";
  const done = input.done ?? false;
  return JSON.stringify({
    type: "assistant_delta",
    sessionId: "s1",
    turnId,
    ledgerSeq: input.ledgerSeq,
    ...(input.deltaSeq === undefined
      ? {}
      : { deltaSeq: input.deltaSeq, deltaSeqFrom: input.deltaSeq }),
    stage: input.stage ?? "responding",
    updatedAt: "2026-08-09T00:00:00Z",
    done,
    turnItems: [{
      id: `answer-r${input.revision}`,
      itemId: "answer",
      version: 3,
      sessionId: "s1",
      turnId,
      type: "agent_message",
      phase: "final_answer",
      text: input.text,
      status: done ? "completed" : "running",
      revision: input.revision,
      sequence: input.revision,
    }],
  });
}

function telemetryEvents(eventCode: string) {
  return vi.mocked(postBrowserTelemetry).mock.calls
    .map(([payload]) => payload)
    .filter((payload) => payload.eventCode === eventCode);
}

type LayerShape = {
  status: string;
  turnItems: Array<{ itemId?: string; text?: string; revision?: number; status?: string }>;
};

describe("useSessionDetailStream hidden backlog bounds", () => {
  beforeEach(() => {
    FakeEventSource.reset();
    disposeSessionStreams();
    vi.mocked(postBrowserTelemetry).mockClear();
  });

  afterEach(() => {
    disposeSessionStreams();
    vi.restoreAllMocks();
    vi.useRealTimers();
    document.body.replaceChildren();
  });

  it("coalesces a hidden-page backlog and applies one bounded commit when visible again", () => {
    vi.useFakeTimers();
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    const { options } = baseOptions();
    const setLayer = options.setActiveTurnLayersBySession as ReturnType<typeof vi.fn>;
    const deltaNotifier = options.desktopConversationNotifierRef.current.handleAssistantDelta as ReturnType<typeof vi.fn>;
    const root = mount(options);
    act(() => {
      FakeEventSource.instances[0].open();
    });
    vi.mocked(postBrowserTelemetry).mockClear();

    const totalFrames = 3000;
    const finalText = "最终答案".repeat(64);
    act(() => {
      for (let index = 0; index < totalFrames; index += 1) {
        FakeEventSource.instances[0].emit("assistant_delta", assistantDeltaEvent({
          ledgerSeq: index + 1,
          deltaSeq: index + 1,
          revision: index + 1,
          text: index === totalFrames - 1 ? finalText : `增量片段 ${index}`,
        }));
      }
    });

    expect(setLayer).not.toHaveBeenCalled();
    const scheduled = telemetryEvents("browser.session_stream.assistant_delta_frame_scheduled");
    expect(scheduled.length).toBeGreaterThan(1);
    for (const event of scheduled) {
      expect(Number(event.fields?.batchSize)).toBeLessThanOrEqual(8);
    }

    visibility.mockReturnValue("visible");
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    act(() => {
      vi.advanceTimersByTime(64);
    });

    expect(setLayer).toHaveBeenCalledTimes(1);
    const layer = setLayer.mock.calls[0]![0]({})["s1"] as LayerShape;
    expect(layer.status).toBe("running");
    const answer = layer.turnItems.find((item) => item.itemId === "answer");
    expect(answer?.text).toBe(finalText);
    expect(answer?.revision).toBe(totalFrames);
    expect(deltaNotifier).toHaveBeenCalledTimes(1);
    const applied = telemetryEvents("browser.session_stream.assistant_delta_applied");
    expect(applied.length).toBeGreaterThanOrEqual(1);
    const fields = applied.at(-1)?.fields ?? {};
    expect(Number(fields.batchSize)).toBeLessThanOrEqual(8);
    expect(Number(fields.pendingBefore)).toBeLessThanOrEqual(8);
    expect(Number(fields.pendingAfter)).toBe(0);
    unmount(root);
  });

  it("bounds a visible but never-draining animation-frame backlog", () => {
    vi.useFakeTimers();
    const { options } = baseOptions();
    const setLayer = options.setActiveTurnLayersBySession as ReturnType<typeof vi.fn>;
    const deltaNotifier = options.desktopConversationNotifierRef.current.handleAssistantDelta as ReturnType<typeof vi.fn>;
    const root = mount(options);
    act(() => {
      FakeEventSource.instances[0].open();
    });
    vi.mocked(postBrowserTelemetry).mockClear();

    const totalFrames = 2000;
    const finalText = "无动画帧积压的最终文本".repeat(32);
    act(() => {
      for (let index = 0; index < totalFrames; index += 1) {
        FakeEventSource.instances[0].emit("assistant_delta", assistantDeltaEvent({
          ledgerSeq: index + 1,
          deltaSeq: index + 1,
          revision: index + 1,
          text: index === totalFrames - 1 ? finalText : `停顿片段 ${index}`,
        }));
      }
    });

    expect(setLayer).not.toHaveBeenCalled();
    const scheduled = telemetryEvents("browser.session_stream.assistant_delta_frame_scheduled");
    expect(scheduled.length).toBeGreaterThan(1);
    for (const event of scheduled) {
      expect(Number(event.fields?.batchSize)).toBeLessThanOrEqual(8);
    }

    act(() => {
      vi.advanceTimersByTime(64);
    });
    expect(setLayer).toHaveBeenCalledTimes(1);
    const layer = setLayer.mock.calls[0]![0]({})["s1"] as LayerShape;
    const answer = layer.turnItems.find((item) => item.itemId === "answer");
    expect(answer?.text).toBe(finalText);
    expect(answer?.revision).toBe(totalFrames);
    expect(deltaNotifier).toHaveBeenCalledTimes(1);
    const applied = telemetryEvents("browser.session_stream.assistant_delta_applied");
    expect(applied.length).toBeGreaterThanOrEqual(1);
    const fields = applied.at(-1)?.fields ?? {};
    expect(Number(fields.batchSize)).toBeLessThanOrEqual(8);
    expect(Number(fields.pendingBefore)).toBeLessThanOrEqual(8);
    expect(Number(fields.pendingAfter)).toBe(0);
    unmount(root);
  });

  it("keeps done terminal deltas immediate and lossless while hidden", () => {
    vi.useFakeTimers();
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    const { options } = baseOptions();
    const setLayer = options.setActiveTurnLayersBySession as ReturnType<typeof vi.fn>;
    const deltaNotifier = options.desktopConversationNotifierRef.current.handleAssistantDelta as ReturnType<typeof vi.fn>;
    const root = mount(options);
    act(() => {
      FakeEventSource.instances[0].open();
    });
    vi.mocked(postBrowserTelemetry).mockClear();

    const totalFrames = 1500;
    const finalText = "终稿完整内容".repeat(48);
    act(() => {
      for (let index = 0; index < totalFrames; index += 1) {
        FakeEventSource.instances[0].emit("assistant_delta", assistantDeltaEvent({
          ledgerSeq: index + 1,
          deltaSeq: index + 1,
          revision: index + 1,
          text: `过程片段 ${index}`,
        }));
      }
      FakeEventSource.instances[0].emit("assistant_delta", assistantDeltaEvent({
        ledgerSeq: totalFrames + 1,
        deltaSeq: totalFrames + 1,
        revision: totalFrames + 1,
        text: finalText,
        stage: "completed",
        done: true,
      }));
    });

    expect(setLayer).toHaveBeenCalledTimes(1);
    const layer = setLayer.mock.calls[0]![0]({})["s1"] as LayerShape;
    expect(layer.status).toBe("completed");
    const answer = layer.turnItems.find((item) => item.itemId === "answer");
    expect(answer?.text).toBe(finalText);
    expect(answer?.revision).toBe(totalFrames + 1);
    expect(deltaNotifier).toHaveBeenCalledTimes(1);
    expect(deltaNotifier.mock.calls[0]![0]).toMatchObject({ done: true, turnId: "turn-1" });
    const applied = telemetryEvents("browser.session_stream.assistant_delta_applied");
    expect(applied.length).toBeGreaterThanOrEqual(1);
    const fields = applied.at(-1)?.fields ?? {};
    expect(fields.reason).toBe("final");
    expect(fields.done).toBe(true);
    expect(Number(fields.batchSize)).toBeLessThanOrEqual(8);
    unmount(root);
  });

  it("still freezes a hidden coalesced backlog when stop intent becomes active", () => {
    vi.useFakeTimers();
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    const { options, queryClient } = baseOptions();
    const setLayer = options.setActiveTurnLayersBySession as ReturnType<typeof vi.fn>;
    const deltaNotifier = options.desktopConversationNotifierRef.current.handleAssistantDelta as ReturnType<typeof vi.fn>;
    const root = mount(options);
    act(() => {
      FakeEventSource.instances[0].open();
    });
    vi.mocked(postBrowserTelemetry).mockClear();

    const totalFrames = 300;
    act(() => {
      for (let index = 0; index < totalFrames; index += 1) {
        FakeEventSource.instances[0].emit("assistant_delta", assistantDeltaEvent({
          ledgerSeq: index + 1,
          deltaSeq: index + 1,
          revision: index + 1,
          text: `停止前片段 ${index}`,
        }));
      }
    });
    queryClient.setQueryData(queryKeys.session("s1"), {
      id: "s1",
      currentPhase: "stopping",
      stopRequested: true,
      stopRequestedAt: "2026-01-01T00:00:05Z",
      messages: [],
    } as SessionDetail);

    visibility.mockReturnValue("visible");
    act(() => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    act(() => {
      vi.advanceTimersByTime(64);
    });

    expect(setLayer).not.toHaveBeenCalled();
    expect(deltaNotifier).not.toHaveBeenCalled();
    const frozen = telemetryEvents("browser.session_stream.stop_intent_frozen_delta");
    expect(frozen).toHaveLength(1);
    expect(frozen[0]?.fields?.droppedCount).toBe(totalFrames);
    unmount(root);
  });
});
