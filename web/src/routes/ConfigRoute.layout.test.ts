import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

import routeSourceRaw from "./ConfigRoute.tsx?raw";
// Settings-align wave 3: route-local modules extracted from the ConfigRoute
// monolith; layout contracts may live in any of them (concatenated below).
import { CONFIG_COPY } from "./config/configCopy";
import configCopySource from "./config/configCopy.ts?raw";
import configEditorModelSource from "./config/configEditorModel.ts?raw";
import configSectionEditorSource from "./config/ConfigSectionEditor.tsx?raw";
import providerModelDomainSource from "./config/useConfigProviderModelDomain.ts?raw";
import providerDraftActionsSource from "./config/useConfigProviderDraftActions.ts?raw";
import configApplyModelSource from "./config/configApplyModel.ts?raw";
import configProviderActionModelSource from "./config/configProviderActionModel.ts?raw";
import configMigrationActionsSource from "./config/useConfigMigrationActions.ts?raw";
import configQuickSetupActionsSource from "./config/useConfigProviderQuickSetupActions.ts?raw";
/** Route + extracted config write helpers (layout contracts may live in either). */
const routeSource = `${routeSourceRaw}\n${configCopySource}\n${configEditorModelSource}\n${configSectionEditorSource}\n${providerModelDomainSource}\n${providerDraftActionsSource}\n${configApplyModelSource}\n${configProviderActionModelSource}\n${configMigrationActionsSource}\n${configQuickSetupActionsSource}`;
import draftPanelSource from "./ConfigDraftPanel.tsx?raw";
import draftPanelStylesSource from "./ConfigDraftPanel.styles.ts?raw";
import draftPanelStyles from "./ConfigDraftPanel.styles";
import diagnosisPanelSource from "./ConfigDiagnosisPanel.tsx?raw";
import diagnosisPanelStylesSource from "./ConfigDiagnosisPanel.styles.ts?raw";
import diagnosisPanelStyles from "./ConfigDiagnosisPanel.styles";
import featureDecisionPanelSource from "./ConfigFeatureDecisionPanel.tsx?raw";
import healthDiagnosticsPanelSource from "./ConfigHealthDiagnosticsPanel.tsx?raw";
import healthDiagnosticsPanelStylesSource from "./ConfigHealthDiagnosticsPanel.styles.ts?raw";
import healthDiagnosticsPanelStyles from "./ConfigHealthDiagnosticsPanel.styles";
import migrationPanelSource from "./ConfigModelMigrationPanel.tsx?raw";
import migrationPanelStyles from "./ConfigModelMigrationPanel.styles";
import overviewPanelSource from "./ConfigOverviewPanel.tsx?raw";
import overviewPanelStylesSource from "./ConfigOverviewPanel.styles.ts?raw";
import overviewPanelStyles from "./ConfigOverviewPanel.styles";
import placeholderPanelSource from "./ConfigWorkspacePlaceholderPanel.tsx?raw";
import placeholderPanelStylesSource from "./ConfigWorkspacePlaceholderPanel.styles.ts?raw";
import placeholderPanelStyles from "./ConfigWorkspacePlaceholderPanel.styles";
import runtimePanelSource from "./ConfigRuntimePanel.tsx?raw";
import runtimePanelStylesSource from "./ConfigRuntimePanel.styles.ts?raw";
import runtimePanelStyles from "./ConfigRuntimePanel.styles";
import providerPanelSource from "./ConfigProviderRegistryPanel.tsx?raw";
import providerPanelStylesSource from "./ConfigProviderRegistryPanel.styles.ts?raw";
import providerPanelStyles from "./ConfigProviderRegistryPanel.styles";
import providerLogicSource from "./configProviderLogic.ts?raw";
import quickSetupSource from "./ConfigQuickSetupPanel.tsx?raw";
import quickSetupStylesSource from "./ConfigQuickSetupPanel.styles.ts?raw";
import quickSetupStyles from "./ConfigQuickSetupPanel.styles";
import settingsNavigationStyles from "./ConfigSettingsNavigation.styles";
import wizardSource from "./ConfigProviderWizard.tsx?raw";
import styles from "./ConfigRoute.styles";
import stylesSource from "./ConfigRoute.styles.ts?raw";

const extractedPanelStylesSource = [
  draftPanelStylesSource,
  diagnosisPanelStylesSource,
  healthDiagnosticsPanelStylesSource,
  overviewPanelStylesSource,
  placeholderPanelStylesSource,
  providerPanelStylesSource,
  runtimePanelStylesSource,
].join("\n");

const configSources = [
  routeSource,
  overviewPanelSource,
  runtimePanelSource,
  draftPanelSource,
  diagnosisPanelSource,
  featureDecisionPanelSource,
  providerPanelSource,
  wizardSource,
  migrationPanelSource,
  healthDiagnosticsPanelSource,
  placeholderPanelSource,
].join("\n");

describe("ConfigRoute layout contract", () => {
  it("keeps settings actions on VUI geometry and wide artwork outside two-column field cards", () => {
    for (const key of ["actionButton", "primaryButton", "compactButton", "toolbarButton"] as const) {
      expect(styles[key]).not.toMatch(/min-height|border-radius|padding|font-size/);
    }
    expect(routeSourceRaw).toContain("handleNavigateSettings(groupId, pageId);");
    expect(routeSourceRaw).not.toContain("${styles.treeFieldCardView} ${styles.themeBackgroundImageCard}");
    expect(styles.settingsSplit).toContain("max-[720px]:[&>[data-vui=split-sidebar]]:!basis-auto");
  });
  it("prioritizes model content at medium widths while retaining shared panes and the narrow layout", () => {
    expect(routeSourceRaw).toContain("WORKBENCH_LAYOUT_IDS.configSettings");
    expect(styles.settingsSplit).toContain("224px_minmax(0,1fr)");
    expect(providerPanelStyles.registryWorkspaceMedium).toContain("min-[721px]:max-[1120px]:[&>[data-vui=split-sidebar]]:!max-w-48");
    expect(providerPanelSource).toContain("WORKBENCH_LAYOUT_IDS.configModelAssets");
    expect(providerPanelStyles.registryWorkspace).toContain("max-[720px]:[&>[data-vui=split-sidebar]]:!basis-auto");
    expect(styles.saveFooter).toContain("!justify-between");
    expect(settingsNavigationStyles.sidebar).toContain("max-[720px]:w-full");
  });
  it("stacks the model settings workbench on narrow screens without clipping the sidebar search", () => {
    const cssSource = readFileSync(resolve(import.meta.dirname, "ConfigSettingsWorkbench.css"), "utf8");

    expect(cssSource).not.toContain(":not(.modelPage)");
    expect(cssSource).toContain('[data-vui-recipe="config-settings-workbench"].page { height: 100% !important; min-height: 0 !important; overflow: auto !important; }');
    expect(cssSource).toContain(".mobileCategory > .searchLabel { display: none; }");
    expect(cssSource).not.toContain(".mobileCategory > span { display: none; }");
    expect(cssSource).toContain(".settingsSplit[data-vui=\"split-workspace\"] { display: flex !important; flex-direction: column !important; height: auto !important; overflow: visible !important; }");
    expect(cssSource).toContain("width: 100% !important; max-width: none !important; flex: 0 0 auto !important; flex-basis: auto !important; height: auto !important; min-height: 0 !important; overflow: visible !important;");
    expect(cssSource).toContain(".searchStack { grid-column: 1 / -1; grid-row: 2; min-width: 0; }");

    for (const key of ["modelPage", "modelContent", "modelViewport"] as const) {
      expect(styles[key]).toContain("max-[720px]:!h-auto");
      expect(styles[key]).toContain("max-[720px]:!overflow-visible");
    }
    expect(styles.modelSettingsSplit).toContain("max-[720px]:!overflow-visible");
    expect(styles.modelSettingsSplit).toContain("max-[720px]:[&>[data-vui=split-sidebar]]:!h-auto");
    expect(styles.modelSettingsSplit).toContain("max-[720px]:[&>[data-vui=split-main]]:!h-auto");
    expect(styles.modelSettingsSplit).toContain("max-[720px]:[&>[data-vui=split-main]]:!overflow-visible");
    expect(styles.modelSettingsSplit).not.toContain("max-[720px]:[&>[data-vui=split-main]]:!flex-1");
    expect(styles.modelSettingsSplit).not.toContain("max-[720px]:[&>[data-vui=split-main]]:!overflow-hidden");
    expect(styles.modelHeader).toContain("max-[720px]:[&>[data-vui=route-header]]:!flex-col");
    expect(styles.modelHeader).toContain("max-[720px]:[&>[data-vui=route-header]]:!items-start");
    expect(styles.modelHeader).not.toContain("!flex-row");
    expect(styles.providerModelsLayout).toContain("max-[720px]:!h-auto");
    expect(styles.providerModelsLayout).toContain("max-[720px]:!overflow-visible");
    expect(providerPanelStyles.registryWorkspace).toContain("max-[720px]:!h-auto");
    expect(providerPanelStyles.registryWorkspace).toContain("max-[720px]:[&>[data-vui=split-main]]:!h-auto");
  });

  it("keeps settings categories visible without floating rail collapse controls", () => {
    expect(routeSourceRaw).toContain('resize={false}');
    expect(routeSourceRaw).not.toContain('settingsNavCollapse');
    expect(providerPanelSource).not.toContain('collapse: {');
    expect(routeSourceRaw).toContain('activePageId={showingSettingsIndex');
  });
  it("hosts unsaved leave guard on VDialog instead of a hand-rolled overlay", () => {
    expect(routeSource).toContain("<VDialog");
    expect(routeSource).toContain("open={leaveGuardOpen}");
    expect(routeSource).toContain("contentClassName={styles.leaveGuardPanel}");
    expect(routeSource).toContain("handleSaveAndLeave");
    expect(routeSource).toContain("handleDiscardAndLeave");
    expect(routeSource).toContain("handleCancelLeave");
    expect(routeSource).not.toContain("leaveGuardOverlay");
    expect(styles.leaveGuardPanel).toContain("w-[min(520px,100%)]");
  });

  it("invalidates the compact self-evolution snapshot after evolution configuration changes", () => {
    expect(routeSource).toContain("async function refreshSavedWorkspace");
    expect(routeSource).toContain("queryKeys.evolutionSelfWorkspaceSnapshot()");
    expect(routeSource).not.toContain("queryKeys.evolutionSelfOverview()");
  });

  it("shows trusted feature provenance without creating a second editable state", () => {
    expect(routeSource).toContain("ConfigFeatureDecisionPanel");
    expect(routeSource).toContain("workspace.featureDecisions");
    expect(featureDecisionPanelSource).toContain("featureDecisionReason");
    expect(featureDecisionPanelSource).toContain("featureSource");
    expect(featureDecisionPanelSource).not.toContain("onChange");
  });

  it("renders provider-first configuration without endpoint fingerprint identity", () => {
    expect(routeSource).toContain("ConfigProviderRegistryPanel");
    expect(routeSource).toContain("ConfigProviderWizard");
    expect(routeSource).toContain("ConfigModelMigrationPanel");
    expect(providerPanelSource).toContain("provider.providerId");
    expect(providerPanelSource).toContain("model.modelRef");
    expect(providerPanelSource).toContain("connection");
    expect(providerPanelSource).toContain("models");
    expect(providerPanelSource).toContain("protocols");
    expect(providerPanelSource).toContain("diagnostics");
    expect(providerPanelSource).not.toContain("api_key");
  });

  it("keeps v1 migration preview explicit and apply disabled on unresolved conflicts", () => {
    expect(migrationPanelSource).toContain('preview.status !== "READY"');
    expect(migrationPanelSource).toContain("preview?.conflicts");
    expect(migrationPanelSource).toContain("onApply(preview.previewId, preview.baseHash)");
    expect(migrationPanelSource).toContain('conflict.code === "artifact_path_suspected"');
    expect(migrationPanelSource).not.toContain('conflict.fields?.includes("artifact_path")');
  });

  it("shows all safe model IDs for provider artifact conflicts without rendering paths", () => {
    expect(migrationPanelSource).toContain('conflict.modelIds?.join(", ")');
    expect(migrationPanelSource).not.toContain("conflict.artifactPath");
  });

  it("submits artifact decisions only through a new preview request", () => {
    expect(migrationPanelSource).toContain("onPreview(resolutions)");
    expect(migrationPanelSource).toContain("onPreview([])");
    expect(routeSource).toContain("artifactResolutions");
    expect(routeSource).toContain("ConfigMigrationPreviewRequest");
    expect(routeSource).toContain("setMigrationPreview(response)");
    expect(routeSource).not.toContain("handleApplyMigration(resolutions");
  });

  it("keeps artifact resolution cards and actions wrapping without page-level overflow", () => {
    expect(migrationPanelStyles.resolutionGrid).toContain("[grid-template-columns:repeat(auto-fit,minmax(min(100%,280px),1fr))]");
    expect(migrationPanelStyles.resolutionCard).toContain("[overflow-wrap:anywhere]");
    expect(migrationPanelStyles.resolutionFields).toContain("max-[390px]:[grid-template-columns:minmax(0,1fr)]");
    expect(migrationPanelStyles.actions).toContain("flex-wrap");
    expect(migrationPanelStyles.tableScroll).toContain("[overflow-x:auto]");
    expect(migrationPanelStyles.migration).toContain("min-w-0");
  });

  it("implements the four provider wizard steps", () => {
    expect(wizardSource).toContain('"template"');
    expect(wizardSource).toContain('"connection"');
    expect(wizardSource).toContain('"discovery"');
    expect(wizardSource).toContain('"pin"');
    expect(wizardSource).toContain("canAdvanceProviderWizard");
  });

  it("defaults Provider workspace to model assets home, with quick setup as add-provider entry", () => {
    expect(routeSource).toContain("ConfigQuickSetupPanel");
    expect(routeSource).toContain("useState(false)");
    expect(routeSource).toContain("providerConnecting");
    expect(routeSource).toContain("providerShowMore");
    expect(routeSource).toContain("handlePrepareProviderQuickSetup");
    expect(routeSource).toContain("handleConfirmProviderQuickSetup");
    expect(routeSource).toContain("recommendProviderModel");
    // P0: the add entry lives on the provider list bottom row (add-provider action), not the page header.
    expect(routeSource).toContain("添加供应商");
    expect(routeSource).not.toContain("addConnection");
    expect(routeSource).toContain("返回已配置服务");
    expect(routeSource).not.toContain("① 模型资产");
    expect(routeSource).not.toContain("② 添加连接");
    // Wave 4: quick-setup strings live in the shared bilingual copy table.
    expect(configCopySource.includes("获取模型列表")).toBe(true);
    expect(configCopySource.includes("测试并保存")).toBe(true);
    expect(quickSetupSource.includes("quickSetupGetModels")).toBe(true);
    expect(quickSetupSource.includes("quickSetupTestAndSave")).toBe(true);
    expect(quickSetupStyles.workspace).toContain("max-w-[704px]");
    expect(quickSetupStyles.twoFields).toContain("max-[640px]:grid-cols-[minmax(0,1fr)]");
    expect(quickSetupSource).toContain('state.phase !== "input"');
    expect(quickSetupStylesSource).not.toContain("min-h-[28rem]");
    expect(quickSetupStylesSource).not.toContain("minmax(22rem,0.9fr)_minmax(28rem,1.1fr)");
    expect(routeSource).toContain('workspace.schemaVersion === 2 && isSectionVisible("models")');
    expect(routeSourceRaw).toContain("modelEditorDrafts={modelEditorDrafts}");
    expect(routeSource).toContain('isSectionVisible("models")');
  });

  it("keeps formal config apply outside Provider detection orchestration", () => {
    const ensureStart = configQuickSetupActionsSource.indexOf("const ensureProviderQuickSetup = useCallback");
    const detectionStart = configQuickSetupActionsSource.indexOf("const handlePrepareProviderQuickSetup = useCallback");
    const testAndSaveStart = configQuickSetupActionsSource.indexOf("const handleTestAndSaveProviderQuickSetup = useCallback");
    const cancelStart = configQuickSetupActionsSource.indexOf("const handleCancelProviderQuickSetup = useCallback");
    const confirmationStart = configQuickSetupActionsSource.indexOf("const handleConfirmProviderQuickSetup = useCallback");
    expect(ensureStart).toBeGreaterThanOrEqual(0);
    expect(detectionStart).toBeGreaterThan(ensureStart);
    expect(testAndSaveStart).toBeGreaterThan(detectionStart);
    expect(cancelStart).toBeGreaterThan(testAndSaveStart);
    expect(confirmationStart).toBeGreaterThan(cancelStart);
    const ensureBody = configQuickSetupActionsSource.slice(ensureStart, detectionStart);
    const detectionBody = configQuickSetupActionsSource.slice(detectionStart, testAndSaveStart);
    const testAndSaveBody = configQuickSetupActionsSource.slice(testAndSaveStart, cancelStart);
    const confirmationBody = configQuickSetupActionsSource.slice(confirmationStart, configQuickSetupActionsSource.indexOf("return {\n    handlePrepareProviderQuickSetup"));

    expect(ensureBody.includes("handleCreateProvider")).toBe(true);
    expect(ensureBody.includes("handleApply(")).toBe(false);
    expect(detectionBody.includes("ensureProviderQuickSetup(input)")).toBe(true);
    expect(detectionBody.includes("handleDiscoverProvider")).toBe(true);
    expect(detectionBody.includes("handleApply(")).toBe(false);
    // Direct entry has its own tested-model path; discovery remains optional.
    expect(testAndSaveBody.includes("await configApi.testConfigLlm(")).toBe(true);
    expect(testAndSaveBody.includes("if (!result.ok) throw")).toBe(true);
    expect(testAndSaveBody.indexOf("if (!result.ok)")).toBeLessThan(testAndSaveBody.indexOf("await handleApply("));
    expect(testAndSaveBody.includes("handleDiscoverProvider")).toBe(false);
    expect(confirmationBody.includes("handlePinProviderModels")).toBe(true);
    expect(confirmationBody.includes("handleApply(")).toBe(true);
  });

  it("applies quick setup from the latest synchronized Provider workspace instead of stale React state", () => {
    expect(routeSource).toContain("ConfigApplyDraftOverride");
    expect(routeSource).toContain("draftOverride?: ConfigApplyDraftOverride");
    expect(routeSource).toContain("buildConfigApplyRequestPayload");
    expect(routeSource).toContain("isConfigBaselineStaleErrorMessage");
    expect(routeSource).toContain('handleApply(copy.quickSetupApplyBusy, draftOverride)');
    expect(configCopySource).toContain('quickSetupApplyBusy');
    expect(routeSource).toContain("publicConfig: draftOverride.publicConfig");
    expect(routeSource).toContain("draftMeta: draftOverride.draftMeta");
    // Apply must freeze baseConfig+baseHash as an edit baseline pair across draft pin ops.
    expect(routeSource).toContain("editBaselineRef");
    expect(routeSource).toContain("applyBaseConfig");
    expect(routeSource).toContain("applyBaseHash");
  });

  it("keeps edit baseline hash frozen across draft pin mutations", () => {
    expect(routeSource).toContain("Atomic edit baseline");
    expect(routeSource).toContain("const resetBase = options.resetBase !== false");
    expect(routeSource).toContain("editBaselineRef.current = { baseConfig: nextBaseConfig, baseHash: nextBaseHash }");
    // Pin loop must not adopt response draft hash as the apply baseline.
    expect(routeSource).toContain("Do not adopt response.hash (draft)");
    expect(routeSource).toContain("currentBaseHash = editBaselineRef.current.baseHash || response.baseHash || currentBaseHash");
  });

  it("retries config apply in snapshot mode when baseline pairing is stale", () => {
    expect(routeSource).toContain("isConfigBaselineStaleErrorMessage");
    expect(routeSource).toContain("buildConfigApplyRequestPayload");
    expect(routeSource).toContain("baseConfig: null");
    expect(routeSource).toContain("applyConfigWorkspace(payload)");
    expect(routeSource).toContain("applyConfigWorkspace({");
    expect(routeSource).not.toContain('"/api/config/apply"');
  });

  it("surfaces model test results into notice, row feedback, and workspace reload", () => {
    expect(routeSource).toContain("handleTestProviderModel");
    expect(routeSource).toContain("formatTestNotice(result)");
    expect(routeSource).toContain("verification_persisted");
    expect(routeSource).toContain("workspaceQuery.refetch()");
    expect(providerPanelSource).toContain("verificationMessage");
    expect(configCopySource).toContain("上游 400 拒绝");
    expect(providerPanelSource).toContain("verifyErrBadRequest");
  });

  it("does not auto-discover Provider endpoints when the model surface opens", () => {
    expect(routeSource).not.toContain("autoRefreshAttemptedProviderIds");
    expect(routeSource).not.toContain("refreshDueProviders");
    expect(routeSource).not.toContain("load_public_config");
  });

  it("synchronizes every Provider mutation from the full backend ConfigWorkspace response", () => {
    expect(routeSource).toContain("addDraftProvider(");
    expect(routeSource).toContain("discoverDraftProvider(");
    expect(routeSource).toContain("pinDraftProviderModel(");
    expect(routeSource).toContain("unpinDraftProviderModel(");
    expect(routeSource).toContain("deleteDraftProvider(");
    expect(routeSource).toContain("routePreviewToken: routePreview.routePreviewToken");
    expect((routeSource.match(/syncWorkspace\(response, "success", \{ resetBase: false \}\);/g) ?? []).length).toBeGreaterThanOrEqual(6);
    expect(routeSource).not.toContain("syncProviderProjection");
  });

  it("chains create then discover from the latest synchronized Provider draft", () => {
    expect(routeSource).toContain("providerDraftRequestRef");
    expect(routeSource).toContain("providerDraftRequestRef.current = {");
    expect(routeSource).toContain("publicConfig: workspace.publicConfig");
    expect(routeSource).toContain("const latestDraft = providerDraftRequestRef.current");
    expect(routeSource).toContain("publicConfig: latestDraft.publicConfig");
  });

  it("previews and applies the same proposed Provider route with backend token authority", () => {
    expect(routeSource).toContain("routeEditProviderId");
    expect(routeSource).toContain("routeEditProvider");
    expect(routeSource).toContain("handlePreviewProviderRoute(routeEditProviderId, routeEditProvider)");
    expect(routeSource).toContain("proposedProvider: provider");
    expect(routeSource).toContain("provider: routePreview.proposedProvider");
    expect(routeSource).toContain("routePreviewToken: routePreview.routePreviewToken");
    expect(routeSource).toContain("routePreview.impactedRefs.map");
  });

  it("edits an existing Provider API Key through the draft credential boundary", () => {
    expect(providerPanelSource).toContain("onEditCredential");
    expect(providerPanelSource).toContain("API Key");
    expect(configCopySource).toContain("此供应商下的模型共用一把密钥");
    expect(configCopySource).toContain("默认上下文上限");
    expect(providerPanelSource).toContain("apiKeySharedHint");
    expect(providerPanelSource).toContain("contextLimitRowLabel");
    expect(providerPanelSource).toContain('type="password"');
    expect(providerPanelSource).toContain('provider.credentialState !== "not_required"');
    expect(routeSource).toContain("updateDraftProvider(");
    // Credential PUT body is owned by useConfigProviderDraftActions (param name: credentialValue).
    expect(routeSource).toContain("buildProviderDraftRequest({ providerId, provider, credentialValue })");
    expect(routeSource).toContain("handleUpdateProviderContextWindow");
    expect(routeSource).toContain("if (structuredActionsDisabled || !providerCredentialValue.trim()) return;");
    expect(routeSource).toContain('credentialProvider.credentialState === "not_required"');
    expect(routeSource).toContain("updateProviderCredential(providerId, providerCredentialValue)");
    expect(routeSource).toContain("onSelectProvider={handleSelectProvider}");
    const selection = routeSource.slice(routeSource.indexOf("const handleSelectProvider ="), routeSource.indexOf("function handleEditProviderCredential"));
    expect(selection).toContain("if (providerId === selectedProviderId) return;");
    expect(selection).toContain("clearProviderCredentialDraftState()");
    expect(selection).toMatch(/if \(hasExistingProviderDraft\)\s*\{\s*setPendingProviderDraftAction\(\{ run: switchProvider \}\);\s*return;/);
    expect(routeSource).toContain('setProviderCredentialEditId("")');
    expect(routeSource).toContain('setProviderCredentialValue("")');
    expect(routeSource).toContain("setSelectedProviderId(providerId)");
    expect(routeSource).toContain('setSelectedProviderTab("connection")');
    // Internal env references are needed for safe per-provider credential isolation.
    // The ordinary credential editors must bind only the secret value, never its internal ref.
    const credentialRefInput = /<(?:VInput|VNativeInput|input|VTextarea|VNativeTextarea|textarea)\b[^>]*\b(?:value|defaultValue)=\{[^}]*credential(?:Ref|_ref)/;
    for (const source of [providerPanelSource, routeSourceRaw, quickSetupSource]) {
      expect(credentialRefInput.test(source)).toBe(false);
    }
    expect(configQuickSetupActionsSource.includes("usedRefs")).toBe(true);
    expect(configQuickSetupActionsSource.includes("credential_ref")).toBe(true);
  });

  it("owns typed Provider action feedback and resets local editors when switching Provider", () => {
    expect(routeSource).toContain("providerActionFeedback");
    expect(routeSource).toContain('phase: "busy"');
    expect(routeSource).toContain('phase: "success"');
    expect(routeSource).toContain('phase: "error"');
    expect(configCopySource).toContain("检测中…");
    expect(providerPanelSource).toContain("discoverBusy");
    expect(routeSource).toContain("正在保存 API Key…");
    expect(routeSource).toContain("生成预览中…");
    expect(routeSource).toContain("更新中…");
    expect(routeSource).toContain('setRouteEditProviderId("")');
    expect(routeSource).toContain("setRoutePreview(null)");
    expect(providerPanelSource).toContain('aria-live="polite"');
    expect(providerPanelSource).toContain("activeCredentialProviderId");
    expect(providerPanelSource).toContain("activeRouteProviderId");
  });

  it("uses backend pinned ownership and live references for destructive controls", () => {
    expect(providerPanelSource).toContain("provider.pinnedCount");
    expect(providerPanelSource).toContain("deriveProviderModelActionState(");
    expect(providerPanelSource).toContain("liveReferenceCountByModelRef");
    expect(providerPanelSource).not.toContain("provider.models.length > 0");
    expect(providerPanelSource).not.toContain('availability !== "pinned"');
  });

  it("recovers multi-pin partial success without resubmitting completed models", () => {
    expect(routeSource).toContain("filterAlreadyPinnedModels");
    expect(routeSource).toContain('type: "pin_succeeded"');
    expect(routeSource).toContain("already exists");
    expect(routeSource).toContain('model.availability === "pinned" || model.availability === "missing_remote"');
  });

  it("locks all saved wizard connection fields after creation", () => {
    expect(wizardSource).toContain("isProviderWizardConnectionLocked");
    expect(wizardSource).toContain("dispatchProviderWizardConnectionAction");
    expect(configCopySource).toContain("Provider 已创建");
    expect(wizardSource).toContain("wizardLockedTitle");
    expect(wizardSource).toContain("disabled={connectionLocked}");
    expect(wizardSource).toContain("isDisabled={connectionLocked}");
  });

  it("uses the backend auth kind contract in wizard state and create payload", () => {
    expect(wizardSource).toContain('value={state.authKind}');
    expect(wizardSource).toContain('{ value: "api_key", label: "API key" }');
    expect(wizardSource).toContain('{ value: "oauth", label: "OAuth" }');
    expect(wizardSource).toContain('{ value: "none", label: "None" }');
    expect(wizardSource).not.toContain('value: "bearer"');
    expect(providerLogicSource).toContain("auth_kind: state.authKind");
    expect(providerLogicSource).toContain('requires_credential: state.authKind !== "none"');
  });

  it("reuses one canonical Provider draft builder for suggestion and creation", () => {
    expect(wizardSource).toContain("buildProviderWizardDraft(state, selectedTemplate?.provider)");
    expect(routeSource).toContain("buildProviderWizardDraft(state, template?.provider)");
    expect(wizardSource.includes("providerPresetToWizardState(selectedTemplate)")).toBe(true);
    expect(providerLogicSource.includes("const deployment = asRecord(provider.deployment)")).toBe(true);
    expect(providerLogicSource.includes("runtimeFramework: asString(deployment.runtime_framework)")).toBe(true);
    expect(providerLogicSource.includes("artifactPath: asString(deployment.artifact_path)")).toBe(true);
    expect(wizardSource).not.toContain("asString(templateProvider.runtime_framework)");
    expect(wizardSource).not.toContain("asString(templateProvider.artifact_path)");
    expect(wizardSource).not.toContain("function providerDraft(");
    expect(routeSource).not.toContain("runtime_framework: state.runtimeFramework");
    expect(routeSource).not.toContain("artifact_path: state.artifactPath");
  });

  it("shows capability provenance without native title and avoids fake row-level migration counts", () => {
    expect(providerPanelSource).not.toContain('title={`${observation.source}');
    expect(providerPanelSource).toContain("observation.source");
    expect(providerPanelSource).toContain("observation.confidence");
    expect(providerPanelSource).toContain("observation.checked_at");
    expect(migrationPanelSource).not.toContain('header: "Live references"');
  });

  it("keeps the provider workbench on VUI controls with stable visual-state selectors", () => {
    const providerSources = [providerPanelSource, wizardSource, migrationPanelSource].join("\n");
    const heroUiPackageToken = ["@hero", "ui/react"].join("");
    expect(providerSources).toContain('from "../components/vui"');
    expect(providerSources).not.toContain(heroUiPackageToken);
    expect(providerSources).not.toMatch(/<(button|select|textarea)\b/);
    expect(providerPanelSource).toContain("data-provider-status");
    expect(providerPanelSource).toContain("data-model-availability");
    expect(wizardSource).toContain("data-wizard-step");
    expect(migrationPanelSource).toContain("data-migration-status");
  });

  it("keeps Provider management in shared panes without viewport-sized overlays", () => {
    expect(providerPanelStyles.registryWorkspace).not.toContain("max-[960px]");
    expect(providerPanelSource).toContain("<VListDetailPage");
    expect(providerPanelStylesSource).not.toContain("width:100vw");
  });

  it("keeps quick setup in one bounded responsive form with optional model discovery", () => {
    expect(quickSetupSource.includes('<form className={styles.workspace}')).toBe(true);
    expect(quickSetupSource.includes("event.preventDefault(); submit();")).toBe(true);
    expect(quickSetupSource.includes("onTestAndSave({ provider: state.provider, credentialValue, modelId: modelId.trim() })")).toBe(true);
    expect(quickSetupStyles.root).not.toContain("grid-template-columns");
    expect(quickSetupStyles.workspace).toContain("max-w-[704px]");
    expect(quickSetupStyles.twoFields).toContain("max-[640px]:grid-cols-[minmax(0,1fr)]");
    expect(quickSetupStyles.control).toContain("!h-10");
    expect(quickSetupStyles.control).toContain("max-[640px]:!h-11");
    expect(quickSetupStyles.modelInput).toContain("grid-cols-[minmax(0,1fr)_auto]");
    expect(quickSetupStyles.modelInput).toContain("max-[640px]:grid-cols-[minmax(0,1fr)]");
    expect(quickSetupStyles.modelInput).not.toContain("!w-0");
    expect(routeSourceRaw).toContain("footer={!providerSetupVisible &&");
    expect(quickSetupStyles.primaryAction).toContain("min-h-10");
    expect(styles.providerModeButton).not.toMatch(/min-h-|font-size/);
    // The page header owns creation; the service rail contains search and rows.
    const pageSource = routeSourceRaw.slice(routeSourceRaw.indexOf("<VSettingsFormPage"));
    const headerActions = pageSource.slice(pageSource.indexOf("actions={"), pageSource.indexOf("footerClassName="));
    expect(headerActions).toContain("setProviderConnecting(true)");
    expect(headerActions).toContain(".addService}");
    expect(providerPanelSource).not.toContain('data-provider-action="add-provider"');
    expect(routeSource).toContain("aria-pressed={providerShowMore}");
    expect(routeSource).not.toContain('aria-pressed={providerWorkspaceMode === "quick"}');
    expect(quickSetupStyles.feedback).not.toContain("min-h-");
    expect(quickSetupStylesSource).not.toContain("position:fixed");
    expect(quickSetupStylesSource).not.toContain("bottom-0");
  });

  it("keeps existing Provider management on the shared persistent list-detail workspace", () => {
    expect(providerPanelSource).toContain("WORKBENCH_LAYOUT_IDS.configModelAssets");
    expect(providerPanelStyles.registryWorkspace).not.toContain("max-[960px]");
    expect(providerPanelSource).toContain("<VEntityList");
    expect(providerPanelSource).toContain("workspaceView");
    expect(providerPanelSource).toContain("compactHome");
  });

  it("uses a full workspace placeholder for initial loading and load failure states", () => {
    expect(routeSource).toContain("<ConfigWorkspacePlaceholderPanel title={copy.loading} />");
    expect(placeholderPanelSource).toContain("export function ConfigWorkspacePlaceholderPanel");
    expect(placeholderPanelSource).toContain('from "./ConfigWorkspacePlaceholderPanel.styles"');
    expect(placeholderPanelSource).not.toContain("ConfigRoute.styles");
    expect(routeSource).toContain('tone="error"');
    expect(placeholderPanelSource).toContain("styles.loadingShell");
    expect(placeholderPanelSource).toContain("styles.loadingBoard");
    expect(placeholderPanelStyles.loadingShell).toBeTypeOf("string");
    expect(placeholderPanelStyles.loadingBoard).toBeTypeOf("string");
    expect(routeSource).not.toContain("<section className={styles.loadingSurface}>");
  });

  it("uses comfortable desktop controls and matching six-group placeholders", () => {
    expect(styles.page).toContain("[--control-height:36px]");
    expect(styles.page).toContain("[--vui-control-height-sm:36px]");
    expect(styles.field).toContain("[grid-template-columns:minmax(12rem,0.34fr)_minmax(0,1fr)]");
    expect(styles.actionButton).not.toMatch(/min-height|padding|border-radius/);
    expect(styles.primaryButton).not.toMatch(/min-height|padding|background/);
    expect(configCopySource).toContain("总览与保存");
    expect(configCopySource).toContain("工具与诊断");
    expect(placeholderPanelSource).toContain("placeholderNavOverview");
    expect(placeholderPanelSource).toContain("placeholderNavTooling");
    expect(placeholderPanelStyles.loadingNavList).toContain("[min-height:44px]");
    expect(placeholderPanelStyles.loadingShell).toContain("[height:100%]");
  });

  it("uses direct category navigation with one active page", () => {
    expect(routeSource).toContain("const [activeGroupId, setActiveGroupId]");
    expect(routeSource).toContain("const [activePageId, setActivePageId]");
    expect(routeSource).toContain("<ConfigSettingsSidebar");
    expect(routeSourceRaw).not.toContain("<ConfigSettingsPageTabs");
    expect(routeSource).toContain("activePage?.memberSectionIds.includes(sectionId)");
    expect(routeSource).not.toContain("SIDEBAR_WIDTH_STORAGE_KEY");
    expect(routeSource).not.toContain("beginSidebarResize");
    expect(routeSource).not.toContain("sidebarIndexCollapsed");
    expect(routeSource).not.toContain("styles.sidebarMetaStrip");
    expect(routeSource).toContain("const editorSectionById = new Map(editorSections.map((section) => [section.id, section]))");
    expect(routeSource).toContain("const activeEditorSections = (activePage?.memberSectionIds ?? [])");
    expect(routeSource).toContain(".map((sectionId) => editorSectionById.get(sectionId))");
    expect(styles.page).toContain("flex h-full min-h-0");
    expect(styles.content).toContain("flex");
    expect(styles.content).toContain("h-full");
    expect(styles.pageViewport).toContain("overflow-y-auto");
    expect(styles.pageViewport).toContain("content-start");
    expect(styles.providerModelsLayout).toContain("h-full");
    expect(styles.notice).toContain("relative");
    expect(styles.notice).toContain("z-10");
    expect(styles.notice).toContain("shrink-0");
  });

  it("extracts core Config sections into route-local display panels", () => {
    expect(routeSource).toContain("<ConfigOverviewPanel");
    expect(routeSource).toContain("<ConfigRuntimePanel");
    expect(routeSource).toContain("<ConfigDraftPanel");
    expect(routeSource).toContain("<ConfigProviderRegistryPanel");
    expect(routeSource).toContain("<ConfigProviderWizard");
    expect(routeSource).toContain("<ConfigModelMigrationPanel");
    expect(routeSource).not.toContain('from "./ConfigModelLibraryPanel"');
    expect(routeSource).not.toContain('<section id="config-overview"');
    expect(routeSource).not.toContain('<section id="config-shell"');
    expect(routeSource).not.toContain('<section id="config-draft"');
    expect(routeSource).not.toContain('<section id="config-models"');

    expect(overviewPanelSource).toContain('from "./ConfigOverviewPanel.styles"');
    expect(runtimePanelSource).toContain('from "./ConfigRuntimePanel.styles"');
    expect(draftPanelSource).toContain('from "./ConfigDraftPanel.styles"');
    expect(providerPanelSource).toContain('from "./ConfigProviderRegistryPanel.styles"');
    expect(overviewPanelSource).not.toContain("ConfigRoute.styles");
    expect(runtimePanelSource).not.toContain("ConfigRoute.styles");
    expect(draftPanelSource).not.toContain("ConfigRoute.styles");
    expect(providerPanelSource).not.toContain("ConfigRoute.styles");

    expect(overviewPanelStyles.sectionSurface).toBeTypeOf("string");
    expect(runtimePanelStyles.sectionSurface).toBeTypeOf("string");
    expect(draftPanelStyles.sectionSurface).toBeTypeOf("string");
    expect(providerPanelStyles.sectionSurface).toBeTypeOf("string");
    expect(providerPanelStyles.registryWorkspace).toBeTypeOf("string");
    expect(draftPanelSource).toContain("<LazyJsonCodeMirror");
    expect(routeSource).toContain("onIntakeModeChange");
  });

  it("turns the single workbench behavior setting into a compact, usable action row", () => {
    expect(runtimePanelSource).toContain("styles.behaviorRow");
    expect(runtimePanelSource).toContain("styles.behaviorCopy");
    expect(runtimePanelSource).toContain('aria-label={copy.intakeMode}');
    expect(runtimePanelSource).toContain("<VTabs");
    expect(runtimePanelSource).toContain('value={currentIntakeMode === "auto" ? "auto" : "manual_review"}');
    expect(runtimePanelSource).not.toContain("styles.matrixGrid");
    expect(runtimePanelSource).not.toContain("styles.matrixCard");
    expect(runtimePanelSource).not.toContain("segmentButton");
    expect(runtimePanelStyles.behaviorRow).toContain("[grid-template-columns:minmax(0,1fr)_auto]");
    expect(runtimePanelStyles.intakeTabsTrigger).toContain("min-w-28");
    expect(runtimePanelStyles.intakeTabsTrigger).toContain("min-h-[var(--vui-control-height-sm)]");
    expect(runtimePanelStyles.intakeTabsTrigger).toContain("data-[state=active]");
  });

  it("keeps the config loading placeholder as a dense board with nav, metrics, and specs", () => {
    expect(placeholderPanelSource).toContain("styles.loadingNavPanel");
    expect(placeholderPanelSource).toContain("styles.loadingNavList");
    expect(placeholderPanelSource).toContain("styles.loadingMetricGrid");
    expect(placeholderPanelSource).toContain("styles.loadingSpecGrid");
    expect(placeholderPanelStyles.loadingNavPanel).toBeTypeOf("string");
    expect(placeholderPanelStyles.loadingMetricGrid).toBeTypeOf("string");
    expect(placeholderPanelStyles.loadingBoardHeader).toContain("max-[720px]:[grid-template-columns:1fr]");
    expect(placeholderPanelStyles.loadingMetricGrid).toContain("max-[1120px]:[grid-template-columns:repeat(2,minmax(0,1fr))]");
    expect(placeholderPanelStyles.loadingMetricGrid).toContain("max-[520px]:[grid-template-columns:1fr]");
    expect(placeholderPanelStyles.loadingSpecGrid).toContain("max-[720px]:[grid-template-columns:1fr]");
    expect(extractedPanelStylesSource).toContain("loadingMetricGrid");
  });

  it("moves supplemental config explanation into hover text instead of permanent helper copy", () => {
    expect(routeSource).toContain("subtitleHint");
    expect(routeSource).toContain('subtitleHint={copy.subtitleHint}');
    expect(overviewPanelSource).toContain("sourceBodyShort");
    expect(configCopySource).toContain("高级管理");
    expect(providerPanelSource).toContain('data-vui-region="config-provider-connection"');
    expect(configCopySource).toContain("添加当前结果");
    expect(configCopySource).toContain("修改地址与协议");
    expect(providerPanelSource).toContain("advancedManage");
    expect(providerPanelSource).toContain("pinAllTemplate");
    expect(providerPanelSource).toContain("editRouteAction");
    expect(overviewPanelSource).toContain('title={copy.sourceBody}');
    expect(providerPanelSource).toContain('title={provider.providerId}');
    expect(routeSource).toContain('title={copy.openEnvironmentHint}');
    expect(routeSource).not.toContain('<span className={styles.helperText}>{copy.openEnvironmentHint}</span>');
  });

  it("keeps overview concise and moves raw configuration into tooling", () => {
    expect(routeSource).toContain('modelCenterModels: "可选模型"');
    expect(overviewPanelSource).toContain("workspace.modelOptions.length");
    expect(overviewPanelSource).not.toContain("workspace.modelLibraryCount");
    expect(overviewPanelSource).toContain("workspace.blockingCount");
    expect(overviewPanelSource).toContain("workspace.warningCount");
    expect(overviewPanelSource).not.toContain("onOpenEnvironment");
    expect(overviewPanelSource).not.toContain("workspace.rawToml");
    expect(draftPanelSource).toContain("rawToml: string");
    expect(draftPanelSource).toContain("configPath: string");
    expect(draftPanelSource).toContain("<LazyJsonCodeMirror");
    expect(draftPanelSource).toContain("<pre");
    expect(routeSource).toContain('activePage?.id === "tooling-git"');
    expect(routeSource).toContain("developerModeConfig.enabled");
    expect(routeSource).toContain("aria-label={copy.developerModeReadonly}");
  });

  it("puts live health evidence before troubleshooting configuration", () => {
    const healthPanelIndex = routeSource.indexOf("<ConfigHealthDiagnosticsPanel");
    const editorSectionsIndex = routeSource.indexOf("activeEditorSections.map");

    expect(healthPanelIndex).toBeGreaterThan(-1);
    expect(editorSectionsIndex).toBeGreaterThan(-1);
    expect(healthPanelIndex).toBeLessThan(editorSectionsIndex);
    expect(routeSource).toContain("日常联网与安全、健康诊断、日志追踪和高级维护分层管理。");
  });

  it("keeps the model settings group dense enough to use the bottom viewport", () => {
    expect(routeSource).toContain('isSectionVisible("models")');
    expect(styles.content).toContain("overflow-hidden");
    expect(styles.pageViewport).toContain("min-h-0");
    expect(routeSource).toContain("<ConfigProviderRegistryPanel");
    expect(providerPanelSource).toContain('id="config-models"');
    expect(providerPanelSource).toContain("styles.registryWorkspace");
    // P1: the model domain split into scan rows (entity list) + a detail pane,
    // replacing the old inline VDenseTable.
    expect(providerPanelSource).toContain("<VEntityList");
    expect(providerPanelSource).toContain('data-vui-region="config-models-detail"');
    expect(routeSource).toContain("onProbeImageInput={(modelRef) =>");
    expect(providerPanelSource).toContain('data-model-capability-action="image_input"');
    expect(routeSource).toContain("styles.configEditorSection");
    expect(routeSource).toContain("styles.notice");
    expect(providerPanelSource).toContain("styles.tableScroll");
    expect(providerPanelSource).toContain("styles.modelIdentity");
    expect(stylesSource).toContain("contentModels:");
    expect(providerPanelStylesSource).toContain("registryWorkspace:");
    expect(providerPanelStylesSource).toContain("tableScroll:");
    expect(stylesSource).toContain("configEditorSection:");
  });

  it("converges the provider registry into a compact VUI workbench contract", () => {
    expect(providerPanelStylesSource).not.toMatch(/\bsurface-card\b(?!\))/);
    expect(providerPanelStyles.sectionSurface).toContain("!rounded-none");
    expect(providerPanelSource).toContain("WORKBENCH_LAYOUT_IDS.configModelAssets");
    // Whole-row viewport geometry is verified in the real page. The route
    // contract protects VUI ownership, filtering, and real model operations.
    expect(providerPanelSource).toContain("<VStringSelect");
    expect(providerPanelSource).toContain("filterProviderModels");
    expect(providerPanelSource).toContain("deriveProviderModelActionState");
    expect(providerPanelSource).toContain("copy.searchModelsAria");
    expect(configCopySource).toContain("搜索模型");
    expect(configCopySource).toContain("测试调用");
    expect(providerPanelSource).toContain("copy.testCall");
    expect(providerPanelSource).toContain("verificationStatus");
    expect(routeSource).toContain("handleTestProviderModel");
  });

  it("bounds Config diagnostics and transient notices so long text cannot force page overflow", () => {
    expect(styles.notice).toMatch(/min-w-0|\[min-width:0\]/);
    expect(styles.notice).toContain("[overflow-wrap:anywhere]");
    expect(diagnosisPanelStyles.blockerCard).toContain("[min-width:0]");
    expect(diagnosisPanelStyles.blockerHeader).toContain("[&_h3]:[overflow-wrap:anywhere]");
    expect(styles.profileTableWrap).toContain("[min-width:0]");
    expect(healthDiagnosticsPanelStyles.findingCard).toContain("[min-width:0]");
    expect(healthDiagnosticsPanelStyles.healthPanelHeader).toContain("[min-width:0]");
    expect(healthDiagnosticsPanelStyles.quickActionItem).toContain("max-[520px]:[grid-template-columns:1fr]");
  });

  it("groups repeated config blockers and routes repair directly to Provider credentials", () => {
    expect(routeSource).toContain("<ConfigDiagnosisPanel");
    expect(routeSource).toContain("onRepairProvider={handleRepairProviderCredential}");
    expect(routeSource).toContain('setActiveGroupId("models-profiles")');
    expect(routeSource).toContain('setActivePageId("model-connection")');
    expect(routeSource).toContain("setProviderConnecting(false)");
    expect(routeSource).toContain('setSelectedProviderTab("connection")');
    expect(routeSource).not.toContain("workspace.diagnosis.blocking_issues.map");
    expect(diagnosisPanelSource).toContain("groupConfigDiagnosisIssues");
    expect(diagnosisPanelSource).toContain("data-provider-repair");
    expect(diagnosisPanelStyles.summaryGrid).toContain("grid-template-columns:repeat(3");
    expect(diagnosisPanelStyles.supportGrid).toContain("[align-items:start]");
  });

  it("keeps the tablet config sidebar compact instead of stretching every control full width", () => {
    // Wave 8: old route sidebarStatus/sidebarNavPanel keys pruned; ownership is ConfigSettingsNavigation.
    expect(settingsNavigationStyles.sidebar).toContain("max-[720px]:w-full");
    expect(settingsNavigationStyles.sidebar).toContain("max-[720px]:h-auto");
    expect(settingsNavigationStyles.sidebar).toContain("max-[720px]:overflow-visible");
    expect(settingsNavigationStyles.groupNav).toContain("max-[720px]:hidden");
    expect(settingsNavigationStyles.mobileCategory).toContain("max-[720px]:grid");
    expect(settingsNavigationStyles.groupButton).toContain("!w-full");
    expect(settingsNavigationStyles.pageButton).toContain("shrink-0");
    // Residual route map buttonBlock (if present) stays content-sized, not forced full-width at tablet.
    if ("buttonBlock" in styles) {
      expect(styles.buttonBlock).toContain("[width:auto]");
      expect(styles.buttonBlock).not.toContain("[width:100%]");
    }
  });

  it("keeps the settings workbench readable over custom backgrounds with a bounded draft editor", () => {
    expect(routeSource).toContain("styles.configHeader");
    expect(routeSource).toContain("styles.configStatusActions");
    expect(routeSource).toContain("VSettingsFormPage");
    expect(routeSource).toContain('data-vui-recipe="config-settings-workbench"');
    expect(routeSource).toContain("<ConfigSettingsSidebar");
    expect(routeSource).not.toContain("styles.sidebarMetaStrip");
    expect(routeSource).not.toContain("styles.sidebarStatusCompact");
    expect(routeSource).not.toContain("styles.sidebarMetrics");

    expect(stylesSource).toContain("const readablePanelSurface");
    expect(stylesSource).toContain("const readableRowSurface");
    expect(stylesSource).toContain('from "../design/vuiSurfaceRecipes"');
    expect(stylesSource).toContain("vuiElevatedPanelClass");
    expect(styles.page).toContain("bg-vui-surface-workspace");
    expect(stylesSource).toContain("configHeader:");
    expect(styles.configHeader).toMatch(/bg-vui-surface-panel|var\(--vui-surface-panel\)/);
    expect(styles.content).toMatch(/!bg-vui-surface-panel|bg-vui-surface-panel/);

    expect(draftPanelSource).toContain("styles.draftWorkbench");
    expect(draftPanelSource).toContain("styles.draftActionRail");
    expect(draftPanelStylesSource).toContain("const readablePanelSurface");
    expect(draftPanelStyles.draftWorkbench).toContain("[grid-template-rows:auto_minmax(22rem,1fr)_auto]");
    expect(draftPanelStyles.editorWrap).toContain("[min-height:22rem]");
    expect(draftPanelStyles.sectionSurface).toContain("[height:100%]");
    expect(draftPanelStyles.sectionSurface).not.toContain("color-mix(in_srgb,var(--vui-surface-panel)_72%,transparent)");
    expect(overviewPanelStyles.sectionSurface).not.toContain("color-mix(in_srgb,var(--vui-surface-panel)_72%,transparent)");
    expect(runtimePanelStyles.sectionSurface).not.toContain("color-mix(in_srgb,var(--vui-surface-panel)_72%,transparent)");
    expect(providerPanelStyles.sectionSurface).not.toContain("color-mix(in_srgb,var(--vui-surface-panel)_72%,transparent)");
    expect(healthDiagnosticsPanelStyles.sectionSurface).not.toContain("color-mix(in_srgb,var(--vui-surface-panel)_72%,transparent)");
    expect(placeholderPanelStyles.loadingBoard).not.toContain("color-mix(in_srgb,var(--vui-surface-panel)_72%,transparent)");
  });

  it("keeps Config image editors and model content constrained on narrow screens", () => {
    // Settings nav width is owned by VSplitWorkspace + WORKBENCH_LAYOUT_IDS.configSettings.
    expect(routeSource).toContain("VSplitWorkspace");
    expect(routeSource).toContain("WORKBENCH_LAYOUT_IDS.configSettings");
    expect(routeSourceRaw).toContain("resize={false}");
    expect(routeSource).not.toContain("usePersistedPaneResize");
    expect(routeSource).not.toContain("PaneResizeHandle");
    expect(styles.page).toContain("flex h-full min-h-0");
    expect(styles.settingsSplit).toContain("flex-1");
    expect(settingsNavigationStyles.sidebar).toContain("max-[720px]:w-full");
    expect(settingsNavigationStyles.sidebar).toContain("max-[720px]:h-auto");
    expect(settingsNavigationStyles.groupNav).toContain("max-[720px]:hidden");
    expect(settingsNavigationStyles.mobileCategory).toContain("max-[720px]:grid");

    expect(stylesSource).toContain("contentModels:");
    expect(styles.contentModels).toContain("max-[720px]:[max-height:none]");
    expect(styles.contentModels).toContain("max-[720px]:[overflow:visible]");

    expect(stylesSource).toContain("avatarCropWorkspace:");
    expect(styles.avatarCropWorkspace).toContain("[display:grid]");
    expect(styles.avatarCropWorkspace).toContain("[min-width:0]");
    expect(styles.avatarCropWorkspace).toContain("max-[720px]:[grid-template-columns:1fr]");

    expect(stylesSource).toContain("avatarImageEditor:");
    expect(styles.avatarImageEditor).toContain("[display:grid]");
    expect(styles.avatarImageEditor).toContain("[min-width:0]");
    expect(styles.avatarImageValue).toContain("[display:flex]");
    expect(styles.avatarImageValue).toContain("[max-width:100%]");

    expect(stylesSource).toContain("themeBackgroundImageEditor:");
    expect(styles.themeBackgroundImageEditor).toContain("[display:grid]");
    expect(styles.themeBackgroundImageEditor).toContain("[min-width:0]");
    expect(styles.themeBackgroundImageValue).toContain("[min-width:0]");
    expect(styles.themeBackgroundImageValue).toContain("[max-width:100%]");

    expect(stylesSource).toContain("userProfileAvatarFields:");
    expect(styles.userProfileAvatarFields).toContain("grid-cols-1");
  });

  it("supports Agent Center return links and section deep links", () => {
    expect(routeSource).toContain("useSearchParams");
    expect(routeSource).toContain("safeAgentCenterReturnToPath");
    expect(routeSource).toContain("const lastRequestedSelectionRef = useRef(\"\")");
    expect(routeSource).toContain("const requestedSectionId = String(searchParams.get(\"section\") || \"\").trim()");
    expect(routeSource).toContain("const returnToPath = safeAgentCenterReturnToPath(searchParams.get(\"returnTo\"))");
    expect(routeSource).toContain("const returnToLabel = searchParams.get(\"returnLabel\") === \"agents\" ? copy.returnToAgents : copy.returnToSource");
    expect(routeSource).toContain("requestedSelectionKey !== lastRequestedSelectionRef.current");
    expect(routeSource).toContain("lastRequestedSelectionRef.current = requestedSelectionKey");
    expect(routeSource).toContain("const requestedPageId = String(searchParams.get(\"page\") || \"\").trim()");
    expect(routeSource).toContain("const requestedFocusSectionId = String(searchParams.get(\"focus\") || \"\").trim()");
    expect(routeSource).toContain("buildConfigSettingsNavigationSearch(searchParams, groupId, pageId, focusSectionId, focusFieldId)");
    expect(routeSource).toContain("setActiveGroupId(requestedGroup?.id ?? \"\")");
    expect(routeSource).toContain("<VRouteLinkButton");
    expect(routeSource).toContain("className={styles.returnButton}");
    expect(routeSource).toContain("to={returnToPath}");
    expect(routeSource).not.toContain('import { Link, type BlockerFunction');
    expect(stylesSource).toContain("returnButton:");
  });

  it("splits Provider creation into service-class templates and concrete model discovery", () => {
    expect(wizardSource).toContain("TEMPLATE_GROUPS");
    expect(wizardSource).toContain('"official_api"');
    expect(wizardSource).toContain('"local_runtime"');
    expect(wizardSource).toContain("templateModelFamily");
    expect(wizardSource).toContain("onDiscover");
    expect(wizardSource).not.toContain("modelPresetGroups.map");
  });

  it("shows developer mode as launcher-owned read-only state", () => {
    expect(routeSource).toContain("developerModeReadonly");
    expect(routeSource).toContain("developerModeControlled");
    expect(routeSource).toContain("Launcher 控制");
    expect(routeSource).not.toContain("styles.sidebarMetaStrip");
    expect(routeSource).not.toContain("updateLauncherDeveloperMode");
    expect(routeSource).not.toContain("developer-mode/cleanup");
  });

  it("routes cleanup diagnostics to Launcher maintenance instead of Web Reset", () => {
    expect(routeSource).toContain("healthOpenLauncher");
    expect(routeSource).toContain("<ConfigHealthDiagnosticsPanel");
    expect(healthDiagnosticsPanelSource).toContain('from "./ConfigHealthDiagnosticsPanel.styles"');
    expect(healthDiagnosticsPanelSource).not.toContain("ConfigRoute.styles");
    expect(healthDiagnosticsPanelSource).not.toContain("ConfigRoute.module.css");
    expect(healthDiagnosticsPanelSource).toContain('href="/launcher"');
    expect(healthDiagnosticsPanelStyles.sectionSurface).toBeTypeOf("string");
    expect(healthDiagnosticsPanelStyles.logHelperGrid).toBeTypeOf("string");
    expect(extractedPanelStylesSource).toContain("logHelperGrid");
    expect(routeSource).toContain("queryKeys.launcherMaintenanceSummary()");
    expect(routeSource).not.toContain("healthOpenReset");
    expect(healthDiagnosticsPanelSource).not.toContain("healthOpenReset");
    expect(routeSource).not.toContain("queryKeys.resetSummary()");
    expect(healthDiagnosticsPanelSource).not.toContain("`/reset?item=");
    expect(healthDiagnosticsPanelSource).not.toContain('href={`/reset?item=');
  });

  it("moves health diagnostics display into a route-local panel while keeping ConfigRoute as query owner", () => {
    expect(routeSource).toContain("const ConfigHealthDiagnosticsPanel = lazy(() =>");
    expect(routeSource).toContain('import("./ConfigHealthDiagnosticsPanel")');
    expect(routeSource).toContain("<ConfigHealthDiagnosticsPanel");
    expect(routeSource).toContain("diagnostics={healthDiagnosticsQuery.data}");
    expect(routeSource).toContain("loading={healthDiagnosticsQuery.isLoading || healthDiagnosticsQuery.isFetching}");
    expect(routeSource).toContain("void healthDiagnosticsQuery.refetch();");

    expect(routeSource).not.toContain("function LogHelperCenter");
    expect(routeSource).not.toContain("function HealthFindingCard");
    expect(routeSource).not.toContain("function HealthQuickActionLink");
    expect(routeSource).not.toContain("function SessionHelperCard");
    expect(routeSource).not.toContain("function LogHelperCard");

    expect(healthDiagnosticsPanelSource).toContain("export function ConfigHealthDiagnosticsPanel");
    expect(healthDiagnosticsPanelSource).toContain("function HealthFindingCard");
    expect(healthDiagnosticsPanelSource).toContain("function HealthQuickActionLink");
    expect(healthDiagnosticsPanelSource).toContain("function SessionHelperCard");
    expect(healthDiagnosticsPanelSource).toContain("function LogHelperCard");
  });

  it("keeps full diagnostic timestamps and migration model identifiers in VUI tooltips", () => {
    expect(healthDiagnosticsPanelSource).toContain("VStatusChip");
    expect(healthDiagnosticsPanelSource).toContain('from "../components/vui"');
    expect(healthDiagnosticsPanelSource).toContain("VButton");
    expect(healthDiagnosticsPanelSource).toContain("VSection");
    expect(healthDiagnosticsPanelSource).toContain("VTooltip");
    expect(healthDiagnosticsPanelSource).toContain("<VTooltip content={helper.updatedAt}>");
    expect(healthDiagnosticsPanelSource).toContain("<VTooltip content={helper.lastModifiedAt}>");
    expect(healthDiagnosticsPanelSource).not.toContain("title={helper.updatedAt}");
    expect(healthDiagnosticsPanelSource).not.toContain("title={helper.lastModifiedAt}");
    expect(migrationPanelSource).toContain("VTooltip,");
    expect(migrationPanelSource).toContain("<VTooltip content={row.legacyModelId}>");
    expect(migrationPanelSource).toContain("<VTooltip content={row.modelRef}>");
    expect(migrationPanelSource).not.toContain("title={row.legacyModelId}");
    expect(migrationPanelSource).not.toContain("title={row.modelRef}");
  });

  it("keeps health diagnostics cleanup and reset hints routed to Launcher maintenance", () => {
    expect(healthDiagnosticsPanelSource).toContain("healthOpenLauncher");
    expect(healthDiagnosticsPanelSource).toContain('href="/launcher"');
    expect(healthDiagnosticsPanelSource).toContain("action.resetItemId ? \"/launcher\"");
    expect(healthDiagnosticsPanelSource).not.toContain("`/reset?item=");
    expect(healthDiagnosticsPanelSource).not.toContain("href={`/reset?item=");
    expect(routeSource).not.toContain("`/reset?item=");
    expect(routeSource).not.toContain("href={`/reset?item=");
  });

  it("keeps workbench background image settings separate from avatar cropping", () => {
    expect(routeSource).toContain("themeBackgroundImagePreviewUrl");
    expect(routeSource).toContain("renderThemeBackgroundControl");
    expect(routeSource).toContain("uploadThemeBackgroundFile");
    expect(routeSource).toContain("className={childExpanded ? styles.treeWide : styles.treeObjectCell}");
    expect(routeSource).not.toContain('path === "ui.workbench_theme"');
    expect(routeSource).toContain('kind === "background_image"');
    expect(routeSource).toContain("/api/config/theme-background-image");
    expect(routeSource).toContain("onThemeBackgroundImageUpload");
    expect(routeSource).toContain("copy.uploadThemeBackgroundImage");
    expect(routeSource).toContain("copy.clearThemeBackgroundImage");
    expect(routeSource).toContain("copy.themeBackgroundPresetTitle");
    expect(routeSource).toContain("className={styles.themeBackgroundPresetTitle}");
    expect(routeSource).toContain("{active ? <em>{copy.currentBadge}</em> : null}");
    expect(routeSource).toContain("title={hint || undefined}");
    expect(routeSource).toContain("themeBackgroundPresetButton");
    expect(routeSource).toContain("aria-pressed={active}");
    expect(stylesSource).toContain("themeBackgroundDropButton:");
    expect(stylesSource).toContain("themeBackgroundImagePreview:");
    expect(stylesSource).toContain("themeBackgroundPresetGrid:");
    expect(stylesSource).toContain("themeBackgroundImageValue:");
    expect(routeSource).toContain("themeBackgroundPresetButton");
    expect(routeSource).toContain("aria-pressed={active}");
    expect(routeSource).toContain("{active ? <em>{copy.currentBadge}</em> : null}");
    expect(stylesSource).toContain("themeBackgroundDropButton:");
    expect(stylesSource).toContain("themeBackgroundPresetGrid:");
    expect(stylesSource).toContain("[display:grid]");
    expect(stylesSource).toContain("themeBackgroundPresetButton:");
  });

  it("renders the Web user avatar as a compact image control instead of a raw path field", () => {
    expect(routeSource).toContain("avatarImageDisplayName");
    expect(routeSource).toContain("copy.avatarImageCurrent");
    expect(routeSource).toContain("copy.avatarImageEmpty");
    expect(routeSource).toContain("copy.avatarImageClickToUpload");
    expect(routeSource).toContain("className={styles.avatarImageDropButton}");
    expect(routeSource).toContain("className={styles.avatarImageUploadCue}");
    expect(routeSource).toContain("className={styles.avatarImageMeta}");
    expect(routeSource).toContain("await beginAvatarCrop(file, absolutePath)");
    expect(stylesSource).toContain("avatarImageMeta:");
    expect(stylesSource).toContain("avatarImageDropButton:");
    expect(stylesSource).toContain("avatarImageUploadCue:");
    expect(stylesSource).toContain("avatarImageDropButton:");
    expect(stylesSource).toContain("avatarImageMeta:");
  });

  it("keeps empty string-list settings out of object-list layout blocks", () => {
    expect(routeSource).toContain("function isConfigObjectListValue");
    expect(routeSource).toContain('kind === "string_list"');
    expect(routeSource).toContain("value.length > 0");
    expect(routeSource).toContain("isConfigObjectListValue(childValue, childMetaKind)");
    expect(routeSource).toContain("isConfigObjectListValue(nodeValue, metaMap[absolutePath]?.kind)");
    expect(routeSource).not.toContain("childValue.every((item) => isPlainObject(item))");
    expect(routeSource).not.toContain("Array.isArray(nodeValue) && nodeValue.every");
  });

  it("uses a dedicated user profile layout for identity, preferences, and avatar settings", () => {
    const userProfileSource = routeSource.slice(
      routeSource.indexOf("function renderUserProfileBody"),
      routeSource.indexOf("function renderObjectEntry"),
    );
    expect(routeSource).toContain("function renderUserProfileBody");
    expect(routeSource).toContain('absolutePath === "user_profile"');
    expect(routeSource).toContain("styles.userProfileLayout");
    expect(routeSource).toContain("styles.userProfilePrimaryGrid");
    expect(routeSource).toContain("styles.userProfileIdentityFields");
    expect(routeSource).toContain("styles.userProfileAvatarGroup");
    expect(routeSource).toContain("styles.userProfileAvatarFields");
    expect(routeSource).toContain("styles.userProfileAdvancedFields");
    expect(routeSource).toContain("copy.userProfileAvatarGroupTitle");
    expect(routeSource).toContain("copy.userProfileAvatarGroupHint");
    expect(userProfileSource).toContain("presentation.commonTitle");
    expect(userProfileSource).toContain("presentation.advancedTitle");
    expect(userProfileSource).toContain("presentation.advancedHint");
    expect(userProfileSource).toContain("aria-expanded={advancedExpanded}");
    expect(userProfileSource.indexOf('field("display_name")')).toBeLessThan(userProfileSource.indexOf("advancedExpanded ?"));
    expect(userProfileSource.indexOf('field("bio")')).toBeGreaterThan(userProfileSource.indexOf("advancedExpanded ?"));
    expect(userProfileSource.indexOf('field("preferences")')).toBeGreaterThan(userProfileSource.indexOf("advancedExpanded ?"));
    expect(stylesSource).toContain("userProfileLayout:");
    expect(stylesSource).toContain("userProfilePrimaryGrid:");
    expect(stylesSource).toContain("userProfileIdentityFields:");
    expect(stylesSource).toContain("userProfileAvatarFields:");
    expect(stylesSource).toContain("userProfileAdvancedFields:");
    expect(stylesSource).toContain("[display:grid]");
    expect(styles.userProfilePrimaryGrid).toContain("grid-cols-1");
    expect(styles.userProfileAvatarFields).toContain("grid-cols-1");
    expect(styles.userProfileAdvancedFields).toContain("[grid-template-columns:minmax(0,1fr)]");
  });

  it("progressively discloses advanced pet and context-compression settings", () => {
    expect(routeSource).toContain('from "./configSectionPresentation"');
    expect(routeSource).toContain("advancedExpanded: false");
    expect(routeSource).toContain("expanded: configSectionExpandedByDefault(sectionId)");
    expect(routeSource).toContain("defaultSectionUiState(section.id)");
    expect(routeSource).toContain("const presentation = configSectionPresentation(section.id, lang)");
    expect(routeSource).toContain("configSectionTierCounts(section.id, section.fieldCount)");
    expect(routeSource).toContain("isCommonConfigSectionEntry(section.id, childPath)");
    expect(routeSource).toContain("return Boolean(metaMap[childPath])");
    expect(routeSource).toContain("presentation.commonTitle");
    expect(routeSource).toContain("presentation.advancedTitle");
    expect(routeSource).toContain("presentation?.sectionTitle ?? section.title");
    expect(routeSource).toContain("presentation?.sectionSummary ?? section.summary");
    expect(routeSource).toContain("aria-expanded={advancedExpanded}");
    expect(routeSource).toContain("advancedEntries.length > 0");
    expect(routeSource).toContain('contentLayout="plain"');
    expect(routeSource).toContain("isDenseConfigSection(section) && !presentation");
    expect(routeSource).toContain("configSectionFieldCopy(path, lang)");
    expect(routeSource).toContain('presentation.layout === "compact_paths" ? styles.configCompactPathProgressiveBody : ""');
    expect(routeSource).toContain('presentation.layout === "compact_paths" && advancedEntries.length > 0 ? styles.configCompactAdvancedProgressiveBody : ""');
    expect(stylesSource).toContain("configProgressiveBody:");
    expect(stylesSource).toContain("configCompactPathProgressiveBody:");
    expect(stylesSource).toContain("configCompactAdvancedProgressiveBody:");
    expect(stylesSource).toContain("configTierHeader:");
    expect(stylesSource).toContain("configAdvancedToggle:");
    expect(stylesSource).toContain("configAdvancedBody:");
    expect(styles.configAdvancedToggle).toContain("w-full");
    expect(styles.treeGrid).toContain("grid-cols-1");
    expect(styles.treeFieldCardView).toContain("grid-cols-[16rem_minmax(0,1fr)]");
    expect(styles.pageViewport).toContain("max-w-[1104px]");
    expect(styles.treeFieldCard).not.toContain("bg-vui-surface-row");
    expect(routeSource).not.toContain("configCommonGridClass");
  });

  it("wires the wave-1 save model: immediate rows, pending count, invalid blocking, and guard", () => {
    // 即时/草稿声明单源在 configApplyModel；行内即时变更走同一 preview+apply 管线。
    expect(routeSource).toContain("shouldImmediateApplyFieldKind");
    expect(routeSource).toContain("handleImmediateFieldChange");
    expect(configApplyModelSource).toContain("IMMEDIATE_FIELD_KINDS");
    expect(configApplyModelSource).toContain('new Set(["boolean", "select"])');
    // 全局保存按钮常显待保存计数，非法草稿阻塞保存。
    expect(routeSource).toContain("collectPendingDraftLeaves");
    expect(routeSource).toContain("config-pending-save-count");
    expect(routeSource).toContain("canApplyConfigWorkspace");
    expect(routeSource).toContain("foldPendingSectionDrafts");
    // 非法草稿阻塞分区保存（不再静默存原始串）。
    expect(routeSource).toContain("resolveDraftSubtreeForSave");
    expect(routeSource).toContain("sectionSaveBlocked");
    // 离开守卫与跨页 presence 接入分区草稿计数。
    expect(routeSource).toContain("hasPendingSectionDrafts");
    expect(routeSource).toContain("pendingConfigDraftCount > 0");
    // 行原语来自 VUI，而非路由本地复刻。
    expect(routeSource).toContain("VSettingsRow");
    expect(routeSource).toContain("VSettingsGroupCard");
  });

  it("uses the approved wave-1 row density for large config sections with many fields", () => {
    expect(routeSource).toContain("function isDenseConfigSection");
    expect(routeSource).toContain("Number(section.fieldCount || 0) >= 12");
    expect(routeSource).toContain("styles.configDenseSection");
    expect(routeSource).toContain("styles.treeGrid");
    expect(routeSource).toContain("styles.treeFieldCardView");
    expect(routeSource).toContain("styles.treeFieldCardEdit");
    expect(routeSource).toContain("styles.treeObjectCell");
    expect(routeSource).toContain("styles.treeToggle");
    expect(stylesSource).toContain("configDenseSection:");
    // Settings-align wave 1: dense sections keep the single-column row density
    // (settings group card + rows) — multi-column grid overrides are retired.
    expect(stylesSource).not.toContain("[&>_.treeGrid]:[grid-template-columns:repeat(3,minmax(220px,1fr))]");
    expect(stylesSource).not.toContain("max-[1500px]:[&>_.treeGrid]:[grid-template-columns:repeat(2,minmax(220px,1fr))]");
    expect(styles.configDenseSection).not.toContain("treeGrid]:[grid-template-columns");
    expect(styles.configDenseSection).not.toContain("repeat(auto-fit");
    expect(stylesSource).toContain("treeGrid:");
  });

  it("keeps operational settings readable over custom workbench backgrounds", () => {
    expect(styles.page).toContain("bg-vui-surface-workspace");
    expect(styles.page).toContain("isolation-isolate");
    expect(styles.sidebar).toMatch(/bg-vui-surface-panel|var\(--vui-surface-panel\)/);
    expect(styles.sectionSurface).toMatch(/bg-vui-surface-panel|var\(--vui-surface-panel\)/);
    expect(styles.treeGrid).toContain("grid-cols-1");
    expect(styles.configDenseSection).not.toContain("[&>_.treeGrid]:[grid-template-columns");
    expect(styles.configDenseSection).not.toContain("repeat(auto-fit");
    expect(styles.treeFieldValue).toContain("text-vui-fg-secondary");
    expect(healthDiagnosticsPanelStylesSource).toContain("vuiSurfaceRecipes");
    expect(healthDiagnosticsPanelStyles.sectionSurface).toMatch(/bg-vui-surface-panel|var\(--vui-surface-panel\)/);
    expect(healthDiagnosticsPanelStyles.findingCard).toMatch(/bg-vui-surface-row|var\(--vui-surface-row\)/);
  });

  it("keeps extracted Config panels on local VUI/Tailwind surface contracts", () => {
    expect(extractedPanelStylesSource).toContain("const panelSurface");
    expect(extractedPanelStylesSource).toContain("vuiSurfaceRecipes");
    expect(extractedPanelStylesSource).toContain("var(--vui-control-muted)");
    expect(extractedPanelStylesSource).toContain("var(--vui-border-subtle)");
    expect(overviewPanelStyles.sectionSurface).toMatch(/bg-vui-surface-panel|var\(--vui-surface-panel\)/);
    expect(runtimePanelStyles.intakeTabsList).toContain("bg-[var(--vui-surface-toolbar)]");
    expect(runtimePanelSource).toContain("<VTabs");
    expect(runtimePanelSource).not.toContain("segmentButton");
    expect(draftPanelStyles.actionButton).not.toMatch(/min-height|padding|background/);
    expect(healthDiagnosticsPanelStyles.findingCard).toMatch(/bg-vui-surface-row|var\(--vui-surface-row\)/);
    expect(placeholderPanelStyles.loadingBoard).toMatch(/bg-vui-surface-panel|var\(--vui-surface-panel\)/);
    expect(extractedPanelStylesSource).not.toContain("[background:var(--vui-gradient-route-soft),var(--surface-panel)]");
  });

  it("keeps Config section roots and status primitives in their direct layout slots", () => {
    const affectedPanelSources = [
      draftPanelSource,
      diagnosisPanelSource,
      overviewPanelSource,
      runtimePanelSource,
      healthDiagnosticsPanelSource,
    ].join("\n");

    expect(affectedPanelSources).not.toMatch(/<VSurface[\s\S]*?<VSection/);
    expect(routeSource).not.toMatch(/<VSurface as="section" id="config-diagnostics"[\s\S]*?<VSection/);
    expect(draftPanelSource).toContain("headerClassName={styles.sectionHeader}");
    expect(overviewPanelSource).toContain("headerClassName={styles.sectionHeader}");
    expect(runtimePanelSource).toContain("headerClassName={styles.sectionHeader}");
    expect(healthDiagnosticsPanelSource).toContain("headerClassName={styles.sectionHeader}");
    expect(diagnosisPanelSource).toContain("headerClassName={styles.sectionHeader}");
    // Header chrome lives inside VSettingsFormPage (settings-form-page recipe).
    expect(routeSource).toContain("VSettingsFormPage");
    expect(routeSource).not.toMatch(/<VRouteHeader[\s\S]*?<VStatusStrip[\s\S]*?<\/VRouteHeader>/);
    expect(styles.configHeader).toContain("[&>[data-vui=route-header]]:!border-0");
  });

  it("keeps one settings page h1 including the compact model settings title", () => {
    expect(placeholderPanelSource).toContain("VRouteHeader");
    expect(placeholderPanelSource).not.toContain("<VPanelHeader");
    expect(routeSource).toContain("<ConfigSettingsSidebar");
    expect(routeSource).toContain("VSettingsFormPage");
    expect(routeSourceRaw).toContain('title={modelConnectionOnly ? modelConnectionTitle : isSectionVisible("models") ? MODEL_SETTINGS_COPY[');
    expect(CONFIG_COPY.zh.categoriesTitle).toBe("功能分类");
    expect(CONFIG_COPY.en.categoriesTitle).toBe("Categories");
    expect(routeSourceRaw).toContain('].title : showingSettingsIndex ? copy.categoriesTitle : activePage?.title ?? copy.pageTitle}');
    expect(routeSource).toContain("<ConfigSettingsIndex");
    expect(routeSource).not.toContain("返回设置列表");
    expect(routeSource).toContain('onShowAll={showingSettingsIndex ? undefined : () => showSettingsIndex()}');
    // The retired floating-window toggle no longer mounts in the config route.
    expect(routeSource).not.toContain("ConfigDesktopPetSettings");
    expect(routeSource).toContain('pageId: "personal-assistant", sectionId: "pet"');
    expect(routeSource).not.toContain('toolbar={isSectionVisible("models") ? undefined');
  });

  it("routes Config controls through VUI primitives", () => {
    expect(routeSource).toContain('from "../components/vui"');
    expect(routeSource).toContain("VSettingsFormPage");
    expect(routeSource).toContain("VStatusStrip");
    expect(routeSource).toContain("VStringSelect");
    expect(configSources).toContain("<VButton");
    expect(configSources).toContain("<VSurface");
    expect(configSources).toContain("<VSection");
    expect(configSources).not.toContain("<VNativeInput");
    expect(configSources).not.toContain("<VNativeSelect");
    expect(configSources).not.toContain("<VNativeTextarea");
    expect(configSources).not.toContain("<VNativeButton");
    // File upload slots go through VInput type=file (hidden by label chrome CSS).
    expect(routeSource).toContain('<VInput');
    expect(routeSource).toContain('type="file"');
    expect(routeSource).not.toMatch(/<input\b/);
    expect(configSources).not.toMatch(/<button\b/);
    expect(configSources).not.toMatch(/<select\b/);
    expect(configSources).not.toMatch(/<textarea\b/);
  });

  it("routes destructive confirms through VConfirmDialog request state instead of window.confirm", () => {
    // Wave 4 item 2: settings-domain confirms are VConfirmDialog (Radix) requests.
    expect(routeSource).toContain("<VConfirmDialog");
    expect(routeSource).toContain("deleteProviderRequest");
    expect(routeSource).toContain("handleConfirmDeleteProvider");
    expect(routeSource).toContain("handleCancelDeleteProvider");
    expect(routeSource).toContain("migrationApplyRequest");
    expect(routeSource).toContain("handleConfirmApplyMigration");
    expect(routeSource).toContain("handleCancelApplyMigration");
    // No blocking window.confirm anywhere in the route shell, the extracted
    // route modules, or the model panels (wave-4 item 2 + dead-code cleanup).
    expect(routeSource).not.toContain("window.confirm");
    expect(routeSourceRaw).not.toContain("window.confirm");
    expect(providerPanelSource).not.toContain("window.confirm");
    expect(wizardSource).not.toContain("window.confirm");
    expect(quickSetupSource).not.toContain("window.confirm");
    expect(migrationPanelSource).not.toContain("window.confirm");
  });

  it("surfaces section save failures inline inside the failing section", () => {
    // Wave 4 item 4: section-scoped save errors render inside the section,
    // the global notice strip stays reserved for global operations.
    expect(routeSource).toContain("sectionSaveErrors");
    expect(routeSource).toContain("setSectionSaveError(path, readableErrorMessage(error))");
    expect(routeSource).toContain('saveError={sectionSaveErrors[section.path] ?? ""}');
    expect(routeSource).toContain("data-section-save-error");
    expect(routeSource).toContain("<VErrorSummary");
    expect(routeSource).toContain('role="alert"');
  });
});
