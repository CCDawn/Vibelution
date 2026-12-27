import "../../design/route-css/workbench-secondary.tailwind.css";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pause, Play, Square } from "lucide-react";
import { useState } from "react";
import { useSearchParams } from "react-router-dom";

import { openCompetition, readCompetition, readResearch, researchCommand, type Competition, type ResearchAction, type Trial } from "../../api/kaggle";
import { listTeamResearchProjects } from "../../api/researchProjectAgentTasks";
import { listTeams } from "../../api/teams";
import { VButton, VDenseOpsPage, VInput, VMetricChip, VPanel, VStatusChip, VStringSelect } from "../../components/vui";
import { useShellI18n } from "../../i18n/useShellI18n";

const panel = "grid min-w-0 content-start gap-3 p-4 text-vui-sm text-vui-fg-primary";
const note = "text-vui-fg-secondary leading-relaxed [overflow-wrap:anywhere]";
const row = "flex min-w-0 flex-wrap items-center gap-2";
const title = "m-0 text-vui-sm font-semibold";

const reasons: Record<string, [string, string]> = {
  budget_exhausted: ["已达到本次授权上限。", "Run budget reached."],
  operator_stop: ["操作员已停止本次研究。", "Stopped by operator."],
  plateau: ["连续三轮未改善，已停止探索。", "Stopped after three trials without improvement."],
  model_unavailable: ["模型不可用或返回格式无效，请检查 Codex 登录和服务。", "Check Codex sign-in and response format."],
  unknown_model_result: ["重启前的模型调用结果未知，已计入额度。", "Interrupted model call counted against budget."],
  verification_required: ["请核对比赛版本、审批记录与候选文件。", "Check version, approval and candidate integrity."],
  unbound_decision: ["模型返回的证据编号或题号不符。", "Model returned inconsistent evidence or targets."],
};

function TrialRow({ trial, zh }: { trial: Trial; zh: boolean }) {
  const d = trial.decision;
  const labels = zh ? {gain:"改善",flat:"持平",loss:"退步",failed:"作业失败"} :
    {gain:"Improved",flat:"Unchanged",loss:"Worse",failed:"Failed"};
  return (
    <VPanel ariaLabel={d.question} className={panel}>
      <div className={row}>
        <VStatusChip tone={trial.outcome === "gain" ? "success" : trial.failure ? "warning" : "neutral"}>
          {zh ? "第 " + trial.round + " 轮" : "Round " + trial.round}
          {" · "}{trial.outcome ? labels[trial.outcome] : trial.jobId ? (zh ? "计算中" : "Solving") : (zh ? "已计划" : "Planned")}
        </VStatusChip>
        {trial.score != null && <strong className="tabular-nums">{trial.score.toFixed(12)}</strong>}
        {trial.delta != null && <span className={note}>Δ {trial.delta.toPrecision(5)}</span>}
        {trial.failure && <span role="status">{trial.failure}</span>}
      </div>
      <h3 className={title}>{d.question}</h3>
      <p className={note}>{d.observation}</p>
      <p className={note}>{d.mechanism}</p>
      <details className={note}>
        <summary className="cursor-pointer font-medium">{zh ? "比较依据与后续行动" : "Evidence and next actions"}</summary>
        <div className="mt-2 grid gap-2">
          <p>{d.alternatives.join(" / ")}</p><p>{d.reason}</p><p>{d.change}</p>
          <p>{d.prediction} · {d.falsifier}</p>
          {trial.changedCount != null && <p>{zh ? "边长变化题数" : "Changed puzzles"} · {trial.changedCount}</p>}
          {d.validation === "paired" && trial.targetDelta != null && <p>{zh ? "目标题配对分差" : "Paired score difference"} · {trial.targetDelta.toPrecision(6)}</p>}
          <p>{zh ? "支持预测" : "If supported"} · {d.nextIfWin}</p>
          <p>{zh ? "未支持" : "Otherwise"} · {d.nextIfLoss}</p>
          <p>{trial.jobId} · {trial.codeSha256.slice(0, 12)}</p>
        </div>
      </details>
    </VPanel>
  );
}

function CampaignPanel({ item, zh }: { item: Competition; zh: boolean }) {
  const cache = useQueryClient();
  const key = ["kaggle", item.teamId, item.researchProjectId, item.campaignId, item.snapshotId];
  const query = useQuery({
    queryKey: key, queryFn: () => readResearch(item),
    refetchInterval: q => {
      const state = q.state.data;
      const draining = state?.status === "paused" && (state.thinking || state.pending?.jobId);
      return state?.status === "running" || draining ? 2000 : false;
    },
  });
  const s = query.data;
  const mutation = useMutation({
    mutationFn: async (action: ResearchAction) => {
      if (!s) throw new Error("Missing run");
      // The controller may have committed a decision since the last poll.
      // Never forward an operator command to a replacement series.
      const current = action === "start" ? s : await readResearch(item);
      if (current.runId !== s.runId) throw new Error("Run changed");
      return researchCommand(item, action, current.revision, crypto.randomUUID());
    },
    onMutate: async () => { await cache.cancelQueries({queryKey:key}); },
    onSuccess: data => cache.setQueryData(key,data),
    onError: () => { void query.refetch(); },
  });
  const labels = zh ? {idle:"待启动",running:"研究中",paused:"已暂停",stopped:"已停止",completed:"已结束",blocked:"需要处理"} :
    {idle:"Ready",running:"Running",paused:"Paused",stopped:"Stopped",completed:"Finished",blocked:"Blocked"};
  const busy = mutation.isPending;
  const budget = s?.budget;
  const rows = s ? [...s.history, ...(s.pending ? [s.pending] : [])].reverse() : [];
  return <>
    <VPanel ariaLabel={item.snapshot.slug} className={panel}>
      <div className={row}>
        <h2 className={title}>{item.snapshot.slug}</h2>
        {s && <VStatusChip tone={s.status==="blocked"?"warning":"neutral"}>{labels[s.status]}</VStatusChip>}
        {s?.thinking && s.status === "running" && <span role="status">{zh ? "AI 正在分析实验依据" : "Reviewing the evidence"}</span>}
      </div>
      <div className={row}>
        <VMetricChip label={zh ? "起始分数" : "Baseline"} value={(s?.baseline?.score ?? item.latest?.score)?.toFixed(12) ?? "—"} />
        <VMetricChip label={zh ? "本地最低分" : "Local best"} value={s?.best?.score.toFixed(12) ?? "—"} />
        <VMetricChip label={zh ? "已评测" : "Evaluated"} value={(s?.history.length ?? 0) + " / " + (budget?.rounds ?? 3)} />
        <VMetricChip label={zh ? "模型调用" : "Model calls"} value={(budget?.calls ?? 0) + " / " + (budget?.maxCalls ?? 4)} />
        {budget && <VMetricChip label={zh ? "已记录 CPU" : "Measured CPU"} value={(budget.cpuNs/1e9).toFixed(2)+" s"} />}
      </div>
      <p className={note}>{zh ? "分数越低越好。每次授权 3 轮，最多 4 次 Codex 调用，每轮最多 30 秒求解。只运行本地实验，不向 Kaggle 提交。" :
        "Lower is better. Each run allows 3 trials, up to 4 Codex calls and 30 solver seconds per trial. Local only. No submissions."}</p>
      {!item.latest && !s?.baseline && <p className={note}>{zh ? "暂无候选，将从网格基线起步。" : "A grid baseline will be used."}</p>}
      {!item.localScoring && <p role="alert">{zh ? "当前比赛或评分版本不支持本地实验。" : "Unsupported competition or scoring version."}</p>}
      {s?.reason && <p className={note}>{s.stopDecision?.reason ?? reasons[s.reason]?.[zh ? 0 : 1] ?? s.reason}</p>}
      {(mutation.isError || query.isError) && <p role="alert">{zh ? "无法更新课题，请核对权限或刷新状态。" : "Check permissions or refresh."}</p>}
      <div className={row}>
        {s && ["idle","completed","stopped"].includes(s.status) && <VButton variant="primary" icon={<Play size={15}/>} isDisabled={!item.localScoring || busy}
          onPress={()=>mutation.mutate("start")}>{zh ? "开始 3 轮实验" : "Start 3 trials"}</VButton>}
        {s?.status==="running" && <VButton icon={<Pause size={15}/>} isDisabled={busy} onPress={()=>mutation.mutate("pause")}>{zh ? "暂停" : "Pause"}</VButton>}
        {s && ["paused","blocked"].includes(s.status) && <VButton variant="primary" isDisabled={busy} onPress={()=>mutation.mutate("resume")}>{zh ? "恢复" : "Resume"}</VButton>}
        {s && ["running","paused","blocked"].includes(s.status) && <VButton variant="secondary" icon={<Square size={14}/>} isDisabled={busy} onPress={()=>mutation.mutate("stop")}>{zh ? "停止" : "Stop"}</VButton>}
        <VButton variant="secondary" onPress={()=>void query.refetch()} isDisabled={busy}>{zh ? "刷新状态" : "Refresh"}</VButton>
      </div>
    </VPanel>
    {rows.map(trial => <TrialRow key={trial.round} trial={trial} zh={zh}/>)}
  </>;
}

export function KaggleRoute() {
  const zh = useShellI18n().lang === "zh";
  const cache = useQueryClient();
  const [params,setParams] = useSearchParams();
  const [url,setUrl] = useState("");
  const teams = useQuery({queryKey:["kaggle-teams"],queryFn:()=>listTeams()});
  const teamId = params.get("teamId") || teams.data?.teams[0]?.teamId || "";
  const projects = useQuery({queryKey:["teams",teamId,"research-projects"],queryFn:()=>listTeamResearchProjects(teamId),enabled:!!teamId});
  const project = projects.data?.projects.find(p=>p.projectId===projects.data.activeProjectId);
  const researchProjectId = project?.projectId ?? "";
  const id = params.get("projectId")===researchProjectId ? params.get("campaign") : "";
  const scope = {teamId,researchProjectId};
  const campaign = useQuery({queryKey:["kaggle-campaign",teamId,researchProjectId,id],queryFn:()=>readCompetition(scope,id!),enabled:!!id});
  const open = useMutation({
    mutationFn:()=>openCompetition(scope,url.trim()),
    onSuccess: result => {
      cache.setQueryData(["kaggle-campaign",result.teamId,result.researchProjectId,result.campaignId],result);
      setParams({ teamId:result.teamId, projectId:result.researchProjectId, campaign:result.campaignId });
    },
  });
  return <VDenseOpsPage ariaLabel="Kaggle" eyebrow="Kaggle" title={zh ? "自主科研" : "Autonomous research"}
      meta={project?.name ?? (zh ? "选择科研团队" : "Select a research team")} bodyClassName="min-h-0 overflow-y-auto">
    <div className="mx-auto grid w-full max-w-5xl min-w-0 content-start gap-3 p-3">
      <VPanel ariaLabel={zh ? "比赛入口" : "Competition"} className={panel}>
        <div className="grid min-w-0 gap-2 md:grid-cols-[minmax(0,1fr)_minmax(0,2.6fr)_auto]">
          <VStringSelect ariaLabel={zh ? "团队" : "Team"} value={teamId} isDisabled={open.isPending}
            options={(teams.data?.teams ?? []).map(t=>({value:t.teamId,label:t.name}))} onValueChange={value=>setParams({teamId:value})}/>
          <VInput aria-label={zh ? "比赛链接" : "Competition URL"} placeholder={campaign.data?.snapshot.url || "https://www.kaggle.com/competitions/…"}
            value={url} onChange={event=>setUrl(event.target.value)} />
          <VButton onPress={()=>open.mutate()} isDisabled={!project || !url.trim() || open.isPending}>{zh ? "打开课题" : "Open competition"}</VButton>
        </div>
        {(open.isError || campaign.isError || projects.isError || teams.isError) && <p role="alert">{zh ? "请检查比赛链接、团队和项目权限。" : "Check the URL and project access."}</p>}
        {teams.data && !project && !projects.isLoading && <p className={note}>{zh ? "请先在团队中选择科研项目。" : "Select a research project in Teams first."}</p>}
        {(open.isPending || campaign.isFetching) && <p role="status">{zh ? "正在读取比赛资料…" : "Reading competition…"}</p>}
      </VPanel>
      {campaign.data && <CampaignPanel key={campaign.data.campaignId} item={campaign.data} zh={zh} />}
    </div>
  </VDenseOpsPage>;
}
