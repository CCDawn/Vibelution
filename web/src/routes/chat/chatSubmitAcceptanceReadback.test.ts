import { QueryClient } from "@tanstack/react-query";
import { createLauncherAssistantStream } from "../desktopPet/launcherAssistantStream";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { AssistantConversationTurn, SessionDetail } from "../../api/types";
import { createOptimisticActiveTurnLayer, mergeAssistantDeltaIntoActiveTurnLayer } from "../chatActiveTurnLayer";
import {
  isCurrentRunningSessionTurn,
  readbackSubmitAcceptance,
  reconcileAcceptedSubmitActiveTurnLayer,
} from "./chatSubmitAcceptanceReadback";
import { acceptSessionSubmit, beginSessionSubmit, mergeSessionSubmitDetail } from "./sessionSubmitProjection";

const key = ["launcher-assistant", "detail", "s"];
const native = (ledgerSeq = 2): SessionDetail => ({ id: "s", ledgerSeq, messages: [{ id: "native", role: "user", content: "hello",
  timestamp: "", metadata: { clientSubmissionId: "request-1", turnId: "turn-1", messageIndex: 1 } }] } as SessionDetail);
afterEach(() => vi.useRealTimers());

describe("shared submit layer factory compatibility", () => {
  it("binds the Launcher Assistant factory sentinel when its acknowledgement arrives first", () => {
    const stream = createLauncherAssistantStream("assistant-session");
    expect(stream.beginSubmission("assistant-request")?.turnId).toBe("optimistic");
    expect(stream.acceptSubmission("assistant-request", "assistant-turn")).toMatchObject({
      turnId: "assistant-turn", clientSubmissionId: "assistant-request", processStage: "user_submit",
    });
  });

  it("clears the matching Launcher Assistant optimistic layer for a queued acknowledgement", () => {
    const stream = createLauncherAssistantStream("assistant-session");
    stream.beginSubmission("assistant-request");
    expect(stream.acceptSubmission("assistant-request", "queued-turn", true)).toBeUndefined();
  });
});

describe("delayed ordinary session submit acknowledgement", () => {
  const submission = { sessionId: "s", clientSubmissionId: "request-2", content: "next prompt" };
  const receipt = { turnId: "accepted-turn" };
  const stoppedDetail = {
    ...native(),
    status: "stopped",
    currentPhase: "stopped",
    lastTurnTerminalTurnId: "turn-1",
    terminalReason: "stopped",
  };
  const recoveredAssistant = (turnId: string, messageIndex: number): AssistantConversationTurn => ({
    id: `s-message-${messageIndex}`,
    role: "assistant",
    turnId,
    status: "completed",
    timestamp: "2024-01-01T00:00:00Z",
    turnItems: [],
    metadata: { messageIndex, interrupted: true },
  });
  const optimisticLayer = createOptimisticActiveTurnLayer({
    ...submission,
    turnId: "optimistic-submit-s",
    accepted: false,
  })!;
  const reconcile = (detail: SessionDetail | undefined, current = { s: optimisticLayer }, queued = false) => (
    reconcileAcceptedSubmitActiveTurnLayer(current, {
      sessionId: submission.sessionId,
      clientSubmissionId: submission.clientSubmissionId,
      turnId: queued ? "" : receipt.turnId,
      queued,
      detail,
      updatedAt: optimisticLayer.updatedAt,
    })
  );
  const isAcknowledgedTurnCurrent = (detail: SessionDetail | undefined) => (
    isCurrentRunningSessionTurn(detail, submission.sessionId, receipt.turnId, submission.clientSubmissionId)
  );

  it.each(["", "turn-1"])("binds the new turn when detail still describes the preceding stop (owner '%s')", (activeTurnId) => {
    const stopped = { ...stoppedDetail, activeTurnId };
    const pending = beginSessionSubmit(stopped, submission)!;
    // The previous stop snapshot arrives after optimistic paint, while the POST is outstanding.
    const cached = { ...stopped, messages: pending.messages };
    const acceptedDetail = acceptSessionSubmit(cached, submission, receipt);

    expect(isAcknowledgedTurnCurrent(acceptedDetail)).toBe(true);
    expect(isCurrentRunningSessionTurn(acceptedDetail, "s", receipt.turnId)).toBe(false);
    expect(reconcile(acceptedDetail).s).toMatchObject({
      turnId: receipt.turnId,
      clientSubmissionId: submission.clientSubmissionId,
      status: "pending",
      processStage: "user_submit",
    });
  });

  it("uses the preceding recovered turn's canonical assistant row when its user seed is hidden", () => {
    const stopped = {
      ...stoppedDetail,
      lastTurnTerminalTurnId: "recovered-turn",
      messages: [...stoppedDetail.messages, recoveredAssistant("recovered-turn", 3)],
    };
    const painted = beginSessionSubmit(stopped, submission)!;
    const acceptedDetail = acceptSessionSubmit({ ...stopped, messages: painted.messages }, submission, receipt);

    expect(isAcknowledgedTurnCurrent(acceptedDetail)).toBe(true);
    expect(reconcile(acceptedDetail).s?.turnId).toBe(receipt.turnId);
  });

  it("cannot use a live overlay as journal evidence for the preceding recovered turn", () => {
    const overlay = recoveredAssistant("recovered-turn", 1);
    const stopped = {
      ...stoppedDetail,
      lastTurnTerminalTurnId: overlay.turnId,
      messages: [...stoppedDetail.messages, { ...overlay, metadata: { ...overlay.metadata, kind: "session_live_overlay" } }],
    };
    const painted = beginSessionSubmit(stopped, submission)!;
    const acceptedDetail = acceptSessionSubmit({ ...stopped, messages: painted.messages }, submission, receipt);

    expect(isAcknowledgedTurnCurrent(acceptedDetail)).toBe(false);
    expect(reconcile(acceptedDetail).s).toBeUndefined();
  });

  it("does not restore execution when the accepted turn already stopped", () => {
    const stopped = { ...stoppedDetail, lastTurnTerminalTurnId: receipt.turnId };
    const painted = beginSessionSubmit(stoppedDetail, submission)!;
    const acceptedDetail = acceptSessionSubmit({ ...stopped, messages: painted.messages }, submission, receipt);

    expect(isAcknowledgedTurnCurrent(acceptedDetail)).toBe(false);
    expect(reconcile(acceptedDetail).s).toBeUndefined();
  });

  it("does not replace the owner when a later turn has already started", () => {
    const painted = beginSessionSubmit(stoppedDetail, submission)!;
    const laterDetail = { ...painted, activeTurnId: "later-turn", ledgerSeq: 5 };
    const acceptedDetail = acceptSessionSubmit(laterDetail, submission, receipt);
    const current = { s: { ...optimisticLayer, turnId: "later-turn", clientSubmissionId: "request-3", ledgerSeq: 5 } };

    expect(isAcknowledgedTurnCurrent(acceptedDetail)).toBe(false);
    expect(reconcile(acceptedDetail).s).toBeUndefined();
    expect(reconcile(acceptedDetail, current)).toBe(current);
  });

  it("keeps streamed output on the later turn even when it inherits the first submission ID", () => {
    const painted = beginSessionSubmit(stoppedDetail, submission)!;
    const acceptedDetail = acceptSessionSubmit({ ...stoppedDetail, messages: painted.messages }, submission, receipt);
    const laterLayer = mergeAssistantDeltaIntoActiveTurnLayer(optimisticLayer, {
      type: "assistant_delta",
      sessionId: submission.sessionId,
      turnId: "later-turn",
      ledgerSeq: 5,
      stage: "answering",
      updatedAt: "2026-10-12T00:00:03.000Z",
      done: false,
      turnItems: [{
        id: "later-answer", itemId: "later-answer", version: 3,
        sessionId: submission.sessionId, turnId: "later-turn", type: "agent_message",
        phase: "answering", status: "running", revision: 1, sequence: 1, text: "Later output",
      }],
    })!;
    const current = { s: laterLayer };

    expect(laterLayer.clientSubmissionId).toBe(submission.clientSubmissionId);
    expect(laterLayer.turnItems).toHaveLength(1);
    expect(reconcile(acceptedDetail, current)).toBe(current);
    expect(reconcile(acceptedDetail, current, true)).toBe(current);
  });

  it("does not restore execution when a later turn has stopped and released ownership", () => {
    const painted = beginSessionSubmit(stoppedDetail, submission)!;
    const laterDetail: SessionDetail = {
      ...stoppedDetail,
      activeTurnId: "",
      lastTurnTerminalTurnId: "later-turn",
      ledgerSeq: 6,
      messages: [...painted.messages, {
        id: "later-user",
        role: "user",
        content: "later prompt",
        timestamp: "",
        metadata: { clientSubmissionId: "request-3", turnId: "later-turn", messageIndex: 4 },
      }],
    };
    const acceptedDetail = acceptSessionSubmit(laterDetail, submission, receipt);

    expect(isAcknowledgedTurnCurrent(acceptedDetail)).toBe(false);
    expect(reconcile(acceptedDetail).s).toBeUndefined();
  });

  it("does not restore execution ahead of a later recovered turn whose user seed is hidden", () => {
    const painted = beginSessionSubmit(stoppedDetail, submission)!;
    const laterDetail = {
      ...stoppedDetail,
      activeTurnId: "",
      lastTurnTerminalTurnId: "later-recovered-turn",
      ledgerSeq: 6,
      messages: [...painted.messages, recoveredAssistant("later-recovered-turn", 4)],
    };
    const acceptedDetail = acceptSessionSubmit(laterDetail, submission, receipt);

    expect(isAcknowledgedTurnCurrent(acceptedDetail)).toBe(false);
    expect(reconcile(acceptedDetail).s).toBeUndefined();
  });
});

describe("submit acceptance with a role-scoped transport", () => {
  it("ignores optimistic paint as admission and reads through the injected key/reader", async () => {
    const client = new QueryClient();
    client.setQueryData(key, beginSessionSubmit({ id: "s", messages: [] } as unknown as SessionDetail,
      { sessionId: "s", clientSubmissionId: "request-1", content: "hello" }));
    const readDetail = vi.fn(async () => native());
    expect(await readbackSubmitAcceptance(client, "s", "request-1", { detailQueryKey: () => key, readDetail, mergeDetail: mergeSessionSubmitDetail }))
      .toEqual({ evidence: "canonical_message", status: "readback_confirmed" });
    expect(readDetail).toHaveBeenCalledTimes(1);
    expect(client.getQueryData<SessionDetail>(key)?.messages.map(row => row.id)).toEqual(["native"]);
    expect(client.getQueryData(["session", "s"])).toBeUndefined();
    client.clear();
  });

  it("rejects foreign session responses without writing either cache", async () => {
    const client = new QueryClient();
    const result = await readbackSubmitAcceptance(client, "s", "request-1", {
      detailQueryKey: () => key, readDetail: async () => ({ ...native(), id: "foreign" }),
    });
    expect(result.status).toBe("not_found"); expect(client.getQueryData(key)).toBeUndefined(); client.clear();
  });

  it("bounds an uninterruptible IPC read and never applies its late result", async () => {
    vi.useFakeTimers();
    const client = new QueryClient();
    let finish!: (value: SessionDetail) => void;
    const result = readbackSubmitAcceptance(client, "s", "request-1", {
      detailQueryKey: () => key, readDetail: () => new Promise(resolve => { finish = resolve; }),
    });
    await vi.advanceTimersByTimeAsync(3000);
    expect(await result).toEqual({ evidence: null, status: "readback_failed" });
    finish(native()); await Promise.resolve();
    expect(client.getQueryData(key)).toBeUndefined(); client.clear();
  });
});
