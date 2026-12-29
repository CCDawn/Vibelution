import { describe, expect, it } from "vitest";
import type { TeamFlowArtifact } from "../../../../api/types/genericTeamWorkflow";
import { missingInputLabels, type Run } from "../workflowModel";
import { taskTeamParams, workflowTeamParams, workflowTeamDiscussionParams } from "../workspaceRouteModel";
import { assignmentIssue, compatible, initialFlow, inputIssue, kinds, memberIssue, scenarios, taskKind } from "./taskModel";
import { hasReviewEvidence, latestArtifacts } from "./taskArtifacts";

const members = ["a", "b", "c"].map((id) => ({ id, name: id, initial: id, detail: "", available: true }));
describe("team task entry", () => {
  it.each(kinds)("prefills a valid %s example without modifying a saved definition", (kind) => {
    const original = initialFlow(kind, members);
    const draft = initialFlow(kind, members);
    expect(taskKind(draft)).toBe(kind);
    expect(draft.id).toBe(original.id);
    expect(missingInputLabels(draft, {})).not.toHaveLength(0);
    expect(missingInputLabels(draft, scenarios[kind].sample)).toEqual([]);
    expect(assignmentIssue(draft, members)).toBe("");
    draft.steps[1].label = "Custom name";
    draft.steps[1].instruction = "New instruction";
    expect(compatible(draft, original)).toBe(true);
    expect(original.steps[1].label).not.toBe("Custom name");
    draft.steps.splice(1, 1);
    expect(compatible(draft, original)).toBe(false);
  });
  it("keeps advanced contracts and additional inputs in the designer", () => {
    const base = initialFlow("handoff", members);
    const altered = structuredClone(base);
    altered.steps[2].resultContract = "outcome_v1";
    expect(compatible(altered, base)).toBe(false);
    expect(compatible({ ...base, fields: [...base.fields, base.fields[0]] }, base)).toBe(false);
    expect(compatible({ ...base, steps: base.steps.map((s) => ({ ...s, returnTo: "" })) }, base)).toBe(false);
  });
  it("blocks unavailable owners and preserves separate delivery and review", () => {
    const handoff = initialFlow("handoff", members);
    expect(memberIssue("document", [])).toMatch(/添加/);
    expect(memberIssue("handoff", [members[0], members[0]])).toMatch(/不同/);
    expect(assignmentIssue(handoff, [members[0]])).toMatch(/不可用/);
    handoff.steps[2].owner = handoff.steps[3].owner;
    expect(assignmentIssue(handoff, members)).toMatch(/不同/);
    expect(assignmentIssue(initialFlow("analysis", [members[0]]), [members[0]])).toBe("");
  });
  it("counts Unicode characters at both server limits", () => {
    const full = "📗".repeat(12000);
    expect(inputIssue({ goal: full })).toBe("");
    expect(inputIssue({ goal: full + "x" })).toMatch(/12000/);
    expect(inputIssue({ goal: full, scope: full, sources: full })).toMatch(/32000/);
  });
  it("drops task identity before navigating to the designer or a native conversation", () => {
    const task = taskTeamParams("a", "detail", "handoff", "test");
    expect(task.get("taskRun")).toBe("test");
    for (const next of [workflowTeamParams(task, "b"), workflowTeamDiscussionParams(task, "b", "room")]) {
      expect(next.get("team")).toBe("b");
      expect([...next.keys()].some((key) => key.startsWith("task"))).toBe(false);
    }
  });
});
it("requires current, complete session receipts after a handoff is returned", () => {
  const flow = initialFlow("handoff", members);
  const attempts = ["assign", "work", "review", "work", "review"].map((nodeId, i) => ({
    nodeId,
    agentId: flow.steps.find((s) => s.id === nodeId)!.owner,
    sessionId: "s" + i,
    turnId: "t" + i,
    key: String(i),
    number: i > 2 ? 2 : 1,
    status: "completed",
  }));
  const run: Run = {
    flow,
    attempts,
    current: 4,
    revision: 10,
    id: "task",
    status: "waiting",
    values: {},
    messages: [],
    teamId: "team",
  };
  const rows: TeamFlowArtifact[] = attempts.map(({ nodeId, sessionId, turnId }) => ({
    nodeId,
    sessionId,
    turnId,
    content: "output",
    label: nodeId,
  }));
  for (const incomplete of [
    rows.slice(0, 3),
    rows.slice(0, 4),
    [...rows.slice(0, 4), { ...rows[4], sessionId: "old" }],
    [...rows.slice(0, 4), { ...rows[4], content: " " }],
  ]) {
    expect(hasReviewEvidence(run, latestArtifacts(run, incomplete))).toBe(false);
  }
  const latest = latestArtifacts(run, rows);
  expect(latest.map((a) => a.turnId)).toEqual(["t0", "t3", "t4"]);
  expect(hasReviewEvidence(run, latest)).toBe(true);
  attempts[4].agentId = "unassigned";
  expect(hasReviewEvidence(run, latestArtifacts(run, rows))).toBe(false);
  attempts[4].agentId = flow.steps[3].owner;
  attempts[4].status = "failed";
  expect(hasReviewEvidence(run, latestArtifacts(run, rows))).toBe(false);
});
