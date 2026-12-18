import { useCallback, useEffect, useState } from "react";
import type { Query } from "@tanstack/react-query";

export type PollingInterval = number | false;
/** Structural supertype accepted by TanStack's per-query refetchInterval callback. */
export type PollingQuery = Query<any, any, any, any>;
export type PollingIntervalResolver = (query: PollingQuery) => PollingInterval;

/** Foreground/background pair resolved by a policy; adaptive wrappers consume it. */
export type AdaptivePollingTarget = {
  foregroundMs: PollingInterval;
  backgroundMs?: PollingInterval;
};

/**
 * Adaptive polling ladder for chat live queries: the first tier starts at the
 * query's existing foreground cadence, then climbs while consecutive polls
 * return unchanged data, capped at 60s. Hidden pages never climb this ladder;
 * they keep the existing `backgroundMs` / false semantics.
 */
export const ADAPTIVE_POLLING_TIERS_MS = [3_000, 6_000, 12_000, 30_000, 60_000] as const;
export const ADAPTIVE_POLLING_CAP_MS = ADAPTIVE_POLLING_TIERS_MS[ADAPTIVE_POLLING_TIERS_MS.length - 1];
export const ADAPTIVE_POLLING_MAX_STEP = ADAPTIVE_POLLING_TIERS_MS.length - 1;

export const STARTUP_BACKGROUND_WARMUP_MS = 45_000;
export const SHELL_DEFERRED_POLL_BOOT_DELAY_MS = 6_000;

export function isDocumentVisible(visibilityState?: string): boolean {
  return visibilityState === undefined || visibilityState === "visible";
}

export function currentDocumentVisible(): boolean {
  if (typeof document === "undefined") {
    return true;
  }
  return isDocumentVisible(document.visibilityState);
}

export function resolvePollingInterval(
  pageVisible: boolean,
  foregroundMs: PollingInterval,
  options: {
    backgroundMs?: PollingInterval;
    force?: boolean;
  } = {},
): PollingInterval {
  if (options.force || pageVisible) {
    return foregroundMs;
  }
  return options.backgroundMs ?? false;
}

/**
 * Builds a query's backoff ladder from its existing foreground cadence. The
 * canonical 3s base keeps the hand-tuned 3/6/12/30/60 schedule; other bases
 * double until they reach the same 60s cap (for example 5s -> 5/10/20/40/60).
 */
export function adaptivePollingTiersMs(baseMs: number, capMs = ADAPTIVE_POLLING_CAP_MS): readonly number[] {
  if (!Number.isFinite(baseMs) || baseMs <= 0) {
    return ADAPTIVE_POLLING_TIERS_MS;
  }
  if (!Number.isFinite(capMs) || capMs <= baseMs) {
    return [baseMs];
  }
  if (baseMs === ADAPTIVE_POLLING_TIERS_MS[0]) {
    const capped = ADAPTIVE_POLLING_TIERS_MS.filter((tier) => tier <= capMs);
    if (capped.length > 0 && capped[capped.length - 1] !== capMs) {
      return [...capped, capMs];
    }
    return capped.length > 0 ? capped : [capMs];
  }
  const tiers: number[] = [];
  let value = baseMs;
  while (value < capMs) {
    tiers.push(value);
    if (value > capMs / 2) {
      break;
    }
    value *= 2;
  }
  tiers.push(capMs);
  return tiers;
}

export type AdaptivePollingIntervalInput = {
  pageVisible: boolean;
  foregroundMs?: PollingInterval | undefined;
  backgroundMs?: PollingInterval | undefined;
  force?: boolean;
  tiersMs?: readonly number[];
  unchangedCount?: number;
  /** Running work, pending approvals, startup warmup, or any caller pin. */
  pinned?: boolean;
  running?: boolean;
  pendingApproval?: boolean;
};

/**
 * Pure adaptive interval resolver. Visible pages use the foreground ladder;
 * running/pending states stay pinned to the first tier; hidden pages keep the
 * existing backgroundMs/false semantics and never climb the foreground ladder.
 */
export function resolveAdaptivePollingInterval(input: AdaptivePollingIntervalInput): PollingInterval {
  const foregroundMs = typeof input.foregroundMs === "number"
    && Number.isFinite(input.foregroundMs)
    && input.foregroundMs > 0
    ? input.foregroundMs
    : false;
  if (!input.force && !input.pageVisible) {
    return input.backgroundMs ?? false;
  }
  if (foregroundMs === false) {
    return false;
  }
  const pinned = input.pinned === true || input.running === true || input.pendingApproval === true;
  if (pinned) {
    return foregroundMs;
  }
  const tiers = input.tiersMs ?? adaptivePollingTiersMs(foregroundMs);
  const step = Math.min(Math.max(0, Math.floor(input.unchangedCount ?? 0)), tiers.length - 1);
  return tiers[step] ?? foregroundMs;
}

export type AdaptivePollingState = {
  hasData: boolean;
  dataRef: unknown;
  hasObservation: boolean;
  fingerprint: unknown;
  dataUpdatedAt: number;
  dataUpdateCount: number;
  unchangedCount: number;
  resetPending: boolean;
};

export function createAdaptivePollingState(): AdaptivePollingState {
  return {
    hasData: false,
    dataRef: undefined,
    hasObservation: false,
    fingerprint: undefined,
    dataUpdatedAt: 0,
    dataUpdateCount: 0,
    unchangedCount: 0,
    resetPending: false,
  };
}

export type AdaptivePollingQueryStateSnapshot = {
  data?: unknown;
  dataUpdatedAt?: number;
  dataUpdateCount?: number;
  isInvalidated?: boolean;
  status?: string;
};

export type AdaptivePollingTransitionOptions = {
  pinned?: boolean;
  /** Optional cheap fingerprint; defaults to the structural-sharing reference. */
  fingerprint?: (data: unknown) => unknown;
};

function pollingNumber(value: unknown): number {
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

/**
 * Pure per-query transition for the adaptive ladder.
 *
 * A query only climbs when a new fetch/update completed (dataUpdatedAt,
 * dataUpdateCount, or a changed reference observed) and its fingerprint
 * stayed equal. Render-time re-evaluations with the same state are idempotent.
 * Invalidation/error resets, data changes, and explicit setQueryData writes
 * move back to the first tier. Passing `pinned` keeps the first tier and
 * clears accumulated backoff so releasing the pin starts fresh.
 */
export function advanceAdaptivePollingState(
  previous: AdaptivePollingState | undefined,
  snapshot: AdaptivePollingQueryStateSnapshot,
  options: AdaptivePollingTransitionOptions = {},
): AdaptivePollingState {
  const base = previous ?? createAdaptivePollingState();
  const dataUpdatedAt = pollingNumber(snapshot.dataUpdatedAt);
  const dataUpdateCount = pollingNumber(snapshot.dataUpdateCount);
  const hasData = snapshot.data !== undefined;
  const invalidated = snapshot.isInvalidated === true || snapshot.status === "error";
  const timestampsChanged = dataUpdatedAt !== base.dataUpdatedAt || dataUpdateCount !== base.dataUpdateCount;
  const sameDataRef = hasData && base.hasData && base.dataRef === snapshot.data && !timestampsChanged;

  if (!hasData) {
    return {
      hasData: false,
      dataRef: undefined,
      hasObservation: false,
      fingerprint: undefined,
      dataUpdatedAt,
      dataUpdateCount,
      unchangedCount: 0,
      resetPending: invalidated,
    };
  }

  // Avoid recomputing a caller fingerprint on render-only re-evaluations that
  // did not touch the data reference or its version timestamps.
  const fingerprint = sameDataRef
    ? base.fingerprint
    : (options.fingerprint ? options.fingerprint(snapshot.data) : snapshot.data);
  const fingerprintSame = base.hasObservation && Object.is(base.fingerprint, fingerprint);
  const newObservation = !base.hasObservation || timestampsChanged || !sameDataRef || !fingerprintSame;
  let unchangedCount = base.unchangedCount;
  let resetPending = base.resetPending;

  if (invalidated) {
    unchangedCount = 0;
    resetPending = true;
  } else if (newObservation) {
    const unchanged = base.hasObservation && fingerprintSame && !base.resetPending;
    unchangedCount = unchanged
      ? Math.min(base.unchangedCount + 1, ADAPTIVE_POLLING_MAX_STEP)
      : 0;
    resetPending = false;
  }
  if (options.pinned) {
    unchangedCount = 0;
  }

  return {
    hasData: true,
    dataRef: snapshot.data,
    hasObservation: true,
    fingerprint,
    dataUpdatedAt,
    dataUpdateCount,
    unchangedCount,
    resetPending,
  };
}

export type AdaptivePollingResolverOptions = {
  foregroundMs?: PollingInterval | undefined;
  backgroundMs?: PollingInterval | undefined;
  pageVisible?: boolean;
  force?: boolean;
  pinned?: boolean;
  running?: boolean;
  pendingApproval?: boolean;
  tiersMs?: readonly number[];
  fingerprint?: (data: unknown) => unknown;
  pinnedForQuery?: (query: PollingQuery) => boolean;
};

// State lives per Query object (never per module-wide key), so two queries on
// the same page keep independent ladders and a second QueryClient or tab cannot
// share or reset another query's backoff. The WeakMap lets removed queries GC.
const adaptivePollingStates = new WeakMap<object, AdaptivePollingState>();

/**
 * Evaluates an adaptive `refetchInterval` callback for one TanStack Query.
 * Hidden pages reset the ladder and return backgroundMs/false unchanged.
 */
export function resolveAdaptiveQueryPollingInterval(
  query: PollingQuery,
  options: AdaptivePollingResolverOptions,
): PollingInterval {
  const pageVisible = options.pageVisible ?? currentDocumentVisible();
  const force = options.force === true;
  if (!force && !pageVisible) {
    adaptivePollingStates.delete(query);
    return resolveAdaptivePollingInterval({
      pageVisible: false,
      foregroundMs: options.foregroundMs,
      backgroundMs: options.backgroundMs,
      force,
    });
  }
  const foregroundMs = typeof options.foregroundMs === "number"
    && Number.isFinite(options.foregroundMs)
    && options.foregroundMs > 0
    ? options.foregroundMs
    : false;
  if (foregroundMs === false) {
    adaptivePollingStates.delete(query);
    return false;
  }
  const pinned = options.pinned === true
    || options.running === true
    || options.pendingApproval === true
    || options.pinnedForQuery?.(query) === true;
  const queryState = query.state;
  const nextState = advanceAdaptivePollingState(
    adaptivePollingStates.get(query),
    {
      data: queryState.data,
      dataUpdatedAt: queryState.dataUpdatedAt,
      dataUpdateCount: queryState.dataUpdateCount,
      isInvalidated: queryState.isInvalidated,
      status: queryState.status,
    },
    {
      pinned,
      fingerprint: options.fingerprint,
    },
  );
  adaptivePollingStates.set(query, nextState);
  return resolveAdaptivePollingInterval({
    pageVisible: true,
    foregroundMs,
    backgroundMs: options.backgroundMs,
    force: true,
    pinned,
    unchangedCount: nextState.unchangedCount,
    tiersMs: options.tiersMs,
  });
}

export function createAdaptivePollingResolver(
  options: AdaptivePollingResolverOptions,
): PollingIntervalResolver {
  return (query: PollingQuery) => resolveAdaptiveQueryPollingInterval(query, options);
}

/** Stable refetchInterval callback for a React Query call site. */
export function useAdaptivePollingResolver(
  options: AdaptivePollingResolverOptions,
): PollingIntervalResolver {
  const {
    foregroundMs,
    backgroundMs,
    pageVisible,
    force,
    pinned,
    running,
    pendingApproval,
    tiersMs,
    fingerprint,
    pinnedForQuery,
  } = options;
  return useCallback(
    (query: PollingQuery) => resolveAdaptiveQueryPollingInterval(query, {
      foregroundMs,
      backgroundMs,
      pageVisible,
      force,
      pinned,
      running,
      pendingApproval,
      tiersMs,
      fingerprint,
      pinnedForQuery,
    }),
    [
      foregroundMs,
      backgroundMs,
      pageVisible,
      force,
      pinned,
      running,
      pendingApproval,
      tiersMs,
      fingerprint,
      pinnedForQuery,
    ],
  );
}

export function resolveLauncherStatusPollingInterval(
  pageVisible: boolean,
  options: {
    lifecycleChanging: boolean;
    commandActive: boolean;
  },
): PollingInterval {
  if (options.lifecycleChanging || options.commandActive) {
    return resolvePollingInterval(pageVisible, 4_000, { backgroundMs: 15_000 });
  }
  return resolvePollingInterval(pageVisible, 15_000, { backgroundMs: 60_000 });
}

export function isStartupWarmupActive(ready: boolean, elapsedMs: number, warmupMs = STARTUP_BACKGROUND_WARMUP_MS): boolean {
  if (ready) {
    return false;
  }
  return warmupMs <= 0 || elapsedMs < warmupMs;
}

export function usePageVisibility(): boolean {
  const [pageVisible, setPageVisible] = useState(currentDocumentVisible);

  useEffect(() => {
    if (typeof document === "undefined") {
      return;
    }

    const update = () => setPageVisible(currentDocumentVisible());
    document.addEventListener("visibilitychange", update);
    return () => {
      document.removeEventListener("visibilitychange", update);
    };
  }, []);

  return pageVisible;
}

export function useStartupWarmup(ready: boolean, warmupMs = STARTUP_BACKGROUND_WARMUP_MS): boolean {
  const [warmupActive, setWarmupActive] = useState(() => !ready);

  useEffect(() => {
    if (ready) {
      setWarmupActive(false);
      return;
    }
    setWarmupActive(true);
    if (warmupMs <= 0) {
      return;
    }
    const timer = window.setTimeout(() => {
      setWarmupActive(false);
    }, warmupMs);
    return () => {
      window.clearTimeout(timer);
    };
  }, [ready, warmupMs]);

  return warmupActive && !ready;
}

export function isBootStaggeredPollReady(
  ready: boolean,
  elapsedMs: number,
  delayMs = SHELL_DEFERRED_POLL_BOOT_DELAY_MS,
): boolean {
  if (!ready) {
    return false;
  }
  return delayMs <= 0 || elapsedMs >= delayMs;
}

/**
 * Boot-latch for chrome-only shell polls (git status badge, code freshness,
 * agent broadcast bell). Startup is a request volley: the route gate releases
 * the backlogged wave exactly when lifespan background tasks (registry repair,
 * git prewarm) start competing for the backend, so these non-critical badges
 * delay their first fetch a few seconds past shell-data-ready. The delay is a
 * per-mount boot latch: once elapsed it never re-applies, remounts included.
 */
export function useBootStaggeredPollReady(
  ready: boolean,
  delayMs = SHELL_DEFERRED_POLL_BOOT_DELAY_MS,
): boolean {
  const [elapsedSinceReadyMs, setElapsedSinceReadyMs] = useState(0);

  useEffect(() => {
    if (!ready || delayMs <= 0) {
      return;
    }
    const startedAt = Date.now();
    const timer = window.setTimeout(() => {
      setElapsedSinceReadyMs(Date.now() - startedAt);
    }, delayMs);
    return () => {
      window.clearTimeout(timer);
    };
  }, [ready, delayMs]);

  return isBootStaggeredPollReady(ready, elapsedSinceReadyMs, delayMs);
}
