import { afterEach, describe, expect, it } from "vitest";

import type { SessionSummary } from "../../api/types";
import { markSessionDeleteTombstone, resetSessionDeleteTombstonesForTests } from "../sessionDeleteTombstone";
import {
  buildVisibleSessionCatalog,
  mergeArchivedSessionSummaries,
  resolveActiveSessionAgentId,
  resolveActivitySeenSessionSources,
} from "./chatVisibleSessionCatalogModel";

function session(overrides: Partial<SessionSummary> = {}): SessionSummary {
  return {
    id: "session-1",
    title: "Session",
    agentId: "agent-1",
    status: "ready",
    taskSummary: "",
    lastActive: "",
    updatedAt: "",
    currentPhase: "complete",
    ...overrides,
  };
}

function visibleRows(...args: Parameters<typeof buildVisibleSessionCatalog>) {
  return buildVisibleSessionCatalog(...args).allVisibleSessions;
}

describe("chatVisibleSessionCatalogModel", () => {
  afterEach(resetSessionDeleteTombstonesForTests);

  it("projects a matching active detail while the catalog is missing", () => {
    const detail = session({ id: "active", title: "Cold entry" }) as never;
    expect(visibleRows(undefined, new Set(), { activeSessionId: "active", activeDetail: detail })).toMatchObject([{ id: "active", title: "Cold entry" }]);
    expect(visibleRows(undefined, new Set(), { activeSessionId: "other", activeDetail: detail })).toEqual([]);
    expect(visibleRows([session({ id: "active", title: "Directory" })], new Set(), { activeSessionId: "active", activeDetail: detail })[0].title).toBe("Directory");
  });

  it("does not project deleted, archived, hidden or pending-archive fallback details", () => {
    const options = (overrides: Partial<SessionSummary> = {}) => ({ activeSessionId: "active", activeDetail: session({ id: "active", ...overrides }) as never });
    expect(visibleRows(undefined, new Set(), options({ archiveState: { status: "archived" }, readOnly: true }))).toEqual([]);
    expect(visibleRows(undefined, new Set(), options({ hiddenFromIndex: true }))).toEqual([]);
    expect(visibleRows(undefined, new Set(["agent-1"]), options())).toEqual([]);
    markSessionDeleteTombstone("active", { confirmed: true });
    expect(visibleRows(undefined, new Set(), options())).toEqual([]);
  });
  it("uses the archived directory metadata when an ordinary cached row has the same id", () => {
    const ordinary = session({ id: "other" });
    const stale = session({ id: "archived", readOnly: false, archiveState: {} });
    const archived = session({ id: "archived", readOnly: true, archiveState: { status: "archived" } });
    const archivedOnly = session({ id: "archived-only", archiveState: { status: "archived" } });
    expect(mergeArchivedSessionSummaries([ordinary, stale], [archived, archivedOnly])).toEqual([
      ordinary, archived, archivedOnly,
    ]);
    const sessions = [ordinary];
    expect(mergeArchivedSessionSummaries(sessions, [])).toBe(sessions);
  });
  it("dedupes and filters archived agents", () => {
    const pendingArchiveAgentIds = new Set(["agent-archived"]);
    const merged = visibleRows(
      [session({ id: "s1", agentId: "agent-1" }), session({ id: "s1", agentId: "agent-1" }), session({ id: "s2", agentId: "agent-2" })],
      pendingArchiveAgentIds,
    );
    expect(merged.map((item) => item.id)).toEqual(["s1", "s2"]);

    const withoutArchived = visibleRows(
      [session({ id: "s3", agentId: "agent-archived" })],
      pendingArchiveAgentIds,
    );
    expect(withoutArchived).toEqual([]);
  });

  it("keeps the first eligible row per ID and its original position across pages", () => {
    const a = session({ id: "a", title: "first" });
    const b = session({ id: "b" });
    const c = session({ id: "c" });
    const rows = [
      { ...b, hiddenFromIndex: true }, { ...c, agentId: "pending" }, a, b,
      { ...a, title: "duplicate" }, c, { ...b, title: "last" },
    ];
    const { allVisibleSessions: visible, sessionsById } = buildVisibleSessionCatalog(rows, new Set(["pending"]));
    expect([...sessionsById.keys()]).toEqual(["a", "b", "c"]);
    expect(sessionsById.get("a")).toBe(a);
    expect(visible).toEqual([a, b, c]);
    expect(visible[0]).toBe(a);
  });

  it("does not rescan every previous ID as the directory grows", () => {
    let reads = 0;
    const rows = Array.from({ length: 250 }, (_, i) => ({
      ...session(), get id() { reads += 1; return String(i); },
    }));
    expect(visibleRows(rows, new Set())).toHaveLength(rows.length);
    expect(reads).toBeLessThan(rows.length * 10);
  });

  it("resolveActiveSessionAgentId prefers detail, then direct summary, then directory", () => {
    const { sessionsById } = buildVisibleSessionCatalog([session({ id: "s1", agentId: "agent-directory" })], new Set());
    expect(resolveActiveSessionAgentId({
      sessionDetailAgentId: "agent-detail",
      directSessionActiveSummary: session({ id: "s1", agentId: "agent-direct" }),
      activeSessionId: "s1",
      sessionsById,
    })).toBe("agent-detail");
    expect(resolveActiveSessionAgentId({
      sessionDetailAgentId: undefined,
      directSessionActiveSummary: session({ id: "s1", agentId: "agent-direct" }),
      activeSessionId: "s1",
      sessionsById,
    })).toBe("agent-direct");
    expect(resolveActiveSessionAgentId({
      sessionDetailAgentId: undefined,
      directSessionActiveSummary: undefined,
      activeSessionId: "s1",
      sessionsById,
    })).toBe("agent-directory");
  });

  it("resolveActivitySeenSessionSources only includes matching active session snapshots", () => {
    const { sessionsById } = buildVisibleSessionCatalog([session({ id: "s1" })], new Set());
    expect(resolveActivitySeenSessionSources(
      "s1",
      sessionsById,
      session({ id: "s1", agentId: "agent-detail" }) as never,
      session({ id: "other", agentId: "agent-other" }),
    )).toEqual([
      session({ id: "s1" }),
      undefined,
      session({ id: "s1", agentId: "agent-detail" }),
    ]);
  });
});
