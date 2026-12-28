import type { CodeFreshnessVerdict, LauncherFreshness } from "../api/types";
import { shellDictionary } from "../i18n/shellDictionary";

/**
 * Workbench update banner: include frontend and Launcher versions so a
 * current backend cannot hide a stale interface or desktop shell.
 * Dismissal stores the disk HEAD commit; a new commit prompts again.
 */
export const UPDATE_BANNER_DISMISSED_STORAGE_KEY = "vibelution.workbench.update-banner-dismissed.v1";

export const LAUNCHER_UPDATE_MUTATION_KEY = ["launcher", "restart-latest"] as const;

const UPDATE_BANNER_HEAD_TOKEN_LENGTH = 7;
const UPDATE_BANNER_COMMIT_KEY_LENGTH = 12;

export function isUpdateBannerVerdict(verdict: CodeFreshnessVerdict | undefined | null): boolean {
  return verdict === "backend_behind" || verdict === "backend_and_frontend_behind" || verdict === "frontend_behind";
}

// Older desktop hosts set both update flags when a development build has
// no provenance. Preserve independently confirmed source or build changes.
export function isLauncherIdentityMissing(freshness: LauncherFreshness | null | undefined): boolean {
  const reason = freshness?.shellReason;
  return reason === "missing_provenance" || reason === "missing_binary" || reason === "missing_bundle" || reason === "missing_package";
}

export function isLauncherUpdateAvailable(freshness: LauncherFreshness | undefined | null): boolean {
  if (freshness && isLauncherIdentityMissing(freshness)) {
    return freshness.current === false || Boolean(freshness.runningBuild?.id && freshness.availableBuild?.id
      && freshness.runningBuild.id !== freshness.availableBuild.id);
  }
  return Boolean(freshness && (freshness.current === false || freshness.shellStale || freshness.updateAvailable));
}

/** Only a complete native read can supersede a failed attempt. */
export function isLauncherBuildCurrent(freshness: LauncherFreshness | undefined): boolean {
  return freshness?.current === true && !isLauncherIdentityMissing(freshness) && freshness.availableBuildState === "ready"
    && Boolean(freshness.runningBuild?.id && freshness.runningBuild.id === freshness.availableBuild?.id)
    && !isLauncherUpdateAvailable(freshness) && !freshness.refreshError && !freshness.updateInProgress;
}

/**
 * Shell replacement also reloads the project; prefer it only when the desktop
 * shell itself or the backend source is behind. A release that differs only in
 * the built frontend can be applied by the much shorter workbench restart.
 */
export function updateRestartTarget(freshness: LauncherFreshness | undefined | null): "shell" | "workbench" | "unknown" {
  if (!freshness || (isLauncherIdentityMissing(freshness) && !isLauncherUpdateAvailable(freshness))) return "unknown";
  if (freshness.shellStale === true) return "shell";
  const runningCommit = String(freshness.runningBuild?.sourceCommit ?? "").trim();
  const headCommit = String(freshness.diskHeadCommit ?? freshness.headCommit ?? "").trim();
  // Only a packaged shell freezes the backend source inside its archive, so only
  // its provenance commit can lag the checkout. An unpackaged shell runs against
  // the live working tree; its provenance keeps the commit from the last bundle
  // rebuild, which falls behind on every later commit and must not demand a
  // shell replacement (shellStale above already compares the electron tree
  // content).
  const backendSourceBehind = freshness.runningBuild?.kind === "packaged"
    && Boolean(runningCommit && headCommit && !headCommit.startsWith(runningCommit) && !runningCommit.startsWith(headCommit));
  if (backendSourceBehind) return "shell";
  // Without commit evidence, a stale launcher stays on the conservative shell path.
  if (freshness.current === false && (!runningCommit || !headCommit)) return "shell";
  if (freshness.updateAvailable === true || freshness.current === true) return "workbench";
  return "unknown";
}

export async function resolveUpdateRestartTarget({
  hasBridge,
  readFreshness,
}: {
  hasBridge: boolean;
  readFreshness: () => Promise<LauncherFreshness>;
}): Promise<"shell" | "workbench"> {
  if (!hasBridge) return "workbench";
  const target = updateRestartTarget(await readFreshness());
  if (target === "unknown") throw new Error("UPDATE_VERSION_UNAVAILABLE");
  return target;
}

export function shouldShowUpdateBanner({
  verdict,
  diskHead,
  dismissedHead,
  launcherFreshness,
}: {
  verdict: CodeFreshnessVerdict | undefined | null;
  diskHead: string | undefined | null;
  dismissedHead: string | undefined | null;
  launcherFreshness?: LauncherFreshness | null;
}): boolean {
  if (!isUpdateBannerVerdict(verdict) && !isLauncherUpdateAvailable(launcherFreshness)) {
    return false;
  }
  const head = String(diskHead ?? "").trim();
  if (!head) {
    return false;
  }
  // Launcher returns a 12-character commit while the backend returns the
  // complete SHA. Their arrival order must not invalidate the same dismissal.
  return String(dismissedHead ?? "").trim().slice(0, UPDATE_BANNER_COMMIT_KEY_LENGTH)
    !== head.slice(0, UPDATE_BANNER_COMMIT_KEY_LENGTH);
}

export function launcherUpdateBannerCopy(lang: string): { title: string; detail: string } {
  return lang === "en"
    ? {
      title: "Desktop shell update ready",
      detail: "This update replaces the desktop shell, not just the page, so it takes longer than a frontend refresh. Keep working during preparation; the window closes only for the short switch.",
    }
    : {
      title: "桌面壳有更新，重启后生效",
      detail: "这次会替换桌面壳，不只是刷新页面，所以比前端更新慢。准备期间可以继续使用，完成后会短暂关闭窗口，换上最新桌面壳后重新打开。",
    };
}

export function frontendUpdateBannerCopy(lang: string): { title: string; detail: string } {
  return lang === "en"
    ? {
      title: "Frontend updated — restart to apply",
      detail: "This restart only loads the latest frontend build; the desktop shell stays as it is. The window closes briefly during the restart.",
    }
    : {
      title: "前端有更新，重启后生效",
      detail: "这次只加载新的前端构建，不替换桌面壳。重启期间窗口会短暂关闭。",
    };
}

/**
 * Layered freshness: only the frontend moved and the backend can switch its
 * serving release safely, so reloading this page is the whole action.
 */
export function frontendReloadBannerCopy(lang: string): { title: string; detail: string } {
  return lang === "en"
    ? {
      title: "Interface updated — refresh to apply",
      detail: "Only the interface changed this time. Refresh the page to load it; no restart is needed.",
    }
    : {
      title: "界面有更新，刷新即可生效",
      detail: "这次只改了界面。刷新页面即可加载新界面，不需要重启。",
    };
}

/**
 * Layered freshness: only the resident personal-assistant host is behind the
 * merged code. This page stays as it is; the reload is a host restart done by
 * the desktop shell, never a page refresh or a workbench restart.
 */
export function assistantHostReloadBannerCopy(lang: string): { title: string; detail: string } {
  return lang === "en"
    ? {
      title: "Personal assistant needs a reload to pick up new code",
      detail: "The personal assistant is still running the older code. Reload it to apply the merged changes; this page stays usable as is.",
    }
    : {
      title: "个人助理需要重载才能用上新代码",
      detail: "个人助理还在运行旧代码。重载它即可应用已合入的改动；本页面不受影响。",
    };
}

/** Shown after a reload attempt was refused because the host is busy. */
export function assistantHostBusyNote(lang: string): string {
  return lang === "en"
    ? "The assistant is busy. It will try to reload when idle. You can also retry later."
    : "个人助理正在处理任务。空闲后会尝试自动重载，也可稍后手动重试。";
}

/** Shown after an explicit reload attempt failed for a non-busy reason. */
export function assistantHostReloadFailedNote(lang: string): string {
  return lang === "en"
    ? "Failed to reload the personal assistant. You can try again later."
    : "重载个人助理失败，可稍后重试";
}

export function updateBannerAssistantReloadLabel(lang: string): string {
  return lang === "en" ? "Reload personal assistant" : "重载个人助理";
}

/** Copy after the hot switch was rejected: the restart path is the only one left. */
export function frontendSwitchRejectedNote(lang: string): string {
  return lang === "en"
    ? "The frontend switch was rejected; restarting the backend is required to apply it."
    : "界面切换未被执行，需要重启后端才能生效。";
}

export function updateBannerReloadLabel(lang: string): string {
  return lang === "en" ? "Refresh page" : "刷新页面";
}

export function updateBannerSwitchAndReloadLabel(lang: string): string {
  return lang === "en" ? "Switch and refresh" : "切换并刷新";
}

export function updateBannerSwitchPendingLabel(lang: string): string {
  return lang === "en" ? "Switching…" : "正在切换…";
}

/** Topbar trigger copy: reload-only states read as "refresh", not "update". */
export function updateBannerTriggerLabel(lang: string, reloadOnly: boolean): string {
  if (lang === "en") return reloadOnly ? "Refresh ready" : "Update available";
  return reloadOnly ? "待刷新" : "有更新";
}

/** Non-blocking progress copy shown while an update prepares in the background. */
export function updatePreparingBannerCopy(lang: string): { title: string; detail: string } {
  return lang === "en"
    ? {
      title: "Preparing update — window stays usable",
      detail: "Building the latest frontend and desktop shell in the background. Keep working; the window closes briefly once preparation finishes and the switch starts.",
    }
    : {
      title: "正在准备更新，窗口仍可使用",
      detail: "正在后台构建最新前端和桌面壳。可以继续操作；准备完成后会短暂关闭窗口并切换。",
    };
}

export function updatePreparingBannerActionLabel(lang: string): string {
  return lang === "en" ? "Preparing update…" : "正在准备更新…";
}

/** Short commit token for copy, e.g. `@e91a851`. Empty when no HEAD is known. */
export function updateBannerHeadToken(diskHead: string | undefined | null): string {
  const head = String(diskHead ?? "").trim();
  if (!head) {
    return "";
  }
  return `@${head.slice(0, UPDATE_BANNER_HEAD_TOKEN_LENGTH)}`;
}

/**
 * Banner copy for the two distinct "behind" shapes:
 * - `commitsBehind > 0`: main moved ahead by real commits — the classic copy.
 * - `commitsBehind === null || 0` with a behind verdict: only the dirty-tree
 *   digest differs (uncommitted workspace changes), so the copy must speak
 *   about the working tree instead of a moved-ahead main.
 * A caller that cannot tell (argument omitted) keeps the moved-ahead framing.
 */
export function updateBannerCopy(
  lang: string,
  diskHead: string | undefined | null,
  frontendAlsoBehind: boolean,
  commitsBehind?: number | null,
): { title: string; detail: string } {
  if (commitsBehind !== undefined && (commitsBehind === null || commitsBehind <= 0)) {
    return updateBannerDirtyWorkspaceCopy(lang, frontendAlsoBehind);
  }
  const token = updateBannerHeadToken(diskHead);
  if (lang === "en") {
    return {
      title: "Code updated — restart to apply",
      detail: [
        token ? `main has moved ahead to ${token}.` : "main has moved ahead.",
        frontendAlsoBehind ? "The restart also loads the new frontend build." : "",
      ].filter(Boolean).join(" "),
    };
  }
  return {
    title: "代码已更新，重启后生效",
    detail: [
      token ? `main 已前进到 ${token}。` : "main 已前进。",
      frontendAlsoBehind ? "重启会同时加载新的前端构建。" : "",
    ].filter(Boolean).join(" "),
  };
}

function updateBannerDirtyWorkspaceCopy(
  lang: string,
  frontendAlsoBehind: boolean,
): { title: string; detail: string } {
  const pack = lang === "en" ? shellDictionary.en : shellDictionary.zh;
  return {
    title: pack.updateBannerDirtyTitle,
    detail: [
      pack.updateBannerDirtyDetail,
      frontendAlsoBehind ? (lang === "en" ? "The restart also loads the new frontend build." : "重启会同时加载新的前端构建。") : "",
    ].filter(Boolean).join(" "),
  };
}

export function updateBannerRestartLabel(lang: string): string {
  return lang === "en" ? "Restart to update" : "重启更新";
}

/**
 * An accepted update-banner restart publishes the current frontend release
 * and replaces the backend, but the open window stays on the old document
 * until something reloads it. Rejected requests and `restart_queued` do not
 * complete that replacement, so this page must stay where it is.
 */
export function updateBannerRestartReloadsDocument(
  code: string | null | undefined,
  accepted?: boolean | null,
  operation?: string | null,
): boolean {
  if (accepted === false) {
    return false;
  }
  // Shell replacement exits this process. Reloading would land on the same shell.
  if (String(operation ?? "").trim() === "restart-latest-shell") {
    return false;
  }
  return String(code ?? "").trim() !== "restart_queued";
}

/** Accepted shell replacement is leaving; keep the restart overlay until the window is gone. */
export function updateBannerRestartHoldsForShellExit(
  operation: string | null | undefined,
  accepted?: boolean | null,
): boolean {
  if (accepted === false) {
    return false;
  }
  return String(operation ?? "").trim() === "restart-latest-shell";
}

export function updateBannerDismissLabel(lang: string): string {
  return lang === "en" ? "Dismiss until the next commit" : "下一个提交前不再提醒";
}

function updateBannerStorage(): Storage | null {
  if (typeof window === "undefined") {
    return null;
  }
  try {
    return window.localStorage ?? null;
  } catch {
    return null;
  }
}

/** A shell notice has its own target identity. A backend refresh must not unmute it. */
export function shellUpdateNoticeId(data: LauncherFreshness | undefined): string {
  return JSON.stringify([data?.availableBuild?.id, data?.diskHeadCommit || data?.headCommit || data?.headShort]);
}

export const SHELL_NOTICE_KEY = "vibelution.workbench.dismissed-shell.v1";

export function readStoredUpdateBannerDismissedHead(key = UPDATE_BANNER_DISMISSED_STORAGE_KEY): string {
  try {
    return String(updateBannerStorage()?.getItem(key) ?? "").trim();
  } catch {
    // Storage unavailable: treat as no dismissal for this visit.
    return "";
  }
}

export function storeUpdateBannerDismissedHead(head: string, key = UPDATE_BANNER_DISMISSED_STORAGE_KEY): void {
  try {
    updateBannerStorage()?.setItem(key, String(head ?? "").trim());
  } catch {
    // The in-memory dismissal state still covers this page visit.
  }
}
