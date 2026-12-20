import { afterEach, describe, expect, it, vi } from "vitest";

import type {
  AssistantConversationTurn,
  ConversationMessage,
  SessionDetail,
  SessionTurnItem,
} from "../../api/types";
import { conversationMessageToAgentMessage } from "../../agent-thread/adapters";
import type { AgentMessage } from "../../agent-thread/types";
import adaptersSource from "../../agent-thread/adapters.ts?raw";
import { mergeSessionDetailMessageWindow } from "../../routes/chatSessionState";
import { buildAgentMessageOperationGroups, buildAgentMessageOperations } from "./agentMessageOperations";
import operationsSource from "./agentMessageOperations.ts?raw";
import { buildAgentMessageRenderState } from "./agentMessageRenderState";
import { buildAgentMessageTimelineItems } from "./agentMessageTimeline";
import timelineSource from "./agentMessageTimeline.ts?raw";
import { resolveCodexTranscriptSurface } from "./codexNativeTranscriptSurface";
import codexSurfaceSource from "./codexNativeTranscriptSurface.ts?raw";
import { dedupeThoughtLikeTranscriptCells, type CodexTranscriptCell } from "./codexTranscriptCells";
import codexCellsSource from "./codexTranscriptCells.ts?raw";
import { projectConversationDisplayMessages } from "./conversationDisplayMessages";
import { projectAgentMessageTimelineMessages } from "./useAgentMessageTimelineProjection";
import projectionSource from "./useAgentMessageTimelineProjection.ts?raw";

const LARGE_TEXT = `思考正文：${"x".repeat(900_000)}`;
const LABELS = { thought: "思考", mental: "心智状态", status: "运行状态" };

function reasoningItem(
  id: string,
  text: string,
  overrides: Partial<Extract<SessionTurnItem, { type: "reasoning" }>> = {},
): SessionTurnItem {
  return {
    id,
    itemId: id,
    version: 3,
    sessionId: "session-large",
    turnId: "turn-large",
    type: "reasoning",
    status: "running",
    revision: 1,
    sequence: 1,
    text,
    ...overrides,
  };
}

function answerItem(
  id: string,
  text: string,
  overrides: Partial<Extract<SessionTurnItem, { type: "agent_message" }>> = {},
): SessionTurnItem {
  return {
    id,
    itemId: id,
    version: 3,
    sessionId: "session-large",
    turnId: "turn-large",
    type: "agent_message",
    phase: "final_answer",
    status: "completed",
    revision: 1,
    sequence: 2,
    terminal: true,
    text,
    ...overrides,
  };
}

function assistantTurn(
  id: string,
  turnItems: SessionTurnItem[],
  overrides: Partial<AssistantConversationTurn> = {},
): AssistantConversationTurn {
  return {
    id,
    role: "assistant",
    turnId: "turn-large",
    status: "running",
    timestamp: "2026-12-18T00:00:00Z",
    turnItems,
    ...overrides,
  };
}

function detailWithMessages(messages: ConversationMessage[]): SessionDetail {
  return {
    id: "session-large",
    title: "Large session",
    workspacePath: "workspace/session-large",
    status: "running",
    taskSummary: "streaming",
    lastActive: "2026-12-18T00:00:00Z",
    updatedAt: "2026-12-18T00:00:00Z",
    currentPhase: "running",
    activeTask: null,
    defaultFileContext: "",
    previewTabs: [],
    activePreviewPath: "",
    changedFiles: [],
    readFiles: [],
    messages,
    messageWindow: {
      mode: "window",
      totalMessages: messages.length,
      returnedMessages: messages.length,
      oldestMessageIndex: 1,
      newestMessageIndex: messages.length,
      hasEarlier: false,
      hasLater: false,
      nextBeforeMessageIndex: null,
      transcriptScope: "window",
    },
    lastTurnError: null,
    stopRequested: false,
    stopRequestedAt: "",
    stopReason: "",
  };
}

function spyStringMethod(
  method: "replace" | "split" | "includes" | "toLowerCase",
): { lengths: number[]; restore: () => void } {
  const prototype = String.prototype as unknown as Record<string, (...args: unknown[]) => unknown>;
  const original = prototype[method];
  const lengths: number[] = [];
  const spy = vi.spyOn(String.prototype, method as keyof String).mockImplementation(function (
    this: string,
    ...args: unknown[]
  ) {
    lengths.push(this.length);
    return original.apply(this, args);
  } as never);
  return {
    lengths,
    restore: () => {
      spy.mockRestore();
    },
  };
}

afterEach(() => {
  vi.restoreAllMocks();
});

describe("poll merge message identity", () => {
  it("reuses an unchanged message object without serializing its large thought body", () => {
    const painted = mergeSessionDetailMessageWindow(
      undefined,
      detailWithMessages([assistantTurn("message-1", [reasoningItem("reasoning:1", LARGE_TEXT)])]),
    );
    // Freshly parsed JSON has new objects and new string instances, like a poll.
    const repolled = detailWithMessages([
      assistantTurn("message-1", [reasoningItem("reasoning:1", LARGE_TEXT)]),
    ]);
    const stringify = vi.spyOn(JSON, "stringify");

    const merged = mergeSessionDetailMessageWindow(painted, repolled);

    expect(merged.messages).toBe(painted.messages);
    expect(merged.messages[0]).toBe(painted.messages[0]);
    expect(stringify).not.toHaveBeenCalled();
  });

  it("detects an in-place middle change, metadata ack, and nested item field change", () => {
    const original = detailWithMessages([
      assistantTurn("message-1", [reasoningItem("reasoning:1", LARGE_TEXT)], {
        metadata: { pending: false, kind: "session_live_overlay" },
      }),
    ]);
    const painted = mergeSessionDetailMessageWindow(undefined, original);

    const middleChanged = detailWithMessages([
      assistantTurn("message-1", [
        reasoningItem("reasoning:1", `思考正文：${"x".repeat(450_000)}y${"x".repeat(449_999)}`),
      ], {
        metadata: { pending: false, kind: "session_live_overlay" },
      }),
    ]);
    const mergedMiddle = mergeSessionDetailMessageWindow(painted, middleChanged);
    expect(mergedMiddle.messages[0]).not.toBe(painted.messages[0]);
    expect(mergedMiddle.messages[0]).toEqual(middleChanged.messages[0]);

    const ackChanged = detailWithMessages([
      assistantTurn("message-1", [reasoningItem("reasoning:1", LARGE_TEXT)], {
        metadata: { pending: true, kind: "session_live_overlay" },
      }),
    ]);
    expect(mergeSessionDetailMessageWindow(painted, ackChanged).messages[0]).not.toBe(painted.messages[0]);

    const nestedChanged = detailWithMessages([
      assistantTurn("message-1", [reasoningItem("reasoning:1", LARGE_TEXT, {
        metadata: { detail: { state: "completed" } },
      })], {
        metadata: { pending: false, kind: "session_live_overlay" },
      }),
    ]);
    expect(mergeSessionDetailMessageWindow(painted, nestedChanged).messages[0]).not.toBe(painted.messages[0]);
  });

  it("keeps an explicit undefined field equivalent to the parsed absent field", () => {
    const painted = mergeSessionDetailMessageWindow(undefined, detailWithMessages([{
      id: "user-1",
      role: "user",
      content: "question",
      timestamp: "2026-12-18T00:00:00Z",
      metadata: { pending: undefined, turnId: "turn-1" },
    }]));
    const repolled = detailWithMessages([{
      id: "user-1",
      role: "user",
      content: "question",
      timestamp: "2026-12-18T00:00:00Z",
      metadata: { turnId: "turn-1" },
    }]);
    const merged = mergeSessionDetailMessageWindow(painted, repolled);
    expect(merged.messages).toBe(painted.messages);
    expect(merged.messages[0]).toBe(painted.messages[0]);
  });
});

describe("item-scoped projection caches", () => {
  it("bounds placeholder normalization instead of lowercasing a large thought", () => {
    const lower = spyStringMethod("toLowerCase");
    try {
      const agentMessage = conversationMessageToAgentMessage(
        assistantTurn("message-1", [reasoningItem("reasoning:1", LARGE_TEXT)]),
      );
      expect(agentMessage.parts).toHaveLength(1);
      expect(agentMessage.parts[0]?.type).toBe("thought");
      expect(lower.lengths.every((length) => length <= 256)).toBe(true);
      // Internal placeholder detection still hides the short canonical shapes.
      const placeholder = conversationMessageToAgentMessage(
        assistantTurn("message-2", [reasoningItem("reasoning:2", " Internal Reasoning ")]),
      );
      expect(placeholder.parts).toHaveLength(0);
    } finally {
      lower.restore();
    }
  });

  it("reuses unchanged item parts across new message objects and replaces changed ones", () => {
    const item = reasoningItem("reasoning:1", "first thought");
    const first = conversationMessageToAgentMessage(assistantTurn("message-1", [item]));
    const second = conversationMessageToAgentMessage(assistantTurn("message-2", [item]));
    const changed = conversationMessageToAgentMessage(assistantTurn("message-3", [
      reasoningItem("reasoning:1", "second thought"),
    ]));

    expect(second).not.toBe(first);
    expect(second.parts[0]).toBe(first.parts[0]);
    expect(changed.parts[0]).not.toBe(first.parts[0]);
  });

  it("bounds compactPreview scans and reuses unchanged part operations", () => {
    const largeText = `前言 ${"word ".repeat(160_000)}`;
    const agentMessage = conversationMessageToAgentMessage(
      assistantTurn("message-1", [reasoningItem("reasoning:1", largeText)]),
    );
    const replace = spyStringMethod("replace");
    try {
      const operations = buildAgentMessageOperations(agentMessage, LABELS);
      const thought = operations.find((operation) => operation.kind === "thought");
      expect(thought?.summary.endsWith("...")).toBe(true);
      expect(replace.lengths.every((length) => length <= 180 * 4)).toBe(true);

      replace.lengths.length = 0;
      const nextAgentMessage: AgentMessage = {
        ...agentMessage,
        id: "message-2",
        source: { ...agentMessage.source, id: "message-2" },
      };
      const nextOperations = buildAgentMessageOperations(nextAgentMessage, LABELS);
      expect(nextOperations).toHaveLength(operations.length);
      // No full or even bounded preview rescan when the underlying part is the same.
      expect(replace.lengths.every((length) => length < 256)).toBe(true);

      const short = buildAgentMessageOperations(
        conversationMessageToAgentMessage(
          assistantTurn("message-short", [reasoningItem("reasoning-short", "  第一段   内容\n\t尾段  ")]),
        ),
        LABELS,
      );
      expect(short[0]?.summary).toBe("第一段 内容 尾段");
    } finally {
      replace.restore();
    }
  });

  it("bounds firstParagraphPreview scans while keeping short previews exact", () => {
    const largeMessage = conversationMessageToAgentMessage(
      assistantTurn("message-1", [reasoningItem("reasoning:1", `${"a".repeat(300_000)}\n\n第二段`)], {
        status: "completed",
      }),
    );
    const operations = buildAgentMessageOperations(largeMessage, LABELS);
    const split = spyStringMethod("split");
    try {
      const items = buildAgentMessageTimelineItems(largeMessage, operations, { lang: "zh" });
      const thought = items.find((item) => item.kind === "thought");
      expect(thought?.kind === "thought" ? thought.preview : "").toBe(`${"a".repeat(140)}...`);
      expect(split.lengths.every((length) => length <= 2048)).toBe(true);
    } finally {
      split.restore();
    }

    const shortMessage = conversationMessageToAgentMessage(
      assistantTurn("message-short", [reasoningItem("reasoning-short", "第一段  内容\n\n第二段")]),
    );
    const shortItems = buildAgentMessageTimelineItems(
      shortMessage,
      buildAgentMessageOperations(shortMessage, LABELS),
      { lang: "zh" },
    );
    const shortThought = shortItems.find((item) => item.kind === "thought");
    expect(shortThought?.kind === "thought" ? shortThought.preview : "").toBe("第一段 内容");
  });

  it("reuses unchanged native cells and answer coverage while a sibling item streams", () => {
    const answerText = `结论：${"y".repeat(400_000)}`;
    const answer = answerItem("answer:1", answerText);
    const firstReasoning = reasoningItem("reasoning:1", "short reasoning", { id: "reasoning:1" });
    const firstMessage = assistantTurn("message-1", [firstReasoning, answer]);
    const firstSurface = resolveCodexTranscriptSurface(firstMessage);
    expect(firstSurface.mode).toBe("native");
    expect(firstSurface.suppressProjectedResponse).toBe(true);
    const firstAnswerCell = firstSurface.cells.find((cell) => cell.kind === "assistant_markdown");
    expect(firstAnswerCell?.text).toBe(answerText);

    const secondReasoning = reasoningItem(
      "reasoning:2",
      `${"思考继续 ".repeat(20_000)}`,
      { revision: 2, sequence: 1 },
    );
    const secondMessage = assistantTurn("message-2", [secondReasoning, answer]);
    const lower = spyStringMethod("toLowerCase");
    const replace = spyStringMethod("replace");
    const includes = spyStringMethod("includes");
    try {
      const secondSurface = resolveCodexTranscriptSurface(secondMessage);
      const secondAnswerCell = secondSurface.cells.find((cell) => cell.kind === "assistant_markdown");
      expect(secondSurface.mode).toBe("native");
      expect(secondSurface.suppressProjectedResponse).toBe(true);
      expect(secondAnswerCell?.text).toBe(answerText);
      // The unchanged answer item does not rescan its large body while the
      // sibling reasoning item revises.
      expect(secondAnswerCell).toBe(firstAnswerCell);
      expect(lower.lengths.every((length) => length <= 4096)).toBe(true);
      expect(replace.lengths.every((length) => length <= 4096)).toBe(true);
      expect(includes.lengths.every((length) => length <= 4096)).toBe(true);
    } finally {
      lower.restore();
      replace.restore();
      includes.restore();
    }
  });

  it("matches full turn-item transcript projection after per-item aggregation", () => {
    const reasoning = reasoningItem("reasoning:1", "先分析", { status: "completed" });
    const answer = answerItem("answer:1", "完成。");
    const message = assistantTurn("message-1", [reasoning, answer], { status: "completed" });
    const surface = resolveCodexTranscriptSurface(message);
    expect(surface.cells.map((cell) => `${cell.kind}:${cell.text ?? ""}`)).toEqual([
      "reasoning_summary:先分析",
      "assistant_markdown:完成。",
    ]);
  });

  it("caches thought-like cell normalization by immutable cell identity", () => {
    const cell: CodexTranscriptCell = {
      id: "reasoning-cell",
      kind: "reasoning_summary",
      messageId: "message-1",
      status: "completed",
      tone: "neutral",
      text: `思考：${"z".repeat(900_000)}`,
    };
    const duplicate: CodexTranscriptCell = { ...cell, id: "reasoning-cell-2" };
    const replace = spyStringMethod("replace");
    try {
      dedupeThoughtLikeTranscriptCells([cell, duplicate]);
      const firstPassLength = replace.lengths.length;
      expect(firstPassLength).toBeGreaterThan(0);
      replace.lengths.length = 0;

      const again = dedupeThoughtLikeTranscriptCells([cell, duplicate]);
      expect(again).toEqual([duplicate]);
      expect(replace.lengths.every((length) => length <= 16)).toBe(true);
    } finally {
      replace.restore();
    }
  });

  it("keeps unchanged history AgentMessage identities while the active turn revises", () => {
    const history: ConversationMessage = {
      id: "history-user",
      role: "user",
      content: "历史消息",
      timestamp: "2026-12-18T00:00:00Z",
    };
    const active = (text: string): ConversationMessage => assistantTurn("active-message", [
      reasoningItem("active-reasoning", text, { turnId: "turn-active" }),
    ], {
      turnId: "turn-active",
      metadata: { kind: "session_active_turn_layer", turnId: "turn-active" },
    });
    const first = projectAgentMessageTimelineMessages({
      timelineMessages: [history],
      activeTurnMessage: active("first"),
    });
    const second = projectAgentMessageTimelineMessages({
      timelineMessages: [history],
      activeTurnMessage: active("second"),
    });

    const firstHistory = first.agentMessages.find((message) => message.id === "history-user");
    expect(firstHistory).toBeDefined();
    expect(second.agentMessages.find((message) => message.id === "history-user")).toBe(firstHistory);
  });

  it("keeps folded history identities and derived work stable across real projection frames", () => {
    const historyUser: ConversationMessage = {
      id: "history-user",
      role: "user",
      content: "历史消息",
      timestamp: "2026-12-18T00:00:00Z",
    };
    const historyTrace = assistantTurn("history-trace", [
      reasoningItem("history-trace-reasoning", "历史过程", {
        turnId: "turn-history",
        status: "completed",
        sequence: 1,
      }),
    ], {
      turnId: "turn-history",
      status: "completed",
    });
    const historyAnswer = assistantTurn("history-answer", [
      answerItem("history-answer-text", "历史回答", {
        turnId: "turn-history",
        sequence: 2,
      }),
    ], {
      turnId: "turn-history",
      status: "completed",
    });
    const active = (text: string) => assistantTurn("active-message", [
      answerItem("active-answer", text, {
        turnId: "turn-active",
        status: "running",
        terminal: false,
      }),
    ], {
      turnId: "turn-active",
      metadata: { kind: "session_active_turn_layer", turnId: "turn-active" },
    });

    const frames = ["first", "second", "third"].map((text) => (
      projectAgentMessageTimelineMessages({
        timelineMessages: [historyUser, historyTrace, historyAnswer],
        activeTurnMessage: active(text),
      })
    ));
    const foldedHistoryAgents = frames.map((frame) => {
      const message = frame.agentMessages.find((candidate) => candidate.id === "history-answer");
      expect(message).toBeDefined();
      return message as AgentMessage;
    });

    expect(frames.map((frame) => frame.messages.map((message) => message.id))).toEqual([
      ["history-user", "history-answer", "active-message"],
      ["history-user", "history-answer", "active-message"],
      ["history-user", "history-answer", "active-message"],
    ]);
    expect(new Set(foldedHistoryAgents).size).toBe(1);
    expect(new Set(foldedHistoryAgents.map(buildAgentMessageRenderState)).size).toBe(1);
    expect(new Set(foldedHistoryAgents.map((message) => (
      buildAgentMessageOperationGroups(message, LABELS)
    ))).size).toBe(1);
    expect(new Set(foldedHistoryAgents.map((message) => (
      buildAgentMessageTimelineItems(
        message,
        buildAgentMessageOperationGroups(message, LABELS).timeline,
        { lang: "zh", includeAssistantText: false },
      )
    ))).size).toBe(1);
    expect(frames[2].messages.find((message) => message.id === "history-answer")?.metadata?.projectedMessageIds)
      .toEqual(expect.arrayContaining(["history-trace", "history-answer"]));
  });

  it("keeps display-folded history and derived work stable across optimistic guidance inserts", () => {
    const historyUser: ConversationMessage = {
      id: "history-user",
      role: "user",
      content: "历史消息",
      timestamp: "2026-12-18T00:00:00Z",
    };
    const historyTrace = assistantTurn("history-trace", [
      reasoningItem("history-trace-reasoning", "历史过程", {
        turnId: "turn-history",
        status: "completed",
        sequence: 1,
      }),
    ], {
      turnId: "turn-history",
      status: "completed",
    });
    const historyAnswer = assistantTurn("history-answer", [
      answerItem("history-answer-text", "历史回答", {
        turnId: "turn-history",
        sequence: 2,
      }),
    ], {
      turnId: "turn-history",
      status: "completed",
    });
    const active = (text: string) => assistantTurn("active-message", [
      answerItem("active-answer", text, {
        turnId: "turn-active",
        status: "running",
        terminal: false,
      }),
    ], {
      turnId: "turn-active",
      metadata: { kind: "session_active_turn_layer", turnId: "turn-active" },
    });
    const guidance = (id: string): ConversationMessage => ({
      id,
      role: "user",
      content: `补充要求 ${id}`,
      timestamp: "2026-12-18T00:00:01Z",
      metadata: {
        kind: "user_guidance",
        source: "steer",
        guidanceMode: "safe",
        turnId: "turn-active",
        clientSubmissionId: `steer:${id}`,
        optimistic: true,
      },
    });
    const firstGuide = guidance("optimistic-guidance-1");
    const secondGuide = guidance("optimistic-guidance-2");
    const history = [historyUser, historyTrace, historyAnswer];
    const frames = [
      { timelineMessages: history, activeTurnMessage: active("first") },
      { timelineMessages: [...history, firstGuide], activeTurnMessage: active("first") },
      { timelineMessages: [...history, firstGuide, secondGuide], activeTurnMessage: active("second") },
    ].map((frame) => projectAgentMessageTimelineMessages({
      timelineMessages: projectConversationDisplayMessages(frame.timelineMessages),
      activeTurnMessage: frame.activeTurnMessage,
    }));
    const historyAgents = frames.map((frame) => {
      const message = frame.agentMessages.find((candidate) => candidate.id === "history-trace");
      expect(message).toBeDefined();
      return message as AgentMessage;
    });

    expect(historyAgents[0].parts.map((part) => part.type)).toEqual(["thought", "text"]);
    expect(new Set(historyAgents).size).toBe(1);
    expect(new Set(historyAgents.map(buildAgentMessageRenderState)).size).toBe(1);
    expect(new Set(historyAgents.map((message) => (
      buildAgentMessageOperationGroups(message, LABELS)
    ))).size).toBe(1);
    expect(new Set(historyAgents.map((message) => (
      buildAgentMessageTimelineItems(
        message,
        buildAgentMessageOperationGroups(message, LABELS).timeline,
        { lang: "zh", includeAssistantText: false },
      )
    ))).size).toBe(1);
  });

  it("keeps caches weak instead of retaining superseded large bodies", () => {
    expect(adaptersSource).toMatch(/new WeakMap<\s*SessionTurnItem/);
    expect(operationsSource).toMatch(/new WeakMap<\s*AgentMessagePart/);
    expect(timelineSource).toMatch(/new WeakMap<\s*AgentMessageOperation/);
    expect(codexSurfaceSource).toMatch(/new WeakMap<\s*SessionTurnItem/);
    expect(codexSurfaceSource).toMatch(/new WeakMap<\s*NativeRawCell/);
    expect(codexCellsSource).toMatch(/new WeakMap<\s*CodexTranscriptCell/);
    expect(projectionSource).toMatch(/new WeakMap<\s*ConversationMessage, ConversationMessage/);
    expect(projectionSource).toMatch(/new WeakMap<\s*ConversationMessage, boolean/);

    const agentMessage = conversationMessageToAgentMessage(
      assistantTurn("message-1", [reasoningItem("reasoning:1", LARGE_TEXT)]),
    );
    const firstGroups = buildAgentMessageOperationGroups(agentMessage, LABELS);
    const secondGroups = buildAgentMessageOperationGroups(agentMessage, LABELS);
    expect(secondGroups).toBe(firstGroups);
  });
});
