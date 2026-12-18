/** @vitest-environment happy-dom */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { SessionQueryResponse } from "../api/types";
import { useSessionSearchQuery } from "./useSessionSearchQuery";

vi.mock("../api/chat", () => ({
  querySessions: vi.fn(),
}));

import { querySessions } from "../api/chat";
const querySessionsMock = vi.mocked(querySessions);

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function page(items: Array<{ id: string }>, nextCursor: string, totalEstimate: number): SessionQueryResponse {
  return {
    items: items.map((entry) => ({ id: entry.id })) as SessionQueryResponse["items"],
    nextCursor,
    totalEstimate,
    filters: { q: "", agentId: "", sessionKind: "", state: "", sort: "updatedAt_desc", limit: 50, cursor: "" },
  };
}

let container: HTMLDivElement;
let root: Root;

type Probe = {
  sessions: Array<{ id: string }>;
  hasMore: boolean;
  totalEstimate?: number;
  loadMore: () => void;
  isLoadingMore: boolean;
  isLoading: boolean;
  searchError?: string;
  retrySearch: () => Promise<unknown>;
};

function renderProbe(initial: { queryText: string; filters?: { agentId: string; teamId: string } }) {
  const probe: Probe = {
    sessions: [],
    hasMore: false,
    totalEstimate: undefined,
    loadMore: () => {},
    isLoadingMore: false,
    isLoading: false,
    retrySearch: async () => {},
  };
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  function Probe({ queryText, filters }: { queryText: string; filters: { agentId: string; teamId: string } }) {
    const result = useSessionSearchQuery({ queryText, filters, enabled: true });
    probe.sessions = result.sessions;
    probe.hasMore = result.hasMore;
    probe.totalEstimate = result.totalEstimate;
    probe.loadMore = () => void result.loadMore();
    probe.isLoadingMore = result.isLoadingMore;
    probe.isLoading = result.isLoading;
    probe.searchError = result.searchError;
    probe.retrySearch = result.retrySearch;
    return null;
  }
  act(() => {
    root.render(
      <QueryClientProvider client={client}>
        <Probe queryText={initial.queryText} filters={initial.filters ?? { agentId: "", teamId: "" }} />
      </QueryClientProvider>,
    );
  });
  return {
    probe,
    setQuery: (queryText: string) => {
      act(() => {
        root.render(
          <QueryClientProvider client={client}>
            <Probe queryText={queryText} filters={initial.filters ?? { agentId: "", teamId: "" }} />
          </QueryClientProvider>,
        );
      });
    },
    client,
  };
}

describe("useSessionSearchQuery", () => {
  beforeEach(() => {
    querySessionsMock.mockReset();
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
  });

  it("debounces the raw query and merges cursor pages with totalEstimate", async () => {
    querySessionsMock
      .mockResolvedValueOnce(page([{ id: "session-1" }, { id: "session-2" }], "2", 3))
      .mockResolvedValueOnce(page([{ id: "session-1" }, { id: "session-2" }], "2", 3))
      .mockResolvedValueOnce(page([{ id: "session-3" }], "", 3));

    const { probe, setQuery } = renderProbe({ queryText: "重构" });

    // Only the debounced value hits the API: one call so far, with q attached.
    await vi.waitFor(() => {
      expect(querySessionsMock).toHaveBeenCalledTimes(1);
      expect(querySessionsMock.mock.calls[0]?.[0]).toMatchObject({ q: "重构", limit: 50, cursor: "" });
      expect(probe.hasMore).toBe(true);
      expect(probe.totalEstimate).toBe(3);
    });

    // Retyping within the debounce window collapses into one request.
    setQuery("重构会");
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 260));
    });
    await vi.waitFor(() => {
      expect(querySessionsMock).toHaveBeenCalledTimes(2);
    });
    expect(querySessionsMock.mock.calls[1]?.[0]).toMatchObject({ q: "重构会" });

    probe.loadMore();
    await vi.waitFor(() => {
      expect(querySessionsMock).toHaveBeenCalledTimes(3);
      expect(querySessionsMock.mock.calls[2]?.[0]).toMatchObject({ cursor: "2" });
      expect(probe.sessions.map((session) => session.id)).toEqual(["session-1", "session-2", "session-3"]);
      expect(probe.hasMore).toBe(false);
    });
  });

  it("withdraws old hits and pagination immediately while a new query is debouncing", async () => {
    querySessionsMock.mockResolvedValue(page([{ id: "old-hit" }], "next", 2));
    const { probe, setQuery } = renderProbe({ queryText: "old" });
    await vi.waitFor(() => expect(probe.sessions.map((session) => session.id)).toEqual(["old-hit"]));
    expect(probe.hasMore).toBe(true);
    setQuery("new");
    expect(probe.sessions).toEqual([]);
    expect(probe.hasMore).toBe(false);
    expect(probe.totalEstimate).toBeUndefined();
    expect(probe.isLoading).toBe(true);
    expect(querySessionsMock).toHaveBeenCalledTimes(1);
  });

  it("retries the initial failed query and hides its error when text changes", async () => {
    querySessionsMock.mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce(page([{ id: "recovered" }], "", 1));
    const { probe, setQuery } = renderProbe({ queryText: "first" });
    await vi.waitFor(() => expect(probe.searchError).toBe("offline"));
    expect(probe.sessions).toEqual([]);
    setQuery("changed");
    expect(probe.searchError).toBeUndefined();
    expect(probe.isLoading).toBe(true);
    setQuery("first");
    expect(probe.searchError).toBe("offline");
    await act(async () => { await probe.retrySearch(); });
    await vi.waitFor(() => {
      expect(probe.sessions.map((session) => session.id)).toEqual(["recovered"]);
      expect(probe.searchError).toBeUndefined();
    });
    expect(querySessionsMock.mock.calls.map(([params]) => params?.q)).toEqual(["first", "first"]);
  });

  it("retries only the failed next-page cursor and keeps the loaded page", async () => {
    querySessionsMock.mockResolvedValueOnce(page([{ id: "first-hit" }], "next", 2))
      .mockRejectedValueOnce(new Error("page offline"))
      .mockResolvedValueOnce(page([{ id: "second-hit" }], "", 2));
    const { probe } = renderProbe({ queryText: "pages" });
    await vi.waitFor(() => expect(probe.sessions.map((session) => session.id)).toEqual(["first-hit"]));
    await act(async () => { probe.loadMore(); });
    await vi.waitFor(() => expect(probe.searchError).toBe("page offline"));
    expect(probe.sessions.map((session) => session.id)).toEqual(["first-hit"]);
    await act(async () => { await probe.retrySearch(); });
    await vi.waitFor(() => {
      expect(probe.sessions.map((session) => session.id)).toEqual(["first-hit", "second-hit"]);
      expect(probe.searchError).toBeUndefined();
    });
    expect(querySessionsMock.mock.calls.map(([params]) => params?.cursor)).toEqual(["", "next", "next"]);
  });

  it("keeps the known total estimate when a trailing page reports zero", async () => {
    querySessionsMock
      .mockResolvedValueOnce(page([{ id: "first-hit" }], "next", 50))
      .mockResolvedValueOnce(page([], "", 0));
    const { probe } = renderProbe({ queryText: "pages" });
    await vi.waitFor(() => expect(probe.totalEstimate).toBe(50));
    await act(async () => { probe.loadMore(); });
    await vi.waitFor(() => {
      expect(querySessionsMock).toHaveBeenCalledTimes(2);
      expect(probe.hasMore).toBe(false);
      expect(probe.totalEstimate).toBe(50);
    });
  });

  it("never reports a total below the loaded rows across pages", async () => {
    querySessionsMock
      .mockResolvedValueOnce(page([{ id: "a" }, { id: "b" }], "next", 1))
      .mockResolvedValueOnce(page([{ id: "c" }], "", 0));
    const { probe } = renderProbe({ queryText: "clamp" });
    await vi.waitFor(() => expect(probe.totalEstimate).toBe(2));
    await act(async () => { probe.loadMore(); });
    await vi.waitFor(() => {
      expect(probe.sessions.map((session) => session.id)).toEqual(["a", "b", "c"]);
      expect(probe.totalEstimate).toBe(3);
    });
  });

  it("forwards agent and team scope filters to the session query", async () => {
    querySessionsMock.mockResolvedValue(page([], "", 0));
    renderProbe({ queryText: "", filters: { agentId: "agent-9", teamId: "team-1" } });

    await vi.waitFor(() => {
      expect(querySessionsMock).toHaveBeenCalledTimes(1);
    });
    expect(querySessionsMock.mock.calls[0]?.[0]).toMatchObject({ agentId: "agent-9", teamId: "team-1" });
  });
});
