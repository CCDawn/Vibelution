import type { DragEvent } from "react";

import {
  registerSessionImageAttachmentFromPath,
  uploadSessionImageAttachment as postSessionImageAttachment,
} from "../../api/chat";
import type {
  SessionReferenceAttachment,
  SessionSummary,
} from "../../api/types";
import {
  COMPOSER_DOCUMENT_ACCEPT_EXTENSIONS,
  COMPOSER_IMAGE_ACCEPT_TYPES,
  COMPOSER_SESSION_REFERENCE_MIME,
  composerAttachmentAcceptAttribute,
  composerFileExtension,
  isComposerAttachableFile,
  isComposerDocumentFile,
} from "../../components/conversation/conversationConstants";

export {
  composerAttachmentAcceptAttribute,
  composerFileExtension,
  isComposerAttachableFile,
  isComposerDocumentFile,
};
import { stableCliHash } from "./cliAgentRunModel";

export const MENTAL_MODEL_TOGGLE_STORAGE_KEY = "vibelution.chat.mentalModelEnabled";
export const RUNTIME_STATUS_TOGGLE_STORAGE_KEY = "vibelution.chat.runtimeStatusEnabled";
export const MAX_COMPOSER_IMAGE_ATTACHMENTS = 4;
export const MAX_COMPOSER_DOCUMENT_ATTACHMENTS = 4;
export const MAX_COMPOSER_SECRET_ATTACHMENTS = 4;
export const MAX_COMPOSER_IMAGE_BYTES = 8 * 1024 * 1024;
export const MAX_COMPOSER_DOCUMENT_BYTES = 2 * 1024 * 1024;
export { COMPOSER_IMAGE_ACCEPT_TYPES, COMPOSER_DOCUMENT_ACCEPT_EXTENSIONS };

/**
 * "secret" chips are personal-assistant-only privacy attachments: they hold a
 * backend `sec_` reference (never the plaintext) and skip file upload/retry.
 */
export type ComposerAttachmentKind = "image" | "document" | "secret";

/**
 * Per-attachment upload lifecycle. Undefined stays the "not attempted yet"
 * pending state so older persisted trays and every existing call site remain
 * compatible; "uploaded" chips hold their backend artifactId for reuse.
 */
export type ComposerAttachmentUploadStatus = "pending" | "uploading" | "uploaded" | "failed";

export type ComposerImageAttachment = {
  id: string;
  file: File;
  filename: string;
  previewUrl: string;
  sizeBytes: number;
  contentType: string;
  kind: ComposerAttachmentKind;
  /**
   * Resolved local absolute path (desktop shell only). When present, the
   * submit upload registers the path for zero-copy backend read instead of
   * POSTing the file bytes; clipboard screenshots never carry one.
   */
  localPath?: string;
  uploadStatus?: ComposerAttachmentUploadStatus;
  /** Backend artifact id from a successful upload; reused on resubmit. */
  artifactId?: string;
};

/** One settled upload attempt from {@link uploadComposerAttachmentsSettled}. */
export type ComposerAttachmentUploadOutcome =
  | { id: string; status: "uploaded"; artifactId: string }
  | { id: string; status: "failed"; error: unknown };

/** An attachment still needs an upload unless a previous attempt produced its artifact. */
export function needsComposerAttachmentUpload(attachment: ComposerImageAttachment): boolean {
  if (attachment.kind === "secret") {
    // Privacy chips always travel as their already-staged `sec_` reference.
    return false;
  }
  return !(attachment.uploadStatus === "uploaded" && Boolean(attachment.artifactId));
}

/** Failed chips are the retry surface: the tray keeps them until a retry lands. */
export function failedComposerAttachmentUploads(
  attachments: readonly ComposerImageAttachment[],
): ComposerImageAttachment[] {
  return attachments.filter((attachment) => attachment.uploadStatus === "failed");
}

/**
 * Flip not-yet-uploaded chips to "uploading"; uploaded ones stay reusable.
 * `onlyAttachmentIds` restricts the flip to a retry's target subset so chips
 * outside the attempt keep their state.
 */
export function markComposerAttachmentsUploading(
  attachments: readonly ComposerImageAttachment[],
  onlyAttachmentIds?: ReadonlySet<string>,
): ComposerImageAttachment[] {
  let changed = false;
  const next = attachments.map((attachment) => {
    if (!needsComposerAttachmentUpload(attachment) || attachment.uploadStatus === "uploading") {
      return attachment;
    }
    if (onlyAttachmentIds && !onlyAttachmentIds.has(attachment.id)) {
      return attachment;
    }
    changed = true;
    return { ...attachment, uploadStatus: "uploading" as const };
  });
  return changed ? next : [...attachments];
}

/**
 * Upload every attachment that still needs it and settle per attachment
 * (Promise.allSettled semantics): one rejection no longer discards the
 * successes, which keep their artifactId for the retry/resubmit path.
 */
export async function uploadComposerAttachmentsSettled(
  sessionId: string,
  attachments: readonly ComposerImageAttachment[],
): Promise<ComposerAttachmentUploadOutcome[]> {
  const uploads: Array<Promise<{ artifactId: string }>> = attachments.map((attachment) =>
    attachment.kind === "secret"
      ? Promise.resolve({ artifactId: attachment.artifactId ?? "" })
      : uploadSessionImageAttachment(sessionId, attachment));
  const settled = await Promise.allSettled(uploads);
  return settled.map((result, index) => {
    const attachment = attachments[index];
    if (!attachment) {
      return { id: "", status: "failed" as const, error: new Error("attachment missing for upload outcome") };
    }
    if (result.status === "fulfilled" && result.value.artifactId) {
      return { id: attachment.id, status: "uploaded" as const, artifactId: result.value.artifactId };
    }
    return {
      id: attachment.id,
      status: "failed" as const,
      error: result.status === "rejected" ? result.reason : new Error("attachment upload returned no artifactId"),
    };
  });
}

/** Write per-attachment outcomes back onto a tray array (pure; also used for local math). */
export function applyComposerAttachmentUploadOutcomes(
  attachments: readonly ComposerImageAttachment[],
  outcomes: readonly ComposerAttachmentUploadOutcome[],
): ComposerImageAttachment[] {
  if (!outcomes.length) {
    return [...attachments];
  }
  const outcomeById = new Map(outcomes.map((outcome) => [outcome.id, outcome]));
  let changed = false;
  const next = attachments.map((attachment) => {
    const outcome = outcomeById.get(attachment.id);
    if (!outcome) {
      return attachment;
    }
    changed = true;
    return outcome.status === "uploaded"
      ? { ...attachment, uploadStatus: "uploaded" as const, artifactId: outcome.artifactId }
      : { ...attachment, uploadStatus: "failed" as const };
  });
  return changed ? next : [...attachments];
}

/** Uploaded artifact ids in tray order — the mutation's attachmentIds payload. */
export function composerUploadedArtifactIds(
  attachments: readonly ComposerImageAttachment[],
): string[] {
  return attachments
    .filter((attachment) => attachment.uploadStatus === "uploaded" && attachment.artifactId)
    .map((attachment) => attachment.artifactId as string);
}

export type ComposerSubmitGuardReason = "composer_disabled" | "empty_content" | "";

export function encodeUtf8Base64(value: string): string {
  const bytes = new TextEncoder().encode(value);
  let binary = "";
  bytes.forEach((byte) => {
    binary += String.fromCharCode(byte);
  });
  return btoa(binary);
}

export function clearSessionImageAttachments(
  current: Record<string, ComposerImageAttachment[]>,
  sessionId: string,
) {
  const attachments = current[sessionId] ?? [];
  attachments.forEach((attachment) => {
    if (attachment.previewUrl) URL.revokeObjectURL(attachment.previewUrl);
  });
  const { [sessionId]: _removed, ...remaining } = current;
  return remaining;
}

/** Remove only image files when the active dialogue model cannot read images. */
export function clearUnsupportedSessionImageAttachments(
  current: Record<string, ComposerImageAttachment[]>,
  sessionId: string,
) {
  const attachments = current[sessionId] ?? [];
  const images = attachments.filter((attachment) => attachment.kind === "image");
  if (!images.length) return current;
  images.forEach((attachment) => {
    if (attachment.previewUrl) URL.revokeObjectURL(attachment.previewUrl);
  });
  const documents = attachments.filter((attachment) => attachment.kind !== "image");
  if (documents.length) {
    return { ...current, [sessionId]: documents };
  }
  const { [sessionId]: _removed, ...remaining } = current;
  return remaining;
}

export function clearSessionReferenceAttachments(
  current: Record<string, SessionReferenceAttachment[]>,
  sessionId: string,
) {
  const { [sessionId]: _removed, ...remaining } = current;
  return remaining;
}

export function sessionReferenceId(reference: SessionReferenceAttachment) {
  return String(reference.referenceId || reference.sessionId || "").trim();
}

export function buildSessionReferencePayload(
  session: SessionSummary,
  displayName: string,
  summary: string,
): SessionReferenceAttachment {
  const sessionId = String(session.id || "").trim();
  return {
    referenceId: `session:${sessionId}`,
    kind: "session",
    sessionId,
    title: String(session.taskTitle || session.resultCard?.title || session.title || sessionId).trim(),
    agentId: String(session.agentId || "").trim(),
    agentCode: String(session.agentCode || "").trim(),
    agentDisplayName: String(displayName || session.agentDisplayName || "").trim(),
    summary: String(summary || session.taskSummary || "").trim(),
    createdAt: new Date().toISOString(),
  };
}

export function buildFileReferencePayload(artifactId: string, filename: string): SessionReferenceAttachment {
  const normalizedArtifactId = String(artifactId || "").trim();
  return {
    referenceId: `file:${normalizedArtifactId}`,
    kind: "file",
    artifactId: normalizedArtifactId,
    title: String(filename || normalizedArtifactId).trim(),
    createdAt: new Date().toISOString(),
  };
}

export function buildKnowledgeBaseReferencePayload(knowledgeBaseId: string, title: string): SessionReferenceAttachment {
  const normalizedBaseId = String(knowledgeBaseId || "").trim();
  return {
    referenceId: `knowledge-base:${normalizedBaseId}`,
    kind: "knowledge_base",
    knowledgeBaseId: normalizedBaseId,
    title: String(title || normalizedBaseId).trim(),
    createdAt: new Date().toISOString(),
  };
}

export function buildKnowledgeItemReferencePayload(
  knowledgeBaseId: string,
  knowledgeItemId: string,
  title: string,
): SessionReferenceAttachment {
  const normalizedBaseId = String(knowledgeBaseId || "").trim();
  const normalizedItemId = String(knowledgeItemId || "").trim();
  return {
    referenceId: `knowledge-item:${normalizedItemId}`,
    kind: "knowledge_item",
    knowledgeBaseId: normalizedBaseId,
    knowledgeItemId: normalizedItemId,
    title: String(title || normalizedItemId).trim(),
    createdAt: new Date().toISOString(),
  };
}

/** Chip title default: the quote's first 60 characters on a single line. */
export const MESSAGE_REFERENCE_TITLE_MAX_CHARS = 60;

export function messageReferenceTitle(quote: string): string {
  const singleLine = String(quote ?? "").replace(/\s+/g, " ").trim();
  return singleLine.slice(0, MESSAGE_REFERENCE_TITLE_MAX_CHARS);
}

/**
 * Structured quote of one timeline message (kind "message"). The backend
 * validates message existence, sanitizes fences, and caps the quote at 12000
 * characters; the frontend only guarantees identity and a single-line title.
 */
export function buildMessageReferencePayload(input: {
  sourceSessionId: string;
  sourceMessageId: string;
  quote: string;
  title?: string;
}): SessionReferenceAttachment {
  const sourceSessionId = String(input.sourceSessionId || "").trim();
  const sourceMessageId = String(input.sourceMessageId || "").trim();
  const quote = String(input.quote || "").replace(/\r\n/g, "\n").trim();
  const title = String(input.title || "").trim() || messageReferenceTitle(quote);
  return {
    referenceId: `message:${sourceMessageId}`,
    kind: "message",
    sourceSessionId,
    sourceMessageId,
    quote,
    title,
    createdAt: new Date().toISOString(),
  };
}

export function startSessionReferenceDrag(
  event: DragEvent<HTMLElement>,
  reference: SessionReferenceAttachment,
) {
  const payload = JSON.stringify(reference);
  event.dataTransfer.setData(COMPOSER_SESSION_REFERENCE_MIME, payload);
  event.dataTransfer.setData("text/plain", `[Session Reference] ${reference.title || reference.sessionId}`);
  event.dataTransfer.effectAllowed = "copy";
}

export function clearSessionDraftForSubmittedTurn(
  current: Record<string, string>,
  sessionId: string,
) {
  if ((current[sessionId] ?? "") === "") {
    return current;
  }
  return {
    ...current,
    [sessionId]: "",
  };
}

export function restoreSubmittedDraftIfComposerStillEmpty(
  current: Record<string, string>,
  sessionId: string,
  content: string,
) {
  if (!content || (current[sessionId] ?? "") !== "") {
    return current;
  }
  return {
    ...current,
    [sessionId]: content,
  };
}

export function removeSessionImageAttachment(
  current: Record<string, ComposerImageAttachment[]>,
  sessionId: string,
  attachmentId: string,
) {
  const attachments = current[sessionId] ?? [];
  const removed = attachments.find((attachment) => attachment.id === attachmentId);
  if (removed?.previewUrl) {
    URL.revokeObjectURL(removed.previewUrl);
  }
  return {
    ...current,
    [sessionId]: attachments.filter((attachment) => attachment.id !== attachmentId),
  };
}

export async function uploadSessionImageAttachment(sessionId: string, attachment: ComposerImageAttachment) {
  if (attachment.localPath) {
    try {
      return await registerSessionImageAttachmentFromPath(sessionId, {
        localPath: attachment.localPath,
        contentType: attachment.contentType,
        filename: attachment.filename,
      });
    } catch {
      // Zero-copy registration failed (missing path, non-file, oversize or
      // unsupported content): fall back to the binary upload transparently.
    }
  }
  return postSessionImageAttachment(sessionId, {
    contentType: attachment.contentType,
    filename: attachment.filename,
    body: attachment.file,
  });
}

/** Optional desktop hook that maps a File to its local absolute path (null when unavailable). */
export type ComposerLocalPathResolver = (file: File) => string | null;

function composerLocalPathFields(
  file: File,
  resolveLocalPath?: ComposerLocalPathResolver,
): { localPath?: string } {
  if (!resolveLocalPath) {
    return {};
  }
  try {
    const resolved = resolveLocalPath(file);
    const normalized = typeof resolved === "string" ? resolved.trim() : "";
    return normalized.length > 0 ? { localPath: normalized } : {};
  } catch {
    return {};
  }
}

export function classifyComposerImageFiles(
  files: FileList | File[],
  options: {
    createObjectUrl?: (file: File) => string;
    nowMs?: number;
    randomId?: () => string;
    resolveLocalPath?: ComposerLocalPathResolver;
  } = {},
) {
  const createObjectUrl = options.createObjectUrl ?? ((file: File) => URL.createObjectURL(file));
  const nowMs = options.nowMs ?? Date.now();
  const randomId = options.randomId ?? (() => Math.random().toString(16).slice(2));
  const incoming = Array.from(files || []).filter((file) => file.type.startsWith("image/"));
  const accepted: ComposerImageAttachment[] = [];
  const rejected: string[] = [];
  for (const file of incoming) {
    if (!(COMPOSER_IMAGE_ACCEPT_TYPES as readonly string[]).includes(file.type)) {
      rejected.push(file.name);
      continue;
    }
    if (file.size > MAX_COMPOSER_IMAGE_BYTES) {
      rejected.push(file.name);
      continue;
    }
    accepted.push({
      id: `${nowMs}-${randomId()}`,
      file,
      filename: file.name || "image",
      previewUrl: createObjectUrl(file),
      sizeBytes: file.size,
      contentType: file.type,
      kind: "image",
      ...composerLocalPathFields(file, options.resolveLocalPath),
    });
  }
  return { accepted, rejected };
}

export function classifyComposerFiles(
  files: FileList | File[],
  options: {
    createObjectUrl?: (file: File) => string;
    nowMs?: number;
    randomId?: () => string;
    resolveLocalPath?: ComposerLocalPathResolver;
  } = {},
) {
  const createObjectUrl = options.createObjectUrl ?? ((file: File) => URL.createObjectURL(file));
  const nowMs = options.nowMs ?? Date.now();
  const randomId = options.randomId ?? (() => Math.random().toString(16).slice(2));
  const accepted: ComposerImageAttachment[] = [];
  const rejected: string[] = [];
  for (const file of Array.from(files || [])) {
    if (file.type.startsWith("image/")) {
      if (!(COMPOSER_IMAGE_ACCEPT_TYPES as readonly string[]).includes(file.type) || file.size > MAX_COMPOSER_IMAGE_BYTES) {
        rejected.push(file.name);
        continue;
      }
      accepted.push({
        id: `${nowMs}-${randomId()}`,
        file,
        filename: file.name || "image",
        previewUrl: createObjectUrl(file),
        sizeBytes: file.size,
        contentType: file.type,
        kind: "image",
        ...composerLocalPathFields(file, options.resolveLocalPath),
      });
      continue;
    }
    if (isComposerDocumentFile(file)) {
      if (file.size > MAX_COMPOSER_DOCUMENT_BYTES) {
        rejected.push(file.name);
        continue;
      }
      accepted.push({
        id: `${nowMs}-${randomId()}`,
        file,
        filename: file.name || "document",
        previewUrl: createObjectUrl(file),
        sizeBytes: file.size,
        contentType: file.type || "application/octet-stream",
        kind: "document",
        ...composerLocalPathFields(file, options.resolveLocalPath),
      });
      continue;
    }
    rejected.push(file.name);
  }
  return { accepted, rejected };
}

export function mergeComposerImageAttachments(
  existing: ComposerImageAttachment[],
  incoming: ComposerImageAttachment[],
  maxAttachments = MAX_COMPOSER_IMAGE_ATTACHMENTS,
) {
  return [...existing, ...incoming].slice(0, maxAttachments);
}

export function mergeComposerAttachments(
  existing: ComposerImageAttachment[],
  incoming: ComposerImageAttachment[],
  options: {
    maxTotal?: number;
    maxImages?: number;
    maxDocuments?: number;
  } = {},
) {
  return mergeComposerAttachmentsWithRejections(existing, incoming, options).attachments;
}

export function mergeComposerAttachmentsWithRejections(
  existing: ComposerImageAttachment[],
  incoming: ComposerImageAttachment[],
  options: {
    maxTotal?: number;
    maxImages?: number;
    maxDocuments?: number;
    maxSecrets?: number;
  } = {},
) {
  const maxTotal = options.maxTotal ?? MAX_COMPOSER_IMAGE_ATTACHMENTS + MAX_COMPOSER_DOCUMENT_ATTACHMENTS;
  const maxImages = options.maxImages ?? MAX_COMPOSER_IMAGE_ATTACHMENTS;
  const maxDocuments = options.maxDocuments ?? MAX_COMPOSER_DOCUMENT_ATTACHMENTS;
  const maxSecrets = options.maxSecrets ?? MAX_COMPOSER_SECRET_ATTACHMENTS;
  let imageCount = 0;
  let documentCount = 0;
  let secretCount = 0;
  const rejected: ComposerImageAttachment[] = [];
  const kept: ComposerImageAttachment[] = [];
  for (const item of [...existing, ...incoming]) {
    if (item.kind === "secret") {
      if (secretCount >= maxSecrets) {
        rejected.push(item);
        continue;
      }
      kept.push(item);
      secretCount += 1;
      continue;
    }
    const atTotalLimit = imageCount + documentCount >= maxTotal;
    const atKindLimit = item.kind === "document" ? documentCount >= maxDocuments : imageCount >= maxImages;
    if (atTotalLimit || atKindLimit) {
      rejected.push(item);
      continue;
    }
    kept.push(item);
    if (item.kind === "document") {
      documentCount += 1;
    } else {
      imageCount += 1;
    }
  }
  return { attachments: kept, rejected };
}

export function resolveComposerSubmitGuard(options: {
  composerDisabled: boolean;
  content: string;
  imageAttachmentCount: number;
  referenceAttachmentCount: number;
}): ComposerSubmitGuardReason {
  if (options.composerDisabled) {
    return "composer_disabled";
  }
  if (!options.content && !options.imageAttachmentCount && !options.referenceAttachmentCount) {
    return "empty_content";
  }
  return "";
}

export function readStoredMentalModelToggle(): boolean | null {
  if (typeof window === "undefined") {
    return null;
  }
  const raw = window.localStorage.getItem(MENTAL_MODEL_TOGGLE_STORAGE_KEY);
  if (raw === "true") {
    return true;
  }
  if (raw === "false") {
    return false;
  }
  return null;
}

export function writeStoredMentalModelToggle(enabled: boolean) {
  if (typeof window === "undefined") {
    return;
  }
  window.localStorage.setItem(MENTAL_MODEL_TOGGLE_STORAGE_KEY, enabled ? "true" : "false");
}

export const PROMPT_SUGGESTION_TOGGLE_STORAGE_PREFIX = "vibelution.chat.promptSuggestionEnabled:";

export function promptSuggestionToggleStorageKey(sessionId: string): string {
  return `${PROMPT_SUGGESTION_TOGGLE_STORAGE_PREFIX}${String(sessionId || "").trim()}`;
}

export function readStoredPromptSuggestionToggle(sessionId: string): boolean {
  if (!String(sessionId || "").trim()) {
    return false;
  }
  if (typeof window === "undefined") {
    return true;
  }
  return window.localStorage.getItem(promptSuggestionToggleStorageKey(sessionId)) !== "false";
}

export function writeStoredPromptSuggestionToggle(sessionId: string, enabled: boolean) {
  if (typeof window === "undefined" || !String(sessionId || "").trim()) {
    return;
  }
  window.localStorage.setItem(
    promptSuggestionToggleStorageKey(sessionId),
    enabled ? "true" : "false",
  );
}

export function readStoredRuntimeStatusToggle(): boolean | null {
  if (typeof window === "undefined") {
    return null;
  }
  const raw = window.localStorage.getItem(RUNTIME_STATUS_TOGGLE_STORAGE_KEY);
  if (raw === "true") {
    return true;
  }
  if (raw === "false") {
    return false;
  }
  return null;
}

export function writeStoredRuntimeStatusToggle(enabled: boolean) {
  if (typeof window === "undefined") {
    return;
  }
  window.localStorage.setItem(RUNTIME_STATUS_TOGGLE_STORAGE_KEY, enabled ? "true" : "false");
}

export function optimisticTurnIdForSubmission(kind: "submit" | "edit", sessionId: string, createdAt: string) {
  return `optimistic-${kind}-${stableCliHash([kind, sessionId, createdAt].join("\n"))}`;
}
