import { describe, expect, it } from "vitest";

import type { SessionStreamEvent } from "../api/types";
import { createAssistantDeltaSeqGate } from "./chatStreamProjectionGate";
import {
  createSessionAssistantDeltaScheduler,
  resolveSessionAssistantDeltaDrainLimit,
  sessionAssistantDeltaApplyIsSlow,
} from "./sessionAssistantDeltaScheduler";

type AssistantDelta = Extract<SessionStreamEvent, { type: "assistant_delta" }>;

type StreamDeltaOptions = {
  turnId?: string;
  ledgerSeq?: number;
  deltaSeq?: number;
  deltaSeqFrom?: number;
  stage?: string;
  text?: string;
  thought?: string;
  revision?: number;
  done?: boolean;
  updatedAt?: string;
};

function streamDelta(options: StreamDeltaOptions = {}): AssistantDelta {
  const turnId = options.turnId ?? "turn-1";
  const revision = options.revision ?? 1;
  const done = options.done ?? false;
  const answer = {
    id: `answer-r${revision}`,
    itemId: "answer",
    version: 3,
    sessionId: "session-1",
    turnId,
    type: "agent_message",
    phase: "final_answer",
    text: options.text ?? "完成。",
    status: done ? "completed" : "running",
    revision,
    sequence: revision,
  };
  const turnItems: AssistantDelta["turnItems"] = [answer];
  if (options.thought !== undefined) {
    turnItems.push({
      id: `thought-r${revision}`,
      itemId: "thought",
      version: 3,
      sessionId: "session-1",
      turnId,
      type: "reasoning",
      text: options.thought,
      status: "running",
      revision,
      sequence: revision,
    } as unknown as AssistantDelta["turnItems"][number]);
  }
  return {
    type: "assistant_delta",
    sessionId: "session-1",
    turnId,
    ledgerSeq: options.ledgerSeq ?? revision,
    ...(options.deltaSeq === undefined
      ? {}
      : { deltaSeq: options.deltaSeq, deltaSeqFrom: options.deltaSeqFrom ?? options.deltaSeq }),
    stage: options.stage ?? "responding",
    updatedAt: options.updatedAt ?? "2026-08-09T00:00:00Z",
    done,
    turnItems,
  };
}

function delta(done = false): AssistantDelta {
  return {
    type: "assistant_delta",
    sessionId: "session-1",
    turnId: "turn-1",
    ledgerSeq: 1,
    stage: "responding",
    updatedAt: "2026-08-09T00:00:00Z",
    done,
    turnItems: [{
      id: "answer-r1", itemId: "answer", version: 3, sessionId: "session-1", turnId: "turn-1",
      type: "agent_message", phase: "final_answer", text: "完成。", status: done ? "completed" : "running", revision: 1, sequence: 1,
    }],
  };
}

describe("sessionAssistantDeltaScheduler canonical payload", () => {
  it("drains turnItems and reports canonical text length", () => {
    const scheduler = createSessionAssistantDeltaScheduler({ nowMs: () => 100 });
    scheduler.enqueue(delta(), 120);
    const result = scheduler.drain("frame", { frameScheduledAtMs: 90 });
    expect(result.entries).toHaveLength(1);
    expect(result.telemetry.contentDeltaLength).toBe(3);
    expect(result.entries[0]?.payload).not.toHaveProperty("contentDelta");
  });

  it("treats incomplete live text revisions as zero-length telemetry", () => {
    const scheduler = createSessionAssistantDeltaScheduler({ nowMs: () => 100 });
    const incomplete: AssistantDelta = {
      ...delta(),
      turnItems: [
        {
          ...delta().turnItems[0],
          text: undefined as unknown as string,
        },
        {
          id: "thought-r1", itemId: "thought", version: 3, sessionId: "session-1", turnId: "turn-1",
          type: "reasoning", text: undefined as unknown as string, status: "running", revision: 1, sequence: 2,
        },
      ],
    };

    scheduler.enqueue(incomplete, 120);
    const result = scheduler.drain("frame", { frameScheduledAtMs: 90 });

    expect(result.telemetry.contentDeltaLength).toBe(0);
    expect(result.telemetry.thoughtDeltaLength).toBe(0);
  });

  it("throttles streaming deltas to one per smooth frame drain", () => {
    const scheduler = createSessionAssistantDeltaScheduler({ nowMs: () => 100 });
    scheduler.enqueue(delta(), 10);
    scheduler.enqueue(delta(), 10);

    const first = scheduler.drain("frame", { frameScheduledAtMs: 90 });
    expect(first.mode).toBe("smooth");
    expect(first.entries).toHaveLength(1);
    expect(first.shouldContinue).toBe(true);
    expect(scheduler.pendingCount).toBe(1);

    const second = scheduler.drain("frame", { frameScheduledAtMs: 110 });
    expect(second.entries).toHaveLength(1);
    expect(second.shouldContinue).toBe(false);
    expect(scheduler.pendingCount).toBe(0);
  });

  it("cancel discards pending deltas so cleanup stops further applies", () => {
    const scheduler = createSessionAssistantDeltaScheduler({ nowMs: () => 100 });
    scheduler.enqueue(delta(), 10);
    scheduler.enqueue(delta(), 10);
    expect(scheduler.pendingCount).toBe(2);

    scheduler.cancel();

    expect(scheduler.pendingCount).toBe(0);
    const afterCancel = scheduler.drain("final");
    expect(afterCancel.entries).toHaveLength(0);
    expect(afterCancel.pendingBefore).toBe(0);
  });
});

describe("sessionAssistantDeltaScheduler bounded hidden backlog", () => {
  it("bounds pending entries when frames stop draining", () => {
    const scheduler = createSessionAssistantDeltaScheduler({ nowMs: () => 100 });
    const tailText = "尾部完整文本".repeat(32);
    for (let index = 0; index < 3000; index += 1) {
      scheduler.enqueue(streamDelta({
        ledgerSeq: index + 1,
        deltaSeq: index + 1,
        revision: index + 1,
        text: index === 2999 ? tailText : `片段${index}`,
      }), 256);
    }

    expect(scheduler.pendingCount).toBeLessThanOrEqual(8);
    expect(scheduler.pendingFrameCount).toBe(3000);
    const drained = scheduler.drain("final");
    expect(drained.entries).toHaveLength(1);
    expect(drained.entries[0]?.payload.turnItems[0]).toMatchObject({ revision: 3000, text: tailText });
    expect(drained.telemetry.batchSize).toBe(1);
  });

  it("coalesces hidden frames into one current-state entry and keeps timing telemetry", () => {
    let nowMs = 1000;
    const scheduler = createSessionAssistantDeltaScheduler({ nowMs: () => nowMs });
    scheduler.setHidden(true);
    scheduler.enqueue(streamDelta({
      ledgerSeq: 1, deltaSeq: 1, revision: 1, text: "一", thought: "最初思考",
    }), 10);
    for (let index = 2; index <= 2000; index += 1) {
      nowMs += 1;
      scheduler.enqueue(streamDelta({
        ledgerSeq: index,
        deltaSeq: index,
        revision: index,
        text: index === 2000 ? "最终完整内容" : `第${index}帧`,
        thought: index === 2000 ? "最新思考" : `思考${index}`,
        stage: index === 2000 ? "assistant_response" : "responding",
      }), 20);
    }

    expect(scheduler.pendingCount).toBe(1);
    expect(scheduler.pendingFrameCount).toBe(2000);
    const result = scheduler.drain("frame", { frameScheduledAtMs: 900 });
    expect(result.mode).toBe("catch_up");
    expect(result.entries).toHaveLength(1);
    expect(result.pendingAfter).toBe(0);
    expect(result.telemetry).toMatchObject({
      turnId: "turn-1",
      stage: "assistant_response",
      batchSize: 1,
      done: false,
      oldestReceivedAtMs: 1000,
      newestReceivedAtMs: 2999,
      payloadLength: 10 + 20 * 1999,
    });
    const payload = result.entries[0]!.payload;
    expect(payload.deltaSeqFrom).toBe(1);
    expect(payload.deltaSeq).toBe(2000);
    const answer = payload.turnItems.find((item) => item.itemId === "answer");
    const thought = payload.turnItems.find((item) => item.itemId === "thought");
    expect(answer).toMatchObject({ text: "最终完整内容", revision: 2000 });
    expect(thought).toMatchObject({ text: "最新思考", revision: 2000 });
    expect(scheduler.pendingFrameCount).toBe(0);
  });

  it("never coalesces frames from different turns", () => {
    const scheduler = createSessionAssistantDeltaScheduler({ nowMs: () => 100 });
    scheduler.setHidden(true);
    scheduler.enqueue(streamDelta({
      turnId: "turn-1", ledgerSeq: 1, deltaSeq: 1, revision: 1, text: "旧轮一",
    }), 5);
    scheduler.enqueue(streamDelta({
      turnId: "turn-1", ledgerSeq: 2, deltaSeq: 2, revision: 2, text: "旧轮二",
    }), 5);
    scheduler.enqueue(streamDelta({
      turnId: "turn-2", ledgerSeq: 3, deltaSeq: 1, revision: 1, text: "新轮一",
    }), 5);
    scheduler.enqueue(streamDelta({
      turnId: "turn-2", ledgerSeq: 4, deltaSeq: 2, revision: 2, text: "新轮二",
    }), 5);

    expect(scheduler.pendingCount).toBe(2);
    const result = scheduler.drain("final");
    expect(result.entries.map((entry) => entry.payload.turnId)).toEqual(["turn-1", "turn-2"]);
    expect(result.entries[0]?.payload.turnItems[0]).toMatchObject({ text: "旧轮二", revision: 2 });
    expect(result.entries[1]?.payload.turnItems[0]).toMatchObject({ text: "新轮二", revision: 2 });
  });

  it("preserves deltaSeq gaps and stale regressions as separate gate inputs", () => {
    const scheduler = createSessionAssistantDeltaScheduler({ nowMs: () => 100 });
    scheduler.setHidden(true);
    scheduler.enqueue(streamDelta({ ledgerSeq: 1, deltaSeq: 1, revision: 1, text: "a" }), 1);
    scheduler.enqueue(streamDelta({ ledgerSeq: 2, deltaSeq: 2, revision: 2, text: "b" }), 1);
    scheduler.enqueue(streamDelta({ ledgerSeq: 5, deltaSeq: 5, revision: 3, text: "gap" }), 1);
    scheduler.enqueue(streamDelta({ ledgerSeq: 6, deltaSeq: 6, revision: 4, text: "gap2" }), 1);

    expect(scheduler.pendingCount).toBe(2);
    const gapDrain = scheduler.drain("final");
    expect(gapDrain.entries.map((entry) => [entry.payload.deltaSeqFrom, entry.payload.deltaSeq]))
      .toEqual([[1, 2], [5, 6]]);
    const gate = createAssistantDeltaSeqGate();
    expect(gate.decide(gapDrain.entries[0]!.payload).action).toBe("apply");
    expect(gate.decide(gapDrain.entries[1]!.payload)).toMatchObject({ action: "hold-gap", watermark: 3 });

    const staleScheduler = createSessionAssistantDeltaScheduler({ nowMs: () => 100 });
    staleScheduler.setHidden(true);
    staleScheduler.enqueue(streamDelta({ ledgerSeq: 5, deltaSeq: 5, revision: 5, text: "new" }), 1);
    staleScheduler.enqueue(streamDelta({ ledgerSeq: 6, deltaSeq: 4, revision: 4, text: "old" }), 1);
    expect(staleScheduler.pendingCount).toBe(2);
    const staleDrain = staleScheduler.drain("final");
    expect(staleDrain.entries.map((entry) => entry.payload.deltaSeq)).toEqual([5, 4]);
  });

  it("coalesces contiguous server-coalesced ranges without inventing a gap", () => {
    const scheduler = createSessionAssistantDeltaScheduler({ nowMs: () => 100 });
    scheduler.setHidden(true);
    scheduler.enqueue(streamDelta({
      ledgerSeq: 1, deltaSeq: 1, deltaSeqFrom: 1, revision: 1, text: "first",
    }), 1);
    scheduler.enqueue(streamDelta({
      ledgerSeq: 2, deltaSeq: 3, deltaSeqFrom: 2, revision: 2, text: "merged-range",
    }), 1);

    expect(scheduler.pendingCount).toBe(1);
    const result = scheduler.drain("final");
    expect(result.entries).toHaveLength(1);
    expect(result.entries[0]?.payload).toMatchObject({ deltaSeqFrom: 1, deltaSeq: 3 });
  });

  it("caps catch-up drains per frame and converges across frames", () => {
    let nowMs = 1000;
    const scheduler = createSessionAssistantDeltaScheduler({
      nowMs: () => nowMs,
      maxPendingEntries: 16,
      maxCatchUpDrainEntries: 4,
    });
    for (let index = 0; index < 10; index += 1) {
      nowMs += 100;
      scheduler.enqueue(streamDelta({
        turnId: `turn-${index}`,
        ledgerSeq: index + 1,
        deltaSeq: 1,
        revision: 1,
        text: `t${index}`,
      }), 10);
    }
    expect(scheduler.pendingCount).toBe(10);

    const batches: string[][] = [];
    let firstMode = "";
    let pendingAfterLast = -1;
    for (let attempt = 0; attempt < 5; attempt += 1) {
      nowMs += 1000;
      const result = scheduler.drain("frame");
      if (attempt === 0) {
        firstMode = result.mode;
      }
      batches.push(result.entries.map((entry) => entry.payload.turnId));
      pendingAfterLast = result.pendingAfter;
      if (!result.shouldContinue) {
        break;
      }
    }

    expect(firstMode).toBe("catch_up");
    expect(batches.map((batch) => batch.length)).toEqual([4, 4, 2]);
    expect(batches.flat()).toEqual(Array.from({ length: 10 }, (_, index) => `turn-${index}`));
    expect(pendingAfterLast).toBe(0);
  });

  it("merges turn item revisions without dropping items omitted from later frames", () => {
    const scheduler = createSessionAssistantDeltaScheduler({ nowMs: () => 100 });
    scheduler.setHidden(true);
    scheduler.enqueue(streamDelta({
      ledgerSeq: 1, deltaSeq: 1, revision: 1, text: "第一版", thought: "旧思考",
    }), 10);
    const second = streamDelta({ ledgerSeq: 2, deltaSeq: 2, revision: 2, text: "第二版" });
    second.turnItems = second.turnItems.filter((item) => item.itemId !== "thought");
    scheduler.enqueue(second, 10);

    expect(scheduler.pendingCount).toBe(1);
    const result = scheduler.drain("final");
    const items = result.entries[0]!.payload.turnItems;
    expect(items).toHaveLength(2);
    expect(items.find((item) => item.itemId === "answer")).toMatchObject({ text: "第二版", revision: 2 });
    expect(items.find((item) => item.itemId === "thought")).toMatchObject({ text: "旧思考", revision: 1 });
  });

  it("defers telemetry text-length walks until telemetry fields are read", () => {
    let textReads = 0;
    const item = {
      id: "answer-r1", itemId: "answer", version: 3, sessionId: "session-1", turnId: "turn-1",
      type: "agent_message", phase: "final_answer", status: "running", revision: 1, sequence: 1,
      get text() {
        textReads += 1;
        return "完成。";
      },
    } as unknown as AssistantDelta["turnItems"][number];
    const payload: AssistantDelta = { ...delta(), turnItems: [item] };
    const scheduler = createSessionAssistantDeltaScheduler({ nowMs: () => 100 });

    const queued = scheduler.enqueue(payload, 120);
    expect(textReads).toBe(0);
    expect(queued.contentDeltaLength).toBe(3);
    expect(textReads).toBe(1);

    const result = scheduler.drain("frame", { frameScheduledAtMs: 90 });
    expect(result.telemetry.done).toBe(false);
    expect(textReads).toBe(1);
    expect(result.telemetry.contentDeltaLength).toBe(3);
    expect(textReads).toBe(2);
  });

  it("accumulates hidden frames without consolidating or sorting every frame", () => {
    let metadataReads = 0;
    const itemWithMetadataProbe = (
      itemId: string,
      type: "agent_message" | "reasoning",
      revision: number,
      text: string,
    ) => {
      const item = {
        id: `${itemId}-r${revision}`, itemId, version: 3, sessionId: "session-1", turnId: "turn-1",
        type, ...(type === "agent_message" ? { phase: "final_answer" } : {}),
        status: "running", revision, sequence: revision, text,
      };
      Object.defineProperty(item, "metadata", {
        enumerable: true,
        get() {
          metadataReads += 1;
          return undefined;
        },
      });
      return item as unknown as AssistantDelta["turnItems"][number];
    };
    const scheduler = createSessionAssistantDeltaScheduler({ nowMs: () => 100 });
    scheduler.setHidden(true);
    for (let index = 1; index <= 500; index += 1) {
      const payload = streamDelta({
        ledgerSeq: index,
        deltaSeq: index,
        revision: index,
        text: `第${index}帧`,
        thought: `思考${index}`,
      });
      payload.turnItems = [
        itemWithMetadataProbe("answer", "agent_message", index, `第${index}帧`),
        itemWithMetadataProbe("thought", "reasoning", index, `思考${index}`),
      ];
      scheduler.enqueue(payload, 20);
    }

    expect(scheduler.pendingCount).toBe(1);
    expect(scheduler.pendingFrameCount).toBe(500);
    expect(metadataReads).toBe(0);
    scheduler.setHidden(false);
    // One materialization sorts two items; a per-frame consolidate would walk
    // the order probe hundreds of times before visibility returns.
    expect(metadataReads).toBeLessThan(20);
    const drained = scheduler.drain("final");
    expect(drained.entries).toHaveLength(1);
    expect(drained.entries[0]?.payload.turnItems.find((item) => item.itemId === "answer"))
      .toMatchObject({ revision: 500, text: "第500帧" });
    expect(drained.entries[0]?.payload.turnItems.find((item) => item.itemId === "thought"))
      .toMatchObject({ revision: 500, text: "思考500" });
  });

  it("keeps done and last stage/update when a terminal frame coalesces", () => {
    const scheduler = createSessionAssistantDeltaScheduler({ nowMs: () => 100 });
    scheduler.setHidden(true);
    for (let index = 1; index <= 10; index += 1) {
      scheduler.enqueue(streamDelta({
        ledgerSeq: index, deltaSeq: index, revision: index, text: `r${index}`, updatedAt: "t1",
      }), 5);
    }
    scheduler.enqueue(streamDelta({
      ledgerSeq: 11,
      deltaSeq: 11,
      revision: 11,
      text: "完成终稿",
      stage: "completed",
      done: true,
      updatedAt: "t-final",
    }), 5);

    expect(scheduler.pendingCount).toBe(1);
    const result = scheduler.drain("final");
    const entry = result.entries[0]!;
    expect(result.telemetry.done).toBe(true);
    expect(entry.payload.done).toBe(true);
    expect(entry.payload.stage).toBe("completed");
    expect(entry.payload.updatedAt).toBe("t-final");
    expect(entry.payload.turnItems[0]).toMatchObject({
      text: "完成终稿",
      revision: 11,
      status: "completed",
    });
  });
});

describe("sessionAssistantDeltaScheduler cost-aware apply pacing", () => {
  it("flags applies beyond twice the frame budget as slow", () => {
    expect(sessionAssistantDeltaApplyIsSlow(4, 12)).toBe(false);
    expect(sessionAssistantDeltaApplyIsSlow(24, 12)).toBe(false);
    expect(sessionAssistantDeltaApplyIsSlow(25, 12)).toBe(true);
    expect(sessionAssistantDeltaApplyIsSlow(16, 8)).toBe(false);
    expect(sessionAssistantDeltaApplyIsSlow(17, 8)).toBe(true);
    expect(resolveSessionAssistantDeltaDrainLimit({
      mode: "catch_up",
      pendingCount: 10,
      maxCatchUpDrainEntries: 4,
      lastApplyElapsedMs: 200,
      frameBudgetMs: 12,
    })).toBe(1);
    expect(resolveSessionAssistantDeltaDrainLimit({
      mode: "catch_up",
      pendingCount: 10,
      maxCatchUpDrainEntries: 4,
      lastApplyElapsedMs: 4,
      frameBudgetMs: 12,
    })).toBe(4);
    expect(resolveSessionAssistantDeltaDrainLimit({
      mode: "final",
      pendingCount: 10,
      maxCatchUpDrainEntries: 4,
      lastApplyElapsedMs: 200,
      frameBudgetMs: 12,
    })).toBe(10);
  });

  it("drains one entry per frame after a slow apply and recovers after a fast one", () => {
    let nowMs = 1000;
    const scheduler = createSessionAssistantDeltaScheduler({
      nowMs: () => nowMs,
      maxPendingEntries: 16,
      maxCatchUpDrainEntries: 4,
    });
    for (let index = 0; index < 10; index += 1) {
      nowMs += 100;
      scheduler.enqueue(streamDelta({
        turnId: `turn-${index}`,
        ledgerSeq: index + 1,
        deltaSeq: 1,
        revision: 1,
        text: `t${index}`,
      }), 10);
    }
    expect(scheduler.pendingCount).toBe(10);

    scheduler.noteApplyElapsedMs(200);
    nowMs += 1000;
    const firstSlow = scheduler.drain("frame");
    expect(firstSlow.mode).toBe("catch_up");
    expect(firstSlow.entries).toHaveLength(1);
    expect(firstSlow.pendingAfter).toBe(9);

    nowMs += 1000;
    const stillSlow = scheduler.drain("frame");
    expect(stillSlow.entries).toHaveLength(1);
    expect(stillSlow.pendingAfter).toBe(8);

    scheduler.noteApplyElapsedMs(4);
    nowMs += 1000;
    const recovered = scheduler.drain("frame");
    expect(recovered.mode).toBe("catch_up");
    expect(recovered.entries).toHaveLength(4);
  });

  it("ranks final drains ahead of slow-apply pacing", () => {
    const scheduler = createSessionAssistantDeltaScheduler({ nowMs: () => 100, maxPendingEntries: 16 });
    for (let index = 0; index < 6; index += 1) {
      scheduler.enqueue(streamDelta({ turnId: `t${index}`, ledgerSeq: index + 1, revision: 1, text: `x${index}` }), 10);
    }
    scheduler.noteApplyElapsedMs(300);
    const final = scheduler.drain("final");
    expect(final.entries).toHaveLength(6);
    expect(final.pendingAfter).toBe(0);
  });

  it("keeps visible tail-coalescing active after a slow apply", () => {
    const scheduler = createSessionAssistantDeltaScheduler({ nowMs: () => 100 });
    scheduler.noteApplyElapsedMs(200);
    scheduler.enqueue(streamDelta({ ledgerSeq: 1, deltaSeq: 1, revision: 1, text: "旧" }), 5);
    scheduler.enqueue(streamDelta({ ledgerSeq: 2, deltaSeq: 2, revision: 2, text: "新" }), 5);

    expect(scheduler.pendingCount).toBe(1);
    expect(scheduler.pendingFrameCount).toBe(2);

    scheduler.noteApplyElapsedMs(2);
    const drained = scheduler.drain("frame");
    expect(drained.entries).toHaveLength(1);
    expect(drained.entries[0]?.payload.turnItems.find((item) => item.itemId === "answer"))
      .toMatchObject({ revision: 2, text: "新" });
  });
});
