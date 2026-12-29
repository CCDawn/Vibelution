import { useLauncherTasks } from "../routes/desktopPet/assistantTasks/LauncherTaskContext";
import { updateConsentKey, updateImpact } from "./launcherUpdateImpact";
import { useNowTick } from "./useNowTick";
import { useMutation, useMutationState, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";

import { getLauncherFreshness, hasLauncherIpcBridge, hasLauncherStateRefreshBridge, refreshLauncherState, restartLatestLauncher } from "../api/launcher";
import { queryKeys } from "../api/queryKeys";
import { VButton, VConfirmDialog } from "../components/vui";
import styles from "./LauncherUpdateTopbar.styles";
import { isLauncherBuildCurrent, isLauncherIdentityMissing, isLauncherUpdateAvailable, LAUNCHER_UPDATE_MUTATION_KEY } from "./updateBanner";
import { refreshUpdateFreshness, UPDATE_FRESHNESS_INTERVAL_MS, UPDATE_FRESHNESS_QUERY_OPTIONS, useRetireLauncherUpdates, useUpdateFreshnessFocus } from "./updateFreshness";

export function LauncherUpdateTopbar({ lang, onDefer, onBack }: { lang: "zh" | "en"; onDefer?: () => void; onBack?: () => void }) {
  const zh = lang === "zh";
  const taskCenter = useLauncherTasks();
  const canRestart = hasLauncherIpcBridge();
  const [confirming, setConfirming] = useState(false);
  const updateLock = useRef(false);
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    return () => { mounted.current = false; };
  }, []);
  const [validating, setValidating] = useState(false);
  const [reviewUnavailable, setReviewUnavailable] = useState(false);
  const [tasksRechecked, setTasksRechecked] = useState(false);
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
  const { caution, unknown: workUnknown, range, notice, tasks } = updateImpact(reviewUnavailable ? undefined : freshness, zh);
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
      : unknown ? (zh ? "无法确认版本" : "Desktop version unavailable")
        : failure ? (zh ? "更新失败" : "Desktop update failed")
          : hasUpdate ? (freshness?.availableBuildState === "not_built"
            ? (zh ? "需要构建桌面应用" : "Desktop update requires a build") : (zh ? "发现更新" : "Desktop update available"))
            : (zh ? "已是最新版本" : "Desktop app is up to date");
  const showRestart = canRestart && !unknown && hasUpdate;
  const [showAllChanges, setShowAllChanges] = useState(false);
  const notes = freshness?.releaseNotes;
  const development = (freshness?.desktopKind ?? freshness?.runningBuild?.kind) === "unpackaged";
  const missingDesktopVersion = development
    ? (zh ? "开发版，未读取到桌面版本" : "Development build, desktop version unavailable")
    : (zh ? "未读取到桌面版本" : "Desktop version unavailable");
  const recordedChanges = notes?.changes ?? [];
  const previewChanges = recordedChanges.slice(0, 5);
  const fullChanges = notes?.fullChanges?.length ? notes.fullChanges : recordedChanges;
  const totalChangeCount = Math.max(notes?.changeCount ?? recordedChanges.length, recordedChanges.length);
  const hasAdditionalChanges = fullChanges.length > previewChanges.length;
  const visibleChanges = showAllChanges && hasAdditionalChanges ? fullChanges : previewChanges;
  const fullChangesTruncated = showAllChanges && totalChangeCount > fullChanges.length;
  // A version snapshot can be reused for a minute. An explicit task check
  // must first reconcile the native workbench state, including research.
  async function checkUpdate(action: "refresh" | "review" | "recheck" | "submit") {
    if (action === "refresh" && busy) return refreshUpdateFreshness(queryClient);
    if (updateLock.current || (action !== "refresh" && (busy || !showRestart))) return;
    if (action === "review" || action === "recheck") setTasksRechecked(false);
    if (action === "review" && !hasLauncherStateRefreshBridge()) {
      setReviewChanged(false);
      setConfirming(true);
      return;
    }
    let submitted = false;
    updateLock.current = true;
    setValidating(true);
    try {
      if (!busy && hasLauncherStateRefreshBridge()) {
        const snapshot = await refreshLauncherState();
        if (snapshot.freshness !== "fresh") throw new Error("Task status unavailable");
      }
      if (!mounted.current) return;
      if (action === "refresh") {
        await refreshUpdateFreshness(queryClient);
        if (mounted.current) {
          setReviewChanged(false);
          setReviewUnavailable(false);
        }
        return;
      }
      const check = await freshnessQuery.refetch();
      if (!mounted.current) return;
      if (action === "recheck") {
        if (!check.isSuccess) throw new Error("Task status unavailable");
        if (check.data.updateInProgress || !isLauncherUpdateAvailable(check.data)) {
          setConfirming(false);
          setReviewChanged(true);
          return;
        }
        setReviewUnavailable(false);
        setTasksRechecked(true);
        return;
      }
      setReviewUnavailable(false);
      if (action === "review" && check.isSuccess && !check.data.updateInProgress && isLauncherUpdateAvailable(check.data)) {
        setReviewChanged(false);
        setConfirming(true);
        return;
      }
      if (!check.isSuccess || check.data.updateInProgress || !isLauncherUpdateAvailable(check.data)
          || updateConsentKey(check.data) !== updateConsentKey(freshness)) {
        setReviewChanged(true);
        return;
      }
      submitted = true;
      updateMutation.mutate();
    } catch {
      if (mounted.current) {
        setReviewUnavailable(true);
        setReviewChanged(true);
      }
    } finally {
      if (!submitted) updateLock.current = false;
      if (mounted.current) setValidating(false);
    }
  }
  const hint = !canRestart
    ? (zh ? "Windows 桌面端请从系统托盘打开启动器，选择「设置 → 版本更新」检查并更新桌面应用。" : "On Windows, open Launcher from the system tray and choose Settings → Updates to check and update the desktop app.")
    : unknown && isLauncherIdentityMissing(freshness)
      ? (zh ? "缺少桌面构建信息，无法判断是否有更新。请在完成桌面构建后重新检测。" : "Desktop build details are missing. Check again after building the desktop app.")
    : unknown
      ? (zh ? "请重新检测，确认桌面版本后再更新。" : "Some desktop build details are missing. Check again before updating.")
      : freshness?.availableBuildState === "not_built"
        ? (zh ? "确认更新后将从本机源码构建桌面应用，并重启桌面应用和工作台。" : "Confirm to build from local source and restart the desktop app and workbench.")
        : (zh ? "仅比较本机的桌面应用版本，不检查远程发布。" : "Only local desktop builds are compared. Remote releases are not checked.");
  const nativeStartedAt = freshness?.updateStartedAt;
  const startedAt = busy ? (typeof nativeStartedAt === "number" && Number.isFinite(nativeStartedAt) && nativeStartedAt > 0 && nativeStartedAt <= Date.now()
    ? nativeStartedAt : lastAttempt?.submittedAt) : undefined;
  // Only a running update renders elapsed time; an idle bar stays off the clock.
  const now = useNowTick(busy && typeof startedAt === "number" && Number.isFinite(startedAt) && startedAt > 0, 1_000, startedAt);
  const elapsedSeconds = typeof startedAt === "number" && Number.isFinite(startedAt) && startedAt > 0
    ? Math.max(0, Math.floor((now - startedAt) / 1_000)) : null;
  const busyImpactNotice = busy
    ? (zh ? "请等待更新完成。重启会中断正在运行的任务并保存已有记录。" : "Update in progress: running tasks will be interrupted and existing records saved. Wait for this update to finish.")
    : "";

  if (!canRestart) return <div className={styles.pageContent}>
    <h2 className={styles.pageStatus}>{zh ? "请在桌面应用中更新" : "Update from the desktop app"}</h2>
    <p className={styles.metadata}>{hint}</p>
    {onBack ? <VButton variant="primary" onPress={onBack}>{zh ? "返回工作台" : "Back to workbench"}</VButton> : null}
  </div>;

  return <div className={styles.pageContent} data-update-surface="launcher-desktop">
    <div role="status" aria-live="polite" className={styles.pageStatus} data-update-section="status">{status}</div>
    {!busy && !checking ? <p className={styles.metadata} data-update-section="scope-note">{hint}</p> : null}
    {!unknown && (notes?.runningVersion || notes?.availableVersion) ? <div className={styles.versionSummary} data-update-section="desktop-version">
      <span className={styles.versionLabel}>{zh ? "桌面应用版本" : "Desktop app version"}</span>
      <span>{notes.runningVersion ? <>{zh ? "当前" : "Installed"} <strong>{notes.runningVersion}</strong></> : missingDesktopVersion}</span>
      {hasUpdate && notes.availableVersion ? <span>{freshness?.availableBuildState === "not_built" ? (zh ? "待构建源码版本" : "Source version") : (zh ? "更新至" : "Update to")} <strong>{notes.availableVersion}</strong></span> : null}
    </div> : null}
    {elapsedSeconds !== null ? <p className={styles.metadata} aria-live="off">{zh ? `已用时 ${elapsedSeconds} 秒` : `Elapsed ${elapsedSeconds}s`}</p> : null}
    {busy && busyImpactNotice ? <p role="status" className={styles.warning} data-update-section="busy-impact">{busyImpactNotice}</p> : null}
    {failure ? <p className={progressUnknown && !requestFailure ? styles.metadata : styles.failure} role={progressUnknown && !requestFailure ? "status" : "alert"}>{failure}</p> : null}
    {reviewChanged && !busy ? <p role="alert" className={styles.warning} data-update-section="review-changed">
      {zh ? "本次未重启。版本或任务状态发生变化，或暂时无法核实，请重新检查。" : "No restart was requested. The version or task status changed or could not be verified. Please check again."}
    </p> : null}
    {showRestart && !busy ? <section className={caution ? styles.warning : styles.changes} role="status" data-update-section="impact">
      <h2 className={styles.sectionTitle}>{zh ? "重启影响" : "Restart impact"}</h2>
      <p>{notice}</p>
      {caution ? <details data-update-section="work-details">
        <summary className={styles.disclosureSummary}>{zh ? "查看受影响的任务" : "Review affected tasks"}</summary>
        <p>{range}</p>
        {tasks.length ? <p>{zh ? "已统计的任务" : "Reported tasks"} · {tasks.join(" · ")}</p> : null}
        <p>{zh ? "重启后请在任务中心核对进度。只有支持续算的任务才能从保存点继续。"
          : "Check Task Center after restart. Only resumable tasks can continue from a saved checkpoint."}</p>
      </details> : null}
    </section> : null}
    {!busy && !checking && taskCenter?.showCenter && <div className={styles.metadata}>
      <p>{zh?"重启后先核对原任务的最新进度，避免重复启动。":"Check original task progress after restart before retrying."}</p>
      <VButton variant="secondary" isDisabled={!taskCenter.enabled} onPress={()=>{
        taskCenter.showCenter?.();
        void taskCenter.refresh();
      }}>{zh?"核对任务进度":"Check task progress"}</VButton>
    </div>}
    <div className={styles.pageActions} data-update-section="actions">
      {showRestart && !busy && onDefer ? <VButton variant={caution ? "primary" : "secondary"} isDisabled={validating} onPress={onDefer}>
        {zh ? "暂不更新" : "Not now"}
      </VButton> : null}
      {busy || showRestart
        ? <VButton variant={caution && !busy ? "danger" : "primary"} isPending={busy || validating} isDisabled={busy || validating} onPress={() => { void checkUpdate("review"); }}>{validating ? (zh ? "正在核对任务" : "Checking tasks") : busy ? (progressUnknown ? (zh ? "更新处理中" : "Updating") : phaseStatus) : failure ? (zh ? "重试更新" : "Retry update") : (zh ? "更新并重启" : "Update and restart")}</VButton>
        : <VButton variant="primary" isPending={freshnessQuery.isFetching || validating} onPress={() => { void checkUpdate("refresh"); }}>{zh ? "重新检测" : "Check again"}</VButton>}
      {busy || showRestart ? <VButton isDisabled={validating} isPending={freshnessQuery.isFetching || validating} onPress={() => { void checkUpdate("refresh"); }}>{zh ? "重新检测" : "Check again"}</VButton> : null}
    </div>
    {hasUpdate && !unknown && !busy ? <details className={styles.releaseNotes} data-update-section="release-notes">
      <summary className={styles.summary}>{zh ? `本次变化${totalChangeCount ? `（${totalChangeCount} 项）` : ""}` : `What’s changing${totalChangeCount ? ` (${totalChangeCount})` : ""}`}</summary>
      <div className={styles.releaseNotesBody}>
        {visibleChanges.length ? <ul className={styles.changeList}>
          {visibleChanges.map((line, index) => <li key={index}>{line}</li>)}
        </ul> : <p className={styles.metadata}>{zh ? "未找到对应的更新说明。更新将重新加载桌面应用和工作台。" : "No matching release notes. Updating reloads the desktop app and workbench."}</p>}
        {hasAdditionalChanges ? <div className={styles.releaseNotesActions}>
          <VButton variant="ghost" density="compact" contentLayout="plain" aria-expanded={showAllChanges}
            onPress={() => setShowAllChanges((value) => !value)}>
            {showAllChanges
              ? (zh ? `收起，仅看前 ${previewChanges.length} 项` : `Show fewer (first ${previewChanges.length})`)
              : (fullChanges.length < totalChangeCount
                ? (zh ? `查看完整说明（已载入 ${fullChanges.length} / 共 ${totalChangeCount} 项）` : `View loaded ${fullChanges.length} of ${totalChangeCount}`)
                : (zh ? `查看全部 ${totalChangeCount} 项` : `View all ${totalChangeCount} items`))}
          </VButton>
        </div> : null}
        {fullChangesTruncated ? <p className={styles.metadata}>{zh ? `说明过长，仅显示前 ${fullChanges.length} 项，共 ${totalChangeCount} 项。` : `Long notes are capped at ${fullChanges.length} of ${totalChangeCount} items.`}</p> : null}
      </div>
    </details> : null}
    {canRestart ? <details className={styles.details} data-update-section="build-details">
      <summary className={styles.summary}>{zh ? "桌面构建详情" : "desktop build details"}</summary>
      <dl className={styles.versions}>
      <dt className={styles.metadata}>{zh ? "当前构建" : "Current desktop build"}</dt><dd className={styles.version} title={freshness?.runningBuild?.id}>{freshness?.runningBuild ? `${zh ? "桌面构建" : "Desktop build"} ${freshness.runningBuild.id.slice(0, 12)}` : (zh ? "未知" : "Unknown")}</dd>
      <dt className={styles.metadata}>{zh ? "可用构建" : "Available desktop build"}</dt><dd className={styles.version} title={freshness?.availableBuild?.id}>{freshness?.availableBuildState === "ready" && freshness.availableBuild
        ? `${zh ? "桌面构建" : "Desktop build"} ${freshness.availableBuild.id.slice(0, 12)}`
        : freshness?.availableBuildState === "not_built" ? (zh ? "待构建" : "Not built yet") : (zh ? "未知" : "Unknown")}</dd>
      </dl>
    </details> : null}
    <VConfirmDialog open={confirming} confirmDisabled={validating || reviewUnavailable} onOpenChange={setConfirming} title={zh ? "更新并重启？" : "Update and restart?"} description={range + (zh ? "。 " : ". ") + notice} confirmLabel={workUnknown ? (zh ? "仍要重启" : "Restart anyway") : caution ? (zh ? "中断任务并重启" : "Interrupt tasks and restart") : (zh ? "确认更新" : "Confirm update")}
      tone={caution ? "danger" : undefined} cancelLabel={zh ? "取消" : "Cancel"} onConfirm={() => {
      setConfirming(false);
      void checkUpdate("submit");
    }}>
      {caution || workUnknown ? <div className={styles.confirmBody}>
        {caution && !workUnknown ? <p role="alert" className={styles.warning}>{zh ? "如需保持任务运行，请取消并等任务结束后再更新。" : "To keep tasks running, cancel and update after they finish."}</p> : null}
        {workUnknown ? <>
          {reviewUnavailable || tasksRechecked ? <p role="status" className={styles.warning}>
            {reviewUnavailable ? (zh ? "检测失败，请重试或取消更新。" : "Check failed. Try again or cancel the update.")
              : (zh ? "已重新检测，仍有任务状态无法确认。" : "Checked again. Some task states are still unknown.")}
          </p> : null}
          <VButton variant="secondary" isPending={validating} onPress={() => {
            setReviewChanged(false);
            void checkUpdate("recheck");
          }}>{zh ? "重新检测任务" : "Check tasks again"}</VButton>
        </> : null}
      </div> : null}
    </VConfirmDialog>
  </div>;
}
