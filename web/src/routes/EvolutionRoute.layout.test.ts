import { describe, expect, it } from "vitest";

import datasetCatalogPanelSource from "./EvolutionDatasetCatalogPanel.tsx?raw";
import routeSource from "./EvolutionRoute.tsx?raw";

describe("EvolutionRoute read-only history contract", () => {
  it("keeps one compact history surface with evidence and existing review/dataset access", () => {
    expect(routeSource).toContain("VTrackWorkbenchPage");
    expect(routeSource).toContain("buildImprovementHistoryRecords");
    expect(routeSource).toContain("fetchEvolutionWorktreeRun<");
    expect(routeSource).toContain('to="/chat"');
    expect(routeSource).toContain('to="/supervised-evolution/review"');
    expect(routeSource).toContain("EvolutionDatasetCatalogPanel");
    expect(routeSource).toContain("datasetCatalogGroups");
    expect(routeSource).toContain("selectedFilter={datasetFilter}");
    expect(datasetCatalogPanelSource).toContain("datasetCatalogStatusLabel");
    expect(routeSource).toContain("<VButton");
    expect(routeSource).toContain("<VInput");
    expect(routeSource).not.toContain("<button");
    expect(routeSource).not.toContain("<input");
  });

  it("removes standalone track setup, launch and mutation assembly", () => {
    for (const forbidden of [
      "useEvolutionRunMutations",
      "useEvolutionProposalMutations",
      "startWorktreeRunMutation",
      "startSelfObservationMutation",
      "startSelfAutonomousLoopMutation",
      "EvolutionSupervisedLiveSetupPanel",
      "SelfEvolutionConversationWorkspace",
      "SelfEvolutionTrackBoundary",
      "SupervisedConversationWorkspace",
      "SupervisedWorkspaceControls",
      "onStart",
      "onNew",
      "useMutation",
      ".mutate(",
      "新建",
      "发起自进化",
      "监督进化",
      "自进化",
    ]) {
      expect(routeSource, forbidden).not.toContain(forbidden);
    }
  });

  it("reads existing history interfaces without live polling or retired run requests", () => {
    for (const read of [
      "listEvolutionWorktreeRuns<",
      "fetchEvolutionRuns<",
      "fetchEvolutionLibrary<",
      "fetchSelfEvolutionTransactions<",
      "fetchSelfEvolutionAutonomousLatestRun<",
      "fetchEvolutionWorktreeRun<",
      "fetchEvolutionWorkbench<",
    ]) {
      expect(routeSource, read).toContain(read);
    }
    for (const forbidden of [
      "fetchEvolutionWorkspaceSnapshot",
      "fetchSelfEvolutionWorkspaceSnapshot",
      "fetchSelfObservationRun",
      "EventSource",
      "refetchInterval",
      '"/api/evolution/',
    ]) {
      expect(routeSource, forbidden).not.toContain(forbidden);
    }
  });
});
