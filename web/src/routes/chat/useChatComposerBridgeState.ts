import { useMemo } from "react";

import type {
  AgentInstance,
  SessionDetail,
  SessionGuidanceMode,
  SessionReferenceAttachment,
} from "../../api/types";
import type { ComposerQueueItem } from "../../components/conversation/composerFollowupQueueModel";

function guidanceDeliveryNotice(
  delivery: "guide" | "queue" | "interrupt" | "dropped" | undefined,
  lang: "zh" | "en",
): string {
  if (delivery === "guide") {
    return lang === "zh"
      ? "已提交，等待接收"
      : "Submitted. Waiting for the agent.";
  }
  if (delivery === "queue") {
    return lang === "zh" ? "已排队，将在下一轮发送" : "Queued for the next turn.";
  }
  if (delivery === "interrupt") {
    return lang === "zh" ? "正在停止本轮，随后发送" : "Stopping the current turn, then inserting.";
  }
  if (delivery === "dropped") {
    return lang === "zh" ? "本轮已结束，消息未插入" : "The turn ended before the insert landed.";
  }
  return "";
}
import type { TranslationKey } from "../../i18n/dictionary";
import {
  latestUserMessageId as deriveLatestUserMessageId,
  resolveActiveEditTarget,
  resolveComposerDraftValue,
} from "../chatComposerState";
import type { ComposerImageAttachment } from "./chatComposerSubmitModel";
import {
  buildComposerImageInputGuidance,
  buildConversationComposerBridgeState,
  type ChatConversationComposerBridgeState,
} from "./ChatConversationComposerBridge";
import {
  shouldSuppressComposerErrorForTurnError,
} from "./chatCodingRouteViewModel";
import { sessionActivityPolicy } from "../sessionActivityState";
import {
  imageInputModelIdForAgent,
  modelImageInputSupport,
} from "./chatRoutePresentation";
import { latestVisibleTurnErrorMessage } from "./chatSessionDetailHelpers";
import { resolveConversationContinuation } from "./conversationContinuationModel";

/**
 * Module-level shared defaults: `lookup ?? []` with a fresh literal would hand
 * the memoized `conversationComposer` a new reference on every render and
 * defeat the ConversationView memo gate downstream.
 */
const EMPTY_FOLLOWUP_QUEUE: ComposerQueueItem[] = [];
const EMPTY_IMAGE_ATTACHMENTS: ComposerImageAttachment[] = [];
const EMPTY_REFERENCE_ATTACHMENTS: SessionReferenceAttachment[] = [];

export interface UseChatComposerBridgeStateParams {
  activeSessionId: string | null;
  sessionDrafts: Record<string, string>;
  sessionFollowupQueues: Record<string, ComposerQueueItem[]>;
  sessionComposerErrors: Record<string, string>;
  sessionEditTargets: Record<string, { messageId: string; original: string }>;
  sessionImageAttachments: Record<string, ComposerImageAttachment[]>;
  sessionReferenceAttachments: Record<string, SessionReferenceAttachment[]>;
  sessionImageUploadPending: Record<string, boolean>;
  detail: SessionDetail | null | undefined;
  agents: AgentInstance[] | undefined;
  modelImageInputSupportById: Map<string, boolean | null>;
  lang: "zh" | "en";
  t: (key: TranslationKey) => string;
  submitTurnMutation: {
    isPending: boolean;
    variables?: { sessionId?: string };
  };
  editResubmitMutation: {
    isPending: boolean;
    variables?: { sessionId?: string };
  };
  regenerateMutation: {
    isPending: boolean;
    variables?: { sessionId?: string };
  };
  stopTurnMutation: {
    isPending: boolean;
    variables?: { sessionId?: string };
  };
  sessionGuidanceMutation: {
    isPending: boolean;
    isSuccess?: boolean;
    data?: SessionDetail;
    dataUpdatedAt?: number;
    variables?: { sessionId?: string; mode?: SessionGuidanceMode };
  };
  continueEnabled?: boolean;
}

export interface ChatComposerBridgeStateResult {
  activeDraft: string;
  activeFollowupQueue: ComposerQueueItem[];
  activeComposerError: string;
  activeEditTarget: { messageId: string; original: string } | null;
  resolvedEditTarget: { messageId: string; original: string } | null;
  activeDraftEffective: string;
  activeImageAttachments: ComposerImageAttachment[];
  activeReferenceAttachments: SessionReferenceAttachment[];
  activeImageUploadPending: boolean;
  activeSessionAgent: AgentInstance | undefined;
  activeImageInputModelId: string;
  latestUserMessageId: string;
  activeAgentImageInputSupported: boolean | null;
  activeAgentImageInputUnsupported: boolean;
  activeImageInputGuidance: string;
  submitPending: boolean;
  sessionRunning: boolean;
  sessionStopping: boolean;
  sessionBusy: boolean;
  composerDisabled: boolean;
  conversationComposer: ChatConversationComposerBridgeState;
}

export function useChatComposerBridgeState({
  continueEnabled,
  activeSessionId,
  sessionDrafts,
  sessionFollowupQueues,
  sessionComposerErrors,
  sessionEditTargets,
  sessionImageAttachments,
  sessionReferenceAttachments,
  sessionImageUploadPending,
  detail,
  agents,
  modelImageInputSupportById,
  lang,
  t,
  submitTurnMutation,
  editResubmitMutation,
  regenerateMutation,
  stopTurnMutation,
  sessionGuidanceMutation,
}: UseChatComposerBridgeStateParams): ChatComposerBridgeStateResult {
  const externalTaskSession = Boolean(detail?.externalTaskSession);
  const activeDraft = activeSessionId ? sessionDrafts[activeSessionId] ?? "" : "";
  const activeFollowupQueue = activeSessionId ? sessionFollowupQueues[activeSessionId] ?? EMPTY_FOLLOWUP_QUEUE : EMPTY_FOLLOWUP_QUEUE;
  const activeComposerRawError = activeSessionId ? sessionComposerErrors[activeSessionId] ?? "" : "";
  const activeLatestTurnErrorMessage = useMemo(
    () => latestVisibleTurnErrorMessage(detail?.messages),
    [detail?.messages],
  );
  const activeComposerError = shouldSuppressComposerErrorForTurnError(
    activeComposerRawError,
    activeLatestTurnErrorMessage,
    detail?.lastTurnError,
  )
    ? ""
    : activeComposerRawError;
  const activeEditTarget = activeSessionId ? sessionEditTargets[activeSessionId] ?? null : null;
  const activeImageAttachments = activeSessionId ? sessionImageAttachments[activeSessionId] ?? EMPTY_IMAGE_ATTACHMENTS : EMPTY_IMAGE_ATTACHMENTS;
  const activeReferenceAttachments = activeSessionId ? sessionReferenceAttachments[activeSessionId] ?? EMPTY_REFERENCE_ATTACHMENTS : EMPTY_REFERENCE_ATTACHMENTS;
  const activeImageUploadPending = activeSessionId ? Boolean(sessionImageUploadPending[activeSessionId]) : false;
  const activeAgentId = detail?.agentId || "";
  const activeSessionAgent = activeAgentId ? (agents ?? []).find((agent) => agent.agentId === activeAgentId) : undefined;
  const activeImageInputModelId = imageInputModelIdForAgent(activeSessionAgent, detail?.dialogueModelId);
  const activeAgentImageInputSupported = modelImageInputSupport(modelImageInputSupportById, activeImageInputModelId);
  const activeAgentImageInputUnsupported = activeAgentImageInputSupported === false;
  const activeImageInputModelLabel = activeImageInputModelId || (lang === "zh" ? "当前模型" : "the current model");

  const latestUserMessageId = useMemo(() => deriveLatestUserMessageId(detail?.messages), [detail?.messages]);
  const resolvedEditTarget = useMemo(
    () => resolveActiveEditTarget(activeEditTarget, detail?.messages),
    [activeEditTarget, detail?.messages],
  );
  const activeDraftEffective = resolveComposerDraftValue(activeDraft, activeEditTarget, resolvedEditTarget);

  const submitMutationMatchesActiveSession =
    submitTurnMutation.variables?.sessionId === activeSessionId;
  const editResubmitMutationMatchesActiveSession =
    editResubmitMutation.variables?.sessionId === activeSessionId;
  const stopMutationMatchesActiveSession =
    stopTurnMutation.variables?.sessionId === activeSessionId;
  const guidanceMutationMatchesActiveSession =
    sessionGuidanceMutation.variables?.sessionId === activeSessionId;

  const submitPending =
    (submitTurnMutation.isPending && submitMutationMatchesActiveSession)
    || (editResubmitMutation.isPending && editResubmitMutationMatchesActiveSession)
    || (regenerateMutation.isPending && regenerateMutation.variables?.sessionId === activeSessionId)
    || activeImageUploadPending;
  const activity = sessionActivityPolicy(detail ?? {});
  const sessionRunning = activity.outputActive;
  const sessionStopping = activity.stopping || Boolean(detail?.stopRequested);
  const sessionBusy = activity.executionOwned;
  const activeImageInputGuidance = buildComposerImageInputGuidance({
    attachmentCount: activeImageAttachments.filter((attachment) => attachment.kind === "image").length,
    queuedUntilTurnEnds: sessionBusy && !resolvedEditTarget,
    imageInputSupport: activeAgentImageInputSupported,
    modelLabel: activeImageInputModelLabel,
    lang,
  });
  const composerStopPending = (stopTurnMutation.isPending && stopMutationMatchesActiveSession) || sessionStopping;
  // A delivery receipt is one-shot: it speaks only for the session that
  // submitted it, only while that turn still runs, and only briefly. A settled
  // turn must not leave a stale "inserted" line in the composer.
  const guidanceDeliveryNoticeAgeMs =
    Date.now() - Number(sessionGuidanceMutation.dataUpdatedAt || 0);
  const guidanceDeliveryNoticeText =
    sessionGuidanceMutation.isSuccess
    && guidanceMutationMatchesActiveSession
    && sessionRunning
    && guidanceDeliveryNoticeAgeMs >= 0
    && guidanceDeliveryNoticeAgeMs <= 10_000
      ? guidanceDeliveryNotice(sessionGuidanceMutation.data?.guidanceDelivery, lang)
      : "";
  const composerSafeGuidancePending =
    sessionGuidanceMutation.isPending
    && guidanceMutationMatchesActiveSession
    && sessionGuidanceMutation.variables?.mode === "safe";
  const composerInterruptGuidancePending =
    sessionGuidanceMutation.isPending
    && guidanceMutationMatchesActiveSession
    && sessionGuidanceMutation.variables?.mode === "interrupt";

  const continueAvailable = Boolean(continueEnabled && resolveConversationContinuation(detail, activeSessionId));
  const conversationComposer = useMemo(
    () => buildConversationComposerBridgeState({
      editTargetMessageId: resolvedEditTarget?.messageId,
      editTargetPreview: resolvedEditTarget?.original,
      error: activeComposerError,
      followupQueue: activeFollowupQueue,
      guidance: guidanceDeliveryNoticeText || activeImageInputGuidance,
      imageAttachments: activeImageAttachments,
      imageInputUnsupported: activeAgentImageInputUnsupported,
      interruptGuidancePending: composerInterruptGuidancePending,
      labels: {
        editMessageModeNotice: t("editMessageModeNotice"),
        editMessagePlaceholder: t("editMessagePlaceholder"),
        externalTaskSessionNotice: lang === "zh"
          ? "这是个人助理派遣的任务会话，请到个人助理中继续对话。"
          : "This is a task session started by the Personal Assistant. Continue the conversation in Personal Assistant.",
        externalTaskSessionPlaceholder: lang === "zh"
          ? "请在个人助理中继续对话"
          : "Continue in Personal Assistant",
        loadingSession: t("loadingSession"),
        messageInputPlaceholder: t("messageInputPlaceholder"),
        readOnlySession: detail?.archiveState?.source === "agent_archive"
          ? (lang === "zh" ? "所属助手已归档，此会话仅供查看" : "The assistant is archived; this conversation is view-only")
          : (lang === "zh" ? "此会话为只读，无法发送消息" : "This session is read-only"),
        saveAndRerunMessage: t("saveAndRerunMessage"),
        sessionBusyQueuePlaceholder: lang === "zh"
          ? "补充要求，未赶上本轮会自动续发"
          : "Add a follow-up. It sends next if this turn ends.",
        sessionBusyQueuedPlaceholder: lang === "zh"
          ? "输入补充要求，空白回车插入队首消息"
          : "Add a follow-up or press Enter on empty input to insert the first queued message.",
      },
      references: activeReferenceAttachments,
      externalTaskSession,
      readOnly: Boolean(detail?.readOnly),
      safeGuidancePending: composerSafeGuidancePending,
      sessionBusy,
      sessionId: activeSessionId,
      sessionStopping,
      stopPending: composerStopPending,
      submitPending,
      continueAvailable,
      value: activeDraftEffective,
    }),
    [
      continueAvailable,
      activeAgentImageInputUnsupported,
      activeComposerError,
      activeDraftEffective,
      activeFollowupQueue,
      activeImageAttachments,
      activeReferenceAttachments,
      activeSessionId,
      detail?.readOnly,
      externalTaskSession,
      detail?.archiveState?.source,
      lang,
      resolvedEditTarget?.original,
      resolvedEditTarget?.messageId,
      composerInterruptGuidancePending,
      composerSafeGuidancePending,
      composerStopPending,
      guidanceDeliveryNoticeText,
      activeImageInputGuidance,
      sessionBusy,
      sessionStopping,
      submitPending,
      t,
    ],
  );

  const composerDisabled = conversationComposer.disabled;

  return {
    activeDraft,
    activeFollowupQueue,
    activeComposerError,
    activeEditTarget,
    resolvedEditTarget,
    activeDraftEffective,
    activeImageAttachments,
    activeReferenceAttachments,
    activeImageUploadPending,
    activeSessionAgent,
    activeImageInputModelId,
    latestUserMessageId,
    activeAgentImageInputSupported,
    activeAgentImageInputUnsupported,
    activeImageInputGuidance,
    submitPending,
    sessionRunning,
    sessionStopping,
    sessionBusy,
    composerDisabled,
    conversationComposer,
  };
}
