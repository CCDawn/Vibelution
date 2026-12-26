import { describe, expect, it } from "vitest";

import type { TaskCenterState } from "./chatSessionTaskCenterModel";
import { selectBriefingRows } from "./taskBriefingWindow";

type BriefingRow = {
  id: string;
  timestamp: string;
  task: { state: TaskCenterState };
};

const NOW = Date.parse("2026-01-15T12:00:00.000Z");
const SINCE = Date.parse("2026-01-15T11:00:00.000Z");

function row(
  id: string,
  offsetMs: number,
  state: TaskCenterState,
  rawTimestamp?: string,
): BriefingRow {
  return {
    id,
    timestamp: rawTimestamp ?? new Date(NOW + offsetMs).toISOString(),
    task: { state },
  };
}

function ids(rows: readonly BriefingRow[]) {
  return rows.map((item) => item.id);
}

describe("selectBriefingRows", () => {
  it("keeps every state updated inside the closed window in descending order", () => {
    const rows = [
      row("since-approval", SINCE - NOW, "approval"),
      row("now-ready", 0, "ready"),
      row("inside-tool-issue", -3_000, "tool_issue"),
      row("inside-needs-continue", SINCE - NOW + 1_000, "needs_continue"),
      row("inside-running", -2_000, "running"),
      row("inside-ended", -1_000, "ended"),
    ];

    const result = selectBriefingRows(rows, SINCE, NOW);

    expect(ids(result.recent)).toEqual([
      "now-ready",
      "inside-ended",
      "inside-running",
      "inside-tool-issue",
      "inside-needs-continue",
      "since-approval",
    ]);
    expect(result.carried).toEqual([]);
    expect(result.undatedCount).toBe(0);
  });

  it("carries actionable rows outside the window without duplicating in-window rows", () => {
    const rows = [
      row("old-approval", SINCE - NOW - 1, "approval"),
      row("old-ready", SINCE - NOW - 2, "ready"),
      row("in-window-approval", -1_000, "approval"),
      row("future-running", 1, "running"),
      row("future-ended", 2, "ended"),
      row("invalid-tool-issue", 0, "tool_issue", "not-a-date"),
      row("invalid-ready", 0, "ready", ""),
      row("old-ended", SINCE - NOW - 3, "ended"),
    ];

    const result = selectBriefingRows(rows, SINCE, NOW);

    expect(ids(result.recent)).toEqual(["in-window-approval"]);
    expect(ids(result.carried)).toEqual([
      "old-approval",
      "future-running",
      "invalid-tool-issue",
    ]);
    expect(result.undatedCount).toBe(2);
  });

  it("counts only omitted unknown or future rows and carries actionable unknown or future rows", () => {
    const rows = [
      row("invalid-approval", 0, "approval", "bad-date"),
      row("invalid-ended", 0, "ended", "   "),
      row("future-needs-continue", 1, "needs_continue"),
      row("future-ready", 2, "ready"),
      row("old-tool-issue", SINCE - NOW - 1, "tool_issue"),
      row("old-ended", SINCE - NOW - 2, "ended"),
      row("inside-ready", -1, "ready"),
    ];

    const result = selectBriefingRows(rows, SINCE, NOW);

    expect(ids(result.recent)).toEqual(["inside-ready"]);
    expect(ids(result.carried)).toEqual([
      "old-tool-issue",
      "future-needs-continue",
      "invalid-approval",
    ]);
    expect(result.undatedCount).toBe(2);
  });

  it("sorts dated rows descending, future rows after dated rows, and invalid rows last", () => {
    const rows = [
      row("invalid-first", 0, "approval", "not-a-date"),
      row("old-earlier", SINCE - NOW - 20_000, "approval"),
      row("future-later", 20_000, "running"),
      row("old-later", SINCE - NOW - 10_000, "needs_continue"),
      row("future-earlier", 10_000, "tool_issue"),
      row("invalid-second", 0, "approval", "bad-date"),
    ];

    const result = selectBriefingRows(rows, SINCE, NOW);

    expect(ids(result.carried)).toEqual([
      "old-later",
      "old-earlier",
      "future-later",
      "future-earlier",
      "invalid-first",
      "invalid-second",
    ]);
  });

  it("preserves input order for equal timestamps", () => {
    const rows = [
      row("recent-a", -1_000, "approval"),
      row("recent-b", -1_000, "ready"),
      row("carried-a", 0, "running", "bad-date"),
      row("carried-b", 0, "tool_issue", "bad-date"),
    ];

    const result = selectBriefingRows(rows, SINCE, NOW);

    expect(ids(result.recent)).toEqual(["recent-a", "recent-b"]);
    expect(ids(result.carried)).toEqual(["carried-a", "carried-b"]);
  });

  it("does not mutate the input array or rows and returns the original row references", () => {
    const input = Object.freeze([
      Object.freeze(row("old", SINCE - NOW - 1, "approval")),
      Object.freeze(row("recent", -1_000, "ready")),
      Object.freeze(row("invalid", 0, "running", "bad-date")),
      Object.freeze(row("future", 1_000, "ended")),
    ]);
    const snapshot = input.map((item) => ({
      id: item.id,
      timestamp: item.timestamp,
      state: item.task.state,
    }));

    const result = selectBriefingRows(input, SINCE, NOW);

    expect(input.map((item) => ({
      id: item.id,
      timestamp: item.timestamp,
      state: item.task.state,
    }))).toEqual(snapshot);
    expect(result.recent[0]).toBe(input[1]);
    expect(result.carried[0]).toBe(input[0]);
    expect(result.carried[1]).toBe(input[2]);
    expect(result.undatedCount).toBe(1);

    const allIds = [...ids(result.recent), ...ids(result.carried)];
    expect(new Set(allIds).size).toBe(allIds.length);
  });
});
