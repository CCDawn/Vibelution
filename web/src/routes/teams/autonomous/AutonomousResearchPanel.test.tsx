/** @vitest-environment happy-dom */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Mission, Plan, RunView } from "../../../api/autonomousResearch";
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
