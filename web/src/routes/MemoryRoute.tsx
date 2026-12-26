import "../design/route-css/memory.tailwind.css";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Brain,
  CheckCircle2,
  TriangleAlert,
  Undo2,
} from "lucide-react";
import { lazy, Suspense, useEffect, useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";

import { MemoryBodyLoading, type MemoryBodyKind } from "../app/PageFrameLoadingShell";
import { FinancialAssistantStatusNote } from "./finance/FinancialAssistantStatusNote";

import {
  deleteMemoryItem,
  fetchMemoryItemDetail,
  restoreMemoryItem,
} from "../api/memory";
import { queryKeys } from "../api/queryKeys";
import {
  AgentProjectMemoryUpdateProposal,
  KnowledgeItemsPayload,
  KnowledgeItem,
  KnowledgeCentralSourceRegistryPayload,
  KnowledgeDashboardSnapshotPayload,
  KnowledgeGovernanceTasksPayload,
  KnowledgeIngestionAdaptersPayload,
  KnowledgeOwnerSource,
  KnowledgePermissionAuditPayload,
  KnowledgeRagHealthPayload,
  KnowledgeRatingSuggestionBulkReviewResponse,
  KnowledgeRatingSuggestion,
  KnowledgeRatingSuggestionReviewResponse,
  KnowledgeRatingSuggestionsPayload,
  KnowledgeRefinementProposal,
  KnowledgeReviewResponse,
  KnowledgeRagRetrievalPayload,
  KnowledgeSearchPayload,
  KnowledgeSourceArtifact,
  KnowledgeSourceInboxPayload,
  KnowledgeSourceInboxReviewResponse,
  KnowledgeTracePayload,
  MemoryItem,
  MemoryItemDetailPayload,
  MemoryCleanupExecuteResponse,
  MemoryCleanupPreviewResponse,
  MemoryCleanupTargetRequest,
  MemoryKnowledgeGraphNode,
  MemoryKnowledgeGraphNodeDetailPayload,
  MemoryKnowledgeGraphPayload,
  MemoryMutationResponse,
  MemoryOverview,
  MemorySection,
  MemoryUsageContractPayload,
  AgentInstance,
  TeamKnowledgeBase,
} from "../api/types";
import { resolvePollingInterval, usePageVisibility } from "../app/pollingPolicy";
import { type PaneSpec } from "../components/layout/paneLayoutPersistence";
import { WORKBENCH_LAYOUT_IDS } from "../components/layout/workbenchLayoutIds";
import { copyTextToClipboard, VButton, VCanvasWorkbenchPage, VDenseOpsPage, VRouteLinkButton, VSplitWorkspace, VStateSurface, VStatusChip, VStringSelect, VTabs } from "../components/vui";
import { memoryProposalStatusTone, memoryVisibilityTone } from "./memoryStatusTone";
import { useShellI18n } from "../i18n/useShellI18n";
import { useMemoryItemMutations } from "./memory/useMemoryItemMutations";
import { canExecuteMemoryCleanup } from "./memory/memoryCleanupSafety";
import { useMemoryKnowledgeMutations } from "./memory/useMemoryKnowledgeMutations";
import { useMemoryCoreQueries, useMemoryKnowledgeQueries, isLibraryMemoryView, isPersonalMemoryView, isTeamMemoryView } from "./memory/useMemoryWorkbenchQueries";
import { TeamKnowledgeCreate } from "./memory/TeamKnowledgeCreate";
import catalogStyles from "./memory/teamKnowledgeCatalog.styles";
import {
  toAgentMemoryAgentView,
  toAgentMemoryItemView,
  toAgentMemorySummaryView,
  toSelectedAgentMemoryItemView,
  toSelectedAgentMemoryView,
} from "./memory/agentMemoryView";
import { MemoryDetailPanel } from "./MemoryDetailPanel";
import { MemoryEffectivePanel } from "./MemoryEffectivePanel";
import type { MemoryGraphRelation } from "./MemoryGraphViewPanel";
import type { MemoryKnowledgeSearchDraft } from "./MemoryKnowledgeSearchPanel";
import type {
  MemoryKnowledgeOwnerSourceDraft,
  MemoryKnowledgeSourceInboxStatusFilter,
  MemoryKnowledgeSourceOwnerType,
} from "./MemoryKnowledgeSourceGovernancePanel";
import { MemoryManagementEditor, type MemoryManagementEditorDraft } from "./MemoryManagementEditor";
import { MemoryManagePanel } from "./MemoryManagePanel";
import { MemoryMatrixPanel } from "./MemoryMatrixPanel";
import { MemoryItemListPanel } from "./MemoryItemListPanel";
import { MemoryContentBrowsePanel } from "./MemoryContentBrowsePanel";
import { MemoryGithubProjectIndexPanel } from "./MemoryGithubProjectIndexPanel";
import { MemoryProjectMemoryQueuePanel } from "./MemoryProjectMemoryQueuePanel";
import { MemorySelectedConfigPanel } from "./MemorySelectedConfigPanel";
import { MemoryItemPanel, MemorySourcePanel } from "./MemorySourceAndItemPanels";
import { MemoryUserContentPanel } from "./MemoryUserContentPanel";
import { MemoryWarningStrip } from "./MemoryWarningStrip";
import { COPY, type Copy } from "./memory/memoryRouteCopy";
import styles from "./MemoryRoute.styles";

/** S1: view-scoped heavy panels — keep overview/manage shell light. */
const MemoryAgentMemoryPanel = lazy(() =>
  import("./MemoryAgentMemoryPanel").then((m) => ({ default: m.MemoryAgentMemoryPanel })),
);
const MemoryCleanupPanel = lazy(() =>
  import("./MemoryCleanupPanel").then((m) => ({ default: m.MemoryCleanupPanel })),
);
const MemoryGraphViewPanel = lazy(() =>
  import("./MemoryGraphViewPanel").then((m) => ({ default: m.MemoryGraphViewPanel })),
);
const MemoryKnowledgeBaseSidebar = lazy(() =>
  import("./MemoryKnowledgeBaseSidebar").then((m) => ({ default: m.MemoryKnowledgeBaseSidebar })),
);
const MemoryKnowledgeDetailPanel = lazy(() =>
  import("./MemoryKnowledgeDetailPanel").then((m) => ({ default: m.MemoryKnowledgeDetailPanel })),
);
const MemoryKnowledgeGovernancePanel = lazy(() =>
  import("./MemoryKnowledgeGovernancePanel").then((m) => ({ default: m.MemoryKnowledgeGovernancePanel })),
);
const MemoryKnowledgeModeTabs = lazy(() =>
  import("./MemoryKnowledgeModeTabs").then((m) => ({ default: m.MemoryKnowledgeModeTabs })),
);
const MemoryKnowledgePermissionsPanel = lazy(() =>
  import("./MemoryKnowledgePermissionsPanel").then((m) => ({ default: m.MemoryKnowledgePermissionsPanel })),
);
const MemoryKnowledgePipelinePanel = lazy(() =>
  import("./MemoryKnowledgePipelinePanel").then((m) => ({ default: m.MemoryKnowledgePipelinePanel })),
);
const MemoryKnowledgeReviewPanel = lazy(() =>
  import("./MemoryKnowledgeReviewPanel").then((m) => ({ default: m.MemoryKnowledgeReviewPanel })),
);
const MemoryKnowledgeSearchPanel = lazy(() =>
  import("./MemoryKnowledgeSearchPanel").then((m) => ({ default: m.MemoryKnowledgeSearchPanel })),
);
const MemoryKnowledgeSourceGovernancePanel = lazy(() =>
  import("./MemoryKnowledgeSourceGovernancePanel").then((m) => ({ default: m.MemoryKnowledgeSourceGovernancePanel })),
);
const MemoryKnowledgeStewardPanel = lazy(() =>
  import("./MemoryKnowledgeStewardPanel").then((m) => ({ default: m.MemoryKnowledgeStewardPanel })),
);
const MemoryKnowledgeUsageContractPanel = lazy(() =>
  import("./MemoryKnowledgeUsageContractPanel").then((m) => ({ default: m.MemoryKnowledgeUsageContractPanel })),
);

type FilterMode = "all" | "prompt" | "visible" | "manual" | "missing";
type ManageFilterMode = "all" | "prompt" | "editable" | "changed" | "missing";
export type MemoryRouteView = "personal" | "team" | "library" | "graph" | "manage" | "overview" | "effective" | "agents" | "sources" | "knowledge" | "cleanup";
type MemoryChannel = "conversation" | "research" | "self_evolution" | "supervised_evolution" | "explicit_read";
type ChannelFilter = MemoryChannel | "";
type AgentMemoryKnowledgeSummary = {
  knowledgeBaseCount: number;
  itemCount: number;
  sourceArtifactCount: number;
  pendingProposalCount: number;
  knowledgeBases: Array<{
    knowledgeBaseId: string;
    scopedKnowledgeBaseId: string;
    name: string;
    description: string;
    stats: Record<string, number>;
  }>;
  error?: string;
};
type AgentMemoryFileItem = MemoryItem & {
  agentId: string;
  relativePath: string;
  privateMemoryRoot: string;
  sizeBytes: number;
  contentDeferred: boolean;
  contentLength: number;
};
type AgentMemoryInventoryAgent = {
  agentId: string;
  agentCode: string;
  displayName: string;
  status: string;
  primaryMode: string;
  roleKey: string;
  promptTemplateId: string;
  workspacePath: string;
  privateMemoryRoot: string;
  hasPrivateMemory: boolean;
  fileCount: number;
  byteCount: number;
  latestUpdatedAt: string;
  createdAt: string;
  updatedAt: string;
  knowledgeSummary: AgentMemoryKnowledgeSummary;
  items: AgentMemoryFileItem[];
};
type AgentMemoryInventoryPayload = {
  schemaVersion: number;
  generatedAt: string;
  projectRoot: string;
  selectedAgentId: string;
  selectedAgent: AgentMemoryInventoryAgent | null;
  summary: {
    agentCount: number;
    agentWithPrivateMemoryCount: number;
    privateFileCount: number;
    privateByteCount: number;
    formalKnowledgeBaseCount: number;
    formalKnowledgeItemCount: number;
    warnings: string[];
  };
  agents: AgentMemoryInventoryAgent[];
};
type CleanupTargetOption = {
  key: string;
  label: string;
  detail: string;
  target: MemoryCleanupTargetRequest;
  risk: "high" | "critical";
};
type MemoryPair = {
  section: MemorySection;
  item: MemoryItem;
};
type BulkMemoryAction = "disable" | "restore";
type MemoryProposalStatusFilter = "pending" | "";
type MemoryProposalResolveStatus = "applied" | "rejected" | "conflict" | "superseded";
type ProposalDraft = {
  sourceArtifactIds: string;
  proposedByAgentId: string;
  title: string;
  summary: string;
  content: string;
  tags: string;
};
type RatingDraft = {
  actorAgentId: string;
  importanceLevel: string;
  confidence: string;
  stability: string;
  scope: string;
  reviewPriority: string;
  markingReason: string;
};
type RatingSuggestionStatusFilter = "pending" | "applied" | "rejected" | "all";
type RatingSuggestionPriorityFilter = "all" | "urgent" | "elevated" | "normal";
type KnowledgeWorkspaceMode = "sources" | "search" | "review" | "governance" | "permissions";

const FILTER_MODES: FilterMode[] = ["all", "prompt", "visible", "manual", "missing"];
const MANAGE_FILTER_MODES: ManageFilterMode[] = ["all", "prompt", "editable", "changed", "missing"];
const MEMORY_CHANNELS: MemoryChannel[] = ["conversation", "research", "self_evolution", "supervised_evolution", "explicit_read"];

function formatTimestamp(value: string, lang: "zh" | "en") {
  const text = String(value || "").trim();
  if (!text) {
    return "-";
  }
  const parsed = new Date(text);
  if (Number.isNaN(parsed.getTime())) {
    return text;
  }
  return new Intl.DateTimeFormat(lang === "zh" ? "zh-CN" : "en-US", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }).format(parsed);
}

function normalizeText(value: string) {
  return String(value || "").trim().toLowerCase();
}

function searchTarget(section: MemorySection, item: MemoryItem) {
  return normalizeText(
    [
      section.title,
      section.sourceKind,
      section.sourcePath,
      section.sourceApi,
      section.agentVisibility,
      item.title,
      item.kind,
      item.source,
      item.path,
      item.visibilityClass,
      item.channels.join(" "),
      item.summary,
      item.usedBy.join(" "),
    ].join(" "),
  );
}

function sourceOriginLabel(section: MemorySection, item: MemoryItem) {
  const origin = [section.title, item.source].map((value) => String(value || "").trim()).filter(Boolean);
  return Array.from(new Set(origin)).join(" · ") || section.sourceKind;
}

function pairSelectionKey(sectionId: string, itemId: string) {
  return `${sectionId}:${itemId}`;
}

function normalizeFilterMode(value: string | null): FilterMode {
  return FILTER_MODES.includes(value as FilterMode) ? (value as FilterMode) : "all";
}

function normalizeManageFilterMode(value: string | null): ManageFilterMode {
  return MANAGE_FILTER_MODES.includes(value as ManageFilterMode) ? (value as ManageFilterMode) : "all";
}

function normalizeChannelFilter(value: string | null): ChannelFilter {
  return MEMORY_CHANNELS.includes(value as MemoryChannel) ? (value as MemoryChannel) : "";
}

function itemMatchesFilter(item: MemoryItem, filterMode: FilterMode) {
  if (filterMode === "prompt") {
    return item.visibilityClass === "prompt";
  }
  if (filterMode === "visible") {
    return item.agentVisible;
  }
  if (filterMode === "manual") {
    return item.visibilityClass === "agent_visible" || item.visibilityClass === "manual" || item.channels.includes("explicit_read");
  }
  if (filterMode === "missing") {
    return item.visibilityClass === "missing" || !item.exists || item.contentTruncated;
  }
  return true;
}

function itemMatchesChannelFilter(item: MemoryItem, channelFilter: ChannelFilter) {
  return !channelFilter || item.channels.includes(channelFilter);
}

function itemIsManageable(item: MemoryItem) {
  return Boolean(
    item.managedState?.editable
      || item.managedState?.deletable
      || item.managedState?.restorable
      || item.managedState?.userManaged
      || item.managedState?.disabled
      || item.managedState?.overridden,
  );
}

function itemMatchesManageFilter(item: MemoryItem, filterMode: ManageFilterMode) {
  if (filterMode === "prompt") {
    return item.inPrompt || item.visibilityClass === "prompt";
  }
  if (filterMode === "editable") {
    return Boolean(item.managedState?.editable || item.managedState?.userManaged);
  }
  if (filterMode === "changed") {
    return Boolean(item.managedState?.disabled || item.managedState?.overridden || item.managedState?.userManaged);
  }
  if (filterMode === "missing") {
    return item.visibilityClass === "missing" || !item.exists || item.contentTruncated;
  }
  return true;
}

function flattenSections(sections: MemorySection[]): MemoryPair[] {
  return sections.flatMap((section) =>
    section.items.map((item) => ({
      section,
      item,
    })),
  );
}

function matchesMemoryChannel(channelId: MemoryChannel, pair: MemoryPair) {
  return pair.item.channels.includes(channelId);
}

function countChannelItems(pairs: MemoryPair[], channelId: MemoryChannel) {
  const items = pairs.filter((pair) => matchesMemoryChannel(channelId, pair));
  return {
    itemCount: items.length,
    promptCount: items.filter(({ item }) => item.inPrompt).length,
  };
}

function channelLabel(copy: Copy, channelId: MemoryChannel) {
  if (channelId === "conversation") {
    return copy.conversationMemory;
  }
  if (channelId === "research") {
    return copy.researchMemory;
  }
  if (channelId === "self_evolution") {
    return copy.selfEvolutionMemory;
  }
  if (channelId === "supervised_evolution") {
    return copy.supervisedEvolutionMemory;
  }
  return copy.explicitReadMemory;
}

function channelHint(copy: Copy, channelId: MemoryChannel) {
  if (channelId === "conversation") {
    return copy.conversationMemoryHint;
  }
  if (channelId === "research") {
    return copy.researchMemoryHint;
  }
  if (channelId === "self_evolution") {
    return copy.selfEvolutionMemoryHint;
  }
  if (channelId === "supervised_evolution") {
    return copy.supervisedEvolutionMemoryHint;
  }
  return copy.explicitReadMemoryHint;
}

function itemChannelPills(copy: Copy, item: MemoryItem) {
  const channels = item.channels as MemoryChannel[];
  if (!channels.length) {
    return item.visibilityClass === "diagnostic"
      ? [{ label: copy.impactManualTitle, hint: copy.impactManualBody }]
      : [];
  }
  return channels.map((channelId) => ({
    label: channelLabel(copy, channelId),
    hint: channelHint(copy, channelId),
  }));
}

function channelFilterLabel(copy: Copy, channelFilter: ChannelFilter) {
  if (channelFilter === "conversation") {
    return copy.conversationMemory;
  }
  if (channelFilter === "research") {
    return copy.researchMemory;
  }
  if (channelFilter === "self_evolution") {
    return copy.selfEvolutionMemory;
  }
  if (channelFilter === "supervised_evolution") {
    return copy.supervisedEvolutionMemory;
  }
  if (channelFilter === "explicit_read") {
    return copy.explicitReadMemory;
  }
  return "";
}

function filterCount(pairs: MemoryPair[], filterMode: FilterMode) {
  return pairs.filter(({ item }) => itemMatchesFilter(item, filterMode)).length;
}

function manageFilterCount(pairs: MemoryPair[], filterMode: ManageFilterMode) {
  return pairs.filter(({ item }) => itemMatchesManageFilter(item, filterMode)).length;
}

function contentLanguage(contentType: string) {
  if (contentType === "json") {
    return "json";
  }
  if (contentType === "markdown") {
    return "markdown";
  }
  if (contentType === "html") {
    return "html";
  }
  return "text";
}

function impactCopy(copy: Copy, item: MemoryItem) {
  if (item.managedState?.disabled) {
    return {
      title: copy.disabledByUser,
      body: item.managedState.actionHint || copy.managementHint,
    };
  }
  if (item.inPrompt) {
    return {
      title: copy.impactPromptTitle,
      body: copy.impactPromptBody,
    };
  }
  if (item.agentVisible) {
    return {
      title: copy.impactVisibleTitle,
      body: copy.impactVisibleBody,
    };
  }
  return {
    title: copy.impactManualTitle,
    body: copy.impactManualBody,
  };
}

function buildInspectionText(copy: Copy, section: MemorySection, item: MemoryItem, url: string) {
  return [
    `${section.title} / ${item.title}`,
    `${copy.sourceOrigin}: ${sourceOriginLabel(section, item)}`,
    `${copy.sourcePath}: ${item.path || "-"}`,
    `${copy.sourceApi}: ${section.sourceApi || "-"}`,
    `${copy.visibility}: ${item.visibilityClass} · ${copy.agentVisibility}: ${section.agentVisibility}`,
    `${copy.usedBy}: ${item.usedBy.join(" · ") || "-"}`,
    url ? `URL: ${url}` : "",
  ]
    .filter(Boolean)
    .join("\n");
}

function buildMemorySearchParams(
  activeSectionId: string,
  activeItemId: string,
  activeFilter: FilterMode,
  activeManageFilter: ManageFilterMode,
  activeChannel: ChannelFilter,
  searchText: string,
  agentId = "",
) {
  const next = new URLSearchParams();
  if (agentId.trim()) {
    next.set("agentId", agentId.trim());
  }
  if (activeSectionId) {
    next.set("section", activeSectionId);
  }
  if (activeItemId) {
    next.set("item", activeItemId);
  }
  if (activeFilter !== "all") {
    next.set("filter", activeFilter);
  }
  if (activeManageFilter !== "all") {
    next.set("manage", activeManageFilter);
  }
  if (activeChannel) {
    next.set("channel", activeChannel);
  }
  if (searchText.trim()) {
    next.set("q", searchText.trim());
  }
  return next;
}

function buildMemoryLink(
  activeSectionId: string,
  activeItemId: string,
  activeFilter: FilterMode,
  activeManageFilter: ManageFilterMode,
  activeChannel: ChannelFilter,
  searchText: string,
  agentId = "",
) {
  if (typeof window === "undefined") {
    return "";
  }
  const next = buildMemorySearchParams(activeSectionId, activeItemId, activeFilter, activeManageFilter, activeChannel, searchText, agentId);
  const query = next.toString();
  return `${window.location.origin}${window.location.pathname}${query ? `?${query}` : ""}${window.location.hash}`;
}

function newCreateDraft(): MemoryManagementEditorDraft {
  return {
    mode: "create",
    sectionId: "user-managed-memory",
    itemId: "",
    title: "",
    summary: "",
    content: "",
  };
}

function draftFromItem(section: MemorySection, item: MemoryItem): MemoryManagementEditorDraft {
  return {
    mode: "edit",
    sectionId: section.id,
    itemId: item.id,
    title: item.title,
    summary: item.summary,
    content: item.content,
  };
}

function newOwnerSourceDraft(): MemoryKnowledgeOwnerSourceDraft {
  return {
    sourceType: "manual_user_entry",
    sourceRef: "{}",
    sourceCreatedAt: "",
    capturedBy: "",
    evidenceRange: "{}",
    title: "",
    summary: "",
    originalContent: "",
    originalFilename: "source.txt",
    sourceHash: "",
  };
}

function newProposalDraft(): ProposalDraft {
  return {
    sourceArtifactIds: "",
    proposedByAgentId: "",
    title: "",
    summary: "",
    content: "",
    tags: "",
  };
}

function newRatingDraft(): RatingDraft {
  return {
    actorAgentId: "",
    importanceLevel: "high",
    confidence: "0.8",
    stability: "evolving",
    scope: "team",
    reviewPriority: "elevated",
    markingReason: "",
  };
}

function newKnowledgeSearchDraft(): MemoryKnowledgeSearchDraft {
  return {
    query: "",
    tags: "",
    searchMode: "hybrid",
    ragTopK: 5,
    ragMaxContextChars: 1200,
  };
}

function projectMemoryProposalAgentLabel(proposal: AgentProjectMemoryUpdateProposal) {
  return [proposal.agentName, proposal.agentCode, proposal.agentId].map((value) => String(value || "").trim()).find(Boolean) ?? "-";
}

function projectMemoryProposalResolverLabel(resolvedBy: string | undefined, lang: "zh" | "en") {
  const value = String(resolvedBy || "").trim();
  if (!value) {
    return "-";
  }
  if (value.toLowerCase() === "coordinator") {
    return lang === "zh" ? "旧治理记录" : "legacy governance record";
  }
  if (value.toLowerCase() === "user") {
    return lang === "zh" ? "操作者" : "operator";
  }
  return value;
}

function projectMemoryProposalResolutionFallback(copy: Copy, status: MemoryProposalResolveStatus) {
  if (status === "applied") {
    return copy.projectMemoryQueueApply;
  }
  if (status === "rejected") {
    return copy.projectMemoryQueueReject;
  }
  if (status === "conflict") {
    return copy.projectMemoryQueueConflict;
  }
  return copy.projectMemoryQueueSupersede;
}

function parseJsonObject(text: string, fallback: Record<string, unknown> = {}) {
  const trimmed = text.trim();
  if (!trimmed) {
    return fallback;
  }
  const parsed = JSON.parse(trimmed) as unknown;
  if (!parsed || Array.isArray(parsed) || typeof parsed !== "object") {
    throw new Error("Expected a JSON object");
  }
  return parsed as Record<string, unknown>;
}

function commaList(value: string) {
  return value
    .split(",")
    .map((item) => item.trim())
    .filter(Boolean);
}

const MEMORY_LAYOUT_ID = WORKBENCH_LAYOUT_IDS.memory;
/** Pane ids stay "left"/"right" so existing pane-layouts.v1[memory] widths keep applying. */
const MEMORY_LEFT_PANE: PaneSpec = {
  id: "left",
  defaultWidth: 230,
  minWidth: 190,
  maxWidth: 300,
};
const MEMORY_RIGHT_PANE: PaneSpec = {
  id: "right",
  defaultWidth: 320,
  minWidth: 260,
  maxWidth: 420,
};
const MEMORY_SPLIT_RESIZE = {
  layoutId: MEMORY_LAYOUT_ID,
  sidebar: MEMORY_LEFT_PANE,
  aside: MEMORY_RIGHT_PANE,
} as const;

type MemoryRouteProps = {
  forcedView?: MemoryRouteView;
};

const MEMORY_VIEWS: Array<{ key: MemoryRouteView; href: string }> = [
  { key: "personal", href: "/memory" },
  { key: "team", href: "/memory/team" },
  { key: "manage", href: "/memory/manage" },
];

function memoryViewLabel(copy: Copy, view: MemoryRouteView) {
  if (view === "personal" || view === "agents") {
    return copy.personalView;
  }
  if (view === "team" || view === "knowledge") {
    return copy.teamView;
  }
  if (view === "library") {
    return copy.libraryView;
  }
  if (view === "effective") {
    return copy.effectiveView;
  }
  if (view === "manage") {
    return copy.manageView;
  }
  if (view === "sources") {
    return copy.sourcesView;
  }
  if (view === "graph") {
    return copy.graphView;
  }
  if (view === "cleanup") {
    return copy.cleanupView;
  }
  return copy.personalView;
}

function memoryPairPriority(pair: MemoryPair) {
  if (pair.item.managedState?.disabled || pair.item.managedState?.overridden) {
    return 0;
  }
  if (!pair.item.exists || pair.item.contentTruncated) {
    return 1;
  }
  if (pair.item.inPrompt) {
    return 2;
  }
  if (pair.item.agentVisible) {
    return 3;
  }
  if (pair.item.managedState?.userManaged) {
    return 4;
  }
  return 5;
}

function actorAgentIdForKnowledgeBase(base: TeamKnowledgeBase | null) {
  if (!base) {
    return "";
  }
  if (base.ownerType === "agent" && base.ownerId) {
    return base.ownerId;
  }
  const grants = base.acl.grants && typeof base.acl.grants === "object" ? base.acl.grants as Record<string, unknown> : {};
  for (const key of ["read", "review", "propose", "rate", "*"]) {
    const values = Array.isArray(grants[key]) ? grants[key] : [];
    const agentId = values.map((value) => String(value || "").trim()).find(Boolean);
    if (agentId) {
      return agentId;
    }
  }
  return "";
}

function actorAgentIdForKnowledgeContext(base: TeamKnowledgeBase | null, agents: AgentInstance[], preferredAgentId = "") {
  const preferred = preferredAgentId.trim();
  if (preferred) {
    return preferred;
  }
  const baseActor = actorAgentIdForKnowledgeBase(base);
  if (baseActor) {
    return baseActor;
  }
  const activeAgent = agents.find((agent) => agent.status !== "archived");
  return activeAgent?.agentId ?? "";
}

function appendAgentParam(params: URLSearchParams, agentId: string) {
  const normalized = agentId.trim();
  if (normalized) {
    params.set("agentId", normalized);
  }
  return params;
}

function knowledgeBaseRequestId(base: TeamKnowledgeBase | null) {
  return String(base?.scopedKnowledgeBaseId || base?.knowledgeBaseId || "").trim();
}

function normalizeSourceOwnerType(value: string | undefined | null): MemoryKnowledgeSourceOwnerType {
  return value === "agent" ? "agent" : "team";
}

function knowledgeBaseOwnerId(base: TeamKnowledgeBase | null) {
  if (!base) {
    return "";
  }
  return String(base.ownerId || (base.ownerType === "agent" ? base.agentId : base.teamId) || "").trim();
}

function policyTokenLabel(value: string | undefined, lang: "zh" | "en") {
  const normalized = String(value ?? "").trim().toLowerCase();
  const zh: Record<string, string> = {
    not_in_prompt: "不进提示词",
    conversation_context_only: "仅对话上下文",
    bounded_runtime_context: "受限运行上下文",
    proposal_and_rating_suggestion_only: "仅提案与评级建议",
    agent_runtime_dependent: "随 Agent 运行态",
    clear: "无待办",
  };
  const en: Record<string, string> = {
    not_in_prompt: "Not in prompt",
    conversation_context_only: "Conversation only",
    bounded_runtime_context: "Bounded runtime",
    proposal_and_rating_suggestion_only: "Proposal/rating only",
    agent_runtime_dependent: "Agent runtime",
    clear: "Clear",
  };
  return (lang === "zh" ? zh : en)[normalized] || normalized || "-";
}

function memoryDomainDisplayLabel(label: string | undefined, domainId: string | undefined, lang: "zh" | "en") {
  const candidates = [domainId, label].map((value) => String(value || "").trim().toLowerCase().replace(/\s+/g, "_")).filter(Boolean);
  const zh: Record<string, string> = {
    agent_private_memory: "Agent 私有",
    agent_formal_knowledge_base: "Agent 正式知识",
    agent_formal_knowledge: "Agent 正式知识",
    team_knowledge_base: "团队知识库",
    team_knowledge: "团队知识库",
    team_chat_refinement: "群聊精炼",
    self_evolution_evidence: "自进化证据",
    supervised_evolution_evidence: "监督证据",
    external_search_and_pdf: "外部搜索/PDF",
  };
  const en: Record<string, string> = {
    agent_private_memory: "Agent private",
    agent_formal_knowledge_base: "Agent knowledge",
    agent_formal_knowledge: "Agent knowledge",
    team_knowledge_base: "Team knowledge",
    team_knowledge: "Team knowledge",
    team_chat_refinement: "Chat refinement",
    self_evolution_evidence: "Self-evolution",
    supervised_evolution_evidence: "Supervised evidence",
    external_search_and_pdf: "External/PDF",
  };
  const map = lang === "zh" ? zh : en;
  const match = candidates.map((key) => map[key]).find(Boolean);
  return match || label || domainId || "-";
}

function memoryDomainOwnerLabel(owner: string | undefined, lang: "zh" | "en") {
  const normalized = String(owner ?? "").trim().toLowerCase();
  if (!normalized) return "-";
  if (lang !== "zh") return owner || "-";
  if (normalized.includes("agent")) return "Agent";
  if (normalized.includes("team")) return "团队";
  if (normalized.includes("research") || normalized.includes("parser")) return "研究管线";
  if (normalized.includes("self evolution")) return "自进化";
  if (normalized.includes("supervised")) return "监督进化";
  return owner || "-";
}

function memoryBoundaryLabel(boundary: string | undefined, lang: "zh" | "en") {
  const normalized = String(boundary ?? "").trim().toLowerCase();
  if (!normalized) return "-";
  const token = policyTokenLabel(boundary, lang);
  if (token !== normalized) return token;
  if (lang !== "zh") return boundary || "-";
  if (normalized.includes("private identity") || normalized.includes("working notes")) return "私有边界";
  if (normalized.includes("group chat") || normalized.includes("proposal material")) return "仅作来源";
  if (normalized.includes("review")) return "需审核";
  return "受控写入";
}

function cleanupTargetKey(target: MemoryCleanupTargetRequest) {
  return [
    target.targetType,
    target.ownerType ?? "",
    target.ownerId ?? "",
    target.agentId ?? "",
    target.teamId ?? "",
    target.scopedKnowledgeBaseId ?? "",
    target.knowledgeBaseId ?? "",
  ].filter(Boolean).join(":");
}

function cleanupOwnerIdForBase(base: TeamKnowledgeBase) {
  return String(base.ownerId || (base.ownerType === "agent" ? base.agentId : base.teamId) || "").trim();
}

function cleanupOwnerLabelForBase(base: TeamKnowledgeBase, lang: "zh" | "en") {
  if (base.ownerType === "agent") {
    return `${lang === "zh" ? "Agent" : "Agent"} ${base.agentName || base.ownerId || base.agentId || "-"}`;
  }
  return `${lang === "zh" ? "团队" : "Team"} ${base.teamName || base.ownerId || base.teamId || "-"}`;
}

function formatByteCount(value: number) {
  const bytes = Number.isFinite(value) ? Math.max(0, value) : 0;
  if (bytes >= 1024 * 1024) {
    return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  }
  if (bytes >= 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }
  return `${bytes} B`;
}

function invalidateKnowledgeDashboard(queryClient: ReturnType<typeof useQueryClient>, agentId = "") {
  void queryClient.invalidateQueries({ queryKey: queryKeys.knowledgeDashboardSnapshot(agentId) });
}

function invalidateMemoryQueries(queryClient: ReturnType<typeof useQueryClient>) {
  void queryClient.invalidateQueries({ queryKey: queryKeys.memoryOverview() });
  void queryClient.invalidateQueries({ queryKey: queryKeys.memoryItemDetails() });
  void queryClient.invalidateQueries({ queryKey: queryKeys.githubProjectLibrary() });
  void queryClient.invalidateQueries({ queryKey: ["memory", "agents"] });
}

function memoryBodyKind(view: MemoryRouteView): MemoryBodyKind {
  if (view === "knowledge") return "knowledge";
  if (view === "graph") return "graph";
  if (isPersonalMemoryView(view)) return "personal";
  if (view === "team" || isLibraryMemoryView(view)) return "cards";
  return "ops";
}

export function MemoryRoute({ forcedView = "personal" }: MemoryRouteProps) {
  const { lang } = useShellI18n();
  const copy = COPY[lang];
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const pageVisible = usePageVisibility();
  const [searchParams, setSearchParams] = useSearchParams();
  const searchParamText = searchParams.toString();
  const [activeSectionId, setActiveSectionId] = useState(() => searchParams.get("section") ?? "");
  const [activeItemId, setActiveItemId] = useState(() => searchParams.get("item") ?? "");
  const [activeFilter, setActiveFilter] = useState<FilterMode>(() => normalizeFilterMode(searchParams.get("filter")));
  const [activeManageFilter, setActiveManageFilter] = useState<ManageFilterMode>(() => normalizeManageFilterMode(searchParams.get("manage")));
  const [activeChannel, setActiveChannel] = useState<ChannelFilter>(() => normalizeChannelFilter(searchParams.get("channel")));
  const [searchText, setSearchText] = useState(() => searchParams.get("q") ?? "");
  const requestedKnowledgeActorAgentId = (searchParams.get("agentId") ?? "").trim();
  const requestedTeamId = (searchParams.get("teamId") ?? "").trim();
  const requestedKnowledgeBaseId = (searchParams.get("knowledgeBaseId") ?? "").trim();
  const requestedGraphNodeId = (searchParams.get("nodeId") ?? "").trim();
  const [copyFeedback, setCopyFeedback] = useState<{ tone: "idle" | "success" | "error"; text: string }>({
    tone: "idle",
    text: "",
  });
  const [editDraft, setEditDraft] = useState<MemoryManagementEditorDraft | null>(null);
  const [selectedMemoryKeys, setSelectedMemoryKeys] = useState<string[]>([]);
  const [mutationFeedback, setMutationFeedback] = useState<{ tone: "idle" | "success" | "error"; text: string }>({
    tone: "idle",
    text: "",
  });
  const [bulkActionPending, setBulkActionPending] = useState<BulkMemoryAction | null>(null);
  const [activeKnowledgeBaseId, setActiveKnowledgeBaseId] = useState("");
  const [activeKnowledgeWorkspaceMode, setActiveKnowledgeWorkspaceMode] = useState<KnowledgeWorkspaceMode>("sources");
  const [showOwnerSourceForm, setShowOwnerSourceForm] = useState(false);
  const [sourceOwnerType, setSourceOwnerType] = useState<MemoryKnowledgeSourceOwnerType>("team");
  const [sourceOwnerId, setSourceOwnerId] = useState("");
  const [sourceInboxStatus, setSourceInboxStatus] = useState<MemoryKnowledgeSourceInboxStatusFilter>("pending");
  const [ownerSourceDraft, setOwnerSourceDraft] = useState<MemoryKnowledgeOwnerSourceDraft>(() => newOwnerSourceDraft());
  const [sourceReviewNote, setSourceReviewNote] = useState("");
  const [duplicateCentralSourceId, setDuplicateCentralSourceId] = useState("");
  const [proposalDraft, setProposalDraft] = useState<ProposalDraft>(() => newProposalDraft());
  const [ratingDraft, setRatingDraft] = useState<RatingDraft>(() => newRatingDraft());
  const [knowledgeSearchDraft, setKnowledgeSearchDraft] = useState<MemoryKnowledgeSearchDraft>(() => newKnowledgeSearchDraft());
  const [ratingSuggestionStatus, setRatingSuggestionStatus] = useState<RatingSuggestionStatusFilter>("pending");
  const [ratingSuggestionPriority, setRatingSuggestionPriority] = useState<RatingSuggestionPriorityFilter>("all");
  const [selectedRatingSuggestionIds, setSelectedRatingSuggestionIds] = useState<string[]>([]);
  const [selectedInboxSourceIds, setSelectedInboxSourceIds] = useState<string[]>([]);
  const [traceTargetId, setTraceTargetId] = useState("");
  const [selectedAgentMemoryItemId, setSelectedAgentMemoryItemId] = useState("");
  const [graphSearchText, setGraphSearchText] = useState("");
  const [activeGraphNodeType, setActiveGraphNodeType] = useState("");
  const [selectedGraphNodeId, setSelectedGraphNodeId] = useState(() => requestedGraphNodeId);
  const [selectedCleanupTargetKeys, setSelectedCleanupTargetKeys] = useState<string[]>([]);
  const [cleanupConfirmationText, setCleanupConfirmationText] = useState("");
  const [cleanupPreview, setCleanupPreview] = useState<MemoryCleanupPreviewResponse | null>(null);
  const [cleanupExecution, setCleanupExecution] = useState<MemoryCleanupExecuteResponse | null>(null);
  const [cleanupFeedback, setCleanupFeedback] = useState<{ tone: "idle" | "success" | "error"; text: string }>({
    tone: "idle",
    text: "",
  });
  const [knowledgeFeedback, setKnowledgeFeedback] = useState<{ tone: "idle" | "success" | "error"; text: string }>({
    tone: "idle",
    text: "",
  });
  const [memoryProposalStatusFilter, setMemoryProposalStatusFilter] = useState<MemoryProposalStatusFilter>("pending");
  const [memoryProposalResolutionNotes, setMemoryProposalResolutionNotes] = useState<Record<string, string>>({});

  const {
    overviewQuery,
    projectMemoryUpdatesQuery,
    memoryUsageContractQuery,
    agentsQuery,
    agentMemoryInventoryQuery,
    agentMemoryDetailQuery,
    knowledgeDashboardSnapshotQuery,
    teamKnowledgeCatalogQuery,
    memoryKnowledgeGraphQuery,
    memoryKnowledgeGraphNodeDetailQuery,
    githubProjectLibraryQuery,
    knowledgeActorAgents,
    agentMemoryInventoryAgents,
    selectedAgentMemoryAgentId,
    fallbackKnowledgeActorAgentId,
  } = useMemoryCoreQueries({
    pageVisible,
    forcedView,
    memoryProposalStatusFilter,
    requestedKnowledgeActorAgentId,
    requestedTeamId,
    selectedGraphNodeId,
  });

  const {
    memoryMutation,
    deleteMemoryMutation,
    restoreMemoryMutation,
    projectMemoryUpdateResolveMutation,
    cleanupPreviewMutation,
    cleanupExecuteMutation,
  } = useMemoryItemMutations({
    copy,
    setEditDraft,
    setActiveSectionId,
    setActiveItemId,
    setMutationFeedback,
    setMemoryProposalResolutionNotes,
    setCleanupPreview,
    setCleanupExecution,
    setCleanupConfirmationText,
    setCleanupFeedback,
    fallbackKnowledgeActorAgentId,
    requestedTeamId,
    invalidateMemoryQueries,
    invalidateKnowledgeDashboard,
  });

  const {
    proposalMutation,
    reviewMutation,
    ratingMutation,
    ratingSuggestionReviewMutation,
    ratingSuggestionBulkReviewMutation,
    sourceInboxCollectMutation,
    sourceInboxReviewMutation,
    sourceInboxBulkReviewMutation,
    centralSourceAttachMutation,
  } = useMemoryKnowledgeMutations({
    copy,
    setProposalDraft,
    setOwnerSourceDraft,
    setKnowledgeFeedback,
    setSelectedRatingSuggestionIds,
    newProposalDraft,
    newOwnerSourceDraft,
    commaList,
    parseJsonObject,
    getActiveKnowledgeActorAgentId: () => activeKnowledgeActorAgentId,
    getActiveKnowledgeBaseForItems: () => activeKnowledgeBaseForItems,
    getKnowledgeSearchDraft: () => knowledgeSearchDraft,
    getActiveSourceOwnerType: () => activeSourceOwnerType,
    getActiveSourceOwnerId: () => activeSourceOwnerId,
    getActiveSourceInboxStatus: () => activeSourceInboxStatus,
    getSourceReviewNote: () => sourceReviewNote,
    getDuplicateCentralSourceId: () => duplicateCentralSourceId,
    invalidateMemoryQueries,
    invalidateKnowledgeDashboard,
  });

  const overview = overviewQuery.data;
  const projectMemoryUpdateProposals = projectMemoryUpdatesQuery.data ?? [];
  const pendingProjectMemoryProposalCount = projectMemoryUpdateProposals.filter((proposal) => proposal.status === "pending").length;
  const projectMemoryProposalLaneCount = new Set(projectMemoryUpdateProposals.map((proposal) => proposal.laneId).filter(Boolean)).size;
  const memoryUsageContract = memoryUsageContractQuery.data;
  const sections = overview?.sections ?? [];
  const selectedAgentMemoryListAgent = selectedAgentMemoryAgentId
    ? agentMemoryInventoryAgents.find((agent) => agent.agentId === selectedAgentMemoryAgentId) ?? null
    : null;
  const selectedAgentMemoryAgent = agentMemoryDetailQuery.data?.selectedAgent ?? selectedAgentMemoryListAgent;
  const selectedAgentMemoryItems = selectedAgentMemoryAgent?.items ?? [];
  const selectedAgentMemoryItem =
    selectedAgentMemoryItems.find((item) => item.id === selectedAgentMemoryItemId)
    ?? selectedAgentMemoryItems[0]
    ?? null;
  const knowledgeDashboardSnapshot = knowledgeDashboardSnapshotQuery.data;
  const knowledgeOverview = knowledgeDashboardSnapshot?.overview;
  const knowledgeSteward = knowledgeDashboardSnapshot?.steward;
  const knowledgeStewardRecommendations = knowledgeDashboardSnapshot?.recommendations.recommendations ?? [];
  const knowledgeStewardWorkbench = knowledgeDashboardSnapshot?.workbench;
  const knowledgeOperationsHealth = knowledgeDashboardSnapshot?.operationsHealth;
  const knowledgeGovernancePlan = knowledgeDashboardSnapshot?.governancePlan;
  const knowledgeBases = knowledgeOverview?.knowledgeBases ?? [];
  const teamCatalogBases = teamKnowledgeCatalogQuery.data?.knowledgeBases ?? [];
  const teamCatalogSettled = (teamKnowledgeCatalogQuery.data?.agentId ?? "") === requestedKnowledgeActorAgentId;
  const knowledgeSelectionBases = forcedView === "team" ? teamCatalogBases : knowledgeBases;
  const requestedTeamKnowledgeBase =
    knowledgeSelectionBases.find((base) => {
      const requestId = knowledgeBaseRequestId(base);
      if (requestedKnowledgeBaseId && (
        requestId === requestedKnowledgeBaseId
        || base.knowledgeBaseId === requestedKnowledgeBaseId
        || base.scopedKnowledgeBaseId === requestedKnowledgeBaseId
      )) {
        return true;
      }
      if (requestedKnowledgeBaseId || !requestedTeamId) {
        return false;
      }
      const ownerId = knowledgeBaseOwnerId(base);
      return String(base.ownerType || "team") === "team" && (ownerId === requestedTeamId || base.teamId === requestedTeamId);
    }) ?? null;
  const activeKnowledgeBase: TeamKnowledgeBase | null =
    knowledgeSelectionBases.find((base) => knowledgeBaseRequestId(base) === activeKnowledgeBaseId)
    ?? (isTeamMemoryView(forcedView) ? null : knowledgeSelectionBases[0] ?? null);
  const teamBaseReadable = forcedView === "team" && teamCatalogSettled && Boolean(activeKnowledgeBase?.permissions.canRead);
  const activeKnowledgeBaseForItems = forcedView === "team"
    ? (teamBaseReadable ? knowledgeBaseRequestId(activeKnowledgeBase) : "")
    : knowledgeBaseRequestId(activeKnowledgeBase);
  const activeKnowledgeActorAgentId = forcedView === "team"
    ? requestedKnowledgeActorAgentId
    : actorAgentIdForKnowledgeContext(activeKnowledgeBase, knowledgeActorAgents, fallbackKnowledgeActorAgentId);
  const {
    knowledgeItemsQuery,
    knowledgeSearchQuery,
    knowledgeRagHealthQuery,
    knowledgeSemanticIndexHealthQuery,
    knowledgeRagRetrieveQuery,
    ratingSuggestionsQuery,
    permissionAuditQuery,
    governanceTasksQuery,
    ingestionAdaptersQuery,
    knowledgeTraceQuery,
    sourceInboxQuery,
    centralSourcesQuery,
  } = useMemoryKnowledgeQueries({
    pageVisible,
    forcedView,
    activeKnowledgeBaseForItems,
    activeKnowledgeActorAgentId,
    knowledgeSearchDraft,
    ratingSuggestionStatus,
    ratingSuggestionPriority,
    traceTargetId,
    sourceOwnerType,
    sourceOwnerId,
    sourceInboxStatus: sourceInboxStatus as any,
  });
  const knowledgeItems = ((knowledgeItemsQuery.data as any)?.items ?? []) as any[];
  const knowledgeItemsPending = Boolean(activeKnowledgeBaseForItems && activeKnowledgeActorAgentId) && knowledgeItemsQuery.isPending;
  const cleanupTargetOptions = useMemo<CleanupTargetOption[]>(() => {
    const options: CleanupTargetOption[] = [
      {
        key: "global_runtime_memory",
        label: copy.cleanupGlobalRuntime,
        detail: lang === "zh" ? "影响整个工作区的运行记忆，删除后无法恢复。" : "Removes runtime memories across the workspace. This cannot be undone.",
        target: { targetType: "global_runtime_memory" },
        risk: "critical",
      },
      {
        key: "sqlite_database_compact",
        label: copy.cleanupSqliteCompact,
        detail: lang === "zh" ? "回收数据库中的闲置空间，保留记忆内容。请在空闲时操作。" : "Reclaim unused storage without deleting records. Run when idle.",
        target: { targetType: "sqlite_database_compact" },
        risk: "high",
      },
      {
        key: "evaluation_artifacts",
        label: copy.cleanupEvaluationArtifacts,
        detail: lang === "zh" ? "移除评测候选及队列记录。" : "Remove evaluation candidates and queue records.",
        target: { targetType: "evaluation_artifacts" },
        risk: "critical",
      },
      {
        key: "session_artifacts",
        label: copy.cleanupSessionArtifacts,
        detail: lang === "zh" ? "移除保存的对话和附件。" : "Remove saved conversations and attachments.",
        target: { targetType: "session_artifacts" },
        risk: "critical",
      },
      {
        key: "legacy_log_info",
        label: copy.cleanupLegacyLogInfo,
        detail: lang === "zh" ? "移除旧版运行日志。" : "Remove legacy logs.",
        target: { targetType: "legacy_log_info" },
        risk: "critical",
      },
      {
        key: "runtime_scene_logs",
        label: copy.cleanupRuntimeSceneLogs,
        detail: lang === "zh" ? "移除用于排查问题的运行日志。" : "Remove runtime logs used for troubleshooting.",
        target: { targetType: "runtime_scene_logs" },
        risk: "critical",
      },
      {
        key: "team_archive_artifacts",
        label: copy.cleanupTeamArchiveArtifacts,
        detail: lang === "zh" ? "移除各团队保存的归档证据。" : "Remove archived team evidence.",
        target: { targetType: "team_archive_artifacts" },
        risk: "critical",
      },
    ];
    const addOption = (option: Omit<CleanupTargetOption, "key">) => {
      const key = cleanupTargetKey(option.target);
      if (!options.some((item) => item.key === key)) {
        options.push({ ...option, key });
      }
    };
    knowledgeActorAgents
      .filter((agent) => agent.status !== "archived")
      .forEach((agent) => {
        const agentName = agent.displayName || agent.agentCode || agent.agentId;
        addOption({
          label: `${copy.cleanupAgentPrivate} · ${agentName}`,
          detail: agent.workspacePath ? `${agent.workspacePath}/memory` : `workspace/agents/${agent.agentId}/memory`,
          target: { targetType: "agent_private_memory", agentId: agent.agentId },
          risk: "critical",
        });
        addOption({
          label: `${copy.cleanupAgentFormalKnowledge} · ${agentName}`,
          detail: agent.workspacePath ? `${agent.workspacePath}/knowledge` : `workspace/agents/${agent.agentId}/knowledge`,
          target: { targetType: "agent_formal_knowledge", agentId: agent.agentId },
          risk: "critical",
        });
        addOption({
          label: `${copy.cleanupAgentMemoryPolicy} · ${agentName}`,
          detail: agent.memoryPolicyId || `memory-${agent.agentId}`,
          target: { targetType: "agent_memory_policy", agentId: agent.agentId },
          risk: "high",
        });
      });
    knowledgeBases.forEach((base) => {
      const ownerId = cleanupOwnerIdForBase(base);
      const ownerType = String(base.ownerType || "team");
      if (ownerId && ownerType === "team") {
        addOption({
          label: `${copy.cleanupTeamKnowledge} · ${base.teamName || ownerId}`,
          detail: `workspace/teams/${ownerId}/knowledge`,
          target: { targetType: "team_knowledge", teamId: ownerId, ownerType: "team", ownerId },
          risk: "critical",
        });
      }
      if (ownerId && (ownerType === "team" || ownerType === "agent")) {
        addOption({
          label: `${copy.cleanupKnowledgeBase} · ${base.name}`,
          detail: `${cleanupOwnerLabelForBase(base, lang)} · ${base.scopedKnowledgeBaseId || base.knowledgeBaseId}`,
          target: {
            targetType: "knowledge_base",
            ownerType,
            ownerId,
            teamId: ownerType === "team" ? ownerId : "",
            agentId: ownerType === "agent" ? ownerId : "",
            knowledgeBaseId: base.knowledgeBaseId,
            scopedKnowledgeBaseId: base.scopedKnowledgeBaseId || "",
          },
          risk: "critical",
        });
      }
    });
    return options;
  }, [copy, knowledgeActorAgents, knowledgeBases, lang]);
  const selectedCleanupTargets = useMemo(
    () =>
      cleanupTargetOptions
        .filter((option) => selectedCleanupTargetKeys.includes(option.key))
        .map((option) => option.target),
    [cleanupTargetOptions, selectedCleanupTargetKeys],
  );
  const activeSourceOwnerType = sourceOwnerType;
  const activeSourceOwnerId = sourceOwnerId.trim();
  const activeSourceInboxStatus = sourceInboxStatus === "all" ? "" : sourceInboxStatus;
  const knowledgeSearchResults = knowledgeSearchQuery.data?.results ?? [];
  const knowledgeRagContexts = knowledgeRagRetrieveQuery.data?.contexts ?? [];
  const ownerInboxSources = sourceInboxQuery.data?.sources ?? [];
  const centralSources = centralSourcesQuery.data?.centralSources ?? [];
  const knowledgeRagHealth = knowledgeRagHealthQuery.data;
  const knowledgeSemanticIndexHealth = knowledgeSemanticIndexHealthQuery.data;
  const localRagProviderHealth = knowledgeRagHealth?.providers.find((provider) => provider.provider === "local") ?? knowledgeRagHealth?.providers[0];
  const knowledgeRagPolicy = knowledgeRagHealth?.retrievalPolicy ?? knowledgeRagRetrieveQuery.data?.retrievalPolicy;
  const ratingSuggestions = (ratingSuggestionsQuery.data?.suggestions ?? []).filter((suggestion) =>
    ratingSuggestionPriority === "all" ? true : suggestion.reviewPriority === ratingSuggestionPriority,
  );
  const pendingVisibleRatingSuggestions = ratingSuggestions.filter((suggestion) => suggestion.status === "pending");
  const selectedVisibleRatingSuggestionIds = selectedRatingSuggestionIds.filter((suggestionId) =>
    pendingVisibleRatingSuggestions.some((suggestion) => suggestion.suggestionId === suggestionId),
  );
  const permissionAudit = permissionAuditQuery.data;
  const governanceTasks = governanceTasksQuery.data?.tasks ?? [];
  const ingestionAdapters = ingestionAdaptersQuery.data?.adapters ?? [];
  const graphPayload = memoryKnowledgeGraphQuery.data;
  const selectedGraphNode = selectedGraphNodeId ? graphPayload?.nodes.find((node) => node.id === selectedGraphNodeId) ?? null : null;
  const selectedGraphDetailItems = memoryKnowledgeGraphNodeDetailQuery.data?.contentItems ?? selectedGraphNode?.contentItems ?? [];
  const graphNodeById = useMemo(() => new Map((graphPayload?.nodes ?? []).map((node) => [node.id, node])), [graphPayload?.nodes]);
  const selectedGraphRelations = useMemo(() => {
    if (!selectedGraphNode) {
      return { incoming: [] as MemoryGraphRelation[], outgoing: [] as MemoryGraphRelation[] };
    }
    const graphEdges = graphPayload?.edges ?? [];
    const incoming = graphEdges
      .filter((edge) => edge.target === selectedGraphNode.id)
      .flatMap((edge) => {
        const neighbor = graphNodeById.get(edge.source);
        return neighbor ? [{ edge, neighbor }] : [];
      })
      .slice(0, 8);
    const outgoing = graphEdges
      .filter((edge) => edge.source === selectedGraphNode.id)
      .flatMap((edge) => {
        const neighbor = graphNodeById.get(edge.target);
        return neighbor ? [{ edge, neighbor }] : [];
      })
      .slice(0, 8);
    return { incoming, outgoing };
  }, [graphNodeById, graphPayload?.edges, selectedGraphNode]);
  const selectedGraphChildren = useMemo(() => {
    if (!selectedGraphNode) {
      return [] as MemoryKnowledgeGraphNode[];
    }
    return (selectedGraphNode.childNodeIds ?? []).flatMap((nodeId) => {
      const child = graphNodeById.get(nodeId);
      return child ? [child] : [];
    });
  }, [graphNodeById, selectedGraphNode]);
  const selectGraphNode = (nodeId: string) => {
    setGraphSearchText("");
    setActiveGraphNodeType("");
    setSelectedGraphNodeId(nodeId);
  };
  const selectTeamLibrary = (id: string, creatorId?: string) => {
    const next = new URLSearchParams(searchParams);
    next.delete("teamId");
    next.delete("item");
    if (id) next.set("knowledgeBaseId", id);
    else next.delete("knowledgeBaseId");
    if (creatorId) {
      next.set("agentId", creatorId);
      next.delete("q");
      setSearchText("");
    }
    setActiveItemId("");
    setActiveKnowledgeBaseId(id);
    setSearchParams(next);
  };
  const changeTeamReader = (agentId: string) => {
    const next = new URLSearchParams(searchParams);
    if (agentId.trim()) {
      next.set("agentId", agentId.trim());
    } else {
      next.delete("agentId");
    }
    setSearchParams(next);
  };
  const teamReaderLabel = (agentId: string) => {
    const match = knowledgeActorAgents.find((agent) => agent.agentId === agentId);
    return match?.displayName || match?.agentCode || agentId;
  };
  const changeGraphScope = (agentId: string, teamId = "") => {
    setGraphSearchText("");
    setActiveGraphNodeType("");
    setSelectedGraphNodeId("");
    const next = new URLSearchParams(searchParams);
    next.set("agentId", agentId);
    if (teamId) next.set("teamId", teamId);
    else next.delete("teamId");
    next.delete("knowledgeBaseId");
    next.delete("nodeId");
    setSearchParams(next);
  };
  const graphTypeEntries = useMemo(
    () => Object.entries(graphPayload?.summary.nodeTypeCounts ?? {}).sort((left, right) => right[1] - left[1]),
    [graphPayload?.summary.nodeTypeCounts],
  );
  useEffect(() => {
    if (activeGraphNodeType && !graphTypeEntries.some(([type]) => type === activeGraphNodeType)) {
      setActiveGraphNodeType("");
    }
  }, [activeGraphNodeType, graphTypeEntries]);
  useEffect(() => {
    if (graphPayload && selectedGraphNodeId && !graphPayload.nodes.some((node) => node.id === selectedGraphNodeId)) {
      setSelectedGraphNodeId("");
    }
  }, [graphPayload?.nodes, selectedGraphNodeId]);
  const allPairs = useMemo(() => flattenSections(sections), [sections]);
  const runtimePairs = useMemo(
    () =>
      allPairs
        .filter(({ item }) => item.inPrompt || item.agentVisible)
        .sort((left, right) => memoryPairPriority(left) - memoryPairPriority(right))
        .slice(0, 8),
    [allPairs],
  );
  const manageablePairs = useMemo(
    () => allPairs.filter(({ item }) => itemIsManageable(item)),
    [allPairs],
  );
  const managedStateCount = manageablePairs.filter(
    ({ item }) => item.managedState?.userManaged || item.managedState?.disabled || item.managedState?.overridden,
  ).length;
  const disabledOrOverriddenCount = allPairs.filter(
    ({ item }) => item.managedState?.disabled || item.managedState?.overridden,
  ).length;
  const matrixCards = useMemo(
    () => [
      {
        id: "conversation",
        channel: "conversation" as const,
        title: copy.conversationMemory,
        hint: copy.conversationMemoryHint,
        ...countChannelItems(allPairs, "conversation"),
      },
      {
        id: "research",
        channel: "research" as const,
        title: copy.researchMemory,
        hint: copy.researchMemoryHint,
        ...countChannelItems(allPairs, "research"),
      },
      {
        id: "self",
        channel: "self_evolution" as const,
        title: copy.selfEvolutionMemory,
        hint: copy.selfEvolutionMemoryHint,
        ...countChannelItems(allPairs, "self_evolution"),
      },
      {
        id: "supervised",
        channel: "supervised_evolution" as const,
        title: copy.supervisedEvolutionMemory,
        hint: copy.supervisedEvolutionMemoryHint,
        ...countChannelItems(allPairs, "supervised_evolution"),
      },
      {
        id: "explicit",
        channel: "explicit_read" as const,
        title: copy.explicitReadMemory,
        hint: copy.explicitReadMemoryHint,
        ...countChannelItems(allPairs, "explicit_read"),
      },
    ],
    [allPairs, copy],
  );
  // One traversal derives the three section projections (source metrics, the
  // visible list, the manage list) instead of three full O(sections×items)
  // filter scans over the same items.
  const { visibleSectionsBySource, visibleSections, manageSections } = useMemo(() => {
    const query = normalizeText(searchText);
    const bySource: MemorySection[] = [];
    const visible: MemorySection[] = [];
    const manage: MemorySection[] = [];
    for (const section of sections) {
      const filteredItems = section.items.filter(
        (item) =>
          itemMatchesFilter(item, activeFilter)
          && itemMatchesChannelFilter(item, activeChannel)
          && (!query || searchTarget(section, item).includes(query)),
      );
      // filterSections keeps empty sections only while no search query is active.
      if (filteredItems.length > 0 || !query) {
        bySource.push({ ...section, items: filteredItems });
        if (!activeSectionId || section.id === activeSectionId) {
          visible.push({ ...section, items: filteredItems });
        }
      }
      if (!activeSectionId || section.id === activeSectionId) {
        const manageItems = filteredItems.filter(
          (item) => itemIsManageable(item) && itemMatchesManageFilter(item, activeManageFilter),
        );
        if (manageItems.length > 0) {
          manage.push({ ...section, items: manageItems });
        }
      }
    }
    return { visibleSectionsBySource: bySource, visibleSections: visible, manageSections: manage };
  }, [activeChannel, activeFilter, activeManageFilter, activeSectionId, searchText, sections]);
  const sourceSectionMetrics = useMemo(
    () =>
      new Map(
        visibleSectionsBySource.map((section) => [
          section.id,
          {
            itemCount: section.items.length,
            promptCount: section.items.filter((item) => item.inPrompt).length,
          },
        ]),
      ),
    [visibleSectionsBySource],
  );
  const filterOptions = useMemo(
    () => [
      { id: "all" as const, label: copy.filterAll, count: filterCount(allPairs, "all") },
      { id: "prompt" as const, label: copy.filterPrompt, count: filterCount(allPairs, "prompt") },
      { id: "visible" as const, label: copy.filterVisible, count: filterCount(allPairs, "visible") },
      { id: "manual" as const, label: copy.filterManual, count: filterCount(allPairs, "manual") },
      { id: "missing" as const, label: copy.filterMissing, count: filterCount(allPairs, "missing") },
    ],
    [allPairs, copy],
  );
  const manageFilterOptions = useMemo(
    () => [
      { id: "all" as const, label: copy.manageFilterAll, count: manageFilterCount(manageablePairs, "all") },
      { id: "prompt" as const, label: copy.manageFilterPrompt, count: manageFilterCount(manageablePairs, "prompt") },
      { id: "editable" as const, label: copy.manageFilterEditable, count: manageFilterCount(manageablePairs, "editable") },
      { id: "changed" as const, label: copy.manageFilterChanged, count: manageFilterCount(manageablePairs, "changed") },
      { id: "missing" as const, label: copy.manageFilterMissing, count: manageFilterCount(manageablePairs, "missing") },
    ],
    [copy, manageablePairs],
  );
  const manageableSectionMetrics = useMemo(
    () =>
      new Map(
        sections.map((section) => {
          const items = section.items.filter((item) => itemIsManageable(item));
          return [section.id, items.length] as const;
        }),
      ),
    [sections],
  );
  const activeDisplaySections = forcedView === "manage" ? manageSections : visibleSections;
  const flatVisibleItems = useMemo(
    () =>
      activeDisplaySections.flatMap((section) =>
        section.items.map((item) => ({
          section,
          item,
        })),
      ),
    [activeDisplaySections],
  );
  const activePair =
    activeItemId
      ? flatVisibleItems.find(({ item }) => item.id === activeItemId) ?? null
      : null;
  const activePairKey = activePair ? pairSelectionKey(activePair.section.id, activePair.item.id) : "";
  const activeItem = activePair?.item ?? null;
  const activeSection = activePair?.section ?? null;
  const activeItemDetailQuery = useQuery({
    queryKey: queryKeys.memoryItemDetail(activeSection?.id ?? "", activeItem?.id ?? ""),
    queryFn: ({ signal }) =>
      fetchMemoryItemDetail<MemoryItemDetailPayload>(
        activeSection?.id ?? "",
        activeItem?.id ?? "",
        { signal },
      ),
    enabled: Boolean(activeSection?.id && activeItem?.id && activeItem.contentDeferred),
    refetchInterval: false,
  });
  const resolvedActiveItem = activeItemDetailQuery.data?.item ?? activeItem;
  const activeImpact = resolvedActiveItem ? impactCopy(copy, resolvedActiveItem) : null;
  const selectedMemoryKeySet = useMemo(() => new Set(selectedMemoryKeys), [selectedMemoryKeys]);
  const selectedMemoryPairs = useMemo(
    () => manageablePairs.filter(({ section, item }) => selectedMemoryKeySet.has(pairSelectionKey(section.id, item.id))),
    [manageablePairs, selectedMemoryKeySet],
  );
  const visibleManagePairs = forcedView === "manage" ? flatVisibleItems : [];
  const visibleSelectableKeys = useMemo(
    () => visibleManagePairs.map(({ section, item }) => pairSelectionKey(section.id, item.id)),
    [visibleManagePairs],
  );
  const allVisibleSelected =
    visibleSelectableKeys.length > 0 && visibleSelectableKeys.every((key) => selectedMemoryKeySet.has(key));
  const selectedDisablePairs = selectedMemoryPairs.filter(({ item }) => item.managedState?.deletable);
  const selectedRestorePairs = selectedMemoryPairs.filter(({ item }) => item.managedState?.restorable);
  const hasOverviewSections = sections.length > 0;
  const showBlockingOverviewError = overviewQuery.isError && !hasOverviewSections;
  const showRefreshNotice = overviewQuery.isError && hasOverviewSections;
  const selectedSectionVisibleCount = activeSectionId
    ? sourceSectionMetrics.get(activeSectionId)?.itemCount ?? 0
    : flatVisibleItems.length;
  const selectedSectionPromptCount = activeSectionId
    ? sourceSectionMetrics.get(activeSectionId)?.promptCount ?? 0
    : flatVisibleItems.filter(({ item }) => item.inPrompt).length;
  const canCopyRawContent = Boolean(resolvedActiveItem?.content);

  useEffect(() => {
    const sectionParam = searchParams.get("section") ?? "";
    const itemParam = searchParams.get("item") ?? "";
    const filterParam = normalizeFilterMode(searchParams.get("filter"));
    const manageFilterParam = normalizeManageFilterMode(searchParams.get("manage"));
    const channelParam = normalizeChannelFilter(searchParams.get("channel"));
    const queryParam = searchParams.get("q") ?? "";
    if (sectionParam !== activeSectionId) {
      setActiveSectionId(sectionParam);
    }
    if (itemParam !== activeItemId) {
      setActiveItemId(itemParam);
    }
    if (filterParam !== activeFilter) {
      setActiveFilter(filterParam);
    }
    if (manageFilterParam !== activeManageFilter) {
      setActiveManageFilter(manageFilterParam);
    }
    if (channelParam !== activeChannel) {
      setActiveChannel(channelParam);
    }
    if (queryParam !== searchText) {
      setSearchText(queryParam);
    }
  }, [searchParamText]);

  useEffect(() => {
    // Graph and knowledge scope are URL-owned; the generic memory-list
    // normalizer would strip knowledgeBaseId / returnTo from those links.
    if (forcedView === "graph" || forcedView === "knowledge") return;
    const next = buildMemorySearchParams(
      activeSectionId,
      activeItemId,
      activeFilter,
      activeManageFilter,
      activeChannel,
      searchText,
      requestedKnowledgeActorAgentId,
    );
    if (forcedView === "team") {
      if (requestedTeamId) next.set("teamId", requestedTeamId);
      if (requestedKnowledgeBaseId) next.set("knowledgeBaseId", requestedKnowledgeBaseId);
    }
    if (next.toString() !== searchParamText) {
      setSearchParams(next, { replace: true });
    }
  }, [
    forcedView,
    activeChannel,
    activeFilter,
    activeItemId,
    activeManageFilter,
    activeSectionId,
    requestedKnowledgeActorAgentId,
    requestedTeamId,
    requestedKnowledgeBaseId,
    searchParamText,
    searchText,
    setSearchParams,
  ]);

  useEffect(() => {
    if (copyFeedback.tone === "idle") {
      return;
    }
    const timeout = window.setTimeout(() => {
      setCopyFeedback({ tone: "idle", text: "" });
    }, 1800);
    return () => window.clearTimeout(timeout);
  }, [copyFeedback]);

  useEffect(() => {
    if (mutationFeedback.tone === "idle") {
      return;
    }
    const timeout = window.setTimeout(() => {
      setMutationFeedback({ tone: "idle", text: "" });
    }, 2200);
    return () => window.clearTimeout(timeout);
  }, [mutationFeedback]);

  useEffect(() => {
    if (knowledgeFeedback.tone === "idle") {
      return;
    }
    const timeout = window.setTimeout(() => {
      setKnowledgeFeedback({ tone: "idle", text: "" });
    }, 2400);
    return () => window.clearTimeout(timeout);
  }, [knowledgeFeedback]);

  useEffect(() => {
    if (!sections.length) {
      return;
    }
    if (activeSectionId && !sections.some((section) => section.id === activeSectionId)) {
      setActiveSectionId("");
    }
  }, [activeSectionId, sections]);

  useEffect(() => {
    if (!activeItemId || flatVisibleItems.some(({ item }) => item.id === activeItemId)) {
      return;
    }
    setActiveItemId("");
  }, [activeItemId, flatVisibleItems]);

  useEffect(() => {
    if (!selectedMemoryKeys.length) {
      return;
    }
    const validKeys = new Set(manageablePairs.map(({ section, item }) => pairSelectionKey(section.id, item.id)));
    const nextKeys = selectedMemoryKeys.filter((key) => validKeys.has(key));
    if (nextKeys.length !== selectedMemoryKeys.length) {
      setSelectedMemoryKeys(nextKeys);
    }
  }, [manageablePairs, selectedMemoryKeys]);

  useEffect(() => {
    if (!selectedAgentMemoryItemId) {
      return;
    }
    if (!selectedAgentMemoryItems.some((item) => item.id === selectedAgentMemoryItemId)) {
      setSelectedAgentMemoryItemId("");
    }
  }, [selectedAgentMemoryItemId, selectedAgentMemoryItems]);

  useEffect(() => {
    if (forcedView === "team" && teamKnowledgeCatalogQuery.isPending && !knowledgeSelectionBases.length) {
      return;
    }
    if (!knowledgeSelectionBases.length) {
      if (activeKnowledgeBaseId) {
        setActiveKnowledgeBaseId("");
      }
      return;
    }
    if (requestedTeamKnowledgeBase && activeKnowledgeBaseId !== knowledgeBaseRequestId(requestedTeamKnowledgeBase)) {
      setActiveKnowledgeBaseId(knowledgeBaseRequestId(requestedTeamKnowledgeBase));
      return;
    }
    if (isTeamMemoryView(forcedView)) {
      if (activeKnowledgeBaseId && !knowledgeSelectionBases.some((base) => knowledgeBaseRequestId(base) === activeKnowledgeBaseId)) {
        setActiveKnowledgeBaseId("");
      }
      return;
    }
    if (!activeKnowledgeBaseId || !knowledgeSelectionBases.some((base) => knowledgeBaseRequestId(base) === activeKnowledgeBaseId)) {
      setActiveKnowledgeBaseId(knowledgeBaseRequestId(knowledgeSelectionBases[0]));
    }
  }, [activeKnowledgeBaseId, forcedView, knowledgeSelectionBases, requestedTeamKnowledgeBase, teamKnowledgeCatalogQuery.isPending]);

  useEffect(() => {
    const ownerId = knowledgeBaseOwnerId(activeKnowledgeBase);
    if (!ownerId) {
      return;
    }
    setSourceOwnerType(normalizeSourceOwnerType(activeKnowledgeBase?.ownerType));
    setSourceOwnerId(ownerId);
  }, [activeKnowledgeBaseForItems]);

  useEffect(() => {
    if (!selectedRatingSuggestionIds.length) {
      return;
    }
    const visiblePendingIds = new Set(pendingVisibleRatingSuggestions.map((suggestion) => suggestion.suggestionId));
    const nextIds = selectedRatingSuggestionIds.filter((suggestionId) => visiblePendingIds.has(suggestionId));
    if (nextIds.length !== selectedRatingSuggestionIds.length) {
      setSelectedRatingSuggestionIds(nextIds);
    }
  }, [pendingVisibleRatingSuggestions, selectedRatingSuggestionIds]);

  const refresh = () => {
    invalidateMemoryQueries(queryClient);
    invalidateKnowledgeDashboard(queryClient, activeKnowledgeActorAgentId || fallbackKnowledgeActorAgentId);
    invalidateKnowledgeDashboard(queryClient);
    void queryClient.invalidateQueries({ queryKey: queryKeys.agentProjectMemoryUpdates(memoryProposalStatusFilter, "", 100) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.agentProjectMemoryUpdates("", "", 100) });
    void queryClient.invalidateQueries({ queryKey: queryKeys.knowledgeGovernanceTasks(activeKnowledgeActorAgentId, "open") });
    void queryClient.invalidateQueries({ queryKey: queryKeys.knowledgeGovernanceTasks("", "open") });
    void queryClient.invalidateQueries({ queryKey: queryKeys.knowledgeIngestionAdapters() });
    void queryClient.invalidateQueries({
      queryKey: queryKeys.knowledgeSourceInbox(activeSourceOwnerType, activeSourceOwnerId, activeKnowledgeActorAgentId, activeSourceInboxStatus),
    });
    void queryClient.invalidateQueries({ queryKey: queryKeys.knowledgeCentralSources(activeKnowledgeActorAgentId, activeSourceOwnerType, activeSourceOwnerId) });
    if (activeKnowledgeBaseForItems) {
      void queryClient.invalidateQueries({ queryKey: queryKeys.knowledgeItems(activeKnowledgeBaseForItems, activeKnowledgeActorAgentId) });
    }
    if (selectedGraphNodeId) {
      void queryClient.invalidateQueries({
        queryKey: queryKeys.memoryKnowledgeGraphNodeDetail(selectedGraphNodeId, fallbackKnowledgeActorAgentId),
      });
    }
  };

  const selectedSection = sections.find((section) => section.id === activeSectionId) ?? null;
  const handleChannelCardClick = (channel: MemoryChannel) => {
    setActiveSectionId("");
    setActiveItemId("");
    setActiveChannel((current) => (current === channel ? "" : channel));
  };
  const selectMemoryAgent = (agentId: string) => {
    setSelectedAgentMemoryItemId("");
    const next = buildMemorySearchParams(
      activeSectionId,
      activeItemId,
      activeFilter,
      activeManageFilter,
      activeChannel,
      searchText,
      agentId,
    );
    setSearchParams(next);
  };
  const currentUrl = useMemo(
    () => buildMemoryLink(activeSectionId, activeItemId, activeFilter, activeManageFilter, activeChannel, searchText, requestedKnowledgeActorAgentId),
    [activeChannel, activeFilter, activeItemId, activeManageFilter, activeSectionId, requestedKnowledgeActorAgentId, searchText],
  );
  const handleCopySourceSummary = async () => {
    if (!activeSection || !resolvedActiveItem) {
      return;
    }
    if (await copyTextToClipboard(buildInspectionText(copy, activeSection, resolvedActiveItem, currentUrl))) {
      setCopyFeedback({ tone: "success", text: `${copy.copySourceSummary} · ${copy.copyDone}` });
    } else {
      setCopyFeedback({ tone: "error", text: `${copy.copySourceSummary} · ${copy.copyFailed}` });
    }
  };
  const handleCopySourcePath = async () => {
    if (!activeSection || !resolvedActiveItem) {
      return;
    }
    const sourcePath = resolvedActiveItem.path || resolvedActiveItem.source || activeSection.sourcePath || "";
    if (!sourcePath) {
      return;
    }
    if (await copyTextToClipboard(sourcePath)) {
      setCopyFeedback({ tone: "success", text: `${copy.copySourcePath} · ${copy.copyDone}` });
    } else {
      setCopyFeedback({ tone: "error", text: `${copy.copySourcePath} · ${copy.copyFailed}` });
    }
  };
  const handleCopyRawContent = async () => {
    if (!resolvedActiveItem?.content) {
      return;
    }
    if (await copyTextToClipboard(resolvedActiveItem.content)) {
      setCopyFeedback({ tone: "success", text: `${copy.copyRawContentAction} · ${copy.copyDone}` });
    } else {
      setCopyFeedback({ tone: "error", text: `${copy.copyRawContentAction} · ${copy.copyFailed}` });
    }
  };
  const handleCopyCurrentLink = async () => {
    if (!currentUrl) {
      return;
    }
    if (await copyTextToClipboard(currentUrl)) {
      setCopyFeedback({ tone: "success", text: `${copy.copyCurrentLink} · ${copy.copyDone}` });
    } else {
      setCopyFeedback({ tone: "error", text: `${copy.copyCurrentLink} · ${copy.copyFailed}` });
    }
  };
  const handleProjectMemoryProposalResolve = (proposal: AgentProjectMemoryUpdateProposal, status: MemoryProposalResolveStatus) => {
    const resolutionNote =
      memoryProposalResolutionNotes[proposal.proposalId]?.trim() || projectMemoryProposalResolutionFallback(copy, status);
    projectMemoryUpdateResolveMutation.mutate({
      proposal,
      status,
      resolutionNote,
    });
  };
  const startCreate = () => {
    setEditDraft(newCreateDraft());
    setActiveSectionId("user-managed-memory");
    setActiveItemId("");
  };
  const startEdit = () => {
    if (!activeSection || !resolvedActiveItem) {
      return;
    }
    setEditDraft(draftFromItem(activeSection, resolvedActiveItem));
  };
  const saveDraft = () => {
    if (!editDraft || !editDraft.title.trim()) {
      setMutationFeedback({ tone: "error", text: `${copy.mutationFailed}: ${copy.titleField}` });
      return;
    }
    memoryMutation.mutate(editDraft);
  };
  const cancelDraft = () => {
    setEditDraft(null);
  };
  const disableOrDeleteActiveItem = () => {
    if (!activeSection || !resolvedActiveItem || !resolvedActiveItem.managedState?.deletable) {
      return;
    }
    deleteMemoryMutation.mutate({ sectionId: activeSection.id, itemId: resolvedActiveItem.id });
  };
  const restoreActiveItem = () => {
    if (!activeSection || !resolvedActiveItem || !resolvedActiveItem.managedState?.restorable) {
      return;
    }
    restoreMemoryMutation.mutate({ sectionId: activeSection.id, itemId: resolvedActiveItem.id });
  };
  const mutationBusy = memoryMutation.isPending || deleteMemoryMutation.isPending || restoreMemoryMutation.isPending || bulkActionPending !== null;
  const knowledgeBusy =
    sourceInboxCollectMutation.isPending
    || sourceInboxReviewMutation.isPending
    || sourceInboxBulkReviewMutation.isPending
    || centralSourceAttachMutation.isPending
    || proposalMutation.isPending
    || reviewMutation.isPending
    || ratingMutation.isPending
    || ratingSuggestionReviewMutation.isPending
    || ratingSuggestionBulkReviewMutation.isPending;
  const toggleMemorySelection = (sectionId: string, itemId: string) => {
    const key = pairSelectionKey(sectionId, itemId);
    setSelectedMemoryKeys((current) => (current.includes(key) ? current.filter((value) => value !== key) : [...current, key]));
  };
  const toggleVisibleMemorySelection = () => {
    setSelectedMemoryKeys((current) => {
      if (allVisibleSelected) {
        const visibleSet = new Set(visibleSelectableKeys);
        return current.filter((key) => !visibleSet.has(key));
      }
      return Array.from(new Set([...current, ...visibleSelectableKeys]));
    });
  };
  const runBulkMemoryAction = async (action: BulkMemoryAction) => {
    if (bulkActionPending !== null) {
      return;
    }
    const pairs = action === "restore" ? selectedRestorePairs : selectedDisablePairs;
    if (!pairs.length) {
      setMutationFeedback({ tone: "error", text: `${copy.mutationFailed}: ${copy.bulkActionSkipped}` });
      return;
    }
    const skipped = selectedMemoryPairs.length - pairs.length;
    setBulkActionPending(action);
    try {
      await Promise.all(
        pairs.map(({ section, item }) =>
          action === "restore"
            ? restoreMemoryItem<MemoryMutationResponse>(section.id, item.id)
            : deleteMemoryItem<MemoryMutationResponse>(section.id, item.id),
        ),
      );
      setSelectedMemoryKeys((current) => {
        const completed = new Set(pairs.map(({ section, item }) => pairSelectionKey(section.id, item.id)));
        return current.filter((key) => !completed.has(key));
      });
      setMutationFeedback({
        tone: "success",
        text: skipped > 0 ? `${copy.mutationDone} · ${copy.bulkActionSkipped}: ${skipped}` : copy.mutationDone,
      });
      invalidateMemoryQueries(queryClient);
    } catch (error) {
      setMutationFeedback({
        tone: "error",
        text: `${copy.mutationFailed}: ${error instanceof Error ? error.message : String(error)}`,
      });
    } finally {
      setBulkActionPending(null);
    }
  };
  const selectMemoryPair = (sectionId: string, itemId: string) => {
    setActiveSectionId(sectionId);
    setActiveItemId(itemId);
  };
  const applyActiveKnowledgeOwner = () => {
    const ownerId = knowledgeBaseOwnerId(activeKnowledgeBase);
    if (!ownerId) {
      setKnowledgeFeedback({ tone: "error", text: `${copy.mutationFailed}: ${copy.ownerId}` });
      return;
    }
    setSourceOwnerType(normalizeSourceOwnerType(activeKnowledgeBase?.ownerType));
    setSourceOwnerId(ownerId);
  };
  const submitOwnerSource = () => {
    if (!activeSourceOwnerId || !activeKnowledgeActorAgentId || !ownerSourceDraft.sourceType.trim()) {
      setKnowledgeFeedback({ tone: "error", text: `${copy.mutationFailed}: ${copy.ownerSourceInbox}` });
      return;
    }
    sourceInboxCollectMutation.mutate(ownerSourceDraft);
  };
  const reviewOwnerSource = (source: KnowledgeOwnerSource, decision: "accepted" | "rejected" | "duplicate" | "needs_more_context") => {
    if (!activeSourceOwnerId || !activeKnowledgeActorAgentId) {
      setKnowledgeFeedback({ tone: "error", text: `${copy.mutationFailed}: agentId` });
      return;
    }
    if (decision === "duplicate" && !duplicateCentralSourceId.trim()) {
      setKnowledgeFeedback({ tone: "error", text: `${copy.mutationFailed}: ${copy.centralSourceId}` });
      return;
    }
    sourceInboxReviewMutation.mutate({ source, decision });
  };
  const toggleInboxSourceSelection = (inboxSourceId: string) => {
    setSelectedInboxSourceIds((current) =>
      current.includes(inboxSourceId) ? current.filter((value) => value !== inboxSourceId) : [...current, inboxSourceId],
    );
  };
  const toggleVisibleInboxSources = () => {
    const visibleIds = ownerInboxSources
      .filter((source) => source.status === "pending" || source.status === "needs_more_context")
      .map((source) => source.inboxSourceId);
    const allSelected = visibleIds.length > 0 && visibleIds.every((id) => selectedInboxSourceIds.includes(id));
    setSelectedInboxSourceIds(allSelected
      ? selectedInboxSourceIds.filter((id) => !visibleIds.includes(id))
      : Array.from(new Set([...selectedInboxSourceIds, ...visibleIds])));
  };
  const bulkReviewOwnerSources = (decision: "accepted" | "rejected") => {
    if (!activeSourceOwnerId || !activeKnowledgeActorAgentId) {
      setKnowledgeFeedback({ tone: "error", text: `${copy.mutationFailed}: agentId` });
      return;
    }
    const ids = ownerInboxSources
      .filter((source) => selectedInboxSourceIds.includes(source.inboxSourceId))
      .filter((source) => source.status === "pending" || source.status === "needs_more_context")
      .map((source) => source.inboxSourceId);
    if (!ids.length) {
      return;
    }
    sourceInboxBulkReviewMutation.mutate({ inboxSourceIds: ids, decision });
    setSelectedInboxSourceIds([]);
  };
  const attachCentralSource = (centralSourceId: string) => {
    if (!activeKnowledgeBase || !activeKnowledgeBaseForItems || !activeKnowledgeActorAgentId || !centralSourceId.trim()) {
      setKnowledgeFeedback({ tone: "error", text: `${copy.mutationFailed}: ${copy.centralSourceId}` });
      return;
    }
    centralSourceAttachMutation.mutate(centralSourceId);
  };
  const submitRefinementProposal = () => {
    if (!activeKnowledgeBase || !activeKnowledgeActorAgentId || !proposalDraft.title.trim() || !proposalDraft.content.trim()) {
      setKnowledgeFeedback({ tone: "error", text: `${copy.mutationFailed}: ${copy.proposalTitle}` });
      return;
    }
    proposalMutation.mutate({
      knowledgeBaseId: knowledgeBaseRequestId(activeKnowledgeBase),
      draft: { ...proposalDraft, proposedByAgentId: proposalDraft.proposedByAgentId.trim() || activeKnowledgeActorAgentId },
    });
  };
  const reviewProposal = (proposalId: string, status: "approved" | "rejected") => {
    if (!activeKnowledgeBase || !activeKnowledgeActorAgentId) {
      setKnowledgeFeedback({ tone: "error", text: `${copy.mutationFailed}: agentId` });
      return;
    }
    reviewMutation.mutate({ knowledgeBaseId: knowledgeBaseRequestId(activeKnowledgeBase), proposalId, status });
  };
  const updateKnowledgeRating = (item: KnowledgeItem) => {
    if (!activeKnowledgeBase || !activeKnowledgeActorAgentId) {
      setKnowledgeFeedback({ tone: "error", text: `${copy.mutationFailed}: agentId` });
      return;
    }
    ratingMutation.mutate({
      knowledgeBaseId: knowledgeBaseRequestId(activeKnowledgeBase),
      item,
      draft: { ...ratingDraft, actorAgentId: ratingDraft.actorAgentId.trim() || activeKnowledgeActorAgentId },
    });
  };
  const reviewRatingSuggestion = (suggestionId: string, status: "applied" | "rejected") => {
    if (!activeKnowledgeBase || !activeKnowledgeActorAgentId) {
      setKnowledgeFeedback({ tone: "error", text: `${copy.mutationFailed}: agentId` });
      return;
    }
    ratingSuggestionReviewMutation.mutate({ knowledgeBaseId: knowledgeBaseRequestId(activeKnowledgeBase), suggestionId, status });
  };
  const toggleRatingSuggestionSelection = (suggestionId: string) => {
    setSelectedRatingSuggestionIds((current) =>
      current.includes(suggestionId) ? current.filter((value) => value !== suggestionId) : [...current, suggestionId],
    );
  };
  const toggleVisibleRatingSuggestions = () => {
    const visibleIds = pendingVisibleRatingSuggestions.map((suggestion) => suggestion.suggestionId);
    if (!visibleIds.length) {
      return;
    }
    setSelectedRatingSuggestionIds((current) => {
      const allVisibleSelected = visibleIds.every((suggestionId) => current.includes(suggestionId));
      if (allVisibleSelected) {
        return current.filter((suggestionId) => !visibleIds.includes(suggestionId));
      }
      return Array.from(new Set([...current, ...visibleIds]));
    });
  };
  const reviewSelectedRatingSuggestions = (status: "applied" | "rejected") => {
    if (!activeKnowledgeBase || !activeKnowledgeActorAgentId || !selectedVisibleRatingSuggestionIds.length) {
      setKnowledgeFeedback({ tone: "error", text: `${copy.mutationFailed}: agentId` });
      return;
    }
    ratingSuggestionBulkReviewMutation.mutate({
      knowledgeBaseId: knowledgeBaseRequestId(activeKnowledgeBase),
      suggestionIds: selectedVisibleRatingSuggestionIds,
      status,
    });
  };
  const toggleCleanupTarget = (targetKey: string) => {
    setCleanupExecution(null);
    setCleanupPreview(null);
    setSelectedCleanupTargetKeys((current) =>
      current.includes(targetKey) ? current.filter((value) => value !== targetKey) : [...current, targetKey],
    );
  };
  const previewCleanup = () => {
    if (!selectedCleanupTargets.length) {
      setCleanupFeedback({ tone: "error", text: copy.cleanupSelectTargets });
      return;
    }
    cleanupPreviewMutation.mutate(selectedCleanupTargets);
  };
  const executeCleanup = () => {
    if (!selectedCleanupTargets.length || !cleanupPreview?.previewToken) {
      setCleanupFeedback({ tone: "error", text: copy.cleanupSelectTargets });
      return;
    }
    cleanupExecuteMutation.mutate({
      targets: selectedCleanupTargets,
      confirmationPhrase: cleanupConfirmationText,
      previewToken: cleanupPreview.previewToken,
    });
  };

  const section = isPersonalMemoryView(forcedView) || forcedView === "library"
    ? "personal" : forcedView === "team" || forcedView === "knowledge" ? "team" : "manage";
  const detail = section === "personal"
    ? { key: "library", href: "/memory/library", label: copy.libraryView }
    : section === "team"
      ? { key: "knowledge", href: "/memory/knowledge", label: lang === "zh" ? "知识管理" : "Manage knowledge" }
      : { key: "graph", href: "/memory/graph", label: copy.graphView };
  const renderSubnav = () => (
    <>
      <nav className={styles.subnav} aria-label={copy.title}>
        {MEMORY_VIEWS.map(view => (
          <VRouteLinkButton
            key={view.key}
            chrome="shell-nav"
            to={view.href}
            className={[styles.subnavLink, section === view.key && styles.subnavLinkActive].filter(Boolean).join(" ")}
            aria-current={section === view.key ? (forcedView === view.key ? "page" : "location") : undefined}
          >
            {memoryViewLabel(copy, view.key)}
          </VRouteLinkButton>
        ))}
      </nav>
      <VRouteLinkButton
        variant="ghost"
        density="compact"
        className="shrink-0"
        to={detail.href}
        aria-current={forcedView === detail.key ? "page" : undefined}
      >
        {detail.label}
      </VRouteLinkButton>
    </>
  );

  const renderMemoryList = (pairs: MemoryPair[], emptyText: string, compact = false, selectable = false, fillParent = false) => (
    <MemoryItemListPanel
      pairs={pairs}
      emptyText={emptyText}
      loading={overviewQuery.isPending && !hasOverviewSections}
      errorText={
        showBlockingOverviewError
          ? `${copy.loadFailed}: ${overviewQuery.error instanceof Error ? overviewQuery.error.message : String(overviewQuery.error)}`
          : ""
      }
      compact={compact}
      fillParent={fillParent}
      selectable={selectable}
      activePairKey={activePairKey}
      selectedMemoryKeys={selectedMemoryKeySet}
      copy={copy}
      formatTimestamp={(value) => formatTimestamp(value, lang)}
      formatSourceOrigin={sourceOriginLabel}
      statusTone={memoryVisibilityTone}
      channelPills={(item) => itemChannelPills(copy, item)}
      onSelectPair={selectMemoryPair}
      onToggleSelection={toggleMemorySelection}
    />
  );

  const renderProjectMemoryProposalStatus = (status: string) => (
    <VStatusChip tone={memoryProposalStatusTone(status)}>{status || "-"}</VStatusChip>
  );

  const isPendingProjectMemoryOnly = memoryProposalStatusFilter === "pending";
  const projectMemoryQueueEmptyText = isPendingProjectMemoryOnly ? copy.projectMemoryQueueEmptyPending : copy.projectMemoryQueueEmptyAll;
  const projectMemoryQueueErrorText = projectMemoryUpdatesQuery.isError
    ? projectMemoryUpdatesQuery.error instanceof Error
      ? projectMemoryUpdatesQuery.error.message
      : String(projectMemoryUpdatesQuery.error)
    : "";
  const projectMemoryQueuePanel = (
    <MemoryProjectMemoryQueuePanel
      copy={copy}
      isPendingOnly={isPendingProjectMemoryOnly}
      pendingProposalCount={pendingProjectMemoryProposalCount}
      proposalCount={projectMemoryUpdateProposals.length}
      laneCount={projectMemoryProposalLaneCount}
      proposals={projectMemoryUpdateProposals}
      resolutionNotes={memoryProposalResolutionNotes}
      mutationFeedback={mutationFeedback}
      errorText={projectMemoryQueueErrorText}
      emptyText={projectMemoryQueueEmptyText}
      isLoading={projectMemoryUpdatesQuery.isPending}
      isResolving={projectMemoryUpdateResolveMutation.isPending}
      onFilterChange={setMemoryProposalStatusFilter}
      onResolutionNoteChange={(proposalId, note) =>
        setMemoryProposalResolutionNotes((current) => ({
          ...current,
          [proposalId]: note,
        }))
      }
      onResolve={handleProjectMemoryProposalResolve}
      renderStatus={renderProjectMemoryProposalStatus}
      formatTimestamp={(value) => formatTimestamp(value ?? "", lang)}
      proposalAgentLabel={projectMemoryProposalAgentLabel}
      proposalResolverLabel={(resolvedBy) => projectMemoryProposalResolverLabel(resolvedBy, lang)}
    />
  );

  const createMatrixPanel = (title = copy.whereMemoryWorks) => (
    <MemoryMatrixPanel
      copy={copy}
      title={title}
      activeChannel={activeChannel}
      activeChannelLabel={activeChannel ? channelFilterLabel(copy, activeChannel) : ""}
      generatedAt={overview ? formatTimestamp(overview.generatedAt, lang) : ""}
      cards={matrixCards}
      onSelectChannel={handleChannelCardClick}
    />
  );

  const createWarningStrip = () => <MemoryWarningStrip label={copy.warnings} warnings={overview?.summary.warnings ?? []} />;

  const createManagementEditor = () => (
    <MemoryManagementEditor
      copy={copy}
      draft={editDraft}
      previewItem={resolvedActiveItem}
      mutationBusy={mutationBusy}
      mutationFeedback={mutationFeedback}
      onCancel={cancelDraft}
      onDraftChange={setEditDraft}
      onSave={saveDraft}
    />
  );

  const createSelectedMemoryConfig = () => (
    <MemorySelectedConfigPanel
      copy={copy}
      sectionTitle={activeSection?.title ?? ""}
      item={resolvedActiveItem}
      isEditing={Boolean(editDraft)}
      mutationBusy={mutationBusy}
      mutationFeedback={mutationFeedback}
      onEdit={startEdit}
      onRestore={restoreActiveItem}
      onDisableOrDelete={disableOrDeleteActiveItem}
    />
  );

  const createDetailPanel = (showEditor = true) => (
    <MemoryDetailPanel
      copy={copy}
      showEditor={showEditor}
      managementEditor={createManagementEditor()}
      section={activeSection}
      item={resolvedActiveItem}
      activeImpact={activeImpact}
      channelPills={resolvedActiveItem ? itemChannelPills(copy, resolvedActiveItem) : []}
      copyFeedback={copyFeedback}
      canCopyRawContent={canCopyRawContent}
      isDetailFetching={activeItemDetailQuery.isFetching}
      detailErrorText={activeItemDetailQuery.isError ? (activeItemDetailQuery.error instanceof Error ? activeItemDetailQuery.error.message : String(activeItemDetailQuery.error)) : ""}
      isEditing={Boolean(editDraft)}
      overviewIsPending={overviewQuery.isPending}
      sectionUpdatedAt={activeSection ? formatTimestamp(activeSection.updatedAt, lang) : ""}
      generatedAt={overview ? formatTimestamp(overview.generatedAt, lang) : ""}
      onCopySourceSummary={handleCopySourceSummary}
      onCopySourcePath={handleCopySourcePath}
      onCopyRawContent={handleCopyRawContent}
      onCopyCurrentLink={handleCopyCurrentLink}
    />
  );

  const createEffectivePanel = () => (
    <MemoryEffectivePanel
      copy={copy}
      matrixPanel={createMatrixPanel(copy.effectiveByChannel)}
      warningStrip={createWarningStrip()}
      cards={matrixCards.map((card) => {
        const pairs = allPairs.filter((pair) => matchesMemoryChannel(card.channel, pair));
        return {
          id: card.id,
          title: card.title,
          count: pairs.length,
          memoryList: renderMemoryList(pairs, copy.noMatches, true, false, true),
        };
      })}
    />
  );

  const createSourceRail = () => (
    <MemorySourcePanel
      copy={copy}
      sourceTitle={selectedSection?.title ?? copy.allSections}
      selectedSectionVisibleCount={selectedSectionVisibleCount}
      searchText={searchText}
      onSearchTextChange={setSearchText}
      filterOptions={filterOptions}
      activeFilterId={activeFilter}
      onFilterChange={(filterId) => setActiveFilter(filterId as FilterMode)}
      allSectionsActive={!activeSectionId}
      flatVisibleItemCount={flatVisibleItems.length}
      selectedSectionPromptCount={selectedSectionPromptCount}
      onSelectAllSections={() => {
        setActiveItemId("");
        setActiveSectionId("");
      }}
      sections={sections.map((section) => {
        const metrics = sourceSectionMetrics.get(section.id);
        return {
          id: section.id,
          title: section.title,
          sourcePath: section.sourcePath,
          sourceApi: section.sourceApi,
          sourceKind: section.sourceKind,
          itemCount: metrics?.itemCount ?? 0,
          promptCount: metrics?.promptCount ?? 0,
          active: section.id === activeSectionId,
        };
      })}
      onSelectSection={(sectionId) => {
        setActiveItemId("");
        setActiveSectionId(sectionId);
      }}
    />
  );

  const createItemColumn = (title: string) => (
    <MemoryItemPanel
      copy={copy}
      itemTitle={selectedSection?.title ?? title}
      flatVisibleItemCount={flatVisibleItems.length}
      showRefreshNotice={showRefreshNotice}
      refreshErrorText={overviewQuery.error instanceof Error ? overviewQuery.error.message : String(overviewQuery.error)}
      memoryList={renderMemoryList(flatVisibleItems, copy.noMatches, true, false, true)}
    />
  );

  const createManagePanel = () => (
    <MemoryManagePanel
      copy={copy}
      warningStrip={createWarningStrip()}
      manageableCount={manageablePairs.length}
      visibleItemCount={flatVisibleItems.length}
      searchText={searchText}
      onSearchTextChange={setSearchText}
      manageFilterOptions={manageFilterOptions}
      activeManageFilterId={activeManageFilter}
      onManageFilterChange={(filterId) => {
        setActiveItemId("");
        setActiveManageFilter(filterId as ManageFilterMode);
      }}
      sourceFilters={sections
        .filter((section) => (manageableSectionMetrics.get(section.id) ?? 0) > 0)
        .map((section) => ({
          id: section.id,
          title: section.title,
          count: manageableSectionMetrics.get(section.id) ?? 0,
          active: section.id === activeSectionId,
        }))}
      allSectionsActive={!activeSectionId}
      onSelectAllSections={() => {
        setActiveItemId("");
        setActiveSectionId("");
      }}
      onSelectSourceFilter={(sectionId) => {
        setActiveItemId("");
        setActiveSectionId(sectionId);
      }}
      mutationBusy={mutationBusy}
      allVisibleSelected={allVisibleSelected}
      onToggleVisibleSelection={toggleVisibleMemorySelection}
      selectedMemoryCount={selectedMemoryPairs.length}
      onBulkDisable={() => {
        void runBulkMemoryAction("disable");
      }}
      onBulkRestore={() => {
        void runBulkMemoryAction("restore");
      }}
      disableBulkDisabled={mutationBusy || selectedDisablePairs.length === 0}
      restoreBulkDisabled={mutationBusy || selectedRestorePairs.length === 0}
      disableBulkPending={bulkActionPending === "disable"}
      restoreBulkPending={bulkActionPending === "restore"}
      memoryList={renderMemoryList(flatVisibleItems, copy.noMatches, false, true)}
      editMode={editDraft?.mode ?? null}
      onStartCreate={startCreate}
      managementEditor={createManagementEditor()}
      selectedConfig={createSelectedMemoryConfig()}
      showEmptySelection={!editDraft && !activeItem}
      detailPanel={createDetailPanel(false)}
    />
  );

  const createAgentMemoryPanel = () => {
    const summary = agentMemoryInventoryQuery.data?.summary;
    const agentSearch = searchText.trim().toLowerCase();
    const visibleAgents = agentMemoryInventoryAgents.filter((agent) =>
      !agentSearch
      || [
        agent.displayName,
        agent.agentCode,
        agent.agentId,
        agent.workspacePath,
        agent.privateMemoryRoot,
        agent.primaryMode,
        agent.roleKey,
      ].some((value) => String(value || "").toLowerCase().includes(agentSearch)),
    );
    return (
      <>
      <FinancialAssistantStatusNote agentId={selectedAgentMemoryAgentId} lang={lang} />
      <MemoryAgentMemoryPanel
        lang={lang}
        selectedAgentId={selectedAgentMemoryAgentId}
        copy={copy}
        summary={toAgentMemorySummaryView(summary, formatByteCount(summary?.privateByteCount ?? 0))}
        searchText={searchText}
        onSearchTextChange={setSearchText}
        agents={visibleAgents.map((agent) => toAgentMemoryAgentView(agent, selectedAgentMemoryAgentId))}
        selectedAgent={selectedAgentMemoryAgent ? toSelectedAgentMemoryView(selectedAgentMemoryAgent) : null}
        selectedItem={
          selectedAgentMemoryItem
            ? toSelectedAgentMemoryItemView(
              selectedAgentMemoryItem,
              formatByteCount(selectedAgentMemoryItem.sizeBytes ?? 0),
              contentLanguage(selectedAgentMemoryItem.contentType || ""),
            )
            : null
        }
        items={selectedAgentMemoryItems.map((item) => toAgentMemoryItemView(
          item,
          selectedAgentMemoryItem?.id ?? "",
          formatTimestamp(item.updatedAt ?? "", lang),
          formatByteCount(item.sizeBytes ?? 0),
        ))}
        inventoryPending={agentMemoryInventoryQuery.isPending}
        inventoryErrorText={agentMemoryInventoryQuery.error instanceof Error ? agentMemoryInventoryQuery.error.message : agentMemoryInventoryQuery.error ? String(agentMemoryInventoryQuery.error) : ""}
        detailPending={agentMemoryDetailQuery.isPending && Boolean(selectedAgentMemoryAgentId)}
        detailFetching={agentMemoryDetailQuery.isFetching}
        detailErrorText={agentMemoryDetailQuery.error instanceof Error ? agentMemoryDetailQuery.error.message : agentMemoryDetailQuery.error ? String(agentMemoryDetailQuery.error) : ""}
        generatedAtText={formatTimestamp(agentMemoryDetailQuery.data?.generatedAt ?? agentMemoryInventoryQuery.data?.generatedAt ?? "", lang)}
        onSelectAgent={selectMemoryAgent}
        onSelectItem={setSelectedAgentMemoryItemId}
      />
      </>
    );
  };

  const createTeamBrowsePanel = () => {
    const teamSearch = searchText.trim().toLowerCase();
    const visibleBases = teamCatalogBases.filter((base) =>
      !teamSearch
      || [base.name, base.teamName, base.agentName, knowledgeBaseRequestId(base)]
        .some((value) => String(value || "").toLowerCase().includes(teamSearch)),
    );
    const identityOptions = knowledgeActorAgents.filter((agent) => agent.status !== "archived");
    const selectedReaderMissing = Boolean(
      requestedKnowledgeActorAgentId
      && !identityOptions.some((agent) => agent.agentId === requestedKnowledgeActorAgentId),
    );
    const selectedTeamDenied = Boolean(activeKnowledgeBase && teamCatalogSettled && !activeKnowledgeBase.permissions.canRead);
    const teamReaderChanging = Boolean(activeKnowledgeBase) && !teamCatalogSettled;
    const catalogError = teamKnowledgeCatalogQuery.isError && !teamKnowledgeCatalogQuery.data
      ? teamKnowledgeCatalogQuery.error instanceof Error
        ? teamKnowledgeCatalogQuery.error.message
        : String(teamKnowledgeCatalogQuery.error)
      : "";
    return (
    <MemoryContentBrowsePanel
      copy={{
        loading: copy.loading,
        loadFailed: copy.knowledgeLoadFailed,
        browseBack: copy.browseBack,
        browseSelectCard: copy.browseSelectTeam,
        browseEmptyCards: copy.noTeamKnowledgeBases,
        browseEmptyCardsHint: copy.teamKnowledgeEmptyHint,
        browseEmptyEntries: teamSearch ? copy.noMatches : lang === "zh" ? "知识库已打开，还没有知识条目。" : "This library is open and has no entries yet.",
        noContent: copy.noContent,
        searchPlaceholder: copy.searchTeam,
        ungrouped: copy.groupTeamFallback,
        expandGroup: copy.expandGroup,
        collapseGroup: copy.collapseGroup,
      }}
      header={(
        <>
        <label className={catalogStyles.identityField}>
          {copy.readIdentity}
          <VStringSelect
            ariaLabel={copy.readIdentity}
            className={catalogStyles.identitySelect}
            value={requestedKnowledgeActorAgentId}
            placeholder={copy.chooseReadIdentity}
            options={[
              { value: "", label: copy.chooseReadIdentity },
              ...(selectedReaderMissing
                ? [{ value: requestedKnowledgeActorAgentId, label: teamReaderLabel(requestedKnowledgeActorAgentId) }]
                : []),
              ...identityOptions.map((agent) => ({
                value: agent.agentId,
                label: agent.displayName || agent.agentCode || agent.agentId,
              })),
            ]}
            onValueChange={changeTeamReader}
          />
        </label>
        <TeamKnowledgeCreate
          lang={lang}
          onCreated={(agentId, base) => selectTeamLibrary(knowledgeBaseRequestId(base), agentId)}
        />
        </>
      )}
      searchText={searchText}
      onSearchTextChange={setSearchText}
      cards={visibleBases.map((base) => ({
        id: knowledgeBaseRequestId(base),
        title: base.name || knowledgeBaseRequestId(base),
        group: base.teamName || copy.groupTeamFallback,
        meta: teamCatalogSettled && !base.permissions.canRead
          ? `${base.stats.itemCount} ${copy.teamKnowledgeUnreadMeta}`
          : `${base.stats.itemCount} ${copy.memoryCount}`,
      }))}
      selectedCardId={activeKnowledgeBaseId}
      onSelectCard={(id) => selectTeamLibrary(id)}
      onClearCard={() => selectTeamLibrary("")}
      selectedNotice={selectedTeamDenied && activeKnowledgeBase ? (
        <div className={catalogStyles.notice}>
          <p className={catalogStyles.noticeText}>
            {requestedKnowledgeActorAgentId
              ? `${teamReaderLabel(requestedKnowledgeActorAgentId)}${copy.teamKnowledgeNotMember}`
              : copy.teamKnowledgeChooseReader}
          </p>
          {activeKnowledgeBase.access?.readers.length ? (
            <div className={catalogStyles.readerList}>
              {activeKnowledgeBase.access.readers.map((reader) => (
                <VButton
                  key={reader.agentId}
                  type="button"
                  variant="secondary"
                  density="compact"
                  onClick={() => changeTeamReader(reader.agentId)}
                >
                  {reader.displayName || reader.agentId}
                </VButton>
              ))}
            </div>
          ) : null}
        </div>
      ) : undefined}
      entries={teamBaseReadable ? knowledgeItems
        .filter((item) => String(item.stability || "") !== "deprecated")
        .map((item) => ({
          id: item.knowledgeItemId,
          title: item.title,
          group: item.tags?.[0] || "",
          body: item.content || item.summary || "",
        })) : []}
      selectedEntryId={activeItemId}
      onSelectEntry={setActiveItemId}
      loading={teamKnowledgeCatalogQuery.isPending && !teamCatalogBases.length}
      errorText={catalogError}
      entriesLoading={teamReaderChanging || (Boolean(activeKnowledgeBaseForItems) && knowledgeItemsQuery.isPending && !knowledgeItems.length)}
    />
    );
  };

  const createLibraryBrowsePanel = () => {
    const libraryGroups = sections
      .map((section) => ({
        section,
        items: section.items.filter((item) => item.exists && !item.managedState?.disabled),
      }))
      .filter((group) => group.items.length);
    const selectedGroup = libraryGroups.find((group) => group.section.id === activeSectionId) ?? null;
    return (
        <div className={styles.libraryBrowseFill}>
      <MemoryContentBrowsePanel
        supplementaryContent={<details className={styles.librarySupplement}>
          <summary>{copy.githubProjectsTitle}</summary>
          <MemoryGithubProjectIndexPanel
          copy={{
            title: copy.githubProjectsTitle,
            hint: copy.githubProjectsHint,
            empty: copy.githubProjectsEmpty,
            clonePlaceholder: copy.githubProjectsClonePlaceholder,
            cloneAction: copy.githubProjectsClone,
            confirmAction: copy.githubProjectsConfirm,
            ready: copy.githubProjectsReady,
          }}
          library={githubProjectLibraryQuery.data}
          loading={githubProjectLibraryQuery.isPending}
          />
        </details>}
        copy={{
          loading: copy.loading,
          loadFailed: copy.loadFailed,
          browseBack: copy.browseBack,
          browseSelectCard: copy.browseSelectLibrary,
          browseEmptyCards: copy.noMatches,
          browseEmptyEntries: copy.noMatches,
          noContent: copy.noContent,
          searchPlaceholder: copy.searchLibrary,
          ungrouped: copy.groupLibrary,
          expandGroup: copy.expandGroup,
          collapseGroup: copy.collapseGroup,
        }}
        searchText={searchText}
        onSearchTextChange={setSearchText}
        cards={libraryGroups
          .filter((group) => {
            const librarySearch = searchText.trim().toLowerCase();
            return !librarySearch || group.section.title.toLowerCase().includes(librarySearch);
          })
          .map((group) => ({
          id: group.section.id,
          title: group.section.title,
          group: copy.groupLibrary,
          meta: `${group.items.length} ${copy.memoryCount}`,
        }))}
        selectedCardId={activeSectionId}
        onSelectCard={(sectionId) => {
          setActiveSectionId(sectionId);
          setActiveItemId("");
        }}
        onClearCard={() => {
          setActiveSectionId("");
          setActiveItemId("");
        }}
        entries={(selectedGroup?.items ?? []).map((item) => ({
          id: item.id,
          title: item.title,
          body: item.content || item.summary || "",
        }))}
        selectedEntryId={activeItemId}
        onSelectEntry={setActiveItemId}
        loading={overviewQuery.isPending && !hasOverviewSections}
        errorText={
          showBlockingOverviewError
            ? overviewQuery.error instanceof Error
              ? overviewQuery.error.message
              : String(overviewQuery.error)
            : ""
        }
      />
        </div>
    );
  };

  const createOpsPanel = () => {
    const activeTab = forcedView === "cleanup" ? "cleanup" : "sources";
    return (
      <div className={styles.viewStack}>
        <VTabs
          density="compact"
          aria-label={copy.manageView}
          value={activeTab}
          onValueChange={(value) => navigate(value === "cleanup" ? "/memory/cleanup" : "/memory/manage")}
          items={[
            { id: "sources", label: copy.sourcesView },
            { id: "cleanup", label: copy.cleanupView },
          ]}
        />
        {activeTab === "cleanup" ? createCleanupPanel() : createManagePanel()}
      </div>
    );
  };

  const renderSourcesView = () => (
    <>
      {createMatrixPanel(copy.sourceAudit)}
      {createWarningStrip()}
      <VSplitWorkspace
        chrome="workbench"
        className={styles.workspace}
        data-vui-recipe="memory-knowledge-workbench"
        data-vui-layout-id={MEMORY_LAYOUT_ID}
        data-vui-region="memory-sources-workspace"
        resize={MEMORY_SPLIT_RESIZE}
        sidebar={createSourceRail()}
        main={createItemColumn(copy.sourceAudit)}
        aside={createDetailPanel()}
      />
    </>
  );

  const renderKnowledgeView = () => {
    const knowledgeBlockingError =
      knowledgeDashboardSnapshotQuery.isError && !knowledgeDashboardSnapshot;
    if (knowledgeBlockingError) {
      const message = knowledgeDashboardSnapshotQuery.error instanceof Error
        ? knowledgeDashboardSnapshotQuery.error.message
        : String(knowledgeDashboardSnapshotQuery.error);
      return (
        <VStateSurface
          fill
          tone="error"
          title={copy.knowledgeLoadFailed}
          actions={(
            <VButton type="button" variant="secondary" onClick={refresh}>
              {copy.retry}
            </VButton>
          )}
        >
          {message}
        </VStateSurface>
      );
    }
    const sourceInboxErrorText = sourceInboxQuery.isError
      ? sourceInboxQuery.error instanceof Error
        ? sourceInboxQuery.error.message
        : String(sourceInboxQuery.error)
      : "";
    const centralSourcesErrorText = centralSourcesQuery.isError
      ? centralSourcesQuery.error instanceof Error
        ? centralSourcesQuery.error.message
        : String(centralSourcesQuery.error)
      : "";
    const ratingSuggestionsErrorText = ratingSuggestionsQuery.isError
      ? ratingSuggestionsQuery.error instanceof Error
        ? ratingSuggestionsQuery.error.message
        : String(ratingSuggestionsQuery.error)
      : "";
    const knowledgeItemsErrorText = knowledgeItemsQuery.isError
      ? knowledgeItemsQuery.error instanceof Error
        ? knowledgeItemsQuery.error.message
        : String(knowledgeItemsQuery.error)
      : "";
    const knowledgeSearchErrorText = knowledgeSearchQuery.isError
      ? knowledgeSearchQuery.error instanceof Error
        ? knowledgeSearchQuery.error.message
        : String(knowledgeSearchQuery.error)
      : "";
    const knowledgeRagErrorText = knowledgeRagRetrieveQuery.isError
      ? knowledgeRagRetrieveQuery.error instanceof Error
        ? knowledgeRagRetrieveQuery.error.message
        : String(knowledgeRagRetrieveQuery.error)
      : "";
    return (
    <>
      <MemoryKnowledgePipelinePanel
        copy={copy}
        knowledgeBaseCount={knowledgeOverview?.summary.knowledgeBaseCount ?? 0}
        pendingProposalCount={knowledgeOverview?.summary.pendingProposalCount ?? 0}
        itemCount={knowledgeOverview?.summary.itemCount ?? 0}
        sourceArtifactCount={knowledgeOverview?.summary.sourceArtifactCount ?? 0}
        batchCount={knowledgeBases.reduce((total, base) => total + base.stats.batchCount, 0)}
        pendingRatingSuggestionCount={ratingSuggestionsQuery.data?.summary.pendingSuggestionCount ?? knowledgeItems.filter((item) => item.markedAt).length}
      />
      <div className={styles.knowledgeGovernanceDeck}>
        <MemoryKnowledgeUsageContractPanel
          copy={copy}
          lang={lang}
          contract={memoryUsageContract}
          formatDomainLabel={(label, domainId) => memoryDomainDisplayLabel(label, domainId, lang)}
          formatOwnerLabel={(owner) => memoryDomainOwnerLabel(owner, lang)}
          formatBoundaryLabel={(boundary) => memoryBoundaryLabel(boundary, lang)}
          formatPolicyToken={(value) => policyTokenLabel(value, lang)}
        />
        <MemoryKnowledgeStewardPanel
          copy={copy}
          lang={lang}
          knowledgeSteward={knowledgeSteward}
          recommendations={knowledgeStewardRecommendations}
          knowledgeStewardWorkbench={knowledgeStewardWorkbench}
          recommendationsOnly={knowledgeDashboardSnapshot?.recommendations.operatingBoundary.recommendationsOnly ?? false}
          formatPolicyToken={(value) => policyTokenLabel(value, lang)}
          onTraceTarget={setTraceTargetId}
        />
      </div>
      {knowledgeFeedback.tone !== "idle" ? (
        <section className={knowledgeFeedback.tone === "error" ? styles.panelError : styles.panelNotice}>
          {knowledgeFeedback.tone === "error" ? <TriangleAlert size={16} /> : <CheckCircle2 size={16} />}
          <span>{knowledgeFeedback.text}</span>
        </section>
      ) : null}
      <VCanvasWorkbenchPage
        ariaLabel={copy.knowledgeView}
        title={copy.knowledgeView}
        hideHeader
        className={styles.knowledgeWorkbenchPage}
        workspaceClassName={`${styles.workspace} ${styles.knowledgeWorkspace}`}
        domainRecipe="memory-knowledge-workbench"
        layoutId={MEMORY_LAYOUT_ID}
        resize={{ sidebar: MEMORY_LEFT_PANE, aside: MEMORY_RIGHT_PANE }}
        responsive={{
          enabled: true,
          rail: { label: copy.knowledgeBases },
          inspector: { label: copy.selectedKnowledgeDetail },
        }}
        data-vui-region="memory-knowledge-workspace"
        rail={(
        <MemoryKnowledgeBaseSidebar
          copy={copy}
          bases={knowledgeBases.map((base) => ({
            requestId: knowledgeBaseRequestId(base),
            name: base.name,
            teamLabel: base.teamName || base.teamId,
            itemCount: base.stats.itemCount,
            pendingProposalCount: base.stats.pendingProposalCount,
          }))}
          permissionTools={Object.values(permissionAudit?.tools ?? {}).map((tool) => ({
            toolName: tool.toolName,
            visible: tool.visible,
            reason: tool.reason,
          }))}
          activeBaseRequestId={activeKnowledgeBaseForItems}
          isLoading={knowledgeDashboardSnapshotQuery.isLoading}
          onSelectBase={setActiveKnowledgeBaseId}
        />
        )}
        canvas={(
        <div className={styles.knowledgeMain}>
          <MemoryUserContentPanel defaultUserId="default" />
          <MemoryKnowledgeModeTabs
            copy={copy}
            lang={lang}
            activeMode={activeKnowledgeWorkspaceMode}
            sourceCount={sourceInboxQuery.data?.summary.sourceCount ?? ownerInboxSources.length}
            centralSourceCount={centralSourcesQuery.data?.summary.centralSourceCount ?? centralSources.length}
            searchResultCount={knowledgeSearchQuery.data?.summary.resultCount ?? 0}
            ragContextCount={knowledgeRagRetrieveQuery.data?.summary.contextCount ?? 0}
            pendingProposalCount={activeKnowledgeBase?.pendingProposals.length ?? 0}
            ratingSuggestionCount={ratingSuggestions.length}
            operationsFindingCount={knowledgeOperationsHealth?.summary.findingCount ?? 0}
            openGovernanceTaskCount={governanceTasksQuery.data?.summary.openTaskCount ?? 0}
            permissionKnowledgeBaseCount={permissionAudit?.summary.knowledgeBaseCount ?? 0}
            ingestionAdapterCount={ingestionAdapters.length}
            semanticIndexHealth={knowledgeSemanticIndexHealth}
            onModeChange={setActiveKnowledgeWorkspaceMode}
          />
          {activeKnowledgeWorkspaceMode === "sources" ? (
          <MemoryKnowledgeSourceGovernancePanel
            lang={lang}
            copy={copy}
            sourceOwnerType={sourceOwnerType}
            sourceOwnerId={sourceOwnerId}
            sourceInboxStatus={sourceInboxStatus}
            sourceCount={sourceInboxQuery.data?.summary.sourceCount ?? ownerInboxSources.length}
            centralSourceCount={centralSourcesQuery.data?.summary.centralSourceCount ?? centralSources.length}
            showOwnerSourceForm={showOwnerSourceForm}
            ownerSourceDraft={ownerSourceDraft}
            sourceReviewNote={sourceReviewNote}
            duplicateCentralSourceId={duplicateCentralSourceId}
            ownerInboxSources={ownerInboxSources}
            centralSources={centralSources}
            isSourceInboxPending={sourceInboxQuery.isPending}
            isCentralSourcesPending={centralSourcesQuery.isPending}
            sourceInboxErrorText={sourceInboxErrorText}
            centralSourcesErrorText={centralSourcesErrorText}
            knowledgeBusy={knowledgeBusy}
            canSubmitOwnerSource={!knowledgeBusy && Boolean(activeSourceOwnerId)}
            canAttachCentralSource={Boolean(activeKnowledgeBase?.permissions.canPropose && activeKnowledgeBaseForItems) && !knowledgeBusy}
            knowledgeBaseId={activeKnowledgeBaseForItems}
            knowledgeAgentId={activeKnowledgeActorAgentId}
            canReviewKnowledge={Boolean(activeKnowledgeBase?.permissions.canReview)}
            linkedKnowledgeSources={knowledgeTraceQuery.data?.nodes.sourceArtifacts ?? []}
            onLifecycleChanged={refresh}
            onSourceOwnerTypeChange={setSourceOwnerType}
            onSourceOwnerIdChange={setSourceOwnerId}
            onSourceInboxStatusChange={setSourceInboxStatus}
            onApplyActiveKnowledgeOwner={applyActiveKnowledgeOwner}
            onShowOwnerSourceFormChange={setShowOwnerSourceForm}
            onOwnerSourceDraftChange={setOwnerSourceDraft}
            onSourceReviewNoteChange={setSourceReviewNote}
            onDuplicateCentralSourceIdChange={setDuplicateCentralSourceId}
            onSubmitOwnerSource={submitOwnerSource}
            onReviewOwnerSource={reviewOwnerSource}
            selectedInboxSourceIds={selectedInboxSourceIds}
            onToggleInboxSourceSelection={toggleInboxSourceSelection}
            onToggleVisibleInboxSources={toggleVisibleInboxSources}
            onBulkReviewOwnerSource={bulkReviewOwnerSources}
            onAttachCentralSource={attachCentralSource}
            formatTimestamp={(value) => formatTimestamp(value, lang)}
          />
          ) : null}

          {activeKnowledgeWorkspaceMode === "search" ? (
          <MemoryKnowledgeSearchPanel
            copy={copy}
            draft={knowledgeSearchDraft}
            resultCount={knowledgeSearchQuery.data?.summary.resultCount ?? 0}
            results={knowledgeSearchResults}
            searchPending={knowledgeSearchQuery.isPending}
            searchErrorText={knowledgeSearchErrorText}
            contexts={knowledgeRagContexts}
            ragHealth={knowledgeRagHealth}
            ragProviderHealth={localRagProviderHealth}
            retrievalPolicy={knowledgeRagPolicy}
            ragContextCount={knowledgeRagRetrieveQuery.data?.summary.contextCount ?? 0}
            ragCitationCount={knowledgeRagRetrieveQuery.data?.summary.citationCount ?? 0}
            ragPending={knowledgeRagRetrieveQuery.isPending}
            knowledgeBaseId={activeKnowledgeBaseForItems}
            agentId={activeKnowledgeActorAgentId}
            canReviewKnowledge={Boolean(activeKnowledgeBase?.permissions.canReview)}
            onIndexBuilt={() => {
              void knowledgeSearchQuery.refetch();
              void knowledgeRagRetrieveQuery.refetch();
            }}
            onDraftChange={setKnowledgeSearchDraft}
          />
          ) : null}

          {activeKnowledgeWorkspaceMode === "governance" ? (
          <MemoryKnowledgeGovernancePanel
            copy={copy}
            operationsHealth={knowledgeOperationsHealth}
            governancePlan={knowledgeGovernancePlan}
            governanceTasks={governanceTasks}
            operationsPending={knowledgeDashboardSnapshotQuery.isPending}
            governanceTasksPending={governanceTasksQuery.isPending}
            openGovernanceTaskCount={governanceTasksQuery.data?.summary.openTaskCount ?? 0}
            onTraceTarget={setTraceTargetId}
          />
          ) : null}

          {activeKnowledgeWorkspaceMode === "permissions" ? (
          <MemoryKnowledgePermissionsPanel
            copy={copy}
            ingestionAdapters={ingestionAdapters}
            permissionAudit={permissionAudit}
          />
          ) : null}

          {activeKnowledgeWorkspaceMode === "review" ? (
          <MemoryKnowledgeReviewPanel
            copy={copy}
            activeKnowledgeBase={activeKnowledgeBase}
            proposalDraft={proposalDraft}
            ratingSuggestions={ratingSuggestions}
            pendingVisibleRatingSuggestions={pendingVisibleRatingSuggestions}
            selectedRatingSuggestionIds={selectedRatingSuggestionIds}
            selectedVisibleRatingSuggestionIds={selectedVisibleRatingSuggestionIds}
            ratingSuggestionStatus={ratingSuggestionStatus}
            ratingSuggestionPriority={ratingSuggestionPriority}
            ratingSuggestionsPending={ratingSuggestionsQuery.isPending}
            ratingSuggestionsErrorText={ratingSuggestionsErrorText}
            knowledgeBusy={knowledgeBusy}
            onProposalDraftChange={setProposalDraft}
            onSubmitRefinementProposal={submitRefinementProposal}
            onReviewProposal={reviewProposal}
            onRatingSuggestionStatusChange={setRatingSuggestionStatus}
            onRatingSuggestionPriorityChange={setRatingSuggestionPriority}
            onToggleVisibleRatingSuggestions={toggleVisibleRatingSuggestions}
            onClearRatingSuggestionSelection={() => setSelectedRatingSuggestionIds([])}
            onReviewSelectedRatingSuggestions={reviewSelectedRatingSuggestions}
            onToggleRatingSuggestionSelection={toggleRatingSuggestionSelection}
            onReviewRatingSuggestion={reviewRatingSuggestion}
          />
          ) : null}

        </div>
        )}
        inspector={(
        <MemoryKnowledgeDetailPanel
          copy={copy}
          activeKnowledgeBase={activeKnowledgeBase}
          traceTargetId={traceTargetId}
          trace={knowledgeTraceQuery.data}
          knowledgeItems={knowledgeItems}
          knowledgeItemsPending={knowledgeItemsPending}
          knowledgeItemsErrorText={knowledgeItemsErrorText}
          ratingDraft={ratingDraft}
          knowledgeBusy={knowledgeBusy}
          agentId={activeKnowledgeActorAgentId}
          onLifecycleChanged={refresh}
          onTraceTargetChange={setTraceTargetId}
          onRatingDraftChange={setRatingDraft}
          onUpdateKnowledgeRating={updateKnowledgeRating}
        />
        )}
      />
    </>
    );
  };

  const createCleanupPanel = () => {
    const report = cleanupExecution ?? cleanupPreview;
    const canExecute = canExecuteMemoryCleanup(
      cleanupPreview,
      selectedCleanupTargets.length,
      cleanupConfirmationText,
    );

    return (
      <MemoryCleanupPanel
        lang={lang}
        copy={copy}
        targetOptions={cleanupTargetOptions}
        selectedTargetKeys={selectedCleanupTargetKeys}
        selectedTargetCount={selectedCleanupTargets.length}
        totalTargetCount={cleanupTargetOptions.length}
        targetsLoading={knowledgeDashboardSnapshotQuery.isPending || agentsQuery.isPending}
        report={report}
        execution={cleanupExecution}
        confirmationText={cleanupConfirmationText}
        feedback={cleanupFeedback}
        previewPending={cleanupPreviewMutation.isPending}
        executePending={cleanupExecuteMutation.isPending}
        canExecute={canExecute}
        formatByteCount={formatByteCount}
        onToggleTarget={toggleCleanupTarget}
        onPreview={previewCleanup}
        onExecute={executeCleanup}
        onConfirmationTextChange={setCleanupConfirmationText}
      />
    );
  };

  const renderGraphView = () => (
    <Suspense fallback={<div className={styles.viewStack}>{copy.loading ?? (lang === "zh" ? "正在加载图谱…" : "Loading graph…")}</div>}>
      <MemoryGraphViewPanel
        copy={copy}
        graphPayload={graphPayload}
        isGraphLoading={memoryKnowledgeGraphQuery.isFetching && !graphPayload}
        graphError={memoryKnowledgeGraphQuery.error instanceof Error ? memoryKnowledgeGraphQuery.error.message : ""}
        onRetryGraph={() => { void memoryKnowledgeGraphQuery.refetch(); }}
        graphActorAgentId={fallbackKnowledgeActorAgentId}
        graphActorChoices={knowledgeActorAgents
          .filter(agent => agent.status !== "archived" || agent.agentId === fallbackKnowledgeActorAgentId)
          .map(agent => ({ agentId: agent.agentId, displayName: agent.displayName || agent.agentId }))}
        graphTeamId={requestedTeamId}
        onGraphActorChange={agentId => changeGraphScope(agentId)}
        onGraphTeamChange={teamId => changeGraphScope(fallbackKnowledgeActorAgentId, teamId)}
        graphSearchText={graphSearchText}
        activeGraphNodeType={activeGraphNodeType}
        graphTypeEntries={graphTypeEntries}
        selectedGraphNode={selectedGraphNode}
        selectedGraphChildren={selectedGraphChildren}
        selectedGraphRelations={selectedGraphRelations}
        selectedGraphDetailItems={selectedGraphDetailItems}
        isGraphNodeDetailFetching={memoryKnowledgeGraphNodeDetailQuery.isFetching}
        formatTimestamp={(value) => formatTimestamp(value, lang)}
        onGraphSearchTextChange={setGraphSearchText}
        onActiveGraphNodeTypeChange={setActiveGraphNodeType}
        onClearGraphFilters={() => {
          setActiveGraphNodeType("");
          setGraphSearchText("");
        }}
        onSelectGraphNode={setSelectedGraphNodeId}
        onFocusGraphNode={selectGraphNode}
      />
    </Suspense>
  );

  const viewStackClassName =
    forcedView === "graph"
      ? `${styles.viewStack} ${styles.graphViewStack}`
      : forcedView === "knowledge"
        ? `${styles.viewStack} ${styles.knowledgeViewStack}`
        : isPersonalMemoryView(forcedView) || isTeamMemoryView(forcedView) || isLibraryMemoryView(forcedView)
          ? `${styles.viewStack} ${styles.browseViewStack}`
          : styles.viewStack;

  return (
    <VDenseOpsPage
      chrome="workspace"
      className={styles.route}
      hideHeader
      data-vui-domain-recipe="memory-knowledge-workbench"
      data-vui-layout-id={MEMORY_LAYOUT_ID}
      ariaLabel={memoryViewLabel(copy, forcedView)}
      toolbarSlot={(
        <div className={styles.controlStrip} data-vui-region="memory-subnav">
          {renderSubnav()}
        </div>
      )}
    >
      <div className={viewStackClassName} data-vui-region="memory-main">
        <Suspense
          fallback={(
            <div role="status" aria-busy="true" className={styles.viewStack}>
              <span className={styles.srOnly}>{lang === "zh" ? "正在加载工作区…" : "Loading workspace…"}</span>
              <MemoryBodyLoading kind={memoryBodyKind(forcedView)} />
            </div>
          )}
        >
          {forcedView === "knowledge"
            ? renderKnowledgeView()
            : isPersonalMemoryView(forcedView)
              ? createAgentMemoryPanel()
              : isTeamMemoryView(forcedView)
                ? createTeamBrowsePanel()
                : isLibraryMemoryView(forcedView)
                  ? createLibraryBrowsePanel()
                  : forcedView === "graph"
                    ? renderGraphView()
                    : createOpsPanel()}
        </Suspense>
      </div>
    </VDenseOpsPage>
  );
}
