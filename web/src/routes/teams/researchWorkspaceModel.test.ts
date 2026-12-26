import { describe, expect, it } from "vitest";

import { RESEARCH_TEAM_ID } from "../TeamsRoute.canvasData";
import { parseResearchProcessLocation } from "./research-workflow/researchProcessLocation";
import {
  canonicalChallengeCupWorkspaceRouteForEffectiveTeam,
  challengeQuestionDetailRoute,
  isChallengeCupCanonicalizationTeamOwned,
  isChallengeCupWorkspaceCanonicalizationEligible,
  isSameChallengeCupWorkspaceTeam,
  parseResearchWorkspaceView,
  researchCanvasRoute,
  researchSourceCollectionRoute,
  researchWorkspaceStageRoute,
  researchWorkspaceViewLabel,
  teamWorkspaceRoute,
  urlTeamParamIds,
  usesResearchProcessWorkspace,
} from "./researchWorkspaceModel";

describe("researchWorkspaceModel", () => {
  it("accepts only current workspace views and rejects legacy aliases", () => {
    expect(parseResearchWorkspaceView("source_collection")).toBeNull();
    expect(parseResearchWorkspaceView("experiment")).toBeNull();
    expect(parseResearchWorkspaceView("canvas")).toBeNull();
    expect(parseResearchWorkspaceView("workflow")).toBe("workflow");
    expect(parseResearchWorkspaceView("overview")).toBe("overview");
    expect(parseResearchWorkspaceView("not-a-view")).toBeNull();
  });

  it("builds stable Teams deep-link routes onto workflow canvas", () => {
    const home = teamWorkspaceRoute(RESEARCH_TEAM_ID);
    expect(home).toContain(`teamId=${encodeURIComponent(RESEARCH_TEAM_ID)}`);
    expect(home).not.toMatch(/[?&]team=/);
    expect(home).toContain("researchView=workflow");
    expect(home).toContain("workflowId=challenge-cup-research");
    expect(researchSourceCollectionRoute(RESEARCH_TEAM_ID)).toContain("researchView=workflow");
    expect(researchSourceCollectionRoute(RESEARCH_TEAM_ID)).toContain("node=source_finding");
    expect(researchWorkspaceStageRoute(RESEARCH_TEAM_ID, "iteration")).toContain("researchView=workflow");
    expect(researchWorkspaceStageRoute(RESEARCH_TEAM_ID, "iteration")).toContain("node=controlled_run");
    expect(researchWorkspaceStageRoute(RESEARCH_TEAM_ID, "experiment")).toContain("node=hypothesis_design");
    // canvas route opens agents panel on the same workflow shell.
    expect(researchCanvasRoute(RESEARCH_TEAM_ID)).toContain("researchView=workflow");
    expect(researchCanvasRoute(RESEARCH_TEAM_ID)).toContain("panel=agents");
  });

  it("builds a challenge question route the workflow parser can round-trip", () => {
    const route = challengeQuestionDetailRoute(RESEARCH_TEAM_ID, "SCI-096", "stage1-sci-096-v3");

    expect(route).toContain("teamId=research-team");
    expect(route).toContain("researchView=workflow");
    expect(route).toContain("workflowId=challenge-cup-research");
    expect(route).not.toContain("challengeQuestion=");
    expect(route).not.toContain("challengeRun=");

    // Contract: the helper's URL must reopen the same question panel.
    const parsed = parseResearchProcessLocation(new URLSearchParams(route.split("?")[1]));
    expect(parsed.panel).toBe("question");
    expect(parsed.questionId).toBe("SCI-096");
    expect(parsed.runId).toBe("stage1-sci-096-v3");
  });

  it("preserves an explicitly closed responsive inspector during canonicalization", () => {
    const route = canonicalChallengeCupWorkspaceRouteForEffectiveTeam(
      RESEARCH_TEAM_ID,
      new URLSearchParams(
        "teamId=research-team&researchView=workflow&workflowId=challenge-cup-research&inspector=closed",
      ),
    );

    const parsed = parseResearchProcessLocation(
      new URLSearchParams(route.split("?")[1]),
    );
    expect(parsed.inspectorOpen).toBe(false);
    expect(route).toContain("inspector=closed");
  });

  it("labels workspace views for zh and en", () => {
    expect(researchWorkspaceViewLabel("overview", "zh")).toContain("总览");
    expect(researchWorkspaceViewLabel("overview", "en").toLowerCase()).toContain("overview");
  });

  it("preserves focus only when every provided team alias agrees", () => {
    expect(
      isSameChallengeCupWorkspaceTeam(
        RESEARCH_TEAM_ID,
        new URLSearchParams("teamId=research-team&team=research-team&team_id=research-team"),
      ),
    ).toBe(true);
    expect(isSameChallengeCupWorkspaceTeam(RESEARCH_TEAM_ID, new URLSearchParams("team=research-team"))).toBe(true);
    expect(isSameChallengeCupWorkspaceTeam(RESEARCH_TEAM_ID, new URLSearchParams("teamId="))).toBe(false);
    expect(
      isSameChallengeCupWorkspaceTeam(
        RESEARCH_TEAM_ID,
        new URLSearchParams("teamId=research-team&team=other-team"),
      ),
    ).toBe(false);
    expect(
      isSameChallengeCupWorkspaceTeam(
        RESEARCH_TEAM_ID,
        new URLSearchParams("teamId=research-team&teamId=other-team"),
      ),
    ).toBe(false);
  });

  it("collects team params across aliases, trimmed and non-empty", () => {
    expect(urlTeamParamIds(new URLSearchParams("teamId=ai-search-team&teamMode=canvas")))
      .toEqual(["ai-search-team"]);
    expect(urlTeamParamIds(new URLSearchParams("team=research-team&team_id=research-team")))
      .toEqual(["research-team", "research-team"]);
    expect(urlTeamParamIds(new URLSearchParams("teamId=%20%20&teamId=x"))).toEqual(["x"]);
    expect(urlTeamParamIds(new URLSearchParams("researchView=workflow"))).toEqual([]);
  });

  it("keeps canonicalization team-owned so an in-flight switch cannot snap back", () => {
    // Bare landing (no team param): the challenge-cup redirect still fires.
    expect(isChallengeCupCanonicalizationTeamOwned(RESEARCH_TEAM_ID, new URLSearchParams("")))
      .toBe(true);
    // URL names the effective team: retired-view cleanup still fires.
    expect(
      isChallengeCupCanonicalizationTeamOwned(
        RESEARCH_TEAM_ID,
        new URLSearchParams("teamId=research-team&researchView=overview"),
      ),
    ).toBe(true);
    // URL names another team while selectedTeamId still resolves to the
    // challenge-cup team (switch in flight): canonicalization must stand down.
    expect(
      isChallengeCupCanonicalizationTeamOwned(
        RESEARCH_TEAM_ID,
        new URLSearchParams("teamId=ai-search-team&teamMode=canvas"),
      ),
    ).toBe(false);
    expect(
      isChallengeCupCanonicalizationTeamOwned(
        RESEARCH_TEAM_ID,
        new URLSearchParams("teamId=research-team&team=ai-search-team"),
      ),
    ).toBe(false);
  });

  it("still absorbs retired-view deep links that carry no team navigation params", () => {
    // A refresh / shared URL with a retired researchView (no teamView or
    // workflowWorkspace present) stays canonicalization-eligible: discussion
    // converges onto the single workflow shell instead of reviving a surface.
    expect(isChallengeCupWorkspaceCanonicalizationEligible("discussion")).toBe(true);
    expect(isChallengeCupWorkspaceCanonicalizationEligible(null)).toBe(true);
    expect(isChallengeCupWorkspaceCanonicalizationEligible("workflow")).toBe(true);
    const route = canonicalChallengeCupWorkspaceRouteForEffectiveTeam(
      RESEARCH_TEAM_ID,
      new URLSearchParams("teamId=research-team&researchView=discussion"),
    );
    expect(route).toContain("researchView=workflow");
    expect(route).toContain("workflowId=challenge-cup-research");
    expect(route).not.toContain("researchView=discussion");
  });
});

describe("process workspace layout", () => {
  it("gives a single rail to all workflow views and only the Challenge Cup overview", () => {
    expect(usesResearchProcessWorkspace("workflow", false)).toBe(true);
    expect(usesResearchProcessWorkspace("workflow", true)).toBe(true);
    expect(usesResearchProcessWorkspace("overview", true)).toBe(true);
    expect(usesResearchProcessWorkspace("overview", false)).toBe(false);
    expect(usesResearchProcessWorkspace("experiment", true)).toBe(false);
  });
});
