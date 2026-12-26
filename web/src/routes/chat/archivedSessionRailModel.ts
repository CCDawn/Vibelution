/**
 * Flat archived-session rail: sort and the collapsed page.
 * The archive view replaces the live directory; it does not mix into it.
 */

import type { SessionSummary } from "../../api/types";
import type { SessionListSortBy } from "./sessionListPreferences";

export const ARCHIVED_SESSION_RAIL_COLLAPSED_LIMIT = 20;

export function archiveSortStamp(session: SessionSummary, sortBy: SessionListSortBy): number {
  const candidates = sortBy === "createdAt"
    ? [session.createdAt, session.updatedAt, session.lastActive]
    : [session.updatedAt, session.lastActive, session.createdAt];
  for (const value of candidates) {
    const stamp = value && Date.parse(value);
    if (stamp && Number.isFinite(stamp)) return stamp;
  }
  return 0;
}

/** Newest first. Ties fall back to title so the order stays stable. */
export function sortArchivedSessions(
  sessions: readonly SessionSummary[],
  sortBy: SessionListSortBy,
): SessionSummary[] {
  return [...sessions].sort((left, right) => {
    const delta = archiveSortStamp(right, sortBy) - archiveSortStamp(left, sortBy);
    if (delta !== 0) {
      return delta;
    }
    return String(left.title || left.id).localeCompare(String(right.title || right.id));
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
