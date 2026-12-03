// @vitest-environment happy-dom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { LauncherAssistantDispatch } from "../../../api/launcherAssistant";
import { projectAssistantDispatchTasks } from "./assistantDispatchTasks";
import type { AssistantTask } from "./assistantTeamRunTasks";
import { LauncherAssistantTaskDetail } from "./LauncherAssistantTaskDetail";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function makeDispatchTask(overrides: Partial<LauncherAssistantDispatch> = {}): AssistantTask {
  const row: LauncherAssistantDispatch = {
    dispatchId: "dispatch-1",
    projectId: "project-1",
    agentId: "agent-1",
    agentName: "资料收集员",
    title: "整理周报",
    nativeTaskId: "native-1",
    receipt: { taskId: "native-1", status: "running", shouldPoll: true },
    ...overrides,
  };
  return { ...projectAssistantDispatchTasks([row]).tasks[0], kind: "dispatch" };
}

describe("LauncherAssistantTaskDetail progress rendering", () => {
  let host: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date("2026-12-03T03:45:00Z"));
    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
  });

  afterEach(() => {
    act(() => { root.unmount(); });
    host.remove();
    vi.useRealTimers();
  });

  function renderDetail(task: AssistantTask, lang: "zh" | "en" = "zh") {
    act(() => {
      root.render(
        <LauncherAssistantTaskDetail
          task={task}
          lang={lang}
          actionsEnabled
          cleanupBusy={false}
          onClose={vi.fn()}
          onReview={vi.fn()}
          onApproval={vi.fn()}
          onDelete={vi.fn()}
          onCloseAutoFocus={vi.fn()}
        />,
      );
    });
  }

  it("renders phase, active tool, completed tool calls, relative time, and awaiting approval badge", () => {
    const task = makeDispatchTask({
      receipt: {
        taskId: "native-1",
        status: "running",
        shouldPoll: true,
        progress: {
          phase: "tool_calling",
          activeToolName: "read_file",
          completedToolCalls: 3,
          lastActivityAt: "2026-12-03T03:43:00Z",
          awaitingApproval: true,
        },
      },
    });
    renderDetail(task, "zh");
    const progressSection = document.body.querySelector("[data-dispatch-progress]");
    expect(progressSection).not.toBeNull();
    const text = progressSection?.textContent ?? "";
    expect(text).toContain("调用工具");
    expect(text).toContain("read_file");
    expect(text).toContain("已完成 3 次工具调用");
    expect(text).toContain("2分钟前");
    expect(text).toContain("等待审批");
  });

  it("falls back to the fixed running copy when progress is absent", () => {
    renderDetail(makeDispatchTask(), "zh");
    const progressSection = document.body.querySelector("[data-dispatch-progress]");
    expect(progressSection?.textContent).toContain("助理正在推进这项任务。");
  });

  it("does not render progress for terminal tasks even if raw receipt carried one", () => {
    const task = makeDispatchTask({
      receipt: {
        taskId: "native-1",
        status: "succeeded",
        shouldPoll: false,
        resultSummary: "已完成汇总",
        progress: {
          phase: "answering",
          activeToolName: "write_file",
          completedToolCalls: 5,
          lastActivityAt: "2026-12-03T03:44:00Z",
          awaitingApproval: false,
        },
      },
    });
    renderDetail(task, "zh");
    expect(document.body.querySelector("[data-dispatch-progress]")).toBeNull();
  });

  it("displays an unknown phase value verbatim", () => {
    const task = makeDispatchTask({
      receipt: {
        taskId: "native-1",
        status: "running",
        shouldPoll: true,
        progress: {
          phase: "custom_experimental_phase",
          activeToolName: null,
          completedToolCalls: 0,
          lastActivityAt: null,
          awaitingApproval: false,
        },
      },
    });
    renderDetail(task, "zh");
    const progressSection = document.body.querySelector("[data-dispatch-progress]");
    expect(progressSection?.textContent).toContain("custom_experimental_phase");
  });
});
