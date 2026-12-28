/** @vitest-environment happy-dom */
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import shellSource from "./LauncherShell.tsx?raw";
import homeSource from "../routes/LauncherRoute.tsx?raw";
import updatesSource from "../routes/LauncherUpdatesRoute.tsx?raw";
import navigationSource from "./LauncherNavigation.tsx?raw";
import { LauncherUpdateTopbar } from "./LauncherUpdateTopbar";
import { queryKeys } from "../api/queryKeys";

const api = vi.hoisted(() => ({ hasLauncherStateRefreshBridge: vi.fn(), refreshLauncherState: vi.fn(), hasLauncherIpcBridge: vi.fn(), getLauncherFreshness: vi.fn(), restartLatestLauncher: vi.fn() }));
vi.mock("../api/launcher", () => api);
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const available = { current: false, label: "stale", updateAvailable: true, activeWorkState: "idle", activeWorkCount: 0,
  runningShort: "misleading-commit", headShort: "misleading-commit", availableBuildState: "ready",
  runningBuild: { kind: "unpackaged", id: "a".repeat(64), electronTree: "c".repeat(40) },
  availableBuild: { kind: "unpackaged", id: "b".repeat(64), electronTree: "d".repeat(40) } };
let root: Root;
let host: HTMLDivElement;
let client: QueryClient;

async function mount(cached = false, onDefer?: () => void, lang: "zh" | "en" = "zh") {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  if (cached) client.setQueryData(queryKeys.launcherFreshness(), available);
  await act(async () => root.render(<QueryClientProvider client={client}><LauncherUpdateTopbar lang={lang} onDefer={onDefer} /></QueryClientProvider>));
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 10)); });
}

function button(text: string) {
  const found = [...document.querySelectorAll("button")].find((item) => item.textContent?.trim() === text);
  expect(found, `button: ${text}`).toBeTruthy();
  return found!;
}

function progressButton() {
  const found = [...host.querySelectorAll("button")].find(item => item.disabled && item.textContent?.trim() !== "重新检测");
  expect(found).toBeTruthy();
  return found!;
}

async function click(text: string) {
  await act(async () => { button(text).click(); await new Promise((resolve) => setTimeout(resolve, 10)); });
}

beforeEach(() => {
  api.hasLauncherIpcBridge.mockReturnValue(true);
  api.hasLauncherStateRefreshBridge.mockReturnValue(false);
  api.getLauncherFreshness.mockReset().mockResolvedValue(available);
  api.restartLatestLauncher.mockReset().mockResolvedValue({ accepted: true, message: "accepted" });
});
afterEach(async () => {
  await act(async () => root?.unmount());
  host?.remove();
  client?.clear();
  vi.useRealTimers();
});

describe("shared Launcher update topbar", () => {
  it("does not offer restart without the desktop control bridge even with a cached update", async () => {
    api.hasLauncherIpcBridge.mockReturnValue(false);
    await mount(true);
    expect(host.textContent).toContain("系统托盘");
    expect(host.textContent).not.toContain("更新并重启");
    expect(host.textContent).not.toContain("重新检测");
    expect(api.restartLatestLauncher).not.toHaveBeenCalled();
  });

  it("distinguishes unversioned development builds from source and flags active research before confirmation", async () => {
    api.getLauncherFreshness.mockResolvedValue({ ...available, activeWorkState: "active", activeWorkCount: 1,
      activeWorkGroups: { research: 1 }, availableBuildState: "not_built", runningBuild: null,
      desktopKind: "unpackaged", releaseNotes: { availableVersion: "9.2.1" } });
    await mount();
    expect(host.textContent).toContain("开发版，未读取到桌面版本");
    expect(host.textContent).toContain("待构建源码版本 9.2.1");
    expect(host.textContent).toContain("科研轮次 1");
    await click("更新并重启");
    expect(document.querySelector('[role="dialog"]')?.textContent).toContain("科研轮次正在执行或收尾");
    expect(api.restartLatestLauncher).not.toHaveBeenCalled();
  });

  it("does not label an unknown packaged build as development or an unreadable ledger as idle", async () => {
    api.getLauncherFreshness.mockResolvedValue({ ...available, activeWorkState: "unknown", researchUnavailable: true,
      runningBuild: null, desktopKind: "packaged", releaseNotes: { availableVersion: "9.2.1" } });
    await mount();
    expect(host.textContent).toContain("未读取到桌面版本");
    expect(host.textContent).not.toMatch(/开发版|当前空闲|当前 —/);
    expect(host.textContent).toContain("科研状态暂时无法确认");
  });

  it("refreshes the desktop task snapshot before review and refuses a stale submission", async () => {
    api.hasLauncherStateRefreshBridge.mockReturnValue(true);
    api.refreshLauncherState.mockResolvedValueOnce({ freshness: "fresh" }).mockResolvedValueOnce({ freshness: "stale" });
    await mount();
    api.getLauncherFreshness.mockResolvedValue({ ...available, activeWorkState: "active", activeWorkCount: 1, activeWorkGroups: { research: 1 } });
    await click("更新并重启");
    expect(document.querySelector('[role="dialog"]')?.textContent).toContain("科研轮次");
    await click("中断任务并重启");
    expect(api.restartLatestLauncher).not.toHaveBeenCalled();
    expect(host.textContent).toContain("本次未重启");
  });

  it("keeps a still-unknown task recheck inside the dialog with a working cancel action", async () => {
    api.getLauncherFreshness.mockResolvedValue({ ...available, activeWorkState: "unknown" });
    await mount();
    await click("更新并重启");
    await click("重新检测任务");
    expect(document.querySelector('[role="dialog"]')?.textContent).toContain("仍有任务状态无法确认");
    await click("取消");
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(api.restartLatestLauncher).not.toHaveBeenCalled();
  });

  it("keeps cancellation available if the task recheck fails", async () => {
    api.getLauncherFreshness.mockResolvedValue({ ...available, activeWorkState: "unknown" });
    await mount();
    await click("更新并重启");
    api.getLauncherFreshness.mockRejectedValue(new Error("offline"));
    await click("重新检测任务");
    expect(document.querySelector('[role="dialog"]')?.textContent).toContain("检测失败");
    expect(button("仍要重启").disabled).toBe(true);
    await click("取消");
    expect(api.restartLatestLauncher).not.toHaveBeenCalled();
  });

  it("does not offer to restart a desktop with missing build metadata", async () => {
    api.getLauncherFreshness.mockResolvedValue({ ...available, current: null, runningBuild: null, availableBuild: null,
      shellReason: "missing_provenance", shellStale: true, availableBuildState: "not_built" });
    await mount();
    expect(host.textContent).toContain("无法确认版本");
    expect(host.textContent).not.toMatch(/更新并重启|发现更新|已是最新/);
    expect(button("重新检测")).toBeTruthy();
  });

  it("lets users recheck unknown tasks from confirmation without requesting a restart", async () => {
    api.getLauncherFreshness.mockResolvedValue({ ...available, activeWorkState: "unknown" });
    await mount();
    await click("更新并重启");
    expect(button("仍要重启")).toBeTruthy();
    api.getLauncherFreshness.mockResolvedValue(available);
    await click("重新检测任务");
    expect(document.body.textContent).not.toContain("仍要重启");
    expect(api.restartLatestLauncher).not.toHaveBeenCalled();
  });

  it("stops before restart if new work appears, including while confirming", async () => {
    await mount();
    await click("更新并重启");
    api.getLauncherFreshness.mockResolvedValue({ ...available, activeWorkState: "active", activeWorkCount: 2,
      activeWorkScopes: { workbench: 1, branches: 1, assistant: null },
      releaseNotes: { runningVersion: "8.6.2", availableVersion: "8.6.4", changes: ["支持断线重试"] } });
    await click("确认更新");
    expect(api.restartLatestLauncher).not.toHaveBeenCalled();
    for (const label of ["本次未重启", "其他分支 1", "个人助理 未知", "8.6.4", "支持断线重试"]) expect(host.textContent).toContain(label);
    await click("更新并重启");
    expect(document.querySelector('[role="dialog"]')?.textContent).toContain("当前工作台 1");
    await click("取消");
    expect(api.restartLatestLauncher).not.toHaveBeenCalled();
  });
  it("keeps unclassified tasks and uncertain recovery visible", async () => {
    api.getLauncherFreshness.mockResolvedValue({ ...available, activeWorkCount: 10, activeWorkState: "active",
      activeWorkScopes: { workbench: 9, branches: 1, assistant: 0 },
      activeWorkGroups: { conversations: 7, collections: 0, formal: 1, evolution: 0 } });
    await mount();
    expect(host.textContent).toContain("自动恢复情况尚未确认");
    const details = host.querySelector<HTMLDetailsElement>('[data-update-section="work-details"]')!;
    expect(details.open).toBe(false);
    expect(details.textContent).toContain("对话 7 · 正式运行 1 · 类型未确认 2");
    expect(api.restartLatestLauncher).not.toHaveBeenCalled();
  });

  it("explains a platform limitation without inferring idle or weakening confirmation", async () => {
    vi.stubGlobal("vibelutionLauncherAssistant", { hostSupported: false });
    try {
      api.getLauncherFreshness.mockResolvedValue({ ...available, activeWorkState: "unknown",
        activeWorkScopes: { workbench: 0, branches: 0, assistant: null } });
      await mount();
      await click("更新并重启");
      const message = document.querySelector('[role="dialog"]')?.textContent;
      expect(message).toContain("个人助理 仅支持 Windows");
      expect(message).toContain("仍要重启");
      expect(message).not.toContain("当前空闲");
      await click("取消");
      expect(api.restartLatestLauncher).not.toHaveBeenCalled();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("distinguishes a busy assistant from exact task counts", async () => {
    api.getLauncherFreshness.mockResolvedValue({ ...available, activeWorkCount: 2,
      activeWorkState: "active", activeWorkScopes: { workbench: 1, branches: 0, assistant: 1 } });
    await mount();
    expect(host.textContent).toContain("个人助理 忙碌");
    expect(host.textContent).not.toContain("有 2 个进行中的任务");
  });

  it("abandons a pending final check when the user leaves updates", async () => {
    await mount();
    await click("更新并重启");
    let resolveCheck!: (value: typeof available) => void;
    api.getLauncherFreshness.mockReturnValueOnce(new Promise(resolve => { resolveCheck = resolve; }));
    await click("确认更新");
    await act(async () => { root.render(null); });
    await act(async () => { resolveCheck(available); await new Promise(resolve => setTimeout(resolve, 20)); });
    expect(api.restartLatestLauncher).not.toHaveBeenCalled();
  });

  it("does not act on cached confirmation after a failed final check", async () => {
    await mount();
    await click("更新并重启");
    api.getLauncherFreshness.mockRejectedValueOnce(new Error("offline"));
    await click("确认更新");
    expect(api.restartLatestLauncher).not.toHaveBeenCalled();
    expect(host.textContent).toContain("本次未重启");
  });

  it("warns before the dialog and can cancel without interrupting work", async () => {
    api.getLauncherFreshness.mockResolvedValue({ ...available, activeWorkState: "active", activeWorkCount: 3 });
    await mount();
    expect(host.textContent).toContain("3 个进行中的任务");
    await click("更新并重启");
    await click("取消");
    await click("重新检测");
    expect(api.restartLatestLauncher).not.toHaveBeenCalled();
  });

  it("clears a previous error when a fresh complete check confirms the current build", async () => {
    api.restartLatestLauncher.mockRejectedValue(new Error("无法保存"));
    await mount();
    await click("更新并重启");
    await click("确认更新");
    expect(host.textContent).toContain("无法保存");
    api.getLauncherFreshness.mockResolvedValue({ ...available, current: true, updateAvailable: false, availableBuild: available.runningBuild });
    await click("重新检测");
    expect(host.textContent).toContain("已是最新版本");
    expect(host.textContent).not.toContain("重试更新");
    expect(host.textContent).not.toContain("无法保存");
    api.getLauncherFreshness.mockRejectedValueOnce(new Error("offline"));
    await click("重新检测");
    expect(host.textContent).toContain("无法确认版本");
    expect(host.textContent).not.toContain("无法保存");
    api.getLauncherFreshness.mockResolvedValue(available);
    await click("重新检测");
    expect(host.textContent).toContain("发现更新");
    expect(host.textContent).not.toContain("重试更新");
    await click("更新并重启");
    expect(document.body.textContent).toContain("中断重启时仍在运行的任务");
    await click("取消");
  });

  it("shows not-built honestly while keeping the existing prepare-and-restart action", async () => {
    api.getLauncherFreshness.mockResolvedValue({ ...available, availableBuild: null, availableBuildState: "not_built" });
    await mount();
    expect(host.textContent).toContain("需要构建桌面应用");
    expect(host.textContent).not.toContain("bbbbbbbbbbbb");
    expect(host.textContent).not.toContain("misleading-commit");
    expect(button("更新并重启")).toBeTruthy();
    expect(api.restartLatestLauncher).not.toHaveBeenCalled();
  });

  it("does not relabel legacy commit fields as real builds", async () => {
    api.getLauncherFreshness.mockResolvedValue({ current: false, updateAvailable: true, label: "old bridge",
      runningShort: "fake-current", headShort: "fake-available" });
    await mount();
    expect(host.textContent).not.toContain("fake-current");
    expect(host.textContent).not.toContain("fake-available");
    expect(host.querySelectorAll("dd")[0]?.textContent).toBe("未知");
  });

  it("does not claim that the launcher is current when build identifiers are missing", async () => {
    api.getLauncherFreshness.mockResolvedValue({
      ...available, current: true, shellStale: false, updateAvailable: false, runningBuild: null, availableBuild: null,
    });
    await mount();
    expect(host.textContent).toContain("无法确认版本");
    expect(host.textContent).not.toContain("已是最新版本");
  });

  it("does not call contradictory desktop build IDs current", async () => {
    api.getLauncherFreshness.mockResolvedValue({ ...available, current: true, updateAvailable: false });
    await mount();
    expect(host.textContent).toContain("无法确认版本");
    expect(host.textContent).not.toContain("已是最新版本");
    expect(host.textContent).not.toContain("更新并重启");
  });

  it("rechecks a recently cached update when the Launcher opens", async () => {
    api.getLauncherFreshness.mockResolvedValue({ ...available, current: true, shellStale: false, updateAvailable: false, availableBuild: available.runningBuild });
    await mount(true);
    expect(api.getLauncherFreshness).toHaveBeenCalledOnce();
    expect(host.textContent).toContain("已是最新版本");
  });

  it("clears an old update immediately on focus without waiting for the poll", async () => {
    await mount();
    api.getLauncherFreshness.mockResolvedValue({ ...available, current: true, shellStale: false, updateAvailable: false, availableBuild: available.runningBuild });
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
      await new Promise((resolve) => setTimeout(resolve, 10));
    });
    expect(host.textContent).toContain("已是最新版本");
    expect(host.textContent).not.toContain("有新版本");
    expect(api.restartLatestLauncher).not.toHaveBeenCalled();
  });
  it("shows the update directly and confirms exactly once before invoking restart", async () => {
    api.getLauncherFreshness.mockResolvedValue({ ...available, activeWorkState: "active", activeWorkCount: 2 });
    await mount();
    expect(host.textContent).toContain("发现更新");
    expect(host.textContent).toContain("桌面构建 aaaaaaaaaaaa");
    expect(host.textContent).toContain("桌面构建 bbbbbbbbbbbb");
    expect(host.textContent).not.toContain("misleading-commit");
    expect(host.querySelector('[data-testid="launcher-topbar"]')).toBeNull();
    await click("更新并重启");
    expect(document.querySelectorAll('[role="dialog"]')).toHaveLength(1);
    expect(document.body.textContent).toContain("更新会中断任务并保存已有记录");
    expect(api.restartLatestLauncher).not.toHaveBeenCalled();
    await click("中断任务并重启");
    expect(api.restartLatestLauncher).toHaveBeenCalledOnce();
    expect(host.textContent).toContain("正在检查更新");
  });

  it("keeps a real update failure across remount and retries after confirmation", async () => {
    api.restartLatestLauncher.mockResolvedValueOnce({ accepted: false, message: "构建失败" });
    await mount();
    await click("更新并重启");
    await click("确认更新");
    expect(host.textContent).toContain("构建失败");
    await act(async () => root.render(<QueryClientProvider client={client}><div /></QueryClientProvider>));
    await act(async () => root.render(<QueryClientProvider client={client}><LauncherUpdateTopbar lang="zh" /></QueryClientProvider>));
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 10)); });
    expect(host.textContent).toContain("更新失败");
    await click("重试更新");
    await click("确认更新");
    expect(api.restartLatestLauncher).toHaveBeenCalledTimes(2);
  });

  it("keeps an accepted update busy after leaving and returning to the page", async () => {
    await mount();
    await click("更新并重启");
    await click("确认更新");
    await act(async () => root.render(<QueryClientProvider client={client}><div /></QueryClientProvider>));
    await act(async () => root.render(<QueryClientProvider client={client}><LauncherUpdateTopbar lang="zh" /></QueryClientProvider>));
    expect(host.textContent).toContain("正在检查更新");
    expect(progressButton().disabled).toBe(true);
    expect(api.restartLatestLauncher).toHaveBeenCalledOnce();
  });

  it("offers a new check when the version is unknown", async () => {
    api.getLauncherFreshness.mockResolvedValue({ current: null, label: "unknown" });
    await mount();
    expect(host.textContent).toContain("无法确认版本");
    expect(host.textContent).not.toContain("已是最新版本");
    await click("重新检测");
    expect(api.getLauncherFreshness).toHaveBeenCalledTimes(2);
    expect(api.restartLatestLauncher).not.toHaveBeenCalled();
  });

  it("recovers an accepted update when a later native read is idle on the old version", async () => {
    api.getLauncherFreshness.mockResolvedValue({ ...available, updateInProgress: true });
    await mount();
    // The native owner may report an automatic update before this click.
    api.getLauncherFreshness.mockResolvedValue({ ...available, updateInProgress: false });
    await act(async () => { window.dispatchEvent(new Event("focus")); await new Promise((resolve) => setTimeout(resolve, 10)); });
    await click("更新并重启");
    api.getLauncherFreshness.mockResolvedValueOnce(available).mockResolvedValue({ ...available, updateInProgress: true });
    await click("确认更新");
    expect(progressButton().disabled).toBe(true);
    await act(async () => root.render(<QueryClientProvider client={client}><div /></QueryClientProvider>));
    await act(async () => root.render(<QueryClientProvider client={client}><LauncherUpdateTopbar lang="zh" /></QueryClientProvider>));
    api.getLauncherFreshness.mockResolvedValue({ ...available, updateInProgress: false, refreshError: "保存任务失败" });
    await act(async () => { window.dispatchEvent(new Event("focus")); await new Promise((resolve) => setTimeout(resolve, 20)); });
    expect(host.textContent).toContain("更新失败");
    expect(host.textContent).toContain("保存任务失败");
    expect(button("重试更新").disabled).toBe(false);
    expect(api.restartLatestLauncher).toHaveBeenCalledOnce();
    await click("重试更新");
    await click("确认更新");
    expect(api.restartLatestLauncher).toHaveBeenCalledTimes(2);
  });

  it("does not let an idle freshness read release a still-pending update request", async () => {
    let rejectUpdate!: (reason: Error) => void;
    api.restartLatestLauncher.mockImplementationOnce(() => new Promise((_, reject) => { rejectUpdate = reject; }));
    api.getLauncherFreshness.mockResolvedValue({ ...available, updateInProgress: false });
    await mount();
    await click("更新并重启");
    await click("确认更新");
    await act(async () => { await client.refetchQueries({ queryKey: queryKeys.launcherFreshness() }); });
    expect(progressButton().disabled).toBe(true);
    expect(api.restartLatestLauncher).toHaveBeenCalledOnce();
    await act(async () => { rejectUpdate(new Error("构建失败")); await new Promise((resolve) => setTimeout(resolve, 10)); });
    expect(button("重试更新").disabled).toBe(false);
  });

  it.each(["poll", "focus", "manual"] as const)("permits a read-only %s check while the update request is pending", async (trigger) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    api.restartLatestLauncher.mockImplementationOnce(() => new Promise(() => {}));
    api.getLauncherFreshness.mockResolvedValue({ ...available, updateInProgress: false });
    await mount();
    await click("更新并重启");
    await click("确认更新");
    const readsBefore = api.getLauncherFreshness.mock.calls.length;
    if (trigger === "poll") {
      await act(async () => { await vi.advanceTimersByTimeAsync(1_100); });
    } else if (trigger === "focus") {
      await act(async () => { window.dispatchEvent(new Event("focus")); await vi.advanceTimersByTimeAsync(20); });
    } else {
      expect(button("重新检测").disabled).toBe(false);
      await click("重新检测");
    }
    expect(api.getLauncherFreshness).toHaveBeenCalledTimes(readsBefore + 1);
    expect(progressButton().disabled).toBe(true);
    progressButton().click();
    expect(api.restartLatestLauncher).toHaveBeenCalledOnce();
    expect(document.querySelector('[role="dialog"]')).toBeNull();
  });

  it("keeps a confirmed update failure when the cached native progress cannot be refreshed", async () => {
    let rejectUpdate!: (error: Error) => void;
    api.restartLatestLauncher.mockImplementationOnce(() => new Promise((_, reject) => { rejectUpdate = reject; }));
    api.getLauncherFreshness.mockResolvedValue({ ...available, updateInProgress: false });
    await mount();
    await click("更新并重启");
    await click("确认更新");
    api.getLauncherFreshness.mockResolvedValue({ ...available, updateInProgress: true });
    await click("重新检测");
    api.getLauncherFreshness.mockRejectedValue(new Error("offline"));
    await act(async () => { rejectUpdate(new Error("构建失败")); await new Promise((resolve) => setTimeout(resolve, 20)); });
    expect(host.textContent).toContain("构建失败");
    expect(host.textContent).not.toContain("仍在等待 Launcher 完成更新");
    expect(host.querySelector('[role="alert"]')?.textContent).toContain("构建失败");
    expect(progressButton().disabled).toBe(true);
    expect(button("重新检测").disabled).toBe(false);
    expect(api.restartLatestLauncher).toHaveBeenCalledOnce();
  });

  it.each([
    ["checking", "正在检查更新"],
    ["preparing", "正在准备桌面程序和界面"],
    ["desktop", "正在准备桌面程序"],
    ["frontend", "正在准备界面"],
    ["package", "正在打包桌面程序"],
    ["saving", "正在保存任务"],
    ["replacing", "正在重启 Launcher"],
  ])("shows the native %s phase without inventing a percentage", async (updatePhase, status) => {
    api.getLauncherFreshness.mockResolvedValue({ ...available, updateInProgress: true, updatePhase });
    await mount();
    expect(host.querySelector('[role="status"]')?.textContent).toBe(status);
    expect(progressButton().textContent).toBe(status);
    expect(host.textContent).not.toContain("%");
    expect(progressButton().disabled).toBe(true);
    expect(button("重新检测").disabled).toBe(false);
    expect(api.restartLatestLauncher).not.toHaveBeenCalled();
  });

  it("follows the native build, save and restart journey through polling without extra clicks", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.setSystemTime(new Date("2026-11-06T04:00:00Z"));
    api.restartLatestLauncher.mockImplementationOnce(() => new Promise(() => {}));
    await mount();
    await click("更新并重启");
    await click("确认更新");
    const updateStartedAt = Date.now();
    for (const [updatePhase, label] of [
      ["desktop", "正在准备桌面程序"], ["frontend", "正在准备界面"],
      ["package", "正在打包桌面程序"], ["saving", "正在保存任务"], ["replacing", "正在重启 Launcher"],
    ]) {
      api.getLauncherFreshness.mockResolvedValue({ ...available, updateInProgress: true, updatePhase, updateStartedAt });
      await act(async () => { await vi.advanceTimersByTimeAsync(1_100); });
      expect(host.querySelector('[role="status"]')?.textContent).toBe(label);
      expect(progressButton().textContent).toBe(label);
    }
    expect(host.textContent).toMatch(/已用时 [1-9]\d* 秒/);
    expect(api.restartLatestLauncher).toHaveBeenCalledOnce();
    expect(host.textContent).not.toContain("准备中");
  });

  it("preserves native phase and elapsed time across remount while the request is pending", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.setSystemTime(new Date("2026-11-06T04:00:00Z"));
    api.restartLatestLauncher.mockImplementationOnce(() => new Promise(() => {}));
    await mount();
    await click("更新并重启");
    await click("确认更新");
    api.getLauncherFreshness.mockResolvedValue({ ...available, updateInProgress: true, updatePhase: "saving", updateStartedAt: Date.now() - 30_000 });
    await click("重新检测");
    expect(host.querySelector('[role="status"]')?.textContent).toBe("正在保存任务");
    expect(host.textContent).toContain("已用时 30 秒");
    const readsBefore = api.getLauncherFreshness.mock.calls.length;
    await act(async () => { await vi.advanceTimersByTimeAsync(1_000); });
    expect(host.textContent).toContain("已用时 31 秒");
    expect(api.getLauncherFreshness.mock.calls.length).toBeGreaterThan(readsBefore);
    const elapsed = host.querySelector('[aria-live="off"]');
    expect(elapsed?.textContent).toContain("已用时");
    expect(elapsed?.closest('[aria-live="polite"]')).toBeNull();
    await act(async () => root.render(<QueryClientProvider client={client}><div /></QueryClientProvider>));
    await act(async () => { await vi.advanceTimersByTimeAsync(2_000); });
    await act(async () => root.render(<QueryClientProvider client={client}><LauncherUpdateTopbar lang="zh" /></QueryClientProvider>));
    await act(async () => { await vi.advanceTimersByTimeAsync(20); });
    expect(host.querySelector('[role="status"]')?.textContent).toBe("正在保存任务");
    expect(host.textContent).toContain("已用时 33 秒");
    expect(progressButton().disabled).toBe(true);
    expect(api.restartLatestLauncher).toHaveBeenCalledOnce();
  });

  it.each([undefined, Number.NaN, Number.POSITIVE_INFINITY, 0, 2_000_000_000_000])("uses the request start time when native start %s is invalid and a progress read fails", async (updateStartedAt) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    vi.setSystemTime(new Date("2026-11-06T04:00:00Z"));
    api.restartLatestLauncher.mockImplementationOnce(() => new Promise(() => {}));
    await mount();
    await click("更新并重启");
    await click("确认更新");
    api.getLauncherFreshness.mockResolvedValue({ ...available, updateInProgress: true, updatePhase: "saving", updateStartedAt });
    await click("重新检测");
    expect(host.querySelector('[role="status"]')?.textContent).toBe("正在保存任务");
    await act(async () => { await vi.advanceTimersByTimeAsync(2_000); });
    expect(host.textContent).toContain("已用时 2 秒");
    api.getLauncherFreshness.mockRejectedValue(new Error("offline"));
    await click("重新检测");
    expect(host.querySelector('[role="status"]')?.textContent).toBe("无法确认更新状态");
    expect(host.textContent).toContain("更新进度暂时未知，仍在等待更新请求完成");
    expect(host.textContent).not.toContain("正在保存任务");
    expect(host.textContent).not.toContain("更新失败");
    expect(host.textContent).not.toContain("已是最新版本");
    expect(host.textContent).toContain("已用时 2 秒");
    expect(progressButton().disabled).toBe(true);
    expect(button("重新检测").disabled).toBe(false);
    const readsBefore = api.getLauncherFreshness.mock.calls.length;
    await act(async () => { await vi.advanceTimersByTimeAsync(1_000); });
    expect(host.textContent).toContain("已用时 3 秒");
    expect(api.getLauncherFreshness.mock.calls.length).toBeGreaterThan(readsBefore);
    expect(api.restartLatestLauncher).toHaveBeenCalledOnce();
  });

  it("keeps update acceptance separate from a failed status read and permits read-only recovery", async () => {
    await mount();
    await click("更新并重启");
    api.getLauncherFreshness.mockResolvedValueOnce(available).mockRejectedValue(new Error("offline"));
    await click("确认更新");
    expect(host.textContent).toContain("无法确认更新状态");
    expect(progressButton().disabled).toBe(true);
    expect(button("重新检测").disabled).toBe(false);
    api.getLauncherFreshness.mockResolvedValue({ ...available, updateInProgress: false });
    await click("重新检测");
    expect(host.textContent).toContain("Launcher 仍在运行旧版本");
    expect(button("重试更新").disabled).toBe(false);
    expect(api.restartLatestLauncher).toHaveBeenCalledOnce();
  });

  it("clears historical success after the native owner confirms the current version", async () => {
    await mount();
    await click("更新并重启");
    await click("确认更新");
    api.getLauncherFreshness.mockResolvedValue({ ...available, current: true, updateAvailable: false, availableBuild: available.runningBuild, updateInProgress: false });
    await act(async () => { window.dispatchEvent(new Event("focus")); await new Promise((resolve) => setTimeout(resolve, 20)); });
    expect(host.textContent).toContain("已是最新版本");
    expect(host.textContent).not.toContain("正在检查更新");
    expect(api.restartLatestLauncher).toHaveBeenCalledOnce();
  });

  it("recovers through polling without a window focus event after acceptance", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await mount();
    await click("更新并重启");
    await click("确认更新");
    expect(progressButton().disabled).toBe(true);
    const readsBefore = api.getLauncherFreshness.mock.calls.length;
    api.getLauncherFreshness.mockResolvedValue({ ...available, updateInProgress: false, refreshError: "保存任务失败" });
    await act(async () => { await vi.advanceTimersByTimeAsync(5_100); });
    expect(api.getLauncherFreshness.mock.calls.length).toBeGreaterThan(readsBefore);
    expect(host.textContent).toContain("更新失败");
    expect(button("重试更新").disabled).toBe(false);
    expect(api.restartLatestLauncher).toHaveBeenCalledOnce();
  });

  it("reports unknown after a cached current version fails a background refresh", async () => {
    api.getLauncherFreshness.mockResolvedValueOnce({ ...available, current: true, updateAvailable: false, availableBuild: available.runningBuild }).mockRejectedValue(new Error("offline"));
    await mount();
    expect(host.textContent).toContain("已是最新版本");
    await act(async () => { window.dispatchEvent(new Event("focus")); await new Promise((resolve) => setTimeout(resolve, 10)); });
    expect(host.textContent).toContain("无法确认版本");
    expect(host.textContent).not.toContain("已是最新版本");
    expect(button("重新检测")).toBeTruthy();
  });

  it("shows rechecking and preserves the real update error", async () => {
    api.restartLatestLauncher.mockResolvedValueOnce({ accepted: false, message: "构建失败" });
    await mount();
    api.getLauncherFreshness.mockResolvedValueOnce(available).mockRejectedValueOnce(new Error("offline"));
    await click("更新并重启");
    await click("确认更新");
    expect(host.textContent).toContain("构建失败");
    expect(host.textContent).toContain("无法确认版本");
    let resolve!: (value: typeof available) => void;
    api.getLauncherFreshness.mockImplementationOnce(() => new Promise((done) => { resolve = done; }));
    await click("重新检测");
    expect(host.textContent).toContain("正在检测");
    expect(host.textContent).toContain("构建失败");
    await act(async () => { resolve(available); await new Promise((done) => setTimeout(done, 10)); });
    expect(host.textContent).toContain("更新失败");
    expect(host.textContent).toContain("构建失败");
    expect(button("重试更新")).toBeTruthy();
  });

  it("pauses polling during confirmation and resumes after cancellation", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    await mount();
    await click("更新并重启");
    const callsBefore = api.getLauncherFreshness.mock.calls.length;
    await act(async () => { window.dispatchEvent(new Event("focus")); window.dispatchEvent(new Event("pageshow")); });
    await act(async () => { await vi.advanceTimersByTimeAsync(15_000); });
    expect(api.getLauncherFreshness).toHaveBeenCalledTimes(callsBefore);
    await click("取消");
    const afterCancel = api.getLauncherFreshness.mock.calls.length;
    await act(async () => { await vi.advanceTimersByTimeAsync(61_000); });
    expect(api.getLauncherFreshness.mock.calls.length).toBeGreaterThan(afterCancel);
  });

  it("keeps updates at a stable sidebar destination and preserves the shared update workflow", () => {
    expect(updatesSource).toContain("<LauncherUpdateTopbar");
    expect(navigationSource).toContain("/launcher/updates");
    expect(shellSource).toContain("<LauncherTitlebar");
    expect(shellSource).toContain("<Outlet />");
    expect(homeSource).not.toContain("updateDismissed");
    expect(homeSource).not.toContain("restartLatestLauncher");
    expect(homeSource).not.toContain("vibelution.launcher-update-dismissed");
  });

  it("keeps impact and actions first while previewing five of eight changes with a full entry", async () => {
    const changes = Array.from({ length: 8 }, (_, index) => `第${index + 1}项：${"很长的桌面更新说明".repeat(8)}`);
    api.getLauncherFreshness.mockResolvedValue({
      ...available,
      activeWorkState: "active",
      activeWorkCount: 2,
      activeWorkScopes: { workbench: 1, branches: 1, assistant: 0 },
      releaseNotes: {
        runningVersion: "8.8.2",
        availableVersion: "8.9.4",
        changes: changes.slice(0, 5),
        changeCount: changes.length,
        fullChanges: changes,
      },
    });
    await mount(false, () => {});
    const sections = [...host.querySelectorAll("[data-update-section]")]
      .map((node) => node.getAttribute("data-update-section"));
    expect(sections.indexOf("status")).toBeLessThan(sections.indexOf("impact"));
    expect(sections.indexOf("impact")).toBeLessThan(sections.indexOf("actions"));
    expect(sections.indexOf("actions")).toBeLessThan(sections.indexOf("release-notes"));
    const notes = host.querySelector('details[data-update-section="release-notes"]') as HTMLDetailsElement;
    expect(notes.open).toBe(false);
    expect(notes.querySelector("summary")?.textContent).toBe("本次变化（8 项）");
    expect(notes.textContent).toContain("第1项");
    expect(notes.textContent).toContain("第5项");
    expect(notes.textContent).not.toContain("第6项");
    expect(notes.textContent).not.toContain("第8项");
    await click("查看全部 8 项");
    expect(notes.querySelectorAll("li")).toHaveLength(8);
    expect(notes.textContent).toContain("第6项");
    expect(notes.textContent).toContain("第8项");
    expect([...notes.querySelectorAll("button")].some((node) => node.textContent?.trim() === "收起，仅看前 5 项")).toBe(true);
    expect(host.textContent).toContain("桌面应用版本");
    expect(host.textContent).toContain("不检查远程发布");
    expect(sections.indexOf("desktop-version")).toBeLessThan(sections.indexOf("actions"));
    expect(button("暂不更新").getAttribute("data-variant")).toBe("primary");
    expect(button("更新并重启").getAttribute("data-variant")).toBe("danger");
    await click("更新并重启");
    const dialog = document.querySelector('[role="dialog"]')!;
    const dialogButtons = [...dialog.querySelectorAll("button")];
    const cancel = dialogButtons.find((node) => node.textContent?.trim() === "取消")!;
    const confirm = dialogButtons.find((node) => node.textContent?.trim() === "中断任务并重启")!;
    expect(dialogButtons.indexOf(cancel)).toBeLessThan(dialogButtons.indexOf(confirm));
    expect(confirm.getAttribute("data-variant")).toBe("danger");
    expect(dialog.textContent).toContain("如需保持任务运行");
  });

  it("states the task interruption while an update is already busy without offering a restart", async () => {
    api.getLauncherFreshness.mockResolvedValue({
      ...available,
      updateInProgress: true,
      updatePhase: "saving",
      activeWorkState: "active",
      activeWorkCount: 2,
    });
    await mount();
    const busyImpact = host.querySelector('[data-update-section="busy-impact"]');
    expect(busyImpact?.textContent).toContain("中断正在运行的任务");
    expect(busyImpact?.textContent).toContain("保存已有记录");
    expect(host.textContent).not.toContain("更新并重启");
    expect(host.textContent).not.toContain("暂不更新");
    expect(button("重新检测").disabled).toBe(false);
    expect(api.restartLatestLauncher).not.toHaveBeenCalled();
  });


  it("uses clear English labels for release counts, full notes and restart risk", async () => {
    const changes = Array.from({ length: 8 }, (_, index) => `English update ${index + 1}`);
    api.getLauncherFreshness.mockResolvedValue({
      ...available,
      activeWorkState: "active",
      activeWorkCount: 1,
      activeWorkScopes: { workbench: 1, branches: 0, assistant: 0 },
      releaseNotes: {
        runningVersion: "8.8.2",
        availableVersion: "8.9.4",
        changes: changes.slice(0, 5),
        changeCount: changes.length,
        fullChanges: changes,
      },
    });
    await mount(false, () => {}, "en");
    expect(host.textContent).toContain("Desktop update available");
    expect(host.textContent).toContain("Only local desktop builds are compared");
    expect(host.textContent).toContain("Remote releases are not checked");
    expect(host.textContent).toContain("Desktop app version");
    const notes = host.querySelector('details[data-update-section="release-notes"]') as HTMLDetailsElement;
    expect(notes.querySelector("summary")?.textContent).toBe("What’s changing (8)");
    expect(notes.textContent).not.toContain("English update 6");
    await click("View all 8 items");
    expect(notes.querySelectorAll("li")).toHaveLength(8);
    expect(notes.textContent).toContain("English update 8");
    expect(button("Not now").getAttribute("data-variant")).toBe("primary");
    expect(button("Update and restart").getAttribute("data-variant")).toBe("danger");
    await click("Update and restart");
    expect(document.body.textContent).toContain("To keep tasks running");
  });

});
