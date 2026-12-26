import { expect, it } from "vitest";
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
