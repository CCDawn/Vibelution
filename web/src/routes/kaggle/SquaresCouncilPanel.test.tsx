// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchJson } from "../../api/client";
import { kaggleTeamId, type Competition, type CouncilState, type NativeReceipt, type ResearchState } from "../../api/kaggle";
import { CampaignPanel } from "./KaggleRoute";

vi.mock("../../api/client", () => ({ fetchJson: vi.fn() }));
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const item: Competition = {
  teamId: kaggleTeamId, researchProjectId: "squares", campaignId: "campaign", snapshotId: "snapshot",
  localScoring: true, latest: null,
  snapshot: { slug: "squares-in-squares", url: "https://www.kaggle.com/competitions/squares-in-squares" },
};
const base: ResearchState = {
  runId: "native-run", status: "idle", revision: 1, thinking: false, history: [], pending: null, leadModel: "local-model",
};
const adaptive = { trials: 1, repeats: 0, validHypotheses: 2, verified: 1, gain: 0.25, cpuSeconds: 29, gainPerCpuSecond: 0.25 / 29 };
const council: CouncilState = {
  phase: "fixed",
  metrics: { adaptive, fixed: { ...adaptive, trials: 0, gain: 0, cpuSeconds: 0, gainPerCpuSecond: null } },
  rounds: [{
    round: 1, route: "move-edges", fixedRoute: "grid",
    answers: {
      method: { route: "move-edges", hypothesis: "边缘空隙能缩小", falsifier: "边长不降" },
      engineer: { route: "rotate-corners", hypothesis: "旋转降低外接边长", falsifier: "角落发生重叠" },
      critic: { counterexample: "角落接触可能锁死", challenge: "B", test: "检查接触边" },
      reviewer: { verdict: "A", reason: "旋转不满足间距约束", test: "复算最小间距" },
      lead: { choice: "A", reason: "优先检查边缘空隙", nextIfWin: "扩展到邻题", nextIfLoss: "缩小步长" },
    },
    adaptive: { score: 9.75, delta: -0.25, outcome: "gain", verificationRunId: "verify-id" },
    lesson: "保留缩小空隙的约束",
  }],
};
let host: HTMLDivElement;
let root: Root;
let client: QueryClient;
let state: ResearchState;

async function render(competition = item) {
  await act(async () => root.render(
    <QueryClientProvider client={client}><CampaignPanel item={competition} zh /></QueryClientProvider>,
  ));
  await act(async () => { await vi.advanceTimersByTimeAsync(20); });
}
async function press(label: string) {
  const button = [...host.querySelectorAll("button")].find(element => element.textContent?.trim() === label);
  if (!button) throw new Error("Missing button " + label);
  await act(async () => {
    button.click();
    await vi.advanceTimersByTimeAsync(20);
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("React", React);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  state = base;
  vi.mocked(fetchJson).mockImplementation(async (url, options) => {
    if (String(url).includes("/research/layout?")) {
      const puzzle = Number(new URL(String(url), "http://localhost").searchParams.get("puzzle")) || 5;
      return { puzzle, focus: 5, gap: 0.1,
        adaptive: { side: null, poses: [], covered: 1 },
        fixed: { side: 3, poses: Array.from({length:puzzle},()=>[0,0,0]), covered: 2 },
      };
    }
    if (String(url).includes("/submissions")) return { configured: false, records: [] };
    if (options?.method === "POST") {
      const { action } = JSON.parse(String(options.body));
      const status = action === "pause" ? "paused" : action === "stop" ? "stopped" : "running";
      state = { ...state, status, revision: state.revision + 1, council: action === "start_team" ? council : state.council };
    }
    return state;
  });
});

afterEach(async () => {
  await act(async () => root.unmount());
  client.clear();
  host.remove();
  vi.resetAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function commands() {
  return vi.mocked(fetchJson).mock.calls
    .filter(([, options]) => options?.method === "POST")
    .map(([, options]) => JSON.parse(String(options?.body)));
}

describe("Squares team experiment", () => {
  it("prioritizes team start and keeps existing controls against the latest revision", async () => {
    await render();
    expect(host.querySelector("button")?.textContent?.trim()).toBe("开始团队实验");
    expect(host.textContent).toContain("20 次模型调用");
    expect(host.textContent).toContain("负责人单独实验：");
    expect(host.textContent).toContain("4 次模型决策");
    expect(host.textContent).not.toContain("0 / 4");
    await press("开始团队实验");
    expect(commands()[0]).toMatchObject({
      teamId: item.teamId, researchProjectId: item.researchProjectId, snapshotId: item.snapshotId,
      action: "start_team", expectedRevision: 1, key: expect.any(String),
    });
    await press("暂停");
    expect(host.textContent).toContain("固定策略 · grid已暂停");
    await press("恢复");
    await press("停止");
    expect(commands().map(({ action, expectedRevision }) => [action, expectedRevision]))
      .toEqual([["start_team", 1], ["pause", 2], ["resume", 3], ["stop", 4]]);
  });

  it("renders a running pair, independent answers and metrics, then refreshes the fixed result", async () => {
    state = { ...base, status: "running", council: { ...council, phase: "fixed" } };
    await render();
    const round = host.querySelector('section[aria-label="第 1 轮"]');
    expect(round?.querySelector("details")?.open).toBe(true);
    for (const message of [
      "方法研究员 · 已完成", "实验工程师 · 已完成", "质疑者 · 已完成", "独立评审员 · 已完成", "科研负责人 · 已完成",
      "边缘空隙能缩小", "旋转降低外接边长", "角落接触可能锁死", "旋转不满足间距约束", "优先检查边缘空隙",
      "9.750000000000", "verify-id", "固定策略 · grid运行中", "保留缩小空隙的约束",
    ]) expect(round?.textContent).toContain(message);
    expect(host.textContent).toContain("每 CPU 秒收益");
    state = { ...state, status: "completed", council: {
      ...council, phase: "done",
      rounds: [{ ...council.rounds[0], fixed: { score: null, delta: null, outcome: "failed", failure: "invalid_output" } }],
    } };
    await press("刷新状态");
    expect(host.textContent).toContain("固定策略 · grid失败");
    expect(host.textContent).toContain("候选不合规，未计分");
    expect(commands()).toEqual([]);
  });

  it("uses the current member’s model and sums token receipts across the team", async () => {
    const decision: NativeReceipt = {
      taskId: "review", agentId: "reviewer", sessionId: "s", turnId: "t", round: 1,
      modelId: "active-model", status: "reserved", role: "reviewer",
    };
    state = { ...base, status: "running", nativeDecision: decision, council: { ...council, phase: "reviewer" },
      nativeReceipts: [
        { ...decision, taskId: "method", role: "method", modelId: "past-model", inputTokens: 100, outputTokens: 25 },
        { ...decision, taskId: "critic", role: "critic", modelId: "past-model", inputTokens: 200, outputTokens: 50 },
      ],
    };
    await render();
    expect(host.textContent).toContain("当前模型独立评审员 · active-model");
    expect(host.textContent).toContain("已记录 tokens375");
    expect(host.textContent).toContain("输入 / 输出300 / 75");
    expect(host.textContent).toContain("有用量待核对");
    expect(host.textContent).toContain("团队模型调用0 / 20");
    state = { ...state, nativeDecision: null, nativeReceipts: [
      ...state.nativeReceipts!, { ...decision, status: "completed", inputTokens: 20, outputTokens: 5 },
    ] };
    await press("刷新状态");
    expect(host.textContent).toContain("最近模型独立评审员 · active-model");
    expect(host.textContent).toContain("已记录 tokens400");
    expect(host.textContent).not.toContain("有用量待核对");
  });

  it("shows the reason when independent review rules out both plans", async () => {
    const answers = {
      ...council.rounds[0].answers,
      reviewer: { verdict: "neither" as const, reason: "两条路线都违反约束", test: "复算接触边" },
      lead: { choice: "stop" as const, reason: "没有通过复核的方案", nextIfWin: "", nextIfLoss: "" },
    };
    state = { ...base, status: "completed", council: {
      ...council, phase: "done", rounds: [{ round: 1, answers, fixedRoute: "grid" }],
    } };
    await render();
    const details = host.querySelector("details");
    expect(details?.open).toBe(false);
    await act(async () => details?.querySelector("summary")?.click());
    expect(details?.open).toBe(true);
    for (const message of ["均否决", "两条路线都违反约束", "没有通过复核的方案", "未完成"]) {
      expect(host.textContent).toContain(message);
    }
    expect(commands()).toEqual([]);
  });

  it("tracks agent output, retries, round selection and puzzle reads without dispatch", async () => {
    const attempt: NativeReceipt = {
      taskId: "first", agentId: "a", sessionId: "s1", turnId: "t", round: 1,
      modelId: "test-flash", status: "failed", role: "engineer", inputTokens: 5, outputTokens: 2,
    };
    state = { ...base, status: "running", baseline: {score:10}, nativeReceipts: [
      attempt, {...attempt, taskId:"second", status:"completed"},
    ], council: {...council, phase:"critic", rounds:[
      {...council.rounds[0], fixed:{score:9.6,delta:-0.4,outcome:"gain",verificationRunId:"check"}},
      {round:2, answers:{method:council.rounds[0].answers.method, engineer:council.rounds[0].answers.engineer}},
    ]}};
    await render();
    expect(host.textContent).toContain("2 / 5 已完成");
    expect(host.textContent).toContain("进行中");
    expect(host.querySelector('svg[aria-label="各轮得分对比"]')).not.toBeNull();
    expect(vi.mocked(fetchJson).mock.calls.some(([path])=>String(path).includes("/research/layout"))).toBe(false);
    await press("第 1 轮");
    await act(async()=>{ await vi.advanceTimersByTimeAsync(30); });
    expect(host.textContent).toContain("未生成布局");
    expect(host.querySelectorAll('svg[aria-label="固定对照 #5"] rect')).toHaveLength(6);
    await press("实验工程师");
    expect(host.textContent).toContain("重试 1 次");
    expect(host.textContent).toContain("test-flash · 2 次调用 · 14");
    await press("#10");
    await act(async()=>{ await vi.advanceTimersByTimeAsync(30); });
    expect(host.querySelectorAll('svg[aria-label="固定对照 #10"] rect')).toHaveLength(11);
    await press("跟随最新一轮");
    expect(host.textContent).toContain("2 / 5 已完成");
    expect(commands()).toEqual([]);
  });

  it("starts the existing solo mode with the original action", async () => {
    await render();
    await press("负责人单独实验");
    expect(commands()[0].action).toBe("start");
    expect(host.querySelector('[aria-label="配对策略比较"]')).toBeNull();
  });

  it.each([
    { ...item, teamId: "legacy-team" },
    { ...item, snapshot: { ...item.snapshot, slug: "another-competition" } },
  ])("limits the team entry to the native Squares campaign", async competition => {
    await render(competition);
    expect(host.textContent).not.toContain("开始团队实验");
    expect(host.textContent).toContain("开始 3 轮实验");
  });
});
