// @vitest-environment happy-dom
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";

import { dictionaryChat } from "../../i18n/domains/dictionaryChat";
import {
  ActiveTurnStreamStateContext,
  type ActiveTurnStreamState,
} from "./activeTurnStreamState";
import { ConversationActiveTurnStatusNote } from "./ConversationActiveTurnStatusNote";

function renderNote(options: {
  message?: Record<string, unknown>;
  streamState?: ActiveTurnStreamState;
  companionMode?: boolean;
  advisoriesOnly?: boolean;
  lang?: "zh" | "en";
}) {
  const {
    message = { timestamp: new Date(Date.now() - 5_000).toISOString(), status: "running", turnItems: [] },
    streamState,
    companionMode = false,
    lang = "zh",
  } = options;
  const node = streamState ? (
    <ActiveTurnStreamStateContext.Provider value={streamState}>
      <ConversationActiveTurnStatusNote
        lang={lang}
        companionMode={companionMode}
        advisoriesOnly={options.advisoriesOnly}
        statusLabel="状态"
        message={message as never}
      />
    </ActiveTurnStreamStateContext.Provider>
  ) : (
    <ConversationActiveTurnStatusNote
      lang={lang}
      companionMode={companionMode}
      advisoriesOnly={options.advisoriesOnly}
      statusLabel="状态"
      message={message as never}
    />
  );
  return renderToStaticMarkup(node);
}

describe("ConversationActiveTurnStatusNote canonical turn items", () => {
  it.each([["sending", "发送中"], ["queued", "排队中"], ["preparing", "处理中"], ["model_request", "请求模型"],
    ["model_thinking", "思考中"], ["tooling", "执行工具"], ["model_retry", "请求重试"], ["stopping", "正在停止"]])(
    "shows the current %s stage and live elapsed time while running", (stage, expected) => {
      const html = renderToStaticMarkup(<ConversationActiveTurnStatusNote lang="zh"
        phase={stage === "stopping" ? stage : "running"}
        message={{ status: "running", timestamp: new Date(Date.now() - 65_000).toISOString(),
          metadata: { processStage: stage } }} />);
      if (stage === "stopping") {
        expect(html).toContain(`>${expected}<`);
        expect(html).not.toMatch(/\d+ 秒/);
        expect(html).not.toContain("data-active-turn-elapsed-seconds=");
        return;
      }
      expect(html).toContain(`>${expected} · 1 分 5 秒<`);
      expect(html).toContain('data-active-turn-elapsed-seconds="65"');
    },
  );

  it("keeps elapsed time growing when the overlay frame timestamp changes every delta", async () => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-10-20T04:00:00Z"));
    const host = document.createElement("div");
    document.body.append(host);
    const root = createRoot(host);
    const render = (timestamp: string) => root.render(
      <ConversationActiveTurnStatusNote
        lang="zh"
        statusLabel="状态"
        message={{
          timestamp,
          turnStartedAt: "2026-10-20T04:00:00Z",
          status: "running",
          metadata: { processStage: "model_thinking" },
        }}
      />,
    );
    try {
      await act(async () => render("2026-10-20T04:00:00Z"));
      expect(host.textContent).toContain("思考中");
      expect(host.querySelector("[data-active-turn-elapsed-seconds]")).toBeNull();

      await act(async () => { await vi.advanceTimersByTimeAsync(2_000); });
      expect(host.textContent).toContain("思考中 · 2 秒");
      expect(host.querySelector("[data-active-turn-elapsed-seconds]")?.getAttribute("data-active-turn-elapsed-seconds"))
        .toBe("2");

      // A fresh delta timestamp is not the turn start; the fixed start keeps ticking.
      await act(async () => render("2026-10-20T04:00:02.000Z"));
      await act(async () => { await vi.advanceTimersByTimeAsync(1_000); });
      expect(host.textContent).toContain("思考中 · 3 秒");
      expect(host.querySelector("[data-active-turn-elapsed-seconds]")?.getAttribute("data-active-turn-elapsed-seconds"))
        .toBe("3");
    } finally {
      await act(async () => root.unmount());
      host.remove();
      vi.useRealTimers();
    }
  });

  it("yields routine thinking to the work disclosure without dropping disconnect feedback", () => {
    const message = { timestamp: new Date().toISOString(), status: "running", metadata: { processStage: "model_thinking" } };
    expect(renderNote({ message, advisoriesOnly: true })).toBe("");
    const disconnected = renderNote({
      message,
      advisoriesOnly: true,
      streamState: {
        streamConnected: false,
        streamDisconnectedSinceMs: Date.now() - 12_000,
        reconnectSessionStream: () => undefined,
      },
    });
    expect(disconnected).toContain("连接已断开，正在重连…");
    expect(disconnected).toContain('data-testid="active-turn-reconnect"');
    expect(disconnected).not.toContain("思考中");
  });

  it("lets the work disclosure own all routine progress, including retries and stopping", () => {
    const stopping = renderToStaticMarkup(<ConversationActiveTurnStatusNote
      lang="zh" phase="stopping" advisoriesOnly message={{ status: "running" }}
    />);
    expect(stopping).toBe("");
    const retry = renderToStaticMarkup(<ConversationActiveTurnStatusNote
      lang="zh" advisoriesOnly message={{
        turnItems: [{ type: "retry", status: "running", sequence: 1, revision: 1,
          attempt: 3, metadata: { maxAttempts: 5 } } as never],
      }}
    />);
    expect(retry).toBe("");
  });
  it("uses one unlabeled typing affordance for companion mode", () => {
    const html = renderToStaticMarkup(
      <ConversationActiveTurnStatusNote
        lang="zh"
        companionMode
        statusLabel="状态"
        message={{
          timestamp: new Date().toISOString(),
          status: "running",
          turnItems: [],
        }}
      />,
    );

    expect(html).toContain('data-companion-typing-status="true"');
    expect(html.match(/正在输入…/g)).toHaveLength(1);
    expect(html).not.toContain("状态");
    expect(html).not.toContain("aria-label=");
  });

  it("keeps ordinary stopping on the same thinking label while the button owns stop feedback", () => {
    const html = renderToStaticMarkup(
      <ConversationActiveTurnStatusNote
        lang="zh"
        phase="stopping"
        statusLabel="状态"
        message={{
          timestamp: new Date(Date.now() - 3_000).toISOString(),
          status: "running",
          metadata: { processStage: "working" },
          turnItems: [],
        }}
      />,
    );

    expect(html).toContain('data-active-turn-stage="stopping"');
    expect(html).toContain("正在停止");
    expect(html).not.toContain("lucide-circle-stop");
    expect(html).toContain("lucide-brain");
    expect(html).not.toContain("3 秒");
    expect(html).not.toContain("处理中");
  });

  it("shows Stopping on the companion typing note while the session is stopping", () => {
    const html = renderToStaticMarkup(
      <ConversationActiveTurnStatusNote
        lang="en"
        phase="stopping"
        companionMode
        statusLabel="Status"
        message={{
          timestamp: new Date().toISOString(),
          status: "running",
          turnItems: [],
        }}
      />,
    );

    expect(html).toContain('data-companion-typing-status="true"');
    expect(html).toContain("Stopping");
    expect(html).not.toContain("Typing");
  });

  it("keeps the first two retries silent on the heartbeat", () => {
    const html = renderToStaticMarkup(
      <ConversationActiveTurnStatusNote
        lang="zh"
        message={{
          timestamp: new Date().toISOString(),
          turnItems: [{
            id: "retry-1-r1",
            itemId: "retry-1",
            version: 3,
            sessionId: "session-1",
            turnId: "turn-1",
            type: "retry",
            status: "running",
            revision: 1,
            sequence: 1,
            attempt: 2,
            targetItemId: "request-1",
            reason: "模型连接正在重试...\n第 2/5 次；原因：server_error。",
            metadata: { maxAttempts: 5 },
          }],
        }}
      />,
    );

    expect(html).toContain('data-active-turn-stage="model_retry"');
    // Show the retry stage without exposing internal attempt counters.
    expect(html).toContain("请求重试");
    expect(html).not.toContain("思考中");
    expect(html).not.toContain("2/5");
    expect(html).not.toContain("data-active-turn-retry-attempt=");
    expect(html).toContain("vui-shimmer-text");
  });

  it("surfaces counted retries from the third attempt on the heartbeat", () => {
    const html = renderToStaticMarkup(
      <ConversationActiveTurnStatusNote
        lang="zh"
        message={{
          timestamp: new Date().toISOString(),
          turnItems: [{
            id: "retry-3-r1",
            itemId: "retry-3",
            version: 3,
            sessionId: "session-1",
            turnId: "turn-1",
            type: "retry",
            status: "running",
            revision: 1,
            sequence: 1,
            attempt: 3,
            targetItemId: "request-1",
            reason: "模型连接正在重试...\n第 3/5 次；原因：server_error。",
            metadata: { maxAttempts: 5 },
          }],
        }}
      />,
    );

    expect(html).toContain('data-active-turn-stage="model_retry"');
    expect(html).toContain("第 3/5 次重试");
    expect(html).not.toContain('data-active-turn-retry-attempt=');
    expect(html).toContain("vui-shimmer-text");
  });
});

describe("ConversationActiveTurnStatusNote stream advisories", () => {
  it("shows actionable reconnect feedback beside the running elapsed counter", () => {
    const html = renderNote({
      streamState: {
        streamConnected: false,
        streamDisconnectedSinceMs: Date.now() - 12_000,
        lastAssistantDeltaAtMs: Date.now() - 1_000,
      },
    });

    expect(html).toContain('data-active-turn-disconnected="true"');
    expect(html).toContain("连接已断开，正在重连…");
    expect(html).toContain("处理中");
    expect(html).toMatch(/· \d+ 秒/);
    expect(html).toContain('data-tone="warning"');
    expect(html).not.toContain('data-active-turn-stalled="true"');
  });

  it("shows no connectivity notice while the stream is healthy", () => {
    const html = renderNote({
      streamState: { streamConnected: true, lastAssistantDeltaAtMs: Date.now() - 1_000 },
    });

    expect(html).not.toContain('data-active-turn-disconnected="true"');
    expect(html).not.toContain("连接已断开，正在重连…");
    expect(html).not.toContain('data-active-turn-stalled="true"');
  });

  it("upgrades the responding stage to the no-output stall hint past the threshold", () => {
    const html = renderNote({
      message: {
        timestamp: new Date(Date.now() - 120_000).toISOString(),
        status: "running",
        metadata: { processStage: "responding" },
        turnItems: [],
      },
      streamState: {
        streamConnected: false,
        streamDisconnectedSinceMs: Date.now() - 5_000,
        lastAssistantDeltaAtMs: Date.now() - 95_000,
      },
    });

    // Only the body-streaming stage earns the hint; it stacks with disconnect.
    expect(html).toContain('data-active-turn-stage="responding"');
    expect(html).toContain('data-active-turn-disconnected="true"');
    expect(html).toContain('data-active-turn-stalled="true"');
    expect(html).toContain(dictionaryChat.zh.chatStreamNoOutputStalled);
    expect(html.match(/长时间无输出，可停止/g)).toHaveLength(1);
  });

  it("suppresses the no-output stall hint while the turn is thinking", () => {
    const html = renderNote({
      message: {
        timestamp: new Date(Date.now() - 300_000).toISOString(),
        status: "running",
        metadata: { processStage: "model_thinking" },
        turnItems: [],
      },
      streamState: {
        streamConnected: true,
        lastAssistantDeltaAtMs: Date.now() - 200_000,
      },
    });

    // Long thinking silence is the normal agentic shape: no "can stop" hint.
    expect(html).toContain('data-active-turn-stage="model_thinking"');
    expect(html).not.toContain('data-active-turn-stalled="true"');
    expect(html).not.toContain(dictionaryChat.zh.chatStreamNoOutputStalled);
    // The live status line carries the elapsed time of the running turn.
    expect(html).toContain("思考中");
    expect(html).not.toContain("0 秒");
    expect(html).toMatch(/思考中 · \d+ 分(?: \d+ 秒)?/);
  });

  it("leaves reasoning in the work record instead of adding a second preview to the heartbeat", () => {
    const html = renderNote({ message: { status: "running", metadata: { processStage: "model_thinking" } } });
    expect(html).toContain("思考中");
    expect(html).not.toContain('aria-expanded=');
    expect(html).not.toContain('data-active-turn-thinking-chevron=');
  });

  it("shows elapsed time on request waits too", () => {
    const html = renderNote({ message: { timestamp: new Date(Date.now() - 12_000).toISOString(),
      status: "running", metadata: { processStage: "model_request" } } });
    expect(html).toContain("请求模型");
    expect(html).toMatch(/请求模型 · \d+ 秒/);
  });

  it("prefers the live activity-stamp getter over the legacy delta timestamp", () => {
    const html = renderNote({
      message: {
        timestamp: new Date(Date.now() - 300_000).toISOString(),
        status: "running",
        metadata: { processStage: "responding" },
        turnItems: [],
      },
      streamState: {
        streamConnected: true,
        // The legacy field alone would read ~200s stalled (chip shown); the
        // fresh activity stamp resets the baseline under the threshold.
        lastAssistantDeltaAtMs: Date.now() - 200_000,
        lastStreamActivityAtMs: () => Date.now() - 10_000,
      },
    });

    expect(html).not.toContain('data-active-turn-stalled="true"');
    expect(html).not.toContain(dictionaryChat.zh.chatStreamNoOutputStalled);
  });

  it("hides companion-mode advisories", () => {
    const html = renderNote({
      companionMode: true,
      message: {
        timestamp: new Date(Date.now() - 120_000).toISOString(),
        status: "running",
        turnItems: [],
      },
      streamState: {
        streamConnected: false,
        streamDisconnectedSinceMs: Date.now() - 5_000,
        lastAssistantDeltaAtMs: Date.now() - 95_000,
      },
    });

    expect(html).not.toContain('data-active-turn-disconnected="true"');
    expect(html).not.toContain('data-active-turn-stalled="true"');
  });

  it("keeps automatic route fallback out of the main status", () => {
    const complete = renderNote({
      message: {
        timestamp: new Date().toISOString(),
        status: "running",
        turnItems: [],
        routeFallback: { from: "model-a", to: "model-b" },
      },
    });
    expect(complete).not.toContain('data-active-turn-route-fallback="true"');
    expect(complete).not.toContain("已切换备用模型路由");
    expect(complete).toContain("处理中");

    const missingTo = renderNote({
      message: {
        timestamp: new Date().toISOString(),
        status: "running",
        turnItems: [],
        routeFallback: { from: "model-a", to: "" },
      },
    });
    expect(missingTo).not.toContain('data-active-turn-route-fallback="true"');
    expect(missingTo).not.toContain("已切换备用模型路由");

    const absent = renderNote({});
    expect(absent).not.toContain('data-active-turn-route-fallback="true"');
  });

  it("uses English dictionary copy for en", () => {
    const html = renderNote({
      lang: "en",
      streamState: {
        streamConnected: false,
        streamDisconnectedSinceMs: Date.now() - 3_000,
        lastAssistantDeltaAtMs: Date.now() - 1_000,
      },
    });

    expect(html).toContain(dictionaryChat.en.chatStreamDisconnectedReconnecting);
  });
});

describe("ConversationActiveTurnStatusNote manual reconnect action", () => {
  const disconnectedState = (): ActiveTurnStreamState => ({
    streamConnected: false,
    streamDisconnectedSinceMs: Date.now() - 7_000,
    lastAssistantDeltaAtMs: Date.now() - 1_000,
    reconnectSessionStream: () => {},
  });

  it("renders the small ghost reconnect button beside the disconnect chip", () => {
    const html = renderNote({ streamState: disconnectedState() });

    expect(html).toContain('data-testid="active-turn-reconnect"');
    expect(html).toContain('aria-label="重新连接"');
    expect(html).toContain('data-variant="ghost"');
    expect(html).toContain('data-density="compact"');
    expect(html).toContain(">重新连接</span>");
    expect(html).not.toContain('data-active-turn-reconnect-pending="true"');
  });

  it("uses the English label for en", () => {
    const html = renderNote({ lang: "en", streamState: disconnectedState() });

    expect(html).toContain('aria-label="Reconnect"');
    expect(html).toContain(">Reconnect</span>");
  });

  it("hides the button while the stream is healthy", () => {
    const html = renderNote({
      streamState: {
        streamConnected: true,
        lastAssistantDeltaAtMs: Date.now() - 1_000,
        reconnectSessionStream: () => {},
      },
    });

    expect(html).not.toContain('data-testid="active-turn-reconnect"');
  });

  it("hides the button when no reconnect handler is wired", () => {
    const { reconnectSessionStream: _omitted, ...stateWithoutHandler } = disconnectedState();
    const html = renderNote({ streamState: stateWithoutHandler });

    expect(html).toContain('data-testid="active-turn-disconnected"');
    expect(html).not.toContain('data-testid="active-turn-reconnect"');
  });

  it("never renders the button in companion mode", () => {
    const html = renderNote({
      companionMode: true,
      message: {
        timestamp: new Date(Date.now() - 120_000).toISOString(),
        status: "running",
        turnItems: [],
      },
      streamState: disconnectedState(),
    });

    expect(html).not.toContain('data-testid="active-turn-reconnect"');
    expect(html).not.toContain('data-testid="active-turn-disconnected"');
  });
});
