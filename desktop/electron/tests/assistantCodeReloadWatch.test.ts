/** Dependency-injected coverage for the idle assistant-host code-reload watch. */
import { readFileSync } from "node:fs";
import { describe, expect, it, vi } from "vitest";
import {
  ASSISTANT_CODE_RELOAD_INTERVAL_MS,
  createAssistantCodeReloadWatchState,
  defaultFetchAssistantCodeFreshness,
  parseAssistantCodeFreshness,
  runAssistantCodeReloadCheck,
  startAssistantCodeReloadWatch,
  type AssistantCodeReloadDeps,
} from "../src/assistant/codeReloadWatch.js";

function assistantHostPanel(overrides: Record<string, unknown> = {}) {
  return {
    available: true,
    reason: null,
    stale: true,
    runningHead: "b".repeat(40),
    currentHead: "c".repeat(40),
    sourceRoot: "D:/dev-projects/Vibelution",
    pid: 900,
    startedAt: "2026-12-01T00:00:00Z",
    observedAt: "2026-12-01T01:00:00Z",
    changedPathCounts: { backend: 0, assistant_host: 3 },
    ...overrides,
  };
}

function freshnessPayload(options: { action?: "none" | "reload_assistant_host"; assistantHost?: Record<string, unknown> } = {}) {
  return {
    schemaVersion: 3,
    verdict: "current",
    backend: { available: true, behind: false },
    frontend: { available: true, stale: false },
    assistantHost: options.assistantHost ?? assistantHostPanel(),
    layers: {
      frontend: { current: true, action: "none" },
      backend: { current: true, action: "none" },
      desktopShell: { current: true, action: "none" },
      assistantHost: { current: false, action: options.action ?? "reload_assistant_host" },
    },
    requiredAction: options.action ?? "reload_assistant_host",
  };
}

type Harness = {
  deps: AssistantCodeReloadDeps;
  state: ReturnType<typeof createAssistantCodeReloadWatchState>;
  hostState: { value: string };
  lifecycle: ReturnType<typeof vi.fn>;
  reload: ReturnType<typeof vi.fn>;
  fetchFreshness: ReturnType<typeof vi.fn>;
  log: ReturnType<typeof vi.fn>;
  now: { value: number };
};

function harness(options: { freshness?: unknown; lifecycleState?: "idle" | "active" | "unknown" | "unobservable" } = {}): Harness {
  const hostState = { value: "ready" };
  const lifecycle = vi.fn(async () => options.lifecycleState ?? "idle");
  const reload = vi.fn(async () => ({ reloaded: true, state: "ready" }));
  const fetchFreshness = vi.fn(async () => options.freshness ?? freshnessPayload());
  const log = vi.fn();
  const now = { value: 1_000_000 };
  return {
    deps: {
      host: { state: () => hostState.value, lifecycleStatus: lifecycle, reload },
      fetchFreshness,
      log,
      now: () => now.value,
    },
    state: createAssistantCodeReloadWatchState(),
    hostState,
    lifecycle,
    reload,
    fetchFreshness,
    log,
    now,
  };
}

describe("runAssistantCodeReloadCheck", () => {
  it("skips without probing anything when the host view is not ready", async () => {
    for (const state of ["stopped", "starting", "stopping", "failed"]) {
      const h = harness();
      h.hostState.value = state;
      await expect(runAssistantCodeReloadCheck(h.state, h.deps)).resolves.toEqual({ kind: "skipped", reason: "host_not_ready" });
      expect(h.fetchFreshness).not.toHaveBeenCalled();
      expect(h.reload).not.toHaveBeenCalled();
    }
  });

  it("skips silently when the freshness fetch fails or the payload is unusable", async () => {
    const failing = harness();
    failing.fetchFreshness.mockRejectedValueOnce(new Error("backend down"));
    await expect(runAssistantCodeReloadCheck(failing.state, failing.deps)).resolves.toEqual({ kind: "skipped", reason: "freshness_unavailable" });
    expect(failing.reload).not.toHaveBeenCalled();
    expect(failing.log).toHaveBeenCalledWith(expect.stringContaining("freshness_unavailable"));

    const malformed = harness({ freshness: { layers: { assistantHost: { current: false, action: "reload_assistant_host" } } } });
    await expect(runAssistantCodeReloadCheck(malformed.state, malformed.deps)).resolves.toEqual({ kind: "skipped", reason: "freshness_unavailable" });
    expect(malformed.reload).not.toHaveBeenCalled();
  });

  it("skips when the layered action is not a reload", async () => {
    const h = harness({ freshness: freshnessPayload({ action: "none" }) });
    await expect(runAssistantCodeReloadCheck(h.state, h.deps)).resolves.toEqual({ kind: "skipped", reason: "action_not_required" });
    // No lifecycle probe and no reload for an up-to-date layer.
    expect(h.lifecycle).not.toHaveBeenCalled();
    expect(h.reload).not.toHaveBeenCalled();
  });

  it("skips the reload while the host lifecycle is not idle", async () => {
    for (const lifecycleState of ["active", "unknown", "unobservable"] as const) {
      const h = harness({ lifecycleState });
      await expect(runAssistantCodeReloadCheck(h.state, h.deps)).resolves.toEqual({ kind: "skipped", reason: "host_busy" });
      expect(h.reload).not.toHaveBeenCalled();
    }
  });

  it("reloads an idle stale host exactly once per version combination", async () => {
    const h = harness();
    await expect(runAssistantCodeReloadCheck(h.state, h.deps)).resolves.toEqual({ kind: "reloaded" });
    expect(h.reload).toHaveBeenCalledTimes(1);
    // The same stale payload again must not loop: one log line, no second reload.
    await expect(runAssistantCodeReloadCheck(h.state, h.deps)).resolves.toEqual({ kind: "skipped", reason: "already_reloaded" });
    expect(h.reload).toHaveBeenCalledTimes(1);
    expect(h.log).toHaveBeenCalledWith(expect.stringContaining("already_reloaded"));
    // A different version combination (new runningHead) reloads again.
    h.fetchFreshness.mockResolvedValue(freshnessPayload({ assistantHost: assistantHostPanel({ runningHead: "d".repeat(40) }) }));
    await expect(runAssistantCodeReloadCheck(h.state, h.deps)).resolves.toEqual({ kind: "reloaded" });
    expect(h.reload).toHaveBeenCalledTimes(2);
  });

  it("caps automatic reloads at 3 per rolling 10-minute window", async () => {
    const h = harness();
    const combinations = [0, 1, 2, 3, 4].map(index =>
      freshnessPayload({ assistantHost: assistantHostPanel({ runningHead: String(index).repeat(40) }) }));
    let call = 0;
    h.fetchFreshness.mockImplementation(async () => combinations[Math.min(call++, combinations.length - 1)]!);
    // Three attempts land inside the budget window…
    for (const expected of [{ kind: "reloaded" }, { kind: "reloaded" }, { kind: "reloaded" }]) {
      await expect(runAssistantCodeReloadCheck(h.state, h.deps)).resolves.toEqual(expected);
    }
    // …the fourth is refused by the global safety valve.
    await expect(runAssistantCodeReloadCheck(h.state, h.deps)).resolves.toEqual({ kind: "skipped", reason: "budget_exhausted" });
    expect(h.reload).toHaveBeenCalledTimes(3);
    // The window rolls: after 10 minutes the budget is whole again.
    h.now.value += 600_001;
    await expect(runAssistantCodeReloadCheck(h.state, h.deps)).resolves.toEqual({ kind: "reloaded" });
    expect(h.reload).toHaveBeenCalledTimes(4);
  });

  it("counts a throwing reload against the budget and never throws", async () => {
    const h = harness();
    h.reload.mockRejectedValue(new Error("ASSISTANT_LIFECYCLE_CLOSING"));
    await expect(runAssistantCodeReloadCheck(h.state, h.deps)).resolves.toEqual({ kind: "reload_failed", state: "ASSISTANT_HOST_RESTART_FAILED" });
    // The failed attempt spent one budget slot, but the key is not memorized:
    // a fresh combination may retry until the budget runs out.
    h.fetchFreshness.mockResolvedValue(freshnessPayload({ assistantHost: assistantHostPanel({ runningHead: "e".repeat(40) }) }));
    await expect(runAssistantCodeReloadCheck(h.state, h.deps)).resolves.toEqual({ kind: "reload_failed", state: "ASSISTANT_HOST_RESTART_FAILED" });
    h.fetchFreshness.mockResolvedValue(freshnessPayload({ assistantHost: assistantHostPanel({ runningHead: "f".repeat(40) }) }));
    await expect(runAssistantCodeReloadCheck(h.state, h.deps)).resolves.toEqual({ kind: "reload_failed", state: "ASSISTANT_HOST_RESTART_FAILED" });
    h.fetchFreshness.mockResolvedValue(freshnessPayload({ assistantHost: assistantHostPanel({ runningHead: "0".repeat(40) }) }));
    await expect(runAssistantCodeReloadCheck(h.state, h.deps)).resolves.toEqual({ kind: "skipped", reason: "budget_exhausted" });
    expect(h.reload).toHaveBeenCalledTimes(3);
  });

  it("reports a non-reloaded outcome without memorizing the combination", async () => {
    const h = harness();
    h.reload.mockResolvedValue({ reloaded: false, state: "failed" });
    await expect(runAssistantCodeReloadCheck(h.state, h.deps)).resolves.toEqual({ kind: "reload_failed", state: "failed" });
    // Not memorized: the same combination can be retried on the next idle pass.
    await expect(runAssistantCodeReloadCheck(h.state, h.deps)).resolves.toEqual({ kind: "reload_failed", state: "failed" });
    expect(h.reload).toHaveBeenCalledTimes(2);
  });

  it("is single-flight: a running pass blocks re-entry", async () => {
    const h = harness();
    let release!: (value: { reloaded: boolean; state: string }) => void;
    h.reload.mockImplementation(() => new Promise<{ reloaded: boolean; state: string }>((resolve) => { release = resolve; }));
    const first = runAssistantCodeReloadCheck(h.state, h.deps);
    await expect(runAssistantCodeReloadCheck(h.state, h.deps)).resolves.toEqual({ kind: "skipped", reason: "already_running" });
    release({ reloaded: true, state: "ready" });
    await expect(first).resolves.toEqual({ kind: "reloaded" });
    // The flag clears when the pass settles.
    h.reload.mockResolvedValue({ reloaded: true, state: "ready" });
    h.fetchFreshness.mockResolvedValue(freshnessPayload({ assistantHost: assistantHostPanel({ runningHead: "1".repeat(40) }) }));
    await expect(runAssistantCodeReloadCheck(h.state, h.deps)).resolves.toEqual({ kind: "reloaded" });
  });

  it("treats a malformed reload outcome as a failed attempt instead of crashing", async () => {
    for (const malformed of [undefined, null, { state: "ready" }, { reloaded: "yes", state: "ready" }, "ready"]) {
      const h = harness();
      h.reload.mockResolvedValueOnce(malformed);
      await expect(runAssistantCodeReloadCheck(h.state, h.deps))
        .resolves.toEqual({ kind: "reload_failed", state: "ASSISTANT_HOST_RESTART_FAILED" });
      expect(h.log).toHaveBeenCalledWith(expect.stringContaining("malformed_outcome"));
      // The spent attempt consumed one budget slot, and the next pass can retry.
      h.fetchFreshness.mockResolvedValue(freshnessPayload({ assistantHost: assistantHostPanel({ runningHead: "1".repeat(40) }) }));
      await expect(runAssistantCodeReloadCheck(h.state, h.deps)).resolves.toEqual({ kind: "reloaded" });
    }
  });
});

describe("startAssistantCodeReloadWatch", () => {
  type FakeTimer = { handler: () => void };
  function fakeScheduler() {
    const timers: FakeTimer[] = [];
    return {
      timers,
      scheduler: {
        setInterval: (handler: () => void, ms: number) => {
          expect(ms).toBe(ASSISTANT_CODE_RELOAD_INTERVAL_MS);
          const timer: FakeTimer = { handler };
          timers.push(timer);
          return timer;
        },
        clearInterval: (handle: unknown) => {
          const index = timers.indexOf(handle as FakeTimer);
          if (index >= 0) timers.splice(index, 1);
        },
      },
    };
  }

  it("ticks on the interval, reloads a stale idle host, and stops cleanly", async () => {
    const { timers, scheduler } = fakeScheduler();
    const h = harness();
    const watch = startAssistantCodeReloadWatch({ ...h.deps, scheduler });
    expect(timers).toHaveLength(1);
    timers[0]!.handler();
    await vi.waitFor(() => expect(h.reload).toHaveBeenCalledTimes(1));
    // Same combination: subsequent ticks never reload again.
    timers[0]!.handler();
    await vi.waitFor(() => expect(h.log).toHaveBeenCalledWith(expect.stringContaining("already_reloaded")));
    expect(h.reload).toHaveBeenCalledTimes(1);
    watch.stop();
    expect(timers).toHaveLength(0);
    // After stop the timer is gone, so no further pass can run.
    expect(timers).toHaveLength(0);
    expect(h.reload).toHaveBeenCalledTimes(1);
  });

  it("keeps a tick error logged instead of crashing the interval", async () => {
    const { timers, scheduler } = fakeScheduler();
    const h = harness();
    h.fetchFreshness.mockRejectedValue(new Error("transport exploded"));
    const watch = startAssistantCodeReloadWatch({ ...h.deps, scheduler });
    timers[0]!.handler();
    await vi.waitFor(() => expect(h.log).toHaveBeenCalledWith(expect.stringContaining("freshness_unavailable")));
    watch.stop();
  });
});

describe("parseAssistantCodeFreshness", () => {
  it("accepts the contract slice and ignores extra backend fields", () => {
    const payload = { ...freshnessPayload(), unknownFutureField: { nested: true } };
    expect(parseAssistantCodeFreshness(payload)?.assistantHost.currentHead).toBe("c".repeat(40));
    expect(parseAssistantCodeFreshness({ ...payload, layers: { ...payload.layers, futureLayer: { current: true } } }))
      .not.toBeNull();
  });

  it("rejects wrong shapes as unavailable", () => {
    for (const value of [null, undefined, 42, "payload", [], {}, { layers: {} }, { assistantHost: { stale: "yes" } },
      { assistantHost: assistantHostPanel({ changedPathCounts: { backend: "0", assistant_host: 0 } }) },
      { assistantHost: assistantHostPanel(), layers: { assistantHost: { current: false, action: "restart_everything" } } }]) {
      expect(parseAssistantCodeFreshness(value)).toBeNull();
    }
  });
});

/** Source contract: the watch is wired in the Electron main process. */
describe("main.ts wiring contract", () => {
  it("starts the watch with the resident host and stops it inside stopLauncherAssistant", () => {
    const source = readFileSync(new URL("../src/main.ts", import.meta.url), "utf8");
    // Started with the resident host, fed from the orchestrated workbench URL.
    expect(source).toContain("assistantCodeReloadWatch = startAssistantCodeReloadWatch({");
    expect(source).toContain("fetchFreshness: defaultFetchAssistantCodeFreshness({ port: assistantWatchPort })");
    // Stopped and cleared inside the assistant stop path, not only at exit.
    const stopStart = source.indexOf("async function stopLauncherAssistant");
    expect(stopStart).toBeGreaterThan(-1);
    const stopBody = source.slice(stopStart, source.indexOf("\n}\n", stopStart));
    expect(stopBody).toContain("assistantCodeReloadWatch?.stop()");
    expect(stopBody).toContain("assistantCodeReloadWatch = null");
  });
});

describe("defaultFetchAssistantCodeFreshness", () => {
  it("fetches the control token once and reads code freshness with the header", async () => {
    const fetchImpl = vi.fn()
      .mockResolvedValueOnce(new Response(JSON.stringify({ controlToken: " token-1 " }), { status: 200 }))
      .mockResolvedValueOnce(Response.json(freshnessPayload()));
    const read = defaultFetchAssistantCodeFreshness({ port: 8000, fetchImpl: fetchImpl as unknown as typeof fetch });
    await expect(read()).resolves.toBeTruthy();
    expect(fetchImpl).toHaveBeenCalledTimes(2);
    expect(String(fetchImpl.mock.calls[0]![0])).toBe("http://127.0.0.1:8000/api/control-token");
    expect(String(fetchImpl.mock.calls[1]![0])).toBe("http://127.0.0.1:8000/api/runtime/code-freshness");
    expect((fetchImpl.mock.calls[1]![1] as RequestInit).headers).toEqual({ "X-Vibelution-Control-Token": "token-1" });
  });

  it("throws on a missing token or a non-200 answer so the watch skips", async () => {
    const noToken = defaultFetchAssistantCodeFreshness({
      port: 8000,
      fetchImpl: vi.fn().mockResolvedValue(new Response(JSON.stringify({}), { status: 200 })) as unknown as typeof fetch,
    });
    await expect(noToken()).rejects.toThrow("control token");
    const badStatus = defaultFetchAssistantCodeFreshness({
      port: 8000,
      fetchImpl: vi.fn()
        .mockResolvedValueOnce(new Response(JSON.stringify({ controlToken: "t" }), { status: 200 }))
        .mockResolvedValueOnce(new Response("no", { status: 500 })) as unknown as typeof fetch,
    });
    await expect(badStatus()).rejects.toThrow("HTTP 500");
  });
});
