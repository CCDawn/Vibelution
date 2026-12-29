import { useState } from "react";
import type { LedgerActor, TeamResearchLedgerExperiment, TeamResearchLedgerWorkflow } from "../../api/teamResearchLedger";
import { VButton, VStatusChip, VStringSelect } from "../../components/vui";
import { ExpandableText, formatTimestamp, LedgerStatus } from "./TeamResearchLedger";
import { phases } from "./TeamResearchWorkflow";
import styles from "./ResearchActivity.styles";

const stages = [
  ["proposed", "提出方案", "Proposed"], ["approved", "批准", "Approved"],
  ["executed", "开始实验", "Started"], ["submitted", "提交结果", "Reported"],
  ["reviewed", "独立复核", "Reviewed"], ["decided", "科研决策", "Decided"],
] as const;

type Display = { lang: "zh" | "en"; names: ReadonlyMap<string, string> };

function Activity({ actors, lang, names }: Display & { actors: LedgerActor[] }) {
  const zh = lang === "zh";
  return <div className={styles.column}>
    <div className={styles.row}>
      <strong>{zh ? "智能体与执行者" : "Agents and operators"}</strong>
      <span className={styles.note}>{zh ? "已记录阶段" : "Recorded stages"} · {actors.length}/{stages.length}</span>
    </div>
    <ol className={styles.stages}>
      {stages.map(([stage, cn, en]) => {
        const entry = actors.find((actor) => actor.stage === stage);
        return <li key={stage} className={entry ? styles.recorded : styles.stage}>
          <strong>{zh ? cn : en}</strong>
          {entry ? <>
            <span className={styles.actor} title={entry.actorId}>{names.get(entry.actorId) || entry.actorId}</span>
            <time className={styles.note} dateTime={entry.at}>{formatTimestamp(entry.at, lang, true)}</time>
          </> : <span className={styles.note}>{zh ? "暂无记录" : "No record"}</span>}
        </li>;
      })}
    </ol>
  </div>;
}

function Experiment({ item, lang, names }: Display & { item: TeamResearchLedgerExperiment }) {
  const zh = lang === "zh";
  return <article className={styles.experiment}>
    <div className={styles.row}>
      <strong>{item.title || item.experimentId}</strong>
      {!item.decision && <LedgerStatus status={item.status} lang={lang} />}
    </div>
    <div className={styles.split}>
      {item.actors?.length ? <Activity actors={item.actors} lang={lang} names={names} /> :
        <p className={styles.note}>{zh ? "本实验未记录执行者" : "No actors recorded for this experiment"}</p>}
      <div className={styles.decision}>
        <div className={styles.controls}>
          <strong>{zh ? "实验结果与决策" : "Results and decision"}</strong>
          {item.reviewVerdict === "passed" && <VStatusChip tone="success">{zh ? "复核通过" : "Review passed"}</VStatusChip>}
          {item.reviewVerdict === "rejected" && <VStatusChip tone="warning">{zh ? "复核未通过" : "Review rejected"}</VStatusChip>}
          {item.decision === "accepted" && <VStatusChip tone="neutral">{zh ? "已接收实验记录" : "Record accepted"}</VStatusChip>}
          {item.decision === "rejected" && <VStatusChip tone="warning">{zh ? "已否决实验记录" : "Record rejected"}</VStatusChip>}
        </div>
        {item.reviewSummary ? <ExpandableText text={item.reviewSummary} lang={lang} /> :
          <span className={styles.note}>{zh ? "暂无复核摘要" : "No review summary"}</span>}
      </div>
    </div>
  </article>;
}

export function ResearchLedgerActivity({ data, lang, names }: Display & { data: TeamResearchLedgerWorkflow }) {
  const [picked, select] = useState<string>();
  const zh = lang === "zh";
  const items = data.projects.flatMap((project) => project.rounds.map((round) => ({ project, round })))
    .sort((a, b) => Date.parse(b.round.updatedAt) - Date.parse(a.round.updatedAt));
  const selected = items.find(({ round }) => round.roundId === picked) ?? items[0];
  if (!selected) return <ul className={styles.list}>{data.projects.slice(0, 5).map((project) =>
    <li key={project.projectId}>{project.title || project.projectId}</li>)}</ul>;
  const { project, round } = selected;
  const run = data.automation;
  const phase = run?.teamId === data.teamId && run.roundId === round.roundId && Object.hasOwn(phases, run.stage)
    ? phases[run.stage] : null;
  return <div className={styles.observation}>
    <div className={styles.row}>
      <strong>{project.title || project.projectId}</strong>
      <time className={styles.note} dateTime={round.updatedAt}>{zh ? "轮次更新" : "Round updated"} · {formatTimestamp(round.updatedAt, lang)}</time>
    </div>
    <VStringSelect ariaLabel={zh ? "选择科研轮次" : "Select research round"} value={round.roundId}
      options={items.map(({ round: row }) => ({ value: row.roundId, label: row.title || row.roundId }))}
      onValueChange={(value) => select(value === items[0].round.roundId ? undefined : value)} />
    <div className={styles.controls}>
      <LedgerStatus status={round.status} lang={lang} />
      {phase && run && <>
        <span>{phase[zh ? 0 : 1]}</span>
        <span className={styles.note}>{zh ? "已回收" : "Collected"} {run.completedLanes}/{run.totalLanes}</span>
      </>}
      {picked && <VButton density="compact" variant="ghost" onPress={() => select(undefined)}>
        {zh ? "跟随最新一轮" : "Follow latest"}
      </VButton>}
    </div>
    {round.experiments.length ? round.experiments.map((item) =>
      <Experiment key={item.experimentId} item={item} lang={lang} names={names} />) :
      <p className={styles.note}>{round.objective || (zh ? "暂无实验记录" : "No experiments recorded")}</p>}
  </div>;
}
