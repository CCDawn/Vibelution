/** @vitest-environment happy-dom */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Mission, Plan, RoundView, RunView } from "../../../api/autonomousResearch";
import { FetchJsonHttpError, fetchJson } from "../../../api/client";
import { AutonomousResearchPanel } from "./AutonomousResearchPanel";

vi.mock("../../../api/client", async (importOriginal) => ({
  ...await importOriginal<typeof import("../../../api/client")>(),
  fetchJson: vi.fn(),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
vi.stubGlobal("React", React);

const api = vi.mocked(fetchJson);
const path = "/api/teams/team%2Fone/autonomous-research";
const mission: Mission = { goal: "Compare small retrieval methods", domain: "retrieval", mode: "local", maxTrials: 3 };
const plan: Plan = {
  version: 1,
  teamId: "team/one",
  mission,
  members: [
    { role: "lead", agentId: "a", name: "Alicia" },
    { role: "proposer", agentId: "b", name: "Bruno" },
    { role: "executor", agentId: "c", name: "Chris" },
    { role: "reviewer", agentId: "d", name: "Dina" },
  ],
  planHash: "a".repeat(64),
};
const running: RunView = {
  runId: "run/1",
  plan,
  status: "running",
  stage: "execute",
  review: "",
  decision: "",
  reason: "",
  projectId: "",
  roundId: "",
  experimentId: "",
  revision: 1,
  createdAt: "2026-12-29T00:00:00Z",
  trials: [],
};

let host: HTMLDivElement;
let root: ReturnType<typeof createRoot>;
let queryClient: QueryClient;

function postBodies(suffix: string) {
  return api.mock.calls.filter(([url, init]) => url === path + suffix && init?.method === "POST")
    .map(([, init]) => JSON.parse(String(init?.body)));
}

function button(label: string) {
  return Array.from(host.querySelectorAll("button")).find((item) => item.textContent?.trim() === label);
}

async function flush() {
  await act(async () => { await vi.advanceTimersByTimeAsync(1); });
}

async function mount(lang = "en") {
  await act(async () => root.render(
    <QueryClientProvider client={queryClient}>
      <AutonomousResearchPanel teamId="team/one" lang={lang} />
    </QueryClientProvider>,
  ));
  await flush();
}

async function click(label: string, twice = false) {
  const target = button(label);
  expect(target, label).toBeDefined();
  await act(async () => {
    target!.click();
    if (twice) target!.click();
  });
  await flush();
}

async function inputGoal(goal: string) {
  const input = host.querySelector("textarea")!;
  const setValue = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!;
  await act(async () => {
    setValue.call(input, goal);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

function select(label: string) {
  return host.querySelector<HTMLButtonElement>(`[role="combobox"][aria-label="${label}"]`) ?? undefined;
}

async function options(label: string) {
  const target = select(label)!;
  if (target.getAttribute("aria-expanded") !== "true") {
    await act(async () => {
      target.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
    });
    await flush();
  }
  return Array.from(document.querySelectorAll<HTMLElement>('[role="option"]'));
}

async function choose(label: string, value: string | number) {
  const items = await options(label);
  const item = typeof value === "number" ? items[value] : items.find(row => row.textContent === value);
  expect(item, label).toBeDefined();
  await act(async () => { item!.click(); });
  await flush();
}

beforeEach(() => {
  vi.useFakeTimers();
  api.mockReset();
  queryClient = new QueryClient();
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  queryClient.clear();
  host.remove();
  vi.useRealTimers();
});

describe("autonomous research panel", () => {
  it("polls with GET only, previews separately, deduplicates clicks and reuses the launch ID after a lost response", async () => {
    let history: RunView[] = [];
    let startAttempts = 0;
    api.mockImplementation(async (url, init) => {
      if (url === path + "/runs" && init?.method == null) return { runs: history };
      if (url === path + "/preview") return plan;
      if (url === path + "/runs" && init?.method === "POST") {
        startAttempts += 1;
        history = [running];
        if (startAttempts === 1) throw new TypeError("Connection lost");
        return running;
      }
      throw new Error("Unexpected request");
    });
    await mount();
    await act(async () => { await vi.advanceTimersByTimeAsync(4_100); });
    expect(api.mock.calls.length).toBeGreaterThan(1);
    expect(api.mock.calls.every(([url, init]) => url === path + "/runs" && !init?.method)).toBe(true);

    await inputGoal(mission.goal);
    expect(button("Confirm and run")).toBeUndefined();
    await click("Preview plan");
    expect(postBodies("/preview")).toEqual([mission]);
    expect(host.textContent).toContain("Independent reviewer");
    expect(host.textContent).toContain("Dina");
    expect(postBodies("/runs")).toHaveLength(0);

    await click("Confirm and run", true);
    const [first] = postBodies("/runs");
    expect(postBodies("/runs")).toHaveLength(1);
    expect(first).toEqual({ mission, planHash: plan.planHash, requestId: expect.any(String) });
    expect(host.querySelector('[role="alert"]')?.textContent).toContain("retry the same request");

    await click("Confirm and run");
    expect(postBodies("/runs")).toEqual([first, first]);
    expect(button("Plan launched")?.disabled).toBe(true);
    expect(host.querySelector('[aria-current="step"]')?.textContent).toBe("Execute");
  });

  it("invalidates the preview and starts a new intent after the mission changes", async () => {
    const newPlan = { ...plan, planHash: "b".repeat(64), mission: { ...mission, goal: "Updated goal" } };
    api.mockImplementation(async (url, init) => {
      if (url === path + "/preview") return postBodies("/preview").length === 1 ? plan : newPlan;
      if (url === path + "/runs" && init?.method === "POST") throw new TypeError("Connection lost");
      return { runs: [] };
    });
    await mount();
    await inputGoal(mission.goal);
    await click("Preview plan");
    await click("Confirm and run");

    await inputGoal(newPlan.mission.goal);
    expect(button("Confirm and run")).toBeUndefined();
    await click("Preview plan");
    await click("Confirm and run");
    const [first, second] = postBodies("/runs");
    expect(second).toMatchObject({ mission: newPlan.mission, planHash: newPlan.planHash });
    expect(second.requestId).not.toEqual(first.requestId);
  });

  it("sends the native round limit and total budget, then returns to the local single-round form", async () => {
    const nativeMission: Mission = { ...mission, mode: "native", domain: "compression", maxRounds: 3, maxTrials: 4 };
    const nativePlan: Plan = { ...plan, version: 2, mission: nativeMission };
    api.mockImplementation(async (url, init) => {
      if (url === path + "/preview") return nativePlan;
      if (url === path + "/runs" && init?.method === "POST") return { ...running, plan: nativePlan };
      return { runs: [] };
    });

    await mount();
    expect(select("Round limit")).toBeUndefined();
    await choose("Trial limit", "1");
    await choose("Execution mode", "Native models");
    expect((await options("Round limit")).map(item => item.textContent)).toEqual(["1", "2", "3"]);
    await choose("Round limit", "1");
    expect(select("Round limit")?.textContent).toBe("1");
    expect(host.textContent).toContain("3 candidates in this scenario");
    await choose("Scenario", "Lossless compression");
    expect(host.textContent).toContain("4 candidates in this scenario");
    await choose("Round limit", "3");
    expect(select("Total candidate budget")?.textContent).toBe("3");
    expect((await options("Total candidate budget")).filter(item => item.hasAttribute("data-disabled")).map(item => item.textContent))
      .toEqual(["1", "2"]);
    await choose("Total candidate budget", "4");
    await inputGoal(mission.goal);
    await click("Preview plan");
    expect(postBodies("/preview")).toEqual([nativeMission]);
    expect(host.textContent).toContain("Up to 3 rounds");
    await click("Confirm and run");
    expect(postBodies("/runs")).toEqual([{ mission: nativeMission, planHash: nativePlan.planHash, requestId: expect.any(String) }]);
    await choose("Execution mode", "Local");
    expect(select("Round limit")).toBeUndefined();
    expect(select("Trial limit")?.textContent).toBe("4");
    await click("Preview plan");
    expect(postBodies("/preview")[1]).toEqual({ ...mission, domain: "compression", maxTrials: 4 });
  });

  it("shows independent V2 progress and compares trials by round while keeping V1 history readable", async () => {
    const critic = { role: "critic", agentId: "e", name: "Eli" } as const;
    const trial: RunView["trials"][number] = {
      candidate: "tf-idf",
      evidence: {
        source: "round fixture",
        scope: "synthetic",
        samples: 12,
        digest: "c".repeat(64),
        readOnly: true,
        metrics: [{ name: "Recall", direction: "maximize", baseline: 0, value: 0.75, unit: "" }],
      },
    };
    const first: RoundView = {
      number: 1,
      proposals: [
        { agentId: "b", name: "Bruno", candidate: "tf-idf", reason: "Exact terms", error: "" },
        { agentId: "f", name: "Fran", candidate: "bm25", reason: "Length normalization", error: "" },
      ],
      critic,
      challenge: "Check short documents",
      allocation: "Run tf-idf first",
      options: ["tf-idf"],
      trials: [trial],
      review: "Recall increased in the fixture",
      decision: "promote",
      reason: "Keep for this sample",
      roundId: "r1",
      experimentId: "e1",
    };
    const multiRound: RunView = {
      ...running,
      runId: "run/2",
      stage: "challenge",
      plan: {
        ...plan,
        version: 2,
        mission: { ...mission, mode: "native", maxRounds: 3 },
        pool: [critic, { role: "proposer", agentId: "f", name: "Fran" }],
      },
      rounds: [first, {
        ...first,
        number: 2,
        proposals: [
          { agentId: "f", name: "Fran", candidate: "term-overlap", reason: "", error: "" },
          { agentId: "b", name: "Bruno", candidate: "", reason: "", error: "" },
        ],
        challenge: "Check ties",
        allocation: "",
        options: [],
        trials: [],
        review: "",
        decision: "",
        reason: "",
        roundId: "r2",
        experimentId: "",
      }],
      trials: [trial],
      modelCalls: 6,
      modelLimit: 15,
    };
    api.mockResolvedValue({ runs: [multiRound, running] });
    await mount();

    expect(host.querySelector('[aria-current="step"]')?.textContent).toBe("Challenge");
    expect(host.textContent).toContain("Round 2/3");
    expect(host.textContent).toContain("Candidate budget left 2/3");
    expect(host.textContent).toContain("Model calls left 9/15");
    const [current, past] = Array.from(host.querySelectorAll("article details"))
      .filter((item) => item.firstElementChild?.textContent?.match(/^Round [12]/));
    expect(current.hasAttribute("open")).toBe(true);
    expect(current.textContent).toContain("Franterm-overlap");
    expect(current.textContent).toContain("BrunoAwaiting proposal");
    expect(current.textContent).toContain("Challenger · Eli");
    expect(current.textContent).toContain("Check ties");
    expect(current.textContent).not.toContain("Trial comparison");
    expect(past.hasAttribute("open")).toBe(false);
    expect(past.querySelector("summary")?.textContent).toBe("Round 1 · Keep the local candidate");
    expect(past.textContent).toContain("Selected candidates · tf-idf");
    expect(past.textContent).toContain("0.75");

    await choose("Run details", 1);
    expect(host.querySelector('[aria-current="step"]')?.textContent).toBe("Execute");
    expect(host.textContent).not.toContain("Candidate budget left");
  });

  it("shows scope and metric values, surfaces revision conflicts, and stops or resumes only on explicit clicks", async () => {
    const compared: RunView = {
      ...running,
      decision: "retain",
      trials: [{ candidate: "BM25", evidence: {
        source: "fixture",
        scope: "synthetic",
        samples: 12,
        digest: "c".repeat(64),
        readOnly: true,
        metrics: [{ name: "Recall", direction: "maximize", baseline: 0, value: 0.5, unit: "" }],
      } }],
    };
    let current = compared;
    api.mockImplementation(async (url, init) => {
      if (url === path + "/runs" && init?.method == null) return { runs: [current] };
      if (url === path + "/runs/run%2F1/stop") {
        if (postBodies("/runs/run%2F1/stop").at(-1)?.revision === 1) {
          throw new FetchJsonHttpError("stale", { status: 409 });
        }
        current = { ...current, status: "stopped", revision: 3 };
        return current;
      }
      if (url === path + "/runs/run%2F1/resume") {
        current = { ...current, status: "running", revision: 5, reason: "" };
        return current;
      }
      throw new Error("Unexpected request");
    });

    await mount("zh-CN");
    expect(host.textContent).toContain("合成样本 · fixture");
    expect(host.textContent).toContain("12 个样本");
    expect(host.textContent).toContain("0.5");
    expect(host.textContent).toContain("沿用基线");
    await click("停止运行");
    expect(host.querySelector('[role="alert"]')?.textContent).toContain("请刷新历史");
    expect(postBodies("/runs/run%2F1/stop")).toEqual([{ revision: 1 }]);

    current = { ...current, revision: 2 };
    await click("刷新历史");
    await click("停止运行");
    expect(postBodies("/runs/run%2F1/stop")).toEqual([{ revision: 1 }, { revision: 2 }]);
    expect(button("停止运行")).toBeUndefined();

    current = { ...current, status: "blocked", revision: 4, reason: "等待执行资源" };
    await click("刷新历史");
    expect(host.textContent).toContain("等待执行资源");
    expect(button("停止运行")).toBeDefined();
    expect(postBodies("/runs/run%2F1/resume")).toEqual([]);
    await click("恢复运行");
    expect(postBodies("/runs/run%2F1/resume")).toEqual([{ revision: 4 }]);
    expect(button("停止运行")).toBeDefined();
  });
});
