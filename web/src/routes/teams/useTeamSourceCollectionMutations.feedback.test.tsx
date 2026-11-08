/** @vitest-environment happy-dom */
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { useOperationFeedbackStore } from "../../app/operationFeedback";
import { useTeamSourceCollectionMutations } from "./useTeamSourceCollectionMutations";

const api = vi.hoisted(() => ({ record: vi.fn(), importRecord: vi.fn(), open: vi.fn() }));
vi.mock("../../api/dataProcessing", async original => ({
  ...await original<typeof import("../../api/dataProcessing")>(),
  recordDataProcessingCollectionOutput: api.record,
}));
vi.mock("../../api/sourceCollection", async original => ({
  ...await original<typeof import("../../api/sourceCollection")>(),
  importDataRecordAsSourceCandidate: api.importRecord,
  openSourceCollectionStorage: api.open,
}));
Object.assign(globalThis, { IS_REACT_ACT_ENVIRONMENT: true });

let root: Root;
let client: QueryClient;
let mutations: ReturnType<typeof useTeamSourceCollectionMutations>;
const updateDraft = vi.fn();
function Probe() {
  mutations = useTeamSourceCollectionMutations({
    sourceCollectionOwnerAgentId: "owner",
    sourceCollectionExtractorAgentId: "extractor",
    sourceCollectionRelationMapperAgentId: "mapper",
    sourceCollectionDraftTopic: "topic",
    sourceCollectionDraftMaxResultsPerQuery: 2,
    setSelectedSourceCollectionRunId: vi.fn(),
    setSourceCollectionOutputDraft: updateDraft,
    scrollSourceCollectionPanelIntoView: vi.fn(),
  });
  return null;
}

beforeEach(async () => {
  vi.resetAllMocks();
  useOperationFeedbackStore.setState({ notices: [], toasts: [] });
  client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  root = createRoot(document.createElement("div"));
  await act(async () => root.render(<QueryClientProvider client={client}><Probe /></QueryClientProvider>));
});
afterEach(async () => { await act(async () => root.unmount()); client.clear(); });

const writeInput = {
  teamId: "team-a", runId: "run-a",
  draft: { assignmentId: "assignment-a", sourceType: "paper", title: "title", sourceRef: "ref", rawLocation: "path", summary: "summary", notes: "notes" },
};

it("reports an open-directory request failure without repeating the request", async () => {
  api.open.mockRejectedValueOnce(new TypeError("connection lost"));
  await act(async () => {
    await mutations.openSourceCollectionStorageMutation.mutateAsync({ teamId: "team-a", runId: "run-a", target: "run_directory" }).catch(() => undefined);
  });
  expect(api.open).toHaveBeenCalledTimes(1);
  expect(useOperationFeedbackStore.getState().notices[0]).toMatchObject({ tone: "error", message: "connection lost" });
});

it("does not report a successful writeback when candidate import fails after the record write", async () => {
  api.record.mockResolvedValueOnce({ createdRecords: [{ recordId: "record-a" }] });
  api.importRecord.mockRejectedValueOnce(new Error("candidate import refused"));
  await act(async () => {
    await mutations.recordSourceCollectionOutputMutation.mutateAsync(writeInput).catch(() => undefined);
  });
  expect(api.record).toHaveBeenCalledTimes(1);
  expect(updateDraft).not.toHaveBeenCalled();
  expect(useOperationFeedbackStore.getState().notices[0].message).toBe("candidate import refused");
  expect(useOperationFeedbackStore.getState().toasts.some(item => item.tone === "success")).toBe(false);
});

it("toasts the confirmed writeback without adding it to notification history", async () => {
  api.record.mockResolvedValueOnce({ createdRecords: [{ recordId: "record-a" }] });
  api.importRecord.mockResolvedValueOnce({});
  await act(async () => { await mutations.recordSourceCollectionOutputMutation.mutateAsync(writeInput); });
  expect(updateDraft).toHaveBeenCalledTimes(1);
  expect(useOperationFeedbackStore.getState().toasts[0]).toMatchObject({ tone: "success", message: expect.stringContaining("1 条资料记录 / 1 个候选") });
  expect(useOperationFeedbackStore.getState().notices).toEqual([]);
});
