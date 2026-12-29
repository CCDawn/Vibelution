/** @vitest-environment happy-dom */

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FetchJsonHttpError } from "../../api/client";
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

  it("opens the same read-only tab for a regular team and mounts controls only after a click", async () => {
    await renderHome("team-a", "teamId=team-a&teamView=research");
    expect(host.querySelector('[aria-label="Research overview"]')).toBeTruthy();
    expect(host.querySelector('[data-testid="ledger-controls"]')).toBeNull();
    expect(paths()).toEqual(expect.arrayContaining([
      "/api/teams/team-a/research-r3/workflow",
      "/api/teams/team-a/autonomous-research/runs",
      "/api/research/workflows/research-experiment/runs?teamId=team-a",
    ]));
    expect(paths().some((path) => path.includes("kaggle"))).toBe(false);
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
