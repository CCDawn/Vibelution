import {
  CLIENT_OPERATION_ID_HEADER,
  currentClientOperationId,
} from "../app/clientOperationContext";

const CONTROL_TOKEN_ENDPOINT = "/api/control-token";
const CONTROL_TOKEN_HEADER_FALLBACK = "X-Vibelution-Control-Token";
const INVALID_CONTROL_TOKEN_DETAIL = "Missing or invalid web control token";
export const CONTROL_TOKEN_TIMEOUT_MS = 8_000;

// Coalesce a burst of polls. A quiet tab revalidates on demand before sending
// protected requests to a possibly restarted backend. No background timer.
const CONTROL_BURST_MS = 1_000;
type ControlFlight = {
  promise: Promise<{ header: string; token: string }>;
  readyAt?: number;
};
const controlFlights = new Map<string, ControlFlight>();
let fetchJsonFailureReporter: ((report: FetchJsonFailureReport) => void) | null = null;

export type FetchJsonFailureReport = {
  endpoint: string;
  method: string;
  status: number | null;
  message: string;
  failureKind: "http" | "network";
};

export type FetchJsonHttpErrorOptions = {
  status: number;
  code?: string | null;
  details?: unknown;
};

/**
 * Structured failure for a JSON HTTP response.
 *
 * Callers may use the status and server problem code to distinguish an
 * unavailable route from a domain failure. The message remains the same
 * human-readable text used by the legacy transport callers.
 */
export class FetchJsonHttpError extends Error {
  readonly status: number;
  readonly code: string | null;
  readonly details: unknown;

  constructor(message: string, options: FetchJsonHttpErrorOptions) {
    super(message);
    this.name = "FetchJsonHttpError";
    this.status = options.status;
    this.code = options.code ?? null;
    this.details = options.details;
    Object.setPrototypeOf(this, new.target.prototype);
  }
}

export function isFetchJsonHttpError(error: unknown): error is FetchJsonHttpError {
  return error instanceof FetchJsonHttpError
    || (
      error instanceof Error
      && typeof (error as Error & { status?: unknown }).status === "number"
      && (error as Error & { code?: unknown }).code !== undefined
    );
}

export function resetControlTokenForTests() {
  controlFlights.clear();
}

/** Fixed fixture for non-transport tests, including tests that advance the clock.
 * Expiry tests must bootstrap via fetch so they exercise the real timing. */
export function seedControlTokenForTests(token = "test-control-token") {
  controlFlights.set(
    controlTokenCacheKey(""),
    { promise: Promise.resolve({ header: CONTROL_TOKEN_HEADER_FALLBACK, token }) },
  );
}

export function clearControlToken(origin?: string) {
  if (origin === undefined) {
    controlFlights.clear();
    return;
  }
  controlFlights.delete(controlTokenCacheKey(normalizeControlOrigin(origin)));
}

export function setFetchJsonFailureReporter(reporter: ((report: FetchJsonFailureReport) => void) | null) {
  fetchJsonFailureReporter = reporter;
}

export function isFetchAbortError(error: unknown): boolean {
  return (
    error instanceof Error
    && (error.name === "AbortError" || /abort|aborted/i.test(error.message))
  );
}

/** Wait locally; a caller leaving must never abort a shared bootstrap flight. */
function waitForSignal<T>(pending: Promise<T>, signal?: AbortSignal | null): Promise<T> {
  if (!signal) return pending;
  if (signal.aborted) {
    // pending may already have rejected before we saw the cancelled caller.
    void pending.catch(() => {});
    return Promise.reject(signal.reason ?? new DOMException("Aborted", "AbortError"));
  }
  return new Promise<T>((resolve, reject) => {
    const abort = () => reject(signal.reason ?? new DOMException("Aborted", "AbortError"));
    signal.addEventListener("abort", abort, { once: true });
    pending.then(resolve, reject).finally(() => signal.removeEventListener("abort", abort));
  });
}

export async function getControlToken(origin = "", signal?: AbortSignal | null): Promise<{ header: string; token: string }> {
  if (signal?.aborted) throw signal.reason ?? new DOMException("Aborted", "AbortError");
  const controlOrigin = normalizeControlOrigin(origin);
  const cacheKey = controlTokenCacheKey(controlOrigin);
  const cached = controlFlights.get(cacheKey);
  if (cached?.readyAt !== undefined) {
    const age = Date.now() - cached.readyAt;
    if (age < 0 || age >= CONTROL_BURST_MS) controlFlights.delete(cacheKey);
  }
  if (!controlFlights.has(cacheKey)) {
    const endpoint = controlOrigin ? `${controlOrigin}${CONTROL_TOKEN_ENDPOINT}` : CONTROL_TOKEN_ENDPOINT;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(createTimeoutAbortReason(CONTROL_TOKEN_TIMEOUT_MS)), CONTROL_TOKEN_TIMEOUT_MS);
    const tokenRequest = fetch(endpoint, {
      cache: "no-store",
      headers: { Accept: "application/json" },
      credentials: controlOrigin ? "include" : "same-origin",
      signal: controller.signal,
    })
      .then(async (response) => {
        if (!response.ok) {
          throw new Error(`Control token request failed: ${response.status}`);
        }
        const payload = (await response.json()) as { header?: string; controlToken?: string };
        const token = String(payload.controlToken ?? "").trim();
        if (!token) {
          throw new Error("Control token response was empty");
        }
        return {
          header: String(payload.header ?? CONTROL_TOKEN_HEADER_FALLBACK).trim() || CONTROL_TOKEN_HEADER_FALLBACK,
          token,
        };
      });
    const tokenPromise: ControlFlight["promise"] = waitForSignal(tokenRequest, controller.signal)
      .then(control => {
        const flight = controlFlights.get(cacheKey);
        if (flight?.promise === tokenPromise) flight.readyAt = Date.now();
        return control;
      })
      .catch((error) => {
        // A cleared/replaced flight may still fail late. It owns only its slot.
        if (controlFlights.get(cacheKey)?.promise === tokenPromise) controlFlights.delete(cacheKey);
        throw error;
      })
      .finally(() => clearTimeout(timeout));
    controlFlights.set(cacheKey, { promise: tokenPromise });
  }
  return waitForSignal(controlFlights.get(cacheKey)!.promise, signal);
}

function normalizeControlOrigin(origin: string): string {
  const raw = String(origin || "").trim();
  if (!raw) {
    return "";
  }
  try {
    return new URL(raw).origin;
  } catch {
    return "";
  }
}

function controlTokenCacheKey(origin: string): string {
  return origin || "same-origin";
}

function localApiOriginForControl(input: string): string {
  if (typeof window === "undefined") {
    return "";
  }
  try {
    const url = new URL(input, window.location.origin);
    if (!url.pathname.startsWith("/api/") || url.origin === window.location.origin) {
      return "";
    }
    if (url.protocol !== "http:" && url.protocol !== "https:") {
      return "";
    }
    if (!isLoopbackHost(url.hostname)) {
      return "";
    }
    return url.origin;
  } catch {
    return "";
  }
}

function isLoopbackHost(hostname: string): boolean {
  const host = String(hostname || "").trim().toLowerCase();
  return host === "localhost" || host === "127.0.0.1" || host === "::1";
}

function controlOriginForRequest(input: string): string | null {
  // The backend now requires the control token on every guarded /api
  // request, GET included, so attach it regardless of method.
  if (input.startsWith("/api/")) {
    return "";
  }
  const controlOrigin = localApiOriginForControl(input);
  return controlOrigin ? controlOrigin : null;
}

function apiEndpointForTelemetry(input: string): string {
  if (input.startsWith("/api/")) {
    return input;
  }
  if (typeof window === "undefined") {
    return "";
  }
  try {
    const url = new URL(input, window.location.origin);
    if (url.origin !== window.location.origin || !url.pathname.startsWith("/api/")) {
      return "";
    }
    return `${url.pathname}${url.search}${url.hash}`;
  } catch {
    return "";
  }
}

function reportFetchJsonFailure(input: string, report: Omit<FetchJsonFailureReport, "endpoint">) {
  const endpoint = apiEndpointForTelemetry(input);
  if (!endpoint || !fetchJsonFailureReporter) {
    return;
  }
  try {
    fetchJsonFailureReporter({
      endpoint,
      ...report,
    });
  } catch {
    // Telemetry must not affect the request path.
  }
}

export async function fetchWithControl(input: string, init?: RequestInit): Promise<Response> {
  const method = String(init?.method ?? "GET").toUpperCase();
  const headers = new Headers(init?.headers ?? {});
  headers.set("Accept", headers.get("Accept") ?? "application/json");
  const controlOrigin = controlOriginForRequest(input);
  let controlHeaderName: string | null = null;
  let usedControlFlight: ControlFlight | undefined;
  const readControl = async () => {
    const result = getControlToken(controlOrigin!, init?.signal);
    usedControlFlight = controlFlights.get(controlTokenCacheKey(normalizeControlOrigin(controlOrigin!)));
    return result;
  };
  const clearUsedControl = () => {
    const key = controlTokenCacheKey(normalizeControlOrigin(controlOrigin!));
    if (controlFlights.get(key) === usedControlFlight) clearControlToken(controlOrigin!);
  };
  if (controlOrigin !== null) {
    const control = await readControl();
    controlHeaderName = control.header;
    headers.set(control.header, control.token);
  }
  const clientOperationId = currentClientOperationId();
  if (clientOperationId) {
    headers.set(CLIENT_OPERATION_ID_HEADER, clientOperationId);
  }

  const performFetch = async (): Promise<Response> => {
    try {
      return await fetch(input, {
        ...init,
        headers,
        credentials: init?.credentials ?? (controlOrigin ? "include" : "same-origin"),
      });
    } catch (error) {
      if (!isFetchAbortError(error)) {
        // A disconnect may be the first sign of a restart. Invalidate only
        // this flight and leave the failed request (including writes) alone.
        if (controlOrigin !== null && !init?.signal?.aborted) clearUsedControl();
        const message = error instanceof Error ? error.message : String(error);
        reportFetchJsonFailure(input, {
          method,
          status: null,
          message: message || "Network request failed",
          failureKind: "network",
        });
      }
      throw error;
    }
  };

  let response = await performFetch();
  let parsedFailureDetails: FailureDetails | null = null;

  if (!response.ok && response.status === 403 && controlOrigin !== null) {
    parsedFailureDetails = await readFailureDetails(response);
    if (parsedFailureDetails.message === INVALID_CONTROL_TOKEN_DETAIL) {
      clearUsedControl();
      const refreshedControl = await readControl();
      if (controlHeaderName) {
        headers.delete(controlHeaderName);
      }
      controlHeaderName = refreshedControl.header;
      headers.set(refreshedControl.header, refreshedControl.token);
      response = await performFetch();
      parsedFailureDetails = null;
    }
  }

  if (!response.ok) {
    const details = parsedFailureDetails ?? await readFailureDetails(response);
    const message = details.message;
    if (
      response.status === 403
      && controlOrigin !== null
      && message === INVALID_CONTROL_TOKEN_DETAIL
    ) {
      // The bounded retry has already been used. Leave the next user action
      // able to bootstrap again without turning this request into a loop.
      clearUsedControl();
    }
    reportFetchJsonFailure(input, {
      method,
      status: response.status,
      message: message || `Request failed: ${response.status}`,
      failureKind: "http",
    });
    throw new FetchJsonHttpError(
      message || `Request failed: ${response.status}`,
      {
        status: response.status,
        code: details.code,
        details: details.payload,
      },
    );
  }

  return response;
}

export async function fetchJson<T>(input: string, init?: RequestInit): Promise<T> {
  const response = await fetchWithControl(input, init);
  return (await response.json()) as T;
}

/**
 * Bounded waits for the shell heartbeat probes. A hung backend (accepts the
 * connection, never answers) must degrade the top-bar status instead of
 * keeping the query pending forever. Opt-in per call site — fetchJson keeps
 * no global default timeout so unrelated callers stay unchanged.
 */
export const BACKEND_HEALTH_TIMEOUT_MS = 8_000;
export const RUNTIME_SUMMARY_TIMEOUT_MS = 10_000;

/**
 * fetchJson with a hard timeout, composed manually with the caller-provided
 * signal (AbortSignal.any is not guaranteed in the Electron Chromium builds
 * this shell runs on, so an AbortController fan-in is used instead).
 * A timeout abort rejects like any other fetch failure; react-query callers
 * observe it as a request error.
 */
export async function fetchJsonWithTimeout<T>(
  input: string,
  init: RequestInit & { timeoutMs: number },
): Promise<T> {
  const { timeoutMs, ...restInit } = init;
  if (restInit.signal?.aborted) throw restInit.signal.reason ?? new DOMException("Aborted", "AbortError");
  const controller = new AbortController();
  const externalSignal = restInit.signal ?? null;
  const abortFromExternal = () => controller.abort(externalSignal?.reason);
  if (externalSignal) {
    if (externalSignal.aborted) {
      abortFromExternal();
    } else {
      externalSignal.addEventListener("abort", abortFromExternal);
    }
  }
  const timeoutHandle = setTimeout(
    () => controller.abort(createTimeoutAbortReason(timeoutMs)),
    timeoutMs,
  );
  try {
    return await waitForSignal(fetchJson<T>(input, { ...restInit, signal: controller.signal }), controller.signal);
  } finally {
    clearTimeout(timeoutHandle);
    if (externalSignal) {
      externalSignal.removeEventListener("abort", abortFromExternal);
    }
  }
}

function createTimeoutAbortReason(timeoutMs: number): unknown {
  try {
    return new DOMException(`Request timed out after ${timeoutMs}ms`, "TimeoutError");
  } catch {
    return new Error(`Request timed out after ${timeoutMs}ms`);
  }
}

type FailureDetails = {
  message: string;
  code: string | null;
  payload: unknown;
};

export type UiLanguage = "zh" | "en";

/**
 * Best-effort UI language for transport-layer messages. The workbench writes
 * `zh-CN`/`en` onto `documentElement.lang`; outside a document (tests, SSR)
 * the product default (Chinese) wins.
 */
export function detectUiLanguage(): UiLanguage {
  if (typeof document === "undefined") return "zh";
  const lang = String(document.documentElement?.lang ?? "").trim().toLowerCase();
  return lang.startsWith("en") ? "en" : "zh";
}

/**
 * Human-readable copy for the structured problem codes the workflow routes
 * return inside an object `detail` (see
 * `core/web/routes/team_workflows/_errors.py` and the hypothesis-first
 * command route). Mirrors the labels established by the node inspector's
 * command-rejection parsing; unknown codes surface verbatim.
 */
const STRUCTURED_CODE_LABELS: Record<string, { zh: string; en: string }> = {
  command_forbidden: {
    zh: "当前身份无权执行此操作",
    en: "You are not allowed to perform this action",
  },
  node_not_ready: {
    zh: "节点尚未就绪",
    en: "The node is not ready yet",
  },
  command_not_allowed: {
    zh: "当前状态不允许该操作",
    en: "The current state does not allow this action",
  },
  run_version_conflict: {
    zh: "正式运行状态已变化，请刷新后重试",
    en: "The formal run moved on; refresh and retry",
  },
};

/** One readiness/decision blocker entry; mirrors the node inspector reader. */
function structuredBlockerLabel(blocker: unknown): string {
  if (typeof blocker === "string") return blocker.trim();
  if (!blocker || typeof blocker !== "object" || Array.isArray(blocker)) return "";
  const record = blocker as Record<string, unknown>;
  const text = (value: unknown) => (typeof value === "string" ? value.trim() : "");
  const title = text(record.title) || text(record.label) || text(record.code);
  const detail = text(record.detail) || text(record.message);
  if (title && detail && title !== detail) return `${title}：${detail}`;
  return title || detail;
}

/** Bounded raw-JSON fallback for `detail` objects nothing could unpack. */
function compactDetailJson(detail: unknown): string {
  try {
    const serialized = JSON.stringify({ detail });
    const limit = 240;
    return serialized.length > limit ? `${serialized.slice(0, limit)}…` : serialized;
  } catch {
    return "";
  }
}

/**
 * Turn a structured `detail` object into a readable sentence: prefer the
 * server-authored message, list readiness blockers, and map known problem
 * codes to plain language. Returns "" when nothing human-readable exists.
 */
function describeStructuredDetail(detail: unknown, lang: UiLanguage): string {
  if (!detail || typeof detail !== "object" || Array.isArray(detail)) return "";
  const record = detail as Record<string, unknown>;
  const text = (value: unknown) => (typeof value === "string" ? value.trim() : "");
  const code = text(record.code);
  const message = text(record.message) || text(record.error);
  const blockerTexts = (Array.isArray(record.blockers) ? record.blockers : [])
    .map(structuredBlockerLabel)
    .filter(Boolean);
  const blockerSuffix = blockerTexts.length
    ? (lang === "zh"
      ? `（阻塞项：${blockerTexts.join("；")}）`
      : ` (blocked by: ${blockerTexts.join("; ")})`)
    : "";
  if (message) return `${message}${blockerSuffix}`;
  const knownLabel = code ? STRUCTURED_CODE_LABELS[code]?.[lang] : undefined;
  if (knownLabel) return `${knownLabel}${blockerSuffix}`;
  if (code) return `${code}${blockerSuffix}`;
  if (blockerTexts.length) {
    return lang === "zh"
      ? `阻塞项：${blockerTexts.join("；")}`
      : `Blocked by: ${blockerTexts.join("; ")}`;
  }
  return "";
}

async function readFailureDetails(response: Response): Promise<FailureDetails> {
  const contentType = response.headers.get("content-type") ?? "";
  let message = "";
  let code: string | null = null;
  let payload: unknown;
  let attemptedJsonRead = false;
  if (contentType.includes("application/json")) {
    attemptedJsonRead = true;
    try {
      payload = await response.json();
      const body = payload as { detail?: unknown; message?: unknown; code?: unknown };
      if (typeof body.detail === "string") {
        message = body.detail;
        code = typeof body.code === "string" ? body.code : null;
      } else if (body.detail && typeof body.detail === "object") {
        const detail = body.detail as { code?: unknown };
        code = typeof detail.code === "string" ? detail.code : null;
        message = describeStructuredDetail(body.detail, detectUiLanguage())
          || compactDetailJson(body.detail);
      } else if (typeof body.message === "string") {
        message = body.message;
        code = typeof body.code === "string" ? body.code : null;
      }
    } catch {
      message = "";
      payload = undefined;
    }
  }
  if (!message && !attemptedJsonRead) {
    message = await response.text();
  }
  if (!code) {
    code = response.headers.get("x-vibelution-error-code");
  }
  return { message, code, payload };
}
