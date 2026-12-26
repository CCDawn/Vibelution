import type { UpdateReview } from "../process/launcherUpdate.js";
import { boundedDesktopControlFetch } from "./boundedFetch.js";
import {
  AdmissionDeniedError,
  MAIN_INSTANCE_ID,
  deniedLifecycleResult,
  isStartLikeOperation
} from "../lifecycle/instanceAdmissionControl.js";
import {
  admitLifecycleCommand,
  ensureAdmissionLoaded
} from "../lifecycle/instanceAdmissionStore.js";
import {
  overlayLauncherWindowTruth,
  type LauncherWindowTruth,
  type ResolveLauncherLifecycleInFlight,
} from "../windows/launcherWindowTruthOverlay.js";

export const LAUNCHER_IPC_HOST_NOT_READY = "LAUNCHER_IPC_HOST_NOT_READY";
export const LAUNCHER_IPC_UNSUPPORTED_PATH = "LAUNCHER_IPC_UNSUPPORTED_PATH";
export const LAUNCHER_IPC_INVALID_PAYLOAD = "LAUNCHER_IPC_INVALID_PAYLOAD";
export const LAUNCHER_IPC_HTTP_ERROR_PREFIX = "LAUNCHER_IPC_HTTP_";
export const LAUNCHER_IPC_NETWORK_ERROR = "LAUNCHER_IPC_NETWORK_ERROR";
export const LAUNCHER_IPC_LIFECYCLE_ERROR = "LAUNCHER_IPC_LIFECYCLE_ERROR";

const LIFECYCLE_PATHS = new Set(["start", "stop", "force-stop", "restart", "rebuild-and-start"]);
const BRANCH_INSTANCE_PATHS = new Set([
  "branch-instances/start",
  "branch-instances/stop",
  "branch-instances/force-stop",
  "branch-instances/restart"
]);
const LAUNCHER_API_PATHS = new Set([
  "status",
  "freshness",
  "branch-instances",
  "branch-instances/cleanup",
  "branch-instances/cleanup-metadata",
  "settings/workbench-window",
  "settings/startup",
  "developer-mode",
  "developer-mode/reset-sandbox",
  "developer-mode/noise-overview",
  "developer-mode/cleanup/preview",
  "developer-mode/cleanup/apply",
  "maintenance/reset/summary",
  "maintenance/reset/preview",
  "maintenance/reset/apply"
]);

export type OrchestratedLifecycleResult = {
  schemaVersion: 1;
  accepted: boolean;
  operation: string;
  commandId?: string;
  requestId?: string;
  message?: string;
  code?: string;
  shellStale?: boolean;
  retryAfterMs?: number;
  activeWorkRuns?: unknown[];
};

export type OrchestratedBranchInstanceResult = {
  schemaVersion: 1;
  accepted: boolean;
  operation: string;
  instanceId?: string;
  port?: number;
  controlPort?: number;
  generation?: number;
  commandId?: string;
  requestId?: string;
  deadlineAt?: string;
  message?: string;
  code?: string;
  retryAfterMs?: number;
  activeWorkRuns?: unknown[];
};

export type LauncherIpcInvokePayload = {
  schemaVersion: 1;
  path: string;
  init?: {
    method?: "GET" | "POST" | "PUT" | "DELETE";
    headers?: Record<string, string>;
    body?: unknown;
  };
};

export type LauncherIpcInvokeResult =
  | { ok: true; payload: unknown }
  | { ok: false; error: { code: string; message: string } };

export type LauncherIpcHostContext = {
  launcherOrigin: string;
  controlToken: string;
};

function launcherIpcError(code: string, message: string): LauncherIpcInvokeResult {
  return { ok: false, error: { code, message } };
}

function launcherApiRoute(path: string): string {
  return String(path || "").trim().split("?")[0].split("#")[0];
}

function wantsCleanupMetadata(path: string): boolean {
  const query = String(path || "").trim().split("?")[1] || "";
  return /(^|&)cleanupMetadata=1(?:&|$)/.test(query);
}

function isLauncherApiPath(path: string): boolean {
  // This endpoint is a closed local configuration protocol, not a proxy to
  // Workbench routes. A dedicated main-owned worker retains draft credential
  // capabilities without attaching to the retired Python HTTP control plane.
  if (path.startsWith("settings/models")) return path === "settings/models";
  const raw = launcherApiRoute(path);
  if (!raw) {
    return false;
  }
  if (raw.includes("\\") || raw.includes("..") || raw.includes("//") || raw.includes("://")) {
    return false;
  }
  if (raw.startsWith("/") || raw.startsWith("?") || raw.startsWith("#")) {
    return false;
  }
  const firstSegment = raw.split("/")[0];
  const allowed = new Set([
    "status",
    "freshness",
    "start",
    "stop",
    "force-stop",
    "restart",
    "rebuild-and-start",
    "branch-instances",
    "settings",
    "developer-mode",
    "maintenance",
    "supervisor",
    "lifecycle-intents",
    "workbench-close-transactions",
    "desktop-actions",
    "desktop-sessions",
    "restart-latest-shell",
  ]);
  return allowed.has(firstSegment);
}

function normalizePayload(payload: LauncherIpcInvokePayload): LauncherIpcInvokePayload | null {
  if (!payload || typeof payload !== "object" || payload.schemaVersion !== 1) {
    return null;
  }
  const path = String(payload.path ?? "").trim();
  if (!path) {
    return null;
  }
  const init = payload.init && typeof payload.init === "object" ? payload.init : undefined;
  const method = (init?.method ?? "GET").toUpperCase() as "GET" | "POST" | "PUT" | "DELETE";
  if (!["GET", "POST", "PUT", "DELETE"].includes(method)) {
    return null;
  }
  return {
    schemaVersion: 1,
    path,
    ...(init ? { init: { ...init, method } } : { init: { method } }),
  };
}

async function readFailureDetail(response: Response): Promise<string> {
  try {
    const payload = (await response.json()) as unknown;
    if (typeof payload === "object" && payload !== null) {
      const record = payload as Record<string, unknown>;
      const detail = record.detail;
      if (typeof detail === "string" && detail.trim()) {
        return detail.trim();
      }
      if (typeof detail === "object" && detail !== null && typeof (detail as Record<string, unknown>).message === "string") {
        return String((detail as Record<string, unknown>).message).trim();
      }
      if (typeof record.message === "string" && record.message.trim()) {
        return record.message.trim();
      }
    }
  } catch {
    // ignore body parse failures
  }
  return `HTTP ${response.status}`;
}

function instanceIdFromPayload(apiRoute: string, payload: LauncherIpcInvokePayload): string {
  if (apiRoute.startsWith("branch-instances")) {
    const body = payload.init?.body;
    if (typeof body === "object" && body !== null) {
      return String((body as Record<string, unknown>).instanceId || "").trim();
    }
    return "";
  }
  return MAIN_INSTANCE_ID;
}

function lifecycleOperationOf(apiRoute: string): string {
  if (apiRoute.startsWith("branch-instances/")) {
    return apiRoute.slice("branch-instances/".length);
  }
  return apiRoute;
}

function deniedAdmissionError(error: unknown, operation: string): LauncherIpcInvokeResult | null {
  if (!(error instanceof AdmissionDeniedError)) {
    return null;
  }
  return {
    ok: true,
    payload: deniedLifecycleResult({
      operation,
      instanceId: error.instanceId,
      decision: {
        admitted: false,
        code: error.code,
        retryAfterMs: error.retryAfterMs,
        message: error.message,
        eventName: error.eventName
      }
    })
  };
}

export function createLauncherIpcHost(input: {
  resolveContext: () => Promise<LauncherIpcHostContext | null>;
  resolveWindowTruth?: () => LauncherWindowTruth;
  orchestrateLifecycle?: (operation: string, payload: LauncherIpcInvokePayload) => Promise<OrchestratedLifecycleResult>;
  orchestrateBranchInstance?: (operation: string, payload: LauncherIpcInvokePayload) => Promise<OrchestratedBranchInstanceResult>;
  orchestrateLauncherApi?: (path: string, payload: LauncherIpcInvokePayload) => Promise<unknown>;
  invokeModelSettings?: (payload: unknown) => Promise<LauncherIpcInvokeResult>;
  restartLatestShell?: (review?: UpdateReview | null) => Promise<OrchestratedLifecycleResult>;
  resolveLocalStatus?: () => unknown;
  resolveLocalBranchInstances?: () => unknown;
  resolveLifecycleInFlight?: ResolveLauncherLifecycleInFlight;
  fetchImpl?: typeof fetch;
  requestTimeoutMs?: number;
  admissionStorePath?: string;
}) {
  const fetchImpl = input.fetchImpl ?? fetch;
  const resolveWindowTruth = input.resolveWindowTruth ?? (() => ({ workbench: null, instances: [] }));
  const admissionStorePath = input.admissionStorePath;

  return {
    async invoke(payload: LauncherIpcInvokePayload, review?: UpdateReview | null): Promise<LauncherIpcInvokeResult> {
      const normalized = normalizePayload(payload);
      if (normalized === null) {
        return launcherIpcError(LAUNCHER_IPC_INVALID_PAYLOAD, "Launcher IPC payload must use schemaVersion 1.");
      }
      if (!isLauncherApiPath(normalized.path)) {
        return launcherIpcError(
          LAUNCHER_IPC_UNSUPPORTED_PATH,
          `Launcher IPC path is outside the /api/launcher control surface: ${normalized.path.slice(0, 80)}`,
        );
      }
      const apiRoute = launcherApiRoute(normalized.path);
      if (apiRoute === "settings/models") {
        if (normalized.init?.method !== "POST" || !normalized.init.body
            || typeof normalized.init.body !== "object" || Array.isArray(normalized.init.body)) {
          return launcherIpcError(LAUNCHER_IPC_INVALID_PAYLOAD, "Model settings requires a POST request object.");
        }
        if (!input.invokeModelSettings) {
          return launcherIpcError(LAUNCHER_IPC_HOST_NOT_READY, "Model settings service is not ready.");
        }
        try {
          return await input.invokeModelSettings(normalized.init.body);
        } catch {
          return launcherIpcError(LAUNCHER_IPC_NETWORK_ERROR, "模型设置服务暂时不可用，请重新读取。");
        }
      }
      if (apiRoute === "restart-latest-shell" && input.restartLatestShell) {
        try {
          return { ok: true, payload: await input.restartLatestShell(review) };
        } catch (error: unknown) {
          return launcherIpcError(
            LAUNCHER_IPC_LIFECYCLE_ERROR,
            error instanceof Error ? error.message : String(error)
          );
        }
      }
      if (LIFECYCLE_PATHS.has(apiRoute) && input.orchestrateLifecycle) {
        const operation = lifecycleOperationOf(apiRoute);
        try {
          if (isStartLikeOperation(operation)) {
            const decision = await admitLifecycleCommand({
              instanceId: instanceIdFromPayload(apiRoute, normalized),
              operation,
              storePath: admissionStorePath
            });
            if (!decision.admitted) {
              return {
                ok: true,
                payload: deniedLifecycleResult({
                  operation,
                  instanceId: MAIN_INSTANCE_ID,
                  decision
                })
              };
            }
          }
          const result = await input.orchestrateLifecycle(normalized.path, normalized);
          return { ok: true, payload: result };
        } catch (error: unknown) {
          return deniedAdmissionError(error, operation) || launcherIpcError(
            LAUNCHER_IPC_LIFECYCLE_ERROR,
            error instanceof Error ? error.message : String(error)
          );
        }
      }
      if (apiRoute === "status" && input.resolveLocalStatus) {
        await ensureAdmissionLoaded(admissionStorePath);
        return {
          ok: true,
          payload: overlayLauncherWindowTruth(apiRoute, input.resolveLocalStatus(), resolveWindowTruth())
        };
      }
      // Recovery must observe backend health after consent, even when the
      // periodic branch list still holds an orphaned-window snapshot.
      const runtimeCheck = normalized.path === "branch-instances?runtimeOnly=true";
      if (apiRoute === "branch-instances" && input.resolveLocalBranchInstances && !runtimeCheck && !wantsCleanupMetadata(normalized.path)) {
        await ensureAdmissionLoaded(admissionStorePath);
        return {
          ok: true,
          // Only the local branch-instances path stamps in-flight lifecycle
          // state: the HTTP fallback and the orchestrator-backed cleanup
          // path keep their raw payloads untouched.
          payload: overlayLauncherWindowTruth(
            apiRoute,
            input.resolveLocalBranchInstances(),
            resolveWindowTruth(),
            input.resolveLifecycleInFlight
          )
        };
      }
      if (BRANCH_INSTANCE_PATHS.has(apiRoute) && input.orchestrateBranchInstance) {
        const operation = apiRoute.split("/")[1];
        try {
          const instanceId = instanceIdFromPayload(apiRoute, normalized);
          if (instanceId === MAIN_INSTANCE_ID && isStartLikeOperation(operation)) {
            const decision = await admitLifecycleCommand({ instanceId, operation, storePath: admissionStorePath });
            if (!decision.admitted) {
              return { ok: true, payload: deniedLifecycleResult({ operation, instanceId, decision }) };
            }
          }
          const result = await input.orchestrateBranchInstance(operation, normalized);
          return { ok: true, payload: result };
        } catch (error: unknown) {
          return deniedAdmissionError(error, operation) || launcherIpcError(
            LAUNCHER_IPC_LIFECYCLE_ERROR,
            error instanceof Error ? error.message : String(error)
          );
        }
      }
      if (LAUNCHER_API_PATHS.has(apiRoute) && input.orchestrateLauncherApi) {
        try {
          const result = await input.orchestrateLauncherApi(normalized.path, normalized);
          return {
            ok: true,
            payload: overlayLauncherWindowTruth(apiRoute, result, resolveWindowTruth(), runtimeCheck ? input.resolveLifecycleInFlight : undefined)
          };
        } catch (error: unknown) {
          return launcherIpcError(
            LAUNCHER_IPC_LIFECYCLE_ERROR,
            error instanceof Error ? error.message : String(error)
          );
        }
      }
      let context: LauncherIpcHostContext | null;
      try {
        context = await input.resolveContext();
      } catch (error: unknown) {
        return launcherIpcError(
          LAUNCHER_IPC_NETWORK_ERROR,
          error instanceof Error ? error.message : String(error)
        );
      }
      if (context === null) {
        return launcherIpcError(
          LAUNCHER_IPC_HOST_NOT_READY,
          "Launcher IPC control plane host is not ready.",
        );
      }
      const init = normalized.init ?? { method: "GET" };
      const method = init.method ?? "GET";
      const headers: Record<string, string> = {
        "X-Vibelution-Control-Token": context.controlToken,
        ...(init.headers ?? {}),
      };
      if (init.body !== undefined) {
        headers["Content-Type"] = headers["Content-Type"] ?? "application/json";
      }
      let response: Response;
      try {
        response = await boundedDesktopControlFetch({
          fetchImpl,
          resource: `${new URL(context.launcherOrigin).origin}/api/launcher/${normalized.path}`,
          operation: `launcher ipc ${normalized.path}`,
          requestTimeoutMs: input.requestTimeoutMs,
          init: {
            method,
            headers,
            body: init.body === undefined ? undefined : JSON.stringify(init.body),
          },
        });
      } catch (error: unknown) {
        return launcherIpcError(
          LAUNCHER_IPC_NETWORK_ERROR,
          error instanceof Error ? error.message : String(error),
        );
      }
      if (!response.ok) {
        return launcherIpcError(
          `${LAUNCHER_IPC_HTTP_ERROR_PREFIX}${response.status}`,
          await readFailureDetail(response),
        );
      }
      try {
        const payload = (await response.json()) as unknown;
        return {
          ok: true,
          payload: overlayLauncherWindowTruth(apiRoute, payload, resolveWindowTruth())
        };
      } catch (error: unknown) {
        return launcherIpcError(
          LAUNCHER_IPC_NETWORK_ERROR,
          error instanceof Error ? error.message : String(error),
        );
      }
    },
  };
}
