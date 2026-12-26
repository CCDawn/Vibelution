import { describe, expect, it } from "vitest";

import type { SessionSummary } from "../../api/types";
import {
  ARCHIVED_SESSION_RAIL_COLLAPSED_LIMIT,
  sortArchivedSessions,
  visibleArchivedSessions,
} from "./archivedSessionRailModel";

function session(id: string, updatedAt: string, archivedAt = updatedAt): SessionSummary {
  return {
    id,
    title: id,
    status: "idle",
    taskSummary: "",
    lastActive: updatedAt,
    updatedAt,
    archiveState: { archivedAt },
    currentPhase: "idle",
    conversationIndexErrors: [],
  };
}

describe("archived session rail model", () => {
  it("uses the chosen date, falls back for legacy rows, and does not reorder its input", () => {
    const recent = session("recent", "2026-11-03", "2026-01-01");
    const archived = session("archived", "2026-10-14", "2026-10-14");
    const legacy = session("legacy", "2026-08-03", "invalid");
    const rows = [legacy, recent, archived];
    expect(sortArchivedSessions(rows, "newest")).toEqual([archived, legacy, recent]);
    expect(sortArchivedSessions(rows, "oldest")).toEqual([recent, legacy, archived]);
    expect(rows).toEqual([legacy, recent, archived]);
  });

  it("sorts by the rail preference and keeps the collapsed page at 20", () => {
    const sessions = Array.from({ length: 21 }, (_, index) => session(
      `s-${index}`,
      `2026-06-${String(index + 1).padStart(2, "0")}T00:00:00.000Z`,
      `2026-01-${String((index % 28) + 1).padStart(2, "0")}T00:00:00.000Z`,
    ));
    const newest = sortArchivedSessions(sessions, "newest");
    expect(newest[0]?.id).toBe("s-20");
    expect(visibleArchivedSessions(newest, false)).toHaveLength(ARCHIVED_SESSION_RAIL_COLLAPSED_LIMIT);
    expect(visibleArchivedSessions(newest, true)).toHaveLength(21);

    const oldest = sortArchivedSessions(sessions, "oldest");
    expect(oldest[0]?.id).toBe("s-0");
  });
});
