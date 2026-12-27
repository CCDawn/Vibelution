import type { BackendHealth } from "../api/types";
import { readConfigDraftPresence } from "../routes/configDraftPresence";
import { readLoadedReleaseId } from "./codeFreshnessAction";
import { allowNextWorkbenchWindowUnload, clearPendingWorkbenchWindowCloseIntent } from "./projectCloseGuard";

const PROBE_INTERVAL_MS = 30_000;
const RELOAD_GUARD_KEY = "vibelution:frontend-build-reload";
const MAX_RELOADS_PER_HOUR = 3;

function reloadBudgetAvailable(): boolean {
  try {
    const raw = window.sessionStorage.getItem(RELOAD_GUARD_KEY);
    const now = Date.now();
    const stamps = raw ? (JSON.parse(raw) as number[]) : [];
    const recent = stamps.filter((stamp) => now - stamp < 60 * 60 * 1000);
    if (recent.length >= MAX_RELOADS_PER_HOUR) return false;
    recent.push(now);
    window.sessionStorage.setItem(RELOAD_GUARD_KEY, JSON.stringify(recent));
    return true;
  } catch {
    return true;
  }
}

function hasUnsavedWork(): boolean {
  // Session text is persisted on pagehide. Local files and config editors
  // can still hold state that cannot be reconstructed in a fresh document.
  return Boolean(document.querySelector("[data-reload-blocked]"))
    || (/^\/config(?:\/|$)/.test(window.location.pathname) && readConfigDraftPresence());
}

let reloading = false;

function reloadDocument() {
  if (reloading || hasUnsavedWork() || !reloadBudgetAvailable()) return;
  reloading = true;
  // Without this pass, beforeunload + pagehide can send a stop for the
  // backend that just came up. Do not consume the user's close action.
  clearPendingWorkbenchWindowCloseIntent();
  allowNextWorkbenchWindowUnload();
  window.location.reload();
}

/** Only a release actually served by a ready process can replace this tab.
 * The on-disk active pointer may advance while the old process is working. */
export function followServingRelease(health: BackendHealth | undefined, loadedRelease: string) {
  const serving = health?.servingRelease?.trim();
  if (health?.status !== "ok" || health.routesReady !== true || health.shellReady === false || !serving) return;
  if (loadedRelease && loadedRelease !== "fallback" && serving !== loadedRelease) reloadDocument();
}

export function startFrontendBuildProbe(): void {
  if (typeof window === "undefined") return;
  const loaded = readLoadedReleaseId();
  let bootEtag: string | null = null;
  let probing = false;
  // AppShell forwards its regular health poll. This is also the fallback for
  // suspended tabs and for launcher/assistant routes without that poll.
  async function probeOnce() {
    if (probing || reloading) return;
    probing = true;
    try {
      if (loaded && loaded !== "fallback") {
        const response = await fetch("/api/health", { cache: "no-store", signal: AbortSignal.timeout(8000) });
        if (response.ok) followServingRelease(await response.json(), loaded);
        return;
      }
      // Older and unpackaged shells have no release stamp.
      const response = await fetch("/", { method: "HEAD", cache: "no-store", signal: AbortSignal.timeout(8000) });
      const etag = response.headers.get("etag");
      if (!response.ok || !etag) return;
      bootEtag ??= etag;
      if (etag === bootEtag) return;
      const healthResponse = await fetch("/api/health", { cache: "no-store", signal: AbortSignal.timeout(8000) });
      if (!healthResponse.ok) return;
      const health: BackendHealth = await healthResponse.json();
      if (health.status === "ok" && health.routesReady === true && health.shellReady !== false) reloadDocument();
    } catch {
      // The server can be offline between processes. Keep the current page.
    } finally {
      probing = false;
    }
  }

  if (!loaded || loaded === "fallback") void probeOnce();
  window.setInterval(probeOnce, PROBE_INTERVAL_MS);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") void probeOnce();
  });
  window.addEventListener("pageshow", (event) => { if (event.persisted) void probeOnce(); });
}
