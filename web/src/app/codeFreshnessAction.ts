import type { BackendHealth, CodeFreshness, CodeFreshnessRequiredAction } from "../api/types";

/**
 * Layered page freshness decision.
 *
 * One pure function turns the code-freshness payload, the health payload, and
 * the release this page actually loaded into the minimal action the user has
 * to take: nothing, reload the page, restart the backend, or replace the
 * desktop shell. Consumers (update banner, topbar entry, version badge) all
 * follow this single verdict so they cannot disagree.
 */

export type PageFreshnessAction = {
  /** Minimal action for this page, per shell > backend > frontend priority. */
  action: CodeFreshnessRequiredAction;
  /**
   * reload_page only: the backend has not moved its serving release to the
   * active one yet, so a button must switch first; otherwise a plain reload
   * of this page is enough.
   */
  needsSwitchFirst?: boolean;
  /**
   * reload_page only: the backend already serves a different release than the
   * one this document was loaded from (a switch happened elsewhere), so the
   * reload notice fires even though requiredAction is "none".
   */
  reloadedFromSwitch?: boolean;
};

const NO_ACTION: PageFreshnessAction = { action: "none" };

function normalized(value: string | undefined | null): string {
  return String(value ?? "").trim();
}

/**
 * Identity of the document this page was loaded from: the injected release
 * meta. Empty on shells without the meta (old backend or cached document);
 * callers then fall back to the first health servingRelease.
 */
export function readLoadedReleaseId(doc: Document | null | undefined = typeof document === "undefined" ? null : document): string {
  if (!doc) return "";
  try {
    return normalized(doc.querySelector<HTMLMetaElement>('meta[name="vibelution-release"]')?.content);
  } catch {
    return "";
  }
}

/** Legacy verdicts keep their historical meaning when layers are absent. */
function actionFromVerdict(verdict: string | undefined | null): PageFreshnessAction {
  if (verdict === "backend_behind" || verdict === "frontend_behind" || verdict === "backend_and_frontend_behind") {
    return { action: "restart_backend" };
  }
  return NO_ACTION;
}

export function resolvePageFreshnessAction({
  freshness,
  health,
  loadedRelease,
}: {
  freshness: CodeFreshness | undefined | null;
  health: BackendHealth | undefined | null;
  /** Release id this document was loaded from (meta or first-health fallback). */
  loadedRelease?: string | undefined | null;
}): PageFreshnessAction {
  const layers = freshness?.layers;
  // Older backend: no layered payload at all — keep the pre-layer behavior.
  if (!layers) {
    return actionFromVerdict(freshness?.verdict);
  }

  const requiredAction = freshness?.requiredAction ?? "none";
  if (requiredAction === "replace_shell") {
    return { action: "replace_shell" };
  }
  if (requiredAction === "restart_backend") {
    return { action: "restart_backend" };
  }
  if (requiredAction === "reload_page") {
    const servingRelease = normalized(health?.servingRelease);
    const activeRelease = normalized(health?.activeRelease);
    // The reload action exists only while the backend can safely switch; if it
    // has not switched yet, the button must switch first and then reload.
    const needsSwitchFirst = Boolean(servingRelease && activeRelease && servingRelease !== activeRelease);
    return { action: "reload_page", needsSwitchFirst, reloadedFromSwitch: false };
  }
  // "reload_assistant_host" and "none" need nothing from THIS page: only the
  // resident assistant host is stale, and the workbench topbar owns that
  // reload button. The document-level stale-release check below still applies
  // so a switched-elsewhere document still asks for its plain reload.

  // Nothing is required by the layers, but the backend may already serve a
  // newer frontend than the one this tab was loaded from (a switch ran while
  // this page stayed open): a plain reload is the whole remaining action.
  const servingRelease = normalized(health?.servingRelease);
  const pageRelease = normalized(loadedRelease);
  if (servingRelease && pageRelease && servingRelease !== pageRelease) {
    return { action: "reload_page", needsSwitchFirst: false, reloadedFromSwitch: true };
  }
  return NO_ACTION;
}
