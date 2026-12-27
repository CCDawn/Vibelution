// @vitest-environment happy-dom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { hasLauncherIpcBridge, returnLauncherToDesktop } from "../api/launcher";
import { LauncherNavigation, launcherUpdatesLinkState, safeLauncherReturnPath } from "./LauncherNavigation";
import { LAUNCHER_DIALOGUE_REQUEST_EVENT } from "./launcherNavigationModel";

vi.mock("../api/launcher", () => ({ hasLauncherIpcBridge: vi.fn(() => true), returnLauncherToDesktop: vi.fn() }));
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root, host: HTMLDivElement;
beforeEach(() => { vi.resetAllMocks(); host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host); });
afterEach(async () => { await act(async () => root.unmount()); host.remove(); });

async function render(options: { onNavigate?: () => void; taskContent?: React.ReactNode; updateAvailable?: boolean; needsBuild?: boolean; updateFailed?: boolean; updateInProgress?: boolean } = {}, entry = "/launcher/assistant") {
  const router = createMemoryRouter([{ path: "*", element: <LauncherNavigation lang="zh" items={[]} {...options} /> }],
    { initialEntries: [entry] });
  await act(async () => root.render(<RouterProvider router={router} />));
  return router;
}
function link(label: string): HTMLAnchorElement {
  const found = [...host.querySelectorAll("a")].find(node => node.textContent?.trim() === label);
  if (!found) throw new Error(`Missing link ${label}`);
  return found;
}

describe("Launcher navigation", () => {
  it("hides desktop-only entries in a browser while preserving return and other actions", async () => {
    vi.mocked(hasLauncherIpcBridge).mockReturnValue(false);
    const router = await render({ updateAvailable: true, updateFailed: true, updateInProgress: true });
    expect(host.textContent).not.toContain("回到桌面");
    expect(host.textContent).not.toContain("对话");
    expect(host.querySelector('a[href="/launcher/assistant"]')).toBeNull();
    expect(host.querySelector('a[href="/launcher/updates"]')).toBeNull();
    expect(host.querySelector('a[href="/launcher"]')?.textContent).toBe("项目与分支");
    const trigger = [...host.querySelectorAll("button")].find(node => node.textContent?.trim() === "设置")!;
    await act(async () => { trigger.focus(); trigger.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })); });
    const items = await vi.waitFor(() => {
      const found = [...document.querySelectorAll('[role="menuitem"]')].map(node => node.textContent?.trim());
      if (!found.includes("模型连接")) throw new Error("Missing menu item 模型连接");
      return found;
    });
    expect(items).toEqual(["模型连接", "诊断", "维护", "启动设置"]);
    await act(async () => document.querySelector('[role="menu"]')?.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
    await act(async () => link("返回工作台").click());
    expect(router.state.location.pathname).toBe("/");
    expect(returnLauncherToDesktop).not.toHaveBeenCalled();
  });

  it.each(["/launcher/assistant", "/launcher/updates"])("keeps a return route on the browser deep link %s", async entry => {
    vi.mocked(hasLauncherIpcBridge).mockReturnValue(false);
    const router = await render({}, entry);
    expect(host.querySelector('a[href="/launcher/assistant"]')).toBeNull();
    expect(link("返回工作台")).toBeTruthy();
    await act(async () => link("返回工作台").click());
    expect(router.state.location.pathname).toBe("/");
    expect(returnLauncherToDesktop).not.toHaveBeenCalled();
  });

  it("requests dialogue exit when the already-current dialogue entry is clicked", async () => {
    const router = await render({}, "/launcher/assistant");
    const onDialogueRequest = vi.fn();
    window.addEventListener(LAUNCHER_DIALOGUE_REQUEST_EVENT, onDialogueRequest);
    try {
      await act(async () => link("对话").click());
      expect(onDialogueRequest).toHaveBeenCalledOnce();
      expect(router.state.location.pathname).toBe("/launcher/assistant");
    } finally {
      window.removeEventListener(LAUNCHER_DIALOGUE_REQUEST_EVENT, onDialogueRequest);
    }
  });

  it("keeps two main entries under one features group and marks the selected page", async () => {
    const router = await render();
    const nav = host.querySelector('nav[aria-label="Launcher 功能导航"]')!;
    expect([...nav.querySelectorAll("p")].map(node => node.textContent)).toEqual(["功能"]);
    expect(nav.querySelector('[aria-label="个人助理功能"]')).toBeNull();
    expect(nav.textContent).not.toContain("个人助理");
    expect(nav.textContent).not.toContain("Launcher");
    expect(nav.textContent).not.toContain("平台概览");
    expect(nav.textContent).not.toContain("派遣与回执");
    for (const label of ["浏览器", "事务", "待办与提醒", "电脑操作", "对话偏好", "助理设置", "诊断", "维护", "启动设置", "版本更新"]) expect(nav.textContent).not.toContain(label);
    expect([...nav.querySelectorAll("a")].map(node => node.textContent?.trim())).toEqual(["对话", "项目与分支"]);
    for (const [label, path] of [["项目与分支", "/launcher"], ["对话", "/launcher/assistant"]]) {
      await act(async () => link(label).dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true, button: 0 })));
      expect(router.state.location.pathname + router.state.location.search).toBe(path);
      expect(link(label).getAttribute("aria-current")).toBe("page");
      expect(nav.querySelectorAll('a[aria-current="page"]')).toHaveLength(1);
    }
  });
  it.each(["tasks", "browser", "preferences", "settings"])("selects conversation for the legacy %s deep link", async panel => {
    await render({}, `/launcher/assistant?panel=${panel}`);
    expect(link("对话").getAttribute("aria-current")).toBe("page");
    expect([...host.querySelectorAll("a")].map(node => node.textContent?.trim())).toEqual(["对话", "项目与分支"]);
    expect(host.querySelectorAll('a[aria-current="page"]')).toHaveLength(1);
  });

  it("labels a required build separately from a ready update", async () => {
    await render({ updateAvailable: true, needsBuild: true });
    expect(link("更新待构建").getAttribute("href")).toBe("/launcher/updates");
    expect(host.textContent).not.toContain("有新版");
  });

  it("places explicit task content between the main entries and footer actions", async () => {
    await render({ taskContent: <div data-test-task-content>Task content</div>, updateAvailable: true });
    const nav = host.querySelector("nav")!;
    const features = nav.querySelector("[data-launcher-navigation-features]")!;
    const tasks = nav.querySelector("[data-launcher-navigation-tasks]")!;
    const footer = nav.querySelector("[data-launcher-navigation-footer]")!;
    expect([...nav.children]).toEqual([features, tasks, footer]);
    expect([...features.querySelectorAll("a")].map(node => node.textContent?.trim())).toEqual(["对话", "项目与分支"]);
    expect(tasks.querySelector("[data-test-task-content]")?.textContent).toBe("Task content");
    expect(footer.contains(link("更新有新版"))).toBe(true);
    expect([...footer.querySelectorAll("button")].map(node => node.textContent?.trim())).toEqual(["设置", "回到桌面"]);
  });

  it("leaves the task region empty when no task content is provided", async () => {
    await render();
    expect(host.querySelector("[data-launcher-navigation-tasks]")?.childElementCount).toBe(0);
    expect(host.querySelector('a[href="/launcher/assistant?panel=tasks"]')).toBeNull();
  });

  it("opens settings from the keyboard and keeps every destination reachable", async () => {
    const onNavigate = vi.fn();
    const router = await render({ onNavigate, updateAvailable: true });
    const trigger = [...host.querySelectorAll("button")].find(node => node.textContent?.includes("设置"))!;
    expect(trigger.textContent).not.toContain("有新版");
    expect(link("更新有新版").getAttribute("href")).toBe("/launcher/updates");
    for (const [label, path] of [["诊断", "/launcher/tools?view=diagnostics"], ["维护", "/launcher/tools?view=maintenance"], ["启动设置", "/launcher?view=settings"], ["版本更新", "/launcher/updates"]]) {
      await act(async () => { trigger.focus(); trigger.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })); });
      const item = await vi.waitFor(() => {
        const found = [...document.querySelectorAll('[role="menuitem"]')].find(node => node.textContent?.trim() === label);
        if (!found) throw new Error(`Missing menu item ${label}`);
        return found as HTMLElement;
      });
      await act(async () => item.click());
      expect(router.state.location.pathname + router.state.location.search).toBe(path);
      if (label !== "版本更新") expect(trigger.getAttribute("aria-current")).toBe("page");
      else expect(router.state.location.state).toEqual({ launcherUpdatesReturnTo: "/launcher?view=settings" });
    }
    expect(onNavigate).toHaveBeenCalledTimes(4);
  });

  it("lists model connection first and opens it within Launcher", async () => {
    const onNavigate = vi.fn();
    const router = await render({ onNavigate });
    const trigger = [...host.querySelectorAll("button")].find(node => node.textContent?.trim() === "设置")!;
    await act(async () => { trigger.focus(); trigger.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })); });
    const items = await vi.waitFor(() => {
      const found = [...document.querySelectorAll('[role="menuitem"]')].map(node => node.textContent?.trim());
      if (!found.includes("模型连接")) throw new Error("Missing menu item 模型连接");
      return found;
    });
    expect(items.indexOf("模型连接")).toBeLessThan(items.indexOf("诊断"));
    expect(items).not.toContain("模型配置");
    const item = [...document.querySelectorAll('[role="menuitem"]')].find(node => node.textContent?.trim() === "模型连接") as HTMLElement;
    await act(async () => item.click());
    expect(trigger.getAttribute("aria-current")).toBe("page");
    expect(router.state.location.pathname + router.state.location.search).toBe("/launcher/model-connection");
    expect(onNavigate).toHaveBeenCalledTimes(1);
    expect(host.querySelector('[role="alert"]')).toBeNull();
  });

  it("provides a direct update link for failed updates", async () => {
    const router = await render({ updateFailed: true });
    expect(host.textContent).not.toContain("关闭窗口不会停止任务");
    await act(async () => link("更新失败").click());
    expect(router.state.location.pathname).toBe("/launcher/updates");
    expect(link("更新失败").getAttribute("aria-current")).toBe("page");
  });

  it("supports keyboard selection and Escape in the settings menu", async () => {
    const router = await render();
    const trigger = [...host.querySelectorAll("button")].find(node => node.textContent?.trim() === "设置")!;
    await act(async () => { trigger.focus(); trigger.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true })); });
    const item = await vi.waitFor(() => {
      const found = [...document.querySelectorAll('[role="menuitem"]')].find(node => node.textContent?.trim() === "启动设置");
      if (!found) throw new Error("Missing settings item");
      return found as HTMLElement;
    });
    await act(async () => { item.focus(); item.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })); });
    expect(router.state.location.pathname + router.state.location.search).toBe("/launcher?view=settings");
    await act(async () => { trigger.focus(); trigger.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })); });
    const menu = await vi.waitFor(() => {
      const found = document.querySelector('[role="menu"]');
      if (!found) throw new Error("Missing settings menu");
      return found;
    });
    await act(async () => menu.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
    await vi.waitFor(() => { expect(document.querySelector('[role="menu"]')).toBeNull(); expect(document.activeElement).toBe(trigger); });
  });

  it("requests return once while pending, reports failure and allows retry", async () => {
    let reject!: (error: Error) => void;
    vi.mocked(returnLauncherToDesktop).mockImplementationOnce(() => new Promise((_resolve, fail) => { reject = fail; }))
      .mockResolvedValueOnce(undefined);
    await render();
    const button = [...host.querySelectorAll("button")].find(node => node.textContent?.includes("回到桌面"))!;
    await act(async () => { button.click(); button.click(); });
    expect(returnLauncherToDesktop).toHaveBeenCalledTimes(1);
    await act(async () => reject(new Error("返回失败")));
    expect(host.querySelector('[role="alert"]')?.textContent).toContain("返回失败");
    await act(async () => button.click());
    expect(returnLauncherToDesktop).toHaveBeenCalledTimes(2);
    expect(host.querySelector('[role="alert"]')).toBeNull();
  });

  it("shows an in-progress update and carries a whitelisted return path into updates", async () => {
    const router = await render({ updateInProgress: true }, "/launcher/assistant?panel=tasks#latest");
    const entry = link("更新进行中");
    await act(async () => entry.click());
    expect(router.state.location.pathname).toBe("/launcher/updates");
    expect(router.state.location.state).toEqual({ launcherUpdatesReturnTo: "/launcher/assistant?panel=tasks#latest" });
    await act(async () => link("更新进行中").click());
    expect(router.state.location.state).toEqual({ launcherUpdatesReturnTo: "/launcher/assistant?panel=tasks#latest" });
  });

  it("does not show an update entry for unresolved version checks", async () => {
    await render({}, "/launcher/assistant?panel=tasks#latest");
    expect(host.querySelector('a[href="/launcher/updates"]')).toBeNull();
    expect(host.textContent).not.toContain("待检测");
  });

  it("accepts only allowlisted local Launcher paths for update return navigation", () => {
    expect(safeLauncherReturnPath("/launcher/assistant?panel=tasks#latest")).toBe("/launcher/assistant?panel=tasks#latest");
    expect(safeLauncherReturnPath("/launcher/?view=settings")).toBe("/launcher?view=settings");
    for (const unsafe of [
      "https://example.com/launcher/assistant",
      "//example.com/launcher",
      "/chat",
      "/launcher/updates",
      "/launcher/../chat",
      "/launcher/assistant\n",
      "javascript:alert(1)",
      "",
    ]) expect(safeLauncherReturnPath(unsafe)).toBe("");
    expect(launcherUpdatesLinkState({ pathname: "/launcher/updates" })).toBeUndefined();
  });

});
