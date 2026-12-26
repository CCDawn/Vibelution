import type { PersonalAssistantOverview } from "../../api/types/personalAssistant";
import { classifyTaskSession, needsTaskAction } from "./chatSessionTaskCenterModel";
import { humanAttentionTargetFor } from "../personalAssistant/humanAttentionNotifications";

type Pending = { key: string; title: string; reason: string; priority: number; session?: string; target?: string };

export function pendingWork(overview: PersonalAssistantOverview, lang: "zh" | "en"): Pending[] {
  const zh = lang === "zh";
  const rows = new Map<string, Pending>();
  function offer(row: Pending) {
    if ((rows.get(row.key)?.priority ?? Infinity) > row.priority) rows.set(row.key, row);
  }
  const sessions = new Set(overview.sessions.map(row => row.id));
  for (const item of overview.attention) {
    if (!item.sessionId || !["approval", "error"].includes(item.kind)) continue;
    const approval = item.kind === "approval";
    // The session has the current turn. Keep orphan errors from paged overviews.
    if (!approval && sessions.has(item.sessionId)) continue;
    offer({ key: "session:" + item.sessionId, title: item.title, session: item.sessionId,
      priority: approval ? 0 : 2, reason: approval ? (zh ? "等待授权" : "Approval needed") : (zh ? "执行失败" : "Failed") });
  }
  for (const row of overview.sessions) {
    const task = classifyTaskSession(row);
    if (!needsTaskAction(task)) continue;
    const entry = { key: "session:" + row.id, title: row.title, session: row.id };
    const issues = task.receipt.failed + task.receipt.degraded;
    if (task.state === "approval") {
      offer({ ...entry, priority: 0, reason: zh ? "等待授权" : "Approval needed" });
    } else if (task.detail === "waiting_input") {
      offer({ ...entry, priority: 1, reason: zh ? "等待回复" : "Reply needed" });
    } else if (task.detail === "execution_failed") {
      offer({ ...entry, priority: 2, reason: zh ? "执行失败" : "Failed" });
    } else if (issues) {
      offer({ ...entry, priority: 4, reason: zh ? `${issues} 项工具结果待核对` : `Review ${issues} tool results` });
    } else if (task.remaining || !["stopped", "cancelled"].includes(task.detail) || task.reason === "interrupted") {
      offer({ ...entry, priority: 3, reason: zh ? "待继续" : "Resume" });
    }
  }
  for (const item of overview.humanAttention ?? []) {
    if (["session_completed", "run_completed", "dispatch_receipt", "assistant_digest"].includes(item.kind)) continue;
    const target = humanAttentionTargetFor(item);
    if (!target && !item.sessionId) continue;
    const reason = item.kind === "human_gate" ? (zh ? "科研决策" : "Decision")
      : item.kind === "knowledge_review" ? (zh ? "知识复核" : "Review")
      : item.kind === "anomaly" ? (zh ? "异常" : "Anomaly") : (zh ? "提醒" : "Reminder");
    offer({ key: item.kind + ":" + item.id, title: item.title, reason, target, session: item.sessionId,
      priority: item.severity === "critical" ? 0 : 1 });
  }
  return [...rows.values()].sort((a, b) => a.priority - b.priority);
}
