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
  runningVersion: "9.2.1",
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
  platformVersion.fetchJson.mockReset().mockResolvedValue({
    currentVersion: "9.2.3",
    fileVersion: "9.2.1",
    build: 12,
  });
});
afterEach(async () => {
  await act(async () => root?.unmount());
  host?.remove();
  client?.clear();
});

function badge() {
  return host.querySelector("[data-serving-source]") as HTMLElement | null;
}

describe("PlatformVersionBadge running version and action markers", () => {
  it("shows the backend running version in the bar and labels ledger data only in details", async () => {
    await mount({ health, freshnessAction: "none" });
    expect(badge()?.textContent).toBe("运行 v9.2.1");
    expect(badge()?.getAttribute("aria-label")).toBe("运行版本详情 v9.2.1");
    expect(badge()?.dataset.runningState).toBe("reported");
    expect(badge()?.dataset.runningVersion).toBe("9.2.1");
    expect(badge()?.dataset.versionState).toBe("ready");
    expect(badge()?.textContent).not.toContain("9.2.3");

    await act(async () => badge()?.click());
    const body = document.body.textContent;
    expect(body).toContain("运行版本 · v9.2.1");
    expect(body).toContain("工作台记录版本 · v9.2.3");
    expect(body).toContain("记录序号 12");
    expect(body).toContain("8fb7a9925f");
    expect(body).toContain("运行中的前端构建");
    expect(body).toContain("版本文件 v9.2.1 · 与运行版本一致");
    expect(body).toContain("桌面应用版本");
  });

  it("never promotes the ledger currentVersion when an older backend omits runningVersion", async () => {
    await mount({ health: { ...health, runningVersion: undefined }, freshnessAction: "none" });
    expect(badge()?.textContent).toBe("运行版本未知");
    expect(badge()?.textContent).not.toContain("9.2.3");
    expect(badge()?.dataset.runningState).toBe("unreported");
    expect(badge()?.dataset.versionState).toBe("ready");

    await act(async () => badge()?.click());
    const body = document.body.textContent;
    expect(body).toContain("后端未报告当前运行版本");
    expect(body).toContain("工作台记录版本 · v9.2.3");
    expect(body).toContain("版本文件 v9.2.1 · 运行版本未知，无法比较");
  });

  it("keeps the real running version when the version record fails and recovers the ledger on recheck", async () => {
    platformVersion.fetchJson
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce({ currentVersion: "9.2.4", fileVersion: "9.2.4", build: 13 });
    await mount({ health, freshnessAction: "none" });
    expect(badge()?.textContent).toContain("运行 v9.2.1");
    expect(badge()?.textContent).not.toContain("9.2.4");
    expect(badge()?.dataset.versionState).toBe("unavailable");
    expect(badge()?.querySelector("[data-badge-action='recheck']")?.textContent).toBe("待重查");

    await act(async () => badge()?.click());
    expect(document.body.textContent).toContain("版本记录暂时无法读取");
    const retry = [...document.querySelectorAll("button")]
      .find((node) => node.textContent?.trim() === "重新检测") as HTMLButtonElement | undefined;
    expect(retry).toBeTruthy();
    await act(async () => {
      retry?.click();
      await new Promise((resolve) => setTimeout(resolve, 10));
    });

    expect(badge()?.dataset.versionState).toBe("ready");
    expect(badge()?.textContent).toContain("运行 v9.2.1");
    expect(badge()?.textContent).not.toContain("9.2.4");
    expect(badge()?.querySelector("[data-badge-action='recheck']")).toBeNull();
    expect(document.body.textContent).toContain("工作台记录版本 · v9.2.4");
    expect(document.body.textContent).toContain("版本文件 v9.2.4 · 与运行版本不一致");
  });

  it("marks a cached version record stale on snapshot failure while keeping the running version", async () => {
    await mount({ health, freshnessAction: "none" });
    expect(badge()?.dataset.versionState).toBe("ready");
    platformVersion.fetchJson.mockRejectedValueOnce(new Error("offline"));
    await act(async () => {
      await client.refetchQueries({ queryKey: ["platform-version"] });
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(badge()?.dataset.versionState).toBe("stale");
    expect(badge()?.textContent).toContain("运行 v9.2.1");
    expect(badge()?.textContent).not.toContain("9.2.3");
    expect(badge()?.querySelector("[data-badge-action='recheck']")?.textContent).toBe("待重查");

    await act(async () => badge()?.click());
    expect(document.body.textContent).toContain("可能已过期");
    platformVersion.fetchJson.mockResolvedValueOnce({ currentVersion: "9.2.5", fileVersion: "9.2.5", build: 14 });
    const retry = [...document.querySelectorAll("button")]
      .find((node) => node.textContent?.trim() === "重新检测") as HTMLButtonElement | undefined;
    expect(retry).toBeTruthy();
    await act(async () => {
      retry?.click();
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(badge()?.dataset.versionState).toBe("ready");
    expect(badge()?.textContent).toContain("运行 v9.2.1");
    expect(badge()?.querySelector("[data-badge-action='recheck']")).toBeNull();
    expect(document.body.textContent).toContain("工作台记录版本 · v9.2.5");
  });

  it("shows a stale ledger entry when the detail stream supplies a version after the snapshot failed", async () => {
    platformVersion.fetchJson.mockRejectedValue(new Error("offline"));
    await mount({ health, freshnessAction: "none" });
    expect(badge()?.dataset.versionState).toBe("unavailable");
    expect(badge()?.textContent).toContain("运行 v9.2.1");
    await act(async () => {
      client.setQueryData(["platform-version"], { currentVersion: "9.2.3", fileVersion: "9.2.1", build: 12 });
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(badge()?.dataset.versionState).toBe("stale");
    expect(badge()?.textContent).toContain("运行 v9.2.1");
    expect(badge()?.textContent).not.toContain("9.2.3");
    expect(badge()?.querySelector("[data-badge-action='recheck']")?.textContent).toBe("待重查");
    await act(async () => badge()?.click());
    expect(document.body.textContent).toContain("工作台记录版本 · v9.2.3");
  });

  it("identifies a version file that differs from the running version", async () => {
    platformVersion.fetchJson.mockResolvedValue({
      currentVersion: "9.2.3",
      fileVersion: "9.2.4",
      fileBehind: true,
      build: 12,
    });
    await mount({ health, freshnessAction: "none" });
    await act(async () => badge()?.click());
    const file = document.querySelector("[data-version-kind='version-file']");
    expect(file?.getAttribute("data-version-relation")).toBe("differ");
    expect(file?.textContent).toContain("版本文件 v9.2.4 · 与运行版本不一致 · 与工作台记录版本不同步");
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
    expect(badge()?.textContent).toContain("运行 v9.2.1");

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
    expect(badge()?.textContent).toContain("运行 v9.2.1");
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

  it("renders English running-version and ledger labels in English mode", async () => {
    await mount({ health, freshnessAction: "reload_page", lang: "en" });
    expect(badge()?.textContent).toContain("Running v9.2.1");
    expect(badge()?.querySelector("[data-badge-action='refresh']")?.textContent).toBe("refresh");
    await act(async () => badge()?.click());
    const body = document.body.textContent;
    expect(body).toContain("Running version · v9.2.1");
    expect(body).toContain("Workbench recorded version · v9.2.3");
    expect(body).toContain("Version file v9.2.1 · matches running version");
    expect(body).toContain("Running frontend build");
    expect(body).toContain("desktop app version");
  });

  it("uses English unavailable copy when the snapshot fails but keeps the running version", async () => {
    platformVersion.fetchJson.mockRejectedValue(new Error("offline"));
    await mount({ health, freshnessAction: "none", lang: "en" });
    expect(badge()?.textContent).toContain("Running v9.2.1");
    expect(badge()?.querySelector("[data-badge-action='recheck']")?.textContent).toBe("recheck");
    await act(async () => badge()?.click());
    expect(document.body.textContent).toContain("The version record is currently unavailable");
    expect(document.body.textContent).toContain("Check again");
  });
});
