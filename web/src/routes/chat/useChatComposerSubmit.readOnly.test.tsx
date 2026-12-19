/** @vitest-environment happy-dom */
import { QueryClient } from "@tanstack/react-query";
import React, { act, useRef, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ConversationMessage, SessionDetail } from "../../api/types";
import type { ChatEditTarget } from "../chatComposerState";
import {
  useChatComposerSubmitActions,
  type ChatComposerTurnMutations,
} from "./useChatComposerSubmit";

vi.mock("./chatSubmitTelemetry", () => ({
  postSubmitTelemetry: vi.fn(),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function mutationStub<TVariables>(mutate: (variables: TVariables) => void) {
  return {
    mutate,
    mutateAsync: async (variables: TVariables) => {
      mutate(variables);
      return {};
    },
    isPending: false,
  } as ChatComposerTurnMutations[keyof ChatComposerTurnMutations];
}

function userMessage(): ConversationMessage {
  return {
    id: "user-1",
    role: "user",
    timestamp: "2026-09-13T01:00:00Z",
    turnId: "turn-1",
    status: "completed",
    content: "请修复登录失败的问题。",
    nodeId: "node-user-1",
  } as ConversationMessage;
}

function assistantMessage(): ConversationMessage {
  return {
    id: "assistant-1",
    role: "assistant",
    timestamp: "2026-09-13T01:01:00Z",
    turnId: "turn-1",
    status: "completed",
    content: "已修复。",
    nodeId: "node-assistant-1",
  } as ConversationMessage;
}

function sessionDetail(overrides: Partial<SessionDetail> = {}): SessionDetail {
  return {
    id: "session-1",
    activeTurnId: "turn-1",
    messages: [userMessage(), assistantMessage()],
    ...overrides,
  } as SessionDetail;
}

function Harness({
  detail,
  regenerate,
  switchHead,
}: {
  detail: SessionDetail;
  regenerate: (variables: unknown) => void;
  switchHead: (variables: unknown) => void;
}) {
  const queryClient = useRef(new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })).current;
  const [sessionDrafts, setSessionDrafts] = useState<Record<string, string>>({});
  const [sessionEditTargets, setSessionEditTargets] = useState<Record<string, ChatEditTarget>>({});
  const imageUploadInFlightRef = useRef<Record<string, boolean>>({});
  const actions = useChatComposerSubmitActions({
    queryClient,
    lang: "zh",
    describeError: (error, fallback) => (error instanceof Error ? error.message : fallback),
    submitTurnMutation: mutationStub(vi.fn()),
    editResubmitMutation: mutationStub(vi.fn()),
    regenerateMutation: mutationStub(regenerate),
    switchHeadMutation: mutationStub(switchHead),
    stopTurnMutation: mutationStub(vi.fn()),
    sessionGuidanceMutation: mutationStub(vi.fn()),
    setSessionDrafts,
    sessionFollowupQueues: {},
    setSessionComposerErrors: () => undefined,
    setSessionImageAttachments: () => undefined,
    setSessionReferenceAttachments: () => undefined,
    setSessionImageUploadPending: () => undefined,
    setSessionEditTargets,
    imageUploadInFlightRef,
    activeSessionId: "session-1",
    activeDraftEffective: "",
    activeImageAttachments: [],
    activeReferenceAttachments: [],
    mentalModelEnabledForNextTurn: true,
    runtimeStatusEnabledForNextTurn: false,
    turnModelSelection: null,
    resolvedEditTarget: null,
    activeEditTarget: null,
    composerDisabled: false,
    sessionBusy: false,
    sessionStopping: false,
    activePhase: "ready",
    activeAgentImageInputUnsupported: false,
    activeImageInputModelId: "model-1",
    latestUserMessageId: "user-1",
    activeTurnId: "turn-1",
    detail,
    setMentalModelEnabledForNextTurn: () => undefined,
    setRuntimeStatusEnabledForNextTurn: () => undefined,
  });

  return (
    <>
      <output data-testid="edit-target">{JSON.stringify(sessionEditTargets["session-1"] ?? null)}</output>
      <output data-testid="draft">{sessionDrafts["session-1"] ?? ""}</output>
      <button type="button" data-testid="edit" onClick={() => actions.handleEditUserMessage(userMessage())}>
        edit
      </button>
      <button
        type="button"
        data-testid="regenerate"
        onClick={() => actions.handleRegenerateAssistantMessage(assistantMessage())}
      >
        regenerate
      </button>
      <button type="button" data-testid="retry" onClick={() => actions.handleRetryFailedTurn()}>
        retry
      </button>
      <button
        type="button"
        data-testid="switch-version"
        onClick={() => actions.handleSwitchMessageVersion(assistantMessage(), "node-assistant-previous")}
      >
        switch
      </button>
    </>
  );
}

describe("useChatComposerSubmitActions read-only session guards", () => {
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
  });

  async function mount(props: {
    detail: SessionDetail;
    regenerate: (variables: unknown) => void;
    switchHead: (variables: unknown) => void;
  }) {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    await act(async () => {
      root?.render(<Harness {...props} />);
    });
  }

  async function click(testId: string) {
    await act(async () => {
      container?.querySelector<HTMLButtonElement>(`[data-testid="${testId}"]`)?.click();
    });
  }

  it("does not start edit, regenerate, retry, or version switch on a read-only session", async () => {
    const regenerate = vi.fn();
    const switchHead = vi.fn();
    await mount({
      detail: sessionDetail({
        readOnly: true,
        archiveState: { status: "archived", source: "agent_archive" },
      }),
      regenerate,
      switchHead,
    });

    await click("edit");
    await click("regenerate");
    await click("retry");
    await click("switch-version");

    expect(container?.querySelector('[data-testid="edit-target"]')?.textContent).toBe("null");
    expect(container?.querySelector('[data-testid="draft"]')?.textContent).toBe("");
    expect(regenerate).not.toHaveBeenCalled();
    expect(switchHead).not.toHaveBeenCalled();
  });

  it("keeps edit, regenerate, retry, and version switch available for a writable user-archived session", async () => {
    const regenerate = vi.fn();
    const switchHead = vi.fn();
    await mount({
      detail: sessionDetail({
        readOnly: false,
        archiveState: {
          status: "archived",
          source: "session_archive",
          previousConversationReadOnly: false,
        },
      }),
      regenerate,
      switchHead,
    });

    await click("edit");
    expect(container?.querySelector('[data-testid="edit-target"]')?.textContent).toContain('"messageId":"user-1"');
    expect(container?.querySelector('[data-testid="draft"]')?.textContent).toBe("请修复登录失败的问题。");

    await click("regenerate");
    await click("retry");
    await click("switch-version");

    expect(regenerate).toHaveBeenCalledTimes(2);
    expect(regenerate).toHaveBeenCalledWith(expect.objectContaining({
      sessionId: "session-1",
      messageId: "user-1",
    }));
    expect(switchHead).toHaveBeenCalledWith({
      sessionId: "session-1",
      nodeId: "node-assistant-previous",
    });
  });

  it("keeps the writable session actions working for a normal session", async () => {
    const regenerate = vi.fn();
    const switchHead = vi.fn();
    await mount({ detail: sessionDetail(), regenerate, switchHead });

    await click("edit");
    await click("regenerate");
    await click("retry");
    await click("switch-version");

    expect(container?.querySelector('[data-testid="edit-target"]')?.textContent).toContain('"messageId":"user-1"');
    expect(regenerate).toHaveBeenCalledTimes(2);
    expect(switchHead).toHaveBeenCalledTimes(1);
  });
});
