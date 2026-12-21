import { describe, expect, it } from "vitest";

import routeSource from "../EvolutionRoute.tsx?raw";
import autonomousApiSource from "../../api/selfEvolution.ts?raw";
import proposalSource from "./useEvolutionProposalMutations.ts?raw";

describe("evolution mutations contract (T3)", () => {
  it("keeps proposal mutations", () => {
    expect(proposalSource.match(/\buseMutation\(/g) ?? []).toHaveLength(5);
  });

  it("retains historical controls without an autonomous launch", () => {
    expect(autonomousApiSource).not.toContain("startSelfEvolutionAutonomousLoop");
    expect(autonomousApiSource).toContain("encodeURIComponent(payload.runId)");
    expect(autonomousApiSource).toContain("comment: payload.comment ?? \"\"");
  });

  it("keeps EvolutionRoute read-only and detached from write mutations", () => {
    expect(routeSource).not.toContain("useEvolutionRunMutations");
    expect(routeSource).not.toContain("useEvolutionProposalMutations");
    expect(routeSource).not.toContain("useMutation(");
  });
});
