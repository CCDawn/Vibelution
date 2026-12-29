import "../design/route-css/config.tailwind.css";
import "./ConfigSettingsWorkbench.css";
import { LauncherAssistantBinding } from "./desktopPet/LauncherAssistantBinding";
import { ConfigSettingsIndex } from "./ConfigSettingsIndex";
import { ConfigShortcutsPanel } from "./ConfigShortcutsPanel";
import { ConfigDecisionModelsPanel, readDecisionModelMap } from "./ConfigDecisionModelsPanel";
import { ConfigAppearancePreferences } from "./ConfigAppearancePreferences";
import { foldModelEditorDrafts, modelEditorDraftCount, modelEditorDraftsAreValid, type ModelEditorDrafts } from "./config/modelEditorDrafts";
import { MODEL_SETTINGS_COPY } from "./config/modelSettingsCopy";

import { useQueryClient, type QueryKey } from "@tanstack/react-query";
import {
  ChevronRight,
  Image as ImageIcon,
  MoreHorizontal,
  Pencil,
  Plus,
  RefreshCw,
  RotateCcw,
  Save,
  Upload,
  X,
} from "lucide-react";
import {
  Fragment,
  lazy,
  Suspense,
  type CSSProperties,
  type ReactNode,
  useCallback,
  useEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
} from "react";
import { type BlockerFunction, useBlocker, useLocation, useNavigate, useSearchParams } from "react-router-dom";

import {
  hasAssistantHostRestartBridge,
  openConfigEnvironment,
  restartAssistantHost,
  updateConfigLanguage,
  uploadConfigAvatarImage,
  uploadConfigThemeBackgroundImage,
} from "../api/config";
import { readRestartWork } from "./LauncherRestartDialog";
import { queryKeys } from "../api/queryKeys";
import {
  ConfigEditorSection,
  ConfigDraftMeta,
  ConfigMigrationPreview,
  ConfigWorkspace,
} from "../api/types";
import {
  asRecord,
  clonePublicConfig,
  buildConfigApplyPayload,
  configInvalidationDomainsForApply,
  deriveConfigEditorSyncState,
  getString,
  hasPendingSecretChanges,
  pickEditableConfigView,
  resolveConfigSectionUiStateOnSelect,
  shouldBlockConfigLeave,
  setValueAtConfigPath,
  type PublicConfigShape,
} from "./configRouteLogic";
import {
  configSectionExpandedByDefault,
  configSectionFieldCopy,
  configSectionPresentation,
  configSectionTierCounts,
  isCommonConfigSectionEntry,
} from "./configSectionPresentation";
import {
  VButton,
  VActionGroup,
  VCheckbox,
  VChip,
  VConfirmDialog,
  VDialog,
  VInput,
  VPanelHeader,
  VRouteLinkButton,
  VSection,
  VSettingsFormPage,
  VSettingsGroupCard,
  VSettingsRow,
  VSplitWorkspace,
  VStatusChip,
  VStatusStrip,
  VStringSelect,
  VStateSurface,
  VSurface,
  VTextarea,
  VTabs,
  useVToast,
} from "../components/vui";
import { WORKBENCH_LAYOUT_IDS } from "../components/layout/workbenchLayoutIds";
import { safeAgentCenterReturnToPath } from "./agentCenterRoutes";
import { publishConfigDraftPresence } from "./configDraftPresence";
import { persistConfigChanges, rebaseConfigDraft, type ConfigValueChange } from "./config/configImmediateSave";
import {
  markProviderOnboardingSeen,
  shouldAutoOpenProviderOnboarding,
} from "./config/onboardingGate";
import { useConfigHealthDiagnosticsQuery, useConfigWorkspaceQueries } from "./config/useConfigWorkspaceQueries";
import {
  buildConfigApplyRequestPayload,
  isConfigBaselineStaleErrorMessage,
  isUiLanguageFieldPath,
  shouldImmediateApplyConfigPath,
  shouldImmediateApplyFieldKind,
  UI_LANGUAGE_FIELD_PATH,
  type ConfigApplyDraftOverride,
  type ImmediateFieldStatus,
} from "./config/configApplyModel";
import {
  collectPendingDraftLeaves,
  configValuesEqual,
  deriveNumberStep,
  fieldEditorDisplayText,
  isToolNameListPath,
  numberBounds,
  resolveDraftSubtreeForSave,
  stepNumberValue,
  validateJsonText,
  validateListText,
  validateNumberText,
  type JsonParseIssue,
  type ListIssue,
  type NumberIssue,
} from "./config/configFieldEditorsModel";
import { useConfigProviderDraftActions } from "./config/useConfigProviderDraftActions";
import { useConfigProviderQuickSetupActions } from "./config/useConfigProviderQuickSetupActions";
import {
  hasUnsavedExistingProviderDraft,
  hasUnsavedProviderCredentialDraft,
  hasUnsavedProviderRouteEdit,
  hasUnsavedProviderSetup,
  type ProviderContextWindowDraft,
} from "./config/providerSetupLeaveGuard";
import { useChatGPTSubscriptionModelSetup } from "./config/useChatGPTSubscriptionModelSetup";
import { useConfigMigrationActions } from "./config/useConfigMigrationActions";
import { ConfigOverviewPanel } from "./ConfigOverviewPanel";
import {
  type ConfigProviderRegistryTab,
  type ProviderActionFeedback,
} from "./ConfigProviderRegistryPanel";
import {
  buildConfigSettingsGroups,
  configSettingsPageDescription,
  ConfigSettingsSidebar,
  DEFAULT_CONFIG_SETTINGS_GROUP_ID,
  resolveConfigSettingsSelection,
  type ConfigSettingsGroupCopy,
  type ConfigSettingsGroupId,
} from "./ConfigSettingsNavigation";
import {
  buildConfigSettingsNavigationSearch,
  buildConfigSettingsSearchIndex,
  resolveConfigSettingsFocus,
} from "./configSettingsSearch";
import {
  consumeSettingsFocusIntent,
  onSettingsContentReady,
  readLastSettingsLocation,
  resolveSettingsEntry,
  subscribeSettingsFocus,
  writeLastSettingsLocation,
  type SettingsFocusTarget,
} from "../app/settingsNavigation";
import { ConfigWorkspacePlaceholderPanel } from "./ConfigWorkspacePlaceholderPanel";

/** Heavy settings sections — keep off Config shell first paint (R2). */
const ConfigDraftPanel = lazy(() =>
  import("./ConfigDraftPanel").then((m) => ({ default: m.ConfigDraftPanel })),
);
const ConfigDiagnosisPanel = lazy(() => import("./ConfigDiagnosisPanel"));
const ConfigFeatureDecisionPanel = lazy(() =>
  import("./ConfigFeatureDecisionPanel").then((m) => ({ default: m.ConfigFeatureDecisionPanel })),
);
const ConfigHealthDiagnosticsPanel = lazy(() =>
  import("./ConfigHealthDiagnosticsPanel").then((m) => ({ default: m.ConfigHealthDiagnosticsPanel })),
);
const ConfigModelMigrationPanel = lazy(() =>
  import("./ConfigModelMigrationPanel").then((m) => ({ default: m.ConfigModelMigrationPanel })),
);
const ConfigQuickSetupPanel = lazy(() =>
  import("./ConfigQuickSetupPanel").then((m) => ({ default: m.ConfigQuickSetupPanel })),
);
const ConfigProviderRegistryPanel = lazy(() =>
  import("./ConfigProviderRegistryPanel").then((m) => ({ default: m.ConfigProviderRegistryPanel })),
);
const ConfigProviderWizard = lazy(() =>
  import("./ConfigProviderWizard").then((m) => ({ default: m.ConfigProviderWizard })),
);
const ConfigRuntimePanel = lazy(() =>
  import("./ConfigRuntimePanel").then((m) => ({ default: m.ConfigRuntimePanel })),
);
import {
  buildProviderWizardDraft,
  canonicalProviderRoute,
  deriveProviderRegistryRows,
  initialProviderQuickSetupState,
  initialProviderWizardState,
  isReadyProviderAsset,
  providerQuickSetupReducer,
  providerRouteSelection,
  providerWizardReducer,
  type ProviderWizardState,
} from "./configProviderLogic";
import { assistantHostUnsupported } from "../api/assistantPlatform";
import styles from "./ConfigRoute.styles";

const CONFIG_SETTINGS_LAYOUT_ID = WORKBENCH_LAYOUT_IDS.configSettings;
/** Minimum hold time for successful immediate-save feedback. */
const IMMEDIATE_APPLIED_BADGE_HOLD_MS = 4000;

import {
  type ProviderRouteImpact,
  type ProviderRoutePreview,
} from "./config/useConfigProviderDraftActions";
import { CONFIG_COPY, formatConfigCopy, resolvedRouteSelectOptions, type ConfigCopy, type ConfigLanguage } from "./config/configCopy";
import {
  type AvatarImageUploadResponse,
  ConfigSectionEditor,
} from "./config/ConfigSectionEditor";
import {
  defaultSectionUiState,
  emptyDraftMeta,
  fileToBase64,
  formatJson,
  getConfigValueAtPath,
  getDraftLanguage,
  providerDiscoveryFailureDetail,
  providerDiscoveryFailureMessage,
  readableErrorMessage,
  type ConfigSectionUiState,
} from "./config/configEditorModel";
import { useConfigProviderModelDomain } from "./config/useConfigProviderModelDomain";
import { useConfigApi } from "./config/configTransport";
type NoticeTone = "neutral" | "success" | "error";

function AssistantModelConnectionGuide({
  copy,
  providerReady,
  saveConfirmed,
  hasLocalChanges,
  needsReload,
  restartConfirmed,
  restarting,
  busy,
  bridgeAvailable,
  providerSetupOpen,
  bindingConfirmed,
  onStartProviderSetup,
  onRestart,
  binding,
}: {
  copy: ConfigCopy;
  providerReady: boolean;
  saveConfirmed: boolean;
  hasLocalChanges: boolean;
  needsReload: boolean;
  restartConfirmed: boolean;
  restarting: boolean;
  busy: boolean;
  bridgeAvailable: boolean;
  providerSetupOpen: boolean;
  bindingConfirmed: boolean;
  onStartProviderSetup: () => void;
  onRestart: () => void;
  binding: ReactNode;
}) {
  const stepOneDone = providerReady;
  const stepTwoDone = stepOneDone && !hasLocalChanges && (saveConfirmed || !needsReload);
  // A fresh existing setup is already loaded; only a saved change needs
  // the explicit restart before the binding can be presented as complete.
  const stepThreeDone = stepTwoDone && !needsReload && (!saveConfirmed || restartConfirmed);
  const stepFourDone = stepThreeDone && bindingConfirmed;
  const activeStep = !stepOneDone ? 1 : !stepTwoDone ? 2 : !stepThreeDone ? 3 : !stepFourDone ? 4 : 0;
  const title = activeStep === 0 ? copy.assistantGuideReady
    : activeStep === 1 ? copy.assistantGuideConnect
    : activeStep === 2 ? copy.assistantGuideSave
    : activeStep === 3 ? copy.assistantGuideApply
    : copy.assistantGuideBind;
  return <VSurface as="section" className={styles.setupGuide} padding="none"
    data-launcher-assistant-setup-guide data-launcher-assistant-setup-step={activeStep}
    aria-labelledby="launcher-assistant-setup-guide-title">
    <div className={styles.setupGuideHeader}>
      <h2 id="launcher-assistant-setup-guide-title" className={styles.setupGuideTitle}>{title}</h2>
      {activeStep > 0 ? <span className={styles.setupGuideSummary} role="status">
        {formatConfigCopy(copy.assistantGuideStepProgress, { current: activeStep })}
      </span> : null}
    </div>
    {activeStep === 1 ? <div className={styles.setupStepDetail} data-launcher-assistant-setup-detail="1">
      {providerSetupOpen ? <span role="status">{copy.assistantGuideWizardOpen}</span> : <>
        <span>{copy.assistantGuideEnableOrAdd}</span>
        <VButton variant="primary" isDisabled={busy} onPress={onStartProviderSetup}>
          {copy.assistantGuideStartSetup}
        </VButton>
      </>}
    </div> : null}
    {activeStep === 2 ? <p className={styles.setupStepDetail} data-launcher-assistant-setup-detail="2">
      {copy.assistantGuideSaveInstruction}
    </p> : null}
    {activeStep === 3 ? <div className={styles.setupStepDetail} data-launcher-assistant-setup-detail="3">
      <span>{copy.assistantGuideRestartInterrupts}</span>
      {bridgeAvailable ? <VButton variant="primary" isDisabled={busy || restarting} isPending={restarting}
        title={copy.restartAssistantHint} onPress={onRestart}>{copy.restartAssistant}</VButton> : null}
    </div> : null}
    {stepThreeDone ? <div className={styles.setupStepDetail} data-launcher-assistant-setup-detail="4"
      data-launcher-assistant-setup-complete={stepFourDone ? "true" : undefined}>
      {bridgeAvailable ? binding : copy.assistantGuideChooseInDesktop}
      {stepFourDone ? <VRouteLinkButton to="/launcher/assistant" variant="primary">
        {copy.assistantGuideReturnToChat}
      </VRouteLinkButton> : null}
    </div> : null}
  </VSurface>;
}


export function ConfigRoute({ modelConnectionOnly = false, workspaceQueryKey = queryKeys.configWorkspace() }: {
  modelConnectionOnly?: boolean;
  workspaceQueryKey?: QueryKey;
} = {}) {
  const configApi = useConfigApi();
  const { toast } = useVToast();
  const navigate = useNavigate();
  const fromAssistant = useLocation().state?.returnToAssistant === true;
  const queryClient = useQueryClient();
  const [searchParams] = useSearchParams();
  const contentViewportRef = useRef<HTMLDivElement | null>(null);
  const lastRequestedSelectionRef = useRef("");
  const lastFocusedSelectionRef = useRef("");
  const pendingFocusSectionRef = useRef("");
  const providerDraftRequestRef = useRef<{
    publicConfig: PublicConfigShape;
    draftMeta: ConfigDraftMeta;
    baseHash: string;
    modelCatalog: ConfigWorkspace["modelCatalog"];
  } | null>(null);
  const { workspaceQuery } = useConfigWorkspaceQueries(workspaceQueryKey);

  const [draftConfig, setDraftConfig] = useState<PublicConfigShape | null>(null);
  const [baseConfig, setBaseConfig] = useState<PublicConfigShape | null>(null);
  const [draftMeta, setDraftMeta] = useState<ConfigDraftMeta>(emptyDraftMeta());
  const [baseHash, setBaseHash] = useState("");
  const [activeWorkspace, setActiveWorkspace] = useState<ConfigWorkspace | null>(null);
  const [jsonText, setJsonText] = useState("{}");
  const [notice, setNotice] = useState<{ tone: NoticeTone; text: string }>({ tone: "neutral", text: "" });
  const [configBusyAction, setBusyAction] = useState("");
  const [subscriptionSetupBusy, setSubscriptionSetupBusy] = useState(false);
  // Desktop-only bridge probe (stable for the page lifetime): the assistant
  // restart verbs only exist in the Launcher shell.
  const [assistantBridgeAvailable] = useState(() => hasAssistantHostRestartBridge());
  const [assistantRestarting, setAssistantRestarting] = useState(false);
  const [restartConfirmOpen, setRestartConfirmOpen] = useState(false);
  const manualRestartPendingRef = useRef(false);
  const restartCheck = useRef(0);
  const [assistantWork, setAssistantWork] = useState<number | null | "checking">(null);
  useEffect(() => () => { restartCheck.current++; }, []);
  const [assistantNeedsReload, setAssistantNeedsReload] = useState(false);
  const [assistantSaveConfirmed, setAssistantSaveConfirmed] = useState(false);
  const [assistantRestartConfirmed, setAssistantRestartConfirmed] = useState(false);
  const [assistantBindingConfirmed, setAssistantBindingConfirmed] = useState(false);
  const [providerConnecting, setProviderConnecting] = useState(false);
  const [discardDraftOpen, setDiscardDraftOpen] = useState(false);
  const [hasQuickModelInput, setHasQuickModelInput] = useState(false);
  const [closeSetupRequested, setCloseSetupRequested] = useState(false);
  const [providerLeaveDiscarding, setProviderLeaveDiscarding] = useState(false);
  const [contextWindowDraft, setContextWindowDraft] = useState<ProviderContextWindowDraft | null>(null);
  const [pendingProviderDraftAction, setPendingProviderDraftAction] = useState<{ run: () => void } | null>(null);
  const providerDraftGuardBypassRef = useRef(false);
  const [providerShowMore, setProviderShowMore] = useState(false);
  const [providerQuickSetupState, dispatchProviderQuickSetup] = useReducer(
    providerQuickSetupReducer,
    undefined,
    initialProviderQuickSetupState,
  );
  const [providerQuickCredential, setProviderQuickCredential] = useState("");
  const [migrationPreview, setMigrationPreview] = useState<ConfigMigrationPreview | null>(null);
  const [activeGroupId, setActiveGroupId] = useState(() => searchParams.get("section") ?? "");
  const [activePageId, setActivePageId] = useState("");
  // 导航意图（settingsNavigation）：搜索选中/命令面板跳转的落地目标；
  // 等待分区内容 ready（onContentReady / 依赖变化）后一次性消费。
  const [pendingIntentFocus, setPendingIntentFocus] = useState<{ sectionId: string; fieldId: string } | null>(null);
  // 字段深链的瞬态高亮（~2s 后摘除）。
  const [fieldHighlight, setFieldHighlight] = useState<{ path: string } | null>(null);
  const fieldHighlightTimerRef = useRef(0);
  // 分区内容 ready 脉冲：ConfigSectionEditor 经意图模块广播，触发落地重放。
  const [settingsReadyToken, setSettingsReadyToken] = useState(0);
  // 「上次停留分区」恢复每次挂载只尝试一次。
  const lastLocationRestoreAttemptedRef = useRef(false);
  const [sectionUiState, setSectionUiState] = useState<Record<string, ConfigSectionUiState>>({});
  const [modelEditorDrafts, setModelEditorDrafts] = useState<ModelEditorDrafts>({});
  const [modelSettingsView, setModelSettingsView] = useState("services");
  const [hasPendingDecisionInput, setHasPendingDecisionInput] = useState(false);
  const [decisionEditorGeneration, setDecisionEditorGeneration] = useState(0);
  // 即时类字段（boolean/select）的行徽标生命周期：waiting → applied|failed。
  const [immediateFieldStatus, setImmediateFieldStatus] = useState<Record<string, ImmediateFieldStatus>>({});
  const immediateStatusTimersRef = useRef<Record<string, number>>({});
  const immediateSaveLockRef = useRef(false);
  const immediateDesiredValuesRef = useRef<Record<string, unknown>>({});
  // 分区保存失败的行内错误（wave 4）：按分区 path 记录，落在该分区内，
  // 不再占用全局 notice strip（那里保留给 apply/上传等真正全局的操作）。
  const [sectionSaveErrors, setSectionSaveErrors] = useState<Record<string, string>>({});
  // Atomic edit baseline: only rewritten on full workspace load/apply, never on draft pin/key/route ops.
  // Keeps baseConfig + baseHash paired so apply after pin does not 409 with "配置基线已过期".
  const editBaselineRef = useRef<{ baseConfig: PublicConfigShape | null; baseHash: string }>({
    baseConfig: null,
    baseHash: "",
  });

  function syncWorkspace(workspace: ConfigWorkspace, tone: NoticeTone = "neutral", options: { resetBase?: boolean } = {}) {
    const resetBase = options.resetBase !== false;
    if (resetBase) {
      const nextBaseConfig = clonePublicConfig(workspace.publicConfig);
      const nextBaseHash = String(workspace.baseHash || workspace.hash || "").trim();
      editBaselineRef.current = { baseConfig: nextBaseConfig, baseHash: nextBaseHash };
      setBaseConfig(nextBaseConfig);
      setBaseHash(nextBaseHash);
    }
    const baselineHash = editBaselineRef.current.baseHash || String(workspace.baseHash || "").trim();
    providerDraftRequestRef.current = {
      publicConfig: workspace.publicConfig,
      draftMeta: workspace.draftMeta,
      // Draft mutations must keep sending the frozen external baseline hash, not the draft hash.
      baseHash: baselineHash,
      modelCatalog: workspace.modelCatalog,
    };
    setActiveWorkspace(clonePublicConfig(workspace));
    setDraftConfig(clonePublicConfig(workspace.publicConfig));
    setDraftMeta(clonePublicConfig(workspace.draftMeta));
    setJsonText(formatJson(pickEditableConfigView(workspace.publicConfig, workspace.editorSections)));
    setNotice({ tone, text: workspace.message || "" });
  }

  useEffect(() => {
    // Background query refreshes must not replace an open editing session.
    // Explicit reload and successful apply still call syncWorkspace directly.
    if (workspaceQuery.data && !editBaselineRef.current.baseConfig && (!modelConnectionOnly || (!workspaceQuery.isFetching && !workspaceQuery.isError))) {
      syncWorkspace(workspaceQuery.data);
    }
  }, [modelConnectionOnly, workspaceQuery.data, workspaceQuery.isError, workspaceQuery.isFetching]);

  const workspace = activeWorkspace ?? workspaceQuery.data;
  const currentLanguage = getDraftLanguage(draftConfig, workspace?.language === "en" ? "en" : "zh");
  const copy = CONFIG_COPY[currentLanguage];
  const busyAction = configBusyAction || (subscriptionSetupBusy
    ? copy.addingChatGPTModels
    : "");
  const modelConnectionTitle = copy.connectionTitle;
  const unsupportedHost = assistantHostUnsupported();
  const modelConnectionSavedNotice = unsupportedHost ? copy.providerSettingsSaved : copy.connectionSavedNotice;
  const requestedSectionId = String(searchParams.get("section") || "").trim();
  const requestedPageId = String(searchParams.get("page") || "").trim();
  const requestedFocusSectionId = String(searchParams.get("focus") || "").trim();
  const requestedFocusFieldId = String(searchParams.get("field") || "").trim();
  const showingSettingsIndex = !modelConnectionOnly && !requestedSectionId && !requestedPageId && !requestedFocusSectionId;
  const returnToPath = safeAgentCenterReturnToPath(searchParams.get("returnTo"));
  const returnToLabel = searchParams.get("returnLabel") === "agents" ? copy.returnToAgents : copy.returnToSource;
  const formattedDraft = useMemo(
    () => formatJson(pickEditableConfigView(draftConfig ?? {}, workspace?.editorSections ?? [])),
    [draftConfig, workspace?.editorSections],
  );
  const hasUnsavedConfigChanges = Boolean(baseConfig && draftConfig && !configValuesEqual(baseConfig, draftConfig));
  // First-run onboarding: auto-open the provider quick-setup panel once per
  // browser session while no model credential is configured (skippable, and
  // the settings entry stays available via "添加供应商").
  useEffect(() => {
    if (modelConnectionOnly || !workspace?.modelOptions) {
      return;
    }
    if (shouldAutoOpenProviderOnboarding(workspace.modelOptions)) {
      markProviderOnboardingSeen();
      setProviderConnecting(true);
    }
  }, [modelConnectionOnly, workspace]);
  const workspaceSections = workspace?.sections ?? [];
  const editorSections = workspace?.editorSections ?? [];
  const editorMeta = workspace?.editorMeta ?? {};
  const groupCopy = useMemo<ConfigSettingsGroupCopy>(() => ({
    "overview-apply": { title: copy.groupOverviewSaveTitle, summary: copy.groupOverviewSaveSummary },
    "workbench-interface": { title: copy.groupWorkbenchTitle, summary: copy.groupWorkbenchSummary },
    "avatar-pet": { title: copy.groupAvatarPetTitle, summary: copy.groupAvatarPetSummary },
    "models-profiles": { title: copy.groupModelingTitle, summary: copy.groupModelingSummary },
    "runtime-context": { title: copy.groupRuntimeContextTitle, summary: copy.groupRuntimeContextSummary },
    "tooling-diagnostics": { title: copy.groupToolingTitle, summary: copy.groupToolingSummary },
  }), [copy]);
  const settingsGroups = useMemo(
    () => modelConnectionOnly ? [] : buildConfigSettingsGroups(workspaceSections, groupCopy, currentLanguage),
    [currentLanguage, groupCopy, modelConnectionOnly, workspaceSections],
  );
  const settingsSearchDocuments = useMemo(
    () => modelConnectionOnly ? [] : [...buildConfigSettingsSearchIndex({
      groups: settingsGroups,
      editorSections: workspace?.editorSections ?? [],
      editorMeta: workspace?.editorMeta ?? {},
      configValues: draftConfig,
      language: currentLanguage,
    }), {
      groupId: "avatar-pet" as const, pageId: "personal-assistant", sectionId: "pet",
      title: copy.searchPetTitle,
      detail: copy.searchPetDetail,
      haystack: copy.searchPetHaystack,
      titleHaystack: copy.searchPetTitleHaystack,
      valueHaystack: "",
    }],
    [currentLanguage, draftConfig, modelConnectionOnly, settingsGroups, workspace?.editorMeta, workspace?.editorSections],
  );
  const { group: activeGroup, page: activePage } = useMemo(
    () => resolveConfigSettingsSelection(settingsGroups, activeGroupId, activePageId, requestedFocusSectionId),
    [activeGroupId, activePageId, requestedFocusSectionId, settingsGroups],
  );
  const editorSectionById = new Map(editorSections.map((section) => [section.id, section]));
  const activeEditorSections = (activePage?.memberSectionIds ?? [])
    .filter((sectionId) => !requestedFocusSectionId || sectionId === requestedFocusSectionId)
    .map((sectionId) => editorSectionById.get(sectionId))
    .filter((section): section is ConfigEditorSection => Boolean(section) && section?.id !== "agent");
  const providerPresetOptions = workspace?.providerPresetOptions ?? [];
  const providerRows = useMemo(
    () => deriveProviderRegistryRows(
      workspace?.providerOptions ?? [],
      workspace?.modelCatalog ?? { schemaVersion: 2, providerCount: 0, modelCount: 0, providers: {} },
      // Prefer live draft so pin upgrades show immediately even if discovery catalog still says "observed".
      draftConfig ?? workspace?.publicConfig,
    ),
    [draftConfig, workspace?.modelCatalog, workspace?.providerOptions, workspace?.publicConfig],
  );
  const assistantProviderReady = providerRows.some((row) =>
    row.enabled && isReadyProviderAsset(row) && row.models.some((model) => model.availability === "pinned"));

  useEffect(() => {
    if (!settingsGroups.length) {
      setActiveGroupId("");
      setActivePageId("");
      return;
    }
    const requestedSelectionKey = `${requestedSectionId}:${requestedPageId}:${requestedFocusSectionId}`;
    if (requestedSelectionKey !== lastRequestedSelectionRef.current) {
      lastRequestedSelectionRef.current = requestedSelectionKey;
      const { group: requestedGroup, page: requestedPage } = resolveConfigSettingsSelection(
        settingsGroups, requestedSectionId, requestedPageId, requestedFocusSectionId,
      );
      setActiveGroupId(requestedGroup?.id ?? "");
      setActivePageId(requestedPage?.id ?? "");
      const focusPage = requestedPage;
      if (requestedFocusSectionId && focusPage?.memberSectionIds.includes(requestedFocusSectionId)) {
        setSectionUiState((current) => ({
          ...current,
          [requestedFocusSectionId]: requestedFocusFieldId
            ? prepareSectionUiStateForFocus(current[requestedFocusSectionId], requestedFocusSectionId, requestedFocusFieldId)
            : resolveConfigSectionUiStateOnSelect(
              current[requestedFocusSectionId],
              defaultSectionUiState(requestedFocusSectionId),
            ),
        }));
        pendingFocusSectionRef.current = requestedFocusSectionId;
      } else {
        pendingFocusSectionRef.current = "";
      }
      return;
    }
    const currentGroup = settingsGroups.find((group) => group.id === activeGroupId)
      ?? settingsGroups.find((group) => group.id === DEFAULT_CONFIG_SETTINGS_GROUP_ID)
      ?? settingsGroups[0];
    if (currentGroup.id !== activeGroupId) {
      setActiveGroupId(currentGroup.id);
    }
    if (!currentGroup.pages.some((page) => page.id === activePageId)) {
      setActivePageId(currentGroup.pages[0]?.id ?? "");
    }
  }, [activeGroupId, activePageId, requestedFocusSectionId, requestedPageId, requestedSectionId, settingsGroups]);

  const sectionMap = useMemo(() => {
    return new Map((workspace?.sections ?? []).map((section) => [section.id, section]));
  }, [workspace?.sections]);
  const saveButtonLabel = busyAction === copy.applying ? copy.applying : copy.saveConfig;
  const editorSyncState = deriveConfigEditorSyncState({
    editorText: jsonText,
    formattedConfigText: formattedDraft,
    configLoaded: Boolean(draftConfig),
    hasUnsavedConfigChanges,
    hasPendingSecretChanges: hasPendingSecretChanges(draftMeta),
    busy: Boolean(busyAction),
  });
  const {
    hasEditorChanges,
    hasPendingApply,
    structuredActionsDisabled,
    canSaveConfig,
    canCheckCurrentChanges,
    canRestoreEditorText,
  } = editorSyncState;

  // Provider/model domain (models page state machine) — see hook header.
  const {
    selectedProviderId,
    selectedProviderTab,
    providerWizardState,
    routePreview,
    routeEditProviderId,
    routeEditProvider,
    providerCredentialEditId,
    providerCredentialValue,
    providerActionError,
    providerActionFeedback,
    credentialProvider,
    liveReferenceCountByModelRef,
    setSelectedProviderId,
    setSelectedProviderTab,
    setProviderCredentialEditId,
    setProviderCredentialValue,
    setRouteEditProviderId,
    setRouteEditProvider,
    setRoutePreview,
    setProviderActionError,
    setProviderActionFeedback,
    dispatchProviderWizard,
    persistImmediateDraft,
    handleTestProviderModel,
    handleCheckModelImageCapabilities,
  } = useConfigProviderModelDomain({
    workspaceQuery,
    providerRows,
    draftMeta,
    baseHash,
    structuredActionsDisabled,
    setBusyAction,
    setNotice,
    markError,
    requireDraft,
    syncWorkspace,
    readableErrorMessage,
    handleApply,
    providerDraftRequestRef,
    copy,
  });
  // 全局待保存计数口径：各分区编辑态草稿里「草稿值≠当前分区值」的叶子字段数。
  // 原始文本 kinds（json/number/string_list）先按 schema 解析再比较，"16000" 与
  // 16000 不会误报；解析失败的叶子计入且 valid=false（阻塞全局保存）。即时类
  // 字段（boolean/select，见 configApplyModel.shouldImmediateApplyFieldKind）
  // 永不滞留草稿，不计入。
  const pendingConfigDraftItems = useMemo(() => {
    const items: Array<{ path: string; sectionId: string; valid: boolean }> = [];
    if (!draftConfig) {
      return items;
    }
    const metaAt = (path: string) => editorMeta[path];
    for (const section of editorSections) {
      const sectionState = sectionUiState[section.id];
      if (!sectionState?.editing || sectionState.draftValue === undefined) {
        continue;
      }
      const sectionValue = getConfigValueAtPath(draftConfig, section.path);
      for (const leaf of collectPendingDraftLeaves({
        draft: sectionState.draftValue,
        committed: sectionValue,
        path: section.path,
        metaAt,
      })) {
        items.push({ ...leaf, sectionId: section.id });
      }
    }
    return items;
  }, [draftConfig, editorMeta, editorSections, sectionUiState]);
  const pendingModelEditorDraftCount = modelEditorDraftCount(modelEditorDrafts);
  const pendingConfigDraftCount = pendingConfigDraftItems.length + pendingModelEditorDraftCount + Number(hasPendingDecisionInput);
  const providerDraftGuardInput = {
    draftConfig,
    routeEditProviderId,
    routeEditProvider,
    credentialEditId: providerCredentialEditId,
    credentialValue: providerCredentialValue,
    contextWindowDraft,
  };
  const hasProviderRouteDraft = hasUnsavedProviderRouteEdit(providerDraftGuardInput);
  const hasProviderCredentialDraft = hasUnsavedProviderCredentialDraft(providerDraftGuardInput);
  const hasExistingProviderDraft = hasUnsavedExistingProviderDraft(providerDraftGuardInput);
  const hasLocalConfigChanges = hasPendingApply || hasEditorChanges || pendingConfigDraftCount > 0 || hasExistingProviderDraft;
  const hasInvalidConfigDraft = pendingConfigDraftItems.some((item) => !item.valid) || !modelEditorDraftsAreValid(modelEditorDrafts);
  const canApplyConfigWorkspace =
    !structuredActionsDisabled && !hasInvalidConfigDraft && !hasPendingDecisionInput && (canSaveConfig || pendingConfigDraftCount > 0);
  // 跨页 presence 广播：保持原有口径，接入分区草稿待保存计数。
  const configDraftPresenceDirty =
    hasUnsavedConfigChanges || hasPendingSecretChanges(draftMeta) || pendingConfigDraftCount > 0 || hasExistingProviderDraft;
  useEffect(() => {
    if (!modelConnectionOnly) publishConfigDraftPresence(configDraftPresenceDirty);
  }, [configDraftPresenceDirty, modelConnectionOnly]);
  const hasProviderSetupDraft = hasUnsavedProviderSetup({
    providerConnecting,
    quickSetup: providerQuickSetupState,
    hasCredentialInput: Boolean(providerQuickCredential),
    hasModelInput: hasQuickModelInput,
    providerShowMore,
    wizardState: providerWizardState,
  });
  const shouldBlockLeave = useCallback<BlockerFunction>(
    ({ currentLocation, nextLocation }) => {
      const pathChanged = currentLocation.pathname !== nextLocation.pathname;
      const locationChanged = pathChanged
        || currentLocation.search !== nextLocation.search
        || currentLocation.hash !== nextLocation.hash;
      if (hasExistingProviderDraft && locationChanged && !providerDraftGuardBypassRef.current) {
        return true;
      }
      if (hasProviderSetupDraft && pathChanged) {
        return true;
      }
      const busy = Boolean(busyAction) && pendingModelEditorDraftCount === 0 && !hasPendingDecisionInput;
      if (modelConnectionOnly) {
        return !busy && (hasPendingApply || pendingConfigDraftCount > 0) && pathChanged;
      }
      return shouldBlockConfigLeave({
        hasPendingApply,
        hasPendingSectionDrafts: pendingConfigDraftCount > 0,
        busy,
        currentPathname: currentLocation.pathname,
        nextPathname: nextLocation.pathname,
      });
    },
    [busyAction, hasExistingProviderDraft, hasPendingApply, hasProviderSetupDraft, pendingConfigDraftCount, pendingModelEditorDraftCount, hasPendingDecisionInput, modelConnectionOnly],
  );
  const leaveBlocker = useBlocker(shouldBlockLeave);
  const leaveGuardOpen = leaveBlocker.state === "blocked" || closeSetupRequested || pendingProviderDraftAction !== null;
  const providerSetupLeaveOpen = leaveGuardOpen && (hasProviderSetupDraft || hasExistingProviderDraft);
  const leaveGuardBusy = Boolean(busyAction) || providerLeaveDiscarding;
  const leaveGuardSaveLabel = busyAction === copy.leaveGuardSaving ? copy.leaveGuardSaving : copy.leaveGuardSave;
  const launcherConfig = asRecord(draftConfig?.launcher);
  const developerModeConfig = asRecord(launcherConfig.developer_mode);
  const developerModeReadonlyLabel = developerModeConfig.enabled ? copy.developerModeEnabled : copy.developerModeDisabled;

  function updateSectionUiState(sectionId: string, nextState: ConfigSectionUiState) {
    setSectionUiState((current) => ({ ...current, [sectionId]: nextState }));
  }

  function isSectionVisible(sectionId: string): boolean {
    if (modelConnectionOnly) return sectionId === "models";
    return !showingSettingsIndex && (!requestedFocusSectionId || requestedFocusSectionId === sectionId)
      && Boolean(activePage?.memberSectionIds.includes(sectionId));
  }
  const providerSetupVisible = isSectionVisible("models") && modelSettingsView === "services" && providerConnecting;

  function clearProviderRouteEditState() {
    setRouteEditProviderId("");
    setRouteEditProvider({});
    setRoutePreview(null);
    setProviderActionFeedback(null);
  }

  function clearProviderCredentialDraftState() {
    setProviderCredentialEditId("");
    setProviderCredentialValue("");
    setProviderActionFeedback(null);
  }

  function clearExistingProviderDraftState() {
    clearProviderRouteEditState();
    clearProviderCredentialDraftState();
    setContextWindowDraft(null);
  }

  /** Defer a lossy local transition until the user explicitly discards the temporary service edits. */
  function deferExistingProviderDraftAction(action: () => void): boolean {
    if (!hasExistingProviderDraft || providerDraftGuardBypassRef.current) return false;
    setPendingProviderDraftAction({ run: action });
    return true;
  }

  const healthDiagnosticsQuery = useConfigHealthDiagnosticsQuery(isSectionVisible("health-diagnostics"));

  function navigateSettingsSelection(groupId: ConfigSettingsGroupId, pageId: string, focusSectionId?: string, focusFieldId?: string) {
    if (deferExistingProviderDraftAction(() => navigateSettingsSelection(groupId, pageId, focusSectionId, focusFieldId))) return;
    pendingFocusSectionRef.current = focusSectionId ?? "";
    navigate({ search: buildConfigSettingsNavigationSearch(searchParams, groupId, pageId, focusSectionId, focusFieldId) });
  }

  /** 字段/分区聚焦前的分区 UI 预备：展开分区、高级层与目标路径的祖先嵌套层。 */
  function prepareSectionUiStateForFocus(
    current: ConfigSectionUiState | undefined,
    sectionId: string,
    fieldId: string,
  ): ConfigSectionUiState {
    const base = resolveConfigSectionUiStateOnSelect(current, defaultSectionUiState(sectionId));
    const ancestors: Record<string, boolean> = {};
    const tokens = fieldId.split(".").filter(Boolean);
    // 祖先对象键是分区路径下的绝对子路径（如 ui.workbench_theme）：跳过分区根本身与叶子本身。
    for (let index = 2; index < tokens.length; index += 1) {
      ancestors[tokens.slice(0, index).join(".")] = true;
    }
    return {
      ...base,
      expanded: true,
      advancedExpanded: true,
      expandedPaths: { ...base.expandedPaths, ...ancestors },
    };
  }

  /** 字段深链落地：滚动到目标行并挂 ~2s 瞬态高亮环。 */
  function triggerFieldHighlight(path: string) {
    window.clearTimeout(fieldHighlightTimerRef.current);
    setFieldHighlight({ path });
    fieldHighlightTimerRef.current = window.setTimeout(() => setFieldHighlight(null), 2000);
  }

  /** 一次性聚焦尝试：分区级滚到分区顶，字段级滚到目标 VSettingsRow 行。 */
  function tryFocusSettingsTarget(sectionId: string, fieldId: string): boolean {
    const section = document.getElementById(`config-${sectionId}`);
    if (!section) {
      return false;
    }
    if (fieldId) {
      const row = document.querySelector<HTMLElement>(`[data-testid="row-${fieldId}"]`);
      if (!row) {
        return false;
      }
      row.scrollIntoView({ behavior: "smooth", block: "center" });
      triggerFieldHighlight(fieldId);
      return true;
    }
    section.scrollIntoView({ behavior: "smooth", block: "start" });
    section.focus({ preventScroll: true });
    return true;
  }

  /**
   * 意图模块的统一落地入口（搜索选中/命令面板/跨页跳转共用）。
   * URL 只承载 section/page 导航状态；聚焦意图走意图模块（显式 URL 参数优先）。
   */
  function applySettingsFocusTarget(target: SettingsFocusTarget) {
    if (deferExistingProviderDraftAction(() => applySettingsFocusTarget(target))) return;
    const fieldId = (target.fieldId ?? "").trim();
    let sectionId = (target.sectionId ?? "").trim();
    if (!sectionId && fieldId) {
      // 字段目标缺分区时按编辑器分区归属推导。
      const owner = (workspace?.editorSections ?? []).find(
        (section) => fieldId === section.path || fieldId.startsWith(`${section.path}.`),
      );
      sectionId = owner?.id ?? "";
    }
    const { group, page } = resolveConfigSettingsSelection(
      settingsGroups, target.groupId ?? "", target.pageId ?? "", sectionId,
    );
    if (group) {
      setActiveGroupId(group.id);
      setActivePageId(page?.id ?? "");
    }
    if (sectionId) {
      setSectionUiState((current) => ({
        ...current,
        [sectionId]: fieldId
          ? prepareSectionUiStateForFocus(current[sectionId], sectionId, fieldId)
          : resolveConfigSectionUiStateOnSelect(current[sectionId], defaultSectionUiState(sectionId)),
      }));
      // 显式选择总是重新聚焦：清 dedup，允许同一目标重复落点。
      lastFocusedSelectionRef.current = "";
      setPendingIntentFocus({ sectionId, fieldId });
    }
    if (group) {
      navigate({ search: buildConfigSettingsNavigationSearch(searchParams, group.id, page?.id ?? "") });
    }
  }

  const applySettingsFocusTargetRef = useRef(applySettingsFocusTarget);
  applySettingsFocusTargetRef.current = applySettingsFocusTarget;

  // 已打开设置页的即时热切换：意图广播 → 落地（同时清掉暂存，避免下次挂载重复消费）。
  useEffect(
    () => modelConnectionOnly ? undefined : subscribeSettingsFocus((target) => {
        consumeSettingsFocusIntent();
        applySettingsFocusTargetRef.current(target);
      }),
    [modelConnectionOnly],
  );

  // 分区内容 ready 信号：落地执行器据此重放聚焦尝试。
  useEffect(
    () => modelConnectionOnly ? undefined : onSettingsContentReady(() => {
        setSettingsReadyToken((token) => token + 1);
      }),
    [modelConnectionOnly],
  );

  useEffect(() => () => window.clearTimeout(fieldHighlightTimerRef.current), []);

  // 落地执行器：意图/URL 聚焦目标等待内容 ready 后一次性滚动聚焦。
  // ready 来源：意图模块脉冲（分区编辑器挂载/展开变化）+ 本 effect 依赖变化
  // （工作区数据到达、页切换等）；DOM 仍缺失时挂 MutationObserver 事件驱动
  // 等待（懒分区/特殊面板），替代旧的 60 帧 rAF 轮询。
  useEffect(() => {
    if (modelConnectionOnly) return;
    const intentTarget = pendingIntentFocus;
    const focusSectionId = intentTarget?.sectionId || pendingFocusSectionRef.current || requestedFocusSectionId;
    const focusDecision = resolveConfigSettingsFocus(
      lastFocusedSelectionRef.current,
      activeGroupId,
      activePageId,
      focusSectionId,
    );
    if (!focusSectionId) {
      lastFocusedSelectionRef.current = focusDecision.nextKey;
      return;
    }
    if (!isSectionVisible(focusSectionId)) {
      // URL 跨页 focus 等待目标页可见是合法状态；URL pending 不残留（陈旧值遮蔽后续参数），
      // 意图 pending 留存等可见后落地。
      if (!intentTarget) {
        pendingFocusSectionRef.current = "";
      }
      return;
    }
    if (!focusDecision.shouldFocus) {
      if (intentTarget) {
        setPendingIntentFocus(null);
      } else {
        pendingFocusSectionRef.current = "";
      }
      return;
    }
    const fieldTarget = intentTarget
      ? (intentTarget.sectionId === focusSectionId ? intentTarget.fieldId : "")
      : (requestedFocusSectionId === focusSectionId ? requestedFocusFieldId : "");
    if (tryFocusSettingsTarget(focusSectionId, fieldTarget)) {
      lastFocusedSelectionRef.current = focusDecision.nextKey;
      pendingFocusSectionRef.current = "";
      if (intentTarget) {
        setPendingIntentFocus(null);
      }
      return;
    }
    if (intentTarget || pendingFocusSectionRef.current) {
      // 内容未 ready：挂 MutationObserver 等待目标节点出现（事件驱动，不轮询）。
      const viewport = contentViewportRef.current;
      if (!viewport || typeof MutationObserver === "undefined") {
        return;
      }
      const observer = new MutationObserver(() => {
        if (tryFocusSettingsTarget(focusSectionId, fieldTarget)) {
          observer.disconnect();
          lastFocusedSelectionRef.current = focusDecision.nextKey;
          pendingFocusSectionRef.current = "";
          setPendingIntentFocus(null);
        }
      });
      observer.observe(viewport, { childList: true, subtree: true });
      return () => observer.disconnect();
    }
  }, [
    modelConnectionOnly,
    pendingIntentFocus,
    settingsReadyToken,
    activeGroupId,
    activePageId,
    requestedFocusSectionId,
    activePage?.id,
    showingSettingsIndex,
    workspace,
    sectionUiState,
  ]);

  // 挂载入口裁决（每次挂载一次）：显式 URL > 意图 > 上次停留 > 默认。
  // 默认分支不做事 = 保持现状（首次进入落在全部设置总览）。
  useEffect(() => {
    if (lastLocationRestoreAttemptedRef.current || !settingsGroups.length) {
      return;
    }
    lastLocationRestoreAttemptedRef.current = true;
    if (requestedSectionId || requestedPageId || requestedFocusSectionId || requestedFocusFieldId) {
      // 显式 URL 入口：由既有 URL 流程处理，意图留存到下一次无参进入。
      return;
    }
    const entry = resolveSettingsEntry({
      urlGroupId: requestedSectionId,
      urlPageId: requestedPageId,
      urlSectionId: requestedFocusSectionId,
      urlFieldId: requestedFocusFieldId,
    });
    if (entry.source === "intent") {
      if (entry.groupId || entry.pageId || entry.sectionId || entry.fieldId) {
        applySettingsFocusTarget({
          groupId: entry.groupId,
          pageId: entry.pageId,
          sectionId: entry.sectionId,
          fieldId: entry.fieldId,
        });
      }
      return;
    }
    if (entry.source === "last" && entry.groupId) {
      const group = settingsGroups.find((candidate) => candidate.id === entry.groupId);
      if (!group) {
        return;
      }
      const page = group.pages.find((candidate) => candidate.id === entry.pageId) ?? group.pages[0];
      setActiveGroupId(group.id);
      setActivePageId(page?.id ?? "");
      navigate({ search: buildConfigSettingsNavigationSearch(searchParams, group.id, page?.id ?? "") }, { replace: true });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [settingsGroups, requestedSectionId, requestedPageId, requestedFocusSectionId, requestedFocusFieldId]);

  // 「上次停留分区」记忆：组/页确定后写入，下一次打开设置页默认停在该组。
  useEffect(() => {
    if (!activeGroupId || !activePageId) {
      return;
    }
    writeLastSettingsLocation({ groupId: activeGroupId, pageId: activePageId });
  }, [activeGroupId, activePageId]);

  function handleSelectGroup(groupId: ConfigSettingsGroupId) {
    const group = settingsGroups.find((candidate) => candidate.id === groupId);
    const pageId = group?.pages[0]?.id ?? "";
    handleNavigateSettings(groupId, pageId);
  }

  function showSettingsIndex(groupId?: ConfigSettingsGroupId) {
    if (deferExistingProviderDraftAction(() => showSettingsIndex(groupId))) return;
    const params = new URLSearchParams(searchParams);
    params.delete("page"); params.delete("focus"); params.delete("field");
    if (groupId) params.set("section", groupId);
    else params.delete("section");
    pendingFocusSectionRef.current = "";
    setPendingIntentFocus(null);
    navigate({ search: params.toString() });
  }

  function handleNavigateSettings(groupId: ConfigSettingsGroupId, pageId: string, sectionId?: string, fieldId?: string) {
    if (deferExistingProviderDraftAction(() => handleNavigateSettings(groupId, pageId, sectionId, fieldId))) return;
    setActiveGroupId(groupId);
    setActivePageId(pageId);
    contentViewportRef.current?.scrollTo({ top: 0, behavior: "smooth" });
    if (groupId === "avatar-pet" && sectionId === "pet") {
      navigateSettingsSelection(groupId, pageId, sectionId);
      return;
    }
    if (sectionId || fieldId) {
      // 搜索选中等显式落点：经意图模块统一落地（分区/字段聚焦 + 瞬态高亮）。
      applySettingsFocusTarget({ groupId, pageId, sectionId, fieldId });
      return;
    }
    navigateSettingsSelection(groupId, pageId);
  }

  function handleSelectPage(pageId: string) {
    if (deferExistingProviderDraftAction(() => handleSelectPage(pageId))) return;
    setActivePageId(pageId);
    const page = activeGroup?.pages.find((candidate) => candidate.id === pageId);
    for (const sectionId of page?.memberSectionIds ?? []) {
      updateSectionUiState(sectionId, resolveConfigSectionUiStateOnSelect(sectionUiState[sectionId], defaultSectionUiState(sectionId)));
    }
    if (activeGroup?.id) navigateSettingsSelection(activeGroup.id, pageId);
    contentViewportRef.current?.scrollTo({ top: 0, behavior: "smooth" });
  }

  function handleRepairProviderCredential(providerId: string) {
    if (!providerRows.some((row) => row.providerId === providerId)) return;
    const repair = () => {
      setActiveGroupId("models-profiles");
      setActivePageId("model-connection");
      setProviderConnecting(false);
      setProviderShowMore(false);
      setSelectedProviderId(providerId);
      setSelectedProviderTab("connection");
      setProviderCredentialEditId(providerId);
      navigateSettingsSelection("models-profiles", "model-connection", "models");
      setProviderCredentialValue("");
      setRouteEditProviderId("");
      setRouteEditProvider({});
      setRoutePreview(null);
      setProviderActionFeedback(null);
      contentViewportRef.current?.scrollTo({ top: 0, behavior: "smooth" });
    };
    if (deferExistingProviderDraftAction(repair)) return;
    repair();
  }

  function restoreEditorText() {
    setJsonText(formattedDraft);
    setNotice({ tone: "neutral", text: "" });
  }

  const sidebarApplyHint = hasEditorChanges ? copy.editorDirtyHint : hasPendingApply ? copy.saveSourceHint : copy.editorCleanHint;

  async function refreshSavedWorkspace(saved: ConfigWorkspace, nextConfig = saved.publicConfig) {
    if (modelConnectionOnly) {
      queryClient.setQueryData(workspaceQueryKey, saved);
      return;
    }
    const domains = configInvalidationDomainsForApply(nextConfig);
    const invalidations = [
      queryClient.invalidateQueries({ queryKey: queryKeys.configPublic() }),
      queryClient.invalidateQueries({ queryKey: queryKeys.configWorkspace() }),
      queryClient.invalidateQueries({ queryKey: queryKeys.runtimeSummary() }),
      queryClient.invalidateQueries({ queryKey: queryKeys.sessions() }),
      queryClient.invalidateQueries({ queryKey: queryKeys.launcherMaintenanceSummary() }),
    ];
    if (domains.includes("evolution")) {
      invalidations.push(
        queryClient.invalidateQueries({ queryKey: queryKeys.evolutionOverview() }),
        queryClient.invalidateQueries({ queryKey: queryKeys.evolutionLibrary() }),
        queryClient.invalidateQueries({ queryKey: queryKeys.evolutionSelfWorkspaceSnapshot() }),
        queryClient.invalidateQueries({ queryKey: queryKeys.evolutionWorkspaceSnapshot() }),
        queryClient.invalidateQueries({ queryKey: queryKeys.evolutionWorktreeActiveRun() }),
        queryClient.invalidateQueries({ queryKey: queryKeys.evolutionWorktreeRuns() }),
      );
    }
    await Promise.all(invalidations);
  }

  function markError(error: unknown) {
    const text = readableErrorMessage(error);
    setNotice({
      tone: "error",
      text,
    });
    return text;
  }

  /** Shared restart UX for the save chain (B1) and the explicit button (B5):
   * the host rereads config.toml and refreshes saved API keys at startup, so
   * one stop+start applies both. The bridge is desktop-only; plain browsers
   * return null and get neither a restart nor notice noise. */
  async function restartAssistantHostWithNotice(context: "save" | "manual") {
    setAssistantRestarting(true);
    setAssistantRestartConfirmed(false);
    try {
      const outcome = await restartAssistantHost(context === "save" ? "config_apply" : "user_request");
      if (!outcome) return;
      if (outcome.restarted) {
        setAssistantNeedsReload(false);
        setAssistantRestartConfirmed(true);
        void queryClient.invalidateQueries({ queryKey: ["launcher-assistant", "model-binding"] });
        void queryClient.invalidateQueries({ queryKey: ["launcher-assistant", "status"], exact: true });
        setNotice({ tone: "success", text: context === "save" ? copy.saveAssistantRestartDone : copy.restartAssistantDone });
      } else {
        setNotice({ tone: "error", text: context === "save" ? copy.saveAssistantRestartFailed : copy.restartAssistantFailed });
      }
    } finally {
      setAssistantRestarting(false);
    }
  }

  async function checkAssistantWork() {
    const check = ++restartCheck.current;
    setAssistantWork("checking");
    const count = await readRestartWork("assistant");
    if (check !== restartCheck.current) return undefined;
    setAssistantWork(count);
    return count;
  }

  function requestManualRestart() {
    if (assistantRestarting || manualRestartPendingRef.current) return;
    setRestartConfirmOpen(true);
    void checkAssistantWork();
  }

  async function handleConfirmManualRestart() {
    if (assistantRestarting || manualRestartPendingRef.current) return;
    if (assistantWork === "checking") return;
    manualRestartPendingRef.current = true;
    try {
      // A new task or a failed check changes what the user is agreeing to.
      if (await checkAssistantWork() !== assistantWork) return;
      await restartAssistantHostWithNotice("manual");
      setRestartConfirmOpen(false);
    } finally {
      manualRestartPendingRef.current = false;
    }
  }

  function startAssistantProviderSetup() {
    if (providerQuickSetupState.phase === "success") dispatchProviderQuickSetup({ type: "reset" });
    setModelSettingsView("services");
    setProviderShowMore(false);
    setProviderConnecting(true);
  }

  function requireDraft(): PublicConfigShape {
    if (!draftConfig) {
      throw new Error(copy.loadFailed);
    }
    return draftConfig;
  }

  const {
    buildProviderDraftRequest,
    handleDiscoverProvider,
    handleSuggestProviderId,
    handleCreateProvider,
    handlePinProviderModels,
    handlePinManualProviderModel,
    handleDiscardDraftProviders,
    handleUnpinProviderModel: unpinProviderModel,
    handleDeleteProvider,
    deleteProviderRequest,
    handleConfirmDeleteProvider,
    handleCancelDeleteProvider,
    handleUpdateProviderCredential: updateProviderCredential,
    handleUpdatePinnedModel,
    handleUpdateProviderContextWindow: updateProviderContextWindow,
    handleBeginProviderRouteEdit,
    handlePreviewProviderRoute,
    handleApplyProviderRoutePreview: applyProviderRoutePreview,
  } = useConfigProviderDraftActions({
    baseHash,
    draftConfig,
    draftMeta,
    loadFailedMessage: copy.loadFailed,
    copy,
    editBaselineRef,
    providerDraftRequestRef,
    activeWorkspace,
    providerPresetOptions,
    onProviderRemoved: (providerId) => {
      setModelEditorDrafts((current) => Object.fromEntries(Object.entries(current).filter(([ref]) => !ref.startsWith(`${providerId}/`))));
      if (providerCredentialEditId === providerId) clearProviderCredentialDraftState();
      if (routeEditProviderId === providerId) clearProviderRouteEditState();
      if (contextWindowDraft?.providerId === providerId) setContextWindowDraft(null);
    },
    requireDraft,
    syncWorkspace,
    markError,
    readableErrorMessage,
    providerDiscoveryFailureDetail,
    providerDiscoveryFailureMessage: (detail) => providerDiscoveryFailureMessage(detail, copy),
    setBusyAction,
    setProviderActionError,
    setProviderActionFeedback,
    setNotice,
    setSelectedProviderId,
    setSelectedProviderTab,
    setProviderCredentialEditId,
    setProviderCredentialValue,
    setRouteEditProviderId,
    setRouteEditProvider,
    setRoutePreview,
    dispatchProviderWizard,
  });

  const {
    handlePrepareProviderQuickSetup,
    handleConfirmProviderQuickSetup,
    handleTestAndSaveProviderQuickSetup,
    handleCancelProviderQuickSetup,
  } = useConfigProviderQuickSetupActions({
    modelConnectionOnly,
    providerQuickSetupState,
    copy,
    providerPresetOptions,
    providerDraftRequestRef,
    queryClient,
    dispatchProviderQuickSetup,
    setProviderQuickCredential,
    handleSuggestProviderId,
    handleCreateProvider,
    handleDiscoverProvider,
    handlePinProviderModels,
    handlePinManualProviderModel,
    handleDiscardDraftProviders,
    handleApply,
    readableErrorMessage,
  });

  const handleSelectProvider = useCallback((providerId: string) => {
    if (providerId === selectedProviderId) return;
    const switchProvider = () => {
      clearProviderRouteEditState();
      clearProviderCredentialDraftState();
      setContextWindowDraft(null);
      setSelectedProviderId(providerId);
    };
    if (hasExistingProviderDraft) {
      setPendingProviderDraftAction({ run: switchProvider });
      return;
    }
    switchProvider();
  }, [hasExistingProviderDraft, selectedProviderId]);

  function handleEditProviderCredential(providerId: string) {
    if (providerCredentialEditId === providerId) return;
    const begin = () => {
      setSelectedProviderTab("connection");
      setProviderCredentialEditId(providerId);
      setProviderCredentialValue("");
      setProviderActionFeedback(null);
    };
    if (providerCredentialEditId && hasProviderCredentialDraft) {
      setPendingProviderDraftAction({ run: begin });
      return;
    }
    begin();
  }

  function handleEditProviderRoute(providerId: string) {
    if (routeEditProviderId === providerId) return;
    const begin = () => handleBeginProviderRouteEdit(providerId);
    if (routeEditProviderId && hasProviderRouteDraft) {
      setPendingProviderDraftAction({ run: begin });
      return;
    }
    begin();
  }

  function handleContextWindowDraftChange(providerId: string, value: string) {
    setContextWindowDraft({ providerId, value });
  }


  async function handleUnpinProviderModel(modelRef: string) {
    const unpinned = await unpinProviderModel(modelRef, (ref) => {
      const separator = ref.indexOf("/");
      if (separator <= 0) return "";
      const providerId = ref.slice(0, separator);
      return providerRows.find((row) => row.providerId === providerId)?.models.find((item) => item.modelRef === ref)?.upstreamId ?? "";
    });
    if (unpinned) {
      setModelEditorDrafts((current) => Object.fromEntries(Object.entries(current).filter(([ref]) => ref !== modelRef)));
      await persistImmediateDraft(copy.applying);
    }
  }


  async function handleUpdateProviderCredential(providerId: string) {
    if (structuredActionsDisabled || !providerCredentialValue.trim()) return;
    if (!credentialProvider || credentialProvider.providerId !== providerId || credentialProvider.credentialState === "not_required") return;
    const updated = await updateProviderCredential(providerId, providerCredentialValue);
    if (updated) {
      await persistImmediateDraft(copy.applying);
    }
  }

  async function handleUpdateProviderContextWindow(providerId: string, contextWindow: number | null) {
    if (structuredActionsDisabled) return;
    const updated = await updateProviderContextWindow(providerId, contextWindow);
    if (updated) {
      setContextWindowDraft((current) => current?.providerId === providerId ? null : current);
      await persistImmediateDraft(copy.applying);
    }
  }

  const subscriptionSetupBlockedReason = pendingConfigDraftCount > 0 || hasEditorChanges
    ? copy.subscriptionDraftConflict
    : configBusyAction && !subscriptionSetupBusy
      ? copy.waitForOperation
      : "";
  const handleAddSubscriptionModels = useChatGPTSubscriptionModelSetup({
    providerDraftRequestRef, baseConfigRef: editBaselineRef, syncWorkspace,
    handleApply, setSelectedProviderId, language: currentLanguage,
    setupBlockedReason: subscriptionSetupBlockedReason,
    onSetupBusyChange: setSubscriptionSetupBusy,
  });

  async function handleApplyProviderRoutePreview() {
    await applyProviderRoutePreview(routePreview);
  }

  const {
    handlePreviewMigration,
    handleApplyMigration,
    migrationApplyRequest,
    handleConfirmApplyMigration,
    handleCancelApplyMigration,
  } = useConfigMigrationActions({
    migrationPreview,
    migrationPreviewExpiredMessage: copy.migrationPreviewExpired,
    copy,
    workspaceQuery,
    queryClient,
    setBusyAction,
    setMigrationPreview,
    setProviderActionError,
    syncWorkspace,
    markError,
    readableErrorMessage,
  });

  function resolveDraftForSubmission(): PublicConfigShape {
    return buildConfigApplyPayload({
      draftConfig,
      draftMeta,
      baseHash,
      baseConfig,
      editorText: jsonText,
      hasEditorChanges,
      editorSections: workspace?.editorSections ?? [],
      loadFailedMessage: copy.loadFailed,
    }).publicConfig;
  }

  async function previewDraft(
    nextConfig: PublicConfigShape,
    nextMeta: ConfigDraftMeta,
    pendingLabel: string,
    onError: (error: unknown) => void = markError,
  ) {
    setBusyAction(pendingLabel);
    try {
      const response = await configApi.previewConfigDraft({
        publicConfig: nextConfig,
        draftMeta: nextMeta,
        baseHash,
      });
      syncWorkspace(response, "success", { resetBase: false });
      return true;
    } catch (error) {
      onError(error);
      return false;
    } finally {
      setBusyAction("");
    }
  }

  function setSectionSaveError(path: string, message: string) {
    setSectionSaveErrors((current) => ({ ...current, [path]: message }));
  }

  function clearSectionSaveError(path: string) {
    setSectionSaveErrors((current) => {
      if (!(path in current)) {
        return current;
      }
      const next = { ...current };
      delete next[path];
      return next;
    });
  }

  async function reloadWorkspace() {
    setBusyAction(copy.refreshPending);
    try {
      const fresh = await workspaceQuery.refetch();
      if (fresh.error) throw fresh.error;
      if (fresh.data) {
        syncWorkspace(fresh.data);
        setSectionUiState({});
        setModelEditorDrafts({});
        setHasPendingDecisionInput(false);
        setDecisionEditorGeneration((current) => current + 1);
        setSectionSaveErrors({});
        clearExistingProviderDraftState();
      }
    } catch (error) {
      markError(error);
    } finally {
      setBusyAction("");
    }
  }

  async function handleOpenEnvironment() {
    setBusyAction(copy.openEnvironmentPending);
    try {
      await openConfigEnvironment();
      setNotice({ tone: "success", text: copy.openEnvironmentOpened });
    } catch (error) {
      markError(error);
    } finally {
      setBusyAction("");
    }
  }

  /**
   * 把各分区编辑态草稿折叠进整份草稿（非法草稿分区跳过并标记 allValid=false）。
   * 供全局「保存到外部配置」使用：分区草稿在显式保存前只存在于分区 UI 状态。
   */
  function foldPendingSectionDrafts(baseShape: PublicConfigShape): { config: PublicConfigShape; allValid: boolean } {
    let next = clonePublicConfig(baseShape);
    let allValid = true;
    const metaAt = (path: string) => editorMeta[path];
    for (const section of editorSections) {
      const sectionState = sectionUiState[section.id];
      if (!sectionState?.editing || sectionState.draftValue === undefined) {
        continue;
      }
      const resolution = resolveDraftSubtreeForSave({ draft: sectionState.draftValue, path: section.path, metaAt });
      if (!resolution.ok) {
        allValid = false;
        continue;
      }
      // A section draft may predate a successful immediate-field save. Keep
      // those live values authoritative when applying the remaining text draft.
      let sectionValue = resolution.value;
      for (const [path, meta] of Object.entries(editorMeta)) {
        if (!path.startsWith(`${section.path}.`)) continue;
        if (!shouldImmediateApplyFieldKind(meta.kind, path) && !isUiLanguageFieldPath(path)) continue;
        sectionValue = setValueAtConfigPath(sectionValue, path.slice(section.path.length + 1), getConfigValueAtPath(next, path));
      }
      next = setValueAtConfigPath(next, section.path, sectionValue);
    }
    return { config: next, allValid };
  }

  async function handleApply(
    pendingLabel: string = copy.applying,
    draftOverride?: ConfigApplyDraftOverride,
  ): Promise<boolean> {
    setBusyAction(pendingLabel);
    try {
      const baseline = editBaselineRef.current;
      const applyBaseConfig = baseline.baseConfig ?? baseConfig;
      const applyBaseHash = baseline.baseHash || baseHash;
      if (!applyBaseHash) {
        throw new Error(copy.loadFailed);
      }

      // 有分区草稿待保存时，把折叠后的草稿作为 apply 主体（同一保存+apply 管线，
      // baseHash 乐观并发与过期降级重试保持不变）。
      let effectiveOverride = draftOverride;
      let foldedSectionDrafts = false;
      if (!effectiveOverride && pendingConfigDraftItems.length > 0) {
        const folded = foldPendingSectionDrafts(requireDraft());
        if (!folded.allValid) {
          throw new Error(copy.saveBlockedInvalid);
        }
        effectiveOverride = {
          publicConfig: folded.config,
          draftMeta,
          baseHash: applyBaseHash,
        };
        foldedSectionDrafts = true;
      }

      const payload = buildConfigApplyRequestPayload({
        draftOverride: effectiveOverride,
        draftConfig,
        draftMeta,
        applyBaseHash,
        applyBaseConfig,
        editorText: jsonText,
        hasEditorChanges,
        editorSections: workspace?.editorSections ?? [],
        loadFailedMessage: copy.loadFailed,
      });

      if (!draftOverride && modelEditorDraftCount(modelEditorDrafts) > 0) {
        payload.publicConfig = foldModelEditorDrafts(payload.publicConfig, modelEditorDrafts);
      }

      let response: ConfigWorkspace;
      try {
        response = await configApi.applyConfigWorkspace(payload);
      } catch (error) {
        // Multi-pin draft loops can desync client baseConfig/baseHash. Retry once without
        // baseConfig so the server uses on-disk baseline + this draft body.
        if (!isConfigBaselineStaleErrorMessage(readableErrorMessage(error)) || payload.baseConfig == null) {
          throw error;
        }
        response = await configApi.applyConfigWorkspace({
          publicConfig: payload.publicConfig,
          draftMeta: payload.draftMeta,
          baseHash: payload.baseHash,
          baseConfig: null,
        });
      }
      syncWorkspace(response, "success");
      if (!draftOverride) setModelEditorDrafts({});
      if (foldedSectionDrafts) {
        // 保存成功后清空所有分区编辑态（草稿已提交，徽标清除）。
        setSectionUiState((current) =>
          Object.fromEntries(
            Object.entries(current).map(([sectionId, sectionState]) => [
              sectionId,
              { ...sectionState, editing: false, draftValue: undefined },
            ]),
          ),
        );
      }
      if (!modelConnectionOnly) publishConfigDraftPresence(Boolean(draftOverride) && pendingConfigDraftCount > 0);
      await refreshSavedWorkspace(response, payload.publicConfig);
      // The assistant reloads its saved model configuration and keys on startup.
      // Launcher lets the user choose when to interrupt the current conversation.
      if (modelConnectionOnly) {
        setAssistantNeedsReload(true);
        setAssistantSaveConfirmed(true);
        setAssistantRestartConfirmed(false);
        setAssistantBindingConfirmed(false);
        setNotice({ tone: "success", text: modelConnectionSavedNotice });
      } else if (hasAssistantHostRestartBridge()) {
        setNotice({ tone: "neutral", text: copy.saveAssistantRestarting });
        void restartAssistantHostWithNotice("save");
      }
      return true;
    } catch (error) {
      markError(error);
      return false;
    } finally {
      setBusyAction("");
    }
  }

  async function handleSaveAndLeave() {
    if (leaveBlocker.state !== "blocked" || !canApplyConfigWorkspace) {
      return;
    }
    const proceed = leaveBlocker.proceed;
    const ok = await handleApply(copy.leaveGuardSaving);
    if (ok) {
      proceed();
    }
  }

  function requestCloseSetup() {
    if (hasProviderSetupDraft) {
      setCloseSetupRequested(true);
      return;
    }
    void handleCancelProviderQuickSetup().then((cancelled) => {
      if (cancelled) setProviderConnecting(false);
    });
  }

  async function handleDiscardAndLeave() {
    if (!leaveGuardOpen || providerLeaveDiscarding) {
      return;
    }
    if (!hasProviderSetupDraft && !hasExistingProviderDraft) {
      if (leaveBlocker.state === "blocked") leaveBlocker.proceed();
      return;
    }
    setProviderLeaveDiscarding(true);
    try {
      if (providerConnecting) {
        const discarded = await handleCancelProviderQuickSetup();
        if (!discarded) return;
        setProviderConnecting(false);
      }
      if (providerShowMore && !closeSetupRequested) {
        dispatchProviderWizard({ type: "reset" });
        setProviderShowMore(false);
      }
      if (hasExistingProviderDraft) clearExistingProviderDraftState();
      setCloseSetupRequested(false);
      const pendingAction = pendingProviderDraftAction;
      setPendingProviderDraftAction(null);
      if (leaveBlocker.state === "blocked") {
        if (!modelConnectionOnly) publishConfigDraftPresence(false);
        leaveBlocker.proceed();
      } else if (pendingAction) {
        providerDraftGuardBypassRef.current = true;
        try {
          pendingAction.run();
        } finally {
          queueMicrotask(() => { providerDraftGuardBypassRef.current = false; });
        }
      }
    } finally {
      setProviderLeaveDiscarding(false);
    }
  }

  function handleCancelLeave() {
    setCloseSetupRequested(false);
    setPendingProviderDraftAction(null);
    if (leaveBlocker.state === "blocked") {
      leaveBlocker.reset();
    }
  }

  async function handleValidateEditorDraft() {
    try {
      const parsed = buildConfigApplyPayload({
        draftConfig: draftConfig ?? {},
        draftMeta,
        baseHash,
        baseConfig,
        editorText: jsonText,
        hasEditorChanges: true,
        editorSections: workspace?.editorSections ?? [],
        loadFailedMessage: copy.loadFailed,
      }).publicConfig;
      await previewDraft(parsed, draftMeta, copy.validationPending);
    } catch (error) {
      markError(error);
    }
  }

  async function updateSimpleDraft(mutator: (nextConfig: PublicConfigShape) => void) {
    try {
      const next = clonePublicConfig(requireDraft());
      mutator(next);
      await previewDraft(next, draftMeta, copy.validationPending);
    } catch (error) {
      markError(error);
    }
  }

  async function saveConfigSection(path: string, nextValue: unknown) {
    clearSectionSaveError(path);
    let updated: PublicConfigShape;
    try {
      updated = setValueAtConfigPath(requireDraft(), path, nextValue);
    } catch (error) {
      // 分区级失败：行内呈现，不进全局 notice。
      setSectionSaveError(path, readableErrorMessage(error));
      return false;
    }
    const previewed = await previewDraft(updated, draftMeta, copy.sectionSavePending, (error) => {
      setSectionSaveError(path, readableErrorMessage(error));
    });
    if (!previewed) return false;
    if (shouldImmediateApplyConfigPath(path)) {
      return persistImmediateDraft(copy.applying);
    }
    return true;
  }

  function clearImmediateStatusTimer(path: string) {
    const timer = immediateStatusTimersRef.current[path];
    if (timer) {
      window.clearTimeout(timer);
      delete immediateStatusTimersRef.current[path];
    }
  }

  /** Adopt a persisted operation without committing or discarding other working edits. */
  async function adoptImmediateWorkspace(saved: ConfigWorkspace, savedPaths: readonly (readonly string[])[]) {
    const previousBase = editBaselineRef.current.baseConfig;
    const local = providerDraftRequestRef.current;
    let projected = saved;
    let projectionError: unknown;
    const publicConfig = previousBase && local
      ? rebaseConfigDraft(previousBase, local.publicConfig, saved.publicConfig, savedPaths)
      : saved.publicConfig;
    const meta = local?.draftMeta ?? saved.draftMeta;
    const hasWorkingDraft = !configValuesEqual(publicConfig, saved.publicConfig) || hasPendingSecretChanges(meta);
    if (hasWorkingDraft) {
      try {
        projected = await configApi.previewConfigDraft({ publicConfig, draftMeta: meta, baseHash: saved.baseHash || saved.hash });
      } catch (error) {
        // Persistence already succeeded. Keep every draft locally if its projection fails.
        projectionError = error;
        projected = { ...(activeWorkspace ?? saved), publicConfig, draftMeta: meta, baseHash: saved.baseHash || saved.hash };
      }
    }
    syncWorkspace(saved, "success");
    if (hasWorkingDraft) syncWorkspace(projected, "neutral", { resetBase: false });
    if (!modelConnectionOnly) publishConfigDraftPresence(hasWorkingDraft || pendingConfigDraftCount > 0);
    if (projectionError) markError(`${copy.rowStatusApplied}: ${readableErrorMessage(projectionError)}`);
    if (modelConnectionOnly) {
      setAssistantNeedsReload(true);
      setAssistantSaveConfirmed(true);
      setAssistantRestartConfirmed(false);
      setAssistantBindingConfirmed(false);
      if (!projectionError) setNotice({ tone: "success", text: modelConnectionSavedNotice });
    }
    await refreshSavedWorkspace(saved);
  }

  async function persistImmediateValues(changes: ConfigValueChange[], pendingLabel: string = copy.applying) {
    if (immediateSaveLockRef.current) throw new Error(copy.rowStatusWaiting);
    const baseline = editBaselineRef.current;
    if (!baseline.baseConfig || !baseline.baseHash) throw new Error(copy.loadFailed);
    immediateSaveLockRef.current = true;
    setBusyAction(pendingLabel);
    try {
      const saved = await persistConfigChanges(baseline.baseConfig, baseline.baseHash, changes, configApi);
      await adoptImmediateWorkspace(saved, changes.map((change) => change.path));
    } finally {
      immediateSaveLockRef.current = false;
      setBusyAction("");
    }
  }

  function markImmediateApplied(path: string) {
    delete immediateDesiredValuesRef.current[path];
    setImmediateFieldStatus((current) => ({ ...current, [path]: "applied" }));
    immediateStatusTimersRef.current[path] = window.setTimeout(() => {
      setImmediateFieldStatus((current) => {
        if (current[path] !== "applied") return current;
        const next = { ...current };
        delete next[path];
        return next;
      });
    }, IMMEDIATE_APPLIED_BADGE_HOLD_MS);
  }

  async function handleImmediateFieldChange(path: string, nextValue: unknown) {
    if (structuredActionsDisabled || immediateSaveLockRef.current || isUiLanguageFieldPath(path)) return;
    clearImmediateStatusTimer(path);
    immediateDesiredValuesRef.current[path] = nextValue;
    setImmediateFieldStatus((current) => ({ ...current, [path]: "waiting" }));
    try {
      const keys = path.replace(/\[(\d+)\]/g, ".$1").split(".").filter(Boolean);
      await persistImmediateValues([{ path: keys, value: nextValue }]);
      markImmediateApplied(path);
    } catch (error) {
      markError(error);
      setImmediateFieldStatus((current) => ({ ...current, [path]: "failed" }));
    }
  }

  async function handleSaveProviderEnabled(providerId: string, enabled: boolean) {
    if (structuredActionsDisabled || immediateSaveLockRef.current) return false;
    setProviderActionError("");
    setProviderActionFeedback({ kind: "enabled", providerId, phase: "busy", message: copy.actionToggleEnabledBusy });
    try {
      const providers = asRecord(asRecord(editBaselineRef.current.baseConfig?.llm).providers);
      if (!Object.hasOwn(providers, providerId)) throw new Error(copy.homeProviderNeedsSave);
      await persistImmediateValues([{ path: ["llm", "providers", providerId, "enabled"], value: enabled }], copy.actionToggleEnabledBusy);
      const message = enabled ? copy.enabledChangeSaved : copy.disabledChangeSaved;
      setProviderActionFeedback({ kind: "enabled", providerId, phase: "success", message });
      toast(message, { tone: "success" });
      return true;
    } catch (error) {
      const message = markError(error);
      setProviderActionError(message);
      setProviderActionFeedback({ kind: "enabled", providerId, phase: "error", message });
      toast(copy.providerToggleFailed, { tone: "danger" });
      return false;
    }
  }

  async function handleSaveModelEnabled(modelRef: string, enabled: boolean) {
    if (structuredActionsDisabled || immediateSaveLockRef.current) return false;
    const slash = modelRef.indexOf("/");
    const providerId = modelRef.slice(0, slash);
    const modelKey = modelRef.slice(slash + 1);
    try {
      const providers = asRecord(asRecord(editBaselineRef.current.baseConfig?.llm).providers);
      if (slash <= 0 || !Object.hasOwn(providers, providerId)
        || !Object.hasOwn(asRecord(asRecord(providers[providerId]).models), modelKey)) {
        throw new Error(copy.modelNeedsSave);
      }
      await persistImmediateValues([{ path: ["llm", "providers", providerId, "models", modelKey, "enabled"], value: enabled }]);
      setModelEditorDrafts((current) => {
        if (!Object.hasOwn(current[modelRef] ?? {}, "enabled")) return current;
        const edits = { ...current[modelRef] };
        delete edits.enabled;
        const next = { ...current };
        if (Object.keys(edits).length) next[modelRef] = edits;
        else delete next[modelRef];
        return next;
      });
      return true;
    } catch (error) { markError(error); return false; }
  }

  async function handleDecisionModelToggle(id: string, enabled: boolean) {
    if (structuredActionsDisabled || immediateSaveLockRef.current) return false;
    try {
      const llm = asRecord(editBaselineRef.current.baseConfig?.llm);
      if (!Object.hasOwn(asRecord(llm.decision_models), id)) throw new Error(copy.decisionModelNeedsSave);
      const changes: ConfigValueChange[] = [{ path: ["llm", "decision_models", id, "enabled"], value: enabled }];
      if (!enabled && llm.decision_handoff_model_id === id) changes.push({ path: ["llm", "decision_handoff_model_id"], value: "" });
      await persistImmediateValues(changes);
      return true;
    } catch (error) { markError(error); return false; }
  }

  async function handleDecisionHandoff(handoffId: string) {
    if (structuredActionsDisabled || immediateSaveLockRef.current) return false;
    try {
      const savedModels = asRecord(asRecord(editBaselineRef.current.baseConfig?.llm).decision_models);
      if (handoffId && (!Object.hasOwn(savedModels, handoffId) || asRecord(savedModels[handoffId]).enabled === false)) {
        throw new Error(copy.decisionModelNeedsSave);
      }
      await persistImmediateValues([{ path: ["llm", "decision_handoff_model_id"], value: handoffId }]);
      return true;
    } catch (error) { markError(error); return false; }
  }

  /**
   * ui.language 专用切换（单一写入方，见 configApplyModel.UI_LANGUAGE_FIELD_PATH）：
   * 改走 PUT /api/config/language（updateConfigLanguage）即改即生效，
   * 不经 preview + 整份配置 apply 管线。成功后失效 configPublic 与配置
   * workspace/draft 查询（AppShell 顶栏 useShellI18n/useAppI18n 随之重取），
   * 再回读工作区对齐本路由基线，设置页自身文案不重载完成切换；
   * 行徽标复用 immediateFieldStatus 的 waiting/applied/failed 生命周期。
   */
  async function handleUiLanguageChange(next: ConfigLanguage) {
    if (structuredActionsDisabled || immediateSaveLockRef.current) return;
    const path = UI_LANGUAGE_FIELD_PATH;
    clearImmediateStatusTimer(path);
    immediateDesiredValuesRef.current[path] = next;
    setImmediateFieldStatus((current) => ({ ...current, [path]: "waiting" }));
    immediateSaveLockRef.current = true;
    setBusyAction(copy.applying);
    let saved = false;
    try {
      await updateConfigLanguage(next);
      saved = true;
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: queryKeys.configPublic() }),
        queryClient.invalidateQueries({ queryKey: queryKeys.configWorkspace(), refetchType: "none" }),
      ]);
      const fresh = await workspaceQuery.refetch();
      if (fresh.error || !fresh.data) throw fresh.error ?? new Error(copy.loadFailed);
      await adoptImmediateWorkspace(fresh.data, [["ui", "language"]]);
      markImmediateApplied(path);
    } catch (error) {
      markError(saved ? `${copy.rowStatusSavedUnsynced}: ${readableErrorMessage(error)}` : error);
      setImmediateFieldStatus((current) => ({ ...current, [path]: saved ? "refresh-failed" : "failed" }));
    } finally {
      immediateSaveLockRef.current = false;
      setBusyAction("");
    }
  }

  function retryImmediateField(path: string) {
    const desired = immediateDesiredValuesRef.current[path];
    if (isUiLanguageFieldPath(path)) void handleUiLanguageChange(desired === "en" ? "en" : "zh");
    else void handleImmediateFieldChange(path, desired);
  }

  async function handleAvatarImageUpload(file: File): Promise<AvatarImageUploadResponse | null> {
    setBusyAction(copy.avatarImageUploading);
    try {
      return await uploadConfigAvatarImage({
        filename: file.name,
        contentType: file.type,
        dataBase64: await fileToBase64(file),
      });
    } catch (error) {
      const message = markError(error);
      setNotice({ tone: "error", text: `${copy.avatarImageUploadFailed}${message}` });
      return null;
    } finally {
      setBusyAction("");
    }
  }

  async function handleThemeBackgroundImageUpload(file: File): Promise<AvatarImageUploadResponse | null> {
    setBusyAction(copy.themeBackgroundImageUploading);
    try {
      return await uploadConfigThemeBackgroundImage({
        filename: file.name,
        contentType: file.type,
        dataBase64: await fileToBase64(file),
      });
    } catch (error) {
      const message = markError(error);
      setNotice({ tone: "error", text: `${copy.themeBackgroundImageUploadFailed}${message}` });
      return null;
    } finally {
      setBusyAction("");
    }
  }


  function sectionTitle(sectionId: string, fallback: string) {
    return sectionMap.get(sectionId)?.title ?? fallback;
  }

  function intakeLabel(mode: string) {
    return mode === "auto" ? copy.intakeAuto : copy.intakeManual;
  }

  if (!draftConfig && modelConnectionOnly) {
    const loading = workspaceQuery.isLoading || workspaceQuery.isFetching || Boolean(workspaceQuery.data && !workspaceQuery.error);
    return (
      <VStateSurface fill tone={loading ? "loading" : "error"} busy={loading}
        title={loading ? copy.loading : copy.loadFailed}
        actions={loading ? undefined : <VButton onPress={() => void workspaceQuery.refetch()}>{copy.refresh}</VButton>}>
        {!loading && workspaceQuery.error instanceof Error ? workspaceQuery.error.message : null}
      </VStateSurface>
    );
  }

  if (!draftConfig && workspaceQuery.isLoading) {
    return (
      <div className={styles.page} data-vui-page="workspace" data-vui-page-scroll="true" data-vui-recipe="config-settings-workbench">
        <ConfigWorkspacePlaceholderPanel title={copy.loading} />
      </div>
    );
  }

  if (!draftConfig || !workspace) {
    return (
      <div className={styles.page} data-vui-page="workspace" data-vui-page-scroll="true" data-vui-recipe="config-settings-workbench">
        <ConfigWorkspacePlaceholderPanel
          title={copy.loadFailed}
          subtitle={workspaceQuery.error instanceof Error ? workspaceQuery.error.message : ""}
          tone="error"
        />
      </div>
    );
  }

  return (
    <div
      className={`${styles.page} ${isSectionVisible("models") ? styles.modelPage : ""}`}
      data-vui-recipe="config-settings-workbench"
      data-launcher-model-connection={modelConnectionOnly || undefined}
      data-vui-layout-id={modelConnectionOnly ? undefined : CONFIG_SETTINGS_LAYOUT_ID}
      data-vui-domain-recipe="config-settings"
      data-vui-page="workspace"
      data-vui-page-scroll="true"
    >
      <VDialog
        open={leaveGuardOpen}
        onOpenChange={(nextOpen) => {
          if (!nextOpen && !leaveGuardBusy) {
            handleCancelLeave();
          }
        }}
        title={providerSetupLeaveOpen ? copy.providerSetupLeaveTitle : copy.leaveGuardTitle}
        description={providerSetupLeaveOpen ? copy.providerSetupLeaveBody : copy.leaveGuardBody}
        size="md"
        contentClassName={styles.leaveGuardPanel}
        aria-label={providerSetupLeaveOpen ? copy.providerSetupLeaveTitle : copy.leaveGuardTitle}
        hideClose={leaveGuardBusy}
        footer={providerSetupLeaveOpen ? (
          <>
            <VButton
              type="button"
              variant="primary"
              className={styles.primaryButton}
              isDisabled={leaveGuardBusy}
              onClick={handleCancelLeave}
            >
              {copy.providerSetupStay}
            </VButton>
            <VButton
              type="button"
              variant="danger"
              className={styles.dangerButton}
              isDisabled={leaveGuardBusy}
              onClick={() => { void handleDiscardAndLeave(); }}
            >
              {copy.providerSetupDiscardAndLeave}
            </VButton>
          </>
        ) : (
          <>
            <VButton
              type="button"
              variant="primary"
              className={styles.primaryButton}
              isDisabled={!canApplyConfigWorkspace || leaveGuardBusy}
              onClick={() => {
                void handleSaveAndLeave();
              }}
              icon={<Save size={14} />}
            >
              {leaveGuardSaveLabel}
            </VButton>
            <VButton type="button" variant="danger" className={styles.dangerButton} isDisabled={leaveGuardBusy} onClick={() => { void handleDiscardAndLeave(); }}>
              {copy.leaveGuardDiscard}
            </VButton>
            <VButton type="button" className={styles.actionButton} isDisabled={leaveGuardBusy} onClick={handleCancelLeave}>
              {copy.leaveGuardCancel}
            </VButton>
          </>
        )}
      >
        {providerSetupLeaveOpen ? null : <p className={styles.helperText}>{sidebarApplyHint}</p>}
      </VDialog>
      <VConfirmDialog
        open={Boolean(deleteProviderRequest)}
        onOpenChange={(nextOpen) => {
          if (!nextOpen) handleCancelDeleteProvider();
        }}
        tone="danger"
        title={copy.confirmTitle}
        description={deleteProviderRequest
          ? formatConfigCopy(copy.actionDeleteProviderConfirm, { id: deleteProviderRequest.providerId })
          : ""}
        confirmLabel={copy.confirmAction}
        cancelLabel={copy.cancel}
        confirmPending={Boolean(busyAction)}
        onConfirm={() => {
          void handleConfirmDeleteProvider();
        }}
      />
      {!modelConnectionOnly ? <VConfirmDialog
        open={Boolean(migrationApplyRequest)}
        onOpenChange={(nextOpen) => {
          if (!nextOpen) handleCancelApplyMigration();
        }}
        tone="danger"
        title={copy.confirmTitle}
        description={migrationApplyRequest ? <span className="whitespace-pre-line">{migrationApplyRequest.message}</span> : ""}
        confirmLabel={copy.migrationApplyAction}
        cancelLabel={copy.cancel}
        confirmPending={Boolean(busyAction)}
        onConfirm={() => {
          void handleConfirmApplyMigration();
        }}
      /> : null}
      <VConfirmDialog open={discardDraftOpen} onOpenChange={setDiscardDraftOpen}
        title={copy.discardChangesTitle}
        description={copy.discardChangesDescription}
        confirmLabel={copy.discardAndReload} cancelLabel={copy.cancel}
        confirmPending={Boolean(busyAction)} onCancel={() => setDiscardDraftOpen(false)}
        onConfirm={() => { void reloadWorkspace().then(() => setDiscardDraftOpen(false)); }} />
      <VConfirmDialog
        open={restartConfirmOpen}
        onOpenChange={(nextOpen) => {
          if (assistantRestarting) return;
          if (!nextOpen) restartCheck.current++;
          setRestartConfirmOpen(nextOpen);
        }}
        title={copy.restartAssistantConfirmTitle}
        description={copy.restartAssistantConfirmBody}
        tone="danger"
        confirmDisabled={assistantWork === "checking"}
        confirmLabel={typeof assistantWork === "number" && assistantWork > 0 ? copy.restartAssistantInterrupt : copy.restartAssistantConfirmAction}
        cancelLabel={typeof assistantWork === "number" && assistantWork > 0 ? copy.restartAssistantLater : copy.cancel}
        confirmPending={assistantRestarting}
        hideClose={assistantRestarting}
        onConfirm={() => { void handleConfirmManualRestart(); }}>
        {assistantWork === "checking" ? <p role="status">{copy.quickSetupPhaseChecking}…</p>
          : assistantWork !== 0 && <div role="status">
              <p>{assistantWork === null ? copy.restartAssistantUnknown : copy.restartAssistantBusy.replace("{count}", String(assistantWork))}</p>
              <VButton variant="ghost" isDisabled={assistantRestarting} onPress={() => void checkAssistantWork()}>{copy.restartAssistantCheck}</VButton>
            </div>}
      </VConfirmDialog>
      <VSplitWorkspace
        chrome={modelConnectionOnly ? "embedded" : "workbench"}
        className={modelConnectionOnly ? "h-full flex-1 overflow-hidden" : `${styles.settingsSplit} ${isSectionVisible("models") ? styles.modelSettingsSplit : ""}`}
        data-vui-region="config-settings-split"
        columnsClassName={modelConnectionOnly ? undefined : ""}
        resize={false}
        sidebar={modelConnectionOnly ? undefined : (
          <ConfigSettingsSidebar
            language={currentLanguage}
            title={copy.pageTitle}
            subtitle={copy.subtitle}
            subtitleHint={copy.subtitleHint}
            statusLabel={hasLocalConfigChanges ? copy.statusUnsaved : copy.statusSaved}
            groups={settingsGroups}
            activeGroupId={showingSettingsIndex && !requestedSectionId ? "" : activeGroup?.id ?? ""}
            activePageId={showingSettingsIndex ? "" : activePage?.id ?? ""}
            onShowAll={showingSettingsIndex ? undefined : () => showSettingsIndex()}
            onSelectGroup={handleSelectGroup}
            onNavigate={handleNavigateSettings}
            searchDocuments={settingsSearchDocuments}
            headerAction={returnToPath ? (
              <VRouteLinkButton
                to={returnToPath}
                className={styles.returnButton}
                icon={<ChevronRight size={14} />}
              >
                {returnToLabel}
              </VRouteLinkButton>
            ) : undefined}
          />
        )}
        main={(
      <VSettingsFormPage
        ariaLabel={modelConnectionOnly ? modelConnectionTitle : activePage?.title ?? copy.pageTitle}
        className={`${styles.content} ${isSectionVisible("models") && !modelConnectionOnly ? styles.modelContent : ""}`}
        data-vui-region="config-settings-main"
        headerClassName={`${styles.configHeader} ${isSectionVisible("models") ? styles.modelHeader : ""}`}
        bodyClassName={modelConnectionOnly
          ? "!gap-0 !content-stretch overflow-x-hidden max-[720px]:auto-rows-max max-[720px]:!content-start"
          : "!gap-0 !overflow-hidden !content-stretch"}
        title={modelConnectionOnly ? modelConnectionTitle : isSectionVisible("models") ? MODEL_SETTINGS_COPY[currentLanguage === "en" ? "en" : "zh"].title : showingSettingsIndex ? copy.categoriesTitle : activePage?.title ?? copy.pageTitle}
        meta={showingSettingsIndex || isSectionVisible("models") ? undefined : configSettingsPageDescription(activePage, currentLanguage)}
        actions={
          <div className={styles.configStatusActions}>
            {isSectionVisible("models") && workspace.schemaVersion === 2 && !providerConnecting ? (
                <VActionGroup ariaLabel={copy.modelsActionsAria}>
                  <VButton
                    title={copy.advancedSettingsHint}
                    aria-label={copy.advancedSettings}
                    icon={<MoreHorizontal size={16} />}
                    className={styles.providerModeButton}
                    aria-pressed={providerShowMore}
                    variant={providerShowMore ? "primary" : "ghost"}
                    onPress={() => { setProviderConnecting(false); setProviderShowMore((open) => !open); }}
                  >
                  </VButton>
                </VActionGroup>
            ) : null}
            {isSectionVisible("models") && workspace.schemaVersion === 2 && !providerConnecting && (!modelConnectionOnly || assistantProviderReady) ? (
              <VButton variant="primary" icon={<Plus size={14} />} isDisabled={structuredActionsDisabled || Boolean(busyAction)}
                onPress={() => { setModelSettingsView("services"); setProviderConnecting(true); }}>{MODEL_SETTINGS_COPY[currentLanguage === "en" ? "en" : "zh"].addService}</VButton>
            ) : null}
            {isSectionVisible("overview") ? <VButton variant="ghost" icon={<RotateCcw size={14} />} isDisabled={Boolean(busyAction)}
              onPress={() => { if (hasLocalConfigChanges) setDiscardDraftOpen(true); else void reloadWorkspace(); }}>{copy.refresh}</VButton> : null}
            {assistantBridgeAvailable && !(modelConnectionOnly && assistantNeedsReload && assistantProviderReady && !hasLocalConfigChanges) ? <VButton variant="ghost" icon={<RefreshCw size={14} />} isDisabled={Boolean(busyAction) || assistantRestarting}
              isPending={assistantRestarting} title={copy.restartAssistantHint}
              onPress={requestManualRestart}>{copy.restartAssistant}</VButton> : null}
          </div>
        }
        footerClassName={`${styles.saveFooter} ${isSectionVisible("models") ? styles.modelFooter : ""}`}
        footer={!providerSetupVisible && (hasLocalConfigChanges || isSectionVisible("models")) ? <>
          <span className={hasInvalidConfigDraft ? styles.inlineError : styles.helperText} role="status">
            {hasPendingDecisionInput ? MODEL_SETTINGS_COPY[currentLanguage === "en" ? "en" : "zh"].pendingDecision : hasInvalidConfigDraft ? copy.saveBlockedInvalid : hasLocalConfigChanges ? copy.unsavedChanges : copy.statusSaved}
          </span>
          {pendingConfigDraftCount > 0 && !isSectionVisible("models") ? <VChip tone={hasInvalidConfigDraft ? "danger" : "neutral"} data-testid="config-pending-save-count">
            {pendingConfigDraftCount}{copy.settingsPendingCountUnit}
          </VChip> : null}
          <div className={styles.configStatusActions}>
            {hasLocalConfigChanges ? <VButton variant="ghost" isDisabled={Boolean(busyAction)} onPress={() => setDiscardDraftOpen(true)}>
              {copy.discardChanges}
            </VButton> : null}
            <VButton variant="primary" isDisabled={!canApplyConfigWorkspace} isPending={Boolean(busyAction)}
              title={hasInvalidConfigDraft ? copy.saveBlockedInvalid : undefined} onPress={() => { void handleApply(); }} icon={<Save size={14} />}>
              {isSectionVisible("models") && !busyAction ? MODEL_SETTINGS_COPY[currentLanguage === "en" ? "en" : "zh"].save : saveButtonLabel}
            </VButton>
          </div>
        </> : undefined}
      >
        <div ref={contentViewportRef} className={`${styles.pageViewport} ${isSectionVisible("models") ? styles.modelViewport : ""}`} data-vui-region="config-settings-body">

        {showingSettingsIndex ? <ConfigSettingsIndex
          showUsage={!requestedSectionId}
          groups={requestedSectionId ? settingsGroups.filter((group) => group.id === activeGroup?.id) : settingsGroups}
          sections={workspaceSections} language={currentLanguage} onNavigate={handleNavigateSettings}
        /> : null}

        {modelConnectionOnly && unsupportedHost ? (
          <VSurface as="section" className={styles.setupGuide} padding="none">
            <div className={styles.setupStepDetail}>
              <span>{copy.assistantPlatformNotice}</span>
              {!assistantProviderReady && !providerConnecting ? (
                <VButton variant="primary" isDisabled={Boolean(busyAction)} onPress={startAssistantProviderSetup}>
                  {copy.assistantGuideStartSetup}
                </VButton>
              ) : null}
            </div>
          </VSurface>
        ) : modelConnectionOnly ? <AssistantModelConnectionGuide
          copy={copy}
          providerReady={assistantProviderReady}
          saveConfirmed={assistantSaveConfirmed}
          hasLocalChanges={hasLocalConfigChanges}
          needsReload={assistantNeedsReload}
          restartConfirmed={assistantRestartConfirmed}
          restarting={assistantRestarting}
          busy={Boolean(busyAction)}
          bridgeAvailable={assistantBridgeAvailable}
          providerSetupOpen={providerConnecting}
          bindingConfirmed={assistantBindingConfirmed}
          onStartProviderSetup={startAssistantProviderSetup}
          onRestart={requestManualRestart}
          binding={assistantBridgeAvailable ? <LauncherAssistantBinding
            lang={currentLanguage === "en" ? "en" : "zh"}
            disabled={Boolean(busyAction) || assistantRestarting || assistantNeedsReload || hasLocalConfigChanges || !assistantProviderReady}
            onBound={() => {
              setAssistantBindingConfirmed(true);
              if (fromAssistant && modelConnectionOnly && !hasLocalConfigChanges && !assistantNeedsReload) {
                void navigate("/launcher/assistant", { replace: true });
              }
            }}
            onVerified={() => setAssistantBindingConfirmed(true)} /> : null} /> : null}
        {notice.text && (modelConnectionOnly || !providerSetupVisible) ? (
          <div
            role={modelConnectionOnly ? notice.tone === "error" ? "alert" : "status" : undefined}
            className={
              notice.tone === "error"
                ? `${styles.notice} ${styles.noticeError}`
                : notice.tone === "success"
                  ? `${styles.notice} ${styles.noticeSuccess}`
                  : styles.notice
            }
          >
            {notice.text}
          </div>
        ) : null}

        {isSectionVisible("overview") ? (
          <ConfigOverviewPanel
            copy={copy}
            eyebrow={sectionTitle("overview", copy.sourceTitle)}
            workspace={workspace}
          />
        ) : null}

        <Suspense
          fallback={modelConnectionOnly ? <VStateSurface fill tone="loading" busy title={copy.loading} /> : (
            <ConfigWorkspacePlaceholderPanel
              title={copy.loading}
            />
          )}
        >

        {isSectionVisible("shell") ? (
          <ConfigRuntimePanel
            copy={copy}
            eyebrow={sectionTitle("shell", copy.runtimeTitle)}
            currentIntakeMode={getString(asRecord(draftConfig.evolution).intake_mode)}
            structuredActionsDisabled={structuredActionsDisabled}
            intakeLabel={intakeLabel}
            onIntakeModeChange={(mode) => {
              void updateSimpleDraft((next) => {
                const evolution = asRecord(next.evolution);
                evolution.intake_mode = mode;
                next.evolution = evolution;
              });
            }}
          />
        ) : null}

        {isSectionVisible("models") ? (
          <div className={styles.providerModelsLayout}>
            <VTabs aria-label={copy.modelTabsLabel}
              className={styles.modelTopTabs}
              listClassName={styles.modelTabList}
              triggerClassName={styles.modelTabTrigger}
              value={modelSettingsView} onValueChange={setModelSettingsView} items={[
              { id: "services", label: MODEL_SETTINGS_COPY[currentLanguage === "en" ? "en" : "zh"].services },
              { id: "usage", label: MODEL_SETTINGS_COPY[currentLanguage === "en" ? "en" : "zh"].usage },
            ]} />
            <div className={`${styles.modelServicesView} ${providerShowMore || providerConnecting ? styles.modelSetupView : ""}`} hidden={modelSettingsView !== "services"}>
            {workspace.schemaVersion === 2 ? (
              <>

                {providerConnecting ? (
                  <>
                    <VButton
                      className={styles.providerModeButton}
                      variant="ghost"
                      onPress={requestCloseSetup}
                    >
                      {copy.backToConfiguredProviders}
                    </VButton>
                    <ConfigQuickSetupPanel
                      copy={copy}
                      state={providerQuickSetupState}
                      templates={providerPresetOptions}
                      credentialValue={providerQuickCredential}
                      onModelInputChange={setHasQuickModelInput}
                      disabled={structuredActionsDisabled || Boolean(busyAction)}
                      onConfigureAgent={modelConnectionOnly ? undefined : () => void navigate("/agents")}
                      onCredentialChange={setProviderQuickCredential}
                      onProviderChange={(provider) => {
                        if (provider.templateId !== providerQuickSetupState.provider.templateId || provider.authKind !== providerQuickSetupState.provider.authKind) setProviderQuickCredential("");
                        dispatchProviderQuickSetup({ type: "set_provider", provider });
                      }}
                      onDetect={(input) => {
                        void handlePrepareProviderQuickSetup(input);
                      }}
                      onTestAndSave={(input) => {
                        void handleTestAndSaveProviderQuickSetup(input);
                      }}
                      onCancel={requestCloseSetup}
                      onModelChange={(modelRef) => dispatchProviderQuickSetup({ type: "select_model", modelRef })}
                      onConfirm={() => {
                        void handleConfirmProviderQuickSetup();
                      }}
                      onReset={() => {
                        void handleCancelProviderQuickSetup();
                      }}
                    />
                  </>
                ) : !providerShowMore ? (
                  <>
                <ConfigProviderRegistryPanel
                  modelEditorDrafts={modelEditorDrafts}
                  onModelEditorDraftChange={(modelRef, edits) => {
                    setModelEditorDrafts((current) => {
                      const next = { ...current };
                      if (Object.keys(edits).length) next[modelRef] = edits;
                      else delete next[modelRef];
                      return next;
                    });
                  }}
                  copy={copy}
                  language={currentLanguage}
                  modelConnectionOnly={modelConnectionOnly}
                  onAddSubscriptionModels={modelConnectionOnly ? undefined : handleAddSubscriptionModels}
                  subscriptionSetupBlockedReason={subscriptionSetupBlockedReason}
                  routeEditor={routeEditProviderId ? <>
                {routeEditProviderId && !routePreview ? (
                  <VSurface as="section" padding="compact" tone="row" className={styles.providerRouteEditSurface}>
                    <VSection
                    title={copy.routeEditSectionTitle}
                    actions={(
                      <VActionGroup ariaLabel={copy.routeEditActionsAria}>
                        <VButton
                          isDisabled={Boolean(busyAction)}
                          onPress={clearProviderRouteEditState}
                        >
                          {copy.cancel}
                        </VButton>
                        <VButton
                          variant="primary"
                          isDisabled={Boolean(busyAction) || !getString(routeEditProvider.base_url) || !getString(routeEditProvider.driver)}
                          onPress={() => {
                            void handlePreviewProviderRoute(routeEditProviderId, routeEditProvider);
                          }}
                        >
                          {providerActionFeedback?.kind === "route" && providerActionFeedback.phase === "busy"
                            ? copy.routePreviewPending
                            : copy.routePreviewAction}
                        </VButton>
                      </VActionGroup>
                    )}
                    >
                    <div className={styles.providerRouteEditGrid}>
                      <label className={styles.providerRouteEditField}>
                        <span>{copy.routeFieldBaseUrl}</span>
                        <VInput
                          value={getString(routeEditProvider.base_url)}
                          disabled={Boolean(busyAction)}
                          onChange={(event) => setRouteEditProvider((current) => ({ ...current, base_url: event.target.value }))}
                        />
                      </label>
                      <label className={styles.providerRouteEditField}>
                        <span>{copy.routeFieldProtocol}</span>
                        <VStringSelect
                          ariaLabel={copy.routeFieldProtocol}
                          value={canonicalProviderRoute(getString(asRecord(routeEditProvider.protocols).default)) || getString(asRecord(routeEditProvider.protocols).default)}
                          isDisabled={Boolean(busyAction)}
                          options={resolvedRouteSelectOptions(copy, getString(asRecord(routeEditProvider.protocols).default))}
                          onValueChange={(route) => setRouteEditProvider((current) => {
                            const protocols = asRecord(current.protocols);
                            const allowed = Array.isArray(protocols.allowed) ? protocols.allowed.filter((item): item is string => typeof item === "string") : [];
                            const next = providerRouteSelection(route, allowed, "union");
                            if (!next) return current;
                            return {
                              ...current,
                              driver: next.driver,
                              protocols: { ...protocols, default: next.defaultProtocol, allowed: next.allowedProtocols },
                            };
                          })}
                        />
                      </label>
                    </div>
                    <p className={styles.providerRouteEditWarning} role="alert">
                      {copy.routeEditWarning}
                    </p>
                    </VSection>
                  </VSurface>
                ) : null}
                {routePreview ? (
                  <VStateSurface
                    tone={routePreview.routeChanged ? "unavailable" : "info"}
                    title={routePreview.routeChanged ? copy.routeConfirmChangedTitle : copy.routeConfirmUnchangedTitle}
                    facts={routePreview.impactedRefs.map((impact, index) => ({
                      key: impact.modelRef ?? String(index),
                      label: impact.modelRef ?? routePreview.modelRefs[index] ?? "modelRef",
                      value: `${impact.liveReferenceCount ?? 0}${copy.routeReferenceCountUnit}`,
                    }))}
                    actions={(
                      <VActionGroup ariaLabel={copy.routeConfirmActionsAria}>
                        <VButton onPress={() => {
                          setRoutePreview(null);
                          setProviderActionFeedback(null);
                        }}>{copy.cancel}</VButton>
                        <VButton
                          variant="danger"
                          isDisabled={!routePreview.routeChanged || !routePreview.routePreviewToken || Boolean(busyAction)}
                          onPress={() => {
                            void handleApplyProviderRoutePreview();
                          }}
                        >
                          {providerActionFeedback?.kind === "route" && providerActionFeedback.phase === "busy"
                            ? copy.routeApplyPending
                            : copy.routeConfirmAction}
                        </VButton>
                      </VActionGroup>
                    )}
                  >
                    {copy.routeConfirmBody}
                  </VStateSurface>
                ) : null}
                  </> : undefined}
                  onCancelRoute={clearProviderRouteEditState}
                  rows={providerRows}
                  selectedProviderId={selectedProviderId}
                  selectedTab={selectedProviderTab}
                  disabled={structuredActionsDisabled || Boolean(busyAction)}
                  activeCredentialProviderId={providerCredentialEditId}
                  credentialValue={providerCredentialValue}
                  activeRouteProviderId={routeEditProviderId}
                  contextWindowDraft={contextWindowDraft?.providerId === selectedProviderId
                    ? contextWindowDraft.value
                    : String(providerRows.find((row) => row.providerId === selectedProviderId)?.contextWindow ?? "")}
                  onContextWindowDraftChange={handleContextWindowDraftChange}
                  imageCapabilityBusy={busyAction === copy.imageCapabilityCheckPending}
                  actionFeedback={providerActionFeedback}
                  liveReferenceCountByModelRef={liveReferenceCountByModelRef}
                  hasPendingApply={hasPendingApply}
                  canSaveConfig={canSaveConfig}
                  saveBusy={busyAction === copy.applying}
                  onSaveExternal={() => {
                    void handleApply();
                  }}
                  onAddConnection={() => {
                    if (providerQuickSetupState.phase === "success") dispatchProviderQuickSetup({ type: "reset" });
                    setProviderShowMore(false);
                    setProviderConnecting(true);
                  }}
                  onSelectProvider={handleSelectProvider}
                  onSelectTab={setSelectedProviderTab}
                  onDiscover={(providerId) => {
                    void handleDiscoverProvider(providerId).catch(() => undefined);
                  }}
                  onEditCredential={handleEditProviderCredential}
                  onCredentialValueChange={setProviderCredentialValue}
                  onCancelCredential={clearProviderCredentialDraftState}
                  onSaveCredential={(providerId) => {
                    void handleUpdateProviderCredential(providerId);
                  }}
                  onSaveContextWindow={(providerId, contextWindow) => {
                    void handleUpdateProviderContextWindow(providerId, contextWindow);
                  }}
                  onEditRoute={handleEditProviderRoute}
                  onPin={(providerId, models) => {
                    void handlePinProviderModels(providerId, models).then((pinned) => {
                      if (pinned) {
                        void persistImmediateDraft(copy.applying);
                      }
                    });
                  }}
                  onUnpin={(modelRef) => {
                    void handleUnpinProviderModel(modelRef);
                  }}
                  onTestModel={(modelRef) => {
                    try {
                      const edits = modelEditorDrafts[modelRef];
                      const snapshot = edits ? foldModelEditorDrafts(requireDraft(), { [modelRef]: edits }) : requireDraft();
                      void handleTestProviderModel(modelRef, snapshot);
                    } catch (error) { markError(error); }
                  }}
                  onProbeImageInput={(modelRef) => {
                    void handleCheckModelImageCapabilities([modelRef]);
                  }}
                  onDeleteProvider={(providerId) => {
                    void handleDeleteProvider(providerId);
                  }}
                  onToggleEnabled={(providerId, enabled) => {
                    void handleSaveProviderEnabled(providerId, enabled);
                  }}
                  onToggleModelEnabled={(modelRef, enabled) => { void handleSaveModelEnabled(modelRef, enabled); }}
                  onUpdateModel={(providerId, modelKey, edits) => {
                    // Wave 3 governance path B: whitelist-gated entry edit,
                    // draft-only until「保存到外部配置」.
                    void handleUpdatePinnedModel(`${providerId}/${modelKey}`, edits);
                  }}
                  modelUpdateBusy={busyAction === copy.actionModelUpdateBusy}
                />
                  </>
                ) : null}
                {providerShowMore ? (
                  <>
                <ConfigProviderWizard
                  copy={copy}
                  state={providerWizardState}
                  templates={providerPresetOptions}
                  disabled={structuredActionsDisabled}
                  busyLabel={busyAction}
                  onChange={dispatchProviderWizard}
                  onSuggestProviderId={handleSuggestProviderId}
                  onCreateProvider={handleCreateProvider}
                  onDiscover={handleDiscoverProvider}
                  onPin={async (providerId, models) => {
                    const pinned = await handlePinProviderModels(providerId, models);
                    if (!pinned) throw new Error(copy.wizardPinFailed);
                    if (!await persistImmediateDraft(copy.applying)) throw new Error(copy.quickSetupPartialSaveMessage);
                  }}
                />
                {!modelConnectionOnly && workspace.modelAliasUsage.totalLiveReferenceCount > 0 ? <ConfigModelMigrationPanel
                  copy={copy}
                  schemaVersion={2}
                  preview={null}
                  aliasUsageCount={workspace.modelAliasUsage.totalLiveReferenceCount}
                  busy={Boolean(busyAction)}
                  onPreview={() => undefined}
                  onApply={() => undefined}
                /> : null}
                  </>
                ) : null}
              </>
            ) : modelConnectionOnly ? (
              <VStateSurface tone="unavailable" title={copy.legacyModelsTitle}>
                {copy.legacyModelsHint}
              </VStateSurface>
            ) : (
              <ConfigModelMigrationPanel
                copy={copy}
                schemaVersion={1}
                preview={migrationPreview}
                aliasUsageCount={workspace.modelAliasUsage.totalLiveReferenceCount}
                busy={Boolean(busyAction)}
                onPreview={(artifactResolutions) => {
                  void handlePreviewMigration(artifactResolutions);
                }}
                onApply={(previewId, previewBaseHash) => {
                  void handleApplyMigration(previewId, previewBaseHash);
                }}
              />
            )}
            {providerActionError && !providerConnecting ? <p className={styles.noticeError} role="alert">{providerActionError}</p> : null}
            </div>
            <div className={styles.modelUsageView} hidden={modelSettingsView !== "usage"}>
            {workspace.schemaVersion === 2 ? <ConfigDecisionModelsPanel
              key={decisionEditorGeneration}
              onPendingChange={setHasPendingDecisionInput}
              models={readDecisionModelMap(asRecord(draftConfig.llm).decision_models)}
              handoffModelId={getString(asRecord(draftConfig.llm).decision_handoff_model_id)}
              presets={workspace.decisionModelPresets ?? []}
              disabled={structuredActionsDisabled || Boolean(busyAction)}
              lang={currentLanguage}
              savedModels={readDecisionModelMap(asRecord(baseConfig?.llm).decision_models)}
              savedHandoffModelId={getString(asRecord(baseConfig?.llm).decision_handoff_model_id)}
              onToggleEnabled={handleDecisionModelToggle}
              onSelectHandoff={handleDecisionHandoff}
              onCommit={(nextModels, nextHandoff) => {
                void updateSimpleDraft((next) => {
                  const llm = { ...asRecord(next.llm) };
                  llm.decision_models = nextModels;
                  llm.decision_handoff_model_id = nextHandoff;
                  next.llm = llm;
                });
              }}
            /> : null}
            </div>
          </div>
        ) : null}

        {!showingSettingsIndex && activePage?.id === "tooling-git" ? (
          <VSurface as="section" className={styles.toolingMetaPanel} padding="compact" tone="row">
            <VStatusStrip
              aria-label={copy.developerModeReadonly}
              items={[
                { label: copy.runtimeProfile, value: workspace.runtimeProfile, tone: "info" },
                { label: copy.defaultMode, value: workspace.defaultMode },
                { label: copy.defaultRoute, value: workspace.defaultRoute },
                { label: copy.intakeMode, value: intakeLabel(asRecord(draftConfig.evolution).intake_mode as string) },
                { label: copy.developerModeReadonly, value: developerModeReadonlyLabel },
              ]}
            />
            <VButton
              type="button"
              className={styles.actionButton}
              isDisabled={Boolean(busyAction)}
              title={copy.openEnvironmentHint}
              onClick={() => {
                void handleOpenEnvironment();
              }}
            >
              {busyAction === copy.openEnvironmentPending ? copy.openEnvironmentPending : copy.openEnvironment}
            </VButton>
          </VSurface>
        ) : null}

        {isSectionVisible("shortcuts") ? (
          <VSection id="config-shortcuts" tabIndex={-1} title={copy.shortcutsTitle}
            className={styles.sectionSurface} headerClassName={styles.sectionHeader}>
            <ConfigShortcutsPanel lang={currentLanguage} copy={copy} />
          </VSection>
        ) : null}

        {isSectionVisible("health-diagnostics") ? (
          <>
            <ConfigFeatureDecisionPanel
              snapshot={workspace.featureDecisions}
              lang={currentLanguage}
            />
            <ConfigHealthDiagnosticsPanel
              diagnostics={healthDiagnosticsQuery.data}
              loading={healthDiagnosticsQuery.isLoading || healthDiagnosticsQuery.isFetching}
              lang={currentLanguage}
              copy={copy}
              onRefresh={() => {
                void healthDiagnosticsQuery.refetch();
              }}
            />
          </>
        ) : null}

        {showingSettingsIndex || (workspace.schemaVersion === 2 && isSectionVisible("models")) ? null : activeEditorSections.map((section) => (
          <Fragment key={section.id}>
            <ConfigSectionEditor
              inlineEditing
              section={section}
              value={getConfigValueAtPath(draftConfig, section.path)}
              metaMap={editorMeta}
              lang={currentLanguage}
              copy={copy}
              disabled={structuredActionsDisabled}
              uiState={sectionUiState[section.id] ?? defaultSectionUiState(section.id)}
              onUiStateChange={updateSectionUiState}
              onSaveSection={saveConfigSection}
              onImmediateFieldChange={handleImmediateFieldChange}
              onRetryImmediateField={retryImmediateField}
              onLanguageChange={(next) => {
                void handleUiLanguageChange(next);
              }}
              immediateFieldStatus={immediateFieldStatus}
              onAvatarImageUpload={handleAvatarImageUpload}
              onThemeBackgroundImageUpload={handleThemeBackgroundImageUpload}
              highlightFieldPath={fieldHighlight?.path ?? ""}
              saveError={sectionSaveErrors[section.path] ?? ""}
            />
            {section.id === "ui" ? (
              // 界面字号：--vui-font-base 的本地偏好控制行（不进 config.toml），
              // 渲染在「界面外观」分区卡片之后，沿用 VSettingsRow 组卡先例。
              <VSettingsGroupCard testId="config-ui-font-settings">
                <ConfigAppearancePreferences copy={copy} />
              </VSettingsGroupCard>
            ) : null}
          </Fragment>
        ))}

        {isSectionVisible("draft") ? (
          <ConfigDraftPanel
            copy={copy}
            eyebrow={sectionTitle("draft", copy.draftTitle)}
            configPath={workspace.configPath}
            rawToml={workspace.rawToml}
            jsonText={jsonText}
            hasEditorChanges={hasEditorChanges}
            canCheckCurrentChanges={canCheckCurrentChanges}
            canRestoreEditorText={canRestoreEditorText}
            onValidateEditorDraft={() => {
              void handleValidateEditorDraft();
            }}
            onRestoreEditorText={restoreEditorText}
            onJsonTextChange={setJsonText}
          />
        ) : null}

        {isSectionVisible("diagnostics") ? (
          <ConfigDiagnosisPanel
            diagnosis={workspace.diagnosis}
            copy={copy}
            repairableProviderIds={providerRows.map((row) => row.providerId)}
            onRepairProvider={handleRepairProviderCredential}
          />
        ) : null}
        </Suspense>
        </div>
      </VSettingsFormPage>
        )}
      />
    </div>
  );
}
