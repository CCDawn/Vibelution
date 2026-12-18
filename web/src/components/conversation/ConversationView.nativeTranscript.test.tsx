import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Window } from "happy-dom";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import type { ConversationMessage } from "../../api/types";
import { ConversationView } from "./ConversationView";
import conversationViewSource from "./ConversationView.tsx?raw";
import toolActivityStyles from "./ConversationToolActivity.styles";
import styles from "./ConversationView.styles";

// These cases pin the long-thought contract: settled units stay folded.
// Short-thought expansion is covered by its own dedicated test.
vi.mock("./thoughtExpansionPolicy", () => ({ SHORT_THOUGHT_MAX_CHARS: 0 }));

function renderConversation(
  messages: ConversationMessage[],
  processDisplayMode: "answer" | "trace" = "trace",
  companionMode = false,
  overrides: Partial<React.ComponentProps<typeof ConversationView>> = {},
  dictionarySeed?: { zh: Record<string, string>; en: Record<string, string> },
) {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
    },
  });
  if (dictionarySeed) {
    queryClient.setQueryData(["i18n", "dictionary-domains", "core,chat"], dictionarySeed);
  }
  return renderToStaticMarkup(
    <QueryClientProvider client={queryClient}>
      <ConversationView
        sessionId="session-1"
        title="Session"
        phase="ready"
        messages={messages}
        showHeader={false}
        showSessionOverview={false}
        showComposer={false}
        processDisplayMode={processDisplayMode}
        companionMode={companionMode}
        assistantDisplayName="洛天依"
        assistantAvatarImageUrl="/avatars/luotianyi.png"
        assistantAvatarFallback="洛"
        composerValue=""
        composerPlaceholder="Type"
        composerDisabled={false}
        composerPending={false}
        defaultFileContext="workspace"
        onComposerChange={() => undefined}
        onSubmit={() => undefined}
        onStop={() => undefined}
        onClear={() => undefined}
        onJumpToLatest={() => undefined}
        onCreateNewSession={() => undefined}
        {...overrides}
      />
    </QueryClientProvider>,
  );
}

function transcriptDom(html: string) {
  const parsedDocument = new Window().document;
  parsedDocument.body.innerHTML = html;
  return parsedDocument.body;
}

function expectNativeThoughts(html: string, itemIds: string[]) {
  const body = transcriptDom(html);
  expect(body.querySelector('[data-codex-process-thought-toggle]')).toBeNull();
  expect([...body.querySelectorAll("button")].some(button => button.textContent === "显示思考" || button.textContent === "收起思考")).toBe(false);
  const thoughts = [...body.querySelectorAll("[data-thought-section]")];
  expect(thoughts.map(section => section.getAttribute("data-conversation-part-key"))).toEqual(itemIds);
  for (const thought of thoughts) {
    expect(thought.getAttribute("data-thought-expanded")).toBe("false");
    expect(thought.querySelector("button")?.getAttribute("aria-expanded")).toBe("false");
    expect(thought.querySelector('[data-thought-scroll-body="true"]')).toBeNull();
    // Only the outer work record may hide the row; each native thought keeps its own header.
    const wrapper = thought.closest('[data-codex-flow-thought="true"]')!;
    expect(wrapper).toBeTruthy();
    expect(wrapper.hasAttribute("hidden") || wrapper.hasAttribute("inert") || wrapper.getAttribute("aria-hidden") === "true").toBe(false);
  }
  return thoughts;
}

describe("ConversationView native Codex transcript surface", () => {
  it.each(["stale_work_run_worker_gone", "needs_continue", "paused_limit"])("keeps %s diagnostics visible without claiming a user stop", (reason) => {
    const message: ConversationMessage & { turnState: string } = {
      id: `assistant-interrupted-${reason}`, role: "assistant", turnId: `turn-${reason}`,
      timestamp: "2026-12-03T02:00:00Z", status: "interrupted", turnState: "interrupted",
      metadata: { interrupted: true, recoveredFromLiveOutputCheckpoint: reason === "stale_work_run_worker_gone" },
      turnItems: [{
        id: "interrupted-tool", itemId: "interrupted-tool", version: 3,
        sessionId: "session-1", turnId: `turn-${reason}`, type: "tool_call",
        callId: "interrupted-call", toolName: "read_file_tool", input: "{}",
        status: "completed", revision: 1, sequence: 1, terminal: true,
      }],
    };
    const body = transcriptDom(renderConversation([message]));
    expect(body.textContent).not.toContain("已停止");
    expect(body.querySelector('[data-codex-process-work-expanded="true"]')).toBeTruthy();
    expect(body.querySelector('[data-codex-process-disclosure] [role="status"]')).toBeNull();
  });

  it.each(["completed", "failed"] as const)("keeps %s tool groups directly under their work disclosure", (status) => {
    const html = renderConversation([{
      id: `assistant-work-groups-${status}`,
      role: "assistant",
      timestamp: "2026-11-06T02:00:00Z",
      turnId: `turn-work-groups-${status}`,
      status,
      turnItems: [
        ...["read_file_tool", "grep_search_tool", "read_file_tool"].map((toolName, index) => ({
          id: `work-group-${index}`,
          itemId: `work-group-${index}`,
          version: 3 as const,
          sessionId: "session-1",
          turnId: `turn-work-groups-${status}`,
          type: "tool_call" as const,
          callId: `work-call-${index}`,
          toolName,
          input: JSON.stringify({ path: `file-${index}.ts`, pattern: "work" }),
          status: index === 1 ? status : "completed" as const,
          revision: 1,
          sequence: index + 1,
          terminal: true,
        })),
        {
          id: "work-groups-answer", itemId: "work-groups-answer", version: 3,
          sessionId: "session-1", turnId: `turn-work-groups-${status}`,
          type: "agent_message", phase: "final_answer", text: "WORK_GROUP_FINAL",
          status: "completed", revision: 1, sequence: 4, terminal: true,
        },
      ],
    }]);
    const body = transcriptDom(html);
    expect(body.querySelector('[data-codex-process-presentation="flow"]')).toBeTruthy();
    expect(body.querySelector('[data-codex-tool-activity-category-group="true"]')).toBeTruthy();
    expect(body.querySelector('[data-codex-tool-activity-group="true"]')).toBeNull();
    expect(body.textContent).not.toContain("运行了 3 个工具");
    expect(body.textContent).toContain("WORK_GROUP_FINAL");
    if (status === "failed") {
      expect(body.querySelector('[data-codex-tool-status-kind="failed"]')).toBeTruthy();
      expect(body.querySelector('[data-codex-process-work-expanded="true"]')).toBeTruthy();
    }
  });

  it("renders the derived todo checklist card above the process trail", () => {
    const html = renderConversation([
      {
        id: "assistant-todo",
        role: "assistant",
        timestamp: "2026-09-16T10:00:00Z",
        turnId: "turn-todo",
        status: "running",
        turnItems: [
          {
            id: "tool-todo-r1",
            itemId: "tool-todo",
            version: 3,
            sessionId: "session-1",
            turnId: "turn-todo",
            type: "tool_call",
            status: "completed",
            revision: 1,
            sequence: 1,
            callId: "call-todo-1",
            toolName: "todo_write",
            input: JSON.stringify({
              todos: [
                { content: "审查契约", activeForm: "正在审查契约", status: "completed" },
                { content: "补齐回归测试", activeForm: "正在补齐回归测试", status: "in_progress" },
              ],
            }),
          },
          {
            id: "answer-r1",
            itemId: "answer",
            version: 3,
            sessionId: "session-1",
            turnId: "turn-todo",
            type: "agent_message",
            phase: "final_answer",
            status: "running",
            revision: 1,
            sequence: 2,
            text: "正在推进。",
          },
        ],
      },
    ]);

    expect(html).toContain("任务清单");
    expect(html).not.toContain('data-testid="todo-checklist-items"');
    expect(html).toContain('data-testid="todo-checklist-toggle"');
    expect(html).toContain(">1/2<");
    expect(html).not.toContain('data-testid="todo-checklist-warning"');
  });

  it("does not render a todo checklist card when the turn has no todo_write call", () => {
    const html = renderConversation([
      {
        id: "assistant-no-todo",
        role: "assistant",
        timestamp: "2026-09-16T10:00:00Z",
        turnId: "turn-no-todo",
        status: "running",
        turnItems: [{
          id: "answer-no-todo",
          itemId: "answer-no-todo",
          version: 3,
          sessionId: "session-1",
          turnId: "turn-no-todo",
          type: "agent_message",
          phase: "final_answer",
          status: "running",
          revision: 1,
          sequence: 1,
          text: "普通回答。",
        }],
      },
    ]);

    expect(html).not.toContain("任务清单");
    expect(html).not.toContain("todo-checklist-counter");
  });

  it("collapses an in-flight companion turn to one 微信式 typing status", () => {
    const html = renderConversation([
      {
        id: "assistant-companion-thinking",
        role: "assistant",
        timestamp: "2026-08-09T17:14:00Z",
        turnId: "turn-companion-thinking",
        status: "running",
        turnItems: [
          {
            id: "companion-reasoning-r1",
            itemId: "companion-reasoning",
            version: 3,
            sessionId: "session-1",
            turnId: "turn-companion-thinking",
            type: "reasoning",
            status: "running",
            revision: 1,
            sequence: 1,
            terminal: false,
            text: "这段内部推理不能出现在虚拟人的聊天里。",
          },
          {
            id: "companion-tool-r1",
            itemId: "companion-tool",
            version: 3,
            sessionId: "session-1",
            turnId: "turn-companion-thinking",
            type: "tool_call",
            callId: "call-companion",
            toolName: "private_tool",
            status: "running",
            revision: 1,
            sequence: 2,
            terminal: false,
          },
        ],
      },
    ], "trace", true);

    expect(html).toContain('data-companion-typing-status="true"');
    expect(html).toContain("正在输入…");
    expect(html.match(/正在输入…/g)).toHaveLength(1);
    expect(html).not.toContain('data-agent-message-id="assistant-companion-thinking"');
    expect(html).not.toContain("这段内部推理不能出现在虚拟人的聊天里");
    expect(html).not.toContain("private_tool");
    expect(html).not.toContain("状态");
    expect(html).not.toContain("思考中");
    expect(html).not.toContain("处理中");
  });

  it("aligns the companion typing status with the assistant message body rail", () => {
    const html = renderConversation([{
      id: "assistant-companion-typing-alignment",
      role: "assistant",
      timestamp: "2026-08-09T17:14:00Z",
      turnId: "turn-companion-typing-alignment",
      status: "running",
      turnItems: [{
        id: "companion-typing-alignment-r1",
        itemId: "companion-typing-alignment",
        version: 3,
        sessionId: "session-1",
        turnId: "turn-companion-typing-alignment",
        type: "reasoning",
        status: "running",
        revision: 1,
        sequence: 1,
        terminal: false,
        text: "这段内部推理仍然隐藏。",
      }],
    }], "trace", true);

    expect(html).toContain('data-companion-typing-rail="assistant"');
    expect(html).toContain('src="/avatars/luotianyi.png"');
    expect(html).toContain('data-companion-typing-avatar="true"');
    expect(html).toContain(styles.companionTypingTurn);
    expect(html).toContain(styles.companionTypingContent);
    expect(styles.companionTypingTurn).toContain("max-w-[760px]");
    expect(styles.companionTypingTurn).toContain("justify-self-center");
    expect(styles.companionTypingTurn).toContain("grid-cols-[2rem_minmax(0,1fr)]");
    expect(styles.companionTypingContent).toContain("col-start-2");
  });

  it("removes the companion typing status as soon as a final answer starts streaming", () => {
    const html = renderConversation([
      {
        id: "assistant-companion-answering",
        role: "assistant",
        timestamp: "2026-08-09T17:14:00Z",
        turnId: "turn-companion-answering",
        status: "running",
        turnItems: [{
          id: "companion-answer-r1",
          itemId: "companion-answer",
          version: 3,
          sessionId: "session-1",
          turnId: "turn-companion-answering",
          type: "agent_message",
          phase: "final_answer",
          status: "running",
          revision: 1,
          sequence: 1,
          terminal: false,
          text: "我已经开始回复你了。",
        }],
      },
    ], "trace", true);

    expect(html).toContain("我已经开始回复你了。");
    expect(html).not.toContain('data-companion-typing-status="true"');
    expect(html).not.toContain('data-codex-transcript-cell-kind="reasoning_summary"');
  });

  it("keeps terminal companion errors visible without leaving a typing status", () => {
    const html = renderConversation([
      {
        id: "assistant-companion-error",
        role: "assistant",
        timestamp: "2026-08-09T17:14:00Z",
        turnId: "turn-companion-error",
        status: "failed",
        turnItems: [{
          id: "companion-error-r1",
          itemId: "companion-error",
          version: 3,
          sessionId: "session-1",
          turnId: "turn-companion-error",
          type: "error",
          code: "provider_error",
          status: "failed",
          revision: 1,
          sequence: 1,
          terminal: true,
          text: "这次没有连上模型。",
        }],
      },
    ], "trace", true);

    expect(html).toContain("这次没有连上模型。");
    expect(html).not.toContain('data-companion-typing-status="true"');
  });

  it("shows one companion reply and does not repeat it in the follow-up", () => {
    const fullReply = "今天有点累，想早点休息。";
    const turnItem = (
      itemId: string,
      type: "reasoning" | "agent_message",
      text: string,
      sequence: number,
      phase?: "commentary" | "final_answer",
    ) => ({
      id: `${itemId}:1`,
      itemId,
      version: 3 as const,
      sessionId: "session-1",
      turnId: "turn-companion-repeat",
      type,
      ...(phase ? { phase } : {}),
      status: "completed" as const,
      revision: 1,
      sequence,
      terminal: true,
      text,
    });
    const first = {
      id: "assistant-companion-repeat",
      role: "assistant" as const,
      timestamp: "2026-10-14T03:00:00Z",
      turnId: "turn-companion-repeat",
      status: "completed" as const,
      turnItems: [
        turnItem("companion-reason", "reasoning", "这段内部推理不能出现在虚拟人的聊天里。", 1),
        turnItem("companion-note", "agent_message", "先在心里过一遍。", 2, "commentary"),
        turnItem("companion-partial", "agent_message", "今天有点累", 3, "final_answer"),
        turnItem("companion-final", "agent_message", fullReply, 4, "final_answer"),
      ],
    };
    const followup = {
      id: "assistant-companion-followup",
      role: "assistant" as const,
      timestamp: "2026-10-14T03:01:00Z",
      turnId: "turn-companion-followup",
      status: "completed" as const,
      turnItems: [
        turnItem("followup-final", "agent_message", fullReply, 1, "final_answer"),
      ],
    };
    const continued = {
      id: "assistant-companion-continued",
      role: "assistant" as const,
      timestamp: "2026-10-14T03:02:00Z",
      turnId: "turn-companion-continued",
      status: "completed" as const,
      turnItems: [
        turnItem("continued-final", "agent_message", `${fullReply}明天再聊。`, 1, "final_answer"),
      ],
    };

    const html = renderConversation([first, followup, continued], "trace", true);
    expect(html.split(fullReply).length - 1).toBe(1);
    expect(html).toContain("明天再聊。");
    expect(html).not.toContain("这段内部推理不能出现在虚拟人的聊天里。");
    expect(html).not.toContain("先在心里过一遍。");
    expect(html).not.toContain('data-codex-transcript-cell-kind="reasoning_summary"');

    const ordinary = renderConversation([first], "trace", false);
    expectNativeThoughts(ordinary, ["companion-reason"]);
    expect(ordinary).toContain("先在心里过一遍。");
    expect(html).not.toContain("显示思考");
  });

  it("keeps live ordinary Agent thought headers and their summary visible without companion typing UI", () => {
    const html = renderConversation([
      {
        id: "assistant-agent-thinking",
        role: "assistant",
        timestamp: "2026-08-09T17:14:00Z",
        turnId: "turn-agent-thinking",
        status: "running",
        turnItems: [{
          id: "agent-reasoning-r1",
          itemId: "agent-reasoning",
          version: 3,
          sessionId: "session-1",
          turnId: "turn-agent-thinking",
          type: "reasoning",
          status: "running",
          revision: 1,
          sequence: 1,
          terminal: false,
          text: "普通 Agent 的原生思考轨迹仍然可见。",
        }],
      },
    ]);

    const thoughts = expectNativeThoughts(html, ["agent-reasoning"]);
    expect(thoughts[0].querySelector('[data-thought-streaming-summary="true"]')?.textContent).toBe("普通 Agent 的原生思考轨迹仍然可见。");
    expect(html).not.toContain('data-companion-typing-status="true"');
    expect(html).not.toContain('data-companion-typing-rail="assistant"');
  });

  it("does not render internal pipeline text when native transcripts carry it as assistant markdown", () => {
    const statusText = "context_prepare\n正在准备对话上下文...\n\nagent_prepare\n正在唤起对话 agent...\n\nmodel_request\n正在请求模型，等待首个响应片段...\n\nretrying\n模型连接正在重试...\n第 1/5 次；原因：server_error。本轮仍在继续，请不要重复提交。";
    const html = renderConversation([
      {
        id: "user-message",
        role: "user",
        content: "你好",
        timestamp: "2026-07-08T17:01:00Z",
      },
      {
        id: "assistant-native-status-markdown",
        role: "assistant",
        content: statusText,
        timestamp: "2026-07-08T17:01:05Z",
        codexTranscript: {
          version: 1,
          source: "native",
          messageId: "assistant-native-status-markdown",
          cells: [
            {
              id: "native-status-markdown",
              kind: "assistant_markdown",
              messageId: "assistant-native-status-markdown",
              status: "completed",
              tone: "neutral",
              text: statusText,
            },
          ],
        },
      },
    ]);

    expect(html).toContain("你好");
    expect(html).not.toContain("context_prepare");
    expect(html).not.toContain("agent_prepare");
    expect(html).not.toContain("model_request");
    expect(html).not.toContain("retrying");
    expect(html).not.toContain("正在准备对话上下文");
    expect(html).not.toContain("模型连接正在重试");
    expect(html).not.toContain('data-codex-transcript-cell-kind="assistant_markdown"');
  });

  it("does not render stale native assistant transcript cells on user messages", () => {
    const html = renderConversation([
      {
        id: "user-native-stale",
        role: "user",
        content: "用户消息不应重复显示",
        timestamp: "2026-07-07T11:00:00Z",
        codexTranscript: {
          version: 1,
          source: "native",
          messageId: "user-native-stale",
          cells: [
            {
              id: "user-native-stale-assistant-markdown",
              kind: "assistant_markdown",
              messageId: "user-native-stale",
              status: "completed",
              tone: "neutral",
              text: "用户消息不应重复显示",
            },
          ],
        },
      },
    ]);

    expect(html.match(/用户消息不应重复显示/g)).toHaveLength(1);
    expect(html).not.toContain('data-codex-transcript-surface="true"');
    expect(html).not.toContain('data-codex-transcript-cell-kind="assistant_markdown"');
  });

  it("keeps completed thought cells terminal while the overall turn is still streaming", () => {
    const html = renderConversation([
      {
        id: "assistant-thought-lifecycle",
        role: "assistant",
        timestamp: "2026-08-09T17:14:00Z",
        turnId: "turn-thought-lifecycle",
        status: "running",
        turnItems: [
          {
            id: "thought-completed-r1",
            itemId: "thought-completed",
            version: 3,
            sessionId: "session-1",
            turnId: "turn-thought-lifecycle",
            type: "reasoning",
            status: "completed",
            revision: 1,
            sequence: 1,
            terminal: true,
            text: "已经完成的历史思考。",
          },
          {
            id: "thought-running-r1",
            itemId: "thought-running",
            version: 3,
            sessionId: "session-1",
            turnId: "turn-thought-lifecycle",
            type: "reasoning",
            status: "running",
            revision: 1,
            sequence: 2,
            terminal: false,
            text: "当前仍在进行的思考。",
          },
        ],
      },
    ]);

    const thoughts = expectNativeThoughts(html, ["thought-completed", "thought-running"]);
    expect(thoughts).toHaveLength(2);
    expect(thoughts[0].getAttribute("data-codex-transcript-cell-status")).toBe("completed");
    expect(thoughts[0].textContent).toContain("深度思考");
    expect(thoughts[0].textContent).not.toContain("思考中");
    expect(thoughts[1].getAttribute("data-codex-transcript-cell-status")).toBe("running");
    expect(thoughts[1].textContent).toContain("深度思考");
    expect(thoughts[1].querySelector('[data-thought-streaming-summary="true"]')?.textContent).toBe("当前仍在进行的思考。");
  });

  it("ends stale thinking and keeps accumulated progress out of the final response", () => {
    const texts = ["我先摸清当前工作区和最近进展，再给结论。", "我先确认研究载体在哪，再谈进展。"];
    const base = { version: 3 as const, sessionId: "session-1", turnId: "turn-progress-boundary", revision: 1 };
    const html = renderConversation([{
      id: "assistant-progress-boundary", role: "assistant", timestamp: "2026-10-15T01:00:00Z",
      turnId: base.turnId, status: "running", turnItems: [
        { ...base, id: "thought", itemId: "thought", sequence: 1, type: "reasoning", status: "running", terminal: false, text: "检查状态边界。" },
        { ...base, id: "progress-1", itemId: "progress-1", sequence: 2, type: "agent_message", phase: "commentary", status: "completed", terminal: true, text: texts[0] },
        { ...base, id: "tool", itemId: "tool", sequence: 3, type: "tool_call", status: "completed", terminal: true, callId: "call-1", toolName: "read_file_tool", output: "读取完成。" },
        { ...base, id: "progress-2", itemId: "progress-2", sequence: 4, type: "agent_message", phase: "commentary", status: "completed", terminal: true, text: texts[1] },
        { ...base, id: "cached-answer", itemId: "cached-answer", sequence: 5, type: "agent_message", phase: "final_answer", status: "running", terminal: false, text: texts.join(" ") },
      ],
    }]);
    expect(html).not.toContain('data-codex-final-response="true"');
    expect(html.match(/data-codex-progress-cell="true"/g)).toHaveLength(2);
    expect(html.match(/>处理中</g)).toHaveLength(1);
    expect(html).not.toContain('data-codex-process-live-activity="true"');
    expect(html).toContain("深度思考");
    expectNativeThoughts(html, ["thought"]);
    expect(html.indexOf(texts[0])).toBeLessThan(html.indexOf('data-conversation-part-key="tool"'));
    expect(html.indexOf('data-conversation-part-key="tool"')).toBeLessThan(html.indexOf(texts[1]));
  });

  it("does not derive individual thought streaming from the whole assistant turn", () => {
    expect(conversationViewSource).not.toContain(
      'input.status === "running" || input.status === "pending" || assistantTurnIsStreaming(message)',
    );
    expect(conversationViewSource).not.toContain(
      'item.status === "running" || item.status === "pending" || assistantTurnIsStreaming(message)',
    );
  });

  it("keeps commentary visible without a progress heading beside collapsed settled thoughts", () => {
    const html = renderConversation([
      {
        id: "assistant-commentary-reasoning-labels",
        role: "assistant",
        timestamp: "2026-08-13T18:00:00Z",
        turnId: "turn-commentary-reasoning-labels",
        status: "completed",
        turnItems: [
          {
            id: "reasoning-label:0",
            itemId: "reasoning-label",
            version: 3,
            sessionId: "session-1",
            turnId: "turn-commentary-reasoning-labels",
            type: "reasoning",
            status: "completed",
            revision: 0,
            sequence: 1,
            terminal: true,
            text: "这是模型推理摘要。",
          },
          {
            id: "commentary-label:0",
            itemId: "commentary-label",
            version: 3,
            sessionId: "session-1",
            turnId: "turn-commentary-reasoning-labels",
            type: "agent_message",
            phase: "commentary",
            status: "completed",
            revision: 0,
            sequence: 2,
            terminal: true,
            text: "这是对用户可见的进展说明。",
          },
        ],
      },
    ]);

    expectNativeThoughts(html, ["reasoning-label"]);
    const commentary = transcriptDom(html).querySelector('[data-codex-progress-cell="true"]')!;
    expect(commentary.textContent).toBe("这是对用户可见的进展说明。");
    expect(commentary.closest('[hidden], [inert], [aria-hidden="true"]')).toBeNull();
    expect(commentary.querySelector("button, summary, h1, h2, h3")).toBeNull();
  });

  it("renders full commentary in the flow and drops the copy the answer repeats", () => {
    const repeated = "我已经定位到问题并完成修复，接下来运行定向测试验证没有回归。";
    const html = renderConversation([
      {
        id: "assistant-progress-lane",
        role: "assistant",
        timestamp: "2026-09-11T06:00:00Z",
        turnId: "turn-progress-lane",
        status: "completed",
        turnItems: [
          {
            id: "reasoning-lane:0",
            itemId: "reasoning-lane",
            version: 3,
            sessionId: "session-1",
            turnId: "turn-progress-lane",
            type: "reasoning",
            status: "completed",
            revision: 0,
            sequence: 1,
            terminal: true,
            text: "这是内部推理，不占进展位置。",
          },
          {
            id: "progress-lane:0",
            itemId: "progress-lane",
            version: 3,
            sessionId: "session-1",
            turnId: "turn-progress-lane",
            type: "agent_message",
            phase: "commentary",
            status: "completed",
            revision: 0,
            sequence: 2,
            terminal: true,
            text: "先检查配置，再运行回归测试。",
          },
          {
            id: "progress-dup:0",
            itemId: "progress-dup",
            version: 3,
            sessionId: "session-1",
            turnId: "turn-progress-lane",
            type: "agent_message",
            phase: "commentary",
            status: "completed",
            revision: 0,
            sequence: 3,
            terminal: true,
            text: repeated,
          },
          {
            id: "answer-progress:0",
            itemId: "answer-progress",
            version: 3,
            sessionId: "session-1",
            turnId: "turn-progress-lane",
            type: "agent_message",
            phase: "final_answer",
            status: "completed",
            revision: 0,
            sequence: 4,
            terminal: true,
            text: repeated,
          },
        ],
      },
    ]);

    expect(html).toContain('data-codex-progress-cell="true"');
    expect(html).toContain("先检查配置，再运行回归测试。");
    expect(html).toContain('data-codex-progress-clamped="false"');
    expect(html).not.toContain("line-clamp-3");
    // The progress copy that repeats the final answer must paint once.
    expect(html.split(repeated).length - 1).toBe(1);
    expectNativeThoughts(html, ["reasoning-lane"]);
  });

  it("keeps short and long commentary fully visible without requiring a second toggle", () => {
    const shortText = "先检查配置，再运行回归测试。";
    const longText = "先检查本地配置与缓存，再运行定向回归测试，确认没有新的回归，并补齐证据。".repeat(7);
    const html = renderConversation([
      {
        id: "assistant-progress-toggle",
        role: "assistant",
        timestamp: "2026-09-11T06:10:00Z",
        turnId: "turn-progress-toggle",
        status: "completed",
        turnItems: [
          {
            id: "progress-short:0",
            itemId: "progress-short",
            version: 3,
            sessionId: "session-1",
            turnId: "turn-progress-toggle",
            type: "agent_message",
            phase: "commentary",
            status: "completed",
            revision: 0,
            sequence: 1,
            terminal: true,
            text: shortText,
          },
          {
            id: "progress-long:0",
            itemId: "progress-long",
            version: 3,
            sessionId: "session-1",
            turnId: "turn-progress-toggle",
            type: "agent_message",
            phase: "commentary",
            status: "completed",
            revision: 0,
            sequence: 2,
            terminal: true,
            text: longText,
          },
        ],
      },
    ]);

    const shortTextIndex = html.indexOf(shortText);
    const shortSection = html.slice(
      html.lastIndexOf("<section", shortTextIndex),
      html.indexOf("</section>", shortTextIndex),
    );
    expect(shortSection).toContain('data-codex-progress-expandable="false"');
    expect(shortSection).toContain('data-codex-progress-body="true"');
    expect(shortSection).toContain('data-codex-progress-clamped="false"');
    expect(shortSection).not.toContain("aria-expanded");

    const longTextIndex = html.indexOf(longText);
    const longSection = html.slice(
      html.lastIndexOf("<section", longTextIndex),
      html.indexOf("</section>", longTextIndex),
    );
    expect(longSection).toContain('data-codex-progress-expandable="false"');
    expect(longSection).toContain('data-codex-progress-clamped="false"');
    expect(longSection).not.toContain("aria-expanded");
    expect(longSection).not.toContain("line-clamp");
    expect(longTextIndex).toBeGreaterThan(shortTextIndex);
  });

  it("shows long live commentary in full with its live status and no progress heading", () => {
    const longText = "先检查本地配置与缓存，再运行定向回归测试，确认没有新的回归，并补齐证据。".repeat(7);
    const html = renderConversation([
      {
        id: "assistant-live-progress",
        role: "assistant",
        timestamp: "2026-09-11T06:20:00Z",
        turnId: "turn-live-progress",
        status: "running",
        turnItems: [
          {
            id: "progress-live:0",
            itemId: "progress-live",
            version: 3,
            sessionId: "session-1",
            turnId: "turn-live-progress",
            type: "agent_message",
            phase: "commentary",
            status: "running",
            revision: 0,
            sequence: 1,
            terminal: false,
            text: longText,
          },
        ],
      },
    ]);

    const textIndex = html.indexOf(longText);
    const progressSection = html.slice(
      html.lastIndexOf("<section", textIndex),
      html.indexOf("</section>", textIndex),
    );
    expect(progressSection).toContain('data-codex-transcript-cell-status="running"');
    expect(progressSection).toContain('role="status"');
    expect(progressSection).toContain('data-codex-progress-clamped="false"');
    expect(progressSection).not.toContain("line-clamp");
    expect(progressSection).toContain('data-codex-progress-body="true"');
    const commentary = transcriptDom(html).querySelector('[data-codex-progress-cell="true"]')!;
    expect(commentary.textContent).toBe(longText);
    expect(commentary.closest('[hidden], [inert], [aria-hidden="true"]')).toBeNull();
  });

  it("renders context compression outcomes in their canonical event order", () => {
    const marker = (
      turnId: string,
      code: string,
      title: string,
      text: string,
      status: "completed" | "failed",
    ): ConversationMessage => ({
      id: `${turnId}-message`,
      role: "assistant",
      timestamp: "2026-08-13T18:00:00Z",
      turnId,
      status,
      turnItems: [{
        id: `${turnId}-marker:0`,
        itemId: `${turnId}-marker`,
        version: 3,
        sessionId: "session-1",
        turnId,
        type: "status",
        code,
        title,
        text,
        status,
        revision: 0,
        sequence: 1,
        terminal: true,
        diagnosticSummary: { kind: "context_compression_marker", status: code },
      }],
    });
    const html = renderConversation([
      marker("turn-applied", "context_compression_applied", "上下文已压缩", "节省 5,800 tokens", "completed"),
      marker("turn-skipped", "context_compression_skipped_low_savings", "压缩未应用 · 收益不足", "保留原上下文", "completed"),
      marker("turn-failed", "context_compression_failed_preserved", "压缩失败 · 已保留原上下文", "RuntimeError", "failed"),
    ], "trace", false, {}, {
      zh: {
        compressionDividerApplied: "上下文已压缩",
        compressionDividerSkipped: "压缩未应用 · 收益不足",
        compressionDividerFailed: "压缩失败 · 已保留原上下文",
      },
      en: {
        compressionDividerApplied: "Context compacted",
        compressionDividerSkipped: "Compaction skipped · low savings",
        compressionDividerFailed: "Compaction failed · original context preserved",
      },
    });

    const applied = html.indexOf("上下文已压缩");
    const failed = html.indexOf("压缩失败 · 已保留原上下文");
    expect(applied).toBeGreaterThan(-1);
    expect(failed).toBeGreaterThan(applied);
    // Low-savings skips stay hidden instead of adding a visible timeline row.
    expect(html).not.toContain("压缩未应用 · 收益不足");
    expect(html).toContain('data-conversation-compression-divider="skipped_low_savings"');
    expect(html).not.toContain("context_compression_applied");
    expect(html).not.toContain("context_compression_skipped_low_savings");
    expect(html).not.toContain("context_compression_failed_preserved");
  });

  it("renders compression checkpoints as quiet inline chips without token numbers", () => {
    const marker = (
      turnId: string,
      code: string,
      status: "completed" | "failed",
    ): ConversationMessage => ({
      id: `${turnId}-message`,
      role: "assistant",
      timestamp: "2026-08-13T18:00:00Z",
      turnId,
      status,
      turnItems: [{
        id: `${turnId}-marker:0`,
        itemId: `${turnId}-marker`,
        version: 3,
        sessionId: "session-1",
        turnId,
        type: "status",
        code,
        title: code,
        text: "节省 5,800 tokens",
        status,
        revision: 0,
        sequence: 1,
        terminal: true,
        diagnosticSummary: { kind: "context_compression_marker", status: code },
      }],
    });
    const html = renderConversation([
      marker("turn-applied", "context_compression_applied", "completed"),
      marker("turn-skipped", "context_compression_skipped_low_savings", "completed"),
      marker("turn-failed", "context_compression_failed_preserved", "failed"),
    ], "trace", false, {}, {
      zh: {
        compressionDividerApplied: "上下文已压缩",
        compressionDividerSkipped: "压缩未应用 · 收益不足",
        compressionDividerFailed: "压缩失败 · 已保留原上下文",
      },
      en: {
        compressionDividerApplied: "Context compacted",
        compressionDividerSkipped: "Compaction skipped · low savings",
        compressionDividerFailed: "Compaction failed · original context preserved",
      },
    });

    // One checkpoint marker per outcome; skipped is a hidden zero-height placeholder.
    expect(html.match(/data-conversation-compression-divider="applied"/g)?.length).toBe(1);
    expect(html.match(/data-conversation-compression-divider="skipped_low_savings"/g)?.length).toBe(1);
    expect(html.match(/data-conversation-compression-divider="failed_preserved"/g)?.length).toBe(1);
    // Quiet chip chrome: no full-width hairline rules.
    expect(html).toContain("compressionChip");
    expect(html).not.toContain("turnDividerRule");
    expect(html).not.toContain("压缩未应用 · 收益不足");
    expect(html).toContain('data-conversation-compression-divider="failed_preserved"');
    // The token-saving numbers are timeline bookkeeping, never transcript copy.
    expect(html).not.toContain("节省 5,800 tokens");
    expect(html).not.toContain("5,800");
    expect(html).not.toContain("data-agent-message-id=");
    expect(html).not.toContain("data-active-turn-stage=");
    // Generic status-cell chrome no longer applies to checkpoints.
    expect(html).not.toContain(">状态</span>");
  });

  it("leaves no empty avatar or status row for a marker-only skipped compression", () => {
    const html = renderConversation([{
      id: "assistant-skipped-only",
      role: "assistant",
      timestamp: "2026-08-13T18:00:00Z",
      turnId: "turn-skipped-only",
      status: "completed",
      turnItems: [{
        id: "skipped-only-marker:0",
        itemId: "skipped-only-marker",
        version: 3,
        sessionId: "session-1",
        turnId: "turn-skipped-only",
        type: "status",
        code: "context_compression_skipped_low_savings",
        title: "checkpoint bookkeeping",
        text: "保留原上下文",
        status: "completed",
        revision: 0,
        sequence: 1,
        terminal: true,
        diagnosticSummary: { kind: "context_compression_marker", status: "skipped_low_savings" },
      }],
    }], "trace", false, {}, {
      zh: { compressionDividerSkipped: "压缩未应用 · 收益不足" },
      en: { compressionDividerSkipped: "Compaction skipped · low savings" },
    });

    expect(html).not.toContain("<article");
    expect(html).not.toContain("data-agent-message-id=");
    expect(html).not.toContain("压缩未应用");
    expect(html).not.toContain("checkpoint bookkeeping");
    expect(html).toMatch(/<span hidden=""[^>]*data-conversation-compression-divider="skipped_low_savings"/);
  });

  it("reads compression checkpoints from metadata projections too", () => {
    const html = renderConversation([
      {
        id: "assistant-compression-meta",
        role: "assistant",
        timestamp: "2026-08-13T18:00:00Z",
        turnId: "turn-compression-meta",
        status: "completed",
        turnItems: [{
          id: "assistant-compression-meta:0",
          itemId: "assistant-compression-meta",
          version: 3,
          sessionId: "session-1",
          turnId: "turn-compression-meta",
          type: "status",
          code: "context_compression_failed_preserved",
          text: "",
          status: "completed",
          revision: 0,
          sequence: 1,
          terminal: true,
        }],
        metadata: {
          kind: "context_compression_marker",
          status: "failed_preserved",
        },
      },
    ], "trace", false, {}, {
      zh: { compressionDividerFailed: "压缩失败 · 已保留原上下文" },
      en: { compressionDividerFailed: "Compaction failed · original context preserved" },
    });

    expect(html).toContain('data-conversation-compression-divider="failed_preserved"');
    expect(html).toContain("压缩失败 · 已保留原上下文");
  });

  describe.each(["applied", "skipped_low_savings", "failed_preserved"] as const)("mixed compression %s", (outcome) => {
    const mixedMessage = (carrier: "status" | "metadata" | "both", running = false): ConversationMessage => {
      const base = {
        version: 3 as const, sessionId: "session-1", turnId: "turn-mixed-compression",
        revision: 0, terminal: true, status: "completed" as const,
      };
      return {
        id: "assistant-mixed-compression", role: "assistant", timestamp: "2026-10-22T00:00:00Z",
        turnId: base.turnId, status: running ? "running" : "completed",
        ...(carrier !== "status" ? { metadata: { kind: "context_compression_marker", status: outcome } } : {}),
        turnItems: [
          ...(carrier !== "metadata" ? [{
            ...base, id: "compression:0", itemId: "compression", sequence: 1, type: "status" as const,
            code: `context_compression_${outcome}`, title: "checkpoint bookkeeping", text: "节省 5,800 tokens",
            diagnosticSummary: { kind: "context_compression_marker", status: outcome },
          }] : []),
          {
            ...base, id: "mixed-tool:0", itemId: "mixed-tool", sequence: 2, type: "tool_call",
            callId: "mixed-call", toolName: "read_file_tool", input: JSON.stringify({ path: "compression-regression.ts" }),
            ...(running ? { status: "running", terminal: false } : { output: "file read" }),
          },
          {
            ...base, id: "mixed-answer:0", itemId: "mixed-answer", sequence: 3, type: "agent_message",
            phase: "final_answer", text: "压缩后的回答必须保留。",
            ...(running ? { status: "running", terminal: false } : {}),
          },
        ],
      };
    };

    it.each(["status", "metadata", "both"] as const)("keeps final answer and tool process with %s carrier", (carrier) => {
      const html = renderConversation([mixedMessage(carrier)]);
      expect(html).toContain("压缩后的回答必须保留。");
      expect(html).toContain('data-conversation-part-key="mixed-tool"');
      expect(html).toContain("compression-regression.ts");
      expect(html.match(/data-conversation-compression-divider=/g)).toHaveLength(1);
      expect(html).toContain(`data-conversation-compression-divider="${outcome}"`);
      expect(html).not.toContain("checkpoint bookkeeping");
      expect(html).not.toContain("节省 5,800 tokens");
    });

    it("keeps running tool and streamed answer beside the divider", () => {
      const html = renderConversation([mixedMessage("both", true)]);
      expect(html).toContain("压缩后的回答必须保留。");
      expect(html).toContain("compression-regression.ts");
      expect(html).toContain('data-codex-tool-subject="true"');
      expect(html.match(/data-conversation-compression-divider=/g)).toHaveLength(1);
      expect(html).not.toContain("checkpoint bookkeeping");
    });

    it("keeps the running placeholder after a checkpoint before the next answer arrives", () => {
      const message = mixedMessage("both", true);
      message.turnItems = message.turnItems.filter((item) => item.type === "status");
      const html = renderConversation([message]);
      expect(html).toContain("data-active-turn-stage=");
      expect(html.match(/data-conversation-compression-divider=/g)).toHaveLength(1);
      expect(html).not.toContain("checkpoint bookkeeping");
      expect(html).not.toContain("节省 5,800 tokens");
    });
  });

  it("keeps live and settled reasoning collapsed under one visible native header per unit", () => {
    const reasoning = (status: "running" | "completed"): ConversationMessage => ({
      id: `assistant-reasoning-${status}`,
      role: "assistant",
      timestamp: "2026-09-11T05:00:00Z",
      turnId: `turn-reasoning-${status}`,
      status,
      metadata: { processStage: "model_thinking" },
      turnItems: [{
        id: `reasoning-${status}-r1`,
        itemId: `reasoning-${status}`,
        version: 3,
        sessionId: "session-1",
        turnId: `turn-reasoning-${status}`,
        type: "reasoning",
        status,
        revision: 1,
        sequence: 1,
        terminal: status === "completed",
        text: "先确认这个函数的两条来源路径，再看函数体。",
      }],
    });

    // Native rows stay present; only live collapsed rows carry a rolling summary.
    const live = renderConversation([reasoning("running")]);
    const liveThoughts = expectNativeThoughts(live, ["reasoning-running"]);
    expect(live).toContain("思考中");
    expect(live.match(/data-codex-process-disclosure=/g)).toHaveLength(1);
    expect(liveThoughts[0].querySelector('[data-thought-streaming-summary="true"]')?.textContent)
      .toBe("先确认这个函数的两条来源路径，再看函数体。");

    const settled = renderConversation([reasoning("completed")]);
    const settledThoughts = expectNativeThoughts(settled, ["reasoning-completed"]);
    expect(settledThoughts[0].textContent).toContain("深度思考");
    expect(settledThoughts[0].textContent).not.toContain("思考中");
    expect(settled).not.toContain('data-thought-streaming-summary="true"');
  });

  it("keeps a retry turn item out of the settled transcript", () => {
    const html = renderConversation([
      {
        id: "assistant-retry-row",
        role: "assistant",
        timestamp: "2026-09-11T07:00:00Z",
        turnId: "turn-retry-row",
        status: "completed",
        turnItems: [{
          id: "retry-row-r1",
          itemId: "retry-row",
          version: 3,
          sessionId: "session-1",
          turnId: "turn-retry-row",
          type: "retry",
          attempt: 1,
          targetItemId: "answer",
          reason: "模型连接正在重试...\n第 1/3 次；原因：server_error。本轮仍在继续，请不要重复提交。",
          status: "completed",
          revision: 1,
          sequence: 1,
          terminal: true,
        }],
      },
    ]);

    // Codex shows retries only as a live status heartbeat; no retry row,
    // human label or protocol code survives into the transcript.
    expect(html).not.toContain("请求重试");
    expect(html).not.toContain(">model_retry<");
    expect(html).not.toContain("第 1/3 次");
  });

  it("adds the settled-turn work header only when a derivable span exists", () => {
    const startMs = Date.parse("2026-09-11T07:00:00.000Z");
    const base = {
      id: "assistant-work-header",
      role: "assistant" as const,
      timestamp: "2026-09-11T07:00:00.000Z",
      turnId: "turn-work-header",
      status: "completed" as const,
      turnItems: [
        {
          id: "tool-1-r1",
          itemId: "tool-1",
          version: 3 as const,
          sessionId: "session-1",
          turnId: "turn-work-header",
          type: "tool_call" as const,
          status: "completed" as const,
          revision: 1,
          sequence: 1,
          callId: "call-1",
          toolName: "terminal",
          metadata: {
            executionStartedAtEpochMs: startMs + 1_000,
            durationMs: 120_000,
          },
        },
        {
          id: "answer-1-r1",
          itemId: "answer-1",
          version: 3 as const,
          sessionId: "session-1",
          turnId: "turn-work-header",
          type: "agent_message" as const,
          phase: "final_answer" as const,
          status: "completed" as const,
          revision: 1,
          sequence: 2,
          text: "已经完成。",
        },
      ],
    };

    const withWork = renderConversation([base]);
    expect(withWork).toContain('data-codex-process-disclosure="true"');
    expect(withWork).toContain("已工作 2 分 1 秒");
    // Tool work remains in the flow, independent of thought visibility.
    expect(withWork).toContain('data-codex-process-presentation="flow"');
    expect(withWork).toContain('data-conversation-part-key="tool-1"');
    expect(withWork).not.toMatch(/<details[^>]*\sopen[=\s>]/);

    // Short turns report their real time instead of hiding behind a noise floor.
    const short = renderConversation([{
      ...base,
      id: "assistant-work-header-short",
      turnItems: base.turnItems.map((item) => (
        item.type === "tool_call"
          ? { ...item, id: "tool-short-r1", metadata: { executionStartedAtEpochMs: startMs, durationMs: 2_000 } }
          : item
      )),
    }]);
    expect(short).toContain("已工作");

    // In-flight turns stay quiet too.
    const streaming = renderConversation([{ ...base, id: "assistant-work-header-live", status: "running" as const }]);
    expect(streaming).not.toContain("已工作");
  });

  it("offers a copy action on a settled assistant answer", () => {
    const answer = (status: "running" | "completed"): ConversationMessage => ({
      id: `assistant-copy-${status}`,
      role: "assistant",
      timestamp: "2026-09-11T08:00:00Z",
      turnId: `turn-copy-${status}`,
      status,
      turnItems: [{
        id: `answer-copy-${status}:0`,
        itemId: `answer-copy-${status}`,
        version: 3,
        sessionId: "session-1",
        turnId: `turn-copy-${status}`,
        type: "agent_message",
        phase: "final_answer",
        status,
        revision: 0,
        sequence: 1,
        terminal: status === "completed",
        text: "这是可以复制的最终回答。",
      }],
    });

    const settled = renderConversation([answer("completed")]);
    expect(settled).toContain("这是可以复制的最终回答。");
    // Static render has no loaded dictionary pack, so t() falls back to the key.
    expect(settled).toContain('aria-label="copyAnswer"');

    // While the answer is still streaming the clipboard must stay untouched.
    const streaming = renderConversation([answer("running")]);
    expect(streaming).not.toContain('aria-label="copyAnswer"');
  });

  it("offers regenerate only for the latest settled assistant answer", () => {
    const answer = (status: "running" | "completed"): ConversationMessage => ({
      id: `assistant-copy-${status}`,
      role: "assistant",
      timestamp: "2026-09-11T08:10:00Z",
      turnId: `turn-copy-${status}`,
      status,
      turnItems: [{
        id: `answer-copy-${status}:0`,
        itemId: `answer-copy-${status}`,
        version: 3,
        sessionId: "session-1",
        turnId: `turn-copy-${status}`,
        type: "agent_message",
        phase: "final_answer",
        status,
        revision: 0,
        sequence: 1,
        terminal: status === "completed",
        text: "可以重新生成的回答。",
      }],
    });
    const onRegenerateAssistantMessage = () => undefined;

    const settled = renderConversation(
      [answer("completed")],
      "trace",
      false,
      {
        regenerableAssistantMessageId: "assistant-copy-completed",
        onRegenerateAssistantMessage,
      },
    );
    expect(settled).toContain('aria-label="regenerateAnswer"');

    const historical = renderConversation(
      [answer("completed")],
      "trace",
      false,
      {
        regenerableAssistantMessageId: "assistant-another-turn",
        onRegenerateAssistantMessage,
      },
    );
    expect(historical).not.toContain('aria-label="regenerateAnswer"');

    const streaming = renderConversation(
      [answer("running")],
      "trace",
      false,
      {
        regenerableAssistantMessageId: "assistant-copy-running",
        onRegenerateAssistantMessage,
      },
    );
    expect(streaming).not.toContain('aria-label="regenerateAnswer"');
  });

  it("shows what a running tool is working on, from its arguments", () => {
    const runningTool = (
      toolName: string,
      input: string,
      status: "running" | "completed" = "running",
    ): ConversationMessage => ({
      id: `assistant-${toolName}-${status}`,
      role: "assistant",
      timestamp: "2026-09-11T06:00:00Z",
      turnId: `turn-${toolName}-${status}`,
      status,
      turnItems: [{
        id: `${toolName}-${status}-r1`,
        itemId: `${toolName}-${status}`,
        version: 3,
        sessionId: "session-1",
        turnId: `turn-${toolName}-${status}`,
        type: "tool_call",
        callId: `call-${toolName}-${status}`,
        toolName,
        status,
        revision: 1,
        sequence: 1,
        terminal: status === "completed",
        input,
      }],
    });

    // While it runs there is no result to summarize, so the subject has to come
    // from the arguments; otherwise the row says only "读取文件" with no target.
    const readRunning = renderConversation([
      runningTool("read_file_tool", JSON.stringify({ path: "web/src/routes/chat/useSessionDetailStream.ts" })),
    ], "trace");
    expect(readRunning).toContain('data-codex-tool-subject="true"');
    expect(readRunning).toContain("useSessionDetailStream.ts");

    const searchRunning = renderConversation([
      runningTool("grep_search_tool", JSON.stringify({ pattern: "resolveSessionDetail" })),
    ], "trace");
    expect(searchRunning).toContain("resolveSessionDetail");
  });

  it("renders the apply_patch payload as an inline diff", () => {
    const patchMessage: ConversationMessage = {
      id: "assistant-apply-patch",
      role: "assistant",
      timestamp: "2026-09-11T06:00:00Z",
      turnId: "turn-apply-patch",
      status: "completed",
      turnItems: [{
        id: "apply-patch-r1",
        itemId: "apply-patch",
        version: 3,
        sessionId: "session-1",
        turnId: "turn-apply-patch",
        type: "tool_call",
        callId: "call-apply-patch",
        toolName: "apply_patch_tool",
        status: "completed",
        revision: 1,
        sequence: 1,
        terminal: true,
        input: JSON.stringify({
          patch_text: [
            "*** Begin Patch",
            "*** Update File: web/src/app.ts",
            "@@",
            "-const value = 1;",
            "+const value = 2;",
            "*** End Patch",
          ].join("\n"),
        }),
      }],
    };

    const html = renderConversation([patchMessage], "trace");
    expect(html).toContain('data-codex-patch-diff="true"');
    expect(html).toContain("web/src/app.ts");
    expect(html).toContain('data-patch-line-kind="del"');
    expect(html).toContain('data-patch-line-kind="add"');
    expect(html).toContain("const value = 1;");
    expect(html).toContain("const value = 2;");
  });

  it("summarizes an edit on its collapsed row before the patch is expanded", () => {
    const patchMessage: ConversationMessage = {
      id: "assistant-apply-patch-summary",
      role: "assistant",
      timestamp: "2026-09-11T06:00:00Z",
      turnId: "turn-apply-patch-summary",
      status: "completed",
      turnItems: [{
        id: "apply-patch-summary-r1",
        itemId: "apply-patch-summary",
        version: 3,
        sessionId: "session-1",
        turnId: "turn-apply-patch-summary",
        type: "tool_call",
        callId: "call-apply-patch-summary",
        toolName: "apply_patch_tool",
        status: "completed",
        revision: 1,
        sequence: 1,
        terminal: true,
        input: JSON.stringify({
          patch_text: [
            "*** Begin Patch",
            "*** Update File: web/src/app.ts",
            "@@",
            "-const value = 1;",
            "+const value = 2;",
            "*** Update File: web/src/other.ts",
            "@@",
            "+export const added = true;",
            "*** End Patch",
          ].join("\n"),
        }),
      }],
    };

    const html = renderConversation([patchMessage], "trace");

    // The row must name the file and its edit size without expanding the diff.
    const subjectAt = html.indexOf('data-codex-tool-subject="true"');
    const statAt = html.indexOf('data-codex-tool-diff-stat="true"');
    const diffAt = html.indexOf('data-codex-patch-diff="true"');
    expect(subjectAt).toBeGreaterThan(-1);
    expect(statAt).toBeGreaterThan(subjectAt);
    expect(diffAt).toBeGreaterThan(statAt);
    // Basename, not the full path, plus the count of further files.
    expect(html).toContain("app.ts 等 2 个文件");
    expect(html).toContain("+2 −1");
  });

  it("suppresses the standalone turn error banner when the same turn rendered a final answer", () => {
    const answeredMessage: ConversationMessage = {
      id: "assistant-answered",
      role: "assistant",
      timestamp: "2026-05-22T00:01:00Z",
      turnId: "turn-1",
      status: "completed",
      turnItems: [{
        id: "answer-r1",
        itemId: "answer-1",
        version: 3,
        sessionId: "session-1",
        turnId: "turn-1",
        type: "agent_message",
        phase: "final_answer",
        status: "completed",
        revision: 1,
        sequence: 1,
        terminal: true,
        text: "结论：无需修改。",
      }],
    };
    const turnError = {
      message: "模型服务上游暂时失败，本轮没有完成。",
      errorType: "provider_upstream_error",
      reasonCode: "upstream_unavailable",
      turnId: "turn-1",
    };

    const supersededHtml = renderConversation([answeredMessage], "trace", false, { turnError });
    expect(supersededHtml).toContain("无需修改。");
    expect(supersededHtml).not.toContain("turnErrorText");

    const unmatchedHtml = renderConversation([answeredMessage], "trace", false, {
      turnError: { ...turnError, turnId: "turn-other" },
    });
    expect(unmatchedHtml).toContain("turnErrorText");
  });

  it("offers the failed-turn card one retry action and no per-attempt retry trail", () => {
    const turnError = {
      message: "模型服务上游暂时失败，本轮没有完成。",
      errorType: "provider_upstream_error",
      reasonSummary: "provider 上游服务不可用",
      recoverable: true,
      timestamp: "2026-09-13T01:00:00Z",
      turnId: "turn-retry",
      retryHistory: [
        { attempt: 1, maxAttempts: 3, category: "server_error" },
        { attempt: 3, maxAttempts: 3, category: "server_error" },
      ],
    } as React.ComponentProps<typeof ConversationView>["turnError"];
    const userMessage = {
      id: "user-retry",
      role: "user",
      timestamp: "2026-09-13T01:00:00Z",
      turnId: "turn-retry",
      status: "completed",
      content: "请修复登录失败的问题。",
    } as ConversationMessage;

    const html = renderConversation([userMessage], "trace", false, {
      turnError,
      onRetryTurn: () => undefined,
    });
    // Codex parity: one plain line, and the retry count stays in diagnostics.
    expect(html).not.toContain("已重试 3 次");
    expect(html).toContain("重试: 3 次");
    expect(html).toContain('aria-label="重试这一轮"');
    expect(html).not.toContain("第 1/3 次");

    const withoutHandler = renderConversation([userMessage], "trace", false, { turnError });
    expect(withoutHandler).not.toContain('aria-label="重试这一轮"');
  });

  it("renders a plan tool call as an inline step checklist", () => {
    const planMessage: ConversationMessage = {
      id: "assistant-plan",
      role: "assistant",
      timestamp: "2026-05-22T00:02:00Z",
      turnId: "turn-plan",
      status: "running",
      turnItems: [{
        id: "plan-call-r1",
        itemId: "plan-call",
        version: 3,
        sessionId: "session-1",
        turnId: "turn-plan",
        type: "tool_call",
        callId: "call-plan",
        toolName: "plan_update_tool",
        status: "completed",
        revision: 1,
        sequence: 1,
        terminal: true,
        input: JSON.stringify({
          plan: [
            { step: "审查工具契约", status: "completed" },
            { step: "补齐回归测试", status: "in_progress" },
            { step: "运行完整验证", status: "pending" },
          ],
          explanation: "同步当前对齐进度",
        }),
      }],
    };

    const html = renderConversation([planMessage], "trace");
    expect(html).toContain('data-codex-tool-checklist="true"');
    expect(html).toContain('data-codex-tool-checklist-tool="plan_update_tool"');
    expect(html.match(/data-checklist-item-status="completed"/g)).toHaveLength(1);
    expect(html.match(/data-checklist-item-status="in_progress"/g)).toHaveLength(1);
    expect(html.match(/data-checklist-item-status="pending"/g)).toHaveLength(1);
    expect(html).toContain("审查工具契约");
    expect(html).toContain("补齐回归测试");
    expect(html).toContain("运行完整验证");
    expect(html).toContain("同步当前对齐进度");
    expect(html).not.toContain('data-codex-tool-activity-item="true"');
  });

  it("renders a task creation tool call as a pending task checklist", () => {
    const taskMessage: ConversationMessage = {
      id: "assistant-task",
      role: "assistant",
      timestamp: "2026-05-22T00:03:00Z",
      turnId: "turn-task",
      status: "running",
      turnItems: [{
        id: "task-call-r1",
        itemId: "task-call",
        version: 3,
        sessionId: "session-1",
        turnId: "turn-task",
        type: "tool_call",
        callId: "call-task",
        toolName: "task_create_tool",
        status: "completed",
        revision: 1,
        sequence: 1,
        terminal: true,
        input: JSON.stringify({
          task_list: [
            { description: "复现缺陷" },
            { description: "修复持久化判定" },
          ],
          goal: "修复错误卡常驻",
        }),
      }],
    };

    const html = renderConversation([taskMessage], "trace");
    expect(html).toContain('data-codex-tool-checklist="true"');
    expect(html).toContain('data-codex-tool-checklist-tool="task_create_tool"');
    expect(html.match(/data-checklist-item-status="pending"/g)).toHaveLength(2);
    expect(html).toContain("复现缺陷");
    expect(html).toContain("修复持久化判定");
    expect(html).toContain("修复错误卡常驻");
    expect(html).not.toContain('data-codex-tool-activity-item="true"');
  });

  it("folds the settled work summary under the final answer and keeps the answer out of the process flow", () => {
    const base = {
      version: 3 as const,
      sessionId: "session-1",
      turnId: "turn-final-answer-block",
      revision: 1,
    };
    const html = renderConversation([{
      id: "assistant-final-answer-block",
      role: "assistant",
      timestamp: "2026-10-15T01:00:00Z",
      turnId: base.turnId,
      status: "completed",
      turnItems: [
        { ...base, id: "thought", itemId: "thought", sequence: 1, type: "reasoning", status: "completed", terminal: true, text: "先确认配置。" },
        { ...base, id: "commentary", itemId: "commentary", sequence: 2, type: "agent_message", phase: "commentary", status: "completed", terminal: true, text: "配置正在核对。" },
        { ...base, id: "tool", itemId: "tool", sequence: 3, type: "tool_call", status: "completed", terminal: true, callId: "call-1", toolName: "read_file_tool", output: "读取完成。" },
        { ...base, id: "answer", itemId: "answer", sequence: 4, type: "agent_message", phase: "final_answer", status: "completed", terminal: true, text: "配置已经核对完成。" },
      ],
    }], "trace");

    const body = transcriptDom(html);
    const disclosure = body.querySelector('[data-codex-process-disclosure="true"]');
    const finalBlock = body.querySelector('[data-codex-final-response="true"]');
    expect(disclosure).toBeTruthy();
    expect(finalBlock).toBeTruthy();
    expect(disclosure?.getAttribute("data-codex-process-work-expanded")).toBe("false");
    expect(disclosure?.contains(finalBlock)).toBe(false);
    expect(finalBlock?.textContent).toContain("配置已经核对完成。");
    expect(finalBlock?.textContent).not.toContain("配置正在核对。");
    expect(disclosure?.textContent).toContain("配置正在核对。");
    expect(html.indexOf('data-codex-final-response="true"'))
      .toBeLessThan(html.indexOf('data-codex-process-disclosure="true"'));
    expect(body.querySelector('[data-codex-progress-cell="true"]')).toBeTruthy();
  });

  it("keeps live work above a streaming final answer, then folds it under the settled answer", () => {
    const base = {
      version: 3 as const,
      sessionId: "session-1",
      turnId: "turn-streaming-answer-order",
      revision: 1,
    };
    const turnItems = (answerStatus: "running" | "completed") => [
      { ...base, id: "thought", itemId: "thought", sequence: 1, type: "reasoning" as const, status: "completed" as const, terminal: true, text: "先确认配置。" },
      { ...base, id: "commentary", itemId: "commentary", sequence: 2, type: "agent_message" as const, phase: "commentary" as const, status: "completed" as const, terminal: true, text: "配置正在核对。" },
      { ...base, id: "tool", itemId: "tool", sequence: 3, type: "tool_call" as const, status: "completed" as const, terminal: true, callId: "call-1", toolName: "read_file_tool", output: "读取完成。" },
      { ...base, id: "answer", itemId: "answer", sequence: 4, type: "agent_message" as const, phase: "final_answer" as const, status: answerStatus, terminal: answerStatus === "completed", text: "配置已经核对完成。" },
    ];
    const liveHtml = renderConversation([{
      id: "assistant-streaming-answer-order",
      role: "assistant",
      timestamp: "2026-10-15T01:00:00Z",
      turnId: base.turnId,
      status: "running",
      turnItems: turnItems("running"),
    }], "trace");
    const liveBody = transcriptDom(liveHtml);
    const liveDisclosure = liveBody.querySelector('[data-codex-process-disclosure="true"]');
    const liveFinal = liveBody.querySelector('[data-codex-final-response="true"]');
    expect(liveDisclosure).toBeTruthy();
    expect(liveFinal).toBeTruthy();
    expect(liveDisclosure?.getAttribute("data-codex-process-turn-streaming")).toBe("true");
    expect(liveDisclosure?.getAttribute("data-codex-process-work-expanded")).toBe("false");
    expect(liveDisclosure?.contains(liveFinal)).toBe(false);
    expect(liveFinal?.textContent).toContain("配置已经核对完成。");
    expect(liveHtml.indexOf('data-codex-process-disclosure="true"'))
      .toBeLessThan(liveHtml.indexOf('data-codex-final-response="true"'));
    // The streaming final answer ends the thinking indicator without hiding the trail.
    expect(liveDisclosure?.textContent).toContain("处理记录");
    expect(liveHtml).not.toContain(">思考中<");

    const settledHtml = renderConversation([{
      id: "assistant-streaming-answer-order",
      role: "assistant",
      timestamp: "2026-10-15T01:00:00Z",
      turnId: base.turnId,
      status: "completed",
      turnItems: turnItems("completed"),
    }], "trace");
    const settledBody = transcriptDom(settledHtml);
    expect(settledBody.querySelector('[data-codex-process-work-expanded="false"]')).toBeTruthy();
    expect(settledHtml.indexOf('data-codex-final-response="true"'))
      .toBeLessThan(settledHtml.indexOf('data-codex-process-disclosure="true"'));
  });

  it("keeps attention work above the final answer while expanded", () => {
    const base = {
      version: 3 as const,
      sessionId: "session-1",
      turnId: "turn-expanded-work-order",
      revision: 1,
    };
    const html = renderConversation([{
      id: "assistant-expanded-work-order",
      role: "assistant",
      timestamp: "2026-10-15T01:00:00Z",
      turnId: base.turnId,
      status: "completed",
      turnItems: [
        { ...base, id: "tool", itemId: "tool", sequence: 1, type: "tool_call", status: "failed", terminal: true, callId: "call-1", toolName: "read_file_tool", output: "读取失败。" },
        { ...base, id: "answer", itemId: "answer", sequence: 2, type: "agent_message", phase: "final_answer", status: "completed", terminal: true, text: "结论仍然给出。" },
      ],
    }], "trace");

    const body = transcriptDom(html);
    const disclosure = body.querySelector('[data-codex-process-disclosure="true"]');
    const finalBlock = body.querySelector('[data-codex-final-response="true"]');
    expect(disclosure).toBeTruthy();
    expect(finalBlock).toBeTruthy();
    expect(disclosure?.getAttribute("data-codex-process-work-expanded")).toBe("true");
    expect(disclosure?.contains(finalBlock)).toBe(false);
    expect(finalBlock?.textContent).toContain("结论仍然给出。");
    expect(html.indexOf('data-codex-process-disclosure="true"'))
      .toBeLessThan(html.indexOf('data-codex-final-response="true"'));
  });
});
