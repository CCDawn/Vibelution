/** @vitest-environment happy-dom */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React, { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import { dictionary } from "../../i18n/dictionary";
import { fetchSessionMessageCuration } from "../../api/chat";
import { queryKeys } from "../../api/queryKeys";
import { ConversationView } from "./ConversationView";
import type {
  AssistantConversationTurn,
  ConversationMessage,
  SessionMessageCurationAction,
  SessionMessageCurationMutationResponse,
} from "../../api/types";
import type { ConversationViewProps } from "./conversationViewTypes";

vi.mock("./LazyConversationMarkdownRenderer", async () => {
  const { ConversationMarkdownRenderer } = await import("./ConversationMarkdownRenderer");
  return { LazyConversationMarkdownRenderer: ConversationMarkdownRenderer };
});

// happy-dom has no layout, so react-virtual never materializes history rows.
// Enumerate every row so the curation action rail mounts like the SSR tests.
vi.mock("@tanstack/react-virtual", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@tanstack/react-virtual")>();
  return {
    ...actual,
    useVirtualizer: (options: { count?: number; estimateSize?: () => number; getItemKey?: (index: number) => string } & Record<string, unknown>) => {
      const size = () => (typeof options.estimateSize === "function" ? options.estimateSize() : 0);
      const items = Array.from({ length: options.count ?? 0 }, (_, index) => ({
        index,
        key: options.getItemKey?.(index) ?? String(index),
        size: size(),
        start: index * size(),
        end: (index + 1) * size(),
        lane: 0,
      }));
      return {
        options,
        getVirtualItems: () => items,
        getTotalSize: () => items.reduce((sum, item) => sum + item.size, 0),
        measureElement: () => undefined,
        scrollToIndex: () => undefined,
        resizeItem: () => undefined,
        getVirtualItemForOffset: () => items[0] ?? null,
        scrollRect: undefined,
      };
    },
  };
});

const setCuration = vi.fn<
  (sessionId: string, messageId: string, action: SessionMessageCurationAction) => Promise<SessionMessageCurationMutationResponse>
>();
vi.mock("../../api/chat", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/chat")>();
  return {
    ...actual,
    fetchSessionMessageCuration: vi.fn(async () => ({ items: [] })),
    setSessionMessageCuration: (sessionId: string, messageId: string, action: SessionMessageCurationAction) =>
      setCuration(sessionId, messageId, action),
  };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const ASSISTANT_MESSAGE: AssistantConversationTurn = {
  id: "message-curation-1",
  role: "assistant",
  timestamp: "2026-05-22T00:01:00Z",
  turnId: "turn-1",
  status: "completed",
  nodeId: "node-curation-1",
  turnItems: [
    {
      id: "message-curation-1-item-answer",
      itemId: "message-curation-1-item-answer",
      sessionId: "session-curation",
      turnId: "turn-1",
      version: 3,
      revision: 1,
      sequence: 1,
      type: "agent_message",
      phase: "final_answer",
      text: "答案正文",
      status: "completed",
      terminal: true,
    },
  ],
};

const USER_MESSAGE: ConversationMessage = {
  id: "curation-user",
  role: "user",
  content: "请回答",
  timestamp: "2026-05-22T00:00:00Z",
};

const STREAMING_PLACEHOLDER: AssistantConversationTurn = {
  ...ASSISTANT_MESSAGE,
  status: "running",
  turnItems: [],
};

const PARTIAL_ANSWER: AssistantConversationTurn = {
  ...ASSISTANT_MESSAGE,
  status: "running",
  turnItems: [{ ...ASSISTANT_MESSAGE.turnItems[0], status: "running", terminal: false }],
};

const STOPPED_ANSWER: AssistantConversationTurn = {
  ...PARTIAL_ANSWER,
  status: "failed",
  metadata: { interrupted: true },
  turnItems: [{ ...PARTIAL_ANSWER.turnItems[0], status: "failed" }],
};

type TranscriptProps = Pick<ConversationViewProps, "messages" | "activeTurnMessage" | "hasEarlierMessages" | "companionMode">;

describe("message curation feedback (excerpt granularity comms)", () => {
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
    setCuration.mockReset();
    vi.mocked(fetchSessionMessageCuration).mockClear();
  });

  async function renderCurationComposer(initialTranscript: TranscriptProps = { messages: [ASSISTANT_MESSAGE] }) {
    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    });
    queryClient.setQueryData(queryKeys.configPublic(), { language: "zh" });
    queryClient.setQueryData(["i18n", "dictionary-domains", "core,chat"], dictionary);
    queryClient.setQueryData(queryKeys.runtimeTasks("", "session-curation", "active"), { running: [] });

    function Harness(transcript: TranscriptProps) {
      const [value, setValue] = useState("");
      return (
        <QueryClientProvider client={queryClient}>
          <ConversationView
            sessionId="session-curation"
            title="Session"
            phase="ready"
            {...transcript}
            showHeader={false}
            showSessionOverview={false}
            showComposer
            defaultFileContext="workspace"
            composerValue={value}
            composerPlaceholder=""
            composerDisabled={false}
            composerPending={false}
            onComposerChange={setValue}
            onSubmit={() => undefined}
            onEditUserMessage={() => undefined}
          />
        </QueryClientProvider>
      );
    }

    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    async function renderTranscript(transcript: TranscriptProps) {
      await act(async () => {
        root?.render(<Harness {...transcript} />);
      });
    }
    await renderTranscript(initialTranscript);
    return renderTranscript;
  }

  function includeButton(): HTMLButtonElement {
    const button = Array.from(container?.querySelectorAll<HTMLButtonElement>("button") ?? [])
      .find((candidate) => (candidate.getAttribute("aria-label") ?? "").includes("片段"));
    if (!button) throw new Error("curation include button not mounted");
    return button;
  }

  it.each([
    { name: "an empty transcript", transcript: { messages: [] } },
    { name: "only a user message", transcript: { messages: [USER_MESSAGE] } },
    { name: "a streaming placeholder", transcript: { messages: [USER_MESSAGE], activeTurnMessage: STREAMING_PLACEHOLDER } },
    { name: "a companion answer", transcript: { messages: [ASSISTANT_MESSAGE], companionMode: true } },
  ])("skips the curation GET for $name", async ({ transcript }) => {
    await renderCurationComposer(transcript);
    expect(fetchSessionMessageCuration).not.toHaveBeenCalled();
  });

  it.each([
    "agent_inbox_message",
    "group_room_transcript",
    "turn_error",
    "cli_agent_lifecycle",
    "session_recovery_resumed",
  ])("skips the curation GET for a %s row", async (kind) => {
    await renderCurationComposer({ messages: [{ ...ASSISTANT_MESSAGE, metadata: { kind } }] });
    expect(fetchSessionMessageCuration).not.toHaveBeenCalled();
  });

  it("loads curation when streamed answer text settles", async () => {
    const renderTranscript = await renderCurationComposer({ messages: [USER_MESSAGE], activeTurnMessage: PARTIAL_ANSWER });
    expect(fetchSessionMessageCuration).not.toHaveBeenCalled();

    await renderTranscript({ messages: [USER_MESSAGE, ASSISTANT_MESSAGE] });

    expect(fetchSessionMessageCuration).toHaveBeenCalledExactlyOnceWith("session-curation");
    expect(includeButton()).not.toBeNull();
  });

  it("loads curation for a copyable partial answer after a stop", async () => {
    const renderTranscript = await renderCurationComposer({ messages: [USER_MESSAGE], activeTurnMessage: PARTIAL_ANSWER });
    expect(fetchSessionMessageCuration).not.toHaveBeenCalled();

    await renderTranscript({ messages: [USER_MESSAGE, STOPPED_ANSWER] });

    expect(fetchSessionMessageCuration).toHaveBeenCalledExactlyOnceWith("session-curation");
    expect(includeButton()).not.toBeNull();
  });

  it("loads curation as soon as a history page supplies the first settled answer", async () => {
    const renderTranscript = await renderCurationComposer({ messages: [USER_MESSAGE], hasEarlierMessages: true });
    expect(fetchSessionMessageCuration).not.toHaveBeenCalled();

    await renderTranscript({ messages: [ASSISTANT_MESSAGE, USER_MESSAGE] });

    expect(fetchSessionMessageCuration).toHaveBeenCalledExactlyOnceWith("session-curation");
    expect(includeButton()).not.toBeNull();
  });

  it("loads curation on initial render of settled history", async () => {
    await renderCurationComposer();

    expect(fetchSessionMessageCuration).toHaveBeenCalledExactlyOnceWith("session-curation");
    expect(includeButton()).not.toBeNull();
  });

  it("announces excerpt-granularity tooltips before the first click", () => {
    // The tooltip must say what gets curated: the excerpt from the session
    // start through this message, not a single message.
    expect(dictionary.zh.addToDataset).toContain("片段");
    expect(dictionary.zh.addToDataset).toContain("会话开头至此消息");
    expect(dictionary.zh.excludeFromDataset).toContain("会话开头至此消息");
    expect(dictionary.en.addToDataset).toContain("conversation start through this message");
  });

  it("shows the backend excerpt summary as a persistent dismissible notice", async () => {
    await renderCurationComposer();
    setCuration.mockResolvedValue({
      sessionId: "session-curation",
      messageId: "message-curation-1",
      action: "include",
      status: "included",
      candidateId: "candidate-1",
      caseId: "candidate-1",
      modelId: "model-1",
      datasetName: "positive",
      summary: "已把这条消息所在的片段纳入正例数据集。",
    });
    await act(async () => {
      includeButton().click();
    });
    const notice = () => container?.querySelector<HTMLElement>("[data-conversation-curation-feedback]");
    expect(notice()).not.toBeNull();
    expect(notice()?.textContent).toContain("已把这条消息所在的片段纳入正例数据集。");
    // Persistent: no 3-second auto-dismiss pass removes the summary.
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 40));
    });
    expect(notice()).not.toBeNull();
    // Dismissible through the explicit close control.
    const dismiss = container?.querySelector<HTMLButtonElement>('[aria-label="关闭提示"]');
    expect(dismiss).not.toBeNull();
    await act(async () => {
      dismiss?.click();
    });
    expect(notice()).toBeNull();
  });

  it("keeps the 409 conflict guidance visible with the review-workspace hint", async () => {
    await renderCurationComposer();
    const conflictError = Object.assign(
      new Error("这条消息所在的片段已进入另一侧数据集（或已丢弃），不能重复策展。"),
      { status: 409, code: null, details: null, name: "FetchJsonHttpError" },
    );
    setCuration.mockRejectedValue(conflictError);
    await act(async () => {
      includeButton().click();
    });
    const notice = () => container?.querySelector<HTMLElement>("[data-conversation-curation-feedback]");
    expect(notice()).not.toBeNull();
    expect(notice()?.textContent).toContain("不能重复策展");
    expect(notice()?.textContent).toContain("review 工作区");
    // The failed decision rolls the optimistic flip back, so the include
    // button stays available for a retry attempt.
    expect(setCuration).toHaveBeenCalledTimes(1);
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 40));
    });
    expect(notice()).not.toBeNull();
  });
});
