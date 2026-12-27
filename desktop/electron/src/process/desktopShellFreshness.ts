import { resolve } from "node:path";

import {
  invalidPythonJsonBridgePayload,
  parsePythonJsonBridgePayload,
  PYTHON_JSON_BRIDGE_COMMAND_TIMEOUT_MS,
  PYTHON_JSON_BRIDGE_QUERY_TIMEOUT_MS,
  runPythonJsonBridge,
  type PythonJsonBridgeSpawn
} from "./pythonJsonBridge.js";

const REFRESH_BEFORE_LIFECYCLE = new Set(["start", "restart", "rebuild-and-start"]);
const FIRST_INSTANCE_LIFECYCLE = new Set(["start", "stop", "force-stop", "restart", "rebuild-and-start", "open"]);
// Frontend (540s), native/package (900s), then owner cleanup and bridge overhead.
const LATEST_LAUNCHER_PREPARATION_TIMEOUT_MS = 1_560_000;

export type DesktopShellStatus = {
  schemaVersion: 1;
  stale: boolean;
  launchBlocking: boolean;
  reason: string;
  packagedElectronTree?: string;
  currentElectronTree?: string;
  packagedSourceCommit?: string;
  currentCommit?: string;
  packagedExe?: string;
  sourceNewerThanAsar?: boolean;
  refreshBlocked?: boolean;
  refreshBlockedReason?: string;
  refreshBlockedDetail?: string;
  refreshBlockedAt?: string;
  /** Python: a verified workspace active release exists (advisory precondition). */
  activeFrontendReleaseUsable?: boolean;
  /** Python: the active release matches the current source BuildKey; null when inspection failed. */
  frontendBuildCurrent?: boolean | null;
  /** Python: BuildKey computed from the current source inputs; the advisory ensure idempotency key. */
  currentFrontendBuildKey?: string;
};

export type DesktopShellLaunchReadiness = {
  schemaVersion: 1;
  launchBlocking: boolean;
  reason: string;
};

export type DesktopShellRefreshSchedule = {
  schemaVersion: 1;
  scheduled: boolean;
  helperPid: number;
  waitPid: number;
  thenLifecycle: string;
  reason?: string;
};

export type TrayLauncherFreshness = {
  current: boolean | null;
  label: string;
};

function shortTree(value: string | undefined): string {
  const text = String(value || "").trim();
  return text ? text.slice(0, 12) : "";
}

export function missingDesktopIdentity(reason: unknown): boolean {
  return reason === "missing_package" || reason === "missing_provenance" || reason === "missing_bundle" || reason === "missing_binary";
}

export function formatTrayLauncherFreshness(
  status: Pick<DesktopShellStatus, "stale" | "reason" | "packagedElectronTree" | "currentElectronTree">
): TrayLauncherFreshness {
  const packaged = shortTree(status.packagedElectronTree);
  const current = shortTree(status.currentElectronTree);
  if (!status.stale && status.reason === "current") {
    return {
      current: true,
      label: packaged ? `Launcher 已是最新 · ${packaged}` : "Launcher 已是最新"
    };
  }
  if (missingDesktopIdentity(status.reason)) {
    return { current: null, label: "无法确认桌面版本" };
  }
  if (packaged && current && packaged !== current) {
    return {
      current: false,
      label: `Launcher 落后本地 desktop/electron · ${packaged} → ${current}`
    };
  }
  return {
    current: false,
    label: `Launcher 落后本地代码 · ${status.reason || "stale"}`
  };
}

// These decisions drive background snapshot convergence: they rebuild the
// package so the full `stale` state returns to "current". They intentionally
// observe `stale` rather than `launchBlocking`, so frontend-only staleness
// still converges the packaged snapshot without blocking any launch.
export function decidePackagedDesktopShellRefresh(input: {
  isPackaged: boolean;
  smoke: boolean;
  workbenchCloseCanary?: boolean;
  stale: boolean;
  refreshBlocked?: boolean;
}): "skip" | "refresh" {
  if (!input.isPackaged || input.smoke || input.workbenchCloseCanary || !input.stale || input.refreshBlocked) {
    return "skip";
  }
  return "refresh";
}

// The periodic probe is not a user action, so it may never stop a usable
// shell: advisory staleness (a usable frontend release still serves windows,
// launchBlocking false) downgrades to "advisory" — the caller notifies and
// logs instead of entering the stop-and-replace transaction. Only a
// launch-blocking shell may be replaced automatically. Explicit operator
// update requests keep the fuller decidePackagedDesktopShellRefresh contract.
export function decidePeriodicDesktopShellRefresh(input: {
  isPackaged: boolean;
  smoke: boolean;
  workbenchCloseCanary?: boolean;
  stale: boolean;
  launchBlocking?: boolean;
  refreshInFlight: boolean;
  shutdownApproved: boolean;
  refreshBlocked?: boolean;
}): "skip" | "advisory" | "refresh" {
  if (input.refreshInFlight || input.shutdownApproved || input.refreshBlocked) {
    return "skip";
  }
  if (!input.isPackaged || input.smoke || input.workbenchCloseCanary || !input.stale) {
    return "skip";
  }
  if (input.launchBlocking !== true) {
    return "advisory";
  }
  return "refresh";
}

// Advisory staleness used to be terminal: the probe notified once and the
// old active release kept serving every launcher window until an operator
// updated by hand. Frontend-only staleness still never stops the workspace,
// but it now converges in the background through the same ensure chain the
// lifecycle uses (ensureFrontendRelease -> ensure-frontend-build; the Python
// build lock and contended reuse keep it single-flight across processes).
// Idempotent per BuildKey: one attempt per distinct source state, so a build
// that fails or legitimately leaves the snapshot stale cannot loop every tick.
export const ADVISORY_FRONTEND_ENSURE_DEBOUNCE_MS = 2_000;

export type AdvisoryFrontendEnsureRequest = { buildKey: string; reason: string };

export type AdvisoryFrontendEnsureEvent =
  | { kind: "scheduled"; buildKey: string; reason: string; delayMs: number }
  | { kind: "deduplicated"; buildKey: string; reason: string }
  | { kind: "started"; buildKey: string; reason: string }
  | { kind: "completed"; buildKey: string; reason: string; rebuilt: boolean; skipped: boolean }
  | { kind: "failed"; buildKey: string; reason: string; error: string };

export type AdvisoryFrontendEnsureScheduler = {
  /**
   * Queue one debounced background ensure for this advisory. Never throws and
   * never awaits the build; a same-key advisory while one is queued, running
   * or already attempted is deduplicated.
   */
  schedule(request: AdvisoryFrontendEnsureRequest): "scheduled" | "deduplicated" | "skipped";
  /** True while an ensure is queued or running. */
  inFlight(): boolean;
  /** Forget the attempted key so the next advisory for it runs again (operator refresh). */
  reset(): void;
  dispose(): void;
};

/**
 * Idempotency key for an advisory: the source BuildKey when Python reported
 * one, otherwise the stale reason (inspection failures carry no key, and a
 * repeated failure must not re-queue a build every tick either).
 */
export function advisoryFrontendEnsureKey(
  status: Pick<DesktopShellStatus, "reason" | "currentFrontendBuildKey">
): string {
  const key = String(status.currentFrontendBuildKey || "").trim();
  return key || `reason:${String(status.reason || "").trim() || "unknown"}`;
}

export function createAdvisoryFrontendEnsureScheduler(input: {
  run: (request: AdvisoryFrontendEnsureRequest) => Promise<{ rebuilt?: boolean; skipped?: boolean } | void>;
  onEvent?: (event: AdvisoryFrontendEnsureEvent) => void;
  debounceMs?: number;
}): AdvisoryFrontendEnsureScheduler {
  const debounceMs = Math.max(0, Math.round(input.debounceMs ?? ADVISORY_FRONTEND_ENSURE_DEBOUNCE_MS));
  const emit = (event: AdvisoryFrontendEnsureEvent): void => {
    try {
      input.onEvent?.(event);
    } catch {
      // Observers never break the scheduler.
    }
  };
  let disposed = false;
  let timer: ReturnType<typeof setTimeout> | null = null;
  let pending: AdvisoryFrontendEnsureRequest | null = null;
  let running: AdvisoryFrontendEnsureRequest | null = null;
  // The last key handed to the ensure chain, whether it is queued, running,
  // completed or failed. A new key supersedes it; the same key is a no-op.
  let attemptedKey = "";

  const start = (request: AdvisoryFrontendEnsureRequest): void => {
    running = request;
    emit({ kind: "started", buildKey: request.buildKey, reason: request.reason });
    void Promise.resolve()
      .then(() => input.run(request))
      .then(
        (result) => {
          emit({
            kind: "completed",
            buildKey: request.buildKey,
            reason: request.reason,
            rebuilt: result?.rebuilt === true,
            skipped: result?.skipped === true
          });
        },
        (error: unknown) => {
          // Failure is recorded, never escalated: the launcher keeps serving
          // the usable release and the periodic probe keeps reporting.
          emit({
            kind: "failed",
            buildKey: request.buildKey,
            reason: request.reason,
            error: error instanceof Error ? error.message : String(error)
          });
        }
      )
      .then(() => {
        running = null;
        // A different key arrived while this run was busy: honor it now.
        if (pending && !disposed && timer === null) {
          arm(pending);
        }
      });
  };

  const arm = (request: AdvisoryFrontendEnsureRequest): void => {
    pending = request;
    if (timer !== null) {
      clearTimeout(timer);
    }
    timer = setTimeout(() => {
      timer = null;
      const next = pending;
      pending = null;
      if (disposed || next === null) {
        return;
      }
      if (running !== null) {
        // Single-flight: keep it queued until the current run settles.
        pending = next;
        return;
      }
      start(next);
    }, debounceMs);
    emit({ kind: "scheduled", buildKey: request.buildKey, reason: request.reason, delayMs: debounceMs });
  };

  return {
    schedule(request) {
      const buildKey = String(request.buildKey || "").trim();
      if (disposed || !buildKey) {
        return "skipped";
      }
      const normalized = { buildKey, reason: String(request.reason || "").trim() };
      if (attemptedKey === buildKey) {
        emit({ kind: "deduplicated", buildKey, reason: normalized.reason });
        return "deduplicated";
      }
      attemptedKey = buildKey;
      arm(normalized);
      return "scheduled";
    },
    inFlight() {
      return timer !== null || running !== null || pending !== null;
    },
    reset() {
      attemptedKey = "";
    },
    dispose() {
      disposed = true;
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
      pending = null;
    }
  };
}

/**
 * Cheap gate before a shell inspection. Staleness is unknown until inspect,
 * so this must not treat "not yet read" as "current".
 */
export function shouldProbePeriodicDesktopShell(input: {
  isPackaged: boolean;
  smoke: boolean;
  workbenchCloseCanary?: boolean;
  refreshInFlight: boolean;
  shutdownApproved: boolean;
}): boolean {
  if (input.refreshInFlight || input.shutdownApproved) {
    return false;
  }
  if (!input.isPackaged || input.smoke || input.workbenchCloseCanary) {
    return false;
  }
  return true;
}

export function decideLauncherShellRestart(input: {
  isPackaged: boolean;
  launchBlocking: boolean;
  forceRefresh?: boolean;
}): "relaunch" | "rebuild-and-exit" | "ensure-and-relaunch" {
  if (input.isPackaged && (input.launchBlocking || input.forceRefresh)) {
    return "rebuild-and-exit";
  }
  if (!input.isPackaged && input.forceRefresh) {
    return "ensure-and-relaunch";
  }
  return "relaunch";
}

export function thenLifecycleFromDesktopCli(input: {
  lifecycleCommand: string;
  openWorkbench: boolean;
}): string {
  const command = String(input.lifecycleCommand || "").trim().toLowerCase();
  if (FIRST_INSTANCE_LIFECYCLE.has(command)) {
    return command;
  }
  if (input.openWorkbench) {
    return "open";
  }
  return "";
}

export function shouldDeferWorkbenchOpenUntilLifecycleStart(lifecycleCommand: string): boolean {
  const command = String(lifecycleCommand || "").trim().toLowerCase();
  // Explicit open already owns the first-instance dispatch. Do not consume
  // --open-workbench first and supersede its pending READY with a second start.
  return command === "open" || REFRESH_BEFORE_LIFECYCLE.has(command);
}

export function shouldInspectDesktopShellBeforeLifecycle(operation: string, isPackaged: boolean): boolean {
  // A stop never loads a new shell or frontend, so hashing build inputs cannot
  // change its outcome. Keep that work on the launch side of the same gate.
  return isPackaged && REFRESH_BEFORE_LIFECYCLE.has(String(operation || "").trim().toLowerCase());
}

export function shouldRefreshBeforeLifecycle(
  operation: string,
  input: { isPackaged: boolean; launchBlocking: boolean }
): boolean {
  const normalized = String(operation || "").trim().toLowerCase();
  if (input.isPackaged) {
    return Boolean(input.launchBlocking && REFRESH_BEFORE_LIFECYCLE.has(normalized));
  }
  // An unpackaged running shell still owes "rebuild-and-start" a real shell
  // promotion: route it through the same approved-exit update pipeline so the
  // staged (or rebuilt) packaged shell replaces it, instead of silently
  // degrading into a forced frontend rebuild. Plain start/restart keep their
  // workbench-rotation semantics and never swap the shell kind.
  return normalized === "rebuild-and-start";
}

export function parseDesktopShellStatus(raw: string): DesktopShellStatus {
  const parsed = parsePythonJsonBridgePayload<DesktopShellStatus>(raw, "desktop shell status");
  if (!parsed || parsed.schemaVersion !== 1 || typeof parsed.stale !== "boolean") {
    throw invalidPythonJsonBridgePayload("desktop shell status", "returned an invalid result shape");
  }
  return {
    schemaVersion: 1,
    stale: Boolean(parsed.stale),
    // Older Python payloads predate launchBlocking; fall back to the old
    // "stale blocks the packaged launch" semantics instead of widening the gate.
    launchBlocking: typeof parsed.launchBlocking === "boolean" ? parsed.launchBlocking : Boolean(parsed.stale),
    reason: String(parsed.reason || ""),
    ...(typeof parsed.packagedElectronTree === "string" ? { packagedElectronTree: parsed.packagedElectronTree } : {}),
    ...(typeof parsed.currentElectronTree === "string" ? { currentElectronTree: parsed.currentElectronTree } : {}),
    ...(typeof parsed.packagedSourceCommit === "string" ? { packagedSourceCommit: parsed.packagedSourceCommit } : {}),
    ...(typeof parsed.currentCommit === "string" ? { currentCommit: parsed.currentCommit } : {}),
    ...(typeof parsed.packagedExe === "string" ? { packagedExe: parsed.packagedExe } : {}),
    ...(typeof parsed.sourceNewerThanAsar === "boolean" ? { sourceNewerThanAsar: parsed.sourceNewerThanAsar } : {}),
    ...(typeof parsed.refreshBlocked === "boolean" ? { refreshBlocked: parsed.refreshBlocked } : {}),
    ...(typeof parsed.refreshBlockedReason === "string" ? { refreshBlockedReason: parsed.refreshBlockedReason } : {}),
    ...(typeof parsed.refreshBlockedDetail === "string" ? { refreshBlockedDetail: parsed.refreshBlockedDetail } : {}),
    ...(typeof parsed.refreshBlockedAt === "string" ? { refreshBlockedAt: parsed.refreshBlockedAt } : {}),
    ...(typeof parsed.activeFrontendReleaseUsable === "boolean"
      ? { activeFrontendReleaseUsable: parsed.activeFrontendReleaseUsable }
      : {}),
    ...(typeof parsed.frontendBuildCurrent === "boolean" || parsed.frontendBuildCurrent === null
      ? { frontendBuildCurrent: parsed.frontendBuildCurrent }
      : {}),
    ...(typeof parsed.currentFrontendBuildKey === "string" ? { currentFrontendBuildKey: parsed.currentFrontendBuildKey } : {})
  };
}

export function parseDesktopShellRefreshSchedule(raw: string): DesktopShellRefreshSchedule {
  const parsed = parsePythonJsonBridgePayload<DesktopShellRefreshSchedule>(raw, "desktop shell refresh schedule");
  if (!parsed || parsed.schemaVersion !== 1 || typeof parsed.scheduled !== "boolean") {
    throw invalidPythonJsonBridgePayload("desktop shell refresh schedule", "returned an invalid result shape");
  }
  return {
    schemaVersion: 1,
    scheduled: Boolean(parsed.scheduled),
    helperPid: Number(parsed.helperPid || 0),
    waitPid: Number(parsed.waitPid || 0),
    thenLifecycle: String(parsed.thenLifecycle || ""),
    ...(typeof parsed.reason === "string" && parsed.reason ? { reason: parsed.reason } : {})
  };
}

export type UnpackagedShellStatus = {
  stale: boolean;
  reason: string;
};

export async function inspectUnpackagedShell(input: {
  workspaceRoot: string;
  pythonPath: string;
  spawnImpl?: PythonJsonBridgeSpawn;
  signal?: AbortSignal;
}): Promise<UnpackagedShellStatus> {
  const raw = await runPythonJsonBridge({
    pythonPath: input.pythonPath,
    args: desktopShellBridgeArgs(input.workspaceRoot, input.pythonPath, "unpackaged-shell-status"),
    cwd: input.workspaceRoot,
    spawnImpl: input.spawnImpl,
    failureLabel: "unpackaged shell status",
    timeoutMs: PYTHON_JSON_BRIDGE_QUERY_TIMEOUT_MS,
    signal: input.signal,
    killPolicy: "child"
  });
  const parsed = parsePythonJsonBridgePayload<Record<string, unknown>>(raw, "unpackaged shell status");
  return {
    stale: parsed.stale === true,
    reason: typeof parsed.reason === "string" ? parsed.reason : ""
  };
}

export async function inspectDesktopShell(input: {
  workspaceRoot: string;
  pythonPath: string;
  spawnImpl?: PythonJsonBridgeSpawn;
  signal?: AbortSignal;
}): Promise<DesktopShellStatus> {
  const raw = await runPythonJsonBridge({
    pythonPath: input.pythonPath,
    args: desktopShellBridgeArgs(input.workspaceRoot, input.pythonPath, "desktop-shell-status"),
    cwd: input.workspaceRoot,
    spawnImpl: input.spawnImpl,
    failureLabel: "desktop shell status",
    // Frontend content hashes exceed the 5s query budget. A killed read is
    // projected as an unknown version, so this status uses the command budget.
    timeoutMs: PYTHON_JSON_BRIDGE_COMMAND_TIMEOUT_MS,
    signal: input.signal,
    killPolicy: "child"
  });
  return parseDesktopShellStatus(raw);
}

export async function inspectDesktopShellLaunchReadiness(input: {
  workspaceRoot: string;
  pythonPath: string;
  spawnImpl?: PythonJsonBridgeSpawn;
  signal?: AbortSignal;
}): Promise<DesktopShellLaunchReadiness> {
  const raw = await runPythonJsonBridge({
    pythonPath: input.pythonPath,
    args: ["-c", String.raw`
import json, sys
from core.launcher.desktop_shell import inspect_desktop_shell_launch_readiness
print(json.dumps(inspect_desktop_shell_launch_readiness(sys.argv[1])))
`, input.workspaceRoot],
    cwd: input.workspaceRoot,
    spawnImpl: input.spawnImpl,
    failureLabel: "desktop shell launch readiness",
    timeoutMs: PYTHON_JSON_BRIDGE_COMMAND_TIMEOUT_MS,
    signal: input.signal,
    killPolicy: "child"
  });
  const result = parsePythonJsonBridgePayload<DesktopShellLaunchReadiness>(raw, "desktop shell launch readiness");
  if (result?.schemaVersion !== 1 || typeof result.launchBlocking !== "boolean" || typeof result.reason !== "string") {
    throw invalidPythonJsonBridgePayload("desktop shell launch readiness", "returned an invalid result shape");
  }
  return result;
}

export async function scheduleDesktopShellRefresh(input: {
  workspaceRoot: string;
  pythonPath: string;
  waitPid: number;
  thenLifecycle?: string;
  launchRequestId?: string;
  launchRequestOperation?: string;
  force?: boolean;
  shellKind?: "packaged" | "unpackaged" | "";
  spawnImpl?: PythonJsonBridgeSpawn;
  signal?: AbortSignal;
}): Promise<DesktopShellRefreshSchedule> {
  const extra = ["--wait-pid", String(Math.max(0, Math.round(input.waitPid)))];
  const lifecycle = String(input.thenLifecycle || "").trim().toLowerCase();
  if (lifecycle) {
    extra.push("--then-lifecycle", lifecycle);
  }
  if (input.launchRequestId) {
    extra.push("--launch-request-id", input.launchRequestId,
      "--launch-request-operation", input.launchRequestOperation || lifecycle);
  }
  if (input.force) {
    extra.push("--force-refresh");
  }
  const shellKind = String(input.shellKind || "").trim().toLowerCase();
  if (shellKind === "packaged" || shellKind === "unpackaged") {
    extra.push("--shell-kind", shellKind);
  }
  const raw = await runPythonJsonBridge({
    pythonPath: input.pythonPath,
    args: desktopShellBridgeArgs(input.workspaceRoot, input.pythonPath, "schedule-desktop-shell-refresh", extra),
    cwd: input.workspaceRoot,
    spawnImpl: input.spawnImpl,
    failureLabel: "desktop shell refresh schedule",
    timeoutMs: PYTHON_JSON_BRIDGE_COMMAND_TIMEOUT_MS,
    signal: input.signal,
    killPolicy: "child",
    mutation: true
  });
  return parseDesktopShellRefreshSchedule(raw);
}

export type LatestLauncherEnsureResult = {
  schemaVersion: 1;
  ok: boolean;
  electron?: { rebuilt?: boolean; reason?: string };
  frontend?: { skipped?: boolean; ok?: boolean; reason?: string; buildKey?: string; release?: string };
};

export function parseLatestLauncherEnsureResult(raw: string): LatestLauncherEnsureResult {
  const parsed = parsePythonJsonBridgePayload<LatestLauncherEnsureResult>(raw, "latest launcher ensure");
  if (!parsed || parsed.schemaVersion !== 1 || parsed.ok !== true) {
    throw invalidPythonJsonBridgePayload("latest launcher ensure", "returned an invalid result shape");
  }
  return parsed;
}

export async function ensureLatestLauncher(input: {
  workspaceRoot: string;
  pythonPath: string;
  shellKind?: "packaged" | "unpackaged";
  spawnImpl?: PythonJsonBridgeSpawn;
  signal?: AbortSignal;
  onProgress?: (phase: "desktop" | "frontend" | "package") => void;
}): Promise<LatestLauncherEnsureResult> {
  let progressLine = "";
  let oversizedLine = false;
  const raw = await runPythonJsonBridge({
    pythonPath: input.pythonPath,
    args: desktopShellBridgeArgs(input.workspaceRoot, input.pythonPath, "ensure-latest-launcher", input.shellKind ? ["--shell-kind", input.shellKind] : []),
    cwd: input.workspaceRoot,
    spawnImpl: input.spawnImpl,
    failureLabel: "latest launcher ensure",
    timeoutMs: LATEST_LAUNCHER_PREPARATION_TIMEOUT_MS,
    signal: input.signal,
    onStderrChunk: input.onProgress ? (chunk) => {
      // Build tools can write arbitrary stderr. Only bounded, complete records
      // from the private ensure action may become user-visible phases.
      for (const character of chunk.toString("utf8")) {
        if (character === "\n") {
          if (!oversizedLine) {
            try {
              const event = JSON.parse(progressLine);
              if (event?.event === "launcher-update-progress" && Object.keys(event).length === 2
                && ["desktop", "frontend", "package"].includes(event.phase)) input.onProgress?.(event.phase);
            } catch { /* Ordinary build output and observer errors are not progress. */ }
          }
          progressLine = "";
          oversizedLine = false;
        } else if (!oversizedLine) {
          if (progressLine.length < 512) progressLine += character;
          else { progressLine = ""; oversizedLine = true; }
        }
      }
    } : undefined,
    killPolicy: "child",
    mutation: true
  });
  return parseLatestLauncherEnsureResult(raw);
}

function desktopShellBridgeArgs(
  workspaceRoot: string,
  pythonPath: string,
  action: string,
  extra: string[] = []
): string[] {
  return [
    resolve(workspaceRoot, "scripts", "vibelution_desktop_entry.py"),
    "--action",
    action,
    "--output",
    "json",
    "--workspace",
    workspaceRoot,
    "--python-exe",
    pythonPath,
    "--no-browser",
    ...extra
  ];
}
