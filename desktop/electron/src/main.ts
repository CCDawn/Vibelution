import { BrowserWindow, Notification, app, dialog, ipcMain, nativeImage, nativeTheme, protocol, screen, shell, type IpcMainEvent, type IpcMainInvokeEvent } from "electron";
import { createHash, randomUUID } from "node:crypto";
import { requestRendererWindowClose } from "./windows/rendererWindowClose.js";
import { AssistantBrowser } from "./browser/assistantBrowser.js";
import { checkKaggle } from "./browser/kaggleIdentity.js";
import { createBrowserMainControl, invokeOperatorBrowser } from "./browser/browserMainControl.js";
import type { BrowserMainControlRequest } from "./browser/browserControlProtocol.js";
import { configureWindowsNotificationIdentity } from "./notifications/windowsNotificationIdentity.js";
import { NativeNotificationLifetime } from "./notifications/nativeNotificationLifetime.js";
import { handleHumanAttentionCapabilityIpc, handleHumanAttentionIpc } from "./notifications/humanAttentionIpc.js";
import { LegacyReminderSourceFence } from "./notifications/legacyReminderSourceFence.js";
import { createLegacyReminderSourceResolver } from "./notifications/resolveLegacyReminderSource.js";
import { mkdirSync, readFileSync, realpathSync, statSync, watch, writeFileSync, type FSWatcher } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { performance } from "node:perf_hooks";
import { deflateSync } from "node:zlib";
import {
  createSingleInstanceEnvelope,
  pinSharedDesktopShellUserData,
  resolveSingleInstanceCliIntent,
  resolveSingleInstanceProvenance,
  resolveSecondInstanceIntent,
  shouldRunDesktopWhenReadyHandlers,
  singleInstanceDecision
} from "./appLock.js";
import {
  applyDesktopCliToEnvironment,
  parseDesktopCliArgs,
  parseDesktopLifecycleLaunchMetadata
} from "./cli/desktopCli.js";
import { LauncherProjects, serverProjects, serverProjectView, serverRelease, currentServerWindow } from "./launch/launcherProjects.js";
import { IPC_CHANNELS } from "./ipc.js";
import { linuxAssistantJob } from "./assistant/linuxAssistantJob.js";
import { AssistantHost } from "./assistant/assistantHost.js";
import { defaultFetchAssistantCodeFreshness, startAssistantCodeReloadWatch, type AssistantCodeReloadWatchHandle } from "./assistant/codeReloadWatch.js";
import { acquireAssistantLifecycleLease, combineAssistantActiveWork, type AssistantLifecycleLease } from "./assistant/lifecycleGuard.js";
import { startAssistantEventPump } from "./assistant/assistantEventPump.js";
import { startConversationNoticePump, type ConversationNoticeState } from "./assistant/conversationNoticePump.js";
import { InitialMigrationResults } from "./assistant/initialMigrationResults.js";
import { AssistantProjectLifecycleRequestStore } from "./assistant/projectLifecycleRequestStore.js";
import { runReminderOfflineJob } from "./assistant/reminderOfflineJob.js";
import { verifyInitialMigrationResult } from "./assistant/initialMigrationJob.js";
import { recoverInitialMigrations } from "./assistant/initialMigrationStartup.js";
import { PrehostRecoveryDrainedUnknown, startPrehostRecoveryJob } from "./assistant/prehostRecoveryJob.js";
import { unknownAffairsSyncResult, unknownEpisodicSyncResult } from "./assistant/mainControlTransport.js";
import { createReminderTransportWarningGate, REMINDER_TRANSPORT_FAILURE_LIMIT, startAssistantReminderPump, type AssistantReminderPump } from "./assistant/reminderPump.js";
import { AssistantProjectRegistryConnection } from "./assistant/projectRegistryConnection.js";
import { createAssistantAppearanceMainControl } from "./assistant/appearanceMainControl.js";
import { createAssistantProjectMainControl } from "./assistant/projectMainControl.js";
import { ConfigurationReferenceLeaseBroker } from "./assistant/configurationReferenceLease.js";
import { isConfigurationReferenceRequest } from "./assistant/configurationReferenceProtocol.js";
import { createBranchLifecycleCommandOwner, resolveBranchLifecycleTarget, assertBranchLifecycleIdle, type BranchLifecycleExecution } from "./lifecycle/branchLifecycleCommands.js";
import { readNativeBranchInstanceInventory } from "./process/branchInstanceInventory.js";
import { sameProjectRoot } from "./process/workbenchBackend.js";
import { AssistantWindow } from "./assistant/assistantWindow.js";
import { invokeAssistant } from "./assistant/assistantBridge.js";
import { openAssistantRemoteAccess } from "./assistant/assistantRemoteAccess.js";
import { publishAssistantTheme, ThemeProjectionTracker, workbenchThemeScope } from "./assistant/workbenchThemeSync.js";
import { ThemeAuthority } from "./assistant/themeAuthority.js";
import { resolveAssistantResources } from "./assistant/assistantResources.js";
import { createAssistantTray } from "./assistant/assistantTray.js";
import { createAssistantLauncherEntry, type AssistantLauncherEntryTarget } from "./assistant/launcherEntry.js";
import { configureLocalDebugging, identifyDebugWindow, publishLocalDebugging } from "./debugging/localDebugging.js";
import { captureElectronOwnerIdentity } from "./tray/desktopShellOwner.js";
import { startNativeLauncherStartTransport } from "./process/nativeLauncherStart.js";
import {
  DESKTOP_LAUNCH_PROFILE_FILE,
  applyDesktopLaunchSettingsToEnvironment,
  resolveDesktopLaunchSettings,
  resolveDeferredProjectLaunchSettings,
  type DesktopLaunchSettings
} from "./launch/desktopLaunchSettings.js";
import { RuntimeSceneBridge, type RuntimeSceneElectronEvent } from "./lifecycle/runtimeSceneBridge.js";
import { ProjectAdmission, registeredInstancesForPhysicalRoot, type ProjectAdmissionTicket, type ProjectAdmissionSeal } from "./lifecycle/projectAdmission.js";
import { existingMainLineCommandQueueForProject } from "./lifecycle/mainLine/commandQueue.js";
import {
  startLauncherActiveReleaseWatcher,
  type LauncherActiveReleaseWatcherHandle
} from "./process/launcherActiveReleaseWatcher.js";
import {
  LauncherLifecycleSupervisor,
  type LauncherDesiredState,
  type LauncherLifecycleLease,
  type LauncherLifecycleOperation as SupervisedLifecycleOperation
} from "./lifecycle/launcherLifecycleSupervisor.js";
import {
  isForceLifecycleAuthorizationDenied,
  authorizeForceLifecycleOperation,
  type ForceLifecycleAuthorization,
  type PreconfirmedForceLifecycleAuthorization
} from "./lifecycle/forceLifecycleAuthorization.js";
import {
  DesktopLifecycleCoordinator,
  DesktopSessionMutationQueue,
  type DesktopCloseReason
} from "./lifecycle/desktopLifecycleCoordinator.js";
import { DesktopSessionMirrorQueue } from "./lifecycle/desktopSessionMirrorQueue.js";
import {
  isWorkbenchCloseControlFetchFailure,
  shouldNotifyForceStopControlFailure
} from "./lifecycle/workbenchCloseFailOpen.js";
import { appendSupervisorEventFallback } from "./lifecycle/supervisorEventFallback.js";
import { deferredRestartWaitsForIdle, fulfillDeferredRestartIntentOnce } from "./lifecycle/deferredRestartIntents.js";
import { waitForWorkbenchBackendSettledForWindowClose } from "./lifecycle/workbenchBackendCloseReadiness.js";
import type { WorkbenchCloseTiming } from "./process/fastWorkbenchClose.js";
import { getBackgroundWorkbenchRetirement, hasBackgroundWorkbenchRetirement } from "./process/backgroundWorkbenchRetirement.js";
import { runWithFrontendBuildGate } from "./lifecycle/frontendBuildState.js";
import { beginLaunchRequestReceipt, type LaunchRequestMetadata, type LaunchRequestReceipt } from "./lifecycle/launchRequestReceipt.js";
import { readRuntimeManagerLauncherStatusSummary } from "./lifecycle/runtimeManagerStatusSnapshot.js";
import {
  createConversationNotificationService,
  type ConversationNotificationService,
  type DesktopConversationCompletionNotification,
  type DesktopConversationNotificationResult
} from "./notifications/conversationNotifications.js";
import {
  createHumanAttentionNotificationService,
  type HumanAttentionNotificationService
} from "./notifications/humanAttentionNotifications.js";
import { createDesktopPaths, resolveDesktopBundleRoot, resolveDesktopEntryCatalogPath, type DesktopPaths } from "./paths.js";
import { fetchLauncherControlToken, runDesktopActionOnce } from "./protocol/desktopActionClient.js";
import { ModelSettingsWorkerClient } from "./process/modelSettingsWorker.js";
import { BackendControlTokenOwner } from "./protocol/backendControlToken.js";
import { PROJECT_SLOT_LIFECYCLE_COMMANDS, planProjectSlot, projectSlotWindowAction } from "./protocol/applyProjectSlot.js";
import {
  classifyTrayBranchInstances,
  fetchLauncherBranchInstances,
  fetchLauncherStatusSummary,
  formatLauncherStatusSummary,
  parseBranchInstanceRecords
} from "./protocol/launcherControlClient.js";
import {
  createLauncherIpcHost,
  LAUNCHER_IPC_HOST_NOT_READY,
  type LauncherIpcInvokePayload,
  type OrchestratedBranchInstanceResult,
  type OrchestratedLifecycleResult
} from "./protocol/launcherIpcHost.js";
import { createLocalLauncherStatusSnapshot } from "./protocol/launcherStatusSnapshot.js";
import { createReconcileDeadlineScheduler } from "./state/reconcileDeadlineScheduler.js";
import { createLauncherStateFileHintGate, createLauncherStateHintBackoff, type LauncherStateFileHintGate } from "./state/launcherStateFileHintGate.js";
import { LauncherStateStore, projectBranchInstanceStates, unwrapSource, type LauncherStateSnapshotV1, type LauncherWindowTruth } from "./state/launcherStateStore.js";
import {
  LAUNCHER_APP_PROTOCOL,
  launcherAppOriginFor,
  registerLauncherAppProtocolHandle,
  resolveLauncherDistRoot
} from "./protocol/launcherAppProtocol.js";
import {
  isRecoverableWorkbenchCloseTransactionControlRejection
} from "./protocol/workbenchCloseTransactionClient.js";
import { findVibelutionDeepLinkArg, parsePublicVibelutionDeepLink } from "./protocol/deepLink.js";
import {
  buildDeepLinkRegistrationPlan,
  readDesktopEntryCatalog,
  registerDeepLinkProtocolIfAllowed,
  skippedDeepLinkRegistration,
  type DeepLinkRegistrationResult
} from "./protocol/deepLinkRegistration.js";
import {
  stopPythonLauncherService,
  type LauncherServiceStopResult
} from "./process/launcherServiceClient.js";
import {
  runWorkbenchLifecycle,
  type WorkbenchLifecycleOperation
} from "./process/workbenchLifecycle.js";
import {
  ensureFrontendRelease,
  launcherStatePath,
  mainLineBackendIsReachable,
  mainLineBackendIsReusable,
  readLauncherStateFile,
  spawnWorkbenchBackend,
  type WorkbenchActiveWork
} from "./process/workbenchBackend.js";
import { captureTrackedWorkbenchJobRetirement, captureTrackedWorkbenchJobNaturalRetirement, getTrackedWorkbenchJobPid,
  type WorkbenchNaturalJobRetirement } from "./process/workbenchJob.js";
import { startManagedLegacyReminderRetirement } from "./notifications/managedLegacyReminderRetirement.js";
import { captureFrontendBuildRetirement } from "./process/ownedFrontendBuildBridge.js";
import { waitForPortRelease } from "./process/workbenchBackendRetire.js";
import { waitForBackendHealthy } from "./process/workbenchBackendHealth.js";
import {
  inspectWorkbenchServingVersion,
  verifyRestartedServingVersion,
  type ServingProcessIdentity
} from "./process/servingVersion.js";
import { recordAdmissionOutcome } from "./lifecycle/instanceAdmissionStore.js";
import { normalizeInstanceKey, resolveActiveCanonicalRuntimeHome, resolveConfigHome, resolveDataHomeForProject, resolveProjectsHome, resolveRuntimeManagerDir } from "./lifecycle/projectStoragePaths.js";
import {
  claimStopIfGeneration,
  instancesRegistryPath,
  readRegistry,
  recordSpawnPid,
  upsert,
  registerWorkbenchInstance,
  sweepOrphanRegistryTemps
} from "./lifecycle/instanceRegistryStore.js";
import { reconcileOrphanedInstanceRegistry } from "./lifecycle/instanceRegistryRecovery.js";
import { reconcileRegistryWithObservation } from "./lifecycle/instanceRegistryReconciler.js";
import { knownPidIsAlive } from "./lifecycle/mainLine/observation.js";
import {
  superviseIsolatedInstanceStart
} from "./process/isolatedInstanceSupervisor.js";
import {
  type BranchInstanceOperation,
  claimIsolatedStop,
  inspectIsolatedStartReuse,
  observeIsolatedError,
  observeIsolatedReady,
  prepareIsolatedStart,
  retireClaimedIsolatedRuntime,
  renewIsolatedOwnerLease,
  resolveIsolatedClaimTarget
} from "./lifecycle/isolatedInstanceRegistryHost.js";
import {
  invalidPythonJsonBridgePayload,
  LAUNCHER_API_JSON_BRIDGE_MAX_BYTES,
  launcherApiBridgeTimeoutMs,
  parsePythonJsonBridgePayload,
  runPythonJsonBridge,
  capturePythonProcessIdentity,
  createPythonOwnedProcessTreeTerminator
} from "./process/pythonJsonBridge.js";
import { resolveWorkbenchUrlFromBridge } from "./process/resolveWorkbenchBridge.js";
import {
  advisoryFrontendEnsureKey,
  createAdvisoryFrontendEnsureScheduler,
  decideLauncherShellRestart,
  decidePackagedDesktopShellRefresh,
  decidePeriodicDesktopShellRefresh,
  shouldProbePeriodicDesktopShell,
  inspectDesktopShell,
  inspectDesktopShellLaunchReadiness,
  missingDesktopIdentity,
  inspectUnpackagedShell,
  scheduleDesktopShellRefresh,
  ensureLatestLauncher,
  shouldDeferWorkbenchOpenUntilLifecycleStart,
  shouldInspectDesktopShellBeforeLifecycle,
  shouldRefreshBeforeLifecycle,
  thenLifecycleFromDesktopCli,
  type AdvisoryFrontendEnsureScheduler,
  type DesktopShellStatus,
  type DesktopShellLaunchReadiness
} from "./process/desktopShellFreshness.js";
import {
  completeBootstrapWithoutWaitingForTelemetry,
  drainTelemetryWithDeadline,
  scheduleTelemetryWithoutWaiting,
  type LauncherBootstrapResult
} from "./process/launcherBootstrap.js";
import { finalizeWorkRunsForStoppedBackend, listActiveWorkRuns, registeredBackendTreePids } from "./process/activeWorkGuard.js";
import { withLauncherReleaseNotes } from "./process/launcherReleaseNotes.js";
import { readOnlyGitText } from "./process/gitProcess.js";
import { recordUpdateReview, takeUpdateReview, type UpdateReview, executeLauncherUpdate, projectLauncherUpdateFreshness, retainKnownDesktopShell, type LauncherUpdateProgress } from "./process/launcherUpdate.js";
import { createLauncherFreshnessObservation } from "./process/launcherFreshnessObservation.js";
import { captureRunningLauncherBuild } from "./process/launcherBuildIdentity.js";
import { assertTrustedIpcSender } from "./security/ipcSenderValidation.js";
import { isExternalOpenableUrl, normalizeAbsoluteOpenPath } from "./security/externalOpenPolicy.js";
import { isLiveWorkbenchWindowUrl } from "./security/urlPolicy.js";
import { createDesktopShellExitDeadline, executeApprovedDesktopShellShutdown, reapManagedRuntimeOnDesktopStart, DESKTOP_SHELL_EXIT_STEP_TIMEOUT_MS, withDesktopShellExitTimeout, type DesktopShellExitDeadline } from "./shutdown/desktopShellExit.js";
import { hideDesktopShellWindowsForExit } from "./shutdown/exitWindowPresentation.js";
import {
  decideShutdown,
  executeShutdownAuthorizationBoundary,
  fetchLauncherActiveWorkStatus,
  activeWorkStatusFromLauncherStatus,
  isActiveWorkProbeAuthFailure,
  resolveQuitActiveWorkStatus,
  type ActiveWorkProbeState,
  type ActiveWorkStatus,
  type ShutdownDecision
} from "./shutdown/shutdownCoordinator.js";
import {
  desktopSmokeSummary,
  desktopSmokeSummaryPath,
  emptyDesktopSmokeBootstrapSummary,
  type DesktopSmokeBootstrapSummary
} from "./smoke/desktopSmoke.js";
import {
  desktopWorkbenchCloseCanarySummary,
  desktopWorkbenchCloseCanarySummaryPath
} from "./smoke/workbenchCloseCanary.js";
import { prepareDesktopSmokeShutdown } from "./smoke/desktopSmokeShutdown.js";
import { createDesktopTray } from "./tray/desktopTray.js";
import {
  captureRunningInstanceIds,
  captureShutdownInstanceIds,
  isVerifiedClosedBranchInventory,
  registryEntriesToShutdownInstanceSnapshots,
  clearTrayRestartAllPending,
  readTrayRestartAllPending,
  summarizeTrayRestartAllRestore,
  writeTrayRestartAllPending,
  type TrayRestartAllRestoreResult
} from "./tray/trayRestartAllCoordinator.js";
import {
  claimElectronDesktopShellOwner,
  releaseElectronDesktopShellOwner
} from "./tray/desktopShellOwner.js";
import {
  closeDesktopSession,
  heartbeatDesktopSession,
  registerDesktopSession,
  reportDesktopWindowState
} from "./windows/desktopSessionClient.js";
import { InProcessDesktopSessionStore } from "./windows/desktopSessionStore.js";
import { ElectronWindowProvider } from "./windows/electronWindowProvider.js";
import type { ManagedWindowState } from "./windows/windowProviderTypes.js";
import { createLauncherWindow, isLauncherControlSender, isTrustedLauncherControlFrame } from "./windows/launcherWindow.js";
import { createWorkbenchWindow, isWorkbenchMainSender } from "./windows/workbenchWindow.js";
import {
  beginDesktopPetWindowDrag,
  desktopPetWindowBoundsAt,
  isDesktopPetDragPoint,
  type DesktopPetWindowDrag,
} from "./windows/petWindowDrag.js";
import {
    resolveLauncherWindowUrl,
  resolveWorkbenchUrl
} from "./windows/windowUrlResolver.js";
import { startOrFocusWorkbenchFromProductEntry } from "./windows/productEntryWorkbench.js";
import { waitForWorkbenchHttp, workbenchLoopbackUrl } from "./windows/workbenchHttpReady.js";
import { ensureWorkbenchBackendReady } from "./windows/workbenchOpenBackendGate.js";
import {
  buildShellRelaunchArgs,
  shouldEnsureResidentBackend
} from "./process/residentBackendStartup.js";
import {
  startWorkbenchBackendWatchdog,
  type WorkbenchBackendWatchdogHandle
} from "./windows/workbenchBackendWatchdog.js";
import { installBrokenPipeGuards } from "./runtime/brokenPipeGuard.js";
import {
  MainWorkbenchCloseTransactionStore,
  isWorkbenchStartBlockedByClose,
  type MainWorkbenchCloseTransaction
} from "./lifecycle/workbenchCloseTransactionStore.js";

installBrokenPipeGuards();

protocol.registerSchemesAsPrivileged([
  {
    scheme: LAUNCHER_APP_PROTOCOL,
    privileges: { standard: true, secure: true, supportFetchAPI: true }
  }
]);

const runningLauncherBuild = captureRunningLauncherBuild({
  packaged: app.isPackaged, desktopBundleRoot: resolveDesktopBundleRoot(import.meta.url), resourcesRoot: process.resourcesPath,
});
let launcherBuildCandidateObservation: { identity: string; observedAtMs: number; raw: Record<string, unknown> } | undefined;
const DESKTOP_ACTION_POLL_MS = 2000;
const DESKTOP_ACTION_WAIT_MS = 1750;
const DESKTOP_ACTION_LEASE_SECONDS = 30;
const RUNTIME_SCENE_MAX_BUFFERED_EVENTS = 50;
const DESKTOP_SESSION_HEARTBEAT_MS = 15000;
const DESKTOP_SESSIONS_HEARTBEAT_CAPABILITY = "desktop_sessions.heartbeat";
const WORKBENCH_CLOSE_TRANSACTION_CAPABILITY = "workbench_close.transaction.v1";
const DESKTOP_SESSION_GENERATION = `${process.pid}-${Date.now().toString(36)}`;
const WORKBENCH_CLOSE_AUTHORIZATION_MAX_WAIT_MS = 30_000;
const ACTIVE_WORK_STATUS_TIMEOUT_MS = DESKTOP_SHELL_EXIT_STEP_TIMEOUT_MS;
const QUIT_ACTIVE_WORK_STATUS_TIMEOUT_MS = DESKTOP_SHELL_EXIT_STEP_TIMEOUT_MS;
const DESKTOP_QUIT_TOTAL_BUDGET_MS = 30_000;
const PERIODIC_SHELL_FRESHNESS_MS = 5 * 60_000;
const ACTIVE_WORK_POLICY_FORCE_INTERRUPT = true;
const ELECTRON_PROCESS_STARTED_AT_MS = performance.now();
const ELECTRON_STARTUP_TRACE_ID = String(process.env.VIBELUTION_STARTUP_TRACE_ID || "").trim().slice(0, 96);

let windowProvider: ElectronWindowProvider | null = null;
let launcherBootstrap: LauncherBootstrapResult | null = null;
let desktopActionTimer: ReturnType<typeof setInterval> | null = null;
let desktopActionPollRunning = false;
let desktopSessionHeartbeatTimer: ReturnType<typeof setInterval> | null = null;
let desktopSessionHeartbeatRunning = false;
// Last confirmed context for local close/stop snapshots; new writes use the
// backend-bound owner instead of trusting this value as an auth cache.
let desktopActionContext: DesktopActionLoopContext | null = null;
let backendControlTokenOwner: BackendControlTokenOwner | null = null;
let runtimeSceneBridge: RuntimeSceneBridge | null = null;
let runtimeSceneBridgeOpening: Promise<RuntimeSceneBridge> | null = null;
let desktopTray: ReturnType<typeof createDesktopTray> | null = null;
let currentWorkbenchUrl = "";
let desktopSessionRegistered = false;
let desktopSessionRevision = 0;
let desktopControlRecoveryPromise: Promise<void> | null = null;
let shutdownApproved = false;
let launcherIpcHost: ReturnType<typeof createLauncherIpcHost> | null = null;
let launcherModelSettingsWorker: { scope: string; client: ModelSettingsWorkerClient } | null = null;
let launcherModelSettingsSwitch: Promise<void> = Promise.resolve();
let launcherModelSettingsExitReady = false;
let launcherModelSettingsExitPromise: Promise<void> | null = null;
let resolveLauncherControlPlaneReady: (() => void) | null = null;
const launcherControlPlaneReady = new Promise<void>((resolve) => {
  resolveLauncherControlPlaneReady = resolve;
});
let launcherStateWatchers: FSWatcher[] = [];
let launcherActiveReleaseWatcher: LauncherActiveReleaseWatcherHandle | null = null;
let launcherStateHintTimer: ReturnType<typeof setTimeout> | null = null;
let launcherStateStatTimer: ReturnType<typeof setInterval> | null = null;
let launcherStateFileHintGates: LauncherStateFileHintGate[] = [];
const launcherStateHintBackoff = createLauncherStateHintBackoff({
  onEscalate: (fireCount, delayMs) => {
    console.warn(`Launcher state file hints fired ${fireCount} times within 60s; file_change debounce backed off to ${delayMs}ms.`);
  }
});
let deferredRestartFulfillmentTimer: ReturnType<typeof setInterval> | null = null;
let deferredRestartFulfillmentInFlight = false;
const launcherStateStatSignatures = new Map<string, string>();
const inProcessDesktopSessionStore = new InProcessDesktopSessionStore();
const mainWorkbenchCloseStore = new MainWorkbenchCloseTransactionStore();
const launcherLifecycleSupervisor = new LauncherLifecycleSupervisor();
const projectAdmission = new ProjectAdmission();
const projectAdmissionExperiment = process.env.VIBELUTION_PROJECT_ADMISSION_EXPERIMENT === "1";
let experimentalAdmissionSeal: ProjectAdmissionSeal | null = null;

function registeredAdmissionRoot(root: string): string {
  const registry = launcherAssistantProjects;
  if (!registry) throw new Error("PROJECT_ADMISSION_UNKNOWN");
  const physical = realpathSync.native(root);
  const canonical = process.platform === "win32" ? physical.toLowerCase() : physical;
  const matches = Object.values(registry.snapshot().projects).filter(value => value === canonical);
  if (matches.length !== 1) throw new Error("PROJECT_ADMISSION_UNKNOWN");
  return canonical;
}

function instanceAdmissionRoot(instanceId: string): string {
  if (instanceId === "main") return registeredAdmissionRoot(createDesktopPathsForApp().workspaceRoot);
  const target = resolveIsolatedClaimTarget(launcherStateStore.projectBranchInstances(), instanceId);
  if (!target) throw new Error("PROJECT_ADMISSION_UNKNOWN");
  return registeredAdmissionRoot(target.projectRoot);
}

/** Enrol synchronously; unresolved source stays visible to seal until settled. */
async function withProjectAdmission<T>(root: () => string, work: (ticket?: ProjectAdmissionTicket) => Promise<T>): Promise<T> {
  return await projectAdmission.observe(root, work);
}

function assertProjectOpen(root: string): void { if (projectAdmission.hasSeals()) projectAdmission.assertOpen(registeredAdmissionRoot(root)); }

/** Experimental main-only observation. External executables and full exit remain unknown. */
async function observeExperimentalProjectAdmission(projectId: string): Promise<{ state: "unknown"; readyForCutover: false }> {
  const result = { state: "unknown", readyForCutover: false } as const;
  if (!projectAdmission || !launcherAssistantProjects || experimentalAdmissionSeal) return result;
  let seal: ProjectAdmissionSeal | null = null;
  let timeout: ReturnType<typeof setTimeout> | undefined;
  try {
    const registration = launcherAssistantProjects.registration(projectId);
    if (!registration || registeredAdmissionRoot(registration.root) !== registration.root) return result;
    seal = projectAdmission.seal(registration.root);
    experimentalAdmissionSeal = seal;
    const held = seal;
    await Promise.race([(async () => {
      await held.drain();
      const rows = await readRegistry(instancesRegistryPath());
      const ids = registeredInstancesForPhysicalRoot(rows.instances, registration.root);
      if (registeredAdmissionRoot(createDesktopPathsForApp().workspaceRoot) === registration.root) ids.push("main");
      await Promise.all([...new Set(ids)].map(id => launcherLifecycleSupervisor.captureExecutionDrain(id)));
      await existingMainLineCommandQueueForProject(registration.root)?.captureExecutionDrain?.();
    })(), new Promise<never>((_resolve, reject) => { timeout = setTimeout(() => reject(new Error("PROJECT_ADMISSION_UNKNOWN")), 30000); })]);
  } catch { /* Unknown is never evidence of retirement or permission to replay. */ }
  finally {
    if (timeout) clearTimeout(timeout);
    seal?.release();
    if (experimentalAdmissionSeal === seal) experimentalAdmissionSeal = null;
  }
  return result;
}
const launcherStateStore = new LauncherStateStore(
  async () => {
    const truth = currentLauncherWindowTruth();
    const electronWindowInstanceIds = truth.instances
      .filter((item) => item.open)
      .map((item) => item.instanceId);
    if (truth.workbench?.open) {
      electronWindowInstanceIds.push("main");
    }
    const payload = await orchestrateLauncherApi("state-refresh", {
      schemaVersion: 1,
      path: "state-refresh",
      init: {
        method: "POST",
        body: { electronWindowInstanceIds }
      }
    });
    if (typeof payload !== "object" || payload === null) {
      throw new Error("launcher state refresh returned an invalid payload");
    }
    const state = payload as Record<string, unknown>;
    if (!("status" in state) || !("branchInstances" in state)) {
      throw new Error("launcher state refresh omitted required state sources");
    }
    // Successful observation is the trigger for registry SSOT repair: adopt
    // live backends onto terminal/missing rows, settle rows whose registered
    // identity died, and sweep dead keys after their grace.
    scheduleRegistryReconciliation(state.branchInstances);
    // Only a successful native inventory observation may change assistant
    // permissions. Never derive them from instances.json or display parsing.
    // Applying permissions may wait for assistant startup/ACK. Launcher status
    // observation remains independent and does not advertise apply success.
    const assistantInventory = unwrapSource(state.branchInstances);
    // This observer consumes native _capture envelopes, before store projection.
    // Failed or legacy/unknown sources carry no permission-changing authority.
    if (assistantInventory.ok && !("legacy" in assistantInventory)) {
      const connection = launcherAssistantProjects;
      const before = connection?.appliedRevision;
      void connection?.reconcile(serverProjectView(assistantInventory.value, "assistant")).then(() => {
        if (connection !== launcherAssistantProjects || before === connection.appliedRevision) return;
        const payload = { ...launcherStateStore.snapshot(), projectInventoryChanged: true };
        if (!windowProvider?.sendToLauncher(IPC_CHANNELS.launcherStateChanged, payload))
          assistantLauncherWindowProvider?.sendToLauncher(IPC_CHANNELS.launcherStateChanged, payload);
      }).catch(() => console.warn("ASSISTANT_REGISTRY_UPDATE_FAILED"));
    }
    return {
      status: state.status,
      branchInstances: state.branchInstances,
      freshness: state.freshness,
      cleanup: state.cleanup,
      nextReconcileAt: state.nextReconcileAt
    };
  },
  {
    status: createLocalLauncherStatusSnapshot(),
    branchInstances: {
      schemaVersion: 1,
      integrationRoot: "",
      branchPool: "",
      currentId: "main",
      items: []
    },
    freshness: { current: null, label: "Launcher 代码版本：未知" }
  }
);
const WORKBENCH_CLOSE_BACKEND_WAIT_MS = 1_800;
const WORKBENCH_CLOSE_FORCE_AFTER_MS = 1_200;
const WORKBENCH_CLOSE_TOTAL_WAIT_MS = 2_000;
const WORKBENCH_START_READY_WAIT_MS = 90_000;
const WORKBENCH_REBUILD_READY_WAIT_MS = 300_000;
const desktopLifecycleCoordinator = new DesktopLifecycleCoordinator();
const desktopSessionMutations = new DesktopSessionMutationQueue();
const desktopSessionMirror = new DesktopSessionMirrorQueue((error: unknown) => {
  console.warn(error instanceof Error ? error.message : String(error));
});
let workbenchNotificationServices = new WeakMap<object, {
  origin: string;
  service: ConversationNotificationService;
  target: NonNullable<ReturnType<ElectronWindowProvider["notificationTargetForSender"]>>;
}>();
let humanAttentionNotificationService: HumanAttentionNotificationService | null = null;
const nativeNotificationLifetime = new NativeNotificationLifetime();
const desktopLaunchArgv = process.argv.slice(1);
const desktopCliArgs = (() => {
  try { return parseDesktopCliArgs(desktopLaunchArgv); }
  catch {
    console.warn("ASSISTANT_MODE_CONFLICT");
    app.exit(1);
    throw new Error("ASSISTANT_MODE_CONFLICT");
  }
})();
const desktopLifecycleLaunchMetadata = parseDesktopLifecycleLaunchMetadata(desktopLaunchArgv, process.env);
const singleInstanceEnvelope = createSingleInstanceEnvelope({
  assistant: desktopCliArgs.assistant,
  launchRequestId: desktopCliArgs.launchRequestId,
  launchRequestOperation: desktopCliArgs.launchRequestOperation,
  launchRequestHandoffPid: desktopCliArgs.launchRequestHandoffPid,
  workspaceRoot: desktopCliArgs.workspaceRoot,
  projectRoot: desktopCliArgs.projectRoot,
  openWorkbench: desktopCliArgs.openWorkbench,
  hiddenPresentation: desktopCliArgs.hiddenPresentation,
  lifecycleCommand: desktopLifecycleLaunchMetadata.command,
  lifecycleSource: desktopLifecycleLaunchMetadata.source,
  lifecycleReason: desktopLifecycleLaunchMetadata.reason,
  lifecycleStopManager: desktopLifecycleLaunchMetadata.stopManager,
  explicitlyForwarded: desktopLifecycleLaunchMetadata.explicitlyForwarded
});
const desktopLifecycleProvenance = resolveSingleInstanceProvenance(singleInstanceEnvelope);
let pendingOpenWorkbenchRequest = desktopCliArgs.openWorkbench;
let pendingProjectRoot = desktopCliArgs.projectRoot;
let cachedDesktopLaunchSettings: DesktopLaunchSettings | null = null;
let projectControlPlaneLaunchSettings: DesktopLaunchSettings | null = null;
let projectControlPlaneStartup: Promise<boolean> | null = null;
// Deferred management attaches observation and explicit controls, never cold-start recovery.
let projectControlPlaneAutomaticLifecycle = true;
let projectControlPlaneRecoveryNotBefore: number | undefined;
let projectControlPlaneObserversStarted = false;
let pendingWorkbenchCloseAck: PendingWorkbenchCloseAck | null = null;
let workbenchFailedCloseHandling = false;
let workbenchCloseGeneration = 0;
const workbenchOpenControllers = new Set<AbortController>();
let workbenchCloseBackendStopInFlight: Promise<void> | null = null;
let mainRuntimeShutdownInFlight: Promise<void> | null = null;
let electronStartupStage = "electron_process_ready";
let electronStartupSummaryRecorded = false;
let workbenchOpenRequestedAtMs: number | null = null;
let trayRestartAllInFlight = false;
let trayQuitAllInFlight = false;
let trayRestartLauncherInFlight = false;
type MainLineLaunchRequest = LaunchRequestMetadata & { receipt: LaunchRequestReceipt };
let shellRefreshInFlight = false;
let launcherUpdateProgress: LauncherUpdateProgress | null = null;
let startupMainLineLaunchRequest: MainLineLaunchRequest | undefined;
let shellRefreshRequest: {
  result: Promise<OrchestratedLifecycleResult>;
  operationToRestore: string;
  shellKind: "packaged" | "unpackaged";
} | null = null;
let lastKnownDesktopShell: DesktopShellStatus | undefined;
let lastKnownDesktopShellObservation: { identity: string; observedAtMs: number } | undefined;
let periodicShellFreshnessTimer: ReturnType<typeof setInterval> | null = null;
let periodicAdvisoryStaleNotified = false;
let advisoryFrontendEnsure: AdvisoryFrontendEnsureScheduler | null = null;
let workbenchBackendWatchdog: WorkbenchBackendWatchdogHandle | null = null;

type DesktopActionLoopContext = {
  launcherOrigin: string;
  controlToken: string;
  desktopSessionId: string;
};

type PendingWorkbenchCloseAck = {
  closeId: string;
  desktopSessionId: string;
  requestedAtMs: number;
  projectionEpoch?: number;
};

type PublicDeepLinkSource = "open_url" | "second_instance" | "startup";

type PendingPublicDeepLink = {
  rawUrl: string;
  source: PublicDeepLinkSource;
};

const pendingPublicDeepLinks: PendingPublicDeepLink[] = [];
pinSharedDesktopShellUserData(app, {
  smoke: desktopCliArgs.smoke,
  workbenchCloseCanary: desktopCliArgs.workbenchCloseCanary,
  env: process.env
});
const lockDecision = singleInstanceDecision(app.requestSingleInstanceLock(singleInstanceEnvelope));
nativeTheme.themeSource = "light";
const runPrimaryWhenReady = shouldRunDesktopWhenReadyHandlers({
  lockAction: lockDecision.action,
  smoke: desktopCliArgs.smoke,
  workbenchCloseCanary: desktopCliArgs.workbenchCloseCanary
});
if (!runPrimaryWhenReady) {
  shutdownApproved = true;
  app.quit();
}
const localDebuggingEnabled = configureLocalDebugging(app, desktopLaunchArgv,
  lockDecision.action === "continue_as_primary" && !desktopCliArgs.smoke && !desktopCliArgs.workbenchCloseCanary);
if (lockDecision.action === "continue_as_primary") configureWindowsNotificationIdentity(app);

let launcherAssistantHost: AssistantHost | null = null;
/** Idle code-reload watch for the resident assistant host; lives with the
 * resident stack and stops with it (stopLauncherAssistant). */
let assistantCodeReloadWatch: AssistantCodeReloadWatchHandle | null = null;
let launcherAssistantWindow: AssistantWindow | null = null;
let launcherAssistantBrowser: AssistantBrowser | null = null;
const themeProjection = new ThemeProjectionTracker();
const themeAuthority = new ThemeAuthority(join(app.getPath("userData"), "appearance", "theme.json"), (snapshot, source) => {
  themeProjection.begin(snapshot, "workbench", () => publishAssistantTheme(snapshot, windowProvider, IPC_CHANNELS.assistantThemeChanged, source === "workbench"));
  themeProjection.begin(snapshot, "assistant", () => launcherAssistantWindow?.publishTheme(snapshot, source !== "workbench") === true);
});
let launcherAssistantExitReady = false;
let launcherAssistantStarting: Promise<void> | null = null;
let launcherAssistantStopping: Promise<void> | null = null;
let acquireResidentAssistantLifecycleLease: ((signal?: AbortSignal, waitForFailedRelease?: boolean) => Promise<AssistantLifecycleLease>) | null = null;
let initialMigrationReceiptFence: Promise<void> | null = null;
/** Replaceable generation signal: the exit path aborts the current controller,
 * and a cancelled exit rebuilds it before resuming the assistant. A one-way
 * controller would keep every reopen() guard false forever and strand the
 * shell with a sealed lifecycle admission it can never release. */
let launcherAssistantStartupAbort = new AbortController();
let launcherAssistantPaths: DesktopPaths | null = null;
let launcherAssistantResume: Promise<void> | null = null;
let launcherAssistantProjects: AssistantProjectRegistryConnection | null = null;
let legacyReminderAdmission: {
  fence: LegacyReminderSourceFence;
  resolveSource: ReturnType<typeof createLegacyReminderSourceResolver>;
} | null = null;
let stopLauncherAssistantReminders: AssistantReminderPump | null = null;
let assistantOnly = desktopCliArgs.assistant === true;
let residentDeepLinksReady = false;
let pendingAssistantOpen: { show: boolean } | null = null;
let showAssistantStartupWait: (() => void) | null = null;
let dismissAssistantStartupWait: (() => void) | null = null;
let flushAssistantMigrationFeedback: (() => void) | null = null;
let assistantMigrationPending = false;

async function requestOpenAssistantFromSecondInstance(hiddenPresentation: boolean): Promise<void> {
  if (shutdownApproved) throw new Error("ASSISTANT_NOT_READY");
  const show = !hiddenPresentation;
  if (launcherAssistantWindow) {
    if (show && process.platform === "linux" && !app.isPackaged && desktopCliArgs.assistant
        && process.env.VIBELUTION_LAUNCHER_OPEN_CONVERSATION === "1") {
      await requestOpenLauncherFromAssistant("conversation");
      return;
    }
    await launcherAssistantWindow.open({ show });
    if (show) flushAssistantMigrationFeedback?.();
    return;
  }
  // Ready may precede resource verification/window creation. Only remember
  // presentation; this request never creates or restarts a native host.
  pendingAssistantOpen = { show: pendingAssistantOpen?.show === true || show };
  if (show) showAssistantStartupWait?.();
}

let assistantLauncherEntry: ReturnType<typeof createAssistantLauncherEntry> | null = null;
let assistantLauncherWindowProvider: ElectronWindowProvider | null = null;

function standaloneAssistantLauncherProvider(): ElectronWindowProvider {
  if (assistantLauncherWindowProvider) return assistantLauncherWindowProvider;
  const workspaceRoot = String(desktopEnvironment().VIBELUTION_WORKSPACE_ROOT || "").trim();
  const paths: DesktopPaths = workspaceRoot ? createDesktopPathsForApp() : {
    schemaVersion: 1, desktopBundleRoot: resolveDesktopBundleRoot(import.meta.url), resourcesRoot: process.resourcesPath,
    userDataRoot: app.getPath("userData"), workspaceRoot: "",
  };
  assistantLauncherWindowProvider = new ElectronWindowProvider(paths, resolveLauncherWindowUrl(desktopEnvironment()),
    "http://127.0.0.1:8000/", {
      createLauncherWindow,
      listLauncherWindows: origin => BrowserWindow.getAllWindows().filter(window => {
        try { return isLauncherControlSender(window.webContents) || launcherAppOriginFor(window.webContents.getURL()) === origin; } catch { return false; }
      }),
      isLauncherControlWindow: window => isLauncherControlSender(window.webContents),
      shouldInterceptLauncherClose: () => !shutdownApproved,
      onLauncherHidden: () => launcherAssistantWindow?.open({ show: true }),
    });
  return assistantLauncherWindowProvider;
}

function requestOpenLauncherFromAssistant(target: AssistantLauncherEntryTarget = "launcher"): Promise<{ opened: boolean }> {
  assistantLauncherEntry ??= createAssistantLauncherEntry({
    isQuitting: () => shutdownApproved,
    present: async () => {
      await (windowProvider ?? standaloneAssistantLauncherProvider()).openLauncher();
      launcherAssistantWindow?.hideFloat();
    },
    presentProjects: async () => {
      await (windowProvider ?? standaloneAssistantLauncherProvider()).openLauncherProjects();
      launcherAssistantWindow?.hideFloat();
    },
    presentConversation: async () => {
      await (windowProvider ?? standaloneAssistantLauncherProvider()).openLauncherConversation();
      launcherAssistantWindow?.hideFloat();
    },
    presentModelConnection: async () => {
      await (windowProvider ?? standaloneAssistantLauncherProvider()).openLauncherModelConnection();
      launcherAssistantWindow?.hideFloat();
    },
  });
  return assistantLauncherEntry(target);
}

function assistantBrowserWindow(): BrowserWindow | null {
  const id = (windowProvider ?? assistantLauncherWindowProvider)?.snapshot().launcher.windowId;
  const window = id ? BrowserWindow.fromId(id) : null;
  return window && !window.isDestroyed() && isLauncherControlSender(window.webContents) ? window : null;
}

function assistantBrowserOwner(): AssistantBrowser {
  launcherAssistantBrowser ??= new AssistantBrowser({
    getHost: assistantBrowserWindow,
    profilesPath: join(app.getPath("userData"), "assistant", "browser-profiles.json"),
    onChanged: state => assistantBrowserWindow()?.webContents.send(IPC_CHANNELS.browserChanged, state),
  });
  return launcherAssistantBrowser;
}

async function requestOpenAssistantBrowserWorkspace(): Promise<void> {
  await requestOpenLauncherFromAssistant("conversation");
  const window = assistantBrowserWindow();
  if (!window) throw new Error("BROWSER_UNAVAILABLE");
  if (window.webContents.isLoadingMainFrame()) {
    await new Promise<void>((resolveReady, reject) => {
      const ready = () => { clearTimeout(timer); resolveReady(); };
      const timer = setTimeout(() => { window.webContents.removeListener("did-finish-load", ready); reject(new Error("BROWSER_UNAVAILABLE")); }, 8_000);
      window.webContents.once("did-finish-load", ready);
    });
  }
  if (window.isDestroyed() || !isLauncherControlSender(window.webContents)) throw new Error("BROWSER_UNAVAILABLE");
  window.webContents.send(IPC_CHANNELS.browserShow);
}

function startLauncherAssistant(paths: DesktopPaths): Promise<void> {
  if (launcherAssistantStarting) return launcherAssistantStarting;
  launcherAssistantPaths = paths;
  launcherAssistantStarting = (async () => {
    const projectConnection = new AssistantProjectRegistryConnection(join(paths.userDataRoot, "assistant", "projects.json"));
    launcherAssistantProjects = projectConnection;
    const experimentalProjectId = process.env.VIBELUTION_PROJECT_ADMISSION_PROJECT_ID;
    if (projectAdmissionExperiment && experimentalProjectId) {
      void observeExperimentalProjectAdmission(experimentalProjectId).then(() => {
        console.warn("PROJECT_ADMISSION_EXPERIMENT_OUTCOME_UNKNOWN");
      });
    }
    const initialMigrationStates = new Map<string, "queued" | "completed" | "partial" | "unknown">();
    let reminderAttempts: AssistantProjectLifecycleRequestStore | undefined;
    const reminderStore = () => reminderAttempts ??= new AssistantProjectLifecycleRequestStore({
      directory: join(paths.userDataRoot, "assistant", "reminder-handoff-attempts") });
    const reminderAttemptResult = async (projectId: string, syncId: string) => {
      const store = reminderStore();
      const attempt = await store.get(`${syncId}.attempt`);
      const result = await store.get(`${syncId}.result`);
      if (!attempt && !result) return null;
      if (!attempt || attempt.request.requestId !== `${syncId}.attempt` || attempt.request.projectId !== projectId
          || attempt.request.operation !== "start" || attempt.binding !== null || attempt.command !== null) throw new Error("REMINDER_ATTEMPT_INVALID");
      if (!result) return { state: "unknown" as const };
      if (result.request.requestId !== `${syncId}.result` || result.request.operation !== "start"
          || result.binding !== null || result.command !== null) throw new Error("REMINDER_ATTEMPT_INVALID");
      const match = /^(conflicts|sender)-(0|[1-9][0-9]{0,3})$/.exec(result.request.projectId);
      if (!match) throw new Error("REMINDER_ATTEMPT_INVALID");
      const count = Number(match[2]);
      if (match[1] === "conflicts" && count > 0 && count <= 4096)
        return { state: "pending" as const, code: "affairs_conflicts" as const, conflictCount: count };
      if (match[1] === "sender" && count <= 2048)
        return { state: "pending" as const, code: "sender_proof_unavailable" as const, uncertainCount: count };
      throw new Error("REMINDER_ATTEMPT_INVALID");
    };
    let initialMigrationResults: InitialMigrationResults | null = null;
    let initialMigrationRecoveryUncertain = false;
    let scheduleInitialMigration: () => void = () => undefined;
    let scheduleReminderHandoff: (projectId: string) => void = () => undefined;
    const reminderHandoffGenerations = new Map<string, number>();
    const reminderHandoffCancels = new Map<string, () => void>();
    const invalidateReminderHandoff = (projectId: string) => {
      reminderHandoffGenerations.set(projectId, (reminderHandoffGenerations.get(projectId) ?? 0) + 1);
      reminderHandoffCancels.get(projectId)?.();
    };
    try {
      const directory = join(paths.userDataRoot, "assistant", "legacy-reminder-admission");
      mkdirSync(directory, { recursive: true });
      legacyReminderAdmission = { fence: new LegacyReminderSourceFence(directory),
        resolveSource: createLegacyReminderSourceResolver({ windowProvider: () => windowProvider,
          projectConnection: () => launcherAssistantProjects, readInstances: () => readRegistry(instancesRegistryPath()) }) };
    } catch {
      // The replacement consumer stays disabled when admission state cannot be opened.
      legacyReminderAdmission = null;
      console.warn("LEGACY_REMINDER_ADMISSION_UNAVAILABLE");
    }
    const projectMainControl = createAssistantProjectMainControl({
      ...(projectAdmissionExperiment ? { admission: projectAdmission } : {}),
      directory: join(paths.userDataRoot, "assistant", "lifecycle-requests"), registry: projectConnection,
      operatorConfigPath: desktopLaunchSettings().configPath,
      launch: { env: process.env, cliArgs: desktopCliArgs, resourcesRoot: process.resourcesPath, userDataRoot: app.getPath("userData") },
      listActiveWork: listMainWorkbenchActiveWork,
      branchOwner: createBranchLifecycleCommandOwner({
        resolveTarget: async (root, integrationRoot) => {
          if (!integrationRoot) return null;
          const config = desktopLaunchSettings().configPath;
          const resolved = resolveDeferredProjectLaunchSettings({ env: process.env, cliArgs: desktopCliArgs,
            resourcesRoot: process.resourcesPath, userDataRoot: app.getPath("userData") }, integrationRoot, config);
          if (resolved.workspaceRoot !== integrationRoot || !resolved.pythonPath || !resolved.configPath) return null;
          const inventory = await readNativeBranchInstanceInventory({ integrationRoot, pythonPath: resolved.pythonPath, operatorConfigPath: resolved.configPath });
          const target = resolveBranchLifecycleTarget(inventory, root);
          if (!target) return null;
          const registered = (await readRegistry(instancesRegistryPath())).instances[target.instanceId];
          if (registered && !sameProjectRoot(String(registered.projectRoot || ""), root)) return null;
          return { ...target, runtimeContext: { pythonPath: resolved.pythonPath, operatorConfigPath: resolved.configPath } };
        },
        run: input => orchestrateBranchInstanceLifecycle(input.operation, { schemaVersion: 1,
          path: `branch-instances/${input.operation}`, init: { method: "POST", body: { instanceId: input.target.instanceId, hiddenPresentation: true } } },
          "assistant", input.signal, input.execution),
      }),
    });
    const appearanceMainControl = createAssistantAppearanceMainControl({
      chooseImage: async (kind,signal) => {
        if (!launcherAssistantWindow || shutdownApproved) throw new Error("ASSISTANT_NOT_READY");
        return launcherAssistantWindow.chooseOperatorImage(kind,signal);
      },
      importImage: async (input,deliveryId) => {
        if (!launcherAssistantHost || shutdownApproved) throw new Error("ASSISTANT_NOT_READY");
        return launcherAssistantHost.importOperatorImage(input,deliveryId);
      },
      theme: async (request,signal) => {
        if (signal?.aborted) return { schemaVersion: 1, operation: request.operation, code: "unavailable" };
        let result = request.operation === "read" ? await themeAuthority.read() : await themeAuthority.set(request.theme!, undefined, signal, undefined, "model", request.deliveryId);
        if (request.operation === "set" && result.code === "unknown") {
          const readback = await themeAuthority.read();
          if (readback.code === "read" && readback.snapshot?.writeId === request.deliveryId) result = { code: "applied", snapshot: readback.snapshot };
          else return { schemaVersion: 1, operation: "set", code: "unknown", authorityStatus: "unknown" };
        }
        if (request.operation === "read" && result.code === "uninitialized" && launcherAssistantWindow)
          return await launcherAssistantWindow.requestTheme(request, signal);
        if (!result.snapshot || (result.code !== "applied" && result.code !== "read"))
          return { schemaVersion: 1, operation: request.operation, code: "unavailable" };
        if (request.operation === "set") {
          const assistantSync = await themeProjection.wait(result.snapshot, "assistant");
          if (assistantSync !== "applied") return { schemaVersion: 1, operation: request.operation,
            code: assistantSync === "conflict" ? "conflict" : assistantSync === "unknown" ? "unknown" : "unavailable",
            authorityStatus: "committed", assistantSync, workbenchSync: await themeProjection.wait(result.snapshot, "workbench") };
        }
        return { schemaVersion: 1, operation: request.operation, code: result.code, theme: result.snapshot.theme,
          ...(request.operation === "set" ? { authorityStatus: "committed", assistantSync: "applied", workbenchSync: await themeProjection.wait(result.snapshot, "workbench") } : {}) };
      },
    });
    const configurationReferences = new ConfigurationReferenceLeaseBroker(projectConnection);
    const mainControl: NonNullable<ConstructorParameters<typeof AssistantHost>[0]["mainControl"]> = (request,signal,hostContext) => {
      if (isConfigurationReferenceRequest(request)) return configurationReferences.handle(request, hostContext);
      if (request.action.startsWith("browser_"))
        return createBrowserMainControl({ browser: assistantBrowserOwner, ensureWorkspace: requestOpenAssistantBrowserWorkspace })(request as BrowserMainControlRequest, signal);
      if (request.action === "launcher_theme_get" || request.action === "launcher_theme_set" || request.action === "operator_image_upload")
        return appearanceMainControl(request,signal);
      if (request.action === "initial_migration_receipt") {
        const base = { schemaVersion: 1, projectId: request.projectId, category: request.category,
          operationId: request.operationId, readyForCutover: false };
        return projectConnection.withHistoryImport(request.projectId, async () => {
          if (request.category === "reminder_handoff") {
            const syncId = `affairs-${request.operationId.slice("initial-".length)}`;
            const host = launcherAssistantHost;
            let observed: Awaited<ReturnType<typeof reminderAttemptResult>>;
            try { observed = await reminderAttemptResult(request.projectId, syncId); }
            catch { return { ...base, state: "unknown", code: "unknown" }; }
            if (observed) {
              if (observed.state !== "pending" || !host) return { ...base, state: "unknown", code: "unknown" };
              try {
                if (await host.reminderHandoffReceipt(request.projectId, projectConnection.snapshot().revision) === "pending")
                  return { ...base, syncId, ...observed };
              } catch { /* The original target or registration is no longer confirmed. */ }
              return { ...base, state: "unknown", code: "unknown" };
            }
            let state: "pending" | "unknown" = "unknown";
            try { if (host) state = await host.reminderHandoffReceipt(request.projectId, projectConnection.snapshot().revision); }
            catch { /* A missing or changed original remains unknown. */ }
            return state === "pending" ? { ...base, state: "queued", code: "queued",
              syncId: `affairs-${request.operationId.slice("initial-".length)}`,
              waitingFor: reminderHandoffStages.get(request.operationId) ?? "unknown" }
              : { ...base, state: "unknown", code: "unknown" };
          }
          let state: "queued" | "completed" | "partial" | "unknown" | "not_found" = initialMigrationStates.get(request.operationId) ?? "not_found";
          if (state === "not_found" && initialMigrationResults) {
            const stored = await initialMigrationResults.get(request.operationId);
            state = stored === "not_started" ? "unknown" : stored ?? "not_found";
          }
          // A re-registered project has a different opaque ID. Existing intents
          // may belong to that source, so a different hash is not proof of absence.
          if (state === "not_found" && (initialMigrationRecoveryUncertain || initialMigrationStates.size > 0)) state = "unknown";
          return { ...base, state, code: state };
        }).catch(() => ({ ...base, state: "unknown", code: "unknown" }));
      }
      if (request.action === "initial_migration_queue") {
        const base = { schemaVersion: 1, projectId: request.projectId, previewId: request.previewId,
          category: request.category, operationId: request.operationId, readyForCutover: false,
          ...(request.category === "knowledge_recovery" ? { originalSyncId: request.originalSyncId } : {}) };
        const host = launcherAssistantHost;
        if (!host || shutdownApproved) return Promise.resolve({ ...base, state: "rejected", code: "unavailable" });
        return projectConnection.withHistoryImport(request.projectId, async revision => {
          if (request.category !== "reminder_handoff" && initialMigrationRecoveryUncertain)
            return { ...base, state: "unknown", code: "unknown" };
          if (request.category === "reminder_handoff" && request.reauthorize === true) {
            const syncId = `affairs-${request.operationId.slice("initial-".length)}`;
            if (await reminderAttemptResult(request.projectId, syncId)) return { ...base, state: "unknown", code: "unknown" };
            invalidateReminderHandoff(request.projectId);
            // A previous scheduler may have reserved while the first read was
            // pending. Its epoch is now revoked, so check that race again.
            if (await reminderAttemptResult(request.projectId, syncId)) return { ...base, state: "unknown", code: "unknown" };
          }
          const prepared = await host.prepareInitialMigration(request, revision, signal);
          // A reminder handoff is a separate durable intent, never an initial
          // import job or evidence that old notification senders have stopped.
          if (request.category === "reminder_handoff") {
            if (prepared === "busy") {
              // Consult the same original ID, but neither an absent/unknown
              // receipt nor a still-active publisher proves non-publication.
              try { await host.reminderHandoffReceipt(request.projectId, revision); } catch { /* Keep the original ID unknown. */ }
            }
            if (prepared === true) setTimeout(() => scheduleReminderHandoff(request.projectId), 0);
            return prepared === true ? { ...base, state: "queued", code: "queued" }
              : { ...base, state: "unknown", code: "unknown" };
          }
          const previous = initialMigrationStates.get(request.operationId);
          if (prepared === "busy" && !signal?.aborted && !initialMigrationRecoveryUncertain && !previous
              && initialMigrationResults && await initialMigrationResults.get(request.operationId) === null && !signal?.aborted) {
            return { ...base, state: "rejected", code: "busy" };
          }
          if (prepared === true || (previous !== "completed" && previous !== "partial")) initialMigrationStates.set(request.operationId, prepared === true ? "queued" : "unknown");
          if (prepared === true) setTimeout(() => scheduleInitialMigration(), 0);
          return prepared === true ? { ...base, state: "queued", code: "queued" } : { ...base, state: "unknown", code: "unknown" };
        }).catch(() => {
          const previous = initialMigrationStates.get(request.operationId);
          if (previous !== "completed" && previous !== "partial") initialMigrationStates.set(request.operationId, "unknown");
          return { ...base, state: "unknown", code: "unknown" };
        });
      }
      if (request.action === "history_import_receipt") {
        const unknown = { schemaVersion: 1, projectId: request.projectId, previewId: request.previewId,
          state: "unknown", code: "unknown", readyForCutover: false };
        const host = launcherAssistantHost;
        if (!host || shutdownApproved) return Promise.resolve(unknown);
        return projectConnection.withHistoryImport(request.projectId, revision => host.historyReceipt({
          projectId: request.projectId, previewId: request.previewId, revision,
        })).catch(() => unknown);
      }
      if (request.action === "history_import") {
        const host = launcherAssistantHost;
        if (!host || shutdownApproved) return Promise.resolve({ schemaVersion: 1, projectId: request.projectId,
          previewId: request.previewId, state: "rejected", code: "project_unavailable", readyForCutover: false });
        return projectConnection.withHistoryImport(request.projectId, revision => host.importHistory({
          projectId: request.projectId, previewId: request.previewId, turnId: request.turnId, operationId: request.deliveryId, revision, signal,
        }));
      }
      if (request.action === "affairs_sync") {
        const host = launcherAssistantHost;
        if (!host || shutdownApproved) return Promise.resolve(request.recoverSyncId !== undefined
          ? unknownAffairsSyncResult(request) : { ...unknownAffairsSyncResult(request),
            state: "rejected", code: "project_unavailable" });
        return projectConnection.withHistoryImport(request.projectId, revision => host.syncAffairs({
          projectId: request.projectId, previewId: request.previewId, turnId: request.turnId, revision, signal,
          ...(request.recoverSyncId !== undefined ? { recoverSyncId: request.recoverSyncId } : {}),
        }));
      }
      if (request.action === "episodic_sync") {
        const host = launcherAssistantHost;
        if (!host || shutdownApproved) return Promise.resolve(request.recoverSyncId !== undefined
          ? unknownEpisodicSyncResult(request) : { ...unknownEpisodicSyncResult(request),
            state: "rejected", code: "project_unavailable" });
        return projectConnection.withHistoryImport(request.projectId, revision => host.syncEpisodic({
          projectId: request.projectId, previewId: request.previewId, turnId: request.turnId, revision, signal,
          ...(request.recoverSyncId !== undefined ? { recoverSyncId: request.recoverSyncId } : {}),
          ...(request.resolveSyncId !== undefined ? { resolveSyncId: request.resolveSyncId, reviewToken: request.reviewToken } : {}),
        }));
      }
      if (request.action === "project_lifecycle" && (request.operation === "start" || request.operation === "restart")) {
        return projectAdmission.observe(() => {
          const registration = projectConnection.registration(request.projectId);
          if (!registration) throw new Error("PROJECT_ADMISSION_UNKNOWN");
          return registeredAdmissionRoot(registration.root);
        }, () => projectMainControl(request));
      }
      return projectMainControl(request);
    };
    // Standalone mode intentionally discards project settings. The Linux
    // source distribution carries its own interpreter and host beside the shell.
    const linuxRoot = !app.isPackaged && process.platform === "linux" && desktopCliArgs.assistant
      ? resolve(paths.desktopBundleRoot, "../../..") : null;
    const resources = await resolveAssistantResources({ packaged: app.isPackaged, resourcesRoot: paths.resourcesRoot,
      developmentSourceRoot: linuxRoot ?? paths.workspaceRoot,
      developmentPythonPath: linuxRoot ? join(linuxRoot, ".venv", "bin", "python") : app.isPackaged ? "" : desktopPythonPath(),
      env: desktopEnvironment() });
    if (shutdownApproved) return;
    let migrationPending = false;
    const migrationDialog: { current: AbortController | null } = { current: null };
    const canShowMigrationFeedback = () => {
      if (!desktopCliArgs.hiddenPresentation || pendingAssistantOpen?.show === true) return true;
      try { return BrowserWindow.getAllWindows().some(window => !window.isDestroyed() && window.isVisible()
        && window.webContents.getURL() === "vibelution-launcher://launcher/launcher-assistant"); }
      catch { return false; }
    };
    const showMigrationWait = (explicit = false) => {
      if (!migrationPending || migrationDialog.current || shutdownApproved || (!explicit && !canShowMigrationFeedback())) return;
      const controller = new AbortController();
      migrationDialog.current = controller;
      void dialog.showMessageBox({ type: "info", title: "个人助理正在准备",
        message: "正在等待当前工作完成并处理迁移，个人助理会自动继续。",
        detail: "也可以打开启动器，或退出并安全停止迁移。",
        buttons: ["继续等待", "打开启动器", "退出"], cancelId: 0, noLink: true, signal: controller.signal,
      }).then(({ response }) => {
        if (controller.signal.aborted || shutdownApproved) return;
        if (response === 1) void requestOpenLauncherFromAssistant().catch(() => console.warn("ASSISTANT_LAUNCHER_UNAVAILABLE"));
        if (response === 2) { if (assistantOnly) { shutdownApproved = true; app.quit(); }
          else void requestDesktopShellExit().catch(() => console.warn("ASSISTANT_STOP_FAILED")); }
      }).catch(() => console.warn("ASSISTANT_STARTUP_DIALOG_FAILED"))
        .finally(() => { if (migrationDialog.current === controller) migrationDialog.current = null; });
    };
    showAssistantStartupWait = showMigrationWait;
    dismissAssistantStartupWait = () => migrationDialog.current?.abort();
    desktopTray ??= createAssistantTray(resources.sourceRoot, {
      open: () => { if (launcherAssistantWindow) void launcherAssistantWindow.open().then(() => flushAssistantMigrationFeedback?.()).catch(() => console.warn("ASSISTANT_WINDOW_FAILED"));
        else showMigrationWait(true); },
      openLauncher: () => { void requestOpenLauncherFromAssistant().catch(() => {
        void dialog.showMessageBox({ type: "error", title: "启动器暂不可用",
          message: "未能打开项目管理，请确认选择的是可用的 Vibelution 项目目录后重试。" });
      }); },
      quit: () => { if (!assistantOnly) { void requestDesktopShellExit().catch(() => console.warn("ASSISTANT_STOP_FAILED")); return; }
        shutdownApproved = true; app.quit(); },
    });
    // Existing deployments may explicitly disable the capability. Normal
    // startup needs no separate setting for queued migrations to progress.
    const initialMigrationControl = process.env.VIBELUTION_INITIAL_MIGRATION_EXPERIMENT !== "0";
    const profileRoot = join(paths.userDataRoot, "assistant", "profile");
    const recoverQueuedMigrations = async () => {
      if (!initialMigrationResults) throw new Error("ASSISTANT_INITIAL_MIGRATION_RECOVERY_UNAVAILABLE");
      return await recoverInitialMigrations({ registry: projectConnection,
        results: initialMigrationResults,
        targetProfile: profileRoot, sourceConfig: desktopLaunchSettings().configPath,
        targetConfig: async (operationId, registryDigest) => join(profileRoot, `.initial-migration-models-v1-${operationId}-${registryDigest}.toml`),
        verifyResult: (operationId, state) => verifyInitialMigrationResult({ targetProfile: profileRoot,
          sourceRoot: resources.sourceRoot, pythonPath: resources.pythonPath, pythonArguments: resources.pythonArguments,
          runtimeRoot: join(paths.userDataRoot, "assistant", "runtime"), env: resources.env, signal: launcherAssistantStartupAbort.signal }, operationId, state),
        sourceRoot: resources.sourceRoot, pythonPath: resources.pythonPath, pythonArguments: resources.pythonArguments,
        runtimeRoot: join(paths.userDataRoot, "assistant", "runtime"), env: resources.env, signal: launcherAssistantStartupAbort.signal });
    };
    // A crash marker is only examined before starting the resident host. A
    // trusted new inventory is needed; failure keeps the original ID pending.
    const pendingRecovery = projectConnection.pendingPreHostRecovery();
    if (pendingRecovery && !shutdownApproved) {
      migrationPending = true;
      assistantMigrationPending = true;
      const waitTimer = setTimeout(() => { if (!desktopCliArgs.hiddenPresentation || pendingAssistantOpen?.show) showMigrationWait(); }, 1000);
      try {
        await launcherStateStore.refresh("assistant_recovery_source");
        if (!shutdownApproved) await projectConnection.recoverPreHostSource(pendingRecovery.operationId, async marker => {
          let finishDrain!: () => void;
          const drained = new Promise<void>(resolveDrain => { finishDrain = resolveDrain; });
          let seal: ProjectAdmissionSeal | undefined;
          const onRevoke = () => projectConnection.revokePreHostRecovery();
          const releaseSeal = () => { if (seal) { seal.signal.removeEventListener("abort", onRevoke); seal.release(); } };
          try {
            seal = projectAdmission.seal(marker.registration.root, { drainOnRevoke: () => drained });
            seal.signal.addEventListener("abort", onRevoke, { once: true });
            await seal.drain();
          } catch { finishDrain(); releaseSeal(); return null; }
          try {
            if (shutdownApproved) { finishDrain(); releaseSeal(); return null; }
            const worker = await startPrehostRecoveryJob({ marker, sourceRoot: resources.sourceRoot,
              pythonPath: resources.pythonPath, pythonArguments: resources.pythonArguments,
              runtimeRoot: join(paths.userDataRoot, "assistant", "runtime"), sourceConfig: desktopLaunchSettings().configPath,
              sourceProjectsHome: resolveProjectsHome(), targetProfile: profileRoot, env: resources.env, projectSeal: seal });
            if (!worker) { finishDrain(); releaseSeal(); return null; }
            return { ...worker, release: async () => {
              try { await worker.release(); }
              catch (error) {
                if (error instanceof PrehostRecoveryDrainedUnknown) { finishDrain(); releaseSeal(); }
                throw error;
              }
              finishDrain(); releaseSeal();
            } };
          } catch (error) {
            if (error instanceof PrehostRecoveryDrainedUnknown) { finishDrain(); releaseSeal(); }
            // Any other failed startup may still own an undrained Job.
            return null;
          }
        });
      } catch { /* Keep the same recovery marker and do not replay its operation. */ }
      finally {
        migrationPending = false;
        assistantMigrationPending = false;
        clearTimeout(waitTimer);
        migrationDialog.current?.abort();
      }
    }
    if (initialMigrationControl) {
      migrationPending = true;
      assistantMigrationPending = true;
      const waitTimer = setTimeout(() => { if (!desktopCliArgs.hiddenPresentation || pendingAssistantOpen?.show) showMigrationWait(); }, 1000);
      try {
        initialMigrationResults = new InitialMigrationResults(join(paths.userDataRoot, "assistant", "initial-migration-results"));
        const recovered = await recoverQueuedMigrations();
        for (const item of recovered) initialMigrationStates.set(item.operationId, item.state);
      } catch {
        // Listing/receipt failures leave intents unknown; no writer is replayed.
        initialMigrationRecoveryUncertain = true;
        console.warn("ASSISTANT_INITIAL_MIGRATION_RECOVERY_UNAVAILABLE");
      } finally {
        migrationPending = false;
        assistantMigrationPending = false;
        showAssistantStartupWait = null;
        dismissAssistantStartupWait = null;
        clearTimeout(waitTimer);
        migrationDialog.current?.abort();
      }
    }
    let migrationTimer: ReturnType<typeof setTimeout> | undefined;
    let migrationRunning = false;
    let migrationWarningShown = false;
    let migrationWarningPending = projectConnection.hasPendingPreHostRecovery();
    const migrationReceiptDetails: string[] = [];
    flushAssistantMigrationFeedback = () => {
      if (shutdownApproved || !canShowMigrationFeedback()) return;
      showMigrationWait();
      if (migrationWarningPending && !migrationWarningShown) {
        migrationWarningPending = false;
        migrationWarningShown = true;
        const recoveryReceipt = projectConnection.pendingPreHostRecovery();
        void dialog.showMessageBox({ type: "warning", title: "个人助理迁移等待中",
          message: "暂时无法确认所有工作已安全结束，迁移仍在等待。",
          detail: `已有任务不会因为这次等待被强制停止；可以继续使用原回执查询结果。${
            recoveryReceipt ? ` 原编号：${recoveryReceipt.operationId}` : ""}`,
          buttons: ["确定"], noLink: true }).catch(() => console.warn("ASSISTANT_MIGRATION_WARNING_FAILED"));
      }
      for (const detail of migrationReceiptDetails.splice(0)) {
        void dialog.showMessageBox({ type: "info", title: "个人助理迁移结果", message: "迁移处理结果",
          detail, buttons: ["确定"], noLink: true }).catch(() => console.warn("ASSISTANT_MIGRATION_RECEIPT_DISPLAY_FAILED"));
      }
    };
    if (migrationWarningPending) flushAssistantMigrationFeedback();
    const activeReminderHandoffs = new Set<string>();
    const reminderHandoffStages = new Map<string, string>();
    const reminderHandoffWaitReasons = new Map<string, string>();
    const logReminderHandoffWait = (operationId: string, reason: string) => {
      if (reminderHandoffWaitReasons.get(operationId) === reason) return;
      reminderHandoffWaitReasons.set(operationId, reason);
      console.warn("REMINDER_HANDOFF_WAIT", JSON.stringify({ operationId, reason }));
    };
    const showReminderHandoffStage = (operationId: string, stage: string) => {
      if (reminderHandoffStages.get(operationId) === stage) return;
      reminderHandoffStages.set(operationId, stage);
      const text = stage === "window" ? "等待原工作台窗口自行关闭，未保存内容仍在原窗口。"
        : stage === "close_transaction" ? "等待原工作台关闭事务完成。"
        : "正在等待旧来源和提醒发送者的安全证明。";
      if (canShowMigrationFeedback()) notifyDesktopTray("旧提醒交接等待中", `${text} 原编号：${operationId}`);
    };
    scheduleReminderHandoff = (projectId: string) => {
      if (shutdownApproved || activeReminderHandoffs.has(projectId)) return;
      const host = launcherAssistantHost, provider = windowProvider, legacy = legacyReminderAdmission;
      if (!host || !provider || !legacy) return;
      activeReminderHandoffs.add(projectId);
      void (async () => {
        let seal: ProjectAdmissionSeal | undefined;
        let captured: WorkbenchNaturalJobRetirement[] = [];
        let owner: ReturnType<typeof startManagedLegacyReminderRetirement> | undefined;
        let operationId: string | undefined;
        const generation = reminderHandoffGenerations.get(projectId) ?? 0;
        const current = () => (reminderHandoffGenerations.get(projectId) ?? 0) === generation;
        const wait = (reason: string) => { if (operationId && current() && !shutdownApproved) logReminderHandoffWait(operationId, reason); };
        const checkGeneration = () => { if (!current()) throw new Error("REMINDER_HANDOFF_REVOKED"); };
        const cancel = () => { owner?.dispose(); seal?.release(); };
        reminderHandoffCancels.set(projectId, cancel);
        const delay = () => new Promise<void>(resolveDelay => setTimeout(resolveDelay, 250));
        try {
          const source = await projectConnection.withHistoryImport(projectId, async revision => {
            try { return await host.reminderHandoffSource(projectId, revision); } catch { return null; }
          }).catch(() => null);
          checkGeneration();
          if (!source) {
            // The registered project supplies only the original diagnostic ID.
            try {
              if (typeof projectConnection.snapshot().projects[projectId] === "string")
                operationId = `initial-${createHash("sha256").update(`${projectId}:reminder_handoff`).digest("hex").slice(0, 40)}`;
            } catch { /* No authoritative project ID is available for logging. */ }
            wait("source_unavailable"); return;
          }
          operationId = source.operationId;
          if (shutdownApproved || launcherAssistantHost !== host || windowProvider !== provider) return;
          if (await reminderAttemptResult(projectId, source.syncId)) return;
          checkGeneration();
          showReminderHandoffStage(source.operationId, "unknown");
          let snapshot: ReturnType<typeof projectConnection.snapshot>, registration: ReturnType<typeof projectConnection.registration>;
          try { snapshot = projectConnection.snapshot(); registration = projectConnection.registration(projectId); }
          catch { wait("registration_unavailable"); return; }
          if (!registration || snapshot.projects[projectId] !== registration.root) { wait("registration_unavailable"); return; }
          // Only a launched offline writer delays a revoked, unbound request.
          // The original Workbench Job retains its own natural protection.
          let workerDrain: Promise<Record<string, unknown>> | undefined;
          seal = projectAdmission.seal(registration.root, { drainOnRevoke: () => workerDrain?.then(() => undefined, () => undefined) ?? Promise.resolve() });
          await seal.drain();
          checkGeneration();
          seal.check();
          const currentSource = await projectConnection.withHistoryImport(projectId, async revision => {
            try { return await host.reminderHandoffSource(projectId, revision); } catch { return null; }
          });
          checkGeneration();
          seal.check();
          if (!currentSource || JSON.stringify(currentSource) !== JSON.stringify(source)) { wait("source_changed"); return; }
          let registry: Awaited<ReturnType<typeof readRegistry>>;
          try { registry = await readRegistry(instancesRegistryPath()); }
          catch { wait("instances_unavailable"); return; }
          checkGeneration();
          seal.check();
          let instanceIds: string[];
          try { instanceIds = registeredInstancesForPhysicalRoot(registry.instances, registration.root); }
          catch { wait("instances_unattributable"); return; }
          try {
            if (paths.workspaceRoot && registeredAdmissionRoot(paths.workspaceRoot) === registration.root && !instanceIds.includes("main")) instanceIds.push("main");
          } catch { /* A separately registered source need not be the main workspace. */ }
          if (!instanceIds.length) { wait("instances_unavailable"); return; }
          let pid: ReturnType<typeof getTrackedWorkbenchJobPid>;
          try { pid = getTrackedWorkbenchJobPid(registration.root); }
          catch { wait("job_untracked"); return; }
          let matchingRows: typeof registry.instances[string][];
          try { matchingRows = Object.values(registry.instances).filter(row => typeof row.projectRoot === "string"
            && registeredInstancesForPhysicalRoot({ row }, registration.root).length === 1); }
          catch { wait("instances_unattributable"); return; }
          if (!pid) { wait("job_untracked"); return; }
          if (!matchingRows.length) { wait("instances_unavailable"); return; }
          if (matchingRows.some(row => row.spawnPid !== pid)) { wait("registry_pid_mismatch"); return; }
          let job: ReturnType<typeof captureTrackedWorkbenchJobNaturalRetirement>;
          try { job = captureTrackedWorkbenchJobNaturalRetirement(registration.root, pid); }
          catch { wait("job_capture_unavailable"); return; }
          if (!job) { wait("job_capture_unavailable"); return; }
          captured = [job];
          const verifyBinding = () => {
            checkGeneration();
            seal!.check();
            const current = projectConnection.snapshot(), row = projectConnection.registration(projectId);
            if (launcherAssistantHost !== host || windowProvider !== provider || current.revision !== snapshot.revision
                || current.projects[projectId] !== registration.root || JSON.stringify(row) !== JSON.stringify(registration))
              throw new Error("REMINDER_HANDOFF_SOURCE_CHANGED");
            // Re-read the complete physical attribution; a new or unknown row
            // cannot be silently treated as an absent sender.
            const raw = JSON.parse(readFileSync(instancesRegistryPath(), "utf8")) as { instances?: Record<string, { projectRoot?: unknown }> };
            if (!raw || !raw.instances || typeof raw.instances !== "object" || Array.isArray(raw.instances)) throw new Error("REMINDER_HANDOFF_SOURCE_CHANGED");
            const currentIds = registeredInstancesForPhysicalRoot(raw.instances, registration.root);
            if (instanceIds.includes("main") && !currentIds.includes("main")) currentIds.push("main");
            if (JSON.stringify(currentIds.sort()) !== JSON.stringify([...instanceIds].sort())) throw new Error("REMINDER_HANDOFF_SOURCE_CHANGED");
          };
          const verifyWindowCloseSettled = () => {
            const transaction = mainWorkbenchCloseStore.currentTransaction();
            if (desktopLifecycleCoordinator.pendingReason() || pendingWorkbenchCloseAck
                || transaction && transaction.phase !== "succeeded" && transaction.phase !== "failed"
                || instanceIds.some(id => { const state = launcherLifecycleSupervisor.snapshot(id); return state && state.phase !== "ready"; }))
              throw new Error("REMINDER_HANDOFF_CLOSE_PENDING");
          };
          owner = startManagedLegacyReminderRetirement({ provider, instanceIds, jobs: captured, admission: seal,
            verifyBinding, verifyWindowCloseSettled, drainIngress: async () => {
              await legacy.fence.drainIngress();
              await Promise.all(instanceIds.map(id => launcherLifecycleSupervisor.captureExecutionDrain(id)));
            } });
          const onAbort = () => owner?.dispose();
          seal.signal.addEventListener("abort", onAbort, { once: true });
          while (!shutdownApproved && !seal.signal.aborted && owner.state === "pending") {
            showReminderHandoffStage(source.operationId, owner.waitingFor ?? "unknown");
            if (owner.waitingFor === "unknown") wait("retirement_proof_unavailable");
            await delay();
          }
          if (shutdownApproved) owner.dispose();
          const result = await owner.completion;
          seal.signal.removeEventListener("abort", onAbort);
          // The managed drain deliberately does not certify other senders.
          if (result.state !== "managed_drained" || shutdownApproved || seal.signal.aborted) return;
          showReminderHandoffStage(source.operationId, "unknown");
          const sealedSource = seal;
          let retryOffline = false;
          const attemptOffline = async () => {
            while (migrationRunning && !shutdownApproved && !sealedSource.signal.aborted) await delay();
            if (shutdownApproved || sealedSource.signal.aborted) return;
            migrationRunning = true;
            let admission: ReturnType<AssistantHost["beginMigrationAdmission"]> | undefined;
            let registryGate: ReturnType<AssistantProjectRegistryConnection["beginMigrationTransition"]> | undefined;
            let barrierAttempted = false, retired = false, reopened = false, remindersDrained = false;
            const reminders = stopLauncherAssistantReminders;
            try {
              if (!reminders) return;
              verifyBinding();
              await reminders.drainForMigration();
              remindersDrained = true;
              if (shutdownApproved || sealedSource.signal.aborted) return;
              admission = host.beginMigrationAdmission();
              await admission.drained;
              registryGate = projectConnection.beginMigrationTransition();
              await registryGate.drained;
              verifyBinding();
              const queueDrains = Object.values(projectConnection.snapshot().projects).map(root => {
                const queue = existingMainLineCommandQueueForProject(root);
                if (!queue) return Promise.resolve();
                if (!queue.captureExecutionDrain) throw new Error("ASSISTANT_EXECUTION_DRAIN_UNKNOWN");
                return queue.captureExecutionDrain();
              });
              let queuesDrained = false;
              const queued = Promise.all(queueDrains).then(() => { queuesDrained = true; });
              while (!queuesDrained && !shutdownApproved && !sealedSource.signal.aborted) await Promise.race([queued, delayMigration()]);
              if (!queuesDrained || shutdownApproved || sealedSource.signal.aborted) return;
              await admission.seal();
              verifyBinding();
              barrierAttempted = true;
              await host.migrationBarrier("prepare");
              let state = await host.migrationBarrier("status");
              while (state === "probing" && !shutdownApproved && !sealedSource.signal.aborted) {
                await delayMigration();
                state = await host.migrationBarrier("status");
              }
              // Busy may need an ordinary user action to settle. Release the
              // host gates, retaining the captured source and its project seal.
              if (state === "busy" && !shutdownApproved && !sealedSource.signal.aborted) { retryOffline = true; return; }
              if (state !== "ready" || shutdownApproved || sealedSource.signal.aborted) return;
              while (!shutdownApproved && !sealedSource.signal.aborted && !(retired = await projectConnection.retireHostForMigration())) {
                // Only an acknowledged retirement can stay in this wait. A
                // failed host must go through the separate dead-Job path in
                // finally; it never authorizes the offline worker.
                if (host.snapshot().state !== "stopping") return;
                await delayMigration();
              }
              if (!retired || shutdownApproved || sealedSource.signal.aborted) return;
              const outcome = await projectConnection.withPreHostSource(projectId, async lease => {
                verifyBinding();
                if (lease.revision !== snapshot.revision || JSON.stringify(lease.registration) !== JSON.stringify(registration))
                  throw new Error("REMINDER_HANDOFF_SOURCE_CHANGED");
                const attempt = await reminderStore().reserve({ requestId: `${source.syncId}.attempt`, projectId, operation: "start" });
                if (!attempt.created) return { state: "unknown" as const };
                verifyBinding();
                workerDrain = runReminderOfflineJob({ sourceRoot: resources.sourceRoot, pythonPath: resources.pythonPath,
                  pythonArguments: resources.pythonArguments, runtimeRoot: join(paths.userDataRoot, "assistant", "runtime"),
                  env: resources.env, lease, projectSeal: sealedSource, signal: launcherAssistantStartupAbort.signal,
                  binding: { registeredProjectId: projectId, sourceConfig: desktopLaunchSettings().configPath,
                    sourceProjectsHome: resolveProjectsHome(), targetProfile: profileRoot,
                    targetConfig: join(profileRoot, `.initial-migration-models-v1-${source.operationId}-${source.registryDigest}.toml`),
                    syncId: source.syncId, mode: "start", recoveryId: null } });
                return await workerDrain;
              }, { operationId: source.syncId, receiptConfirmed: outcome => outcome.state === "pending" });
              if (outcome.state === "pending") {
                verifyBinding();
                const label = outcome.code === "affairs_conflicts" ? `conflicts-${outcome.conflictCount}`
                  : outcome.code === "sender_proof_unavailable" ? `sender-${outcome.uncertainCount}` : "";
                if (label) {
                  const recorded = await reminderStore().reserve({ requestId: `${source.syncId}.result`, projectId: label, operation: "start" });
                  if (recorded.created && outcome.code === "affairs_conflicts" && canShowMigrationFeedback())
                    notifyDesktopTray("旧提醒交接等待中", `事务存在冲突，仍需处理。原编号：${source.operationId}`);
                }
              }
            } finally {
              if (!retired && barrierAttempted && !shutdownApproved) {
                while (!shutdownApproved) {
                  try { if (await host.migrationBarrier("release") === "idle") break; } catch { /* Inspect only the captured Job below. */ }
                  try {
                    if (host.prepareDeadForMigrationRetirement() && await projectConnection.retireHostForMigration()) {
                      retired = true;
                      break;
                    }
                  } catch { /* Retain every fence until the same Job is confirmed drained. */ }
                  await delayMigration();
                }
              }
              if (retired && !shutdownApproved) {
                while (!shutdownApproved && !reopened) {
                  try {
                    const recovery = projectConnection.hasPendingPreHostRecovery();
                    await projectConnection.start((current, suspended) => {
                      host.prepareForMigrationRestart(current, suspended); return host;
                    }, { migration: true, ...(recovery ? { recovery: true } : {}) });
                    reopened = true;
                  } catch {
                    // Keep the same host and every admission fence. A failed
                    // migration start may still own its undexited native Job.
                    await delayMigration();
                  }
                }
              }
              if (!shutdownApproved && (!retired || reopened)) {
                registryGate?.release(); admission?.release();
                if (remindersDrained) reminders?.resumeAfterMigration();
              }
              migrationRunning = false;
              scheduleInitialMigration();
            }
          };
          do {
            retryOffline = false;
            await attemptOffline();
            if (retryOffline && !shutdownApproved && !seal.signal.aborted) await delayMigration();
          } while (retryOffline && !shutdownApproved && !seal.signal.aborted);
        } catch { if (!shutdownApproved && current()) wait("handoff_validation_failed"); }
        finally {
          owner?.dispose();
          seal?.release();
          // release() cannot remove the protection while a captured Job lives;
          // revocation waits for its real exit and output drain first.
          if (captured.length) {
            while (!(await Promise.all(captured.map(job => job()))).every(Boolean)) await delay();
            captured.forEach(job => job.release());
          }
          if (reminderHandoffCancels.get(projectId) === cancel) reminderHandoffCancels.delete(projectId);
          activeReminderHandoffs.delete(projectId);
        }
      })();
    };
    const retryReminderHandoffs = () => {
      if (shutdownApproved || !launcherAssistantHost) return;
      try {
        const host = launcherAssistantHost;
        for (const projectId of Object.keys(projectConnection.snapshot().projects)) {
          void projectConnection.withHistoryImport(projectId, async revision => {
            try { return await host.reminderHandoffReceipt(projectId, revision); } catch { return "unknown"; }
          }).then(state => { if (state === "pending") scheduleReminderHandoff(projectId); }).catch(() => undefined);
        }
      } catch { /* No registry authority means no handoff admission. */ }
      const timer = setTimeout(retryReminderHandoffs, 15_000);
      timer.unref?.();
    };
    const delayMigration = () => new Promise<void>(resolve => setTimeout(resolve, 1000));
    scheduleInitialMigration = () => {
      if (!initialMigrationControl || initialMigrationRecoveryUncertain || shutdownApproved || migrationRunning || migrationTimer
        || ![...initialMigrationStates.values()].includes("queued")) return;
      migrationTimer = setTimeout(() => { migrationTimer = undefined; void runQueuedMigration(); }, 1000);
    };
    const runQueuedMigration = async () => {
      const host = launcherAssistantHost;
      const reminders = stopLauncherAssistantReminders;
      if (!host || !reminders || shutdownApproved || migrationRunning || !initialMigrationResults) return;
      migrationRunning = true;
      migrationPending = true;
      assistantMigrationPending = true;
      const waitTimer = setTimeout(() => showMigrationWait(), 1000);
      let admission: ReturnType<AssistantHost["beginMigrationAdmission"]> | undefined;
      let registryGate: ReturnType<AssistantProjectRegistryConnection["beginMigrationTransition"]> | undefined;
      let barrierAttempted = false;
      let retired = false;
      let reopened = false;
      let remindersDrained = false;
      let releaseReceiptFence: (() => void) | undefined;
      let queuedIds: string[] = [];
      let intentsCaptured = false;
      const captureAdmittedIntents = () => {
        queuedIds = [...initialMigrationStates].filter(([, state]) => state === "queued" || state === "unknown").map(([id]) => id);
        intentsCaptured = true;
      };
      // Shutdown must wait even if it arrives while the reminder pump or an
      // already admitted initial-migration request is still draining.
      initialMigrationReceiptFence = new Promise<void>(resolve => { releaseReceiptFence = resolve; });
      const persistUnknownReceipts = async () => {
        while (true) {
          try {
            for (const id of queuedIds) {
              const state = initialMigrationStates.get(id);
              if (state !== "queued" && state !== "unknown") continue;
              initialMigrationStates.set(id, await initialMigrationResults.recordUnknown(id));
            }
            initialMigrationRecoveryUncertain = true;
            return;
          } catch { await delayMigration(); }
        }
      };
      try {
        // Migration needs every dialog to settle, but normal shutdown has its
        // own bounded dialog wait and still drains accepted click writes.
        // Let shutdown reach that stop path without pretending this drain ended.
        const signal = launcherAssistantStartupAbort.signal;
        let onAbort!: () => void;
        const exit = new Promise<boolean>(resolve => {
          onAbort = () => resolve(false);
          signal.addEventListener("abort", onAbort, { once: true });
          if (signal.aborted) onAbort();
        });
        let drained: boolean;
        try { drained = await Promise.race([reminders.drainForMigration().then(() => true), exit]); }
        finally { signal.removeEventListener("abort", onAbort); }
        if (!drained) return;
        remindersDrained = true;
        if (shutdownApproved) return;
        admission = host.beginMigrationAdmission();
        await admission.drained;
        registryGate = projectConnection.beginMigrationTransition();
        await registryGate.drained;
        captureAdmittedIntents();
        if (shutdownApproved) return;
        // A lifecycle delivery can return while its native queue executor is
        // still running. The host gate excludes new assistant submissions;
        // inspect each already-created canonical project queue separately.
        const queueDrains = Object.values(projectConnection.snapshot().projects).map(root => {
          const queue = existingMainLineCommandQueueForProject(root);
          if (!queue) return Promise.resolve();
          if (!queue.captureExecutionDrain) throw new Error("ASSISTANT_EXECUTION_DRAIN_UNKNOWN");
          return queue.captureExecutionDrain();
        });
        const queuesDrained = await Promise.race([
          Promise.all(queueDrains).then(() => true),
          delayMigration().then(() => false),
        ]);
        if (!queuesDrained || shutdownApproved) return;
        await admission.seal();
        if (shutdownApproved) return;
        barrierAttempted = true;
        await host.migrationBarrier("prepare");
        let state = await host.migrationBarrier("status");
        while (state === "probing" && !shutdownApproved) {
          await delayMigration();
          state = await host.migrationBarrier("status");
        }
        if (state !== "ready" || shutdownApproved) return;
        while (!shutdownApproved && !(retired = await projectConnection.retireHostForMigration())) {
          // A still-ready host never accepted a retirement request. Release
          // the proof and retry later; a stopping host retains the same Job.
          if (host.snapshot().state !== "stopping") return;
          await delayMigration();
        }
        if (!retired || shutdownApproved) return;
        try {
          const recovered = await recoverQueuedMigrations();
          const seen = new Set(recovered.map(item => item.operationId));
          for (const item of recovered) initialMigrationStates.set(item.operationId, item.state);
          for (const [id, status] of initialMigrationStates) if (status === "queued" && !seen.has(id)) initialMigrationStates.set(id, "unknown");
        } catch {
          initialMigrationRecoveryUncertain = true;
          for (const [id, status] of initialMigrationStates) if (status === "queued") initialMigrationStates.set(id, "unknown");
        }
      } catch {
        console.warn("ASSISTANT_INITIAL_MIGRATION_WAITING");
        if (!migrationWarningShown && !shutdownApproved) { migrationWarningPending = true; flushAssistantMigrationFeedback?.(); }
      } finally {
        if (!retired && barrierAttempted && !shutdownApproved) {
          // An unavailable response is not proof that the host fence opened.
          // Keep all other gates held until the same owner confirms release.
          while (!shutdownApproved) {
            try { if (await host.migrationBarrier("release") === "idle") break; }
            catch { /* Retain the original host and producer fences. */ }
            try {
              if (host.prepareDeadForMigrationRetirement()) {
                // The visible unknown must survive a restart before gates can
                // open. Shutdown also waits for this same durable fence.
                await persistUnknownReceipts();
                if (!await projectConnection.retireHostForMigration()) { await delayMigration(); continue; }
                retired = true;
                break;
              }
            } catch { /* Keep the fences on incomplete or ambiguous drain. */ }
            await delayMigration();
          }
        }
        if (retired && !shutdownApproved) {
          while (!shutdownApproved && !reopened) {
            try {
              const recovery = projectConnection.hasPendingPreHostRecovery();
              await projectConnection.start((snapshot, suspended) => {
                host.prepareForMigrationRestart(snapshot, suspended);
                return host;
              }, { migration: true, ...(recovery ? { recovery: true } : {}) });
              reopened = true;
            } catch {
              // Keep the original host and all producer fences until the
              // captured startup Job has been confirmed drained.
              await delayMigration();
            }
          }
        }
        if (shutdownApproved) {
          // If exit won before the ordinary drain, close both admission gates
          // and wait for their existing writers before taking the snapshot.
          while (!intentsCaptured) {
            try {
              admission ??= host.beginMigrationAdmission();
              registryGate ??= projectConnection.beginMigrationTransition();
              await admission.seal();
              await registryGate.drained;
              captureAdmittedIntents();
            } catch { await delayMigration(); }
          }
          await persistUnknownReceipts();
        }
        if (!shutdownApproved && (!retired || reopened)) {
          registryGate?.release();
          admission?.release();
          if (remindersDrained) reminders.resumeAfterMigration();
        }
        releaseReceiptFence?.();
        if (releaseReceiptFence) initialMigrationReceiptFence = null;
        clearTimeout(waitTimer);
        migrationDialog.current?.abort();
        migrationPending = false;
        assistantMigrationPending = false;
        migrationRunning = false;
        if (reopened && !shutdownApproved && queuedIds.length) {
          const labels = { completed: "已完成", partial: "部分完成", unknown: "结果待确认", queued: "等待中" } as const;
          const detail = queuedIds.map(id => `${id}：${labels[initialMigrationStates.get(id) ?? "unknown"]}`).join("\n");
          migrationReceiptDetails.push(detail);
          flushAssistantMigrationFeedback?.();
        }
        scheduleInitialMigration();
      }
    };
    acquireResidentAssistantLifecycleLease = async (signal, waitForFailedRelease) => {
      const host = launcherAssistantHost, reminders = stopLauncherAssistantReminders;
      if (!host || !reminders || shutdownApproved || migrationRunning || assistantMigrationPending)
        throw new Error("ASSISTANT_LIFECYCLE_UNAVAILABLE");
      migrationRunning = true;
      return acquireAssistantLifecycleLease({ host, projects: projectConnection, reminders, signal, waitForFailedRelease,
        current: () => !shutdownApproved && !launcherAssistantStartupAbort.signal.aborted
          && launcherAssistantHost === host && stopLauncherAssistantReminders === reminders,
        reopen: () => !shutdownApproved && !launcherAssistantStartupAbort.signal.aborted && launcherAssistantHost === host,
        releaseOwner: () => { migrationRunning = false; scheduleInitialMigration(); },
        drainQueues: async () => {
          const drains = Object.values(projectConnection.snapshot().projects).map(root => {
            const queue = existingMainLineCommandQueueForProject(root);
            if (!queue) return Promise.resolve();
            if (!queue.captureExecutionDrain) throw new Error("ASSISTANT_EXECUTION_DRAIN_UNKNOWN");
            return queue.captureExecutionDrain();
          });
          let timer: ReturnType<typeof setTimeout> | undefined;
          try {
            const drained = await Promise.race([Promise.all(drains).then(() => true),
              new Promise<boolean>(resolve => { timer = setTimeout(() => resolve(false), 1000); })]);
            if (!drained) throw new Error("ASSISTANT_LIFECYCLE_BUSY");
          } finally { if (timer) clearTimeout(timer); }
        },
      });
    };
    if (shutdownApproved) return;
    await new Promise<void>((windowOpened, startupFailed) => {
      void projectConnection.start((snapshot, projectsSuspended) => {
        const host = new AssistantHost({
          ...(linuxRoot ? { native: linuxAssistantJob } : {}),
          profileRoot: join(paths.userDataRoot, "assistant", "profile"),
          runtimeRoot: join(paths.userDataRoot, "assistant", "runtime"),
          sourceRoot: resources.sourceRoot, pythonPath: resources.pythonPath, pythonArguments: resources.pythonArguments,
          env: resources.env, projects: snapshot.projects, projectSnapshot: snapshot, projectsSuspended,
          startupSignal: launcherAssistantStartupAbort.signal,
          mainControl, mainControlSettled: (request, result, accepted, hostContext) => {
            if (isConfigurationReferenceRequest(request)) configurationReferences.settled(request, result, accepted, hostContext);
          }, appearanceControl: true, browserControl: true, initialMigrationControl,
        });
        launcherAssistantHost = host;
        // Idle code-reload watch: when merged assistant-only code lands, the
        // watch asks the workbench code-freshness layer and reloads this host
        // while it is idle (never interrupts a working host). The watch holds
        // this same host instance — restartForUser stops and starts
        // generations on it, so the reference stays valid across reloads.
        assistantCodeReloadWatch?.stop();
        let assistantWatchPort = 0;
        try { assistantWatchPort = Number(new URL(resolveOrchestratedWorkbenchUrl()).port || 0); }
        catch { assistantWatchPort = 0; }
        if (assistantWatchPort > 0) {
          assistantCodeReloadWatch = startAssistantCodeReloadWatch({
            host: {
              state: () => host.snapshot().state,
              lifecycleStatus: () => host.lifecycleStatus(),
              reload: () => host.reloadForCode(),
            },
            fetchFreshness: defaultFetchAssistantCodeFreshness({ port: assistantWatchPort }),
          });
        }
        launcherAssistantWindow = new AssistantWindow(paths, host, () => shutdownApproved,
          requestOpenLauncherFromAssistant, () => requestOpenLauncherFromAssistant("modelConnection"),
          () => requestOpenLauncherFromAssistant("conversation"), () => requestOpenLauncherFromAssistant("projects"));
        // Resident host session-event pump: light envelopes only, fanned out to
        // the float and the launcher control window. Host retirement aborts the
        // leased generation signal and the pump re-leases the next generation;
        // the shell stop signal ends it without any new exit-path await.
        const assistantEventPump = startAssistantEventPump({
          lease: () => (!shutdownApproved && launcherAssistantHost === host ? host.eventPumpLease() : null),
          stop: launcherAssistantStartupAbort.signal,
          publish: envelope => {
            launcherAssistantWindow?.publishSessionEvent(envelope);
            windowProvider?.sendToLauncher(IPC_CHANNELS.assistantSessionEvent, envelope);
          },
        });
        assistantEventPump.done.catch(() => console.warn("ASSISTANT_EVENT_PUMP_FAILED"));
        startConversationNoticePump({
          host,
          signal: launcherAssistantStartupAbort.signal,
          available: () => !shutdownApproved && !launcherAssistantStopping
            && launcherAssistantHost === host && host.snapshot().state === "ready",
          openAssistant: () => launcherAssistantWindow?.open({ show: true }),
          onError: reason => console.warn(`ASSISTANT_CONVERSATION_NOTICE_${reason.toUpperCase()}_FAILED`),
          notify: (notice, onClick, signal) => new Promise<ConversationNoticeState>(resolve => {
            if (signal.aborted) { resolve("unknown"); return; }
            if (!Notification.isSupported()) { resolve("failed"); return; }
            let settled = false;
            let notification: Notification | undefined;
            const finish = (state: ConversationNoticeState) => {
              if (settled) return;
              settled = true;
              clearTimeout(timeout);
              signal.removeEventListener("abort", abort);
              resolve(state);
            };
            const abort = () => {
              try { notification?.close(); } catch { /* The durable claim remains unknown. */ }
              finish("unknown");
            };
            const timeout = setTimeout(() => finish("unknown"), 10_000);
            signal.addEventListener("abort", abort, { once: true });
            try {
              notification = new Notification({ title: notice.title,
                body: "个人助理有新进展，点击查看会话。", silent: false });
              notification.on("click", onClick);
              notification.once("show", () => finish("shown"));
              notification.once("failed", () => finish("failed"));
              nativeNotificationLifetime.retain(notification);
              if (signal.aborted) abort();
              else notification.show();
            } catch { finish("failed"); }
          }),
        });
        let reminderDialogTail: Promise<unknown> = Promise.resolve();
        const showReminderFallback = (notice: { title: string; body: string }) => {
          const shown = reminderDialogTail.then(() => {
            if (shutdownApproved) throw new Error("ASSISTANT_STOPPED");
            if (!launcherAssistantWindow) throw new Error("ASSISTANT_WINDOW_UNAVAILABLE");
            return launcherAssistantWindow.showReminder(notice);
          });
          reminderDialogTail = shown.then(() => undefined, () => undefined);
          return shown;
        };
        // The host now survives single control failures, so transient reminder
        // transport failures converge behind the same consecutive-failure gate
        // instead of a dialog per failed RPC; any successful reminder RPC
        // clears the streak and re-arms the warning.
        const reminderTransportGate = createReminderTransportWarningGate({
          warn: () => {
            if (shutdownApproved || launcherAssistantStopping) return undefined;
            return dialog.showMessageBox({
              type: "warning", title: "个人助理提醒暂不可用",
              message: "助理暂时无法连接提醒服务，已有事务和发送记录仍会保留。",
              buttons: ["确定"], noLink: true,
            }).catch(() => console.warn("ASSISTANT_REMINDER_WARNING_FAILED"));
          },
        });
        // A fail-closed reminder owner stops the pump; one dialog per episode
        // names the cause and its fix, and the recovery button re-probes the
        // owner immediately. The latch re-arms only after a successful reminder
        // RPC, so a still-blocked probe never spams dialogs.
        const reminderBlockedGuidance = (reason: string): { title: string; message: string; detail: string } => {
          if (reason === "reminder_imported_profile_blocked") {
            return { title: "个人助理提醒已暂停", message: "事务提醒已暂停：该助理档案已导入事务。",
              detail: "请先在事务页完成该档案的归属处理，然后点击「恢复提醒」继续。已有事务和发送记录仍会保留。" };
          }
          if (reason === "receipt_capacity_exceeded") {
            return { title: "个人助理提醒已暂停", message: "事务提醒已暂停：当日提醒回执已达容量上限。",
              detail: "暂停的提醒会在次日自动恢复；也可以稍后点击「恢复提醒」立即重试。已有事务和发送记录仍会保留。" };
          }
          if (reason.startsWith("receipt_")) {
            return { title: "个人助理提醒已暂停", message: "事务提醒已暂停：提醒回执账本损坏或已关闭。",
              detail: "回执损坏时重启不会自动恢复：请停止个人助理后清理该助理 reminder_receipts 下对应日期的回执账本再重建，或点击「恢复提醒」重试。已有事务和发送记录仍会保留。" };
          }
          return { title: "个人助理提醒已暂停", message: "事务提醒已暂停，需要处理后才能继续。",
            detail: "请点击「恢复提醒」重试；若反复出现，请停止并重新启动个人助理。已有事务和发送记录仍会保留。" };
        };
        let reminderBlockedNoticeShown = false;
        const showReminderBlockedNotice = (reason: string) => {
          console.warn(`ASSISTANT_REMINDER_BLOCKED reason=${reason || "unknown"}`);
          if (reminderBlockedNoticeShown || shutdownApproved || launcherAssistantStopping) return;
          reminderBlockedNoticeShown = true;
          const guidance = reminderBlockedGuidance(reason);
          void dialog.showMessageBox({
            type: "warning", title: guidance.title, message: guidance.message, detail: guidance.detail,
            buttons: ["恢复提醒", "稍后"], noLink: true,
          }).then(result => {
            if (result.response === 0) reminderPump.resumeFromBlocked();
          }).catch(() => console.warn("ASSISTANT_REMINDER_WARNING_FAILED"));
        };
        const reminderPump = startAssistantReminderPump({
          host,
          available: () => !shutdownApproved,
          notify: (notice, recoveredFallback, onClick, onFailure, onFallback, onLateFallback, signal) => new Promise((resolve, reject) => {
            if (signal.aborted) { reject(new Error("ASSISTANT_STOPPED")); return; }
            let settled = false;
            let notification: Notification | undefined;
            let resultChannel: "system_notification" | "attention_fallback" | "unknown" = "unknown";
            let lateFallbackStarted = false;
            const timeout = setTimeout(() => {
              if (!settled) {
                settled = true;
                signal.removeEventListener("abort", abortPending);
                reject(new Error("ASSISTANT_REMINDER_NOTIFICATION_UNKNOWN"));
              }
            }, 10_000);
            const abortPending = () => {
              if (settled) return;
              settled = true;
              clearTimeout(timeout);
              signal.removeEventListener("abort", abortPending);
              try { notification?.close(); } catch { /* Its durable receipt remains unknown. */ }
              reject(new Error("ASSISTANT_STOPPED"));
            };
            signal.addEventListener("abort", abortPending, { once: true });
            if (signal.aborted) { abortPending(); return; }
            const fallback = () => {
              if (signal.aborted) return;
              if (settled) {
                if (resultChannel === "attention_fallback" || lateFallbackStarted) return;
                lateFallbackStarted = true;
                console.warn("ASSISTANT_REMINDER_NOTIFICATION_FAILED");
                onLateFallback(() => showReminderFallback(notice).then(result => result.response === 0));
                return;
              }
              settled = true;
              resultChannel = "attention_fallback";
              clearTimeout(timeout);
              signal.removeEventListener("abort", abortPending);
              if (!recoveredFallback) console.warn("ASSISTANT_REMINDER_NOTIFICATION_FAILED");
              onFallback(showReminderFallback(notice).then(result => result.response === 0));
              resolve("attention_fallback");
            };
            if (recoveredFallback || !Notification.isSupported()) { fallback(); return; }
            try {
              notification = new Notification({ title: notice.title, body: notice.body, silent: false });
              notification.on("click", onClick);
              notification.on("failed", fallback);
              notification.on("show", () => {
                if (!settled && !signal.aborted) {
                  settled = true;
                  resultChannel = "system_notification";
                  clearTimeout(timeout);
                  signal.removeEventListener("abort", abortPending);
                  resolve("system_notification");
                }
              });
              nativeNotificationLifetime.retain(notification);
              notification.show();
            } catch { fallback(); }
          }),
          openAssistant: () => { void launcherAssistantWindow?.open({ show: true }).then(() => flushAssistantMigrationFeedback?.()).catch(() => console.warn("ASSISTANT_WINDOW_FAILED")); },
          onError: reason => {
            if (reason !== "notification") {
              const failures = reminderTransportGate.transportFailure();
              console.warn(`ASSISTANT_REMINDER_TRANSPORT_FAILED failures=${failures} limit=${REMINDER_TRANSPORT_FAILURE_LIMIT}`);
              return;
            }
            console.warn("ASSISTANT_REMINDER_NOTIFICATION_FAILED");
            if (!shutdownApproved && !launcherAssistantStopping) void dialog.showMessageBox({
              type: "warning", title: "个人助理提醒暂不可用",
              message: "系统通知未能显示，已有事务和发送记录仍会保留。",
              buttons: ["确定"], noLink: true,
            }).catch(() => console.warn("ASSISTANT_REMINDER_WARNING_FAILED"));
          },
          onBlocked: showReminderBlockedNotice,
          onSuccess: () => {
            reminderTransportGate.transportSuccess();
            reminderBlockedNoticeShown = false;
          },
        });
        stopLauncherAssistantReminders = reminderPump;
        // The character can show starting/error state while native readiness
        // remains queued ahead of every authorization update.
        const show = !desktopCliArgs.hiddenPresentation || pendingAssistantOpen?.show === true;
        pendingAssistantOpen = null;
        void launcherAssistantWindow.open({ show }).then(() => { if (show) flushAssistantMigrationFeedback?.(); windowOpened(); }, startupFailed);
        return host;
      }).catch(error => {
        console.warn("ASSISTANT_START_FAILED");
        startupFailed(error);
      });
    });
    retryReminderHandoffs();
    if (linuxRoot && !desktopCliArgs.hiddenPresentation && process.env.VIBELUTION_LAUNCHER_OPEN_CONVERSATION === "1") {
      await requestOpenLauncherFromAssistant("conversation").catch(() => console.warn("ASSISTANT_LAUNCHER_UNAVAILABLE"));
    }
  })();
  return launcherAssistantStarting;
}

async function stopLauncherAssistant(): Promise<void> {
  if (launcherAssistantStopping) return launcherAssistantStopping;
  dismissAssistantStartupWait?.();
  launcherAssistantStartupAbort.abort();
  const stopping = (async () => {
    const stoppingDialog = new AbortController();
    const waitTimer = assistantMigrationPending ? setTimeout(() => {
      void dialog.showMessageBox({ type: "info", title: "正在退出个人助理",
        message: "正在安全停止迁移，请稍候。",
        detail: "退出会等待迁移进程及其输出完全结束。", buttons: ["继续等待"], noLink: true,
        signal: stoppingDialog.signal }).catch(() => console.warn("ASSISTANT_STOP_DIALOG_FAILED"));
    }, 1000) : null;
    try {
      // A dead initial-migration owner cannot be released before its original
      // operations are durably fenced against restart replay.
      if (initialMigrationReceiptFence) await initialMigrationReceiptFence;
      const stoppingReminders = stopLauncherAssistantReminders?.();
      const connection = launcherAssistantProjects;
      const stoppingProjects = connection
        ? (stoppingReminders ? stoppingReminders.then(() => connection.stop()) : connection.stop())
        : undefined;
      await launcherAssistantStarting?.catch(() => undefined);
      if (stoppingProjects) await stoppingProjects;
      else {
        await stopLauncherAssistantReminders?.();
        await launcherAssistantProjects?.stop();
      }
      // Orphan-shell guard: the registry stop above can miss this exact host
      // (its retirement raced an in-flight startup, or the connection's own
      // owner pointer was never bound). A shell that SURVIVES its stop with a
      // live/dead hybrid host refuses every later lifecycle command forever,
      // so the resident owner is stopped directly here. An approved shutdown
      // exits the process right after this — the Job-bound host dies with it —
      // so only a still-surviving shell owes itself this cleanup.
      if (!shutdownApproved) {
        try {
          const resident = launcherAssistantHost;
          if (resident && typeof resident.snapshot === "function" && resident.snapshot().state !== "stopped") {
            console.warn(`ASSISTANT_HOST_STOP_ORPHAN_FALLBACK state=${String(resident.snapshot().state)}`);
            await resident.stop();
          }
        } catch (error) {
          console.warn(`ASSISTANT_HOST_STOP_ORPHAN_FAILED ${error instanceof Error ? error.message : String(error)}`);
        }
        const residentAfterStop = launcherAssistantHost;
        if (residentAfterStop && typeof residentAfterStop.snapshot === "function"
          && residentAfterStop.snapshot().state !== "stopped") {
          // Surface the incompleteness instead of reporting a settled stop:
          // the failing caller keeps the exit honest, and the retained stop
          // promise resets so the cancelled-exit recovery can re-run this stop.
          throw new Error(`ASSISTANT_HOST_STOP_INCOMPLETE state=${String(residentAfterStop.snapshot().state)}`);
        }
      }
      stopLauncherAssistantReminders = null;
      assistantCodeReloadWatch?.stop();
      assistantCodeReloadWatch = null;
      launcherAssistantBrowser?.dispose();
      launcherAssistantBrowser = null;
      launcherAssistantExitReady = true;
    } finally {
      if (waitTimer) clearTimeout(waitTimer);
      stoppingDialog.abort();
    }
  })();
  launcherAssistantStopping = stopping;
  try { await stopping; }
  catch (error) {
    // A later explicit exit must be able to retry the retained owner cleanup.
    if (launcherAssistantStopping === stopping) launcherAssistantStopping = null;
    throw error;
  }
}

/** Cancelled-exit recovery. An approved exit that already stopped the resident
 * assistant seals its lifecycle admission and aborts its generation signal;
 * when that exit is then cancelled (a managed runtime stop failed inside the
 * budget) the shell survives but every assistant read would be refused with
 * ASSISTANT_LIFECYCLE_CLOSING forever: the retained lease release stays blocked
 * by the reopen() guard because the aborted signal still looks like a shutdown
 * owner. Once Main knows the exit is cancelled, it is the shell owner again:
 * hand the gates back, replace the aborted controller, and rebuild the whole
 * resident stack (fresh registry connection, host generation, float window,
 * reminder and event pumps) through the ordinary startup path. A completed
 * exit never reaches this — shutdown keeps owning its gates. */
function resumeLauncherAssistantAfterCancelledExit(): Promise<void> {
  if (shutdownApproved || !launcherAssistantPaths) return Promise.resolve();
  launcherAssistantResume ??= (async () => {
    // The exit deadline may have died while its assistant stop was still
    // settling; that stop must reach its final state before the host can be
    // judged (and recovered) as stopped.
    await launcherAssistantStopping?.catch(() => undefined);
    const host = launcherAssistantHost;
    if (!host) return;
    // A stop that failed mid-retirement leaves the host "failed": the shell
    // survives with a dead host whose sealed admission refuses every later
    // start. The retained owner cleanup resets its stop promise on failure,
    // so exactly one retry can still converge the host to "stopped" here.
    if (host.snapshot().state === "failed") {
      await stopLauncherAssistant().catch(() => undefined);
    }
    if (host.snapshot().state !== "stopped") {
      console.warn("ASSISTANT_CANCELLED_EXIT_RECOVERY skipped: resident host is not stopped");
      return;
    }
    console.warn("ASSISTANT_CANCELLED_EXIT_RECOVERY resuming resident assistant");
    host.resumeAfterCancelledExit();
    launcherAssistantStartupAbort = new AbortController();
    launcherAssistantWindow?.destroyFloat();
    launcherAssistantWindow = null;
    launcherAssistantExitReady = false;
    launcherAssistantStarting = null;
    // The producer fence for renderer admission reads this flag: a settled
    // stop promise from the cancelled exit must not keep the rebuilt stack
    // sealed (and would also short-circuit a later real stop).
    launcherAssistantStopping = null;
    await startLauncherAssistant(launcherAssistantPaths);
  })().catch(error => {
    console.warn(`ASSISTANT_CANCELLED_EXIT_RECOVERY_FAILED ${error instanceof Error ? error.message : String(error)}`);
  }).finally(() => { if (launcherAssistantResume) launcherAssistantResume = null; });
  return launcherAssistantResume;
}

async function exitDesktopShellProcess(): Promise<void> {
  await stopLauncherAssistant();
  await closeLauncherModelSettingsWorker();
  app.exit(0);
}

/** A freshly opened assistant must not hold quit hostage forever, but a start
 * that has not settled could still receive a live turn once its host surfaces:
 * wait this bounded window for the start promise before judging. */
const ASSISTANT_START_SETTLE_WAIT_MS = 5_000;
// Bound optional proof acquisition; a cancelled proof must release its fences
// before serial retirement can abort the same host generation.
const IDLE_ASSISTANT_SHUTDOWN_PROBE_MS = 500;

function residentAssistantStatus(state: "idle" | "active" | "unknown" | "unobservable"): ActiveWorkStatus {
  if (state === "idle") return { state, message: "" };
  if (state === "active") return { state, message: "个人助理仍有对话、排队消息或待确认操作。",
    count: 1, items: [{ kind: "launcher_assistant" }] };
  // "unobservable" is a pure observation failure and carries no active-work
  // claim; "unknown" is producer ambiguity and stays worded as a possible
  // live conversation so the fail-closed denial stays honest.
  return { state, message: state === "unobservable" ? "个人助理运行状态暂时无法观测。" : "个人助理仍有对话、排队消息或待确认操作。" };
}

async function residentAssistantActiveWork(): Promise<ActiveWorkStatus> {
  if (launcherAssistantStarting) {
    await Promise.race([
      launcherAssistantStarting.catch(() => undefined),
      new Promise<void>((resolve) => {
        const timer = setTimeout(resolve, ASSISTANT_START_SETTLE_WAIT_MS);
        timer.unref?.();
      })
    ]);
  }
  const host = launcherAssistantHost;
  if (host) return residentAssistantStatus(await host.lifecycleStatus());
  // A still-pending start keeps the producer-unknown: never let a local idle
  // scan pass a host that may surface with work. A settled start without a
  // host left nothing resident that could run a conversation turn.
  return residentAssistantStatus(launcherAssistantStarting ? "unknown" : "idle");
}

async function acquireResidentAssistantShutdownGuard(signal?: AbortSignal, waitForFailedRelease?: boolean): Promise<AssistantLifecycleLease> {
  signal?.throwIfAborted();
  if (launcherAssistantExitReady && (!launcherAssistantHost || launcherAssistantHost.snapshot().state === "stopped"))
    return { release: async () => undefined, commit: () => undefined };
  if (!launcherAssistantHost && !launcherAssistantStarting) return { release: async () => undefined, commit: () => undefined };
  if (!acquireResidentAssistantLifecycleLease) throw new Error("ASSISTANT_LIFECYCLE_UNAVAILABLE");
  return acquireResidentAssistantLifecycleLease(signal, waitForFailedRelease);
}

ipcMain.handle(IPC_CHANNELS.assistantThemeResult, (event,payload:unknown) => {
  if (shutdownApproved || !launcherAssistantWindow) return false;
  return launcherAssistantWindow.acceptThemeResult(event,payload);
});

ipcMain.handle(IPC_CHANNELS.browserInvoke, async (event, payload: unknown) => {
  if (shutdownApproved || !isTrustedLauncherControlFrame(event)) throw new Error("BROWSER_UNAVAILABLE");
  if (payload && typeof payload === "object" && Object.getOwnPropertyDescriptor(payload, "operation")?.value === "checkKaggle") {
    return checkKaggle(assistantBrowserOwner(), payload);
  }
  return invokeOperatorBrowser(assistantBrowserOwner(), payload);
});

ipcMain.handle(IPC_CHANNELS.assistantInvoke, async (event, payload: unknown) => {
  // Renderer polling must not recover a new host behind the owner being
  // retired. The abort remains sealed even if that retirement fails and retries.
  if (shutdownApproved || launcherAssistantStopping || launcherAssistantStartupAbort.signal.aborted)
    throw new Error("ASSISTANT_NOT_READY");
  const sender: unknown = event.sender;
  // Full-size surfaces — the registered workbench main and launcher control
  // windows (exact webContents identity) — land on the resident host directly,
  // so a closed pet float cannot strand them with ASSISTANT_NOT_READY. Their
  // geometry verbs stay float-bound and forward to the float when it exists.
  if (isLauncherControlSender(sender) || isWorkbenchMainSender(sender)) {
    const host = launcherAssistantHost;
    if (!host) throw new Error("ASSISTANT_NOT_READY");
    return await invokeAssistant(event, payload, {
      host,
      openLauncher: requestOpenLauncherFromAssistant,
      openLauncherConversation: () => requestOpenLauncherFromAssistant("conversation"),
      openLauncherProjects: () => requestOpenLauncherFromAssistant("projects"),
      openLauncherModelConnection: () => requestOpenLauncherFromAssistant("modelConnection"),
      isWorkbenchSender: isWorkbenchMainSender,
      isLauncherControlSender: candidate => candidate === sender && isTrustedLauncherControlFrame(event),
      hide: () => launcherAssistantWindow?.hideFloat(),
    });
  }
  if (!launcherAssistantWindow) throw new Error("ASSISTANT_NOT_READY");
  // The pet keeps its own URL-pinned sender check.
  return await launcherAssistantWindow.invoke(event, payload, isWorkbenchMainSender);
});

function createDesktopPathsForApp(): DesktopPaths {
  const launchSettings = desktopLaunchSettings();
  const workspaceRoot = desktopEnvironment().VIBELUTION_WORKSPACE_ROOT;
  if (!workspaceRoot) {
    const profileHint = [
      `Provide --workspace, VIBELUTION_WORKSPACE_ROOT, or ${DESKTOP_LAUNCH_PROFILE_FILE}.`,
      `Searched: ${launchSettings.searchedProfilePaths.join("; ") || "none"}.`,
      launchSettings.profileError ? `Profile warning: ${launchSettings.profileError}.` : ""
    ]
      .filter(Boolean)
      .join(" ");
    throw new Error(`VIBELUTION_WORKSPACE_ROOT is required until the first-run workspace picker exists. ${profileHint}`);
  }
  const paths = createDesktopPaths({
    importMetaUrl: import.meta.url,
    resourcesRoot: process.resourcesPath,
    userDataRoot: app.getPath("userData"),
    workspaceRoot
  });
  return paths;
}

function registerPackagedDeepLinks(paths: DesktopPaths): DeepLinkRegistrationResult {
  try {
    const catalog = readDesktopEntryCatalog(resolveDesktopEntryCatalogPath(paths));
    const plan = buildDeepLinkRegistrationPlan(catalog, {
      platform: process.platform,
      executablePath: process.execPath
    });
    return registerDeepLinkProtocolIfAllowed(plan, {
      app,
      env: desktopEnvironment(),
      platform: process.platform,
      smoke: desktopCliArgs.smoke
    });
  } catch {
    return skippedDeepLinkRegistration({ protocol: "vibelution" }, "catalog_unavailable");
  }
}

function desktopLaunchSettings(): DesktopLaunchSettings {
  if (projectControlPlaneLaunchSettings !== null) return projectControlPlaneLaunchSettings;
  if (cachedDesktopLaunchSettings !== null) {
    return cachedDesktopLaunchSettings;
  }
  cachedDesktopLaunchSettings = resolveDesktopLaunchSettings({
    env: process.env,
    cliArgs: desktopCliArgs,
    resourcesRoot: process.resourcesPath,
    userDataRoot: app.getPath("userData")
  });
  return cachedDesktopLaunchSettings;
}

function desktopEnvironment(): NodeJS.ProcessEnv {
  const baseEnv = {
    ...process.env,
    NODE_ENV: process.env.NODE_ENV || (app.isPackaged ? "production" : "development")
  };
  if (projectControlPlaneLaunchSettings !== null) {
    for (const key of Object.keys(baseEnv)) {
      if (["VIBELUTION_WORKSPACE_ROOT", "VIBELUTION_PYTHON_PATH", "PYTHON", "PYTHONPATH", "PYTHONHOME"].includes(key.toUpperCase())) delete (baseEnv as NodeJS.ProcessEnv)[key];
    }
  }
  return applyDesktopLaunchSettingsToEnvironment(applyDesktopCliToEnvironment(baseEnv, desktopCliArgs), desktopLaunchSettings());
}

function electronStageElapsedMs(startedAtMs: number): number {
  return Math.round(Math.max(0, performance.now() - startedAtMs) * 10) / 10;
}

function electronStartupElapsedMs(): number {
  return electronStageElapsedMs(ELECTRON_PROCESS_STARTED_AT_MS);
}

function electronStartupFields(
  fields: Record<string, string | number | boolean> = {}
): Record<string, string | number | boolean> {
  return {
    startupTraceId: ELECTRON_STARTUP_TRACE_ID,
    processElapsedMs: electronStartupElapsedMs(),
    ...fields
  };
}

function markWorkbenchOpenRequested(): number {
  workbenchOpenRequestedAtMs = performance.now();
  return workbenchOpenRequestedAtMs;
}

async function recordElectronStartupSummaryOnce(
  bootstrap: LauncherBootstrapResult | null,
  fields: Record<string, string | number | boolean>
): Promise<void> {
  if (electronStartupSummaryRecorded || bootstrap === null) {
    return;
  }
  electronStartupSummaryRecorded = true;
  await recordElectronSupervisorEvent(bootstrap, {
    eventCode: "electron.startup.summary",
    message: "Electron startup reached a terminal state.",
    fields: electronStartupFields(fields)
  });
}

function createWindowProvider(paths: DesktopPaths, bootstrap: LauncherBootstrapResult | null): ElectronWindowProvider {
  const desktopEnv = desktopEnvironment();
  workbenchNotificationServices = new WeakMap();
  const launcherDistRootInput = {
    resourcesRoot: paths.resourcesRoot,
    workspaceRoot: paths.workspaceRoot,
    packaged: app.isPackaged,
    env: desktopEnv
  };
  return new ElectronWindowProvider(
    paths,
    resolveLauncherWindowUrl(desktopEnv),
    resolveWorkbenchUrl(desktopEnv, bootstrap?.workbenchUrl),
    {
      createLauncherWindow,
      createWorkbenchWindow,
      launcherContentVersion: () => resolveLauncherDistRoot(launcherDistRootInput),
      listLauncherWindows: (launcherOrigin) =>
        BrowserWindow.getAllWindows().filter((window) => {
          try {
            return isLauncherControlSender(window.webContents) || launcherAppOriginFor(window.webContents.getURL()) === launcherOrigin;
          } catch {
            return false;
          }
        }),
      isLauncherControlWindow: window => isLauncherControlSender(window.webContents),
      listWorkbenchWindows: (workbenchOrigin) =>
        BrowserWindow.getAllWindows().filter((window) => {
          try {
            const url = window.webContents.getURL();
            return isLiveWorkbenchWindowUrl(url, workbenchOrigin);
          } catch {
            return false;
          }
        }),
      reportState: async (state) => {
        await reportManagedWindowState(paths, bootstrap, state);
        updateLauncherWindowTruth();
      },
      shouldInterceptLauncherClose: () => !shutdownApproved,
      onLauncherHidden: () => launcherAssistantWindow?.open({ show: true }),
      shouldInterceptWorkbenchClose: () => !shutdownApproved,
      shouldBlockWorkbenchOpen: () => {
        try { assertProjectOpen(paths.workspaceRoot); } catch { return true; }
        return workbenchFailedCloseHandling || isWorkbenchStartBlockedByClose(
        hasBackgroundWorkbenchRetirement(paths.workspaceRoot), mainWorkbenchCloseStore.currentTransaction(),
        pendingWorkbenchCloseAck !== null);
      },
      assertInstanceOpenAllowed: instanceId => {
        if (projectAdmission.hasSeals()) projectAdmission.assertOpen(instanceAdmissionRoot(instanceId));
      },
      shouldInterceptInstanceClose: () => !shutdownApproved,
      onWorkbenchCloseRequest: () =>
        requestTransactionalWorkbenchClose(paths, bootstrap).catch((error: unknown) =>
          handleTransactionalWorkbenchCloseFailure(paths, bootstrap, error)
        ),
      onWorkbenchClosed: () =>
        acknowledgeTransactionalWorkbenchClose(paths, bootstrap).catch((error: unknown) => {
          console.warn(error instanceof Error ? error.message : String(error));
        }),
      onWorkbenchOpenRequest: () => startOrFocusWorkbenchFromProductEntryOnShell(),
      openExternalUrl: (url) => shell.openExternal(url),
      onInstanceCloseRequest: async (instanceId) => {
        try {
          const result = await orchestrateBranchInstanceLifecycle("stop", {
            schemaVersion: 1,
            path: "branch-instances/window-close",
            init: {
              method: "POST",
              body: { instanceId }
            }
          });
          if (!result.accepted || result.code) {
            const detail = String(result.message || result.code || "隔离实例后端仍未确认关闭").trim();
            notifyDesktopTray("Vibelution", `隔离工作区未关闭，窗口已保留：${detail.slice(0, 260)}`, "warning");
          }
        } catch (error: unknown) {
          const detail = error instanceof Error ? error.message : String(error);
          notifyDesktopTray("Vibelution", `隔离工作区未关闭，窗口已保留：${detail.slice(0, 260)}`, "warning");
          console.warn(error instanceof Error ? error.message : String(error));
        }
      },
      onWorkbenchFocusAttentionClear: (sender) => {
        workbenchNotificationServices.get(sender)?.service.clearAttention();
      },
      onOsSessionEnd: (event, role) => {
        const recovery = desktopLifecycleCoordinator.recordSessionEnd();
        void recordElectronSupervisorEvent(bootstrap, {
          eventCode: "electron.lifecycle.os_session_end",
          message: "Electron received a Windows session-end lifecycle signal.",
          fields: {
            event,
            role,
            closeReason: recovery.closeReason,
            recoveryReason: recovery.recoveryReason
          }
        });
      }
    }
  );
}

function currentLauncherWindowTruth(): LauncherWindowTruth {
  const provider = windowProvider;
  const snapshot = provider?.snapshot();
  return {
    workbench: snapshot
      ? {
          open: snapshot.workbench.open === true,
          rendererProcessId: snapshot.workbench.rendererProcessId
        }
      : null,
    instances: provider ? provider.instanceWindowStates() : []
  };
}

function updateLauncherWindowTruth(): void {
  launcherStateStore.updateWindowTruth(currentLauncherWindowTruth());
}

const reconcileDeadlineScheduler = createReconcileDeadlineScheduler({
  onDue: () => {
    void reclaimExpiredIsolatedStops()
      .catch((error: unknown) => {
        console.warn(error instanceof Error ? error.message : String(error));
      })
      .finally(() => {
        void launcherStateStore.refresh("reconcile_deadline");
      });
  }
});

launcherStateStore.subscribe((snapshot) => {
  reconcileDeadlineScheduler.schedule(projectControlPlaneAutomaticLifecycle ? snapshot.nextReconcileAt : undefined);
  windowProvider?.sendToLauncher(IPC_CHANNELS.launcherStateChanged, snapshot);
});

const CONVERSATION_BADGE_GLYPHS: Readonly<Record<number, readonly string[]>> = {
  1: ["  #  ", " ##  ", "  #  ", "  #  ", "  #  ", "  #  ", "#####"],
  2: [" ### ", "#   #", "    #", "   # ", "  #  ", " #   ", "#####"],
  3: [" ### ", "#   #", "    #", " ### ", "    #", "#   #", " ### "],
  4: ["   # ", "  ## ", " # # ", "#  # ", "#####", "   # ", "   # "],
  5: ["#####", "#    ", "#    ", "#### ", "    #", "#   #", " ### "],
  6: [" ### ", "#   #", "#    ", "#### ", "#   #", "#   #", " ### "],
  7: ["#####", "    #", "   # ", "  #  ", " #   ", " #   ", " #   "],
  8: [" ### ", "#   #", "#   #", " ### ", "#   #", "#   #", " ### "],
  9: [" ### ", "#   #", "#   #", " ####", "    #", "#   #", " ### "]
};

function pngCrc32(data: Buffer): number {
  let crc = 0xffffffff;
  for (const byte of data) {
    crc ^= byte;
    for (let bit = 0; bit < 8; bit += 1) {
      crc = (crc >>> 1) ^ (0xedb88320 & -(crc & 1));
    }
  }
  return (crc ^ 0xffffffff) >>> 0;
}

function pngChunk(type: string, data: Buffer): Buffer {
  const typeBytes = Buffer.from(type, "ascii");
  const length = Buffer.alloc(4);
  length.writeUInt32BE(data.length, 0);
  const crc = Buffer.alloc(4);
  crc.writeUInt32BE(pngCrc32(Buffer.concat([typeBytes, data])), 0);
  return Buffer.concat([length, typeBytes, data, crc]);
}

function createConversationBadgePng(count: number): Buffer {
  const safeCount = Math.max(1, Math.min(9, Math.round(count)));
  const size = 32;
  const rgba = Buffer.alloc(size * size * 4);
  const radiusSquared = 15 * 15;

  for (let y = 0; y < size; y += 1) {
    for (let x = 0; x < size; x += 1) {
      const dx = x - 16;
      const dy = y - 16;
      if (dx * dx + dy * dy > radiusSquared) {
        continue;
      }
      const offset = (y * size + x) * 4;
      rgba[offset] = 0x1f;
      rgba[offset + 1] = 0x29;
      rgba[offset + 2] = 0x37;
      rgba[offset + 3] = 0xff;
    }
  }

  const glyph = CONVERSATION_BADGE_GLYPHS[safeCount];
  const scale = 3;
  const glyphWidth = glyph[0].length * scale;
  const glyphHeight = glyph.length * scale;
  const originX = Math.floor((size - glyphWidth) / 2);
  const originY = Math.floor((size - glyphHeight) / 2);
  for (let row = 0; row < glyph.length; row += 1) {
    for (let column = 0; column < glyph[row].length; column += 1) {
      if (glyph[row][column] !== "#") {
        continue;
      }
      for (let y = 0; y < scale; y += 1) {
        for (let x = 0; x < scale; x += 1) {
          const pixelX = originX + column * scale + x;
          const pixelY = originY + row * scale + y;
          const offset = (pixelY * size + pixelX) * 4;
          rgba[offset] = 0xff;
          rgba[offset + 1] = 0xff;
          rgba[offset + 2] = 0xff;
          rgba[offset + 3] = 0xff;
        }
      }
    }
  }

  const scanlines = Buffer.alloc(size * (size * 4 + 1));
  for (let y = 0; y < size; y += 1) {
    const rowOffset = y * (size * 4 + 1);
    rgba.copy(scanlines, rowOffset + 1, y * size * 4, (y + 1) * size * 4);
  }

  const header = Buffer.alloc(13);
  header.writeUInt32BE(size, 0);
  header.writeUInt32BE(size, 4);
  header[8] = 8;
  header[9] = 6;
  return Buffer.concat([
    Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    pngChunk("IHDR", header),
    pngChunk("IDAT", deflateSync(scanlines)),
    pngChunk("IEND", Buffer.alloc(0))
  ]);
}

function createConversationBadgeIcon(count: number) {
  return nativeImage.createFromBuffer(createConversationBadgePng(count));
}

function toRuntimeSceneFieldValue(value: unknown): string | number | boolean {
  if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") {
    return value;
  }
  if (value === null || value === undefined) {
    return "";
  }
  return String(value);
}

function normalizeRuntimeSceneFields(fields: Record<string, unknown>): Record<string, string | number | boolean> {
  return Object.fromEntries(
    Object.entries(fields).map(([key, value]) => [key, toRuntimeSceneFieldValue(value)])
  );
}

function failedConversationNotificationResult(
  payload: DesktopConversationCompletionNotification | null | undefined
): DesktopConversationNotificationResult {
  return {
    schemaVersion: 1,
    status: "failed",
    notificationKey: String(payload?.notificationKey || ""),
    unreadCount: 0,
    focused: false
  };
}

function resolveConversationNotificationService(event: IpcMainInvokeEvent): ConversationNotificationService | null {
  const target = windowProvider?.notificationTargetForSender(event.sender, event.senderFrame?.url ?? "");
  if (!target) return null;
  const origin = new URL(event.senderFrame!.url).origin;
  const existing = workbenchNotificationServices.get(event.sender);
  if (existing?.origin === origin && existing.target.isLive()) return existing.service;
  const service = createConversationNotificationService({
    windowProvider: target,
    notificationSupported: () => Notification.isSupported(),
    createNotification: ({ title, body, onClick, onShow, onFailed }) => {
      const notification = new Notification({ title, body, silent: false });
      notification.on("click", onClick);
      notification.on("show", onShow);
      notification.on("failed", onFailed);
      nativeNotificationLifetime.retain(notification);
      return notification;
    },
    createBadgeIcon: createConversationBadgeIcon,
    notificationOpenedChannel: IPC_CHANNELS.conversationNotificationOpened,
    recordEvent: async (event) => {
      await recordElectronSupervisorEvent(launcherBootstrap, {
        ...event,
        fields: normalizeRuntimeSceneFields(event.fields)
      });
    }
  });
  workbenchNotificationServices.set(event.sender, { origin, service, target });
  return service;
}

function resolveHumanAttentionNotificationService(): HumanAttentionNotificationService {
  if (humanAttentionNotificationService !== null) {
    return humanAttentionNotificationService;
  }
  humanAttentionNotificationService = createHumanAttentionNotificationService({
    // The bridge reads the current window provider lazily, so a rebuilt
    // provider never strands the service on a stale window set.
    windowBridge: {
      // The retired assistant-window card surface no longer takes in-window
      // deliveries; the OS-notification channel now owns every delivery.
      sendToAssistantWindow: () => false,
      isAssistantWindowVisible: () => false,
      sendToWorkbench: (channel, payload) =>
        windowProvider?.sendToWorkbench(channel, payload) === true,
      focusAssistantWindow: () =>
        launcherAssistantWindow ? launcherAssistantWindow.focus() : Promise.resolve(false),
      focusWorkbench: () => windowProvider?.focusWorkbench() ?? Promise.resolve(),
      setWorkbenchAttention: (attention) => windowProvider?.setWorkbenchAttention(attention)
    },
    notificationSupported: () => Notification.isSupported(),
    createNotification: ({ title, body, onClick }) => {
      const notification = new Notification({ title, body, silent: false });
      notification.on("click", onClick);
      nativeNotificationLifetime.retain(notification);
      return notification;
    },
    openedChannel: IPC_CHANNELS.humanAttentionOpened,
    recordEvent: async (event) => {
      await recordElectronSupervisorEvent(launcherBootstrap, {
        ...event,
        fields: normalizeRuntimeSceneFields(event.fields)
      });
    }
  });
  return humanAttentionNotificationService;
}

async function resolveInitialWorkbenchUrl(paths: DesktopPaths, signal?: AbortSignal): Promise<string> {
  // T9: Electron main is the Launcher control plane. The Python :8765 service
  // is no longer spawned; the workbench URL is resolved through a no-console
  // Python bridge (env → ports.json → config → default).
  const desktopEnv = desktopEnvironment();
  const pythonPath = String(desktopEnv.VIBELUTION_PYTHON_PATH || desktopEnv.PYTHON || "").trim();
  if (pythonPath) {
    try {
      return await resolveWorkbenchUrlFromBridge({
        workspaceRoot: paths.workspaceRoot,
        pythonPath,
        operatorConfigPath: String(desktopEnv.VIBELUTION_CONFIG_PATH || "").trim(),
        signal
      });
    } catch (error: unknown) {
      if (!signal?.aborted) console.warn(error instanceof Error ? error.message : String(error));
    }
  }
  return "";
}

async function bootstrapMainOwnedLauncher(
  paths: DesktopPaths,
  pendingWorkbenchUrl = resolveInitialWorkbenchUrl(paths)
): Promise<LauncherBootstrapResult | null> {
  const desktopEnv = desktopEnvironment();
  electronStartupStage = "control_plane_attach";
  const stageStartedAtMs = performance.now();
  const workbenchUrl = resolveWorkbenchUrl(desktopEnv, (await pendingWorkbenchUrl) || undefined);
  const bootstrapIdentity = `electron-${process.pid}-${Date.now().toString(36)}`;
  const result: LauncherBootstrapResult = {
    schemaVersion: 1,
    workspaceRoot: paths.workspaceRoot,
    operatorConfigPath: String(desktopEnv.VIBELUTION_CONFIG_PATH || "").trim(),
    workspaceId: "electron-main",
    launcherInstanceId: bootstrapIdentity,
    mode: "attached",
    launcherBackendPid: 0,
    launcherUrl: workbenchUrl,
    workbenchUrl,
    ready: true,
    protocolVersion: 1,
    minDesktopProtocolVersion: 1,
    maxDesktopProtocolVersion: 1,
    capabilities: [
      "desktop_actions.claim",
      "desktop_sessions.heartbeat",
      "runtime_scene.electron_event",
      "workbench_close.transaction.v1"
    ]
  };
  const event = {
    eventCode: "electron.startup.control_plane_attached",
    message: "Electron main is the Launcher control plane.",
    fields: electronStartupFields({
      stage: "control_plane_attach",
      stageDurationMs: electronStageElapsedMs(stageStartedAtMs),
      mode: "main_orchestrated",
      launcherBackendPid: 0
    })
  };
  return completeBootstrapWithoutWaitingForTelemetry(result, () => recordElectronSupervisorEvent(result, event));
}

function startDesktopActionLoop(
  paths: DesktopPaths,
  bootstrap: LauncherBootstrapResult | null,
  provider: ElectronWindowProvider
): void {
  if (bootstrap === null || desktopActionTimer !== null) {
    return;
  }

  const pollOnce = async () => {
    if (desktopActionPollRunning) {
      return;
    }
    desktopActionPollRunning = true;
    try {
      const context = await resolveDesktopActionLoopContext(bootstrap);
      const result = await runDesktopActionOnce({
        ...context,
        leaseSeconds: DESKTOP_ACTION_LEASE_SECONDS,
        waitMs: DESKTOP_ACTION_WAIT_MS,
        operations: {
          openOrFocusWorkbench: (payload) => openWorkbenchAtCurrentLauncherUrl(paths, bootstrap, provider, payload),
          focusWorkbench: () => provider.focusWorkbench(),
          closeWorkbench: (payload) => requestTransactionalWorkbenchClose(paths, bootstrap, payload),
          openOrFocusInstanceWorkbench: (payload) => openIsolatedInstanceWorkbench(provider, payload),
          closeInstanceWorkbench: (payload) =>
            provider.closeInstanceWorkbench(String(payload.instanceId || "").trim())
        }
      });
      if (result.claimed) {
        await recordElectronSupervisorEvent(bootstrap, {
          eventCode: "electron.desktop_action.claimed",
          message: "Desktop action claimed.",
          fields: { actionId: result.actionId, action: result.action, desktopSessionId: context.desktopSessionId }
        });
        await recordElectronSupervisorEvent(bootstrap, {
          eventCode: result.status === "acked" ? "electron.desktop_action.succeeded" : "electron.desktop_action.failed",
          message: `Desktop action ${result.status}.`,
          fields: { actionId: result.actionId, action: result.action, desktopSessionId: context.desktopSessionId }
        });
        if (result.action === "open_workbench" && result.status === "acked") {
          await recordElectronSupervisorEvent(bootstrap, {
            eventCode: "electron.workbench.window.opened",
            message: "Workbench window opened by Electron.",
            fields: { desktopSessionId: context.desktopSessionId }
          });
        }
      }
    } catch (error: unknown) {
      if (isRecoverableDesktopControlError(error)) {
        await recoverDesktopControlContext(paths, bootstrap, provider, "desktop_action");
      } else {
        console.warn(error instanceof Error ? error.message : String(error));
      }
    } finally {
      desktopActionPollRunning = false;
    }
  };

  void pollOnce();
  desktopActionTimer = setInterval(() => void pollOnce(), DESKTOP_ACTION_POLL_MS);
}

async function openIsolatedInstanceWorkbench(
  provider: ElectronWindowProvider,
  payload: Record<string, unknown> = {}
): Promise<ManagedWindowState> {
  const instanceId = typeof payload.instanceId === "string" ? payload.instanceId.trim() : "";
  return await withProjectAdmission(() => instanceAdmissionRoot(instanceId), () => openIsolatedInstanceWorkbenchImpl(provider, payload));
}

async function openIsolatedInstanceWorkbenchImpl(
  provider: ElectronWindowProvider,
  payload: Record<string, unknown> = {}
): Promise<ManagedWindowState> {
  const instanceId = typeof payload.instanceId === "string" ? payload.instanceId.trim() : "";
  const workbenchUrl = typeof payload.workbenchUrl === "string" ? payload.workbenchUrl.trim() : "";
  const windowTitle = typeof payload.windowTitle === "string" ? payload.windowTitle.trim() : "";
  if (!instanceId || !workbenchUrl) {
    throw new Error("instance workbench requires instanceId and workbenchUrl");
  }
  return provider.openOrFocusInstanceWorkbench({
    instanceId,
    url: workbenchUrl,
    title: windowTitle
  });
}

async function openWorkbenchAtCurrentLauncherUrl(
  paths: DesktopPaths,
  bootstrap: LauncherBootstrapResult,
  provider: ElectronWindowProvider,
  payload: Record<string, unknown> = {}
): Promise<ManagedWindowState> {
  return await withProjectAdmission(() => registeredAdmissionRoot(paths.workspaceRoot), ticket =>
    openWorkbenchAtCurrentLauncherUrlImpl(paths, bootstrap, provider, payload, ticket));
}

/** Launcher control-plane port, or 0 when the URL carries none. */
function launcherControlPort(launcherUrl: string): number {
  try {
    return Number(new URL(launcherUrl).port || 0);
  } catch {
    return 0;
  }
}

async function openWorkbenchAtCurrentLauncherUrlImpl(
  paths: DesktopPaths,
  bootstrap: LauncherBootstrapResult,
  provider: ElectronWindowProvider,
  payload: Record<string, unknown>,
  admission?: ProjectAdmissionTicket
): Promise<ManagedWindowState> {
  let workbenchUrl = "";
  const openCloseGeneration = workbenchCloseGeneration;
  const openController = new AbortController();
  workbenchOpenControllers.add(openController);
  const assertCurrentOpen = (): void => {
    admission?.check();
    if (openCloseGeneration !== workbenchCloseGeneration || workbenchFailedCloseHandling
        || isWorkbenchStartBlockedByClose(hasBackgroundWorkbenchRetirement(paths.workspaceRoot),
          mainWorkbenchCloseStore.currentTransaction(), pendingWorkbenchCloseAck !== null)) {
      throw new Error("Workbench open superseded by close");
    }
  };
  const previousWorkbenchUrl = currentWorkbenchUrl;
  electronStartupStage = "workbench_navigation";
  const stageStartedAtMs = markWorkbenchOpenRequested();
  try {
    assertCurrentOpen();
    // A desktop action belongs to the already registered Electron session. Running
    // bootstrap again here can rotate the local control token that this session
    // uses to acknowledge actions, report window state, and close atomically.
    const payloadUrl = typeof payload.workbenchUrl === "string" ? payload.workbenchUrl.trim() : "";
    workbenchUrl = resolveWorkbenchUrl(desktopEnvironment(), payloadUrl || bootstrap.workbenchUrl);
    // Fixed deep-link for the Launcher's model-connection recovery entry: only
    // the literal /config is accepted, so neither the renderer nor a desktop
    // action can aim the Workbench at any other path through this flow.
    if (payload.workbenchPath === "/config") {
      workbenchUrl = new URL("/config", workbenchUrl).toString();
    }
    currentWorkbenchUrl = workbenchUrl;
    // Opening a window never went through the isolated-start claim, so the
    // registry kept no row for this backend and a launcher `restart` had
    // nothing to find. Record the fact here; a failure must not block the
    // window that is already navigating.
    try {
      await registerWorkbenchInstance(instancesRegistryPath(), {
        projectRoot: paths.workspaceRoot,
        port: Number(new URL(workbenchUrl).port || 0),
        controlPort: launcherControlPort(bootstrap.launcherUrl),
        url: workbenchUrl
      });
    } catch (error: unknown) {
      console.warn("workbench instance registration failed", error);
    }
    // A stale resolution can still name port 8000 after the backend died
    // (2026-09-29: "open window" created a Workbench window against a dead
    // backend and the window flashed away with no explanation). Prove the
    // backend is actually serving before navigating; when it is down, bring
    // it back through the existing lifecycle start path with a bounded wait.
    try {
      await ensureWorkbenchBackendReady({
        workspaceRoot: paths.workspaceRoot,
        workbenchUrl,
        startLifecycle: async () => {
          assertCurrentOpen();
          const result = await orchestrateLauncherLifecycle("start", { schemaVersion: 1, path: "open-workbench" },
            "operator", openController.signal, undefined, false, () => openCloseGeneration === workbenchCloseGeneration);
          assertCurrentOpen();
          if (!result.accepted) throw new Error(result.message || result.code || "Workbench start was not accepted.");
          return result;
        }
      });
    } catch (gateError: unknown) {
      assertCurrentOpen();
      const gateDetail = gateError instanceof Error ? gateError.message : String(gateError);
      await provider.presentWorkbenchErrorStatus({
        origin: safeOrigin(workbenchUrl),
        detail: gateDetail,
        ...(payload.present === false ? { present: false } : {})
      });
      throw gateError instanceof Error ? gateError : new Error(gateDetail);
    }
    assertCurrentOpen();
    const state = payload.present === false
      ? await provider.openOrFocusWorkbench(workbenchUrl, { present: false, ...(payload.workbenchPath === "/config" ? { loadTarget: true } : {}) })
      : payload.workbenchPath === "/config"
        ? await provider.openOrFocusWorkbench(workbenchUrl, { loadTarget: true })
        : await provider.openOrFocusWorkbench(workbenchUrl);
    await recordElectronSupervisorEvent(bootstrap, {
      eventCode: "electron.workbench.navigation.ready",
      message: "Electron loaded the current Workbench URL before acknowledging the open action.",
      fields: {
        workspaceRoot: paths.workspaceRoot,
        workbenchOrigin: safeOrigin(workbenchUrl),
        windowId: state.windowId,
        rendererProcessId: state.rendererProcessId,
        ...electronStartupFields({
          stage: "workbench_navigation",
          stageDurationMs: electronStageElapsedMs(stageStartedAtMs)
        })
      }
    });
    return state;
  } catch (error: unknown) {
    if (currentWorkbenchUrl === workbenchUrl) {
      currentWorkbenchUrl = previousWorkbenchUrl;
    }
    const detail = error instanceof Error ? error.message : String(error);
    await recordElectronSupervisorEvent(bootstrap, {
      eventCode: "electron.workbench.navigation.failed",
      message: "Electron could not load the current Workbench URL; the desktop action remains retryable.",
      fields: {
        workspaceRoot: paths.workspaceRoot,
        workbenchOrigin: safeOrigin(workbenchUrl),
        error: detail.slice(0, 300),
        ...electronStartupFields({
          stage: "workbench_navigation",
          stageDurationMs: electronStageElapsedMs(stageStartedAtMs)
        })
      }
    });
    throw error;
  } finally {
    workbenchOpenControllers.delete(openController);
  }
}

/** Bounded attempts for the resident shell's own backend start. */
const RESIDENT_BACKEND_START_ATTEMPTS = 3;
const RESIDENT_BACKEND_RETRY_MS = 6_000;

/**
 * Keep the resident shell usable when the user never asked for a window.
 *
 * Every backend start used to hang off `openWorkbenchAtCurrentLauncherUrl`,
 * so a relaunch that lost `--open-workbench` (2026-11-09 forced close) brought
 * up the tray and the assistant window with nothing listening on the Workbench
 * port: the assistant waited forever and every Launcher read failed. The gate
 * is idempotent — it returns immediately when the backend is already serving —
 * and it never opens a window, so it only repairs the missing backend.
 */
async function ensureResidentWorkbenchBackendOnStartup(): Promise<void> {
  const bootstrap = launcherBootstrap;
  if (bootstrap === null) return;
  const paths = createDesktopPathsForApp();
  let workbenchUrl = "";
  try {
    workbenchUrl = resolveWorkbenchUrl(desktopEnvironment(), bootstrap.workbenchUrl);
  } catch (error: unknown) {
    void recordElectronSupervisorEvent(bootstrap, {
      eventCode: "electron.resident_backend.unresolved",
      message: "Resident shell backend was not started because no Workbench URL is resolvable.",
      fields: {
        workspaceRoot: paths.workspaceRoot,
        error: (error instanceof Error ? error.message : String(error)).slice(0, 300)
      }
    });
    return;
  }
  for (let attempt = 1; attempt <= RESIDENT_BACKEND_START_ATTEMPTS; attempt += 1) {
    if (shutdownApproved) return;
    try {
      const gate = await ensureWorkbenchBackendReady({
        workspaceRoot: paths.workspaceRoot,
        workbenchUrl,
        startLifecycle: async () => {
          const started = await orchestrateLauncherLifecycle("start",
            { schemaVersion: 1, path: "resident-backend" }, "operator");
          if (!started.accepted) {
            throw new Error(started.message || started.code || "Workbench start was not accepted.");
          }
          return started;
        }
      });
      void recordElectronSupervisorEvent(bootstrap, {
        eventCode: "electron.resident_backend.ready",
        message: "Resident shell backend is serving without an explicit workbench open.",
        fields: { workspaceRoot: paths.workspaceRoot, started: gate.started, attempts: attempt }
      });
      return;
    } catch (error: unknown) {
      const detail = error instanceof Error ? error.message : String(error);
      if (attempt >= RESIDENT_BACKEND_START_ATTEMPTS) {
        void recordElectronSupervisorEvent(bootstrap, {
          eventCode: "electron.resident_backend.failed",
          message: "Resident shell backend could not be started; the assistant stays unavailable.",
          fields: { workspaceRoot: paths.workspaceRoot, attempts: attempt, error: detail.slice(0, 300) }
        });
        return;
      }
      console.warn(`Resident backend start attempt ${attempt} failed: ${detail.slice(0, 300)}`);
      await new Promise<void>((resolve) => setTimeout(resolve, RESIDENT_BACKEND_RETRY_MS));
    }
  }
}

async function reportManagedWindowState(
  paths: DesktopPaths,
  bootstrap: LauncherBootstrapResult | null,
  state: ManagedWindowState
): Promise<void> {
  try {
    await persistManagedWindowState(paths, bootstrap, state);
  } catch (error: unknown) {
    console.warn(error instanceof Error ? error.message : String(error));
  }
}

async function persistManagedWindowState(
  paths: DesktopPaths,
  bootstrap: LauncherBootstrapResult | null,
  state: ManagedWindowState
): Promise<void> {
  if (bootstrap === null || !desktopSessionMutations.accepts("window")) {
    return;
  }
  const managedRole: "launcher" | "workbench" = state.role;
  await desktopSessionMutations.enqueue("window", async () => {
    const desktopSessionId = currentDesktopSessionId(bootstrap);
    if (!desktopSessionRegistered) {
      electronStartupStage = "desktop_session_registration";
      const stageStartedAtMs = performance.now();
      const registration = inProcessDesktopSessionStore.register({
        desktopSessionId,
        capabilities: desktopSessionCapabilities(bootstrap)
      });
      desktopSessionRevision = registration.revision;
      desktopSessionRegistered = true;
      void desktopSessionMirror.register(async () => registerDesktopSession({
        ...(await resolveDesktopActionLoopContext(bootstrap)),
        workspaceRoot: paths.workspaceRoot,
        capabilities: desktopSessionCapabilities(bootstrap)
      })).catch(() => undefined);
      startDesktopSessionHeartbeatIfNeeded(paths, bootstrap);
      const registrationEvent = {
        eventCode: "electron.startup.desktop_session_registered",
        message: "Electron registered its in-process desktop session.",
        fields: electronStartupFields({
          stage: "desktop_session_registration",
          stageDurationMs: electronStageElapsedMs(stageStartedAtMs),
          desktopSessionId
        })
      };
      scheduleTelemetryWithoutWaiting(() => recordElectronSupervisorEvent(bootstrap, registrationEvent));
    }
    const result = inProcessDesktopSessionStore.reportWindow({
      desktopSessionId,
      role: managedRole,
      revision: desktopSessionRevision,
      state
    });
    desktopSessionRevision = result.revision;
    void desktopSessionMirror.mutate("window", async (mirrorRevision) => reportDesktopWindowState({
      ...(await resolveDesktopActionLoopContext(bootstrap)),
      role: managedRole,
      revision: mirrorRevision,
      state
    })).catch(() => undefined);
    if (state.role === "workbench" && state.open && !electronStartupSummaryRecorded) {
      electronStartupStage = "workbench_window_ready";
      const stageStartedAtMs = workbenchOpenRequestedAtMs ?? ELECTRON_PROCESS_STARTED_AT_MS;
      const readyEvent = {
        eventCode: "electron.startup.workbench_window_ready",
        message: "Electron reported the Workbench window ready.",
        fields: electronStartupFields({
          stage: "workbench_window_ready",
          stageDurationMs: electronStageElapsedMs(stageStartedAtMs),
          desktopSessionId,
          windowId: state.windowId,
          rendererProcessId: state.rendererProcessId
        })
      };
      scheduleTelemetryWithoutWaiting(async () => {
        await recordElectronSupervisorEvent(bootstrap, readyEvent);
        await recordElectronStartupSummaryOnce(bootstrap, {
          outcome: "succeeded",
          failureStage: "",
          desktopSessionRegistered: true,
          workbenchOpen: true
        });
      });
    }
  });
}

function desktopSessionHeartbeatSupported(
  bootstrap: LauncherBootstrapResult | null
): bootstrap is LauncherBootstrapResult {
  return bootstrap !== null && bootstrap.capabilities.includes(DESKTOP_SESSIONS_HEARTBEAT_CAPABILITY);
}

function startDesktopSessionHeartbeatIfNeeded(paths: DesktopPaths, bootstrap: LauncherBootstrapResult | null): void {
  if (bootstrap === null || desktopSessionHeartbeatTimer !== null || !desktopSessionRegistered) {
    return;
  }
  if (!desktopSessionHeartbeatSupported(bootstrap)) {
    return;
  }
  const heartbeatOnce = async () => {
    if (desktopSessionHeartbeatRunning) {
      return;
    }
    const currentBootstrap = launcherBootstrap;
    if (!desktopSessionRegistered || !desktopSessionHeartbeatSupported(currentBootstrap)) {
      stopDesktopSessionHeartbeat();
      return;
    }
    if (!desktopSessionMutations.accepts("heartbeat")) {
      stopDesktopSessionHeartbeat();
      return;
    }
    desktopSessionHeartbeatRunning = true;
    try {
      await desktopSessionMutations.enqueue("heartbeat", async () => {
        const result = inProcessDesktopSessionStore.heartbeat({
          desktopSessionId: currentDesktopSessionId(currentBootstrap),
          revision: desktopSessionRevision
        });
        desktopSessionRevision = result.revision;
        await desktopSessionMirror.mutate("heartbeat", async (mirrorRevision) => heartbeatDesktopSession({
          ...(await resolveDesktopActionLoopContext(currentBootstrap)),
          revision: mirrorRevision
        }));
      });
    } catch (error: unknown) {
      if (isRecoverableDesktopControlError(error) && windowProvider !== null) {
        try {
          await recoverDesktopControlContext(paths, currentBootstrap, windowProvider, "desktop_session_heartbeat");
        } catch (recoveryError: unknown) {
          const detail = recoveryError instanceof Error ? recoveryError.message : String(recoveryError);
          await recordElectronSupervisorEvent(currentBootstrap, {
            eventCode: "electron.desktop_session.heartbeat_recovery_failed",
            message: "Desktop session heartbeat control-context recovery failed; the next heartbeat will retry.",
            fields: {
              desktopSessionId: currentDesktopSessionId(currentBootstrap),
              stage: "desktop_session_heartbeat_recovery",
              error: detail.slice(0, 300)
            }
          });
          console.warn(detail);
        }
      } else {
        console.warn(error instanceof Error ? error.message : String(error));
      }
    } finally {
      desktopSessionHeartbeatRunning = false;
    }
  };
  desktopSessionHeartbeatTimer = setInterval(() => {
    void heartbeatOnce().catch((error: unknown) => {
      const detail = error instanceof Error ? error.message : String(error);
      console.warn(`desktop session heartbeat failed: ${detail}`);
      void recordElectronSupervisorEvent(launcherBootstrap, {
        eventCode: "electron.desktop_session.heartbeat_failed",
        message: "Desktop session heartbeat failed outside the controlled recovery path; the next heartbeat will retry.",
        fields: {
          stage: "desktop_session_heartbeat",
          error: detail.slice(0, 300)
        }
      });
    });
  }, DESKTOP_SESSION_HEARTBEAT_MS);
}

function stopDesktopSessionHeartbeat(): void {
  if (desktopSessionHeartbeatTimer !== null) {
    clearInterval(desktopSessionHeartbeatTimer);
    desktopSessionHeartbeatTimer = null;
  }
  desktopSessionHeartbeatRunning = false;
}

function currentDesktopControlOrigin(bootstrap: LauncherBootstrapResult, desktopEnv = desktopEnvironment()): string {
  // A verified lifecycle URL supersedes the process's initial bootstrap/env
  // hint after port relocation. Retained bridge callbacks may hold that old hint.
  return resolveWorkbenchUrl(
    currentWorkbenchUrl ? { ...desktopEnv, VIBELUTION_WORKBENCH_URL: currentWorkbenchUrl } : desktopEnv,
    launcherBootstrap?.workbenchUrl || bootstrap.workbenchUrl
  );
}

async function resolveDesktopActionLoopContext(
  bootstrap: LauncherBootstrapResult,
  options: { forceControlTokenRefresh?: boolean; signal?: AbortSignal } = {}
): Promise<DesktopActionLoopContext> {
  const desktopEnv = desktopEnvironment();
  const launcherOrigin = currentDesktopControlOrigin(bootstrap, desktopEnv);
  const workspaceRoot = createDesktopPathsForApp().workspaceRoot;
  if (backendControlTokenOwner === null || !backendControlTokenOwner.isForScope(workspaceRoot, launcherOrigin)) {
    backendControlTokenOwner = new BackendControlTokenOwner({
      workspaceRoot,
      launcherOrigin,
      readBackendIdentity: () => {
        const state = readLauncherStateFile(launcherStatePath(workspaceRoot));
        return { pid: Number(state.backendPid || 0), createTime: Number(state.backendCreateTime || 0) };
      },
      fetchControlToken: () => fetchLauncherControlToken({ launcherOrigin })
    });
  }
  const owner = backendControlTokenOwner;
  const controlToken = await owner.resolve({ forceRefresh: options.forceControlTokenRefresh, signal: options.signal });
  options.signal?.throwIfAborted();
  if (backendControlTokenOwner !== owner || !owner.isForScope(createDesktopPathsForApp().workspaceRoot, currentDesktopControlOrigin(bootstrap))) {
    throw new Error("Desktop control context scope changed during refresh.");
  }
  desktopActionContext = {
    launcherOrigin,
    controlToken,
    desktopSessionId: currentDesktopSessionId(bootstrap, desktopEnv)
  };
  return desktopActionContext;
}

function desktopControlContextForLocalClose(bootstrap: LauncherBootstrapResult): DesktopActionLoopContext {
  // Closing the old backend and writing local receipts must not wait for a
  // token endpoint that is already offline. Never use this snapshot for new work.
  if (desktopActionContext !== null) return desktopActionContext;
  const desktopEnv = desktopEnvironment();
  return {
    launcherOrigin: currentDesktopControlOrigin(bootstrap, desktopEnv),
    controlToken: String(desktopEnv.VIBELUTION_WEB_CONTROL_TOKEN || "").trim(),
    desktopSessionId: currentDesktopSessionId(bootstrap, desktopEnv)
  };
}

async function resolveRuntimeSceneBridge(bootstrap: LauncherBootstrapResult): Promise<RuntimeSceneBridge> {
  if (runtimeSceneBridge !== null) {
    return runtimeSceneBridge;
  }
  if (runtimeSceneBridgeOpening !== null) return runtimeSceneBridgeOpening;
  // Publish the construction owner before awaiting credentials. A cold offline
  // failure still reaches the caller's durable local fallback; concurrent first
  // records cannot construct different queues after that shared lookup settles.
  let opening!: Promise<RuntimeSceneBridge>;
  opening = Promise.resolve().then(async () => {
    const context = await resolveDesktopActionLoopContext(bootstrap);
    runtimeSceneBridge = new RuntimeSceneBridge({
      launcherOrigin: context.launcherOrigin,
      controlToken: context.controlToken,
      maxBufferedEvents: RUNTIME_SCENE_MAX_BUFFERED_EVENTS,
      resolveControlContext: () => resolveDesktopActionLoopContext(bootstrap),
      refreshControlToken: async () => (await resolveDesktopActionLoopContext(bootstrap, { forceControlTokenRefresh: true })).controlToken
    });
    return runtimeSceneBridge;
  }).finally(() => {
    if (runtimeSceneBridgeOpening === opening) runtimeSceneBridgeOpening = null;
  });
  runtimeSceneBridgeOpening = opening;
  return await opening;
}

async function recordElectronSupervisorEvent(
  bootstrap: LauncherBootstrapResult | null,
  event: RuntimeSceneElectronEvent
): Promise<void> {
  if (bootstrap === null) {
    recordSupervisorEventFallbackLocally(event);
    return;
  }
  try {
    const bridge = await resolveRuntimeSceneBridge(bootstrap);
    await bridge.record(event);
  } catch (error: unknown) {
    recordSupervisorEventFallbackLocally(event, error);
    console.warn(error instanceof Error ? error.message : String(error));
  }
}

let supervisorEventFallbackWorkspaceRoot: string | null | undefined;

function recordSupervisorEventFallbackLocally(
  event: RuntimeSceneElectronEvent,
  error?: unknown
): void {
  if (supervisorEventFallbackWorkspaceRoot === undefined) {
    try {
      supervisorEventFallbackWorkspaceRoot = createDesktopPathsForApp().workspaceRoot;
    } catch {
      supervisorEventFallbackWorkspaceRoot = null;
    }
  }
  const workspaceRoot = supervisorEventFallbackWorkspaceRoot;
  if (workspaceRoot === null) {
    console.warn(`supervisor event ${event.eventCode} lost: no workspace root for local fallback`);
    return;
  }
  const recorded = appendSupervisorEventFallback(workspaceRoot, {
    eventCode: event.eventCode,
    message: event.message,
    fields: {
      ...event.fields,
      ...(error === undefined ? {} : { fallbackReason: error instanceof Error ? error.message : String(error) })
    }
  });
  if (!recorded) {
    console.warn(`supervisor event ${event.eventCode} lost: local fallback write failed`);
  }
}

function focusExistingDesktopShell(): void {
  if (windowProvider === null) {
    void launcherAssistantWindow?.open().catch(() => console.warn("ASSISTANT_WINDOW_FAILED"));
    return;
  }
  void windowProvider?.openLauncher().catch((error: unknown) => {
    console.warn(error instanceof Error ? error.message : String(error));
  });
}

async function handlePublicDeepLinkUrl(rawUrl: string, source: PublicDeepLinkSource): Promise<void> {
  if (windowProvider === null && !residentDeepLinksReady) {
    pendingPublicDeepLinks.push({ rawUrl, source });
    return;
  }

  try {
    const link = parsePublicVibelutionDeepLink(rawUrl);
    if (link.kind === "focus_launcher") {
      if (windowProvider) await windowProvider.openLauncher();
      else await requestOpenLauncherFromAssistant();
    }
    await recordElectronSupervisorEvent(launcherBootstrap, {
      eventCode: "electron.deep_link.accepted",
      message: "Electron public deep link accepted.",
      fields: { source, action: link.kind }
    });
  } catch (error: unknown) {
    if (windowProvider) await windowProvider.openLauncher();
    else await requestOpenLauncherFromAssistant();
    await recordElectronSupervisorEvent(launcherBootstrap, {
      eventCode: "electron.deep_link.rejected",
      message: "Electron public deep link rejected.",
      fields: {
        source,
        reason: error instanceof Error ? error.message : String(error)
      }
    });
  }
}

async function flushPendingPublicDeepLinks(): Promise<void> {
  const pending = pendingPublicDeepLinks.splice(0);
  for (const item of pending) {
    await handlePublicDeepLinkUrl(item.rawUrl, item.source);
  }
}

async function completeAssistantOnlyStartup(startup: Promise<void>, argv: readonly string[]): Promise<void> {
  await startup;
  await restoreLastProject();
  residentDeepLinksReady = true;
  const rawUrl = findVibelutionDeepLinkArg(argv);
  if (rawUrl) await handlePublicDeepLinkUrl(rawUrl, "startup");
  await flushPendingPublicDeepLinks();
}

function currentDesktopSessionId(
  bootstrap: LauncherBootstrapResult | null,
  desktopEnv: NodeJS.ProcessEnv = desktopEnvironment()
): string {
  const envDesktopSessionId = String(desktopEnv.VIBELUTION_DESKTOP_SESSION_ID || "").trim();
  if (envDesktopSessionId) {
    return envDesktopSessionId;
  }
  if (desktopActionContext?.desktopSessionId) {
    return desktopActionContext.desktopSessionId;
  }
  if (bootstrap === null) {
    return "";
  }
  const bootstrapId = String(bootstrap.launcherInstanceId || bootstrap.workspaceId || process.pid).trim();
  return `electron-${bootstrapId}-${DESKTOP_SESSION_GENERATION}`;
}

function desktopSessionCapabilities(bootstrap: LauncherBootstrapResult): string[] {
  return Array.from(new Set([...bootstrap.capabilities, WORKBENCH_CLOSE_TRANSACTION_CAPABILITY])).sort();
}

async function requestTransactionalWorkbenchClose(
  paths: DesktopPaths,
  bootstrap: LauncherBootstrapResult | null,
  _desktopActionPayload: Record<string, unknown> = {}
): Promise<void> {
  const provider = windowProvider;
  if (provider === null || bootstrap === null) {
    throw new Error("Electron Workbench close transaction requires an active Launcher bootstrap.");
  }
  workbenchCloseGeneration += 1;
  for (const controller of workbenchOpenControllers) controller.abort();
  const requestedAtMs = performance.now();
  const requestedAt = Date.now();
  const retireFrontendBuilds = captureFrontendBuildRetirement(paths.workspaceRoot);
  const fastCloseTiming = process.platform === "win32"
    ? { deadlineAt: requestedAt + WORKBENCH_CLOSE_BACKEND_WAIT_MS, forceAt: requestedAt + WORKBENCH_CLOSE_FORCE_AFTER_MS,
      background: { retireFrontendBuilds } }
    : undefined;
  await desktopLifecycleCoordinator.request("workbench_window_close", async () => {
    const projectionEpoch = launcherStateStore.beginMainLifecycle("force-stop");
    const preparationStartedAtMs = performance.now();
    const queuedMs = Math.max(0, Math.round(preparationStartedAtMs - requestedAtMs));
    const desktopSessionId = currentDesktopSessionId(bootstrap, desktopEnvironment());
    // Explicit project close interrupts work and attempts saving immediately.
    // A status probe is advisory and must never consume the close budget.
    const activeWorkState: ActiveWorkProbeState = "unknown";
    const activeWorkProbeMs = 0;
    let transaction = mainWorkbenchCloseStore.submit({
      mode: "force",
      requestId: randomUUID(),
      reason: "workbench_window_close",
      activeWorkState
    });
    pendingWorkbenchCloseAck = {
      closeId: transaction.closeId,
      desktopSessionId,
      requestedAtMs,
      ...(fastCloseTiming?.background ? { projectionEpoch } : {})
    };
    if (fastCloseTiming?.background) {
      // Admission persists stopping and captures exact resources. The window
      // ACK is independent of their eventual, strictly verified retirement.
      const admissionDeadline = createDesktopShellExitDeadline(Math.max(1, fastCloseTiming.deadlineAt - Date.now()));
      let admissionNeedsRetry = false;
      try {
        await withDesktopShellExitTimeout((signal) => stopWorkbenchBackend(paths, bootstrap, transaction, signal, fastCloseTiming),
          admissionDeadline, "workbench close admission");
      } catch (error: unknown) {
        if (!isWorkbenchCloseControlFetchFailure(error)) {
          mainWorkbenchCloseStore.fail(transaction.closeId, "backend_stop_admission_failed",
            error instanceof Error ? error.message : String(error));
          // No window close was authorized yet. A native window close request
          // will enter the failure handler; an action with no window must not
          // leave a phantom acknowledgement that blocks every future start.
          workbenchFailedCloseHandling = provider.isWorkbenchCloseInFlight();
          if (!workbenchFailedCloseHandling && pendingWorkbenchCloseAck?.closeId === transaction.closeId) {
            pendingWorkbenchCloseAck = null;
          }
          throw error;
        }
        // A timeout does not prove that the stop was admitted. Keep the same
        // transaction pending and retry after closing the window; never claim
        // closure from the missing acknowledgement.
        admissionNeedsRetry = true;
      } finally {
        admissionDeadline.dispose();
      }
      if (!launcherStateStore.markMainRetirementPending(projectionEpoch)) {
        mainWorkbenchCloseStore.fail(transaction.closeId, "lifecycle_intent_superseded", "A newer lifecycle superseded this close.");
        if (pendingWorkbenchCloseAck?.closeId === transaction.closeId) pendingWorkbenchCloseAck = null;
        return;
      }
      transaction = mainWorkbenchCloseStore.authorizeWindowBeforeBackendStopped(transaction.closeId);
      const ownedStop = (async (): Promise<void> => {
        let admissionPendingReported = false;
        while (admissionNeedsRetry && launcherStateStore.isMainLifecycleCurrent(projectionEpoch)) {
          await new Promise<void>((resolve) => setTimeout(resolve, 250));
          if (!launcherStateStore.isMainLifecycleCurrent(projectionEpoch)) break;
          // The original timed-out request may have admitted the exact owned
          // retirement after its caller stopped waiting. Join it rather than
          // starting a second stop that could supersede its generation.
          if (getBackgroundWorkbenchRetirement(paths.workspaceRoot)?.status === "pending") {
            admissionNeedsRetry = false;
            break;
          }
          const retryStarted = Date.now();
          const retryDeadline = createDesktopShellExitDeadline(WORKBENCH_CLOSE_BACKEND_WAIT_MS);
          try {
            await withDesktopShellExitTimeout((signal) => stopWorkbenchBackend(paths, bootstrap, transaction, signal, {
              deadlineAt: retryStarted + WORKBENCH_CLOSE_BACKEND_WAIT_MS,
              forceAt: retryStarted + WORKBENCH_CLOSE_FORCE_AFTER_MS,
              background: { retireFrontendBuilds }
            }, () => launcherStateStore.isMainLifecycleCurrent(projectionEpoch)), retryDeadline, "background close admission");
            admissionNeedsRetry = false;
          } catch (error: unknown) {
            if (getBackgroundWorkbenchRetirement(paths.workspaceRoot)?.status === "pending") {
              admissionNeedsRetry = false;
            } else if (!isWorkbenchCloseControlFetchFailure(error)) {
              launcherStateStore.releaseMainRetirementPending(projectionEpoch);
              const failed = mainWorkbenchCloseStore.fail(transaction.closeId, "backend_stop_admission_failed",
                error instanceof Error ? error.message : String(error));
              if (failed.windowAcknowledged && pendingWorkbenchCloseAck?.closeId === transaction.closeId) {
                await acknowledgeTransactionalWorkbenchClose(paths, bootstrap);
              }
              notifyDesktopTray("Vibelution", "后台回收未完成；请查看 Launcher 状态后重试。", "warning");
              return;
            } else if (!admissionPendingReported) {
              admissionPendingReported = true;
              recordSupervisorEventFallbackLocally({ eventCode: "electron.workbench_close.background_admission_pending",
                message: "Workbench closed; backend retirement admission remains unconfirmed.",
                fields: { closeId: transaction.closeId, detail: String(error instanceof Error ? error.message : error).slice(0, 300) } });
            }
          } finally {
            retryDeadline.dispose();
          }
        }
        if (!launcherStateStore.isMainLifecycleCurrent(projectionEpoch)) {
          launcherStateStore.releaseMainRetirementPending(projectionEpoch);
          mainWorkbenchCloseStore.fail(transaction.closeId, "lifecycle_intent_superseded", "A newer lifecycle superseded this close.");
          if (pendingWorkbenchCloseAck?.closeId === transaction.closeId) pendingWorkbenchCloseAck = null;
          return;
        }
        const owner = getBackgroundWorkbenchRetirement(paths.workspaceRoot);
        if (owner && await owner.completion !== "closed") {
          launcherStateStore.releaseMainRetirementPending(projectionEpoch);
          mainWorkbenchCloseStore.fail(transaction.closeId, "lifecycle_intent_superseded", "Background retirement was superseded.");
          if (pendingWorkbenchCloseAck?.closeId === transaction.closeId) pendingWorkbenchCloseAck = null;
          return;
        }
        if (!owner) {
          let buildsRetired = false;
          let buildFlight: Promise<boolean> | null = null;
          const retireCapturedBuilds = (): Promise<boolean> => {
            if (buildsRetired) return Promise.resolve(true);
            if (buildFlight) return buildFlight;
            const pending = Promise.resolve().then(retireFrontendBuilds).then((confirmed) => {
              if (confirmed) buildsRetired = true;
              return confirmed;
            });
            buildFlight = pending;
            const releaseFlight = (): void => { if (buildFlight === pending) buildFlight = null; };
            void pending.then(releaseFlight, releaseFlight);
            return pending;
          };
          while (launcherStateStore.isMainLifecycleCurrent(projectionEpoch)) {
            const readDeadline = createDesktopShellExitDeadline(1000);
            let settled = false;
            try {
              const results = await withDesktopShellExitTimeout((signal) => Promise.all([waitForWorkbenchBackendSettledForWindowClose({
                readStatus: async () => readRuntimeManagerLauncherStatusSummary(paths.workspaceRoot), timeoutMs: 1000, signal
              }), retireCapturedBuilds()]), readDeadline, "background close readback");
              settled = results[0];
            } catch {
              // Unknown or timed-out observations retain stopping and retry.
            } finally {
              readDeadline.dispose();
            }
            if (settled && buildsRetired) break;
            await new Promise<void>((resolve) => setTimeout(resolve, 250));
          }
        }
        if (!launcherStateStore.isMainLifecycleCurrent(projectionEpoch)) {
          mainWorkbenchCloseStore.fail(transaction.closeId, "lifecycle_intent_superseded", "A newer lifecycle superseded the background close.");
          if (pendingWorkbenchCloseAck?.closeId === transaction.closeId) pendingWorkbenchCloseAck = null;
          return;
        }
        const completed = mainWorkbenchCloseStore.backendStopped(transaction.closeId);
        if (completed.phase === "succeeded") await acknowledgeTransactionalWorkbenchClose(paths, bootstrap);
      })();
      workbenchCloseBackendStopInFlight = ownedStop;
      void ownedStop.catch((error: unknown) => {
        recordSupervisorEventFallbackLocally({ eventCode: "electron.workbench_close.background_pending",
          message: "Workbench window closed; background retirement still requires reconciliation.",
          fields: { closeId: transaction.closeId, detail: String(error instanceof Error ? error.message : error).slice(0, 300) } });
      }).finally(() => {
        if (workbenchCloseBackendStopInFlight === ownedStop) workbenchCloseBackendStopInFlight = null;
      });
      const windowState = await provider.approveWorkbenchCloseOnce({ deadlineAt: requestedAt + WORKBENCH_CLOSE_TOTAL_WAIT_MS });
      if (windowState?.open === true) {
        notifyDesktopTray("Vibelution", "工作台窗口未能关闭，后台仍在处理；完成后可重试。", "warning");
        // Do not release the start gate while the captured backend is still
        // being retired. Once it settles, surface the failed window close and
        // allow a fresh explicit retry without claiming window acknowledgement.
        void ownedStop.then(() => {
          const current = mainWorkbenchCloseStore.get(transaction.closeId);
          if (current?.phase === "failed" && pendingWorkbenchCloseAck?.closeId === transaction.closeId) {
            pendingWorkbenchCloseAck = null;
          }
          if (current && current.phase !== "succeeded" && current.phase !== "failed"
              && launcherStateStore.isMainLifecycleCurrent(projectionEpoch)) {
            mainWorkbenchCloseStore.fail(transaction.closeId, "window_close_failed", "Workbench window remains open.");
            launcherStateStore.releaseMainRetirementPending(projectionEpoch);
            if (pendingWorkbenchCloseAck?.closeId === transaction.closeId) pendingWorkbenchCloseAck = null;
          }
        }).catch(() => undefined);
        return;
      }
      // No BrowserWindow means no 'closed' event will arrive. Reuse the same
      // acknowledgement only after the provider confirms the window is absent.
      if (windowState?.open === false && pendingWorkbenchCloseAck?.closeId === transaction.closeId
          && !transaction.windowAcknowledged) {
        await acknowledgeTransactionalWorkbenchClose(paths, bootstrap);
      }
      return;
    }
    const closeDeadline = createDesktopShellExitDeadline(fastCloseTiming
      ? Math.max(1, fastCloseTiming.deadlineAt - Date.now()) : 30_000);
    let backendStopMs = 0;
    let readbackMs = 0;
    const backendStopFlight = withDesktopShellExitTimeout(async (signal): Promise<boolean> => {
      recordSupervisorEventFallbackLocally({
        eventCode: "electron.workbench_close.backend_stopping",
        message: "Electron is stopping the workbench backend.",
        fields: {
          closeId: transaction.closeId,
          requestId: transaction.requestId ?? "",
          desktopSessionId,
          operatorIntent: transaction.mode === "force" ? "force_close" : "close",
          activeWorkState: transaction.activeWorkState,
          mode: transaction.mode,
          queuedMs,
          activeWorkProbeMs
        }
      });
      signal.throwIfAborted();
      const stopStartedAtMs = performance.now();
      try {
        const [, buildsRetired] = await Promise.all([
          stopWorkbenchBackend(paths, bootstrap, transaction, signal, fastCloseTiming),
          retireFrontendBuilds()
        ]);
        if (!buildsRetired) throw new Error("Owned frontend build processes did not retire before window authorization.");
      } finally {
        backendStopMs = Math.max(0, Math.round(performance.now() - stopStartedAtMs));
        recordSupervisorEventFallbackLocally({
          eventCode: "electron.workbench_close.backend_stop_settled",
          message: "Workbench backend stop returned; closure still requires the final state readback.",
          fields: { closeId: transaction.closeId, backendStopMs, aborted: signal.aborted }
        });
      }
      const readbackStartedAtMs = performance.now();
      const settled = await waitForWorkbenchBackendSettledForWindowClose({
        readStatus: async () => readRuntimeManagerLauncherStatusSummary(paths.workspaceRoot),
        timeoutMs: closeDeadline.remainingMs(),
        signal
      });
      readbackMs = Math.max(0, Math.round(performance.now() - readbackStartedAtMs));
      return settled;
    }, closeDeadline, "workbench close");
    workbenchCloseBackendStopInFlight = backendStopFlight.then((settled) => {
      if (!settled) {
        throw new Error("Workbench backend did not settle closed before window authorization.");
      }
    });
    const ownedBackendStop = workbenchCloseBackendStopInFlight;
    try {
      await ownedBackendStop;
    } catch (error: unknown) {
      mainWorkbenchCloseStore.fail(
        transaction.closeId,
        "backend_stop_timeout",
        error instanceof Error ? error.message : String(error)
      );
      throw error;
    } finally {
      closeDeadline.dispose();
      if (workbenchCloseBackendStopInFlight === ownedBackendStop) {
        workbenchCloseBackendStopInFlight = null;
      }
    }
    if (!launcherStateStore.commitVerifiedMainClosed(projectionEpoch)) {
      mainWorkbenchCloseStore.fail(transaction.closeId, "lifecycle_intent_superseded", "A newer main lifecycle intent superseded this close.");
      return;
    }
    transaction = mainWorkbenchCloseStore.backendStopped(transaction.closeId);
    recordSupervisorEventFallbackLocally({
      eventCode: "electron.workbench_close.window_authorized",
      message: "Workbench backend closed; Electron is requesting the final window close.",
      fields: {
        closeId: transaction.closeId,
        desktopSessionId,
        phase: transaction.phase,
        queuedMs,
        activeWorkProbeMs,
        backendStopMs,
        readbackMs,
        elapsedMs: Math.max(0, Math.round(performance.now() - requestedAtMs))
      }
    });
    const windowState = await provider.approveWorkbenchCloseOnce(fastCloseTiming
      ? { deadlineAt: requestedAt + WORKBENCH_CLOSE_TOTAL_WAIT_MS } : {});
    if (windowState?.open === true) {
      mainWorkbenchCloseStore.fail(transaction.closeId, "window_close_failed", "Workbench window remains open.");
      if (pendingWorkbenchCloseAck?.closeId === transaction.closeId) pendingWorkbenchCloseAck = null;
      throw new Error("Workbench window remains open.");
    }
    if (windowState?.open === false && pendingWorkbenchCloseAck?.closeId === transaction.closeId
        && !transaction.windowAcknowledged) {
      await acknowledgeTransactionalWorkbenchClose(paths, bootstrap);
    }
  });
}

async function stopWorkbenchBackend(
  paths: DesktopPaths,
  bootstrap: LauncherBootstrapResult,
  transaction: MainWorkbenchCloseTransaction,
  signal?: AbortSignal,
  fastCloseTiming?: WorkbenchCloseTiming,
  lifecycleCurrent?: () => boolean
): Promise<void> {
  void paths;
  void bootstrap;
  const operation = transaction.mode === "force" ? "force-stop" : "stop";
  const result = await orchestrateLauncherLifecycle(operation, {
    schemaVersion: 1,
    path: operation,
    init: {
      method: "POST",
      body: {
        requestId: transaction.requestId,
        closeId: transaction.closeId,
        deferWindowClose: true,
        confirmed: transaction.mode === "force",
        operatorIntent: transaction.mode === "force" ? "force_close" : "close",
        activeWorkState: transaction.activeWorkState
      }
    }
    // A force close is an explicitly confirmed destructive operator intent and
    // keeps the original supersede semantics; a normal window close must not
    // abort an in-flight restart.
  }, transaction.mode === "force" ? "operator" : "window-close", signal, fastCloseTiming, false, lifecycleCurrent);
  if (!result.accepted) {
    throw new Error(result.message || result.code || `Workbench ${operation} was not accepted.`);
  }
}

function isRecoverableDesktopControlError(error: unknown): boolean {
  const detail = (error instanceof Error ? error.message : String(error)).toLowerCase();
  return (
    /(?:^|\D)(?:401|403)(?:\D|$)/.test(detail) ||
    detail.includes("unauthorized") ||
    detail.includes("forbidden") ||
    detail.includes("control context")
  );
}

async function recoverDesktopControlContext(
  paths: DesktopPaths,
  bootstrap: LauncherBootstrapResult,
  provider: ElectronWindowProvider,
  reason: string
): Promise<void> {
  if (desktopControlRecoveryPromise !== null) {
    return await desktopControlRecoveryPromise;
  }
  desktopControlRecoveryPromise = (async () => {
    const previousContext = desktopActionContext;
    stopDesktopSessionHeartbeat();
    desktopSessionRegistered = false;
    const refreshedContext = await resolveDesktopActionLoopContext(bootstrap, { forceControlTokenRefresh: true });
    if (previousContext !== null && refreshedContext.desktopSessionId !== previousContext.desktopSessionId) {
      throw new Error("Electron control recovery changed the desktop session identity.");
    }
    await persistManagedWindowState(paths, bootstrap, provider.snapshot().workbench);
    if (!desktopSessionRegistered) {
      throw new Error("Electron control recovery could not re-register the active desktop session.");
    }
    scheduleTelemetryWithoutWaiting(() => recordElectronSupervisorEvent(bootstrap, {
      eventCode: "electron.desktop_control.recovered",
      message: "Electron refreshed its Launcher control context and resumed the existing desktop session.",
      fields: {
        desktopSessionId: refreshedContext.desktopSessionId,
        workspaceRoot: paths.workspaceRoot,
        reason: reason.slice(0, 80)
      }
    }));
  })();
  try {
    await desktopControlRecoveryPromise;
  } finally {
    desktopControlRecoveryPromise = null;
  }
}

async function recoverWorkbenchCloseControlContext(
  paths: DesktopPaths,
  bootstrap: LauncherBootstrapResult,
  provider: ElectronWindowProvider
): Promise<void> {
  await recoverDesktopControlContext(paths, bootstrap, provider, "workbench_close");
}

async function acknowledgeTransactionalWorkbenchClose(
  paths: DesktopPaths,
  bootstrap: LauncherBootstrapResult | null
): Promise<void> {
  const pending = pendingWorkbenchCloseAck;
  if (pending === null || bootstrap === null) {
    if (pending === null) {
      // A workbench window closed outside any close transaction (shutdown
      // approved, authorized leftover, or a bypassed intercept). The backend
      // keeps running in that case and Launcher will sit on 部分运行 with no
      // trace unless this is recorded.
      recordSupervisorEventFallbackLocally({
        eventCode: "electron.workbench_close.untracked_window_closed",
        message: "Workbench window closed without a close transaction; the backend may keep running.",
        fields: {
          shutdownApproved,
          workspaceRoot: paths.workspaceRoot
        }
      });
    }
    return;
  }
  const transaction = mainWorkbenchCloseStore.get(pending.closeId);
  if (transaction === null) {
    pendingWorkbenchCloseAck = null;
    return;
  }
  if (pending.projectionEpoch !== undefined && !launcherStateStore.isMainLifecycleCurrent(pending.projectionEpoch)) {
    pendingWorkbenchCloseAck = null;
    if (transaction.phase !== "succeeded" && transaction.phase !== "failed") {
      mainWorkbenchCloseStore.fail(transaction.closeId, "lifecycle_intent_superseded", "A newer lifecycle superseded the window ACK.");
    }
    return;
  }
  const wasAcknowledged = transaction.windowAcknowledged === true;
  const settled = mainWorkbenchCloseStore.windowClosed(transaction.closeId);
  if (settled.phase === "background_closing") {
    if (!wasAcknowledged) {
      try { notifyDesktopTray("Vibelution", "工作台窗口已关闭，后台仍在回收。可在 Launcher 查看“停止中”状态。"); }
      catch { console.warn("WORKBENCH_CLOSE_NOTICE_FAILED"); }
    }
    recordSupervisorEventFallbackLocally({ eventCode: "electron.workbench_close.window_closed_backend_pending",
      message: "Workbench window closed; owned backend retirement remains pending.",
      fields: { closeId: settled.closeId, workspaceRoot: paths.workspaceRoot } });
    return;
  }
  if (settled.phase === "succeeded" && pending.projectionEpoch !== undefined
    && !launcherStateStore.commitVerifiedMainClosed(pending.projectionEpoch)) return;
  pendingWorkbenchCloseAck = null;
  const context = desktopControlContextForLocalClose(bootstrap);
  if (settled.phase === "failed") {
    recordSupervisorEventFallbackLocally({
      eventCode: "electron.workbench_close.window_closed_after_failure",
      message: "Workbench window closed after the close transaction failed; backend outcome remains failed.",
      fields: {
        closeId: settled.closeId,
        desktopSessionId: context.desktopSessionId,
        failureCode: settled.failureCode ?? "",
        failureMessage: (settled.message ?? "").slice(0, 300),
        workspaceRoot: paths.workspaceRoot,
        elapsedMs: Math.max(0, Math.round(performance.now() - pending.requestedAtMs))
      }
    });
    return;
  }
  writeWorkbenchCloseCanarySummary(paths, {
    closeId: transaction.closeId,
    desktopSessionId: context.desktopSessionId,
    desktopSessionRevision,
    controlToken: context.controlToken
  });
  recordSupervisorEventFallbackLocally({
    eventCode: "electron.workbench_close.completed",
    message: "Electron confirmed the Workbench closed after the backend stopped.",
    fields: {
      closeId: transaction.closeId,
      desktopSessionId: context.desktopSessionId,
      desktopSessionRevision,
      workspaceRoot: paths.workspaceRoot,
      elapsedMs: Math.max(0, Math.round(performance.now() - pending.requestedAtMs))
    }
  });
}

function writeWorkbenchCloseCanarySummary(
  paths: DesktopPaths,
  input: {
    closeId: string;
    desktopSessionId: string;
    desktopSessionRevision: number;
    controlToken: string;
  }
): void {
  if (!desktopCliArgs.workbenchCloseCanary) {
    return;
  }
  const summaryPath = desktopWorkbenchCloseCanarySummaryPath(paths.workspaceRoot);
  mkdirSync(dirname(summaryPath), { recursive: true });
  writeFileSync(
    summaryPath,
    JSON.stringify(
      desktopWorkbenchCloseCanarySummary({
        workspaceRoot: paths.workspaceRoot,
        configPath: String(desktopEnvironment().VIBELUTION_CONFIG_PATH || "").trim(),
        ...input
      }),
      null,
      2
    ),
    "utf8"
  );
}

async function handleTransactionalWorkbenchCloseFailure(
  paths: DesktopPaths,
  bootstrap: LauncherBootstrapResult | null,
  error: unknown
): Promise<void> {
  workbenchFailedCloseHandling = true;
  let retryScheduled = false;
  try {
    const message = error instanceof Error ? error.message : String(error);
    recordSupervisorEventFallbackLocally({
      eventCode: "electron.workbench_close.failed",
      message: "Workbench close transaction failed before Electron window authorization.",
      fields: { error: message.slice(0, 300), workspaceRoot: paths.workspaceRoot }
    });
    const provider = windowProvider;
    if (provider === null) {
      console.warn(message);
      return;
    }
    const closeFailedWindow = async (): Promise<void> => {
      const state = await provider.approveWorkbenchCloseOnce();
      const failed = mainWorkbenchCloseStore.currentTransaction();
      if (state.open === false && failed?.phase === "failed" && pendingWorkbenchCloseAck?.closeId === failed.closeId) {
        await acknowledgeTransactionalWorkbenchClose(paths, bootstrap);
      } else if (state.open && failed?.phase === "failed" && pendingWorkbenchCloseAck?.closeId === failed.closeId) {
        pendingWorkbenchCloseAck = null;
        notifyDesktopTray("Vibelution", "工作台窗口未能关闭，后台回收也未完成；可检查状态后重试。", "warning");
      }
    };
    if (isWorkbenchCloseControlFetchFailure(error)) {
      recordSupervisorEventFallbackLocally({
        eventCode: "electron.workbench_close.fail_open_destroy",
        message: "Workbench close control fetch failed; Electron is destroying the window.",
        fields: { error: message.slice(0, 300), workspaceRoot: paths.workspaceRoot }
      });
      await closeFailedWindow();
      return;
    }
    const retry = await confirmWorkbenchCloseRetry(provider, message);
    if (!retry) {
      recordSupervisorEventFallbackLocally({
        eventCode: "electron.workbench_close.fail_open_user_declined",
        message: "Workbench close transaction failed and retry was declined; closing the window while the backend may keep running.",
        fields: { error: message.slice(0, 300), workspaceRoot: paths.workspaceRoot }
      });
      await closeFailedWindow();
      return;
    }
    setTimeout(() => {
      const retry = requestTransactionalWorkbenchClose(paths, bootstrap);
      workbenchFailedCloseHandling = false;
      void retry.catch((retryError: unknown) =>
        handleTransactionalWorkbenchCloseFailure(paths, bootstrap, retryError)
      );
    }, 0);
    retryScheduled = true;
  } finally {
    if (!retryScheduled) workbenchFailedCloseHandling = false;
  }
}

function launcherLifecyclePayloadBody(payload: LauncherIpcInvokePayload): Record<string, unknown> {
  const body = payload.init?.body;
  return typeof body === "object" && body !== null && !Array.isArray(body)
    ? body as Record<string, unknown>
    : {};
}

function preconfirmedCloseAuthorization(
  instanceId: string,
  payload: LauncherIpcInvokePayload
): PreconfirmedForceLifecycleAuthorization | undefined {
  if (instanceId !== "main") {
    return undefined;
  }
  const body = launcherLifecyclePayloadBody(payload);
  const requestId = String(body.requestId ?? "").trim();
  const transaction = mainWorkbenchCloseStore.currentTransaction();
  if (
    !requestId
    || transaction === null
    || !["backend_closing", "background_closing"].includes(transaction.phase)
    || transaction.mode !== "force"
    || transaction.requestId !== requestId
  ) {
    return undefined;
  }
  return {
    requestId,
    probeState: transaction.activeWorkState,
    probeMessage: `Workbench close transaction observed ${transaction.activeWorkState} active-work state.`
  };
}

async function confirmLauncherForceLifecycle(
  authorization: ForceLifecycleAuthorization
): Promise<boolean> {
  const stateDetail = authorization.probeState === "active"
    ? "检测到进行中的任务。"
    : authorization.probeState === "unknown"
      ? "当前无法确认是否有任务运行。"
      : "当前未检测到活动任务，但强制操作仍可能中断正在收口的进程。";
  const options = {
    type: "warning" as const,
    title: "确认强制停止",
    message: `${stateDetail} 是否继续强制停止 ${authorization.instanceId === "main" ? "主工作台" : "隔离实例"}？`,
    detail: `请求 ${authorization.requestId}。取消会保留当前窗口、运行时和任务。`,
    buttons: ["取消", "确认强制停止"],
    defaultId: 0,
    cancelId: 0,
    noLink: true
  };
  const parent = windowProvider?.workbenchDialogParent() as unknown as BrowserWindow | null | undefined;
  const response = parent
    ? await dialog.showMessageBox(parent, options)
    : await dialog.showMessageBox(options);
  return response.response === 1;
}

async function authorizeLauncherForceLifecycle(input: {
  operation: string;
  instanceId: string;
  payload: LauncherIpcInvokePayload;
  operatorIntent: string;
}): Promise<ForceLifecycleAuthorization | null> {
  const body = launcherLifecyclePayloadBody(input.payload);
  const operatorIntent = String(body.operatorIntent ?? input.operatorIntent).trim() || input.operation;
  return await authorizeForceLifecycleOperation({
    operation: input.operation,
    instanceId: input.instanceId,
    operatorIntent,
    preconfirmed: preconfirmedCloseAuthorization(input.instanceId, input.payload),
    probe: async () => {
      if (input.instanceId !== "main") {
        return {
          state: "unknown",
          message: "isolated instance active-work projection is unavailable before force authorization"
        };
      }
      const bootstrap = launcherBootstrap;
      if (bootstrap === null) {
        return { state: "unknown", message: "Launcher bootstrap is not available." };
      }
      return await withDesktopShellExitTimeout(
        async (signal) => {
          const context = await resolveDesktopActionLoopContext(bootstrap, { signal });
          return await fetchLauncherActiveWorkStatus({ ...context, signal });
        },
        ACTIVE_WORK_STATUS_TIMEOUT_MS,
        "resolve launcher active work for force authorization"
      );
    },
    confirm: confirmLauncherForceLifecycle,
    record: async (authorization) => {
      const event = {
        eventCode: "electron.lifecycle.force_authorized",
        message: "Operator confirmed a force Launcher lifecycle operation.",
        fields: {
          requestId: authorization.requestId,
          instanceId: authorization.instanceId,
          operation: authorization.operation,
          operatorIntent: authorization.operatorIntent,
          activeWorkState: authorization.probeState,
          activeWorkMessage: authorization.probeMessage.slice(0, 300)
        }
      };
      if (preconfirmedCloseAuthorization(input.instanceId, input.payload)) {
        recordSupervisorEventFallbackLocally(event);
      } else {
        await recordElectronSupervisorEvent(launcherBootstrap, event);
      }
    }
  });
}

async function confirmWorkbenchCloseRetry(provider: ElectronWindowProvider, detail: string): Promise<boolean> {
  const options = {
    type: "error" as const,
    title: "工作台未关闭",
    message: "后端关闭未完成。可以选择重试，或直接关闭窗口。",
    detail: detail.slice(0, 500),
    buttons: ["重试", "仍关闭窗口"],
    defaultId: 1,
    cancelId: 1,
    noLink: true
  };
  const parent = provider.workbenchDialogParent() as unknown as BrowserWindow | null;
  const response = parent === null ? await dialog.showMessageBox(options) : await dialog.showMessageBox(parent, options);
  return response.response === 0;
}

function stopDesktopActionLoop(): void {
  if (desktopActionTimer !== null) {
    clearInterval(desktopActionTimer);
    desktopActionTimer = null;
  }
  desktopActionPollRunning = false;
  stopDesktopSessionHeartbeat();
}

async function closeDesktopSessionIfRegistered(): Promise<void> {
  if (!desktopSessionRegistered || launcherBootstrap === null) {
    return;
  }
  const bootstrap = launcherBootstrap;
  stopDesktopSessionHeartbeat();
  try {
    await desktopSessionMutations.enqueue("close", async () => {
      const context = desktopControlContextForLocalClose(bootstrap);
      const result = inProcessDesktopSessionStore.close({
        desktopSessionId: context.desktopSessionId,
        revision: desktopSessionRevision
      });
      desktopSessionRevision = result.revision;
      desktopSessionRegistered = false;
      await desktopSessionMirror.mutate("close", (mirrorRevision) => closeDesktopSession({
        ...context,
        revision: mirrorRevision
      }));
    });
  } catch (error: unknown) {
    console.warn(error instanceof Error ? error.message : String(error));
  }
}

async function stopOwnedPythonLauncherService(signal?: AbortSignal): Promise<LauncherServiceStopResult> {
  const desktopEnv = desktopEnvironment();
  const pythonPath = String(desktopEnv.VIBELUTION_PYTHON_PATH || desktopEnv.PYTHON || "").trim();
  if (!pythonPath) {
    throw new Error("VIBELUTION_PYTHON_PATH or PYTHON is required to stop the leftover Launcher Service");
  }
  const paths = createDesktopPathsForApp();
  const workspaceRoot = launcherBootstrap?.workspaceRoot || paths.workspaceRoot;
  const operatorConfigPath =
    launcherBootstrap?.operatorConfigPath || String(desktopEnv.VIBELUTION_CONFIG_PATH || "").trim();
  return await stopPythonLauncherService({
    workspaceRoot,
    pythonPath,
    operatorConfigPath,
    launcherBackendPid: launcherBootstrap?.launcherBackendPid ?? 0,
    signal
  });
}

function runJoinedMainRuntimeShutdown(operation: () => Promise<void>): Promise<void> {
  if (mainRuntimeShutdownInFlight !== null) {
    return mainRuntimeShutdownInFlight;
  }
  const flight = Promise.resolve().then(operation);
  mainRuntimeShutdownInFlight = flight;
  void flight.then(
    () => {
      if (mainRuntimeShutdownInFlight === flight) mainRuntimeShutdownInFlight = null;
    },
    () => {
      if (mainRuntimeShutdownInFlight === flight) mainRuntimeShutdownInFlight = null;
    }
  );
  return flight;
}

async function stopManagedRuntime(signal?: AbortSignal): Promise<void> {
  return await runJoinedMainRuntimeShutdown(async () => {
    signal?.throwIfAborted();
    const desktopEnv = desktopEnvironment();
    const pythonPath = String(desktopEnv.VIBELUTION_PYTHON_PATH || desktopEnv.PYTHON || "").trim();
    if (!pythonPath) {
      throw new Error("VIBELUTION_PYTHON_PATH or PYTHON is required to stop managed project processes");
    }
    const paths = createDesktopPathsForApp();
    const lease = launcherLifecycleSupervisor.beginIntent({
      instanceId: "main",
      operation: "shutdown",
      desiredState: "closed"
    });
    const lifecycleSignal = signal
      ? AbortSignal.any([signal, lease.signal])
      : lease.signal;
    const mutation = await launcherLifecycleSupervisor.executeMutation({
      lease,
      mutate: async () => await runWorkbenchLifecycle({
        workspaceRoot: paths.workspaceRoot,
        pythonPath,
        operatorConfigPath:
          launcherBootstrap?.operatorConfigPath || String(desktopEnv.VIBELUTION_CONFIG_PATH || "").trim(),
        operation: "shutdown",
        // The approved desktop-shell shutdown is an operator decision.
        operatorInitiated: true,
        signal: lifecycleSignal
      }),
      reconcile: async () => {
        scheduleLauncherStatusCliRefresh();
      }
    });
    if (mutation.outcome === "failed") {
      throw mutation.error;
    }
    if (mutation.outcome === "uncertain") {
      throw new Error("Managed runtime shutdown outcome is uncertain; reconciliation started.");
    }
    if (mutation.outcome === "ignored" || mutation.outcome === "superseded") {
      throw new Error("Managed runtime shutdown was superseded before closure could be verified.");
    }
    if (!mutation.value.accepted) {
      throw new Error(mutation.value.message || mutation.value.code || "Managed runtime shutdown was not accepted.");
    }
  });
}

function desktopPythonPath(): string {
  const desktopEnv = desktopEnvironment();
  return String(desktopEnv.VIBELUTION_PYTHON_PATH || desktopEnv.PYTHON || "").trim();
}

/**
 * State-refresh driven registry SSOT repair: adopt live backends sitting on
 * missing/terminal registry rows, settle rows whose registered identity is
 * confirmed dead, sweep dead keys whose worktree is gone, and write Electron
 * window truth back into the registry's windowPid. Refresh callers can use it
 * fire-and-forget; start waits when it must verify an adopted generation. The
 * reconciler is mutex-guarded and cooldown-limited, and a failure must never
 * fail the refresh that triggered it.
 * Skipped once shutdown is approved so it cannot fight the shutdown harvest.
 */
function scheduleRegistryReconciliation(branchInstances: unknown): Promise<void> {
  if (shutdownApproved) {
    return Promise.resolve();
  }
  return reconcileRegistryWithObservation({
    branchInstances,
    pythonPath: desktopPythonPath() || undefined,
    // Electron window truth is authoritative for instance window pids. Attach
    // it only while a window provider exists: before that, an empty truth
    // would be misread as "every window closed" and clear live pids.
    ...(windowProvider ? { instanceWindowStates: currentLauncherWindowTruth().instances } : {})
  }).then(() => undefined).catch((error: unknown) => {
    console.warn(error instanceof Error ? error.message : String(error));
  });
}

async function inspectCurrentDesktopShell(): Promise<DesktopShellStatus> {
  const pythonPath = desktopPythonPath();
  if (!pythonPath) {
    throw new Error("VIBELUTION_PYTHON_PATH or PYTHON is required to inspect the desktop shell");
  }
  const paths = createDesktopPathsForApp();
  return await inspectDesktopShell({
    workspaceRoot: paths.workspaceRoot,
    pythonPath
  });
}

async function packagedDesktopShellIsStale(): Promise<boolean> {
  try {
    return (await inspectCurrentDesktopShell()).stale;
  } catch {
    return true;
  }
}

async function inspectCurrentDesktopShellLaunchReadiness(signal?: AbortSignal): Promise<DesktopShellLaunchReadiness> {
  const pythonPath = desktopPythonPath();
  if (!pythonPath) throw new Error("VIBELUTION_PYTHON_PATH or PYTHON is required to inspect the desktop shell");
  return await inspectDesktopShellLaunchReadiness({
    workspaceRoot: createDesktopPathsForApp().workspaceRoot,
    pythonPath,
    signal
  });
}

async function scheduleCurrentDesktopShellRefresh(
  thenLifecycle: string,
  options: { force?: boolean; shellKind?: "packaged" | "unpackaged"; launchRequest?: MainLineLaunchRequest } = {}
): Promise<void> {
  const pythonPath = desktopPythonPath();
  if (!pythonPath) {
    throw new Error("VIBELUTION_PYTHON_PATH or PYTHON is required to refresh the desktop shell");
  }
  const paths = createDesktopPathsForApp();
  const scheduled = await scheduleDesktopShellRefresh({
    workspaceRoot: paths.workspaceRoot,
    pythonPath,
    waitPid: process.pid,
    thenLifecycle,
    ...(options.launchRequest ? {
      launchRequestId: options.launchRequest.launchRequestId,
      launchRequestOperation: options.launchRequest.launchRequestOperation
    } : {}),
    force: options.force === true,
    shellKind: options.shellKind
  });
  if (!scheduled.scheduled || scheduled.helperPid <= 0) {
    const reason = scheduled.reason ? ` (${scheduled.reason})` : "";
    throw new Error(`desktop shell refresh helper did not start${reason}`);
  }
}

async function refreshPackagedDesktopShellIfStale(thenLifecycle: string, launchRequest?: MainLineLaunchRequest): Promise<boolean> {
  if (
    decidePackagedDesktopShellRefresh({
      isPackaged: app.isPackaged,
      smoke: desktopCliArgs.smoke,
      workbenchCloseCanary: desktopCliArgs.workbenchCloseCanary,
      stale: true,
      refreshBlocked: false
    }) !== "refresh"
  ) {
    return false;
  }
  let status: DesktopShellStatus;
  try {
    // A usable shell need not wait for frontend source scans or packaged
    // frontend hashes. Full advisory freshness stays with the existing watch
    // and status paths; only a launch blocker enters automatic replacement.
    const readiness = await inspectCurrentDesktopShellLaunchReadiness();
    if (!readiness.launchBlocking) {
      return false;
    }
    // Readiness deliberately omits refresh cooldown state. Keep the complete
    // status check before the guarded update can prepare or stop anything.
    status = await inspectCurrentDesktopShell();
  } catch (error: unknown) {
    const detail = error instanceof Error ? error.message : String(error);
    notifyDesktopTray("Vibelution", `检查桌面壳版本失败，继续使用当前壳：${detail.slice(0, 220)}`, "warning");
    return false;
  }
  if (!status.launchBlocking) {
    // The blocking condition may have cleared while the full probe ran.
    return false;
  }
  if (status.refreshBlocked) {
    const detail = String(status.refreshBlockedDetail || status.refreshBlockedReason || "recent refresh failure").slice(0, 180);
    notifyDesktopTray(
      "Vibelution",
      `桌面壳自动更新已暂停，继续使用当前壳：${detail}。可在托盘使用「全部重启」重试。`,
      "warning"
    );
    return false;
  }
  if (
    decidePackagedDesktopShellRefresh({
      isPackaged: app.isPackaged,
      smoke: desktopCliArgs.smoke,
      workbenchCloseCanary: desktopCliArgs.workbenchCloseCanary,
      stale: status.stale,
      refreshBlocked: status.refreshBlocked
    }) !== "refresh"
  ) {
    return false;
  }
  notifyDesktopTray("Vibelution", "桌面壳不是当前代码，Launcher 正在自行更新…");
  try {
    // Automatic freshness checks never authorize interrupting active work.
    // Reuse the guarded update transaction: prepare, recheck, confirm stops,
    // then schedule replacement and exit. A failed stop must retain this shell.
    // forceRefresh stays off so the refresh cooldown is respected: after a
    // failed rebuild the automatic path must not stop the workspace again
    // during the cooldown window (explicit operator updates still bypass).
    const result = await restartLauncherToLatestBuild(false, thenLifecycle, {
      forceRefresh: false, ...(launchRequest ? { launchRequest } : {})
    });
    if (!result.accepted && result.code === "launcher_update_in_progress") {
      // Another refresh helper already owns the staged package. It publishes
      // after this shell exits, so keep the window and stay quiet instead of
      // reporting a failure the helper itself will resolve.
      return false;
    }
    if (!result.accepted && result.message) {
      notifyDesktopTray("Vibelution", result.message, "warning");
    }
    return result.accepted;
  } catch (error: unknown) {
    const detail = error instanceof Error ? error.message : String(error);
    notifyDesktopTray("Vibelution", `桌面壳自动更新未完成，保留当前壳：${detail.slice(0, 220)}`, "warning");
    return false;
  }
}

async function runSmokeAndQuit(paths: DesktopPaths): Promise<void> {
  const desktopEnv = desktopEnvironment();
  const bootstrap = await resolveSmokeBootstrap(paths, desktopEnv);
  launcherBootstrap = bootstrap.result;
  const launcherUrl = resolveLauncherWindowUrl(desktopEnv);
  const workbenchUrl = bootstrap.workbenchUrl || String(desktopEnv.VIBELUTION_WORKBENCH_URL || "http://127.0.0.1:8000/");
  const controlToken = String(desktopEnv.VIBELUTION_WEB_CONTROL_TOKEN || "");
  const shutdown = await prepareDesktopSmokeShutdown({
    bootstrap: bootstrap.result,
    closeDesktopSession: closeDesktopSessionIfRegistered,
    recordEvent: async (event) => {
      await recordElectronSupervisorEvent(launcherBootstrap, {
        ...event,
        fields: {
          ownershipMode: launcherBootstrap?.mode ?? "attached",
          ...(event.fields ?? {})
        }
      });
    },
    stopManagedRuntime,
    stopPythonLauncher: stopOwnedPythonLauncherService,
    approveShutdown: () => {
      shutdownApproved = true;
    },
    stopDesktopActionLoop
  });
  const summary = desktopSmokeSummary({
    workspaceRoot: paths.workspaceRoot,
    configPath: String(desktopEnv.VIBELUTION_CONFIG_PATH || ""),
    launcherUrl,
    workbenchUrl,
    controlToken,
    packaged: app.isPackaged,
    bootstrap: bootstrap.summary,
    shutdown
  });
  const summaryPath = desktopSmokeSummaryPath(paths.workspaceRoot);
  mkdirSync(dirname(summaryPath), { recursive: true });
  writeFileSync(summaryPath, JSON.stringify(summary, null, 2), "utf-8");
  console.log(JSON.stringify(summary, null, 2));
  if (bootstrap.summary.attempted && !bootstrap.summary.parsed) {
    process.exitCode = 1;
  }
  if (!shutdownApproved) {
    shutdownApproved = true;
  }
  app.quit();
}

async function resolveSmokeBootstrap(
  paths: DesktopPaths,
  desktopEnv: NodeJS.ProcessEnv
): Promise<{
  summary: DesktopSmokeBootstrapSummary;
  result: LauncherBootstrapResult | null;
  launcherUrl: string;
  workbenchUrl: string;
}> {
  const pythonPath = String(desktopEnv.VIBELUTION_PYTHON_PATH || desktopEnv.PYTHON || "").trim();
  const bootstrapRequested = String(desktopEnv.VIBELUTION_ELECTRON_SMOKE_BOOTSTRAP || "").trim() === "1";
  const shouldAttempt = bootstrapRequested || Boolean(pythonPath);
  if (!shouldAttempt) {
    return { summary: emptySmokeBootstrapSummary({ attempted: false }), result: null, launcherUrl: "", workbenchUrl: "" };
  }
  try {
    const result = await bootstrapMainOwnedLauncher(paths);
    if (result === null) {
      return { summary: emptySmokeBootstrapSummary({ attempted: true }), result: null, launcherUrl: "", workbenchUrl: "" };
    }
    return {
      summary: {
        attempted: true,
        parsed: true,
        mode: result.mode,
        launcherBackendPid: result.launcherBackendPid,
        protocolVersion: result.protocolVersion,
        capabilities: [...result.capabilities].sort(),
        launcherOrigin: safeOrigin(result.launcherUrl),
        workbenchOrigin: safeOrigin(result.workbenchUrl),
        errorType: "",
        errorMessage: ""
      },
      result,
      launcherUrl: result.launcherUrl,
      workbenchUrl: result.workbenchUrl
    };
  } catch (error: unknown) {
    return {
      summary: emptySmokeBootstrapSummary({
        attempted: true,
        errorType: error instanceof Error ? error.name : "Error",
        errorMessage: (error instanceof Error ? error.message : String(error)).slice(0, 500)
        }),
      result: null,
      launcherUrl: "",
      workbenchUrl: ""
    };
  }
}

function emptySmokeBootstrapSummary(
  overrides: Partial<DesktopSmokeBootstrapSummary> = {}
): DesktopSmokeBootstrapSummary {
  return { ...emptyDesktopSmokeBootstrapSummary(), ...overrides };
}

function safeOrigin(value: string): string {
  try {
    return new URL(value).origin;
  } catch {
    return "";
  }
}

function trustedIpcOrigins(event?: IpcMainInvokeEvent): string[] {
  const desktopEnv = desktopEnvironment();
  const workbenchUrl = currentWorkbenchUrl || resolveWorkbenchUrl(desktopEnv, launcherBootstrap?.workbenchUrl);
  return Array.from(
    new Set([
      launcherAppOriginFor(resolveLauncherWindowUrl(desktopEnv)),
      new URL(workbenchUrl).origin,
      ...(event?.senderFrame && event.senderFrame === event.sender.mainFrame
        ? [windowProvider?.trustedWorkbenchOrigin(event.sender, event.senderFrame.url) ?? ""].filter(Boolean)
        : [])
    ])
  );
}

async function stopMainRuntimeForApprovedShutdown(
  interruptActiveWork = false,
  signal?: AbortSignal,
  activeWorkSource: "local" | "launcher" = "local"
): Promise<void> {
  return await runJoinedMainRuntimeShutdown(async () => {
    const provenance = interruptActiveWork ? "operator-restart"
      : activeWorkSource === "launcher" ? "guarded-shell-update" : "operator";
    const result = await orchestrateLauncherLifecycle("shutdown", {
      schemaVersion: 1,
      path: "desktop-shell-shutdown",
      init: {
        method: "POST",
        body: { operatorIntent: "desktop_shell_shutdown" }
      }
    }, provenance, signal);
    if (!result.accepted) {
      throw new Error(result.message || result.code || "Launcher shutdown was not accepted.");
    }
  });
}

async function captureShutdownIsolatedInstanceIds(deadline: DesktopShellExitDeadline): Promise<string[]> {
  if (launcherBootstrap === null) {
    return [];
  }
  const fallbackSnapshot = launcherStateStore.snapshot();
  const [listedResult, registryResult] = await Promise.allSettled([
    withDesktopShellExitTimeout(
      async (signal) => {
        signal.throwIfAborted();
        return await orchestrateLauncherApi("branch-instances?runtimeOnly=true", {
          schemaVersion: 1,
          path: "branch-instances?runtimeOnly=true",
          init: { method: "GET" }
        }, signal);
      },
      deadline,
      "fetch isolated instances for desktop shell exit"
    ),
    withDesktopShellExitTimeout(
      () => readRegistry(instancesRegistryPath()),
      deadline,
      "read isolated instance registry for desktop shell exit"
    )
  ]);
  let stateIds = captureShutdownInstanceIds(fallbackSnapshot.instances);
  const listedIds = listedResult.status === "fulfilled"
    ? captureRunningInstanceIds(classifyTrayBranchInstances(listedResult.value)).filter((instanceId) => instanceId !== "main")
    : [];
  const registryIds = registryResult.status === "fulfilled"
    ? captureShutdownInstanceIds(registryEntriesToShutdownInstanceSnapshots(registryResult.value.instances, knownPidIsAlive))
    : [];
  const payload = listedResult.status === "fulfilled" ? listedResult.value : null;
  const windowTruth = currentLauncherWindowTruth();
  const freshInstances = projectBranchInstanceStates(payload, windowTruth);
  const closedInventory = isVerifiedClosedBranchInventory(payload)
    && windowTruth.instances.every(item => item.instanceId === "main" || !item.open)
    && freshInstances.every(item => item.id === "main" || !item.window.open);
  if (closedInventory && registryResult.status === "fulfilled"
    && stateIds.length === 0 && listedIds.length === 0 && registryIds.length === 0) {
    return [];
  }
  // Refresh only when a stop may need current target roots or observations
  // remain incomplete. Empty, verified inventories need no cleanup preview.
  deadline.signal.throwIfAborted();
  try {
    const refreshed = await withDesktopShellExitTimeout(
      () => launcherStateStore.refresh("desktop_shell_exit"),
      deadline,
      "refresh isolated instances for desktop shell exit"
    );
    stateIds = captureShutdownInstanceIds(refreshed.instances);
  } catch (error: unknown) {
    console.warn(error instanceof Error ? error.message : String(error));
  }
  if (listedResult.status === "rejected") {
    console.warn(listedResult.reason instanceof Error ? listedResult.reason.message : String(listedResult.reason));
  }
  if (registryResult.status === "rejected") {
    console.warn(registryResult.reason instanceof Error ? registryResult.reason.message : String(registryResult.reason));
  }
  return Array.from(new Set([
    ...stateIds,
    ...captureShutdownInstanceIds(freshInstances.filter(item => !item.current)),
    ...listedIds,
    ...registryIds
  ]));
}

async function recordDesktopExitEvent(
  deadline: DesktopShellExitDeadline,
  event: RuntimeSceneElectronEvent
): Promise<void> {
  recordSupervisorEventFallbackLocally({
    ...event,
    fields: {
      ...event.fields,
      budgetConsumedMs: deadline.budgetMs - deadline.remainingMs(),
      budgetRemainingMs: deadline.remainingMs()
    }
  });
}

async function joinWorkbenchCloseBackendStop(deadline: DesktopShellExitDeadline): Promise<boolean> {
  const stop = workbenchCloseBackendStopInFlight;
  if (stop === null) return false;
  await withDesktopShellExitTimeout(
    () => stop,
    deadline,
    "join workbench close backend stop"
  );
  return true;
}

async function stopIsolatedInstancesForApprovedShutdown(
  interruptActiveWork = false,
  sharedDeadline?: DesktopShellExitDeadline
): Promise<void> {
  const ownsDeadline = sharedDeadline === undefined;
  const deadline = sharedDeadline ?? createDesktopShellExitDeadline();
  try {
    await stopIsolatedInstancesWithDeadline(interruptActiveWork, deadline);
  } finally {
    if (ownsDeadline) deadline.dispose();
  }
}

async function stopIsolatedInstancesWithDeadline(
  interruptActiveWork: boolean,
  deadline: DesktopShellExitDeadline
): Promise<void> {
  let instanceIds: string[] = [];
  try {
    instanceIds = await captureShutdownIsolatedInstanceIds(deadline);
  } catch (error: unknown) {
    const detail = error instanceof Error ? error.message : String(error);
    console.warn(`Unable to enumerate isolated instances for desktop shell exit: ${detail}`);
    throw new Error(`Unable to enumerate isolated instances for desktop shell exit: ${detail}`);
  }
  if (!instanceIds.length) {
    return;
  }

  await recordDesktopExitEvent(deadline, {
    eventCode: "electron.isolated_instances.stop_all_requested",
    message: "All live isolated instances were enumerated for desktop shell exit.",
    fields: { instanceCount: instanceIds.length, instanceIds: instanceIds.join(",").slice(0, 500) }
  });

  const outcomes = await Promise.allSettled(instanceIds.map(async (instanceId) => {
    const result = await withDesktopShellExitTimeout(
      (signal) => orchestrateBranchInstanceLifecycle("stop", {
        schemaVersion: 1,
        path: "desktop-shell-shutdown/branch-instances/stop",
        init: {
          method: "POST",
          body: { instanceId }
        }
      }, interruptActiveWork ? "operator-restart" : "operator", signal),
      deadline,
      `stop isolated instance ${instanceId}`
    );
    if (!result.accepted || result.code) {
      throw new Error(String(result.message || result.code || "isolated stop was not accepted"));
    }
    return result;
  }));

  for (let index = 0; index < outcomes.length; index += 1) {
    const instanceId = instanceIds[index];
    const outcome = outcomes[index];
    if (outcome.status === "fulfilled") {
      await recordDesktopExitEvent(deadline, {
        eventCode: "electron.isolated_instance.stopped",
        message: "Isolated instance stop completed during desktop shell exit.",
        fields: { instanceId }
      });
      continue;
    }
    const detail = outcome.reason instanceof Error ? outcome.reason.message : String(outcome.reason);
    await recordDesktopExitEvent(deadline, {
      eventCode: "electron.isolated_instance.stop_failed",
      message: "Isolated instance stop failed during desktop shell exit.",
      fields: { instanceId, error: detail.slice(0, 500) }
    });
  }
  const failedInstanceIds = outcomes.flatMap((outcome, index) =>
    outcome.status === "rejected" ? [instanceIds[index]] : []
  );
  if (failedInstanceIds.length > 0) {
    throw new Error(`Failed to stop isolated instances: ${failedInstanceIds.join(", ")}`);
  }
}


function localQuitActiveWorkStatus(): ActiveWorkStatus {
  try {
    const runs = listActiveWorkRuns(createDesktopPathsForApp().workspaceRoot);
    if (runs.length === 0) {
      return { state: "idle", message: "" };
    }
    return {
      state: "active",
      message: `${runs.length} active work item(s) block lifecycle commands.`,
      count: runs.length,
      items: runs.map((run) => ({ ...run }))
    };
  } catch (error: unknown) {
    return {
      state: "unknown",
      message: error instanceof Error ? error.message : String(error)
    };
  }
}

async function confirmDesktopShellExit(
  decision: Extract<ShutdownDecision, { allowed: false }>,
  activeWork: ActiveWorkStatus | null,
  unavailableScopes: string[]
): Promise<boolean> {
  const count = activeWork?.count ?? activeWork?.items?.length ?? 0;
  const options = {
    type: "question" as const,
    title: "退出 Vibelution",
    message: decision.reason === "active_work_running"
      ? `${count > 0 ? `还有 ${count} 项任务正在进行` : "有任务正在进行"}，是否保存进度并退出？`
      : unavailableScopes.length
        ? `${unavailableScopes.join("；")}。是否保存记录并退出？`
        : "无法核实工作台任务状态，是否保存记录并退出？",
    detail: "退出会停止正在运行的任务，已有记录会保留。",
    buttons: ["取消", "保存并退出"],
    defaultId: 0,
    cancelId: 0,
    noLink: true
  };
  const parent = assistantBrowserWindow();
  const response = parent
    ? await dialog.showMessageBox(parent, options)
    : await dialog.showMessageBox(options);
  return response.response === 1;
}

async function requestDesktopShellExit(
  closeReason: DesktopCloseReason = "desktop_shell_quit",
  operatorRequested = false
): Promise<ShutdownDecision> {
  return desktopLifecycleCoordinator.request(closeReason, async () => {
    const ownershipMode = launcherBootstrap?.mode ?? "attached";
    const quitStartedAt = Date.now();
    let confirmationMs = 0;
    let observedActiveWork: ActiveWorkStatus | null = null;
    const unavailableScopes: string[] = [];
    const observeQuitWork = async (workspace: ActiveWorkStatus) => {
      const assistant = await residentAssistantActiveWork();
      unavailableScopes.length = 0;
      if (workspace.state === "unknown" || workspace.state === "unobservable") {
        unavailableScopes.push("无法核实工作台任务状态");
      }
      if (assistant.state === "unknown" || assistant.state === "unobservable") {
        unavailableScopes.push(process.platform === "win32" ? "无法核实个人助理状态" : "个人助理仅支持 Windows，无法核实其状态");
      }
      observedActiveWork = combineAssistantActiveWork(workspace, assistant);
      return observedActiveWork;
    };
    return await executeShutdownAuthorizationBoundary({
      authorize: async () => {
        const probeDeadline = createDesktopShellExitDeadline(DESKTOP_QUIT_TOTAL_BUDGET_MS);
        try {
          return await decideShutdown({
            ownershipMode,
            activeWorkStatus: async () => {
              const bootstrap = launcherBootstrap;
              if (bootstrap === null) {
                return { state: "unknown", message: "Launcher bootstrap is not available." };
              }
              const probeQuitActiveWork = async (forceControlTokenRefresh: boolean) => {
                const context = await withDesktopShellExitTimeout(
                  (signal) => resolveDesktopActionLoopContext(bootstrap, { forceControlTokenRefresh, signal }),
                  probeDeadline,
                  "resolve quit control context"
                );
                return await withDesktopShellExitTimeout(
                  (signal) => fetchLauncherActiveWorkStatus({
                    ...context,
                    signal: AbortSignal.any([signal, probeDeadline.signal])
                  }),
                  Math.max(1, Math.min(QUIT_ACTIVE_WORK_STATUS_TIMEOUT_MS, probeDeadline.remainingMs())),
                  "resolve launcher active work status for quit"
                );
              };
              const workspace = await resolveQuitActiveWorkStatus({
                probe: () => probeQuitActiveWork(false),
                recoverAndRetry: () => probeQuitActiveWork(true)
              });
              return observeQuitWork(workspace);
            },
            localActiveWorkStatus: async () => {
              return observeQuitWork(localQuitActiveWorkStatus());
            },
            onDegradedObservationAllow: (detail) => {
              void recordDesktopExitEvent(probeDeadline, {
                eventCode: "electron.desktop_shell.exit_allowed_observation_degraded",
                message: "Desktop shell exit was allowed with no active work while a probe stayed unobservable.",
                fields: {
                  probeMessage: detail.probeMessage.slice(0, 300),
                  localMessage: detail.localMessage.slice(0, 300)
                }
              });
            }
          });
        } finally {
          probeDeadline.dispose();
        }
      },
      confirmStopActiveWork: operatorRequested ? async (decision) => {
        const startedAt = Date.now();
        try { return await confirmDesktopShellExit(decision, observedActiveWork, unavailableScopes); }
        finally { confirmationMs = Math.max(0, Date.now() - startedAt); }
      } : undefined,
      onDenied: (decision) => {
        notifyDesktopTray("Vibelution", decision.message || "有任务正在进行，可从托盘选择退出并保存记录。", "info");
      },
      runApproved: async (decision) => {
        const presentation = hideDesktopShellWindowsForExit(BrowserWindow.getAllWindows());
        // Human confirmation spends no part of the bounded execution budget.
        const deadline = createDesktopShellExitDeadline(DESKTOP_QUIT_TOTAL_BUDGET_MS);
        const interruptActiveWork = decision.reason === "operator_confirmed";
        /** `lease` is the !operatorRequested guard whose commit belongs to
         * approveShutdown; `deferred` is the committed idle-probe lease whose
         * gates are handed back when the exit is cancelled before the deferred
         * assistant stop starts. Both live in one object because property reads
         * are not flow-narrowed across the callback assignments below. */
        const assistantGuard: { lease: AssistantLifecycleLease | null; deferred: AssistantLifecycleLease | null }
          = { lease: null, deferred: null };
        let assistantStop: Promise<void> | null = null;
        const assistantStopStartedAt = Date.now();
        const recordAssistantStop = () => recordSupervisorEventFallbackLocally({
          eventCode: "electron.desktop_shell.exit_stage",
          message: "Desktop shell exit stage settled.",
          fields: { stage: "assistant_stop", durationMs: Date.now() - assistantStopStartedAt }
        });
        const startAssistantStop = () => {
          if (assistantStop) return;
          assistantStop = stopLauncherAssistant().finally(recordAssistantStop);
          void assistantStop.catch(() => undefined);
        };
        try {
          await withDesktopShellExitTimeout(async (signal) => {
            signal.throwIfAborted();
            if (operatorRequested && decision.reason === "no_active_work") {
              const guardAttempt: { pending?: Promise<AssistantLifecycleLease> } = {};
              try {
                const lease = await withDesktopShellExitTimeout(probeSignal => {
                  guardAttempt.pending = acquireResidentAssistantShutdownGuard(probeSignal);
                  return guardAttempt.pending;
                }, Math.min(IDLE_ASSISTANT_SHUTDOWN_PROBE_MS, deadline.remainingMs()), "prepare idle assistant shutdown");
                signal.throwIfAborted();
                lease.commit();
                // All producers are fenced, but the assistant now retires only
                // once the other managed runtime stops are confirmed feasible
                // (workbench close join, isolated instances): a failure before
                // the managed-runtime stage then leaves the resident assistant
                // untouched and its gates releasable, instead of a stopped host
                // the shell could never admit again. The retirement itself
                // still overlaps the main runtime stop inside stopManagedRuntime
                // below.
                assistantGuard.deferred = lease;
                recordSupervisorEventFallbackLocally({
                  eventCode: "electron.desktop_shell.assistant_overlap",
                  message: "Assistant retirement overlap decision settled.",
                  fields: { mode: "parallel", reason: "barrier_committed", probeMs: Date.now() - assistantStopStartedAt }
                });
              } catch (error) {
                const probeMs = Date.now() - assistantStopStartedAt;
                // A timed-out prepare may still own the native barrier. Await
                // that same acquisition's cleanup before stop aborts its host.
                // Cleanup keeps running if the overall exit deadline expires.
                const settled = guardAttempt.pending?.then(lease => lease.release(), () => undefined);
                void settled?.catch(() => undefined);
                if (settled) await withDesktopShellExitTimeout(settled, deadline, "release cancelled assistant shutdown proof");
                // Busy or unavailable barriers keep the established serial stop.
                const message = error instanceof Error ? error.message : "";
                const reason = ["ASSISTANT_LIFECYCLE_BUSY", "ASSISTANT_LIFECYCLE_UNAVAILABLE", "ASSISTANT_NOT_READY",
                  "ASSISTANT_REQUEST_TIMEOUT", "ASSISTANT_MIGRATION_BUSY"].includes(message) ? message
                  : message.startsWith("prepare idle assistant shutdown timed out after ") ? "probe_timeout" : "unclassified";
                recordSupervisorEventFallbackLocally({
                  eventCode: "electron.desktop_shell.assistant_overlap",
                  message: "Assistant retirement overlap decision settled.",
                  fields: { mode: "serial", reason, probeMs }
                });
                signal.throwIfAborted();
              }
            }
            if (operatorRequested) {
              // A committed barrier keeps the fenced assistant stop deferred to
              // the managed-runtime stage below; an unfenced serial stop must
              // still finish here, before any project runtime is touched.
              if (!assistantGuard.deferred) {
                startAssistantStop();
                await assistantStop;
              }
            } else {
              const pendingGuard = acquireResidentAssistantShutdownGuard();
              void pendingGuard.then(lease => {
                if (signal.aborted && !shutdownApproved) void lease.release().catch(() => undefined);
              }, () => undefined);
              assistantGuard.lease = await pendingGuard;
            }
            if (!assistantStop && !assistantGuard.lease) recordAssistantStop();
            signal.throwIfAborted();
            pendingWorkbenchCloseAck = null;
            const workbenchJoinStartedAt = Date.now();
            const mainRuntimeAlreadyStopped = await joinWorkbenchCloseBackendStop(deadline);
            signal.throwIfAborted();
            recordSupervisorEventFallbackLocally({
              eventCode: "electron.desktop_shell.exit_stage",
              message: "Desktop shell exit stage settled.",
              fields: { stage: "workbench_close_join", durationMs: Date.now() - workbenchJoinStartedAt }
            });
            const isolatedStopStartedAt = Date.now();
            await stopIsolatedInstancesForApprovedShutdown(interruptActiveWork, deadline);
            signal.throwIfAborted();
            recordSupervisorEventFallbackLocally({
              eventCode: "electron.desktop_shell.exit_stage",
              message: "Desktop shell exit stage settled.",
              fields: { stage: "isolated_instances_stop", durationMs: Date.now() - isolatedStopStartedAt }
            });
            const shutdownResult = await executeApprovedDesktopShellShutdown({
              decision,
              closeDesktopSession: async (signal) => {
                signal.throwIfAborted();
                await closeDesktopSessionIfRegistered();
                signal.throwIfAborted();
                if (operatorRequested && !interruptActiveWork) {
                  await windowProvider?.approveWorkbenchCloseOnce({ deadlineAt: deadline.expiresAt });
                  signal.throwIfAborted();
                }
              },
              recordEvent: (event) => {
                recordSupervisorEventFallbackLocally({
                  ...event,
                  fields: {
                    closeReason,
                    ownershipMode,
                    quitElapsedMs: Math.max(0, Date.now() - quitStartedAt),
                    confirmationMs,
                    ...(event.fields ?? {})
                  }
                });
              },
              stopManagedRuntime: async (signal) => {
                // The fenced assistant retirement starts here — after the
                // workbench close join and the isolated instance stops proved
                // the remaining managed runtime stop feasible — and overlaps
                // the main runtime stop as before.
                if (operatorRequested) startAssistantStop();
                const results = await Promise.allSettled([
                  mainRuntimeAlreadyStopped
                    ? Promise.resolve()
                    : stopMainRuntimeForApprovedShutdown(interruptActiveWork, signal),
                  assistantStop ?? Promise.resolve()
                ]);
                const failed = results.find(result => result.status === "rejected");
                if (failed?.status === "rejected") throw failed.reason;
              },
              stopPythonLauncher: stopOwnedPythonLauncherService,
              approveShutdown: () => {
                assistantGuard.lease?.commit();
                shutdownApproved = true;
              },
              stopDesktopActionLoop,
              deadline,
              quitApp: () => { app.quit(); }
            });
            if (shutdownResult?.managedRuntimeError || shutdownResult?.stopError) {
              notifyDesktopTray("Vibelution", "部分运行时尚未停止，退出未完成。请稍后重试。", "info");
            }
          }, deadline, "desktop shell exit");
        } finally {
          if (assistantStop) {
            await withDesktopShellExitTimeout(assistantStop, deadline, "stop personal assistant").catch(() => undefined);
          }
          deadline.dispose();
          if (!shutdownApproved) presentation.restore();
          // A cancelled exit releases only leases whose host is still live;
          // once the assistant stop ran, the committed gates belong to the
          // recovery below, not to a blocked release replay.
          if (!shutdownApproved && assistantGuard.lease && !assistantStop)
            void assistantGuard.lease.release().catch(() => undefined);
          if (!shutdownApproved && assistantGuard.deferred && !assistantStop)
            void assistantGuard.deferred.release().catch(() => undefined);
          // The exit was cancelled after its assistant stage already stopped
          // the resident assistant (both the deferred and the serial stop abort
          // this controller). Without this recovery the shell keeps a host
          // whose sealed admission refuses every later start forever.
          if (!shutdownApproved && launcherAssistantStartupAbort.signal.aborted) {
            void resumeLauncherAssistantAfterCancelledExit();
          }
        }
      },
      onApprovedFailure: async (_decision, error) => {
        const message = error instanceof Error ? error.message : String(error);
        console.warn(message);
        recordSupervisorEventFallbackLocally({
          eventCode: "electron.desktop_shell.exit_blocked_stop_failed",
          message: "Desktop shell exit was cancelled because managed processes did not stop within budget.",
          fields: { closeReason, error: message.slice(0, 500), failOpen: false }
        });
        pendingWorkbenchCloseAck = null;
        notifyDesktopTray("Vibelution", "退出尚未完成，可再次选择退出重试。", "info");
      }
    });
  });
}

function notifyDesktopTray(title: string, body: string, type: "info" | "warning" = "info"): void {
  if (Notification.isSupported()) {
    new Notification({ title, body, silent: type === "info" }).show();
    return;
  }
  void dialog
    .showMessageBox({
      type,
      title,
      message: body,
      buttons: ["确定"],
      defaultId: 0,
      noLink: true
    })
    .catch((error: unknown) => {
      console.warn(error instanceof Error ? error.message : String(error));
    });
}

async function resolveTrayLauncherControlContext(): Promise<DesktopActionLoopContext> {
  if (launcherBootstrap === null) {
    throw new Error("Launcher backend is not available.");
  }
  return resolveDesktopActionLoopContext(launcherBootstrap);
}

async function resolveTrayControlContextOrLoopback(): Promise<{
  launcherOrigin: string;
  controlToken: string;
}> {
  try {
    return await resolveTrayLauncherControlContext();
  } catch {
    return {
      launcherOrigin: resolveWorkbenchUrl(desktopEnvironment(), launcherBootstrap?.workbenchUrl),
      controlToken: ""
    };
  }
}

async function resolveInterruptedActiveWork(): Promise<{ count: number; items: Record<string, unknown>[] }> {
  const bootstrap = launcherBootstrap;
  if (bootstrap === null) {
    return { count: 0, items: [] };
  }
  try {
    const status = await withDesktopShellExitTimeout(
      async (signal) => {
        const context = await resolveDesktopActionLoopContext(bootstrap, { signal });
        return await fetchLauncherActiveWorkStatus({ ...context, signal });
      },
      ACTIVE_WORK_STATUS_TIMEOUT_MS,
      "resolve launcher active work for tray force action"
    );
    return status.state === "active"
      ? { count: status.count ?? status.items?.length ?? 0, items: status.items ?? [] }
      : { count: 0, items: [] };
  } catch {
    return { count: 0, items: [] };
  }
}

async function recordTrayForceInterruptEvidence(eventCode: string, message: string, fields: Record<string, string | number | boolean>): Promise<void> {
  await recordElectronSupervisorEvent(launcherBootstrap, {
    eventCode,
    message,
    fields: {
      activeWorkPolicy: "FORCE_INTERRUPT",
      ...fields
    }
  }).catch(() => undefined);
}

async function stopAllManagedRuntimeTrees(): Promise<void> {
  await stopMainRuntimeForApprovedShutdown(true);
  await stopIsolatedInstancesForApprovedShutdown(true);
  await stopOwnedPythonLauncherService();
  const provider = windowProvider;
  if (provider !== null) {
    try {
      await provider.approveWorkbenchCloseOnce();
    } catch (error: unknown) {
      console.warn(error instanceof Error ? error.message : String(error));
    }
  }
}

async function restartLauncherToLatestBuild(
  interruptActiveWork = true,
  operationToRestore = "open",
  options: { shellKind?: "packaged" | "unpackaged"; forceRefresh?: boolean; launchRequest?: MainLineLaunchRequest; review?: UpdateReview | null } = {}
): Promise<OrchestratedLifecycleResult> {
  // A manual update can overlap an automatic freshness refresh. Both callers
  // observe the same preparation/result rather than reporting a false failure.
  const shellKind = options.shellKind ?? (app.isPackaged ? "packaged" : "unpackaged");
  const existing = shellRefreshRequest;
  const compatibleOperation = existing !== null && (operationToRestore === existing.operationToRestore
    || (operationToRestore === "open" && ["start", "restart", "rebuild-and-start"].includes(existing.operationToRestore)));
  if (!options.launchRequest && existing !== null && compatibleOperation && shellKind === existing.shellKind) return await existing.result;
  if (shellRefreshInFlight) {
    return {
      schemaVersion: 1,
      accepted: false,
      operation: "restart-latest-shell",
      code: "launcher_update_in_progress",
      message: "桌面壳已经在更新，请稍候。"
    };
  }
  shellRefreshInFlight = true;
  launcherUpdateProgress = { phase: "checking", startedAt: Date.now() };
  const request = {
    result: performLauncherUpdate(interruptActiveWork, operationToRestore, { ...options, shellKind }),
    operationToRestore,
    shellKind,
  };
  shellRefreshRequest = request;
  try {
    return await request.result;
  } finally {
    // Only share the live transaction. Never cache an accepted result after
    // handoff: later exit failures must not replay an old acceptance forever.
    if (shellRefreshRequest === request) shellRefreshRequest = null;
  }

}

async function performLauncherUpdate(
  interruptActiveWork: boolean,
  operationToRestore: string,
  options: { shellKind?: "packaged" | "unpackaged"; forceRefresh?: boolean; launchRequest?: MainLineLaunchRequest; review?: UpdateReview | null }
): Promise<OrchestratedLifecycleResult> {
  try {
    const retryBusyAdmission = !interruptActiveWork && options.launchRequest !== undefined;
    const result = await executeLauncherUpdate({
      interruptActiveWork,
      onPhase: (phase) => {
        if (launcherUpdateProgress) launcherUpdateProgress = { ...launcherUpdateProgress, phase };
      },
      activeWork: () => resolveLauncherUpdateActiveWork(true),
      review: options.review,
      readHead: () => readOnlyGitText(createDesktopPathsForApp().workspaceRoot, ["rev-parse", "HEAD"]),
      ...(!interruptActiveWork ? {
        acquireShutdownGuard: () => acquireResidentAssistantShutdownGuard(undefined, retryBusyAdmission),
        retryBusyAdmission
      } : {}),
      prepare: () => ensureLatestLauncher({
        workspaceRoot: createDesktopPathsForApp().workspaceRoot,
        pythonPath: desktopPythonPath(),
        shellKind: options.shellKind ?? (app.isPackaged ? "packaged" : "unpackaged"),
        onProgress: (phase) => {
          if (launcherUpdateProgress) launcherUpdateProgress = { ...launcherUpdateProgress, phase };
        }
      }),
      stopWorkspaces: async () => {
        // Each task owner must confirm saved state before replacement.
        await stopMainRuntimeForApprovedShutdown(interruptActiveWork, undefined, "launcher");
        await stopIsolatedInstancesForApprovedShutdown(interruptActiveWork);
      },
      scheduleReplacement: async () => {
        options.launchRequest?.receipt.handoff(operationToRestore);
        await scheduleCurrentDesktopShellRefresh(operationToRestore, {
        // Only an explicit operator update may bypass the refresh cooldown.
        // Automatic freshness refreshes keep force off, so a repeatedly
        // failing rebuild cannot keep clearing its own cooldown and
        // re-stopping the workspace.
        force: options.forceRefresh !== false,
        // Callers that need a real promotion (rebuild-and-start) force the
        // packaged helper path; everyone else keeps the current shell kind.
        shellKind: options.shellKind ?? (app.isPackaged ? "packaged" : "unpackaged"),
        ...(options.launchRequest ? { launchRequest: options.launchRequest } : {})
      }); }
    });
    if (!result.accepted) {
      shellRefreshInFlight = false;
      launcherUpdateProgress = null;
      return result;
    }
    shutdownApproved = true;
    setTimeout(() => { void exitDesktopShellProcess().catch(() => console.warn("ASSISTANT_STOP_FAILED")); }, 250);
    return result;
  } catch (error: unknown) {
    shellRefreshInFlight = false;
    launcherUpdateProgress = null;
    throw error;
  }
}

async function resolveLauncherUpdateActiveWork(refreshBranches = false) {
  try {
    // Update admission runs this check twice (before and after preparation).
    // A full branch/residual refresh costs seconds, and preparation now takes
    // about a second, so a second identical refresh only delays the stop.
    // Reuse the periodic snapshot unless it is genuinely stale.
    if (refreshBranches && launcherStateStore.snapshotAgeMs() > LAUNCHER_UPDATE_GUARD_SNAPSHOT_MAX_AGE_MS) {
      await launcherStateStore.refresh("launcher_update_guard");
    }
    // The canonical active-work projection is enough for admission. Full
    // status also walks every residual process, which adds seconds without
    // changing the answer.
    const { status: main } = await readMainWorkbenchActiveWork();
    return combineUpdateImpact(combineLauncherActiveWorkStatus(main, launcherStateStore.projectBranchInstances()),
      await residentAssistantActiveWork());
  } catch {
    return { state: "unknown" as const, message: "Launcher task status is unavailable." };
  }
}

async function readMainWorkbenchActiveWork(signal?: AbortSignal): Promise<{ status: ActiveWorkStatus; payload: Record<string, unknown> }> {
  const raw = await orchestrateLauncherApi("active-work", { schemaVersion: 1, path: "active-work" }, signal);
  const payload = typeof raw === "object" && raw !== null ? raw as Record<string, unknown> : {};
  return { status: activeWorkStatusFromLauncherStatus(payload), payload };
}

async function listMainWorkbenchActiveWork(signal?: AbortSignal): Promise<WorkbenchActiveWork> {
  const { status, payload } = await readMainWorkbenchActiveWork(signal);
  const items = status.items ?? [];
  if (status.state !== "idle" && (status.state !== "active" || !items.length)) {
    throw new Error("暂时无法确认是否有进行中的任务，已取消操作。");
  }
  const owners = (payload.lifecycleProof as { recoverableChatTurnOwners?: unknown } | undefined)?.recoverableChatTurnOwners;
  return {
    activeWorkRuns: status.state === "idle" ? [] : items.map(item => ({
      kind: String(item.kind ?? ""),
      runId: String(item.runId ?? ""),
      status: String(item.status ?? ""),
      sessionId: String(item.sessionId ?? "")
    })),
    recoverableChatTurnOwners: Array.isArray(owners) ? owners.flatMap((item: unknown) => {
      if (typeof item !== "object" || item === null) return [];
      const { runId, ownerPid, ownerCreateTime } = item as Record<string, unknown>;
      return typeof runId === "string" && runId.length > 0
        && typeof ownerPid === "number" && Number.isSafeInteger(ownerPid) && ownerPid > 0
        && typeof ownerCreateTime === "number" && Number.isFinite(ownerCreateTime) && ownerCreateTime > 0
        ? [{ runId, ownerPid, ownerCreateTime }] : [];
    }) : []
  };
}

// Update admission rechecks active work right after preparation. Preparation
// now takes about a second, so a full branch/residual refresh between the two
// checks only delays the stop. Instance changes refresh the store through the
// file watcher, so reuse the periodic snapshot unless it is genuinely old.
const LAUNCHER_UPDATE_GUARD_SNAPSHOT_MAX_AGE_MS = 300_000;

// Keep the guard's verdict and totals authoritative. Only project counts, never
// task contents, workspace paths or process identifiers, into the update UI.
type UpdateWorkspace = ActiveWorkStatus & { workbench?: number; branches?: number };

function combineUpdateImpact(workspace: UpdateWorkspace, assistant: ActiveWorkStatus) {
  const result = combineAssistantActiveWork(workspace, assistant);
  return { ...result, researchUnavailable: workspace.researchUnavailable, scopes: {
    workbench: workspace.workbench ?? null,
    branches: workspace.branches ?? null,
    assistant: assistant.state === "idle" ? 0 : assistant.state === "active" ? assistant.count ?? 1 : null,
  } };
}

function combineLauncherActiveWorkStatus(main: ActiveWorkStatus, branchInstances: unknown): UpdateWorkspace {
  if (main.state === "unknown") return main;
  const records = parseBranchInstanceRecords(branchInstances);
  const rows = (branchInstances as { items?: unknown } | null)?.items;
  const observed = Array.isArray(rows) && rows.length === records.length
    && rows.every(row => typeof row?.alive === "boolean" && (!row.alive || row.current === true || (typeof row.path === "string" && row.path.trim())));
  const slots = records.filter((item) => !item.current && item.path && item.alive);
  const isolated = slots.flatMap((slot) => listActiveWorkRuns(slot.path));
  const count = (main.count ?? 0) + isolated.length;
  return { state: count ? "active" : "idle", message: "", count,
    workbench: main.state === "idle" ? 0 : main.count, branches: observed ? isolated.length : undefined,
    items: [...(main.items ?? []), ...isolated].slice(0, 8) };
}

function launcherActiveWorkFromSnapshot(): UpdateWorkspace {
  try {
    const status = launcherStateStore.projectStatus();
    const main = activeWorkStatusFromLauncherStatus(
      typeof status === "object" && status !== null ? status as Record<string, unknown> : {}
    );
    return combineLauncherActiveWorkStatus(main, launcherStateStore.projectBranchInstances());
  } catch {
    return { state: "unknown", message: "Launcher task status is unavailable." };
  }
}

const LAUNCHER_FRESHNESS_SNAPSHOT_MAX_AGE_MS = 60_000;

function launcherFreshnessObservationIdentity(): string {
  return JSON.stringify([createDesktopPathsForApp().workspaceRoot, launcherStateStore.observationEpoch()]);
}

function launcherFreshnessObservationRecent(observedAtMs: number, nowMs: number): boolean {
  const age = nowMs - observedAtMs;
  return Number.isFinite(age) && age >= 0 && age <= LAUNCHER_FRESHNESS_SNAPSHOT_MAX_AGE_MS;
}

function launcherFreshnessSnapshotUsable(snapshot: LauncherStateSnapshotV1, rawFreshness: unknown, nowMs: number): boolean {
  if (snapshot.freshness !== "fresh") return false;
  if (typeof rawFreshness !== "object" || rawFreshness === null) return false;
  if (!launcherBuildCandidateObservation || launcherBuildCandidateObservation.identity !== launcherFreshnessObservationIdentity()
    || !launcherFreshnessObservationRecent(launcherBuildCandidateObservation.observedAtMs, nowMs)) return false;
  const observation = launcherStateStore.projectFreshnessObservation();
  if (!observation?.valid || observation.epoch !== launcherStateStore.observationEpoch()
    || !launcherFreshnessObservationRecent(observation.observedAtMs, nowMs)) return false;
  return !app.isPackaged || Boolean(lastKnownDesktopShellObservation
    && lastKnownDesktopShellObservation.identity === launcherFreshnessObservationIdentity()
    && launcherFreshnessObservationRecent(lastKnownDesktopShellObservation.observedAtMs, nowMs));
}

const observeLauncherFreshness = createLauncherFreshnessObservation(launcherFreshnessObservationIdentity, async () => {
  const observedAtMs = Date.now();
  const identity = launcherFreshnessObservationIdentity();
  const [rawResult, shellResult, activeWorkResult] = await Promise.allSettled([
    orchestrateLauncherApi(`freshness?shellKind=${app.isPackaged ? "packaged" : "unpackaged"}`, { schemaVersion: 1, path: "freshness" }),
    app.isPackaged ? inspectCurrentDesktopShell() : Promise.resolve(undefined),
    resolveLauncherUpdateActiveWork()
  ]);
  recordSupervisorEventFallbackLocally({
    eventCode: "electron.launcher.version_observation",
    message: "Launcher version inputs inspected.",
    fields: { durationMs: Date.now() - observedAtMs, sourceOk: rawResult.status === "fulfilled",
      shellReadOk: shellResult.status === "fulfilled",
      taskState: activeWorkResult.status === "fulfilled" ? activeWorkResult.value.state : "unknown" }
  });
  return { rawResult, shellResult, activeWorkResult, observedAtMs, identity };
});

type FrontendPrewarmState = {
  identity: string;
  startedAt: number;
  promise: Promise<void>;
};

const FRONTEND_PREWARM_RETRY_MS = 5 * 60_000;
let frontendPrewarm: FrontendPrewarmState | null = null;
let frontendPrewarmReady: string | null = null;
let frontendPrewarmFailure: { identity: string; at: number } | null = null;

/**
 * Build the pending frontend release while the current window is still fully
 * usable. This only publishes an immutable release; it never stops the
 * workbench or replaces the shell. The update banner's eventual restart then
 * reuses that release instead of paying for the whole build inside the click.
 */
function scheduleFrontendPrewarm(freshness: Record<string, unknown>): void {
  if (shellRefreshInFlight || shutdownApproved || frontendPrewarm !== null) return;
  if (freshness.updateInProgress === true || freshness.updateAvailable !== true) return;
  // A ready build needs no preparation; a "not_built" or unknown pending build
  // is the only shape that can make the next restart wait for compilation.
  if (freshness.availableBuildState === "ready") return;
  const head = String(freshness.diskHeadCommit ?? freshness.diskHeadShort ?? freshness.headCommit ?? "").trim() || "pending";
  const available = freshness.availableBuild as { id?: unknown } | null | undefined;
  const identity = `${head}:${String(available?.id ?? "")}`;
  if (frontendPrewarmReady === identity) return;
  const failed = frontendPrewarmFailure;
  if (failed?.identity === identity && Date.now() - failed.at < FRONTEND_PREWARM_RETRY_MS) return;
  const pythonPath = desktopPythonPath();
  if (!pythonPath) return;
  const state: FrontendPrewarmState = {
    identity,
    startedAt: Date.now(),
    promise: Promise.resolve()
  };
  recordSupervisorEventFallbackLocally({
    eventCode: "electron.launcher.frontend_prewarm.started",
    message: "Preparing the pending frontend release in the background.",
    fields: { head }
  });
  state.promise = (async () => {
    let detail = "";
    try {
      await ensureFrontendRelease({
        workspaceRoot: createDesktopPathsForApp().workspaceRoot,
        pythonPath,
        // Background preparation must not compete at normal priority with the
        // chat turn or tool run the user is still using.
        env: { ...process.env, VIBELUTION_FRONTEND_BUILD_LOW_PRIORITY: "1" }
      });
      frontendPrewarmReady = identity;
      frontendPrewarmFailure = null;
    } catch (error: unknown) {
      // The explicit update still retries with visible failure reporting.
      detail = error instanceof Error ? error.message.slice(0, 200) : String(error).slice(0, 200);
      frontendPrewarmFailure = { identity, at: Date.now() };
    } finally {
      recordSupervisorEventFallbackLocally({
        eventCode: "electron.launcher.frontend_prewarm.settled",
        message: "Background frontend preparation settled.",
        fields: { head, durationMs: Date.now() - state.startedAt, ok: detail === "", detail }
      });
      if (frontendPrewarm === state) frontendPrewarm = null;
    }
  })();
  frontendPrewarm = state;
}

async function currentLauncherUpdateFreshness(): Promise<Record<string, unknown>> {
  const freshness = await computeLauncherUpdateFreshness();
  scheduleFrontendPrewarm(freshness);
  if (freshness.updateInProgress) return freshness;
  return withLauncherReleaseNotes(createDesktopPathsForApp().workspaceRoot, freshness);
}

async function computeLauncherUpdateFreshness(): Promise<Record<string, unknown>> {
  // Phase reads must not wait behind version inspection, build locks or a
  // shutting-down assistant. Cached versions here are display-only; update
  // admission still performs its own checks in executeLauncherUpdate.
  if (shellRefreshInFlight) {
    const cached = launcherBuildCandidateObservation;
    return projectLauncherUpdateFreshness({
      raw: cached?.identity === launcherFreshnessObservationIdentity() ? cached.raw : {},
      runningBuild: runningLauncherBuild,
      packaged: app.isPackaged,
      activeWork: { state: "unknown", message: "" },
      updating: true,
      progress: launcherUpdateProgress
    });
  }
  const snapshot = launcherStateStore.snapshot();
  const snapshotRawFreshness = launcherStateStore.projectFreshness();
  if (launcherFreshnessSnapshotUsable(snapshot, snapshotRawFreshness, Date.now())) {
    const snapshotIdentity = launcherFreshnessObservationIdentity();
    const assistant = await residentAssistantActiveWork();
    if (snapshotIdentity === launcherFreshnessObservationIdentity()
      && launcherFreshnessSnapshotUsable(snapshot, snapshotRawFreshness, Date.now())) {
      return projectLauncherUpdateFreshness({
        raw: { ...snapshotRawFreshness as Record<string, unknown>,
          availableBuild: launcherBuildCandidateObservation?.raw.availableBuild,
          availableBuildState: launcherBuildCandidateObservation?.raw.availableBuildState },
        runningBuild: runningLauncherBuild,
        shell: app.isPackaged ? lastKnownDesktopShell : undefined,
        activeWork: combineUpdateImpact(launcherActiveWorkFromSnapshot(), assistant),
        packaged: app.isPackaged,
        updating: shellRefreshInFlight,
        progress: launcherUpdateProgress
      });
    }
  }
  const { rawResult, shellResult, activeWorkResult, observedAtMs, identity } = await observeLauncherFreshness();
  if (identity !== launcherFreshnessObservationIdentity()) {
    throw new Error("Launcher version changed during inspection. Check again.");
  }
  let displayShell = lastKnownDesktopShell;
  if (app.isPackaged) {
    const inspected = shellResult.status === "fulfilled" ? shellResult.value : undefined;
    lastKnownDesktopShell = retainKnownDesktopShell(lastKnownDesktopShell, inspected);
    if (inspected && lastKnownDesktopShell === inspected) {
      lastKnownDesktopShellObservation = { identity, observedAtMs };
      displayShell = inspected;
    } else {
      lastKnownDesktopShellObservation = undefined;
      displayShell = lastKnownDesktopShell ? { ...lastKnownDesktopShell,
        currentElectronTree: "", reason: inspected?.reason ?? "inspection_failed" } : undefined;
    }
  }
  if (rawResult.status !== "fulfilled") {
    throw rawResult.reason;
  }
  if (rawResult.value && typeof rawResult.value === "object" && !Array.isArray(rawResult.value)) {
    launcherBuildCandidateObservation = { identity, observedAtMs, raw: rawResult.value as Record<string, unknown> };
  }
  const activeWork = activeWorkResult.status === "fulfilled"
    ? activeWorkResult.value
    : { state: "unknown" as const, message: "Launcher task status is unavailable." };
  return projectLauncherUpdateFreshness({
    raw: rawResult.value,
    runningBuild: runningLauncherBuild,
    shell: app.isPackaged ? displayShell : undefined,
    activeWork,
    packaged: app.isPackaged,
    updating: shellRefreshInFlight,
    progress: launcherUpdateProgress
  });
}

/**
 * A shell restart must not silently demote the user to a tray-only shell.
 * `app.relaunch()` replays the original argv, so a restart that started from a
 * tray-only launch stays tray-only even when the user had the Workbench open.
 * Read the intent from the live window observation at the moment of restart.
 */
function workbenchIntentAtShellRestart(): boolean {
  if (pendingOpenWorkbenchRequest) return true;
  try {
    return windowProvider?.snapshot().workbench.open === true;
  } catch {
    // Observation only: an unreadable snapshot must not block a restart.
    return false;
  }
}

async function exitAndRelaunchLauncherShell(options: { forceShellRefresh?: boolean } = {}): Promise<void> {
  const forceRefresh = options.forceShellRefresh === true;
  let launchBlocking = false;
  if (app.isPackaged) {
    try {
      launchBlocking = (await inspectCurrentDesktopShell()).launchBlocking;
    } catch {
      launchBlocking = false;
    }
  }
  const decision = decideLauncherShellRestart({
    isPackaged: app.isPackaged,
    launchBlocking,
    forceRefresh
  });
  // Capture the intent before any teardown clears the window observation.
  const relaunchArgs = buildShellRelaunchArgs({
    argv: process.argv.slice(1),
    restoreWorkbench: workbenchIntentAtShellRestart()
  });
  if (decision === "rebuild-and-exit") {
    shellRefreshInFlight = true;
    try {
      // The replacement shell must restore the workbench, not only the tray:
      // carry the start lifecycle so the new shell brings the backend up.
      await scheduleCurrentDesktopShellRefresh("start", { force: forceRefresh });
    } catch (error: unknown) {
      shellRefreshInFlight = false;
      const detail = error instanceof Error ? error.message : String(error);
      notifyDesktopTray("Vibelution", `无法安排桌面壳更新，继续使用当前壳重启：${detail.slice(0, 220)}`, "warning");
      app.relaunch({ args: relaunchArgs });
      shutdownApproved = true;
      await exitDesktopShellProcess();
      return;
    }
    shutdownApproved = true;
    await exitDesktopShellProcess();
    return;
  }
  if (decision === "ensure-and-relaunch") {
    notifyDesktopTray("Vibelution", "正在构建最新 Launcher…");
    try {
      const pythonPath = desktopPythonPath();
      if (!pythonPath) {
        throw new Error("VIBELUTION_PYTHON_PATH or PYTHON is required to ensure the latest launcher");
      }
      await ensureLatestLauncher({
        workspaceRoot: createDesktopPathsForApp().workspaceRoot,
        pythonPath
      });
      // Preparation never replaces a loaded native addon. The same refresh
      // helper as the update button waits for this Electron owner to exit.
      shellRefreshInFlight = true;
      await scheduleCurrentDesktopShellRefresh("start", { force: true, shellKind: "unpackaged" });
      shutdownApproved = true;
      await exitDesktopShellProcess();
      return;
    } catch (error: unknown) {
      shellRefreshInFlight = false;
      const detail = error instanceof Error ? error.message : String(error);
      notifyDesktopTray("Vibelution", `无法重建最新前端，仍将重启当前壳：${detail.slice(0, 220)}`, "warning");
    }
  }
  app.relaunch({ args: relaunchArgs });
  shutdownApproved = true;
  await exitDesktopShellProcess();
}

async function runTrayRestartLauncher(): Promise<void> {
  if (trayRestartLauncherInFlight || trayRestartAllInFlight || trayQuitAllInFlight || shellRefreshInFlight) {
    notifyDesktopTray("Vibelution", "已有托盘操作进行中，请稍候。", "warning");
    return;
  }
  trayRestartLauncherInFlight = true;
  const paths = createDesktopPathsForApp();
  try {
    const interruptedActiveWork = ACTIVE_WORK_POLICY_FORCE_INTERRUPT
      ? await resolveInterruptedActiveWork()
      : { count: 0, items: [] };
    const interruptedActiveWorkCount = interruptedActiveWork.count;
    if (interruptedActiveWorkCount > 0) {
      await recordTrayForceInterruptEvidence("electron.tray.restart_launcher.force_interrupt", "Tray restart-launcher proceeding while active work was present.", {
        interruptedActiveWorkCount,
        interruptedActiveWorkItems: JSON.stringify(interruptedActiveWork.items)
      });
    }
    clearTrayRestartAllPending(paths.workspaceRoot);
    notifyDesktopTray("Vibelution", "正在全部停止并启动最新 Launcher…");
    await stopAllManagedRuntimeTrees();
    await exitAndRelaunchLauncherShell({ forceShellRefresh: true });
  } catch (error: unknown) {
    const detail = error instanceof Error ? error.message : String(error);
    if (isForceLifecycleAuthorizationDenied(error)) {
      notifyDesktopTray("Vibelution", "已取消全部停止，当前窗口、运行时和任务均保留。", "info");
      return;
    }
    notifyDesktopTray("Vibelution", `全部停止并启动最新 Launcher 失败：${detail.slice(0, 220)}`, "warning");
  } finally {
    trayRestartLauncherInFlight = false;
  }
}

async function restoreTrayRestartAllPending(workspaceRoot: string): Promise<TrayRestartAllRestoreResult> {
  const pending = readTrayRestartAllPending(workspaceRoot);
  if (pending === null) {
    return { restored: [], failed: [], skipped: [] };
  }
  clearTrayRestartAllPending(workspaceRoot);
  const result: TrayRestartAllRestoreResult = { restored: [], failed: [], skipped: [] };
  if (!pending.instanceIds.length) {
    return result;
  }
  for (const instanceId of pending.instanceIds) {
    try {
      if (instanceId === "main") {
        const lifecycle = await orchestrateLauncherLifecycle("start", {
          schemaVersion: 1,
          path: "tray-restart-all-restore"
        });
        if (!lifecycle.accepted) {
          result.failed.push({
            instanceId,
            message: String(lifecycle.message || lifecycle.code || "main 启动未受理")
          });
          continue;
        }
      } else {
        const branch = await orchestrateBranchInstanceLifecycle("start", {
          schemaVersion: 1,
          path: "branch-instances/start",
          init: {
            method: "POST",
            body: { instanceId }
          }
        });
        if (!branch.accepted) {
          result.failed.push({
            instanceId,
            message: String(branch.message || branch.code || "隔离实例启动未受理")
          });
          continue;
        }
      }
      result.restored.push(instanceId);
    } catch (error: unknown) {
      result.failed.push({
        instanceId,
        message: error instanceof Error ? error.message.slice(0, 220) : String(error)
      });
    }
  }
  await recordTrayForceInterruptEvidence("electron.tray.restart_all.restore", "Tray restart-all restore completed.", {
    restoredCount: result.restored.length,
    failedCount: result.failed.length,
    interruptedActiveWorkCount: pending.interruptedActiveWorkCount
  });
  return result;
}

async function maybeRestoreTrayRestartAllPending(): Promise<void> {
  const paths = createDesktopPathsForApp();
  const pending = readTrayRestartAllPending(paths.workspaceRoot);
  if (pending === null) {
    return;
  }
  const restore = await restoreTrayRestartAllPending(paths.workspaceRoot);
  notifyDesktopTray("Vibelution", summarizeTrayRestartAllRestore(restore), restore.failed.length ? "warning" : "info");
  if (restore.failed.length) {
    for (const failure of restore.failed.slice(0, 3)) {
      await recordTrayForceInterruptEvidence("electron.tray.restart_all.restore_failed", "Tray restart-all instance restore failed.", {
        instanceId: failure.instanceId,
        message: failure.message.slice(0, 220)
      });
    }
  }
  if (app.isPackaged) {
    try {
      const status = await inspectCurrentDesktopShell();
      if (status.stale) {
        notifyDesktopTray("Vibelution", `桌面壳更新后仍判定过期（${status.reason}），请查看 runtime 证据。`, "warning");
        await recordTrayForceInterruptEvidence("electron.tray.restart_all.post_refresh_stale", "Desktop shell remained stale after tray restart-all refresh.", {
          reason: status.reason
        });
      }
    } catch (error: unknown) {
      const detail = error instanceof Error ? error.message : String(error);
      notifyDesktopTray("Vibelution", `无法二次验证桌面壳版本：${detail.slice(0, 220)}`, "warning");
    }
  }
}

async function runTrayRestartAll(): Promise<void> {
  if (trayRestartAllInFlight || trayQuitAllInFlight || trayRestartLauncherInFlight || shellRefreshInFlight) {
    notifyDesktopTray("Vibelution", "已有托盘操作进行中，请稍候。", "warning");
    return;
  }
  trayRestartAllInFlight = true;
  const paths = createDesktopPathsForApp();
  try {
    const interruptedActiveWork = ACTIVE_WORK_POLICY_FORCE_INTERRUPT
      ? await resolveInterruptedActiveWork()
      : { count: 0, items: [] };
    const interruptedActiveWorkCount = interruptedActiveWork.count;
    if (interruptedActiveWorkCount > 0) {
      await recordTrayForceInterruptEvidence("electron.tray.restart_all.force_interrupt", "Tray restart-all proceeding while active work was present.", {
        interruptedActiveWorkCount,
        interruptedActiveWorkItems: JSON.stringify(interruptedActiveWork.items)
      });
    }
    let runningInstanceIds: string[] = [];
    try {
      const refreshed = await launcherStateStore.refresh("tray_restart_all_capture");
      runningInstanceIds = captureRunningInstanceIds(
        await fetchLauncherBranchInstances({
          ...(await resolveTrayControlContextOrLoopback()),
          requestTimeoutMs: 20_000
        })
      );
      runningInstanceIds = Array.from(new Set([
        ...runningInstanceIds,
        ...captureShutdownInstanceIds(refreshed.instances)
      ]));
    } catch (error: unknown) {
      const detail = error instanceof Error ? error.message : String(error);
      notifyDesktopTray("Vibelution", `无法读取运行集合，已取消全部重启：${detail.slice(0, 220)}`, "warning");
      return;
    }
    let stale = false;
    if (app.isPackaged) {
      try {
        stale = (await inspectCurrentDesktopShell()).stale;
      } catch (error: unknown) {
        const detail = error instanceof Error ? error.message : String(error);
        notifyDesktopTray("Vibelution", `检查桌面壳版本失败，继续使用当前壳：${detail.slice(0, 220)}`, "warning");
      }
    }
    writeTrayRestartAllPending(paths.workspaceRoot, {
      instanceIds: runningInstanceIds,
      interruptedActiveWorkCount,
      shellRefreshScheduled: false
    });
    notifyDesktopTray("Vibelution", "正在全部重启…");
    try {
      await stopAllManagedRuntimeTrees();
    } catch (error: unknown) {
      const detail = error instanceof Error ? error.message : String(error);
      clearTrayRestartAllPending(paths.workspaceRoot);
      if (isForceLifecycleAuthorizationDenied(error)) {
        notifyDesktopTray("Vibelution", "已取消全部重启，当前窗口、运行时和任务均保留。", "info");
      } else {
        notifyDesktopTray("Vibelution", `全部重启未完成：${detail.slice(0, 220)}`, "warning");
      }
      return;
    }
    if (app.isPackaged && stale) {
      shellRefreshInFlight = true;
      writeTrayRestartAllPending(paths.workspaceRoot, {
        instanceIds: runningInstanceIds,
        interruptedActiveWorkCount,
        shellRefreshScheduled: true
      });
      try {
        await scheduleCurrentDesktopShellRefresh("start", { force: true });
      } catch (error: unknown) {
        shellRefreshInFlight = false;
        const detail = error instanceof Error ? error.message : String(error);
        notifyDesktopTray("Vibelution", `无法安排桌面壳更新：${detail.slice(0, 220)}`, "warning");
        clearTrayRestartAllPending(paths.workspaceRoot);
        return;
      }
      shutdownApproved = true;
      await exitDesktopShellProcess();
      return;
    }
    await exitAndRelaunchLauncherShell({ forceShellRefresh: true });
  } finally {
    trayRestartAllInFlight = false;
  }
}



/**
 * Observe already-open workbench windows for backend liveness. The window-open
 * gate only protects the moment a window is created; once a backend dies under
 * an open window nothing else reloads it onto a recovered backend, which is
 * exactly the frozen-window incident this loop closes. Pure observation plus
 * window reload — it never touches backend processes or the lifecycle
 * coordinator, and only loopback HTTP(S) workbench origins are ever probed.
 */
function startWorkbenchBackendWatchdogLoop(): void {
  if (workbenchBackendWatchdog !== null) {
    return;
  }
  workbenchBackendWatchdog = startWorkbenchBackendWatchdog({
    listWindows: () =>
      BrowserWindow.getAllWindows().map((window) => ({
        id: window.id,
        getUrl: () => window.webContents.getURL(),
        isDestroyed: () => window.isDestroyed(),
        reload: () => window.webContents.reload(),
        getTitle: () => window.getTitle(),
        setTitle: (title: string) => window.setTitle(title)
      })),
    log: (event) => {
      if (event.kind === "tick-error") {
        console.warn(event.message);
        return;
      }
      void recordElectronSupervisorEvent(launcherBootstrap, {
        eventCode:
          event.kind === "origin-degraded"
            ? "electron.workbench_backend_watchdog.degraded"
            : "electron.workbench_backend_watchdog.recovered",
        message:
          event.kind === "origin-degraded"
            ? "Workbench backend origin stopped answering; windows marked offline."
            : "Workbench backend origin answered again; matching windows reloaded.",
        fields: { origin: event.origin }
      });
    }
  });
}

function stopWorkbenchBackendWatchdogLoop(): void {
  workbenchBackendWatchdog?.dispose();
  workbenchBackendWatchdog = null;
}

function startPeriodicShellFreshnessWatch(): void {
  if (periodicShellFreshnessTimer !== null) {
    return;
  }
  periodicShellFreshnessTimer = setInterval(() => {
    void (async () => {
      if (
        !shouldProbePeriodicDesktopShell({
          isPackaged: app.isPackaged,
          smoke: desktopCliArgs.smoke,
          workbenchCloseCanary: desktopCliArgs.workbenchCloseCanary,
          refreshInFlight: shellRefreshInFlight || trayRestartAllInFlight || trayQuitAllInFlight || trayRestartLauncherInFlight,
          shutdownApproved
        })
      ) {
        return;
      }
      let status: DesktopShellStatus | null = null;
      try {
        status = await inspectCurrentDesktopShell();
      } catch {
        return;
      }
      if (!status.stale) {
        periodicAdvisoryStaleNotified = false;
      }
      const decision = decidePeriodicDesktopShellRefresh({
        isPackaged: app.isPackaged,
        smoke: desktopCliArgs.smoke,
        workbenchCloseCanary: desktopCliArgs.workbenchCloseCanary,
        stale: status.stale,
        launchBlocking: status.launchBlocking,
        refreshInFlight: shellRefreshInFlight || trayRestartAllInFlight || trayQuitAllInFlight || trayRestartLauncherInFlight,
        shutdownApproved,
        refreshBlocked: status.refreshBlocked
      });
      if (decision === "advisory") {
        // Advisory staleness keeps serving windows from a usable frontend
        // release; a periodic probe must never stop the workspace for it.
        if (!periodicAdvisoryStaleNotified) {
          periodicAdvisoryStaleNotified = true;
          console.warn(
            `periodic shell probe: advisory staleness (${status.reason || "unknown"}); automatic shell replacement stays disabled`
          );
          notifyDesktopTray(
            "Vibelution",
            "桌面壳落后但当前窗口仍可用，已跳过自动更换；可在启动器面板手动更新。",
            "info"
          );
        }
        // Converge the workspace active release in the background so the
        // next launcher window observes current source without an operator
        // update. Debounced and idempotent per BuildKey; failure only logs.
        scheduleAdvisoryFrontendEnsure(status);
        return;
      }
      if (decision !== "refresh") {
        return;
      }
      await refreshPackagedDesktopShellIfStale("start");
    })().catch((error: unknown) => {
      console.warn(error instanceof Error ? error.message : String(error));
    });
  }, PERIODIC_SHELL_FRESHNESS_MS);
  void periodicShellFreshnessTimer;
}

function scheduleAdvisoryFrontendEnsure(status: DesktopShellStatus): void {
  if (advisoryFrontendEnsure === null) {
    advisoryFrontendEnsure = createAdvisoryFrontendEnsureScheduler({
      // Same ensure chain as a lifecycle start: the build gate publishes
      // `building` to the launcher window and ensure-frontend-build serializes
      // through the Python build lock, so a concurrent start reuses the result.
      run: () => runWithFrontendBuildGate(
        "main",
        { operation: "advisory-ensure", notify: () => updateLauncherWindowTruth() },
        () => {
          const pythonPath = desktopPythonPath();
          if (!pythonPath) {
            throw new Error("VIBELUTION_PYTHON_PATH or PYTHON is required to ensure the frontend release");
          }
          return ensureFrontendRelease({ workspaceRoot: createDesktopPathsForApp().workspaceRoot, pythonPath });
        }
      ),
      onEvent: (event) => {
        const detail = `advisory frontend ensure (${event.reason || "unknown"}, ${event.buildKey.slice(0, 12)})`;
        if (event.kind === "failed") {
          console.warn(`${detail}: failed: ${event.error.slice(0, 300)}`);
        } else if (event.kind === "completed") {
          console.warn(`${detail}: ${event.rebuilt ? "rebuilt" : event.skipped ? "already current" : "completed"}`);
        } else if (event.kind === "scheduled") {
          console.warn(`${detail}: scheduled in ${event.delayMs}ms`);
        }
      }
    });
  }
  advisoryFrontendEnsure.schedule({ buildKey: advisoryFrontendEnsureKey(status), reason: status.reason });
}

async function runTrayBranchInstance(operation: string, instanceId: string, label: string): Promise<void> {
  try {
    await orchestrateBranchInstanceLifecycle(operation, {
      schemaVersion: 1,
      path: `branch-instances/${operation}`,
      init: {
        method: "POST",
        body: { instanceId }
      }
    });
    notifyDesktopTray("Vibelution", `${label}请求已发送。`);
  } catch (error: unknown) {
    const detail = error instanceof Error ? error.message : String(error);
    notifyDesktopTray("Vibelution", `${label}失败：${detail.slice(0, 300)}`, "warning");
  }
}

async function runTrayStopAll(): Promise<void> {
  if (trayQuitAllInFlight) return;
  if (trayRestartAllInFlight || trayRestartLauncherInFlight) {
    notifyDesktopTray("Vibelution", "正在完成重启，请稍后退出。", "info");
    return;
  }
  trayQuitAllInFlight = true;
  try {
    await requestDesktopShellExit("desktop_shell_quit", true);
  } catch (error: unknown) {
    console.warn(error instanceof Error ? error.message : String(error));
  } finally {
    trayQuitAllInFlight = false;
  }
}

async function runTrayLifecycle(operation: WorkbenchLifecycleOperation, label: string): Promise<void> {
  try {
    await orchestrateLauncherLifecycle(operation, { schemaVersion: 1, path: operation });
    notifyDesktopTray("Vibelution", `${label}请求已发送。`);
  } catch (error: unknown) {
    const detail = error instanceof Error ? error.message : String(error);
    notifyDesktopTray("Vibelution", `${label}失败：${detail.slice(0, 300)}`, "warning");
  }
}

ipcMain.handle(IPC_CHANNELS.getVersion, (event) => {
  assertTrustedIpcSender(event, trustedIpcOrigins(event));
  return app.getVersion();
});

ipcMain.handle(IPC_CHANNELS.getDesktopShellSummary, (event) => {
  assertTrustedIpcSender(event, trustedIpcOrigins(event));
  return {
    schemaVersion: 1,
    provider: "electron",
    currentWindow: identifyDebugWindow(event.sender.getOSProcessId(), windowProvider?.snapshot() ?? null, windowProvider?.instanceWindowStates() ?? []),
    desktopSessionId: currentDesktopSessionId(launcherBootstrap),
    windows: windowProvider?.snapshot() ?? null,
    bootstrap: launcherBootstrap
      ? {
          mode: launcherBootstrap.mode,
          launcherBackendPid: launcherBootstrap.launcherBackendPid,
          protocolVersion: launcherBootstrap.protocolVersion,
          minDesktopProtocolVersion: launcherBootstrap.minDesktopProtocolVersion,
          maxDesktopProtocolVersion: launcherBootstrap.maxDesktopProtocolVersion,
          capabilities: launcherBootstrap.capabilities
        }
      : null
  };
});

ipcMain.handle(IPC_CHANNELS.focusWorkbenchWindow, async (event) => {
  assertTrustedIpcSender(event, trustedIpcOrigins());
  return await windowProvider?.focusWorkbench();
});

// Narrow verb behind the Launcher settings menu "模型连接" entry: ensure the
// managed Workbench window is open and load the fixed /config model-connection
// page, so model connectivity stays recoverable while the assistant is down.
// Only the Launcher control frame may call this and no path is accepted from
// the renderer — a compromised frame cannot aim the Workbench at another URL.
ipcMain.handle(IPC_CHANNELS.openWorkbenchConfig, async (event) => {
  if (!isTrustedLauncherControlFrame(event)) throw new Error("blocked launcher window sender");
  if (launcherBootstrap === null || windowProvider === null) {
    throw new Error("Launcher control plane is not ready.");
  }
  return await openWorkbenchAtCurrentLauncherUrl(createDesktopPathsForApp(), launcherBootstrap, windowProvider, { workbenchPath: "/config" });
});

// Narrow verb behind the PA human-attention toast click: surface and focus the
// resident assistant float only. It never provisions a window or native host —
// a false answer means "float absent" so the caller falls back to the
// workbench focus.
ipcMain.handle(IPC_CHANNELS.focusAssistantWindow, async (event) => {
  assertTrustedIpcSender(event, trustedIpcOrigins());
  return launcherAssistantWindow ? launcherAssistantWindow.focus() : false;
});

ipcMain.handle(IPC_CHANNELS.openConversationFromPet, async (event, rawSessionId: unknown) => {
  assertDesktopPetIpcSender(event);
  const sessionId = String(rawSessionId || "").trim();
  if (!/^[A-Za-z0-9._:-]{1,128}$/.test(sessionId)) {
    throw new Error("invalid desktop pet session id");
  }
  const provider = windowProvider;
  if (provider === null) {
    return { schemaVersion: 1, opened: false };
  }
  return await withProjectAdmission(() => registeredAdmissionRoot(createDesktopPathsForApp().workspaceRoot), async admission => {
  let state = await provider.focusWorkbench();
  admission?.check();
  if (!state.open) {
    const url = currentWorkbenchUrl || launcherBootstrap?.workbenchUrl;
    if (!url) {
      return { schemaVersion: 1, opened: false };
    }
    state = await provider.openOrFocusWorkbench(url);
  }
  const delivered = provider.sendToWorkbench(IPC_CHANNELS.conversationNotificationOpened, {
    schemaVersion: 1,
    sessionId,
  });
  return { schemaVersion: 1, opened: state.open && delivered };
  });
});

let activeDesktopPetWindowDrag: { senderId: number; drag: DesktopPetWindowDrag } | null = null;

function assertDesktopPetIpcSender(event: IpcMainInvokeEvent | IpcMainEvent): void {
  assertTrustedIpcSender(event as IpcMainInvokeEvent, trustedIpcOrigins());
  // The resident launcher-assistant window reuses the desktop pet drag/expand
  // IPC surface, but it is not tracked in windowProvider. Admit its main frame
  // through the same sender identity the theme channel uses; nothing else is
  // on this surface anymore.
  if (launcherAssistantWindow?.isThemeSender(event)) {
    return;
  }
  throw new Error("blocked desktop pet ipc sender");
}

function desktopPetWindowFromEvent(event: IpcMainEvent): BrowserWindow | null {
  try {
    assertDesktopPetIpcSender(event);
  } catch {
    return null;
  }
  const window = BrowserWindow.fromWebContents(event.sender);
  return window && !window.isDestroyed() ? window : null;
}

ipcMain.on(IPC_CHANNELS.beginDesktopPetWindowDrag, (event, rawPoint: unknown) => {
  const window = desktopPetWindowFromEvent(event);
  if (window === null || !isDesktopPetDragPoint(rawPoint)) {
    return;
  }
  const { x, y, width, height } = window.getBounds();
  activeDesktopPetWindowDrag = {
    senderId: event.sender.id,
    drag: beginDesktopPetWindowDrag(rawPoint, {
      x,
      y,
      width,
      height,
    }),
  };
});

ipcMain.on(IPC_CHANNELS.moveDesktopPetWindowDrag, (event, rawPoint: unknown) => {
  const window = desktopPetWindowFromEvent(event);
  const active = activeDesktopPetWindowDrag;
  if (window === null || active === null || active.senderId !== event.sender.id || !isDesktopPetDragPoint(rawPoint)) {
    return;
  }
  window.setBounds(desktopPetWindowBoundsAt(active.drag, rawPoint), false);
});

ipcMain.on(IPC_CHANNELS.endDesktopPetWindowDrag, (event) => {
  if (activeDesktopPetWindowDrag?.senderId === event.sender.id) {
    activeDesktopPetWindowDrag = null;
  }
});

ipcMain.handle(IPC_CHANNELS.requestDesktopShellExit, async (event) => {
  assertTrustedIpcSender(event, trustedIpcOrigins());
  return await requestDesktopShellExit("desktop_shell_quit", true);
});

ipcMain.handle(IPC_CHANNELS.notifyConversationCompleted, async (event, payload: DesktopConversationCompletionNotification) => {
  assertTrustedIpcSender(event, trustedIpcOrigins(event));
  const service = resolveConversationNotificationService(event);
  if (service === null) {
    return failedConversationNotificationResult(payload);
  }
  return await service.notify(payload);
});

ipcMain.handle(IPC_CHANNELS.notifyHumanAttention, async (event, payload: unknown) => {
  return await handleHumanAttentionIpc(event, payload, windowProvider, trustedIpcOrigins(event),
    (acceptedPayload, source) => resolveHumanAttentionNotificationService().notify(acceptedPayload, source),
    legacyReminderAdmission ?? undefined);
});

ipcMain.handle(IPC_CHANNELS.humanAttentionCapabilities, async (event) => {
  // Until a source has a verified main-owned sender, retain existing delivery.
  return await handleHumanAttentionCapabilityIpc(event, windowProvider, trustedIpcOrigins(event));
});

ipcMain.handle(IPC_CHANNELS.openExternalUrl, async (event, rawUrl: unknown) => {
  assertTrustedIpcSender(event, trustedIpcOrigins(event));
  if (!isExternalOpenableUrl(rawUrl)) {
    return false;
  }
  try {
    await shell.openExternal(rawUrl);
    return true;
  } catch {
    return false;
  }
});

ipcMain.handle(IPC_CHANNELS.openPath, async (event, rawPath: unknown) => {
  assertTrustedIpcSender(event, trustedIpcOrigins(event));
  const target = normalizeAbsoluteOpenPath(rawPath);
  if (target === null) {
    return "";
  }
  return await shell.openPath(target);
});

ipcMain.handle(IPC_CHANNELS.showItemInFolder, (event, rawPath: unknown) => {
  assertTrustedIpcSender(event, trustedIpcOrigins(event));
  const target = normalizeAbsoluteOpenPath(rawPath);
  if (target === null) {
    return false;
  }
  shell.showItemInFolder(target);
  return true;
});

async function orchestrateLauncherLifecycle(
  operation: string,
  payload: LauncherIpcInvokePayload,
  provenance: LauncherLifecycleProvenance = "operator",
  signal?: AbortSignal,
  fastCloseTiming?: WorkbenchCloseTiming,
  nativeColdStart = false,
  lifecycleCurrent?: () => boolean,
  launchRequest?: MainLineLaunchRequest,
  /** Deferred-restart intent claimed by the fulfilment pass (bounce path). */
  deferredRestartIntentId?: string
): Promise<OrchestratedLifecycleResult> {
  const execute = (ticket?: ProjectAdmissionTicket) => launcherLifecycleSupervisor.trackObservation("main", () => orchestrateLauncherLifecycleImpl(
    operation, payload, provenance, signal, fastCloseTiming, nativeColdStart, lifecycleCurrent, ticket, launchRequest,
    deferredRestartIntentId
  ));
  return ["start", "restart", "rebuild-and-start"].includes(operation.trim().toLowerCase())
    ? withProjectAdmission(() => registeredAdmissionRoot(createDesktopPathsForApp().workspaceRoot), execute)
    : execute();
}

async function orchestrateLauncherLifecycleImpl(
  operation: string,
  payload: LauncherIpcInvokePayload,
  provenance: LauncherLifecycleProvenance = "operator",
  signal?: AbortSignal,
  fastCloseTiming?: WorkbenchCloseTiming,
  nativeColdStart = false,
  lifecycleCurrent?: () => boolean,
  admission?: ProjectAdmissionTicket,
  launchRequest?: MainLineLaunchRequest,
  deferredRestartIntentId?: string
): Promise<OrchestratedLifecycleResult> {
  if (launcherBootstrap === null) {
    throw new Error("Launcher backend is not available.");
  }
  if (nativeColdStart && shutdownApproved) {
    throw new Error("Desktop shell is shutting down.");
  }
  if (lifecycleCurrent && !lifecycleCurrent()) return supersededLifecycleResult(operation);
  const forceAuthorization = await authorizeLauncherForceLifecycle({
    operation,
    instanceId: "main",
    payload,
    operatorIntent: payload.path || operation
  });
  signal?.throwIfAborted();
  const desktopEnv = desktopEnvironment();
  const pythonPath = String(desktopEnv.VIBELUTION_PYTHON_PATH || desktopEnv.PYTHON || "").trim();
  if (!pythonPath) {
    throw new Error("VIBELUTION_PYTHON_PATH or PYTHON is required to orchestrate the workbench lifecycle");
  }
  const supervisedOperation = normalizeSupervisedLifecycleOperation(operation);
  const desiredState = desiredStateForLifecycleOperation(supervisedOperation);
  const paths = createDesktopPathsForApp();
  const startsWorkbench = supervisedOperation === "start"
    || supervisedOperation === "restart"
    || supervisedOperation === "rebuild-and-start";
  const closeBlocksStart = (): boolean => workbenchFailedCloseHandling
    || isWorkbenchStartBlockedByClose(hasBackgroundWorkbenchRetirement(paths.workspaceRoot),
      mainWorkbenchCloseStore.currentTransaction(), pendingWorkbenchCloseAck !== null);
  if (startsWorkbench && closeBlocksStart()) {
    return { schemaVersion: 1, accepted: false, operation, code: "backend_retiring",
      message: "后台进程仍在回收，请等待 Launcher 确认停止。" };
  }
  let frontendReleaseChanged = false;
  let frontendCheckedForReuse = false;
  let shellStale = false;

  // A positive no-dispatch response must precede even beginIntent: that call
  // can supersede an in-flight command. Current cold starts can reuse this
  // read-only gate below; warm reuse/refresh keep the full legacy entry path.
  let nativeReadiness: DesktopShellLaunchReadiness | null = null;
  if (nativeColdStart) {
    const admissionGeneration = launcherLifecycleSupervisor.intentGeneration("main");
    if (supervisedOperation !== "start") throw new Error("Native transport only supports start.");
    if (app.isPackaged && !await mainLineBackendIsReachable(paths.workspaceRoot)) {
      nativeReadiness = await inspectCurrentDesktopShellLaunchReadiness(signal);
    }
    if (shutdownApproved) throw new Error("Desktop shell is shutting down.");
    if (admissionGeneration !== launcherLifecycleSupervisor.intentGeneration("main")) {
      return supersededLifecycleResult(operation);
    }
    if (nativeReadiness === null || nativeReadiness.launchBlocking) {
      return { schemaVersion: 1, accepted: false, operation, code: "native_requires_legacy_launch" };
    }
  }

  // Claim cancellation before frontend preflight: a close must also supersede
  // a build that has not reached the serialized backend mutation yet.
  let lifecycleOperation: WorkbenchLifecycleOperation = operation as WorkbenchLifecycleOperation;
  const stopJoinDecision = joinDecisionForLauncherLifecycleStop(operation, provenance);
  if (stopJoinDecision.waitForInFlightRestart) {
    await waitForInFlightRestartSettlement("main", WORKBENCH_CLOSE_RESTART_JOIN_WAIT_MS, signal);
  }
  signal?.throwIfAborted();
  if (lifecycleCurrent && !lifecycleCurrent()) return supersededLifecycleResult(operation);
  // A close can be admitted while the native readiness check is awaiting I/O.
  // Recheck immediately before acquiring the intent that could supersede it.
  if (startsWorkbench && closeBlocksStart()) {
    return { schemaVersion: 1, accepted: false, operation, code: "backend_retiring",
      message: "后台进程仍在回收，请等待 Launcher 确认停止。" };
  }
  admission?.check();
  const begunIntent = launcherLifecycleSupervisor.beginIntentWithOptions(
    { instanceId: "main", operation: lifecycleOperation, desiredState },
    { joinInFlightRestart: stopJoinDecision.joinInFlightRestart }
  );
  if (begunIntent.outcome === "joined-in-flight-restart") {
    return {
      schemaVersion: 1, accepted: true, operation, commandId: randomUUID(),
      code: "joined_in_flight_restart",
      message: "在途 Launcher restart/rebuild-and-start 正在执行；本次转发的 stop 未中断它。"
    };
  }
  const intentLease = begunIntent.lease;
  if (startsWorkbench) launcherStateStore.beginMainLifecycle(supervisedOperation);
  const lifecycleSignal = signal
    ? AbortSignal.any([signal, intentLease.signal])
    : intentLease.signal;

  try {
    if (startsWorkbench) {
      // A live backend can bypass the mutation, so verify its release here.
      // Cold starts and restarts verify inside the queued mutation instead,
      // keeping one full fingerprint scan at the actual startup boundary.
      if (supervisedOperation === "start" && windowProvider !== null
        && await mainLineBackendIsReachable(paths.workspaceRoot)) {
        const frontend = await runWithFrontendBuildGate(
          "main",
          { operation: supervisedOperation, notify: () => updateLauncherWindowTruth() },
          () => ensureFrontendRelease({
            workspaceRoot: paths.workspaceRoot,
            pythonPath,
            signal: lifecycleSignal
          })
        );
        frontendReleaseChanged = !frontend.skipped;
        frontendCheckedForReuse = true;
      }
      lifecycleSignal.throwIfAborted();
      if (!app.isPackaged) {
        try {
          const shell = await inspectUnpackagedShell({
            workspaceRoot: paths.workspaceRoot,
            pythonPath,
            signal: lifecycleSignal
          });
          shellStale = shell.stale && !missingDesktopIdentity(shell.reason);
        } catch (error: unknown) {
          console.warn(error instanceof Error ? error.message : String(error));
        }
      }
    }

    lifecycleSignal.throwIfAborted();
  } catch (error: unknown) {
    launcherLifecycleSupervisor.clearSlotIfCurrent(intentLease);
    throw error;
  }
  if (supervisedOperation === "start" && windowProvider !== null) {
    // Advisory packaged staleness (the sealed frontend hash differs, but the
    // shell is still usable) must not turn "open the workbench" into a restart.
    // That restart is not an explicit user restart, so active work only queues
    // it and the click looks dead. A launch-blocking shell still skips reuse
    // and falls through to the existing refresh gate.
    let packagedShellBlocksReuse = false;
    let packagedShellAdvisoryStale = false;
    // This probe only decides whether an already verified live backend can
    // bypass the mutation. Otherwise the final shell gate below is sufficient;
    // each full shell inspection also scans the frontend build inputs.
    if (app.isPackaged && frontendCheckedForReuse && !frontendReleaseChanged) {
      try {
        const status = await inspectCurrentDesktopShell();
        packagedShellBlocksReuse = Boolean(status.launchBlocking);
        packagedShellAdvisoryStale = Boolean(status.stale) && !packagedShellBlocksReuse;
      } catch (error: unknown) {
        if (nativeColdStart) {
          launcherLifecycleSupervisor.clearSlotIfCurrent(intentLease);
          throw error;
        }
        console.warn(error instanceof Error ? error.message : String(error));
        packagedShellBlocksReuse = await packagedDesktopShellIsStale();
      }
    }
    let servingVersion = { ok: false, reason: "release_or_shell_changed" };
    try {
      if (frontendCheckedForReuse && !frontendReleaseChanged && !packagedShellBlocksReuse) {
        servingVersion = await inspectWorkbenchServingVersion({ workspaceRoot: paths.workspaceRoot, readiness: "shell", signal: lifecycleSignal });
      }
      lifecycleSignal.throwIfAborted();
    } catch (error: unknown) {
      launcherLifecycleSupervisor.clearSlotIfCurrent(intentLease);
      throw error;
    }
    if (!servingVersion.ok && servingVersion.reason !== "release_or_shell_changed") {
      console.warn(`main-line backend reuse rejected: ${servingVersion.reason}`);
    }
    if (
      frontendCheckedForReuse
      && !frontendReleaseChanged
      && !packagedShellBlocksReuse
      && servingVersion.ok
      && await mainLineBackendIsReusable(paths.workspaceRoot)
    ) {
      if (!launcherLifecycleSupervisor.isCurrent(intentLease)) {
        return supersededLifecycleResult(operation);
      }
      const url = await refreshLiveWorkbenchUrl(paths);
      if (!launcherLifecycleSupervisor.isCurrent(intentLease)) {
        return supersededLifecycleResult(operation);
      }
      await openWorkbenchAtCurrentLauncherUrl(paths, launcherBootstrap, windowProvider, { workbenchUrl: url });
      if (!launcherLifecycleSupervisor.isCurrent(intentLease)) {
        return supersededLifecycleResult(operation);
      }
      scheduleLauncherStatusCliRefresh();
      const reportShellStale = shellStale || packagedShellAdvisoryStale;
      return {
        schemaVersion: 1,
        accepted: true,
        operation,
        // Even a reused backend needs a correlation id: Launcher IPC clients use
        // it to settle the open command and the lifecycle supervisor uses the
        // same shape for every accepted main-line result.
        commandId: randomUUID(),
        ...(forceAuthorization ? { requestId: forceAuthorization.requestId } : {}),
        ...(reportShellStale ? { shellStale: true } : {}),
        message: workbenchOpenedMessage(reportShellStale)
      };
    }
    // A reachable but non-reusable backend may be serving an older immutable
    // release.  Route it through restart instead of the destructive start path
    // so the active-work guard can preserve an in-progress formal task.
    if (await mainLineBackendIsReachable(paths.workspaceRoot)) {
      if (!launcherLifecycleSupervisor.isCurrent(intentLease)) {
        return supersededLifecycleResult(operation);
      }
      lifecycleOperation = "restart";
    }
  }
  // The refresh gate is no longer packaged-only: rebuild-and-start keeps its
  // promotion promise on an unpackaged running shell too, while packaged
  // start/restart/rebuild-and-start still require a launch-blocking shell.
  let refreshBeforeLifecycle = shouldRefreshBeforeLifecycle(lifecycleOperation, {
    isPackaged: app.isPackaged,
    launchBlocking: false
  });
  if (shouldInspectDesktopShellBeforeLifecycle(lifecycleOperation, app.isPackaged)) {
    try {
      const status = nativeReadiness && !frontendCheckedForReuse && lifecycleOperation === "start"
        ? nativeReadiness : await inspectCurrentDesktopShellLaunchReadiness(lifecycleSignal);
      if (!launcherLifecycleSupervisor.isCurrent(intentLease)) {
        return supersededLifecycleResult(operation);
      }
      refreshBeforeLifecycle = shouldRefreshBeforeLifecycle(lifecycleOperation, { isPackaged: true, launchBlocking: status.launchBlocking });
    } catch (error: unknown) {
      if (nativeColdStart) {
        launcherLifecycleSupervisor.clearSlotIfCurrent(intentLease);
        throw error;
      }
      console.warn(error instanceof Error ? error.message : String(error));
    }
  }
  if (refreshBeforeLifecycle) {
    notifyDesktopTray("Vibelution", "桌面壳不是当前代码，Launcher 正在更新后再执行…");
    try {
      return await restartLauncherToLatestBuild(
        provenance === "operator-restart" || (operation === "restart" && provenance === "operator"),
        lifecycleOperation,
        // The helper must promote and relaunch the packaged shell even when
        // the current running shell is unpackaged.
        { shellKind: "packaged", ...(launchRequest ? { launchRequest } : {}) }
      );
    } finally {
      launcherLifecycleSupervisor.clearSlotIfCurrent(intentLease);
    }
  }
  // Snapshot the pre-mutation backend identity so the post-start verification
  // can prove the lifecycle operation actually replaced the serving process
  // (2026-09-11: a "restarted" workbench kept serving a two-day-old build).
  const preMutationBackendState = readLauncherStateFile(launcherStatePath(paths.workspaceRoot));
  const preMutationBackendIdentity: ServingProcessIdentity | null = Number(preMutationBackendState.backendPid || 0) > 0
    ? {
      pid: Number(preMutationBackendState.backendPid),
      createTime: Number(preMutationBackendState.backendCreateTime || 0)
    }
    : null;
  const mutation = await launcherLifecycleSupervisor.executeMutation({
    lease: intentLease,
    mutate: async () => { admission?.check(); return await runWorkbenchLifecycle({
      workspaceRoot: paths.workspaceRoot,
      pythonPath,
      operatorConfigPath:
        launcherBootstrap?.operatorConfigPath || String(desktopEnv.VIBELUTION_CONFIG_PATH || "").trim(),
      operation: lifecycleOperation,
      ...(launchRequest ? { onCommand: (commandId: string) => launchRequest.receipt.dispatched(commandId) } : {}),
      ...(admission ? { beforeExecute: () => admission.check(), beforeSpawn: () => admission.check() } : {}),
      interruptActiveWork: provenance === "operator-restart" || (operation === "restart" && provenance === "operator"),
      // Only genuine operator-proven commands may verify-and-terminate the
      // registered backend when its state is unconfirmed or the deadline
      // expires; deferred-restart fulfilments (carrying deferredRestartIntentId)
      // originate from non-operator paths and must never force-retire even
      // though they keep operator-restart interrupt semantics.
      operatorInitiated: (provenance === "operator" || provenance === "operator-restart") && !deferredRestartIntentId,
      // The deferred-restart fulfilment pass rides its claimed intent id so a
      // bounced submission never queues a duplicate registration.
      ...(deferredRestartIntentId ? { deferredRestartIntentId } : {}),
      // Match the update's canonical work projection at the actual queue boundary.
      ...((provenance === "guarded-shell-update" || provenance === "operator-restart"
        || lifecycleOperation === "restart" || lifecycleOperation === "rebuild-and-start") ? {
        listActiveWork: listMainWorkbenchActiveWork
      } : {}),
      ...(fastCloseTiming && preconfirmedCloseAuthorization("main", payload)
        ? { fastCloseTiming, controlToken: desktopActionContext?.controlToken } : {}),
      // Never cache the earlier reuse probe: queueing can overlap source
      // changes, and a rejected reuse must revalidate before spawning.
      ensureFrontend: async ({ signal: buildSignal }) => {
        admission?.check();
        await runWithFrontendBuildGate(
          "main",
          { operation: supervisedOperation, notify: () => updateLauncherWindowTruth() },
          () => ensureFrontendRelease({ workspaceRoot: paths.workspaceRoot, pythonPath, signal: buildSignal })
        );
      },
      signal: lifecycleSignal
    }); },
    reconcile: async () => {
      scheduleLauncherStatusCliRefresh();
    }
  });
  if (mutation.outcome === "failed") {
    // A permanently failed intent must not keep occupying the instance slot in
    // intent phase, or a later join-eligible stop would keep joining a
    // restart that can never finish.
    launcherLifecycleSupervisor.clearSlotIfCurrent(intentLease);
    throw mutation.error;
  }
  if (mutation.outcome === "uncertain") {
    throw new Error(`Launcher lifecycle ${operation} outcome is uncertain; reconciliation started.`);
  }
  if (mutation.outcome === "ignored") {
    return supersededLifecycleResult(operation);
  }
  // Keep the accepted-result contract total at the Electron boundary. The
  // normal queue path supplies commandId, but a legacy/short-circuit bridge
  // result must not prevent the window orchestration gates from running.
  const result = mutation.value.accepted && !mutation.value.commandId?.trim()
    ? { ...mutation.value, commandId: randomUUID() }
    : mutation.value;
  if (result.commandId) launchRequest?.receipt.dispatched(result.commandId);
  if (mutation.outcome === "superseded") {
    return supersededLifecycleResult(operation, result.commandId);
  }
  const lease = result.accepted && result.commandId
    ? launcherLifecycleSupervisor.bindCommand(intentLease, { commandId: result.commandId })
    : intentLease;
  if (lease === null || !launcherLifecycleSupervisor.isCurrent(lease)) {
    return supersededLifecycleResult(operation, result.commandId);
  }
  if (launchRequest && result.accepted
    && (result.code === "restart_queued" || result.code === "joined_in_flight_restart")) return result;
  if (
    result.accepted
    && (lifecycleOperation === "start" || lifecycleOperation === "restart" || lifecycleOperation === "rebuild-and-start")
  ) {
    const provider = windowProvider;
    const bootstrap = launcherBootstrap;
    if (provider !== null && bootstrap !== null && result.commandId) {
      const readyWaitMs = lifecycleOperation === "rebuild-and-start"
        ? WORKBENCH_REBUILD_READY_WAIT_MS
        : WORKBENCH_START_READY_WAIT_MS;
      const ready = launcherLifecycleSupervisor.trackObservation("main", () => openWorkbenchAfterLifecycleReady(
        paths,
        bootstrap,
        provider,
        lease,
        readyWaitMs,
        preMutationBackendIdentity
      ));
      if (launchRequest) {
        if (!await ready || !launcherLifecycleSupervisor.isCurrent(lease)) return supersededLifecycleResult(operation, result.commandId);
      } else void ready.catch((error: unknown) => {
        if (!lease.signal.aborted) {
          console.warn(error instanceof Error ? error.message : String(error));
        }
      });
    } else if (launchRequest) throw new Error("LAUNCH_REQUEST_READY_OWNER_UNAVAILABLE");
  }
  if (
    result.accepted
    && desiredState === "closed"
    && result.commandId
    && launcherLifecycleSupervisor.isCurrent(lease)
    && !shouldDeferOrchestratedWindowClose(payload)
  ) {
    const provider = windowProvider;
    if (provider !== null) {
      void provider.approveWorkbenchCloseOnce().catch((error: unknown) => {
        console.warn(error instanceof Error ? error.message : String(error));
      });
    }
  }
  const shellNote = shellStale && result.accepted ? SHELL_STALE_NOTE : "";
  return {
    ...result,
    ...(shellStale && result.accepted ? { shellStale: true } : {}),
    ...(shellNote
      ? { message: result.message ? `${result.message} ${shellNote}` : shellNote }
      : {}),
    ...(forceAuthorization ? { requestId: forceAuthorization.requestId } : {})
  };
}

const SHELL_STALE_NOTE = "桌面壳仍是旧版本，刷新桌面壳后才会换上桌面代码。";

function workbenchOpenedMessage(shellStale: boolean): string {
  return shellStale ? `已打开工作台窗口。${SHELL_STALE_NOTE}` : "已打开工作台窗口。";
}

function normalizeSupervisedLifecycleOperation(operation: string): SupervisedLifecycleOperation {
  const normalized = operation.trim().toLowerCase();
  if (
    normalized === "start"
    || normalized === "stop"
    || normalized === "force-stop"
    || normalized === "restart"
    || normalized === "rebuild-and-start"
    || normalized === "shutdown"
    || normalized === "close"
  ) {
    return normalized;
  }
  throw new Error(`unsupported Launcher lifecycle operation: ${operation}`);
}

function desiredStateForLifecycleOperation(operation: SupervisedLifecycleOperation): LauncherDesiredState {
  return operation === "start" || operation === "restart" || operation === "rebuild-and-start"
    ? "open"
    : "closed";
}

function shouldDeferOrchestratedWindowClose(payload: LauncherIpcInvokePayload): boolean {
  const body = payload.init?.body;
  if (typeof body !== "object" || body === null) {
    return false;
  }
  const record = body as Record<string, unknown>;
  if (record.deferWindowClose !== true) {
    return false;
  }
  const closeId = String(record.closeId ?? "").trim();
  const transaction = closeId ? mainWorkbenchCloseStore.get(closeId) : null;
  if (transaction === null || !["backend_closing", "background_closing"].includes(transaction.phase)) {
    return false;
  }
  return String(transaction.requestId ?? "") === String(record.requestId ?? "").trim();
}

function supersededLifecycleResult(operation: string, commandId = ""): OrchestratedLifecycleResult {
  return {
    schemaVersion: 1,
    accepted: false,
    operation,
    ...(commandId ? { commandId } : {}),
    code: "lifecycle_intent_superseded",
    message: "A newer Launcher lifecycle intent superseded this command."
  };
}

/**
 * Where a lifecycle command came from. Operator-proven commands (CLI shim over
 * the launcher IPC host, tray menu, desktop-shell shutdown) keep the original
 * unconditional supersede semantics. Window-level close transactions and
 * commands forwarded by the daemon through second-instance argv are not new
 * operator lifecycle decisions, so a stop from them must never abort an
 * in-flight restart (2026-08-29: a forwarded stop kept superseding a CLI
 * restart 1-5s in, so the restart never settled and the backend stayed down).
 */
type LauncherLifecycleProvenance = "operator" | "operator-restart" | "guarded-shell-update" | "window-close" | "forwarded" | "assistant";

type LauncherLifecycleStopJoinDecision = {
  /**
   * beginIntent must join an in-flight restart instead of aborting it. The
   * caller turns a join into an accepted no-op result.
   */
  joinInFlightRestart: boolean;
  /**
   * Wait (bounded) for an in-flight restart to settle before creating the
   * lease, so the stop runs against the settled state instead of killing the
   * restart. Used by the window-close path, which still needs the backend
   * actually stopped afterwards.
   */
  waitForInFlightRestart: boolean;
};

/**
 * Only the plain "stop" operation relaxes its supersede semantics. force-stop
 * stays an explicit confirmed destructive intent and always supersedes, and
 * operator-proven stops keep superseding exactly as before.
 */
function joinDecisionForLauncherLifecycleStop(
  operation: string,
  provenance: LauncherLifecycleProvenance
): LauncherLifecycleStopJoinDecision {
  if (operation !== "stop") {
    return { joinInFlightRestart: false, waitForInFlightRestart: false };
  }
  if (provenance === "forwarded") {
    return { joinInFlightRestart: true, waitForInFlightRestart: false };
  }
  if (provenance === "window-close") {
    return { joinInFlightRestart: false, waitForInFlightRestart: true };
  }
  return { joinInFlightRestart: false, waitForInFlightRestart: false };
}

const RESTART_SETTLEMENT_POLL_INTERVAL_MS = 250;
const WORKBENCH_CLOSE_RESTART_JOIN_WAIT_MS = 90_000;

/**
 * A restart or rebuild-and-start lease is "in flight" while it occupies the
 * supervisor slot in intent phase (its stop+start mutation runs in that phase;
 * bindCommand only moves it to observing after the mutation settled). The wait
 * ends when the slot is gone (cleared after a failed mutation), is no longer a
 * restart/rebuild, or has left the intent phase.
 */
function inFlightRestartLeaseSettled(instanceId: string): boolean {
  const snapshot = launcherLifecycleSupervisor.snapshot(instanceId);
  const joinableMutation = snapshot !== null
    && (snapshot.operation === "restart" || snapshot.operation === "rebuild-and-start");
  return snapshot === null
    || !joinableMutation
    || snapshot.phase !== "intent";
}

function delayWithAbortSignal(timeoutMs: number, signal?: AbortSignal): Promise<void> {
  signal?.throwIfAborted();
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      signal?.removeEventListener("abort", onAbort);
      resolve();
    }, timeoutMs);
    const onAbort = (): void => {
      clearTimeout(timer);
      signal?.removeEventListener("abort", onAbort);
      const reason = signal?.reason;
      reject(reason instanceof Error ? reason : new Error("lifecycle wait aborted"));
    };
    signal?.addEventListener("abort", onAbort, { once: true });
    if (signal?.aborted) onAbort();
  });
}

async function waitForInFlightRestartSettlement(
  instanceId: string,
  timeoutMs: number,
  signal?: AbortSignal
): Promise<void> {
  const deadlineMs = Date.now() + timeoutMs;
  while (!inFlightRestartLeaseSettled(instanceId)) {
    signal?.throwIfAborted();
    if (Date.now() >= deadlineMs) {
      throw new Error(
        `In-flight Launcher restart/rebuild-and-start did not settle within ${Math.round(timeoutMs / 1000)}s; `
        + "the window close stop was not accepted because it must not abort a running mutation."
      );
    }
    await delayWithAbortSignal(
      Math.min(RESTART_SETTLEMENT_POLL_INTERVAL_MS, Math.max(1, deadlineMs - Date.now())),
      signal
    );
  }
}

function isCurrentCheckoutInstance(instanceId: string): boolean {
  return instanceId === "main";
}

function rememberLiveWorkbenchUrl(url: string): string {
  const safe = url.trim();
  if (!safe) {
    return resolveOrchestratedWorkbenchUrl();
  }
  currentWorkbenchUrl = safe;
  if (launcherBootstrap !== null) {
    launcherBootstrap = { ...launcherBootstrap, workbenchUrl: safe };
  }
  return safe;
}

async function refreshLiveWorkbenchUrl(paths: DesktopPaths): Promise<string> {
  const desktopEnv = desktopEnvironment();
  const pythonPath = String(desktopEnv.VIBELUTION_PYTHON_PATH || desktopEnv.PYTHON || "").trim();
  if (!pythonPath) {
    return resolveOrchestratedWorkbenchUrl();
  }
  try {
    const resolved = await resolveWorkbenchUrlFromBridge({
      workspaceRoot: paths.workspaceRoot,
      pythonPath,
      operatorConfigPath:
        launcherBootstrap?.operatorConfigPath || String(desktopEnv.VIBELUTION_CONFIG_PATH || "").trim()
    });
    return rememberLiveWorkbenchUrl(resolveWorkbenchUrl(desktopEnv, resolved));
  } catch (error: unknown) {
    console.warn(error instanceof Error ? error.message : String(error));
    return resolveOrchestratedWorkbenchUrl();
  }
}

function resolveOrchestratedWorkbenchUrl(port?: number): string {
  if (typeof port === "number" && Number.isFinite(port) && port > 0) {
    return workbenchLoopbackUrl(port);
  }
  if (currentWorkbenchUrl.trim()) {
    try {
      return resolveWorkbenchUrl(desktopEnvironment(), currentWorkbenchUrl);
    } catch {
      // Fall through to bootstrap / default loopback.
    }
  }
  try {
    return resolveWorkbenchUrl(desktopEnvironment(), launcherBootstrap?.workbenchUrl);
  } catch {
    return workbenchLoopbackUrl();
  }
}

async function closeOrchestratedWorkbenchWindow(instanceId: string): Promise<void> {
  const provider = windowProvider;
  if (provider === null) {
    return;
  }
  try {
    if (isCurrentCheckoutInstance(instanceId)) {
      await provider.approveWorkbenchCloseOnce();
    } else {
      await provider.closeInstanceWorkbench(instanceId);
    }
  } catch (error: unknown) {
    console.warn(error instanceof Error ? error.message : String(error));
  }
}

async function closeWindowIfSupersededByClosedIntent(instanceId: string): Promise<void> {
  if (launcherLifecycleSupervisor.snapshot(instanceId)?.desiredState !== "closed") {
    return;
  }
  const provider = windowProvider;
  if (provider === null) {
    return;
  }
  if (isCurrentCheckoutInstance(instanceId)) {
    await provider.approveWorkbenchCloseOnce();
    return;
  }
  await provider.closeInstanceWorkbench(instanceId);
}

async function openWorkbenchForCloseCanary(
  paths: DesktopPaths,
  bootstrap: LauncherBootstrapResult,
  provider: ElectronWindowProvider
): Promise<void> {
  electronStartupStage = "workbench_window_ready";
  markWorkbenchOpenRequested();
  const desktopEnv = desktopEnvironment();
  const pythonPath = String(desktopEnv.VIBELUTION_PYTHON_PATH || desktopEnv.PYTHON || "").trim();
  if (!pythonPath) {
    throw new Error("Workbench close canary requires a managed Python lifecycle bridge.");
  }
  const intentLease = launcherLifecycleSupervisor.beginIntent({
    instanceId: "main",
    operation: "start",
    desiredState: "open"
  });
  const mutation = await launcherLifecycleSupervisor.executeMutation({
    lease: intentLease,
    mutate: async () => await runWorkbenchLifecycle({
      workspaceRoot: paths.workspaceRoot,
      pythonPath,
      operatorConfigPath:
        bootstrap.operatorConfigPath || String(desktopEnv.VIBELUTION_CONFIG_PATH || "").trim(),
      operation: "start",
      signal: intentLease.signal
    }),
    reconcile: async () => {
      scheduleLauncherStatusCliRefresh();
    }
  });
  if (mutation.outcome === "failed") {
    throw mutation.error;
  }
  if (mutation.outcome === "uncertain") {
    throw new Error("Workbench close canary start outcome is uncertain; reconciliation started.");
  }
  if (mutation.outcome === "ignored" || mutation.outcome === "superseded") {
    return;
  }
  const startResult = mutation.value;
  if (startResult.accepted) {
    const lease = startResult.commandId
      ? launcherLifecycleSupervisor.bindCommand(intentLease, { commandId: startResult.commandId })
      : null;
    if (lease === null) {
      throw new Error("Workbench close canary start did not return a current command id.");
    }
    await openWorkbenchAfterLifecycleReady(
      paths,
      bootstrap,
      provider,
      lease,
      WORKBENCH_START_READY_WAIT_MS,
      undefined,
      { present: !desktopCliArgs.hiddenPresentation }
    );
    return;
  }
  throw new Error(startResult.message || startResult.code || "Workbench close canary start was not accepted.");
}

async function openWorkbenchAfterLifecycleReady(
  paths: DesktopPaths,
  bootstrap: LauncherBootstrapResult,
  provider: ElectronWindowProvider,
  lease: LauncherLifecycleLease,
  _timeoutMs: number,
  previousBackendIdentity?: ServingProcessIdentity | null,
  presentation: { present?: boolean } = {}
): Promise<boolean> {
  // I4b already waited for backend health before returning. Do not poll Python
  // runtime-manager result files: Electron main-line never writes them, so a
  // 90s wait used to block the workbench window after a successful start.
  if (!launcherLifecycleSupervisor.isCurrent(lease)) {
    return false;
  }
  // Post-start build verification: never reopen the workbench on a stale or
  // unreplaced serving process (2026-09-11 freshness-gate incident).
  const servingVerification = await verifyRestartedServingVersion({
    workspaceRoot: paths.workspaceRoot,
    readiness: "shell",
    signal: lease.signal,
    previousBackendIdentity: previousBackendIdentity ?? null
  });
  lease.signal.throwIfAborted();
  if (!servingVerification.ok) {
    const detail = `Workbench serving verification failed after ${lease.instanceId} start: ${servingVerification.reason}`;
    console.error(detail);
    throw new Error(detail);
  }
  const verifiedPort = servingVerification.inspection?.port ?? 0;
  if (!Number.isInteger(verifiedPort) || verifiedPort <= 0 || verifiedPort > 65535) {
    throw new Error("Workbench serving verification did not return a valid port");
  }
  // This port was just proved by the health + identity + version handshake.
  // A second Python bridge only rereads the same persisted URL.
  const url = rememberLiveWorkbenchUrl(workbenchLoopbackUrl(verifiedPort));
  await resolveDesktopActionLoopContext(bootstrap, { signal: lease.signal });
  if (!launcherLifecycleSupervisor.isCurrent(lease) || !launcherLifecycleSupervisor.claimReady(lease)) {
    return false;
  }
  try {
    await openWorkbenchAtCurrentLauncherUrl(paths, bootstrap, provider, {
      workbenchUrl: url, ...(presentation.present === false ? { present: false } : {})
    });
  } catch (error: unknown) {
    launcherLifecycleSupervisor.releaseReadyClaim(lease);
    throw error;
  }
  if (!launcherLifecycleSupervisor.isCurrent(lease)) {
    await closeWindowIfSupersededByClosedIntent(lease.instanceId);
    return false;
  }
  if (!launcherLifecycleSupervisor.completeReady(lease)) {
    if (launcherLifecycleSupervisor.isCurrent(lease)) {
      launcherLifecycleSupervisor.releaseReadyClaim(lease);
      await provider.approveWorkbenchCloseOnce();
      throw new Error(`Launcher lifecycle READY completion failed for ${lease.instanceId}.`);
    }
    await closeWindowIfSupersededByClosedIntent(lease.instanceId);
    return false;
  }
  return true;
}

async function retireIsolatedBackendAfterStartFailure(input: {
  instanceId: string;
  workspaceRoot: string;
  generation: number;
  commandId: string;
  message: string;
  isCurrent?: () => boolean;
  signal?: AbortSignal;
  pythonPath: string;
}): Promise<void> {
  const registryPath = instancesRegistryPath();
  const registry = await readRegistry(registryPath);
  const entry = registry.instances[input.instanceId];
  const generation = Number(entry?.generation || 0);
  const status = String(entry?.status || "").trim().toLowerCase();
  const commandId = String(entry?.commandId || "").trim();
  const ownerPid = Number(entry?.ownerPid || 0);
  if (
    !entry
    || generation !== input.generation
    || commandId !== input.commandId
    || (ownerPid > 0 && ownerPid !== process.pid)
    || (status !== "starting" && status !== "restarting" && status !== "steady")
  ) {
    return;
  }
  const claimed = await claimStopIfGeneration(registryPath, {
    instanceId: input.instanceId,
    expectedGeneration: input.generation,
    expectedCommandId: input.commandId,
    projectRoot: String(entry.projectRoot || input.workspaceRoot || "").trim(),
    commandId: `retire-after-start-failure:${randomUUID()}`
  });
  if (!claimed.applied) {
    return;
  }
  const retired = await retireClaimedIsolatedRuntime({
    instanceId: input.instanceId,
    workspaceRoot: input.workspaceRoot,
    entry: claimed.entry,
    registryPath,
    signal: input.signal,
    pythonPath: input.pythonPath,
    isCurrent: input.isCurrent,
    desiredStateOnFailure: "open",
    successFailureMessage: input.message
  });
  await recordAdmissionOutcome({
    instanceId: input.instanceId,
    outcome: "failure"
  });
  if (!retired.ok) {
    throw new Error(retired.message);
  }
}

async function runIsolatedRegistryMutation(input: {
  operation: BranchInstanceOperation;
  instanceId: string;
  workspaceRoot: string;
  pythonPath: string;
  operatorConfigPath: string;
  signal?: AbortSignal;
  isCurrent?: () => boolean;
  interruptActiveWork?: boolean;
  admission?: ProjectAdmissionTicket;
  commandId?: string;
  branchExecution?: BranchLifecycleExecution;
}): Promise<OrchestratedBranchInstanceResult> {
  if (input.operation === "observe-error" || input.operation === "observe-ready") {
    throw new Error("isolated observe must use instanceRegistryStore, not the Python bridge");
  }
  const payload = input.branchExecution?.branchInstances ?? launcherStateStore.projectBranchInstances();
  const target = resolveIsolatedClaimTarget(payload, input.instanceId);
  input.branchExecution?.check();
  if (input.branchExecution) {
    const workspaceRoot = input.branchExecution.workspaceRoot;
    const registeredRootMatches = target && (process.platform === "win32"
      ? sameProjectRoot(target.projectRoot, workspaceRoot)
      : target.projectRoot === workspaceRoot);
    if (!registeredRootMatches) throw new Error("BRANCH_REGISTRATION_CHANGED");
  }

  if (input.operation === "start" || input.operation === "restart") {
    if (input.admission && !target) throw new Error("PROJECT_ADMISSION_UNKNOWN");
    input.admission?.check(target?.projectRoot);
    if (input.operation === "start" && target) {
      const inspectReuse = () => inspectIsolatedStartReuse({
        target, pythonPath: input.pythonPath, signal: input.signal
      });
      let reuse = await inspectReuse();
      if (reuse.kind === "pending" && !input.branchExecution) {
        await scheduleRegistryReconciliation(payload);
        reuse = await inspectReuse();
      }
      if (reuse.kind === "pending") {
        return {
          schemaVersion: 1, accepted: false, operation: input.operation,
          instanceId: input.instanceId, generation: reuse.generation,
          code: "instance_busy", message: "该分支进程仍在运行，启动记录正在核对，请稍后重试。"
        };
      }
      if (reuse.kind === "reuse") {
        return {
          schemaVersion: 1,
          accepted: true,
          operation: input.operation,
          instanceId: input.instanceId,
          commandId: String(reuse.entry.commandId),
          generation: Number(reuse.entry.generation),
          port: Number(reuse.entry.port),
          controlPort: Number(reuse.entry.controlPort),
          message: "正在打开该分支工作台窗口。"
        };
      }
    }
    if (target) {
      input.signal?.throwIfAborted();
      // Same build gate as the main line: publish "building" before the
      // await and clear it in a finally so an aborted or failed build cannot
      // leave the row stuck in building.
      await runWithFrontendBuildGate(
        input.instanceId,
        { operation: input.operation, notify: () => updateLauncherWindowTruth() },
        () => ensureFrontendRelease({
          workspaceRoot: target.projectRoot,
          pythonPath: input.pythonPath,
          signal: input.signal
        })
      );
      input.signal?.throwIfAborted();
      input.branchExecution?.check();
      input.admission?.check(target.projectRoot);
      const claimed = await prepareIsolatedStart({
        instanceId: input.instanceId,
        branchInstances: payload,
        operation: input.operation,
        commandId: input.commandId || randomUUID(),
        expectedProjectRoot: input.branchExecution?.workspaceRoot,
        pythonPath: input.pythonPath,
        signal: input.signal,
        isCurrent: input.isCurrent,
        interruptActiveWork: input.interruptActiveWork
      });
      if (!claimed.ok) {
        return {
          schemaVersion: 1,
          accepted: false,
          operation: input.operation,
          instanceId: input.instanceId,
          generation: claimed.generation,
          code: claimed.code,
          message: claimed.message
        };
      }
      const port = Number(claimed.entry.port || target.preferredBackend || 0);
      const controlPort = Number(claimed.entry.controlPort || target.preferredControl || 0);
      const dataHome = String(claimed.entry.dataHome || "").trim() || resolveDataHomeForProject(target.projectRoot);
      try { input.branchExecution?.check(); input.admission?.check(target.projectRoot); }
      catch (error) {
        const failed = await upsert(instancesRegistryPath(), input.instanceId, {
          status: "failed", phase: "failed", desiredState: "closed",
          failureMessage: "Project admission closed before backend spawn."
        }, Number(claimed.entry.generation || 0));
        if (!failed.applied) throw new Error("PROJECT_ADMISSION_CLAIM_UNCERTAIN");
        throw error;
      }
      const spawned = spawnWorkbenchBackend({
        workspaceRoot: target.projectRoot,
        scriptRoot: target.projectRoot,
        pythonPath: input.pythonPath,
        port,
        controlPort,
        dataHome,
        configHome: resolveConfigHome(),
        allowDirty: true,
        allowNonMain: true
      });
      const spawnPid = Number(spawned.child.pid || 0);
      const generation = Number(claimed.entry.generation || 0);
      // Capture the process owner synchronously after spawn. The workspace key
      // can already point at a newer job by the time identity/readiness awaits
      // settle, so cleanup must retain this exact generation's retirement.
      const retireOwnedJob = spawnPid > 0
        ? captureTrackedWorkbenchJobRetirement(target.projectRoot, spawnPid)
        : null;
      let spawnIdentity: Awaited<ReturnType<typeof capturePythonProcessIdentity>> = null;
      const retireSpawnedTree = async (): Promise<boolean> => {
        if (spawnPid <= 0) {
          return false;
        }
        if (retireOwnedJob && await retireOwnedJob()) {
          return true;
        }
        if (!spawnIdentity) {
          throw new Error(`isolated workbench backend process identity could not be captured for pid ${spawnPid}`);
        }
        const terminateProcessTree = createPythonOwnedProcessTreeTerminator({
          pythonPath: spawned.pythonPath,
          workspaceRoot: target.projectRoot,
          allowedKinds: ["managed_workbench_backend"],
          expectedIdentities: { [String(spawnPid)]: spawnIdentity }
        });
        if (!(await terminateProcessTree(spawnPid, spawnIdentity))) {
          throw new Error(`isolated workbench backend process-tree retirement was not verified for pid ${spawnPid}`);
        }
        return true;
      };
      try {
        if (spawnPid > 0 && generation > 0) {
          // Persist the PID before asynchronous identity capture. If capture or
          // later startup fails, the registry still retains a retirement-pending
          // handle unless this exact generation is superseded.
          const recorded = await recordSpawnPid(instancesRegistryPath(), {
            instanceId: input.instanceId,
            spawnPid,
            expectedGeneration: generation
          });
          if (!recorded.applied) {
            throw new Error(`isolated workbench backend spawn pid CAS missed for pid ${spawnPid}`);
          }
        }
        if (spawnPid > 0) {
          spawnIdentity = await capturePythonProcessIdentity({
            pythonPath: spawned.pythonPath,
            workspaceRoot: target.projectRoot,
            pid: spawnPid
          });
          if (!spawnIdentity) {
            throw new Error(`isolated workbench backend process identity could not be captured for pid ${spawnPid}`);
          }
        }
        if (spawnPid > 0 && generation > 0 && spawnIdentity) {
          const recorded = await recordSpawnPid(instancesRegistryPath(), {
            instanceId: input.instanceId,
            spawnPid,
            expectedGeneration: generation,
            spawnCreateTime: spawnIdentity.createTime,
            spawnExecutable: spawnIdentity.executable
          });
          if (!recorded.applied) {
            throw new Error(`isolated workbench backend spawn identity CAS missed for pid ${spawnPid}`);
          }
        }
        await waitForBackendHealthy({
          port,
          readiness: "shell",
          signal: input.signal,
          childError: () => {
            const spawnError = spawned.spawnError();
            return spawnError === null ? null : new Error(`isolated workbench backend failed to spawn: ${spawnError.message}`);
          },
          childAlive: () => {
            return spawned.child.exitCode == null && spawned.child.killed !== true;
          }
        });
      } catch (error: unknown) {
        const message = error instanceof Error ? error.message : String(error);
        try {
          const retirementProven = await retireSpawnedTree();
          const released = await waitForPortRelease({ port, host: "127.0.0.1" });
          if (!released) {
            throw new Error(`isolated workbench backend port ${port} remains occupied after spawn cleanup`);
          }
          if (retirementProven && spawnPid > 0 && generation > 0) {
            // A verified retirement of this captured owner is sufficient to
            // clear its handle, even when identity capture itself failed. CAS
            // prevents this compensation from clearing a replacement generation.
            await upsert(instancesRegistryPath(), input.instanceId, {
              spawnPid: 0,
              spawnCreateTime: 0,
              spawnExecutable: ""
            }, generation);
          }
          await retireIsolatedBackendAfterStartFailure({
            instanceId: input.instanceId,
            workspaceRoot: target.projectRoot,
            generation,
            commandId: String(claimed.entry.commandId || ""),
            message,
            pythonPath: input.pythonPath,
          });
        } catch (compensationError: unknown) {
          throw new Error(
            `${message}; isolated backend compensation failed: ${compensationError instanceof Error ? compensationError.message : String(compensationError)}`
          );
        }
        throw error;
      }
      return {
        schemaVersion: 1,
        accepted: true,
        operation: input.operation,
        instanceId: input.instanceId,
        generation,
        commandId: String(claimed.entry.commandId || ""),
        port,
        controlPort: Number(claimed.entry.controlPort || 0),
        deadlineAt: String(claimed.entry.deadlineAt || "")
      };
    }
    return {
      schemaVersion: 1,
      accepted: false,
      operation: input.operation,
      instanceId: input.instanceId,
      code: "instance_not_found",
      message: `找不到分支实例：${input.instanceId}`
    };
  }

  if (input.operation === "stop" || input.operation === "force-stop") {
    input.branchExecution?.check();
    const stopCommandId = input.commandId || randomUUID();
    const claimed = await claimIsolatedStop({
      instanceId: input.instanceId,
      branchInstances: payload,
      commandId: stopCommandId,
      expectedProjectRoot: input.branchExecution?.workspaceRoot
    });
    const stopWorkspaceRoot = String(
      target?.projectRoot
      || claimed.entry.projectRoot
    ).trim();
    const retired = await retireClaimedIsolatedRuntime({
      instanceId: input.instanceId,
      workspaceRoot: stopWorkspaceRoot,
      entry: claimed.entry,
      pythonPath: input.pythonPath,
      signal: input.signal,
      isCurrent: input.isCurrent,
      forceRetireOnActiveWorkRefusal: input.operation === "force-stop",
      interruptActiveWork: input.interruptActiveWork,
      desiredStateOnFailure: input.interruptActiveWork ? "open" : "closed"
    });
    const commandId = String(claimed.entry.commandId || stopCommandId);
    return {
      schemaVersion: 1,
      accepted: true,
      operation: input.operation,
      instanceId: input.instanceId,
      generation: Number(claimed.entry.generation || 0),
      commandId,
      ...(
        !retired.ok
          ? {
              code: "backend_retire_incomplete",
              message: retired.message
            }
          : {}
      )
    };
  }

  return {
    schemaVersion: 1,
    accepted: false,
    operation: input.operation,
    instanceId: input.instanceId,
    code: "unsupported_isolated_operation",
    message: `Unsupported isolated operation: ${input.operation}`
  };
}

async function orchestrateBranchInstanceLifecycle(
  operation: string,
  payload: LauncherIpcInvokePayload,
  provenance: LauncherLifecycleProvenance = "operator",
  signal?: AbortSignal,
  branchExecution?: BranchLifecycleExecution
): Promise<OrchestratedBranchInstanceResult> {
  const body = payload.init?.body;
  const instanceId = typeof body === "object" && body !== null ? String((body as Record<string, unknown>).instanceId ?? "").trim() : "";
  if (!instanceId) return orchestrateBranchInstanceLifecycleImpl(operation, payload, provenance, signal, undefined, branchExecution);
  if (branchExecution) {
    branchExecution.check();
    assertBranchLifecycleIdle(launcherLifecycleSupervisor, instanceId);
    await launcherLifecycleSupervisor.captureExecutionDrain(instanceId);
    branchExecution.check();
  }
  const execute = (ticket?: ProjectAdmissionTicket) => launcherLifecycleSupervisor.trackObservation(instanceId,
    () => orchestrateBranchInstanceLifecycleImpl(operation, payload, provenance, signal, ticket, branchExecution));
  return ["start", "restart", "rebuild-and-start"].includes(operation.trim().toLowerCase())
    ? withProjectAdmission(() => branchExecution ? registeredAdmissionRoot(branchExecution.workspaceRoot) : instanceAdmissionRoot(instanceId), execute) : execute();
}

async function orchestrateBranchInstanceLifecycleImpl(
  operation: string,
  payload: LauncherIpcInvokePayload,
  provenance: LauncherLifecycleProvenance = "operator",
  signal?: AbortSignal,
  admission?: ProjectAdmissionTicket,
  branchExecution?: BranchLifecycleExecution
): Promise<OrchestratedBranchInstanceResult> {
  if (launcherBootstrap === null && !branchExecution) {
    throw new Error("Launcher backend is not available.");
  }
  const desktopEnv = desktopEnvironment();
  const pythonPath = branchExecution?.runtimeContext?.pythonPath || String(desktopEnv.VIBELUTION_PYTHON_PATH || desktopEnv.PYTHON || "").trim();
  if (!pythonPath) {
    throw new Error("VIBELUTION_PYTHON_PATH or PYTHON is required to orchestrate branch instances");
  }
  const body = payload.init?.body;
  const bodyRecord = typeof body === "object" && body !== null ? (body as Record<string, unknown>) : null;
  const instanceId = bodyRecord ? String(bodyRecord.instanceId ?? "").trim() : "";
  // Hidden presentation travels on the payload body: the isolated-start
  // supervisor must open this instance's window without show/focus when the
  // start request (e.g. `launcher --hidden`) carried the intent.
  const hiddenPresentation = bodyRecord?.hiddenPresentation === true;
  if (!instanceId) {
    throw new Error("branch instance id is required");
  }
  const target = resolveIsolatedClaimTarget(launcherStateStore.projectBranchInstances(), instanceId);
  if (target && serverRelease(target.projectRoot)) {
    if (operation !== "start" || !windowProvider) {
      return { schemaVersion: 1, operation, instanceId, accepted: false, code: "SERVICE_MANAGED",
        message: "正式工作台由系统服务管理，请勿从分支操作启停。" };
    }
    const path = "branch-instances?runtimeOnly=true";
    const current = await orchestrateLauncherApi(path, { schemaVersion: 1, path, init: {method: "GET"} }, signal);
    const url = await currentServerWindow(current, instanceId, target.projectRoot);
    signal?.throwIfAborted();
    admission?.check();
    branchExecution?.check();
    await windowProvider.openOrFocusInstanceWorkbench({instanceId, url, title: "Vibelution · 正式工作台",
      present: !hiddenPresentation});
    return {schemaVersion: 1, operation, instanceId, accepted: true, port: Number(new URL(url).port)};
  }
  if (!branchExecution && isCurrentCheckoutInstance(instanceId)) {
    const mainResult = await orchestrateLauncherLifecycle(operation, payload, provenance, signal);
    return { ...mainResult, instanceId };
  }
  const forceAuthorization = await authorizeLauncherForceLifecycle({
    operation,
    instanceId,
    payload,
    operatorIntent: payload.path || operation
  });
  signal?.throwIfAborted();
  branchExecution?.check();
  if (branchExecution) assertBranchLifecycleIdle(launcherLifecycleSupervisor, instanceId);
  const supervisedOperation = normalizeSupervisedLifecycleOperation(operation);
  const desiredState = desiredStateForLifecycleOperation(supervisedOperation);
  admission?.check();
  const intentLease = launcherLifecycleSupervisor.beginIntent({
    instanceId,
    operation: supervisedOperation,
    desiredState
  });
  const lifecycleSignal = signal
    ? AbortSignal.any([signal, intentLease.signal])
    : intentLease.signal;
  const paths = branchExecution ? { workspaceRoot: branchExecution.workspaceRoot } : createDesktopPathsForApp();
  const mutation = await launcherLifecycleSupervisor.executeMutation({
    lease: intentLease,
    mutate: async () => {
      if (branchExecution) { await branchExecution.onCommand(); branchExecution.check(); }
      return await runIsolatedRegistryMutation({
      operation: operation as BranchInstanceOperation,
      instanceId,
      workspaceRoot: paths.workspaceRoot,
      pythonPath,
      operatorConfigPath:
        branchExecution?.runtimeContext?.operatorConfigPath || launcherBootstrap?.operatorConfigPath || String(desktopEnv.VIBELUTION_CONFIG_PATH || "").trim(),
      signal: lifecycleSignal,
      isCurrent: () => {
        try { branchExecution?.check(); return launcherLifecycleSupervisor.isCurrent(intentLease); } catch { return false; }
      },
      interruptActiveWork: provenance === "operator-restart" || (operation === "restart" && provenance === "operator")
      , admission, commandId: branchExecution?.command.commandId, branchExecution
    }); },
    reconcile: async () => {
      scheduleLauncherStatusCliRefresh();
    }
  });
  if (mutation.outcome === "failed") {
    if (branchExecution) launcherLifecycleSupervisor.clearSlotIfCurrent(intentLease);
    throw mutation.error;
  }
  if (mutation.outcome === "uncertain") {
    throw new Error(`Branch lifecycle ${operation} outcome is uncertain; reconciliation started.`);
  }
  if (mutation.outcome === "ignored") {
    return supersededBranchLifecycleResult(operation, instanceId);
  }
  const result = mutation.value;
  if (mutation.outcome === "superseded") {
    return supersededBranchLifecycleResult(operation, instanceId, result.commandId);
  }
  const lease = result.accepted && result.commandId
    ? launcherLifecycleSupervisor.bindCommand(intentLease, {
        commandId: result.commandId,
        generation: result.generation
      })
    : intentLease;
  if (lease === null || !launcherLifecycleSupervisor.isCurrent(lease)) {
    return supersededBranchLifecycleResult(operation, instanceId, result.commandId);
  }
  if (result.accepted && (operation === "start" || operation === "restart")) {
    if (result.port && result.port > 0 && result.commandId) {
      const url = workbenchLoopbackUrl(result.port);
      const provider = windowProvider;
      void launcherLifecycleSupervisor.trackObservation(instanceId, () => superviseIsolatedInstanceStart({
        instanceId,
        url,
        lease,
        isCurrent: (candidate) => launcherLifecycleSupervisor.isCurrent(candidate),
        claimReady: (candidate) => launcherLifecycleSupervisor.claimReady(candidate),
        completeReady: (candidate) => launcherLifecycleSupervisor.completeReady(candidate),
        releaseReadyClaim: (candidate) => launcherLifecycleSupervisor.releaseReadyClaim(candidate),
        deadlineAt: result.deadlineAt,
        waitForHttp: (target, timeoutMs, signal) => waitForWorkbenchHttp({ url: target, timeoutMs, signal }),
        openWindow: async () => {
          branchExecution?.check();
          if (provider === null) {
            throw new Error("window provider is unavailable");
          }
          await provider.openOrFocusInstanceWorkbench({
            instanceId,
            url,
            ...(hiddenPresentation ? { present: false } : {})
          });
        },
        closeWindowIfSuperseded: async () => {
          await closeWindowIfSupersededByClosedIntent(instanceId);
        },
        closeWindowAfterReadyFailure: async () => {
          if (provider !== null) {
            await provider.closeInstanceWorkbench(instanceId);
          }
        },
        retireBackend: async (message) => {
          await retireIsolatedBackendAfterStartFailure({
            instanceId,
            workspaceRoot: paths.workspaceRoot,
            generation: lease.generation,
            commandId: lease.commandId,
            message,
            pythonPath,
            isCurrent: () => launcherLifecycleSupervisor.isCurrent(lease),
            signal: lease.signal
          });
        },
        markReady: async (observedGeneration) => {
          const observed = await observeIsolatedReady({
            instanceId,
            expectedGeneration: observedGeneration
          });
          const alreadyReady = Number(observed.entry.generation) === observedGeneration
            && String(observed.entry.commandId || "") === lease.commandId
            && observed.entry.status === "steady" && observed.entry.phase === "steady"
            && observed.entry.desiredState === "open" && !observed.entry.cleanupInProgress;
          // Reuse and the reconciler can observe READY before this callback.
          // A matching settled command is success, never a reason to retire it.
          if (!observed.applied && !alreadyReady) {
            throw new Error(`isolated observe-ready CAS missed for ${instanceId}`);
          }
        },
        markError: async (observedGeneration, message) => {
          const observed = await observeIsolatedError({
            instanceId,
            expectedGeneration: observedGeneration,
            message
          });
          if (observed.applied || !launcherLifecycleSupervisor.isCurrent(lease)) {
            return;
          }
          const registryPath = instancesRegistryPath();
          const registry = await readRegistry(registryPath);
          const entry = registry.instances[instanceId];
          const status = String(entry?.status || "").trim().toLowerCase();
          const commandId = String(entry?.commandId || "").trim();
          if (
            !entry
            || Number(entry.generation || 0) !== observedGeneration
            || commandId !== lease.commandId
            || !["starting", "restarting", "steady"].includes(status)
          ) {
            return;
          }
          const repaired = await upsert(
            registryPath,
            instanceId,
            {
              status: "failed",
              phase: "failed",
              desiredState: "open",
              failureMessage: message
            },
            observedGeneration
          );
          if (!repaired.applied) {
            throw new Error(`isolated observe-error fallback lost registry generation for ${instanceId}`);
          }
        },
        renewLease: async () => {
          await renewIsolatedOwnerLease({
            instanceId,
            ownerId: `pid:${process.pid}`,
            expectedGeneration: lease.generation
          });
        }
      })).catch((error: unknown) => {
        console.warn(error instanceof Error ? error.message : String(error));
      });
    }
  }
  if (
    result.accepted
    && !result.code
    && desiredState === "closed"
    && result.commandId
    && launcherLifecycleSupervisor.isCurrent(lease)
  ) {
    branchExecution?.check();
    await closeOrchestratedWorkbenchWindow(instanceId);
  }
  if (branchExecution && !result.accepted) launcherLifecycleSupervisor.clearSlotIfCurrent(intentLease);
  return {
    ...result,
    ...(forceAuthorization ? { requestId: forceAuthorization.requestId } : {})
  };
}

function supersededBranchLifecycleResult(
  operation: string,
  instanceId: string,
  commandId = ""
): OrchestratedBranchInstanceResult {
  return {
    schemaVersion: 1,
    accepted: false,
    operation,
    instanceId,
    ...(commandId ? { commandId } : {}),
    code: "lifecycle_intent_superseded",
    message: "A newer Launcher lifecycle intent superseded this command."
  };
}

async function orchestrateLauncherApi(
  path: string,
  payload: LauncherIpcInvokePayload,
  signal?: AbortSignal
): Promise<unknown> {
  if (launcherBootstrap === null) {
    throw new Error("Launcher backend is not available.");
  }
  const desktopEnv = desktopEnvironment();
  const pythonPath = String(desktopEnv.VIBELUTION_PYTHON_PATH || desktopEnv.PYTHON || "").trim();
  if (!pythonPath) {
    throw new Error("VIBELUTION_PYTHON_PATH or PYTHON is required for the launcher API bridge");
  }
  const paths = createDesktopPathsForApp();
  const method = String(payload.init?.method ?? "GET").toUpperCase();
  const body = payload.init?.body;
  const args = [
    resolve(paths.workspaceRoot, "scripts", "vibelution_desktop_entry.py"),
    "--action",
    "launcher-api",
    "--launcher-api-path",
    path,
    "--launcher-api-method",
    method,
    ...(body !== undefined ? ["--launcher-api-body", JSON.stringify(body)] : []),
    "--output",
    "json",
    "--workspace",
    paths.workspaceRoot,
    "--config",
    launcherBootstrap.operatorConfigPath || String(desktopEnv.VIBELUTION_CONFIG_PATH || "").trim(),
    "--no-browser"
  ];
  const raw = await runPythonJsonBridge({
    pythonPath,
    args,
    cwd: paths.workspaceRoot,
    failureLabel: "launcher api bridge",
    maxBytes: LAUNCHER_API_JSON_BRIDGE_MAX_BYTES,
    timeoutMs: launcherApiBridgeTimeoutMs(path, method),
    signal,
    killPolicy: "child",
    mutation: method !== "GET"
  });
  const parsed = parsePythonJsonBridgePayload<{ ok?: boolean; payload?: unknown; message?: string }>(
    raw,
    "launcher api bridge"
  );
  if (!parsed || typeof parsed.ok !== "boolean") {
    throw invalidPythonJsonBridgePayload("launcher api bridge", "returned an invalid result shape");
  }
  if (parsed.ok !== true) {
    throw new Error(parsed.message || "launcher api bridge failed");
  }
  return parsed.payload;
}

async function reclaimExpiredIsolatedStops(): Promise<void> {
  if (!projectControlPlaneAutomaticLifecycle) return;
  // A writeRegistry that died between write and rename leaves a .<hex>.instances.json
  // sibling behind; sweep those first so the registry stays the only snapshot this
  // pass can read.
  await sweepOrphanRegistryTemps(instancesRegistryPath());
  const result = await reconcileOrphanedInstanceRegistry({
    registryPath: instancesRegistryPath(),
    pythonPath: desktopPythonPath()
  });
  if (result.retained.length > 0) {
    console.warn(
      `Isolated runtime reconciliation retained ${result.retained.length} in-flight registry row(s) because retirement was not verified.`
    );
  }
}

function scheduleLauncherStatusCliRefresh(): void {
  if (launcherBootstrap === null) {
    return;
  }
  void reclaimExpiredIsolatedStops()
    .catch((error: unknown) => {
      console.warn(error instanceof Error ? error.message : String(error));
    })
    .finally(() => {
      void launcherStateStore.refresh("launcher_status_refresh");
    });
}

/**
 * The Python runtime-manager daemon that used to fulfil deferred restart
 * intents is not started on the Electron-owned product path (ADR 0009 I6).
 * Electron main now polls the durable intents and executes the agreed
 * "restart when the active work ends" request through the same main-line
 * lifecycle entry the tray uses, so the promise made when the restart was
 * refused keeps holding.
 */
const DEFERRED_RESTART_FULFILLMENT_INTERVAL_MS = 10_000;

async function runDeferredRestartFulfillmentOnce(): Promise<void> {
  if (deferredRestartFulfillmentInFlight || launcherBootstrap === null) {
    return;
  }
  const paths = createDesktopPathsForApp();
  deferredRestartFulfillmentInFlight = true;
  try {
    await fulfillDeferredRestartIntentOnce({
      workspaceRoot: paths.workspaceRoot,
      runtimeManagerDir: resolveRuntimeManagerDir(paths.workspaceRoot),
      notBefore: projectControlPlaneRecoveryNotBefore,
      listActiveWork: async () => (await listMainWorkbenchActiveWork()).activeWorkRuns,
      // Same guard observations the restart path uses (shared decision): the
      // dead-backend escape settles zombie snapshots instead of bouncing
      // forever when every registered backend handle is verifiably gone.
      readRegisteredBackendPids: () =>
        registeredBackendTreePids(readLauncherStateFile(launcherStatePath(paths.workspaceRoot))),
      pidAlive: knownPidIsAlive,
      settleActiveWorkOnDeadBackend: () => {
        finalizeWorkRunsForStoppedBackend({ workspaceRoot: paths.workspaceRoot });
      },
      // A person asking for a restart outranks a running task: only the
      // self-evolution supervisor and assistant runtime maintenance keep
      // waiting for idle.
      interruptActiveWorkFor: (intent) => !deferredRestartWaitsForIdle(intent.requestedBy),
      submitRestart: async (interruptActiveWork, intentId) =>
        await orchestrateLauncherLifecycle("restart", { schemaVersion: 1, path: "restart" },
          interruptActiveWork ? "operator-restart" : "forwarded",
          undefined, undefined, undefined, undefined, undefined, intentId)
    });
  } catch (error: unknown) {
    console.warn(error instanceof Error ? error.message : String(error));
  } finally {
    deferredRestartFulfillmentInFlight = false;
  }
}

function startDeferredRestartFulfillment(): void {
  if (deferredRestartFulfillmentTimer !== null) {
    return;
  }
  deferredRestartFulfillmentTimer = setInterval(() => {
    void runDeferredRestartFulfillmentOnce();
  }, DEFERRED_RESTART_FULFILLMENT_INTERVAL_MS);
  deferredRestartFulfillmentTimer.unref?.();
}

function stopDeferredRestartFulfillment(): void {
  if (deferredRestartFulfillmentTimer !== null) {
    clearInterval(deferredRestartFulfillmentTimer);
    deferredRestartFulfillmentTimer = null;
  }
}

function launcherStateStatSignature(path: string): string {
  try {
    const stat = statSync(path);
    return `${stat.mtimeMs}:${stat.size}`;
  } catch {
    return "missing";
  }
}

function scheduleLauncherStateFileHint(): void {
  if (launcherStateHintTimer !== null) {
    clearTimeout(launcherStateHintTimer);
  }
  launcherStateHintTimer = setTimeout(() => {
    launcherStateHintTimer = null;
    launcherStateHintBackoff.recordFire();
    for (const gate of launcherStateFileHintGates) {
      gate.markRefreshStarted();
    }
    void launcherStateStore.refresh("file_change");
  }, launcherStateHintBackoff.currentDelayMs());
}

function startLauncherStateFileHints(paths: DesktopPaths): void {
  stopLauncherStateFileHints();
  const localAppData = String(desktopEnvironment().LOCALAPPDATA || "").trim();
  const runtimeDir = dirname(launcherStatePath(paths.workspaceRoot));
  const statePath = resolve(runtimeDir, "state.json");
  const portsPath = resolve(runtimeDir, "ports.json");
  const gitDir = resolve(paths.workspaceRoot, ".git");
  const localVibelutionRoot = localAppData ? resolve(localAppData, "Vibelution") : "";
  const instancesPath = localVibelutionRoot ? resolve(localVibelutionRoot, "instances.json") : "";
  const extraStatTargets = instancesPath ? [instancesPath] : [];
  const statTargets = [statePath, portsPath, ...extraStatTargets];
  // Per-target evidence policy. A refresh's own side effects must never
  // become fresh evidence — the instance registry lockdir create/remove
  // (instances.json.lockdir + release markers), sqlite -wal/-shm churn, CLI
  // bridge logs, and `git status` index rewrites all happen BECAUSE a refresh
  // ran. Only the allowlisted names prove an observed fact moved; null
  // events go through the target's signature gate.
  const watchPolicies: {
    target: string;
    allowedNames: ReadonlySet<string>;
    gate: LauncherStateFileHintGate;
  }[] = [
    {
      target: runtimeDir,
      allowedNames: new Set(["state.json", "ports.json"]),
      gate: createLauncherStateFileHintGate({
        observedPaths: [statePath, portsPath],
        statSignature: launcherStateStatSignature
      })
    },
    {
      // Branch switches and commit advances move HEAD/ORIG_HEAD/packed-refs;
      // `index`/`index.lock`/`*.lock` churn is produced by git status itself.
      target: gitDir,
      allowedNames: new Set(["HEAD", "ORIG_HEAD", "packed-refs"]),
      gate: createLauncherStateFileHintGate({
        // Git changes this directory when a linked checkout is added or removed,
        // even when HEAD stays put and no project backend writes instances.json.
        observedPaths: [resolve(gitDir, "HEAD"), resolve(gitDir, "packed-refs"), resolve(gitDir, "worktrees")],
        statSignature: launcherStateStatSignature
      })
    },
    ...(instancesPath ? [{
      // The registry lock lives next to instances.json: its lockdir
      // create/remove cycles on every refresh must stay ignored.
      target: localVibelutionRoot,
      allowedNames: new Set(["instances.json"]),
      gate: createLauncherStateFileHintGate({
        observedPaths: [instancesPath],
        statSignature: launcherStateStatSignature
      })
    }] : [])
  ];
  launcherStateFileHintGates = watchPolicies.map((policy) => policy.gate);
  for (const target of statTargets) {
    launcherStateStatSignatures.set(target, launcherStateStatSignature(target));
  }
  for (const policy of watchPolicies) {
    try {
      const watcher = watch(policy.target, { persistent: false }, (_event, filename) => {
        if (filename !== null) {
          if (!policy.allowedNames.has(filename.toString())) return;
          scheduleLauncherStateFileHint();
          return;
        }
        // Windows ReadDirectoryChangesW reports filename=null for churn
        // anywhere in the watched directory. A null event alone is not
        // evidence: require a real stat-signature change of this target's
        // observed files, and merge away null events inside the post-refresh
        // quiet window, or the refresh would keep re-triggering itself.
        if (policy.gate.consumeNullFilenameEvent()) {
          scheduleLauncherStateFileHint();
        }
      });
      watcher.on("error", () => undefined);
      launcherStateWatchers.push(watcher);
    } catch {
      // Missing runtime paths are covered by the stat-only safety check below.
    }
  }
  launcherStateStatTimer = setInterval(() => {
    // Each gate samples its own observed paths (state/port files, git
    // HEAD/packed-refs, instances.json) — never side-effect files.
    let changed = false;
    for (const gate of launcherStateFileHintGates) {
      if (gate.consumeStatPoll()) {
        changed = true;
      }
    }
    for (const target of extraStatTargets) {
      const next = launcherStateStatSignature(target);
      if (launcherStateStatSignatures.get(target) !== next) {
        launcherStateStatSignatures.set(target, next);
        changed = true;
      }
    }
    if (changed) {
      scheduleLauncherStateFileHint();
    }
  }, 30_000);
  launcherStateStatTimer.unref?.();
}

function stopLauncherStateFileHints(): void {
  launcherActiveReleaseWatcher?.stop();
  launcherActiveReleaseWatcher = null;
  if (launcherStateHintTimer !== null) {
    clearTimeout(launcherStateHintTimer);
    launcherStateHintTimer = null;
  }
  if (launcherStateStatTimer !== null) {
    clearInterval(launcherStateStatTimer);
    launcherStateStatTimer = null;
  }
  launcherStateFileHintGates = [];
  reconcileDeadlineScheduler.clear();
  for (const watcher of launcherStateWatchers) {
    watcher.close();
  }
  launcherStateWatchers = [];
  launcherStateStatSignatures.clear();
}

async function invokeLauncherModelSettings(payload: unknown) {
  const access = launcherModelSettingsSwitch.then(async () => {
    if (shutdownApproved) return null;
    const env = desktopEnvironment();
    const input = {
      workspaceRoot: createDesktopPathsForApp().workspaceRoot,
      pythonPath: String(env.VIBELUTION_PYTHON_PATH || env.PYTHON || "").trim(),
      operatorConfigPath: launcherBootstrap?.operatorConfigPath
        || String(env.VIBELUTION_CONFIG_PATH || "").trim(),
      env,
    };
    if (!input.pythonPath || !input.operatorConfigPath) return null;
    const scope = JSON.stringify([input.workspaceRoot, input.pythonPath, input.operatorConfigPath]);
    if (launcherModelSettingsWorker?.scope !== scope) {
      await launcherModelSettingsWorker?.client.close();
      launcherModelSettingsWorker = null;
      if (shutdownApproved) return null;
      launcherModelSettingsWorker = { scope, client: new ModelSettingsWorkerClient(input) };
    }
    return launcherModelSettingsWorker.client;
  });
  launcherModelSettingsSwitch = access.then(() => undefined, () => undefined);
  const client = await access;
  return client ? await client.invoke(payload) : {
    ok: false as const,
    error: { code: LAUNCHER_IPC_HOST_NOT_READY, message: "本地模型配置服务尚未就绪。" },
  };
}

async function closeLauncherModelSettingsWorker(installContext?: () => void): Promise<void> {
  const closing = launcherModelSettingsSwitch.then(async () => {
    const owned = launcherModelSettingsWorker;
    launcherModelSettingsWorker = null;
    await owned?.client.close();
    if (!shutdownApproved) installContext?.();
  });
  launcherModelSettingsSwitch = closing.then(() => undefined, () => undefined);
  await closing;
}

function resolveLauncherIpcHost() {
  if (launcherIpcHost !== null) {
    return launcherIpcHost;
  }
  launcherIpcHost = createLauncherIpcHost({
    invokeModelSettings: invokeLauncherModelSettings,
    resolveContext: async () => {
      if (launcherBootstrap === null) {
        return null;
      }
      try {
        const context = await resolveDesktopActionLoopContext(launcherBootstrap);
        return {
          launcherOrigin: context.launcherOrigin,
          controlToken: context.controlToken
        };
      } catch {
        return null;
      }
    },
    resolveWindowTruth: currentLauncherWindowTruth,
    orchestrateLifecycle: async (operation, payload) => {
      launcherStateStore.markReconciliation(`lifecycle:${operation}`);
      try {
        return await orchestrateLauncherLifecycle(operation, payload);
      } finally {
        scheduleLauncherStatusCliRefresh();
      }
    },
    orchestrateBranchInstance: async (operation, payload) => {
      launcherStateStore.markReconciliation(`branch_lifecycle:${operation}`);
      try {
        return await orchestrateBranchInstanceLifecycle(operation, payload);
      } finally {
        scheduleLauncherStatusCliRefresh();
      }
    },
    restartLatestShell: review => restartLauncherToLatestBuild(true, "open", { review: review ?? null }),
    orchestrateLauncherApi: async (path, payload) => {
      const result = path === "freshness" ? await currentLauncherUpdateFreshness() : await orchestrateLauncherApi(path, payload);
      if (String(payload.init?.method ?? "GET").toUpperCase() !== "GET") {
        scheduleLauncherStatusCliRefresh();
      }
      return result;
    },
    resolveLocalStatus: () => launcherStateStore.projectStatus(),
    resolveLocalBranchInstances: () => serverProjectView(launcherStateStore.projectBranchInstances(), "branches"),
    resolveLifecycleInFlight: (instanceId) => {
      const snapshot = launcherLifecycleSupervisor.snapshot(instanceId);
      return snapshot === null
        ? null
        : { operation: snapshot.operation, phase: snapshot.phase };
    }
  });
  return launcherIpcHost;
}

ipcMain.handle(IPC_CHANNELS.launcherInvoke, async (event, payload: LauncherIpcInvokePayload) => {
  if (!isTrustedLauncherControlFrame(event)) throw new Error("blocked launcher window sender");
  if (projectRecall && typeof payload?.path === "string" && payload.path.split(/[?#]/, 1)[0] === "branch-instances") await projectRecall;
  if ((!launcherBootstrap || !windowProvider) && payload?.schemaVersion === 1 && typeof payload.path === "string"
      && payload.path.split(/[?#]/, 1)[0] === "branch-instances"
      && (!payload.init?.method || payload.init.method === "GET")) {
    return { ok: false, error: { code: "LAUNCHER_PROJECT_NOT_SELECTED", message: "LAUNCHER_PROJECT_NOT_SELECTED" } };
  }
  const route = typeof payload?.path === "string" ? payload.path.split(/[?#]/, 1)[0] : "";
  const review = route === "restart-latest-shell" ? takeUpdateReview(event.sender) : undefined;
  const result = await resolveLauncherIpcHost().invoke(payload, review);
  if (route === "freshness") recordUpdateReview(event.sender, result.ok ? result.payload : null);
  return result;
});

// The workbench window has no launcherInvoke bridge; this narrow verb lets it
// reach the same restart orchestration as the Launcher panel without widening
// the general Launcher IPC surface. The payload must mirror what the panel
// renderer sends for "restart" so the web side can normalize both answers alike.
ipcMain.handle(IPC_CHANNELS.requestWorkbenchRestart, async (event, trigger?: string) => {
  assertTrustedIpcSender(event, trustedIpcOrigins());
  const normalizedTrigger = String(trigger ?? "").trim();
  return await resolveLauncherIpcHost().invoke({
    schemaVersion: 1,
    path: "restart",
    init: {
      method: "POST",
      ...(normalizedTrigger ? { headers: { "X-Vibelution-Launcher-Trigger": normalizedTrigger } } : {})
    }
  });
});

// Advisory shell staleness (frontend snapshot behind, window still usable)
// is not a workbench restart. This verb is the update banner's explicit
// request to replace the resident shell.
ipcMain.handle(IPC_CHANNELS.requestWorkbenchShellUpdate, async (event) => {
  assertTrustedIpcSender(event, trustedIpcOrigins());
  return await resolveLauncherIpcHost().invoke({
    schemaVersion: 1,
    path: "restart-latest-shell",
    init: { method: "POST" }
  }, takeUpdateReview(event.sender));
});

ipcMain.handle(IPC_CHANNELS.requestWindowClose, (event) => {
  const provider = windowProvider;
  if (provider === null) throw new Error("Managed window provider is unavailable.");
  return requestRendererWindowClose(event,
    () => BrowserWindow.fromWebContents(event.sender),
    (windowId, senderUrl) => provider.requestRendererWorkbenchClose(windowId, senderUrl));
});

ipcMain.handle(IPC_CHANNELS.readThemeAuthority, async (event) => {
  const scope = workbenchThemeScope(event, windowProvider);
  if (scope !== "main" && !launcherAssistantWindow?.isThemeSender(event)) return { code: scope === "local" ? "local" : "unavailable" };
  return await themeAuthority.read();
});
ipcMain.handle(IPC_CHANNELS.setThemeAuthority, async (event, value: unknown) => {
  const isAuthorized = () => workbenchThemeScope(event, windowProvider) === "main" || launcherAssistantWindow?.isThemeSender(event) === true;
  if (!isAuthorized() || !value || typeof value !== "object" || Array.isArray(value)) return { code: "unavailable" };
  const data = value as Record<string, unknown>;
  if (Object.keys(data).sort().join(",") !== "epoch,revision,theme,writeId" || (data.theme !== "light" && data.theme !== "dark")
      || typeof data.epoch !== "string" || typeof data.writeId !== "string" || !/^[0-9a-f]{32}$/.test(data.writeId)
      || !Number.isSafeInteger(data.revision) || Number(data.revision) < 0) return { code: "unavailable" };
  const expected = data.epoch === "" && data.revision === 0 ? null : { epoch: data.epoch, revision: data.revision as number };
  return await themeAuthority.set(data.theme, expected, undefined, isAuthorized,
    launcherAssistantWindow?.isThemeSender(event) ? "assistant" : "workbench", data.writeId);
});
ipcMain.handle(IPC_CHANNELS.themeProjectionResult, (event, value: unknown) => {
  const actor = workbenchThemeScope(event, windowProvider) === "main" ? "workbench"
    : launcherAssistantWindow?.isThemeSender(event) ? "assistant" : null;
  if (!actor || !value || typeof value !== "object" || Array.isArray(value)) return;
  const data = value as Record<string, unknown>;
  if (Object.keys(data).sort().join(",") !== "epoch,revision,state" || typeof data.epoch !== "string"
      || !Number.isSafeInteger(data.revision) || !["applied", "conflict", "unavailable"].includes(String(data.state))) return;
  themeProjection.acknowledge({ epoch: data.epoch, revision: data.revision as number }, actor, data.state as "applied" | "conflict" | "unavailable");
});

ipcMain.handle(IPC_CHANNELS.getLauncherFreshness, async (event) => {
  assertTrustedIpcSender(event, trustedIpcOrigins(event));
  const value = await currentLauncherUpdateFreshness();
  recordUpdateReview(event.sender, value);
  return value;
});

ipcMain.handle(IPC_CHANNELS.showLauncherWindow, async (event) => {
  assertTrustedIpcSender(event, trustedIpcOrigins(event));
  if (windowProvider === null) {
    throw new Error("Launcher window is unavailable.");
  }
  return await windowProvider.openLauncher();
});

ipcMain.handle(IPC_CHANNELS.returnToDesktop, (event) => {
  if (!isTrustedLauncherControlFrame(event)) {
    throw new Error("blocked launcher window sender");
  }
  const window = BrowserWindow.fromWebContents(event.sender);
  if (!window || window.isDestroyed()) throw new Error("Launcher window is unavailable.");
  window.close();
});

function launcherProjects() {
  return new LauncherProjects(app.getPath("userData"), {
    registered: () => {
      const profile = resolveDesktopLaunchSettings({
        env: process.env, cliArgs: { ...desktopCliArgs, assistant: false }, fileExists: () => false,
        resourcesRoot: process.resourcesPath, userDataRoot: app.getPath("userData"),
      });
      return [...(launcherAssistantProjects?.integrationRoots() ?? []), profile.workspaceRoot];
    },
    instances: async () => Object.values((await readRegistry(instancesRegistryPath())).instances)
      .map(entry => entry.projectRoot || ""),
    server: serverProjects,
  });
}

let projectRecall: Promise<void> | undefined;
let assistantProjectSelection: Promise<{ connected: boolean; remembered?: boolean }> | null = null;
async function restoreLastProject() {
  if (shutdownApproved || windowProvider || assistantProjectSelection || projectControlPlaneStartup) return;
  projectRecall = (async () => {
    const root = await launcherProjects().restore();
    if (!root || shutdownApproved || windowProvider || assistantProjectSelection || projectControlPlaneStartup) return;
    // Management only: do not reap, launch a backend, or replay old requests.
    if (await ensureProjectControlPlane(root, true) && !shutdownApproved) startProjectControlPlaneObservers();
  })().catch(() => console.warn("launcher.project.restore_unavailable"));
  try { await projectRecall; } finally { projectRecall = undefined; }
}

ipcMain.handle(IPC_CHANNELS.listProjects, (event) => {
  if (!isTrustedLauncherControlFrame(event)) throw new Error("blocked launcher window sender");
  return launcherProjects().list();
});

ipcMain.handle(IPC_CHANNELS.selectProject, (event, id?: unknown) => {
  if (!isTrustedLauncherControlFrame(event)) {
    throw new Error("blocked launcher window sender");
  }
  if (assistantProjectSelection) return assistantProjectSelection;
  const operation = (async () => {
    if (shutdownApproved) return { connected: false };
    if (projectRecall) await projectRecall;
    if (shutdownApproved) return { connected: false };
    if (windowProvider && launcherBootstrap) return { connected: true };
    const catalog = launcherProjects();
    let root: string;
    if (id !== undefined) {
      if (typeof id !== "string" || !/^[a-f0-9]{64}$/.test(id)) throw new Error("ASSISTANT_PROJECT_UNAVAILABLE");
      root = await catalog.resolveChoice(id);
    } else {
      const selection = await dialog.showOpenDialog({ title: "选择要管理的 Vibelution 项目", properties: ["openDirectory"] });
      if (selection.canceled || selection.filePaths.length !== 1 || shutdownApproved) return { connected: false };
      try { root = await catalog.validateFolder(selection.filePaths[0]); }
      catch { throw new Error("ASSISTANT_LAUNCHER_UNAVAILABLE"); }
    }
    if (shutdownApproved) return { connected: false };
    if (!await ensureProjectControlPlane(root, true) || shutdownApproved) throw new Error("ASSISTANT_LAUNCHER_UNAVAILABLE");
    const remembered = await catalog.remember(root).then(() => true, () => false);
    await windowProvider!.openLauncher();
    await flushPendingPublicDeepLinks();
    startProjectControlPlaneObservers();
    return { connected: true, remembered };
  })();
  assistantProjectSelection = operation;
  void operation.finally(() => { if (assistantProjectSelection === operation) assistantProjectSelection = null; }).catch(() => undefined);
  return operation;
});

ipcMain.handle(IPC_CHANNELS.getLauncherState, (event) => {
  if (!isTrustedLauncherControlFrame(event)) throw new Error("blocked launcher window sender");
  return launcherStateStore.snapshot();
});

ipcMain.handle(IPC_CHANNELS.refreshLauncherState, async (event) => {
  if (!isTrustedLauncherControlFrame(event)) throw new Error("blocked launcher window sender");
  await reclaimExpiredIsolatedStops();
  return await launcherStateStore.refresh("user_recheck");
});

async function startOrFocusWorkbenchFromProductEntryOnShell(): Promise<void> {
  const provider = windowProvider;
  if (provider === null) {
    pendingOpenWorkbenchRequest = true;
    return;
  }
  pendingOpenWorkbenchRequest = false;
  markWorkbenchOpenRequested();
  try {
    await startOrFocusWorkbenchFromProductEntry({
      startLifecycle: () => orchestrateLauncherLifecycle("start", { schemaVersion: 1, path: "open" })
    });
  } finally {
    scheduleLauncherStatusCliRefresh();
  }
}

async function requestOpenWorkbenchFromSecondInstance(): Promise<void> {
  const provider = windowProvider;
  if (provider === null) {
    pendingOpenWorkbenchRequest = true;
    return;
  }
  const bootstrap = launcherBootstrap;
  if (bootstrap !== null) {
    const paths = createDesktopPathsForApp();
    await recoverDesktopControlContext(paths, bootstrap, provider, "second_instance_open_workbench");
  }
  await startOrFocusWorkbenchFromProductEntryOnShell();
}

async function applyPendingProjectSlot(
  projectRoot: string,
  lifecycleCommand = "",
  provenance: LauncherLifecycleProvenance = "operator",
  options: LaunchRequestMetadata & { hiddenPresentation?: boolean; workspaceRoot?: string } = {}
): Promise<void> {
  const operation = lifecycleCommand.trim().toLowerCase();
  if (["stop", "force-stop", "shutdown", "close"].includes(operation))
    return await applyPendingProjectSlotImpl(projectRoot, lifecycleCommand, provenance, options);
  return await withProjectAdmission(() => registeredAdmissionRoot(projectRoot.trim()), ticket =>
    applyPendingProjectSlotImpl(projectRoot, lifecycleCommand, provenance, options, ticket));
}

async function applyPendingProjectSlotImpl(
  projectRoot: string,
  lifecycleCommand = "",
  provenance: LauncherLifecycleProvenance = "operator",
  options: LaunchRequestMetadata & { hiddenPresentation?: boolean; workspaceRoot?: string } = {},
  admission?: ProjectAdmissionTicket
): Promise<void> {
  const hiddenPresentation = options.hiddenPresentation === true;
  const wanted = projectRoot.trim();
  if (!wanted) {
    return;
  }
  let receipt: ReturnType<typeof beginLaunchRequestReceipt> | null = null;
  try {
    // The native entry's integration workspace and selected slot are distinct.
    // Legacy envelopes may use the installed profile; never guess from a slot.
    if (!await ensureProjectControlPlane(options.workspaceRoot || "")) throw new Error("PROJECT_CONTROL_PLANE_UNAVAILABLE");
    receipt = beginLaunchRequestReceipt({
      shellRoot: createDesktopPathsForApp().workspaceRoot,
      projectRoot: wanted, operation: options.launchRequestOperation || lifecycleCommand, requestId: options.launchRequestId,
      handoffFromPid: options.launchRequestHandoffPid
    });
    if (receipt.duplicate) return;
    if (windowProvider === null || launcherBootstrap === null) {
      // A second-instance launch can arrive while the primary Electron shell is
      // still bootstrapping. Wait for the same control-plane boundary instead of
      // dropping the lifecycle command after merely starting Electron.
      await launcherControlPlaneReady;
    }
    const provider = windowProvider;
    if (provider === null || launcherBootstrap === null) {
      pendingProjectRoot = wanted;
      receipt.failed("launcher_unavailable", "Launcher 控制面不可用，启动未执行。");
      return;
    }
    pendingProjectRoot = "";
    const requested = lifecycleCommand.trim().toLowerCase();
    if (!hiddenPresentation && PROJECT_SLOT_LIFECYCLE_COMMANDS.has(requested)
      && normalizeInstanceKey(wanted) === normalizeInstanceKey(createDesktopPathsForApp().workspaceRoot)) {
      // The shell already owns this exact project. Its lifecycle verifies the
      // backend and opens the window; unrelated inventory cannot admit it.
      if (options.launchRequestId) {
        await handleMainLineLaunchRequest(requested, provenance, options, receipt, wanted);
        return;
      }
      const result = await orchestrateLauncherLifecycle(requested, {
        schemaVersion: 1,
        path: "project-slot"
      }, provenance);
      if (!result.accepted) {
        receipt.failed(result.code || "lifecycle_rejected", result.message || "Launcher 拒绝了生命周期请求。");
        return;
      }
      receipt.dispatched();
      return;
    }
    await launcherStateStore.refresh("project_slot");
    let items = parseBranchInstanceRecords(launcherStateStore.projectBranchInstances());
    const needsLookup = () => {
      try {
        planProjectSlot({ items, projectRoot: wanted, lifecycleCommand: "status" });
        return false;
      } catch {
        return true;
      }
    };
    if (needsLookup()) {
      items = parseBranchInstanceRecords(
        await orchestrateLauncherApi("branch-instances", {
          schemaVersion: 1,
          path: "branch-instances",
          init: { method: "GET" }
        })
      );
    }
    const plan = planProjectSlot({
      items,
      projectRoot: wanted,
      lifecycleCommand
    });
    if (plan.operation) {
      let result: { accepted: boolean; code?: string; message?: string };
      if (plan.isMain) {
        if (options.launchRequestId) {
          await handleMainLineLaunchRequest(plan.operation, provenance, options, receipt, wanted);
          return;
        }
        result = await orchestrateLauncherLifecycle(plan.operation, {
          schemaVersion: 1,
          path: "project-slot"
        }, provenance);
      } else {
        result = await orchestrateBranchInstanceLifecycle(plan.operation, {
          schemaVersion: 1,
          path: `branch-instances/${plan.operation}`,
          init: {
            method: "POST",
            body: {
              instanceId: plan.instanceId,
              ...(hiddenPresentation ? { hiddenPresentation: true } : {})
            }
          }
        }, provenance);
      }
      if (!result.accepted) {
        receipt.failed(result.code || "lifecycle_rejected", result.message || "Launcher 拒绝了生命周期请求。");
        return;
      }
    }
    receipt.dispatched();
    const windowAction = projectSlotWindowAction(plan);
    if (windowAction === "none") {
      // The isolated-start supervisor opens the instance-scoped window only
      // after that generation passes HTTP readiness. Opening the shared
      // Workbench window here leaves an unowned ghost window after stop.
      return;
    }
    let url = plan.url;
    try {
      await launcherStateStore.refresh("project_slot");
      url = planProjectSlot({
        items: parseBranchInstanceRecords(launcherStateStore.projectBranchInstances()),
        projectRoot: wanted,
        lifecycleCommand: "status"
      }).url || url;
    } catch {
      // Keep the planned URL when the refreshed list is still settling.
    }
    if (!url) {
      throw new Error(`工作区已匹配但没有可打开的地址：${plan.instanceId}`);
    }
    admission?.check();
    if (windowAction === "instance") {
      await provider.openOrFocusInstanceWorkbench({
        instanceId: plan.instanceId,
        url,
        ...(hiddenPresentation ? { present: false } : {})
      });
      return;
    }
    currentWorkbenchUrl = url;
    markWorkbenchOpenRequested();
    await provider.openOrFocusWorkbench(url);
  } catch (error: unknown) {
    const detail = error instanceof Error ? error.message : String(error);
    receipt?.failed("launch_preparation_failed", detail);
    notifyDesktopTray("Vibelution", `应用工作区失败：${detail.slice(0, 300)}`, "warning");
  } finally {
    startProjectControlPlaneObservers();
  }
}

/** A single project control plane can attach after the resident assistant. */
async function ensureProjectControlPlane(workspaceRoot = "", managementOnly = false): Promise<boolean> {
  if (projectControlPlaneStartup !== null) return await projectControlPlaneStartup;
  if (launcherBootstrap !== null && windowProvider !== null) return true;
  let deferredWorkspace = "";
  projectControlPlaneStartup = (async () => {
    await app.whenReady();
    if (shutdownApproved) return false;
    const current = desktopLaunchSettings();
    const deferred = current.assistant === true || !current.workspaceRoot;
    projectControlPlaneAutomaticLifecycle = !managementOnly;
    projectControlPlaneRecoveryNotBefore = managementOnly ? Date.now() : undefined;
    if (deferred) {
      await closeLauncherModelSettingsWorker(() => {
        projectControlPlaneLaunchSettings = resolveDeferredProjectLaunchSettings({
          env: process.env, cliArgs: desktopCliArgs, resourcesRoot: process.resourcesPath,
          userDataRoot: app.getPath("userData"),
        }, workspaceRoot, current.configPath);
      });
    }
    if (shutdownApproved) return false;
    const paths = createDesktopPathsForApp();
    if (deferred) {
      deferredWorkspace = paths.workspaceRoot;
      claimElectronDesktopShellOwner(deferredWorkspace);
    }
    // Opening a project must not relaunch the already-resident assistant.
    await bootstrapProjectControlPlane(paths, !deferred, !managementOnly);
    if (launcherBootstrap === null || windowProvider === null || shutdownApproved) return false;
    assistantOnly = false;
    return true;
  })();
  try { return await projectControlPlaneStartup; }
  catch (error) {
    // A failed first human selection must not poison future attempts or leave
    // that project claiming a live control plane. Never undo a published owner.
    if (launcherBootstrap === null && windowProvider === null) {
      try { if (deferredWorkspace) releaseElectronDesktopShellOwner(deferredWorkspace); }
      catch { console.warn("ASSISTANT_PROJECT_OWNER_RELEASE_FAILED"); }
      await closeLauncherModelSettingsWorker(() => { projectControlPlaneLaunchSettings = null; });
      projectControlPlaneStartup = null;
    }
    throw error;
  }
}

async function bootstrapProjectControlPlane(paths: DesktopPaths, allowShellRefresh = true, restoreLifecycle = true): Promise<void> {
  if (restoreLifecycle) {
    await reapManagedRuntimeOnDesktopStart({
      stopManagedRuntime,
      stopLeftoverPythonLauncher: stopOwnedPythonLauncherService,
      recordEvent: async (event) => {
        await recordElectronSupervisorEvent(launcherBootstrap, event);
      }
    });
    await reclaimExpiredIsolatedStops();
  }
  if (desktopCliArgs.smoke) {
    await runSmokeAndQuit(paths);
    return;
  }
  // URL discovery is read-only and independent of shell readiness. Publish
  // the control plane only after readiness; retire the child on refresh/error.
  const initialWorkbenchUrlController = new AbortController();
  const initialWorkbenchUrl = resolveInitialWorkbenchUrl(paths, initialWorkbenchUrlController.signal);
  let deepLinkRegistration: ReturnType<typeof registerPackagedDeepLinks>;
  try {
    if (allowShellRefresh && await refreshPackagedDesktopShellIfStale(thenLifecycleFromDesktopCli(desktopCliArgs), startupMainLineLaunchRequest)) {
      return;
    }
    deepLinkRegistration = registerPackagedDeepLinks(paths);
    launcherBootstrap = await bootstrapMainOwnedLauncher(paths, initialWorkbenchUrl);
  } finally {
    initialWorkbenchUrlController.abort();
    await initialWorkbenchUrl;
  }
  electronStartupStage = "tray_ready";
  const trayStartedAtMs = performance.now();
  windowProvider = createWindowProvider(paths, launcherBootstrap);
  resolveLauncherControlPlaneReady?.();
  resolveLauncherControlPlaneReady = null;
  // Publish only for a real, ready Windows product shell. Node-based main
  // tests and unmigrated layouts cannot touch an operator's runtime files.
  if (app.isPackaged && process.platform === "win32" && process.versions.electron) {
    try {
      const runtimeHome = resolveActiveCanonicalRuntimeHome(paths.workspaceRoot);
      if (runtimeHome) {
        const transport = await startNativeLauncherStartTransport({
          workspaceRoot: paths.workspaceRoot,
          runtimeDir: join(runtimeHome, "launcher"),
          identity: captureElectronOwnerIdentity(),
          onStart: async () => {
            try {
              return await orchestrateLauncherLifecycle(
                "start", { schemaVersion: 1, path: "start" }, "operator", undefined, undefined, true
              );
            } catch (error: unknown) {
              console.warn(error instanceof Error ? error.message : String(error));
              return { schemaVersion: 1, accepted: false, operation: "start", code: "native_start_failed",
                message: "Launcher 未确认启动成功，请查看控制面日志。" };
            }
          }
        });
        const retireTransport = () => { void transport.close().catch(() => undefined); };
        app.once("quit", retireTransport);
        process.once("exit", retireTransport);
      }
    } catch {
      console.warn("Native start transport unavailable; the compatibility entry remains active.");
    }
  }
  updateLauncherWindowTruth();
  // Management attachment cannot replay an earlier request. A later explicit
  // restart retains the normal lifecycle rules for superseding old requests.
  startDeferredRestartFulfillment();
  desktopTray?.destroy();
  desktopTray = createDesktopTray(paths, {
    openAssistant: () => {
      if (launcherAssistantWindow) void launcherAssistantWindow.open().then(() => flushAssistantMigrationFeedback?.()).catch(() => console.warn("ASSISTANT_WINDOW_FAILED"));
      else showAssistantStartupWait?.();
    },
    openLauncher: () => {
      void windowProvider?.openLauncher().catch((error: unknown) => {
        console.warn(error instanceof Error ? error.message : String(error));
      });
    },
    listInstances: async () => {
      return classifyTrayBranchInstances(launcherStateStore.projectBranchInstances());
    },
    getFreshness: async () => {
      const raw = launcherStateStore.projectFreshness();
      const freshness = typeof raw === "object" && raw !== null ? raw as Record<string, unknown> : {};
      return {
        current: freshness.current === true ? true : freshness.current === false ? false : null,
        label: typeof freshness.label === "string" && freshness.label.trim()
          ? freshness.label.trim()
          : "Launcher 代码版本：未知"
      };
    },
    restartLauncher: () => {
      void runTrayRestartLauncher();
    },
    startInstance: (instanceId, label) => {
      void runTrayBranchInstance("start", instanceId, `启动 ${label}`);
    },
    stopInstance: (instanceId, label) => {
      void runTrayBranchInstance("stop", instanceId, `停止 ${label}`);
    },
    stopAll: () => {
      void runTrayStopAll();
    }
  });
  if (restoreLifecycle) startPeriodicShellFreshnessWatch();
  if (restoreLifecycle) {
    startWorkbenchBackendWatchdogLoop();
    void maybeRestoreTrayRestartAllPending();
  }
  const trayStartupEvents: RuntimeSceneElectronEvent[] = [{
    eventCode: "electron.tray.created",
    message: "Electron system tray created.",
    fields: { provider: "electron" }
  }, {
    eventCode: "electron.launcher.supervisor.started",
    message: "Electron launcher supervisor started.",
    fields: {
      provider: "electron",
      deepLinkRegistrationAttempted: deepLinkRegistration.attempted,
      deepLinkRegistrationRegistered: deepLinkRegistration.registered,
      deepLinkRegistrationReason: deepLinkRegistration.reason
    }
  }, {
    eventCode: "electron.launcher_service.started",
    message: "Electron main is the Launcher control plane; leftover Python launcher is not attached.",
    fields: {
      mode: launcherBootstrap?.mode ?? "",
      launcherBackendPid: launcherBootstrap?.launcherBackendPid ?? 0
    }
  }, {
    eventCode: "electron.tray.ready",
    message: "Lightweight tray started.",
    fields: electronStartupFields({
      provider: "electron",
      stage: "tray_ready",
      stageDurationMs: electronStageElapsedMs(trayStartedAtMs)
    })
  }];
  // Capture the ready timestamp now; observational I/O must not delay first open.
  scheduleTelemetryWithoutWaiting(async () => {
    for (const event of trayStartupEvents) {
      await recordElectronSupervisorEvent(launcherBootstrap, event);
    }
  });
}

function startProjectControlPlaneObservers(): void {
  if (projectControlPlaneObserversStarted) return;
  if (launcherBootstrap === null || windowProvider === null || shutdownApproved) {
    return;
  }
  projectControlPlaneObserversStarted = true;
  // Startup state writes must not launch full Git/status scans alongside
  // backend admission. One fresh read also covers hints missed meanwhile.
  const paths = createDesktopPathsForApp();
  startLauncherStateFileHints(paths);
  if (!app.isPackaged) {
    // Install after hints: their reset also disposes this release watcher.
    launcherActiveReleaseWatcher = startLauncherActiveReleaseWatcher({
      buildsRoot: join(paths.workspaceRoot, "web", ".vibelution-builds"),
      onChange: () => {
        windowProvider?.refreshLauncherIfReleaseChanged();
      }
    });
    windowProvider.refreshLauncherIfReleaseChanged();
  }
  scheduleLauncherStatusCliRefresh();
}

if (runPrimaryWhenReady) {
app.whenReady()
  .then(async () => {
    const workspaceRoot = String(desktopEnvironment().VIBELUTION_WORKSPACE_ROOT || "").trim();
    assistantOnly = desktopCliArgs.assistant === true || !workspaceRoot;
    // An empty project registry is valid for the packaged resident assistant.
    // Project-only paths are constructed only after this independent startup.
    const paths: DesktopPaths = workspaceRoot ? createDesktopPathsForApp() : {
      schemaVersion: 1, desktopBundleRoot: resolveDesktopBundleRoot(import.meta.url), resourcesRoot: process.resourcesPath,
      userDataRoot: app.getPath("userData"), workspaceRoot: "",
    };
    if (workspaceRoot && desktopCliArgs.launchRequestId && !desktopCliArgs.projectRoot) {
      const operation = desktopCliArgs.launchRequestOperation || desktopCliArgs.lifecycleCommand;
      const receipt = beginLaunchRequestReceipt({ shellRoot: workspaceRoot, projectRoot: workspaceRoot,
        operation, requestId: desktopCliArgs.launchRequestId, handoffFromPid: desktopCliArgs.launchRequestHandoffPid });
      if (receipt.duplicate) { shutdownApproved = true; app.quit(); return; }
      startupMainLineLaunchRequest = { ...desktopCliArgs, launchRequestOperation: operation, receipt };
    }
    if (workspaceRoot) claimElectronDesktopShellOwner(paths.workspaceRoot);
    if (localDebuggingEnabled) {
      try {
        const retireDebugging = await publishLocalDebugging(app.getPath("userData"), paths.workspaceRoot, captureElectronOwnerIdentity(),
          workspaceRoot ? undefined : join(paths.userDataRoot, "assistant", "desktop_debug.json"));
        app.once("quit", retireDebugging);
      } catch (error) {
        console.warn("Local desktop debugging unavailable", error);
      }
    }
    const launcherDistRootInput = {
      resourcesRoot: paths.resourcesRoot,
      workspaceRoot: paths.workspaceRoot,
      packaged: app.isPackaged,
      env: desktopEnvironment()
    };
    registerLauncherAppProtocolHandle({
      // Resolve per request: the shell stays resident in the tray while
      // frontend rebuilds switch the active release pointer.
      resolveDistRoot: () => resolveLauncherDistRoot({ ...launcherDistRootInput,
        workspaceRoot: String(desktopEnvironment().VIBELUTION_WORKSPACE_ROOT || ""), env: desktopEnvironment() })
    });
    if (!desktopCliArgs.smoke) {
      if (!desktopCliArgs.workbenchCloseCanary) {
        const reportRemoteAccessError = () => console.warn("ASSISTANT_REMOTE_ACCESS_UNAVAILABLE");
        void openAssistantRemoteAccess(paths.userDataRoot,
          () => shutdownApproved || launcherAssistantStopping || launcherAssistantStartupAbort.signal.aborted
            ? null : launcherAssistantHost, reportRemoteAccessError).then(remote => {
          if (!remote) return;
          if (shutdownApproved) remote.close();
          else app.once("will-quit", remote.close);
        }).catch(reportRemoteAccessError);
      }
      const assistantStartup = startLauncherAssistant(paths);
      if (assistantOnly) {
        await completeAssistantOnlyStartup(assistantStartup, process.argv.slice(1));
        return;
      }
      void assistantStartup.catch(() => console.warn("ASSISTANT_START_FAILED"));
    }
    if (!await ensureProjectControlPlane(workspaceRoot)) return;
    const rawUrl = findVibelutionDeepLinkArg(process.argv.slice(1));
    if (rawUrl) {
      await handlePublicDeepLinkUrl(rawUrl, "startup");
    }
    await flushPendingPublicDeepLinks();
    const firstLifecycle = String(desktopCliArgs.lifecycleCommand || "").trim().toLowerCase();
    const deferWorkbenchOpen = shouldDeferWorkbenchOpenUntilLifecycleStart(firstLifecycle);
    const openWorkbenchIntent = pendingOpenWorkbenchRequest
      && !desktopCliArgs.workbenchCloseCanary
      && !deferWorkbenchOpen;
    if (openWorkbenchIntent) {
      electronStartupStage = "workbench_window_ready";
      await startOrFocusWorkbenchFromProductEntryOnShell();
    }
    if (deferWorkbenchOpen) {
      pendingOpenWorkbenchRequest = false;
    }
    if (desktopCliArgs.workbenchCloseCanary) {
      if (launcherBootstrap === null || windowProvider === null) {
        throw new Error("Launcher bootstrap is unavailable for workbench close canary.");
      }
      await openWorkbenchForCloseCanary(paths, launcherBootstrap, windowProvider);
      return;
    }
    // A resident shell with a project must serve the assistant even when no
    // window was requested: only the open path runs the backend gate, so a
    // relaunch without `--open-workbench` used to leave port 8000 empty.
    if (!pendingProjectRoot && shouldEnsureResidentBackend({
      smoke: desktopCliArgs.smoke,
      assistantOnly: desktopCliArgs.assistant === true,
      pendingOpenWorkbench: openWorkbenchIntent,
      lifecycleCommand: firstLifecycle,
      controlPlaneReady: launcherBootstrap !== null
    })) {
      void ensureResidentWorkbenchBackendOnStartup();
    }
    if (pendingProjectRoot) {
      await applyPendingProjectSlot(pendingProjectRoot, firstLifecycle, desktopLifecycleProvenance, {
        launchRequestId: desktopCliArgs.launchRequestId,
        launchRequestOperation: desktopCliArgs.launchRequestOperation,
        launchRequestHandoffPid: desktopCliArgs.launchRequestHandoffPid,
        hiddenPresentation: desktopCliArgs.hiddenPresentation
      });
    } else if (firstLifecycle && firstLifecycle !== "status" && windowProvider !== null) {
      if (startupMainLineLaunchRequest) {
        await handleMainLineLaunchRequest(firstLifecycle, desktopLifecycleProvenance,
          desktopCliArgs, startupMainLineLaunchRequest.receipt);
      } else if (firstLifecycle === "open") {
        pendingOpenWorkbenchRequest = false;
        markWorkbenchOpenRequested();
        await startOrFocusWorkbenchFromProductEntryOnShell().catch((error: unknown) => {
          console.warn(error instanceof Error ? error.message : String(error));
        });
      } else {
        await handleSecondInstanceLifecycleCommand(firstLifecycle, desktopLifecycleProvenance);
      }
    }
    // T6: window actions are orchestrated by Electron main; the Python desktop
    // action claim loop is no longer polled. startDesktopActionLoop stays
    // available for shutdown bookkeeping but is not started here.
    if (!desktopCliArgs.openWorkbench && !desktopCliArgs.projectRoot) {
      scheduleTelemetryWithoutWaiting(() =>
        recordElectronStartupSummaryOnce(launcherBootstrap, {
          outcome: "succeeded",
          failureStage: "",
          desktopSessionRegistered,
          workbenchOpen: false
        })
      );
    }
  })
  .finally(() => {
    startProjectControlPlaneObservers();
  })
  .catch(async (error: unknown) => {
    startupMainLineLaunchRequest?.receipt.failed("launch_preparation_failed",
      error instanceof Error ? error.message : String(error));
    await drainTelemetryWithDeadline(() =>
      recordElectronStartupSummaryOnce(launcherBootstrap, {
        outcome: "failed",
        failureStage: electronStartupStage,
        errorType: error instanceof Error ? error.name : "Error",
        desktopSessionRegistered,
        workbenchOpen: false
      })
    );
    console.error(error instanceof Error ? error.message : String(error));
    // Project bootstrap failure must not tear down the independent assistant.
    await launcherAssistantStarting?.catch(() => undefined);
    if (!launcherAssistantHost) app.quit();
  });
}

app.on("second-instance", (_event, argv, _workingDirectory, additionalData) => {
  const secondInstanceProvenance = resolveSingleInstanceProvenance(additionalData);
  try {
    const secondCli = resolveSingleInstanceCliIntent(additionalData);
    const intent = resolveSecondInstanceIntent({
      assistant: secondCli.assistant,
      deepLinkUrl: findVibelutionDeepLinkArg(argv) ?? "",
      projectRoot: secondCli.projectRoot,
      openWorkbench: secondCli.openWorkbench,
      hiddenPresentation: secondCli.hiddenPresentation,
      lifecycleCommand: secondCli.lifecycleCommand
    });
    if (intent.action === "open_assistant") {
      void requestOpenAssistantFromSecondInstance(intent.hiddenPresentation).catch(() => console.warn("ASSISTANT_WINDOW_FAILED"));
      return;
    }
    if (intent.action === "handle_deep_link") {
      void handlePublicDeepLinkUrl(intent.rawUrl, "second_instance");
      return;
    }
    if (intent.action === "apply_project") {
      void applyPendingProjectSlot(intent.projectRoot, intent.lifecycleCommand, secondInstanceProvenance, {
        launchRequestId: secondCli.launchRequestId,
        launchRequestOperation: secondCli.launchRequestOperation,
        launchRequestHandoffPid: secondCli.launchRequestHandoffPid,
        workspaceRoot: secondCli.workspaceRoot,
        hiddenPresentation: intent.hiddenPresentation
      }).catch((error: unknown) => {
        console.warn(error instanceof Error ? error.message : String(error));
      });
      return;
    }
    if (intent.action === "lifecycle") {
      void (secondCli.launchRequestId
        ? handleSecondInstanceLifecycleCommand(intent.command, secondInstanceProvenance, secondCli)
        : ensureProjectControlPlane(secondCli.workspaceRoot).then(ready => ready
          ? handleSecondInstanceLifecycleCommand(intent.command, secondInstanceProvenance) : undefined)).finally(() => {
          startProjectControlPlaneObservers();
        }).catch((error: unknown) => {
        console.warn(error instanceof Error ? error.message : String(error));
      });
      return;
    }
    if (intent.action === "open_workbench") {
      void ensureProjectControlPlane(secondCli.workspaceRoot).then(ready => ready
        ? requestOpenWorkbenchFromSecondInstance() : undefined).finally(() => {
          startProjectControlPlaneObservers();
        }).catch((error: unknown) => {
        console.warn(error instanceof Error ? error.message : String(error));
      });
      return;
    }
    if (intent.action === "focus_existing_shell") {
      void requestOpenAssistantFromSecondInstance(false).catch(() => console.warn("ASSISTANT_WINDOW_FAILED"));
    }
  } catch {
    console.warn("ASSISTANT_MODE_CONFLICT");
  }
});

async function handleSecondInstanceLifecycleCommand(
  command: string,
  provenance: LauncherLifecycleProvenance = "operator",
  launchRequest?: LaunchRequestMetadata & { workspaceRoot?: string }
): Promise<void> {
  if (launchRequest?.launchRequestId) {
    await handleMainLineLaunchRequest(command, provenance, launchRequest);
    return;
  }
  if (assistantOnly) { focusExistingDesktopShell(); return; }
  if (launcherBootstrap === null || windowProvider === null) {
    // Electron emits second-instance after ready, but the primary app may not
    // have finished its asynchronous Launcher bootstrap yet.
    await launcherControlPlaneReady;
  }
  if (command === "status") {
    focusExistingDesktopShell();
    return;
  }
  if (command === "toggle") {
    if (launcherBootstrap === null) {
      return;
    }
    try {
      const context = await resolveDesktopActionLoopContext(launcherBootstrap);
      const summary = await fetchLauncherStatusSummary(context);
      const observed = String(summary.observedState || "").trim().toLowerCase();
      await orchestrateLauncherLifecycle(
        observed === "open" || observed === "running" || observed === "starting" ? "stop" : "start",
        { schemaVersion: 1, path: "toggle" },
        provenance
      );
    } catch (error: unknown) {
      notifyDesktopTray("Vibelution", `切换失败：${error instanceof Error ? error.message.slice(0, 220) : String(error)}`, "warning");
    }
    return;
  }
  if (command === "close-window") {
    // Window-level close intent forwarded by the Runtime Manager queue
    // (browser-missing auto-close and request-exit enqueue close_workbench
    // without stopManager). It runs the same controlled workbench close
    // transaction the workbench window close button uses - never an app-shell
    // "stop", and entirely in-process: no console window is created and no
    // subprocess is spawned on this lane.
    try {
      await requestTransactionalWorkbenchClose(createDesktopPathsForApp(), launcherBootstrap);
    } catch (error: unknown) {
      const detail = error instanceof Error ? error.message : String(error);
      notifyDesktopTray("Vibelution", `关闭工作台失败：${detail.slice(0, 300)}`, "warning");
    }
    return;
  }
  const operation = command === "rebuild-and-start" ? "rebuild-and-start" : command;
  try {
    await orchestrateLauncherLifecycle(operation, { schemaVersion: 1, path: command }, provenance);
  } catch (error: unknown) {
    const detail = error instanceof Error ? error.message : String(error);
    notifyDesktopTray("Vibelution", `Launcher 命令失败：${detail.slice(0, 300)}`, "warning");
  }
}

/** Observe the existing owner all the way to READY, including pre-queue rejects. */
async function handleMainLineLaunchRequest(
  command: string,
  provenance: LauncherLifecycleProvenance,
  metadata: LaunchRequestMetadata & { workspaceRoot?: string },
  existingReceipt?: LaunchRequestReceipt,
  requestedProjectRoot?: string
): Promise<void> {
  const workspaceRoot = metadata.workspaceRoot || createDesktopPathsForApp().workspaceRoot;
  const operation = metadata.launchRequestOperation || command;
  const executionOperation = command === "open" ? "start" : command;
  let receipt = existingReceipt;
  try {
    receipt ??= beginLaunchRequestReceipt({
      shellRoot: workspaceRoot, projectRoot: workspaceRoot, operation,
      requestId: metadata.launchRequestId, handoffFromPid: metadata.launchRequestHandoffPid
    });
    if (receipt.duplicate) return;
    if (!await ensureProjectControlPlane(workspaceRoot)) throw new Error("PROJECT_CONTROL_PLANE_UNAVAILABLE");
    const currentRoot = normalizeInstanceKey(realpathSync.native(createDesktopPathsForApp().workspaceRoot));
    if (normalizeInstanceKey(realpathSync.native(workspaceRoot)) !== currentRoot
      || (requestedProjectRoot && normalizeInstanceKey(realpathSync.native(requestedProjectRoot)) !== currentRoot)) {
      receipt.failed("launcher_workspace_mismatch", "请求工作区与当前 Launcher 绑定的工作区不一致，未执行请求。");
      return;
    }
    // Forwarded requests keep join semantics and the active-work guard. Explicit
    // operator restart/rebuild-and-start commands reuse operator-restart for
    // interrupt authority; every other declared provenance passes through
    // unchanged. Runtime Manager automatic operations arrive as "forwarded".
    const effectiveProvenance: LauncherLifecycleProvenance =
      provenance === "operator"
        && (executionOperation === "restart" || executionOperation === "rebuild-and-start")
        ? "operator-restart"
        : provenance;
    if (effectiveProvenance !== provenance) {
      // Forensic trail: a local operator restart or rebuild-and-start was
      // granted interrupt authority over active work (operator -> operator-restart).
      console.warn(`LAUNCH_REQUEST_PROVENANCE_UPGRADE operation=${executionOperation} declared=${provenance} effective=${effectiveProvenance}`);
    }
    const result = await orchestrateLauncherLifecycle(executionOperation, { schemaVersion: 1, path: command }, effectiveProvenance,
      undefined, undefined, false, undefined, { ...metadata, launchRequestOperation: operation, receipt });
    if (!result.accepted) {
      receipt.failed(result.code || "lifecycle_rejected", result.message || "Launcher 拒绝了生命周期请求。");
    } else if (!receipt.handedOff()) {
      // Queue acknowledgement and queued automatic restarts are not READY.
      if (!result.commandId) throw new Error("LAUNCH_REQUEST_COMMAND_ID_MISSING");
      if (result.code === "restart_queued" || result.code === "joined_in_flight_restart") {
        receipt.dispatched(result.commandId);
        // The deferred pass only fires in an idle window, and the turn that
        // queued this restart is itself the active work: bound the wait so a
        // restart never sits on "dispatched" for as long as the operator works.
        const queueTimer = setTimeout(() => {
          receipt?.failed(
            "restart_queue_timeout",
            "重启请求排队超过 20 秒仍未执行：当前有任务在运行。请先点「停止任务」再重启，或等待该任务结束。"
          );
        }, 20_000);
        (queueTimer as unknown as { unref?: () => void }).unref?.();
      } else {
        receipt.completed(result.commandId, ["start", "restart", "rebuild-and-start"].includes(operation));
      }
    }
  } catch (error: unknown) {
    receipt?.failed("launch_preparation_failed", error instanceof Error ? error.message : String(error));
    if (!receipt) console.warn("LAUNCH_REQUEST_RECEIPT_PERSISTENCE_FAILED");
  }
}

app.on("open-url", (event, rawUrl) => {
  event.preventDefault();
  void handlePublicDeepLinkUrl(rawUrl, "open_url");
});

app.on("before-quit", (event) => {
  if (assistantOnly) shutdownApproved = true;
  if (shutdownApproved && !launcherModelSettingsExitReady) {
    event.preventDefault();
    launcherModelSettingsExitPromise ??= closeLauncherModelSettingsWorker().then(() => {
      launcherModelSettingsExitReady = true;
      app.quit();
    }).catch(() => { console.warn("MODEL_SETTINGS_WORKER_CLOSE_FAILED"); });
    return;
  }
  if (shutdownApproved && launcherAssistantStarting && !launcherAssistantExitReady) {
    event.preventDefault();
    void stopLauncherAssistant().then(() => app.quit()).catch(() => console.warn("ASSISTANT_STOP_FAILED"));
    return;
  }
  if (shutdownApproved) {
    if (!assistantOnly) releaseElectronDesktopShellOwner(createDesktopPathsForApp().workspaceRoot);
    stopLauncherStateFileHints();
    stopDeferredRestartFulfillment();
    desktopTray?.destroy();
    desktopTray = null;
    stopDesktopActionLoop();
    stopWorkbenchBackendWatchdogLoop();
    return;
  }
  event.preventDefault();
  void requestDesktopShellExit().catch((error: unknown) => {
    console.warn(error instanceof Error ? error.message : String(error));
  });
});

app.on("window-all-closed", () => {
  // Keep the lightweight tray app running after the Launcher/workbench windows close.
});

app.on("will-quit", () => {
  stopLauncherStateFileHints();
  stopDeferredRestartFulfillment();
  stopWorkbenchBackendWatchdogLoop();
});
