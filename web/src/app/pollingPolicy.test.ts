import { describe, expect, it } from "vitest";
import { QueryClient, type Query } from "@tanstack/react-query";

import {
  ADAPTIVE_POLLING_TIERS_MS,
  SHELL_DEFERRED_POLL_BOOT_DELAY_MS,
  STARTUP_BACKGROUND_WARMUP_MS,
  adaptivePollingTiersMs,
  advanceAdaptivePollingState,
  createAdaptivePollingResolver,
  createAdaptivePollingState,
  isBootStaggeredPollReady,
  isDocumentVisible,
  isStartupWarmupActive,
  resolveAdaptivePollingInterval,
  resolveAdaptiveQueryPollingInterval,
  resolveLauncherStatusPollingInterval,
  resolvePollingInterval,
} from "./pollingPolicy";

describe("pollingPolicy", () => {
  it("treats visible and server-side unknown state as foreground", () => {
    expect(isDocumentVisible("visible")).toBe(true);
    expect(isDocumentVisible(undefined)).toBe(true);
  });

  it("treats hidden and prerendered documents as background", () => {
    expect(isDocumentVisible("hidden")).toBe(false);
    expect(isDocumentVisible("prerender")).toBe(false);
  });

  it("keeps polling fast only while visible by default", () => {
    expect(resolvePollingInterval(true, 5_000)).toBe(5_000);
    expect(resolvePollingInterval(false, 5_000)).toBe(false);
  });

  it("supports deliberate slow background polling for global lifecycle signals", () => {
    expect(resolvePollingInterval(false, 5_000, { backgroundMs: 30_000 })).toBe(30_000);
  });

  it("keeps foreground cadence for shutdown and other forced control paths", () => {
    expect(resolvePollingInterval(false, 1_000, { backgroundMs: 30_000, force: true })).toBe(1_000);
  });

  it("keeps startup warmup active until ready or timeout", () => {
    expect(isStartupWarmupActive(false, 0)).toBe(true);
    expect(isStartupWarmupActive(false, STARTUP_BACKGROUND_WARMUP_MS - 1)).toBe(true);
    expect(isStartupWarmupActive(false, STARTUP_BACKGROUND_WARMUP_MS)).toBe(false);
    expect(isStartupWarmupActive(true, 0)).toBe(false);
    expect(isStartupWarmupActive(false, 60_000, 0)).toBe(true);
  });

  it("holds boot-staggered polls back until the shell has been ready for the delay", () => {
    expect(isBootStaggeredPollReady(false, 0)).toBe(false);
    expect(isBootStaggeredPollReady(false, 60_000)).toBe(false);
    expect(isBootStaggeredPollReady(true, 0)).toBe(false);
    expect(isBootStaggeredPollReady(true, SHELL_DEFERRED_POLL_BOOT_DELAY_MS - 1)).toBe(false);
    expect(isBootStaggeredPollReady(true, SHELL_DEFERRED_POLL_BOOT_DELAY_MS)).toBe(true);
    expect(isBootStaggeredPollReady(true, 60_000)).toBe(true);
  });

  it("lets a zero boot-stagger delay disable the latch entirely", () => {
    expect(isBootStaggeredPollReady(true, 0, 0)).toBe(true);
    expect(isBootStaggeredPollReady(false, 0, 0)).toBe(false);
  });

  it("backs off Launcher status polling after the control plane settles", () => {
    expect(resolveLauncherStatusPollingInterval(true, { lifecycleChanging: false, commandActive: false })).toBe(15_000);
    expect(resolveLauncherStatusPollingInterval(false, { lifecycleChanging: false, commandActive: false })).toBe(60_000);
  });

  it("keeps Launcher status polling responsive while lifecycle commands are active", () => {
    expect(resolveLauncherStatusPollingInterval(true, { lifecycleChanging: true, commandActive: false })).toBe(4_000);
    expect(resolveLauncherStatusPollingInterval(false, { lifecycleChanging: false, commandActive: true })).toBe(15_000);
  });
});

function fakeQuery(state: Partial<Query["state"]>): Query {
  return {
    state: {
      data: undefined,
      dataUpdatedAt: 0,
      dataUpdateCount: 0,
      isInvalidated: false,
      status: "success",
      ...state,
    },
  } as unknown as Query;
}

function nextFetch(query: Query, data: unknown, extra: Partial<Query["state"]> = {}): Query {
  const nextState = {
    ...query.state,
    data,
    dataUpdatedAt: query.state.dataUpdatedAt + 1_000,
    dataUpdateCount: query.state.dataUpdateCount + 1,
    ...extra,
  };
  (query as unknown as { state: Query["state"] }).state = nextState as Query["state"];
  return query;
}

describe("adaptive polling policy", () => {
  it("starts at the first tier, steps on each unchanged interval, and caps at 60s", () => {
    expect(ADAPTIVE_POLLING_TIERS_MS).toEqual([3_000, 6_000, 12_000, 30_000, 60_000]);
    expect(adaptivePollingTiersMs(3_000)).toEqual(ADAPTIVE_POLLING_TIERS_MS);
    expect(adaptivePollingTiersMs(5_000)).toEqual([5_000, 10_000, 20_000, 40_000, 60_000]);
    expect(adaptivePollingTiersMs(20_000)).toEqual([20_000, 40_000, 60_000]);

    const interval = (unchangedCount: number) => resolveAdaptivePollingInterval({
      pageVisible: true,
      foregroundMs: 3_000,
      unchangedCount,
    });
    expect(interval(0)).toBe(3_000);
    expect(interval(1)).toBe(6_000);
    expect(interval(2)).toBe(12_000);
    expect(interval(3)).toBe(30_000);
    expect(interval(4)).toBe(60_000);
    expect(interval(99)).toBe(60_000);
  });

  it("pins the first tier while running or waiting on an approval", () => {
    expect(resolveAdaptivePollingInterval({
      pageVisible: true, foregroundMs: 3_000, unchangedCount: 4, running: true,
    })).toBe(3_000);
    expect(resolveAdaptivePollingInterval({
      pageVisible: true, foregroundMs: 3_000, unchangedCount: 4, pendingApproval: true,
    })).toBe(3_000);
    expect(resolveAdaptivePollingInterval({
      pageVisible: true, foregroundMs: 3_000, unchangedCount: 4, pinned: true,
    })).toBe(3_000);
  });

  it("keeps hidden pages on existing backgroundMs/false semantics without climbing tiers", () => {
    expect(resolveAdaptivePollingInterval({
      pageVisible: false, foregroundMs: 3_000, backgroundMs: 5_000, unchangedCount: 4, running: true,
    })).toBe(5_000);
    expect(resolveAdaptivePollingInterval({
      pageVisible: false, foregroundMs: 3_000, unchangedCount: 4,
    })).toBe(false);
    expect(resolveAdaptivePollingInterval({
      pageVisible: false, foregroundMs: false, backgroundMs: 5_000,
    })).toBe(5_000);
    expect(resolveAdaptivePollingInterval({
      pageVisible: false, foregroundMs: 3_000, backgroundMs: 5_000, force: true, unchangedCount: 2,
    })).toBe(12_000);
  });

  it("advances only on new data versions and resets on data changes or invalidation", () => {
    let state = createAdaptivePollingState();
    const data = { value: 1 };
    state = advanceAdaptivePollingState(state, { data, dataUpdatedAt: 1, dataUpdateCount: 1 });
    expect(state.unchangedCount).toBe(0);

    // Render-time re-evaluation with unchanged timestamps is idempotent.
    state = advanceAdaptivePollingState(state, { data, dataUpdatedAt: 1, dataUpdateCount: 1 });
    expect(state.unchangedCount).toBe(0);

    // Structural sharing keeps the same reference on a deep-equal poll, while
    // dataUpdatedAt/dataUpdateCount still advance.
    for (const expected of [1, 2, 3, 4]) {
      state = advanceAdaptivePollingState(state, {
        data,
        dataUpdatedAt: 1 + expected * 100,
        dataUpdateCount: 1 + expected,
      });
      expect(state.unchangedCount).toBe(expected);
    }
    // An unchanged poll past the cap stays at the cap index.
    state = advanceAdaptivePollingState(state, {
      data, dataUpdatedAt: 999, dataUpdateCount: 99,
    });
    expect(state.unchangedCount).toBe(4);

    const changed = { value: 2 };
    state = advanceAdaptivePollingState(state, {
      data: changed, dataUpdatedAt: 1_000, dataUpdateCount: 100,
    });
    expect(state.unchangedCount).toBe(0);

    state = advanceAdaptivePollingState(state, {
      data: changed, dataUpdatedAt: 1_100, dataUpdateCount: 101,
    });
    expect(state.unchangedCount).toBe(1);

    // invalidateQueries marks the query invalidated before refetch success.
    state = advanceAdaptivePollingState(state, {
      data: changed, dataUpdatedAt: 1_100, dataUpdateCount: 101, isInvalidated: true,
    });
    expect(state.unchangedCount).toBe(0);
    expect(state.resetPending).toBe(true);

    state = advanceAdaptivePollingState(state, {
      data: changed, dataUpdatedAt: 1_200, dataUpdateCount: 102,
    });
    expect(state.unchangedCount).toBe(0);
    expect(state.resetPending).toBe(false);
  });

  it("resets and pins the tier from pinnedForQuery", () => {
    const idle = { running: false };
    const running = { running: true };
    const query = fakeQuery({ data: idle, dataUpdatedAt: 1, dataUpdateCount: 1 });
    const resolver = createAdaptivePollingResolver({
      foregroundMs: 3_000,
      pageVisible: true,
      pinnedForQuery: (current) => Boolean((current.state.data as { running?: boolean } | undefined)?.running),
    });
    expect(resolver(query)).toBe(3_000);
    nextFetch(query, idle);
    expect(resolver(query)).toBe(6_000);
    nextFetch(query, idle);
    expect(resolver(query)).toBe(12_000);

    nextFetch(query, running);
    expect(resolver(query)).toBe(3_000);
    nextFetch(query, running);
    expect(resolver(query)).toBe(3_000);

    nextFetch(query, idle);
    expect(resolver(query)).toBe(3_000);
    nextFetch(query, idle);
    expect(resolver(query)).toBe(6_000);
  });

  it("backs off per unchanged fetch with a real QueryClient, resets on setQueryData and invalidateQueries", async () => {
    const client = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity, gcTime: Infinity } },
    });
    let payload = { value: 1 };
    await client.fetchQuery({ queryKey: ["adaptive-real"], queryFn: async () => ({ ...payload }) });
    const query = client.getQueryCache().find({ queryKey: ["adaptive-real"], exact: true });
    expect(query).toBeTruthy();
    const resolver = createAdaptivePollingResolver({ foregroundMs: 3_000, pageVisible: true });
    expect(resolver(query!)).toBe(3_000);

    for (const expected of [6_000, 12_000, 30_000, 60_000, 60_000]) {
      await query!.fetch();
      expect(resolver(query!)).toBe(expected);
    }

    // setQueryData with changed content resets to the first tier.
    client.setQueryData(["adaptive-real"], { value: 99 });
    expect(resolver(query!)).toBe(3_000);

    // A changed refetch also stays at the first tier, then unchanged polls climb again.
    payload = { value: 2 };
    await query!.fetch();
    expect(resolver(query!)).toBe(3_000);
    await query!.fetch();
    expect(resolver(query!)).toBe(6_000);
    await query!.fetch();
    expect(resolver(query!)).toBe(12_000);

    // invalidateQueries resets the ladder even if the refetch returns the same payload.
    await client.invalidateQueries({ queryKey: ["adaptive-real"], refetchType: "none" });
    expect(resolver(query!)).toBe(3_000);
    await query!.fetch();
    expect(resolver(query!)).toBe(3_000);
    await query!.fetch();
    expect(resolver(query!)).toBe(6_000);
    client.clear();
  });

  it("keeps backoff state isolated per query object", () => {
    const resolver = createAdaptivePollingResolver({ foregroundMs: 3_000, pageVisible: true });
    const dataA = { a: 1 };
    const dataB = { b: 1 };
    const queryA = fakeQuery({ data: dataA, dataUpdatedAt: 1, dataUpdateCount: 1 });
    const queryB = fakeQuery({ data: dataB, dataUpdatedAt: 1, dataUpdateCount: 1 });
    expect(resolver(queryA)).toBe(3_000);
    expect(resolver(queryB)).toBe(3_000);

    for (const expected of [6_000, 12_000, 30_000, 60_000]) {
      nextFetch(queryA, dataA);
      expect(resolver(queryA)).toBe(expected);
    }
    expect(resolver(queryB)).toBe(3_000);
    nextFetch(queryB, dataB);
    expect(resolver(queryB)).toBe(6_000);
    expect(resolver(queryA)).toBe(60_000);
  });

  it("reset hidden queries to the first tier and returns backgroundMs/false until visible", () => {
    const data = { a: 1 };
    const query = fakeQuery({ data, dataUpdatedAt: 1, dataUpdateCount: 1 });
    const visible = createAdaptivePollingResolver({
      foregroundMs: 3_000, backgroundMs: 5_000, pageVisible: true,
    });
    expect(visible(query)).toBe(3_000);
    nextFetch(query, data);
    expect(visible(query)).toBe(6_000);

    const hidden = createAdaptivePollingResolver({
      foregroundMs: 3_000, backgroundMs: 5_000, pageVisible: false,
    });
    expect(hidden(query)).toBe(5_000);
    expect(resolveAdaptiveQueryPollingInterval(query, {
      foregroundMs: 3_000, backgroundMs: 5_000, pageVisible: false,
    })).toBe(5_000);
    expect(visible(query)).toBe(3_000);

    const hiddenDisabled = createAdaptivePollingResolver({
      foregroundMs: 3_000, pageVisible: false,
    });
    expect(hiddenDisabled(query)).toBe(false);
  });
});
