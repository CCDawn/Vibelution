import { expect, it } from "vitest";
import type { AssistantConversationTurn, ToolCallTurnItem } from "../../api/types/chat";
import { taskEvidence } from "./taskEvidence";

const base = { version: 3, sessionId: "s", turnId: "t", revision: 0, status: "completed" } as const;
const call: ToolCallTurnItem = { ...base, id: "a", itemId: "a", callId: "a", toolName: "web_fetch_tool",
  sequence: 1, type: "tool_call", semanticStatus: "succeeded" };
const turn: AssistantConversationTurn = { id: "answer", role: "assistant", turnId: "t", status: "completed",
  timestamp: "", turnItems: [call, { ...base, id: "b", itemId: "b", sequence: 2, type: "agent_message",
    text: "answer", phase: "final_answer" }] };

it("separates a normal close from the execution evidence", () => {
  expect(taskEvidence(turn, undefined, "zh")?.state).toBe("executed");
  expect(taskEvidence({ ...turn, status: "running" }, undefined, "zh")).toBeNull();
  expect(taskEvidence(turn, { hasUnfinished: true, completedCount: 1, total: 2, items: [] }, "zh")?.state).toBe("partial");
  const failed = { ...call, semanticStatus: "degraded", revision: 1, id: "a2" };
  expect(taskEvidence({ ...turn, turnItems: [...turn.turnItems, failed] }, undefined, "zh")?.label).toContain("0/1");
});
