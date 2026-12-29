/** @vitest-environment happy-dom */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { RoundView, RunView } from "../../api/autonomousResearch";
import { FetchJsonHttpError } from "../../api/client";
import type { WorkflowRunRecord } from "../../api/research-workflow/catalog";
import { kaggleTeamId } from "../../api/kaggle";
import type { Team } from "../../api/types";
import { TeamHomeSurface, type TeamHomeSurfaceProps } from "./TeamHomeSurface";
import { TeamResearchOverview } from "./TeamResearchOverview";

const fetchJson = vi.hoisted(() => vi.fn());
vi.mock("../../api/client", async (load) => ({ ...await load<typeof import("../../api/client")>(), fetchJson }));
vi.mock("./TeamResearchLedger", async (load) => ({
  ...await load<typeof import("./TeamResearchLedger")>(),
  TeamResearchLedger: () => <div data-testid="ledger-controls">Ledger controls</div>,
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const makeTeam = (teamId: string): Team => ({
  teamId, name: teamId, members: [{ memberId: "member", agentId: "agent", agentCode: "", agentName: `Agent ${teamId}`,
    role: "Analyst", agentStatus: "active", purpose: "" }],
} as Team);

const homeProps = {
  lang: "en", linkedChatRoomId: "", linkedRoomDetail: null, latestTeamRound: null,
  teamTaskTopic: "", onTeamTaskTopicChange: vi.fn(), onStartTeamRound: vi.fn(), onStopTeamRound: vi.fn(),
  activeTeamMemberCount: 1, onSyncRoom: vi.fn(), onOpenOrganization: vi.fn(),
  workspace: { navigation: null, teamSwitcher: null, toolbar: null, canvas: null, inspector: null },
} satisfies Partial<TeamHomeSurfaceProps>;

function emptyResponse(path: string) {
  const url = new URL(path, "http://fixture.invalid");
  if (url.pathname.endsWith("/research-r3/workflow")) return { teamId: url.pathname.split("/")[3], projects: [] };
  if (url.pathname === "/api/kaggle/projects") return [];
  if (url.pathname.startsWith("/api/research/workflows/")) return { workflowId: url.pathname.split("/")[4], runs: [] };
  if (url.pathname.endsWith("/autonomous-research/runs")) return { runs: [] };
  if (url.pathname.endsWith("/research-r3/handoff")) return { stage: "unbound" };
  throw new Error(`Unexpected fixture endpoint ${path}`);
}

describe("research overview", () => {
  let host: HTMLDivElement;
  let root: Root;
  let client: QueryClient;
  beforeEach(() => {
    fetchJson.mockReset().mockImplementation(async (path: string) => emptyResponse(path));
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  });
  afterEach(() => {
    act(() => root.unmount());
    client.clear();
    host.remove();
    vi.useRealTimers();
  });

  async function renderOverview(team: Team) {
    await act(async () => root.render(<QueryClientProvider client={client}>
      <TeamResearchOverview team={team} lang="en" onOpenControls={vi.fn()} />
    </QueryClientProvider>));
  }

  async function renderHome(teamId: string, search: string) {
    await act(async () => root.render(<QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/teams?${search}`]}>
        <TeamHomeSurface {...homeProps as TeamHomeSurfaceProps} selectedTeam={makeTeam(teamId)} />
      </MemoryRouter>
    </QueryClientProvider>));
  }

  function section(label: string) {
    return host.querySelector(`section[aria-label="${label}"]`)?.textContent ?? "";
  }

  function paths() {
    return fetchJson.mock.calls.map(([path]) => String(path));
  }

  it("counts active ledger rounds when the autonomous queue is empty", async () => {
    fetchJson.mockImplementation(async (path) => String(path).endsWith("/research-r3/workflow")
      ? { teamId: "team-a", projects: [{ projectId: "p", title: "Ledger", rounds:
        ["completed", "running", "reviewing", "running"].map((status, i) => ({
          roundId: String(i), title: "Round " + i, updatedAt: "2026-12-20T00:00:00Z", status, experiments: [],
        })) }] } : emptyResponse(String(path)));
    await renderHome("team-a", "teamId=team-a&teamView=research");
    await vi.waitFor(() => expect(host.textContent).toContain("Active rounds3"));
    expect(host.textContent).not.toContain("Active runs0");
  });

  it("opens the same read-only tab for a regular team and mounts controls only after a click", async () => {
    await renderHome("team-a", "teamId=team-a&teamView=research");
    expect(host.querySelector('[aria-label="Research overview"]')).toBeTruthy();
    expect(host.querySelector('[data-testid="ledger-controls"]')).toBeNull();
    expect(paths()).toEqual(expect.arrayContaining([
      "/api/teams/team-a/research-r3/workflow",
      "/api/teams/team-a/autonomous-research/runs",
      "/api/research/workflows/research-experiment/runs?teamId=team-a",
    ]));
    expect(paths().some((path) => path.includes("kaggle") || path.includes("autonomous-round"))).toBe(false);
    expect(fetchJson.mock.calls.every(([, init]) => !init?.method || init.method === "GET")).toBe(true);

    const open = [...host.querySelectorAll("button")].find((el) => el.textContent?.includes("Research controls"));
    expect(open).toBeTruthy();
    await act(async () => open?.click());
    expect(host.querySelector('[data-testid="ledger-controls"]')).toBeTruthy();
    const back = [...host.querySelectorAll("button")].find((el) => el.textContent?.includes("Back to research overview"));
    await act(async () => back?.click());
    expect(host.querySelector('[aria-label="Research overview"]')).toBeTruthy();
  });

  it("keeps the existing explicit Kaggle campaign deep link", async () => {
    const campaignPath = "/api/kaggle/campaigns/campaign?teamId=kaggle-research&researchProjectId=project";
    fetchJson.mockImplementation(async (path: string) => path === campaignPath ? {
      campaignId: "campaign", snapshot: { slug: "fixture", url: "https://fixture.invalid/" },
    } : emptyResponse(path));
    await renderHome(kaggleTeamId, `teamId=${kaggleTeamId}&teamView=research&kgProject=project&kgCampaign=campaign`);
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    expect(section("fixture")).toContain("Research only");
    expect(section("Projects")).toContain("Open competition");
    expect(paths()).toContain(campaignPath);
    expect(host.querySelector('[aria-label="Research overview"]')).toBeNull();
  });

  it("reads the default Kaggle tab by GET, isolates failures and displays only recorded metrics", async () => {
    fetchJson.mockImplementation(async (path: string) => {
      if (path.includes("/research-experiment/")) throw new FetchJsonHttpError("forbidden", { status: 403 });
      if (path.includes("/autonomous-research/")) throw new Error("fixture failure");
      if (path.endsWith("/research-r3/workflow")) throw new FetchJsonHttpError("unavailable", { status: 503 });
      if (path === "/api/kaggle/projects") return [{ slug: "santa-2026", name: "Santa fixture", researchProjectId: "p", campaignId: "c" }];
      if (path.includes("/santa-research?")) return {
        runId: "fixture", status: "running", source: "proxy", round: 1, roundLimit: 4,
        baseline: 326, best: 301, rounds: [{ round: 1, a: null, b: 301 }], agents: [{ role: "Reviewer", status: "completed" }],
      };
      return emptyResponse(path);
    });
    await renderHome(kaggleTeamId, `teamId=${kaggleTeamId}`);
    await vi.waitFor(async () => {
      await act(async () => {});
      expect(section("Santa 2026 experiments · Santa fixture")).toContain("Local score · baseline and best");
    });
    expect(section("Projects")).toBe("");
    expect(section("Formal experiment runs")).toContain("Access denied");
    expect(section("Autonomous research")).toContain("Could not load");
    expect(section("Research ledger")).toContain("Source unavailable");
    expect(section("Kaggle offline verification")).toContain("No records yet");
    expect(host.querySelector("progress")).toBeNull();
    expect(section("Santa 2026 experiments · Santa fixture")).toContain("Proxy data");
    expect(section("Santa 2026 experiments · Santa fixture")).toContain("326");
    expect(section("Santa 2026 experiments · Santa fixture")).toContain("Reviewer");
    expect(host.querySelector('section[aria-label^="Santa"] figure:last-child li')?.textContent).toBe("B301");
    expect(paths()).toContain("/api/kaggle/campaigns/c/santa-research?teamId=kaggle-research&researchProjectId=p");
    expect(fetchJson.mock.calls.every(([, init]) => !init?.method || init.method === "GET")).toBe(true);
  });

  it("keeps each experiment comparison under its own independently expandable run", async () => {
    const makeRun = (title: string, value: number | null) => ({
      runId: title, plan: { teamId: "team-a", mission: { goal: title }, members: [] },
      status: "completed", stage: "done",
      trials: [{ candidate: title + " candidate", evidence: {
        source: "fixture", scope: "offline",
        metrics: [{ name: "Score", direction: "maximize", unit: "", value, baseline: null }],
      } }],
    });
    fetchJson.mockImplementation(async (path: string) => path.endsWith("/autonomous-research/runs") ? {
      runs: [
        { ...makeRun("First run", 0.62), trials: ["A", "B", "C"].flatMap((name) => makeRun(name, 0.62).trials) },
        makeRun("Second run", 0.84), makeRun("No metrics", null),
      ],
    } : emptyResponse(path));
    await renderOverview(makeTeam("team-a"));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    const summaries = [...host.querySelectorAll("summary[aria-label^='Compare results']")];
    expect(summaries).toHaveLength(2);
    const first = summaries[0].closest("details")!;
    const second = summaries[1].closest("details")!;
    expect(first.closest("li")?.textContent).toContain("First run");
    expect(first.textContent).toContain("0.62");
    expect(first.textContent).toContain("C candidate");
    expect(first.textContent).not.toContain("0.84");
    expect(second.closest("li")?.textContent).toContain("Second run");
    expect(second.textContent).toContain("0.84");
    expect(first.open).toBe(true);
    expect(second.open).toBe(false);
    await act(async () => summaries[0].click());
    await act(async () => summaries[1].click());
    expect(first.open).toBe(false);
    expect(second.open).toBe(true);
    await act(async () => summaries[0].click());
    expect(first.open).toBe(true);
    expect(second.open).toBe(true);
  });

  it("monitors formal rounds through one shared GET and keeps the selected round during refresh", async () => {
    vi.useFakeTimers();
    const makeRound = (number: number, candidate: string, value: number): RoundView => ({
      number,
      proposals: [
        { agentId: "p1", name: "Proposer A", candidate, reason: "First rationale", error: "" },
        { agentId: "p2", name: "Proposer B", candidate: "", reason: "", error: "Proposal unavailable" },
      ],
      critic: { agentId: "c", name: "Critic C", role: "critic" },
      challenge: "Controlled counterexample",
      allocation: "Compare with the same baseline",
      options: [candidate],
      trials: [{ candidate, evidence: {
        source: "fixture", scope: "offline", digest: "fixture", samples: 3, readOnly: true,
        metrics: [{ name: "Score", unit: "", direction: "maximize", value, baseline: 0.5 }],
      } }],
      review: "Independent review note",
      decision: "promote",
      reason: "Round rationale",
      roundId: `round-${number}`,
      experimentId: `experiment-${number}`,
    });
    const first = makeRound(1, "First candidate", 0.62);
    const second = makeRound(2, "Second candidate", 0.84);
    const third = makeRound(3, "Third candidate", 0.92);
    const makeRun = (rounds: RoundView[], status: RunView["status"] = "running"): RunView => ({
      runId: "u2-run", engine: "formal", workflowRunId: `workflow-${rounds.length}`, status,
      plan: {
        teamId: "team-a", planHash: "fixture", version: 2,
        mission: { goal: "Formal fixture", domain: "retrieval", mode: "native", maxTrials: 5, maxRounds: 3 },
        members: [
          { role: "lead", name: "Lead L", agentId: "l" },
          { role: "reviewer", name: "Reviewer R", agentId: "r" },
          { role: "executor", name: "Executor E", agentId: "e" },
        ],
      },
      stage: status === "completed" ? "done" : "decide",
      rounds, trials: rounds.flatMap(({ trials }) => trials),
      modelCalls: 0, modelLimit: 18, review: "", decision: "", reason: "", projectId: "project",
      roundId: rounds.at(-1)!.roundId, experimentId: rounds.at(-1)!.experimentId,
      revision: rounds.length, createdAt: "2026-12-29T00:00:00Z",
    });

    const runPath = "/api/teams/team-a/autonomous-research/runs";
    const catalogPath = "/api/research/workflows/autonomous-round/runs?teamId=team-a";
    const makeCatalogRound = (number: number, status: string): WorkflowRunRecord => ({
      runId: `workflow-${number}`, questionId: `round-${number}`, projectId: "u2-run", status,
      workflowId: "autonomous-round", teamId: "team-a", workflowVersionId: "fixture", runVersion: 1,
      runtimeCurrentNodeIds: ["stale-catalog-node"],
    });
    let run = makeRun([first, second]);
    let hasStandalone = true;
    let catalog = [makeCatalogRound(1, "succeeded"), makeCatalogRound(2, "running"),
      { ...makeCatalogRound(9, "running"), projectId: "project", runId: "different-project" }];
    fetchJson.mockImplementation(async (path: string) => {
      if (path === runPath) return { runs: [run] };
      if (path === catalogPath) return { workflowId: "autonomous-round", runs: catalog };
      if (path.includes("/research-experiment/")) return { workflowId: "research-experiment", runs: hasStandalone ? [{
        ...makeCatalogRound(1, "succeeded"), workflowId: "research-experiment",
        projectId: "standalone-project", questionId: "Standalone task",
        runtimeCurrentNodeIds: ["experiment_verify"],
      }] : [] };
      return emptyResponse(path);
    });
    const reads = () => paths().filter((path) => path === runPath);
    const catalogReads = () => paths().filter((path) => path === catalogPath);
    const content = () => section("Autonomous research");
    const formal = () => section("Formal experiment runs");
    const roundTabs = () => [...host.querySelectorAll<HTMLButtonElement>('[aria-label="View round"] [role="tab"]')];
    const activeRound = () => roundTabs().find((tab) => tab.getAttribute("aria-selected") === "true")?.textContent;
    const chooseRound = async (number: number) => {
      const tab = roundTabs().find((button) => button.textContent?.startsWith(`Round ${number} ·`));
      expect(tab).toBeTruthy();
      await act(async () => tab?.dispatchEvent(new MouseEvent("mousedown", { bubbles: true, button: 0 })));
    };
    const tick = async (ms: number) => {
      await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
    };

    await renderOverview(makeTeam("team-a"));
    await tick(1);
    await tick(1);
    expect(formal()).toContain("Standalone task");
    expect(formal()).toContain("Verify result");
    expect(formal()).toContain("Round 1workflow-1Succeeded");
    expect(formal()).toContain("Round 2workflow-2Running");
    expect(formal().match(/Formal fixture/g)).toHaveLength(1);
    expect(formal()).toContain("Overall trial comparison");
    expect(formal()).toContain("0.62");
    expect(formal()).toContain("0.84");
    expect(formal()).not.toContain("different-project");
    expect(formal()).not.toContain("stale-catalog-node");
    expect(catalogReads()).toHaveLength(1);
    expect(activeRound()).toBe("Round 2 · Running · Decide");
    expect(roundTabs().map((tab) => tab.textContent)).toEqual([
      "Round 1 · Completed", "Round 2 · Running · Decide",
    ]);
    expect(content()).toContain("workflow-2");
    for (const label of ["Independent proposals", "Proposer A", "Proposer B", "Proposal failed",
      "Critic C", "Lead L", "Executor E", "Reviewer R", "Controlled counterexample",
      "Compare with the same baseline", "Independent review note", "Measured 1/1", "0.84"]) {
      expect(content()).toContain(label);
    }
    expect(content()).not.toContain("Keep the local candidate");
    expect(content()).not.toContain("Overall trial comparison");
    const budget = host.querySelector('[aria-label="Run budget (used/limit)"]');
    expect(budget?.textContent).toContain("2/5");
    expect(budget?.textContent).toContain("0/18");
    expect(client.getQueryData(["autonomousResearchRuns", "team-a"])).toEqual({ runs: [run] });
    expect(reads()).toHaveLength(1);

    await chooseRound(1);
    expect(content()).toContain("Keep the local candidate");
    expect(content()).toContain("0.62");
    expect(content()).not.toContain("0.84");
    expect(reads()).toHaveLength(1);

    const completedRoles = () => host.querySelectorAll(
      '[aria-label="Round progress by role"] > li > div > [data-tone="success"]',
    ).length;
    run = { ...run, stage: "plan" };
    await tick(3_001);
    expect(reads()).toHaveLength(2);
    expect(activeRound()).toBe("Round 1 · Completed");
    expect(content()).toContain("Waiting for the next round");
    expect(catalogReads()).toHaveLength(1);

    await chooseRound(2);
    expect(activeRound()).toBe("Round 2 · Completed");
    expect(completedRoles()).toBe(6);

    run = makeRun([first, second, third]);
    catalog = [makeCatalogRound(1, "succeeded"), makeCatalogRound(2, "succeeded"), makeCatalogRound(3, "waiting_human")];
    await tick(3_001);
    await tick(1);
    expect(catalogReads()).toHaveLength(2);
    expect(formal()).toContain("Round 3workflow-3Waiting for input");
    expect(reads()).toHaveLength(3);
    expect(activeRound()).toBe("Round 3 · Running · Decide");
    expect(content()).toContain("workflow-3");
    expect(content()).toContain("0.92");

    run = { ...run, stage: "done", decision: "promote" };
    await tick(3_001);
    expect(reads()).toHaveLength(4);
    expect(activeRound()).toBe("Round 3 · Completed");
    expect(content()).toContain("Waiting for the workflow receipt");
    expect(completedRoles()).toBe(6);
    expect(content()).toContain("Keep the local candidate");
    expect(content()).not.toContain("Promoted to local candidate");
    expect(catalogReads()).toHaveLength(2);

    run = { ...makeRun([first, second, third], "completed"), decision: "retain" };
    catalog[2] = makeCatalogRound(3, "succeeded");
    await tick(3_001);
    await tick(1);
    expect(reads()).toHaveLength(5);
    expect(catalogReads()).toHaveLength(3);
    expect(formal()).toContain("Round 3workflow-3Succeeded");
    expect(content()).toContain("Not promoted · Kept baseline");
    expect(content()).not.toContain("Waiting for the workflow receipt");
    await tick(6_000);
    expect(reads()).toHaveLength(5);
    expect(catalogReads()).toHaveLength(3);

    client.setQueryData(["autonomousResearchRuns", "team-a"], { runs: [{ ...run, decision: "promote" }] });
    await tick(1);
    expect(content()).toContain("Promoted to local candidate");
    client.setQueryData(["autonomousResearchRuns", "team-a"], { runs: [{
      ...run, status: "blocked", reason: "Receipt validation incomplete",
    }] });
    await tick(1);
    expect(content()).toContain("Block reason");
    expect(content()).toContain("Receipt validation incomplete");

    for (const mismatch of [{ teamId: "team-b" }, { workflowId: "research-experiment" }]) {
      catalog = [{ ...makeCatalogRound(1, "running"), ...mismatch }];
      await act(async () => client.invalidateQueries({ queryKey: ["team-research-overview", "team-a", "autonomous-round"] }));
      await tick(1);
      expect(formal()).toContain("Could not load");
      expect(formal()).not.toContain("workflow-1");
      expect(formal()).toContain("Standalone task");
    }
    hasStandalone = false;
    catalog = [makeCatalogRound(1, "succeeded")];
    await act(async () => client.invalidateQueries({ queryKey: ["team-research-overview", "team-a"] }));
    await tick(1);
    expect(formal()).toContain("Round 1workflow-1Succeeded");
    expect(formal()).not.toContain("No standalone experiments");
    expect(formal()).not.toContain("No records yet");
    expect(fetchJson.mock.calls.every(([, init]) => !init?.method || init.method === "GET")).toBe(true);
  });

  it("shows the recorded ledger actors and separates review from the final decision", async () => {
    const recent = {
      roundId: "recent", title: "New work", status: "completed", updatedAt: "2026-12-29T04:00:00Z",
      experiments: [{
        experimentId: "exp", title: "New result", status: "rejected", reviewVerdict: "passed", decision: "rejected",
        reviewSummary: "Keep frozen. " + "evidence ".repeat(25),
        actors: [
          { stage: "proposed", actorId: "external", role: "research_mentor", at: "2026-12-29T02:00:00Z" },
          { stage: "reviewed", actorId: "agent", role: "independent_reviewer", at: "2026-12-29T03:00:00Z" },
        ],
      }],
    };
    fetchJson.mockImplementation(async (path: string) => path.endsWith("/research-r3/workflow") ? {
      teamId: "dawn", automation: { teamId: "dawn", roundId: "old", stage: "recorded", completedLanes: 1, totalLanes: 2 },
      projects: [
        { projectId: "p1", rounds: [{ roundId: "old", title: "Old work", updatedAt: "2026-12-23T00:00:00Z", experiments: [] }] },
        { projectId: "p2", title: "Ledger project", rounds: [recent] },
      ],
    } : emptyResponse(path));
    await renderOverview(makeTeam("dawn"));
    await vi.waitFor(async () => {
      await act(async () => {});
      expect(section("Research ledger")).toContain("New result");
    });
    expect(section("Team agents")).toContain("Ledger project");
    expect(section("Agent progress")).toContain("Agent dawn");
    expect(section("Recent experiments")).toContain("Passed");
    const ledger = section("Research ledger");
    expect(ledger).toContain("external");
    expect(ledger).toContain("Agent dawn");
    expect(ledger).toContain("2/6");
    expect(ledger).toContain("Review passed");
    expect(ledger).toContain("Record rejected");
    expect(ledger).not.toContain("Collected");
    expect(ledger).not.toContain("Record accepted");
    expect(ledger).toContain("Keep frozen");
    expect(paths().some((path) => path.includes("kaggle") || path.includes("handoff"))).toBe(false);
    await renderOverview(makeTeam("team-b"));
    await vi.waitFor(async () => {
      await act(async () => {});
      expect(section("Research ledger")).toContain("Could not load");
    });
    expect(host.textContent).not.toContain("New result");
  });

  it("tracks Squares by campaign, shows actual outcomes and switches rounds locally without opening jobs", async () => {
    const monitor = "/api/kaggle/campaigns/kg-123/research/monitor?teamId=kaggle-research&researchProjectId=kaggle-squares-in-squares";
    fetchJson.mockImplementation(async (path: string) => {
      if (path === "/api/kaggle/projects") return [
        { name: "Squares", slug: "squares-in-squares", researchProjectId: "kaggle-squares-in-squares", campaignId: "kg-123" },
        { name: "Unknown", slug: "other", researchProjectId: "other", campaignId: "other" },
      ];
      if (path.includes("/workflows/kaggle-offline/")) return {
        workflowId: "kaggle-offline",
        runs: ["check-one", "check-two"].map((runId) => ({
          runId, status: "completed", workflowId: "kaggle-offline", teamId: kaggleTeamId, questionId: "Squares",
          updatedAt: "2026-12-28T15:04:00Z",
        })),
      };
      if (path === monitor) return {
        status: "completed", runId: "run-1", baseline: { score: 32 }, best: { score: 29 }, history: [],
        council: { evolution: true, phase: "done", rounds: [1, 2].map((round) => ({
          round, answers: { lead: { choice: "A", reason: "plan-" + round } }, winner: "B",
          adaptive: { score: 31 - round }, fixed: { score: 28.5 },
          lesson: "outcome-" + round,
        })) },
      };
      return emptyResponse(path);
    });
    await renderOverview(makeTeam(kaggleTeamId));
    await vi.waitFor(async () => {
      await act(async () => {});
      expect(section("Squares")).toContain("outcome-2");
    });
    expect(section("Kaggle offline verification")).toContain("check-one");
    expect(section("Kaggle offline verification")).toContain("check-two");
    expect(section("Squares")).toContain("Lead preference · A");
    expect(section("Squares")).toContain("Winning candidate · B");
    expect(section("Squares")).toContain("28.500000000");
    expect(host.querySelector('svg[aria-label="Score comparison"]')).toBeTruthy();
    const first = [...host.querySelectorAll("button")].find((el) => el.textContent === "Round 1");
    await act(async () => first?.click());
    expect(section("Squares")).toContain("plan-1");
    expect(section("Squares")).not.toContain("outcome-2");
    expect(paths().filter((path) => path.startsWith("/api/kaggle/campaigns/"))).toEqual([monitor]);
    expect(fetchJson.mock.calls.every(([, init]) => !init?.method || init.method === "GET")).toBe(true);
  });

  it("cancels the old team request, rejects mismatched results and bounds run rows", async () => {
    let oldSignal: AbortSignal | undefined;
    let resolveOld: (data: unknown) => void = () => {};
    fetchJson.mockImplementation(async (path: string, init?: RequestInit) => {
      if (path.includes("/research-experiment/") && path.endsWith("team-a")) {
        oldSignal = init?.signal ?? undefined;
        return new Promise((resolve) => { resolveOld = resolve; });
      }
      if (path.includes("/research-experiment/") && path.endsWith("team-b")) {
        return { workflowId: "research-experiment", runs: Array.from({ length: 8 }, (_, index) => ({
          teamId: "team-b", workflowId: "research-experiment", runId: `run-${index}`, questionId: `new-item-${index}`, status: "running",
        })) };
      }
      if (path.includes("/team-b/autonomous-research/")) return { runs: [{ plan: { teamId: "team-a" } }] };
      return emptyResponse(path);
    });
    await renderOverview(makeTeam("team-a"));
    await renderOverview(makeTeam("team-b"));
    await act(async () => resolveOld({ workflowId: "research-experiment", runs: [
      { teamId: "team-a", workflowId: "research-experiment", runId: "old", questionId: "old-team-result", status: "completed" },
    ] }));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); });
    await vi.waitFor(async () => {
      await act(async () => {});
      expect(section("Formal experiment runs")).toContain("new-item-4");
      expect(section("Autonomous research")).toContain("Could not load");
    });
    expect(oldSignal?.aborted).toBe(true);
    expect(section("Formal experiment runs")).not.toContain("new-item-5");
    expect(host.textContent).not.toContain("old-team-result");
    expect(section("Team agents")).toContain("Agent team-b");
    expect(section("Team agents")).not.toContain("Agent team-a");
  });
});
