/** @vitest-environment happy-dom */
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { queryKeys } from "../api/queryKeys";
import { LauncherShell } from "./LauncherShell";
import { LAUNCHER_UPDATE_MUTATION_KEY } from "./updateBanner";

type BranchInstancesPayload = {
  currentId: string;
  items: Array<{ id: string; current?: boolean }>;
};

const launcherBridge = vi.hoisted(() => {
  type Listener = (snapshot: unknown) => void;
  const listeners = new Set<Listener>();
  return {
    listeners,
    getLauncherBranchInstances: vi.fn(),
    getLauncherStatus: vi.fn(),
    getLauncherFreshness: vi.fn().mockResolvedValue({}),
    getLauncherState: vi.fn(),
    hasLauncherStateBridge: vi.fn(),
    onLauncherStateChanged: vi.fn((listener: Listener) => {
      listeners.add(listener);
      return () => listeners.delete(listener);
    }),
  };
});

vi.mock("../api/launcher", () => launcherBridge);
vi.mock("react-router-dom", () => ({ Outlet: () => null, useNavigate: () => vi.fn(), useLocation: () => ({pathname:"/launcher/assistant"}) }));
vi.mock("./LauncherUpdateTopbar", () => ({ LauncherUpdateTopbar: () => null }));
vi.mock("./LauncherNavigation", () => ({ LauncherNavigation: ({ updateFailed, updateInProgress }: { updateFailed: boolean; updateInProgress?: boolean }) => <><output data-testid="update-failed">{String(updateFailed)}</output><output data-testid="update-in-progress">{String(Boolean(updateInProgress))}</output></> }));
vi.mock("./browserTelemetry", () => ({
  collectBrowserPageSnapshot: () => ({}),
  postBrowserTelemetry: vi.fn(),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function BranchInstancesConsumer() {
  const query = useQuery<BranchInstancesPayload>({
    queryKey: queryKeys.launcherBranchInstances(),
    queryFn: () => launcherBridge.getLauncherBranchInstances(),
  });

  return <output data-testid="branch-items">{query.data?.items.map((item) => item.id).join(",")}</output>;
}

describe("LauncherShell launcher state synchronization", () => {
  let root: Root | null = null;
  let container: HTMLDivElement | null = null;

  beforeEach(() => {
    launcherBridge.listeners.clear();
    launcherBridge.getLauncherBranchInstances.mockReset();
    launcherBridge.getLauncherStatus.mockResolvedValue({});
    launcherBridge.getLauncherState.mockReset();
    launcherBridge.getLauncherState.mockReturnValue(new Promise(() => undefined));
    launcherBridge.hasLauncherStateBridge.mockReturnValue(true);
    launcherBridge.onLauncherStateChanged.mockClear();
  });

  afterEach(async () => {
    if (root) {
      await act(async () => {
        root?.unmount();
      });
    }
    container?.remove();
    root = null;
    container = null;
    launcherBridge.listeners.clear();
  });

  it("projects the latest failed update into navigation and clears it when retry starts", async () => {
    launcherBridge.getLauncherBranchInstances.mockResolvedValue({ currentId: "main", items: [] });
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    await act(async () => {
      root?.render(<QueryClientProvider client={queryClient}><LauncherShell /></QueryClientProvider>);
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    await act(async () => {
      const failure = queryClient.getMutationCache().build(queryClient, { mutationKey: LAUNCHER_UPDATE_MUTATION_KEY, mutationFn: async () => { throw new Error("build failed"); } });
      await failure.execute(undefined).catch(() => undefined);
    });
    await act(async () => { await vi.waitFor(() => expect(container?.querySelector('[data-testid="update-failed"]')?.textContent).toBe("true")); });
    expect(container.querySelector('[data-testid="update-in-progress"]')?.textContent).toBe("false");
    await act(async () => {
      const retry = queryClient.getMutationCache().build(queryClient, { mutationKey: LAUNCHER_UPDATE_MUTATION_KEY, mutationFn: () => new Promise(() => {}) });
      void retry.execute(undefined);
    });
    await act(async () => { await vi.waitFor(() => { expect(container?.querySelector('[data-testid="update-failed"]')?.textContent).toBe("false"); expect(container?.querySelector('[data-testid="update-in-progress"]')?.textContent).toBe("true"); }); });
  });

  it("refetches the shared branch query when a launcher state event arrives", async () => {
    launcherBridge.getLauncherBranchInstances
      .mockResolvedValueOnce({ currentId: "main", items: [] })
      .mockResolvedValue({ currentId: "main", items: [{ id: "branch-1", current: false }] });

    const queryClient = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);

    await act(async () => {
      root?.render(
        <QueryClientProvider client={queryClient}>
          <LauncherShell />
          <BranchInstancesConsumer />
        </QueryClientProvider>,
      );
    });

    await vi.waitFor(() => expect(launcherBridge.getLauncherBranchInstances).toHaveBeenCalledTimes(1));
    expect(container.querySelector("[data-testid='branch-items']")?.textContent).toBe("");
    expect(launcherBridge.onLauncherStateChanged).toHaveBeenCalledTimes(1);
    expect(launcherBridge.listeners.size).toBe(1);
    const invalidate = vi.spyOn(queryClient, "invalidateQueries");

    await act(async () => {
      for (const listener of launcherBridge.listeners) {
        listener({ revision: 2 });
      }
      await Promise.resolve();
      await Promise.resolve();
    });

    await vi.waitFor(() => expect(container.querySelector("[data-testid='branch-items']")?.textContent).toContain("branch-1"));
    expect(launcherBridge.getLauncherBranchInstances).toHaveBeenCalledTimes(2);
    const invalidated = invalidate.mock.calls.map((call) => JSON.stringify(call[0] ?? {}));
    expect(invalidated.some((item) => item.includes("branch-instances"))).toBe(true);
    expect(invalidated.some((item) => item.includes("freshness"))).toBe(false);
    expect(invalidated.some(item => item.includes("project-index"))).toBe(false);
    await act(async () => {
      for (const listener of launcherBridge.listeners) listener({ revision: 2, projectInventoryChanged:true });
    });
    for (const source of ["project-index","task-cards","team-task-cards"]) {
      expect(invalidate).toHaveBeenCalledWith({queryKey:["launcher-assistant",source]});
    }
  });
});
