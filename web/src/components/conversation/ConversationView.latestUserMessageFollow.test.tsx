// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import type { ConversationMessage } from "../../api/types";
import { queryKeys } from "../../api/queryKeys";
import { dictionary } from "../../i18n/dictionary";
import { ConversationView } from "./ConversationView";

const { followLatestUserIds } = vi.hoisted(() => ({ followLatestUserIds: [] as string[] }));

vi.mock("./useConversationTimelineFollow", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./useConversationTimelineFollow")>();
  function useConversationTimelineFollow(
    input: Parameters<typeof actual.useConversationTimelineFollow>[0],
  ) {
    followLatestUserIds.push(input.latestUserMessageId);
    return actual.useConversationTimelineFollow(input);
  }
  return {
    ...actual,
    useConversationTimelineFollow,
  };
});

let root: ReturnType<typeof createRoot> | undefined;

afterEach(async () => {
  if (root) await act(async () => root!.unmount());
  root = undefined;
  followLatestUserIds.length = 0;
  document.body.innerHTML = "";
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function userMessage(
  id: string,
  metadata?: Record<string, unknown>,
  content = "hello",
): ConversationMessage {
  return {
    id,
    role: "user",
    content,
    timestamp: new Date(1700000000000).toISOString(),
    ...(metadata ? { metadata } : {}),
  } as ConversationMessage;
}

it("keys timeline follow to the stable submission identity and keeps fallbacks and exclusions", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", {
    status: 200,
    headers: { "Content-Type": "application/json" },
  })));
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({
    width: 1280,
    height: 900,
    top: 0,
    left: 0,
    right: 1280,
    bottom: 900,
    x: 0,
    y: 0,
    toJSON: () => ({}),
  });
  vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(1280);
  vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(900);

  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity } },
  });
  client.setQueryData(queryKeys.configPublic(), { language: "zh" });
  client.setQueryData(["i18n", "dictionary-domains", "core,chat"], dictionary);
  const container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);

  const optimistic = userMessage("optimistic-user-1", {
    clientSubmissionId: "submission-42",
    optimisticUserMessage: true,
  });
  const committed = userMessage("session-1-message-9", { clientSubmissionId: "submission-42" });
  const steer = userMessage("session-1-message-10", { kind: "user_guidance" }, "steer");
  const inbox = userMessage("session-1-message-11", { kind: "agent_inbox_message" }, "inbox");
  const fallback = userMessage("session-1-message-12", undefined, "next");
  const renderView = (messages: ConversationMessage[]) => createElement(
    QueryClientProvider,
    { client },
    createElement(ConversationView, {
      sessionId: "s",
      title: "s",
      phase: "ready",
      messages,
      showHeader: false,
      showSessionOverview: false,
      autoScrollToLatest: false,
      composerValue: "",
      composerPlaceholder: "",
      composerDisabled: false,
      onComposerChange: () => undefined,
      onSubmit: () => undefined,
    }),
  );

  await act(async () => {
    root!.render(renderView([optimistic]));
  });
  expect(followLatestUserIds[followLatestUserIds.length - 1]).toBe("submission-42");

  await act(async () => {
    root!.render(renderView([committed, steer, inbox]));
  });
  expect(followLatestUserIds[followLatestUserIds.length - 1]).toBe("submission-42");

  await act(async () => {
    root!.render(renderView([committed, steer, inbox, fallback]));
  });
  expect(followLatestUserIds[followLatestUserIds.length - 1]).toBe("session-1-message-12");
});
