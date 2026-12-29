/** @vitest-environment happy-dom */
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { expect, it, vi } from "vitest";
import { teamFlowKeys } from "../../../../api/genericTeamWorkflows";
import { initialFlow, scenarios } from "./taskModel";
import { FetchJsonHttpError } from "../../../../api/client";
import { stopLatestTask, useTaskWorkspace } from "./useTaskWorkspace";

const api = vi.hoisted(() => ({ flows: vi.fn(), runs: vi.fn(), save: vi.fn(), start: vi.fn(), command: vi.fn() }));
vi.mock("../../../../api/genericTeamWorkflows", async (original) => ({
  ...(await original<typeof import("../../../../api/genericTeamWorkflows")>()),
  listTeamFlows: api.flows,
  listTeamFlowRuns: api.runs,
  saveTeamFlow: api.save,
  startTeamFlowRun: api.start,
  commandTeamFlowRun: api.command,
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

const active = { id: "one", teamId: "a", status: "running", revision: 4 };
it("targets only the selected run, retrying a rejected stop once at the newer revision", async () => {
  const advanced = { ...active, revision: 7 };
  api.runs
    .mockResolvedValueOnce({ runs: [{ ...active, teamId: "other" }, active] })
    .mockResolvedValueOnce({ runs: [advanced] });
  api.command
    .mockReset()
    .mockRejectedValueOnce(new FetchJsonHttpError("conflict", { status: 409 }))
    .mockResolvedValueOnce({ ...advanced, stopRequested: true });
  expect(await stopLatestTask("a", "one")).toMatchObject({ stopRequested: true });
  expect(api.command.mock.calls).toEqual([
    ["a", active, "stop"],
    ["a", advanced, "stop"],
  ]);
});
it("does not repeat a stop after an uncertain response or when a run has ended", async () => {
  api.runs.mockResolvedValueOnce({ runs: [active] }).mockResolvedValueOnce({ runs: [{ ...active, status: "completed" }] });
  api.command.mockReset().mockRejectedValueOnce(new Error("timeout"));
  await expect(stopLatestTask("a", "one")).rejects.toThrow("timeout");
  expect(await stopLatestTask("a", "one")).toMatchObject({ status: "completed" });
  expect(api.command).toHaveBeenCalledTimes(1);
});
