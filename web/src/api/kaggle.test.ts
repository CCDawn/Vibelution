import { beforeEach, describe, expect, it, vi } from "vitest";
import { fetchJson } from "./client";
import { openCompetition, readResearch, researchCommand, type Competition } from "./kaggle";

vi.mock("./client", () => ({ fetchJson: vi.fn() }));

const scope = { teamId: "T1", researchProjectId: "项目 2" };
const item: Competition = {
  ...scope,
  campaignId: "kg-1",
  snapshotId: "c".repeat(64),
  snapshot: { slug: "squares-in-squares", url: "https://www.kaggle.com/competitions/squares-in-squares" },
  latest: null,
  localScoring: true,
};

describe("Kaggle campaign client", () => {
  beforeEach(() => { vi.mocked(fetchJson).mockReset(); });

  it("uses the existing workspace and never starts a run on open or read", () => {
    void openCompetition(scope, item.snapshot.url);
    void readResearch(item);
    const [open, read] = vi.mocked(fetchJson).mock.calls;
    expect(open[0]).toBe("/api/kaggle/campaigns");
    expect(JSON.parse(String(open[1]?.body))).toEqual({ ...scope, url: item.snapshot.url });
    const url = new URL(String(read[0]), "http://127.0.0.1");
    expect(url.pathname).toBe("/api/kaggle/campaigns/kg-1/research");
    expect(Object.fromEntries(url.searchParams)).toEqual(scope);
    expect(read[1]).toBeUndefined();
  });

  it("sends only scoped intent, revision and idempotency key", () => {
    void researchCommand(item, "pause", 4, "one");
    const [url, options] = vi.mocked(fetchJson).mock.calls[0];
    expect(url).toBe("/api/kaggle/campaigns/kg-1/commands");
    expect(JSON.parse(String(options?.body))).toEqual({
      ...scope, snapshotId: item.snapshotId, action: "pause", expectedRevision: 4, key: "one",
    });
  });
});
