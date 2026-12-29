import { fetchJson } from "./client";

export { isFetchJsonHttpError } from "./client";

export type Mission = {
  goal: string;
  domain: "retrieval" | "compression";
  mode: "local" | "native";
  maxTrials: number;
  maxRounds?: number;
};

export type Binding = {
  role: "lead" | "proposer" | "executor" | "reviewer" | "critic";
  agentId: string;
  name: string;
};

export type Plan = {
  version: 1 | 2;
  teamId: string;
  mission: Mission;
  members: Binding[];
  pool?: Binding[];
  planHash: string;
};

export type Metric = {
  name: string;
  direction: "minimize" | "maximize" | "observe";
  value: number | null;
  baseline: number | null;
  unit: string;
};

export type Evidence = {
  source: string;
  scope: "synthetic" | "offline" | "official" | "unknown";
  digest: string;
  metrics: Metric[];
  samples: number | null;
  readOnly: boolean;
};

type Observation = { candidate: string; evidence: Evidence };

export type RoundView = {
  number: number;
  sampleResults?: Record<string, number[]>;
  proposals: { agentId: string; name: string; candidate: string; reason: string; error: string }[];
  critic: Binding;
  challenge: string;
  allocation: string;
  options: string[];
  trials: Observation[];
  review: string;
  decision: string;
  reason: string;
  roundId: string;
  experimentId: string;
};

export type RunView = {
  runId: string;
  engine?: "legacy" | "formal";
  workflowRunId?: string;
  plan: Plan;
  status: "running" | "completed" | "failed" | "blocked" | "stopped";
  stopping?: boolean;
  stage: "plan" | "propose" | "challenge" | "allocate" | "execute" | "review" | "decide" | "done";
  rounds?: RoundView[];
  modelCalls?: number;
  modelLimit?: number;
  trials: Observation[];
  review: string;
  decision: string;
  reason: string;
  projectId: string;
  roundId: string;
  experimentId: string;
  revision: number;
  createdAt: string;
};

type RunList = { runs: RunView[] };

function researchPath(teamId: string) {
  return `/api/teams/${encodeURIComponent(teamId)}/autonomous-research`;
}

function post<T>(path: string, body: object) {
  return fetchJson<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export function listAutonomousResearchRuns(teamId: string, signal?: AbortSignal) {
  return fetchJson<RunList>(`${researchPath(teamId)}/runs`, { signal });
}

export function previewAutonomousResearch(teamId: string, mission: Mission) {
  return post<Plan>(`${researchPath(teamId)}/preview`, mission);
}

export function startAutonomousResearch(
  teamId: string,
  body: { mission: Mission; planHash: string; requestId: string },
) {
  return post<RunView>(`${researchPath(teamId)}/runs`, body);
}

export function resumeAutonomousResearch(teamId: string, runId: string, revision: number) {
  return post<RunView>(`${researchPath(teamId)}/runs/${encodeURIComponent(runId)}/resume`, {
    revision,
  });
}

export function stopAutonomousResearch(teamId: string, runId: string, revision: number) {
  return post<RunView>(`${researchPath(teamId)}/runs/${encodeURIComponent(runId)}/stop`, {
    revision,
  });
}
