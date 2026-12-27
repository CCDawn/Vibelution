/** @vitest-environment happy-dom */
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type {
  PlatformVersionFrame,
  PlatformVersionSnapshot,
  PlatformVersionStreamState,
} from "../api/platformVersion";
import { queryKeys } from "../api/queryKeys";
import { PlatformVersionRoute } from "./PlatformVersionRoute";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import routeSource from "./PlatformVersionRoute.tsx?raw";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const api = vi.hoisted(() => ({
  fetchPlatformVersionSnapshot: vi.fn(),
  resolvePlatformVersionLanguage: vi.fn(),
  subscribePlatformVersionEvents: vi.fn(),
}));

vi.mock("../api/platformVersion", () => api);

type SubscribeOptions = {
  onFrame: (frame: PlatformVersionFrame) => void;
  onStateChange?: (state: PlatformVersionStreamState) => void;
};

type Subscription = SubscribeOptions & {
  unsubscribe: ReturnType<typeof vi.fn>;
};

function snapshot(
  version: string,
  build = 1,
  options: { fileVersion?: string; fileBehind?: boolean } = {},
): PlatformVersionSnapshot {
  const fileVersion = options.fileVersion ?? version;
  return {
    ledgerPath: "/tmp/platform-version/ledger.jsonl",
    currentVersion: version,
    build,
    cadence: { major: 3, minor: 6, patch: 1, patchPerMinor: 5, minorPerMajor: 10 },
    progress: { patchInMinor: 1, minorInMajor: 6 },
    fileVersion,
    fileBehind: options.fileBehind ?? false,
    unreleasedPending: false,
    unreleasedSummary: "",
    entries: [
      {
        seq: build,
        version,
        build,
        head_sha: "0123456789abcdef",
        head_subject: "test subject",
        kind: "feature",
        summary: `change ${version}`,
        changelog_digest: "",
        recorded_at: "2026-12-01T00:00:00+00:00",
        anchor: "settle",
      },
    ],
  };
}

describe("PlatformVersionRoute live reading", () => {
  it("loads the responsive history styles even on a direct visit", () => {
    expect(routeSource).toContain('import "../design/route-css/workbench-secondary.tailwind.css"');
    const secondaryCss = readFileSync(resolve(import.meta.dirname, "../design/route-css/workbench-secondary.tailwind.css"), "utf8");
    expect(secondaryCss).toContain('@source "../../routes/PlatformVersionRoute.styles.ts"');
  });

  let host: HTMLDivElement;
  let root: Root;
  let client: QueryClient;
  let subscribers: Subscription[];

  beforeEach(() => {
    subscribers = [];
    api.fetchPlatformVersionSnapshot.mockReset();
    api.resolvePlatformVersionLanguage.mockReset();
    api.subscribePlatformVersionEvents.mockReset();
    api.resolvePlatformVersionLanguage.mockReturnValue("zh");
    api.subscribePlatformVersionEvents.mockImplementation((options: SubscribeOptions) => {
      options.onStateChange?.("connecting");
      const unsubscribe = vi.fn();
      subscribers.push({ ...options, unsubscribe });
      return unsubscribe;
    });
    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
    client = new QueryClient({
      defaultOptions: { queries: { retry: false, gcTime: Infinity } },
    });
    client.setQueryData(queryKeys.backendHealth(), {
      status: "ok",
      runningVersion: "9.2.1",
      servingRelease: "release-8fb7a9925f",
      activeRelease: "release-newer1234",
      releaseStale: true,
      servingSource: "release",
      backendStartedAt: "2026-11-26T10:00:00Z",
    });
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    client.clear();
    host.remove();
    vi.clearAllMocks();
  });

  async function flushUi() {
    await act(async () => {
      await new Promise<void>((resolve) => setTimeout(resolve, 0));
    });
  }

  async function renderRoute() {
    await act(async () => {
      root.render(
        <QueryClientProvider client={client}>
          <PlatformVersionRoute />
        </QueryClientProvider>,
      );
      await new Promise<void>((resolve) => setTimeout(resolve, 0));
    });
  }

  it("translates generated ledger baseline summaries in Chinese", async () => {
    const data = snapshot("8.7.3");
    Object.assign(data.entries[0], { kind: "baseline", summary: "Ledger baseline adopted at 8.7.3." });
    api.fetchPlatformVersionSnapshot.mockResolvedValue(data);
    await renderRoute();
    await flushUi();
    expect(host.textContent).toContain("从 8.7.3 开始记录工作台版本。");
    expect(host.textContent).not.toContain("Ledger baseline");
    expect(host.textContent).toContain("工作台变更记录");
    expect(host.textContent).toContain("运行中的前端构建");
    const details = host.querySelector<HTMLDetailsElement>("details[data-version-details]")!;
    expect(details.open).toBe(false);
    expect(details.textContent).toContain("小版本进度");
    expect(details.querySelector('[data-version-kind="running-frontend-build"]')).toBeNull();
    expect(host.textContent).toContain("桌面应用版本");
    expect(host.textContent).toContain("工作台记录版本");
  });

  it("shows the backend running version and keeps the workbench record version explicit", async () => {
    api.fetchPlatformVersionSnapshot.mockResolvedValue(snapshot("9.2.3", 12, {
      fileVersion: "9.2.1",
      fileBehind: true,
    }));
    await renderRoute();
    await waitForText("9.2.3");

    const running = host.querySelector('[data-version-kind="running-version"]');
    expect(running?.getAttribute("data-running-state")).toBe("reported");
    expect(running?.textContent).toContain("运行版本");
    expect(running?.textContent).toContain("v9.2.1");
    expect(running?.textContent).not.toContain("9.2.3");

    const recorded = host.querySelector('[data-version-kind="workbench-record-version"]');
    expect(recorded?.textContent).toContain("工作台记录版本");
    expect(recorded?.closest("details")?.open).toBe(false);
    expect(recorded?.textContent).toContain("v9.2.3");

    const file = host.querySelector('[data-version-kind="version-file"]');
    expect(file?.getAttribute("data-version-relation")).toBe("match");
    expect(file?.textContent).toContain("版本文件: v9.2.1");
    expect(file?.textContent).toContain("与运行版本一致");
    expect(file?.textContent).toContain("与工作台记录版本不同步");
  });

  it("makes a version-file and running-version mismatch identifiable", async () => {
    api.fetchPlatformVersionSnapshot.mockResolvedValue(snapshot("9.2.3", 12, {
      fileVersion: "9.2.4",
      fileBehind: false,
    }));
    await renderRoute();
    await waitForText("9.2.4");

    const file = host.querySelector('[data-version-kind="version-file"]');
    expect(file?.getAttribute("data-version-relation")).toBe("differ");
    expect(file?.textContent).toContain("版本文件: v9.2.4");
    expect(file?.textContent).toContain("与运行版本不一致");
    expect(file?.textContent).toContain("与工作台记录版本同步");
  });

  it("does not treat the ledger record version as running when an older backend omits it", async () => {
    client.setQueryData(queryKeys.backendHealth(), {
      status: "ok",
      runningVersion: undefined,
      servingRelease: "release-8fb7a9925f",
      servingSource: "release",
    });
    api.fetchPlatformVersionSnapshot.mockResolvedValue(snapshot("9.2.3", 12, {
      fileVersion: "9.2.1",
      fileBehind: true,
    }));
    await renderRoute();
    await waitForText("9.2.3");

    const running = host.querySelector('[data-version-kind="running-version"]');
    expect(running?.getAttribute("data-running-state")).toBe("unreported");
    expect(running?.textContent).toContain("未知");
    expect(running?.textContent).not.toContain("9.2.3");
    expect(host.textContent).toContain("旧后端未报告运行版本");

    const recorded = host.querySelector('[data-version-kind="workbench-record-version"]');
    expect(recorded?.textContent).toContain("工作台记录版本");
    expect(recorded?.textContent).toContain("v9.2.3");

    const file = host.querySelector('[data-version-kind="version-file"]');
    expect(file?.getAttribute("data-version-relation")).toBe("unknown-running");
    expect(file?.textContent).toContain("运行版本未知，无法比较");
  });

  function statusText(): string {
    return host.querySelector('[data-vui="status-chip"]')?.textContent?.trim() ?? "";
  }

  function findButton(label: string): HTMLButtonElement {
    const target = Array.from(host.querySelectorAll<HTMLButtonElement>("button"))
      .find((node) => node.textContent?.trim() === label);
    if (!target) throw new Error(`Button not found: ${label}`);
    return target;
  }

  async function waitForText(expected: string) {
    for (let attempt = 0; attempt < 20; attempt += 1) {
      if (host.textContent?.includes(expected)) return;
      await flushUi();
    }
    expect(host.textContent).toContain(expected);
  }

  async function waitForStatus(expected: string) {
    for (let attempt = 0; attempt < 20; attempt += 1) {
      if (statusText() === expected) return;
      await flushUi();
    }
    expect(statusText()).toBe(expected);
  }

  it("renders snapshot and stream frames, refetches after settlement, and unsubscribes on unmount", async () => {
    api.fetchPlatformVersionSnapshot
      .mockResolvedValueOnce(snapshot("3.6.1", 1))
      .mockResolvedValueOnce(snapshot("3.6.3", 3));
    await renderRoute();

    await waitForStatus("正在连接实时更新");
    expect(host.textContent).toContain("3.6.1");
    expect(host.querySelector('[data-vui="status-chip"]')?.getAttribute("role")).toBe("status");
    expect(subscribers).toHaveLength(1);

    await act(async () => subscribers[0].onStateChange?.("connected"));
    expect(statusText()).toBe("实时");

    await act(async () => subscribers[0].onFrame({
      type: "version.snapshot",
      snapshot: snapshot("3.6.2", 2),
    }));
    await waitForText("3.6.2");
    expect(host.textContent).not.toContain("3.6.1");

    await act(async () => subscribers[0].onFrame({
      type: "version.settled",
      entry: snapshot("3.6.3", 3).entries[0],
    }));
    await waitForText("3.6.3");
    expect(api.fetchPlatformVersionSnapshot).toHaveBeenCalledTimes(2);

    await act(async () => root.unmount());
    expect(subscribers[0].unsubscribe).toHaveBeenCalledTimes(1);
    root = createRoot(host);
  });

  it("keeps the last snapshot while reconnecting and makes refresh reconnect immediately", async () => {
    api.fetchPlatformVersionSnapshot
      .mockResolvedValueOnce(snapshot("3.6.1", 1))
      .mockResolvedValueOnce(snapshot("3.6.4", 4))
      .mockResolvedValueOnce(snapshot("3.6.5", 5));
    await renderRoute();
    await waitForText("3.6.1");
    await act(async () => subscribers[0].onStateChange?.("connected"));
    expect(statusText()).toBe("实时");

    await act(async () => subscribers[0].onStateChange?.("reconnecting"));
    expect(statusText()).toBe("实时连接中断，正在重连");
    expect(host.textContent).toContain("3.6.1");

    await act(async () => findButton("刷新").click());
    await waitForText("3.6.4");
    expect(api.fetchPlatformVersionSnapshot).toHaveBeenCalledTimes(2);
    expect(subscribers).toHaveLength(2);
    expect(subscribers[0].unsubscribe).toHaveBeenCalledTimes(1);
    expect(statusText()).toBe("实时连接中断，正在重连");

    await act(async () => subscribers[1].onStateChange?.("connected"));
    expect(statusText()).toBe("实时");
    expect(host.textContent).toContain("3.6.4");

    await act(async () => findButton("刷新").click());
    await waitForText("3.6.5");
    expect(api.fetchPlatformVersionSnapshot).toHaveBeenCalledTimes(3);
    expect(subscribers).toHaveLength(2);
    expect(statusText()).toBe("实时");
  });

  it("shows unavailable state for a terminal stream failure and retries from refresh", async () => {
    api.fetchPlatformVersionSnapshot
      .mockResolvedValueOnce(snapshot("3.6.1", 1))
      .mockResolvedValueOnce(snapshot("3.6.6", 6));
    await renderRoute();
    await waitForText("3.6.1");
    await act(async () => subscribers[0].onStateChange?.("connected"));

    await act(async () => subscribers[0].onStateChange?.("unavailable"));
    expect(statusText()).toBe("实时更新不可用，显示最近数据");
    expect(host.textContent).toContain("3.6.1");

    await act(async () => findButton("刷新").click());
    await waitForText("3.6.6");
    expect(subscribers).toHaveLength(2);
    expect(subscribers[0].unsubscribe).toHaveBeenCalledTimes(1);
    expect(statusText()).toBe("实时连接中断，正在重连");

    await act(async () => subscribers[1].onStateChange?.("connected"));
    expect(statusText()).toBe("实时");
  });

  it("renders English connecting, reconnecting, and unavailable copy when the UI language is en", async () => {
    api.resolvePlatformVersionLanguage.mockReturnValue("en");
    api.fetchPlatformVersionSnapshot.mockResolvedValueOnce(snapshot("8.6.2", 12));
    await renderRoute();

    await waitForStatus("Connecting to live updates");
    expect(host.textContent).toContain("Workbench change history");
    expect(host.textContent).toContain("Running frontend build");
    expect(host.textContent).toContain("desktop app version");
    expect(host.textContent).toContain("Running version");
    expect(host.textContent).toContain("v9.2.1");
    expect(host.textContent).toContain("Workbench recorded version");
    expect(host.textContent).toContain("8.6.2");
    expect(host.textContent).toContain("Version file");
    expect(host.textContent).toContain("Running frontend build");
    expect(host.textContent).toContain("8fb7a9925f");

    await act(async () => subscribers[0].onStateChange?.("connected"));
    expect(statusText()).toBe("Live");

    await act(async () => subscribers[0].onStateChange?.("reconnecting"));
    expect(statusText()).toBe("Live connection lost. Reconnecting.");

    await act(async () => subscribers[0].onStateChange?.("unavailable"));
    expect(statusText()).toBe("Live updates unavailable. Showing the last snapshot.");
  });

  it("reads the running frontend build from the shared health query", async () => {
    api.fetchPlatformVersionSnapshot.mockResolvedValue(snapshot("3.6.1"));
    await renderRoute();
    await waitForText("8fb7a9925f");
    const row = host.querySelector('[data-version-kind="running-frontend-build"]');
    expect(row?.getAttribute("data-build-state")).toBe("reported");
    expect(row?.textContent).toContain("运行中的前端构建");
    expect(row?.textContent).toContain("已发布 newer1234，重启后生效");
  });

  it("does not invent a running build when health data is unavailable", async () => {
    api.fetchPlatformVersionSnapshot.mockResolvedValue(snapshot("3.6.1"));
    client.removeQueries({ queryKey: queryKeys.backendHealth() });
    await renderRoute();
    await waitForText("暂时无法读取");
    const row = host.querySelector('[data-version-kind="running-frontend-build"]');
    expect(row?.getAttribute("data-build-state")).toBe("unavailable");
    expect(row?.textContent).not.toContain("8fb7");

    const running = host.querySelector('[data-version-kind="running-version"]');
    expect(running?.getAttribute("data-running-state")).toBe("unavailable");
    expect(running?.textContent).toContain("暂时无法读取");
    expect(running?.textContent).not.toContain("3.6.1");
  });

  it("shows a load failure status when no snapshot is available", async () => {
    api.fetchPlatformVersionSnapshot.mockRejectedValueOnce(new Error("snapshot unavailable"));
    await renderRoute();

    await waitForStatus("版本读取失败");
    const running = host.querySelector('[data-version-kind="running-version"]');
    expect(running?.getAttribute("data-running-state")).toBe("reported");
    expect(running?.textContent).toContain("v9.2.1");
    const recorded = host.querySelector('[data-version-kind="workbench-record-version"]');
    expect(recorded?.textContent).toContain("—");
    const file = host.querySelector('[data-version-kind="version-file"]');
    expect(file?.getAttribute("data-version-relation")).toBe("unavailable");
  });

  it("keeps API transport details and raw controls out of the route", () => {
    expect(routeSource).not.toContain("/api/platform-version");
    expect(routeSource).not.toContain("fetchWithControl");
    expect(routeSource).not.toContain("EventSource");
    expect(routeSource).not.toContain("console.");
    expect(routeSource).toContain("<VStatusChip");
    expect(routeSource).toContain("<VButton");
  });
});
