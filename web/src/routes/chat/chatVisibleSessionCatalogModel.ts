import type { SessionDetail, SessionSummary } from "../../api/types";
import { isVisibleDirectSession } from "../conversationIndexModel";
import { sessionSummaryFromDetail } from "../chatSessionState";
import { filterOutTombstonedSessions } from "../sessionDeleteTombstone";

/** Combine the ordinary and archived directory projections for the archive view. */
export function mergeArchivedSessionSummaries(
  sessions: SessionSummary[] | undefined,
  archivedSessions: SessionSummary[],
): SessionSummary[] | undefined {
  if (!archivedSessions.length) return sessions;
  const known = new Set((sessions ?? []).map((session) => session.id));
  const archivedById = new Map(archivedSessions.map((session) => [session.id, session]));
  return [
    ...(sessions ?? []).map((session) => archivedById.get(session.id) ?? session),
    ...archivedSessions.filter((session) => !known.has(session.id)),
  ];
}

export function buildVisibleSessionCatalog(
  sessions: SessionSummary[] | undefined,
  pendingArchiveAgentIds: ReadonlySet<string>,
  options?: { includeArchivedSessions?: boolean; activeSessionId?: string | null; activeDetail?: SessionDetail },
) {
  const activeDetail = options?.activeDetail;
  const rows = activeDetail && activeDetail.id === options?.activeSessionId
    ? [...(sessions ?? []), sessionSummaryFromDetail(activeDetail)]
    : sessions;
  // Map order preserves the first visible row across overlapping pages.
  const sessionsById = new Map<string, SessionSummary>();
  for (const session of filterOutTombstonedSessions(rows) ?? []) {
    if (sessionsById.has(session.id) || !isVisibleDirectSession(session, options)) continue;
    if (pendingArchiveAgentIds.has(String(session.agentId || "").trim())) continue;
    sessionsById.set(session.id, session);
  }
  return { sessionsById, allVisibleSessions: [...sessionsById.values()] };
}

export function resolveActiveSessionAgentId(options: {
  sessionDetailAgentId: string | undefined;
  directSessionActiveSummary: SessionSummary | undefined;
  activeSessionId: string | null;
  sessionsById: ReadonlyMap<string, SessionSummary>;
}): string {
  const { sessionDetailAgentId, directSessionActiveSummary, activeSessionId, sessionsById } = options;
  return String(
    sessionDetailAgentId
    || directSessionActiveSummary?.agentId
    || sessionsById.get(activeSessionId || "")?.agentId
    || "",
  ).trim();
}

export function resolveActivitySeenSessionSources(
  activeSessionId: string,
  sessionsById: ReadonlyMap<string, SessionSummary>,
  detail: SessionDetail | undefined,
  directSessionActiveSummary: SessionSummary | undefined,
): Array<SessionSummary | SessionDetail | undefined> {
  const directorySession = sessionsById.get(activeSessionId);
  const detailSession = detail?.id === activeSessionId ? detail : undefined;
  return [
    directorySession,
    directSessionActiveSummary?.id === activeSessionId ? directSessionActiveSummary : undefined,
    detailSession,
  ];
}
