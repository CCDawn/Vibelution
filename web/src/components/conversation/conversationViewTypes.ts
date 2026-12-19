import type { ReactNode } from "react";

import type { ComposerDraftStore } from "./composerDraftStore";

import type {
  ChatNextStateSignalSummary,
  ConversationMessage,
  SessionReferenceAttachment,
  SessionLlmModelOption,
  SessionTurnError,
  SkillLibraryItem,
  AgentPermissionPreset,
} from "../../api/types";
import type { TurnAvatarResolution } from "./conversationTurnAvatar";
import type { ReferenceTypeaheadOption } from "./conversationReferenceTypeahead";
import type { ConversationStreamingFramePaintMetrics } from "./conversationStreamingMetrics";
import type { ComposerQueueItem } from "./composerFollowupQueueModel";
import type { ComposerContextRingModel } from "../../routes/chat/composerContextModel";
import type { ComposerCacheUsageModel } from "./composerCacheUsageModel";

export type ConversationProcessDisplayMode = "answer" | "trace";

import type { ConversationForkScope } from "./ConversationForkSessionDialog";
export type { ConversationForkScope };

export type ConversationComposerAttachment = {
  id: string;
  filename: string;
  previewUrl: string;
  sizeBytes: number;
  contentType: string;
  /** "secret" chips carry a masked label plus a backend `sec_` reference only. */
  kind?: "image" | "document" | "secret";
  /** Per-attachment upload lifecycle; undefined means not attempted yet. */
  uploadStatus?: "pending" | "uploading" | "uploaded" | "failed";
  /** Backend artifact id held by an already-uploaded chip (reused on resubmit). */
  artifactId?: string;
};

export type ConversationLlmControl = {
  model: SessionLlmModelOption | null;
  currentReasoningEffort: string;
  disabled: boolean;
  pending: boolean;
  onReasoningEffortChange: (reasoningEffort: string) => void;
};

/** Read-only Agent model identity shown in the composer. */
export type ConversationTurnModelControl = {
  sessionId: string;
  agentId?: string;
  configRevision?: number;
  model: SessionLlmModelOption | null;
  contextWindow?: number;
  maxContextWindow?: number;
  currentReasoningEffort: string;
  loading?: boolean;
  error?: boolean;
  pending?: boolean;
  errorMessage?: string;
  onSave: (parameters: { contextWindow: number; reasoningEffort: string }) => void;
};

export type ConversationComposerVariant = "compact" | "codex";

export type ConversationPermissionControl = {
  value: AgentPermissionPreset;
  disabled: boolean;
  pending: boolean;
  agentName?: string;
  onChange: (permissionPreset: AgentPermissionPreset) => void;
};

/** Codex-style per-call tool approval bound into the transcript tool activity. */
export type ConversationToolApprovalSurface = {
  /** Match against the open tool cell name (e.g. web_fetch_tool). */
  toolName?: string;
  /** Pre-built approval card (owned by the chat route). */
  content: ReactNode;
};

export type ConversationViewProps = {
  /** Same transcript UI, with host-scoped reads/writes and separate query keys. */
  runtimeApi?: {
    cacheKey: string;
    fetchConfigBootstrap: typeof import("../../api/config").fetchConfigBootstrap;
    fetchMessageCuration: typeof import("../../api/chat").fetchSessionMessageCuration;
    setMessageCuration: typeof import("../../api/chat").setSessionMessageCuration;
  };
  sessionId: string;
  title: string;
  phase: string;
  messages: ConversationMessage[];
  /** Optional IDs represented by mounted virtual rows, including folded source messages. */
  onVisibleTimelineMessageIds?: (ids: string[]) => void;
  activeTurnMessage?: ConversationMessage;
  /**
   * True while the session message window is still hydrating after a switch.
   * Empty timeline then shows a loading surface instead of the empty-session copy.
   */
  transcriptPending?: boolean;
  /**
   * Session workspace root forwarded to the markdown renderer: workspace-file
   * links in assistant markdown resolve against it (desktop-bridge open).
   * Absent/relative roots keep the legacy inert-anchor behavior.
   */
  sessionWorkspacePath?: string;
  className?: string;
  density?: "default" | "compact";
  composerVariant?: ConversationComposerVariant;
  eyebrowLabel?: string;
  assistantDisplayName?: string;
  assistantAvatarImageUrl?: string;
  assistantAvatarFallback?: string;
  resolveTurnAvatar?: (message: ConversationMessage) => TurnAvatarResolution | undefined;
  userDisplayName?: string;
  userAvatarPreset?: string;
  userAvatarImageUrl?: string;
  taskSummary?: string;
  /** Session-level changed files for Codex-style turn footer badge. */
  changedFiles?: string[];
  defaultFileContext: string;
  summaryItems?: Array<{
    label: string;
    value: string;
  }>;
  stats?: Array<{
    label: string;
    value: string | number;
  }>;
  headerActions?: ReactNode;
  supplementalContent?: ReactNode;
  showHeader?: boolean;
  showSessionOverview?: boolean;
  showMentalSnapshots?: boolean;
  showComposer?: boolean;
  processDisplayMode?: ConversationProcessDisplayMode;
  /**
   * Companion sessions use a private, chat-like transcript surface: process
   * events stay internal and the active turn gets one "typing" affordance.
   * Ordinary Agent sessions keep the native process transcript unchanged.
   */
  companionMode?: boolean;
  autoScrollToLatest?: boolean;
  hasEarlierMessages?: boolean;
  earlierMessagesLoading?: boolean;
  onStreamingFramePaint?: (metrics: ConversationStreamingFramePaintMetrics) => void;
  /**
   * The draft lives outside this component on purpose: it changes on every
   * keystroke, and passing it here re-rendered the whole session view.
   */
  /**
   * Live draft store. When a caller does not pass one (static previews,
   * storybook-style fixtures), the view falls back to `composerValue`.
   */
  composerDraftStore?: ComposerDraftStore;
  /** @deprecated Prefer composerDraftStore; kept for static fixtures. */
  composerValue?: string;
  composerPlaceholder: string;
  /** Read-only reason shared by disabled message actions; same copy as the read-only composer placeholder. */
  readOnlyReason?: string;
  composerDisabled: boolean;
  /** Per-session AI "next prompt" suggestion (Tab to complete) for the idle composer. */
  promptSuggestionEnabled?: boolean;
  /** Explicit one-shot request used by destructive route handoffs. */
  composerFocusSignal?: string;
  onComposerFocusRequestSettled?: (focusSignal: string) => void;
  composerActionDisabled?: boolean;
  composerActionMode?: "send" | "stop" | "continue";
  composerPending: boolean;
  /** The stop request is in flight or its native acknowledgement is pending. */
  composerStopPending?: boolean;
  /** Submit request awaiting acknowledgement; never a queued receipt. */
  composerSubmitPending?: boolean;
  composerSafeGuidancePending?: boolean;
  composerInterruptGuidancePending?: boolean;
  composerError?: string;
  composerGuidance?: string;
  followupQueue?: ComposerQueueItem[];
  composerAttachments?: ConversationComposerAttachment[];
  composerReferences?: SessionReferenceAttachment[];
  slashCommandSuggestions?: SkillLibraryItem[];
  /**
   * Skill-library catalog health for the slash panel (ZCode panel sections
   * parity): the skills section renders loading/error placeholders instead of
   * silently reading as "no skills".
   */
  slashSkillsCatalogState?: "ready" | "loading" | "error";
  /**
   * Candidate rows for the composer "@" reference type-ahead (knowledge bases,
   * knowledge items, session files — same source as the plus-menu picker).
   */
  composerReferenceOptions?: ReferenceTypeaheadOption[];
  composerAttachmentInputDisabled?: boolean;
  /** Route-owned leading composer control, such as the formal Chat plus menu. */
  composerLeadingControl?: ReactNode;
  /** Host-owned model control in the same toolbar position as the Agent model.
   * Omitted hosts retain the native turnModelControl unchanged. */
  composerModelControl?: ReactNode;
  /** Route-owned panel mounted directly above the composer surface (e.g. the
   * embedded assistant page's collapsible dispatch receipts). */
  composerPrecedingContent?: ReactNode;
  /** Keep the editor mounted but visually hidden while a route-owned answer
   * surface occupies its dock. Ordinary sessions keep the default false. */
  composerHidden?: boolean;
  permissionControl?: ConversationPermissionControl;
  /** Pending tool approval shown under the matching running tool (Codex-style). */
  toolApproval?: ConversationToolApprovalSurface | null;
  llmControl?: ConversationLlmControl;
  /** Current Agent model and its context/reasoning settings; model switching is not exposed here. */
  turnModelControl?: ConversationTurnModelControl;
  /** /模型 opens the current Agent configuration. */
  onOpenAgentModelConfig?: () => void;
  /** Compact context composition ring (left of send). */
  composerContextRing?: ComposerContextRingModel | null;
  composerCacheUsage?: ComposerCacheUsageModel | null;
  onOpenComposerContextDetail?: () => void;
  /** Client-side /新会话 builtin: create a session and navigate to it. */
  onCreateSession?: () => void;
  /**
   * Ordinary-chat side column. Empty prompt opens a new side chat.
   * A non-empty prompt is sent there when `send` is true, and only prefilled when false.
   */
  onOpenSideChat?: (draft: string, send: boolean) => void;
  /** Ordinary chat only. Opens this workspace file in the right column. */
  onOpenRailFile?: (path: string) => void;
  turnError?: SessionTurnError | null;
  nextStateSignals?: ChatNextStateSignalSummary[];
  submitLabel?: string;
  submitPendingLabel?: string;
  stopLabel?: string;
  stopPendingLabel?: string;
  safeGuidanceLabel?: string;
  safeGuidancePendingLabel?: string;
  interruptGuidanceLabel?: string;
  interruptGuidancePendingLabel?: string;
  editingMessageId?: string;
  editUserMessageLabel?: string;
  editUserMessageDisabled?: boolean;
  composerModeNotice?: string;
  composerModeTargetPreview?: string;
  cancelComposerModeLabel?: string;
  onComposerChange: (value: string) => void;
  onAddComposerAttachments?: (files: FileList | File[]) => void;
  onRemoveComposerAttachment?: (attachmentId: string) => void;
  /** Retry the upload of one failed attachment chip; never auto-sends the draft. */
  onRetryComposerAttachment?: (attachmentId: string) => void;
  /** Retry every failed attachment chip at once (composer error-row action). */
  onRetryComposerAttachmentUploads?: () => void;
  onAddComposerReference?: (reference: SessionReferenceAttachment) => void;
  onRemoveComposerReference?: (referenceId: string) => void;
  onEditUserMessage?: (message: ConversationMessage) => void;
  onRegenerateAssistantMessage?: (message: ConversationMessage) => void;
  onSwitchMessageVersion?: (message: ConversationMessage, targetNodeId: string) => void;
  branchVersionSwitchDisabled?: boolean;
  /**
   * Branch feature fork exit: opens the route-owned fork flow for one journal
   * node. ConversationView mounts the scope dialog; useConversationForkSession
   * owns its state. The route executes the API call and navigates to the new
   * session.
   */
  onForkSessionFromNode?: (
    message: ConversationMessage,
    scope: ConversationForkScope,
  ) => Promise<void> | void;
  regenerableAssistantMessageId?: string;
  regenerateDisabled?: boolean;
  regeneratePending?: boolean;
  onRetryTurn?: () => void;
  retryTurnDisabled?: boolean;
  retryTurnPending?: boolean;
  onCancelComposerMode?: () => void;
  onLoadEarlierMessages?: () => void;
  onSubmit: () => void;
  onStop?: () => void;
  onContinueTurn?: () => void;
  onSafeGuidance?: () => void;
  onInterruptGuidance?: () => void;
  onFollowupQueueUpdate?: (id: string, text: string) => void;
  onFollowupQueueRemove?: (id: string) => void;
  onFollowupQueueMove?: (fromIndex: number, toIndex: number) => void;
  /** Steer the running turn with one queued item instead of waiting for drain. */
  onFollowupQueueSteer?: (id: string) => void;
  followupQueueSteerLabel?: string;
  /** Stop the running turn and send one queued item next (send-now promotion). */
  onFollowupQueueSendNow?: (id: string) => void;
};
