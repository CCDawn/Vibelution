import { useQuery } from "@tanstack/react-query";

import { VButton, VPopover } from "../components/vui";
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
 * The workbench evolution ledger, the running frontend build and the Launcher
 * desktop version are kept distinct. "I restarted and nothing changed" and
 * "the fix was never in this build" look identical when the only visible
 * signal is one ambiguous number.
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

  const detail = [
    (en ? "Workbench change history" : "工作台变更记录") + " v" + version,
    en ? "ledger build " + build : "记录序号 " + build,
    serving.title,
  ].filter(Boolean).join(" · ");
  const label = en ? "Local version details" : "本地版本详情";
  return (
    <VPopover align="end" side="bottom" sideOffset={6} aria-label={label}
      trigger={<VButton variant="ghost" contentLayout="plain" aria-label={label + " v" + version}
        className={styles.wrapper} title={detail} data-serving-source={serving.source || "unknown"}
        data-serving-stale={showRestart ? "1" : "0"} data-version-kind="workbench-evolution-ledger">
      <span className={styles.version}>{en ? "Local" : "本地"} v{version}</span>
      {showRestart || showRefresh || showFallback ? (
        <span className={styles.warning} role="status" data-badge-action={showRestart ? "restart" : showRefresh ? "refresh" : "fallback"}>
          {showRestart
            ? (en ? "restart" : "待重启")
            : showRefresh
              ? (en ? "refresh" : "待刷新")
              : (en ? "legacy" : "旧产物")}
        </span>
      ) : null}
    </VButton>}>
      <div className={styles.detail}>
        <strong>{en ? "Workbench change history" : "工作台变更记录"} · v{version}</strong>
        <span>{en ? "Record number" : "记录序号"} {build} · {en ? "Patch progress" : "小版本进度"} {patch}/{perMinor}</span>
        {serving.release ? <span data-serving-release={serving.release} data-version-kind="running-frontend-build">{en ? "Running frontend build" : "运行中的前端构建"} {serving.release}</span> : null}
        {serving.startedAt ? <span>{en ? "Started" : "启动时间"} {serving.startedAt}</span> : null}
        <span data-version-kind="launcher-desktop-version">{en ? "Find the desktop app version in Launcher under Updates." : "在启动器的「版本更新」查看桌面应用版本。"}</span>
      </div>
    </VPopover>
  );
}
