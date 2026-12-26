import { describe, expect, it } from "vitest";
import type { TeamMember } from "../../api/types";
import { eligibleTeamMembers } from "./TeamKnowledgeCreate";

describe("team library creator", () => {
  const active = { agentId: "a", agentStatus: "active" } as TeamMember;
  const team = {
    teamId: "alpha",
    status: "active",
    members: [active, { ...active, agentStatus: "stale" }, { ...active, agentId: "" }],
  };

  it("offers only active, bound members of the selected team", () => {
    expect(eligibleTeamMembers("alpha", team)).toEqual([active]);
    expect(eligibleTeamMembers("alpha", { ...team, status: "archived" })).toEqual([]);
  });

  it("never reuses the previous team's members while fetching another roster", () => {
    expect(eligibleTeamMembers("beta", team)).toEqual([]);
    expect(eligibleTeamMembers("beta")).toEqual([]);
    expect(eligibleTeamMembers("", team)).toEqual([]);
  });
});
