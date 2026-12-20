import { statSync } from "node:fs";
import { dirname } from "node:path";
import { resolveDeferredProjectLaunchSettings, type DesktopLaunchSettingsInput } from "../launch/desktopLaunchSettings.js";
import { knownPidIsAlive, probeTcpConnect } from "../lifecycle/mainLine/observation.js";
import { resolveRuntimeManagerDir } from "../lifecycle/projectStoragePaths.js";
import type { readRuntimeManagerLauncherStatusSummary } from "../lifecycle/runtimeManagerStatusSnapshot.js";
import {
  classifyWorkbenchPortOccupant, DEFAULT_WORKBENCH_HOST, launcherStatePath, readLauncherStateFile,
} from "../process/workbenchBackend.js";
import type { RunWorkbenchLifecycleInput, WorkbenchLifecycleResult } from "../process/workbenchLifecycle.js";
import { createAssistantProjectLifecycle } from "./projectLifecycle.js";
import { createAssistantProjectLifecycleRequests } from "./projectLifecycleRequests.js";
import { AssistantProjectLifecycleRequestStore } from "./projectLifecycleRequestStore.js";
import type { AssistantProjectRegistryConnection } from "./projectRegistryConnection.js";
import { parseMainControlClaim, type MainControlRequest } from "./mainControlTransport.js";
import type { ProjectAdmission } from "../lifecycle/projectAdmission.js";
import type { BranchLifecycleCommandOwner } from "../lifecycle/branchLifecycleCommands.js";
import { createAssistantBranchLifecycle } from "./branchLifecycle.js";

async function readElectronMainProjectStatus(workspaceRoot: string): Promise<{ state: string }> {
  const raw = readLauncherStateFile(launcherStatePath(workspaceRoot));
  if (String(raw.lastSource ?? "").trim() !== "electron_main") return { state: "unknown" };
  const phase = String(raw.phase ?? "").trim().toLowerCase();
  const desired = String(raw.desiredState ?? "").trim().toLowerCase();
  const observed = String(raw.observedState ?? "").trim().toLowerCase();
  if (["failed", "error"].includes(phase) || observed === "failed") return { state: "failed" };
  const closing = ["closing", "stopping", "force_stopping"].includes(phase)
    || (desired === "closed" && observed.length > 0 && observed !== "closed");
  if (closing) return { state: "stopping" };
  if (["starting", "booting", "opening", "building"].includes(phase)) return { state: "starting" };
  if (phase !== "steady") return { state: "unknown" };
  const rawHost = raw.host;
  const host = rawHost === undefined || rawHost === null || (typeof rawHost === "string" && !rawHost.trim())
    ? DEFAULT_WORKBENCH_HOST : typeof rawHost === "string" ? rawHost.trim().toLowerCase() : null;
  const port = Number(raw.backendPort || raw.port || 0);
  if (!host || !["127.0.0.1", "localhost"].includes(host)
    || !Number.isSafeInteger(port) || port < 0 || port > 65535) return { state: "unknown" };
  const recordedPid = (value: unknown): number | null => {
    if (value === undefined || value === null) return 0;
    return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 ? value : null;
  };
  const backendPid = recordedPid(raw.backendPid), launchPid = recordedPid(raw.backendLaunchPid), spawnPid = recordedPid(raw.spawnPid);
  if (backendPid === null || launchPid === null || spawnPid === null) return { state: "unknown" };
  if (desired === "open" && observed === "open") {
    if (port <= 0 || backendPid <= 0 || !knownPidIsAlive(backendPid)) return { state: "unknown" };
    const occupant = await classifyWorkbenchPortOccupant({ port, host, workspaceRoot });
    if (occupant.kind === "same-project-backend" && occupant.healthVerified !== false && occupant.pid === backendPid) {
      return { state: "running" };
    }
    return { state: "unknown" };
  }
  if (desired === "closed" && observed === "closed") {
    if ([backendPid, launchPid, spawnPid].some(pid => pid > 0 && knownPidIsAlive(pid))) return { state: "unknown" };
    if (port > 0 && await probeTcpConnect(port, host)) return { state: "unknown" };
    return { state: "stopped" };
  }
  return { state: "unknown" };
}

/** Production composition for the existing main-owned native lifecycle engine.
 * No assistant Python fallback, global environment switching, bootstrap or SDK.
 */
export function createAssistantProjectMainControl(options: {
  admission?: ProjectAdmission;
  directory: string;
  registry: Pick<AssistantProjectRegistryConnection, "snapshot" | "registration">;
  launch: DesktopLaunchSettingsInput;
  operatorConfigPath: string;
  runLifecycle?: (input: RunWorkbenchLifecycleInput) => Promise<WorkbenchLifecycleResult>;
  listActiveWork?: RunWorkbenchLifecycleInput["listActiveWork"];
  readStatusSummary?: typeof readRuntimeManagerLauncherStatusSummary;
  branchOwner?: BranchLifecycleCommandOwner;
}): (request: MainControlRequest) => Promise<unknown> {
  const launch = { ...options.launch, env: { ...options.launch.env }, cliArgs: { ...options.launch.cliArgs } };
  const registry = options.registry;
  const isMainTarget = (projectId: string, root: string) => {
    const registration = registry.registration(projectId);
    return Boolean(registration && registration.root === root && registration.integrationRoot === root);
  };
  const facade = createAssistantProjectLifecycle({
    admission: options.admission,
    getPermissionSnapshot: () => registry.snapshot(),
    resolveRuntimeContext: async target => {
      // Branch instances use their existing supervisor/instances owner. A
      // per-root main-line queue must not silently replace that lifecycle.
      if (!isMainTarget(target.projectId, target.workspaceRoot)) return null;
      const resolved = resolveDeferredProjectLaunchSettings(launch, target.workspaceRoot, options.operatorConfigPath);
      if (resolved.workspaceRoot !== target.workspaceRoot || !resolved.pythonPath || !resolved.configPath) return null;
      try { if (!statSync(resolved.pythonPath).isFile() || !statSync(resolved.configPath).isFile()) return null; }
      catch { return null; }
      const environment: NodeJS.ProcessEnv = { ...launch.env };
      const isolated = new Set([
        "VIBELUTION_WORKSPACE_ROOT", "VIBELUTION_PYTHON_PATH", "PYTHON", "PYTHONPATH", "PYTHONHOME", "VIBELUTION_PROCESS_ROLE",
        "VIBELUTION_PORT", "AGENT_WORKBENCH_BACKEND_PORT", "VIBELUTION_LAUNCHER_PORT", "AGENT_LAUNCHER_CONTROL_PORT",
        "VIBELUTION_WEB_CONTROL_TOKEN", "VIBELUTION_WORKBENCH_URL", "VIBELUTION_INSTANCE_ID", "VIBELUTION_DATA_HOME",
        "VIBELUTION_ALLOW_DIRTY_LAUNCH", "VIBELUTION_ALLOW_NON_MAIN_LAUNCH",
      ]);
      for (const key of Object.keys(environment)) if (isolated.has(key.toUpperCase()) || key.toUpperCase().startsWith("VIBELUTION_ASSISTANT_")) delete environment[key];
      environment.VIBELUTION_WORKSPACE_ROOT = target.workspaceRoot;
      environment.VIBELUTION_CONFIG_PATH = resolved.configPath;
      environment.VIBELUTION_CONFIG_HOME = dirname(resolved.configPath);
      // The native target resolves its configured/active data owner. Injecting
      // the canonical instance directory here overrides [storage].data_home
      // and breaks the existing subject's authority under the same binding.
      environment.VIBELUTION_PYTHON_PATH = resolved.pythonPath;
      environment.PYTHON = resolved.pythonPath;
      return { workspaceRoot: target.workspaceRoot, pythonPath: resolved.pythonPath, operatorConfigPath: resolved.configPath,
        runtimeManagerDir: resolveRuntimeManagerDir(target.workspaceRoot), environment };
    },
    readStatus: async target => {
      if (!isMainTarget(target.projectId, target.workspaceRoot)) throw new Error("unsupported target");
      if (!options.readStatusSummary) return readElectronMainProjectStatus(target.workspaceRoot);
      const summary = options.readStatusSummary(target.workspaceRoot);
      const phase = summary.phase.toLowerCase(), observed = summary.observedState.toLowerCase();
      let state = "unknown";
      if (["failed", "error"].includes(phase) || observed === "failed") state = "failed";
      else if (["closing", "stopping", "force_stopping"].includes(phase)) state = "stopping";
      else if (["starting", "booting", "opening", "building"].includes(phase)) state = "starting";
      else if (summary.backendHealthy && summary.backendPortListening) state = "running";
      else if (observed === "closed" && !summary.backendHealthy && !summary.backendPortListening) state = "stopped";
      return { state };
    },
    ...(options.runLifecycle ? { runLifecycle: options.runLifecycle } : {}),
    ...(options.listActiveWork ? { listActiveWork: options.listActiveWork } : {}),
  });
  const branch = options.branchOwner ? createAssistantBranchLifecycle({ owner: options.branchOwner,
    getPermissionSnapshot: () => registry.snapshot(), admission: options.admission,
    integrationRootFor: projectId => registry.registration(projectId)?.integrationRoot }) : null;
  const targetFacade = (projectId: string) => {
    const registration = registry.registration(projectId);
    if (!registration) throw new Error("ASSISTANT_PROJECT_UNAVAILABLE");
    if (registration.root === registration.integrationRoot) return facade;
    if (!branch) throw new Error("ASSISTANT_BRANCH_UNAVAILABLE");
    return branch;
  };
  const combined = { bindingFor: (projectId: string) => targetFacade(projectId).bindingFor(projectId),
    dispatch: (input: unknown, execution?: Parameters<typeof facade.dispatch>[1]) => {
      const projectId = (input as { projectId: string }).projectId;
      return targetFacade(projectId).dispatch(input, execution);
    } };
  const requests = createAssistantProjectLifecycleRequests({ facade: combined,
    store: new AssistantProjectLifecycleRequestStore({ directory: options.directory }) });
  return async input => {
    const request = parseMainControlClaim({ schemaVersion: 1, request: input })!;
    if (request.action !== "project_status" && request.action !== "project_lifecycle" && request.action !== "project_lifecycle_receipt") throw new Error("ASSISTANT_MAIN_CONTROL_INVALID");
    let code: "project_unavailable" | "prerequisite_required" | undefined;
    try {
      const registered = registry.registration(request.projectId);
      if (!registered) code = "project_unavailable";
      else if (registered.root !== registered.integrationRoot && !branch) code = "prerequisite_required";
    } catch { code = "project_unavailable"; }
    if (code) return { schemaVersion: 1, projectId: request.projectId, operation: request.operation, code,
      ...(request.action === "project_status" ? { accepted: false } : { requestId: request.requestId, state: "unknown" }) };
    if (request.action === "project_status") return combined.dispatch({ projectId: request.projectId, operation: "status" });
    const identity = { requestId: request.requestId, projectId: request.projectId, operation: request.operation };
    return request.action === "project_lifecycle" ? requests.dispatch(identity) : requests.receipt(identity);
  };
}
