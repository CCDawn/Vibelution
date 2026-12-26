import type { PersonalAssistantOverview } from "../../api/types/personalAssistant";
import type { SessionSummary } from "../../api/types";
import { activityOutcome, resolveSessionActivity, type SessionActivitySource } from "../sessionActivityState";

export type TaskCenterFilter =
  | "all"
  | "approval"
  | "needs_continue"
  | "tool_issue"
  | "running"
  | "ended"
  | "ready";

export type TaskCenterState = Exclude<TaskCenterFilter, "all">;

export type TaskCenterDetail =
  | "approval"
  | "queued"
  | "running"
  | "stopping"
  | "paused"
  | "paused_limit"
  | "needs_continue"
  | "waiting_input"
  | "stopped"
  | "cancelled"
  | "tool_failed"
  | "tool_degraded"
  | "execution_failed"
  | "ended"
  | "superseded"
  | "ready"
  | "unknown";

export type TaskReceiptCounts = {
  passed: number;
  failed: number;
  degraded: number;
  total: number;
};

export type TaskSessionOptions = {
  needsApproval?: boolean;
  optimisticRunning?: boolean;
  runtimeRunning?: boolean;
};

export type TaskSessionView = {
  state: TaskCenterState;
  detail: TaskCenterDetail;
  title: string;
  resultSummary: string;
  nextStep: string;
  changedFiles: string[];
  validations: string[];
  receipt: TaskReceiptCounts;
  remaining: number;
  checklistTotal: number;
  cardStatus: string;
  reason: string;
};

export function needsTaskAction(task: Pick<TaskSessionView, "state">) {
  return task.state === "approval" || task.state === "needs_continue" || task.state === "tool_issue";
}

type TaskSource = Pick<SessionSummary, "id" | "title" | "status" | "currentPhase">
  & Partial<Pick<SessionSummary, "resultCard" | "taskTitle" | "taskSummary">>
  & SessionActivitySource & {
  toolReceipt?: {
    unfinished?: number;
    checklistTotal?: number;
    passed?: unknown;
    failed?: unknown;
    degraded?: unknown;
  } | null;
};

export const TASK_CENTER_FILTER_ORDER: readonly TaskCenterFilter[] = [
  "all",
  "approval",
  "needs_continue",
  "tool_issue",
  "running",
  "ended",
  "ready",
];

const APPROVAL_STATUSES = new Set([
  "awaiting_approval",
  "awaiting_user_approval",
  "needs_approval",
  "pending_approval",
  "waiting_approval",
  "approval_required",
]);

const WAITING_INPUT_STATUSES = new Set([
  "awaiting_input",
  "awaiting_user",
  "needs_input",
  "waiting_input",
  "waiting_user",
  "input_required",
]);

const CONTINUABLE_OUTCOMES = new Set([
  "cancelled",
  "needs_continue",
  "paused_limit",
  "stopped",
]);

function cleanText(value: unknown) {
  return typeof value === "string" || typeof value === "number"
    ? String(value).replace(/\s+/g, " ").trim()
    : "";
}

function normalized(value: unknown) {
  return cleanText(value).toLowerCase();
}

function cleanList(value: unknown) {
  if (!Array.isArray(value)) return [];
  return value.map((item) => cleanText(item)).filter(Boolean);
}

function receiptCount(value: unknown) {
  const parsed = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(parsed) || parsed < 0) return 0;
  return Math.min(100000, Math.floor(parsed));
}

function readReceipt(session: TaskSource): TaskReceiptCounts {
  const raw = session.toolReceipt;
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return { passed: 0, failed: 0, degraded: 0, total: 0 };
  }
  const passed = receiptCount(raw.passed);
  const failed = receiptCount(raw.failed);
  const degraded = receiptCount(raw.degraded);
  return { passed, failed, degraded, total: passed + failed + degraded };
}

function issueDetail(receipt: TaskReceiptCounts): TaskCenterDetail {
  if (receipt.failed > 0) return "tool_failed";
  if (receipt.degraded > 0) return "tool_degraded";
  return "execution_failed";
}

function continuationDetail(value: unknown): TaskCenterDetail {
  const current = normalized(value);
  if (current === "paused") return "paused";
  if (current === "paused_limit") return "paused_limit";
  if (
    current === "stopped"
    || current === "stopped_by_user"
    || current === "force_stopped"
    || current === "aborted"
    || current === "interrupted"
    || current === "stale_work_run_worker_gone"
  ) {
    return "stopped";
  }
  if (current === "cancelled" || current === "canceled") return "cancelled";
  if (WAITING_INPUT_STATUSES.has(current)) return "waiting_input";
  return "needs_continue";
}

function isContinuationSignal(value: unknown) {
  const current = normalized(value);
  return current === "paused"
    || WAITING_INPUT_STATUSES.has(current)
    || CONTINUABLE_OUTCOMES.has(activityOutcome(current));
}

function isFailureSignal(value: unknown) {
  return activityOutcome(value) === "failed";
}

export function withTaskReceipts(sessions: SessionSummary[], overview?: PersonalAssistantOverview) {
  if (!overview) return sessions;
  const receipts = new Map(overview.sessions.map(row => [row.id, row]));
  return sessions.map(session => {
    const row = receipts.get(session.id);
    if (!row?.toolReceipt || !row.lastTurnTerminalTurnId || row.activeTurnId ||
      row.lastTurnTerminalTurnId !== session.lastTurnTerminalTurnId || row.agentId !== session.agentId) return session;
    return { ...session, toolReceipt: row.toolReceipt };
  });
}

export function classifyTaskSession(
  session: TaskSource,
  options: TaskSessionOptions = {},
): TaskSessionView {
  const card = session.resultCard && typeof session.resultCard === "object"
    ? session.resultCard as Record<string, unknown>
    : undefined;
  const cardStatus = normalized(card?.status);
  const liveStatuses = [
    normalized(session.status),
    normalized(session.currentPhase),
  ];
  const receipt = readReceipt(session);
  const hasReceiptIssue = receipt.failed > 0 || receipt.degraded > 0;
  const activity = resolveSessionActivity(session, {
    runtimeRunning: options.runtimeRunning,
  });

  let state: TaskCenterState = "ready";
  let detail: TaskCenterDetail = activity.execution === "unknown" ? "unknown" : "ready";

  if (options.needsApproval || liveStatuses.some((value) => APPROVAL_STATUSES.has(value))) {
    state = "approval";
    detail = "approval";
  } else if (!options.optimisticRunning && liveStatuses.some(value => WAITING_INPUT_STATUSES.has(value))) {
    // A turn can still own execution while waiting for a human reply.
    state = "needs_continue";
    detail = "waiting_input";
  } else if (options.optimisticRunning) {
    state = "running";
    detail = activity.execution === "queued"
      ? "queued"
      : activity.execution === "stopping"
        ? "stopping"
        : "running";
  } else if (
    activity.execution === "queued"
    || activity.execution === "running"
    || activity.execution === "stopping"
  ) {
    state = "running";
    detail = activity.execution;
  } else if (activity.execution === "paused") {
    state = "needs_continue";
    detail = "paused";
  } else if (activity.execution === "settled") {
    const outcome = activity.outcome || activityOutcome(activity.reason);
    if (outcome === "failed") {
      state = "tool_issue";
      detail = issueDetail(receipt);
    } else if (outcome === "completed") {
      if (hasReceiptIssue) {
        state = "tool_issue";
        detail = issueDetail(receipt);
      } else if (isFailureSignal(cardStatus)) {
        state = "tool_issue";
        detail = "execution_failed";
      } else if (isContinuationSignal(cardStatus)) {
        state = "needs_continue";
        detail = continuationDetail(cardStatus);
      } else {
        state = "ended";
        detail = "ended";
      }
    } else if (CONTINUABLE_OUTCOMES.has(outcome)) {
      state = "needs_continue";
      detail = continuationDetail(activity.reason || outcome);
    } else if (outcome === "superseded") {
      state = "ended";
      detail = "superseded";
    } else if (hasReceiptIssue) {
      state = "tool_issue";
      detail = issueDetail(receipt);
    } else {
      state = "ended";
      detail = "ended";
    }
  } else if (hasReceiptIssue) {
    state = "tool_issue";
    detail = issueDetail(receipt);
  } else if (isFailureSignal(cardStatus)) {
    state = "tool_issue";
    detail = "execution_failed";
  } else if (WAITING_INPUT_STATUSES.has(cardStatus)) {
    state = "needs_continue";
    detail = "waiting_input";
  } else if (isContinuationSignal(cardStatus)) {
    state = "needs_continue";
    detail = continuationDetail(cardStatus);
  } else if (activity.execution === "idle") {
    state = "ready";
    detail = "ready";
  } else {
    state = "ready";
    detail = "unknown";
  }

  const remaining = receiptCount(session.toolReceipt?.unfinished);
  if (remaining && (state === "ended" || state === "ready") && detail !== "superseded") {
    state = "needs_continue";
    detail = "needs_continue";
  }
  return {
    state,
    detail,
    remaining,
    checklistTotal: receiptCount(session.toolReceipt?.checklistTotal),
    title: cleanText(session.taskTitle)
      || cleanText(session.title)
      || cleanText(card?.title)
      || cleanText(session.id),
    resultSummary: cleanText(card?.summary) || cleanText(session.taskSummary),
    nextStep: cleanText(card?.nextStep),
    changedFiles: cleanList(card?.changedFiles),
    validations: cleanList(card?.validations),
    receipt,
    cardStatus,
    reason: normalized(activity.reason),
  };
}

export function countTaskCenterStates(
  rows: readonly Pick<TaskSessionView, "state">[],
): Record<TaskCenterFilter, number> {
  const counts: Record<TaskCenterFilter, number> = {
    all: rows.length,
    approval: 0,
    needs_continue: 0,
    tool_issue: 0,
    running: 0,
    ended: 0,
    ready: 0,
  };
  for (const row of rows) {
    counts[row.state] += 1;
  }
  return counts;
}

export function taskStatusLabel(task: TaskSessionView, lang: "zh" | "en") {
  const zh = lang === "zh";
  switch (task.state) {
    case "approval":
      return zh ? "待审批" : "Approval needed";
    case "running":
      if (task.detail === "queued") return zh ? "排队中" : "Queued";
      if (task.detail === "stopping") return zh ? "停止中" : "Stopping";
      return zh ? "运行中" : "Running";
    case "needs_continue":
      if (task.detail === "paused") return zh ? "已暂停，待继续" : "Paused, needs continuation";
      if (task.detail === "paused_limit") return zh ? "达到限制，待继续" : "Limit reached, needs continuation";
      if (task.detail === "waiting_input") return zh ? "等待补充信息" : "Waiting for input";
      if (task.detail === "stopped") return zh ? "已停止，可继续" : "Stopped, can continue";
      if (task.detail === "cancelled") return zh ? "已取消，可继续" : "Cancelled, can continue";
      return zh ? "待继续" : "Needs continuation";
    case "tool_issue":
      if (task.detail === "tool_failed") return zh ? "工具调用失败" : "Tool calls failed";
      if (task.detail === "tool_degraded") return zh ? "工具结果降级" : "Tool results degraded";
      return zh ? "执行异常" : "Run failed";
    case "ended":
      return task.detail === "superseded"
        ? (zh ? "已替代结束" : "Superseded")
        : (zh ? "回合已结束" : "Turn ended");
    case "ready":
      return task.detail === "unknown"
        ? (zh ? "状态待确认" : "State needs review")
        : (zh ? "可继续" : "Ready to continue");
  }
}

function toolIssueNextStep(task: TaskSessionView, zh: boolean) {
  const parts: string[] = [];
  if (task.receipt.failed > 0) {
    parts.push(zh ? `${task.receipt.failed} 项失败` : `${task.receipt.failed} failed`);
  }
  if (task.receipt.degraded > 0) {
    parts.push(zh ? `${task.receipt.degraded} 项降级` : `${task.receipt.degraded} degraded`);
  }
  if (!parts.length) {
    return zh
      ? "打开原会话查看失败原因，修复后重试。"
      : "Open the original session to review the failure and retry after fixing it.";
  }
  return zh
    ? `打开原会话核对工具结果（${parts.join("、")}），修复后重试。`
    : `Open the original session to review tool results (${parts.join(", ")}) and retry after fixing them.`;
}

export function taskNextStepLabel(task: TaskSessionView, lang: "zh" | "en") {
  if (task.nextStep) return task.nextStep;
  const zh = lang === "zh";
  switch (task.state) {
    case "approval":
      return zh
        ? "打开原会话，处理待审批操作。"
        : "Open the original session to approve or reject the pending action.";
    case "running":
      if (task.detail === "queued") {
        return zh ? "打开原会话查看排队进度。" : "Open the original session to check queue progress.";
      }
      if (task.detail === "stopping") {
        return zh ? "打开原会话确认停止是否完成。" : "Open the original session to confirm the stop completed.";
      }
      return zh ? "打开原会话查看实时进度。" : "Open the original session to follow live progress.";
    case "needs_continue":
      if (task.detail === "paused") {
        return zh ? "打开原会话并恢复执行。" : "Open the original session and resume execution.";
      }
      if (task.detail === "paused_limit") {
        return zh
          ? "打开原会话，补充预算或拆分目标后继续。"
          : "Open the original session to adjust the budget or split the goal, then continue.";
      }
      if (task.detail === "waiting_input") {
        return zh ? "打开原会话并补充所需信息。" : "Open the original session and provide the requested input.";
      }
      if (task.detail === "stopped" || task.detail === "cancelled") {
        return zh
          ? "打开原会话，核对已保留的结果后继续任务。"
          : "Open the original session to review what was kept and continue the task.";
      }
      return zh ? "打开原会话并继续推进任务。" : "Open the original session and continue the task.";
    case "tool_issue":
      return toolIssueNextStep(task, zh);
    case "ended":
      if (task.detail === "superseded") {
        return zh
          ? "打开原会话核对保留内容与后续入口。"
          : "Open the original session to review retained work and follow-up links.";
      }
      return zh
        ? "回合已结束。请核对结果摘要与交付物，再确认目标是否通过验收。"
        : "The turn has ended. Review the result summary and deliverables, then confirm whether the goal is accepted.";
    case "ready":
      if (task.detail === "unknown") {
        return zh ? "打开原会话核对当前状态。" : "Open the original session to verify its current state.";
      }
      return zh
        ? "打开原会话，补充目标或开始下一回合。"
        : "Open the original session to add context or start the next turn.";
  }
}

export function taskResultSummaryLabel(task: TaskSessionView, lang: "zh" | "en") {
  if (task.resultSummary) return task.resultSummary;
  return lang === "zh"
    ? "暂无结果摘要，打开原会话查看详情。"
    : "No result summary yet. Open the original session for details.";
}

function plural(count: number, singular: string, pluralLabel: string) {
  return `${count} ${count === 1 ? singular : pluralLabel}`;
}

export function taskEvidenceLabel(task: TaskSessionView, lang: "zh" | "en") {
  const zh = lang === "zh";
  const parts: string[] = [];
  if (task.checklistTotal > 0 && task.checklistTotal >= task.remaining) {
    const completed = task.checklistTotal - task.remaining;
    parts.push(zh ? `清单完成 ${completed}/${task.checklistTotal}` : `Checklist ${completed}/${task.checklistTotal} complete`);
  }
  if (task.remaining > 0) {
    parts.push(zh ? task.remaining + " 项待办未完成" : task.remaining + " open checklist items");
  }
  if (task.changedFiles.length > 0) {
    parts.push(zh
      ? `${task.changedFiles.length} 个变更文件`
      : plural(task.changedFiles.length, "changed file", "changed files"));
  }
  if (task.validations.length > 0) {
    parts.push(zh
      ? `${task.validations.length} 项验证`
      : plural(task.validations.length, "validation", "validations"));
  }
  if (task.receipt.total > 0) {
    const receiptParts: string[] = [];
    if (task.receipt.passed > 0) {
      receiptParts.push(zh ? `${task.receipt.passed} 通过` : `${task.receipt.passed} passed`);
    }
    if (task.receipt.failed > 0) {
      receiptParts.push(zh ? `${task.receipt.failed} 失败` : `${task.receipt.failed} failed`);
    }
    if (task.receipt.degraded > 0) {
      receiptParts.push(zh ? `${task.receipt.degraded} 降级` : `${task.receipt.degraded} degraded`);
    }
    parts.push(zh
      ? `工具结果：${receiptParts.join(" / ")}`
      : `Tools: ${receiptParts.join(" / ")}`);
  }
  return parts.join(" · ");
}
