import { describe, expect, it } from "vitest";
import { mergePendingApprovalIds } from "./usePendingApprovalSessions";

const scope = {
  activeApprovalIds: ["a"], activeSessionId: "a",
  visibleSessions: [{ id: "a" }, { id: "b" }], enabled: true,
};

describe("pending approval badges", () => {
  it("keeps current approvals and only adds visible sessions once", () => {
    expect(mergePendingApprovalIds(scope, ["b", "b", "hidden"])).toEqual(["a", "b"]);
  });

  it("never resurrects a resolved active approval from a stale poll", () => {
    expect(mergePendingApprovalIds({ ...scope, activeApprovalIds: [] }, ["a", "b"])).toEqual(["b"]);
  });

  it("ignores the directory cache when disabled", () => {
    expect(mergePendingApprovalIds({ ...scope, enabled: false }, ["b"])).toEqual(["a"]);
  });
});

it("does not expose cached badges before the session index arrives", () => {
  expect(mergePendingApprovalIds({ ...scope, visibleSessions: undefined }, ["b"])).toEqual(["a"]);
});
