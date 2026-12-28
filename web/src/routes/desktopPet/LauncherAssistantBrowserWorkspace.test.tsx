// @vitest-environment happy-dom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { browserState, safeBrowserUrl } from "../../api/launcherAssistantBrowser";
import { LAUNCHER_DIALOGUE_REQUEST_EVENT } from "../../app/launcherNavigationModel";
import { LauncherAssistantBrowserWorkspace } from "./LauncherAssistantBrowserWorkspace";
import type { LauncherControlContinuation } from "./useLauncherControlContinuation";
const control = vi.hoisted(() => ({ capture: vi.fn(), complete: vi.fn(), cancel: vi.fn() }));
vi.mock("./LauncherAssistantRoute", () => ({ LauncherAssistantRoute: ({ onControlContinuationReady }: { onControlContinuationReady?: (value: LauncherControlContinuation | null) => void }) => {
  React.useEffect(() => { onControlContinuationReady?.(control); return () => onControlContinuationReady?.(null); }, [onControlContinuationReady]);
  return <div>原生对话<input aria-label="对话草稿" /></div>;
} }));
vi.mock("../../i18n/useShellI18n", () => ({ useShellI18n: () => ({ lang: "zh" }) }));
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const page = { id: "one", url: "https://example.com/path?secret=1#part", title: "Example", loading: false, canGoBack: true, canGoForward: false };
const initial = { pages: [page], activePageId: "one", takeover: false };
let root: Root, host: HTMLDivElement, invoke: ReturnType<typeof vi.fn>, onChanged: ReturnType<typeof vi.fn>;
function button(label: string) { const found = [...host.querySelectorAll("button")].find(node => node.getAttribute("aria-label") === label || node.textContent?.trim() === label); if (!found) throw new Error(`Missing ${label}`); return found; }
beforeEach(() => {
  control.capture.mockReset(); control.complete.mockReset(); control.cancel.mockReset();
  Object.defineProperty(window, "innerWidth", { configurable: true, writable: true, value: 1000 });
  window.localStorage.clear();
  invoke = vi.fn(async () => initial); onChanged = vi.fn(() => () => {});
  window.vibelutionLauncherBrowser = { invoke, onChanged };
  host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); delete window.vibelutionLauncherBrowser; vi.restoreAllMocks(); vi.unstubAllGlobals(); });
async function render(revealRequested = true) { await act(async () => { root.render(<LauncherAssistantBrowserWorkspace revealRequested={revealRequested} />); }); }
describe("Launcher browser workspace", () => {
  it("keeps chat and omits native browser controls without a host", async () => {
    delete window.vibelutionLauncherBrowser;
    await render(true);
    expect(host.textContent).toContain("原生对话");
    expect(host.querySelector('[aria-label="打开网页"]')).toBeNull();
    expect(invoke).not.toHaveBeenCalled();
  });
  it.each([1000, 600])("starts in conversation at %spx and reveals the same pane on a native request", async width => {
    window.innerWidth = width;
    let show: (() => void) | undefined;
    window.vibelutionLauncherBrowser!.onShow = listener => { show = listener; return () => {}; };
    await render(false);
    const draft = host.querySelector<HTMLInputElement>('input[aria-label="对话草稿"]')!;
    draft.value = "保留草稿";
    expect(button("打开网页")).toBeTruthy();
    expect(host.querySelector('[data-vui="split-workspace"]')?.className).toContain('[&>[data-vui=split-main]]:!hidden');
    expect(button("打开网页").textContent).toBe("网页");
    expect([...host.querySelectorAll("button[aria-pressed]")].some(node => node.textContent === "网页")).toBe(false);
    await act(async () => show?.());
    expect(host.querySelector('button[aria-label="打开网页"]')).toBeNull();
    expect(host.querySelector<HTMLInputElement>('input[aria-label="对话草稿"]')).toBe(draft);
    expect(draft.value).toBe("保留草稿");
    expect(invoke.mock.calls.some(([payload]) => payload.operation === "close")).toBe(false);
  });
  it("reveals a legacy request without replacing the conversation and stays closed after the user folds it", async () => {
    await render(false);
    const draft = host.querySelector<HTMLInputElement>('input[aria-label="对话草稿"]')!;
    draft.value = "同一会话";
    await render(true);
    expect(host.querySelector('button[aria-label="打开网页"]')).toBeNull();
    expect(host.querySelector('input[aria-label="对话草稿"]')).toBe(draft);
    await act(async () => button("收起网页").click());
    await render(true);
    expect(button("打开网页")).toBeTruthy();
    expect(draft.value).toBe("同一会话");
  });
  it("drags beyond 520px and keeps browser space when the workspace shrinks", async () => {
    let width = 1200;
    const observers = new Set<ResizeObserverCallback>();
    vi.stubGlobal("ResizeObserver", class {
      constructor(private callback: ResizeObserverCallback) { observers.add(callback); }
      observe() {} disconnect() { observers.delete(this.callback); } unobserve() {}
    });
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockImplementation(() => ({ x: 0, y: 0, left: 0, top: 0, right: width, bottom: 800, width, height: 800, toJSON: () => ({}) }));
    const pointer = (type: string, x: number) => { const event = new Event(type, { bubbles: true }); Object.defineProperties(event, { button: { value: 0 }, clientX: { value: x } }); return event; };
    await render();
    const split = host.querySelector<HTMLElement>('[data-vui="split-workspace"]')!;
    const handle = host.querySelector<HTMLElement>('[role="separator"]')!;
    await act(async () => { handle.dispatchEvent(pointer("pointerdown", 0)); window.dispatchEvent(pointer("pointermove", 400)); await new Promise(resolve => setTimeout(resolve, 40)); window.dispatchEvent(pointer("pointerup", 400)); });
    expect(split.style.getPropertyValue("--pane-w-sidebar")).toBe("760px");
    expect(handle.getAttribute("aria-valuemax")).toBe("834");
    await act(async () => { handle.dispatchEvent(pointer("pointerdown", 0)); window.dispatchEvent(pointer("pointermove", 400)); await new Promise(resolve => setTimeout(resolve, 40)); window.dispatchEvent(pointer("pointerup", 400)); });
    expect(split.style.getPropertyValue("--pane-w-sidebar")).toBe("834px");
    width = 900;
    await act(async () => { for (const callback of [...observers]) callback([], {} as ResizeObserver); });
    expect(handle.getAttribute("aria-valuemax")).toBe("534");
    expect(split.style.getPropertyValue("--pane-w-sidebar")).toBe("534px");
    expect(JSON.parse(window.localStorage.getItem("vibelution.pane-layouts.v1") ?? "{}")["launcher-assistant-browser"].sidebar).toBe(534);
  });
  it("preserves complete addresses and rejects invalid or oversized URLs", () => {
    expect(safeBrowserUrl(page.url)).toBe(page.url);
    expect(browserState(initial).pages[0].url).toBe(page.url);
    expect(browserState({ ...initial, pages: [{ ...page, url: "" }] }).pages[0].url).toBe("");
    const prefix = "https://example.com/";
    const limit = prefix + "a".repeat(8192 - prefix.length);
    expect(safeBrowserUrl(limit)).toBe(limit);
    expect(() => safeBrowserUrl(limit + "a")).toThrow();
    expect(() => safeBrowserUrl(prefix + "中".repeat(1000))).toThrow();
    expect(() => browserState({ ...initial, pages: [{ ...page, url: limit + "a" }] })).toThrow();
    expect(() => browserState({ ...initial, pages: [{ ...page, url: "https://name:password@example.com/" }] })).toThrow();
    expect(() => safeBrowserUrl("file:///secret")).toThrow();
    expect(() => safeBrowserUrl("https://name:password@example.com/")).toThrow();
    expect(() => browserState({ ...initial, activePageId: "missing" })).toThrow();
  });
  it("displays and navigates with the complete address", async () => {
    await render();
    const input = host.querySelector<HTMLInputElement>('input[aria-label="网页地址"]')!;
    expect(input.value).toBe(page.url);
    await act(async () => host.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
    expect(invoke.mock.calls.some(([payload]) => payload.operation === "navigate" && payload.url === page.url)).toBe(true);
  });
  it("waits for takeover and clears native bounds when switching to chat", async () => {
    let resolve!: (value: unknown) => void;
    invoke.mockImplementation((payload: { operation: string }) => payload.operation === "takeover" ? new Promise(r => { resolve = r; }) : Promise.resolve(initial));
    await render();
    await act(async () => button("接手").click());
    expect(button("等待当前操作").disabled).toBe(true);
    expect(invoke.mock.calls.filter(([payload]) => payload.operation === "takeover")).toHaveLength(1);
    await act(async () => resolve({ ...initial, takeover: true }));
    expect(button("交给助理并继续")).toBeTruthy();
    await act(async () => { window.innerWidth = 600; window.dispatchEvent(new Event("resize")); });
    await act(async () => button("对话").click());
    expect(host.textContent).toContain("原生对话");
    expect(invoke.mock.calls.some(([payload]) => payload.operation === "bounds" && payload.bounds === null)).toBe(true);
  });
  it("continues the click-time task only after an explicit successful handoff", async () => {
    const intent = { requestId: "frozen" }; control.capture.mockReturnValue(intent);
    let resolve!: (value: unknown) => void;
    invoke.mockImplementation((payload: { operation: string }) => payload.operation === "resume"
      ? new Promise(done => { resolve = done; }) : Promise.resolve({ ...initial, takeover: true }));
    await render(); expect(control.capture).not.toHaveBeenCalled(); expect(control.complete).not.toHaveBeenCalled();
    await act(async () => button("交给助理并继续").click());
    expect(control.capture).toHaveBeenCalledOnce(); expect(control.complete).not.toHaveBeenCalled();
    await act(async () => resolve(initial));
    expect(control.complete).toHaveBeenCalledWith(intent, expect.any(Function));
    expect(control.complete).toHaveBeenCalledOnce();
  });
  it("does not continue if resume fails or control is still held by the user", async () => {
    control.capture.mockReturnValue({ requestId: "frozen" });
    invoke.mockResolvedValue({ ...initial, takeover: true });
    await render(); await act(async () => button("交给助理并继续").click());
    expect(control.complete).not.toHaveBeenCalled();
    invoke.mockRejectedValue(new Error("failed"));
    await act(async () => button("交给助理并继续").click());
    expect(control.complete).not.toHaveBeenCalled();
  });
  it("shows the page again when an explicit open arrives while narrow chat is selected", async () => {
    let show: (() => void) | undefined;
    window.vibelutionLauncherBrowser!.onShow = listener => { show = listener; return () => {}; };
    window.innerWidth = 600;
    await render();
    await act(async () => button("对话").click());
    expect(host.textContent).toContain("原生对话");
    await act(async () => show?.());
    expect(host.querySelector('[aria-label="浏览器"]')).toBeTruthy();
    expect(host.querySelector('[aria-label="网页地址"]')).toBeTruthy();
  });
  it("collapses without closing pages or remounting the conversation and restores its bounds", async () => {
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({ x: 40, y: 50, left: 40, top: 50, right: 440, bottom: 350, width: 400, height: 300, toJSON: () => ({}) });
    await render();
    const draft = host.querySelector<HTMLInputElement>('input[aria-label="对话草稿"]')!;
    draft.value = "未发送的草稿";
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 40)); });
    await act(async () => { button("收起网页").click(); await new Promise(resolve => setTimeout(resolve, 40)); });
    const split = host.querySelector('[data-vui="split-workspace"]')!;
    expect(split.className).toContain('[&>[data-vui=split-sidebar]]:!w-full');
    expect(split.className).toContain('[&>[data-vui=split-main]]:!hidden');
    expect(host.querySelector('input[aria-label="对话草稿"]')).toBe(draft);
    expect(draft.value).toBe("未发送的草稿");
    expect(invoke.mock.calls.at(-1)?.[0]).toEqual({ operation: "bounds", bounds: null });
    expect(invoke.mock.calls.some(([payload]) => payload.operation === "close")).toBe(false);
    await act(async () => { button("打开网页").click(); await new Promise(resolve => setTimeout(resolve, 40)); });
    expect(split.className).not.toContain('[&>[data-vui=split-main]]:!hidden');
    expect(host.querySelector('input[aria-label="对话草稿"]')).toBe(draft);
    expect(host.querySelector<HTMLInputElement>('input[aria-label="网页地址"]')?.value).toBe(page.url);
    expect(invoke.mock.calls.at(-1)?.[0]).toMatchObject({ operation: "bounds", bounds: { x: 40, y: 50, width: 400, height: 300 } });
  });
  it("reopens a collapsed panel when the host explicitly requests it", async () => {
    let show: (() => void) | undefined;
    window.vibelutionLauncherBrowser!.onShow = listener => { show = listener; return () => {}; };
    await render();
    await act(async () => button("收起网页").click());
    expect(button("打开网页")).toBeTruthy();
    await act(async () => show?.());
    expect(host.querySelector('button[aria-label="打开网页"]')).toBeNull();
    expect(host.querySelector('[data-vui="split-workspace"]')?.className).not.toContain('[&>[data-vui=split-main]]:!hidden');
  });
  it.each([1000, 600])("leaves the browser and full view on an explicit dialogue request at %spx", async width => {
    window.innerWidth = width;
    await render(false);
    const draft = host.querySelector<HTMLInputElement>('input[aria-label="对话草稿"]')!;
    draft.value = "保留未发送草稿";
    await act(async () => button("打开网页").click());
    const address = host.querySelector<HTMLInputElement>('input[aria-label="网页地址"]')!;
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    await act(async () => { setter.call(address, "https://example.com/draft"); address.dispatchEvent(new Event("input", { bubbles: true })); });
    await act(async () => button("展开网页").click());
    expect(button("回到对话")).toBeTruthy();
    await act(async () => { window.dispatchEvent(new Event(LAUNCHER_DIALOGUE_REQUEST_EVENT)); });
    expect(button("打开网页")).toBeTruthy();
    expect(button("展开网页")).toBeTruthy();
    expect(host.querySelector<HTMLInputElement>('input[aria-label="对话草稿"]')).toBe(draft);
    expect(draft.value).toBe("保留未发送草稿");
    expect(invoke.mock.calls.some(([payload]) => payload.operation === "close")).toBe(false);
    await act(async () => button("打开网页").click());
    expect(host.querySelector<HTMLInputElement>('input[aria-label="网页地址"]')).toBe(address);
    expect(address.value).toBe("https://example.com/draft");
    expect(host.querySelector<HTMLInputElement>('input[aria-label="对话草稿"]')).toBe(draft);
  });
  it("collapses into chat when an explicit dialogue route replaces browser reveal", async () => {
    await render(true);
    const draft = host.querySelector<HTMLInputElement>('input[aria-label="对话草稿"]')!;
    draft.value = "路由切换保留";
    await act(async () => button("展开网页").click());
    await render(false);
    expect(button("打开网页")).toBeTruthy();
    expect(button("展开网页")).toBeTruthy();
    expect(host.querySelector<HTMLInputElement>('input[aria-label="对话草稿"]')).toBe(draft);
    expect(draft.value).toBe("路由切换保留");
    expect(invoke.mock.calls.some(([payload]) => payload.operation === "close")).toBe(false);
  });
  it("keeps valid bounds when the host document is occluded", async () => {
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({ x: 40, y: 50, left: 40, top: 50, right: 440, bottom: 350, width: 400, height: 300, toJSON: () => ({}) });
    await render();
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); await new Promise(resolve => setTimeout(resolve, 40)); });
    expect(invoke.mock.calls.at(-1)?.[0]).toMatchObject({ operation: "bounds", bounds: { x: 40, y: 50, width: 400, height: 300 } });
  });
  it("publishes hidden document bounds and clears them without animation frames", async () => {
    vi.spyOn(document, "visibilityState", "get").mockReturnValue("hidden");
    vi.spyOn(window, "requestAnimationFrame").mockImplementation(() => 123);
    vi.spyOn(window, "cancelAnimationFrame").mockImplementation(() => {});
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({ x: 40, y: 50, left: 40, top: 50, right: 440, bottom: 350, width: 400, height: 300, toJSON: () => ({}) });
    await render();
    expect(invoke.mock.calls.at(-1)?.[0]).toEqual({ operation: "bounds", bounds: { x: 40, y: 50, width: 400, height: 300 } });
    const dialog = document.createElement("div"); dialog.setAttribute("data-vui", "dialog-overlay");
    await act(async () => { document.body.appendChild(dialog); await new Promise(resolve => setTimeout(resolve, 0)); });
    expect(invoke.mock.calls.at(-1)?.[0]).toEqual({ operation: "bounds", bounds: null });
    await act(async () => { dialog.remove(); await new Promise(resolve => setTimeout(resolve, 0)); });
    expect(invoke.mock.calls.at(-1)?.[0]).toEqual({ operation: "bounds", bounds: { x: 40, y: 50, width: 400, height: 300 } });
    await act(async () => button("收起网页").click());
    expect(invoke.mock.calls.at(-1)?.[0]).toEqual({ operation: "bounds", bounds: null });
    invoke.mockClear();
    await act(async () => root.unmount());
    expect(invoke.mock.calls.at(-1)?.[0]).toEqual({ operation: "bounds", bounds: null });
    root = createRoot(host);
  });
  it.each(["dialog-overlay", "popover"])("hides the native page behind a %s and restores its bounds after closing", async overlayKind => {
    vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue({ x: 40, y: 50, left: 40, top: 50, right: 440, bottom: 350, width: 400, height: 300, toJSON: () => ({}) });
    await render();
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 40)); });
    expect(invoke.mock.calls.some(([payload]) => payload.operation === "bounds" && payload.bounds?.width === 400)).toBe(true);
    const dialog = document.createElement("div"); dialog.setAttribute("data-vui", overlayKind);
    await act(async () => { document.body.appendChild(dialog); await new Promise(resolve => setTimeout(resolve, 40)); });
    expect(invoke.mock.calls.at(-1)?.[0]).toEqual({ operation: "bounds", bounds: null });
    await act(async () => { dialog.remove(); await new Promise(resolve => setTimeout(resolve, 40)); });
    expect(invoke.mock.calls.at(-1)?.[0]).toMatchObject({ operation: "bounds", bounds: { x: 40, y: 50, width: 400, height: 300 } });
  });
  it("rejects invalid address without invoking navigation", async () => {
    await render();
    const input = host.querySelector<HTMLInputElement>('input[aria-label="网页地址"]')!;
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    await act(async () => { setter.call(input, "javascript:alert(1)"); input.dispatchEvent(new Event("input", { bubbles: true })); });
    await act(async () => host.querySelector("form")!.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true })));
    expect(host.querySelector('[role="alert"]')?.textContent).toContain("http 或 https");
    expect(invoke.mock.calls.some(([payload]) => payload.operation === "navigate")).toBe(false);
  });
});

describe("Launcher browser accounts", () => {
  const globalProfile = { id: "global", label: "默认环境", kind: "global", allowAgent: true };
  const accountProfile = { id: "example", label: "示例账号", kind: "account", allowAgent: false };
  const accounts = { activeId: "global", profiles: [globalProfile, accountProfile] };
  const withAccounts = { ...initial, accounts };
  const withoutTabs = { ...withAccounts, pages: [], activePageId: null };
  const kaggle = { web: "mismatch", api: "match", entered: true, checkedAt: "2026-12-28T00:00:00.000Z" };
  let emit: (state: unknown) => void;

  const dialog = () => document.querySelector<HTMLElement>('[role="dialog"]')!;
  function dialogButton(label: string) {
    const found = [...document.body.querySelectorAll("button")].find(node => node.textContent?.trim() === label);
    if (!found) throw new Error(`Missing account button ${label}`);
    return found;
  }
  function controlByLabel<T extends HTMLElement>(name: string) {
    const control = [...document.body.querySelectorAll("label")].find(label => label.textContent === name)?.control;
    if (!control) throw new Error(`Missing field ${name}`);
    return control as T;
  }
  async function enter(name: string, value: string) {
    const input = controlByLabel<HTMLInputElement>(name);
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    await act(async () => { setter.call(input, value); input.dispatchEvent(new Event("input", { bubbles: true })); });
  }
  async function select(name: string, value: string) {
    const trigger = controlByLabel<HTMLButtonElement>(name);
    expect(trigger.getAttribute("role")).toBe("combobox");
    await act(async () => trigger.click());
    const option = [...document.querySelectorAll<HTMLElement>('[role="option"]')]
      .find(node => node.textContent?.trim() === value);
    if (!option) throw new Error(`Missing option ${value}`);
    await act(async () => option.click());
    expect(trigger.textContent).toContain(value);
  }
  async function openPanel() { await act(async () => button("浏览器账号").click()); }
  async function click(label: string) { await act(async () => dialogButton(label).click()); }
  async function fillCheck() {
    await enter("预期用户名", " example-user ");
    await enter("比赛 slug", " santa-2026 ");
  }

  beforeEach(() => {
    onChanged.mockImplementation(listener => { emit = listener; return () => {}; });
    invoke.mockResolvedValue(withAccounts);
  });

  it("keeps the old state shape and ignores malformed optional state without breaking tabs", async () => {
    invoke.mockResolvedValue(initial);
    await render();
    expect(host.querySelector('button[aria-label="浏览器账号"]')).toBeNull();
    expect(host.querySelector<HTMLInputElement>('[aria-label="网页地址"]')?.value).toBe(page.url);
    const invalid = { ...withAccounts, accounts: { ...accounts, activeId: "missing" }, kaggle: { ...kaggle, checkedAt: "invalid" } };
    expect(browserState(invalid)).toEqual(browserState(initial));
    expect(browserState({ ...withAccounts, kaggle })).toMatchObject({ accounts, kaggle });
  });

  it("selects, creates and authorizes profiles through the operator bridge", async () => {
    invoke.mockImplementation(async payload => {
      if (payload.operation === "switchProfile") {
        return { ...withoutTabs, accounts: { ...accounts, activeId: "example" } };
      }
      if (payload.operation === "allowAgent") {
        return { ...withoutTabs, accounts: { activeId: "example", profiles: [globalProfile, { ...accountProfile, allowAgent: true }] } };
      }
      return withoutTabs;
    });
    await render();
    await openPanel();
    expect(dialog()).toBeTruthy();
    await select("选择资料", "示例账号 · 账号");
    await click("切换到此资料");
    expect(invoke).toHaveBeenCalledWith({ operation: "switchProfile", profileId: "example" });
    expect(dialog().textContent).toContain("当前使用 · 示例账号");
    expect(host.textContent).toContain("当前资料未授权助理");
    await act(async () => controlByLabel<HTMLInputElement>("允许 Agent 使用此资料").click());
    expect(invoke).toHaveBeenCalledWith({ operation: "allowAgent", profileId: "example", allowed: true });
    expect(controlByLabel<HTMLInputElement>("允许 Agent 使用此资料").checked).toBe(true);
    await select("资料类型", "项目");
    await enter("资料名称", " 测试项目 ");
    await click("创建资料");
    expect(invoke).toHaveBeenCalledWith({ operation: "createProfile", kind: "project", label: "测试项目" });
  });

  it("blocks switching and active-profile clearing with tabs, and confirms the exact inactive profile", async () => {
    await render();
    await openPanel();
    expect(dialogButton("清除网站数据").disabled).toBe(true);
    await select("选择资料", "示例账号 · 账号");
    expect(dialogButton("切换到此资料").disabled).toBe(true);
    await click("清除网站数据");
    expect(document.body.textContent).toContain("将清除「示例账号」的网站数据");
    expect(invoke.mock.calls.some(([payload]) => payload.operation === "clearProfile")).toBe(false);
    await click("取消");
    expect(invoke.mock.calls.some(([payload]) => payload.operation === "clearProfile")).toBe(false);
    await click("清除网站数据");
    await click("确认清除");
    expect(invoke).toHaveBeenCalledWith({ operation: "clearProfile", profileId: "example" });
    expect(dialog().textContent).toContain("网站数据已清除");
    await act(async () => emit(withoutTabs));
    expect(dialogButton("切换到此资料").disabled).toBe(false);
  });

  it("shows separate Kaggle verdicts and a timestamp, then discards them on navigation or profile switch", async () => {
    invoke.mockImplementation(async payload => payload.operation === "checkKaggle" ? { ...withAccounts, kaggle } : withAccounts);
    await render();
    await openPanel();
    expect(dialog().textContent).toContain("Your/My Profile");
    expect(dialog().textContent).toContain("本机的 Kaggle 官方授权");
    expect(dialog().textContent).toContain("santa-2026, squares-in-squares, playground-series-s6e12");
    await enter("预期用户名", "example-user");
    await enter("比赛 slug", "unsupported-slug");
    expect(dialogButton("核验 Kaggle").disabled).toBe(true);
    await fillCheck();
    await click("核验 Kaggle");
    expect(invoke).toHaveBeenCalledWith({ operation: "checkKaggle", account: "example-user", slug: "santa-2026" });
    expect([...dialog().querySelectorAll("dd")].slice(0, 3).map(node => node.textContent)).toEqual(["不匹配", "匹配", "已参赛"]);
    expect(dialog().querySelector("time")?.dateTime).toBe(kaggle.checkedAt);
    await act(async () => emit({ ...withAccounts, pages: [{ ...page, url: "https://example.com/next" }] }));
    expect(dialog().querySelector("time")).toBeNull();
    await act(async () => emit(withAccounts));
    await click("核验 Kaggle");
    expect(dialog().querySelector("time")).toBeTruthy();
    await act(async () => emit({ ...withoutTabs, accounts: { ...accounts, activeId: "example" } }));
    expect(dialog().querySelector("time")).toBeNull();
  });

  it("drops a late check result after a same-address reload starts", async () => {
    let resolve!: (value: unknown) => void;
    invoke.mockImplementation(async payload => payload.operation === "checkKaggle"
      ? new Promise(done => { resolve = done; })
      : withAccounts);
    await render();
    await openPanel();
    await fillCheck();
    await click("核验 Kaggle");
    await act(async () => emit({ ...withAccounts, pages: [{ ...page, loading: true }] }));
    await act(async () => emit(withAccounts));
    await act(async () => resolve({ ...withAccounts, kaggle }));
    expect(dialog().querySelector("time")).toBeNull();
  });
});
it("pins the interrupted task at takeover and refuses to continue on a different page", async () => {
  const interrupted = { requestId: "before-login" };
  control.capture.mockReturnValue(interrupted);
  await render();
  const notify = onChanged.mock.calls[0][0];
  await act(async () => notify({ ...initial, takeover: true }));
  expect(control.capture).toHaveBeenCalledOnce();
  const switched = { ...initial, pages: [{...page,id:"two"}], activePageId:"two" };
  await act(async () => notify({...switched,takeover:true}));
  invoke.mockResolvedValue(switched);
  await act(async () => button("交给助理并继续").click());
  expect(control.complete).not.toHaveBeenCalled();
  expect(control.capture).toHaveBeenCalledOnce();
});
