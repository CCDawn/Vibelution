import { useInfiniteQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";

import { querySessions } from "../api/chat";
import { filterOutTombstonedSessions } from "./sessionDeleteTombstone";

export const SESSION_SEARCH_PAGE_SIZE = 50;
const SESSION_SEARCH_DEBOUNCE_MS = 220;

export type SessionSearchFilters = {
  agentId: string;
  teamId: string;
};

/**
 * Debounced, server-paginated session search for the「全部会话」search surface.
 * Scope note: the backend `q` matches title, taskSummary (last-message
 * preview), session id and agent identity fields — it never scans transcripts.
 */
export function useSessionSearchQuery({
  queryText,
  filters,
  enabled,
}: {
  queryText: string;
  filters: SessionSearchFilters;
  enabled: boolean;
}) {
  const [debouncedQueryText, setDebouncedQueryText] = useState(queryText);
  useEffect(() => {
    const timer = setTimeout(() => setDebouncedQueryText(queryText), SESSION_SEARCH_DEBOUNCE_MS);
    return () => clearTimeout(timer);
  }, [queryText]);

  const normalizedQueryText = debouncedQueryText.trim();
  const isDebouncing = queryText.trim() !== normalizedQueryText;
  const agentId = filters.agentId.trim();
  const teamId = filters.teamId.trim();
  const queryEnabled = enabled && !isDebouncing;

  const query = useInfiniteQuery({
    queryKey: ["sessions", "search", normalizedQueryText, agentId, teamId, SESSION_SEARCH_PAGE_SIZE],
    // Unsubscribe while hidden or typing. Only the last reader aborts the shared request.
    subscribed: queryEnabled,
    initialPageParam: "",
    staleTime: 5_000,
    queryFn: ({ pageParam, signal }) =>
      querySessions({
        limit: SESSION_SEARCH_PAGE_SIZE,
        cursor: String(pageParam || ""),
        q: normalizedQueryText,
        agentId,
        teamId,
      }, { signal }),
    // A failed search stays retryable through its original cursor, even after fast backspacing.
    enabled: current => queryEnabled && current.state.status !== "error",
    getNextPageParam: (lastPage) => lastPage.nextCursor || undefined,
  });

  const sessions = useMemo(
    () => (
      query.data
        ? filterOutTombstonedSessions(query.data.pages.flatMap((page) => page.items ?? []))
        : undefined
    ),
    [query.data],
  );
  // A trailing page can report 0 (empty overflow page) or a Store COUNT that
  // excludes merged Agent-direct stubs; keep the strongest known estimate and
  // never report less than the rows already loaded.
  const totalEstimates = (query.data?.pages ?? [])
    .map((page) => page.totalEstimate)
    .filter((value): value is number => typeof value === "number" && Number.isFinite(value));
  const totalEstimate = totalEstimates.length === 0
    ? undefined
    : Math.max(Math.max(...totalEstimates), sessions?.length ?? 0);

  return {
    ...query,
    // The cached key still represents the previous text during the debounce.
    // Withdraw its actions immediately so fast Enter cannot open an old hit.
    isLoading: isDebouncing || query.isLoading,
    searchError: !isDebouncing && query.isError ? String(query.error?.message || query.error) : undefined,
    // A failed next page must retry its cursor instead of refetching all loaded pages.
    retrySearch: () => query.isFetchNextPageError ? query.fetchNextPage() : query.refetch(),
    sessions: isDebouncing ? [] : sessions ?? [],
    totalEstimate: isDebouncing ? undefined : totalEstimate,
    hasMore: !isDebouncing && Boolean(query.hasNextPage),
    loadMore: query.fetchNextPage,
    isLoadingMore: query.isFetchingNextPage,
    debouncedQueryText: normalizedQueryText,
  };
}
