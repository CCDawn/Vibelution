import type { TaskCenterState } from "./chatSessionTaskCenterModel";

const CARRIED_STATES: ReadonlySet<TaskCenterState> = new Set<TaskCenterState>([
  "approval",
  "needs_continue",
  "tool_issue",
  "running",
]);

type BriefingEntry<T> = {
  row: T;
  timeMs: number | null;
  future: boolean;
  order: number;
};

function parseTimestamp(value: string): number | null {
  const parsed = Date.parse(value.trim());
  return Number.isFinite(parsed) ? parsed : null;
}

function entryRank<T>(entry: BriefingEntry<T>): number {
  if (entry.timeMs === null) return 2;
  return entry.future ? 1 : 0;
}

function compareEntries<T>(left: BriefingEntry<T>, right: BriefingEntry<T>): number {
  const rankDelta = entryRank(left) - entryRank(right);
  if (rankDelta !== 0) return rankDelta;
  if (left.timeMs !== null && right.timeMs !== null && left.timeMs !== right.timeMs) {
    return right.timeMs - left.timeMs;
  }
  return left.order - right.order;
}

/**
 * Split task rows for the briefing window without mutating the input.
 * The window [sinceMs, nowMs] is inclusive for every state. Actionable rows
 * outside it (including future or invalid timestamps) stay in carried, while
 * undatedCount counts only omitted unknown or future rows.
 */
export function selectBriefingRows<
  T extends { timestamp: string; task: { state: TaskCenterState } },
>(
  rows: readonly T[],
  sinceMs: number,
  nowMs: number,
): { recent: T[]; carried: T[]; undatedCount: number } {
  const recent: BriefingEntry<T>[] = [];
  const carried: BriefingEntry<T>[] = [];
  let undatedCount = 0;

  rows.forEach((row, order) => {
    const timeMs = parseTimestamp(row.timestamp);
    const future = timeMs !== null && timeMs > nowMs;
    const inWindow = timeMs !== null && timeMs >= sinceMs && timeMs <= nowMs;
    if (inWindow) {
      recent.push({ row, timeMs, future: false, order });
      return;
    }
    if (CARRIED_STATES.has(row.task.state)) {
      carried.push({ row, timeMs, future, order });
      return;
    }
    if (timeMs === null || future) {
      undatedCount += 1;
    }
  });

  recent.sort(compareEntries);
  carried.sort(compareEntries);
  return {
    recent: recent.map((entry) => entry.row),
    carried: carried.map((entry) => entry.row),
    undatedCount,
  };
}
