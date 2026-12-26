import { useMutation, type QueryClient, type UseMutationResult } from "@tanstack/react-query";
import { clearLiveComposerDraft, clearLiveComposerDraftIfEquals, readLiveComposerDraft, writeLiveComposerDraft } from "./composerLiveDraft";
import {
  clearRegisteredComposerDraft,
  restoreRegisteredComposerDraft,
} from "../../components/conversation/composerDraftStore";
import {
  useRef,
  type Dispatch,
  type SetStateAction,
} from "react";

import {
  editResubmitSessionMessage,
  listSessionQueuedTurns,
  regenerateSessionMessage,
  stopSessionTurn,
  submitSessionGuidance,
  submitSessionMessage,
  switchSessionHead,
} from "../../api/chat";
import type { SessionContinuationExpectation } from "../../api/chat";
import { submitVirtualHumanConversationMessage } from "../../api/virtualHumanLife";
import { queryKeys } from "../../api/queryKeys";
import type {
  ConversationAttachment,
  SessionDetail,
  SessionGuidanceMode,
  SessionModelSelection,
  SessionQueuedTurn,
  SessionReferenceAttachment,
  SessionTurnAcceptedResponse,
  UserConversationMessage,
} from "../../api/types";
import type { TranslationKey } from "../../i18n/dictionary";
import {
  bindActiveTurnLayerToTurnId,
  createOptimisticActiveTurnLayer,
  settleActiveTurnLayerFromDetail,
  setActiveTurnLayerForSession,
  type ActiveTurnLayerState,
} from "../chatActiveTurnLayer";
import type { ActiveTurnLayersStore } from "./activeTurnLayersStore";
import {
  applyOptimisticEditResubmit,
  applyOptimisticRegenerate,
  clearSessionDetailStopping,
  createLocalStopRequestTime,
  markSessionDetailRunning,
  markSessionDetailStopping,
  markSessionSummaryRunning,
  type OptimisticUserMessageInput,
} from "../chatSessionState";
import { updateSessionSummaryCaches } from "../chatSessionIndexQuery";
import type { ChatEditTarget } from "../chatComposerState";
import type { createChatWorkspaceCache } from "../chatWorkspaceCache";
import {
  chatStreamPerformanceNowMs,
  describeChatSubmitError,
} from "./chatCodingRouteViewModel";
import {
  clearSessionImageAttachments,
  clearSessionReferenceAttachments,
  encodeUtf8Base64,
  optimisticTurnIdForSubmission,
  restoreSubmittedDraftIfComposerStillEmpty,
  type ComposerAttachmentUploadOutcome,
  type ComposerImageAttachment,
} from "./chatComposerSubmitModel";
import { loadTurnStatusTailConfig } from "./turnStatusTailModel";
import {
  beginSessionDraftRecoveryGuard,
  isSessionDraftRecoveryCurrent,
  releaseSessionDraftRecoveryGuard,
  removeStoredSessionDraft,
  scheduleSessionDraftRecoverySave,
  type SessionDraftRecoveryGuard,
} from "./chatDraftPersistence";
import { appendStoredPromptHistoryEntry } from "../../components/conversation/conversationPromptHistory";
import { postSubmitTelemetry } from "./chatSubmitTelemetry";
import { guidanceDeliveryAccepted, guidanceReceiptMatchesOwner } from "./useComposerFollowupQueue";
import {
  exactAcceptedSubmitTurnId,
  exactSubmitTurnId,
  findSubmitAcceptanceEvidence,
  isCurrentRunningSessionTurn,
  readbackSubmitAcceptance,
  readSubmissionDetail,
  reconcileAcceptedSubmitActiveTurnLayer,
  submitAcknowledgementOwnsLayer,
  useAcceptedSubmitProjectionReadback,
} from "./chatSubmitAcceptanceReadback";
import { removeOptimisticGuidanceMessage, removeOptimisticGuidancePaint, removeOptimisticUserMessagePaint } from "./chatSessionPaintCache";
import { acceptSessionSubmit, beginSessionSubmit, removeSessionSubmitPaint, sameSubmittedReferenceSnapshot } from "./sessionSubmitProjection";
import { startUserAction, type UserActionTracker } from "../../app/userActionTelemetry";
import { isEditAcknowledged, rollbackEditResubmit } from "./chatEditResubmitState";
import {
  resolveStopOptimisticTarget,
  cancelCongestedQueriesForSessionStop,
  stopTargetWasSuperseded,
  type StopTurnOptimisticContext,
} from "./chatStopTurnModel";

export { exactSubmitTurnId, isCurrentRunningSessionTurn };

type ChatWorkspaceCache = ReturnType<typeof createChatWorkspaceCache>;

/**
 * Intentional optimistic-row removals must bypass the session detail query's
 * ``structuralSharing``. React Query runs ``query.options.structuralSharing``
 * on every data write (``Query.setData``, manual ``setQueryData`` included),
 * and the workbench registers its windowed UNION merge there
 * (``sessionDetailStructuralSharing``), so a removal updater is undone before
 * it lands: the merge resurrects the optimistic row from the previous data and
 * the row sticks on the timeline forever (multi-file upload allSettled blocked
 * batch residue). Updates survive that merge (same-id messages: later write
 * wins; top-level fields favor ``next``) — only message-array removals die.
 * Write through ``query.setState`` (which skips ``replaceData``) so removals
 * get replace semantics while every other write keeps merge semantics.
 */
export function removeOptimisticUserMessageFromCache(
  queryClient: QueryClient,
  sessionId: string,
  input: OptimisticUserMessageInput,
): void {
  removeOptimisticUserMessagePaint(sessionId, input);
  removeSessionSubmitPaint(queryClient, queryKeys.session(sessionId), input);
}

function guidanceReceipt(detail: SessionDetail | undefined, sessionId: string, identity: string): SessionDetail | undefined {
  if (detail?.id !== sessionId || detail.guidanceDelivery === "dropped") return;
  const message = detail.messages?.find(({ role, metadata, id }) => (
    role === "user" && metadata?.clientSubmissionId === identity
    && !metadata.optimistic && !metadata.optimisticUserMessage && !id.startsWith("optimistic-guidance-")
    && (metadata.kind === "user_guidance" || metadata.kind === "user_interrupt_guidance")
  ));
  if (message) {
    return { ...detail, guidanceDelivery: message.metadata?.kind === "user_interrupt_guidance" ? "interrupt" : "guide" };
  }
  if (detail.queuedTurns?.some(row => row.clientSubmissionId === identity
    && (!row.kind || row.kind === "user") && row.status !== "dropped")) {
    return { ...detail, guidanceDelivery: "queue" };
  }
}

function removeOptimisticGuidanceFromCache(queryClient: QueryClient, sessionId: string, messageId: string | undefined) {
  if (!messageId) return;
  removeOptimisticGuidancePaint(sessionId, messageId);
  const query = queryClient.getQueryCache().find<SessionDetail>({ queryKey: queryKeys.session(sessionId), exact: true });
  const current = query?.state.data;
  if (!query || !current) return;
  const next = removeOptimisticGuidanceMessage(current, messageId);
  if (next !== current) query.setState({ data: next, dataUpdatedAt: Date.now() });
}

export function restoreSubmittedDraftAfterFailure(
  setSessionDrafts: Dispatch<SetStateAction<Record<string, string>>>,
  sessionId: string,
  content: string,
  recoveryGuard: SessionDraftRecoveryGuard | null | undefined,
) {
  // Persistence is a side effect and must stay outside React's replayable
  // functional updater. The guard rejects late failures after newer input.
  if (recoveryGuard && !scheduleSessionDraftRecoverySave(recoveryGuard, content)) {
    return;
  }
  // Restore only into a composer that is still empty. Text typed while the
  // request was in flight is newer than the failed submission and must win.
  const liveDraft = readLiveComposerDraft(sessionId);
  if (liveDraft === null || liveDraft === "") {
    writeLiveComposerDraft(sessionId, content);
  }
  // The composer island owns the visible text and was cleared when the
  // submit started, so the failure has to put it back there as well.
  restoreRegisteredComposerDraft(sessionId, content);
  setSessionDrafts((current) => restoreSubmittedDraftIfComposerStillEmpty(current, sessionId, content));
}

function clearSubmittedReferenceSnapshot(
  current: Record<string, SessionReferenceAttachment[]>,
  sessionId: string,
  submittedReferences: readonly SessionReferenceAttachment[],
): Record<string, SessionReferenceAttachment[]> {
  if (!submittedReferences.length) {
    return current;
  }
  const existing = current[sessionId] ?? [];
  const remaining = existing.filter((reference) =>
    !submittedReferences.some((submitted) => sameSubmittedReferenceSnapshot(reference, submitted)),
  );
  if (remaining.length === existing.length) {
    return current;
  }
  if (!remaining.length) {
    return clearSessionReferenceAttachments(current, sessionId);
  }
  return { ...current, [sessionId]: remaining };
}

export type SubmitTurnVariables = {
  sessionId: string;
  clientSubmissionId: string;
  content: string;
  continuation?: SessionContinuationExpectation;
  draftRecoveryGuard?: SessionDraftRecoveryGuard | null;
  mentalModelEnabled: boolean;
  runtimeStatusEnabled: boolean;
  turnStatusTail?: ReturnType<typeof loadTurnStatusTailConfig>;
  attachmentIds?: string[];
  attachments?: ConversationAttachment[];
  composerAttachments?: ComposerImageAttachment[];
  restoreAttachmentsAfterFailure?: () => void;
  releaseComposerAttachmentOwners?: () => void;
  references?: SessionReferenceAttachment[];
  requestStartedAtMs: number;
  queuedBehindActiveTurn?: boolean;
  /** Set only when an error readback confirms this submission is the current running turn. */
  recoveredAcceptedTurnId?: string;
  /** One-shot per-turn model override; null/undefined follows the session default. */
  modelSelection?: SessionModelSelection | null;
};

type ChatSubmitAcceptedResponse = SessionTurnAcceptedResponse & {
  queued?: boolean;
  /** Server-assigned queue position: the authoritative slot this turn waits in.
   *  The backend emits queuePosition; a stale queueSequence name here silently
   *  dropped the fact and left the row to invent its own slot number. */
  queuePosition?: number;
  /** Server timestamp for when the turn entered the session queue. */
  queuedAt?: string;
  /** Active turn id this queued turn waits behind (observability only). */
  queuedBehindTurnId?: string;
};

type ComposerAttachmentUploadFailure = Extract<ComposerAttachmentUploadOutcome, { status: "failed" }>;

export function isFailedUploadOutcome(outcome: ComposerAttachmentUploadOutcome): outcome is ComposerAttachmentUploadFailure {
  return outcome.status === "failed";
}

/**
 * A queued turn waiting this long without starting is surfaced to the user:
 * the drain depends on the running turn settling, so a stuck (ghost-running)
 * turn would otherwise leave the message queued forever with zero feedback
 * (defect ①).
 */
export const QUEUED_TURN_STUCK_HINT_MS = 90_000;
export const QUEUED_TURN_STUCK_CHECK_INTERVAL_MS = 15_000;

export function queuedTurnWaitingSinceMs(row: SessionQueuedTurn): number {
  const createdAt = Date.parse(String(row.createdAt || ""));
  const updatedAt = Date.parse(String(row.updatedAt || ""));
  // Resuming or editing re-queues the row. Time deliberately held in a pause
  // does not indicate a stalled drain; old rows still fall back to creation.
  return Number.isFinite(updatedAt) ? Math.max(Number.isFinite(createdAt) ? createdAt : updatedAt, updatedAt) : createdAt;
}

/** Queued rows that have waited beyond ``thresholdMs`` and are still waiting. */
export function queuedTurnsWaitingBeyondMs(
  rows: SessionQueuedTurn[] | undefined,
  nowMs: number,
  thresholdMs: number = QUEUED_TURN_STUCK_HINT_MS,
): SessionQueuedTurn[] {
  const list = Array.isArray(rows) ? rows : [];
  return list.filter((row) => {
    if (String(row.status || "queued") !== "queued") {
      return false;
    }
    const waitingSinceMs = queuedTurnWaitingSinceMs(row);
    if (!Number.isFinite(waitingSinceMs)) {
      return false;
    }
    return nowMs - waitingSinceMs >= thresholdMs;
  });
}

type ChatSubmitMutationContext = {
  telemetry: UserActionTracker;
};

type QueuedTurnWithdrawSnapshot = {
  row: SessionQueuedTurn;
  index: number;
};

/**
 * Rollback for an optimistically withdrawn queued turn: re-insert the row at
 * its pre-intent slot into the CURRENT rows instead of wholesale-restoring the
 * snapshot, so authoritative rows that landed while the DELETE was in flight
 * (a reorder, pause or steer rebase) are not clobbered. Mirrors
 * restoreOptimisticallyArchivedAgent in useChatAgentArchiveQueue.
 */
export function restoreQueuedTurnIntoRows(rows: SessionQueuedTurn[], snapshot: QueuedTurnWithdrawSnapshot): SessionQueuedTurn[] {
  if (rows.some((row) => row.id === snapshot.row.id)) {
    return rows;
  }
  const next = [...rows];
  next.splice(Math.max(0, Math.min(snapshot.index, next.length)), 0, snapshot.row);
  return next;
}

/**
 * Rollback for an optimistically reordered queue: recover the pre-drag order
 * while keeping current membership — rows authoritative state removed while
 * the PATCH was in flight stay removed, and rows added in the meantime stay
 * (at the tail).
 */
export function restoreQueuedTurnOrder(previousRows: SessionQueuedTurn[], currentRows: SessionQueuedTurn[]): SessionQueuedTurn[] {
  const previousIds = new Set(previousRows.map((row) => row.id));
  const appended = currentRows.filter((row) => !previousIds.has(row.id));
  const restored = previousRows.filter((row) => currentRows.some((current) => current.id === row.id));
  if (
    !appended.length
    && restored.length === currentRows.length
    && restored.every((row, index) => currentRows[index]?.id === row.id)
  ) {
    return currentRows;
  }
  return [...restored, ...appended];
}

export type EditResubmitVariables = {
  sessionId: string;
  messageId: string;
  baseMessageId?: string;
  clientSubmissionId: string;
  content: string;
  mentalModelEnabled: boolean;
  runtimeStatusEnabled: boolean;
  turnStatusTail?: ReturnType<typeof loadTurnStatusTailConfig>;
  attachmentIds?: string[];
  /** Set only when an error readback confirms this edit is the current running turn. */
  recoveredAcceptedTurnId?: string;
};

/**
 * The edit-resubmit API rebuilds the target message's attachments from the
 * submitted ids alone, so the original artifacts must ride along with any new
 * composer uploads; a text-only edit would otherwise silently strip them.
 * Artifact ids resolve server-side against the session ledger metadata, so the
 * already-stored originals reattach without a re-upload.
 */
export function resolveEditCarryOverAttachmentIds(
  detail: SessionDetail | undefined,
  messageId: string,
): string[] {
  if (!detail) {
    return [];
  }
  const normalizedMessageId = String(messageId || "").trim();
  if (!normalizedMessageId) {
    return [];
  }
  const target = (detail.messages ?? []).find(
    (message) => String(message.id || "").trim() === normalizedMessageId,
  );
  if (!target || target.role !== "user") {
    return [];
  }
  const ids: string[] = [];
  const seen = new Set<string>();
  for (const attachment of target.attachments ?? []) {
    const artifactId = String(attachment.artifactId || "").trim();
    if (!artifactId || seen.has(artifactId)) {
      continue;
    }
    seen.add(artifactId);
    ids.push(artifactId);
  }
  return ids;
}

export type RegenerateVariables = {
  sessionId: string;
  messageId: string;
  baseMessageId?: string;
  clientSubmissionId: string;
  content: string;
  mentalModelEnabled: boolean;
  runtimeStatusEnabled: boolean;
  turnStatusTail?: ReturnType<typeof loadTurnStatusTailConfig>;
  recoveredAcceptedTurnId?: string;
};

export type SwitchHeadVariables = {
  sessionId: string;
  nodeId: string;
};

export type StopTurnVariables = {
  sessionId: string;
  turnId: string;
  deferredStop?: StopTurnOptimisticContext;
};

export type SessionGuidanceVariables = {
  sessionId: string;
  content: string;
  mode: SessionGuidanceMode;
  steeredQueuedTurnId?: string;
  attachmentIds?: string[];
  references?: SessionReferenceAttachment[];
  clientSubmissionId?: string;
  draftRecoveryGuard?: SessionDraftRecoveryGuard | null;
  composerAttachments?: ComposerImageAttachment[];
  releaseComposerAttachmentOwners?: () => void;
};

export type ChatComposerTurnMutations = {
  submitTurnMutation: UseMutationResult<ChatSubmitAcceptedResponse, Error, SubmitTurnVariables, unknown>;
  editResubmitMutation: UseMutationResult<SessionDetail, Error, EditResubmitVariables, unknown>;
  regenerateMutation: UseMutationResult<SessionDetail, Error, RegenerateVariables, unknown>;
  switchHeadMutation: UseMutationResult<SessionDetail, Error, SwitchHeadVariables, unknown>;
  stopTurnMutation: UseMutationResult<SessionDetail | null, Error, StopTurnVariables, unknown>;
  sessionGuidanceMutation: UseMutationResult<SessionDetail, Error, SessionGuidanceVariables, unknown>;
};

export type UseChatComposerTurnMutationsOptions = {
  queryClient: QueryClient;
  chatWorkspaceCache: ChatWorkspaceCache;
  activeSessionId?: string;
  activeTurnLayersStore?: Pick<ActiveTurnLayersStore, "getSnapshot" | "subscribe">;
  t: (key: TranslationKey) => string;
  describeError: (error: unknown, fallback: string) => string;
  syncSessionDetail: (detail: SessionDetail) => void;
  setActiveTurnLayersBySession: Dispatch<SetStateAction<Record<string, ActiveTurnLayerState>>>;
  setSessionDrafts: Dispatch<SetStateAction<Record<string, string>>>;
  setSessionComposerErrors: Dispatch<SetStateAction<Record<string, string>>>;
  setSessionImageAttachments: Dispatch<SetStateAction<Record<string, ComposerImageAttachment[]>>>;
  setSessionReferenceAttachments: Dispatch<SetStateAction<Record<string, SessionReferenceAttachment[]>>>;
  setSessionEditTargets: Dispatch<SetStateAction<Record<string, ChatEditTarget>>>;
  companionAgentId?: string;
};

/**
 * Direct-session turn mutations only (submit / edit-resubmit / stop / guidance).
 * Call early in ChatCodingRoute; does not open session streams.
 */
export function useChatComposerTurnMutations({
  queryClient,
  chatWorkspaceCache,
  activeSessionId,
  activeTurnLayersStore,
  t,
  describeError,
  syncSessionDetail,
  setActiveTurnLayersBySession,
  setSessionDrafts,
  setSessionComposerErrors,
  setSessionImageAttachments,
  setSessionReferenceAttachments,
  setSessionEditTargets,
  companionAgentId,
}: UseChatComposerTurnMutationsOptions): ChatComposerTurnMutations {
  const latestRegenerateSubmissionBySession = useRef(new Map<string, string>());
  const latestEditSubmissionBySession = useRef(new Map<string, string>());
  const scheduleAcceptedSubmitReadback = useAcceptedSubmitProjectionReadback({
    queryClient,
    activeSessionId,
    activeTurnLayersStore,
    companionAgentId,
    syncSessionDetail,
    setActiveTurnLayersBySession,
  });

  const submitTurnMutation = useMutation<
    ChatSubmitAcceptedResponse,
    Error,
    SubmitTurnVariables,
    ChatSubmitMutationContext
  >({
    // The backend is local: navigator.onLine must not silently retain a
    // submit for later reconnect. Attempt now so transport failure follows
    // the existing optimistic rollback and draft recovery path.
    networkMode: "always",
    mutationFn: async (
      {
        sessionId,
        clientSubmissionId,
        content,
        mentalModelEnabled,
        runtimeStatusEnabled,
        turnStatusTail,
        attachmentIds,
        references,
        queuedBehindActiveTurn,
        modelSelection,
        continuation,
      }: SubmitTurnVariables,
    ) => {
      const resolvedTail = turnStatusTail ?? loadTurnStatusTailConfig(sessionId);
      postSubmitTelemetry(
        "browser.chat_submit.request_started",
        "Direct chat submit request started.",
        sessionId,
        {
          content,
          attachmentCount: attachmentIds?.length ?? 0,
          referenceCount: references?.length ?? 0,
          mentalModelEnabled,
          runtimeStatusEnabled,
          clientSubmissionId,
        },
      );
      const payload = {
        content,
        clientSubmissionId,
        contentUtf8Base64: encodeUtf8Base64(content),
        attachmentIds: attachmentIds ?? [],
        references: references ?? [],
        mentalModelEnabled,
        runtimeStatusEnabled,
        turnStatusTail: resolvedTail,
        modelSelection: modelSelection ?? undefined,
      };
      if (companionAgentId) {
        return submitVirtualHumanConversationMessage(companionAgentId, sessionId, payload);
      }
      return submitSessionMessage(sessionId, {
        ...payload,
        queueIfBusy: Boolean(queuedBehindActiveTurn),
        ...(continuation ? { continuation } : {}),
      });
    },
    onMutate: async (variables) => {
      const telemetry = startUserAction("session_message_submit", {
        sessionId: variables.sessionId,
        clientSubmissionId: variables.clientSubmissionId,
        attachmentCount: variables.attachmentIds?.length ?? 0,
        referenceCount: variables.references?.length ?? 0,
      });
      postSubmitTelemetry(
        "browser.chat_submit.mutate_called",
        "Direct chat submit mutation started.",
        variables.sessionId,
        {
          content: variables.content,
          attachmentCount: variables.attachmentIds?.length ?? 0,
          referenceCount: variables.references?.length ?? 0,
          mentalModelEnabled: variables.mentalModelEnabled,
          runtimeStatusEnabled: variables.runtimeStatusEnabled,
          clientSubmissionId: variables.clientSubmissionId,
        },
      );
      const createdAt = new Date().toISOString();
      if (!companionAgentId && !variables.queuedBehindActiveTurn) {
        setActiveTurnLayersBySession((current) =>
          setActiveTurnLayerForSession(
            current,
            variables.sessionId,
            createOptimisticActiveTurnLayer({
              sessionId: variables.sessionId,
              turnId: optimisticTurnIdForSubmission("submit", variables.sessionId, createdAt),
              accepted: false,
              clientSubmissionId: variables.clientSubmissionId,
              updatedAt: createdAt,
            }),
          )
        );
      }
      queryClient.setQueryData<SessionDetail>(queryKeys.session(variables.sessionId), (detailState) =>
        beginSessionSubmit(detailState, variables, variables.queuedBehindActiveTurn),
      );
      updateSessionSummaryCaches(queryClient, (sessions) =>
        markSessionSummaryRunning(sessions, variables.sessionId),
      );
      if (typeof window !== "undefined" && typeof window.requestAnimationFrame === "function") {
        window.requestAnimationFrame(() => {
          postSubmitTelemetry(
            "browser.chat_submit.optimistic_painted",
            "Optimistic user and Agent rows reached the next browser paint.",
            variables.sessionId,
            {
              clientSubmissionId: variables.clientSubmissionId,
              submitToOptimisticPaintMs: Math.max(
                0,
                Math.round(chatStreamPerformanceNowMs() - variables.requestStartedAtMs),
              ),
              activeStatusSource: "optimistic_submit",
            },
          );
        });
      }
      return { telemetry };
    },
    onSuccess: (acceptedTurn, variables, context) => {
      releaseSessionDraftRecoveryGuard(variables.draftRecoveryGuard);
      variables.releaseComposerAttachmentOwners?.();
      context?.telemetry?.succeeded({
        sessionId: variables.sessionId,
        clientSubmissionId: variables.clientSubmissionId,
        turnId: acceptedTurn.turnId,
        durationMs: Math.max(0, Math.round(chatStreamPerformanceNowMs() - variables.requestStartedAtMs)),
      });
      postSubmitTelemetry(
        "browser.chat_submit.accepted",
        "Direct chat submit was accepted by the backend.",
        variables.sessionId,
        {
          content: variables.content,
          attachmentCount: variables.attachmentIds?.length ?? 0,
          referenceCount: variables.references?.length ?? 0,
          mentalModelEnabled: variables.mentalModelEnabled,
          clientSubmissionId: variables.clientSubmissionId,
          turnId: acceptedTurn.turnId,
          acceptedAt: acceptedTurn.acceptedAt,
          durationMs: Math.max(0, chatStreamPerformanceNowMs() - variables.requestStartedAtMs),
        },
      );
      setSessionComposerErrors((current) => ({
        ...current,
        [variables.sessionId]: "",
      }));
      setSessionImageAttachments((current) => {
        if (!variables.composerAttachments) return clearSessionImageAttachments(current, variables.sessionId);
        const submittedIds = new Set(variables.composerAttachments.map((attachment) => attachment.id));
        return { ...current, [variables.sessionId]: (current[variables.sessionId] ?? []).filter((attachment) => !submittedIds.has(attachment.id)) };
      });
      setSessionReferenceAttachments((current) => companionAgentId
        ? clearSessionReferenceAttachments(current, variables.sessionId)
        : clearSubmittedReferenceSnapshot(current, variables.sessionId, variables.references ?? []));
      // Backend accepted the turn: the sent prompt becomes ArrowUp-recallable.
      appendStoredPromptHistoryEntry(variables.content);
      const responseTurnId = String(acceptedTurn.turnId || "").trim();
      // A queued acceptance must be projected as "queued", never as
      // "sent/running": the turn did not start, it joined the session queue.
      const isQueuedAcceptance = Boolean(
        acceptedTurn.queued || String(acceptedTurn.queuedTurnId || "").trim(),
      );
      if (isQueuedAcceptance) {
        const queuedTurnId = String(acceptedTurn.queuedTurnId || "").trim();
        if (queuedTurnId) {
          // Optimistic queue projection: the row lands in the follow-up queue
          // bar immediately (from the response's queue facts); the
          // listSessionQueuedTurns rebase below refreshes the authoritative rows.
          //
          // A direct submit can still have painted an optimistic transcript row
          // when the client believed the turn was idle but the backend queued it
          // instead. The queue bar owns the message from that point on, so drop
          // the paint that would otherwise render the same text twice.
          removeOptimisticUserMessageFromCache(queryClient, variables.sessionId, variables);
          const queuedAt = acceptedTurn.queuedAt || acceptedTurn.acceptedAt || new Date().toISOString();
          queryClient.setQueryData<SessionDetail>(queryKeys.session(variables.sessionId), detailState =>
            acceptSessionSubmit(detailState, variables, { ...acceptedTurn, queuedAt }));
        }
      } else {
        const currentDetail = queryClient.getQueryData<SessionDetail>(queryKeys.session(variables.sessionId));
        const acceptedTurnId = responseTurnId
          || exactSubmitTurnId(currentDetail, variables.clientSubmissionId);
        queryClient.setQueryData<SessionDetail>(queryKeys.session(variables.sessionId), (detailState) => {
          const acceptedDetail = acceptSessionSubmit(detailState, variables, { turnId: acceptedTurnId });
          const activeLayer = companionAgentId ? undefined : activeTurnLayersStore?.getSnapshot()[variables.sessionId];
          if (activeLayer) {
            const ownsLayer = submitAcknowledgementOwnsLayer(activeLayer, variables.clientSubmissionId, acceptedTurnId);
            // SSE can advance the live layer before the detail snapshot catches up.
            if (!ownsLayer || activeLayer.status === "completed" || activeLayer.status === "failed") return acceptedDetail;
          }
          if (!isCurrentRunningSessionTurn(
            acceptedDetail, variables.sessionId, acceptedTurnId, companionAgentId ? undefined : variables.clientSubmissionId,
          )) {
            return acceptedDetail;
          }
          const ownedDetail = markSessionDetailRunning(acceptedDetail);
          if (!ownedDetail) return ownedDetail;
          return {
            ...ownedDetail,
            activeTurnId: acceptedTurnId,
            currentPhase: acceptedDetail?.stopRequested ? acceptedDetail.currentPhase : ownedDetail.currentPhase,
          };
        });
      }
      const acceptedDetail = queryClient.getQueryData<SessionDetail>(queryKeys.session(variables.sessionId));
      const acceptedTurnId = responseTurnId
        || exactSubmitTurnId(acceptedDetail, variables.clientSubmissionId);
      setActiveTurnLayersBySession((current) => reconcileAcceptedSubmitActiveTurnLayer(current, {
        sessionId: variables.sessionId,
        clientSubmissionId: variables.clientSubmissionId,
        turnId: acceptedTurnId,
        queued: isQueuedAcceptance,
        detail: acceptedDetail,
        updatedAt: acceptedTurn.acceptedAt,
      }));
      if (!isQueuedAcceptance) {
        scheduleAcceptedSubmitReadback(variables.sessionId, variables.clientSubmissionId, acceptedTurnId);
      }
      // The optimistic detail/index updates above already expose the accepted turn.
      // SSE owns authoritative reconciliation when available; the existing polling
      // fallback does the same without competing with the first model request.
      if (acceptedTurn.queuedTurnId) {
        void listSessionQueuedTurns(variables.sessionId)
          .then((rows) => {
            queryClient.setQueryData<SessionDetail>(queryKeys.session(variables.sessionId), (detailState) =>
              detailState ? { ...detailState, queuedTurns: rows } : detailState,
            );
          })
          .catch(() => undefined);
      }
    },
    onError: async (error, variables, context) => {
      // The Companion mutation targets the plugin mailbox; its acceptance
      // receipt is not represented by native Session detail or queued turns.
      // Keep the native readback/cache recovery limited to ordinary sessions.
      const readbackAcceptance = companionAgentId
        ? null
        : await readbackSubmitAcceptance(
          queryClient,
          variables.sessionId,
          variables.clientSubmissionId,
        );
      // SSE can confirm this exact ordinary-session submission while the
      // readback is pending. Recheck the newest cache after an unsuccessful
      // readback, including failures and cancellations, before restoring draft.
      const lateCacheEvidence = readbackAcceptance && !readbackAcceptance.evidence
        ? findSubmitAcceptanceEvidence(
          queryClient.getQueryData<SessionDetail>(queryKeys.session(variables.sessionId)),
          variables.clientSubmissionId,
        )
        : null;
      const acceptance = readbackAcceptance
        ? lateCacheEvidence
          ? { evidence: lateCacheEvidence, status: "cache_confirmed" as const }
          : readbackAcceptance
        : null;
      if (acceptance?.evidence) {
        releaseSessionDraftRecoveryGuard(variables.draftRecoveryGuard);
        variables.releaseComposerAttachmentOwners?.();
        if (acceptance.evidence === "canonical_message" || acceptance.evidence === "queued_turn") {
          removeOptimisticUserMessageFromCache(queryClient, variables.sessionId, variables);
        }
        setSessionComposerErrors((current) => ({
          ...current,
          [variables.sessionId]: "",
        }));
        setSessionImageAttachments((current) => {
          if (!variables.composerAttachments) return clearSessionImageAttachments(current, variables.sessionId);
          const submittedIds = new Set(variables.composerAttachments.map((attachment) => attachment.id));
          return {
            ...current,
            [variables.sessionId]: (current[variables.sessionId] ?? []).filter((attachment) => !submittedIds.has(attachment.id)),
          };
        });
        setSessionReferenceAttachments((current) =>
          clearSubmittedReferenceSnapshot(current, variables.sessionId, variables.references ?? []));
        const acceptedDetail = queryClient.getQueryData<SessionDetail>(queryKeys.session(variables.sessionId));
        const recoveredTurnId = exactAcceptedSubmitTurnId(
          acceptedDetail,
          variables.clientSubmissionId,
          acceptance.evidence,
        );
        if (isCurrentRunningSessionTurn(acceptedDetail, variables.sessionId, recoveredTurnId)) {
          variables.recoveredAcceptedTurnId = recoveredTurnId;
        }
        setActiveTurnLayersBySession((current) => {
          const layer = current[variables.sessionId];
          if (layer?.clientSubmissionId !== variables.clientSubmissionId) return current;
          if (acceptance.evidence === "queued_turn") {
            return setActiveTurnLayerForSession(current, variables.sessionId, undefined);
          }
          const rawTaskTurnId = acceptance.evidence === "active_task"
            ? String(acceptedDetail?.activeTask?.metadata?.turnId ?? acceptedDetail?.activeTask?.metadata?.turn_id ?? "").trim()
            : "";
          const turnId = exactSubmitTurnId(acceptedDetail, variables.clientSubmissionId) || rawTaskTurnId;
          const boundLayer = bindActiveTurnLayerToTurnId(layer, turnId);
          const unsettledLayer = settleActiveTurnLayerFromDetail(boundLayer, acceptedDetail);
          if (!unsettledLayer) {
            return setActiveTurnLayerForSession(current, variables.sessionId, undefined);
          }
          return setActiveTurnLayerForSession(current, variables.sessionId, {
            ...unsettledLayer,
            processStage: unsettledLayer.processStage === "sending"
              ? "user_submit"
              : unsettledLayer.processStage,
          });
        });
        appendStoredPromptHistoryEntry(variables.content);
        context?.telemetry?.succeeded({
          sessionId: variables.sessionId,
          clientSubmissionId: variables.clientSubmissionId,
          acceptanceEvidence: acceptance.evidence,
          confirmation: acceptance.status,
          requestReturnedError: true,
          durationMs: Math.max(0, Math.round(chatStreamPerformanceNowMs() - variables.requestStartedAtMs)),
        });
        postSubmitTelemetry(
          "browser.chat_submit.accepted_after_request_error",
          "The request reported an error after an exact accepted submission was confirmed.",
          variables.sessionId,
          {
            clientSubmissionId: variables.clientSubmissionId,
            durationMs: Math.max(0, chatStreamPerformanceNowMs() - variables.requestStartedAtMs),
            error,
          },
          "warning",
        );
        return;
      }
      context?.telemetry?.failed(error, {
        sessionId: variables.sessionId,
        clientSubmissionId: variables.clientSubmissionId,
        durationMs: Math.max(0, Math.round(chatStreamPerformanceNowMs() - variables.requestStartedAtMs)),
      });
      postSubmitTelemetry(
        "browser.chat_submit.request_failed",
        "Direct chat submit failed and backend acceptance could not be confirmed.",
        variables.sessionId,
        {
          content: variables.content,
          attachmentCount: variables.attachmentIds?.length ?? 0,
          referenceCount: variables.references?.length ?? 0,
          mentalModelEnabled: variables.mentalModelEnabled,
          clientSubmissionId: variables.clientSubmissionId,
          durationMs: Math.max(0, chatStreamPerformanceNowMs() - variables.requestStartedAtMs),
          ...(acceptance ? { acceptanceReadback: acceptance.status } : {}),
          error,
        },
        "error",
      );
      removeOptimisticUserMessageFromCache(queryClient, variables.sessionId, variables);
      variables.restoreAttachmentsAfterFailure?.();
      if (!variables.queuedBehindActiveTurn) {
        setActiveTurnLayersBySession((current) =>
          setActiveTurnLayerForSession(current, variables.sessionId, undefined)
        );
      }
      if (!variables.continuation) restoreSubmittedDraftAfterFailure(
        setSessionDrafts,
        variables.sessionId,
        variables.content,
        variables.draftRecoveryGuard,
      );
      setSessionComposerErrors((current) => ({
        ...current,
        // Classified human copy (e.g. 409 -> "a turn is already generating");
        // the raw error is reported through telemetry above, not the composer.
        [variables.sessionId]: describeChatSubmitError(error, t, t("submitFailed")),
      }));
      void chatWorkspaceCache.afterDirectTurnFailed(variables.sessionId);
    },
  });

  function finishAcceptedEdit(
    { sessionId, messageId, content, attachmentIds }: EditResubmitVariables,
    draftGuard: SessionDraftRecoveryGuard | null | undefined,
  ) {
    // Retiring the edit rebuilds the composer. Publish any newer keystrokes
    // before that happens, even if their debounced mirror has not run yet.
    const live = readLiveComposerDraft(sessionId);
    if (isSessionDraftRecoveryCurrent(draftGuard) && (live === null || live.trim() === content.trim())) {
      clearLiveComposerDraftIfEquals(sessionId, content);
      clearRegisteredComposerDraft(sessionId, content);
      setSessionDrafts((current) => ({ ...current, [sessionId]: "" }));
      removeStoredSessionDraft(sessionId);
    } else if (live !== null) {
      setSessionDrafts((current) => current[sessionId] === live ? current : { ...current, [sessionId]: live });
    }
    // An edit sends artifact IDs only. Later attachments and references
    // belong to the next draft, even if the earlier response arrives late.
    if (attachmentIds?.length) {
      setSessionImageAttachments((current) => {
        const images = current[sessionId] ?? [];
        const remaining = images.filter((image) => !image.artifactId || !attachmentIds.includes(image.artifactId));
        if (remaining.length === images.length) return current;
        return remaining.length ? { ...current, [sessionId]: remaining } : clearSessionImageAttachments(current, sessionId);
      });
    }
    setSessionEditTargets((current) => {
      if (current[sessionId]?.messageId !== messageId) return current;
      const { [sessionId]: _removed, ...remaining } = current;
      return remaining;
    });
  }

  const editResubmitMutation = useMutation({
    mutationKey: ["session_edit_resubmit"],
    mutationFn: async (
      {
        sessionId,
        messageId,
        baseMessageId,
        clientSubmissionId,
        content,
        mentalModelEnabled,
        runtimeStatusEnabled,
        turnStatusTail,
        attachmentIds,
      }: EditResubmitVariables,
    ) =>
      editResubmitSessionMessage(sessionId, {
        messageId,
        ...(baseMessageId ? { baseMessageId } : {}),
        clientSubmissionId,
        content,
        contentUtf8Base64: encodeUtf8Base64(content),
        attachmentIds: attachmentIds ?? [],
        mentalModelEnabled,
        runtimeStatusEnabled,
        turnStatusTail: turnStatusTail ?? loadTurnStatusTailConfig(sessionId),
      }),
    onMutate: async (variables) => {
      latestEditSubmissionBySession.current.set(variables.sessionId, variables.clientSubmissionId);
      const telemetry = startUserAction("session_edit_resubmit", {
        sessionId: variables.sessionId,
        messageId: variables.messageId,
        clientSubmissionId: variables.clientSubmissionId,
        contentLength: variables.content.length,
      });
      const sessionKey = queryKeys.session(variables.sessionId);
      await queryClient.cancelQueries({ queryKey: sessionKey, exact: true });
      const previousDetail = queryClient.getQueryData<SessionDetail>(sessionKey);
      const createdAt = new Date().toISOString();
      setActiveTurnLayersBySession((current) =>
        setActiveTurnLayerForSession(
          current,
          variables.sessionId,
          createOptimisticActiveTurnLayer({
            sessionId: variables.sessionId,
            turnId: optimisticTurnIdForSubmission("edit", variables.sessionId, createdAt),
            clientSubmissionId: variables.clientSubmissionId,
            updatedAt: createdAt,
          }),
        )
      );
      // Immediately hide the superseded tail; the edit marker blocks stale
      // detail/SSE/paint merges until the authoritative branch arrives.
      queryClient.setQueryData<SessionDetail>(sessionKey, (detailState) =>
        applyOptimisticEditResubmit(detailState, {
          messageId: variables.messageId,
          content: variables.content,
          clientSubmissionId: variables.clientSubmissionId,
        }),
      );
      updateSessionSummaryCaches(queryClient, (sessions) =>
        markSessionSummaryRunning(sessions, variables.sessionId),
      );
      return { previousDetail, telemetry, draftGuard: beginSessionDraftRecoveryGuard(variables.sessionId) };
    },
    onSuccess: (nextDetail, variables, context) => {
      if (latestEditSubmissionBySession.current.get(variables.sessionId) !== variables.clientSubmissionId) return;
      const currentDetail = queryClient.getQueryData<SessionDetail>(queryKeys.session(variables.sessionId));
      if (currentDetail?.editResubmitProtection
        && currentDetail.editResubmitProtection.clientSubmissionId !== variables.clientSubmissionId) return;
      context?.telemetry?.succeeded({
        sessionId: variables.sessionId,
        messageId: variables.messageId,
        turnId: exactSubmitTurnId(nextDetail, variables.clientSubmissionId),
      });
      setSessionComposerErrors((current) => ({
        ...current,
        [variables.sessionId]: "",
      }));
      finishAcceptedEdit(variables, context?.draftGuard);
      syncSessionDetail(nextDetail);
      // The HTTP response can arrive after SSE has already painted the
      // accepted turn.  Read the merged cache after sync instead of using the
      // response snapshot: a late running snapshot must not rebuild a fresh
      // layer over terminal/output that belongs to this submission.
      const syncedDetail = queryClient.getQueryData<SessionDetail>(queryKeys.session(variables.sessionId)) ?? nextDetail;
      const acceptedTurnId = exactSubmitTurnId(syncedDetail, variables.clientSubmissionId)
        || exactSubmitTurnId(nextDetail, variables.clientSubmissionId);
      reconcileResubmittedTurnLayer(variables, syncedDetail, acceptedTurnId);
      void chatWorkspaceCache.afterSessionChanged();
    },
    onError: async (error, variables, context) => {
      if (latestEditSubmissionBySession.current.get(variables.sessionId) !== variables.clientSubmissionId) return;
      const readback = await readbackSubmitAcceptance(queryClient, variables.sessionId, variables.clientSubmissionId);
      // SSE or a later edit can arrive while the bounded authority check runs.
      const currentDetail = queryClient.getQueryData<SessionDetail>(queryKeys.session(variables.sessionId));
      if (latestEditSubmissionBySession.current.get(variables.sessionId) !== variables.clientSubmissionId) return;
      const evidence = findSubmitAcceptanceEvidence(currentDetail, variables.clientSubmissionId) ?? readback.evidence;
      if (evidence) {
        const acceptedTurnId = exactAcceptedSubmitTurnId(currentDetail, variables.clientSubmissionId, evidence);
        if (isCurrentRunningSessionTurn(currentDetail, variables.sessionId, acceptedTurnId)) {
          variables.recoveredAcceptedTurnId = acceptedTurnId;
        }
        if (!currentDetail?.editResubmitProtection || currentDetail.editResubmitProtection.clientSubmissionId === variables.clientSubmissionId) {
          finishAcceptedEdit(variables, context?.draftGuard);
        }
        reconcileResubmittedTurnLayer(variables, currentDetail, acceptedTurnId);
        setSessionComposerErrors((current) => ({ ...current, [variables.sessionId]: "" }));
        context?.telemetry?.succeeded({
          sessionId: variables.sessionId,
          messageId: variables.messageId,
          turnId: acceptedTurnId,
          acceptanceReadback: readback.status,
        });
        void chatWorkspaceCache.afterSessionChanged();
        return;
      }
      const guard = currentDetail?.editResubmitProtection;
      if (isEditAcknowledged(currentDetail, variables.clientSubmissionId)
        || (guard && (guard.clientSubmissionId !== variables.clientSubmissionId || guard.phase === "accepted"))) return;
      context?.telemetry?.failed(error, {
        sessionId: variables.sessionId,
        messageId: variables.messageId,
      });
      const previousDetail = context && typeof context === "object" && "previousDetail" in context
        ? (context as { previousDetail?: SessionDetail }).previousDetail
        : undefined;
      if (previousDetail && guard) {
        queryClient.setQueryData<SessionDetail>(queryKeys.session(variables.sessionId), (current) =>
          rollbackEditResubmit(current, previousDetail, variables.clientSubmissionId));
      } else if (!currentDetail) {
        void queryClient.invalidateQueries({ queryKey: queryKeys.session(variables.sessionId), exact: true });
      }
      setActiveTurnLayersBySession((current) =>
        current[variables.sessionId]?.clientSubmissionId === variables.clientSubmissionId
          ? setActiveTurnLayerForSession(current, variables.sessionId, undefined)
          : current,
      );
      setSessionComposerErrors((current) => ({
        ...current,
        [variables.sessionId]: describeError(error, t("editResubmitFailed")),
      }));
      void chatWorkspaceCache.afterDirectTurnFailed(variables.sessionId);
    },
    onSettled: (_data, _error, _variables, context) => {
      releaseSessionDraftRecoveryGuard(context?.draftGuard);
    },
  });

  function reconcileResubmittedTurnLayer(
    variables: Pick<RegenerateVariables, "sessionId" | "clientSubmissionId">,
    acceptedDetail: SessionDetail | undefined,
    acceptedTurnId: string,
  ) {
    setActiveTurnLayersBySession((current) => {
      const layer = current[variables.sessionId];
      const ownsLayer = layer?.clientSubmissionId === variables.clientSubmissionId
        || Boolean(layer && acceptedTurnId && layer.turnId === acceptedTurnId);
      // A later submission or streamed turn must keep its own layer.
      if (layer && !ownsLayer) return current;
      if (layer && (layer.status === "completed" || layer.status === "failed" || layer.turnItems.length > 0)) {
        return current;
      }
      if (!isCurrentRunningSessionTurn(acceptedDetail, variables.sessionId, acceptedTurnId)) {
        return setActiveTurnLayerForSession(current, variables.sessionId, undefined);
      }
      return setActiveTurnLayerForSession(current, variables.sessionId,
        bindActiveTurnLayerToTurnId(layer, acceptedTurnId) ?? createOptimisticActiveTurnLayer({
          sessionId: variables.sessionId,
          turnId: acceptedTurnId,
          clientSubmissionId: variables.clientSubmissionId,
          updatedAt: acceptedDetail?.updatedAt,
          accepted: true,
        }));
    });
  }

  const regenerateMutation = useMutation({
    mutationKey: ["session_regenerate"],
    mutationFn: async (
      {
        sessionId,
        messageId,
        baseMessageId,
        clientSubmissionId,
        mentalModelEnabled,
        runtimeStatusEnabled,
        turnStatusTail,
      }: RegenerateVariables,
    ) =>
      regenerateSessionMessage(sessionId, {
        messageId,
        ...(baseMessageId ? { baseMessageId } : {}),
        clientSubmissionId,
        mentalModelEnabled,
        runtimeStatusEnabled,
        turnStatusTail: turnStatusTail ?? loadTurnStatusTailConfig(sessionId),
      }),
    onMutate: async (variables) => {
      latestRegenerateSubmissionBySession.current.set(variables.sessionId, variables.clientSubmissionId);
      const telemetry = startUserAction("session_regenerate", {
        sessionId: variables.sessionId,
        messageId: variables.messageId,
        clientSubmissionId: variables.clientSubmissionId,
      });
      const sessionKey = queryKeys.session(variables.sessionId);
      await queryClient.cancelQueries({ queryKey: sessionKey, exact: true });
      const previousDetail = queryClient.getQueryData<SessionDetail>(sessionKey);
      const createdAt = new Date().toISOString();
      setActiveTurnLayersBySession((current) =>
        setActiveTurnLayerForSession(
          current,
          variables.sessionId,
          createOptimisticActiveTurnLayer({
            sessionId: variables.sessionId,
            turnId: optimisticTurnIdForSubmission("edit", variables.sessionId, createdAt),
            clientSubmissionId: variables.clientSubmissionId,
            updatedAt: createdAt,
          }),
        )
      );
      // Keep the journal branch visible while waiting for the accepted snapshot.
      queryClient.setQueryData<SessionDetail>(sessionKey, (detailState) =>
        applyOptimisticRegenerate(detailState, { messageId: variables.messageId }),
      );
      updateSessionSummaryCaches(queryClient, (sessions) =>
        markSessionSummaryRunning(sessions, variables.sessionId),
      );
      return { previousDetail, telemetry };
    },
    onSuccess: (nextDetail, variables, context) => {
      if (latestRegenerateSubmissionBySession.current.get(variables.sessionId) !== variables.clientSubmissionId) return;
      context?.telemetry?.succeeded({
        sessionId: variables.sessionId,
        messageId: variables.messageId,
        turnId: exactSubmitTurnId(nextDetail, variables.clientSubmissionId),
      });
      setSessionComposerErrors((current) => ({ ...current, [variables.sessionId]: "" }));
      syncSessionDetail(nextDetail);
      // A newer SSE snapshot may already own the cache when HTTP arrives.
      const syncedDetail = queryClient.getQueryData<SessionDetail>(queryKeys.session(variables.sessionId)) ?? nextDetail;
      const acceptedTurnId = exactSubmitTurnId(syncedDetail, variables.clientSubmissionId)
        || exactSubmitTurnId(nextDetail, variables.clientSubmissionId);
      reconcileResubmittedTurnLayer(variables, syncedDetail, acceptedTurnId);
      void chatWorkspaceCache.afterSessionChanged();
    },
    onError: async (error, variables, context) => {
      if (latestRegenerateSubmissionBySession.current.get(variables.sessionId) !== variables.clientSubmissionId) return;
      const readback = await readbackSubmitAcceptance(queryClient, variables.sessionId, variables.clientSubmissionId);
      const currentDetail = queryClient.getQueryData<SessionDetail>(queryKeys.session(variables.sessionId));
      const evidence = findSubmitAcceptanceEvidence(currentDetail, variables.clientSubmissionId) ?? readback.evidence;
      if (latestRegenerateSubmissionBySession.current.get(variables.sessionId) !== variables.clientSubmissionId) return;
      if (evidence) {
        const acceptedTurnId = exactAcceptedSubmitTurnId(currentDetail, variables.clientSubmissionId, evidence);
        if (isCurrentRunningSessionTurn(currentDetail, variables.sessionId, acceptedTurnId)) {
          variables.recoveredAcceptedTurnId = acceptedTurnId;
        }
        reconcileResubmittedTurnLayer(variables, currentDetail, acceptedTurnId);
        setSessionComposerErrors((current) => ({ ...current, [variables.sessionId]: "" }));
        context?.telemetry?.succeeded({
          sessionId: variables.sessionId,
          messageId: variables.messageId,
          turnId: acceptedTurnId,
          acceptanceReadback: readback.status,
        });
        void chatWorkspaceCache.afterSessionChanged();
        return;
      }
      context?.telemetry?.failed(error, {
        sessionId: variables.sessionId,
        messageId: variables.messageId,
      });
      const previousDetail = context && typeof context === "object" && "previousDetail" in context
        ? (context as { previousDetail?: SessionDetail }).previousDetail
        : undefined;
      if (previousDetail) {
        queryClient.setQueryData<SessionDetail>(queryKeys.session(variables.sessionId), previousDetail);
      } else {
        void queryClient.invalidateQueries({ queryKey: queryKeys.session(variables.sessionId), exact: true });
      }
      setActiveTurnLayersBySession((current) =>
        current[variables.sessionId]?.clientSubmissionId === variables.clientSubmissionId
          ? setActiveTurnLayerForSession(current, variables.sessionId, undefined)
          : current,
      );
      setSessionComposerErrors((current) => ({
        ...current,
        [variables.sessionId]: describeError(error, t("regenerateFailed")),
      }));
      void chatWorkspaceCache.afterDirectTurnFailed(variables.sessionId);
    },
  });

  const switchHeadMutation = useMutation({
    mutationFn: async ({ sessionId, nodeId }: SwitchHeadVariables) =>
      switchSessionHead(sessionId, { nodeId }),
    onMutate: async (variables) => {
      const telemetry = startUserAction("session_switch_head", {
        sessionId: variables.sessionId,
        nodeId: variables.nodeId,
      });
      const sessionKey = queryKeys.session(variables.sessionId);
      await queryClient.cancelQueries({ queryKey: sessionKey, exact: true });
      const previousDetail = queryClient.getQueryData<SessionDetail>(sessionKey);
      return { previousDetail, telemetry };
    },
    onSuccess: (nextDetail, variables, context) => {
      context?.telemetry?.succeeded({
        sessionId: variables.sessionId,
        nodeId: variables.nodeId,
      });
      setSessionComposerErrors((current) => ({
        ...current,
        [variables.sessionId]: "",
      }));
      syncSessionDetail(nextDetail);
      void chatWorkspaceCache.afterSessionChanged();
    },
    onError: (error, variables, context) => {
      context?.telemetry?.failed(error, {
        sessionId: variables.sessionId,
        nodeId: variables.nodeId,
      });
      const previousDetail = context && typeof context === "object" && "previousDetail" in context
        ? (context as { previousDetail?: SessionDetail }).previousDetail
        : undefined;
      if (previousDetail) {
        queryClient.setQueryData<SessionDetail>(queryKeys.session(variables.sessionId), previousDetail);
      } else {
        void queryClient.invalidateQueries({ queryKey: queryKeys.session(variables.sessionId), exact: true });
      }
      setSessionComposerErrors((current) => ({
        ...current,
        [variables.sessionId]: describeError(error, t("switchBranchFailed")),
      }));
    },
  });

  const stopTurnMutation = useMutation({
    mutationFn: async ({ sessionId, turnId, deferredStop }: StopTurnVariables) => {
      const current = queryClient.getQueryData<SessionDetail>(queryKeys.session(sessionId));
      if (deferredStop && stopTargetWasSuperseded(current, turnId)) return null;
      return stopSessionTurn(sessionId, turnId);
    },
    onMutate: (variables: StopTurnVariables): (StopTurnOptimisticContext & { telemetry: UserActionTracker }) | undefined => {
      const key = queryKeys.session(variables.sessionId);
      const current = queryClient.getQueryData<SessionDetail>(key);
      if (stopTargetWasSuperseded(current, variables.turnId)) return;
      const telemetry = startUserAction("session_turn_stop", {
        sessionId: variables.sessionId,
        turnId: variables.turnId,
      });
      // Abort congested in-flight queries without waiting for them: the stop
      // POST must not queue behind a slow detail/list fetch.
      void cancelCongestedQueriesForSessionStop(queryClient, variables.sessionId);
      // Patch only the current projection. The click-time snapshot is only
      // used to recover the phase of the same turn on error.
      const target = resolveStopOptimisticTarget(
        variables.deferredStop, current, variables.turnId, createLocalStopRequestTime(),
      );
      if (!current?.stopRequested || current.stopRequestedAt === variables.deferredStop?.stoppingAt) {
        queryClient.setQueryData<SessionDetail>(key, (latest) =>
          stopTargetWasSuperseded(latest, variables.turnId)
            ? latest
            : markSessionDetailStopping(latest, {
              requestedAt: target.stoppingAt,
              previousPhase: target.previousDetail?.currentPhase,
            }),
        );
        return { telemetry, ...target };
      }
      return { telemetry };
    },
    onSuccess: (nextDetail, variables, context) => {
      if (!nextDetail) return;
      context?.telemetry?.succeeded({
        sessionId: variables.sessionId,
        turnId: variables.turnId,
      });
      const stopPending = nextDetail.stopRequested || nextDetail.currentPhase === "stopping";
      const current = queryClient.getQueryData<SessionDetail>(queryKeys.session(variables.sessionId));
      if (stopPending && (stopTargetWasSuperseded(current, variables.turnId)
        || stopTargetWasSuperseded(current, nextDetail.activeTurnId ?? ""))) return;
      setSessionComposerErrors((current) => ({
        ...current,
        [variables.sessionId]: "",
      }));
      syncSessionDetail(nextDetail);
      // The stop receipt leaves execution owned. The stream, or detail polling
      // when disconnected, reconciles the committed stop before index refresh.
      if (!stopPending) {
        void chatWorkspaceCache.afterSessionChanged();
      }
    },
    onError: (error, variables, context) => {
      context?.telemetry?.failed(error, {
        sessionId: variables.sessionId,
        turnId: variables.turnId,
      });
      const key = queryKeys.session(variables.sessionId);
      const current = queryClient.getQueryData<SessionDetail>(key);
      if (stopTargetWasSuperseded(current, variables.turnId)) return;
      // Clear the optimistic stopping patch only when nothing newer replaced it.
      const stoppingAt = context?.stoppingAt;
      if (stoppingAt) {
        queryClient.setQueryData<SessionDetail>(key, (latest) => latest && clearSessionDetailStopping(latest, {
          requestedAt: stoppingAt,
          previous: context.previousDetail,
        }));
      }
      setSessionComposerErrors((current) => ({
        ...current,
        [variables.sessionId]: describeError(error, t("stopFailed")),
      }));
      void chatWorkspaceCache.afterDirectTurnFailed(variables.sessionId);
    },
  });

  const sessionGuidanceMutation = useMutation({
    mutationFn: async (
      {
        sessionId,
        content,
        mode,
        attachmentIds,
        references,
        clientSubmissionId,
        steeredQueuedTurnId,
      }: SessionGuidanceVariables,
    ) => {
      try {
        return await submitSessionGuidance(sessionId, {
          steeredQueuedTurnId, content, mode, attachmentIds, references, clientSubmissionId,
        });
      } catch (error) {
        if (!clientSubmissionId?.trim()) throw error;
        // A lost POST response is ambiguous. Never replay the write or accept our own preview.
        const identity = `steer:${clientSubmissionId.trim()}`;
        const cached = () => guidanceReceipt(queryClient.getQueryData(queryKeys.session(sessionId)), sessionId, identity);
        const confirmed = cached();
        if (confirmed) return confirmed;
        const detail = await readSubmissionDetail(sessionId).catch(() => undefined);
        const receipt = cached() ?? guidanceReceipt(detail, sessionId, identity);
        if (!receipt) throw error;
        return receipt;
      }
    },
    onMutate: (variables) => {
      const key = queryKeys.session(variables.sessionId);
      const submittedTurnId = queryClient.getQueryData<SessionDetail>(key)?.activeTurnId;
      const optimisticGuidanceMessageId = `optimistic-guidance-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
      // 同一个提交身份会随请求下发并写进 journal metadata；乐观行带同一份
      // 身份，回显行一落地就能按 id 认领，不再靠正文猜。
      const submissionIdentity = String(variables.clientSubmissionId || "").trim()
        ? `steer:${String(variables.clientSubmissionId).trim()}`
        : "";
      const optimisticMessage: UserConversationMessage = {
        id: optimisticGuidanceMessageId,
        role: "user",
        content: variables.content,
        timestamp: new Date().toISOString(),
        metadata: {
          kind: variables.mode === "interrupt" ? "user_interrupt_guidance" : "user_guidance",
          source: "steer",
          guidanceMode: variables.mode,
          turnId: submittedTurnId,
          ...(submissionIdentity ? { clientSubmissionId: submissionIdentity } : {}),
          optimistic: true,
        },
      };
      queryClient.setQueryData<SessionDetail>(key, (detailState) =>
        detailState
          ? { ...detailState, messages: [...(detailState.messages ?? []), optimisticMessage] }
          : detailState,
      );
      return {
        telemetry: startUserAction("session_guidance_submit", {
          sessionId: variables.sessionId,
          mode: variables.mode,
          contentLength: variables.content.length,
        }),
        optimisticGuidanceMessageId,
        submissionIdentity,
        submittedTurnId,
        detailRevision: queryClient.getQueryState(key)?.dataUpdateCount,
      };
    },
    onSuccess: (nextDetail, variables, context) => {
      // The queue can move at the same ledger seq. A steer receipt only
      // confirms delivery; other guidance can rebase the queue only while
      // its request still owns the detail revision observed at submission.
      const key = queryKeys.session(variables.sessionId);
      const latest = queryClient.getQueryState<SessionDetail>(key);
      const preserveQueue = variables.steeredQueuedTurnId || latest?.dataUpdateCount !== context?.detailRevision;
      const receiptOwnsControl = guidanceReceiptMatchesOwner(nextDetail, latest?.data, context?.submittedTurnId);
      if (receiptOwnsControl) {
        syncSessionDetail(preserveQueue ? { ...nextDetail, queuedTurns: latest?.data?.queuedTurns } : nextDetail);
      } else if (!guidanceDeliveryAccepted(nextDetail)) {
        void queryClient.invalidateQueries({ queryKey: key, exact: true });
      }
      if (!guidanceDeliveryAccepted(nextDetail)) {
        const error = new Error(t("guidanceFailed"));
        context?.telemetry?.failed(error, { sessionId: variables.sessionId, mode: variables.mode });
        removeOptimisticGuidanceFromCache(queryClient, variables.sessionId, context?.optimisticGuidanceMessageId);
        if (variables.draftRecoveryGuard !== undefined) {
          restoreSubmittedDraftAfterFailure(setSessionDrafts, variables.sessionId, variables.content, variables.draftRecoveryGuard);
          releaseSessionDraftRecoveryGuard(variables.draftRecoveryGuard);
        }
        setSessionComposerErrors((current) => ({ ...current, [variables.sessionId]: error.message }));
        return;
      }
      context?.telemetry?.succeeded({
        sessionId: variables.sessionId,
        mode: variables.mode,
      });
      setSessionComposerErrors((current) => ({
        ...current,
        [variables.sessionId]: "",
      }));
      releaseSessionDraftRecoveryGuard(variables.draftRecoveryGuard);
      const submittedImages = variables.composerAttachments;
      if (submittedImages?.length) {
        variables.releaseComposerAttachmentOwners?.();
        const submittedIds = new Set(submittedImages.map(attachment => attachment.id));
        setSessionImageAttachments(current => ({
          ...current,
          [variables.sessionId]: (current[variables.sessionId] ?? []).filter(attachment => !submittedIds.has(attachment.id)),
        }));
      }
      setSessionReferenceAttachments(current => clearSubmittedReferenceSnapshot(current, variables.sessionId, variables.references ?? []));
      if (!variables.steeredQueuedTurnId && variables.draftRecoveryGuard === undefined) {
        const liveDraft = readLiveComposerDraft(variables.sessionId);
        clearLiveComposerDraftIfEquals(variables.sessionId, variables.content);
        clearRegisteredComposerDraft(variables.sessionId, variables.content);
        setSessionDrafts((current) => current[variables.sessionId]?.trim() === variables.content.trim()
          ? { ...current, [variables.sessionId]: "" }
          : current);
        if (liveDraft?.trim() === variables.content.trim()) removeStoredSessionDraft(variables.sessionId);
      }
      // A requeued write has no inserted timeline row. For an insertion, retire
      // the preview as soon as we can identify its native transcript row.
      if (context?.optimisticGuidanceMessageId) {
        const optimisticGuidanceMessageId = context.optimisticGuidanceMessageId;
        const detail = queryClient.getQueryData<SessionDetail>(queryKeys.session(variables.sessionId));
        if (!receiptOwnsControl || nextDetail.guidanceDelivery === "queue" || [...(detail?.messages ?? []), ...(nextDetail.messages ?? [])].some((message) => {
          if (message.id === optimisticGuidanceMessageId || message.role !== "user") {
            return false;
          }
          // 身份优先：同一次提交只有一个 submit id，正文重复也不影响认领。
          if (context.submissionIdentity) {
            return message.metadata?.clientSubmissionId === context.submissionIdentity;
          }
          return message.content.trim() === variables.content.trim()
            && (message.metadata?.kind === "user_guidance"
              || message.metadata?.kind === "user_interrupt_guidance");
        })) {
          removeOptimisticGuidanceFromCache(queryClient, variables.sessionId, optimisticGuidanceMessageId);
        }
      }
      // The receipt already contains the session detail. Do not refetch
      // model, budget and child-session queries for a text-only insert.
      if (!receiptOwnsControl) void queryClient.invalidateQueries({ queryKey: key, exact: true });
    },
    onError: (error, variables, context) => {
      removeOptimisticGuidanceFromCache(queryClient, variables.sessionId, context?.optimisticGuidanceMessageId);
      if (variables.draftRecoveryGuard !== undefined) {
        restoreSubmittedDraftAfterFailure(setSessionDrafts, variables.sessionId, variables.content, variables.draftRecoveryGuard);
        releaseSessionDraftRecoveryGuard(variables.draftRecoveryGuard);
      }
      context?.telemetry?.failed(error, {
        sessionId: variables.sessionId,
        mode: variables.mode,
      });
      setSessionComposerErrors((current) => ({
        ...current,
        [variables.sessionId]: describeError(error, t("guidanceFailed")),
      }));
      void chatWorkspaceCache.refreshSessionRuntime(variables.sessionId);
    },
  });

  return {
    submitTurnMutation,
    editResubmitMutation,
    regenerateMutation,
    switchHeadMutation,
    stopTurnMutation,
    sessionGuidanceMutation,
  };
}
