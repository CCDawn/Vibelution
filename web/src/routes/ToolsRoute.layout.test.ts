import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { VContextualHint } from "../components/vui";
import styles from "./ToolsRoute.styles";
import agentScopeStyles from "./ToolsRouteAgentScopePanel.styles";
import stylesModuleSource from "./ToolsRoute.styles.ts?raw";
import agentScopeStylesModuleSource from "./ToolsRouteAgentScopePanel.styles.ts?raw";
import routeSource from "./ToolsRoute.tsx?raw";
import toolsApiSource from "../api/tools.ts?raw";
import agentScopePanelSource from "./ToolsRouteAgentScopePanel.tsx?raw";
import routerSource from "../app/router.tsx?raw";

const stylesSource = [
  stylesModuleSource,
  ...Object.keys(styles).map((key) => `.${key}`),
].join("\n");
const agentScopeStylesSource = [
  agentScopeStylesModuleSource,
  ...Object.keys(agentScopeStyles).map((key) => `.${key}`),
].join("\n");

const routeOverflowGuardStyles = ["route", "workspace"] as const;

const surfaceFreeRepeatedLayoutStyles = [
  "toolBadges",
  "toolBundleApplyActions",
  "toolBundleHeader",
  "toolBundleItems",
  "toolBundleSelect",
  "toolCopy",
  "toolList",
  "toolPermissionGroupList",
  "toolPermissionList",
  "toolPermissionMeta",
] as const;

const contentSizedActionStyles = [
  "dangerButton",
  "filterButton",
  "primaryButton",
  "refreshButton",
  "returnButton",
  "secondaryButton",
] as const;

function classTokens(className: string): string[] {
  return className.split(/\s+/).filter(Boolean);
}

function minHitTargetPx(className: string, axis: "w" | "h", narrow = false): number {
  let max = 0;
  for (const raw of classTokens(className)) {
    if (raw.startsWith("max-[720px]:") !== narrow) continue;
    const token = raw.replace(/^max-\[720px\]:/, "").replace(/^!/, "");
    const match = token.match(/^(size|min-(w|h)|(w|h))-(.+)$/);
    if (!match) continue;
    if (match[1] !== "size" && match[2] !== axis && match[3] !== axis) continue;
    const value = match[4];
    let px = 0;
    if (/^\d+(?:\.\d+)?$/.test(value)) {
      px = Number(value) * 4;
    } else {
      const arbitrary = value.match(/^\[(\d+(?:\.\d+)?)(px|rem)\]$/);
      if (arbitrary) px = arbitrary[2] === "rem" ? Number(arbitrary[1]) * 16 : Number(arbitrary[1]);
    }
    max = Math.max(max, px);
  }
  return max;
}

function expectNoRepeatedSurfaceTokens(className: string) {
  expect(className).not.toContain("border-[color-mix");
  expect(className).not.toContain("border-[color:color-mix");
  expect(className).not.toContain("border-[var(");
  expect(className).not.toContain("border-vui-border-subtle");
  expect(className).not.toContain("bg-[color-mix");
  expect(className).not.toContain("bg-[color:color-mix");
  expect(className).not.toContain("bg-[var(");
  expect(className).not.toContain("bg-vui-surface");
  expect(className).not.toContain("bg-vui-control");
}

describe("ToolsRoute layout contract", () => {
  it("routes Tools page controls through VUI primitives", () => {
    expect(routeSource).toContain("from \"../components/vui\"");
    expect(routeSource).toContain("<VButton");
    expect(routeSource).toContain("<VIconButton");
    expect(routeSource).toContain("<VRouteLinkButton");
    expect(routeSource).toContain("<VNativeInput");
    expect(routeSource).toContain("<VStringSelect");
    expect(routeSource).not.toMatch(/<button\b/);
    expect(routeSource).not.toMatch(/<input\b/);
    expect(routeSource).not.toMatch(/<select\b/);
    expect(routeSource).not.toMatch(/<textarea\b/);
  });

  it("moves tool and package explanations into the shared contextual-help contract", () => {
    expect(routeSource).toContain("<VContextualHint");
    expect(routeSource).toContain("<VTooltip");
    expect(routeSource).toContain('tooltip={tool.description || t("toolsNoDescription")}');
    expect(routeSource).toContain('label={lang === "zh" ? "测试边界说明" : "Test boundary details"}');
    expect(routeSource).toContain('label={lang === "zh" ? "模型解析说明" : "Model resolution details"}');
    expect(routeSource).toContain('label={lang === "zh" ? "搜索依赖说明" : "Search dependency details"}');
    expect(routeSource).not.toContain("styles.policyHint");
    expect(routeSource).toContain("disabledReason={!activeCanToggle");
    expect(routeSource).toContain("disabledReason={!activeTool.deleteAllowed");
    expect(routeSource).not.toContain("title={group.description || group.label}");
    expect(routeSource).not.toContain('title={activeCanToggle ? undefined : activeTool.blockReason || t("toolsEnableBlocked")}');
    expect(routeSource).not.toContain('title={activeTool.deleteAllowed ? undefined : activeTool.blockReason || t("toolsBuiltInProtected")}');
  });

  it("keeps Tools contextual hints on the shared 32px minimum hit target", () => {
    const markup = renderToStaticMarkup(
      React.createElement(VContextualHint, { label: "Scope details", content: "Visible / callable / blocked" }),
    );
    const button = markup.match(/<button\b[^>]*data-vui="contextual-hint"[^>]*>/)?.[0] ?? "";
    const className = button.match(/class="([^"]*)"/)?.[1] ?? "";
    expect(minHitTargetPx(className, "w")).toBeGreaterThanOrEqual(32);
    expect(minHitTargetPx(className, "h")).toBeGreaterThanOrEqual(32);
    expect(minHitTargetPx(className, "w", true)).toBeGreaterThanOrEqual(44);
    expect(minHitTargetPx(className, "h", true)).toBeGreaterThanOrEqual(44);
    expect(agentScopePanelSource).toContain("<VContextualHint");
    expect(agentScopeStyles.scopeStats).not.toMatch(/(?:min-)?[wh]-|size-/);
  });

  it("lives inside Agent management navigation with the shared module bar", () => {
    expect(routerSource).toContain('path: "agents/tools"');
    expect(routerSource).toContain("<ToolsRoute />");
    // The top-level `path: "tools"` now belongs to the launcher tools surface
    // (LauncherToolsRoute); the agents ToolsRoute must never mount there.
    const topLevelToolsEntry = routerSource
      .split("\n")
      .find((line) => line.includes('path: "tools"'));
    expect(topLevelToolsEntry).toContain("<LauncherToolsRoute />");
    expect(routerSource).not.toContain('to="/agents/tools" replace');
    expect(routeSource).toContain("<ToolsRouteAgentScopePanel");
    expect(agentScopePanelSource).toContain('from "./ToolsRouteAgentScopePanel.styles"');
    expect(agentScopePanelSource).not.toContain('from "./ToolsRoute.styles"');
    expect(routeSource).toContain("<AgentManagementModuleBar");
    expect(routeSource).toContain('active="tools"');
    expect(routeSource).toContain("toolbarSlot={(");
    expect(agentScopePanelSource).not.toContain("AgentManagementNav");
    expect(agentScopePanelSource).not.toContain("summaryMetrics");
    expect(agentScopePanelSource).not.toContain("styles.summaryGrid");
  });

  it("keeps manual generated-tool creation out of the page", () => {
    expect(routeSource).not.toContain("/api/tools/generated");
    expect(routeSource).not.toContain("toolsAddGenerated");
    expect(routeSource).not.toContain("createMutation");
  });

  it("surfaces tool readiness before raw schema details", () => {
    const readinessIndex = routeSource.indexOf("styles.readinessPanel");
    const schemaIndex = routeSource.indexOf("schemaPreview(activeTool)");

    expect(readinessIndex).toBeGreaterThan(0);
    expect(schemaIndex).toBeGreaterThan(readinessIndex);
    expect(routeSource).toContain("toolReadinessCards(activeTool, activeScopeState");
    expect(routeSource).toContain("readinessTone");
  });

  it("summarizes filter counts and test outcomes as scan-friendly cards", () => {
    expect(routeSource).toContain("toolFilterCounts");
    expect(routeSource).toContain("filterCounts");
    expect(routeSource).toContain("styles.resultSummaryGrid");
    expect(routeSource).toContain("testResultSummaryCards(visibleTestResult, t)");
    expect(routeSource).toContain("styles.resultCard");
  });

  it("keeps tool actions and test results scoped to the active tool and Agent", () => {
    expect(routeSource).toContain("type ScopedToolTestResult");
    expect(routeSource).toContain("toolTestKey(variables.toolId, variables.agentScopeId, variables.agentId)");
    expect(routeSource).toContain("const visibleTestResult = testResult?.key === activeToolTestKey ? testResult.result : null");
    expect(routeSource).toContain('pendingToolWrites.get(activeTool?.id ?? "") === "enable"');
    expect(routeSource).toContain('pendingToolWrites.get(activeTool?.id ?? "") === "delete"');
    expect(routeSource).toContain("activeToolTestPending");
    expect(routeSource).not.toContain("setTestResult(null);\n  }, [activeAgentScopeId, activePolicyAgentId, activeToolId]);");
  });

  it("rolls back only the optimistic enable target and waits for confirmed deletion", () => {
    expect(routeSource).toContain("function updatedToolRegistryPayload(");
    expect(routeSource).toContain("function removedToolRegistryPayload(");
    expect(routeSource).toContain("function optimisticToolEnabled(tool: ToolRegistryItem, enabled: boolean)");
    expect(routeSource).toContain("queryClient.cancelQueries({ queryKey: queryKeys.tools() })");
    expect(routeSource).toContain("const previousTool = queryClient.getQueryData<ToolRegistryPayload>(queryKeys.tools())?.tools.find");
    expect(routeSource).toContain("optimisticToolEnabled(tool, payload.enabled)");
    expect(routeSource).toContain("removedToolRegistryPayload(current, toolId)");
    expect(routeSource).toContain("tool === context.optimisticTool ? context.previousTool! : tool");
    expect(routeSource).toContain("if (!payload.deleted || payload.toolId !== toolId)");
    expect(routeSource).toContain("setActiveToolId(current => current === toolId ? null : current)");
    expect(routeSource).not.toContain("context.previousTools");
    expect(routeSource).not.toContain("context.previousSelectedToolIds");
  });

  it("keeps package grouping while virtualizing the registered tool rows", () => {
    expect(routeSource).toContain("toolsQuery.data?.toolBundles");
    expect(routeSource).toContain("toolBundleGroups");
    expect(routeSource).toContain("visibleToolBundleGroups");
    expect(routeSource).toContain("tool.bundleIds");
    expect(routeSource).toContain("ToolRegistryVirtualList");
    expect(routeSource).toContain("getItemKey: (index) => rows[index]?.key");
    expect(routeSource).toContain("ref={virtualizer.measureElement}");
    expect(routeSource).toContain('key: `tool:${tool.id}:${group.bundleId}`');
    expect(routeSource).toContain('event.key === "End"');
    expect(styles.toolVirtualSpacer).toContain("relative");
    expect(styles.toolVirtualItem).toContain("absolute");
    expect(routeSource).toContain("styles.toolBundleHeader");
    expect(routeSource).toContain("所属工具包");
    expect(routeSource).not.toContain("{group.tools.map((tool)");
  });

  it("supports agent-scoped tool lists and test requests", () => {
    expect(routeSource).toContain("activeAgentScopeId");
    expect(routeSource).toContain("toolsQuery.data?.agentScopes");
    expect(routeSource).toContain("toolScopeOptions");
    expect(agentScopePanelSource).toContain("styles.agentScopeBar");
    expect(agentScopeStylesSource).toContain(".agentScopeBar");
    expect(agentScopeStyles.agentScopeBar).toContain("flex-wrap");
    expect(agentScopeStyles.scopeSelect).toContain("whitespace-nowrap");
    expect(routeSource).toContain("scopeStateForTool(tool, activeAgentScopeId)");
    expect(routeSource).toContain("testTool(");
    expect(toolsApiSource).toContain("agentScope: payload.agentScopeId");
    expect(routeSource).toContain("agentId: activePolicyAgent.agentId");
  });

  it("hosts dedicated Agent ToolPolicy editing with return navigation", () => {
    expect(routeSource).toContain("listAgentSummaries()");
    expect(routeSource).toContain("const requestedAgentId = useMemo(");
    expect(routeSource).toContain("agentMatchesDeepLink(agent, requestedAgentId)");
    expect(routeSource).toContain("const requestedToolKey = useMemo(");
    expect(routeSource).toContain("const requestedBundleId = useMemo(");
    expect(routeSource).toContain("normalizeToolDeepLinkFocus(searchParams.get(\"focus\"))");
    expect(routeSource).toContain("toolMatchesDeepLink(tool, requestedToolKey)");
    expect(routeSource).toContain("document.getElementById(targetId)?.scrollIntoView");
    expect(routeSource).toContain("safeAgentCenterReturnToPath(searchParams.get(\"returnTo\"))");
    expect(routeSource).toContain("返回 Agent 配置");
    expect(routeSource).toContain("styles.returnButton");
    expect(routeSource).not.toContain('import { Link, useSearchParams }');
    expect(routeSource).toContain("Agent 工具配置");
    expect(routeSource).toContain("styles.agentPermissionSummaryPanel");
    expect(routeSource).toContain("styles.permissionSummaryGrid");
    expect(routeSource).toContain("styles.permissionSummaryCards");
    expect(routeSource).toContain("AgentToolPolicyDraft");
    expect(routeSource).toContain("toolPolicyDraftFromAgent");
    expect(routeSource).toContain("normalizeToolPolicyDraftForAgent");
    expect(routeSource).toContain("updateToolPolicyMutation");
    expect(routeSource).toContain("allowedTools: sortedIds(payload.draft.allowedTools)");
    expect(routeSource).toContain("preferredTools: sortedIds(payload.draft.preferredTools)");
    expect(routeSource).toContain("blockedTools: sortedIds(payload.draft.blockedTools)");
    expect(routeSource).toContain("writeScopes: sortedIds(payload.draft.writeScopes)");
    expect(routeSource).toContain("const effectiveAllowed = allowed.size");
    expect(routeSource).toContain("applyBundleToPolicyDraft(");
    expect(routeSource).toContain("groupPolicyToolsByBundle");
    expect(routeSource).toContain("editablePolicyGroups");
    expect(routeSource).toContain("styles.toolBundleApplyBar");
    expect(routeSource).toContain("selectedBundle && applyToolBundle(selectedBundle, \"merge\")");
    expect(routeSource).toContain("selectedBundle && applyToolBundle(selectedBundle, \"replace\")");
    expect(routeSource).not.toContain("styles.toolBundleApplyGrid");
    expect(routeSource).not.toContain("styles.toolBundleApplyCard");
    expect(routeSource).toContain("toggleToolPolicyScope(\"writeScopes\", \"shared\"");
    expect(routeSource).toContain("updateToolPolicyMode(tool.name, value)");
    expect(routeSource).toContain('id: "allowed"');
    expect(routeSource).toContain('id: "blocked"');
    expect(routeSource).toContain('id: "inherited"');
    expect(routeSource).toContain("保存工具配置");
    expect(routeSource).toContain("validateAgentToolPolicy(");
    expect(routeSource).toContain("updateAgentToolPolicy(");
    expect(routeSource).toContain("expectedPolicyFingerprint: preview.policyFingerprint");
    expect(routeSource).toContain("setToolPolicyConfirm({");
    expect(routeSource).toContain("Confirm and save");
    expect(routeSource).not.toContain("window.confirm(preview.confirmation.summary)");
    expect(routeSource).toContain("服务端生效预览");
    expect(routeSource).toContain("验证并预览");
    expect(routeSource).not.toContain("DEFAULT_SESSION_AGENT_ALLOWED_TOOLS");
    expect(routeSource).not.toContain("DEFAULT_SESSION_AGENT_PREFERRED_TOOLS");
    expect(routeSource).not.toContain("会话必备，不可移除");
    expect(routeSource).not.toContain("Required for sessions");
    expect(routeSource).toContain("styles.toolPermissionList");
    expect(routeSource).toContain("styles.policyTabsHost");
    expect(routeSource).toContain("<VTabs");
    expect(routeSource).toContain("data-policy-mode={tabsValue}");
    expect(routeSource).not.toContain("styles.segmentedControl");
    expect(routeSource).not.toContain("styles.segmentButton");
    expect(routeSource).toContain("styles.toolAgentFitPanel");
    expect(routeSource).toContain("styles.policyStatePill");
    expect(routeSource).not.toContain("这里用于测试工具，不在这里配置 Agent");
    expect(routeSource).not.toContain("Test tools here, configure Agents in Agent Center");
    expect(routeSource).not.toContain("agentCenterConfigRoute");
    expect(routeSource).not.toContain("activePolicyAgentRoute");
    expect(routeSource).not.toContain("body: JSON.stringify({ toolPolicy: payload.policy })");
    expect(stylesSource).toContain(".returnButton");
    expect(stylesSource).toContain(".toolBundleApplyBar");
    expect(stylesSource).toContain(".toolDetailPanel");
    expect(stylesSource).toContain(".deepLinkFocus");
    expect(stylesSource).toContain(".toolPermissionList");
    expect(stylesSource).toContain(".policyTabsHost");
    expect(stylesSource).toContain(".policyTabsTrigger");
  });

  it("avoids fixed registry and Agent polling on the Tools workspace", () => {
    expect(routeSource).toContain("fetchToolRegistry(");
    expect(routeSource).toContain("void queryClient.invalidateQueries({ queryKey: queryKeys.agents() })");
    expect(routeSource).toContain("activeIsWebSearchTool ? resolvePollingInterval(pageVisible, 15_000) : false");
    expect(routeSource).not.toContain("resolvePollingInterval(pageVisible, 8_000)");
    expect(routeSource).not.toContain("resolvePollingInterval(pageVisible, 12_000)");
  });

  it("calls out tools that require explicit Agent allow-list permission", () => {
    expect(routeSource).toContain("explicit_required");
    expect(routeSource).toContain("tool.permissionPolicy?.requiresExplicitAllow");
    expect(routeSource).toContain("需显式授权");
    expect(routeSource).toContain("capabilityPreview.explicitAllowed");
    expect(routeSource).toContain("toolPolicyModeLabel(activePolicyMode, lang)");
    expect(routeSource).toContain("policy_${activePolicyMode}");
  });

  it("removes the duplicate Agent permission table from Tools", () => {
    expect(routeSource).not.toContain("permissionTools");
    expect(routeSource).not.toContain("PERMISSION_FILTERS");
    expect(routeSource).not.toContain("permissionSearchText");
    expect(routeSource).not.toContain("setPermissionFilter(filter)");
    expect(routeSource).not.toContain("setPermissionSearchText(event.target.value)");
    expect(routeSource).not.toContain("styles.agentBulkPolicyPanel");
    expect(routeSource).not.toContain("styles.bulkPolicyToolRow");
    expect(routeSource).not.toContain("styles.bulkPolicyActions");
    expect(routeSource).not.toContain("styles.agentPolicyPanel");
    expect(routeSource).not.toContain("setSelectedToolsPolicyMode");
    expect(routeSource).not.toContain("applyPolicyDraft");
  });

  it("lets the image2 tool choose a configured model without exposing provider secrets", () => {
    expect(routeSource).toContain("IMAGE2_TOOL_NAME = \"image2_generate_tool\"");
    expect(routeSource).toContain("fetchToolImage2Models(");
    expect(routeSource).toContain("setToolImage2DefaultModel(");
    expect(toolsApiSource).toContain('"/api/tools/image2/models"');
    expect(toolsApiSource).toContain('"/api/tools/image2/default-model"');
    expect(routeSource).toContain("activeIsImage2Tool ? (");
    expect(routeSource).toContain("styles.image2ModelPanel");
    expect(routeSource).toContain("模型名会在调用前按远端 /v1/models 发现结果解析");
    expect(routeSource).toContain("image2DiscoveryStateLabel");
    expect(routeSource).toContain("selectedModel.resolvedModel");
    expect(routeSource).not.toContain("apiKeyValue");
    expect(routeSource).not.toContain("baseUrlInput");
  });

  it("shows web search dependency health only for the selected search tool", () => {
    expect(routeSource).toContain("WEB_SEARCH_TOOL_NAME = \"web_search_tool\"");
    expect(routeSource).toContain("activeIsWebSearchTool");
    expect(routeSource).toContain("fetchWebSearchToolHealth(");
    expect(toolsApiSource).toContain('"/api/tools/web-search/health"');
    expect(routeSource).toContain("enabled: activeIsWebSearchTool");
    expect(routeSource).toContain("styles.dependencyHealthPanel");
    expect(routeSource).toContain("AUTOGLM_TOKEN_URL");
    expect(routeSource).toContain("Token 服务不可用，搜索请求不会发送至外网 API");
    expect(routeSource).not.toContain("/api/tools/web-search/health");
  });

  it("keeps test controls and result panels in normal document flow", () => {
    expect(routeSource).toContain("styles.policyPanel");
    expect(routeSource).toContain("styles.toolAgentFitPanel");
    expect(routeSource).toContain("styles.image2ModelPanel");
    expect(routeSource).toContain("styles.detailActions");
    const toolTestActionsIndex = routeSource.lastIndexOf("styles.detailActions");
    expect(toolTestActionsIndex).toBeGreaterThan(routeSource.indexOf("styles.policyPanel"));
    expect(routeSource.indexOf("styles.dependencyHealthPanel")).toBeLessThan(routeSource.indexOf("styles.policyPanel"));
    expect(routeSource.indexOf("styles.agentPermissionSummaryPanel")).toBeLessThan(routeSource.indexOf("styles.detailHeader"));
    expect(routeSource.indexOf("styles.agentPermissionSummaryPanel")).toBeGreaterThan(0);
    expect(routeSource.indexOf("styles.testPanel")).toBeGreaterThan(toolTestActionsIndex);
  });

  it("keeps raw args schema folded behind a disclosure", () => {
    expect(routeSource).toContain("<details className={styles.schemaDisclosure}>");
    expect(routeSource).toContain("<summary>");
    expect(routeSource).toContain("toolsShowSchema");
  });

  it("collapses the tool list from its header and reserves its resize rail for restore", () => {
    expect(routeSource).toContain("PaneCollapseHandle");
    expect(routeSource).toContain("leftPanelCollapsed");
    expect(routeSource).toContain("setLeftPanelCollapsed");
    expect(routeSource).toContain('paneWidthCssVar("left")');
    expect(routeSource).toContain('togglePlacement="header"');
    expect(routeSource).toContain('className="max-[760px]:!hidden"');
  });

  it("supports bulk selection while preserving tool registry safety rules", () => {
    expect(routeSource).toContain("selectedToolIds");
    expect(routeSource).toContain("bulkSetToolsEnabled");
    expect(routeSource).toContain("bulkDeleteTools");
    expect(routeSource).toContain("bulkCopy.deleteConfirm");
    expect(routeSource).toContain("VConfirmDialog");
    expect(routeSource).toContain('setToolConfirm({ kind: "bulk-delete" })');
    expect(routeSource).not.toContain("window.confirm(bulkCopy.deleteConfirm)");
    const bulkDeleteSection = routeSource.slice(routeSource.indexOf("async function bulkDeleteTools"));
    expect(bulkDeleteSection.indexOf("setBulkToolPending(true)")).toBeLessThan(
      bulkDeleteSection.indexOf("bulkDeleteToolRegistry("),
    );
    expect(routeSource).toContain("bulkSelectionAnchorToolId");
    expect(routeSource).toContain("event.ctrlKey || event.metaKey || event.shiftKey");
    expect(routeSource).toContain("canBulkToggleTool(tool)");
    expect(routeSource).toContain("tool.deleteAllowed");
    expect(routeSource).toContain("bulkSetGeneratedToolsEnabled(");
    expect(routeSource).toContain("bulkDeleteToolRegistry(");
    expect(routeSource).toContain("styles.bulkActionBar");
    expect(routeSource).toContain("styles.selectableToolRow");
  });

  it("keeps long tool descriptions readable in the dense tool browser", () => {
    expect(routeSource).toContain("styles.toolCopy");
    expect(routeSource).toMatch(/contentLayout="plain"[\s\S]{0,120}styles\.toolButton/);
    expect(routeSource).toContain('className={`${styles.toolButton} ${isActive ? styles.toolButtonActive : ""}`}');
    expect(styles.toolButton).toContain("!h-auto");
    expect(styles.toolButton).toContain("!grid");
    expect(styles.toolButton).toContain("w-full");
    expect(styles.toolButton).toContain("grid-cols-[auto_minmax(0,1fr)]");
    expect(styles.toolCopy).toContain("text-vui-micro-13");
    expect(styles.toolCopy).toContain("[&>span]:truncate");
    expect(styles.toolList).toContain("overflow-auto");
  });

  it("keeps route layout CSS from restyling raw native form elements", () => {
    expect(stylesSource).not.toMatch(/\.(scopeSelect|searchBox|rowSelect|toolBundleSelect|image2ModelSelect|agentPolicySelect)\s+(input|select)\b/);
    expect(routeSource).toContain("<VNativeInput");
    expect(routeSource).toContain("<VStringSelect");
    expect(styles.scopeSelect).toBeTypeOf("string");
    expect(styles.searchBox).toBeTypeOf("string");
    expect(styles.rowSelect).toBeTypeOf("string");
    expect(styles.toolBundleSelect).toBeTypeOf("string");
    expect(styles.image2ModelSelect).toBeTypeOf("string");
    expect(styles.agentPolicySelect).toBeTypeOf("string");
  });

  it("keeps Tools surface and action tokens centralized in route-local constants", () => {
    expect(stylesModuleSource).toContain("const panelSurface");
    expect(stylesModuleSource).toContain("const rowSurface");
    expect(stylesModuleSource).toContain("const buttonBase");
    expect(stylesModuleSource).toContain("const activeTone");
    expect(stylesModuleSource).toContain("const compactField");
    expect(agentScopeStyles.agentScopeBar).toContain("bg-transparent");
  });

  it("keeps bulk controls in compact document flow instead of covering tool rows", () => {
    expect(routeSource).toContain("styles.listPanel");
    expect(routeSource).toContain("styles.bulkActionBar");
    expect(routeSource).toContain("styles.toolList");
    expect(styles.listPanel).toContain("vui-workbench-rail");
    expect(styles.bulkActionBar).toContain("flex");
    expect(styles.bulkActionBar).toContain("flex-wrap");
    expect(styles.bulkActionBar).not.toContain("!grid");
    expect(styles.bulkSummary).toContain("shrink-0");
    expect(styles.bulkSummary).toContain("whitespace-nowrap");
    expect(styles.toolList).toContain("grid");
    expect(styles.dangerButton).toBeTypeOf("string");
  });

  it("reflows Agent permission summary before desktop narrow widths squeeze labels vertical", () => {
    expect(stylesSource).toContain(".permissionSummaryGrid");
    expect(routeSource).toContain("styles.permissionSummaryGrid");
    expect(routeSource).toContain("styles.toolDetailPanel");
    expect(routeSource).toContain("styles.detailPanel");
    expect(styles.permissionSummaryGrid).toContain("grid");
    expect(styles.detailPanel).toContain("overflow-hidden");
    expect(styles.policyScroll).toContain("overflow-auto");
    expect(styles.toolDetailPanel).toContain("overflow-auto");
  });

  it("guards route and workspace against horizontal overflow", () => {
    for (const key of routeOverflowGuardStyles) {
      expect(styles[key]).toContain("min-w-0");
      expect(styles[key]).toContain("max-w-full");
      expect(styles[key]).toContain("overflow-x-hidden");
    }

    expect(styles.workspace).toContain("grid-cols-[minmax(0,var(--pane-w-left))_auto_minmax(0,1fr)]");
    expect(styles.workspace).toContain("max-[760px]:!grid-cols-[minmax(0,1fr)]");
  });

  it("uses the shared white pane without nesting window surfaces", () => {
    expect(stylesModuleSource).toContain("VUI_WORKBENCH_PANE_CLASS");
    expect(styles.detailPane).toContain("vui-workbench-pane");
    for (const key of ["agentPermissionSummaryPanel", "toolDetailPanel", "policyPanel", "toolPermissionRow"] as const) {
      expect(styles[key]).not.toContain("radius-panel");
      expect(styles[key]).not.toContain("shadow-");
      expect(styles[key]).not.toContain("bg-vui-surface-glass");
    }
    expect(styles.toolPermissionRow).toContain("border-t");
    expect(styles.policyFooter).toContain("border-t");
  });

  it("keeps nested tool bundle and policy wrappers as layout instead of extra surfaces", () => {
    for (const key of surfaceFreeRepeatedLayoutStyles) {
      expectNoRepeatedSurfaceTokens(styles[key]);
    }
  });

  it("keeps Agent scope inline and leaves its counts available as contextual help", () => {
    expect(agentScopeStyles.agentScopeBar).toContain("bg-transparent");
    expect(agentScopePanelSource).toContain("<VContextualHint");
    expect(agentScopePanelSource).toContain("scopeCounts.visible");
    expect(agentScopePanelSource).toContain("scopeCounts.callable");
    expect(agentScopePanelSource).toContain("scopeCounts.blocked");
    expect(agentScopePanelSource).not.toContain("styles.scopeCopy");
  });

  it("keeps short action buttons sized to their content", () => {
    for (const key of contentSizedActionStyles) {
      const tokens = classTokens(styles[key]);
      expect(styles[key]).toContain("inline-flex");
      expect(tokens).toContain("w-fit");
      expect(tokens).toContain("max-w-full");
      expect(tokens).not.toContain("w-full");
    }
    // Policy mode switch is VTabs; host owns compact end-align geometry.
    expect(styles.policyTabs).toContain("w-fit");
    expect(styles.policyTabsHost).toContain("justify-end");
  });

  it("folds the full policy summary without removing write boundaries", () => {
    expect(routeSource).toContain("权限摘要与工作空间写入");
    expect(routeSource).toContain("styles.policyDraftSummary");
    expect(routeSource).toContain('toggleToolPolicyScope("writeScopes", "shared"');
    expect(styles.policyDraftSummary).toContain("grid-cols-2");
    expect(styles.policyDraftSummary).toContain("max-[640px]:!grid-cols-1");
  });

  it("allocates the remaining route height to the tools workspace", () => {
    expect(styles.route).toContain("h-full");
    expect(styles.route).toContain("grid-rows-[auto_minmax(0,1fr)]");
    expect(styles.route).toContain("overflow-hidden");
    expect(styles.workspace).toContain("h-full");
    expect(styles.workspace).toContain("min-h-0");
    expect(styles.workspace).toContain("grid-rows-[minmax(0,1fr)]");
    expect(styles.workspace).toContain("overflow-hidden");
    expect(styles.listPanel).toContain("overflow-hidden");
    expect(styles.toolList).toContain("overflow-auto");
    expect(styles.toolDetailPanel).toContain("overflow-auto");
  });

  it("uses a narrow-screen selector instead of stacking a tall registry above the detail", () => {
    expect(styles.workspace).toContain("max-[760px]:!grid-cols-[minmax(0,1fr)]");
    expect(styles.workspace).toContain("max-[760px]:!grid-rows-[minmax(0,1fr)]");
    expect(styles.listPanel).toContain("max-[760px]:!hidden");
    expect(styles.mobileSelection).toContain("max-[760px]:!block");
    expect(routeSource).toContain("styles.mobileSelection");
    expect(styles.resizeHandle).toContain("max-[760px]:!hidden");
  });

  it("keeps dense workbench rows compact and mobile-safe", () => {
    expect(routeSource).toContain('ariaLabel={lang === "zh" ? "工具筛选"');
    expect(styles.searchBox).toContain("grid-cols-[auto_minmax(0,1fr)]");
    expect(styles.bulkActionBar).toContain("flex-wrap");
    expect(styles.toolRowSelecting).toContain("grid-cols-[28px_minmax(0,1fr)]");
    expect(styles.toolCopy).toContain("[&>strong]:break-all");
    expect(styles.toolPermissionRow).toContain("max-[640px]:!grid-cols-[1fr]");
    expect(styles.policyTabsHost).toContain("max-[640px]:justify-start");
    expect(styles.policyTabsHost).toContain("data-policy-mode=blocked");
  });

  it("keeps detail grids compact and scope controls inline", () => {
    expect(styles.readinessPanel).toContain("grid-cols-2");
    expect(styles.readinessPanel).toContain("max-[640px]:!grid-cols-1");
    expect(styles.metaGrid).toContain("grid-cols-2");
    expect(styles.toolAgentFitPanel).toContain("grid-cols-[minmax(0,1fr)_auto]");
    expect(styles.toolAgentFitPanel).toContain("max-[640px]:!grid-cols-[1fr]");
    expect(agentScopeStyles.agentScopeBar).toContain("flex-wrap");
    expect(agentScopeStyles.scopeSelect).toContain("whitespace-nowrap");
  });
});
