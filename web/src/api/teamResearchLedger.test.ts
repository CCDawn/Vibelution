import { beforeEach, describe, expect, it, vi } from "vitest";

import componentSource from "../routes/teams/TeamResearchLedger.tsx?raw";
import historySource from "../routes/teams/TeamResearchHistory.tsx?raw";
import packageSource from "../routes/teams/TeamRoundPackage.tsx?raw";
import { FetchJsonHttpError } from "./client";
import {
  getTeamResearchHandoff,
  getTeamResearchHistory,
  getTeamResearchHistoryRuns,
  getTeamResearchLedgerWorkflow,
  getTeamResearchRoundPackage,
  isTeamRoundPackageNotFoundError,
  type TeamResearchHistoryResponse,
  type TeamResearchHistoryRunsResponse,
  type TeamResearchLedgerWorkflow,
  type TeamRoundPackageResponse,
} from "./teamResearchLedger";

const fetchJson = vi.hoisted(() => vi.fn());

it("requests just the selected team's handoff and forwards cancellation", async () => {
  const { signal } = new AbortController();
  fetchJson.mockResolvedValueOnce({ teamId: "lab a/b" });
  await expect(getTeamResearchHandoff("lab a/b", { signal })).resolves.toEqual({ teamId: "lab a/b" });
  expect(fetchJson).toHaveBeenCalledWith("/api/teams/lab%20a%2Fb/research-r3/handoff", { signal });
});

vi.mock("./client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./client")>();
  return { ...actual, fetchJson };
});

const payload: TeamResearchLedgerWorkflow = {
  teamId: "team-1",
  r4Enabled: true,
  projects: [
    {
      projectId: "project-1",
      title: "项目标题",
      rounds: [
        {
          roundId: "round-1",
          title: "轮次标题",
          objective: "轮次目标",
          status: "completed",
          updatedAt: "2026-12-24T08:00:00.000Z",
          experiments: [
            {
              experimentId: "experiment-1",
              title: "实验标题",
              status: "completed",
              reviewSummary: "实验结论",
            },
          ],
        },
      ],
    },
  ],
};

beforeEach(() => {
  fetchJson.mockReset();
  fetchJson.mockResolvedValue(payload);
});

describe("teamResearchLedger API", () => {
  it("reads the exact R3 workflow endpoint and forwards the abort signal", async () => {
    const controller = new AbortController();
    await expect(
      getTeamResearchLedgerWorkflow("team/a b", { signal: controller.signal }),
    ).resolves.toBe(payload);
    expect(fetchJson).toHaveBeenCalledTimes(1);
    expect(fetchJson.mock.calls[0][0]).toBe("/api/teams/team%2Fa%20b/research-r3/workflow");
    expect(fetchJson.mock.calls[0][1]).toEqual({ signal: controller.signal });
  });

  it("keeps JSON transport in the API module instead of the route component", () => {
    expect(componentSource).toContain("getTeamResearchLedgerWorkflow(");
    expect(componentSource).not.toContain("fetchJson");
    expect(componentSource).not.toContain("/api/teams/");
  });

  it("reads the encoded history endpoint and forwards the abort signal", async () => {
    const historyPayload: TeamResearchHistoryResponse = {
      teamId: "team/a b",
      records: [
        {
          number: 7,
          title: "历史实验",
          summary: "历史摘要",
          level: "indexed",
          source: "round-package",
          roundIds: ["round-7"],
          runs: 1,
          files: 2,
          checkpoints: 1,
          logs: 1,
        },
      ],
    };
    fetchJson.mockResolvedValueOnce(historyPayload);
    const controller = new AbortController();

    await expect(
      getTeamResearchHistory("team/a b", { signal: controller.signal }),
    ).resolves.toBe(historyPayload);
    expect(fetchJson).toHaveBeenCalledTimes(1);
    expect(fetchJson.mock.calls[0][0]).toBe("/api/teams/team%2Fa%20b/research-r3/history");
    expect(fetchJson.mock.calls[0][1]).toEqual({ signal: controller.signal });
  });

  it("reads numbered history file runs and forwards the abort signal", async () => {
    const runsPayload: TeamResearchHistoryRunsResponse = {
      teamId: "team/a b",
      number: 7,
      runs: [
        {
          name: "run-7",
          files: [{ name: "metrics.json", kind: "metrics", bytes: 42 }],
        },
      ],
    };
    fetchJson.mockResolvedValueOnce(runsPayload);
    const controller = new AbortController();

    await expect(
      getTeamResearchHistoryRuns("team/a b", 7, { signal: controller.signal }),
    ).resolves.toBe(runsPayload);
    expect(fetchJson).toHaveBeenCalledTimes(1);
    expect(fetchJson.mock.calls[0][0]).toBe("/api/teams/team%2Fa%20b/research-r3/history/7");
    expect(fetchJson.mock.calls[0][1]).toEqual({ signal: controller.signal });
  });

  it("reads the encoded round package endpoint and forwards the abort signal", async () => {
    const packagePayload: TeamRoundPackageResponse = {
      teamId: "team/a b",
      roundId: "round/01?x",
      experiments: [
        {
          experimentId: "experiment-1",
          mode: "training",
          entries: [
            {
              kind: "checkpoint",
              name: "weights.pt",
              sha256: "0123456789abcdef",
              bytes: 42,
              storage: "local",
            },
          ],
        },
      ],
    };
    fetchJson.mockResolvedValueOnce(packagePayload);
    const controller = new AbortController();

    await expect(
      getTeamResearchRoundPackage("team/a b", "round/01?x", { signal: controller.signal }),
    ).resolves.toBe(packagePayload);
    expect(fetchJson).toHaveBeenCalledTimes(1);
    expect(fetchJson.mock.calls[0][0]).toBe(
      "/api/teams/team%2Fa%20b/research-r3/rounds/round%2F01%3Fx/package",
    );
    expect(fetchJson.mock.calls[0][1]).toEqual({ signal: controller.signal });
  });

  it("classifies only HTTP 404 as an unregistered round package", () => {
    expect(isTeamRoundPackageNotFoundError(new FetchJsonHttpError("missing", { status: 404 }))).toBe(true);
    expect(isTeamRoundPackageNotFoundError(new FetchJsonHttpError("forbidden", { status: 403 }))).toBe(false);
    expect(isTeamRoundPackageNotFoundError(new Error("network"))).toBe(false);
  });

  it("keeps history JSON transport in the API module instead of the route component", () => {
    expect(historySource).toContain('from "../../api/teamResearchLedger"');
    expect(historySource).toContain("getTeamResearchHistory(");
    expect(historySource).toContain("getTeamResearchHistoryRuns(");
    expect(historySource).not.toContain("fetchJson");
    expect(historySource).not.toContain("/api/teams/");
  });

  it("keeps round package JSON transport and error classification in the API module", () => {
    expect(packageSource).toContain('from "../../api/teamResearchLedger"');
    expect(packageSource).toContain("getTeamResearchRoundPackage(");
    expect(packageSource).toContain("isTeamRoundPackageNotFoundError(");
    expect(packageSource).not.toContain("fetchJson");
    expect(packageSource).not.toContain("api/client");
    expect(packageSource).not.toContain("/api/teams/");
  });
});
