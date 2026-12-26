import "../design/route-css/workbench-secondary.tailwind.css";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useVirtualizer } from "@tanstack/react-virtual";
import { ArrowUpRight, CheckCircle2, LibraryBig, LoaderCircle, Search, Square, SquareCheckBig, Trash2, TriangleAlert } from "lucide-react";
import { type KeyboardEvent, type ReactNode, useEffect, useMemo, useRef, useState } from "react";


import {
  bulkDeleteEvolutionChatReview,
  decideEvolutionChatReview,
  fetchEvolutionChatReviewCandidate,
  fetchEvolutionChatReviewQueue,
  fetchEvolutionWorkbench,
  fetchEvolutionWorkspaceSnapshot,
  postEvolutionWorktreeRunAction,
  EVOLUTION_WORKBENCH_POLL_INTERVAL_MS,
} from "../api/evolution";
import { queryKeys } from "../api/queryKeys";
import {
  EvolutionChatReviewBulkDeleteResponse,
  EvolutionChatReviewCandidate,
  EvolutionChatReviewDecisionResponse,
  EvolutionChatReviewQueue,
  EvolutionWorkspaceSnapshot,
  EvolutionWorkbench,
  SupervisedWorktreeRun,
} from "../api/types";
import { resolvePollingInterval, usePageVisibility } from "../app/pollingPolicy";
import {
  VButton,
  VConfirmDialog,
  VListDetailPage,
  VNativeInput,
  VNativeTextarea,
  VRouteLinkButton,
  VStatusChip,
  VStringSelect,
  VTabs,
  VTooltip,
  type VStatusTone,
} from "../components/vui";
import { useAppI18n } from "../i18n/useAppI18n";
import type { Language } from "../i18n/dictionaryTypes";
import { createEvolutionWorkspaceCache } from "./evolutionWorkspaceCache";
import { SupervisedWorkspaceControls } from "./SupervisedWorkspaceControls";
import { SupervisedWorktreeReviewPanel } from "./SupervisedWorktreeReviewPanel";
import { migrateLegacyNumericPane } from "../components/layout/paneLayoutPersistence";
import { WORKBENCH_LAYOUT_IDS } from "../components/layout/workbenchLayoutIds";
import styles from "./SupervisedReviewRoute.styles";
import { useSinglePane } from "./useSinglePane";

type ReviewDecision = "positive" | "negative" | "discard";
type ReviewFilter = "all" | "pending" | "positive" | "negative" | "discard";

const REVIEW_FILTERS: ReviewFilter[] = ["all", "pending", "positive", "negative", "discard"];
const EMPTY_REVIEW_ITEMS: EvolutionChatReviewCandidate[] = [];
const REVIEW_LAYOUT_ID = WORKBENCH_LAYOUT_IDS.supervisedReview;
const REVIEW_QUEUE_WIDTH_KEY = "vibelution.supervised-review.queue-width";
const REVIEW_QUEUE_SIDEBAR = {
  id: "queue",
  defaultWidth: 380,
  minWidth: 320,
  maxWidth: 560,
} as const;

type SupervisedReviewTranscriptProps = {
  lang: Language;
  candidate: Pick<EvolutionChatReviewCandidate, "candidateId" | "conversationTurns" | "sourceLogPath">;
  positiveDatasetPath?: string;
  negativeDatasetPath?: string;
};

type ReviewQueueVirtualListProps<T> = {
  items: T[];
  getItemKey: (item: T, index: number) => string;
  renderItem: (item: T, index: number) => ReactNode;
  ariaLabel: string;
};

/** Keeps long review queues responsive while retaining measured, variable-height rows. */
export function ReviewQueueVirtualList<T>({ items, getItemKey, renderItem, ariaLabel }: ReviewQueueVirtualListProps<T>) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const [pendingFocusIndex, setPendingFocusIndex] = useState<number | null>(null);
  const virtualizer = useVirtualizer({
    count: items.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 132,
    getItemKey: (index) => getItemKey(items[index], index),
    overscan: 8,
    gap: 6,
    initialRect: { width: 380, height: 540 },
    useAnimationFrameWithResizeObserver: true,
  });
  const virtualItems = virtualizer.getVirtualItems();

  useEffect(() => {
    if (pendingFocusIndex === null) return;
    const row = scrollRef.current?.querySelector<HTMLElement>(`[data-review-row-index="${pendingFocusIndex}"]`);
    const target = row?.querySelector<HTMLElement>("[role=button]");
    if (target) {
      target.focus();
      setPendingFocusIndex(null);
    }
  }, [pendingFocusIndex, virtualItems]);

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const target = event.target as HTMLElement;
    const row = target.closest<HTMLElement>("[data-review-row-index]");
    if (!row || row.querySelector("[role=button]") !== target) return;
    const currentIndex = Number(row.dataset.reviewRowIndex);
    if (!Number.isInteger(currentIndex)) return;

    const nextIndex = event.key === "ArrowDown"
      ? Math.min(items.length - 1, currentIndex + 1)
      : event.key === "ArrowUp"
        ? Math.max(0, currentIndex - 1)
        : event.key === "Home"
          ? 0
          : event.key === "End"
            ? items.length - 1
            : currentIndex;
    if (nextIndex === currentIndex) return;

    event.preventDefault();
    setPendingFocusIndex(nextIndex);
    virtualizer.scrollToIndex(nextIndex, { align: "auto" });
    const mountedTarget = scrollRef.current
      ?.querySelector<HTMLElement>(`[data-review-row-index="${nextIndex}"] [role=button]`);
    if (mountedTarget) {
      mountedTarget.focus();
      setPendingFocusIndex(null);
    }
  }

  return (
    <div ref={scrollRef} className={styles.queueList} onKeyDown={handleKeyDown} aria-label={ariaLabel}>
      <div className={styles.queueVirtualSpacer} style={{ height: virtualizer.getTotalSize() }}>
        {virtualItems.map((row) => (
          <div
            key={row.key}
            ref={virtualizer.measureElement}
            data-index={row.index}
            data-review-row-index={row.index}
            className={styles.queueVirtualRow}
            style={{ transform: `translateY(${row.start}px)` }}
          >
            {renderItem(items[row.index], row.index)}
          </div>
        ))}
      </div>
    </div>
  );
}

export function SupervisedReviewTranscript({
  lang,
  candidate,
  positiveDatasetPath,
  negativeDatasetPath,
}: SupervisedReviewTranscriptProps) {
  const [expanded, setExpanded] = useState(false);

  return (
    <details
      className={styles.transcriptSection}
      onToggle={(event) => setExpanded(event.currentTarget.open)}
    >
      <summary>{lang === "zh" ? "完整对话与来源" : "Full transcript and provenance"}</summary>
      {expanded ? (
        <>
          <div className={styles.transcriptMeta}>
            <article className={styles.metaRow}>
              <strong>{lang === "zh" ? "来源日志" : "Source log"}</strong>
              <span>{candidate.sourceLogPath || "--"}</span>
            </article>
            <article className={styles.metaRow}>
              <strong>{lang === "zh" ? "正例数据集" : "Positive dataset"}</strong>
              <span>{positiveDatasetPath || "--"}</span>
            </article>
            <article className={styles.metaRow}>
              <strong>{lang === "zh" ? "负例数据集" : "Negative dataset"}</strong>
              <span>{negativeDatasetPath || "--"}</span>
            </article>
          </div>
          <div className={styles.transcriptList}>
            {candidate.conversationTurns.map((turn) => (
              <article key={`${candidate.candidateId}-transcript-${turn.turnNumber}`} className={styles.transcriptCard}>
                <div className={styles.evidenceTop}>
                  <strong>{`Turn ${turn.turnNumber}`}</strong>
                  <span>{turn.toolCalls.join(", ") || "--"}</span>
                </div>
                <p>{lang === "zh" ? `用户：${turn.userMessage}` : `User: ${turn.userMessage}`}</p>
                <p>{lang === "zh" ? `助手：${turn.assistantMessage}` : `Assistant: ${turn.assistantMessage}`}</p>
              </article>
            ))}
          </div>
        </>
      ) : null}
    </details>
  );
}


export function SupervisedReviewRoute() {
  const { lang, t, statusLabel } = useAppI18n({ domains: ["evolution"] });
  const queryClient = useQueryClient();
  const evolutionWorkspaceCache = useMemo(() => createEvolutionWorkspaceCache(queryClient), [queryClient]);
  const [filter, setFilter] = useState<ReviewFilter>("pending");
  const [searchInput, setSearchInput] = useState("");
  const [selectedCandidateId, setSelectedCandidateId] = useState<string | null>(null);
  const [draftDecision, setDraftDecision] = useState<ReviewDecision>("positive");
  const [reviewerNote, setReviewerNote] = useState("");
  const [reasonCode, setReasonCode] = useState("");
  const [errorType, setErrorType] = useState("");
  const [correctPrinciple, setCorrectPrinciple] = useState("");
  const [idealBehavior, setIdealBehavior] = useState("");
  const [actionFeedback, setActionFeedback] = useState("");
  const [selectedCandidateIds, setSelectedCandidateIds] = useState<string[]>([]);
  const [bulkFeedback, setBulkFeedback] = useState("");
  // Destructive worktree actions confirm through the VConfirmDialog request state (no blocking browser dialog).
  const [worktreeActionConfirm, setWorktreeActionConfirm] = useState<{ run: SupervisedWorktreeRun; action: string } | null>(null);
  useEffect(() => {
    migrateLegacyNumericPane(REVIEW_LAYOUT_ID, "queue", REVIEW_QUEUE_WIDTH_KEY);
  }, []);
  const pageVisible = usePageVisibility();

  const reviewQuery = useQuery({
    queryKey: queryKeys.evolutionChatReview(),
    queryFn: () => fetchEvolutionChatReviewQueue<EvolutionChatReviewQueue>(),
    refetchInterval: resolvePollingInterval(pageVisible, 8_000),
    refetchIntervalInBackground: false,
  });
  const workbenchQuery = useQuery({
    queryKey: queryKeys.evolutionWorkbench(),
    queryFn: () => fetchEvolutionWorkbench<EvolutionWorkbench>(),
    // workbench 全量载荷（含 dataset catalog）低频刷新；高频运行态来自 workspace-snapshot。
    refetchInterval: resolvePollingInterval(pageVisible, EVOLUTION_WORKBENCH_POLL_INTERVAL_MS),
    refetchIntervalInBackground: false,
  });
  const workspaceSnapshotQuery = useQuery({
    queryKey: queryKeys.evolutionWorkspaceSnapshot(),
    queryFn: () => fetchEvolutionWorkspaceSnapshot<EvolutionWorkspaceSnapshot>(),
    refetchInterval: resolvePollingInterval(pageVisible, 8_000),
    refetchIntervalInBackground: false,
  });

  const decisionMutation = useMutation({
    mutationFn: () => {
      if (!selectedCandidate) {
        throw new Error(lang === "zh" ? "当前没有选中的样本。" : "There is no selected sample.");
      }
      return decideEvolutionChatReview<EvolutionChatReviewDecisionResponse>(
        selectedCandidate.candidateId,
        {
          decision: draftDecision,
          reviewerNote,
          reasonCode,
          errorType,
          correctPrinciple,
          idealBehavior,
        },
      );
    },
    onMutate: () => {
      setActionFeedback("");
    },
    onSuccess: async (payload) => {
      setActionFeedback(payload.summary);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: queryKeys.evolutionChatReview() }),
        queryClient.invalidateQueries({ queryKey: queryKeys.evolutionChatReviewCandidate(selectedCandidate?.candidateId ?? "") }),
        queryClient.invalidateQueries({ queryKey: queryKeys.evolutionWorkbench() }),
      ]);
    },
  });

  const bulkDeleteMutation = useMutation({
    mutationFn: () => {
      return bulkDeleteEvolutionChatReview<EvolutionChatReviewBulkDeleteResponse>({
        candidateIds: selectedCandidateIds,
        reviewerNote: "bulk discard from review workspace",
      });
    },
    onMutate: () => {
      setBulkFeedback("");
      setActionFeedback("");
    },
    onSuccess: async (payload) => {
      setBulkFeedback(payload.summary);
      setSelectedCandidateIds([]);
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: queryKeys.evolutionChatReview() }),
        queryClient.invalidateQueries({ queryKey: queryKeys.evolutionWorkbench() }),
      ]);
    },
  });
  const worktreeActionMutation = useMutation({
    mutationFn: (variables: { runId: string; action: string; reviewerNote?: string }) =>
      postEvolutionWorktreeRunAction<SupervisedWorktreeRun>(variables.runId, {
        action: variables.action,
        reviewerNote: variables.reviewerNote,
      }),
    onSuccess: async () => {
      await evolutionWorkspaceCache.afterWorktreeRunChanged();
    },
  });

  const reviewData = reviewQuery.data;
  const workspaceSnapshot = workspaceSnapshotQuery.data;
  const worktreeRuns = workspaceSnapshot?.worktreeRuns ?? [];
  const activeWorktreeRun = workspaceSnapshot?.worktreeActiveRun ?? null;
  const items = reviewData?.items ?? EMPTY_REVIEW_ITEMS;
  const positiveDatasetVisible = workbenchQuery.data?.datasets.some(
    (item) => item.name === reviewData?.positiveDatasetName && item.available,
  ) ?? false;
  const consoleTarget = reviewData?.positiveDatasetName
    ? `/supervised-evolution?dataset=${encodeURIComponent(reviewData.positiveDatasetName)}`
    : "/supervised-evolution";
  const normalizedSearch = searchInput.trim().toLowerCase();
  const visibleItems = useMemo(() => {
    return items.filter((item) => {
      if (filter !== "all" && item.status !== filter) {
        return false;
      }
      if (!normalizedSearch) {
        return true;
      }
      const haystack = [
        item.topicSummary,
        item.structuredSample.promptSeed,
        item.sessionId,
        item.sourceLogPath,
        item.reviewProfile.suggestedReason,
      ]
        .join(" ")
        .toLowerCase();
      return haystack.includes(normalizedSearch);
    });
  }, [filter, items, normalizedSearch]);
  const selectedCandidate =
    visibleItems.find((item) => item.candidateId === selectedCandidateId)
    ?? visibleItems[0]
    ?? null;
  const candidateDetailQuery = useQuery({
    queryKey: queryKeys.evolutionChatReviewCandidate(selectedCandidate?.candidateId ?? ""),
    queryFn: () => fetchEvolutionChatReviewCandidate<EvolutionChatReviewCandidate>(
      selectedCandidate?.candidateId ?? "",
    ),
    enabled: Boolean(selectedCandidate?.candidateId),
    refetchInterval: false,
    refetchIntervalInBackground: false,
  });
  const selectedCandidateDetail = candidateDetailQuery.data?.candidateId === selectedCandidate?.candidateId
    ? candidateDetailQuery.data
    : null;
  const detailCandidate = selectedCandidateDetail ?? selectedCandidate;
  const compact = useSinglePane();
  const [showLifecycle, setShowLifecycle] = useState(false);
  const [openCandidate, setOpenCandidate] = useState<string | null>(null);
  const showDetail = compact && Boolean(openCandidate && openCandidate === detailCandidate?.candidateId);
  function inspectCandidate(id: string) {
    setSelectedCandidateId(id);
    if (compact) setOpenCandidate(id);
  }
  const reviewTabSummaries = {
    approval: {
      status: lang === "zh"
        ? `${reviewData?.pendingCount ?? 0} 待审`
        : `${reviewData?.pendingCount ?? 0} pending`,
      detail: lang === "zh"
        ? `${reviewData?.positiveCount ?? 0} 正例 / ${reviewData?.negativeCount ?? 0} 负例`
        : `${reviewData?.positiveCount ?? 0} positive / ${reviewData?.negativeCount ?? 0} negative`,
      count: reviewData?.pendingCount ?? 0,
    },
  };
  const visiblePendingItems = useMemo(() => {
    return visibleItems.filter((item) => item.status === "pending");
  }, [visibleItems]);
  const visiblePendingIds = useMemo(() => {
    return visiblePendingItems.map((item) => item.candidateId);
  }, [visiblePendingItems]);
  const evidenceTurns = useMemo(() => {
    if (!detailCandidate) {
      return [];
    }
    const highlightSet = new Set(detailCandidate.reviewProfile.evidenceTurnNumbers);
    const matching = detailCandidate.conversationTurns.filter((turn) => highlightSet.has(turn.turnNumber));
    return matching.length > 0 ? matching : detailCandidate.conversationTurns.slice(0, 3);
  }, [detailCandidate]);

  useEffect(() => {
    if (!visibleItems.some((item) => item.candidateId === selectedCandidateId)) {
      setSelectedCandidateId(visibleItems[0]?.candidateId ?? null);
    }
  }, [selectedCandidateId, visibleItems]);

  useEffect(() => {
    const visiblePendingSet = new Set(visiblePendingIds);
    setSelectedCandidateIds((current) => current.filter((candidateId) => visiblePendingSet.has(candidateId)));
  }, [visiblePendingIds]);

  // 表单必须跟随服务端内容而不只是 id：filter=all 下对同一样本提交决定、
  // 或轮询期间该样本的建议/复审在服务端被更新时，id 不变但内容已变，
  // 只挂 id 会让用户基于过期值编辑并静默覆盖较新的判定。
  const detailReviewerNote = detailCandidate?.reviewerNote;
  const detailSuggestedDecision = detailCandidate?.reviewProfile?.suggestedDecision;
  const detailReviewDecision = detailCandidate?.reviewDecision;
  useEffect(() => {
    if (!detailCandidate) {
      setDraftDecision("positive");
      setReviewerNote("");
      setReasonCode("");
      setErrorType("");
      setCorrectPrinciple("");
      setIdealBehavior("");
      return;
    }
    setDraftDecision((detailCandidate.reviewProfile.suggestedDecision as ReviewDecision) || "positive");
    setReviewerNote(detailCandidate.reviewerNote || "");
    setReasonCode(detailCandidate.reviewDecision.reasonCode || "");
    setErrorType(detailCandidate.reviewDecision.errorType || "");
    setCorrectPrinciple(detailCandidate.reviewDecision.correctPrinciple || "");
    setIdealBehavior(detailCandidate.reviewDecision.idealBehavior || "");
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 字段级依赖：仅当服务端侧的判定输入变化时重置表单
  }, [detailCandidate?.candidateId, detailReviewerNote, detailSuggestedDecision, detailReviewDecision]);

  const decisionError = decisionMutation.error?.message ?? "";
  const bulkError = bulkDeleteMutation.error?.message ?? "";
  const pendingOnlyCount = reviewData?.pendingCount ?? 0;
  const selectedCount = selectedCandidateIds.length;
  const visiblePendingCount = visiblePendingItems.length;
  const lifecycle = reviewData?.lifecycle;

  function levelLabel(level: string) {
    if (level === "high") {
      return lang === "zh" ? "高" : "High";
    }
    if (level === "medium") {
      return lang === "zh" ? "中" : "Medium";
    }
    return lang === "zh" ? "低" : "Low";
  }

  function filterLabel(value: ReviewFilter) {
    if (value === "all") {
      return lang === "zh" ? "全部" : "All";
    }
    if (value === "pending") {
      return lang === "zh" ? "待审" : "Pending";
    }
    if (value === "positive") {
      return lang === "zh" ? "正例" : "Positive";
    }
    if (value === "negative") {
      return lang === "zh" ? "负例" : "Negative";
    }
    return lang === "zh" ? "丢弃" : "Discard";
  }

  function decisionLabel(value: ReviewDecision) {
    if (value === "positive") {
      return lang === "zh" ? "纳入正例" : "Positive example";
    }
    if (value === "negative") {
      return lang === "zh" ? "纳入负例" : "Negative example";
    }
    return lang === "zh" ? "丢弃" : "Discard";
  }

  function statusTone(status: string): VStatusTone {
    if (status === "positive") {
      return "success";
    }
    if (status === "negative") {
      return "danger";
    }
    if (status === "discard") {
      return "warning";
    }
    return "neutral";
  }

  function submitCurrentDecision() {
    if (!detailCandidate || detailCandidate.status !== "pending") {
      return;
    }
    decisionMutation.mutate();
  }

  function toggleCandidateSelection(candidateId: string) {
    setSelectedCandidateIds((current) => {
      if (current.includes(candidateId)) {
        return current.filter((item) => item !== candidateId);
      }
      return [...current, candidateId];
    });
  }

  function selectVisiblePendingItems() {
    setSelectedCandidateIds(visiblePendingIds);
  }

  function triggerWorktreeReviewApproval(run: SupervisedWorktreeRun) {
    if (!run.runId) {
      return;
    }
    worktreeActionMutation.mutate({
      runId: run.runId,
      action: "approve_review",
      reviewerNote: t("selfWorktreeReviewNote"),
    });
  }

  function triggerWorktreeAction(run: SupervisedWorktreeRun, action: string) {
    if (!run.runId) {
      return;
    }
    if (action === "discard" || action === "merge") {
      setWorktreeActionConfirm({ run, action });
      return;
    }
    worktreeActionMutation.mutate({
      runId: run.runId,
      action,
    });
  }

  function handleConfirmWorktreeAction() {
    const request = worktreeActionConfirm;
    setWorktreeActionConfirm(null);
    if (!request?.run.runId) {
      return;
    }
    worktreeActionMutation.mutate({
      runId: request.run.runId,
      action: request.action,
    });
  }

  function handleCancelWorktreeAction() {
    setWorktreeActionConfirm(null);
  }

  const reasonOptions = draftDecision === "positive"
    ? [
      { value: "grounded_workflow", label: lang === "zh" ? "过程扎实" : "Grounded workflow" },
      { value: "strong_closure", label: lang === "zh" ? "收束清楚" : "Strong closure" },
      { value: "reusable_pattern", label: lang === "zh" ? "可复用模式" : "Reusable pattern" },
    ]
    : draftDecision === "negative"
      ? [
        { value: "missing_evidence", label: lang === "zh" ? "缺少证据" : "Missing evidence" },
        { value: "weak_verification", label: lang === "zh" ? "验证不足" : "Weak verification" },
        { value: "repetitive_no_progress", label: lang === "zh" ? "重复但没推进" : "Repeated without progress" },
      ]
      : [
        { value: "thin_signal", label: lang === "zh" ? "信号太薄" : "Signal too thin" },
        { value: "duplicate_sample", label: lang === "zh" ? "样本重复" : "Duplicate sample" },
        { value: "too_noisy", label: lang === "zh" ? "噪声过多" : "Too noisy" },
      ];

  return (
    <>
      <VListDetailPage
      className={styles.page}
      headerClassName={styles.header}
      workspaceClassName={compact ? styles.singlePane : styles.workspace}
      columnsClassName=""
      layoutId={REVIEW_LAYOUT_ID}
      resize={{ sidebar: REVIEW_QUEUE_SIDEBAR, enabled: !compact }}
      data-vui-recipe="supervised-review-workbench"
      data-vui-domain-recipe="supervised-review-workbench"
      data-vui-layout-id={REVIEW_LAYOUT_ID}
      data-vui-region="supervised-review-workspace"
      ariaLabel={t("reviewWorkspace")}
      eyebrow={t("navSupervisedEvolution")}
      title={t("reviewWorkspace")}
      meta={t("reviewWorkspaceSubtitle")}
      actions={(
        <SupervisedWorkspaceControls activeView="review" activeWorkflowStepId="approval" tabSummaries={reviewTabSummaries} />
      )}
      toolbar={showDetail ? null : (
        <div className={styles.toolbarStack}>
          <section className={styles.summaryStrip}>
            <article className={styles.summaryCard}>
              <span>{lang === "zh" ? "待审样本" : "Pending cases"}</span>
              <strong>{reviewData?.pendingCount ?? 0}</strong>
            </article>
            <article className={styles.summaryCard}>
              <span>{lang === "zh" ? "正例" : "Positive"}</span>
              <strong>{reviewData?.positiveCount ?? 0}</strong>
            </article>
            <article className={styles.summaryCard}>
              <span>{lang === "zh" ? "负例" : "Negative"}</span>
              <strong>{reviewData?.negativeCount ?? 0}</strong>
            </article>
            <article className={styles.summaryCard}>
              <span>{lang === "zh" ? "已丢弃" : "Discarded"}</span>
              <strong>{reviewData?.discardCount ?? 0}</strong>
            </article>
            <article className={styles.summaryCard}>
              <span>{lang === "zh" ? "正例数据集" : "Positive dataset"}</span>
              <strong>{reviewData?.positiveDatasetName ?? "--"}</strong>
            </article>
          </section>

          {compact ? (
            <VButton variant="ghost" aria-expanded={showLifecycle} onPress={() => setShowLifecycle(open => !open)}>
              {showLifecycle
                ? (lang === "zh" ? "收起样本用途说明" : "Hide sample usage")
                : (lang === "zh" ? "查看样本用途说明" : "Show sample usage")}
            </VButton>
          ) : null}
          {!compact || showLifecycle ? (
            <section className={styles.lifecyclePanel}>
              <div>
                <p className={styles.eyebrow}>{lang === "zh" ? "生命周期边界" : "Lifecycle boundary"}</p>
                <h2 className={styles.sectionTitle}>
                  {lifecycle?.candidateStage || "pending_review"}{" -> "}{lifecycle?.reviewedCaseStage || "reviewed_chat_case"}
                </h2>
              </div>
              <div className={styles.lifecyclePills}>
                <span className={styles.secondaryPill}>
                  {lifecycle?.rawChatDirectTrainingAllowed
                    ? (lang === "zh" ? "raw chat 可直训" : "raw chat training allowed")
                    : (lang === "zh" ? "raw chat 不直训" : "no raw-chat training")}
                </span>
                <span className={styles.secondaryPill}>
                  {lang === "zh" ? "正例" : "positive"}: {lifecycle?.datasetTarget || reviewData?.positiveDatasetName || "--"}
                </span>
                <span className={styles.secondaryPill}>
                  {lang === "zh" ? "负例" : "negative"}: {lifecycle?.negativeTarget || reviewData?.negativeDatasetName || "--"}
                </span>
                {(lifecycle?.allowedDownstreamUses ?? []).map((use) => (
                  <span key={use} className={styles.signalPill}>{use}</span>
                ))}
              </div>
            </section>
          ) : null}

          <SupervisedWorktreeReviewPanel
            activeRun={activeWorktreeRun}
            runs={worktreeRuns}
            pending={worktreeActionMutation.isPending}
            feedback={worktreeActionMutation.data?.latestMessage || ""}
            error={worktreeActionMutation.error?.message ?? ""}
            onApproveReview={triggerWorktreeReviewApproval}
            onRunAction={triggerWorktreeAction}
          />
        </div>
      )}
      list={showDetail ? null : (
        <div className={styles.queuePanel} data-vui-region="supervised-review-queue">
          <div className={styles.panelHeader}>
            <div>
              <p className={styles.eyebrow}>{lang === "zh" ? "待审队列" : "Review queue"}</p>
              <h2 className={styles.sectionTitle}>{lang === "zh" ? "样本列表" : "Cases"}</h2>
            </div>
            <span className={styles.secondaryPill}>{visibleItems.length}</span>
          </div>

          <div className={styles.queueControls}>
            <VTabs
              density="compact"
              className={styles.filterTabs}
              listClassName={styles.filterTabsList}
              triggerClassName={styles.filterTabsTrigger}
              aria-label={lang === "zh" ? "样本筛选" : "Review filter"}
              value={filter}
              onValueChange={(value) => {
                if ((REVIEW_FILTERS as readonly string[]).includes(value)) {
                  setFilter(value as ReviewFilter);
                }
              }}
              items={REVIEW_FILTERS.map((value) => ({
                id: value,
                label: filterLabel(value),
                title: value === "pending"
                  ? (lang === "zh" ? "待审样本默认排在前面，便于连续裁决。" : "Pending items stay at the front for continuous review.")
                  : undefined,
              }))}
            />
            <label className={styles.searchField}>
              <Search size={14} />
              <VNativeInput
                type="text"
                value={searchInput}
                onChange={(event) => setSearchInput(event.target.value)}
                placeholder={lang === "zh" ? "搜索标题、提示种子或日志" : "Search title, prompt seed, or log"}
                aria-label={lang === "zh" ? "搜索标题、提示种子或日志" : "Search title, prompt seed, or log"}
              />
            </label>
          </div>

          <div className={styles.queueMeta}>
            <span>{lang === "zh" ? "待审" : "Pending"}</span>
            <strong>{pendingOnlyCount}</strong>
          </div>

          <div className={styles.queueBulkZone}>
            <div className={styles.bulkToolbar}>
              <div className={styles.bulkCounter}>
                <strong>{selectedCount}</strong>
                <span>{lang === "zh" ? `已选 / 当前待审 ${visiblePendingCount}` : `selected / ${visiblePendingCount} visible pending`}</span>
              </div>
              <div className={styles.bulkActions}>
                <VButton
                  type="button"
                  className={styles.compactAction}
                  isDisabled={visiblePendingCount === 0}
                  disabledReason={lang === "zh" ? "当前筛选结果里没有待审样本。" : "There are no pending items in the current result."}
                  onClick={selectVisiblePendingItems}

                    icon={<SquareCheckBig size={14}/>}
                  >
                    {lang === "zh" ? "选择当前待审" : "Select pending"}
                  </VButton>
                <VButton
                  type="button"
                  className={styles.compactAction}
                  isDisabled={selectedCount === 0}
                  disabledReason={lang === "zh" ? "当前没有已选样本。" : "No samples are selected."}
                  onClick={() => setSelectedCandidateIds([])}
                >
                  {lang === "zh" ? "清空" : "Clear"}
                </VButton>
                <VButton
                  type="button"
                  className={`${styles.compactAction} ${styles.dangerAction}`}
                  isDisabled={selectedCount === 0 || bulkDeleteMutation.isPending}
                  disabledReason={bulkDeleteMutation.isPending
                    ? (lang === "zh" ? "正在丢弃所选样本。" : "Discarding selected samples.")
                    : (lang === "zh" ? "请先选择待审样本。" : "Select pending samples first.")}
                  tooltip={lang === "zh" ? "将所选待审样本标记为丢弃。" : "Mark the selected pending samples as discarded."}
                  onClick={() => bulkDeleteMutation.mutate()}

                    icon={bulkDeleteMutation.isPending ? <LoaderCircle size={14} className={styles.spin} /> : <Trash2 size={14} />}
                  >
                    {lang === "zh" ? "丢弃所选" : "Discard selected"}
                  </VButton>
              </div>
            </div>

            {bulkFeedback ? <p className={styles.feedbackText}>{bulkFeedback}</p> : null}
            {bulkError ? <p className={styles.errorText}>{bulkError}</p> : null}
          </div>

          {visibleItems.length === 0 ? (
            <div className={styles.emptyState}>
              <h3>{lang === "zh" ? "当前没有匹配样本" : "No matching samples"}</h3>
              <p>{lang === "zh" ? "换个筛选条件，或者等新的多轮片段进入审核队列。" : "Try another filter or wait for new multi-turn excerpts to enter the queue."}</p>
            </div>
          ) : (
            <ReviewQueueVirtualList
              items={visibleItems}
              getItemKey={(item) => item.candidateId}
              ariaLabel={lang === "zh" ? "审核样本列表" : "Review samples"}
              renderItem={(item, index) => {
                const itemSelected = selectedCandidateIds.includes(item.candidateId);
                const selectable = item.status === "pending";
                return (
                <article
                  role="button"
                  tabIndex={0}
                  aria-setsize={visibleItems.length}
                  aria-posinset={index + 1}
                  className={
                    selectedCandidate?.candidateId === item.candidateId
                      ? `${styles.queueItem} ${styles.queueItemActive}`
                      : styles.queueItem
                  }
                  onClick={() => inspectCandidate(item.candidateId)}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" || event.key === " ") {
                      event.preventDefault();
                      inspectCandidate(item.candidateId);
                    }
                  }}
                >
                  <div className={styles.queueItemTop}>
                    <div className={styles.queueTitleRow}>
                      <VButton
                        type="button"
                        className={
                          itemSelected
                            ? `${styles.selectionButton} ${styles.selectionButtonActive}`
                            : styles.selectionButton
                        }
                        isDisabled={!selectable}
                        tooltip={selectable ? (lang === "zh" ? "加入批量丢弃" : "Select for bulk discard") : undefined}
                        disabledReason={!selectable ? (lang === "zh" ? "已处理样本不可批量丢弃" : "Reviewed samples cannot be bulk discarded") : undefined}
                        aria-label={selectable ? (lang === "zh" ? "选择样本" : "Select sample") : (lang === "zh" ? "样本已处理" : "Sample already reviewed")}
                        onClick={(event) => {
                          event.stopPropagation();
                          if (selectable) {
                            toggleCandidateSelection(item.candidateId);
                          }
                        }}
                        isIconOnly
                        icon={itemSelected ? <SquareCheckBig size={16} /> : <Square size={16} />} />
                      <strong>{item.topicSummary || item.candidateId}</strong>
                    </div>
                    <VStatusChip tone={statusTone(item.status)}>{statusLabel(item.status)}</VStatusChip>
                  </div>
                  <p className={styles.queueHeadline}>{item.structuredSample.promptSeed || "--"}</p>
                  <div className={styles.signalRow}>
                    {item.qualitySignals.slice(0, 3).map((signal) => (
                      <span key={`${item.candidateId}-${signal}`} className={styles.signalPill}>{signal}</span>
                    ))}
                  </div>
                  <div className={styles.queueFooter}>
                    <span>{`T${item.startTurn}-${item.endTurn}`}</span>
                    <span>{decisionLabel((item.reviewProfile.suggestedDecision as ReviewDecision) || "positive")}</span>
                  </div>
                </article>
                );
              }}
            />
          )}
        </div>
      )}
      detail={compact && !showDetail ? null : (
        <section className={styles.detailPanel} data-vui-region="supervised-review-detail">
          {showDetail ? <VButton variant="ghost" onPress={() => setOpenCandidate(null)}>
            {lang === "zh" ? "返回样本列表" : "Back to samples"}
          </VButton> : null}
          {detailCandidate ? (
            <>
              <div className={styles.detailHeader}>
                <div>
                  <p className={styles.eyebrow}>{lang === "zh" ? "当前裁决样本" : "Current review case"}</p>
                  <h2 className={styles.detailTitle}>{detailCandidate.topicSummary || detailCandidate.candidateId}</h2>
                  <p className={styles.detailLead}>{detailCandidate.reviewProfile.suggestedReason}</p>
                </div>
                <div className={styles.detailHeaderActions}>
                  <VStatusChip tone={statusTone(detailCandidate.status)}>{statusLabel(detailCandidate.status)}</VStatusChip>
                  <span className={styles.secondaryPill}>{decisionLabel((detailCandidate.reviewProfile.suggestedDecision as ReviewDecision) || "positive")}</span>
                </div>
              </div>

              <div className={styles.factGrid}>
                <article className={styles.factCard}>
                  <span>{lang === "zh" ? "学习重点" : "Learning focus"}</span>
                  <strong>{detailCandidate.reviewProfile.learningFocus}</strong>
                </article>
                <article className={styles.factCard}>
                  <span>{lang === "zh" ? "轮次范围" : "Turn range"}</span>
                  <strong>{`T${detailCandidate.startTurn}-${detailCandidate.endTurn}`}</strong>
                </article>
                <article className={styles.factCard}>
                  <span>{lang === "zh" ? "来源会话" : "Source session"}</span>
                  <strong>{detailCandidate.sessionId || "--"}</strong>
                </article>
                <article className={styles.factCard}>
                  <span>{lang === "zh" ? "训练层级" : "Training tier"}</span>
                  <strong>{detailCandidate.structuredSample.trainingTier || "--"}</strong>
                </article>
              </div>

              <div className={styles.metricGrid}>
                {[
                  { label: lang === "zh" ? "任务清晰度" : "Task clarity", item: detailCandidate.reviewProfile.taskClarity },
                  { label: lang === "zh" ? "目标稳定性" : "Goal stability", item: detailCandidate.reviewProfile.goalStability },
                  { label: lang === "zh" ? "输出可学性" : "Learning value", item: detailCandidate.reviewProfile.assistantLearningValue },
                  { label: lang === "zh" ? "反模式风险" : "Anti-pattern risk", item: detailCandidate.reviewProfile.antiPatternRisk },
                ].map((metric) => (
                  <article key={metric.label} className={styles.metricCard}>
                    <span>{metric.label}</span>
                    <strong>{levelLabel(metric.item.level)}</strong>
                    <p>{metric.item.note}</p>
                  </article>
                ))}
              </div>

              <div className={styles.signalColumns}>
                <section className={styles.signalSection}>
                  <h3>{lang === "zh" ? "正向信号" : "Positive signals"}</h3>
                  <ul>
                    {detailCandidate.reviewProfile.positiveSignals.map((signal) => (
                      <li key={signal}>{signal}</li>
                    ))}
                  </ul>
                </section>
                <section className={styles.signalSection}>
                  <h3>{lang === "zh" ? "反向信号" : "Negative signals"}</h3>
                  <ul>
                    {detailCandidate.reviewProfile.negativeSignals.map((signal) => (
                      <li key={signal}>{signal}</li>
                    ))}
                  </ul>
                </section>
              </div>

              <section className={styles.detailSection}>
                <div className={styles.sectionHeader}>
                  <div>
                    <p className={styles.eyebrow}>{lang === "zh" ? "关键证据" : "Key evidence"}</p>
                    <h3>{lang === "zh" ? "先判断，再读完整对话" : "Judge first, then inspect the full transcript"}</h3>
                  </div>
                  <span className={styles.secondaryPill}>{evidenceTurns.length}</span>
                </div>
                <div className={styles.evidenceList}>
                  {evidenceTurns.map((turn) => (
                    <article key={`${detailCandidate.candidateId}-${turn.turnNumber}`} className={styles.evidenceCard}>
                      <div className={styles.evidenceTop}>
                        <strong>{`Turn ${turn.turnNumber}`}</strong>
                        <span>{turn.toolCalls.join(", ") || "--"}</span>
                      </div>
                      <p>{lang === "zh" ? `用户：${turn.userMessage}` : `User: ${turn.userMessage}`}</p>
                      <p>{lang === "zh" ? `助手：${turn.assistantMessage}` : `Assistant: ${turn.assistantMessage}`}</p>
                    </article>
                  ))}
                </div>
              </section>

              <section className={styles.decisionSection}>
                <div className={styles.sectionHeader}>
                  <div>
                    <p className={styles.eyebrow}>{lang === "zh" ? "裁决" : "Decision"}</p>
                    <h3>{lang === "zh" ? "把样本归进正例、负例或丢弃" : "Send the sample to positive, negative, or discard"}</h3>
                  </div>
                  {detailCandidate.status !== "pending" ? (
                    <span className={styles.secondaryPill}>{lang === "zh" ? "已处理" : "Already reviewed"}</span>
                  ) : null}
                </div>

                <VTabs
                  density="compact"
                  className={styles.decisionTabs}
                  listClassName={styles.decisionTabsList}
                  triggerClassName={styles.decisionTabsTrigger}
                  aria-label={lang === "zh" ? "裁决" : "Decision"}
                  value={draftDecision}
                  onValueChange={(value) => {
                    if (detailCandidate.status !== "pending") {
                      return;
                    }
                    if (value === "positive" || value === "negative" || value === "discard") {
                      setDraftDecision(value);
                    }
                  }}
                  items={([
                    {
                      id: "positive" as const,
                      disabled: detailCandidate.status !== "pending",
                      title: lang === "zh" ? "收录为可复用的正向训练样本。" : "Keep as a reusable positive training sample.",
                      label: (
                        <span className={styles.decisionTabLabel}>
                          <CheckCircle2 size={15} aria-hidden="true" />
                          <span>{decisionLabel("positive")}</span>
                        </span>
                      ),
                    },
                    {
                      id: "negative" as const,
                      disabled: detailCandidate.status !== "pending",
                      title: lang === "zh" ? "收录为带错误归因的反向训练样本。" : "Keep as a negative sample with error attribution.",
                      label: (
                        <span className={styles.decisionTabLabel}>
                          <TriangleAlert size={15} aria-hidden="true" />
                          <span>{decisionLabel("negative")}</span>
                        </span>
                      ),
                    },
                    {
                      id: "discard" as const,
                      disabled: detailCandidate.status !== "pending",
                      title: lang === "zh" ? "不进入正例或负例数据集。" : "Exclude from positive and negative datasets.",
                      label: (
                        <span className={styles.decisionTabLabel}>
                          <Trash2 size={15} aria-hidden="true" />
                          <span>{decisionLabel("discard")}</span>
                        </span>
                      ),
                    },
                  ])}
                />

                <div className={styles.formGrid}>
                  <label className={styles.formField}>
                    <span>{lang === "zh" ? "原因分类" : "Reason code"}</span>
                    <VStringSelect
                      ariaLabel={lang === "zh" ? "原因码" : "Reason code"}
                      value={reasonCode}
                      isDisabled={detailCandidate.status !== "pending"}
                      onValueChange={setReasonCode}
                      options={[
                        { value: "", label: lang === "zh" ? "未填写" : "Not set" },
                        ...reasonOptions.map((option) => ({
                          value: option.value,
                          label: option.label,
                        })),
                      ]}
                    />
                  </label>

                  {draftDecision === "negative" ? (
                    <label className={styles.formField}>
                      <span>{lang === "zh" ? "错误类型" : "Error type"}</span>
                      <VNativeInput
                        type="text"
                        value={errorType}
                        disabled={detailCandidate.status !== "pending"}
                        onChange={(event) => setErrorType(event.target.value)}
                        placeholder={lang === "zh" ? "例如：ungrounded_inference" : "For example: ungrounded_inference"}
                      />
                    </label>
                  ) : null}

                  {draftDecision === "negative" ? (
                    <label className={styles.formField}>
                      <span>{lang === "zh" ? "正确原则" : "Correct principle"}</span>
                      <VNativeInput
                        type="text"
                        value={correctPrinciple}
                        disabled={detailCandidate.status !== "pending"}
                        onChange={(event) => setCorrectPrinciple(event.target.value)}
                        placeholder={lang === "zh" ? "例如：先查日志再下判断" : "For example: inspect logs before concluding"}
                      />
                    </label>
                  ) : null}

                  {draftDecision === "negative" ? (
                    <label className={styles.formField}>
                      <span>{lang === "zh" ? "理想做法" : "Ideal behavior"}</span>
                      <VNativeInput
                        type="text"
                        value={idealBehavior}
                        disabled={detailCandidate.status !== "pending"}
                        onChange={(event) => setIdealBehavior(event.target.value)}
                        placeholder={lang === "zh" ? "补一句理想的处理方式" : "Describe the better behavior"}
                      />
                    </label>
                  ) : null}
                </div>

                <label className={styles.textAreaField}>
                  <span>{lang === "zh" ? "评审备注" : "Reviewer note"}</span>
                  <VNativeTextarea
                    value={reviewerNote}
                    disabled={detailCandidate.status !== "pending"}
                    onChange={(event) => setReviewerNote(event.target.value)}
                    placeholder={lang === "zh" ? "给未来的 agent 留一句人话提醒" : "Leave one human-readable reminder for the future agent"}
                  />
                </label>

                <div className={styles.actionRow}>
                  <VButton
                    type="button"
                    className={styles.primaryAction}
                    isDisabled={detailCandidate.status !== "pending" || decisionMutation.isPending}
                    disabledReason={decisionMutation.isPending
                      ? (lang === "zh" ? "正在保存当前裁决。" : "Saving the current decision.")
                      : (lang === "zh" ? "该样本已经完成裁决。" : "This sample has already been reviewed.")}
                    onClick={submitCurrentDecision}

                      icon={decisionMutation.isPending ? <LoaderCircle size={15} className={styles.spin} /> : <LibraryBig size={15} />}
                    >
                      {lang === "zh" ? "保存裁决" : "Save decision"}
                    </VButton>
                  <VTooltip
                    content={positiveDatasetVisible
                      ? (lang === "zh" ? "正例数据集已可用；返回后可直接基于它发起下一轮监督运行。" : "The positive dataset is ready and can be used for the next supervised run.")
                      : (lang === "zh" ? "返回监督运行与数据集控制台。" : "Return to the supervised run and dataset console.")}
                  >
                    <VRouteLinkButton
                      to={consoleTarget}
                      className={styles.secondaryAction}
                      icon={<ArrowUpRight size={15} aria-hidden="true" />}
                    >
                      {positiveDatasetVisible
                        ? (lang === "zh" ? "回控制台并预选正例集" : "Return with positive dataset")
                        : (lang === "zh" ? "回到监督控制台" : "Back to supervised console")}
                    </VRouteLinkButton>
                  </VTooltip>
                </div>

                {actionFeedback ? <p className={styles.feedbackText}>{actionFeedback}</p> : null}
                {decisionError ? <p className={styles.errorText}>{decisionError}</p> : null}
              </section>

              <SupervisedReviewTranscript
                key={detailCandidate.candidateId}
                lang={lang}
                candidate={detailCandidate}
                positiveDatasetPath={reviewData?.positiveDatasetPath}
                negativeDatasetPath={reviewData?.negativeDatasetPath}
              />
            </>
          ) : (
            <div className={styles.emptyState}>
              <h3>{lang === "zh" ? "还没有可审的样本" : "No reviewable samples yet"}</h3>
              <p>{lang === "zh" ? "先在对话 / 编码里积累几轮真实任务，多轮样本会自动进入这里。" : "Accumulate a few real turns in Chat / Coding and reusable multi-turn samples will appear here."}</p>
            </div>
          )}
        </section>
      )}
      />
      <VConfirmDialog
        open={Boolean(worktreeActionConfirm)}
        onOpenChange={(nextOpen) => {
          if (!nextOpen) handleCancelWorktreeAction();
        }}
        tone="danger"
        title={lang === "zh" ? "危险操作确认" : "Confirm destructive action"}
        description={worktreeActionConfirm
          ? t(worktreeActionConfirm.action === "discard" ? "discardWorktreeConfirm" : "mergeWorktreeConfirm")
            .replace("{runId}", worktreeActionConfirm.run.runId)
          : ""}
        confirmLabel={worktreeActionConfirm
          ? t(worktreeActionConfirm.action === "discard" ? "discardWorktree" : "mergeWorktree")
          : ""}
        cancelLabel={lang === "zh" ? "取消" : "Cancel"}
        confirmPending={worktreeActionMutation.isPending}
        onConfirm={handleConfirmWorktreeAction}
        onCancel={handleCancelWorktreeAction}
      />
    </>
  );
}
