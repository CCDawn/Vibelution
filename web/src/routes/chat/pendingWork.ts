import type { PersonalAssistantOverview } from "../../api/types/personalAssistant";
import { humanAttentionTargetFor } from "../personalAssistant/humanAttentionNotifications";

type Pending = { key: string; title: string; reason: string; priority: number; session?: string; target?: string };

export function pendingWork(overview: PersonalAssistantOverview, lang: "zh" | "en"): Pending[] {
  const zh = lang === "zh";
  const rows = new Map<string, Pending>();
  function offer(row: Pending) {
    if ((rows.get(row.key)?.priority ?? Infinity) > row.priority) rows.set(row.key, row);
  }
  for (const item of overview.attention) {
    if (!item.sessionId || !["approval", "error"].includes(item.kind)) continue;
    const approval = item.kind === "approval";
    offer({ key: "session:" + item.sessionId, title: item.title, session: item.sessionId,
      priority: approval ? 0 : 2, reason: approval ? (zh ? "等待授权" : "Approval needed") : (zh ? "执行失败" : "Failed") });
  }
  for (const row of overview.sessions) {
    const state = [row.status, row.lastTurnStatus, row.terminalReason];
    const key = "session:" + row.id;
    if (["waiting_user", "waiting_input", "awaiting_user"].includes(row.status)) {
      offer({ key, title: row.title, session: row.id, priority: 1, reason: zh ? "等待回复" : "Reply needed" });
      continue;
    }
    if (row.activeTurnId || ["running", "stopping", "queued"].includes(row.status)) continue;
    const issueCount = (row.toolReceipt?.failed ?? 0) + (row.toolReceipt?.degraded ?? 0);
    const unfinished = (row.toolReceipt?.unfinished ?? 0) > 0;
    const paused = (unfinished && !issueCount) || state.some(value => value && ["needs_continue", "paused", "paused_limit", "interrupted"].includes(value));
    const failed = state.some(value => value && ["failed", "failed_provider", "failed_runtime"].includes(value));
    if (!(paused || failed || issueCount)) continue;
    const reason = failed ? (zh ? "执行失败" : "Failed") : paused ? (zh ? "待继续" : "Resume")
      : (zh ? `${issueCount} 项工具结果待核对` : `Review ${issueCount} tool results`);
    offer({ key, title: row.title, session: row.id, priority: failed ? 2 : paused ? 3 : 4, reason });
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
