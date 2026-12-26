import { describe, expect, it } from "vitest";
import { classifyTaskSession } from "./chatSessionTaskCenterModel";
import { briefingText, buildBriefing, type BriefingRow } from "./taskBriefingModel";

const now = Date.parse("2026-12-25T12:00:00Z");
function fixture(id: string, status: string, age = 1, receipt?: Record<string, number>): BriefingRow {
  const timestamp = new Date(now - age * 3600000).toISOString();
  const session = {
    id, status, title: id, taskTitle: id, currentPhase: status, taskSummary: "Checked report", updatedAt: timestamp, lastActive: timestamp,
    toolReceipt: receipt, resultCard: { changedFiles: ["summary.csv"], validations: ["six passed"], nextStep: "Verify totals" },
    searchSnippets: ["not part of the briefing"],
  };
  return { session, timestamp, task: classifyTaskSession(session), display: { name: "Editor" }, teamName: "Review" };
}

describe("task briefing", () => {
  it("includes only current evidence for the requested scope, preserving old carryovers", () => {
    const report = buildBriefing([
      fixture("review", "completed", 1, { passed: 1, unfinished: 1, checklistTotal: 2 }),
      fixture("done", "completed"), fixture("old", "completed", 27), fixture("blocked", "paused", 27),
      fixture("decision", "awaiting_approval"), fixture("live", "running"),
      fixture("issue", "completed", 2, { failed: 1 }),
    ], 24, now, "zh", true);
    expect(report.visible.map(group => group.key)).toEqual(["decision", "issue", "resume", "carried"]);
    expect(report.stats).toEqual(["期间更新 5", "范围外跟进 1", "待处理 4", "进行中 1", "已结束 1"]);
    const copy = briefingText(report, "暂无法刷新");
    for (const expected of ["暂无法刷新", "清单完成 1/2", "summary.csv", "six passed", "blocked", "仅待处理", "工具调用失败"]) {
      expect(copy).toContain(expected);
    }
    expect(copy).not.toMatch(/not part of the briefing|done|old|live|待处理 4/);
  });

  it("does not expose old card instructions or evidence for live or approval rows", () => {
    const copy = briefingText(buildBriefing([fixture("A", "awaiting_approval"), fixture("B", "running")], 12, now, "en", false), "");
    expect(copy).toContain("Needs a decision");
    expect(copy).toContain("In progress");
    expect(copy).not.toMatch(/summary.csv|Verify totals|six passed|Checked report/);
  });

  it("keeps legacy receipts useful without inventing a denominator", () => {
    const copy = briefingText(buildBriefing([
      fixture("legacy", "completed", 1, { unfinished: 3 }),
      fixture("invalid", "completed", 1, { unfinished: 3, checklistTotal: 2 }),
    ], 12, now, "zh", false), "");
    expect(copy).toContain("3 项待办未完成");
    expect(copy).not.toContain("清单完成");
  });

  it("excludes unused direct sessions without hiding an empty approval", () => {
    const empty = fixture("empty", "ready");
    empty.task = { ...empty.task, resultSummary: "", nextStep: "", changedFiles: [], validations: [] };
    const approval = { ...empty, task: { ...empty.task, state: "approval" as const } };
    expect(buildBriefing([empty], 24, now, "zh", false).visible).toEqual([]);
    expect(buildBriefing([approval], 24, now, "zh", false).visible).toHaveLength(1);
  });
});
