import { useEffect, useMemo, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";

import { fetchSessionMessageCuration, isFetchJsonHttpError, setSessionMessageCuration } from "../../api/chat";
import { queryKeys } from "../../api/queryKeys";
import type { SessionMessageCurationAction } from "../../api/types";
import type { TranslationKey } from "../../i18n/dictionaryTypes";
import {
  applyOptimisticCuration,
  buildMessageCurationMap,
  resolveMessageCurationState,
  type MessageCurationDecision,
} from "./conversationMessageCuration";

import type { ConversationViewProps } from "./conversationViewTypes";

export type ConversationMessageCurationFeedback = {
  messageId: string;
  action: SessionMessageCurationAction;
  message: string;
};

export type UseConversationMessageCurationInput = {
  sessionId: string;
  companionMode: boolean;
  /** While the transcript is still loading, skip the curation scan. */
  transcriptPending?: boolean;
  lang?: string;
  runtimeApi?: ConversationViewProps["runtimeApi"];
  hasCuratableAnswer?: boolean;
  t: (key: TranslationKey) => string;
};

export type UseConversationMessageCurationResult = {
  messageCurationMap: Map<string, MessageCurationDecision>;
  curationFeedback: ConversationMessageCurationFeedback | null;
  dismissCurationFeedback: (messageId: string) => void;
  handleCurateMessage: (messageId: string, action: SessionMessageCurationAction) => void;
};

/** Scope both the query and transient feedback to the originating chat. */
export function useConversationMessageCuration({
  sessionId, companionMode, transcriptPending = false, hasCuratableAnswer = true,
  runtimeApi, lang = "zh", t,
}: UseConversationMessageCurationInput): UseConversationMessageCurationResult {
  const client = useQueryClient();
  const queryKey = runtimeApi ? [runtimeApi.cacheKey, "curation", sessionId] : queryKeys.sessionMessageCuration(sessionId);
  const enabled = Boolean(sessionId) && !companionMode && !transcriptPending && hasCuratableAnswer;
  const { data } = useQuery({
    queryKey,
    queryFn: () => (runtimeApi?.fetchMessageCuration ?? fetchSessionMessageCuration)(sessionId),
    enabled,
  });
  const [overrides, setOverrides] = useState<Map<string, MessageCurationDecision>>(new Map());
  const [curationFeedback, setFeedback] = useState<ConversationMessageCurationFeedback | null>(null);
  const pending = useRef(new Map<string, symbol>());
  useEffect(() => {
    const requests = pending.current;
    setOverrides(new Map());
    setFeedback(null);
    return () => requests.clear();
  }, [sessionId, runtimeApi?.cacheKey, companionMode]);

  const messageCurationMap = useMemo(() => {
    const server = buildMessageCurationMap(data?.items ?? []);
    return overrides.size ? new Map([...server, ...overrides]) : server;
  }, [data, overrides]);

  function dismissCurationFeedback(messageId: string) {
    setFeedback((current) => current?.messageId === messageId ? null : current);
  }

  function handleCurateMessage(messageId: string, action: SessionMessageCurationAction) {
    if (!enabled || resolveMessageCurationState(messageCurationMap, messageId) === action) return;
    const token = Symbol();
    pending.current.set(messageId, token);
    setOverrides((current) => applyOptimisticCuration(current, messageId, action));
    function finish(message: string) {
      if (pending.current.get(messageId) !== token) return;
      pending.current.delete(messageId);
      setOverrides((current) => {
        const next = new Map(current);
        next.delete(messageId);
        return next;
      });
      setFeedback({ messageId, action, message });
    }
    void (runtimeApi?.setMessageCuration ?? setSessionMessageCuration)(sessionId, messageId, action)
      .then((result) => {
        void client.invalidateQueries({ queryKey });
        finish(result.summary || (lang === "zh"
          ? "已更新这条消息所在片段的数据集状态。"
          : "Updated the dataset status for this excerpt."));
      }, (error: unknown) => {
        const base = isFetchJsonHttpError(error) && error.message ? error.message : t("curationActionFailed");
        const hint = isFetchJsonHttpError(error) && error.status === 409
          ? (lang === "zh"
            ? "请在 review 工作区处理这条片段后再换边。"
            : "Handle this excerpt in the review workspace before switching sides.")
          : "";
        finish(hint ? `${base} ${hint}` : base);
      });
  }

  return { messageCurationMap, curationFeedback, handleCurateMessage, dismissCurationFeedback };
}
