import { useEffect, useMemo, useState } from "react";

import type { AgentInstance, SessionDetail, SessionSummary } from "../../api/types";
import { visibleDirectoryAgents } from "../AgentConversationDirectory";
import { markSessionActivitySnapshotsSeen } from "../sessionActivityIndicator";
import {
  buildVisibleSessionCatalog,
  resolveActiveSessionAgentId,
  resolveActivitySeenSessionSources,
} from "./chatVisibleSessionCatalogModel";

export type UseChatVisibleSessionCatalogInput = {
  sessions: SessionSummary[] | undefined;
  pendingArchiveAgentIds: ReadonlySet<string>;
  archiveVisibleAgents: readonly AgentInstance[];
  activeSessionId: string | null;
  detail: SessionDetail | undefined;
  directSessionActiveSummary: SessionSummary | undefined;
  sessionDetailAgentId: string | undefined;
  /** Archived view: archived rows stay in sessionsById for rows/menus. */
  includeArchivedSessions?: boolean;
};

export type UseChatVisibleSessionCatalogResult = {
  allVisibleSessions: SessionSummary[];
  sessionsById: Map<string, SessionSummary>;
  visibleChatAgents: AgentInstance[];
  activeSessionAgentId: string;
};

export function useChatVisibleSessionCatalog({
  sessions,
  pendingArchiveAgentIds,
  archiveVisibleAgents,
  activeSessionId,
  detail,
  directSessionActiveSummary,
  sessionDetailAgentId,
  includeArchivedSessions = false,
}: UseChatVisibleSessionCatalogInput): UseChatVisibleSessionCatalogResult {
  const [, setSessionActivitySeenEpoch] = useState(0);

  // An explicit route can hydrate its detail before the directory arrives.
  // Use that matching detail only while its row is missing from the catalog.
  const missingActiveId = useMemo(
    () => activeSessionId && !sessions?.some((session) => session.id === activeSessionId) ? activeSessionId : null,
    [activeSessionId, sessions],
  );
  const activeDetailFallback = detail?.id === missingActiveId ? detail : undefined;
  const { allVisibleSessions, sessionsById } = useMemo(
    () => buildVisibleSessionCatalog(sessions, pendingArchiveAgentIds, {
      includeArchivedSessions, activeSessionId: missingActiveId, activeDetail: activeDetailFallback,
    }),
    [activeDetailFallback, missingActiveId, includeArchivedSessions, pendingArchiveAgentIds, sessions],
  );

  useEffect(() => {
    if (!activeSessionId) {
      return;
    }
    const wrote = markSessionActivitySnapshotsSeen(
      activeSessionId,
      resolveActivitySeenSessionSources(
        activeSessionId,
        sessionsById,
        detail,
        directSessionActiveSummary,
      ),
    );
    if (wrote) {
      setSessionActivitySeenEpoch((current) => current + 1);
    }
  }, [
    activeSessionId,
    detail,
    directSessionActiveSummary,
    sessionsById,
  ]);

  const visibleChatAgents = useMemo(
    () => visibleDirectoryAgents(archiveVisibleAgents),
    [archiveVisibleAgents],
  );

  const activeSessionAgentId = useMemo(
    () => resolveActiveSessionAgentId({
      sessionDetailAgentId,
      directSessionActiveSummary,
      activeSessionId,
      sessionsById,
    }),
    [activeSessionId, directSessionActiveSummary, sessionDetailAgentId, sessionsById],
  );

  return {
    allVisibleSessions,
    sessionsById,
    visibleChatAgents,
    activeSessionAgentId,
  };
}
