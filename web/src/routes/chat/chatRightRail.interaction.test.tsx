/** @vitest-environment happy-dom */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React, { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";

import { queryKeys } from "../../api/queryKeys";
import { FinancialAssistantChatNote } from "../finance/FinancialAssistantChatNote";
import { VuiProvider } from "../../components/vui";
import { ChatRightRail, type ChatRightRailSideClient } from "./ChatRightRail";
import {
  EMPTY_CHAT_RIGHT_RAIL,
  openChatRightRailTab,
  type ChatRightRailModel,
} from "./chatRightRailModel";

const filesApi = vi.hoisted(() => ({
  fetchFileContent: vi.fn(async (path: string) => ({
    path,
    language: "markdown",
    content: "文件正文",
    truncated: false,
  })),
}));

vi.mock("../../api/files", () => filesApi);

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const emptyReview = {
  sessionTitle: "这次对话",
  sessionEmptyLabel: "这次对话还没有改动文件",
  sessionPaths: [] as string[],
  sessionSelectedPath: null,
  sessionChangedPaths: new Set<string>(),
  gitTitle: "仓库",
  gitEmptyLabel: "工作区是干净的",
  gitPending: false,
  gitPendingLabel: "正在读取仓库",
  gitUnavailableLabel: "",
  gitPaths: [] as string[],
  gitSelectedPath: null,
  diff: undefined,
  diffLoading: false,
  hasDiff: false,
  file: null,
  fileLoading: false,
  fileError: "",
  sourceLabel: "当前会话",
  onSelectSessionFile: () => undefined,
  onSelectGitFile: () => undefined,
};

function Harness({ client, initialModel = EMPTY_CHAT_RIGHT_RAIL, sessionKind, preface }: {
  client: ChatRightRailSideClient;
  initialModel?: ChatRightRailModel;
  sessionKind?: string;
  preface?: React.ReactNode;
}) {
  const [model, setModel] = useState<ChatRightRailModel>(initialModel);
  return (
    <>
      <output data-testid="model-state">{JSON.stringify(model)}</output>
      <ChatRightRail
        className="rail"
        lang="zh"
        sessionId="parent-1"
        sessionKind={sessionKind}
        model={model}
        onModelChange={setModel}
        onCollapse={() => undefined}
        preface={preface}
        devtools={{ phase: "idle", status: "ready", messages: [] }}
        terminalRun={null}
        terminalMountedInCenter={false}
        onOpenFile={() => undefined}
        review={emptyReview}
        sideClient={client}
      />
    </>
  );
}

describe("chat right rail interaction", () => {
  let root: Root | null = null;
  let container: HTMLDivElement | null = null;

  afterEach(async () => {
    if (root) {
      await act(async () => {
        root?.unmount();
      });
    }
    container?.remove();
    root = null;
    container = null;
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  async function mount(
    client: ChatRightRailSideClient,
    initialModel = EMPTY_CHAT_RIGHT_RAIL,
    prepare?: (queryClient: QueryClient) => void,
    sessionKind?: string,
    preface?: React.ReactNode,
  ) {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    prepare?.(queryClient);
    await act(async () => {
      root?.render(
        <VuiProvider>
          <QueryClientProvider client={queryClient}>
            <MemoryRouter initialEntries={["/chat?session=parent-1"]}>
              <Harness client={client} initialModel={initialModel} sessionKind={sessionKind} preface={preface} />
            </MemoryRouter>
          </QueryClientProvider>
        </VuiProvider>,
      );
    });
    return container;
  }

  it("closes other tabs from the menu, closes a tab on middle click, and reorders by drag", async () => {
    const client: ChatRightRailSideClient = {
      submit: async () => undefined,
      fetchDetail: async () => ({ currentPhase: "idle", status: "ready", messages: [] }),
    };
    let model = openChatRightRailTab(EMPTY_CHAT_RIGHT_RAIL, { kind: "browser", title: "浏览器" });
    model = openChatRightRailTab(model, { kind: "review", title: "审查" });
    model = openChatRightRailTab(model, { kind: "terminal", title: "终端" });
    const host = await mount(client, model);
    const moving = host.querySelector<HTMLElement>('[data-chat-right-rail-tab="browser"]');
    const over = host.querySelector<HTMLElement>('[data-chat-right-rail-tab="terminal"]');
    const data = typeof DataTransfer === "undefined" ? undefined : new DataTransfer();
    await act(async () => {
      moving?.dispatchEvent(new DragEvent("dragstart", { bubbles: true, dataTransfer: data }));
      over?.dispatchEvent(new DragEvent("drop", { bubbles: true, dataTransfer: data }));
    });
    const stored = JSON.parse(host.querySelector('[data-testid="model-state"]')?.textContent || "{}") as ChatRightRailModel;
    expect(stored.tabs.map((tab) => tab.id)).toEqual(["review", "terminal", "browser"]);
    expect(stored.activeId).toBe("terminal");

    const reviewTab = host.querySelector<HTMLElement>('[data-chat-right-rail-tab="review"]');
    await act(async () => {
      reviewTab?.dispatchEvent(new MouseEvent("contextmenu", {
        bubbles: true,
        cancelable: true,
        clientX: 24,
        clientY: 32,
      }));
    });
    const closeOthers = Array.from(document.querySelectorAll('[role="menuitem"]')).find((item) => (
      item.textContent === "关闭其他标签"
    ));
    expect(closeOthers).toBeTruthy();
    await act(async () => {
      closeOthers?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    });
    expect(host.querySelector('[data-chat-right-rail-tab="review"]')).toBeTruthy();
    expect(host.querySelector('[data-chat-right-rail-tab="browser"]')).toBeNull();
    expect(host.querySelector('[data-chat-right-rail-tab="terminal"]')).toBeNull();

    await act(async () => {
      host.querySelector('[data-chat-right-rail-tab="review"]')?.dispatchEvent(new MouseEvent("auxclick", {
        bubbles: true,
        cancelable: true,
        button: 1,
      }));
    });
    expect(host.textContent).toContain("打开标签页");
  });

  it("shows a file tab's text and keeps the center-open action", async () => {
    const client: ChatRightRailSideClient = {
      submit: async () => undefined,
      fetchDetail: async () => ({ currentPhase: "idle", status: "ready", messages: [] }),
    };
    const model = openChatRightRailTab(EMPTY_CHAT_RIGHT_RAIL, {
      kind: "file",
      title: "a.md",
      filePath: "C:/repo/a.md",
    });
    const truncatedFile = {
      path: "C:/repo/a.md",
      language: "markdown",
      content: "文件正文",
      truncated: true,
    };
    // The stale cache refetch must preserve this test's file fixture; the
    // default API mock otherwise replaces it with an untruncated response.
    filesApi.fetchFileContent.mockResolvedValueOnce(truncatedFile);
    const host = await mount(client, model, (queryClient) => {
      queryClient.setQueryData(queryKeys.fileContent("C:/repo/a.md"), truncatedFile);
    });
    expect(host.textContent).toContain("文件正文");
    expect(host.textContent).toContain("只显示了前面一部分");
    expect(host.textContent).toContain("在对话中打开");
    expect(host.textContent).toContain("C:/repo/a.md");
  });

  it("does not duplicate the floating todo checklist in the legacy plan tab", async () => {
    const client: ChatRightRailSideClient = {
      submit: async () => undefined,
      fetchDetail: async () => ({ currentPhase: "idle", status: "ready", messages: [] }),
    };
    const model = openChatRightRailTab(EMPTY_CHAT_RIGHT_RAIL, { kind: "plan", title: "计划" });
    const host = document.createElement("div");
    document.body.appendChild(host);
    const railRoot = createRoot(host);
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    await act(async () => {
      railRoot.render(
        <VuiProvider>
          <QueryClientProvider client={queryClient}>
            <MemoryRouter>
              <ChatRightRail
                className="rail"
                lang="zh"
                sessionId="parent-1"
                model={model}
                onModelChange={() => undefined}
                onCollapse={() => undefined}
                devtools={{
                  phase: "running",
                  status: "running",
                  messages: [{
                    id: "a1",
                    role: "assistant",
                    timestamp: "2026-10-12T10:00:00Z",
                    turnId: "a1-turn",
                    status: "running",
                    turnItems: [{
                      id: "t1", itemId: "t1", type: "tool_call", version: 3 as const,
                      sessionId: "parent-1", turnId: "a1-turn", status: "completed",
                      revision: 1, sequence: 1, callId: "call-1", toolName: "todo_write",
                      input: JSON.stringify({ todos: [
                        { content: "对齐过程行", activeForm: "对齐过程行", status: "completed" },
                        { content: "接上计划页签", activeForm: "接上计划页签", status: "in_progress" },
                      ] }),
                    } as never],
                  }],
                }}
                terminalRun={null}
                terminalMountedInCenter={false}
                onOpenFile={() => undefined}
                review={emptyReview}
                sideClient={client}
              />
            </MemoryRouter>
          </QueryClientProvider>
        </VuiProvider>,
      );
    });
    await act(async () => { await Promise.resolve(); });
    expect(host.querySelector('[data-testid="todo-checklist-items"]')).toBeNull();
    expect(host.textContent).not.toContain("对齐过程行");
    expect(host.textContent).not.toContain("接上计划页签");
    await act(async () => railRoot.unmount());
    host.remove();
  });

  it("renders the assistant note in the rail body", async () => {
    const client: ChatRightRailSideClient = {
      submit: async () => undefined,
      fetchDetail: async () => ({ currentPhase: "idle", status: "ready", messages: [] }),
    };
    const host = await mount(client, EMPTY_CHAT_RIGHT_RAIL, (queryClient) => {
      queryClient.setQueryData(queryKeys.financialAssistants(), [{
        agentId: "finance-a", agentCode: "A086", displayName: "炒股智能体", status: "active",
        setupStatus: "ready", directSessionId: "parent-1", knowledgeBaseId: "agent:finance-a:reports",
        knowledgeReadable: true, modelStatus: "configured_unverified", reportStatus: "not_configured",
        newsDelegationStatus: "disabled", marketDataStatus: "not_connected", privateLedgerStatus: "not_implemented",
        tradingEnabled: false,
      }]);
    }, undefined, <FinancialAssistantChatNote sessionId="parent-1" lang="zh" />);
    await act(async () => { await Promise.resolve(); });
    expect(host.textContent).toContain("不会实盘下单");
    expect(host.textContent).toContain("暂无分钟行情");
  });
});
