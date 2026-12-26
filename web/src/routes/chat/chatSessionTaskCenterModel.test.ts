import { describe, expect, it } from "vitest";

import type { SessionSummary } from "../../api/types";
import {
  TASK_CENTER_FILTER_ORDER,
  classifyTaskSession,
  withTaskReceipts,
  countTaskCenterStates,
  taskEvidenceLabel,
  taskNextStepLabel,
  taskResultSummaryLabel,
  taskStatusLabel,
} from "./chatSessionTaskCenterModel";

type Receipt = { passed?: number; failed?: number; degraded?: number };
type SessionWithReceipt = SessionSummary & { toolReceipt?: Receipt | null };

function session(id: string, patch: Partial<SessionSummary> & { toolReceipt?: Receipt | null } = {}): SessionWithReceipt {
  const timestamp = "2026-10-12T10:00:00.000Z";
  return {
    id,
    title: id,
    agentId: "agent-a",
    status: "ready",
    currentPhase: "ready",
    taskSummary: `Summary for ${id}`,
    lastActive: timestamp,
    updatedAt: timestamp,
    ...patch,
  };
}

describe("chatSessionTaskCenterModel", () => {
  it("only attaches counts to the same settled turn and Agent", () => {
    const current = session("s", { lastTurnTerminalTurnId: "t", lastTurnStatus: "ready", terminalReason: "success" });
    const row = { ...current, agentId: "agent-a", toolReceipt: { passed: 1, unfinished: 2 } };
    const overview = { sessions: [row], attention: [] } as unknown as Parameters<typeof withTaskReceipts>[1];
    const [matched, stale, other] = withTaskReceipts([current, { ...current, lastTurnTerminalTurnId: "x" },
      { ...current, agentId: "b" }], overview);
    expect(classifyTaskSession(matched)).toMatchObject({ state: "needs_continue", remaining: 2 });
    expect(classifyTaskSession(stale).remaining).toBe(0);
    expect(classifyTaskSession(other).remaining).toBe(0);
  });
  it("prioritizes approval and live work, then counts every task once", () => {
    const tasks = [
      classifyTaskSession(session("approval", { status: "completed", lastTurnStatus: "completed" }), {
        needsApproval: true,
        optimisticRunning: true,
      }),
      classifyTaskSession(session("optimistic", { status: "completed", lastTurnStatus: "completed" }), {
        optimisticRunning: true,
      }),
      classifyTaskSession(session("runtime", { status: "idle", currentPhase: "idle" }), { runtimeRunning: true }),
      classifyTaskSession(session("stopping", { status: "stopping" })),
      classifyTaskSession(session("paused", { status: "paused" })),
      classifyTaskSession(session("failed", { lastTurnStatus: "failed_runtime" })),
      classifyTaskSession(session("ended", { lastTurnStatus: "completed" })),
      classifyTaskSession(session("ready")),
    ];

    expect(tasks.map((task) => task.state)).toEqual([
      "approval",
      "running",
      "running",
      "running",
      "needs_continue",
      "tool_issue",
      "ended",
      "ready",
    ]);
    expect(tasks.map((task) => task.detail)).toEqual([
      "approval",
      "running",
      "running",
      "stopping",
      "paused",
      "execution_failed",
      "ended",
      "ready",
    ]);
    expect(countTaskCenterStates(tasks)).toEqual({
      all: 8,
      approval: 1,
      needs_continue: 1,
      tool_issue: 1,
      running: 3,
      ended: 1,
      ready: 1,
    });
    expect(TASK_CENTER_FILTER_ORDER).toEqual([
      "all",
      "approval",
      "needs_continue",
      "tool_issue",
      "running",
      "ended",
      "ready",
    ]);
  });

  it("separates continuation outcomes from ended turns and never treats ready as success", () => {
    const readyWithCompletedCard = classifyTaskSession(session("ready-card", {
      resultCard: { status: "completed", summary: "Card preview" },
    }));
    expect(readyWithCompletedCard.state).toBe("ready");
    expect(readyWithCompletedCard.detail).toBe("ready");

    expect(classifyTaskSession(session("needs", { terminalReason: "needs_continue" }))).toMatchObject({
      state: "needs_continue",
      detail: "needs_continue",
    });
    expect(classifyTaskSession(session("limit", { status: "paused_limit" }))).toMatchObject({
      state: "needs_continue",
      detail: "paused_limit",
    });
    expect(classifyTaskSession(session("stopped", { terminalReason: "stopped_by_user" }))).toMatchObject({
      state: "needs_continue",
      detail: "stopped",
    });
    expect(classifyTaskSession(session("cancelled", { terminalReason: "cancelled" }))).toMatchObject({
      state: "needs_continue",
      detail: "cancelled",
    });
    expect(classifyTaskSession(session("waiting", { status: "waiting_user" }))).toMatchObject({
      state: "needs_continue",
      detail: "waiting_input",
    });
    expect(classifyTaskSession(session("superseded", { terminalReason: "superseded" }))).toMatchObject({
      state: "ended",
      detail: "superseded",
    });

    const ended = classifyTaskSession(session("ended", { lastTurnStatus: "completed" }));
    expect(ended).toMatchObject({ state: "ended", detail: "ended" });
    expect(taskStatusLabel(ended, "zh")).toBe("回合已结束");
    expect(taskNextStepLabel(ended, "zh")).toContain("确认目标是否通过验收");
    expect(taskNextStepLabel(ended, "zh")).not.toContain("目标成功");
    expect(taskNextStepLabel(ended, "en")).toContain("whether the goal is accepted");
    expect(taskNextStepLabel(ended, "en")).not.toContain("success");
  });

  it("surfaces real tool receipts and result-card details while live work wins", () => {
    const live = classifyTaskSession(session("live", {
      status: "running",
      toolReceipt: { passed: 1, failed: 2, degraded: 1 },
    }));
    expect(live.state).toBe("running");
    const liveWithStaleApprovalCard = classifyTaskSession(session("live-card", {
      status: "running",
      currentPhase: "tooling",
      resultCard: { status: "awaiting_approval" },
    }));
    expect(liveWithStaleApprovalCard.state).toBe("running");
    expect(classifyTaskSession(session("explicit-approval", {
      status: "awaiting_user_approval",
    })).state).toBe("approval");

    const failedTool = classifyTaskSession(session("failed-tool", {
      lastTurnStatus: "completed",
      toolReceipt: { passed: 2, failed: 1, degraded: 1 },
    }));
    expect(failedTool).toMatchObject({
      state: "tool_issue",
      detail: "tool_failed",
      receipt: { passed: 2, failed: 1, degraded: 1, total: 4 },
    });
    expect(taskStatusLabel(failedTool, "zh")).toBe("工具调用失败");
    expect(taskNextStepLabel(failedTool, "zh")).toContain("1 项失败");
    expect(taskNextStepLabel(failedTool, "zh")).toContain("1 项降级");
    expect(taskEvidenceLabel(failedTool, "zh")).toContain("2 通过 / 1 失败 / 1 降级");

    const degraded = classifyTaskSession(session("degraded", {
      lastTurnStatus: "completed",
      toolReceipt: { degraded: 2 },
    }));
    expect(degraded).toMatchObject({ state: "tool_issue", detail: "tool_degraded" });
    expect(taskStatusLabel(degraded, "en")).toBe("Tool results degraded");

    const passedOnly = classifyTaskSession(session("passed", {
      lastTurnStatus: "completed",
      toolReceipt: { passed: 3 },
    }));
    expect(passedOnly.state).toBe("ended");
    expect(taskEvidenceLabel(passedOnly, "en")).toBe("Tools: 3 passed");

    const card = classifyTaskSession(session("card", {
      taskTitle: "Repair report",
      lastTurnStatus: "completed",
      taskSummary: "Older preview",
      resultCard: {
        status: "completed",
        summary: "Updated result summary",
        nextStep: "Verify the exported report.",
        changedFiles: ["report.csv", "notes.md"],
        validations: ["unit tests", "schema check"],
      },
    }));
    expect(card.title).toBe("Repair report");
    expect(card.resultSummary).toBe("Updated result summary");
    expect(taskResultSummaryLabel(card, "zh")).toBe("Updated result summary");
    expect(taskNextStepLabel(card, "zh")).toBe("Verify the exported report.");
    expect(taskEvidenceLabel(card, "zh")).toBe("2 个变更文件 · 2 项验证");

    expect(classifyTaskSession(session("card-failed", {
      lastTurnStatus: "completed",
      resultCard: { status: "failed", summary: "Checks failed" },
    }))).toMatchObject({ state: "tool_issue", detail: "execution_failed" });
    expect(classifyTaskSession(session("card-continue", {
      lastTurnStatus: "completed",
      resultCard: { status: "needs_continue", nextStep: "Ask for input" },
    }))).toMatchObject({ state: "needs_continue", detail: "needs_continue" });
  });

  it("keeps unknown states visible without claiming completion and ignores invalid receipts", () => {
    const unknown = classifyTaskSession(session("future", { status: "future_status", lastTurnStatus: "completed" }));
    expect(unknown).toMatchObject({ state: "ready", detail: "unknown" });
    expect(taskStatusLabel(unknown, "zh")).toBe("状态待确认");
    expect(taskStatusLabel(unknown, "en")).toBe("State needs review");

    const invalidReceipt = classifyTaskSession(session("invalid", {
      lastTurnStatus: "completed",
      toolReceipt: { passed: -1, failed: Number.NaN, degraded: 1.9 },
    }));
    expect(invalidReceipt.state).toBe("tool_issue");
    expect(invalidReceipt.detail).toBe("tool_degraded");
    expect(invalidReceipt.receipt).toEqual({ passed: 0, failed: 0, degraded: 1, total: 1 });
  });

  it("localizes filters, fallbacks, and evidence", () => {
    const ended = classifyTaskSession(session("ended", {
      lastTurnStatus: "completed",
      taskTitle: "Ship fix",
      taskSummary: "",
      resultCard: { status: "completed", summary: "", changedFiles: ["a.ts"], validations: ["tests"] },
    }));
    expect(taskStatusLabel(ended, "en")).toBe("Turn ended");
    expect(taskResultSummaryLabel(ended, "en")).toBe("No result summary yet. Open the original session for details.");
    expect(taskEvidenceLabel(ended, "en")).toBe("1 changed file · 1 validation");
  });
});
