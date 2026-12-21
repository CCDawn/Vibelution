import { type ReactNode, useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";

import "../design/route-css/evolution.tailwind.css";
import {
  fetchEvolutionLibrary,
  fetchEvolutionRuns,
  fetchEvolutionWorkbench,
  fetchEvolutionWorktreeRun,
  fetchSelfEvolutionTransactions,
  listEvolutionWorktreeRuns,
} from "../api/evolution";
import { fetchSelfEvolutionAutonomousLatestRun } from "../api/selfEvolution";
import type {
  EvolutionLibraryEntry,
  EvolutionLibraryPayload,
  EvolutionRun,
  EvolutionWorkbench,
  SelfEvolutionAutonomousLoopRun,
  SelfEvolutionTransaction,
  SupervisedWorktreeRun,
} from "../api/types";
import { queryKeys } from "../api/queryKeys";
import { VButton, VInput, VRouteLinkButton, VSurface, VTrackWorkbenchPage } from "../components/vui";
import { useShellI18n } from "../i18n/useShellI18n";
import { EvolutionDatasetCatalogPanel, type EvolutionDatasetCatalogFilter } from "./EvolutionDatasetCatalogPanel";
import { supervisedMemberChatRoute } from "./evolution/evolutionRouteModel";

const COPY = {
  zh: {
    eyebrow: "任务记录",
    title: "任务改进历史",
    subtitle: "改进由普通会话中的 Agent 通过 A2A 任务完成。这里仅查看历史证据与审核入口。",
    openChat: "普通会话",
    openReview: "审核与数据集",
    recordsTitle: "历史记录",
    filterPlaceholder: "筛选记录",
    emptyTitle: "暂无历史记录",
    emptyBody: "后续改进请直接在普通会话或任务中发起。",
    selectHint: "选择一条记录查看历史证据。",
    loading: "正在读取历史记录...",
    partialError: "部分历史记录读取失败。",
    loadError: "历史记录读取失败。",
    retry: "重试",
    datasetsTitle: "数据集目录",
    datasetCatalogAll: "全部",
    datasetCatalogRunnable: "可运行",
    datasetCatalogBlocked: "受阻",
    datasetCatalogRoadmap: "规划中",
    datasetCatalogHiddenReason: "隐藏原因",
    updated: "更新时间",
    status: "状态",
    objective: "任务目标",
    summary: "摘要",
    source: "来源",
    score: "评分",
    decision: "判定",
    review: "审核",
    approval: "审批",
    risk: "风险",
    files: "变更文件",
    workflow: "协作步骤",
    evidence: "证据引用",
    metrics: "统计",
    conversation: "打开会话",
    backToHistory: "返回任务改进历史",
    highRisk: "高风险",
    noValue: "—",
    kinds: { worktree: "任务运行", run: "任务运行", autonomous: "改进任务", transaction: "改进事务", proposal: "改进提案" },
  },
  en: {
    eyebrow: "Task records",
    title: "Task improvement history",
    subtitle: "Agents improve through ordinary chat and A2A tasks. This page only shows historical evidence and review entry points.",
    openChat: "Ordinary chat",
    openReview: "Review & datasets",
    recordsTitle: "History",
    filterPlaceholder: "Filter records",
    emptyTitle: "No history yet",
    emptyBody: "Start future improvements directly from ordinary chat or tasks.",
    selectHint: "Select a record to inspect its historical evidence.",
    loading: "Loading history...",
    partialError: "Some history records could not be loaded.",
    loadError: "Failed to load history.",
    retry: "Retry",
    datasetsTitle: "Dataset catalog",
    datasetCatalogAll: "All",
    datasetCatalogRunnable: "Runnable",
    datasetCatalogBlocked: "Blocked",
    datasetCatalogRoadmap: "Roadmap",
    datasetCatalogHiddenReason: "Hidden reason",
    updated: "Updated",
    status: "Status",
    objective: "Objective",
    summary: "Summary",
    source: "Source",
    score: "Score",
    decision: "Decision",
    review: "Review",
    approval: "Approval",
    risk: "Risk",
    files: "Changed files",
    workflow: "Collaboration steps",
    evidence: "Evidence",
    metrics: "Metrics",
    conversation: "Open conversation",
    backToHistory: "Back to task improvement history",
    highRisk: "High risk",
    noValue: "—",
    kinds: { worktree: "Task run", run: "Task run", autonomous: "Improvement task", transaction: "Improvement transaction", proposal: "Improvement proposal" },
  },
} as const;

type Lang = keyof typeof COPY;

const ACTIVE_STATUSES = new Set(["queued", "running", "paused", "stopping", "planning", "reading", "editing", "verifying"]);
const EMPTY_WORKTREE_RUNS: SupervisedWorktreeRun[] = [];
const EMPTY_RUNS: EvolutionRun[] = [];
const EMPTY_TRANSACTIONS: SelfEvolutionTransaction[] = [];
const EMPTY_LIBRARY: EvolutionLibraryPayload = { items: [], pending: [] };
const EMPTY_DATASETS: EvolutionWorkbench["datasetCatalog"] = [];

export type ImprovementHistoryRecord =
  | { key: string; kind: "worktree"; title: string; status: string; updatedAt: string; timestamp: number; run: SupervisedWorktreeRun }
  | { key: string; kind: "run"; title: string; status: string; updatedAt: string; timestamp: number; run: EvolutionRun }
  | { key: string; kind: "autonomous"; title: string; status: string; updatedAt: string; timestamp: number; run: SelfEvolutionAutonomousLoopRun }
  | { key: string; kind: "transaction"; title: string; status: string; updatedAt: string; timestamp: number; transaction: SelfEvolutionTransaction }
  | { key: string; kind: "proposal"; title: string; status: string; updatedAt: string; timestamp: number; proposal: EvolutionLibraryEntry };

function timestampOf(...values: Array<string | undefined>): number {
  for (const value of values) {
    const timestamp = Date.parse(String(value || ""));
    if (Number.isFinite(timestamp)) return timestamp;
  }
  return 0;
}

function isActiveStatus(status: string): boolean {
  return ACTIVE_STATUSES.has(String(status || "").trim().toLowerCase());
}

export function buildImprovementHistoryRecords(input: {
  worktreeRuns?: SupervisedWorktreeRun[];
  runs?: EvolutionRun[];
  transactions?: SelfEvolutionTransaction[];
  latestAutonomousRun?: SelfEvolutionAutonomousLoopRun | null;
  library?: EvolutionLibraryPayload | null;
}): ImprovementHistoryRecord[] {
  const records: ImprovementHistoryRecord[] = [];
  for (const run of input.worktreeRuns ?? []) {
    if (isActiveStatus(run.status)) continue;
    records.push({
      key: `worktree:${run.runId}`,
      kind: "worktree",
      title: run.selfEvolutionOrigin?.goal || run.datasetName || run.bundleName || run.runId,
      status: run.status,
      updatedAt: run.updatedAt || run.finishedAt || run.startedAt,
      timestamp: timestampOf(run.updatedAt, run.finishedAt, run.startedAt),
      run,
    });
  }
  for (const run of input.runs ?? []) {
    if (isActiveStatus(run.status)) continue;
    records.push({
      key: `run:${run.id}`,
      kind: "run",
      title: run.bundleName || run.id,
      status: run.status,
      updatedAt: run.endedAt,
      timestamp: timestampOf(run.endedAt),
      run,
    });
  }
  const autonomous = input.latestAutonomousRun;
  if (autonomous && !isActiveStatus(autonomous.status)) {
    records.push({
      key: `autonomous:${autonomous.runId}`,
      kind: "autonomous",
      title: autonomous.request?.goal || autonomous.runId,
      status: autonomous.status,
      updatedAt: autonomous.updatedAt || autonomous.finishedAt || autonomous.startedAt || autonomous.createdAt,
      timestamp: timestampOf(autonomous.updatedAt, autonomous.finishedAt, autonomous.startedAt, autonomous.createdAt),
      run: autonomous,
    });
  }
  for (const transaction of input.transactions ?? []) {
    records.push({
      key: `transaction:${transaction.txnId}`,
      kind: "transaction",
      title: transaction.goalPreview || transaction.summary || transaction.txnId,
      status: transaction.status,
      updatedAt: transaction.closedAt || transaction.openedAt,
      timestamp: timestampOf(transaction.closedAt, transaction.openedAt),
      transaction,
    });
  }
  const proposalById = new Map<string, EvolutionLibraryEntry>();
  for (const proposal of [...(input.library?.items ?? []), ...(input.library?.pending ?? [])]) {
    proposalById.set(proposal.id, proposal);
  }
  for (const proposal of proposalById.values()) {
    records.push({
      key: `proposal:${proposal.id}`,
      kind: "proposal",
      title: proposal.title || proposal.headline || proposal.id,
      status: proposal.proposalStatus || proposal.reviewState || "pending",
      updatedAt: proposal.updatedAt,
      timestamp: timestampOf(proposal.updatedAt),
      proposal,
    });
  }
  return records.sort((left, right) => right.timestamp - left.timestamp || left.key.localeCompare(right.key));
}

function formatTime(value: string, lang: Lang): string {
  if (!value) return COPY[lang].noValue;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString(lang === "zh" ? "zh-CN" : "en-US");
}

function DetailField({ label, value }: { label: string; value?: string | number | null }) {
  if (value === undefined || value === null || value === "") return null;
  return (
    <div className="grid grid-cols-[minmax(72px,auto)_minmax(0,1fr)] gap-2 text-sm">
      <dt className="opacity-60">{label}</dt>
      <dd className="m-0 break-words">{value}</dd>
    </div>
  );
}

function DetailBlock({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="min-w-0 space-y-2">
      <h3 className="m-0 text-sm font-semibold">{title}</h3>
      <div className="space-y-1 text-sm">{children}</div>
    </section>
  );
}

function ListBlock({ title, items }: { title: string; items: string[] }) {
  if (!items.length) return null;
  return (
    <DetailBlock title={title}>
      <ul className="m-0 list-disc space-y-1 pl-5">
        {items.map((item, index) => <li key={`${item}-${index}`} className="break-words">{item}</li>)}
      </ul>
    </DetailBlock>
  );
}

function ConversationLink({ sessionId, executionMode, lang, returnTo }: { sessionId?: string; executionMode?: string; lang: Lang; returnTo: string }) {
  if (!sessionId) return null;
  const copy = COPY[lang];
  const to = supervisedMemberChatRoute(sessionId, returnTo, copy.backToHistory, executionMode);
  if (!to) return null;
  return <VRouteLinkButton to={to}>{copy.conversation}</VRouteLinkButton>;
}

function WorktreeDetail({ run, loading, error, onRetry, lang, returnTo }: {
  run: SupervisedWorktreeRun;
  loading: boolean;
  error: boolean;
  onRetry: () => void;
  lang: Lang;
  returnTo: string;
}) {
  const copy = COPY[lang];
  const decision = run.decision ?? {};
  const reviewGate = run.reviewGate ?? run.mergeAnalysis?.reviewGate;
  const approval = run.approvalDecision;
  const changedFiles = (run.mergeAnalysis?.changedFiles ?? []).map((file) => `${file.changeType || file.status || "changed"} · ${file.path}`);
  const evidenceRefs = Array.from(new Set([...(approval?.evidenceRefs ?? []), ...(run.judgeMergeTrigger?.evidenceRefs ?? [])]));
  const scoreText = [
    decision.baselineScore !== undefined ? `baseline ${decision.baselineScore}` : "",
    decision.candidateScore !== undefined ? `candidate ${decision.candidateScore}` : "",
    decision.scoreDelta !== undefined ? `delta ${decision.scoreDelta}` : "",
  ].filter(Boolean).join(" · ");
  const riskText = decision.highRisk ? copy.highRisk : "";
  return (
    <div className="space-y-4">
      <dl className="m-0 grid gap-2 sm:grid-cols-2">
        <DetailField label={copy.status} value={run.status} />
        <DetailField label={copy.updated} value={formatTime(run.updatedAt || run.finishedAt || run.startedAt, lang)} />
        <DetailField label={copy.source} value={[run.sourceKind, run.datasetName || run.bundleName].filter(Boolean).join(" · ")} />
        <DetailField label={copy.score} value={scoreText} />
        {run.outcome ? <DetailField label={copy.review} value={run.outcome} /> : null}
        {reviewGate?.status || reviewGate?.reason ? <DetailField label={copy.review} value={[reviewGate?.status, reviewGate?.reason].filter(Boolean).join(" · ")} /> : null}
        {approval?.decision || approval?.reason ? <DetailField label={copy.approval} value={[approval?.decision, approval?.reason].filter(Boolean).join(" · ")} /> : null}
        <DetailField label={copy.risk} value={riskText} />
      </dl>
      {run.selfEvolutionOrigin?.goal ? <DetailBlock title={copy.objective}><p className="m-0">{run.selfEvolutionOrigin.goal}</p></DetailBlock> : null}
      {run.latestMessage ? <DetailBlock title={copy.summary}><p className="m-0 whitespace-pre-wrap">{run.latestMessage}</p></DetailBlock> : null}
      {decision.reason || decision.judgeRecommendation ? (
        <DetailBlock title={copy.decision}><p className="m-0 whitespace-pre-wrap">{decision.reason || decision.judgeRecommendation}</p></DetailBlock>
      ) : null}
      <ListBlock title={copy.files} items={changedFiles} />
      {run.workflowSteps?.length ? (
        <DetailBlock title={copy.workflow}>
          <div className="space-y-2">
            {run.workflowSteps.map((step) => (
              <div key={step.id} className="rounded-[var(--vui-radius-panel-soft)] border border-vui-border-subtle p-2">
                <div className="flex flex-wrap items-center justify-between gap-2 text-sm">
                  <strong>{step.label || step.role || step.id}</strong>
                  <span className="opacity-60">{step.status}</span>
                </div>
                {step.summary ? <p className="mb-0 mt-1 text-sm opacity-80">{step.summary}</p> : null}
                <div className="mt-2"><ConversationLink sessionId={step.conversationSessionId} executionMode={run.executionMode} lang={lang} returnTo={returnTo} /></div>
              </div>
            ))}
          </div>
        </DetailBlock>
      ) : null}
      <ListBlock title={copy.evidence} items={evidenceRefs} />
      {loading ? <p role="status" className="m-0 text-sm opacity-70">{copy.loading}</p> : null}
      {error ? <p role="alert" className="m-0 text-sm">{copy.loadError} <VButton onPress={onRetry}>{copy.retry}</VButton></p> : null}
    </div>
  );
}

function RunDetail({ run, lang }: { run: EvolutionRun; lang: Lang }) {
  const copy = COPY[lang];
  return (
    <div className="space-y-4">
      <dl className="m-0 grid gap-2 sm:grid-cols-2">
        <DetailField label={copy.status} value={run.status} />
        <DetailField label={copy.updated} value={formatTime(run.endedAt, lang)} />
        <DetailField label={copy.source} value={run.bundleName} />
        <DetailField label={copy.score} value={run.score} />
        <DetailField label={copy.risk} value={run.riskLevel} />
        <DetailField label={copy.decision} value={run.decision} />
      </dl>
      {run.summary ? <DetailBlock title={copy.summary}><p className="m-0 whitespace-pre-wrap">{run.summary}</p></DetailBlock> : null}
      {run.diagnosis ? <DetailBlock title={copy.decision}><p className="m-0 whitespace-pre-wrap">{run.diagnosis}</p></DetailBlock> : null}
      <ListBlock title={copy.evidence} items={[run.sourceDecisionPath, run.sourceProposalPath].filter(Boolean)} />
    </div>
  );
}

function AutonomousDetail({ run, lang, returnTo }: { run: SelfEvolutionAutonomousLoopRun; lang: Lang; returnTo: string }) {
  const copy = COPY[lang];
  const changedFiles = (run.candidate?.changedFiles ?? run.resultReport?.changedFiles ?? []).map((file) => `${file.changeType} · ${file.path}`);
  const reviewDecision = [run.reviewGate?.decision?.decision, run.reviewGate?.decision?.comment].filter(Boolean).join(" · ");
  return (
    <div className="space-y-4">
      <dl className="m-0 grid gap-2 sm:grid-cols-2">
        <DetailField label={copy.status} value={run.status} />
        <DetailField label={copy.updated} value={formatTime(run.updatedAt || run.finishedAt || run.startedAt, lang)} />
        <DetailField label={copy.review} value={run.reviewGate?.status} />
        <DetailField label={copy.risk} value={reviewDecision} />
        <DetailField label={copy.metrics} value={run.candidate?.verification?.length} />
      </dl>
      <DetailBlock title={copy.objective}><p className="m-0 whitespace-pre-wrap">{run.request?.goal || copy.noValue}</p></DetailBlock>
      {run.observation?.summary ? <DetailBlock title={copy.summary}><p className="m-0 whitespace-pre-wrap">{run.observation.summary}</p><ConversationLink sessionId={run.observation.conversationSessionId} lang={lang} returnTo={returnTo} /></DetailBlock> : null}
      {run.plan?.summary ? <DetailBlock title={copy.workflow}><p className="m-0 whitespace-pre-wrap">{run.plan.summary}</p><ConversationLink sessionId={run.plan.conversationSessionId} lang={lang} returnTo={returnTo} /></DetailBlock> : null}
      {run.candidate?.summary || run.resultReport?.summary ? <DetailBlock title={copy.decision}><p className="m-0 whitespace-pre-wrap">{run.candidate?.summary || run.resultReport?.summary}</p><ConversationLink sessionId={run.candidate?.conversationSessionId} lang={lang} returnTo={returnTo} /></DetailBlock> : null}
      <ListBlock title={copy.files} items={changedFiles} />
      <ListBlock title={copy.evidence} items={[run.integration?.status || "", run.integration?.commitSha || "", run.integration?.mechanism || "", run.cleanup?.status || "", run.error?.message || ""].filter(Boolean)} />
    </div>
  );
}

function TransactionDetail({ transaction, lang }: { transaction: SelfEvolutionTransaction; lang: Lang }) {
  const copy = COPY[lang];
  return (
    <div className="space-y-4">
      <dl className="m-0 grid gap-2 sm:grid-cols-2">
        <DetailField label={copy.status} value={transaction.status} />
        <DetailField label={copy.updated} value={formatTime(transaction.closedAt || transaction.openedAt, lang)} />
        <DetailField label={copy.metrics} value={`validation ${transaction.validationPassed}/${transaction.validationFailed} · mutations ${transaction.mutationsRecorded}/${transaction.mutationsBlocked}`} />
      </dl>
      {transaction.goalPreview ? <DetailBlock title={copy.objective}><p className="m-0 whitespace-pre-wrap">{transaction.goalPreview}</p></DetailBlock> : null}
      {transaction.summary ? <DetailBlock title={copy.summary}><p className="m-0 whitespace-pre-wrap">{transaction.summary}</p></DetailBlock> : null}
      <ListBlock title={copy.evidence} items={[transaction.lastAuditEvent, `audit ${transaction.auditEventCount}`].filter(Boolean)} />
    </div>
  );
}

function ProposalDetail({ proposal, lang }: { proposal: EvolutionLibraryEntry; lang: Lang }) {
  const copy = COPY[lang];
  return (
    <div className="space-y-4">
      <dl className="m-0 grid gap-2 sm:grid-cols-2">
        <DetailField label={copy.status} value={proposal.proposalStatus || proposal.reviewState} />
        <DetailField label={copy.updated} value={formatTime(proposal.updatedAt, lang)} />
        <DetailField label={copy.source} value={proposal.sourceRun} />
        <DetailField label={copy.risk} value={proposal.riskLevel} />
      </dl>
      {proposal.changeSummary ? <DetailBlock title={copy.summary}><p className="m-0 whitespace-pre-wrap">{proposal.changeSummary}</p></DetailBlock> : null}
      {proposal.summary && proposal.summary !== proposal.changeSummary ? <DetailBlock title={copy.decision}><p className="m-0 whitespace-pre-wrap">{proposal.summary}</p></DetailBlock> : null}
      {proposal.reason ? <DetailBlock title={copy.review}><p className="m-0 whitespace-pre-wrap">{proposal.reason}</p></DetailBlock> : null}
      <ListBlock title={copy.evidence} items={proposal.evidenceRefs ?? []} />
      <ListBlock title={copy.workflow} items={proposal.allowedDownstreamUses ?? []} />
    </div>
  );
}

export function EvolutionRoute() {
  const { lang } = useShellI18n();
  const copy = COPY[lang];
  const [selectedKey, setSelectedKey] = useState<string | null>(null);
  const [filterText, setFilterText] = useState("");
  const [datasetFilter, setDatasetFilter] = useState<EvolutionDatasetCatalogFilter>("runnable");

  const worktreeRunsQuery = useQuery({
    queryKey: queryKeys.evolutionWorktreeRuns(),
    queryFn: () => listEvolutionWorktreeRuns<SupervisedWorktreeRun[]>(),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });
  const runsQuery = useQuery({
    queryKey: ["evolution", "runs"] as const,
    queryFn: () => fetchEvolutionRuns<EvolutionRun[]>(),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });
  const transactionsQuery = useQuery({
    queryKey: ["evolution", "self", "transactions"] as const,
    queryFn: () => fetchSelfEvolutionTransactions<SelfEvolutionTransaction[]>(),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });
  const latestAutonomousQuery = useQuery({
    queryKey: ["evolution", "self", "autonomous-runs", "latest"] as const,
    queryFn: () => fetchSelfEvolutionAutonomousLatestRun<SelfEvolutionAutonomousLoopRun | null>(),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });
  const libraryQuery = useQuery({
    queryKey: queryKeys.evolutionLibrary(),
    queryFn: () => fetchEvolutionLibrary<EvolutionLibraryPayload>(),
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });
  const workbenchQuery = useQuery({
    queryKey: queryKeys.evolutionWorkbench(),
    queryFn: ({ signal }) => fetchEvolutionWorkbench<EvolutionWorkbench>({ signal }),
    staleTime: 60_000,
    refetchOnWindowFocus: false,
  });

  const records = useMemo(() => buildImprovementHistoryRecords({
    worktreeRuns: worktreeRunsQuery.data ?? EMPTY_WORKTREE_RUNS,
    runs: runsQuery.data ?? EMPTY_RUNS,
    transactions: transactionsQuery.data ?? EMPTY_TRANSACTIONS,
    latestAutonomousRun: latestAutonomousQuery.data ?? null,
    library: libraryQuery.data ?? EMPTY_LIBRARY,
  }), [worktreeRunsQuery.data, runsQuery.data, transactionsQuery.data, latestAutonomousQuery.data, libraryQuery.data]);
  const visibleRecords = useMemo(() => {
    const needle = filterText.trim().toLowerCase();
    if (!needle) return records;
    return records.filter((record) => `${record.title} ${record.status}`.toLowerCase().includes(needle));
  }, [filterText, records]);
  const selectedRecord = visibleRecords.find((record) => record.key === selectedKey) ?? visibleRecords[0] ?? null;
  const worktreeDetailRunId = selectedRecord?.kind === "worktree" ? selectedRecord.run.runId : "";
  const detailQuery = useQuery({
    queryKey: queryKeys.evolutionWorktreeRun(worktreeDetailRunId || "__none__"),
    queryFn: () => fetchEvolutionWorktreeRun<SupervisedWorktreeRun>(worktreeDetailRunId),
    enabled: Boolean(worktreeDetailRunId),
    staleTime: 60_000,
    refetchOnWindowFocus: false,
  });

  const historyQueries = [worktreeRunsQuery, runsQuery, transactionsQuery, latestAutonomousQuery, libraryQuery];
  const historyLoading = historyQueries.some((query) => query.isPending);
  const historyError = historyQueries.some((query) => query.isError);
  const retryHistory = () => {
    for (const query of historyQueries) {
      if (query.isError) void query.refetch();
    }
  };
  const datasetCatalog = workbenchQuery.data?.datasetCatalog ?? workbenchQuery.data?.datasets ?? EMPTY_DATASETS;
  const datasetCatalogGroups = useMemo(() => {
    const runnable = datasetCatalog.filter((item) => item.selectable !== false && item.effective && item.visibility === "primary");
    const roadmap = datasetCatalog.filter((item) => String(item.defaultVisibility || "").trim() === "roadmap" || item.usabilityStatus === "roadmap_only");
    const blocked = datasetCatalog.filter((item) => !runnable.includes(item) && !roadmap.includes(item));
    return { all: datasetCatalog, runnable, blocked, roadmap };
  }, [datasetCatalog]);

  return (
    <VTrackWorkbenchPage
      chrome="workspace"
      ariaLabel={copy.title}
      domainRecipe="task-improvement-history"
      data-vui-recipe="task-improvement-history"
      header={{
        ariaLabel: copy.title,
        eyebrow: copy.eyebrow,
        title: copy.title,
        meta: copy.subtitle,
        actions: (
          <div className="flex flex-wrap items-center gap-2">
            <VRouteLinkButton to="/chat" variant="primary">{copy.openChat}</VRouteLinkButton>
            <VRouteLinkButton to="/supervised-evolution/review">{copy.openReview}</VRouteLinkButton>
          </div>
        ),
      }}
    >
      <div className="grid min-h-0 gap-3 overflow-auto p-3 lg:grid-cols-[minmax(260px,0.85fr)_minmax(0,1.45fr)]">
        <VSurface as="aside" padding="normal" className="flex min-h-0 flex-col gap-3 overflow-auto">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="m-0 text-base font-semibold">{copy.recordsTitle}</h2>
            <span className="text-xs opacity-60">{visibleRecords.length}</span>
          </div>
          <VInput
            type="search"
            value={filterText}
            onChange={(event) => setFilterText(event.target.value)}
            placeholder={copy.filterPlaceholder}
            aria-label={copy.filterPlaceholder}
            className="w-full"
          />
          {historyLoading && !records.length ? <p role="status" className="m-0 text-sm opacity-70">{copy.loading}</p> : null}
          {historyError ? (
            <p role="alert" className="m-0 text-sm">
              {records.length ? copy.partialError : copy.loadError}
              <VButton onPress={retryHistory}>{copy.retry}</VButton>
            </p>
          ) : null}
          {!historyLoading && !historyError && !records.length ? (
            <div className="space-y-2 text-sm">
              <p className="m-0 font-medium">{copy.emptyTitle}</p>
              <p className="m-0 opacity-70">{copy.emptyBody}</p>
              <VRouteLinkButton to="/chat">{copy.openChat}</VRouteLinkButton>
            </div>
          ) : null}
          {!records.length && historyLoading ? null : (
            <div className="flex min-h-0 flex-col gap-1.5">
              {visibleRecords.map((record) => {
                const selected = selectedRecord?.key === record.key;
                return (
                  <VButton
                    key={record.key}
                    type="button"
                    variant="ghost"
                    density="compact"
                    contentLayout="plain"
                    aria-pressed={selected}
                    onClick={() => setSelectedKey(record.key)}
                    className={`flex w-full min-w-0 flex-col items-stretch gap-1 rounded-[var(--vui-radius-panel-soft)] border border-vui-border-subtle p-2 text-left ${selected ? "bg-vui-surface-card" : "bg-vui-surface-inset"}`}
                  >
                    <span className="flex min-w-0 items-center justify-between gap-2">
                      <span className="truncate text-sm font-medium">{record.title}</span>
                      <span className="shrink-0 text-xs opacity-60">{copy.kinds[record.kind]}</span>
                    </span>
                    <span className="mt-1 flex items-center justify-between gap-2 text-xs opacity-70">
                      <span>{record.status || copy.noValue}</span>
                      <span>{formatTime(record.updatedAt, lang)}</span>
                    </span>
                  </VButton>
                );
              })}
            </div>
          )}
          {workbenchQuery.data ? (
            <div className="mt-auto border-t border-vui-border-subtle pt-3">
              <EvolutionDatasetCatalogPanel
                lang={lang}
                copy={{
                  datasetCatalog: copy.datasetsTitle,
                  datasetCatalogAll: copy.datasetCatalogAll,
                  datasetCatalogRunnable: copy.datasetCatalogRunnable,
                  datasetCatalogBlocked: copy.datasetCatalogBlocked,
                  datasetCatalogRoadmap: copy.datasetCatalogRoadmap,
                  datasetCatalogHiddenReason: copy.datasetCatalogHiddenReason,
                }}
                items={datasetCatalog}
                groups={datasetCatalogGroups}
                selectedFilter={datasetFilter}
                onFilterChange={setDatasetFilter}
              />
            </div>
          ) : null}
        </VSurface>

        <VSurface as="article" padding="normal" className="min-h-[240px] min-w-0 overflow-auto">
          {!selectedRecord ? (
            <p className="m-0 text-sm opacity-70">{copy.selectHint}</p>
          ) : (
            <div className="space-y-4">
              <header className="space-y-1 border-b border-vui-border-subtle pb-3">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="m-0 min-w-0 break-words text-lg font-semibold">{selectedRecord.title}</h2>
                  <span className="rounded-full border border-vui-border-subtle px-2 py-0.5 text-xs">{copy.kinds[selectedRecord.kind]}</span>
                </div>
              </header>
              {selectedRecord.kind === "worktree" ? (
                <WorktreeDetail
                  run={detailQuery.data ?? selectedRecord.run}
                  loading={detailQuery.isFetching}
                  error={detailQuery.isError}
                  onRetry={() => void detailQuery.refetch()}
                  lang={lang}
                  returnTo="/evolution/workspace"
                />
              ) : null}
              {selectedRecord.kind === "run" ? <RunDetail run={selectedRecord.run} lang={lang} /> : null}
              {selectedRecord.kind === "autonomous" ? <AutonomousDetail run={selectedRecord.run} lang={lang} returnTo="/evolution/workspace" /> : null}
              {selectedRecord.kind === "transaction" ? <TransactionDetail transaction={selectedRecord.transaction} lang={lang} /> : null}
              {selectedRecord.kind === "proposal" ? <ProposalDetail proposal={selectedRecord.proposal} lang={lang} /> : null}
            </div>
          )}
        </VSurface>
      </div>
    </VTrackWorkbenchPage>
  );
}
