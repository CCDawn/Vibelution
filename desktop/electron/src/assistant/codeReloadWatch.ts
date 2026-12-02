/**
 * Idle auto-reload watch for the resident personal-assistant host.
 *
 * The unpackaged host runs repository code directly, so merged assistant code
 * keeps the old interpreter until the host is restarted. This watch polls the
 * workbench backend's code-freshness payload and, only when the host reports
 * the assistant-host layer stale AND its native lifecycle is idle, reloads it
 * (stop + start through the shell-owned host). It never interrupts a working
 * host: a busy lifecycle observation is skipped and the topbar button covers
 * the explicit case instead. All dependencies are injectable; the module never
 * spawns processes, opens windows, or creates a visible console, and every
 * failure only logs — an unusable probe must never break the shell.
 */

/** Default poll cadence. Exported so tests and wiring can read it. */
export const ASSISTANT_CODE_RELOAD_INTERVAL_MS = 60_000;
/** Global safety valve: at most this many automatic reloads … */
export const ASSISTANT_CODE_RELOAD_MAX_PER_WINDOW = 3;
/** … per rolling window (ms). */
export const ASSISTANT_CODE_RELOAD_WINDOW_MS = 600_000;

export const ASSISTANT_CODE_RELOAD_LOG_PREFIX = "ASSISTANT_CODE_RELOAD";

/** Workbench `GET /api/runtime/code-freshness` contract slice for the
 * assistant-host layer. The backend may return more fields; they are ignored. */
export type AssistantCodeReloadFreshness = {
  assistantHost: {
    available: boolean;
    reason: "host_not_running" | "fingerprint_unreadable" | "running_head_missing" | "packaged_or_other_source" | "covered_by_desktop_shell" | null;
    stale: boolean;
    runningHead: string | null;
    currentHead: string;
    sourceRoot: string | null;
    pid: number | null;
    startedAt: string | null;
    observedAt: string;
    changedPathCounts: { backend: number; assistant_host: number };
  };
  layers?: {
    assistantHost?: { current: boolean; action: "none" | "reload_assistant_host" };
  };
};

/** The slice of the shell-owned host this watch needs. */
export type AssistantCodeReloadHostView = {
  /** Shell view state; only "ready" hosts are probed at all. */
  state(): string;
  /** Native lifecycle observation; only "idle" hosts may be reloaded. */
  lifecycleStatus(): Promise<"idle" | "active" | "unknown" | "unobservable">;
  /** Idle-only reload entry (assistantHost.reloadForCode). */
  reload(): Promise<{ reloaded: boolean; state: string }>;
};

export type AssistantCodeReloadDeps = {
  host: AssistantCodeReloadHostView;
  /** Workbench backend fetcher; resolves the raw payload or throws. */
  fetchFreshness: () => Promise<unknown>;
  /** Defaults to console.warn with the stable log prefix. */
  log?: (message: string) => void;
  now?: () => number;
};

export type AssistantCodeReloadOutcome =
  | { kind: "skipped"; reason: "already_running" | "host_not_ready" | "freshness_unavailable"
      | "action_not_required" | "host_busy" | "already_reloaded" | "budget_exhausted" }
  | { kind: "reloaded" }
  | { kind: "reload_failed"; state: string };

function object(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

/** Minimal contract validation: a wrong shape is "unavailable", never a reload
 * trigger. Extra backend fields are ignored per the layer contract. */
export function parseAssistantCodeFreshness(value: unknown): AssistantCodeReloadFreshness | null {
  if (!object(value)) return null;
  const panel = value.assistantHost;
  if (!object(panel)) return null;
  const counts = panel.changedPathCounts;
  const valid =
    typeof panel.available === "boolean"
    && typeof panel.stale === "boolean"
    && (panel.runningHead === null || typeof panel.runningHead === "string")
    && typeof panel.currentHead === "string"
    && (panel.startedAt === null || typeof panel.startedAt === "string")
    && (counts === null || counts === undefined || (object(counts)
      && typeof counts.backend === "number" && typeof counts.assistant_host === "number"));
  if (!valid) return null;
  const layer = object(value.layers) ? value.layers.assistantHost : undefined;
  if (layer !== undefined && layer !== null
    && !(object(layer) && typeof layer.current === "boolean"
      && (layer.action === "none" || layer.action === "reload_assistant_host"))) return null;
  return value as AssistantCodeReloadFreshness;
}

/** One watch pass. Every failure path logs and resolves; nothing throws. */
export async function runAssistantCodeReloadCheck(
  state: AssistantCodeReloadWatchState,
  deps: AssistantCodeReloadDeps,
): Promise<AssistantCodeReloadOutcome> {
  const log = deps.log ?? ((message: string) => console.warn(message));
  const now = deps.now ?? Date.now;
  if (state.running) return { kind: "skipped", reason: "already_running" };
  state.running = true;
  try {
    // A host that is not ready (starting/stopping/failed/stopped) is never probed.
    if (deps.host.state() !== "ready") return { kind: "skipped", reason: "host_not_ready" };
    let payload: unknown;
    try {
      payload = await deps.fetchFreshness();
    } catch {
      // Backend unreachable or malformed transport: skip silently but keep one
      // greppable line for forensics.
      log(`${ASSISTANT_CODE_RELOAD_LOG_PREFIX} phase=skip reason=freshness_unavailable`);
      return { kind: "skipped", reason: "freshness_unavailable" };
    }
    const freshness = parseAssistantCodeFreshness(payload);
    if (!freshness) {
      log(`${ASSISTANT_CODE_RELOAD_LOG_PREFIX} phase=skip reason=freshness_unavailable detail=payload_invalid`);
      return { kind: "skipped", reason: "freshness_unavailable" };
    }
    if (freshness.layers?.assistantHost?.action !== "reload_assistant_host") {
      return { kind: "skipped", reason: "action_not_required" };
    }
    // Never interrupt a working host; the topbar button covers the explicit case.
    if (await deps.host.lifecycleStatus() !== "idle") {
      return { kind: "skipped", reason: "host_busy" };
    }
    // One automatic reload per version combination: `${runningHead}->${currentHead}:${startedAt}`.
    // A key already reloaded stays in the memory so a still-stale payload
    // (fingerprint lag) cannot loop reloads.
    const comboKey = `${freshness.assistantHost.runningHead ?? ""}->${freshness.assistantHost.currentHead}:${freshness.assistantHost.startedAt ?? ""}`;
    if (state.reloadedKeys.has(comboKey)) {
      log(`${ASSISTANT_CODE_RELOAD_LOG_PREFIX} phase=skip reason=already_reloaded combo=${comboKey}`);
      return { kind: "skipped", reason: "already_reloaded" };
    }
    // Rolling-window budget: drop timestamps outside the window first.
    const windowStart = now() - ASSISTANT_CODE_RELOAD_WINDOW_MS;
    while (state.reloadTimes.length > 0 && state.reloadTimes[0] <= windowStart) state.reloadTimes.shift();
    if (state.reloadTimes.length >= ASSISTANT_CODE_RELOAD_MAX_PER_WINDOW) {
      log(`${ASSISTANT_CODE_RELOAD_LOG_PREFIX} phase=skip reason=budget_exhausted `
        + `windowMs=${ASSISTANT_CODE_RELOAD_WINDOW_MS} max=${ASSISTANT_CODE_RELOAD_MAX_PER_WINDOW}`);
      return { kind: "skipped", reason: "budget_exhausted" };
    }
    let outcome: unknown;
    try {
      outcome = await deps.host.reload();
    } catch (error) {
      // A throwing reload is still a spent attempt: record it so a chronically
      // failing reload cannot retry every tick forever.
      state.reloadTimes.push(now());
      log(`${ASSISTANT_CODE_RELOAD_LOG_PREFIX} phase=failed error=${JSON.stringify(
        error instanceof Error ? error.message : String(error))}`);
      return { kind: "reload_failed", state: "ASSISTANT_HOST_RESTART_FAILED" };
    }
    // A malformed outcome from an injectable reload is a failed attempt too —
    // this watch never throws on its dependency's shape.
    if (!object(outcome) || typeof outcome.reloaded !== "boolean" || typeof outcome.state !== "string") {
      state.reloadTimes.push(now());
      log(`${ASSISTANT_CODE_RELOAD_LOG_PREFIX} phase=failed detail=malformed_outcome`);
      return { kind: "reload_failed", state: "ASSISTANT_HOST_RESTART_FAILED" };
    }
    state.reloadTimes.push(now());
    if (outcome.reloaded) {
      state.reloadedKeys.add(comboKey);
      log(`${ASSISTANT_CODE_RELOAD_LOG_PREFIX} phase=reloaded combo=${comboKey}`);
      return { kind: "reloaded" };
    }
    // An explicit busy/failed outcome: do not memorize the key, the next idle
    // pass may legitimately reload; the window budget still bounds attempts.
    log(`${ASSISTANT_CODE_RELOAD_LOG_PREFIX} phase=not_reloaded state=${outcome.state}`);
    return { kind: "reload_failed", state: outcome.state };
  } finally {
    state.running = false;
  }
}

/** Mutable per-watcher state; kept separate so tests can drive fresh instances. */
export type AssistantCodeReloadWatchState = {
  running: boolean;
  /** Version combinations already auto-reloaded this watcher lifetime. */
  reloadedKeys: Set<string>;
  /** Timestamps of spent reload attempts inside the rolling budget window. */
  reloadTimes: number[];
};

export function createAssistantCodeReloadWatchState(): AssistantCodeReloadWatchState {
  return { running: false, reloadedKeys: new Set(), reloadTimes: [] };
}

export type AssistantCodeReloadWatchHandle = {
  /** Stop the periodic tick. Idempotent; a running pass finishes untouched. */
  stop(): void;
};

export type AssistantCodeReloadWatchOptions = AssistantCodeReloadDeps & {
  intervalMs?: number;
  scheduler?: { setInterval(handler: () => void, ms: number): unknown; clearInterval(handle: unknown): void };
};

export function startAssistantCodeReloadWatch(options: AssistantCodeReloadWatchOptions): AssistantCodeReloadWatchHandle {
  const intervalMs = Math.max(1_000, options.intervalMs ?? ASSISTANT_CODE_RELOAD_INTERVAL_MS);
  const scheduler = options.scheduler ?? {
    setInterval: (handler, ms) => {
      const timer = setInterval(handler, ms);
      timer.unref?.();
      return timer;
    },
    clearInterval: handle => { clearInterval(handle as ReturnType<typeof setInterval>); },
  };
  const state = createAssistantCodeReloadWatchState();
  const handle = scheduler.setInterval(() => {
    void runAssistantCodeReloadCheck(state, options).catch(error => {
      const log = options.log ?? ((message: string) => console.warn(message));
      log(`${ASSISTANT_CODE_RELOAD_LOG_PREFIX} phase=tick_error error=${JSON.stringify(
        error instanceof Error ? error.message : String(error))}`);
    });
  }, intervalMs);
  return {
    stop(): void {
      scheduler.clearInterval(handle);
    },
  };
}

export type AssistantCodeReloadBackendEndpoint = {
  host?: string;
  port: number;
  fetchImpl?: typeof globalThis.fetch;
  /** Per-request timeout; defaults to 5s. */
  timeoutMs?: number;
};

/**
 * Default freshness fetcher for the Electron main process. It reuses the
 * established workbench-backend HTTP pattern: fetch the loopback control
 * token once (`GET /api/control-token`, like workbenchBackendRetire.ts) and
 * call `GET /api/runtime/code-freshness` with the
 * `X-Vibelution-Control-Token` header. Any failure throws; the watch treats
 * it as "unavailable" and skips.
 */
export function defaultFetchAssistantCodeFreshness(
  endpoint: AssistantCodeReloadBackendEndpoint,
): () => Promise<unknown> {
  const fetchImpl = endpoint.fetchImpl ?? globalThis.fetch;
  const host = endpoint.host?.trim() || "127.0.0.1";
  const port = Math.trunc(endpoint.port);
  const timeoutMs = Math.max(1, endpoint.timeoutMs ?? 5_000);
  return async (): Promise<unknown> => {
    const tokenResponse = await fetchImpl(`http://${host}:${port}/api/control-token`, {
      method: "GET",
      signal: AbortSignal.timeout(timeoutMs),
    });
    if (tokenResponse.status !== 200) throw new Error(`control token HTTP ${tokenResponse.status}`);
    const tokenPayload = (await tokenResponse.json()) as unknown;
    const controlToken = object(tokenPayload) && typeof tokenPayload.controlToken === "string"
      ? tokenPayload.controlToken.trim() : "";
    if (!controlToken) throw new Error("control token unavailable");
    const response = await fetchImpl(`http://${host}:${port}/api/runtime/code-freshness`, {
      method: "GET",
      headers: { "X-Vibelution-Control-Token": controlToken },
      signal: AbortSignal.timeout(timeoutMs),
    });
    if (response.status !== 200) throw new Error(`code freshness HTTP ${response.status}`);
    return await response.json();
  };
}
