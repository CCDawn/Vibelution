import type { QueryClient } from "@tanstack/react-query";

import { queryKeys } from "../../api/queryKeys";
import type { SessionDetail } from "../../api/types";
import { latestUserTurnId } from "../chatActiveTurnLayer";

function clean(value: unknown) {
  return String(value ?? "").trim();
}

export function resolveSessionStopTurnId(
  detail: SessionDetail | undefined,
  activeLayerTurnId = "",
) {
  const layerTurnId = clean(activeLayerTurnId);
  if (layerTurnId.startsWith("optimistic-")) return "";
  const ownerTurnId = clean(detail?.activeTurnId);
  const terminalTurnId = clean(detail?.lastTurnTerminalTurnId);
  // A terminal overlay can remain until its transcript settles. It must not
  // override the next turn's owner, even while the overlay still says running.
  if (layerTurnId && (layerTurnId !== terminalTurnId || layerTurnId === ownerTurnId)) {
    return layerTurnId;
  }
  if (ownerTurnId) return ownerTurnId;
  const userTurnId = latestUserTurnId(detail);
  return userTurnId === terminalTurnId ? "" : userTurnId;
}

export type StopTurnOptimisticContext = {
  previousDetail?: SessionDetail;
  stoppingAt?: string;
};

export type DeferredStopIntent = StopTurnOptimisticContext & {
  sessionId: string;
  clientSubmissionId?: string;
  /**
   * Filled by the mutation-cache listener when the acceptance arrives while
   * another session's stop request is still in flight.
   */
  acceptedTurnId?: string;
  /** Marks a turn that was confirmed by POST-error readback and needs a final live-turn check. */
  recoveredAcceptedTurnId?: string;
};

export function stopTargetWasSuperseded(detail: SessionDetail | undefined, turnId: string) {
  const target = clean(turnId).replace(/^live:/, "");
  const owner = clean(detail?.activeTurnId).replace(/^live:/, "");
  const settled = clean(detail?.lastTurnTerminalTurnId).replace(/^live:/, "");
  return Boolean(target && (settled === target || (owner && owner !== target)));
}

export function resolveStopOptimisticTarget(
  deferredStop: StopTurnOptimisticContext | undefined,
  cachedDetail: SessionDetail | undefined,
  turnId: string,
  now: string,
): { previousDetail: SessionDetail | undefined; stoppingAt: string } {
  const deferredStoppingAt = clean(deferredStop?.stoppingAt);
  if (!cachedDetail || !deferredStoppingAt || cachedDetail.stopRequestedAt !== deferredStoppingAt) {
    return { previousDetail: cachedDetail, stoppingAt: now };
  }
  // The target may only have become active after Escape. Roll back the local
  // stop fields to that turn's phase and keep the accepted owner/transcript.
  const beforeClick = deferredStop?.previousDetail;
  return {
    previousDetail: {
      ...cachedDetail,
      currentPhase: cachedDetail.currentPhase !== "stopping"
        ? cachedDetail.currentPhase
        : beforeClick?.activeTurnId === turnId ? beforeClick.currentPhase : "running",
      stopRequested: false,
      stopRequestedAt: "",
    },
    stoppingAt: deferredStoppingAt,
  };
}

export function sessionStopRequestBody(turnId: string) {
  const normalizedTurnId = clean(turnId);
  if (!normalizedTurnId) {
    return undefined;
  }
  return JSON.stringify({ turnId: normalizedTurnId });
}

export function congestedQueryKeysForSessionStop(sessionId: string) {
  const normalizedSessionId = clean(sessionId);
  return [
    queryKeys.conversations(),
    queryKeys.sessions(),
    queryKeys.session(normalizedSessionId),
    queryKeys.launcherBranchInstances(),
    queryKeys.launcherStatus(),
    queryKeys.gitStatus(),
    queryKeys.agents(),
  ] as const;
}

export async function cancelCongestedQueriesForSessionStop(
  queryClient: QueryClient,
  sessionId: string,
) {
  await Promise.all(
    congestedQueryKeysForSessionStop(sessionId).map((queryKey) => queryClient.cancelQueries({ queryKey })),
  );
}
