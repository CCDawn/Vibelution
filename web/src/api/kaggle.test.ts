import { beforeEach, describe, expect, it, vi } from "vitest";
import { fetchJson } from "./client";
import { filingCommand, openCompetition, readResearch, researchCommand, type Competition, type Filing } from "./kaggle";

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

  it("keeps a simulation separate and sends only pinned fields on reconciliation", () => {
    void filingCommand(item,{action:"simulate"});
    const record = {intentId:"1".repeat(32),csvSha256:"b".repeat(64),snapshotId:"d".repeat(64),ref:716,publicScore:"0.8"} as Filing;
    void filingCommand(item,{action:"reconcile",record});
    const [simulation, check]=vi.mocked(fetchJson).mock.calls;
    expect(simulation[0]).toBe("/api/kaggle/campaigns/kg-1/submissions/simulate");
    expect(check[0]).toBe("/api/kaggle/campaigns/kg-1/submissions/reconcile");
    expect(JSON.parse(String(check[1]?.body))).toEqual({...scope,snapshotId:record.snapshotId,intentId:record.intentId,csvSha256:record.csvSha256});
  });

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
