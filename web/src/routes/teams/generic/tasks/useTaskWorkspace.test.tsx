/** @vitest-environment happy-dom */
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { expect, it, vi } from "vitest";
import { teamFlowKeys } from "../../../../api/genericTeamWorkflows";
import { initialFlow, scenarios } from "./taskModel";
import { useTaskWorkspace } from "./useTaskWorkspace";

const api = vi.hoisted(() => ({ flows: vi.fn(), runs: vi.fn(), save: vi.fn(), start: vi.fn() }));
vi.mock("../../../../api/genericTeamWorkflows", async (original) => ({
  ...(await original<typeof import("../../../../api/genericTeamWorkflows")>()),
  listTeamFlows: api.flows,
  listTeamFlowRuns: api.runs,
  saveTeamFlow: api.save,
  startTeamFlowRun: api.start,
}));
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

it("saves once, ignores double submission and reuses the key only for an uncertain retry", async () => {
  const teamId = "team-a";
  const template = initialFlow("document", [{ id: "member", name: "Member", initial: "M", detail: "", available: true }]);
  const saved = { ...template, revision: 1 };
  const values = scenarios.document.sample;
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
  const root = createRoot(document.createElement("div"));
  let page!: ReturnType<typeof useTaskWorkspace>;
  function Probe() {
    page = useTaskWorkspace(teamId);
    return null;
  }
  const defKey = teamFlowKeys.flows(teamId);
  const runKey = teamFlowKeys.runs(teamId);
  client.setQueryData(defKey, { schemaVersion: 1, teamId, flows: [] });
  client.setQueryData(runKey, { teamId, runs: [] });
  api.flows.mockImplementation(async () => client.getQueryData(defKey));
  api.runs.mockImplementation(async () => client.getQueryData(runKey));
  api.save.mockResolvedValue(saved);
  api.start
    .mockRejectedValueOnce(new Error("结果尚未确认"))
    .mockResolvedValue({ id: "run", teamId, flow: saved, values, status: "waiting" });
  try {
    await act(async () =>
      root.render(
        <QueryClientProvider client={client}>
          <Probe />
        </QueryClientProvider>,
      ),
    );
    await act(async () => {
      await Promise.all([page.start(template, values), page.start(template, values)]);
    });
    expect(api.save).toHaveBeenCalledTimes(1);
    expect(api.start).toHaveBeenCalledTimes(1);
    expect(page.error).toContain("尚未确认");
    await act(async () => {
      await page.start(saved, values);
    });
    expect(api.start.mock.calls[1][3]).toBe(api.start.mock.calls[0][3]);
    expect(api.start.mock.calls[1][1]).toEqual(saved);
    expect(page.error).toBe("");
    await act(async () => {
      await page.start(saved, values);
    });
    expect(api.start.mock.calls[2][3]).not.toBe(api.start.mock.calls[0][3]);
    expect(api.save).toHaveBeenCalledTimes(1);
    expect(client.getQueryData(runKey)).toMatchObject({ teamId, runs: [{ id: "run" }] });
  } finally {
    act(() => root.unmount());
    client.clear();
  }
});
