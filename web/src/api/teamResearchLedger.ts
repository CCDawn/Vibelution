import { fetchJson } from "./client";

export type TeamResearchLedgerExperiment = {
  experimentId: string;
  title: string;
  status: string;
  reviewSummary: string;
};

export type TeamResearchLedgerRound = {
  roundId: string;
  title: string;
  objective: string;
  status: string;
  updatedAt: string;
  experiments: TeamResearchLedgerExperiment[];
};

export type TeamResearchLedgerProject = {
  projectId: string;
  title: string;
  rounds: TeamResearchLedgerRound[];
};

export type ResearchAutomation = {
  teamId: string;
  roundId: string;
  stage: "collecting" | "verified" | "reviewing" | "review_ready" | "recorded" | "drafted" | "blocked";
  updatedAt: string;
  knowledgeId: string;
  nextRoundId: string;
  completedLanes: number;
  totalLanes: number;
};

export type TeamResearchLedgerWorkflow = {
  automation?: ResearchAutomation | null;
  teamId: string;
  r4Enabled: boolean;
  projects: TeamResearchLedgerProject[];
};

export function getTeamResearchLedgerWorkflow(
  teamId: string,
  options?: { signal?: AbortSignal },
): Promise<TeamResearchLedgerWorkflow> {
  return fetchJson<TeamResearchLedgerWorkflow>(
    `/api/teams/${encodeURIComponent(teamId)}/research-r3/workflow`,
    { signal: options?.signal },
  );
}
