import {
  vuiControlPillClass,
  vuiControlQuietClass,
} from "../design/vuiChromeRecipes";

import {
  vuiFlatPanelClass,
  vuiOpaqueRowClass,
  vuiRailFillClass,
  vuiStateCoolInfoClass,
  vuiStateDangerSoftClass,
  vuiStateSelectedRowClass,
  vuiStateSelectedOpaqueRowClass,
} from "../design/vuiSurfaceRecipes";

const panelSurface =
  `${vuiFlatPanelClass} p-2`;
const rowSurface =
  `${vuiOpaqueRowClass} p-2`;
const buttonBase =
  `${vuiControlQuietClass}`;
const pillBase =
  `${vuiControlPillClass}`;
const activeTone =
  `${vuiStateSelectedRowClass}`;
const errorTone =
  `${vuiStateDangerSoftClass}`;
const warningTone =
  "border-[color-mix(in_srgb,var(--state-warning)_36%,transparent)] bg-[color-mix(in_srgb,var(--state-warning)_10%,transparent)] text-[var(--state-warning)]";
const successTone =
  "border-[color-mix(in_srgb,var(--state-success)_32%,transparent)] bg-[color-mix(in_srgb,var(--state-success)_9%,transparent)] text-[var(--state-success)]";
const scrollStack = "grid min-h-0 content-start gap-1.5 overflow-auto";

const styles = {
  disclosedPath: "break-all",
  disclosureSummary: "cursor-pointer",
  collapseHeaderRow: "flex w-full min-w-0 items-start gap-2",
  collapseHeaderTitle: "min-w-0 flex-1",
  collapseHeaderActions: "flex shrink-0 items-center",
  copyButton:
    `copyButton min-w-0 ${buttonBase} [font-size:var(--vui-font-sm)] leading-[var(--vui-line-readable)]`,
  deleteButton:
    `deleteButton min-w-0 ${buttonBase} ${errorTone}`,
  diagnosticHintGrid:
    "diagnosticHintGrid min-w-0 grid gap-2 grid-cols-[repeat(auto-fit,minmax(9rem,1fr))] [font-size:var(--vui-font-xs)] leading-tight text-[var(--fg-tertiary)]",
  diagnosticMetricGrid:
    "diagnosticMetricGrid min-w-0 grid gap-2 grid-cols-[repeat(auto-fit,minmax(9rem,1fr))]",
  diagnosticPill:
    `diagnosticPill min-w-0 ${pillBase}`,
  diagnosticPillError:
    `diagnosticPillError min-w-0 ${vuiStateDangerSoftClass}`,
  diagnosticPillInfo:
    `diagnosticPillInfo min-w-0 ${vuiStateCoolInfoClass}`,
  diagnosticPillWarning:
    "diagnosticPillWarning min-w-0 border-[color-mix(in_srgb,var(--state-warning)_36%,transparent)] bg-[color-mix(in_srgb,var(--state-warning)_10%,transparent)] text-[var(--state-warning)]",
  diagnosticsHeader:
    "diagnosticsHeader min-w-0 flex flex-wrap items-center gap-1.5",
  diagnosticsPanel:
    `diagnosticsPanel min-w-0 ${panelSurface}`,
  diagnosticsSummary:
    `diagnosticsSummary min-w-0 ${panelSurface}`,
  emptySurface:
    `emptySurface min-w-0 ${panelSurface} [font-size:var(--vui-font-xs)] leading-tight text-[var(--fg-tertiary)]`,
  filterTabs: "filterTabs inline-grid w-fit max-w-full min-w-0 gap-0",
  filterTabsList:
    "filterTabsList inline-flex w-fit max-w-full flex-wrap items-center gap-1.5 border-0 bg-transparent p-0",
  filterTabsTrigger:
    `filterTabsTrigger min-w-0 ${buttonBase} ` +
    "data-[state=active]:border-[color-mix(in_srgb,var(--accent-cool)_34%,transparent)] " +
    "data-[state=active]:bg-[color-mix(in_srgb,var(--accent-cool)_10%,var(--vui-surface-row))] " +
    "data-[state=active]:text-[var(--accent-cool)]",
  filterTabLabel: "inline-flex min-w-0 items-center gap-1.5",
  timelineFilterStack: "timelineFilterStack min-w-0 grid content-start gap-1.5 justify-items-end",
  // Legacy aliases for style geometry contracts.
  filterButton:
    `filterButton min-w-0 ${buttonBase}`,
  filterButtonActive:
    `filterButtonActive min-w-0 ${activeTone}`,
  filterGroup:
    "filterGroup min-w-0",
  logPreviewStack:
    `logPreviewStack min-w-0 ${panelSurface} font-mono [font-size:var(--vui-font-xs)]`,
  metaPill:
    `metaPill min-w-0 flex flex-wrap ${pillBase}`,
  notice:
    `notice min-w-0 ${panelSurface}`,
  noticeError:
    `noticeError min-w-0 ${panelSurface} ${errorTone}`,
  noticeSuccess:
    `noticeSuccess min-w-0 ${panelSurface} ${successTone}`,
  packageClusterItem:
    `packageClusterItem min-w-0 grid justify-items-start gap-1 ${rowSurface} [overflow-wrap:anywhere]`,
  packageClusterList:
    `packageClusterList min-w-0 ${scrollStack}`,
  packageClusterRefs:
    "packageClusterRefs min-w-0 flex flex-wrap gap-1",
  packageDiagnosisDetails:
    "packageDiagnosisDetails min-w-0 border-t border-vui-border-subtle pt-2",
  packageDiagnosisFoldout:
    "packageDiagnosisFoldout min-w-0 grid gap-3 pt-2",
  packageDiagnosisFoldoutSection:
    "packageDiagnosisFoldoutSection min-w-0 grid gap-1",
  packageDiagnosisGrid:
    "packageDiagnosisGrid min-w-0 grid gap-3 grid-cols-[repeat(auto-fit,minmax(min(100%,12rem),1fr))] [font-size:var(--vui-font-sm)] text-[var(--fg-secondary)] [&>article]:grid [&>article]:content-start [&>article]:gap-1 [&>article]:[overflow-wrap:anywhere] [&_strong]:text-[var(--fg-primary)]",
  packageDiagnosisHeader:
    "packageDiagnosisHeader min-w-0 flex flex-wrap items-center gap-1.5",
  packageDiagnosisInlineMetrics:
    "packageDiagnosisInlineMetrics min-w-0 flex flex-wrap gap-x-2 gap-y-1 [font-size:var(--vui-font-xs)] text-[var(--fg-secondary)]",
  packageDiagnosisPanel:
    "packageDiagnosisPanel min-w-0 grid gap-3 border-y border-vui-border-subtle py-3",
  diagnosisNote: "min-w-0 text-vui-micro-13 text-vui-fg-secondary [&>summary]:cursor-pointer [&>summary]:w-fit",
  packageDiagnosisSummary:
    "packageDiagnosisSummary min-w-0 [overflow-wrap:anywhere] [font-size:var(--vui-font-sm)] leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]",
  packageDiagnosisSummaryRow:
    "packageDiagnosisSummaryRow min-w-0 cursor-pointer [font-size:var(--vui-font-sm)] leading-[var(--vui-line-readable)]",
  packageDiagnosisSummaryText:
    "packageDiagnosisSummaryText mr-2 font-semibold text-[var(--fg-primary)]",
  packageEvidencePaths:
    "packageEvidencePaths min-w-0 grid gap-1 [font-size:var(--vui-font-sm)] text-[var(--fg-secondary)]",
  packageEvidencePathList:
    "packageEvidencePathList min-w-0 flex flex-wrap gap-1",
  packageIssueStateStrip:
    "packageIssueStateStrip min-w-0 flex flex-wrap items-center gap-x-4 gap-y-1 [font-size:var(--vui-font-xs)] text-[var(--fg-secondary)] [&_strong]:tabular-nums [&_strong]:text-[var(--fg-primary)]",
  packageKeyEntries:
    "packageKeyEntries min-w-0 grid justify-items-start gap-1",
  packageKeyEntryButton:
    `packageKeyEntryButton min-w-0 ${buttonBase}`,
  packageList:
    `packageList min-w-0 ${scrollStack}`,
  packagePathButton:
    "packagePathButton min-w-0 inline-flex justify-start !gap-1.5 whitespace-normal text-left [overflow-wrap:anywhere] [font-size:var(--vui-font-xs)]",
  packagePrimaryCluster:
    `packagePrimaryCluster min-w-0 grid gap-1 rounded-[var(--radius-control)] bg-vui-surface-row p-2 [overflow-wrap:anywhere] [font-size:var(--vui-font-sm)] text-[var(--fg-secondary)] [&>strong]:text-[var(--fg-primary)]`,
  packageReadingOrder:
    "packageReadingOrder min-w-0 flex flex-wrap gap-x-3 gap-y-1 [overflow-wrap:anywhere] [font-size:var(--vui-font-xs)] text-[var(--fg-secondary)]",
  packageSection:
    "packageSection min-w-0",
  packageSectionEmpty:
    "packageSectionEmpty min-w-0 [font-size:var(--vui-font-xs)] leading-tight text-[var(--fg-tertiary)]",
  packageSectionHeader:
    "packageSectionHeader min-w-0 flex flex-wrap items-center gap-1.5",
  packageSectionList:
    `packageSectionList min-w-0 ${scrollStack}`,
  packageSelectButton:
    "packageSelectButton shrink-0",
  packageSelectButtonActive:
    `packageSelectButtonActive ${activeTone}`,
  packageWorkRunHeader:
    "packageWorkRunHeader min-w-0 flex flex-wrap items-center gap-1.5",
  packageWorkRunItem:
    `packageWorkRunItem min-w-0 ${rowSurface}`,
  packageWorkRunList:
    `packageWorkRunList min-w-0 ${scrollStack}`,
  packageWorkRunMetricStrip:
    "packageWorkRunMetricStrip min-w-0 flex flex-wrap items-center gap-1.5",
  packageWorkRunPanel:
    "packageWorkRunPanel min-w-0 grid gap-1.5 [font-size:var(--vui-font-sm)] text-[var(--fg-secondary)]",
  packageWorkRunPathButton:
    `packageWorkRunPathButton min-w-0 ${buttonBase} font-mono`,
  paneCollapsed:
    "paneCollapsed min-w-0 invisible overflow-hidden p-0 border-0",
  headerCollapseButton:
    "max-[900px]:!hidden",
  panelSearch:
    "panelSearch min-w-0",
  panelSearchInput:
    "panelSearchInput min-w-0 w-full",
  panelState:
    `panelState min-w-0 ${panelSurface}`,
  previewActions:
    "previewActions min-w-0",
  previewPane:
    `previewPane min-w-0 ${vuiFlatPanelClass} grid min-h-0 content-start overflow-auto p-3`,
  rawFileButton:
    `rawFileButton min-w-0 ${buttonBase}`,
  rawFileButtonActive:
    `rawFileButtonActive min-w-0 ${activeTone}`,
  rawFileTabs:
    "rawFileTabs min-w-0",
  resizableLayout:
    "resizableLayout min-w-0 max-w-full grid h-full min-h-0 gap-2 p-2 !grid grid-cols-[var(--pane-w-sidebar)_auto_minmax(0,1fr)] grid-rows-[minmax(0,1fr)] overflow-hidden overflow-x-hidden max-[900px]:grid-cols-[minmax(0,1fr)] max-[900px]:!grid-rows-[minmax(336px,54vh)_minmax(420px,70vh)] max-[900px]:!overflow-y-auto max-[760px]:!h-auto max-[760px]:!overflow-y-visible",
  // Shared PaneCollapseHandle owns the visual rule (Wave 4C+).
  resizeHandle:
    "resizeHandle min-w-0 max-[900px]:hidden",
  sceneCard:
    `sceneCard min-w-0 ${vuiOpaqueRowClass} p-1`,
  sceneCardActive:
    `sceneCardActive ${vuiStateSelectedOpaqueRowClass}`,
  sceneCardButton:
    "sceneCardButton !min-w-0 !w-full !h-auto !grid grid-cols-1 justify-items-start !gap-1.5 !whitespace-normal !px-1.5 !py-2 !text-left [overflow-wrap:anywhere]",
  sceneCardTitle:
    "sceneCardTitle min-w-0 [font-size:var(--vui-font-sm)] font-semibold text-[var(--fg-primary)]",
  sceneCardHeaderRow:
    `sceneCardHeaderRow min-w-0 ${rowSurface} flex flex-wrap items-center gap-1.5`,
  sceneCardMeta:
    "sceneCardMeta min-w-0 flex flex-wrap gap-x-3 gap-y-1 [&>time]:basis-full [font-size:var(--vui-font-xs)] tabular-nums text-[var(--fg-secondary)]",
  sceneCardStatusGroup:
    "sceneCardStatusGroup min-w-0 flex flex-wrap items-center gap-1",
  sceneCardSummary:
    "sceneCardSummary min-w-0 [font-size:var(--vui-font-xs)] text-[var(--fg-secondary)]",
  sceneCardTop:
    "sceneCardTop min-w-0 grid grid-cols-[auto_minmax(0,1fr)] items-start gap-1",
  sceneDetailHeaderCompact:
    "sceneDetailHeaderCompact min-w-0 flex flex-wrap items-start justify-between gap-2",
  sceneDetailSummary:
    "sceneDetailSummary min-w-0 [font-size:var(--vui-font-sm)] text-[var(--fg-secondary)]",
  sceneDetailSurface:
    "sceneDetailSurface min-w-0 grid content-start gap-3",
  sceneDetailTitle:
    "sceneDetailTitle min-w-0 [overflow-wrap:anywhere] [font-size:var(--vui-font-title)] font-semibold leading-tight text-[var(--fg-primary)]",
  sceneEvidenceStrip:
    "sceneEvidenceStrip min-w-0 flex flex-wrap items-center gap-x-4 gap-y-1 [font-size:var(--vui-font-xs)] text-[var(--fg-secondary)] [&_strong]:tabular-nums [&_strong]:text-[var(--fg-primary)]",
  sceneFact:
    "sceneFact min-w-0 inline-flex flex-wrap items-baseline gap-x-1.5 tabular-nums [&>span:first-child]:text-[var(--fg-tertiary)]",
  sceneHeaderControls:
    "sceneHeaderControls min-w-0 flex flex-wrap items-center gap-1.5",
  sceneIdentityBlock:
    "sceneIdentityBlock min-w-0 grid flex-1 basis-52 gap-2",
  sceneInfoCard:
    "sceneInfoCard min-w-0 grid content-start gap-2 border-t border-vui-border-subtle pt-2",
  sceneInfoGrid:
    "sceneInfoGrid min-w-0 grid gap-3 grid-cols-[repeat(auto-fit,minmax(min(100%,16rem),1fr))]",
  sceneIssueBadge:
    `sceneIssueBadge min-w-0 ${vuiControlPillClass}`,
  sceneIssueBadgeError:
    `sceneIssueBadgeError min-w-0 ${vuiStateDangerSoftClass}`,
  sceneIssueBadgeWarning:
    "sceneIssueBadgeWarning min-w-0 border-[color-mix(in_srgb,var(--state-warning)_36%,transparent)] bg-[color-mix(in_srgb,var(--state-warning)_10%,transparent)] text-[var(--state-warning)]",
  sceneQuickFacts:
    "sceneQuickFacts min-w-0 flex flex-wrap items-center gap-x-3 gap-y-1 [font-size:var(--vui-font-sm)] text-[var(--fg-secondary)]",
  sceneRawHeader:
    "sceneRawHeader min-w-0 flex flex-wrap items-center gap-1.5",
  sceneRawPreview:
    `sceneRawPreview min-w-0 ${panelSurface}`,
  sceneTechnicalDetails:
    "sceneTechnicalDetails min-w-0 [font-size:var(--vui-font-sm)] text-[var(--fg-secondary)] [&>summary]:cursor-pointer",
  sceneTechnicalGrid:
    "sceneTechnicalGrid min-w-0 grid gap-2 pt-2 grid-cols-[repeat(auto-fit,minmax(min(100%,11rem),1fr))] [&>span]:grid [&>span]:content-start [&>span]:gap-0.5 [&>span]:[overflow-wrap:anywhere]",
  sectionTitle:
    "sectionTitle min-w-0 [font-size:var(--vui-font-sm)] font-semibold text-[var(--fg-primary)]",
  selectionActions:
    "selectionActions min-w-0 flex flex-wrap items-center gap-1.5",
  selectionPill:
    `selectionPill min-w-0 ${vuiControlPillClass}`,
  selectionToolbar:
    "selectionToolbar min-w-0 flex flex-wrap items-center gap-1.5",
  sidebar:
    `sidebar min-w-0 grid min-h-0 grid-rows-[auto_auto_minmax(0,1fr)] gap-2 overflow-hidden ${vuiRailFillClass}`,
  sidebarEyebrow:
    "sidebarEyebrow min-w-0 [font-size:var(--vui-font-xs)] leading-tight text-[var(--fg-tertiary)]",
  sidebarHeader:
    "sidebarHeader min-w-0 grid gap-2",
  sidebarPath:
    "sidebarPath min-w-0 [overflow-wrap:anywhere] font-mono [font-size:var(--vui-font-xs)] text-[var(--fg-secondary)]",
  sidebarTitle:
    "sidebarTitle min-w-0 [font-size:var(--vui-font-title)] font-semibold leading-tight text-[var(--fg-primary)]",
  startupTraceHeader:
    "startupTraceHeader min-w-0 cursor-pointer [font-size:var(--vui-font-sm)] text-[var(--fg-secondary)] [&>strong]:text-[var(--fg-primary)]",
  startupTracePanel:
    "startupTracePanel min-w-0 border-t border-vui-border-subtle pt-2",
  startupTraceStep:
    "startupTraceStep min-w-0",
  startupTraceStepMissing:
    "startupTraceStepMissing min-w-0",
  startupTraceSteps:
    "startupTraceSteps min-w-0 flex flex-wrap gap-1 pt-1",
  timelineCode:
    "timelineCode min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto font-mono [font-size:var(--vui-font-xs)]",
  timelineField:
    "timelineField min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto gap-1 [font-size:var(--vui-font-xs)] text-[var(--fg-secondary)] [&_input]:min-h-[var(--vui-control-height-sm)] [&_select]:min-h-[var(--vui-control-height-sm)] [&_textarea]:min-h-20 [&_input]:w-full [&_select]:w-full [&_textarea]:w-full",
  timelineFields:
    "timelineFields min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto",
  timelineHeader:
    "timelineHeader min-w-0 flex flex-wrap items-center gap-1.5 grid min-h-0 content-start overflow-auto",
  timelineItem:
    `timelineItem min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto ${rowSurface}`,
  timelineItemError:
    `timelineItemError min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto ${rowSurface} ${errorTone}`,
  timelineItemWarning:
    `timelineItemWarning min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto ${rowSurface} ${warningTone}`,
  timelineItemUserAction:
    `timelineItemUserAction min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto ${rowSurface} ${vuiStateCoolInfoClass}`,
  timelineList:
    "timelineList min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto",
  timelineMessage:
    "timelineMessage min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto [font-size:var(--vui-font-sm)] leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]",
  timelineRawRefs:
    "timelineRawRefs min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto",
  toolbarButton:
    `toolbarButton min-w-0 flex flex-wrap items-center ${buttonBase}`,
} as const;

export default styles;
