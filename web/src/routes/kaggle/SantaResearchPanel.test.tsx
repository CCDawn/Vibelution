// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fetchJson } from "../../api/client";
import { type Competition, type SantaData, type SantaResearch } from "../../api/kaggle";
import { santaMembers } from "./SantaResearchPanel";
import { SantaDataPanel } from "./SantaDataPanel";

vi.mock("../../api/client", () => ({ fetchJson: vi.fn() }));

const item: Competition = {
  teamId: "kaggle-research", researchProjectId: "santa", campaignId: "campaign/id", snapshotId: "snapshot",
  localScoring: false, latest: null, snapshot: { slug: "santa-2026", url: "https://example.invalid" },
};
const path = "/api/kaggle/campaigns/campaign%2Fid/santa-research";
const scope = { teamId: item.teamId, researchProjectId: item.researchProjectId, snapshotId: item.snapshotId };
const idle: SantaResearch = {
  status: "idle", runId: null, source: null, model: "local-model",
  phase: "preparing", round: 0, roundLimit: 3, calls: 0, callLimit: 15, rows: 0,
  baseline: null, best: null, bronze: 230, bronzeAt: "2026-12-28T00:00:00Z",
  submissionEligible: false, reason: null, agents: [], rounds: [],
};
const awaiting: SantaData = { status: "idle", reason: null, dataset: null, deadlineAt: null, updatedAt: null };
const verified: SantaData = {
  ...awaiting, status: "verified",
  dataset: { rows: 100, practice: 10, sampleScore: 320, verifiedAt: idle.bronzeAt, archiveSha256: "hash", contract: "c".repeat(64) },
};

let host: HTMLDivElement;
let root: Root;
let client: QueryClient;
let research: SantaResearch;
let data: SantaData;
let researchAvailable: boolean;

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("React", React);
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  research = idle;
  data = awaiting;
  researchAvailable = true;
  vi.mocked(fetchJson).mockImplementation(async (url, options) => {
    if (String(url).includes("/santa-data")) {
      if (options?.method === "POST") data = verified;
      return data;
    }
    if (!String(url).startsWith(path)) throw new Error(`Unexpected API ${url}`);
    if (!researchAvailable) throw new Error("Experiment API unavailable");
    if (options?.method !== "POST") return research;
    const { action } = JSON.parse(String(options.body));
    if (action === "stop") {
      research = { ...research, status: "stopping" };
    } else {
      const proxy = action === "start_proxy";
      research = {
        ...idle, status: "running", runId: "run-1", source: proxy ? "proxy" : "dataset",
        rows: proxy ? 1000 : 100, round: 1, baseline: 320, best: 320,
      };
    }
    return research;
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

async function render() {
  await act(async () => root.render(
    <QueryClientProvider client={client}><SantaDataPanel item={item} zh /></QueryClientProvider>,
  ));
  await advance();
}

async function advance(ms = 20) {
  await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
}

function button(label: string) {
  const match = [...host.querySelectorAll("button")].find(element => element.textContent?.trim() === label);
  if (!match) throw new Error(`Missing button ${label}`);
  return match;
}

async function press(label: string) {
  await act(async () => {
    button(label).click();
    await vi.advanceTimersByTimeAsync(20);
  });
}

function posts() {
  return vi.mocked(fetchJson).mock.calls.flatMap(([url, options]) =>
    options?.method === "POST" ? [[url, JSON.parse(String(options.body))]] : []);
}

describe("Santa I5 team experiment", () => {
  it("keeps scout evidence, adaptation and objections distinct in the round details", async () => {
    research = { ...idle, runId: "run-4", status: "completed", phase: "done", source: "dataset",
      baseline: 35000, best: 35000, rounds: [
        { round: 1, a: 35000, b: 35000, best: 35000, improved: 0, overlap: 0, stepsSaved: 0, verdict: "both",
          plans: ["第1轮调研 · S1 借鉴", "Astra 综合 · S1 · 改用新方法", "独立质疑 · 可能重复"] },
      ] };
    await render();
    await press("第 1 轮");
    const detail = host.querySelector('[aria-label="第 1 轮"]');
    expect([...detail!.querySelectorAll("p b")].map(n => n.textContent)).toEqual(["第1轮调研", "Astra 综合", "独立质疑"]);
    expect(detail?.textContent).toContain("S1 · 改用新方法");
    expect(posts()).toEqual([]);
  });

  it("starts the synthetic benchmark only on request, polls and stops the current run", async () => {
    await render();
    expect(fetchJson).toHaveBeenCalledWith(path + "?teamId=kaggle-research&researchProjectId=santa");
    expect(posts()).toEqual([]);
    expect(button("运行合成实验").disabled).toBe(false);
    expect(button("运行题集实验").disabled).toBe(true);
    expect(button("打开 Kaggle").disabled).toBe(false);
    expect(button("等待新下载 · 10 分钟").disabled).toBe(false);

    await press("运行合成实验");
    expect(posts()).toEqual([[path, { ...scope, action: "start_proxy", runId: null }]]);
    expect(host.textContent).toContain("1,000 道合成题，无法推算公榜排名");
    expect(host.textContent).not.toContain("历史公榜第 794 名");

    research = {
      ...research, phase: "evaluate", calls: 4, best: 250,
      model: "team/selected", importedReference: true, tokens: 230, elapsedSeconds: 15,
      agents: [
        { role: "method", status: "done", note: "方法已选" },
        { role: "engineer", status: "running", note: "正在复算" },
        { role: "critic", status: "done", note: "" },
        { role: "reviewer", status: "failed", note: "评审超时" },
      ],
      rounds: [{ round: 1, a: 280, b: null, best: 250, improved: 50, overlap: 12, plans: ["分解", "组合"], stepsSaved: 70, verdict: "A", choice: "continue", decision: "扩大搜索" }],
    };
    await advance(1550);
    expect(host.querySelector('[aria-current="step"]')?.textContent).toBe("复算");
    expect(host.textContent).toContain("4 / 15");
    const agents = host.querySelector('[aria-label="团队进展"]');
    expect(agents?.querySelectorAll("li")).toHaveLength(5);
    expect(agents?.textContent).toContain("科研负责人根据结果判断是否继续等待");
    expect(agents?.textContent).toContain("实验工程师正在复算运行中");
    expect(agents?.textContent).toContain("独立评审员评审超时失败");
    expect(button("第 1 轮").getAttribute("aria-expanded")).toBe("false");
    await press("第 1 轮");
    const round = host.querySelector('[aria-label="第 1 轮"]');
    expect(round?.querySelector("dl")?.textContent).toBe("路线 A280路线 B—组合250");
    expect(round?.textContent).toContain("改进题 50");
    expect(round?.textContent).toContain("重叠改进题 12");
    expect(round?.textContent).toContain("分解 · 组合");
    for (const value of ["team/selected", "历史合成对照", "230 tokens", "15 s", "累计节省", "扩大搜索", "本轮节省", "70"]) {
      expect(host.textContent).toContain(value);
    }

    await press("停止实验");
    expect(posts().at(-1)).toEqual([path, { ...scope, action: "stop", runId: "run-1" }]);
    expect(button("停止实验").disabled).toBe(true);
    expect(host.textContent).toContain("停止中");
    research = { ...research, status: "stopped", phase: "done" };
    await advance(1550);
    expect(host.textContent).toContain("已停止");
    expect(button("运行合成实验").disabled).toBe(false);
  });

  it("separates synthetic replay from live rounds and never writes on chart interactions", async () => {
    const proxyHistory = [
      { name: "first", steps: 41000, improved: 0, worse: 0 },
      { name: "second", steps: 35000, improved: 120, worse: 0 },
    ];
    research = { ...idle, proxyHistory, runId: "batch", status: "completed", source: "proxy",
      baseline: 35000, best: 35000, importedReference: true, rounds: [
        { round: 1, a: 35000, b: null, best: 35000, improved: 0, overlap: 0, stepsSaved: 0, plans: [] },
      ] };
    await render();
    expect(host.textContent).not.toContain("41,000");
    expect(host.querySelector("svg[role=img]")?.getAttribute("aria-label")).toContain("35,000");
    await press("节省步数");
    expect(host.querySelector("svg[role=img]")?.getAttribute("aria-label")).toContain("节省步数 0");
    expect(host.innerHTML).not.toMatch(/NaN|Infinity/);
    await press("查看历史对照");
    expect(host.textContent).toContain("41,000");
    await press("second");
    expect(host.textContent).toContain("120 题变短");
    await press("返回本批");
    expect(host.textContent).not.toContain("41,000");
    research = { ...research, source: "dataset", importedReference: false, publicSteps: 35600 };
    await advance(15100);
    expect(host.textContent).not.toContain("查看历史对照");
    expect(host.textContent).toContain("公开解 35,600 步");
    research = { ...research, blindRows: 13, formalBest: 35590,
      nextDatasetPolicy: { lead: "Astra · xhigh", solver: "builtin", blindRows: 0 } };
    await advance(15100);
    expect(host.textContent).toContain("盲测最佳");
    expect(host.textContent).toContain("正式最佳");
    expect(host.textContent).toContain("下次题集实验");
    expect(host.textContent).toContain("Astra · xhigh · 内置算法");
    expect(host.textContent).toContain("35,590");
    expect(host.textContent).toContain("盲测仅优化 13 题");
    expect(host.textContent).not.toContain("差距（最佳");
    expect(host.textContent).not.toContain("41,000");
    expect(posts()).toEqual([]);
  });

  it("enables dataset runs after the old verification action and sends the previous run ID", async () => {
    research = { ...idle, status: "completed", runId: "previous-run" };
    await render();
    expect(button("运行题集实验").disabled).toBe(true);
    await press("检查服务器文件");
    expect(posts()).toEqual([[
      "/api/kaggle/campaigns/campaign%2Fid/santa-data", { ...scope, action: "import_existing" },
    ]]);
    expect(host.textContent).toContain("本地核验通过");
    expect(button("运行题集实验").disabled).toBe(false);

    await press("运行题集实验");
    expect(posts().at(-1)).toEqual([path, { ...scope, action: "start_dataset", runId: "previous-run" }]);
    expect(host.textContent).toContain("历史公榜第 794 名230");
    expect(host.textContent).toContain("差距（最佳 − 参考）90");
    expect(host.querySelector("time")?.dateTime).toBe(idle.bronzeAt);
    expect(host.textContent).toContain("分数与差距仅供参考");
  });

  it("leaves the old verification usable when research status is unavailable", async () => {
    researchAvailable = false;
    await render();
    expect(host.querySelector('[role="alert"]')?.textContent).toBe("无法读取实验状态");
    expect(button("运行合成实验").disabled).toBe(true);
    expect(button("运行题集实验").disabled).toBe(true);
    expect(button("检查服务器文件").disabled).toBe(false);
    expect(posts()).toEqual([]);
  });
});

it("uses the four active research roles without inventing an idle reviewer", () => {
  const agents = ["lead", "method", "engineer", "critic"].map(role => ({ role, status: "waiting", note: "" }));
  const people = santaMembers({ ...idle, agents }, cn => cn);
  expect(people.map(m => m.name)).toEqual(["调研员", "实验工程师", "质疑者", "科研负责人"]);
  expect(people[0].note).toContain("论文");
  expect(santaMembers(idle, cn => cn)).toHaveLength(5);
});
