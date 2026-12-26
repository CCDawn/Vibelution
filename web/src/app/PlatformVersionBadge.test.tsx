/** @vitest-environment happy-dom */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { PlatformVersionBadge } from "./PlatformVersionBadge";
import type { BackendHealth } from "../api/types";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const platformVersion = vi.hoisted(() => ({ fetchJson: vi.fn() }));
vi.mock("../api/client", () => platformVersion);

const health: BackendHealth = {
  status: "ok",
  servingRelease: "release-8fb7a9925f",
  activeRelease: "release-newer1234",
  releaseStale: true,
  servingSource: "release",
  backendStartedAt: "2026-11-26T10:00:00Z",
};

let root: Root;
let host: HTMLDivElement;
let client: QueryClient;

async function mount(props: { health?: BackendHealth; freshnessAction?: string; lang?: string } = {}) {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  const element = (
    <QueryClientProvider client={client}>
      <PlatformVersionBadge
        health={props.health}
        freshnessAction={props.freshnessAction as never}
        lang={props.lang ?? "zh"}
      />
    </QueryClientProvider>
  );
  await act(async () => root.render(element));
  await act(async () => {
    await Promise.resolve();
    await new Promise((resolve) => setTimeout(resolve, 10));
  });
}

beforeEach(() => {
  platformVersion.fetchJson.mockReset().mockResolvedValue({ currentVersion: "3.6.1", build: 12 });
});
afterEach(async () => {
  await act(async () => root?.unmount());
  host?.remove();
  client?.clear();
});

function badge() {
  return host.querySelector("[data-serving-source]") as HTMLElement | null;
}

describe("PlatformVersionBadge layered action marker", () => {
  it("keeps build ids behind an accessible details button", async () => {
    await mount({ health, freshnessAction: "none" });
    expect(badge()?.textContent).toBe("本地 v3.6.1");
    expect(badge()?.getAttribute("aria-label")).toBe("本地版本详情 v3.6.1");
    await act(async () => badge()?.click());
    expect(document.body.textContent).toContain("记录序号 12");
    expect(document.body.textContent).toContain("8fb7a9925f");
    expect(document.body.textContent).toContain("工作台变更记录");
    expect(document.body.textContent).toContain("运行中的前端构建");
    expect(document.body.textContent).toContain("桌面应用版本");
  });

  it("waits for the existing health poll to report feature readiness", async () => {
    await mount({ health: { ...health, routesReady: false } });
    expect(platformVersion.fetchJson).not.toHaveBeenCalled();
    await act(async () => root.render(
      <QueryClientProvider client={client}>
        <PlatformVersionBadge health={{ ...health, routesReady: true }} />
      </QueryClientProvider>,
    ));
    expect(platformVersion.fetchJson).toHaveBeenCalledOnce();
  });

  it("shows 待重启 only for restart_backend and replace_shell, even though health is stale", async () => {
    await mount({ health, freshnessAction: "restart_backend" });
    expect(badge()?.querySelector("[data-badge-action='restart']")?.textContent).toBe("待重启");

    await act(async () => root.render(
      <QueryClientProvider client={client}>
        <PlatformVersionBadge health={health} freshnessAction="replace_shell" lang="zh" />
      </QueryClientProvider>,
    ));
    expect(badge()?.querySelector("[data-badge-action='restart']")?.textContent).toBe("待重启");
    expect(badge()?.dataset.servingStale).toBe("1");
  });

  it("shows 待刷新 for reload_page instead of 待重启", async () => {
    await mount({ health, freshnessAction: "reload_page" });
    expect(badge()?.querySelector("[data-badge-action='refresh']")?.textContent).toBe("待刷新");
    expect(badge()?.querySelector("[data-badge-action='restart']")).toBeNull();
    expect(badge()?.dataset.servingStale).toBe("0");
  });

  it("stays silent for none even when health reports a stale release pointer", async () => {
    await mount({ health, freshnessAction: "none" });
    expect(badge()?.querySelector("[data-badge-action]")).toBeNull();
    expect(badge()?.textContent).not.toContain("待重启");
  });

  it("keeps the legacy-tree fallback marker independent of the decision", async () => {
    await mount({
      health: { ...health, servingSource: "legacy-dist", releaseStale: false, activeRelease: "" },
      freshnessAction: "none",
    });
    expect(badge()?.querySelector("[data-badge-action='fallback']")?.textContent).toBe("旧产物");
  });

  it("without the layered prop keeps the historical releaseStale behavior", async () => {
    await mount({ health });
    expect(badge()?.querySelector("[data-badge-action='restart']")?.textContent).toBe("待重启");

    await act(async () => root.render(
      <QueryClientProvider client={client}>
        <PlatformVersionBadge health={{ ...health, releaseStale: false }} lang="zh" />
      </QueryClientProvider>,
    ));
    expect(badge()?.querySelector("[data-badge-action]")).toBeNull();
  });

  it("renders the English labels in English mode", async () => {
    await mount({ health, freshnessAction: "reload_page", lang: "en" });
    expect(badge()?.querySelector("[data-badge-action='refresh']")?.textContent).toBe("refresh");
    await act(async () => badge()?.click());
    expect(document.body.textContent).toContain("Workbench change history");
    expect(document.body.textContent).toContain("Running frontend build");
    expect(document.body.textContent).toContain("desktop app version");
  });
  it("keeps an actionable entry when the snapshot is unavailable and recovers on recheck", async () => {
    platformVersion.fetchJson.mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce({ currentVersion: "3.6.1", build: 12 });
    await mount({ health, freshnessAction: "none" });
    expect(badge()?.dataset.versionState).toBe("unavailable");
    expect(badge()?.textContent).toContain("本地版本");
    expect(badge()?.querySelector("[data-badge-action='recheck']")?.textContent).toBe("待重查");
    await act(async () => badge()?.click());
    expect(document.body.textContent).toContain("本地版本快照暂时无法读取");
    const retry = [...document.querySelectorAll("button")].find((node) => node.textContent?.trim() === "重新检测") as HTMLButtonElement | undefined;
    expect(retry).toBeTruthy();
    await act(async () => {
      retry?.click();
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(badge()?.dataset.versionState).toBe("ready");
    expect(badge()?.textContent).toContain("本地 v3.6.1");
    expect(badge()?.querySelector("[data-badge-action='recheck']")).toBeNull();
  });

  it("marks cached version data stale on snapshot failure and keeps a recheck action", async () => {
    await mount({ health });
    expect(badge()?.dataset.versionState).toBe("ready");
    platformVersion.fetchJson.mockRejectedValueOnce(new Error("offline"));
    await act(async () => {
      await client.refetchQueries({ queryKey: ["platform-version"] });
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(badge()?.dataset.versionState).toBe("stale");
    expect(badge()?.textContent).toContain("本地 v3.6.1");
    expect(badge()?.querySelector("[data-badge-action='recheck']")?.textContent).toBe("待重查");
    await act(async () => badge()?.click());
    expect(document.body.textContent).toContain("可能已过期");
    platformVersion.fetchJson.mockResolvedValueOnce({ currentVersion: "3.6.2", build: 13 });
    const retry = [...document.querySelectorAll("button")].find((node) => node.textContent?.trim() === "重新检测") as HTMLButtonElement | undefined;
    expect(retry).toBeTruthy();
    await act(async () => {
      retry?.click();
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(badge()?.dataset.versionState).toBe("ready");
    expect(badge()?.textContent).toContain("本地 v3.6.2");
    expect(badge()?.querySelector("[data-badge-action='recheck']")).toBeNull();
  });

  it("shows a stale entry when the detail stream supplies a version after the snapshot failed", async () => {
    platformVersion.fetchJson.mockRejectedValue(new Error("offline"));
    await mount({ health, freshnessAction: "none" });
    expect(badge()?.dataset.versionState).toBe("unavailable");
    await act(async () => {
      client.setQueryData(["platform-version"], { currentVersion: "3.6.1", build: 12 });
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(badge()?.dataset.versionState).toBe("stale");
    expect(badge()?.textContent).toContain("本地 v3.6.1");
    expect(badge()?.querySelector("[data-badge-action='recheck']")?.textContent).toBe("待重查");
  });

  it("uses English unavailable and recheck copy when no snapshot data exists", async () => {
    platformVersion.fetchJson.mockRejectedValue(new Error("offline"));
    await mount({ health, lang: "en" });
    expect(badge()?.textContent).toContain("Local version");
    expect(badge()?.querySelector("[data-badge-action='recheck']")?.textContent).toBe("recheck");
    await act(async () => badge()?.click());
    expect(document.body.textContent).toContain("Check again");
  });
});
