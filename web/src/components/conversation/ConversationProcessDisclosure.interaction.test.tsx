/** @vitest-environment happy-dom */
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { ConversationProcessDisclosure } from "./ConversationProcessDisclosure";
import { ThoughtStreamingSummary } from "./conversationThoughtUnits";
import type { CodexTranscriptCell } from "./codexTranscriptCells";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

it("collapses settled work without a second thought switch and preserves child choices", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const cells: CodexTranscriptCell[] = [{ id: "thought", kind: "reasoning_summary", messageId: "m1", status: "completed", tone: "neutral", text: "思考摘要" }];
  function NativeUnit() {
    const [open, setOpen] = React.useState(false);
    return <><button data-unit-toggle aria-expanded={open} onClick={() => setOpen(!open)}>思考</button>
      <span data-thought-body hidden={!open}>思考摘要</span></>;
  }
  const render = (streaming: boolean) => root.render(
    <ConversationProcessDisclosure cells={cells} language="zh" presentation="flow" turnStreaming={streaming}>
      <><button data-tool-action>读取配置</button><NativeUnit /></>
    </ConversationProcessDisclosure>,
  );
  const workToggle = () => host.querySelector<HTMLButtonElement>("[data-codex-process-work-toggle]")!;
  const thoughtToggle = () => host.querySelector<HTMLButtonElement>("[data-unit-toggle]")!;
  try {
    await act(async () => render(true));
    expect(workToggle().getAttribute("aria-expanded")).toBe("false");
    await act(async () => workToggle().click());
    expect(host.querySelector("[data-codex-process-thought-toggle]")).toBeNull();
    await act(async () => { thoughtToggle().click(); await new Promise((resolve) => setTimeout(resolve, 35)); });
    expect(host.querySelector<HTMLElement>("[data-thought-body]")!.hidden).toBe(false);
    thoughtToggle().focus();
    await act(async () => render(false));
    expect(workToggle().getAttribute("aria-expanded")).toBe("true");
    await act(async () => workToggle().click());
    expect(workToggle().getAttribute("aria-expanded")).toBe("false");
    expect(host.querySelector("[data-thought-body]")!.closest("[hidden][inert]")).not.toBeNull();
    expect(document.activeElement).toBe(workToggle());
    expect(host.querySelector("[data-tool-action]")?.closest("[hidden][inert]")).not.toBeNull();
    await act(async () => workToggle().click());
    expect(workToggle().getAttribute("aria-expanded")).toBe("true");
    expect(thoughtToggle().getAttribute("aria-expanded")).toBe("true");
    expect(host.querySelector("[data-tool-action]")?.closest("[hidden], [inert]")).toBeNull();
    await act(async () => workToggle().click());
    await act(async () => render(true));
    expect(workToggle().getAttribute("aria-expanded")).toBe("false");
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});

it("restores focus to the matching guidance segment when a live flow becomes collapsed history", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const render = (streaming: boolean) => root.render(<>
    <ConversationProcessDisclosure cells={[]} language="zh" presentation="flow" focusScope="s:turn:t:process">
      <button>Earlier segment</button>
    </ConversationProcessDisclosure>
    <ConversationProcessDisclosure key={streaming ? "live" : "history"} cells={[]} language="zh"
      presentation="flow" focusScope="s:turn:t:guide:g1:process" turnStreaming={streaming}>
      <button data-current-segment>Current segment</button>
    </ConversationProcessDisclosure>
  </>);
  try {
    await act(async () => render(true));
    await act(async () => host.querySelectorAll<HTMLButtonElement>("[data-codex-process-work-toggle]")[1].click());
    host.querySelector<HTMLButtonElement>("[data-current-segment]")!.focus();
    await act(async () => render(false));
    const triggers = [...host.querySelectorAll<HTMLButtonElement>("[data-codex-process-work-toggle]")];
    expect(triggers).toHaveLength(2);
    expect(document.activeElement).toBe(triggers[1]);
    expect(document.activeElement).not.toBe(triggers[0]);
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});

it("shows the elapsed timer on the thinking label and removes it at settle", async () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-10-20T04:00:10Z"));
  const host = document.createElement("div");
  const root = createRoot(host);
  const render = (stage: string, streaming = true) => root.render(
    <ConversationProcessDisclosure cells={[]} language="zh" turnStreaming={streaming}
      activeStage={stage}
      workSummary={streaming ? null : { durationMs: 12_000, basis: "turn_header", toolCallCount: 0, toolDurationMs: null }}>
      <span>Current activity</span>
    </ConversationProcessDisclosure>,
  );
  try {
    await act(async () => render("model_thinking"));
    expect(host.querySelector("summary")?.textContent).toContain("思考中");
    expect(host.querySelector("[data-codex-process-elapsed-seconds]")).toBeNull();
    await act(async () => vi.advanceTimersByTimeAsync(1000));
    expect(host.querySelector("summary")?.textContent).toContain("思考中 · 1 秒");
    expect(host.querySelector("[data-codex-process-elapsed-seconds]")?.getAttribute("data-codex-process-elapsed-seconds")).toBe("1");
    await act(async () => render("tool_running"));
    expect(host.querySelector("summary")?.textContent).toContain("思考中 · 1 秒");
    await act(async () => vi.advanceTimersByTimeAsync(1000));
    expect(host.querySelector("summary")?.textContent).toContain("思考中 · 2 秒");
    await act(async () => render("responding", false));
    expect(host.querySelector("summary")?.textContent).toContain("已工作 12 秒");
    expect(host.querySelector("[data-codex-process-elapsed-seconds]")).toBeNull();
    await act(async () => vi.advanceTimersByTimeAsync(5000));
    expect(host.querySelector("summary")?.textContent).toContain("已工作 12 秒");
  } finally {
    await act(async () => root.unmount());
    vi.useRealTimers();
  }
});

it("keeps the collapsed flow live activity visible outside hidden work with ticking seconds and tool count", async () => {
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-10-20T04:00:00Z"));
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const runningTool: CodexTranscriptCell = {
    id: "tool-running",
    kind: "tool_call",
    messageId: "m1",
    status: "running",
    tone: "running",
    title: "read_file_tool",
    toolArguments: { path: "src/components/conversation/ConversationProcessDisclosure.tsx" },
    toolLifecycleModel: {
      toolCalls: [{
        toolCallId: "call-1",
        rawOperationId: "op-1",
        status: "running",
        title: "read_file_tool",
        rawToolName: "read_file_tool",
        arguments: { path: "src/components/conversation/ConversationProcessDisclosure.tsx" },
        runtimeKind: "tool",
        timestamp: "2026-10-20T04:00:00Z",
      }],
      terminalOperations: [],
      terminalSessions: [],
      modelObservations: [],
    },
  };
  const render = (streaming: boolean, cells: CodexTranscriptCell[]) => root.render(
    <ConversationProcessDisclosure
      cells={cells}
      language="zh"
      presentation="flow"
      turnStreaming={streaming}
      turnInProgress={streaming}
      activeStage={streaming ? "model_thinking" : "responding"}
      turnStartedAt="2026-10-20T04:00:00Z"
    >
      <button type="button" data-work-body>工作正文</button>
    </ConversationProcessDisclosure>,
  );
  const liveActivity = () => host.querySelector<HTMLElement>('[data-codex-process-live-activity="true"]');
  const statusText = () => host.querySelector('[data-codex-process-work-status="true"]')?.textContent ?? "";
  try {
    await act(async () => render(true, [runningTool]));
    expect(host.querySelector('[data-codex-process-work-expanded="false"]')).not.toBeNull();
    expect(host.querySelector("[data-work-body]")?.closest("[hidden][inert]")).not.toBeNull();
    expect(liveActivity()).not.toBeNull();
    expect(liveActivity()?.closest("[hidden], [inert]")).toBeNull();
    expect(liveActivity()?.getAttribute("data-codex-process-live-activity-kind")).toBe("tool");
    expect(liveActivity()?.textContent).toContain("读取文件");
    expect(liveActivity()?.textContent).toContain("ConversationProcessDisclosure.tsx");
    expect(liveActivity()?.querySelector(".animate-spin")).not.toBeNull();
    expect(statusText()).toContain("思考中");
    expect(statusText()).not.toContain("秒");
    expect(host.querySelector("[data-codex-process-elapsed-seconds]")).toBeNull();
    expect(host.querySelector("[data-codex-process-tool-count]")?.getAttribute("data-codex-process-tool-count")).toBe("1");
    expect(statusText()).toContain("工具 1 次");

    await act(async () => vi.advanceTimersByTimeAsync(1000));
    expect(statusText()).toContain("思考中 · 1 秒");
    expect(host.querySelector("[data-codex-process-elapsed-seconds]")?.getAttribute("data-codex-process-elapsed-seconds")).toBe("1");

    await act(async () => vi.advanceTimersByTimeAsync(2000));
    expect(statusText()).toContain("思考中 · 3 秒");

    await act(async () => render(false, [{ ...runningTool, status: "completed", tone: "neutral" }]));
    expect(liveActivity()).toBeNull();
    expect(host.querySelector("[data-codex-process-elapsed-seconds]")).toBeNull();
    await act(async () => vi.advanceTimersByTimeAsync(3000));
    expect(host.querySelector("[data-codex-process-live-activity]")).toBeNull();
  } finally {
    await act(async () => root.unmount());
    host.remove();
    vi.useRealTimers();
  }
});

it("shows a running thought only in the expanded timeline and keeps live progress when collapsed", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const liveThought = "The same English sentence";
  const runningThought: CodexTranscriptCell = {
    id: "thought-running",
    kind: "reasoning_summary",
    messageId: "m1",
    status: "running",
    tone: "running",
    text: liveThought,
  };
  const completedTool: CodexTranscriptCell = {
    id: "tool-completed",
    kind: "tool_call",
    messageId: "m1",
    status: "completed",
    tone: "neutral",
    title: "read_file",
    summary: "读取配置",
    text: "读取配置",
  };
  const failedTool: CodexTranscriptCell = {
    id: "tool-failed",
    kind: "tool_call",
    messageId: "m1",
    status: "failed",
    tone: "error",
    title: "write_file",
    summary: "写入失败",
    text: "权限不足",
  };
  const cells = [completedTool, failedTool, runningThought];
  const segments = [
    {
      key: "work:thought",
      kind: "work" as const,
      node: (
        <section data-timeline-thought>
          <span>深度思考</span>
          <ThoughtStreamingSummary text={liveThought} />
        </section>
      ),
    },
    { key: "work:tool", kind: "work" as const, tools: [completedTool], node: <div data-timeline-tool>读取配置</div> },
    { key: "work:error", kind: "work" as const, tools: [failedTool], node: <div data-timeline-error>执行失败</div> },
    { key: "answer:final", kind: "answer" as const, node: <div data-codex-final-response>最终答复</div> },
  ];
  const render = (workExpanded: boolean) => root.render(
    <ConversationProcessDisclosure
      cells={cells}
      language="zh"
      presentation="flow"
      turnStreaming
      turnInProgress
      activeStage="model_thinking"
      workExpanded={workExpanded}
      segments={segments}
    >
      {null}
    </ConversationProcessDisclosure>,
  );
  const liveActivity = () => host.querySelector<HTMLElement>('[data-codex-process-live-activity="true"]');
  try {
    await act(async () => render(true));
    expect(host.querySelector('[data-codex-process-work-expanded="true"]')).not.toBeNull();
    expect(liveActivity()).toBeNull();
    expect(host.textContent?.match(new RegExp(liveThought, "g"))).toHaveLength(1);
    expect(host.querySelector("[data-timeline-thought]")?.closest("[hidden], [inert]")).toBeNull();
    expect(host.querySelector("[data-timeline-tool]")?.textContent).toBe("读取配置");
    expect(host.querySelector("[data-timeline-error]")?.textContent).toBe("执行失败");
    expect(host.querySelector("[data-codex-final-response]")?.textContent).toBe("最终答复");

    await act(async () => render(false));
    expect(liveActivity()?.getAttribute("data-codex-process-live-activity-kind")).toBe("reasoning");
    expect(liveActivity()?.textContent).toBe(liveThought);
    expect(host.querySelector("[data-timeline-thought]")?.closest("[hidden][inert]")).not.toBeNull();
    expect(host.querySelectorAll('[data-codex-tool-summary="true"]')).toHaveLength(2);
    expect(host.querySelector('[data-codex-tool-summary-state="failed"]')).not.toBeNull();
    expect(host.querySelector("[data-codex-final-response]")?.textContent).toBe("最终答复");
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});

it("keeps a user-opened streaming trail open after settle and restores focus on collapse", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const render = (streaming: boolean) => root.render(
    <ConversationProcessDisclosure cells={[]} language="en" turnStreaming={streaming}>
      <button type="button">Tool action</button>
    </ConversationProcessDisclosure>,
  );
  try {
    await act(async () => render(true));
    const summary = host.querySelector("summary")!;
    const content = host.querySelector('div[aria-hidden="false"]')!;
    expect(content.hasAttribute("inert")).toBe(false);
    await act(async () => summary.click());
    expect(host.querySelector('div[aria-hidden="true"]')?.hasAttribute("inert")).toBe(true);
    // The live trail stays mounted after its collapse animation finishes.
    await act(async () => new Promise((resolve) => setTimeout(resolve, 320)));
    expect(host.querySelector("button")).not.toBeNull();
    expect(host.querySelector('div[aria-hidden="true"]')?.hasAttribute("inert")).toBe(true);
    await act(async () => summary.click());
    await act(async () => new Promise((resolve) => setTimeout(resolve, 40)));
    host.querySelector("button")!.focus();
    await act(async () => render(false));
    expect(summary.getAttribute("aria-expanded")).toBe("true");
    expect(document.activeElement).toBe(host.querySelector("button"));
    await act(async () => summary.click());
    expect(document.activeElement).toBe(summary);
    expect(host.querySelector('div[aria-hidden="true"]')?.hasAttribute("inert")).toBe(true);
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});

it("keeps an explicit collapsed choice through settled and running state changes", async () => {
  const host = document.createElement("div");
  const root = createRoot(host);
  const render = (streaming: boolean) => root.render(
    <ConversationProcessDisclosure cells={[]} language="en" turnStreaming={streaming}>
      <span>Tool activity</span>
    </ConversationProcessDisclosure>,
  );
  try {
    await act(async () => render(true));
    const summary = host.querySelector("summary")!;
    await act(async () => summary.click());
    await act(async () => render(false));
    expect(summary.getAttribute("aria-expanded")).toBe("false");
    await act(async () => render(true));
    expect(summary.getAttribute("aria-expanded")).toBe("false");
  } finally {
    await act(async () => root.unmount());
  }
});

it("still auto-collapses an untouched running trail when it settles", async () => {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const render = (streaming: boolean) => root.render(
    <ConversationProcessDisclosure cells={[]} language="en" turnStreaming={streaming}>
      <button type="button">Tool action</button>
    </ConversationProcessDisclosure>,
  );
  try {
    await act(async () => render(true));
    host.querySelector("button")!.focus();
    await act(async () => render(false));
    expect(host.querySelector("summary")!.getAttribute("aria-expanded")).toBe("false");
    expect(document.activeElement).toBe(host.querySelector("summary"));
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});
