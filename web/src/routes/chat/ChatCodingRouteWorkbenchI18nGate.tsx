import { useEffect, useState } from "react";

import { ChatRouteLoadingShell } from "../../app/ChatRouteLoadingShell";
import { VButton, VStateSurface } from "../../components/vui";
import type { DictionaryLoadState } from "../../i18n/useAppI18n";

export const CHAT_I18N_LOAD_TIMEOUT_MS = 15_000;

export type ChatCodingRouteWorkbenchI18nGateProps = {
  lang: "zh" | "en";
  state: DictionaryLoadState;
  onRetry: () => void | Promise<unknown>;
};

/**
 * The Chat workbench reads most copy through useAppI18n. Keep the route shell
 * visible until those dictionaries are ready so raw translation keys never
 * flash on a cold direct visit, and expose a stable retry path on failure.
 */
export function ChatCodingRouteWorkbenchI18nGate({
  lang,
  state,
  onRetry,
}: ChatCodingRouteWorkbenchI18nGateProps) {
  const [timedOut, setTimedOut] = useState(false);


  useEffect(() => {
    if (state !== "loading") {
      setTimedOut(false);
      return undefined;
    }
    setTimedOut(false);
    const timeoutId = setTimeout(() => setTimedOut(true), CHAT_I18N_LOAD_TIMEOUT_MS);
    return () => clearTimeout(timeoutId);
  }, [state]);

  if (state === "ready") return null;
  if (state === "loading" && !timedOut) {
    return (
      <ChatRouteLoadingShell
        label={lang === "zh" ? "正在打开对话工作台" : "Opening chat workspace"}
      />
    );
  }

  const isZh = lang === "zh";
  const title = isZh ? "对话界面加载失败" : "Failed to load chat interface";
  const description = timedOut
    ? (isZh ? "加载超时，请重新加载页面。" : "Loading timed out. Reload the page to try again.")
    : (isZh ? "暂时无法加载对话界面，请重试。" : "The chat interface is unavailable. Please try again.");

  return (
    <VStateSurface
      fill
      role="alert"
      tone="error"
      data-chat-i18n-state="error"
      title={title}
      actions={(
        <VButton
          type="button"
          variant="secondary"
          onPress={() => {
            // A stuck module import cannot be cancelled or re-imported in
            // this document. Only an explicit user action reloads the page.
            if (timedOut) window.location.reload();
            else void onRetry();
          }}
        >
          {timedOut ? (isZh ? "重新加载页面" : "Reload page") : (isZh ? "重试" : "Retry")}
        </VButton>
      )}
    >
      {description}
    </VStateSurface>
  );
}
