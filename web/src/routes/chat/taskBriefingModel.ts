import { taskEvidenceLabel, taskNextStepLabel, taskStatusLabel, type TaskSessionView } from "./chatSessionTaskCenterModel";
import { selectBriefingRows } from "./taskBriefingWindow";

export type BriefingRow = {
  session: { id: string; lastTurnTerminalTurnId?: string };
  display: { name: string };
  teamName: string;
  timestamp: string;
  task: TaskSessionView;
};

type Language = "zh" | "en";
export const BRIEFING_PERIODS = [12, 24, 168] as const;

const sections = {
  zh: { decision: "需要我决定", issue: "执行异常", resume: "待接续", active: "正在进行", ended: "已结束的回合", other: "其他更新", carried: "范围外仍需跟进" },
  en: { decision: "Needs a decision", issue: "Issues", resume: "Needs continuation", active: "In progress", ended: "Ended turns", other: "Other updates", carried: "Still open outside this period" },
};

function sectionFor(task: TaskSessionView) {
  if (task.state === "approval" || task.detail === "waiting_input") return "decision";
  if (task.state === "tool_issue") return "issue";
  if (task.state === "needs_continue") return "resume";
  if (task.state === "running") return "active";
  if (task.state === "ended") return "ended";
  return "other";
}

function needsAction(task: TaskSessionView) {
  return task.state === "approval" || task.state === "needs_continue" || task.state === "tool_issue";
}

export function buildBriefing(rows: readonly BriefingRow[], hours: number, now: number, lang: Language, actionOnly: boolean) {
  const start = now - hours * 3_600_000;
  // Agent provisioning creates empty direct sessions. They have a fresh
  // timestamp but no work to report. Never suppress an actionable state.
  const work = rows.filter(({ session, task }) => task.state !== "ready"
    || session.lastTurnTerminalTurnId || task.resultSummary || task.nextStep
    || task.validations.length || task.changedFiles.length || task.receipt.total);
  const { recent, carried, undatedCount } = selectBriefingRows(work, start, now);
  const groups = new Map<keyof typeof sections.zh, BriefingRow[]>();
  const counts = { action: 0, running: 0, ended: 0 };
  const include = (row: BriefingRow, key: keyof typeof sections.zh) => {
    const action = needsAction(row.task);
    if (action) counts.action++;
    if (row.task.state === "running") counts.running++;
    if (row.task.state === "ended") counts.ended++;
    if (actionOnly && !action) return;
    const group = groups.get(key);
    if (group) group.push(row);
    else groups.set(key, [row]);
  };
  recent.forEach(row => include(row, sectionFor(row.task)));
  carried.forEach(row => include(row, "carried"));
  const names = sections[lang];
  const zh = lang === "zh";
  const format = new Intl.DateTimeFormat(zh ? "zh-CN" : "en-GB", {
    year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  });
  const range = format.format(start) + " – " + format.format(now);
  const stats = zh
    ? [`期间更新 ${recent.length}`, `范围外跟进 ${carried.length}`, `待处理 ${counts.action}`, `进行中 ${counts.running}`, `已结束 ${counts.ended}`]
    : [`Updated ${recent.length}`, `Carried over ${carried.length}`, `Action needed ${counts.action}`, `In progress ${counts.running}`, `Ended ${counts.ended}`];
  const note = undatedCount ? (zh ? `另有 ${undatedCount} 个会话时间不明，未计入简报。` : `Excluded ${undatedCount} sessions with unknown timestamps.`) : "";
  const visible = (Object.keys(names) as (keyof typeof names)[]).flatMap(key => {
    const items = groups.get(key);
    return items ? [{ key, label: names[key], items }] : [];
  });
  return { range, stats, note, visible, lang, actionOnly, format };
}

export function briefingDetail(row: BriefingRow, lang: Language, format: Intl.DateTimeFormat) {
  const { task } = row;
  const zh = lang === "zh";
  const stamp = Date.parse(row.timestamp);
  const meta = [row.display.name, row.teamName, Number.isFinite(stamp) ? format.format(stamp) : zh ? "时间未知" : "Time unknown"].filter(Boolean).join(" · ");
  // A result card can survive into a subsequent turn. Never present its action
  // or evidence as the next instruction for an active turn or an approval.
  const live = task.state === "approval" || task.state === "running";
  const lines = [
    !live && task.resultSummary,
    (live || needsAction(task) || task.nextStep) && (zh ? "下一步 · " : "Next · ") + taskNextStepLabel(live ? { ...task, nextStep: "" } : task, lang),
    !live && taskEvidenceLabel(task, lang),
    !live && task.changedFiles.length && (zh ? "文件 · " : "Files · ") + task.changedFiles.join(" · "),
    !live && task.validations.length && (zh ? "验证 · " : "Checks · ") + task.validations.join(" · "),
  ].filter((line): line is string => typeof line === "string" && line.length > 0);
  return { meta, status: taskStatusLabel(task, lang), lines };
}

export function briefingText(report: ReturnType<typeof buildBriefing>, warning: string) {
  const { lang, range, stats, note, visible, actionOnly, format } = report;
  const title = lang === "zh" ? "工作简报" : "Work briefing";
  const scope = actionOnly ? (lang === "zh" ? "仅待处理" : "Action needed only") : "";
  const lines = [
    [title, scope, range].filter(Boolean).join(" · "),
    warning || (lang === "zh" ? "全部任务 · " : "All tasks · ") + stats.join(" · "),
    note,
  ].filter(Boolean);
  for (const group of visible) {
    lines.push("", group.label + " (" + group.items.length + ")");
    for (const row of group.items) {
      const { meta, status, lines: details } = briefingDetail(row, lang, format);
      lines.push(`- [${status}] ${row.task.title} · ${meta}`, ...details.map(line => "  " + line));
    }
  }
  return lines.join("\n");
}
