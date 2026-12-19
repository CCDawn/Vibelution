import type { ProjectionEditContract, SourceAuthorityRef } from "./shared";
import type { TeamCaseState } from "./teams";
import type { AgentInboxMessage, AgentInstance, AgentSupervisionDecision, AgentToolGovernanceRequest, GroupContextEvent, MemoryPolicy, ToolPolicy } from "./agents";

export type SessionSummary = {
  id: string;
  title: string;
  agentId?: string;
  agentCode?: string;
  agentDisplayName?: string;
  agentAvatarImagePath?: string;
  agentAvatarImageUrl?: string;
  agentPrimaryMode?: string;
  agentRoleKey?: string;
  agentPromptTemplateId?: string;
  agentPromptSnapshot?: SessionAgentPromptSnapshot;
  lastPromptAssembly?: SessionPromptAssemblyManifest;
  experimentBinding?: SessionExperimentBinding | null;
  dialogueModelId?: string;
  reasoningEffort?: string;
  agentInboxPendingCount?: number;
  agentPrimaryDirectSessionId?: string;
  agentDirectSessionMismatch?: boolean;
  workspacePath?: string;
  workspaceRoot?: string;
  agentWorkspacePath?: string;
  agentMissingId?: string;
  agentMissing?: boolean;
  agentStatusCode?: string;
  agentStatusMessage?: string;
  status: string;
  taskSummary: string;
  lastActive: string;
  updatedAt: string;
  /** Stable create timestamp for tab order; must not change with running activity. */
  createdAt?: string;
  currentPhase: string;
  /** Session is retained in storage but intentionally absent from normal chat navigation. */
  hiddenFromIndex?: boolean;
  /** Directory pin timestamp (ms epoch); set by the pin/unpin endpoints. */
  pinnedAtMs?: number | null;
  /** Match-centered transcript snippets attached when a search hit the body. */
  searchSnippets?: string[];
  /** User archive hides the row. Agent archive (source agent_archive) stays sealed. */
  archiveState?: {
    status?: string;
    source?: string;
    agentId?: string;
    archivedAt?: string;
    [key: string]: unknown;
  };
  readOnly?: boolean;
  /** Task session driven by an external task; the workbench cannot submit new turns. */
  externalTaskSession?: boolean;
  lastTurnStatus?: string;
  lastTurnTerminalTurnId?: string;
  /** Canonical turn terminal reason: success | failed_runtime | needs_continue | ... */
  terminalReason?: string;
  sessionKind?: "main" | "child" | string;
  sessionRole?: "primary" | "workspace" | "supervised" | string;
  parentSessionId?: string;
  rootSessionId?: string;
  childSessionIds?: string[];
  activeChildSessionId?: string;
  childStatus?: string;
  taskTitle?: string;
  resultCard?: {
    status?: string;
    title?: string;
    summary?: string;
    updatedAt?: string;
    [key: string]: unknown;
  } | null;
  sourceRef?: SourceAuthorityRef;
  projectionEdit?: ProjectionEditContract;
  agentSourceRef?: SourceAuthorityRef | null;
  conversationIndexVisibility?: ConversationIndexVisibility;
  conversationIndexKind?: ConversationIndexKind;
  conversationIndexErrors?: string[];
  teamId?: string;
  teamName?: string;
};

export type SessionExperimentBinding = {
  teamId: string;
  researchProjectId: string;
  experimentName: string;
  agentId: string;
  roleKey: string;
  roleLabel: string;
  attempt: number;
  retryOfSessionId: string;
  createdFromTaskId: string;
  createdAt: string;
};

export type SessionLlmReasoningEffortOption = {
  value: string;
  label: string;
  description: string;
};

export type SessionLlmModelOption = {
  modelId: string;
  modelRef: string;
  label: string;
  model: string;
  providerId: string;
  providerLabel: string;
  providerKind: string;
  apiKeyConfigured: boolean;
  missingApiKey: boolean;
  supportsReasoningEffort: boolean;
  reasoningEffortValues: string[];
  reasoningEffortOptions: SessionLlmReasoningEffortOption[];
  defaultReasoningEffort: string;
  isDefault: boolean;
  reasoningAdapter?: string;
  reasoningEffortMap?: Record<string, string>;
};

export type SessionLlmOptions = {
  sessionId: string;
  currentModelId: string;
  currentReasoningEffort: string;
  model: SessionLlmModelOption | null;
  /** Agent identity and configuration snapshot for Agent-scoped model settings. */
  agentId?: string;
  configRevision?: number;
  /** Active context window and the model's hard maximum, in tokens. */
  contextWindow?: number;
  maxContextWindow?: number;
  /** Full selectable list for per-turn overrides (composer "send once with model" menu). */
  choices?: SessionLlmModelOption[];
};

/** Agent-scoped settings for the model already bound to this session's Agent. */
export type SessionModelParametersUpdate = {
  expectedAgentId: string;
  expectedModelRef: string;
  expectedConfigRevision: number;
  contextWindow: number;
  reasoningEffort: string;
};

/**
 * Sticky per-session model for later sends. Null means follow the session
 * default. `modelId` accepts the canonical modelRef. `reasoningEffort` is set
 * only when that model has a level, and must be one of its supported values.
 * It never rewrites the Agent's pinned model.
 */
export type SessionModelSelection = {
  modelId: string;
  reasoningEffort?: string;
};

/**
 * Per-session budget parameters. `revision` is the server-side
 * optimistic-concurrency guard; null fields follow the model/session defaults.
 */
export type SessionBudgetParameters = {
  revision: number;
  maxCallsPerTurn: number | null;
};

/**
 * PATCH payload for session budget parameters. `revision` must match the
 * server's current revision (409 otherwise). Omitted or null fields clear the
 * override back to defaults.
 */
export type SessionBudgetParametersUpdate = {
  revision: number;
  maxCallsPerTurn?: number | null;
};

/** In-conversation SFT dataset curation decision for one assistant answer. */
export type SessionMessageCurationAction = "include" | "exclude";

export type SessionMessageCurationItem = {
  messageId: string;
  action: SessionMessageCurationAction;
  modelId: string;
  candidateId: string;
  decidedAt: string;
};

export type SessionMessageCurationCountsByModel = {
  modelId: string;
  included: number;
  excluded: number;
};

export type SessionMessageCurationResponse = {
  sessionId: string;
  captureEnabled: boolean;
  items: SessionMessageCurationItem[];
  countsByModel: SessionMessageCurationCountsByModel[];
};

export type SessionMessageCurationMutationResponse = {
  sessionId: string;
  messageId: string;
  action: SessionMessageCurationAction;
  status: "included" | "excluded";
  candidateId: string;
  caseId: string;
  modelId: string;
  datasetName: string;
  summary: string;
};

export type SessionAgentPromptSnapshot = {
  schemaVersion?: number;
  promptTemplateId?: string;
  templateId?: string;
  name?: string;
  category?: string;
  sourcePath?: string;
  sourceExists?: boolean;
  contentHash?: string;
  contentLength?: number;
  corePromptSchemaVersion?: number;
  corePromptHash?: string;
  corePromptLength?: number;
  corePrompts?: Array<{
    name?: string;
    sourcePath?: string;
    contentHash?: string;
    contentLength?: number;
  }>;
  promptAssemblySchemaVersion?: number;
  promptAssembly?: SessionPromptAssemblyManifest;
  capturedAt?: string;
  agentId?: string;
  agentCode?: string;
  agentDisplayName?: string;
  reason?: string;
};

export type SessionPromptAssemblySegment = {
  key?: string;
  tier?: string;
  placement?: string;
  stability?: string;
  trust?: string;
  source?: string;
  required?: boolean;
  chars?: number;
  contentHash?: string;
  estimatedTokens?: number;
  budgetTokens?: number;
  cachePolicy?: string;
  capabilityRequirements?: string[];
  decision?: string;
  decisionReason?: string;
  cacheHit?: boolean;
};

export type SessionPromptAssemblyManifest = {
  schemaVersion?: number;
  assemblyMode?: string;
  modelProtocol?: string;
  capabilityFingerprint?: string;
  permissionFingerprint?: string;
  stablePrefixHash?: string;
  sessionSnapshotHash?: string;
  totalEstimatedTokens?: number;
  budgetTokens?: number;
  segments?: SessionPromptAssemblySegment[];
};

export type SessionQueryResponse = {
  items: SessionSummary[];
  nextCursor: string;
  totalEstimate?: number;
  filters: {
    q: string;
    agentId: string;
    sessionKind: string;
    state: string;
    sort: string;
    teamId?: string;
    limit: number;
    cursor: string;
  };
};

export type ChatWorkbenchBootstrap = {
  activeSessionId: string;
  sessionPage: SessionQueryResponse;
  agents: AgentInstance[];
  conversations: ConversationSummary[];
  /** False only while the backend session directory store is mid-startup. */
  directoryReady?: boolean;
};

export type SessionChildHandoffContext = {
  source: string;
  parentSessionId: string;
  sourceSessionId?: string;
  parentMessageId: string;
  triggeringUserMessage: string;
  splitReason: string;
  inheritedFacts: string[];
  relevantFiles: string[];
  relevantLogs: string[];
  constraints: string[];
  excludedContextSummary: string;
};

export type ConversationSummary = {
  teamId?: string;
  teamName?: string;
  conversationId: string;
  type: "direct_agent" | "group_room" | string;
  title: string;
  agentId?: string;
  agentCode?: string;
  agentDisplayName?: string;
  agentAvatarImagePath?: string;
  agentAvatarImageUrl?: string;
  directSessionId?: string;
  roomId?: string;
  status: string;
  summary: string;
  updatedAt: string;
  workspacePath: string;
  participantCount?: number;
  mode?: string;
  agentPrimaryMode?: string;
  agentRoleKey?: string;
  agentPromptTemplateId?: string;
  dialogueModelId?: string;
  agentInboxPendingCount?: number;
  conversationIndexVisibility?: ConversationIndexVisibility;
  conversationIndexKind?: ConversationIndexKind;
  conversationIndexErrors?: string[];
  agentMissing?: boolean;
  agentStatusCode?: string;
  agentStatusMessage?: string;
  sourceRef?: SourceAuthorityRef;
  projectionEdit?: ProjectionEditContract;
  agentSourceRef?: SourceAuthorityRef | null;
};

export type ConversationQueryFilters = {
  q: string;
  agentId: string;
  teamId: string;
  type: string;
  sort: string;
  limit: number;
  cursor: string;
};

/**
 * Cursor-paginated unified conversation index envelope (GET /api/conversations).
 * Mirrors SessionQueryResponse: integer offset cursor via `nextCursor`.
 */
export type ConversationQueryResponse = {
  items: ConversationSummary[];
  nextCursor: string;
  totalEstimate?: number;
  filters: ConversationQueryFilters;
};

export type ConversationIndexVisibility =
  | "user_visible"
  | "team_private"
  | "internal_recovery"
  | "hidden"
  | string;

export type ConversationIndexKind =
  | "user_chat"
  | "personal_agent"
  | "team_agent"
  | "system_entry"
  | "hidden"
  | "invalid"
  | string;

export type SessionActiveTask = {
  taskId: string;
  kind: string;
  status: string;
  title: string;
  goal: string;
  readFiles: string[];
  changedFiles: string[];
  verificationStatus: string;
  verificationSummary: string;
  latestSummary: string;
  nextAction: string;
  lastUserMessage: string;
  turnCount: number;
  resumeCount: number;
  createdAt: string;
  updatedAt: string;
  defaultFileContext: string;
  previewTabs: string[];
  activePreviewPath: string;
  metadata: Record<string, unknown>;
};

export type ToolCall = {
  callId?: string;
  name: string;
  rawToolName?: string;
  title?: string;
  sequence?: number;
  status: string;
  summary?: string;
  arguments?: Record<string, unknown>;
  resultPreview?: string;
  resultType?: string;
  resultLength?: number;
  error?: string;
  durationMs?: number;
  durationSeconds?: number;
  timeoutSeconds?: number;
  transportStatus?: string;
  semanticStatus?: string;
  exitCode?: number | null;
  timedOut?: boolean;
  failureClass?: string;
  resultKind?: string;
  truncated?: boolean;
  originalLength?: number;
  tracePath?: string;
};

export type ConversationFeedbackEvent = {
  callId?: string;
  sequence: number;
  kind: "thought" | "mental" | "tool" | "status";
  status: string;
  timestamp?: string;
  name?: string;
  summary?: string;
  arguments?: Record<string, unknown>;
  resultPreview?: string;
  resultType?: string;
  resultLength?: number;
  error?: string;
  durationMs?: number;
  durationSeconds?: number;
  timeoutSeconds?: number;
  transportStatus?: string;
  semanticStatus?: string;
  exitCode?: number | null;
  timedOut?: boolean;
  failureClass?: string;
  resultKind?: string;
  truncated?: boolean;
  originalLength?: number;
  tracePath?: string;
  relatedThoughtSequence?: number;
};

export type ConversationTimelineItem = {
  id: string;
  turnId?: string;
  messageId?: string;
  sequence?: number;
  kind: "thought" | "assistant_text" | "operation" | "command_group" | string;
  status?: "pending" | "running" | "completed" | "failed" | string;
  title?: string;
  summary?: string;
  text?: string;
  preview?: string;
  defaultExpanded?: boolean;
  sourceOperationIds?: string[];
  operationIds?: string[];
  metadata?: Record<string, unknown>;
};

export type CodexTranscriptCellKind =
  | "user"
  | "assistant_markdown"
  | "reasoning_summary"
  | "tool_call"
  | "status"
  | "error_notice"
  | "stream_tail"
  | string;

export type CodexTranscriptCellStatus = "pending" | "running" | "completed" | "failed" | "degraded" | string;

export type CodexTranscriptCellTone = "neutral" | "running" | "warning" | "error" | string;

export type CodexRolloutTraceEventKind =
  | "ToolCallStarted"
  | "RuntimeStarted"
  | "RuntimeEnded"
  | "ToolCallEnded"
  | string;

export type CodexRolloutTraceEvent = {
  id: string;
  kind: CodexRolloutTraceEventKind;
  operationId: string;
  toolCallId?: string;
  terminalOperationId?: string;
  terminalId?: string;
  sequence?: number;
  timestamp?: string;
  status: CodexTranscriptCellStatus;
  title: string;
  summary?: string;
  runtimeKind: "terminal" | "tool" | "status" | string;
  rawToolName?: string;
  durationSeconds?: number | null;
  exitCode?: number | null;
  timedOut?: boolean;
  tracePath?: string;
  error?: string;
  modelObservationSource?: "DirectToolCall" | string;
};

export type CodexToolCall = {
  toolCallId: string;
  rawOperationId: string;
  status: CodexTranscriptCellStatus;
  title: string;
  summary?: string;
  rawToolName?: string;
  /** Canonical tool input; names what a running tool is working on. */
  arguments?: Record<string, unknown>;
  runtimeKind: "terminal" | "tool" | string;
  sequence?: number;
  timestamp?: string;
  terminalOperationId?: string;
  tracePath?: string;
  error?: string;
  resultPreview?: string;
  resultType?: string;
  resultLength?: number | null;
  resultKind?: string;
  truncated?: boolean;
  originalLength?: number | null;
};

export type CodexTerminalRequest = {
  displayCommand?: string;
  command?: string[];
  cwd?: string;
};

export type CodexTerminalResult = {
  exitCode?: number | null;
  stdout?: string;
  stderr?: string;
  formattedOutput?: string;
  timedOut?: boolean;
};

export type CodexTerminalOperation = {
  operationId: string;
  toolCallId: string;
  terminalId: string;
  kind: "ExecCommand" | "WriteStdin" | string;
  status: CodexTranscriptCellStatus;
  request?: CodexTerminalRequest;
  result?: CodexTerminalResult;
  durationSeconds?: number | null;
  rawOperationId: string;
  tracePath?: string;
};

export type CodexTerminalSession = {
  terminalId: string;
  createdByOperationId: string;
  operationIds: string[];
  status: CodexTranscriptCellStatus;
};

export type CodexTerminalModelObservation = {
  operationId: string;
  toolCallId: string;
  source: "DirectToolCall" | string;
  callItemIds: string[];
  outputItemIds: string[];
};

export type CodexToolLifecycleModel = {
  toolCalls: CodexToolCall[];
  terminalOperations: CodexTerminalOperation[];
  terminalSessions: CodexTerminalSession[];
  modelObservations: CodexTerminalModelObservation[];
};

export type CodexTranscriptCell = {
  id: string;
  kind: CodexTranscriptCellKind;
  messageId: string;
  status: CodexTranscriptCellStatus;
  tone: CodexTranscriptCellTone;
  channel?: string;
  phase?: string;
  terminal?: boolean;
  provisional?: boolean;
  diagnosticSummary?: Record<string, unknown>;
  title?: string;
  text?: string;
  summary?: string;
  operationIds?: string[];
  rolloutTraceEvents?: CodexRolloutTraceEvent[];
  toolLifecycleModel?: CodexToolLifecycleModel;
  /** Canonical tool input; names what a running tool is working on. */
  toolArguments?: Record<string, unknown>;
  sourceItemId?: string;
  /** Canonical SessionTurnItem type that produced this render cell. */
  originType?: SessionTurnItem["type"];
  /** Canonical item stamps, carried for reasoning-duration derivation only. */
  createdAt?: string;
  updatedAt?: string;
};

export type CodexTranscriptProjection = CodexToolLifecycleModel & {
  version: 1 | number;
  source: "native" | "legacy" | string;
  messageId: string;
  streaming?: boolean;
  cells: CodexTranscriptCell[];
  rolloutEvents?: CodexRolloutTraceEvent[];
};

/**
 * One immutable item within an assistant turn.
 *
 * A turn is the only assistant conversation record.  Text, reasoning, tools,
 * retries and terminal state are separate revisioned items; callers must not
 * reconstruct a second assistant state from top-level message fields.
 */
export type SessionTurnItemStatus = "pending" | "running" | "completed" | "failed";

type SessionTurnItemBase = {
  /** Stable logical identity; `id` changes only when an item revision is emitted. */
  id: string;
  itemId: string;
  version: 3;
  sessionId: string;
  turnId: string;
  status: SessionTurnItemStatus;
  revision: number;
  sequence: number;
  createdAt?: string;
  updatedAt?: string;
  terminal?: boolean;
  title?: string;
  summary?: string;
  diagnosticSummary?: Record<string, unknown>;
  metadata?: Record<string, unknown>;
  /** Historical bodies are bounded on the wire; refetch by itemId on expand. */
  contentTruncated?: boolean;
  contentLength?: number;
};

export type AgentMessageTurnItem = SessionTurnItemBase & {
  type: "agent_message";
  phase: "commentary" | "final_answer";
  text: string;
};

export type ReasoningTurnItem = SessionTurnItemBase & {
  type: "reasoning";
  text: string;
};

export type ToolCallTurnItem = SessionTurnItemBase & {
  type: "tool_call";
  callId: string;
  toolName: string;
  input?: string;
  output?: string;
  /**
   * Semantic outcome of a finished call (degraded/fallback/partial).
   * Orthogonal to `status`: a degraded call still counts as completed, but the
   * transcript surfaces the warning instead of a clean success.
   */
  semanticStatus?: string;
  /**
   * Structured failure facts projected by the turn journal for failed calls
   * only (core/chat/turn_journal.py); absent on legacy items and successes.
   */
  error?: {
    code?: string;
    message?: string;
  };
};

export type RetryTurnItem = SessionTurnItemBase & {
  type: "retry";
  attempt: number;
  targetItemId: string;
  reason: string;
};

export type StatusTurnItem = SessionTurnItemBase & {
  type: "status";
  code: string;
  text: string;
};

export type ErrorTurnItem = SessionTurnItemBase & {
  type: "error";
  code: string;
  text: string;
};

export type SessionTurnItem =
  | AgentMessageTurnItem
  | ReasoningTurnItem
  | ToolCallTurnItem
  | RetryTurnItem
  | StatusTurnItem
  | ErrorTurnItem;

export type MentalStateSnapshot = {
  mood: string;
  feeling: string;
  whisper: string;
  summary: string;
  cognitiveState: string;
  confidence: number;
  sampleSize: number;
  interventionCount: number;
  updatedAt: string;
  source: string;
  intervention?: string;
  metrics?: Record<string, unknown>;
  historyTail?: Array<{
    cognitiveState: string;
    confidence: number;
    timestamp: string;
  }>;
};

export type SessionReferenceAttachment = {
  referenceId?: string;
  /** `session` is the legacy kind; knowledge/file/message kinds resolve at submit time. */
  kind: "session" | "knowledge_item" | "knowledge_base" | "file" | "message" | string;
  sessionId?: string;
  title?: string;
  agentId?: string;
  agentCode?: string;
  agentDisplayName?: string;
  summary?: string;
  createdAt?: string;
  /** knowledge_item references */
  knowledgeItemId?: string;
  /** knowledge_item / knowledge_base references */
  knowledgeBaseId?: string;
  /** file references point at a previously uploaded session artifact */
  artifactId?: string;
  filename?: string;
  /** message references quote one timeline message from a source session */
  sourceSessionId?: string;
  sourceMessageId?: string;
  quote?: string;
};

type ConversationMessageBase = {
  id: string;
  timestamp: string;
  metadata?: Record<string, unknown>;
  /** Stable journal node id; unsafe to derive from the positional message id. */
  nodeId?: string;
  /** Branch metadata for the active path (sibling versions at this fork point). */
  branch?: ConversationMessageBranchInfo;
};

export type ConversationMessageBranchInfo = {
  branchId?: string;
  parentNodeId?: string;
  siblingCount?: number;
  siblingIndex?: number;
  siblingNodeIds?: string[];
  active?: boolean;
};

export type UserConversationMessage = ConversationMessageBase & {
  role: "user";
  content: string;
  attachments?: ConversationAttachment[];
  references?: SessionReferenceAttachment[];
};

/**
 * Provider-observed usage for one completed turn. Present only when the
 * provider reported usage; the UI must fail-open to "no data" otherwise.
 */
export type SessionTurnUsageStats = {
  inputTokens: number;
  completionTokens: number;
  totalTokens: number;
  cachedInputTokens: number;
  /** Measured final LLM call duration in milliseconds; 0 when unknown. */
  elapsedMs: number;
  /** `completionTokens / (elapsedMs / 1000)`; null when not measurable. */
  tokensPerSecond?: number | null;
  recordedAt?: string;
};

export type AssistantConversationTurn = ConversationMessageBase & {
  role: "assistant";
  turnId: string;
  /** Durable turn header start; live overlay messages also preserve their start here. */
  turnStartedAt?: string;
  status: SessionTurnItemStatus;
  turnItems: SessionTurnItem[];
  usageStats?: SessionTurnUsageStats;
};

export type ConversationMessage = UserConversationMessage | AssistantConversationTurn;

export type ConversationAttachment = {
  artifactId: string;
  filename: string;
  url: string;
  imageUrl: string;
  downloadUrl: string;
  contentType: string;
  sizeBytes: number;
  kind: string;
  status: string;
};

/** Server-owned follow-up turn stored while the session is already running. */
export type SessionQueuedTurn = {
  id: string;
  position: number;
  /** `user` is a typed follow-up. `task_notification` and `subagent_message` are system returns. */
  kind?: string;
  /**
   * `queued` waits for the running turn to settle; `paused` holds the row out
   * of draining until resumed (resume re-queues it at the tail); `blocked`
   * needs an edit to retry.
   */
  status: string;
  content: string;
  /** Set while the row is pinned at the head for immediate send after the stop settles. */
  sendNow?: boolean;
  attachments?: Array<{
    id?: string;
    artifactId?: string;
    contentType?: string;
    filename?: string;
    imageUrl?: string;
    sizeBytes?: number;
  }>;
  references?: unknown[];
  lastError?: string;
  clientSubmissionId?: string;
  /** Per-turn model override persisted with the queued row (null = follow session default). */
  modelSelection?: SessionModelSelection | null;
  createdAt?: string;
  updatedAt?: string;
};

export type SessionTurnAcceptedResponse = {
  accepted: boolean;
  sessionId: string;
  turnId: string;
  clientSubmissionId: string;
  status: string;
  acceptedAt: string;
  /** Set when the turn was accepted into the server queue instead of running now. */
  queuedTurnId?: string;
  queuePosition?: number;
};

export type SessionGuidanceMode = "safe" | "interrupt";

export type SessionGuidancePayload = {
  content: string;
  mode: SessionGuidanceMode;
};

export type SessionDeleteResponse = {
  deleted: boolean;
  deletedSessionId: string;
  nextActiveSessionId: string;
};

export type SessionPinResponse = {
  id: string;
  pinned: boolean;
  pinnedAtMs?: number | null;
};

export type SessionBulkDeleteResponse = {
  status: string;
  requestedSessionIds: string[];
  success: Array<{
    sessionId: string;
    deleted?: boolean;
    nextActiveSessionId?: string;
    replacementDirectSessionId?: string;
  }>;
  skipped: Array<{ sessionId: string; reason?: string; message?: string }>;
  failed: Array<{ sessionId: string; reason?: string; message?: string }>;
  summary: {
    requestedCount: number;
    successCount: number;
    skippedCount: number;
    failedCount: number;
  };
  nextActiveSessionId?: string;
  durationMs?: number;
};

/** Safety classification of one checkpointed file in a turn rewind plan. */
export type SessionRewindFileClassification =
  | "safe"
  | "checkpoint_missing"
  | "external_modified"
  | "not_in_checkpoint"
  | "ignored"
  | string;

/** What applying the rewind will do to one file. */
export type SessionRewindFileAction = "restore" | "delete" | "none" | string;

export type SessionRewindFileState = "created" | "modified" | "deleted" | "unchanged" | string;

export type SessionRewindFileItem = {
  path: string;
  action: SessionRewindFileAction;
  classification: SessionRewindFileClassification;
  state: SessionRewindFileState;
  currentExists: boolean;
  currentSize: number;
};

/** Read-only whole-turn rewind plan (`GET /api/sessions/{id}/rewind/{turnId}`). */
export type SessionRewindPreviewResponse = {
  sessionId: string;
  turnId: string;
  files: SessionRewindFileItem[];
  canApply: boolean;
  capabilityNote: string;
};

export type SessionRewindApplyPayload = {
  turnId: string;
  force?: boolean;
};

export type SessionRewindAppliedFile = {
  path: string;
  action?: SessionRewindFileAction;
};

export type SessionRewindSkippedFile = {
  path: string;
  classification?: SessionRewindFileClassification;
};

/** Whole-turn rewind result (`POST /api/sessions/{id}/rewind`), idempotent on replay. */
export type SessionRewindApplyResponse = {
  sessionId: string;
  turnId: string;
  status: string;
  alreadyApplied: boolean;
  applied: SessionRewindAppliedFile[];
  skipped: SessionRewindSkippedFile[];
};

/** One file named by the 409 conflict `detail.unsafeFiles` payload. */
export type SessionRewindUnsafeFile = {
  path: string;
  classification?: SessionRewindFileClassification;
};

/** Local self-contained HTML export request (`POST /api/sessions/{id}/export-html`). */
export type SessionExportHtmlPayload = {
  /** Selected turn ids; empty/missing keeps every turn. */
  turnIds?: string[];
  /** Embed image attachments as base64 data URIs. */
  includeAttachments?: boolean;
};

/**
 * Single-file HTML export document: the client saves `html` as `filename`
 * through a Blob download. `skippedTurnIds` lists requested-but-unknown ids.
 */
export type SessionExportHtmlResponse = {
  filename: string;
  html: string;
  skippedTurnIds: string[];
};

export type SessionTurnErrorRetry = {
  attempt: number;
  maxAttempts: number;
  category?: string;
};

export type SessionTurnError = {
  message: string;
  errorType: string;
  reasonCode?: string;
  reasonSummary?: string;
  reasonDetail?: string;
  httpStatus?: number | null;
  provider?: string;
  providerHost?: string;
  providerErrorType?: string;
  providerErrorMessage?: string;
  model?: string;
  chainStage?: string;
  eventCode?: string;
  traceId?: string;
  protocol?: string;
  recoverable: boolean;
  timestamp: string;
  turnId: string;
  retryHistory?: SessionTurnErrorRetry[];
};

export type SessionRuntimeNotice = {
  id: string;
  kind: string;
  level: "info" | "warning" | "error" | "success";
  message: string;
  timestamp: string;
  source: string;
  turnId?: string;
  previousStatus?: string;
};

/** A question the assistant asked that still waits on the user's answer. */
export type SessionPendingQuestion = {
  id: string;
  questionText: string;
  askedAt: string;
  /** Turn that wrote this slot; stale questions from earlier turns are dropped client-side. */
  turnId: string;
};

export type SessionToolApprovalRequest = {
  requestId: string;
  sessionId: string;
  turnId: string;
  agentId: string;
  callId: string;
  toolName: string;
  approval: string;
  risk: string;
  argumentsHash: string;
  argumentSummary: Record<string, unknown>;
  sessionGrantScope: Record<string, unknown>;
  decisionFingerprint: string;
  configRevision: number;
  configHash: string;
  permissionPreset: string;
  availableDecisions: Array<
    | "accept"
    | "acceptForSession"
    | "acceptForSessionTool"
    | "acceptWithActionWindow"
    | "acceptAlways"
    | "decline"
    | "cancel"
    | string
  >;
  /** Approval belongs to an external/system task; accept requires its owner's bound preview flow. */
  externalTaskApproval?: boolean;
  /** Assistant manage action-window projection; present on manage-tool requests only. */
  assistantActionWindow?: {
    eligible: boolean;
    remainingSeconds: number;
    durationSeconds: number;
    activeWindows: Array<{ action: string; remainingSeconds: number }>;
  };
  createdAt: string;
  status:
    | "pending"
    | "accepted"
    | "accepted_for_session"
    | "accepted_for_session_tool"
    | "accepted_with_action_window"
    | "declined"
    | "cancelled"
    | "expired"
    | string;
  decision: string | null;
  resolvedAt: string | null;
};

export type ChatNextStateSignalSummary = {
  signalId: string;
  sessionId: string;
  turnId: string;
  source: string;
  kind: string;
  polarity: string;
  mode: string;
  relatedEventCode: string;
  createdAt: string;
  summary: string;
};

export type SessionContextCompositionSegment = {
  key: string;
  label: string;
  chars: number;
  tokens: number;
  itemCount: number;
  status: string;
  source: string;
  description: string;
};

export type SessionContextComposition = {
  turnId: string;
  recordedAt: string;
  source: string;
  totalChars: number;
  totalTokens: number;
  limitTokens: number;
  limitSource?: string;
  limitModelId?: string;
  limitAgentId?: string;
  segments: SessionContextCompositionSegment[];
};

export type SessionCacheCompositionSegment = {
  key: string;
  label: string;
  tokens: number;
  status: string;
  source?: string;
  description?: string;
  contentPreview?: string;
  cachePolicy?: string;
  order?: number;
  promptCategory?: string;
  segmentKind?: string;
  accuracy?: string;
  parentKey?: string;
  estimated?: boolean;
  observedStatus?: string;
  observedCachedInputTokens?: number;
  observedMissedInputTokens?: number;
  computedOverestimatedInputTokens?: number;
  providerExtraCachedInputTokens?: number;
  calibrationReason?: string;
};

export type SessionCacheComposition = {
  turnId: string;
  recordedAt: string;
  source: string;
  provider?: string;
  model?: string;
  llmModelId?: string;
  promptCacheScope?: string;
  promptCachePartition?: string;
  inputTokens: number;
  cachedInputTokens: number;
  cacheReadInputTokens?: number;
  cacheCreationInputTokens: number;
  uncachedInputTokens: number;
  cacheHitRate: number;
  cacheUsageObserved?: boolean;
  cacheUsageMissingReason?: string;
  segments: SessionCacheCompositionSegment[];
  computedInputTokens?: number;
  computedCachedInputTokens?: number;
  computedUncachedInputTokens?: number;
  computedCacheHitRate?: number;
  computedSegments?: SessionCacheCompositionSegment[];
  calibratedInputTokens?: number;
  calibratedCachedInputTokens?: number;
  calibratedCacheHitRate?: number;
  calibratedSegments?: SessionCacheCompositionSegment[];
  computedOverestimatedInputTokens?: number;
  providerExtraCachedInputTokens?: number;
  calibrationStatus?: string;
  calibrationReason?: string;
  averageInputTokens?: number;
  averageCachedInputTokens?: number;
  averageCacheHitRate?: number;
  averageObservedTurnCount?: number;
};

export type SessionLlmPayloadTraceSafeMap = Record<string, string | number | boolean | string[] | number[] | Record<string, unknown>>;

export type SessionLlmPayloadTrace = {
  schemaVersion?: number;
  traceId?: string;
  recordedAt?: string;
  phase?: string;
  stream?: boolean;
  role?: string;
  profileId?: string;
  provider?: string;
  model?: string;
  sessionId?: string;
  turnId?: string;
  agentId?: string;
  llmSlot?: string;
  modelId?: string;
  promptPurpose?: string;
  dialogueChainMode?: string;
  messageCount?: number;
  toolCount?: number;
  imageBlockCount?: number;
  messageRoleCounts?: Record<string, number>;
  messageRoles?: string[];
  transport?: string;
  selectedProtocol?: string;
  protocolSource?: string;
  payloadShape?: SessionLlmPayloadTraceSafeMap;
  promptCache?: SessionLlmPayloadTraceSafeMap;
  thinking?: SessionLlmPayloadTraceSafeMap;
  contextAssembly?: SessionLlmPayloadTraceSafeMap;
};

export type SessionMessageWindow = {
  mode: "window" | string;
  totalMessages: number;
  returnedMessages: number;
  oldestMessageIndex: number;
  newestMessageIndex: number;
  hasEarlier: boolean;
  hasLater: boolean;
  nextBeforeMessageIndex?: number | null;
  transcriptScope: "all" | "window" | "none" | string;
};

export type SessionDetail = SessionSummary & {
  /** Guidance endpoint only: where the inserted guidance actually landed. */
  guidanceDelivery?: "guide" | "queue" | "interrupt" | "dropped";
  ledgerSeq?: number;
  activeTurnId?: string;
  /** Active-path leaf node id; branch switching targets any node on a branch. */
  activeLeafId?: string;
  /** Branch id of the current active path. */
  activeBranchId?: string;
  activeTask?: SessionActiveTask | null;
  defaultFileContext: string;
  previewTabs: string[];
  activePreviewPath: string;
  changedFiles: string[];
  readFiles: string[];
  messages: ConversationMessage[];
  messageWindow?: SessionMessageWindow;
  /**
   * Client-only: summary shell painted while the message window is still loading.
   * Never set by the API; cleared when a real detail/select payload arrives.
   */
  provisionalTranscript?: boolean;
  /** Client-only guard while an edit-resubmit replaces the active tail. */
  editResubmitProtection?: {
    targetMessageId: string;
    clientSubmissionId: string;
    baseLedgerSeq?: number;
    supersededTurnId?: string;
    supersededTurnIds?: string[];
    targetMessageIndex?: number;
    phase?: "pending" | "accepted" | "rolled_back";
    acceptedLedgerSeq?: number;
  } | null;
  /**
   * Select handoff (``Prefer: respond-async``): summary/control fields only,
   * empty ``messages``. The windowed GET/SSE stays the transcript authority,
   * so this response must never replace a cached transcript.
   */
  selectedLightweight?: boolean;
  /** False when GET used includeSecondary=false (light poll). */
  secondaryHydrated?: boolean;
  runtimeNotices?: SessionRuntimeNotice[];
  /** Server queue of follow-up turns waiting behind the running turn. */
  queuedTurns?: SessionQueuedTurn[];
  /**
   * Present while an explicit user stop freezes the queued rows
   * (``queued_turn_hold``); sending a new message clears it. Null otherwise.
   */
  queueHold?: {
    reason: string;
    turnId: string;
    heldAt: string;
  } | null;
  contextUsage?: {
    used: number;
    limit: number;
    limitSource?: string;
    limitModelId?: string;
    limitAgentId?: string;
    limitError?: string;
    estimatedTokens: number;
    messageCount: number;
    userMessageCount: number;
    assistantMessageCount: number;
    toolCallCount: number;
    source: string;
  };
  cacheUsage?: {
    lastInputTokens: number;
    lastCachedInputTokens: number;
    lastCacheReadInputTokens?: number;
    lastCacheCreationInputTokens?: number;
    lastUncachedInputTokens?: number;
    turnInputTokens: number;
    turnCachedInputTokens: number;
    turnCacheReadInputTokens?: number;
    turnCacheCreationInputTokens?: number;
    turnUncachedInputTokens?: number;
    turnCacheHitRate: number;
    totalInputTokens: number;
    totalCachedInputTokens: number;
    totalCacheReadInputTokens?: number;
    totalCacheCreationInputTokens?: number;
    totalUncachedInputTokens?: number;
    totalCacheHitRate: number;
    totalObservedTurnCount?: number;
    cacheUsageObserved?: boolean;
    cacheUsageMissingReason?: string;
    updatedAt: string;
    source: string;
  };
  llmUsage?: SessionLlmUsage | null;
  lastContextComposition?: SessionContextComposition | null;
  lastLlmPayloadTrace?: SessionLlmPayloadTrace | null;
  lastCacheComposition?: SessionCacheComposition | null;
  handoffContext?: SessionChildHandoffContext | null;
  lastTurnError?: SessionTurnError | null;
  /**
   * Question the assistant asked and is waiting on the user to answer; null
   * when the slot is empty. Always present on detail payloads (backend clears
   * it on consumption) so every frame overwrites any cached stale value.
   */
  pendingQuestion?: SessionPendingQuestion | null;
  nextStateSignals?: ChatNextStateSignalSummary[];
  groupContextEvents?: GroupContextEvent[];
  agentInboxMessages?: AgentInboxMessage[];
  pendingToolGovernanceRequests?: AgentToolGovernanceRequest[];
  toolPolicy?: ToolPolicy | null;
  memoryPolicy?: MemoryPolicy | null;
  stopRequested: boolean;
  stopRequestedAt: string;
  stopReason: string;
  /** Stop-chain progress (requested / provider_aborted / tools_cancelled / ...). */
  stopStages?: SessionStopStage[];
};

export type SessionStopStage = {
  stage: string;
  at: string;
  [field: string]: unknown;
};

export type SessionLlmUsage = {
  source: "provider_usage" | "missing" | "not_called" | "estimated" | string;
  inputTokens: number;
  outputTokens: number;
  totalTokens: number;
  cachedInputTokens: number;
  cacheReadInputTokens?: number;
  cacheCreationInputTokens: number;
  uncachedInputTokens: number;
  cacheHitRate: number;
  /** Measured final-call duration in ms; 0 when the client did not report it. */
  latencyMs?: number;
  /** Output tokens per second derived from provider usage; null when unmeasurable. */
  tokensPerSecond?: number | null;
  cacheUsageObserved?: boolean;
  cacheUsageMissingReason?: string;
  provider: string;
  model: string;
  recordedAt: string;
};

export type SessionDetailStreamEvent = {
  type: "session_detail";
  sessionId: string;
  ledgerSeq?: number;
  detail: SessionDetail;
};

export type SessionInitialStreamEvent = {
  type: "session_initial";
  sessionId: string;
  ledgerSeq?: number;
  summary: SessionSummary;
  latestMessage?: {
    id: string;
    role: string;
    timestamp: string;
    contentLength: number;
    thoughtLength: number;
    feedbackEventCount: number;
    toolCallCount: number;
    streaming: boolean;
  };
  activeTurnId?: string;
  running?: boolean;
  currentPhase?: string;
  updatedAt?: string;
};

export type SessionAssistantDeltaStreamEvent = {
  type: "assistant_delta";
  sessionId: string;
  turnId: string;
  /**
   * Journal watermark at publish time. NOT a transport sequence: mid-turn
   * journal boundary appends advance it between frames. Retained as the
   * journal cursor (SSE id line / Last-Event-ID resume, edit-resubmit
   * staleness guards); continuity gating must use `deltaSeq` instead.
   */
  ledgerSeq?: number;
  /**
   * This frame's own transport-continuity sequence: monotonic per session,
   * shared by every subscriber. Frames the server coalesced by design widen
   * `deltaSeqFrom` to the oldest merged sequence, so a range that starts
   * beyond `lastApplied + 1` is the only true transport-loss signature.
   */
  deltaSeq?: number;
  /** Oldest delta sequence covered by this frame; equals `deltaSeq` unless coalesced. */
  deltaSeqFrom?: number;
  stage: string;
  turnItems: SessionTurnItem[];
  /**
   * Append-only text fragments for text turn items (agent_message/reasoning)
   * whose body verifiably grew since the last frame on this connection. Items
   * represented here are omitted from `turnItems`; every entry must splice
   * onto the consumer's cached text at exactly `baseLength`, otherwise the
   * append chain is broken and the consumer falls back to a snapshot.
   */
  turnItemAppends?: SessionStreamAppendEntry[];
  /** Present (append-v1) only on frames that use the append channel. */
  streamEncoding?: string;
  updatedAt: string;
  done: boolean;
};

export type SessionStreamAppendEntry = {
  kind: "append";
  itemId: string;
  itemType: string;
  /** Length of the item text the consumer must already hold. */
  baseLength: number;
  appendedLength: number;
  appendedText: string;
};

/** One replayed journal event from a Last-Event-ID resume window. */
export type SessionJournalEventStreamEvent = {
  type: "session_journal_event";
  sessionId: string;
  /** Authoritative journal sequence; matches the SSE id line. */
  seq: number;
  eventId: string;
  turnId: string;
  eventType: string;
  status: string;
  timestamp: string;
  payload?: Record<string, unknown>;
  payloadTruncated?: boolean;
};

/**
 * Resume handover marker after a Last-Event-ID reconnect: `replayed` means the
 * closed interval (fromSeq, toSeq] was fully replayed; `partial` means the gap
 * exceeded the bounded retention window and the consumer must refetch the
 * authoritative body. Live frames that follow carry ledgerSeq >= toSeq.
 */
export type SessionResumeStreamEvent = {
  type: "stream_resume";
  sessionId: string;
  resume: "replayed" | "partial";
  fromSeq: number;
  toSeq: number;
  replayedCount?: number;
};

export type SessionStreamEvent =
  | SessionDetailStreamEvent
  | SessionInitialStreamEvent
  | SessionAssistantDeltaStreamEvent
  | SessionJournalEventStreamEvent
  | SessionResumeStreamEvent;

export type SessionChatReviewCandidateResponse = {
  candidateId: string;
  status: string;
  sessionId: string;
  topicSummary: string;
  turnCount: number;
  qualitySignals: string[];
  rawExcerptPath: string;
  summary: string;
};

export type ChatRoomMode = {
  id: string;
  label: string;
  status: "ready" | "planned" | string;
};

export type ChatRoomPurpose = {
  id: "chat" | "discussion" | "meeting" | string;
  label: string;
  description?: string;
};

export type ChatRoomParticipant = {
  participantId: string;
  kind: string;
  agentId?: string;
  agentCode?: string;
  agentAvatarImageUrl?: string;
  directSessionId?: string;
  sessionId: string;
  title: string;
  workspacePath?: string;
  teamId?: string;
  teamName?: string;
  teamPurpose?: string;
  teamRole?: string;
  teamMemberPurpose?: string;
  teamResponsibilities?: string[];
  agentMissing?: boolean;
  agentStatusCode?: string;
  agentStatusMessage?: string;
  enabled: boolean;
  status: string;
  recentMessages?: Array<{
    role: string;
    content: string;
  }>;
};

export type ChallengeMeetingDisplaySection = {
  title: string;
  bullets: string[];
};

export type ChallengeMeetingDisagreement = {
  issue: string;
  positions: string[];
  unresolvedReason?: string;
};

export type ChallengeMeetingActionItem = {
  ownerRoleId: string;
  action: string;
  dueGate?: string;
};

export type ChallengeMeetingEvidenceRequest = {
  rationale: string;
  candidateRefs?: string[];
  searchEnvelope?: {
    keywords?: string[];
    sourceTypes?: string[];
    evidenceLevels?: string[];
  };
  requirements?: {
    minEvidenceLevel?: string;
    completeness?: string;
  };
};

export type ChallengeMeetingMessagePayload = {
  schemaVersion: 1;
  kind: "challenge_meeting_message";
  display: {
    conclusion: string;
    sections: ChallengeMeetingDisplaySection[];
  };
  protocol: {
    agreements: string[];
    disagreements: ChallengeMeetingDisagreement[];
    risks: string[];
    actionItems: ChallengeMeetingActionItem[];
    knowledgeCandidates: unknown[];
    proposedCandidates: unknown[];
    evidenceRequests: ChallengeMeetingEvidenceRequest[];
  };
  audit: {
    parseStatus: "structured" | "invalid" | string;
    rawModelOutput: string;
    errorCode?: string;
    errorMessage?: string;
  };
};

export type ChatRoomMessage = {
  messageId: string;
  participantId: string;
  agentId?: string;
  speakerCode?: string;
  sessionId: string;
  speakerTitle: string;
  status: string;
  resultStatus?: string;
  content: string;
  summary: string;
  messageKind?: "user_clarification" | "team_discussion" | "team_message" | string;
  audience?: "user" | "internal" | string;
  visibility?: "collapsed_by_default" | "default" | string;
  messagePayload?: ChallengeMeetingMessagePayload;
  errorType?: string;
  supervision?: AgentSupervisionDecision;
  timestamp: string;
};

export type ChatRoomSpeakerProgressState = "queued" | "running" | "settled";

export type ChatRoomSpeakerProgressStatus =
  | ""
  | "completed"
  | "partial"
  | "failed"
  | "blocked"
  | "stopped";

export type ChatRoomSpeakerProgress = {
  participantId: string;
  sessionId: string;
  state: ChatRoomSpeakerProgressState;
  status: ChatRoomSpeakerProgressStatus;
  updatedAt: string;
};

export type ChatRoomRound = {
  roundId: string;
  roomId: string;
  topic: string;
  mode: string;
  purpose: string;
  config: Record<string, unknown>;
  caseState?: TeamCaseState;
  status: string;
  speakerOrder: string[];
  speakerProgress?: ChatRoomSpeakerProgress[];
  messages: ChatRoomMessage[];
  messagesTruncated?: boolean;
  messagesTotalCount?: number;
  summary: string;
  startedAt: string;
  updatedAt: string;
  finishedAt: string;
};

export type ChatRoomRoundAcceptedResponse = {
  accepted: boolean;
  roomId: string;
  roundId: string;
  activeRoundId: string;
  status: string;
  topic: string;
  mode: string;
  purpose: string;
  speakerOrder: string[];
  acceptedAt: string;
};

export type ChatRoomDetail = {
  roomId: string;
  title: string;
  mode: string;
  purpose: string;
  config: Record<string, unknown>;
  participants: ChatRoomParticipant[];
  rounds: ChatRoomRound[];
  status: string;
  activeRoundId: string;
  createdAt: string;
  updatedAt: string;
  availableModes: ChatRoomMode[];
  availablePurposes: ChatRoomPurpose[];
};

export type ChatRoomStreamEvent = {
  type: "chat_room_detail" | string;
  roomId: string;
  detail: ChatRoomDetail;
};

/**
 * One append-only room timeline event (GET /api/chat-rooms/{id}/timeline).
 * ``seq`` is monotonic per room and doubles as the read cursor unit. The wire
 * keys ``from``/``to`` mirror the backend DTO, whose ``from`` field is
 * keyword-aliased on the Python side. ``payload`` is type-specific: message
 * events carry the same public shape as the room detail message projection,
 * round_state events carry round lifecycle snapshots, member_change events
 * carry membership deltas, and artifact events are schema-only today (no
 * backend write path yet).
 */
export type ChatRoomTimelineEvent = {
  eventId: string;
  roomId: string;
  seq: number;
  type: "message" | "round_state" | "member_change" | "artifact" | string;
  roundId?: string;
  from?: string;
  to?: string;
  payload: Record<string, unknown>;
  createdAt: string;
  schemaVersion?: number;
};

/** Cursor-paged read-only room timeline page (cursor = last seen seq). */
export type ChatRoomTimelineResponse = {
  roomId: string;
  cursor: number;
  limit: number;
  events: ChatRoomTimelineEvent[];
  nextCursor: number;
  hasMore: boolean;
};

/**
 * Speaker streaming delta frame pushed on the group room SSE stream.
 * Field-level contract with the backend chat_room_stream_capture fan-out:
 * `content` is the CUMULATIVE answer text (a full snapshot per frame, not an
 * append-only chunk); `seq` is monotonically increasing per
 * (roundId, participantId), so frames that are not strictly newer are dropped
 * as late/reordered; a `done` frame with a terminal `status` ends the stream,
 * and the finished message is retired from the streaming bubble once the
 * timeline projection (or the legacy detail fallback) shows the delivered
 * message — the room snapshot no longer blanks the buffer on arrival.
 */
export type ChatRoomSpeakerDeltaEvent = {
  type: "chat_room_speaker_delta";
  roomId: string;
  roundId: string;
  participantId: string;
  sessionId: string;
  turnId: string;
  seq: number;
  stage: string;
  content: string;
  done: boolean;
  status: string;
};

export type ChatRoomSpeakerStateEvent = ChatRoomSpeakerProgress & {
  type: "chat_room_speaker_state";
  roomId: string;
  roundId: string;
};
