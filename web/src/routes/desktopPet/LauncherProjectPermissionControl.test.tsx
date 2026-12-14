// @vitest-environment happy-dom
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { LauncherAssistantRequest } from "../../api/launcherAssistant";
import { LauncherProjectPermissionControl } from "./LauncherProjectPermissionControl";

const oldVersion = "a".repeat(64);
const newVersion = "b".repeat(64);
const availableScopes = ["agents:directory:read", "operations:read", "platform:overview:read", "source:read", "teams:write"];
const makeSnapshot = (projectId = "alpha", scopes = ["platform:overview:read"], version = oldVersion) =>
  ({ projectId, scopes, availableScopes, version });
let container: HTMLDivElement | undefined;
let root: Root | undefined;

const dialog = () => document.querySelector<HTMLElement>('[data-vui="launcher-project-permissions"]')!;
const button = (label: string, surface: HTMLElement = dialog()) =>
  [...surface.querySelectorAll("button")].find(item => item.textContent === label)!;
const permission = (label: string) =>
  [...dialog().querySelectorAll("input")].find(input => input.getAttribute("aria-label") === label)!;
async function click(element: HTMLElement) {
  await act(async () => element.click());
}
async function selectProject(projectId: string) {
  await act(async () => {
    const select = dialog().querySelector("select")!;
    select.value = projectId;
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
}

async function renderControl({
  read = async (projectId: string) => makeSnapshot(projectId), write = async (): Promise<unknown> => undefined, operatorTierEnabled = true,
}: {
  read?: (projectId: string) => Promise<unknown>;
  write?: (request: Extract<LauncherAssistantRequest, { operation: "changeProjectPermissions" }>) => Promise<unknown>;
  operatorTierEnabled?: boolean;
} = {}) {
  const invoke = vi.fn(async (request: LauncherAssistantRequest) => {
    if (request.operation === "projectPermissions") {
      if (request.projectId) return read(request.projectId);
      return { projects: [{ projectId: "alpha", name: "Alpha" }, { projectId: "beta", name: "Beta" }], operatorTierEnabled };
    }
    if (request.operation === "changeProjectPermissions") return write(request);
    throw new Error("Unexpected IPC");
  });
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("vibelutionLauncherAssistant", { invoke });
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  await act(async () => root!.render(createElement(LauncherProjectPermissionControl, { lang: "zh" })));
  expect(invoke).not.toHaveBeenCalled();
  await click(button("项目权限", container));
  expect(invoke).toHaveBeenCalledExactlyOnceWith({ operation: "projectPermissions" });
  return invoke;
}

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  container?.remove();
  vi.unstubAllGlobals();
});

describe("Launcher project permissions", () => {
  it("reads the selected project and saves only explicitly selected additions in one sorted write", async () => {
    const invoke = await renderControl({
      write: async () => makeSnapshot("alpha", ["platform:overview:read", "operations:read", "source:read"], newVersion),
    });
    await selectProject("alpha");
    expect(dialog().textContent).toContain("含隐藏会话与团队的运行状态，不含正文");
    expect(permission("项目概览").disabled).toBe(true);
    expect(permission("项目概览").parentElement?.closest('[data-vui="checkbox"]')?.parentElement?.textContent).toContain("已授权");
    const advanced = dialog().querySelector("details")!;
    expect(advanced.open).toBe(false);
    expect(advanced.textContent).toContain("修改团队配置和成员");
    expect(advanced.textContent).toContain("teams:write");
    await click(permission("读取源码"));
    await click(permission("运行明细"));
    expect(dialog().textContent).toContain("添加权限（2 项）");
    expect(invoke.mock.calls).toHaveLength(2);
    await click(button("确认保存"));
    expect(invoke).toHaveBeenLastCalledWith({ operation: "changeProjectPermissions", projectId: "alpha",
      add: true, version: oldVersion, scopes: ["operations:read", "source:read"] });
    expect(dialog().textContent).toContain("项目权限已保存");
    expect(button("确认保存").disabled).toBe(true);
  });

  it("keeps removals separate and rejects removing all granted permissions", async () => {
    const invoke = await renderControl({
      read: async id => makeSnapshot(id, ["platform:overview:read", "source:read"]),
      write: async () => makeSnapshot("alpha", ["platform:overview:read"], newVersion),
    });
    await selectProject("alpha");
    await click(permission("运行明细"));
    await click(button("移除权限"));
    expect(permission("运行明细").checked).toBe(false);
    expect(permission("运行明细").disabled).toBe(true);
    await click(permission("读取源码"));
    await click(permission("项目概览"));
    expect(dialog().textContent).toContain("至少保留一项权限");
    await click(button("确认保存"));
    expect(invoke.mock.calls).toHaveLength(2);
    await click(permission("项目概览"));
    await click(button("确认保存"));
    expect(invoke).toHaveBeenLastCalledWith({ operation: "changeProjectPermissions", projectId: "alpha",
      add: false, version: oldVersion, scopes: ["source:read"] });
  });

  it("clears selections and only reloads after an unconfirmed save", async () => {
    const read = vi.fn()
      .mockResolvedValueOnce(makeSnapshot())
      .mockResolvedValueOnce(makeSnapshot("alpha", ["platform:overview:read", "source:read"], newVersion));
    const invoke = await renderControl({ read, write: async () => { throw new Error("AUTHORIZATION_CONFLICT"); } });
    await selectProject("alpha");
    await click(permission("读取源码"));
    await click(button("确认保存"));
    expect(dialog().textContent).toContain("上次保存未确认。已刷新");
    expect(permission("读取源码").checked).toBe(false);
    expect(permission("读取源码").disabled).toBe(true);
    expect(button("确认保存").disabled).toBe(true);
    expect(invoke.mock.calls.map(([message]) => message.operation)).toEqual([
      "projectPermissions", "projectPermissions", "changeProjectPermissions", "projectPermissions",
    ]);
  });

  it("ignores a late read for the previous project and disables removal when the tier is closed", async () => {
    let finishAlpha!: (result: unknown) => void;
    const invoke = await renderControl({
      operatorTierEnabled: false,
      read: async id => id === "alpha" ? new Promise(resolve => { finishAlpha = resolve; }) : makeSnapshot(id, ["source:read"], newVersion),
      write: async () => makeSnapshot("beta", ["source:read", "platform:overview:read"]),
    });
    await selectProject("alpha");
    await selectProject("beta");
    await act(async () => finishAlpha(makeSnapshot("alpha")));
    expect(dialog().textContent).toContain("高级操作已关闭");
    expect(button("移除权限").disabled).toBe(true);
    expect(permission("读取源码").disabled).toBe(true);
    await click(permission("项目概览"));
    await click(button("确认保存"));
    expect(invoke).toHaveBeenLastCalledWith({ operation: "changeProjectPermissions", projectId: "beta",
      add: true, version: newVersion, scopes: ["platform:overview:read"] });
  });
});
