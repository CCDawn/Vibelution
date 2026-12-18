import { useQuery } from "@tanstack/react-query";
import { Navigate } from "react-router-dom";

import { fetchConfigBootstrap } from "../api/config";
import { queryKeys } from "../api/queryKeys";
import { isWorkbenchModeEnabled, resolveWorkbenchHomePath } from "../app/workbenchContract";
import { deriveQueryPresentation } from "../app/queryPresentation";
import { RouteLoadingShell } from "../app/RouteLoadingShell";
import { VButton, VStateSurface } from "../components/vui";
import { readCurrentChatSelectionPreference } from "./chat/useChatSelectionPersistence";

export function HomeRedirect() {
  const configQuery = useQuery({
    queryKey: queryKeys.configPublic(),
    queryFn: () => fetchConfigBootstrap(),
  });

  const presentation = deriveQueryPresentation({
    hasData: Boolean(configQuery.data),
    isError: configQuery.isError,
    isFetching: configQuery.isFetching,
    isPending: configQuery.isPending,
  });

  if (presentation === "initial-loading") {
    return <RouteLoadingShell label="正在确定默认工作台" meta="读取工作台配置" />;
  }

  if (presentation === "error-empty") {
    const isEn = configQuery.data?.language === "en"
      || (typeof document !== "undefined" && document.documentElement.lang.toLowerCase().startsWith("en"));
    return (
      <VStateSurface
        tone="error"
        title={isEn ? "Failed to load workbench configuration" : "工作台配置读取失败"}
        actions={<VButton type="button" onPress={() => void configQuery.refetch()}>重试</VButton>}
      >
        {configQuery.error instanceof Error ? configQuery.error.message : "无法确定默认工作台。"}
      </VStateSurface>
    );
  }

  const lastSelection = readCurrentChatSelectionPreference();
  const restoreLastAgent = Boolean(lastSelection?.agentId || lastSelection?.sessionId)
    && isWorkbenchModeEnabled(configQuery.data, "chat");
  // The bare Chat entry validates the preference against the current directory.
  // Explicit session links never pass through this root-only redirect.
  return <Navigate to={restoreLastAgent ? "/chat" : resolveWorkbenchHomePath(configQuery.data)} replace />;
}
