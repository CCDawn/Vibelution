import { Activity, Bot, FlaskConical, Layers3, Users } from "lucide-react";
import type { RunView } from "../../api/autonomousResearch";
import type { LedgerActor, TeamResearchLedgerWorkflow } from "../../api/teamResearchLedger";
import type { Team, AgentInstance } from "../../api/types";
import { VButton } from "../../components/vui";
import { teamMemberDisplay } from "./TeamConversationRail";
import { ResearchDashboard, type ResearchMember } from "./ResearchDashboard";
import type { Trend } from "./ResearchTrend";
import { researchCopy } from "./autonomous/researchCopy";

export function TeamResearchDashboard({ team, lang, agentsById, ledger, runs, onOpenControls }: {
  team: Team;
  lang: "zh" | "en";
  agentsById?: ReadonlyMap<string, Partial<AgentInstance>>;
  ledger?: TeamResearchLedgerWorkflow;
  runs?: RunView[];
  onOpenControls: () => void;
}) {
  const zh = lang === "zh";
  const t = (cn: string, en: string) => zh ? cn : en;
  const latest = runs?.find(run => run.status === "running") ?? runs?.[0];
  const projects = ledger?.projects ?? [];
  const sorted = projects.flatMap(p => p.rounds.map(r => ({ project: p, round: r })))
    .sort((a, b) => Date.parse(b.round.updatedAt) - Date.parse(a.round.updatedAt));
  const current = sorted.find(({ round }) => round.status === "running" || round.status === "reviewing") ?? sorted[0];
  const useRun = !!latest && (latest.status === "running" || !current);
  const rounds = sorted.filter(entry => entry.project === current?.project).reverse();
  const actors = new Map<string, LedgerActor>();
  for (const exp of current?.round.experiments ?? []) {
    for (const event of exp.actors ?? []) {
      const old = actors.get(event.actorId);
      if (!old || Date.parse(event.at) > Date.parse(old.at)) actors.set(event.actorId, event);
    }
  }
  const roleNames: Partial<Record<string, string>> = researchCopy.zh.roles;
  const stageNames = { proposed: "提出方案", approved: "批准", executed: "执行实验", submitted: "提交结果", reviewed: "复核", decided: "决策" };
  const members: ResearchMember[] = team.members.map(member => {
    const { name, role } = teamMemberDisplay(member, agentsById, lang);
    const event = actors.get(member.agentId);
    const label = zh ? roleNames[member.role] ?? role : role;
    const proposal = latest?.rounds?.at(-1)?.proposals?.find(p => p.agentId === member.agentId);
    const status = member.agentStatus === "active" ? t("可用", "Available") : member.agentStatus ?? "";
    return {
      id: member.memberId, name, icon: Bot, tone: "neutral", status,
      note: useRun ? proposal?.candidate || label : event ? label + " · " + (zh ? stageNames[event.stage] : event.stage) : label,
      detail: useRun ? proposal?.reason : event ? new Date(event.at).toLocaleString() : member.purpose,
    };
  });
  const sample = useRun ? latest.rounds ?? [] : [];
  const points = useRun ? sample.map(r => ({
    label: t("第 " + r.number + " 轮", "Round " + r.number), short: String(r.number),
    values: [r.trials.length, r.proposals?.length ?? 0],
  })) : rounds.map(({ round }, i) => ({
    label: t("第 " + (i + 1) + " 轮", "Round " + (i + 1)), short: String(i + 1),
    values: [round.experiments.length, round.experiments.filter(e => e.reviewVerdict === "passed").length],
  }));
  const experiments = useRun ? latest.trials.length : rounds.reduce((n, r) => n + r.round.experiments.length, 0);
  const source = useRun ? latest.plan.mission.goal : current?.project.title;
  const trend: Trend = {
    title: t("近期实验", "Recent experiments"),
    metrics: [t("实验数", "Trials"), useRun ? t("提案数", "Proposals") : t("复核通过", "Passed")],
    points: points.slice(-6),
    summary: [
      { label: t("实验数", "Trials"), value: useRun || current ? String(experiments) : "—" },
      { label: t("轮次", "Rounds"), value: String(points.length) },
      { label: t("成员", "Members"), value: String(members.length) },
      useRun
        ? { label: t("自主运行中", "Active runs"), value: String(runs?.filter(r => r.status === "running").length ?? 0) }
        : { label: t("进行中轮次", "Active rounds"), value: ledger
          ? String(sorted.filter(({ round }) => round.status === "running" || round.status === "reviewing").length) : "—" },
    ],
    source: source || t("团队科研记录", "Team research activity"),
    empty: t("暂无可绘制的轮次记录", "No round data to plot yet"),
  };
  return <ResearchDashboard zh={zh} label={t("团队智能体", "Team agents")} members={members} trend={trend}
    heading={<h1>{team.name || team.teamId}</h1>}
    meta={<>
      <span><Layers3/>{useRun ? t("自主科研", "Autonomous research") : t("科研总览", "Research overview")}</span>
      <span><Users/>{team.members.length}{t(" 位成员", " members")}</span>
      <span><Activity/>{t("自动刷新", "Auto-refresh")}</span>
    </>}
    usage={useRun && latest.modelCalls != null && latest.modelLimit != null ?
      { label: t("模型调用", "Model calls"), used: latest.modelCalls, limit: latest.modelLimit } : undefined}
    actions={<VButton icon={<FlaskConical size={16}/>} variant="primary" onPress={onOpenControls}>
      {t("科研操作", "Research controls")}
    </VButton>}/>;
}
