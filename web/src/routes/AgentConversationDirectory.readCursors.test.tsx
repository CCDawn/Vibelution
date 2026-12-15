/** @vitest-environment happy-dom */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React, { act, StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it, vi } from "vitest";

import { markReadCursors, READ_CURSORS_QUERY_KEY, type ReadCursorsPayload } from "../api/readCursors";
import { AgentConversationDirectory } from "./AgentConversationDirectory";

vi.mock("../api/readCursors", async importOriginal => ({
  ...await importOriginal<typeof import("../api/readCursors")>(),
  markReadCursors: vi.fn(),
}));

const empty: ReadCursorsPayload = { schemaVersion: 1, cursors: [], updatedAt: "" };
const populated: ReadCursorsPayload = {
  ...empty, cursors: [{ scopeKind: "conversation", scopeId: "s0", readAt: "2026-12-15T00:00:00Z" }],
};
const cleanup: Array<() => void> = [];
afterEach(() => {
  cleanup.splice(0).forEach(fn => fn());
  vi.resetAllMocks();
  vi.unstubAllGlobals();
});

function mount(snapshot = empty) {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  client.setQueryData(READ_CURSORS_QUERY_KEY, snapshot);
  const root = createRoot(document.createElement("div"));
  cleanup.push(() => { act(() => root.unmount()); client.clear(); });
  return async (count: number) => {
    const sessions = Array.from({ length: count }, (_, i) => ({
      id: "s" + i, title: "", agentId: "a", status: "idle", taskSummary: "", lastActive: "", updatedAt: "", currentPhase: "",
    }));
    if (sessions.length) sessions.push(sessions[0]);
    await act(async () => {
      root.render(<StrictMode><QueryClientProvider client={client}><MemoryRouter>
        <AgentConversationDirectory activeAgentId="" agents={[]} avatarInitials={() => ""}
          filterText="" formatTime={() => ""} lang="zh" resolveModelLabel={() => ""}
          sessions={sessions} statusLabel={value => value} onContextMenu={vi.fn()} onOpenAgent={vi.fn()} />
      </MemoryRouter></QueryClientProvider></StrictMode>);
    });
  };
}

it("initializes once across delayed loads, StrictMode and repeated renders before the reply", async () => {
  let finish!: (data: ReadCursorsPayload) => void;
  vi.mocked(markReadCursors).mockImplementation(() => new Promise(resolve => { finish = resolve; }));
  const render = mount();
  await render(0);
  expect(markReadCursors).not.toHaveBeenCalled();
  await render(3);
  await render(3);
  await render(3);
  expect(markReadCursors).toHaveBeenCalledTimes(1);
  expect(vi.mocked(markReadCursors).mock.calls[0][0].map(entry => entry.scopeId)).toEqual(["s0", "s1", "s2"]);
  await act(async () => { finish(populated); });
  await render(3);
  expect(markReadCursors).toHaveBeenCalledTimes(1);
});

it("does not bootstrap an existing index", async () => {
  await mount(populated)(3);
  expect(markReadCursors).not.toHaveBeenCalled();
});

it("does not spin when the initial write fails", async () => {
  vi.mocked(markReadCursors).mockRejectedValue(new Error("offline"));
  const render = mount();
  await render(2);
  await render(2);
  expect(markReadCursors).toHaveBeenCalledTimes(1);
});

it("keeps all batches within the route limit and sends each conversation once", async () => {
  vi.mocked(markReadCursors).mockResolvedValue(populated);
  await mount()(805);
  expect(vi.mocked(markReadCursors).mock.calls.map(([entries]) => entries.length)).toEqual([400, 400, 5]);
});
