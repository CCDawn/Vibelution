// @vitest-environment happy-dom
import React, { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";

import { queryKeys } from "../../api/queryKeys";
import type { SessionDetail } from "../../api/types";
import type { ActiveTurnLayerState } from "../chatActiveTurnLayer";
import { appendOptimisticUserMessage, mergeSessionDetailMessageWindow } from "../chatSessionState";
import { fetchSessionDetailWindow } from "./chatSessionDetailHelpers";
import { useAcceptedSubmitProjectionReadback } from "./chatSubmitAcceptanceReadback";
import { postSubmitTelemetry } from "./chatSubmitTelemetry";

vi.mock("./chatSessionDetailHelpers", async (importOriginal) => ({
  ...await importOriginal<typeof import("./chatSessionDetailHelpers")>(),
  fetchSessionDetailWindow: vi.fn(),
}));
vi.mock("./chatSubmitTelemetry", () => ({ postSubmitTelemetry: vi.fn() }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const sessionId = "s";
const submissionId = "submit-1";
const turnId = "turn-1";
let root: Root | null = null;
let container: HTMLDivElement | null = null;
let scheduleReadback: ((sessionId: string, clientSubmissionId: string, acceptedTurnId: string) => void) | null = null;
let layers: Record<string, ActiveTurnLayerState> = {};

function Harness({ client }: { client: QueryClient }) {
  const [state, setState] = useState<Record<string, ActiveTurnLayerState>>({});
  layers = state;
  scheduleReadback = useAcceptedSubmitProjectionReadback({
    queryClient: client,
    activeSessionId: sessionId,
    syncSessionDetail: (incoming) => {
      client.setQueryData<SessionDetail>(queryKeys.session(incoming.id), (previous) => (
        mergeSessionDetailMessageWindow(previous, incoming)
      ));
    },
    setActiveTurnLayersBySession: setState,
  });
  return null;
}

afterEach(() => {
  if (root) {
    act(() => root?.unmount());
    root = null;
  }
  container?.remove();
  container = null;
  scheduleReadback = null;
  layers = {};
  vi.useRealTimers();
});

describe("accepted submit projection readback transition", () => {
  it("merges the canonical detail and reconciles the turn layer after the delayed readback", async () => {
    vi.useFakeTimers();
    const client = new QueryClient();
    const base = {
      id: sessionId,
      title: "Session",
      status: "running",
      currentPhase: "running",
      activeTurnId: turnId,
      ledgerSeq: 1,
      updatedAt: "2026-12-18T00:00:00Z",
      messages: [],
      messageWindow: {
        mode: "window",
        totalMessages: 1,
        returnedMessages: 1,
        oldestMessageIndex: 1,
        newestMessageIndex: 1,
        hasEarlier: false,
        hasLater: false,
        nextBeforeMessageIndex: null,
        transcriptScope: "window",
      },
    } as unknown as SessionDetail;
    const withOptimistic = appendOptimisticUserMessage(base, {
      sessionId,
      clientSubmissionId: submissionId,
      content: "hello",
      createdAt: "2026-12-18T00:00:00Z",
    })!;
    client.setQueryData(queryKeys.session(sessionId), withOptimistic);
    const readback = {
      ...base,
      ledgerSeq: 2,
      updatedAt: "2026-12-18T00:00:01Z",
      messages: [
        {
          id: "canonical-user",
          role: "user",
          content: "hello",
          timestamp: "2026-12-18T00:00:01Z",
          metadata: { clientSubmissionId: submissionId, turnId, messageIndex: 1 },
        },
        {
          id: "canonical-assistant",
          role: "assistant",
          content: "running",
          timestamp: "2026-12-18T00:00:01Z",
          turnId,
          status: "running",
          turnItems: [],
        },
      ],
      messageWindow: {
        mode: "window",
        totalMessages: 2,
        returnedMessages: 2,
        oldestMessageIndex: 1,
        newestMessageIndex: 2,
        hasEarlier: false,
        hasLater: false,
        nextBeforeMessageIndex: null,
        transcriptScope: "window",
      },
    } as unknown as SessionDetail;
    vi.mocked(fetchSessionDetailWindow).mockReset().mockResolvedValue(readback);
    vi.mocked(postSubmitTelemetry).mockReset();

    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    act(() => {
      root!.render(<Harness client={client} />);
    });
    act(() => scheduleReadback?.(sessionId, submissionId, turnId));
    expect(fetchSessionDetailWindow).not.toHaveBeenCalled();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(3_000);
    });
    await act(async () => {
      await Promise.resolve();
    });

    expect(fetchSessionDetailWindow).toHaveBeenCalledTimes(1);
    const cached = client.getQueryData<SessionDetail>(queryKeys.session(sessionId));
    expect(cached?.ledgerSeq).toBe(2);
    expect(cached?.messages.map((message) => message.id)).toEqual(["canonical-user", "canonical-assistant"]);
    expect(cached?.messages.filter((message) => (
      message.role === "user" && message.metadata?.clientSubmissionId === submissionId
    ))).toHaveLength(1);
    expect(layers[sessionId]).toMatchObject({
      turnId,
      clientSubmissionId: submissionId,
      status: "pending",
      processStage: "user_submit",
    });
    expect(postSubmitTelemetry).toHaveBeenCalledWith(
      "browser.chat_submit.accepted_projection_readback",
      "One-shot canonical projection readback completed.",
      sessionId,
      expect.objectContaining({ clientSubmissionId: submissionId, result: "canonical_message" }),
      "info",
    );
    client.clear();
  });
});
