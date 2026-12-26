import { expect, it } from "vitest";
import { classifyTaskSession } from "./chatSessionTaskCenterModel";
import { pendingWork } from "./pendingWork";

it("prioritizes live approvals, isolates stale tools and routes actionable work", () => {
  const session = { title: "Run", status: "ready", agentId: "a", currentPhase: "ready" };
  const result = pendingWork({
    sessions: [
      { ...session, id: "a", lastTurnStatus: "failed" },
      { ...session, id: "b", terminalReason: "needs_continue" },
      { ...session, id: "c", activeTurnId: "new", lastTurnStatus: "failed" },
      { ...session, id: "d", toolReceipt: { failed: 2 } },
      { ...session, id: "e", toolReceipt: { passed: 2 } },
    ],
    attention: [{ id: "approval", sessionId: "a", title: "Approval", kind: "approval" }],
    humanAttention: [{ id: "h", kind: "human_gate", title: "Review", targetUrl: "/teams" },
                     { id: "x", kind: "session_completed", title: "Done" }],
    agents: [], generatedAt: "", counts: { agents: 1, sessions: 5, running: 1, failed: 1, waiting: 1 },
  }, "zh");
  expect(result.map(r => r.key)).toEqual(["session:a", "human_gate:h", "session:b", "session:d"]);
  expect(result[0].reason).toBe("等待授权");
  expect(result[3].reason).toContain("2");
});

it.each(["needs_input", "awaiting_input", "waiting_user", "input_required", "awaiting_user", "waiting_input"])(
  "keeps a live request for %s visible in both task and notification views", status => {
    const row = { id: "s", agentId: "a", title: "Request", status, currentPhase: "ready",
      activeTurnId: "new", lastTurnStatus: "failed" };
    for (const session of [row, { ...row, status: "ready", currentPhase: status }]) {
      expect(classifyTaskSession(session)).toMatchObject({ state: "needs_continue", detail: "waiting_input" });
      expect(pendingWork({ sessions: [session], attention: [], agents: [], generatedAt: "",
        counts: { agents: 1, sessions: 1, running: 0, failed: 0, waiting: 1 } }, "zh"))
        .toMatchObject([{ session: "s", reason: "等待回复" }]);
    }
  },
);

it("does not alert for deliberate stops, or surface stale errors while running", () => {
  const session = { title: "Run", agentId: "a", currentPhase: "ready" };
  const sessions = ["stopped", "cancelled", "running", "interrupted", "pending_approval"]
    .map(status => ({ ...session, id: status, status }));
  expect(pendingWork({ sessions, agents: [], generatedAt: "",
    attention: [{ id: "old", sessionId: "running", title: "Stale", kind: "error" }],
    counts: { agents: 1, sessions: 5, running: 1, failed: 0, waiting: 1 } }, "en")
    .map(item => item.session)).toEqual(["pending_approval", "interrupted"]);
});
