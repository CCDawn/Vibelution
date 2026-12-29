import { useState, type ReactNode } from "react";

import type { RoundView, RunView } from "../../../api/autonomousResearch";
import { VStatusChip, VStatusStrip, VSurface, VTabs, type VStatusTone } from "../../../components/vui";
import styles from "./FormalResearchProgress.styles";
import { ResearchComparison } from "./ResearchComparison";
import { researchCopy, type ResearchCopy } from "./researchCopy";

const stages = ["propose", "challenge", "allocate", "execute", "review", "decide"] as const;
type Stage = (typeof stages)[number];
type Status = RunView["status"] | "pending" | "stopping";
type Text = (zh: string, en: string) => string;

const statusTone: Record<Status, VStatusTone> = {
  pending: "neutral",
  running: "accent",
  stopping: "warning",
  completed: "success",
  failed: "danger",
  blocked: "warning",
  stopped: "neutral",
};

function statusLabel(status: Status, copy: ResearchCopy, text: Text) {
  if (status === "pending") return text("等待中", "Pending");
  if (status === "stopping") return text("停止中", "Stopping");
  return copy.statuses[status];
}

function StageCard({ title, label, status, children }: {
  title: string;
  label: string;
  status: Status;
  children?: ReactNode;
}) {
  return <li className={styles.stageItem}>
    <VSurface as="div" tone="inset" padding="none" className={styles.stage}>
      <h5 className={styles.stageTitle}>{title}</h5>
      <VStatusChip tone={statusTone[status]}>{label}</VStatusChip>
      {children}
    </VSurface>
  </li>;
}

function RoundProgress({ round, status, stage, run, copy, text, lang }: {
  round: RoundView;
  status: Status;
  stage: RunView["stage"];
  run: RunView;
  copy: ResearchCopy;
  text: Text;
  lang: "zh" | "en";
}) {
  const activeIndex = stages.findIndex((item) => item === stage);
  const stageStatus = (item: Stage): Status => {
    if (status === "completed" || stages.indexOf(item) < activeIndex) return "completed";
    return item === stage ? status : "pending";
  };
  const proposalStatus = stageStatus("propose");
  const member = (role: "lead" | "executor" | "reviewer") => {
    const name = run.plan.members.find((binding) => binding.role === role)?.name;
    return name ? `${copy.roles[role]} · ${name}` : copy.roles[role];
  };
  const decision = stageStatus("decide") === "completed" ? round.decision : "";
  const verdict = decision === "promote" || decision === "retain" || decision === "reject"
    ? copy.decisions[decision] : decision;
  const stageCards: { stage: Stage; title: string; body: ReactNode }[] = [
    { stage: "propose", title: text("独立提案", "Independent proposals"), body: (
      <ul className={styles.contributors}>
        {round.proposals.map(({ agentId, name, candidate, error }) => (
          <li key={agentId} className={styles.proposal}>
            <span>{name}</span>
            <VStatusChip tone={error ? "danger" : candidate ? "success" : statusTone[proposalStatus]}>
              {error ? copy.proposalFailed : candidate || (
                proposalStatus === "running" || proposalStatus === "completed" ? copy.proposalPending : statusLabel(proposalStatus, copy, text)
              )}
            </VStatusChip>
          </li>
        ))}
      </ul>
    ) },
    { stage: "challenge", title: copy.stages.challenge, body: <p className={styles.muted}>
      {copy.roles.critic} · {round.critic.name}
    </p> },
    { stage: "allocate", title: copy.stages.allocate, body: <>
      <p className={styles.muted}>{member("lead")}</p>
      {round.options.length > 0 && <p className={styles.muted}>{round.options.join(" · ")}</p>}
    </> },
    { stage: "execute", title: copy.stages.execute, body: <>
      <p className={styles.muted}>{member("executor")}</p>
      {round.options.length > 0 && <p className={styles.muted}>
        {text(`实测 ${round.trials.length}/${round.options.length}`, `Measured ${round.trials.length}/${round.options.length}`)}
      </p>}
    </> },
    { stage: "review", title: text("复核", "Review"), body: <p className={styles.muted}>{member("reviewer")}</p> },
    { stage: "decide", title: copy.decision, body: <>
      <p className={styles.muted}>{member("lead")}</p>
      {verdict && <strong className={styles.wrap}>{verdict}</strong>}
    </> },
  ];
  const rationale = [
    ...round.proposals.map(({ agentId, name, error, reason }) => ({
      key: agentId, label: name, value: error || reason,
    })),
    { key: "challenge", label: copy.stages.challenge, value: round.challenge },
    { key: "allocation", label: copy.allocation, value: round.allocation },
    { key: "review", label: copy.review, value: round.review },
    { key: "reason", label: decision ? copy.conclusion : copy.assignment, value: round.reason },
  ].filter(({ value }) => value);

  return <>
    <ol aria-label={text("轮次各角色进度", "Round progress by role")} className={styles.stages}>
      {stageCards.map(({ stage: item, title, body }) => {
        const current = stageStatus(item);
        return <StageCard key={item} title={title} status={current} label={statusLabel(current, copy, text)}>{body}</StageCard>;
      })}
    </ol>
    {rationale.length > 0 && <details>
      <summary className={styles.summary}>{copy.roundDetails}</summary>
      <dl className={styles.details}>
        {rationale.map(({ key, label, value }) => <div key={key}>
          <dt className={styles.stageTitle}>{label}</dt>
          <dd className={styles.rationale}>{value}</dd>
        </div>)}
      </dl>
    </details>}
    {round.trials.length > 0 && <ResearchComparison trials={round.trials} copy={copy} locale={lang} />}
  </>;
}

export function FormalResearchProgress({ run, lang }: { run: RunView; lang: "zh" | "en" }) {
  const [selectedRound, setSelectedRound] = useState<string>();
  const copy = researchCopy[lang];
  const text: Text = (zh, en) => lang === "zh" ? zh : en;
  const rounds = run.rounds ?? [];
  const latest = rounds.at(-1);
  const round = rounds.find(({ number }) => String(number) === selectedRound) ?? latest;
  const status: Status = run.stopping ? "stopping" : run.status;
  // The run can still be active while the last round waits for handoff or its receipt.
  const latestFinished = run.stage === "plan" || run.stage === "done" || status === "completed";
  const handoff = status === "running" && latest && latestFinished
    ? run.stage === "plan" ? text("等待下一轮", "Waiting for the next round")
      : text("等待正式回执", "Waiting for the workflow receipt")
    : null;
  const decisions = {
    promote: text("已晋级为本地候选", "Promoted to local candidate"),
    retain: text("未晋级 · 沿用基线", "Not promoted · Kept baseline"),
    reject: text("未晋级 · 复核否决", "Not promoted · Rejected in review"),
  };
  const { decision } = run;
  const finalDecision = status === "completed" && (decision === "promote" || decision === "retain" || decision === "reject")
    ? decisions[decision] : null;
  const { maxRounds, maxTrials } = run.plan.mission;
  const budget = [
    { label: copy.candidateBudget, value: `${run.trials.length}/${maxTrials}` },
  ];
  if (maxRounds != null) budget.unshift({
    label: copy.maxRounds, value: `${latest?.number ?? 0}/${maxRounds}`,
  });
  if (run.modelCalls != null && run.modelLimit != null) budget.push({
    label: text("模型调用", "Model calls"), value: `${run.modelCalls}/${run.modelLimit}`,
  });

  return <div className={styles.root}>
    <div className={styles.row}>
      <h4 className={styles.wrap}>{run.plan.mission.goal || run.runId}</h4>
      <VStatusChip tone={statusTone[status]}>{statusLabel(status, copy, text)}</VStatusChip>
    </div>
    <p className={styles.muted}>
      {text("正式工作流", "Formal workflow")}
      {run.workflowRunId && ` · ${text("当前轮运行", "Current round run")} ${run.workflowRunId}`}
    </p>
    {handoff && <p className={styles.muted}>{handoff}</p>}
    {finalDecision && <VStatusChip tone={decision === "promote" ? "success" : "neutral"}>{finalDecision}</VStatusChip>}
    {status === "blocked" && run.reason && <details className={styles.blockReason}>
      <summary className={styles.summary}>
        {text("受阻原因", "Block reason")}
        <span className={styles.reasonPreview}>{run.reason}</span>
      </summary>
      <p className={styles.rationale}>{run.reason}</p>
    </details>}
    <VStatusStrip aria-label={text("运行预算（已用/上限）", "Run budget (used/limit)")} items={budget} />
    {round ? <VTabs aria-label={text("查看轮次", "View round")} value={String(round.number)}
      onValueChange={(id) => setSelectedRound(id === String(latest?.number) ? undefined : id)}
      listClassName={styles.roundList} contentClassName={styles.roundPanel}
      items={rounds.map((item) => {
        const current = item === latest;
        const roundStatus = current && !latestFinished ? status : "completed";
        const label = `${copy.round(item.number)} · ${statusLabel(roundStatus, copy, text)}`;
        return {
          id: String(item.number),
          label: roundStatus !== "completed" ? `${label} · ${copy.stages[run.stage]}` : label,
          content: <RoundProgress round={item} status={roundStatus} stage={current ? run.stage : "done"}
            run={run} copy={copy} text={text} lang={lang} />,
        };
      })}
    /> : <p className={styles.muted}>
      {status === "running" ? copy.awaitingRound : text("暂无轮次记录", "No rounds recorded")}
    </p>}
  </div>;
}
