import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { FlaskConical, RefreshCw, Search, X } from "lucide-react";

import {
  getTeamResearchLedgerWorkflow,
  type TeamResearchLedgerExperiment,
  type TeamResearchLedgerProject,
  type TeamResearchLedgerRound,
} from "../../api/teamResearchLedger";
import {
  VButton,
  VInput,
  VStateSurface,
  VStatusChip,
  type VStatusTone,
} from "../../components/vui";
import { AutonomousResearchPanel } from "./autonomous/AutonomousResearchPanel";
import { EvidenceArchive } from "./TeamEvidence";
import { TeamResearchHistory } from "./TeamResearchHistory";
import { TeamResearchWorkflow } from "./TeamResearchWorkflow";
import { TeamRoundPackage } from "./TeamRoundPackage";
import styles from "./TeamResearchLedger.module.css";

import { TEAM_RESEARCH_LEDGER_POLL_INTERVAL_MS } from "./TeamResearchProgress";

export { TEAM_RESEARCH_LEDGER_POLL_INTERVAL_MS };
export const TEAM_RESEARCH_LEDGER_LONG_TEXT_LIMIT = 140;

export type TeamResearchLedgerRoundFilter = "all" | "planned" | "running" | "reviewing" | "ended";

const ROUND_FILTER_DEFINITIONS: ReadonlyArray<{
  id: TeamResearchLedgerRoundFilter;
  zh: string;
  en: string;
}> = [
  { id: "all", zh: "全部", en: "All" },
  { id: "planned", zh: "待计划", en: "Planned" },
  { id: "running", zh: "执行中", en: "Running" },
  { id: "reviewing", zh: "待复核", en: "In review" },
  { id: "ended", zh: "已结束", en: "Ended" },
];

const PLANNED_ROUND_STATUSES = new Set([
  "draft", "ready", "planned", "pending", "queued", "todo", "proposed", "approved",
]);
const RUNNING_ROUND_STATUSES = new Set(["running", "in_progress", "active", "executing"]);
const REVIEWING_ROUND_STATUSES = new Set([
  "reviewing", "review", "awaiting_review", "needs_review", "reviewed",
]);
const ENDED_ROUND_STATUSES = new Set([
  "completed", "complete", "done", "closed", "succeeded", "success", "passed",
  "failed", "error", "rejected", "cancelled", "canceled", "stopped", "archived", "accepted",
]);

export function teamResearchLedgerQueryKey(teamId: string) {
  return ["teams", teamId, "research-r3", "workflow"] as const;
}

type StatusCopy = {
  zh: string;
  en: string;
  tone: VStatusTone;
};

const STATUS_COPY: Record<string, StatusCopy> = {
  draft: { zh: "草稿", en: "Draft", tone: "neutral" },
  planned: { zh: "已规划", en: "Planned", tone: "neutral" },
  ready: { zh: "已就绪", en: "Ready", tone: "neutral" },
  pending: { zh: "待开始", en: "Pending", tone: "neutral" },
  queued: { zh: "排队中", en: "Queued", tone: "neutral" },
  todo: { zh: "待开始", en: "To do", tone: "neutral" },
  proposed: { zh: "待批准", en: "Proposed", tone: "neutral" },
  approved: { zh: "已批准", en: "Approved", tone: "accent" },
  running: { zh: "进行中", en: "Running", tone: "accent" },
  in_progress: { zh: "进行中", en: "In progress", tone: "accent" },
  active: { zh: "进行中", en: "Active", tone: "accent" },
  executing: { zh: "进行中", en: "Executing", tone: "accent" },
  completed: { zh: "已完成", en: "Completed", tone: "success" },
  complete: { zh: "已完成", en: "Complete", tone: "success" },
  done: { zh: "已完成", en: "Done", tone: "success" },
  closed: { zh: "已关闭", en: "Closed", tone: "neutral" },
  succeeded: { zh: "已完成", en: "Succeeded", tone: "success" },
  success: { zh: "已完成", en: "Succeeded", tone: "success" },
  passed: { zh: "已完成", en: "Passed", tone: "success" },
  accepted: { zh: "已采纳", en: "Accepted", tone: "success" },
  failed: { zh: "失败", en: "Failed", tone: "danger" },
  error: { zh: "失败", en: "Error", tone: "danger" },
  rejected: { zh: "未通过", en: "Rejected", tone: "danger" },
  blocked: { zh: "受阻", en: "Blocked", tone: "warning" },
  paused: { zh: "已暂停", en: "Paused", tone: "warning" },
  partial: { zh: "部分完成", en: "Partial", tone: "warning" },
  incomplete: { zh: "未完成", en: "Incomplete", tone: "warning" },
  awaiting_review: { zh: "待复核", en: "Awaiting review", tone: "warning" },
  needs_review: { zh: "待复核", en: "Needs review", tone: "warning" },
  review: { zh: "复核中", en: "In review", tone: "warning" },
  reviewing: { zh: "复核中", en: "Reviewing", tone: "warning" },
  reviewed: { zh: "已复核", en: "Reviewed", tone: "warning" },
  cancelled: { zh: "已取消", en: "Cancelled", tone: "neutral" },
  canceled: { zh: "已取消", en: "Canceled", tone: "neutral" },
  stopped: { zh: "已停止", en: "Stopped", tone: "neutral" },
  archived: { zh: "已归档", en: "Archived", tone: "neutral" },
};

function cleanText(value: unknown) {
  return typeof value === "string" ? value.trim() : "";
}

function safeArray<T>(value: T[] | null | undefined): T[] {
  return Array.isArray(value) ? value : [];
}

function normalizeStatus(value: unknown) {
  return cleanText(value).toLowerCase().replace(/[\s-]+/g, "_");
}

function roundFilterBucket(status: unknown): Exclude<TeamResearchLedgerRoundFilter, "all"> | null {
  const normalized = normalizeStatus(status);
  if (PLANNED_ROUND_STATUSES.has(normalized)) return "planned";
  if (RUNNING_ROUND_STATUSES.has(normalized)) return "running";
  if (REVIEWING_ROUND_STATUSES.has(normalized)) return "reviewing";
  if (ENDED_ROUND_STATUSES.has(normalized)) return "ended";
  return null;
}

function statusPresentation(status: unknown, lang: "zh" | "en"): { label: string; tone: VStatusTone } {
  const raw = cleanText(status);
  const normalized = normalizeStatus(raw);
  const known = STATUS_COPY[normalized];
  if (known) {
    return { label: lang === "zh" ? known.zh : known.en, tone: known.tone };
  }
  return {
    label: raw || (lang === "zh" ? "状态未标明" : "Status unavailable"),
    tone: "neutral",
  };
}

export function formatTimestamp(value: string | number, lang: "zh" | "en", withSeconds = false) {
  if (typeof value === "string" && !value.trim()) return "";
  if (typeof value === "number" && (!Number.isFinite(value) || value <= 0)) return "";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return typeof value === "string" ? value : "";
  return new Intl.DateTimeFormat(lang === "zh" ? "zh-CN" : "en-US", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    ...(withSeconds ? { second: "2-digit" } : {}),
  }).format(parsed);
}

function errorDetail(error: Error | null, mismatch: boolean, lang: "zh" | "en") {
  if (mismatch) {
    return lang === "zh"
      ? "服务端返回的团队标识与当前团队不一致，已隐藏该响应。"
      : "The server response belongs to a different team and was hidden.";
  }
  return error instanceof Error && error.message.trim() ? error.message.trim() : "";
}

function includesQuery(value: unknown, query: string) {
  return Boolean(query) && cleanText(value).toLowerCase().includes(query);
}

function roundUpdatedAtMs(round: TeamResearchLedgerRound) {
  const raw = cleanText(round.updatedAt);
  if (!raw) return Number.NEGATIVE_INFINITY;
  const parsed = Date.parse(raw);
  return Number.isFinite(parsed) ? parsed : Number.NEGATIVE_INFINITY;
}

function sortRoundsNewestFirst(rounds: TeamResearchLedgerRound[]) {
  return rounds
    .map((round, index) => ({ round, index, updatedAt: roundUpdatedAtMs(round) }))
    .sort((left, right) => (
      left.updatedAt === right.updatedAt
        ? left.index - right.index
        : right.updatedAt - left.updatedAt
    ))
    .map(({ round }) => round);
}

function projectMatchesSearch(project: TeamResearchLedgerProject, query: string) {
  return includesQuery(project.projectId, query) || includesQuery(project.title, query);
}

function roundMatchesSearch(round: TeamResearchLedgerRound, query: string) {
  return [round.roundId, round.title, round.objective, round.status]
    .some((value) => includesQuery(value, query));
}

function experimentMatchesSearch(experiment: TeamResearchLedgerExperiment, query: string) {
  return [experiment.experimentId, experiment.title, experiment.status, experiment.reviewSummary]
    .some((value) => includesQuery(value, query));
}

function selectVisibleProjects(
  projects: TeamResearchLedgerProject[],
  statusFilter: TeamResearchLedgerRoundFilter,
  query: string,
) {
  const filterActive = statusFilter !== "all";
  const queryActive = Boolean(query);
  return projects.flatMap((project) => {
    const sortedRounds = sortRoundsNewestFirst(safeArray(project.rounds));
    if (!filterActive && !queryActive) {
      return [{ ...project, rounds: sortedRounds }];
    }
    const projectMatched = queryActive && projectMatchesSearch(project, query);
    const visibleRounds: TeamResearchLedgerRound[] = [];
    for (const round of sortedRounds) {
      if (filterActive && roundFilterBucket(round.status) !== statusFilter) continue;
      if (!queryActive || projectMatched || roundMatchesSearch(round, query)) {
        visibleRounds.push(round);
        continue;
      }
      const experiments = safeArray(round.experiments)
        .filter((experiment) => experimentMatchesSearch(experiment, query));
      if (experiments.length) {
        visibleRounds.push({ ...round, experiments });
      }
    }
    if (visibleRounds.length) {
      return [{ ...project, rounds: visibleRounds }];
    }
    if (!filterActive && projectMatched) {
      return [{ ...project, rounds: [] }];
    }
    return [];
  });
}

function CompactIdentifier({ value }: { value: string }) {
  const identifier = cleanText(value);
  if (!identifier) return null;
  if (identifier.length <= 20) {
    return <code className={styles.recordId}>{identifier}</code>;
  }
  return (
    <details className={styles.idDisclosure} data-testid="research-ledger-long-id">
      <summary className={styles.idSummary}>
        <code className={styles.recordId}>{identifier.slice(0, 10)}…{identifier.slice(-4)}</code>
      </summary>
      <code className={styles.idFull}>{identifier}</code>
    </details>
  );
}

export function ExpandableText({
  text,
  lang,
  forceExpanded = false,
  testId,
}: {
  text: string;
  lang: "zh" | "en";
  forceExpanded?: boolean;
  testId?: string;
}) {
  const [expanded, setExpanded] = useState(false);
  const isLong = text.length > TEAM_RESEARCH_LEDGER_LONG_TEXT_LIMIT;
  const showFull = forceExpanded || expanded || !isLong;
  return (
    <div className={styles.expandableText} data-expanded={showFull ? "true" : "false"} data-testid={testId}>
      <p className={`${styles.textBody} ${showFull ? "" : styles.textBodyClamped}`}>{text}</p>
      {isLong && !forceExpanded ? (
        <VButton
          type="button"
          variant="ghost"
          density="compact"
          contentLayout="plain"
          className={styles.inlineToggle}
          aria-expanded={expanded}
          onPress={() => setExpanded((current) => !current)}
        >
          {expanded
            ? (lang === "zh" ? "收起全文" : "Show less")
            : (lang === "zh" ? "展开全文" : "Show full text")}
        </VButton>
      ) : null}
    </div>
  );
}

export function LedgerStatus({ status, lang }: { status: unknown; lang: "zh" | "en" }) {
  const presentation = statusPresentation(status, lang);
  return <VStatusChip tone={presentation.tone}>{presentation.label}</VStatusChip>;
}

function ExperimentRow({
  experiment,
  lang,
  normalizedQuery,
}: {
  experiment: TeamResearchLedgerExperiment;
  lang: "zh" | "en";
  normalizedQuery: string;
}) {
  const title = cleanText(experiment.title) || (lang === "zh" ? "未命名实验" : "Untitled experiment");
  const experimentId = cleanText(experiment.experimentId);
  const reviewSummary = cleanText(experiment.reviewSummary);
  const conclusionMatched = includesQuery(experiment.reviewSummary, normalizedQuery);
  return (
    <li
      className={styles.experimentRow}
      data-testid="research-ledger-experiment"
      data-experiment-id={experimentId}
    >
      <div className={styles.experimentIdentity}>
        <h5 className={styles.experimentTitle}>{title}</h5>
        <CompactIdentifier value={experimentId} />
      </div>
      <div className={styles.experimentStatus}>
        <LedgerStatus status={experiment.status} lang={lang} />
      </div>
      <div className={styles.conclusion}>
        <span className={styles.conclusionLabel}>{lang === "zh" ? "结论" : "Conclusion"}</span>
        <ExpandableText
          text={reviewSummary || (lang === "zh" ? "暂无结论" : "No conclusion yet")}
          lang={lang}
          forceExpanded={conclusionMatched}
          testId="research-ledger-conclusion"
        />
      </div>
    </li>
  );
}

function RoundItem({
  teamId,
  round,
  index,
  lang,
  normalizedQuery,
}: {
  teamId: string;
  round: TeamResearchLedgerRound;
  index: number;
  lang: "zh" | "en";
  normalizedQuery: string;
}) {
  const title = cleanText(round.title) || (lang === "zh" ? "未命名轮次" : "Untitled round");
  const roundId = cleanText(round.roundId);
  const objective = cleanText(round.objective);
  const updatedAt = cleanText(round.updatedAt);
  const formattedUpdatedAt = formatTimestamp(updatedAt, lang);
  const experiments = safeArray(round.experiments);
  const objectiveMatched = includesQuery(round.objective, normalizedQuery);

  return (
    <li
      className={styles.roundCard}
      data-testid="research-ledger-round"
      data-round-id={roundId}
    >
      <div className={styles.roundHeader}>
        <span className={styles.roundOrder} aria-hidden="true">{index + 1}</span>
        <div className={styles.roundHeading}>
          <div className={styles.roundTitleRow}>
            <h4 className={styles.roundTitle}>{title}</h4>
            <CompactIdentifier value={roundId} />
          </div>
          <div className={styles.objective}>
            <span className={styles.fieldLabel}>{lang === "zh" ? "规划目标" : "Objective"}</span>
            <ExpandableText
              text={objective || (lang === "zh" ? "未填写规划目标" : "No objective recorded")}
              lang={lang}
              forceExpanded={objectiveMatched}
              testId="research-ledger-objective"
            />
          </div>
        </div>
        <div className={styles.roundMeta}>
          <LedgerStatus status={round.status} lang={lang} />
          {formattedUpdatedAt ? (
            <time className={styles.roundTime} dateTime={updatedAt || undefined}>
              {formattedUpdatedAt}
            </time>
          ) : null}
        </div>
      </div>
      {experiments.length ? (
        <ul
          className={styles.experimentList}
          aria-label={lang === "zh" ? `${title}的实验` : `Experiments in ${title}`}
        >
          {experiments.map((experiment, experimentIndex) => (
            <ExperimentRow
              key={`${cleanText(experiment.experimentId) || "experiment"}-${experimentIndex}`}
              experiment={experiment}
              lang={lang}
              normalizedQuery={normalizedQuery}
            />
          ))}
        </ul>
      ) : (
        <p className={styles.emptyInline}>{lang === "zh" ? "尚无实验记录" : "No experiments recorded"}</p>
      )}
      {experiments.length > 0 && roundId && (
        <TeamRoundPackage teamId={teamId} roundId={roundId} experiments={experiments} lang={lang} />
      )}
    </li>
  );
}

function ProjectItem({
  teamId,
  project,
  index,
  lang,
  normalizedQuery,
}: {
  teamId: string;
  project: TeamResearchLedgerProject;
  index: number;
  lang: "zh" | "en";
  normalizedQuery: string;
}) {
  const title = cleanText(project.title) || (lang === "zh" ? "未命名项目" : "Untitled project");
  const projectId = cleanText(project.projectId);
  const rounds = safeArray(project.rounds);
  const experimentCount = rounds.reduce((total, round) => total + safeArray(round.experiments).length, 0);
  return (
    <li
      className={styles.projectCard}
      data-testid="research-ledger-project"
      data-project-id={projectId}
    >
      <header className={styles.projectHeader}>
        <span className={styles.projectOrder} aria-hidden="true">{index + 1}</span>
        <div className={styles.projectHeading}>
          <h3 className={styles.projectTitle}>{title}</h3>
          <CompactIdentifier value={projectId} />
        </div>
        <div className={styles.projectCounts}>
          <span className={styles.countBadge}>
            {lang === "zh" ? `${rounds.length} 个轮次` : `${rounds.length} rounds`}
          </span>
          <span className={styles.countBadge}>
            {lang === "zh" ? `${experimentCount} 项实验` : `${experimentCount} experiments`}
          </span>
        </div>
      </header>
      {rounds.length ? (
        <ol className={styles.roundList} aria-label={lang === "zh" ? `${title}的科研轮次` : `Research rounds for ${title}`}>
          {rounds.map((round, roundIndex) => (
            <RoundItem
              teamId={teamId}
              key={`${cleanText(round.roundId) || "round"}-${roundIndex}`}
              round={round}
              index={roundIndex}
              lang={lang}
              normalizedQuery={normalizedQuery}
            />
          ))}
        </ol>
      ) : (
        <p className={styles.emptyInline}>{lang === "zh" ? "尚无轮次记录" : "No rounds recorded"}</p>
      )}
    </li>
  );
}

export type TeamResearchLedgerProps = {
  teamId: string;
  lang: "zh" | "en";
  /** Only the visible research view may request or poll the ledger. */
  active: boolean;
};

export function TeamResearchLedger({ teamId, lang, active }: TeamResearchLedgerProps) {
  const scopedTeamId = cleanText(teamId);
  const [experimentTeam, setExperimentTeam] = useState("");
  const showExperiments = Boolean(scopedTeamId) && experimentTeam === scopedTeamId;
  const [statusFilter, setStatusFilter] = useState<TeamResearchLedgerRoundFilter>("all");
  const [searchQuery, setSearchQuery] = useState("");
  useEffect(() => {
    setStatusFilter("all");
    setSearchQuery("");
    setExperimentTeam("");
  }, [scopedTeamId]);
  const query = useQuery({
    queryKey: teamResearchLedgerQueryKey(scopedTeamId),
    queryFn: ({ signal }) => getTeamResearchLedgerWorkflow(scopedTeamId, { signal }),
    enabled: active && !showExperiments && Boolean(scopedTeamId),
    refetchInterval: active && !showExperiments ? TEAM_RESEARCH_LEDGER_POLL_INTERVAL_MS : false,
    refetchIntervalInBackground: false,
  });

  const payload = query.data;
  const teamMismatch = Boolean(payload && cleanText(payload.teamId) !== scopedTeamId);
  const data = payload && !teamMismatch ? payload : undefined;
  const run = data?.automation;
  const reviewing = run?.teamId === scopedTeamId && (run.stage === "review_ready" || run.stage === "reviewing");
  const projects = safeArray(data?.projects).map(project => reviewing ? {
    ...project,
    rounds: safeArray(project.rounds).map(round =>
      round.roundId === run.roundId && round.status === "running" ? { ...round, status: "awaiting_review" } : round),
  } : project);
  const roundCount = projects.reduce((total, project) => total + safeArray(project.rounds).length, 0);
  const experimentCount = projects.reduce(
    (total, project) => total + safeArray(project.rounds).reduce(
      (roundTotal, round) => roundTotal + safeArray(round.experiments).length,
      0,
    ),
    0,
  );
  const roundFilterCounts: Record<TeamResearchLedgerRoundFilter, number> = {
    all: 0,
    planned: 0,
    running: 0,
    reviewing: 0,
    ended: 0,
  };
  for (const project of projects) {
    for (const round of safeArray(project.rounds)) {
      roundFilterCounts.all += 1;
      const bucket = roundFilterBucket(round.status);
      if (bucket) roundFilterCounts[bucket] += 1;
    }
  }
  const normalizedQuery = searchQuery.trim().toLowerCase();
  const hasActiveViewFilter = statusFilter !== "all" || Boolean(normalizedQuery);
  const visibleProjects = data
    ? selectVisibleProjects(projects, statusFilter, normalizedQuery)
    : [];
  const visibleRoundCount = visibleProjects.reduce(
    (total, project) => total + safeArray(project.rounds).length,
    0,
  );
  const clearViewFilters = () => {
    setStatusFilter("all");
    setSearchQuery("");
  };
  const hasSyncError = Boolean(query.error) || teamMismatch;
  const syncLabel = !scopedTeamId
    ? (lang === "zh" ? "未选择团队" : "No team selected")
    : query.isFetching
      ? (lang === "zh" ? "同步中" : "Syncing")
      : hasSyncError
        ? (lang === "zh" ? "同步失败" : "Sync failed")
        : data
          ? (lang === "zh" ? "已同步" : "Synced")
          : (lang === "zh" ? "等待同步" : "Waiting to sync");
  const syncTone: VStatusTone = !scopedTeamId
    ? "neutral"
    : query.isFetching
      ? "accent"
      : hasSyncError
        ? "danger"
        : data
          ? "success"
          : "neutral";
  const updatedAtLabel = formatTimestamp(query.dataUpdatedAt, lang, true);
  const errorMessage = errorDetail(query.error, teamMismatch, lang);
  const emptyProjectsTitle = lang === "zh" ? "还没有科研账本" : "No research ledger yet";
  const emptyProjectsBody = lang === "zh"
    ? "该团队尚未记录 R3 项目、轮次或实验。"
    : "This team has no recorded R3 projects, rounds, or experiments yet.";
  const errorTitle = teamMismatch
    ? (lang === "zh" ? "账本与当前团队不一致" : "Ledger belongs to another team")
    : (lang === "zh" ? "科研账本读取失败" : "Could not load the research ledger");
  const r4StatusLabel = data?.r4Enabled
    ? (lang === "zh" ? "R4 已启用 · CPU 验证" : "R4 enabled · CPU validation")
    : (lang === "zh" ? "R4 未启用" : "R4 disabled");
  const r4StatusTitle = data?.r4Enabled
    ? (lang === "zh"
      ? "R4 使用 CPU 验证运行时，不调度 GPU"
      : "R4 uses the CPU validation runtime and does not schedule GPU")
    : undefined;

  if (showExperiments) {
    return active ? <AutonomousResearchPanel teamId={scopedTeamId} lang={lang} onBack={() => setExperimentTeam("")} /> : null;
  }

  return (
    <section
      className={styles.root}
      aria-label={lang === "zh" ? "科研账本" : "Research ledger"}
      aria-busy={query.isFetching || undefined}
      data-testid="team-research-ledger"
      data-vui="research-ledger"
      data-team-id={scopedTeamId}
    >
      <header className={styles.toolbar}>
        <div className={styles.heading}>
          <span className={styles.headingIcon} aria-hidden="true">
            <FlaskConical size={16} />
          </span>
          <div className={styles.headingCopy}>
            <p className={styles.eyebrow}>{lang === "zh" ? "实时科研账本" : "Live research ledger"}</p>
            <h2 className={styles.title}>{lang === "zh" ? "R3 规划、轮次与实验" : "R3 plans, rounds, and experiments"}</h2>
          </div>
        </div>
        <div className={styles.statusGroup}>
          <VButton type="button" variant="primary" density="compact" isDisabled={!scopedTeamId}
            onPress={() => setExperimentTeam(scopedTeamId)}>
            {lang === "zh" ? "自主科研" : "Autonomous research"}
          </VButton>
          {data ? (
            <VStatusChip
              data-testid="research-ledger-r4-status"
              tone={data.r4Enabled ? "success" : "neutral"}
              title={r4StatusTitle}
            >
              {r4StatusLabel}
            </VStatusChip>
          ) : null}
          <span className={styles.syncInfo} role="status" aria-live="polite">
            <VStatusChip data-testid="research-ledger-sync-status" tone={syncTone}>{syncLabel}</VStatusChip>
            {updatedAtLabel ? (
              <span className={styles.updatedAt}>
                {lang === "zh" ? "更新于 " : "Updated "}{updatedAtLabel}
              </span>
            ) : null}
            {scopedTeamId ? (
              <span className={styles.pollHint}>
                {lang === "zh"
                  ? `每 ${TEAM_RESEARCH_LEDGER_POLL_INTERVAL_MS / 1000} 秒自动同步`
                  : `Auto-sync every ${TEAM_RESEARCH_LEDGER_POLL_INTERVAL_MS / 1000}s`}
              </span>
            ) : null}
          </span>
          <VButton
            type="button"
            variant="secondary"
            density="compact"
            icon={<RefreshCw size={13} aria-hidden="true" />}
            isPending={query.isFetching}
            isDisabled={!scopedTeamId}
            aria-label={lang === "zh" ? "刷新科研账本" : "Refresh research ledger"}
            onPress={() => { void query.refetch(); }}
          >
            {query.isFetching
              ? (lang === "zh" ? "刷新中" : "Refreshing")
              : (lang === "zh" ? "刷新" : "Refresh")}
          </VButton>
        </div>
      </header>

      {data && (
        <TeamResearchWorkflow
          data={data}
          lang={lang}
          onRound={id => { setStatusFilter("all"); setSearchQuery(id); }}
        />
      )}
      {data ? (
        <div className={styles.summaryStrip} aria-label={lang === "zh" ? "账本概览" : "Ledger overview"}>
          <span className={styles.summaryItem}>
            <strong>{projects.length}</strong>
            {lang === "zh" ? "项目" : "projects"}
          </span>
          <span className={styles.summaryItem}>
            <strong>{roundCount}</strong>
            {lang === "zh" ? "轮次" : "rounds"}
          </span>
          <span className={styles.summaryItem}>
            <strong>{experimentCount}</strong>
            {lang === "zh" ? "实验" : "experiments"}
          </span>
        </div>
      ) : null}

      {data && projects.length ? (
        <div className={styles.flowControls} data-testid="research-ledger-flow-controls">
          <div
            className={styles.filterGroup}
            role="group"
            aria-label={lang === "zh" ? "按轮次状态筛选" : "Filter rounds by status"}
          >
            {ROUND_FILTER_DEFINITIONS.map((filter) => {
              const selected = statusFilter === filter.id;
              return (
                <VButton
                  key={filter.id}
                  type="button"
                  variant="ghost"
                  density="compact"
                  contentLayout="plain"
                  className={`${styles.filterButton} ${selected ? styles.filterButtonActive : ""}`}
                  aria-pressed={selected}
                  data-testid={`research-ledger-filter-${filter.id}`}
                  onPress={() => setStatusFilter(filter.id)}
                >
                  {lang === "zh" ? filter.zh : filter.en}
                  <span
                    className={styles.filterCount}
                    data-testid={`research-ledger-filter-count-${filter.id}`}
                  >
                    {roundFilterCounts[filter.id]}
                  </span>
                </VButton>
              );
            })}
          </div>
          <div
            className={styles.searchBox}
            role="search"
            aria-label={lang === "zh" ? "查找科研账本" : "Search research ledger"}
          >
            <Search size={13} className={styles.searchIcon} aria-hidden="true" />
            <VInput
              type="search"
              value={searchQuery}
              autoComplete="off"
              spellCheck={false}
              enterKeyHint="search"
              placeholder={lang === "zh" ? "查找轮次、实验或结论" : "Find rounds, experiments, or conclusions"}
              aria-label={lang === "zh" ? "查找科研轮次或实验" : "Search research rounds or experiments"}
              data-testid="research-ledger-search"
              onChange={(event) => setSearchQuery(event.currentTarget.value)}
            />
            {searchQuery ? (
              <VButton
                type="button"
                variant="ghost"
                density="compact"
                contentLayout="plain"
                isIconOnly
                className={styles.searchClear}
                aria-label={lang === "zh" ? "清除科研账本查找" : "Clear research ledger search"}
                title={lang === "zh" ? "清除查找" : "Clear search"}
                onPress={() => setSearchQuery("")}
              >
                <X size={12} aria-hidden="true" />
              </VButton>
            ) : null}
          </div>
          {hasActiveViewFilter ? (
            <p className={styles.resultSummary} role="status" data-testid="research-ledger-result-count">
              {lang === "zh"
                ? `当前显示 ${visibleRoundCount} / ${roundCount} 个轮次`
                : `Showing ${visibleRoundCount} of ${roundCount} rounds`}
            </p>
          ) : null}
        </div>
      ) : null}

      {data && active && (
        <EvidenceArchive key={"archive-" + scopedTeamId} teamId={scopedTeamId} zh={lang === "zh"}
          onRound={id => { setStatusFilter("all"); setSearchQuery(id); }} />
      )}
      {data && active && (
        <TeamResearchHistory
          key={scopedTeamId}
          teamId={scopedTeamId}
          lang={lang}
          onRound={id => { setStatusFilter("all"); setSearchQuery(id); }}
        />
      )}

      {hasSyncError && data ? (
        <p className={styles.syncError} role="alert" data-testid="research-ledger-sync-error">
          <span>
            {lang === "zh" ? "自动同步失败，当前显示上次同步的数据。" : "Auto-sync failed. Showing the last synced data."}
          </span>
          {errorMessage ? <code className={styles.loadErrorDetail}>{errorMessage}</code> : null}
        </p>
      ) : null}

      {!scopedTeamId ? (
        <VStateSurface
          tone="empty"
          title={lang === "zh" ? "请先选择团队" : "Select a team first"}
        >
          {lang === "zh" ? "科研账本按团队隔离读取。" : "Research ledgers are loaded per team."}
        </VStateSurface>
      ) : data ? (
        visibleProjects.length ? (
          <ol className={styles.projectList} aria-label={lang === "zh" ? "科研项目" : "Research projects"}>
            {visibleProjects.map((project, projectIndex) => (
              <ProjectItem
                teamId={scopedTeamId}
                key={`${cleanText(project.projectId) || "project"}-${projectIndex}`}
                project={project}
                index={projectIndex}
                lang={lang}
                normalizedQuery={normalizedQuery}
              />
            ))}
          </ol>
        ) : projects.length && hasActiveViewFilter ? (
          <VStateSurface
            tone="empty"
            data-testid="research-ledger-no-matches"
            title={lang === "zh" ? "没有符合条件的科研轮次" : "No matching research rounds"}
            actions={(
              <VButton
                type="button"
                variant="secondary"
                density="compact"
                data-testid="research-ledger-clear-filters"
                onPress={clearViewFilters}
              >
                {lang === "zh" ? "清除筛选" : "Clear filters"}
              </VButton>
            )}
          >
            {lang === "zh"
              ? `当前状态或查找条件下没有轮次，账本中的 ${roundCount} 个轮次仍完整保留。`
              : `No rounds match the current status or search. All ${roundCount} ledger rounds remain intact.`}
          </VStateSurface>
        ) : (
          <VStateSurface
            tone="empty"
            data-testid="research-ledger-empty"
            title={emptyProjectsTitle}
          >
            {emptyProjectsBody}
          </VStateSurface>
        )
      ) : query.isPending ? (
        <VStateSurface
          tone="loading"
          data-testid="research-ledger-loading"
          title={lang === "zh" ? "正在读取科研账本" : "Loading research ledger"}
          skeletonLines={3}
        >
          {lang === "zh" ? "正在同步该团队的 R3 规划与实验记录。" : "Syncing this team's R3 plans and experiment records."}
        </VStateSurface>
      ) : (
        <VStateSurface
          tone="error"
          role="alert"
          data-testid="research-ledger-error"
          title={errorTitle}
        >
          <span className={styles.loadError}>
            <span>
              {lang === "zh"
                ? "无法读取该团队的科研账本，请稍后重试。"
                : "The team's research ledger could not be loaded. Try again shortly."}
            </span>
            {errorMessage ? <code className={styles.loadErrorDetail}>{errorMessage}</code> : null}
          </span>
        </VStateSurface>
      )}
    </section>
  );
}
