import { CLIENT_START_BLOCK_REFRESH_REQUIRED, type LauncherBranchInstance } from "../api/launcher";

export const BRANCH_INSTANCE_PAGE_SIZE = 8;

/**
 * Content-width switching for the branch list. The desktop table keeps a
 * fixed-width state/git/actions/selection track; the fill branch column needs
 * enough leftover room to stay readable instead of colliding with status.
 */
export const BRANCH_INSTANCE_TABLE_STATE_WIDTH = 176;
export const BRANCH_INSTANCE_TABLE_GIT_WIDTH = 116;
export const BRANCH_INSTANCE_TABLE_ACTIONS_WIDTH = 320;
export const BRANCH_INSTANCE_TABLE_SELECT_WIDTH = 36;
export const BRANCH_INSTANCE_TABLE_BRANCH_READABLE_WIDTH = 240;

export type BranchInstanceTableColumnLayout = {
  selectable?: boolean;
  git?: boolean;
};

export function branchInstanceTableRequiredWidth(columns: BranchInstanceTableColumnLayout = {}): number {
  return BRANCH_INSTANCE_TABLE_BRANCH_READABLE_WIDTH
    + BRANCH_INSTANCE_TABLE_STATE_WIDTH
    + BRANCH_INSTANCE_TABLE_ACTIONS_WIDTH
    + (columns.git ? BRANCH_INSTANCE_TABLE_GIT_WIDTH : 0)
    + (columns.selectable ? BRANCH_INSTANCE_TABLE_SELECT_WIDTH : 0);
}

export type BranchInstanceListLayout = "table" | "list";

/**
 * Pick the branch presentation from the measured host content width.
 * Unknown/zero widths (SSR, test DOMs, hidden panes) keep the table so the
 * controls stay mounted until a real measurement arrives; the layout effect
 * measures the host before paint in a browser.
 */
export function resolveBranchInstanceListLayout(
  contentWidth: number | null | undefined,
  requiredWidth: number = branchInstanceTableRequiredWidth({ selectable: true, git: true }),
): BranchInstanceListLayout {
  if (typeof contentWidth !== "number" || !Number.isFinite(contentWidth) || contentWidth <= 0) {
    return "table";
  }
  if (!Number.isFinite(requiredWidth) || requiredWidth <= 0) {
    return "list";
  }
  return contentWidth >= requiredWidth ? "table" : "list";
}

export const CLEANUP_RISK_LABELS_ZH: Record<string, string> = {
  discard_dirty: "将丢弃未提交改动",
  stop_then_remove: "将先停止再拆除运行中的实例",
  delete_unmerged: "将删除尚未合入 main 的本地提交",
};

export const CLEANUP_RISK_LABELS_EN: Record<string, string> = {
  discard_dirty: "Uncommitted changes will be discarded",
  stop_then_remove: "The running instance will be stopped, then removed",
  delete_unmerged: "Local commits not merged into main will be deleted",
};

export function isCleanupEligible(item: LauncherBranchInstance): boolean {
  if (item.cleanupEligible === false) {
    return false;
  }
  if (item.cleanupEligible === true) {
    return true;
  }
  return item.kind !== "main" && !item.current && item.branch !== "main" && item.id !== "main";
}

/**
 * True when the backend never scanned this worktree's dirty state (a
 * pool-external registration: PA flow, external dev lane). Such rows must be
 * shown as an unknown state — never clean, never dirty — and stay out of the
 * dirty filter.
 */
export function isDirtyUnknown(item: LauncherBranchInstance): boolean {
  return item.dirtyUnknown === true;
}

export function deriveCleanupRisks(item: LauncherBranchInstance): string[] {
  const risks: string[] = [];
  if (item.dirty && !isDirtyUnknown(item)) {
    risks.push("discard_dirty");
  }
  if (item.alive) {
    risks.push("stop_then_remove");
  }
  const hasLocalCommits = Boolean(String(item.head || "").trim() || String(item.branch || "").trim());
  if (hasLocalCommits && item.mergedToMain === false && item.kind !== "retired") {
    risks.push("delete_unmerged");
  }
  return risks;
}

export function inferCleanupRisks(item: LauncherBranchInstance): string[] {
  if (item.cleanupRisks && item.cleanupRisks.length > 0) {
    return item.cleanupRisks;
  }
  return deriveCleanupRisks(item);
}

export function cleanupRiskLabels(item: LauncherBranchInstance, isZh: boolean): string[] {
  const labels = isZh ? CLEANUP_RISK_LABELS_ZH : CLEANUP_RISK_LABELS_EN;
  return inferCleanupRisks(item).map((code) => labels[code] || code);
}

export type InstanceRuntimeState = "building" | "starting" | "running" | "partial" | "stopping" | "restarting" | "failed" | "stopped";

/**
 * Lifecycle states where a build/start/stop/restart command is still in
 * flight. The spellings are shared by the payload lifecycleState enum
 * (closed/building/…/error) and the UI InstanceRuntimeState enum
 * (…/failed/stopped), so one set serves both. Every "is this row mid-flight?"
 * check must read this set — do not re-list states at the call site.
 * Pinned by LauncherBranchInstanceContract.test.ts against the cross-port
 * fixture launcherInstanceContract.cases.json.
 */
export const IN_FLIGHT_LIFECYCLE_STATES: ReadonlySet<string> = new Set([
  "building",
  "starting",
  "stopping",
  "restarting",
]);

/**
 * Payload lifecycle states that still carry (or are transitioning) live
 * runtime — the full payload enum minus the two terminals closed/error.
 * Feeds force-stop tiering.
 */
export const LIVE_LIFECYCLE_STATES: ReadonlySet<string> = new Set([
  "running",
  "partial",
  ...IN_FLIGHT_LIFECYCLE_STATES,
]);

/**
 * Web runtime states whose dead rows are dismissable failed leftovers: stop/
 * force-stop may retire them without the usual operability gate (the dead
 * failed row must stay stoppable to clear its registry entry). Spelled in the
 * web runtime lexicon — the payload's failure word "error" is mapped to
 * "failed" by instanceRuntimeState before this set is consulted. Pinned
 * against desktop/electron/src/lifecycle/__fixtures__/
 * launcherInstanceContract.cases.json (dismissableFailedLeftover.web).
 */
export const DISMISSABLE_FAILED_LEFTOVER_STATES: ReadonlySet<string> = new Set([
  "failed",
  "partial",
]);

export type InstancePendingOperation = {
  instanceId: string;
  instanceIds?: string[];
  operation: "start" | "stop" | "restart";
  baselineLifecycleState?: LauncherBranchInstance["runtime"]["lifecycleState"];
};

export type PendingLifecycleIntent = {
  instanceId: string;
  operation: "start" | "stop" | "restart";
  localRevision: number;
  requestId: string;
  baselineLifecycleState?: LauncherBranchInstance["runtime"]["lifecycleState"];
};

export type LifecycleIntentTable = Record<string, PendingLifecycleIntent>;

export type LifecyclePendingInput = InstancePendingOperation | LifecycleIntentTable;

export function toPendingBranchOperation(input: {
  instanceId: string;
  instanceIds?: string[];
  operation: "start" | "stop" | "restart" | "force-stop";
  baselineLifecycleState?: LauncherBranchInstance["runtime"]["lifecycleState"];
}): InstancePendingOperation {
  return {
    instanceId: input.instanceId,
    instanceIds: input.instanceIds && input.instanceIds.length > 0 ? input.instanceIds : undefined,
    operation: input.operation === "force-stop" ? "stop" : input.operation,
    baselineLifecycleState: input.baselineLifecycleState,
  };
}

export type LifecycleIntentRejectReason = "duplicate" | "blocked";

export type LifecycleRequestOutcome =
  | { accepted: true }
  | { accepted: false; reason: LifecycleIntentRejectReason };

export function isLifecycleIntentTable(
  pending?: LifecyclePendingInput,
): pending is LifecycleIntentTable {
  return Boolean(pending) && !("operation" in (pending as InstancePendingOperation));
}

export function hasActiveLifecyclePending(pending?: LifecyclePendingInput): boolean {
  if (!pending) {
    return false;
  }
  if (isLifecycleIntentTable(pending)) {
    return Object.keys(pending).length > 0;
  }
  return Boolean(pending.instanceId || pending.instanceIds?.length);
}

/** Double-click guard may stay only while this row is actually in a lifecycle transition. */
export function shouldHoldOpenClickGuard(state: InstanceRuntimeState): boolean {
  return IN_FLIGHT_LIFECYCLE_STATES.has(state);
}

export function lifecycleIntentRejectMessage(
  reason: LifecycleIntentRejectReason,
  isZh: boolean,
  operation: "start" | "stop" | "restart" = "start",
): string {
  if (reason === "duplicate") {
    if (operation === "stop") {
      return isZh ? "停止已在进行中" : "Stop is already in progress";
    }
    return isZh ? "启动已在进行中" : "Start is already in progress";
  }
  return isZh ? "请等当前操作结束后再启动" : "Wait for the current operation to finish before starting";
}

export function pendingIntentToOperation(intent: PendingLifecycleIntent): InstancePendingOperation {
  return {
    instanceId: intent.instanceId,
    operation: intent.operation,
    baselineLifecycleState: intent.baselineLifecycleState,
  };
}

export function resolveItemPending(
  item: LauncherBranchInstance,
  pending?: LifecyclePendingInput,
): InstancePendingOperation | undefined {
  if (!pending) {
    return undefined;
  }
  if (isLifecycleIntentTable(pending)) {
    const intent = pending[item.id];
    return intent ? pendingIntentToOperation(intent) : undefined;
  }
  return pendingAppliesTo(item, pending) ? pending : undefined;
}

export function acceptLifecycleIntent(
  table: LifecycleIntentTable,
  input: {
    instanceId: string;
    operation: PendingLifecycleIntent["operation"];
    requestId: string;
    baselineLifecycleState?: PendingLifecycleIntent["baselineLifecycleState"];
  },
): {
  accepted: boolean;
  table: LifecycleIntentTable;
  intent?: PendingLifecycleIntent;
  reason?: "duplicate" | "blocked";
} {
  const current = table[input.instanceId];
  if (current && current.operation === input.operation) {
    return { accepted: false, table, reason: "duplicate" };
  }
  if (current && input.operation !== "stop") {
    return { accepted: false, table, reason: "blocked" };
  }
  const intent: PendingLifecycleIntent = {
    instanceId: input.instanceId,
    operation: input.operation,
    requestId: input.requestId,
    localRevision: (current?.localRevision ?? 0) + 1,
    baselineLifecycleState: input.baselineLifecycleState,
  };
  return {
    accepted: true,
    table: { ...table, [input.instanceId]: intent },
    intent,
  };
}

export function summarizeLifecycleFeedback(message: string, limit = 180): string {
  const line = message.split(/\r?\n/).map((part) => part.trim()).find(Boolean) || "";
  if (line.length <= limit) {
    return line;
  }
  return `${line.slice(0, Math.max(1, limit - 1))}…`;
}

export function shouldApplyLifecycleMutationFeedback(
  table: LifecycleIntentTable,
  input: {
    instanceId?: string;
    instanceIds?: string[];
    requestId?: string;
    localRevision?: number;
  },
): boolean {
  if (!input.requestId || input.localRevision == null) {
    return false;
  }
  const ids = input.instanceIds && input.instanceIds.length > 0
    ? input.instanceIds
    : input.instanceId
      ? [input.instanceId]
      : [];
  if (ids.length === 0) {
    return false;
  }
  return ids.every((id) => {
    const current = table[id];
    return Boolean(
      current
      && current.requestId === input.requestId
      && current.localRevision === input.localRevision,
    );
  });
}

export function settleLifecycleIntentTable(
  table: LifecycleIntentTable,
  items: readonly LauncherBranchInstance[],
): LifecycleIntentTable {
  const next: LifecycleIntentTable = {};
  for (const [id, intent] of Object.entries(table)) {
    const pending = pendingIntentToOperation(intent);
    if (resolveActivePendingOperation(pending, items)) {
      next[id] = intent;
    }
  }
  const currentKeys = Object.keys(table);
  const nextKeys = Object.keys(next);
  if (
    currentKeys.length === nextKeys.length
    && currentKeys.every((key) => next[key] === table[key])
  ) {
    return table;
  }
  return next;
}

export type BranchInstanceGroups = {
  running: LauncherBranchInstance[];
  attention: LauncherBranchInstance[];
  startable: LauncherBranchInstance[];
  maintenance: LauncherBranchInstance[];
};

export type InstanceListFilters = {
  dirty?: boolean;
  unmerged?: boolean;
};

export function overlayCleanupMergeStatus(
  items: readonly LauncherBranchInstance[],
  flags?: readonly { id: string; mergedToMain?: boolean }[] | null,
): LauncherBranchInstance[] {
  if (!flags?.length) {
    return [...items];
  }
  const byId = new Map(flags.map((flag) => [flag.id, flag.mergedToMain]));
  return items.map((item) => {
    if (!byId.has(item.id)) {
      return item;
    }
    const next = { ...item, mergedToMain: Boolean(byId.get(item.id)) };
    return { ...next, cleanupRisks: deriveCleanupRisks(next) };
  });
}

export function overlayCleanupMetadata(
  items: readonly LauncherBranchInstance[],
  annotated?: readonly LauncherBranchInstance[] | null,
): LauncherBranchInstance[] {
  if (!annotated?.length) {
    return [...items];
  }
  const byId = new Map(annotated.map((item) => [item.id, item]));
  return items.map((item) => {
    const extra = byId.get(item.id);
    if (!extra) {
      return item;
    }
    return {
      ...item,
      mergedToMain: extra.mergedToMain,
      cleanupEligible: extra.cleanupEligible,
      cleanupRisks: extra.cleanupRisks,
    };
  });
}

export function instanceWindowOpen(item: LauncherBranchInstance): boolean {
  return Boolean(item.runtime.window.open);
}

export type WorkbenchOpenAction = "start" | "open" | "switch" | "recover" | "retry";

export function workbenchOpenAction(
  item: LauncherBranchInstance,
  state: InstanceRuntimeState,
): WorkbenchOpenAction {
  const windowOpen = instanceWindowOpen(item);
  if (state === "failed" && !windowOpen) {
    return "retry";
  }

  // The flat item.alive field may include the workbench window. Decide from
  // the backend's own health evidence so an orphaned window cannot look healthy.
  const backend = item.runtime.backend;
  const backendHealthy = backend.alive && backend.healthy && backend.listening;
  if (windowOpen) {
    return backendHealthy ? "switch" : "recover";
  }
  return backendHealthy ? "open" : "start";
}

export function instanceHasLiveRuntime(item: LauncherBranchInstance): boolean {
  const backend = item.runtime.backend;
  return Boolean(backend.alive || backend.listening || instanceWindowOpen(item));
}

function pendingAppliesTo(item: LauncherBranchInstance, pending?: InstancePendingOperation): boolean {
  if (!pending) {
    return false;
  }
  if (pending.instanceIds && pending.instanceIds.length > 0) {
    return pending.instanceIds.includes(item.id);
  }
  return pending.instanceId === item.id;
}

/**
 * Terminal payload states that prove a start/restart command has landed.
 * building/starting/stopping/restarting are intermediates: the cached
 * branch-instances snapshot re-reports them transiently — and can flash a
 * stale closed row right after the Electron build gate clears — while the
 * command is still in flight, so they must never settle the optimistic
 * intent. ("error" is the payload term for the UI's failed state.)
 */
const LIFECYCLE_TERMINAL_EVIDENCE_STATES: ReadonlySet<LauncherBranchInstance["runtime"]["lifecycleState"]> = new Set([
  "running",
  "partial",
  "error",
]);

export function pendingLifecycleReflected(
  item: LauncherBranchInstance,
  pending: InstancePendingOperation,
): boolean {
  const state = item.runtime.lifecycleState;
  if (pending.operation === "start" || pending.operation === "restart") {
    // Settle a start/restart intent on terminal evidence only. The old
    // "state !== closed" rule dropped the optimistic intent on the first
    // transient building/starting payload — or on a stale closed snapshot
    // between the Electron build gate clearing and the store refresh
    // landing — so the row flashed 已停止 while the command was still in
    // flight. A start may additionally settle on live backend/window
    // signals; for a restart those are intermediate (the previous runtime
    // is still up during the stop half), so only payload states settle it.
    if (LIFECYCLE_TERMINAL_EVIDENCE_STATES.has(state)) {
      return true;
    }
    return pending.operation === "start" && instanceHasLiveRuntime(item);
  }
  if (pending.operation === "stop") {
    // Stop keeps its existing reflected semantics: any state change away
    // from a recorded baseline, or an observed closed/stopping/error row.
    if (pending.baselineLifecycleState) {
      return state !== pending.baselineLifecycleState;
    }
    return state === "closed" || state === "stopping" || state === "error";
  }
  return state === "restarting" || state === "starting" || state === "error";
}

export function resolveActivePendingOperation(
  pending: InstancePendingOperation | undefined,
  items: readonly LauncherBranchInstance[],
): InstancePendingOperation | undefined {
  if (!pending) {
    return undefined;
  }
  const ids = pending.instanceIds && pending.instanceIds.length > 0
    ? pending.instanceIds
    : [pending.instanceId];
  const remaining = ids.filter((id) => {
    const item = items.find((candidate) => candidate.id === id);
    return !item || !pendingLifecycleReflected(item, pending);
  });
  if (remaining.length === 0) {
    return undefined;
  }
  return {
    instanceId: remaining[0],
    instanceIds: remaining.length > 1 ? remaining : undefined,
    operation: pending.operation,
    baselineLifecycleState: pending.baselineLifecycleState,
  };
}

export function instanceRuntimeState(
  item: LauncherBranchInstance,
  pending?: LifecyclePendingInput,
): InstanceRuntimeState {
  // The frontend build gate blocks the start/restart IPC for the whole build,
  // so a pending intent stays active for minutes while the payload already
  // reports the truth. The optimistic starting/restarting label must not
  // swallow that building window: payload building wins over any intent.
  // Stop needs no special case — the gate clears its marker in a finally and
  // the row settles with the stop intent once the build window is gone.
  if (item.runtime.lifecycleState === "building") {
    return "building";
  }
  const active = resolveItemPending(item, pending);
  if (active) {
    if (active.operation === "stop") {
      return "stopping";
    }
    return active.operation === "restart" ? "restarting" : "starting";
  }
  const states: Record<LauncherBranchInstance["runtime"]["lifecycleState"], InstanceRuntimeState> = {
    closed: "stopped",
    building: "building",
    starting: "starting",
    running: "running",
    stopping: "stopping",
    restarting: "restarting",
    partial: "partial",
    error: "failed",
  };
  return states[item.runtime.lifecycleState];
}

export function instanceRuntimeStateLabel(state: InstanceRuntimeState, isZh: boolean): string {
  if (isZh) {
    return {
      building: "构建中",
      starting: "正在启动",
      running: "正常运行",
      partial: "部分运行",
      stopping: "停止中",
      restarting: "重启中",
      failed: "需要处理",
      stopped: "已停止",
    }[state];
  }
  return {
    building: "Building",
    starting: "Starting",
    running: "Running",
    partial: "Partially running",
    stopping: "Stopping",
    restarting: "Restarting",
    failed: "Needs attention",
    stopped: "Stopped",
  }[state];
}

export function instanceVisibleStatusLabel(
  item: { kind?: string | null },
  state: InstanceRuntimeState,
  isZh: boolean,
): string {
  if (item.kind === "retired") {
    return isZh ? "已退役" : "Retired";
  }
  return instanceRuntimeStateLabel(state, isZh);
}

const buildSeenByInstance = new Map<string, true>();

export function resetInstanceProgressForTests(): void {
  buildSeenByInstance.clear();
}

function sawFrontendBuild(instanceId: string, state: InstanceRuntimeState): boolean {
  const id = String(instanceId || "");
  const seen = buildSeenByInstance.has(id);
  if (state === "building") {
    if (id) {
      buildSeenByInstance.set(id, true);
    }
    return true;
  }
  if (state !== "starting" && state !== "restarting") {
    buildSeenByInstance.delete(id);
  }
  return seen;
}

/**
 * One start moves forward. The click lands before the build gate reports, so
 * that gap stays on 构建中 instead of flashing 正在启动. After the gate has
 * been seen, the following start/restart does not return to 正在启动.
 */
export function instanceProgressLabel(
  item: { id?: string | null; kind?: string | null; runtime?: { lifecycleState?: string | null } | null },
  state: InstanceRuntimeState,
  isZh: boolean,
): string {
  const sawBuild = sawFrontendBuild(String(item.id || ""), state);
  const payload = String(item.runtime?.lifecycleState || "");
  const beforeReportedStart = (state === "starting" || state === "restarting")
    && payload !== "starting"
    && payload !== "restarting";
  if (state === "building" || beforeReportedStart) {
    return instanceVisibleStatusLabel(item, "building", isZh);
  }
  if (sawBuild && (state === "starting" || state === "restarting")) {
    return isZh ? "正在打开" : "Opening";
  }
  return instanceVisibleStatusLabel(item, state, isZh);
}

export function isOperableInstance(item: LauncherBranchInstance): boolean {
  return Boolean(item.checkedOut && (item.kind === "main" || item.kind === "worktree"));
}

export function isStartableInstance(item: LauncherBranchInstance, pending?: LifecyclePendingInput): boolean {
  return Boolean(item.startable && isOperableInstance(item) && instanceRuntimeState(item, pending) === "stopped");
}

export function isAttentionInstance(item: LauncherBranchInstance, pending?: LifecyclePendingInput): boolean {
  const state = instanceRuntimeState(item, pending);
  if (IN_FLIGHT_LIFECYCLE_STATES.has(state)) {
    return false;
  }
  if (state === "failed") {
    return true;
  }
  return state === "partial" && !instanceHasLiveRuntime(item);
}

export function instanceStopLabel(item: LauncherBranchInstance, isZh: boolean, pending?: LifecyclePendingInput): string {
  if (isAttentionInstance(item, pending) && !instanceHasLiveRuntime(item)) {
    return isZh ? "关闭" : "Close";
  }
  return isZh ? "停止" : "Stop";
}

export function instanceErrorMessage(item: LauncherBranchInstance): string {
  return String(item.runtime.error?.message || "").trim();
}

export function formatAttentionReason(item: LauncherBranchInstance, isZh: boolean): string {
  const error = instanceErrorMessage(item);
  const registryReason = formatRegistryLeaseReason(item, isZh);
  if (error) {
    return registryReason ? `${error} · ${registryReason}` : error;
  }
  const bits: string[] = [];
  const backend = item.runtime.backend;
  if (!backend.alive && !backend.listening) {
    bits.push(isZh ? "后端未运行" : "Backend not running");
  }
  if (backend.portConflict) {
    bits.push(isZh ? "端口冲突" : "Port conflict");
  }
  const frontend = item.runtime.frontend;
  if (!String(frontend.mode).includes("dev") && !frontend.ready) {
    bits.push(isZh ? "前端未构建" : "Frontend not built");
  }
  if (!instanceWindowOpen(item)) {
    bits.push(isZh ? "窗口未打开" : "Window closed");
  }
  if (registryReason) {
    bits.push(registryReason);
  }
  return bits.join(" · ") || (isZh ? "运行状态异常" : "Runtime needs attention");
}

function compareInstances(a: LauncherBranchInstance, b: LauncherBranchInstance): number {
  if (a.current !== b.current) {
    return a.current ? -1 : 1;
  }
  if (a.alive !== b.alive) {
    return a.alive ? -1 : 1;
  }
  return String(a.shortName || a.branch || a.id).localeCompare(String(b.shortName || b.branch || b.id));
}

export function groupBranchInstances(
  items: readonly LauncherBranchInstance[],
  pending?: LifecyclePendingInput,
): BranchInstanceGroups {
  const groups: BranchInstanceGroups = { running: [], attention: [], startable: [], maintenance: [] };
  items.forEach((item) => {
    const state = instanceRuntimeState(item, pending);
    if (state === "stopped") {
      if (isStartableInstance(item, pending)) {
        groups.startable.push(item);
      } else {
        groups.maintenance.push(item);
      }
      return;
    }
    if (isAttentionInstance(item, pending)) {
      groups.attention.push(item);
      return;
    }
    groups.running.push(item);
  });
  groups.running.sort(compareInstances);
  groups.attention.sort(compareInstances);
  groups.startable.sort(compareInstances);
  groups.maintenance.sort(compareInstances);
  return groups;
}

export function instanceMatchesQuery(item: LauncherBranchInstance, query: string): boolean {
  const needle = query.trim().toLowerCase();
  if (!needle) {
    return true;
  }
  const haystack = [item.id, item.branch, item.shortName, item.path, item.displayPath]
    .filter(Boolean)
    .join(" ")
    .toLowerCase();
  return haystack.includes(needle);
}

export function instanceMustRemainVisible(
  item: LauncherBranchInstance,
  pending?: LifecyclePendingInput,
): boolean {
  if (item.kind === "main" || item.current || item.id === "main") {
    return true;
  }
  if (instanceHasLiveRuntime(item)) {
    return true;
  }
  return instanceRuntimeState(item, pending) !== "stopped";
}

export function instanceMatchesFilters(
  item: LauncherBranchInstance,
  filters: InstanceListFilters,
  pending?: LifecyclePendingInput,
): boolean {
  if (instanceMustRemainVisible(item, pending)) {
    return true;
  }
  // Unknown-dirty rows (foreign worktrees the backend never scans) stay out
  // of the dirty filter: unknown is neither dirty nor clean.
  if (filters.dirty && (!item.dirty || isDirtyUnknown(item))) {
    return false;
  }
  if (filters.unmerged && item.mergedToMain !== false) {
    return false;
  }
  return true;
}

export function filterBranchInstances(
  items: readonly LauncherBranchInstance[],
  query: string,
  filters: InstanceListFilters = {},
  pending?: LifecyclePendingInput,
): LauncherBranchInstance[] {
  return items.filter((item) => instanceMatchesQuery(item, query) && instanceMatchesFilters(item, filters, pending));
}

function withPort(label: string, port: number): string {
  return port > 0 ? `${label} · :${port}` : label;
}

export function formatBackendStatus(item: LauncherBranchInstance, isZh: boolean): string {
  const backend = item.runtime.backend;
  const port = Number(backend.port || 0);
  if (backend.portConflict) {
    return withPort(isZh ? "端口冲突" : "Port conflict", port);
  }
  if (!backend.alive && !backend.listening) {
    return isZh ? "未运行" : "Not running";
  }
  if (backend.alive && backend.healthy && backend.listening) {
    return withPort(isZh ? "健康" : "Healthy", port);
  }
  return withPort(isZh ? "需检查" : "Check required", port);
}

export function formatFrontendStatus(item: LauncherBranchInstance, isZh: boolean): string {
  const frontend = item.runtime.frontend;
  const stopped = item.runtime.lifecycleState === "closed";
  if (String(frontend.mode).includes("dev")) {
    if (stopped) {
      return isZh ? "Dev Server 模式" : "Dev server mode";
    }
    return frontend.ready
      ? (isZh ? "Dev Server 就绪" : "Dev server ready")
      : (isZh ? "Dev Server 异常" : "Dev server unavailable");
  }
  if (frontend.ready) {
    return isZh ? "前端已构建" : "Frontend built";
  }
  return stopped
    ? (isZh ? "内置模式 · 启动时构建" : "Bundled · Build on start")
    : (isZh ? "前端未构建 · 启动时构建" : "Frontend unbuilt · builds on start");
}

export function formatWorkbenchStatus(item: LauncherBranchInstance, isZh: boolean): string {
  const title = String(item.runtime.window.title || item.workbenchTitle || `${item.shortName || item.branch || item.id}${isZh ? " 台" : " Workbench"}`);
  return `${title} · ${instanceWindowOpen(item) ? (isZh ? "已打开" : "Open") : (isZh ? "未打开" : "Closed")}`;
}

export function formatGitStatus(item: LauncherBranchInstance, isZh: boolean): string {
  if (isDirtyUnknown(item)) {
    return isZh ? "未知 · 未扫描" : "Unknown · not scanned";
  }
  const states: string[] = [];
  if (item.dirty) {
    states.push(isZh ? "有未提交" : "Uncommitted");
  }
  if (item.mergedToMain === false) {
    states.push(isZh ? "未合入 main" : "Not merged to main");
  }
  return states.length > 0 ? states.join(" · ") : (isZh ? "干净" : "Clean");
}

export const ADMISSION_BLOCK_REASONS = new Set(["rate_limited", "crash_loop_backoff"]);

export function isAdmissionBlocked(item: LauncherBranchInstance): boolean {
  return ADMISSION_BLOCK_REASONS.has(String(item.startBlockReason || "").trim())
    || Boolean(String(item.admissionMessage || "").trim());
}

export function formatAdmissionReason(item: LauncherBranchInstance, isZh: boolean): string {
  const message = String(item.admissionMessage || "").trim();
  if (message) {
    return message;
  }
  const reason = String(item.startBlockReason || "").trim();
  const seconds = Math.max(1, Math.ceil(Math.max(0, Number(item.admissionRetryAfterMs) || 0) / 1000));
  if (reason === "rate_limited") {
    return isZh ? `启动过于频繁，请 ${seconds} 秒后再试。` : `Too many starts. Try again in ${seconds}s.`;
  }
  if (reason === "crash_loop_backoff") {
    return isZh ? `连续启动失败，冷却中，请 ${seconds} 秒后再试。` : `Cooling down after repeated failures. Try again in ${seconds}s.`;
  }
  return "";
}

export function canRequestOpenInstance(item: LauncherBranchInstance, pending?: LifecyclePendingInput): boolean {
  if (!isOperableInstance(item) || item.startBlockReason === CLIENT_START_BLOCK_REFRESH_REQUIRED) {
    return false;
  }
  return !IN_FLIGHT_LIFECYCLE_STATES.has(instanceRuntimeState(item, pending));
}

export function canStartInstance(item: LauncherBranchInstance, pending?: LifecyclePendingInput): boolean {
  if (isAdmissionBlocked(item)) {
    return false;
  }
  return isStartableInstance(item, pending)
    || (canRequestOpenInstance(item, pending) && !instanceWindowOpen(item));
}

export function registryClassificationOf(item: LauncherBranchInstance): string {
  return String(item.runtime.registryClassification || "").trim().toLowerCase();
}

export function isUnknownRegistryInstance(item: LauncherBranchInstance): boolean {
  return registryClassificationOf(item) === "unknown";
}

export function formatRegistryLeaseReason(item: LauncherBranchInstance, isZh: boolean): string {
  const bits: string[] = [];
  if (isUnknownRegistryInstance(item)) {
    bits.push(isZh ? "身份未知，仅可诊断" : "Unknown identity, diagnosis only");
  }
  const lease = String(item.runtime.portLeaseStatus || item.portLeaseStatus || "").trim();
  if (lease) {
    bits.push(isZh ? `端口租约 ${lease}` : `port lease ${lease}`);
  }
  const firstObservedAt = String(item.runtime.firstObservedAt || "").trim();
  if (firstObservedAt) {
    bits.push(isZh ? `首次观察 ${firstObservedAt}` : `first observed ${firstObservedAt}`);
  }
  const nextReconcileAt = String(item.runtime.nextReconcileAt || "").trim();
  if (nextReconcileAt) {
    bits.push(isZh ? `下次核对 ${nextReconcileAt}` : `next check ${nextReconcileAt}`);
  }
  return bits.join(" · ");
}

export function canStopInstance(item: LauncherBranchInstance, pending?: LifecyclePendingInput): boolean {
  const state = instanceRuntimeState(item, pending);
  if (state === "stopping") {
    return false;
  }
  // Frontend build is part of an admitted start, even before backend/window PIDs exist.
  // "stopping" already returned above, so membership in the in-flight set here
  // means exactly building/starting/restarting.
  const startingOrRestarting = IN_FLIGHT_LIFECYCLE_STATES.has(state);
  if (isUnknownRegistryInstance(item) && !instanceHasLiveRuntime(item) && !startingOrRestarting) {
    const dismissableMissingWorktree = state === "failed" && instanceErrorMessage(item) === "worktree_path_missing";
    if (!dismissableMissingWorktree) {
      return false;
    }
  }
  const failedLeftover =
    DISMISSABLE_FAILED_LEFTOVER_STATES.has(state) && !instanceHasLiveRuntime(item);
  return (isOperableInstance(item) || failedLeftover)
    && item.startBlockReason !== CLIENT_START_BLOCK_REFRESH_REQUIRED
    && (instanceHasLiveRuntime(item) || DISMISSABLE_FAILED_LEFTOVER_STATES.has(state) || startingOrRestarting);
}

/**
 * Force-stop is a recovery action for any non-current registry row. The
 * current/main row only gets it while its lifecycle is stuck in error: the
 * plain stop/restart path may then be refused by the active-work guard, so
 * this row still needs its own way out instead of a silent dead end.
 */
export function canForceStopInstance(item: LauncherBranchInstance): boolean {
  if (!item.current) {
    return true;
  }
  return item.runtime.lifecycleState === "error";
}

export type ForceStopTier = "danger" | "secondary" | "menu" | "hidden";

/**
 * Presentation tier for the force-stop affordance. Reachability (confirm
 * dialog + dispatch) stays with canForceStopInstance; the tier only decides
 * where and how loudly the row presents the action:
 * - hidden: the row is shown as stopped and has no live backend or window,
 *   so there is no process to force-stop;
 * - danger: the row still carries live runtime signals (live backend/window,
 *   an in-flight lifecycle state, or a verified match) — keep the red button;
 * - secondary: no live signal and the spawn identity was never verified or is
 *   untrusted, and the row is not shown as stopped — soften the button but
 *   keep it on the row;
 * - menu: the backend verified the spawn process is dead and the row is not
 *   shown as stopped — no inline button, the recovery action lives in the
 *   overflow menu.
 */
export function forceStopTier(
  item: LauncherBranchInstance,
  pending?: LifecyclePendingInput,
): ForceStopTier {
  if (instanceRuntimeState(item, pending) === "stopped" && !instanceHasLiveRuntime(item)) {
    return "hidden";
  }
  if (
    instanceHasLiveRuntime(item)
    || LIVE_LIFECYCLE_STATES.has(item.runtime.lifecycleState)
    || item.runtime.spawnIdentityStatus === "match"
  ) {
    return "danger";
  }
  if (item.runtime.spawnIdentityStatus === "dead") {
    return "menu";
  }
  return "secondary";
}

export function paginateItems<T>(items: readonly T[], page: number, pageSize = BRANCH_INSTANCE_PAGE_SIZE) {
  const pageCount = Math.max(1, Math.ceil(items.length / pageSize));
  const safePage = Math.min(Math.max(1, page), pageCount);
  const start = (safePage - 1) * pageSize;
  const slice = items.slice(start, start + pageSize);
  return {
    page: safePage,
    pageCount,
    start,
    end: start + slice.length,
    items: slice,
  };
}
