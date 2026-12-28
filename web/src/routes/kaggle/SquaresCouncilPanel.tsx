import { SquaresCodePanel } from "./SquaresCodePanel";
import { SquaresEvolutionMemory } from "./SquaresEvolutionPanel";
import { SquaresMonitor } from "./SquaresMonitor";
import type { Competition, CouncilAnswers, CouncilMetrics, CouncilResult, CouncilRound, CouncilState, NativeReceipt, ResearchState } from "../../api/kaggle";
import { VMetricChip, VPanel, VStatusChip } from "../../components/vui";
import styles from "./SquaresCouncilPanel.styles";

const roles = ["method", "engineer", "critic", "reviewer", "lead"] as const;
const phases: Record<string, [string, string]> = {
  method: ["方法研究员", "Method researcher"],
  engineer: ["实验工程师", "Experiment engineer"],
  critic: ["质疑者", "Critic"],
  reviewer: ["独立评审员", "Independent reviewer"],
  lead: ["科研负责人", "Research lead"],
  adaptive: ["自适应策略", "Adaptive strategy"],
  fixed: ["固定策略", "Fixed strategy"],
  done: ["已结束", "Finished"],
};
const outcomes: Record<string, [string, string]> = {
  gain: ["改善", "Improved"], flat: ["持平", "Unchanged"], loss: ["退步", "Worse"],
  failed: ["失败", "Failed"], running: ["运行中", "Running"], skipped: ["未执行", "Skipped"],
};
const text = (zh: boolean, cn: string, en: string) => zh ? cn : en;
const label = (zh: boolean, key: string) => phases[key]?.[zh ? 0 : 1] ?? key;
const number = (value: number | null) => value == null ? "—" : value.toPrecision(6);

export function squaresCouncilBudget(zh: boolean) {
  return text(zh,
    "团队实验最多 3 轮、6 次本地求解、20 次模型调用，零提交。每轮两种策略从同一自适应当前最佳候选起步，各用 30 秒 CPU 和同一种子。分数越低越好。",
    "Up to 3 rounds, 6 local solves, and 20 model calls, with zero submissions. Each pair starts from the adaptive strategy’s current best, with 30 CPU seconds per strategy and the same seed. Lower scores are better.");
}

export function squaresCodeBudget(zh: boolean) {
  return text(zh,
    "五角色编写、调试和优化 Python 算法。在本地隔离环境求解，最多 3 轮、20 次模型调用、6 次求解，零提交。",
    "Five roles write, debug and improve Python algorithms. Solves run in local isolation. Up to 3 rounds, 20 model calls and 6 solves, with zero submissions.");
}

export function squaresEvolutionBudget(zh: boolean) {
  return text(zh,
    "算法进化最多 3 轮、20 次模型调用，每轮至多 3 路，每路 30 秒，零提交。A、B 均过审时并行实测，同时占用两个求解名额。只有一支过审时仅测试该支。候选实测结束后，再跑固定 portfolio 对照。A、B 按复算分取优，同分按负责人偏好裁决。",
    "Up to 3 rounds and 20 model calls, with up to 3 trials per round, 30 seconds per trial and zero submissions. If both candidates pass review, they run in parallel using both solver slots. If only one passes, only that candidate runs. The fixed portfolio control runs after candidate testing. The candidate with the lower verified score wins, with the lead preference breaking ties.");
}

function NativeUsage({ decision, receipts, zh }: {
  decision?: NativeReceipt | null; receipts: NativeReceipt[]; zh: boolean;
}) {
  const latest = decision ?? receipts.at(-1);
  if (!latest) return <p className={styles.note}>{text(zh, "等待模型调用", "Waiting for the first model call")}</p>;
  const attempts = decision && !receipts.some(receipt => receipt.taskId === decision.taskId)
    ? [...receipts, decision] : receipts;
  const measured = attempts.filter(receipt => receipt.inputTokens != null || receipt.outputTokens != null);
  const input = measured.reduce((total, receipt) => total + (receipt.inputTokens ?? 0), 0);
  const output = measured.reduce((total, receipt) => total + (receipt.outputTokens ?? 0), 0);
  const incomplete = attempts.some(receipt =>
    receipt.usageKnown === false || receipt.inputTokens == null || receipt.outputTokens == null);
  return <div className={styles.row}>
    <VMetricChip label={decision ? text(zh, "当前模型", "Current model") : text(zh, "最近模型", "Latest model")}
      value={latest.role ? label(zh, latest.role) + " · " + latest.modelId : latest.modelId} />
    {measured.length > 0 && <>
      <VMetricChip label={text(zh, "已记录 tokens", "Recorded tokens")} value={(input + output).toLocaleString()} />
      <VMetricChip label={text(zh, "输入 / 输出", "Input / output")}
        value={input.toLocaleString() + " / " + output.toLocaleString()} />
    </>}
    {incomplete && <span className={styles.note}>{text(zh, "有用量待核对", "Some usage is pending")}</span>}
  </div>;
}

function Metrics({ metrics, title, zh }: { metrics: CouncilMetrics; title: string; zh: boolean }) {
  return <div className={styles.stack}>
    <h3 className={styles.title}>{title}</h3>
    <div className={styles.row}>
      <VMetricChip label={text(zh, "实验", "Trials")} value={String(metrics.trials)} />
      <VMetricChip label={text(zh, "重复", "Repeats")} value={String(metrics.repeats)} />
      <VMetricChip label={text(zh, "有效假设", "Valid hypotheses")} value={String(metrics.validHypotheses)} />
      <VMetricChip label={text(zh, "已验证", "Verified")} value={String(metrics.verified)} />
      <VMetricChip label={text(zh, "累计收益", "Total gain")} value={number(metrics.gain)} />
      <VMetricChip label="CPU" value={metrics.cpuSeconds.toFixed(2) + " s"} />
      <VMetricChip label={text(zh, "每 CPU 秒收益", "Gain per CPU second")} value={number(metrics.gainPerCpuSecond)} />
    </div>
  </div>;
}

function RoleAnswers({ answers, evolution, zh }: { answers: CouncilAnswers; evolution: boolean; zh: boolean }) {
  const { critic, reviewer, lead } = answers;
  return <div className={styles.answers}>
    {(["method", "engineer"] as const).map((role, index) => {
      const proposal = answers[role];
      if (!proposal) return null;
      return <div key={role} className={styles.answer}>
        <strong>{index === 0 ? "A" : "B"} · {label(zh, role)} · {proposal.route}</strong>
        <p>{text(zh, "假设", "Hypothesis")} · {proposal.hypothesis}</p>
        <p>{text(zh, "证伪条件", "Falsifier")} · {proposal.falsifier}</p>
      </div>;
    })}
    {critic && <div className={styles.answer}>
      <strong>{label(zh, "critic")} · {text(zh, "质疑", "Challenges")} {critic.challenge}</strong>
      <p>{critic.counterexample}</p>
      <p>{text(zh, "检验", "Test")} · {critic.test}</p>
    </div>}
    {reviewer && <div className={styles.answer}>
      <strong>{label(zh, "reviewer")} · {text(zh, "准入", "Admits")} {reviewer.verdict === "both"
        ? "A / B"
        : reviewer.verdict === "neither" ? text(zh, "均否决", "Neither") : reviewer.verdict}</strong>
      <p>{reviewer.reason}</p>
      <p>{text(zh, "检验", "Test")} · {reviewer.test}</p>
    </div>}
    {lead && <div className={styles.answer}>
      <strong>{label(zh, "lead")} · {lead.choice === "stop" ? text(zh, "停止", "Stops")
        : (evolution ? text(zh, "偏好", "Prefers") : text(zh, "选择", "Selects")) + " " + lead.choice}</strong>
      <p>{lead.reason}</p>
      <p>{text(zh, "若改善", "If improved")} · {lead.nextIfWin}</p>
      <p>{text(zh, "若未改善", "Otherwise")} · {lead.nextIfLoss}</p>
    </div>}
  </div>;
}

function Result({ result, route, title, pending, zh }: {
  result?: CouncilResult; route?: string; title: string; pending: string; zh: boolean;
}) {
  return <div className={styles.result}>
    <div className={styles.row}>
      <strong>{title}{route && " · " + route}</strong>
      <VStatusChip tone={result?.outcome === "gain" ? "success" : result?.outcome === "failed" ? "warning" : "neutral"}>
        {result ? outcomes[result.outcome]?.[zh ? 0 : 1] ?? result.outcome : pending}
      </VStatusChip>
    </div>
    {result && <div className={styles.row}>
      <span>{text(zh, "分数", "Score")} {result.score?.toFixed(12) ?? "—"}</span>
      <span>Δ {number(result.delta)}</span>
    </div>}
    {result?.failure && <p className={styles.note}>
      {text(zh, "失败原因", "Failure reason")} · {result.failure === "invalid_output"
        ? text(zh, "候选不合规，未计分", "Invalid candidate, no score")
        : result.failure}
    </p>}
    {result?.verificationRunId && <p className={styles.note}>
      {text(zh, "复核记录", "Verification")} · {result.verificationRunId}
    </p>}
    {result?.jobId && <p className={styles.note}>{text(zh, "求解作业", "Solver job")} · {result.jobId}</p>}
  </div>;
}

function Round({ round, phase, status, current, evolution, zh }: {
  round: CouncilRound; phase: string; status: ResearchState["status"]; current: boolean; evolution: boolean; zh: boolean;
}) {
  const pending = (step: string) => {
    if (!current || phase === "done" || status === "completed" || status === "stopped") {
      return text(zh, "未完成", "Unfinished");
    }
    if (phase !== step) return text(zh, "待处理", "Waiting");
    if (status === "paused") return text(zh, "已暂停", "Paused");
    if (status === "blocked") return text(zh, "需要处理", "Blocked");
    return text(zh, "运行中", "Running");
  };
  return <section className={styles.round} aria-label={text(zh, `第 ${round.round} 轮`, `Round ${round.round}`)}>
    <h3 className={styles.title}>{text(zh, `第 ${round.round} 轮`, `Round ${round.round}`)}</h3>
    <div className={styles.row}>
      {roles.map(role => <VStatusChip key={role} tone={round.answers[role] ? "success" : "neutral"}>
        {label(zh, role)} · {round.answers[role] ? text(zh, "已完成", "Done") : pending(role)}
      </VStatusChip>)}
    </div>
    {Object.keys(round.answers).length > 0 && <details open={current && status === "running"}>
      <summary className={styles.summary}>{text(zh, "假设、反例与决策", "Hypotheses, counterexamples and decision")}</summary>
      <RoleAnswers answers={round.answers} evolution={evolution} zh={zh} />
    </details>}
    <div className={styles.pair}>
      <Result result={round.adaptive} route={round.route} title={label(zh, "adaptive")} pending={pending("adaptive")} zh={zh} />
      <Result result={round.fixed} route={round.fixedRoute} title={label(zh, "fixed")} pending={pending("fixed")} zh={zh} />
    </div>
    {round.lesson && <p className={styles.note}>{text(zh, "本轮蒸馏", "Round lesson")} · {round.lesson}</p>}
  </section>;
}

export function SquaresCouncilPanel({ item, runId, baseline, council, status, decision, receipts = [], zh }: {
  item: Competition; runId?: string; baseline?: number; council: CouncilState; status: ResearchState["status"];
  decision?: NativeReceipt | null; receipts?: NativeReceipt[]; zh: boolean;
}) {
  const codeMode = council.mode === "code";
  const evolution = council.evolution === true;
  const title = evolution ? text(zh, "算法进化", "Algorithm evolution") : codeMode
    ? text(zh, "AI 编写算法", "AI algorithm development")
    : text(zh, "团队实验", "Team experiment");
  return <VPanel ariaLabel={title} className={styles.panel}>
    <div className={styles.heading}>
      <h2 className={styles.title}>{title}</h2>
      <div role="status"><VStatusChip tone="neutral">
        {text(zh, "阶段", "Phase")} · {label(zh, council.phase)}
      </VStatusChip></div>
    </div>
    {runId && <SquaresMonitor item={item} runId={runId} baseline={baseline} status={status} council={council}
      decision={decision} receipts={receipts} zh={zh}/>}
    {codeMode && !evolution && <SquaresCodePanel rounds={council.rounds} roleLabel={role => label(zh, role)} zh={zh} />}
    {evolution && <SquaresEvolutionMemory entries={council.library ?? []} runId={runId} zh={zh} />}
    <details>
      <summary className={styles.summary}>{zh ? "团队用量、假设与复核记录" : "Usage, hypotheses and reviews"}</summary>
      <div className={styles.stack}>
        <NativeUsage decision={decision} receipts={receipts} zh={zh} />
        <div className={styles.comparison} aria-label={text(zh, "配对策略比较", "Paired strategy comparison")}>
          <Metrics metrics={council.metrics.adaptive} title={evolution ? text(zh, "团队候选汇总", "Team candidate totals") : label(zh, "adaptive")} zh={zh} />
          <Metrics metrics={council.metrics.fixed} title={label(zh, "fixed")} zh={zh} />
        </div>
        {[...council.rounds].reverse().map((round, index) =>
          <Round key={round.round} round={round} current={index === 0 && !(round.adaptive && round.fixed)} phase={council.phase} status={status}
            evolution={evolution} zh={zh} />
        )}
      </div>
    </details>
  </VPanel>;
}
