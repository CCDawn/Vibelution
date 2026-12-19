import { useCallback, useRef, type Dispatch, type SetStateAction } from "react";

import { uploadSessionSecretAttachment } from "../../api/chat";
import type { AgentInstance, SessionDetail } from "../../api/types";
import type { ChatComposerSecretAttachmentInput } from "./ChatComposerPlusMenu";
import {
  createSecretAttachmentChip,
  isPersonalAssistantSession,
  MAX_SECRET_ATTACHMENTS,
} from "./assistantSecretRequest";
import type { ComposerImageAttachment } from "./chatComposerSubmitModel";

export type UseWorkspaceSecretAttachmentInput = {
  activeSessionId: string | null;
  detail: SessionDetail | null | undefined;
  activeSessionAgent: AgentInstance | null | undefined;
  activeImageAttachments: ComposerImageAttachment[];
  setSessionImageAttachments: Dispatch<SetStateAction<Record<string, ComposerImageAttachment[]>>>;
  lang: "zh" | "en";
};

/**
 * Stages one personal-assistant privacy attachment for the active workbench
 * session: uploads the plaintext over the session-bound secret endpoint, then
 * appends a masked `sec_` chip to that session's composer tray. Non-PA
 * sessions, over-limit trays and mid-flight session switches fail loudly; the
 * plaintext never enters drafts, caches, storage or the chip.
 */
export function useWorkspaceSecretAttachmentAdd({
  activeSessionId,
  detail,
  activeSessionAgent,
  activeImageAttachments,
  setSessionImageAttachments,
  lang,
}: UseWorkspaceSecretAttachmentInput): (input: ChatComposerSecretAttachmentInput) => Promise<void> {
  const activeSessionIdRef = useRef(activeSessionId);
  activeSessionIdRef.current = activeSessionId;
  const attachmentsRef = useRef(activeImageAttachments);
  attachmentsRef.current = activeImageAttachments;
  const personalAssistantRef = useRef(false);
  personalAssistantRef.current = isPersonalAssistantSession(detail, activeSessionAgent);
  const langRef = useRef(lang);
  langRef.current = lang;

  return useCallback(async (input: ChatComposerSecretAttachmentInput) => {
    const currentLang = langRef.current;
    if (!personalAssistantRef.current) {
      throw new Error(currentLang === "zh"
        ? "只有个人助理会话可以添加隐私附件。"
        : "Private attachments are only available in personal assistant sessions.");
    }
    const sessionId = activeSessionIdRef.current;
    if (!sessionId) {
      throw new Error(currentLang === "zh" ? "当前没有打开的会话。" : "No session is open.");
    }
    const limitMessage = currentLang === "zh"
      ? `隐私附件最多 ${MAX_SECRET_ATTACHMENTS} 个，请先移除一个再添加。`
      : `Up to ${MAX_SECRET_ATTACHMENTS} private attachments; remove one first.`;
    if (attachmentsRef.current.filter((item) => item.kind === "secret").length >= MAX_SECRET_ATTACHMENTS) {
      throw new Error(limitMessage);
    }
    const { attachmentId } = await uploadSessionSecretAttachment(sessionId, input.value, input.label);
    if (activeSessionIdRef.current !== sessionId) {
      throw new Error(currentLang === "zh"
        ? "会话已切换，请重新添加隐私附件。"
        : "The session changed; add the private attachment again.");
    }
    if (attachmentsRef.current.filter((item) => item.kind === "secret").length >= MAX_SECRET_ATTACHMENTS) {
      throw new Error(limitMessage);
    }
    const chip = createSecretAttachmentChip({ attachmentId, label: input.label, lang: currentLang });
    const next = [...attachmentsRef.current, chip];
    attachmentsRef.current = next;
    setSessionImageAttachments((current) => ({
      ...current,
      [sessionId]: next,
    }));
  }, [setSessionImageAttachments]);
}
