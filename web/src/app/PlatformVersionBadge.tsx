import { useQuery } from "@tanstack/react-query";

import { fetchJson } from "../api/client";
import type { BackendHealth, CodeFreshnessRequiredAction } from "../api/types";
import { describeServingBuild } from "./servingBuildLabel";
import { platformVersionBadgeStyles as styles } from "./PlatformVersionBadge.styles";

type PlatformVersionSnapshot = {
  currentVersion?: string;
  build?: number;
  progress?: { patchInMinor?: number };
  cadence?: { patchPerMinor?: number };
  unreleasedPending?: boolean;
};

type PlatformVersionBadgeProps = {
  /** Shell health poll; the badge never fetches health on its own. */
  health?: BackendHealth;
  lang?: string;
  /**
   * Layered freshness decision for this page. When provided it is the single
   * authority for the restart/refresh marker: restart only for
   * restart_backend/replace_shell, refresh for reload_page, nothing for none.
   */
  freshnessAction?: CodeFreshnessRequiredAction;
};

/**
 * The top bar states what this page is running, not only which version exists.
 *
 * "I restarted and nothing changed" and "the fix was never in this build" look
 * identical when the only visible signal is a version number, so the pinned
 * release, the backend start clock, and a restart/fallback marker are shown
 * next to it.
 */
export function PlatformVersionBadge({ health, lang = "zh", freshnessAction }: PlatformVersionBadgeProps = {}) {
  const { data } = useQuery({
    queryKey: ["platform-version-badge"],
    // The badge must not wake optional routers before the first transcript.
    enabled: Boolean(health) && health?.routesReady !== false,
    queryFn: () => fetchJson<PlatformVersionSnapshot>("/api/platform-version"),
    staleTime: 30_000,
    refetchInterval: 60_000,
    retry: false,
  });

  const version = data?.currentVersion?.trim();
  if (!version) return null;

  const build = data?.build ?? 0;
  const patch = data?.progress?.patchInMinor ?? 0;
  const perMinor = data?.cadence?.patchPerMinor ?? 5;
  const serving = describeServingBuild(health, lang);
  const en = lang === "en";
  // The layered decision outranks the raw releaseStale flag: a pending
  // frontend-only switch reads as "refresh", and "none" must stay silent even
  // when the health payload still reports a stale pointer.
  const layeredRestart = freshnessAction === "restart_backend" || freshnessAction === "replace_shell";
  const layeredRefresh = freshnessAction === "reload_page";
  const showRestart = freshnessAction === undefined ? serving.warning === "restart" : layeredRestart;
  const showRefresh = freshnessAction !== undefined && layeredRefresh;
  // Legacy-tree fallback is serving-source information, independent of the
  // freshness decision, so it keeps its own marker.
  const showFallback = freshnessAction === undefined
    ? serving.warning === "fallback"
    : serving.source === "legacy-dist";

  return (
    <span
      className={styles.wrapper}
      title={[`v${version} · build ${build}`, serving.title].filter(Boolean).join(" · ")}
      data-serving-source={serving.source || "unknown"}
      data-serving-stale={showRestart ? "1" : "0"}
    >
      <span className={styles.version}>v{version}</span>
      <span className={styles.progress}>{patch}/{perMinor}</span>
      {serving.release ? (
        <span className={styles.serving} data-serving-release={serving.release}>
          {serving.release}
        </span>
      ) : null}
      {serving.startedAt ? <span className={styles.clock}>{serving.startedAt}</span> : null}
      {showRestart || showRefresh || showFallback ? (
        <span className={styles.warning} role="status" data-badge-action={showRestart ? "restart" : showRefresh ? "refresh" : "fallback"}>
          {showRestart
            ? (en ? "restart" : "待重启")
            : showRefresh
              ? (en ? "refresh" : "待刷新")
              : (en ? "legacy" : "旧产物")}
        </span>
      ) : null}
    </span>
  );
}
