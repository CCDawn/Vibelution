import { useEffect, useState } from "react";
import { ArrowUpRight, Copy } from "lucide-react";
import { copyTextToClipboard, VButton, VStateSurface } from "../../components/vui";
import { BRIEFING_PERIODS, briefingDetail, briefingText, buildBriefing, type BriefingRow } from "./taskBriefingModel";
import styles from "./TaskBriefing.styles";

type Props = {
  rows: readonly BriefingRow[];
  lang: "zh" | "en";
  onOpen: (id: string) => void;
  warning: string;
  loading?: boolean;
};

function BriefingSection({ group, format, lang, onOpen }: Pick<Props, "lang" | "onOpen"> & {
  group: ReturnType<typeof buildBriefing>["visible"][number];
  format: Intl.DateTimeFormat;
}) {
  const [limit, setLimit] = useState(6);
  const zh = lang === "zh";
  return (
    <section className={styles.group} aria-label={group.label}>
      <h3 className={styles.groupTitle}>{group.label}<span>{group.items.length}</span></h3>
      {group.items.slice(0, limit).map(row => {
        const { meta, status, lines } = briefingDetail(row, lang, format);
        return (
          <article key={row.session.id} className={styles.briefItem} data-briefing-id={row.session.id}>
            <div className={styles.briefHeading}>
              <span className={styles[`status_${row.task.state}` as const]}>{status}</span>
              <strong className={styles.briefTitle}>{row.task.title}</strong>
              <VButton variant="ghost" icon={<ArrowUpRight size={14} aria-hidden="true" />}
                aria-label={(zh ? "打开原会话 " : "Open session ") + row.task.title}
                onPress={() => onOpen(row.session.id)}>
                {zh ? "原会话" : "Open"}
              </VButton>
            </div>
            <div className={styles.overviewHint}>{meta}</div>
            {lines.map((line, index) => <div key={index} className={styles.briefLine}>{line}</div>)}
          </article>
        );
      })}
      {group.items.length > limit && (
        <VButton variant="ghost" onPress={() => setLimit(value => value + 12)}>
          {zh ? `查看更多（剩余 ${group.items.length - limit}）` : `Show more (${group.items.length - limit} left)`}
        </VButton>
      )}
    </section>
  );
}

export function TaskBriefing({ rows, lang, onOpen, warning, loading }: Props) {
  const zh = lang === "zh";
  const [initial] = useState(() => {
    try {
      const saved = JSON.parse(sessionStorage.getItem("vibelution.briefing.v1") || "null");
      if (saved && BRIEFING_PERIODS.includes(saved.hours) && typeof saved.actionOnly === "boolean")
        return { hours: Number(saved.hours), actionOnly: Boolean(saved.actionOnly) };
    } catch { /* Storage is optional in a restricted browser. */ }
    return { hours: 24, actionOnly: false };
  });
  const [hours, setHours] = useState(initial.hours);
  const [actionOnly, setActionOnly] = useState(initial.actionOnly);
  useEffect(() => {
    try { sessionStorage.setItem("vibelution.briefing.v1", JSON.stringify({hours, actionOnly})); }
    catch { /* Do not persist any session content. */ }
  }, [hours, actionOnly]);
  const [feedback, setFeedback] = useState("");
  const [, refresh] = useState(0);
  useEffect(() => {
    const timer = window.setInterval(() => refresh(tick => tick + 1), 60_000);
    return () => window.clearInterval(timer);
  }, []);
  useEffect(() => {
    if (!feedback) return;
    const timer = window.setTimeout(() => setFeedback(""), 3000);
    return () => window.clearTimeout(timer);
  }, [feedback]);
  // Keep the selected period and action filter across a failed receipt retry.
  if (loading) {
    return <VStateSurface tone="loading" title={zh ? "正在加载任务…" : "Loading tasks…"} />;
  }
  const report = buildBriefing(rows, hours, Date.now(), lang, actionOnly);
  const copy = async () => {
    const ok = await copyTextToClipboard(briefingText(report, warning));
    setFeedback(ok ? (zh ? "简报已复制" : "Briefing copied") : (zh ? "未能复制，请选择文字手动复制" : "Copy failed. Select the text to copy manually."));
  };
  return (
    <section aria-label={zh ? "工作简报" : "Work briefing"}>
      <div className={styles.briefControls}>
        <div className={styles.briefButtons} role="group" aria-label={zh ? "回顾时段" : "Time range"}>
          {BRIEFING_PERIODS.map(period => (
            <VButton key={period} variant={hours === period ? "secondary" : "ghost"}
              aria-pressed={hours === period} onPress={() => { setHours(period); setFeedback(""); }}>
              {period === 168 ? (zh ? "7 天" : "7 days") : (zh ? period + " 小时" : period + "h")}
            </VButton>
          ))}
        </div>
        <div className={styles.briefButtons}>
          <VButton variant={actionOnly ? "secondary" : "ghost"} aria-pressed={actionOnly}
            onPress={() => { setActionOnly(!actionOnly); setFeedback(""); }}>
            {zh ? "仅待处理" : "Action needed only"}
          </VButton>
          <VButton variant="secondary" icon={<Copy size={14} aria-hidden="true" />}
            tooltip={zh?"含任务标题和结果摘要，分享前请核对":"Includes titles and summaries. Review before sharing."}
            isDisabled={!report.visible.length} onPress={copy}>
            {zh ? "复制简报" : "Copy briefing"}
          </VButton>
        </div>
      </div>
      <div role="status" className={styles.briefLine}>{feedback}</div>
      <p className={styles.description}>{report.range} · {zh ? "按会话最近更新时间统计，每个会话只列当前状态。" : "Latest state per session, by last update."}</p>
      {!warning && <div className={styles.briefStats}>
        {actionOnly && <span>{zh ? "全部任务" : "All tasks"}</span>}
        {report.stats.map(item => <span key={item}>{item}</span>)}
      </div>}
      {report.note && <p className={styles.description}>{report.note}</p>}
      {warning && <p role="status" className={styles.description}>{warning}</p>}
      {!report.visible.length && <VStateSurface tone="empty"
        title={warning
          ? (zh ? "数据不完整，请核对原会话" : "Incomplete data. Check the source sessions.")
          : actionOnly ? (zh ? "没有待处理事项" : "No actions needed") : (zh ? "该时段没有更新" : "No updates in this period")}>
        {zh ? "可切换时段或返回任务列表查看全部会话。" : "Change the period or return to the task list."}
      </VStateSurface>}
      {report.visible.map(group => (
        <BriefingSection key={hours + group.key} group={group} format={report.format} lang={lang} onOpen={onOpen} />
      ))}
    </section>
  );
}
