import { useQuery } from "@tanstack/react-query";
import { listTeamFlowRuns, teamFlowKeys } from "../../../api/genericTeamWorkflows";
import { usePageVisibility } from "../../../app/pollingPolicy";

export function useTeamFlowRuns(teamId: string) {
  const visible = usePageVisibility();
  return useQuery({
    queryKey: teamFlowKeys.runs(teamId),
    queryFn: ({ signal }) => listTeamFlowRuns(teamId, signal),
    refetchInterval: (query) =>
      query.state.data?.runs.some((run) => run.status === "running") ? (visible ? 1500 : 10_000) : false,
  });
}
