import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";

import { listPendingToolApprovalSessions } from "../../api/chat";
import { queryKeys } from "../../api/queryKeys";

type ApprovalScope = {
  activeApprovalIds: string[];
  activeSessionId: string | null | undefined;
  visibleSessions?: readonly { id: string }[];
  enabled: boolean;
};

export function mergePendingApprovalIds(
  { activeApprovalIds, activeSessionId, visibleSessions, enabled }: ApprovalScope,
  pending?: readonly string[],
) {
  if (!enabled || !visibleSessions?.length || !pending?.length) return activeApprovalIds;
  // The live detail supersedes this slower background snapshot after a decision.
  const visible = new Set(visibleSessions.map(({ id }) => id));
  const ids = new Set(activeApprovalIds);
  for (const id of pending) {
    if (id !== activeSessionId && visible.has(id)) ids.add(id);
  }
  return [...ids];
}

export function usePendingApprovalSessions(scope: ApprovalScope) {
  const { activeApprovalIds, activeSessionId, visibleSessions, enabled } = scope;
  const { data } = useQuery({
    queryKey: queryKeys.pendingToolApprovalSessions(),
    queryFn: listPendingToolApprovalSessions,
    enabled: enabled && Boolean(visibleSessions?.length),
    refetchInterval: 5_000,
    refetchIntervalInBackground: false,
    retry: false,
  });
  return useMemo(() => mergePendingApprovalIds({
    activeApprovalIds, activeSessionId, visibleSessions, enabled,
  }, data), [activeApprovalIds, activeSessionId, visibleSessions, enabled, data]);
}
