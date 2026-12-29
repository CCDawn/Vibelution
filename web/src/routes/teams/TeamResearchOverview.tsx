import { useQuery, type UseQueryResult } from "@tanstack/react-query";
import { useEffect, useRef, type ReactNode } from "react";

import { isFetchJsonHttpError, listAutonomousResearchRuns, type RunView } from "../../api/autonomousResearch";
import { kaggleTeamId, listKaggleProjects, readSantaResearch, readSquaresObservation, type KaggleProject, type SantaResearch, type SquaresObservation } from "../../api/kaggle";
import { listResearchWorkflowRuns, type WorkflowRunRecord } from "../../api/research-workflow/catalog";
import { getTeamResearchLedgerWorkflow } from "../../api/teamResearchLedger";
import type { AgentInstance, Team } from "../../api/types";
import { VButton, VPanel, VStateSurface, VStatusChip, type VStatusTone } from "../../components/vui";
import { ResearchCompetitionActivity, ResearchLedgerActivity } from "./ResearchActivity";
import { SantaComparison } from "./ResearchOverviewComparison";
import { TeamResearchDashboard } from "./TeamResearchDashboard";
import { ResearchDashboard } from "./ResearchDashboard";
import { santaMembers } from "../kaggle/SantaResearchPanel";
import { useSantaResults } from "../kaggle/SantaResults";
import { teamResearchLedgerQueryKey, TEAM_RESEARCH_LEDGER_POLL_INTERVAL_MS } from "./TeamResearchLedger";
import styles from "./TeamResearchOverview.styles";
import { FormalResearchProgress } from "./autonomous/FormalResearchProgress";
import { ResearchComparison } from "./autonomous/ResearchComparison";
import { researchCopy } from "./autonomous/researchCopy";

const RUN_LIMIT = 5;
const POLL_MS = 30_000;
const ACTIVE_RESEARCH_POLL_MS = 3_000;
const queryOptions = { staleTime: POLL_MS, refetchInterval: POLL_MS, retry: false } as const;
type Text = (zh: string, en: string) => string;

const statusCopy: Record<string, [string, string, VStatusTone]> = {
  queued: ["等待开始", "Queued", "neutral"],
  draft: ["草稿", "Draft", "neutral"],
  planned: ["待计划", "Planned", "neutral"],
  idle: ["尚未运行", "Not started", "neutral"],
  running: ["进行中", "Running", "accent"],
  stopping: ["停止中", "Stopping", "warning"],
  paused: ["已暂停", "Paused", "warning"],
  blocked: ["受阻", "Blocked", "warning"],
  waiting_human: ["等待人工", "Waiting for input", "warning"],
  awaiting_review: ["待复核", "Awaiting review", "warning"],
  reviewing: ["复核中", "In review", "accent"],
  completed: ["已完成", "Completed", "success"],
  succeeded: ["成功", "Succeeded", "success"],
  failed: ["失败", "Failed", "danger"],
  stopped: ["已停止", "Stopped", "neutral"],
  cancelled: ["已取消", "Cancelled", "neutral"],
  waiting: ["等待中", "Waiting", "neutral"],
  pending: ["等待中", "Pending", "neutral"],
  ready: ["就绪", "Ready", "success"],
  done: ["已完成", "Done", "success"],
  active: ["可用", "Available", "success"],
  stale: ["不可用", "Unavailable", "warning"],
};

function Status({ status, text }: { status: string; text: Text }) {
  const copy = statusCopy[status];
  return <VStatusChip tone={copy?.[2] ?? "neutral"}>{copy ? text(copy[0], copy[1]) : status}</VStatusChip>;
}

type SourceProps<T> = {
  query: UseQueryResult<T>;
  text: Text;
  children: (data: T) => ReactNode;
};

function SourceResult<T>({ query, text, children }: SourceProps<T>) {
  if (query.isError) {
    const code = isFetchJsonHttpError(query.error) ? query.error.status : undefined;
    const denied = code === 401 || code === 403;
    const unavailable = code === 404 || code === 503;
    return <VStateSurface density="compact" tone={denied || unavailable ? "unavailable" : "error"}
      title={denied ? text("权限不足", "Access denied")
        : unavailable ? text("来源不可用", "Source unavailable") : text("读取失败", "Could not load")} />;
  }
  if (query.data === undefined) {
    return <VStateSurface density="compact" tone="loading" title={text("读取中", "Loading")} skeletonLines={1} />;
  }
  return children(query.data) ?? <VStateSurface density="compact" tone="empty" title={text("暂无记录", "No records yet")} />;
}

function Source<T>({ title, supplement, ...props }: SourceProps<T> & { title: string; supplement?: ReactNode }) {
  const { query, text } = props;
  return <VPanel ariaLabel={title} className={styles.panel}>
    <div className={styles.row}>
      <h3 className={styles.heading}>{title}</h3>
      {query.isSuccess && <span className={styles.note}>
        {text("读取于", "Checked")} {new Date(query.dataUpdatedAt).toLocaleTimeString()}
      </span>}
    </div>
    <SourceResult {...props} />
    {supplement}
  </VPanel>;
}

function Progress({ statuses, text }: { statuses: string[]; text: Text }) {
  const completed = statuses.filter((status) => status === "completed" || status === "succeeded").length;
  const active = statuses.filter((status) => status === "running" || status === "stopping").length;
  return <div className={styles.progress}>
    <p className={styles.note}>
      {text(`所列 ${statuses.length} 条 · 完成 ${completed} · 运行中 ${active}`, `${statuses.length} shown · ${completed} complete · ${active} running`)}
    </p>
    <div className={styles.bar} aria-hidden="true">
      <span className={styles.complete} style={{ width: `${completed / statuses.length * 100}%` }} />
      <span className={styles.active} style={{ width: `${active / statuses.length * 100}%` }} />
    </div>
  </div>;
}

const workflowNodeNames: Record<string, [string, string]> = {
  experiment_execute: ["运行实验", "Run experiment"],
  experiment_verify: ["核验结果", "Verify result"],
  kaggle_prepare: ["准备布局", "Prepare layout"],
  kaggle_validate: ["核验布局", "Validate layout"],
};

function WorkflowNode({ id, text }: { id: string; text: Text }) {
  const name = workflowNodeNames[id];
  return <p className={styles.note}>{text("当前节点", "Current node")} · {name ? text(name[0], name[1]) : id}</p>;
}

type OverviewWorkflow = "research-experiment" | "kaggle-offline" | "autonomous-round";

function useScopedWorkflow(workflowId: OverviewWorkflow, teamId: string) {
  const isRound = workflowId === "autonomous-round";
  return useQuery({
    ...queryOptions,
    staleTime: isRound ? 0 : POLL_MS,
    refetchInterval: isRound ? false : POLL_MS,
    queryKey: ["team-research-overview", teamId, workflowId],
    queryFn: async ({ signal }) => {
      const data = await listResearchWorkflowRuns(workflowId, { teamId, signal });
      if (data.workflowId !== workflowId || data.runs.some((run) => run.teamId !== teamId || run.workflowId !== workflowId)) {
        throw new Error("Research workflow scope mismatch");
      }
      return data.runs;
    },
  });
}

function ScopedWorkflow({ workflowId, teamId, text, supplement }: {
  workflowId: "research-experiment" | "kaggle-offline";
  teamId: string;
  text: Text;
  supplement?: ReactNode;
}) {
  const title = workflowId === "research-experiment"
    ? text("正式实验", "Formal experiment runs") : text("Kaggle 离线复核", "Kaggle offline verification");
  const query = useScopedWorkflow(workflowId, teamId);
  return <Source title={title} query={query} text={text} supplement={supplement}>{(records) => {
    const runs = records.slice(0, RUN_LIMIT);
    if (!runs.length) return supplement ? false : null;
    return <>
      {supplement && <h4 className={styles.heading}>{text("独立实验", "Standalone experiments")}</h4>}
      {records.length > RUN_LIMIT && <span className={styles.note}>
        {text(`最近 ${RUN_LIMIT} 条，共 ${records.length} 条`, `Latest ${RUN_LIMIT} of ${records.length}`)}
      </span>}
      <Progress statuses={runs.map(({ status }) => status)} text={text} />
      <ul className={styles.list}>{runs.map((run) => <li key={run.runId}>
        <div className={styles.row}>
          <strong className={styles.item}>{run.questionId || run.projectId || run.runId}</strong>
          <Status status={run.status} text={text} />
        </div>
        {workflowId === "kaggle-offline" && <div className={styles.row}>
          <code className={styles.runId} title={run.runId}>{run.runId}</code>
          {run.updatedAt && <time dateTime={run.updatedAt} className={styles.note}>
            {new Date(run.updatedAt).toLocaleString()}
          </time>}
        </div>}
        {run.runtimeCurrentNodeIds?.[0] &&
          <WorkflowNode id={run.runtimeCurrentNodeIds[0]} text={text} />}
      </li>)}</ul>
    </>;
  }}</Source>;
}

function FormalRounds({ teamId, runs, text, lang }: { teamId: string; runs: RunView[]; text: Text; lang: "zh" | "en" }) {
  const query = useScopedWorkflow("autonomous-round", teamId);
  const { refetch } = query;
  // U2 marks round handoffs and terminal transitions. Refresh the catalog at those boundaries.
  const catalogScope = JSON.stringify(runs.map((run) =>
    [run.runId, run.workflowRunId, run.rounds?.length, run.status] as const)
    .sort(([left], [right]) => left.localeCompare(right)));
  const observed = useRef(catalogScope);
  useEffect(() => {
    if (observed.current === catalogScope) return;
    observed.current = catalogScope;
    void refetch({ cancelRefetch: false });
  }, [refetch, catalogScope]);

  const byProject = new Map(runs.map((task) => [task.runId, { task, rounds: [] as WorkflowRunRecord[] }]));
  if (query.isSuccess) {
    for (const round of query.data) byProject.get(round.projectId)?.rounds.push(round);
  }
  const projects = [...byProject.values()].filter(({ task, rounds }) => rounds.length || task.trials.length).slice(0, RUN_LIMIT);
  const copy = researchCopy[lang];
  return <>
    <h4 className={styles.heading}>{text("正式科研轮次", "Formal research rounds")}</h4>
    {(!query.isSuccess || !projects.some(({ rounds }) => rounds.length > 0)) &&
      <SourceResult query={query} text={text}>{() => null}</SourceResult>}
    {projects.length > 0 && <ul className={styles.list}>{projects.map(({ task, rounds }, index) => {
      const goal = task.plan.mission.goal || task.runId;
      return <li key={task.runId} className={styles.formalProject}>
        <h5 className={styles.formalGoal} title={goal}>{goal}</h5>
        {rounds.length > 0 && <ul>{rounds.slice(0, RUN_LIMIT).map((run) => {
          const number = /^round-([1-9][0-9]*)$/.exec(run.questionId)?.[1];
          return <li key={run.runId} className={styles.formalRound}>
            <strong className={styles.formalLabel}>{number ? copy.round(Number(number)) : run.questionId || text("轮次", "Round")}</strong>
            <code className={styles.runId} title={run.runId}>{run.runId}</code>
            <Status status={run.status} text={text} />
          </li>;
        })}</ul>}
        {task.trials.length > 0 && <details open={index === 0}>
          <summary className={styles.disclosure}>{text("总实测对比", "Overall trial comparison")}</summary>
          <ResearchComparison trials={task.trials} copy={copy} locale={lang} />
        </details>}
      </li>;
    })}</ul>}
  </>;
}

function useLedger(teamId: string) {
  return useQuery({
    ...queryOptions,
    queryKey: teamResearchLedgerQueryKey(teamId),
    queryFn: ({ signal }) => getTeamResearchLedgerWorkflow(teamId, { signal }),
    refetchInterval: ({ state }) => state.data?.projects.some(({ rounds }) =>
      rounds.some(({ status }) => status === "running" || status === "reviewing"))
      ? TEAM_RESEARCH_LEDGER_POLL_INTERVAL_MS : POLL_MS,
    select: (data) => {
      if (data.teamId !== teamId) throw new Error("Research ledger scope mismatch");
      return data;
    },
  });
}

function useAutonomousRuns(teamId: string) {
  return useQuery<Awaited<ReturnType<typeof listAutonomousResearchRuns>>, Error, RunView[]>({
    ...queryOptions,
    queryKey: ["autonomousResearchRuns", teamId],
    refetchInterval: ({ state }) => state.data?.runs.some((run) =>
      run.plan.teamId === teamId && (run.status === "running" || run.stopping))
      ? ACTIVE_RESEARCH_POLL_MS : POLL_MS,
    queryFn: ({ signal }) => listAutonomousResearchRuns(teamId, signal),
    select: (data) => {
      if (data.runs.some((run) => run.plan.teamId !== teamId)) throw new Error("Research checkpoint scope mismatch");
      return data.runs;
    },
  });
}

function Autonomous({ teamId, query, text, lang }: {
  teamId: string;
  query: UseQueryResult<RunView[]>;
  text: Text;
  lang: "zh" | "en";
}) {
  const copy = researchCopy[lang];
  return <Source title={text("自主科研", "Autonomous research")} query={query} text={text}>{(records) => {
    const runs = records.slice(0, RUN_LIMIT);
    return runs.length ? <>
      <Progress statuses={runs.map(({ status }) => status)} text={text} />
      <ul className={styles.list}>{runs.map((run, index) => {
        if (run.engine === "formal") return <li key={run.runId}>
          <FormalResearchProgress key={teamId} run={run} lang={lang} />
        </li>;
        const round = run.rounds?.filter((item) => item.trials.length > 0).at(-1);
        const trials = (round?.trials ?? run.trials)
          .map((trial) => ({
            ...trial,
            evidence: { ...trial.evidence, metrics: trial.evidence.metrics
              .filter(({ value, baseline }) => [value, baseline].some(Number.isFinite)).slice(0, 2) },
          }))
          .filter(({ evidence }) => evidence.metrics.length);
        const goal = run.plan.mission.goal || run.runId;
        return <li key={run.runId}>
          <div className={styles.row}>
            <strong className={styles.item}>{goal}</strong>
            <Status status={run.status} text={text} />
          </div>
          {run.stage !== "done" && <p className={styles.note}>{copy.stages[run.stage]}</p>}
          {run.plan.members.length > 0 &&
            <p className={styles.note}>{run.plan.members.slice(0, RUN_LIMIT).map((member) => member.name).join(" · ")}</p>}
          {trials.length > 0 && <details open={index === 0}>
            <summary aria-label={text(`${goal}的实验对比`, `Compare results for ${goal}`)} className={styles.disclosure}>
              {round && text(`第 ${round.number} 轮 · `, `Round ${round.number} · `)}
              {text(`${trials.length} 组结果`, `Results (${trials.length})`)}
            </summary>
            <ResearchComparison trials={trials} copy={copy} locale={lang} />
          </details>}
        </li>;
      })}</ul>
    </> : null;
  }}</Source>;
}

const santaRoleNames: Record<string, [string, string]> = {
  method: ["方法研究员", "Method researcher"],
  engineer: ["实验工程师", "Experiment engineer"],
  critic: ["质疑者", "Critic"],
  reviewer: ["独立评审员", "Independent reviewer"],
  lead: ["科研负责人", "Research lead"],
};

function SantaStatus({ teamId, project, text, format, controls, lang }: {
  controls: ReactNode;
  lang: "zh" | "en";
  teamId: string;
  project: KaggleProject;
  text: Text;
  format: Intl.NumberFormat;
}) {
  const { researchProjectId, campaignId } = project;
  const query = useQuery<SantaResearch>({
    ...queryOptions,
    queryKey: ["team-research-overview", teamId, "santa-research", researchProjectId, campaignId],
    refetchInterval: ({ state }) => state.data?.status === "running" || state.data?.status === "stopping"
      ? ACTIVE_RESEARCH_POLL_MS : POLL_MS,
    queryFn: ({ signal }) => readSantaResearch({ teamId, researchProjectId, campaignId }, signal),
  });
  const title = text("Santa 2026 实验", "Santa 2026 experiments") + (project.name !== project.slug ? " · " + project.name : "");
  const current = query.isSuccess ? query.data : undefined;
  const { trend } = useSantaResults(current, text);
  return <>
    {current ? <ResearchDashboard label={text("团队智能体", "Team agents")} zh={lang === "zh"}
      members={santaMembers(current, text)} trend={trend}
      usage={{ label: text("模型调用", "Model calls"), used: current.calls, limit: current.callLimit }}
      heading={<><h1>Santa 2026</h1><Status status={current.status} text={text}/></>}
      meta={<><span>{text("科研总览", "Research overview")}</span><span>{text("自动刷新", "Auto-refresh")}</span>
        <span>{text("不提交", "Submissions off")}</span></>}
      actions={controls}/> : controls}
    <details><summary className={styles.disclosure}>{text("查看实验明细", "Experiment details")}</summary>
    <Source title={title} query={query} text={text}>{(state) => state.runId ? <>
    <div className={styles.row}>
      <span>{state.source === "proxy" ? text("代理数据", "Proxy data")
        : state.source === "dataset" ? text("正式题集 · 离线实验", "Competition dataset · offline experiment")
          : text("数据来源未标明", "Data source unspecified")}</span>
      <Status status={state.status} text={text} />
    </div>
    <p className={styles.note}>
      {text(`轮次 ${state.round}/${state.roundLimit}`, `Round ${state.round}/${state.roundLimit}`)}
      {state.model && ` · ${state.model}`}
      {text(` · 调用 ${state.calls}/${state.callLimit}`, ` · Calls ${state.calls}/${state.callLimit}`)}
      {state.tokens != null && ` · ${format.format(state.tokens)} tokens`}
      {state.elapsedSeconds != null && ` · ${state.elapsedSeconds} s`}
    </p>
    {state.source === "dataset" && state.publicSteps != null && state.best != null && <p className={styles.note}>
      {text("公开解", "Public solution")} {format.format(state.publicSteps)}
      {" · "}{text("相对公开解节省", "Saved vs public")} {format.format(state.publicSteps - state.best)}
    </p>}
    {state.importedReference && state.baseline != null && state.best != null && <p className={styles.note}>
      {text("历史合成对照", "Prior synthetic run")} {format.format(state.baseline)} → {format.format(state.best)}
      {" · "}{text("累计节省", "Steps saved")} {format.format(state.baseline - state.best)}
    </p>}
    <ul className={styles.members}>{state.agents.slice(0, RUN_LIMIT).map(({ role, status, note }) => {
      const label = santaRoleNames[role];
      return <li key={role} className={styles.item}>
        {label ? text(label[0], label[1]) : role} · <Status status={status} text={text} />
        {note && <p className={styles.note}>{note}</p>}
      </li>;
    })}</ul>
    {state.rounds.at(-1)?.plans?.length ? <p className={styles.note}>
      {text("最近方案", "Latest plans")} · {state.rounds.at(-1)?.plans.join(" · ")}
    </p> : null}
    {state.reason && <p className={styles.item}>{state.reason}</p>}
    <SantaComparison state={state} text={text} format={format} />
  </> : null}</Source>
    </details>
  </>;
}

function SquaresStatus({ teamId, project, text, lang }: {
  teamId: string; project: KaggleProject; text: Text; lang: "zh" | "en";
}) {
  const { researchProjectId, campaignId } = project;
  const query = useQuery<SquaresObservation>({
    ...queryOptions,
    queryKey: ["team-research-overview", teamId, "squares-monitor", researchProjectId, campaignId],
    queryFn: ({ signal }) => readSquaresObservation({ teamId, researchProjectId, campaignId }, signal),
    refetchInterval: ({ state }) => state.data?.status === "running" ? ACTIVE_RESEARCH_POLL_MS : POLL_MS,
  });
  return <Source title={project.name || project.slug} query={query} text={text}>{(data) =>
    data.status === "idle" ? null :
      <ResearchCompetitionActivity key={data.runId} data={data} lang={lang} />
  }</Source>;
}

function KaggleSources({ teamId, text, format, lang, controls }: { controls: ReactNode; teamId: string; text: Text; format: Intl.NumberFormat; lang: "zh" | "en" }) {
  const query = useQuery({
    ...queryOptions,
    queryKey: ["team-research-overview", teamId, "kaggle-projects"],
    queryFn: ({ signal }) => listKaggleProjects({ signal }),
  });
  const projects = query.isSuccess ? query.data.slice(0, RUN_LIMIT) : [];
  const santa = projects.find(project => project.slug === "santa-2026");
  return <>
    {santa ? <SantaStatus key={santa.campaignId} teamId={teamId} project={santa} text={text} format={format} lang={lang}
      controls={controls}/> : <header className={styles.header}><h2 className={styles.title}>{text("科研总览", "Research overview")}</h2>{controls}</header>}
    {projects.filter(({ slug }) => slug === "squares-in-squares").map((project) =>
      <SquaresStatus key={project.campaignId} teamId={teamId} project={project} text={text} lang={lang} />)}
    <div className={styles.sources}>
      <Source title={text("Kaggle 课题", "Kaggle projects")} query={query} text={text}>{() =>
        projects.length ? <ul className={styles.list}>{projects.map((project) =>
          <li key={project.campaignId}><strong className={styles.item}>{project.name}</strong>
            {project.name !== project.slug && <span className={styles.note}> · {project.slug}</span>}
          </li>
        )}</ul> : null
      }</Source>
    </div>
  </>;
}

export function TeamResearchOverview({ team, lang, agentsById, onOpenControls }: {
  team: Team;
  lang: "zh" | "en";
  agentsById?: ReadonlyMap<string, Partial<AgentInstance>>;
  onOpenControls: () => void;
}) {
  const text: Text = (zh, en) => lang === "zh" ? zh : en;
  const format = new Intl.NumberFormat(lang, { maximumSignificantDigits: 6 });
  const { teamId, members } = team;
  const isKaggle = teamId === kaggleTeamId;
  const autonomous = useAutonomousRuns(teamId);
  const ledger = useLedger(teamId);
  const showActivity = ledger.isSuccess && ledger.data.projects.length > 0;
  const records = <Source title={text("科研账本", "Research ledger")} query={ledger} text={text}>
    {(data) => data.projects.length ? <ResearchLedgerActivity key={teamId} data={data} lang={lang}
      names={new Map(members.map((member) => [member.agentId, member.agentName]))} /> : null}
  </Source>;
  const formalRuns = autonomous.data?.filter((run) => run.engine === "formal") ?? [];
  return <section aria-label={text("科研总览", "Research overview")} className={styles.root}>
    {isKaggle ? <KaggleSources teamId={teamId} text={text} format={format} lang={lang}
      controls={<VButton variant="primary" onPress={onOpenControls}>{text("Kaggle 操作", "Kaggle controls")}</VButton>} />
      : <TeamResearchDashboard key={teamId} team={team} lang={lang} agentsById={agentsById}
        runs={autonomous.isSuccess ? autonomous.data : undefined} ledger={ledger.isSuccess ? ledger.data : undefined}
        onOpenControls={onOpenControls}/>}
    {showActivity && records}
    <div className={styles.sources}>
      <div className={styles.column}>
        <ScopedWorkflow workflowId="research-experiment" teamId={teamId} text={text}
          supplement={formalRuns.length > 0 ? <FormalRounds key={teamId} teamId={teamId} runs={formalRuns}
            text={text} lang={lang} /> : undefined} />
        {!showActivity && records}
        {isKaggle && <ScopedWorkflow workflowId="kaggle-offline" teamId={teamId} text={text} />}
      </div>
      <div className={styles.column}>
        <Autonomous teamId={teamId} query={autonomous} text={text} lang={lang} />
      </div>
    </div>
  </section>;
}
