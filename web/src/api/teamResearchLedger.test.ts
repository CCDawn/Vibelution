import { beforeEach, describe, expect, it, vi } from "vitest";

import componentSource from "../routes/teams/TeamResearchLedger.tsx?raw";
import { getTeamResearchLedgerWorkflow, type TeamResearchLedgerWorkflow } from "./teamResearchLedger";

const fetchJson = vi.hoisted(() => vi.fn());

vi.mock("./client", () => ({ fetchJson }));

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
});
