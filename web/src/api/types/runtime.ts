import type { RuntimeTaskCard } from "../runtimeTasks";
import type { DomainAvailability, FileContent, FileTreeNode, ModeAvailability, ProjectionEditContract, ProjectionSourceRef, SourceAuthorityRef } from "./shared";
import type { ResetExecuteResponse, ResetPreviewResponse, ResetSummary } from "./config";

export type LauncherCurrentInstanceIdentity = {
  schemaVersion: number;
  currentId: string;
  currentShortName: string;
  currentWorkbenchTitle: string;
  currentLauncherTitle: string;
};

export type LogRoot = {
  id: string;
  path: string;
  exists: boolean;
  summary: {
    health: string;
    fileCount: number;
    directoryCount: number;
    sizeBytes: number;
    lastModifiedAt: string;
    latestPath: string;
    userGuide: string;
    agentGuide: string;
  };
};

export type LogDiagnostics = {
  severity: "error" | "warning" | "info" | string;
  lineCount: number;
  nonEmptyLineCount: number;
  errorCount: number;
  warningCount: number;
  ignoredSignalCount?: number;
  firstSignalLine: number | null;
  firstSignalPreview: string;
  lastSignalLine: number | null;
  lastSignalPreview: string;
  structuredEventCount: number;
  topEventTypes: Array<{
    type: string;
    count: number;
  }>;
  userSummary: string;
  agentHint: string;
  suggestedNextStep: string;
};

export type HealthDiagnostics = {
  status: "ok" | "warning" | "blocked" | string;
  summary: string;
  counts: {
    ok: number;
    warning: number;
    blocked: number;
  };
  findings: HealthFinding[];
  quickActions: HealthQuickAction[];
  sessionHelpers: SessionHelper[];
  logHelpers: LogHelper[];
};

export type HealthFindingEvidence = {
  label: string;
  value: string;
};

export type HealthFinding = {
  id: string;
  severity: "blocked" | "warning" | "info" | string;
  source: "session" | "logs" | "reset" | string;
  helperId: string;
  title: string;
  summary: string;
  evidence: HealthFindingEvidence[];
  recommendedAction: string;
  route: string;
  resetItemId: string;
  protected: boolean;
};

export type HealthQuickAction = {
  id: string;
  title: string;
  description: string;
  route: string;
  source: string;
  severity: "blocked" | "warning" | "info" | string;
  findingId: string;
  resetItemId: string;
  protected: boolean;
};

export type SessionHelper = {
  id: string;
  title: string;
  description: string;
  status: "ok" | "warning" | "blocked" | string;
  statusLabel: string;
  sessionCount: number;
  busyCount: number;
  failedCount: number;
  staleCount: number;
  activeSessionId: string;
  activeTitle: string;
  currentPhase: string;
  updatedAt: string;
  latestSignal: string;
  recommendedAction: string;
  route: string;
  protected: boolean;
  protectedReason: string;
  findingIds: string[];
  primaryFindingId: string;
};

export type LogHelper = {
  id: string;
  title: string;
  description: string;
  rootPath: string;
  exists: boolean;
  status: "ok" | "warning" | "blocked" | string;
  statusLabel: string;
  fileCount: number;
  directoryCount: number;
  sizeBytes: number;
  lastModifiedAt: string;
  latestPath: string;
  latestSignal: string;
  userGuide: string;
  agentGuide: string;
  recommendedAction: string;
  route: string;
  resetItemId: string;
  protected: boolean;
  protectedReason: string;
  findingIds: string[];
  primaryFindingId: string;
};

export type RuntimeSceneListItem = {
  runtimeSceneId: string;
  directoryName: string;
  title: string;
  displayName: string;
  packageIndex: RuntimeScenePackageIndex;
  startedAt: string;
  endedAt: string;
  status: string;
  result: string;
  stopReason: string;
  trigger: string;
  sessionMode: string;
  backendStatus: string;
  frontendStatus: string;
  browserStatus: string;
  eventCount: number;
  rawLogCount: number;
  conversationCount: number;
  agentLogCount: number;
  artifactCount: number;
  eventLogCount: number;
  researchLogCount: number;
  errorCount: number;
  warningCount: number;
  diagnosisSummary?: RuntimeSceneDiagnosisSummary;
};

export type RuntimeSceneEvent = {
  runtimeSceneId: string;
  component: string;
  phase: string;
  eventCode: string;
  level: string;
  message: string;
  timestamp: string;
  seq: number;
  outcome: string;
  fields: Record<string, unknown>;
  rawRefs: Array<{
    path: string;
    tail_lines?: number;
  }>;
};

export type RuntimeSceneRawFile = {
  path: string;
  label: string;
  size: number;
  language: string;
  updatedAt?: string;
};

export type RuntimeScenePackageSummary = {
  schemaVersion: number;
  eventCount: number;
  lifecycleEventCount: number;
  rawLogCount: number;
  conversationLogCount: number;
  agentLogCount: number;
  artifactCount: number;
  eventLogCount: number;
  researchLogCount: number;
  errorCount: number;
  warningCount: number;
};

export type RuntimeSceneIssueSignal = {
  severity: "error" | "warning" | "info" | string;
  timestamp: string;
  component: string;
  phase: string;
  eventCode: string;
  message: string;
  rawRefs: Array<{
    path: string;
    tail_lines?: number;
  }>;
};

export type RuntimeSceneIssueCluster = {
  schemaVersion: number;
  severity: "error" | "warning" | "info" | string;
  component: string;
  phase: string;
  eventCode: string;
  label: string;
  repeatCount: number;
  firstTimestamp: string;
  lastTimestamp: string;
  representativeSignal?: RuntimeSceneIssueSignal & Record<string, unknown>;
  rawRefs: Array<{
    path: string;
    tail_lines?: number;
  }>;
  identity?: Record<string, string>;
};

export type RuntimeSceneWorkRunItem = {
  runKind: string;
  runId: string;
  snapshotCount: number;
  latestAt: string;
  latestStatus: string;
  latestPhase: string;
  activeRunId: string;
  runtimeStatus: string;
  snapshotPath: string;
  statusCounts: Record<string, number>;
};

export type RuntimeSceneWorkRunSummary = {
  schemaVersion: number;
  eventsPath: string;
  workRunEventCount: number;
  snapshotEventCount: number;
  runCount: number;
  activeRunCount: number;
  highFrequencyRunCount: number;
  latestRuns: RuntimeSceneWorkRunItem[];
  activeRuns: RuntimeSceneWorkRunItem[];
  highFrequencyRuns: RuntimeSceneWorkRunItem[];
};

export type RuntimeScenePackageDiagnosis = {
  schemaVersion: number;
  severity: "error" | "warning" | "info" | string;
  userSummary: string;
  agentNextStep: string;
  issueState?: {
    schemaVersion: number;
    severity: "error" | "warning" | "info" | string;
    activeErrorCount: number;
    activeWarningCount: number;
    policySignalCount?: number;
    historicalErrorCount: number;
    historicalWarningCount: number;
    activeClusterCount?: number;
    policyClusterCount?: number;
    historicalClusterCount?: number;
    controlSignalCount: number;
    activeClusters?: RuntimeSceneIssueCluster[];
    policyClusters?: RuntimeSceneIssueCluster[];
    historicalClusters?: RuntimeSceneIssueCluster[];
    firstActiveCluster?: RuntimeSceneIssueCluster | null;
    firstPolicyCluster?: RuntimeSceneIssueCluster | null;
    firstHistoricalCluster?: RuntimeSceneIssueCluster | null;
  };
  firstSignal: RuntimeSceneIssueSignal | null;
  startupTrace?: {
    schemaVersion: number;
    summary: string;
    missingStepIds: string[];
    steps: Array<{
      id: string;
      label: string;
      status: "recorded" | "missing" | string;
      timestamp: string;
      eventCode: string;
      message: string;
      evidencePath: string;
    }>;
  };
  workRunSummary?: RuntimeSceneWorkRunSummary;
  recommendedOrder: string[];
  evidencePaths?: string[];
  keyEntries: Array<{
    path: string;
    label: string;
    reason: string;
  }>;
};

export type RuntimeScenePackageIndex = {
  schemaVersion: number;
  packageId: string;
  displayName: string;
  indexKey: string;
  sortableTimestamp: string;
  startedAt: string;
  startedAtLocal: string;
  startedDate: string;
  startedTime: string;
  endedAt: string;
  durationSeconds: number | null;
  searchText: string;
  tags: string[];
  summaryRef: string;
};

export type RuntimeSceneDiagnosisSummary = {
  status: string;
  severity: "error" | "warning" | "info" | string;
  primaryIssue: string;
  needsAction: boolean;
  activeClusterCount: number;
  activeErrorCount: number;
  activeWarningCount: number;
  policyClusterCount: number;
  policySignalCount: number;
  historicalClusterCount: number;
  historicalErrorCount: number;
  historicalWarningCount: number;
  controlSignalCount: number;
};

export type RuntimeSceneDetail = {
  runtimeSceneId: string;
  directoryName: string;
  displayName: string;
  packageIndex: RuntimeScenePackageIndex;
  manifestPath: string;
  manifest: Record<string, unknown>;
  startedAt: string;
  endedAt: string;
  status: string;
  result: string;
  stopReason: string;
  trigger: string;
  sessionMode: string;
  host: string;
  port: number;
  url: string;
  frontend: Record<string, unknown>;
  backend: Record<string, unknown>;
  browser: Record<string, unknown>;
  supervisor: Record<string, unknown>;
  timeline: RuntimeSceneEvent[];
  lifecycle: RuntimeSceneEvent[];
  rawFiles: RuntimeSceneRawFile[];
  conversationLogs: RuntimeSceneRawFile[];
  agentLogs: RuntimeSceneRawFile[];
  artifacts: RuntimeSceneRawFile[];
  eventLogs: RuntimeSceneRawFile[];
  researchLogs: RuntimeSceneRawFile[];
  packageSummary: RuntimeScenePackageSummary;
  packageDiagnosis: RuntimeScenePackageDiagnosis;
  diagnosisSummary?: RuntimeSceneDiagnosisSummary;
};

export type RuntimeSceneDeleteResponse = {
  requestedCount: number;
  deletedCount: number;
  missingCount: number;
  deletedSceneIds: string[];
  missingSceneIds: string[];
  summary: string;
};

export type GitStatusFile = {
  path: string;
  status: string;
  statusLabel: string;
  staged: boolean;
  unstaged: boolean;
  untracked: boolean;
  deleted: boolean;
  oldPath: string;
};

export type GitStatusSummary = {
  available: boolean;
  error: string;
  branch: string;
  headRev: string;
  headRevShort: string;
  upstream: {
    name: string;
    remote: string;
    ahead: number;
    behind: number;
    hasUpstream: boolean;
  };
  snapshotId: string;
  createdAt: string;
  dirty: boolean;
  requiresAttention: boolean;
  statusLevel: "clean" | "dirty" | "local_commits" | "worktree_commits" | "behind" | "diverged" | "unavailable";
  summary: string;
  counts: {
    total: number;
    staged: number;
    unstaged: number;
    untracked: number;
    deleted: number;
  };
  localCommits: {
    available: boolean;
    error: string;
    total: number;
    commits: GitCommitSummary[];
    truncated: boolean;
  };
  worktrees: {
    available: boolean;
    error: string;
    total: number;
    external: number;
    withCommits: number;
    items: Array<{
      path: string;
      branch: string;
      branchRef: string;
      headRev: string;
      headRevShort: string;
      isMain: boolean;
      isCurrent: boolean;
      aheadMain: number;
      behindMain: number;
      hasCommits: boolean;
    }>;
    truncated: boolean;
  };
  files: GitStatusFile[];
  totalFiles: number;
  truncated: boolean;
};

export type GitCommitSummary = {
  sha: string;
  shortSha: string;
  author: string;
  authoredAt: string;
  subject: string;
};

export type GitCommitsResponse = {
  available: boolean;
  error: string;
  commits: GitCommitSummary[];
};

export type GitFileDiff = {
  available: boolean;
  error: string;
  path: string;
  status: string;
  statusLabel: string;
  summary: string;
  diff: string;
  content: string;
  language: string;
  truncated: boolean;
  binary: boolean;
};

export type GitObjectDetail = GitFileDiff & {
  kind: "commit" | "branch" | "worktree" | string;
  ref: string;
  meta: Record<string, unknown>;
};

export type GitCommitMessageResponse = {
  message: string;
  modelId: string;
  prompt: string;
  files: string[];
  diffSummary: string;
};

export type GitCommitResponse = {
  committed: boolean;
  commitSha: string;
  shortSha: string;
  summary: string;
  files: string[];
};

export type LogTreeResponse = {
  root: LogRoot;
  nodes: FileTreeNode[];
};

export type LogFileContent = FileContent & {
  rootId: string;
  rootPath: string;
  relativePath: string;
  diagnostics: LogDiagnostics;
};

export type LogDeleteResponse = {
  rootId: string;
  rootPath: string;
  deletedPaths: string[];
  missingPaths: string[];
  deletedCount: number;
};

export type WorkRunSnapshot = {
  runId: string;
  runKind: "chat_turn" | "self_evolution_run" | "supervised_evolution_run" | string;
  status: string;
  leases: string[];
  sessionId?: string;
  track?: string;
  currentPhase?: string;
  summary?: string;
  startedAt?: string;
  updatedAt?: string;
  finishedAt?: string;
  [key: string]: unknown;
};

export type WorkRunSummary = {
  active: {
    formal_review: WorkRunSnapshot | null;
    chat_turn: WorkRunSnapshot | null;
    chat_room_round: WorkRunSnapshot | null;
    self_evolution_run: WorkRunSnapshot | null;
    self_evolution_autonomous_loop: WorkRunSnapshot | null;
    supervised_evolution_run: WorkRunSnapshot | null;
    supervised_worktree_evolution_run: WorkRunSnapshot | null;
  };
  activeItems?: {
    formal_review?: WorkRunSnapshot[];
    chat_turn?: WorkRunSnapshot[];
    chat_room_round?: WorkRunSnapshot[];
    self_evolution_run?: WorkRunSnapshot[];
    self_evolution_autonomous_loop?: WorkRunSnapshot[];
    supervised_evolution_run?: WorkRunSnapshot[];
    supervised_worktree_evolution_run?: WorkRunSnapshot[];
    [key: string]: WorkRunSnapshot[] | undefined;
  };
  latest: {
    formal_review: WorkRunSnapshot | null;
    chat_turn: WorkRunSnapshot | null;
    chat_room_round: WorkRunSnapshot | null;
    self_evolution_run: WorkRunSnapshot | null;
    self_evolution_autonomous_loop: WorkRunSnapshot | null;
    supervised_evolution_run: WorkRunSnapshot | null;
    supervised_worktree_evolution_run: WorkRunSnapshot | null;
  };
};

export type RuntimeLifecycleProofComponent = {
  id: string;
  label: string;
  state: "verified" | "missing" | "closing" | "failed" | "unknown" | "running" | string;
  ok: boolean;
  requiredForOpen: boolean;
  requiredForClosed: boolean;
  detail: string;
  pid: number;
  verifiedAt: string;
};

export type RuntimeLifecycleProof = {
  overallState: "ready" | "starting" | "closing" | "closed" | "partial" | "failed" | string;
  overallLabel: string;
  summary: string;
  verifiedAt: string;
  desiredState: string;
  observedState: string;
  phase: string;
  browserManaged: boolean;
  projectRootMatches: boolean;
  components: RuntimeLifecycleProofComponent[];
  activeWorkRuns: {
    count: number;
    kinds: string[];
    items: Array<{
      kind: string;
      runId: string;
      status: string;
    }>;
  };
  residualProcesses: {
    count: number;
    items: Array<{
      pid: number;
      parentPid: number;
      kind: string;
      name: string;
      commandLine: string;
      cwd: string;
      port: number;
    }>;
  };
};

export type WindowProvider = "none" | "edge_app" | "electron";

export type CodeFreshnessVerdict =
  | "current"
  | "backend_behind"
  | "frontend_behind"
  | "backend_and_frontend_behind"
  | "unknown";

/** Minimal action that makes the running workbench match the disk again. */
export type CodeFreshnessRequiredAction =
  | "none"
  | "reload_page"
  | "restart_backend"
  | "reload_assistant_host"
  | "replace_shell";

/** Workbench observation of the resident personal-assistant host (desktop
 * only). The backend may return more fields; extra fields are ignored. */
export type CodeFreshnessAssistantHostPanel = {
  available: boolean;
  reason: "host_not_running" | "fingerprint_unreadable" | "running_head_missing" | "packaged_or_other_source" | "covered_by_desktop_shell" | null;
  stale: boolean;
  runningHead: string | null;
  currentHead: string;
  sourceRoot: string | null;
  pid: number | null;
  startedAt: string | null;
  observedAt: string;
  changedPathCounts: { backend: number; assistant_host: number };
};

export type CodeFreshnessLayerState = {
  current: boolean;
  action: CodeFreshnessRequiredAction;
};

export type CodeFreshness = {
  schemaVersion: number;
  verdict: CodeFreshnessVerdict;
  backend: {
    available: boolean;
    behind: boolean;
    behindCount: number | null;
    reason: string;
    /** True when the running process cannot pick the change up without a restart. */
    restartRequired?: boolean;
    /** Doc/test/version-only touches per backend watch path bucket. */
    changedPathCounts?: {
      python: number;
      web: number;
      desktop: number;
      docsAndTests: number;
      config: number;
      other: number;
    } | null;
    /** How the restart decision was classified; "unavailable" pre-layer. */
    pathClassification?: string;
    source?: string;
    running: {
      head: string;
      branch: string;
      startedAt: string;
    } | null;
    disk: {
      head: string;
      branch: string;
    } | null;
  };
  frontend: {
    available: boolean;
    stale: boolean;
    reason: string;
    builtFromCommit: string;
    frontendTree: string;
    /** Layered payload additions; absent on older backends. */
    buildKey?: string;
    servingBuildKey?: string;
    servingRelease?: string;
    activeRelease?: string;
  };
  desktopShell?: {
    available?: boolean;
    current?: boolean;
    stale?: boolean;
    action?: CodeFreshnessRequiredAction;
  };
  /** Desktop-only layer; absent on backends before the assistant-host layer. */
  assistantHost?: CodeFreshnessAssistantHostPanel;
  /** Layered verdict; missing entirely on backends older than the layer split. */
  layers?: {
    frontend: CodeFreshnessLayerState;
    backend: CodeFreshnessLayerState;
    desktopShell: CodeFreshnessLayerState;
    assistantHost?: CodeFreshnessLayerState;
  };
  /** Minimal action across shell > backend > frontend; absent on older backends. */
  requiredAction?: CodeFreshnessRequiredAction;
};

/** POST /api/runtime/frontend/switch response. */
export type FrontendSwitchResponse = {
  status: "switched" | "already_current" | "restart_required" | "unavailable" | string;
  reason?: string;
  servingRelease?: string;
  activeRelease?: string;
  /** False on switched when the fingerprint rewrite failed best-effort. */
  fingerprintPersisted?: boolean;
  switchedFrom?: string;
};

export type RuntimeSummary = {
  status: string;
  mode: string;
  model: string;
  profile: string;
  modelSource?: string;
  profileSource?: string;
  modelId?: string;
  modelAgentId?: string;
  defaultRoute: string;
  intakeMode: string;
  modeAvailability: ModeAvailability;
  domainAvailability: DomainAvailability;
  agentName: string;
  userName: string;
  userProfile?: {
    displayName: string;
    bio: string;
    preferences: string[];
    avatarPreset: string;
    avatarImageUrl: string;
  };
  agentStatusLine: string;
  sessionTitle: string;
  taskSummary: string;
  currentPhase: string;
  sessionState: string;
  sessionStateLine: string;
  sessionNeedsResponse: boolean;
  sessionToolName: string;
  sessionUpdatedAt: string;
  mentalState: {
    mood: string;
    feeling: string;
    whisper: string;
    summary: string;
    cognitiveState: string;
    confidence: number;
    sampleSize: number;
    interventionCount: number;
    updatedAt: string;
    source: string;
  };
  contextUsage: { used: number; limit: number };
  contextCompression: {
    enabled: boolean;
    source?: "runtime_state" | string;
    policyMode?: "inherit" | "custom" | string;
    policySource?: "global" | "agent_custom" | string;
    policyAgentId?: string;
    scope?: "runtime_prompt_estimate" | string;
    tokenBasis?: "current_context_tokens" | string;
    limitBasis?: "effective_token_limit" | string;
    currentTokens: number;
    effectiveTokenLimit: number;
    contextWindowLimit: number;
    usageRatio: number;
    currentLevel: string;
    compressionCount: number;
    lastCompression: null | {
      level: string;
      reason: string;
      triggerSource: "manual" | "auto" | "provider_limit" | string;
      beforeTokens: number;
      afterTokens: number;
      savedTokens: number;
      iteration: number;
      summaryWritten: boolean;
      timestamp: string;
    };
    strategy: {
      levels: Array<{
        level: string;
        thresholdRatio: number;
        thresholdTokens: number;
        keepAiMessages: number;
        summaryMaxChars: number;
      }>;
      preserveErrors: boolean;
      errorProtectionKeywords: string[];
      summaryStorage: string;
      algorithm: string;
    };
    updatedAt: string;
  };
  activeTools: string[];
  changedFilesCount: number;
  recentAction: string;
  runtimeManager: {
    running: boolean;
    runtimeState: string;
    managerPid: number;
    stateVersion: number;
  };
  workbench: {
    desiredState: string;
    observedState: string;
    phase: string;
    backendPid: number;
    browserWindowPid: number;
    windowManaged: boolean;
    windowProvider: WindowProvider;
    windowId: number;
    rendererProcessId: number;
    windowProfileDir: string;
    backendAlive: boolean;
    backendHealthy: boolean;
    backendObserved: boolean;
    backendPort: number;
    backendPortListening: boolean;
    backendPortOwnerPid: number;
    backendPortOwnerTrusted: boolean;
    backendPortConflict: boolean;
    browserWindowAlive: boolean;
    browserManaged: boolean;
    backendMissing: boolean;
    frontendOrphaned: boolean;
    lifecycleConsistency: string;
    url: string;
    lastReason: string;
    statusLine: string;
    failureMessage: string;
  };
  workRuns: WorkRunSummary;
  runtimeTasks?: { running?: RuntimeTaskCard[] };
  lifecycleProof: RuntimeLifecycleProof;
};

export type BackendHealth = {
  status: string;
  /** Product VERSION captured when the serving app was created. */
  runningVersion?: string;
  /** Process identity changes only when the backend is actually replaced. */
  pid?: number;
  /** Existing health contract: feature requests can wait without occupying HTTP connections. */
  routesReady?: boolean;
  /** Readiness of the shell-facing route surface after a restart. */
  shellReady?: boolean;
  /** Release this process pinned at startup; empty when nothing was published. */
  servingRelease?: string;
  /** Active pointer on disk; differs from servingRelease until a restart. */
  activeRelease?: string;
  /** A newer release is published but this process still serves the older one. */
  releaseStale?: boolean;
  /** "release" | "legacy-dist" | "missing" - how the served tree was chosen. */
  servingSource?: string;
  /** Why the served tree fell back; empty when a published release is served. */
  servingFallbackReason?: string;
  /** Backend process start, so a page can prove which process answered it. */
  backendStartedAt?: string;
};

export type RuntimeControlResponse = {
  accepted: boolean;
  mode: string;
  commandId?: string;
  queued?: boolean;
  pendingRestart?: boolean;
  activeWorkCount?: number;
  activeWorkRuns?: Array<{
    kind?: string;
    runId?: string;
    sessionId?: string;
    status?: string;
  }>;
  message: string;
  chatTurns: Array<{
    sessionId: string;
    runId: string;
    status: string;
    error?: string;
  }>;
  evolutionRuns: Array<{
    kind: string;
    runId: string;
    status: string;
    error?: string;
  }>;
};

export type RuntimeControlBlockedDetail = {
  code?: string;
  message?: string;
  activeWorkRuns?: Array<{
    kind?: string;
    runId?: string;
    sessionId?: string;
    status?: string;
  }>;
};

export type ShutdownResponse = RuntimeControlResponse;

export type RuntimeRestartResponse = RuntimeControlResponse;

export type LauncherOperation = "start" | "stop" | "restart" | "force-stop";

export type RuntimeLifecycleCancelOperation = "restart" | "stop" | "close" | "shutdown";

export type RuntimeLifecycleCancelRequest = {
  commandId?: string;
  operation?: RuntimeLifecycleCancelOperation | "";
  source?: string;
};

export type RuntimeLifecycleCancelResponse = {
  cancelled: boolean;
  status: "cancelled" | "not_found" | "already_active" | "invalid_request" | string;
  commandId: string;
  operation: RuntimeLifecycleCancelOperation | "";
  message: string;
  stateVersion?: number;
};

export type WorkbenchWindowMode = "fullscreen" | "windowed";

export type WorkbenchWindowModeSetting = {
  mode: WorkbenchWindowMode;
  effectiveMode: WorkbenchWindowMode;
  envOverride: WorkbenchWindowMode | "";
  configPath: string;
  configHash: string;
  restartRequired: boolean;
  options: Array<{
    mode: WorkbenchWindowMode;
    label: {
      zh: string;
      en: string;
    };
    detail: {
      zh: string;
      en: string;
    };
  }>;
};

export type WorkbenchWindowModeUpdateRequest = {
  mode: WorkbenchWindowMode;
  baseHash: string;
};

export type LauncherDeveloperModeSetting = {
  schemaVersion: number;
  enabled: boolean;
  defaulted: boolean;
  updatedAt: string;
  updatedBy: string;
  controller: "launcher" | string;
  scope?: "global" | string;
  mode?: "ephemeral_sandbox" | string;
  configPath: string;
  configHash: string;
  sandbox?: {
    sandboxId: string;
    root: string;
    statePath: string;
    active: boolean;
    createdAt: string;
    persistedAcrossRestarts: boolean;
    clearOnDisable: boolean;
    clearOnReset: boolean;
  };
  policy: {
    settingsPageMutable: boolean;
    requiresLauncher: boolean;
    requiresPreview: boolean;
    requiresPlanHash: boolean;
    requiresConfirm: boolean;
    defaultWhenMissing: boolean;
    scope?: "global" | string;
    noTrace?: boolean;
    readsFormalState?: boolean;
    writesSandboxedState?: boolean;
    logsDiagnosticRecords?: boolean;
    debugRecordKind?: string;
    debugRetention?: string;
    sandboxSurvivesRestart?: boolean;
  };
};

export type LauncherDeveloperModeUpdateRequest = {
  enabled: boolean;
  baseHash: string;
};

export type LauncherDeveloperModeUpdateResponse = {
  ok: boolean;
  setting: LauncherDeveloperModeSetting;
  message: string;
  /** Paths that could not be removed when disabling/clearing the sandbox (Windows file locks). */
  failures?: Array<{ path: string; error: string }>;
};

export type LauncherDeveloperCleanupAction = "quick_clean" | "db_compact" | "worktree_cleanup";

export type LauncherDeveloperNoiseItem = {
  id: string;
  label: string;
  path: string;
  exists: boolean;
  sizeBytes: number;
  targetCount: number;
  skippedCount?: number;
  action: LauncherDeveloperCleanupAction | "manual_review" | string;
  protected: boolean;
  reason: string;
};

export type LauncherDeveloperNoiseOverview = {
  schemaVersion: number;
  developerMode: LauncherDeveloperModeSetting;
  projectRoot: string;
  items: LauncherDeveloperNoiseItem[];
  updatedAt: string;
};

export type LauncherDeveloperCleanupTarget = {
  path: string;
  relativePath: string;
  kind: "file" | "directory" | "missing" | string;
  operation: string;
  sizeBytes: number;
  mtimeNs: number;
  branch?: string;
  head?: string;
  dbStats?: Record<string, unknown>;
  beforeSizeBytes?: number;
  afterSizeBytes?: number;
};

export type LauncherDeveloperCleanupPlan = {
  schemaVersion: number;
  planId: string;
  planHash: string;
  action: LauncherDeveloperCleanupAction;
  createdAt: string;
  expiresAt: string;
  projectRoot: string;
  targetCount: number;
  estimatedBytes: number;
  targets: LauncherDeveloperCleanupTarget[];
  skipped: Array<Record<string, string>>;
  requiresConfirm: boolean;
  applyContract: {
    requiresDeveloperMode: boolean;
    requiresPlanId: boolean;
    requiresPlanHash: boolean;
    requiresConfirm: boolean;
  };
};

export type LauncherDeveloperCleanupPreviewResponse = {
  ok: boolean;
  mode: "preview" | string;
  developerMode: LauncherDeveloperModeSetting;
  plan: LauncherDeveloperCleanupPlan;
  message: string;
};

export type LauncherDeveloperCleanupApplyRequest = {
  action: LauncherDeveloperCleanupAction;
  planId: string;
  planHash: string;
  confirm: boolean;
};

export type LauncherDeveloperCleanupApplyResponse = {
  ok: boolean;
  mode: "apply" | string;
  developerMode: LauncherDeveloperModeSetting;
  planId: string;
  planHash: string;
  action: LauncherDeveloperCleanupAction;
  applied: LauncherDeveloperCleanupTarget[];
  /** Targets that failed to be cleaned; present when the apply partially failed. */
  failed?: LauncherDeveloperCleanupTarget[];
  reclaimedBytes: number;
  message: string;
};

export type LauncherMaintenanceProfileId = "custom" | "clean_start" | "factory_runtime";

export type LauncherMaintenanceSummary = ResetSummary & {
  executionOwner: "launcher" | string;
  profiles: Array<{
    id: LauncherMaintenanceProfileId | string;
    label: string;
    description: string;
    itemIds: string[];
  }>;
  applyContract: {
    requiresLauncher: boolean;
    requiresPlanId: boolean;
    requiresPlanHash: boolean;
    requiresProfileId: boolean;
    requiresConfirm: boolean;
    blocksActiveWork: boolean;
    retiredWebApi: boolean;
  };
};

export type LauncherMaintenancePreviewRequest = {
  profileId: LauncherMaintenanceProfileId | string;
  itemIds?: string[];
};

export type LauncherMaintenancePlan = {
  schemaVersion: number;
  planId: string;
  planHash: string;
  profileId: LauncherMaintenanceProfileId | string;
  createdAt: string;
  expiresAt: string;
  projectRoot: string;
  selectedItemIds: string[];
  targetCount: number;
  estimatedBytes: number;
  requiresConfirm: boolean;
  blocksActiveWork: boolean;
  preview: ResetPreviewResponse;
};

export type LauncherMaintenancePreviewResponse = {
  ok: boolean;
  mode: "preview" | string;
  plan: LauncherMaintenancePlan;
  preview: ResetPreviewResponse;
  message: string;
};

export type LauncherMaintenanceApplyRequest = {
  planId: string;
  planHash: string;
  profileId: LauncherMaintenanceProfileId | string;
  confirm: boolean;
};

export type LauncherMaintenanceApplyResponse = {
  ok: boolean;
  mode: "apply" | string;
  planId: string;
  planHash: string;
  profileId: LauncherMaintenanceProfileId | string;
  result: ResetExecuteResponse;
  frontendInvalidation: {
    clearChatWorkspace: boolean;
    clearSessionUrl: boolean;
    invalidate: string[];
  };
  message: string;
};

export type LauncherStartupSettings = {
  launcher?: {
    controlPort: number;
    effectiveControlPort: number;
    controlPortEnvOverride: number;
  };
  runtime: {
    profile: string;
    preflightDoctor: boolean;
    requireVenv: boolean;
    profileOptions: string[];
  };
  workbench: {
    backendPort: number;
    frontendPort: number;
    effectiveBackendPort: number;
    effectiveFrontendPort: number;
    backendPortEnvOverride: number;
    frontendPortEnvOverride: number;
    windowMode: WorkbenchWindowMode;
    effectiveWindowMode: WorkbenchWindowMode;
    windowModeEnvOverride: WorkbenchWindowMode | "";
    windowModeOptions: WorkbenchWindowModeSetting["options"];
  };
  interface: {
    language: "zh" | "en" | string;
    languageOptions: Array<"zh" | "en" | string>;
  };
  configPath: string;
  configHash: string;
  restartRequired: boolean;
};

export type LauncherComponentState = {
  id: "backend" | "frontend" | "browser" | string;
  ok: boolean;
  state: string;
  requiredForRunning: boolean;
  pid: number;
  detail: string;
};

export type LauncherRequestAudit = {
  operation?: string;
  trigger?: string;
  endpoint?: string;
  method?: string;
  clientHost?: string;
  refererPath?: string;
  originHost?: string;
  userAgent?: string;
};

export type LauncherProjectBundleState = {
  schemaVersion: number;
  id: string;
  mode: "bundled" | string;
  desiredState: string;
  observedState: string;
  phase: string;
  overallState: string;
  lifecycleConsistency?: string;
  statusLine: string;
  url: string;
  lastReason: string;
  failureMessage: string;
  lastOperation: {
    reason: string;
    source: string;
    transitionAt: string;
    requestAudit?: LauncherRequestAudit;
  };
  components: LauncherComponentState[];
  backend: {
    pid: number;
    alive: boolean;
    healthy: boolean;
    port: number;
    portListening: boolean;
    portOwnerPid: number;
    portConflict: boolean;
  };
  frontend: {
    mode: "bundled_static_dist" | string;
    distReady: boolean;
    orphaned: boolean;
  };
  browser: {
    managed: boolean;
    windowPid: number;
    alive: boolean;
  };
};

export type LauncherStatus = {
  /** Serving facts only. Older launchers may omit them and resolution can fail. */
  frontend?: {
    source: string;
    fallbackReason: string;
    release?: string;
    dist?: string;
    publishedAt?: number | null;
    legacyDistUsed?: boolean;
  };
  launcher: {
    mode: string;
    phase: string;
    stableControlPlane: boolean;
    controlPlane: {
      independent: boolean;
      adapter: string;
      nextPhase: string;
      url?: string;
      port?: number;
      pid?: number;
    };
    message: string;
  };
  projectBundle: LauncherProjectBundleState;
  runtimeManager: RuntimeSummary["runtimeManager"];
  lifecycleProof: RuntimeLifecycleProof;
  settings?: {
    startup?: LauncherStartupSettings;
    workbenchWindow?: WorkbenchWindowModeSetting;
    developerMode?: LauncherDeveloperModeSetting;
  };
  controlPlaneEvidence?: Record<string, unknown>;
  guardianAdapter?: Record<string, unknown>;
  restartQueue?: Record<string, unknown>;
  overallState?: string;
  observedState?: string;
  phase?: string;
  lifecycleConsistency?: string;
  failureMessage?: string;
  lastErrorMessage?: string;
  lastErrorScope?: string;
  lastErrorAt?: string;
  stateVersion?: string;
};

export type LauncherControlResponse = RuntimeControlResponse & {
  launcherMode: string;
  operation: LauncherOperation;
  instanceId?: string;
  port?: number;
  controlPort?: number;
  url?: string;
  shellStale?: boolean;
  /** Electron lifecycle outcome such as `restart_queued`. Absent on a settled restart. */
  code?: string;
};

export type LauncherBuild = {
  kind: "packaged" | "unpackaged";
  id: string;
  electronTree: string;
  sourceCommit?: string;
  builtAt?: string;
};

export type LauncherFreshness = {
  current: boolean | null;
  label: string;
  runningShort?: string;
  headShort?: string;
  headCommit?: string;
  diskHeadShort?: string;
  diskHeadCommit?: string;
  desktopKind?: LauncherBuild["kind"];
  runningBuild?: LauncherBuild | null;
  availableBuild?: LauncherBuild | null;
  availableBuildState?: "ready" | "not_built" | "unknown";
  shellStale?: boolean;
  shellReason?: string;
  updateAvailable?: boolean;
  activeWorkState?: "idle" | "active" | "unknown" | "unobservable";
  activeWorkCount?: number;
  activeWorkKey?: string;
  researchUnavailable?: boolean;
  activeWorkGroups?: { conversations: number; collections: number; formal: number; evolution: number; research?: number };
  activeWorkScopes?: { workbench: number | null; branches: number | null; assistant: number | null };
  releaseNotes?: {
    runningVersion?: string;
    availableVersion?: string;
    /** Backward-compatible preview: the first five changes. */
    changes: string[];
    /** Total number of added changes represented by this release note set. */
    changeCount?: number;
    /** Complete bounded change list for expanding the preview. */
    fullChanges?: string[];
  };
  updateInProgress?: boolean;
  updatePhase?: "checking" | "preparing" | "desktop" | "frontend" | "package" | "saving" | "replacing";
  updateStartedAt?: number;
  refreshError?: string;
};

export type WorkbenchWindowModeUpdateResponse = {
  ok: boolean;
  mode: WorkbenchWindowMode;
  setting: WorkbenchWindowModeSetting;
  message: string;
};

export type LauncherStartupSettingsUpdateResponse = {
  ok: boolean;
  setting: LauncherStartupSettings;
  message: string;
};

export type KernelTask = {
  taskId: string;
  creatorEventId: string;
  idempotencyKey: string;
  goal: string;
  assignedAgentIds: string[];
  status: string;
  workRunId: string;
  outcomeId: string;
  evidenceRefs: Array<Record<string, unknown>>;
  createdAt: string;
  updatedAt: string;
  [key: string]: unknown;
};

export type KernelEvent = {
  eventId: string;
  sender: Record<string, unknown>;
  senderAgentId: string;
  recipients: string[];
  status: string;
  correlationId: string;
  causationId: string;
  idempotencyKey: string;
  semanticPayload: {
    semanticType: string;
    payload: Record<string, unknown>;
  };
  deliveryPolicy: {
    wakeTarget: boolean;
  };
  metadata: Record<string, unknown>;
  createdAt: string;
  updatedAt: string;
  [key: string]: unknown;
};

export type KernelExecution = {
  workRunId: string;
  taskId: string;
  agentId: string;
  status: string;
  startedAt: string;
  endedAt: string;
  evidenceRefs: Array<Record<string, unknown>>;
  deliveryRefs: Array<Record<string, unknown>>;
  createdAt: string;
  updatedAt: string;
  [key: string]: unknown;
};

export type KernelDelivery = {
  targetAgentId: string;
  status: string;
  inboxMessageId: string;
  targetSessionId: string;
  reason: string;
  wake: {
    wakeRequested: boolean;
    wakeStatus: string;
    messageId: string;
    targetAgentId: string;
    targetSessionId: string;
    turnId: string;
    reason: string;
  };
};

export type KernelOutcome = {
  outcomeId: string;
  taskId: string;
  workRunId: string;
  agentId: string;
  status: string;
  visibleReply: string;
  resultSummary: string;
  proposalRefs: string[];
  evidenceRefs: Array<Record<string, unknown>>;
  deliveries: KernelDelivery[];
  createdAt: string;
  [key: string]: unknown;
};

export type KernelProposal = {
  proposalId: string;
  sourceOutcomeId: string;
  proposalType: string;
  status: string;
  summary: string;
  createdAt: string;
  metadata: Record<string, unknown>;
};

export type KernelTimelineRef = {
  kind: string;
  id: string;
  [key: string]: string;
};

export type KernelTimelineItem = {
  kind: string;
  status: string;
  at: string;
  summary: string;
  refs: KernelTimelineRef[];
  targetAgentId?: string;
  inboxMessageId?: string;
  wakeStatus?: string;
};

export type KernelTaskListPayload = {
  tasks: KernelTask[];
  limit: number;
  status: string;
  updatedAt: string;
};

export type KernelTaskTimelinePayload = {
  taskId: string;
  task: KernelTask;
  event: KernelEvent;
  execution: KernelExecution;
  outcome: KernelOutcome;
  deliveries: KernelDelivery[];
  proposals: KernelProposal[];
  runtimeEvidenceRefs: Array<Record<string, string>>;
  projectionRefs: ProjectionSourceRef[];
  timeline: KernelTimelineItem[];
  readModel: {
    projection: boolean;
    factAuthority: boolean;
    truthSource: string;
    sourceRef?: SourceAuthorityRef;
    projectionEdit?: ProjectionEditContract;
    generatedAt: string;
  };
};
