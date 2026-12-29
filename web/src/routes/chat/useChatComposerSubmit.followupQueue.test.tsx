/** @vitest-environment happy-dom */
import { QueryClient, QueryClientProvider, QueryObserver } from "@tanstack/react-query";
import React, { act, useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import { queryKeys } from "../../api/queryKeys";
import type {
  SessionDetail,
  SessionGuidanceMode,
  SessionQueuedTurn,
  SessionReferenceAttachment,
  SessionTurnAcceptedResponse,
} from "../../api/types";
import {
  listSessionQueuedTurns,
  removeSessionQueuedTurn,
  sendNowSessionQueuedTurn,
  stopSessionTurn,
  submitSessionGuidance,
  submitSessionMessage,
  updateSessionQueuedTurn,
} from "../../api/chat";
import {
  queuedTurnsWaitingBeyondMs,
  useChatComposerSubmitActions,
  useChatComposerTurnMutations,
  type ChatComposerTurnMutations,
} from "./useChatComposerSubmit";
import { createChatWorkspaceCache } from "../chatWorkspaceCache";
import type { ComposerQueueItem } from "../../components/conversation/composerFollowupQueueModel";
import { sessionReferenceId, type ComposerImageAttachment } from "./chatComposerSubmitModel";
import { sessionDetailStructuralSharing } from "./chatSessionQuerySeams";
import { clearSessionDetailPaintCacheForTests, resolveStickySessionDetailPaint } from "./chatSessionPaintCache";
import { readLiveComposerDraft, resetLiveComposerDraftsForTests } from "./composerLiveDraft";
import { fetchSessionDetailWindow } from "./chatSessionDetailHelpers";

vi.mock("./chatSubmitTelemetry", () => ({
  postSubmitTelemetry: vi.fn(),
}));
vi.mock("../../app/userActionTelemetry", () => ({
  startUserAction: () => ({ succeeded: vi.fn(), failed: vi.fn(), blocked: vi.fn() }),
}));

vi.mock("../../api/chat", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/chat")>();
  return {
    ...actual,
    prepareSessionSubmit: vi.fn(),
    listSessionQueuedTurns: vi.fn(async () => []),
    removeSessionQueuedTurn: vi.fn(async () => []),
    updateSessionQueuedTurn: vi.fn(async () => []),
    sendNowSessionQueuedTurn: vi.fn(async () => ({ queuedTurns: [], stopRequested: true })),
    uploadSessionImageAttachment: vi.fn(async () => ({ artifactId: "artifact-1" })),
    stopSessionTurn: vi.fn(),
    submitSessionGuidance: vi.fn(async () => ({ id: "session-1" }) as SessionDetail),
    submitSessionMessage: vi.fn(async () => {
      throw new Error("submitSessionMessage not stubbed for this test");
    }),
  };
});
vi.mock("./chatSessionDetailHelpers", async (importOriginal) => ({
  ...await importOriginal<typeof import("./chatSessionDetailHelpers")>(),
  fetchSessionDetailWindow: vi.fn(async () => {
    throw new Error("readback unavailable");
  }),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

type HarnessProps = {
  sessionId?: string;
  companionAgentId?: string;
  busy: boolean;
  stopping?: boolean;
  draft: string;
  draftState?: [Record<string, string>, Dispatch<SetStateAction<Record<string, string>>>];
  imageState?: [Record<string, ComposerImageAttachment[]>, Dispatch<SetStateAction<Record<string, ComposerImageAttachment[]>>>];
  referenceState?: [Record<string, SessionReferenceAttachment[]>, Dispatch<SetStateAction<Record<string, SessionReferenceAttachment[]>>>];
  queues: Record<string, ComposerQueueItem[]>;
  imageAttachments?: ComposerImageAttachment[];
  referenceAttachments?: SessionReferenceAttachment[];
  mutations: ChatComposerTurnMutations;
  onErrors?: (errors: Record<string, string>) => void;
  /** Tests observing optimistic cache writes pass their own client. */
  queryClient?: QueryClient;
  /** Overrides the cached detail rows seen by the actions hook (timeout hints). */
  detailQueuedTurns?: SessionQueuedTurn[];
};

function mutationStub<TVariables>(
  mutate: (variables: TVariables) => void,
  mutateAsync?: (variables: TVariables) => Promise<unknown>,
) {
  return {
    mutate,
    mutateAsync: mutateAsync ?? (async (variables: TVariables) => {
      mutate(variables);
      return {};
    }),
    isPending: false,
  } as ChatComposerTurnMutations[keyof ChatComposerTurnMutations];
}

function Harness({
  sessionId = "session-1",
  companionAgentId,
  busy,
  stopping,
  draft,
  draftState,
  imageState,
  referenceState,
  queues,
  imageAttachments = [],
  referenceAttachments = [],
  mutations,
  onErrors,
  queryClient: providedQueryClient,
  detailQueuedTurns,
}: HarnessProps) {
  const fallbackQueryClient = useRef(new QueryClient({
    defaultOptions: { queries: { retry: false } },
  })).current;
  const queryClient = providedQueryClient ?? fallbackQueryClient;
  const [cachedQueueIds, setCachedQueueIds] = useState<string[]>(() =>
    (queryClient.getQueryData<SessionDetail>(queryKeys.session(sessionId))?.queuedTurns ?? []).map((row) => row.id),
  );
  useEffect(() => {
    const readCachedQueueIds = () => setCachedQueueIds(
      (queryClient.getQueryData<SessionDetail>(queryKeys.session(sessionId))?.queuedTurns ?? []).map((row) => row.id),
    );
    readCachedQueueIds();
    return queryClient.getQueryCache().subscribe(readCachedQueueIds);
  }, [queryClient, sessionId]);
  const localDraftState = useState<Record<string, string>>({
    [sessionId]: draft,
  });
  const [sessionDrafts, setSessionDrafts] = draftState ?? localDraftState;
  const [sessionFollowupQueues] = useState(queues);
  const localImageState = useState<Record<string, ComposerImageAttachment[]>>({
    [sessionId]: imageAttachments,
  });
  const [sessionImageAttachments, setSessionImageAttachments] = imageState ?? localImageState;
  const localReferenceState = useState<Record<string, SessionReferenceAttachment[]>>({
    [sessionId]: referenceAttachments,
  });
  const [sessionReferenceAttachments, setSessionReferenceAttachments] = referenceState ?? localReferenceState;
  const imageUploadInFlightRef = useRef<Record<string, boolean>>({});
  const composerErrorsRef = useRef<Record<string, string>>({});
  const actions = useChatComposerSubmitActions({
    queryClient,
    lang: "zh",
    describeError: (error, fallback) => (error instanceof Error ? error.message : fallback),
    submitTurnMutation: mutations.submitTurnMutation,
    editResubmitMutation: mutations.editResubmitMutation,
    regenerateMutation: mutations.regenerateMutation,
    stopTurnMutation: mutations.stopTurnMutation,
    sessionGuidanceMutation: mutations.sessionGuidanceMutation,
    setSessionDrafts,
    sessionFollowupQueues,
    setSessionComposerErrors: (value) => {
      composerErrorsRef.current = typeof value === "function" ? value(composerErrorsRef.current) : value;
      onErrors?.(composerErrorsRef.current);
    },
    setSessionImageAttachments,
    setSessionReferenceAttachments,
    setSessionImageUploadPending: () => undefined,
    setSessionEditTargets: () => undefined,
    imageUploadInFlightRef,
    activeSessionId: sessionId,
    activeDraftEffective: draft,
    activeImageAttachments: sessionImageAttachments[sessionId] ?? [],
    activeReferenceAttachments: sessionReferenceAttachments[sessionId] ?? [],
    mentalModelEnabledForNextTurn: false,
    runtimeStatusEnabledForNextTurn: false,
    resolvedEditTarget: null,
    activeEditTarget: null,
    composerDisabled: false,
    sessionBusy: busy,
    sessionStopping: stopping ?? false,
    activePhase: busy ? "running" : "ready",
    activeAgentImageInputUnsupported: false,
    activeImageInputModelId: "model-1",
    latestUserMessageId: "user-1",
    activeTurnId: `turn-${sessionId}`,
    detail: {
      id: sessionId,
      activeTurnId: `turn-${sessionId}`,
      queuedTurns: detailQueuedTurns ?? queues[sessionId] ?? [],
    } as SessionDetail,
    setMentalModelEnabledForNextTurn: () => undefined,
    setRuntimeStatusEnabledForNextTurn: () => undefined,
    companionAgentId,
  });

  return (
    <div>
      <output data-testid="draft">{sessionDrafts[sessionId] ?? ""}</output>
      <button type="button" data-testid="type-newer-draft" onClick={() => actions.handleComposerChange("Newer draft")}>edit draft</button>
      <output data-testid="cached-queue">{JSON.stringify(cachedQueueIds)}</output>
      <button type="button" data-testid="submit" onClick={() => actions.handleSubmitTurn()}>submit</button>
      <button type="button" data-testid="stop" onClick={() => actions.handleStopTurn()}>stop</button>
      <button
        type="button"
        data-testid="add-image"
        onClick={() => actions.handleAddComposerAttachments([new File(["image"], "image.png", { type: "image/png" })])}
      >
        add-image
      </button>
      <output data-testid="images">{JSON.stringify((sessionImageAttachments[sessionId] ?? []).map((item) => item.filename))}</output>
      <output data-testid="references">{sessionReferenceAttachments[sessionId]?.length ?? 0}</output>
      <output data-testid="quotes">{(sessionReferenceAttachments[sessionId] ?? []).map(ref => ref.kind === "message" ? ref.quote : "").join(",")}</output>
      <button type="button" data-testid="remove-image" onClick={() => {
        const first = sessionImageAttachments[sessionId]?.[0];
        if (first) actions.handleRemoveComposerAttachment(first.id);
      }}>remove image</button>
      <button
        type="button"
        data-testid="add-reference"
        onClick={() => actions.handleAddComposerReference({ kind: "session", sessionId: "session-ref-1" })}
      >
        add-reference
      </button>
      <button
        type="button"
        data-testid="update-queue"
        onClick={() => actions.handleFollowupQueueUpdate("q-1", "改后的排队文本")}
      >
        update
      </button>
      <button
        type="button"
        data-testid="remove-queue"
        onClick={() => actions.handleFollowupQueueRemove("q-1")}
      >
        remove
      </button>
      <button
        type="button"
        data-testid="remove-q2"
        onClick={() => actions.handleFollowupQueueRemove("q-2")}
      >
        remove q2
      </button>
      <button
        type="button"
        data-testid="move-queue"
        onClick={() => actions.handleFollowupQueueMove(0, 1)}
      >
        move
      </button>
      <button
        type="button"
        data-testid="steer-queue"
        onClick={() => actions.handleFollowupQueueSteer("q-1")}
      >
        steer
      </button>
      <button
        type="button"
        data-testid="pause-queue"
        onClick={() => actions.handleFollowupQueueTogglePause("q-1", true)}
      >
        pause
      </button>
      <button
        type="button"
        data-testid="resume-queue"
        onClick={() => actions.handleFollowupQueueTogglePause("q-1", false)}
      >
        resume
      </button>
      <button
        type="button"
        data-testid="send-now-queue"
        onClick={() => actions.handleFollowupQueueSendNow("q-2")}
      >
        send-now
      </button>
      <button type="button" data-testid="resume-q2" onClick={() => actions.handleFollowupQueueTogglePause("q-2", false)}>
        resume q2
      </button>
      <button type="button" data-testid="clear-q1-text" onClick={() => actions.handleFollowupQueueUpdate("q-1", "")}>
        clear text
      </button>
    </div>
  );
}

type MutationsHarnessProps = {
  queryClient: QueryClient;
  draft?: string;
  steerQueue?: boolean;
  submitWithAttachments?: boolean;
  references?: SessionReferenceAttachment[];
  guidanceVars: {
    sessionId: string;
    content: string;
    mode: SessionGuidanceMode;
    steeredQueuedTurnId?: string;
    clientSubmissionId?: string;
  };
};

/** Runs the actual stop and guidance mutation cache handlers. */
function MutationsHarness({ queryClient, guidanceVars, draft = "", steerQueue = false, submitWithAttachments = false, references = [] }: MutationsHarnessProps) {
  const sessionId = guidanceVars.sessionId;
  const draftState = useState({ [guidanceVars.sessionId]: draft });
  const [drafts, setDrafts] = draftState;
  const imageState = useState<Record<string, ComposerImageAttachment[]>>({});
  const referenceState = useState<Record<string, SessionReferenceAttachment[]>>({ [sessionId]: references });
  const [errors, setErrors] = useState<Record<string, string>>({});
  const mutations = useChatComposerTurnMutations({
    queryClient,
    chatWorkspaceCache: createChatWorkspaceCache(queryClient),
    t: (key) => key,
    describeError: (error, fallback) => (error instanceof Error ? error.message : fallback),
    syncSessionDetail: (detail) => {
      queryClient.setQueryData<SessionDetail>(queryKeys.session(detail.id), (previous) => ({
        ...(previous ?? {}),
        ...detail,
      }) as SessionDetail);
    },
    setActiveTurnLayersBySession: () => undefined,
    setSessionDrafts: setDrafts,
    setSessionComposerErrors: setErrors,
    setSessionImageAttachments: imageState[1],
    setSessionReferenceAttachments: referenceState[1],
    setSessionEditTargets: () => undefined,
  });
  return (
    <>
      <output data-testid="mutation-draft">{drafts[guidanceVars.sessionId]}</output>
      <output data-testid="mutation-error">{errors[guidanceVars.sessionId]}</output>
      {(steerQueue || submitWithAttachments) && <Harness
        sessionId={guidanceVars.sessionId}
        busy
        draft={draft}
        draftState={draftState}
        imageState={imageState}
        referenceState={referenceState}
        queues={{ [guidanceVars.sessionId]: [{ id: "q-1", text: guidanceVars.content }] }}
        mutations={mutations}
        queryClient={queryClient}
        onErrors={queueErrors => setErrors(current => ({ ...current, ...queueErrors }))}
      />}
      <button type="button" data-testid="edit-quote" onClick={() => referenceState[1](current => ({ ...current,
        [sessionId]: current[sessionId].map(ref => ref.kind === "message" ? { ...ref, quote: "New quote" } : ref),
      }))}>edit quote</button>
      <button type="button" data-testid="guide" onClick={() => mutations.sessionGuidanceMutation.mutate(guidanceVars)}>
        guide
      </button>
      <button type="button" data-testid="session-stop" onClick={() => mutations.stopTurnMutation.mutate({
        sessionId: guidanceVars.sessionId, turnId: "turn-1",
      })}>
        stop
      </button>
    </>
  );
}

function readCachedQueueIds(queryClient: QueryClient, sessionId: string): string[] {
  return (queryClient.getQueryData<SessionDetail>(queryKeys.session(sessionId))?.queuedTurns ?? []).map(
    (row) => row.id,
  );
}

/** Real turn mutations plus a queued submit trigger, for onSuccess cache assertions. */
function QueuedSubmitHarness({ queryClient, sessionId = "session-1" }: { queryClient: QueryClient; sessionId?: string }) {
  const mutations = useChatComposerTurnMutations({
    queryClient,
    chatWorkspaceCache: createChatWorkspaceCache(queryClient),
    t: (key) => key,
    describeError: (error, fallback) => (error instanceof Error ? error.message : fallback),
    syncSessionDetail: () => undefined,
    setActiveTurnLayersBySession: () => undefined,
    setSessionDrafts: () => undefined,
    setSessionComposerErrors: () => undefined,
    setSessionImageAttachments: () => undefined,
    setSessionReferenceAttachments: () => undefined,
    setSessionEditTargets: () => undefined,
  });
  const [queueIds, setQueueIds] = useState<string[]>(() => readCachedQueueIds(queryClient, sessionId));
  useEffect(() => {
    const read = () => setQueueIds(readCachedQueueIds(queryClient, sessionId));
    read();
    return queryClient.getQueryCache().subscribe(read);
  }, [queryClient, sessionId]);
  const [statusLabel, setStatusLabel] = useState(
    () => queryClient.getQueryData<SessionDetail>(queryKeys.session(sessionId))?.status ?? "",
  );
  useEffect(() => {
    const read = () =>
      setStatusLabel(queryClient.getQueryData<SessionDetail>(queryKeys.session(sessionId))?.status ?? "");
    return queryClient.getQueryCache().subscribe(read);
  }, [queryClient, sessionId]);
  return (
    <div>
      <output data-testid="queued-submit-queue">{JSON.stringify(queueIds)}</output>
      <output data-testid="queued-submit-status">{statusLabel}</output>
      <button
        type="button"
        data-testid="submit-queued"
        onClick={() =>
          mutations.submitTurnMutation.mutate({
            sessionId,
            clientSubmissionId: "sub-queued-1",
            content: "排队消息内容",
            mentalModelEnabled: false,
            runtimeStatusEnabled: false,
            requestStartedAtMs: 0,
            queuedBehindActiveTurn: true,
          })
        }
      >
        submit-queued
      </button>
    </div>
  );
}

describe("useChatComposerSubmitActions follow-up queue", () => {
  let root: Root | null = null;
  let container: HTMLDivElement | null = null;
  afterEach(async () => {
    resetLiveComposerDraftsForTests();
    if (root) {
      await act(async () => {
        root?.unmount();
      });
    }
    container?.remove();
    root = null;
    container = null;
    vi.clearAllMocks();
    clearSessionDetailPaintCacheForTests();
  });

  function createMutations() {
    const submitTurn = vi.fn();
    const stopTurn = vi.fn();
    const guidance = vi.fn();
    return {
      submitTurn,
      stopTurn,
      guidance,
      mutations: {
        submitTurnMutation: mutationStub(submitTurn),
        editResubmitMutation: mutationStub(vi.fn()),
        regenerateMutation: mutationStub(vi.fn()),
        stopTurnMutation: mutationStub(stopTurn),
        sessionGuidanceMutation: mutationStub(guidance, async (variables) => {
          guidance(variables);
          return { guidanceDelivery: "guide" };
        }),
      } as ChatComposerTurnMutations,
    };
  }

  async function mountNode(node: React.ReactNode) {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    await act(async () => {
      root?.render(node);
    });
  }

  async function mount(props: HarnessProps) {
    await mountNode(<Harness {...props} />);
  }

  function readCachedQueue(): string[] {
    return JSON.parse(
      container?.querySelector<HTMLOutputElement>('[data-testid="cached-queue"]')?.textContent ?? "[]",
    ) as string[];
  }

  it("rolls back a rejected stop without dropping newer transcript data in the production cache", async () => {
    const sessionId = "session-1";
    const key = queryKeys.session(sessionId);
    const queryClient = new QueryClient();
    queryClient.setQueryDefaults(key, { structuralSharing: sessionDetailStructuralSharing });
    const running = { id: sessionId, status: "running", currentPhase: "thinking", activeTurnId: "turn-1", ledgerSeq: 10, messages: [] } as unknown as SessionDetail;
    queryClient.setQueryData(key, running);
    let rejectStop!: (error: Error) => void;
    vi.mocked(stopSessionTurn).mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectStop = reject; }));
    await mountNode(
      <QueryClientProvider client={queryClient}>
        <MutationsHarness queryClient={queryClient} guidanceVars={{ sessionId, content: "", mode: "safe" }} />
      </QueryClientProvider>,
    );
    await act(async () => container?.querySelector<HTMLButtonElement>('[data-testid="session-stop"]')?.click());
    const freshMessage = { id: "user-1", role: "user", content: "in flight", timestamp: "2026-12-03T01:02:03Z" } as const;
    const fresh = { ...running, currentPhase: "responding", ledgerSeq: 11, messages: [freshMessage] };
    queryClient.setQueryData(key, fresh);
    expect(queryClient.getQueryData(key)).toMatchObject({ currentPhase: "stopping", stopRequested: true });
    await act(async () => rejectStop(new Error("stop rejected")));
    await vi.waitFor(() => expect(queryClient.getMutationCache().getAll()[0]?.state.status).toBe("error"));
    queryClient.setQueryData(key, running);
    expect(queryClient.getQueryData(key)).toMatchObject({ currentPhase: "responding", stopRequested: false, ledgerSeq: 11, messages: [freshMessage] });
  });

  it("keeps a native stop when an earlier running snapshot and the transport failure arrive afterward", async () => {
    const sessionId = "session-1";
    const key = queryKeys.session(sessionId);
    const queryClient = new QueryClient();
    queryClient.setQueryDefaults(key, { structuralSharing: sessionDetailStructuralSharing });
    const running = { id: sessionId, status: "running", currentPhase: "thinking", activeTurnId: "turn-1", ledgerSeq: 10, messages: [] } as unknown as SessionDetail;
    queryClient.setQueryData(key, running);
    let rejectStop!: (error: Error) => void;
    vi.mocked(stopSessionTurn).mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectStop = reject; }));
    await mountNode(
      <QueryClientProvider client={queryClient}>
        <MutationsHarness queryClient={queryClient} guidanceVars={{ sessionId, content: "", mode: "safe" }} />
      </QueryClientProvider>,
    );
    await act(async () => container?.querySelector<HTMLButtonElement>('[data-testid="session-stop"]')?.click());
    const stoppedAt = queryClient.getQueryData<SessionDetail>(key)?.stopRequestedAt;
    expect(stoppedAt).toBeTruthy();
    // Native authority replaces the local intent even with the same timestamp.
    queryClient.setQueryData(key, { ...running, currentPhase: "stopping", stopRequested: true, stopRequestedAt: stoppedAt });
    queryClient.setQueryData(key, { ...running, stopRequested: false, stopRequestedAt: "" });
    await act(async () => rejectStop(new Error("lost response")));
    await vi.waitFor(() => expect(queryClient.getMutationCache().getAll()[0]?.state.status).toBe("error"));
    expect(queryClient.getQueryData(key)).toMatchObject({ currentPhase: "stopping", stopRequested: true, stopRequestedAt: stoppedAt });
  });

  it.each([false, true])("keeps the draft and original queue when guidance is dropped (queued action: %s)", async (steerQueue) => {
    const sessionId = "session-1";
    const key = queryKeys.session(sessionId);
    const queryClient = new QueryClient();
    queryClient.setQueryDefaults(key, { structuralSharing: sessionDetailStructuralSharing });
    const queuedTurns = [{ id: "q-1", position: 1, status: "queued" as const, content: "Queued guidance" }];
    const running = { id: sessionId, activeTurnId: "turn-1", status: "running", currentPhase: "thinking", ledgerSeq: 10, queuedTurns, messages: [] } as unknown as SessionDetail;
    queryClient.setQueryData(key, running);
    vi.mocked(submitSessionGuidance).mockResolvedValueOnce({ ...running, guidanceDelivery: "dropped" });
    if (steerQueue) vi.mocked(listSessionQueuedTurns).mockResolvedValueOnce(queuedTurns);
    const draft = steerQueue ? "Independent draft" : "Queued guidance";
    await mountNode(
      <QueryClientProvider client={queryClient}>
        <MutationsHarness queryClient={queryClient} guidanceVars={{ sessionId, content: "Queued guidance", mode: "safe" }} draft={draft} steerQueue={steerQueue} />
      </QueryClientProvider>,
    );
    const testId = steerQueue ? "steer-queue" : "guide";
    await act(async () => {
      container?.querySelector<HTMLButtonElement>(`[data-testid="${testId}"]`)?.click();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(submitSessionGuidance).toHaveBeenCalledTimes(1);
    expect(removeSessionQueuedTurn).not.toHaveBeenCalled();
    expect(readCachedQueueIds(queryClient, sessionId)).toEqual(["q-1"]);
    expect(queryClient.getQueryData<SessionDetail>(key)?.messages).toEqual([]);
    expect(container?.querySelector('[data-testid="mutation-draft"]')?.textContent).toBe(draft);
    expect(container?.querySelector('[data-testid="mutation-error"]')?.textContent).toBe("guidanceFailed");
  });

  it.each([false, true])("keeps uploaded images and references when send is dropped (newer draft: %s)", async (newerDraft) => {
    const sessionId = "session-upload-guidance";
    const key = queryKeys.session(sessionId);
    const queryClient = new QueryClient();
    queryClient.setQueryDefaults(key, { structuralSharing: sessionDetailStructuralSharing });
    const running = { id: sessionId, activeTurnId: "turn-1", status: "running", currentPhase: "thinking", messages: [] } as unknown as SessionDetail;
    queryClient.setQueryData(key, running);
    let resolveGuidance!: (detail: SessionDetail) => void;
    vi.mocked(submitSessionGuidance).mockImplementationOnce(() => new Promise(resolve => { resolveGuidance = resolve; }));
    await mountNode(
      <QueryClientProvider client={queryClient}>
        <MutationsHarness queryClient={queryClient} guidanceVars={{ sessionId, content: "Guide with files", mode: "safe" }} draft="Guide with files" submitWithAttachments />
      </QueryClientProvider>,
    );
    const click = (id: string) => container?.querySelector<HTMLButtonElement>(`[data-testid="${id}"]`)?.click();
    await act(async () => { click("add-image"); click("add-reference"); });
    await act(async () => click("submit"));
    expect(submitSessionGuidance).toHaveBeenCalledWith(sessionId, expect.objectContaining({
      content: "Guide with files", attachmentIds: ["artifact-1"], references: [{ kind: "session", sessionId: "session-ref-1" }],
    }));
    expect(resolveStickySessionDetailPaint({ activeSessionId: sessionId, detail: queryClient.getQueryData(key) })?.messages)
      .toMatchObject([{ role: "user", metadata: { kind: "user_guidance", turnId: running.activeTurnId, optimistic: true } }]);
    expect(container?.querySelector('[data-testid="draft"]')?.textContent).toBe("");
    if (newerDraft) await act(async () => click("type-newer-draft"));
    await act(async () => {
      resolveGuidance({ ...running, guidanceDelivery: "dropped" });
      await new Promise(resolve => setTimeout(resolve, 0));
    });
    expect(readLiveComposerDraft(sessionId)).toBe(newerDraft ? "Newer draft" : "Guide with files");
    expect(container?.querySelector('[data-testid="images"]')?.textContent).toBe('["image.png"]');
    expect(container?.querySelector('[data-testid="references"]')?.textContent).toBe("1");
    expect(resolveStickySessionDetailPaint({ activeSessionId: sessionId, detail: queryClient.getQueryData(key) })?.messages).toEqual([]);
  });

  it.each([
    "guide", "interrupt", "queue", "steer-queued", "next-turn", "cached",
    "optimistic", "same-text", "wrong-session", "unprefixed-queue", "dropped", "unavailable",
  ])("checks the exact guidance receipt after a lost response (%s)", async (scenario) => {
    const sessionId = "lost-" + scenario;
    const key = queryKeys.session(sessionId);
    const client = new QueryClient();
    client.setQueryDefaults(key, { structuralSharing: sessionDetailStructuralSharing });
    const content = "Follow-up";
    const steerQueue = scenario === "steer-queued";
    const row = { id: "q-1", position: 1, status: "queued", content };
    const running = {
      id: sessionId, activeTurnId: "turn-1", status: "running", currentPhase: "thinking",
      ledgerSeq: 10, messages: [], queuedTurns: steerQueue ? [row] : [],
    } as unknown as SessionDetail;
    client.setQueryData(key, running);
    const nextRow = { ...row, id: "q-2", content: "New queued input" };
    if (steerQueue) vi.mocked(listSessionQueuedTurns).mockResolvedValueOnce([nextRow]);

    const click = async (id: string) => act(async () => {
      container?.querySelector<HTMLButtonElement>(`[data-testid="${id}"]`)?.click();
      await new Promise(resolve => setTimeout(resolve, 0));
    });
    let rejectPost!: (error: Error) => void;
    vi.mocked(submitSessionGuidance).mockImplementationOnce(() => new Promise((_, reject) => { rejectPost = reject; }));
    await mountNode(
      <QueryClientProvider client={client}>
        <MutationsHarness queryClient={client} draft={content}
          guidanceVars={{ sessionId, content, mode: scenario === "interrupt" ? "interrupt" : "safe", clientSubmissionId: "manual" }}
          steerQueue={steerQueue} submitWithAttachments={!steerQueue && scenario !== "interrupt"} />
      </QueryClientProvider>,
    );
    await click(steerQueue ? "steer-queue" : scenario === "interrupt" ? "guide" : "submit");
    const submissionId = vi.mocked(submitSessionGuidance).mock.calls[0][1].clientSubmissionId;
    expect(submissionId).toBeTruthy();
    const identity = "steer:" + submissionId;
    const queued = scenario === "queue" || scenario === "unprefixed-queue";
    const snapshot = {
      ...running, id: scenario === "wrong-session" ? "other" : sessionId, ledgerSeq: 11,
      guidanceDelivery: scenario === "dropped" ? "dropped" : undefined,
      queuedTurns: queued ? [{ ...row, clientSubmissionId: scenario === "queue" ? identity : submissionId }] : [],
      messages: queued ? [] : [{
        id: "canonical", role: "user", content, timestamp: "2026-12-27T00:00:01Z",
        metadata: {
          kind: scenario === "interrupt" ? "user_interrupt_guidance" : "user_guidance",
          source: "steer", turnId: "turn-1", optimistic: scenario === "optimistic",
          clientSubmissionId: scenario === "same-text" ? "steer:other" : identity,
        },
      }],
    } as SessionDetail;
    const nextTask = { metadata: { turnId: "turn-2" } };
    if (scenario === "cached") {
      client.setQueryData(key, snapshot);
    } else if (scenario === "next-turn") {
      await click("type-newer-draft");
      vi.mocked(fetchSessionDetailWindow).mockImplementationOnce(async () => {
        client.setQueryData(key, {
          ...running, ledgerSeq: 12, activeTurnId: "turn-2", currentPhase: "responding",
          activeTask: nextTask, queuedTurns: [nextRow], messages: [{ id: "next", role: "user", content: "Next" }],
        });
        return snapshot;
      });
    } else if (scenario !== "unavailable") {
      vi.mocked(fetchSessionDetailWindow).mockResolvedValueOnce(snapshot);
    }
    await act(async () => {
      rejectPost(new Error("network lost"));
      await new Promise(resolve => setTimeout(resolve, 0));
    });
    const accepted = ["guide", "interrupt", "queue", "steer-queued", "next-turn", "cached"].includes(scenario);
    const mutation = client.getMutationCache().getAll()[0];
    await vi.waitFor(() => expect(mutation.state.status).toBe(accepted ? "success" : "error"));
    expect(submitSessionGuidance).toHaveBeenCalledTimes(1);
    expect(fetchSessionDetailWindow).toHaveBeenCalledTimes(scenario === "cached" ? 0 : 1);
    const detail = client.getQueryData<SessionDetail>(key)!;
    expect(detail.id).toBe(sessionId);
    expect(detail.messages.some(m => m.metadata?.optimistic)).toBe(false);
    expect(container?.querySelector('[data-testid="mutation-error"]')?.textContent).toBe(accepted ? "" : "network lost");
    if (!accepted) {
      expect(readLiveComposerDraft(sessionId)).toBe(content);
      expect(detail.messages).toEqual([]);
      return;
    }
    const delivery = scenario === "interrupt" || queued ? scenario : "guide";
    expect(mutation.state.data).toMatchObject({ guidanceDelivery: delivery });
    if (scenario === "next-turn") {
      expect(readLiveComposerDraft(sessionId)).toBe("Newer draft");
      expect(detail).toMatchObject({ activeTurnId: "turn-2", activeTask: nextTask, queuedTurns: [nextRow] });
      // The stale snapshot proves acceptance only. Refresh the authoritative timeline in order.
      expect(detail.messages.map(m => m.id)).toEqual(["next"]);
      expect(client.getQueryState(key)?.isInvalidated).toBe(true);
    } else {
      if (steerQueue) expect(detail.queuedTurns).toEqual([nextRow]);
      else expect(container?.querySelector('[data-testid="mutation-draft"]')?.textContent).toBe("");
      if (queued) expect(detail.queuedTurns).toEqual(snapshot.queuedTurns);
      else expect(detail.messages.map(m => m.id)).toEqual(["canonical"]);
    }
  });

  it("consumes the first accepted guidance's attachments after a second mutation takes its observer, keeping the edited quote", async () => {
    const sessionId = "session-guidance-observer";
    const key = queryKeys.session(sessionId);
    const queryClient = new QueryClient();
    queryClient.setQueryDefaults(key, { structuralSharing: sessionDetailStructuralSharing });
    const running = { id: sessionId, activeTurnId: "turn-1", status: "running", currentPhase: "thinking", messages: [] } as unknown as SessionDetail;
    queryClient.setQueryData(key, running);
    const reference = { kind: "message", referenceId: "message:source:message-1", sourceSessionId: "source", sourceMessageId: "message-1", quote: "Old quote" } as const;
    const untouchedReference = { kind: "session", sessionId: "other-source" } as const;
    expect(sessionReferenceId(reference)).toBeTruthy();
    let finishFirst!: (value: SessionDetail) => void;
    let finishSecond!: (value: SessionDetail) => void;
    vi.mocked(submitSessionGuidance)
      .mockImplementationOnce(() => new Promise(resolve => { finishFirst = resolve; }))
      .mockImplementationOnce(() => new Promise(resolve => { finishSecond = resolve; }));
    await mountNode(<QueryClientProvider client={queryClient}>
      <MutationsHarness queryClient={queryClient} guidanceVars={{ sessionId, content: "Second request", mode: "safe" }}
        draft="First request" submitWithAttachments references={[reference, untouchedReference]} />
    </QueryClientProvider>);
    const click = (id: string) => container?.querySelector<HTMLButtonElement>(`[data-testid="${id}"]`)?.click();
    await act(async () => click("add-image"));
    await act(async () => click("submit"));
    expect(submitSessionGuidance).toHaveBeenCalledWith(sessionId, expect.objectContaining({
      content: "First request", references: [reference, untouchedReference], attachmentIds: ["artifact-1"],
    }));
    await act(async () => { click("edit-quote"); click("guide"); });
    expect(submitSessionGuidance).toHaveBeenCalledTimes(2);
    await act(async () => { finishFirst({ ...running, guidanceDelivery: "guide" }); });
    await vi.waitFor(() => {
      expect(container?.querySelector('[data-testid="images"]')?.textContent).toBe("[]");
      expect(container?.querySelector('[data-testid="references"]')?.textContent).toBe("1");
      expect(container?.querySelector('[data-testid="quotes"]')?.textContent).toBe("New quote");
    });
    await act(async () => { finishSecond({ ...running, guidanceDelivery: "dropped" }); });
  });

  it.each(["dropped", "transport", "accepted", "direct guidance dropped", "direct guidance after settlement"] as const)("keeps the same-sequence authoritative queue after %s", async (failure) => {
    const sessionId = "session-1";
    const key = queryKeys.session(sessionId);
    const queryClient = new QueryClient();
    queryClient.setQueryDefaults(key, { structuralSharing: sessionDetailStructuralSharing });
    const oldRow = { id: "q-1", position: 1, status: "queued" as const, content: "First" };
    const currentRow = { id: "q-2", position: 1, status: "queued" as const, content: "Next" };
    const running = { id: sessionId, activeTurnId: "turn-1", status: "running", currentPhase: "thinking", ledgerSeq: 10,
      queuedTurns: [oldRow], messages: [] } as unknown as SessionDetail;
    queryClient.setQueryData(key, running);
    const settled = failure === "direct guidance after settlement";
    const steerQueue = !settled && failure !== "direct guidance dropped";
    if (steerQueue) vi.mocked(listSessionQueuedTurns).mockResolvedValueOnce([currentRow]);
    let finishGuidance!: (detail: SessionDetail) => void;
    let rejectGuidance!: (error: Error) => void;
    vi.mocked(submitSessionGuidance).mockImplementationOnce(() => new Promise((resolve, reject) => {
      finishGuidance = resolve; rejectGuidance = reject;
    }));
    await mountNode(<QueryClientProvider client={queryClient}>
      <MutationsHarness queryClient={queryClient} guidanceVars={{ sessionId, content: "First", mode: "safe" }} steerQueue={steerQueue} />
    </QueryClientProvider>);
    await act(async () => container?.querySelector<HTMLButtonElement>(`[data-testid="${steerQueue ? "steer-queue" : "guide"}"]`)?.click());
    const nextTurn = settled
      ? { activeTurnId: "", currentPhase: "failed", status: "failed", lastTurnTerminalTurnId: "turn-2", terminalReason: "failed_provider" }
      : { activeTurnId: "turn-2", currentPhase: "stopping", stopRequested: true, stopRequestedAt: "2026-12-03T10:00:00Z" };
    await act(async () => queryClient.setQueryData(key, { ...running, ...nextTurn, queuedTurns: [currentRow] }));
    await act(async () => {
      if (failure === "dropped" || failure === "direct guidance dropped") finishGuidance({ ...running, guidanceDelivery: "dropped" });
      if (settled) finishGuidance({ ...running, activeTurnId: "", currentPhase: "completed", status: "completed",
        lastTurnTerminalTurnId: "turn-1", terminalReason: "completed", guidanceDelivery: "dropped" });
      if (failure === "transport") rejectGuidance(new Error("guidance response failed"));
      if (failure === "accepted") finishGuidance({ ...running, guidanceDelivery: "guide" });
      await new Promise(resolve => setTimeout(resolve, 0));
    });
    expect(readCachedQueueIds(queryClient, sessionId)).toEqual(["q-2"]);
    expect(queryClient.getQueryData(key)).toMatchObject(nextTurn);
    expect(removeSessionQueuedTurn).not.toHaveBeenCalled();
  });

  it("does not apply an older queue GET after a same-content native snapshot", async () => {
    const sessionId = "session-1";
    const key = queryKeys.session(sessionId);
    const queryClient = new QueryClient();
    queryClient.setQueryDefaults(key, { structuralSharing: sessionDetailStructuralSharing });
    const oldRow = { id: "q-1", position: 1, status: "queued" as const, content: "First" };
    const running = { id: sessionId, activeTurnId: "turn-1", status: "running", currentPhase: "thinking", ledgerSeq: 10,
      queuedTurns: [oldRow], messages: [] } as unknown as SessionDetail;
    queryClient.setQueryData(key, running);
    let finishQueueRead!: (rows: SessionQueuedTurn[]) => void;
    vi.mocked(listSessionQueuedTurns).mockImplementationOnce(() => new Promise(resolve => { finishQueueRead = resolve; }));
    vi.mocked(submitSessionGuidance).mockResolvedValueOnce({ ...running, guidanceDelivery: "dropped" });
    await mountNode(<QueryClientProvider client={queryClient}>
      <MutationsHarness queryClient={queryClient} guidanceVars={{ sessionId, content: "First", mode: "safe" }} steerQueue />
    </QueryClientProvider>);
    await act(async () => container?.querySelector<HTMLButtonElement>('[data-testid="steer-queue"]')?.click());
    expect(listSessionQueuedTurns).toHaveBeenCalledExactlyOnceWith(sessionId);
    const paintedQueue = queryClient.getQueryData<SessionDetail>(key)?.queuedTurns;
    expect(paintedQueue).toEqual([]);
    await act(async () => queryClient.setQueryData(key, { ...running, queuedTurns: paintedQueue }));
    expect(queryClient.getQueryData<SessionDetail>(key)?.queuedTurns).toBe(paintedQueue);
    await act(async () => finishQueueRead([oldRow]));
    expect(readCachedQueueIds(queryClient, sessionId)).toEqual([]);
  });

  it("rechecks the native queue after a local-only cache write supersedes the first read", async () => {
    const sessionId = "session-1";
    const key = queryKeys.session(sessionId);
    const queryClient = new QueryClient();
    queryClient.setQueryDefaults(key, { structuralSharing: sessionDetailStructuralSharing });
    const row = { id: "q-1", position: 1, status: "queued" as const, content: "First" };
    const running = { id: sessionId, activeTurnId: "turn-1", status: "running", currentPhase: "thinking", ledgerSeq: 10,
      queuedTurns: [row], messages: [] } as unknown as SessionDetail;
    queryClient.setQueryData(key, running);
    const fetchDetail = vi.fn(async () => ({ ...running, currentPhase: "responding" }));
    const observer = new QueryObserver(queryClient, { queryKey: key, queryFn: fetchDetail, staleTime: Infinity });
    const unsubscribe = observer.subscribe(() => undefined);
    let finishQueueRead!: (rows: SessionQueuedTurn[]) => void;
    vi.mocked(listSessionQueuedTurns).mockImplementationOnce(() => new Promise(resolve => { finishQueueRead = resolve; }));
    vi.mocked(submitSessionGuidance).mockResolvedValueOnce({ ...running, guidanceDelivery: "dropped" });
    try {
      await mountNode(<QueryClientProvider client={queryClient}>
        <MutationsHarness queryClient={queryClient} guidanceVars={{ sessionId, content: "First", mode: "safe" }} steerQueue />
      </QueryClientProvider>);
      await act(async () => container?.querySelector<HTMLButtonElement>('[data-testid="steer-queue"]')?.click());
      expect(readCachedQueueIds(queryClient, sessionId)).toEqual([]);
      await act(async () => queryClient.setQueryData<SessionDetail>(key, detail => detail && { ...detail, currentPhase: "responding" }));
      await act(async () => finishQueueRead([row]));
      expect(fetchDetail).toHaveBeenCalledTimes(1);
      expect(queryClient.getQueryData(key)).toMatchObject({ currentPhase: "responding", queuedTurns: [row] });
    } finally {
      await act(async () => unsubscribe());
    }
  });

  it("invalidates and reports an unverified queue when the native read fails", async () => {
    const sessionId = "session-1";
    const key = queryKeys.session(sessionId);
    const queryClient = new QueryClient();
    queryClient.setQueryDefaults(key, { structuralSharing: sessionDetailStructuralSharing });
    const row = { id: "q-1", position: 1, status: "queued" as const, content: "First" };
    const running = { id: sessionId, activeTurnId: "turn-1", status: "running", currentPhase: "thinking", ledgerSeq: 10,
      queuedTurns: [row], messages: [] } as unknown as SessionDetail;
    queryClient.setQueryData(key, running);
    vi.mocked(listSessionQueuedTurns).mockRejectedValueOnce(new Error("queue read unavailable"));
    vi.mocked(submitSessionGuidance).mockResolvedValueOnce({ ...running, guidanceDelivery: "dropped" });
    await mountNode(<QueryClientProvider client={queryClient}>
      <MutationsHarness queryClient={queryClient} guidanceVars={{ sessionId, content: "First", mode: "safe" }} steerQueue />
    </QueryClientProvider>);
    await act(async () => container?.querySelector<HTMLButtonElement>('[data-testid="steer-queue"]')?.click());
    expect(queryClient.getQueryState(key)?.isInvalidated).toBe(true);
    expect(container?.querySelector('[data-testid="mutation-error"]')?.textContent).toBe("暂时无法核对排队消息");
    expect(removeSessionQueuedTurn).not.toHaveBeenCalled();
  });

  it("keeps the active turn owned and avoids broad refetches after a stop acknowledgement", async () => {
    const sessionId = "session-1";
    const queryClient = new QueryClient();
    const ack = { id: sessionId, currentPhase: "stopping", stopRequested: true, activeTurnId: "turn-1" };
    vi.mocked(stopSessionTurn).mockResolvedValueOnce(ack as SessionDetail);
    queryClient.setQueryData(queryKeys.session(sessionId), { id: sessionId, status: "running", currentPhase: "running" });
    const workRun = { sessionId, turnId: "turn-1" };
    queryClient.setQueryData(queryKeys.runtimeSummary(), { workRuns: { active: { chat_turn: workRun } } });
    const invalidateQueries = vi.spyOn(queryClient, "invalidateQueries");
    await mountNode(
      <QueryClientProvider client={queryClient}>
        <MutationsHarness queryClient={queryClient} guidanceVars={{ sessionId, content: "", mode: "safe" }} />
      </QueryClientProvider>,
    );
    await act(async () => container?.querySelector<HTMLButtonElement>('[data-testid="session-stop"]')?.click());

    await vi.waitFor(() => expect(queryClient.getMutationCache().getAll()[0]?.state.status).toBe("success"));
    expect(queryClient.getQueryData(queryKeys.session(sessionId))).toMatchObject(ack);
    expect(queryClient.getQueryData(queryKeys.runtimeSummary())).toMatchObject({ workRuns: { active: { chat_turn: workRun } } });
    expect(invalidateQueries).not.toHaveBeenCalled();
  });

  it("sends the direct stop for a newer active-layer turn without painting the cached older turn", async () => {
    const sessionId = "session-1";
    const key = queryKeys.session(sessionId);
    const queryClient = new QueryClient();
    const olderProjection = { id: sessionId, status: "running", currentPhase: "thinking", activeTurnId: "older-turn" };
    queryClient.setQueryData(key, olderProjection);
    vi.mocked(stopSessionTurn).mockResolvedValueOnce({
      id: sessionId, activeTurnId: "turn-1", currentPhase: "stopping", stopRequested: true,
    } as SessionDetail);
    await mountNode(
      <QueryClientProvider client={queryClient}>
        <MutationsHarness queryClient={queryClient} guidanceVars={{ sessionId, content: "", mode: "safe" }} />
      </QueryClientProvider>,
    );
    await act(async () => container?.querySelector<HTMLButtonElement>('[data-testid="session-stop"]')?.click());
    await vi.waitFor(() => expect(queryClient.getMutationCache().getAll()[0]?.state.status).toBe("success"));

    expect(stopSessionTurn).toHaveBeenCalledWith(sessionId, "turn-1");
    expect(queryClient.getQueryData(key)).toEqual(olderProjection);
  });

  it.each(["settled", "replaced"] as const)("ignores a late stop acknowledgement after the stream has %s the turn", async (outcome) => {
    const sessionId = "session-1";
    const key = queryKeys.session(sessionId);
    const queryClient = new QueryClient();
    queryClient.setQueryData(key, { id: sessionId, status: "running", currentPhase: "thinking", activeTurnId: "turn-1" });
    let acknowledge!: (response: SessionDetail) => void;
    vi.mocked(stopSessionTurn).mockImplementationOnce(() => new Promise((resolve) => { acknowledge = resolve; }));
    await mountNode(
      <QueryClientProvider client={queryClient}>
        <MutationsHarness queryClient={queryClient} guidanceVars={{ sessionId, content: "", mode: "safe" }} />
      </QueryClientProvider>,
    );
    await act(async () => container?.querySelector<HTMLButtonElement>('[data-testid="session-stop"]')?.click());
    expect(queryClient.getQueryData<SessionDetail>(key)?.currentPhase).toBe("stopping");
    const projection = {
      id: sessionId,
      currentPhase: outcome === "settled" ? "ready" : "responding",
      status: outcome === "settled" ? "completed" : "running",
      activeTurnId: outcome === "settled" ? "" : "turn-2",
      lastTurnTerminalTurnId: outcome === "settled" ? "turn-1" : "turn-previous",
      terminalReason: "stopped_by_user",
      stopRequested: false, stopRequestedAt: "", ledgerSeq: 12,
    };
    queryClient.setQueryData(key, projection);
    await act(async () => acknowledge({
      id: sessionId, activeTurnId: "turn-1", currentPhase: "stopping", stopRequested: true,
    } as SessionDetail));
    await vi.waitFor(() => expect(queryClient.getMutationCache().getAll()[0]?.state.status).toBe("success"));

    expect(queryClient.getQueryData(key)).toEqual(projection);
  });

  it("steers the typed follow-up into the running turn instead of queueing it", async () => {
    const { mutations, submitTurn, guidance } = createMutations();
    await mount({
      busy: true,
      draft: "先不要改测试，只汇报改了哪些文件。",
      queues: {},
      mutations,
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="submit"]')?.click();
    });

    // Plain text joins the running turn as safe guidance: no server queue row,
    // no drain wait, and the agent keeps working on the same turn.
    expect(guidance).toHaveBeenCalledTimes(1);
    expect(guidance.mock.calls[0]?.[0]).toMatchObject({
      sessionId: "session-1",
      content: "先不要改测试，只汇报改了哪些文件。",
      mode: "safe",
    });
    expect(submitTurn).not.toHaveBeenCalled();
  });

  it("steers images and references into the running turn instead of rejecting them", async () => {
    const { mutations, submitTurn, guidance } = createMutations();
    let errors: Record<string, string> = {};
    await mount({
      busy: true,
      draft: "describe this image",
      queues: {},
      imageAttachments: [{
        id: "image-1",
        file: new File(["image"], "image.png", { type: "image/png" }),
        filename: "image.png",
        previewUrl: "blob:image-1",
        sizeBytes: 5,
        contentType: "image/png",
      }],
      mutations,
      onErrors: (next) => {
        errors = next;
      },
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="submit"]')?.click();
      await Promise.resolve();
    });
    await act(async () => {
      await Promise.resolve();
    });

    expect(guidance).toHaveBeenCalledTimes(1);
    expect(guidance.mock.calls[0]?.[0]).toMatchObject({
      sessionId: "session-1",
      content: "describe this image",
      mode: "safe",
      attachmentIds: ["artifact-1"],
    });
    expect(submitTurn).not.toHaveBeenCalled();
    expect(errors["session-1"] ?? "").not.toContain("仅支持文本");
  });

  it.each(["image", "attachment", "reference"] as const)(
    "steers an empty-text %s submission into the running turn instead of the existing queue",
    async (payloadKind) => {
      const { mutations, submitTurn, guidance } = createMutations();
      await mount({
        busy: true,
        draft: "",
        queues: { "session-1": [{ id: "q-1", text: "已有排队消息" }] },
        imageAttachments: payloadKind === "image" ? [{
          id: "image-1",
          file: new File(["image"], "image.png", { type: "image/png" }),
          filename: "image.png",
          previewUrl: "blob:image-1",
          sizeBytes: 5,
          contentType: "image/png",
        }] : payloadKind === "attachment" ? [{
          id: "document-1",
          file: new File(["document"], "notes.md", { type: "text/markdown" }),
          filename: "notes.md",
          previewUrl: "blob:document-1",
          sizeBytes: 8,
          contentType: "text/markdown",
          kind: "document",
          uploadStatus: "uploaded",
          artifactId: "artifact-document-1",
        }] : [],
        referenceAttachments: payloadKind === "reference" ? [{
          referenceId: "session:referenced",
          kind: "session",
          sessionId: "referenced",
        }] : [],
        mutations,
      });

      await act(async () => {
        container?.querySelector<HTMLButtonElement>('[data-testid="submit"]')?.click();
        await Promise.resolve();
        await Promise.resolve();
      });

      expect(guidance).toHaveBeenCalledTimes(1);
      expect(guidance.mock.calls[0]?.[0]).toMatchObject({
        sessionId: "session-1",
        content: "",
        mode: "safe",
        ...(payloadKind === "reference"
          ? { references: [expect.objectContaining({ sessionId: "referenced" })] }
          : { attachmentIds: [payloadKind === "image" ? "artifact-1" : "artifact-document-1"] }),
      });
      expect(submitTurn).not.toHaveBeenCalled();
    },
  );

  it("accepts images added while the turn is still running", async () => {
    const { mutations } = createMutations();
    let errors: Record<string, string> = {};
    await mount({
      busy: true,
      draft: "",
      queues: {},
      mutations,
      onErrors: (next) => {
        errors = next;
      },
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="add-image"]')?.click();
    });

    expect(errors["session-1"] ?? "").toBe("");
  });

  it("keeps both attachments when add is invoked twice in one act", async () => {
    const { mutations } = createMutations();
    await mount({ busy: true, draft: "", queues: {}, mutations });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="add-image"]')?.click();
      container?.querySelector<HTMLButtonElement>('[data-testid="add-image"]')?.click();
    });

    expect(JSON.parse(container?.querySelector<HTMLOutputElement>('[data-testid="images"]')?.textContent ?? "[]")).toHaveLength(2);
  });

  it("does not restore a removed attachment when adding again in the same act", async () => {
    const { mutations } = createMutations();
    await mount({ busy: true, draft: "", queues: {}, mutations });
    await act(async () => container?.querySelector<HTMLButtonElement>('[data-testid="add-image"]')?.click());
    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="remove-image"]')?.click();
      container?.querySelector<HTMLButtonElement>('[data-testid="add-image"]')?.click();
    });
    expect(JSON.parse(container?.querySelector<HTMLOutputElement>('[data-testid="images"]')?.textContent ?? "[]")).toHaveLength(1);
  });

  it("accepts references added while the turn is still running", async () => {
    const { mutations } = createMutations();
    let errors: Record<string, string> = {};
    await mount({
      busy: true,
      draft: "",
      queues: {},
      mutations,
      onErrors: (next) => {
        errors = next;
      },
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="add-reference"]')?.click();
    });

    expect(errors["session-1"] ?? "").toBe("");
  });

  it("submits busy Companion text to the plugin mailbox without changing the ordinary follow-up queue", async () => {
    const { mutations, submitTurn, guidance } = createMutations();
    await mount({
      companionAgentId: "agent-companion",
      busy: true,
      draft: "你先忙，我也可以继续发消息。",
      queues: {},
      mutations,
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="submit"]')?.click();
    });

    expect(submitTurn).toHaveBeenCalledTimes(1);
    expect(submitTurn).toHaveBeenCalledWith(expect.objectContaining({
      sessionId: "session-1",
      content: "你先忙，我也可以继续发消息。",
      queuedBehindActiveTurn: true,
    }));
    expect(guidance).not.toHaveBeenCalled();
  });

  it("keeps the busy Companion path text-only", async () => {
    const { mutations, submitTurn } = createMutations();
    let errors: Record<string, string> = {};
    await mount({
      companionAgentId: "agent-companion",
      busy: true,
      draft: "带图你也先处理着",
      queues: {},
      imageAttachments: [{
        id: "image-1",
        file: new File(["image"], "image.png", { type: "image/png" }),
        filename: "image.png",
        previewUrl: "blob:image-1",
        sizeBytes: 5,
        contentType: "image/png",
      }],
      mutations,
      onErrors: (next) => {
        errors = next;
      },
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="submit"]')?.click();
    });

    expect(errors["session-1"]).toContain("只能继续发送文字");
    expect(submitTurn).not.toHaveBeenCalled();
  });

  it("steers the first queued item on an empty submit", async () => {
    const { mutations, guidance } = createMutations();
    await mount({
      busy: true,
      draft: "",
      queues: {
        "session-1": [
          { id: "q-1", text: "先不要改测试" },
          { id: "q-2", text: "登录失败用中文提示" },
        ],
      },
      mutations,
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="submit"]')?.click();
      await Promise.resolve();
    });
    await act(async () => {
      await Promise.resolve();
    });

    expect(guidance).toHaveBeenCalledTimes(1);
    expect(guidance).toHaveBeenCalledWith({
      sessionId: "session-1",
      content: "先不要改测试",
      mode: "safe",
      steeredQueuedTurnId: "q-1",
      clientSubmissionId: "queue-q-1",
    });
    expect(removeSessionQueuedTurn).not.toHaveBeenCalled();
    expect(mutations.submitTurnMutation.mutate).not.toHaveBeenCalled();
  });

  it("refuses to steer a queued item that carries attachments", async () => {
    const { mutations, guidance } = createMutations();
    let errors: Record<string, string> = {};
    await mount({
      busy: true,
      draft: "",
      queues: {
        "session-1": [{ id: "q-1", text: "带图的排队消息", canSteer: false }],
      },
      mutations,
      onErrors: (next) => {
        errors = next;
      },
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="submit"]')?.click();
    });

    expect(errors["session-1"]).toContain("无法立即引导");
    expect(guidance).not.toHaveBeenCalled();
    expect(removeSessionQueuedTurn).not.toHaveBeenCalled();
  });

  it.each(["guide", "queue", "interrupt"])("steers a queued turn optimistically and rebases after a %s receipt without a second delete", async (delivery) => {
    const guidance = vi.fn();
    let resolveGuidance: (() => void) | undefined;
    const mutations = {
      submitTurnMutation: mutationStub(vi.fn()),
      editResubmitMutation: mutationStub(vi.fn()),
      regenerateMutation: mutationStub(vi.fn()),
      stopTurnMutation: mutationStub(vi.fn()),
      sessionGuidanceMutation: mutationStub(guidance, (variables: unknown) => {
        guidance(variables);
        return new Promise<unknown>((resolve) => {
          resolveGuidance = () => resolve({ guidanceDelivery: delivery });
        });
      }),
    } as ChatComposerTurnMutations;
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), {
      id: "session-1",
      activeTurnId: "turn-session-1",
      queuedTurns: [
        { id: "q-1", position: 1, status: "queued", content: "第一条" },
        { id: "q-2", position: 2, status: "queued", content: "第二条" },
      ],
    } as SessionDetail);
    await mount({
      busy: true,
      draft: "",
      queues: {
        "session-1": [
          { id: "q-1", text: "第一条", position: 1 },
          { id: "q-2", text: "第二条", position: 2 },
        ],
      },
      mutations,
      queryClient,
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="steer-queue"]')?.click();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    // The row leaves the cache at click time, while guidance is still in flight.
    expect(readCachedQueue()).toEqual(["q-2"]);
    expect(guidance).toHaveBeenCalledWith({
      sessionId: "session-1",
      content: "第一条",
      mode: "safe",
      steeredQueuedTurnId: "q-1",
      clientSubmissionId: "queue-q-1",
    });
    expect(removeSessionQueuedTurn).not.toHaveBeenCalled();

    // Guidance answers and the queue GET rebases the authoritative rows.
    await act(async () => {
      resolveGuidance?.();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(removeSessionQueuedTurn).not.toHaveBeenCalled();
    expect(listSessionQueuedTurns).toHaveBeenCalledWith("session-1");
    expect(readCachedQueue()).toEqual([]);
  });

  it("dedupes steer clicks while the first steer is still in flight", async () => {
    const guidance = vi.fn();
    let resolveGuidance: (() => void) | undefined;
    const mutations = {
      submitTurnMutation: mutationStub(vi.fn()),
      editResubmitMutation: mutationStub(vi.fn()),
      regenerateMutation: mutationStub(vi.fn()),
      stopTurnMutation: mutationStub(vi.fn()),
      sessionGuidanceMutation: mutationStub(guidance, (variables: unknown) => {
        guidance(variables);
        return new Promise<unknown>((resolve) => {
          resolveGuidance = () => resolve({ guidanceDelivery: "guide" });
        });
      }),
    } as ChatComposerTurnMutations;
    const queuedRows: SessionQueuedTurn[] = [
      { id: "q-1", position: 1, status: "queued", content: "第一条" },
      { id: "q-2", position: 2, status: "queued", content: "第二条" },
    ];
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), {
      id: "session-1",
      activeTurnId: "turn-session-1",
      queuedTurns: queuedRows,
    } as SessionDetail);
    await mount({
      busy: true,
      draft: "",
      queues: {
        "session-1": [
          { id: "q-1", text: "第一条", position: 1 },
          { id: "q-2", text: "第二条", position: 2 },
        ],
      },
      mutations,
      queryClient,
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="steer-queue"]')?.click();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(guidance).toHaveBeenCalledTimes(1);
    expect(readCachedQueue()).toEqual(["q-2"]);

    // A late echo that still carries the row must not tempt a second steer.
    await act(async () => {
      queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), (current) =>
        current ? { ...current, queuedTurns: queuedRows } : current,
      );
    });
    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="steer-queue"]')?.click();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(guidance).toHaveBeenCalledTimes(1);
    expect(removeSessionQueuedTurn).not.toHaveBeenCalled();
    expect(readCachedQueue()).toEqual(["q-1", "q-2"]);

    // Settled: guidance answers and the queue GET rebases.
    await act(async () => {
      resolveGuidance?.();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(removeSessionQueuedTurn).not.toHaveBeenCalled();
    expect(listSessionQueuedTurns).toHaveBeenCalledWith("session-1");
    expect(readCachedQueue()).toEqual([]);
  });

  it("reconciles with the native queue when guidance fails", async () => {
    const guidance = vi.fn();
    const mutations = {
      submitTurnMutation: mutationStub(vi.fn()),
      editResubmitMutation: mutationStub(vi.fn()),
      regenerateMutation: mutationStub(vi.fn()),
      stopTurnMutation: mutationStub(vi.fn()),
      sessionGuidanceMutation: mutationStub(guidance, async () => {
        throw new Error("引导失败");
      }),
    } as ChatComposerTurnMutations;
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), {
      id: "session-1",
      activeTurnId: "turn-session-1",
      queuedTurns: [
        { id: "q-1", position: 1, status: "queued", content: "第一条" },
        { id: "q-2", position: 2, status: "queued", content: "第二条" },
      ],
    } as SessionDetail);
    vi.mocked(listSessionQueuedTurns).mockResolvedValueOnce(queryClient.getQueryData<SessionDetail>(queryKeys.session("session-1"))!.queuedTurns!);
    await mount({
      busy: true,
      draft: "",
      queues: {
        "session-1": [
          { id: "q-1", text: "第一条", position: 1 },
          { id: "q-2", text: "第二条", position: 2 },
        ],
      },
      mutations,
      queryClient,
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="steer-queue"]')?.click();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    // The row returns to its pre-intent slot; no DELETE was attempted (the
    // guidance mutation owns the error copy for this leg).
    expect(readCachedQueue()).toEqual(["q-1", "q-2"]);
    expect(removeSessionQueuedTurn).not.toHaveBeenCalled();
  });

  it("keeps the accepted insertion withdrawn when the native recheck fails", async () => {
    const { mutations, guidance } = createMutations();
    let errors: Record<string, string> = {};
    let rejectRead: ((error: Error) => void) | undefined;
    vi.mocked(listSessionQueuedTurns).mockImplementationOnce(
      () => new Promise<SessionQueuedTurn[]>((_resolve, reject) => {
        rejectRead = reject;
      }),
    );
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), {
      id: "session-1",
      activeTurnId: "turn-session-1",
      queuedTurns: [
        { id: "q-1", position: 1, status: "queued", content: "第一条" },
        { id: "q-2", position: 2, status: "queued", content: "第二条" },
      ],
    } as SessionDetail);
    await mount({
      busy: true,
      draft: "",
      queues: {
        "session-1": [
          { id: "q-1", text: "第一条", position: 1 },
          { id: "q-2", text: "第二条", position: 2 },
        ],
      },
      mutations,
      onErrors: (next) => {
        errors = next;
      },
      queryClient,
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="steer-queue"]')?.click();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(readCachedQueue()).toEqual(["q-2"]);

    await act(async () => {
      rejectRead?.(new Error("网络断了"));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    expect(readCachedQueue()).toEqual(["q-2"]);
    expect(removeSessionQueuedTurn).not.toHaveBeenCalled();
    expect(errors["session-1"]).toContain("暂时无法核对排队消息");
    expect(guidance).toHaveBeenCalledTimes(1);
  });

  it("leaves the queue cache unchanged when a guidance receipt carries a different queue", async () => {
    const queuedRows: SessionQueuedTurn[] = [
      { id: "q-1", position: 1, status: "queued", content: "第一条" },
      { id: "q-2", position: 2, status: "queued", content: "第二条" },
    ];
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), {
      id: "session-1",
      activeTurnId: "turn-session-1",
      queuedTurns: queuedRows,
    } as SessionDetail);
    vi.mocked(submitSessionGuidance).mockResolvedValueOnce({
      id: "session-1",
      activeTurnId: "turn-session-1",
      guidanceDelivery: "guide",
      queuedTurns: [queuedRows[1]],
    } as SessionDetail);
    await mountNode(
      <QueryClientProvider client={queryClient}>
        <MutationsHarness
          queryClient={queryClient}
          guidanceVars={{ sessionId: "session-1", content: "第一条", mode: "safe", steeredQueuedTurnId: "q-1" }}
        />
      </QueryClientProvider>,
    );

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="guide"]')?.click();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    // The late receipt cannot remove or reintroduce a row owned by queue writes.
    const paintedRows = queryClient.getQueryData<SessionDetail>(queryKeys.session("session-1"))?.queuedTurns ?? [];
    expect(paintedRows.map((row) => row.id)).toEqual(["q-1", "q-2"]);
    expect(submitSessionGuidance).toHaveBeenCalledWith("session-1", { content: "第一条", mode: "safe", steeredQueuedTurnId: "q-1" });
  });

  it("updates a queued turn's content through the server patch", async () => {
    const { mutations } = createMutations();
    await mount({
      busy: true,
      draft: "",
      queues: {
        "session-1": [{ id: "q-1", text: "第一条", position: 1 }],
      },
      mutations,
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="update-queue"]')?.click();
    });

    expect(updateSessionQueuedTurn).toHaveBeenCalledWith("session-1", "q-1", { content: "改后的排队文本" });
  });

  it("edits a queued turn optimistically and rebases the authoritative rows", async () => {
    const { mutations } = createMutations();
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), {
      id: "session-1",
      activeTurnId: "turn-session-1",
      queuedTurns: [
        { id: "q-1", position: 1, status: "paused", content: "第一条" },
        { id: "q-2", position: 2, status: "queued", content: "第二条" },
      ],
    } as SessionDetail);
    let resolveUpdate: ((rows: SessionQueuedTurn[]) => void) | undefined;
    vi.mocked(updateSessionQueuedTurn).mockImplementationOnce(
      () => new Promise<SessionQueuedTurn[]>((resolve) => {
        resolveUpdate = resolve;
      }),
    );
    await mount({
      busy: true,
      draft: "",
      queues: {
        "session-1": [
          { id: "q-1", text: "第一条", position: 1, status: "paused" },
          { id: "q-2", text: "第二条", position: 2 },
        ],
      },
      mutations,
      queryClient,
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="update-queue"]')?.click();
    });

    // The new text paints at save time; pause metadata stays untouched.
    expect(updateSessionQueuedTurn).toHaveBeenCalledWith("session-1", "q-1", { content: "改后的排队文本" });
    const paintedRows = queryClient.getQueryData<SessionDetail>(queryKeys.session("session-1"))?.queuedTurns ?? [];
    expect(paintedRows.find((row) => row.id === "q-1")).toMatchObject({
      content: "改后的排队文本",
      status: "paused",
    });

    // The PATCH answers: the authoritative rows (edit retry clears "paused") win.
    await act(async () => {
      resolveUpdate?.([
        { id: "q-1", position: 1, status: "queued", content: "改后的排队文本" },
        { id: "q-2", position: 2, status: "queued", content: "第二条" },
      ]);
      await Promise.resolve();
    });
    const rebasedRows = queryClient.getQueryData<SessionDetail>(queryKeys.session("session-1"))?.queuedTurns ?? [];
    expect(rebasedRows.find((row) => row.id === "q-1")).toMatchObject({
      content: "改后的排队文本",
      status: "queued",
    });
    expect(readCachedQueue()).toEqual(["q-1", "q-2"]);
  });

  it("rolls an optimistic edit back when the server rejects it", async () => {
    const { mutations } = createMutations();
    let errors: Record<string, string> = {};
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), {
      id: "session-1",
      activeTurnId: "turn-session-1",
      queuedTurns: [
        { id: "q-1", position: 1, status: "queued", content: "第一条" },
        { id: "q-2", position: 2, status: "queued", content: "第二条" },
      ],
    } as SessionDetail);
    let rejectUpdate: ((error: Error) => void) | undefined;
    vi.mocked(updateSessionQueuedTurn).mockImplementationOnce(
      () => new Promise<SessionQueuedTurn[]>((_resolve, reject) => {
        rejectUpdate = reject;
      }),
    );
    await mount({
      busy: true,
      draft: "",
      queues: {
        "session-1": [
          { id: "q-1", text: "第一条", position: 1 },
          { id: "q-2", text: "第二条", position: 2 },
        ],
      },
      mutations,
      onErrors: (next) => {
        errors = next;
      },
      queryClient,
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="update-queue"]')?.click();
    });
    const paintedRows = queryClient.getQueryData<SessionDetail>(queryKeys.session("session-1"))?.queuedTurns ?? [];
    expect(paintedRows.find((row) => row.id === "q-1")?.content).toBe("改后的排队文本");

    await act(async () => {
      rejectUpdate?.(new Error("网络断了"));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    // The pre-edit text is back and the failure is surfaced.
    const rolledBackRows = queryClient.getQueryData<SessionDetail>(queryKeys.session("session-1"))?.queuedTurns ?? [];
    expect(rolledBackRows.find((row) => row.id === "q-1")?.content).toBe("第一条");
    expect(errors["session-1"]).toContain("网络断了");
  });

  it("withdraws a queued turn optimistically, dedupes in-flight clicks and rebases authoritative rows", async () => {
    const { mutations } = createMutations();
    const queuedRows: SessionQueuedTurn[] = [
      { id: "q-1", position: 1, status: "queued", content: "第一条" },
      { id: "q-2", position: 2, status: "queued", content: "第二条" },
    ];
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), {
      id: "session-1",
      activeTurnId: "turn-session-1",
      queuedTurns: queuedRows,
    } as SessionDetail);
    let resolveRemove: ((rows: SessionQueuedTurn[]) => void) | undefined;
    vi.mocked(removeSessionQueuedTurn).mockImplementationOnce(
      () => new Promise<SessionQueuedTurn[]>((resolve) => {
        resolveRemove = resolve;
      }),
    );
    await mount({
      busy: true,
      draft: "",
      queues: {
        "session-1": [
          { id: "q-1", text: "第一条", position: 1 },
          { id: "q-2", text: "第二条", position: 2 },
        ],
      },
      mutations,
      queryClient,
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="remove-queue"]')?.click();
    });

    // The row leaves the cache at click time, before the DELETE answers.
    expect(readCachedQueue()).toEqual(["q-2"]);
    expect(removeSessionQueuedTurn).toHaveBeenCalledTimes(1);
    expect(removeSessionQueuedTurn).toHaveBeenCalledWith("session-1", "q-1");

    // A late echo that still carries the row must not tempt a second DELETE
    // while the first is in flight (per-id pending guard).
    await act(async () => {
      queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), (current) =>
        current ? { ...current, queuedTurns: queuedRows } : current,
      );
    });
    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="remove-queue"]')?.click();
    });
    expect(removeSessionQueuedTurn).toHaveBeenCalledTimes(1);
    expect(readCachedQueue()).toEqual(["q-1", "q-2"]);

    // The DELETE answers: the authoritative rows rebase and win.
    await act(async () => {
      resolveRemove?.([{ id: "q-2", position: 1, status: "queued", content: "第二条" }]);
      await Promise.resolve();
    });
    expect(readCachedQueue()).toEqual(["q-2"]);

    // Settled: a different row may still withdraw while nothing is pending on it.
    vi.mocked(removeSessionQueuedTurn).mockImplementationOnce(async () => [] as SessionQueuedTurn[]);
    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="remove-q2"]')?.click();
    });
    expect(removeSessionQueuedTurn).toHaveBeenCalledTimes(2);
    expect(removeSessionQueuedTurn).toHaveBeenLastCalledWith("session-1", "q-2");
    expect(readCachedQueue()).toEqual([]);
  });

  it("reorders a queued turn optimistically and rebases the authoritative rows", async () => {
    const { mutations } = createMutations();
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), {
      id: "session-1",
      activeTurnId: "turn-session-1",
      queuedTurns: [
        { id: "q-1", position: 1, status: "queued", content: "第一条" },
        { id: "q-2", position: 2, status: "queued", content: "第二条" },
      ],
    } as SessionDetail);
    let resolveMove: ((rows: SessionQueuedTurn[]) => void) | undefined;
    vi.mocked(updateSessionQueuedTurn).mockImplementationOnce(
      () => new Promise<SessionQueuedTurn[]>((resolve) => {
        resolveMove = resolve;
      }),
    );
    await mount({
      busy: true,
      draft: "",
      queues: {
        "session-1": [
          { id: "q-1", text: "第一条", position: 1 },
          { id: "q-2", text: "第二条", position: 2 },
        ],
      },
      mutations,
      queryClient,
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="move-queue"]')?.click();
    });

    // The drop paints the new order immediately; the PATCH payload is unchanged.
    expect(readCachedQueue()).toEqual(["q-2", "q-1"]);
    expect(updateSessionQueuedTurn).toHaveBeenCalledWith("session-1", "q-1", { position: 2 });

    // The authoritative answer (here also carrying a row added meanwhile) wins.
    await act(async () => {
      resolveMove?.([
        { id: "q-2", position: 1, status: "queued", content: "第二条" },
        { id: "q-1", position: 2, status: "queued", content: "第一条" },
        { id: "q-3", position: 3, status: "queued", content: "第三条" },
      ]);
      await Promise.resolve();
    });
    expect(readCachedQueue()).toEqual(["q-2", "q-1", "q-3"]);
  });

  it("rolls back an optimistic withdraw when the server rejects it", async () => {
    const { mutations } = createMutations();
    let errors: Record<string, string> = {};
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), {
      id: "session-1",
      activeTurnId: "turn-session-1",
      queuedTurns: [
        { id: "q-1", position: 1, status: "queued", content: "第一条" },
        { id: "q-2", position: 2, status: "queued", content: "第二条" },
      ],
    } as SessionDetail);
    let rejectRemove: ((error: Error) => void) | undefined;
    vi.mocked(removeSessionQueuedTurn).mockImplementationOnce(
      () => new Promise<SessionQueuedTurn[]>((_resolve, reject) => {
        rejectRemove = reject;
      }),
    );
    await mount({
      busy: true,
      draft: "",
      queues: {
        "session-1": [
          { id: "q-1", text: "第一条", position: 1 },
          { id: "q-2", text: "第二条", position: 2 },
        ],
      },
      mutations,
      onErrors: (next) => {
        errors = next;
      },
      queryClient,
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="remove-queue"]')?.click();
    });
    expect(readCachedQueue()).toEqual(["q-2"]);

    await act(async () => {
      rejectRemove?.(new Error("网络断了"));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    // The row returns to its pre-intent slot and the failure is surfaced.
    expect(readCachedQueue()).toEqual(["q-1", "q-2"]);
    expect(errors["session-1"]).toContain("网络断了");
  });

  it("rolls back an optimistic reorder when the server rejects it", async () => {
    const { mutations } = createMutations();
    let errors: Record<string, string> = {};
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), {
      id: "session-1",
      activeTurnId: "turn-session-1",
      queuedTurns: [
        { id: "q-1", position: 1, status: "queued", content: "第一条" },
        { id: "q-2", position: 2, status: "queued", content: "第二条" },
      ],
    } as SessionDetail);
    let rejectMove: ((error: Error) => void) | undefined;
    vi.mocked(updateSessionQueuedTurn).mockImplementationOnce(
      () => new Promise<SessionQueuedTurn[]>((_resolve, reject) => {
        rejectMove = reject;
      }),
    );
    await mount({
      busy: true,
      draft: "",
      queues: {
        "session-1": [
          { id: "q-1", text: "第一条", position: 1 },
          { id: "q-2", text: "第二条", position: 2 },
        ],
      },
      mutations,
      onErrors: (next) => {
        errors = next;
      },
      queryClient,
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="move-queue"]')?.click();
    });
    expect(readCachedQueue()).toEqual(["q-2", "q-1"]);

    await act(async () => {
      rejectMove?.(new Error("网络断了"));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    // The pre-drag order is restored and the failure is surfaced.
    expect(readCachedQueue()).toEqual(["q-1", "q-2"]);
    expect(errors["session-1"]).toContain("网络断了");
  });

  it("pins a queued turn optimistically and rebases after send-now succeeds", async () => {
    const { mutations } = createMutations();
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), {
      id: "session-1",
      activeTurnId: "turn-session-1",
      queuedTurns: [
        { id: "q-1", position: 1, status: "queued", content: "第一条" },
        { id: "q-2", position: 2, status: "queued", content: "第二条" },
      ],
    } as SessionDetail);
    let resolveSendNow:
      | ((result: { queuedTurns: SessionQueuedTurn[]; stopRequested: boolean }) => void)
      | undefined;
    vi.mocked(sendNowSessionQueuedTurn).mockImplementationOnce(
      () => new Promise((resolve) => {
        resolveSendNow = resolve;
      }),
    );
    await mount({
      busy: true,
      draft: "",
      queues: {
        "session-1": [
          { id: "q-1", text: "第一条", position: 1 },
          { id: "q-2", text: "第二条", position: 2 },
        ],
      },
      mutations,
      queryClient,
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="send-now-queue"]')?.click();
    });

    // The row paints at the head with the pin at click time, before the API answers.
    expect(readCachedQueue()).toEqual(["q-2", "q-1"]);
    expect(sendNowSessionQueuedTurn).toHaveBeenCalledWith("session-1", "q-2", {
      expectedTurnId: "turn-session-1",
    });

    // The authoritative rows rebase and win.
    await act(async () => {
      resolveSendNow?.({
        queuedTurns: [
          { id: "q-2", position: 1, status: "queued", content: "第二条", sendNow: true },
          { id: "q-1", position: 2, status: "queued", content: "第一条" },
        ],
        stopRequested: true,
      });
      await Promise.resolve();
    });
    const rebasedRows = queryClient.getQueryData<SessionDetail>(queryKeys.session("session-1"))?.queuedTurns ?? [];
    expect(rebasedRows.map((row) => row.id)).toEqual(["q-2", "q-1"]);
    expect(rebasedRows[0]?.sendNow).toBe(true);
    expect(rebasedRows[1]?.sendNow).toBeUndefined();
  });

  it("rolls the send-now pin back when the stop is rejected", async () => {
    const { mutations } = createMutations();
    let errors: Record<string, string> = {};
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), {
      id: "session-1",
      activeTurnId: "turn-session-1",
      queuedTurns: [
        { id: "q-1", position: 1, status: "queued", content: "第一条" },
        { id: "q-2", position: 2, status: "queued", content: "第二条" },
      ],
    } as SessionDetail);
    let rejectSendNow: ((error: Error) => void) | undefined;
    vi.mocked(sendNowSessionQueuedTurn).mockImplementationOnce(
      () => new Promise((_resolve, reject) => {
        rejectSendNow = reject;
      }),
    );
    await mount({
      busy: true,
      draft: "",
      queues: {
        "session-1": [
          { id: "q-1", text: "第一条", position: 1 },
          { id: "q-2", text: "第二条", position: 2 },
        ],
      },
      mutations,
      onErrors: (next) => {
        errors = next;
      },
      queryClient,
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="send-now-queue"]')?.click();
    });
    expect(readCachedQueue()).toEqual(["q-2", "q-1"]);

    await act(async () => {
      rejectSendNow?.(new Error("停止请求对应的轮次已不是当前运行轮次，请刷新后重试。"));
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    // The pre-click order is restored, the pin is gone and the failure surfaces.
    const rolledRows = queryClient.getQueryData<SessionDetail>(queryKeys.session("session-1"))?.queuedTurns ?? [];
    expect(readCachedQueue()).toEqual(["q-1", "q-2"]);
    expect(rolledRows.every((row) => !row.sendNow)).toBe(true);
    expect(errors["session-1"]).toContain("不是当前运行轮次");
  });

  it("dedupes send-now clicks while the first promotion is in flight", async () => {
    const { mutations } = createMutations();
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), {
      id: "session-1",
      activeTurnId: "turn-session-1",
      queuedTurns: [
        { id: "q-1", position: 1, status: "queued", content: "第一条" },
        { id: "q-2", position: 2, status: "queued", content: "第二条" },
      ],
    } as SessionDetail);
    vi.mocked(sendNowSessionQueuedTurn).mockImplementationOnce(
      () => new Promise(() => undefined),
    );
    await mount({
      busy: true,
      draft: "",
      queues: {
        "session-1": [
          { id: "q-1", text: "第一条", position: 1 },
          { id: "q-2", text: "第二条", position: 2 },
        ],
      },
      mutations,
      queryClient,
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="send-now-queue"]')?.click();
      // A late echo that still carries the row must not tempt a second call.
      queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), (current) =>
        current
          ? {
            ...current,
            queuedTurns: [
              { id: "q-1", position: 1, status: "queued", content: "第一条" },
              { id: "q-2", position: 2, status: "queued", content: "第二条" },
            ],
          }
          : current,
      );
    });
    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="send-now-queue"]')?.click();
    });

    expect(sendNowSessionQueuedTurn).toHaveBeenCalledTimes(1);
  });

  it("clears a rejected send-now pin even when the target was already first", async () => {
    const { mutations } = createMutations();
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), {
      id: "session-1", activeTurnId: "turn-session-1",
      queuedTurns: [{ id: "q-2", position: 1, status: "queued", content: "第二条" }],
    } as SessionDetail);
    vi.mocked(sendNowSessionQueuedTurn).mockRejectedValueOnce(new Error("stop rejected"));
    await mount({ busy: true, draft: "", queues: { "session-1": [{ id: "q-2", text: "第二条" }] }, mutations, queryClient });
    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="send-now-queue"]')?.click();
      await new Promise(resolve => setTimeout(resolve, 0));
    });
    expect(queryClient.getQueryData<SessionDetail>(queryKeys.session("session-1"))?.queuedTurns?.[0]?.sendNow).not.toBe(true);
  });

  it("preserves an intervening authoritative queue order when send-now is rejected", async () => {
    const { mutations } = createMutations();
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), {
      id: "session-1", activeTurnId: "turn-session-1",
      queuedTurns: [
        { id: "q-1", position: 1, status: "queued", content: "第一条" },
        { id: "q-2", position: 2, status: "queued", content: "第二条" },
      ],
    } as SessionDetail);
    let reject!: (error: Error) => void;
    vi.mocked(sendNowSessionQueuedTurn).mockImplementationOnce(() => new Promise((_resolve, failure) => { reject = failure; }));
    await mount({ busy: true, draft: "", queues: { "session-1": [{ id: "q-2", text: "第二条" }] }, mutations, queryClient });
    await act(async () => { container?.querySelector<HTMLButtonElement>('[data-testid="send-now-queue"]')?.click(); });
    await act(async () => {
      queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), current => current ? { ...current, queuedTurns: [
        { id: "q-3", position: 1, status: "queued", content: "新消息" },
        { id: "q-2", position: 2, status: "queued", content: "新的第二条", sendNow: true },
        { id: "q-1", position: 3, status: "paused", content: "第一条" },
      ] } : current);
      reject(new Error("stop rejected"));
      await new Promise(resolve => setTimeout(resolve, 0));
    });
    const rows = queryClient.getQueryData<SessionDetail>(queryKeys.session("session-1"))?.queuedTurns ?? [];
    expect(rows.map(row => row.id)).toEqual(["q-3", "q-2", "q-1"]);
    expect(rows[1]?.content).toBe("新的第二条");
    expect(rows[1]?.sendNow).not.toBe(true);
    expect(rows[2]?.status).toBe("paused");
  });

  it("waits for resume acknowledgement before send-now", async () => {
    const { mutations } = createMutations();
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), {
      id: "session-1", activeTurnId: "turn-session-1",
      queuedTurns: [{ id: "q-2", position: 1, status: "paused", content: "第二条" }],
    } as SessionDetail);
    let resume!: (rows: SessionQueuedTurn[]) => void;
    vi.mocked(updateSessionQueuedTurn).mockImplementationOnce(() => new Promise(resolve => { resume = resolve; }));
    await mount({ busy: true, draft: "", queues: { "session-1": [{ id: "q-2", text: "第二条", status: "paused" }] }, mutations, queryClient });
    await act(async () => { container?.querySelector<HTMLButtonElement>('[data-testid="resume-q2"]')?.click(); });
    await act(async () => { container?.querySelector<HTMLButtonElement>('[data-testid="send-now-queue"]')?.click(); });
    expect(updateSessionQueuedTurn).toHaveBeenCalledWith("session-1", "q-2", { status: "queued" });
    expect(sendNowSessionQueuedTurn).not.toHaveBeenCalled();
    await act(async () => {
      resume([{ id: "q-2", position: 1, status: "queued", content: "第二条" }]);
      await new Promise(resolve => setTimeout(resolve, 0));
    });
    expect(sendNowSessionQueuedTurn).toHaveBeenCalledExactlyOnceWith("session-1", "q-2", { expectedTurnId: "turn-session-1" });
  });

  it("does not send-now after the preceding resume fails", async () => {
    const { mutations } = createMutations();
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), {
      id: "session-1", activeTurnId: "turn-session-1",
      queuedTurns: [{ id: "q-2", position: 1, status: "paused", content: "第二条" }],
    } as SessionDetail);
    let rejectResume!: (error: Error) => void;
    vi.mocked(updateSessionQueuedTurn).mockImplementationOnce(() => new Promise((_resolve, reject) => { rejectResume = reject; }));
    await mount({ busy: true, draft: "", queues: { "session-1": [{ id: "q-2", text: "第二条", status: "paused" }] }, mutations, queryClient });
    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="resume-q2"]')?.click();
      container?.querySelector<HTMLButtonElement>('[data-testid="send-now-queue"]')?.click();
      rejectResume(new Error("resume failed"));
      await new Promise(resolve => setTimeout(resolve, 0));
    });
    expect(sendNowSessionQueuedTurn).not.toHaveBeenCalled();
    expect(queryClient.getQueryData<SessionDetail>(queryKeys.session("session-1"))?.queuedTurns?.[0]?.status).toBe("paused");
  });

  it("allows clearing queue text when the persisted row still has an attachment", async () => {
    const { mutations } = createMutations();
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), {
      id: "session-1", queuedTurns: [{ id: "q-1", position: 1, status: "paused", content: "保留图片", attachments: [{ artifactId: "image-1" }] }],
    } as SessionDetail);
    await mount({ busy: true, draft: "", queues: { "session-1": [{ id: "q-1", text: "保留图片", attachmentCount: 1 }] }, mutations, queryClient });
    await act(async () => { container?.querySelector<HTMLButtonElement>('[data-testid="clear-q1-text"]')?.click(); });
    expect(updateSessionQueuedTurn).toHaveBeenCalledWith("session-1", "q-1", { content: "" });
  });

  it("pauses and resumes queued turns through the server status patch", async () => {
    const { mutations } = createMutations();
    await mount({
      busy: true,
      draft: "",
      queues: {
        "session-1": [{ id: "q-1", text: "第一条", status: "queued" }],
      },
      mutations,
    });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="pause-queue"]')?.click();
    });
    expect(updateSessionQueuedTurn).toHaveBeenCalledWith("session-1", "q-1", { status: "paused" });

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="resume-queue"]')?.click();
    });
    expect(updateSessionQueuedTurn).toHaveBeenCalledWith("session-1", "q-1", { status: "queued" });
  });

  it("no longer flushes the queue locally when the turn ends", async () => {
    const { mutations, submitTurn } = createMutations();
    await mount({
      busy: true,
      draft: "",
      queues: {
        "session-1": [{ id: "q-1", text: "先不要改测试" }],
      },
      mutations,
    });

    await act(async () => {
      root?.render(
        <Harness
          busy={false}
          draft=""
          queues={{ "session-1": [{ id: "q-1", text: "先不要改测试" }] }}
          mutations={mutations}
        />,
      );
    });
    await act(async () => {
      await Promise.resolve();
    });

    expect(submitTurn).not.toHaveBeenCalled();
  });

  it("projects a queued acceptance into the follow-up queue instead of pretending sent", async () => {
    let resolveQueueFetch: ((rows: SessionQueuedTurn[]) => void) | undefined;
    vi.mocked(listSessionQueuedTurns).mockImplementation(
      () =>
        new Promise<SessionQueuedTurn[]>((resolve) => {
          resolveQueueFetch = resolve;
        }),
    );
    vi.mocked(submitSessionMessage).mockResolvedValue({
      accepted: true,
      sessionId: "session-1",
      turnId: "",
      clientSubmissionId: "sub-queued-1",
      status: "queued",
      acceptedAt: "2026-09-25T12:00:00Z",
      queued: true,
      queuedTurnId: "qt-1",
      queuePosition: 1,
      queuedAt: "2026-09-25T12:00:00Z",
    } as SessionTurnAcceptedResponse);

    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    queryClient.setQueryData<SessionDetail>(queryKeys.session("session-1"), {
      id: "session-1",
      activeTurnId: "turn-session-1",
      queuedTurns: [],
    } as SessionDetail);
    await mountNode(
      <QueryClientProvider client={queryClient}>
        <QueuedSubmitHarness queryClient={queryClient} />
      </QueryClientProvider>,
    );

    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="submit-queued"]')?.click();
      await new Promise((resolve) => setTimeout(resolve, 0));
    });

    // The queue row is painted from the response's queue facts while the
    // authoritative refetch is still in flight, and the detail is NOT marked
    // running/sent.
    expect(submitSessionMessage).toHaveBeenCalledWith(
      "session-1",
      expect.objectContaining({ queueIfBusy: true, clientSubmissionId: "sub-queued-1" }),
    );
    expect(JSON.parse(
      container?.querySelector<HTMLOutputElement>('[data-testid="queued-submit-queue"]')?.textContent ?? "[]",
    ) as string[]).toEqual(["qt-1"]);
    expect(
      container?.querySelector<HTMLOutputElement>('[data-testid="queued-submit-status"]')?.textContent,
    ).toBe("");

    // The authoritative rebase keeps the row (server truth wins on content).
    await act(async () => {
      resolveQueueFetch?.([
        { id: "qt-1", position: 1, status: "queued", content: "排队消息内容", createdAt: "2026-09-25T12:00:00Z" },
      ]);
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
    expect(JSON.parse(
      container?.querySelector<HTMLOutputElement>('[data-testid="queued-submit-queue"]')?.textContent ?? "[]",
    ) as string[]).toEqual(["qt-1"]);
  });

  it("surfaces a hint once a queued turn waits beyond the threshold", async () => {
    const { mutations } = createMutations();
    let errors: Record<string, string> = {};
    const staleCreatedAt = new Date(Date.now() - 120_000).toISOString();
    await mount({
      busy: true,
      draft: "",
      queues: {},
      mutations,
      detailQueuedTurns: [
        { id: "qt-stuck", position: 1, status: "queued", content: "卡住的排队消息", createdAt: staleCreatedAt },
      ],
      onErrors: (next) => {
        errors = next;
      },
    });

    expect(queuedTurnsWaitingBeyondMs(
      [{ id: "qt-stuck", position: 1, status: "queued", content: "x", createdAt: staleCreatedAt }],
      Date.now(),
    )).toHaveLength(1);
    expect(errors["session-1"]).toContain("排队");
    expect(errors["session-1"]).toContain("120 秒");
  });

  it("does not surface the stuck hint for a fresh queued row", async () => {
    const { mutations } = createMutations();
    let errors: Record<string, string> = {};
    await mount({
      busy: true,
      draft: "",
      queues: {},
      mutations,
      detailQueuedTurns: [
        {
          id: "qt-fresh",
          position: 1,
          status: "queued",
          content: "刚排队的消息",
          createdAt: new Date(Date.now() - 5_000).toISOString(),
        },
      ],
      onErrors: (next) => {
        errors = next;
      },
    });

    expect(errors["session-1"] ?? "").toBe("");
  });

  it("starts the waiting clock again when an old paused row is resumed", async () => {
    const { mutations } = createMutations();
    let errors: Record<string, string> = {};
    const row: SessionQueuedTurn = {
      id: "qt-resumed", position: 1, status: "queued", content: "恢复的消息",
      createdAt: new Date(Date.now() - 600_000).toISOString(),
      updatedAt: new Date(Date.now() - 5_000).toISOString(),
    };
    await mount({ busy: true, draft: "", queues: {}, mutations, detailQueuedTurns: [row], onErrors: next => { errors = next; } });
    expect(queuedTurnsWaitingBeyondMs([row], Date.now())).toEqual([]);
    expect(errors["session-1"] ?? "").toBe("");
  });

  it("clears its timeout warning once the queued row starts or settles", async () => {
    const { mutations } = createMutations();
    let errors: Record<string, string> = {};
    const props: HarnessProps = {
      busy: true, draft: "", queues: {}, mutations,
      detailQueuedTurns: [{ id: "qt-stale", position: 1, status: "queued", content: "旧消息", createdAt: new Date(Date.now() - 120_000).toISOString() }],
      onErrors: next => { errors = next; },
    };
    await mount(props);
    expect(errors["session-1"]).toContain("120 秒");
    await act(async () => { root?.render(<Harness {...props} detailQueuedTurns={[]} />); });
    expect(errors["session-1"] ?? "").toBe("");
  });

  it("reports the latest queued wait and preserves a newer editing error", async () => {
    const { mutations } = createMutations();
    let errors: Record<string, string> = {};
    const props: HarnessProps = {
      busy: true, draft: "", queues: {}, mutations,
      detailQueuedTurns: [{ id: "q-1", position: 1, status: "queued", content: "消息", createdAt: new Date(Date.now() - 600_000).toISOString(), updatedAt: new Date(Date.now() - 120_000).toISOString() }],
      onErrors: next => { errors = next; },
    };
    await mount(props);
    expect(errors["session-1"]).toContain("120 秒");
    vi.mocked(updateSessionQueuedTurn).mockRejectedValueOnce(new Error("新的编辑错误"));
    await act(async () => {
      container?.querySelector<HTMLButtonElement>('[data-testid="update-queue"]')?.click();
      await new Promise(resolve => setTimeout(resolve, 0));
    });
    expect(errors["session-1"]).toBe("新的编辑错误");
    await act(async () => { root?.render(<Harness {...props} detailQueuedTurns={[]} />); });
    expect(errors["session-1"]).toBe("新的编辑错误");
  });
});
