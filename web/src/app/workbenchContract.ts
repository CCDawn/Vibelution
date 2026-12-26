import { ConfigSummary } from "../api/types";

export type WorkbenchDomain = "chat" | "evolution";
export type WorkbenchMode = "chat" | "self_evolution" | "supervised_evolution";

// Legacy modes still control execution, but their standalone pages have retired.
export function resolveWorkbenchHomePath(
  summary?: Pick<ConfigSummary, "defaultRoute" | "defaultMode" | "modeAvailability" | "domainAvailability"> | null,
): string {
  const route = summary?.defaultRoute || "/chat";
  if (!["/evolution", "/self-evolution", "/supervised-evolution", "/chat"].includes(route)) return route;
  return isWorkbenchModeEnabled(summary, "chat") ? "/chat" : "/config";
}

export function isWorkbenchDomainEnabled(
  summary: Pick<ConfigSummary, "domainAvailability"> | null | undefined,
  domain: WorkbenchDomain,
): boolean {
  const value = summary?.domainAvailability?.[domain];
  return typeof value === "boolean" ? value : true;
}

export function isWorkbenchModeEnabled(
  summary: Pick<ConfigSummary, "modeAvailability" | "domainAvailability"> | null | undefined,
  mode: WorkbenchMode,
): boolean {
  if (mode === "chat") {
    const chatEnabled = summary?.modeAvailability?.chat;
    return isWorkbenchDomainEnabled(summary, "chat") && (typeof chatEnabled === "boolean" ? chatEnabled : true);
  }

  const evolutionEnabled = isWorkbenchDomainEnabled(summary, "evolution");
  const modeEnabled = summary?.modeAvailability?.[mode];
  return evolutionEnabled && (typeof modeEnabled === "boolean" ? modeEnabled : true);
}
