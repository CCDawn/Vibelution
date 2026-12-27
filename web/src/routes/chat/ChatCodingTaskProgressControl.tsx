import { useMemo } from "react";

import type { ConversationMessage } from "../../api/types";
import { ConversationTodoProgressButton } from "../../components/conversation/ConversationTodoProgressButton";
import { deriveSessionTodoChecklist } from "../../components/conversation/conversationTodoChecklistModel";

export type ChatCodingTaskProgressControlProps = {
  conversationModel: { sessionId: string; messages: ConversationMessage[] };
  lang: "zh" | "en";
};

/**
 * Keeps the dictionary-backed checklist in a lazy chunk so the Chat route can
 * mount its i18n loading gate while dictionaryChat is still loading.
 */
export function ChatCodingTaskProgressControl({
  conversationModel,
  lang,
}: ChatCodingTaskProgressControlProps) {
  const taskPlan = useMemo(
    () => deriveSessionTodoChecklist(conversationModel.messages),
    [conversationModel],
  );
  if (!taskPlan) return null;
  return (
    <ConversationTodoProgressButton
      plan={taskPlan}
      lang={lang}
    />
  );
}
