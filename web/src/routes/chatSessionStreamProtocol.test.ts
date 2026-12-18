import { describe, expect, it, vi } from "vitest";

import type { SessionStreamEvent, SessionTurnItem } from "../api/types";
import * as chatTurnProtocol from "./chatTurnProtocol";
import {
  canonicalItemCounts,
  createSessionStreamAppendReassembler,
  routeSessionStreamEvent,
  sessionStreamProtocolTelemetryFields,
} from "./chatSessionStreamProtocol";

type AssistantDeltaPayload = Extract<SessionStreamEvent, { type: "assistant_delta" }>;

function raw(payload: unknown) {
  return JSON.stringify(payload);
}

function assistantDelta(patch: Partial<AssistantDeltaPayload> = {}): AssistantDeltaPayload {
  return {
    type: "assistant_delta",
    sessionId: "session-1",
    turnId: "turn-1",
    ledgerSeq: 8,
    stage: "responding",
    content: "",
    thought: "",
    contentDelta: "",
    thoughtDelta: "",
    replaceContent: false,
    replaceThought: false,
    feedbackEvents: [],
    updatedAt: "2026-07-09T08:00:00Z",
    done: false,
    ...patch,
  };
}

describe("chat session stream protocol router", () => {it("rejects mismatched stream event types with a traceable reason", () => {
    const routed = routeSessionStreamEvent({
      activeSessionId: "session-1",
      expectedType: "session_detail",
      rawData: raw(assistantDelta({ contentDelta: "hello" })),
    });

    expect(routed.accepted).toBe(false);
    expect(routed.trace).toMatchObject({
      expectedType: "session_detail",
      actualType: "assistant_delta",
      eventRoute: "rejected",
      rejectReason: "event_type_mismatch",
      sessionId: "session-1",
    });
  });

  it("rejects session mismatches before the route can update UI state", () => {
    const routed = routeSessionStreamEvent({
      activeSessionId: "session-1",
      expectedType: "assistant_delta",
      rawData: raw(assistantDelta({ sessionId: "session-2", contentDelta: "hello" })),
    });

    expect(routed.accepted).toBe(false);
    expect(routed.trace).toMatchObject({
      expectedType: "assistant_delta",
      actualType: "assistant_delta",
      eventRoute: "rejected",
      rejectReason: "session_mismatch",
      sessionId: "session-2",
    });
  });

  it("reports parse failures without throwing from the router", () => {
    const routed = routeSessionStreamEvent({
      activeSessionId: "session-1",
      expectedType: "session_initial",
      rawData: "{not-json",
    });

    expect(routed.accepted).toBe(false);
    expect(routed.trace).toMatchObject({
      expectedType: "session_initial",
      actualType: "unparseable",
      eventRoute: "rejected",
      rejectReason: "parse_error",
      payloadLength: "{not-json".length,
    });
  });
});

describe("resume protocol routes", () => {
  it("routes the stream_resume marker with its journal window", () => {
    const routed = routeSessionStreamEvent({
      activeSessionId: "session-1",
      expectedType: "stream_resume",
      eventId: "12",
      rawData: raw({
        type: "stream_resume",
        sessionId: "session-1",
        resume: "replayed",
        fromSeq: 4,
        toSeq: 12,
        replayedCount: 8,
      }),
    });

    expect(routed.accepted).toBe(true);
    expect(routed.trace).toMatchObject({
      eventRoute: "stream_resume",
      sseEventId: 12,
      ledgerSeq: 12,
    });
  });

  it("routes replayed session_journal_event frames", () => {
    const routed = routeSessionStreamEvent({
      activeSessionId: "session-1",
      expectedType: "session_journal_event",
      eventId: "7",
      rawData: raw({
        type: "session_journal_event",
        sessionId: "session-1",
        seq: 7,
        eventId: "evt-000007",
        turnId: "turn-1",
        eventType: "assistant_item_committed",
        status: "completed",
        timestamp: "2026-10-01T00:00:07Z",
        payload: { n: 7 },
      }),
    });

    expect(routed.accepted).toBe(true);
    expect(routed.trace).toMatchObject({
      eventRoute: "session_journal_event",
      sseEventId: 7,
      ledgerSeq: 7,
    });
    const telemetry = sessionStreamProtocolTelemetryFields(routed.trace);
    expect(telemetry.streamSseEventId).toBe(7);
  });
});

describe("session stream protocol trace cost", () => {
  const base = { version: 3 as const, sessionId: "session-1", turnId: "turn-1" };

  it("routes large assistant_delta payloads without projecting full text", () => {
    const hugeThought = "思考链".repeat(160_000);
    const turnItems: SessionTurnItem[] = [
      { ...base, id: "answer-r1", itemId: "answer", type: "agent_message", phase: "final_answer", text: "旧", status: "running", revision: 1, sequence: 2 },
      { ...base, id: "answer-r2", itemId: "answer", type: "agent_message", phase: "final_answer", text: "新", status: "running", revision: 2, sequence: 2 },
      { ...base, id: "commentary", itemId: "commentary", type: "agent_message", phase: "commentary", text: "过程", status: "running", revision: 1, sequence: 3 },
      { ...base, id: "tool", itemId: "tool", type: "tool_call", callId: "call-1", toolName: "read_file", status: "running", revision: 1, sequence: 4 },
      { ...base, id: "error", itemId: "error", type: "error", text: "失败", status: "failed", terminal: true, revision: 1, sequence: 5 },
      { ...base, id: "thought", itemId: "thought", type: "reasoning", text: hugeThought, status: "running", revision: 1, sequence: 1 },
    ];
    const trimSpy = vi.spyOn(String.prototype, "trim");
    try {
      const routed = routeSessionStreamEvent({
        activeSessionId: "session-1",
        expectedType: "assistant_delta",
        rawData: raw(assistantDelta({ turnItems })),
      });

      expect(routed.accepted).toBe(true);
      expect(trimSpy.mock.calls.some(([value]) => value === hugeThought)).toBe(false);
      expect(routed.trace.turnItemCount).toBe(turnItems.length);
      expect(routed.trace.turnRenderProtocol).toBe("turn_items");
      expect(trimSpy.mock.calls.some(([value]) => value === hugeThought)).toBe(false);

      const telemetry = sessionStreamProtocolTelemetryFields(routed.trace);
      expect(telemetry).toMatchObject({
        streamTurnItemCount: turnItems.length,
        streamFinalAnswerItemCount: 1,
        streamCommentaryItemCount: 1,
        streamToolItemCount: 1,
        streamTerminalErrorItemCount: 1,
        turnRenderProtocol: "turn_items",
      });
      expect(trimSpy.mock.calls.some(([value]) => value === hugeThought)).toBe(false);
    } finally {
      trimSpy.mockRestore();
    }
  });

  it("defers trace item counts and protocol resolution until fields are read", () => {
    const consolidateSpy = vi.spyOn(chatTurnProtocol, "consolidateSessionTurnItemsV2");
    const protocolSpy = vi.spyOn(chatTurnProtocol, "resolveAssistantTurnRenderProtocol");
    try {
      const routed = routeSessionStreamEvent({
        activeSessionId: "session-1",
        expectedType: "assistant_delta",
        rawData: raw(assistantDelta({
          turnItems: [
            { ...base, id: "answer-r1", itemId: "answer", type: "agent_message", phase: "final_answer", text: "完成", status: "running", revision: 1, sequence: 1 },
          ],
        })),
      });

      expect(routed.accepted).toBe(true);
      expect(consolidateSpy).not.toHaveBeenCalled();
      expect(protocolSpy).not.toHaveBeenCalled();
      expect(routed.trace.turnItemCount).toBe(1);
      expect(routed.trace.itemId).toBe("answer");
      expect(consolidateSpy).not.toHaveBeenCalled();
      expect(protocolSpy).not.toHaveBeenCalled();

      expect(routed.trace.finalAnswerItemCount).toBe(1);
      expect(consolidateSpy).toHaveBeenCalledTimes(1);
      expect(routed.trace.turnRenderProtocol).toBe("turn_items");
      expect(protocolSpy).toHaveBeenCalledTimes(1);
    } finally {
      consolidateSpy.mockRestore();
      protocolSpy.mockRestore();
    }
  });

  it("keeps canonical item counts aligned with renderable v3 items", () => {
    expect(canonicalItemCounts(undefined)).toEqual({
      finalAnswerItemCount: 0,
      commentaryItemCount: 0,
      toolItemCount: 0,
      terminalErrorItemCount: 0,
    });
    const items: SessionTurnItem[] = [
      { ...base, id: "a", itemId: "a", type: "agent_message", phase: "final_answer", text: "x", status: "running", revision: 1, sequence: 1 },
      { ...base, id: "a2", itemId: "a", type: "agent_message", phase: "final_answer", text: "y", status: "running", revision: 2, sequence: 1 },
      { ...base, id: "invalid", itemId: "invalid", type: "error", status: "failed", terminal: true, revision: 1, sequence: 1, version: 2 as unknown as 3 },
    ];
    expect(canonicalItemCounts(items)).toEqual({
      finalAnswerItemCount: 1,
      commentaryItemCount: 0,
      toolItemCount: 0,
      terminalErrorItemCount: 0,
    });
  });
});

describe("session stream append reassembler", () => {
  type AppendEntry = NonNullable<AssistantDeltaPayload["turnItemAppends"]>[number];

  function appendEntry(patch: Partial<AppendEntry>): AppendEntry {
    return {
      kind: "append",
      itemId: "answer",
      itemType: "agent_message",
      baseLength: 5,
      appendedLength: 6,
      appendedText: " world",
      ...patch,
    };
  }

  function messageItem(text: string, itemId = "answer") {
    return {
      version: 3 as const,
      id: itemId,
      itemId,
      sessionId: "session-1",
      turnId: "turn-1",
      type: "agent_message" as const,
      status: "running" as const,
      phase: "final_answer" as const,
      revision: 1,
      sequence: 1,
      text,
    };
  }

  it("splices append fragments onto the cached full row into a legacy-shaped frame", () => {
    const reassembler = createSessionStreamAppendReassembler();
    const seeded = reassembler.expand({
      type: "assistant_delta",
      sessionId: "session-1",
      turnId: "turn-1",
      ledgerSeq: 8,
      stage: "responding",
      turnItems: [messageItem("hello")],
      updatedAt: "2026-07-09T08:00:00Z",
      done: false,
    });
    expect(seeded.gaps).toEqual([]);

    const expanded = reassembler.expand({
      type: "assistant_delta",
      sessionId: "session-1",
      turnId: "turn-1",
      ledgerSeq: 9,
      stage: "responding",
      turnItems: [],
      turnItemAppends: [appendEntry({})],
      updatedAt: "2026-07-09T08:00:01Z",
      done: false,
    });

    expect(expanded.gaps).toEqual([]);
    expect(expanded.payload.turnItemAppends).toBeUndefined();
    expect(expanded.payload.turnItems).toHaveLength(1);
    expect((expanded.payload.turnItems[0] as { text: string }).text).toBe("hello world");
  });

  it("rebases append fragments from an authoritative detail baseline", () => {
    const reassembler = createSessionStreamAppendReassembler();
    reassembler.rebase("session-1", "turn-1", [messageItem("hello")]);

    const expanded = reassembler.expand({
      type: "assistant_delta",
      sessionId: "session-1",
      turnId: "turn-1",
      ledgerSeq: 9,
      stage: "responding",
      turnItems: [],
      turnItemAppends: [appendEntry({})],
      updatedAt: "2026-07-09T08:00:01Z",
      done: false,
    });

    expect(expanded.gaps).toEqual([]);
    expect((expanded.payload.turnItems[0] as { text: string }).text).toBe("hello world");
  });

  it("keeps decoded pending progress through a lagging same-turn detail rebase", () => {
    const decoder = createSessionStreamAppendReassembler();
    const event = {
      type: "assistant_delta" as const, sessionId: "session-1", turnId: "turn-1", ledgerSeq: 9,
      stage: "responding", turnItems: [], updatedAt: "2026-07-09T08:00:01Z", done: false,
      turnItemAppends: [appendEntry({ baseLength: 3, appendedLength: 1, appendedText: "d" })],
    };
    decoder.rebase("session-1", "turn-1", [messageItem("abc")]);
    expect(decoder.expand(event).payload.turnItems[0]).toMatchObject({ text: "abcd" });
    decoder.rebase("session-1", "turn-1", [messageItem("abc")], true);
    const next = decoder.expand({
      ...event, turnItemAppends: [appendEntry({ baseLength: 4, appendedLength: 1, appendedText: "e" })],
    });
    expect(next.gaps).toEqual([]);
    expect(next.payload.turnItems[0]).toMatchObject({ text: "abcde" });
  });

  it("uses newer detail revisions and resets pending cache on turn change or a real gap", () => {
    const decoder = createSessionStreamAppendReassembler();
    const event = {
      type: "assistant_delta" as const, sessionId: "session-1", turnId: "turn-1", ledgerSeq: 9,
      stage: "responding", turnItems: [], updatedAt: "2026-07-09T08:00:01Z", done: false,
      turnItemAppends: [appendEntry({ baseLength: 3, appendedLength: 1, appendedText: "d" })],
    };
    decoder.rebase("session-1", "turn-1", [messageItem("abc")]);
    decoder.expand(event);
    decoder.rebase("session-1", "turn-1", [{ ...messageItem("rewrite"), revision: 2 }], true);
    const afterRewrite = decoder.expand({
      ...event, turnItemAppends: [appendEntry({ baseLength: 7, appendedLength: 1, appendedText: "!" })],
    });
    expect(afterRewrite.gaps).toEqual([]);
    expect(afterRewrite.payload.turnItems[0]).toMatchObject({ text: "rewrite!", revision: 2 });
    expect(decoder.expand(event).gaps[0]?.reason).toBe("length_mismatch");
    decoder.rebase("session-1", "turn-1", [messageItem("abc")], true);
    expect(decoder.expand(event).payload.turnItems[0]).toMatchObject({ text: "abcd" });
    decoder.rebase("session-1", "turn-2", [], true);
    const otherTurn = decoder.expand({ ...event, turnId: "turn-2" });
    expect(otherTurn.gaps[0]?.reason).toBe("unknown_item");
  });

  it("uses rewritten or settled detail and isolates sessions even with the same turn id", () => {
    const decoder = createSessionStreamAppendReassembler();
    const event = {
      type: "assistant_delta" as const, sessionId: "session-1", turnId: "turn-1", ledgerSeq: 9,
      stage: "responding", turnItems: [], updatedAt: "2026-07-09T08:00:01Z", done: false,
      turnItemAppends: [appendEntry({ baseLength: 3, appendedLength: 1, appendedText: "d" })],
    };
    decoder.rebase("session-1", "turn-1", [messageItem("abc")]);
    decoder.expand(event);
    decoder.rebase("session-1", "turn-1", [messageItem("xyz")], true);
    expect(decoder.expand(event).payload.turnItems[0]).toMatchObject({ text: "xyzd" });
    decoder.rebase("session-1", "turn-1", [messageItem("abc")]);
    expect(decoder.expand(event).payload.turnItems[0]).toMatchObject({ text: "abcd" });
    decoder.rebase("session-2", "turn-1", [], true);
    expect(decoder.expand({ ...event, sessionId: "session-2" }).gaps[0]?.reason).toBe("unknown_item");
  });

  it("retains a pending new item missing from an older same-turn detail", () => {
    const decoder = createSessionStreamAppendReassembler();
    const event = {
      type: "assistant_delta" as const, sessionId: "session-1", turnId: "turn-1", ledgerSeq: 9,
      stage: "responding", turnItems: [messageItem("abc")], updatedAt: "2026-07-09T08:00:01Z", done: false,
    };
    decoder.expand(event);
    decoder.rebase("session-1", "turn-1", [], true);
    const expanded = decoder.expand({
      ...event, turnItems: [],
      turnItemAppends: [appendEntry({ baseLength: 3, appendedLength: 1, appendedText: "d" })],
    });
    expect(expanded.gaps).toEqual([]);
    expect(expanded.payload.turnItems[0]).toMatchObject({ text: "abcd" });
  });

  it("reports a gap instead of guessing when the itemId is unknown", () => {
    const reassembler = createSessionStreamAppendReassembler();
    const expanded = reassembler.expand({
      type: "assistant_delta",
      sessionId: "session-1",
      turnId: "turn-1",
      ledgerSeq: 9,
      stage: "responding",
      turnItems: [],
      turnItemAppends: [appendEntry({ itemId: "never-seen" })],
      updatedAt: "2026-07-09T08:00:01Z",
      done: false,
    });

    expect(expanded.gaps).toEqual([
      { itemId: "never-seen", baseLength: 5, reason: "unknown_item" },
    ]);
    // Nothing partial is applied: the payload comes back untouched.
    expect(expanded.payload.turnItemAppends).toHaveLength(1);
  });

  it("reports a length mismatch when the cached text diverges from baseLength", () => {
    const reassembler = createSessionStreamAppendReassembler();
    reassembler.expand({
      type: "assistant_delta",
      sessionId: "session-1",
      turnId: "turn-1",
      ledgerSeq: 8,
      stage: "responding",
      turnItems: [messageItem("stale")],
      updatedAt: "2026-07-09T08:00:00Z",
      done: false,
    });

    const expanded = reassembler.expand({
      type: "assistant_delta",
      sessionId: "session-1",
      turnId: "turn-1",
      ledgerSeq: 9,
      stage: "responding",
      turnItems: [],
      turnItemAppends: [appendEntry({ baseLength: 4 })],
      updatedAt: "2026-07-09T08:00:01Z",
      done: false,
    });

    expect(expanded.gaps).toEqual([
      { itemId: "answer", baseLength: 4, reason: "length_mismatch" },
    ]);
  });

  it("reseeds the cache when the turn changes so appends restart clean", () => {
    const reassembler = createSessionStreamAppendReassembler();
    reassembler.expand({
      type: "assistant_delta",
      sessionId: "session-1",
      turnId: "turn-1",
      ledgerSeq: 8,
      stage: "responding",
      turnItems: [messageItem("hello")],
      updatedAt: "2026-07-09T08:00:00Z",
      done: false,
    });

    const nextTurn = reassembler.expand({
      type: "assistant_delta",
      sessionId: "session-1",
      turnId: "turn-2",
      ledgerSeq: 20,
      stage: "responding",
      turnItems: [messageItem("new turn body", "answer-2")],
      turnItemAppends: [appendEntry({ itemId: "answer" })],
      updatedAt: "2026-07-09T08:01:00Z",
      done: false,
    });

    // The previous turn's item no longer exists in the new turn's cache.
    expect(nextTurn.gaps).toEqual([
      { itemId: "answer", baseLength: 5, reason: "unknown_item" },
    ]);
  });

  it("lets full rows in the same frame win over redundant appends", () => {
    const reassembler = createSessionStreamAppendReassembler();
    reassembler.expand({
      type: "assistant_delta",
      sessionId: "session-1",
      turnId: "turn-1",
      ledgerSeq: 8,
      stage: "responding",
      turnItems: [messageItem("hello")],
      updatedAt: "2026-07-09T08:00:00Z",
      done: false,
    });

    const expanded = reassembler.expand({
      type: "assistant_delta",
      sessionId: "session-1",
      turnId: "turn-1",
      ledgerSeq: 9,
      stage: "responding",
      turnItems: [messageItem("hello world fresh")],
      turnItemAppends: [appendEntry({})],
      updatedAt: "2026-07-09T08:00:01Z",
      done: false,
    });

    // The same-frame full row already covers the item: the stale fragment is
    // skipped silently instead of surfacing a false gap.
    expect(expanded.gaps).toEqual([]);
    const texts = expanded.payload.turnItems.map((item) => (item as { text: string }).text);
    expect(texts).toEqual(["hello world fresh"]);
  });
});
