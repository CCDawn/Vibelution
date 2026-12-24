import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Copy } from "lucide-react";

import {
  getTeamResearchHandoff,
  type ResearchAutomation,
  type TeamResearchHandoff,
  type TeamResearchLedgerRound,
} from "../../api/teamResearchLedger";
import { copyTextToClipboard, VButton } from "../../components/vui";
import styles from "./TeamResearchHandoffPanel.module.css";

type Props = {
  run: ResearchAutomation;
  current: TeamResearchLedgerRound;
  next?: TeamResearchLedgerRound;
  lang: "zh" | "en";
};

const warnings: Record<string, [string, string]> = {
  AUTOMATION_UNBOUND: ["未绑定科研流程", "No linked workflow"],
  CURRENT_ROUND_UNAVAILABLE: ["本轮记录不可用", "Current round unavailable"],
  NEXT_ROUND_UNBOUND: ["未关联下一轮", "No next round linked"],
  NEXT_ROUND_UNAVAILABLE: ["下一轮记录不可用", "Next round unavailable"],
  NEXT_ROUND_CONFLICT: ["下一轮归属冲突", "Conflicting next round"],
  AUTOMATION_STALE: ["回收记录落后于账本", "Collection record is behind the ledger"],
  STAGE_STATUS_CONFLICT: ["流程阶段与账本状态不一致", "Workflow and ledger states differ"],
  PACKAGE_UNAVAILABLE: ["实验包尚不可用", "Package unavailable"],
  EXPERIMENTS_TRUNCATED: ["只显示部分实验", "Some experiments omitted"],
  TEXT_TRUNCATED: ["长文本已节选", "Long text shortened"],
};

const statusZh: Record<string, string> = {
  draft: "草稿", ready: "就绪", proposed: "已提议", approved: "已批准",
  running: "进行中", awaiting_review: "待复核", completed: "已完成",
  accepted: "已采纳", rejected: "未采纳", cancelled: "已取消", failed: "失败",
};

function matchesLedger(data: TeamResearchHandoff, { run, current, next }: Props) {
  if (data.teamId !== run.teamId || data.updatedAt !== run.updatedAt || data.stage !== run.stage
    || data.current?.roundId !== current.roundId || data.current.status !== current.status
    || data.knowledgeId !== run.knowledgeId || data.completedLanes !== run.completedLanes
    || data.totalLanes !== run.totalLanes) return false;
  if (data.next?.roundId !== next?.roundId || data.next?.status !== next?.status) return false;
  if (data.experiments.length !== current.experiments.length && !data.warnings.includes("EXPERIMENTS_TRUNCATED")) return false;
  return data.experiments.every(exp => current.experiments.some(entry =>
    entry.experimentId === exp.experimentId && entry.status === exp.status));
}

function Handoff({ data, zh }: { data: TeamResearchHandoff; zh: boolean }) {
  const [copied, setCopied] = useState<boolean | null>(null);
  const state = (value: string) => zh && Object.hasOwn(statusZh, value) ? statusZh[value] : value;
  const { current, next, package: pkg } = data;
  if (!current) return null;

  const facts = [
    zh ? `已回收 ${data.completedLanes}/${data.totalLanes}` : `Collected ${data.completedLanes}/${data.totalLanes}`,
    ...(pkg.available ? (zh
      ? [`实验包 ${pkg.entries} 项`, `日志 ${pkg.logs}`, `检查点 ${pkg.checkpoints}`, `引用 ${pkg.references}`]
      : [`${pkg.entries} entries`, `${pkg.logs} logs`, `${pkg.checkpoints} checkpoints`, `${pkg.references} references`]) : []),
  ].join(" · ");
  const notes = data.warnings.map(code => Object.hasOwn(warnings, code) ? warnings[code][zh ? 0 : 1] : code);
  if (data.truncated) notes.push(zh ? "完整记录见账本" : "See ledger for the complete record");
  const title = `${current.title} · ${state(current.status)}`;
  const nextTitle = next && `${next.title} · ${state(next.status)}`;
  const lines = data.experiments.map(exp => ({
    id: exp.experimentId,
    title: `${exp.title} · ${state(exp.status)}`,
    body: exp.reviewSummary || (zh ? "暂无复核结论" : "No review yet"),
  }));
  const packet = [
    [data.teamId, data.updatedAt, data.knowledgeId].filter(Boolean).join(" · "),
    `${title} (${current.roundId})`, facts,
    ...lines.map(exp => `${exp.title} (${exp.id})\n${exp.body}`),
    ...(next ? [`${zh ? "下一轮" : "Next"} · ${nextTitle} (${next.roundId})`, next.objective] : []),
    ...notes,
  ].join("\n");

  return <section className={styles.panel} data-testid="research-handoff" aria-label={zh ? "科研交接" : "Research handoff"}>
    <div className={styles.head}>
      <strong>{title}</strong>
      <span role="status">{copied === null ? null : copied ? (zh ? "已复制" : "Copied") : (zh ? "复制失败，可手动选择摘要" : "Select the summary to copy manually")}</span>
      <VButton variant="secondary" density="compact" icon={<Copy size={13} aria-hidden="true" />}
        data-testid="research-handoff-copy" onPress={() => { void copyTextToClipboard(packet).then(setCopied); }}>
        {zh ? "复制交接" : "Copy handoff"}
      </VButton>
    </div>
    <div className={styles.meta}>{facts}</div>
    {notes.length > 0 && <strong role="status">{notes.join(" · ")}</strong>}
    <div className={styles.columns}>
      <div>
        <span className={styles.label}>{zh ? "复核结论" : "Review"}</span>
        {lines.length === 0 && <p>{zh ? "暂无实验记录" : "No experiments yet"}</p>}
        {lines.map(exp => <div key={exp.id}><strong>{exp.title}</strong><p>{exp.body}</p></div>)}
      </div>
      {next && <div>
        <span className={styles.label}>{zh ? "下一轮" : "Next round"}</span>
        <strong>{nextTitle}</strong>
        <p>{next.objective}</p>
      </div>}
    </div>
  </section>;
}

export function TeamResearchHandoffPanel(props: Props) {
  const { run, current, next, lang } = props;
  const zh = lang === "zh";
  const query = useQuery({
    queryKey: ["teams", run.teamId, "research-handoff", run.roundId, run.updatedAt, current.updatedAt, next?.updatedAt],
    queryFn: ({ signal }) => getTeamResearchHandoff(run.teamId, { signal }),
    retry: false,
    gcTime: 0,
  });
  if (query.isFetching) return <span role="status">{zh ? "正在核对本轮记录…" : "Checking records…"}</span>;
  if (query.isError || !query.data || !matchesLedger(query.data, props)) {
    return <div role="alert">
      {zh ? "交接资料暂不可用或已变化，请刷新科研账本。" : "Handoff unavailable or changed. Refresh the ledger."}
      <VButton variant="secondary" density="compact" onPress={() => { void query.refetch(); }}>
        {zh ? "重试" : "Retry"}
      </VButton>
    </div>;
  }
  return <Handoff data={query.data} zh={zh} />;
}
