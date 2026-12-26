import { applyBundleToPolicyDraft } from "./agents/agentRoutePolicyDraftModel";
import "../design/route-css/workbench-secondary.tailwind.css";

import { PolicyWebDiagnostics } from "./agents/WebToolDiagnostics";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { defaultRangeExtractor, useVirtualizer } from "@tanstack/react-virtual";
import { ArrowLeft, Box, CheckCircle2, CheckSquare, CircleSlash, FlaskConical, ListChecks, PanelLeftClose, Power, RefreshCw, Search, Square, Trash2, Wrench } from "lucide-react";
import { type CSSProperties, type KeyboardEvent, type PointerEvent, type ReactNode, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useLocation, useNavigate, useSearchParams } from "react-router-dom";

import { fetchAgentPolicyDetail, listAgentSummaries, updateAgentToolPolicy, validateAgentToolPolicy } from "../api/agents";
import {
  bulkDeleteToolRegistry,
  bulkSetGeneratedToolsEnabled,
  deleteTool,
  fetchToolImage2Models,
  fetchToolRegistry,
  fetchWebSearchToolHealth,
  setGeneratedToolEnabled,
  setToolImage2DefaultModel,
  testTool,
} from "../api/tools";
import { queryKeys } from "../api/queryKeys";
import {
  AgentToolPolicyConfiguration,
  AgentInstance,
  GeneratedToolDeleteResponse,
  ToolDependencyHealth,
  ToolAgentScopeState,
  ToolAgentScopeSummary,
  ToolBundle,
  ToolImage2ModelConfig,
  ToolPolicy,
  ToolRegistryItem,
  ToolRegistryPayload,
  ToolTestResponse,
} from "../api/types";
import { resolvePollingInterval, usePageVisibility } from "../app/pollingPolicy";
import { RouteLoadingShell } from "../app/RouteLoadingShell";
import { PaneCollapseHandle } from "../components/layout/PaneCollapseHandle";
import {
  VButton,
  VConfirmDialog,
  VContextualHint,
  VDenseOpsPage,
  VIconButton,
  VNativeInput,
  VNativeButton,
  VPanelHeader,
  VRouteLinkButton,
  VStateSurface,
  VStatusChip,
  VStringSelect,
  VSurface,
  VTabs,
  VTooltip,
  type VStatusTone,
} from "../components/vui";
import type { TranslationKey } from "../i18n/dictionary";
import { useAppI18n } from "../i18n/useAppI18n";
import { safeAgentCenterReturnToPath } from "./agentCenterRoutes";
import { AgentManagementModuleBar } from "./AgentManagementModuleBar";
import {
  isAgentCapabilityToolDraftHandoffCurrent,
  readAgentCapabilityToolDraftHandoffFromRouteState,
  stageCapabilityToolNamesInAllowlistDraft,
  withoutAgentCapabilityToolDraftHandoffRouteState,
} from "./agents/agentCapabilityToolDraft";
import { normalizeToolPolicyDraftForAgent, sortedIds, type AgentToolPolicyDraft } from "./agents/agentRouteDraftModel";
import {
  defaultToolPolicy,
  toolPolicyDraftEqualsAgent,
  toolPolicyDraftEqualsDraft,
  toolPolicyDraftFromAgent,
} from "./agents/agentRoutePolicyDraftModel";
import { resolveToolsWorkspaceView, toolsWorkspaceParams, type ToolsWorkspaceView } from "./toolsRouteWorkspace";
import {
  migrateLegacyNumericPane,
  type PaneSpec,
} from "../components/layout/paneLayoutPersistence";
import { paneWidthCssVar } from "../components/layout/paneCssVariables";
import { usePersistedPaneResize } from "../components/layout/usePersistedPaneResize";
import { WORKBENCH_LAYOUT_IDS } from "../components/layout/workbenchLayoutIds";
import { ToolsRouteAgentScopePanel } from "./ToolsRouteAgentScopePanel";
import styles from "./ToolsRoute.styles";

type ToolFilter = "all" | "built_in" | "generated" | "llm" | "enabled";
type ToolPolicyMode = "inherited" | "explicit_required" | "allowed" | "blocked" | "excluded";
type ToolStatusTone = "error" | "active" | "enabled" | "idle";
type ToolReadinessTone = "ready" | "blocked";
type ToolBundleGroup = {
  bundleId: string;
  label: string;
  description: string;
  tools: ToolRegistryItem[];
  highRiskToolCount: number;
  explicitAllowToolCount: number;
};
type ToolPolicyDraftMode = "inherited" | "allowed" | "blocked" | "excluded";
type ToolPermissionGroup = {
  bundleId: string;
  label: string;
  description: string;
  category: string;
  tools: ToolRegistryItem[];
  allowedCount: number;
  blockedCount: number;
  inheritedCount: number;
  highRiskCount: number;
};
export type ToolRegistryVirtualRow =
  | { key: string; kind: "group"; group: ToolBundleGroup }
  | { key: string; kind: "tool"; tool: ToolRegistryItem; position: number; total: number; isLastInGroup: boolean };

type ToolRegistryVirtualListProps = {
  rows: ToolRegistryVirtualRow[];
  selectedToolId?: string;
  className: string;
  ariaLabel: string;
  renderRow: (row: ToolRegistryVirtualRow) => ReactNode;
  onActivateTool: (tool: ToolRegistryItem) => void;
  footer?: ReactNode;
};

/** Keeps the registered-tools panel small while retaining measured, grouped rows. */
export function ToolRegistryVirtualList({
  rows,
  selectedToolId,
  className,
  ariaLabel,
  renderRow,
  onActivateTool,
  footer,
}: ToolRegistryVirtualListProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const focusedRegistryRowKeyRef = useRef<string | null>(null);
  const [pendingFocusKey, setPendingFocusKey] = useState<string | null>(null);
  const toolRowIndexes = useMemo(
    () => rows.flatMap((row, index) => row.kind === "tool" ? [index] : []),
    [rows],
  );
  const rangeExtractor = useCallback((range: Parameters<typeof defaultRangeExtractor>[0]) => {
    const visibleRange = defaultRangeExtractor(range);
    const focusedKey = focusedRegistryRowKeyRef.current;
    if (!focusedKey) return visibleRange;
    const focusedIndex = rows.findIndex((row) => row.key === focusedKey);
    if (focusedIndex < 0 || visibleRange.includes(focusedIndex)) return visibleRange;
    return [...visibleRange, focusedIndex].sort((left, right) => left - right);
  }, [rows]);
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: (index) => rows[index]?.kind === "group" ? 52 : 62,
    getItemKey: (index) => rows[index]?.key ?? `tool-registry-row-${index}`,
    rangeExtractor,
    overscan: 7,
    gap: 4,
    initialRect: { width: 380, height: 440 },
    useAnimationFrameWithResizeObserver: true,
  });
  const virtualItems = virtualizer.getVirtualItems();
  const selectedIndex = rows.findIndex(row => row.kind === "tool" && row.tool.id === selectedToolId);
  const revealed = useRef<string | undefined>(undefined);
  useEffect(() => {
    if (selectedIndex < 0) {
      revealed.current = undefined;
      return;
    }
    if (revealed.current === selectedToolId) return;
    revealed.current = selectedToolId;
    // Keyboard navigation already scrolls its own row. Preserve manual scrolling on refresh.
    if (pendingFocusKey) return;
    if (selectedIndex === toolRowIndexes[0]) virtualizer.scrollToOffset(0);
    else virtualizer.scrollToIndex(selectedIndex, { align: "auto" });
  }, [pendingFocusKey, selectedIndex, selectedToolId, toolRowIndexes, virtualizer]);

  useEffect(() => {
    if (!pendingFocusKey) return;
    const targetIndex = rows.findIndex((row) => row.key === pendingFocusKey);
    if (targetIndex < 0) {
      setPendingFocusKey(null);
      return;
    }
    const target = scrollRef.current
      ?.querySelector<HTMLElement>(`[data-tool-row-index="${targetIndex}"] button`);
    if (target) {
      target.focus();
      setPendingFocusKey(null);
    }
  }, [pendingFocusKey, rows, virtualItems]);

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const target = event.target as HTMLElement;
    if (!target.matches("button")) return;
    const rowElement = target.closest<HTMLElement>("[data-tool-row-index]");
    if (!rowElement || rowElement.querySelector("button") !== target) return;
    const currentRowIndex = Number(rowElement.dataset.toolRowIndex);
    if (!Number.isInteger(currentRowIndex)) return;
    const currentToolPosition = toolRowIndexes.indexOf(currentRowIndex);
    if (currentToolPosition < 0) return;

    const nextToolPosition = event.key === "ArrowDown"
      ? Math.min(toolRowIndexes.length - 1, currentToolPosition + 1)
      : event.key === "ArrowUp"
        ? Math.max(0, currentToolPosition - 1)
        : event.key === "Home"
          ? 0
          : event.key === "End"
            ? toolRowIndexes.length - 1
            : currentToolPosition;
    if (nextToolPosition === currentToolPosition) return;

    const nextRowIndex = toolRowIndexes[nextToolPosition];
    const nextRow = rows[nextRowIndex];
    if (!nextRow || nextRow.kind !== "tool") return;
    event.preventDefault();
    onActivateTool(nextRow.tool);
    setPendingFocusKey(nextRow.key);
    virtualizer.scrollToIndex(nextRowIndex, { align: "auto" });
    const mountedTarget = scrollRef.current
      ?.querySelector<HTMLElement>(`[data-tool-row-index="${nextRowIndex}"] button`);
    if (mountedTarget) {
      mountedTarget.focus();
      setPendingFocusKey(null);
    }
  }

  return (
    <div
      ref={scrollRef}
      className={className}
      role="region"
      aria-label={ariaLabel}
      onKeyDown={handleKeyDown}
      onFocusCapture={(event) => {
        const rowElement = (event.target as HTMLElement).closest<HTMLElement>("[data-tool-row-key]");
        focusedRegistryRowKeyRef.current = rowElement?.dataset.toolRowKey ?? null;
      }}
      onBlurCapture={(event) => {
        const nextTarget = event.relatedTarget;
        if (!(nextTarget instanceof Node) || !event.currentTarget.contains(nextTarget)) {
          focusedRegistryRowKeyRef.current = null;
        }
      }}
    >
      <div className={styles.toolVirtualSpacer} style={{ height: virtualizer.getTotalSize() }}>
        {virtualItems.map((virtualRow) => {
          const row = rows[virtualRow.index];
          if (!row) return null;
          const isToolRow = row.kind === "tool";
          return (
            <div
              key={virtualRow.key}
              ref={virtualizer.measureElement}
              data-index={virtualRow.index}
              data-tool-row-key={row.key}
              data-tool-row-index={isToolRow ? virtualRow.index : undefined}
              data-tool-id={isToolRow ? row.tool.id : undefined}
              className={`${styles.toolVirtualItem} ${row.kind === "group"
                ? styles.toolBundleVirtualHeader
                : row.isLastInGroup
                  ? styles.toolBundleVirtualLastRow
                  : styles.toolBundleVirtualRow}`}
              style={{ transform: `translateY(${virtualRow.start}px)` }}
            >
              {renderRow(row)}
            </div>
          );
        })}
      </div>
      {footer}
    </div>
  );
}

type ToolPermissionGroupDisclosureProps = {
  summary: ReactNode;
  summaryClassName: string;
  renderChildren: () => ReactNode;
  className: string;
  listClassName: string;
  forceOpen?: boolean;
};

/** Only mounts per-tool controls while the permission group is visible. */
export function ToolPermissionGroupDisclosure({
  summary,
  summaryClassName,
  renderChildren,
  className,
  listClassName,
  forceOpen = false,
}: ToolPermissionGroupDisclosureProps) {
  const [expanded, setExpanded] = useState(false);
  const open = forceOpen || expanded;

  return (
    <details
      open={open}
      onToggle={(event) => {
        if (!forceOpen) setExpanded(event.currentTarget.open);
      }}
      className={className}
    >
      <summary className={summaryClassName}>{summary}</summary>
      {open ? <div className={listClassName}>{renderChildren()}</div> : null}
    </details>
  );
}

type ToolRowClickEvent = {
  ctrlKey: boolean;
  metaKey: boolean;
  shiftKey: boolean;
  preventDefault: () => void;
};
type ScopedToolTestResult = {
  key: string;
  result: ToolTestResponse;
};
type ToolDeepLinkFocus = "policy" | "detail" | "bundle" | "test";
type Translate = (key: TranslationKey) => string;

const FILTERS: ToolFilter[] = ["all", "built_in", "generated", "llm", "enabled"];
const TOOLS_LAYOUT_ID = WORKBENCH_LAYOUT_IDS.tools;
const TOOLS_LEFT_PANEL_WIDTH_KEY = "vibelution.tools.left-panel-width";
const TOOLS_LEFT_PANE: PaneSpec = {
  id: "left",
  defaultWidth: 304,
  minWidth: 260,
  maxWidth: 520,
};
const TOOLS_LEFT_PANES: PaneSpec[] = [TOOLS_LEFT_PANE];
const MAIN_AGENT_SCOPE_ID = "main_agent";
const IMAGE2_TOOL_NAME = "image2_generate_tool";
const WEB_SEARCH_TOOL_NAME = "web_search_tool";

function normalizeToolDeepLinkFocus(value: string | null): ToolDeepLinkFocus {
  const normalized = String(value || "").trim().toLowerCase();
  if (normalized === "detail" || normalized === "bundle" || normalized === "test") {
    return normalized;
  }
  return "policy";
}

function toolMatchesDeepLink(tool: ToolRegistryItem, target: string) {
  const normalized = target.trim().toLowerCase();
  return Boolean(normalized) && [tool.id, tool.name].some((value) => String(value || "").toLowerCase() === normalized);
}

function agentMatchesDeepLink(agent: AgentInstance, target: string) {
  const normalized = target.trim().toLowerCase();
  return Boolean(normalized) && [agent.agentId, agent.agentCode].some((value) => String(value || "").toLowerCase() === normalized);
}

function displaySource(source: string, lang: string) {
  if (source === "built_in") {
    return lang === "zh" ? "内置" : "Built-in";
  }
  if (source === "generated") {
    return lang === "zh" ? "生成" : "Generated";
  }
  return source;
}

function statusTone(tool: ToolRegistryItem): ToolStatusTone {
  if (tool.status === "invalid") {
    return "error";
  }
  if (tool.runtimeActive || tool.llmVisible) {
    return "active";
  }
  if (tool.enabled) {
    return "enabled";
  }
  return "idle";
}

function statusToneToVui(tone: ToolStatusTone): VStatusTone {
  if (tone === "error") return "danger";
  if (tone === "active") return "success";
  if (tone === "enabled") return "accent";
  return "neutral";
}

function toolStatusLabel(tool: ToolRegistryItem, lang: "zh" | "en"): string {
  const tone = statusTone(tool);
  if (tone === "error") return lang === "zh" ? "无效" : "Invalid";
  if (tone === "active") return lang === "zh" ? "活跃" : "Active";
  if (tone === "enabled") return lang === "zh" ? "已启用" : "Enabled";
  return lang === "zh" ? "空闲" : "Idle";
}

function scopeStateForTool(tool: ToolRegistryItem, scopeId: string): ToolAgentScopeState {
  return (
    tool.agentScopes?.[scopeId] ?? {
      visible: true,
      callable: tool.runtimeActive,
      llmVisible: tool.llmVisible,
      runtimeActive: tool.runtimeActive,
      testable: tool.testPolicy.callable,
      blockReason: tool.blockReason || tool.validationError || "",
    }
  );
}

function schemaPreview(tool: ToolRegistryItem) {
  try {
    return JSON.stringify(tool.argsSchema ?? {}, null, 2);
  } catch {
    return "{}";
  }
}

function jsonPreview(value: unknown) {
  try {
    return JSON.stringify(value ?? {}, null, 2);
  } catch {
    return "{}";
  }
}

function testPolicyLabel(mode: string, lang: string) {
  if (mode === "safe_builtin_fixture") {
    return lang === "zh" ? "安全白名单真实调用" : "Safe allow-listed runtime call";
  }
  if (mode === "generated_manifest_simulation") {
    return lang === "zh" ? "Manifest 模拟调用" : "Manifest simulation";
  }
  if (mode === "blocked") {
    return lang === "zh" ? "安全策略阻塞" : "Blocked by safety policy";
  }
  return mode || (lang === "zh" ? "未知策略" : "Unknown policy");
}

function matchesFilter(tool: ToolRegistryItem, filter: ToolFilter) {
  if (filter === "all") {
    return true;
  }
  if (filter === "built_in" || filter === "generated") {
    return tool.source === filter;
  }
  if (filter === "llm") {
    return tool.llmVisible;
  }
  return tool.source === "generated" && tool.enabled;
}

function filterLabel(filter: ToolFilter, lang: string) {
  const zh = {
    all: "全部",
    built_in: "内置",
    generated: "生成",
    llm: "LLM 可见",
    enabled: "已启用",
  };
  const en = {
    all: "All",
    built_in: "Built-in",
    generated: "Generated",
    llm: "LLM-visible",
    enabled: "Enabled",
  };
  return (lang === "zh" ? zh : en)[filter];
}

function toolFilterCounts(tools: ToolRegistryItem[]) {
  return {
    all: tools.length,
    built_in: tools.filter((tool) => tool.source === "built_in").length,
    generated: tools.filter((tool) => tool.source === "generated").length,
    llm: tools.filter((tool) => tool.llmVisible).length,
    enabled: tools.filter((tool) => tool.source === "generated" && tool.enabled).length,
  } satisfies Record<ToolFilter, number>;
}

function unbundledToolGroupLabel(lang: string) {
  return lang === "zh" ? "未归入工具包" : "Unbundled tools";
}

function toolBundleGroups(tools: ToolRegistryItem[], bundles: ToolBundle[], lang: string): ToolBundleGroup[] {
  const toolByName = new Map(tools.map((tool) => [tool.name, tool]));
  const groupedToolNames = new Set<string>();
  const groups: ToolBundleGroup[] = [];
  for (const bundle of bundles) {
    const groupTools = bundle.toolNames.map((toolName) => toolByName.get(toolName)).filter((tool): tool is ToolRegistryItem => Boolean(tool));
    if (!groupTools.length) {
      continue;
    }
    groupTools.forEach((tool) => groupedToolNames.add(tool.name));
    groups.push({
      bundleId: bundle.bundleId,
      label: bundle.label,
      description: bundle.description,
      tools: groupTools,
      highRiskToolCount: groupTools.filter((tool) => tool.permissionTier === "high").length,
      explicitAllowToolCount: groupTools.filter((tool) => tool.permissionPolicy?.requiresExplicitAllow).length,
    });
  }
  const unbundledTools = tools.filter((tool) => !groupedToolNames.has(tool.name));
  if (unbundledTools.length) {
    groups.push({
      bundleId: "unbundled",
      label: unbundledToolGroupLabel(lang),
      description: lang === "zh" ? "这些工具暂未归入任何工具包，建议先确认用途和风险。" : "Tools not assigned to a package yet. Review purpose and risk before use.",
      tools: unbundledTools,
      highRiskToolCount: unbundledTools.filter((tool) => tool.permissionTier === "high").length,
      explicitAllowToolCount: unbundledTools.filter((tool) => tool.permissionPolicy?.requiresExplicitAllow).length,
    });
  }
  return groups;
}

function bundleLabelsForTool(tool: ToolRegistryItem, bundles: ToolBundle[], lang: string) {
  const labels = (tool.bundleIds ?? [])
    .map((bundleId) => bundles.find((bundle) => bundle.bundleId === bundleId)?.label ?? "")
    .filter(Boolean);
  return labels.length ? labels : [unbundledToolGroupLabel(lang)];
}

function readinessTone(ready: boolean): ToolReadinessTone {
  return ready ? "ready" : "blocked";
}

function toolReadinessCards(tool: ToolRegistryItem, scopeState: ToolAgentScopeState, activeScope: ToolAgentScopeSummary, t: Translate) {
  return [
    {
      key: "scopeVisible",
      label: t("toolsScopeVisible"),
      value: scopeState.visible ? t("toolsVisibleToAgent") : t("toolsHiddenFromAgent"),
      ready: scopeState.visible,
    },
    {
      key: "scopeCallable",
      label: activeScope.isSubagent ? t("toolsSelectedAgent") : t("toolsRuntimeActive"),
      value: scopeState.callable ? t("toolsReady") : t("toolsScopeBlocked"),
      ready: scopeState.callable,
    },
    {
      key: "test",
      label: t("toolsTestPolicy"),
      value: scopeState.testable ? t("toolsTestable") : t("toolsBlocked"),
      ready: scopeState.testable,
    },
    {
      key: "delete",
      label: t("toolsDeleteAllowed"),
      value: tool.deleteAllowed ? t("toolsCanDelete") : t("toolsProtected"),
      ready: tool.deleteAllowed,
    },
  ];
}

function toolPolicyForAgent(agent: AgentInstance | null | undefined): ToolPolicy {
  return agent?.toolPolicy ?? defaultToolPolicy(agent?.toolPolicyId || "default");
}

function policyDraftMode(draft: AgentToolPolicyDraft, toolName: string): ToolPolicyDraftMode {
  if (draft.blockedTools.includes(toolName)) {
    return "blocked";
  }
  if (draft.allowedTools.includes(toolName)) {
    return "allowed";
  }
  if (draft.allowedTools.length > 0) {
    return "excluded";
  }
  return "inherited";
}

function policyDraftModeLabel(mode: ToolPolicyDraftMode, lang: string) {
  const zh = {
    inherited: "未允许",
    allowed: "允许",
    blocked: "禁用",
    excluded: "未列入",
  };
  const en = {
    inherited: "Not allowed",
    allowed: "Allowed",
    blocked: "Blocked",
    excluded: "Excluded",
  };
  return (lang === "zh" ? zh : en)[mode];
}

function toolCategoryLabel(category: string, fallback: string | undefined, lang: string) {
  const normalized = String(category || "").trim();
  const zh: Record<string, string> = {
    workspace_read: "工作区读取",
    workspace_write: "工作区保存",
    code_quality: "代码质量",
    web_research: "网络与检索",
    git_evolution: "Git 与进化",
    task_runtime: "任务运行",
    agent_collaboration: "Agent 协作",
    memory_context: "记忆与上下文",
    self_model: "自我模型",
    media_research: "媒体与科研",
    custom_generated: "自定义工具",
    uncategorized: "未分类",
  };
  const en: Record<string, string> = {
    workspace_read: "Workspace read",
    workspace_write: "Workspace write",
    code_quality: "Code quality",
    web_research: "Web and research",
    git_evolution: "Git and evolution",
    task_runtime: "Task runtime",
    agent_collaboration: "Agent collaboration",
    memory_context: "Memory and context",
    self_model: "Self model",
    media_research: "Media and research",
    custom_generated: "Custom tools",
    uncategorized: "Uncategorized",
  };
  return ((lang === "zh" ? zh : en)[normalized] ?? fallback ?? normalized) || (lang === "zh" ? "未分类" : "Uncategorized");
}

function toolTierLabel(tier: string, lang: string) {
  const normalized = String(tier || "").trim();
  const zh: Record<string, string> = {
    low: "低风险",
    medium: "中风险",
    high: "高风险",
    generated: "自定义",
  };
  const en: Record<string, string> = {
    low: "Low risk",
    medium: "Medium risk",
    high: "High risk",
    generated: "Generated",
  };
  return ((lang === "zh" ? zh : en)[normalized] ?? normalized) || "-";
}

function toolBundleMeta(bundle: ToolBundle, lang: string) {
  const parts = [
    lang === "zh" ? `${bundle.toolCount} 个工具` : `${bundle.toolCount} tools`,
    lang === "zh" ? `${bundle.preferredToolCount} 个优先` : `${bundle.preferredToolCount} preferred`,
  ];
  if (bundle.highRiskToolCount > 0) {
    parts.push(lang === "zh" ? `${bundle.highRiskToolCount} 个高风险` : `${bundle.highRiskToolCount} high risk`);
  }
  if (bundle.explicitAllowToolCount > 0) {
    parts.push(lang === "zh" ? `${bundle.explicitAllowToolCount} 个需显式授权` : `${bundle.explicitAllowToolCount} explicit allow`);
  }
  return parts.join(" · ");
}

function groupPolicyToolsByBundle(
  tools: ToolRegistryItem[],
  bundles: ToolBundle[],
  draft: AgentToolPolicyDraft,
  lang: string,
): ToolPermissionGroup[] {
  const toolByName = new Map(tools.map((tool) => [tool.name, tool]));
  const groups: ToolPermissionGroup[] = [];
  const pushedToolKeys = new Set<string>();
  const pushTool = (group: ToolPermissionGroup, tool: ToolRegistryItem) => {
    const mode = policyDraftMode(draft, tool.name);
    group.tools.push(tool);
    if (mode === "allowed") {
      group.allowedCount += 1;
    } else if (mode === "blocked") {
      group.blockedCount += 1;
    } else {
      group.inheritedCount += 1;
    }
    if (tool.permissionTier === "high" || tool.permissionPolicy?.requiresExplicitAllow) {
      group.highRiskCount += 1;
    }
  };

  for (const bundle of bundles) {
    const group: ToolPermissionGroup = {
      bundleId: bundle.bundleId,
      label: bundle.label,
      description: bundle.description,
      category: bundle.category,
      tools: [],
      allowedCount: 0,
      blockedCount: 0,
      inheritedCount: 0,
      highRiskCount: 0,
    };
    for (const toolName of bundle.toolNames) {
      const tool = toolByName.get(toolName);
      if (!tool) {
        continue;
      }
      pushedToolKeys.add(tool.name);
      pushTool(group, tool);
    }
    if (group.tools.length) {
      groups.push(group);
    }
  }

  const unbundled: ToolPermissionGroup = {
    bundleId: "unbundled",
    label: lang === "zh" ? "未归入工具包" : "Unbundled tools",
    description: lang === "zh" ? "这些工具暂未归入任何工具包，建议单独审查后再授权。" : "Tools not yet assigned to a package. Review them individually before allowing them.",
    category: "unbundled",
    tools: [],
    allowedCount: 0,
    blockedCount: 0,
    inheritedCount: 0,
    highRiskCount: 0,
  };
  for (const tool of tools) {
    if (!pushedToolKeys.has(tool.name)) {
      pushTool(unbundled, tool);
    }
  }
  if (unbundled.tools.length) {
    groups.push(unbundled);
  }

  return groups.sort((left, right) => {
    const leftTouched = left.allowedCount + left.blockedCount;
    const rightTouched = right.allowedCount + right.blockedCount;
    if (leftTouched !== rightTouched) {
      return rightTouched - leftTouched;
    }
    return left.label.localeCompare(right.label);
  });
}

function buildAgentCapabilityPreview(draft: AgentToolPolicyDraft, tools: ToolRegistryItem[], lang: string) {
  const allowed = new Set(draft.allowedTools);
  const blocked = new Set(draft.blockedTools);
  const inherited = Math.max(0, tools.length - allowed.size - blocked.size);
  const effectiveAllowed = allowed.size;
  const highRiskAllowed = tools.filter((tool) => allowed.has(tool.name) && (tool.permissionTier === "high" || tool.permissionPolicy?.requiresExplicitAllow)).length;
  const explicitAllowed = tools.filter((tool) => allowed.has(tool.name) && tool.permissionPolicy?.requiresExplicitAllow).length;
  return {
    effectiveAllowed,
    preferred: draft.preferredTools.length,
    blocked: draft.blockedTools.length,
    inherited,
    highRiskAllowed,
    explicitAllowed,
    writeBoundaryLabel: draft.writeScopes.includes("shared")
      ? lang === "zh" ? "私人与共享" : "Private and shared"
      : draft.writeScopes.includes("private")
        ? lang === "zh" ? "仅私人" : "Private only"
        : lang === "zh" ? "未开放文件写入" : "File writes disabled",
  };
}

function toolPolicyModeCounts(policy: ToolPolicy, tools: ToolRegistryItem[]) {
  return tools.reduce(
    (counts, tool) => {
      counts[toolPolicyMode(policy, tool)] += 1;
      return counts;
    },
    { inherited: 0, explicit_required: 0, allowed: 0, blocked: 0, excluded: 0 } satisfies Record<ToolPolicyMode, number>,
  );
}

function toolPolicyMode(policy: ToolPolicy, tool: ToolRegistryItem | string): ToolPolicyMode {
  const toolName = typeof tool === "string" ? tool : tool.name;
  const requiresExplicitAllow = typeof tool === "string" ? false : Boolean(tool.permissionPolicy?.requiresExplicitAllow);
  const allowed = new Set(policy.allowedTools ?? []);
  const blocked = new Set(policy.blockedTools ?? []);
  if (blocked.has(toolName)) {
    return "blocked";
  }
  if (allowed.has(toolName)) {
    return "allowed";
  }
  if (requiresExplicitAllow) {
    return "explicit_required";
  }
  if (allowed.size > 0) {
    return "excluded";
  }
  return "inherited";
}

function toolPolicyModeLabel(mode: ToolPolicyMode, lang: string) {
  const zh = {
    inherited: "未允许",
    explicit_required: "需显式授权",
    allowed: "允许清单",
    blocked: "禁用",
    excluded: "未在允许清单",
  };
  const en = {
    inherited: "Not allowed",
    explicit_required: "Explicit allow required",
    allowed: "Allow-list",
    blocked: "Blocked",
    excluded: "Excluded",
  };
  return (lang === "zh" ? zh : en)[mode];
}

function agentTestLabel(agent: ToolTestResponse["agent"] | null | undefined, lang: string) {
  const agentId = String(agent?.agentId ?? "").trim();
  if (!agentId) {
    return lang === "zh" ? "未绑定 Agent" : "No Agent";
  }
  const code = String(agent?.agentCode ?? "").trim();
  const name = String(agent?.displayName ?? "").trim();
  return code && name ? `${code} · ${name}` : code || name || agentId;
}

function toolTestKey(toolId: string | null | undefined, agentScopeId: string | null | undefined, agentId: string | null | undefined) {
  return [toolId ?? "", agentScopeId ?? "", agentId ?? ""].join("::");
}

function testResultSummaryCards(result: ToolTestResponse, t: Translate) {
  return [
    {
      key: "status",
      label: t("toolsTestResult"),
      value: result.status,
      ok: result.status === "succeeded",
    },
    {
      key: "agent",
      label: t("toolsAgentCompatibility"),
      value: result.agentCompatibility.status,
      ok: result.agentCompatibility.status === "succeeded",
    },
    {
      key: "timeout",
      label: t("toolsTimedOut"),
      value: result.timeout.timedOut ? t("yes") : t("no"),
      ok: !result.timeout.timedOut,
    },
    {
      key: "duration",
      label: t("toolsDuration"),
      value: `${result.timeout.durationMs}ms`,
      ok: true,
    },
  ];
}

function image2ModelLabel(config: ToolImage2ModelConfig | undefined, lang: string) {
  const selected = config?.selectedModel;
  if (!selected) {
    return lang === "zh" ? "加载中" : "Loading";
  }
  if (!selected.modelRef) {
    return lang === "zh" ? "未设置，使用环境变量/内置回退" : "Not set, using env/built-in fallback";
  }
  return selected.label || selected.model || selected.modelRef;
}

function image2KeyStateLabel(config: ToolImage2ModelConfig | undefined, lang: string) {
  const selected = config?.selectedModel;
  if (!selected || !selected.modelRef) {
    return lang === "zh" ? "按回退配置解析" : "Resolved by fallback config";
  }
  if (!selected.apiKeyEnv) {
    return lang === "zh" ? "未声明密钥变量" : "No key env declared";
  }
  return selected.apiKeyConfigured
    ? lang === "zh" ? "密钥已配置" : "Key configured"
    : lang === "zh" ? "密钥未配置" : "Key missing";
}

function image2DiscoveryStateLabel(config: ToolImage2ModelConfig | undefined, lang: string) {
  const status = config?.selectedModel.modelDiscoveryStatus || "";
  const count = config?.selectedModel.discoveredModels?.length ?? 0;
  if (status === "succeeded") {
    return lang === "zh" ? `已发现 ${count} 个图片模型` : `${count} image models`;
  }
  if (status === "empty") {
    return lang === "zh" ? "未发现图片模型" : "No image models found";
  }
  if (status === "failed") {
    return lang === "zh" ? "发现失败" : "Discovery failed";
  }
  if (status === "skipped") {
    return lang === "zh" ? "无需发现" : "Discovery skipped";
  }
  return lang === "zh" ? "未请求发现" : "Discovery not requested";
}

function scopeLabel(scope: ToolAgentScopeSummary, lang: string, t: Translate) {
  if (scope.id === "main_agent") {
    return t("toolsMainAgent");
  }
  if (scope.id === "subagent_default") {
    return t("toolsSubagentDefault");
  }
  if (scope.id === "subagent_explorer") {
    return t("toolsSubagentExplorer");
  }
  if (scope.id === "subagent_worker") {
    return t("toolsSubagentWorker");
  }
  return scope.label || (lang === "zh" ? "Agent" : "Agent");
}

function toolsBulkCopy(lang: string) {
  return lang === "zh"
    ? {
        selected: "已选",
        selectVisible: "选择当前列表",
        clear: "清空",
        enable: "批量启用",
        disable: "批量停用",
        delete: "批量删除",
        working: "批量处理中...",
        noSelection: "请先选择工具。",
        skippedToggle: "不是可启停的已验证生成工具，跳过",
        skippedDelete: "受保护或不可删除，跳过",
        deleteConfirm: "确认批量删除已选工具？受保护或不可删除的工具会自动跳过。",
        enableResult: "批量启用完成",
        disableResult: "批量停用完成",
        deleteResult: "批量删除完成",
      }
    : {
        selected: "Selected",
        selectVisible: "Select visible",
        clear: "Clear",
        enable: "Bulk enable",
        disable: "Bulk disable",
        delete: "Bulk delete",
        working: "Working...",
        noSelection: "Select tools first.",
        skippedToggle: "Not a toggleable validated generated tool; skipped",
        skippedDelete: "Protected or not deletable; skipped",
        deleteConfirm: "Delete the selected tools? Protected or non-deletable tools will be skipped.",
        enableResult: "Bulk enable finished",
        disableResult: "Bulk disable finished",
        deleteResult: "Bulk delete finished",
      };
}

function toolsBulkActionSummary(action: string, success: number, skipped: number, failed: number, notes: string[], lang: string) {
  const parts = lang === "zh"
    ? [`成功 ${success}`, `跳过 ${skipped}`, `失败 ${failed}`]
    : [`success ${success}`, `skipped ${skipped}`, `failed ${failed}`];
  const preview = notes.slice(0, 3).join("；");
  return preview ? `${action}: ${parts.join(" / ")}。${preview}` : `${action}: ${parts.join(" / ")}`;
}

function canBulkToggleTool(tool: ToolRegistryItem) {
  return tool.source === "generated" && Boolean(tool.validated) && tool.status === "validated";
}

function toolRegistryCountsForTools(tools: ToolRegistryItem[], currentCounts: ToolRegistryPayload["counts"]) {
  return {
    ...currentCounts,
    total: tools.length,
    builtIn: tools.filter((tool) => tool.source === "built_in").length,
    generated: tools.filter((tool) => tool.source === "generated").length,
    llmVisible: tools.filter((tool) => tool.llmVisible).length,
    runtimeActive: tools.filter((tool) => tool.runtimeActive).length,
    enabledGenerated: tools.filter((tool) => tool.source === "generated" && tool.enabled).length,
    invalidGenerated: tools.filter((tool) => tool.source === "generated" && tool.status === "invalid").length,
  };
}

function toolRegistryPayloadWithTools(payload: ToolRegistryPayload, tools: ToolRegistryItem[]): ToolRegistryPayload {
  return {
    ...payload,
    tools,
    counts: toolRegistryCountsForTools(tools, payload.counts),
  };
}

function updatedToolRegistryPayload(
  payload: ToolRegistryPayload | undefined,
  toolId: string,
  updater: (tool: ToolRegistryItem) => ToolRegistryItem,
): ToolRegistryPayload | undefined {
  if (!payload) {
    return payload;
  }
  let updated = false;
  const tools = payload.tools.map((tool) => {
    if (tool.id !== toolId) {
      return tool;
    }
    updated = true;
    return updater(tool);
  });
  return updated ? toolRegistryPayloadWithTools(payload, tools) : payload;
}

function removedToolRegistryPayload(payload: ToolRegistryPayload | undefined, toolId: string): ToolRegistryPayload | undefined {
  if (!payload) {
    return payload;
  }
  const tools = payload.tools.filter((tool) => tool.id !== toolId);
  return tools.length === payload.tools.length ? payload : toolRegistryPayloadWithTools(payload, tools);
}

function optimisticToolEnabled(tool: ToolRegistryItem, enabled: boolean): ToolRegistryItem {
  return {
    ...tool,
    enabled,
    runtimeActive: enabled ? tool.runtimeActive : false,
    llmVisible: enabled ? tool.llmVisible : false,
    updatedAt: new Date().toISOString(),
  };
}

function isToolWriteOutcomeUncertain(error: unknown): boolean {
  const status = error instanceof Error ? (error as Error & { status?: number }).status : undefined;
  return typeof status !== "number" || status >= 500 || status === 408;
}

class ToolWriteInProgressError extends Error {}

export function ToolsRoute() {
  const { lang, t, dictionaryReady } = useAppI18n({ domains: ["tools"] });
  const location = useLocation();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const workspaceView = resolveToolsWorkspaceView(searchParams);
  const [bulkSelectionMode, setBulkSelectionMode] = useState(false);
  const bulkCopy = useMemo(() => toolsBulkCopy(lang), [lang]);
  const queryClient = useQueryClient();
  const [activeFilter, setActiveFilter] = useState<ToolFilter>("all");
  const [searchText, setSearchText] = useState("");
  const [toolPolicySearchText, setToolPolicySearchText] = useState("");
  const [activeAgentScopeId, setActiveAgentScopeId] = useState(MAIN_AGENT_SCOPE_ID);
  const [activePolicyAgentId, setActivePolicyAgentId] = useState("");
  const [toolPolicyDraft, setToolPolicyDraft] = useState<AgentToolPolicyDraft>(() => toolPolicyDraftFromAgent(null));
  const [toolPolicyDraftAgentId, setToolPolicyDraftAgentId] = useState("");
  const previousToolPolicyBaselineRef = useRef<{ agentId: string; baseline: AgentToolPolicyDraft }>({
    agentId: "",
    baseline: toolPolicyDraftFromAgent(null),
  });
  const [toolPolicyPreview, setToolPolicyPreview] = useState<AgentToolPolicyConfiguration | null>(null);
  const [activeToolId, setActiveToolId] = useState<string | null>(null);
  const [selectedBundleId, setSelectedBundleId] = useState("");
  const [leftPanelCollapsed, setLeftPanelCollapsed] = useState(false);
  useEffect(() => {
    migrateLegacyNumericPane(TOOLS_LAYOUT_ID, "left", TOOLS_LEFT_PANEL_WIDTH_KEY);
  }, []);
  const {
    layoutRef: toolsLayoutRef,
    registerSplitContainer: registerToolsContainer,
    paneVariablesStyle: toolsPaneVariablesStyle,
    widths: toolsPaneWidths,
    draggingPaneId: toolsDraggingPaneId,
    startResize: startToolsPaneResize,
    onResizeKeyDown: onToolsPaneResizeKeyDown,
  } = usePersistedPaneResize({
    layoutId: TOOLS_LAYOUT_ID,
    panes: TOOLS_LEFT_PANES,
    preserveMainMinWidth: 480,
  });
  const leftPanelWidth = toolsPaneWidths.left ?? TOOLS_LEFT_PANE.defaultWidth;
  const [selectedToolIds, setSelectedToolIds] = useState<Set<string>>(() => new Set());
  const [bulkSelectionAnchorToolId, setBulkSelectionAnchorToolId] = useState<string | null>(null);
  const [bulkToolPending, setBulkToolPending] = useState(false);
  const toolWriteOwners = useRef(new Map<string, object>());
  const [pendingToolWrites, setPendingToolWrites] = useState<ReadonlyMap<string, "enable" | "delete">>(new Map());
  function beginToolWrite(toolId: string, kind: "enable" | "delete") {
    if (toolWriteOwners.current.has(toolId)) throw new ToolWriteInProgressError("Tool operation in progress");
    const owner = {};
    toolWriteOwners.current.set(toolId, owner);
    setPendingToolWrites(current => new Map(current).set(toolId, kind));
    return () => {
      if (toolWriteOwners.current.get(toolId) !== owner) return;
      toolWriteOwners.current.delete(toolId);
      setPendingToolWrites(current => { const next = new Map(current); next.delete(toolId); return next; });
    };
  }
  const [toolConfirm, setToolConfirm] = useState<null | {
    kind: "bulk-delete" | "delete-one";
    toolId?: string;
    toolName?: string;
  }>(null);
  const [toolPolicyConfirm, setToolPolicyConfirm] = useState<null | {
    agent: AgentInstance;
    draft: AgentToolPolicyDraft;
    basePolicy: ToolPolicy | undefined;
    preview: AgentToolPolicyConfiguration;
  }>(null);
  const [notice, setNotice] = useState<{ tone: "neutral" | "success" | "error"; text: string }>({
    tone: "neutral",
    text: "",
  });
  const capabilityToolDraftHandoff = useMemo(
    () => readAgentCapabilityToolDraftHandoffFromRouteState(location.state),
    [location.state],
  );
  const capabilityToolDraftHandoffKey = useMemo(
    () => capabilityToolDraftHandoff
      ? [
          location.key,
          capabilityToolDraftHandoff.agentId,
          capabilityToolDraftHandoff.expectedUpdatedAt,
          capabilityToolDraftHandoff.expectedConfigRevision,
          capabilityToolDraftHandoff.toolNames.join(","),
        ].join("|")
      : "",
    [capabilityToolDraftHandoff, location.key],
  );
  const [validatedCapabilityHandoffKey, setValidatedCapabilityHandoffKey] = useState("");
  const [failedCapabilityHandoffKey, setFailedCapabilityHandoffKey] = useState("");
  const consumedCapabilityHandoffKeyRef = useRef("");
  const [testResult, setTestResult] = useState<ScopedToolTestResult | null>(null);
  const pageVisible = usePageVisibility();
  const requestedAgentId = useMemo(() => String(searchParams.get("agent") || "").trim(), [searchParams]);
  const requestedScopeId = useMemo(() => String(searchParams.get("scope") || "").trim(), [searchParams]);
  const requestedToolKey = useMemo(() => String(searchParams.get("tool") || searchParams.get("toolId") || "").trim(), [searchParams]);
  const requestedBundleId = useMemo(() => String(searchParams.get("bundle") || searchParams.get("bundleId") || "").trim(), [searchParams]);
  const requestedFocus = useMemo(() => normalizeToolDeepLinkFocus(searchParams.get("focus")), [searchParams]);
  const returnToPath = useMemo(() => safeAgentCenterReturnToPath(searchParams.get("returnTo")), [searchParams]);
  const returnToLabel = useMemo(() => {
    const normalized = String(searchParams.get("returnLabel") || "").trim();
    if (normalized === "agents") {
      return lang === "zh" ? "返回 Agent 配置" : "Back to Agent config";
    }
    return lang === "zh" ? "返回来源页" : "Back";
  }, [lang, searchParams]);

  const toolsQuery = useQuery({
    queryKey: queryKeys.tools(),
    queryFn: () => fetchToolRegistry(),
    staleTime: 30_000,
    refetchInterval: false,
    refetchIntervalInBackground: false,
  });

  const image2ModelsQuery = useQuery({
    queryKey: queryKeys.toolImage2Models(),
    queryFn: () => fetchToolImage2Models(),
    refetchInterval: false,
    refetchIntervalInBackground: false,
  });

  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: queryKeys.tools() });
    void queryClient.invalidateQueries({ queryKey: queryKeys.agents() });
    void queryClient.invalidateQueries({ queryKey: queryKeys.toolImage2Models() });
    void queryClient.invalidateQueries({ queryKey: queryKeys.toolWebSearchHealth() });
  };

  const tools = toolsQuery.data?.tools ?? [];
  const toolBundles = toolsQuery.data?.toolBundles ?? [];
  const agentScopes = toolsQuery.data?.agentScopes ?? [];
  const activeAgentScope =
    agentScopes.find((scope) => scope.id === activeAgentScopeId) ??
    ({
      id: MAIN_AGENT_SCOPE_ID,
      label: "Main agent",
      kind: "main",
      isSubagent: false,
      mode: "runtime",
      description: "",
      counts: { total: tools.length, visible: tools.length, callable: tools.length, blocked: 0 },
    } satisfies ToolAgentScopeSummary);
  const visibleTools = useMemo(() => {
    const query = searchText.trim().toLowerCase();
    return tools.filter((tool) => {
      const scopeState = scopeStateForTool(tool, activeAgentScopeId);
      if (!scopeState.visible) {
        return false;
      }
      if (!matchesFilter(tool, activeFilter)) {
        return false;
      }
      if (!query) {
        return true;
      }
      return [
        tool.name,
        tool.description,
        tool.source,
        tool.status,
        tool.category,
        tool.categoryLabel,
        ...(tool.bundleIds ?? []),
        ...bundleLabelsForTool(tool, toolBundles, lang),
      ].join(" ").toLowerCase().includes(query);
    });
  }, [activeAgentScopeId, activeFilter, lang, searchText, toolBundles, tools]);
  const visibleToolBundleGroups = useMemo(
    () => toolBundleGroups(visibleTools, toolBundles, lang),
    [lang, toolBundles, visibleTools],
  );
  const firstVisibleTool = visibleToolBundleGroups[0]?.tools[0];
  const toolRegistryRows = useMemo(() => {
    const total = visibleToolBundleGroups.reduce((count, group) => count + group.tools.length, 0);
    const rows: ToolRegistryVirtualRow[] = [];
    let position = 0;
    for (const group of visibleToolBundleGroups) {
      rows.push({ key: `group:${group.bundleId}`, kind: "group", group });
      group.tools.forEach((tool, index) => {
        position += 1;
        rows.push({
          key: `tool:${tool.id}:${group.bundleId}`,
          kind: "tool",
          tool,
          position,
          total,
          isLastInGroup: index === group.tools.length - 1,
        });
      });
    }
    return rows;
  }, [visibleToolBundleGroups]);
  const selectedTools = useMemo(
    () => visibleTools.filter((tool) => selectedToolIds.has(tool.id)),
    [selectedToolIds, visibleTools],
  );
  const allVisibleToolsSelected = visibleTools.length > 0 && selectedTools.length === visibleTools.length;
  const deepLinkTargetTool = useMemo(
    () => requestedToolKey ? tools.find((tool) => toolMatchesDeepLink(tool, requestedToolKey)) ?? null : null,
    [requestedToolKey, tools],
  );
  const deepLinkTargetBundle = useMemo(
    () => requestedBundleId ? toolBundles.find((bundle) => bundle.bundleId === requestedBundleId) ?? null : null,
    [requestedBundleId, toolBundles],
  );
  const defaultSelectedBundle = useMemo(
    () => toolBundles.find((bundle) => bundle.toolCount > 0) ?? toolBundles[0] ?? null,
    [toolBundles],
  );
  const selectedBundle = useMemo(
    () => selectedBundleId === "unbundled" ? null : toolBundles.find((bundle) => bundle.bundleId === selectedBundleId) ?? deepLinkTargetBundle ?? defaultSelectedBundle,
    [deepLinkTargetBundle, defaultSelectedBundle, selectedBundleId, toolBundles],
  );
  const activeTool = tools.find((tool) => tool.id === activeToolId) ?? deepLinkTargetTool ?? firstVisibleTool ?? null;
  const activeToolBundleLabels = activeTool ? bundleLabelsForTool(activeTool, toolBundles, lang) : [];
  const activeScopeState = activeTool ? scopeStateForTool(activeTool, activeAgentScope.id) : null;

  const agentsQuery = useQuery({
    queryKey: queryKeys.agents(),
    queryFn: () => listAgentSummaries(),
    staleTime: 30_000,
    refetchInterval: false,
    refetchIntervalInBackground: false,
  });
  const activeAgents = useMemo(
    () => (agentsQuery.data ?? []).filter((agent) => agent.status !== "archived"),
    [agentsQuery.data],
  );
  const deepLinkTargetAgent = useMemo(
    () => requestedAgentId ? activeAgents.find((agent) => agentMatchesDeepLink(agent, requestedAgentId)) ?? null : null,
    [activeAgents, requestedAgentId],
  );
  const selectedSummary = activeAgents.find((agent) => agent.agentId === activePolicyAgentId) ?? deepLinkTargetAgent ?? activeAgents[0] ?? null;
  // Summary rows intentionally omit tool policy. Never seed a writable draft
  // from that omission: doing so would replace existing grants with an empty list.
  const needsPolicy = workspaceView === "policy" && Boolean(selectedSummary && !selectedSummary.toolPolicy);
  const policyDetail = useQuery({
    queryKey: [...queryKeys.agents(), "tool-editor", selectedSummary?.agentId, selectedSummary?.updatedAt, selectedSummary?.configRevision],
    enabled: needsPolicy,
    queryFn: async ({ signal }) => {
      const detail = await fetchAgentPolicyDetail(selectedSummary!.agentId, signal);
      if (detail.agentId !== selectedSummary?.agentId || !detail.toolPolicy) throw new Error("Agent policy unavailable");
      return detail;
    },
    staleTime: 0,
    retry: 1,
  });
  const activePolicyAgent = needsPolicy ? (policyDetail.isError ? null : policyDetail.data ?? null) : selectedSummary;
  const activePolicyAgentLabel = activePolicyAgent
    ? [activePolicyAgent.agentCode, activePolicyAgent.displayName || activePolicyAgent.agentId].filter(Boolean).join(" · ")
    : lang === "zh" ? "未选择 Agent" : "No Agent selected";
  const activePolicyAgentRef = useRef<AgentInstance | null>(activePolicyAgent);
  activePolicyAgentRef.current = activePolicyAgent;
  const agentsQueryRef = useRef(agentsQuery);
  agentsQueryRef.current = agentsQuery;
  const toolsQueryRef = useRef(toolsQuery);
  toolsQueryRef.current = toolsQuery;
  const activePolicy = toolPolicyForAgent(activePolicyAgent);
  const activePolicyMode = activeTool && activePolicyAgent ? toolPolicyMode(activePolicy, activeTool) : "inherited";
  const allEditablePolicyTools = useMemo(() => tools.filter((tool) => tool.llmVisible || tool.runtimeActive), [tools]);
  const editablePolicyTools = useMemo(() => {
    const query = toolPolicySearchText.trim().toLowerCase();
    return allEditablePolicyTools.filter((tool) => {
      if (!query) {
        return true;
      }
      return [
        tool.name,
        tool.description,
        tool.source,
        tool.status,
        tool.category,
        tool.categoryLabel,
        tool.permissionTier,
        ...(tool.bundleIds ?? []),
        ...(tool.capabilityTags ?? []),
        ...(tool.riskTags ?? []),
      ].join(" ").toLowerCase().includes(query);
    });
  }, [allEditablePolicyTools, toolPolicySearchText]);
  const editablePolicyGroups = useMemo(
    () => groupPolicyToolsByBundle(editablePolicyTools, toolBundles, toolPolicyDraft, lang),
    [editablePolicyTools, lang, toolBundles, toolPolicyDraft],
  );
  const toolPolicyDirty = !toolPolicyDraftEqualsAgent(toolPolicyDraft, activePolicyAgent);
  const capabilityPreview = useMemo(
    () => buildAgentCapabilityPreview(toolPolicyDraft, allEditablePolicyTools, lang),
    [allEditablePolicyTools, lang, toolPolicyDraft],
  );
  const scopedTools = useMemo(
    () => tools.filter((tool) => scopeStateForTool(tool, activeAgentScopeId).visible),
    [activeAgentScopeId, tools],
  );
  const filterCounts = useMemo(() => toolFilterCounts(scopedTools), [scopedTools]);

  useEffect(() => {
    if (deepLinkTargetTool && activeToolId !== deepLinkTargetTool.id) {
      setActiveToolId(deepLinkTargetTool.id);
      setActiveFilter("all");
      return;
    }
    if (!activeToolId || !tools.some((tool) => tool.id === activeToolId)) {
      setActiveToolId(firstVisibleTool?.id ?? null);
    }
  }, [activeToolId, deepLinkTargetTool, tools, firstVisibleTool]);

  useEffect(() => {
    if (requestedScopeId && agentScopes.some((scope) => scope.id === requestedScopeId) && activeAgentScopeId !== requestedScopeId) {
      setActiveAgentScopeId(requestedScopeId);
      return;
    }
    if (!agentScopes.length || agentScopes.some((scope) => scope.id === activeAgentScopeId)) {
      return;
    }
    setActiveAgentScopeId(MAIN_AGENT_SCOPE_ID);
  }, [activeAgentScopeId, agentScopes, requestedScopeId]);

  useEffect(() => {
    if (!activeAgents.length) {
      setActivePolicyAgentId("");
      return;
    }
    if (deepLinkTargetAgent && activePolicyAgentId !== deepLinkTargetAgent.agentId) {
      setActivePolicyAgentId(deepLinkTargetAgent.agentId);
      return;
    }
    if (!activePolicyAgentId || !activeAgents.some((agent) => agent.agentId === activePolicyAgentId)) {
      setActivePolicyAgentId(activeAgents[0].agentId);
    }
  }, [activeAgents, activePolicyAgentId, deepLinkTargetAgent]);

  useEffect(() => {
    const nextAgentId = activePolicyAgent?.agentId ?? "";
    const nextBaseline = toolPolicyDraftFromAgent(activePolicyAgent);
    const previous = previousToolPolicyBaselineRef.current;
    previousToolPolicyBaselineRef.current = { agentId: nextAgentId, baseline: nextBaseline };
    setToolPolicyDraftAgentId(nextAgentId);
    setToolPolicyDraft((current) => {
      if (previous.agentId !== nextAgentId) return nextBaseline;
      return toolPolicyDraftEqualsDraft(current, previous.baseline) ? nextBaseline : current;
    });
  }, [activePolicyAgent?.agentId, activePolicyAgent?.toolPolicy]);

  useEffect(() => {
    if (!capabilityToolDraftHandoffKey) return;
    let cancelled = false;
    setValidatedCapabilityHandoffKey("");
    setFailedCapabilityHandoffKey("");
    void Promise.all([
      agentsQueryRef.current.refetch(),
      toolsQueryRef.current.refetch(),
    ]).then(([agentsResult, toolsResult]) => {
      if (cancelled) return;
      if (
        agentsResult.isError
        || agentsResult.isRefetchError
        || toolsResult.isError
        || toolsResult.isRefetchError
      ) {
        setFailedCapabilityHandoffKey(capabilityToolDraftHandoffKey);
        return;
      }
      setValidatedCapabilityHandoffKey(capabilityToolDraftHandoffKey);
    }).catch(() => {
      if (!cancelled) setFailedCapabilityHandoffKey(capabilityToolDraftHandoffKey);
    });
    return () => {
      cancelled = true;
    };
  }, [capabilityToolDraftHandoffKey]);

  useEffect(() => {
    if (!capabilityToolDraftHandoff || !capabilityToolDraftHandoffKey) return;
    if (consumedCapabilityHandoffKeyRef.current === capabilityToolDraftHandoffKey) return;
    const finish = (nextNotice: { tone: "neutral" | "success" | "error"; text: string }) => {
      consumedCapabilityHandoffKeyRef.current = capabilityToolDraftHandoffKey;
      setNotice(nextNotice);
      navigate(
        { pathname: location.pathname, search: location.search, hash: location.hash },
        {
          replace: true,
          state: withoutAgentCapabilityToolDraftHandoffRouteState(location.state),
        },
      );
    };
    if (failedCapabilityHandoffKey === capabilityToolDraftHandoffKey || (needsPolicy && policyDetail.isError)) {
      finish({
        tone: "error",
        text: lang === "zh"
          ? "无法刷新目标 Agent 和工具注册表，未填入工具配置草稿。请返回能力诊断后重试。"
          : "Could not refresh the target Agent and tool registry, so no tools were staged. Return to capability diagnostics and try again.",
      });
      return;
    }
    if (validatedCapabilityHandoffKey !== capabilityToolDraftHandoffKey) return;
    if (needsPolicy && policyDetail.isFetching) return;
    if (agentsQuery.isPending || toolsQuery.isPending || agentsQuery.isFetching || toolsQuery.isFetching) return;
    if (!deepLinkTargetAgent || deepLinkTargetAgent.agentId !== capabilityToolDraftHandoff.agentId) {
      finish({
        tone: "error",
        text: lang === "zh"
          ? "目标 Agent 已变化，未填入工具配置草稿。"
          : "The target Agent changed, so no tools were staged.",
      });
      return;
    }
    if (activePolicyAgentId !== capabilityToolDraftHandoff.agentId) return;
    if (activePolicyAgent?.agentId !== capabilityToolDraftHandoff.agentId) return;
    if (toolPolicyDraftAgentId !== capabilityToolDraftHandoff.agentId) return;
    if (!isAgentCapabilityToolDraftHandoffCurrent(capabilityToolDraftHandoff, activePolicyAgent)) {
      finish({
        tone: "error",
        text: lang === "zh"
          ? "Agent 配置在诊断后已变化，未填入旧草稿。请返回重新打开能力诊断。"
          : "The Agent configuration changed after diagnostics, so the outdated draft was not staged. Reopen capability diagnostics.",
      });
      return;
    }

    const assignableNames = new Set(allEditablePolicyTools.map((tool) => tool.name));
    const eligibleNames = capabilityToolDraftHandoff.toolNames.filter((name) => assignableNames.has(name));
    const unavailableNames = capabilityToolDraftHandoff.toolNames.filter((name) => !assignableNames.has(name));
    const plan = stageCapabilityToolNamesInAllowlistDraft(toolPolicyDraft, eligibleNames);
    const skippedNames = Array.from(new Set([...plan.skippedBlocked, ...unavailableNames]));
    if (plan.additions.length) {
      setToolPolicyDraft((current) => stageCapabilityToolNamesInAllowlistDraft(current, eligibleNames).nextDraft);
      const stagedToolNames = new Set(plan.additions);
      let revealBundleId = "unbundled";
      let revealBundleOverlap = 0;
      for (const bundle of toolBundles) {
        const overlap = bundle.toolNames.reduce(
          (count, toolName) => count + (stagedToolNames.has(toolName) ? 1 : 0),
          0,
        );
        if (overlap > revealBundleOverlap) {
          revealBundleId = bundle.bundleId;
          revealBundleOverlap = overlap;
        }
      }
      setToolPolicySearchText("");
      setSelectedBundleId(revealBundleId);
      setToolPolicyPreview(null);
      const skippedSuffix = skippedNames.length
        ? (lang === "zh"
          ? ` 未填入：${skippedNames.join("、")}（当前被禁用或不可分配）。`
          : ` Not staged: ${skippedNames.join(", ")} (blocked or unavailable in the current editor).`)
        : "";
      finish({
        tone: "success",
        text: lang === "zh"
          ? `已将 ${plan.additions.length} 个能力诊断缺失工具填入该 Agent 的工具策略草稿（尚未保存）：${plan.additions.join("、")}。请核对允许清单，再点击“保存工具配置”。${skippedSuffix}`
          : `Staged ${plan.additions.length} diagnostic tool${plan.additions.length === 1 ? "" : "s"} in this Agent's tool policy draft (not saved): ${plan.additions.join(", ")}. Review the allowed list, then select Save tool config.${skippedSuffix}`,
      });
      return;
    }
    const alreadyAllowed = eligibleNames.filter((name) => !plan.skippedBlocked.includes(name));
    if (alreadyAllowed.length && !skippedNames.length) {
      finish({
        tone: "neutral",
        text: lang === "zh"
          ? `这些工具已在该 Agent 的工具策略草稿中允许：${alreadyAllowed.join("、")}。`
          : `These tools are already allowed in this Agent's tool policy draft: ${alreadyAllowed.join(", ")}.`,
      });
      return;
    }
    finish({
      tone: "error",
      text: lang === "zh"
        ? `未填入工具配置草稿：${skippedNames.join("、")} 当前被禁用或不可分配。`
        : `No tools were staged: ${skippedNames.join(", ")} blocked or unavailable in the current editor.`,
    });
  }, [
    activePolicyAgent,
    activePolicyAgentId,
    agentsQuery.isFetching,
    agentsQuery.isPending,
    allEditablePolicyTools,
    capabilityToolDraftHandoff,
    capabilityToolDraftHandoffKey,
    deepLinkTargetAgent,
    failedCapabilityHandoffKey,
    lang,
    location.hash,
    location.pathname,
    location.search,
    location.state,
    navigate,
    toolPolicyDraft,
    toolPolicyDraftAgentId,
    toolBundles,
    toolsQuery.isFetching,
    toolsQuery.isPending,
    needsPolicy,
    policyDetail.isError,
    policyDetail.isFetching,
    validatedCapabilityHandoffKey,
  ]);

  useEffect(() => {
    if (requestedToolKey && deepLinkTargetTool?.id === activeToolId) {
      return;
    }
    if (activeToolId && !visibleTools.some((tool) => tool.id === activeToolId)) {
      setActiveToolId(firstVisibleTool?.id ?? null);
    }
  }, [activeToolId, deepLinkTargetTool?.id, firstVisibleTool, requestedToolKey, visibleTools]);

  useEffect(() => {
    if (deepLinkTargetBundle && selectedBundleId !== deepLinkTargetBundle.bundleId) {
      setSelectedBundleId(deepLinkTargetBundle.bundleId);
      return;
    }
    if (selectedBundleId !== "unbundled" && (!selectedBundleId || !toolBundles.some((bundle) => bundle.bundleId === selectedBundleId))) {
      setSelectedBundleId(defaultSelectedBundle?.bundleId ?? "");
    }
  }, [deepLinkTargetBundle, defaultSelectedBundle, selectedBundleId, toolBundles]);

  useEffect(() => {
    if (!searchParams.get("focus") && !requestedToolKey && !requestedBundleId) {
      return;
    }
    const targetId = requestedFocus === "detail" || requestedFocus === "test"
      ? "agent-tools-detail"
      : requestedFocus === "bundle"
        ? "agent-tools-bundles"
        : "agent-tools-policy";
    window.requestAnimationFrame(() => {
      document.getElementById(targetId)?.scrollIntoView({ block: "nearest", behavior: "smooth" });
    });
  }, [requestedBundleId, requestedFocus, requestedToolKey, searchParams, workspaceView]);

  useEffect(() => {
    setSelectedToolIds((current) => {
      const visibleIds = new Set(visibleTools.map((tool) => tool.id));
      const next = new Set(Array.from(current).filter((toolId) => visibleIds.has(toolId)));
      return next.size === current.size ? current : next;
    });
  }, [visibleTools]);

  const enableMutation = useMutation({
    mutationFn: (payload: { toolId: string; enabled: boolean }) =>
      setGeneratedToolEnabled(payload.toolId, payload.enabled),
    onMutate: async (payload) => {
      const release = beginToolWrite(payload.toolId, "enable");
      try {
        await queryClient.cancelQueries({ queryKey: queryKeys.tools() });
        const previousTool = queryClient.getQueryData<ToolRegistryPayload>(queryKeys.tools())?.tools.find(tool => tool.id === payload.toolId);
        queryClient.setQueryData<ToolRegistryPayload | undefined>(
          queryKeys.tools(),
          (current) => updatedToolRegistryPayload(
            current,
            payload.toolId,
            (tool) => optimisticToolEnabled(tool, payload.enabled),
          ),
        );
        const optimisticTool = queryClient.getQueryData<ToolRegistryPayload>(queryKeys.tools())?.tools.find(tool => tool.id === payload.toolId);
        return { previousTool, optimisticTool, release };
      } catch (error) {
        release();
        throw error;
      }
    },
    onSuccess: (tool) => {
      queryClient.setQueryData<ToolRegistryPayload | undefined>(
        queryKeys.tools(),
        (current) => updatedToolRegistryPayload(current, tool.id, () => tool),
      );
      setNotice({
        tone: "success",
        text: tool.enabled
          ? lang === "zh" ? `已启用 ${tool.name}` : `Enabled ${tool.name}`
          : lang === "zh" ? `已停用 ${tool.name}` : `Disabled ${tool.name}`,
      });
      refresh();
    },
    onError: (error, variables, context) => {
      if (error instanceof ToolWriteInProgressError) return;
      if (context?.previousTool) {
        queryClient.setQueryData<ToolRegistryPayload | undefined>(queryKeys.tools(), current => updatedToolRegistryPayload(
          current, variables.toolId, tool => tool === context.optimisticTool ? context.previousTool! : tool,
        ));
      }
      setNotice({ tone: "error", text: isToolWriteOutcomeUncertain(error)
        ? lang === "zh" ? "工具启用状态尚未确认，正在刷新工具状态；请核对后再决定是否重试。" : "The tool state is unconfirmed. Refreshing; check its state before retrying."
        : error instanceof Error ? error.message : String(error) });
      refresh();
    },
    onSettled: (_tool, _error, _variables, context) => context?.release(),
  });

  const deleteMutation = useMutation({
    mutationFn: (toolId: string) =>
      deleteTool(toolId),
    onMutate: (toolId) => ({ release: beginToolWrite(toolId, "delete") }),
    // Keep the row until the server confirms deletion. A failed request then
    // has no structure or selection snapshot that could undo another tool.
    onSuccess: (payload, toolId) => {
      if (!payload.deleted || payload.toolId !== toolId) {
        setNotice({ tone: "error", text: lang === "zh" ? "工具删除结果尚未确认，请刷新核对后再决定是否重试。" : "Tool deletion is unconfirmed. Refresh and check before retrying." });
        refresh();
        return;
      }
      queryClient.setQueryData<ToolRegistryPayload | undefined>(
        queryKeys.tools(),
        (current) => removedToolRegistryPayload(current, toolId),
      );
      setActiveToolId(current => current === toolId ? null : current);
      setSelectedToolIds(current => {
        if (!current.has(toolId)) return current;
        const next = new Set(current); next.delete(toolId); return next;
      });
      setNotice({ tone: "success", text: payload.summary });
      refresh();
    },
    onError: (error) => {
      if (error instanceof ToolWriteInProgressError) return;
      setNotice({ tone: "error", text: isToolWriteOutcomeUncertain(error)
        ? lang === "zh" ? "工具删除结果尚未确认，正在刷新工具状态；请核对后再决定是否重试。" : "Tool deletion is unconfirmed. Refreshing; check its state before retrying."
        : error instanceof Error ? error.message : String(error) });
      refresh();
    },
    onSettled: (_payload, _error, _toolId, context) => context?.release(),
  });

  const validateToolPolicyMutation = useMutation({
    mutationFn: (payload: { agentId: string; draft: AgentToolPolicyDraft; basePolicy: ToolPolicy | undefined }) =>
      validateAgentToolPolicy(payload.agentId, {
        ...defaultToolPolicy(payload.basePolicy?.policyId || "default"),
        ...(payload.basePolicy ?? {}),
        allowedTools: sortedIds(payload.draft.allowedTools),
        preferredTools: sortedIds(payload.draft.preferredTools),
        blockedTools: sortedIds(payload.draft.blockedTools),
        readScopes: sortedIds(payload.draft.readScopes),
        writeScopes: sortedIds(payload.draft.writeScopes),
      }),
    onSuccess: (preview) => {
      setToolPolicyPreview(preview);
      setNotice({
        tone: preview.validation.valid ? "success" : "error",
        text: preview.validation.valid
          ? (lang === "zh" ? `预览完成：下一回合可见 ${preview.preview.visibleTools.length}，可执行 ${preview.preview.executableTools.length}` : `Preview ready: ${preview.preview.visibleTools.length} visible, ${preview.preview.executableTools.length} executable`)
          : preview.validation.errors.join("; "),
      });
    },
    onError: (error) => setNotice({ tone: "error", text: error instanceof Error ? error.message : String(error) }),
  });

  const updateToolPolicyMutation = useMutation({
    mutationFn: async (payload: { agent: AgentInstance; draft: AgentToolPolicyDraft; basePolicy: ToolPolicy | undefined; confirmed?: boolean; expectedPreviewFingerprint?: string }) => {
      const toolPolicy = {
        ...defaultToolPolicy(payload.basePolicy?.policyId || "default"),
        ...(payload.basePolicy ?? {}),
        allowedTools: sortedIds(payload.draft.allowedTools),
        preferredTools: sortedIds(payload.draft.preferredTools),
        blockedTools: sortedIds(payload.draft.blockedTools),
        readScopes: sortedIds(payload.draft.readScopes),
        writeScopes: sortedIds(payload.draft.writeScopes),
      };
      const preview = await validateAgentToolPolicy(payload.agent.agentId, toolPolicy);
      setToolPolicyPreview(preview);
      if (!preview.validation.valid) {
        throw new Error(preview.validation.errors.join("; "));
      }
      if (preview.confirmation.required && (!payload.confirmed || payload.expectedPreviewFingerprint !== preview.policyFingerprint)) {
        setToolPolicyConfirm({
          agent: payload.agent,
          draft: payload.draft,
          basePolicy: payload.basePolicy,
          preview,
        });
        return null;
      }
      return updateAgentToolPolicy(payload.agent.agentId, {
        toolPolicy,
        expectedAgentUpdatedAt: payload.agent.updatedAt,
        expectedPolicyFingerprint: preview.policyFingerprint,
        confirmed: preview.confirmation.required,
      });
    },
    onSuccess: (configuration, variables) => {
      if (!configuration) {
        return;
      }
      const agent = { ...variables.agent, ...configuration.agent, toolPolicy: configuration.currentPolicy } as AgentInstance;
      queryClient.setQueryData<AgentInstance[] | undefined>(
        queryKeys.agents(),
        (current) => current?.map((item) => item.agentId === agent.agentId ? { ...item, ...agent } : item),
      );
      void queryClient.invalidateQueries({ queryKey: queryKeys.agents() });
      void queryClient.invalidateQueries({ queryKey: queryKeys.tools() });
      if (activePolicyAgentRef.current?.agentId !== agent.agentId) {
        return;
      }
      setToolPolicyDraft(toolPolicyDraftFromAgent(agent));
      setToolPolicyPreview(configuration);
      setNotice({
        tone: "success",
        text: lang === "zh"
          ? `已保存 ${agent.displayName || agent.agentId} 的工具能力`
          : `Saved tool permissions for ${agent.displayName || agent.agentId}`,
      });
    },
    onError: (error) => {
      setNotice({ tone: "error", text: error instanceof Error ? error.message : String(error) });
    },
  });

  const testMutation = useMutation({
    mutationFn: (payload: { toolId: string; agentScopeId: string; agentId: string }) =>
      testTool(payload),
    onSuccess: (payload, variables) => {
      setTestResult({
        key: toolTestKey(variables.toolId, variables.agentScopeId, variables.agentId),
        result: payload,
      });
      setNotice({
        tone: payload.status === "succeeded" ? "success" : "neutral",
        text: payload.message,
      });
    },
    onError: (error, variables) => {
      setTestResult((current) => (current?.key === toolTestKey(variables.toolId, variables.agentScopeId, variables.agentId) ? null : current));
      setNotice({ tone: "error", text: error instanceof Error ? error.message : String(error) });
    },
  });

  const image2ModelMutation = useMutation({
    mutationFn: (modelRef: string) =>
      setToolImage2DefaultModel(modelRef),
    onSuccess: (payload) => {
      setNotice({
        tone: "success",
        text:
          lang === "zh"
            ? `已将 image2 工具模型切换为 ${image2ModelLabel(payload, lang)}`
            : `Updated image2 tool model to ${image2ModelLabel(payload, lang)}`,
      });
      void queryClient.invalidateQueries({ queryKey: queryKeys.toolImage2Models() });
    },
    onError: (error) => {
      setNotice({ tone: "error", text: error instanceof Error ? error.message : String(error) });
    },
  });

  const activeIsGenerated = activeTool?.source === "generated";
  const activeToolTestKey = toolTestKey(activeTool?.id, activeAgentScope.id, activePolicyAgent?.agentId);
  const visibleTestResult = testResult?.key === activeToolTestKey ? testResult.result : null;
  const activeToolEnablePending = pendingToolWrites.get(activeTool?.id ?? "") === "enable";
  const activeToolDeletePending = pendingToolWrites.get(activeTool?.id ?? "") === "delete";
  const activeToolTestPending = testMutation.isPending && toolTestKey(
    testMutation.variables?.toolId,
    testMutation.variables?.agentScopeId,
    testMutation.variables?.agentId,
  ) === activeToolTestKey;
  const activePolicyAgentPending = updateToolPolicyMutation.isPending && updateToolPolicyMutation.variables?.agent.agentId === activePolicyAgent?.agentId;
  const activeCanDelete = Boolean(activeTool?.deleteAllowed) && !activeToolDeletePending && !activeToolEnablePending;
  const activeCanToggle = Boolean(activeIsGenerated && activeTool?.validated && activeTool.status === "validated");
  const activeIsImage2Tool = activeTool?.name === IMAGE2_TOOL_NAME;
  const activeIsWebSearchTool = activeTool?.name === WEB_SEARCH_TOOL_NAME;
  const deepLinkNotice = useMemo(() => {
    if (requestedAgentId && !agentsQuery.isPending && !deepLinkTargetAgent) {
      return lang === "zh"
        ? `未找到深链指定的 Agent：${requestedAgentId}，已回退到可配置 Agent。`
        : `Deep-linked Agent was not found: ${requestedAgentId}. Fell back to an available Agent.`;
    }
    if (requestedToolKey && !toolsQuery.isPending && !deepLinkTargetTool) {
      return lang === "zh"
        ? `未找到深链指定的工具：${requestedToolKey}，已显示当前可见工具。`
        : `Deep-linked tool was not found: ${requestedToolKey}. Showing the current visible tool.`;
    }
    if (requestedBundleId && requestedBundleId !== "unbundled" && !toolsQuery.isPending && !deepLinkTargetBundle) {
      return lang === "zh"
        ? `未找到深链指定的工具包：${requestedBundleId}，已使用默认工具包。`
        : `Deep-linked tool package was not found: ${requestedBundleId}. Using the default package.`;
    }
    return "";
  }, [
    activeAgents,
    agentsQuery.isPending,
    deepLinkTargetAgent,
    deepLinkTargetBundle,
    deepLinkTargetTool,
    lang,
    requestedAgentId,
    requestedBundleId,
    requestedToolKey,
    toolsQuery.isPending,
  ]);
  const toolScopeOptions = (agentScopes.length ? agentScopes : [activeAgentScope]).map((scope) => ({
    id: scope.id,
    label: scopeLabel(scope, lang, t),
  }));
  const webSearchHealthQuery = useQuery({
    queryKey: queryKeys.toolWebSearchHealth(),
    queryFn: () => fetchWebSearchToolHealth(),
    enabled: activeIsWebSearchTool,
    refetchInterval: activeIsWebSearchTool ? resolvePollingInterval(pageVisible, 15_000) : false,
    refetchIntervalInBackground: false,
  });
  const webSearchHealth = webSearchHealthQuery.data;
  const image2ModelConfig = image2ModelsQuery.data;
  const workspaceStyle = useMemo(
    () =>
      ({
        ...toolsPaneVariablesStyle,
        ...(leftPanelCollapsed ? { [paneWidthCssVar("left")]: "0px" } : null),
      }) as CSSProperties,
    [leftPanelCollapsed, toolsPaneVariablesStyle],
  );
  const policyBundleEntries = useMemo(() => {
    const assignableNames = new Set(allEditablePolicyTools.map((tool) => tool.name));
    const entries = toolBundles.map((bundle) => ({
      id: bundle.bundleId, label: bundle.label, description: bundle.description,
      count: bundle.toolNames.filter((name) => assignableNames.has(name)).length,
    }));
    const unbundled = groupPolicyToolsByBundle(allEditablePolicyTools, toolBundles, toolPolicyDraft, lang).find((group) => group.bundleId === "unbundled");
    if (unbundled) entries.push({ id: unbundled.bundleId, label: unbundled.label, description: unbundled.description, count: unbundled.tools.length });
    return entries;
  }, [allEditablePolicyTools, lang, toolBundles, toolPolicyDraft]);
  const activePolicyBundleId = selectedBundleId || selectedBundle?.bundleId || policyBundleEntries[0]?.id || "";
  const activePolicyBundle = policyBundleEntries.find((entry) => entry.id === activePolicyBundleId);
  const visiblePolicyGroups = useMemo(() => {
    if (toolPolicySearchText.trim()) return editablePolicyGroups;
    // Package browsing includes all members of this package, including tools shared with another package.
    const groups = groupPolicyToolsByBundle(allEditablePolicyTools, selectedBundle ? [selectedBundle] : toolBundles, toolPolicyDraft, lang);
    return groups.filter((group) => group.bundleId === activePolicyBundleId);
  }, [activePolicyBundleId, allEditablePolicyTools, editablePolicyGroups, lang, selectedBundle, toolBundles, toolPolicyDraft, toolPolicySearchText]);

  function navigateWorkspace(view: ToolsWorkspaceView) {
    setSearchParams((current) => toolsWorkspaceParams(current, { view }), { replace: true });
  }
  function selectPolicyBundle(bundleId: string) {
    setSelectedBundleId(bundleId);
    setToolPolicySearchText("");
    setSearchParams((current) => toolsWorkspaceParams(current, { view: "policy", bundle: bundleId }), { replace: true });
  }
  function selectActiveTool(tool: ToolRegistryItem) {
    setActiveToolId(tool.id);
    setSearchParams((current) => toolsWorkspaceParams(current, { view: "library", tool: tool.id }), { replace: true });
  }

  const resizeLeftPanelLabel = lang === "zh" ? "调整工具列表宽度" : "Resize tool list";

  function handleLeftPanelResizeStart(event: PointerEvent<any>) {
    if (leftPanelCollapsed) {
      return;
    }
    startToolsPaneResize("left", event as PointerEvent<HTMLDivElement>, { direction: 1 });
  }

  function handleLeftPanelResizeKeyDown(event: KeyboardEvent<any>) {
    if (leftPanelCollapsed) {
      return;
    }
    onToolsPaneResizeKeyDown("left", event as KeyboardEvent<HTMLDivElement>, { direction: 1 });
  }

  function updateToolPolicyMode(toolName: string, mode: Exclude<ToolPolicyDraftMode, "excluded">) {
    setToolPolicyDraft((current) => {
      const allowed = new Set(current.allowedTools);
      const preferred = new Set(current.preferredTools);
      const blocked = new Set(current.blockedTools);
      if (mode === "allowed") {
        allowed.add(toolName);
        blocked.delete(toolName);
      } else if (mode === "blocked") {
        allowed.delete(toolName);
        preferred.delete(toolName);
        blocked.add(toolName);
      } else {
        allowed.delete(toolName);
        preferred.delete(toolName);
        blocked.delete(toolName);
      }
      return normalizeToolPolicyDraftForAgent({
        ...current,
        allowedTools: sortedIds(Array.from(allowed)),
        preferredTools: sortedIds(Array.from(preferred).filter((tool) => allowed.has(tool))),
        blockedTools: sortedIds(Array.from(blocked)),
      }, activePolicyAgent);
    });
  }

  function toggleToolPolicyScope(field: "readScopes" | "writeScopes", scope: string, selected: boolean) {
    setToolPolicyDraft((current) => {
      const scopes = new Set(current[field]);
      if (selected) {
        scopes.add(scope);
      } else {
        scopes.delete(scope);
      }
      return normalizeToolPolicyDraftForAgent({
        ...current,
        [field]: sortedIds(Array.from(scopes)),
      }, activePolicyAgent);
    });
  }

  function applyToolBundle(bundle: ToolBundle, mode: "merge" | "replace") {
    setToolPolicyDraft(current => applyBundleToPolicyDraft(current, bundle, mode));
  }

  function saveToolPolicy() {
    if (!activePolicyAgent || !toolPolicyDirty || activePolicyAgentPending) {
      return;
    }
    const saveDraft = normalizeToolPolicyDraftForAgent(toolPolicyDraft, activePolicyAgent);
    updateToolPolicyMutation.mutate({
      agent: activePolicyAgent,
      draft: saveDraft,
      basePolicy: activePolicyAgent.toolPolicy,
    });
  }

  function previewToolPolicy() {
    if (!activePolicyAgent) {
      return;
    }
    validateToolPolicyMutation.mutate({
      agentId: activePolicyAgent.agentId,
      draft: normalizeToolPolicyDraftForAgent(toolPolicyDraft, activePolicyAgent),
      basePolicy: activePolicyAgent.toolPolicy,
    });
  }

  function toggleBulkTool(toolId: string, selected: boolean, extendRange = false) {
    setSelectedToolIds((current) => {
      const next = new Set(current);
      if (extendRange && bulkSelectionAnchorToolId) {
        const ids = visibleTools.map((tool) => tool.id);
        const anchorIndex = ids.indexOf(bulkSelectionAnchorToolId);
        const targetIndex = ids.indexOf(toolId);
        if (anchorIndex >= 0 && targetIndex >= 0) {
          const [start, end] = anchorIndex < targetIndex ? [anchorIndex, targetIndex] : [targetIndex, anchorIndex];
          for (const id of ids.slice(start, end + 1)) {
            next.add(id);
          }
          return next;
        }
      }
      if (selected) {
        next.add(toolId);
      } else {
        next.delete(toolId);
      }
      return next;
    });
    setBulkSelectionAnchorToolId(toolId);
  }

  function handleToolRowClick(tool: ToolRegistryItem, event: ToolRowClickEvent) {
    if (event.ctrlKey || event.metaKey || event.shiftKey) {
      event.preventDefault();
      toggleBulkTool(tool.id, event.shiftKey ? true : !selectedToolIds.has(tool.id), event.shiftKey);
      return;
    }
    selectActiveTool(tool);
  }

  function selectVisibleBulkTools() {
    setSelectedToolIds(new Set(visibleTools.map((tool) => tool.id)));
  }

  function clearBulkTools() {
    setSelectedToolIds(new Set());
  }

  async function bulkSetToolsEnabled(enabled: boolean) {
    if (bulkToolPending) {
      return;
    }
    if (!selectedTools.length) {
      setNotice({ tone: "error", text: bulkCopy.noSelection });
      return;
    }
    setBulkToolPending(true);
    const skippedLocal = selectedTools.filter((tool) => !canBulkToggleTool(tool));
    try {
      const payload = await bulkSetGeneratedToolsEnabled({
        toolIds: selectedTools.filter(canBulkToggleTool).map((tool) => tool.id),
        enabled,
      });
      const notes = [
        ...skippedLocal.map((tool) => `${tool.name}: ${bulkCopy.skippedToggle}`),
        ...payload.results
          .filter((item) => item.status === "failed" || item.status === "skipped")
          .map((item) => `${item.toolId}: ${item.reason || item.status}`),
      ];
      setNotice({
        tone: payload.failedCount > 0 ? "error" : "success",
        text: toolsBulkActionSummary(
          enabled ? bulkCopy.enableResult : bulkCopy.disableResult,
          payload.successCount,
          payload.skippedCount + skippedLocal.length,
          payload.failedCount,
          notes,
          lang,
        ),
      });
      clearBulkTools();
      refresh();
    } catch (error) {
      setNotice({ tone: "error", text: error instanceof Error ? error.message : String(error) });
    } finally {
      setBulkToolPending(false);
    }
  }

  async function bulkDeleteTools() {
    if (bulkToolPending) {
      return;
    }
    if (!selectedTools.length) {
      setNotice({ tone: "error", text: bulkCopy.noSelection });
      return;
    }
    // Confirm UI lives in VConfirmDialog via toolConfirm.
    setBulkToolPending(true);
    let deletedActiveTool = false;
    const skippedLocal = selectedTools.filter((tool) => !tool.deleteAllowed);
    try {
      const payload = await bulkDeleteToolRegistry(
        selectedTools.filter((tool) => tool.deleteAllowed).map((tool) => tool.id),
      );
      deletedActiveTool = payload.results.some((item) => item.status === "deleted" && item.toolId === activeToolId);
      if (deletedActiveTool) {
        setActiveToolId(null);
      }
      const notes = [
        ...skippedLocal.map((tool) => `${tool.name}: ${bulkCopy.skippedDelete}`),
        ...payload.results
          .filter((item) => item.status === "failed" || item.status === "skipped")
          .map((item) => `${item.toolId}: ${item.reason || item.status}`),
      ];
      setNotice({
        tone: payload.failedCount > 0 ? "error" : "success",
        text: toolsBulkActionSummary(
          bulkCopy.deleteResult,
          payload.successCount,
          payload.skippedCount + skippedLocal.length,
          payload.failedCount,
          notes,
          lang,
        ),
      });
      clearBulkTools();
      refresh();
    } catch (error) {
      setNotice({ tone: "error", text: error instanceof Error ? error.message : String(error) });
    } finally {
      setBulkToolPending(false);
    }
  }

  const collapseToolListAction = (
    <VIconButton
      variant="ghost"
      className="max-[760px]:!hidden"
      label={lang === "zh" ? "收起工具列表" : "Collapse tool list"}
      icon={<PanelLeftClose size={16} aria-hidden="true" />}
      onPress={() => setLeftPanelCollapsed((current) => !current)}
    />
  );

  if (!dictionaryReady) {
    return <RouteLoadingShell layout="tools" label={lang === "zh" ? "正在打开工具工作台" : "Opening tools workspace"} />;
  }

  return (
    <VDenseOpsPage
      chrome="workspace"
      className={styles.route}
      headerClassName={styles.header}
      data-vui-domain-recipe="tools-workbench"
      ariaLabel={t("toolsPageSubtitle")}
      eyebrow={t("navTools")}
      title={t("toolsPageTitle")}
      meta={t("toolsPageSubtitle")}
      toolbarSlot={(
        <AgentManagementModuleBar
          active="tools"
          actions={(
            <>
              {returnToPath ? (
                <VTooltip content={returnToLabel} width="compact">
                  <VRouteLinkButton
                    className={styles.returnButton}
                    icon={<ArrowLeft size={15} />}
                    to={returnToPath}
                  >
                    {returnToLabel}
                  </VRouteLinkButton>
                </VTooltip>
              ) : null}
              <VIconButton
                type="button"
                variant="secondary"
                className={styles.refreshButton}
                label={t("gitRefresh")}
                icon={<RefreshCw size={16} />}
                onPress={refresh}
              />
            </>
          )}
        />
      )}
    >


      <div
        ref={(element) => {
          toolsLayoutRef.current = element;
          registerToolsContainer(element);
        }}
        className={styles.workspace}
        style={workspaceStyle}
        data-vui-recipe="tools-workbench"
        data-vui-layout-id={TOOLS_LAYOUT_ID}
      >
        <aside className={leftPanelCollapsed ? `${styles.listPanel} ${styles.paneCollapsed}` : styles.listPanel} aria-hidden={leftPanelCollapsed}>
          {workspaceView === "library" ? <>
          <div className={styles.panelHeader}>
            <div>
                                              <h2>{lang === "zh" ? "工具库" : "Tool library"}</h2>
            </div>
            <div className={`${styles.libraryHeaderActions} ml-auto shrink-0 justify-end`}><span className={styles.countPill}>{visibleTools.length}</span>
              <VIconButton variant="ghost" label={lang === "zh" ? (bulkSelectionMode ? "退出批量选择" : "批量选择") : (bulkSelectionMode ? "Exit bulk selection" : "Bulk select")}
                icon={<ListChecks size={16}/>} onPress={() => { setBulkSelectionMode((current) => !current); clearBulkTools(); }} />
              {collapseToolListAction}
            </div>
          </div>
          <label className={styles.searchBox}>
            <Search size={15} />
            <VNativeInput
              value={searchText}
              placeholder={t("toolsSearchPlaceholder")}
              onChange={(event) => setSearchText(event.target.value)}
              aria-label={t("toolsSearchPlaceholder")}
            />
          </label>
          <div className={styles.filterRow}>
            <VStringSelect ariaLabel={lang === "zh" ? "工具筛选" : "Tool filter"} value={activeFilter}
              onValueChange={(value) => setActiveFilter(value as ToolFilter)}
              options={FILTERS.map((filter) => ({ value: filter, label: `${filterLabel(filter, lang)} ${filterCounts[filter]}` }))} />
          </div>
          {bulkSelectionMode || selectedTools.length ? <div className={styles.bulkSelectionHeader}>
            <span>{bulkCopy.selected} {selectedTools.length}</span>
            <VButton
              type="button"
              variant="secondary"
              className={styles.secondaryButton}
              isDisabled={!visibleTools.length || bulkToolPending}
              tooltip={allVisibleToolsSelected ? bulkCopy.clear : bulkCopy.selectVisible}
              disabledReason={!visibleTools.length ? t("toolsNoMatches") : bulkCopy.working}
              onPress={allVisibleToolsSelected ? clearBulkTools : selectVisibleBulkTools}
              icon={allVisibleToolsSelected ? <Square size={14} /> : <CheckSquare size={14} />}
            >
              <span>{allVisibleToolsSelected ? bulkCopy.clear : bulkCopy.selectVisible}</span>
            </VButton>
          </div> : null}
          <ToolRegistryVirtualList
            rows={toolRegistryRows}
            selectedToolId={activeTool?.id}
            className={styles.toolList}
            ariaLabel={lang === "zh" ? "工具注册表" : "Tool registry"}
            onActivateTool={selectActiveTool}
            renderRow={(row) => {
              if (row.kind === "group") {
                const group = row.group;
                return (
                  <VPanelHeader
                    className={`${styles.toolBundleHeader} !pb-0`}
                    headingLevel={null}
                    title={(
                      <span className={styles.toolBundleTitle}>
                        {group.label}
                        <VContextualHint content={group.description || group.label} label={`${group.label}说明`} width="wide" />
                      </span>
                    )}
                    eyebrow={`${group.tools.length} ${lang === "zh" ? "个工具" : "tools"}`}
                    actions={(
                      <small>
                        {lang === "zh" ? "高风险" : "High risk"} {group.highRiskToolCount} · {lang === "zh" ? "显式授权" : "Explicit"} {group.explicitAllowToolCount}
                      </small>
                    )}
                  />
                );
              }

              const { tool } = row;
              const isActive = tool.id === activeTool?.id;
              const bulkSelected = selectedToolIds.has(tool.id);
              return (
                <div className={`${styles.selectableToolRow} ${bulkSelectionMode || selectedTools.length ? styles.toolRowSelecting : ""}`}>
                  {bulkSelectionMode || selectedTools.length ? <VTooltip content={`${bulkCopy.selected}: ${tool.name}`} width="compact">
                    <label className={styles.rowSelect}>
                      <VNativeInput
                        type="checkbox"
                        checked={bulkSelected}
                        aria-label={`${bulkCopy.selected}: ${tool.name}`}
                        onChange={(event) => toggleBulkTool(
                          tool.id,
                          event.target.checked,
                          Boolean((event.nativeEvent as globalThis.MouseEvent).shiftKey),
                        )}
                      />
                      {bulkSelected ? <CheckSquare size={15} /> : <Square size={15} />}
                    </label>
                  </VTooltip> : null}
                  <VButton
                    type="button"
                    variant="ghost"
                    contentLayout="plain"
                    className={`${styles.toolButton} ${isActive ? styles.toolButtonActive : ""}`}
                    tooltip={tool.description || t("toolsNoDescription")}
                    aria-pressed={isActive}
                    aria-posinset={row.position}
                    aria-setsize={row.total}
                    onClick={(event) => handleToolRowClick(tool, event)}
                  >
                    <Wrench size={15} strokeWidth={1.5} className={styles.registryToolIcon}/>
                    <span className={styles.toolCopy}>
                      <strong>{tool.name}</strong>
                      <span>
                        {toolStatusLabel(tool, lang)} · {toolCategoryLabel(tool.category, tool.categoryLabel, lang)} · {toolTierLabel(tool.permissionTier, lang)}
                      </span>
                    </span>
                  </VButton>
                </div>
              );
            }}
            footer={(
              <>
                {toolsQuery.isError && !toolsQuery.data ? (
                  <VStateSurface
                    tone="error"
                    title={t("loadFailed")}
                    actions={(
                      <VButton type="button" variant="secondary" onPress={() => void toolsQuery.refetch()}>
                        {lang === "zh" ? "重试" : "Retry"}
                      </VButton>
                    )}
                  >
                    {toolsQuery.error instanceof Error ? toolsQuery.error.message : String(toolsQuery.error)}
                  </VStateSurface>
                ) : null}
                {!toolsQuery.isError && !visibleTools.length ? <VStateSurface tone="empty" title={t("toolsNoMatches")} /> : null}
              </>
            )}
          />

          {selectedTools.length ? (
          <section className={styles.bulkActionBar} aria-label={bulkCopy.selected}>
            <div className={styles.bulkSummary}>
              <CheckSquare size={15} />
              <strong>{bulkCopy.selected}</strong>
              <span>{selectedTools.length} / {visibleTools.length}</span>
            </div>
            <VButton type="button" variant="primary" className={styles.primaryButton} isDisabled={!selectedTools.length || bulkToolPending} disabledReason={!selectedTools.length ? bulkCopy.selectVisible : bulkCopy.working} onPress={() => bulkSetToolsEnabled(true)} icon={<Power size={14} />}>
              <span>{bulkToolPending ? bulkCopy.working : bulkCopy.enable}</span>
            </VButton>
            <VButton type="button" variant="secondary" className={styles.secondaryButton} isDisabled={!selectedTools.length || bulkToolPending} disabledReason={!selectedTools.length ? bulkCopy.selectVisible : bulkCopy.working} onPress={() => bulkSetToolsEnabled(false)} icon={<CircleSlash size={14} />}>
              <span>{bulkToolPending ? bulkCopy.working : bulkCopy.disable}</span>
            </VButton>
            <VButton type="button" variant="secondary" className={styles.secondaryButton} isDisabled={!selectedTools.length || bulkToolPending} disabledReason={!selectedTools.length ? bulkCopy.selectVisible : bulkCopy.working} onPress={() => setToolConfirm({ kind: "bulk-delete" })} icon={<Trash2 size={14} />}>
              <span>{bulkToolPending ? bulkCopy.working : bulkCopy.delete}</span>
            </VButton>
          </section>
          ) : null}
          </> : <>
          <div className={styles.panelHeader}><h2>{lang === "zh" ? "工具包" : "Tool packages"}</h2>{collapseToolListAction}</div>
          <div className={styles.policyBundleList} aria-label={lang === "zh" ? "工具包列表" : "Tool packages"}>
            {policyBundleEntries.map((entry) => <VNativeButton key={entry.id} className={`${styles.policyBundleButton} ${entry.id === activePolicyBundleId ? styles.policyBundleButtonActive : ""}`}
              aria-pressed={entry.id === activePolicyBundleId} title={entry.description} onClick={() => selectPolicyBundle(entry.id)}>
              <Box size={16} strokeWidth={1.5}/><span>{entry.label}</span><small>{entry.count}</small>
            </VNativeButton>)}
          </div>
          <p className={styles.policyRailHint}>{lang === "zh" ? "选择工具包，调整当前 Agent 的权限。" : "Choose a package to edit this Agent's permissions."}</p>
          </>}
        </aside>

        <PaneCollapseHandle
          side="left"
          togglePlacement="header"
          collapsed={leftPanelCollapsed}
          separatorLabel={resizeLeftPanelLabel}
          collapseLabel={lang === "zh" ? "收起工具列表" : "Collapse tool list"}
          expandLabel={lang === "zh" ? "展开工具列表" : "Expand tool list"}
          className={styles.resizeHandle}
          active={toolsDraggingPaneId === "left"}
          valueNow={leftPanelWidth}
          valueMin={TOOLS_LEFT_PANE.minWidth}
          valueMax={TOOLS_LEFT_PANE.maxWidth}
          onToggle={() => setLeftPanelCollapsed((current) => !current)}
          onPointerDown={handleLeftPanelResizeStart}
          onKeyDown={handleLeftPanelResizeKeyDown}
        />

        <VSurface as="main" className={styles.detailPane} padding="none">
        <div className={styles.detailPaneBody}>
          <div className={styles.workspaceToolbar}>
            <VTabs aria-label={lang === "zh" ? "工具管理视图" : "Tool management views"} value={workspaceView} onValueChange={(value) => navigateWorkspace(value as ToolsWorkspaceView)}
              items={[{ id: "library", label: lang === "zh" ? "工具库" : "Tool library" }, { id: "policy", label: lang === "zh" ? "Agent 工具配置" : "Agent tool configuration" }]}
              listClassName={styles.workspaceTabsList} triggerClassName={styles.workspaceTabsTrigger}/>
            <span className={styles.workspaceState} data-tools-role="workspace-state">{workspaceView === "policy" ? (toolPolicyDirty ? (lang === "zh" ? "未保存" : "Unsaved") : (lang === "zh" ? "已同步" : "Synced")) : (lang === "zh" ? "注册表" : "Registry")}</span>
          </div>
          <div className={styles.mobileSelection}><VStringSelect ariaLabel={workspaceView === "library" ? (lang === "zh" ? "当前工具" : "Current tool") : (lang === "zh" ? "当前工具包" : "Current package")}
            value={workspaceView === "library" ? activeTool?.id || "" : activePolicyBundleId}
            options={workspaceView === "library" ? visibleTools.map((tool) => ({ value: tool.id, label: tool.name })) : policyBundleEntries.map((entry) => ({ value: entry.id, label: entry.label }))}
            onValueChange={(value) => { if (workspaceView === "policy") selectPolicyBundle(value); else { const tool = tools.find((item) => item.id === value); if (tool) selectActiveTool(tool); } }}/></div>
          {workspaceView === "library" ? <details className={styles.mobileLibraryControls}>
            <summary>{lang === "zh" ? "搜索与批量操作" : "Search and bulk actions"}</summary>
            <label className={styles.searchBox}><Search size={15}/><VNativeInput aria-label={t("toolsSearchPlaceholder")} placeholder={t("toolsSearchPlaceholder")} value={searchText} onChange={(event) => setSearchText(event.target.value)}/></label>
            <VStringSelect ariaLabel={lang === "zh" ? "工具筛选" : "Tool filter"} value={activeFilter} onValueChange={(value) => setActiveFilter(value as ToolFilter)} options={FILTERS.map((filter) => ({ value: filter, label: `${filterLabel(filter, lang)} ${filterCounts[filter]}` }))}/>
            <label className={styles.mobileToolToggle}><VNativeInput type="checkbox" aria-label={lang === "zh" ? "选择当前工具" : "Select current tool"} checked={Boolean(activeTool && selectedToolIds.has(activeTool.id))} disabled={!activeTool || bulkToolPending} onChange={(event) => activeTool && toggleBulkTool(activeTool.id, event.target.checked)}/>{lang === "zh" ? "选择当前工具" : "Select current tool"}</label>
            <div className={styles.detailActions}><span>{bulkCopy.selected} {selectedTools.length}</span><VButton variant="ghost" onPress={allVisibleToolsSelected ? clearBulkTools : selectVisibleBulkTools}>{allVisibleToolsSelected ? bulkCopy.clear : bulkCopy.selectVisible}</VButton></div>
            {selectedTools.length ? <div className={styles.detailActions}><VButton isDisabled={bulkToolPending} onPress={() => bulkSetToolsEnabled(true)}>{bulkCopy.enable}</VButton><VButton isDisabled={bulkToolPending} onPress={() => bulkSetToolsEnabled(false)}>{bulkCopy.disable}</VButton><VButton isDisabled={bulkToolPending} onPress={() => setToolConfirm({ kind: "bulk-delete" })}>{bulkCopy.delete}</VButton></div> : null}
          </details> : null}
      <ToolsRouteAgentScopePanel
        copy={{
          blocked: t("toolsScopeBlocked"),
          callable: lang === "zh" ? "所选范围可调用" : "Callable in selected scope",
          configure: lang === "zh" ? "配置" : "Configure",
          configureAgent: lang === "zh" ? "配置 Agent" : "Configure Agent",
          loading: t("loading"),
          scope: t("toolsAgentScope"),
          synced: lang === "zh" ? "已同步" : "Synced",
          unsaved: lang === "zh" ? "未保存" : "Unsaved",
          visible: t("toolsScopeVisible"),
        }}
        activeAgents={activeAgents}
        activeAgent={activePolicyAgent}
        agentsLoading={agentsQuery.isPending || (needsPolicy && policyDetail.isPending)}
        agentsErrorText={needsPolicy && policyDetail.isError
          ? (lang === "zh" ? "无法读取当前工具权限，请刷新后重试。" : "Could not load tool permissions. Refresh to retry.")
          : agentsQuery.isError
          ? agentsQuery.error instanceof Error
            ? agentsQuery.error.message
            : String(agentsQuery.error)
          : ""}
        activeAgentScopeId={activeAgentScopeId}
        scopeOptions={toolScopeOptions}
        scopeCounts={activeAgentScope.counts}
        dirty={toolPolicyDirty}
        deepLinkNotice={deepLinkNotice}
        onAgentChange={(agentId) => { setActivePolicyAgentId(agentId); setSearchParams((current) => toolsWorkspaceParams(current, { agent: agentId }), { replace: true }); }}
        onScopeChange={(scopeId) => { setActiveAgentScopeId(scopeId); setSearchParams((current) => toolsWorkspaceParams(current, { scope: scopeId }), { replace: true }); }}
      />
              {notice.text ? (
                <p
                  className={
                    notice.tone === "error"
                      ? styles.noticeError
                      : notice.tone === "success"
                        ? styles.noticeSuccess
                        : styles.notice
                  }
                >
                  {notice.text}
                </p>
              ) : null}
        <div className={styles.detailPanel}>
          {workspaceView === "policy" ? (
          <section id="agent-tools-policy" className={styles.agentPermissionSummaryPanel} data-tools-view="policy">
            <div className={styles.policyScroll} data-tools-role="policy-scroll">
              <div className={styles.policyOverview} data-tools-role="policy-summary">
                <span>{lang === "zh" ? "允许" : "Allowed"} <strong>{toolPolicyDraft.allowedTools.length}</strong></span>
                <span>{lang === "zh" ? "优先" : "Preferred"} {toolPolicyDraft.preferredTools.length}</span>
                <span>{lang === "zh" ? "禁用" : "Blocked"} {toolPolicyDraft.blockedTools.length}</span>
                <small>{lang === "zh" ? "配置作用于后续回合" : "Applies to subsequent turns"}</small>
              </div>
              <div className={styles.panelHeader}><h2>{toolPolicySearchText.trim() ? (lang === "zh" ? "搜索结果" : "Search results") : activePolicyBundle?.label || (lang === "zh" ? "工具权限" : "Tool permissions")}</h2></div>
            {toolPolicyPreview ? (
              <VStateSurface
                tone="info"
                title={lang === "zh" ? "服务端生效预览" : "Server effective preview"}
              >
                {lang === "zh"
                  ? `可见 ${toolPolicyPreview.preview.visibleTools.length}，可执行 ${toolPolicyPreview.preview.executableTools.length}，不可用 ${toolPolicyPreview.preview.unavailableTools.length}，需审批 ${toolPolicyPreview.preview.approvalRequiredTools.length}；影响 ${toolPolicyPreview.impact.affectedAgentCount} 个 Agent。`
                  : `${toolPolicyPreview.preview.visibleTools.length} visible, ${toolPolicyPreview.preview.executableTools.length} executable, ${toolPolicyPreview.preview.unavailableTools.length} unavailable, ${toolPolicyPreview.preview.approvalRequiredTools.length} approval-required; affects ${toolPolicyPreview.impact.affectedAgentCount} Agents.`}
                {toolPolicyPreview.preview.visibleTools.length > toolPolicyPreview.preview.executableTools.length && (
                  <div>{lang === "zh" ? "当前不可执行的工具 " : "Not executable "}
                    {toolPolicyPreview.preview.visibleTools.filter(name => !toolPolicyPreview.preview.executableTools.includes(name)).join(", ")}
                  </div>
                )}
              </VStateSurface>
            ) : null}
              <section className={styles.policyDraftPanel}>
              {toolBundles.length ? (
                <div
                  id="agent-tools-bundles"
                  className={`${styles.toolBundleApplyBar} ${requestedFocus === "bundle" ? styles.deepLinkFocus : ""}`}
                >

                  <VTooltip content={selectedBundle?.description || (lang === "zh" ? "先选择工具包。" : "Choose a package first.")} width="wide">
                    <span className={styles.toolBundleSummary} tabIndex={0}>
                      {selectedBundle ? toolBundleMeta(selectedBundle, lang) : "-"}
                    </span>
                  </VTooltip>
                  <div className={styles.toolBundleApplyActions}>
                    <VButton
                      type="button"
                      variant="secondary"
                      className={styles.secondaryButton}
                      isDisabled={!selectedBundle}
                      onPress={() => selectedBundle && applyToolBundle(selectedBundle, "merge")}
                    >
                      {lang === "zh" ? "追加" : "Add"}
                    </VButton>
                    <VButton
                      type="button"
                      variant="secondary"
                      className={styles.secondaryButton}
                      isDisabled={!selectedBundle}
                      onPress={() => selectedBundle && applyToolBundle(selectedBundle, "replace")}
                    >
                      {lang === "zh" ? "替换" : "Replace"}
                    </VButton>
                  </div>
                </div>
              ) : null}
              <label className={styles.searchBox}>
                <Search size={15} />
                <VNativeInput
                  value={toolPolicySearchText}
                  placeholder={lang === "zh" ? "搜索可分配工具" : "Search assignable tools"}
                  onChange={(event) => setToolPolicySearchText(event.target.value)}
                />
              </label>
              {visiblePolicyGroups.length ? (
                <div className={styles.toolPermissionList}>
                  {visiblePolicyGroups.map((group) => (
                    <ToolPermissionGroupDisclosure
                      key={group.bundleId}
                      className={styles.toolPermissionGroup}
                      summaryClassName={toolPolicySearchText.trim() ? styles.permissionSummary : styles.singlePermissionSummary}
                      listClassName={styles.toolPermissionGroupList}
                      forceOpen={true}
                      summary={(
                        <>
                          <span>{group.label}</span>
                          <small>{group.tools.length} · {lang === "zh" ? "允许" : "Allowed"} {group.allowedCount} · {lang === "zh" ? "禁用" : "Blocked"} {group.blockedCount} · {lang === "zh" ? "高风险" : "High risk"} {group.highRiskCount}</small>
                        </>
                      )}
                      renderChildren={() => group.tools.map((tool) => {
                          const mode = policyDraftMode(toolPolicyDraft, tool.name);
                          const tags = [...(tool.capabilityTags ?? []), ...(tool.riskTags ?? [])].slice(0, 4);
                          return (
                            <div key={`${tool.source}:${tool.id}`} className={styles.toolPermissionRow}>
                              <span>
                                <strong>{tool.name}</strong>
                                <span className={styles.toolPermissionMeta}>
                                  <VTooltip content={tool.description || tool.source} width="wide">
                                    <small tabIndex={0}>{displaySource(tool.source, lang)}</small>
                                  </VTooltip>
                                  <span aria-hidden="true">·</span>
                                  <em>{toolTierLabel(tool.permissionTier, lang)}</em>
                                  <span aria-hidden="true">·</span>
                                  <small>{toolCategoryLabel(tool.category, tool.categoryLabel, lang)}</small>
                                  {tags.length ? <VContextualHint label={`${tool.name} ${lang === "zh" ? "工具标签" : "Tool tags"}`} content={tags.join(" / ")} width="wide" /> : null}
                                </span>
                              </span>
                              {(() => {
                                const tabsValue = mode === "allowed" || mode === "blocked" ? mode : "inherited";
                                return (
                                  <div
                                    className={styles.policyTabsHost}
                                    data-policy-mode={tabsValue}
                                  >
                                    <VTabs
                                      density="compact"
                                      className={styles.policyTabs}
                                      listClassName={styles.policyTabsList}
                                      triggerClassName={styles.policyTabsTrigger}
                                      aria-label={tool.name}
                                      value={tabsValue}
                                      onValueChange={(value) => {
                                        if (value === "inherited" || value === "allowed" || value === "blocked") {
                                          updateToolPolicyMode(tool.name, value);
                                        }
                                      }}
                                      items={[
                                        {
                                          id: "inherited",
                                          label: policyDraftModeLabel(mode === "excluded" ? "excluded" : "inherited", lang),
                                        },
                                        {
                                          id: "allowed",
                                          label: policyDraftModeLabel("allowed", lang),
                                        },
                                        {
                                          id: "blocked",
                                          label: policyDraftModeLabel("blocked", lang),
                                        },
                                      ]}
                                    />
                                  </div>
                                );
                              })()}
                            </div>
                          );
                        })}
                    />
                  ))}
                </div>
              ) : (
                <VStateSurface
                  tone="empty"
                  title={lang === "zh" ? "当前没有可分配工具" : "No assignable tools"}
                />
              )}
                {activePolicyAgent ? <PolicyWebDiagnostics key={activePolicyAgent.agentId} agentId={activePolicyAgent.agentId} lang={lang} /> : null}
                <details className={styles.schemaDisclosure}><summary>{lang === "zh" ? "权限摘要与工作空间写入" : "Permission summary and workspace write"}</summary>
            <div className={styles.permissionSummaryGrid}>
              <div className={styles.permissionSummaryCards}>
                <span>{lang === "zh" ? "允许" : "Allowed"} <strong>{toolPolicyDraft.allowedTools.length}</strong></span>
                <span>{lang === "zh" ? "优先" : "Preferred"} <strong>{toolPolicyDraft.preferredTools.length}</strong></span>
                <span>{lang === "zh" ? "禁用" : "Blocked"} <strong>{toolPolicyDraft.blockedTools.length}</strong></span>
                <span>{lang === "zh" ? "未允许" : "Not allowed"} <strong>{capabilityPreview.inherited}</strong></span>
                <span>{lang === "zh" ? "高风险允许" : "High-risk allowed"} <strong>{capabilityPreview.highRiskAllowed}</strong></span>
              </div>
            </div>
              <div className={styles.policyDraftSummary}>
                <strong>{lang === "zh" ? `Agent 工具权限 · ${activePolicyAgentLabel}` : `Agent tool permissions · ${activePolicyAgentLabel}`}<VContextualHint className="ml-1" label={lang === "zh" ? "工具权限统计说明" : "Tool permission count details"} width="wide" content={lang === "zh"
                  ? "顶部统计所选 Agent 范围内的可调用工具（不是全局注册总数）；当前 Agent 的明确允许项与工具测试批准分别判断。"
                  : "The counts above describe callable tools in the selected Agent scope, not the global registry. This Agent's explicit grants and tool-test approval are separate checks."} /></strong>
                <span>{lang === "zh" ? "明确允许" : "Explicitly allowed"}: {capabilityPreview.effectiveAllowed}</span>
                <span>{lang === "zh" ? "需显式授权" : "Explicit grants"}: {capabilityPreview.explicitAllowed}</span>
                <span>{lang === "zh" ? "写入边界" : "Write boundary"}: {capabilityPreview.writeBoundaryLabel}</span>
              </div>
              <div className={styles.workspaceScopePanel}>
                <span>{lang === "zh" ? "工作空间写入" : "Workspace write"}</span>
                <label>
                  <VNativeInput type="checkbox" checked={toolPolicyDraft.writeScopes.includes("private")}
                    onChange={event => toggleToolPolicyScope("writeScopes", "private", event.target.checked)} />
                  {lang === "zh" ? "私人工作区" : "Private workspace"}
                </label>
                <label>
                  <VNativeInput
                    type="checkbox"
                    checked={toolPolicyDraft.writeScopes.includes("shared")}
                    onChange={(event) => toggleToolPolicyScope("writeScopes", "shared", event.target.checked)}
                  />
                  {lang === "zh" ? "共享资料区" : "Shared workspace"}
                </label>
              </div>
                </details>
              </section>
            </div>
            <footer className={styles.policyFooter}><span>{toolPolicyDirty ? (lang === "zh" ? "草稿有变更" : "Unsaved draft") : (lang === "zh" ? "配置已同步" : "Synced")}</span>
              <div className={styles.detailActions}>
                <VButton
                  type="button"
                  variant="secondary"
                  className={styles.secondaryButton}
                  isDisabled={!toolPolicyDirty || activePolicyAgentPending}
                  onPress={() => setToolPolicyDraft(toolPolicyDraftFromAgent(activePolicyAgent))}
                >
                  {lang === "zh" ? "重置草稿" : "Reset draft"}
                </VButton>
                <VButton
                  type="button"
                  variant="secondary"
                  className={styles.secondaryButton}
                  isDisabled={!activePolicyAgent || validateToolPolicyMutation.isPending}
                  onPress={previewToolPolicy}
                >
                  {validateToolPolicyMutation.isPending ? (lang === "zh" ? "验证中..." : "Validating...") : (lang === "zh" ? "验证并预览" : "Validate & preview")}
                </VButton>
                <VButton
                  type="button"
                  variant="primary"
                  className={styles.primaryButton}
                  isDisabled={!activePolicyAgent || !toolPolicyDirty || activePolicyAgentPending}
                  onPress={saveToolPolicy}
                >
                  {activePolicyAgentPending ? (lang === "zh" ? "保存中..." : "Saving...") : (lang === "zh" ? "保存工具配置" : "Save tool config")}
                </VButton>
              </div>
            </footer>
          </section>
          ) : activeTool ? (
            <aside
              id="agent-tools-detail"
              className={`${styles.toolDetailPanel} ${requestedFocus === "detail" || requestedFocus === "test" ? styles.deepLinkFocus : ""}`}
            >
              <section className={styles.detailHeader}>
                <div>
                  <p className={styles.panelEyebrow}>
                    {displaySource(activeTool.source, lang)} / {scopeLabel(activeAgentScope, lang, t)}
                  </p>
                  <h2>{activeTool.name}</h2>
                  {activeTool.description?.length > 180 ? (
                    <details key={activeTool.id} className={styles.longDescription}>
                      <summary>{lang === "zh" ? "查看完整工具说明" : "Full tool description"}</summary>
                      <p>{activeTool.description}</p>
                    </details>
                  ) : <p>{activeTool.description || t("toolsNoDescription")}</p>}
                </div>
                <VStatusChip tone={statusToneToVui(statusTone(activeTool))}>
                  {activeTool.status}
                </VStatusChip>
              </section>
              <div className={styles.metaGrid}>
                <section>
                  <span>{t("toolsScopeVisible")}</span>
                  <strong>{activeScopeState?.visible ? t("yes") : t("no")}</strong>
                </section>
                <section>
                  <span>{t("toolsScopeCallable")}</span>
                  <strong>{activeScopeState?.callable ? t("yes") : t("no")}</strong>
                </section>
                <section>
                  <span>{t("toolsLlmVisible")}</span>
                  <strong>{activeScopeState?.llmVisible ? t("yes") : t("no")}</strong>
                </section>
                <section>
                  <span>{t("toolsDeleteAllowed")}</span>
                  <strong>{activeTool.deleteAllowed ? t("yes") : t("no")}</strong>
                </section>
                <section className={styles.metaGridWide}>
                  <span>{lang === "zh" ? "所属工具包" : "Tool packages"}</span>
                  <strong>{activeToolBundleLabels.join(" / ")}</strong>
                </section>
              </div>
              {activeScopeState?.blockReason || activeTool.blockReason || activeTool.validationError ? (
                <p className={styles.notice}>
                  {activeScopeState?.blockReason || activeTool.blockReason || activeTool.validationError}
                </p>
              ) : null}
              <details className={styles.schemaDisclosure}><summary>{lang === "zh" ? "运行状态与测试边界" : "Runtime readiness and test boundary"}</summary>
              <section className={styles.readinessPanel}>
                {toolReadinessCards(activeTool, activeScopeState ?? scopeStateForTool(activeTool, activeAgentScope.id), activeAgentScope, t).map((card) => (
                  <div
                    key={card.key}
                    className={`${styles.readinessCard} ${styles[`readiness_${readinessTone(card.ready)}`]}`}
                  >
                    <span>{card.label}</span>
                    <strong>{card.value}</strong>
                  </div>
                ))}
              </section>
              <section className={styles.toolAgentFitPanel}>
                <div>
                  <p className={styles.panelEyebrow}>
                    {lang === "zh" ? "当前测试边界" : "Current test boundary"}
                    <VContextualHint
                      content={lang === "zh" ? "工具测试使用该 Agent 已保存的 ToolPolicy。" : "Tool tests use this Agent's saved ToolPolicy."}
                      label={lang === "zh" ? "测试边界说明" : "Test boundary details"}
                      className={styles.contextualHint}
                      width="wide"
                    />
                  </p>
                  <span>{activePolicy.policyId || activePolicyAgent?.toolPolicyId || "-"}</span>
                </div>
                <strong className={`${styles.policyStatePill} ${styles[`policy_${activePolicyMode}`]}`}>
                  {toolPolicyModeLabel(activePolicyMode, lang)}
                </strong>
              </section>
              </details>
              {activeIsImage2Tool ? (
                <section className={styles.image2ModelPanel}>
                  <div className={styles.panelHeader}>
                    <div>
                      <p className={styles.panelEyebrow}>{lang === "zh" ? "模型选择" : "Model selection"}</p>
                      <h3>
                        {lang === "zh" ? "image2 工具模型" : "image2 tool model"}
                        <VContextualHint
                          content={lang === "zh"
                            ? "这里只选择设置页模型库条目；生成请求仍使用配置的根 base_url，模型名会在调用前按远端 /v1/models 发现结果解析。"
                            : "This selects a Settings model entry. Generation still uses the configured root base_url, while the request model is resolved from remote /v1/models when needed."}
                          label={lang === "zh" ? "模型解析说明" : "Model resolution details"}
                          className={styles.contextualHint}
                          width="wide"
                        />
                      </h3>
                    </div>
                    <span className={styles.countPill}>
                      {image2ModelConfig?.models.length ?? 0}
                    </span>
                  </div>
                  <div className={styles.image2ModelControls}>
                    <label className={styles.image2ModelSelect}>
                      <span>{lang === "zh" ? "使用模型" : "Model"}</span>
                      <VStringSelect
                        ariaLabel={lang === "zh" ? "默认模型" : "Default model"}
                        value={image2ModelConfig?.defaultModelRef ?? ""}
                        isDisabled={image2ModelsQuery.isPending || image2ModelMutation.isPending}
                        onValueChange={(value) => image2ModelMutation.mutate(value)}
                        options={[
                          {
                            value: "",
                            label: lang === "zh" ? "未设置（环境变量/内置回退）" : "Not set (env/built-in fallback)",
                          },
                          ...(image2ModelConfig?.models ?? []).map((model) => ({
                            value: model.modelRef,
                            label: model.label || model.modelRef,
                          })),
                        ]}
                      />
                    </label>
                    <div className={styles.image2ModelSummary}>
                      <strong>{image2ModelLabel(image2ModelConfig, lang)}</strong>
                      <span>{image2ModelConfig?.selectedModel.resolvedModel || image2ModelConfig?.fallbackModel.resolvedModel || "-"}</span>
                    </div>
                  </div>
                  <details className={styles.schemaDisclosure}>
                    <summary>{lang === "zh" ? "模型连接详情" : "Connection details"}</summary>
                    <div className={styles.policyMeta}>
                      <span>
                        provider: <strong>{image2ModelConfig?.selectedModel.providerKind || "-"}</strong>
                      </span>
                      <span>
                        modelRef: <strong>{image2ModelConfig?.defaultModelRef || "-"}</strong>
                      </span>
                      <span>
                        apiKeyEnv: <strong>{image2ModelConfig?.selectedModel.apiKeyEnv || "-"}</strong>
                      </span>
                      <span>
                        {lang === "zh" ? "密钥状态" : "key"}:{" "}
                        <strong>{image2KeyStateLabel(image2ModelConfig, lang)}</strong>
                      </span>
                      <span>
                        {lang === "zh" ? "配置模型" : "configured"}:{" "}
                        <strong>{image2ModelConfig?.selectedModel.configuredModel || "-"}</strong>
                      </span>
                      <span>
                        {lang === "zh" ? "实际请求" : "request model"}:{" "}
                        <strong>{image2ModelConfig?.selectedModel.resolvedModel || "-"}</strong>
                      </span>
                      <span>
                        {lang === "zh" ? "远端发现" : "discovery"}:{" "}
                        <strong>{image2DiscoveryStateLabel(image2ModelConfig, lang)}</strong>
                      </span>
                    </div>
                  </details>
                  {image2ModelConfig?.selectedModel.modelDiscoveryError ? (
                    <p className={styles.noticeError}>{image2ModelConfig.selectedModel.modelDiscoveryError}</p>
                  ) : null}
                  {image2ModelsQuery.isError ? (
                    <p className={styles.noticeError}>
                      {image2ModelsQuery.error instanceof Error ? image2ModelsQuery.error.message : String(image2ModelsQuery.error)}
                    </p>
                  ) : null}
                </section>
              ) : null}
              {activeIsWebSearchTool ? (
                <section className={styles.dependencyHealthPanel}>
                  <div className={styles.panelHeader}>
                    <div>
                      <p className={styles.panelEyebrow}>
                        {lang === "zh" ? "外部依赖" : "External dependency"}
                      </p>
                      <h3>
                        {lang === "zh" ? "AutoGLM token 服务" : "AutoGLM token service"}
                        <VContextualHint
                          content={webSearchHealth?.available
                            ? lang === "zh"
                              ? "搜索工具取得本地 token 后，调用才会进入 AutoGLM 搜索 API。"
                              : "The search tool calls the AutoGLM search API only after it obtains a local token."
                            : lang === "zh"
                              ? "搜索工具先依赖本地 token 服务；端口变化可用 AUTOGLM_TOKEN_URL 覆盖。"
                              : "The search tool depends on the local token service first. Use AUTOGLM_TOKEN_URL if its port changed."}
                          label={lang === "zh" ? "搜索依赖说明" : "Search dependency details"}
                          className={styles.contextualHint}
                          width="wide"
                        />
                      </h3>
                    </div>
                    <span className={webSearchHealth?.available ? styles.countPill : styles.stateBadge}>
                      {webSearchHealthQuery.isPending
                        ? t("loading")
                        : webSearchHealth?.available
                          ? lang === "zh" ? "可用" : "available"
                          : webSearchHealth?.status || (lang === "zh" ? "不可用" : "unavailable")}
                    </span>
                  </div>
                  <details className={styles.schemaDisclosure}>
                    <summary>{lang === "zh" ? "依赖连接详情" : "Connection details"}</summary>
                    <div className={styles.policyMeta}>
                      <span>
                        dependency: <strong>{webSearchHealth?.dependency || "autoglm_token_service"}</strong>
                      </span>
                      <span>
                        stage: <strong>{webSearchHealth?.stage || "token_fetch"}</strong>
                      </span>
                      <span>
                        tokenUrl: <strong>{webSearchHealth?.tokenUrl || "-"}</strong>
                      </span>
                      <span>
                        searchApiCalled:{" "}
                        <strong>{webSearchHealth?.searchApiCalled === undefined ? "-" : String(webSearchHealth.searchApiCalled)}</strong>
                      </span>
                    </div>
                  </details>
                  {webSearchHealth && !webSearchHealth.available ? (
                    <p className={styles.notice}>
                      {lang === "zh" ? "Token 服务不可用，搜索请求不会发送至外网 API。" : "The token service is unavailable, so the search request will not reach the external API."}
                    </p>
                  ) : null}
                  {webSearchHealthQuery.isError ? (
                    <p className={styles.noticeError}>
                      {webSearchHealthQuery.error instanceof Error ? webSearchHealthQuery.error.message : String(webSearchHealthQuery.error)}
                    </p>
                  ) : null}
                </section>
              ) : null}
              <div className={styles.testToolbar}><h3>{lang === "zh" ? "工具测试" : "Tool test"}</h3>
                <VButton
                  type="button"
                  variant="secondary"
                  className={styles.secondaryButton}
                  isDisabled={!activeTool || !activePolicyAgent || activeToolTestPending}
                  onPress={() => {
                    if (activeTool && activePolicyAgent) {
                      testMutation.mutate({
                        toolId: activeTool.id,
                        agentScopeId: activeAgentScope.id,
                        agentId: activePolicyAgent.agentId,
                      });
                    }
                  }}
                  icon={<FlaskConical size={15} />}
                >
                  {activeToolTestPending ? t("toolsTesting") : t("toolsTest")}
                </VButton>              </div>
              <section className={styles.policyPanel}>
                <div className={styles.panelHeader}>
                  <div>
                    <p className={styles.panelEyebrow}>{t("toolsTestPolicy")}</p>
                    <h3>{testPolicyLabel(activeTool.testPolicy.mode, lang)}</h3>
                  </div>
                  <span className={activeTool.testPolicy.callable ? styles.countPill : styles.stateBadge}>
                    {activeTool.testPolicy.callable ? t("yes") : t("no")}
                  </span>
                </div>
                <div className={styles.policyMeta}>
                  <span>
                    {t("toolsRuntimeCall")}: <strong>{activeTool.testPolicy.runtimeCall ? t("yes") : t("no")}</strong>
                  </span>
                  <span>
                    {t("toolsSimulatedCall")}: <strong>{activeTool.testPolicy.simulated ? t("yes") : t("no")}</strong>
                  </span>
                </div>
                <p>{activeTool.testPolicy.reason}</p>
                <details className={styles.schemaDisclosure}>
                  <summary>{lang === "zh" ? "测试参数" : "Test arguments"}</summary>
                  <pre>{jsonPreview(activeTool.testPolicy.argsPreview)}</pre>
                </details>
              </section>
              <details className={styles.schemaDisclosure}><summary>{lang === "zh" ? "管理操作" : "Manage tool"}</summary>
              <div className={styles.detailActions}>
                <VButton
                  type="button"
                  variant="secondary"
                  className={styles.secondaryButton}
                  isDisabled={!activeCanToggle || activeToolEnablePending || activeToolDeletePending}
                  onPress={() => {
                    if (!activeTool) {
                      return;
                    }
                    enableMutation.mutate({ toolId: activeTool.id, enabled: !activeTool.enabled });
                  }}
                  tooltip={activeTool.enabled ? t("toolsDisable") : t("toolsEnable")}
                  disabledReason={!activeCanToggle ? activeTool.blockReason || t("toolsEnableBlocked") : activeToolEnablePending ? (lang === "zh" ? "工具状态正在更新。" : "Tool state is updating.") : undefined}
                  icon={activeTool.enabled ? <CircleSlash size={15} /> : <Power size={15} />}
                >
                  {activeTool.enabled ? t("toolsDisable") : t("toolsEnable")}
                </VButton>
                <VButton
                  type="button"
                  variant="danger"
                  className={styles.dangerButton}
                  isDisabled={!activeCanDelete}
                  onPress={() => {
                    if (activeTool) {
                      setToolConfirm({
                        kind: "delete-one",
                        toolId: activeTool.id,
                        toolName: activeTool.name,
                      });
                    }
                  }}
                  tooltip={lang === "zh" ? "永久删除当前生成工具。" : "Permanently delete the current generated tool."}
                  disabledReason={!activeTool.deleteAllowed ? activeTool.blockReason || t("toolsBuiltInProtected") : activeToolDeletePending ? (lang === "zh" ? "工具正在删除。" : "Tool deletion is in progress.") : undefined}
                  icon={<Trash2 size={15} />}
                >
                  {activeToolDeletePending ? t("deletingSelectedLogs") : t("deleteSelected")}
                </VButton>

              </div>
              </details>
              {visibleTestResult ? (
                <section className={styles.testPanel}>
                  <div className={styles.panelHeader}>
                    <div>
                      <p className={styles.panelEyebrow}>{t("toolsTestResult")}</p>
                      <h3>{visibleTestResult.status}</h3>
                    </div>
                    <span className={styles.countPill}>{agentTestLabel(visibleTestResult.agent, lang)}</span>
                  </div>
                  <p>{visibleTestResult.message}</p>
                  <div className={styles.policyMeta}>
                    <span>
                      {t("toolsAgentScope")}: <strong>{scopeLabel(visibleTestResult.agentScope, lang, t)}</strong>
                    </span>
                    <span>
                      ToolPolicy: <strong>{visibleTestResult.agent?.toolPolicyId || "-"}</strong>
                    </span>
                  </div>
                  <div className={styles.resultSummaryGrid}>
                    {testResultSummaryCards(visibleTestResult, t).map((card) => (
                      <div key={card.key} className={`${styles.resultCard} ${card.ok ? styles.result_ok : styles.result_attention}`}>
                        <span>{card.label}</span>
                        <strong>{card.value}</strong>
                      </div>
                    ))}
                  </div>
                  <section className={styles.agentCompatibility}>
                    <div className={styles.panelHeader}>
                      <div>
                        <p className={styles.panelEyebrow}>{t("toolsAgentCompatibility")}</p>
                        <h3>{visibleTestResult.agentCompatibility.status}</h3>
                      </div>
                      <span className={visibleTestResult.agentCompatibility.callable ? styles.countPill : styles.stateBadge}>
                        {visibleTestResult.agentCompatibility.callable ? t("yes") : t("no")}
                      </span>
                    </div>
                    <p>{visibleTestResult.agentCompatibility.message}</p>
                    <div className={styles.policyMeta}>
                      <span>
                        {t("toolsAgentMessageType")}:{" "}
                        <strong>{visibleTestResult.agentCompatibility.messageType || "-"}</strong>
                      </span>
                      <span>
                        {t("toolsAgentToolCall")}: <strong>{visibleTestResult.agentCompatibility.toolCall.name}</strong>
                      </span>
                    </div>
                    <pre>{jsonPreview(visibleTestResult.agentCompatibility.argsParsed)}</pre>
                  </section>
                  {visibleTestResult.resultPreview ? <pre>{visibleTestResult.resultPreview}</pre> : null}
                  <div className={styles.testArgs}>
                    <span>{t("toolsArgsUsed")}</span>
                    <pre>{jsonPreview(visibleTestResult.argsUsed)}</pre>
                  </div>
                </section>
              ) : null}
              <details className={styles.schemaDisclosure}>
                <summary>
                  <span>
                    <span className={styles.panelEyebrow}>{t("toolsArgsSchema")}</span>
                    <strong>{t("toolsShowSchema")}</strong>
                  </span>
                  {activeTool.validated ? <CheckCircle2 size={17} /> : <CircleSlash size={17} />}
                </summary>
                <pre>{schemaPreview(activeTool)}</pre>
              </details>
            </aside>
          ) : (
            <section className={styles.emptyDetail}>
              <Wrench size={24} />
              <strong>{t("toolsCurrentAgentTools")}</strong>
              {toolsQuery.isError && !toolsQuery.data ? (
                <p>{lang === "zh" ? "工具列表加载失败，请重试" : "Tool registry failed to load; retry"}</p>
              ) : (
                <p>{toolsQuery.isPending ? t("loading") : t("toolsNoMatches")}</p>
              )}
            </section>
          )}
        </div>
        </div>
        </VSurface>
      </div>
      <VConfirmDialog
        open={Boolean(toolConfirm)}
        onOpenChange={(open) => {
          if (!open) {
            setToolConfirm(null);
          }
        }}
        title={toolConfirm?.kind === "bulk-delete" ? bulkCopy.delete : t("deleteSelected")}
        description={
          toolConfirm?.kind === "bulk-delete"
            ? bulkCopy.deleteConfirm
            : lang === "zh"
              ? `确认删除工具 ${toolConfirm?.toolName ?? ""}？`
              : `Delete tool ${toolConfirm?.toolName ?? ""}?`
        }
        tone="danger"
        confirmLabel={toolConfirm?.kind === "bulk-delete" ? bulkCopy.delete : t("deleteSelected")}
        cancelLabel={lang === "zh" ? "取消" : "Cancel"}
        confirmPending={bulkToolPending || activeToolDeletePending}
        onConfirm={() => {
          const pending = toolConfirm;
          setToolConfirm(null);
          if (pending?.kind === "bulk-delete") {
            void bulkDeleteTools();
          } else if (pending?.kind === "delete-one" && pending.toolId) {
            deleteMutation.mutate(pending.toolId);
          }
        }}
      />
      <VConfirmDialog
        open={Boolean(toolPolicyConfirm)}
        onOpenChange={(open) => {
          if (!open) {
            setToolPolicyConfirm(null);
          }
        }}
        title={lang === "zh" ? "确认工具能力变更" : "Confirm tool permission changes"}
        description={toolPolicyConfirm ? (lang === "zh"
          ? `该变更会影响 ${toolPolicyConfirm.agent.displayName || toolPolicyConfirm.agent.agentId} 后续回合的工具可见性与执行权限。${toolPolicyConfirm.preview.confirmation.summary}`
          : `This changes tool visibility and execution permissions for subsequent turns of ${toolPolicyConfirm.agent.displayName || toolPolicyConfirm.agent.agentId}. ${toolPolicyConfirm.preview.confirmation.summary}`) : undefined}
        confirmLabel={lang === "zh" ? "确认保存" : "Confirm and save"}
        cancelLabel={lang === "zh" ? "取消" : "Cancel"}
        confirmPending={updateToolPolicyMutation.isPending}
        onConfirm={() => {
          const pending = toolPolicyConfirm;
          if (!pending) {
            return;
          }
          setToolPolicyConfirm(null);
          updateToolPolicyMutation.mutate({
            agent: pending.agent,
            draft: pending.draft,
            basePolicy: pending.basePolicy,
            confirmed: true,
            expectedPreviewFingerprint: pending.preview.policyFingerprint,
          });
        }}
      />
    </VDenseOpsPage>
  );
}
