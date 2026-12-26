import { describe, expect, it } from "vitest";

import type { LauncherBranchInstance } from "../api/launcher";
import panelSource from "./LauncherBranchInstancesPanel.tsx?raw";
import detailSource from "./LauncherBranchDetailPanel.tsx?raw";
import panelStyles from "./LauncherBranchInstancesPanel.styles";
import {
  BRANCH_INSTANCE_PAGE_SIZE,
  BRANCH_INSTANCE_TABLE_ACTIONS_WIDTH,
  BRANCH_INSTANCE_TABLE_BRANCH_READABLE_WIDTH,
  BRANCH_INSTANCE_TABLE_GIT_WIDTH,
  BRANCH_INSTANCE_TABLE_SELECT_WIDTH,
  BRANCH_INSTANCE_TABLE_STATE_WIDTH,
  branchInstanceTableRequiredWidth,
  resolveBranchInstanceListLayout,
  canStartInstance,
  canForceStopInstance,
  canStopInstance,
  forceStopTier,
  formatAdmissionReason,
  isAdmissionBlocked,
  cleanupRiskLabels,
  filterBranchInstances,
  formatAttentionReason,
  formatBackendStatus,
  formatFrontendStatus,
  formatGitStatus,
  formatWorkbenchStatus,
  groupBranchInstances,
  canRequestOpenInstance,
  instanceRuntimeState,
  instanceRuntimeStateLabel,
  instanceProgressLabel,
  instanceVisibleStatusLabel,
  resetInstanceProgressForTests,
  instanceStopLabel,
  isCleanupEligible,
  deriveCleanupRisks,
  overlayCleanupMergeStatus,
  overlayCleanupMetadata,
  paginateItems,
  pendingIntentToOperation,
  resolveActivePendingOperation,
  acceptLifecycleIntent,
  hasActiveLifecyclePending,
  lifecycleIntentRejectMessage,
  shouldApplyLifecycleMutationFeedback,
  shouldHoldOpenClickGuard,
  settleLifecycleIntentTable,
  workbenchOpenAction,
} from "./LauncherBranchInstancesPanel.model";

function instance(overrides: Partial<LauncherBranchInstance> = {}): LauncherBranchInstance {
  return {
    id: "worktree:task",
    kind: "worktree",
    branch: "codex/task",
    path: "C:/repo/.worktrees/task",
    displayPath: ".worktrees/task",
    head: "abc123",
    current: false,
    legacy: false,
    dirty: false,
    checkedOut: true,
    alive: false,
    observedState: "closed",
    port: 0,
    pids: { backend: 0, window: 0, manager: 0 },
    promotable: true,
    shortName: "task",
    workbenchTitle: "task 台",
    runtime: {
      lifecycleState: "closed",
      desiredState: "closed",
      observedState: "closed",
      phase: "steady",
      backend: {
        alive: false,
        healthy: false,
        listening: false,
        port: 0,
        portReserved: false,
        portConflict: false,
        pid: 0,
      },
      frontend: { mode: "bundled_static_dist", ready: true },
      window: { open: false, pid: 0, title: "task 台", titleObserved: false },
    },
    startable: true,
    startBlockReason: "",
    ...overrides,
  };
}

describe("LauncherBranchInstancesPanel contracts", () => {
  it("switches between table and list from measured content width rather than viewport breakpoints", () => {
    const fullWidth = branchInstanceTableRequiredWidth({ selectable: true, git: true });
    expect(fullWidth).toBe(
      BRANCH_INSTANCE_TABLE_BRANCH_READABLE_WIDTH
      + BRANCH_INSTANCE_TABLE_STATE_WIDTH
      + BRANCH_INSTANCE_TABLE_ACTIONS_WIDTH
      + BRANCH_INSTANCE_TABLE_GIT_WIDTH
      + BRANCH_INSTANCE_TABLE_SELECT_WIDTH,
    );
    expect(fullWidth).toBe(888);
    expect(branchInstanceTableRequiredWidth({ selectable: false, git: false })).toBe(736);
    expect(branchInstanceTableRequiredWidth({ selectable: true, git: false })).toBe(772);
    expect(branchInstanceTableRequiredWidth({ selectable: false, git: true })).toBe(852);

    expect(resolveBranchInstanceListLayout(null, fullWidth)).toBe("table");
    expect(resolveBranchInstanceListLayout(undefined, fullWidth)).toBe("table");
    expect(resolveBranchInstanceListLayout(0, fullWidth)).toBe("table");
    expect(resolveBranchInstanceListLayout(Number.NaN, fullWidth)).toBe("table");
    for (const contentWidth of [390, 444, 512, fullWidth - 1]) {
      expect(resolveBranchInstanceListLayout(contentWidth, fullWidth)).toBe("list");
    }
    expect(resolveBranchInstanceListLayout(fullWidth, fullWidth)).toBe("table");
    expect(resolveBranchInstanceListLayout(960, fullWidth)).toBe("table");

    expect(panelStyles.desktopList).not.toContain("hidden");
    expect(panelStyles.desktopList).not.toContain("max-[700px]");
    expect(panelStyles.mobileList).not.toContain("hidden");
    expect(panelStyles.mobileList).not.toContain("max-[700px]");
    expect(panelStyles.mobileBranchName).toContain("whitespace-normal");
    expect(panelStyles.mobileBranchName).toContain("[overflow-wrap:anywhere]");
    expect(panelStyles.mobileGitStatus).toContain("[&>span]:min-w-0");
    expect(panelStyles.actionButtonsList).toContain("flex-wrap");
    expect(panelStyles.actionButtonsList).toContain("!min-h-10");
    expect(panelSource).toContain("new ResizeObserver");
    expect(panelSource).toContain('window.addEventListener("resize", measure)');
    expect(panelSource).toContain("data-branch-instance-layout={listLayout}");
    expect(panelSource).toContain('listLayout === "table" ? (');
    expect(panelSource).toContain('renderLifecycleActions(item, "list")');
    expect(panelSource).toContain('aria-label={`${labels.forceStop} ${launcherBranchDisplayName(item)}`}');
    expect(panelSource).toContain('aria-label={`${labels.stop} ${launcherBranchDisplayName(item)}`}');
    expect(panelSource).toContain('<div className={styles.mobileGitStatus}>{renderGitStatus(item)}</div>');
  });

  it("renders a compact branch table with a branch filter and status-driven actions", () => {
    expect(panelSource).toContain("from \"../components/vui\"");
    expect(panelSource).toContain("<VStringSelect");
    expect(panelSource).toContain('value:"all"');
    expect(panelSource).toContain('value:"running"');
    expect(panelSource).toContain('value:"attention"');
    expect(panelSource).toContain('value:"startable"');
    expect(panelSource).not.toContain("<VTabs");
    expect(panelSource).toContain("rows={activeRows}");
    expect(panelSource).toContain('activeTab === "running" ? grouped.running');
    expect(panelSource).toContain('activeTab === "attention" ? grouped.attention');
    expect(panelSource).toContain(": grouped.startable");
    expect(panelSource).toContain("LauncherBranchStatusHelp");
    expect(panelSource).toContain("正在运行");
    expect(panelSource).toContain("需要处理");
    expect(panelSource).toContain("可启动");
    expect(panelSource).toContain("<VNativeInput");
    expect(panelSource).toContain("<VActionGroup");
    expect(panelSource).toContain('aria-label={zh ? "更多操作" : "More actions"}');
    expect(panelSource).toContain('{ id: "details"');
    expect(panelSource).toContain('{ id: "cleanup"');
    // A failed cleanup-metadata read must surface an error with a retry, not
    // an endless loading state on the confirm dialog.
    expect(panelSource).toContain("cleanupConfirmMetadataFailed");
    expect(panelSource).toContain("cleanupMetadataQuery.refetch()");
    // Stop stays a row-level control once the instance is running, never an overflow item.
    expect(panelSource).toMatch(/\{showRowStop \? \(\s*<VButton[\s\S]{0,400}?askBatchStop\(\[item\.id\], "stop"\)/);
    // Force-stop is tiered by verified process liveness: the inline button
    // renders for the danger/secondary tiers. A row shown as stopped with no
    // live runtime is hidden. A verified-dead spawn that is not shown as
    // stopped leaves the row and enters the overflow menu.
    expect(panelSource).toMatch(/\{showForceStopInline \? \(\s*<VButton[\s\S]{0,500}?variant=\{forceStopTierValue === "danger" \? "danger" : "secondary"\}[\s\S]{0,400}?setForceStopId\(item\.id\)/);
    expect(panelSource).toContain('title={forceStopTierValue === "danger" ? labels.forceStopHint : labels.forceStopStaleHint}');
    expect(panelSource).not.toContain('{ id: "stop"');
    expect(panelSource).toContain('{ id: "force-stop"');
    // Verified-dead rows, and in-flight rows that keep a single action button,
    // put force-stop in the overflow menu.
    expect(panelSource).toMatch(/forceStopInMenu \? \[\{ id: "force-stop"[\s\S]{0,200}?setForceStopId\(item\.id\)/);
    expect(panelSource).toContain("resizable");
    expect(panelSource).not.toMatch(/from\s+["']@heroui\/react["']/);
    expect(panelSource).not.toMatch(/renderers\/shadcn/);
    expect(panelSource).not.toMatch(/<button\b/);
    expect(BRANCH_INSTANCE_PAGE_SIZE).toBe(8);
  });

  it("keeps runtime and window status together, with Git and secondary actions in their own columns", () => {
    expect(panelSource).toContain("header: copy.branchColumn");
    expect(panelSource).toContain("header: copy.instanceState");
    expect(panelSource).not.toContain("header: labels.backend");
    expect(panelSource).not.toContain("header: labels.frontend");
    expect(panelSource).toContain("header: labels.git");
    expect(panelSource).not.toContain("formatBackendStatus");
    expect(panelSource).not.toContain("formatFrontendStatus");
    expect(panelSource).toContain("formatGitStatus");
    const stateIndex = panelSource.indexOf('id: "state"');
    const gitIndex = panelSource.indexOf('id: "git"', stateIndex);
    expect(stateIndex).toBeGreaterThan(-1);
    expect(gitIndex).toBeGreaterThan(stateIndex);
    expect(panelSource.slice(stateIndex, gitIndex)).toContain("instanceWindowOpen(item)");
    // Single-line state cell: the window hint rides the same line and only
    // appears when it contradicts a running backend (row otherwise grows tall).
    expect(panelSource.slice(stateIndex, gitIndex)).toContain('state === "running" && !instanceWindowOpen(item)');
    expect(panelStyles.runtimeStack).toContain("flex");
    expect(panelStyles.runtimeStack).not.toContain("grid");
    expect(panelSource).toContain("<VDropdownMenu aria-label={zh ? \"更多操作\" : \"More actions\"}");
    // Compact columns still keep the path inside the branch tooltip, not a wide fill column.
    expect(panelSource).toContain("path || item.displayPath || item.id");
    // Narrow widths: the resizable table scrolls inside its own container so the
    // actions column stays discoverable without page-level horizontal overflow.
    expect(panelStyles.statusTable).toBeTypeOf("string");
    expect(panelStyles.statusTable).toContain("w-full");
    expect(panelStyles.panel).toContain("overflow-hidden");
    expect(panelStyles.panel).toContain("min-w-0");
    expect(panelStyles.panelBody).toContain("min-w-0");
    expect(panelStyles.tabBody).toContain("min-w-0");
    expect(panelSource).toContain('id: "branch"');
    expect(panelSource).toMatch(/id: "branch"[\s\S]{0,180}?fill: true/);
    expect(panelSource).not.toContain('id: "workbench"');
    expect(panelStyles.actionCell).not.toContain("sticky");
    expect(panelStyles.statusTable).not.toContain("overflow-auto");
  });

  it("keeps search, branch selector, and secondary filters in one responsive control row", () => {
    const filterRowIndex = panelSource.indexOf('<div className={styles.filterRow}>');

    expect(filterRowIndex).toBeGreaterThan(-1);
    expect(panelSource.indexOf("<VNativeInput", filterRowIndex)).toBeGreaterThan(filterRowIndex);
    expect(panelSource.indexOf("<VStringSelect", filterRowIndex)).toBeGreaterThan(filterRowIndex);
    expect(panelSource.indexOf("<VDropdownMenu", filterRowIndex)).toBeGreaterThan(filterRowIndex);
    expect(panelSource.indexOf("<VTabs", filterRowIndex)).toBe(-1);
    expect(panelStyles.filterRow).toContain("flex-wrap");
    expect(panelStyles.filterRow).toContain("items-center");
  });

  it("renders one global empty surface for zero items and a distinct recoverable filtered miss", () => {
    expect(panelSource).toContain("<VEmptyState");
    expect(panelSource).toContain("<VStateSurface");
    expect(panelSource).toContain("labels.globalEmptyTitle");
    expect(panelSource).toContain("labels.globalEmptyHint");
    expect(panelSource).toContain("labels.listLoadingTitle");
    expect(panelSource).toContain("正在读取分支实例");
    expect(panelSource).toContain("Reading branch instances");
    expect(panelSource).toContain("还没有分支实例");
    expect(panelSource).toContain("const hasAnyItems = items.length > 0");
    expect(panelSource).toContain("const showListLoading = (listLoading && !hasAnyItems) || waitingUnmergedMetadata");
    expect(panelSource).toContain("const filteredEmpty = hasAnyItems && visibleItems.length === 0 && !waitingUnmergedMetadata");
    expect(panelSource).toContain("showListLoading ? (");
    expect(panelSource).toContain('data-loading-region="launcher-instance-rows"');
    expect(panelStyles.instanceLoadingRow).toContain("min-h-11");
    expect(panelSource).not.toContain('tone="loading"');
    expect(panelSource).toContain(": !hasAnyItems ? <VEmptyState");
    expect(panelSource).toContain("labels.filteredEmptyTitle");
    expect(panelSource).toContain("labels.filteredEmptyHint");
    expect(panelSource).toContain("labels.clearSearch");
    expect(panelSource).toContain("onPress={clearSearch}");
    expect(panelSource).toContain('setQuery("")');
    expect(panelSource).toContain("setFilters({})");
    expect(panelSource).toContain("GitBranch");
  });

  it("keeps integrated cleanup and batch stop/close surfaces intact", () => {
    expect(panelSource).not.toContain("maintenanceFold");
    expect(panelSource).not.toContain("maintenanceBody");
    expect(panelSource).not.toContain("维护与清理");
    expect(panelSource).toContain("<VCheckbox");
    expect(panelSource).toContain("<VConfirmDialog");
    expect(panelSource).toContain("askCleanup");
    expect(panelSource).toContain("askBatchStop");
    expect(panelSource).toContain("cleanupSelected");
    expect(panelSource).toContain("requestBranchInstanceCleanup");
    expect(panelSource).toContain("queryClient.invalidateQueries({ queryKey: [\"launcher\", \"branch-instances\"] })");
    expect(panelSource).toContain("getLauncherCleanupMergeStatus(metadataTargets)");
    expect(panelSource).toContain("branch-cleanup-merge");
    expect(panelSource).not.toContain("getLauncherBranchInstances({ cleanupMetadata: true })");
    expect(panelSource).toContain("cleanupMutation");
    expect(panelSource).toContain("pendingIds");
    expect(panelSource).toContain("batchStopIds");
    expect(panelSource).toContain("onStopMany");
    expect(panelSource).toContain("const batchStopPending = batchStopItems.some((item) => instanceRuntimeState(item, pendingOperation) === \"stopping\")");
    expect(panelSource).toContain("confirmPending={cleanupMutation.isPending}");
    expect(panelSource).not.toContain("confirmPending={cleanupMutation.isPending || waitingCleanupConfirmMetadata}");
    expect(panelSource).toContain("confirmDisabled={pendingItems.length === 0 || waitingCleanupConfirmMetadata}");
    expect(panelSource).toContain("<p className={styles.confirmName}>{launcherBranchDisplayName(item)}</p>");
    expect(panelSource).toContain("confirmPending={batchStopPending}");
    expect(panelSource).toContain("batchStopItems.filter((item) => canStopInstance(item, pendingOperation))");
    expect(panelSource).not.toContain("confirmPending={lifecyclePending}");
    expect(panelSource).toContain("confirmDisabled={lifecyclePending || !items.some((item) => item.id === forceStopId && canForceStopInstance(item))}");
    expect(panelSource).toContain("metadataTargets");
    expect(panelSource).toContain("overlayCleanupMergeStatus");
    expect(panelSource).toContain("waitingCleanupConfirmMetadata");
    expect(panelSource).toContain("labels.cleanupMergeChecking");
    expect(panelSource).toContain("launcherBranchDisplayName(item)");
    expect(panelSource).not.toContain("labels.listLoadingTitle}</p>");
  });

  it("keeps cleanup selection in the active branch list without pagination", () => {
    expect(panelSource).toContain("...grouped.maintenance]");
    expect(panelSource).toContain("activeRows.some(isCleanupEligible) ? [selectColumn] : []");
    expect(panelSource).toContain("...primaryColumns.filter");
    expect(panelSource).toContain("isCleanupEligible(item) ? (");
    expect(panelSource).toContain("labels.cleanupSelected");
    expect(panelSource).toContain("pageEligible = activeRows.filter(isCleanupEligible)");
    expect(panelSource).not.toContain("pageCount");
    expect(panelSource).not.toContain("pagedAll");
    expect(panelStyles.selectCell).toContain("w-9");
  });

  it("overlays cleanup metadata onto fast list rows by id", () => {
    const base = instance({ id: "worktree:task" });
    const [row] = overlayCleanupMetadata(
      [base],
      [instance({
        id: "worktree:task",
        mergedToMain: false,
        cleanupEligible: true,
        cleanupRisks: ["delete_unmerged"],
      })],
    );
    expect(row.mergedToMain).toBe(false);
    expect(row.cleanupEligible).toBe(true);
    expect(row.cleanupRisks).toEqual(["delete_unmerged"]);
    expect(overlayCleanupMetadata([base], null)).toEqual([base]);
  });

  it("applies merge flags onto the rows already on screen", () => {
    const base = instance({ id: "worktree:task", dirty: true, alive: true, head: "abc1234", branch: "codex/task" });
    const [row] = overlayCleanupMergeStatus(base ? [base] : [], [{ id: "worktree:task", mergedToMain: false }]);
    expect(row.mergedToMain).toBe(false);
    expect(row.dirty).toBe(true);
    expect(row.cleanupRisks).toEqual(["discard_dirty", "stop_then_remove", "delete_unmerged"]);
    expect(deriveCleanupRisks(instance({ kind: "retired", mergedToMain: false, branch: "codex/old", head: "abc1234" }))).toEqual([]);
    expect(overlayCleanupMergeStatus([base], null)).toEqual([base]);
  });

  it("disables start and shows remaining cooldown time while admission is blocked", () => {
    const cooled = instance({
      startable: true,
      startBlockReason: "crash_loop_backoff",
      admissionRetryAfterMs: 20_000,
      admissionMessage: "连续启动失败，冷却中，请 20 秒后再试。",
    });
    expect(isAdmissionBlocked(cooled)).toBe(true);
    expect(canStartInstance(cooled)).toBe(false);
    expect(formatAdmissionReason(cooled, true)).toContain("20 秒");
  });

  it("hides unmerged rows until cleanup metadata marks them unmerged", () => {
    const unknown = instance({ id: "worktree:task" });
    const unmerged = instance({ id: "worktree:task", mergedToMain: false });
    expect(filterBranchInstances([unknown], "", { unmerged: true })).toEqual([]);
    expect(filterBranchInstances([unmerged], "", { unmerged: true }).map((item) => item.id)).toEqual(["worktree:task"]);
  });

  it("keeps live instances running and failed zombies in attention", () => {
    const running = instance({
      id: "main",
      kind: "main",
      branch: "main",
      current: true,
      startable: false,
      runtime: {
        ...instance().runtime,
        lifecycleState: "running",
        backend: {
          ...instance().runtime.backend,
          alive: true,
          healthy: true,
          listening: true,
          port: 8002,
          pid: 1200,
        },
        window: { open: true, pid: 1300, title: "main 台", titleObserved: true },
      },
    });
    const partial = instance({
      id: "worktree:partial",
      shortName: "partial",
      startable: false,
      runtime: {
        ...instance().runtime,
        lifecycleState: "partial",
        window: { open: true, pid: 1400, title: "partial 台", titleObserved: true },
      },
    });
    const failed = instance({
      id: "worktree:failed",
      shortName: "failed",
      startable: false,
      runtime: {
        ...instance().runtime,
        lifecycleState: "error",
        error: { code: "registry_failed", message: "上次启动失败" },
      },
    });
    const startable = instance({ id: "worktree:startable", shortName: "startable" });
    const retired = instance({
      id: "retired:old",
      kind: "retired",
      checkedOut: false,
      startable: false,
      startBlockReason: "unsupported_kind",
    });

    const groups = groupBranchInstances(
      [startable, retired, partial, running, failed],
      { instanceId: startable.id, operation: "start" },
    );

    expect(groups.running.map((item) => item.id)).toEqual([
      "main",
      "worktree:partial",
      "worktree:startable",
    ]);
    expect(groups.attention.map((item) => item.id)).toEqual(["worktree:failed"]);
    expect(groups.startable).toEqual([]);
    expect(groups.maintenance.map((item) => item.id)).toEqual(["retired:old"]);
    expect(instanceRuntimeState(startable, { instanceId: startable.id, operation: "start" })).toBe("starting");
    expect(instanceRuntimeStateLabel("starting", true)).toBe("正在启动");
    expect(canRequestOpenInstance(startable, { instanceId: startable.id, operation: "start" })).toBe(false);
    expect(canStopInstance(startable, { instanceId: startable.id, operation: "start" })).toBe(true);
    expect(canStopInstance(failed)).toBe(true);
    expect(instanceStopLabel(failed, true)).toBe("关闭");
    expect(formatAttentionReason(failed, true)).toBe("上次启动失败");
  });

  it("keeps a start intent alive through stale closed and transient payloads until terminal evidence", () => {
    const startable = instance({ id: "main", kind: "main", branch: "main", current: true });
    const accepted = acceptLifecycleIntent({}, {
      instanceId: startable.id,
      operation: "start",
      requestId: "req-start",
      baselineLifecycleState: "closed",
    });
    const table = accepted.table;
    const intent = pendingIntentToOperation(table[startable.id]);
    expect(canRequestOpenInstance(startable, table)).toBe(false);
    // Between the Electron build gate clearing and the store refresh landing,
    // the cached row still reports closed; transient building/starting
    // snapshots are equally non-terminal. None of them may settle the intent:
    // dropping it on the first non-closed payload used to flash 已停止 while
    // the command was still in flight.
    const staleClosed = instance({ id: startable.id });
    expect(resolveActivePendingOperation(intent, [staleClosed])).toEqual(intent);
    expect(instanceRuntimeState(staleClosed, table)).toBe("starting");
    const building = instance({
      id: startable.id,
      startable: false,
      runtime: { ...startable.runtime, lifecycleState: "building" },
    });
    expect(resolveActivePendingOperation(intent, [building])).toEqual(intent);
    expect(instanceRuntimeState(building, table)).toBe("building");
    const starting = instance({
      id: startable.id,
      startable: false,
      runtime: { ...startable.runtime, lifecycleState: "starting" },
    });
    expect(resolveActivePendingOperation(intent, [starting])).toEqual(intent);
    expect(instanceRuntimeState(starting, table)).toBe("starting");
    // Terminal payload evidence settles the intent and hands the row back to
    // the payload truth.
    for (const lifecycleState of ["running", "partial"] as const) {
      const payload = instance({
        id: startable.id,
        startable: false,
        runtime: { ...startable.runtime, lifecycleState },
      });
      expect(resolveActivePendingOperation(intent, [payload])).toBeUndefined();
      const settledTable = settleLifecycleIntentTable(table, [payload]);
      expect(settledTable).toEqual({});
      expect(instanceRuntimeState(payload, settledTable)).toBe(lifecycleState);
    }
    const failed = instance({
      id: startable.id,
      runtime: {
        ...startable.runtime,
        lifecycleState: "error",
        error: { code: "runtime_error", message: "启动失败" },
      },
    });
    expect(resolveActivePendingOperation(intent, [failed])).toBeUndefined();
    const settledAfterFailure = settleLifecycleIntentTable(table, [failed]);
    expect(settledAfterFailure).toEqual({});
    expect(instanceRuntimeState(failed, settledAfterFailure)).toBe("failed");
  });

  it("settles a start intent on live runtime signals even while the payload lags", () => {
    const startable = instance({ id: "worktree:live" });
    const accepted = acceptLifecycleIntent({}, {
      instanceId: startable.id,
      operation: "start",
      requestId: "req-start-live",
      baselineLifecycleState: "closed",
    });
    const intent = pendingIntentToOperation(accepted.table[startable.id]);
    const liveWindow = instance({
      id: startable.id,
      startable: false,
      runtime: {
        ...startable.runtime,
        lifecycleState: "starting",
        backend: { ...startable.runtime.backend, alive: true },
        window: { ...startable.runtime.window, open: true, pid: 4242 },
      },
    });
    expect(resolveActivePendingOperation(intent, [liveWindow])).toBeUndefined();
  });

  it("keeps a restart intent through stopping, starting, and building until terminal evidence", () => {
    const restarting = instance({
      id: "worktree:restart",
      startable: false,
      runtime: {
        ...instance().runtime,
        lifecycleState: "running",
        backend: { ...instance().runtime.backend, alive: true, healthy: true, listening: true, port: 8002, pid: 1200 },
        window: { ...instance().runtime.window, open: true, pid: 1300 },
      },
    });
    const accepted = acceptLifecycleIntent({}, {
      instanceId: restarting.id,
      operation: "restart",
      requestId: "req-restart",
      baselineLifecycleState: "running",
    });
    const table = accepted.table;
    const intent = pendingIntentToOperation(table[restarting.id]);
    // Restart intermediates never settle the intent — including payloads that
    // still carry live runtime from the stop half of the restart.
    for (const lifecycleState of ["stopping", "starting", "building"] as const) {
      const payload = instance({
        id: restarting.id,
        runtime: { ...restarting.runtime, lifecycleState },
      });
      expect(resolveActivePendingOperation(intent, [payload])).toEqual(intent);
      // building wins over any intent; the other intermediates keep the
      // optimistic restarting label.
      expect(instanceRuntimeState(payload, table)).toBe(
        lifecycleState === "building" ? "building" : "restarting"
      );
    }
    expect(resolveActivePendingOperation(intent, [
      instance({ id: restarting.id, runtime: { ...restarting.runtime, lifecycleState: "running" } }),
    ])).toBeUndefined();
    expect(resolveActivePendingOperation(intent, [
      instance({
        id: restarting.id,
        runtime: { ...restarting.runtime, lifecycleState: "error", error: { code: "runtime_error", message: "重启失败" } },
      }),
    ])).toBeUndefined();
  });

  it("keeps stop reflected semantics: closed, stopping, or error settle it", () => {
    const running = instance({
      id: "worktree:stop-target",
      startable: false,
      runtime: {
        ...instance().runtime,
        lifecycleState: "running",
        backend: { ...instance().runtime.backend, alive: true, healthy: true, listening: true, port: 8003, pid: 1400 },
        window: { ...instance().runtime.window, open: true, pid: 1500 },
      },
    });
    const accepted = acceptLifecycleIntent({}, {
      instanceId: running.id,
      operation: "stop",
      requestId: "req-stop",
    });
    const intent = pendingIntentToOperation(accepted.table[running.id]);
    expect(resolveActivePendingOperation(intent, [running])).toEqual(intent);
    for (const lifecycleState of ["stopping", "closed", "error"] as const) {
      const payload = instance({
        id: running.id,
        runtime: { ...running.runtime, lifecycleState },
      });
      expect(resolveActivePendingOperation(intent, [payload])).toBeUndefined();
    }
  });

  it("does not freeze start pending on 正在启动 when the instance is already partial", () => {
    const partial = instance({
      id: "main",
      kind: "main",
      branch: "main",
      current: true,
      runtime: { ...instance().runtime, lifecycleState: "partial" },
    });
    const accepted = acceptLifecycleIntent({}, {
      instanceId: partial.id,
      operation: "start",
      requestId: "open-window",
      baselineLifecycleState: "partial",
    });
    const settled = settleLifecycleIntentTable(accepted.table, [partial]);

    expect(settled).toEqual({});
    expect(instanceRuntimeState(partial, settled)).toBe("partial");
    expect(canRequestOpenInstance(partial, settled)).toBe(true);
  });

  it("lets a retired failed leftover close without restart", () => {
    const retiredFailed = instance({
      id: "retired:fix-composer",
      kind: "retired",
      checkedOut: false,
      startable: false,
      startBlockReason: "unsupported_kind",
      runtime: {
        ...instance().runtime,
        lifecycleState: "error",
        error: { code: "registry_failed", message: "上次启动失败" },
      },
    });

    expect(groupBranchInstances([retiredFailed]).attention.map((item) => item.id)).toEqual(["retired:fix-composer"]);
    expect(canStopInstance(retiredFailed)).toBe(true);
    expect(instanceStopLabel(retiredFailed, true)).toBe("关闭");
    expect(canStartInstance(retiredFailed)).toBe(false);
  });

  it("keeps unknown leftover diagnostic-only and still lets stop cancel an in-flight start", () => {
    const unknownLeftover = instance({
      id: "worktree:legacy",
      startable: false,
      runtime: {
        ...instance().runtime,
        lifecycleState: "error",
        registryClassification: "unknown",
        portLeaseStatus: "reclaimable",
        firstObservedAt: "2026-08-19T06:00:00Z",
        nextReconcileAt: "2026-08-19T06:00:10Z",
        error: { code: "missing_identity", message: "缺少进程身份字段" },
      },
    });
    const unknownStarting = instance({
      id: "worktree:legacy-start",
      runtime: {
        ...instance().runtime,
        registryClassification: "unknown",
      },
    });

    expect(canStopInstance(unknownLeftover)).toBe(false);
    expect(formatAttentionReason(unknownLeftover, true)).toContain("身份未知，仅可诊断");
    expect(formatAttentionReason(unknownLeftover, true)).toContain("端口租约 reclaimable");
    expect(canStopInstance(unknownStarting, { instanceId: unknownStarting.id, operation: "start" })).toBe(true);
  });

  it("tiers force-stop presentation by verified process liveness", () => {
    const stale = instance({
      alive: false,
      runtime: {
        ...instance().runtime,
        lifecycleState: "stopping",
        backend: {
          ...instance().runtime.backend,
          alive: false,
          listening: false,
          port: 0,
        },
      },
    });
    const stoppedUnverified = instance({
      alive: false,
      runtime: { ...instance().runtime, lifecycleState: "closed" },
    });
    const verifiedDead = instance({
      alive: false,
      runtime: { ...instance().runtime, lifecycleState: "closed", spawnIdentityStatus: "dead" },
    });
    const verifiedMatch = instance({
      alive: false,
      runtime: { ...instance().runtime, lifecycleState: "closed", spawnIdentityStatus: "match" },
    });
    const suspiciousMismatch = instance({
      alive: false,
      runtime: { ...instance().runtime, lifecycleState: "closed", spawnIdentityStatus: "mismatch" },
    });
    const current = instance({ current: true, id: "main", kind: "main", branch: "main" });

    // Reachability stays true for any non-current row. A stopped row with no
    // live runtime does not present the button.
    expect(canForceStopInstance(stale)).toBe(true);
    expect(canForceStopInstance(stoppedUnverified)).toBe(true);
    expect(canForceStopInstance(verifiedDead)).toBe(true);
    expect(canForceStopInstance(current)).toBe(false);
    // Live or in-flight rows keep the red button. A row shown as stopped,
    // including a verified match or a verified-dead spawn, hides force-stop.
    expect(forceStopTier(stale)).toBe("danger");
    expect(forceStopTier(verifiedMatch)).toBe("hidden");
    expect(forceStopTier(stoppedUnverified)).toBe("hidden");
    expect(forceStopTier(suspiciousMismatch)).toBe("hidden");
    expect(forceStopTier(verifiedDead)).toBe("hidden");
    const failedDead = instance({
      alive: false,
      runtime: { ...instance().runtime, lifecycleState: "error", spawnIdentityStatus: "dead" },
    });
    expect(forceStopTier(failedDead)).toBe("menu");
  });

  it("keeps a force-stop exit for the current/main row while its lifecycle is stuck in error", () => {
    const currentError = instance({
      current: true,
      id: "main",
      kind: "main",
      branch: "main",
      runtime: {
        ...instance().runtime,
        lifecycleState: "error",
        error: { code: "runtime_error", message: "launch failed" },
      },
    });
    const currentRunning = instance({ current: true, id: "main", kind: "main", branch: "main" });

    expect(canForceStopInstance(currentError)).toBe(true);
    expect(canForceStopInstance(currentRunning)).toBe(false);
  });

  it("lets an unknown missing-worktree leftover close without cleanup", () => {
    const missing = instance({
      id: "retired:agent-config-focused-implementation",
      kind: "retired",
      checkedOut: false,
      startable: false,
      startBlockReason: "unsupported_kind",
      runtime: {
        ...instance().runtime,
        lifecycleState: "error",
        registryClassification: "unknown",
        error: { code: "runtime_error", message: "worktree_path_missing" },
      },
    });

    expect(canStopInstance(missing)).toBe(true);
    expect(instanceStopLabel(missing, true)).toBe("关闭");
    expect(canRequestOpenInstance(missing)).toBe(false);
    expect(canStartInstance(missing)).toBe(false);
  });

  it("does not present a reserved port as a running backend", () => {
    const stopped = instance({
      port: 8005,
      runtime: {
        ...instance().runtime,
        backend: { ...instance().runtime.backend, port: 8005, portReserved: true },
      },
    });
    const running = instance({
      runtime: {
        ...instance().runtime,
        lifecycleState: "running",
        backend: {
          ...instance().runtime.backend,
          alive: true,
          healthy: true,
          listening: true,
          port: 8002,
          pid: 1200,
        },
      },
      startable: false,
    });

    expect(formatBackendStatus(stopped, true)).toBe("未运行");
    expect(formatBackendStatus(running, true)).toBe("健康 · :8002");
    expect(formatFrontendStatus(stopped, true)).toBe("前端已构建");
    expect(formatFrontendStatus(running, true)).toBe("前端已构建");
    expect(formatFrontendStatus(
      instance({
        runtime: {
          ...instance().runtime,
          lifecycleState: "error",
          frontend: { mode: "bundled_static_dist", ready: false },
        },
        startable: false,
      }),
      true,
    )).toBe("前端未构建 · 启动时构建");
  });

  it("shows the Workbench title, window state, and Git state independently", () => {
    const dirty = instance({
      dirty: true,
      mergedToMain: false,
      runtime: {
        ...instance().runtime,
        lifecycleState: "partial",
        window: { open: true, pid: 2200, title: "实际 task 台", titleObserved: true },
      },
      startable: false,
    });

    expect(formatWorkbenchStatus(dirty, true)).toBe("实际 task 台 · 已打开");
    expect(formatGitStatus(dirty, true)).toBe("有未提交 · 未合入 main");
    expect(canStartInstance(dirty)).toBe(false);
    expect(canStopInstance(dirty)).toBe(true);
  });

  it("chooses the workbench action from runtime backend health and window state", () => {
    const healthyBackend = {
      ...instance().runtime.backend,
      alive: true,
      healthy: true,
      listening: true,
    };
    const windowOpenWithHealthyBackend = instance({
      runtime: {
        ...instance().runtime,
        lifecycleState: "running",
        backend: healthyBackend,
        window: { open: true, pid: 2200, title: "task 台", titleObserved: true },
      },
    });
    const windowOpenWithOfflineBackend = instance({
      // This aggregate flag can be true because a window remains open.
      alive: true,
      runtime: {
        ...instance().runtime,
        lifecycleState: "running",
        backend: {
          ...instance().runtime.backend,
          alive: false,
          healthy: false,
          listening: false,
        },
        window: { open: true, pid: 2300, title: "task 台", titleObserved: true },
      },
    });
    const backendWithoutWindow = instance({
      runtime: {
        ...instance().runtime,
        lifecycleState: "running",
        backend: healthyBackend,
      },
    });
    const stopped = instance();
    const failed = instance({
      runtime: { ...instance().runtime, lifecycleState: "error" },
    });

    expect(workbenchOpenAction(windowOpenWithHealthyBackend, "running")).toBe("switch");
    expect(workbenchOpenAction(windowOpenWithOfflineBackend, "running")).toBe("recover");
    expect(workbenchOpenAction(backendWithoutWindow, "running")).toBe("open");
    expect(workbenchOpenAction(stopped, "stopped")).toBe("start");
    expect(workbenchOpenAction(failed, "failed")).toBe("retry");
  });

  it("keeps lifecycle controls fail-closed for a stale Launcher runtime contract", () => {
    const stale = instance({
      alive: true,
      startable: false,
      startBlockReason: "launcher_refresh_required",
      runtime: {
        ...instance().runtime,
        lifecycleState: "partial",
        backend: {
          ...instance().runtime.backend,
          alive: true,
          port: 8002,
          pid: 1200,
        },
      },
    });

    expect(canStartInstance(stale)).toBe(false);
    expect(canStopInstance(stale)).toBe(false);
  });

  it("filters branch instances by query and dirty/unmerged chips", () => {
    const dirty = instance({ id: "worktree:dirty", shortName: "timing", dirty: true, mergedToMain: true });
    const unmerged = instance({ id: "worktree:unmerged", shortName: "composer", dirty: false, mergedToMain: false });
    const clean = instance({ id: "worktree:clean", shortName: "clean", dirty: false, mergedToMain: true });

    expect(filterBranchInstances([dirty, unmerged, clean], "timing").map((item) => item.id)).toEqual(["worktree:dirty"]);
    expect(filterBranchInstances([dirty, unmerged, clean], "", { dirty: true }).map((item) => item.id)).toEqual(["worktree:dirty"]);
    expect(filterBranchInstances([dirty, unmerged, clean], "", { unmerged: true }).map((item) => item.id)).toEqual(["worktree:unmerged"]);
  });

  it("shows unknown-dirty foreign worktrees as neither dirty nor clean and keeps them out of the dirty filter", () => {
    const foreign = instance({
      id: "worktree:pa-flow",
      shortName: "pa-flow",
      branch: "codex/pa-flow",
      dirty: false,
      dirtyUnknown: true,
      promotable: false,
      mergedToMain: true,
    });
    const dirty = instance({ id: "worktree:dirty", shortName: "timing", dirty: true, mergedToMain: true });

    // Unknown is its own state, never presented as clean or dirty.
    expect(formatGitStatus(foreign, true)).toBe("未知 · 未扫描");
    expect(formatGitStatus(foreign, false)).toBe("Unknown · not scanned");
    expect(deriveCleanupRisks(foreign)).toEqual([]);
    expect(filterBranchInstances([foreign, dirty], "", { dirty: true }).map((item) => item.id)).toEqual(["worktree:dirty"]);
  });

  it("keeps main and live rows visible when git hygiene filters are on", () => {
    const main = instance({
      id: "main",
      kind: "main",
      branch: "main",
      shortName: "main",
      mergedToMain: true,
      runtime: {
        ...instance().runtime,
        lifecycleState: "running",
        window: { open: true, pid: 42, title: "main 台", titleObserved: true },
      },
    });
    const runningMerged = instance({
      id: "worktree:live",
      mergedToMain: true,
      runtime: {
        ...instance().runtime,
        lifecycleState: "running",
        backend: { ...instance().runtime.backend, alive: true, listening: true, pid: 88 },
      },
    });
    const startingMerged = instance({
      id: "worktree:starting",
      mergedToMain: true,
      runtime: { ...instance().runtime, lifecycleState: "starting" },
    });
    const stoppedMerged = instance({ id: "worktree:merged", mergedToMain: true });
    const unmerged = instance({ id: "worktree:unmerged", mergedToMain: false });

    expect(
      filterBranchInstances(
        [main, runningMerged, startingMerged, stoppedMerged, unmerged],
        "",
        { unmerged: true },
      ).map((item) => item.id),
    ).toEqual(["main", "worktree:live", "worktree:starting", "worktree:unmerged"]);
  });

  it("pages startable or maintenance lists at 8 rows", () => {
    const items = Array.from({ length: 11 }, (_, index) => instance({ id: `worktree:${index + 1}` }));
    expect(paginateItems(items, 1).items).toHaveLength(8);
    expect(paginateItems(items, 2).items).toHaveLength(3);
    expect(paginateItems(items, 99).page).toBe(2);
  });

  it("never treats main or the current checkout as cleanable", () => {
    expect(isCleanupEligible(instance({ id: "main", kind: "main", branch: "main", current: true }))).toBe(false);
    expect(isCleanupEligible(instance({ id: "worktree:self", current: true, cleanupEligible: false }))).toBe(false);
    expect(isCleanupEligible(instance({ cleanupEligible: true }))).toBe(true);
    expect(isCleanupEligible(instance({ kind: "local_branch", cleanupEligible: undefined }))).toBe(true);
  });

  it("lists cleanup risks for dirty running unmerged instances", () => {
    const labels = cleanupRiskLabels(
      instance({
        dirty: true,
        alive: true,
        mergedToMain: false,
        cleanupRisks: ["discard_dirty", "stop_then_remove", "delete_unmerged"],
      }),
      true,
    );

    expect(labels).toEqual([
      "将丢弃未提交改动",
      "将先停止再拆除运行中的实例",
      "将删除尚未合入 main 的本地提交",
    ]);
  });

  it("lets stop supersede an in-flight start without blocking a different instance", () => {
    const startable = instance({ id: "worktree:one" });
    const other = instance({ id: "worktree:two" });
    const restarting = instance({
      id: "worktree:restart",
      runtime: { ...instance().runtime, lifecycleState: "running" },
      startable: false,
    });
    let table = acceptLifecycleIntent({}, {
      instanceId: startable.id,
      operation: "start",
      requestId: "req-start-1",
      baselineLifecycleState: "closed",
    });
    expect(table.accepted).toBe(true);
    expect(canStopInstance(startable, table.table)).toBe(true);
    expect(canStartInstance(other, table.table)).toBe(true);

    const duplicateStart = acceptLifecycleIntent(table.table, {
      instanceId: startable.id,
      operation: "start",
      requestId: "req-start-1b",
    });
    expect(duplicateStart.accepted).toBe(false);
    expect(duplicateStart.reason).toBe("duplicate");

    const otherStart = acceptLifecycleIntent(table.table, {
      instanceId: other.id,
      operation: "start",
      requestId: "req-start-2",
      baselineLifecycleState: "closed",
    });
    expect(otherStart.accepted).toBe(true);

    const stop = acceptLifecycleIntent(otherStart.table, {
      instanceId: startable.id,
      operation: "stop",
      requestId: "req-stop-1",
      baselineLifecycleState: "closed",
    });
    expect(stop.accepted).toBe(true);
    expect(stop.intent?.localRevision).toBe(2);
    expect(instanceRuntimeState(startable, stop.table)).toBe("stopping");
    expect(instanceRuntimeState(other, stop.table)).toBe("starting");
    expect(shouldApplyLifecycleMutationFeedback(stop.table, {
      instanceId: startable.id,
      requestId: "req-start-1",
      localRevision: 1,
    })).toBe(false);
    expect(shouldApplyLifecycleMutationFeedback(stop.table, {
      instanceId: startable.id,
      requestId: "req-stop-1",
      localRevision: 2,
    })).toBe(true);

    const blockedStart = acceptLifecycleIntent(stop.table, {
      instanceId: startable.id,
      operation: "start",
      requestId: "req-start-late",
    });
    expect(blockedStart.accepted).toBe(false);
    expect(blockedStart.reason).toBe("blocked");

    const restartStop = acceptLifecycleIntent({}, {
      instanceId: restarting.id,
      operation: "restart",
      requestId: "req-restart-1",
      baselineLifecycleState: "running",
    });
    const restartThenStop = acceptLifecycleIntent(restartStop.table, {
      instanceId: restarting.id,
      operation: "stop",
      requestId: "req-stop-restart",
      baselineLifecycleState: "running",
    });
    expect(canStopInstance(restarting, restartStop.table)).toBe(true);
    expect(restartThenStop.accepted).toBe(true);
    expect(instanceRuntimeState(restarting, restartThenStop.table)).toBe("stopping");
    expect(canStopInstance(restarting, restartThenStop.table)).toBe(false);
  });

  it("keeps a stop intent through a late start success or error after the row is already closed", () => {
    const startable = instance({ id: "main", kind: "main", branch: "main", current: true });
    const started = acceptLifecycleIntent({}, {
      instanceId: startable.id,
      operation: "start",
      requestId: "start-old",
      baselineLifecycleState: "closed",
    });
    const stopped = acceptLifecycleIntent(started.table, {
      instanceId: startable.id,
      operation: "stop",
      requestId: "stop-now",
      baselineLifecycleState: "closed",
    });
    const lateStart = {
      instanceId: startable.id,
      requestId: "start-old",
      localRevision: started.intent?.localRevision,
    };

    expect(shouldApplyLifecycleMutationFeedback(stopped.table, lateStart)).toBe(false);
    expect(shouldApplyLifecycleMutationFeedback(stopped.table, {
      instanceId: startable.id,
      requestId: "stop-now",
      localRevision: stopped.intent?.localRevision,
    })).toBe(true);
    expect(settleLifecycleIntentTable(stopped.table, [startable])).toEqual(stopped.table);
    expect(instanceRuntimeState(startable, stopped.table)).toBe("stopping");
  });

  it("does not globally disable stop while a start is in flight", () => {
    expect(panelSource).toContain("const startBusy");
    expect(panelSource).toContain("const stopBusy");
    expect(panelSource).toContain("isDisabled={!stoppable}");
    expect(panelSource).toContain("isDisabled={stopBusy}\n            isPending={stopBusy}");
    expect(panelSource).not.toContain("isDisabled={startBusy || stopBusy || admissionBlocked}");
    expect(panelSource).not.toContain("disabled: lifecyclePending || inFlight");
    expect(panelSource).not.toContain("isDisabled={lifecyclePending || startBusy || stopBusy}");
    const dispatch = panelSource.slice(panelSource.indexOf("const dispatchOpen ="), panelSource.indexOf("const canRecover ="));
    expect(dispatch).toContain("shouldHoldOpenClickGuard(instanceRuntimeState(item, pendingOperation))");
    expect(dispatch).toContain("|| isAdmissionBlocked(item) || openClickGuardsRef.current.has(item.id)");
    expect(dispatch).not.toContain("lifecyclePending");
    expect(panelSource).not.toContain("if (clickGuardRef.current || startBusy)");
    expect(panelSource).not.toContain("if (clickGuardRef.current || lifecyclePending || inFlight)");
  });

  it("keeps Stop on the same button while a start is in flight", () => {
    const startable = instance({ id: "worktree:startable", shortName: "startable" });
    expect(panelSource).toContain("const inFlightStart = building || startingOrRestarting");
    expect(panelSource).toContain("const singleLifecycleButton = inFlightStart || stopBusy");
    expect(panelSource).toContain("const showRowStop = stoppable && !singleLifecycleButton");
    expect(panelSource).toContain("{inFlightStart ? (");
    expect(panelSource).toContain("onPress={() => askBatchStop([item.id], \"stop\")}");
    expect(panelSource).toMatch(/\{inFlightStart \? \([\s\S]{0,900}?icon=\{stoppable \? <LoaderCircle[\s\S]{0,500}?\{labels\.stop\}/);
    expect(panelSource).not.toMatch(/\{inFlightStart \? \([\s\S]{0,900}?\{openLabel\}/);
    expect(panelSource).not.toContain("{ id: \"stop\"");
    expect(panelSource).toContain("<VActionGroup");
    expect(canStopInstance(startable, { instanceId: startable.id, operation: "start" })).toBe(true);
  });

  it("releases the Open window click guard when the row is not actually starting", () => {
    expect(shouldHoldOpenClickGuard("starting")).toBe(true);
    expect(shouldHoldOpenClickGuard("restarting")).toBe(true);
    expect(shouldHoldOpenClickGuard("stopping")).toBe(true);
    expect(shouldHoldOpenClickGuard("stopped")).toBe(false);
    expect(shouldHoldOpenClickGuard("failed")).toBe(false);
    expect(shouldHoldOpenClickGuard("running")).toBe(false);
    expect(panelSource).toContain("shouldHoldOpenClickGuard(instanceRuntimeState(item, pendingOperation))");
    expect(panelSource).not.toContain("if (!lifecyclePending && !hasActiveLifecyclePending(pendingOperation))");
    expect(panelSource).toContain("openClickGuardsRef.current.delete(item.id)");
  });

  it("treats an empty intent table as not pending so Open window can retry after a rejected start", () => {
    const startable = instance({ id: "main", kind: "main", branch: "main", current: true });
    expect(hasActiveLifecyclePending(undefined)).toBe(false);
    expect(hasActiveLifecyclePending({})).toBe(false);
    expect(hasActiveLifecyclePending({
      instanceId: startable.id,
      operation: "start",
      baselineLifecycleState: "closed",
    })).toBe(true);
    const started = acceptLifecycleIntent({}, {
      instanceId: startable.id,
      operation: "start",
      requestId: "req-start-guard",
      baselineLifecycleState: "closed",
    });
    expect(started.accepted).toBe(true);
    expect(hasActiveLifecyclePending(started.table)).toBe(true);
    expect(hasActiveLifecyclePending(settleLifecycleIntentTable({}, [startable]))).toBe(false);
    expect(lifecycleIntentRejectMessage("duplicate", true)).toBe("启动已在进行中");
    expect(lifecycleIntentRejectMessage("blocked", false)).toBe("Wait for the current operation to finish before starting");
    expect(panelSource).toContain("shouldHoldOpenClickGuard");
    expect(panelSource).toContain("outcome.accepted === false");
    expect(panelSource).toContain("lifecycleIntentRejectMessage");
  });

  it("keeps the original workbench label on the button while a frontend build gates the start", () => {
    const building = instance({
      id: "worktree:building",
      shortName: "building",
      runtime: {
        ...instance().runtime,
        lifecycleState: "building",
        phase: "building",
        observedState: "building",
      },
    });
    expect(instanceRuntimeState(building)).toBe("building");
    // The start IPC blocks for the whole frontend build, so the accepted
    // start intent stays active while the payload already reports building;
    // payload truth must win over the optimistic starting label or the whole
    // build window renders as 正在启动 again.
    const startIntent = { instanceId: "worktree:building", operation: "start" as const };
    expect(instanceRuntimeState(building, startIntent)).toBe("building");
    expect(
      instanceRuntimeState(building, { instanceId: "worktree:building", operation: "restart" as const })
    ).toBe("building");
    // The status column still reads 构建中. The row button says Stop.
    expect(instanceRuntimeStateLabel("building", true)).toBe("构建中");
    expect(instanceRuntimeStateLabel("building", false)).toBe("Building");
    expect(shouldHoldOpenClickGuard("building")).toBe(true);
    expect(canRequestOpenInstance(building)).toBe(false);
    expect(canStartInstance(building)).toBe(false);
    expect(groupBranchInstances([building]).running.map((item) => item.id)).toEqual(["worktree:building"]);
    expect(groupBranchInstances([building]).attention).toEqual([]);
    // The one in-flight button spins and says Stop. The long build explanation stays in the title.
    expect(panelSource).toContain("const showOpen = canRequestOpenInstance(item, pendingOperation) || startBusy || stopBusy");
    expect(panelSource).toContain("{inFlightStart ? (");
    expect(panelSource).toMatch(/\{inFlightStart \? \([\s\S]{0,900}?icon=\{stoppable \? <LoaderCircle[\s\S]{0,500}?\{labels\.stop\}/);
    expect(panelSource).not.toContain("{startBusy || stopBusy ? instanceRuntimeStateLabel(state, zh) : openLabel}");
    expect(panelSource).toContain("stoppable ? `${labels.buildingHint} ${labels.cancelStartHint}` : labels.buildingHint");
    expect(panelSource).toContain("buildingHint: \"前端代码有更新，正在构建新版本，约需几分钟。\"");
    expect(panelSource).toContain("buildingHint: \"The frontend has updates and a new build is running. This takes a few minutes.\"");
    // Build state keeps the row out of attention and out of cleanup.
    expect(panelSource).toContain("disabled: cleanupMutation.isPending || building || startingOrRestarting || stopBusy");
  });

  it("does not return to 正在启动 after the frontend build step", () => {
    resetInstanceProgressForTests();
    const id = "worktree:progress";
    const closed = instance({
      id,
      runtime: { ...instance().runtime, lifecycleState: "closed" },
    });
    const building = instance({
      id,
      runtime: { ...instance().runtime, lifecycleState: "building", phase: "building" },
    });
    const starting = instance({
      id,
      runtime: { ...instance().runtime, lifecycleState: "starting", phase: "opening" },
    });
    const pending = { instanceId: id, operation: "start" as const };
    expect(instanceRuntimeState(closed, pending)).toBe("starting");
    expect(instanceProgressLabel(closed, "starting", true)).toBe("构建中");
    expect(instanceProgressLabel(building, "building", true)).toBe("构建中");
    expect(instanceRuntimeState(starting, pending)).toBe("starting");
    expect(instanceProgressLabel(starting, "starting", true)).toBe("正在打开");
    expect(instanceProgressLabel(starting, "starting", false)).toBe("Opening");
    const running = instance({
      id,
      runtime: { ...instance().runtime, lifecycleState: "running" },
    });
    expect(instanceProgressLabel(running, "running", true)).toBe("正常运行");
    const again = instance({
      id,
      runtime: { ...instance().runtime, lifecycleState: "starting", phase: "opening" },
    });
    expect(instanceProgressLabel(again, "starting", true)).toBe("正在启动");
    resetInstanceProgressForTests();
  });

  it("keeps the optimistic starting label for a starting payload with a start intent", () => {
    // Regression: only the building payload overrides the pending intent; a
    // payload that already started keeps the existing optimistic semantics.
    const starting = instance({
      id: "worktree:starting",
      shortName: "starting",
      runtime: {
        ...instance().runtime,
        lifecycleState: "starting",
        phase: "opening",
        observedState: "starting",
      },
    });
    expect(instanceRuntimeState(starting, { instanceId: "worktree:starting", operation: "start" })).toBe("starting");
    expect(instanceRuntimeState(starting)).toBe("starting");
    expect(instanceRuntimeStateLabel("starting", true)).toBe("正在启动");
  });

  it("shows a retired checkout as retired on the row and in the detail", () => {
    const retired = instance({ kind: "retired", branch: "codex/old", shortName: "retired+codex/old" });
    expect(instanceVisibleStatusLabel(retired, "stopped", true)).toBe("已退役");
    expect(instanceVisibleStatusLabel(retired, "stopped", false)).toBe("Retired");
    expect(instanceVisibleStatusLabel(instance({ kind: "worktree" }), "stopped", true)).toBe("已停止");
    expect(panelSource).toContain("instanceProgressLabel(item, state, zh)");
    expect(detailSource).toContain("instanceProgressLabel(item, state, zh)");
    expect(detailSource).toContain("instanceVisibleStatusLabel(item, state, zh)");
    expect(detailSource).not.toContain("instanceRuntimeStateLabel(state, zh)");
  });
});
