import { describe, expect, it } from "vitest";

import type { AgentMessage } from "../../agent-thread/types";
import type { AgentMessageOperation } from "./agentMessageOperations";
import type { AgentMessageTimelineItem } from "./agentMessageTimeline";
import codexTranscriptCellsSource from "./codexTranscriptCells.ts?raw";
import {
  buildCodexTranscriptCells,
  compactCodexTranscriptCellsAcrossMessages,
  dedupeCodexTranscriptCellsForDisplay,
  dedupeProgressAgainstAnswerCells,
  dedupeThoughtLikeTranscriptCells,
  dedupeToolTranscriptCells,
  settleCodexTranscriptActiveStatuses,
  type CodexTranscriptCell,
  type CodexTranscriptCellKind,
} from "./codexTranscriptCells";

function message(overrides: Partial<AgentMessage>): AgentMessage {
  return {
    id: "message-1",
    role: "assistant",
    createdAt: "2026-07-06T10:00:00Z",
    streaming: false,
    source: { kind: "conversation-message", id: "message-1" },
    parts: [],
    ...overrides,
  };
}

describe("codexTranscriptCells", () => {
  it.each([false, true])("keeps commentary instead of its cached temporary answer (terminal=%s)", (terminal) => {
    const texts = ["我先摸清当前工作区和最近进展，再给结论。", "我先确认研究载体在哪，再谈进展。"];
    const commentary: CodexTranscriptCell[] = texts.map((text, index) => ({
      id: `commentary-${index}`, kind: "assistant_markdown", messageId: "m1",
      status: "completed", tone: "neutral", phase: "commentary", terminal: true, text,
    }));
    const answer: CodexTranscriptCell = {
      id: "cached-answer", kind: "assistant_markdown", messageId: "m1",
      status: terminal ? "completed" : "running", tone: "neutral", phase: "final_answer",
      terminal, text: texts.join(" \n"),
    };
    const cells = dedupeProgressAgainstAnswerCells([...commentary, answer]);
    expect(cells.map((cell) => cell.id)).toContain(terminal ? "cached-answer" : "commentary-0");
    expect(cells.some((cell) => cell.id === "cached-answer")).toBe(terminal);
  });

  it("keeps independently identified narration and answer stable as their text overlaps", () => {
    const progress: CodexTranscriptCell = { id: "p", sourceItemId: "p", kind: "assistant_markdown",
      messageId: "m", phase: "commentary", status: "completed", tone: "neutral", text: "正在检查工作区状态。" };
    for (const text of ["正在检查", progress.text, "正在检查工作区状态。已完成。"]) {
      const answer: CodexTranscriptCell = { ...progress, id: "a", sourceItemId: "a",
        phase: "final_answer", text, status: "running", terminal: false };
      expect(dedupeCodexTranscriptCellsForDisplay([progress, answer]).map(cell => cell.id)).toEqual(["p", "a"]);
    }
  });

  it("updates a tool in its original slot, ignoring late running copies", () => {
    const tool: CodexTranscriptCell = { id: "t", kind: "tool_call", messageId: "m", status: "running", tone: "running" };
    const next: CodexTranscriptCell = { ...tool, id: "next" };
    const done: CodexTranscriptCell = { ...tool, status: "completed" };
    expect(dedupeToolTranscriptCells([tool, next, done, tool])).toEqual([done, next]);
  });

  it("keeps a distinct live answer after accumulated commentary", () => {
    const cells: CodexTranscriptCell[] = [
      { id: "progress", kind: "assistant_markdown", messageId: "m1", phase: "commentary", status: "completed", tone: "neutral", text: "先读取日志。" },
      { id: "answer", kind: "assistant_markdown", messageId: "m1", phase: "final_answer", status: "running", tone: "running", terminal: false, text: "先读取日志。根因已确认。" },
    ];
    expect(dedupeProgressAgainstAnswerCells(cells).map((cell) => cell.id)).toContain("answer");
  });

  it.each(["completed", "failed"] as const)("ends an older thought after a %s tool", (status) => {
    const cells = settleCodexTranscriptActiveStatuses([
      { id: "thought", kind: "reasoning_summary", messageId: "m1", status: "running", tone: "running" },
      { id: "tool", kind: "tool_call", messageId: "m1", status, tone: status === "failed" ? "error" : "neutral" },
    ], { turnStreaming: true });
    expect(cells.map((cell) => cell.status)).toEqual(["completed", status]);
  });

  it("ends an older thought when answer output begins", () => {
    const cells = settleCodexTranscriptActiveStatuses([
      { id: "thought", kind: "reasoning_summary", messageId: "m1", status: "running", tone: "running" },
      { id: "answer", kind: "assistant_markdown", messageId: "m1", phase: "final_answer", status: "running", tone: "running", text: "结论。" },
    ], { turnStreaming: true });
    expect(cells.map((cell) => cell.status)).toEqual(["completed", "running"]);
  });

  it("keeps new reasoning live when a cached commentary mirror follows it", () => {
    const text = "先检查日志，再确认状态边界。";
    const cells = settleCodexTranscriptActiveStatuses([
      { id: "progress", kind: "assistant_markdown", messageId: "m1", phase: "commentary", status: "completed", tone: "neutral", terminal: true, text },
      { id: "new-thought", kind: "reasoning_summary", messageId: "m1", status: "running", tone: "running", text: "现在继续分析另一个问题。" },
      { id: "cached-answer", kind: "assistant_markdown", messageId: "m1", phase: "final_answer", status: "running", tone: "running", terminal: false, text },
    ], { turnStreaming: true });
    expect(cells.find((cell) => cell.id === "new-thought")?.status).toBe("running");
  });

  it("settles pending narration after the turn ends while keeping tool approval pending", () => {
    const cells = settleCodexTranscriptActiveStatuses([
      { id: "thought", kind: "reasoning_summary", messageId: "m1", status: "pending", tone: "running" },
      { id: "progress", kind: "assistant_markdown", messageId: "m1", phase: "commentary", status: "pending", tone: "running" },
      { id: "approval", kind: "tool_call", messageId: "m1", status: "pending", tone: "running" },
    ], { turnStreaming: false });
    expect(cells.map((cell) => cell.status)).toEqual(["completed", "completed", "pending"]);
  });

  it("keeps a longer reasoning trace next to the commentary copy that restates part of it", () => {
    const cells: CodexTranscriptCell[] = [
      {
        id: "thought-done",
        kind: "assistant_markdown",
        messageId: "m1",
        status: "completed",
        tone: "neutral",
        phase: "commentary",
        channel: "commentary",
        text: "我先了解一下当前工作区状态和项目结构。",
      },
      {
        id: "thought-running",
        kind: "reasoning_summary",
        messageId: "m1",
        status: "running",
        tone: "running",
        text: "我先了解一下当前工作区状态和项目结构。然后结合前端链路做审查。",
      },
    ];
    const deduped = dedupeThoughtLikeTranscriptCells(cells);
    // A short commentary line must not swallow the longer reasoning trace.
    expect(deduped.map((cell) => cell.id)).toEqual(["thought-done", "thought-running"]);
  });

  it("dedupes duplicate tool rows that share the same call id", () => {
    const cells: CodexTranscriptCell[] = [
      {
        id: "tool-live",
        kind: "tool_call",
        messageId: "m1",
        status: "running",
        tone: "running",
        title: "cli_tool",
        summary: "git status",
        sourceItemId: "item-tool-1",
        toolLifecycleModel: {
          toolCalls: [
            {
              toolCallId: "call-1",
              rawOperationId: "op-1",
              status: "running",
              title: "cli_tool",
              rawToolName: "cli_tool",
              runtimeKind: "terminal",
            },
          ],
          terminalOperations: [],
          terminalSessions: [],
          modelObservations: [],
        },
      },
      {
        id: "tool-committed",
        kind: "tool_call",
        messageId: "m1",
        status: "completed",
        tone: "neutral",
        title: "cli_tool",
        summary: "git status · ok",
        sourceItemId: "item-tool-1",
        toolLifecycleModel: {
          toolCalls: [
            {
              toolCallId: "call-1",
              rawOperationId: "op-1",
              status: "completed",
              title: "cli_tool",
              rawToolName: "cli_tool",
              runtimeKind: "terminal",
            },
          ],
          terminalOperations: [],
          terminalSessions: [],
          modelObservations: [],
        },
      },
    ];
    const byCall = dedupeToolTranscriptCells(cells);
    expect(byCall).toHaveLength(1);
    expect(byCall[0].id).toBe("tool-committed");
    expect(byCall[0].status).toBe("completed");

    const display = dedupeCodexTranscriptCellsForDisplay([
      {
        id: "thought-done",
        kind: "reasoning_summary",
        messageId: "m1",
        status: "completed",
        tone: "neutral",
        text: "短思考",
      },
      {
        id: "thought-run",
        kind: "reasoning_summary",
        messageId: "m1",
        status: "running",
        tone: "running",
        text: "短思考，继续。",
      },
      ...cells,
    ]);
    expect(display.map((cell) => cell.id)).toEqual(["thought-run", "tool-committed"]);
  });

  it("keeps the reasoning trace when only a short commentary segment overlaps it", () => {
    const cells = [
      {
        id: "reasoning-full",
        kind: "reasoning_summary" as const,
        messageId: "m1",
        status: "completed" as const,
        tone: "neutral" as const,
        text: "先检查日志，再看证据链，最后验证结论",
      },
      {
        id: "commentary-segment",
        kind: "assistant_markdown" as const,
        messageId: "m1",
        status: "completed" as const,
        tone: "neutral" as const,
        phase: "commentary" as const,
        channel: "commentary" as const,
        text: "再看证据链",
      },
    ];
    const deduped = dedupeCodexTranscriptCellsForDisplay(cells);
    // A short commentary segment must not swallow the full reasoning trace.
    expect(deduped.map((cell) => cell.id)).toEqual(["reasoning-full", "commentary-segment"]);
  });

  it("drops a progress narration copy that the final answer repeats", () => {
    const repeated = "我已经定位到问题并完成修复，接下来运行定向测试验证没有回归。";
    const cells = [
      {
        id: "commentary-dup",
        kind: "assistant_markdown" as const,
        messageId: "m1",
        status: "completed" as const,
        tone: "neutral" as const,
        phase: "commentary" as const,
        channel: "commentary" as const,
        text: repeated,
      },
      {
        id: "answer",
        kind: "assistant_markdown" as const,
        messageId: "m1",
        status: "completed" as const,
        tone: "neutral" as const,
        phase: "final_answer" as const,
        text: repeated,
      },
    ];
    expect(dedupeProgressAgainstAnswerCells(cells).map((cell) => cell.id)).toEqual(["answer"]);
    expect(dedupeCodexTranscriptCellsForDisplay(cells).map((cell) => cell.id)).toEqual(["answer"]);
  });

  it("keeps a short progress fragment that the final answer happens to mention", () => {
    const cells = [
      {
        id: "commentary-short",
        kind: "assistant_markdown" as const,
        messageId: "m1",
        status: "completed" as const,
        tone: "neutral" as const,
        phase: "commentary" as const,
        channel: "commentary" as const,
        text: "继续验证",
      },
      {
        id: "answer",
        kind: "assistant_markdown" as const,
        messageId: "m1",
        status: "completed" as const,
        tone: "neutral" as const,
        phase: "final_answer" as const,
        text: "继续验证后确认全部通过。",
      },
    ];
    expect(dedupeProgressAgainstAnswerCells(cells).map((cell) => cell.id)).toEqual([
      "commentary-short",
      "answer",
    ]);
  });

  it("keeps non-overlapping thought and commentary separate", () => {
    const cells = [
      {
        id: "reasoning",
        kind: "reasoning_summary" as const,
        messageId: "m1",
        status: "completed" as const,
        tone: "neutral" as const,
        text: "分析根因",
      },
      {
        id: "commentary",
        kind: "assistant_markdown" as const,
        messageId: "m1",
        status: "completed" as const,
        tone: "neutral" as const,
        phase: "commentary" as const,
        channel: "commentary" as const,
        text: "执行工具校验",
      },
    ];
    const deduped = dedupeCodexTranscriptCellsForDisplay(cells);
    expect(deduped.map((cell) => cell.id)).toEqual(["reasoning", "commentary"]);
  });

  it("keeps journal ready/waiting tool cells pending instead of completed", () => {
    // Live overlays often pre-commit tools as status=ready while approval waits.
    // Those must stay active so the process rail does not flash completed→running.
    const operations: AgentMessageOperation[] = [
      {
        id: "op-ready",
        kind: "tool",
        label: "cli_tool",
        status: "ready",
        summary: "git branch -a",
        durationSeconds: null,
      },
    ];
    const cells = buildCodexTranscriptCells(message({ id: "awaiting-approval" }), { operations });
    expect(cells).toHaveLength(1);
    expect(cells[0]).toMatchObject({
      kind: "tool_call",
      status: "pending",
      tone: "running",
    });
    expect(codexTranscriptCellsSource).toContain("awaiting_approval");
  });

  it("exports the Codex-like transcript cell contract", () => {
    const kind: CodexTranscriptCellKind = "assistant_markdown";
    const cell: CodexTranscriptCell = {
      id: "cell-1",
      kind,
      messageId: "message-1",
      status: "completed",
      tone: "neutral",
      text: "ok",
    };

    expect(cell.kind).toBe("assistant_markdown");
    expect(codexTranscriptCellsSource).toContain("export type CodexTranscriptCellKind");
    expect(codexTranscriptCellsSource).toContain("export type CodexTranscriptCell =");
    expect(codexTranscriptCellsSource).toContain("export function buildCodexTranscriptCells");
    expect(codexTranscriptCellsSource).toContain('from "./codexRolloutTrace"');
    expect(codexTranscriptCellsSource).toContain('from "./codexToolLifecycleModel"');
    expect(codexTranscriptCellsSource).toContain("rolloutTraceEvents?:");
    expect(codexTranscriptCellsSource).toContain("toolLifecycleModel?:");
  });

  it("maps user text into one user cell", () => {
    const cells = buildCodexTranscriptCells(message({
      id: "user-message",
      role: "user",
      parts: [
        { id: "user-text-1", type: "text", channel: "user", text: "先检查对话布局。" },
        { id: "user-text-2", type: "text", channel: "user", text: "再收口 adapter。" },
      ],
    }));

    expect(cells).toEqual([
      expect.objectContaining({
        id: "user-message-user",
        kind: "user",
        messageId: "user-message",
        status: "completed",
        tone: "neutral",
        text: "先检查对话布局。\n\n再收口 adapter。",
      }),
    ]);
  });

  it("settles historical running process rows so only the latest active step keeps spinning", () => {
    const cells = settleCodexTranscriptActiveStatuses([
      {
        id: "r1",
        kind: "reasoning_summary",
        messageId: "m1",
        status: "running",
        tone: "running",
        text: "旧思考仍标 running",
      },
      {
        id: "r2",
        kind: "reasoning_summary",
        messageId: "m1",
        status: "running",
        tone: "running",
        text: "中间思考也 running",
      },
      {
        id: "t1",
        kind: "tool_call",
        messageId: "m1",
        status: "running",
        tone: "running",
        title: "read_file",
        summary: "当前工具",
      },
    ]);

    expect(cells.map((cell) => cell.status)).toEqual(["completed", "completed", "running"]);
    expect(cells.map((cell) => cell.tone)).toEqual(["neutral", "neutral", "running"]);
  });

  it("preserves every parallel tool lifecycle while settling superseded narration", () => {
    const cells = settleCodexTranscriptActiveStatuses([
      { id: "thought", kind: "reasoning_summary", messageId: "m1", status: "running", tone: "running", text: "先并行检查" },
      { id: "read", kind: "tool_call", messageId: "m1", status: "running", tone: "running", title: "read_file" },
      { id: "approval", kind: "tool_call", messageId: "m1", status: "pending", tone: "running", title: "write_file" },
      { id: "search", kind: "tool_call", messageId: "m1", status: "running", tone: "running", title: "search_code" },
      { id: "failed", kind: "tool_call", messageId: "m1", status: "failed", tone: "error", title: "cli_tool" },
    ], { turnStreaming: true });

    expect(cells.map((cell) => cell.status)).toEqual(["completed", "running", "pending", "running", "failed"]);
    expect(cells.filter((cell) => cell.kind === "tool_call").map((cell) => cell.tone)).toEqual(["running", "running", "running", "error"]);
  });

  it("closes dangling tools as stopped without inventing success when the turn ends", () => {
    const cells = settleCodexTranscriptActiveStatuses([
      {
        id: "c1",
        kind: "assistant_markdown",
        messageId: "m1",
        status: "running",
        tone: "running",
        phase: "commentary",
        text: "我来审查项目工作区",
      },
      {
        id: "c2",
        kind: "assistant_markdown",
        messageId: "m1",
        status: "running",
        tone: "running",
        phase: "commentary",
        text: "继续深入审查",
      },
      {
        id: "t1",
        kind: "tool_call",
        messageId: "m1",
        status: "running",
        tone: "running",
        title: "cli_tool",
        summary: "git status",
      },
      {
        id: "t-pending",
        kind: "tool_call",
        messageId: "m1",
        status: "pending",
        tone: "running",
        title: "cli_tool",
        summary: "awaiting approval",
      },
    ], { turnStreaming: false });

    expect(cells.filter((cell) => cell.kind !== "tool_call").every((cell) => cell.status === "completed")).toBe(true);
    expect(cells.find((cell) => cell.id === "t1")).toMatchObject({ status: "cancelled", tone: "neutral" });
    expect(cells.find((cell) => cell.id === "t-pending")?.status).toBe("pending");
  });

  it.each(["commentary", "interim"])("keeps %s in the trail without swallowing the answer part", (phase) => {
    const cells = buildCodexTranscriptCells(message({
      parts: [{ id: "reply", type: "text", channel: "answer", text: "结果" }],
    }), {
      timelineItems: [{ id: "note", kind: "assistant_text", phase, status: "completed", text: "进度" }],
    });
    expect(cells.map(cell => cell.text)).toEqual(["进度", "结果"]);
    expect(cells[0].phase).toBe(phase);
  });

  it("maps assistant answers and reasoning summaries from timeline items", () => {
    const timelineItems: AgentMessageTimelineItem[] = [
      {
        id: "thought-1",
        kind: "thought",
        status: "completed",
        text: "我先定位渲染分层。",
        preview: "我先定位渲染分层。",
        defaultExpanded: false,
        sourceOperationIds: ["op-thought-1"],
      },
      {
        id: "answer-1",
        kind: "assistant_text",
        status: "completed",
        text: "已经完成第一阶段对齐。",
      },
    ];

    const cells = buildCodexTranscriptCells(message({ id: "assistant-message" }), { timelineItems });

    expect(cells.map((cell) => cell.kind)).toEqual(["reasoning_summary", "assistant_markdown"]);
    expect(cells[0]).toMatchObject({
      id: "assistant-message-thought-1",
      kind: "reasoning_summary",
      messageId: "assistant-message",
      status: "completed",
      tone: "neutral",
      text: "我先定位渲染分层。",
      summary: "我先定位渲染分层。",
      operationIds: ["op-thought-1"],
      sourceItemId: "thought-1",
    });
    expect(cells[1]).toMatchObject({
      id: "assistant-message-answer-1",
      kind: "assistant_markdown",
      status: "completed",
      tone: "neutral",
      text: "已经完成第一阶段对齐。",
      sourceItemId: "answer-1",
    });
  });

  it("maps tool, degraded, and failed operation cells without changing backend DTOs", () => {
    const operations: AgentMessageOperation[] = [
      {
        id: "op-search",
        kind: "tool",
        label: "搜索",
        status: "done",
        summary: "搜索 ConversationView",
        durationSeconds: null,
      },
      {
        id: "op-status",
        kind: "status",
        label: "准备上下文",
        status: "running",
        summary: "读取会话、Agent 与工具权限",
        durationSeconds: null,
      },
      {
        id: "op-partial",
        kind: "tool",
        label: "读取文件",
        status: "partial",
        summary: "只返回部分输出",
        durationSeconds: null,
      },
      {
        id: "op-failed",
        kind: "tool",
        label: "命令",
        status: "failed",
        summary: "命令失败",
        error: "Exit code 1",
        durationSeconds: null,
      },
    ];

    const cells = buildCodexTranscriptCells(message({ id: "operation-message" }), { operations });

    expect(cells.map((cell) => cell.kind)).toEqual(["tool_call", "tool_call", "error_notice"]);
    expect(cells[0]).toMatchObject({
      kind: "tool_call",
      status: "completed",
      tone: "neutral",
      title: "搜索",
      summary: "搜索 ConversationView",
      operationIds: ["op-search"],
    });
    expect(rolloutTraceEvents(cells[0]).map((event) => event.kind)).toEqual([
      "ToolCallStarted",
      "RuntimeStarted",
      "RuntimeEnded",
      "ToolCallEnded",
    ]);
    expect(cells[1]).toMatchObject({
      kind: "tool_call",
      status: "degraded",
      tone: "warning",
    });
    expect(rolloutTraceEvents(cells[1])).toEqual(expect.arrayContaining([
      expect.objectContaining({
        kind: "RuntimeEnded",
        operationId: "op-partial",
        status: "degraded",
      }),
    ]));
    expect(cells[2]).toMatchObject({
      kind: "error_notice",
      status: "failed",
      tone: "error",
      summary: "Exit code 1",
    });
    expect(rolloutTraceEvents(cells[2])).toEqual(expect.arrayContaining([
      expect.objectContaining({
        kind: "RuntimeEnded",
        operationId: "op-failed",
        status: "failed",
        error: "Exit code 1",
      }),
    ]));
  });

  it("projects structured tool failures into a compact summary and safe diagnostics", () => {
    const rawFailure = JSON.stringify({
      status: "error",
      mode: "inspect",
      error: "target_not_indexed",
      message: "inspect 目标文件 `tools` 未在代码图谱索引中。请用 refresh=true 重试。",
      target: { filePath: "tools" },
      index: { fresh: false, updatedAt: "2026-07-14T05:43:01Z", fileCount: 1700 },
    });
    const cells = buildCodexTranscriptCells(message({ id: "structured-tool-failure" }), {
      operations: [
        {
          id: "op-code-graph",
          kind: "tool",
          label: "代码图谱",
          status: "failed",
          summary: "执行失败",
          error: rawFailure,
          durationSeconds: null,
        },
      ],
    });

    expect(cells).toEqual([
      expect.objectContaining({
        kind: "error_notice",
        title: "代码图谱",
        summary: "索引未就绪",
        diagnosticSummary: {
          reasonCode: "target_not_indexed",
          reasonSummary: "inspect 目标文件 `tools` 未在代码图谱索引中。请用 refresh=true 重试。",
          reasonDetail: "目标：tools\n建议：刷新索引后重试",
        },
      }),
    ]);
    expect(cells[0]?.summary).not.toContain("{");
  });

  it("compacts status failed terminal payloads without exposing raw output", () => {
    const rawFailure = JSON.stringify({
      status: "failed",
      terminalSessionId: "sandbox-terminal",
      sessionOpen: false,
      code: "TERMINAL_STDIN_UNAVAILABLE",
      failureClass: "terminal_stdin_unavailable",
      message: "终端会话已结束，不能继续写入。",
      stdout: "const ConfigSummary = () => veryLongInternalSourceCode",
    });
    const cells = buildCodexTranscriptCells(message({ id: "terminal-write-failure" }), {
      operations: [
        {
          id: "op-write-stdin",
          kind: "tool",
          label: "write_stdin",
          status: "failed",
          summary: rawFailure,
          error: rawFailure,
          durationSeconds: null,
        },
      ],
    });

    expect(cells).toEqual([
      expect.objectContaining({
        kind: "error_notice",
        title: "write_stdin",
        summary: "终端会话已结束",
        failureCount: 1,
        diagnosticSummary: expect.objectContaining({
          reasonCode: "TERMINAL_STDIN_UNAVAILABLE",
          reasonSummary: "终端会话已结束，不能继续写入。",
        }),
      }),
    ]);
    expect(cells[0]?.summary).not.toContain("terminalSessionId");
    expect(cells[0]?.summary).not.toContain("ConfigSummary");
  });

  it("uses failed command operation diagnostics instead of the raw group summary", () => {
    const rawFailure = JSON.stringify({
      status: "failed",
      code: "TERMINAL_STDIN_UNAVAILABLE",
      message: "终端会话已结束，不能继续写入。",
      stdout: "large internal output",
    });
    const timelineItems: AgentMessageTimelineItem[] = [
      {
        id: "failed-write-group",
        kind: "command_group",
        status: "failed",
        title: "write_stdin",
        summary: rawFailure,
        operations: [
          {
            id: "op-failed-write",
            kind: "tool",
            label: "write_stdin",
            status: "failed",
            summary: rawFailure,
            error: rawFailure,
            durationSeconds: null,
          },
        ],
      },
    ];

    const cells = buildCodexTranscriptCells(message({ id: "failed-command-group" }), { timelineItems });

    expect(cells).toEqual([
      expect.objectContaining({
        kind: "error_notice",
        title: "write_stdin",
        summary: "终端会话已结束",
        operationIds: ["op-failed-write"],
      }),
    ]);
    expect(cells[0]?.summary).not.toContain("{");
    expect(cells[0]?.summary).not.toContain("large internal output");
  });

  it("folds contiguous failures with the same root cause into one high-value row", () => {
    const quotaError = "[工具授权] 当前回合工具调用额度已用尽。请刷新 Agent 工具配置后重试。";
    const operations: AgentMessageOperation[] = [
      {
        id: "op-search",
        kind: "tool",
        label: "搜索",
        status: "failed",
        summary: quotaError,
        error: quotaError,
        durationSeconds: null,
      },
      ...["op-graph-1", "op-graph-2", "op-graph-3"].map((id): AgentMessageOperation => ({
        id,
        kind: "tool",
        label: "代码图谱",
        status: "failed",
        summary: quotaError,
        error: quotaError,
        durationSeconds: null,
      })),
    ];

    const cells = buildCodexTranscriptCells(message({ id: "repeated-tool-quota" }), { operations });

    expect(cells).toEqual([
      expect.objectContaining({
        kind: "error_notice",
        title: "工具调用受限",
        summary: "本回合工具调用额度已用尽",
        failureCount: 4,
        operationIds: ["op-search", "op-graph-1", "op-graph-2", "op-graph-3"],
        diagnosticSummary: expect.objectContaining({
          reasonCode: "tool_quota_exhausted",
        }),
      }),
    ]);
  });

  it("keeps model retry status cells out of the process transcript while filtering setup noise", () => {
    const cells = buildCodexTranscriptCells(message({ id: "legacy-internal-status" }), {
      operations: [
        {
          id: "op-context-prepare",
          kind: "status",
          label: "context_prepare",
          status: "done",
          summary: "正在准备对话上下文... 正在读取当前会话、绑定 Agent、工具权限和可恢复的上轮现场。",
          durationSeconds: null,
        },
        {
          id: "op-retrying",
          kind: "status",
          label: "retrying",
          status: "done",
          summary: "第 1/5 次；原因：server_error。",
          durationSeconds: null,
        },
      ],
    });

    // Codex shows retries only as a live status heartbeat; the settled
    // transcript filters both the setup noise and the retry row.
    expect(cells).toHaveLength(0);
  });

  it("attaches the Codex-like lifecycle model to terminal tool cells", () => {
    const cells = buildCodexTranscriptCells(message({ id: "terminal-message" }), {
      operations: [
        {
          id: "op-command",
          kind: "tool",
          label: "命令",
          rawLabel: "cli_tool",
          terminalSessionId: "op-command",
          status: "done",
          summary: "npm --prefix web run test",
          durationSeconds: 1.5,
        },
      ],
    });

    expect(lifecycleModel(cells[0])).toMatchObject({
      toolCalls: [
        expect.objectContaining({
          toolCallId: "tool_call:op-command",
          terminalOperationId: "terminal_operation:0",
          runtimeKind: "terminal",
        }),
      ],
      terminalOperations: [
        expect.objectContaining({
          operationId: "terminal_operation:0",
          terminalId: "terminal:op-command",
          request: expect.objectContaining({
            displayCommand: "npm --prefix web run test",
          }),
        }),
      ],
      terminalSessions: [
        expect.objectContaining({
          terminalId: "terminal:op-command",
          operationIds: ["terminal_operation:0"],
        }),
      ],
      modelObservations: [
        expect.objectContaining({
          source: "DirectToolCall",
          toolCallId: "tool_call:op-command",
        }),
      ],
    });
  });

  it("maps command groups to tool_call cells and preserves failed groups as error notices", () => {
    const timelineItems: AgentMessageTimelineItem[] = [
      {
        id: "command-group-ok",
        kind: "command_group",
        status: "completed",
        title: "已运行 2 条命令",
        summary: "搜索；读取",
        operations: [
          {
            id: "op-1",
            kind: "tool",
            label: "搜索",
            status: "done",
            summary: "搜索",
            durationSeconds: null,
          },
          {
            id: "op-2",
            kind: "tool",
            label: "读取",
            status: "done",
            summary: "读取",
            durationSeconds: null,
          },
        ],
      },
      {
        id: "command-group-failed",
        kind: "command_group",
        status: "failed",
        title: "已运行 1 条命令",
        summary: "命令失败",
        operations: [
          {
            id: "op-3",
            kind: "tool",
            label: "命令",
            status: "failed",
            summary: "命令失败",
            durationSeconds: null,
          },
        ],
      },
    ];

    const cells = buildCodexTranscriptCells(message({ id: "command-message" }), { timelineItems });

    expect(cells.map((cell) => cell.kind)).toEqual(["tool_call", "error_notice"]);
    expect(cells[0]).toMatchObject({
      kind: "tool_call",
      status: "completed",
      tone: "neutral",
      operationIds: ["op-1", "op-2"],
    });
    expect(rolloutTraceEvents(cells[0])).toEqual(expect.arrayContaining([
      expect.objectContaining({
        kind: "ToolCallStarted",
        operationId: "op-1",
      }),
      expect.objectContaining({
        kind: "ToolCallEnded",
        operationId: "op-2",
        status: "completed",
      }),
    ]));
    expect(cells[1]).toMatchObject({
      kind: "error_notice",
      status: "failed",
      tone: "error",
      operationIds: ["op-3"],
    });
    expect(rolloutTraceEvents(cells[1])).toEqual(expect.arrayContaining([
      expect.objectContaining({
        kind: "RuntimeEnded",
        operationId: "op-3",
        status: "failed",
      }),
    ]));
  });

  it("adds a stream tail when an assistant turn is still streaming without final answer text", () => {
    const cells = buildCodexTranscriptCells(message({
      id: "streaming-message",
      streaming: true,
      parts: [
        {
          id: "thought-running",
          type: "thought",
          status: "running",
          text: "还在读取上下文。",
        },
      ],
    }), {
      operations: [
        {
          id: "op-running",
          kind: "tool",
          label: "读取文件",
          status: "running",
          summary: "读取 agentMessageTimeline.ts",
          durationSeconds: null,
        },
      ],
    });

    expect(cells.at(-1)).toMatchObject({
      id: "streaming-message-stream-tail",
      kind: "stream_tail",
      messageId: "streaming-message",
      status: "running",
      tone: "running",
    });
  });

  it("folds a terminal continuation back into its originating command row", () => {
    const cells = buildCodexTranscriptCells(message({ id: "terminal-continuation" }), {
      operations: [
        {
          id: "op-exec",
          kind: "tool",
          label: "exec_command",
          rawLabel: "exec_command",
          status: "running",
          summary: "npm test",
          terminalSessionId: "sandbox-a",
          durationSeconds: null,
        },
        {
          id: "op-late-poll",
          kind: "tool",
          label: "write_stdin",
          rawLabel: "write_stdin",
          status: "completed",
          summary: "12 passed",
          resultPreview: "12 passed",
          terminalSessionId: "sandbox-a",
          exitCode: 0,
          durationSeconds: null,
        },
      ],
    });

    expect(cells).toHaveLength(1);
    expect(cells[0]).toMatchObject({
      kind: "tool_call",
      title: "exec_command",
      status: "completed",
      summary: "12 passed",
      operationIds: ["op-exec", "op-late-poll"],
    });
  });

  it("folds a terminal continuation across assistant message boundaries", () => {
    const execCells = buildCodexTranscriptCells(message({ id: "terminal-command-message" }), {
      operations: [
        {
          id: "op-exec",
          kind: "tool",
          label: "exec_command",
          rawLabel: "exec_command",
          status: "running",
          summary: "ping -n 3 127.0.0.1",
          terminalSessionId: "sandbox-cross-message",
          durationSeconds: null,
        },
      ],
    });
    const continuationCells = buildCodexTranscriptCells(message({ id: "terminal-poll-message" }), {
      operations: [
        {
          id: "op-late-poll",
          kind: "tool",
          label: "write_stdin",
          rawLabel: "write_stdin",
          status: "completed",
          summary: "command finished",
          resultPreview: "command finished",
          terminalSessionId: "sandbox-cross-message",
          exitCode: 7,
          durationSeconds: null,
        },
      ],
    });

    const compacted = compactCodexTranscriptCellsAcrossMessages([
      { messageId: "terminal-command-message", cells: execCells },
      { messageId: "terminal-poll-message", cells: continuationCells },
    ]);

    expect(compacted.get("terminal-command-message")).toEqual([
      expect.objectContaining({
        kind: "tool_call",
        title: "exec_command",
        status: "completed",
        tone: "warning",
        summary: "command finished",
        operationIds: ["op-exec", "op-late-poll"],
      }),
    ]);
    expect(compacted.get("terminal-poll-message")).toEqual([]);
  });

  it("does not fold a terminal continuation across a user-message boundary", () => {
    const execCells = buildCodexTranscriptCells(message({ id: "terminal-command-before-user" }), {
      operations: [
        {
          id: "op-exec",
          kind: "tool",
          label: "exec_command",
          rawLabel: "exec_command",
          status: "running",
          summary: "ping -n 3 127.0.0.1",
          terminalSessionId: "sandbox-user-boundary",
          durationSeconds: null,
        },
      ],
    });
    const continuationCells = buildCodexTranscriptCells(message({ id: "terminal-poll-after-user" }), {
      operations: [
        {
          id: "op-late-poll",
          kind: "tool",
          label: "write_stdin",
          rawLabel: "write_stdin",
          status: "completed",
          summary: "command finished",
          terminalSessionId: "sandbox-user-boundary",
          exitCode: 0,
          durationSeconds: null,
        },
      ],
    });

    const compacted = compactCodexTranscriptCellsAcrossMessages([
      { messageId: "terminal-command-before-user", cells: execCells },
      { messageId: "user-message", cells: [], barrier: true },
      { messageId: "terminal-poll-after-user", cells: continuationCells },
    ]);

    expect(compacted.get("terminal-command-before-user")).toHaveLength(1);
    expect(compacted.get("terminal-poll-after-user")).toHaveLength(1);
  });

  it("absorbs a legacy closed-terminal write failure into the command row", () => {
    const lateWriteFailure = JSON.stringify({
      status: "failed",
      terminalSessionId: "sandbox-a",
      sessionOpen: false,
      code: "TERMINAL_STDIN_UNAVAILABLE",
      message: "terminal session already ended",
    });
    const cells = buildCodexTranscriptCells(message({ id: "terminal-legacy-continuation" }), {
      operations: [
        {
          id: "op-exec",
          kind: "tool",
          label: "exec_command",
          rawLabel: "exec_command",
          status: "done",
          summary: "npm test",
          terminalSessionId: "sandbox-a",
          durationSeconds: null,
        },
        {
          id: "op-late-poll",
          kind: "tool",
          label: "write_stdin",
          rawLabel: "write_stdin",
          status: "failed",
          summary: lateWriteFailure,
          error: lateWriteFailure,
          terminalSessionId: "sandbox-a",
          sessionOpen: false,
          durationSeconds: null,
        },
      ],
    });

    expect(cells).toHaveLength(1);
    expect(cells[0]).toMatchObject({
      kind: "tool_call",
      title: "exec_command",
      status: "completed",
      operationIds: ["op-exec", "op-late-poll"],
    });
  });
});

function rolloutTraceEvents(cell: CodexTranscriptCell) {
  return (
    cell as CodexTranscriptCell & {
      rolloutTraceEvents?: Array<{
        kind: string;
        operationId: string;
        status: string;
        error?: string;
      }>;
    }
  ).rolloutTraceEvents ?? [];
}

function lifecycleModel(cell: CodexTranscriptCell) {
  return (
    cell as CodexTranscriptCell & {
      toolLifecycleModel?: unknown;
    }
  ).toolLifecycleModel;
}
