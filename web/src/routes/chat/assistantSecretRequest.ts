import type { AgentInstance, SessionDetail } from "../../api/types";
import {
  MAX_COMPOSER_SECRET_ATTACHMENTS,
  type ComposerImageAttachment,
} from "./chatComposerSubmitModel";

/** One assistant tool receipt asking the operator to attach a private
 * credential (a `secret_request` action result). */
export type AssistantSecretRequest = { purpose: string; label?: string; key: string };

export { MAX_COMPOSER_SECRET_ATTACHMENTS as MAX_SECRET_ATTACHMENTS };

/**
 * Only personal-assistant sessions may stage privacy attachments. Mirrors the
 * backend gate: either the session's projected Agent role is
 * `personal_assistant` or the loaded Agent metadata carries a truthy
 * `personalAssistantProfile`. Ordinary sessions and missing details stay
 * closed.
 */
export function isPersonalAssistantSession(
  detail: SessionDetail | null | undefined,
  agent?: Pick<AgentInstance, "metadata"> | null,
): boolean {
  if (!detail) return false;
  if (String(detail.agentRoleKey ?? "").trim() === "personal_assistant") return true;
  return Boolean(agent?.metadata?.personalAssistantProfile);
}

/** The latest assistant turn's newest tool receipt decides whether the composer
 * should surface a private-attachment request. Receipt JSON rides the canonical
 * `tool_call` item's `output` string; anything else — no assistant turn yet, a
 * newer user reply, a different action, or an unparseable/truncated output —
 * means no request, never a partial banner. `key` is the turn+item identity, so
 * ignoring one exact receipt stays quiet while a newer request re-arms. */
export function resolveAssistantSecretRequest(
  detail: SessionDetail | null | undefined,
): AssistantSecretRequest | null {
  const messages = detail?.messages || [];
  let latestAssistantIndex = -1;
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    if (messages[index]?.role === "assistant") { latestAssistantIndex = index; break; }
  }
  if (latestAssistantIndex < 0) return null;
  const latestAssistant = messages[latestAssistantIndex]!;
  if (latestAssistant.role !== "assistant") return null;
  // A user message after the request means the conversation moved on: the
  // composer tray (or a plain reply) already answered it, so never resurrect.
  if (messages.slice(latestAssistantIndex + 1).some(message => message.role === "user")) return null;
  const items = latestAssistant.turnItems || [];
  for (let index = items.length - 1; index >= 0; index -= 1) {
    const item = items[index]!;
    if (item.type !== "tool_call") continue;
    let receipt: unknown;
    try { receipt = JSON.parse(String(item.output ?? "")); } catch { return null; }
    if (!receipt || typeof receipt !== "object") return null;
    const record = receipt as Record<string, unknown>;
    if (record.action !== "secret_request" || record.status !== "awaiting_user_attachment") return null;
    const purpose = typeof record.purpose === "string" ? record.purpose.trim() : "";
    if (!purpose) return null;
    const label = typeof record.label === "string" && record.label.trim() ? record.label.trim() : undefined;
    return { purpose, label, key: `${latestAssistant.turnId}:${item.itemId || item.id}` };
  }
  return null;
}

/** Banner visibility: an ignored exact receipt stays quiet for this session,
 * and an already-staged secret chip suppresses the request. */
export function resolveVisibleSecretRequest(
  request: AssistantSecretRequest | null,
  dismissedKeys: readonly string[],
  attachments: readonly Pick<ComposerImageAttachment, "kind">[],
): AssistantSecretRequest | null {
  if (!request) return null;
  if (dismissedKeys.includes(request.key)) return null;
  if (attachments.some(item => item.kind === "secret")) return null;
  return request;
}

export function secretAttachmentDisplayName(label: string | undefined, lang: "zh" | "en"): string {
  return String(label ?? "").trim() || (lang === "zh" ? "隐私附件" : "Private attachment");
}

export type SecretAttachmentChipInput = {
  attachmentId: string;
  label?: string;
  lang: "zh" | "en";
  id?: string;
};

/** Privacy chip shape: already "uploaded" with the one-shot `sec_` reference,
 * an empty File and no preview URL. The label is a masked display name only —
 * plaintext never enters the chip. */
export function createSecretAttachmentChip(input: SecretAttachmentChipInput): ComposerImageAttachment {
  const displayName = secretAttachmentDisplayName(input.label, input.lang);
  const chipLabel = input.lang === "zh" ? `隐私 · ${displayName}` : `Private · ${displayName}`;
  const id = input.id || (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
    ? crypto.randomUUID()
    : `secret-${Date.now()}-${Math.random().toString(16).slice(2)}`);
  return {
    id,
    file: new File([], chipLabel, { type: "application/octet-stream" }),
    filename: chipLabel,
    previewUrl: "",
    sizeBytes: 0,
    contentType: "application/octet-stream",
    kind: "secret",
    uploadStatus: "uploaded",
    artifactId: input.attachmentId,
  };
}
