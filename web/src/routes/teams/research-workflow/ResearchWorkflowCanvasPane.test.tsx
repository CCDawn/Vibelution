/** @vitest-environment happy-dom */
import React, { act } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it } from "vitest";

import { queryKeys } from "../../../api/queryKeys";
import type { WorkflowLayoutInput } from "../../../components/vui";
import { ResearchProgressSummary } from "./ResearchProgressSummary";
import { ResearchWorkflowCanvasPane, resolveCanvasCurrentNodeIds } from "./ResearchWorkflowCanvasPane";

function makeQueryClient(language?: "zh" | "en") {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  queryClient.setQueryDefaults(queryKeys.configPublic(), { staleTime: Number.POSITIVE_INFINITY });
  queryClient.setQueryData(queryKeys.configPublic(), { language: language ?? "zh" });
  return queryClient;
}

async function renderPane(props: {
  graph?: WorkflowLayoutInput | null;
  overview?: React.ReactNode;
  selectedNodeId?: string;
  error?: string | null;
  language?: "zh" | "en";
  unavailableMessage?: string;
}) {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const container = document.createElement("div");
  document.body.appendChild(container);
  const root = createRoot(container);
  await act(async () => {
    root.render(
      <QueryClientProvider client={makeQueryClient(props.language)}>
        <ResearchWorkflowCanvasPane
          graph={props.graph ?? null}
          selectedNodeId={props.selectedNodeId ?? null}
          overview={props.overview}
          runtimeCurrentNodeIds={[]}
          error={props.error ?? null}
          unavailableMessage={props.unavailableMessage}
          onSelectNode={() => undefined}
        />
      </QueryClientProvider>,
    );
  });
  return { container, root };
}

describe("ResearchWorkflowCanvasPane", () => {
  let root: Root | null = null;

  afterEach(async () => {
    if (root) {
      await act(async () => root?.unmount());
      root = null;
    }
    document.body.innerHTML = "";
  });

  it("keeps blocked actions read only and opens scoped evidence", async () => {
    let opened = false;
    const rendered = await renderPane({
      graph: { nodes: [], stages: [], edges: [] },
      overview: <ResearchProgressSummary
        goal="隔离验收"
        task={{
          key: "review", stage: "hypothesis_first", step: "review", status: "blocked",
          title: "评审中", detail: "正在审核", targetNodeId: null, navigationAction: null,
          commandAction: { label: "执行命令", disabledReason: "缺少证据" }, authority: "hypothesis_first",
        }}
        reviews={2}
        selected={1}
        onEvidence={() => { opened = true; }}
      />,
    });
    root = rendered.root;
    const { container } = rendered;
    expect([...container.querySelectorAll("dt")].map(el => el.textContent))
      .toEqual(["研究目标", "当前进度", "实验结果", "待处理问题", "下一步"]);
    expect(container.textContent).toContain("缺少证据");
    expect(container.textContent).not.toContain("执行命令");
    await act(async () => container.querySelector<HTMLButtonElement>("dd button")!.click());
    expect(opened).toBe(true);
  });

  it("starts with the overview and keeps both canvas views available", async () => {
    const rendered = await renderPane({ graph: { nodes: [], stages: [], edges: [] }, overview: <p>目标摘要</p> });
    root = rendered.root;
    const button = (title: string) => Array.from(rendered.container.querySelectorAll("button")).find(b => b.textContent === title)!;
    expect(rendered.container.textContent).toContain("目标摘要");
    for (const title of ["阶段聚焦", "全流程", "研究概览"]) {
      await act(async () => button(title).click());
      expect(button(title).getAttribute("aria-pressed")).toBe("true");
      expect(rendered.container.textContent?.includes("目标摘要")).toBe(title === "研究概览");
    }
  });

  it.each([{ selectedNodeId: "node" }, { error: "error" }, { graph: null }])("does not cover a deep link, error or unavailable graph", async (props) => {
    const rendered = await renderPane({ graph: { nodes: [], stages: [], edges: [] }, overview: <p>目标摘要</p>, ...props });
    root = rendered.root;
    expect(rendered.container.textContent).not.toContain("目标摘要");
  });

  it("shows the loading state while the workflow definition is missing", async () => {
    const rendered = await renderPane({ graph: null });
    root = rendered.root;
    expect(rendered.container.textContent).toContain("加载流程定义");
    expect(rendered.container.querySelector('[role="alert"]')).toBeNull();
  });

  it("follows the shell language for the loading state", async () => {
    const rendered = await renderPane({ graph: null, language: "en" });
    root = rendered.root;
    expect(rendered.container.textContent).toContain("Loading workflow definition");
  });

  it("labels the canvas view scope in English when the shell language is English", async () => {
    const rendered = await renderPane({ graph: { stages: [], nodes: [], edges: [] }, language: "en" });
    root = rendered.root;
    expect(rendered.container.querySelector('[aria-label="Canvas view scope"]')).not.toBeNull();
  });

  it("surfaces the workspace error inline with an alert role", async () => {
    const rendered = await renderPane({ graph: null, error: "快照加载失败，请重试" });
    root = rendered.root;
    const alert = rendered.container.querySelector('[role="alert"]');
    expect(alert?.textContent).toContain("快照加载失败，请重试");
    expect(rendered.container.textContent).toContain("研究状态读取失败");
    expect(rendered.container.textContent).not.toContain("加载流程定义");
  });

  it("does not keep a loading message after the formal state read fails", async () => {
    const rendered = await renderPane({ graph: null, error: "FormalReadRuntimeUnavailable", unavailableMessage: "正在读取当前题目的研究状态" });
    root = rendered.root;
    expect(rendered.container.textContent).toContain("研究状态读取失败");
    expect(rendered.container.textContent).not.toContain("正在读取当前题目的研究状态");
  });

  it("clears the inline error once the workspace recovers", async () => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    const container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    const queryClient = makeQueryClient();
    const renderWithError = (error: string | null) => (
      <QueryClientProvider client={queryClient}>
        <ResearchWorkflowCanvasPane
          graph={null}
          selectedNodeId={null}
          runtimeCurrentNodeIds={[]}
          error={error}
          onSelectNode={() => undefined}
        />
      </QueryClientProvider>
    );
    await act(async () => {
      root?.render(renderWithError("运行事件流中断"));
    });
    expect(container.querySelector('[role="alert"]')?.textContent).toContain("运行事件流中断");

    await act(async () => {
      root?.render(renderWithError(null));
    });
    expect(container.querySelector('[role="alert"]')).toBeNull();
  });

  it("gives the hypothesis-first task cursor sole current-marker ownership", () => {
    expect(resolveCanvasCurrentNodeIds(["source_finding"], "hf_meeting_1")).toEqual([
      "hf_meeting_1",
    ]);
    expect(resolveCanvasCurrentNodeIds(["source_finding"], "source_finding")).toEqual([
      "source_finding",
    ]);
    expect(resolveCanvasCurrentNodeIds([], null)).toEqual([]);
    expect(resolveCanvasCurrentNodeIds(["source_finding", "knowledge_handoff"], " ")).toEqual([
      "source_finding",
      "knowledge_handoff",
    ]);
  });
});
