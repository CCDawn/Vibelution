import { QueryClient } from "@tanstack/react-query";
import { describe, expect, it } from "vitest";

import { queryKeys } from "../../api/queryKeys";
import {
  agentOverviewRunRefreshInterval,
  agentSummaryMetricValue,
  resolveAgentWorkspaceQueryState,
  resolveAgentWorkspaceSource,
} from "./agentWorkspaceQuery";

describe("agentWorkspaceQuery", () => {
  it("prefers full workspace only when required", () => {
    expect(
      resolveAgentWorkspaceSource({
        summary: "summary",
        full: "full",
        fullWorkspaceNeeded: true,
      }),
    ).toBe("full");
    expect(
      resolveAgentWorkspaceSource({
        summary: "summary",
        full: "full",
        fullWorkspaceNeeded: false,
      }),
    ).toBe("summary");
    expect(
      resolveAgentWorkspaceSource({
        summary: undefined,
        full: "full",
        fullWorkspaceNeeded: false,
      }),
    ).toBe("full");
  });

  it("classifies summary/full query error ownership", () => {
    expect(
      resolveAgentWorkspaceQueryState({
        hasSummary: false,
        hasFull: false,
        fullWorkspaceNeeded: true,
        summaryError: true,
        fullError: true,
      }),
    ).toEqual({
      hasWorkspace: false,
      initialError: true,
      backgroundError: false,
      errorOwner: "full",
    });

    expect(
      resolveAgentWorkspaceQueryState({
        hasSummary: true,
        hasFull: false,
        fullWorkspaceNeeded: true,
        summaryError: false,
        fullError: true,
      }),
    ).toEqual({
      hasWorkspace: true,
      initialError: false,
      backgroundError: true,
      errorOwner: "full",
    });
  });

  it("hides metrics when presentation is error-empty", () => {
    expect(agentSummaryMetricValue("error-empty", 12, "—")).toBe("—");
    expect(agentSummaryMetricValue("ready", 12, "—")).toBe(12);
    expect(agentSummaryMetricValue("ready", undefined, "—")).toBe(0);
  });
});

describe("agent overview opened before the last turn is recorded", () => {
  it("only rechecks missing runs for the selected Agent and stops after two attempts", () => {
    const client = new QueryClient();
    const session = { id: "s", agentId: "a", status: "running", activeTurnId: "t" };
    const history = { agentId: "a", runs: [{ sourceRunId: "previous" }] };
    const interval = (updates: number) => agentOverviewRunRefreshInterval(client, history, updates);
    client.setQueryData(queryKeys.session("other"), { ...session, id: "other", agentId: "b" });
    client.setQueryData(queryKeys.sessionLlmOptions("s"), session);
    expect(interval(1)).toBe(false);
    client.setQueryData(queryKeys.session("s"), session);
    expect(interval(1)).toBe(1_200);
    expect(interval(2)).toBe(2_400);
    expect(interval(3)).toBe(false);
    history.runs.push({ sourceRunId: "t" });
    expect(interval(1)).toBe(false);
    client.clear();
  });
});
