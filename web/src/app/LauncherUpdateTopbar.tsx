import { updateConsentKey, updateImpact } from "./launcherUpdateImpact";
import { useNowTick } from "./useNowTick";
import { useMutation, useMutationState, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { getLauncherFreshness, hasLauncherIpcBridge, restartLatestLauncher } from "../api/launcher";
import { queryKeys } from "../api/queryKeys";
import { VButton, VConfirmDialog } from "../components/vui";
import styles from "./LauncherUpdateTopbar.styles";
import { isLauncherBuildCurrent, isLauncherUpdateAvailable, LAUNCHER_UPDATE_MUTATION_KEY } from "./updateBanner";
import { refreshUpdateFreshness, UPDATE_FRESHNESS_INTERVAL_MS, UPDATE_FRESHNESS_QUERY_OPTIONS, useRetireLauncherUpdates, useUpdateFreshnessFocus } from "./updateFreshness";

export function LauncherUpdateTopbar({ lang, onDefer, onBack }: { lang: "zh" | "en"; onDefer?: () => void; onBack?: () => void }) {
  const zh = lang === "zh";
  const canRestart = hasLauncherIpcBridge();
  const [confirming, setConfirming] = useState(false);
  const updateLock = useRef(false);
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const [validating, setValidating] = useState(false);
  const [reviewChanged, setReviewChanged] = useState(false);
  const queryClient = useQueryClient();
  const updateAttempts = useMutationState({ filters: { mutationKey: LAUNCHER_UPDATE_MUTATION_KEY }, select: (mutation) => mutation.state });
  const lastAttempt = updateAttempts.at(-1);
  const acceptedAt = lastAttempt?.status === "success"
    ? (lastAttempt.data as { acceptedAt?: number } | undefined)?.acceptedAt ?? lastAttempt.submittedAt : null;
  useUpdateFreshnessFocus(queryClient, !confirming);
  const freshnessQuery = useQuery({
    ...UPDATE_FRESHNESS_QUERY_OPTIONS,
    queryKey: queryKeys.launcherFreshness(),
    queryFn: getLauncherFreshness,
    // Acceptance schedules the replacement; only a later native read can
    // establish that it finished or returned to idle without replacing us.
    refetchInterval: (query) => confirming ? false
      : acceptedAt !== null && (query.state.dataUpdatedAt <= acceptedAt || query.state.data?.updateInProgress !== false)
        ? 1_000 : lastAttempt?.status === "pending" || query.state.data?.updateInProgress === true
          ? 1_000 : UPDATE_FRESHNESS_INTERVAL_MS,
    refetchOnWindowFocus: confirming ? false : "always",
    retry: false,
  });
  useRetireLauncherUpdates(queryClient, freshnessQuery);
  const updateMutation = useMutation({
    mutationKey: LAUNCHER_UPDATE_MUTATION_KEY,
    mutationFn: async () => {
      const result = await restartLatestLauncher();
      if (!result.accepted) throw new Error(result.message || (zh ? "更新未被接受，请重新检测。" : "Update was not accepted. Check again."));
      return { ...result, acceptedAt: Date.now() };
    },
    onSettled: () => { updateLock.current = false; void refreshUpdateFreshness(queryClient); },
  });

  const freshness = freshnessQuery.data;
  const hasUpdate = isLauncherUpdateAvailable(freshness);
  const settledAfterAcceptance = acceptedAt !== null && !freshnessQuery.isError
    && freshnessQuery.dataUpdatedAt > acceptedAt && freshness?.updateInProgress === false;
  const awaitingReplacement = acceptedAt !== null && !settledAfterAcceptance;
  const requestPending = updateMutation.isPending || lastAttempt?.status === "pending";
  const busy = requestPending || awaitingReplacement || freshness?.updateInProgress === true;
  const progressUnknown = busy && freshnessQuery.isError;
  const verifiedCurrent = !freshnessQuery.isError && isLauncherBuildCurrent(freshness);
  const requestFailure = !verifiedCurrent && lastAttempt?.status === "error" && lastAttempt.error instanceof Error ? lastAttempt.error.message : "";
  const failure = requestFailure || (progressUnknown ? (requestPending
    ? (zh ? "更新进度暂时未知，仍在等待更新请求完成。可重新检测。" : "Update progress is unknown. Still waiting for the update request. You can check again.")
    : (zh ? "更新进度暂时未知，仍在等待 Launcher 完成更新。可重新检测。" : "Update progress is unknown. Still waiting for Launcher to finish updating. You can check again.")) : "")
    || freshness?.refreshError
    || (settledAfterAcceptance && hasUpdate ? (zh ? "更新未完成，Launcher 仍在运行旧版本。请重试。" : "The update did not finish. Launcher is still running the previous version. Please retry.") : "");
  const unknown = freshnessQuery.isError || (!hasUpdate && !verifiedCurrent);
  const checking = freshnessQuery.isFetching && unknown;
  const { caution, unknown: workUnknown, range, notice } = updateImpact(freshness, zh);
  const updatePhase = freshness?.updateInProgress === true ? freshness.updatePhase : undefined;
  const phaseStatus = updatePhase === "checking" ? (zh ? "正在检查更新" : "Checking for updates")
    : updatePhase === "desktop" ? (zh ? "正在准备桌面程序" : "Preparing the desktop app")
      : updatePhase === "frontend" ? (zh ? "正在准备界面" : "Preparing the interface")
        : updatePhase === "package" ? (zh ? "正在打包桌面程序" : "Packaging the desktop app")
    : updatePhase === "preparing" ? (zh ? "正在准备桌面程序和界面" : "Preparing the desktop app and interface")
      : updatePhase === "saving" ? (zh ? "正在保存任务" : "Saving tasks")
        : updatePhase === "replacing" ? (zh ? "正在重启 Launcher" : "Restarting Launcher") : (zh ? "正在检查更新" : "Checking for updates");
  const status = requestFailure && progressUnknown ? (zh ? "更新失败" : "Update failed")
    : progressUnknown ? (zh ? "无法确认更新状态" : "Update status unavailable")
    : busy ? phaseStatus
    : checking ? (zh ? "正在检测" : "Checking")
      : unknown ? (zh ? "无法确认版本" : "Version unavailable")
        : failure ? (zh ? "更新失败" : "Update failed")
          : hasUpdate ? (freshness?.availableBuildState === "not_built"
            ? (zh ? "有更新，待构建" : "Update requires a build") : (zh ? "发现更新" : "Update available"))
            : (zh ? "已是最新版本" : "Up to date");
  const showRestart = canRestart && !unknown && hasUpdate;
  const notes = freshness?.releaseNotes;
  async function validateUpdate() {
    if (updateLock.current || busy || !showRestart) return;
    updateLock.current = true;
    setValidating(true);
    try {
      const check = await freshnessQuery.refetch();
      if (!mounted.current) return;
      if (!check.isSuccess || check.data.updateInProgress || !isLauncherUpdateAvailable(check.data)
          || updateConsentKey(check.data) !== updateConsentKey(freshness)) {
        setReviewChanged(true);
        updateLock.current = false;
        return;
      }
      updateMutation.mutate();
    } finally {
      if (mounted.current) setValidating(false);
    }
  }
  const hint = !canRestart
    ? (zh ? "请从系统托盘打开启动器，选择「设置 → 版本更新」检查并更新桌面应用。" : "Open Launcher from the system tray and choose Settings → Updates to check and update the desktop app.")
    : unknown
      ? (zh ? "未能读取完整的桌面版本信息。请重新检测，确认版本后再更新。" : "Some desktop build details are missing. Check again before updating.")
      : freshness?.availableBuildState === "not_built"
        ? (zh ? "检测到本地代码变化。确认更新后将自动构建桌面应用并重启。" : "Local code changed. Confirm to build and restart the desktop app.")
        : (zh ? "此处比较本机的桌面构建，不检查远程发布。" : "This compares local desktop builds only. It does not check remote releases.");
  const nativeStartedAt = freshness?.updateStartedAt;
  const startedAt = busy ? (typeof nativeStartedAt === "number" && Number.isFinite(nativeStartedAt) && nativeStartedAt > 0 && nativeStartedAt <= Date.now()
    ? nativeStartedAt : lastAttempt?.submittedAt) : undefined;
  // Only a running update renders elapsed time; an idle bar stays off the clock.
  const now = useNowTick(busy && typeof startedAt === "number" && Number.isFinite(startedAt) && startedAt > 0, 1_000, startedAt);
  const elapsedSeconds = typeof startedAt === "number" && Number.isFinite(startedAt) && startedAt > 0
    ? Math.max(0, Math.floor((now - startedAt) / 1_000)) : null;

  if (!canRestart) return <div className={styles.pageContent}>
    <h2 className={styles.pageStatus}>{zh ? "请在桌面应用中更新" : "Update from the desktop app"}</h2>
    <p className={styles.metadata}>{hint}</p>
    {onBack ? <VButton variant="primary" onPress={onBack}>{zh ? "返回工作台" : "Back to workbench"}</VButton> : null}
  </div>;

  return <div className={styles.pageContent}>
    <div role="status" aria-live="polite" className={styles.pageStatus}>{status}</div>
    {!busy && !checking ? <p className={styles.metadata}>{hint}</p> : null}
    {elapsedSeconds !== null ? <p className={styles.metadata} aria-live="off">{zh ? `已用时 ${elapsedSeconds} 秒` : `Elapsed ${elapsedSeconds}s`}</p> : null}
    {!unknown && (notes?.runningVersion || notes?.availableVersion) ? <div className={styles.versionSummary}>
      <span>{zh ? "当前版本" : "Installed"} <strong>{notes.runningVersion || "—"}</strong></span>
      {hasUpdate ? <span>{freshness?.availableBuildState === "not_built" ? (zh ? "待构建源码版本" : "Source version") : (zh ? "更新至" : "Update to")} <strong>{notes.availableVersion || "—"}</strong></span> : null}
    </div> : null}
    {hasUpdate && !unknown && !busy ? <section className={styles.changes}>
      <h2 className={styles.sectionTitle}>{zh ? "本次变化" : "What’s changing"}</h2>
      {notes?.changes?.length ? <ul className={styles.changeList}>
        {notes.changes.map((line, index) => <li key={index}>{line}</li>)}
      </ul> : <p className={styles.metadata}>{zh ? "未找到对应的更新说明。更新将重新加载桌面程序和工作台。" : "No matching release notes. Updating reloads the desktop app and workbench."}</p>}
    </section> : null}
    {canRestart ? <details className={styles.details}>
      <summary className={styles.summary}>{zh ? "构建详情" : "Build details"}</summary>
      <dl className={styles.versions}>
      <dt className={styles.metadata}>{zh ? "当前版本" : "Current version"}</dt><dd className={styles.version} title={freshness?.runningBuild?.id}>{freshness?.runningBuild ? `${zh ? "桌面构建" : "Desktop build"} ${freshness.runningBuild.id.slice(0, 12)}` : (zh ? "未知" : "Unknown")}</dd>
      <dt className={styles.metadata}>{zh ? "可用版本" : "Available version"}</dt><dd className={styles.version} title={freshness?.availableBuild?.id}>{freshness?.availableBuildState === "ready" && freshness.availableBuild
        ? `${zh ? "桌面构建" : "Desktop build"} ${freshness.availableBuild.id.slice(0, 12)}`
        : freshness?.availableBuildState === "not_built" ? (zh ? "待构建" : "Not built yet") : (zh ? "未知" : "Unknown")}</dd>
      </dl>
    </details> : null}
    {failure ? <p className={progressUnknown && !requestFailure ? styles.metadata : styles.failure} role={progressUnknown && !requestFailure ? "status" : "alert"}>{failure}</p> : null}
    {reviewChanged && !busy ? <p role="alert" className={styles.warning}>
      {zh ? "本次未重启。版本或任务状态发生变化，或暂时无法核实，请重新检查。" : "No restart was requested. The version or task status changed or could not be verified. Please check again."}
    </p> : null}
    {showRestart && !busy ? <section className={caution ? styles.warning : styles.changes} role="status">
      <h2 className={styles.sectionTitle}>{zh ? "重启影响" : "Restart impact"}</h2>
      <p>{range}</p><p>{notice}</p>
    </section> : null}
    <div className={styles.pageActions}>
      {showRestart && !busy && onDefer ? <VButton variant={caution ? "primary" : "secondary"} isDisabled={validating} onPress={onDefer}>
        {zh ? "暂不更新" : "Not now"}
      </VButton> : null}
      {busy || showRestart
        ? <VButton variant={caution && !busy ? "secondary" : "primary"} isPending={busy || validating} isDisabled={busy || validating} onPress={() => { setReviewChanged(false); setConfirming(true); }}>{validating ? (zh ? "正在核对任务" : "Checking tasks") : busy ? (progressUnknown ? (zh ? "更新处理中" : "Updating") : phaseStatus) : failure ? (zh ? "重试更新" : "Retry update") : (zh ? "更新并重启" : "Update and restart")}</VButton>
        : <VButton variant="primary" isPending={freshnessQuery.isFetching} onPress={() => { void refreshUpdateFreshness(queryClient); }}>{zh ? "重新检测" : "Check again"}</VButton>}
      {busy || showRestart ? <VButton isDisabled={validating} isPending={freshnessQuery.isFetching} onPress={() => { void refreshUpdateFreshness(queryClient); }}>{zh ? "重新检测" : "Check again"}</VButton> : null}
    </div>
    <VConfirmDialog open={confirming} onOpenChange={setConfirming} title={zh ? "更新并重启？" : "Update and restart?"} description={range + (zh ? "。 " : ". ") + notice} confirmLabel={workUnknown ? (zh ? "仍要重启" : "Restart anyway") : (zh ? "确认更新" : "Confirm update")}
      tone={workUnknown ? "danger" : undefined} cancelLabel={zh ? "取消" : "Cancel"} onConfirm={() => {
      setConfirming(false);
      void validateUpdate();
    }}>
      {workUnknown ? <VButton variant="secondary" onPress={() => {
        setConfirming(false);
        setReviewChanged(false);
        void refreshUpdateFreshness(queryClient);
      }}>{zh ? "重新检测任务" : "Check tasks again"}</VButton> : null}
    </VConfirmDialog>
  </div>;
}
