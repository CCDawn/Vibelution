/**
 * R2-r: shell surface bags + research surfaces + page returns.
 */
import type { ReactNode } from "react";
import { useEffect, useMemo, useState } from "react";
import { buildTeamsWorkbenchResearchSurfacesFromBag } from "./buildTeamsWorkbenchResearchSurfacesFromBag";
import { renderTeamsWorkbenchCanvasPage } from "./renderTeamsWorkbenchCanvasPage";
import { renderTeamsWorkbenchBoardPage } from "./renderTeamsWorkbenchBoardPage";
import { TeamResearchProgress } from "./TeamResearchProgress";
import { renderTeamsWorkspaceBoardPage } from "./TeamsWorkspaceBoardPage";
import {
  TEAMS_BOARD_INSPECTOR_PANE,
  TEAMS_LAYOUT_ID,
  TEAMS_RAIL_PANE,
  nodeTone,
  roleBadgeTone,
  teamsWorkbenchStyles as styles,
  workflowIngestionToneBound,
  workflowQualityToneBound,
} from "./teamsWorkbenchChrome";
import { formatTime } from "./source-collection/presentationModel";
import { EMPTY_SOURCE_COLLECTION_DISPLAY_STATE } from "./source-collection/runModel";
import { researchStageStartFeedbackText as researchStageStartFeedbackTextFn } from "./teamRouteShellModel";
import { buildTeamsShellSurfaceModel } from "./teamsShellSurfaceModel";
import { TeamsLoadingShell } from "./TeamsLoadingShell";
import { buildTeamWorkflowCandidatePreviewItems } from "./buildTeamWorkflowCandidatePreviewItems";
import { buildSourceCollectionOverviewBag } from "./buildSourceCollectionOverviewBag";
import {
  renderTeamsShellGate,
  renderTeamsShellRail,
  renderTeamsShellToolbar,
  renderTeamsTeamSwitcher,
} from "./renderTeamsShellFrame";
import { ResearchStageNav } from "./ResearchStageNav";
import { ResearchProjectSwitcher } from "./research-projects/ResearchProjectSwitcher";
import { buildResearchBoardColumns } from "./researchBoardModel";
import {
  researchPrimaryActionDetail,
  researchPrimaryActionLabel,
  resolveResearchAdvanceAction,
  resolveResearchPrimaryAction,
  resolveResearchStageHandoff,
  resolveResearchStageUnlock,
} from "./researchPrimaryActionModel";
import { shouldShowResearchWorkflowPanel } from "./teamShellModel";
import {
  teamShellNodesFromCanvas,
  teamShellStagesFromBoardColumns,
} from "./teamShellStatusModel";
import { TeamCanvasReadOnlyInspector } from "./TeamCanvasReadOnlyInspector";
import { TeamNodeBindingPanel } from "./TeamNodeBindingPanel";
import { TeamSettingsToolbarAction } from "./TeamSettingsToolbarAction";
import { useTeamMemberSessionRecovery } from "./useTeamMemberSessionRecovery";
import { TeamMemberOperations } from "./TeamMemberOperations";
import { TeamConversationRail, teamMemberSessionId } from "./TeamConversationRail";
import {
  canonicalChallengeCupWorkspaceRouteForEffectiveTeam,
  isChallengeCupCanonicalizationTeamOwned,
  isChallengeCupWorkspaceCanonicalizationEligible,
  usesResearchProcessWorkspace,
} from "./researchWorkspaceModel";

// Foundation bag boundary: the 328-field workbench bag stays any until Phase 9+ foundation typing.
// eslint-disable-next-line @typescript-eslint/no-explicit-any
export function useTeamsWorkbenchShellPhase(d: any): ReactNode {
  const {
    effectiveTeamId,
    activeSourceCollectionResearchProjectId,
    researchWorkflowTeamSelected,
    researchProjectProgress,
    researchStagePhases,
    researchWorkspaceView,
    lang,
    selectedTeam,
    researchStageRoundStatus,
    teamWorkflowCandidates,
    teamWorkflowCandidatesQuery,
    teamWorkflowSourceQualityStatus,
    teamWorkflowSourceQualityStatusQuery,
    teamWorkflowCandidateGraphQuery,
    teamWorkflowKnowledgeIngestionStatusQuery,
    teamWorkflowPaperNoteChunkStatus,
    teamWorkflow,
    experimentPlanningStatusQuery,
    researchLoopTemplatesQuery,
    researchLoopStatusQuery,
    searchParams,
    navigate,
    sourceCollectionStandalone,
    selectResearchWorkspaceView,
    launchResearchStage,
    styles,
    teamWorkflowKnowledgeIngestionStatus,
    teamWorkflowCandidateGraph,
    knowledgeExpansionWorkflowTeamSelected,
    sourceCollectionStageReturnRoute,
    sourceCollectionStagePrimaryAgentBinding,
    openSourceCollectionStageAgentChat,
    workflowIngestionToneBound,
    experimentPlanningStatus,
    renderSourceCollectionStandalonePage,
    selectSourceCollectionStage,
    selectedTeamAssessSourceQualityPending,
    selectedTeamPlanPaperNoteChunksPending,
    selectedTeamRecordSourceCollectionOutputError,
    selectedTeamRecordSourceCollectionOutputResult,
    selectedTeamSourceQualityPending,
    selectedTeamStartSourceCollectionError,
    selectedTeamStartSourceCollectionResult,
    sourceCollectionAssignmentRunSummaryText,
    sourceCollectionBoardNextStepLabel,
    sourceCollectionCollectedCountLabel,
    sourceCollectionCollectedCountText,
    sourceCollectionCollectedRunSummaryText,
    sourceCollectionConsoleState,
    sourceCollectionConsoleStatusText,
    sourceCollectionDisplayState,
    sourceCollectionDownstreamOpenAssignmentCountText,
    sourceCollectionFindingStageCompact,
    sourceCollectionPhaseCloseGate,
    sourceCollectionPromptCacheMode,
    sourceCollectionPromptCacheStatus,
    sourceCollectionQueryCountText,
    sourceCollectionRunStatus,
    sourceCollectionSearchOpenAssignmentCountText,
    sourceCollectionStandaloneStageModules,
    sourceCollectionStepClassName,
    linkedChatRoomId,
    linkedChatRoomQuery,
    detail,
    teamBusEvents,
    validation,
    selectedTeamSyncPending,
    selectedTeamArchivePending,
    selectedTeamArchiveDisabledReason,
    selectedTeamStartRoundPending,
    selectedTeamStartRoundResult,
    selectedTeamStartRoundError,
    selectedTeamStopRoundPending,
    selectedTeamStopRoundError,
    selectedTeamMessagePending,
    selectedTeamMessageResult,
    selectedTeamMessageError,
    saveLabel,
    activeTeamMemberCount,
    conversationProjection,
    linkedRoomDetail,
    latestTeamRound,
    linkedRoomBusy,
    canStartTeamRound,
    communicationEdgeHint,
    communicationEdgeButtonLabel,
    teamWorkflowValidationSummary,
    teamWorkflowCandidateGraphLayout,
    teamWorkflowCoordinationStatus,
    teamWorkflowOfficialModelEvidenceStatus,
    researchProjectProgressQuery,
    researchPrimaryActionInput,
    researchPrimaryAction,
    researchAdvanceAction,
    researchStageHandoff,
    researchStageUnlock,
    teamsQuery,
    projectBusQuery,
    activeAgents,
    teams,
    visibleTeams,
    visibleTeamSummary,
    hasTeams,
    selectedNodeId,
    setSelectedNodeId,
    teamMessage,
    setTeamMessage,
    teamInterrupt,
    setTeamInterrupt,
    teamTaskTopic,
    setTeamTaskTopic,
    showCommunicationEdges,
    setShowCommunicationEdges,
    setResearchCanvasLayoutMode,
    teamShellMode,
    canvasFrameRef,
    teamDetailLoadMode,
    selectedTeamReference,
    teamDetailQuery,
    selectedTeamDetailLoading,
    challengeCupResearchTeamSelected,
    aiSearchScopeTeamSelected,
    sourceCollectionDraft,
    setSourceCollectionDraft,
    setSelectedSourceCollectionRunId,
    setSourceCollectionOutputDraft,
    activeSourceCollectionResearchProject,
    sourceCollectionRunsQuery,
    sourceCollectionRuns,
    selectedSourceCollectionRun,
    selectedSourceCollectionRunEffectiveId,
    sourceCollectionSelectedRunTopic,
    sourceCollectionSelectedRunQueryCount,
    sourceCollectionSummaryQuery,
    sourceCollectionAssignmentsQuery,
    researchCanvasReadOnly,
    teamCanvasQuery,
    canvas,
    hasWritableCanvas,
    organizationEdges,
    communicationEdges,
    researchCanvasAutoLayoutActive,
    displayCanvasNodes,
    visibleEdges,
    canvasViewportStyle,
    canvasFrameSize,
    setLockedCanvasViewportStyle,
    teamWorkflowQuery,
    researchStageRoundStatusQuery,
    teamWorkflowCoordinationStatusQuery,
    teamWorkflowOfficialModelEvidenceStatusQuery,
    teamWorkflowPaperNoteChunkStatusQuery,
    preferredExperimentMethod,
    setPreferredExperimentMethod,
    experimentMethodCatalogQuery,
    archiveTeamMutation,
    sendTeamMessageMutation,
    revokeTeamMessageMutation,
    syncTeamChatRoomMutation,
    startTeamRoundMutation,
    stopTeamRoundMutation,
    startSourceCollectionRunMutation,
    createExperimentPlanMutation,
    materializeEngineeringProxyHypothesisMutation,
    completeScientificHypothesisFromDesignMutation,
    reviewExperimentHypothesisMutation,
    createExperimentHypothesisRevisionMutation,
    freezeExperimentDesignMutation,
    resumeExperimentHypothesisMutation,
    registerExperimentBaselineArtifactMutation,
    runExperimentSmokeMutation,
    registerExperimentSmokeResultMutation,
    registerExperimentFullRunResultMutation,
    requestExperimentKnowledgeIngestionMutation,
    createResearchLoopMutation,
    recordResearchLoopEvidenceMutation,
    recordResearchLoopDecisionMutation,
    materializeResearchLoopIterationDesignMutation,
    executeSourceCollectionSearchMutation,
    assessSourceQualityMutation,
    planPaperNoteChunksMutation,
    selectTeamRecord,
    selectTeamShellMode,
    handleResearchPrimaryAction,
    handleResearchAdvanceAction,
    addNode,
    startNodeDrag,
    moveNodeDrag,
    finishNodeDrag,
    connectNodes,
    deleteSelectedEdge,
    relabelSelectedEdge,
    relabelSelectedNode,
    nodeTone,
    roleBadgeTone,
    TEAMS_BOARD_INSPECTOR_PANE,
    TEAMS_RAIL_PANE,
    scComposition,
    workflowQualityToneBound,
    TEAMS_LAYOUT_ID
  } = d;

  useEffect(() => {
    if (searchParams.get("teamConversationTeamId") === effectiveTeamId
      && ["group", "member", "canvas"].includes(searchParams.get("teamConversation") || "")) return;
    if (!challengeCupResearchTeamSelected || !effectiveTeamId) {
      return;
    }
    if (!isChallengeCupWorkspaceCanonicalizationEligible(searchParams.get("researchView"))) {
      return;
    }
    // URL focus is team-owned: while a switch to another team is in flight the
    // URL names the new team while selectedTeamId still resolves to the
    // challenge-cup team — canonicalizing here would snap the switch back.
    if (!isChallengeCupCanonicalizationTeamOwned(effectiveTeamId, searchParams)) {
      return;
    }
    // teamView / workflowWorkspace are live in-app navigation params (the
    // generic workspace model keeps both active): the team discussion and
    // records buttons write them after the detail query resolves, so
    // absorbing them as retired deep links would bounce the fresh navigation
    // straight back to the workflow shell.
    if (searchParams.has("teamView") || searchParams.has("workflowWorkspace")) {
      return;
    }
    const canonicalHref = canonicalChallengeCupWorkspaceRouteForEffectiveTeam(effectiveTeamId, searchParams);
    const currentHref = `/teams?${searchParams.toString()}`;
    if (canonicalHref !== currentHref) {
      navigate(canonicalHref, { replace: true });
    }
  }, [challengeCupResearchTeamSelected, effectiveTeamId, navigate, searchParams]);

  const resolvedSourceCollectionDisplayState =
    sourceCollectionDisplayState ?? EMPTY_SOURCE_COLLECTION_DISPLAY_STATE;

  const activeWorkflowItemCount = teamWorkflow?.activeWorkflowItems.length ?? 0;
  /** Shell mode owns left/right IA: board = full team workbench, canvas = org graph. */
  const teamConversationRequested = searchParams.get("teamConversationTeamId") === effectiveTeamId
    && ["group", "member"].includes(searchParams.get("teamConversation") || "");
  const teamCanvasRequested = searchParams.get("teamConversationTeamId") === effectiveTeamId
    && searchParams.get("teamConversation") === "canvas";
  const researchCanvasVisible = teamConversationRequested || teamCanvasRequested || (teamShellMode === "canvas" && !researchWorkflowTeamSelected);
  const suppressOuterTeamShellChrome = usesResearchProcessWorkspace(researchWorkspaceView, challengeCupResearchTeamSelected);
  // Board/Canvas page recipes own split geometry; rail + inspector widths persist via layoutId.
  const teamsRailResize = useMemo(
    () => ({
      sidebar: {
        id: TEAMS_RAIL_PANE.id,
        defaultWidth: TEAMS_RAIL_PANE.defaultWidth,
        minWidth: TEAMS_RAIL_PANE.minWidth,
        maxWidth: TEAMS_RAIL_PANE.maxWidth,
      },
      aside: {
        id: TEAMS_BOARD_INSPECTOR_PANE.id,
        defaultWidth: TEAMS_BOARD_INSPECTOR_PANE.defaultWidth,
        minWidth: TEAMS_BOARD_INSPECTOR_PANE.minWidth,
        maxWidth: TEAMS_BOARD_INSPECTOR_PANE.maxWidth,
      },
    }),
    [],
  );
  const shellSurface = buildTeamsShellSurfaceModel({
    lang,
    hasTeams,
    teamsPending: teamsQuery.isPending,
    teamsError: teamsQuery.isError,
    teamsData: teamsQuery.data,
    teamsErrorMessage: teamsQuery.error instanceof Error ? teamsQuery.error.message : "",
    effectiveTeamId,
    selectedTeamReference,
    selectedTeam,
    selectedTeamDetailLoading,
    selectedTeamDetailUnavailableBase: Boolean(
      effectiveTeamId && selectedTeamReference && !teamDetailQuery.data && teamDetailQuery.isError,
    ),
    researchWorkflowTeamSelected,
    researchCanvasVisible,
    researchCanvasReadOnly,
    teamDetailErrorMessage: teamDetailQuery.error instanceof Error ? teamDetailQuery.error.message : "",
    styles,
  });
  const {
    teamListInitialLoading,
    teamListUnavailable,
    showTeamInitialLoadingSurface,
    showTeamUnavailableSurface,
    selectedTeamDetailUnavailable,
    researchTeamDetailDegraded,
    showTeamLoadingSurface,
    showTeamDetailUnavailableSurface,
    teamUnavailableTitle,
    teamUnavailableMessage,
    teamUnavailableDetail,
    teamWorkspaceLoadingTitle,
    teamWorkspaceLoadingMessage,
    teamWorkspaceUnavailableTitle,
    teamWorkspaceUnavailableMessage,
    teamWorkspaceUnavailableDetail,
    teamContextMeta,
    teamSummaryUnavailableText,
    showNodeBindingPanel,
  } = shellSurface;

  const researchBoardColumns = useMemo(
    () => buildResearchBoardColumns({
      lang,
      phases: researchPrimaryActionInput.phases,
      sourceRunCount: researchPrimaryActionInput.sourceRunCount,
      sourceCandidateCount: researchPrimaryActionInput.sourceCandidateCount ?? 0,
      experimentDesignFrozen: researchPrimaryActionInput.experimentDesignFrozen,
      frozenDesignLabel: experimentPlanningStatus?.lifecycleProjection?.stage2?.activeDesignPlanId
        || (researchPrimaryActionInput.experimentDesignFrozen
          ? (lang === "zh" ? "冻结设计" : "Frozen design")
          : ""),
      bestCandidateId: experimentPlanningStatus?.lifecycleProjection?.stage3?.bestCandidateId || "",
      latestDiagnostic: experimentPlanningStatus?.lifecycleProjection?.stage3?.latestDiagnosticStatus?.status || "",
      sourceRunLabel: selectedSourceCollectionRun?.runId
        ? String(selectedSourceCollectionRun.runId).slice(0, 18)
        : "",
      knowledgeStatusLabel: resolvedSourceCollectionDisplayState.statusText || "",
    }),
    [
      experimentPlanningStatus?.lifecycleProjection?.stage2?.activeDesignPlanId,
      experimentPlanningStatus?.lifecycleProjection?.stage3?.bestCandidateId,
      experimentPlanningStatus?.lifecycleProjection?.stage3?.latestDiagnosticStatus?.status,
      lang,
      researchPrimaryActionInput,
      selectedSourceCollectionRun?.runId,
      resolvedSourceCollectionDisplayState.statusText,
    ],
  );

  // Team data resolves asynchronously, so every hook must run before a render
  // can leave through the loading gate, canvas, or standalone workspace.
  const [boardInspectorNarrow, setBoardInspectorNarrow] = useState(() =>
    typeof window === "undefined" || typeof window.matchMedia !== "function"
      ? false
      : !window.matchMedia("(min-width: 900px)").matches,
  );
  const [boardInspectorOverlayOpen, setBoardInspectorOverlayOpen] = useState(false);
  const toggleBoardInspectorOverlay = () => setBoardInspectorOverlayOpen((current) => !current);

  // Organization canvas authoring UI state (connect mode / edge + node label editing).
  const [canvasSelectedEdgeId, setCanvasSelectedEdgeId] = useState("");
  const [canvasConnectSourceNodeId, setCanvasConnectSourceNodeId] = useState("");
  const [canvasRenamingNodeId, setCanvasRenamingNodeId] = useState("");
  const [canvasEdgeLabelDraft, setCanvasEdgeLabelDraft] = useState("");
  const [canvasNodeRenameDraft, setCanvasNodeRenameDraft] = useState("");
  const [inspectorSelectionRevision, setInspectorSelectionRevision] = useState(0);
  const [teamSettingsOpen, setTeamSettingsOpen] = useState(false);
  const [teamSettingsMemberId, setTeamSettingsMemberId] = useState("");
  const [memberActionsRevision, setMemberActionsRevision] = useState(0);
  const recoverMemberSession = useTeamMemberSessionRecovery({team:selectedTeam,room:linkedRoomDetail ?? null,
    roomDataUpdatedAt: linkedChatRoomQuery.dataUpdatedAt,
    searchParams, replaceSearch: next => navigate(`/teams?${next.toString()}`, {replace:true})});
  useEffect(() => { setTeamSettingsOpen(false); setTeamSettingsMemberId(""); }, [effectiveTeamId]);

  useEffect(() => {
    setCanvasSelectedEdgeId("");
    setCanvasEdgeLabelDraft("");
    setCanvasConnectSourceNodeId("");
    setCanvasRenamingNodeId("");
    setCanvasNodeRenameDraft("");
  }, [effectiveTeamId]);

  useEffect(() => {
    if (!canvasConnectSourceNodeId && !canvasRenamingNodeId && !canvasSelectedEdgeId) {
      return;
    }
    const handleEscape = (event: KeyboardEvent) => {
      if (event.key !== "Escape") {
        return;
      }
      if (canvasConnectSourceNodeId) {
        setCanvasConnectSourceNodeId("");
        return;
      }
      if (canvasRenamingNodeId) {
        setCanvasRenamingNodeId("");
        return;
      }
      setCanvasSelectedEdgeId("");
      setCanvasEdgeLabelDraft("");
    };
    window.addEventListener("keydown", handleEscape);
    return () => window.removeEventListener("keydown", handleEscape);
  }, [canvasConnectSourceNodeId, canvasRenamingNodeId, canvasSelectedEdgeId]);

  const canvasAuthoring = {
    selectedEdgeId: canvasSelectedEdgeId,
    connectSourceNodeId: canvasConnectSourceNodeId,
    renamingNodeId: canvasRenamingNodeId,
    edgeLabelDraft: canvasEdgeLabelDraft,
    nodeRenameDraft: canvasNodeRenameDraft,
    onSelectEdge: (edgeId: string) => {
      const next = canvasSelectedEdgeId === edgeId ? "" : edgeId;
      setCanvasSelectedEdgeId(next);
      setCanvasEdgeLabelDraft(
        next ? (visibleEdges.find((edge: { id: string; label: string }) => edge.id === next)?.label ?? "") : "",
      );
    },
    onBeginConnect: () => {
      if (!selectedNodeId || !hasWritableCanvas) {
        return;
      }
      setCanvasSelectedEdgeId("");
      setCanvasEdgeLabelDraft("");
      setCanvasRenamingNodeId("");
      setCanvasConnectSourceNodeId(selectedNodeId);
    },
    onCancelConnect: () => setCanvasConnectSourceNodeId(""),
    onConnectNodes: (sourceNodeId: string, targetNodeId: string) => {
      connectNodes(sourceNodeId, targetNodeId);
      setCanvasConnectSourceNodeId("");
      // New edges default to communication type; keep them visible after a connect.
      setShowCommunicationEdges(true);
    },
    onDeleteEdge: (edgeId: string) => {
      deleteSelectedEdge(edgeId);
      setCanvasSelectedEdgeId("");
      setCanvasEdgeLabelDraft("");
    },
    onEdgeLabelDraftChange: (value: string) => setCanvasEdgeLabelDraft(value),
    onCommitEdgeLabel: () => {
      if (canvasSelectedEdgeId) {
        relabelSelectedEdge(canvasSelectedEdgeId, canvasEdgeLabelDraft);
      }
    },
    onBeginNodeRename: () => {
      if (canvasRenamingNodeId) {
        setCanvasRenamingNodeId("");
        return;
      }
      const node = displayCanvasNodes.find((item: { id: string; label: string }) => item.id === selectedNodeId);
      if (!node || !hasWritableCanvas) {
        return;
      }
      setCanvasSelectedEdgeId("");
      setCanvasEdgeLabelDraft("");
      setCanvasRenamingNodeId(node.id);
      setCanvasNodeRenameDraft(node.label);
    },
    onNodeRenameDraftChange: (value: string) => setCanvasNodeRenameDraft(value),
    onCommitNodeRename: () => {
      if (canvasRenamingNodeId) {
        relabelSelectedNode(canvasRenamingNodeId, canvasNodeRenameDraft);
      }
      setCanvasRenamingNodeId("");
    },
  };

  useEffect(() => {
    if (typeof window.matchMedia !== "function") {
      return;
    }
    const media = window.matchMedia("(min-width: 900px)");
    const syncNarrow = (event: MediaQueryListEvent) => {
      setBoardInspectorNarrow(!event.matches);
      if (event.matches) {
        setBoardInspectorOverlayOpen(false);
      }
    };
    media.addEventListener("change", syncNarrow);
    return () => media.removeEventListener("change", syncNarrow);
  }, []);

  useEffect(() => {
    if (!boardInspectorNarrow || !boardInspectorOverlayOpen) {
      return;
    }
    const handleEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setBoardInspectorOverlayOpen(false);
      }
    };
    window.addEventListener("keydown", handleEscape);
    return () => window.removeEventListener("keydown", handleEscape);
  }, [boardInspectorNarrow, boardInspectorOverlayOpen]);

  // Overview IA lives in ResearchOverviewSurface; workflow panel still hosts stage-specific modules.
  const isProcessWorkflowView =
    researchWorkspaceView === "workflow" || researchWorkspaceView === "overview";
  // Challenge Cup / research process: single canvas workspace owns the primary surface.
  const showWorkflowPanel = shouldShowResearchWorkflowPanel({
    aiSearchScopeTeamSelected,
    researchWorkflowTeamSelected,
    researchCanvasVisible,
    researchWorkspaceView,
    processWorkflowView: isProcessWorkflowView,
  });
  const showAiSearchScopePanel = aiSearchScopeTeamSelected;
  const showTeamCommunicationPanel = !researchWorkflowTeamSelected || (!researchCanvasVisible && researchWorkspaceView === "discussion");
  const showResearchOverview = researchWorkflowTeamSelected && isProcessWorkflowView;
  // Stage pages collapsed into process workflow; no independent experiment/iteration shells.
  const showResearchStageWorkspace = false;
  const showResearchSourceCollection = false;
  const showResearchCoordination = researchWorkflowTeamSelected && researchWorkspaceView === "coordination";
  const showResearchIngestion = false;
  const showResearchGraph = false;
  const showResearchCandidates = false;
  const boardPrimaryMode =
    !researchWorkflowTeamSelected || researchCanvasVisible
      ? "hidden" as const
      : challengeCupResearchTeamSelected || isProcessWorkflowView
        || researchWorkspaceView === "experiment" || researchWorkspaceView === "iteration"
        ? "overview" as const
        : "launcher" as const;
  const teamWorkflowCandidatePreviewItems = buildTeamWorkflowCandidatePreviewItems({
    lang,
    teamWorkflowCandidates,
    selectedTeam,
    selectedTeamAssessSourceQualityPending,
    selectedTeamPlanPaperNoteChunksPending,
    selectedTeamSourceQualityPending,
    assessSourceQualityMutation,
    planPaperNoteChunksMutation,
  });

  const {
    sourceCollectionOverviewSummary,
    sourceCollectionOverviewStatus,
    sourceCollectionOverviewStats,
    sourceCollectionOverviewPlan,
    sourceCollectionOverviewAssignmentEmptyMessage,
    sourceCollectionOverviewBoundaryItems,
    sourceCollectionOverviewErrors,
    sourceCollectionOverviewResult,
  } = buildSourceCollectionOverviewBag({
    lang,
    selectedSourceCollectionRun,
    sourceCollectionRunsQueryPending: sourceCollectionRunsQuery.isPending,
    sourceCollectionCollectedRunSummaryText,
    sourceCollectionAssignmentRunSummaryText,
    sourceCollectionRunStatus,
    sourceCollectionCollectedCountText,
    sourceCollectionSearchOpenAssignmentCountText,
    sourceCollectionDownstreamOpenAssignmentCountText,
    sourceCollectionQueryCountText,
    sourceCollectionPromptCacheStatus,
    sourceCollectionPromptCacheMode,
    selectedTeamStartSourceCollectionResult,
    sourceCollectionAssignmentsQueryPending: sourceCollectionAssignmentsQuery.isPending,
    selectedTeamStartSourceCollectionError,
    selectedTeamRecordSourceCollectionOutputError,
    selectedTeamRecordSourceCollectionOutputResult,
  });

  const selectedTeamContextTitle = selectedTeam
    ? [
      selectedTeam.name,
      selectedTeam.purpose || selectedTeam.teamId,
      `${lang === "zh" ? "成员引用" : "Members"} ${selectedTeam.memberCount}`,
      `${lang === "zh" ? "活跃成员" : "Active members"} ${activeTeamMemberCount}`,
      `${lang === "zh" ? "更新" : "Updated"} ${formatTime(selectedTeam.updatedAt, lang)}`,
      `${lang === "zh" ? "成员源" : "Member source"} Agent Center`,
    ].filter(Boolean).join("\n")
    : teamListInitialLoading
      ? (lang === "zh" ? "正在读取团队索引。" : "Loading the team index.")
      : (lang === "zh" ? "仅显示 AI 搜索、知识库扩充和AI科研团队。" : "Only AI search, knowledge expansion, and research teams are shown.");

  // P5/F1: SC full-page workbench via domain controller (no team rail).
  if (sourceCollectionStandalone) {
    return renderSourceCollectionStandalonePage({
      researchStageUnlock,
      selectResearchWorkspaceView,
      linkedChatRoomId: linkedChatRoomId || undefined,
      syncTeamChatRoomMutation,
      selectedTeamSyncPending,
      activeTeamMemberCount,
      sourceCollectionRunsQuery,
      styles,
      sourceCollectionStepClassName,
      sourceCollectionConsoleState,
      sourceCollectionConsoleStatusText,
      researchWorkflowTeamSelected,
      showTeamDetailUnavailableSurface,
      showTeamLoadingSurface,
      teamWorkspaceLoadingTitle,
      teamWorkspaceLoadingMessage,
      teamWorkspaceUnavailableTitle,
      teamWorkspaceUnavailableDetail,
      teamWorkspaceUnavailableMessage,
      teamDetailQuery,
      sourceCollectionSelectedRunTopic,
      selectedSourceCollectionRun,
      sourceCollectionSelectedRunQueryCount,
      sourceCollectionBoardNextStepLabel,
      sourceCollectionCollectedCountLabel,
      sourceCollectionPhaseCloseGate,
      sourceCollectionSummaryQuery,
      selectSourceCollectionStage,
      sourceCollectionStandaloneStageModules,
      sourceCollectionFindingStageCompact,
    });
  }

  if (showTeamInitialLoadingSurface) {
    return <TeamsLoadingShell lang={lang} />;
  }

  const statusStages = researchWorkflowTeamSelected
    ? teamShellStagesFromBoardColumns(researchBoardColumns, lang)
    : [];
  const statusNodes = researchCanvasVisible
    ? teamShellNodesFromCanvas(displayCanvasNodes ?? [], lang,
      new Map((selectedTeam?.members ?? []).map((member: { agentId: string; agentName: string; role: string }) => [member.agentId, member.agentName || member.role])))
    : [];
  const devTeamSelected = selectedTeam?.teamTemplateId === "dev-team";
  const statusNextTitle = researchWorkflowTeamSelected && researchPrimaryAction
    ? researchPrimaryActionLabel(researchPrimaryAction, lang)
    : devTeamSelected
      ? (lang === "zh" ? "计划分派" : "Planned dispatch")
      : (selectedTeam?.purpose || (lang === "zh" ? "组织画布" : "Organization canvas"));
  const statusNextBody = researchWorkflowTeamSelected && researchPrimaryAction
    ? researchPrimaryActionDetail(researchPrimaryAction, lang)
    : devTeamSelected
      ? (lang === "zh"
        ? "切到成员发言，填写任务并启动一轮。规划师用 @角色名 派发，开发实现，评审员给出结论。"
        : "Open Messages, enter a task and start a round. The planner assigns with @role, developers implement, and the reviewer concludes.")
      : (lang === "zh"
        ? "点节点看执行者，在左栏顶部切换团队。"
        : "Select a node to inspect the assignee. Switch teams at the top of the left rail.");
  const statusCta = researchWorkflowTeamSelected && researchPrimaryAction
    ? researchPrimaryActionLabel(researchPrimaryAction, lang)
    : undefined;

  const teamStatusRail = renderTeamsShellRail({
    lang,
    statusNextTitle,
    statusNextBody,
    statusCta,
    statusCtaDisabled: Boolean(researchPrimaryAction?.blocked),
    onStatusCta: researchPrimaryAction
      ? () => {
        void handleResearchPrimaryAction(researchPrimaryAction);
      }
      : undefined,
    statusStages,
    statusNodes,
    selectedNodeId,
    onSelectNode: setSelectedNodeId,
  });
  const openTeamConversation = (memberId = "", sessionId = "", view: "research" | "discussion" = "discussion") => {
    if (!selectedTeam) return;
    setTeamSettingsMemberId("");
    const next = new URLSearchParams(searchParams);
    next.set("teamId", selectedTeam.teamId);
    next.set("teamConversationTeamId", selectedTeam.teamId);
    next.set("teamConversation", memberId ? "member" : "group");
    next.set("teamView", view);
    if (view === "research") next.delete("teamWorkspace");
    next.set("teamMode", "canvas");
    next.set("returnTo", `/teams?teamId=${encodeURIComponent(selectedTeam.teamId)}&teamMode=canvas`);
    next.set("returnLabel", lang === "zh" ? "返回团队" : "Back to team");
    next.delete("session"); next.delete("room"); next.delete("teamMember"); next.delete("companion");
    if (memberId) { next.set("teamMember", memberId); if (sessionId) next.set("session", sessionId); }
    else if (linkedChatRoomId) next.set("room", linkedChatRoomId);
    navigate(`/teams?${next.toString()}`);
  };
  const homeWorkspaceActive = !researchWorkflowTeamSelected || teamConversationRequested || teamCanvasRequested;
  const memberRecoveryProps = {
    memberConfiguration: homeWorkspaceActive ? null : <TeamSettingsToolbarAction hideTrigger open={teamSettingsOpen} initialMemberId={teamSettingsMemberId}
      onOpenChange={(open) => { setTeamSettingsOpen(open); if (!open) setTeamSettingsMemberId(""); }}
      lang={lang} team={selectedTeam} agents={activeAgents} teams={visibleTeams}
      agentsById={d.activeAgentsById as Map<string, (typeof activeAgents)[number]>} />,
    onConfigureMember: (memberId: string) => {
      if (homeWorkspaceActive) {
        const member = selectedTeam?.members.find((item: { memberId: string }) => item.memberId === memberId);
        if (member) { openTeamConversation(memberId, teamMemberSessionId(member, linkedRoomDetail)); setTeamSettingsMemberId(memberId); setMemberActionsRevision(value => value + 1); }
      } else { setTeamSettingsMemberId(memberId); setTeamSettingsOpen(true); }
    },
    onSyncRoom: () => selectedTeam?.teamId && syncTeamChatRoomMutation.mutate(selectedTeam.teamId, {
      onSuccess: (savedTeam: import("../../api/types").Team) => recoverMemberSession(savedTeam, searchParams.get("teamMember") || ""),
    }),
    syncPending: selectedTeamSyncPending,
    syncDisabledReason: activeTeamMemberCount === 0
      ? (lang === "zh" ? "请先配置可用成员" : "Configure an active member first")
      : linkedRoomBusy ? (lang === "zh" ? "请等待当前团队讨论结束" : "Wait for the current team discussion to finish") : undefined,
    syncError: syncTeamChatRoomMutation.variables === selectedTeam?.teamId && syncTeamChatRoomMutation.error instanceof Error
      ? syncTeamChatRoomMutation.error.message : undefined,
  };
  const teamShellRail = selectedTeam ? <TeamConversationRail {...memberRecoveryProps} team={selectedTeam} room={linkedRoomDetail ?? null} lang={lang}
    agentsById={d.activeAgentsById}
    selectedMemberId={teamConversationRequested ? searchParams.get("teamMember") || "" : ""}
    groupSelected={teamConversationRequested && searchParams.get("teamConversation") === "group"}
    onOpenGroup={() => openTeamConversation()} onOpenMember={(member, sessionId) => openTeamConversation(member.memberId, sessionId)}
    navigation={researchWorkflowTeamSelected ? teamStatusRail : undefined} /> : teamStatusRail;
  const teamConversationRail = selectedTeam ? <TeamConversationRail {...memberRecoveryProps} team={selectedTeam} room={linkedRoomDetail ?? null} lang={lang}
    agentsById={d.activeAgentsById}
    selectedMemberId="" groupSelected={false} onOpenGroup={() => openTeamConversation()}
    onOpenMember={(member, sessionId) => openTeamConversation(member.memberId, sessionId)} /> : null;

  const teamShellToolbar = renderTeamsShellToolbar({
    lang,
    teamName: selectedTeam?.name ?? "",
    purpose: selectedTeam?.purpose ?? "",
    teamShellMode,
    onModeChange: selectTeamShellMode,
    onRefreshTeams: () => void teamsQuery.refetch(),
    teamsFetching: teamsQuery.isFetching && Boolean(teamsQuery.data),
    styles,
    visibleTeams,
    effectiveTeamId,
    onSelectTeam: selectTeamRecord,
    settingsAction: (
      <TeamSettingsToolbarAction
        lang={lang}
        team={selectedTeam}
        agents={activeAgents}
        teams={visibleTeams}
        agentsById={d.activeAgentsById as Map<string, (typeof activeAgents)[number]>}
      />
    ),
  });
  const teamSwitcher = renderTeamsTeamSwitcher({ lang, visibleTeams, effectiveTeamId, onSelectTeam: selectTeamRecord });

  const shellGate = renderTeamsShellGate({
    lang,
    styles,
    visibleTeams,
    effectiveTeamId,
    onSelectTeam: selectTeamRecord,
    teamName: selectedTeam?.name ?? "",
    purpose: selectedTeam?.purpose ?? "",
    teamShellMode,
    onModeChange: selectTeamShellMode,
    onRefreshTeams: () => void teamsQuery.refetch(),
    statusNextTitle,
    statusNextBody,
    statusCta,
    statusCtaDisabled: Boolean(researchPrimaryAction?.blocked),
    onStatusCta: undefined,
    statusStages,
    statusNodes,
    selectedNodeId,
    onSelectNode: setSelectedNodeId,
    showGate: showTeamUnavailableSurface || showTeamDetailUnavailableSurface,
    ariaLabel: selectedTeamContextTitle,
    meta: teamContextMeta,
    gateMode: showTeamUnavailableSurface ? "unavailable" : "detail-unavailable",
    unavailableTitle: teamUnavailableTitle,
    unavailableMessage: teamUnavailableMessage,
    unavailableDetail: teamUnavailableDetail,
    listUnavailable: teamListUnavailable,
    summaryUnavailableText: teamSummaryUnavailableText,
    activeTeamCount: visibleTeamSummary.activeTeamCount,
    memberCount: visibleTeamSummary.memberCount,
    teamsFetching: teamsQuery.isFetching,
    detailTitle: teamWorkspaceUnavailableTitle,
    detailMessage: teamWorkspaceUnavailableMessage,
    detailDetail: teamWorkspaceUnavailableDetail,
    teamNameForDetail: selectedTeamReference?.name,
    teamId: effectiveTeamId,
    detailLoadMode: teamDetailLoadMode,
    detailFetching: teamDetailQuery.isFetching,
    onRefreshDetail: () => void teamDetailQuery.refetch(),
  });
  if (shellGate) {
    return shellGate;
  }

  const researchStageStartFeedbackText =
    typeof d.researchStageStartFeedbackText === "function"
      ? d.researchStageStartFeedbackText
      : researchStageStartFeedbackTextFn;

  const researchSurfaces = buildTeamsWorkbenchResearchSurfacesFromBag({
    ...d,
    inspectorSelectionRevision,
    scComposition,
    styles,
    activeWorkflowItemCount,
    teamConversationRail,
    researchBoardColumns,
    researchStageStartFeedbackText,
    teamWorkflowCandidatePreviewItems,
    teamWorkflowCandidateGraphLayout,
    sourceCollectionOverviewAssignmentEmptyMessage,
    sourceCollectionOverviewBoundaryItems,
    sourceCollectionOverviewErrors,
    sourceCollectionOverviewPlan,
    sourceCollectionOverviewResult,
    sourceCollectionOverviewStats,
    sourceCollectionOverviewStatus,
    sourceCollectionOverviewSummary,
    showAiSearchScopePanel,
    showResearchCandidates,
    showResearchCoordination,
    showResearchGraph,
    showResearchIngestion,
    showResearchSourceCollection,
    showTeamCommunicationPanel,
    showWorkflowPanel,
    workflowIngestionToneBound,
  });

  const {
    renderAiSearchSourceScopePanel,
    renderExperimentPlanningLedgerPanel,
    renderKnowledgeCollectionCompletionFlowPanel,
    renderResearchCanvasReadOnlyPanel,
    renderResearchLoopPanel,
    renderResearchOverviewSurface,
    renderResearchStageAgentPanel,
    renderResearchStageAgentSummary,
    renderResearchStageLauncher,
    renderResearchStageStandalonePage,
    renderResearchWorkflowModules,
    renderResearchWorkflowPanel,
    renderTeamCommunicationPanel,
    renderTeamMemoryIndex,
    renderTeamNodeBindingPanel,
    renderTeamsInspectorSharedPanels,
    researchWorkflowStatusText,
  } = researchSurfaces;

  const homeCanvasActive = searchParams.get("teamView") === "canvas"
    || (!searchParams.get("teamView") && searchParams.get("teamConversation") === "canvas");
  const homeSelectedNode = displayCanvasNodes.find((node: {id:string}) => node.id === selectedNodeId) ?? displayCanvasNodes[0];
  const operationsMemberId = homeCanvasActive
    ? selectedTeam?.members.find((member: {memberId:string;agentId:string}) => member.memberId === homeSelectedNode?.id || (member.agentId && member.agentId === homeSelectedNode?.agentId))?.memberId || ""
    : searchParams.get("teamMember") || "";
  if (researchCanvasVisible) {
    // Next-step / stage index live in the left status rail; inspector stays for node details.
    const researchFlowSlot = null;
    const renderCanvasPage = (memberActions:ReactNode) => renderTeamsWorkbenchCanvasPage({
      lang,
      styles,
      teamsRailResize,
      selectedTeamContextTitle,
      teamShellRail,
      teamShellToolbar,
      teamSwitcher,
      researchWorkflowTeamSelected,
      researchCanvasReadOnly,
      researchFlowSlot,
      hideCanvasToolbar: false,
      hideInspector: false,
      validationValid: !(validation && !validation.valid),
      inspectorBody: renderTeamsInspectorSharedPanels(),
      memberActionsRevision,
      canvasDetails: researchCanvasReadOnly ? renderResearchCanvasReadOnlyPanel() : null,
      canvasActions: renderTeamNodeBindingPanel(),
      memberActions,
      records: renderTeamCommunicationPanel("records", true),
      recordActions: renderTeamCommunicationPanel("record-actions"),
      selectedTeam,
      selectedTeamReferenceName: selectedTeamReference?.name,
      effectiveTeamId,
      teamDetailLoadMode,
      canvas,
      displayCanvasNodes,
      visibleEdges,
      selectedNodeId: homeCanvasActive && researchCanvasReadOnly ? homeSelectedNode?.id || "" : selectedNodeId,
      activeAgents,
      researchCanvasAutoLayoutActive,
      showCommunicationEdges,
      organizationEdgeCount: organizationEdges.length,
      communicationEdgeCount: communicationEdges.length,
      communicationEdgeHint,
      communicationEdgeButtonLabel,
      saveLabel,
      hasWritableCanvas,
      linkedChatRoomId: linkedChatRoomId || "",
      activeTeamMemberCount,
      teamSyncPending: selectedTeamSyncPending,
      teamArchivePending: selectedTeamArchivePending,
      teamArchiveDisabledReason: selectedTeamArchiveDisabledReason || "",
      conversationStatus: conversationProjection?.status,
      conversationMissingAgentCount: conversationProjection?.missingAgentCount,
      showTeamLoadingSurface,
      teamWorkspaceLoadingTitle,
      teamWorkspaceLoadingMessage,
      teamDetailPending: teamDetailQuery.isPending,
      teamCanvasPending: teamCanvasQuery.isPending,
      teamDetailError: teamDetailQuery.isError,
      teamCanvasError: teamCanvasQuery.isError,
      canvasViewportStyle,
      canvasFrameSize,
      onCanvasViewportChange: setLockedCanvasViewportStyle,
      canvasFrameRef,
      nodeToneClass: nodeTone,
      roleBadgeToneClass: roleBadgeTone,
      completionFlowSlot: renderKnowledgeCollectionCompletionFlowPanel(),
      onSelectNode: (nodeId: string) => {
        setInspectorSelectionRevision((current) => current + 1);
        setSelectedNodeId(nodeId);
        setCanvasSelectedEdgeId("");
        setCanvasEdgeLabelDraft("");
      },
      onLayoutModeChange: setResearchCanvasLayoutMode,
      onToggleCommunicationEdges: () => setShowCommunicationEdges((current: boolean) => !current),
      onAddNode: addNode,
      onArchiveTeam: () => selectedTeam?.teamId && archiveTeamMutation.mutate(selectedTeam.teamId),
      onSyncRoom: () => selectedTeam?.teamId && syncTeamChatRoomMutation.mutate(selectedTeam.teamId),
      onNodePointerDown: startNodeDrag,
      onNodePointerMove: moveNodeDrag,
      onNodePointerUp: finishNodeDrag,
      onNodePointerCancel: finishNodeDrag,
      canvasAuthoring,
      teamHome: !researchWorkflowTeamSelected || teamConversationRequested || teamCanvasRequested ? {
        lang,
        selectedTeam,
        conversationRequested: teamConversationRequested,
        agentsById: d.activeAgentsById,
        linkedChatRoomId: linkedChatRoomId || "",
        linkedRoomDetail,
        linkedRoomBusy,
        linkedChatRoomPending: linkedChatRoomQuery.isPending,
        linkedRoomDeferred: Boolean(linkedChatRoomId) && d.linkedChatRoomQueryEnabled === false && linkedChatRoomQuery.isPending,
        linkedChatRoomError: linkedChatRoomQuery.error instanceof Error ? linkedChatRoomQuery.error : null,
        latestTeamRound,
        teamTaskTopic,
        onTeamTaskTopicChange: setTeamTaskTopic,
        canStartTeamRound,
        startRoundPending: selectedTeamStartRoundPending,
        startRoundError: selectedTeamStartRoundError,
        onStartTeamRound: (payload) => startTeamRoundMutation.mutate(payload),
        stopRoundPending: selectedTeamStopRoundPending,
        stopRoundError: selectedTeamStopRoundError,
        onStopTeamRound: (payload) => stopTeamRoundMutation.mutate(payload),
        activeTeamMemberCount,
        teamSyncPending: selectedTeamSyncPending,
        onSyncRoom: () => selectedTeam?.teamId && syncTeamChatRoomMutation.mutate(selectedTeam.teamId),
      } : undefined,
    });
    return selectedTeam && homeWorkspaceActive ? <TeamMemberOperations key={selectedTeam.teamId}
        lang={lang} team={selectedTeam}
        memberId={operationsMemberId}
        agents={activeAgents} teams={visibleTeams} agentsById={d.activeAgentsById} configureRevision={teamSettingsMemberId === searchParams.get("teamMember") ? memberActionsRevision : 0}
        onSaved={recoverMemberSession} onSyncRoom={memberRecoveryProps.onSyncRoom} syncPending={selectedTeamSyncPending}
        syncDisabledReason={memberRecoveryProps.syncDisabledReason} syncError={memberRecoveryProps.syncError} renderWorkspace={renderCanvasPage} /> : renderCanvasPage(null);
  }

  // Right inspector column: stage tools / workflow (not stacked under primary → empty floor).
  // Hide on process workflow / overview so ResearchProcessWorkspace (VCanvasWorkbenchPage)
  // owns the full main column + its own node inspector — avoids double aside + dead space.
  const showBoardInspectorAside =
    researchWorkflowTeamSelected
    && !researchCanvasVisible
    && !isProcessWorkflowView
    && !boardInspectorNarrow;

  const renderBoardPage = suppressOuterTeamShellChrome ? renderTeamsWorkbenchBoardPage : renderTeamsWorkspaceBoardPage;
  const researchProgress = selectedTeam && researchWorkflowTeamSelected ? (
    <TeamResearchProgress key={selectedTeam.teamId} teamId={selectedTeam.teamId} lang={lang} onOpen={() => openTeamConversation("", "", "research")} />
  ) : null;
  return renderBoardPage({
    researchProgress,
    lang,
    styles,
    teamsRailResize,
    selectedTeamContextTitle,
    teamShellRail,
    teamShellToolbar,
    teamSwitcher,
    boardPrimaryMode,
    workflowPending: teamWorkflowQuery.isPending,
    workflowReady: Boolean(teamWorkflow),
    challengeCupResearchTeamSelected,
    overviewSlot: renderResearchOverviewSurface(),
    stageSlot: null,
    launcherSlot: renderResearchStageLauncher("interactive"),
    showBoardInspectorAside,
    suppressOuterShellChrome: suppressOuterTeamShellChrome,
    narrowInspector: boardInspectorNarrow,
    inspectorOverlayOpen: boardInspectorOverlayOpen,
    onToggleInspectorOverlay: toggleBoardInspectorOverlay,
    inspectorBody: (
      <>
        {selectedTeam && !challengeCupResearchTeamSelected ? renderTeamMemoryIndex() : null}
        {renderTeamsInspectorSharedPanels()}
      </>
    ),
  });
}
