import { fetchJson, isFetchJsonHttpError } from "./client";

export type LedgerActor = {
  stage: "proposed" | "approved" | "executed" | "submitted" | "reviewed" | "decided";
  actorId: string;
  role: string;
  at: string;
};

export type TeamResearchLedgerExperiment = {
  actors?: LedgerActor[];
  reviewVerdict?: "passed" | "rejected" | null;
  decision?: "accepted" | "rejected" | null;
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

type HandoffRound = Pick<TeamResearchLedgerRound, "roundId" | "title" | "status">;
export type TeamResearchHandoff = Omit<ResearchAutomation, "roundId" | "nextRoundId" | "stage"> & {
  stage: ResearchAutomation["stage"] | "unbound";
  current: HandoffRound | null;
  next: (HandoffRound & { objective: string }) | null;
  experiments: TeamResearchLedgerExperiment[];
  package: { available: boolean; entries: number; logs: number; checkpoints: number; references: number };
  warnings: string[];
  truncated: boolean;
};

export function getTeamResearchHandoff(teamId: string, options?: { signal?: AbortSignal }) {
  return fetchJson<TeamResearchHandoff>(
    `/api/teams/${encodeURIComponent(teamId)}/research-r3/handoff`,
    { signal: options?.signal },
  );
}

export type TeamRoundPackageExperimentMode = "training" | "evaluation";
export type TeamRoundPackageEntryKind =
  | "config"
  | "code"
  | "data"
  | "log"
  | "metrics"
  | "checkpoint"
  | "receipt";
export type TeamRoundPackageEntryStorage = "local" | "reference";

export type TeamRoundPackageEntry = {
  kind: TeamRoundPackageEntryKind;
  name: string;
  sha256: string;
  bytes: number | null;
  storage: TeamRoundPackageEntryStorage;
};

export type TeamRoundPackageExperiment = {
  experimentId: string;
  mode: TeamRoundPackageExperimentMode;
  entries: TeamRoundPackageEntry[];
};

export type TeamRoundPackageResponse = {
  teamId: string;
  roundId: string;
  experiments: TeamRoundPackageExperiment[];
};

export type TeamResearchHistoryEvidenceLevel =
  | "indexed"
  | "located"
  | "documented"
  | "mention"
  | "missing";

export type TeamResearchHistoryRecord = {
  number: number;
  title: string;
  summary: string;
  level: TeamResearchHistoryEvidenceLevel;
  source: string;
  roundIds: string[];
  runs: number;
  files: number;
  checkpoints: number;
  logs: number;
};

export type TeamResearchHistoryFile = {
  name: string;
  kind: string;
  bytes: number;
};

export type TeamResearchHistoryRun = {
  name: string;
  files: TeamResearchHistoryFile[];
};

export type TeamResearchHistoryResponse = {
  teamId: string;
  records: TeamResearchHistoryRecord[];
};

export type TeamResearchHistoryRunsResponse = {
  teamId: string;
  number: number;
  runs: TeamResearchHistoryRun[];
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

export function teamRoundPackageEndpoint(teamId: string, roundId: string): string {
  return `/api/teams/${encodeURIComponent(teamId)}/research-r3/rounds/${encodeURIComponent(roundId)}/package`;
}

export function getTeamResearchRoundPackage(
  teamId: string,
  roundId: string,
  options?: { signal?: AbortSignal },
): Promise<TeamRoundPackageResponse> {
  return fetchJson<TeamRoundPackageResponse>(
    teamRoundPackageEndpoint(teamId, roundId),
    { signal: options?.signal },
  );
}

export function isTeamRoundPackageNotFoundError(error: unknown): boolean {
  return isFetchJsonHttpError(error) && error.status === 404;
}

export function getTeamResearchHistory(
  teamId: string,
  options?: { signal?: AbortSignal },
): Promise<TeamResearchHistoryResponse> {
  return fetchJson<TeamResearchHistoryResponse>(
    `/api/teams/${encodeURIComponent(teamId)}/research-r3/history`,
    { signal: options?.signal },
  );
}

export function getTeamResearchHistoryRuns(
  teamId: string,
  number: number,
  options?: { signal?: AbortSignal },
): Promise<TeamResearchHistoryRunsResponse> {
  return fetchJson<TeamResearchHistoryRunsResponse>(
    `/api/teams/${encodeURIComponent(teamId)}/research-r3/history/${number}`,
    { signal: options?.signal },
  );
}
