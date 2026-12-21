/** @vitest-environment happy-dom */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { SupervisedWorktreeRun } from "../api/types";
import { buildImprovementHistoryRecords, EvolutionRoute } from "./EvolutionRoute";

const apiMocks = vi.hoisted(() => ({
  listWorktreeRuns: vi.fn(),
  fetchRuns: vi.fn(),
  fetchLibrary: vi.fn(),
  fetchTransactions: vi.fn(),
  fetchLatestAutonomous: vi.fn(),
  fetchWorktreeRun: vi.fn(),
  fetchWorkbench: vi.fn(),
}));

vi.mock("../api/evolution", () => ({
  listEvolutionWorktreeRuns: apiMocks.listWorktreeRuns,
  fetchEvolutionRuns: apiMocks.fetchRuns,
  fetchEvolutionLibrary: apiMocks.fetchLibrary,
  fetchSelfEvolutionTransactions: apiMocks.fetchTransactions,
  fetchEvolutionWorktreeRun: apiMocks.fetchWorktreeRun,
  fetchEvolutionWorkbench: apiMocks.fetchWorkbench,
}));
vi.mock("../api/selfEvolution", () => ({
  fetchSelfEvolutionAutonomousLatestRun: apiMocks.fetchLatestAutonomous,
}));
vi.mock("../i18n/useShellI18n", () => ({
  useShellI18n: () => ({ lang: "zh", t: (key: string) => key, statusLabel: (value: string) => value }),
}));
vi.mock("../components/vui", async () => {
  const ReactModule = await import("react");
  const passthrough = ({ children, as: Element = "section", ...props }: any) =>
    ReactModule.createElement(Element, props, children);
  return {
    VTrackWorkbenchPage: ({ header, children }: any) => ReactModule.createElement(
      "main",
      { "data-testid": "history-page" },
      header?.title,
      ReactModule.createElement("div", { "data-testid": "header-actions" }, header?.actions),
      children,
    ),
    VSurface: passthrough,
    VRouteLinkButton: ({ to, children, ...props }: any) => ReactModule.createElement("a", { href: to, ...props }, children),
    VButton: ({ children, onPress, onClick, ...props }: any) => ReactModule.createElement(
      "button",
      { ...props, type: "button", onClick: (event: any) => { onClick?.(event); onPress?.(event); } },
      children,
    ),
    VInput: (props: any) => ReactModule.createElement("input", props),
    VTabs: ({ items = [], onValueChange }: any) => ReactModule.createElement(
      "div",
      null,
      ...items.map((item: any) => ReactModule.createElement(
        "button",
        { key: item.id, type: "button", onClick: () => onValueChange?.(item.id) },
        item.label,
      )),
    ),
    VTooltip: passthrough,
  };
});

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const historyRunId = "task-history-1";
const activeRunId = "task-active-1";

function worktreeRun(runId: string, status: string, overrides: Record<string, unknown> = {}): SupervisedWorktreeRun {
  return {
    runId,
    runKind: "supervised_worktree_evolution_run",
    status,
    phase: status === "running" ? "baseline" : "complete",
    runtimeStatus: status,
    outcome: status === "running" ? "" : "completed",
    mode: "supervised",
    executionMode: "worktree",
    sourceKind: "dataset",
    datasetName: "历史评估集",
    datasetLimit: 20,
    bundleName: "",
    keepWorktree: true,
    startedAt: "2026-09-30T10:00:00Z",
    updatedAt: "2026-09-30T10:01:00Z",
    finishedAt: status === "running" ? "" : "2026-09-30T10:01:00Z",
    latestMessage: "历史任务完成了证据归档",
    decision: { baselineScore: 60, candidateScore: 72, scoreDelta: 12, reason: "证据通过评审" },
    mergeAnalysis: {
      changedFiles: [{ path: "web/src/example.ts", changeType: "modified", status: "modified", highRisk: false }],
    },
    actionStates: {},
    agentBindings: {},
    ...overrides,
  } as unknown as SupervisedWorktreeRun;
}

const historicalRun = worktreeRun(historyRunId, "completed");
const activeRun = worktreeRun(activeRunId, "running");
const historicalDetail = worktreeRun(historyRunId, "completed", {
  approvalDecision: { evidenceRefs: ["evidence/baseline.json"] },
  workflowSteps: [{
    id: "baseline_eval",
    label: "基线执行",
    role: "baseline",
    status: "done",
    current: false,
    summary: "历史步骤摘要",
    conversationSessionId: "hist-session-1",
  }],
});

const transaction = {
  txnId: "txn-1",
  openedAt: "2026-09-30T09:00:00Z",
  closedAt: "2026-09-30T09:05:00Z",
  baseRev: "abc",
  baseRevShort: "abc",
  status: "completed",
  summary: "已记录审计证据",
  isOpen: false,
  goalPreview: "普通任务改进",
  durationSeconds: 300,
  validationPassed: 4,
  validationFailed: 0,
  mutationsRecorded: 2,
  mutationsBlocked: 1,
  auditEventCount: 7,
  lastAuditEvent: "validation_passed",
};

const proposal = {
  id: "proposal-1",
  title: "历史改进提案",
  type: "prompt",
  sourceRun: historyRunId,
  proposalStatus: "reviewed",
  runtimeEffect: "none",
  decision: "approved",
  targetKey: "agent",
  targetLabel: "Agent",
  headline: "改进证据",
  changeSummary: "整理任务记录",
  summary: "来自普通 A2A 任务的改进提案",
  availableActions: [],
  updatedAt: "2026-09-30T09:30:00Z",
  canDelete: false,
  deleteBlockReason: "",
  evidenceRefs: ["evidence://run/history"],
  outcomeSemantics: {} as never,
  actionStates: {},
};

let host: HTMLDivElement | null = null;
let root: Root | null = null;

async function renderRoute() {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  await act(async () => {
    root?.render(
      <QueryClientProvider client={queryClient}>
        <MemoryRouter initialEntries={["/evolution/workspace"]}>
          <EvolutionRoute />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await Promise.resolve();
  });
}

describe("EvolutionRoute read-only improvement history", () => {
  beforeEach(() => {
    apiMocks.listWorktreeRuns.mockReset().mockResolvedValue([activeRun, historicalRun]);
    apiMocks.fetchRuns.mockReset().mockResolvedValue([]);
    apiMocks.fetchLibrary.mockReset().mockResolvedValue({ items: [proposal], pending: [] });
    apiMocks.fetchTransactions.mockReset().mockResolvedValue([transaction]);
    apiMocks.fetchLatestAutonomous.mockReset().mockResolvedValue(null);
    apiMocks.fetchWorktreeRun.mockReset().mockResolvedValue(historicalDetail);
    apiMocks.fetchWorkbench.mockReset().mockResolvedValue({
      defaultBundleName: "",
      savedState: {},
      bundles: [],
      datasets: [{ name: "历史评估集", effective: true, selectable: true, visibility: "primary", usabilityStatus: "usable", caseCount: 20 }],
      datasetCatalog: [{ name: "历史评估集", effective: true, selectable: true, visibility: "primary", usabilityStatus: "usable", caseCount: 20 }],
      activeRun: null,
    });
  });

  afterEach(() => {
    act(() => root?.unmount());
    host?.remove();
    root = null;
    host = null;
  });

  it("builds one ordered history from existing records and skips active runs", () => {
    const records = buildImprovementHistoryRecords({
      worktreeRuns: [activeRun, historicalRun],
      transactions: [transaction],
      latestAutonomousRun: null,
      library: { items: [proposal], pending: [proposal] },
    });
    expect(records.map((record) => record.key)).toEqual([
      `worktree:${historyRunId}`,
      "proposal:proposal-1",
      "transaction:txn-1",
    ]);
    expect(records.some((record) => record.key.includes(activeRunId))).toBe(false);
  });

  it("shows historical evidence, ordinary chat links, review, and datasets without launch controls", async () => {
    await renderRoute();
    await vi.waitFor(() => {
      expect(host?.textContent).toContain("任务改进历史");
      expect(host?.textContent).toContain("历史评估集");
      expect(host?.textContent).toContain("web/src/example.ts");
    });

    const links = Array.from(host?.querySelectorAll("a") ?? []);
    expect(links.some((link) => link.getAttribute("href") === "/chat")).toBe(true);
    expect(links.some((link) => link.getAttribute("href") === "/supervised-evolution/review")).toBe(true);
    expect(links.some((link) => link.getAttribute("href")?.startsWith("/chat?session=hist-session-1") ?? false)).toBe(true);
    expect(apiMocks.fetchWorktreeRun).toHaveBeenCalledWith(historyRunId);

    const buttonText = Array.from(host?.querySelectorAll("button") ?? []).map((button) => button.textContent ?? "").join(" ");
    expect(buttonText).not.toMatch(/开始|新建|发起|启动|自进化|监督进化/);
    expect(host?.textContent).not.toContain(activeRunId);
    expect(host?.textContent).toContain("打开会话");
    expect(host?.textContent).toContain("evidence/baseline.json");
  });
});
