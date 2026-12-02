import {
  PID_TERMINATE_WAIT_MS,
  terminatePid
} from "../../process/workbenchBackendRetire.js";
import {
  probeBackendHealthy,
  type WorkbenchHealthResponse
} from "../../process/workbenchBackendHealth.js";
import type { PythonProcessIdentity } from "../../process/pythonJsonBridge.js";
import { knownPidIsAlive } from "./observation.js";

/** Post-kill liveness poll cadence for the bounded confirmation wait. */
const DEADLINE_RETIREMENT_POLL_MS = 100;

/** Supervisor-fallback event recorded whenever a deadline retirement was evaluated. */
export const DEADLINE_RETIREMENT_EVENT_CODE = "workbench.backend_deadline_retirement";

export type DeadlineRetirementDecision = {
  /** A registered, identity-verified backend pid was terminated and its death confirmed. */
  retired: boolean;
  /** A kill signal was actually sent to the registered pid. */
  attempted: boolean;
  /** The registered backend pid this decision looked at (0 = none registered). */
  pid: number;
  /** The command's source qualifies for deadline retirement (operator-initiated). */
  operatorInitiated: boolean;
  /** The live process identity was captured and matched the registered identity. */
  identityVerified: boolean;
  /** The backend answered a health probe, so its state was confirmable. */
  healthConfirmed: boolean;
  /** Human-readable settle reason; safe to append to command settlement messages. */
  reason: string;
};

export type RetireBackendOnDeadlineInput = {
  operation: string;
  commandId: string;
  /** Only operator-initiated commands may verify-and-terminate on a deadline. */
  operatorInitiated: boolean;
  /** The registered backend pid from the launcher state (0 = none). */
  registeredPid: number;
  /** Identity recorded with the registration; a mismatch proves pid reuse. */
  expectedIdentity?: PythonProcessIdentity;
  /** Backend port used for the "is the state confirmable" health probe. */
  port: number;
  host?: string;
  pidAlive?: (pid: number) => boolean;
  fetchHealth?: (url: string) => Promise<WorkbenchHealthResponse>;
  connect?: (port: number, host: string) => Promise<boolean>;
  captureProcessIdentity?: (pid: number) => Promise<PythonProcessIdentity | null>;
  /** Injected kill channel (verified retirement path); no port/name-based fallback. */
  killPid?: (pid: number) => void | Promise<void>;
  signal?: AbortSignal;
  now?: () => number;
  delay?: (ms: number) => Promise<void>;
  postKillWaitMs?: number;
};

function identityMatchesRegistration(
  identity: PythonProcessIdentity,
  expected: PythonProcessIdentity
): boolean {
  return Math.trunc(Number(identity.pid)) === Math.trunc(Number(expected.pid))
    && Number(identity.createTime) === Number(expected.createTime)
    && String(identity.executable || "").trim() === String(expected.executable || "").trim();
}

async function defaultDelay(ms: number, signal?: AbortSignal): Promise<void> {
  signal?.throwIfAborted();
  await new Promise<void>((resolve) => {
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, Math.max(0, ms));
    const onAbort = () => {
      clearTimeout(timer);
      signal?.removeEventListener("abort", onAbort);
    };
    signal?.addEventListener("abort", onAbort, { once: true });
  });
}

/**
 * Deadline retirement for main-line lifecycle commands: an operator command
 * whose graceful window elapsed, whose registered backend process is still
 * alive and whose state is NOT confirmable (health probe unanswered), may
 * terminate exactly the registered backend pid — never a port occupant, never
 * a process name match, never an unregistered pid — through the injected
 * kill channel used by the existing verified retirement path.
 *
 * Fail-closed at every step: non-operator commands, missing registrations,
 * already-exited pids, answerable health checks, unverifiable or mismatched
 * identities, and missing kill channels all leave the process untouched and
 * return the reason for the settlement message instead.
 */
export async function retireBackendOnDeadline(
  input: RetireBackendOnDeadlineInput
): Promise<DeadlineRetirementDecision> {
  const pid = Math.trunc(Number(input.registeredPid || 0));
  const pidAlive = input.pidAlive ?? knownPidIsAlive;
  const now = input.now ?? Date.now;
  const base = {
    retired: false,
    attempted: false,
    pid,
    operatorInitiated: input.operatorInitiated === true,
    identityVerified: false,
    healthConfirmed: false,
    reason: ""
  };
  if (!base.operatorInitiated) {
    return {
      ...base,
      reason: `main-line ${input.operation} command ${input.commandId} exceeded its execution deadline; `
        + `deadline retirement is reserved for operator-initiated commands`
    };
  }
  if (pid <= 0) {
    return {
      ...base,
      reason: "deadline exceeded; the launcher state registers no backend pid to retire"
    };
  }
  if (!pidAlive(pid)) {
    return {
      ...base,
      reason: `deadline exceeded; registered backend pid ${pid} has already exited`
    };
  }
  input.signal?.throwIfAborted();
  // "State confirmable" means the health probe answers: a backend that still
  // serves /api/health is never force-stopped, whatever the deadline pressure.
  const healthy = await probeBackendHealthy({
    port: input.port,
    host: input.host,
    readiness: "routes",
    signal: input.signal,
    connect: input.connect,
    fetchHealth: input.fetchHealth
  });
  if (healthy) {
    return {
      ...base,
      healthConfirmed: true,
      reason: `deadline exceeded; backend health is confirmed on port ${Math.trunc(input.port)} `
        + `so the registered backend pid ${pid} stays untouched`
    };
  }
  const identity = input.captureProcessIdentity ? await input.captureProcessIdentity(pid) : null;
  const identityCaptured = Boolean(
    identity
    && Math.trunc(Number(identity.pid)) === pid
    && Number(identity.createTime) > 0
    && String(identity.executable || "").trim()
  );
  if (!identityCaptured || !identity) {
    return {
      ...base,
      reason: `deadline exceeded; the live identity of registered backend pid ${pid} could not be captured `
        + `so no process was terminated`
    };
  }
  if (input.expectedIdentity && !identityMatchesRegistration(identity, input.expectedIdentity)) {
    return {
      ...base,
      reason: `deadline exceeded; the live process at pid ${pid} does not match the registered backend identity `
        + `so no process was terminated`
    };
  }
  const killPid = input.killPid ?? terminatePid;
  input.signal?.throwIfAborted();
  await killPid(pid);
  const waitMs = Math.max(1, Math.round(input.postKillWaitMs ?? PID_TERMINATE_WAIT_MS));
  const delay = input.delay ?? ((ms: number) => defaultDelay(ms, input.signal));
  const startedAt = now();
  while (pidAlive(pid)) {
    input.signal?.throwIfAborted();
    const elapsed = now() - startedAt;
    if (elapsed >= waitMs) {
      return {
        ...base,
        attempted: true,
        identityVerified: true,
        reason: `deadline retirement sent a verified termination to registered backend pid ${pid} `
          + `but could not confirm its exit within ${Math.round(waitMs / 1000)}s`
      };
    }
    await delay(Math.min(DEADLINE_RETIREMENT_POLL_MS, waitMs - elapsed));
  }
  return {
    ...base,
    attempted: true,
    identityVerified: true,
    retired: true,
    reason: `deadline retirement verified and terminated the registered backend pid ${pid} `
      + `after the ${input.operation} command exceeded its execution deadline`
  };
}
