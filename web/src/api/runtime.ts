import { fetchJson } from "./client";
import type { CodeFreshness, FrontendSwitchResponse, RuntimeSummary } from "./types";

export function fetchRuntimeSummary(init?: { signal?: AbortSignal }): Promise<RuntimeSummary> {
  return fetchJson<RuntimeSummary>("/api/runtime/summary", { signal: init?.signal });
}

export function fetchCodeFreshness(init?: { signal?: AbortSignal }): Promise<CodeFreshness> {
  return fetchJson<CodeFreshness>("/api/runtime/code-freshness", { signal: init?.signal });
}

/**
 * Hot frontend release switch: move the serving release to the active one.
 * `restart_required` means a safety check rejected the switch; the only safe
 * action left is a backend restart.
 */
export function switchFrontendToActiveRelease(): Promise<FrontendSwitchResponse> {
  return fetchJson<FrontendSwitchResponse>("/api/runtime/frontend/switch", { method: "POST" });
}
