import { describe, expect, it, vi } from "vitest";
import { fetchJson } from "./client";
import { findEvidence } from "./teamEvidence";

vi.mock("./client", () => ({ fetchJson: vi.fn() }));

describe("team evidence search", () => {
  it("sends draft text in a JSON body, with cancellation and a scoped path", async () => {
    const signal = new AbortController().signal;
    const request = { query: "校准", agentId: "member", mode: "suggest" as const, page: 0 };
    await findEvidence("team / a", request, signal);
    expect(fetchJson).toHaveBeenCalledWith("/api/teams/team%20%2F%20a/research-r3/evidence", {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(request), signal,
    });
  });
});
