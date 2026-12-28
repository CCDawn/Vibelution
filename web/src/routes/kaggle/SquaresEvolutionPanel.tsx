import { useState } from "react";
import type { CouncilCandidate, CouncilLibraryEntry, CouncilRound } from "../../api/kaggle";
import { VButton, VStatusChip } from "../../components/vui";
import { routeName } from "./SquaresPlots";
import styles from "./SquaresEvolutionPanel.styles";

const lanes = ["A", "B", "fixed"] as const;
type Lane = typeof lanes[number];
const statusText: Record<CouncilCandidate["status"], [string, string]> = {
  queued: ["排队中", "Queued"],
  running: ["运行中", "Running"],
  verified: ["已复算", "Verified"],
  failed: ["失败", "Failed"],
  rejected: ["未准入", "Rejected"],
};
const outcomes: Record<string, [string, string]> = {
  gain: ["改善", "Improved"],
  flat: ["持平", "Unchanged"],
  loss: ["退步", "Worse"],
  failed: statusText.failed,
  rejected: statusText.rejected,
  skipped: ["未执行", "Skipped"],
};
const score = (value?: number | null) => value == null ? "—" : value.toFixed(12);
const delta = (value?: number | null) => value == null ? "—" : value.toPrecision(6);
const laneColors = { A: "var(--accent-cool)", B: "currentColor", fixed: "var(--state-success)" };
const laneResult = (round: CouncilRound, lane: Lane) =>
  lane === "fixed" ? round.fixed : round.candidates?.[lane];

export function RoundScores({ round, zh }: { round: CouncilRound; zh: boolean }) {
  const points = lanes.flatMap((lane, index) => {
    const value = laneResult(round, lane)?.score;
    return value == null ? [] : [{ lane, value, y: 13 + index * 18 }];
  });
  if (points.length === 0) return null;
  const low = Math.min(...points.map(point => point.value));
  const high = Math.max(...points.map(point => point.value));
  return <figure className={styles.chart}>
    <figcaption className={styles.note}>
      {zh ? "本轮复算得分 · 越靠左分数越低" : "Verified scores · Lower is better (left)"}
    </figcaption>
    <svg viewBox="0 0 420 61" role="img" className={styles.graph}
      aria-label={zh ? "三路复算得分对比" : "Three-way verified score comparison"}>
      {points.map(({ lane, value, y }) => {
        const x = high === low ? 238 : 85 + (value - low) / (high - low) * 305;
        return <g key={lane}>
          <title>{lane} · {score(value)}</title>
          <text x="4" y={y + 4} fontSize="12" fill="currentColor">{lane === "fixed" ? "portfolio" : lane}</text>
          <line x1="85" x2="390" y1={y} y2={y} stroke="var(--vui-border-subtle)" />
          <circle cx={x} cy={y} r="4" fill={laneColors[lane]} />
        </g>;
      })}
    </svg>
  </figure>;
}

export function SquaresEvolutionTrials({ round, runningFixed, zh }: {
  round: CouncilRound; runningFixed: boolean; zh: boolean;
}) {
  const lang = zh ? 0 : 1;
  const lead = round.answers.lead?.choice;
  const preference = zh ? "负责人偏好" : "Lead preference";
  const winner = zh ? "实测赢家" : "Measured winner";
  return <section aria-label={zh ? "A/B 与固定对照实测" : "A/B and portfolio trials"} className={styles.stack}>
    <div className={styles.row}>
      <VStatusChip role="status" aria-label={preference}>
        {preference} · {lead === "stop" ? (zh ? "停止" : "Stop") : lead ?? "—"}
      </VStatusChip>
      <VStatusChip role="status" aria-label={winner} tone={round.winner ? "success" : "neutral"}>
        {winner} · {round.winner ?? "—"}
      </VStatusChip>
    </div>
    <div className={styles.lanes}>
      {lanes.map(lane => {
        const result = laneResult(round, lane);
        const candidate = lane === "fixed" ? undefined : round.candidates?.[lane];
        const role = lane === "A" ? "method" : "engineer";
        const title = lane === "A" ? (zh ? "A · 方法研究员" : "A · Method") :
          lane === "B" ? (zh ? "B · 实验工程师" : "B · Engineer") : (zh ? "固定对照 · portfolio" : "Control · portfolio");
        const fixedOutcome = lane === "fixed" ? result?.outcome ?? (runningFixed ? "running" : undefined) : undefined;
        const state = candidate?.status ?? (fixedOutcome === "failed" || fixedOutcome === "running" ? fixedOutcome : undefined);
        const label = state ? statusText[state][lang] : fixedOutcome && (outcomes[fixedOutcome]?.[lang] ?? fixedOutcome);
        const route = lane === "fixed" ? round.fixedRoute : round.answers[role]?.route;
        const diagnostic = candidate?.diagnostic || result?.failure;
        const changed = candidate?.changed?.join(", ");
        const tone = state === "failed" || state === "rejected" ? "warning"
          : state === "running" || state === "queued" ? "accent"
          : result?.outcome === "gain" || state === "verified" ? "success" : "neutral";
        return <section key={lane} aria-label={title} className={styles.card}>
          <strong>{title}</strong>
          {route && route !== "portfolio" && <span className={styles.note}>{routeName(route, zh)}</span>}
          {lane !== "fixed" && round.strategy?.[role] && !result?.verificationRunId && <p className={styles.note}>{round.strategy[role]}</p>}
          {label && <VStatusChip tone={tone}>{label}</VStatusChip>}
          {result?.score != null && <p>{zh ? "分数" : "Score"} {score(result.score)} · Δ {delta(result.delta)}</p>}
          {changed && <p className={styles.note}>{zh ? "变更题号" : "Changed puzzle numbers"} · {changed}</p>}
          {diagnostic && <p className={styles.note}>{zh ? "诊断" : "Diagnostic"} · {diagnostic}</p>}
          {result?.verificationRunId && <details className={styles.note}>
            <summary>{zh ? "查看依据" : "Evidence"}</summary>
            {lane !== "fixed" && round.strategy?.[role] && <p>{round.strategy[role]}</p>}
            <p>{zh ? "复核记录" : "Verification"} · {result.verificationRunId}</p>
          </details>}
        </section>;
      })}
    </div>
  </section>;
}

function LibraryRecord({ entry, label, parent, zh }: {
  entry: CouncilLibraryEntry; label: string; parent?: string; zh: boolean;
}) {
  const [open, setOpen] = useState(false);
  const toggle = open ? (zh ? "收起历史源码" : "Hide historical source") : (zh ? "查看历史源码" : "View historical source");
  return <li className={styles.card}>
    <div className={styles.row}>
      <strong>{label} · {routeName(entry.route, zh)}</strong>
      <VStatusChip tone={entry.outcome === "gain" ? "success" : entry.outcome === "failed" ? "warning" : "neutral"}>
        {outcomes[entry.outcome]?.[zh ? 0 : 1] ?? entry.outcome}
      </VStatusChip>
      <VButton variant="ghost" aria-label={toggle + " · " + label} aria-expanded={open}
        onPress={() => setOpen(!open)}>{toggle}</VButton>
    </div>
    <div className={styles.row}>
      <code className={styles.hash} title={entry.sha256}>{entry.sha256.slice(0, 12)}</code>
      {entry.parent && <span className={styles.note} title={entry.parent}>
        ← {zh ? "父版本" : "Parent"} · {parent && parent + " · "}{entry.parent.slice(0, 12)}
      </span>}
    </div>
    <p className={styles.note}>
      {zh ? "分数" : "Score"} {score(entry.score)} · Δ {delta(entry.delta)} · {zh ? "目标题号" : "Targets"} {entry.targets.join(", ") || "—"}
    </p>
    {entry.diagnostic && <p className={styles.note}>{zh ? "诊断" : "Diagnostic"} · {entry.diagnostic}</p>}
    {open && <pre className={styles.source} tabIndex={0}><code>{entry.source}</code></pre>}
  </li>;
}

export function SquaresEvolutionMemory({ entries, runId, zh }: {
  entries: CouncilLibraryEntry[]; runId?: string; zh: boolean;
}) {
  const title = zh ? "跨批次算法记忆" : "Cross-run algorithm memory";
  const label = ({ runId: entryRun, round, choice }: CouncilLibraryEntry) =>
    (entryRun === runId ? (zh ? "本批次" : "This run") : entryRun) +
    (zh ? ` · 第 ${round} 轮` : ` · Round ${round}`) + " · " + choice;
  const labelsByHash = new Map([...entries].reverse().map(entry => [entry.sha256, label(entry)]));
  return <section aria-label={title} className={styles.memory}>
    <div className={styles.row}><strong>{title}</strong><span className={styles.note}>{entries.length}</span></div>
    {entries.length > 0 ? <ul className={styles.entries}>
      {entries.map(entry => <LibraryRecord
        key={`${entry.runId}:${entry.round}:${entry.choice}:${entry.sha256}`} entry={entry} label={label(entry)}
        parent={entry.parent ? labelsByHash.get(entry.parent) : undefined} zh={zh} />)}
    </ul> : <p className={styles.note}>{zh ? "暂无历史候选" : "No historical candidates yet"}</p>}
  </section>;
}
