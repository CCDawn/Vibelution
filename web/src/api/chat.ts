import { fetchJson, fetchJsonWithTimeout, isFetchJsonHttpError } from "./client";
import type { SessionReferenceAttachment,
  ChatRoomDetail,
  ChatRoomMode,
  ChatRoomPurpose,
  ChatRoomRoundAcceptedResponse,
  ChatRoomTimelineResponse,
  ChatWorkbenchBootstrap,
  ConversationAttachment,
  ConversationQueryResponse,
  ConversationSummary,
  SessionChatReviewCandidateResponse,
  SessionDeleteResponse,
  SessionBulkDeleteResponse,
  SessionBudgetParameters,
  SessionBudgetParametersUpdate,
  SessionDetail,
  SessionExportHtmlPayload,
  SessionExportHtmlResponse,
  SessionGuidanceMode,
  SessionTurnItem,
  SessionLlmOptions,
  SessionMessageCurationAction,
  SessionMessageCurationMutationResponse,
  SessionMessageCurationResponse,
  SessionModelSelection,
  SessionModelParametersUpdate,
  SessionPinResponse,
  SessionQueryResponse,
  SessionQueuedTurn,
  SessionRewindApplyPayload,
  SessionRewindApplyResponse,
  SessionRewindPreviewResponse,
  SessionRewindUnsafeFile,
  SessionSummary,
  SessionToolApprovalRequest,
  SessionTurnAcceptedResponse,
} from "./types";

// The chat-room SSE surface is fetched with the guarded control-token transport
// and classifies aborts through the shared client helpers. Routes consume them
// from this domain module — never from `api/client` directly
// (fullStackApiBoundary.test.ts).
export { fetchWithControl, isFetchAbortError, isFetchJsonHttpError } from "./client";

export function isSessionNotFoundError(error: unknown) {
  const message = error instanceof Error ? error.message : String(error ?? "");
  return /session not found|会话不存在|未找到会话|未找到当前会话/i.test(message);
}

export type SessionToolApprovalDecision =
  | "accept"
  | "acceptForSession"
  | "acceptForSessionTool"
  | "acceptWithActionWindow"
  | "acceptAlways"
  | "decline";

export type SessionExternalToolApprovalDecision = "accept" | "decline" | "cancel";

export type SessionExternalToolApprovalPreview = {
  taskId: string;
  sessionId: string;
  agentId: string;
  requestId: string;
  turnId: string;
  callId: string;
  toolName: string;
  revision: string;
  approval: string;
  risk: string;
  permissionPreset: string;
  decisionFingerprint: string;
  configRevision: number;
  configHash: string;
  argumentsJson: string;
  executionArgumentsJson: string;
};

const EXTERNAL_APPROVAL_PREVIEW_FIELDS = [
  "taskId",
  "sessionId",
  "agentId",
  "requestId",
  "turnId",
  "callId",
  "toolName",
  "revision",
  "approval",
  "risk",
  "permissionPreset",
  "decisionFingerprint",
  "configRevision",
  "configHash",
  "argumentsJson",
  "executionArgumentsJson",
] as const;
const EXTERNAL_APPROVAL_REVISION = /^[0-9a-f]{64}(?![\s\S])/;
const EXTERNAL_APPROVAL_DECISIONS: readonly SessionExternalToolApprovalDecision[] = [
  "accept",
  "decline",
  "cancel",
];
const EXTERNAL_APPROVAL_PREVIEW_INVALID =
  "External task approval preview could not be verified. Refresh and try again.";

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

export function parseSessionExternalToolApprovalPreview(
  value: unknown,
  request: SessionToolApprovalRequest,
): SessionExternalToolApprovalPreview {
  if (!isRecord(value)) throw new Error(EXTERNAL_APPROVAL_PREVIEW_INVALID);
  const row = value;
  if (
    Object.keys(row).length !== EXTERNAL_APPROVAL_PREVIEW_FIELDS.length
    || !EXTERNAL_APPROVAL_PREVIEW_FIELDS.every((field) => Object.hasOwn(row, field))
    || typeof row.revision !== "string"
    || !EXTERNAL_APPROVAL_REVISION.test(row.revision)
    || typeof row.configRevision !== "number"
    || !Number.isSafeInteger(row.configRevision)
    || row.configRevision < 1
  ) {
    throw new Error(EXTERNAL_APPROVAL_PREVIEW_INVALID);
  }
  for (const field of EXTERNAL_APPROVAL_PREVIEW_FIELDS) {
    if (field === "configRevision" || field === "revision") continue;
    const item = row[field];
    if (typeof item !== "string" || item.length === 0) {
      throw new Error(EXTERNAL_APPROVAL_PREVIEW_INVALID);
    }
  }
  if (
    row.sessionId !== request.sessionId
    || row.requestId !== request.requestId
    || row.agentId !== request.agentId
    || row.turnId !== request.turnId
    || row.callId !== request.callId
    || row.toolName !== request.toolName
    || row.approval !== request.approval
    || row.risk !== request.risk
    || row.permissionPreset !== request.permissionPreset
    || row.decisionFingerprint !== request.decisionFingerprint
    || row.configRevision !== request.configRevision
    || row.configHash !== request.configHash
  ) {
    throw new Error(EXTERNAL_APPROVAL_PREVIEW_INVALID);
  }
  try {
    for (const field of ["argumentsJson", "executionArgumentsJson"] as const) {
      const parsed: unknown = JSON.parse(row[field] as string);
      if (!isRecord(parsed)) throw new Error("not an object");
    }
  } catch {
    throw new Error(EXTERNAL_APPROVAL_PREVIEW_INVALID);
  }
  return row as SessionExternalToolApprovalPreview;
}

export async function fetchSessionToolApprovalExternalPreview(
  request: SessionToolApprovalRequest,
): Promise<SessionExternalToolApprovalPreview> {
  if (request.externalTaskApproval !== true) {
    throw new Error("This is not an external task approval.");
  }
  const result: unknown = await fetchJson<unknown>(
    `/api/sessions/${encodeURIComponent(request.sessionId)}/tool-approvals/${encodeURIComponent(request.requestId)}/external-preview`,
  );
  return parseSessionExternalToolApprovalPreview(result, request);
}

export async function resolveSessionToolApprovalExternalDecision(
  request: SessionToolApprovalRequest,
  decision: SessionExternalToolApprovalDecision,
  expectedRevision: string,
): Promise<SessionToolApprovalRequest> {
  if (request.externalTaskApproval !== true) {
    throw new Error("This is not an external task approval.");
  }
  if (!EXTERNAL_APPROVAL_DECISIONS.includes(decision)) {
    throw new Error("External task approval decision is invalid.");
  }
  if (typeof expectedRevision !== "string" || !EXTERNAL_APPROVAL_REVISION.test(expectedRevision)) {
    throw new Error("External task approval revision is invalid.");
  }
  const result: unknown = await fetchJson<unknown>(
    `/api/sessions/${encodeURIComponent(request.sessionId)}/tool-approvals/${encodeURIComponent(request.requestId)}/external-decision`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ decision, expected_revision: expectedRevision }),
    },
  );
  const expectedStatus = decision === "accept"
    ? "accepted"
    : decision === "decline"
      ? "declined"
      : "cancelled";
  if (
    !isRecord(result)
    || result.requestId !== request.requestId
    || result.sessionId !== request.sessionId
    || result.agentId !== request.agentId
    || result.turnId !== request.turnId
    || result.callId !== request.callId
    || result.toolName !== request.toolName
    || result.externalTaskApproval !== true
    || result.status !== expectedStatus
    || result.decision !== decision
  ) {
    throw new Error("External task approval outcome could not be confirmed. Refresh and try again.");
  }
  return result as SessionToolApprovalRequest;
}

export function listPendingSessionToolApprovals(
  sessionId: string,
): Promise<SessionToolApprovalRequest[]> {
  return fetchJson<SessionToolApprovalRequest[]>(
    `/api/sessions/${encodeURIComponent(sessionId)}/tool-approvals?status=pending`,
  );
}

export function resolveSessionToolApprovalDecision(
  request: SessionToolApprovalRequest,
  decision: SessionToolApprovalDecision,
): Promise<SessionToolApprovalRequest> {
  return fetchJson<SessionToolApprovalRequest>(
    `/api/sessions/${encodeURIComponent(request.sessionId)}/tool-approvals/${encodeURIComponent(request.requestId)}/decision`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ decision }),
    },
  );
}

/** Server-projected result of the b3 one-click development trust bundle. */
export type SessionDevelopmentTrustResult = {
  sessionId: string;
  requestId: string;
  grantedTools: string[];
};

/**
 * b3 one click: trust the execute/write development tools for this session.
 * The server resolves the pending request like acceptForSessionTool and adds
 * the same tool-level session grants for the remaining bundle tools.
 */
export function trustSessionDevelopmentTools(
  sessionId: string,
  requestId: string,
): Promise<SessionDevelopmentTrustResult> {
  return fetchJson<SessionDevelopmentTrustResult>(
    `/api/sessions/${encodeURIComponent(sessionId)}/tool-approvals/${encodeURIComponent(requestId)}/trust-development-session`,
    { method: "POST" },
  );
}

/**
 * Adds a completed chat session to the human review queue.
 * Keep this request in the chat API boundary instead of a route lifecycle hook.
 */
export function createSessionChatReviewCandidate(
  sessionId: string,
): Promise<SessionChatReviewCandidateResponse> {
  return fetchJson<SessionChatReviewCandidateResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/chat-review-candidate`,
    { method: "POST" },
  );
}

export type SessionQueryParams = {
  limit?: number;
  cursor?: string;
  q?: string;
  agentId?: string;
  sessionKind?: string;
  state?: string;
  sort?: string;
  teamId?: string;
};

export function pinChatSession(sessionId: string): Promise<SessionPinResponse> {
  return fetchJson<SessionPinResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/pin`,
    { method: "POST" },
  );
}

export function unpinChatSession(sessionId: string): Promise<SessionPinResponse> {
  return fetchJson<SessionPinResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/unpin`,
    { method: "POST" },
  );
}

export function listSessionChildSessions(sessionId: string): Promise<SessionSummary[]> {
  return fetchJson<SessionSummary[]>(
    `/api/sessions/${encodeURIComponent(sessionId)}/child-sessions`,
  );
}

export type SessionChildCreateResult = {
  childSessionId: string;
  parentSessionId: string;
  status?: string;
  autoStarted?: boolean;
  switched?: boolean;
};

export function createSessionChild(
  sessionId: string,
  payload: {
    userRequest: string;
    taskTitle?: string;
    autoStart?: boolean;
    switchToChild?: boolean;
    source?: string;
    announceOnParent?: boolean;
  },
): Promise<SessionChildCreateResult> {
  return fetchJson<SessionChildCreateResult>(
    `/api/sessions/${encodeURIComponent(sessionId)}/child-sessions`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
    },
  );
}

export function querySessions(
  params: SessionQueryParams = {},
  init?: { signal?: AbortSignal },
): Promise<SessionQueryResponse> {
  const search = new URLSearchParams();
  if (params.limit != null) {
    search.set("limit", String(params.limit));
  }
  if (params.cursor) {
    search.set("cursor", params.cursor);
  }
  if (params.q) {
    search.set("q", params.q);
  }
  if (params.agentId) {
    search.set("agentId", params.agentId);
  }
  if (params.sessionKind) {
    search.set("sessionKind", params.sessionKind);
  }
  if (params.state) {
    search.set("state", params.state);
  }
  if (params.sort) {
    search.set("sort", params.sort);
  }
  if (params.teamId) {
    search.set("teamId", params.teamId);
  }
  const suffix = search.toString();
  return fetchJson<SessionQueryResponse>(
    suffix ? `/api/sessions/query?${suffix}` : "/api/sessions/query",
    { signal: init?.signal },
  );
}

export type ConversationQueryParams = {
  limit?: number;
  cursor?: string;
  q?: string;
  agentId?: string;
  teamId?: string;
  /** "direct_agent" | "group_room" — empty keeps both halves of the index. */
  type?: string;
};

export function queryConversations(
  params: ConversationQueryParams = {},
  init?: { signal?: AbortSignal },
): Promise<ConversationQueryResponse> {
  const search = new URLSearchParams();
  if (params.limit != null) {
    search.set("limit", String(params.limit));
  }
  if (params.cursor) {
    search.set("cursor", params.cursor);
  }
  if (params.q) {
    search.set("q", params.q);
  }
  if (params.agentId) {
    search.set("agentId", params.agentId);
  }
  if (params.teamId) {
    search.set("teamId", params.teamId);
  }
  if (params.type) {
    search.set("type", params.type);
  }
  const suffix = search.toString();
  return fetchJson<ConversationQueryResponse>(
    suffix ? `/api/conversations?${suffix}` : "/api/conversations",
    { signal: init?.signal },
  );
}

export function fetchChatWorkbenchBootstrap(init?: {
  signal?: AbortSignal;
}): Promise<ChatWorkbenchBootstrap> {
  return fetchJson<ChatWorkbenchBootstrap>("/api/sessions/bootstrap?limit=50", {
    signal: init?.signal,
  });
}

export function getActiveSession(): Promise<{ activeSessionId: string }> {
  return fetchJson<{ activeSessionId: string }>("/api/sessions/active");
}

export function listSessions(): Promise<SessionSummary[]> {
  return fetchJson<SessionSummary[]>("/api/sessions");
}

export type SessionDetailQueryOptions = {
  messageLimit?: number;
  beforeMessageIndex?: number;
  transcriptScope?: "all" | "window" | "none";
  includeSecondary?: boolean;
  signal?: AbortSignal;
};

export type SessionSecondaryLists = Pick<
  SessionDetail,
  "id" | "secondaryHydrated" | "nextStateSignals" | "groupContextEvents" |
  "agentInboxMessages" | "pendingToolGovernanceRequests"
>;

export function fetchSessionSecondaryLists(sessionId: string, signal: AbortSignal) {
  // Older servers ignore the selector. Bound their fallback window as well.
  return fetchJson<SessionSecondaryLists>(
    `/api/sessions/${encodeURIComponent(sessionId)}?messageLimit=1&transcriptScope=none&secondaryOnly=true`,
    { signal },
  );
}

export function fetchSessionDetail(
  sessionId: string,
  options: SessionDetailQueryOptions = {},
): Promise<SessionDetail> {
  const search = new URLSearchParams();
  if (options.messageLimit != null) {
    search.set("messageLimit", String(options.messageLimit));
  }
  if (options.transcriptScope) {
    search.set("transcriptScope", options.transcriptScope);
  }
  if (options.beforeMessageIndex && options.beforeMessageIndex > 0) {
    search.set("beforeMessageIndex", String(options.beforeMessageIndex));
  }
  if (options.includeSecondary === false) {
    search.set("includeSecondary", "false");
  }
  const suffix = search.toString();
  const path = `/api/sessions/${encodeURIComponent(sessionId)}`;
  return fetchJson<SessionDetail>(suffix ? `${path}?${suffix}` : path, {
    signal: options.signal,
  });
}

export function fetchSessionTurnItem(
  sessionId: string,
  turnId: string,
  itemId: string,
  options: { signal?: AbortSignal } = {},
): Promise<{ item: SessionTurnItem }> {
  const path = `/api/sessions/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(turnId)}/items/${encodeURIComponent(itemId)}`;
  return fetchJson<{ item: SessionTurnItem }>(path, { signal: options.signal });
}


export function createChatSession(
  payload: {
    agentId?: string;
    title?: string;
  },
  idempotencyKey?: string,
): Promise<SessionDetail> {
  return fetchJson<SessionDetail>("/api/sessions", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Prefer: "respond-async",
      ...(idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {}),
    },
    body: JSON.stringify(payload),
  });
}

export function selectChatSession(sessionId: string): Promise<SessionDetail> {
  return fetchJson<SessionDetail>(
    `/api/sessions/${encodeURIComponent(sessionId)}/select`,
    {
      method: "POST",
      headers: { Prefer: "respond-async" },
    },
  );
}

export function updateChatSession(
  sessionId: string,
  payload: { title?: string; agentId?: string },
): Promise<SessionDetail> {
  return fetchJson<SessionDetail>(`/api/sessions/${encodeURIComponent(sessionId)}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
}

export async function deleteChatSession(sessionId: string): Promise<SessionDeleteResponse> {
  try {
    return await fetchJson<SessionDeleteResponse>(`/api/sessions/${encodeURIComponent(sessionId)}`, {
      method: "DELETE",
      headers: {
        Prefer: "respond-async",
      },
    });
  } catch (error) {
    if (isSessionNotFoundError(error)) {
      return {
        deleted: true,
        deletedSessionId: sessionId,
        nextActiveSessionId: "",
      };
    }
    throw error;
  }
}

export function bulkDeleteChatSessions(sessionIds: string[]): Promise<SessionBulkDeleteResponse> {
  return fetchJson<SessionBulkDeleteResponse>("/api/sessions/bulk-delete", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ sessionIds }),
  });
}

/**
 * Local self-contained HTML export: the server assembles one single-file
 * document (escaped content, base64-embedded images) that the caller saves via
 * a Blob download. Unknown requested turn ids ride back on `skippedTurnIds`.
 */
export function exportSessionHtml(
  sessionId: string,
  payload: SessionExportHtmlPayload = {},
): Promise<SessionExportHtmlResponse> {
  return fetchJson<SessionExportHtmlResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/export-html`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        turnIds: payload.turnIds ?? [],
        includeAttachments: payload.includeAttachments ?? true,
      }),
    },
  );
}

export function fetchSessionLlmOptions(sessionId: string): Promise<SessionLlmOptions> {
  return fetchJson<SessionLlmOptions>(
    `/api/sessions/${encodeURIComponent(sessionId)}/llm-options`,
  );
}

/** Updates only context and reasoning for the Agent's currently bound model. */
export function updateSessionModelParameters(
  sessionId: string,
  parameters: SessionModelParametersUpdate,
): Promise<SessionLlmOptions> {
  return fetchJson<SessionLlmOptions>(
    `/api/sessions/${encodeURIComponent(sessionId)}/model-parameters`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(parameters),
    },
  );
}

/** Per-session budget limits (tool calls per turn, thinking budget characters). */
export function fetchSessionBudgetParameters(sessionId: string): Promise<SessionBudgetParameters> {
  return fetchJson<SessionBudgetParameters>(
    `/api/sessions/${encodeURIComponent(sessionId)}/budget-parameters`,
  );
}

/**
 * Patches per-session budget limits. A 409 means the client's `revision`
 * fell behind the server; refetch and retry against the fresh revision.
 * Validation failures come back as 422.
 */
export function updateSessionBudgetParameters(
  sessionId: string,
  parameters: SessionBudgetParametersUpdate,
): Promise<SessionBudgetParameters> {
  return fetchJson<SessionBudgetParameters>(
    `/api/sessions/${encodeURIComponent(sessionId)}/budget-parameters`,
    {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(parameters),
    },
  );
}

export function fetchSessionMessageCuration(sessionId: string): Promise<SessionMessageCurationResponse> {
  return fetchJson<SessionMessageCurationResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/curation`,
  );
}

/**
 * Includes/excludes one settled assistant answer in the SFT dataset.
 * A 409 means the answer already lives in the other side's dataset; the
 * server-authored Chinese copy rides on `FetchJsonHttpError.message`.
 */
export function setSessionMessageCuration(
  sessionId: string,
  messageId: string,
  action: SessionMessageCurationAction,
): Promise<SessionMessageCurationMutationResponse> {
  return fetchJson<SessionMessageCurationMutationResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/messages/${encodeURIComponent(messageId)}/curation`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ action }),
    },
  );
}

export type SessionPromptSuggestionResponse = {
  sessionId: string;
  turnId: string;
  suggestion: string | null;
  reason?: string;
};

/**
 * Asks the backend for the AI "next prompt" suggestion of the latest turn.
 * The backend reports the precise skip reason in `reason` instead of failing,
 * so callers keep the composer silent on any non-`ok` outcome.
 */
export function fetchSessionPromptSuggestion(
  sessionId: string,
  options: { afterTurnId?: string; signal?: AbortSignal } = {},
): Promise<SessionPromptSuggestionResponse> {
  return fetchJson<SessionPromptSuggestionResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/prompt-suggestion`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ afterTurnId: options.afterTurnId ?? "" }),
      signal: options.signal,
    },
  );
}

export type SessionComposerStarter = {
  heading: string;
  command: string;
};

export type SessionComposerExampleResponse = {
  command: string | null;
  starters?: SessionComposerStarter[];
};

/** Deterministic starter prompt derived from the project's frequently edited files. */
export function fetchSessionComposerExample(
  sessionId: string,
  options: { signal?: AbortSignal } = {},
): Promise<SessionComposerExampleResponse> {
  return fetchJson<SessionComposerExampleResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/composer-example`,
    { signal: options.signal },
  );
}

export function uploadSessionImageAttachment(
  sessionId: string,
  init: { contentType?: string; filename: string; body: Blob },
): Promise<ConversationAttachment> {
  return fetchJson<ConversationAttachment>(
    `/api/sessions/${encodeURIComponent(sessionId)}/attachments`,
    {
      method: "POST",
      headers: {
        "Content-Type": init.contentType || "application/octet-stream",
        "X-Vibelution-Filename": encodeURIComponent(init.filename),
      },
      body: init.body,
    },
  );
}

export type SessionAttachmentPathRegistration = {
  localPath: string;
  contentType?: string;
  filename: string;
};

/**
 * Zero-copy registration upload for desktop local files.
 *
 * The desktop shell resolves the real local path; the backend reads the file
 * in place and stores it, so the bytes never travel through the renderer.
 * Distinguished from the binary upload by the JSON content type. Any 4xx
 * lets the caller fall back to the binary upload transparently.
 */
export function registerSessionImageAttachmentFromPath(
  sessionId: string,
  init: SessionAttachmentPathRegistration,
): Promise<ConversationAttachment> {
  return fetchJson<ConversationAttachment>(
    `/api/sessions/${encodeURIComponent(sessionId)}/attachments`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        localPath: init.localPath,
        contentType: init.contentType || "application/octet-stream",
        filename: init.filename,
      }),
    },
  );
}

const SESSION_SECRET_ATTACHMENT_ID_PATTERN = /^sec_[A-Za-z0-9_-]{16,64}$/;
const SESSION_SECRET_VALUE_MAX_CHARS = 8192;
const SESSION_SECRET_LABEL_MAX_CHARS = 120;
const SESSION_SECRET_LABEL_CONTROL_CHARS = /[\u0000-\u001f\u007f-\u009f]/;

export type SessionSecretAttachmentUpload = {
  attachmentId: string;
  kind: "user_secret";
  label?: string;
};

function parseSessionSecretAttachmentUpload(result: unknown): SessionSecretAttachmentUpload {
  if (!result || typeof result !== "object" || Array.isArray(result)) {
    throw new Error("隐私附件暂存响应无效。");
  }
  const record = result as Record<string, unknown>;
  const keys = Object.keys(record);
  const allowedKeySet = keys.length === 2
    ? keys.every((key) => key === "attachmentId" || key === "kind")
    : keys.length === 3
      ? keys.every((key) => key === "attachmentId" || key === "kind" || key === "label")
      : false;
  if (
    !allowedKeySet
    || typeof record.attachmentId !== "string"
    || !SESSION_SECRET_ATTACHMENT_ID_PATTERN.test(record.attachmentId)
    || record.kind !== "user_secret"
  ) {
    throw new Error("隐私附件暂存响应无效。");
  }
  if (!Object.prototype.hasOwnProperty.call(record, "label")) {
    return { attachmentId: record.attachmentId, kind: "user_secret" };
  }
  if (
    typeof record.label !== "string"
    || record.label.length > SESSION_SECRET_LABEL_MAX_CHARS
    || SESSION_SECRET_LABEL_CONTROL_CHARS.test(record.label)
  ) {
    throw new Error("隐私附件暂存响应无效。");
  }
  return {
    attachmentId: record.attachmentId,
    kind: "user_secret",
    label: record.label,
  };
}

/**
 * Stage one personal-assistant privacy attachment in process memory.
 *
 * The plaintext rides only the request body; the response is a value-free
 * `sec_` receipt. Local and transport errors never echo the submitted value.
 */
export async function uploadSessionSecretAttachment(
  sessionId: string,
  value: string,
  label?: string,
): Promise<SessionSecretAttachmentUpload> {
  const normalizedSessionId = String(sessionId ?? "").trim();
  if (!normalizedSessionId) {
    throw new Error("会话标识无效。");
  }
  const rawValue = String(value ?? "");
  if (!rawValue.trim()) {
    throw new Error("请粘贴隐私内容后再提交。");
  }
  if (rawValue.length > SESSION_SECRET_VALUE_MAX_CHARS) {
    throw new Error("隐私内容过长。");
  }
  const normalizedLabel = String(label ?? "").trim();
  if (
    normalizedLabel.length > SESSION_SECRET_LABEL_MAX_CHARS
    || SESSION_SECRET_LABEL_CONTROL_CHARS.test(normalizedLabel)
  ) {
    throw new Error("显示名无效。");
  }
  const payload = normalizedLabel
    ? { value: rawValue, label: normalizedLabel }
    : { value: rawValue };
  let result: unknown;
  try {
    result = await fetchJson<unknown>(
      `/api/sessions/${encodeURIComponent(normalizedSessionId)}/attachments/secret`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      },
    );
  } catch {
    throw new Error("隐私附件暂存失败，请重试。");
  }
  return parseSessionSecretAttachmentUpload(result);
}

/** Exact native snapshot the operator chose to continue; stale clicks fail closed. */
export type SessionContinuationExpectation = {
  turnId: string;
  headId: string;
  ledgerSeq: number;
  agentId: string;
};

export function submitSessionMessage(
  sessionId: string,
  payload: {
    content: string;
    clientSubmissionId: string;
    contentUtf8Base64: string;
    attachmentIds: string[];
    references: unknown[];
    mentalModelEnabled?: boolean;
    runtimeStatusEnabled?: boolean;
    turnStatusTail?: unknown;
    /** Opt in to the server queue when a turn is already running. */
    queueIfBusy?: boolean;
    continuation?: SessionContinuationExpectation;
    /** One-shot per-turn model override; absent/undefined follows the session default. */
    modelSelection?: SessionModelSelection | null;
  },
): Promise<SessionTurnAcceptedResponse> {
  return fetchJson<SessionTurnAcceptedResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/messages`,
    {
      priority: "high",
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Prefer: "respond-async",
      },
      body: JSON.stringify(payload),
    },
  );
}

function readQueuedTurnsResponse(payload: { queuedTurns?: SessionQueuedTurn[] }): SessionQueuedTurn[] {
  return Array.isArray(payload?.queuedTurns) ? payload.queuedTurns : [];
}

export function listSessionQueuedTurns(sessionId: string): Promise<SessionQueuedTurn[]> {
  return fetchJson<{ queuedTurns?: SessionQueuedTurn[] }>(
    `/api/sessions/${encodeURIComponent(sessionId)}/queued-turns`,
  ).then(readQueuedTurnsResponse);
}

export function updateSessionQueuedTurn(
  sessionId: string,
  queuedTurnId: string,
  payload: { content?: string; position?: number; status?: "paused" | "queued" },
): Promise<SessionQueuedTurn[]> {
  return fetchJson<{ queuedTurns?: SessionQueuedTurn[] }>(
    `/api/sessions/${encodeURIComponent(sessionId)}/queued-turns/${encodeURIComponent(queuedTurnId)}`,
    {
      method: "PATCH",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
    },
  ).then(readQueuedTurnsResponse);
}

export function removeSessionQueuedTurn(
  sessionId: string,
  queuedTurnId: string,
): Promise<SessionQueuedTurn[]> {
  return fetchJson<{ queuedTurns?: SessionQueuedTurn[] }>(
    `/api/sessions/${encodeURIComponent(sessionId)}/queued-turns/${encodeURIComponent(queuedTurnId)}`,
    {
      method: "DELETE",
    },
  ).then(readQueuedTurnsResponse);
}

/** Promotes one queued turn to the head and stops the running turn (send-now). */
export function sendNowSessionQueuedTurn(
  sessionId: string,
  queuedTurnId: string,
  payload: { expectedTurnId?: string } = {},
): Promise<{ queuedTurns: SessionQueuedTurn[]; stopRequested: boolean }> {
  return fetchJson<{ queuedTurns?: SessionQueuedTurn[]; stopRequested?: boolean }>(
    `/api/sessions/${encodeURIComponent(sessionId)}/queued-turns/${encodeURIComponent(queuedTurnId)}/send-now`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ expectedTurnId: payload.expectedTurnId || null }),
    },
  ).then((payload) => ({
    queuedTurns: readQueuedTurnsResponse(payload),
    stopRequested: Boolean(payload.stopRequested),
  }));
}

export function editResubmitSessionMessage(
  sessionId: string,
  payload: {
    messageId: string;
    baseMessageId?: string;
    clientSubmissionId: string;
    content: string;
    contentUtf8Base64: string;
    attachmentIds?: string[];
    mentalModelEnabled?: boolean;
    runtimeStatusEnabled?: boolean;
    turnStatusTail?: unknown;
  },
): Promise<SessionDetail> {
  return fetchJson<SessionDetail>(
    `/api/sessions/${encodeURIComponent(sessionId)}/messages/edit-resubmit`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
    },
  );
}

export function regenerateSessionMessage(
  sessionId: string,
  payload: {
    messageId: string;
    baseMessageId?: string;
    clientSubmissionId: string;
    mentalModelEnabled?: boolean;
    runtimeStatusEnabled?: boolean;
    turnStatusTail?: unknown;
  },
): Promise<SessionDetail> {
  return fetchJson<SessionDetail>(
    `/api/sessions/${encodeURIComponent(sessionId)}/messages/regenerate`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
    },
  );
}

// The server re-projects the active path and publishes a full snapshot; the
// client never computes branch trees, so this is a plain snapshot mutation.
export function switchSessionHead(
  sessionId: string,
  payload: { nodeId: string },
): Promise<SessionDetail> {
  return fetchJson<SessionDetail>(
    `/api/sessions/${encodeURIComponent(sessionId)}/head`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
    },
  );
}

// Running-turn stops answer with a control ack (id + stopping phase fields, no
// transcript). mergeSessionDetailMessageWindow patches those fields without
// replacing the cached message list; the worker publishes the full detail.
export function stopSessionTurn(sessionId: string, turnId: string): Promise<SessionDetail> {
  return fetchJson<SessionDetail>(`/api/sessions/${encodeURIComponent(sessionId)}/stop`, {
    priority: "high",
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ turnId }),
  });
}

// Branch feature fork exit: the server copies the journal path ending at the
// node into a brand-new session and returns the new session detail. The source
// session is never modified; a running source turn answers with 409.
export function forkSessionFromNode(
  sessionId: string,
  payload: { nodeId: string; scope?: "visible_path" | "with_branches" },
): Promise<SessionDetail> {
  return fetchJson<SessionDetail>(
    `/api/sessions/${encodeURIComponent(sessionId)}/fork`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ nodeId: payload.nodeId, scope: payload.scope ?? "visible_path" }),
    },
  );
}

export function submitSessionGuidance(
  sessionId: string,
  payload: {
    content: string;
    mode: SessionGuidanceMode;
    attachmentIds?: string[];
    references?: SessionReferenceAttachment[];
    /** 提交身份：服务器把它写进 journal metadata，前端据此认领回显行。 */
    steeredQueuedTurnId?: string;
    clientSubmissionId?: string;
  },
): Promise<SessionDetail> {
  return fetchJson<SessionDetail>(
    `/api/sessions/${encodeURIComponent(sessionId)}/guidance`,
    {
      priority: "high",
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify(payload),
    },
  );
}

// Whole-turn file rewind over the file-change ledger: preview is read-only,
// apply is a strict batch restore with an explicit force escape hatch. The
// server stays the only safety authority — the client never pre-filters files.
export function previewSessionTurnRewind(
  sessionId: string,
  turnId: string,
): Promise<SessionRewindPreviewResponse> {
  return fetchJson<SessionRewindPreviewResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/rewind/${encodeURIComponent(turnId)}`,
  );
}

export function applySessionTurnRewind(
  sessionId: string,
  payload: SessionRewindApplyPayload,
): Promise<SessionRewindApplyResponse> {
  return fetchJson<SessionRewindApplyResponse>(
    `/api/sessions/${encodeURIComponent(sessionId)}/rewind`,
    {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ turnId: payload.turnId, force: payload.force ?? false }),
    },
  );
}

/**
 * Extracts `detail.unsafeFiles` from a strict rewind 409 conflict. Tolerates
 * both body shapes (`{detail: {unsafeFiles}}` and flat `unsafeFiles`) and
 * string-only entries; returns [] for every other failure.
 */
export function sessionRewindUnsafeFilesFromError(error: unknown): SessionRewindUnsafeFile[] {
  if (!isFetchJsonHttpError(error)) return [];
  const payload: unknown = error.details;
  if (!payload || typeof payload !== "object") return [];
  const candidates: unknown[] = [payload];
  const detail = (payload as { detail?: unknown }).detail;
  if (detail && typeof detail === "object") {
    candidates.unshift(detail);
  }
  for (const candidate of candidates) {
    const rawFiles = (candidate as { unsafeFiles?: unknown }).unsafeFiles;
    if (!Array.isArray(rawFiles)) continue;
    const files: SessionRewindUnsafeFile[] = [];
    for (const raw of rawFiles) {
      if (typeof raw === "string") {
        if (raw.trim()) files.push({ path: raw });
        continue;
      }
      const entry = raw as { path?: unknown; classification?: unknown };
      if (typeof entry?.path !== "string" || !entry.path.trim()) continue;
      files.push({
        path: entry.path,
        classification: typeof entry.classification === "string" ? entry.classification : undefined,
      });
    }
    if (files.length) return files;
  }
  return [];
}

export function listChatRoomModes(): Promise<ChatRoomMode[]> {
  return fetchJson<ChatRoomMode[]>("/api/chat-rooms/modes");
}

export function listChatRoomPurposes(): Promise<ChatRoomPurpose[]> {
  return fetchJson<ChatRoomPurpose[]>("/api/chat-rooms/purposes");
}

export function fetchChatRoomDetail(
  roomId: string,
  options?: { signal?: AbortSignal },
): Promise<ChatRoomDetail> {
  return fetchJson<ChatRoomDetail>(`/api/chat-rooms/${encodeURIComponent(roomId)}`, {
    signal: options?.signal,
  });
}

/**
 * Read-only cursor page of the room's append-only timeline log. ``cursor`` is
 * the last seq the caller has seen; the response carries events with
 * ``seq > cursor`` in ascending order plus ``nextCursor``/``hasMore`` for the
 * next forward page. This endpoint — not the room detail snapshot — is the
 * group transcript's read authority.
 */
export function fetchChatRoomTimeline(
  roomId: string,
  options?: { cursor?: number; limit?: number; signal?: AbortSignal },
): Promise<ChatRoomTimelineResponse> {
  const params = new URLSearchParams();
  if (options?.cursor != null) params.set("cursor", String(Math.max(0, Math.trunc(options.cursor))));
  if (options?.limit != null) params.set("limit", String(Math.max(0, Math.trunc(options.limit))));
  const suffix = params.size ? `?${params.toString()}` : "";
  return fetchJson<ChatRoomTimelineResponse>(
    `/api/chat-rooms/${encodeURIComponent(roomId)}/timeline${suffix}`,
    { signal: options?.signal },
  );
}

export function createChatRoom(payload: {
  title: string;
  agentIds: string[];
  mode: string;
  purpose: string;
}): Promise<ChatRoomDetail> {
  const { title, agentIds, mode, purpose } = payload;
  return fetchJson<ChatRoomDetail>("/api/chat-rooms", {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({ title, agentIds, mode, purpose }),
  });
}

export function updateChatRoom(
  roomId: string,
  payload: {
    title: string;
    participantSessionIds: string[];
    mode: string;
    purpose: string;
  },
): Promise<ChatRoomDetail> {
  return fetchJsonWithTimeout<ChatRoomDetail>(`/api/chat-rooms/${encodeURIComponent(roomId)}`, {
    method: "PATCH",
    timeoutMs: 30_000,
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      title: payload.title,
      participantSessionIds: payload.participantSessionIds,
      mode: payload.mode,
      purpose: payload.purpose,
    }),
  });
}

export type ChatRoomDeleteResponse = {
  deleted: boolean;
  roomId: string;
};

export function deleteChatRoom(roomId: string): Promise<ChatRoomDeleteResponse> {
  return fetchJsonWithTimeout<ChatRoomDeleteResponse>(`/api/chat-rooms/${encodeURIComponent(roomId)}`, {
    method: "DELETE",
    timeoutMs: 30_000,
  });
}

export function resetChatRoom(roomId: string): Promise<ChatRoomDetail> {
  return fetchJsonWithTimeout<ChatRoomDetail>(`/api/chat-rooms/${encodeURIComponent(roomId)}/reset`, {
    method: "POST",
    timeoutMs: 30_000,
  });
}

export function stopChatRoomRound(roomId: string): Promise<ChatRoomDetail> {
  return fetchJsonWithTimeout<ChatRoomDetail>(`/api/chat-rooms/${encodeURIComponent(roomId)}/stop`, {
    method: "POST",
    timeoutMs: 30_000,
  });
}

export function startChatRoomRound(
  roomId: string,
  payload: {
    topic: string;
    mode: string;
    purpose: string;
    config?: Record<string, unknown>;
  },
  options: { preferAsync: true },
): Promise<ChatRoomRoundAcceptedResponse>;
export function startChatRoomRound(
  roomId: string,
  payload: {
    topic: string;
    mode: string;
    purpose: string;
    config?: Record<string, unknown>;
  },
  options?: { preferAsync?: false },
): Promise<ChatRoomDetail>;
export function startChatRoomRound(
  roomId: string,
  payload: {
    topic: string;
    mode: string;
    purpose: string;
    config?: Record<string, unknown>;
  },
  options?: { preferAsync?: boolean },
): Promise<ChatRoomDetail | ChatRoomRoundAcceptedResponse> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
  };
  if (options?.preferAsync) {
    headers.Prefer = "respond-async";
  }
  return fetchJsonWithTimeout<ChatRoomDetail | ChatRoomRoundAcceptedResponse>(
    `/api/chat-rooms/${encodeURIComponent(roomId)}/rounds`,
    {
      method: "POST",
      timeoutMs: 30_000,
      headers,
      body: JSON.stringify({
        topic: payload.topic,
        mode: payload.mode,
        purpose: payload.purpose,
        ...(payload.config == null ? {} : { config: payload.config }),
      }),
    },
  );
}
