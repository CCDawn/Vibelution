import { fetchJson } from "./client";

export type CompetitionScope = { teamId: string; researchProjectId: string };
export type Competition = CompetitionScope & {
  campaignId: string; snapshotId: string; localScoring: boolean;
  snapshot: { slug: string; url: string; deadline?: string | null; numAllowedNow?: number | null; userHasEntered?: boolean | null; observedAt?: string };
  latest: { score: number; accepted: number; missing: number } | null;
};
export type ResearchAction = "start" | "start_team" | "start_code" | "start_evolution" | "pause" | "resume" | "stop";
export type NativeReceipt = {
  taskId: string; agentId: string; sessionId: string; turnId: string; modelId: string;
  round: number; status: string; role?: keyof CouncilAnswers;
  inputTokens?: number; outputTokens?: number; usageKnown?: boolean;
};
export type Trial = {
  nativeReceipt?:NativeReceipt; verificationRunId?:string;
  round: number; jobId: string | null; codeSha256: string; score?: number | null;
  before: number; delta?: number; targetDelta?: number; changedCount?: number; failure?: string;
  officialFeedback?: { ref: number; publicScore: string; guidance: string };
  promotionBlocked?: boolean;
  outcome?: "gain" | "flat" | "loss" | "failed"; cpuNs?: number | null;
  decision: {
    question: string; observation: string; alternatives: string[]; mechanism: string;
    change: string; reason: string; prediction: string; falsifier: string;
    nextIfWin: string; nextIfLoss: string; validation: string;
  };
};
type CouncilProposal = { route: string; hypothesis: string; falsifier: string };
export type CouncilAnswers = {
  method?: CouncilProposal;
  engineer?: CouncilProposal;
  critic?: { counterexample: string; challenge: "A" | "B"; test: string };
  reviewer?: { verdict: "A" | "B" | "both" | "neither"; reason: string; test: string };
  lead?: { choice: "A" | "B" | "stop"; reason: string; nextIfWin: string; nextIfLoss: string };
};
export type CouncilResult = {
  score: number | null;
  delta: number | null;
  outcome: string;
  failure?: string | null;
  verificationRunId?: string | null;
  jobId?: string | null;
};
type CouncilProgram = {
  source: string;
  sha256: string;
  targets: number[];
  parent?: string;
};
export type CouncilChoice = "A" | "B";
export type CouncilCandidate = Partial<CouncilResult> & {
  status: "queued" | "running" | "verified" | "failed" | "rejected";
  diagnostic?: string | null;
  changed?: number[];
};
export type CouncilLibraryEntry = CouncilProgram & {
  runId: string;
  round: number;
  choice: CouncilChoice;
  route: string;
  score: number | null;
  outcome: string;
  diagnostic: string | null;
  delta: number | null;
};
export type CouncilRound = {
  round: number;
  answers: CouncilAnswers;
  programs?: Partial<Record<"method" | "engineer", CouncilProgram>>;
  diagnostics?: { role: string; message: string }[];
  route?: string;
  fixedRoute?: string;
  lesson?: string;
  adaptive?: CouncilResult;
  fixed?: CouncilResult;
  candidates?: Partial<Record<CouncilChoice, CouncilCandidate>>;
  winner?: CouncilChoice;
  strategy?: { method: string; engineer: string };
};
export type CouncilMetrics = {
  trials: number;
  repeats: number;
  validHypotheses: number;
  verified: number;
  gain: number;
  cpuSeconds: number;
  gainPerCpuSecond: number | null;
};
export type CouncilState = {
  mode?: "code";
  evolution?: true;
  library?: CouncilLibraryEntry[];
  startScore?: number;
  phase: string;
  rounds: CouncilRound[];
  metrics: { adaptive: CouncilMetrics; fixed: CouncilMetrics };
};
export type ResearchState = {
  council?: CouncilState;
  runId?: string;
  leadModel?:string; leadBlocker?:string; nativeDecision?:NativeReceipt|null;
  nativeReceipts?:NativeReceipt[]; provider?:string;
  status: "idle" | "running" | "paused" | "completed" | "blocked" | "stopped";
  revision: number; reason?: string; thinking: boolean;
  history: Trial[]; pending: Trial | null; best?: {score: number; csvSha256: string; jobId: string | null};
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

export type Filing = {
  intentId: string; snapshotId: string; csvSha256: string; localScore: number;
  status: "prepared" | "sending" | "revoked" | "unknown" | "pending" | "failed" | "rejected" | "scored" | "mismatch";
  source: "official"; publicScore?: string; ref: number | null; remainingBefore: number; expiresAt: number;
  comparison?: string; absoluteDifference?: string;
};
export type Simulation = {
  source: "simulation"; metric: string; publicScore: string; rows: number; next: string; csvSha256: string;
};
export function readSubmissions({teamId, researchProjectId, campaignId}: Competition) {
  const path = root + "/" + encodeURIComponent(campaignId) + "/submissions";
  return fetchJson<{configured:boolean; records:Filing[]}>(path + "?" + new URLSearchParams({teamId,researchProjectId}));
}
export type FilingAction =
  | { action: "simulate"; csvSha256?: string }
  | { action: "prepare"; csvSha256: string; intentId: string }
  | { action: "confirm" | "revoke" | "reconcile"; record: Filing };
export function filingCommand(item: Competition, intent: FilingAction) {
  const {teamId, researchProjectId, campaignId} = item;
  const target = "record" in intent ? intent.record : intent;
  const path = root + "/" + encodeURIComponent(campaignId) + "/submissions/" + intent.action;
  return post<Filing | Simulation>(path, {
    teamId, researchProjectId, snapshotId: "record" in intent ? intent.record.snapshotId : item.snapshotId,
    csvSha256: target.csvSha256, intentId: "intentId" in target ? target.intentId : undefined,
  });
}

export type BrowserMode = "existing" | "competition" | "guest";
export type ServerBrowserAction = "inspect" | "rules" | "data" | "takeover" | "probe";
export type ServerBrowserReport = {
  slug: string;
  profile: "unavailable" | "ready" | "running";
  page: "unknown" | "login" | "competition" | "ambiguous" | "opening";
  api: "missing" | "unchecked" | "unknown" | "match" | "mismatch";
  entered: boolean | null;
};
export type SantaReplay = {
  source: "browser-file" | "kaggle-api"; rows: number; practice: number; score: number;
  evaluator: string; hashes: Record<string, string>;
};
const serverBrowser = "/api/kaggle/server-browser";
export function serverBrowserAction(action: ServerBrowserAction, url: string, account: string, mode: BrowserMode) {
  return post<ServerBrowserReport>(serverBrowser, { action, url, mode, account: action === "probe" ? account : "" });
}
export function downloadServerSanta(account: string) {
  return post<SantaReplay>(serverBrowser + "/santa/download", { account });
}
export function replayBrowserSanta(file: File) {
  return fetchJson<SantaReplay>(serverBrowser + "/santa/replay", {
    method: "POST", headers: { "Content-Type": "application/zip" }, body: file,
  });
}
export function watchSantaZip(previous: string | null) {
  return post<{version:string; replay:SantaReplay | null}>(serverBrowser + "/santa/watch", { previous });
}

export const kaggleTeamId = "kaggle-research";
export type KaggleProject = { researchProjectId:string; campaignId:string; slug:string; name:string };
export const listKaggleProjects = (options?: { signal?: AbortSignal }) =>
  fetchJson<KaggleProject[]>("/api/kaggle/projects", options?.signal ? { signal: options.signal } : undefined);
export const resolveKaggleProject = (url:string) => post<Competition>("/api/kaggle/projects", { url });

export type SantaDataAction = "import_existing" | "wait_for_download" | "cancel";
export type SantaData = {
  status:"idle"|"checking"|"waiting"|"verified"|"cancelled"|"expired"|"failed";
  reason:string|null; deadlineAt:string|null; updatedAt:string|null;
  dataset:null|{rows:number;practice:number;sampleScore:number;verifiedAt:string;archiveSha256:string;contract:string|null};
};
export function readSantaData({teamId,researchProjectId,campaignId}:Competition) {
  return fetchJson<SantaData>(root+"/"+encodeURIComponent(campaignId)+"/santa-data?"+new URLSearchParams({teamId,researchProjectId}));
}
export function santaDataCommand({teamId,researchProjectId,campaignId,snapshotId}:Competition,action:SantaDataAction) {
  return post<SantaData>(root+"/"+encodeURIComponent(campaignId)+"/santa-data",{teamId,researchProjectId,snapshotId,action});
}

export type SantaRoleModels = Record<string, import("./types/genericTeamWorkflow").RoleModel>;
export type SantaResearchAction = "start_proxy" | "start_dataset" | "stop";
export type SantaResearch = {
  status: "idle" | "running" | "stopping" | "stopped" | "completed" | "failed";
  runId: string | null;
  source: "proxy" | "dataset" | null;
  model: string;
  tokens?: number;
  elapsedSeconds?: number;
  importedReference?: boolean;
  publicSteps?: number | null;
  blindRows?: number;
  formalBest?: number | null;
  nextDatasetPolicy?: { lead: string; solver: "cpp" | "python" | "builtin"; blindRows: number } | null;
  datasetPolicyInvalid?: boolean;
  proxyHistory?: Array<{ name: string; steps: number; improved: number; worse: number }>;
  phase: string;
  round: number;
  roundLimit: number;
  calls: number;
  callLimit: number;
  rows: number;
  baseline: number | null;
  best: number | null;
  bronze: number;
  bronzeAt: string;
  reason: string | null;
  submissionEligible: false;
  agents: Array<{ role: string; status: string; note: string; modelId?: string; escalationReason?: string }>;
  rounds: Array<{
    round: number;
    a: number | null;
    b: number | null;
    best: number;
    improved: number;
    overlap: number;
    plans: string[];
    stepsSaved?: number | null;
    verdict?: string;
    choice?: string;
    decision?: string;
  }>;
};

export function readSantaResearch(
  { teamId, researchProjectId, campaignId }: Pick<Competition, "teamId" | "researchProjectId" | "campaignId">,
  signal?: AbortSignal,
) {
  const path = root + "/" + encodeURIComponent(campaignId) + "/santa-research?" + new URLSearchParams({ teamId, researchProjectId });
  return signal ? fetchJson<SantaResearch>(path, { signal }) : fetchJson<SantaResearch>(path);
}

export function santaResearchCommand(
  { teamId, researchProjectId, campaignId, snapshotId }: Competition,
  action: SantaResearchAction,
  runId: string | null,
  roleModels?: SantaRoleModels,
) {
  const path = root + "/" + encodeURIComponent(campaignId) + "/santa-research";
  return post<SantaResearch>(path, { teamId, researchProjectId, snapshotId, action, runId, ...(roleModels && action !== "stop" ? { roleModels } : {}) });
}

export type PuzzleLayout = {
  side: number | null;
  covered: number;
  poses: [number, number, number][];
};
export type PuzzlePair = {
  puzzle: number;
  focus: number;
  gap: number;
  adaptive: PuzzleLayout;
  fixed: PuzzleLayout;
};
export function readPuzzlePair(item: Competition, runId: string, round: number, puzzle: number) {
  const { teamId, researchProjectId, snapshotId, campaignId } = item;
  const params = new URLSearchParams({
    teamId, researchProjectId, runId, snapshotId, roundNumber: String(round), puzzle: String(puzzle),
  });
  return fetchJson<PuzzlePair>(root + "/" + encodeURIComponent(campaignId) + "/research/layout?" + params);
}

// Monitoring must not construct the control endpoint's job queue.
export type MonitorReceipt = Pick<NativeReceipt, "role" | "round" | "status">;
export type SquaresObservation = Pick<ResearchState, "runId" | "status" | "reason" | "baseline"> & {
  updatedAt?: string;
  best?: { score: number };
  council?: Pick<CouncilState, "phase" | "rounds" | "evolution">;
  nativeReceipts?: MonitorReceipt[];
  nativeDecision?: MonitorReceipt | null;
  history: Array<Pick<Trial, "round" | "score" | "outcome"> & { decision: Partial<Trial["decision"]> }>;
  pending?: { round: number; decision: Partial<Trial["decision"]> } | null;
  stopDecision?: Partial<Trial["decision"]>;
};

export function readSquaresObservation(scope: CompetitionScope & { campaignId: string }, signal: AbortSignal) {
  const { teamId, researchProjectId, campaignId } = scope;
  const params = new URLSearchParams({ teamId, researchProjectId });
  return fetchJson<SquaresObservation>(root + "/" + encodeURIComponent(campaignId) + "/research/monitor?" + params, { signal });
}
