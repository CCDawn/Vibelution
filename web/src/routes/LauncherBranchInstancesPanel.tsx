import { GitBranch, Ellipsis, LoaderCircle, Search } from "lucide-react";
import { type ReactNode, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { getLauncherCleanupMergeStatus, requestBranchInstanceCleanup, type LauncherBranchInstance } from "../api/launcher";
import { VActionGroup, VButton, VCheckbox, VConfirmDialog, VDenseTable, VEmptyState, VNativeInput, VStateSurface, VStringSelect, VDropdownMenu, VTooltip, type VDenseTableColumn } from "../components/vui";
import type { LauncherOperation } from "../api/types";
import { LauncherRestartDialog } from "./LauncherRestartDialog";
import { LauncherBranchStatusHelp } from "./LauncherBranchStatusHelp";
import {
  BRANCH_INSTANCE_TABLE_ACTIONS_WIDTH,
  BRANCH_INSTANCE_TABLE_GIT_WIDTH,
  BRANCH_INSTANCE_TABLE_SELECT_WIDTH,
  BRANCH_INSTANCE_TABLE_STATE_WIDTH,
  branchInstanceTableRequiredWidth,
  resolveBranchInstanceListLayout,
  type BranchInstanceListLayout,
  canRequestOpenInstance,
  canForceStopInstance,
  canStopInstance,
  forceStopTier,
  cleanupRiskLabels,
  filterBranchInstances,
  formatAdmissionReason,
  formatGitStatus,
  groupBranchInstances,
  instanceRuntimeState,
  instanceRuntimeStateLabel,
  instanceProgressLabel,
  instanceStopLabel,
  instanceWindowOpen,
  isAdmissionBlocked,
  isCleanupEligible,
  isDirtyUnknown,
  overlayCleanupMergeStatus,
  lifecycleIntentRejectMessage,
  summarizeLifecycleFeedback,
  shouldHoldOpenClickGuard,
  workbenchOpenAction,
  type InstanceListFilters,
  type LifecyclePendingInput,
  type LifecycleRequestOutcome,
} from "./LauncherBranchInstancesPanel.model";
import styles from "./LauncherBranchInstancesPanel.styles";
import { LauncherBranchDetailPanel, launcherBranchDisplayName } from "./LauncherBranchDetailPanel";

const useBrowserLayoutEffect = typeof window === "undefined" ? useEffect : useLayoutEffect;

type LauncherBranchInstancesCopy = {
  branchInstances: string;
  branchInstancesHint: string;
  branchColumn: string;
  instanceState: string;
  instanceKind: string;
  instancePath: string;
  currentInstance: string;
  legacyCheckout: string;
  retiredCheckout: string;
  notCheckedOut: string;
};

type LauncherBranchInstancesPanelProps = {
  copy: LauncherBranchInstancesCopy;
  headerAction?: ReactNode;
  items: LauncherBranchInstance[];
  selectedId: string;
  onSelect: (id: string) => void;
  pendingOperation?: LifecyclePendingInput;
  launcherTitle?: string;
  launcherOnline?: boolean;
  launcherReading?: boolean;
  listLoading?: boolean;
  listError?: string;
  lifecyclePending?: boolean;
  onLifecycle?: (
    instanceId: string,
    operation: Extract<LauncherOperation, "start" | "restart" | "stop" | "force-stop">,
  ) => LifecycleRequestOutcome | void;
  refreshInstance: (id: string) => Promise<LauncherBranchInstance | undefined>;
  onStopMany?: (instanceIds: string[]) => void;
  rowFeedback?: {
    instanceId: string;
    tone: "error" | "info";
    message: string;
  } | null;
};

type BranchTableTab = "all" | "running" | "attention" | "startable" | "retired";

function isZhCopy(copy: LauncherBranchInstancesCopy): boolean {
  return !/^Branch/.test(copy.branchInstances);
}

export function LauncherBranchInstancesPanel({
  copy,
  headerAction,
  items,
  onSelect,
  pendingOperation,
  launcherTitle,
  launcherOnline = false,
  launcherReading = false,
  listLoading = false,
  listError,
  lifecyclePending = false,
  onLifecycle,
  refreshInstance,
  onStopMany,
  rowFeedback = null,
}: LauncherBranchInstancesPanelProps) {
  const queryClient = useQueryClient();
  const zh = isZhCopy(copy);
  const labels = zh
    ? {
        all: "全部",
        allHint: "已打开的分支实例",
        running: "正在运行",
        runningHint: "后端或窗口仍活着的实例",
        attention: "需要处理",
        attentionHint: "启动失败或卡住，关闭后可以重新启动，保留本地工作区",
        startable: "可启动",
        startableHint: "本地工作区已就绪，当前未运行",
        controlWindow: "Launcher 控制窗口",
        online: "在线",
        reading: "读取中",
        offline: "未连接",
        emptyAll: "当前没有可显示的分支",
        emptyRunning: "当前没有运行中的分支",
        emptyAttention: "当前没有需要处理的实例",
        emptyStartable: "当前没有可启动的分支",
        globalEmptyTitle: "还没有分支实例",
        globalEmptyHint: "为分支创建本地工作区后，它会出现在这里。这里的操作只影响本机。",
        listLoadingTitle: "正在读取分支实例",
        filteredEmptyTitle: "没有匹配的分支",
        filteredEmptyHint: "试试清除搜索，或关闭未提交 / 未合入筛选。",
        clearSearch: "清除搜索与筛选",
        cleanup: "清理",
        cleanupSelected: "清理所选",
        cleanupConfirmTitle: "确认清理分支实例",
        cleanupConfirmHint: "只删除本地工作区和本地分支，远端分支会保留。",
        previous: "上一页",
        next: "下一页",
        selectPage: "选择当前列表可清理项",
        actions: "操作",
        frontendMode: "前端模式",
        workbench: "Workbench 窗口",
        git: "Git",
        reason: "原因",
        readiness: "启动准备",
        ready: "可以启动",
        startWorkbench: "启动工作台",
        openWorkbench: "打开工作台",
        switchWorkbench: "切换到工作台",
        switchWorkbenchHint: "回到已经打开的工作台窗口。这一步不会更新代码。",
        recoverWorkbench: "重启以恢复",
        recoverWorkbenchHint: "恢复将先保存当前任务记录，再重启工作台。",
        retryStart: "重试启动",
        stop: "停止",
        forceStop: "强制停止",
        forceStopHint: "仅在普通停止无效时使用，未保存的进度可能丢失",
        forceStopStaleHint: "状态可能过期，将按真实进程核对处理",
        close: "关闭",
        stopAll: "停止全部",
        closeAll: "全部关闭",
        stopConfirmTitle: "确认停止这些工作台",
        closeConfirmTitle: "确认关闭这些实例",
        stopConfirmHint: "会停止后端并关闭窗口，保留本地工作区和未提交的改动。",
        search: "搜索分支",
        searchPlaceholder: "搜索分支、路径…",
        filterDirty: "未提交",
        filterUnmerged: "未合入",
        noRisk: "无额外风险提示",
        pending: "正在清理所选实例…",
        done: "清理完成",
        failed: "部分实例未能清理",
        cleanupMetadataError: "暂时无法确认是否已合入 main。",
        cleanupMergeChecking: "正在确认是否已合入 main",
        retryMetadata: "重新确认",
        buildingHint: "前端代码有更新，正在构建新版本，约需几分钟。",
        cancelStartHint: "停止这次尚未完成的启动。",
      }
    : {
        all: "All",
        allHint: "Checked-out branch instances",
        running: "Running",
        runningHint: "Instances whose backend or window is still alive",
        attention: "Needs attention",
        attentionHint: "Failed or stuck instances. Close returns them to Ready to start without deleting the worktree",
        startable: "Ready to start",
        startableHint: "Checked-out worktrees with no active runtime signal",
        controlWindow: "Launcher control window",
        online: "Online",
        reading: "Reading",
        offline: "Disconnected",
        emptyAll: "No branches to show",
        emptyRunning: "No branch is currently running",
        emptyAttention: "No instance needs attention",
        emptyStartable: "No branch is currently ready to start",
        globalEmptyTitle: "No branch instances yet",
        globalEmptyHint: "Checked-out branch worktrees appear here. Branch actions only affect the local workspace.",
        listLoadingTitle: "Reading branch instances",
        filteredEmptyTitle: "No matching branches",
        filteredEmptyHint: "Try clearing the search or turning off the Uncommitted / Not merged filters.",
        clearSearch: "Clear search and filters",
        cleanup: "Clean up",
        cleanupSelected: "Clean up selected",
        cleanupConfirmTitle: "Confirm branch cleanup",
        cleanupConfirmHint: "This deletes local worktrees and local branches only. Remotes are not deleted.",
        previous: "Previous",
        next: "Next",
        selectPage: "Select cleanable items in this list",
        actions: "Actions",
        frontendMode: "Frontend mode",
        workbench: "Workbench window",
        git: "Git",
        reason: "Reason",
        readiness: "Readiness",
        ready: "Ready to start",
        startWorkbench: "Start workbench",
        openWorkbench: "Open workbench",
        switchWorkbench: "Switch to workbench",
        switchWorkbenchHint: "Bring the open workbench window forward. This does not update code.",
        recoverWorkbench: "Restart to recover",
        recoverWorkbenchHint: "Recovery saves the current task record before restarting the workbench.",
        retryStart: "Retry start",
        stop: "Stop",
        forceStop: "Force stop",
        forceStopHint: "Use when normal Stop cannot settle",
        forceStopStaleHint: "State may be stale; verified against the real process",
        close: "Close",
        stopAll: "Stop all",
        closeAll: "Close all",
        stopConfirmTitle: "Confirm stopping these workbenches",
        closeConfirmTitle: "Confirm closing these instances",
        stopConfirmHint: "This stops backends and closes windows. Worktrees and uncommitted changes are kept.",
        search: "Search branches",
        searchPlaceholder: "Search branch or path…",
        filterDirty: "Uncommitted",
        filterUnmerged: "Not merged",
        noRisk: "No extra risk listed",
        pending: "Cleaning selected instances…",
        done: "Cleanup finished",
        failed: "Some instances could not be cleaned",
        cleanupMetadataError: "Could not check whether these commits are in main.",
        cleanupMergeChecking: "Checking whether these commits are in main",
        retryMetadata: "Check again",
        buildingHint: "The frontend has updates and a new build is running. This takes a few minutes.",
        cancelStartHint: "Stop this start before it finishes.",
      };

  const [activeTab, setActiveTab] = useState<BranchTableTab>("all");
  const [showMore, setShowMore] = useState(false);
  const [query, setQuery] = useState("");
  const [filters, setFilters] = useState<InstanceListFilters>({});
  const [detailId, setDetailId] = useState<string | null>(null);
  const [recoveryTarget, setRecoveryTarget] = useState<LauncherBranchInstance | null>(null);
  const [forceStopId, setForceStopId] = useState<string | null>(null);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [pendingIds, setPendingIds] = useState<string[] | null>(null);
  const [batchStopIds, setBatchStopIds] = useState<string[] | null>(null);
  const [batchStopKind, setBatchStopKind] = useState<"stop" | "close">("stop");
  const [notice, setNotice] = useState("");
  const [noticeTone, setNoticeTone] = useState<"neutral" | "error">("neutral");
  const [openReject, setOpenReject] = useState<{ id: string; reason: "duplicate" | "blocked" } | null>(null);
  const openClickGuardsRef = useRef(new Set<string>());
  const [listHost, setListHost] = useState<HTMLDivElement | null>(null);
  const [listWidth, setListWidth] = useState<number | null>(null);
  useBrowserLayoutEffect(() => {
    if (!listHost) {
      return;
    }
    const updateWidth = (nextWidth: number) => {
      if (Number.isFinite(nextWidth) && nextWidth > 0) {
        setListWidth((current) => (current === nextWidth ? current : nextWidth));
      }
    };
    const measure = () => {
      updateWidth(listHost.clientWidth || listHost.getBoundingClientRect().width);
    };
    measure();
    if (typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", measure);
      return () => window.removeEventListener("resize", measure);
    }
    const observer = new ResizeObserver((entries) => {
      const entryWidth = entries[0]?.contentRect?.width;
      if (typeof entryWidth === "number" && Number.isFinite(entryWidth) && entryWidth > 0) {
        updateWidth(entryWidth);
      } else {
        measure();
      }
    });
    observer.observe(listHost);
    return () => observer.disconnect();
  }, [listHost]);
  const metadataTargets = useMemo(() => {
    const wanted = new Set<string>();
    if (filters.unmerged) {
      for (const item of items) {
        wanted.add(item.id);
      }
    }
    for (const id of pendingIds ?? []) {
      wanted.add(id);
    }
    if (wanted.size === 0) {
      return [];
    }
    return items
      .filter((item) => wanted.has(item.id))
      .map((item) => ({ id: item.id, head: item.head || "" }));
  }, [filters.unmerged, items, pendingIds]);
  const cleanupMetadataQuery = useQuery({
    queryKey: ["launcher", "branch-cleanup-merge", metadataTargets.map((item) => `${item.id}:${item.head}`).join("\n")],
    queryFn: () => getLauncherCleanupMergeStatus(metadataTargets),
    enabled: metadataTargets.length > 0,
    staleTime: 30_000,
  });
  const waitingUnmergedMetadata = Boolean(filters.unmerged) && cleanupMetadataQuery.isPending;
  const waitingCleanupConfirmMetadata = Boolean(pendingIds?.length) && metadataTargets.length > 0 && !cleanupMetadataQuery.isSuccess;
  // Merge status is the only warning layer before deleting an unmerged
  // branch, so a failed metadata read keeps confirm disabled — but it must
  // surface an error with a retry instead of spinning forever.
  const cleanupConfirmMetadataFailed = Boolean(pendingIds?.length) && cleanupMetadataQuery.isError;
  const annotatedItems = useMemo(
    () => overlayCleanupMergeStatus(items, cleanupMetadataQuery.data?.items),
    [cleanupMetadataQuery.data?.items, items],
  );

  const visibleItems = useMemo(
    () => filterBranchInstances(annotatedItems, query, filters, pendingOperation),
    [annotatedItems, filters, pendingOperation, query],
  );
  const grouped = useMemo(() => groupBranchInstances(visibleItems, pendingOperation), [pendingOperation, visibleItems]);
  const allItems = useMemo(
    () => [...grouped.running, ...grouped.attention, ...grouped.startable, ...grouped.maintenance]
      .filter((item) => item.kind !== "retired")
      .sort((a, b) => Number(b.current || b.kind === "main") - Number(a.current || a.kind === "main")),
    [grouped],
  );
  const eligibleItems = useMemo(() => visibleItems.filter(isCleanupEligible), [visibleItems]);
  const priorityItems = allItems.filter((item) => item.current || item.kind === "main" || instanceRuntimeState(item, pendingOperation) !== "stopped");
  const defaultItems = priorityItems.length ? priorityItems : allItems.slice(0, 1);
  const activeRows = activeTab === "all" ? (query.trim() ? [...allItems, ...visibleItems.filter((item) => item.kind === "retired")] : showMore ? allItems : defaultItems) : activeTab === "running" ? grouped.running : activeTab === "attention" ? grouped.attention : activeTab === "retired" ? visibleItems.filter((item) => item.kind === "retired") : grouped.startable;
  const hasSelectableRows = activeRows.some(isCleanupEligible);
  const hasGitStatus = (item: LauncherBranchInstance) => item.dirty || isDirtyUnknown(item) || item.mergedToMain === false;
  const hasGitStatusColumn = activeRows.some(hasGitStatus);
  const listLayout = resolveBranchInstanceListLayout(
    listWidth,
    branchInstanceTableRequiredWidth({ selectable: hasSelectableRows, git: hasGitStatusColumn }),
  );
  const hiddenCount = allItems.length - defaultItems.length;
  const displayName = (item: LauncherBranchInstance) => {
    const full = launcherBranchDisplayName(item);
    const short = full.replace(/^codex\//, "");
    return short !== full && !items.some((other) => other.id !== item.id && launcherBranchDisplayName(other).replace(/^codex\//, "") === short) ? short : full;
  };
  useEffect(() => {
    const guards = openClickGuardsRef.current;
    for (const id of [...guards]) {
      const item = annotatedItems.find((candidate) => candidate.id === id);
      if (!item || !shouldHoldOpenClickGuard(instanceRuntimeState(item, pendingOperation))) {
        guards.delete(id);
      }
    }
  }, [annotatedItems, pendingOperation]);
  useEffect(() => {
    if (!openReject) {
      return;
    }
    const item = annotatedItems.find((candidate) => candidate.id === openReject.id);
    if (item && instanceRuntimeState(item, pendingOperation) === "starting") {
      setOpenReject(null);
    }
  }, [annotatedItems, openReject, pendingOperation]);
  const knownIds = useMemo(() => new Set(items.map((item) => item.id)), [items]);
  const cleanupSelected = selectedIds.filter((id) => knownIds.has(id) && eligibleItems.some((item) => item.id === id));
  const pageEligible = activeRows.filter(isCleanupEligible);
  const pageSelectedCount = pageEligible.filter((item) => cleanupSelected.includes(item.id)).length;
  const allPageSelected = pageEligible.length > 0 && pageSelectedCount === pageEligible.length;
  const pendingItems = pendingIds ? annotatedItems.filter((item) => pendingIds.includes(item.id)) : [];
  const batchStopItems = batchStopIds ? annotatedItems.filter((item) => batchStopIds.includes(item.id)) : [];
  const batchStopPending = batchStopItems.some((item) => instanceRuntimeState(item, pendingOperation) === "stopping");

  const cleanupMutation = useMutation({
    mutationFn: (instanceIds: string[]) => requestBranchInstanceCleanup(instanceIds, true),
    onSuccess: (payload) => {
      const failed = [...payload.failed, ...payload.skipped];
      setNotice(failed.length > 0 ? `${labels.failed}：${failed.map((item) => launcherBranchDisplayName(item)).join("、")}` : labels.done);
      setNoticeTone(failed.length > 0 ? "error" : "neutral");
      setSelectedIds((current) => current.filter((id) => !payload.cleaned.some((item) => item.id === id)));
      void queryClient.invalidateQueries({ queryKey: ["launcher", "branch-instances"] });
    },
    onError: (error) => {
      setNotice(error instanceof Error ? error.message : labels.failed);
      setNoticeTone("error");
    },
    onSettled: () => {
      setPendingIds(null);
    },
  });

  const toggleSelected = (item: LauncherBranchInstance, next: boolean) => {
    if (!isCleanupEligible(item)) {
      return;
    }
    setSelectedIds((current) => {
      if (next) {
        return current.includes(item.id) ? current : [...current, item.id];
      }
      return current.filter((id) => id !== item.id);
    });
  };

  const togglePage = (next: boolean) => {
    const pageIds = pageEligible.map((item) => item.id);
    setSelectedIds((current) => {
      if (next) {
        return [...new Set([...current, ...pageIds])];
      }
      return current.filter((id) => !pageIds.includes(id));
    });
  };

  const askCleanup = (ids: string[]) => {
    const eligible = items.filter((item) => ids.includes(item.id) && isCleanupEligible(item)).map((item) => item.id);
    if (eligible.length === 0) {
      return;
    }
    setNotice("");
    setPendingIds(eligible);
  };

  const askBatchStop = (ids: string[], kind: "stop" | "close") => {
    const eligible = items.filter((item) => ids.includes(item.id) && canStopInstance(item, pendingOperation)).map((item) => item.id);
    if (eligible.length === 0) {
      return;
    }
    setBatchStopKind(kind);
    setBatchStopIds(eligible);
  };

  const clearSearch = () => {
    setQuery("");
    setFilters({});
    setActiveTab("all");
  };

  const dispatchOpen = (item: LauncherBranchInstance, recovering: boolean) => {
    if (shouldHoldOpenClickGuard(instanceRuntimeState(item, pendingOperation)) || isAdmissionBlocked(item) || openClickGuardsRef.current.has(item.id)) {
      return;
    }
    openClickGuardsRef.current.add(item.id);
    try {
      const outcome = onLifecycle?.(item.id, recovering ? "restart" : "start");
      if (outcome && outcome.accepted === false) {
        openClickGuardsRef.current.delete(item.id);
        setOpenReject({ id: item.id, reason: outcome.reason });
        return;
      }
      setOpenReject((current) => (current?.id === item.id ? null : current));
    } catch (error) {
      openClickGuardsRef.current.delete(item.id);
      throw error;
    }
  };

  const canRecover = (item: LauncherBranchInstance | undefined, target: LauncherBranchInstance) =>
    item && item.id === target.id && item.path === target.path && item.branch === target.branch
    && item.current === target.current && canRequestOpenInstance(item, pendingOperation)
    && !isAdmissionBlocked(item) && workbenchOpenAction(item, instanceRuntimeState(item, pendingOperation)) === "recover";
  const recovery = useMutation({
    mutationFn: (target: LauncherBranchInstance) => refreshInstance(target.id),
    onSuccess: (fresh, target) => {
      setRecoveryTarget(null);
      if (fresh && canRecover(fresh, target)) {
        dispatchOpen(fresh, true);
      } else {
        setNoticeTone("neutral");
        setNotice(zh ? "工作区状态已改变，未重启。请查看最新状态。" : "Workspace status changed. No restart was sent. Check the latest status.");
      }
    },
  });

  const renderLifecycleActions = (item: LauncherBranchInstance, layout: BranchInstanceListLayout = "table") => {
    const state = instanceRuntimeState(item, pendingOperation);
    const startBusy = shouldHoldOpenClickGuard(state);
    const stopBusy = state === "stopping";
    const building = state === "building";
    const startingOrRestarting = state === "starting" || state === "restarting";
    const inFlightStart = building || startingOrRestarting;
    // While a start is in flight the one button keeps a spinner and says Stop.
    // A second stop button appears only after that in-flight state finishes.
    const singleLifecycleButton = inFlightStart || stopBusy;
    const openAction = workbenchOpenAction(item, state);
    const openLabel = {
      start: labels.startWorkbench,
      open: labels.openWorkbench,
      switch: labels.switchWorkbench,
      recover: labels.recoverWorkbench,
      retry: labels.retryStart,
    }[openAction];
    const recovering = openAction === "recover";
    const admissionBlocked = isAdmissionBlocked(item);
    // Admission and reject copy still key off showOpen during in-flight
    // states. The open button itself stays hidden while one lifecycle
    // button owns the row.
    const showOpen = canRequestOpenInstance(item, pendingOperation) || startBusy || stopBusy;
    const stoppable = canStopInstance(item, pendingOperation);
    const showRowStop = stoppable && !singleLifecycleButton;
    // Reachability (confirm dialog + dispatch) stays with canForceStopInstance.
    // In a narrow list, move force stop away from routine actions. The row menu
    // still identifies the target, and the dialog confirms it before dispatch.
    const forceStopTierValue = forceStopTier(item, pendingOperation);
    const forceStopMenuOnly = canForceStopInstance(item) && forceStopTierValue === "menu";
    const showForceStop = canForceStopInstance(item) && (forceStopTierValue === "danger" || forceStopTierValue === "secondary");
    const showForceStopInline = showForceStop && !singleLifecycleButton && layout === "table";
    const forceStopInMenu = forceStopMenuOnly || (showForceStop && !showForceStopInline);
    const feedback = rowFeedback?.instanceId === item.id ? rowFeedback : null;
    return (
      <div className={layout === "list" ? styles.actionStackList : styles.actionStack}>
      <VActionGroup
        ariaLabel={labels.actions}
        aria-busy={building || startingOrRestarting || stopBusy || undefined}
        className={layout === "list" ? styles.actionButtonsList : styles.actionButtons}
        onClick={(event) => event.stopPropagation()}
        onKeyDown={(event) => event.stopPropagation()}
      >
        {inFlightStart ? (
          <VButton
            type="button"
            aria-label={`${labels.stop} ${launcherBranchDisplayName(item)}`}
            variant="secondary"
            density="compact"
            isDisabled={!stoppable}
            isPending={!stoppable}
            icon={stoppable ? <LoaderCircle size={14} strokeWidth={2.25} className={styles.pendingIcon} aria-hidden="true" /> : undefined}
            title={building
              ? (stoppable ? `${labels.buildingHint} ${labels.cancelStartHint}` : labels.buildingHint)
              : (stoppable ? labels.cancelStartHint : undefined)}
            onPress={() => askBatchStop([item.id], "stop")}
          >
            {labels.stop}
          </VButton>
        ) : null}
        {stopBusy ? (
          <VButton
            type="button"
            aria-label={`${instanceRuntimeStateLabel(state, zh)} ${launcherBranchDisplayName(item)}`}
            variant="secondary"
            density="compact"
            isDisabled={stopBusy}
            isPending={stopBusy}
          >
            {instanceRuntimeStateLabel(state, zh)}
          </VButton>
        ) : null}
        {showOpen && !singleLifecycleButton ? (
          <VButton
            type="button"
            aria-label={`${openLabel} ${launcherBranchDisplayName(item)}`}
            variant={detailId === item.id || item.current ? "primary" : "secondary"}
            density="compact"
            isDisabled={admissionBlocked}
            title={recovering ? labels.recoverWorkbenchHint : openAction === "switch" ? labels.switchWorkbenchHint : undefined}
            onPress={() => {
              if (recovering) {
                recovery.reset();
                setRecoveryTarget(item);
              } else {
                dispatchOpen(item, false);
              }
            }}
          >
            {openLabel}
          </VButton>
        ) : null}
        {showOpen && !building && admissionBlocked ? (
          <span className={styles.errorReason}>{formatAdmissionReason(item, zh)}</span>
        ) : null}
        {showOpen && !building && openReject?.id === item.id ? (
          <span className={styles.errorReason}>{lifecycleIntentRejectMessage(openReject.reason, zh)}</span>
        ) : null}
        {/* A running row keeps Stop beside Open. An in-flight start already uses its one button for Stop. */}
        {showRowStop ? (
          <VButton
            type="button"
            aria-label={`${instanceStopLabel(item, zh, pendingOperation)} ${launcherBranchDisplayName(item)}`}
            variant="secondary"
            density="compact"
            onPress={() => askBatchStop([item.id], "stop")}
          >
            {instanceStopLabel(item, zh, pendingOperation)}
          </VButton>
        ) : null}
        {showForceStopInline ? (
          <VButton
            type="button"
            aria-label={`${labels.forceStop} ${launcherBranchDisplayName(item)}`}
            className={layout === "table" ? styles.forceAction : undefined}
            variant={forceStopTierValue === "danger" ? "danger" : "secondary"}
            density="compact"
            title={forceStopTierValue === "danger" ? labels.forceStopHint : labels.forceStopStaleHint}
            isDisabled={lifecyclePending}
            onPress={() => setForceStopId(item.id)}
          >
            {labels.forceStop}
          </VButton>
        ) : null}
        <VDropdownMenu aria-label={zh ? "更多操作" : "More actions"} align="end"
          trigger={<VButton isIconOnly variant="ghost" aria-label={`${launcherBranchDisplayName(item)} ${zh ? "更多操作" : "More actions"}`} icon={<Ellipsis size={16} />} />}
          items={[
            { id: "details", label: zh ? "查看详情" : "View details", onSelect: () => { onSelect(item.id); setDetailId(item.id); } },
            ...(isCleanupEligible(item) ? [{ id: "cleanup", label: labels.cleanup, danger: true, disabled: cleanupMutation.isPending || building || startingOrRestarting || stopBusy, onSelect: () => askCleanup([item.id]) }] : []),
            ...(forceStopInMenu ? [{ id: "force-stop", label: labels.forceStop, danger: true, disabled: lifecyclePending, onSelect: () => setForceStopId(item.id) }] : []),
          ]} />
      </VActionGroup>
      {feedback ? (
        <span
          className={feedback.tone === "error" ? styles.rowFeedbackError : styles.rowFeedback}
          title={feedback.message}
        >
          {summarizeLifecycleFeedback(feedback.message)}
        </span>
      ) : null}
      </div>
    );
  };

  const hasAnyItems = items.length > 0;
  const showListLoading = (listLoading && !hasAnyItems) || waitingUnmergedMetadata;
  const filteredEmpty = hasAnyItems && visibleItems.length === 0 && !waitingUnmergedMetadata;
  const activeHint = zh ? "工作区分支列表" : "Workspace branches";
  const tabEmptyText = labels.filteredEmptyTitle;
  const detailItem = annotatedItems.find((item) => item.id === detailId);
  const forceStopItem = items.find((item) => item.id === forceStopId);
  const renderGitStatus = (item: LauncherBranchInstance) => {
    const state = instanceRuntimeState(item, pendingOperation);
    if (!hasGitStatus(item)) return null;
    return (
      <LauncherBranchStatusHelp item={item} state={state} isZh={zh} kind="git">
        <span>{formatGitStatus(item, zh)}</span>
      </LauncherBranchStatusHelp>
    );
  };

  const primaryColumns: VDenseTableColumn<LauncherBranchInstance>[] = [
    {
      id: "branch",
      header: copy.branchColumn,
      width: 180,
      minWidth: 110,
      fill: true,
      render: (item: LauncherBranchInstance) => (
        <VTooltip content={`${launcherBranchDisplayName(item)} · ${item.path || item.displayPath || item.id}`} width="wide">
          <span className={styles.branchName}>{displayName(item)}{item.current ? <small className={styles.currentMarker}>{zh ? "当前" : "Current"}</small> : null}</span>
        </VTooltip>
      ),
    },
    {
      id: "state",
      header: copy.instanceState,
      width: BRANCH_INSTANCE_TABLE_STATE_WIDTH,
      minWidth: 150,
      render: (item: LauncherBranchInstance) => {
        const state = instanceRuntimeState(item, pendingOperation);
        return <div className={styles.runtimeStack}>
          <LauncherBranchStatusHelp item={item} state={state} isZh={zh} kind="runtime">
            <span className={state === "running" ? styles.runtimeRunning : state === "failed" ? styles.runtimeFailed : styles.runtimeOther}>{instanceProgressLabel(item, state, zh)}</span>
          </LauncherBranchStatusHelp>
          {state === "running" && !instanceWindowOpen(item) ? (
            // The window hint only adds information when it contradicts a live
            // backend; every other case is already conveyed by the row actions.
            <span className={styles.windowState}>{zh ? "窗口未打开" : "Window closed"}</span>
          ) : null}
        </div>;
      },
    },
    {
      id: "git",
      header: labels.git,
      width: BRANCH_INSTANCE_TABLE_GIT_WIDTH,
      minWidth: 92,
      render: renderGitStatus,
    },
    {
      id: "actions",
      header: "",
      align: "right",
      width: BRANCH_INSTANCE_TABLE_ACTIONS_WIDTH,
      minWidth: 250,
      truncate: false,
      className: styles.actionCell,
      render: renderLifecycleActions,
    },
  ];

  const selectColumn: VDenseTableColumn<LauncherBranchInstance> = {
    id: "select",
    header: (
      <VCheckbox
        aria-label={labels.selectPage}
        isSelected={allPageSelected}
        isDisabled={pageEligible.length === 0}
        onChange={togglePage}
      />
    ),
    align: "center",
    width: BRANCH_INSTANCE_TABLE_SELECT_WIDTH,
    minWidth: 36,
    resizable: false,
    truncate: false,
    className: styles.selectCell,
    render: (item: LauncherBranchInstance) =>
      isCleanupEligible(item) ? (
        <span onClick={(event) => event.stopPropagation()} onKeyDown={(event) => event.stopPropagation()}>
          <VCheckbox
            aria-label={`${labels.cleanup} ${launcherBranchDisplayName(item)}`}
            isSelected={cleanupSelected.includes(item.id)}
            onChange={(next) => toggleSelected(item, next)}
          />
        </span>
      ) : null,
  };

  return (
    <section className={styles.panel} data-vui-region="launcher-branch-instances" aria-label={copy.branchInstances}>
      {detailItem ? <LauncherBranchDetailPanel item={detailItem} zh={zh} pending={pendingOperation} actions={renderLifecycleActions(detailItem)} onBack={() => setDetailId(null)} /> : <>
      <header className={styles.panelHeader}>
        <h1 className={styles.heading}>{zh ? "项目与分支" : "Projects and branches"}</h1>
        <div className={styles.panelHeaderActions}>{launcherReading || !launcherOnline ? <span role="status" className={styles.connectionStatus}>{launcherReading ? labels.reading : labels.offline}</span> : null}{headerAction}</div>
      </header>
      <div className={styles.filterRow}>
        <div className={styles.searchField}><Search size={15} aria-hidden="true" className={styles.searchIcon} /><VNativeInput aria-label={labels.search} className={styles.searchInput} placeholder={labels.searchPlaceholder} value={query} onChange={(event) => setQuery(event.target.value)} /></div>
        {showMore ? <VStringSelect ariaLabel={zh ? "分支筛选" : "Branch filter"} value={activeTab} className={styles.filterSelect} onValueChange={(value) => setActiveTab(value as BranchTableTab)}
          options={[{value:"all",label:zh ? "可用工作区" : "Available"},{value:"running",label:labels.running},{value:"attention",label:labels.attention},{value:"startable",label:labels.startable},{value:"retired",label:zh ? "已退役" : "Retired"}]} />
        : null}
        {showMore ? <VDropdownMenu aria-label={zh ? "更多筛选" : "More filters"} align="end" trigger={<VButton variant="ghost">{zh ? "筛选" : "Filters"}{filters.dirty || filters.unmerged ? " •" : ""}</VButton>} items={[
          { id: "dirty", label: `${filters.dirty ? "✓ " : ""}${labels.filterDirty}`, onSelect: () => setFilters((current) => ({...current, dirty: !current.dirty})) },
          { id: "unmerged", label: `${filters.unmerged ? "✓ " : ""}${labels.filterUnmerged}`, onSelect: () => setFilters((current) => ({...current, unmerged: !current.unmerged})) },
          { id: "clear", label: labels.clearSearch, onSelect: clearSearch },
        ]} /> : null}
        {(hiddenCount > 0 || showMore || items.some((item) => item.kind === "retired")) ? <VButton variant="ghost" onPress={() => { setShowMore(!showMore); if (showMore) { setActiveTab("all"); setFilters({}); } }}>{showMore ? (zh ? "收起工作区" : "Show fewer") : (zh ? "更多工作区" : "More workspaces")}</VButton> : null}
        {cleanupSelected.length > 0 ? <VButton variant="danger" isDisabled={cleanupMutation.isPending} onPress={() => askCleanup(cleanupSelected)}>{labels.cleanupSelected} ({cleanupSelected.length})</VButton> : null}
        {activeTab === "running" || activeTab === "attention" ? <VButton variant="secondary" isDisabled={activeRows.every((item) => !canStopInstance(item, pendingOperation))} onPress={() => askBatchStop(activeRows.map((item) => item.id), activeTab === "running" ? "stop" : "close")}>{activeTab === "running" ? labels.stopAll : labels.closeAll}</VButton> : null}
      </div>
      {notice ? <p role="status" className={noticeTone === "error" ? styles.noticeError : styles.notice}>{notice}</p> : null}
      {listError && hasAnyItems ? <VStateSurface tone="error" className={styles.listError} title={listError} /> : null}
      {listError && !hasAnyItems ? <VStateSurface tone="error" className={styles.globalEmpty} title={listError} /> : showListLoading ? (
        <div className={styles.instanceLoading} role="status" aria-busy="true" data-loading-region="launcher-instance-rows">
          <span className={styles.srOnly}>{labels.listLoadingTitle}</span>
          {Array.from({ length: 6 }, (_, index) => (
            <div key={index} className={styles.instanceLoadingRow} aria-hidden="true">
              <span className={styles.instanceLoadingBone} />
              <span className={styles.instanceLoadingMeta} />
            </div>
          ))}
        </div>
      ) : !hasAnyItems ? <VEmptyState className={styles.globalEmpty} title={labels.globalEmptyTitle} icon={<GitBranch size={18} />}>{labels.globalEmptyHint}</VEmptyState> : filteredEmpty || activeRows.length === 0 ? <VEmptyState className={styles.globalEmpty} title={labels.filteredEmptyTitle} actions={<VButton variant="secondary" onPress={clearSearch}>{labels.clearSearch}</VButton>}>{labels.filteredEmptyHint}</VEmptyState> : (
        <div className={styles.tabBody} ref={setListHost} data-branch-instance-layout={listLayout}>
          {listLayout === "table" ? (
            <div className={styles.desktopList}><VDenseTable ariaLabel={activeHint} className={styles.statusTable} resizable rows={activeRows} emptyText={tabEmptyText} getRowKey={(item) => item.id}
              onRowClick={(item) => { onSelect(item.id); setDetailId(item.id); }}
              getRowState={(item) => ({selected: cleanupSelected.includes(item.id)})}
              columns={[...(activeRows.some(isCleanupEligible) ? [selectColumn] : []), ...primaryColumns.filter(column => column.id !== "git" || hasGitStatusColumn)]} /></div>
          ) : (
            <div className={styles.mobileList} role="list" aria-label={activeHint}>
              {activeRows.map((item) => (
                <div key={item.id} role="listitem" className={styles.mobileRow} data-branch-instance-id={item.id}>
                  <div className={styles.mobileRowHeader}>
                    {hasSelectableRows ? (isCleanupEligible(item) ? (
                      <span className={styles.mobileSelect} onClick={(event) => event.stopPropagation()} onKeyDown={(event) => event.stopPropagation()}>
                        <VCheckbox
                          aria-label={`${labels.cleanup} ${launcherBranchDisplayName(item)}`}
                          isSelected={cleanupSelected.includes(item.id)}
                          onChange={(next) => toggleSelected(item, next)}
                        />
                      </span>
                    ) : (
                      <span className={styles.mobileSelectSpacer} aria-hidden="true" />
                    )) : null}
                    <VButton
                      variant="ghost"
                      contentLayout="plain"
                      className={styles.mobileBranchButton}
                      title={launcherBranchDisplayName(item)}
                      onPress={() => { onSelect(item.id); setDetailId(item.id); }}
                    >
                      <span className={styles.mobileBranchName}>{displayName(item)}</span>
                      {item.current ? <small className={styles.currentMarker}>{zh ? "当前" : "Current"}</small> : null}
                    </VButton>
                  </div>
                  <div className={styles.mobileMeta}>
                    <div className={styles.mobileMetaItem}>{primaryColumns[1].render(item)}</div>
                    {hasGitStatus(item) ? <div className={styles.mobileGitStatus}>{renderGitStatus(item)}</div> : null}
                  </div>
                  <div className={styles.mobileActions}>{renderLifecycleActions(item, "list")}</div>
                </div>
              ))}
            </div>
          )}
        </div>
      )}
      <div className={styles.listFooter}><span>{zh ? "显示 " : "Showing "}{(!hasAnyItems && listError) || showListLoading ? "—" : activeRows.length} {zh ? "个工作区" : "workspaces"}</span></div>
      </>}
      <LauncherRestartDialog
        scope={recoveryTarget?.current ? "workbench" : "branch"}
        zh={zh}
        open={recoveryTarget !== null}
        onOpenChange={(open) => { if (!open && !recovery.isPending) setRecoveryTarget(null); }}
        title={zh ? "重启工作台以恢复连接？" : "Restart the workbench to reconnect?"}
        description={zh
          ? "窗口仍在，但工作台未正常响应。重启前会保存任务记录，正在执行的任务可能中断。"
          : "The window is open but the workbench is not responding. Restarting saves task records but may interrupt running tasks."}
        tone="danger"
        confirmLabel={zh ? "确认重启" : "Restart workbench"}
        cancelLabel={zh ? "取消" : "Cancel"}
        confirmPending={recovery.isPending}
        onConfirm={() => { if (recoveryTarget && !recovery.isPending) recovery.mutate(recoveryTarget); }}
      >
        <p className={styles.confirmName}>{recoveryTarget && launcherBranchDisplayName(recoveryTarget)}</p>
        {recovery.isError ? <p role="alert">{zh ? "无法核实工作区状态，未重启。请重试。" : "Could not verify the workspace. No restart was sent. Try again."}</p> : null}
      </LauncherRestartDialog>
      <VConfirmDialog open={forceStopId !== null} onOpenChange={(open) => { if (!open) setForceStopId(null); }} title={labels.forceStop} description={`${forceStopItem ? launcherBranchDisplayName(forceStopItem) : ""} · ${labels.forceStopHint}`} tone="danger" confirmLabel={labels.forceStop} cancelLabel={zh ? "取消" : "Cancel"} confirmDisabled={lifecyclePending || !items.some((item) => item.id === forceStopId && canForceStopInstance(item))} onConfirm={() => { if (lifecyclePending) return; const item = items.find((entry) => entry.id === forceStopId); if (item && canForceStopInstance(item)) onLifecycle?.(item.id, "force-stop"); setForceStopId(null); }} />
      <VConfirmDialog
        open={pendingIds !== null}
        onOpenChange={(open) => {
          if (!open && !cleanupMutation.isPending) {
            setPendingIds(null);
          }
        }}
        title={labels.cleanupConfirmTitle}
        description={labels.cleanupConfirmHint}
        tone="danger"
        size="md"
        confirmLabel={labels.cleanup}
        cancelLabel={zh ? "取消" : "Cancel"}
        confirmPending={cleanupMutation.isPending}
        confirmDisabled={pendingItems.length === 0 || waitingCleanupConfirmMetadata}
        onConfirm={() => {
          if (pendingIds && pendingIds.length > 0) {
            cleanupMutation.mutate(pendingIds);
          }
        }}
      >
        <ul className={styles.confirmList}>
          {cleanupConfirmMetadataFailed ? (
            <li className={styles.confirmItem}>
              <p className={styles.confirmName}>{labels.cleanupMetadataError}</p>
              <VButton
                variant="secondary"
                density="compact"
                isDisabled={cleanupMetadataQuery.isFetching}
                onPress={() => {
                  void cleanupMetadataQuery.refetch();
                }}
              >
                {labels.retryMetadata}
              </VButton>
            </li>
          ) : (
            <>
              {waitingCleanupConfirmMetadata ? (
                <li className={styles.confirmItem}>
                  <p className={styles.confirmName}>{labels.cleanupMergeChecking}</p>
                </li>
              ) : null}
              {pendingItems.map((item) => {
                const risks = cleanupRiskLabels(item, zh);
                const shownRisks = waitingCleanupConfirmMetadata ? risks : (risks.length > 0 ? risks : [labels.noRisk]);
                return (
                  <li key={item.id} className={styles.confirmItem}>
                    <p className={styles.confirmName}>{launcherBranchDisplayName(item)}</p>
                    <p className={styles.confirmPath}>{item.path || item.displayPath || item.branch || item.id}</p>
                    {shownRisks.length > 0 ? (
                      <ul className={styles.confirmRisks}>
                        {shownRisks.map((risk) => (
                          <li key={risk}>{risk}</li>
                        ))}
                      </ul>
                    ) : null}
                  </li>
                );
              })}
            </>
          )}
        </ul>
      </VConfirmDialog>

      <VConfirmDialog
        open={batchStopIds !== null}
        onOpenChange={(open) => {
          if (!open && !batchStopPending) {
            setBatchStopIds(null);
          }
        }}
        title={batchStopKind === "close" ? labels.closeConfirmTitle : labels.stopConfirmTitle}
        description={labels.stopConfirmHint}
        tone="neutral"
        size="md"
        confirmLabel={batchStopKind === "close" ? labels.close : labels.stop}
        cancelLabel={zh ? "取消" : "Cancel"}
        confirmPending={batchStopPending}
        confirmDisabled={batchStopItems.length === 0}
        onConfirm={() => {
          const eligible = batchStopItems.filter((item) => canStopInstance(item, pendingOperation)).map((item) => item.id);
          if (eligible.length > 0) {
            onStopMany?.(eligible);
            setBatchStopIds(null);
          }
        }}
      >
        <ul className={styles.confirmList}>
          {batchStopItems.map((item) => (
            <li key={item.id} className={styles.confirmItem}>
              <p className={styles.confirmName}>{launcherBranchDisplayName(item)}</p>
              <p className={styles.confirmPath}>{item.path || item.displayPath || item.branch || item.id}</p>
            </li>
          ))}
        </ul>
      </VConfirmDialog>
    </section>
  );
}
