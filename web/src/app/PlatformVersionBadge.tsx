import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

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
  const enabled = Boolean(health) && health?.routesReady !== false;
  const query = useQuery({
    // Shared with the full platform-version route so a live stream frame can
    // keep this entry available when the snapshot request alone fails.
    queryKey: ["platform-version"],
    enabled,
    queryFn: () => fetchJson<PlatformVersionSnapshot>("/api/platform-version"),
    staleTime: 30_000,
    refetchInterval: 60_000,
    retry: false,
  });
  const [snapshotStale, setSnapshotStale] = useState(false);
  const wasFetching = useRef(false);
  useEffect(() => {
    if (query.isFetching) {
      wasFetching.current = true;
      return;
    }
    if (wasFetching.current) {
      setSnapshotStale(query.isError || query.isRefetchError);
      wasFetching.current = false;
      return;
    }
    if (query.isError || query.isRefetchError) setSnapshotStale(true);
  }, [query.isError, query.isFetching, query.isRefetchError]);

  if (!enabled) return null;

  const data = query.data;
  const version = data?.currentVersion?.trim();
  const hasVersion = Boolean(version);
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

  const staleNotice = hasVersion
    ? (en
      ? "The version snapshot could not refresh. Showing the last read value, which may be stale."
      : "版本快照未能刷新，以下为最近一次读取的数据，可能已过期。")
    : (en
      ? "The local version snapshot is unavailable. Check again to read it."
      : "本地版本快照暂时无法读取，请重新检测。");
  const loading = !hasVersion && !snapshotStale;
  const detail = hasVersion
    ? [
        (en ? "Workbench change history" : "工作台变更记录") + " v" + version,
        en ? "ledger build " + build : "记录序号 " + build,
        serving.title,
      ].filter(Boolean).join(" · ")
    : (snapshotStale ? staleNotice : (en ? "Reading the local version snapshot" : "正在读取本地版本快照"));
  const label = en ? "Local version details" : "本地版本详情";
  const accessibleLabel = hasVersion
    ? label + " v" + version + (snapshotStale ? (en ? ", recheck" : "，待重查") : "")
    : (snapshotStale ? (en ? "Local version unavailable, recheck" : "本地版本不可用，重新检测") : (en ? "Local version details, loading" : "本地版本详情，读取中"));
  const versionLabel = hasVersion ? (en ? "Local" : "本地") + " v" + version : (en ? "Local version" : "本地版本");
  const versionState = hasVersion ? (snapshotStale ? "stale" : "ready") : snapshotStale ? "unavailable" : "loading";
  function recheck() {
    void query.refetch().then((result) => {
      if (result.isSuccess) setSnapshotStale(false);
    });
  }
  return (
    <VPopover align="end" side="bottom" sideOffset={6} aria-label={label}
      trigger={<VButton variant="ghost" contentLayout="plain" aria-label={accessibleLabel}
        className={styles.wrapper} title={detail} data-serving-source={serving.source || "unknown"}
        data-serving-stale={showRestart ? "1" : "0"} data-version-kind="workbench-evolution-ledger"
        data-version-state={versionState}>
      <span className={styles.version}>{versionLabel}</span>
      {showRestart || showRefresh || showFallback ? (
        <span className={styles.warning} role="status" data-badge-action={showRestart ? "restart" : showRefresh ? "refresh" : "fallback"}>
          {showRestart
            ? (en ? "restart" : "待重启")
            : showRefresh
              ? (en ? "refresh" : "待刷新")
              : (en ? "legacy" : "旧产物")}
        </span>
      ) : null}
      {snapshotStale ? (
        <span className={styles.warning} role="status" data-badge-action="recheck" data-version-notice="stale">
          {en ? "recheck" : "待重查"}
        </span>
      ) : null}
      {loading ? (
        <span className={styles.pending} role="status" data-badge-action="loading" data-version-notice="loading">
          {en ? "loading" : "读取中"}
        </span>
      ) : null}
    </VButton>}>
      <div className={styles.detail}>
        {hasVersion ? <>
          <strong>{en ? "Workbench change history" : "工作台变更记录"} · v{version}</strong>
          <span>{en ? "Record number" : "记录序号"} {build} · {en ? "Patch progress" : "小版本进度"} {patch}/{perMinor}</span>
          {serving.release ? <span data-serving-release={serving.release} data-version-kind="running-frontend-build">{en ? "Running frontend build" : "运行中的前端构建"} {serving.release}</span> : null}
          {serving.startedAt ? <span>{en ? "Started" : "启动时间"} {serving.startedAt}</span> : null}
        </> : <strong>{en ? "Local version" : "本地版本"}</strong>}
        {snapshotStale ? <span className={styles.warning} role="status" data-version-notice="stale">{staleNotice}</span> : null}
        {loading ? <span data-version-notice="loading">{en ? "Reading the local version snapshot…" : "正在读取本地版本快照…"}</span> : null}
        <span data-version-kind="launcher-desktop-version">{en ? "Find the desktop app version in Launcher under Updates." : "在启动器的「版本更新」查看桌面应用版本。"}</span>
        {!hasVersion || snapshotStale ? <div className={styles.detailActions}>
          <VButton variant="secondary" density="compact" isPending={query.isFetching} isDisabled={query.isFetching}
            onPress={recheck}>
            {query.isFetching ? (en ? "Checking" : "正在检测") : (en ? "Check again" : "重新检测")}
          </VButton>
        </div> : null}
      </div>
    </VPopover>
  );
}
