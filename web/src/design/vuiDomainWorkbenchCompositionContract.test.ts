/**
 * Domain workbench composition contracts (Wave 6B + Wave 7A).
 *
 * Domain shells keep custom multi-pane layouts (not forced onto VListDetailPage
 * unless they already use that recipe). Composition means:
 * - domain recipe / domain-recipe markers
 * - region markers for directory-or-canvas / detail-or-inspector rails
 * - shared layoutId registry for permanent width (and height where applicable)
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const routesRoot = resolve(import.meta.dirname, "../routes");

describe("Wave 6B Agents management workbench composition", () => {
  it("marks Agents route + workspace shell recipe and regions", () => {
    const routeSource = readFileSync(resolve(routesRoot, "AgentsRoute.tsx"), "utf8");
    const workspaceSource = readFileSync(resolve(routesRoot, "AgentWorkspaceLayoutPanel.tsx"), "utf8");
    expect(routeSource).toContain('data-vui-recipe="agents-management-workbench"');
    expect(workspaceSource).toContain('data-vui-recipe="agents-workspace-shell"');
    expect(workspaceSource).toContain("WORKBENCH_LAYOUT_IDS.agents");
    expect(workspaceSource).toContain("data-vui-layout-id");
    expect(workspaceSource).toContain('data-vui-region="agents-directory"');
    expect(workspaceSource).toContain('data-vui-region="agents-detail"');
    expect(workspaceSource).toContain('data-vui-region="agents-inspector"');
  });
});

describe("Wave 6B Teams organization workbench composition", () => {
  it("marks Teams board/canvas composers with domain recipe, layout id, and regions", () => {
    // TeamsRoute.tsx is a thin re-export; composition lives in workbench composers.
    const entry = readFileSync(resolve(routesRoot, "TeamsRoute.tsx"), "utf8");
    const board = readFileSync(resolve(routesRoot, "teams/renderTeamsWorkbenchBoardPage.tsx"), "utf8");
    const canvas = readFileSync(resolve(routesRoot, "teams/TeamsCanvasComposer.tsx"), "utf8");
    const frame = readFileSync(resolve(routesRoot, "teams/TeamWorkspaceFrame.tsx"), "utf8");
    const unifiedBoard = readFileSync(resolve(routesRoot, "teams/TeamsWorkspaceBoardPage.tsx"), "utf8");
    const chrome = readFileSync(resolve(routesRoot, "teams/teamsWorkbenchChrome.ts"), "utf8");
    const canvasSurface = readFileSync(resolve(routesRoot, "teams/TeamOrganizationCanvasSurface.tsx"), "utf8");
    expect(entry).toContain("TeamsRouteWorkbench");
    expect(board).toContain('domainRecipe="teams-organization-workbench"');
    expect(board).toContain("TEAMS_LAYOUT_ID");
    expect(board).toContain("VBoardWorkbenchPage");
    expect(board).toContain('data-vui-region="teams-inspector"');
    expect(canvas).toContain('domainRecipe="teams-organization-workbench"');
    expect(canvas).toContain("TeamWorkspaceFrame");
    expect(unifiedBoard).toContain("TeamWorkspaceFrame");
    expect(unifiedBoard).toContain("TEAMS_LAYOUT_ID");
    expect(frame).toContain("VCanvasWorkbenchPage");
    expect(canvas).toContain('data-vui-region="teams-inspector"');
    expect(canvasSurface).toContain('data-vui-region="teams-canvas"');
    expect(chrome).toContain("WORKBENCH_LAYOUT_IDS.teams");
  });
});

describe("Wave 6B Memory knowledge workbench composition", () => {
  it("marks Memory domain recipe on page + resizable workspaces", () => {
    const routeSource = readFileSync(resolve(routesRoot, "MemoryRoute.tsx"), "utf8");
    expect(routeSource).toContain('data-vui-domain-recipe="memory-knowledge-workbench"');
    expect(routeSource).toContain('data-vui-recipe="memory-knowledge-workbench"');
    expect(routeSource).toContain("WORKBENCH_LAYOUT_IDS.memory");
    expect(routeSource).toContain('data-vui-region="memory-sources-workspace"');
    expect(routeSource).toContain('data-vui-region="memory-knowledge-workspace"');
  });

  it("keeps Memory graph on shared height resize for the node list", () => {
    const graphSource = readFileSync(resolve(routesRoot, "MemoryGraphViewPanel.tsx"), "utf8");
    expect(graphSource).toContain("usePersistedPaneHeight");
    expect(graphSource).toContain("PaneHeightResizeHandle");
    expect(graphSource).toContain("WORKBENCH_LAYOUT_IDS.memory");
    expect(graphSource).toContain("graph-node-list");
    expect(graphSource).toContain('data-vui-region="memory-graph-canvas"');
    expect(graphSource).toContain('data-vui-region="memory-graph-node-list"');
  });
});

describe("Chat session workbench composition", () => {
  it("routes Chat dual-pane through VSessionWorkbenchPage slots", () => {
    // ChatCodingRoute.tsx is a thin re-export; geometry host is ChatSessionWorkbenchShell.
    const entry = readFileSync(resolve(routesRoot, "ChatCodingRoute.tsx"), "utf8");
    const workbench = readFileSync(resolve(routesRoot, "chat/ChatCodingRouteWorkbench.tsx"), "utf8");
    const shell = readFileSync(resolve(routesRoot, "chat/ChatSessionWorkbenchShell.tsx"), "utf8");
    const recipe = readFileSync(
      resolve(routesRoot, "../components/vui/layout/VSessionWorkbenchPage.tsx"),
      "utf8",
    );
    expect(entry).toContain("ChatCodingRouteWorkbench");
    expect(workbench).toContain("ChatSessionWorkbenchShell");
    expect(workbench).toContain("useChatWorkbenchLayout");
    expect(workbench).toContain("statusRail={");
    expect(workbench).toContain("center={");
    expect(workbench).toContain("conversationIndex={");
    expect(shell).toContain("VSessionWorkbenchPage");
    expect(shell).toContain('domainRecipe="chat-session-workbench"');
    expect(shell).toContain("WORKBENCH_LAYOUT_IDS.chat");
    expect(shell).toContain("session={center}");
    expect(shell).toContain("indexRail={conversationIndex}");
    expect(recipe).toContain('data-vui-recipe="session-workbench-page"');
    expect(recipe).toContain("indexRail");
    expect(recipe).toContain("statusRail");
  });
});

describe("Wave 7A remaining workbench domain recipes", () => {
  const cases: Array<{ file: string; recipe: string; layoutToken: string }> = [
    { file: "LogsRoute.tsx", recipe: "logs-workbench", layoutToken: "WORKBENCH_LAYOUT_IDS.logs" },
    { file: "GitRoute.tsx", recipe: "git-workbench", layoutToken: "WORKBENCH_LAYOUT_IDS.git" },
    { file: "ToolsRoute.tsx", recipe: "tools-workbench", layoutToken: "WORKBENCH_LAYOUT_IDS.tools" },
    { file: "LauncherRoute.tsx", recipe: "launcher-workbench", layoutToken: "WORKBENCH_LAYOUT_IDS.launcher" },
    { file: "SupervisedReviewRoute.tsx", recipe: "supervised-review-workbench", layoutToken: "WORKBENCH_LAYOUT_IDS.supervisedReview" },
    { file: "SelfEvolutionTrack.tsx", recipe: "evolution-self-workbench", layoutToken: "WORKBENCH_LAYOUT_IDS.evolutionSelf" },
  ];

  it.each(cases)("marks $file with $recipe + registry layout id", ({ file, recipe, layoutToken }) => {
    const source = readFileSync(resolve(routesRoot, file), "utf8");
    expect(source).toContain(`data-vui-recipe="${recipe}"`);
    expect(source).toContain("data-vui-layout-id");
    expect(source).toContain(layoutToken);
  });

  it("marks list-detail pages with domain-recipe overlays", () => {
    const skills = readFileSync(resolve(routesRoot, "SkillsRoute.tsx"), "utf8");
    const kernel = readFileSync(resolve(routesRoot, "KernelTaskCenterRoute.tsx"), "utf8");
    const prompts = readFileSync(resolve(routesRoot, "PromptTemplatesRoute.tsx"), "utf8");
    expect(skills).toContain('data-vui-domain-recipe="skills-workbench"');
    expect(skills).toContain("WORKBENCH_LAYOUT_IDS.skills");
    expect(kernel).toContain('data-vui-domain-recipe="kernel-task-center-workbench"');
    expect(kernel).toContain("WORKBENCH_LAYOUT_IDS.kernelTaskCenter");
    expect(prompts).toContain('data-vui-domain-recipe="prompt-templates-workbench"');
    expect(prompts).toContain("WORKBENCH_LAYOUT_IDS.promptTemplates");
  });

  it("keeps retired evolution history on a plain read-only recipe without persisted panes", () => {
    const history = readFileSync(resolve(routesRoot, "EvolutionRoute.tsx"), "utf8");
    expect(history).toContain('data-vui-recipe="task-improvement-history"');
    expect(history).toContain('domainRecipe="task-improvement-history"');
    expect(history).not.toContain("data-vui-layout-id");
    expect(history).not.toContain("WORKBENCH_LAYOUT_IDS.evolution");
  });
});
