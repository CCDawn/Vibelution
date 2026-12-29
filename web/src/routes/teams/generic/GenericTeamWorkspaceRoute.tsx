import styles from "./GenericTeamWorkspaceRoute.styles";
import { useQuery } from "@tanstack/react-query";
import { useState, type ReactNode } from "react";
import { useSearchParams } from "react-router-dom";
import { kaggleTeamId } from "../../../api/kaggle";
import { fetchTeam } from "../../../api/teams";
import { queryKeys } from "../../../api/queryKeys";
import { VButton, VStateSurface } from "../../../components/vui";
import { usePageVisibility } from "../../../app/pollingPolicy";
import { useTeamsCatalogQueries } from "../useTeamsCatalogQueries";
import { isChallengeCupResearchWorkflowTeam } from "../teamKindModel";
import { TeamTaskWorkspace } from "./tasks/TeamTaskWorkspace";
import type { Drafts } from "./tasks/taskModel";
import { GenericWorkflowWorkspace } from "./GenericWorkflowWorkspace";
import { WorkflowWorkspaceLoading } from "./WorkflowWorkspaceLoading";
import {
  taskTeamParams,
  workflowTeamDiscussionParams,
  workflowTeamParams,
  workflowTeamResearchParams,
} from "./workspaceRouteModel";
export function GenericTeamWorkspaceRoute({ forcedTeamId, legacy }: { forcedTeamId?: string; legacy: ReactNode }) {
  const [params, setParams] = useSearchParams();
  const [drafts, setDrafts] = useState<Record<string, Drafts>>({});
  const catalog = useTeamsCatalogQueries({
    pageVisible: usePageVisibility(),
    requestedTeamId: forcedTeamId || params.get("team") || params.get("teamId") || "",
    requestedAgentId: params.get("agent") || "",
  });
  const teamId =
    forcedTeamId || catalog.requestedVisibleTeamId || catalog.requestedVisibleAgentTeamId || catalog.fallbackVisibleTeamId;
  const detail = useQuery({
    queryKey: queryKeys.team(teamId, "full"),
    queryFn: ({ signal }) => fetchTeam(teamId, { signal, detail: "full" }),
    enabled: Boolean(teamId),
    staleTime: 10000,
  });
  const team = detail.data;
  if ((catalog.teamsQuery.isError && !catalog.teamsQuery.data) || (detail.isError && !team))
    return (
      <div role="alert" className={styles.grid1}>
        <p>团队信息暂时无法读取，请检查连接后重试。</p>
        <VButton
          onClick={() => {
            void catalog.teamsQuery.refetch();
            if (teamId) void detail.refetch();
          }}
        >
          重新读取团队
        </VButton>
      </div>
    );
  // Ordinary team homes retain their native discussion/task entry. The flow selector
  // can explicitly open this same designer for any team without changing that default.
  const directHome =
    !forcedTeamId &&
    !["team", "teamId", "agent", "researchView", "workflowId", "teamWorkspace"].some((key) => params.has(key));
  const taskHome = directHome || params.get("teamWorkspace") === "tasks";
  if (taskHome && (catalog.teamsQuery.isPending || (detail.isPending && teamId)))
    return <VStateSurface tone="loading" busy title="正在读取团队…" />;
  if (catalog.teamsQuery.isPending || (detail.isPending && teamId))
    return (
      <WorkflowWorkspaceLoading
        teamId={teamId || forcedTeamId}
        teams={catalog.visibleTeams.map((item) => ({ id: item.teamId, label: item.name }))}
      />
    );
  if (!team) return legacy;
  if (!taskHome && !isChallengeCupResearchWorkflowTeam(team) && params.get("teamWorkspace") !== "flows") return legacy;
  const workspaceTeam = {
    ...team,
    members: team.members.map((member) => {
      const agent = catalog.activeAgentsById.get(member.agentId);
      return {
        ...member,
        agentName: member.agentName || agent?.displayName || "",
        agentCode: member.agentCode || agent?.agentCode || "",
      };
    }),
  };
  const goToTeamView = (history: boolean) => {
    const next = history
      ? workflowTeamParams(params, teamId)
      : workflowTeamDiscussionParams(params, teamId, team.linkedChatRoomId);
    if (history) {
      next.delete("teamWorkspace");
      next.set("workflowWorkspace", "legacy");
      next.set("researchView", "workflow");
    }
    setParams(next);
  };
  if (taskHome)
    return (
      <TeamTaskWorkspace
        key={teamId}
        team={workspaceTeam}
        catalog={catalog}
        drafts={drafts[teamId] ?? {}}
        change={(kind, values) => setDrafts((all) => ({ ...all, [teamId]: { ...all[teamId], [kind]: values } }))}
        discussion={() => goToTeamView(false)}
        records={() => goToTeamView(true)}
        research={() => setParams(workflowTeamResearchParams(params, teamId, team.linkedChatRoomId))}
      />
    );
  return (
    <GenericWorkflowWorkspace
      key={teamId}
      team={workspaceTeam}
      teams={catalog.visibleTeams.map((item) => ({ id: item.teamId, label: item.name }))}
      onTeam={(id) =>
        setParams(
          id === kaggleTeamId ? new URLSearchParams({ teamId: id, teamView: "research" }) : workflowTeamParams(params, id),
        )
      }
      onTaskHome={() => setParams(taskTeamParams(teamId))}
      onDiscussion={() => goToTeamView(false)}
      onHistory={() => goToTeamView(true)}
      onResearchLedger={() => {
        const next = workflowTeamResearchParams(params, teamId, team.linkedChatRoomId);
        next.set("researchPanel", "controls");
        setParams(next);
      }}
    />
  );
}
