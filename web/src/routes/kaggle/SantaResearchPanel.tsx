import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  readSantaResearch, santaResearchCommand,
  type Competition, type SantaResearch, type SantaResearchAction, type SantaRoleModels,
} from "../../api/kaggle";
import { RoleModels } from "../teams/RoleModels";
import { useState, type ReactNode } from "react";
import { ArrowDownRight, Check, ChevronDown, ClipboardCheck, Clock3, CodeXml, Compass, FlaskConical, Layers3, LockKeyhole, Play, ScanSearch, Square } from "lucide-react";
import { VButton, VMetricChip, VPanel, VStatusChip } from "../../components/vui";
import { ResearchDashboard, type ResearchMember } from "../teams/ResearchDashboard";
import styles from "./SantaResearchPanel.styles";
import { num, useSantaResults } from "./SantaResults";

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

export function santaMembers(state: SantaResearch | undefined, t: Translate) {
  const agentStatus = {
    waiting: t("等待", "Waiting"),
    running: t("运行中", "Running"),
    done: t("已完成", "Done"),
    failed: t("失败", "Failed"),
  };

  const scouting = state?.agents.length === 4 &&
    ["method", "engineer", "critic", "lead"].every(key => state.agents.some(a => a.role === key));
  const members: ResearchMember[] = roles.map(([role, cn, en], i) => {
    const agent = state?.agents.find(entry => entry.role === role);
    const progress = agent?.status ?? "waiting";
    const task = scouting ? [
      t("查证论文与源码", "Verify papers and source code"), t("配置双路实验", "Configure both experiments"),
      t("检验假设和重复风险", "Challenge the hypothesis and novelty"), "",
      t("综合证据并设计新算法", "Synthesize findings and design algorithms"),
    ][i] : [
      t("提出新搜索策略", "Propose strategies"), t("设计对照实验", "Design experiments"),
      t("寻找反例", "Find counterexamples"), t("独立复核实验方案", "Review methods"),
      t("根据结果判断是否继续", "Decide whether to continue"),
    ][i];
    return {
      id: role,
      name: scouting && role === "method" ? t("调研员", "Research scout") : t(cn, en),
      icon: [FlaskConical, CodeXml, ScanSearch, ClipboardCheck, Compass][i],
      status: agentStatus[progress as keyof typeof agentStatus] ?? progress,
      tone: progress === "failed" ? "danger" : progress === "running" ? "accent" : progress === "done" ? "success" : "neutral",
      note: agent?.note || task,
      detail: agent?.modelId ? (agent.escalationReason ? t("已升级 · ", "Upgraded · ") : "") + agent.modelId : agent?.note ? task : undefined,
    };
  });
  return scouting ? members.filter(member => member.id !== "reviewer") : members;
}

export function SantaResearchPanel({ item, zh, datasetVerified, browser, files, projects }: {
  browser: ReactNode;
  files: ReactNode;
  projects?: () => void;
  item: Competition;
  zh: boolean;
  datasetVerified: boolean;
}) {
  const t: Translate = (cn, en) => zh ? cn : en;
  const [draft, setDraft] = useState<{ scope: string; models: SantaRoleModels }>();
  const scope = JSON.stringify([item.teamId, item.campaignId, item.snapshotId]);
  const models = draft?.scope === scope ? draft.models : {};
  const cache = useQueryClient();
  const queryKey = ["santa-research", item.teamId, item.researchProjectId, item.campaignId, item.snapshotId];
  const query = useQuery({
    queryKey,
    queryFn: () => readSantaResearch(item),
    refetchInterval: q => isActive(q.state.data?.status) ? 1500 : 15000,
  });
  const command = useMutation({
    mutationFn: ({ action, runId }: { action: SantaResearchAction; runId: string | null }) =>
      santaResearchCommand(item, action, runId, Object.keys(models).length ? models : undefined),
    onMutate: () => cache.cancelQueries({ queryKey, exact: true }),
    onSuccess: data => { cache.setQueryData(queryKey, data); setDraft(undefined); },
    onSettled: () => { void cache.invalidateQueries({ queryKey, exact: true }); },
  });
  const state = query.data;
  const active = isActive(state?.status);
  const policy = state?.nextDatasetPolicy;
  const conflictingModels = !!policy && Object.keys(models).length > 0;
  const datasetBlock = !datasetVerified ? t("题集实验需要先核验 ZIP。", "Verify the ZIP first.")
    : state?.datasetPolicyInvalid ? t("请先核对服务器上的题集策略。", "Check the dataset policy on the server.")
    : conflictingModels ? t("题集已绑定负责人，请先清除角色模型覆盖。", "Clear role overrides to use the assigned research lead.") : undefined;
  const canStart = !!state && state.submissionEligible === false && !active && !command.isPending && !query.isError;
  const send = (action: SantaResearchAction) => command.mutate({ action, runId: state?.runId ?? null });
  const { trend, records } = useSantaResults(state, t);
  const status = {
    idle: t("待启动", "Ready"),
    running: t("运行中", "Running"),
    stopping: t("停止中", "Stopping"),
    stopped: t("已停止", "Stopped"),
    completed: t("已完成", "Completed"),
    failed: t("失败", "Failed"),
  };
  const members = santaMembers(state, t);
  const index = phases.findIndex(([id]) => id === state?.phase);
  const title = t("切换比赛", "Switch competition");
  const dataset = state?.source === "dataset";
  return <ResearchDashboard zh={zh} label="Santa 2026" members={members} trend={trend} records={records}
    heading={<>
      <h1>{projects ? <VButton contentLayout="plain" variant="ghost" aria-label={title} onPress={projects}>
        Santa 2026<ChevronDown size={20}/>
      </VButton> : "Santa 2026"}</h1>
      {state && <VStatusChip role="status" tone={state.status === "failed" ? "danger" : active ? "accent" :
        state.status === "completed" ? "success" : "neutral"}>{status[state.status]}</VStatusChip>}
      {query.isPending && <span>{t("读取状态中", "Loading status")}</span>}
    </>}
    meta={<>
      <span><Layers3/>{dataset ? t("本地题集", "Local dataset") : t("合成题集", "Synthetic")}
        {state && (state.rows || !dataset) ? " · " + num(state.rows || 1000) + t(" 题", " puzzles") : ""}</span>
      <span><ArrowDownRight/>{t("总步数越低越好", "Lower is better")}</span>
      <span><LockKeyhole/>{t("不提交", "Submissions off")}</span>
    </>}
    actions={<>
      {active ? <VButton className={styles.cta} variant="secondary" icon={<Square size={14}/>}
        onPress={() => send("stop")} isDisabled={command.isPending || state?.status !== "running" || !state.runId}>
        {t("停止实验", "Stop experiment")}
      </VButton> : <VButton variant="primary" icon={<Play size={14} fill="currentColor"/>}
        onPress={() => send("start_proxy")} isDisabled={!canStart}>{t("运行合成实验", "Run synthetic experiment")}</VButton>}
      {browser}
    </>}
    progress={<>
      {(query.isError || command.isError) && <p role="alert">
        {query.isError ? t("无法读取实验状态", "Could not read experiment status") :
          t("实验指令未确认，请检查团队成员模型绑定和题集状态。", "Check team model bindings and dataset before retrying.")}
      </p>}
      {state?.runId && <VPanel className={styles.timeline} ariaLabel={t("本批进度", "Batch progress")}>
        <div className={styles.runMeta}>
          <b>{t("轮次", "Round")} {state.round} / {state.roundLimit}</b>
          <span>{state.model}</span>
          {state.tokens != null && <span>{num(state.tokens)} tokens</span>}
          {state.elapsedSeconds != null && <span><Clock3 size={14}/>{state.elapsedSeconds} s</span>}
        </div>
        <ol aria-label={t("实验阶段", "Experiment phases")}>
          {phases.map(([id, cn, en], i) => {
            const done = state.status === "completed" || (i < index && active && state.phase !== "done");
            return <li key={id} aria-current={i === index ? "step" : undefined}
              className={done ? styles.finished : i === index ? styles.current : ""}>
              <i aria-hidden="true">{done ? <Check size={13}/> : null}</i>{t(cn, en)}
            </li>;
          })}
        </ol>
      </VPanel>}
      {state?.reason && <p role="status">{state.reason}</p>}
      {dataset && state && <div className={styles.reference}>
        <VMetricChip label={t("历史公榜第 794 名", "Historical public rank 794")} value={num(state.bronze)}/>
        {!state.blindRows && state.best !== null && <VMetricChip label={t("差距（最佳 − 参考）", "Gap (best − reference)")} value={num(state.best - state.bronze)}/>}
        <time dateTime={state.bronzeAt}>{state.bronzeAt.slice(0, 10)}</time>
      </div>}
    </>}
    usage={state ? { label: t("模型调用", "Model calls"), used: state.calls, limit: state.callLimit } : undefined}
    aside={<>
      {!active && !command.isPending && <RoleModels key={scope} zh={zh} value={models}
        roles={roles.map(([id, cn, en]) => ({ id, label: t(cn, en) }))}
        onApply={next => setDraft({ scope, models: next })}/>}
      {files}
      {!active && policy && <div className={styles.reference}>
        <span>{t("下次题集实验", "Next dataset run")} · {policy.blindRows
          ? t(`盲测 ${policy.blindRows} 题`, `Blind test · ${policy.blindRows}`)
          : t("常规", "Regular")}</span>
        <span>{policy.lead} · {policy.solver === "builtin" ? t("内置算法", "Built-in")
          : policy.solver === "cpp" ? "C++" : "Python"}</span>
      </div>}
      {!active && conflictingModels && <VButton variant="ghost" onPress={() => setDraft(undefined)}>
        {t("清除本次模型覆盖", "Clear model overrides")}
      </VButton>}
      {!active && <VButton variant="secondary" onPress={() => send("start_dataset")} isDisabled={!canStart || !!datasetBlock}
        disabledReason={datasetBlock}>
        {t("运行题集实验", "Run dataset experiment")}
      </VButton>}
      {projects && <VButton variant="ghost" className={styles.new} onPress={projects}>{t("＋ 添加比赛", "+ Add competition")}</VButton>}
    </>}/>;
}
