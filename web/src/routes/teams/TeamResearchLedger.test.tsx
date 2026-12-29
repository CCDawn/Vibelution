/** @vitest-environment happy-dom */

import React, { act } from "react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ChatRoomDetail, Team } from "../../api/types";
import type { TeamResearchLedgerWorkflow } from "../../api/teamResearchLedger";
import { TeamHomeSurface, type TeamHomeSurfaceProps } from "./TeamHomeSurface";
import {
  TEAM_RESEARCH_LEDGER_LONG_TEXT_LIMIT,
  TEAM_RESEARCH_LEDGER_POLL_INTERVAL_MS,
  TeamResearchLedger,
} from "./TeamResearchLedger";

const getTeamResearchLedgerWorkflow = vi.hoisted(() => vi.fn());
const getTeamResearchHandoff = vi.hoisted(() => vi.fn());
const copyHandoff = vi.hoisted(() => vi.fn());
vi.mock("../../components/vui/lib/clipboard", () => ({ copyTextToClipboard: copyHandoff }));
const findEvidence = vi.hoisted(() => vi.fn());
vi.mock("../../api/teamEvidence", () => ({ findEvidence }));
const getTeamResearchHistory = vi.hoisted(() => vi.fn());
const getTeamResearchHistoryRuns = vi.hoisted(() => vi.fn());
const getTeamResearchRoundPackage = vi.hoisted(() => vi.fn());
const isTeamRoundPackageNotFoundError = vi.hoisted(() => vi.fn(() => false));

vi.mock("../../api/teamResearchLedger", () => ({
  getTeamResearchHandoff,
  getTeamResearchLedgerWorkflow,
  getTeamResearchHistory,
  getTeamResearchHistoryRuns,
  getTeamResearchRoundPackage,
  isTeamRoundPackageNotFoundError,
}));
vi.mock("../../api/autonomousResearch", async (load) => ({
  ...await load<typeof import("../../api/autonomousResearch")>(),
  listAutonomousResearchRuns: vi.fn().mockResolvedValue({ runs: [] }),
}));
vi.mock("../../api/research-workflow/catalog", async (load) => ({
  ...await load<typeof import("../../api/research-workflow/catalog")>(),
  listResearchWorkflowRuns: vi.fn(async (workflowId: string) => ({ workflowId, runs: [] })),
}));
vi.mock("./TeamNativeConversation", () => ({
  TeamNativeConversation: () => <div data-testid="native-team-chat">原生群聊</div>,
}));
vi.mock("./DevTeamTaskBoard", () => ({
  DevTeamTaskBoard: () => <div data-testid="dev-team-board" />,
  speakingTeamMemberIdFromRoom: () => "",
}));
vi.mock("../chat/useGroupRoomTimeline", () => ({
  useGroupRoomTimeline: ({ detail }: { detail: { rounds?: unknown[] } | null }) => ({
    items: (detail?.rounds ?? []).map((round) => ({ kind: "round" as const, round })),
    legacyFromDetail: true,
    loading: false,
    hasMore: false,
    loadingMore: false,
    loadMore: vi.fn(),
  }),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const ledgerPayload: TeamResearchLedgerWorkflow = {
  teamId: "team-alpha",
  r4Enabled: true,
  projects: [
    {
      projectId: "project-ledger",
      title: "材料发现规划",
      rounds: [
        {
          roundId: "round-01",
          title: "候选筛选",
          objective: "筛选高稳定性候选材料",
          status: "completed",
          updatedAt: "2026-12-24T08:15:00.000Z",
          experiments: [
            {
              experimentId: "exp-001",
              title: "对照实验",
              status: "running",
              reviewSummary: "首批结果支持继续扩大样本。",
            },
          ],
        },
      ],
    },
  ],
};

const LONG_ROUND_ID = "round-running-0123456789abcdef0123456789abcdef";
const LONG_EXPERIMENT_ID = "experiment-long-0123456789abcdef0123456789abcdef";
const LONG_CONCLUSION =
  "真实复核结论：样本在 42 摄氏度条件下连续三次独立重复均保持结构稳定，质谱峰位与对照组一致，误差处于预设区间内。补充记录说明：原始谱图、温度曲线、盲法复核和样本批次均已归档，后续需要在更低湿度下复算置信区间，并核对异常峰是否来自容器吸附。最终追溯标记 ZETA-917，必须保留完整说明供团队查询，不得只保留截断摘要或删除历史限定条件。";

const interactiveLedgerPayload: TeamResearchLedgerWorkflow = {
  teamId: "team-alpha",
  r4Enabled: true,
  projects: [
    {
      projectId: "project-flow",
      title: "稳定性验证项目",
      rounds: [
        {
          roundId: "round-completed-20261221",
          title: "历史样本归档",
          objective: "归档已经完成的样本与复核结果。",
          status: "completed",
          updatedAt: "2026-12-21T10:00:00.000Z",
          experiments: [
            {
              experimentId: "experiment-archive",
              title: "归档样本初筛",
              status: "accepted",
              reviewSummary: "已归档，可追溯。",
            },
          ],
        },
        {
          roundId: "round-draft-20261220",
          title: "草稿探索轮次",
          objective: "记录尚未进入计划的探索方向。",
          status: "draft",
          updatedAt: "2026-12-20T10:00:00.000Z",
          experiments: [],
        },
        {
          roundId: LONG_ROUND_ID,
          title: "稳定性执行轮次",
          objective: "执行稳定性对照并保留完整复核结论。",
          status: "running",
          updatedAt: "2026-12-24T10:00:00.000Z",
          experiments: [
            {
              experimentId: LONG_EXPERIMENT_ID,
              title: "指纹对照实验",
              status: "reviewing",
              reviewSummary: LONG_CONCLUSION,
            },
            {
              experimentId: "experiment-running-secondary",
              title: "温湿度扰动实验",
              status: "running",
              reviewSummary: "短结论：扰动仍在采集。",
            },
          ],
        },
        {
          roundId: "round-closed-20261219",
          title: "停止的旧方案",
          objective: "保留已停止方案的历史记录。",
          status: "closed",
          updatedAt: "2026-12-19T10:00:00.000Z",
          experiments: [
            {
              experimentId: "experiment-closed",
              title: "旧方案复测",
              status: "rejected",
              reviewSummary: "已关闭，不再继续。",
            },
          ],
        },
        {
          roundId: "round-reviewing-20261223",
          title: "机制复核轮次",
          objective: "复核关键证据与反证。",
          status: "reviewing",
          updatedAt: "2026-12-23T10:00:00.000Z",
          experiments: [
            {
              experimentId: "experiment-review-1",
              title: "盲法复算",
              status: "awaiting_review",
              reviewSummary: "等待独立复核。",
            },
          ],
        },
        {
          roundId: "round-ready-20261222",
          title: "基线参数规划",
          objective: "整理下一轮实验的基线参数。",
          status: "ready",
          updatedAt: "2026-12-22T10:00:00.000Z",
          experiments: [
            {
              experimentId: "experiment-plan-1",
              title: "参数预演",
              status: "approved",
              reviewSummary: "",
            },
          ],
        },
      ],
    },
  ],
};

const EXPECTED_INTERACTIVE_ROUND_ORDER = [
  LONG_ROUND_ID,
  "round-reviewing-20261223",
  "round-ready-20261222",
  "round-completed-20261221",
  "round-draft-20261220",
  "round-closed-20261219",
];

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

async function selectTab(host: HTMLElement, label: string) {
  const tab = Array.from(host.querySelectorAll<HTMLButtonElement>('[role="tab"]'))
    .find((item) => item.textContent?.trim() === label);
  expect(tab).toBeTruthy();
  await act(async () => {
    tab?.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, button: 0 }));
    await Promise.resolve();
  });
}

async function waitFor(predicate: () => boolean, timeoutMs = 2_000) {
  const startedAt = Date.now();
  while (!predicate()) {
    if (Date.now() - startedAt > timeoutMs) {
      throw new Error("Timed out waiting for rendered state");
    }
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

function renderedRoundIds() {
  return Array.from(host?.querySelectorAll<HTMLElement>('[data-testid="research-ledger-round"]') ?? [])
    .map((item) => item.getAttribute("data-round-id"));
}

function renderedExperimentIds() {
  return Array.from(host?.querySelectorAll<HTMLElement>('[data-testid="research-ledger-experiment"]') ?? [])
    .map((item) => item.getAttribute("data-experiment-id"));
}

async function clickControl(testId: string) {
  const control = host?.querySelector<HTMLElement>(`[data-testid="${testId}"]`);
  expect(control).toBeTruthy();
  await act(async () => {
    control?.click();
    await Promise.resolve();
  });
}

async function setSearchQuery(value: string) {
  const input = host?.querySelector<HTMLInputElement>('[data-testid="research-ledger-search"]');
  expect(input).toBeTruthy();
  await act(async () => {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    setter.call(input, value);
    input?.dispatchEvent(new Event("input", { bubbles: true }));
    await Promise.resolve();
  });
}

let host: HTMLDivElement | null = null;
let root: Root | null = null;
let queryClient: QueryClient | null = null;

function mount(element: React.ReactNode, client = new QueryClient({
  defaultOptions: { queries: { retry: false } },
})) {
  queryClient = client;
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  return act(async () => {
    root?.render(<QueryClientProvider client={client}>{element}</QueryClientProvider>);
  });
}

beforeEach(() => {
  getTeamResearchLedgerWorkflow.mockReset();
  getTeamResearchHandoff.mockReset().mockResolvedValue({ stage: "unbound" });
  copyHandoff.mockReset();
  findEvidence.mockReset().mockResolvedValue({
    teamId: "team-alpha", hasMore: false, items: [{
      project: "自动归档项目", roundId: "round-late", roundTitle: "R401", title: "温度",
      experimentId: "exp-late", status: "rejected", roundStatus: "completed",
      updatedAt: "2026-12-26", summary: "样本不足", objective: "校准",
      planned: 2, decided: 1, entries: 0, conflicting: true,
    }],
  });
  getTeamResearchHistory.mockReset();
  getTeamResearchHistoryRuns.mockReset();
  getTeamResearchRoundPackage.mockReset();
  isTeamRoundPackageNotFoundError.mockReset();
  isTeamRoundPackageNotFoundError.mockReturnValue(false);
});

afterEach(() => {
  if (root) {
    act(() => root?.unmount());
  }
  host?.remove();
  queryClient?.clear();
  host = null;
  root = null;
  queryClient = null;
  vi.useRealTimers();
});

describe("TeamResearchLedger", () => {
  const automation = {
    teamId: ledgerPayload.teamId, roundId: "round-01", nextRoundId: "round-02", stage: "drafted",
    updatedAt: "2026-12-24T09:15:00Z", knowledgeId: "kitem-123456abcdef", completedLanes: 1, totalLanes: 1,
  };
  const current = ledgerPayload.projects[0].rounds[0];
  const next = { ...current, roundId: "round-02", title: "新对照", status: "draft", objective: "检查顺序", experiments: [] };
  const handoff = {
    ...automation, current, next, warnings: [], truncated: false, experiments: current.experiments,
    package: { available: true, entries: 12, references: 1, logs: 1, checkpoints: 1 },
  };
  it("shows live research on the discussion page and opens this team's review queue", async () => {
    const run = { ...automation, stage: "review_ready", knowledgeId: "", nextRoundId: "" };
    getTeamResearchHandoff.mockResolvedValue({ ...handoff, ...run, next: null });
    getTeamResearchLedgerWorkflow.mockResolvedValue({ ...ledgerPayload, automation: run,
      projects: [{ ...ledgerPayload.projects[0], rounds: [{ ...current, status: "running" }] }],
    });
    await mountHome("/teams?teamId=team-alpha");
    await waitFor(() => Boolean(host?.querySelector('[data-testid="research-progress"]')));
    const row = host!.querySelector('[data-testid="research-progress"]')!;
    expect(row.textContent).toContain("待验收");
    expect(row.textContent).toContain(current.title);
    expect(getTeamResearchLedgerWorkflow).not.toHaveBeenCalled();
    await act(async () => { row.querySelector("button")!.click(); });
    await waitFor(() => Boolean(host?.querySelector('[data-testid="research-ledger-project"]')));
    expect(host?.querySelector('[data-testid="research-ledger-filter-count-running"]')?.textContent).toBe("0");
    expect(host?.querySelector('[data-testid="research-ledger-filter-count-reviewing"]')?.textContent).toBe("1");
    expect(host?.querySelector('[data-testid="research-progress"]')).toBeNull();
  });

  it("opens the existing autonomous experiment panel from ledger controls", async () => {
    getTeamResearchLedgerWorkflow.mockResolvedValue(ledgerPayload);
    await mountHome("/teams?teamId=team-alpha&teamView=research&researchPanel=controls");
    await waitFor(() => Boolean(host?.querySelector('[data-testid="research-ledger-project"]')));
    const button = [...host!.querySelectorAll("button")].find((el) => el.textContent?.trim() === "自主科研");
    expect(button).toBeTruthy();
    await act(async () => button?.click());
    await waitFor(() => [...host!.querySelectorAll("button")].some((el) => el.textContent?.trim() === "预览方案"));
    expect(host?.querySelector('[data-testid="team-research-ledger"]')).toBeNull();
  });

  it("does not expose cross-team progress and flags stale handoffs", async () => {
    getTeamResearchHandoff.mockResolvedValue({ ...handoff, warnings: ["AUTOMATION_STALE"] });
    await mountHome("/teams?teamId=team-alpha");
    await waitFor(() => Boolean(host?.querySelector('[data-testid="research-progress"]')));
    expect(host?.querySelector('[data-testid="research-progress"]')?.textContent).toContain("交接待同步");
    getTeamResearchHandoff.mockResolvedValue({ ...handoff, teamId: "foreign" });
    await act(async () => { await queryClient?.invalidateQueries({ queryKey: ["teams", "team-alpha", "current-research-progress"] }); });
    await waitFor(() => !host?.querySelector('[data-testid="research-progress"]'));
  });

  async function mountForHandoff() {
    getTeamResearchLedgerWorkflow.mockResolvedValue({ ...ledgerPayload, automation,
      projects: [{ ...ledgerPayload.projects[0], rounds: [next, current] }],
    });
    await mount(<TeamResearchLedger teamId="team-alpha" lang="zh" active />);
    await waitFor(() => Boolean(host?.querySelector('[data-testid="research-handoff-toggle"]')));
    expect(getTeamResearchHandoff).not.toHaveBeenCalled();
    await clickControl("research-handoff-toggle");
  }

  it("loads the handoff on demand, copies the verified summary and labels the draft", async () => {
    getTeamResearchHandoff.mockResolvedValue({ ...handoff, warnings: ["TEXT_TRUNCATED"], truncated: true });
    copyHandoff.mockResolvedValue(true);
    await mountForHandoff();
    const panel = () => host?.querySelector('[data-testid="research-handoff"]');
    await waitFor(() => Boolean(panel()));
    expect(panel()?.textContent).toContain("新对照 · 草稿");
    expect(panel()?.textContent).toContain("实验包 12 项");
    await clickControl("research-handoff-copy");
    const packet = copyHandoff.mock.calls[0][0];
    for (const text of ["team-alpha", "round-01", "exp-001", "round-02", "新对照 · 草稿", "检查顺序", "长文本已节选"]) {
      expect(packet).toContain(text);
    }
    expect(panel()?.textContent).toContain("已复制");
    await clickControl("research-handoff-toggle");
    expect(panel()).toBeNull();
  });

  it.each([
    { teamId: "other" }, { next: { ...next, roundId: "other" } },
    { current: { ...current, status: "running" } }, { updatedAt: "2020-01-01T00:00:00Z" },
    { next: null }, { experiments: [] },
    { experiments: [{ ...current.experiments[0], experimentId: "other" }] },
  ])("withholds cross-team or stale handoff %j", async (patch) => {
    getTeamResearchHandoff.mockResolvedValue({ ...handoff, ...patch });
    await mountForHandoff();
    await waitFor(() => Boolean(host?.textContent?.includes("交接资料暂不可用")));
    expect(host?.querySelector('[data-testid="research-handoff-copy"]')).toBeNull();
    expect(copyHandoff).not.toHaveBeenCalled();
  });

  it("links the verified workflow to its real round and ignores another team", async () => {
    const automation = {
      teamId: ledgerPayload.teamId, roundId: "round-01", nextRoundId: "", stage: "review_ready",
      updatedAt: "2026-12-24T08:15:00Z", knowledgeId: "", completedLanes: 2, totalLanes: 2,
    };
    getTeamResearchLedgerWorkflow.mockResolvedValueOnce({ ...ledgerPayload, automation })
      .mockResolvedValue({ ...ledgerPayload, automation: { ...automation, teamId: "other" } });
    await mount(<TeamResearchLedger teamId="team-alpha" lang="zh" active />);
    const getFlow = () => host?.querySelector('[data-testid="research-automation"]');
    await waitFor(() => Boolean(getFlow()));
    expect(getFlow()?.textContent).toContain("已回收 2/2");
    await act(async () => { getFlow()?.querySelector("button")?.click(); });
    expect(host?.querySelector("input")?.value).toBe("round-01");
    await act(async () => { host?.querySelector<HTMLButtonElement>('[aria-label="刷新科研账本"]')?.click(); });
    await waitFor(() => !getFlow());
    expect(getFlow()).toBeNull();
  });

  it("renders projects, planned objectives, rounds, experiments, conclusions, R4 and sync state", async () => {
    getTeamResearchLedgerWorkflow.mockResolvedValue(ledgerPayload);
    await mount(<TeamResearchLedger teamId="team-alpha" lang="zh" active />);
    await waitFor(() => Boolean(host?.querySelector('[data-testid="research-ledger-project"]')));

    expect(host?.querySelector('[data-testid="team-research-ledger"]')?.getAttribute("data-team-id")).toBe("team-alpha");
    const r4Status = host?.querySelector('[data-testid="research-ledger-r4-status"]');
    expect(r4Status?.textContent).toBe("R4 已启用 · CPU 验证");
    expect(r4Status?.getAttribute("title")).toBe("R4 使用 CPU 验证运行时，不调度 GPU");
    expect(host?.querySelector('[data-testid="research-ledger-sync-status"]')?.textContent).toBe("已同步");
    expect(host?.textContent).toContain("材料发现规划");
    expect(host?.textContent).toContain("候选筛选");
    expect(host?.textContent).toContain("筛选高稳定性候选材料");
    expect(host?.textContent).toContain("对照实验");
    expect(host?.textContent).toContain("首批结果支持继续扩大样本。");
    expect(host?.textContent).toContain("进行中");
    expect(host?.querySelector("time")?.getAttribute("dateTime")).toBe("2026-12-24T08:15:00.000Z");
    expect(host?.querySelector("iframe")).toBeNull();

    const updated: TeamResearchLedgerWorkflow = {
      ...ledgerPayload,
      projects: [{ ...ledgerPayload.projects[0], title: "刷新后的规划" }],
    };
    getTeamResearchLedgerWorkflow.mockResolvedValueOnce(updated);
    const refresh = host?.querySelector<HTMLButtonElement>('button[aria-label="刷新科研账本"]');
    expect(refresh).toBeTruthy();
    await act(async () => {
      refresh?.click();
    });
    await waitFor(() => Boolean(host?.textContent?.includes("刷新后的规划")));
    expect(getTeamResearchLedgerWorkflow).toHaveBeenCalledTimes(2);
  });

  it("filters rounds by status with counts and keeps the newest round first without mutating ledger history", async () => {
    const originalRoundOrder = interactiveLedgerPayload.projects[0].rounds.map((round) => round.roundId);
    getTeamResearchLedgerWorkflow.mockResolvedValue(interactiveLedgerPayload);
    await mount(<TeamResearchLedger teamId="team-alpha" lang="zh" active />);
    await waitFor(() => renderedRoundIds().length === 6);

    expect(renderedRoundIds()).toEqual(EXPECTED_INTERACTIVE_ROUND_ORDER);
    const filters: Array<[string, string, string]> = [
      ["all", "全部", "6"],
      ["planned", "待计划", "2"],
      ["running", "执行中", "1"],
      ["reviewing", "待复核", "1"],
      ["ended", "已结束", "2"],
    ];
    for (const [id, label, count] of filters) {
      const button = host?.querySelector<HTMLButtonElement>(`[data-testid="research-ledger-filter-${id}"]`);
      expect(button?.textContent).toContain(label);
      expect(button?.getAttribute("aria-pressed")).toBe(id === "all" ? "true" : "false");
      expect(host?.querySelector(`[data-testid="research-ledger-filter-count-${id}"]`)?.textContent).toBe(count);
    }

    await clickControl("research-ledger-filter-planned");
    expect(host?.querySelector('[data-testid="research-ledger-filter-planned"]')?.getAttribute("aria-pressed")).toBe("true");
    expect(renderedRoundIds()).toEqual(["round-ready-20261222", "round-draft-20261220"]);
    expect(host?.querySelector('[data-testid="research-ledger-result-count"]')?.textContent).toContain("当前显示 2 / 6 个轮次");

    await clickControl("research-ledger-filter-running");
    expect(renderedRoundIds()).toEqual([LONG_ROUND_ID]);
    expect(host?.querySelector('[data-testid="research-ledger-result-count"]')?.textContent).toContain("当前显示 1 / 6 个轮次");

    await clickControl("research-ledger-filter-reviewing");
    expect(renderedRoundIds()).toEqual(["round-reviewing-20261223"]);

    await clickControl("research-ledger-filter-ended");
    expect(renderedRoundIds()).toEqual(["round-completed-20261221", "round-closed-20261219"]);

    await clickControl("research-ledger-filter-all");
    expect(host?.querySelector('[data-testid="research-ledger-filter-all"]')?.getAttribute("aria-pressed")).toBe("true");
    expect(host?.querySelector('[data-testid="research-ledger-result-count"]')).toBeNull();
    expect(renderedRoundIds()).toEqual(EXPECTED_INTERACTIVE_ROUND_ORDER);
    expect(interactiveLedgerPayload.projects[0].rounds.map((round) => round.roundId)).toEqual(originalRoundOrder);
  });

  it("opens history evidence and toggles a record with accessible VButton controls", async () => {
    getTeamResearchLedgerWorkflow.mockResolvedValue(ledgerPayload);
    getTeamResearchHistory.mockResolvedValue({
      teamId: "team-alpha",
      records: [
        {
          number: 7,
          title: "历史核验记录",
          summary: "历史核验摘要",
          level: "indexed",
          source: "ledger",
          roundIds: ["round-01"],
          runs: 0,
          files: 0,
          checkpoints: 0,
          logs: 0,
        },
      ],
    });
    await mount(<TeamResearchLedger teamId="team-alpha" lang="zh" active />);
    await waitFor(() => Boolean(host?.querySelector('[data-testid="research-history"]')));

    const open = host?.querySelector<HTMLButtonElement>(
      '[data-testid="research-history"] button[aria-expanded="false"]',
    );
    expect(open?.textContent).toContain("历史实验目录");
    await act(async () => {
      open?.click();
      await Promise.resolve();
    });
    await waitFor(() => Boolean(host?.querySelector('[data-history-round="7"]')));
    await waitFor(() => Boolean(host?.textContent?.includes("自动归档项目")));
    expect(host?.textContent).toContain("同项目同名实验结论不同");

    const row = host?.querySelector<HTMLButtonElement>('[data-history-round="7"] > button');
    expect(row?.getAttribute("aria-expanded")).toBe("false");
    await act(async () => {
      row?.click();
      await Promise.resolve();
    });
    expect(row?.getAttribute("aria-expanded")).toBe("true");
    expect(host?.querySelector('[data-history-round="7"]')?.textContent).toContain("历史核验摘要");
  });

  it("loads the archive on demand and drafts a review without creating work", async () => {
    getTeamResearchLedgerWorkflow.mockResolvedValue(ledgerPayload);
    await mount(<TeamResearchLedger teamId="team-alpha" lang="zh" active />);
    const button = (label: string) => Array.from(host!.querySelectorAll("button"))
      .find(node => node.textContent?.trim() === label);
    await waitFor(() => Boolean(button("科研证据归档")));
    expect(findEvidence).not.toHaveBeenCalled();
    await act(async () => { button("科研证据归档")!.click(); });
    await waitFor(() => Boolean(button("拟下一轮")));
    expect(host?.textContent).toContain("已决 / 计划 1 / 2");
    await act(async () => { button("拟下一轮")!.click(); });
    const draft = host?.querySelector<HTMLTextAreaElement>('textarea[aria-label="下一轮草稿"]');
    expect(draft?.value).toContain("样本不足");
    expect(draft?.value).toContain("驳回原因");
    expect(draft?.value).toContain("补齐");
    expect(findEvidence).toHaveBeenCalledTimes(1);
  });

  it("searches rounds, experiments and conclusions while folding long ids and explanations by default", async () => {
    expect(LONG_CONCLUSION.length).toBeGreaterThan(TEAM_RESEARCH_LEDGER_LONG_TEXT_LIMIT);
    getTeamResearchLedgerWorkflow.mockResolvedValue(interactiveLedgerPayload);
    await mount(<TeamResearchLedger teamId="team-alpha" lang="zh" active />);
    await waitFor(() => renderedRoundIds().length === 6);

    const longId = host?.querySelector<HTMLDetailsElement>('details[data-testid="research-ledger-long-id"]');
    expect(longId?.hasAttribute("open")).toBe(false);
    const summary = longId?.querySelector("summary");
    expect(summary?.textContent).toContain("…");
    expect(summary?.textContent).toContain(LONG_ROUND_ID.slice(0, 10));
    expect(summary?.textContent).toContain(LONG_ROUND_ID.slice(-4));
    expect(summary?.textContent).not.toContain(LONG_ROUND_ID);
    const idCodes = longId?.querySelectorAll("code");
    expect(idCodes).toHaveLength(2);
    expect(idCodes?.[1]?.textContent).toBe(LONG_ROUND_ID);

    const conclusion = host?.querySelector<HTMLElement>(
      `[data-experiment-id="${LONG_EXPERIMENT_ID}"] [data-testid="research-ledger-conclusion"]`,
    );
    expect(conclusion?.getAttribute("data-expanded")).toBe("false");
    const toggle = conclusion?.querySelector<HTMLButtonElement>("button");
    expect(toggle?.getAttribute("aria-expanded")).toBe("false");
    await act(async () => {
      toggle?.click();
      await Promise.resolve();
    });
    expect(conclusion?.getAttribute("data-expanded")).toBe("true");
    expect(toggle?.getAttribute("aria-expanded")).toBe("true");
    expect(toggle?.textContent).toBe("收起全文");
    await act(async () => {
      toggle?.click();
      await Promise.resolve();
    });
    expect(conclusion?.getAttribute("data-expanded")).toBe("false");

    await setSearchQuery("指纹对照实验");
    expect(renderedRoundIds()).toEqual([LONG_ROUND_ID]);
    expect(renderedExperimentIds()).toEqual([LONG_EXPERIMENT_ID]);
    expect(host?.querySelector('[data-testid="research-ledger-result-count"]')?.textContent).toContain("当前显示 1 / 6 个轮次");
    expect(host?.querySelector('[data-testid="research-ledger-filter-count-all"]')?.textContent).toBe("6");

    await setSearchQuery("机制复核轮次");
    expect(renderedRoundIds()).toEqual(["round-reviewing-20261223"]);
    expect(renderedExperimentIds()).toEqual(["experiment-review-1"]);

    await setSearchQuery("ZETA-917");
    expect(renderedRoundIds()).toEqual([LONG_ROUND_ID]);
    expect(renderedExperimentIds()).toEqual([LONG_EXPERIMENT_ID]);
    const matchedConclusion = host?.querySelector<HTMLElement>(
      `[data-experiment-id="${LONG_EXPERIMENT_ID}"] [data-testid="research-ledger-conclusion"]`,
    );
    expect(matchedConclusion?.getAttribute("data-expanded")).toBe("true");
    expect(matchedConclusion?.querySelector("button")).toBeNull();
    expect(matchedConclusion?.textContent).toContain(LONG_CONCLUSION);

    const clearSearch = host?.querySelector<HTMLButtonElement>('button[aria-label="清除科研账本查找"]');
    expect(clearSearch).toBeTruthy();
    await act(async () => {
      clearSearch?.click();
      await Promise.resolve();
    });
    expect(host?.querySelector<HTMLInputElement>('[data-testid="research-ledger-search"]')?.value).toBe("");
    expect(renderedRoundIds()).toEqual(EXPECTED_INTERACTIVE_ROUND_ORDER);

    await clickControl("research-ledger-filter-ended");
    expect(renderedRoundIds()).toEqual(["round-completed-20261221", "round-closed-20261219"]);
    await setSearchQuery("指纹对照实验");
    expect(renderedRoundIds()).toEqual([]);
    expect(host?.querySelector('[data-testid="research-ledger-no-matches"]')?.textContent).toContain("6 个轮次仍完整保留");
    expect(host?.querySelector('[data-testid="research-ledger-filter-count-ended"]')?.textContent).toBe("2");

    await clickControl("research-ledger-clear-filters");
    expect(host?.querySelector('[data-testid="research-ledger-filter-all"]')?.getAttribute("aria-pressed")).toBe("true");
    expect(host?.querySelector<HTMLInputElement>('[data-testid="research-ledger-search"]')?.value).toBe("");
    expect(renderedRoundIds()).toEqual(EXPECTED_INTERACTIVE_ROUND_ORDER);
  });

  it("handles empty and failed states and retries through the manual refresh action", async () => {
    getTeamResearchLedgerWorkflow.mockResolvedValueOnce({
      teamId: "team-empty",
      r4Enabled: false,
      projects: [],
    });
    await mount(<TeamResearchLedger teamId="team-empty" lang="zh" active />);
    await waitFor(() => Boolean(host?.querySelector('[data-testid="research-ledger-empty"]')));
    expect(host?.textContent).toContain("还没有科研账本");
    expect(host?.querySelector('[data-testid="research-ledger-r4-status"]')?.textContent).toBe("R4 未启用");
    expect(host?.querySelectorAll('[data-testid="research-ledger-project"]')).toHaveLength(0);

    act(() => root?.unmount());
    root = null;
    host?.remove();
    host = null;
    queryClient?.clear();
    queryClient = null;

    getTeamResearchLedgerWorkflow.mockReset();
    getTeamResearchLedgerWorkflow
      .mockRejectedValueOnce(new Error("ledger service offline"))
      .mockResolvedValueOnce(ledgerPayload);
    await mount(<TeamResearchLedger teamId="team-alpha" lang="zh" active />);
    await waitFor(() => Boolean(host?.querySelector('[data-testid="research-ledger-error"]')));
    expect(host?.textContent).toContain("科研账本读取失败");
    expect(host?.textContent).toContain("ledger service offline");

    const retry = host?.querySelector<HTMLButtonElement>('button[aria-label="刷新科研账本"]');
    await act(async () => {
      retry?.click();
    });
    await waitFor(() => Boolean(host?.querySelector('[data-testid="research-ledger-project"]')));
    expect(getTeamResearchLedgerWorkflow).toHaveBeenCalledTimes(2);
  });

  it("isolates team caches and rejects a response owned by another team", async () => {
    const alpha = deferred<TeamResearchLedgerWorkflow>();
    const beta = deferred<TeamResearchLedgerWorkflow>();
    getTeamResearchLedgerWorkflow.mockImplementation((teamId: string) =>
      teamId === "team-alpha" ? alpha.promise : beta.promise,
    );
    await mount(<TeamResearchLedger teamId="team-alpha" lang="zh" active />);
    await act(async () => {
      alpha.resolve(ledgerPayload);
      await alpha.promise;
    });
    await waitFor(() => Boolean(host?.textContent?.includes("材料发现规划")));

    await act(async () => {
      root?.render(
        <QueryClientProvider client={queryClient!}>
          <TeamResearchLedger teamId="team-beta" lang="zh" active />
        </QueryClientProvider>,
      );
      await Promise.resolve();
    });
    expect(host?.textContent).not.toContain("材料发现规划");
    expect(getTeamResearchLedgerWorkflow).toHaveBeenLastCalledWith("team-beta", expect.objectContaining({ signal: expect.any(AbortSignal) }));

    await act(async () => {
      beta.resolve({
        teamId: "team-beta",
        r4Enabled: false,
        projects: [{ projectId: "beta-project", title: "团队乙项目", rounds: [] }],
      });
      await beta.promise;
    });
    await waitFor(() => Boolean(host?.textContent?.includes("团队乙项目")));
    expect(host?.textContent).not.toContain("材料发现规划");

    getTeamResearchLedgerWorkflow.mockResolvedValueOnce({
      ...ledgerPayload,
      teamId: "other-team",
      projects: [{ ...ledgerPayload.projects[0], title: "不应展示的其他团队项目" }],
    });
    await act(async () => {
      root?.render(
        <QueryClientProvider client={queryClient!}>
          <TeamResearchLedger teamId="team-gamma" lang="zh" active />
        </QueryClientProvider>,
      );
    });
    await waitFor(() => Boolean(host?.textContent?.includes("账本与当前团队不一致")));
    expect(host?.textContent).not.toContain("不应展示的其他团队项目");
  });

  it("falls back cleanly for empty contract fields", async () => {
    getTeamResearchLedgerWorkflow.mockResolvedValue({
      teamId: "team-empty-fields",
      r4Enabled: false,
      projects: [{
        projectId: "",
        title: "",
        rounds: [{
          roundId: "",
          title: "",
          objective: "",
          status: "",
          updatedAt: "",
          experiments: [{ experimentId: "", title: "", status: "", reviewSummary: "" }],
        }],
      }],
    });
    await mount(<TeamResearchLedger teamId="team-empty-fields" lang="zh" active />);
    await waitFor(() => Boolean(host?.querySelector('[data-testid="research-ledger-experiment"]')));
    expect(host?.textContent).toContain("未命名项目");
    expect(host?.textContent).toContain("未命名轮次");
    expect(host?.textContent).toContain("未命名实验");
    expect(host?.textContent).toContain("未填写规划目标");
    expect(host?.textContent).toContain("暂无结论");
    expect(host?.textContent).toContain("状态未标明");
  });

  it("polls every seven seconds only while the research view is active", async () => {
    vi.useFakeTimers();
    getTeamResearchLedgerWorkflow.mockResolvedValue(ledgerPayload);
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
    queryClient = client;
    const draw = (active: boolean) => (
      <QueryClientProvider client={client}>
        <TeamResearchLedger teamId="team-alpha" lang="zh" active={active} />
      </QueryClientProvider>
    );

    await act(async () => {
      root?.render(draw(false));
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(getTeamResearchLedgerWorkflow).not.toHaveBeenCalled();

    await act(async () => {
      root?.render(draw(true));
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(getTeamResearchLedgerWorkflow).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(TEAM_RESEARCH_LEDGER_POLL_INTERVAL_MS);
    });
    expect(getTeamResearchLedgerWorkflow).toHaveBeenCalledTimes(2);

    await act(async () => {
      root?.render(draw(false));
      await vi.advanceTimersByTimeAsync(0);
    });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(TEAM_RESEARCH_LEDGER_POLL_INTERVAL_MS * 3);
    });
    expect(getTeamResearchLedgerWorkflow).toHaveBeenCalledTimes(2);

    await act(async () => {
      root?.render(draw(true));
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(getTeamResearchLedgerWorkflow).toHaveBeenCalledTimes(3);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(TEAM_RESEARCH_LEDGER_POLL_INTERVAL_MS);
    });
    expect(getTeamResearchLedgerWorkflow).toHaveBeenCalledTimes(4);
  });
});

const team = {
  teamId: "team-alpha",
  name: "星图研究组",
  teamKind: "custom",
  teamSource: "manual",
  linkedChatRoom: { mode: "round_robin", purpose: "discussion" },
  members: [],
} as unknown as Team;

const homeProps: TeamHomeSurfaceProps = {
  lang: "zh",
  selectedTeam: team,
  linkedChatRoomId: "room-alpha",
  linkedRoomDetail: {
    roomId: "room-alpha",
    mode: "round_robin",
    purpose: "discussion",
    rounds: [],
    participants: [],
  } as ChatRoomDetail,
  linkedRoomBusy: false,
  linkedChatRoomPending: false,
  linkedChatRoomError: null,
  latestTeamRound: null,
  teamTaskTopic: "",
  onTeamTaskTopicChange: vi.fn(),
  canStartTeamRound: false,
  startRoundPending: false,
  startRoundError: null,
  onStartTeamRound: vi.fn(),
  stopRoundPending: false,
  stopRoundError: null,
  onStopTeamRound: vi.fn(),
  activeTeamMemberCount: 0,
  teamSyncPending: false,
  onSyncRoom: vi.fn(),
  onOpenOrganization: vi.fn(),
  conversationRequested: true,
  workspace: {
    navigation: <nav>团队导航</nav>,
    teamSwitcher: <span>切换团队</span>,
    toolbar: <button type="button">团队操作</button>,
    canvas: <div data-testid="team-organization-canvas">组织画布</div>,
    inspector: <div>节点详情</div>,
    records: <div data-testid="team-records">团队记录</div>,
    resize: {
      sidebar: { id: "rail", defaultWidth: 220, minWidth: 200, maxWidth: 280 },
      aside: { id: "inspector", defaultWidth: 312, minWidth: 280, maxWidth: 380 },
    },
  },
};

function LocationProbe() {
  return <output data-testid="location">{useLocation().search}</output>;
}

function HistoryControls() {
  const navigate = useNavigate();
  return (
    <div>
      <button type="button" data-testid="history-back" onClick={() => navigate(-1)}>后退</button>
      <button type="button" data-testid="history-forward" onClick={() => navigate(1)}>前进</button>
    </div>
  );
}

function mountHome(initialEntry: string) {
  return mount(
    <MemoryRouter initialEntries={[initialEntry]}>
      <TeamHomeSurface {...homeProps} />
      <LocationProbe />
      <HistoryControls />
    </MemoryRouter>,
  );
}

describe("TeamHomeSurface research tab", () => {
  it("returns from a group discussion to the same team's task home", async () => {
    await mountHome("/teams?teamId=team-alpha&teamConversation=group&room=room-alpha");
    await selectTab(host!, "发起协作");
    const route = host?.querySelector('[data-testid="location"]')?.textContent;
    expect(route).toContain("team=team-alpha");
    expect(route).toContain("teamWorkspace=tasks");
    expect(route).not.toContain("room=");
  });

  it("opens the same team's native workflow workspace", async () => {
    await mountHome("/teams?teamId=team-alpha&teamConversationTeamId=team-alpha&teamConversation=group&room=room-alpha");
    await selectTab(host!, "流程");
    const route = host?.querySelector('[data-testid="location"]')?.textContent;
    expect(route).toContain("team=team-alpha");
    expect(route).toContain("teamWorkspace=flows");
    expect(route).not.toContain("room=room-alpha");
  });

  it("keeps 科研 in the existing VTabs tree, stores it in teamView, and removes the unrelated round form", async () => {
    getTeamResearchLedgerWorkflow.mockResolvedValue(ledgerPayload);
    await mountHome("/teams?teamId=team-alpha&teamConversationTeamId=team-alpha&teamConversation=group&room=room-alpha");

    const labels = Array.from(host!.querySelectorAll<HTMLButtonElement>('[role="tab"]'))
      .map((tab) => tab.textContent?.trim());
    expect(labels).toEqual(["讨论", "任务", "科研", "发起协作", "流程", "记录", "画布"]);
    expect(getTeamResearchLedgerWorkflow).not.toHaveBeenCalled();

    await selectTab(host!, "科研");
    await waitFor(() => Boolean(host?.querySelector('[aria-label="科研账本"]')?.textContent?.includes("材料发现规划")));
    expect(host?.querySelector('[role="tab"][aria-selected="true"]')?.textContent?.trim()).toBe("科研");
    expect(host?.querySelector('[data-testid="location"]')?.textContent).toContain("teamView=research");
    expect(host?.querySelector('[data-testid="location"]')?.textContent).toContain("room=room-alpha");
    expect(host?.querySelector('[data-team-panel="inspector"]')).toBeNull();
    expect(host?.querySelector("form")).toBeNull();

    await selectTab(host!, "任务");
    expect(host?.querySelector('[data-testid="location"]')?.textContent).toContain("teamView=tasks");
    await selectTab(host!, "画布");
    expect(host?.querySelector('[data-testid="team-organization-canvas"]')?.closest('[role="tabpanel"]')?.getAttribute("data-state")).toBe("active");
    await selectTab(host!, "记录");
    expect(host?.querySelector('[data-testid="team-records"]')?.closest('[role="tabpanel"]')?.getAttribute("data-state")).toBe("active");
  });

  it("restores 科研 from a direct URL refresh and tracks back/forward navigation", async () => {
    getTeamResearchLedgerWorkflow.mockResolvedValue(ledgerPayload);
    await mountHome("/teams?teamId=team-alpha&teamView=research");
    await waitFor(() => Boolean(host?.querySelector('[aria-label="科研账本"]')?.textContent?.includes("材料发现规划")));
    expect(host?.querySelector('[role="tab"][aria-selected="true"]')?.textContent?.trim()).toBe("科研");
    const canonical = host?.querySelector('[data-testid="location"]')?.textContent || "";
    expect(canonical).toContain("teamConversationTeamId=team-alpha");
    expect(canonical).toContain("teamConversation=group");
    expect(canonical).toContain("teamView=research");
    expect(canonical).toContain("room=room-alpha");

    await selectTab(host!, "任务");
    expect(host?.querySelector('[data-testid="location"]')?.textContent).toContain("teamView=tasks");

    await act(async () => {
      host?.querySelector<HTMLButtonElement>('[data-testid="history-back"]')?.click();
    });
    await waitFor(() => host?.querySelector('[role="tab"][aria-selected="true"]')?.textContent?.trim() === "科研");
    expect(host?.querySelector('[data-testid="location"]')?.textContent).toContain("teamView=research");
    expect(host?.querySelector('[aria-label="科研总览"]')).toBeTruthy();

    await act(async () => {
      host?.querySelector<HTMLButtonElement>('[data-testid="history-forward"]')?.click();
    });
    await waitFor(() => host?.querySelector('[role="tab"][aria-selected="true"]')?.textContent?.trim() === "任务");
    expect(host?.querySelector('[data-testid="location"]')?.textContent).toContain("teamView=tasks");
  });
});
