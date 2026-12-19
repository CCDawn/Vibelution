import { existsSync } from "node:fs";
import type { WorkbenchCloseTiming } from "./fastWorkbenchClose.js";
import { join } from "node:path";

import {
  getMainLineCommandQueueForProject,
  trackMainLineBackgroundWork,
  type CloseBackoffCoalescedInfo,
  type MainLineCommandQueue
} from "../lifecycle/mainLine/commandQueue.js";
import { pruneTerminalDeferredRestartIntents, supersedePendingDeferredRestartIntents } from "../lifecycle/deferredRestartIntents.js";
import { recordMainLineCommandSettlement } from "../lifecycle/mainLine/commandEvidence.js";
import { writeMainLineIntent } from "../lifecycle/mainLine/commandIntent.js";
import {
  retireBackendOnDeadline,
  DEADLINE_RETIREMENT_EVENT_CODE,
  type DeadlineRetirementDecision
} from "../lifecycle/mainLine/deadlineRetirement.js";
import { knownPidIsAlive } from "../lifecycle/mainLine/observation.js";
import { writeMainLineQueueOwnerMarker } from "../lifecycle/mainLine/ownerMarker.js";
import { resolveRuntimeManagerDir } from "../lifecycle/projectStoragePaths.js";
import { appendSupervisorEventFallback } from "../lifecycle/supervisorEventFallback.js";
import {
  capturePythonProcessIdentity,
  invalidPythonJsonBridgePayload,
  parsePythonJsonBridgePayload,
  PythonJsonBridgeError,
  type PythonProcessIdentity
} from "./pythonJsonBridge.js";
import {
  DEFAULT_WORKBENCH_HOST,
  DEFAULT_WORKBENCH_PORT,
  executeMainLineWorkbench,
  launcherStatePath,
  readLauncherStateFile,
  type ExecuteMainLineWorkbenchInput,
  type WorkbenchBackendSpawn,
  type WorkbenchBackendState
} from "./workbenchBackend.js";

export type WorkbenchLifecycleOperation = "start" | "stop" | "force-stop" | "restart" | "rebuild-and-start" | "shutdown";

export type WorkbenchLifecycleResult = {
  schemaVersion: 1;
  accepted: boolean;
  operation: string;
  commandId?: string;
  message?: string;
  code?: string;
  activeWorkRuns?: unknown[];
  /** Pending or claimed deferred restart intent associated with a restart_queued result. */
  restartIntentId?: string;
  /** Set when the execution deadline was resolved by a verified retirement. */
  deadlineRetirement?: { pid: number; reason: string };
};

export function parseWorkbenchLifecycleResult(raw: string): WorkbenchLifecycleResult {
  const parsed = parsePythonJsonBridgePayload<WorkbenchLifecycleResult>(raw, "workbench lifecycle bridge");
  if (!parsed || parsed.schemaVersion !== 1 || typeof parsed.accepted !== "boolean") {
    throw invalidPythonJsonBridgePayload("workbench lifecycle bridge", "returned an invalid result shape");
  }
  return {
    schemaVersion: 1,
    accepted: Boolean(parsed.accepted),
    operation: String(parsed.operation || ""),
    ...(typeof parsed.commandId === "string" && parsed.commandId ? { commandId: parsed.commandId } : {}),
    ...(typeof parsed.message === "string" && parsed.message ? { message: parsed.message } : {}),
    ...(typeof parsed.code === "string" && parsed.code ? { code: parsed.code } : {}),
    ...(Array.isArray(parsed.activeWorkRuns) ? { activeWorkRuns: parsed.activeWorkRuns } : {})
  };
}

export type RunWorkbenchLifecycleInput = {
  workspaceRoot: string;
  pythonPath: string;
  operatorConfigPath: string;
  /** Trusted target context; snapshot before queueing without changing process.env. */
  targetEnvironment?: NodeJS.ProcessEnv;
  operation: WorkbenchLifecycleOperation;
  /** Only explicit operator restarts set this; forwarded and automatic restarts remain protected. */
  interruptActiveWork?: boolean;
  /**
   * True when the command came from a real operator action (tray, CLI shim,
   * desktop-shell shutdown, explicit restart). Only operator commands may
   * verify-and-terminate the registered backend when their deadline expires;
   * forwarded, automatic and assistant commands keep the plain timeout.
   */
  operatorInitiated?: boolean;
  /**
   * Deferred-restart intent claimed by the fulfilment pass before submitting
   * this restart; bounced submissions point back at it instead of queueing a
   * duplicate. Never accepted from renderer payloads.
   */
  deferredRestartIntentId?: string;
  /**
   * Trusted main-only requester tag carried into a bounced deferred restart.
   * The assistant lifecycle marks its own non-interrupting maintenance.
   */
  deferredRestartRequestedBy?: "assistant";
  fastCloseTiming?: WorkbenchCloseTiming;
  controlToken?: string;
  spawnImpl?: WorkbenchBackendSpawn;
  /** Trusted in-process checks; not supplied by renderer payloads. */
  beforeExecute?: () => void;
  beforeSpawn?: () => void;
  /** Feedback from the existing queue's trusted admission boundary. */
  onCommand?: (commandId: string) => void;
  signal?: AbortSignal;
  queue?: MainLineCommandQueue;
  /**
   * Overall execution deadline for one queued main-line command. Every
   * primitive inside executeMainLineWorkbench is individually bounded, but
   * their sum was not; the deadline guarantees the command always settles and
   * its settlement is recorded instead of hanging in a silent in-flight state.
   */
  commandDeadlineMs?: number;
} & Pick<
  ExecuteMainLineWorkbenchInput,
  "fileExists" | "readState" | "writeState" | "listActiveWork" | "ensureFrontend" | "connect" | "fetchHealth" | "pidAlive" | "killPid" | "captureProcessIdentity" | "resolvePortOwner" | "gracefulShutdown" | "terminateProcessTree"
>;

/** Slowest bounded step (frontend build bridge) is 600s; 15min covers the sum. */
export const MAIN_LINE_COMMAND_DEADLINE_MS = 900_000;
/** Stop operations never build; they must not inherit a build-sized timeout. */
export const MAIN_LINE_STOP_DEADLINE_MS = 30_000;

/**
 * Best-effort trace for close re-requests absorbed by the close-domain retry
 * backoff. Only writes when the runtime-manager surface already exists so unit
 * tests with synthetic workspace roots never fabricate directories.
 */
async function recordCloseBackoffCoalescedEvent(
  workspaceRoot: string,
  runtimeManagerDir: string,
  info: CloseBackoffCoalescedInfo
): Promise<void> {
  if (!existsSync(join(runtimeManagerDir, "state.json"))) {
    return;
  }
  appendSupervisorEventFallback(workspaceRoot, {
    eventCode: "electron.main_line_command.close_backoff_coalesced",
    message: "Close re-request was coalesced into the previous close result during retry backoff.",
    fields: {
      operation: info.operation,
      runs: info.runs,
      backoffMs: info.backoffMs,
      ageMs: Math.round(info.ageMs)
    }
  });
}

export async function runWorkbenchLifecycle(input: RunWorkbenchLifecycleInput): Promise<WorkbenchLifecycleResult> {
  if (input.signal?.aborted) {
    throw new PythonJsonBridgeError("aborted", "workbench lifecycle was aborted before spawn");
  }
  const targetEnvironment = input.targetEnvironment === undefined ? undefined : { ...input.targetEnvironment };
  const runtimeManagerDir = resolveRuntimeManagerDir(input.workspaceRoot);
  const queue = input.queue ?? getMainLineCommandQueueForProject(input.workspaceRoot, runtimeManagerDir, {
    persistIntent: (intent) => {
      return writeMainLineIntent(runtimeManagerDir, intent).catch(() => undefined);
    },
    writeOwnerMarker: () => {
      return writeMainLineQueueOwnerMarker(runtimeManagerDir).then(() => undefined).catch(() => undefined);
    },
    onCloseBackoffCoalesced: (info) => {
      return recordCloseBackoffCoalescedEvent(input.workspaceRoot, runtimeManagerDir, info);
    },
  });
  const deadlineMs = Math.max(
    1_000,
    Math.round(input.commandDeadlineMs ?? (
      ["stop", "force-stop", "shutdown"].includes(input.operation)
        ? MAIN_LINE_STOP_DEADLINE_MS
        : MAIN_LINE_COMMAND_DEADLINE_MS
    ))
  );
  // Deadline retirement evidence and decision for one timed-out command. Only
  // operator-initiated commands ever terminate anything; the evaluation is
  // fail-closed (see retireBackendOnDeadline) and always yields a reason that
  // is recorded as supervisor evidence and appended to the settle error.
  const evaluateDeadlineRetirement = async (commandId: string): Promise<DeadlineRetirementDecision> => {
    const pidAlive = input.pidAlive ?? knownPidIsAlive;
    let state: WorkbenchBackendState = {};
    try {
      state = input.readState ? input.readState() : readLauncherStateFile(launcherStatePath(input.workspaceRoot));
    } catch {
      state = {};
    }
    let registeredPid = 0;
    let expectedIdentity: PythonProcessIdentity | undefined;
    for (const [pidKey, createTimeKey, executableKey] of [
      ["backendPid", "backendCreateTime", "backendExecutable"],
      ["backendLaunchPid", "backendLaunchCreateTime", "backendLaunchExecutable"],
      ["spawnPid", "spawnCreateTime", "spawnExecutable"]
    ] as const) {
      const pid = Math.trunc(Number(state[pidKey] || 0));
      if (!(pid > 0) || !pidAlive(pid)) {
        continue;
      }
      registeredPid = pid;
      const createTime = Number(state[createTimeKey] || 0);
      const executable = String(state[executableKey] || "").trim();
      if (Number.isFinite(createTime) && createTime > 0 && executable) {
        expectedIdentity = { pid, createTime, executable };
      }
      break;
    }
    const captureProcessIdentity = (pid: number): Promise<PythonProcessIdentity | null> =>
      (input.captureProcessIdentity ?? capturePythonProcessIdentity)({
        pythonPath: input.pythonPath,
        workspaceRoot: input.workspaceRoot,
        pid,
        ...(input.targetEnvironment === undefined ? {} : { env: input.targetEnvironment }),
        signal: input.signal
      });
    return retireBackendOnDeadline({
      operation: input.operation,
      commandId,
      operatorInitiated: input.operatorInitiated === true,
      registeredPid,
      ...(expectedIdentity ? { expectedIdentity } : {}),
      port: Math.trunc(Number(state.backendPort || state.port || DEFAULT_WORKBENCH_PORT)),
      host: DEFAULT_WORKBENCH_HOST,
      pidAlive,
      ...(input.fetchHealth ? { fetchHealth: input.fetchHealth } : {}),
      ...(input.connect ? { connect: input.connect } : {}),
      captureProcessIdentity,
      ...(input.killPid ? { killPid: input.killPid } : {}),
      signal: input.signal
    });
  };
  return queue.submit({
    operation: input.operation,
    signal: input.signal,
    noBrowser: true,
    ...(input.onCommand ? { onCommand: async (command) => { input.onCommand?.(command.commandId); } } : {}),
    execute: async (command) => {
      if (input.signal?.aborted) {
        throw new PythonJsonBridgeError("aborted", "workbench lifecycle was aborted before spawn");
      }
      input.beforeExecute?.();
      const startedAtMs = Date.now();
      let attemptTimedOut = false;
      let spawnStarted = false;
      // One bounded execution attempt against the real workbench mutation.
      // Chain the caller's lease signal with an execution deadline so a command
      // can never stay in flight forever: either the caller aborts, the deadline
      // aborts, or the bounded primitives inside settle on their own.
      const runAttempt = async (
        attemptDeadlineMs: number,
        deadlineReason: Error,
        options: {
          recordTimeoutImmediately?: boolean;
          extraResultFields?: Pick<WorkbenchLifecycleResult, "deadlineRetirement">;
        } = {}
      ): Promise<WorkbenchLifecycleResult> => {
        const deadline = new AbortController();
        const forwardAbort = (): void => {
          deadline.abort(input.signal?.reason);
        };
        input.signal?.addEventListener("abort", forwardAbort, { once: true });
        attemptTimedOut = false;
        spawnStarted = false;
        const deadlineTimer = setTimeout(() => {
          deadline.abort(deadlineReason);
        }, attemptDeadlineMs);
        deadlineTimer.unref?.();
        try {
          const result = await executeMainLineWorkbench({
            workspaceRoot: input.workspaceRoot,
            pythonPath: input.pythonPath,
            targetEnvironment,
            operation: input.operation,
            interruptActiveWork: input.interruptActiveWork,
            operatorInitiated: input.operatorInitiated,
            deferredRestartIntentId: input.deferredRestartIntentId,
            deferredRestartRequestedBy: input.deferredRestartRequestedBy,
            gracefulShutdown: input.gracefulShutdown,
            terminateProcessTree: input.terminateProcessTree,
            fastCloseTiming: input.fastCloseTiming,
            controlToken: input.controlToken,
            command,
            signal: deadline.signal,
            spawnImpl: input.spawnImpl,
            beforeSpawn: () => {
              input.beforeSpawn?.();
              spawnStarted = true;
            },
            fileExists: input.fileExists,
            readState: input.readState,
            writeState: input.writeState,
            listActiveWork: input.listActiveWork,
            ensureFrontend: input.ensureFrontend,
            connect: input.connect,
            fetchHealth: input.fetchHealth,
            pidAlive: input.pidAlive,
            killPid: input.killPid,
            captureProcessIdentity: input.captureProcessIdentity,
            resolvePortOwner: input.resolvePortOwner
          });
          const settledResult: WorkbenchLifecycleResult = options.extraResultFields
            ? { ...result, ...options.extraResultFields }
            : result;
          deadline.signal.throwIfAborted();
          // An executed lifecycle command fulfils or obsoletes every queued
          // restart request; only a re-queued restart (active work returned)
          // keeps its intent pending for the Electron fulfilment pass.
          if (input.operation !== "start" && result.accepted && result.code !== "restart_queued") {
            supersedePendingDeferredRestartIntents({
              workspaceRoot: input.workspaceRoot,
              runtimeManagerDir,
              reason: `Superseded by accepted ${input.operation} command.`
            });
            // The same command settled the intents it superseded; drop the
            // settled files (including ones failed/expired by earlier passes)
            // so repeated rejections cannot accumulate intents forever.
            pruneTerminalDeferredRestartIntents({ runtimeManagerDir });
          }
          trackMainLineBackgroundWork(command, recordMainLineCommandSettlement({
            workspaceRoot: input.workspaceRoot,
            runtimeManagerDir,
            command,
            result: settledResult,
            startedAtMs,
            settledAtMs: Date.now()
          }));
          return settledResult;
        } catch (error: unknown) {
          attemptTimedOut = deadline.signal.aborted && deadline.signal.reason === deadlineReason;
          if (!attemptTimedOut || options.recordTimeoutImmediately) {
            trackMainLineBackgroundWork(command, recordMainLineCommandSettlement({
              workspaceRoot: input.workspaceRoot,
              runtimeManagerDir,
              command,
              error,
              timedOut: attemptTimedOut,
              startedAtMs,
              settledAtMs: Date.now()
            }));
          }
          throw error;
        } finally {
          clearTimeout(deadlineTimer);
          input.signal?.removeEventListener("abort", forwardAbort);
        }
      };
      const deadlineReason = new Error(
        `main-line ${input.operation} command ${command.commandId} exceeded its ${Math.round(deadlineMs / 1000)}s execution deadline`
      );
      try {
        return await runAttempt(deadlineMs, deadlineReason);
      } catch (error: unknown) {
        if (!attemptTimedOut) {
          throw error;
        }
        // The execution deadline fired. Operator-initiated commands may
        // verify-and-terminate the registered backend (deadlineRetirement);
        // every evaluation leaves durable evidence naming the decision.
        const retirement = await evaluateDeadlineRetirement(command.commandId);
        appendSupervisorEventFallback(input.workspaceRoot, {
          eventCode: DEADLINE_RETIREMENT_EVENT_CODE,
          message: retirement.reason.slice(0, 300),
          fields: {
            commandId: command.commandId,
            operation: input.operation,
            operatorInitiated: retirement.operatorInitiated,
            trigger: "execution_deadline",
            pid: retirement.pid,
            attempted: retirement.attempted,
            identityVerified: retirement.identityVerified,
            healthConfirmed: retirement.healthConfirmed,
            retired: retirement.retired
          }
        });
        const originalMessage = error instanceof Error ? error.message : String(error);
        const inStopPhase = ["stop", "force-stop", "shutdown"].includes(input.operation)
          || (input.operation === "restart" && !spawnStarted);
        if (!retirement.retired || !inStopPhase) {
          const settledError = new Error(`${originalMessage}; ${retirement.reason}`);
          trackMainLineBackgroundWork(command, recordMainLineCommandSettlement({
            workspaceRoot: input.workspaceRoot,
            runtimeManagerDir,
            command,
            error: settledError,
            timedOut: true,
            ...(retirement.retired
              ? { deadlineRetirement: { pid: retirement.pid, reason: retirement.reason } }
              : {}),
            startedAtMs,
            settledAtMs: Date.now()
          }));
          throw settledError;
        }
        // Stop-phase deadline (including pre-spawn restart): retirement freed
        // the registered backend, so run the command once more through the
        // normal path — stop finishes or restart continues to start, and state,
        // evidence and intent supersede all settle cleanly. Bounded again.
        const retryReason = new Error(
          `main-line ${input.operation} command ${command.commandId} exceeded its `
          + `${Math.round(deadlineMs / 1000)}s execution deadline; retry after verified deadline retirement`
        );
        const retried = await runAttempt(deadlineMs, retryReason, {
          recordTimeoutImmediately: true,
          extraResultFields: {
            deadlineRetirement: { pid: retirement.pid, reason: retirement.reason }
          }
        });
        return retried.accepted
          ? { ...retried, deadlineRetirement: { pid: retirement.pid, reason: retirement.reason } }
          : retried;
      }
    },
  });
}
