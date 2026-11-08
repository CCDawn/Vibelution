import { describe, expect, it } from "vitest";

import navigationSource from "../app/LauncherNavigation.tsx?raw";
import homeRouteSource from "./LauncherRoute.tsx?raw";
import routeSource from "./LauncherToolsRoute.tsx?raw";
import developerModePanelSource from "./LauncherDeveloperModePanel.tsx?raw";
import developerModePanelStylesSource from "./LauncherDeveloperModePanel.styles.ts?raw";
import developerModePanelStyles from "./LauncherDeveloperModePanel.styles";
import diagnosticsPanelSource from "./LauncherDiagnosticsPanel.tsx?raw";
import diagnosticsPanelStylesSource from "./LauncherDiagnosticsPanel.styles.ts?raw";
import diagnosticsPanelStyles from "./LauncherDiagnosticsPanel.styles";
import projectMaintenancePanelSource from "./LauncherProjectMaintenancePanel.tsx?raw";
import projectMaintenancePanelStylesSource from "./LauncherProjectMaintenancePanel.styles.ts?raw";
import projectMaintenancePanelStyles from "./LauncherProjectMaintenancePanel.styles";
import startupSettingsPanelSource from "./LauncherStartupSettingsPanel.tsx?raw";
import startupSettingsPanelStylesSource from "./LauncherStartupSettingsPanel.styles.ts?raw";
import startupSettingsPanelStyles from "./LauncherStartupSettingsPanel.styles";
import portSettingsPanelSource from "./LauncherPortSettingsPanel.tsx?raw";
import portSettingsPanelStylesSource from "./LauncherPortSettingsPanel.styles.ts?raw";
import portSettingsPanelStyles from "./LauncherPortSettingsPanel.styles";
import processMonitorPanelSource from "./LauncherProcessMonitorPanel.tsx?raw";
import processMonitorPanelStylesSource from "./LauncherProcessMonitorPanel.styles.ts?raw";
import processMonitorPanelStyles from "./LauncherProcessMonitorPanel.styles";
import branchInstancesPanelSource from "./LauncherBranchInstancesPanel.tsx?raw";
import branchInstancesPanelStylesSource from "./LauncherBranchInstancesPanel.styles.ts?raw";
import branchInstancesPanelStyles from "./LauncherBranchInstancesPanel.styles";
import registryDiagnosticsSource from "./launcherRegistryDiagnostics.ts?raw";
import registryBannerSource from "./LauncherRegistryDiagnosticsBanner.tsx?raw";
import stylesSource from "./LauncherRoute.styles.ts?raw";
import { launcherRouteStyles as styles } from "./LauncherRoute.styles";
import launcherApiSource from "../api/launcher.ts?raw";
import routerSource from "../app/router.tsx?raw";
import shellSource from "../app/AppShell.tsx?raw";
import settingsMenuSource from "../app/AppShellSettingsMenu.tsx?raw";
import launcherShellSource from "../app/LauncherShell.tsx?raw";
import launcherShellStylesSource from "../app/LauncherShell.styles.ts?raw";

const routeStylesSource = stylesSource;
const launcherPanelStylesSource = [
  developerModePanelStylesSource,
  diagnosticsPanelStylesSource,
  projectMaintenancePanelStylesSource,
  startupSettingsPanelStylesSource,
  portSettingsPanelStylesSource,
  processMonitorPanelStylesSource,
  branchInstancesPanelStylesSource,
].join("\n");

const sourceSlice = (source: string, startMarker: string, endMarker: string): string => {
  const startIndex = source.indexOf(startMarker);
  expect(startIndex).toBeGreaterThanOrEqual(0);
  const endIndex = source.indexOf(endMarker, startIndex + startMarker.length);
  expect(endIndex).toBeGreaterThan(startIndex);
  return source.slice(startIndex, endIndex);
};

describe("LauncherRoute layout contract", () => {
  it("routes launcher controls through VUI primitives", () => {
    expect(routeSource).toContain("from \"../components/vui\"");
    expect(developerModePanelSource).toContain("from \"../components/vui\"");
    expect(startupSettingsPanelSource).toContain("from \"../components/vui\"");
    expect(portSettingsPanelSource).toContain("from \"../components/vui\"");
    expect(branchInstancesPanelSource).toContain("from \"../components/vui\"");
    expect(branchInstancesPanelStyles.statusTable).toBeTypeOf("string");
    expect(branchInstancesPanelStyles.statusTable).toContain("w-full");
    expect(developerModePanelSource).toContain('from "./LauncherDeveloperModePanel.styles"');
    expect(diagnosticsPanelSource).toContain('from "./LauncherDiagnosticsPanel.styles"');
    expect(projectMaintenancePanelSource).toContain('from "./LauncherProjectMaintenancePanel.styles"');
    expect(projectMaintenancePanelSource).toContain("<VTabs");
    expect(projectMaintenancePanelSource).toContain("listClassName={styles.segmentedControl}");
    expect(projectMaintenancePanelStyles.segmentedTrigger).toContain("data-[state=active]");
    expect(startupSettingsPanelSource).toContain('from "./LauncherStartupSettingsPanel.styles"');
    expect(portSettingsPanelSource).toContain('from "./LauncherPortSettingsPanel.styles"');
    expect(developerModePanelSource).not.toContain("LauncherRoute.styles");
    expect(diagnosticsPanelSource).not.toContain("LauncherRoute.styles");
    expect(projectMaintenancePanelSource).not.toContain("LauncherRoute.styles");
    expect(startupSettingsPanelSource).not.toContain("LauncherRoute.styles");
    expect(portSettingsPanelSource).not.toContain("LauncherRoute.styles");
    expect(routeSource).not.toContain("<VButton");
    expect(branchInstancesPanelSource).toContain("<VButton");
    expect(developerModePanelSource).toContain("<VButton");
    expect(startupSettingsPanelSource).toContain("<VButton");
    expect(portSettingsPanelSource).toContain("<VButton");
    expect(startupSettingsPanelSource).toContain("<VSettingsRow");
    expect(developerModePanelSource).toContain("<VStringSelect");
    expect(startupSettingsPanelSource).toContain("<VStringSelect");
    expect(portSettingsPanelSource).toContain("<VNativeInput");
    expect(routeSource).not.toMatch(/<button\b/);
    expect(routeSource).not.toMatch(/<select\b/);
    expect(routeSource).not.toMatch(/<textarea\b/);
    expect(developerModePanelSource).not.toMatch(/<button\b/);
    expect(developerModePanelSource).not.toMatch(/<input\b/);
    expect(developerModePanelSource).not.toMatch(/<select\b/);
    expect(developerModePanelSource).not.toMatch(/<textarea\b/);
    expect(startupSettingsPanelSource).not.toMatch(/<button\b/);
    expect(startupSettingsPanelSource).not.toMatch(/<input\b/);
    expect(startupSettingsPanelSource).not.toMatch(/<select\b/);
    expect(startupSettingsPanelSource).not.toMatch(/<textarea\b/);
    expect(portSettingsPanelSource).not.toMatch(/<button\b/);
    expect(portSettingsPanelSource).not.toMatch(/<input\b/);
    expect(portSettingsPanelSource).not.toMatch(/<select\b/);
    expect(portSettingsPanelSource).not.toMatch(/<textarea\b/);
    expect(portSettingsPanelStyles.panel).toContain("overflow-hidden");
  });

  it("uses shell language state without loading the full app dictionary", () => {
    expect(routeSource).toContain("const lang = useLauncherLanguage()");
    expect(homeRouteSource).toContain("const lang = useLauncherLanguage()");
    expect(routeSource).not.toContain("useShellI18n");
    expect(routeSource).not.toContain("useAppI18n");
    expect(routeSource).not.toContain("../i18n/dictionary");
    expect(routeSource).not.toContain("../i18n/useAppI18n");
  });

  it("loads secondary launcher panels as lazy route packs (T4)", () => {
    expect(homeRouteSource).toContain('import { LauncherStartupSettingsPanel } from "./LauncherStartupSettingsPanel"');
    expect(routeSource).not.toContain('import("./LauncherStartupSettingsPanel")');
    expect(routeSource).toContain('import { LauncherPortSettingsPanel } from "./LauncherPortSettingsPanel"');
    expect(routeSource).toContain('import("./LauncherProjectMaintenancePanel")');
    expect(routeSource).toContain('import("./LauncherDeveloperModePanel")');
    expect(routeSource).toContain('import("./LauncherDiagnosticsPanel")');
    expect(routeSource).not.toMatch(/import \{ LauncherDiagnosticsPanel \} from/);
    expect(routeSource).toContain("<Suspense");
    expect(routerSource).toContain("const LauncherToolsRoute = lazyRoute");
    expect(routerSource).toContain('{ path: "tools", ...guardedLazyElement(<LauncherToolsRoute />, "launcher", "launcher-tools") }');
    expect(routerSource).toContain("const LauncherAssistantWorkspaceRoute = lazyRoute");
    expect(routerSource).toContain('{ path: "assistant", ...guardedLazyElement(<LauncherAssistantWorkspaceRoute />, "launcher", "launcher") }');
  });

  it("mounts the Launcher as an independent top-level control surface", () => {
    expect(homeRouteSource).toContain('import "../design/route-css/workbench-secondary.tailwind.css"');
    expect(routerSource).toContain("const LauncherProjectRoute = lazyRoute");
    expect(routerSource).toContain('path: "/launcher"');
    expect(routerSource).toContain("element: <LauncherShell />");
    expect(routerSource).toContain('guardedLazyElement(<LauncherProjectRoute />, "launcher", "launcher")');
    expect(routerSource).not.toContain('{ path: "launcher", element: lazyElement(<LauncherRoute />) }');
    expect(shellSource).toContain("LazyAppShellSettingsMenu");
    // The launcher hand-off lives in the settings gear menu (the retired
    // utility menu held the same link).
    expect(settingsMenuSource).toContain('href="/launcher"');
    expect(settingsMenuSource).toContain('target="_blank"');
    expect(settingsMenuSource).toContain('zh ? "打开启动器" : "Open launcher"');
    expect(launcherShellSource).toContain('data-shell="launcher"');
    expect(launcherShellSource).toContain('data-browser-role="launcher_control_surface"');
    expect(launcherShellSource).toContain('reason: "launcher_shell_mounted"');
    expect(launcherShellSource).toContain("<Outlet />");
    expect(launcherShellSource).toContain("<LauncherNavigation");
    expect(launcherShellSource).toContain("<VSplitWorkspace");
    expect(launcherShellSource).not.toContain("<nav");
    expect(launcherShellSource).not.toContain("NavLink");
    expect(launcherShellSource).toContain('data-vui-app="launcher"');
    expect(launcherShellSource).toContain("className={styles.root}");
    expect(launcherShellStylesSource).toContain("text-vui-fg-primary");
  });

  it("uses the typed launcher lifecycle API client", () => {
    expect(routeSource).toContain("getLauncherStatus");
    expect(routeSource).toContain("getLauncherBranchInstances");
    expect(launcherApiSource).toContain("branch-instances");
    expect(launcherApiSource).toContain("requestBranchInstanceCleanup");
    expect(branchInstancesPanelSource).toContain("VConfirmDialog");
    expect(branchInstancesPanelSource).not.toContain("BRANCH_INSTANCE_PAGE_SIZE");
    // Lifecycle start/stop/force-stop/restart share one action path with AppShell.
    expect(routeSource).toContain('useWorkbenchLifecycleActions("launcher_route")');
    expect(routeSource).toContain("requestLifecycle(operation)");
    expect(routeSource).toContain("requestBranchInstanceLifecycle");
    expect(routeSource).toContain("buildAllInstanceMonitorRows");
    expect(routeSource).not.toContain("startLauncherBundle");
    expect(routeSource).not.toContain("stopLauncherBundle");
    expect(routeSource).not.toContain("forceStopLauncherBundle");
    expect(routeSource).not.toContain("restartLauncherBundle");
    expect(routeSource).toContain("updateLauncherStartupSettings");
    expect(routeSource).toContain("updateLauncherDeveloperMode");
    expect(routeSource).toContain("previewLauncherDeveloperCleanup");
    expect(routeSource).toContain("applyLauncherDeveloperCleanup");
    expect(routeSource).not.toContain("updateWorkbenchWindowMode");
    expect(routeSource).toContain("reattachLauncherSupervisor");
    expect(routeSource).toContain("queryKeys.launcherStatus()");
    expect(routeSource).toContain("queryKeys.launcherDeveloperNoiseOverview()");
    expect(routeSource).toContain("queryKeys.runtimeSummary()");
  });

  it("uses the Electron state event instead of periodic launcher polling", () => {
    expect(routeSource).toContain("isControlPlaneIdle");
    expect(routeSource).toContain("onLauncherStateChanged");
    expect(routeSource).toContain("queryClient.setQueryData(queryKeys.launcherState(), snapshot)");
    expect(routeSource).toContain('queryKey: ["launcher", "branch-instances"]');
    expect(routeSource).not.toContain("refetchIntervalInBackground");
    expect(routeSource).not.toContain("resolvePollingInterval");
    expect(routeSource).not.toContain("resolveLauncherStatusPollingInterval");
    expect(routeSource).toContain("const controlPlaneIdle = isControlPlaneIdle(evidence)");
    expect(routeSource).toContain("const controlBusy = controlMutation.isPending && !(controlPlaneIdle && lifecycleSettled)");
    expect(routeSource).toContain("const busy = controlBusy || supervisorMutation.isPending");
    expect(routeSource).toContain("const projectSummary = selectedIsCurrent");
    expect(routeSource).toContain("const startDisabled = selectedIsCurrent");
    expect(routeSource).toContain("const startDisabledReason = launcherControlPlaneStarting");
    expect(routeSource).toContain("startDisabledReason");
    expect(routeSource).toContain("startDisabledBusy");
    expect(routeSource).toContain("const destructiveActionDisabled = selectedIsCurrent");
    expect(routeSource).toContain("lifecycleActionDisabledActiveWork");
    const lifecycleDisabledRegion = routeSource.slice(
      routeSource.indexOf("const destructiveActionDisabled = selectedIsCurrent"),
      routeSource.indexOf("const destructiveActionDisabledReason"),
    );
    expect(lifecycleDisabledRegion).not.toContain("activeWorkCount");
    expect(routeSource).toContain("const stopDisabled = selectedIsCurrent");
    expect(routeSource).toContain("destructiveActionDisabled || activeWorkCount > 0 || closeCommandInFlight");
    expect(routeSource).toContain("const stopDisabledReason = selectedIsCurrent");
    expect(routeSource).toContain("stopDisabledClosed");
    expect(routeSource).toContain("stopDisabledInFlight");
    expect(routeSource).toContain("restartDisabledClosed");
    expect(routeSource).toContain("actionsStartOnly");
    expect(routeSource).toContain("controlPlaneHasCommandType(evidence, [\"close_workbench\", \"force_close_workbench\"])");
    expect(routeSource).toContain("const forceStopDisabled = selectedIsCurrent");
    expect(routeSource).toContain("forceStopDisabledReason");
    expect(routeSource).toContain("forceStopDisabledInFlight");
    expect(routeSource).not.toContain("VWorkbenchPowerMenu");
    expect(routeSource).not.toContain("disabledReason={startDisabledReason}");
    expect(routeSource).not.toContain("tooltip={copy.start}");
    expect(routeSource).not.toContain("stopDisabled={stopDisabled}");
    expect(routeSource).not.toContain("forceStopDisabled={forceStopDisabled}");
    expect(routeSource).not.toContain("restartDisabled={destructiveActionDisabled}");
    expect(branchInstancesPanelSource).toContain("onLifecycle");
    expect(branchInstancesPanelSource).toContain("onStopMany");
    expect(branchInstancesPanelSource).toContain('onLifecycle?.(item.id, recovering ? "restart" : "start")');
    expect(routeSource).toContain("lifecycleIntents");
    expect(routeSource).toContain("acceptLifecycleIntent");
    expect(routeSource).toContain("shouldApplyLifecycleMutationFeedback");
    expect(routeSource).toContain("requestInstanceLifecycle");
    expect(routeSource).toContain("lifecycleIntentRejectMessage");
    expect(routeSource).toContain("lifecycle_intent_duplicate");
    expect(routeSource).toContain("return { accepted: false, reason }");
    expect(routeSource).toContain("return { accepted: true }");
    expect(routeSource).toContain("onSettled:");
    expect(routeSource).not.toContain("lifecycleInFlightRef");
    expect(routeSource).not.toContain("optimisticBranchOperation");
    expect(homeRouteSource).toContain("lifecycleIntents");
    expect(homeRouteSource).toContain("acceptLifecycleIntent");
    expect(homeRouteSource).toContain("settleLifecycleIntentTable");
    expect(homeRouteSource).toContain("requestInstanceLifecycle");
    expect(homeRouteSource).toContain("pendingOperation={lifecycleIntents}");
    expect(routeSource.match(/shouldApplyLifecycleMutationFeedback/g)?.length ?? 0).toBeGreaterThanOrEqual(4);
    expect(branchInstancesPanelSource).toContain("isPending={stopBusy}");
    expect(branchInstancesPanelSource).toContain("const singleLifecycleButton = inFlightStart || stopBusy");
    expect(branchInstancesPanelSource).not.toContain("isPending={startBusy || stopBusy}");
    expect(branchInstancesPanelSource).not.toContain("isPending={state === \"starting\" || state === \"restarting\"}");
    expect(branchInstancesPanelSource).toContain("startingOrRestarting");
    expect(branchInstancesPanelSource).toContain("openClickGuardsRef");
    expect(branchInstancesPanelSource).toContain("const startBusy");
    expect(branchInstancesPanelSource).toContain("isDisabled={stopBusy}");
  });

  it("keeps recovery actions available for a non-current instance with stale health", () => {
    const destructiveActionSlice = sourceSlice(
      routeSource,
      "const destructiveActionDisabled =",
      "const destructiveActionDisabledReason =",
    );
    const stopSlice = sourceSlice(routeSource, "const stopDisabled =", "const stopDisabledReason =");
    const forceStopSlice = sourceSlice(routeSource, "const forceStopDisabled =", "const forceStopDisabledReason =");

    expect(destructiveActionSlice).toContain(": controlMutation.isPending;");
    expect(stopSlice).toContain(": controlMutation.isPending;");
    expect(forceStopSlice).toContain(": controlMutation.isPending;");
    expect(destructiveActionSlice).not.toContain("!selectedAlive");
    expect(stopSlice).not.toContain("!selectedAlive");
    expect(forceStopSlice).not.toContain("!selectedAlive");
  });

  it("routes non-current force-stop through the branch lifecycle action", () => {
    expect(homeRouteSource).toContain('Extract<LauncherOperation, "start" | "stop" | "force-stop" | "restart">');
    expect(homeRouteSource).toContain("onLifecycle={requestInstanceLifecycle}");
    expect(branchInstancesPanelSource).toContain("canForceStopInstance");
    expect(branchInstancesPanelSource).toContain('onLifecycle?.(item.id, "force-stop")');
    expect(branchInstancesPanelSource).toContain("isDisabled={lifecyclePending}");
    expect(branchInstancesPanelSource).toContain("setForceStopId(item.id)");
    expect(branchInstancesPanelSource).toContain("canForceStopInstance(item)");
    expect(branchInstancesPanelSource).toContain("forceStopId");
    // The affordance is tiered by verified process liveness: the inline button
    // variant and the overflow menu entry are both gated on the tier.
    expect(branchInstancesPanelSource).toContain("forceStopTier(item, pendingOperation)");
    expect(branchInstancesPanelSource).toContain('variant={forceStopTierValue === "danger" ? "danger" : "secondary"}');
    expect(branchInstancesPanelSource).toContain('forceStopInMenu ? [{ id: "force-stop"');
  });

  it("names the branch and publishes operation feedback when a lifecycle request is refused", () => {
    expect(homeRouteSource).toContain("const withBranchLabel = (instanceId: string, message: string)");
    expect(homeRouteSource).toContain("withBranchLabel(request.instanceId, message)");
    expect(homeRouteSource).toContain('showNotice(withBranchLabel(request.instanceId, message), "error")');
    expect(homeRouteSource).toContain("useOperationFeedback");
    expect(homeRouteSource).not.toContain("tone={noticeTone}");
    expect(homeRouteSource).not.toContain("setNotice(response.message");
  });

  it("renders a dense lifecycle console rather than a landing page", () => {
    expect(routeSource).toContain("LauncherProcessMonitorPanel");
    expect(routeSource).toContain("advancedFold");
    expect(processMonitorPanelSource).toContain("statusTable");
    expect(routeSource).toContain("LauncherDiagnosticsPanel");
    expect(diagnosticsPanelSource).toContain("specGrid");
    expect(routeSource).toContain("projectBundle");
    expect(routeSource).toContain("StatusRow");
    expect(routeSource).toContain("statusRows");
    expect(routeSource).toContain("statusRows");
    expect(routeSource).toContain("diagnosticStatusRows");
    expect(routeSource).toContain("activeWorkCount");
    expect(routeSource).toContain("controlPlaneEvidence");
    expect(routeSource).toContain("guardianAdapter");
    expect(routeSource).toContain("recoveryLine");
    expect(routeSource).toContain("evidence?.recovery");
    expect(routeSource).toContain("diagnosticQueueItems");
    expect(routeSource).toContain("guardianResponsibilityRows");
    expect(diagnosticsPanelSource).toContain("CompactList");
    expect(diagnosticsPanelSource).toContain("guardianTable");
    expect(diagnosticsPanelSource).toContain("diagnosticsPanel");
    expect(diagnosticsPanelSource).toContain("diagnosticsBody");
    expect(diagnosticsPanelSource).toContain("diagnosticSection");
    expect(homeRouteSource).toContain("LauncherStartupSettingsPanel");
    expect(startupSettingsPanelSource).toContain("settingsStrip");
    expect(startupSettingsPanelSource).toContain("settingsTitle");






    expect(startupSettingsPanelSource).not.toContain("segmentedControl");
    expect(routeSource).toContain("LauncherDeveloperModePanel");
    expect(developerModePanelSource).toContain("developerPanel");
    expect(routeSource).toContain("cleanupPlan");
    expect(routeSource).toContain("guardian?.supervisor?.stdoutPath");
    expect(routeSource).toContain("guardian?.supervisor?.stderrPath");
    expect(routeSource).not.toContain("hero");
    expect(routeSource).not.toContain("cardGrid");
    expect(styles.advancedFold).toBeTypeOf("string");
    expect(processMonitorPanelStyles.statusTable).toBeTypeOf("string");
    expect(startupSettingsPanelStyles.settingsStrip).toBeTypeOf("string");
    expect(startupSettingsPanelStyles.settingsTitle).toBeTypeOf("string");
    expect(developerModePanelStyles.developerPanel).toBeTypeOf("string");
    expect(developerModePanelStyles.developerGrid).toBeTypeOf("string");
    expect(developerModePanelStyles.cleanupConsole).toBeTypeOf("string");
    expect(developerModePanelStyles.cleanupPlan).toBeTypeOf("string");
    expect(projectMaintenancePanelStyles.developerPanel).toBeTypeOf("string");
    expect(styles.guardStrip).toBeTypeOf("string");
    expect(styles.statusTable).toBeTypeOf("string");
    expect(styles.matrixPanel).toBeTypeOf("string");
    expect(diagnosticsPanelStyles.guardianTable).toBeTypeOf("string");
    expect(diagnosticsPanelStyles.diagnosticsPanel).toBeTypeOf("string");
    expect(diagnosticsPanelStyles.diagnosticsBody).toBeTypeOf("string");
    expect(diagnosticsPanelStyles.diagnosticSection).toBeTypeOf("string");
    expect(diagnosticsPanelStyles.recoveryLine).toBeTypeOf("string");
    expect(diagnosticsPanelStyles.specGrid).toBeTypeOf("string");
  });

  it("keeps the homepage focused and moves tools to the dedicated route", () => {
    const branchIndex = homeRouteSource.indexOf("<LauncherBranchInstancesPanel");
    const processIndex = routeSource.indexOf("<LauncherProcessMonitorPanel");
    const settingsIndex = homeRouteSource.indexOf("<LauncherStartupSettingsPanel");
    const maintenanceIndex = routeSource.indexOf("<LauncherProjectMaintenancePanel");
    const developerIndex = routeSource.indexOf("<LauncherDeveloperModePanel");
    const diagnosticsIndex = routeSource.indexOf("<LauncherDiagnosticsPanel");
    expect(branchIndex).toBeGreaterThan(0);
    expect(settingsIndex).toBeGreaterThan(0);
    expect(navigationSource).toContain('"/launcher/tools?view=diagnostics"');
    expect(homeRouteSource).toContain("headerAction={(");
    expect(homeRouteSource).not.toContain("toolsLinkRow");
    expect(branchInstancesPanelSource).toContain("headerAction?: ReactNode");
    expect(branchInstancesPanelStyles.panelHeaderActions).toContain("flex-wrap");
    expect(homeRouteSource).not.toContain("LauncherProcessMonitorPanel");
    expect(homeRouteSource).not.toContain("LauncherProjectMaintenancePanel");
    expect(homeRouteSource).not.toContain("LauncherDeveloperModePanel");
    expect(homeRouteSource).not.toContain("LauncherDiagnosticsPanel");
    expect(navigationSource).toContain('"/launcher"');
    expect(processIndex).toBeGreaterThan(0);
    expect(maintenanceIndex).toBeGreaterThan(0);
    expect(developerIndex).toBeGreaterThan(maintenanceIndex);
    expect(diagnosticsIndex).toBeGreaterThan(0);
    expect(routeSource).not.toContain("className={styles.advancedFold}");
    expect(routeSource).not.toContain("toolbarSlot");
    expect(routeSource).not.toContain("<details open");
    expect(routeSource).toContain("residualProcesses");
    expect(startupSettingsPanelSource).toContain("<VSettingsGroupCard");
    expect(portSettingsPanelSource).toContain("differingOverride");
    expect(developerModePanelStyles.dangerButton).toBeTypeOf("string");
    expect(launcherPanelStylesSource).toContain("settingsStrip");
    expect(launcherPanelStylesSource).toContain("developerPanel");
    expect(launcherPanelStylesSource).toContain("diagnosticsPanel");
  });

  it("puts user-readable launcher status before technical diagnostics", () => {
    expect(routeSource).toContain("projectStatus");
    expect(routeSource).toContain("launcherStatus");
    expect(routeSource).toContain("lifecycleStatus");
    expect(routeSource).toContain("resolveLifecycleDisplay");
    expect(routeSource).toContain("isControlTokenError");
    expect(routeSource).toContain("activeWork");
    expect(routeSource).toContain("restartWithActiveWork");
    expect(routeSource).toContain("noActiveWork");
    expect(routeSource).toContain("userAction");
    expect(routeSource).toContain("projectRunning");
    expect(routeSource).toContain("lifecycleRunning");
    expect(routeSource).toContain("lifecyclePartial");
    expect(routeSource).toContain('observed === "partial"');
    expect(routeSource).toContain("lifecycleStarting");
    expect(routeSource).toContain("lifecycleStopping");
    expect(routeSource).toContain("lifecycleRestarting");
    expect(routeSource).toContain("lifecycleReadingLimited");
    expect(routeSource).toContain("controlLimited");
    expect(routeSource).toContain("controlReady");
    expect(routeSource).toContain("safeToUse");
    expect(routeSource).toContain("userGuideTitle");
    expect(routeSource).toContain("userGuideDetail");
    expect(routeSource).toContain("actionLockLabel");
    expect(routeSource).toContain("actionsLocked");
    expect(routeSource).toContain("actionsAvailable");
    expect(routeSource).toContain("nextActionDetail");
    expect(routeSource).toContain("openWorkbenchSummary");
    expect(routeSource).toContain("componentLabel");
    expect(routeSource).toContain("responsibilityLabel");
    expect(routeSource).toContain("responsibilityOwner");
    expect(routeSource).toContain("humanState");
    expect(routeSource).toContain("humanCommandType");
    expect(routeSource).toContain("advancedDetails");
    expect(routeSource).toContain("advancedDiagnostics");
    expect(routeSource).toContain("internalMigrationDetails");
    expect(processMonitorPanelSource).toContain("<VTooltip key={row.id} content={row.technical} width=\"wide\">");
    expect(processMonitorPanelSource).toContain("<span role=\"columnheader\">{copy.pid}</span>");
    expect(processMonitorPanelSource).toContain("<span role=\"columnheader\">{copy.port}</span>");
    expect(processMonitorPanelSource).toContain("<span role=\"columnheader\">{copy.ownership}</span>");
    expect(routeSource).not.toContain("部分接管");
    expect(routeSource).not.toContain("Partially owned");
    expect(routeSource).not.toContain("helper={`${copy.queue}:");
    expect(styles.metric).toBeTypeOf("string");
  });

  it("summarizes raw lifecycle errors before they reach the first-read Launcher UI", () => {
    expect(routeSource).toContain("function summarizeLauncherMessage");
    expect(routeSource).toContain("workbench is not ready");
    expect(routeSource).toContain("backendportlistening=false");
    expect(routeSource).toContain("backendPortUnavailableSummary");
    expect(routeSource).toContain("technicalDetailAvailable");
    expect(routeSource).toContain("noticeTextShort");
    expect(routeSource).not.toContain("lifecycleDetailShort");
    expect(routeSource).not.toContain("selectedAlive ? copy.lifecycleRunningDetail : copy.lifecycleClosedDetail");
    expect(routeSource).not.toContain("meta={selectedIsCurrent");
    expect(routeSource).toContain("VDenseOpsPage");
    expect(routeSource).toContain('data-vui-domain-recipe="launcher-workbench"');
    expect(routeSource).toContain("<VTooltip content={notice.text}");
    expect(processMonitorPanelSource).toContain("<VTooltip key={row.id} content={row.technical} width=\"wide\">");
    expect(routeSource).not.toContain("<p className={styles.subtitle}>{lifecycleDisplay.detail || copy.subtitle}</p>");
    expect(routeSource).not.toContain("<small>{userGuideDetail}</small>");
    expect(routeSource).not.toContain("{notice.text !== noticeTextShort ? <span>{copy.technicalDetailAvailable}</span> : null}");
  });

  it("keeps guidance terse while preserving detail in the shared hover surface", () => {
    expect(routeSource).toContain("<VTooltip content={notice.text}");
    expect(routeSource).not.toContain("<VTooltip content={statusBarBlockerReason}");
    expect(routeSource).not.toContain("className={styles.statusBarReason} data-tone={userGuideTone} tabIndex={0}");
    expect(routeSource).not.toContain('title={userGuideDetail}');
    expect(routeStylesSource).toContain("userGuide:");
    expect(routeStylesSource).toContain("overflow-wrap-anywhere");
    expect(routeStylesSource).toContain("whitespace-normal");
    expect(routeStylesSource).toContain("col-auto");
  });

  it("uses a light dense Launcher surface with muted action buttons", () => {
    expect(routeStylesSource).toContain("const panelSurface");
    expect(routeStylesSource).toContain("const rowSurface");
    expect(routeStylesSource).toContain("const mutedControl");
    expect(routeStylesSource).toContain("const primaryControl");
    expect(routeStylesSource).toContain("const dangerControl");
    expect(routeStylesSource).toMatch(/bg-vui-surface-panel|var\(--vui-surface-panel\)/);
    expect(routeStylesSource).toContain("var(--vui-surface-row)");
    expect(routeStylesSource).toContain("bg-vui-control-muted");
    expect(routeStylesSource).toContain("var(--vui-control-muted)");
    expect(launcherPanelStylesSource).toContain("const panelSurface");
    expect(launcherPanelStylesSource).toContain("const primaryControl");
    expect(routeStylesSource).toContain("min-h-7");
    expect(routeStylesSource).toContain("px-2");
    expect(routeStylesSource).toContain("w-fit");
    expect(routeStylesSource).toContain("whitespace-nowrap");
    // Launcher chrome intentionally aligns with the workbench frame (3a39235aa):
    // light rail surface, VWorkbenchFrame/VSplitWorkspace shell, no panel round-overrides.
    expect(launcherShellStylesSource).toContain("bg-vui-surface-rail");
    expect(launcherShellStylesSource).toContain("text-vui-fg-primary");
    expect(launcherShellStylesSource).toContain("!gap-0");
    expect(launcherShellSource).toContain("<VWorkbenchFrame>");
    expect(launcherShellSource).toContain('chrome="workbench"');
  });

  it("keeps the Launcher route root and header background-aware", () => {
    expect(styles.route).not.toContain("bg-[var(--surface-page)]");
    expect(styles.route).not.toMatch(/bg-\[|!bg-\[|var\(--vui-surface/);
    expect(styles.header).not.toMatch(/bg-\[|!bg-\[|var\(--vui-surface/);
    expect(styles.header).not.toContain("shadow-[var(--vui-shadow-hairline)]");
    expect(styles.header).toContain("!bg-transparent");
    expect(styles.header).toContain("!shadow-none");
    expect(styles.header).toContain("!backdrop-blur-none");
    expect(styles.panel).not.toContain("bg-[var(--surface-panel)]");
    expect(styles.panel).toMatch(/bg-vui-surface-panel|var\(--vui-surface-panel\)/);
  });

  it("keeps the complete launcher surface reachable when the window is short", () => {
    expect(routeSource).toContain("bodyClassName={styles.routeBody}");
    expect(routeSource).toContain("useLayoutEffect(() => pinLauncherDocumentViewport(document), [])");
    expect(routeSource).toContain("fill");
    expect(routeStylesSource).toContain("routeBody:");
    expect(styles.routeBody).toContain("min-h-0");
    expect(branchInstancesPanelStyles.tabBody).toContain("overflow-auto");
    expect(startupSettingsPanelStyles.settingsBody).toContain("overflow-y-auto");
  });

  it("keeps Launcher strips and actions from overflowing narrow windows", () => {
    expect(styles.dangerZone).toContain("max-[860px]:grid-cols-[minmax(0,1fr)]");
    expect(styles.workspace).toContain("grid-cols-[minmax(0,1fr)]");
    expect(styles.statusBarReason).toContain("max-[860px]:grid-cols-[minmax(0,1fr)]");
    expect(styles.dangerActions).toContain("min-w-0");
    expect(styles.primaryButton).toContain("max-w-full");
    expect(styles.statusBarButton).toContain("max-w-full");
    expect(styles.iconButton).toContain("max-w-full");
  });

  it("keeps Launcher panels compact with content-sized controls and internal scroll", () => {
    expect(styles.route).toContain("max-w-full");
    expect(routeStylesSource).toContain("[&_[data-vui=button]]:w-fit");
    expect(routeStylesSource).toContain("[&_[data-vui=button]]:[max-width:100%]");
    expect(routeStylesSource).toContain("[&_[data-vui=button]]:[white-space:nowrap]");

    expect(styles.workspace).toContain("grid-cols-[minmax(0,1fr)]");
    expect(styles.advancedFold).toContain("overflow-hidden");
    expect(routeSource).not.toContain("PaneResizeHandle");
    expect(styles.statusBar).toContain("w-full");
    expect(styles.statusBar).toContain("max-w-none");
    expect(styles.statusBar).not.toContain("w-[min(760px,58vw)]");
    expect(styles.panel).toContain("overflow-hidden");
    expect(styles.panelHeader).toContain("min-h-0");

    expect(startupSettingsPanelStyles.settingsStrip).toContain("mx-2");
    expect(startupSettingsPanelStyles.settingsStrip).toContain("overflow-hidden");
    expect(startupSettingsPanelStyles.settingsBody).toContain("max-h-[46vh]");
    expect(startupSettingsPanelStyles.settingsBody).toContain("overflow-y-auto");
    expect(startupSettingsPanelStyles.settingsBody).toContain("overscroll-contain");
    expect(startupSettingsPanelStyles.settingsBody).toContain("scrollbar-gutter:stable");
    expect(startupSettingsPanelStyles.settingsStrip).not.toContain("mx-3");

    for (const panelStyles of [developerModePanelStyles, projectMaintenancePanelStyles]) {
      expect(panelStyles.developerPanel).toContain("mx-2");
      expect(panelStyles.developerPanel).toContain("overflow-hidden");
      expect(panelStyles.developerGrid).toContain("min-h-0");
      expect(panelStyles.developerNoise).toContain("overflow-hidden");
      expect(panelStyles.noiseItemGrid).toContain("overflow-auto");
      expect(panelStyles.noiseItemGrid).not.toContain("max-h-[150px]");
      expect(panelStyles.cleanupConsole).toContain("overflow-auto");
      expect(panelStyles.developerPanel).not.toContain("mx-3");
    }

    expect(developerModePanelStyles.cleanupActions).toContain("justify-start");
    expect(developerModePanelStyles.cleanupActions).not.toContain("max-[620px]:grid");

    expect(diagnosticsPanelStyles.diagnosticsPanel).toContain("overflow-hidden");
    // Wave 6C: diagnostics body height is shared PaneHeight, not a fixed max-h cap.
    expect(diagnosticsPanelStyles.diagnosticsBody).not.toContain("max-h-[min(42vh,420px)]");
    expect(diagnosticsPanelStyles.diagnosticsBody).toContain("overflow-auto");
    expect(diagnosticsPanelSource).toContain("usePersistedPaneHeight");
    expect(diagnosticsPanelSource).toContain("PaneHeightResizeHandle");
    expect(diagnosticsPanelSource).toContain("diagnostics-body");
    expect(diagnosticsPanelStyles.diagnosticsBodyResizeHandle).not.toContain("cursor-row-resize");
    // Wave 6F: guardian table + cleanup consoles use PersistedHeightListShell.
    expect(diagnosticsPanelStyles.guardianTable).not.toContain("max-h-[220px]");
    expect(diagnosticsPanelSource).toContain("PersistedHeightListShell");
    expect(diagnosticsPanelSource).toContain("LAUNCHER_GUARDIAN_TABLE_HEIGHT_PANE");
    expect(developerModePanelStyles.cleanupConsole).not.toContain("max-h-[220px]");
    expect(developerModePanelSource).toContain("PersistedHeightListShell");
    expect(developerModePanelSource).toContain("LAUNCHER_CLEANUP_CONSOLE_HEIGHT_PANE");
    expect(projectMaintenancePanelStyles.cleanupConsole).not.toContain("max-h-[220px]");
    expect(projectMaintenancePanelSource).toContain("PersistedHeightListShell");
    expect(diagnosticsPanelStyles.guardianTable).toContain("overflow-auto");
    // Wave 6G: noise overview grids use PersistedHeightListShell.
    expect(developerModePanelSource).toContain("LAUNCHER_NOISE_ITEM_GRID_HEIGHT_PANE");
    expect(projectMaintenancePanelSource).toContain("LAUNCHER_NOISE_ITEM_GRID_HEIGHT_PANE");
  });

  it("keeps internal lifecycle fields out of the first-read labels", () => {
    expect(routeSource).toContain('matrix: "进程监控"');
    expect(routeSource).toContain('keyStatus: "托管进程"');
    expect(routeSource).toContain('processMonitor: "进程监控"');
    expect(routeSource).toContain('advancedFold: "高级"');
    expect(routeSource).toContain('controlPlane: "维护范围"');
    expect(routeSource).toContain('guardian: "托管明细"');
    expect(routeSource).toContain('advancedDiagnostics: "高级诊断"');
    expect(routeSource).toContain('userGuide: "当前建议"');
    expect(routeSource).toContain('userGuideReady: "可以继续使用"');
    expect(routeSource).toContain('userGuideBlocked: "有活动任务"');
    expect(routeSource).toContain('actionsLocked: "生命周期操作处理中"');
    expect(routeSource).toContain('diagnosticsCollapsedHint: "排查时展开"');
    expect(routeSource).toContain("托管进程与残留子进程");
    expect(routeSource).toContain("Launcher 正在维护项目启动、停止、重启、后端、窗口和日志证据。");
    expect(routeSource).toContain("停止工作台仍受活动任务保护；重启会中断任务并保存已有记录。");
    expect(routeSource).toContain("重启仍可执行，会中断活动任务并保存已有记录");
    expect(routeSource).toContain("Stopping the workbench remains guarded while work is active; restart will interrupt tasks and preserve saved records.");
    expect(routeSource).not.toContain("Before restarting, make sure no task is running.");
    expect(routeSource).not.toContain("stop and restart are locked");
    expect(routeSource).not.toContain("任务结束后自动重启");
    expect(routeSource).toContain("内部迁移细节");
    expect(routeSource).not.toContain('controlPlane: "启动器职责"');
    expect(routeSource).not.toContain('guardian: "接管进度"');
    expect(routeSource).not.toContain("旧守护进程未运行");
    expect(routeSource).not.toContain("<span role=\"columnheader\">{copy.adapter}</span>");
    expect(routeSource).toContain("后端服务");
    expect(routeSource).toContain("工作台窗口");
  });

  it("keeps advanced diagnostics behind its tab without a second disclosure", () => {
    expect(routeSource).toContain("LauncherDiagnosticsPanel");
    expect(routeSource).toContain("className={styles.toolsWorkspace}");
    expect(routeSource).not.toContain("className={styles.advancedFold}");
    expect(diagnosticsPanelSource).toContain("<section className={`${styles.panel} ${styles.diagnosticsPanel}`} aria-label={copy.advancedDiagnostics}>");
    expect(diagnosticsPanelSource).not.toContain("<details open");
    expect(routeSource).toContain("queueAndEvents");
    expect(routeSource).toContain("diagnosticsCollapsedHint");
    expect(routeSource).toContain("recoveryIdle");
    expect(routeSource).toContain("recovery.statusLine");
    expect(routeSource).toContain("maintenanceDetails");
    expect(routeSource).toContain("recentResults.map");
    expect(routeSource).toContain("guardian?.responsibilities");
    expect(diagnosticsPanelSource).toContain("diagnosticsGrid");
  });

  it("publishes the final queued command result as operation feedback", () => {
    expect(routeSource).toContain("LauncherTrackedCommand");
    expect(routeSource).toContain("trackedCommand");
    expect(routeSource).toContain("trackedResult");
    expect(routeSource).toContain("resultMessage");
    expect(routeSource).toContain("launcherControlNoticeMessage");
    expect(routeSource).toContain('operation === "force-stop"');
    expect(routeSource).toContain("force_close_workbench");
    expect(routeSource).toContain("activeWorkCount");
    expect(routeSource).toContain('tone: response.accepted ? "neutral" : "warning"');
    expect(routeSource).toContain('feedback.report({ message, tone: tone === "neutral" ? "info" : tone })');
    expect(routeSource).toContain("Restart preflight failed before closing the workbench");
  });

  it("records launcher lifecycle requests and clears stale lifecycle errors from source-of-truth status", () => {
    expect(routeSource).toContain("setTrackedCommand(response.accepted && response.commandId ? { commandId: response.commandId, operation } : null)");
    expect(routeSource).toContain("clearControlledProjectLifecycleOperation()");
    expect(routeSource).toContain("trackedCommand?.operation === \"stop\"");
    expect(routeSource).toContain("trackedCommand?.operation === \"force-stop\"");
    expect(routeSource).toContain("trackedCommand?.operation === \"restart\"");
    expect(routeSource).toContain("if (!trackedCommand || !trackedResult) {");
    expect(routeSource).toContain('feedback.report({ message, tone: tone === "neutral" ? "info" : tone })');
    expect(routeSource).toContain("setTrackedCommand(null)");
    expect(routeSource).toContain("setLastControlOperation(null)");
    expect(routeSource).toContain("postLauncherLifecycleControlTelemetry(operation, \"requested\")");
    expect(routeSource).toContain("launcher.lifecycle_control.${status}");
    expect(routeSource).toContain('status: "requested" | "accepted" | "rejected" | "request_failed"');
    expect(routeSource).toContain('response.accepted ? "accepted" : "rejected"');
    expect(routeSource).toContain('postLauncherLifecycleControlTelemetry(request.operation, "request_failed"');
    expect(routeSource).toContain('source: "lifecycle-control"');
    expect(routeSource).toContain("launcherOperationSettledByStatus");
    expect(routeSource).toContain("trackedCommandSettledByStatus");
    expect(routeSource).toContain("shouldClearStaleLifecycleNotice");
    expect(routeSource).toContain('setNotice({ tone: "neutral", text: "" })');
  });

  it("surfaces last close request provenance in Launcher diagnostics", () => {
    expect(routeSource).toContain("lastRequestAudit = bundle?.lastOperation.requestAudit ?? {}");
    expect(routeSource).toContain("lastRequestTrigger");
    expect(routeSource).toContain("lastRequestEndpoint");
    expect(routeSource).toContain("requestTrigger");
    expect(routeSource).toContain("requestEndpoint");
    expect(routeSource).toContain("{ label: copy.requestTrigger, value: lastRequestTrigger }");
    expect(routeSource).toContain("{ label: copy.requestEndpoint, value: lastRequestEndpoint }");
    expect(diagnosticsPanelSource).toContain("<Spec key={item.label} {...item} />");
  });

  it("keeps lifecycle actions icon-backed and compact", () => {
    expect(routeSource).not.toContain("<Play size={15} />");
    expect(routeSource).not.toContain("<RefreshCw size={15} />");
    expect(routeSource).not.toContain("<ExternalLink size={15} />");
    expect(routeSource).not.toContain("VWorkbenchPowerMenu");
    expect(routeSource).not.toContain("<Square size={15} />");
    expect(startupSettingsPanelSource).toContain("<VStringSelect");

    expect(routeSource).not.toContain('controlMutation.mutate("start")');
    expect(routeSource).not.toContain('controlMutation.mutate("stop")');
    expect(routeSource).not.toContain('controlMutation.mutate("force-stop")');
    expect(routeSource).not.toContain('controlMutation.mutate("restart")');
    expect(routeSource).toContain("controlMutation.mutate({");
    expect(routeSource).toContain("requestId: accepted.intent.requestId");
    expect(routeSource).toContain("localRevision: accepted.intent.localRevision");
    expect(startupSettingsPanelSource).toContain('mode: "fullscreen"');
    expect(startupSettingsPanelSource).toContain('mode: "windowed"');
    expect(startupSettingsPanelSource).toContain("patchDraft({ workbench: { ...draft.workbench, windowMode } })");
    expect(routeSource).toContain("supervisorMutation.mutate()");
  });

  it("keeps project power off the Launcher homepage and leaves lifecycle actions in branch management", () => {
    expect(styles.statusBar).toBeTypeOf("string");
    expect(styles.statusBarReason).toBeTypeOf("string");
    expect(styles.statusBarActions).toBeTypeOf("string");
    expect(styles.statusBarButton).toBeTypeOf("string");
    expect(styles.dangerActions).toBeTypeOf("string");

    expect(homeRouteSource).not.toContain("statusBarActions");
    expect(homeRouteSource).not.toContain("VWorkbenchPowerMenu");
    expect(homeRouteSource).toContain("statusQuery.refetch()");
    expect(homeRouteSource).not.toContain('controlMutation.mutate("start")');
    expect(homeRouteSource).not.toContain("powerMenu");
    expect(homeRouteSource).not.toContain("styles.dangerZone");
    expect(homeRouteSource).not.toContain("styles.dangerActions");
    expect(homeRouteSource).not.toContain("showForceStop");

    const pageStart = homeRouteSource.indexOf("<VDenseOpsPage");
    const branchIndex = homeRouteSource.indexOf("<LauncherBranchInstancesPanel", pageStart);
    const settingsIndex = homeRouteSource.indexOf("<LauncherStartupSettingsPanel", pageStart);
    expect(pageStart).toBeGreaterThanOrEqual(0);
    expect(branchIndex).toBeGreaterThan(pageStart);
    expect(settingsIndex).toBeGreaterThan(pageStart);
    expect(homeRouteSource.slice(pageStart, branchIndex)).not.toContain("actions=");
    expect(homeRouteSource.slice(pageStart, branchIndex)).toContain("hideHeader");
  });

  it("shows registry reconciliation evidence without adding a force-kill control", () => {
    expect(routeSource).toContain("Registry 判定");
    expect(routeSource).toContain("身份未知 / 租约");
    expect(routeSource).toContain("下次核对");
    expect(routeSource).toContain("LauncherRegistryDiagnosticsBanner");
    expect(registryBannerSource).toContain("复制诊断");
    expect(registryBannerSource).toContain("再核对");
    expect(registryBannerSource).toContain("<VButton");
    expect(registryBannerSource).toContain("facts={facts}");
    expect(registryBannerSource).toContain("buildLauncherRegistryNoticeFacts");
    expect(routeSource).toContain("refreshLauncherState");
    expect(registryBannerSource).toContain("copyLauncherRegistryDiagnostics");
    expect(registryDiagnosticsSource).toContain("portLeaseStatus");
    expect(routeSource).toContain("formatUnknownLeaseDiagnostics");
    expect(routeSource).toContain("端口冲突");
    expect(routeSource).toContain("最近自动清理");
    expect(routeSource).toContain("Worktree dry-run");
    expect(routeSource).not.toContain("Registry 与残留治理");
    expect(routeSource).not.toContain("orphan 判据");
    expect(routeSource).not.toContain("worktree 仅 dry-run");
    expect(routeSource).not.toContain("taskkill");
    expect(routeSource).not.toContain("force-kill");
  });

  it("keeps everyday startup settings on the home page and technical ports in tools", () => {
    expect(homeRouteSource).toContain("LauncherStartupSettingsPanel");
    expect(startupSettingsPanelSource).toContain("export function LauncherStartupSettingsPanel");
    expect(homeRouteSource).toContain("startupSettingsMutation");
    expect(homeRouteSource).toContain("await updateLauncherStartupSettings(next)");
    expect(startupSettingsPanelSource).toContain("WorkbenchWindowModeUpdateRequest");
    expect(homeRouteSource).toContain("settings?.startup");
    expect(launcherApiSource).toContain("baseHash: setting.configHash");
    expect(launcherApiSource).toContain("WorkbenchWindowModeUpdateRequest");
    expect(startupSettingsPanelSource).toContain("onSave");
    expect(homeRouteSource).not.toContain("const windowModeMutation = useMutation({");

    expect(homeRouteSource).toContain("queryKeys.launcherStatus()");
    expect(startupSettingsPanelSource).toContain("configHash");
    expect(startupSettingsPanelSource).toContain("runtimeProfile");

    expect(startupSettingsPanelSource).toContain("settingsTitle");
    expect(startupSettingsPanelSource).not.toContain("launcherControlPort");
    expect(startupSettingsPanelSource).not.toContain("backendPortHint");
    expect(startupSettingsPanelSource).not.toContain("frontendPortHint");
    expect(homeRouteSource).not.toContain("Launcher 端口");
    expect(homeRouteSource).not.toContain("默认后端");
    expect(homeRouteSource).not.toContain("开发前端");
    expect(portSettingsPanelSource).toContain("launcherControlPort");
    expect(portSettingsPanelSource).toContain("launcherControlPortHint");
    expect(portSettingsPanelSource).toContain("backendPortHint");
    expect(portSettingsPanelSource).toContain("frontendPortHint");
    expect(portSettingsPanelSource).toContain("parsePortDraft");
    expect(portSettingsPanelSource).toContain("setValidationError(copy.invalidPort)");
    expect(portSettingsPanelSource).toContain('role="alert"');
    expect(startupSettingsPanelSource).toContain("windowSize");
    expect(startupSettingsPanelSource).toContain("windowSizeOptions");
    expect(startupSettingsPanelSource).toContain("interfaceLanguage");
    expect(startupSettingsPanelSource).toContain("preflightDoctor");
    expect(startupSettingsPanelSource).toContain("requireVenv");
    expect(homeRouteSource).toContain("configuredWindowMode");
    expect(homeRouteSource).toContain("effectiveWindowMode");
    expect(launcherApiSource).toContain("controlPort: setting.launcher.controlPort");
    expect(launcherApiSource).toContain("windowSize: setting.workbench.windowSize");
    expect(homeRouteSource).not.toContain("windowModeMutation");
  });

  it("collapses startup settings into an accessible summary of only the active operating choices", () => {
    expect(startupSettingsPanelSource).toContain("<details");
    expect(startupSettingsPanelSource).toContain("<summary");
    expect(startupSettingsPanelSource).not.toContain("<details open");
    expect(startupSettingsPanelSource).toContain("onToggle={(event) => setSettingsOpen(event.currentTarget.open)}");
    expect(startupSettingsPanelSource).toContain("expandSettings");
    expect(startupSettingsPanelSource).toContain("collapseSettings");
    // The concise home summary only names the profile and effective window mode.
    expect(startupSettingsPanelSource).toContain("runtimeProfileLabel(current.runtime.profile, uiLang)");
    expect(startupSettingsPanelSource).toContain("effectiveWindowModeLabel");
    const summarySource = sourceSlice(startupSettingsPanelSource, "const settingsSummary", "function patchDraft");
    expect(summarySource).not.toContain("effectiveControlPort");
    expect(summarySource).not.toContain("effectiveBackendPort");
    expect(summarySource).not.toContain("effectiveFrontendPort");
    // The editable form stays inside the fold body with save/window-mode semantics intact.
    expect(startupSettingsPanelSource).toContain("settingsBody");
    expect(startupSettingsPanelSource).toContain("saveDraft");
    expect(startupSettingsPanelSource).toContain("patchDraft({ workbench: { ...draft.workbench, windowMode } })");
    expect(startupSettingsPanelSource).toContain("controlsDisabled");
    expect(portSettingsPanelSource).toContain("<details");
    expect(portSettingsPanelSource).toContain("copy.portSettingsHint");
    expect(portSettingsPanelSource).toContain("{copy.savePortSettings}");
    expect(portSettingsPanelSource).not.toContain("saveStartupSettings");
    expect(startupSettingsPanelSource).toContain("copy.saveStartupSettings");
    // The collapsed summary title must stay on one line in the compact top strip.
    expect(startupSettingsPanelStyles.settingsTitle).toContain("shrink-0");
    expect(startupSettingsPanelStyles.settingsTitle).toContain("whitespace-nowrap");
  });

  it("separates branches and settings with a persistent navigation rail and draft guard", () => {
    expect(launcherShellSource).toContain("<LauncherNavigation");
    expect(launcherShellSource).toContain("<VSplitWorkspace");
    expect(navigationSource).toContain('"/launcher?view=settings"');
    expect(navigationSource).toContain("launcherAssistantPanelPath");
    // Assistant dialogue and projects/branches entries are shell-nav route buttons (fa56a6929).
    expect(navigationSource).toContain('<VRouteLinkButton to={launcherAssistantPanelPath("dialogue")}');
    expect(navigationSource).toContain("MessageCircle");
    expect(navigationSource).toContain('? "对话" : "Chat"');
    expect(navigationSource).toContain('<VRouteLinkButton to="/launcher"');
    expect(navigationSource).toContain('? "项目与分支" : "Projects & branches"');
    expect(homeRouteSource).toContain("hidden={!settingsVisible}");
    expect(homeRouteSource).toContain("hidden={settingsVisible}");
    expect(homeRouteSource).toContain("useBlocker");
    expect(homeRouteSource).toContain("useStableBeforeUnload");
    expect(homeRouteSource).toContain("onDirtyChange={setSettingsDirty}");
  });

  it("keeps developer mode launcher-owned with preview and plan-hash cleanup guards", () => {
    expect(routeSource).toContain("developerModeSetting = status?.settings?.developerMode");
    expect(routeSource).toContain("developerModeMutation");
    expect(routeSource).toContain("mutationFn: updateLauncherDeveloperMode");
    expect(routeSource).toContain("cleanupPreviewMutation");
    expect(routeSource).toContain("cleanupApplyMutation");
    expect(routeSource).toContain("getLauncherDeveloperNoiseOverview");
    expect(routeSource).toContain("previewLauncherDeveloperCleanup");
    expect(routeSource).toContain("applyLauncherDeveloperCleanup");
    expect(routeSource).toContain("planId: request.planId");
    expect(routeSource).toContain("planHash: request.planHash");
    expect(routeSource).toContain("confirm: true");
    // Destructive launcher confirms are VConfirmDialog request states, not blocking window.confirm.
    expect(routeSource).toContain("<VConfirmDialog");
    expect(routeSource).toContain("developerDisableRequest");
    expect(routeSource).toContain("handleConfirmDisableDeveloperMode");
    expect(routeSource).toContain("handleCancelDisableDeveloperMode");
    expect(routeSource).toContain("resetSandboxRequest");
    expect(routeSource).toContain("handleConfirmResetSandbox");
    expect(routeSource).toContain("handleCancelResetSandbox");
    expect(routeSource).toContain("cleanupApplyRequest");
    expect(routeSource).toContain("handleConfirmCleanupApply");
    expect(routeSource).toContain("handleCancelCleanupApply");
    expect(routeSource).toContain("maintenanceApplyRequest");
    expect(routeSource).toContain("handleConfirmMaintenanceApply");
    expect(routeSource).toContain("handleCancelMaintenanceApply");
    expect(routeSource).not.toContain("window.confirm");
    expect(routeSource).toContain("开发者模式");
    expect(routeSource).toContain("当前状态");
    expect(routeSource).toContain("最近保存");
    expect(developerModePanelSource).toContain("developerModeStateLabel");
    expect(developerModePanelSource).toContain("developerModeCurrentState}: ${developerModeStateLabel}");
    expect(developerModePanelSource).toContain("copy.developerModeSettingsReadonly");
    expect(routeSource).toContain("设置页只读展示，不能在工作台设置里改动");
    expect(launcherApiSource).toContain("developer-mode/cleanup/preview");
    expect(launcherApiSource).toContain("developer-mode/cleanup/apply");
  });

  it("makes Launcher the owner of project reset and initialization maintenance", () => {
    expect(routeSource).toContain("LauncherProjectMaintenancePanel");
    expect(routeSource).toContain("getLauncherMaintenanceSummary");
    expect(routeSource).toContain("previewLauncherMaintenancePlan");
    expect(routeSource).toContain("applyLauncherMaintenancePlan");
    expect(routeSource).toContain("maintenanceProfile");
    expect(routeSource).toContain("maintenancePlansByProfile");
    expect(routeSource).toContain("setMaintenancePlansByProfile");
    expect(routeSource).toContain('useState<LauncherMaintenanceProfileId>("clean_start")');
    expect(routeSource).not.toContain('useState<LauncherMaintenanceProfileId>("factory_runtime")');
    expect(routeSource).toContain("profileId: maintenanceProfile");
    expect(routeSource).toContain("launcherMaintenanceSummary()");
    expect(projectMaintenancePanelSource).toContain("maintenance/reset/summary");
    expect(projectMaintenancePanelSource).toContain("maintenance/reset/preview");
    expect(projectMaintenancePanelSource).toContain("maintenance/reset/apply");
    expect(projectMaintenancePanelSource).not.toContain("Launcher 维护中心");
    expect(projectMaintenancePanelSource).not.toContain("selectedProfile?.label || copy.maintenanceFactoryRuntime");
    expect(routeSource).toContain("恢复初始化");
    expect(routeSource).toContain("active work");
    expect(launcherApiSource).toContain("maintenance/reset/summary");
    expect(launcherApiSource).toContain("maintenance/reset/preview");
    expect(launcherApiSource).toContain("maintenance/reset/apply");
    expect(routeSource).not.toContain('"/api/reset/');
    expect(sourceSlice(routeSource, "onProfileChange={(profile) => {", "onPreview={previewMaintenancePlan}")).not.toContain(
      "setMaintenancePlan(null)",
    );
  });

  it("treats status disconnect after stop as an expected closed state", () => {
    expect(routeSource).toContain("stoppedStatusUnavailable");
    expect(routeSource).toContain("isLauncherStatusNetworkDisconnect");
    expect(routeSource).toContain("launcherControlLimited");
    expect(routeSource).toContain("launcherStatusDisconnected");
    expect(routeSource).toContain("lastControlOperation");
    expect(routeSource).toContain('setLastControlOperation((operation === "stop" || operation === "force-stop") && response.accepted ? operation : null)');
    expect(routeSource).toContain('statusQuery.isError && !launcherControlPlaneStarting && (lastControlOperation === "stop" || lastControlOperation === "force-stop" || launcherStatusDisconnected)');
    expect(routeSource).toContain("expectedStopDisconnect ? copy.stoppedStatusUnavailable");
    expect(routeSource).toContain('tone={expectedStopDisconnect ? "info" : launcherControlLimited ? "unavailable" : "error"}');
    expect(routeSource).toContain("工作台已关闭，Launcher 后端连接已断开。重新启动后会恢复状态。");
    expect(routeSource).toContain("当前看到的是旧前端页面，不代表项目仍在运行。");
    expect(routeSource).toContain("当前缺少有效控制 token；请刷新后再执行启动、停止或重启。");
    expect(routeSource).toContain("项目可能仍在运行，但 Launcher 状态接口需要重新取得控制权限。");
    expect(routeSource).toContain("Workbench is closed; the Launcher backend connection is no longer available. Start again to restore status.");
    expect(routeSource).toContain("This is a stale frontend page and does not mean the project is still running.");
    expect(routeSource).toContain("A valid control token is missing; refresh before start, stop, or restart.");
  });

  it("blocks direct Launcher window closes while preserving controlled stop force-stop and restart", () => {
    expect(routeSource).toContain("launcherCloseBlocked");
    expect(routeSource).toContain("controlledCloseOperationInFlight");
    expect(routeSource).toContain('lastControlOperation === "stop" || lastControlOperation === "force-stop" || lastControlOperation === "restart"');
    expect(routeSource).toContain("trackedCommand?.operation === \"stop\"");
    expect(routeSource).toContain("trackedCommand?.operation === \"force-stop\"");
    expect(routeSource).toContain("trackedCommand?.operation === \"restart\"");
    expect(routeSource).toContain("buildProjectWindowCloseBlockedTelemetry");
    expect(routeSource).toContain("markControlledProjectLifecycleOperation(operation)");
    expect(routeSource).toContain("clearControlledProjectLifecycleOperation()");
    expect(routeSource).toContain("useStableBeforeUnload");
    expect(routeSource).toContain("launcherCloseGuardRef");
    // Must not re-bind beforeunload when status / armed flags poll-change.
    expect(routeSource).not.toMatch(
      /addEventListener\("beforeunload"[\s\S]*?\}, \[launcherCloseGuardArmed/,
    );
  });

  it("gates the control window on IPC host readiness instead of painting a disconnected empty dashboard", () => {
    expect(routeSource).toContain("isLauncherControlPlaneNotReady");
    expect(routeSource).toContain("launcherControlPlaneStarting");
    expect(routeSource).toContain("!launcherControlPlaneStarting");
    expect(routeSource).toContain("launcherStatusDisconnected = statusQuery.isError");
    // Not-ready must not be classified as a network disconnect idle surface.
    expect(routeSource).not.toMatch(/launcherStatusDisconnected = statusQuery\.isError && isLauncherStatusNetworkDisconnect\(statusQuery\.error\);\s*\n/);
    // Start stays disabled while the control plane host is still starting.
    expect(sourceSlice(routeSource, "const startDisabled =", "const startDisabledReason =")).toContain(
      "launcherControlPlaneStarting",
    );
    expect(sourceSlice(routeSource, "const startDisabledReason =", "const projectSummary =")).toContain(
      "launcherControlPlaneStarting",
    );
    // The first-read surface shows a starting state instead of 未连接 with an empty dashboard.
    expect(sourceSlice(routeSource, "const launcherSummary =", "const controlSummary =")).toContain(
      "launcherControlPlaneStarting || statusQuery.isPending ? copy.launcherMaintaining : copy.launcherOffline",
    );
    expect(sourceSlice(routeSource, "{statusQuery.isError && !launcherControlPlaneStarting ? (", "launcherControlPlaneStarting ? (")).toContain(
      "copy.loadFailed",
    );
    expect(routeSource).toContain("launcherControlPlaneStarting ? (");
    expect(routeSource).toContain('title={copy.lifecycleStarting}');
    expect(homeRouteSource).toContain("launcherReading={statusQuery.isPending || controlPlaneStarting}");
    expect(homeRouteSource).toContain("branchInstancesQuery.isPending || (branchInstancesQuery.isFetching && !branchInstancesQuery.data)");
    // The lifecycle display must expose a dedicated starting state while the host is not ready.
    expect(routeSource).toContain("starting: launcherControlPlaneStarting");
  });
});
