import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { VButton, VPopover } from "../components/vui";
import { fetchJson } from "../api/client";
import type { BackendHealth, CodeFreshnessRequiredAction } from "../api/types";
import { describeServingBuild, formatVersion, sameVersion, trimVersion } from "./servingBuildLabel";
import { platformVersionBadgeStyles as styles } from "./PlatformVersionBadge.styles";

type PlatformVersionSnapshot = {
  currentVersion?: string;
  fileVersion?: string;
  fileBehind?: boolean;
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
 * The top bar names the version this backend process actually runs.
 *
 * The workbench evolution ledger (`/api/platform-version`), the pinned
 * running frontend build and the Launcher desktop version stay distinct.
 * An older backend that does not report `runningVersion` never promotes the
 * ledger value into the running-version label.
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

  const en = lang === "en";
  const data = query.data;
  const runningVersion = trimVersion(health?.runningVersion);
  const hasRunningVersion = Boolean(runningVersion);
  const runningState = hasRunningVersion ? "reported" : "unreported";
  const runningLabel = hasRunningVersion
    ? (en ? "Running " : "运行 ") + formatVersion(runningVersion)
    : (en ? "Running version unknown" : "运行版本未知");
  const version = trimVersion(data?.currentVersion);
  const hasVersion = Boolean(version);
  const fileVersion = trimVersion(data?.fileVersion);
  const fileRelation = fileVersion
    ? hasRunningVersion
      ? sameVersion(fileVersion, runningVersion) ? "match" : "differ"
      : "unknown-running"
    : "unreported";
  const fileRelationLabel = fileRelation === "match"
    ? (en ? "matches running version" : "与运行版本一致")
    : fileRelation === "differ"
      ? (en ? "differs from running version" : "与运行版本不一致")
      : fileRelation === "unknown-running"
        ? (en ? "running version unknown, comparison unavailable" : "运行版本未知，无法比较")
        : (en ? "not reported" : "未报告");
  const build = data?.build ?? 0;
  const patch = data?.progress?.patchInMinor ?? 0;
  const perMinor = data?.cadence?.patchPerMinor ?? 5;
  const serving = describeServingBuild(health, lang);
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
      ? "The version record could not refresh. Showing the last read values, which may be stale."
      : "版本记录未能刷新，以下为最近一次读取的数据，可能已过期。")
    : (en
      ? "The version record is currently unavailable. Check again to read it."
      : "版本记录暂时无法读取，请重新检测。");
  const loading = !hasVersion && !snapshotStale;
  const recordNotice = hasVersion
    ? (en ? "Workbench recorded version " : "工作台记录版本 ") + formatVersion(version)
    : (snapshotStale ? staleNotice : (en ? "Reading the version record" : "正在读取版本记录"));
  const detail = [
    runningLabel,
    recordNotice,
    hasVersion ? (en ? "ledger build " + build : "记录序号 " + build) : "",
    serving.title,
  ].filter(Boolean).join(" · ");
  const label = en ? "Running version details" : "运行版本详情";
  const ledgerStateText = hasVersion
    ? (snapshotStale ? (en ? ", version record recheck" : "，版本记录待重查") : "")
    : snapshotStale
      ? (en ? ", version record unavailable" : "，版本记录不可用")
      : (en ? ", version record loading" : "，版本记录读取中");
  const accessibleLabel = hasRunningVersion
    ? label + " " + formatVersion(runningVersion) + ledgerStateText
    : (en ? "Running version details, running version unknown" : "运行版本详情，运行版本未知") + ledgerStateText;
  const versionLabel = runningLabel;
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
        data-serving-stale={showRestart ? "1" : "0"} data-version-kind="running-version"
        data-running-state={runningState} data-running-version={runningVersion}
        data-ledger-state={versionState} data-version-state={versionState}>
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
        <strong>
          {hasRunningVersion
            ? (en ? "Running version" : "运行版本") + " · " + formatVersion(runningVersion)
            : (en ? "Running version unknown" : "运行版本未知")}
        </strong>
        {!hasRunningVersion ? (
          <span data-version-notice="running-version-unreported">
            {en
              ? "This backend did not report its running version."
              : "后端未报告当前运行版本。"}
          </span>
        ) : null}
        {hasVersion ? <details>
          <summary className="cursor-pointer">{en ? "Change history details" : "变更记录详情"}</summary>
          <span className="block" data-version-kind="workbench-record-version" data-record-version={version}>
            {en ? "Workbench recorded version" : "工作台记录版本"} · {formatVersion(version)}
          </span>
          <span>{en ? "Record number" : "记录序号"} {build} · {en ? "Patch progress" : "小版本进度"} {patch}/{perMinor}</span>
        </details> : (
          <span data-version-notice={snapshotStale ? "unavailable" : "loading"}>
            {snapshotStale ? staleNotice : (en ? "Reading the version record…" : "正在读取版本记录…")}
          </span>
        )}
        {fileVersion ? (
          <span data-version-kind="version-file" data-version-relation={fileRelation} data-file-version={fileVersion}>
            {en ? "Version file" : "版本文件"} {formatVersion(fileVersion)} · {fileRelationLabel}
            {data?.fileBehind ? (en ? " · differs from workbench record" : " · 与工作台记录版本不同步") : ""}
          </span>
        ) : null}
        {serving.release ? <span data-serving-release={serving.release} data-version-kind="running-frontend-build">{en ? "Running frontend build" : "运行中的前端构建"} {serving.release}</span> : null}
        {serving.startedAt ? <span>{en ? "Started" : "启动时间"} {serving.startedAt}</span> : null}
        {hasVersion && snapshotStale ? <span className={styles.warning} role="status" data-version-notice="stale">{staleNotice}</span> : null}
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
