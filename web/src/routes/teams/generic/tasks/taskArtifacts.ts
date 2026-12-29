import type { TeamFlowArtifact } from "../../../../api/types/genericTeamWorkflow";
import type { Run } from "../workflowModel";

// Never substitute the first delivery or an old review for a revised one.
export function latestArtifacts(task: Run, rows: TeamFlowArtifact[]) {
  const attempts = new Map(task.attempts?.map((attempt) => [attempt.nodeId, attempt]));
  return task.flow.steps.flatMap((step) => {
    const attempt = attempts.get(step.id);
    if (
      !attempt ||
      attempt.status !== "completed" ||
      attempt.agentId !== step.owner ||
      !attempt.turnId ||
      !attempt.sessionId
    )
      return [];
    const match = rows.find(
      (row) =>
        row.nodeId === step.id && row.sessionId === attempt.sessionId && row.turnId === attempt.turnId && row.content.trim(),
    );
    return match ? [match] : [];
  });
}

export function hasReviewEvidence(task: Run, current: TeamFlowArtifact[]) {
  const gate = task.flow.steps[task.current];
  if (task.status !== "waiting" || gate?.kind !== "human") return false;
  const expected = task.flow.steps
    .slice(0, task.current)
    .filter((step) => step.kind === "agent" || (step.kind === "output" && step.owner));
  return expected.every((step) => current.some((item) => item.nodeId === step.id));
}
