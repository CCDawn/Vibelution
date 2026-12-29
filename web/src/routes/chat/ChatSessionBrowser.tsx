import { usePendingWork } from "./usePendingWork";
import { useEffect, useMemo, useState, type KeyboardEvent as ReactKeyboardEvent, type RefObject } from "react";
import {
  ArrowUpRight,
  Clock3,
  MessageSquareText,
  Plus,
  Search,
  SearchX,
  UsersRound,
} from "lucide-react";

import type { AgentInstance, SessionSummary } from "../../api/types";
import { VButton, VInput, VStateSurface } from "../../components/vui";
import { sessionAgentDisplayInfo } from "../agentDisplay";
import {
  groupSessionsByTimeline,
  sortSessionsStableRecency,
  type SessionListDateBucket,
} from "./sessionListGrouping";
import { formatRelativeTime } from "../chatShellFormat";
import { avatarImageUrlFrom, avatarInitials, renderAgentAvatar } from "./chatRoutePresentation";
import {
  TASK_CENTER_FILTER_ORDER,
  withTaskReceipts,
  classifyTaskSession,
  needsTaskAction,
  countTaskCenterStates,
  taskEvidenceLabel,
  taskNextStepLabel,
  taskResultSummaryLabel,
  taskStatusLabel,
  type TaskCenterFilter,
  type TaskCenterState,
} from "./chatSessionTaskCenterModel";
import { TaskBriefing } from "./TaskBriefing";
import styles from "./ChatSessionBrowser.styles";

const TASK_RENDER_BATCH = 60;

export type TaskCenterView = {
  query: string;
  statusFilter: TaskCenterFilter;
  includeEmpty: boolean;
  briefing: boolean;
};

export type ChatSessionBrowserProps = {
  sessions: SessionSummary[];
  agentsById: Map<string, AgentInstance>;
  activeSessionId: string | null;
  viewRef?: RefObject<TaskCenterView | null>;
  lang: "zh" | "en";
  resolveModelLabel: (modelId: string) => string | undefined;
  runtimeRunningSessionIds?: readonly string[];
  /** Fresh local optimistic turns; outranks a summary stuck on ``ready``. */
  optimisticRunningSessionIds?: readonly string[];
  sessionIdsNeedingApproval?: readonly string[];
  receiptsUnavailable?: boolean;
  receiptsLoading?: boolean;
  loading?: boolean;
  error?: string;
  createPending?: boolean;
  createDisabled?: boolean;
  onOpen: (sessionId: string) => void;
  onCreate: () => void;
  onRetry: () => void;
};

type DisplayBucket = SessionListDateBucket | "undated" | "attention";

const STATUS_CLASS: Record<TaskCenterState, string> = {
  approval: styles.status_approval,
  needs_continue: styles.status_needs_continue,
  tool_issue: styles.status_tool_issue,
  running: styles.status_running,
  ended: styles.status_ended,
  ready: styles.status_ready,
};

const COPY = {
  zh: {
    title: "任务中心",
    create: "新建会话",
    search: "搜索任务标题、结果、下一步、Agent 或团队",
    overviewTitle: "任务总览",
    overviewLabel: "任务分组与计数",
    filters: {
      all: "全部会话",
      approval: "待审批",
      needs_continue: "待继续",
      tool_issue: "执行异常",
      running: "运行中",
      ended: "已结束",
      ready: "可继续",
    },
    filterAria: (label: string, count: number) => `${label}：${count} 个会话`,
    resultCount: (visible: number, total: number, filtered: boolean) =>
      filtered ? `显示 ${visible} / ${total} 个会话` : `共 ${total} 个会话`,
    groups: { attention: "需要我处理", today: "今天", yesterday: "昨天", thisWeek: "本周", earlier: "更早", undated: "日期未知" },
    unknownAgent: "未知 Agent",
    unknownModel: "模型未指定",
    resultSummary: "结果摘要",
    nextStep: "下一步",
    openSession: "打开原会话",
    emptyTitle: "还没有任务会话",
    emptyDescription: "新建一个会话，开始跟踪进展、结果与下一步。",
    noMatchesTitle: "没有找到匹配的任务会话",
    noMatchesDescription: "调整关键词或切换任务分组后再试。",
    clearFilters: "清除筛选",
    loading: "正在加载任务…",
    loadingDescription: "正在整理最近的任务会话。",
    errorTitle: "任务暂时无法加载",
    retry: "重试",
    refreshing: "正在更新任务列表…",
    team: "团队",
  },
  en: {
    title: "Task center",
    create: "New session",
    search: "Search tasks, results, next steps, Agents, or teams",
    overviewTitle: "Task overview",
    overviewLabel: "Task groups and counts",
    filters: {
      all: "All sessions",
      approval: "Approval",
      needs_continue: "Needs continuation",
      tool_issue: "Issues",
      running: "Running",
      ended: "Ended",
      ready: "Ready",
    },
    filterAria: (label: string, count: number) => `${label}: ${count} ${count === 1 ? "session" : "sessions"}`,
    resultCount: (visible: number, total: number, filtered: boolean) =>
      filtered
        ? `Showing ${visible} of ${total} ${total === 1 ? "session" : "sessions"}`
        : `${total} ${total === 1 ? "session" : "sessions"}`,
    groups: { attention: "Needs attention", today: "Today", yesterday: "Yesterday", thisWeek: "This week", earlier: "Earlier", undated: "Date unknown" },
    unknownAgent: "Unknown Agent",
    unknownModel: "Model not set",
    resultSummary: "Result summary",
    nextStep: "Next step",
    openSession: "Open original session",
    emptyTitle: "No task sessions yet",
    emptyDescription: "Create a session to start tracking progress, results, and next steps.",
    noMatchesTitle: "No matching task sessions",
    noMatchesDescription: "Try another query or switch task groups.",
    clearFilters: "Clear filters",
    loading: "Loading tasks…",
    loadingDescription: "Gathering recent task sessions.",
    errorTitle: "Tasks could not be loaded",
    retry: "Retry",
    refreshing: "Updating tasks…",
    team: "Team",
  },
} as const;

function timestampFor(session: SessionSummary) {
  return String(session.updatedAt || session.lastActive || "").trim();
}

function teamNameFor(session: SessionSummary) {
  return String(
    session.teamName
      || session.experimentBinding?.experimentName
      || session.teamId
      || session.experimentBinding?.teamId
      || "",
  ).trim();
}

export function SessionTaskCenter(props: ChatSessionBrowserProps) {
  const outcomes = usePendingWork();
  const sessions = useMemo(() => withTaskReceipts(props.sessions, outcomes.data), [props.sessions, outcomes.data]);
  return <ChatSessionBrowser {...props} sessions={sessions} receiptsLoading={outcomes.isPending} receiptsUnavailable={outcomes.isError}/>;
}

export function ChatSessionBrowser({
  receiptsUnavailable,
  receiptsLoading,
  sessions,
  agentsById,
  activeSessionId,
  viewRef,
  lang,
  resolveModelLabel,
  runtimeRunningSessionIds = [],
  optimisticRunningSessionIds = [],
  sessionIdsNeedingApproval = [],
  loading = false,
  error,
  createPending = false,
  createDisabled = false,
  onOpen,
  onCreate,
  onRetry,
}: ChatSessionBrowserProps) {
  const [briefing, setBriefing] = useState(() => viewRef?.current?.briefing ?? false);
  const [rowLimit, setRowLimit] = useState(TASK_RENDER_BATCH);
  const [query, setQuery] = useState(() => viewRef?.current?.query ?? "");
  const [includeEmpty, setIncludeEmpty] = useState(() => viewRef?.current?.includeEmpty ?? false);
  const [statusFilter, setStatusFilter] = useState<TaskCenterFilter>(() => viewRef?.current?.statusFilter ?? "all");
  useEffect(() => {
    if (!viewRef) return;
    viewRef.current = { query, statusFilter, includeEmpty, briefing };
  }, [viewRef, query, statusFilter, includeEmpty, briefing]);
  const copy = COPY[lang];
  const locale = lang === "zh" ? "zh-CN" : "en-US";
  const nowMs = Date.now();
  const runtimeIds = useMemo(() => new Set(runtimeRunningSessionIds), [runtimeRunningSessionIds]);
  const optimisticIds = useMemo(() => new Set(optimisticRunningSessionIds), [optimisticRunningSessionIds]);
  const approvalIds = useMemo(() => new Set(sessionIdsNeedingApproval), [sessionIdsNeedingApproval]);

  const rows = useMemo(() => sessions.map((session) => {
    const agent = session.agentId ? agentsById.get(session.agentId) : undefined;
    const display = sessionAgentDisplayInfo(session, agent, lang, resolveModelLabel);
    const task = classifyTaskSession(session, {
      needsApproval: approvalIds.has(session.id),
      optimisticRunning: optimisticIds.has(session.id),
      runtimeRunning: runtimeIds.has(session.id),
    });
    const timestamp = timestampFor(session);
    const teamName = teamNameFor(session);
    const avatarUrl = avatarImageUrlFrom(agent, session) || undefined;
    const fallback = avatarInitials(session.agentCode || agent?.agentCode, display.name, "AI");
    return { session, display, task, timestamp, teamName, avatarUrl, fallback };
  }), [sessions, agentsById, lang, resolveModelLabel, approvalIds, runtimeIds, optimisticIds]);

  const counts = useMemo(
    () => countTaskCenterStates(rows.map((row) => row.task)),
    [rows],
  );
  const normalizedQuery = query.trim().toLocaleLowerCase(locale);
  const emptyIds = new Set(rows.filter(({ session, task }) => task.state === "ready" && task.detail === "ready"
    && session.status === "ready" && (!session.taskTitle || session.taskTitle === session.agentDisplayName)
    && (!session.lastTurnStatus || session.lastTurnStatus === "ready") && !session.lastTurnTerminalTurnId && !session.taskSummary && !task.resultSummary
    && !task.receipt.total && !session.pinnedAtMs && session.title === session.agentDisplayName).map(({ session }) => session.id));
  const canCollapse = !normalizedQuery && statusFilter === "all" && emptyIds.size > 0;
  const collapsed = canCollapse && !includeEmpty;
  const hasQueryOrStatusFilter = Boolean(normalizedQuery) || statusFilter !== "all";
  const incomplete = loading || Boolean(error) || receiptsLoading;
  const filteredRows = briefing ? [] : rows.filter(({ session, display, task, teamName }) => {
    if (collapsed && emptyIds.has(session.id)) return false;
    if (statusFilter !== "all" && task.state !== statusFilter) {
      return false;
    }
    if (!normalizedQuery) return true;
    const searchable = [
      task.title,
      session.title,
      session.taskTitle,
      task.resultSummary,
      task.nextStep,
      task.cardStatus,
      task.reason,
      ...task.changedFiles,
      ...task.validations,
      session.resultCard?.title,
      session.resultCard?.summary,
      display.name,
      display.functionLabel,
      display.modelLabel,
      teamName,
      session.teamId,
      ...(session.searchSnippets ?? []),
    ].filter(Boolean).join(" ").toLocaleLowerCase(locale);
    return searchable.includes(normalizedQuery);
  });
  const groupedSessions = useMemo(() => {
    const urgent = [];
    const filteredSessions = [];
    for (const row of filteredRows) {
      if (!hasQueryOrStatusFilter && needsTaskAction(row.task)) urgent.push(row.session);
      else filteredSessions.push(row.session);
    }
    const groups = groupSessionsByTimeline(filteredSessions, nowMs).map((group) => ({
      bucket: group.bucket as DisplayBucket,
      sessions: group.sessions,
    }));
    const datedIds = new Set(groups.flatMap((group) => group.sessions.map((session) => session.id)));
    // Same deterministic key as the rail (updatedAt DESC, id DESC); undated
    // rows have no parsable timestamp, so they fall back to the id DESC order.
    const undated = sortSessionsStableRecency(
      filteredSessions.filter((session) => !datedIds.has(session.id)),
    );
    if (undated.length) groups.push({ bucket: "undated", sessions: undated });
    if (urgent.length) groups.unshift({ bucket: "attention", sessions: sortSessionsStableRecency(urgent) });
    return groups;
  }, [filteredRows, hasQueryOrStatusFilter, nowMs]);
  const rowById = new Map(filteredRows.map((row) => [row.session.id, row]));
  // Limit only the rendered cards. Search, counters and Enter use the full result.
  const visibleGroups = [];
  let remaining = rowLimit;
  for (const group of groupedSessions) {
    if (remaining <= 0) break;
    visibleGroups.push({ ...group, visible: group.sessions.slice(0, remaining) });
    remaining -= group.sessions.length;
  }
  const hasMore = rowLimit < filteredRows.length;
  const showMore = () => setRowLimit(rowLimit + TASK_RENDER_BATCH);

  const canOpenMatch = !incomplete && Boolean(normalizedQuery) && filteredRows.length === 1;
  function handleSearchKeyDown(event: ReactKeyboardEvent<HTMLInputElement>) {
    if (event.key !== "Enter" || event.repeat || event.nativeEvent.isComposing || event.keyCode === 229
      || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey
      || !canOpenMatch) return;
    event.preventDefault();
    onOpen(filteredRows[0].session.id);
  }

  const zh = lang === "zh";
  const receiptWarning = receiptsUnavailable
    ? (zh ? "部分任务结果暂时无法更新，请打开原会话核对。" : "Some results could not refresh. Check the source session.")
    : "";
  const showBriefing = briefing && sessions.length > 0;
  const createButton = (
    <VButton
      variant="primary"
      icon={<Plus size={15} aria-hidden="true" />}
      className={styles.createButton}
      isPending={createPending}
      isDisabled={createDisabled}
      onPress={onCreate}
    >
      {copy.create}
    </VButton>
  );

  return (
    <main className={styles.root} aria-labelledby="chat-session-browser-title"
      onScroll={hasMore ? ({ currentTarget: pane }) => {
        if (pane.scrollHeight - pane.scrollTop - pane.clientHeight <= pane.clientHeight) showMore();
      } : undefined}>
      <header className={styles.header}>
        <div className={styles.headingCopy}>
          <h1 id="chat-session-browser-title" className={styles.title}>{copy.title}</h1>
          {showBriefing && <p className={styles.description}>
            {zh ? "工作简报 · 回顾进展、核对证据，优先处理需要你决定的事项。" : "Work briefing · Review progress, evidence and decisions."}
          </p>}
        </div>
        <div className={styles.headerButtons}>
          {sessions.length > 0 && <VButton variant="secondary" className={styles.createButton}
            data-task-briefing-toggle="" onPress={() => setBriefing(!briefing)}>
            {showBriefing ? (zh ? "返回任务列表" : "Back to tasks") : (zh ? "工作简报" : "Work briefing")}
          </VButton>}
          {createButton}
        </div>
      </header>
      {showBriefing ? (
        <>
          {error && <VStateSurface tone="error" density="compact" title={copy.errorTitle}
            actions={<VButton variant="secondary" onPress={onRetry}>{copy.retry}</VButton>}>{error}</VStateSurface>}
          <TaskBriefing rows={rows} lang={lang} onOpen={onOpen} loading={receiptsLoading || loading}
            warning={[error && copy.errorTitle, receiptWarning].filter(Boolean).join(" · ")} />
        </>
      ) : <>
      {receiptWarning && <p role="status">{receiptWarning}</p>}

      <div className={styles.tools}>
        <label className={styles.search}>
          <Search size={16} aria-hidden="true" />
          <VInput
            type="search"
            className={styles.searchInput}
            value={query}
            onChange={(event) => { setQuery(event.currentTarget.value); setRowLimit(TASK_RENDER_BATCH); }}
            onKeyDown={handleSearchKeyDown}
            placeholder={copy.search}
            aria-label={copy.search}
            aria-keyshortcuts={canOpenMatch ? "Enter" : undefined}
            autoComplete="off"
          />
        </label>
        {hasQueryOrStatusFilter ? (
          <VButton type="button" variant="secondary" className={styles.filterAction} density="compact" onPress={() => { setQuery(""); setStatusFilter("all"); setRowLimit(TASK_RENDER_BATCH); }}>
            {copy.clearFilters}
          </VButton>
        ) : canCollapse ? (
          <VButton type="button" variant="secondary" className={styles.filterAction} density="compact" aria-expanded={!collapsed} onPress={() => { setIncludeEmpty(!includeEmpty); setRowLimit(TASK_RENDER_BATCH); }}>
            {lang === "zh" ? (collapsed ? "显示无摘要会话" : "收起无摘要会话") : (collapsed ? "Show sessions without summaries" : "Hide sessions without summaries")} ({emptyIds.size})
          </VButton>
        ) : null}
      </div>

      <section className={styles.overview} aria-labelledby="chat-session-task-overview-title">
        <h2 id="chat-session-task-overview-title" className="sr-only">{copy.overviewTitle}</h2>
        <div className={styles.filters} role="group" aria-label={copy.overviewLabel}>
          {TASK_CENTER_FILTER_ORDER.map((filterId) => {
            const label = copy.filters[filterId];
            const count = counts[filterId];
            const active = statusFilter === filterId;
            return (
              <VButton
                key={filterId}
                variant="ghost"
                contentLayout="plain"
                aria-pressed={active}
                aria-label={copy.filterAria(label, count)}
                data-session-status-filter={filterId}
                data-task-count={count}
                className={`${styles.filter}${active ? ` ${styles.filterActive}` : ""}`}
                onPress={() => { setStatusFilter(filterId); setRowLimit(TASK_RENDER_BATCH); }}
              >
                <span className={styles.filterLabel}>{label}</span>
                <span className={styles.filterCount}>{count}</span>
              </VButton>
            );
          })}
        </div>
      </section>

      {loading && sessions.length === 0 ? (
        <VStateSurface
          tone="loading"
          fill
          title={copy.loading}
          className={styles.state}
        >
          {copy.loadingDescription}
        </VStateSurface>
      ) : error && sessions.length === 0 ? (
        <VStateSurface
          tone="error"
          fill
          role="alert"
          title={copy.errorTitle}
          actions={<VButton variant="secondary" onPress={onRetry}>{copy.retry}</VButton>}
          className={styles.state}
        >
          {error}
        </VStateSurface>
      ) : sessions.length === 0 ? (
        <VStateSurface
          tone="empty"
          fill
          icon={<MessageSquareText size={17} aria-hidden="true" />}
          title={copy.emptyTitle}
          actions={createButton}
          className={styles.state}
        >
          {copy.emptyDescription}
        </VStateSurface>
      ) : (
        <>
          {loading || receiptsLoading ? (
            <VStateSurface tone="loading" density="compact" title={copy.refreshing} className={styles.inlineState} />
          ) : null}
          {error ? (
            <VStateSurface
              tone="error"
              density="compact"
              title={copy.errorTitle}
              actions={<VButton variant="secondary" onPress={onRetry}>{copy.retry}</VButton>}
              className={styles.inlineState}
            >
              {error}
            </VStateSurface>
          ) : null}
          {!incomplete && (
            <div className={styles.resultCount} aria-live="polite">
              {copy.resultCount(filteredRows.length, sessions.length, hasQueryOrStatusFilter || collapsed)}
              {canOpenMatch && <span className={styles.enterHint}>{zh ? "回车打开" : "Enter to open"}</span>}
            </div>
          )}
          {filteredRows.length === 0 && incomplete ? null : filteredRows.length === 0 && collapsed ? (
            <VStateSurface tone="empty" fill title={lang === "zh" ? "暂时没有需要处理的任务" : "No tasks need your attention"}>
              {lang === "zh" ? "可以新建对话，或展开无摘要会话继续查看。" : "Start a conversation or show sessions without summaries."}
            </VStateSurface>
          ) : filteredRows.length === 0 ? (
            <VStateSurface
              tone="empty"
              fill
              icon={<SearchX size={17} aria-hidden="true" />}
              title={copy.noMatchesTitle}
              className={styles.state}
            >
              {copy.noMatchesDescription}
            </VStateSurface>
          ) : (
            <div className={styles.list}>
              {visibleGroups.map((group) => (
                <section
                  key={group.bucket}
                  className={styles.group}
                  aria-label={copy.groups[group.bucket]}
                  data-session-group={group.bucket}
                >
                  <h2 className={styles.groupTitle}>
                    <Clock3 size={13} aria-hidden="true" />
                    {copy.groups[group.bucket]}
                    <span>{group.sessions.length}</span>
                  </h2>
                  <div className={styles.groupRows}>
                    {group.visible.map((session) => {
                      const row = rowById.get(session.id);
                      if (!row) return null;
                      const active = session.id === activeSessionId;
                      const { task } = row;
                      const statusText = taskStatusLabel(task, lang);
                      const resultSummary = taskResultSummaryLabel(task, lang);
                      const nextStep = taskNextStepLabel(task, lang);
                      const evidence = taskEvidenceLabel(task, lang);
                      const avatar = renderAgentAvatar(
                        styles.avatar,
                        row.avatarUrl,
                        row.fallback,
                      );
                      const relativeTime = row.timestamp
                        ? formatRelativeTime(row.timestamp, nowMs, locale)
                        : lang === "zh" ? "时间未知" : "Unknown time";
                      return (
                        <VButton
                          key={session.id}
                          variant="ghost"
                          contentLayout="plain"
                          aria-current={active ? "page" : undefined}
                          data-session-browser-id={session.id}
                          data-task-state={task.state}
                          className={`${styles.row}${active ? ` ${styles.rowActive}` : ""}`}
                          onPress={() => onOpen(session.id)}
                        >
                          {avatar}
                          <span className={styles.rowCopy}>
                            <span className={styles.titleLine}>
                              <span className={styles.sessionTitle}>{task.title || session.title || session.id}</span>
                              {row.teamName ? (
                                <span className={styles.teamTag}>
                                  <UsersRound size={11} aria-hidden="true" />
                                  <span>{row.teamName}</span>
                                </span>
                              ) : null}
                            </span>
                            <span className={styles.agentLine}>
                              <span className={styles.agentName}>{row.display.name || copy.unknownAgent}</span>
                              <span aria-hidden="true">·</span>
                              <span>{row.display.modelLabel || copy.unknownModel}</span>
                            </span>
                            <span className={styles.detailLine}>
                              <span className={styles.detailLabel}>{copy.resultSummary}</span>
                              <span className={styles.detailText}>{resultSummary}</span>
                            </span>
                            <span className={styles.detailLine}>
                              <span className={styles.detailLabel}>{copy.nextStep}</span>
                              <span className={styles.detailText}>{nextStep}</span>
                            </span>
                            {evidence ? <span className={styles.evidence}>{evidence}</span> : null}
                            <span className={styles.rowFooter}>
                              <span className={`${styles.status} ${STATUS_CLASS[task.state]}`}>
                                <span className={styles.statusMark} aria-hidden="true" />
                                <span>{statusText}</span>
                              </span>
                              <span className={styles.footerMeta}>
                                <time className={styles.time} dateTime={row.timestamp || undefined}>{relativeTime}</time>
                                <span className={styles.openSession}>
                                  {copy.openSession}
                                  <ArrowUpRight size={12} aria-hidden="true" />
                                </span>
                              </span>
                            </span>
                          </span>
                        </VButton>
                      );
                    })}
                  </div>
                </section>
              ))}
              {hasMore && (
                <VButton variant="secondary" className={styles.filterAction} data-task-show-more="" onPress={showMore}>
                  {zh ? "显示更多任务" : "Show more tasks"} ({filteredRows.length - rowLimit})
                </VButton>
              )}
            </div>
          )}
        </>
      )}
      </>}
    </main>
  );
}
