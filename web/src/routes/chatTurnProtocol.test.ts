import { describe, expect, it, vi } from "vitest";

import type { ConversationMessage, SessionTurnItem } from "../api/types";
import {
  activeTurnProtocolTextLength,
  assistantTurnIsInFlight,
  assistantTurnIsStreaming,
  codexTranscriptFromTurnItems,
  consolidateSessionTurnItemsV2,
  createSessionTurnItemsAccumulator,
  finalAnswerTextFromTurnItems,
  hasCommittedAssistantProtocolAnswer,
  projectConversationMessageFromTurnItemsV2,
  reasoningTextFromTurnItems,
  resolveAssistantTurnRenderProtocol,
} from "./chatTurnProtocol";

const base = { version: 3, sessionId: "session-1", turnId: "turn-1" } as const;

describe("canonical SessionTurnItem v3 rendering", () => {
  it("renders a settled cancelled tool neutrally while retaining real transport failure", () => {
    const cancelled: SessionTurnItem = { ...base, itemId: "tool", type: "tool_call", callId: "c", toolName: "tool",
      status: "completed", semanticStatus: "cancelled", revision: 1, sequence: 1 };
    expect(codexTranscriptFromTurnItems([cancelled]).cells[0]).toMatchObject({ status: "cancelled", tone: "neutral" });
    expect(codexTranscriptFromTurnItems([{ ...cancelled, status: "failed" }]).cells[0]).toMatchObject({ status: "failed", tone: "error" });
  });
  it("keeps the highest revision and one final answer", () => {
    const items: SessionTurnItem[] = [
      { ...base, id: "answer-r1", itemId: "answer", type: "agent_message", phase: "final_answer", text: "旧", status: "running", revision: 1, sequence: 1 },
      { ...base, id: "answer-r2", itemId: "answer", type: "agent_message", phase: "final_answer", text: "新", status: "completed", revision: 2, sequence: 1 },
    ];
    const consolidated = consolidateSessionTurnItemsV2(items);
    expect(consolidated).toHaveLength(1);
    expect(consolidated[0]).toMatchObject({ id: "answer-r2", text: "新" });
  });

  it("updates a revision without moving its display position past later-created work", () => {
    const earlier: SessionTurnItem = { ...base, id: "early-r2", itemId: "early", type: "reasoning", text: "updated", status: "completed", revision: 2, sequence: 40, metadata: { orderSequence: 10 } };
    const later: SessionTurnItem = { ...base, id: "later", itemId: "later", type: "reasoning", text: "later", status: "completed", revision: 1, sequence: 20, metadata: { orderSequence: 20 } };
    expect(consolidateSessionTurnItemsV2([later, earlier]).map((item) => item.itemId)).toEqual(["early", "later"]);
  });

  it("reuses the consolidated array for an unchanged single turn-items group", () => {
    const items: SessionTurnItem[] = [
      { ...base, id: "answer-r1", itemId: "answer", type: "agent_message", phase: "final_answer", text: "完成", status: "completed", revision: 1, sequence: 1 },
      { ...base, id: "thought-r1", itemId: "thought", type: "reasoning", text: "思考", status: "completed", revision: 1, sequence: 2 },
    ];
    const first = consolidateSessionTurnItemsV2(items);
    const second = consolidateSessionTurnItemsV2(items);
    const nextRevision: SessionTurnItem[] = [
      ...items,
      { ...base, id: "answer-r2", itemId: "answer", type: "agent_message", phase: "final_answer", text: "完成（修订）", status: "completed", revision: 2, sequence: 1 },
    ];
    const revised = consolidateSessionTurnItemsV2(nextRevision);
    expect(second).toBe(first);
    expect(revised).not.toBe(first);
    expect(revised.find((item) => item.itemId === "answer")).toMatchObject({ text: "完成（修订）" });
  });

  it("projects one assistant turn without legacy top-level content", () => {
    const item: SessionTurnItem = {
      ...base, id: "answer-r1", itemId: "answer", type: "agent_message", phase: "final_answer",
      text: "完成。", status: "completed", revision: 1, sequence: 1, terminal: true,
    };
    const message = projectConversationMessageFromTurnItemsV2({
      id: "message-1", role: "assistant", timestamp: "2026-08-09T00:00:00Z",
      turnId: "turn-1", status: "completed", turnItems: [item],
    }) as ConversationMessage;
    expect(hasCommittedAssistantProtocolAnswer(message)).toBe(true);
    expect(message).not.toHaveProperty("content");
  });

  it("does not keep a contradictory running message in flight after a terminal item", () => {
    const item: SessionTurnItem = {
      ...base, id: "answer-terminal", itemId: "answer", type: "agent_message", phase: "final_answer",
      text: "已经完成。", status: "completed", revision: 1, sequence: 1, terminal: true,
    };
    const staleRunningMessage: ConversationMessage = {
      id: "message-stale-running", role: "assistant", timestamp: "2026-08-28T11:00:00Z",
      turnId: "turn-1", status: "running", turnItems: [item],
    };

    expect(assistantTurnIsStreaming(staleRunningMessage)).toBe(false);
    expect(assistantTurnIsInFlight(staleRunningMessage)).toBe(false);
  });

  it("keeps the turn running when only a commentary child item is terminal", () => {
    const commentary: SessionTurnItem = {
      ...base, id: "commentary-terminal", itemId: "commentary", type: "agent_message",
      phase: "commentary", text: "上一段过程已经完成。", status: "completed", revision: 1,
      sequence: 1, terminal: true,
    };
    const reasoning: SessionTurnItem = {
      ...base, id: "reasoning-running", itemId: "reasoning", type: "reasoning",
      text: "仍在继续思考。", status: "running", revision: 1, sequence: 2, terminal: false,
    };
    const runningMessage: ConversationMessage = {
      id: "message-still-running", role: "assistant", timestamp: "2026-08-28T11:00:00Z",
      turnId: "turn-1", status: "running", turnItems: [commentary, reasoning],
    };

    expect(assistantTurnIsStreaming(runningMessage)).toBe(true);
    expect(assistantTurnIsInFlight(runningMessage)).toBe(true);
  });

  it("keeps the rendered tool row identity stable across revisions", () => {
    const running: SessionTurnItem = {
      ...base, id: "tool-r0", itemId: "tool", type: "tool_call", callId: "call-1", toolName: "glob_tool",
      status: "running", revision: 0, sequence: 1,
    };
    const completed: SessionTurnItem = {
      ...running, id: "tool-r1", status: "completed", revision: 1, output: "done",
    };

    expect(codexTranscriptFromTurnItems([running]).cells[0]?.id).toBe("tool");
    expect(codexTranscriptFromTurnItems([completed]).cells[0]?.id).toBe("tool");
  });

  it("renders a completed tool with a degraded semantic status as a warning", () => {
    const degraded: SessionTurnItem = {
      ...base, id: "tool-r1", itemId: "tool", type: "tool_call", callId: "call-1",
      toolName: "cli_tool", status: "completed", revision: 1, sequence: 1,
      output: "partial output", semanticStatus: "degraded",
    };
    const healthy: SessionTurnItem = {
      ...base, id: "tool-r1", itemId: "tool", type: "tool_call", callId: "call-1",
      toolName: "cli_tool", status: "completed", revision: 1, sequence: 1,
      output: "ok",
    };
    const failed: SessionTurnItem = {
      ...degraded, id: "tool-r1", status: "failed", semanticStatus: "degraded",
    };

    expect(codexTranscriptFromTurnItems([degraded]).cells[0]).toMatchObject({
      kind: "tool_call", status: "degraded", tone: "warning",
    });
    expect(codexTranscriptFromTurnItems([healthy]).cells[0]).toMatchObject({
      kind: "tool_call", status: "completed", tone: "neutral",
    });
    // A semantic warning must never mask a real failure.
    expect(codexTranscriptFromTurnItems([failed]).cells[0]).toMatchObject({
      kind: "tool_call", status: "failed", tone: "error",
    });
  });

  it("uses the human compression marker title instead of its internal status code", () => {
    const marker: SessionTurnItem = {
      ...base,
      id: "compression-applied:0",
      itemId: "compression-applied",
      type: "status",
      code: "context_compression_applied",
      title: "上下文已压缩",
      text: "standard · 节省 5,800 tokens · 自动阈值",
      status: "completed",
      revision: 0,
      sequence: 1,
      terminal: true,
    };

    expect(codexTranscriptFromTurnItems([marker]).cells[0]).toMatchObject({
      kind: "status",
      title: "上下文已压缩",
      text: "standard · 节省 5,800 tokens · 自动阈值",
    });
  });

  it("keeps a retry cell identifiable without leaking its protocol code as the display title", () => {
    const retry: SessionTurnItem = {
      ...base,
      id: "retry-r1",
      itemId: "retry",
      type: "retry",
      attempt: 2,
      targetItemId: "answer",
      reason: "模型连接正在重试...\n第 2/3 次；原因：server_error。本轮仍在继续，请不要重复提交。",
      status: "running",
      revision: 1,
      sequence: 1,
    };

    expect(codexTranscriptFromTurnItems([retry]).cells[0]).toMatchObject({
      kind: "status",
      originType: "retry",
      status: "running",
      text: "模型连接正在重试...\n第 2/3 次；原因：server_error。本轮仍在继续，请不要重复提交。",
    });
  });

  it("preserves an exact tool start from an older-sequence live enrichment", () => {
    const cached: SessionTurnItem = {
      ...base, id: "tool-cached", itemId: "tool", type: "tool_call", callId: "call-1",
      toolName: "grep_search_tool", status: "running", revision: 1, sequence: 8,
      updatedAt: "2026-08-10T00:00:00Z",
    };
    const exactStart: SessionTurnItem = {
      ...cached, id: "tool-live", sequence: 7,
      metadata: { executionStartedAtEpochMs: 1_786_294_806_000 },
    };

    expect(consolidateSessionTurnItemsV2([cached], [exactStart])).toEqual([
      expect.objectContaining({
        id: "tool-cached",
        sequence: 8,
        metadata: { executionStartedAtEpochMs: 1_786_294_806_000 },
      }),
    ]);
  });

  it("resolves the render protocol without projecting large turn-item text", () => {
    const hugeThought = "长思考".repeat(200_000);
    const trimSpy = vi.spyOn(String.prototype, "trim");
    try {
      const thought: SessionTurnItem = {
        ...base, id: "thought-r1", itemId: "thought", type: "reasoning",
        text: hugeThought, status: "running", revision: 1, sequence: 1,
      };
      expect(resolveAssistantTurnRenderProtocol({ turnItems: [thought] })).toBe("turn_items");
      expect(trimSpy.mock.calls.some(([value]) => value === hugeThought)).toBe(false);
      expect(resolveAssistantTurnRenderProtocol({ turnItems: [] })).toBe("empty");
      expect(resolveAssistantTurnRenderProtocol({
        turnItems: [{ ...thought, version: 2 } as unknown as SessionTurnItem],
      })).toBe("empty");
    } finally {
      trimSpy.mockRestore();
    }
  });

  it("computes active update text length without building transcript cells", () => {
    let semanticStatusReads = 0;
    const toolItem = {
      ...base, id: "tool", itemId: "tool", type: "tool_call", callId: "call-1",
      toolName: "read_file", status: "completed", revision: 1, sequence: 4,
      get semanticStatus() {
        semanticStatusReads += 1;
        return "degraded";
      },
    } as unknown as SessionTurnItem;
    const items: SessionTurnItem[] = [
      { ...base, id: "a", itemId: "a", type: "agent_message", phase: "final_answer", text: "  完成  ", status: "running", revision: 1, sequence: 1 },
      { ...base, id: "b", itemId: "b", type: "agent_message", phase: "final_answer", text: " 后续 ", status: "running", revision: 1, sequence: 2 },
      { ...base, id: "c", itemId: "c", type: "reasoning", text: " 思考 ", status: "running", revision: 1, sequence: 0 },
      { ...base, id: "d", itemId: "d", type: "reasoning", text: "   ", status: "running", revision: 1, sequence: 3 },
      toolItem,
    ];
    const expected = finalAnswerTextFromTurnItems(items).length + reasoningTextFromTurnItems(items).length;
    expect(activeTurnProtocolTextLength({ turnItems: items })).toBe(expected);
    expect(semanticStatusReads).toBe(0);
  });

  it("keeps incremental accumulation byte-equivalent to full consolidation", () => {
    const early: SessionTurnItem = {
      ...base, id: "early-r2", itemId: "early", type: "reasoning", text: "updated",
      status: "completed", revision: 2, sequence: 4, metadata: { orderSequence: 10 },
    };
    const later: SessionTurnItem = {
      ...base, id: "later", itemId: "later", type: "reasoning", text: "later",
      status: "completed", revision: 1, sequence: 2, metadata: { orderSequence: 20 },
    };
    const toolCached: SessionTurnItem = {
      ...base, id: "tool-cached", itemId: "tool", type: "tool_call", callId: "call-1",
      toolName: "grep_search_tool", status: "running", revision: 1, sequence: 8,
    };
    const toolExact: SessionTurnItem = {
      ...toolCached, id: "tool-live", sequence: 7,
      metadata: { executionStartedAtEpochMs: 1_786_294_806_000 },
    };
    const invalid = { ...base, id: "bad", itemId: "bad", type: "reasoning", text: "x", revision: 1, sequence: 1, version: 2 } as unknown as SessionTurnItem;
    const accumulator = createSessionTurnItemsAccumulator();
    accumulator.add([later, invalid]);
    accumulator.add([early]);
    accumulator.add([toolCached]);
    accumulator.add([toolExact]);
    expect(accumulator.toArray()).toEqual(
      consolidateSessionTurnItemsV2([later, invalid], [early], [toolCached], [toolExact]),
    );
  });
});
