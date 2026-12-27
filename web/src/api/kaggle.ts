import { fetchJson } from "./client";

export type CompetitionScope = { teamId: string; researchProjectId: string };
export type Competition = CompetitionScope & {
  campaignId: string; snapshotId: string; localScoring: boolean;
  snapshot: { slug: string; url: string };
  latest: { score: number; accepted: number; missing: number } | null;
};
export type ResearchAction = "start" | "pause" | "resume" | "stop";
export type Trial = {
  round: number; jobId: string | null; codeSha256: string; score?: number | null;
  before: number; delta?: number; targetDelta?: number; changedCount?: number; failure?: string;
  outcome?: "gain" | "flat" | "loss" | "failed"; cpuNs?: number | null;
  decision: {
    question: string; observation: string; alternatives: string[]; mechanism: string;
    change: string; reason: string; prediction: string; falsifier: string;
    nextIfWin: string; nextIfLoss: string; validation: string;
  };
};
export type ResearchState = {
  runId?: string;
  status: "idle" | "running" | "paused" | "completed" | "blocked" | "stopped";
  revision: number; reason?: string; thinking: boolean;
  history: Trial[]; pending: Trial | null; best?: {score: number};
  baseline?: {score: number}; stopDecision?: Trial["decision"];
  budget?: { rounds: number; calls: number; maxCalls: number; cpuNs: number; unknownCpuJobs: number;
    inputTokens: number; outputTokens: number; reservedSeconds: number; maxSolverSeconds: number; spentSeconds: number };
};

const root = "/api/kaggle/campaigns";
function post<T>(path: string, body: object) {
  return fetchJson<T>(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
}
export function openCompetition(scope: CompetitionScope, url: string) {
  return post<Competition>(root, { ...scope, url });
}
export function readCompetition(scope: CompetitionScope, id: string) {
  return fetchJson<Competition>(root + "/" + encodeURIComponent(id) + "?" + new URLSearchParams(scope));
}
export function readResearch({ teamId, researchProjectId, campaignId }: Competition) {
  const params = new URLSearchParams({teamId, researchProjectId});
  return fetchJson<ResearchState>(root + "/" + encodeURIComponent(campaignId) + "/research?" + params);
}
export function researchCommand(competition: Competition, action: ResearchAction, expectedRevision: number, key: string) {
  const {teamId, researchProjectId, campaignId, snapshotId} = competition;
  return post<ResearchState>(root + "/" + encodeURIComponent(campaignId) + "/commands",
    {teamId, researchProjectId, snapshotId, action, expectedRevision, key});
}
