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

describe("ConversationProcessDisclosure live progress", () => {
  it("does not repeat the stage as a live activity row when no tool, reasoning, or retry is active", () => {
    const flowHtml = renderToStaticMarkup(
      <ConversationProcessDisclosure cells={[]} language="zh" presentation="flow"
        turnStreaming activeStage="model_request" turnStartedAt="2026-10-20T04:00:00Z">
        <span>折叠工作正文</span>
      </ConversationProcessDisclosure>,
    );
    expect(flowHtml).toContain('data-codex-process-stage-label="true">请求模型</span>');
    expect(flowHtml).not.toContain('data-codex-process-live-activity="true"');
    expect(flowHtml.match(/>请求模型</g)).toHaveLength(1);

    const railHtml = renderToStaticMarkup(
      <ConversationProcessDisclosure cells={[]} language="zh"
        turnStreaming activeStage="model_request" turnStartedAt="2026-10-20T04:00:00Z">
        <span>工作正文</span>
      </ConversationProcessDisclosure>,
    );
    expect(railHtml).not.toContain('data-codex-process-live-activity="true"');
    expect(railHtml.match(/>[^<]*思考中[^<]*</g)).toHaveLength(1);
  });

  it("shows the newest live reasoning line in the collapsed flow without exposing hidden work", () => {
    const reasoning: CodexTranscriptCell = {
      id: "thought-1",
      kind: "reasoning_summary",
      messageId: "m1",
      status: "running",
      tone: "running",
      text: "第一行推理\n最后一行正在检查配置\n",
      summary: "旧的两行摘要",
    };
    const html = renderToStaticMarkup(
      <ConversationProcessDisclosure cells={[reasoning]} language="zh" presentation="flow"
        turnStreaming activeStage="model_thinking">
        <p>折叠工作正文</p>
      </ConversationProcessDisclosure>,
    );
    expect(html).toContain('data-codex-process-live-activity="true"');
    expect(html).toContain('data-codex-process-live-activity-kind="reasoning"');
    expect(html).toContain("最后一行正在检查配置");
    expect(html).not.toContain("第一行推理");
    expect(html).not.toContain("旧的两行摘要");
    expect(html).toContain("折叠工作正文");
    expect(html).toContain('hidden="" inert="" aria-hidden="true"');
  });

  it("extracts a bounded tool target for the live activity instead of dumping arguments JSON", () => {
    const commandTool: CodexTranscriptCell = {
      id: "tool-command",
      kind: "tool_call",
      messageId: "m1",
      status: "running",
      tone: "running",
      title: "cli_tool",
      toolArguments: { command: "  git   status --short  ", secretPrompt: "DO_NOT_RENDER" },
    };
    const commandHtml = renderToStaticMarkup(
      <ConversationProcessDisclosure cells={[commandTool]} language="zh" presentation="flow" turnStreaming>
        <span>work</span>
      </ConversationProcessDisclosure>,
    );
    expect(commandHtml).toContain('data-codex-process-live-activity-kind="tool"');
    expect(commandHtml).toContain("执行命令 · git status --short");
    expect(commandHtml).not.toContain("DO_NOT_RENDER");
    expect(commandHtml).not.toContain("secretPrompt");

    const actionTool: CodexTranscriptCell = {
      id: "tool-action",
      kind: "tool_call",
      messageId: "m1",
      status: "running",
      tone: "running",
      title: "custom_tool",
      toolArguments: { action: "  sync   workspace  ", body: { raw: "SHOULD_NOT_APPEAR" } },
    };
    const actionHtml = renderToStaticMarkup(
      <ConversationProcessDisclosure cells={[actionTool]} language="zh" presentation="flow" turnStreaming>
        <span>work</span>
      </ConversationProcessDisclosure>,
    );
    expect(actionHtml).toContain("sync workspace");
    expect(actionHtml).not.toContain("SHOULD_NOT_APPEAR");
    expect(actionHtml).not.toContain("{&quot;");
  });

  it("deduplicates tool call counts by stable call identity", () => {
    const base = processCell("running");
    const withCall = (id: string): CodexTranscriptCell => ({
      ...base,
      id,
      toolLifecycleModel: {
        toolCalls: [{
          toolCallId: "call-same",
          rawOperationId: "op-same",
          status: "running",
          title: "cli_tool",
          rawToolName: "cli_tool",
          runtimeKind: "tool",
        }],
        terminalOperations: [],
        terminalSessions: [],
        modelObservations: [],
      },
    });
    const html = renderToStaticMarkup(
      <ConversationProcessDisclosure cells={[withCall("one"), withCall("two")]} language="zh"
        presentation="flow" turnStreaming activeStage="tool_running">
        <span>work</span>
      </ConversationProcessDisclosure>,
    );
    expect(html).toContain('data-codex-process-tool-count="1"');
    expect(html).toContain("工具 1 次");
  });

  it("renders collapsed tool groups with spinner, target, count and aggregated duration", () => {
    const now = Date.now();
    const running: CodexTranscriptCell = {
      ...processCell("running"),
      id: "tool-running",
      title: "read_file_tool",
      toolArguments: { path: "src/features/deep/app.ts" },
      toolLifecycleModel: {
        toolCalls: [{
          toolCallId: "call-running",
          rawOperationId: "op-running",
          status: "running",
          title: "read_file_tool",
          rawToolName: "read_file_tool",
          arguments: { path: "src/features/deep/app.ts" },
          runtimeKind: "tool",
          timestamp: new Date(now - 10_000).toISOString(),
        }],
        terminalOperations: [],
        terminalSessions: [],
        modelObservations: [],
      },
    };
    const completedOne = processCell("completed");
    const completedTwo = { ...processCell("completed"), id: "tool-completed-two" };
    const html = renderToStaticMarkup(
      <ConversationProcessDisclosure
        cells={[completedOne, completedTwo, running]}
        language="zh"
        presentation="flow"
        turnStreaming
        activeStage="tool_running"
        segments={[
          { key: "work:done", kind: "work", tools: [completedOne, completedTwo], node: <span>done</span> },
          { key: "work:live", kind: "work", tools: [running], node: <span>live</span> },
        ]}
      >
        {null}
      </ConversationProcessDisclosure>,
    );
    expect(html).toContain('data-codex-tool-summary-state="completed"');
    expect(html).toContain("已完成");
    expect(html).toContain("共 2 项");
    expect(html).toContain("5.8s");
    expect(html).toContain('data-codex-tool-summary-state="running"');
    expect(html).toContain("读取文件");
    expect(html).toContain("app.ts");
    expect(html).toContain("进行中");
    expect(html).toContain("animate-spin");
  });

  it("keeps failed collapsed tool groups visibly marked", () => {
    const failed = { ...processCell("failed"), id: "tool-failed" };
    const html = renderToStaticMarkup(
      <ConversationProcessDisclosure
        cells={[failed]}
        language="zh"
        presentation="flow"
        workExpanded={false}
        segments={[{ key: "work:failed", kind: "work", tools: [failed], node: <span>failed</span> }]}
      >
        {null}
      </ConversationProcessDisclosure>,
    );
    expect(html).toContain('data-codex-tool-summary-state="failed"');
    expect(html).toContain("失败");
    expect(styles.toolSummaryFailed).toContain("state-error");
  });

  it("surfaces counted retries only from the visible threshold", () => {
    const retryItems = (attempt: number) => [{
      id: "retry-1",
      itemId: "retry-1",
      version: 3,
      sessionId: "s1",
      turnId: "t1",
      type: "retry",
      status: "running",
      revision: 1,
      sequence: 1,
      attempt,
      targetItemId: "request-1",
      reason: `第 ${attempt}/5 次；原因：server_error。`,
      metadata: { maxAttempts: 5 },
      terminal: false,
    }];
    const below = renderToStaticMarkup(
      <ConversationProcessDisclosure cells={[]} language="zh" presentation="flow"
        turnStreaming activeStage="model_retry" turnItems={retryItems(2) as never}>
        <span>work</span>
      </ConversationProcessDisclosure>,
    );
    expect(below).toContain("请求重试");
    expect(below).not.toContain("2/5");

    const visible = renderToStaticMarkup(
      <ConversationProcessDisclosure cells={[]} language="zh" presentation="flow"
        turnStreaming activeStage="model_retry" turnItems={retryItems(3) as never}>
        <span>work</span>
      </ConversationProcessDisclosure>,
    );
    expect(visible).toContain("第 3/5 次重试");
    expect(visible).toContain('data-codex-process-live-activity-kind="retry"');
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
