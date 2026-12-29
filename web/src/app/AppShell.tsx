import { VConfirmDialog } from "../components/vui";
import { updateConsentKey, updateImpact } from "./launcherUpdateImpact";
import { VDialog } from "../components/vui/primitives/VDialog";
import { VSplitWorkspace } from "../components/vui/layout/VSplitWorkspace";
import { VWorkbenchFrame } from "../components/vui/layout/VWorkbenchFrame";
import { WORKBENCH_LAYOUT_IDS } from "../components/layout/workbenchLayoutIds";
import { collapseProjectUtilityRail, openProjectUtilityRail, useProjectUtilityRail } from "./projectUtilityRail";
import { countedRuntimeTasks, projectTaskCount } from "./projectTaskCount";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { lazy, Suspense, type CSSProperties, type MouseEvent as ReactMouseEvent, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, Outlet, useLocation, useNavigate, useNavigationType } from "react-router-dom";
import {
  ArrowLeft,
  ArrowUpCircle,
  Bell,
  BookOpen,
  Bot,
  MessagesSquare,
  UsersRound,
  GitBranch,
  ChevronDown,
  ChevronRight,
  LoaderCircle,
  Menu,
  Settings,
  X,
} from "lucide-react";

import {
  BACKEND_HEALTH_TIMEOUT_MS,
  fetchJsonWithTimeout,
  RUNTIME_SUMMARY_TIMEOUT_MS,
  setFetchJsonFailureReporter,
  type FetchJsonFailureReport,
} from "../api/client";
import { fetchConfigBootstrap, restartAssistantHost } from "../api/config";
import { fetchGitStatus } from "../api/git";
import { listProjectAgentBusTimeline } from "../api/projectAgentBus";
import { runtimeTaskMenuItem, type RuntimeTaskMenuItem } from "./runtimeTaskMenu";
import {
  agentBroadcastEventTimeMs,
  readStoredAgentBroadcastReadAtMs,
  resolveAgentBroadcastBadgeState,
  storeAgentBroadcastReadAtMs,
} from "./agentBroadcastBadge";
import { loadPrimaryRouteChunk } from "./primaryRouteChunkLoader";
import {
  cancelRuntimeLifecycleCommand,
  getCurrentInstanceIdentity,
  getLauncherFreshness,
  hasLauncherFreshnessBridge,
  isLauncherControlPlaneNotReady,
  requestWorkbenchShellUpdate,
  requestWorkbenchWindowCloseOnPageHide,
} from "../api/launcher";
import { currentInstanceWindowTitle } from "./instanceWindowTitle";
import { queryKeys } from "../api/queryKeys";
import {
  BackendHealth,
  CodeFreshness,
  ConfigBootstrap,
  RuntimeSummary,
} from "../api/types";
import {
  formatActiveWorkRunsDetail,
  isActiveWorkRestartBlocked,
  isRestartConnectionInterrupted,
  isActiveWorkStopBlocked,
  parseRuntimeControlBlockedDetail,
} from "./workbenchLifecycleActions";
import { useWorkbenchLifecycleActions } from "./useWorkbenchLifecycleActions";
import {
  assistantHostBusyNote,
  assistantHostReloadBannerCopy,
  assistantHostReloadFailedNote,
  updateRestartTarget,
  resolveUpdateRestartTarget,
  launcherUpdateBannerCopy,
  frontendUpdateBannerCopy,
  frontendReloadBannerCopy,
  frontendSwitchRejectedNote,
  readStoredUpdateBannerDismissedHead,
  SHELL_NOTICE_KEY,
  shellUpdateNoticeId,
  shouldShowUpdateBanner,
  storeUpdateBannerDismissedHead,
  updateBannerAssistantReloadLabel,
  updateBannerCopy,
  updateBannerDismissLabel,
  updateBannerReloadLabel,
  updateBannerRestartHoldsForShellExit,
  updateBannerRestartLabel,
  updateBannerRestartReloadsDocument,
  updateBannerSwitchAndReloadLabel,
  updateBannerSwitchPendingLabel,
  updateBannerTriggerLabel,
  updatePreparingBannerActionLabel,
  updatePreparingBannerCopy,
} from "./updateBanner";
import {
  readLoadedReleaseId,
  resolvePageFreshnessAction,
  type PageFreshnessAction,
} from "./codeFreshnessAction";
import { fetchCodeFreshness, switchFrontendToActiveRelease } from "../api/runtime";
import { refreshUpdateFreshness, UPDATE_FRESHNESS_INTERVAL_MS, UPDATE_FRESHNESS_QUERY_OPTIONS, useUpdateFreshnessFocus } from "./updateFreshness";
import { useShellI18n } from "../i18n/useShellI18n";
import {
  collectBrowserMemorySnapshot,
  collectBrowserPageSnapshot,
  postBrowserTelemetry,
  setBrowserTelemetryStartupPending,
  shouldCaptureConsoleTelemetry,
  summarizeConsoleArgs,
  type BrowserTelemetryEventInput,
} from "./browserTelemetry";
import {
  applyRuntimeSummaryOutage,
  backendSystemTone,
  codeFreshnessCardOverride,
  deriveActiveWorkIndicator,
  deriveBackendSystemState,
  deriveFrontendSystemState,
  deriveRuntimeControllerState,
  deriveStartupDisconnectedState,
  deriveStartupLoadingState,
  deriveStartupProgressState,
  frontendSystemTone,
  pickPrimarySystemStatusCard,
  runtimeControllerTone,
  shouldRenderStartupOverlay,
  type ActiveWorkIndicatorItem,
  type SystemStatusCard,
  type SystemStatusTone,
} from "./systemStatus";
import { applyWorkbenchDocumentLanguage } from "./documentLanguage";
import { resolvePollingInterval, useBootStaggeredPollReady, useStartupWarmup } from "./pollingPolicy";
import { createReloadGracePromise, recoverFromBuiltAssetResourceError, recoverFromDynamicImportFetchError } from "./routeChunkRecovery";
import {
  isModifiedPrimaryNavClick,
  resolveUnmodifiedShellNavHref,
  shellNavAnchorFromEventTarget,
} from "./shellPrimaryNavClick";
import {
  readStoredWorkbenchTheme,
  subscribeStoredWorkbenchTheme,
  requestWorkbenchTheme,
  subscribeWorkbenchThemeSync,
  type WorkbenchTheme,
} from "./themePreference";
import {
  applyUiFontBasePx,
  readStoredUiFontBasePx,
  subscribeStoredUiFontBasePx,
} from "./uiFontPreference";
import { hydrateWorkbenchUiPreferencesSync, startWorkbenchUiPreferencesSync } from "./workbenchUiPreferencesSync";
import { WorkbenchStartupReadyContext } from "./workbenchStartupReady";
import { startWorkbenchWindowMemory } from "./workbenchWindowMemory";
import { isWorkbenchDomainEnabled } from "./workbenchContract";
import {
  appendReturnNavigationEntry,
  consumeReturnNavigationTarget,
  isMeaningfulRouteChange,
  parseReturnNavigationStack,
  resolveReturnTarget,
  serializeReturnNavigationStack,
  type ReturnNavigationEntry,
} from "./navigationReturn";
import {
  allowNextWorkbenchWindowUnload,
  applyBeforeUnloadProjectCloseGuard,
  buildProjectWindowCloseBlockedTelemetry,
  clearPendingWorkbenchWindowCloseIntent,
  consumePendingWorkbenchWindowCloseIntent,
  consumeNextWorkbenchWindowUnloadAllowance,
  hasRecentControlledProjectLifecycleOperation,
  isElectronDesktopShell,
  isWorkbenchRefreshShortcut,
  markControlledProjectLifecycleOperation,
  projectWindowCloseGuardMessage,
  prepareWorkbenchWindowCloseIntent,
  shouldArmBrowserProjectCloseGuard,
  shouldBlockWorkbenchWindowClose,
} from "./projectCloseGuard";
import { followServingRelease } from "./frontendBuildProbe";
import { useStableBeforeUnload } from "./useStableBeforeUnload";
import { VStatusChip, type VStatusTone } from "../components/vui/aesthetic/VStatusChip";
import { VButton } from "../components/vui/primitives/VButton";
import { VIconButton } from "../components/vui/primitives/VIconButton";
import { VPopover } from "../components/vui/primitives/VPopover";
import { VRouteLinkButton } from "../components/vui/primitives/VRouteLinkButton";
import { MobilePairingTopBarEntry } from "../routes/mobile/MobilePairingTopBarEntry";
import { PlatformVersionBadge } from "./PlatformVersionBadge";
import { getPageInstanceId } from "./pageInstance";
import { useShellStore } from "../store/shellStore";
import styles from "./AppShell.styles";
import { runtimeSummaryInterval, shareRuntimeSummaryIfOnlyVolatileChanged } from "./runtimeSummaryQueryShare";
import { useChatStartupPrefetch } from "./useChatStartupPrefetch";
import { useChatRouteSelection } from "../routes/chat/useChatRouteSelection";
import { TASK_CENTER_HREF } from "../routes/chat/chatSelectionProjection";
import { CompanionDesktopAttention } from "../routes/companions/CompanionDesktopAttention";
import { SpecialistAgentMenu } from "./SpecialistAgentMenu";
import { HumanAttentionNotifier } from "../routes/personalAssistant/HumanAttentionNotifier";
import { OperationNotificationsButton } from "./OperationNotificationsButton";
import { WorkbenchConnectionNotice } from "./WorkbenchConnectionNotice";
import { connectionNoticeVisible, EMPTY_HEALTH_FAILURE_STREAK, nextHealthFailureStreak } from "./connectionHealthStreak";
import { waitForRestartedBackend } from "./workbenchRestartReadiness";

const ShellProjectUtilities = lazy(() => import("./ShellProjectUtilities").then((module) => ({ default: module.ShellProjectUtilities })));
const LazyAppShellSettingsMenu = lazy(() =>
  import("./AppShellSettingsMenu")
    .then((module) => ({ default: module.AppShellSettingsMenu }))
    .catch((error) => {
      if (recoverFromDynamicImportFetchError(error, globalThis.window, postBrowserTelemetry)) {
        // A recovery reload was requested; stay pending through the grace
        // window (the reload may still tear down this document) and then
        // surface the original error instead of suspending the menu forever.
        return createReloadGracePromise<{ default: typeof import("./AppShellSettingsMenu").AppShellSettingsMenu }>(error, {
          onDegrade: (degradedError) => {
            postBrowserTelemetry({
              phase: "recovery",
              eventCode: "browser.appshell_settings_menu_recovery.reload_vetoed",
              message: "Settings menu chunk recovery reload did not take effect; surfacing the load error.",
              level: "error",
              fields: {
                pathname: typeof window === "undefined" ? "" : window.location.pathname,
                errorMessage: degradedError instanceof Error ? degradedError.message : String(degradedError ?? ""),
              },
            });
          },
        });
      }
      throw error;
    }),
);

/** Prefix-active match for primary shell routes (/agents covers /agents/prompts). */
export function isShellPrimaryNavActive(pathname: string, to: string): boolean {
  const path = String(pathname || "").trim() || "/";
  const target = String(to || "").trim() || "/";
  if (target === "/") {
    return path === "/";
  }
  return path === target || path.startsWith(`${target}/`);
}

function systemToneToStatus(tone: SystemStatusTone): VStatusTone {
  if (tone === "running") return "success";
  if (tone === "caution") return "warning";
  if (tone === "failed") return "danger";
  return "neutral";
}

function systemToneToDotClass(tone: SystemStatusTone): string {
  if (tone === "running") return styles.status_running;
  if (tone === "caution") return styles.status_caution;
  if (tone === "failed") return styles.status_failed;
  return styles.status_muted;
}

function shellPrimaryNavClass(pathname: string, to: string) {
  return isShellPrimaryNavActive(pathname, to)
    ? `${styles.navLink} ${styles.navLinkActive}`
    : styles.navLink;
}

function shellMobileNavClass(pathname: string, to: string) {
  return isShellPrimaryNavActive(pathname, to)
    ? `${styles.mobileRouteLink} ${styles.mobileRouteLinkActive}`
    : styles.mobileRouteLink;
}

let chatRoutePreloadPromise: Promise<unknown> | null = null;
/** Soft hover/focus preload — cancelled if a hard click starts first, or by idle timeout path. */
let chatRouteSoftPreloadHandle: number | null = null;

function browserNowMs(): number {
  return typeof performance === "undefined" ? Date.now() : performance.now();
}

function browserElapsedMs(startedAt: number): number {
  return Math.max(0, Math.round(browserNowMs() - startedAt));
}

function cancelChatRouteSoftPreload() {
  if (chatRouteSoftPreloadHandle == null || typeof window === "undefined") {
    chatRouteSoftPreloadHandle = null;
    return;
  }
  const idleCancel = (window as Window & {
    cancelIdleCallback?: (handle: number) => void;
  }).cancelIdleCallback;
  if (typeof idleCancel === "function") {
    idleCancel(chatRouteSoftPreloadHandle);
  } else {
    window.clearTimeout(chatRouteSoftPreloadHandle);
  }
  chatRouteSoftPreloadHandle = null;
}

function startChatRoutePreloadImport(trigger: "pointerenter" | "focus" | "click") {
  if (chatRoutePreloadPromise) {
    return;
  }
  const startedAt = browserNowMs();
  // D1: warm chat dictionary packs alongside the route graph (soft preload).
  void import("../i18n/loadDictionaryDomains").then((module) => {
    module.prefetchDictionaryDomains(["chat"]);
  });
  chatRoutePreloadPromise = import("../routes/ChatCodingRoute")
    .then(() => {
      postBrowserTelemetry({
        phase: "navigation",
        eventCode: "browser.chat_route.preload_loaded",
        message: "Chat route preload loaded.",
        fields: {
          trigger,
          durationMs: browserElapsedMs(startedAt),
          pathname: window.location.pathname,
        },
      });
    })
    .catch((error: unknown) => {
      chatRoutePreloadPromise = null;
      postBrowserTelemetry({
        phase: "navigation",
        eventCode: "browser.chat_route.preload_failed",
        message: "Chat route preload failed.",
        level: "warning",
        fields: {
          trigger,
          durationMs: browserElapsedMs(startedAt),
          pathname: window.location.pathname,
          errorName: error instanceof Error ? error.name : typeof error,
        },
      });
    });
}

/**
 * Balanced preload (F1):
 * - click → hard immediate import of Chat route
 * - pointerenter/focus → soft idle (does not compete with first paint)
 */
function preloadChatRouteForNav(trigger: "pointerenter" | "focus" | "click") {
  if (typeof window === "undefined") {
    return;
  }
  const alreadyStarted = Boolean(chatRoutePreloadPromise);
  postBrowserTelemetry({
    phase: "navigation",
    eventCode: "browser.chat_route.preload_requested",
    message: "Chat route preload requested from navigation.",
    fields: {
      trigger,
      alreadyStarted,
      soft: trigger !== "click",
      pathname: window.location.pathname,
    },
  });
  if (alreadyStarted) {
    return;
  }

  if (trigger === "click") {
    cancelChatRouteSoftPreload();
    startChatRoutePreloadImport(trigger);
    return;
  }

  // Soft path: schedule once; do not stack multiple idle timers.
  if (chatRouteSoftPreloadHandle != null) {
    return;
  }
  const scheduleSoft = () => {
    chatRouteSoftPreloadHandle = null;
    if (chatRoutePreloadPromise) {
      return;
    }
    startChatRoutePreloadImport(trigger);
  };
  const idleRequest = (window as Window & {
    requestIdleCallback?: (callback: () => void, options?: { timeout: number }) => number;
  }).requestIdleCallback;
  if (typeof idleRequest === "function") {
    chatRouteSoftPreloadHandle = idleRequest(scheduleSoft, { timeout: 1_200 });
  } else {
    chatRouteSoftPreloadHandle = window.setTimeout(scheduleSoft, 250);
  }
}

type PrimaryRoutePreloadKey = "teams" | "companions" | "memory" | "agents";
type PrimaryRoutePreloadTrigger = "pointerenter" | "focus";

/**
 * Route chunk loaders live in router.tsx (single source of the dynamic import
 * specifiers) and are resolved through a dynamic import so the shell module
 * graph stays free of the router singleton (node-env source tests import
 * AppShell without a DOM; the router chunk is already in the entry graph, so
 * the lazy module lookup costs nothing at runtime).
 */
function routerRouteChunkLoaders(): Promise<typeof import("./router")> {
  return import("./router");
}

/** Same loaders the lazy route graph uses, so a preload warms the exact chunk the navigation consumes. */
const primaryRoutePreloadLoaders: Record<PrimaryRoutePreloadKey, () => Promise<() => Promise<unknown>>> = {
  teams: () => routerRouteChunkLoaders().then((module) => module.loadTeamsRouteChunk),
  companions: () => routerRouteChunkLoaders().then((module) => module.loadCompanionsRouteChunk),
  memory: () => routerRouteChunkLoaders().then((module) => module.loadMemoryRouteChunk),
  agents: () => routerRouteChunkLoaders().then((module) => module.loadAgentsRouteChunk),
};

const primaryRoutePreloadPromises: Partial<Record<PrimaryRoutePreloadKey, Promise<unknown> | null>> = {};
/** Soft hover/focus preload handles — one per route, never stacked. */
const primaryRouteSoftPreloadHandles: Partial<Record<PrimaryRoutePreloadKey, number | null>> = {};

function primaryRoutePreloadEventCode(key: PrimaryRoutePreloadKey, kind: "requested" | "loaded" | "failed"): string {
  return `browser.${key}_route.preload_${kind}`;
}

function cancelPrimaryRouteSoftPreload(key: PrimaryRoutePreloadKey) {
  const handle = primaryRouteSoftPreloadHandles[key];
  if (handle == null || typeof window === "undefined") {
    primaryRouteSoftPreloadHandles[key] = null;
    return;
  }
  const idleCancel = (window as Window & {
    cancelIdleCallback?: (handle: number) => void;
  }).cancelIdleCallback;
  if (typeof idleCancel === "function") {
    idleCancel(handle);
  } else {
    window.clearTimeout(handle);
  }
  primaryRouteSoftPreloadHandles[key] = null;
}

function startPrimaryRoutePreloadImport(key: PrimaryRoutePreloadKey, trigger: PrimaryRoutePreloadTrigger) {
  if (primaryRoutePreloadPromises[key]) {
    return;
  }
  const startedAt = browserNowMs();
  primaryRoutePreloadPromises[key] = loadPrimaryRouteChunk(primaryRoutePreloadLoaders[key])
    .then(() => {
      postBrowserTelemetry({
        phase: "navigation",
        eventCode: primaryRoutePreloadEventCode(key, "loaded"),
        message: `${key} route preload loaded.`,
        fields: {
          trigger,
          durationMs: browserElapsedMs(startedAt),
          pathname: window.location.pathname,
        },
      });
    })
    .catch((error: unknown) => {
      // Clear the memo so a later trigger can retry the fetch.
      primaryRoutePreloadPromises[key] = null;
      postBrowserTelemetry({
        phase: "navigation",
        eventCode: primaryRoutePreloadEventCode(key, "failed"),
        message: `${key} route preload failed.`,
        level: "warning",
        fields: {
          trigger,
          durationMs: browserElapsedMs(startedAt),
          pathname: window.location.pathname,
          errorName: error instanceof Error ? error.name : typeof error,
        },
      });
    });
}

/**
 * Generalized chat-style F1 preload for the non-chat primary nav entries:
 * pointerenter/focus → soft idle chunk import (does not compete with first
 * paint). Clicks navigate directly; React.lazy consumes the warmed chunk.
 */
function preloadPrimaryRouteChunkForNav(key: PrimaryRoutePreloadKey, trigger: PrimaryRoutePreloadTrigger) {
  if (typeof window === "undefined") {
    return;
  }
  const alreadyStarted = Boolean(primaryRoutePreloadPromises[key]);
  postBrowserTelemetry({
    phase: "navigation",
    eventCode: primaryRoutePreloadEventCode(key, "requested"),
    message: `${key} route preload requested from navigation.`,
    fields: {
      trigger,
      alreadyStarted,
      soft: true,
      pathname: window.location.pathname,
    },
  });
  if (alreadyStarted) {
    return;
  }

  // Soft path: schedule once; do not stack multiple idle timers.
  if (primaryRouteSoftPreloadHandles[key] != null) {
    return;
  }
  const scheduleSoft = () => {
    primaryRouteSoftPreloadHandles[key] = null;
    if (primaryRoutePreloadPromises[key]) {
      return;
    }
    startPrimaryRoutePreloadImport(key, trigger);
  };
  const idleRequest = (window as Window & {
    requestIdleCallback?: (callback: () => void, options?: { timeout: number }) => number;
  }).requestIdleCallback;
  if (typeof idleRequest === "function") {
    primaryRouteSoftPreloadHandles[key] = idleRequest(scheduleSoft, { timeout: 1_200 });
  } else {
    primaryRouteSoftPreloadHandles[key] = window.setTimeout(scheduleSoft, 250);
  }
}

type SettingsPreloadTarget = "settings-menu" | "config-route";
type SettingsPreloadTrigger = "pointerenter" | "focus" | "open";

const settingsPreloadPromises: Partial<Record<SettingsPreloadTarget, Promise<unknown> | null>> = {};
/** Soft hover/focus preload — cancelled when the popover opens (hard path). */
let settingsSoftPreloadHandle: number | null = null;

function cancelSettingsSoftPreload() {
  if (settingsSoftPreloadHandle == null || typeof window === "undefined") {
    settingsSoftPreloadHandle = null;
    return;
  }
  const idleCancel = (window as Window & {
    cancelIdleCallback?: (handle: number) => void;
  }).cancelIdleCallback;
  if (typeof idleCancel === "function") {
    idleCancel(settingsSoftPreloadHandle);
  } else {
    window.clearTimeout(settingsSoftPreloadHandle);
  }
  settingsSoftPreloadHandle = null;
}

function startSettingsPreloadImport(trigger: SettingsPreloadTrigger, target: SettingsPreloadTarget) {
  if (settingsPreloadPromises[target]) {
    return;
  }
  const startedAt = browserNowMs();
  // "../routes/ConfigRoute" is the same module the lazy route graph imports,
  // so preloading here warms the exact chunk "全部设置" navigates to.
  const chunkImport = target === "settings-menu"
    ? import("./AppShellSettingsMenu")
    : import("../routes/ConfigRoute");
  settingsPreloadPromises[target] = chunkImport
    .then(() => {
      postBrowserTelemetry({
        phase: "navigation",
        eventCode: "browser.settings_menu.preload_loaded",
        message: "Settings surface preload loaded.",
        fields: {
          trigger,
          target,
          durationMs: browserElapsedMs(startedAt),
          pathname: window.location.pathname,
        },
      });
    })
    .catch((error: unknown) => {
      // Clear the memo so a later trigger can retry the fetch.
      settingsPreloadPromises[target] = null;
      postBrowserTelemetry({
        phase: "navigation",
        eventCode: "browser.settings_menu.preload_failed",
        message: "Settings surface preload failed.",
        level: "warning",
        fields: {
          trigger,
          target,
          durationMs: browserElapsedMs(startedAt),
          pathname: window.location.pathname,
          errorName: error instanceof Error ? error.name : typeof error,
        },
      });
    });
}

/**
 * Balanced preload for the settings chain (mirrors the chat route F1 pattern):
 * - gear pointerenter/focus → soft idle import of the settings menu chunk
 * - popover open (covers touch/no-hover direct clicks) → hard import of the
 *   settings menu chunk plus the config route chunk behind "全部设置".
 */
function preloadSettingsSurfaceChunk(
  trigger: SettingsPreloadTrigger,
  target: SettingsPreloadTarget,
  options: { soft?: boolean } = {},
) {
  if (typeof window === "undefined") {
    return;
  }
  const soft = options.soft === true;
  const alreadyStarted = Boolean(settingsPreloadPromises[target]);
  postBrowserTelemetry({
    phase: "navigation",
    eventCode: "browser.settings_menu.preload_requested",
    message: "Settings surface preload requested.",
    fields: {
      trigger,
      target,
      alreadyStarted,
      soft,
      pathname: window.location.pathname,
    },
  });
  if (alreadyStarted) {
    return;
  }

  if (!soft) {
    cancelSettingsSoftPreload();
    startSettingsPreloadImport(trigger, target);
    return;
  }

  // Soft path: schedule once; do not stack multiple idle timers.
  if (settingsSoftPreloadHandle != null) {
    return;
  }
  const scheduleSoft = () => {
    settingsSoftPreloadHandle = null;
    if (settingsPreloadPromises[target]) {
      return;
    }
    startSettingsPreloadImport(trigger, target);
  };
  const idleRequest = (window as Window & {
    requestIdleCallback?: (callback: () => void, options?: { timeout: number }) => number;
  }).requestIdleCallback;
  if (typeof idleRequest === "function") {
    settingsSoftPreloadHandle = idleRequest(scheduleSoft, { timeout: 1_200 });
  } else {
    settingsSoftPreloadHandle = window.setTimeout(scheduleSoft, 250);
  }
}

type RouteLocationLike = {
  pathname: string;
  search: string;
  hash: string;
};

type WorkbenchShellStyle = CSSProperties & {
  "--workbench-theme-background-image"?: string;
};

type ThemeBackgroundReadability = "soft" | "standard" | "strong";

export function syncWorkbenchThemeRoot(theme: WorkbenchTheme): () => void {
  if (typeof document === "undefined") {
    return () => undefined;
  }
  const root = document.documentElement;
  const previousTheme = root.dataset.theme;
  const previousColorScheme = root.style.colorScheme;
  root.dataset.theme = theme;
  root.style.colorScheme = theme;
  return () => {
    if (previousTheme === undefined) {
      delete root.dataset.theme;
    } else {
      root.dataset.theme = previousTheme;
    }
    root.style.colorScheme = previousColorScheme;
  };
}

function configThemeBackgroundImageUrl(summary: ConfigBootstrap | undefined): string {
  const value = summary?.themeBackgroundImageUrl;
  const url = typeof value === "string" ? value.trim() : "";
  if (!url.startsWith("/api/config/theme-background-image/")) {
    return "";
  }
  return url;
}

function configThemeBackgroundReadability(
  summary: ConfigBootstrap | undefined,
  hasBackgroundImage: boolean,
): ThemeBackgroundReadability {
  if (!hasBackgroundImage) {
    return "standard";
  }
  const value = summary?.themeBackgroundReadability;
  if (value === "soft" || value === "standard" || value === "strong") {
    return value;
  }
  return "standard";
}

export function routeLocationKey(location: RouteLocationLike): string {
  return `${location.pathname || "/"}${location.search || ""}${location.hash || ""}`;
}

const API_FAILURE_TELEMETRY_THROTTLE_MS = 15_000;
const API_FAILURE_BACKGROUND_METHODS = new Set(["GET", "HEAD"]);
const BROWSER_MEMORY_SAMPLE_INTERVAL_MS = 30_000;
const PAGEHIDE_NETWORK_FAILURE_SUPPRESSION_MS = 2_500;
const RETURN_NAVIGATION_STACK_STORAGE_KEY = "vibelution:return-navigation-stack";

function readStoredReturnNavigationStack(): ReturnNavigationEntry[] {
  if (typeof window === "undefined") {
    return [];
  }
  try {
    return parseReturnNavigationStack(window.sessionStorage.getItem(RETURN_NAVIGATION_STACK_STORAGE_KEY));
  } catch {
    return [];
  }
}

function writeStoredReturnNavigationStack(stack: ReturnNavigationEntry[]) {
  if (typeof window === "undefined") {
    return;
  }
  try {
    window.sessionStorage.setItem(RETURN_NAVIGATION_STACK_STORAGE_KEY, serializeReturnNavigationStack(stack));
  } catch {
    // Session storage may be unavailable in restricted browser modes; the in-memory stack still works.
  }
}

function routeLocationFromRouter(location: RouteLocationLike): RouteLocationLike {
  return {
    pathname: location.pathname,
    search: location.search || "",
    hash: location.hash || "",
  };
}

export function shouldSuppressApiFailureTelemetry(
  failure: FetchJsonFailureReport,
  options: {
    shutdownRequested: boolean;
    restartRequested?: boolean;
    runtimeControllerState: string;
    visibilityState?: DocumentVisibilityState | string;
    pagehideAtMs?: number;
    nowMs?: number;
  },
): boolean {
  const {
    shutdownRequested,
    restartRequested,
    runtimeControllerState,
    visibilityState,
    pagehideAtMs,
    nowMs = Date.now(),
  } = options;
  if (shutdownRequested || restartRequested || runtimeControllerState === "closing") {
    return true;
  }
  if (
    failure.failureKind === "network" &&
    API_FAILURE_BACKGROUND_METHODS.has(failure.method.toUpperCase()) &&
    typeof pagehideAtMs === "number" &&
    pagehideAtMs > 0 &&
    nowMs >= pagehideAtMs &&
    nowMs - pagehideAtMs <= PAGEHIDE_NETWORK_FAILURE_SUPPRESSION_MS
  ) {
    return true;
  }
  if (
    failure.failureKind === "network" &&
    API_FAILURE_BACKGROUND_METHODS.has(failure.method.toUpperCase()) &&
    (visibilityState === "hidden" || visibilityState === "prerender")
  ) {
    return true;
  }
  return failure.status === 403
    && (failure.endpoint === "/api/control-token" || failure.endpoint === "/api/runtime/browser-telemetry");
}

export function shouldThrottleApiFailureTelemetry(
  failure: FetchJsonFailureReport,
  state: Map<string, number>,
  nowMs = Date.now(),
  windowMs = API_FAILURE_TELEMETRY_THROTTLE_MS,
): boolean {
  const key = [
    failure.method.toUpperCase(),
    failure.endpoint,
    failure.failureKind,
    failure.status ?? "network",
  ].join(" ");
  const previous = state.get(key);
  if (previous !== undefined && nowMs - previous < windowMs) {
    return true;
  }
  state.set(key, nowMs);
  for (const [entryKey, seenAt] of state) {
    if (nowMs - seenAt > windowMs * 4) {
      state.delete(entryKey);
    }
  }
  return false;
}

export function apiFailureTelemetryEventCode(failure: FetchJsonFailureReport): string {
  const endpoint = failure.endpoint.split(/[?#]/, 1)[0];
  if (endpoint === "/api/config/discover-models") {
    return failure.failureKind === "network" ? "config.model_discovery.network_error" : "config.model_discovery.failed";
  }
  return failure.failureKind === "network" ? "browser.api.network_error" : "browser.api.request_failed";
}

export function apiFailureTelemetryLevel(failure: FetchJsonFailureReport): BrowserTelemetryEventInput["level"] {
  const endpoint = failure.endpoint.split(/[?#]/, 1)[0];
  if (endpoint === "/api/config/discover-models" && failure.failureKind === "http" && failure.status !== null && failure.status < 500) {
    return "warning";
  }
  return "error";
}

export function buildShutdownRequestedTelemetry(): BrowserTelemetryEventInput {
  return {
    phase: "shutdown",
    eventCode: "browser.user_action.shutdown_requested",
    message: "User requested workbench shutdown.",
    level: "info",
    fields: {
      action: "shutdown",
      source: "app_shell",
    },
  };
}

export function buildRestartRequestedTelemetry(): BrowserTelemetryEventInput {
  return {
    phase: "restart",
    eventCode: "browser.user_action.restart_requested",
    message: "User requested workbench restart.",
    level: "info",
    fields: {
      action: "restart",
      source: "app_shell",
    },
  };
}

export function buildShutdownRequestUnconfirmedTelemetry(errorMessage: string): BrowserTelemetryEventInput {
  return {
    phase: "shutdown",
    eventCode: "browser.user_action.shutdown_request_unconfirmed",
    message: "Shutdown confirmation was not received; keeping pending shutdown feedback.",
    level: "warning",
    fields: {
      action: "shutdown",
      source: "app_shell",
      errorMessage,
    },
  };
}

export function buildRestartRequestUnconfirmedTelemetry(
  errorMessage: string,
  reason?: string,
): BrowserTelemetryEventInput {
  return {
    phase: "restart",
    eventCode: "browser.user_action.restart_request_unconfirmed",
    message: "Restart confirmation was not received; the local wait has ended.",
    level: "warning",
    fields: {
      action: "restart",
      source: "app_shell",
      errorMessage,
      ...(reason ? { reason } : {}),
    },
  };
}

type LifecycleControlAction = "shutdown" | "force_shutdown" | "restart";

type LifecycleControlResponseLike = {
  accepted?: boolean;
  completed?: boolean;
  commandId?: string;
  message?: string;
  operation?: string;
};

export function buildLifecycleControlResponseTelemetry(
  action: LifecycleControlAction,
  response: LifecycleControlResponseLike,
): BrowserTelemetryEventInput {
  const accepted = response.accepted !== false;
  const phase = action === "restart" ? "restart" : "shutdown";
  const suffix = accepted ? "accepted" : "rejected";
  return {
    phase,
    eventCode: `browser.user_action.${action}_request_${suffix}`,
    message: accepted
      ? "Launcher accepted the lifecycle control request."
      : "Launcher rejected the lifecycle control request.",
    level: accepted ? "info" : "warning",
    fields: {
      action,
      source: "app_shell",
      accepted,
      completed: Boolean(response.completed),
      commandId: String(response.commandId || ""),
      operation: String(response.operation || ""),
      responseMessage: String(response.message || ""),
    },
  };
}

export function shutdownRequestUnconfirmedBody(lang: string): string {
  return lang === "en"
    ? "The close flow has started, but this window did not receive a final confirmation yet. The workbench is still checking the runtime state."
    : "关闭流程已经开始，但这个窗口还没有收到最终确认。工作台正在继续检查运行状态。";
}

export function restartRequestUnconfirmedBody(lang: string): string {
  return lang === "en"
    ? "No final restart confirmation was received. Close this notice to check the workbench status."
    : "没有收到重启的最终确认。可关闭此提示查看工作台当前状态。";
}

export function restartRequestNotDeliveredBody(lang: string): string {
  return lang === "en"
    ? "The restart request did not reach the desktop control channel. Restart from the launcher panel or the system tray, or retry from the launcher panel."
    : "重启请求没有送达桌面控制通道。请从启动器面板或系统托盘发起重启，或在启动器面板重试。";
}

export function restartActiveWorkBlockedMessage(lang: string, activeWorkLabels: string): string {
  const details = activeWorkLabels.trim();
  if (lang === "en") {
    return [
      "The running backend still rejected this restart under its active-work guard (HTTP 409).",
      details ? `Affected work: ${details}` : "",
      "Close this notice to retry.",
    ].filter(Boolean).join("\n\n");
  }
  return [
    "当前运行中的后端仍按活动任务保护规则拒绝了这次重启（HTTP 409）。",
    details ? `受影响任务：${details}` : "",
    "关闭此提示后可以重试。",
  ].filter(Boolean).join("\n\n");
}

export function restartActiveWorkNoticeMessage(lang: string, activeWorkLabels: string): string {
  const details = activeWorkLabels.trim();
  if (lang === "en") {
    return [
      "Restarting will interrupt current tasks and preserve their saved records. After startup, you can return to the session to review the saved progress and continue.",
      details ? `Affected work: ${details}` : "",
    ].filter(Boolean).join("\n\n");
  }
  return [
    "重启会中断当前任务并保存已有记录；启动后可回到会话查看记录并继续。",
    details ? `受影响任务：${details}` : "",
  ].filter(Boolean).join("\n\n");
}

function restartDetailWithActiveWorkNotice(detail: string, notice: string): string {
  return notice ? `${detail}\n\n${notice}` : detail;
}

export function shutdownActiveWorkBlockedMessage(lang: string, activeWorkDetails: string): string {
  const details = activeWorkDetails.trim();
  if (lang === "en") {
    return [
      "Vibelution cannot close while work is still running.",
      details ? `Running now: ${details}` : "",
      "Wait for the task to finish or stop it first.",
    ].filter(Boolean).join("\n\n");
  }
  return [
    "有进行中的任务，无法关闭 Vibelution。",
    details ? `正在运行：${details}` : "",
    "请等待任务完成，或先停止任务。",
  ].filter(Boolean).join("\n\n");
}

export function shutdownLocallyCompleteBody(lang: string): string {
  return lang === "en"
    ? "The backend is no longer reachable, so the close flow has already passed the point where this window can receive a final confirmation. You can close this remaining window."
    : "后端已经不可达，关闭流程已经越过这个窗口能收到最终确认的阶段。可以直接关闭这个残留窗口。";
}

export function buildShutdownLocallyCompleteTelemetry(reason: string): BrowserTelemetryEventInput {
  return {
    phase: "shutdown",
    eventCode: "browser.user_action.shutdown_locally_completed",
    message: "Shutdown was inferred locally after the backend became unreachable.",
    level: "info",
    fields: {
      action: "shutdown",
      source: "app_shell",
      reason,
    },
  };
}

function workbenchUpdateScope(snapshot: RuntimeSummary | undefined) {
  if (!snapshot) return null;
  const active = deriveActiveWorkIndicator(snapshot);
  const runs = active?.items.map(item => [item.kind, item.runId, item.href]).sort() ?? [];
  const tasks = countedRuntimeTasks(active, snapshot.runtimeTasks?.running ?? []).map(task => task.taskId).sort();
  return JSON.stringify([active?.count ?? 0, runs, tasks]);
}

function isFrontendOrphanedWorkbench(workbench: RuntimeSummary["workbench"] | null | undefined): boolean {
  const lifecycleConsistency = String(workbench?.lifecycleConsistency ?? "").trim().toLowerCase();
  return Boolean(workbench?.frontendOrphaned) || lifecycleConsistency === "orphaned_browser";
}

function isShutdownResidualFrontendFailure(workbench: RuntimeSummary["workbench"] | null | undefined): boolean {
  if (workbench?.desiredState !== "closed" || workbench?.phase !== "failed") {
    return false;
  }
  if (isFrontendOrphanedWorkbench(workbench)) {
    return true;
  }
  const failureMessage = String(workbench?.failureMessage ?? "").trim().toLowerCase();
  return failureMessage.includes("frontend window is still open")
    || failureMessage.includes("no backend service is reachable");
}

export function shouldTreatShutdownAsLocallyComplete({
  shutdownRequested,
  backendState,
  backendUnavailable,
  runtimeSummaryUnavailable,
  workbench,
}: {
  shutdownRequested: boolean;
  backendState: string;
  backendUnavailable?: boolean;
  runtimeSummaryUnavailable: boolean;
  workbench?: RuntimeSummary["workbench"] | null;
}): boolean {
  if (!shutdownRequested) {
    return false;
  }
  if (isFrontendOrphanedWorkbench(workbench)) {
    return true;
  }
  if (isShutdownResidualFrontendFailure(workbench)) {
    return true;
  }
  return (backendState === "offline" || Boolean(backendUnavailable)) && runtimeSummaryUnavailable;
}

export function AppShell() {
  const { lang, t, statusLabel } = useShellI18n();
  const queryClient = useQueryClient();
  const location = useLocation();
  useChatStartupPrefetch({ queryClient, pathname: location.pathname, search: location.search });
  // Router context still updates Outlet; shell polling must not recreate its element.
  const routeContent = useMemo(() => <Outlet />, []);
  const chatRoute = useChatRouteSelection();
  const navigate = useNavigate();
  const navigationType = useNavigationType();
  const { request: requestLifecycle } = useWorkbenchLifecycleActions("app_shell");
  const [shutdownOpen, setShutdownOpen] = useState(false);
  const [shutdownTitle, setShutdownTitle] = useState("");
  const [shutdownDetail, setShutdownDetail] = useState("");
  const [shutdownSettled, setShutdownSettled] = useState(false);
  const [shutdownRequested, setShutdownRequested] = useState(false);
  const [restartRequested, setRestartRequested] = useState(false);
  const [lifecycleAction, setLifecycleAction] = useState<"shutdown" | "restart" | "">("");
  const [lifecycleCommandId, setLifecycleCommandId] = useState("");
  const [lifecycleCancelPending, setLifecycleCancelPending] = useState(false);
  const projectUtilities = useProjectUtilityRail();
  const [compactProjectUtilities, setCompactProjectUtilities] = useState(() => typeof window !== "undefined" && window.innerWidth <= 1050);
  useEffect(() => {
    if (!window.matchMedia) return;
    const media = window.matchMedia("(max-width: 1050px)");
    const update = () => setCompactProjectUtilities(media.matches);
    update(); media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);
  const projectUtilityFallback = projectUtilities.opened && !projectUtilities.hosted;
  const projectUtilityOverlay = compactProjectUtilities || location.pathname.startsWith("/finance") || location.pathname === "/chat";
  const [utilityOpen, setUtilityOpen] = useState(false);
  const [activeWorkOpen, setActiveWorkOpen] = useState(false);
  const [mobileNavigationOpen, setMobileNavigationOpen] = useState(false);
  const desktopShell = useMemo(() => isElectronDesktopShell(), []);
  const [theme, setTheme] = useState(() => readStoredWorkbenchTheme());
  const [themeSyncState, setThemeSyncState] = useState<"applied" | "local" | "conflict" | "unknown" | "unavailable">("applied");
  const [themePending, setThemePending] = useState(false);
  const themeGate = useRef(false);
  const [frontendVisible, setFrontendVisible] = useState(
    () => (typeof document === "undefined" ? true : document.visibilityState === "visible"),
  );
  const [frontendOnline, setFrontendOnline] = useState(
    () => (typeof navigator === "undefined" ? true : navigator.onLine),
  );
  const [frontendRefreshRequested, setFrontendRefreshRequested] = useState(false);
  const [shellStartupDataReady, setShellStartupDataReady] = useState(false);
  const [routeStartupSettled, setRouteStartupSettled] = useState(false);
  const [shellBackgroundReady, setShellBackgroundReady] = useState(false);
  const shellOptionalReadyRef = useRef(false);
  const reportRouteStartupReady = useCallback(() => setRouteStartupSettled(true), []);
  const [updateBannerDismissedHead, setUpdateBannerDismissedHead] = useState(readStoredUpdateBannerDismissedHead);
  // Release identity of the document this tab is running: the injected meta,
  // or the first health answer when the shell carries no meta (older backend).
  const [metaLoadedRelease] = useState(() => readLoadedReleaseId());
  const [fallbackLoadedRelease, setFallbackLoadedRelease] = useState("");
  // Reload notices stay session-local: a refresh re-evaluates from scratch and
  // the dismissal must not outlive the page it belonged to.
  const [reloadNoticeDismissed, setReloadNoticeDismissed] = useState(false);
  // Assistant-host reload banner: same session-local dismissal rule, plus the
  // pending/busy/failed click state for the explicit "重载个人助理" button.
  const [assistantReloadNoticeDismissed, setAssistantReloadNoticeDismissed] = useState(false);
  const [assistantReloadState, setAssistantReloadState] = useState<"idle" | "pending" | "busy" | "failed">("idle");
  const [switchAndReloadState, setSwitchAndReloadState] = useState<"idle" | "pending" | "needsRestart">("idle");
  const [returnNavigationStack, setReturnNavigationStack] = useState(() => readStoredReturnNavigationStack());
  const shutdownPromiseRef = useRef<Promise<void> | null>(null);
  const restartPromiseRef = useRef<Promise<void> | null>(null);
  const restartCompletionDismissTimerRef = useRef<number | null>(null);
  // True from "重启更新" until this document reloads. The workbench snapshot
  // stays "open and healthy" for the whole request, so it must not count as
  // a finished restart.
  const restartWaitsForDocumentReloadRef = useRef(false);
  // "preparing" covers the update transaction (builds happen before any
  // switch); "switching" starts only after an update request was accepted.
  const restartPhaseRef = useRef<"idle" | "preparing" | "switching" | "restarting">("idle");
  const [restartPhase, setRestartPhase] = useState<"idle" | "preparing" | "switching" | "restarting">("idle");
  const lifecycleRequestSeqRef = useRef(0);
  const lifecycleOverlayDismissedRef = useRef(false);


  const shutdownLocalCompletionLoggedRef = useRef(false);
  const telemetrySeqRef = useRef(0);
  const pageInstanceIdRef = useRef(getPageInstanceId());
  const startupWarmupTelemetryStateRef = useRef<"active" | "inactive" | null>(null);
  const apiFailureTelemetrySeenRef = useRef(new Map<string, number>());
  const pagehideAtMsRef = useRef(0);
  const previousReturnLocationRef = useRef<RouteLocationLike>(routeLocationFromRouter(location));
  const suppressNextReturnStackPushRef = useRef(false);
  const configQuery = useQuery({
    queryKey: queryKeys.configPublic(),
    queryFn: ({ signal }) => fetchConfigBootstrap({ signal }),
  });
  const currentInstanceQuery = useQuery({
    queryKey: queryKeys.launcherCurrentInstance(),
    queryFn: ({ signal }) => getCurrentInstanceIdentity({ signal }),
    staleTime: 15_000,
  });
  const workbenchWindowTitle = currentInstanceWindowTitle("workbench", currentInstanceQuery.data);
  const themeBackgroundImageUrl = configThemeBackgroundImageUrl(configQuery.data);
  const themeBackgroundReadability = configThemeBackgroundReadability(
    configQuery.data,
    Boolean(themeBackgroundImageUrl),
  );
  const shellStyle = useMemo<WorkbenchShellStyle | undefined>(
    () => ({
      ...(themeBackgroundImageUrl
        ? { "--workbench-theme-background-image": `url(${JSON.stringify(themeBackgroundImageUrl)})` }
        : {}),
    }),
    [themeBackgroundImageUrl],
  );
  const shellStartupWarmupActive = useStartupWarmup(shellStartupDataReady);
  const shellPollingVisible = frontendVisible || shellStartupWarmupActive;
  // Chrome-only polls wait out the boot volley (see useBootStaggeredPollReady).
  const lifecycleControlActive = shutdownOpen || shutdownRequested || restartRequested;
  const runtimeRefetchInterval = resolvePollingInterval(
    shellPollingVisible,
    lifecycleControlActive ? 1_000 : 5_000,
    {
      backgroundMs: lifecycleControlActive ? 1_000 : 30_000,
      force: lifecycleControlActive,
    },
  );
  const backendRoutesPending = queryClient.getQueryData<BackendHealth>(queryKeys.backendHealth())?.routesReady === false;
  const backendHealthQuery = useQuery({
    queryKey: queryKeys.backendHealth(),
    queryFn: ({ signal }) =>
      fetchJsonWithTimeout<BackendHealth>("/api/health", {
        cache: "no-store",
        signal,
        // A hung backend must degrade to offline instead of pending forever.
        timeoutMs: BACKEND_HEALTH_TIMEOUT_MS,
      }),
    refetchInterval: (query) => query.state.data?.routesReady === false ? 1_000 : runtimeRefetchInterval,
    refetchIntervalInBackground: shellStartupWarmupActive || backendRoutesPending,
    staleTime: 0,
    retry: false,
    // Ignore fetchStatus churn so background health polls do not re-render the whole shell.
    notifyOnChangeProps: ["data", "error", "isError", "isPending", "isSuccess", "isRefetchError"],
  });
  // A single failed poll is a slow response, not a stopped workbench: the
  // notice waits for a repeated failure so one 8s timeout cannot cover the page.
  const backendHealthUnavailable = backendHealthQuery.isError || backendHealthQuery.isRefetchError;
  const healthFailureStreakRef = useRef(EMPTY_HEALTH_FAILURE_STREAK);
  healthFailureStreakRef.current = nextHealthFailureStreak(healthFailureStreakRef.current, {
    healthy: Boolean(backendHealthQuery.data) && !backendHealthUnavailable,
    errorAt: backendHealthQuery.errorUpdatedAt ?? 0,
  });
  // Older backends omit routesReady; preserve compatibility for those hosts.
  const shellOptionalReady = shellBackgroundReady && backendHealthQuery.data?.routesReady !== false;
  shellOptionalReadyRef.current = shellOptionalReady;
  const shellDeferredPollReady = useBootStaggeredPollReady(shellOptionalReady) && frontendVisible && !lifecycleControlActive;
  // Phase-1 shell ready depends only on config + health; runtime summary is a phase-2 enhancement.
  useEffect(() => {
    if (configQuery.data && backendHealthQuery.data) {
      setShellStartupDataReady(true);
    }
  }, [backendHealthQuery.data, configQuery.data]);
  // This is a document-start latch: later route switches do not stop background owners.
  // The root still needs HomeRedirect to choose its route; it cannot release
  // this latch before the chat route gets a chance to report startup readiness.
  useEffect(() => {
    if (shellStartupDataReady && location.pathname !== "/" && (location.pathname !== "/chat" || routeStartupSettled)) {
      setShellBackgroundReady(true);
    }
  }, [location.pathname, routeStartupSettled, shellStartupDataReady]);
  useEffect(() => {
    if (shellOptionalReady || configQuery.isError || backendHealthQuery.isError) {
      setBrowserTelemetryStartupPending(false);
    }
  }, [backendHealthQuery.isError, configQuery.isError, shellOptionalReady]);
  // Opening the gear popover is the hard trigger for the settings chunk chain:
  // it covers touch/no-hover devices that never fire pointerenter, and warms
  // the config route chunk so "全部设置" navigates with zero chunk wait.
  useEffect(() => {
    if (!utilityOpen) {
      return;
    }
    preloadSettingsSurfaceChunk("open", "settings-menu");
    preloadSettingsSurfaceChunk("open", "config-route");
  }, [utilityOpen]);
  const runtimeQuery = useQuery<RuntimeSummary>({
    queryKey: queryKeys.runtimeSummary(),
    queryFn: ({ signal }) =>
      fetchJsonWithTimeout<RuntimeSummary>("/api/runtime/summary", {
        signal,
        timeoutMs: RUNTIME_SUMMARY_TIMEOUT_MS,
      }),
    enabled: shellBackgroundReady || lifecycleControlActive || activeWorkOpen,
    refetchInterval: query => runtimeSummaryInterval(
      runtimeRefetchInterval, query.state.data,
      lifecycleControlActive || activeWorkOpen || shellStartupWarmupActive || Boolean(query.state.error),
    ),
    refetchIntervalInBackground: shellStartupWarmupActive,
    // Heartbeat-only field churn must not re-render the whole shell + route tree.
    structuralSharing: shareRuntimeSummaryIfOnlyVolatileChanged,
    // One retry absorbs transient blips, but a hung backend flips isError (the
    // half-dead warning) fast instead of eating the default retry+backoff wait;
    // health polls with retry:false every few seconds remain the recovery path.
    retry: 1,
    notifyOnChangeProps: ["data", "error", "isError", "isPending", "isSuccess", "isRefetchError"],
  });
  // Running-code freshness: compare the commit this backend was started from
  // with disk HEAD. Refetched on window focus + periodic poll; git reads are
  // lock-free (GIT_OPTIONAL_LOCKS=0) and cheap.
  const codeFreshnessQuery = useQuery<CodeFreshness>({
    ...UPDATE_FRESHNESS_QUERY_OPTIONS,
    queryKey: queryKeys.codeFreshness(),
    queryFn: ({ signal }) => fetchCodeFreshness({ signal }),
    enabled: shellDeferredPollReady,
    refetchInterval: resolvePollingInterval(shellPollingVisible, UPDATE_FRESHNESS_INTERVAL_MS),
    notifyOnChangeProps: ["data", "error", "isError", "isPending", "isSuccess", "isRefetchError"],
  });

  const launcherFreshnessQuery = useQuery({
    ...UPDATE_FRESHNESS_QUERY_OPTIONS,
    queryKey: queryKeys.launcherFreshness(),
    queryFn: getLauncherFreshness,
    enabled: shellDeferredPollReady && hasLauncherFreshnessBridge(),
    refetchInterval: resolvePollingInterval(shellPollingVisible, UPDATE_FRESHNESS_INTERVAL_MS),
    retry: false,
  });
  useUpdateFreshnessFocus(queryClient, shellDeferredPollReady);

  // Top-bar read-only badges: Git merge pressure and unseen agent broadcasts.
  // Both share existing endpoints with their owning pages and poll gently —
  // the git status cache is shared with /git, the bus badge reads a single
  // latest event against a localStorage cursor (see agentBroadcastBadge).
  // Staggered behind shellDeferredPollReady: these badges ride out the boot
  // request volley instead of racing the backend's startup warmup tasks.
  const shellGitStatusQuery = useQuery({
    queryKey: queryKeys.gitStatus(),
    queryFn: ({ signal }) => fetchGitStatus({ limit: 500, signal }),
    enabled: shellDeferredPollReady && location.pathname !== "/git",
    // The badge only reads counts/summary; a 5-minute cadence keeps it fresh
    // enough while a cold git-status scan costs seconds. Mutations invalidate.
    refetchInterval: resolvePollingInterval(shellPollingVisible, 300_000),
    refetchIntervalInBackground: false,
    staleTime: 30_000,
    notifyOnChangeProps: ["data", "error", "isError", "isPending", "isSuccess", "isRefetchError"],
  });
  // The visible panel already reads the timeline and reports its newest event.
  const noticesOpen = projectUtilities.opened && projectUtilities.selected && projectUtilities.model.activeId === "project_notices";
  const agentBroadcastLatestQuery = useQuery({
    queryKey: queryKeys.projectAgentBusLatestEvent(),
    queryFn: ({ signal }) => listProjectAgentBusTimeline(1, { signal }),
    enabled: shellDeferredPollReady && !noticesOpen,
    refetchInterval: resolvePollingInterval(shellPollingVisible, 60_000),
    refetchIntervalInBackground: false,
    staleTime: 30_000,
    notifyOnChangeProps: ["data", "error", "isError", "isPending", "isSuccess", "isRefetchError"],
  });
  const [agentBroadcastReadAtMs, setAgentBroadcastReadAtMs] = useState<number | null>(() => readStoredAgentBroadcastReadAtMs());
  useEffect(() => { if (projectUtilities.readAtMs > 0) setAgentBroadcastReadAtMs((current) => Math.max(current ?? 0, projectUtilities.readAtMs)); }, [projectUtilities.readAtMs]);
  const agentBroadcastLatestEvent = useMemo(() => {
    const events = agentBroadcastLatestQuery.data?.events;
    return events && events.length ? events[events.length - 1] : undefined;
  }, [agentBroadcastLatestQuery.data]);
  const agentBroadcastLatestEventMs = useMemo(
    () => agentBroadcastEventTimeMs(agentBroadcastLatestEvent),
    [agentBroadcastLatestEvent],
  );
  const agentBroadcastBadgeState = useMemo(
    () => resolveAgentBroadcastBadgeState(agentBroadcastLatestEventMs, agentBroadcastReadAtMs),
    [agentBroadcastLatestEventMs, agentBroadcastReadAtMs],
  );
  // First visit (no stored cursor): silently adopt the observed latest event
  // as the read baseline instead of flagging the whole broadcast history
  // unread — only events landing after the baseline light the bell.
  useEffect(() => {
    if (agentBroadcastBadgeState.adoptedBaseline) {
      storeAgentBroadcastReadAtMs(agentBroadcastBadgeState.cursorMs);
      setAgentBroadcastReadAtMs(agentBroadcastBadgeState.cursorMs);
    }
  }, [agentBroadcastBadgeState]);
  const agentBroadcastHasUnread = agentBroadcastBadgeState.unread;
  const agentBroadcastLabel = t("agentBroadcastLabel");
  const agentBroadcastTriggerLabel = agentBroadcastHasUnread
    ? `${agentBroadcastLabel}，${t("agentBroadcastUnread")}`
    : agentBroadcastLabel;
  const shellGitStatus = shellGitStatusQuery.data;
  const shellGitTriggerTitle = shellGitStatus?.available && shellGitStatus.summary
    ? `${t("navGit")}：${shellGitStatus.summary}`
    : t("navGit");
  const auxCenterLabel = lang === "en" ? "Background tasks" : "后台任务";


  useEffect(() => syncWorkbenchThemeRoot(theme), [theme]);
  useEffect(() => subscribeStoredWorkbenchTheme(setTheme), []);
  useEffect(() => subscribeWorkbenchThemeSync(setThemeSyncState), []);

  // Interface font size base: the index.html bootstrap already painted it
  // pre-CSS; re-apply once on mount and track settings/storage changes live
  // (same-window writes and cross-window storage events both land here).
  useEffect(() => {
    applyUiFontBasePx(document, readStoredUiFontBasePx());
    return subscribeStoredUiFontBasePx((px) => applyUiFontBasePx(document, px));
  }, []);

  // Project-local layout memory (port/origin stable) + F11/windowed size memory.
  useEffect(() => startWorkbenchUiPreferencesSync({ deferHydration: true }), []);
  useEffect(() => startWorkbenchWindowMemory({ canPersist: () => shellOptionalReadyRef.current }), []);
  useEffect(() => {
    if (shellOptionalReady) hydrateWorkbenchUiPreferencesSync();
  }, [shellOptionalReady]);

  useEffect(() => {
    const previous = previousReturnLocationRef.current;
    const current = routeLocationFromRouter(location);
    if (suppressNextReturnStackPushRef.current) {
      suppressNextReturnStackPushRef.current = false;
      previousReturnLocationRef.current = current;
      return;
    }
    if (isMeaningfulRouteChange(previous, current)) {
      setReturnNavigationStack((existing) => {
        const next = appendReturnNavigationEntry(existing, previous, current);
        writeStoredReturnNavigationStack(next);
        return next;
      });
    }
    previousReturnLocationRef.current = current;
  }, [location, navigationType]);

  const workbench = runtimeQuery.data?.workbench;
  // Capture the serving backend before a restart request so the reload waits
  // for the replacement PID, not the old one that is still draining work.
  const backendPidAtRestartRef = useRef(0);
  backendPidAtRestartRef.current = Number(backendHealthQuery.data?.pid || workbench?.backendPid || 0);
  const shutdownInFlight = workbench?.desiredState === "closed" && workbench?.observedState !== "closed";
  const chatEnabled = isWorkbenchDomainEnabled(configQuery.data, "chat");
  // Chat already has an in-place task center toggle in its session toolbar.
  const showTaskCenterLink = chatEnabled && location.pathname !== "/chat";
  const settingsLabel = lang === "en" ? "Settings" : "设置";
  const settingsAndToolsLabel = settingsLabel;
  const activeTasksLabel = lang === "en" ? "Active tasks" : "进行中的任务";
  const cancelShutdownLabel = lang === "en" ? "Cancel close" : "取消关闭";
  const cancelRestartLabel = lang === "en" ? "Cancel restart" : "取消重启";
  const closeLifecycleNoticeLabel = lang === "en" ? "Close notice" : "关闭提示";
  const cancellingLifecycleLabel = lang === "en" ? "Cancelling..." : "正在取消...";
  const returnNavigationTarget = useMemo(
    () => resolveReturnTarget(routeLocationFromRouter(location), returnNavigationStack),
    [location, returnNavigationStack],
  );
  const returnNavigationLabel = useMemo(() => {
    if (!returnNavigationTarget) {
      return "";
    }
    if (returnNavigationTarget.source === "explicit") {
      const raw = String(new URLSearchParams(location.search).get("returnLabel") || "").trim();
      if (raw && raw.length <= 80) {
        return raw;
      }
    }
    return lang === "en" ? "Back" : "返回";
  }, [lang, location.search, returnNavigationTarget]);
  const activePrimaryRouteLabel = useMemo(() => {
    const pathname = location.pathname;
    if (pathname.startsWith("/finance")) return lang === "en" ? "Investment assistant" : "炒股智能体";
    if (pathname.startsWith("/companions")) return t("navCompanions");
    if (pathname.startsWith("/chat")) return t("navChat");
    if (pathname.startsWith("/evolution/workspace")) return lang === "en" ? "Task improvement history" : "任务改进历史";
    if (pathname.startsWith("/teams")) return t("navTeams");
    if (pathname.startsWith("/platform-version")) return t("navPlatformVersion");
    if (pathname.startsWith("/kernel")) return lang === "zh" ? "运行诊断" : "Runtime diagnostics";
    if (pathname.startsWith("/memory")) return t("navMemory");
    if (pathname.startsWith("/agents/tools") || pathname.startsWith("/tools")) return t("navTools");
    if (pathname.startsWith("/agents/skills") || pathname.startsWith("/skills")) return t("navSkills");
    if (pathname.startsWith("/agents/prompts")) return t("navPrompts");
    if (pathname.startsWith("/agents")) return t("navAgents");
    if (pathname.startsWith("/config")) return t("navConfig");
    if (pathname.startsWith("/usage")) return t("navUsage");
    if (pathname.startsWith("/logs")) return t("navLogs");
    if (pathname.startsWith("/git")) return t("navGit");
    if (pathname.startsWith("/aux")) return auxCenterLabel;
    return workbenchWindowTitle;
  }, [auxCenterLabel, lang, location.pathname, t, workbenchWindowTitle]);
  const handleReturnNavigation = useCallback(() => {
    if (!returnNavigationTarget) {
      return;
    }
    const targetPath = returnNavigationTarget.path;
    suppressNextReturnStackPushRef.current = true;
    setReturnNavigationStack((current) => {
      const next = consumeReturnNavigationTarget(current, targetPath);
      writeStoredReturnNavigationStack(next);
      return next;
    });
    navigate(targetPath);
  }, [navigate, returnNavigationTarget]);
  const shutdownHeading = lang === "en" ? "Closing workbench" : "正在关闭工作台";
  const shutdownBody = lang === "en"
    ? "Please keep this window open. The runtime manager will close the backend and app window."
    : "请先保持这个窗口打开。运行时管理器会负责关闭后端和应用窗口。";
  const shutdownErrorBody = lang === "en"
    ? "The runtime manager could not close the workbench. Check the launcher and runtime-manager logs."
    : "运行时管理器没有成功关闭工作台。请检查 launcher 和 runtime-manager 日志。";
  const forceShutdownHeading = lang === "en" ? "Force closing workbench" : "正在强制关闭工作台";
  const forceShutdownBody = lang === "en"
    ? "The runtime manager is terminating the managed backend and app window."
    : "运行时管理器正在终止受管后端和工作台窗口。";
  const shutdownUnconfirmedBody = shutdownRequestUnconfirmedBody(lang);
  const shutdownLocallyCompleteTitle = lang === "en" ? "Workbench backend stopped" : "工作台后端已停止";
  const shutdownLocallyCompleteDetail = shutdownLocallyCompleteBody(lang);
  const restartHeading = lang === "en" ? "Restarting workbench" : "正在重启工作台";
  const updatePreparingTitle = lang === "en" ? "Preparing update" : "正在准备更新";
  const updatePreparingBody = lang === "en"
    ? "Building the latest interface and desktop app while this window stays usable. The workbench switches only after preparation finishes."
    : "正在构建最新界面和桌面程序，当前窗口保持可用。准备完成后才会切换工作台。";
  const restartSwitchingBody = lang === "en"
    ? "Preparation is complete. Switching to the new workbench now; this window reloads automatically once it is ready."
    : "更新已准备完成，正在切换工作台；新工作台就绪后这个窗口会自动重新加载。";
  const restartUnconfirmedTitle = lang === "en" ? "Restart not confirmed" : "重启未确认";
  const restartTimedOutTitle = lang === "en" ? "Restart timed out" : "重启超时";
  const restartTimedOutBody = lang === "en"
    ? "The updated workbench did not become ready in time. Your task records were saved; check the Launcher or retry."
    : "更新后的工作台没有在时限内就绪。任务记录已保存，请检查 Launcher 或重试。";
  const restartBody = lang === "en"
    ? "Please keep this window open. The runtime manager is stopping the old backend and starting a fresh workbench."
    : "请先保持这个窗口打开。运行时管理器正在停稳旧后端并重新拉起工作台。";
  const restartCompleteTitle = lang === "en" ? "Workbench restarted" : "工作台已重启";
  const restartCompleteBody = lang === "en"
    ? "The backend and app window are reachable again."
    : "后端和应用窗口已经重新可达。";
  const restartErrorBody = lang === "en"
    ? "The runtime manager could not restart the workbench. Check the launcher and runtime-manager logs."
    : "运行时管理器没有成功重启工作台。请检查 launcher 和 runtime-manager 日志。";
  const restartUnconfirmedBody = restartRequestUnconfirmedBody(lang);
  const restartNotDeliveredBody = restartRequestNotDeliveredBody(lang);
  const workbenchCloseGuardMessage = projectWindowCloseGuardMessage(lang, "workbench");
  const frontendState = deriveFrontendSystemState({
    online: frontendOnline,
    visible: frontendVisible,
  });
  const backendState = deriveBackendSystemState({
    isPending: backendHealthQuery.isPending,
    hasData: Boolean(backendHealthQuery.data),
    isError: backendHealthQuery.isError,
    health: backendHealthQuery.data,
  });
  const runtimeControllerState = deriveRuntimeControllerState(runtimeQuery.data);
  const startupProgress = deriveStartupProgressState(runtimeQuery.data, lang);
  const startupLoadingProgress = deriveStartupLoadingState(
    {
      configPending: configQuery.isPending && !configQuery.data,
      runtimePending: runtimeQuery.isPending && !runtimeQuery.data,
      backendPending: backendHealthQuery.isPending && !backendHealthQuery.data,
      configError: configQuery.isError && !configQuery.data,
      runtimeError: runtimeQuery.isError && !runtimeQuery.data,
      backendError: backendHealthQuery.isError && !backendHealthQuery.data,
    },
    lang,
  );
  const startupLoadingShouldBlock =
    startupLoadingProgress.active
    && startupLoadingProgress.tone === "failed"
    && !configQuery.data
    && !runtimeQuery.data
    && !backendHealthQuery.data;
  const startupDisconnectedProgress = deriveStartupDisconnectedState(
    {
      startupActive: startupProgress.active,
      runtimeUnavailable: runtimeQuery.isError || runtimeQuery.isRefetchError,
      backendUnavailable: backendHealthQuery.isError || backendHealthQuery.isRefetchError,
    },
    lang,
  );
  const startupPanel = startupProgress.active
    ? startupDisconnectedProgress.active
      ? startupDisconnectedProgress
      : startupProgress
    : startupLoadingShouldBlock
      ? startupLoadingProgress
      : { active: false, title: "", detail: "", stage: "", tone: "idle" as const };
  const startupOverlayActive = shouldRenderStartupOverlay(startupPanel, desktopShell);
  const shutdownLocallyComplete = shouldTreatShutdownAsLocallyComplete({
    shutdownRequested,
    backendState,
    backendUnavailable: backendHealthQuery.isError || backendHealthQuery.isRefetchError,
    runtimeSummaryUnavailable: runtimeQuery.isError || runtimeQuery.isRefetchError,
    workbench,
  });
  const activeWorkIndicator = deriveActiveWorkIndicator(runtimeQuery.data, lang);
  const activeWorkUnavailable = !runtimeQuery.data && (backendHealthQuery.isError || configQuery.isError || runtimeQuery.isError);
  const activeWorkLoading = !runtimeQuery.data && !activeWorkUnavailable;
  // Both halves of the badge come from this one summary snapshot.
  const shellRunningTasks = runtimeQuery.data?.runtimeTasks?.running ?? [];
  const taskMenuRuntimeTasks = countedRuntimeTasks(activeWorkIndicator, shellRunningTasks);
  const researchUnavailable = Boolean(runtimeQuery.data?.workRuns?.activeItems?.research_unavailable?.length);
  const researchWarning = researchUnavailable
    ? (lang === "en" ? "Research status is unavailable. Check experiment progress before restarting." : "科研状态暂时无法确认，请在重启前核对实验进度。") : "";
  const activeWorkCountDisplay = researchUnavailable ? "?" : activeWorkUnavailable ? "—" : activeWorkLoading ? "…" : String(projectTaskCount(activeWorkIndicator, shellRunningTasks));
  const activeWorkStaleFailures = activeWorkIndicator?.staleFailures ?? [];
  // Human-readable only (no raw session ids). Used for shutdown copy and aria, not native title.
  const activeWorkDetailsTitle = activeWorkIndicator?.items.map((item) => item.detail).join(" · ") ?? "";
  const activeWorkLabels = [...new Set([...(activeWorkIndicator?.items.map((item) => item.label) ?? []), researchWarning].filter(Boolean))].join(" · ");
  // Both owners share a delayed poll and immediately recheck when this window regains focus.
  // Code staleness restarts this window. A stale desktop shell replaces the
  // shell; a window reload cannot clear that banner. The layered decision is
  // the single authority: doc/test/version-only changes surface as "none",
  // frontend-only changes as a reload, and restart prompts only survive when
  // a restart (or shell replacement) is genuinely the minimal action.
  const updateBannerVerdict = codeFreshnessQuery.data?.verdict ?? null;
  const [dismissedShell, setDismissedShell] = useState(() => readStoredUpdateBannerDismissedHead(SHELL_NOTICE_KEY));
  const shellTarget = shellUpdateNoticeId(launcherFreshnessQuery.data);
  const launcherShellUpdate = updateRestartTarget(launcherFreshnessQuery.data) === "shell";
  const updatePreparationActive = restartPhase === "preparing";
  const updateBannerDiskHead = codeFreshnessQuery.data?.backend.disk?.head || launcherFreshnessQuery.data?.headShort || "";
  const loadedRelease = metaLoadedRelease || fallbackLoadedRelease;
  const pageFreshnessAction = resolvePageFreshnessAction({
    freshness: codeFreshnessQuery.data,
    health: backendHealthQuery.data,
    loadedRelease,
  });
  // A rejected hot switch degrades the reload notice to the restart path.
  const effectiveFreshnessAction: PageFreshnessAction = switchAndReloadState === "needsRestart"
    ? { action: "restart_backend" }
    : pageFreshnessAction;
  const effectiveAction = effectiveFreshnessAction.action;
  const reloadActionActive = !launcherShellUpdate && effectiveAction === "reload_page";
  // Only the resident assistant host is behind: the page-level action is
  // deliberately "none" (this page needs nothing), so the banner decision
  // reads the layered requiredAction directly instead of effectiveAction.
  const assistantReloadActionActive = !launcherShellUpdate && codeFreshnessQuery.data?.requiredAction === "reload_assistant_host";
  useEffect(() => {
    if (metaLoadedRelease) return;
    const serving = backendHealthQuery.data?.servingRelease?.trim();
    if (serving) setFallbackLoadedRelease((previous) => previous || serving);
  }, [backendHealthQuery.data, metaLoadedRelease]);
  useEffect(() => {
    // Explicit restart and switch actions already own their completion reload.
    if (backendHealthUnavailable || lifecycleControlActive || switchAndReloadState === "pending") return;
    followServingRelease(backendHealthQuery.data, loadedRelease);
  }, [backendHealthQuery.data, backendHealthUnavailable, lifecycleControlActive, loadedRelease, switchAndReloadState]);
  const legacyBannerChannelActive = shouldShowUpdateBanner({
    verdict: updateBannerVerdict,
    diskHead: updateBannerDiskHead,
    dismissedHead: updateBannerDismissedHead,
    launcherFreshness: launcherFreshnessQuery.data,
  });
  // A rejected hot switch turns the reload notice into a restart demand even
  // when the layered verdict itself never asked for a restart.
  const switchRejectedRestartDemand = switchAndReloadState === "needsRestart";
  const updateBannerVisible = updatePreparationActive || (launcherShellUpdate
    ? dismissedShell !== shellTarget
    : (reloadActionActive && !reloadNoticeDismissed)
    || (assistantReloadActionActive && !assistantReloadNoticeDismissed)
    || (effectiveAction !== "none" && !reloadActionActive
      && (legacyBannerChannelActive || switchRejectedRestartDemand)));
  const updateBannerText = updatePreparationActive
    ? updatePreparingBannerCopy(lang)
    : launcherShellUpdate
      ? launcherUpdateBannerCopy(lang)
      : effectiveAction === "replace_shell"
        ? launcherUpdateBannerCopy(lang)
        : assistantReloadActionActive
          ? assistantHostReloadBannerCopy(lang)
          : reloadActionActive
          ? frontendReloadBannerCopy(lang)
          : // Legacy verdicts keep their historical copy when a restart is advised.
            updateBannerVerdict === "frontend_behind"
            ? frontendUpdateBannerCopy(lang)
            : updateBannerCopy(
              lang,
              updateBannerDiskHead,
              updateBannerVerdict === "backend_and_frontend_behind",
              // null/0 with a behind verdict means uncommitted workspace changes.
              codeFreshnessQuery.data?.backend.behindCount ?? null,
            );
  const updateBannerReloadActionLabel = effectiveFreshnessAction.needsSwitchFirst
    ? (switchAndReloadState === "pending" ? updateBannerSwitchPendingLabel(lang) : updateBannerSwitchAndReloadLabel(lang))
    : updateBannerReloadLabel(lang);
  const updateBannerRestartActionLabel = updatePreparationActive
    ? updatePreparingBannerActionLabel(lang)
    : updateBannerRestartLabel(lang);
  const updateBannerDismissActionLabel = launcherShellUpdate
    ? (lang === "en" ? "Dismiss until the next desktop update" : "下次有新版本时再提醒")
    : updateBannerDismissLabel(lang);
  const activeWorkRestartNotice = activeWorkLabels
    ? restartActiveWorkNoticeMessage(lang, activeWorkLabels)
    : "";
  const [confirmUpdate, setConfirmUpdate] = useState(false);
  const desktopImpact = updateImpact(launcherFreshnessQuery.isError ? undefined : launcherFreshnessQuery.data, lang !== "en");
  const updateConfirmation = launcherShellUpdate
    ? [desktopImpact.range, desktopImpact.notice, activeWorkLabels].filter(Boolean).join("\n")
    : [lang === "en" ? "Restarting the workbench interrupts any tasks still running here. Saved records are kept."
      : "重启工作台会中断这里仍在运行的任务，已有记录会保留。",
      researchUnavailable || activeWorkUnavailable || activeWorkLoading || runtimeQuery.isRefetchError
        ? (lang === "en" ? "Current tasks could not be verified." : "当前任务状态暂时无法确认。")
        : (lang === "en" ? "Current workbench tasks " : "当前工作台任务 ") + activeWorkCountDisplay,
      activeWorkLabels].filter(Boolean).join("\n");
  const updateBannerRestartDisabled =
    updatePreparationActive
    || restartRequested
    || shutdownRequested
    || (shutdownOpen && !shutdownSettled);
  useEffect(() => {
    if (!updateBannerVisible || updateBannerRestartDisabled) setConfirmUpdate(false);
  }, [updateBannerVisible, updateBannerRestartDisabled]);
  const updateBannerRestartNotice = updatePreparationActive
    ? ""
    : switchRejectedRestartDemand
      ? frontendSwitchRejectedNote(lang)
      : assistantReloadActionActive && assistantReloadState === "busy"
        ? assistantHostBusyNote(lang)
        : assistantReloadActionActive && assistantReloadState === "failed"
          ? assistantHostReloadFailedNote(lang)
          : activeWorkRestartNotice;
  const dismissUpdateBanner = useCallback(() => {
    if (launcherShellUpdate) {
      setDismissedShell(shellTarget);
      storeUpdateBannerDismissedHead(shellTarget, SHELL_NOTICE_KEY);
      return;
    }
    if (reloadActionActive) {
      setReloadNoticeDismissed(true);
      return;
    }
    if (assistantReloadActionActive) {
      setAssistantReloadNoticeDismissed(true);
      return;
    }
    setUpdateBannerDismissedHead(updateBannerDiskHead);
    storeUpdateBannerDismissedHead(updateBannerDiskHead);
  }, [assistantReloadActionActive, launcherShellUpdate, reloadActionActive, shellTarget, updateBannerDiskHead]);
  const reloadAssistantHost = useCallback(() => {
    if (assistantReloadState === "pending") return;
    setAssistantReloadState("pending");
    void restartAssistantHost("code_reload").then((outcome) => {
      if (outcome === null) {
        // No assistant bridge on this surface: nothing to reload here.
        setAssistantReloadState("idle");
        return;
      }
      if (outcome.state === "ASSISTANT_HOST_BUSY") {
        // The host is mid-task: keep the banner with the auto-reload note.
        setAssistantReloadState("busy");
        return;
      }
      if (!outcome.restarted) {
        console.warn("[update] assistant host reload failed", outcome.state);
        setAssistantReloadState("failed");
        return;
      }
      setAssistantReloadState("idle");
      // Refresh the layered verdict so the banner reflects the new host state.
      void refreshUpdateFreshness(queryClient);
    });
  }, [assistantReloadState, queryClient]);
  // Once the layered verdict stops asking for an assistant reload (reloaded,
  // auto-reloaded, or the layer disappeared), drop the stale busy/failed/pending click state.
  useEffect(() => {
    if (!assistantReloadActionActive && assistantReloadState !== "idle") {
      setAssistantReloadState("idle");
    }
  }, [assistantReloadActionActive, assistantReloadState]);
  const switchAndReloadPage = useCallback(() => {
    setSwitchAndReloadState("pending");
    switchFrontendToActiveRelease()
      .then((result) => {
        if (result.status === "switched" || result.status === "already_current") {
          window.location.reload();
          return;
        }
        console.warn("[update] frontend switch rejected", { status: result.status, reason: result.reason });
        setSwitchAndReloadState("needsRestart");
      })
      .catch((error: unknown) => {
        console.warn("[update] frontend switch failed", error);
        setSwitchAndReloadState("needsRestart");
      });
  }, []);
  const clearRestartCompletionDismissTimer = useCallback(() => {
    if (restartCompletionDismissTimerRef.current === null) {
      return;
    }
    window.clearTimeout(restartCompletionDismissTimerRef.current);
    restartCompletionDismissTimerRef.current = null;
  }, []);
  const closeUtilityMenu = useCallback(() => {
    setUtilityOpen(false);
    setMobileNavigationOpen(false);
  }, []);
  const closeActiveWorkMenu = useCallback(() => {
    setActiveWorkOpen(false);
  }, []);
  useEffect(() => {
    closeUtilityMenu();
    setActiveWorkOpen(false);
  }, [location.key, closeUtilityMenu]);
  // One click switches the task menu and the settings menu, including on touch.
  // The timer is cleared when either popover's open state changes or the shell
  // unmounts, so a click elsewhere cannot reopen a menu after the switch was abandoned.
  const popoverSwitchTimerRef = useRef<number | null>(null);
  const clearPopoverSwitchTimer = useCallback(() => {
    if (popoverSwitchTimerRef.current === null) {
      return;
    }
    window.clearTimeout(popoverSwitchTimerRef.current);
    popoverSwitchTimerRef.current = null;
  }, []);
  useEffect(() => clearPopoverSwitchTimer, [clearPopoverSwitchTimer]);
  const schedulePopoverSwitch = useCallback((open: () => void) => {
    clearPopoverSwitchTimer();
    popoverSwitchTimerRef.current = window.setTimeout(() => {
      popoverSwitchTimerRef.current = null;
      open();
    }, 80);
  }, [clearPopoverSwitchTimer]);

  const frontendStateLabel = {
    connected: t("systemFrontend_connected"),
    background: t("systemFrontend_background"),
    offline: t("systemFrontend_offline"),
  }[frontendState];
  const backendStateLabel = {
    healthy: t("backendHealthy"),
    checking: t("backendChecking"),
    offline: t("backendOffline"),
    unhealthy: t("backendUnhealthy"),
  }[backendState];
  const runtimeControllerLabel = {
    managed: t("systemRuntime_managed"),
    closing: t("systemRuntime_closing"),
    unmanaged: t("systemRuntime_unmanaged"),
    failed: t("systemRuntime_failed"),
  }[runtimeControllerState];
  const emitBrowserTelemetry = useCallback((
    payload: BrowserTelemetryEventInput,
    options?: { preferBeacon?: boolean },
  ) => {
    telemetrySeqRef.current += 1;
    postBrowserTelemetry(
      {
        ...payload,
        fields: {
          pageInstanceId: pageInstanceIdRef.current,
          seq: telemetrySeqRef.current,
          ...collectBrowserPageSnapshot(),
          ...(payload.fields ?? {}),
        },
      },
      options,
    );
  }, []);

  // Keep the latest router location for primary-nav telemetry and no-op click
  // detection without stale closures.
  const routerLocationRef = useRef(location);
  routerLocationRef.current = location;

  const navigatePrimaryNav = useCallback((to: string) => {
    emitBrowserTelemetry({
      phase: "navigation",
      eventCode: "browser.primary_nav.click",
      message: `Primary navigation click to ${to}`,
      fields: {
        to,
        fromPathname: routerLocationRef.current.pathname,
      },
    });
    if (to === "/chat" || to.startsWith("/chat?")) {
      preloadChatRouteForNav("click");
    }
    if (routeLocationKey(routerLocationRef.current) !== to) {
      navigate(to);
    }
  }, [emitBrowserTelemetry, navigate]);

  const openFinancialAssistantFromMenu = useCallback(() => {
    if (routerLocationRef.current.pathname === "/finance") {
      return;
    }
    navigatePrimaryNav("/finance");
  }, [navigatePrimaryNav]);

  const handlePrimaryNavClick = useCallback(
    (event: ReactMouseEvent<HTMLAnchorElement>, to: string) => {
      if (event.defaultPrevented || isModifiedPrimaryNavClick(event)) {
        return;
      }
      // Force SPA navigation so Electron/title-bar hit testing cannot leave a focused but inert link.
      event.preventDefault();
      navigatePrimaryNav(to);
    },
    [navigatePrimaryNav],
  );

  const cancelSupersededLifecycleCommand = useCallback((commandId: string, action: "shutdown" | "restart") => {
    const normalizedCommandId = commandId.trim();
    if (!normalizedCommandId) {
      return;
    }
    void cancelRuntimeLifecycleCommand({
      commandId: normalizedCommandId,
      operation: action === "restart" ? "restart" : "stop",
      source: "app_shell_superseded_request",
    })
      .then((payload) => {
        emitBrowserTelemetry(
          {
            phase: action === "restart" ? "restart" : "shutdown",
            eventCode: "browser.user_action.lifecycle_wait_cancel_superseded_command",
            message: "A lifecycle command returned after the overlay was cancelled and was cancelled through the queue.",
            fields: {
              action,
              source: "app_shell",
              commandId: normalizedCommandId,
              cancelledBackendCommand: payload.cancelled,
              cancelStatus: payload.status,
            },
          },
          { preferBeacon: true },
        );
      })
      .catch((error) => {
        emitBrowserTelemetry(
          {
            phase: action === "restart" ? "restart" : "shutdown",
            eventCode: "browser.user_action.lifecycle_wait_cancel_superseded_failed",
            message: "A superseded lifecycle command could not be cancelled through the queue.",
            level: "warning",
            fields: {
              action,
              source: "app_shell",
              commandId: normalizedCommandId,
              errorMessage: error instanceof Error ? error.message : String(error || ""),
            },
          },
          { preferBeacon: true },
        );
      });
  }, [emitBrowserTelemetry]);

  useEffect(() => {
    const warmupState = shellStartupWarmupActive ? "active" : "inactive";
    if (startupWarmupTelemetryStateRef.current === warmupState) {
      return;
    }
    const previousWarmupState = startupWarmupTelemetryStateRef.current;
    startupWarmupTelemetryStateRef.current = warmupState;
    emitBrowserTelemetry({
      phase: "startup",
      eventCode: shellStartupWarmupActive
        ? "browser.startup_background_warmup.active"
        : "browser.startup_background_warmup.inactive",
      message: shellStartupWarmupActive
        ? "Startup background warmup is keeping shell polling alive."
        : "Startup background warmup is inactive.",
      fields: {
        startupDataReady: shellStartupDataReady,
        frontendVisible,
        warmupState,
        previousWarmupState: previousWarmupState ?? "",
        telemetryReason: previousWarmupState === null ? "initial" : "state_changed",
      },
    });
  }, [emitBrowserTelemetry, frontendVisible, shellStartupDataReady, shellStartupWarmupActive]);

  const beginShutdown = useCallback(() => {
    if (restartPromiseRef.current || restartRequested) {
      return restartPromiseRef.current ?? Promise.resolve();
    }
    if (shutdownPromiseRef.current) {
      return shutdownPromiseRef.current;
    }

    lifecycleRequestSeqRef.current += 1;
    const requestSeq = lifecycleRequestSeqRef.current;
    const task = (async () => {
      clearRestartCompletionDismissTimer();
      lifecycleOverlayDismissedRef.current = false;
      setShutdownRequested(true);
      setRestartRequested(false);
      setShutdownSettled(false);
      setShutdownOpen(true);
      setLifecycleAction("shutdown");
      setLifecycleCommandId("");
      setLifecycleCancelPending(false);
      setShutdownTitle(shutdownHeading);
      setShutdownDetail(shutdownBody);
      shutdownLocalCompletionLoggedRef.current = false;
      emitBrowserTelemetry(buildShutdownRequestedTelemetry(), { preferBeacon: true });

      const payload = await requestLifecycle("stop");
      if (requestSeq !== lifecycleRequestSeqRef.current) {
        if (payload.commandId) {
          cancelSupersededLifecycleCommand(payload.commandId, "shutdown");
        }
        return;
      }
      markControlledProjectLifecycleOperation("stop");
      emitBrowserTelemetry(buildLifecycleControlResponseTelemetry("shutdown", payload), { preferBeacon: true });
      if (payload.commandId) {
        setLifecycleCommandId(payload.commandId);
      }
      if (payload.message) {
        setShutdownDetail(payload.message);
      }
    })().catch((error) => {
      const errorMessage = error instanceof Error ? error.message : String(error || "");
      if (requestSeq !== lifecycleRequestSeqRef.current) {
        return;
      }
      const blocked = parseRuntimeControlBlockedDetail(error);
      if (isActiveWorkStopBlocked(blocked)) {
        lifecycleOverlayDismissedRef.current = false;
        const blockedDetails = formatActiveWorkRunsDetail(blocked?.activeWorkRuns);
        setShutdownRequested(false);
        setRestartRequested(false);
        setShutdownOpen(true);
        setShutdownSettled(false);
        setLifecycleAction("shutdown");
        setLifecycleCommandId("");
        setLifecycleCancelPending(false);
        setShutdownTitle(shutdownHeading);
        setShutdownDetail(shutdownActiveWorkBlockedMessage(lang, blockedDetails || activeWorkDetailsTitle));
        emitBrowserTelemetry(
          {
            phase: "shutdown",
            eventCode: "browser.user_action.shutdown_blocked_active_work",
            message: "Shutdown was blocked because active work is running.",
            level: "warning",
            fields: {
              action: "shutdown",
              source: "app_shell",
              activeWorkCount: blocked.activeWorkRuns?.length ?? 0,
            },
          },
          { preferBeacon: true },
        );
        return;
      }
      setShutdownRequested(true);
      setRestartRequested(false);
      setShutdownOpen(true);
      setShutdownSettled(false);
      setLifecycleAction("shutdown");
      setShutdownTitle(shutdownHeading);
      setShutdownDetail(shutdownUnconfirmedBody);
      emitBrowserTelemetry(buildShutdownRequestUnconfirmedTelemetry(errorMessage), { preferBeacon: true });
    }).finally(() => {
      shutdownPromiseRef.current = null;
    });

    shutdownPromiseRef.current = task;
    return task;
  }, [
    activeWorkDetailsTitle,
    cancelSupersededLifecycleCommand,
    clearRestartCompletionDismissTimer,
    emitBrowserTelemetry,
    lang,
    requestLifecycle,
    restartRequested,
    shutdownBody,
    shutdownHeading,
    shutdownUnconfirmedBody,
  ]);

  const beginForceShutdown = useCallback(() => {
    if (restartPromiseRef.current || restartRequested) {
      return restartPromiseRef.current ?? Promise.resolve();
    }

    lifecycleRequestSeqRef.current += 1;
    const requestSeq = lifecycleRequestSeqRef.current;
    shutdownPromiseRef.current = null;
    const task = (async () => {
      clearRestartCompletionDismissTimer();
      lifecycleOverlayDismissedRef.current = false;
      setShutdownRequested(true);
      setRestartRequested(false);
      setShutdownSettled(false);
      setShutdownOpen(true);
      setLifecycleAction("shutdown");
      setLifecycleCommandId("");
      setLifecycleCancelPending(false);
      setShutdownTitle(forceShutdownHeading);
      setShutdownDetail(forceShutdownBody);
      shutdownLocalCompletionLoggedRef.current = false;
      emitBrowserTelemetry(
        {
          phase: "shutdown",
          eventCode: "browser.user_action.force_shutdown_requested",
          message: "User requested a force close for the managed workbench.",
          level: "warning",
          fields: {
            action: "force_shutdown",
            source: "app_shell",
            activeWorkCount: activeWorkIndicator?.count ?? 0,
          },
        },
        { preferBeacon: true },
      );

      const payload = await requestLifecycle("force-stop");
      if (requestSeq !== lifecycleRequestSeqRef.current) {
        return;
      }
      markControlledProjectLifecycleOperation("force-stop");
      allowNextWorkbenchWindowUnload();
      emitBrowserTelemetry(buildLifecycleControlResponseTelemetry("force_shutdown", payload), { preferBeacon: true });
      if (payload.commandId) {
        setLifecycleCommandId(payload.commandId);
      }
      if (payload.message) {
        setShutdownDetail(payload.message);
      }
    })().catch((error) => {
      if (requestSeq !== lifecycleRequestSeqRef.current) {
        return;
      }
      const errorMessage = error instanceof Error ? error.message : String(error || "");
      setShutdownRequested(true);
      setRestartRequested(false);
      setShutdownOpen(true);
      setShutdownSettled(false);
      setLifecycleAction("shutdown");
      setShutdownTitle(forceShutdownHeading);
      setShutdownDetail(errorMessage || shutdownErrorBody);
      emitBrowserTelemetry(
        {
          phase: "shutdown",
          eventCode: "browser.user_action.force_shutdown_unconfirmed",
          message: "Force shutdown request could not be confirmed by the launcher API.",
          level: "error",
          fields: {
            action: "force_shutdown",
            source: "app_shell",
            errorMessage,
          },
        },
        { preferBeacon: true },
      );
    }).finally(() => {
      if (shutdownPromiseRef.current === task) {
        shutdownPromiseRef.current = null;
      }
    });

    shutdownPromiseRef.current = task;
    return task;
  }, [
    activeWorkIndicator?.count,
    clearRestartCompletionDismissTimer,
    emitBrowserTelemetry,
    forceShutdownBody,
    forceShutdownHeading,
    requestLifecycle,
    restartRequested,
    shutdownErrorBody,
  ]);

  const beginRestart = useCallback((mode: "shell" | "workbench" | "update" = "workbench") => {
    if (shutdownPromiseRef.current || shutdownRequested) {
      return shutdownPromiseRef.current ?? Promise.resolve();
    }
    if (restartPromiseRef.current) {
      return restartPromiseRef.current;
    }

    lifecycleRequestSeqRef.current += 1;
    const requestSeq = lifecycleRequestSeqRef.current;
    let updateVersionConfirmed = mode !== "update";
    const task = (async () => {
      clearRestartCompletionDismissTimer();
      lifecycleOverlayDismissedRef.current = false;
      restartWaitsForDocumentReloadRef.current = true;
      const initialPhase = mode === "update" ? "preparing" : "restarting";
      restartPhaseRef.current = initialPhase;
      setRestartPhase(initialPhase);
      setRestartRequested(true);
      setShutdownRequested(false);
      setShutdownSettled(false);
      // Update preparation builds while the current window is still fully
      // usable. Do not cover it: the overlay belongs to the short switch only.
      setShutdownOpen(mode !== "update");
      setLifecycleAction("restart");
      setLifecycleCommandId("");
      setLifecycleCancelPending(false);
      setShutdownTitle(mode === "update" ? updatePreparingTitle : restartHeading);
      setShutdownDetail(mode === "update"
        ? updatePreparingBody
        : restartDetailWithActiveWorkNotice(restartBody, activeWorkRestartNotice));
      emitBrowserTelemetry(buildRestartRequestedTelemetry(), { preferBeacon: true });

      // Resolve the update owner inside the serialized action. The initial
      // background queries may arrive in either order; never restart a
      // workbench before knowing whether the desktop app needs replacement.
      const target = mode === "update"
        ? await resolveUpdateRestartTarget({ hasBridge: hasLauncherFreshnessBridge(), readFreshness: async () => {
            const latest = await getLauncherFreshness();
            if (latest.updateInProgress || updateConsentKey(latest) !== updateConsentKey(launcherFreshnessQuery.data)
              || updateRestartTarget(latest) !== updateRestartTarget(launcherFreshnessQuery.data)) {
              queryClient.setQueryData(queryKeys.launcherFreshness(), latest);
              throw new Error("UPDATE_SCOPE_CHANGED");
            }
            return latest;
          } })
        : mode;
      if (mode === "update" && target === "workbench") {
        const [work, version] = await Promise.all([runtimeQuery.refetch(), codeFreshnessQuery.refetch()]);
        if (!work.isSuccess || !version.isSuccess) throw new Error("UPDATE_VERSION_UNAVAILABLE");
        if (workbenchUpdateScope(work.data) !== workbenchUpdateScope(runtimeQuery.data)
          || version.data.backend.disk?.head !== codeFreshnessQuery.data?.backend.disk?.head
          || version.data.requiredAction !== codeFreshnessQuery.data?.requiredAction) {
          throw new Error("UPDATE_SCOPE_CHANGED");
        }
      }
      updateVersionConfirmed = true;
      if (requestSeq !== lifecycleRequestSeqRef.current) return;
      const previousBackendPid = backendPidAtRestartRef.current;
      const payload = target === "shell"
        ? await requestWorkbenchShellUpdate()
        : await requestLifecycle("restart");
      if (requestSeq !== lifecycleRequestSeqRef.current) {
        if (payload.commandId) {
          cancelSupersededLifecycleCommand(payload.commandId, "restart");
        }
        return;
      }
      emitBrowserTelemetry(buildLifecycleControlResponseTelemetry("restart", payload), { preferBeacon: true });
      if (updateBannerRestartHoldsForShellExit(payload.operation, payload.accepted)) {
        // An accepted shell replacement is already committed to replacing this
        // process. Only now does the blocking overlay have a job to do.
        restartPhaseRef.current = "switching";
        setRestartPhase("switching");
        setShutdownOpen(true);
        setShutdownSettled(false);
        setShutdownTitle(restartHeading);
        setShutdownDetail(payload.message || restartSwitchingBody);
        return;
      }
      if (!updateBannerRestartReloadsDocument(payload.code, payload.accepted, payload.operation)) {
        const queued = payload.accepted !== false && payload.code === "restart_queued";
        restartWaitsForDocumentReloadRef.current = false;
        setRestartRequested(false);
        setShutdownRequested(false);
        setShutdownOpen(true);
        setShutdownSettled(!queued);
        setLifecycleAction("restart");
        setLifecycleCommandId(payload.commandId ?? "");
        setLifecycleCancelPending(false);
        setShutdownTitle(queued ? restartHeading : restartUnconfirmedTitle);
        const taskPauseFailed = payload.code === "user_restart_pause_failed";
        setShutdownDetail(taskPauseFailed
          ? (lang === "en"
            ? "Task state could not be saved before restart. Existing records are retained; close this notice and retry."
            : "重启前未能保存任务状态，已有记录仍保留。关闭此提示后可以重试。")
          : payload.message || restartBody);
        return;
      }
      markControlledProjectLifecycleOperation("restart");
      if (payload.commandId) {
        setLifecycleCommandId(payload.commandId);
      }
      // The accepted command starts saving active work first. Reloading now
      // would land this document on the closing server and surface a bogus
      // connection failure. Keep the restart overlay up until a different,
      // ready backend PID is serving the published release.
      restartPhaseRef.current = "switching";
      setRestartPhase("switching");
      setShutdownOpen(true);
      setShutdownSettled(false);
      setShutdownTitle(restartHeading);
      setShutdownDetail(restartDetailWithActiveWorkNotice(restartSwitchingBody, activeWorkRestartNotice));
      await waitForRestartedBackend({
        previousPid: previousBackendPid,
        shouldContinue: () => requestSeq === lifecycleRequestSeqRef.current,
      });
      if (requestSeq !== lifecycleRequestSeqRef.current) return;
      allowNextWorkbenchWindowUnload();
      window.location.reload();
    })().catch(async (error) => {
      if (requestSeq !== lifecycleRequestSeqRef.current) {
        return;
      }
      restartWaitsForDocumentReloadRef.current = false;
      restartPhaseRef.current = "idle";
      setRestartPhase("idle");
      const blocked = parseRuntimeControlBlockedDetail(error);
      if (isActiveWorkRestartBlocked(blocked)) {
        lifecycleOverlayDismissedRef.current = false;
        const blockedLabels = activeWorkLabels || (lang === "en" ? "active tasks" : "进行中的任务");
        setRestartRequested(false);
        setShutdownRequested(false);
        setShutdownOpen(true);
        setShutdownSettled(true);
        setLifecycleAction("restart");
        setLifecycleCommandId("");
        setLifecycleCancelPending(false);
        setShutdownTitle(restartUnconfirmedTitle);
        setShutdownDetail(restartActiveWorkBlockedMessage(lang, blockedLabels));
        emitBrowserTelemetry(
          {
            phase: "restart",
            eventCode: "browser.user_action.restart_blocked_active_work",
            message: "Restart was blocked because active work is running.",
            level: "warning",
            fields: {
              action: "restart",
              source: "app_shell",
              activeWorkCount: blocked.activeWorkRuns?.length ?? 0,
            },
          },
          { preferBeacon: true },
        );
        return;
      }
      const errorMessage = error instanceof Error ? error.message : String(error || "");
      const updateCheckFailed = mode === "update" && !updateVersionConfirmed;
      const restartTimedOut = errorMessage === "RESTART_READY_TIMEOUT";
      // A control-plane-not-ready failure is deterministic: the request never
      // reached the desktop control channel, so the honest overlay says the
      // restart did not start instead of claiming it may already be running.
      const restartNotDelivered = isLauncherControlPlaneNotReady(error);
      // A restart tears down the very server that would answer this request, so
      // the reply can be lost even though the relaunch already started. That is
      // a normal switching state, not a failure: wait for the replacement
      // backend and reload instead of showing an unactionable "not confirmed".
      if (mode !== "update" && !restartNotDelivered && isRestartConnectionInterrupted(error)) {
        restartPhaseRef.current = "switching";
        setRestartPhase("switching");
        setRestartRequested(false);
        setShutdownRequested(false);
        setShutdownOpen(true);
        setShutdownSettled(false);
        setLifecycleAction("restart");
        setLifecycleCommandId("");
        setLifecycleCancelPending(false);
        setShutdownTitle(restartHeading);
        setShutdownDetail(restartSwitchingBody);
        try {
          await waitForRestartedBackend({
            previousPid: backendPidAtRestartRef.current,
            shouldContinue: () => requestSeq === lifecycleRequestSeqRef.current,
          });
          if (requestSeq !== lifecycleRequestSeqRef.current) return;
          allowNextWorkbenchWindowUnload();
          window.location.reload();
        } catch (waitError) {
          if (requestSeq !== lifecycleRequestSeqRef.current) return;
          const waitMessage = waitError instanceof Error ? waitError.message : String(waitError || "");
          if (waitMessage === "RESTART_WAIT_CANCELLED") return;
          setShutdownSettled(true);
          setShutdownTitle(restartTimedOutTitle);
          setShutdownDetail(restartTimedOutBody);
        }
        return;
      }
      setRestartRequested(false);
      setShutdownRequested(false);
      setShutdownOpen(true);
      setShutdownSettled(true);
      setLifecycleAction("restart");
      setShutdownTitle(restartTimedOut ? restartTimedOutTitle : restartUnconfirmedTitle);
      const taskCleanupFailed = /explicit user restart.*not confirmed|user_restart_pause_failed/i.test(errorMessage);
      setShutdownDetail(updateCheckFailed
        ? errorMessage === "UPDATE_SCOPE_CHANGED"
          ? (lang === "en" ? "Tasks or the target version changed. No restart was requested. Review the update again." : "任务或目标版本发生了变化，未提交重启请求。请重新查看更新。")
          : (lang === "en" ? "Could not confirm tasks or the update version. Nothing was restarted. Close this notice and retry." : "暂时无法确认任务或更新版本，尚未重启。关闭提示后重试。")
        : taskCleanupFailed
        ? (lang === "en"
          ? "Task state could not be saved before restart. Existing records are retained; close this notice and retry."
          : "重启前未能保存任务状态，已有记录仍保留。关闭此提示后可以重试。")
        : restartTimedOut
          ? restartTimedOutBody
          : restartNotDelivered
            ? restartNotDeliveredBody
            : errorMessage.includes("MAIN_LINE_EXCLUSIVE_BUSY")
              ? (lang === "en"
                ? "Another update or start/stop operation is already running. This request was not submitted; close this notice to view the workbench."
                : "已有更新或启停操作正在进行，本次请求未提交。可关闭此提示查看工作台。")
              : restartUnconfirmedBody);
      emitBrowserTelemetry(
        buildRestartRequestUnconfirmedTelemetry(
          errorMessage,
          restartNotDelivered ? "ipc_bridge_absent" : undefined,
        ),
        { preferBeacon: true },
      );
    }).finally(() => {
      if (restartPromiseRef.current === task) restartPromiseRef.current = null;
    });

    restartPromiseRef.current = task;
    return task;
  }, [
    activeWorkLabels,
    activeWorkRestartNotice,
    runtimeQuery.data,
    runtimeQuery.refetch,
    codeFreshnessQuery.data,
    codeFreshnessQuery.refetch,
    launcherFreshnessQuery.data,
    queryClient,
    cancelSupersededLifecycleCommand,
    clearRestartCompletionDismissTimer,
    emitBrowserTelemetry,
    lang,
    requestLifecycle,
    restartBody,
    restartHeading,
    restartUnconfirmedTitle,
    restartNotDeliveredBody,
    restartUnconfirmedBody,
    shutdownRequested,
  ]);

  const cancelLifecycleWait = useCallback(() => {
    if (lifecycleCancelPending) {
      return;
    }
    const action = lifecycleAction || (restartRequested ? "restart" : "shutdown");
    const commandId = lifecycleCommandId.trim();
    lifecycleRequestSeqRef.current += 1;
    setLifecycleCancelPending(true);
    emitBrowserTelemetry(
      {
        phase: action === "restart" ? "restart" : "shutdown",
        eventCode: "browser.user_action.lifecycle_wait_cancel_requested",
        message: "User cancelled the current lifecycle wait overlay.",
        fields: {
          action,
          source: "app_shell",
          commandId,
          hadQueuedCommand: Boolean(commandId),
        },
      },
      { preferBeacon: true },
    );

    const resetOverlay = () => {
      restartWaitsForDocumentReloadRef.current = false;
      restartPhaseRef.current = "idle";
      setRestartPhase("idle");
      lifecycleOverlayDismissedRef.current = true;
      shutdownPromiseRef.current = null;
      restartPromiseRef.current = null;
      setShutdownRequested(false);
      setRestartRequested(false);
      setShutdownOpen(false);
      setShutdownSettled(false);
      setShutdownTitle("");
      setShutdownDetail("");
      setLifecycleAction("");
      setLifecycleCommandId("");
      setLifecycleCancelPending(false);
    };

    if (!commandId) {
      emitBrowserTelemetry(
        {
          phase: action === "restart" ? "restart" : "shutdown",
          eventCode: "browser.user_action.lifecycle_wait_cancel_completed",
          message: "Lifecycle wait overlay was cancelled locally.",
          fields: {
            action,
            source: "app_shell",
            cancelledBackendCommand: false,
          },
        },
        { preferBeacon: true },
      );
      resetOverlay();
      return;
    }

    const cancellation = cancelRuntimeLifecycleCommand({
      commandId,
      operation: action === "restart" ? "restart" : "stop",
      source: "app_shell",
    })
      .then((payload) => {
        emitBrowserTelemetry(
          {
            phase: action === "restart" ? "restart" : "shutdown",
            eventCode: "browser.user_action.lifecycle_wait_cancel_completed",
            message: "Lifecycle wait cancellation request completed.",
            fields: {
              action,
              source: "app_shell",
              commandId,
              cancelledBackendCommand: payload.cancelled,
              cancelStatus: payload.status,
            },
          },
          { preferBeacon: true },
        );
      })
      .catch((error) => {
        emitBrowserTelemetry(
          {
            phase: action === "restart" ? "restart" : "shutdown",
            eventCode: "browser.user_action.lifecycle_wait_cancel_failed",
            message: "Lifecycle wait cancellation request failed.",
            level: "warning",
            fields: {
              action,
              source: "app_shell",
              commandId,
              errorMessage: error instanceof Error ? error.message : String(error || ""),
            },
          },
          { preferBeacon: true },
        );
      });
    resetOverlay();
    void cancellation;
  }, [
    emitBrowserTelemetry,
    lifecycleAction,
    lifecycleCancelPending,
    lifecycleCommandId,
    restartRequested,
  ]);

  const refreshFrontend = useCallback(() => {
    // Synchronous pass before reload — React state alone races beforeunload (dialog flash).
    allowNextWorkbenchWindowUnload();
    setFrontendRefreshRequested(true);
    emitBrowserTelemetry(
      {
        phase: "refresh",
        eventCode: "browser.user_action.frontend_refresh_requested",
        message: "User requested frontend refresh.",
        fields: {
          action: "frontend_refresh",
        },
      },
      { preferBeacon: true },
    );
    window.location.reload();
  }, [emitBrowserTelemetry]);

  // Stable beforeunload via useStableBeforeUnload (ref + no polled deps).
  // Re-binding on status poll makes Edge flash "重新加载应用?" then dismiss it.
  const projectCloseGuardRef = useRef({
    activeWorkCount: activeWorkIndicator?.count ?? 0,
    emitBrowserTelemetry,
    frontendRefreshRequested,
    restartRequested,
    runtimeControllerState,
    shutdownRequested,
    workbenchCloseGuardMessage,
  });
  projectCloseGuardRef.current = {
    activeWorkCount: activeWorkIndicator?.count ?? 0,
    emitBrowserTelemetry,
    frontendRefreshRequested,
    restartRequested,
    runtimeControllerState,
    shutdownRequested,
    workbenchCloseGuardMessage,
  };

  useStableBeforeUnload((event) => {
    // Intentional refresh / chunk recovery — skip prompt (sync one-shot flag).
    if (consumeNextWorkbenchWindowUnloadAllowance()) {
      clearPendingWorkbenchWindowCloseIntent();
      return;
    }
    if (hasRecentControlledProjectLifecycleOperation()) {
      clearPendingWorkbenchWindowCloseIntent();
      return;
    }
    const guard = projectCloseGuardRef.current;
    const closeBlocked = shouldBlockWorkbenchWindowClose({
      controlledLifecycleOperationInFlight: hasRecentControlledProjectLifecycleOperation(),
      frontendRefreshRequested: guard.frontendRefreshRequested,
      restartRequested: guard.restartRequested,
      runtimeControllerState: guard.runtimeControllerState,
      shutdownRequested: guard.shutdownRequested,
    });
    if (!shouldArmBrowserProjectCloseGuard({
      closeBlocked,
      electronDesktopShell: desktopShell,
    })) {
      clearPendingWorkbenchWindowCloseIntent();
      return;
    }
    const closeIntent = prepareWorkbenchWindowCloseIntent({
      activeWorkCount: guard.activeWorkCount,
      confirmationAvailable: navigator.userActivation?.hasBeenActive !== false,
    });
    if (closeIntent.requiresConfirmation) {
      guard.emitBrowserTelemetry(
        buildProjectWindowCloseBlockedTelemetry({
          surface: "workbench",
          runtimeControllerState: guard.runtimeControllerState,
        }),
        { preferBeacon: true },
      );
      applyBeforeUnloadProjectCloseGuard(event, guard.workbenchCloseGuardMessage);
    }
  });

  useEffect(() => {
    function handleReloadShortcut(event: KeyboardEvent) {
      if (isWorkbenchRefreshShortcut(event)) {
        allowNextWorkbenchWindowUnload();
        clearPendingWorkbenchWindowCloseIntent();
      }
    }

    window.addEventListener("keydown", handleReloadShortcut);
    return () => window.removeEventListener("keydown", handleReloadShortcut);
  }, []);

  const selectTheme = useCallback((next: WorkbenchTheme) => {
    if (themeGate.current) return;
    themeGate.current = true;
    setThemePending(true);
    void requestWorkbenchTheme(next).then(result => { if (result === "superseded") return; setThemeSyncState(result); if (result !== "unavailable") setTheme(readStoredWorkbenchTheme()); }).finally(() => { themeGate.current = false; setThemePending(false); });
  }, []);

  useEffect(() => {
    applyWorkbenchDocumentLanguage(document, lang);
    document.title = workbenchWindowTitle;
  }, [lang, workbenchWindowTitle]);

  useEffect(() => {
    setFetchJsonFailureReporter((failure) => {
      if (shouldSuppressApiFailureTelemetry(failure, {
        shutdownRequested,
        restartRequested,
        runtimeControllerState,
        visibilityState: typeof document === "undefined" ? "visible" : document.visibilityState,
        pagehideAtMs: pagehideAtMsRef.current,
      })) {
        return;
      }
      if (shouldThrottleApiFailureTelemetry(failure, apiFailureTelemetrySeenRef.current)) {
        return;
      }
      emitBrowserTelemetry({
        phase: "api",
        eventCode: apiFailureTelemetryEventCode(failure),
        message: `${failure.method} ${failure.endpoint} failed${failure.status === null ? "" : ` (${failure.status})`}`,
        level: apiFailureTelemetryLevel(failure),
        fields: {
          endpoint: failure.endpoint,
          method: failure.method,
          status: failure.status,
          failureKind: failure.failureKind,
          failureMessage: failure.message,
        },
      });
    });
    return () => setFetchJsonFailureReporter(null);
  }, [emitBrowserTelemetry, restartRequested, runtimeControllerState, shutdownRequested]);

  useEffect(() => {
    function handleVisibilityChange() {
      setFrontendVisible(document.visibilityState === "visible");
      emitBrowserTelemetry({
        phase: "lifecycle",
        eventCode: "browser.visibility.changed",
        message: `Visibility changed to ${document.visibilityState}`,
        fields: {
          visibilityState: document.visibilityState,
        },
      });
    }

    function handleOnline() {
      setFrontendOnline(true);
      emitBrowserTelemetry({
        phase: "network",
        eventCode: "browser.network.changed",
        message: "Browser is online",
        fields: {
          online: true,
        },
      });
    }

    function handleOffline() {
      setFrontendOnline(false);
      emitBrowserTelemetry({
        phase: "network",
        eventCode: "browser.network.changed",
        message: "Browser is offline",
        level: "warning",
        fields: {
          online: false,
        },
      });
    }

    document.addEventListener("visibilitychange", handleVisibilityChange);
    window.addEventListener("online", handleOnline);
    window.addEventListener("offline", handleOffline);

    return () => {
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      window.removeEventListener("online", handleOnline);
      window.removeEventListener("offline", handleOffline);
    };
  }, [emitBrowserTelemetry]);

  // Background tabs throttle timers, so the health/runtime polls can be
  // minutes old when the window returns to the foreground: refresh both
  // probes immediately on visible. The regular poll cadence is untouched.
  useEffect(() => {
    function handleVisibleRefetch() {
      if (document.visibilityState !== "visible") {
        return;
      }
      void queryClient.invalidateQueries({ queryKey: queryKeys.backendHealth() });
      void queryClient.invalidateQueries({ queryKey: queryKeys.runtimeSummary() });
    }

    document.addEventListener("visibilitychange", handleVisibleRefetch);
    return () => document.removeEventListener("visibilitychange", handleVisibleRefetch);
  }, [queryClient]);

  useEffect(() => {
    const handleDocumentClick = (event: MouseEvent) => {
      const navLink = shellNavAnchorFromEventTarget(event.target);
      if (navLink && !isModifiedPrimaryNavClick(event)) {
        const to = resolveUnmodifiedShellNavHref(navLink.getAttribute("href"), window.location.origin);
        if (to) {
          // Capture-phase preventDefault stops Electron from doing a full document
          // load of /teams (blank #f7fafc window) when React's onClick does not fire.
          event.preventDefault();
          navigatePrimaryNav(to);
        }
      }
    };

    window.addEventListener("click", handleDocumentClick, true);
    return () => {
      window.removeEventListener("click", handleDocumentClick, true);
    };
  }, [navigatePrimaryNav]);

  useEffect(() => {
    const snapshotTimer = window.setTimeout(() => {
      emitBrowserTelemetry({
        phase: "page",
        eventCode: "browser.page.snapshot",
        message: `Page snapshot for ${window.location.pathname || "/"}`,
        fields: {
          reason: "app_shell_mounted",
        },
      });
    }, 0);

    function handlePageHide(event: PageTransitionEvent) {
      pagehideAtMsRef.current = Date.now();
      const windowCloseIntent = desktopShell ? null : consumePendingWorkbenchWindowCloseIntent();
      if (!desktopShell && !event.persisted && windowCloseIntent) {
        requestWorkbenchWindowCloseOnPageHide(windowCloseIntent);
      }
      emitBrowserTelemetry(
        {
          phase: "lifecycle",
          eventCode: "browser.page.hide",
          message: `Page hide at ${window.location.pathname || "/"}`,
          fields: {
            persisted: event.persisted,
            windowCloseIntent: windowCloseIntent ?? "",
            desktopShell,
          },
        },
        { preferBeacon: true },
      );
    }

    window.addEventListener("pagehide", handlePageHide);
    return () => {
      window.clearTimeout(snapshotTimer);
      window.removeEventListener("pagehide", handlePageHide);
    };
  }, [desktopShell, emitBrowserTelemetry]);

  useEffect(() => {
    emitBrowserTelemetry({
      phase: "navigation",
      eventCode: "browser.route.changed",
      message: `React route changed to ${location.pathname || "/"}`,
      fields: {
        routerPathname: location.pathname,
        routerSearch: location.search,
        routerHash: location.hash,
        navigationType,
      },
    });
  }, [emitBrowserTelemetry, location.hash, location.pathname, location.search, navigationType]);

  useEffect(() => {
    if (!frontendVisible) {
      return;
    }

    function queryCacheSummary() {
      const queries = queryClient.getQueryCache().getAll();
      const activeQueries = queries.filter((query) => query.getObserversCount() > 0);
      const fetchingQueries = queries.filter((query) => query.state.fetchStatus === "fetching");
      return {
        queryCount: queries.length,
        activeQueryCount: activeQueries.length,
        fetchingQueryCount: fetchingQueries.length,
        staleQueryCount: queries.filter((query) => query.isStale()).length,
        sessionQueryCount: queries.filter((query) => String(query.queryKey[0] ?? "") === "sessions").length,
        logQueryCount: queries.filter((query) => String(query.queryKey[0] ?? "") === "logs").length,
      };
    }

    const emitMemorySample = (reason: string) => {
      emitBrowserTelemetry({
        phase: "memory",
        eventCode: "browser.memory.sampled",
        message: `Browser memory sampled: ${reason}`,
        fields: {
          reason,
          ...collectBrowserMemorySnapshot(),
          ...queryCacheSummary(),
        },
      });
    };

    const initialTimer = window.setTimeout(() => emitMemorySample("route_settled"), 1_000);
    const interval = frontendVisible
      ? window.setInterval(() => emitMemorySample("periodic"), BROWSER_MEMORY_SAMPLE_INTERVAL_MS)
      : null;
    return () => {
      window.clearTimeout(initialTimer);
      if (interval !== null) {
        window.clearInterval(interval);
      }
    };
  }, [emitBrowserTelemetry, frontendVisible, location.pathname, queryClient]);

  useEffect(() => {
    function handlePopState() {
      emitBrowserTelemetry({
        phase: "navigation",
        eventCode: "browser.history.pop_state",
        message: `popstate -> ${window.location.pathname || "/"}`,
      });
    }

    window.addEventListener("popstate", handlePopState);
    return () => {
      window.removeEventListener("popstate", handlePopState);
    };
  }, [emitBrowserTelemetry]);

  useEffect(() => {
    const originalWarn = window.console.warn.bind(window.console) as Console["warn"];
    const originalError = window.console.error.bind(window.console) as Console["error"];

    window.console.warn = ((...args: Parameters<Console["warn"]>) => {
      if (shouldCaptureConsoleTelemetry(args as unknown[])) {
        emitBrowserTelemetry({
          phase: "console",
          eventCode: "browser.console.warn",
          message: summarizeConsoleArgs(args as unknown[], 240) || "Console warn",
          level: "warning",
          fields: {
            argsPreview: summarizeConsoleArgs(args as unknown[], 1200),
          },
        });
      }
      originalWarn(...args);
    }) as Console["warn"];

    window.console.error = ((...args: Parameters<Console["error"]>) => {
      emitBrowserTelemetry({
        phase: "console",
        eventCode: "browser.console.error",
        message: summarizeConsoleArgs(args as unknown[], 240) || "Console error",
        level: "error",
        fields: {
          argsPreview: summarizeConsoleArgs(args as unknown[], 1200),
        },
      });
      originalError(...args);
    }) as Console["error"];

    return () => {
      window.console.warn = originalWarn;
      window.console.error = originalError;
    };
  }, [emitBrowserTelemetry]);

  useEffect(() => {
    function handleWindowError(event: ErrorEvent) {
      const target = event.target;
      if (target instanceof Element && target !== document.documentElement && target !== document.body) {
        const resourceUrl = target instanceof HTMLLinkElement
          ? target.href
          : target instanceof HTMLScriptElement
            ? target.src
            : target instanceof HTMLImageElement
              ? target.currentSrc || target.src
              : target.getAttribute("src") || target.getAttribute("href") || "";

        emitBrowserTelemetry({
          phase: "error",
          eventCode: "browser.resource.error",
          message: resourceUrl ? `Resource failed to load: ${resourceUrl}` : "Resource failed to load",
          level: "error",
          fields: {
            resourceUrl,
            tagName: target.tagName.toLowerCase(),
          },
        });
        recoverFromBuiltAssetResourceError(resourceUrl, globalThis.window, emitBrowserTelemetry);
        return;
      }

      const stack = event.error instanceof Error ? event.error.stack || "" : "";
      emitBrowserTelemetry({
        phase: "error",
        eventCode: "browser.page.error",
        message: event.message || "Uncaught browser error",
        level: "error",
        fields: {
          filename: event.filename,
          lineno: event.lineno,
          colno: event.colno,
          stack: stack || summarizeConsoleArgs([event.error], 1200),
        },
      });
    }

    function handleUnhandledRejection(event: PromiseRejectionEvent) {
      emitBrowserTelemetry({
        phase: "error",
        eventCode: "browser.promise.rejected",
        message: summarizeConsoleArgs([event.reason], 240) || "Unhandled promise rejection",
        level: "error",
        fields: {
          reason: summarizeConsoleArgs([event.reason], 1200),
        },
      });
    }

    window.addEventListener("error", handleWindowError, true);
    window.addEventListener("unhandledrejection", handleUnhandledRejection);
    return () => {
      window.removeEventListener("error", handleWindowError, true);
      window.removeEventListener("unhandledrejection", handleUnhandledRejection);
    };
  }, [emitBrowserTelemetry]);

  useEffect(() => {
    if (shutdownLocallyComplete) {
      setShutdownOpen(true);
      setShutdownSettled(true);
      setShutdownTitle(shutdownLocallyCompleteTitle);
      setShutdownDetail(shutdownLocallyCompleteDetail);
      if (!shutdownLocalCompletionLoggedRef.current) {
        shutdownLocalCompletionLoggedRef.current = true;
        emitBrowserTelemetry(
          buildShutdownLocallyCompleteTelemetry(
            workbench?.frontendOrphaned || workbench?.lifecycleConsistency === "orphaned_browser"
              ? "frontend_orphaned"
              : "backend_unreachable",
          ),
          { preferBeacon: true },
        );
      }
      return;
    }

    if (!workbench) {
      return;
    }

    const closing = workbench.desiredState === "closed" && workbench.observedState !== "closed";
    const failed = (workbench.phase === "failed" && workbench.desiredState === "closed")
      || isFrontendOrphanedWorkbench(workbench);

    if (failed) {
      if (lifecycleOverlayDismissedRef.current) {
        return;
      }
      setShutdownRequested(false);
      setShutdownOpen(true);
      setShutdownSettled(true);
      setShutdownTitle(shutdownHeading);
      setShutdownDetail(workbench.failureMessage || shutdownErrorBody);
      return;
    }

    if (closing) {
      if (lifecycleOverlayDismissedRef.current) {
        return;
      }
      setShutdownOpen(true);
      setShutdownSettled(false);
      setShutdownTitle(shutdownHeading);
      setShutdownDetail(workbench.statusLine || shutdownBody);
      return;
    }

    if (!shutdownRequested) {
      return;
    }

    if (workbench.desiredState === "closed" && workbench.observedState === "closed") {
      if (lifecycleOverlayDismissedRef.current) {
        return;
      }
      setShutdownOpen(true);
      setShutdownSettled(true);
      setShutdownTitle(shutdownHeading);
      setShutdownDetail(workbench.statusLine || shutdownBody);
    }
  }, [
    emitBrowserTelemetry,
    shutdownBody,
    shutdownErrorBody,
    shutdownHeading,
    shutdownLocallyComplete,
    shutdownLocallyCompleteDetail,
    shutdownLocallyCompleteTitle,
    shutdownRequested,
    workbench,
  ]);

  useEffect(() => {
    if (!restartRequested || !workbench) {
      return;
    }

    const failed = workbench.phase === "failed";
    const ready = workbench.desiredState === "open"
      && workbench.observedState === "open"
      && workbench.backendHealthy
      && workbench.browserWindowAlive;
    const preparing = restartPhaseRef.current === "preparing";
    const switching = restartPhaseRef.current === "switching";
    if (preparing && !failed) {
      // Preparation runs against the live workbench. The window must stay
      // usable, so this status poll never opens the blocking overlay here;
      // the update banner owns the non-blocking progress state instead.
      return;
    }
    const waitingTitle = preparing ? updatePreparingTitle : restartHeading;
    const waitingBody = preparing
      ? updatePreparingBody
      : switching
        ? restartSwitchingBody
        : restartBody;
    // Update copy owns the overlay: a generic "workbench is running" status
    // line must not replace "preparing" or "switching" mid-update.
    const waitingDetail = restartPhaseRef.current === "restarting"
      ? (workbench.statusLine || waitingBody)
      : waitingBody;

    if (failed && restartWaitsForDocumentReloadRef.current) {
      if (lifecycleOverlayDismissedRef.current) {
        return;
      }
      setShutdownOpen(true);
      setShutdownSettled(false);
      setShutdownTitle(waitingTitle);
      setShutdownDetail(restartDetailWithActiveWorkNotice(waitingDetail, activeWorkRestartNotice));
      return;
    }

    if (failed) {
      if (lifecycleOverlayDismissedRef.current) {
        return;
      }
      restartPhaseRef.current = "idle";
      setRestartPhase("idle");
      setRestartRequested(false);
      setShutdownOpen(true);
      setShutdownSettled(true);
      setShutdownTitle(restartUnconfirmedTitle);
      setShutdownDetail(workbench.failureMessage || restartErrorBody);
      return;
    }

    if (ready && restartWaitsForDocumentReloadRef.current) {
      if (lifecycleOverlayDismissedRef.current) {
        return;
      }
      setShutdownOpen(true);
      setShutdownSettled(false);
      setShutdownTitle(waitingTitle);
      setShutdownDetail(restartDetailWithActiveWorkNotice(waitingDetail, activeWorkRestartNotice));
      return;
    }

    if (ready) {
      lifecycleOverlayDismissedRef.current = false;
      restartPhaseRef.current = "idle";
      setRestartPhase("idle");
      setRestartRequested(false);
      setShutdownOpen(true);
      setShutdownSettled(true);
      setShutdownTitle(restartCompleteTitle);
      setShutdownDetail(workbench.statusLine || restartCompleteBody);
      if (restartCompletionDismissTimerRef.current === null) {
        restartCompletionDismissTimerRef.current = window.setTimeout(() => {
          restartCompletionDismissTimerRef.current = null;
          setShutdownOpen(false);
        }, 1_600);
      }
      return;
    }

    if (lifecycleOverlayDismissedRef.current) {
      return;
    }
    setShutdownOpen(true);
    setShutdownSettled(false);
    setShutdownTitle(restartHeading);
    setShutdownDetail(restartDetailWithActiveWorkNotice(workbench.statusLine || restartBody, activeWorkRestartNotice));
  }, [
    activeWorkRestartNotice,
    restartBody,
    restartCompleteBody,
    restartCompleteTitle,
    restartErrorBody,
    restartHeading,
    restartPhase,
    restartUnconfirmedTitle,
    restartRequested,
    workbench,
  ]);

  useEffect(() => clearRestartCompletionDismissTimer, [clearRestartCompletionDismissTimer]);

  // Health passing while /api/runtime/summary keeps failing means a half-dead
  // backend: the runtime card must say "status unavailable" at caution grade
  // instead of letting the shell stay a pure green "connected".
  // TanStack v5 keeps the previous data when a refetch fails, so a stale cache
  // next to isError=true is exactly the half-dead shape — isError itself means
  // retries were exhausted and the feed is down; enabled: shellStartupDataReady
  // already gates the first load, so no data fallback is needed here.
  const runtimeSummaryUnavailable = runtimeQuery.isError;
  const rightStatusCards: SystemStatusCard[] = [
    {
      id: "frontend",
      label: t("systemFrontend"),
      value: frontendStateLabel,
      tone: frontendSystemTone(frontendState),
    },
    {
      id: "backend",
      label: t("systemBackend"),
      value: backendStateLabel,
      tone: backendSystemTone(backendState),
    },
    applyRuntimeSummaryOutage(
      {
        id: "runtime",
        label: t("systemRuntime"),
        value: runtimeControllerLabel,
        tone: runtimeControllerTone(runtimeControllerState),
      },
      runtimeSummaryUnavailable,
      t("systemRuntime_unavailable"),
    ),
  ];
  const primaryStatusCard = pickPrimarySystemStatusCard(rightStatusCards);
  // Code-freshness: a behind instance must say "restart recommended" at
  // caution grade (never overriding a real failure); an undetectable version
  // stops reading as a green "connected" and says it cannot be measured.
  const codeFreshnessOverride = codeFreshnessCardOverride(codeFreshnessQuery.data?.verdict);
  const effectivePrimaryStatusCard = codeFreshnessOverride
    ? {
        ...primaryStatusCard,
        value: t(codeFreshnessOverride.valueKey),
        ...(codeFreshnessOverride.tone && primaryStatusCard.tone !== "failed"
          ? { tone: codeFreshnessOverride.tone }
          : {}),
      }
    : primaryStatusCard;
  const codeFreshnessStatusPart = codeFreshnessOverride
    ? `${t("codeFreshnessTitle")}: ${t(codeFreshnessOverride.valueKey)}`
    : "";
  const statusSummaryTitle = [
    rightStatusCards.map((item) => `${item.label}: ${item.value}`).join(" · "),
    codeFreshnessStatusPart,
  ].filter(Boolean).join(" · ");
  const statusSummaryAriaLabel = codeFreshnessOverride
    ? statusSummaryTitle
    : `${effectivePrimaryStatusCard.label} ${effectivePrimaryStatusCard.value}`;
  // Dead-indicator rescue: when the primary card reads failed, the status chip
  // becomes an explicit retry affordance that re-probes backend health and the
  // runtime summary immediately; normal states stay display-only.
  const statusRetryable = effectivePrimaryStatusCard.tone === "failed";
  const retryStatusProbes = useCallback(() => {
    emitBrowserTelemetry({
      phase: "api",
      eventCode: "browser.user_action.status_probe_retry_requested",
      message: "User requested a status probe retry from the top bar.",
      fields: { action: "status_retry" },
    });
    void queryClient.invalidateQueries({ queryKey: queryKeys.backendHealth() });
    void queryClient.invalidateQueries({ queryKey: queryKeys.runtimeSummary() });
  }, [emitBrowserTelemetry, queryClient]);
  const renderActiveWorkItem = (item: ActiveWorkIndicatorItem | RuntimeTaskMenuItem, index: number) => {
    const detailAria = [item.label, statusLabel(item.status), item.summary].filter(Boolean).join(" · ");
    const detailCopy = (
      <div className={styles.activeWorkDetailCopy}>
        <div className={styles.activeWorkDetailTitle}><strong>{item.label}</strong></div>
        {item.summary ? <p title={item.fullSummary || item.summary}>{item.summary}</p> : null}
      </div>
    );
    return (
      <li key={`${item.kind}-${item.runId || item.status}-${index}`} className={styles.activeWorkDetailItem}>
        <span className={`${styles.activeWorkItemDot} ${systemToneToDotClass(item.tone)}`} aria-hidden="true" />
        {item.href ? (
          <Link
            className={styles.activeWorkDetailLink}
            to={item.href}
            aria-label={item.staleFailure ? `${detailAria} · ${t("activeWorkStaleFailureHint")}` : detailAria}
            title={item.staleFailure ? t("activeWorkStaleFailureHint") : undefined}
            onClick={closeActiveWorkMenu}
          >
            {detailCopy}
          </Link>
        ) : detailCopy}
        <VStatusChip tone={systemToneToStatus(item.tone)} className={styles.activeWorkItemToneChip}>
          {statusLabel(item.status)}
        </VStatusChip>
      </li>
    );
  };

  return (
    <div
      className={styles.shell}
      data-theme={theme}
      data-desktop-shell={desktopShell ? "electron" : "browser"}
      data-vui-app="workbench"
      data-theme-background={themeBackgroundImageUrl ? "custom" : "default"}
      data-theme-background-readability={themeBackgroundImageUrl ? themeBackgroundReadability : undefined}
      data-shell="workbench"
      data-browser-role="workbench"
      style={shellStyle}
    >
      <HumanAttentionNotifier startupReady={shellOptionalReady} />
      {startupOverlayActive && !shutdownOpen ? (
        <div
          className={styles.startupOverlay}
          role="status"
          aria-live="polite"
          aria-busy={startupPanel.tone !== "failed"}
        >
          <div className={styles.startupPanel}>
            <div className={styles.startupSpinner} aria-hidden="true">
              <LoaderCircle
                size={24}
                className={startupPanel.tone === "failed" ? styles.shutdownIconStill : styles.shutdownIconSpin}
              />
            </div>
            <div className={styles.startupCopy}>
              <span className={styles.startupKicker}>{startupPanel.stage}</span>
              <strong>{startupPanel.title}</strong>
              <p>{startupPanel.detail}</p>
            </div>
          </div>
        </div>
      ) : null}
      {shutdownOpen ? (
        <div className={styles.shutdownOverlay} role="status" aria-live="polite" aria-busy={!shutdownSettled}>
          <div className={styles.shutdownPanel}>
            <LoaderCircle size={22} className={shutdownSettled ? styles.shutdownIconStill : styles.shutdownIconSpin} />
            <div className={styles.shutdownCopy}>
              <strong>{shutdownTitle}</strong>
              <p>{shutdownDetail}</p>
              {!shutdownSettled || lifecycleAction === "restart" ? (
                <VButton
                  type="button"
                  variant="secondary"
                  className={styles.shutdownCancelButton}
                  onPress={shutdownSettled ? () => setShutdownOpen(false) : cancelLifecycleWait}
                  isDisabled={lifecycleCancelPending}
                >
                  {shutdownSettled
                    ? closeLifecycleNoticeLabel
                    : lifecycleCancelPending
                    ? cancellingLifecycleLabel
                    : lifecycleAction === "restart"
                      ? !restartRequested && !lifecycleCommandId.trim()
                        ? closeLifecycleNoticeLabel
                        : cancelRestartLabel
                      : cancelShutdownLabel}
                </VButton>
              ) : null}
            </div>
          </div>
        </div>
      ) : null}
      <header className={styles.topBar}>
        <div className={styles.brandBlock} data-shell-group="brand">
          {returnNavigationTarget ? (
            <VIconButton
              type="button"
              variant="secondary"
              className={styles.returnButton}
              onPress={handleReturnNavigation}
              label={returnNavigationLabel}
              title={returnNavigationLabel}
              icon={<ArrowLeft size={16} />}
            />
          ) : null}
        </div>

        <nav className={styles.nav} data-shell-group="navigation" aria-label={lang === "en" ? "Primary navigation" : "主导航"}>
          {chatEnabled ? (
            <VRouteLinkButton
              chrome="shell-nav"
              icon={<MessagesSquare size={16} aria-hidden="true" className="primaryNavIcon" />}
              to="/chat"
              className={shellPrimaryNavClass(location.pathname, "/chat")}
              aria-current={isShellPrimaryNavActive(location.pathname, "/chat") ? "page" : undefined}
              onPointerEnter={() => preloadChatRouteForNav("pointerenter")}
              onFocus={() => preloadChatRouteForNav("focus")}
              onClick={(event) => handlePrimaryNavClick(event, "/chat")}
            >
              {t("navChat")}
            </VRouteLinkButton>
          ) : (
            <span className={`${styles.navLink} ${styles.navLinkDisabled}`} aria-disabled="true" title={lang === "en" ? "Chat is disabled" : "对话未启用"}>
              <MessagesSquare size={16} aria-hidden="true" className="primaryNavIcon" />{t("navChat")}
            </span>
          )}
          <SpecialistAgentMenu
            lang={lang}
            enabled={chatEnabled}
            className={styles.navLink}
            activeClassName={`${styles.navLink} ${styles.navLinkActive}`}
            onNavigate={navigatePrimaryNav}
            onOpenFinance={openFinancialAssistantFromMenu}
          />
          <VRouteLinkButton
            chrome="shell-nav"
            icon={<UsersRound size={16} aria-hidden="true" className="primaryNavIcon" />}
            to="/teams"
            className={shellPrimaryNavClass(location.pathname, "/teams")}
            aria-current={isShellPrimaryNavActive(location.pathname, "/teams") ? "page" : undefined}
            onPointerEnter={() => preloadPrimaryRouteChunkForNav("teams", "pointerenter")}
            onFocus={() => preloadPrimaryRouteChunkForNav("teams", "focus")}
            onClick={(event) => handlePrimaryNavClick(event, "/teams")}
          >
            {t("navTeams")}
          </VRouteLinkButton>
          <VRouteLinkButton
            chrome="shell-nav"
            icon={<BookOpen size={16} aria-hidden="true" className="primaryNavIcon" />}
            to="/memory"
            className={shellPrimaryNavClass(location.pathname, "/memory")}
            aria-current={isShellPrimaryNavActive(location.pathname, "/memory") ? "page" : undefined}
            onPointerEnter={() => preloadPrimaryRouteChunkForNav("memory", "pointerenter")}
            onFocus={() => preloadPrimaryRouteChunkForNav("memory", "focus")}
            onClick={(event) => handlePrimaryNavClick(event, "/memory")}
          >
            {t("navMemory")}
          </VRouteLinkButton>
          <VRouteLinkButton
            chrome="shell-nav"
            icon={<Bot size={16} aria-hidden="true" className="primaryNavIcon" />}
            to="/agents"
            className={shellPrimaryNavClass(location.pathname, "/agents")}
            aria-current={isShellPrimaryNavActive(location.pathname, "/agents") ? "page" : undefined}
            onClick={(event) => handlePrimaryNavClick(event, "/agents")}
            onPointerEnter={() => {
              preloadPrimaryRouteChunkForNav("agents", "pointerenter");
              // C1.1: soft-warm Agents structured workbench copy (not flat TranslationKey).
              void import("../i18n/loadAgentsWorkbenchCopy").then((module) => {
                module.prefetchAgentsWorkbenchCopy();
              });
            }}
            onFocus={() => preloadPrimaryRouteChunkForNav("agents", "focus")}
          >
            {t("navAgents")}
          </VRouteLinkButton>
        </nav>
        <div className={styles.topBarActions} data-shell-group="top-bar-actions">
          <MobilePairingTopBarEntry lang={lang} />
        </div>
        <div className={styles.mobileNav} data-shell-group="mobile-navigation">
          <VButton
            contentLayout="plain"
            variant="ghost"
            aria-label={(lang === "en" ? "Navigate · " : "切换页面 · ") + activePrimaryRouteLabel}
            aria-expanded={utilityOpen && mobileNavigationOpen}
            aria-controls="shell-mobile-route-menu"
            onPress={() => {
              clearPopoverSwitchTimer();
              setActiveWorkOpen(false);
              setUtilityOpen(true);
              setMobileNavigationOpen(true);
            }}
          >
            <Menu size={16} aria-hidden="true" />
            <span className={styles.mobileNavLabel}>{activePrimaryRouteLabel}</span>
          </VButton>
        </div>

        <div className={styles.windowDragRegion} data-shell-group="window-drag-region" aria-hidden="true" />
        <div className={styles.topBarStatusStack} data-shell-group="top-bar-status">
        {updateBannerVisible ? (
          <VPopover
            onOpenChange={(open) => { if (open) void refreshUpdateFreshness(queryClient); }}
            align="end"
            side="bottom"
            sideOffset={8}
            aria-label={lang === "en" ? "Update notification" : "更新通知"}
            contentClassName={styles.updateBannerPopover}
            trigger={(
              <VButton variant="ghost" contentLayout="plain" className={styles.activeWorkTrigger}
                aria-label={lang === "en" ? "Update notification" : "更新通知"}
                title={updateBannerText.title}>
                <span className={styles.activeWorkTriggerContent}>
                  <ArrowUpCircle size={16} className="sm:hidden" aria-hidden="true" />
                  <span className="max-sm:sr-only">
                    {updatePreparationActive
                      ? (lang === "en" ? "Preparing update" : "正在准备更新")
                      : updateBannerTriggerLabel(lang, reloadActionActive)}
                  </span>
                  <ChevronDown size={12} className="max-sm:hidden" aria-hidden="true" />
                </span>
              </VButton>
            )}
          >
            <div className={styles.updateBanner} role="status" data-shell-group="update-banner"
              data-update-action={effectiveAction}>
              <div className={styles.updateBannerCopy}>
                <strong className={styles.updateBannerTitle}>{updateBannerText.title}</strong>
                <span className={styles.updateBannerDetail}>{updateBannerText.detail}</span>
              </div>
              {updateBannerRestartNotice ? (
                <span className={styles.updateBannerNote}>{updateBannerRestartNotice}</span>
              ) : null}
              <div className={styles.updateBannerActions}>
                {reloadActionActive ? (
                  <VButton type="button" variant="secondary"
                    className={styles.updateBannerRestartButton}
                    onPress={effectiveFreshnessAction.needsSwitchFirst ? switchAndReloadPage : () => { window.location.reload(); }}
                    isDisabled={switchAndReloadState === "pending"}
                    title={updateBannerReloadActionLabel}>
                    {updateBannerReloadActionLabel}
                  </VButton>
                ) : assistantReloadActionActive ? (
                  <VButton type="button" variant="secondary"
                    className={styles.updateBannerRestartButton}
                    onPress={reloadAssistantHost}
                    isDisabled={assistantReloadState === "pending"}
                    title={assistantReloadState === "busy"
                      ? assistantHostBusyNote(lang)
                      : assistantReloadState === "failed"
                        ? assistantHostReloadFailedNote(lang)
                        : updateBannerAssistantReloadLabel(lang)}>
                    {updateBannerAssistantReloadLabel(lang)}
                  </VButton>
                ) : (
                  <VButton type="button" variant="secondary"
                    className={styles.updateBannerRestartButton}
                    onPress={() => setConfirmUpdate(true)} isDisabled={updateBannerRestartDisabled}
                    title={updateBannerRestartNotice || updateBannerRestartActionLabel}>
                    {updateBannerRestartActionLabel}
                  </VButton>
                )}
                <VButton type="button" variant="ghost" onPress={dismissUpdateBanner}
                  isDisabled={updatePreparationActive}
                  title={updatePreparationActive
                    ? (lang === "en" ? "Preparation continues in the background." : "更新准备仍在后台继续。")
                    : updateBannerDismissActionLabel}>
                  {lang === "en" ? "Dismiss" : "暂不提醒"}
                </VButton>
              </div>
            </div>
          </VPopover>
        ) : null}
        <VConfirmDialog open={confirmUpdate && updateBannerVisible && !updateBannerRestartDisabled}
          onOpenChange={setConfirmUpdate} title={lang === "en" ? "Update and restart?" : "更新并重启？"}
          description={updateConfirmation} confirmLabel={lang === "en" ? "Confirm update" : "确认更新"}
          cancelLabel={lang === "en" ? "Cancel" : "取消"} onConfirm={() => {
            setConfirmUpdate(false);
            if (updateBannerVisible && !updateBannerRestartDisabled && !reloadActionActive && !assistantReloadActionActive) {
              void beginRestart("update");
            }
          }} />
        <PlatformVersionBadge health={backendHealthQuery.data} lang={lang} freshnessAction={effectiveAction} />
        </div>
        <div className={styles.activeWorkSlot} data-shell-group="active-work">
          {showTaskCenterLink && (
            <VRouteLinkButton chrome="shell-nav" className={styles.taskCenterLink} to={TASK_CENTER_HREF}
              onPointerEnter={() => preloadChatRouteForNav("pointerenter")}
              onFocus={() => preloadChatRouteForNav("focus")}
              onClick={event => handlePrimaryNavClick(event, TASK_CENTER_HREF)}>
              {lang === "zh" ? "任务中心" : "Task center"}
            </VRouteLinkButton>
          )}
          <VPopover
            open={activeWorkOpen}
            onOpenChange={(open) => {
              clearPopoverSwitchTimer();
              setActiveWorkOpen(open);
              if (open) {
                closeUtilityMenu();
                if (Date.now() - runtimeQuery.dataUpdatedAt >= 5_000) void runtimeQuery.refetch({ cancelRefetch: false });
              }
            }}
            align="end"
            side="bottom"
            sideOffset={8}
            aria-label={activeTasksLabel}
            contentClassName={styles.activeWorkPopoverContent}
            trigger={(
              <VButton
                type="button"
                variant="ghost"
                contentLayout="plain"
                className={styles.activeWorkTrigger}
                aria-expanded={activeWorkOpen}
                aria-label={lang === "en" ? "Running" : "运行中"}
                title={`${activeTasksLabel} · ${statusSummaryTitle}`}
                onPointerDownCapture={() => {
                  if (utilityOpen) schedulePopoverSwitch(() => setActiveWorkOpen(true));
                  closeUtilityMenu();
                }}
              >
                <span className={styles.activeWorkTriggerContent}>
                  <span className={`${styles.activeWorkTriggerDot} ${systemToneToDotClass(effectivePrimaryStatusCard.tone)}`} aria-hidden="true" />
                  {!showTaskCenterLink && <span className="max-[480px]:sr-only">{lang === "en" ? "Running" : "运行中"}</span>}
                  <strong>{activeWorkCountDisplay}</strong>
                  <ChevronDown size={13} aria-hidden="true" />
                </span>
              </VButton>
            )}
          >
            <section className={styles.activeWorkPanel} aria-label={activeTasksLabel}>
              <div className={styles.activeWorkDetailHeader}>
                <strong>{activeTasksLabel}</strong>
                <span>{researchUnavailable ? (lang === "en" ? "Partial status" : "状态待确认") : activeWorkUnavailable
                  ? (lang === "en" ? "Unavailable" : "暂不可用")
                  : activeWorkLoading
                    ? (lang === "en" ? "Checking" : "正在检查")
                    : `${activeWorkCountDisplay} ${t("activeWorkCountSuffix")}`}</span>
              </div>
              {chatEnabled && (
                <VRouteLinkButton chrome="shell-nav" to={TASK_CENTER_HREF} onClick={() => setActiveWorkOpen(false)}>
                  {lang === "zh" ? "打开任务中心" : "Open task center"}
                </VRouteLinkButton>
              )}
              {activeWorkIndicator?.items.length || taskMenuRuntimeTasks.length ? (
                <ul className={styles.activeWorkDetailList}>
                  {activeWorkIndicator?.items.map(renderActiveWorkItem)}
                  {taskMenuRuntimeTasks.map((task, index) => renderActiveWorkItem(runtimeTaskMenuItem(task), (activeWorkIndicator?.items.length ?? 0) + index))}
                </ul>
              ) : null}
              {activeWorkStaleFailures.length ? (
                <div className={styles.activeWorkStaleSection}>
                  <div className={styles.activeWorkStaleHeader}>
                    <span className={`${styles.activeWorkItemDot} ${systemToneToDotClass("caution")}`} aria-hidden="true" />
                    <strong>{t("activeWorkStaleFailureSection")}</strong>
                  </div>
                  <ul className={styles.activeWorkDetailList}>
                    {activeWorkStaleFailures.map(renderActiveWorkItem)}
                  </ul>
                </div>
              ) : null}
              {researchWarning && <p className={styles.activeWorkEmpty} role="status">{researchWarning}</p>}
              {!researchUnavailable && !activeWorkIndicator?.items.length && !taskMenuRuntimeTasks.length ? <p className={styles.activeWorkEmpty}>{activeWorkUnavailable
                ? (lang === "en" ? "Unable to read active tasks." : "暂时无法读取进行中的任务。")
                : activeWorkLoading
                  ? (lang === "en" ? "Checking active tasks…" : "正在检查进行中的任务…")
                  : activeWorkIndicator && activeWorkStaleFailures.length
                    ? t("activeWorkEmptyStaleFailure")
                    : t("activeWorkEmpty")}</p> : null}
            </section>
          </VPopover>
          <OperationNotificationsButton lang={lang} />
          <WorkbenchConnectionNotice
            unavailable={connectionNoticeVisible({
              unavailable: backendHealthUnavailable,
              failureCount: healthFailureStreakRef.current.count,
              failureStartedAt: healthFailureStreakRef.current.startedAt,
              failedAt: backendHealthQuery.errorUpdatedAt ?? 0,
              startupOverlayActive,
              shutdownOpen,
            })}
            lang={lang}
            desktopShell={desktopShell}
            recovering={restartRequested || shutdownRequested}
            failureStartedAt={healthFailureStreakRef.current.startedAt}
            failedAt={backendHealthQuery.errorUpdatedAt}
            onRecover={() => { void beginRestart(); }}
            onRetry={() => { void backendHealthQuery.refetch(); }}
          />
        </div>
      <div className={styles.settingsSlot} data-shell-group="settings">
        <VButton variant="ghost" className={styles.settingsTrigger} aria-label={lang === "en" ? "Changes" : "变更"} title={shellGitTriggerTitle}
          aria-pressed={projectUtilities.opened && projectUtilities.selected && projectUtilities.model.activeId === "project_git"}
          onPress={() => { closeUtilityMenu(); openProjectUtilityRail("project_git"); }}>
          <span className={styles.settingsTriggerIconSlot}><GitBranch size={17} />{(shellGitStatus?.counts.total ?? 0) > 0 ? <span className={styles.settingsTriggerAlertDot} aria-hidden="true" /> : null}</span>
        </VButton>
        <VButton variant="ghost" className={styles.settingsTrigger} aria-label={lang === "en" ? "Notifications" : "通知"} title={agentBroadcastTriggerLabel}
          aria-pressed={noticesOpen}
          onPress={() => { closeUtilityMenu(); openProjectUtilityRail("project_notices"); }}>
          <span className={styles.settingsTriggerIconSlot}><Bell size={17} />{agentBroadcastHasUnread ? <span className={styles.settingsTriggerAlertDot} aria-hidden="true" /> : null}</span>
        </VButton>

        <VPopover
          open={utilityOpen}
          onOpenChange={(open) => {
            clearPopoverSwitchTimer();
            setUtilityOpen(open);
            if (open) setActiveWorkOpen(false);
            if (!open) {
              setMobileNavigationOpen(false);
            }
          }}
          align="end"
          side="bottom"
          sideOffset={10}
          aria-label={settingsAndToolsLabel}
          contentClassName={styles.settingsPopoverContent}
          trigger={(
            <VButton
              type="button"
              variant="ghost"
              contentLayout="plain"
              className={utilityOpen ? `${styles.settingsTrigger} ${styles.settingsTriggerOpen}` : styles.settingsTrigger}
              aria-haspopup="dialog"
              aria-expanded={utilityOpen}
              aria-label={settingsLabel}
              title={settingsLabel}
              onPointerEnter={() => preloadSettingsSurfaceChunk("pointerenter", "settings-menu", { soft: true })}
              onFocus={() => preloadSettingsSurfaceChunk("focus", "settings-menu", { soft: true })}
              onPointerDownCapture={() => {
                if (activeWorkOpen) schedulePopoverSwitch(() => setUtilityOpen(true));
                setActiveWorkOpen(false);
              }}
            >
              <Settings size={17} aria-hidden="true" />
            </VButton>
          )}
        >
          <div className={styles.settingsPopoverBody}>
             <div className={styles.settingsStatus} title={statusSummaryTitle} aria-label={statusSummaryAriaLabel}>
               <span className={`${styles.statusSummaryDot} ${systemToneToDotClass(effectivePrimaryStatusCard.tone)}`} aria-hidden="true" />
               <span>{effectivePrimaryStatusCard.value}</span>
               {statusRetryable ? <VButton variant="ghost" density="compact" aria-label={lang === "zh" ? "重试连接检查" : "Retry connection check"} onPress={retryStatusProbes}>{lang === "zh" ? "重试" : "Retry"}</VButton> : null}
             </div>
            <VButton
              type="button"
              variant="ghost"
              contentLayout="plain"
              className={styles.mobileRouteToggle}
              aria-expanded={mobileNavigationOpen}
              aria-controls="shell-mobile-route-menu"
              onPress={() => setMobileNavigationOpen((open) => !open)}
            >
              <span className={styles.settingsRowContent}>
                <Menu size={15} aria-hidden="true" />
                <span className={styles.settingsRowLabel}>{lang === "en" ? "Navigation" : "导航"}</span>
                <ChevronRight size={15} className={mobileNavigationOpen ? styles.settingsRowChevronOpen : styles.settingsRowChevron} aria-hidden="true" />
              </span>
            </VButton>
            <nav id="shell-mobile-route-menu" className={mobileNavigationOpen ? `${styles.mobileRouteMenu} ${styles.mobileRouteMenuOpen}` : styles.mobileRouteMenu} aria-label={lang === "en" ? "Primary navigation" : "主导航"}>
              {chatEnabled ? (
                <VRouteLinkButton
                  chrome="shell-nav"
                  to="/chat"
                  className={shellMobileNavClass(location.pathname, "/chat")}
                  aria-current={isShellPrimaryNavActive(location.pathname, "/chat") ? "page" : undefined}
                  onClick={() => {
                    preloadChatRouteForNav("click");
                    closeUtilityMenu();
                  }}
                >
                  {t("navChat")}
                </VRouteLinkButton>
              ) : <span className={styles.mobileRouteLink} aria-disabled="true">{t("navChat")}</span>}
              <SpecialistAgentMenu
                lang={lang}
                enabled={chatEnabled}
                className={styles.mobileRouteLink}
                activeClassName={`${styles.mobileRouteLink} ${styles.mobileRouteLinkActive}`}
                onNavigate={(to) => {
                  closeUtilityMenu();
                  navigatePrimaryNav(to);
                }}
                onOpenFinance={() => {
                  closeUtilityMenu();
                  openFinancialAssistantFromMenu();
                }}
              />
              <VRouteLinkButton chrome="shell-nav" to="/teams" className={shellMobileNavClass(location.pathname, "/teams")} aria-current={isShellPrimaryNavActive(location.pathname, "/teams") ? "page" : undefined} onClick={closeUtilityMenu}>{t("navTeams")}</VRouteLinkButton>
              <VRouteLinkButton chrome="shell-nav" to="/memory" className={shellMobileNavClass(location.pathname, "/memory")} aria-current={isShellPrimaryNavActive(location.pathname, "/memory") ? "page" : undefined} onClick={closeUtilityMenu}>{t("navMemory")}</VRouteLinkButton>
              <VRouteLinkButton chrome="shell-nav" to="/agents" className={shellMobileNavClass(location.pathname, "/agents")} aria-current={isShellPrimaryNavActive(location.pathname, "/agents") ? "page" : undefined} onClick={closeUtilityMenu}>{t("navAgents")}</VRouteLinkButton>
            </nav>

            <Suspense fallback={null}>
              <LazyAppShellSettingsMenu lang={lang} theme={theme} themeSyncState={themeSyncState} themePending={themePending} onThemeChange={selectTheme}
                onClose={closeUtilityMenu} onRefresh={refreshFrontend}
                refreshDisabled={restartRequested || shutdownRequested || (shutdownInFlight && !shutdownSettled)} />
            </Suspense>
          </div>
        </VPopover>
      </div>
      </header>

      <div className={styles.mainArea}>
      <div className={styles.contentFrame} data-testid="workbench-content-frame">
        <VSplitWorkspace className={styles.projectWorkspace} main={<><CompanionDesktopAttention startupReady={shellOptionalReady} /><VWorkbenchFrame flush={location.pathname === "/chat" || location.pathname === "/teams"}><WorkbenchStartupReadyContext.Provider value={reportRouteStartupReady}>{routeContent}</WorkbenchStartupReadyContext.Provider></VWorkbenchFrame></>}
          aside={projectUtilityFallback && !projectUtilityOverlay ? <Suspense fallback={null}><ShellProjectUtilities lang={lang} onOpenSession={(id) => chatRoute.openSession(id, { surface: "chat", telemetrySource: "shell_project_utility" })} /></Suspense> : undefined}
          resize={{ layoutId: WORKBENCH_LAYOUT_IDS.projectUtilities, aside: { defaultWidth: 420, minWidth: 320, maxWidth: 640 } }} />
      </div>
      </div>
      <VDialog open={projectUtilityFallback && projectUtilityOverlay} onOpenChange={(open) => { if (!open) collapseProjectUtilityRail(); }} title={lang === "zh" ? "项目工具" : "Project tools"} size="xl" hideClose contentClassName={styles.projectUtilityOverlay}>
        <Suspense fallback={null}><ShellProjectUtilities lang={lang} onOpenSession={(id) => chatRoute.openSession(id, { surface: "chat", telemetrySource: "shell_project_utility" })} /></Suspense>
      </VDialog>

    </div>
  );
}
