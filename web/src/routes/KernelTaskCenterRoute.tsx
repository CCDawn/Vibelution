import "../design/route-css/workbench-secondary.tailwind.css";

import { useQuery } from "@tanstack/react-query";
import { ListChecks, RefreshCw } from "lucide-react";
import { useCallback, useMemo, useState } from "react";
import type { ReactNode } from "react";
import { useSearchParams } from "react-router-dom";

import { getKernelTaskTimeline, listKernelTasks, selectKernelTaskId } from "../api/kernel";
import { listAgentSummaries } from "../api/agents";
import { queryKeys } from "../api/queryKeys";
import type { KernelDelivery, KernelTask, KernelTimelineItem } from "../api/types";
import { WORKBENCH_LAYOUT_IDS } from "../components/layout/workbenchLayoutIds";
import {
  VActionGroup,
  VRouteLinkButton,
  VButton,
  VIconButton,
  VListDetailPage,
  VMetricStrip,
  VNativeButton,
  VSelect,
  VStateSurface,
  VStatusChip,
  VSurface,
  type VStatusTone,
} from "../components/vui";
import { useShellI18n } from "../i18n/useShellI18n";
import styles from "./KernelTaskCenterRoute.styles";
import { kernelTaskStatusLabel, kernelTaskTitle } from "./kernelTaskPresentation";
import { ProgressiveRegionSkeleton } from "./shared/ProgressiveRegionSkeleton";

const ALL_STATUS_KEY = "all";
const STATUS_OPTIONS = ["queued", "running", "succeeded", "blocked", "failed", "cancelled"];


const COPY = {
  zh: {
    title: "运行诊断",
    subtitle: "TaskLedger / WorkRun / Outcome",
    taskList: "任务",
    detail: "详情",
    taskChain: "任务链路",
    deliveryResult: "投递结果",
    lifecycleTimeline: "生命周期",
    projectionRefs: "投影引用",
    evidenceRefs: "证据引用",
    refresh: "刷新",
    status: "状态",
    allStatus: "全部状态",
    updated: "更新",
    created: "创建",
    assigned: "目标 Agent",
    outcome: "Outcome",
    workRun: "WorkRun",
    event: "Event",
    wake: "Wake",
    inbox: "Inbox",
    readModel: "Read model",
    factAuthority: "事实权威",
    viewType: "当前视图",
    projectionView: "Read model / Projection",
    directView: "Direct",
    taskHidden: "当前任务不在左侧列表中，可能被状态筛选或数量限制隐藏。",
    noTasks: "暂无 Kernel 任务",
    noMatchingTasks: "没有符合筛选条件的任务",
    loading: "读取中",
    loadFailed: "读取失败",
    noTimeline: "选择一个任务查看链路",
  },
  en: {
    title: "Runtime diagnostics",
    subtitle: "TaskLedger / WorkRun / Outcome",
    taskList: "Tasks",
    detail: "Detail",
    taskChain: "Task chain",
    deliveryResult: "Delivery result",
    lifecycleTimeline: "Lifecycle",
    projectionRefs: "Projection refs",
    evidenceRefs: "Evidence refs",
    refresh: "Refresh",
    status: "Status",
    allStatus: "All status",
    updated: "Updated",
    created: "Created",
    assigned: "Target agents",
    outcome: "Outcome",
    workRun: "WorkRun",
    event: "Event",
    wake: "Wake",
    inbox: "Inbox",
    readModel: "Read model",
    factAuthority: "Fact authority",
    viewType: "View",
    projectionView: "Read model / Projection",
    directView: "Direct",
    taskHidden: "This task is not in the left list; it may be hidden by status filtering or list limits.",
    noTasks: "No Kernel tasks",
    noMatchingTasks: "No tasks match this filter",
    loading: "Loading",
    loadFailed: "Load failed",
    noTimeline: "Select a task to inspect the chain",
  },
} as const;

function statusTone(status: string): VStatusTone {
  const normalized = String(status || "").trim().toLowerCase();
  if (normalized === "succeeded" || normalized === "delivered") {
    return "success";
  }
  if (normalized === "running" || normalized === "queued") {
    return "accent";
  }
  if (normalized === "blocked" || normalized === "failed" || normalized === "cancelled") {
    return "danger";
  }
  return "neutral";
}

function shortId(value: string) {
  const text = String(value || "").trim();
  if (text.length <= 18) {
    return text || "-";
  }
  return `${text.slice(0, 10)}…${text.slice(-6)}`;
}

function formatTime(value: string, lang: "zh" | "en") {
  if (!value) {
    return "-";
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return date.toLocaleString(lang === "zh" ? "zh-CN" : "en-US", { hour12: false });
}

function describeError(error: unknown, fallback: string) {
  return error instanceof Error && error.message ? error.message : fallback;
}

export function KernelTaskCenterRoute() {
  const { lang } = useShellI18n();
  const [technicalTaskId, setTechnicalTaskId] = useState("");
  const agentQuery = useQuery({
    queryKey: queryKeys.agentSummary(true),
    queryFn: ({ signal }) => listAgentSummaries({ includeArchived: true, signal }),
    staleTime: 60_000,
  });
  const agentNames = useMemo(() => new Map((agentQuery.data ?? []).map((agent) => [agent.agentId, agent.displayName || agent.agentCode || agent.agentId])), [agentQuery.data]);
  const copy = COPY[lang];
  const [searchParams, setSearchParams] = useSearchParams();
  const requestedTaskId = searchParams.get("taskId") ?? "";
  const [status, setStatus] = useState("");
  const updateSelectedTaskId = useCallback(
    (taskId: string) => {
      const nextTaskId = String(taskId || "").trim();
      setSearchParams(
        (current) => {
          const next = new URLSearchParams(current);
          if (nextTaskId) {
            next.set("taskId", nextTaskId);
          } else {
            next.delete("taskId");
          }
          return next;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );
  const taskQuery = useQuery({
    queryKey: queryKeys.kernelTasks(status, 120),
    queryFn: () => listKernelTasks(status, 120),
  });
  const initialTaskLoad = taskQuery.isLoading && !taskQuery.data;
  const tasks = taskQuery.data?.tasks ?? [];
  const selectedTaskId = useMemo(() => selectKernelTaskId(tasks, requestedTaskId), [requestedTaskId, tasks]);
  const selectedTask = useMemo(
    () => tasks.find((task) => task.taskId === selectedTaskId) ?? null,
    [selectedTaskId, tasks],
  );
  const selectedTaskHiddenFromList = Boolean(
    selectedTaskId && !selectedTask && !taskQuery.isLoading && !taskQuery.isError,
  );

  const timelineQuery = useQuery({
    queryKey: queryKeys.kernelTaskTimeline(selectedTaskId),
    queryFn: () => getKernelTaskTimeline(selectedTaskId),
    enabled: Boolean(selectedTaskId),
  });
  const timeline = timelineQuery.data;
  const statusOptions = useMemo(
    () => [
      { id: ALL_STATUS_KEY, label: copy.allStatus },
      ...STATUS_OPTIONS.map((option) => ({ id: option, label: kernelTaskStatusLabel(option, lang) })),
    ],
    [copy.allStatus, lang],
  );
  // A direct task link can still have a timeline when the list is filtered out.
  const emptyList = taskQuery.isSuccess && tasks.length === 0 && !selectedTaskId;
  const taskPaneContent = taskQuery.isError ? (
    <VStateSurface fill className={styles.emptyStateClass} title={copy.loadFailed} tone="error">
      {describeError(taskQuery.error, copy.loadFailed)}
    </VStateSurface>
  ) : taskQuery.isLoading ? (
    <div className={styles.loadingRegionClass} role="status" aria-busy="true">
      <span className={styles.srOnlyClass}>{copy.loading}</span>
      <div className={styles.taskLoadingStackClass} aria-hidden="true">
        {Array.from({ length: 6 }, (_, index) => (
          <div key={index} className={styles.taskLoadingRowClass}>
            <span className={styles.taskLoadingTitleClass} />
            <span className={styles.taskLoadingMetaClass} />
          </div>
        ))}
      </div>
    </div>
  ) : tasks.length === 0 ? (
    <VStateSurface fill className={styles.emptyStateClass} title={status ? copy.noMatchingTasks : copy.noTasks} tone="empty" />
  ) : (
    tasks.map((task) => (
      <TaskRow
        key={task.taskId}
        task={task}
        selected={task.taskId === selectedTaskId}
        onSelect={() => updateSelectedTaskId(task.taskId)}
        copy={copy}
        lang={lang}
        agentNames={agentNames}
      />
    ))
  );
  const timelinePaneContent = initialTaskLoad ? (
    <ProgressiveRegionSkeleton variant="detail" label={copy.loading} className={styles.loadingRegionClass} />
  ) : !selectedTaskId ? (
    <VStateSurface fill className={styles.emptyStateClass} title={copy.noTimeline} tone="empty" />
  ) : timelineQuery.isError ? (
    <VStateSurface fill className={styles.emptyStateClass} title={copy.loadFailed} tone="error">
      {describeError(timelineQuery.error, copy.loadFailed)}
    </VStateSurface>
  ) : timelineQuery.isLoading || !timeline ? (
    <ProgressiveRegionSkeleton variant="detail" label={copy.loading} className={styles.detailContentClass} />
  ) : (
    <>
      <div className={styles.detailContentClass}>
        <div className={styles.detailHeaderClass}>
          <div className={styles.detailTitleWrapClass}>
            <p className={styles.eyebrowClass}>{copy.detail}</p>
            <h2 className={styles.detailTitleClass}>{kernelTaskTitle(timeline.task.goal, shortId(timeline.taskId), lang)}</h2>
          </div>
          <StatusPill lang={lang} status={timeline.task.status} />
        </div>

        <p className={styles.mutedLineClass}>{copy.assigned}: {timeline.task.assignedAgentIds.map((id) => agentNames.get(id) || shortId(id)).join(", ") || "-"}</p>
        <VButton variant="ghost" aria-expanded={technicalTaskId === timeline.taskId} aria-controls="kernel-task-technical-details" onPress={() => setTechnicalTaskId(technicalTaskId === timeline.taskId ? "" : timeline.taskId)}>
          {lang === "zh" ? "原始任务与技术标识" : "Original task and technical IDs"}
        </VButton>
        {technicalTaskId === timeline.taskId ? <VSurface id="kernel-task-technical-details" padding="compact" tone="inset">
          <VMetricStrip
            ariaLabel={copy.detail}
            className={styles.summaryGridClass}
            metrics={[
              { id: "authority", label: copy.factAuthority, value: timeline.readModel.truthSource || "-", tone: "info" },
              { id: "view", label: copy.viewType, value: timeline.readModel.projection ? copy.projectionView : copy.directView },
              { id: "outcome", label: copy.outcome, value: kernelTaskStatusLabel(timeline.outcome.status || "-", lang) },
            ]}
          />
          <p className={styles.rawGoalClass}>{timeline.task.goal}</p>
          <code className={styles.monoCodeClass}>Task: {timeline.taskId}</code>
          <code className={styles.monoCodeClass}>Agent: {timeline.task.assignedAgentIds.join(", ")}</code>
          <code className={styles.monoCodeClass}>Event: {timeline.event.eventId}</code>
          <code className={styles.monoCodeClass}>WorkRun: {timeline.execution.workRunId}</code>
        </VSurface> : null}

        {selectedTaskHiddenFromList ? <div className={styles.selectionNoticeClass}>{copy.taskHidden}</div> : null}

        <section className={styles.ledgerSectionClass} aria-label={copy.taskChain}>
          <div className={styles.sectionHeaderClass}>
            <h3 className={styles.sectionTitleClass}>{copy.taskChain}</h3>
            <span className={styles.sectionCountClass}>3</span>
          </div>
          <div className={styles.ledgerFlowClass}>
            <LedgerBucket title={copy.deliveryResult} count={timeline.deliveries.length}>
              <div className={styles.deliveryGridClass}>
                {timeline.deliveries.map((delivery) => (
                  <DeliveryRow key={`${delivery.targetAgentId}-${delivery.inboxMessageId}`} delivery={delivery} copy={copy} lang={lang} agentNames={agentNames} />
                ))}
              </div>
            </LedgerBucket>
            <LedgerBucket title={copy.projectionRefs} count={timeline.projectionRefs.length}>
              <RefList refs={timeline.projectionRefs} />
            </LedgerBucket>
            <LedgerBucket title={copy.evidenceRefs} count={timeline.runtimeEvidenceRefs.length}>
              <RefList refs={timeline.runtimeEvidenceRefs} className={styles.evidenceRefListClass} />
            </LedgerBucket>
          </div>
        </section>
      </div>

      <section className={styles.lifecycleSectionClass}>
        <div className={styles.sectionHeaderClass}>
          <h3 className={styles.sectionTitleClass}>{copy.lifecycleTimeline}</h3>
          <span className={styles.sectionCountClass}>{timeline.timeline.length}</span>
        </div>
        <div className={styles.lifecycleTimelineClass}>
          {timeline.timeline.map((item, index) => (
            <LifecycleRow key={`${item.kind}-${item.at}-${index}`} item={item} lang={lang} />
          ))}
        </div>
      </section>
    </>
  );

  return (
    <VListDetailPage
      ariaLabel={copy.title}
      className={styles.routeClass}
      headerClassName={styles.headerClass}
      workspaceClassName={styles.workspaceClass}
      columnsClassName=""
      layoutId={WORKBENCH_LAYOUT_IDS.kernelTaskCenter}
      data-vui-domain-recipe="kernel-task-center-workbench"
      title={copy.title}
      actions={initialTaskLoad ? undefined : (
        <VActionGroup ariaLabel={copy.status} className={styles.headerActionsClass}>
          <VRouteLinkButton to="/logs" variant="secondary" density="compact">
            {lang === "zh" ? "日志与运行场景" : "Logs and runtime scenes"}
          </VRouteLinkButton>
          <div className={styles.statusFilterClass}>
            <span className={styles.statusFilterLabelClass}>{copy.status}</span>
            <VSelect
              aria-label={copy.status}
              selectedKey={status || ALL_STATUS_KEY}
              options={statusOptions}
              placeholder={status || copy.allStatus}
              onSelectionChange={(key) => setStatus(String(key) === ALL_STATUS_KEY ? "" : String(key))}
            />
          </div>
          <VIconButton
            label={copy.refresh}
            className={styles.iconButtonClass}
            icon={<RefreshCw size={16} />}
            onPress={() => {
              taskQuery.refetch();
              if (selectedTaskId) {
                timelineQuery.refetch();
              }
            }}
          />
        </VActionGroup>
      )}
      list={emptyList ? null : (
        <VSurface as="section" ariaLabel={copy.taskList} className={styles.taskPaneClass} elevation="panel" padding="none" tone="rail">
          <div className={styles.panelHeaderClass}>
            <div>
              <p className={styles.eyebrowClass}>{copy.taskList}</p>
              {initialTaskLoad ? null : <strong className={styles.panelCountClass}>{tasks.length}</strong>}
            </div>
          </div>
          <div className={styles.taskListClass}>
            {taskPaneContent}
          </div>
        </VSurface>
      )}
      detail={emptyList ? (
        <div className={styles.emptyWorkspaceClass}>
          <ListChecks size={32} strokeWidth={1.5} aria-hidden="true" />
          <h3>{status ? copy.noMatchingTasks : copy.noTasks}</h3>
          {status ? (
            <VButton variant="secondary" onPress={() => setStatus("")}>{copy.allStatus}</VButton>
          ) : null}
        </div>
      ) : (
        <VSurface as="section" ariaLabel={copy.detail} className={styles.detailPaneClass} elevation="panel" padding="compact" tone="panel">
          {timelinePaneContent}
        </VSurface>
      )}
    />
  );
}

function TaskRow({
  task,
  selected,
  onSelect,
  copy,
  lang,
  agentNames,
}: {
  task: KernelTask;
  selected: boolean;
  onSelect: () => void;
  copy: (typeof COPY)["zh"] | (typeof COPY)["en"];
  lang: "zh" | "en";
  agentNames: Map<string, string>;
}) {
  return (
    <VNativeButton
      type="button"
      className={selected ? `${styles.taskRowClass} ${styles.taskRowSelectedClass}` : styles.taskRowClass}
      onClick={onSelect}
      aria-pressed={selected}
    >
      <span className={styles.taskRowTopClass}>
        <strong className={styles.taskRowTitleClass} title={task.goal}>{kernelTaskTitle(task.goal, shortId(task.taskId), lang)}</strong>
        <StatusPill lang={lang} status={task.status} />
      </span>
      <span className={styles.taskRowMetaClass}>
        <span>{copy.assigned}: {(task.assignedAgentIds ?? []).map((id) => agentNames.get(id) || shortId(id)).join(", ") || "-"}</span>
        <span>{copy.updated}: {formatTime(task.updatedAt, lang)}</span>
      </span>
    </VNativeButton>
  );
}

function DeliveryRow({
  delivery,
  copy,
  lang,
  agentNames,
}: {
  delivery: KernelDelivery;
  lang: "zh" | "en";
  agentNames: Map<string, string>;
  copy: (typeof COPY)["zh"] | (typeof COPY)["en"];
}) {
  return (
    <div className={styles.deliveryRowClass}>
      <div className={styles.deliveryRowTopClass}>
        <strong title={delivery.targetAgentId}>{agentNames.get(delivery.targetAgentId) || shortId(delivery.targetAgentId)}</strong>
        <StatusPill lang={lang} status={delivery.status} />
      </div>
      <span className={styles.mutedLineClass}>{copy.inbox}: {shortId(delivery.inboxMessageId)}</span>
      <span className={styles.mutedLineClass}>{copy.wake}: {delivery.wake?.wakeStatus || "-"}</span>
      {delivery.reason ? <em className={styles.warningLineClass}>{delivery.reason}</em> : null}
    </div>
  );
}

function LedgerBucket({
  title,
  count,
  children,
}: {
  title: string;
  count: number;
  children: ReactNode;
}) {
  return (
    <section className={styles.ledgerBucketClass}>
      <div className={styles.sectionHeaderClass}>
        <h3 className={styles.sectionTitleClass}>{title}</h3>
        <span className={styles.sectionCountClass}>{count}</span>
      </div>
      {children}
    </section>
  );
}

function LifecycleRow({ item, lang }: { item: KernelTimelineItem; lang: "zh" | "en" }) {
  return (
    <div className={styles.lifecycleRowClass}>
      <VStatusChip tone={statusTone(item.status)} className={styles.lifecycleToneChipClass} aria-hidden="true">
        ·
      </VStatusChip>
      <div>
        <div className={styles.lifecycleTitleClass}>
          <strong className={styles.lifecycleKindClass}>{item.kind}</strong>
          <StatusPill lang={lang} status={item.status} />
        </div>
        <p className={styles.lifecycleSummaryClass}>{item.summary}</p>
        <span className={styles.mutedLineClass}>{formatTime(item.at, lang)}</span>
        {item.refs.length > 0 ? (
          <div className={styles.chipsClass}>
            {item.refs.map((ref) => (
              <code className={styles.chipCodeClass} key={`${item.kind}-${ref.kind}-${ref.id}`}>{ref.kind}:{shortId(ref.id)}</code>
            ))}
          </div>
        ) : null}
      </div>
    </div>
  );
}

function RefList({
  refs,
  className = styles.refListClass,
}: {
  refs: Array<Record<string, unknown>>;
  className?: string;
}) {
  if (refs.length === 0) {
    return <div className={styles.emptyInlineClass}>-</div>;
  }
  return (
    <div className={className}>
      {refs.map((ref, index) => {
        const sourceRef = ref.sourceRef && typeof ref.sourceRef === "object"
          ? ref.sourceRef as Record<string, unknown>
          : null;
        const route = String(ref.canonicalEditRoute ?? sourceRef?.canonicalEditRoute ?? "");
        const owner = String(ref.sourceOwner ?? sourceRef?.owner ?? "");
        return (
          <code className={styles.chipCodeClass} key={`${String(ref.kind ?? "ref")}-${String(ref.id ?? index)}`} title={route || owner}>
            {String(ref.kind ?? "ref")}:{shortId(String(ref.id ?? ref.eventCode ?? ref.taskId ?? ""))}
            {owner ? ` -> ${owner}` : ""}
          </code>
        );
      })}
    </div>
  );
}

function StatusPill({ status, lang }: { status: string; lang: "zh" | "en" }) {
  return (
    <VStatusChip tone={statusTone(status)} className={styles.statusPillBaseClass}>
      {kernelTaskStatusLabel(status, lang)}
    </VStatusChip>
  );
}
