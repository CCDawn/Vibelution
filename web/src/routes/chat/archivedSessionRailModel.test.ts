import { describe, expect, it } from "vitest";

import type { SessionSummary } from "../../api/types";
import {
  ARCHIVED_SESSION_RAIL_COLLAPSED_LIMIT,
  sortArchivedSessions,
  visibleArchivedSessions,
} from "./archivedSessionRailModel";

function session(id: string, updatedAt: string, createdAt = updatedAt): SessionSummary {
  return {
    id,
    title: id,
    status: "idle",
    taskSummary: "",
    lastActive: updatedAt,
    updatedAt,
    createdAt,
    currentPhase: "idle",
    conversationIndexErrors: [],
  };
}

describe("archived session rail model", () => {
  it("uses the chosen date, falls back for legacy rows, and does not reorder its input", () => {
    const recent = session("recent", "2026-11-03", "2026-01-01");
    const created = session("created", "2026-10-14", "2026-10-14");
    const legacy = session("legacy", "2026-08-03", "invalid");
    const rows = [legacy, recent, created];
    expect(sortArchivedSessions(rows, "updatedAt")).toEqual([recent, created, legacy]);
    expect(sortArchivedSessions(rows, "createdAt")).toEqual([created, legacy, recent]);
    expect(rows).toEqual([legacy, recent, created]);
  });

  it("sorts by the rail preference and keeps the collapsed page at 20", () => {
    const sessions = Array.from({ length: 21 }, (_, index) => session(
      `s-${index}`,
      `2026-06-${String(index + 1).padStart(2, "0")}T00:00:00.000Z`,
      `2026-01-${String((index % 28) + 1).padStart(2, "0")}T00:00:00.000Z`,
    ));
    const byUpdated = sortArchivedSessions(sessions, "updatedAt");
    expect(byUpdated[0]?.id).toBe("s-20");
    expect(visibleArchivedSessions(byUpdated, false)).toHaveLength(ARCHIVED_SESSION_RAIL_COLLAPSED_LIMIT);
    expect(visibleArchivedSessions(byUpdated, true)).toHaveLength(21);

    const byCreated = sortArchivedSessions(sessions, "createdAt");
    expect(byCreated[0]?.id).toBe("s-20");
  });
});
