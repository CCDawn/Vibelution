/** @vitest-environment happy-dom */
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ResearchCurrentTaskInspector } from "./ResearchCurrentTaskInspector";
import type { ResearchWorkflowContext } from "./researchWorkflowContextModel";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function context(overrides: Partial<ResearchWorkflowContext["view"]> = {}): ResearchWorkflowContext {
  return {
    scope: {
      key: "research-team::challenge-cup-research::SCI-004::run-4",
      teamId: "research-team",
      workflowId: "challenge-cup-research",
      questionId: "SCI-004",
      runId: "run-4",
      runVersion: 1,
    },
    loadState: "ready",
    currentTask: {
      key: "task-1",
      stage: "hypothesis_first",
      step: "review",
      status: "waiting_system",
      title: "本轮评审正在整理",
      detail: "系统正在把讨论整理成保留结论、反对意见和证据缺口；完成后需要你确认。",
      targetNodeId: "hf_meeting_1",
      navigationAction: { targetNodeId: "hf_meeting_1", label: "查看评审讨论" },
      commandAction: null,
      authority: "hypothesis_first",
    },
    stages: [],
    view: {
      panel: "node",
      selectedNodeId: "hf_meeting_1",
      selectedIsCurrentTask: true,
      archiveMode: false,
      ...overrides,
    },
  };
}

async function render(ui: React.ReactElement) {
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);
  await act(async () => root.render(ui));
  return { container, root };
}

describe("ResearchCurrentTaskInspector", () => {
  it.each(["evidence", "timeline"] as const)("never carries a main-task mutation into %s", async (panel) => {
    const current = context({ panel, selectedNodeId: "ksf_evidence_relations", selectedIsCurrentTask: false });
    current.currentTask!.retryAction = { label: "重试主流程" };
    const { container, root } = await render(<ResearchCurrentTaskInspector context={current}
      onRetryDispatch={vi.fn()} footer={<button>重试假说设计</button>} />);
    expect(container.textContent).toContain("知识搜集子流程 · 证据关系");
    expect(container.textContent).not.toContain("重试主流程");
    expect(container.textContent).not.toContain("重试假说设计");
    expect(container.querySelector('[data-vui-region="current-task-action"]')?.textContent).toBe("");
    await act(async () => root.unmount());
  });
  it("keeps prerequisite instructions outside the narrow diagnostic header", async () => {
    const current = context();
    current.currentTask = { ...current.currentTask!, status: "blocked", detail: "knowledge_package_not_materialized;hypothesis_round_unconverged;template_baseline_missing" };
    const { container, root } = await render(<ResearchCurrentTaskInspector context={current} />);
    expect(container.querySelector('[data-vui="error-summary"] summary')?.textContent).toContain("前置条件未满足");
    expect(container.querySelector('[data-vui="error-summary"] summary')?.textContent).not.toContain("知识包尚未形成");
    expect(container.querySelectorAll('[aria-label="处理建议"] li')).toHaveLength(3);
    expect(container.querySelector('[aria-label="处理建议"]')?.textContent).toContain("检查本轮有效候选");
    await act(async () => root.unmount());
  });
  it("uses English accessibility labels for task actions and suggested actions", async () => {
    const loading = context();
    loading.currentTask = null;
    loading.loadState = "loading";
    const loadingView = await render(<ResearchCurrentTaskInspector context={loading} lang="en" />);
    expect(loadingView.container.querySelector('section[aria-label="Current task actions"]')).not.toBeNull();
    await act(async () => loadingView.root.unmount());

    const blocked = context();
    blocked.currentTask = { ...blocked.currentTask!, status: "blocked", detail: "knowledge_package_not_materialized;hypothesis_round_unconverged;template_baseline_missing" };
    const blockedView = await render(<ResearchCurrentTaskInspector context={blocked} lang="en" />);
    expect(blockedView.container.querySelectorAll('[aria-label="Suggested actions"] li')).toHaveLength(3);
    expect(blockedView.container.querySelector('section[aria-label="Current task actions"]')).not.toBeNull();
    await act(async () => blockedView.root.unmount());
  });
  afterEach(() => {
    document.body.innerHTML = "";
  });

  it("keeps the current command outside the scrollable body", async () => {
    const { container, root } = await render(
      <ResearchCurrentTaskInspector context={context()} footer={<button type="button">确认并结束本轮</button>}>
        <div>评审内容</div>
      </ResearchCurrentTaskInspector>,
    );

    expect(container.querySelector('[data-vui-region="current-task-body"]')?.textContent).toContain("评审内容");
    expect(container.querySelector('[data-vui-region="current-task-action"]')?.textContent).toContain("确认并结束本轮");
    expect(container.querySelector('[role="status"]')?.textContent).toContain("保留结论、反对意见和证据缺口");

    await act(async () => root.unmount());
  });

  it("keeps header, body, and footer regions mounted while the task is loading", async () => {
    const loading = context();
    loading.currentTask = null;
    loading.loadState = "loading";
    const { container, root } = await render(
      <ResearchCurrentTaskInspector context={loading}>
        <div>启动流程</div>
      </ResearchCurrentTaskInspector>,
    );

    expect(container.querySelector('[data-vui-region="current-task-header"]')).not.toBeNull();
    expect(container.querySelector('[data-vui-region="current-task-body"]')?.textContent).toContain("启动流程");
    expect(container.querySelector('[data-vui-region="current-task-action"]')).not.toBeNull();

    await act(async () => root.unmount());
  });

  it("makes a selected history node read-only and returns focus ownership to the current task", async () => {
    const onReturn = vi.fn();
    const { container, root } = await render(
      <ResearchCurrentTaskInspector
        context={context({ selectedNodeId: "hf_generation", selectedIsCurrentTask: false })}
        footer={<button type="button">不应显示的写操作</button>}
        onReturnCurrentTask={onReturn}
      >
        <div>历史内容</div>
      </ResearchCurrentTaskInspector>,
    );

    expect(container.querySelector('[data-history-mode="true"]')).not.toBeNull();
    expect(container.textContent).toContain("所选节点详情 · 当前任务为“本轮评审正在整理”");
    expect(container.textContent).not.toContain("归档记录");
    expect(container.textContent).not.toContain("历史回顾 · 只读");
    expect(container.textContent).not.toContain("不应显示的写操作");
    expect(container.querySelector('[data-vui-region="current-task-action"]')?.textContent)
      .toBe("返回当前任务");
    const returnButton = Array.from(container.querySelectorAll("button")).find((button) => (
      button.textContent?.includes("返回当前任务")
    ));
    await act(async () => returnButton?.click());
    expect(onReturn).toHaveBeenCalledTimes(1);

    await act(async () => root.unmount());
  });

  it("announces stale-scope clearing without rendering an old task", async () => {
    const loading = context();
    loading.currentTask = null;
    loading.loadState = "scope_mismatch";
    const { container, root } = await render(<ResearchCurrentTaskInspector context={loading} />);

    expect(container.querySelector('[data-load-state="scope_mismatch"]')).not.toBeNull();
    expect(container.querySelector('[role="status"]')?.textContent).toBe("正在切换题目，旧任务已隐藏");

    await act(async () => root.unmount());
  });

  it("announces dispatch failure assertively and exposes a retry action", async () => {
    const failed = context();
    failed.currentTask = {
      ...failed.currentTask!,
      status: "failed_to_dispatch",
      title: "运行启动失败",
      detail: "运行在派发节点尝试前失败（dispatch_never_started），可以重试启动。",
      commandAction: null,
      retryAction: { label: "重试启动" },
    };
    const onRetry = vi.fn();
    const { container, root } = await render(
      <ResearchCurrentTaskInspector
        context={failed}
        onRetryDispatch={onRetry}
      />,
    );

    expect(container.querySelector('[data-task-status="failed_to_dispatch"]')).not.toBeNull();
    const detail = container.querySelector('[aria-live="assertive"]');
    expect(detail?.getAttribute("role")).toBe("alert");
    expect(detail?.textContent).toContain("dispatch_never_started");
    const retry = Array.from(container.querySelectorAll("button")).find((button) => (
      button.textContent?.includes("重试启动")
    ));
    expect(retry).not.toBeUndefined();
    await act(async () => retry?.click());
    expect(onRetry).toHaveBeenCalledTimes(1);

    await act(async () => root.unmount());
  });
});
