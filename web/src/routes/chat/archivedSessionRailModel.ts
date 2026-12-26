/**
 * Flat archived-session rail: sort and the collapsed page.
 * The archive view replaces the live directory; it does not mix into it.
 */

import type { SessionSummary } from "../../api/types";
import type { SessionListSortBy } from "./sessionListPreferences";

export const ARCHIVED_SESSION_RAIL_COLLAPSED_LIMIT = 20;

export function archiveSortStamp(session: SessionSummary): number {
  for (const value of [session.archiveState?.archivedAt, session.updatedAt, session.lastActive]) {
    if (!value) continue;
    const stamp = Date.parse(value);
    if (Number.isFinite(stamp)) return stamp;
  }
  return 0;
}

/** Match the archive cursor's ID tiebreak. Legacy undated rows stay last. */
export function sortArchivedSessions(
  sessions: readonly SessionSummary[],
  sortBy: SessionListSortBy,
): SessionSummary[] {
  const direction = sortBy === "oldest" ? 1 : -1;
  return [...sessions].sort((left, right) => {
    const a = archiveSortStamp(left), b = archiveSortStamp(right);
    if (!a || !b) return b - a;
    return direction * (a - b || left.id.localeCompare(right.id));
  });
}

export function visibleArchivedSessions(
  sessions: readonly SessionSummary[],
  expanded: boolean,
  limit: number = ARCHIVED_SESSION_RAIL_COLLAPSED_LIMIT,
): SessionSummary[] {
  if (expanded || sessions.length <= limit) {
    return [...sessions];
  }
  return sessions.slice(0, limit);
}
