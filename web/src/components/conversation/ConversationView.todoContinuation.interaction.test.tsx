/** @vitest-environment happy-dom */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type {
  AssistantConversationTurn,
  ConversationMessage,
  SessionTurnItem,
} from "../../api/types/chat";
import { queryKeys } from "../../api/queryKeys";
import { dictionary } from "../../i18n/dictionary";
import { dictionaryChat } from "../../i18n/domains/dictionaryChat";
import { ConversationView } from "./ConversationView";
import {
  createComposerDraftStore,
  type ComposerDraftStore,
} from "./composerDraftStore";
import type { ConversationViewProps } from "./conversationViewTypes";

vi.mock("./LazyConversationMarkdownRenderer", async () => {
  const { ConversationMarkdownRenderer } = await import("./ConversationMarkdownRenderer");
  return { LazyConversationMarkdownRenderer: ConversationMarkdownRenderer };
});

vi.mock("@tanstack/react-virtual", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@tanstack/react-virtual")>();
  return {
    ...actual,
    useVirtualizer: (options: {
      count?: number;
      estimateSize?: () => number;
      getItemKey?: (index: number) => string;
    } & Record<string, unknown>) => {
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

vi.mock("../../api/chat", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/chat")>();
  return {
    ...actual,
    fetchSessionMessageCuration: vi.fn(async () => ({ items: [] })),
  };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const SESSION_ID = "session-todo";
const RUNTIME_API = {
  cacheKey: "todo-runtime-test",
  fetchConfigBootstrap: vi.fn(),
  fetchMessageCuration: vi.fn(),
  setMessageCuration: vi.fn(),
} as unknown as NonNullable<ConversationViewProps["runtimeApi"]>;

type TodoViewOptions = Omit<
  Partial<ConversationViewProps>,
  "onComposerChange" | "onSubmit" | "composerDraftStore"
> & {
  store?: ComposerDraftStore;
  initialDraft?: string;
};

const DEFAULT_TODOS = [
  { content: "Keep finished work", activeForm: "keeping finished work", status: "completed" },
  { content: "Verify contract", activeForm: "verifying contract", status: "in_progress" },
  { content: "Add regression test", activeForm: "adding regression test", status: "pending" },
];

function todoToolItem(
  id: string,
  todos: Array<{ content: string; activeForm?: string; status: string }>,
  sequence: number,
  turnId: string,
  sessionId: string,
): SessionTurnItem {
  return {
    id: `${id}-todo`,
    itemId: `${id}-todo`,
    type: "tool_call",
    version: 3,
    sessionId,
    turnId,
    status: "completed",
    revision: 1,
    sequence,
    callId: `${id}-call`,
    toolName: "todo_write",
    input: JSON.stringify({ todos }),
    terminal: true,
  } as SessionTurnItem;
}

function finalAnswerItem(id: string, sequence: number, turnId: string, sessionId: string): SessionTurnItem {
  return {
    id: `${id}-answer`,
    itemId: `${id}-answer`,
    type: "agent_message",
    version: 3,
    sessionId,
    turnId,
    phase: "final_answer",
    status: "completed",
    revision: 1,
    sequence,
    text: "Completed turn.",
    terminal: true,
  } as SessionTurnItem;
}

function assistantWithTodo(
  id = "assistant-todo",
  options: {
    turnId?: string;
    sessionId?: string;
    timestamp?: string;
    todos?: typeof DEFAULT_TODOS;
  } = {},
): AssistantConversationTurn {
  const turnId = options.turnId ?? `${id}-turn`;
  const sessionId = options.sessionId ?? SESSION_ID;
  return {
    id,
    role: "assistant",
    timestamp: options.timestamp ?? "2026-12-26T08:00:00.000Z",
    turnId,
    status: "completed",
    turnItems: [
      todoToolItem(id, options.todos ?? DEFAULT_TODOS, 1, turnId, sessionId),
      finalAnswerItem(id, 2, turnId, sessionId),
    ],
  };
}

function runningAssistant(id = "assistant-running", sessionId = SESSION_ID): AssistantConversationTurn {
  const turnId = `${id}-turn`;
  return {
    id,
    role: "assistant",
    timestamp: "2026-12-26T08:01:00.000Z",
    turnId,
    status: "running",
    turnItems: [{
      id: `${id}-answer`,
      itemId: `${id}-answer`,
      type: "agent_message",
      version: 3,
      sessionId,
      turnId,
      phase: "final_answer",
      status: "running",
      revision: 1,
      sequence: 1,
      text: "Still working.",
      terminal: false,
    } as SessionTurnItem],
  };
}

function userMessage(id = "user-message", sessionId = SESSION_ID): ConversationMessage {
  return {
    id,
    role: "user",
    content: "Continue this plan.",
    timestamp: "2026-12-26T07:59:00.000Z",
    metadata: { sessionId },
  } as ConversationMessage;
}

describe("ConversationView todo continuation", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(
      JSON.stringify({
        controlToken: "test-control-token",
        header: "X-Vibelution-Control-Token",
        suggestion: "",
        starters: [],
        items: [],
      }),
      { status: 200, headers: { "Content-Type": "application/json" } },
    )));
  });

  let root: Root | null = null;
  let container: HTMLDivElement | null = null;
  let queryClient: QueryClient | null = null;

  afterEach(async () => {
    vi.restoreAllMocks();
    if (root) {
      await act(async () => {
        root?.unmount();
      });
    }
    container?.remove();
    queryClient?.clear();
    root = null;
    container = null;
    queryClient = null;
    vi.unstubAllGlobals();
  });

  async function mountTodoConversation(options: TodoViewOptions = {}) {
    const query = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    });
    queryClient = query;
    query.setQueryData(queryKeys.configPublic(), { language: "zh" });
    query.setQueryData(["i18n", "dictionary-domains", "core,chat"], dictionary);

    const current: Partial<ConversationViewProps> = {};
    let draftStore = options.store ?? createComposerDraftStore(options.initialDraft ?? "");
    const onComposerChange = vi.fn<(value: string) => void>();
    const onSubmit = vi.fn<() => void>();

    const applyOptions = (next: TodoViewOptions) => {
      const { store, initialDraft: _initialDraft, ...props } = next;
      if (store) {
        draftStore = store;
      }
      Object.assign(current, props);
    };
    applyOptions(options);

    const element = () => {
      const sessionId = current.sessionId ?? SESSION_ID;
      query.setQueryData(queryKeys.sessionMessageCuration(sessionId), { sessionId, items: [] });
      const runtimeApi = current.runtimeApi;
      if (runtimeApi) {
        query.setQueryData([runtimeApi.cacheKey, "config"], { language: "zh" });
        query.setQueryData([runtimeApi.cacheKey, "curation", sessionId], { items: [] });
      }
      const props: ConversationViewProps = {
        sessionId,
        title: "Session",
        phase: "ready",
        messages: [assistantWithTodo()],
        showHeader: false,
        showSessionOverview: false,
        showComposer: true,
        processDisplayMode: "trace",
        composerPlaceholder: "Type",
        composerDisabled: false,
        composerPending: false,
        composerActionMode: "send",
        defaultFileContext: "workspace",
        composerDraftStore: draftStore,
        onComposerChange,
        onSubmit,
        ...current,
      };
      return (
        <QueryClientProvider client={query}>
          <ConversationView {...props} />
        </QueryClientProvider>
      );
    };

    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    await act(async () => {
      root?.render(element());
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    return {
      container,
      onComposerChange,
      onSubmit,
      getStore: () => draftStore,
      render: async (next: TodoViewOptions) => {
        applyOptions(next);
        await act(async () => {
          root?.render(element());
          await new Promise((resolve) => setTimeout(resolve, 0));
        });
      },
    };
  }

  function continueButton(host: ParentNode = container!): HTMLButtonElement | null {
    return host.querySelector<HTMLButtonElement>('[data-testid="todo-continue-unfinished"]');
  }

  function reactOnClick(element: Element): () => void {
    const key = Object.keys(element).find((name) => name.startsWith("__reactProps$"));
    const props = key
      ? (element as unknown as Record<string, {
          onClick?: (event: { preventDefault: () => void; stopPropagation: () => void }) => void;
        }>)[key]
      : undefined;
    const handler = props?.onClick;
    if (!handler) {
      throw new Error("continue button click handler not found");
    }
    return () => handler({
      preventDefault: () => undefined,
      stopPropagation: () => undefined,
    });
  }

  it("prefills one editable draft with preserved completed items without sending", async () => {
    const mounted = await mountTodoConversation();
    const button = continueButton();
    expect(button).not.toBeNull();
    expect(button?.disabled).toBe(false);

    await act(async () => {
      button?.click();
    });

    const draft = mounted.getStore().getSnapshot();
    expect(mounted.onComposerChange).toHaveBeenCalledTimes(1);
    expect(mounted.onComposerChange).toHaveBeenCalledWith(draft);
    expect(mounted.onSubmit).not.toHaveBeenCalled();
    expect(draft).toContain(`1. [${dictionaryChat.zh.todoProgressRunning}] Verify contract`);
    expect(draft).toContain(`2. [${dictionaryChat.zh.todoProgressPending}] Add regression test`);
    expect(draft).toContain("1. Keep finished work");
    expect(draft).toContain(dictionaryChat.zh.todoContinuePromptCompleted);
    expect(draft).toContain(dictionaryChat.zh.todoContinuePromptClosing);

    const textarea = mounted.container.querySelector<HTMLTextAreaElement>("textarea");
    expect(textarea?.value).toBe(draft);
    expect(document.activeElement).toBe(textarea);
    const filledButton = continueButton();
    expect(filledButton?.disabled).toBe(true);
    expect(filledButton?.getAttribute("title")).toBe(dictionaryChat.zh.todoContinueBlockedExistingDraft);
  });

  it("keeps an existing user draft untouched", async () => {
    const store = createComposerDraftStore("Existing user draft");
    const mounted = await mountTodoConversation({ store });
    const button = continueButton();

    expect(button?.disabled).toBe(true);
    expect(button?.getAttribute("title")).toBe(dictionaryChat.zh.todoContinueBlockedExistingDraft);
    await act(async () => {
      button?.click();
    });

    expect(mounted.getStore().getSnapshot()).toBe("Existing user draft");
    expect(mounted.onComposerChange).not.toHaveBeenCalled();
    expect(mounted.onSubmit).not.toHaveBeenCalled();
  });

  it("rechecks the live draft at click time when an old button is still mounted", async () => {
    const store = createComposerDraftStore("");
    const mounted = await mountTodoConversation({ store });
    const click = reactOnClick(continueButton()!);

    await act(async () => {
      store.set("Typed a moment ago");
      click();
    });

    expect(store.getSnapshot()).toBe("Typed a moment ago");
    expect(mounted.onComposerChange).not.toHaveBeenCalled();
    expect(mounted.onSubmit).not.toHaveBeenCalled();
  });

  it("rejects stale callbacks after a session switch or a newer checklist replaces the plan", async () => {
    const firstStore = createComposerDraftStore("");
    const secondStore = createComposerDraftStore("");
    const mounted = await mountTodoConversation({
      sessionId: SESSION_ID,
      store: firstStore,
      messages: [assistantWithTodo("assistant-first")],
    });
    const staleSessionClick = reactOnClick(continueButton()!);

    await mounted.render({
      sessionId: "session-other",
      store: secondStore,
      messages: [assistantWithTodo("assistant-other", { sessionId: "session-other" })],
    });
    await act(async () => {
      staleSessionClick();
    });
    expect(firstStore.getSnapshot()).toBe("");
    expect(secondStore.getSnapshot()).toBe("");
    expect(mounted.onComposerChange).not.toHaveBeenCalled();

    const stalePlanClick = reactOnClick(continueButton()!);
    await mounted.render({
      messages: [assistantWithTodo("assistant-newer", {
        sessionId: "session-other",
        todos: [{
          content: "Newest unfinished work",
          activeForm: "doing newest work",
          status: "pending",
        }] as unknown as typeof DEFAULT_TODOS,
      })],
    });
    await act(async () => {
      stalePlanClick();
    });
    expect(secondStore.getSnapshot()).toBe("");
    expect(mounted.onComposerChange).not.toHaveBeenCalled();
  });

  it("exposes the action only on the newest persisted checklist turn", async () => {
    const older = assistantWithTodo("assistant-older", {
      timestamp: "2026-12-26T07:00:00.000Z",
      todos: [{
        content: "Old unfinished work",
        activeForm: "doing old work",
        status: "pending",
      }] as unknown as typeof DEFAULT_TODOS,
    });
    const newer = assistantWithTodo("assistant-newer", {
      timestamp: "2026-12-26T08:00:00.000Z",
    });
    const mounted = await mountTodoConversation({ messages: [older, newer] });
    const buttons = mounted.container.querySelectorAll('[data-testid="todo-continue-unfinished"]');
    const newerRow = mounted.container.querySelector('[data-conversation-message-id="assistant-newer"]');
    const olderRow = mounted.container.querySelector('[data-conversation-message-id="assistant-older"]');

    expect(buttons).toHaveLength(1);
    expect(newerRow?.contains(buttons[0] ?? null)).toBe(true);
    expect(olderRow?.contains(buttons[0] ?? null)).toBe(false);
  });

  it("attaches recovery to the folded row that renders the newest persisted checklist", async () => {
    const firstSegment: AssistantConversationTurn = {
      id: "session-message-1",
      role: "assistant",
      timestamp: "2026-12-26T08:00:00.000Z",
      turnId: "turn-folded",
      status: "completed",
      turnItems: [finalAnswerItem("folded", 1, "turn-folded", SESSION_ID)],
    };
    const secondSegment: AssistantConversationTurn = {
      id: "session-message-2",
      role: "assistant",
      timestamp: "2026-12-26T08:00:00.000Z",
      turnId: "turn-folded",
      status: "completed",
      turnItems: [todoToolItem("folded", DEFAULT_TODOS, 2, "turn-folded", SESSION_ID)],
    };
    const mounted = await mountTodoConversation({ messages: [firstSegment, secondSegment] });
    const row = mounted.container.querySelector('[data-conversation-message-id="session-message-1"]');
    const button = continueButton(mounted.container);

    expect(row?.contains(button ?? null)).toBe(true);
    expect(mounted.container.querySelector('[data-conversation-message-id="session-message-2"]')).toBeNull();
    await act(async () => {
      button?.click();
    });
    expect(mounted.getStore().getSnapshot()).toContain("Verify contract");
    expect(mounted.onSubmit).not.toHaveBeenCalled();
  });

  it("does not offer stale work once a later turn has settled without a checklist", async () => {
    const later = assistantWithTodo("later", { timestamp: "2026-12-26T08:02:00.000Z" });
    later.turnItems = [finalAnswerItem("later", 1, "later-turn", SESSION_ID)];
    const mounted = await mountTodoConversation({ messages: [assistantWithTodo(), later] });
    expect(continueButton(mounted.container)).toBeNull();
  });

  it("disables recovery while a later assistant turn is still running", async () => {
    const mounted = await mountTodoConversation({
      messages: [
        assistantWithTodo("settled-todo", { timestamp: "2026-12-26T08:00:00.000Z" }),
        runningAssistant("later-running"),
      ],
    });
    const button = continueButton(mounted.container);

    expect(button).not.toBeNull();
    expect(button?.disabled).toBe(true);
    expect(button?.getAttribute("title")).toBe(dictionaryChat.zh.todoContinueBlockedBusy);
    expect(mounted.getStore().getSnapshot()).toBe("");
  });

  it("removes the action when the newest checklist has no unfinished work", async () => {
    const mounted = await mountTodoConversation({
      messages: [
        assistantWithTodo("assistant-older", { timestamp: "2026-12-26T07:00:00.000Z" }),
        assistantWithTodo("assistant-complete", {
          timestamp: "2026-12-26T08:00:00.000Z",
          todos: [{
            content: "Finished all work",
            activeForm: "finishing all work",
            status: "completed",
          }] as unknown as typeof DEFAULT_TODOS,
        }),
      ],
    });

    expect(continueButton(mounted.container)).toBeNull();
  });

  const blockedCases: Array<[
    string,
    TodoViewOptions,
    string,
  ]> = [
    ["a running session", { composerActionMode: "stop" }, dictionaryChat.zh.todoContinueBlockedBusy],
    ["a pending composer action", { composerPending: true }, dictionaryChat.zh.todoContinueBlockedBusy],
    ["pending safe guidance", { composerSafeGuidancePending: true }, dictionaryChat.zh.todoContinueBlockedBusy],
    ["a read-only session", { readOnlyReason: "Read only" }, dictionaryChat.zh.todoContinueBlockedReadOnly],
    [
      "inline message editing",
      { editingMessageId: "user-edit", messages: [userMessage("user-edit"), assistantWithTodo()] },
      dictionaryChat.zh.todoContinueBlockedEditing,
    ],
    [
      "queued messages",
      { followupQueue: [{ id: "queue-1", text: "Queued prompt" }] },
      dictionaryChat.zh.todoContinueBlockedQueued,
    ],
    [
      "pending attachments",
      {
        composerAttachments: [{
          id: "attachment-1",
          filename: "notes.txt",
          previewUrl: "",
          sizeBytes: 12,
          contentType: "text/plain",
        }],
      },
      dictionaryChat.zh.todoContinueBlockedAttachments,
    ],
    [
      "pending references",
      { composerReferences: [{ kind: "session", title: "Referenced session" }] },
      dictionaryChat.zh.todoContinueBlockedAttachments,
    ],
    ["a disabled composer", { composerDisabled: true }, dictionaryChat.zh.todoContinueBlockedUnavailable],
  ];

  it.each(blockedCases)("disables recovery for %s", async (_label, options, expectedReason) => {
    const mounted = await mountTodoConversation(options);
    const button = continueButton(mounted.container);

    expect(button).not.toBeNull();
    expect(button?.disabled).toBe(true);
    expect(button?.getAttribute("title")).toBe(expectedReason);
    expect(mounted.getStore().getSnapshot()).toBe("");
  });

  it.each([
    ["hidden composer", { composerHidden: true }],
    ["companion mode", { companionMode: true }],
    ["hidden composer surface", { showComposer: false }],
    ["runtime API host", { runtimeApi: RUNTIME_API }],
  ] as Array<[string, TodoViewOptions]>)("omits recovery for %s", async (_label, options) => {
    const mounted = await mountTodoConversation(options);
    expect(continueButton(mounted.container)).toBeNull();
  });
});
