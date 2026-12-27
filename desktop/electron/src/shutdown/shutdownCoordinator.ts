export type BootstrapOwnershipMode = "attached" | "started";

/**
 * "unknown" is producer ambiguity: something may genuinely be running (a
 * request in flight, an admission held, the host leaving its ready state), so
 * it always fails closed. "unobservable" is a pure observation failure (the
 * probe timed out or returned an unparsable payload while nothing suggests a
 * producer): it never poisons another source's conclusion on its own.
 */
export type ActiveWorkProbeState = "active" | "idle" | "unknown" | "unobservable";

export type ActiveWorkStatus = {
  state: ActiveWorkProbeState;
  message: string;
  count?: number;
  researchUnavailable?: boolean;
  items?: Record<string, unknown>[];
};

export type ShutdownDecision =
  | { allowed: true; reason: "no_active_work" | "no_active_work_observation_degraded" | "operator_confirmed"; stopPythonLauncher: boolean }
  | { allowed: false; reason: "active_work_running" | "active_work_status_unavailable" | "operator_cancelled"; message: string };

type ApprovedShutdownDecision = Extract<ShutdownDecision, { allowed: true }>;
type DeniedShutdownDecision = Extract<ShutdownDecision, { allowed: false }>;

const ACTIVE_WORK_BLOCK_MESSAGE = "有进行中的任务，无法退出 Vibelution。请等待任务完成或先停止任务。";
const ACTIVE_WORK_STATUS_UNAVAILABLE_MESSAGE = "暂时无法确认是否有进行中的任务，已取消退出。请稍后重试。";

export async function decideShutdown(input: {
  ownershipMode: BootstrapOwnershipMode;
  activeWorkStatus: () => Promise<ActiveWorkStatus>;
  /**
   * File-based active-work scan used when the launcher probe itself is
   * unavailable (backend hung/dead, probe timeout, invalid projection).
   * Without it a dead backend made quit impossible: the probe timed out and
   * the decision denied with "状态无法确认" even when nothing was running.
   */
  localActiveWorkStatus?: () => ActiveWorkStatus | Promise<ActiveWorkStatus>;
  /**
   * Audit hook for the one fail-open path: every source reported either idle
   * or a pure observation failure ("unobservable"), no source reported active
   * work, and no producer ambiguity ("unknown") remains. Quit is allowed with
   * a degraded reason; this callback records the evidence.
   */
  onDegradedObservationAllow?: (detail: { probeMessage: string; localMessage: string }) => void;
}): Promise<ShutdownDecision> {
  let activeWork: ActiveWorkStatus | null = null;
  try {
    activeWork = await input.activeWorkStatus();
  } catch {
    activeWork = null;
  }
  if (activeWork === null || activeWork.state === "unknown" || activeWork.state === "unobservable") {
    const local = await probeLocalActiveWorkStatus(input.localActiveWorkStatus);
    if (local !== null && local.state === "idle") {
      return {
        allowed: true,
        reason: "no_active_work",
        stopPythonLauncher: true
      };
    }
    if (local !== null && local.state === "unobservable" && activeWork?.state !== "unknown") {
      // Only pure observation failures remain: nothing observed is active and
      // no in-flight producer forced "unknown" at either observation. A probe
      // that reported producer "unknown" keeps failing closed even when the
      // later observation itself is lost. Allow, but audit the degraded
      // evidence so the fail-open decision stays traceable.
      input.onDegradedObservationAllow?.({
        probeMessage: activeWork?.message ?? "",
        localMessage: local.message
      });
      return {
        allowed: true,
        reason: "no_active_work_observation_degraded",
        stopPythonLauncher: true
      };
    }
    if (local !== null && local.state === "active") {
      return {
        allowed: false,
        reason: "active_work_running",
        message: ACTIVE_WORK_BLOCK_MESSAGE
      };
    }
    return {
      allowed: false,
      reason: "active_work_status_unavailable",
      message:
        (activeWork !== null && activeWork.message) ||
        ACTIVE_WORK_STATUS_UNAVAILABLE_MESSAGE
    };
  }
  if (activeWork.state === "active") {
    return {
      allowed: false,
      reason: "active_work_running",
      message: ACTIVE_WORK_BLOCK_MESSAGE
    };
  }
  return {
    allowed: true,
    reason: "no_active_work",
    // Leftover Python :8765 is not a second product control plane. Reap it on
    // every approved quit, including attached bootstraps that never spawned it.
    stopPythonLauncher: true
  };
}

async function probeLocalActiveWorkStatus(
  local: (() => ActiveWorkStatus | Promise<ActiveWorkStatus>) | undefined
): Promise<ActiveWorkStatus | null> {
  if (local === undefined) {
    return null;
  }
  try {
    return await local();
  } catch {
    return null;
  }
}

export async function executeShutdownAuthorizationBoundary(input: {
  authorize: () => Promise<ShutdownDecision>;
  /** Main-owned user action only; automatic exits retain the existing refusal. */
  confirmStopActiveWork?: (decision: DeniedShutdownDecision) => Promise<boolean>;
  onDenied: (decision: DeniedShutdownDecision) => void | Promise<void>;
  runApproved: (decision: ApprovedShutdownDecision) => Promise<void>;
  onApprovedFailure: (decision: ApprovedShutdownDecision, error: unknown) => Promise<void>;
}): Promise<ShutdownDecision> {
  let decision = await input.authorize();
  if (!decision.allowed && decision.reason !== "operator_cancelled" && input.confirmStopActiveWork) {
    if (!await input.confirmStopActiveWork(decision)) {
      return { allowed: false, reason: "operator_cancelled", message: "" };
    }
    decision = { allowed: true, reason: "operator_confirmed", stopPythonLauncher: true };
  }
  if (!decision.allowed) {
    await input.onDenied(decision);
    return decision;
  }
  try {
    await input.runApproved(decision);
  } catch (error: unknown) {
    await input.onApprovedFailure(decision, error);
  }
  return decision;
}

export function isActiveWorkProbeAuthFailure(error: unknown): boolean {
  const detail = (error instanceof Error ? error.message : String(error)).toLowerCase();
  return (
    /(?:^|\D)(?:401|403)(?:\D|$)/.test(detail) ||
    detail.includes("unauthorized") ||
    detail.includes("forbidden")
  );
}

export function isActiveWorkProbeTransientFailure(error: unknown): boolean {
  const detail = (error instanceof Error ? error.message : String(error)).toLowerCase();
  return isActiveWorkProbeAuthFailure(error) || detail.includes("timed out");
}

export async function resolveQuitActiveWorkStatus(input: {
  probe: () => Promise<ActiveWorkStatus>;
  recoverAndRetry?: () => Promise<ActiveWorkStatus>;
}): Promise<ActiveWorkStatus> {
  try {
    return await input.probe();
  } catch (error) {
    if (!isActiveWorkProbeTransientFailure(error)) {
      throw error;
    }
    if (input.recoverAndRetry) {
      try {
        return await input.recoverAndRetry();
      } catch (retryError) {
        if (isActiveWorkProbeAuthFailure(retryError)) {
          return {
            state: "unknown",
            message: "launcher active-work status remained unauthorized after control recovery"
          };
        }
        throw retryError;
      }
    }
    if (isActiveWorkProbeAuthFailure(error)) {
      return {
        state: "unknown",
        message: "launcher active-work status is unauthorized"
      };
    }
    throw error;
  }
}

export async function fetchLauncherActiveWorkStatus(input: {
  launcherOrigin: string;
  controlToken: string;
  signal?: AbortSignal;
  fetchImpl?: typeof fetch;
}): Promise<ActiveWorkStatus> {
  const fetcher = input.fetchImpl ?? fetch;
  const response = await fetcher(`${new URL(input.launcherOrigin).origin}/api/launcher/status?projection=active-work`, {
    signal: input.signal,
    headers: {
      "X-Vibelution-Control-Token": input.controlToken
    }
  });
  if (!response.ok) {
    throw new Error(`launcher active-work status request failed: ${response.status}`);
  }
  const payload = (await response.json()) as Record<string, unknown>;
  return activeWorkStatusFromLauncherStatus(payload);
}

export function activeWorkStatusFromLauncherStatus(payload: Record<string, unknown>): ActiveWorkStatus {
  const activeWorkCount = readActiveWorkCount(payload);
  if (activeWorkCount === null) {
    return {
      state: "unknown",
      message: "launcher status did not contain a valid active-work projection"
    };
  }
  const lifecycleProof = payload.lifecycleProof;
  const activeWorkRuns = isRecord(lifecycleProof) && isRecord(lifecycleProof.activeWorkRuns)
    ? lifecycleProof.activeWorkRuns
    : {};
  if (Array.isArray(activeWorkRuns.kinds) && activeWorkRuns.kinds.includes("research_unavailable")) {
    return { state: "unknown", researchUnavailable: true, message: "Research status unavailable." };
  }
  return {
    state: activeWorkCount > 0 ? "active" : "idle",
    message: activeWorkCount > 0 ? `${activeWorkCount} active work item(s) block lifecycle commands.` : "",
    count: activeWorkCount,
    items: readActiveWorkItems(activeWorkRuns)
  };
}

function readActiveWorkItems(activeWorkRuns: Record<string, unknown>): Record<string, unknown>[] {
  const items = activeWorkRuns.items;
  if (!Array.isArray(items)) {
    return [];
  }
  return items.filter(isRecord).slice(0, 8);
}

function readActiveWorkCount(payload: Record<string, unknown>): number | null {
  const lifecycleProof = payload.lifecycleProof;
  if (!isRecord(lifecycleProof)) {
    return null;
  }
  const activeWorkRuns = lifecycleProof.activeWorkRuns;
  if (!isRecord(activeWorkRuns)) {
    return null;
  }
  const count = activeWorkRuns.count;
  if (typeof count !== "number" || !Number.isFinite(count) || count < 0 || !Number.isInteger(count)) {
    return null;
  }
  return count;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
