import { type QueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import type { LauncherFreshness } from "../api/types";
import { isLauncherBuildCurrent, LAUNCHER_UPDATE_MUTATION_KEY } from "./updateBanner";
import { queryKeys } from "../api/queryKeys";

export const UPDATE_FRESHNESS_INTERVAL_MS = 60_000;
export const UPDATE_FRESHNESS_QUERY_OPTIONS = {
  staleTime: 30_000,
  refetchOnMount: "always" as const,
  refetchOnWindowFocus: "always" as const,
  refetchIntervalInBackground: false,
};

/** Re-read both owners; invalidation never substitutes a successful update verdict. */
export async function refreshUpdateFreshness(client: QueryClient, cancelRefetch = true): Promise<void> {
  await Promise.all([
    client.invalidateQueries({ queryKey: queryKeys.codeFreshness() }, { cancelRefetch }),
    client.invalidateQueries({ queryKey: queryKeys.launcherFreshness() }, { cancelRefetch }),
  ]);
}

/** React Query v5 observes visibility, but Electron can focus an already visible window. */
export function useUpdateFreshnessFocus(client: QueryClient, enabled: boolean): void {
  useEffect(() => {
    if (!enabled) return;
    const refresh = () => { void refreshUpdateFreshness(client, false); };
    window.addEventListener("focus", refresh);
    window.addEventListener("pageshow", refresh);
    return () => {
      window.removeEventListener("focus", refresh);
      window.removeEventListener("pageshow", refresh);
    };
  }, [client, enabled]);
}

/** Retire earlier attempts after a later, complete native check. Otherwise a
 * future outage or a new build would bring back the previous failure. */
export function useRetireLauncherUpdates(client: QueryClient, check: {
  data: LauncherFreshness | undefined;
  dataUpdatedAt: number;
  isError: boolean;
}): void {
  const { data, dataUpdatedAt, isError } = check;
  useEffect(() => {
    if (isError || !isLauncherBuildCurrent(data)) return;
    const cache = client.getMutationCache();
    for (const attempt of cache.findAll({ mutationKey: LAUNCHER_UPDATE_MUTATION_KEY, exact: true })) {
      if (attempt.state.status === "pending" || attempt.state.submittedAt >= dataUpdatedAt) continue;
      cache.remove(attempt);
    }
  }, [client, data, dataUpdatedAt, isError]);
}
