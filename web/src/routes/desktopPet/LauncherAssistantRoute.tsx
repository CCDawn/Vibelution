import "../../design/route-css/desktop-pet.tailwind.css";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { RefreshCw, X } from "lucide-react";
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type CSSProperties, type PointerEvent as ReactPointerEvent } from "react";
import {
  getLauncherAssistantDetail, getLauncherAssistantDispatches, getLauncherAssistantSubmissionReceipt, setLauncherAssistantModel,
  hideLauncherAssistant, sendLauncherAssistantMessage, setLauncherAssistantExpanded,
  launcherConversationApi,
  acknowledgeLauncherPatrolDelivery, markLauncherConversationReportsRead,
  getLauncherAssistantApprovals, resolveLauncherAssistantApproval,
  previewLauncherDispatchApproval, decideLauncherDispatchApproval, declineLauncherDispatchSummary, launcherDispatchDeclineRevisionIsValid, type LauncherDispatchApprovalPreview,
  stopLauncherAssistantTurn, continueLauncherAssistantTurn, switchLauncherAssistantHead,
  regenerateLauncherAssistantMessage, guideLauncherAssistantTurn,
  controlLauncherAssistantDawn, parseLauncherAssistantDawnInput,
  getLauncherOperatorAsset, getLauncherAssistantAvatar, openLauncherConversationFromAssistant,
  openLauncherProjectsFromAssistant, openLauncherModelConnectionFromAssistant, uploadLauncherAttachment,
  uploadLauncherUserSecret,
  readLauncherAttachment, subscribeLauncherAssistantSessionEvent,
  launcherAssistantBudgetQueryKey,
  type LauncherAssistantStatus, type LauncherAssistantDawnAction,
} from "../../api/launcherAssistant";
import type { ConversationMessage, SessionDetail, SessionReferenceAttachment } from "../../api/types";
import { restartAssistantHost } from "../../api/config";
import { queryKeys } from "../../api/queryKeys";
import type { SessionToolApprovalRequest } from "../../api/types";
import { LazyConversationView } from "../../components/conversation/LazyConversationView";
import { FollowupQueueTogglePauseContext } from "../../components/conversation/ConversationFollowupQueueBar";
import { useLauncherAssistantFollowupQueue } from "./useLauncherAssistantFollowupQueue";
import { guidanceDeliveryAccepted, guidanceReceiptMatchesOwner } from "../chat/useComposerFollowupQueue";
import { LauncherAssistantWelcome } from "./LauncherAssistantWelcome";
import { LauncherAssistantQuestionCard } from "./LauncherAssistantQuestionCard";
import { LauncherRestartDialog } from "../LauncherRestartDialog";
import { VButton, VConfirmDialog, VDenseOpsPage, VNativeButton, VStateSurface } from "../../components/vui";
import { ChatComposerPlusMenu, type ChatComposerSecretAttachmentInput } from "../chat/ChatComposerPlusMenu";
import { resolveAssistantSecretRequest } from "../chat/assistantSecretRequest";
import { LauncherAssistantModelControl } from "./LauncherAssistantModelControl";
import { useShellI18n } from "../../i18n/useShellI18n";
import { hasExecutionOwnership, resolveSessionActivity, sessionActivityStatusLabel } from "../sessionActivityState";
import { continuationSnapshotKey, resolveConversationContinuation } from "../chat/conversationContinuationModel";
import { resolveSessionStopTurnId } from "../chat/chatStopTurnModel";
import { resolveChatUserDisplayName } from "../chatCompactPanel";
import { exactAcceptedSubmitTurnId, findSubmitAcceptanceEvidence, readbackSubmitAcceptance } from "../chat/chatSubmitAcceptanceReadback";
import { acceptSessionSubmit, beginSessionSubmit, isLocalQueuedSubmit, mergeSessionSubmitDetail, removeSessionSubmitPaint, sameSubmittedReferenceSnapshot } from "../chat/sessionSubmitProjection";
import { sessionReferenceId } from "../chat/chatComposerSubmitModel";
import { appendStoredPromptHistoryEntry } from "../../components/conversation/conversationPromptHistory";
import { applyOptimisticRegenerate, markSessionDetailStopping, clearSessionDetailStopping, type OptimisticUserMessageInput } from "../chatSessionState";
import { DesktopPetCharacter } from "./DesktopPetCharacter";
import {
  beginDesktopPetDrag, desktopPetWindowDragBridge, updateDesktopPetDrag,
  type DesktopPetDragPoint, type DesktopPetDragState, type DesktopPetWindowDragBridge
} from "./desktopPetWindowDrag";
import { DEFAULT_PET_PREFERENCES } from "./desktopPetPreferences";
import { usePetCompletion } from "./usePetCompletion";
import { ChatToolApprovalDialog } from "../chat/ChatToolApprovalDialog";
import { toolApprovalRiskLabel } from "../chat/toolApprovalLabels";
import { agentArchivePreviewIsValid, agentPurgePreviewIsValid, autonomyActionIsKnown, autonomyApprovalPreviewIsValid, authorizationRecoverPreviewIsValid, authorizationUpgradePreviewIsValid, branchCleanupExecutePreviewIsValid, browserInteractPreviewIsValid, conversationSubscriptionActionIsKnown, conversationSubscriptionPreviewIsValid, dispatchWritePreviewIsValid, launcherAgentCreatePreviewIsValid, operatorImageUploadPreviewIsValid, preferenceProposalPreviewIsValid, projectLifecyclePreviewIsValid, recoveryPreviewIsValid, managementApprovalActionIsKnown, platformCleanupExecutePreviewIsValid, platformManagementActionIsKnown, platformManagementPreviewIsValid, toolApprovalActionPreview, toolApprovalDisplayName, teamRunPreviewIsValid } from "../chat/toolApprovalPreview";
import { providerModelApprovalPreviewIsValid } from "../chat/providerApprovalPreview";
import { agentConfigurationApprovalActionIsKnown, agentConfigurationApprovalPreviewIsValid } from "../chat/agentConfigurationApprovalPreview";
import { launcherTeamActionIsKnown, launcherTeamPreviewIsValid, launcherTeamActionPreview, launcherTeamActionTitle } from "./teamManagementApprovalPreview";
import { useLauncherThemeControl } from "./useLauncherThemeControl";
import { readStoredWorkbenchTheme, requestWorkbenchTheme, subscribeWorkbenchThemeSync, useAuthorityTheme } from "../../app/themePreference";
import { PersonalAssistantComputerPanel } from "../personalAssistant/PersonalAssistantComputerPanel";
import { launcherAssistantComputer } from "../../api/launcherAssistantComputer";
import { useLauncherComputerAccess } from "./useLauncherComputerAccess";
import { useLauncherControlContinuation, type LauncherControlContinuation } from "./useLauncherControlContinuation";
import petStyles from "./DesktopAssistantRoute.styles";
import { useLauncherAttachmentHistory } from "./useLauncherAttachmentHistory";
import { applyComposerAttachmentUploadOutcomes, classifyComposerFiles, mergeComposerAttachmentsWithRejections, type ComposerAttachmentUploadOutcome, type ComposerImageAttachment } from "../chat/chatComposerSubmitModel";
import {
  launcherAssistantActivity, launcherAssistantMessageOverLimit, launcherAssistantPollInterval, launcherAssistantSubmission,
  launcherAssistantQueueReadback, launcherAssistantQueueLabel, launcherAssistantRequestReadback,
  launcherAssistantSendDefinitelyRejected, launcherAssistantSendRetryableBusy,
  launcherAssistantSessionOwnerUnsupported, launcherAssistantSseHealthy,
  launcherAssistantStatusDegradeTone, launcherAssistantBackendWaitNextDelay, launcherAssistantInitialStatusState,
  launcherAssistantHostRestartEligible,
  launcherAssistantContextRing, launcherAssistantModelDisplay,
  launcherAssistantEditBackfillDraft,
  launcherAssistantErrorText, launcherAssistantMenuPlacement, launcherAssistantModelSetupState, launcherAssistantModelChoiceUsable,
  LAUNCHER_ASSISTANT_BACKEND_WAIT_LIMIT_MS,
  type LauncherAssistantSubmission, type LauncherAssistantQueuedAcceptance, type LauncherAssistantQuestionDraft,
} from "./launcherAssistantModel";
import { activeTurnLayerToConversationMessage, createLauncherAssistantStream } from "./launcherAssistantStream";
import type { ActiveTurnLayerState } from "../chatActiveTurnLayer";
import { mergeSessionDetailMessageWindow } from "../chatSessionState";
import { loadLauncherComposer, restoreLauncherComposerAttachments, saveLauncherComposer, type PersistedLauncherContinuation } from "./launcherAssistantComposerStorage";
import { readLauncherAssistantTaskSource } from "./launcherAssistantTaskReads";
import { readLauncherManagementStatus, useLauncherManagementPermission } from "./useLauncherManagementPermission";
import { LauncherManagementPermissionControl } from "./LauncherManagementPermissionControl";
import { useLauncherAssistantBudget } from "./useLauncherAssistantBudget";
import { composerCacheUsageQueryKey, useComposerCacheUsage } from "../chat/useComposerCacheUsage";
import { agentPurgeBatchPreviewIsValid, launcherAgentPurgeBatchActionPreview } from "./launcherAgentPurgeBatchPreview";
import { usePublishLauncherNotices } from "../../app/LauncherNotifications";
import { launcherAssistantPageNotices, launcherNoticeReadFailed, patrolNotice } from "./launcherAssistantPageNotices";
import { useLauncherTasks } from "./assistantTasks/LauncherTaskContext";
import { resolveLauncherApprovalTarget, useLauncherApprovalTarget } from "./launcherAssistantApprovalTarget";

const COPY = {
  zh: {
    title: "个人助理", expand: "展开个人助理聊天", hide: "隐藏个人助理",
    collapse: "收起聊天", loading: "正在打开对话…", unavailable: "个人助理暂不可用", conversationUnavailable: "暂时无法加载对话",
    retry: "重试", retrying: "正在重试…", refresh: "刷新", placeholder: "和个人助理聊一聊…", send: "发送", sending: "正在发送…",
    statusRetrySuccess: "已重新连接个人助理。",
    statusRetryFailed: "仍无法连接个人助理，请稍后重试。",
    unknownSend: "尚未确认消息是否收到。输入已保留，重试会核对同一条消息。",
    sendRejected: "本次发送已被拒绝，未进入对话；请修改后重新发送。",
    sessionOwnerUnsupportedSend: "当前会话由虚拟人或陪伴功能托管，不支持普通发送，请在对应入口操作。",
    sessionOwnerUnsupportedControl: "当前会话由虚拟人或陪伴功能托管，不支持普通控制交回，请在对应入口操作。",
    sessionOwnerUnsupportedContinue: "当前会话由虚拟人或陪伴功能托管，不支持普通继续，请在对应入口操作。",
    sendBusy: "助理正忙（如迁移、停止中或会话已切换），请稍后重试",
    tooLong: "消息超出 64,000 字上限，请精简后再发送。",
    imageUnsupported: "当前模型不支持图片输入，请移除图片附件后再发送。",
    receipts: "任务状态暂不可用", checking: "正在连接个人助理…",
    waitingBackend: "正在等待工作台后端启动…",
    backendUnavailableTitle: "工作台后端暂未响应",
    backendUnavailableHint: "自动等待已结束。请确认桌面应用仍在运行，然后重试。若需重启，请先等运行中的任务结束。",
    hostUnavailableTitle: "个人助理后端不可用",
    hostUnavailableHint: "自动恢复未成功。你可以重试连接，或确认后只重启个人助理进程；项目和其他正在运行的任务不会中断。",
    restartAssistant: "重启助理",
    restartAssistantPending: "正在重启助理…",
    restartAssistantTitle: "只重启个人助理？",
    restartAssistantDescription: "重启可能中断个人助理正在处理的请求。工作台和其他项目将继续运行。",
    restartAssistantConfirm: "确认重启助理",
    restartAssistantSuccess: "个人助理已重启。",
    restartAssistantReconnecting: "个人助理已重启，但尚未重新连接，请重试。",
    restartAssistantFailed: "未能重启个人助理，请稍后重试。",
    restartAssistantNoBridge: "当前页面无法连接桌面应用，无法重启个人助理。",
    continuationReadbackFailed: "未能核对上次继续请求是否收到。原请求已保留，请重试核对，不会重复发送。",
    continuationUnconfirmedDetail: "继续请求尚未确认是否收到，原请求已保留；重试时会先核对原请求。",
    bridgeUnavailableTitle: "请在 Vibelution 桌面应用中打开助理",
    bridgeUnavailableHint: "请从系统托盘打开启动器，选择左侧「对话」。浏览器中可以继续使用工作台。",
    bridgeUnavailableStatus: "请从桌面应用打开个人助理",
    backendUnavailableStatus: "个人助理暂不可用，请重试",
    hostUnavailableStatus: "个人助理后端不可用，请重试",
    lifecycleClosing: "助理已随上一次退出停止，请重试。若需重启，请先等运行中的任务结束。",
    statusStale: "个人助理状态轮询暂不可用，会话内容可能未更新",
    statusDelayed: "状态刷新延迟，会话内容可能未更新",
    editAsNew: "编辑为新消息",
    safeGuidance: "引导", safeGuidancePending: "正在引导",
    interruptGuidance: "打断并引导", interruptGuidancePending: "正在打断引导",
  },
  en: {
    title: "Personal assistant", expand: "Open assistant chat", hide: "Hide assistant",
    collapse: "Collapse chat", loading: "Opening conversation…", unavailable: "Assistant unavailable", conversationUnavailable: "Conversation could not be loaded",
    retry: "Retry", retrying: "Retrying…", refresh: "Refresh", placeholder: "Chat with your assistant…", send: "Send", sending: "Sending…",
    statusRetrySuccess: "Reconnected to the personal assistant.",
    statusRetryFailed: "Still unable to reach the personal assistant. Try again shortly.",
    unknownSend: "Delivery is unconfirmed. Your input is retained; retry checks the same message.",
    sendRejected: "This send was rejected and never entered the conversation; edit and send again.",
    sessionOwnerUnsupportedSend: "This session is managed by a virtual person or companion; ordinary sends are not supported. Use the corresponding entry point.",
    sessionOwnerUnsupportedControl: "This session is managed by a virtual person or companion; ordinary control hand-back is not supported. Use the corresponding entry point.",
    sessionOwnerUnsupportedContinue: "This session is managed by a virtual person or companion; ordinary continuation is not supported. Use the corresponding entry point.",
    sendBusy: "Assistant is busy (migrating, stopping, or the session changed); try again shortly",
    tooLong: "Message exceeds the 64,000-character limit; shorten it before sending.",
    imageUnsupported: "The current model does not support image input; remove image attachments before sending.",
    receipts: "Task status unavailable", checking: "Connecting to Launcher…",
    waitingBackend: "Waiting for the workbench backend…",
    backendUnavailableTitle: "Workbench backend is not responding",
    backendUnavailableHint: "Automatic waiting has ended. Check that the Vibelution desktop app is still running, then retry. Wait for running tasks to finish before restarting the app.",
    hostUnavailableTitle: "Assistant backend unavailable",
    hostUnavailableHint: "Automatic recovery did not succeed. Retry the connection, or confirm a restart of the personal assistant process only; projects and other running tasks will not be interrupted.",
    restartAssistant: "Restart assistant",
    restartAssistantPending: "Restarting assistant…",
    restartAssistantTitle: "Restart the personal assistant only?",
    restartAssistantDescription: "Restarting may interrupt requests the personal assistant is currently handling. Workbench and other projects will keep running.",
    restartAssistantConfirm: "Restart assistant",
    restartAssistantSuccess: "The personal assistant restarted.",
    restartAssistantReconnecting: "The personal assistant restarted, but it is still disconnected. Try again.",
    restartAssistantFailed: "The personal assistant could not restart. Try again shortly.",
    restartAssistantNoBridge: "This page cannot reach the desktop app, so the personal assistant cannot be restarted here.",
    continuationReadbackFailed: "Could not verify whether the last continuation request was received. The original request was kept; retry to check it without sending a duplicate.",
    continuationUnconfirmedDetail: "The continuation request is unconfirmed. The original request was kept and will be checked before any retry.",
    bridgeUnavailableTitle: "Open the assistant in the Vibelution desktop app",
    bridgeUnavailableHint: "Open Launcher from the system tray and choose Chat. Workbench is still available in your browser.",
    bridgeUnavailableStatus: "Open the assistant from the desktop app",
    backendUnavailableStatus: "Assistant unavailable. Try again.",
    hostUnavailableStatus: "Assistant backend unavailable. Try again.",
    lifecycleClosing: "The assistant stopped with the previous exit. Retry first. Wait for running tasks to finish before restarting the app.",
    statusStale: "Assistant status polling is unavailable; conversation content may be stale",
    statusDelayed: "Status refresh is delayed; conversation content may be stale",
    editAsNew: "Edit as new message",
    safeGuidance: "Steer", safeGuidancePending: "Steering",
    interruptGuidance: "Interrupt & steer", interruptGuidancePending: "Interrupting steer",
  },
} as const;

type LauncherDawnMutatingAction = Exclude<LauncherAssistantDawnAction, "status">;
type LauncherDawnConfirmation = { action: LauncherDawnMutatingAction; text: string; guidance?: string };
const LAUNCHER_DAWN_ACTION_COPY: Record<LauncherDawnMutatingAction, { zh: string; en: string; zhDescription: string; enDescription: string }> = {
  pause: { zh: "暂停自动运行", en: "pause autonomous operation",
    zhDescription: "Dawn 停止派发新任务，当前任务到安全点后暂停。发送 /dawn resume 可恢复。",
    enDescription: "Dawn will pause autonomous operation. Send /dawn resume later to restore it." },
  resume: { zh: "恢复自动运行", en: "resume autonomous operation",
    zhDescription: "Dawn 将恢复自动运行。", enDescription: "Dawn will resume autonomous operation." },
  takeover: { zh: "人工接管", en: "start manual takeover",
    zhDescription: "Dawn 将进入人工接管模式，自动推进先停下来。",
    enDescription: "Dawn will enter manual takeover and stop autonomous progress." },
  return: { zh: "交还自动", en: "return to automatic",
    zhDescription: "Dawn 将交还自动模式。", enDescription: "Dawn will return to automatic mode." },
  guide: { zh: "发送指导", en: "send guidance",
    zhDescription: "向 Dawn 发送指导，下一次规划时生效。", enDescription: "The following guidance will be sent to Dawn:" },
};

/** Aligns with PERSONAL_ASSISTANT_DISPATCH_LIMIT: bound the receipt history the
 * route keeps and scans for pending approvals. */
const LAUNCHER_ASSISTANT_DISPATCH_LIMIT = 50;

function approvalAcceptDisabled(request: SessionToolApprovalRequest): boolean {
  const summary = request.argumentSummary;
  return request.toolName === "personal_assistant_manage_tool" && (!(managementApprovalActionIsKnown(summary?.assistantAction) || launcherTeamActionIsKnown(summary?.assistantAction) || summary?.assistantAction === "agent_purge_batch") || Boolean(summary.assistantArgumentsInvalid)
    || (autonomyActionIsKnown(summary?.assistantAction) || Object.hasOwn(summary || {}, "assistantAutonomyPreviewVersion")) && !autonomyApprovalPreviewIsValid(summary)
    || (conversationSubscriptionActionIsKnown(summary?.assistantAction) || Object.hasOwn(summary || {}, "assistantConversationPreviewVersion")) && !conversationSubscriptionPreviewIsValid(summary)
    || platformManagementActionIsKnown(summary?.assistantAction) && !platformManagementPreviewIsValid(summary)
    || (["provider_model_resolve", "provider_test_batch"].includes(String(summary?.assistantAction)) || Object.hasOwn(summary || {}, "assistantProviderPreviewVersion")) && !providerModelApprovalPreviewIsValid(summary)
    || agentConfigurationApprovalActionIsKnown(summary?.assistantAction) && !agentConfigurationApprovalPreviewIsValid(summary)
    || launcherTeamActionIsKnown(summary?.assistantAction) && !launcherTeamPreviewIsValid(summary)
    || summary?.assistantAction === "team_run" && !teamRunPreviewIsValid(summary)
    || summary?.assistantAction === "agent_create" && !launcherAgentCreatePreviewIsValid(summary)
    || summary?.assistantAction === "agent_purge" && !agentPurgePreviewIsValid(summary)
    || summary?.assistantAction === "agent_purge_batch" && !agentPurgeBatchPreviewIsValid(summary)
    || summary?.assistantAction === "agent_archive" && !agentArchivePreviewIsValid(summary)
    || summary?.assistantAction === "authorization_upgrade" && !authorizationUpgradePreviewIsValid(summary)
    || summary?.assistantAction === "authorization_recover" && !authorizationRecoverPreviewIsValid(summary)
    || summary?.assistantAction === "dispatch_write" && !dispatchWritePreviewIsValid(summary)
    || summary?.assistantAction === "project_lifecycle" && !projectLifecyclePreviewIsValid(summary)
    || summary?.assistantAction === "platform_cleanup_execute" && !platformCleanupExecutePreviewIsValid(summary)
    || summary?.assistantAction === "branch_cleanup_execute" && !branchCleanupExecutePreviewIsValid(summary)
    || summary?.assistantAction === "operator_image_upload" && !operatorImageUploadPreviewIsValid(summary)
    || summary?.assistantAction === "browser_interact" && !browserInteractPreviewIsValid(summary)
    || ["preference_proposal_accept", "preference_proposal_reject"].includes(String(summary?.assistantAction)) && !preferenceProposalPreviewIsValid(summary)
    || summary?.assistantAction === "reminder_handoff_recover" && !recoveryPreviewIsValid(summary));
}

// Decode only JSON string tokens: parsing and reserializing the whole object
// would round large integers. Escape invisible direction controls for review.
function readableApprovalJson(source: string): string {
  return source.replace(/"(?:\\.|[^"\\])*"/g, token => JSON.stringify(JSON.parse(token))
    .replace(/[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]/g, char => `\\u${char.charCodeAt(0).toString(16).padStart(4, "0")}`));
}

type ComposerSnapshot = { draft: string; outstanding: LauncherAssistantSubmission | null; acceptedTurnId: string; queuedAcceptance: LauncherAssistantQueuedAcceptance | null; continuation?: PersistedLauncherContinuation; attachments?: ComposerImageAttachment[]; references?: SessionReferenceAttachment[]; questionDraft?: LauncherAssistantQuestionDraft | null };

export { resolveAssistantSecretRequest, type AssistantSecretRequest } from "../chat/assistantSecretRequest";

export function LauncherAssistantRoute({ embedded = false, navigationOwned = false, computerRequested = false, entryIntent, onControlContinuationReady, onOpenModelSettings }: {
  embedded?: boolean; navigationOwned?: boolean; computerRequested?: boolean;
  entryIntent?: { key: string; title: string; label: string; message: string };
  onControlContinuationReady?: (control: LauncherControlContinuation | null) => void;
  onOpenModelSettings?: () => void;
}) {
  useLauncherThemeControl();
  const client = useQueryClient();
  const { lang } = useShellI18n();
  const copy = COPY[lang];
  const taskNoticeOwner = useLauncherTasks();
  const approvalNavigation = useLauncherApprovalTarget();
  // The Launcher control surface embeds the assistant page fully expanded; the
  // native floating window keeps its collapsed pet stage until the operator
  // explicitly expands it.
  const [expanded, setExpanded] = useState(embedded);
  const [themeSyncState, setThemeSyncState] = useState<"applied" | "local" | "conflict" | "unknown" | "unavailable">("applied");
  const [themePending, setThemePending] = useState(false);
  const themeGate = useRef(false);
  useEffect(() => subscribeWorkbenchThemeSync(setThemeSyncState), []);
  const [computerOpen, setComputerOpen] = useState(computerRequested);
  const [dismissedEntry, setDismissedEntry] = useState("");
  useEffect(() => { if (computerRequested) setComputerOpen(true); }, [computerRequested]);
  const [visible, setVisible] = useState(() => document.visibilityState !== "hidden");
  const [epoch, setEpoch] = useState(0);
  const epochRef = useRef(0);
  const mounted = useRef(true);
  // Restore the lifetime guard before query observers subscribe again during
  // StrictMode effect replay; otherwise the first guarded read aborts locally.
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const sending = useRef<{ submission: LauncherAssistantSubmission } | null>(null);
  const requestReadbackGate = useRef(false);
  const resizing = useRef(false);
  const outstanding = useRef<LauncherAssistantSubmission | null>(null);
  const [draft, setDraft] = useState("");
  const [questionDraft, setQuestionDraft] = useState<(LauncherAssistantQuestionDraft & { sessionId: string }) | null>(null);
  const questionDraftRef = useRef(questionDraft);
  const [answeredQuestion, setAnsweredQuestion] = useState<{ sessionId: string; id: string; turnId: string } | null>(null);
  const [attachments, setAttachments] = useState<ComposerImageAttachment[]>([]);
  const [visibleMessageIds, setVisibleMessageIds] = useState<string[]>([]);
  const attachmentsRef = useRef<ComposerImageAttachment[]>([]);
  const [composerReferences, setComposerReferences] = useState<SessionReferenceAttachment[]>([]);
  const composerReferencesRef = useRef<SessionReferenceAttachment[]>([]);
  const uploadGate = useRef(false);
  const draftRef = useRef("");
  const dragStateRef = useRef<DesktopPetDragState | null>(null);
  const dragBridgeRef = useRef<DesktopPetWindowDragBridge | null>(desktopPetWindowDragBridge());
  const pendingDragPointRef = useRef<DesktopPetDragPoint | null>(null);
  const dragFrameRef = useRef<number | null>(null);
  const nativeDragActiveRef = useRef(false);
  const suppressClickRef = useRef(false);
  const [sendPending, setSendPending] = useState(false);
  const [resizePending, setResizePending] = useState(false);
  const [sendUnconfirmed, setSendUnconfirmed] = useState(false);
  const [continuationUnconfirmed, setContinuationUnconfirmed] = useState(false);
  const [continuationFeedback, setContinuationFeedback] = useState("");
  const [continuationReadbackPending, setContinuationReadbackPending] = useState(false);
  const [recoverySaveFailed, setRecoverySaveFailed] = useState(false);
  const [hostRestartConfirmationScope, setHostRestartConfirmationScope] = useState<string | null>(null);
  const [hostRestartPending, setHostRestartPending] = useState(false);
  const [hostRestartFeedback, setHostRestartFeedback] = useState("");
  const hostRestartGate = useRef(false);
  // The unknown-outcome state keeps the backend's own message (bounded) next to
  // the conservative banner instead of silently discarding it.
  const [sendUnknownDetail, setSendUnknownDetail] = useState("");
  const [feedback, setFeedback] = useState("");
  const dawnGate = useRef(false);
  const [dawnPending, setDawnPending] = useState(false);
  const [dawnConfirmation, setDawnConfirmation] = useState<LauncherDawnConfirmation | null>(null);
  const launcherGate = useRef(false);
  const [launcherPending, setLauncherPending] = useState(false);
  const [acceptedTurnId, setAcceptedTurnId] = useState("");
  const [queuedAcceptance, setQueuedAcceptance] = useState<LauncherAssistantQueuedAcceptance | null>(null);
  const approvalGate = useRef(false);
  const [approvalPending, setApprovalPending] = useState(false);
  const [approvalError, setApprovalError] = useState("");
  const [boundPreview, setBoundPreview] = useState<{ key: string; value: LauncherDispatchApprovalPreview } | null>(null);
  const [previewAttempt, setPreviewAttempt] = useState(0);
  const [previewError, setPreviewError] = useState<{ key: string; message: string } | null>(null);
  const [decidedDispatchKey, setDecidedDispatchKey] = useState("");
  const controlGate = useRef(false);
  const refreshedTerminal = useRef<{ sessionId: string; turnId: string } | null>(null);
  const [controlPendingMode, setControlPendingMode] = useState<"" | "stop" | "continue">("");
  const controlPending = Boolean(controlPendingMode);
  // First-failure timestamp of the never-succeeded status read. query.state only
  // exposes the LAST error time, and the backoff must grow across failures, so
  // the wait start is held here and reset once any status read succeeds.
  const backendWaitStartedAt = useRef<number | null>(null);
  const [backendWaitTimedOut, setBackendWaitTimedOut] = useState(false);
  const status = useQuery({
    queryKey: ["launcher-assistant", "status"], queryFn: () => readLauncherManagementStatus(() =>
      client.getQueryData(["launcher-assistant", "status"])),
    retry: false, staleTime: 0,
    refetchInterval: query => {
      // Cold boot: before the first successful status read, keep probing for the
      // workbench backend with a backoff cadence so a late backend start is
      // joined without any manual refresh. Bridge absence and explicit host
      // failures are permanent until the page or host changes, and the bounded
      // cold-boot window stops instead of claiming to start forever.
      if (!query.state.data) {
        const error = query.state.error;
        if (error && launcherAssistantInitialStatusState(error, false) !== "waiting-backend") return false;
        return launcherAssistantBackendWaitNextDelay(backendWaitStartedAt.current, Date.now());
      }
      return expanded && visible ? 10_000 : false;
    },
  });
  const reportReadGate = useRef(false);
  const [reportsReadPending, setReportsReadPending] = useState(false);
  const [reportsReadFailed, setReportsReadFailed] = useState(false);
  const subscriptions = status.data?.conversations;
  async function markReportBatchRead() {
    if (reportReadGate.current || subscriptions?.state !== "ready" || !subscriptions.unreadIds.length) return;
    reportReadGate.current = true;
    setReportsReadPending(true);
    setReportsReadFailed(false);
    try {
      await markLauncherConversationReportsRead(subscriptions.unreadIds);
      if (mounted.current) await status.refetch();
    } catch {
      if (mounted.current) setReportsReadFailed(true);
    } finally {
      reportReadGate.current = false;
      if (mounted.current) setReportsReadPending(false);
    }
  }

  const managementPermission = useLauncherManagementPermission(status.data, lang);
  // A manual retry is a real status read, not a copy change. It opens a fresh
  // bounded automatic-wait window and keeps the in-flight state visible until
  // the query settles. `cancelRefetch` also replaces a first read that hangs.
  const statusRetryGate = useRef(false);
  const [statusRetryPending, setStatusRetryPending] = useState(false);
  const [statusRetryFeedback, setStatusRetryFeedback] = useState("");
  useEffect(() => {
    // A fresh poll failure invalidates an older success note, but must not wipe
    // the explicit failure text produced by the retry that just settled.
    if (!status.isError) return;
    setStatusRetryFeedback(current => current === copy.statusRetrySuccess ? "" : current);
    setHostRestartFeedback(current => current === copy.restartAssistantSuccess ? "" : current);
  }, [status.isError, status.errorUpdatedAt, copy.statusRetrySuccess, copy.restartAssistantSuccess]);
  async function retryStatus(): Promise<boolean> {
    if (statusRetryGate.current) return false;
    statusRetryGate.current = true;
    backendWaitStartedAt.current = Date.now();
    setBackendWaitTimedOut(false);
    setFeedback("");
    setStatusRetryFeedback("");
    setHostRestartFeedback("");
    setStatusRetryPending(true);
    let recovered = false;
    try {
      // React Query otherwise reuses an in-flight first read forever. Cancel
      // its retryer first so the retry really issues another status request.
      await client.cancelQueries({ queryKey: ["launcher-assistant", "status"], exact: true });
      const result = await status.refetch({ cancelRefetch: true });
      recovered = result.isSuccess;
      // Status and the transcript have separate caches. A successful status
      // read alone must not leave the user staring at the old offline error.
      if (recovered && mounted.current && detail.isError && sessionId && result.data?.assistant.directSessionId === sessionId) {
        recovered = (await detail.refetch({ cancelRefetch: true })).isSuccess;
      }
      if (mounted.current) {
        setStatusRetryFeedback(recovered ? copy.statusRetrySuccess : copy.statusRetryFailed);
        if (recovered) setHostRestartConfirmationScope(null);
      }
    }
    catch { /* The query retains the failure and renders its diagnostic. */ }
    finally {
      statusRetryGate.current = false;
      if (mounted.current) setStatusRetryPending(false);
    }
    return recovered;
  }
  function openAssistantRestartConfirmation() {
    if (!hostRestartEligible || hostRestartGate.current || hostRestartPending) return;
    setHostRestartFeedback("");
    setHostRestartConfirmationScope(hostRestartFailureScope);
  }
  async function confirmAssistantRestart() {
    if (hostRestartGate.current || hostRestartPending || !hostRestartEligible
      || hostRestartConfirmationScope === null || hostRestartConfirmationScope !== hostRestartFailureScope) return;
    hostRestartGate.current = true;
    setHostRestartConfirmationScope(null);
    setHostRestartPending(true);
    setHostRestartFeedback("");
    try {
      // Probe the failing endpoint again. Another window may already have
      // recovered the host while this confirmation was open.
      const probe = launcherAssistantHostRestartEligible(status.error)
        ? await status.refetch({ cancelRefetch: true })
        : await detail.refetch({ cancelRefetch: true });
      if (!mounted.current) return;
      if (!launcherAssistantHostRestartEligible(probe.error)) {
        if (probe.isSuccess && detail.isError && launcherAssistantHostRestartEligible(status.error)) await detail.refetch();
        return;
      }
      const outcome = await restartAssistantHost("user_request");
      if (!mounted.current) return;
      if (!outcome) {
        setHostRestartFeedback(copy.restartAssistantNoBridge);
        setFeedback(copy.restartAssistantNoBridge);
        return;
      }
      if (!outcome.restarted) {
        const message = /^ASSISTANT_[A-Z_]+$/.test(outcome.state)
          ? launcherAssistantErrorText(new Error(outcome.state), lang)
          : copy.restartAssistantFailed;
        const visible = message || copy.restartAssistantFailed;
        setHostRestartFeedback(visible);
        setFeedback(visible);
        return;
      }
      const recovered = await retryStatus();
      if (mounted.current) {
        if (recovered) {
          setStatusRetryFeedback("");
          setHostRestartFeedback(copy.restartAssistantSuccess);
          setFeedback("");
        } else {
          setHostRestartFeedback(copy.restartAssistantReconnecting);
          setFeedback(copy.restartAssistantReconnecting);
        }
      }
    } catch {
      if (mounted.current) {
        setHostRestartFeedback(copy.restartAssistantFailed);
        setFeedback(copy.restartAssistantFailed);
      }
    } finally {
      hostRestartGate.current = false;
      if (mounted.current) setHostRestartPending(false);
    }
  }
  useEffect(() => {
    if (status.data) {
      backendWaitStartedAt.current = null;
      setBackendWaitTimedOut(false);
      return;
    }
    // Bridge absence and explicit host failures are permanent until the page
    // or host changes; they never enter the bounded cold-boot timer.
    if (status.isError && launcherAssistantInitialStatusState(status.error, false) !== "waiting-backend") {
      backendWaitStartedAt.current = null;
      setBackendWaitTimedOut(false);
      return;
    }
    if (!status.isPending && !status.isError && !statusRetryPending) return;
    const startedAt = backendWaitStartedAt.current ?? Date.now();
    backendWaitStartedAt.current = startedAt;
    const remaining = LAUNCHER_ASSISTANT_BACKEND_WAIT_LIMIT_MS - (Date.now() - startedAt);
    if (remaining <= 0) {
      setBackendWaitTimedOut(true);
      return;
    }
    const timer = setTimeout(() => {
      if (mounted.current) setBackendWaitTimedOut(true);
    }, remaining);
    return () => clearTimeout(timer);
  }, [status.isPending, status.isError, status.data, status.error, statusRetryPending, backendWaitTimedOut]);
  // Consecutive failed status polls. react-query resets its own failure counter
  // on every new fetch attempt, so the debounce count lives here: each new
  // error timestamp bumps it, any success resets it, and the state update
  // re-renders the banner region so the degrade tone tracks the current count.
  const [statusFailures, setStatusFailures] = useState(0);
  const statusOutcome = useRef("");
  useEffect(() => {
    const outcome = status.isError ? `e${status.errorUpdatedAt}` : `s${status.dataUpdatedAt}`;
    if (outcome === statusOutcome.current) return;
    statusOutcome.current = outcome;
    setStatusFailures(current => status.isError ? current + 1 : 0);
  }, [status.isError, status.errorUpdatedAt, status.dataUpdatedAt]);
  const sessionId = status.data?.assistant.directSessionId || "";
  const modelDisplay = launcherAssistantModelDisplay(status.data?.settings?.modelId, lang);
  const modelSetupState = status.data?.settings
    ? launcherAssistantModelSetupState(status.data.settings.modelId, status.data.settings.modelChoices)
    : "unknown";
  const modelSetupNeeded = modelSetupState === "unbound" || modelSetupState === "no-usable-model";
  const budget = useLauncherAssistantBudget(sessionId, status.data?.assistant.agentId || "", lang);
  const sessionIdRef = useRef(sessionId);
  sessionIdRef.current = sessionId;
  const reading = expanded && visible && Boolean(sessionId);
  const observingOwnSession = visible && Boolean(sessionId);
  const readingAssets = reading && status.data?.operatorAssetsVersion === 1;
  const assetQueryPrefix = ["launcher-assistant", "operator-asset"];
  const assetRevisions = status.data?.operatorAssetRevisions;
  const previousAssetRevisions = useRef<{ sessionId: string; avatar: string | null; background: string | null } | null>(null);
  useEffect(() => {
    if (!sessionId) { previousAssetRevisions.current = null; return; }
    if (!assetRevisions) {
      if (previousAssetRevisions.current?.sessionId !== sessionId) previousAssetRevisions.current = null;
      return;
    }
    const previous = previousAssetRevisions.current;
    previousAssetRevisions.current = { sessionId, ...assetRevisions };
    if (!previous || previous.sessionId !== sessionId) return;
    for (const kind of ["avatar", "background"] as const) {
      if (previous[kind] !== assetRevisions[kind]) {
        void client.invalidateQueries({ queryKey: ["launcher-assistant", "operator-asset", kind, sessionId], exact: true });
      }
    }
  }, [client, sessionId, assetRevisions?.avatar, assetRevisions?.background]);
  const avatar = useQuery({
    queryKey: [...assetQueryPrefix, "avatar", sessionId],
    queryFn: ({ signal }) => getLauncherOperatorAsset("avatar", { signal }),
    enabled: readingAssets, retry: false, staleTime: Infinity,
  });
  const background = useQuery({
    queryKey: [...assetQueryPrefix, "background", sessionId],
    queryFn: ({ signal }) => getLauncherOperatorAsset("background", { signal }),
    enabled: readingAssets, retry: false, staleTime: Infinity,
  });
  const assistantAvatarPrefix = ["launcher-assistant", "assistant-avatar"];
  const assistantAgentId = status.data?.assistant.agentId || "";
  const readingAssistantAvatar = reading && status.data?.assistantAvatarVersion === 1 && Boolean(assistantAgentId);
  const assistantAvatar = useQuery({
    queryKey: [...assistantAvatarPrefix, sessionId, assistantAgentId, status.data?.assistantAvatarRevision],
    queryFn: ({ signal }) => getLauncherAssistantAvatar(assistantAgentId, { signal }),
    enabled: readingAssistantAvatar, retry: false, staleTime: 0,
  });
  useEffect(() => {
    if (readingAssistantAvatar) return;
    void client.cancelQueries({ queryKey: ["launcher-assistant", "assistant-avatar"] });
    void client.invalidateQueries({ queryKey: ["launcher-assistant", "assistant-avatar"], refetchType: "none" });
  }, [client, readingAssistantAvatar]);
  useEffect(() => () => {
    void client.cancelQueries({ queryKey: ["launcher-assistant", "assistant-avatar"] });
    void client.invalidateQueries({ queryKey: ["launcher-assistant", "assistant-avatar"], refetchType: "none" });
  }, [client]);
  const composerKey = ["launcher-assistant", "composer", sessionId];
  const detailKey = ["launcher-assistant", "detail", sessionId];
  const supportsSubmissionReceipt = status.data?.submissionReceiptVersion === 1;
  function submissionReceiptOptions(requestId: string) {
    return {
      queryKey: ["launcher-assistant", "submission-receipt", sessionId, requestId],
      queryFn: () => getLauncherAssistantSubmissionReceipt(sessionId, requestId),
      networkMode: "always" as const,
      retry: false as const,
      staleTime: 0,
    };
  }
  const submitReadbackRuntime = {
    detailQueryKey: (id: string) => ["launcher-assistant", "detail", id],
    readDetail: async (id: string, signal: AbortSignal) => {
      signal.throwIfAborted();
      const result = await getLauncherAssistantDetail(id);
      signal.throwIfAborted();
      return result;
    },
    mergeDetail: mergeSessionSubmitDetail,
  };
  function submissionPaint(submission: LauncherAssistantSubmission): OptimisticUserMessageInput {
    return { sessionId, clientSubmissionId: submission.requestId, content: submission.message,
      attachmentIds: submission.attachmentIds, references: submission.references,
      attachments: attachmentsRef.current.filter(item => submission.attachmentSnapshotIds?.includes(item.id) && item.artifactId).map(item => ({
        artifactId: item.artifactId!, filename: item.file.name, contentType: item.file.type,
        sizeBytes: item.file.size, kind: item.kind === "secret" ? "user_secret" : item.kind === "image" ? "user_image" : "user_document", status: "ready",
        url: "", imageUrl: "", downloadUrl: "",
      })) };
  }
  function saveComposer(patch: Partial<ComposerSnapshot>) {
    client.setQueryDefaults(composerKey, { gcTime: Infinity });
    const previous = client.getQueryData<ComposerSnapshot>(composerKey);
    const next = { draft: "", outstanding: null, acceptedTurnId: "", queuedAcceptance: null, ...previous, ...patch };
    const persisted = saveLauncherComposer(sessionId, embedded ? "embedded" : "floating", next);
    client.setQueryData<ComposerSnapshot>(composerKey, next);
    setRecoverySaveFailed(!persisted);
    return persisted;
  }
  function acceptQuestionAnswer(submission: LauncherAssistantSubmission): Partial<ComposerSnapshot> {
    const question = submission.answerQuestion;
    if (!question || sessionIdRef.current !== sessionId) return {};
    setAnsweredQuestion({ sessionId, id: question.id, turnId: question.turnId });
    const current = questionDraftRef.current;
    if (current?.sessionId !== sessionId || current.question.id !== question.id
      || current.question.turnId !== question.turnId || current.value.trim() !== submission.message) return {};
    questionDraftRef.current = null;
    setQuestionDraft(null);
    return { questionDraft: null };
  }
  useEffect(() => {
    if (!sessionId) return;
    const key = ["launcher-assistant", "composer", sessionId];
    const cached = client.getQueryData<ComposerSnapshot>(key);
    const stored = cached ? null : loadLauncherComposer(sessionId, embedded ? "embedded" : "floating");
    const saved: ComposerSnapshot | null = cached ?? (stored
      ? { ...stored, attachments: restoreLauncherComposerAttachments(stored.attachments) }
      : null);
    if (!cached && saved) {
      client.setQueryDefaults(key, { gcTime: Infinity });
      client.setQueryData<ComposerSnapshot>(key, saved);
    }
    draftRef.current = saved?.draft || "";
    setDraft(draftRef.current);
    attachmentsRef.current = (saved?.attachments || []).map(item => item.uploadStatus === "uploading" ? { ...item, uploadStatus: "pending" } : item);
    setAttachments(attachmentsRef.current);
    composerReferencesRef.current = saved?.references || [];
    setComposerReferences(composerReferencesRef.current);
    outstanding.current = saved?.outstanding || null;
    // A transport callback from the previous Session may still arrive. Its
    // durable outstanding request remains with that Session, but it must not
    // keep this Session's answer locked or retire a newer flight.
    sending.current = null;
    setSendPending(false);
    setSendUnknownDetail("");
    setFeedback("");
    const recoveredQuestionDraft = saved?.questionDraft ?? (saved?.outstanding?.answerQuestion
      ? { question: saved.outstanding.answerQuestion, value: saved.outstanding.message } : null);
    questionDraftRef.current = recoveredQuestionDraft ? { ...recoveredQuestionDraft, sessionId } : null;
    setQuestionDraft(questionDraftRef.current);
    setAnsweredQuestion(null);
    setSendUnconfirmed(Boolean(saved?.outstanding));
    setContinuationUnconfirmed(Boolean(saved?.continuation && !saved.continuation.accepted));
    setContinuationFeedback("");
    setContinuationReadbackPending(false);
    setRecoverySaveFailed(false);
    setAcceptedTurnId(saved?.acceptedTurnId || "");
    setQueuedAcceptance(saved?.queuedAcceptance || null);
  }, [client, sessionId, embedded]);
  // Restored chips start with an empty preview (the blob: URL is unrecoverable);
  // refill each from its already-uploaded artifact through the read IPC, so a
  // reload keeps the tray usable without re-uploading anything. Secret chips
  // are skipped: their `sec_` reference has no readable bytes here, and the
  // read verb must never become a value-fetch channel.
  useEffect(() => {
    if (!sessionId || status.data?.attachmentVersion !== 1) return;
    const targets = attachmentsRef.current.flatMap(item =>
      item.uploadStatus === "uploaded" && item.kind !== "secret" && item.artifactId && !item.previewUrl ? [{ id: item.id, artifactId: item.artifactId }] : []);
    if (!targets.length) return;
    let active = true;
    void (async () => {
      for (const target of targets) {
        try {
          const previewUrl = await readLauncherAttachment(target.artifactId);
          if (!active || sessionIdRef.current !== sessionId) return;
          if (!attachmentsRef.current.some(item => item.id === target.id && !item.previewUrl)) continue;
          updateAttachments(attachmentsRef.current.map(item => item.id === target.id ? { ...item, previewUrl } : item));
        } catch { /* a chip keeps its filename without a thumbnail; sending still works */ }
      }
    })();
    return () => { active = false; };
  }, [sessionId, status.data?.attachmentVersion]);
  // Last host-pushed session event (any type, heartbeats included). A ref, not
  // state: react-query reads it on each interval computation and an event must
  // never re-render the page by itself. Null when no push channel ever spoke,
  // which keeps the 2s active cadence bit-for-bit identical to a shell without it.
  const sseAliveAt = useRef<number | null>(null);
  // The key deliberately excludes the visibility/epoch counter: swapping the key
  // drops the cached conversation for a frame, `{detail.data ? ...}` flips to
  // the loading shell and unmounts the chat view (resetting its expansion
  // state). A visibility restore refreshes this query in place instead.
  const detail = useQuery({
    queryKey: ["launcher-assistant", "detail", sessionId],
    queryFn: async ({ signal }) => {
      const result = await getLauncherAssistantDetail(sessionId);
      signal.throwIfAborted();
      return mergeSessionSubmitDetail(client.getQueryData<SessionDetail>(["launcher-assistant", "detail", sessionId]), result);
    },
    // A hidden window must keep the self-healing readback alive for an
    // outstanding send, so these are states (not the outstanding ref): an
    // in-flight send or an epoch-preempted ACK can land while already hidden.
    enabled: observingOwnSession || sendPending || sendUnconfirmed, retry: false,
    refetchInterval: query => {
      const continuation = client.getQueryData<ComposerSnapshot>(composerKey)?.continuation;
      const requests = [supportsSubmissionReceipt && sendUnconfirmed ? "" : outstanding.current?.requestId,
        continuation && !continuation.accepted ? continuation.requestId : ""]
        .filter((id): id is string => Boolean(id));
      // The enabled query supplies one recovery read. Missing data alone is
      // not a reason for an idle/error loop without known outstanding work.
      if (!query.state.data && !acceptedTurnId && !queuedAcceptance && !requests.length) return false;
      return launcherAssistantPollInterval(observingOwnSession, query.state.data, acceptedTurnId, queuedAcceptance, requests,
        { sseHealthy: launcherAssistantSseHealthy(sseAliveAt.current, Date.now()) });
    },
    // Interval refetches pause in the background by default; an outstanding
    // send opts in so the hidden-window fallback poll (the 10s readback) runs.
    refetchIntervalInBackground: sendPending || sendUnconfirmed,
  });
  const receiptRequestId = supportsSubmissionReceipt && sendUnconfirmed ? outstanding.current?.requestId || "" : "";
  const submissionReceipt = useQuery({
    ...submissionReceiptOptions(receiptRequestId),
    enabled: Boolean(sessionId && receiptRequestId),
    refetchInterval: query => query.state.data ? false : 2_000,
    refetchIntervalInBackground: true,
  });
  const sessionStream = useMemo(() => createLauncherAssistantStream(sessionId), [sessionId]);
  const [activeLayer, setActiveLayer] = useState<ActiveTurnLayerState>();
  const latestDetail = useRef(detail.data);
  latestDetail.current = detail.data;
  const historyGate = useRef(false);
  const [earlierMessagesLoading, setEarlierMessagesLoading] = useState(false);
  async function loadEarlierMessages() {
    const cursor = latestDetail.current?.messageWindow?.nextBeforeMessageIndex;
    if (historyGate.current || !sessionId || !cursor) return;
    historyGate.current = true;
    setEarlierMessagesLoading(true);
    try {
      const page = await getLauncherAssistantDetail(sessionId, cursor);
      if (mounted.current && sessionIdRef.current === sessionId) {
        client.setQueryData<SessionDetail>(["launcher-assistant", "detail", sessionId], previous => mergeSessionDetailMessageWindow(previous, page));
      }
    } catch (error) { if (mounted.current && sessionIdRef.current === sessionId) setFeedback(errorMessage(error, lang)); }
    finally { historyGate.current = false; if (mounted.current) setEarlierMessagesLoading(false); }
  }
  useEffect(() => {
    if (!observingOwnSession) return;
    let active = true;
    let refreshEpoch = 0;
    // Capability-detected: an older shell yields null and nothing changes. Any
    // frame proves the channel alive; only this session's authoritative snapshot
    // (or a delta that explicitly finished) invalidates detail, after which the
    // existing full-detail readback effects below re-run unchanged. Bursts are
    // left to react-query's own dedupe; the host already throttles snapshots.
    const unsubscribe = subscribeLauncherAssistantSessionEvent(event => {
      if (!active) return;
      sseAliveAt.current = Date.now();
      if (event.sessionId !== sessionId) return;
      const incomingEpoch = event.connectionEpoch ?? 0;
      const changedEpoch = incomingEpoch > refreshEpoch;
      refreshEpoch = Math.max(refreshEpoch, incomingEpoch);
      const result = sessionStream.apply(event, latestDetail.current);
      setActiveLayer(result.layer);
      // The stream owns stale/retired-epoch rejection as well as refresh needs.
      if (!result.needsRefresh) return;
      const filter = { queryKey: ["launcher-assistant", "detail", sessionId], exact: true };
      const refresh = () => client.invalidateQueries(filter, { cancelRefetch: false });
      if (changedEpoch) {
        // Even the initial no-cache read predates this connection. Discard its
        // result before starting a new read; same-epoch bursts reuse that read.
        void client.cancelQueries(filter).then(() => {
          if (active && refreshEpoch === incomingEpoch) return refresh();
        });
      } else {
        void refresh();
      }
    });
    if (!unsubscribe) return;
    return () => { active = false; unsubscribe(); };
  }, [client, observingOwnSession, sessionId, sessionStream]);
  useEffect(() => {
    setActiveLayer(detail.data ? sessionStream.reconcile(detail.data) : undefined);
  }, [detail.data, detail.dataUpdatedAt, sessionStream]);
  useEffect(() => {
    const submission = outstanding.current;
    if (!submission) return;
    const receipt = submission.requestId === receiptRequestId ? submissionReceipt.data : null;
    const queuedReceipt = receipt?.queuedTurnId
      ? { id: receipt.queuedTurnId, clientSubmissionId: submission.requestId, observed: false } : null;
    const recovered = launcherAssistantRequestReadback(detail.data, submission.requestId)
      ?? (receipt ? { turnId: receipt.turnId, queuedAcceptance: queuedReceipt } : null);
    if (!recovered) return;
    const turnInactive = receipt?.turnActive === false && receipt.turnId === recovered.turnId;
    const awaitingTurnId = turnInactive ? "" : recovered.turnId;
    appendStoredPromptHistoryEntry(submission.message);
    client.setQueryData<SessionDetail>(detailKey, previous => acceptSessionSubmit(previous, submissionPaint(submission), {
      turnId: recovered.turnId, queuedTurnId: recovered.queuedAcceptance?.id,
    }));
    setActiveLayer(turnInactive ? sessionStream.rejectSubmission(submission.requestId)
      : sessionStream.acceptSubmission(submission.requestId, recovered.turnId, Boolean(recovered.queuedAcceptance)));
    // A collapse may invalidate the transport ACK epoch. Only exact native
    // submission evidence may retire that original request, preserving new B.
    outstanding.current = null;
    if (sending.current?.submission === submission) {
      sending.current = null;
      setSendPending(false);
    }
    clearAcceptedAttachments(submission);
    clearAcceptedReferences(submission);
    const remainingDraft = !submission.preserveDraft && draftRef.current === (submission.draftSnapshot ?? submission.message) ? "" : draftRef.current;
    draftRef.current = remainingDraft;
    saveComposer({ draft: remainingDraft, outstanding: null, acceptedTurnId: awaitingTurnId,
      queuedAcceptance: recovered.queuedAcceptance, ...acceptQuestionAnswer(submission) });
    setDraft(remainingDraft);
    setAcceptedTurnId(awaitingTurnId);
    setQueuedAcceptance(recovered.queuedAcceptance);
    setSendUnconfirmed(false);
    setSendUnknownDetail("");
    if (receipt) void detail.refetch({ cancelRefetch: false });
  }, [client, detail.data, receiptRequestId, sessionId, submissionReceipt.data]);
  const terminalTurnId = detail.data?.lastTurnTerminalTurnId?.trim() || "";
  const terminalOutcome = detail.data ? resolveSessionActivity(detail.data).outcome : "";
  useEffect(() => {
    if (!observingOwnSession || !terminalTurnId || !terminalOutcome) return;
    if (refreshedTerminal.current?.sessionId === sessionId && refreshedTerminal.current.turnId === terminalTurnId) return;
    refreshedTerminal.current = { sessionId, turnId: terminalTurnId };
    // Native tools can update identity/preferences during a Turn. Refresh their
    // owning query once that exact Turn settles, without introducing idle polls.
    void client.invalidateQueries({ queryKey: ["launcher-assistant", "status"], exact: true });
    void client.invalidateQueries({ queryKey: queryKeys.configPublic(), exact: true });
    void client.invalidateQueries({ queryKey: [launcherConversationApi.cacheKey, "config"], exact: true });
    void client.invalidateQueries({ queryKey: ["launcher-assistant", "operator-asset"] });
    void client.invalidateQueries({ queryKey: launcherAssistantBudgetQueryKey(status.data?.assistant.agentId || "", sessionId), exact: true });
  }, [client, observingOwnSession, sessionId, terminalOutcome, terminalTurnId]);
  const approvals = useQuery({
    queryKey: ["launcher-assistant", "approvals", sessionId, epoch],
    queryFn: async ({ signal }) => {
      const result = await getLauncherAssistantApprovals(sessionId);
      signal.throwIfAborted();
      return result;
    },
    // The visible collapsed character must notice its own native approvals too.
    enabled: observingOwnSession, retry: false,
    refetchInterval: query => query.state.data?.some(request => request.status === "pending") && observingOwnSession
      ? 2_000 : launcherAssistantPollInterval(observingOwnSession, detail.data, acceptedTurnId, queuedAcceptance),
    refetchIntervalInBackground: false,
  });
  const approval = approvals.data?.find(request => request.status === "pending"
    && request.sessionId === sessionId && request.agentId === status.data?.assistant.agentId);
  const queueReadback = launcherAssistantQueueReadback(detail.data, queuedAcceptance);
  useEffect(() => {
    if (queueReadback.receipt === queuedAcceptance && !queueReadback.admittedTurnId) return;
    setQueuedAcceptance(queueReadback.receipt);
    if (queueReadback.admittedTurnId) setAcceptedTurnId(queueReadback.admittedTurnId);
    client.setQueryData<ComposerSnapshot>(["launcher-assistant", "composer", sessionId], previous => previous ? {
      ...previous, queuedAcceptance: queueReadback.receipt,
      acceptedTurnId: queueReadback.admittedTurnId || previous.acceptedTurnId,
    } : previous);
  }, [client, queueReadback.receipt, queueReadback.admittedTurnId, queuedAcceptance, sessionId]);

  useEffect(() => {
    if (!acceptedTurnId || (detail.data?.activeTurnId !== acceptedTurnId && detail.data?.lastTurnTerminalTurnId !== acceptedTurnId)) return;
    setAcceptedTurnId("");
    client.setQueryData<ComposerSnapshot>(["launcher-assistant", "composer", sessionId], previous => previous
      ? { ...previous, acceptedTurnId: "" } : previous);
  }, [acceptedTurnId, client, detail.data?.activeTurnId, detail.data?.lastTurnTerminalTurnId, sessionId]);
  useEffect(() => {
    const saved = client.getQueryData<ComposerSnapshot>(["launcher-assistant", "composer", sessionId]);
    const attempt = saved?.continuation;
    if (!detail.data || !attempt || attempt.accepted) return;
    const evidence = findSubmitAcceptanceEvidence(detail.data, attempt.requestId);
    const turnId = evidence ? exactAcceptedSubmitTurnId(detail.data, attempt.requestId, evidence) : "";
    if (!turnId) return;
    if (attempt.expected.agentId !== assistantAgentId) return;
    saveComposer({ continuation: { ...attempt, accepted: true }, acceptedTurnId: turnId });
    setContinuationUnconfirmed(false);
    setContinuationFeedback("");
    setContinuationReadbackPending(false);
    setAcceptedTurnId(turnId);
    setFeedback("");
  }, [client, detail.data, sessionId]);
  const dispatchReadIdentity = JSON.stringify([assistantAgentId, sessionId, epoch]);
  const readableDispatch = useRef("");
  readableDispatch.current = reading ? dispatchReadIdentity : "";
  const dispatches = useQuery({
    queryKey: ["launcher-assistant", "dispatches", assistantAgentId, sessionId, epoch],
    queryFn: async ({ signal }) => {
      const result = await readLauncherAssistantTaskSource(JSON.stringify([assistantAgentId, sessionId]), signal,
        getLauncherAssistantDispatches, () => mounted.current && document.visibilityState !== "hidden"
          && readableDispatch.current === dispatchReadIdentity);
      signal.throwIfAborted();
      // Same 50-row ceiling as the personal-assistant dispatch feed; the host
      // request shape owns no limit field, so the route bounds what it retains.
      return result.slice(0, LAUNCHER_ASSISTANT_DISPATCH_LIMIT);
    },
    enabled: reading, retry: false,
    refetchInterval: query => reading && query.state.data?.some(row => row.receipt?.shouldPoll)
      ? 2_000 : launcherAssistantPollInterval(reading, detail.data),
    refetchIntervalInBackground: false,
  });
  // The native approval dialog owns global shortcuts, so show exactly one
  // request at a time and give the assistant's own session priority.
  const selectedApprovalTarget = embedded ? approvalNavigation?.target : null;
  const dispatchApproval = approval ? undefined : selectedApprovalTarget
    ? resolveLauncherApprovalTarget(selectedApprovalTarget, dispatches.isError ? [] : dispatches.data ?? [], assistantAgentId, sessionId)
    : dispatches.data?.flatMap(row => (row.receipt?.pendingApprovals ?? []).map(request => ({ row, request })))[0];
  const dispatchPreviewKey = dispatchApproval && reading ? JSON.stringify([epoch, dispatchApproval.row.dispatchId,
    dispatchApproval.row.nativeTaskId, dispatchApproval.row.agentId, dispatchApproval.request.approvalId, dispatchApproval.request.toolName,
    selectedApprovalTarget?.nonce]) : "";
  useEffect(() => {
    let active = true;
    setBoundPreview(null);
    setPreviewError(null);
    if (dispatchApproval && dispatchPreviewKey) {
      void previewLauncherDispatchApproval(dispatchApproval.row, dispatchApproval.request).then(value => {
        if (active) setBoundPreview({ key: dispatchPreviewKey, value });
      }).catch(() => { if (active) setPreviewError({ key: dispatchPreviewKey, message: lang === "zh" ? "完整操作暂不可核对，请刷新回执。" : "Complete action preview unavailable; refresh the receipt." }); });
    }
    return () => { active = false; };
    // The scalar key captures identity without restarting on receipt polling.
  }, [dispatchPreviewKey, previewAttempt, lang]);
  const activeDispatchPreview = boundPreview?.key === dispatchPreviewKey && reading ? boundPreview.value : null;
  const activePreviewError = previewError?.key === dispatchPreviewKey && reading ? previewError.message : "";
  const canDeclineSummary = Boolean(dispatchApproval && activePreviewError && !approvalError
    && decidedDispatchKey !== dispatchPreviewKey && dispatchApproval.request.availableDecisions.includes("decline")
    && launcherDispatchDeclineRevisionIsValid(dispatchApproval.request.revision));

  useEffect(() => {
    // The transparent pet root belongs to the floating window only; the
    // Launcher control surface owns its own document chrome.
    if (!embedded) {
      document.documentElement.dataset.vibelutionDesktopPet = "true";
      document.body.dataset.vibelutionDesktopPet = "true";
    }
    function visibilityChanged() {
      const next = document.visibilityState !== "hidden";
      setVisible(next);
      if (next) {
        void status.refetch();
        // Refresh content in place: the detail key stays stable, because a key
        // swap drops the cached conversation for a frame and unmounts the chat
        // view (expansion state reset with it). The counter below only retires
        // in-flight transport ACKs and refreshes the small auxiliary queries.
        void client.invalidateQueries({ queryKey: ["launcher-assistant", "detail"] });
      }
      if (outstanding.current) setSendUnconfirmed(true);
      epochRef.current += 1;
      setEpoch(epochRef.current);
    }
    document.addEventListener("visibilitychange", visibilityChanged);
    return () => {
      epochRef.current += 1;
      document.removeEventListener("visibilitychange", visibilityChanged);
      if (!embedded) {
        delete document.documentElement.dataset.vibelutionDesktopPet;
        delete document.body.dataset.vibelutionDesktopPet;
      }
      finishWindowDrag();
      // Window lifecycle never owns a native turn or a dispatched task.
    };
    // embedded is a mount-time host constant (floating window vs Launcher page).
  }, [embedded]);

  function flushWindowDrag() {
    dragFrameRef.current = null;
    const point = pendingDragPointRef.current;
    pendingDragPointRef.current = null;
    if (point !== null && nativeDragActiveRef.current) {
      dragBridgeRef.current?.moveDesktopPetWindowDrag(point);
    }
  }

  function queueWindowDrag(point: DesktopPetDragPoint) {
    pendingDragPointRef.current = point;
    if (dragFrameRef.current === null) {
      dragFrameRef.current = window.requestAnimationFrame(flushWindowDrag);
    }
  }

  function finishWindowDrag(finalPoint?: DesktopPetDragPoint) {
    if (finalPoint) {
      pendingDragPointRef.current = finalPoint;
    }
    if (dragFrameRef.current !== null) {
      window.cancelAnimationFrame(dragFrameRef.current);
      dragFrameRef.current = null;
    }
    flushWindowDrag();
    if (nativeDragActiveRef.current) {
      dragBridgeRef.current?.endDesktopPetWindowDrag();
      nativeDragActiveRef.current = false;
    }
  }

  function beginCharacterDrag(event: ReactPointerEvent<HTMLButtonElement>) {
    if (event.button !== 0) {
      return;
    }
    suppressClickRef.current = false;
    dragStateRef.current = beginDesktopPetDrag(event.pointerId, {
      screenX: event.screenX,
      screenY: event.screenY,
    });
    event.currentTarget.setPointerCapture(event.pointerId);
  }

  function moveCharacterDrag(event: ReactPointerEvent<HTMLButtonElement>) {
    const current = dragStateRef.current;
    if (current === null) {
      return;
    }
    const update = updateDesktopPetDrag(current, event.pointerId, {
      screenX: event.screenX,
      screenY: event.screenY,
    });
    if (update === null) {
      return;
    }
    dragStateRef.current = update.state;
    if (!current.moved && update.state.moved) {
      suppressClickRef.current = true;
    }
    if (update.delta !== null) {
      event.preventDefault();
      const bridge = dragBridgeRef.current;
      if (!nativeDragActiveRef.current && bridge !== null) {
        bridge.beginDesktopPetWindowDrag(current.start);
        nativeDragActiveRef.current = true;
      }
      if (nativeDragActiveRef.current) {
        queueWindowDrag({ screenX: event.screenX, screenY: event.screenY });
      }
    }
  }

  function endCharacterDrag(event: ReactPointerEvent<HTMLButtonElement>) {
    const current = dragStateRef.current;
    if (current === null || current.pointerId !== event.pointerId) {
      return;
    }
    dragStateRef.current = null;
    finishWindowDrag({ screenX: event.screenX, screenY: event.screenY });
  }

  function cancelCharacterDrag(event: ReactPointerEvent<HTMLButtonElement>) {
    endCharacterDrag(event);
    suppressClickRef.current = false;
  }

  function characterClicked() {
    if (suppressClickRef.current) {
      suppressClickRef.current = false;
      return;
    }
    void openLauncher("conversation");
  }

  async function toggle() {
    // The embedded Launcher page never resizes a host window and never collapses.
    if (embedded || resizing.current || !status.data) return;
    resizing.current = true;
    setResizePending(true);
    setFeedback("");
    const requestEpoch = epochRef.current;
    try {
      await setLauncherAssistantExpanded(!expanded);
      if (!mounted.current || requestEpoch !== epochRef.current) return;
      epochRef.current += 1;
      setEpoch(epochRef.current);
      setExpanded(!expanded);
      if (expanded) {
        // Collapse cancels in-flight image reads and marks them stale without
        // starting an IPC request. Reopening reads the current native choice.
        void client.cancelQueries({ queryKey: assetQueryPrefix });
        void client.invalidateQueries({ queryKey: assetQueryPrefix, refetchType: "none" });
      }
      if (!expanded) void status.refetch();
      if (sending.current) setSendUnconfirmed(true);
    } catch (error) {
      if (mounted.current && requestEpoch === epochRef.current) setFeedback(errorMessage(error, lang));
    } finally {
      resizing.current = false;
      if (mounted.current) setResizePending(false);
    }
  }

  async function hide() {
    // The embedded Launcher page has no window to hide.
    if (embedded) return;
    try { await hideLauncherAssistant(); }
    catch (error) { if (mounted.current) setFeedback(errorMessage(error, lang)); }
  }

  async function openLauncher(destination: "conversation" | "projects" | "modelConnection" = "conversation") {
    if (launcherGate.current) return;
    launcherGate.current = true;
    setLauncherPending(true);
    setFeedback("");
    try {
      const opened = destination === "modelConnection"
        ? await openLauncherModelConnectionFromAssistant()
        : destination === "projects"
          ? await openLauncherProjectsFromAssistant()
          : await openLauncherConversationFromAssistant();
      if (!opened) throw new Error(destination === "projects"
        ? (lang === "zh" ? "未能打开项目管理，请重试。" : "Could not open projects. Try again.")
        : destination === "modelConnection"
          ? (lang === "zh" ? "未能打开模型连接，请重试。" : "Could not open model connection. Try again.")
          : (lang === "zh" ? "未能打开对话，请重试。" : "Could not open chat. Try again."));
    }
    catch (error) { if (mounted.current) setFeedback(errorMessage(error, lang)); }
    finally { launcherGate.current = false; if (mounted.current) setLauncherPending(false); }
  }

  function openModelConnectionSettings() {
    if (embedded && onOpenModelSettings) { onOpenModelSettings(); return; }
    void openLauncher("modelConnection");
  }

  const modelConfigGate = useRef(false);
  const [modelConfigPending, setModelConfigPending] = useState(false);
  async function changeModel(modelId: string) {
    if (modelConfigGate.current || !modelId || hasExecutionOwnership(resolveSessionActivity(latestDetail.current || {}).execution)) return;
    const expected = status.data?.assistant;
    modelConfigGate.current = true;
    setModelConfigPending(true);
    setFeedback("");
    try {
      const receipt = await setLauncherAssistantModel(modelId);
      const statusKey = ["launcher-assistant", "status"] as const;
      const current = client.getQueryData<LauncherAssistantStatus>(statusKey);
      if (!mounted.current || !expected || current?.assistant.agentId !== expected.agentId
        || current.assistant.directSessionId !== expected.directSessionId) return;
      // The native write receipt confirms the binding. An old in-flight poll
      // must not replace it, and a slow readback must not hold the model lock.
      await client.cancelQueries({ queryKey: statusKey, exact: true });
      client.setQueryData<LauncherAssistantStatus>(statusKey, value => {
        if (!value?.settings || value.assistant.agentId !== expected.agentId
          || value.assistant.directSessionId !== expected.directSessionId) return value;
        return { ...value, settings: { ...value.settings, modelId: receipt.modelId,
          supportsImageInput: value.settings.modelId === receipt.modelId ? value.settings.supportsImageInput : null } };
      });
      void client.invalidateQueries({ queryKey: statusKey, exact: true });
      void client.invalidateQueries({ queryKey: [launcherConversationApi.cacheKey, "config"], exact: true });
    } catch (error) { if (mounted.current) setFeedback(errorMessage(error, lang)); }
    finally { modelConfigGate.current = false; if (mounted.current) setModelConfigPending(false); }
  }

  const historyAttachments = useLauncherAttachmentHistory(detail.data?.messages || [], sessionId, reading && status.data?.attachmentVersion === 1, visibleMessageIds);

  function updateAttachments(next: ComposerImageAttachment[]) {
    attachmentsRef.current = next;
    setAttachments(next);
    saveComposer({ attachments: next });
  }
  function clearAcceptedAttachments(submission: LauncherAssistantSubmission) {
    const accepted = new Set(submission.attachmentSnapshotIds || []);
    if (!accepted.size) return;
    const remaining = attachmentsRef.current.filter(item => {
      if (!accepted.has(item.id)) return true;
      URL.revokeObjectURL(item.previewUrl);
      return false;
    });
    updateAttachments(remaining);
  }
  function addAttachments(files: FileList | File[]) {
    if (status.data?.attachmentVersion !== 1 || sendPending || sendUnconfirmed || uploadGate.current) return;
    const incoming = classifyComposerFiles(files);
    const merged = mergeComposerAttachmentsWithRejections(attachmentsRef.current, incoming.accepted);
    merged.rejected.forEach(item => URL.revokeObjectURL(item.previewUrl));
    updateAttachments(merged.attachments);
    if (incoming.rejected.length || merged.rejected.length) setFeedback(lang === "zh" ? "部分附件类型不支持、过大或超过数量限制。" : "Some attachments are unsupported, too large, or exceed the limit.");
    else setFeedback("");
  }
  // Privacy attachments: the dialog plaintext goes straight to the closed IPC
  // verb and only the `sec_` reference returns. The chip below carries the
  // masked display name and that reference — never the value — and is already
  // "uploaded", so submit includes sec_x in attachmentIds without any re-upload.
  const MAX_SECRET_ATTACHMENTS = 4;
  // Assistant `secret_request` receipts surface as a one-click banner near the
  // composer. Suppressed three ways: the operator dismissed that exact receipt,
  // a secret chip is already staged, or the receipt aged out of the newest
  // conversational position (resolveAssistantSecretRequest). A successful
  // attach retires the current request even if the chip is removed later.
  const resolvedSecretRequest = useMemo(() => resolveAssistantSecretRequest(detail.data), [detail.data]);
  const [dismissedSecretRequestKeys, setDismissedSecretRequestKeys] = useState<string[]>([]);
  useEffect(() => { setDismissedSecretRequestKeys([]); }, [sessionId]);
  const secretRequest = resolvedSecretRequest
    && !dismissedSecretRequestKeys.includes(resolvedSecretRequest.key)
    && !attachments.some(item => item.kind === "secret")
    ? resolvedSecretRequest : null;
  function dismissSecretRequest() {
    if (!resolvedSecretRequest) return;
    setDismissedSecretRequestKeys(current => current.includes(resolvedSecretRequest.key)
      ? current : [...current, resolvedSecretRequest.key]);
  }
  async function addSecretAttachment(input: ChatComposerSecretAttachmentInput): Promise<void> {
    if (status.data?.attachmentVersion !== 1 || sendPending || sendUnconfirmed || uploadGate.current) {
      throw new Error(lang === "zh" ? "当前不能添加隐私附件，请稍后再试。" : "A private attachment cannot be added right now.");
    }
    if (attachmentsRef.current.filter(item => item.kind === "secret").length >= MAX_SECRET_ATTACHMENTS) {
      throw new Error(lang === "zh" ? `隐私附件最多 ${MAX_SECRET_ATTACHMENTS} 个，请先移除一个再添加。` : `Up to ${MAX_SECRET_ATTACHMENTS} private attachments; remove one first.`);
    }
    const { attachmentId } = await uploadLauncherUserSecret(input.value, input.label);
    // Staged: retire the request banner too, durably (the chip alone would
    // resurrect the banner if the operator removed it before sending).
    dismissSecretRequest();
    // No display name falls back to the same generic mask label the history
    // bubble side uses for a label-less user_secret attachment.
    const displayName = (input.label || "").trim() || (lang === "zh" ? "隐私附件" : "Private attachment");
    const chipLabel = lang === "zh" ? `隐私 · ${displayName}` : `Private · ${displayName}`;
    updateAttachments([...attachmentsRef.current, {
      id: crypto.randomUUID(),
      file: new File([], chipLabel, { type: "application/octet-stream" }),
      filename: chipLabel,
      previewUrl: "",
      sizeBytes: 0,
      contentType: "application/octet-stream",
      kind: "secret",
      uploadStatus: "uploaded",
      artifactId: attachmentId,
    }]);
  }
  function removeAttachment(id: string) {
    if (sendPending || sendUnconfirmed || uploadGate.current) return;
    const item = attachmentsRef.current.find(row => row.id === id);
    if (item) URL.revokeObjectURL(item.previewUrl);
    updateAttachments(attachmentsRef.current.filter(row => row.id !== id));
  }
  // Reference chips (selection-quote message quotes today; session/knowledge
  // candidates await a session-list IPC verb). Same dedupe and cap as the chat
  // composer: six per turn, keyed by the reference's own id.
  function composerReferenceId(reference: SessionReferenceAttachment): string {
    return sessionReferenceId(reference);
  }
  function updateComposerReferences(next: SessionReferenceAttachment[]) {
    composerReferencesRef.current = next;
    setComposerReferences(next);
    saveComposer({ references: next });
  }
  function addComposerReference(reference: SessionReferenceAttachment) {
    if (sendPending || sendUnconfirmed || controlPending) return;
    const referenceId = composerReferenceId(reference);
    if (!referenceId) return;
    if (composerReferencesRef.current.some(item => composerReferenceId(item) === referenceId)) return;
    updateComposerReferences([...composerReferencesRef.current, reference].slice(-6));
  }
  function removeComposerReference(referenceId: string) {
    if (sendPending || sendUnconfirmed || controlPending) return;
    updateComposerReferences(composerReferencesRef.current.filter(item => composerReferenceId(item) !== referenceId));
  }
  function clearAcceptedReferences(submission: LauncherAssistantSubmission) {
    const sent = submission.references;
    if (!sent?.length) return;
    updateComposerReferences(composerReferencesRef.current.filter(item => !sent.some(reference => sameSubmittedReferenceSnapshot(item, reference))));
  }
  async function uploadAttachments(onlyId?: string): Promise<boolean> {
    if (uploadGate.current || status.data?.attachmentVersion !== 1 || !sessionId) return false;
    const uploadSessionId = sessionId;
    const targets = attachmentsRef.current.filter(item => (!onlyId || item.id === onlyId) && !(item.uploadStatus === "uploaded" && item.artifactId));
    if (!targets.length) return true;
    uploadGate.current = true;
    setSendPending(true);
    const ids = new Set(targets.map(item => item.id));
    updateAttachments(attachmentsRef.current.map(item => ids.has(item.id) ? { ...item, uploadStatus: "uploading" } : item));
    const results = await Promise.allSettled(targets.map(item => uploadLauncherAttachment(item.file)));
    const outcomes: ComposerAttachmentUploadOutcome[] = results.map((result, index) => result.status === "fulfilled"
      ? { id: targets[index].id, status: "uploaded", artifactId: result.value }
      : { id: targets[index].id, status: "failed", error: result.reason });
    const updateOutcomes = (items: ComposerImageAttachment[]) => applyComposerAttachmentUploadOutcomes(items, outcomes);
    if (sessionIdRef.current !== uploadSessionId || !mounted.current) {
      client.setQueryData<ComposerSnapshot>(["launcher-assistant", "composer", uploadSessionId], previous => previous
        ? { ...previous, attachments: updateOutcomes(previous.attachments || []) } : previous);
      uploadGate.current = false;
      if (mounted.current) setSendPending(false);
      return false;
    }
    updateAttachments(updateOutcomes(attachmentsRef.current));
    uploadGate.current = false;
    setSendPending(false);
    const failed = results.some(result => result.status === "rejected");
    if (failed) setFeedback(lang === "zh" ? "附件上传失败，请重试。" : "Attachment upload failed; retry.");
    else setFeedback("");
    return !failed;
  }

  function dawnInputBlocked(): boolean {
    return dawnGate.current || sending.current !== null || requestReadbackGate.current || uploadGate.current
      || controlGate.current || guidancePendingMode !== "" || sendPending || controlPending || stopping
      || sendUnconfirmed || outstanding.current !== null;
  }

  async function runDawnControl(text: string): Promise<boolean> {
    if (dawnInputBlocked()) return false;
    dawnGate.current = true;
    setDawnPending(true);
    setFeedback("");
    try {
      const result = await controlLauncherAssistantDawn(text);
      if (!mounted.current) return true;
      setFeedback(result.message);
      if (result.ok && draftRef.current.trim() === text) changeDraft("");
    } catch (error) {
      if (mounted.current) setFeedback(errorMessage(error, lang));
    } finally {
      dawnGate.current = false;
      if (mounted.current) setDawnPending(false);
    }
    return true;
  }

  /** Only the composer's authenticated manual send/guidance handlers call this.
   * Model output, entry intents, question cards and automated continuations never do. */
  async function handleDawnInput(text: string): Promise<boolean> {
    const parsed = parseLauncherAssistantDawnInput(text);
    if (parsed.kind === "chat") return false;
    if (attachmentsRef.current.length > 0 || composerReferencesRef.current.length > 0) {
      setFeedback(lang === "zh" ? "Dawn 指令不支持附件或引用，请先移除后再发送。"
        : "Dawn commands cannot include attachments or references; remove them first.");
      return true;
    }
    if (parsed.kind === "invalid") {
      setFeedback(parsed.message);
      return true;
    }
    if (dawnInputBlocked()) return true;
    if (parsed.action !== "status") {
      setDawnConfirmation({ action: parsed.action, text: parsed.text, guidance: parsed.guidance });
      return true;
    }
    await runDawnControl(parsed.text);
    return true;
  }

  async function confirmDawnCommand(): Promise<void> {
    const pending = dawnConfirmation;
    if (!pending || dawnGate.current) return;
    try { await runDawnControl(pending.text); }
    finally { if (mounted.current) setDawnConfirmation(null); }
  }

  async function submit(prepared?: LauncherAssistantSubmission): Promise<boolean> {
    // Only a draft submitted by the human composer is eligible. Prepared
    // submissions (entry intents, answers, continuations) and unconfirmed
    // retries keep their existing native path and can never trigger Dawn.
    if (prepared === undefined && !outstanding.current) {
      const dawn = parseLauncherAssistantDawnInput(draftRef.current);
      if (dawn.kind !== "chat") return await handleDawnInput(draftRef.current);
    }
    // An explicitly unbound or unusable model blocks only new ordinary sends.
    // Prepared replies and an outstanding request's same-request readback/retry
    // keep their native path so the receipt can still be reconciled.
    if (prepared === undefined && !outstanding.current && modelSetupNeeded) return false;
    if (sending.current || requestReadbackGate.current || uploadGate.current || controlGate.current || continuationUnconfirmed || !sessionId
      || (prepared && outstanding.current)
      || (!prepared && attachmentsRef.current.length > 0 && status.data?.attachmentVersion !== 1)) return false;
    // Pre-flight checks only gate a NEW submission: an unconfirmed retry resends
    // its original, already-validated request verbatim. They run before any
    // upload so a doomed send never consumes attachment uploads.
    if (!outstanding.current) {
      if (launcherAssistantMessageOverLimit(prepared ? prepared.message : draftRef.current.trim())) {
        setFeedback(copy.tooLong);
        return false;
      }
      if (!prepared && attachmentsRef.current.some(item => item.kind === "image") && status.data?.settings?.supportsImageInput === false) {
        setFeedback(copy.imageUnsupported);
        return false;
      }
    }
    if (!prepared && !outstanding.current && attachmentsRef.current.length && !(await uploadAttachments())) return false;
    const priorSubmission = outstanding.current;
    if (priorSubmission) {
      requestReadbackGate.current = true;
      try {
        if (supportsSubmissionReceipt) {
          if (await client.fetchQuery(submissionReceiptOptions(priorSubmission.requestId))) return true;
        } else {
          const readback = await readbackSubmitAcceptance(client, sessionId, priorSubmission.requestId, submitReadbackRuntime);
          if (readback.status === "readback_failed") return false;
        }
        if (!mounted.current || sessionIdRef.current !== sessionId || outstanding.current !== priorSubmission) return true;
        if (launcherAssistantRequestReadback(client.getQueryData<SessionDetail>(detailKey), priorSubmission.requestId)) return true;
      } catch {
        return false;
      } finally { requestReadbackGate.current = false; }
    }
    const snapshot = attachmentsRef.current;
    const submission = prepared ?? launcherAssistantSubmission(outstanding.current, draftRef.current, undefined,
      snapshot.map(item => item.artifactId || "").filter(Boolean), snapshot.map(item => item.id),
      composerReferencesRef.current);
    if (!submission) return false;
    outstanding.current = submission;
    if (!saveComposer({ draft: draftRef.current, outstanding: submission })) {
      outstanding.current = priorSubmission;
      saveComposer({ outstanding: priorSubmission });
      // Restoring the smaller prior snapshot does not recover the rejected send.
      setRecoverySaveFailed(true);
      return false;
    }
    const paint = submissionPaint(submission);
    const beforeSubmitDetail = client.getQueryData<SessionDetail>(detailKey);
    client.setQueryData<SessionDetail>(detailKey, previous => beginSessionSubmit(previous, paint, busy));
    const paintedDetail = client.getQueryData<SessionDetail>(detailKey);
    if (!busy) setActiveLayer(sessionStream.beginSubmission(submission.requestId));
    const flight = { submission };
    sending.current = flight;
    setSendPending(true);
    setSendUnconfirmed(false);
    setSendUnknownDetail("");
    setFeedback("");
    const requestEpoch = epochRef.current;
    try {
      const acceptance = await sendLauncherAssistantMessage(submission.message, submission.requestId,
        submission.attachmentIds, submission.references, submission.controlContinuation);
      if (!mounted.current || requestEpoch !== epochRef.current || sending.current !== flight || outstanding.current !== submission) return true;
      client.setQueryData<SessionDetail>(detailKey, previous => acceptSessionSubmit(previous, paint, acceptance));
      setActiveLayer(sessionStream.acceptSubmission(submission.requestId, acceptance.turnId, Boolean(acceptance.queuedTurnId)));
      appendStoredPromptHistoryEntry(submission.message);
      outstanding.current = null;
      clearAcceptedAttachments(submission);
      clearAcceptedReferences(submission);
      const queueReceipt = acceptance.queuedTurnId ? { id: acceptance.queuedTurnId, clientSubmissionId: acceptance.clientSubmissionId, observed: false } : null;
      const remainingDraft = !submission.preserveDraft && draftRef.current === (submission.draftSnapshot ?? submission.message) ? "" : draftRef.current;
      draftRef.current = remainingDraft;
      saveComposer({ draft: remainingDraft, outstanding: null, acceptedTurnId: acceptance.turnId,
        queuedAcceptance: queueReceipt, ...acceptQuestionAnswer(submission) });
      setAcceptedTurnId(acceptance.turnId);
      setQueuedAcceptance(queueReceipt);
      setDraft(remainingDraft);
      setSendUnconfirmed(false);
      void detail.refetch();
      void dispatches.refetch();
      void approvals.refetch();
    } catch (error) {
      if (mounted.current && requestEpoch === epochRef.current && sending.current === flight && outstanding.current === submission) {
        if (launcherAssistantSessionOwnerUnsupported(error)) {
          removeSessionSubmitPaint(client, detailKey, paint, { previous: beforeSubmitDetail, optimistic: paintedDetail });
          setActiveLayer(sessionStream.rejectSubmission(submission.requestId));
          // Native admission refused an ordinary send/control continuation on
          // a companion-managed session before anything entered the
          // conversation: clear the optimistic layer and never take the
          // unconfirmed lock, including on a retry of the same request.
          outstanding.current = null;
          saveComposer({ outstanding: null });
          setSendUnconfirmed(false);
          setSendUnknownDetail("");
          setFeedback(submission.controlContinuation ? copy.sessionOwnerUnsupportedControl : copy.sessionOwnerUnsupportedSend);
        } else if (!priorSubmission && launcherAssistantSendDefinitelyRejected(error)) {
          removeSessionSubmitPaint(client, detailKey, paint, { previous: beforeSubmitDetail, optimistic: paintedDetail });
          setActiveLayer(sessionStream.rejectSubmission(submission.requestId));
          // A provable pre-admission refusal left nothing queued, so the
          // conservative unconfirmed lock would only dead-end the composer.
          // Draft and tray stay editable for an immediate corrected resend.
          outstanding.current = null;
          saveComposer({ outstanding: null });
          setSendUnconfirmed(false);
          setFeedback(copy.sendRejected);
        } else if (!priorSubmission && launcherAssistantSendRetryableBusy(error)) {
          removeSessionSubmitPaint(client, detailKey, paint, { previous: beforeSubmitDetail, optimistic: paintedDetail });
          setActiveLayer(sessionStream.rejectSubmission(submission.requestId));
          // These host codes are pre-admission quiescence gates (the native
          // layer asks callers to retain and retry) or the idempotent 409
          // session-changed conflict: nothing is executing, so a verbatim
          // retry with the same requestId is safe and the unconfirmed lock
          // would only dead-end the composer. The draft stays for that retry.
          outstanding.current = null;
          saveComposer({ outstanding: null });
          setSendUnconfirmed(false);
          setSendUnknownDetail("");
          setFeedback(launcherAssistantErrorText(error, lang));
        } else {
          // A rejection of a retry cannot settle the earlier attempt. Keep its
          // original request and draft until native acceptance can be read.
          setSendUnconfirmed(true);
          setSendUnknownDetail(boundedErrorDetail(error, lang));
          // Confirm the original request through this surface's IPC reader;
          // shared evidence rules never mistake local paint for admission.
          if (!supportsSubmissionReceipt) await readbackSubmitAcceptance(client, sessionId, submission.requestId, submitReadbackRuntime);
        }
      }
    } finally {
      // Native readback can retire this flight before its RPC returns. A late
      // callback owns neither that acceptance nor a newer request's busy flag.
      if (sending.current === flight) {
        sending.current = null;
        if (mounted.current) setSendPending(false);
      }
    }
    return true;
  }

  async function decide(request: SessionToolApprovalRequest, decision: "accept" | "decline") {
    if (approvalGate.current || request.requestId !== approval?.requestId || !request.availableDecisions.includes(decision)
      || decision === "accept" && (approvalAcceptDisabled(request) || approvalAcceptDisabled(approval))) return;
    approvalGate.current = true;
    setApprovalPending(true);
    setApprovalError("");
    try {
      const resolved = await resolveLauncherAssistantApproval(request, decision);
      if (mounted.current) client.setQueryData<SessionToolApprovalRequest[]>(["launcher-assistant", "approvals", sessionId, epoch], previous => previous?.map(row => row.requestId === resolved.requestId ? resolved : row));
    } catch (error) {
      if (mounted.current) setApprovalError(errorMessage(error, lang));
    } finally {
      approvalGate.current = false;
      if (mounted.current) {
        setApprovalPending(false);
        void approvals.refetch();
        void detail.refetch();
      }
    }
  }

  async function decideDispatch(decision: "accept" | "decline") {
    const selected = dispatchApproval;
    const preview = activeDispatchPreview;
    if (!selected || approvalGate.current || !selected.request.availableDecisions.includes(decision)
      || (!preview && (decision !== "decline" || !canDeclineSummary)) || decidedDispatchKey === dispatchPreviewKey) return;
    approvalGate.current = true;
    setApprovalPending(true);
    setApprovalError("");
    setDecidedDispatchKey(dispatchPreviewKey);
    setBoundPreview(null);
    try {
      if (preview) await decideLauncherDispatchApproval(selected.row, selected.request, preview, decision);
      else await declineLauncherDispatchSummary(selected.row, selected.request);
      if (selectedApprovalTarget) approvalNavigation?.dismiss(selectedApprovalTarget.nonce);
    } catch {
      // A failed decision releases the dialog lock immediately: both buttons
      // recover for a direct retry while the error card keeps explaining the
      // failure, and the preview is re-read for a possibly renewed revision.
      if (mounted.current) {
        setApprovalError(lang === "zh" ? "审批结果未确认，请刷新回执核对。" : "Approval outcome is unconfirmed; refresh the receipt.");
        setDecidedDispatchKey("");
        setPreviewAttempt(value => value + 1);
      }
    } finally {
      approvalGate.current = false;
      if (mounted.current) {
        setApprovalPending(false);
        void dispatches.refetch();
      }
    }
  }

  async function stopTurn() {
    if (controlGate.current || !detail.data || !hasExecutionOwnership(resolveSessionActivity(detail.data).execution)) return;
    const turnId = resolveSessionStopTurnId(detail.data, acceptedTurnId);
    if (!turnId) return;
    controlGate.current = true;
    setControlPendingMode("stop");
    setFeedback("");
    const previous = client.getQueryData<SessionDetail>(detailKey);
    const requestedAt = new Date().toISOString();
    client.setQueryData<SessionDetail>(detailKey, current => markSessionDetailStopping(current, { requestedAt }));
    try {
      const next = await stopLauncherAssistantTurn(sessionId, turnId);
      if (mounted.current && sessionIdRef.current === sessionId) {
        client.setQueryData<SessionDetail>(detailKey, current => mergeSessionSubmitDetail(current, next));
      }
    } catch (error) {
      if (mounted.current && sessionIdRef.current === sessionId) {
        client.setQueryData<SessionDetail>(detailKey, current => current ? clearSessionDetailStopping(current, { requestedAt, previous }) : current);
        setFeedback(errorMessage(error, lang));
      }
    } finally {
      controlGate.current = false;
      if (mounted.current) { setControlPendingMode(""); void detail.refetch(); }
    }
  }

  async function continueTurn() {
    if (controlGate.current || requestReadbackGate.current || sending.current || draft.trim() || outstanding.current) return;
    const previous = client.getQueryData<ComposerSnapshot>(composerKey)?.continuation;
    if (previous && !previous.accepted) {
      if (previous.expected.agentId !== assistantAgentId) return;
      requestReadbackGate.current = true;
      if (mounted.current) setContinuationReadbackPending(true);
      try {
        let readback: Awaited<ReturnType<typeof readbackSubmitAcceptance>>;
        try {
          readback = await readbackSubmitAcceptance(client, sessionId, previous.requestId, submitReadbackRuntime);
        } catch {
          readback = { evidence: null, status: "readback_failed" };
        }
        if (!mounted.current || sessionIdRef.current !== sessionId) return;
        if (readback.status === "readback_failed") {
          setContinuationUnconfirmed(true);
          setContinuationFeedback(copy.continuationReadbackFailed);
          setFeedback(copy.continuationReadbackFailed);
          return;
        }
        const acceptedTurnIdFromReadback = readback.evidence
          ? exactAcceptedSubmitTurnId(client.getQueryData<SessionDetail>(detailKey), previous.requestId, readback.evidence) : "";
        if (acceptedTurnIdFromReadback) {
          saveComposer({ continuation: { ...previous, accepted: true }, acceptedTurnId: acceptedTurnIdFromReadback });
          setContinuationUnconfirmed(false);
          setContinuationFeedback("");
          setAcceptedTurnId(acceptedTurnIdFromReadback);
          setFeedback("");
          return;
        }
      } finally {
        requestReadbackGate.current = false;
        if (mounted.current) setContinuationReadbackPending(false);
      }
    }
    // Preserve the readback above, but do not start or replay a continuation
    // while the assistant's dialogue model is explicitly unbound/unusable.
    if (modelSetupNeeded) return;
    const expected = resolveConversationContinuation(detail.data, sessionId);
    if (!expected && (!previous || previous.accepted)) return;
    // A lost ACK is reconciled before considering any newer eligible head.
    // Native admission replays this original request before validating today's
    // snapshot, so replacing its UUID would create a distinct continuation.
    const attempt = previous && (!previous.accepted || (expected && continuationSnapshotKey(previous.expected) === continuationSnapshotKey(expected)))
      ? previous : { requestId: crypto.randomUUID(), expected: expected!, accepted: false };
    if (attempt.accepted) return;
    if (!saveComposer({ continuation: attempt })) return;
    controlGate.current = true;
    setControlPendingMode("continue");
    setFeedback("");
    setContinuationFeedback("");
    try {
      const accepted = await continueLauncherAssistantTurn(attempt.expected, attempt.requestId);
      if (!mounted.current || sessionIdRef.current !== sessionId) return;
      saveComposer({ continuation: { ...attempt, accepted: true }, acceptedTurnId: accepted.turnId });
      setActiveLayer(sessionStream.acceptSubmission(attempt.requestId, accepted.turnId));
      setContinuationUnconfirmed(false);
      setContinuationFeedback("");
      if (mounted.current) setAcceptedTurnId(accepted.turnId);
    } catch (error) {
      if (mounted.current && sessionIdRef.current === sessionId) {
        if (launcherAssistantSessionOwnerUnsupported(error)) {
          // An explicit pre-admission refusal for a companion-managed session:
          // drop the attempt instead of locking continuation as unconfirmed.
          saveComposer({ continuation: undefined });
          setContinuationUnconfirmed(false);
          setContinuationFeedback("");
          setFeedback(copy.sessionOwnerUnsupportedContinue);
        } else {
          setContinuationUnconfirmed(true);
          const initialError = errorMessage(error, lang);
          setFeedback(initialError);
          let readback: Awaited<ReturnType<typeof readbackSubmitAcceptance>>;
          try {
            readback = await readbackSubmitAcceptance(client, sessionId, attempt.requestId, submitReadbackRuntime);
          } catch {
            readback = { evidence: null, status: "readback_failed" };
          }
          if (!mounted.current || sessionIdRef.current !== sessionId) return;
          const evidenceDetail = readback.evidence ? client.getQueryData<SessionDetail>(detailKey) : undefined;
          const acceptedTurnIdFromReadback = readback.evidence
            ? exactAcceptedSubmitTurnId(evidenceDetail, attempt.requestId, readback.evidence) : "";
          if (acceptedTurnIdFromReadback) {
            saveComposer({ continuation: { ...attempt, accepted: true }, acceptedTurnId: acceptedTurnIdFromReadback });
            setContinuationUnconfirmed(false);
            setContinuationFeedback("");
            setAcceptedTurnId(acceptedTurnIdFromReadback);
            setFeedback("");
          } else if (readback.status === "readback_failed") {
            const message = initialError + " " + copy.continuationReadbackFailed;
            setContinuationFeedback(message);
            setFeedback(message);
          } else {
            setContinuationFeedback(copy.continuationUnconfirmedDetail);
          }
        }
      }
    } finally {
      controlGate.current = false;
      if (mounted.current) { setControlPendingMode(""); void detail.refetch(); }
    }
  }

  const [switchHeadPending, setSwitchHeadPending] = useState(false);
  async function switchMessageVersion(message: ConversationMessage, targetNodeId: string) {
    if (controlGate.current || !detail.data || !sessionId) return;
    const nodeId = String(targetNodeId || "").trim();
    if (!nodeId || nodeId === String(message.nodeId || "").trim()) return;
    // Same busy gate as the chat baseline: a running or stopping turn owns the
    // head, and the native service would refuse the switch with a conflict.
    if (busy || stopping) return;
    controlGate.current = true;
    setSwitchHeadPending(true);
    setFeedback("");
    try {
      await client.cancelQueries({ queryKey: detailKey, exact: true });
      const next = await switchLauncherAssistantHead(sessionId, nodeId);
      if (!mounted.current || sessionIdRef.current !== sessionId) return;
      // A head switch republishes the whole active path; replace the cached
      // window wholesale instead of merging earlier pages from the old branch.
      client.setQueryData<SessionDetail>(["launcher-assistant", "detail", sessionId], next);
    } catch (error) {
      if (mounted.current) setFeedback(errorMessage(error, lang));
    } finally {
      controlGate.current = false;
      if (mounted.current) { setSwitchHeadPending(false); void detail.refetch(); }
    }
  }

  // The latest assistant answer a regenerate action may rerun: the last
  // assistant message that has a user message before it (chat-page baseline).
  const regenerableAssistantMessageId = (() => {
    const messages = detail.data?.messages || [];
    for (let index = messages.length - 1; index >= 0; index -= 1) {
      if (messages[index].role !== "assistant") continue;
      const hasUserBefore = messages.slice(0, index).some(entry => entry.role === "user");
      return hasUserBefore ? messages[index].id : "";
    }
    return "";
  })();
  const [regeneratePending, setRegeneratePending] = useState(false);
  // A lost regenerate ACK keeps its original request id: native admission
  // replays by clientSubmissionId, so a new id would create a distinct turn.
  const regenerateAttempt = useRef<{ messageId: string; requestId: string } | null>(null);
  async function regenerateMessage(message: ConversationMessage) {
    if (controlGate.current || sending.current || !detail.data || !sessionId) return;
    if (message.role !== "assistant" || busy || stopping || modelSetupNeeded) return;
    const messages = detail.data.messages;
    const assistantIndex = messages.findIndex(entry => String(entry.id || "").trim() === String(message.id || "").trim());
    if (assistantIndex <= 0) return;
    let userMessage: ConversationMessage | undefined;
    for (let index = assistantIndex - 1; index >= 0; index -= 1) {
      if (messages[index].role === "user") { userMessage = messages[index]; break; }
    }
    if (!userMessage) return;
    const messageId = String(userMessage.id || "").trim();
    if (!messageId) return;
    const attempt = regenerateAttempt.current?.messageId === messageId
      ? regenerateAttempt.current : { messageId, requestId: crypto.randomUUID() };
    regenerateAttempt.current = attempt;
    controlGate.current = true;
    setRegeneratePending(true);
    setFeedback("");
    await client.cancelQueries({ queryKey: detailKey, exact: true });
    const previousDetail = client.getQueryData<SessionDetail>(detailKey);
    client.setQueryData<SessionDetail>(detailKey, current => applyOptimisticRegenerate(current, { messageId }));
    const optimisticDetail = client.getQueryData<SessionDetail>(detailKey);
    setActiveLayer(sessionStream.beginSubmission(attempt.requestId));
    try {
      const next = await regenerateLauncherAssistantMessage(sessionId, attempt.messageId, attempt.requestId);
      regenerateAttempt.current = null;
      if (!mounted.current || sessionIdRef.current !== sessionId) return;
      client.setQueryData<SessionDetail>(["launcher-assistant", "detail", sessionId], previous =>
        mergeSessionDetailMessageWindow(previous, next));
      const evidence = findSubmitAcceptanceEvidence(next, attempt.requestId);
      const turnId = evidence ? exactAcceptedSubmitTurnId(next, attempt.requestId, evidence) : String(next.activeTurnId || "");
      setActiveLayer(sessionStream.acceptSubmission(attempt.requestId, turnId));
      if (mounted.current) setAcceptedTurnId(turnId);
    } catch (error) {
      // The attempt is retained so an immediate retry replays the same id.
      const readback = await readbackSubmitAcceptance(client, sessionId, attempt.requestId, submitReadbackRuntime);
      if (mounted.current && sessionIdRef.current === sessionId) {
        const turnId = readback.evidence ? exactAcceptedSubmitTurnId(client.getQueryData<SessionDetail>(detailKey), attempt.requestId, readback.evidence) : "";
        if (turnId) {
          regenerateAttempt.current = null;
          setAcceptedTurnId(turnId);
          setActiveLayer(sessionStream.acceptSubmission(attempt.requestId, turnId));
        } else {
          client.setQueryData<SessionDetail>(detailKey, current => current === optimisticDetail ? previousDetail : current);
          setActiveLayer(sessionStream.rejectSubmission(attempt.requestId));
          setFeedback(errorMessage(error, lang));
        }
      }
    } finally {
      controlGate.current = false;
      if (mounted.current) { setRegeneratePending(false); void detail.refetch(); }
    }
  }

  const [guidancePendingMode, setGuidancePendingMode] = useState<"" | "safe" | "interrupt">("");
  async function submitGuidance(mode: "safe" | "interrupt") {
    // Same gates as the chat baseline: guidance only steers a running turn and
    // carries the draft text; attachments ride the queue instead.
    if (!detail.data || !sessionId || guidancePendingMode) return;
    const content = draftRef.current.trim();
    if (!content) return;
    if (parseLauncherAssistantDawnInput(content).kind !== "chat") {
      await handleDawnInput(content);
      return;
    }
    if (modelSetupNeeded) return;
    if (!busy || stopping || sendPending || sendUnconfirmed) return;
    const submittedTurnId = client.getQueryData<SessionDetail>(detailKey)?.activeTurnId;
    setGuidancePendingMode(mode);
    setFeedback("");
    try {
      const next = await guideLauncherAssistantTurn(sessionId, content, mode);
      if (!mounted.current || sessionIdRef.current !== sessionId) return;
      if (!guidanceDeliveryAccepted(next)) {
        setFeedback(lang === "zh" ? "引导未送达。" : "Guidance was not delivered.");
        return;
      }
      const current = client.getQueryData<SessionDetail>(detailKey);
      if (guidanceReceiptMatchesOwner(next, current, submittedTurnId)) {
        client.setQueryData<SessionDetail>(detailKey, mergeSessionSubmitDetail(current, next));
      }
      const remaining = draftRef.current.trim() === content ? "" : draftRef.current;
      draftRef.current = remaining;
      saveComposer({ draft: remaining });
      setDraft(remaining);
    } catch (error) {
      if (mounted.current) setFeedback(errorMessage(error, lang));
    } finally {
      if (mounted.current) { setGuidancePendingMode(""); void detail.refetch(); }
    }
  }

  const identity = status.data?.assistant;
  const avatarImage = readingAssets && !avatar.isError ? avatar.data?.image : null;
  const assistantAvatarImage = readingAssistantAvatar && !assistantAvatar.isError && !assistantAvatar.isFetching ? assistantAvatar.data?.image : null;
  const backgroundImage = readingAssets && !background.isError ? background.data?.image : null;
  const backgroundStyle = backgroundImage
    ? { "--workbench-theme-background-image": `url(${JSON.stringify(backgroundImage.url)})` } as CSSProperties
    : undefined;
  const petMenu = useRef<HTMLDivElement>(null);
  const [petMenuOpen, setPetMenuOpen] = useState(false);
  const [petMenuAnchor, setPetMenuAnchor] = useState({ x: 8, y: 8 });
  const [petMenuPosition, setPetMenuPosition] = useState({ left: 8, top: 8 });
  function openPetMenuAt(clientX: number, clientY: number) {
    const anchor = { x: clientX + 4, y: clientY + 4 };
    setPetMenuAnchor(anchor);
    setPetMenuPosition(launcherAssistantMenuPlacement({
      x: anchor.x, y: anchor.y, menuWidth: 188, menuHeight: 220,
      viewportWidth: window.innerWidth, viewportHeight: window.innerHeight,
    }));
    setPetMenuOpen(true);
  }
  useLayoutEffect(() => {
    if (!petMenuOpen || expanded) return;
    const menu = petMenu.current;
    if (!menu) return;
    const bounds = menu.getBoundingClientRect();
    if (bounds.width > 0 || bounds.height > 0) {
      const next = launcherAssistantMenuPlacement({
        x: petMenuAnchor.x, y: petMenuAnchor.y,
        menuWidth: bounds.width, menuHeight: bounds.height,
        viewportWidth: window.innerWidth, viewportHeight: window.innerHeight,
      });
      setPetMenuPosition(current => current.left === next.left && current.top === next.top ? current : next);
    }
    menu.querySelector<HTMLButtonElement>("button:not(:disabled)")?.focus({ preventScroll: true });
  }, [expanded, petMenuAnchor, petMenuOpen]);
  useEffect(() => {
    if (expanded) setPetMenuOpen(false);
  }, [expanded]);
  useEffect(() => {
    if (!petMenuOpen) return;
    const close = () => setPetMenuOpen(false);
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        setPetMenuOpen(false);
        petMenu.current?.parentElement?.querySelector<HTMLButtonElement>(".desktop-pet-character-button")?.focus({ preventScroll: true });
        return;
      }
      if (event.key === "Tab") {
        setPetMenuOpen(false);
        return;
      }
      if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(event.key)) return;
      const items = [...(petMenu.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)') ?? [])];
      if (!items.length) return;
      event.preventDefault();
      const current = items.indexOf(document.activeElement as HTMLButtonElement);
      const next = event.key === "Home" ? 0
        : event.key === "End" ? items.length - 1
        : (current + (event.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
      items[next]?.focus({ preventScroll: true });
    };
    const onPointerDown = (event: PointerEvent) => {
      if (petMenu.current && !petMenu.current.contains(event.target as Node)) close();
    };
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("pointerdown", onPointerDown, true);
    window.addEventListener("resize", close);
    window.addEventListener("scroll", close, true);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("pointerdown", onPointerDown, true);
      window.removeEventListener("resize", close);
      window.removeEventListener("scroll", close, true);
    };
  }, [petMenuOpen]);
  const [classicWhale, setClassicWhale] = useState(() => {
    try { return localStorage.getItem("vibelution.pet.classicWhale") === "true"; }
    catch { return false; }
  });
  const preferences = status.data?.settings?.preferences || DEFAULT_PET_PREFERENCES;
  const displayName = status.data?.settings?.displayName || identity?.displayName || copy.title;
  const celebrating = usePetCompletion(sessionId, detail.data, preferences.showCompletion);
  const activity = resolveSessionActivity(detail.data || {});
  const busy = hasExecutionOwnership(activity.execution);
  const stopping = Boolean(detail.data?.stopRequested);
  const canContinue = !draft.trim() && !attachments.length && !sendUnconfirmed && (continuationUnconfirmed || Boolean(resolveConversationContinuation(detail.data, sessionId)));
  const actionMode = busy || stopping ? "stop" : canContinue ? "continue" : "send";
  const queueEnabled = status.data?.followupQueueVersion === 1;
  const followupQueue = useLauncherAssistantFollowupQueue({
    sessionId, activeTurnId: acceptedTurnId || undefined, detail: detail.data, enabled: queueEnabled, lang,
    blocked: sendPending || sendUnconfirmed || controlPending || stopping || modelConfigPending || modelSetupNeeded || Boolean(guidancePendingMode),
  });
  function readControlContext() {
    const currentStatus = client.getQueryData<typeof status.data>(["launcher-assistant", "status"]);
    const currentDetail = client.getQueryData<SessionDetail>(detailKey);
    const currentApprovals = client.getQueryData<SessionToolApprovalRequest[]>(["launcher-assistant", "approvals", sessionId, epoch]);
    return { detail: currentDetail, agentId: currentStatus?.assistant.agentId || "",
      blocked: !reading || status.isError || detail.isError || approvals.isError
        || currentStatus?.assistant.directSessionId !== sessionId || Boolean(currentDetail?.stopRequested)
        || Boolean(sending.current || outstanding.current || requestReadbackGate.current || uploadGate.current || controlGate.current
          || approvalGate.current || continuationUnconfirmed || sendUnconfirmed || controlPending || modelConfigPending || guidancePendingMode
          || followupQueue.guidancePending || currentApprovals?.some(row => row.status === "pending" && row.sessionId === sessionId)) };
  }
  const controlContinuation = useLauncherControlContinuation({
    context: readControlContext(), readCurrent: readControlContext, submit,
    onReady: onControlContinuationReady,
  });
  const computerAccess = useLauncherComputerAccess({
    detail: detail.data, agentId: status.data?.assistant.agentId || "", reading,
    manualOpen: computerOpen, onCloseManual: () => setComputerOpen(false), lang, continuation: controlContinuation,
  });
  // "待你回答" banner above the composer. Same gates as the chat page: a
  // running turn (execution ownership) or an unfinished send hides the banner,
  // and only the question written by the last terminal turn stays fresh.
  const pendingQuestion = (() => {
    // Keep the exact question and answer visible while its original request is
    // pending/unconfirmed, even if native admission has already consumed the slot.
    if ((sendPending || sendUnconfirmed) && outstanding.current?.answerQuestion) return outstanding.current.answerQuestion;
    const question = detail.data?.pendingQuestion ?? null;
    if (!question || detail.data?.id !== sessionId) return null;
    if (answeredQuestion?.sessionId === sessionId && answeredQuestion.id === question.id
      && answeredQuestion.turnId === question.turnId) return null;
    if (question.turnId !== "" && question.turnId !== (detail.data?.lastTurnTerminalTurnId ?? "")) return null;
    if (busy || sendPending || sendUnconfirmed) return null;
    return question;
  })();
  const answerValue = pendingQuestion && questionDraft?.sessionId === sessionId
    && questionDraft.question.id === pendingQuestion.id && questionDraft.question.turnId === pendingQuestion.turnId
    ? questionDraft.value : outstanding.current?.answerQuestion?.id === pendingQuestion?.id ? outstanding.current?.message || "" : "";
  function changeQuestionAnswer(value: string) {
    if (!pendingQuestion || sendPending || sendUnconfirmed || controlPending) return;
    const next = { question: pendingQuestion, value };
    questionDraftRef.current = { ...next, sessionId };
    setQuestionDraft(questionDraftRef.current);
    saveComposer({ questionDraft: next });
    setFeedback("");
  }
  function submitQuestionAnswer() {
    if (!pendingQuestion || sessionIdRef.current !== sessionId || sending.current || controlPending || stopping) return;
    if (outstanding.current?.answerQuestion) {
      // An unknown outcome must replay the original identity, never create a
      // second answer just because the backend slot has moved on.
      if (sendUnconfirmed) void submit();
      return;
    }
    const current = latestDetail.current;
    const question = current?.pendingQuestion;
    if (busy || !question || current?.id !== sessionId || question.id !== pendingQuestion.id
      || question.turnId !== pendingQuestion.turnId
      || (question.turnId && question.turnId !== current.lastTurnTerminalTurnId) || !answerValue.trim()) return;
    void submit({ message: answerValue.trim(), requestId: crypto.randomUUID(), preserveDraft: true, answerQuestion: { ...question } });
  }
  const nativeQueueRows = detail.data?.queuedTurns?.filter(row => !isLocalQueuedSubmit(row));
  const queueRow = nativeQueueRows?.find(row => row.id === queuedAcceptance?.id) || nativeQueueRows?.[0];
  const waitingQueueText = lang === "zh" ? "已排队，正在读取原生队列…" : "Queued; reading the native queue…";
  const removedQueueText = lang === "zh" ? "排队消息已移除" : "Queued message removed";
  const queueStatusText = queueReadback.removed ? removedQueueText : queueRow ? launcherAssistantQueueLabel(queueRow.status, lang)
    : queuedAcceptance && !queuedAcceptance.observed ? waitingQueueText : "";
  // Classify the never-succeeded status read once. Cold boot keeps a bounded
  // automatic wait, while missing desktop bridges and explicit host failures
  // are shown immediately with an honest next step and a real retry.
  const initialStatusActive = !status.data && (status.isError || backendWaitTimedOut || statusRetryPending);
  const initialStatusState = initialStatusActive
    ? launcherAssistantInitialStatusState(status.error, backendWaitTimedOut || statusRetryPending)
    : null;
  const waitingForBackend = initialStatusState === "waiting-backend";
  const lifecycleClosing = initialStatusState === "lifecycle-closing";
  const backendUnavailable = initialStatusState === "backend-unavailable";
  const hostUnavailable = initialStatusState === "host-unavailable";
  const bridgeUnavailable = initialStatusState === "bridge-unavailable";
  const firstLoadUnavailable = lifecycleClosing || backendUnavailable || hostUnavailable || bridgeUnavailable;
  // Debounced degradation of the status poll over the mounted conversation: a
  // single failed poll is a weak hint; red requires persistence (two failures
  // or a 30s silence gap) AND a dead push channel, because live push events
  // keep the conversation updating no matter how the poll is doing.
  const statusDegradeTone = launcherAssistantStatusDegradeTone({
    isError: status.isError, isFetching: status.isFetching, hasData: Boolean(status.data),
    consecutiveFailures: statusFailures, lastSuccessAt: status.dataUpdatedAt,
    now: Date.now(), sseHealthy: launcherAssistantSseHealthy(sseAliveAt.current, Date.now()),
  });
  const statusHardDown = statusDegradeTone === "error";
  const hostRestartEligible = launcherAssistantHostRestartEligible(status.error)
    || launcherAssistantHostRestartEligible(detail.error);
  const hostRestartFailureScope = [status.isError ? "s" : "", detail.isError ? "d" : "",
    status.dataUpdatedAt, detail.dataUpdatedAt].join(":");
  const hostRestartConfirmationOpen = hostRestartEligible && hostRestartConfirmationScope === hostRestartFailureScope;
  useEffect(() => {
    if (hostRestartConfirmationScope === null || hostRestartPending || hostRestartGate.current) return;
    if (!hostRestartConfirmationOpen) setHostRestartConfirmationScope(null);
  }, [hostRestartConfirmationOpen, hostRestartConfirmationScope, hostRestartPending]);
  const recoveryActions = <>
    <VButton isPending={statusRetryPending} isDisabled={statusRetryPending}
      onClick={() => void retryStatus()}>{statusRetryPending ? copy.retrying : copy.retry}</VButton>
    {hostRestartEligible ? <VButton variant="secondary" isPending={hostRestartPending}
      isDisabled={hostRestartPending || statusRetryPending}
      onClick={openAssistantRestartConfirmation}>{hostRestartPending ? copy.restartAssistantPending : copy.restartAssistant}</VButton> : null}
  </>;
  const hostRestartDialog = <LauncherRestartDialog scope="assistant" zh={lang === "zh"} open={hostRestartConfirmationOpen}
    onOpenChange={open => { if (!open && !hostRestartPending && !hostRestartGate.current) setHostRestartConfirmationScope(null); }}
    title={copy.restartAssistantTitle} size="sm" tone="neutral"
    description={copy.restartAssistantDescription}
    confirmLabel={copy.restartAssistantConfirm} cancelLabel={lang === "zh" ? "取消" : "Cancel"}
    confirmPending={hostRestartPending} onConfirm={() => void confirmAssistantRestart()}
    onCancel={() => { if (!hostRestartPending && !hostRestartGate.current) setHostRestartConfirmationScope(null); }} />;
  const petUnavailable = Boolean(initialStatusState) || statusHardDown || detail.isError;
  const { tone, animationState } = launcherAssistantActivity(detail.data, {
    celebrating, needsAttention: Boolean(approval || pendingQuestion),
    unavailable: petUnavailable,
  });
  // Ledger-only banner exit: marking pending patrol entries acknowledged stops
  // the count; a later re-armed recovery counts again if it fails. A failed
  // acknowledgment leaves the banner as-is after the status refresh.
  const [deliveryAckPending, setDeliveryAckPending] = useState(false);
  const acknowledgeDelivery = useCallback(async () => {
    if (deliveryAckPending) return;
    setDeliveryAckPending(true);
    try { await acknowledgeLauncherPatrolDelivery(); }
    finally {
      setDeliveryAckPending(false);
      void client.invalidateQueries({ queryKey: ["launcher-assistant", "status"], exact: true });
    }
  }, [client, deliveryAckPending]);
  const deliveryUnavailable = status.data?.patrol?.state === "unavailable";
  const deliveryUnreported = !deliveryUnavailable && ["unknown", "failed", "interrupted"]
    .some(key => (status.data?.patrol?.deliveryStates[key] || 0) > 0);
  const coverage = !deliveryUnavailable && !launcherNoticeReadFailed(status)
    ? patrolNotice(status.data?.patrol?.platform, lang) : undefined;
  const notificationsHosted = usePublishLauncherNotices(expanded && !bridgeUnavailable ? launcherAssistantPageNotices({
    lang,
    reads: [
      { label: lang === "zh" ? "状态刷新" : "Status refresh", feature: "assistant",
        failed: (!taskNoticeOwner && launcherNoticeReadFailed(status)) || firstLoadUnavailable
          || (!launcherNoticeReadFailed(status) && statusDegradeTone !== "quiet"),
        pending: statusRetryPending || (status.isFetching && !firstLoadUnavailable),
        error: status.error, retry: retryStatus },
      { label: lang === "zh" ? "会话刷新" : "Conversation refresh", feature: "conversation", failed: reading && launcherNoticeReadFailed(detail), pending: detail.isFetching, error: detail.error, retry: detail.refetch },
      { label: lang === "zh" ? "待授权查询" : "Pending approvals", feature: "approvals", failed: reading && launcherNoticeReadFailed(approvals), pending: approvals.isFetching, error: approvals.error, retry: approvals.refetch },
      { label: lang === "zh" ? "任务状态" : "Task status", feature: "tasks", failed: reading && launcherNoticeReadFailed(dispatches), pending: dispatches.isFetching, error: dispatches.error, retry: dispatches.refetch },
    ],
    appearance: [
      { label: lang === "zh" ? "用户头像" : "User avatar", failed: readingAssets && launcherNoticeReadFailed(avatar), pending: avatar.isFetching, error: avatar.error, retry: avatar.refetch },
      { label: lang === "zh" ? "背景图片" : "Background image", failed: readingAssets && launcherNoticeReadFailed(background), pending: background.isFetching, error: background.error, retry: background.refetch },
      { label: lang === "zh" ? "助理头像" : "Assistant avatar", failed: readingAssistantAvatar && launcherNoticeReadFailed(assistantAvatar), pending: assistantAvatar.isFetching, error: assistantAvatar.error, retry: assistantAvatar.refetch },
    ],
    history: { missing: historyAttachments.missingGenerated, failed: historyAttachments.failed, pending: historyAttachments.pending, retry: historyAttachments.retry, refresh: detail.refetch },
    coverage,
    deliveryUnreported,
    deliveryUnavailable: deliveryUnavailable ? { pending: status.isFetching, retry: status.refetch } : undefined,
    deliveryAcknowledge: { pending: deliveryAckPending, run: () => acknowledgeDelivery() },
  }) : []);
  // Read-only context-usage ring from the native detail's usage projections.
  // Null before the first usage frame; diagnostics handoff and the auto-compaction
  // countdown are absent because this surface mounts neither dialog nor setting.
  const composerContextRing = useMemo(() => launcherAssistantContextRing(detail.data, lang), [detail.data, lang]);
  const composerCacheUsage = useComposerCacheUsage({ sessionId, agentId: status.data?.assistant.agentId ?? "", source: "assistant",
    refreshMarker: `${detail.data?.llmUsage?.recordedAt ?? ""}:${detail.data?.status ?? ""}`,
    running: detail.data?.status === "running" });
  // The header keeps the normal session status line for a weakly degraded poll;
  // "unavailable" is reserved for the hard-down case (persistent failure AND a
  // dead push channel), and the cold-boot wait keeps its own wording.
  const attentionStatusText = petUnavailable ? "" : approval ? (lang === "zh" ? "待你确认" : "Awaiting your approval")
    : pendingQuestion ? (lang === "zh" ? "待你回答" : "Awaiting your answer") : "";
  const initialStatusText = lifecycleClosing ? copy.lifecycleClosing
    : waitingForBackend ? copy.waitingBackend
    : backendUnavailable ? copy.backendUnavailableStatus
    : hostUnavailable ? copy.hostUnavailableStatus
    : bridgeUnavailable ? copy.bridgeUnavailableStatus : "";
  const transientStatusFeedback = statusRetryPending ? copy.retrying
    : hostRestartPending ? copy.restartAssistantPending
    : hostRestartFeedback || statusRetryFeedback;
  const normalStatusText = feedback || attentionStatusText || queueStatusText || (initialStatusText || (petUnavailable ? copy.unavailable
    : status.isPending ? copy.checking
    : detail.data ? !detail.isError && !approval && !stopping && !acceptedTurnId && !sendPending && !sendUnconfirmed && preferences.idleMessage
        && (activity.execution === "idle" || (activity.execution === "settled" && activity.outcome === "completed"))
      ? preferences.idleMessage : sessionActivityStatusLabel(activity, lang)
      : copy.title));
  // The collapsed pet has no separate feedback row, so its status pill carries
  // the transient retry/restart message. The expanded header shows the same
  // message in its own polite status row and keeps its normal status line.
  const statusText = transientStatusFeedback || normalStatusText;
  const displayedStatusText = notificationsHosted && detail.data && !feedback && !queueStatusText && !transientStatusFeedback && (statusHardDown || detail.isError)
    ? `${sessionActivityStatusLabel(activity, lang)} · ${lang === "zh" ? "上次已知状态" : "Last known status"}` : normalStatusText;

  // A status refresh failure no longer discards the mounted conversation.
  // While any session content exists (detail data), the page stays mounted
  // behind one compact recovery banner. A first-load failure with no content is
  // the cold-boot backend wait (loading skeleton with pulse lines) unless a
  // prior success proves the identity itself broke; collapsed keeps its status
  // line visible through the wait.
  if (bridgeUnavailable && !detail.data) return <div
    className={petStyles.bridgeLayout}
    data-launcher-assistant-bridge-layout>
    <VStateSurface className={petStyles.bridgeNotice} tone="unavailable"
      data-launcher-assistant-waiting="bridge-unavailable" title={copy.bridgeUnavailableTitle}
      actions={!embedded ? <VButton onClick={() => window.location.assign("/")}>{lang === "zh" ? "返回工作台" : "Back to Workbench"}</VButton> : undefined}>
      {copy.bridgeUnavailableHint}
    </VStateSurface>
  </div>;
  if (expanded && !detail.data && (initialStatusState || status.isError)) {
    const diagnostic = [status.error ? launcherAssistantErrorText(status.error, lang) : "", hostRestartFeedback || statusRetryFeedback]
      .filter(Boolean).join(" ");
    if (initialStatusState === "waiting-backend") return <VStateSurface fill tone="loading"
      data-launcher-assistant-waiting="backend" title={copy.waitingBackend}>{diagnostic || null}</VStateSurface>;
    if (initialStatusState === "lifecycle-closing") return <>
      <VStateSurface fill tone="unavailable" busy={statusRetryPending}
        data-launcher-assistant-waiting="lifecycle-closing" data-launcher-assistant-retrying={statusRetryPending ? "true" : undefined}
        title={copy.lifecycleClosing} actions={recoveryActions}>{diagnostic || null}</VStateSurface>
      {hostRestartDialog}
    </>;
    if (initialStatusState === "backend-unavailable") return <>
      <VStateSurface fill tone="unavailable" busy={statusRetryPending}
        data-launcher-assistant-waiting="backend-unavailable" data-launcher-assistant-retrying={statusRetryPending ? "true" : undefined}
        title={copy.backendUnavailableTitle} actions={recoveryActions}>{[copy.backendUnavailableHint, diagnostic].filter(Boolean).join(" ")}</VStateSurface>
      {hostRestartDialog}
    </>;
    if (initialStatusState === "host-unavailable") return <>
      <VStateSurface fill tone="unavailable" busy={statusRetryPending}
        data-launcher-assistant-waiting="host-unavailable" data-launcher-assistant-retrying={statusRetryPending ? "true" : undefined}
        title={copy.hostUnavailableTitle} actions={recoveryActions}>{[copy.hostUnavailableHint, diagnostic].filter(Boolean).join(" ")}</VStateSurface>
      {hostRestartDialog}
    </>;
    return <>
      <VStateSurface fill tone={notificationsHosted ? "unavailable" : "error"} title={notificationsHosted ? copy.conversationUnavailable : copy.unavailable}
        actions={recoveryActions}>{diagnostic || null}</VStateSurface>
      {hostRestartDialog}
    </>;
  }

  const refreshAll = () => {
    void status.refetch(); void detail.refetch(); void dispatches.refetch(); void approvals.refetch();
    void client.invalidateQueries({ queryKey: assetQueryPrefix });
    void client.invalidateQueries({ queryKey: assistantAvatarPrefix });
    void client.invalidateQueries({ queryKey: launcherAssistantBudgetQueryKey(status.data?.assistant.agentId || "", sessionId), exact: true });
    void client.invalidateQueries({ queryKey: composerCacheUsageQueryKey("assistant", status.data?.assistant.agentId || "", sessionId), exact: true });
  };

  const petNotice = Boolean(transientStatusFeedback)
    || feedback || attentionStatusText || firstLoadUnavailable || statusRetryPending || (!waitingForBackend && statusHardDown);
  if (!expanded) return <main className={petStyles.root} data-vui-domain-recipe="launcher-assistant"
    data-expanded="false" data-tone={tone} aria-label={displayName}
    data-waiting={initialStatusState === "waiting-backend" ? "backend" : initialStatusState || undefined}
    data-retrying={statusRetryPending ? "true" : undefined}>
    <div className={petStyles.stage}>
      <div className={petStyles.toolbar}>
        <span className={petStyles.status} role="status" aria-live="polite" data-notice={Boolean(petNotice)} hidden={!preferences.showStatus && !petNotice}>
          <span className={petStyles.statusDot} aria-hidden="true" />{statusText}
        </span>
        <VNativeButton className={petStyles.close} aria-label={copy.hide} onClick={() => void hide()}><X size={14} /></VNativeButton>
      </div>
      <VNativeButton className={petStyles.characterButton} aria-label={lang === "zh" ? "打开对话" : "Open chat"}
        aria-haspopup="menu" aria-expanded={petMenuOpen} aria-controls="launcher-assistant-pet-menu"
        disabled={launcherPending} onClick={characterClicked}
        onContextMenu={event => {
          event.preventDefault();
          openPetMenuAt(event.clientX, event.clientY);
        }}
        onPointerDown={beginCharacterDrag}
        onPointerMove={moveCharacterDrag}
        onPointerUp={endCharacterDrag}
        onPointerCancel={cancelCharacterDrag}>
        <DesktopPetCharacter characterId={preferences.characterId} classicWhale={classicWhale} name={displayName} tone={tone} animationState={animationState} />
      </VNativeButton>
      <div id="launcher-assistant-pet-menu" ref={petMenu} role="menu"
        aria-label={lang === "zh" ? "个人助理快捷菜单" : "Personal assistant quick menu"}
        className={petStyles.petMenu} data-open={petMenuOpen ? "true" : "false"}
        style={{
          position: "fixed", inset: "auto", left: `${petMenuPosition.left}px`, top: `${petMenuPosition.top}px`,
          zIndex: 1000, margin: 0, maxWidth: "calc(100vw - 16px)", maxHeight: "calc(100dvh - 16px)",
          overflowY: "auto", display: petMenuOpen ? "flex" : "none", flexDirection: "column", gap: "4px",
        }}
        onClick={() => setPetMenuOpen(false)}>
        <VNativeButton role="menuitem" disabled={launcherPending} onClick={() => void openLauncher("conversation")}>
          {lang === "zh" ? "打开对话" : "Open chat"}
        </VNativeButton>
        <VNativeButton role="menuitem" disabled={launcherPending} onClick={() => void openLauncher("projects")}>
          {lang === "zh" ? "项目管理" : "Projects"}
        </VNativeButton>
        <VNativeButton role="menuitem" disabled={launcherPending} onClick={openModelConnectionSettings}>
          {lang === "zh" ? "模型连接" : "Model connection"}
        </VNativeButton>
        {firstLoadUnavailable ? <VNativeButton role="menuitem" disabled={statusRetryPending} onClick={() => void retryStatus()}>
          {statusRetryPending ? copy.retrying : copy.retry}
        </VNativeButton> : null}
        {preferences.characterId === "dafeiyu" && <VNativeButton role="menuitem" onClick={() => {
          setClassicWhale(!classicWhale);
          try { localStorage.setItem("vibelution.pet.classicWhale", String(!classicWhale)); }
          catch { /* The selection still applies to the current window. */ }
        }}>
          {classicWhale ? (lang === "zh" ? "换成绒绒鲸" : "Use plush whale") : (lang === "zh" ? "换回原形象" : "Use original character")}
        </VNativeButton>}
        <VNativeButton role="menuitem" onClick={() => void hide()}>{copy.hide}</VNativeButton>
      </div>
    </div>
  </main>;

  const approvalPrompt = approval || dispatchApproval ? <div className={petStyles.approvalDock} data-launcher-assistant-approval-dock>
    {approval ? <ChatToolApprovalDialog lang={lang} variant="composer"
      pending={approvalPending || !approval.availableDecisions.includes("accept") || !approval.availableDecisions.includes("decline")}
      argumentSummary={approval.argumentSummary} rawTitle={approval.toolName === "personal_assistant_manage_tool" && launcherTeamActionIsKnown(approval.argumentSummary?.assistantAction)
        ? launcherTeamActionTitle(approval.argumentSummary.assistantAction, lang) : approval.toolName} riskLabel={approval.argumentSummary?.assistantAction === "browser_interact" ? (lang === "zh" ? "网页操作" : "Webpage action") : toolApprovalRiskLabel(approval.risk, lang)}
      scopeLabel={lang === "zh" ? "仅本次调用" : "This call only"}
      toolLabels={[{ id: approval.toolName, label: toolApprovalDisplayName(approval.toolName, lang) }]}
      toolName={approval.toolName} actionPreview={approval.toolName === "personal_assistant_manage_tool" && launcherTeamActionIsKnown(approval.argumentSummary?.assistantAction)
        ? launcherTeamActionPreview(approval.argumentSummary, lang) : approval.toolName === "personal_assistant_manage_tool" && approval.argumentSummary?.assistantAction === "agent_purge_batch"
          ? launcherAgentPurgeBatchActionPreview(approval.argumentSummary, lang) : toolApprovalActionPreview(approval.argumentSummary, approval.toolName, lang)}
      fullActionPreview={approval.toolName === "personal_assistant_manage_tool" && (autonomyActionIsKnown(approval.argumentSummary?.assistantAction) || conversationSubscriptionActionIsKnown(approval.argumentSummary?.assistantAction) || launcherTeamActionIsKnown(approval.argumentSummary?.assistantAction) || platformManagementActionIsKnown(approval.argumentSummary?.assistantAction) || ["team_run", "agent_create", "agent_archive", "agent_purge", "agent_purge_batch", "authorization_upgrade", "authorization_recover", "dispatch_write", "project_lifecycle", "operator_image_upload", "reminder_handoff_recover", "browser_interact", "provider_test_batch"].includes(String(approval.argumentSummary?.assistantAction)))}
      approveDisabled={approvalAcceptDisabled(approval)}
      onApprove={() => void decide(approval, "accept")} onReject={() => void decide(approval, "decline")} /> : null}
    {dispatchApproval ? <ChatToolApprovalDialog lang={lang} variant="composer"
      pending={approvalPending}
      titleOverride={!activeDispatchPreview && !activePreviewError ? (lang === "zh" ? "正在读取完整操作…" : "Reading the complete action…") : undefined}
      approveDisabled={!activeDispatchPreview || decidedDispatchKey === dispatchPreviewKey || !dispatchApproval.request.availableDecisions.includes("accept")}
      rejectDisabled={(!activeDispatchPreview && !canDeclineSummary) || decidedDispatchKey === dispatchPreviewKey || !dispatchApproval.request.availableDecisions.includes("decline")} rawTitle={dispatchApproval.request.toolName}
      riskLabel={toolApprovalRiskLabel(activeDispatchPreview?.risk || dispatchApproval.request.risk, lang)}
      scopeLabel={lang === "zh" ? "目标任务 · 仅本次" : "Target task · this call"}
      toolLabels={[{ id: dispatchApproval.request.toolName, label: toolApprovalDisplayName(dispatchApproval.request.toolName, lang) }]}
      toolName={dispatchApproval.request.toolName} fullActionPreview
      actionPreview={[
        `${lang === "zh" ? "项目" : "Project"}: ${dispatchApproval.row.projectId || "—"}`,
        `Agent: ${dispatchApproval.row.agentId || "—"}`,
        `${lang === "zh" ? "派遣 ID" : "Dispatch ID"}: ${dispatchApproval.row.dispatchId}`,
        `${lang === "zh" ? "任务 ID" : "Task ID"}: ${dispatchApproval.row.nativeTaskId}`,
        `${lang === "zh" ? "审批 ID" : "Approval ID"}: ${dispatchApproval.request.approvalId}`,
        ...(activeDispatchPreview ? [
          `${lang === "zh" ? "轮次" : "Turn"}: ${activeDispatchPreview.turnId}`,
          `${lang === "zh" ? "调用" : "Call"}: ${activeDispatchPreview.callId}`,
          `${lang === "zh" ? "权限模式" : "Permission preset"}: ${activeDispatchPreview.permissionPreset}`,
          `${lang === "zh" ? "审批要求" : "Approval requirement"}: ${activeDispatchPreview.approval}`,
          lang === "zh" ? "完整原始参数:" : "Complete original arguments:", readableApprovalJson(activeDispatchPreview.argumentsJson),
          lang === "zh" ? "完整执行参数（含默认值）:" : "Complete execution arguments (including defaults):", readableApprovalJson(activeDispatchPreview.executionArgumentsJson),
        ] : [lang === "zh" ? "目标动作摘要（不完整）:" : "Target action summary (incomplete):",
          JSON.stringify(dispatchApproval.request.targetSummary, null, 2),
          activePreviewError || (lang === "zh" ? "正在读取完整操作，暂不能决定。" : "Reading complete action; decisions are unavailable."),
          ...(canDeclineSummary ? [lang === "zh" ? "完整操作不可用，不能批准；你仍可拒绝本次请求。" : "Complete action unavailable. Approval is disabled; you may decline this request."] : [])]),
      ].join("\n")}
      onApprove={() => void decideDispatch("accept")} onReject={() => void decideDispatch("decline")} /> : null}
  </div> : null;

  const showWelcome = navigationOwned && Boolean(detail.data && !detail.isError && !detail.data.messages.length
    && !detail.data.activeTurnId && !detail.data.queuedTurns?.length && !approval && !dispatchApproval && !sendUnconfirmed);
  const canChooseModel = status.data?.settings?.modelChoices?.some(launcherAssistantModelChoiceUsable);
  const setupTitle = modelSetupState === "unbound"
    ? (lang === "zh" ? "为个人助理选择对话模型" : "Choose a model for your assistant")
    : (lang === "zh" ? "当前对话模型不可用" : "The current model is unavailable");
  const setupHint = canChooseModel
    ? (lang === "zh" ? "在输入框下方选择可用模型，也可以添加其他服务。" : "Select a model below the message box or add a service.")
    : (lang === "zh" ? "先连接模型服务，保存后重启个人助理并选择模型。草稿会保留。" : "Connect a service, then restart the assistant and choose a model. Your draft will be kept.");
  const setupAction = <VButton variant={canChooseModel ? "secondary" : "primary"} isDisabled={modelConfigPending || launcherPending}
    onClick={openModelConnectionSettings}>{lang === "zh" ? "配置模型服务" : "Configure model service"}</VButton>;
  function changeDraft(value: string) { draftRef.current = value; setDraft(value); saveComposer({ draft: value }); }
  // Assistant edit affordance: backfill the composer with a previous user
  // message's text for a NEW send. The native facade owns no edit-resubmit
  // verb, so history is never replaced and the button copy says "edit as new".
  function editMessageToComposer(message: ConversationMessage) {
    if (sendPending || sendUnconfirmed || controlPending || busy || stopping) return;
    const backfill = launcherAssistantEditBackfillDraft(message);
    if (backfill === null) return;
    changeDraft(backfill);
  }
  const dawnActionCopy = dawnConfirmation ? LAUNCHER_DAWN_ACTION_COPY[dawnConfirmation.action] : null;
  return <VDenseOpsPage hideHeader ariaLabel={displayName}
    className={embedded ? petStyles.launcherChatEmbedded : petStyles.launcherChatWindow} bodyClassName={`${petStyles.chatBody} ${navigationOwned ? petStyles.unifiedChatBody : ""}`} style={backgroundStyle}
    data-vui-domain-recipe="launcher-assistant" data-assistant-chat={embedded ? "embedded" : "compact"} data-expanded="true" data-tone={tone}
    data-assistant-embedded={embedded ? "true" : undefined}
    data-assistant-navigation-owned={navigationOwned ? "true" : undefined}
    data-assistant-empty={showWelcome ? "true" : undefined}
    data-operator-avatar={avatarImage ? "custom" : "default"}
    data-theme-background={backgroundImage ? "custom" : "default"}
    data-theme-background-readability={backgroundImage ? background.data?.readability : undefined}
    toolbarSlot={embedded ? <header className={navigationOwned ? petStyles.chatHeaderUnified : petStyles.chatHeaderStatic}>
      <div className={petStyles.chatIdentity}>
        <h1 className={petStyles.chatTitle}>{navigationOwned ? (lang === "zh" ? "对话" : "Chat") : (lang === "zh" ? "个人助理" : "Personal assistant")}</h1>
        <span className={petStyles.chatStatus} role={feedback ? "alert" : "status"}>{displayedStatusText}</span>
      </div>
      {!navigationOwned ? <VButton density="compact" variant="ghost" aria-pressed={computerOpen}
        onClick={() => setComputerOpen(value => !value)}>{lang === "zh" ? "电脑操作" : "Computer"}</VButton> : null}
      {!navigationOwned ? <VButton density="compact" variant="ghost" icon={<RefreshCw size={14} aria-hidden="true" />}
        onClick={refreshAll}>{copy.refresh}</VButton> : null}
    </header> : <header className={petStyles.chatHeader}>
      <div className={petStyles.chatIdentity}>
        <h1 className={petStyles.chatTitle} hidden={!preferences.showTitles}>{displayName}</h1>
        <span className={petStyles.chatStatus} hidden={!preferences.showStatus && !feedback} role={feedback ? "alert" : "status"}>{displayedStatusText}</span>
      </div>
      <VButton density="compact" variant="ghost" aria-pressed={computerOpen}
        onClick={() => setComputerOpen(value => !value)}>{lang === "zh" ? "电脑操作" : "Computer"}</VButton>
      <VButton density="compact" variant="ghost" isPending={launcherPending} isDisabled={launcherPending}
        onClick={() => void openLauncher("conversation")}>{lang === "zh" ? "打开对话" : "Open chat"}</VButton>
      <VNativeButton className={petStyles.close} aria-label={copy.refresh} onClick={refreshAll}><RefreshCw size={14} /></VNativeButton>
      <VNativeButton className={petStyles.close} aria-label={copy.collapse} disabled={resizePending} onClick={() => void toggle()}><X size={14} /></VNativeButton>
    </header>}>
    {expanded && transientStatusFeedback ? <p className={petStyles.chatStatus} role="status" aria-live="polite"
      data-launcher-assistant-status-feedback>{transientStatusFeedback}</p> : null}
    {subscriptions?.state === "unavailable" ? <span className={petStyles.chatStatus} role="status">
      {lang === "zh" ? "托管会话状态暂不可用" : "Managed conversation status unavailable"}
    </span> : subscriptions?.state === "ready" && (subscriptions.active > 0 || subscriptions.paused > 0 || subscriptions.unread > 0) ?
      <div className={petStyles.chatStatus}>
        <span role="status">{lang === "zh"
          ? "托管 " + subscriptions.active + " · 暂停 " + subscriptions.paused + " · 等你空闲 " + subscriptions.waitingIdle
            + " · 待恢复 " + subscriptions.unavailable + " · 未读 " + subscriptions.unread
          : "Managed " + subscriptions.active + " · Paused " + subscriptions.paused + " · Waiting for idle " + subscriptions.waitingIdle
            + " · To recover " + subscriptions.unavailable + " · Unread " + subscriptions.unread}</span>
        {subscriptions.unreadIds.length > 0 ? <VButton variant="ghost" density="compact"
          isDisabled={reportsReadPending} isPending={reportsReadPending} onClick={() => void markReportBatchRead()}>
          {lang === "zh" ? "本批标为已读" : "Mark this batch as read"}
        </VButton> : null}
        {reportsReadFailed && subscriptions.unreadIds.length > 0 ? <span role="alert">
          {lang === "zh" ? "未能确认标为已读" : "Could not confirm marking as read"}
        </span> : null}
      </div> : null}
    {themeSyncState !== "applied" ? <VStateSurface tone="error" title={themeSyncState === "unknown" ? (lang === "zh" ? "主题变更结果未确认" : "Theme change is unconfirmed") : themeSyncState === "conflict" ? (lang === "zh" ? "助理主题与全局主题不同" : "Assistant and global themes differ") : (lang === "zh" ? "主题尚未同步" : "Theme is not synchronized")}
      actions={<><VButton isDisabled={themePending} onClick={() => { if (themeGate.current) return; themeGate.current = true; setThemePending(true); void requestWorkbenchTheme(readStoredWorkbenchTheme()).then(result => { if (result !== "superseded") setThemeSyncState(result); }).finally(() => { themeGate.current = false; setThemePending(false); }); }}>{lang === "zh" ? "使用助理主题" : "Use assistant theme"}</VButton>
        <VButton isDisabled={themePending} onClick={() => { if (themeGate.current) return; themeGate.current = true; setThemePending(true); void useAuthorityTheme().then(result => { if (result !== "superseded") setThemeSyncState(result); }).finally(() => { themeGate.current = false; setThemePending(false); }); }}>{lang === "zh" ? "使用全局主题" : "Use global theme"}</VButton></>} /> : null}
    {expanded && status.data && status.isError && statusDegradeTone !== "quiet" ? <VStateSurface density="compact"
      tone={statusDegradeTone === "error" && !notificationsHosted ? "error" : "unavailable"}
      title={statusDegradeTone === "error" ? copy.statusStale : copy.statusDelayed}
      data-launcher-assistant-status-retry
      actions={<>
        <VButton isPending={statusRetryPending} isDisabled={statusRetryPending}
          onClick={() => void retryStatus()}>{statusRetryPending ? copy.retrying : copy.retry}</VButton>
        {hostRestartEligible ? <VButton variant="secondary" isPending={hostRestartPending}
          isDisabled={hostRestartPending || statusRetryPending}
          onClick={openAssistantRestartConfirmation}>{hostRestartPending ? copy.restartAssistantPending : copy.restartAssistant}</VButton> : null}
      </>}>
      {status.error ? launcherAssistantErrorText(status.error, lang) : null}
    </VStateSurface> : null}
    {showWelcome ? <LauncherAssistantWelcome lang={lang} onPrompt={changeDraft}
      setup={modelSetupNeeded ? { state: modelSetupState, title: setupTitle, hint: setupHint, action: setupAction } : undefined} /> : null}
    {detail.data ? <FollowupQueueTogglePauseContext.Provider value={queueEnabled ? followupQueue.handleFollowupQueueTogglePause : null}>
    <LazyConversationView
      runtimeApi={launcherConversationApi}
      sessionId={detail.data.id} title={detail.data.title || identity?.displayName || copy.title}
      phase={resolveSessionActivity(detail.data).execution} messages={historyAttachments.messages}
      activeTurnMessage={activeLayer?.sessionId === sessionId ? activeTurnLayerToConversationMessage(activeLayer) : undefined}
      hasEarlierMessages={Boolean(detail.data.messageWindow?.hasEarlier)} earlierMessagesLoading={earlierMessagesLoading}
      onLoadEarlierMessages={() => void loadEarlierMessages()}
      onVisibleTimelineMessageIds={setVisibleMessageIds}
      turnError={detail.data.lastTurnError}
      defaultFileContext={detail.data.defaultFileContext} assistantDisplayName={displayName}
      assistantAvatarImageUrl={assistantAvatarImage?.url}
      userDisplayName={resolveChatUserDisplayName(status.data?.operatorProfile?.displayName)} userAvatarPreset={status.data?.operatorProfile?.avatarPreset}
      userAvatarImageUrl={avatarImage?.url}
      showHeader={false} showSessionOverview={false} showMentalSnapshots={false}
      // The embedded page reads at standard density; the compact surface
      // paddings stay exclusive to the 400px floating window.
      density={embedded ? "default" : "compact"} composerVariant="codex"
      composerValue={draft} composerPlaceholder={copy.placeholder} composerDisabled={sendPending || sendUnconfirmed || controlPending || dawnPending || Boolean(pendingQuestion)}
      composerHidden={Boolean(pendingQuestion)}
      composerPending={sendPending || controlPending || stopping || dawnPending} composerActionMode={actionMode}
      // While busy, a control RPC is the stop request; the queue/send submit is
      // its own pending source so queueing never borrows the stopping copy.
      composerStopPending={controlPendingMode === "stop" || stopping} composerSubmitPending={sendPending}
      followupQueue={followupQueue.followupQueue}
      onFollowupQueueUpdate={queueEnabled ? followupQueue.handleFollowupQueueUpdate : undefined}
      onFollowupQueueRemove={queueEnabled ? followupQueue.handleFollowupQueueRemove : undefined}
      onFollowupQueueMove={queueEnabled ? followupQueue.handleFollowupQueueMove : undefined}
      onFollowupQueueSteer={queueEnabled ? followupQueue.handleFollowupQueueSteer : undefined}
      onFollowupQueueSendNow={queueEnabled ? followupQueue.handleFollowupQueueSendNow : undefined}
      followupQueueSteerLabel={copy.safeGuidance}
      composerAttachmentInputDisabled={status.data?.attachmentVersion !== 1 || sendPending || sendUnconfirmed || controlPending || dawnPending}
      composerAttachments={attachments}
      composerReferences={composerReferences}
      composerReferenceOptions={[]}
      onAddComposerReference={addComposerReference}
      onRemoveComposerReference={removeComposerReference}
      onAddComposerAttachments={addAttachments} onRemoveComposerAttachment={removeAttachment}
      onRetryComposerAttachment={id => void uploadAttachments(id)} onRetryComposerAttachmentUploads={() => void uploadAttachments()}
      composerError={attachments.some(item => item.kind === "image") && status.data?.settings?.supportsImageInput === false ? copy.imageUnsupported
        : attachments.some(item => item.uploadStatus === "failed") ? (lang === "zh" ? "附件上传失败，请重试。" : "Attachment upload failed; retry.") : followupQueue.error}
      submitLabel={sendUnconfirmed ? copy.retry : copy.send} submitPendingLabel={copy.sending}
      composerActionDisabled={sendPending || controlPending || dawnPending || (modelSetupNeeded && !sendUnconfirmed && actionMode !== "stop") || (attachments.length > 0 && status.data?.attachmentVersion !== 1) || (actionMode === "stop" ? stopping || !resolveSessionStopTurnId(detail.data, acceptedTurnId) : actionMode === "send" && !sendUnconfirmed && !draft.trim() && !attachments.length)}
      onComposerChange={value => { followupQueue.clearError(); changeDraft(value); }} onSubmit={() => void submit()}
      onStop={() => void stopTurn()} onContinueTurn={() => void continueTurn()}
      composerContextRing={composerContextRing}
      composerCacheUsage={composerCacheUsage}
      onEditUserMessage={editMessageToComposer}
      editUserMessageLabel={copy.editAsNew}
      editUserMessageDisabled={sendPending || sendUnconfirmed || controlPending || dawnPending || busy || stopping}
      onSwitchMessageVersion={switchMessageVersion}
      branchVersionSwitchDisabled={busy || stopping || switchHeadPending}
      onRegenerateAssistantMessage={regenerateMessage}
      regenerableAssistantMessageId={regenerableAssistantMessageId}
      regenerateDisabled={busy || stopping || sendPending || sendUnconfirmed || controlPending || dawnPending || modelSetupNeeded || regeneratePending}
      regeneratePending={regeneratePending}
      onSafeGuidance={() => void submitGuidance("safe")}
      onInterruptGuidance={() => void submitGuidance("interrupt")}
      safeGuidanceLabel={copy.safeGuidance} safeGuidancePendingLabel={copy.safeGuidancePending}
      interruptGuidanceLabel={copy.interruptGuidance} interruptGuidancePendingLabel={copy.interruptGuidancePending}
      composerSafeGuidancePending={guidancePendingMode === "safe" || followupQueue.guidancePending}
      composerInterruptGuidancePending={guidancePendingMode === "interrupt"}
      composerLeadingControl={<><ChatComposerPlusMenu lang={lang} showCapabilities={false} showReferences={false}
        budget={budget}
        sessionReferences={[]} onAddAttachments={addAttachments}
        onAttachSecret={input => addSecretAttachment(input)}
        secretRequest={secretRequest} onSecretRequestDismiss={dismissSecretRequest}
        attachmentDisabled={status.data?.attachmentVersion !== 1 || sendPending || sendUnconfirmed || controlPending || dawnPending} />
        <LauncherManagementPermissionControl state={managementPermission} lang={lang} /></>}
      composerModelControl={status.data ? <LauncherAssistantModelControl key={sessionId} lang={lang}
        modelId={status.data.settings?.modelId || ""} modelDisplay={modelDisplay}
        choices={status.data.settings?.modelChoices} pending={modelConfigPending}
        selectionDisabled={busy || stopping || sendPending || sendUnconfirmed || controlPending || dawnPending}
        onModelChange={modelId => void changeModel(modelId)}
        onOpenSettings={openModelConnectionSettings} showSetupAction={false} /> : undefined}
      composerPrecedingContent={<>
      {modelSetupNeeded && !showWelcome ? <VStateSurface density="compact" tone="unavailable"
        data-launcher-assistant-model-setup={modelSetupState} title={setupTitle} actions={setupAction}>
        {setupHint}
      </VStateSurface> : null}
      {sendUnconfirmed && !outstanding.current?.answerQuestion ? <VStateSurface density="compact" tone="error" title={copy.unknownSend}
        actions={<VButton onClick={() => void submit()} isDisabled={sendPending || controlPending || stopping}>{copy.retry}</VButton>}>{sendUnknownDetail}</VStateSurface> : null}
      {pendingQuestion ? <LauncherAssistantQuestionCard key={sessionId + ":" + pendingQuestion.id}
        questionId={pendingQuestion.id} questionText={pendingQuestion.questionText} value={answerValue}
        onChange={changeQuestionAnswer} onSubmit={submitQuestionAnswer} lang={lang}
        pending={sendPending} disabled={controlPending || stopping || (!sendUnconfirmed && busy)}
        unconfirmed={sendUnconfirmed}
        error={sendUnconfirmed ? [copy.unknownSend, sendUnknownDetail].filter(Boolean).join(" ") : feedback} /> : null}
      {entryIntent && dismissedEntry !== entryIntent.key ? <VStateSurface density="compact" tone="empty" title={entryIntent.title}
        actions={<><VButton isDisabled={sendPending || controlPending || sendUnconfirmed} onClick={() => {
          void submit({ message: entryIntent.message, requestId: crypto.randomUUID(), preserveDraft: true }).then(attempted => {
            if (attempted) setDismissedEntry(entryIntent.key);
          });
        }}>{entryIntent.label}</VButton><VButton variant="ghost" onClick={() => setDismissedEntry(entryIntent.key)}>{lang === "zh" ? "暂不处理" : "Dismiss"}</VButton></>} /> : null}
      {computerAccess.show ? <PersonalAssistantComputerPanel key={computerAccess.request?.id || "computer-grant"} active={reading} transport={launcherAssistantComputer}
        authorizationRequestId={computerAccess.request?.id} presentation="conversation" onGranted={computerAccess.onGranted} onCollapse={computerAccess.onDismiss}
        prepareContinuation={computerAccess.prepareContinuation} cancelContinuation={computerAccess.cancelContinuation} /> : null}
      {computerAccess.notice ? <p className={petStyles.computerNotice} role="status">{computerAccess.notice}</p> : null}
      {approvalPrompt}</>}
      fallback={<VStateSurface fill tone="loading" title={copy.loading} />}
    />
    </FollowupQueueTogglePauseContext.Provider> : <VStateSurface fill tone={detail.isError ? notificationsHosted ? "unavailable" : "error" : "loading"} title={detail.isError ? notificationsHosted ? copy.conversationUnavailable : copy.unavailable : copy.loading}
      actions={detail.isError ? <VButton isPending={detail.isFetching} isDisabled={detail.isFetching}
        onClick={() => void detail.refetch()}>{detail.isFetching ? copy.retrying : copy.retry}</VButton> : undefined}>{detail.error ? launcherAssistantErrorText(detail.error, lang) : null}</VStateSurface>}
    {!detail.data ? approvalPrompt : null}
    {!notificationsHosted && historyAttachments.missingGenerated ? <VStateSurface tone="error" title={lang === "zh" ? "历史图片缺少附件标识，暂不可查看" : "Historical image has no artifact ID"}
      actions={<VButton onClick={() => void detail.refetch()}>{copy.retry}</VButton>} /> : null}
    {!notificationsHosted && historyAttachments.failed ? <VStateSurface tone="error" title={lang === "zh" ? "历史附件暂不可用（单个文件上限 8 MiB）" : "Historical attachment unavailable (8 MiB per file limit)"}
      actions={<VButton onClick={historyAttachments.retry}>{copy.retry}</VButton>} /> : null}
    {!notificationsHosted && (readingAssets && (avatar.isError || background.isError) || readingAssistantAvatar && assistantAvatar.isError) ? <VStateSurface tone="error"
      title={lang === "zh" ? "部分外观图片暂不可用，聊天仍可使用" : "Some appearance images are unavailable; chat is ready"}
      actions={<VButton onClick={() => { if (readingAssets && avatar.isError) void avatar.refetch(); if (readingAssets && background.isError) void background.refetch(); if (readingAssistantAvatar && assistantAvatar.isError) void assistantAvatar.refetch(); }}>{copy.retry}</VButton>} /> : null}
    {!notificationsHosted && coverage
      ? <VStateSurface tone="unavailable" title={coverage.title}>{coverage.description}</VStateSurface> : null}
    {!notificationsHosted && (deliveryUnavailable || deliveryUnreported)
      ? <VStateSurface tone="error" title={deliveryUnavailable
        ? (lang === "zh" ? "任务自动汇报暂不可用" : "Automatic task reporting is unavailable")
        : (lang === "zh" ? "部分任务结果暂未汇报，可在对话中让助理查询" : "Some task results have not been reported. Ask the assistant to check in chat.")}
        actions={deliveryUnavailable
          ? <VButton isDisabled={status.isFetching} onClick={() => void status.refetch()}>{copy.retry}</VButton>
          : <VButton isDisabled={deliveryAckPending} onClick={() => void acknowledgeDelivery()}>{lang === "zh" ? "已知晓" : "Acknowledge"}</VButton>} /> : null}
    {dispatchApproval && activePreviewError ? <VStateSurface tone="error" title={activePreviewError}
      actions={<VButton onClick={() => { setPreviewAttempt(value => value + 1); void dispatches.refetch(); }}>{copy.retry}</VButton>} /> : null}
    {selectedApprovalTarget && !approval ? <VStateSurface tone={dispatchApproval ? "info" : "unavailable"}
      title={dispatchApproval ? (lang === "zh" ? "正在处理所选任务审批" : "Reviewing the selected task approval")
        : (lang === "zh" ? "所选任务审批已失效或暂不可用，请刷新回执核对。" : "The selected task approval is unavailable; refresh its receipt.")}
      actions={<><VButton onClick={() => void dispatches.refetch()}>{copy.refresh}</VButton><VButton onClick={() => approvalNavigation?.dismiss(selectedApprovalTarget.nonce)}>{lang === "zh" ? "关闭定位" : "Close selection"}</VButton></>} /> : null}
    {approvalError || !notificationsHosted && approvals.isError ? <VStateSurface tone="error" title={approvalError || (lang === "zh" ? "待授权查询暂不可用" : "Pending approvals unavailable")}
      actions={<VButton onClick={() => { setApprovalError(""); setDecidedDispatchKey(""); setPreviewAttempt(value => value + 1); void approvals.refetch(); void dispatches.refetch(); }}>{copy.retry}</VButton>}>{notificationsHosted ? null : approvals.error ? launcherAssistantErrorText(approvals.error, lang) : null}</VStateSurface> : null}
    {(!queueEnabled && detail.data?.queuedTurns?.length) || detail.data?.queueHold
      || (queuedAcceptance && !queuedAcceptance.observed) || queueReadback.removed ? <section data-launcher-assistant-queue
      className={petStyles.receiptPanel}
      aria-label={lang === "zh" ? "原生消息队列" : "Native message queue"}>
      {/* An explicit stop freezes the queue until a new message unfreezes it;
          without this note a frozen queue reads as silently lost work. */}
      {detail.data?.queueHold ? <p role="status" data-launcher-assistant-queue-hold>
        {lang === "zh" ? "队列已暂停：停止后排队消息保持冻结，发送新消息即可恢复。" : "Queue paused: queued messages stay frozen after a stop; send a new message to resume."}
      </p> : null}
      {queuedAcceptance && !queuedAcceptance.observed ? <p role="status">{waitingQueueText}</p> : null}
      {!queueEnabled ? detail.data?.queuedTurns?.map(row => <p key={row.id} role="status">{launcherAssistantQueueLabel(row.status, lang)}{row.lastError ? ` · ${row.lastError}` : ""}</p>) : null}
      {queueReadback.removed ? <p role="status">{removedQueueText}</p> : null}
    </section> : null}
    {continuationUnconfirmed ? <VStateSurface tone="unavailable"
      title={continuationFeedback || (lang === "zh" ? "尚未确认继续请求是否收到，将先核对原请求。" : "Continuation is unconfirmed; the original request will be checked first.")}
      actions={<VButton isPending={continuationReadbackPending}
        isDisabled={controlPending || sendPending || stopping || continuationReadbackPending}
        onClick={() => void continueTurn()}>{continuationReadbackPending ? copy.retrying : copy.retry}</VButton>} /> : null}
    {recoverySaveFailed ? <VStateSurface tone="error" title={lang === "zh" ? "恢复记录未能保存，请保留当前页面并重试。" : "Recovery could not be saved; keep this page open and retry."} /> : null}
    {detail.isError && detail.data && statusDegradeTone !== "error" ? <VStateSurface
      tone={notificationsHosted ? "unavailable" : "error"} title={copy.conversationUnavailable}
      actions={<>
        <VButton isPending={detail.isFetching} isDisabled={detail.isFetching || hostRestartPending}
          onClick={() => void detail.refetch()}>{detail.isFetching ? copy.retrying : copy.retry}</VButton>
        {hostRestartEligible ? <VButton variant="secondary" isPending={hostRestartPending}
          isDisabled={hostRestartPending || detail.isFetching}
          onClick={openAssistantRestartConfirmation}>{hostRestartPending ? copy.restartAssistantPending : copy.restartAssistant}</VButton> : null}
      </>}>
      {launcherAssistantErrorText(detail.error, lang)}
    </VStateSurface> : null}
    {!notificationsHosted && dispatches.isError ? <VStateSurface tone="error" title={copy.receipts}
      actions={<VButton onClick={() => void dispatches.refetch()}>{copy.retry}</VButton>}>{launcherAssistantErrorText(dispatches.error, lang)}</VStateSurface> : null}
    {hostRestartDialog}
    <VConfirmDialog open={Boolean(dawnConfirmation)}
      onOpenChange={open => { if (!open && !dawnPending && !dawnGate.current) setDawnConfirmation(null); }}
      title={lang === "zh" ? `确认${dawnActionCopy?.zh ?? "发送指令"}？` : `Confirm ${dawnActionCopy?.en ?? "Dawn command"}?`} size="sm" tone="neutral"
      description={dawnConfirmation && dawnActionCopy ? <>
        {lang === "zh" ? dawnActionCopy.zhDescription : dawnActionCopy.enDescription}<br />
        <span className="whitespace-pre-wrap break-words">{dawnConfirmation.text}</span>
      </> : ""}
      confirmLabel={lang === "zh" ? "确认发送" : "Send command"} cancelLabel={lang === "zh" ? "取消" : "Cancel"}
      confirmPending={dawnPending} onConfirm={() => void confirmDawnCommand()}
      onCancel={() => { if (!dawnPending && !dawnGate.current) setDawnConfirmation(null); }} />
  </VDenseOpsPage>;
}

function errorMessage(error: unknown, lang: "zh" | "en"): string {
  return launcherAssistantErrorText(error, lang);
}

/** User-facing copy for the unknown-send banner; internal identifiers stay out
 * of the conversation surface. */
function boundedErrorDetail(error: unknown, lang: "zh" | "en"): string {
  return launcherAssistantErrorText(error, lang);
}

/** Launcher control-surface session page: the same assistant conversation
 * embedded full-size in the launcher main pane, without the floating window's
 * pet stage, drag, hide, or expand/collapse resize IPC. */
export function LauncherAssistantEmbeddedRoute() {
  return <LauncherAssistantRoute embedded />;
}
