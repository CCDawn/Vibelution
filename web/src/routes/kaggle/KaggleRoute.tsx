import "../../design/route-css/workbench-secondary.tailwind.css";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Pause, Play, Square } from "lucide-react";
import { useState } from "react";
import { Navigate, useSearchParams } from "react-router-dom";

import { kaggleTeamId, filingCommand, openCompetition, readCompetition, readResearch, readSubmissions, researchCommand, type Competition, type Filing, type FilingAction, type ResearchAction, type Trial } from "../../api/kaggle";
import { listTeamResearchProjects } from "../../api/researchProjectAgentTasks";
import { listTeams } from "../../api/teams";
import { VButton, VDenseOpsPage, VInput, VMetricChip, VPanel, VStatusChip, VStringSelect } from "../../components/vui";
import { useShellI18n } from "../../i18n/useShellI18n";
import styles from "./KaggleRoute.styles";
import { SquaresCouncilPanel, squaresCodeBudget, squaresCouncilBudget, squaresEvolutionBudget } from "./SquaresCouncilPanel";
import { ServerBrowser } from "./ServerBrowser";

const reasons: Record<string, [string, string]> = {
  native_usage_unknown: ["原生任务没有可核对的用量回执，已暂停。请检查模型服务，确认后停止本次运行。", "Usage receipt missing. Check the model service before ending this run."],
  native_turn_failed: ["负责人会话未完成，请检查模型配置。","Check the lead model settings."],
  native_invalid_decision: ["负责人返回的方案格式无效，本轮未派发实验。","Invalid research proposal. No experiment started."],
  native_verification_required: ["原生任务需要核对，请查看成员状态。","Check the native task and team member."],
  native_requires_text_only: ["科研负责人需要使用无工具、禁止委派的配置。","The lead needs a text-only policy."],
  native_model_fallback_enabled: ["请为负责人指定单一模型，关闭备用模型。","The lead requires a single model without fallback."],
  native_lead_missing: ["团队中缺少科研负责人。","Research lead missing."],
  native_config_missing: ["请在团队成员设置中为科研负责人绑定可用的对话模型。","Bind a dialogue model to the research lead."],
  native_provider_disabled: ["请启用科研负责人的模型服务。","Enable the lead model provider."],
  budget_exhausted: ["已达到本次授权上限。", "Run budget reached."],
  operator_stop: ["操作员已停止本次研究。", "Stopped by operator."],
  plateau: ["连续三轮未改善，已停止探索。", "Stopped after three trials without improvement."],
  model_unavailable: ["模型不可用或返回格式无效，请检查 Codex 登录和服务。", "Check Codex sign-in and response format."],
  unknown_model_result: ["重启前的模型调用结果未知，已计入额度。", "Interrupted model call counted against budget."],
  verification_required: ["请核对比赛版本、审批记录与候选文件。", "Check version, approval and candidate integrity."],
  score_discrepancy: ["公开分超出本地显示误差，已暂停。请先核对文件和评分版本。", "Public score mismatch. Check the file and scoring version."],
  unbound_decision: ["模型返回的证据编号或题号不符。", "Model returned inconsistent evidence or targets."],
};

const councilReasons: Record<string, [string, string]> = {
  native_team_mismatch: ["请检查五个原生角色是否由不同成员担任，并使用同一模型。", "Assign the five native roles to distinct members using the same model."],
  native_turn_failed: ["当前角色的会话未完成，请检查其模型配置。", "The current role’s session did not finish. Check its model settings."],
  native_invalid_decision: ["当前角色的回答未通过验证，本轮未派发实验。", "The current role’s answer failed validation. No experiment started this round."],
  native_requires_text_only: ["五个角色都需要使用无工具、禁止委派的配置。", "All five roles require a text-only policy with delegation disabled."],
  native_model_fallback_enabled: ["请为五个角色分别指定单一模型，关闭备用模型。", "Configure each role with one model and disable fallback."],
  native_config_missing: ["请在团队设置中为五个角色绑定可用的对话模型。", "Bind an available dialogue model to each of the five roles in team settings."],
};

function TrialRow({ trial, zh }: { trial: Trial; zh: boolean }) {
  const d = trial.decision;
  const labels = zh ? {gain:"改善",flat:"持平",loss:"退步",failed:"作业失败"} :
    {gain:"Improved",flat:"Unchanged",loss:"Worse",failed:"Failed"};
  return (
    <VPanel ariaLabel={d.question} className={styles.panel}>
      <div className={styles.row}>
        <VStatusChip tone={trial.outcome === "gain" ? "success" : trial.failure ? "warning" : "neutral"}>
          {zh ? "第 " + trial.round + " 轮" : "Round " + trial.round}
          {" · "}{trial.outcome ? labels[trial.outcome] : trial.jobId ? (zh ? "计算中" : "Solving") : (zh ? "已计划" : "Planned")}
        </VStatusChip>
        {trial.score != null && <strong className={styles.score}>{trial.score.toFixed(12)}</strong>}
        {trial.delta != null && <span className={styles.note}>Δ {trial.delta.toPrecision(5)}</span>}
        {trial.failure && <span role="status">{trial.failure==="invalid_output" && zh ? "候选不合规，未计分" : trial.failure}</span>}
      </div>
      <h3 className={styles.title}>{d.question}</h3>
      <p className={styles.note}>{d.observation}</p>
      <p className={styles.note}>{d.mechanism}</p>
      {trial.officialFeedback && <p className={styles.note}>
        {zh ? "参考回分" : "Score used"} #{trial.officialFeedback.ref} · {trial.officialFeedback.publicScore}
      </p>}
      {trial.promotionBlocked && <p role="alert">{zh ? "回分异常，保留此前候选。" : "Score mismatch. Previous candidate retained."}</p>}
      <details className={styles.note}>
        <summary className={styles.summary}>{zh ? "比较依据与后续行动" : "Evidence and next actions"}</summary>
        <div className={styles.evidence}>
          <p>{d.alternatives.join(" / ")}</p><p>{d.reason}</p><p>{d.change}</p>
          <p>{d.prediction} · {d.falsifier}</p>
          {trial.changedCount != null && <p>{zh ? "边长变化题数" : "Changed puzzles"} · {trial.changedCount}</p>}
          {d.validation === "paired" && trial.targetDelta != null && <p>{zh ? "目标题配对分差" : "Paired score difference"} · {trial.targetDelta.toPrecision(6)}</p>}
          <p>{zh ? "支持预测" : "If supported"} · {d.nextIfWin}</p>
          <p>{zh ? "未支持" : "Otherwise"} · {d.nextIfLoss}</p>
          {trial.nativeReceipt && <p>{zh ? "负责人会话" : "Lead session"} · {trial.nativeReceipt.modelId} · {trial.nativeReceipt.sessionId} / {trial.nativeReceipt.turnId}</p>}
          {trial.verificationRunId && <p>{zh ? "工作流复核通过" : "Workflow verified"} · {trial.verificationRunId}</p>}
          <p>{trial.jobId} · {trial.codeSha256.slice(0, 12)}</p>
        </div>
      </details>
    </VPanel>
  );
}

const filingLabels: Record<Filing["status"], [string, string]> = {
  prepared: ["待确认", "Awaiting confirmation"], sending: ["正在上传", "Sending"],
  revoked: ["已撤回", "Revoked"], unknown: ["待对账，禁止重传", "Unresolved, do not resend"],
  pending: ["等待评分", "Awaiting score"], failed: ["评分失败", "Scoring failed"],
  rejected: ["提交被拒", "Rejected"], scored: ["评分一致", "Scores agree"], mismatch: ["分数不一致", "Score mismatch"],
};

function SubmissionPanel({item, zh, candidate}: {item: Competition; zh: boolean; candidate?: string}) {
  const {snapshot} = item;
  const hidden = snapshot.slug === "playground-series-s6e12";
  const query = useQuery({
    queryKey: ["kaggle-submissions", item.teamId, item.researchProjectId, item.campaignId],
    queryFn: () => readSubmissions(item),
    refetchInterval: q => q.state.data?.records.some(r => ["sending","pending","unknown"].includes(r.status)) ? 6000 : false,
  });
  const mutation = useMutation({
    mutationFn: (intent: FilingAction) => filingCommand(item,intent), retry: false,
    onSettled: () => { void query.refetch(); },
  });
  const records = query.data?.records ?? [];
  const busy = mutation.isPending;
  const simulated = mutation.data?.source === "simulation" ? mutation.data : undefined;
  const enabled = query.data?.configured && !hidden;
  const blocked = records.some(r => ["unknown","sending","pending","mismatch"].includes(r.status)
    || (r.status === "prepared" ? r.expiresAt * 1000 > Date.now() : r.csvSha256 === candidate && r.status !== "revoked"));
  const title = hidden ? "Predicting Employee Attrition" : (zh ? "提交与回分" : "Submissions and scores");
  return <VPanel ariaLabel={title} className={styles.panel}>
    <div className={styles.row}>
      <h2 className={styles.title}>{title}</h2>
      <VStatusChip tone="neutral">{enabled ? (zh ? "逐次确认" : "Confirm each upload") : (zh ? "仅模拟" : "Simulation only")}</VStatusChip>
    </div>
    <div className={styles.row}>
      {hidden && <VMetricChip label={zh ? "评分指标" : "Metric"} value="ROC AUC" />}
      <VMetricChip label={zh ? "参赛状态" : "Entry"} value={snapshot.userHasEntered == null ? "—" : snapshot.userHasEntered ? (zh ? "已报名" : "Entered") : (zh ? "未报名" : "Not entered")} />
      <VMetricChip label={zh ? "快照剩余额度" : "Quota at capture"} value={String(snapshot.numAllowedNow ?? "—")} />
      {snapshot.deadline && <VMetricChip label={zh ? "截止时间（北京）" : "Deadline (UTC)"} value={new Date(snapshot.deadline).toLocaleString(zh ? "zh-CN" : "en-GB", {timeZone:zh ? "Asia/Shanghai" : "UTC",hour12:false})} />}
    </div>
    <p className={styles.note}>{hidden
      ? (zh ? "预测员工流失概率，分数越高越好。使用比赛页面的 3 行示例和模拟标签演练回分，未读取训练集或隐藏标签。" : "Higher is better. Uses three sample rows with synthetic labels. No training data or hidden labels.")
      : (zh ? "预检会复算已验收的最佳候选。确认只提交一次，结果未知时只能查分。保留最后一次额度与截止前 15 分钟。" : "Preflight verifies the reviewed best CSV. Confirm once. Uncertain results are read-only. The last slot and final 15 minutes are reserved.")}</p>
    <div className={styles.row}>
      <VButton variant="secondary" isDisabled={busy || (!hidden && !candidate)}
        onPress={() => mutation.mutate({action:"simulate",csvSha256:candidate})}>{zh ? "模拟回分" : "Simulate scoring"}</VButton>
      {enabled && candidate && !blocked && <VButton isDisabled={busy} onPress={() => mutation.mutate({action:"prepare",csvSha256:candidate,intentId:crypto.randomUUID().replaceAll("-","")})}>
        {zh ? "预检最佳候选" : "Check best candidate"}</VButton>}
    </div>
    {simulated && (hidden || simulated.csvSha256 === candidate) && <div className={styles.message} role="status">
      <strong>{zh ? "模拟分数" : "Simulated score"} · {simulated.publicScore}</strong>
      <p>{zh ? simulated.next : "Local simulation only. Excluded from the leaderboard and research history."}</p>
      <p>{zh ? "未提交，不占额度，不进入正式研究记录。" : "No upload or quota used."}</p>
    </div>}
    {(mutation.isError || query.isError) && <p role="alert">{zh ? "请核对参赛资格、额度、候选版本及最新回执，勿重复提交。" : "Check entry, quota, version and receipt before proceeding."}</p>}
    {records.map(record => <div key={record.intentId} className={styles.message}>
      <div className={styles.row}>
        <VStatusChip tone={record.status === "scored" ? "success" : "neutral"}>{filingLabels[record.status][zh?0:1]}</VStatusChip>
        {record.ref && <strong>#{record.ref}</strong>}
        {record.publicScore && <span>{zh ? "公开分" : "Public"} {record.publicScore}</span>}
        <span>{zh ? "本地分" : "Local"} {record.localScore.toFixed(12)}</span>
      </div>
      <p className={styles.note}>SHA-256 · {record.csvSha256}</p>
      {record.status==="mismatch" && <p role="alert">{zh ? "差异超出显示精度，已暂停后续提交。" : "Outside display precision. Further submissions paused."}</p>}
      {record.status==="prepared" && <>
        <p>{zh ? "确认将占用一次正式提交额度。预检 5 分钟有效。" : "Uses one real submission. Preflight expires in five minutes."}</p>
        <div className={styles.row}>
          <VButton variant="primary" isDisabled={busy || !enabled || candidate!==record.csvSha256 || Date.now()>=record.expiresAt*1000}
            onPress={()=>mutation.mutate({action:"confirm",record})}>{zh ? "确认正式提交一次" : "Confirm one live submission"}</VButton>
          <VButton variant="secondary" isDisabled={busy} onPress={()=>mutation.mutate({action:"revoke",record})}>{zh ? "撤回预检" : "Revoke"}</VButton>
        </div>
      </>}
      {["unknown","pending"].includes(record.status) && <VButton isDisabled={!enabled || busy}
        onPress={()=>mutation.mutate({action:"reconcile",record})}>{zh ? "核对原提交" : "Check original submission"}</VButton>}
    </div>)}
  </VPanel>;
}

export function CampaignPanel({ item, zh }: { item: Competition; zh: boolean }) {
  const cache = useQueryClient();
  const key = ["kaggle", item.teamId, item.researchProjectId, item.campaignId, item.snapshotId];
  const query = useQuery({
    queryKey: key, queryFn: () => readResearch(item),
    refetchInterval: q => {
      const state = q.state.data;
      const candidates = state?.council?.rounds.at(-1)?.candidates;
      const draining = state?.status === "paused" && (state.thinking || state.pending?.jobId ||
        candidates?.A?.status === "running" || candidates?.B?.status === "running");
      return state?.status === "running" || draining ? 2000 : 15000;
    },
  });
  const s = query.data;
  const mutation = useMutation({
    mutationFn: async (action: ResearchAction) => {
      if (!s) throw new Error("Missing run");
      // The controller may have committed a decision since the last poll.
      // Never forward an operator command to a replacement series.
      const starting = action === "start" || action === "start_team" || action === "start_code" || action === "start_evolution";
      const current = starting ? s : await readResearch(item);
      if (current.runId !== s.runId) throw new Error("Run changed");
      return researchCommand(item, action, current.revision, crypto.randomUUID());
    },
    onMutate: async () => { await cache.cancelQueries({queryKey:key}); },
    onSuccess: data => { cache.setQueryData(key,data); void query.refetch(); },
    onError: () => { void query.refetch(); },
  });
  const labels = zh ? {idle:"待启动",running:"研究中",paused:"已暂停",stopped:"已停止",completed:"已结束",blocked:"需要处理"} :
    {idle:"Ready",running:"Running",paused:"Paused",stopped:"Stopped",completed:"Finished",blocked:"Blocked"};
  const busy = mutation.isPending;
  const native = item.teamId === kaggleTeamId;
  const nativeSquares = native && item.snapshot.slug === "squares-in-squares";
  const council = nativeSquares ? s?.council : undefined;
  const codeMode = council?.mode === "code";
  const evolution = council?.evolution === true;
  const baseline = (codeMode ? council.startScore : undefined) ?? s?.baseline?.score;
  const canStart = s && ["idle","completed","stopped"].includes(s.status);
  const startDisabled = !item.localScoring || busy || Boolean(s?.leadBlocker || s?.nativeDecision) || (native && !s?.leadModel);
  const budget = s?.budget;
  const showRunMetrics = !nativeSquares || (s && s.status !== "idle");
  const callsLabel = council
    ? (zh ? "团队模型调用" : "Team model calls")
    : nativeSquares ? (zh ? "单独实验模型调用" : "Solo model calls") : (zh ? "模型调用" : "Model calls");
  const reason = s?.reason ? (council ? councilReasons[s.reason] : undefined) ?? reasons[s.reason] : undefined;
  const commandReason = mutation.error instanceof Error &&
    (mutation.variables === "start_team" || mutation.variables === "start_code" || mutation.variables === "start_evolution")
    && Object.hasOwn(councilReasons, mutation.error.message) ? councilReasons[mutation.error.message] : undefined;
  const model = s?.nativeDecision?.modelId || s?.leadModel || s?.nativeReceipts?.at(-1)?.modelId;
  const rows = s ? [...s.history, ...(s.pending ? [s.pending] : [])].reverse() : [];
  return <>
    <VPanel ariaLabel={item.snapshot.slug} className={styles.panel}>
      <div className={styles.row}>
        <h2 className={styles.title}>{native ? "Squares in Squares" : item.snapshot.slug}</h2>
        {s && <VStatusChip tone={s.status==="blocked"?"warning":"neutral"}>{labels[s.status]}</VStatusChip>}
        {!council && s?.thinking && s.status === "running" && <span role="status">{zh ? "AI 正在分析实验依据" : "Reviewing the evidence"}</span>}
      </div>
      <div className={styles.row}>
        <VMetricChip label={zh ? "起始分数" : "Baseline"} value={(baseline ?? item.latest?.score)?.toFixed(council ? 6 : 12) ?? "—"} />
        <VMetricChip label={council ? (zh ? "团队最佳" : "Team best") : (zh ? "本地最低分" : "Local best")} value={s?.best?.score.toFixed(council ? 6 : 12) ?? "—"} />
        {showRunMetrics && <>
          <VMetricChip label={evolution ? (zh ? "当前轮次" : "Current round")
            : council ? (zh ? "已配对轮次" : "Paired rounds") : (zh ? "已评测" : "Evaluated")}
            value={(evolution ? council?.rounds.at(-1)?.round ?? 0
              : council ? council.rounds.filter(round => round.adaptive && round.fixed).length : s?.history.length ?? 0)
              + " / " + (budget?.rounds ?? 3)} />
          <VMetricChip label={callsLabel} value={(budget?.calls ?? 0) + " / " + (budget?.maxCalls ?? (council ? 20 : 4))} />
          {budget && <VMetricChip label={zh ? "已记录 CPU" : "Measured CPU"} value={(budget.cpuNs/1e9).toFixed(2)+" s"} />}
        </>}
      </div>
      {native && !council && model && <p className={styles.note}>{zh ? "科研负责人" : "Research lead"} · {model}
        {budget && " · "+(budget.inputTokens+budget.outputTokens).toLocaleString()+" tokens"}</p>}
      {s?.leadBlocker && <p role="alert">{(reasons[s.leadBlocker] ?? reasons.native_config_missing)[zh?0:1]}</p>}
      {nativeSquares && council && <details>
        <summary className={styles.summary}>{zh ? "实验预算与规则 · 仅本地，零提交" : "Limits and rules · Local only"}</summary>
        <p className={styles.note}>{evolution ? squaresEvolutionBudget(zh) : squaresCouncilBudget(zh)}</p>
        {canStart && <p className={styles.note}>{zh?"负责人单独实验每次最多 3 轮、4 次决策，每轮求解 30 秒。":"Solo mode allows 3 rounds, 4 decisions, 30 seconds per solve."}</p>}
      </details>}
      {nativeSquares && !council && canStart && <p className={styles.note}>{squaresCouncilBudget(zh)}</p>}
      {nativeSquares && (canStart || (codeMode && !evolution)) && <p className={styles.note}>{squaresCodeBudget(zh)}</p>}
      {nativeSquares && canStart && !evolution && <p className={styles.note}>{squaresEvolutionBudget(zh)}</p>}
      {!council && <p className={styles.note}>{zh
        ? `${nativeSquares ? "负责人单独实验：" : ""}分数越低越好。每次授权 3 轮，最多 4 次模型决策，每轮最多 30 秒求解。只运行本地实验，不向 Kaggle 提交。`
        : `${nativeSquares ? "Solo lead experiment: " : ""}Lower is better. Each run allows 3 trials, up to 4 model decisions and 30 solver seconds per trial. Local only. No submissions.`}</p>}
      {!item.latest && baseline == null && <p className={styles.note}>{zh ? "暂无候选，将从网格基线起步。" : "A grid baseline will be used."}</p>}
      {!item.localScoring && <p role="alert">{zh ? "当前比赛或评分版本不支持本地实验。" : "Unsupported competition or scoring version."}</p>}
      {s?.reason && !(council && s.status==="completed" && s.reason==="budget_exhausted") && <p className={styles.note}>{s.stopDecision?.reason ?? reason?.[zh ? 0 : 1] ?? s.reason}</p>}
      {(mutation.isError || query.isError) && <p role="alert">
        {commandReason?.[zh ? 0 : 1] ?? (zh ? "无法更新课题，请核对权限或刷新状态。" : "Check permissions or refresh.")}
      </p>}
      <div className={styles.row}>
        {canStart && nativeSquares && <VButton variant="primary" icon={<Play size={15}/>} isDisabled={startDisabled}
          onPress={()=>mutation.mutate("start_team")}>{zh ? "开始团队实验" : "Start team experiment"}</VButton>}
        {canStart && nativeSquares && <VButton variant="secondary" icon={<Play size={15}/>} isDisabled={startDisabled}
          onPress={()=>mutation.mutate("start_code")}>{zh ? "开始 AI 编写算法" : "Start AI algorithm development"}</VButton>}
        {canStart && nativeSquares && <VButton variant="secondary" icon={<Play size={15}/>} isDisabled={startDisabled}
          onPress={()=>mutation.mutate("start_evolution")}>{zh ? "开始算法进化" : "Start algorithm evolution"}</VButton>}
        {canStart && <VButton variant={nativeSquares ? "secondary" : "primary"} icon={<Play size={15}/>} isDisabled={startDisabled}
          onPress={()=>mutation.mutate("start")}>{nativeSquares
            ? (zh ? "负责人单独实验" : "Lead-only experiment")
            : (zh ? "开始 3 轮实验" : "Start 3 trials")}</VButton>}
        {s?.status==="running" && <VButton icon={<Pause size={15}/>} isDisabled={busy} onPress={()=>mutation.mutate("pause")}>{zh ? "暂停" : "Pause"}</VButton>}
        {s && s.reason !== "native_usage_unknown" && ["paused","blocked"].includes(s.status) && <VButton variant="primary" isDisabled={busy} onPress={()=>mutation.mutate("resume")}>{zh ? "恢复" : "Resume"}</VButton>}
        {s && ["running","paused","blocked"].includes(s.status) && <VButton variant="secondary" icon={<Square size={14}/>} isDisabled={busy} onPress={()=>mutation.mutate("stop")}>{zh ? "停止" : "Stop"}</VButton>}
        <VButton variant="secondary" onPress={()=>void query.refetch()} isDisabled={busy}>{zh ? "刷新状态" : "Refresh"}</VButton>
      </div>
    </VPanel>
    {item.teamId !== kaggleTeamId && item.localScoring && <SubmissionPanel item={item} zh={zh}
      candidate={s?.status === "completed" && s.best?.jobId ? s.best.csvSha256 : undefined}/>}
    {council && s
      ? <SquaresCouncilPanel key={s.runId} item={item} runId={s.runId} baseline={baseline} council={council} status={s.status}
        decision={s.nativeDecision} receipts={s.nativeReceipts} zh={zh} />
      : rows.map(trial => <TrialRow key={trial.round} trial={trial} zh={zh}/>)}
  </>;
}

export function KaggleRoute() {
  const [params] = useSearchParams();
  const team = params.get("teamId");
  if (!team || team === kaggleTeamId) {
    const next = new URLSearchParams({teamId:kaggleTeamId,teamView:"research"});
    const campaign = params.get("campaign"), project = params.get("projectId");
    if (campaign && project) {
      next.set("kgCampaign", campaign);
      next.set("kgProject", project);
    }
    return <Navigate replace to={"/teams?" + next} />;
  }
  return <LegacyKaggleRoute />;
}

function LegacyKaggleRoute() {
  const zh = useShellI18n().lang === "zh";
  const cache = useQueryClient();
  const [params,setParams] = useSearchParams();
  const [url,setUrl] = useState("");
  const teams = useQuery({queryKey:["kaggle-teams"],queryFn:()=>listTeams()});
  const teamId = params.get("teamId") || "";
  const projects = useQuery({queryKey:["teams",teamId,"research-projects"],queryFn:()=>listTeamResearchProjects(teamId),enabled:!!teamId});
  const project = projects.data?.projects.find(p=>p.projectId===(params.get("projectId") || projects.data.activeProjectId));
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
      actions={<ServerBrowser zh={zh} competitionUrl={url || campaign.data?.snapshot.url || ""}/>}
      meta={project?.name ?? (zh ? "选择科研团队" : "Select a research team")} bodyClassName={styles.body}>
    <div className={styles.content}>
      <VPanel ariaLabel={zh ? "比赛入口" : "Competition"} className={styles.panel}>
        <div className={styles.entry}>
          <VStringSelect ariaLabel={zh ? "团队" : "Team"} value={teamId} isDisabled={open.isPending}
            options={(teams.data?.teams ?? []).map(t=>({value:t.teamId,label:t.name}))} onValueChange={value=>setParams({teamId:value})}/>
          <VInput aria-label={zh ? "比赛链接" : "Competition URL"} placeholder={campaign.data?.snapshot.url || "https://www.kaggle.com/competitions/…"}
            value={url} onChange={event=>setUrl(event.target.value)} />
          <VButton onPress={()=>open.mutate()} isDisabled={!project || !url.trim() || open.isPending}>{zh ? "打开课题" : "Open competition"}</VButton>
        </div>
        {(open.isError || campaign.isError || projects.isError || teams.isError) && <p role="alert">{zh ? "请检查比赛链接、团队和项目权限。" : "Check the URL and project access."}</p>}
        {teams.data && !project && !projects.isLoading && <p className={styles.note}>{zh ? "请先在团队中选择科研项目。" : "Select a research project in Teams first."}</p>}
        {(open.isPending || campaign.isFetching) && <p role="status">{zh ? "正在读取比赛资料…" : "Reading competition…"}</p>}
      </VPanel>
      {campaign.data && (campaign.data.snapshot.slug === "playground-series-s6e12"
        ? <SubmissionPanel key={campaign.data.snapshotId} item={campaign.data} zh={zh} />
        : <CampaignPanel key={campaign.data.snapshotId} item={campaign.data} zh={zh} />)}
    </div>
  </VDenseOpsPage>;
}
