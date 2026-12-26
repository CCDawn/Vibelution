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

function abortablePending(init?: { signal?: AbortSignal }) {
  return new Promise<SessionQueryResponse>((_resolve, reject) => {
    const abort = () => reject(new Error("aborted"));
    if (init?.signal?.aborted) {
      abort();
      return;
    }
    init?.signal?.addEventListener("abort", abort, { once: true });
  });
}

function renderProbe(initial: {
  queryText: string;
  filters?: { agentId: string; teamId: string };
}) {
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
  let props = {
    queryText: initial.queryText,
    filters: initial.filters ?? { agentId: "", teamId: "" },
    enabled: true,
  };
  function Probe({ queryText, filters, enabled }: typeof props) {
    const result = useSessionSearchQuery({ queryText, filters, enabled });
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
  const render = () => {
    act(() => {
      root.render(
        <QueryClientProvider client={client}>
          <Probe {...props} />
        </QueryClientProvider>,
      );
    });
  };
  render();
  return {
    probe,
    setQuery: (queryText: string) => {
      props = { ...props, queryText };
      render();
    },
    setFilters: (filters: { agentId: string; teamId: string }) => {
      props = { ...props, filters };
      render();
    },
    setEnabled: (enabled: boolean) => {
      props = { ...props, enabled };
      render();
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

  it.each(["keyword", "filter", "both", "backspace", "close"] as const)(
    "aborts only the obsolete request and resumes the right query (%s)",
    async (action) => {
      querySessionsMock.mockImplementation((_params, init) => abortablePending(init));
      const { setQuery, setFilters, setEnabled } = renderProbe({ queryText: "old" });
      await vi.waitFor(() => expect(querySessionsMock).toHaveBeenCalledTimes(1));
      const signal = querySessionsMock.mock.calls[0][1]?.signal;
      expect(signal?.aborted).toBe(false);

      if (action === "close") setEnabled(false);
      else if (action !== "filter") setQuery("new");
      if (action === "filter" || action === "both") setFilters({ agentId: "agent", teamId: "team" });
      expect(signal?.aborted).toBe(true);
      if (action !== "filter") expect(querySessionsMock).toHaveBeenCalledTimes(1);
      if (action === "close") setEnabled(true);
      if (action === "backspace") setQuery("old");

      await vi.waitFor(() => expect(querySessionsMock).toHaveBeenCalledTimes(2));
      const [params, init] = querySessionsMock.mock.calls[1];
      expect(params?.q).toBe(action === "keyword" || action === "both" ? "new" : "old");
      if (action === "both" || action === "filter") expect(params).toMatchObject({ agentId: "agent", teamId: "team" });
      expect(init?.signal?.aborted).toBe(false);
    },
  );

  it("keeps a shared request alive until its last observer leaves", async () => {
    querySessionsMock.mockImplementation((_params, init) => abortablePending(init));
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    function Reader({ enabled }: { enabled: boolean }) {
      useSessionSearchQuery({ queryText: "shared", filters: { agentId: "", teamId: "" }, enabled });
      return null;
    }
    const render = (first: boolean, second: boolean) => act(() => root.render(
      <QueryClientProvider client={client}>
        <Reader enabled={first} /><Reader enabled={second} />
      </QueryClientProvider>,
    ));
    render(true, true);
    await vi.waitFor(() => expect(querySessionsMock).toHaveBeenCalledTimes(1));
    const signal = querySessionsMock.mock.calls[0][1]?.signal;
    render(false, true);
    expect(signal?.aborted).toBe(false);
    render(false, false);
    expect(signal?.aborted).toBe(true);
    expect(querySessionsMock).toHaveBeenCalledTimes(1);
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
