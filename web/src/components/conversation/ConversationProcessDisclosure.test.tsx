import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import {
  ConversationProcessDisclosure,
  processLabel,
  processState,
} from "./ConversationProcessDisclosure";
import styles from "./ConversationProcessDisclosure.styles";
import type { CodexTranscriptCell } from "./codexTranscriptCells";

function processCell(status: CodexTranscriptCell["status"]): CodexTranscriptCell {
  return {
    id: `process-${status}`,
    kind: "tool_call",
    messageId: "message-1",
    status,
    tone: status === "running" ? "running" : "neutral",
    title: "cli_tool",
    toolLifecycleModel: {
      toolCalls: [],
      terminalOperations: [
        {
          operationId: "terminal-1",
          rawOperationId: "operation-1",
          toolCallId: "tool-call-1",
          terminalId: "terminal-1",
          kind: "ExecCommand",
          status,
          durationSeconds: 2.9,
        },
      ],
      terminalSessions: [],
      modelObservations: [],
    },
  };
}

function retryCell(status: CodexTranscriptCell["status"] = "running"): CodexTranscriptCell {
  return {
    id: `retry-${status}`,
    kind: "status",
    messageId: "message-1",
    status,
    tone: status === "running" ? "running" : "warning",
    title: "model_retry",
    summary: "第 2/5 次；原因：server_error。本轮仍在继续。",
  };
}

describe("ConversationProcessDisclosure", () => {
  it("shows the current operation while the work trail is collapsed", () => {
    const html = renderToStaticMarkup(<ConversationProcessDisclosure cells={[processCell("running")]}
      language="zh" presentation="flow" turnStreaming activeStage="tool_running">
      <span>details</span>
    </ConversationProcessDisclosure>);
    expect(html).toContain(">执行工具<");
    expect(html).not.toContain("思考中");
  });

  it("does not let a pending tool keep a native terminal turn thinking", () => {
    const html = renderToStaticMarkup(<ConversationProcessDisclosure cells={[processCell("pending")]}
      language="zh" presentation="flow" turnInProgress={false}>
      <span>工具授权记录</span>
    </ConversationProcessDisclosure>);
    expect(html).not.toContain("思考中");
    expect(html).not.toContain('role="status"');
    expect(html).toContain("处理记录");
  });

  it("keeps a pending native turn thinking after all its current tools have settled", () => {
    const html = renderToStaticMarkup(<ConversationProcessDisclosure cells={[processCell("completed")]}
      language="zh" presentation="flow" turnInProgress>
      <span>已完成的工具</span>
    </ConversationProcessDisclosure>);
    expect(html).toContain(">思考中<");
  });
  it("keeps the record available without a working indicator once the final answer starts", () => {
    const html = renderToStaticMarkup(<ConversationProcessDisclosure
      cells={[processCell("completed")]} language="zh" presentation="flow"
      turnStreaming finalAnswerStarted>
      <span>工具记录</span>
    </ConversationProcessDisclosure>);
    expect(html).toContain("处理记录");
    expect(html).not.toContain("思考中");
    expect(html).not.toContain('role="status"');
    expect(html).not.toContain('data-codex-process-elapsed-seconds=');
  });

  it("collapses completed work through one summary after the native flow, without a global thought switch", () => {
    const cells = [
      processCell("completed"),
      { ...processCell("completed"), id: "second-tool" },
      { ...processCell("completed"), id: "thought", kind: "reasoning_summary" as const, text: "思考摘要" },
    ];
    const html = renderToStaticMarkup(
      <ConversationProcessDisclosure cells={cells} language="zh" presentation="flow">
        {(showThoughts) => <><p>完整进展正文</p><span>工具记录</span>{showThoughts ? <p>思考摘要</p> : null}</>}
      </ConversationProcessDisclosure>,
    );
    expect(html).toContain('data-codex-process-presentation="flow"');
    expect(html).toContain("完整进展正文");
    expect(html).toContain("工具记录");
    expect(html).not.toContain('data-codex-process-thought-toggle');
    expect(html).not.toContain("显示思考");
    expect(html).toContain('aria-expanded="false"');
    expect(html).not.toContain("思考摘要");
    expect(html).not.toContain("<details");
    expect(html).toContain('data-codex-process-work-expanded="false"');
    expect(html).toContain('hidden="" inert="" aria-hidden="true"');
    expect(html).not.toContain("3 步");
    expect(html.indexOf("已工作")).toBeLessThan(html.indexOf("工具记录"));
    expect(styles.flowWorkToggle).toContain("!p-0");
    expect(styles.flowStatusRow).toContain("border-b");
  });

  it("keeps failed flow evidence visible without adding an empty thought toggle", () => {
    const html = renderToStaticMarkup(
      <ConversationProcessDisclosure cells={[processCell("failed")]} language="zh" presentation="flow">
        <p>失败原因和已完成进展</p>
      </ConversationProcessDisclosure>,
    );
    expect(html).toContain('data-codex-process-state="failed"');
    expect(html).toContain("失败原因和已完成进展");
    expect(html).toContain("工具失败");
    expect(html).toContain('data-codex-process-work-expanded="true"');
    expect(html).not.toContain("显示思考");
    expect(html).not.toContain("<details");
  });

  it("keeps running work on one thinking label independent of duration", () => {
    expect(processLabel([processCell("completed")], "zh", undefined, true))
      .toBe("思考中");
    expect(processLabel([], "en", undefined, true)).toBe("Thinking");
    expect(processLabel([processCell("running")], "zh", undefined, true))
      .toBe("思考中");
  });
  it("reflects a stop request in the work header", () => {
    const html = renderToStaticMarkup(
      <ConversationProcessDisclosure cells={[processCell("running")]} language="zh" presentation="flow"
        activeStage="stopping" turnStreaming>
        <span>运行记录</span>
      </ConversationProcessDisclosure>,
    );
    expect(html).toContain("正在停止");
    expect(html).not.toContain("lucide-circle-stop");
    expect(html).not.toContain("1 分 5 秒");
  });
  it("renders a completed process collapsed with only its state and duration", () => {
    const html = renderToStaticMarkup(
      <ConversationProcessDisclosure cells={[processCell("completed")]} language="zh">
        <span>处理记录内容</span>
      </ConversationProcessDisclosure>,
    );

    expect(html).toContain('data-codex-process-disclosure="true"');
    expect(html).not.toContain('open=""');
    // ZCode parity: a derivable duration upgrades the headline to 「已工作」.
    expect(html).toContain("已工作 2.9s");
    expect(html).not.toContain("个阶段");
    // Single-step trails do not append "· N 步".
    expect(html).not.toContain("· 1 步");
    // SSR keeps canonical transcript evidence inspectable; the browser client
    // lazily mounts this subtree only after an explicit expansion.
    expect(html).toContain("处理记录内容");
    expect(html).toContain('data-codex-process-expanded="false"');
    expect(styles.summary).toContain("w-full");
    expect(styles.summary).toContain("text-vui-sm");
    expect(styles.content).not.toContain("border-l");
    expect(styles.content).not.toContain("ml-");
    expect(styles.content).not.toContain("pl-");
    expect(styles.contentMotion).toContain("transition-[grid-template-rows,opacity]");
    expect(styles.contentMotion).toContain("motion-reduce:transition-none");
    expect(styles.contentMotion).toContain("[overflow-anchor:none]");
  });

  it("opens and announces only an active process without exposing per-item progress metadata", () => {
    const html = renderToStaticMarkup(
      <ConversationProcessDisclosure cells={[processCell("running")]} language="zh">
        <span>正在执行</span>
      </ConversationProcessDisclosure>,
    );

    expect(html).toContain("思考中");
    // A completed tool's duration is not the live turn's elapsed time.
    expect(html).not.toContain("2.9s");
    expect(html).not.toContain("个阶段");
    expect(html).toContain('open=""');
    expect(html).toContain('data-codex-process-expanded="true"');
    expect(html).toContain('aria-live="polite"');
    expect(html).not.toContain("1 次调用");
    expect(html).toContain("正在执行");
  });

  it("keeps the multi-step trail open while the turn is still streaming even if tools settled", () => {
    // Multi-step agents finish every current tool before the next model step.
    // Collapsing to "已处理" mid-turn hides the whole process rail.
    const settledTools = [
      processCell("completed"),
      { ...processCell("completed"), id: "process-completed-2" },
      { ...processCell("completed"), id: "process-completed-3" },
    ];
    expect(processState(settledTools)).toBe("completed");
    expect(processState(settledTools, undefined, true)).toBe("running");
    expect(processLabel(settledTools, "zh", undefined, true)).toContain("思考中");
    expect(processLabel(settledTools, "zh", undefined, true)).not.toContain("3 步");

    const html = renderToStaticMarkup(
      <ConversationProcessDisclosure cells={settledTools} language="zh" turnStreaming>
        <span>完整流程步骤</span>
      </ConversationProcessDisclosure>,
    );
    expect(html).toContain('data-codex-process-state="running"');
    expect(html).toContain('data-codex-process-turn-streaming="true"');
    expect(html).toContain("完整流程步骤");
    expect(html).toContain("思考中");
  });

  it("keeps retry heartbeats out of the same process summary", () => {
    expect(processLabel([
      processCell("completed"),
      retryCell("running"),
    ], "zh", undefined, true)).not.toContain("模型重试");
    expect(processLabel([
      processCell("completed"),
      processCell("completed"),
      retryCell("completed"),
    ], "zh")).not.toContain("含模型重试");

    const html = renderToStaticMarkup(
      <ConversationProcessDisclosure cells={[processCell("completed"), retryCell("running")]} language="zh" turnStreaming>
        <span>工具步骤与重试</span>
      </ConversationProcessDisclosure>,
    );
    expect(html).not.toContain("模型重试");
    expect(html).toContain("工具步骤与重试");
  });

  it("settles to a clickable collapsed summary after the turn finishes streaming", () => {
    const settledTools = [
      processCell("completed"),
      { ...processCell("completed"), id: "process-completed-2" },
      { ...processCell("completed"), id: "process-completed-3" },
    ];
    const html = renderToStaticMarkup(
      <ConversationProcessDisclosure cells={settledTools} language="zh" turnStreaming={false}>
        <span>完整流程步骤</span>
      </ConversationProcessDisclosure>,
    );
    expect(html).toContain('data-codex-process-state="completed"');
    expect(html).toContain("已工作");
    expect(html).toContain("3 步");
    expect(html).toContain('data-codex-process-expanded="false"');
    // SSR keeps content inspectable; client remounts on click-expand with animation.
    expect(html).toContain("完整流程步骤");
  });

  it("keeps a failed process collapsed with tool failure summary", () => {
    const html = renderToStaticMarkup(
      <ConversationProcessDisclosure cells={[processCell("failed")]} language="en">
        <span>Stopped process details</span>
      </ConversationProcessDisclosure>,
    );

    expect(html).toContain("Tool failed 2.9s");
    expect(html).toContain("Run command");
    expect(html).not.toContain("stage");
    expect(html).toContain('data-codex-process-state="failed"');
    expect(html).not.toContain('open=""');
  });

  it("labels Chinese tool failures without implying the whole session stopped", () => {
    const html = renderToStaticMarkup(
      <ConversationProcessDisclosure cells={[processCell("failed")]} language="zh">
        <span>失败细节</span>
      </ConversationProcessDisclosure>,
    );
    expect(html).toContain("工具失败");
    expect(html).not.toContain("处理已停止");
  });

  it("keeps failure details in the expanded transcript instead of duplicating them in the summary", () => {
    const failed = {
      ...processCell("failed"),
      summary: "终端会话已结束，不能继续写入。",
    };

    const label = processLabel([failed], "zh");

    expect(label).toContain("工具失败");
    expect(label).toContain("执行命令");
    expect(label).not.toContain(failed.summary);
  });

  it("uses the same readable action labels for assistant and ordinary failures", () => {
    const failed = { ...processCell("failed"), title: "personal_assistant_action_tool" };
    expect(processLabel([failed], "zh")).toContain("处理助理请求");
    expect(processLabel([failed], "zh")).not.toContain("personal_assistant_action_tool");
    expect(processLabel([{ ...failed, toolArguments: { action: "dispatch" } }], "zh")).toContain("派遣只读任务");
    expect(processLabel([failed], "en")).toContain("Handle assistant request");
    expect(processLabel([processCell("failed")], "zh")).toContain("执行命令");
  });

  it("marks a failed tool call as recovered when the same tool succeeds later", () => {
    const failed = {
      ...processCell("failed"),
      id: "writeback-failed",
      title: "challenge_cup_iteration_writeback_tool",
    };
    const recovered = {
      ...processCell("completed"),
      id: "writeback-recovered",
      title: "challenge_cup_iteration_writeback_tool",
    };

    expect(processState([failed, recovered])).toBe("completed");
    expect(processLabel([failed, recovered], "zh")).toContain("已工作");
    expect(processLabel([failed, recovered], "zh")).not.toContain("工具失败");
  });

  it("uses canonical message order when compacted cells place an older failure last", () => {
    const olderFailure = {
      ...processCell("failed"),
      id: "writeback-failed",
      messageId: "assistant-message-35",
      title: "challenge_cup_iteration_writeback_tool",
    };
    const laterSuccess = {
      ...processCell("completed"),
      id: "writeback-recovered",
      messageId: "assistant-message-37",
      title: "challenge_cup_iteration_writeback_tool",
    };
    const messageOrder = new Map([
      ["assistant-message-35", 0],
      ["assistant-message-37", 1],
    ]);

    expect(processState([laterSuccess, olderFailure], messageOrder)).toBe("completed");
    expect(processLabel([laterSuccess, olderFailure], "zh", messageOrder)).toContain("已工作");
  });

  it("keeps a failure visible when only another tool succeeds later", () => {
    const failed = {
      ...processCell("failed"),
      id: "writeback-failed",
      title: "challenge_cup_iteration_writeback_tool",
    };
    const otherTool = {
      ...processCell("completed"),
      id: "context-completed",
      title: "challenge_cup_iteration_context_tool",
    };

    expect(processState([failed, otherTool])).toBe("failed");
    expect(processLabel([failed, otherTool], "zh")).toContain("工具失败");
    expect(processLabel([failed, otherTool], "zh")).toContain(
      "Challenge Cup Iteration Writeback",
    );
  });
});

it("counts completed searches across narration, preserving failures, answers and expanded order", () => {
  const search = { ...processCell("completed"), title: "grep_search_tool", toolLifecycleModel: undefined };
  const work = (key: string, cell: CodexTranscriptCell = search) =>
    ({ key, kind: "work" as const, tools: [cell], node: <span>{key}</span> });
  const segments = [
    work("first"), { key: "note", kind: "narration" as const, node: "progress" },
    { ...work("batch"), node: <span>second error third</span>, tools: [
      { ...search, id: "second" }, { ...search, id: "error", status: "failed" as const },
      { ...search, id: "third" },
    ] },
    { key: "answer", kind: "answer" as const, node: "answer" }, {
      ...work("tail"), node: <span>fourth live</span>, tools: [
        { ...search, id: "fourth" }, { ...search, id: "live", status: "running" as const },
      ],
    },
  ];
  const render = (expanded: boolean) => renderToStaticMarkup(
    <ConversationProcessDisclosure cells={[search]} language="zh" presentation="flow"
      segments={segments} workExpanded={expanded}>{null}</ConversationProcessDisclosure>,
  );
  const collapsed = render(false);
  expect(collapsed.match(/data-codex-tool-summary=/g)).toHaveLength(5);
  expect(collapsed).toMatch(/共 2 项.*progress.*失败.*已完成.*answer.*已完成.*进行中/);
  const expanded = render(true);
  expect(expanded).not.toContain("data-codex-tool-summary");
  expect(expanded).toMatch(/first.*progress.*second.*error.*third.*answer.*fourth.*live/);
});
