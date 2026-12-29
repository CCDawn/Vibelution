import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  readSantaResearch, santaResearchCommand,
  type Competition, type SantaResearch, type SantaResearchAction,
} from "../../api/kaggle";
import { VButton, VMetricChip, VPanel, VStatusChip } from "../../components/vui";
import styles from "./SantaResearchPanel.styles";

type Translate = (cn: string, en: string) => string;
const phases = [
  ["preparing", "准备", "Prepare"],
  ["design", "设计", "Design"],
  ["review", "评审", "Review"],
  ["evaluate", "复算", "Evaluate"],
  ["decide", "决策", "Decide"],
  ["done", "结束", "Done"],
] as const;
const roles = [
  ["method", "方法研究员", "Method researcher"],
  ["engineer", "实验工程师", "Experiment engineer"],
  ["critic", "质疑者", "Critic"],
  ["reviewer", "独立评审员", "Independent reviewer"],
  ["lead", "科研负责人", "Research lead"],
] as const;

function isActive(status: SantaResearch["status"] | undefined) {
  return status === "running" || status === "stopping";
}

function percent(value: number, limit: number) {
  return limit > 0 ? Math.min(100, Math.max(0, 100 * value / limit)) + "%" : "0%";
}

function RoundScores({ rounds, rows, t, format }: {
  rounds: SantaResearch["rounds"];
  rows: number;
  t: Translate;
  format: (score: number | null) => string;
}) {
  const maxScore = Math.max(0, ...rounds.flatMap(({ a, b, best }) => [a ?? 0, b ?? 0, best]));
  return <div className={styles.rounds} aria-label={t("各轮结果", "Round results")}>
    {rounds.map(({ round, a, b, best, improved, overlap, plans, stepsSaved, verdict, choice, decision }) => {
      const title = t(`第 ${round} 轮`, `Round ${round}`);
      const bars = [
        [t("路线 A", "Route A"), a, styles.laneA],
        [t("路线 B", "Route B"), b, styles.laneB],
        [t("组合", "Combined"), best, styles.combined],
      ] as const;
      return <section key={round} className={styles.round} aria-label={title}>
        <h4 className={styles.title}>{title}</h4>
        {stepsSaved != null && <div className={styles.row}>
          <VMetricChip label={t("本轮节省", "Steps saved")} value={format(stepsSaved)}/>
          {verdict && <VMetricChip label={t("准入", "Admitted")} value={verdict === "both" ? "A + B" : verdict === "none" ? t("无", "None") : verdict}/>}
          {choice && <VMetricChip label={t("负责人决策", "Lead decision")} value={choice === "stop" ? t("结束", "Stop") : t("继续", "Continue")}/>}
        </div>}
        {decision && <p className={styles.hint}>{decision}</p>}
        <dl className={styles.bars}>
          {bars.map(([label, score, tone]) => <div key={label}>
            <div className={styles.barLabel}>
              <dt>{label}</dt>
              <dd className={styles.value}>{format(score)}</dd>
            </div>
            <div className={styles.track} aria-hidden="true">
              {score !== null && <span className={`${styles.fill} ${tone}`} style={{ width: percent(score, maxScore) }}/>}
            </div>
          </div>)}
        </dl>
        <div>
          <div className={styles.barLabel}>
            <span>{t("改进题", "Improved")} <b className={styles.value}>{format(improved)}</b></span>
            <span>{t("重叠改进题", "Overlap")} <b className={styles.value}>{format(overlap)}</b></span>
          </div>
          <div className={styles.track} aria-hidden="true">
            <span className={`${styles.fill} ${styles.combined}`} style={{ width: percent(improved, rows) }}/>
            <span className={styles.overlap} style={{ width: percent(overlap, rows) }}/>
          </div>
        </div>
        {plans.some(Boolean) && <p className={styles.hint}>{plans.filter(Boolean).join(" · ")}</p>}
      </section>;
    })}
  </div>;
}

export function SantaResearchPanel({ item, zh, datasetVerified }: {
  item: Competition;
  zh: boolean;
  datasetVerified: boolean;
}) {
  const t: Translate = (cn, en) => zh ? cn : en;
  const cache = useQueryClient();
  const queryKey = ["santa-research", item.teamId, item.researchProjectId, item.campaignId, item.snapshotId];
  const query = useQuery({
    queryKey,
    queryFn: () => readSantaResearch(item),
    refetchInterval: q => isActive(q.state.data?.status) ? 1500 : 15000,
  });
  const command = useMutation({
    mutationFn: ({ action, runId }: { action: SantaResearchAction; runId: string | null }) =>
      santaResearchCommand(item, action, runId),
    onMutate: () => cache.cancelQueries({ queryKey, exact: true }),
    onSuccess: data => cache.setQueryData(queryKey, data),
    onSettled: () => { void cache.invalidateQueries({ queryKey, exact: true }); },
  });
  const state = query.data;
  const active = isActive(state?.status);
  const canStart = !!state && !active && !command.isPending && !query.isError;
  const send = (action: SantaResearchAction) => command.mutate({ action, runId: state?.runId ?? null });
  const format = (score: number | null) => score === null ? "—" : score.toLocaleString(zh ? "zh-CN" : "en-US");
  const status = {
    idle: t("待启动", "Ready"),
    running: t("运行中", "Running"),
    stopping: t("停止中", "Stopping"),
    stopped: t("已停止", "Stopped"),
    completed: t("已完成", "Completed"),
    failed: t("失败", "Failed"),
  };
  const agentStatus = {
    waiting: t("等待", "Waiting"),
    running: t("运行中", "Running"),
    done: t("已完成", "Done"),
    failed: t("失败", "Failed"),
  };

  return <VPanel ariaLabel={t("I5 团队实验", "I5 team experiment")} className={styles.panel}>
    <div className={styles.header}>
      <div className={styles.row}>
        <h3 className={styles.title}>{t("I5 团队实验", "I5 team experiment")}</h3>
        {state && <VStatusChip role="status" tone={
          state.status === "failed" ? "danger" : active ? "accent" : "neutral"
        }>{status[state.status]}</VStatusChip>}
        {query.isPending && <span className={styles.hint}>{t("读取状态中", "Loading status")}</span>}
      </div>
      <div className={styles.row}>
        {active ? <VButton
          onPress={() => send("stop")}
          isDisabled={command.isPending || state?.status !== "running" || !state.runId}
        >{t("停止实验", "Stop experiment")}</VButton> : <>
          <VButton variant="primary" onPress={() => send("start_proxy")} isDisabled={!canStart}>
            {t("运行合成实验", "Run synthetic experiment")}
          </VButton>
          <VButton variant="secondary" onPress={() => send("start_dataset")} isDisabled={!canStart || !datasetVerified}>
            {t("运行题集实验", "Run dataset experiment")}
          </VButton>
        </>}
      </div>
    </div>
    {(query.isError || command.isError) && <p role="alert" className={styles.hint}>
      {query.isError ? t("无法读取实验状态", "Could not read experiment status") : t("实验指令未确认，请检查团队成员模型绑定和题集状态。", "Check team model bindings and the dataset before retrying.")}
    </p>}
    {!datasetVerified && !active && <p className={styles.hint}>{t("题集实验需要先核验 ZIP。", "Verify the ZIP to run a dataset experiment.")}</p>}
    {state && <div className={styles.body}>
      <div className={styles.row}>
        <VMetricChip label={t("轮次", "Round")} value={`${state.round} / ${state.roundLimit}`}/>
        <VMetricChip label={t("模型调用", "Model calls")} value={`${state.calls} / ${state.callLimit}`}/>
        {state.source && <VMetricChip label={t("题数", "Puzzles")} value={format(state.rows)}/>}
        {state.runId && state.tokens != null && <VMetricChip label={t("已核实用量", "Verified usage")} value={format(state.tokens) + " tokens"}/>}
        {state.runId && state.elapsedSeconds != null && <VMetricChip label={t("已用时", "Elapsed")} value={state.elapsedSeconds + " s"}/>}
        {state.model && <VMetricChip label={t("模型", "Model")} value={state.model}/>}
      </div>
      <ol className={styles.phases} aria-label={t("实验阶段", "Experiment phases")}>
        {phases.map(([phase, cn, en]) => <li
          key={phase}
          aria-current={state.phase === phase ? "step" : undefined}
          className={state.phase === phase ? styles.phaseCurrent : styles.phase}
        >{t(cn, en)}</li>)}
      </ol>
      <ul className={styles.agents} aria-label={t("团队进展", "Team progress")}>
        {roles.map(([role, cn, en]) => {
          const agent = state.agents.find(entry => entry.role === role);
          const progress = agent?.status ?? "waiting";
          return <li key={role} className={styles.agent}>
            <h4 className={styles.title}>{t(cn, en)}</h4>
            <VStatusChip tone={progress === "failed" ? "danger" : progress === "running" ? "accent" : "neutral"}>
              {agentStatus[progress as keyof typeof agentStatus] ?? progress}
            </VStatusChip>
            {agent?.note && <p className={styles.hint}>{agent.note}</p>}
          </li>;
        })}
      </ul>
      {state.source && <>
        <div className={styles.row}>
          <span className={styles.hint}>{t("总步数越低越好", "Lower total steps is better")}</span>
          <VMetricChip label={state.importedReference ? t("历史合成对照", "Prior synthetic run") : t("基线", "Baseline")} value={format(state.baseline)}/>
          {state.baseline != null && state.best != null && <VMetricChip label={t("累计节省", "Total steps saved")} value={format(state.baseline - state.best)}/>}
          <VMetricChip label={t("最佳", "Best")} value={format(state.best)}/>
          {state.source === "dataset" && <>
            <VMetricChip label={t("历史公榜第 794 名", "Historical public rank 794")} value={format(state.bronze)}/>
            {state.best !== null && <VMetricChip label={t("差距（最佳 − 参考）", "Gap (best − reference)")}
              value={format(state.best - state.bronze)}/>}
            <time className={styles.hint} dateTime={state.bronzeAt}>{state.bronzeAt.slice(0, 10)}</time>
          </>}
        </div>
        <p className={styles.hint}>{state.source === "proxy"
          ? t("1,000 道合成题，无法推算公榜排名。", "1,000 synthetic puzzles. Leaderboard rank cannot be inferred.")
          : t("已核验的本地题集，分数与差距仅供参考。", "Verified local dataset. Scores and gaps are for reference only.")}</p>
      </>}
      {state.rounds.length > 0 && <RoundScores rounds={state.rounds} rows={state.rows} t={t} format={format}/>}
      {state.reason && <p className={styles.hint}>{state.reason}</p>}
    </div>}
  </VPanel>;
}
