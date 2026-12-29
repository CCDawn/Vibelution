import { useCallback, useEffect, useRef, useState } from "react";

/** Visible check-icon dwell after a successful answer copy. */
const COPY_ANSWER_FEEDBACK_MS = 1600;

export type UseConversationCopyAnswerFeedbackInput = {
  copyText: (text: string) => Promise<void | boolean>;
  onFailure?: () => void;
  sessionId?: string;
};

export type UseConversationCopyAnswerFeedbackResult = {
  copiedAnswerMessageId: string;
  handleCopyAnswer: (messageId: string, text: string) => void;
};

export function useConversationCopyAnswerFeedback({
  copyText, onFailure, sessionId,
}: UseConversationCopyAnswerFeedbackInput): UseConversationCopyAnswerFeedbackResult {
  const [copiedAnswerMessageId, setCopiedAnswerMessageId] = useState("");
  const copyAnswerFeedbackTimerRef = useRef<number | null>(null);

  const request = useRef(0);
  useEffect(() => {
    setCopiedAnswerMessageId("");
    return () => {
      request.current += 1;
      if (copyAnswerFeedbackTimerRef.current !== null) {
        window.clearTimeout(copyAnswerFeedbackTimerRef.current);
        copyAnswerFeedbackTimerRef.current = null;
      }
    };
  }, [sessionId]);

  const handleCopyAnswer = useCallback((messageId: string, text: string) => {
    const trimmed = text.trim();
    if (!trimmed) {
      return;
    }
    const id = ++request.current;
    void copyText(trimmed).then((copied) => {
      if (id !== request.current) return;
      if (copied === false) {
        onFailure?.();
        return;
      }
      setCopiedAnswerMessageId(messageId);
      if (copyAnswerFeedbackTimerRef.current !== null) {
        window.clearTimeout(copyAnswerFeedbackTimerRef.current);
      }
      copyAnswerFeedbackTimerRef.current = window.setTimeout(() => {
        copyAnswerFeedbackTimerRef.current = null;
        setCopiedAnswerMessageId((current) => (current === messageId ? "" : current));
      }, COPY_ANSWER_FEEDBACK_MS);
    }, () => {
      if (id === request.current) onFailure?.();
    });
  }, [copyText, onFailure]);

  return {
    copiedAnswerMessageId,
    handleCopyAnswer,
  };
}
