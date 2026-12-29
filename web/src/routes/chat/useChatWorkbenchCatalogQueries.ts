/**
 * Chat workbench catalog / secondary data queries (R01c).
 * Owns runtime/pet/config/session-index/conversations/teams/agents/skills/
 * chat-room catalog and expanded agent detail windows — not session detail SSE.
 */

import { useInfiniteQuery, useQueries, useQuery, type QueryClient, type UseInfiniteQueryResult } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { listAgentSummaries } from "../../api/agents";
import {
  fetchChatRoomDetail,
  listChatRoomModes,
  listChatRoomPurposes,
  queryConversations,
} from "../../api/chat";
import { fetchConfigBootstrap } from "../../api/config";
import { listProjectAgentBusTimeline } from "../../api/projectAgentBus";
import { fetchRuntimeSummary } from "../../api/runtime";
import { listArchivedChatSessions, type SessionArchiveListResponse } from "../../api/sessionArchive";
import { fetchSkillLibrary } from "../../api/skills";
import { listTeams } from "../../api/teams";
import { queryKeys } from "../../api/queryKeys";
import type {
  ChatRoomDetail,
  ConversationQueryResponse,
  ConversationSummary,
  RuntimeSummary,
  SessionDetail,
  SessionSummary,
} from "../../api/types";
import { useAdaptivePollingResolver, type PollingQuery } from "../../app/pollingPolicy";
import { runtimeSummaryInterval, shareRuntimeSummaryIfOnlyVolatileChanged } from "../../app/runtimeSummaryQueryShare";
import {
  ACTIVE_BACKGROUND_SYNC_POLL_MS,
  type ChatLiveQueryPolicy,
} from "../chatLiveQueryPolicy";
import type { ChatSecondaryPollPolicy } from "../chatSecondaryPollPolicy";
import { useSessionIndexQuery } from "../chatSessionIndexQuery";
import { shouldEnableSessionIndexQuery } from "../chatSessionStartupGate";
import { isVisibleDirectSession } from "../conversationIndexModel";
import { filterOutTombstonedConversations } from "../sessionDeleteTombstone";
import { chatTurnSessionIdsFromRuntime, runtimeHasChatTurnForSession } from "./chatRuntimeWorkRuns";
import { sessionOwnsExecution } from "../sessionActivityState";
import { workRunHasExecution } from "../workRunActivityState";
import { isBusyPhase } from "./chatCodingRouteViewModel";
import { fetchSessionDetailWindow, sessionDetailHasPendingToolApproval } from "./chatSessionDetailHelpers";
import { useChatStartupSessionPrefetch } from "./useChatStartupSessionPrefetch";
import { chatWorkbenchBootstrapQueryOptions, CONVERSATIONS_CATALOG_PAGE_SIZE } from "./chatWorkbenchBootstrapQuery";

/** Bound both the first bootstrap and a directory store that stays unready. */
const DIRECTORY_READY_WAIT_TIMEOUT_MS = 20_000;

function infiniteQueryRows(data: unknown): unknown[] {
  if (Array.isArray(data)) {
    return data;
  }
  const pages = (data as { pages?: unknown[] } | undefined)?.pages;
  if (!Array.isArray(pages)) {
    return [];
  }
  return pages.flatMap((page) => {
    const items = (page as { items?: unknown } | undefined)?.items;
    return Array.isArray(items) ? items : [];
  });
}

function runtimeSummaryQueryPinned(query: PollingQuery): boolean {
  const runtime = query.state.data as RuntimeSummary | undefined;
  if (!runtime) {
    return false;
  }
  if ((runtime.sessionNeedsResponse === true && runtime.sessionState !== "ready") || chatTurnSessionIdsFromRuntime(runtime).length > 0) {
    return true;
  }
  const activeItems = runtime.workRuns?.activeItems;
  if (!activeItems) {
    return false;
  }
  return Object.values(activeItems).some((items) => (
    Array.isArray(items) && items.some((item) => workRunHasExecution(item))
  ));
}

function sessionIndexQueryPinned(query: PollingQuery): boolean {
  return infiniteQueryRows(query.state.data)
    .some((session) => sessionOwnsExecution(session as SessionSummary));
}

function conversationCatalogQueryPinned(query: PollingQuery): boolean {
  return infiniteQueryRows(query.state.data).some((conversation) => (
    isBusyPhase(String((conversation as ConversationSummary | undefined)?.status ?? ""))
  ));
}

function groupPollingDetailPinned(query: PollingQuery): boolean {
  const data = query.state.data as SessionDetail | ChatRoomDetail | undefined;
  if (!data) {
    return false;
  }
  if (isBusyPhase(String(data.status ?? ""))) {
    return true;
  }
  if ("pendingToolGovernanceRequests" in data && sessionDetailHasPendingToolApproval(data as SessionDetail)) {
    return true;
  }
  return sessionOwnsExecution(data as SessionDetail);
}

export type ChatWorkbenchCatalogQueriesInput = {
  queryClient: QueryClient;
  secondaryChatDataEnabled: boolean;
  /** Running-session polling must not wait for the active session detail. */
  runtimeStatusPollingEnabled?: boolean;
  chatSecondaryPollPolicy: ChatSecondaryPollPolicy;
  chatLiveQueryPolicy: ChatLiveQueryPolicy;
  sessionQueryText: string;
  /** Session index sort (backend whitelist value); empty keeps the default. */
  sessionListSort?: string;
  activeSessionId: string;
  activeGroupRoomId: string;
  expandedGroupAgentSessionIds: string[];
  groupComposerOpen: boolean;
  standardGroupRoomActive: boolean;
  projectBusActive: boolean;
  chatPollingVisible: boolean;
  chatStartupWarmupActive: boolean;
  groupBackgroundSyncActive: boolean;
  groupStreamConnected: boolean;
  requestedSessionId: string;
  requestedRoomId: string;
  /** Archived view toggle: lazily fetches the archived-session listing. */
  showArchivedSessions: boolean;
  /** Finance reuses the conversation center without displaying the directory. */
  sessionDirectoryEnabled?: boolean;
};

function combineArchivePages({ pages }: { pages: SessionArchiveListResponse[] }) {
  return {
    items: pages.flatMap((page) => page.items),
    totalEstimate: pages.at(-1)?.totalEstimate ?? 0,
  };
}

// The directory filters locally. Keep earlier pages usable and wait for an
// explicit retry after errors instead of continually requesting a failing page.
export function useRemainingPages(enabled: boolean, query: Pick<UseInfiniteQueryResult<unknown, unknown>,
  "hasNextPage" | "isFetching" | "isError" | "fetchNextPage" | "dataUpdatedAt"
>) {
  const { hasNextPage, isFetching, isError, fetchNextPage, dataUpdatedAt } = query;
  useEffect(() => {
    if (enabled && hasNextPage && !isFetching && !isError) void fetchNextPage();
  }, [enabled, hasNextPage, isFetching, isError, fetchNextPage, dataUpdatedAt]);
}

export function useChatWorkbenchCatalogQueries(input: ChatWorkbenchCatalogQueriesInput) {
  const {
    queryClient,
    secondaryChatDataEnabled,
    runtimeStatusPollingEnabled = secondaryChatDataEnabled,
    chatSecondaryPollPolicy,
    chatLiveQueryPolicy,
    sessionQueryText,
    sessionListSort = "",
    activeSessionId,
    activeGroupRoomId,
    expandedGroupAgentSessionIds,
    groupComposerOpen,
    standardGroupRoomActive,
    projectBusActive,
    chatPollingVisible,
    chatStartupWarmupActive,
    groupBackgroundSyncActive,
    groupStreamConnected,
    sessionDirectoryEnabled = true,
  } = input;

  useChatStartupSessionPrefetch({
    queryClient,
    enabled: sessionDirectoryEnabled && !input.requestedRoomId && !activeGroupRoomId && !projectBusActive,
    requestedSessionId: input.requestedSessionId,
  });

  const runtimeStatusPolling = chatSecondaryPollPolicy.runtimeStatusPolling;
  const runtimePollingResolver = useAdaptivePollingResolver({
    foregroundMs: runtimeStatusPolling?.foregroundMs
      ?? chatSecondaryPollPolicy.runtimeStatusRefetchInterval
      ?? false,
    backgroundMs: runtimeStatusPolling?.backgroundMs ?? false,
    pageVisible: chatPollingVisible,
    pinned: chatStartupWarmupActive,
    pinnedForQuery: runtimeSummaryQueryPinned,
  });
  const teamsPolling = chatSecondaryPollPolicy.teamsPolling;
  const teamsPollingResolver = useAdaptivePollingResolver({
    foregroundMs: teamsPolling?.foregroundMs
      ?? chatSecondaryPollPolicy.teamsRefetchInterval
      ?? false,
    backgroundMs: teamsPolling?.backgroundMs ?? false,
    pageVisible: chatPollingVisible,
    pinned: chatStartupWarmupActive,
  });
  const projectBusPolling = chatSecondaryPollPolicy.projectBusPolling;
  const projectBusPollingResolver = useAdaptivePollingResolver({
    foregroundMs: projectBusPolling?.foregroundMs
      ?? chatSecondaryPollPolicy.projectBusRefetchInterval
      ?? false,
    backgroundMs: projectBusPolling?.backgroundMs ?? false,
    pageVisible: chatPollingVisible,
    pinned: chatStartupWarmupActive,
  });
  const conversationsPolling = chatLiveQueryPolicy.conversationsPolling;
  const conversationsPollingResolver = useAdaptivePollingResolver({
    foregroundMs: conversationsPolling?.foregroundMs
      ?? chatLiveQueryPolicy.conversationsRefetchInterval
      ?? false,
    backgroundMs: conversationsPolling?.backgroundMs
      ?? chatLiveQueryPolicy.conversationsRefetchInterval
      ?? false,
    pageVisible: chatPollingVisible,
    pinned: chatStartupWarmupActive
      || groupBackgroundSyncActive
      || chatLiveQueryPolicy.directRefetchIntervalInBackground === true,
    pinnedForQuery: conversationCatalogQueryPinned,
  });
  const groupPollingForegroundMs = standardGroupRoomActive
    ? (groupStreamConnected ? false : 3_000)
    : false;
  const groupPollingBackgroundMs = standardGroupRoomActive
    && groupBackgroundSyncActive
    && !groupStreamConnected
    ? ACTIVE_BACKGROUND_SYNC_POLL_MS
    : false;
  const groupDetailPollingResolver = useAdaptivePollingResolver({
    foregroundMs: groupPollingForegroundMs,
    backgroundMs: groupPollingBackgroundMs,
    pageVisible: chatPollingVisible,
    pinned: chatStartupWarmupActive || groupBackgroundSyncActive,
    pinnedForQuery: groupPollingDetailPinned,
  });

  const runtimeQuery = useQuery({
    queryKey: queryKeys.runtimeSummary(),
    queryFn: ({ signal }) => fetchRuntimeSummary({ signal }),
    enabled: runtimeStatusPollingEnabled,
    refetchInterval: query => runtimeSummaryInterval(
      runtimePollingResolver(query), query.state.data,
      chatStartupWarmupActive || Boolean(query.state.error) || runtimeSummaryQueryPinned(query),
    ),
    refetchIntervalInBackground: chatSecondaryPollPolicy.secondaryRefetchIntervalInBackground,
    structuralSharing: shareRuntimeSummaryIfOnlyVolatileChanged,
  });
  const sessionsPolling = chatLiveQueryPolicy.sessionsPolling;
  const sessionsPollingResolver = useAdaptivePollingResolver({
    foregroundMs: sessionsPolling?.foregroundMs
      ?? chatLiveQueryPolicy.sessionsRefetchInterval
      ?? false,
    backgroundMs: sessionsPolling?.backgroundMs
      ?? chatLiveQueryPolicy.sessionsRefetchInterval
      ?? false,
    pageVisible: chatPollingVisible,
    pinned: chatStartupWarmupActive
      || runtimeHasChatTurnForSession(runtimeQuery.data, activeSessionId),
    pinnedForQuery: sessionIndexQueryPinned,
  });
  const configSummaryQuery = useQuery({
    queryKey: queryKeys.configPublic(),
    queryFn: ({ signal }) => fetchConfigBootstrap({ signal }),
    staleTime: 30_000,
  });
  const [selectedAgentId, setSelectedAgentId] = useState("");
  const [directoryReadyWaitExpired, setDirectoryReadyWaitExpired] = useState(false);
  const directoryWaitStartedAtRef = useRef<number | null>(null);
  const activeSessionBootstrapQuery = useQuery({
    ...chatWorkbenchBootstrapQueryOptions(queryClient),
    enabled: sessionDirectoryEnabled,
  });
  const bootstrapSettled = !sessionDirectoryEnabled || activeSessionBootstrapQuery.isFetched
    || activeSessionBootstrapQuery.isError || directoryReadyWaitExpired;
  const bootstrapDirectoryReady = activeSessionBootstrapQuery.data?.directoryReady !== false;
  const initialBootstrapPending = !activeSessionBootstrapQuery.isFetched
    && !activeSessionBootstrapQuery.isError && activeSessionBootstrapQuery.fetchStatus === "fetching";
  // Bounded fallback: if the directory never reports ready, open the gate so the
  // index recovers through the normal poll cycle instead of waiting forever.
  useEffect(() => {
    if (!sessionDirectoryEnabled || (!initialBootstrapPending && bootstrapDirectoryReady)
      || activeSessionBootstrapQuery.isError || directoryReadyWaitExpired) {
      directoryWaitStartedAtRef.current = null;
      return;
    }
    const startedAt = directoryWaitStartedAtRef.current ?? Date.now();
    directoryWaitStartedAtRef.current = startedAt;
    const timer = window.setTimeout(
      () => setDirectoryReadyWaitExpired(true),
      Math.max(0, DIRECTORY_READY_WAIT_TIMEOUT_MS - (Date.now() - startedAt)),
    );
    return () => window.clearTimeout(timer);
  }, [sessionDirectoryEnabled, initialBootstrapPending, bootstrapDirectoryReady, activeSessionBootstrapQuery.isError, directoryReadyWaitExpired]);
  const directoryGatePending = sessionDirectoryEnabled && !bootstrapDirectoryReady
    && !activeSessionBootstrapQuery.isError && !directoryReadyWaitExpired;
  // Target detail reads stay independent. Only an equivalent default directory
  // waits for bootstrap; search/custom ordering and error recovery read normally.
  const sessionIndexQueryEnabled = sessionDirectoryEnabled && shouldEnableSessionIndexQuery({
    hasRouteTarget: Boolean(input.requestedSessionId || input.requestedRoomId),
    hasActiveSession: Boolean(activeSessionId),
    bootstrapIsFetched: activeSessionBootstrapQuery.isFetched,
    bootstrapIsError: activeSessionBootstrapQuery.isError,
    bootstrapFetchStatus: activeSessionBootstrapQuery.fetchStatus,
    bootstrapMatchesIndex: !sessionQueryText.trim()
      && (!sessionListSort.trim() || sessionListSort.trim() === "updatedAt_desc"),
    directoryReady: bootstrapDirectoryReady,
    directoryReadyWaitExpired,
  });
  const modelLabelsById = useMemo(
    () => new Map(Object.entries(configSummaryQuery.data?.modelLabels ?? {})),
    [configSummaryQuery.data?.modelLabels],
  );
  const modelImageInputSupportById = useMemo(
    () => new Map(Object.entries(configSummaryQuery.data?.modelImageInputSupport ?? {})),
    [configSummaryQuery.data?.modelImageInputSupport],
  );
  const resolveModelLabel = useCallback(
    (modelId: string) => modelLabelsById.get(modelId),
    [modelLabelsById],
  );
  const rawSessionsQuery = useSessionIndexQuery({
    queryClient,
    queryText: sessionQueryText,
    enabled: sessionIndexQueryEnabled,
    refetchInterval: sessionsPollingResolver,
    refetchIntervalInBackground: chatLiveQueryPolicy.directRefetchIntervalInBackground,
    sort: sessionListSort,
  });
  const visibleSessionsData = useMemo(
    () => rawSessionsQuery.data?.filter((session) => isVisibleDirectSession(session)),
    [rawSessionsQuery.data],
  );
  const sessionsQuery = useMemo(
    () => ({
      ...rawSessionsQuery,
      data: visibleSessionsData,
    }),
    [rawSessionsQuery, visibleSessionsData],
  );
  const archivesEnabled = sessionDirectoryEnabled && input.showArchivedSessions;
  const archivedSessionsQuery = useInfiniteQuery({
    queryKey: queryKeys.sessionArchive(),
    initialPageParam: "",
    queryFn: ({ signal, pageParam }) => listArchivedChatSessions({ signal, cursor: pageParam }),
    getNextPageParam: (page) => page.nextCursor || undefined,
    enabled: archivesEnabled,
    staleTime: 5_000,
    select: combineArchivePages,
  });
  useRemainingPages(archivesEnabled, archivedSessionsQuery);
  const conversationsQueryRaw = useInfiniteQuery({
    queryKey: queryKeys.conversationsCatalogQuery(CONVERSATIONS_CATALOG_PAGE_SIZE),
    initialPageParam: "",
    enabled: sessionDirectoryEnabled && secondaryChatDataEnabled && bootstrapSettled,
    staleTime: 5_000,
    refetchInterval: conversationsPollingResolver,
    refetchIntervalInBackground: chatLiveQueryPolicy.sharedRefetchIntervalInBackground,
    queryFn: async ({ pageParam, signal }) => {
      const payload = await queryConversations({
        limit: CONVERSATIONS_CATALOG_PAGE_SIZE,
        cursor: String(pageParam || ""),
        type: "group_room",
      }, { signal });
      return {
        ...payload,
        items: filterOutTombstonedConversations(payload.items) ?? [],
      };
    },
    getNextPageParam: (lastPage) => lastPage.nextCursor || undefined,
  });
  useRemainingPages(sessionDirectoryEnabled && secondaryChatDataEnabled && bootstrapSettled, conversationsQueryRaw);
  const conversationsQuery = useMemo(() => {
    const data = filterOutTombstonedConversations(
      conversationsQueryRaw.data?.pages.flatMap((page) => page.items ?? []),
    );
    const lastPage = conversationsQueryRaw.data?.pages.at(-1);
    return {
      data,
      dataUpdatedAt: conversationsQueryRaw.dataUpdatedAt,
      error: conversationsQueryRaw.error,
      isError: conversationsQueryRaw.isError,
      isFetching: conversationsQueryRaw.isFetching,
      isLoading: conversationsQueryRaw.isLoading,
      refetch: conversationsQueryRaw.refetch,
      totalEstimate:
        typeof lastPage?.totalEstimate === "number"
          ? lastPage.totalEstimate
          : (data?.length ?? 0),
    };
  }, [conversationsQueryRaw]);
  const teamsQuery = useQuery({
    queryKey: queryKeys.teams(),
    queryFn: ({ signal }) => listTeams({ signal }),
    // Team membership also drives the global rail while the active transcript is loading.
    // Embedded views have no session directory and never need this catalogue.
    enabled: sessionDirectoryEnabled && (secondaryChatDataEnabled || Boolean(teamsPolling?.foregroundMs) || groupComposerOpen || standardGroupRoomActive),
    refetchInterval: teamsPollingResolver,
    refetchIntervalInBackground: chatSecondaryPollPolicy.secondaryRefetchIntervalInBackground,
  });
  const agentsQuery = useQuery({
    queryKey: queryKeys.agents(),
    queryFn: ({ signal }) => listAgentSummaries({ signal }),
    enabled:
      bootstrapSettled &&
      (secondaryChatDataEnabled || sessionIndexQueryEnabled || groupComposerOpen || standardGroupRoomActive),
    staleTime: 5_000,
  });
  const skillsQuery = useQuery({
    queryKey: queryKeys.skills(),
    queryFn: () => fetchSkillLibrary(),
    enabled: secondaryChatDataEnabled && Boolean(activeSessionId),
    staleTime: 60_000,
  });
  const slashCommandSuggestions = skillsQuery.data?.skills ?? [];
  /**
   * Slash panel catalog state (ZCode slashCommandPanelSections parity): the
   * panel renders loading/error placeholders for the skills section instead of
   * silently showing an empty list when the skill library query fails.
   */
  const slashSkillsCatalogState: "ready" | "loading" | "error" = skillsQuery.isError
    ? "error"
    : skillsQuery.isPending
      ? "loading"
      : "ready";
  const chatRoomModesQuery = useQuery({
    queryKey: queryKeys.chatRoomModes(),
    queryFn: () => listChatRoomModes(),
    enabled: groupComposerOpen || standardGroupRoomActive,
  });
  const chatRoomPurposesQuery = useQuery({
    queryKey: queryKeys.chatRoomPurposes(),
    queryFn: () => listChatRoomPurposes(),
    enabled: groupComposerOpen || standardGroupRoomActive,
  });
  const activeGroupRoomQuery = useQuery({
    queryKey: queryKeys.chatRoom(activeGroupRoomId || "none"),
    queryFn: ({ signal }) => fetchChatRoomDetail(activeGroupRoomId, { signal }),
    enabled: standardGroupRoomActive,
    refetchInterval: standardGroupRoomActive ? groupDetailPollingResolver : false,
    refetchIntervalInBackground: chatStartupWarmupActive || groupBackgroundSyncActive,
  });
  const projectAgentBusQuery = useQuery({
    queryKey: queryKeys.projectAgentBus(),
    queryFn: ({ signal }) => listProjectAgentBusTimeline(undefined, { signal }),
    enabled: projectBusActive,
    refetchInterval: projectBusPollingResolver,
    refetchIntervalInBackground: chatSecondaryPollPolicy.secondaryRefetchIntervalInBackground,
  });
  const expandedGroupAgentDetailQueries = useQueries({
    queries: expandedGroupAgentSessionIds.map((sessionId) => ({
      queryKey: queryKeys.groupExpandedSession(sessionId || "none"),
      queryFn: ({ signal }: { signal: AbortSignal }) => fetchSessionDetailWindow(sessionId, { messageLimit: 20, signal }),
      enabled: standardGroupRoomActive && Boolean(sessionId),
      // Match group room detail: only poll while SSE is not open (F2).
      refetchInterval: standardGroupRoomActive && sessionId ? groupDetailPollingResolver : false,
      refetchIntervalInBackground: chatStartupWarmupActive || groupBackgroundSyncActive,
    })),
  });

  return {
    runtimeQuery,
    configSummaryQuery,
    selectedAgentId,
    setSelectedAgentId,
    activeSessionBootstrapQuery,
    sessionIndexQueryEnabled,
    directoryGatePending,
    modelLabelsById,
    modelImageInputSupportById,
    resolveModelLabel,
    rawSessionsQuery,
    sessionsQuery,
    archivedSessionsQuery,
    conversationsQuery,
    teamsQuery,
    agentsQuery,
    skillsQuery,
    slashCommandSuggestions,
    slashSkillsCatalogState,
    chatRoomModesQuery,
    chatRoomPurposesQuery,
    activeGroupRoomQuery,
    projectAgentBusQuery,
    expandedGroupAgentDetailQueries,
  };
}
