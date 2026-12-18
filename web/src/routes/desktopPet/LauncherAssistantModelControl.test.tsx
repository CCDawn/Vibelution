// @vitest-environment happy-dom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LauncherAssistantModelControl } from "./LauncherAssistantModelControl";
import type { LauncherAssistantModelChoice } from "../../api/launcherAssistant";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | undefined;
let container: HTMLDivElement;

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  container?.remove();
});

const CHOICES = [
  {
    modelId: "deepseek",
    label: "DeepSeek V4.1 Flash · 官方",
    providerLabel: "官方",
    isDefault: true,
    providerHealthy: true,
    missingApiKey: false,
    availability: "ready",
    providerEnabled: true,
  },
  {
    modelId: "next",
    label: "另一个模型",
    providerLabel: "官方",
    isDefault: false,
    providerHealthy: true,
    missingApiKey: false,
    availability: "ready",
    providerEnabled: true,
  },
  {
    modelId: "unavailable",
    label: "缺少密钥",
    providerLabel: "官方",
    isDefault: false,
    providerHealthy: true,
    missingApiKey: true,
    availability: "unavailable",
    providerEnabled: true,
  },
];

function options() {
  return [...document.querySelectorAll<HTMLButtonElement>('[role="option"]')];
}

function optionContaining(text: string) {
  return options().find(node => (node.textContent || "").includes(text));
}

async function renderControl(
  options_: { selectionDisabled?: boolean; pending?: boolean; unknownCurrent?: boolean;
    choices?: LauncherAssistantModelChoice[] } = {},
) {
  const onModelChange = vi.fn();
  const onOpenSettings = vi.fn();
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  await act(async () => root!.render(
    <LauncherAssistantModelControl
      lang="zh"
      modelId={options_.unknownCurrent ? "previous" : "deepseek"}
      modelDisplay="当前对话模型"
      choices={options_.choices ?? CHOICES}
      pending={options_.pending ?? false}
      selectionDisabled={options_.selectionDisabled ?? false}
      onModelChange={onModelChange}
      onOpenSettings={onOpenSettings}
    />,
  ));
  const trigger = container.querySelector<HTMLButtonElement>("button")!;
  return { onModelChange, onOpenSettings, trigger };
}

describe("Launcher model toolbar control", () => {
  it("reuses the conversation candidate list with provider groups, search and disable reasons", async () => {
    const { trigger, onModelChange } = await renderControl();
    expect(trigger.textContent).toContain("DeepSeek V4.1 Flash · 官方");
    expect(container.querySelector("select")).toBeNull();

    await act(async () => trigger.click());
    // Search field + provider disclosure come from the shared list body.
    expect(document.querySelector('input[aria-label="搜索模型"]')).toBeTruthy();
    const group = [...document.querySelectorAll<HTMLButtonElement>("button")]
      .find(node => (node.textContent || "").includes("官方") && node.hasAttribute("aria-expanded"))!;
    expect(group.getAttribute("aria-expanded")).toBe("true");

    const blocked = optionContaining("缺少密钥")!;
    expect(blocked.disabled).toBe(true);
    expect(blocked.textContent).toContain("此服务尚未配置 API Key");
    expect(blocked.getAttribute("aria-disabled")).toBe("true");

    const selectable = optionContaining("另一个模型")!;
    await act(async () => selectable.click());
    expect(onModelChange).toHaveBeenCalledExactlyOnceWith("next");
    expect(document.querySelector('input[aria-label="搜索模型"]')).toBeNull();
  });

  it("filters candidates by query inside the shared list", async () => {
    const { trigger } = await renderControl();
    await act(async () => trigger.click());
    const search = document.querySelector<HTMLInputElement>('input[aria-label="搜索模型"]')!;
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      setter?.call(search, "另一个");
      search.dispatchEvent(new Event("input", { bubbles: true }));
    });
    const visible = options().map(node => node.textContent || "");
    expect(visible.some(text => text.includes("另一个模型"))).toBe(true);
    expect(visible.some(text => text.includes("缺少密钥"))).toBe(false);
  });

  it("keeps settings accessible while model switching is locked by active work", async () => {
    const { trigger, onModelChange, onOpenSettings } = await renderControl({ selectionDisabled: true });
    await act(async () => trigger.click());
    expect(options().every(node => node.disabled)).toBe(true);
    const settings = [...document.querySelectorAll<HTMLButtonElement>("button")]
      .find(row => row.textContent === "模型设置")!;
    expect(settings.disabled).toBe(false);
    await act(async () => settings.click());
    expect(onOpenSettings).toHaveBeenCalledOnce();
    expect(onModelChange).not.toHaveBeenCalled();
  });

  it("offers cross-provider available and recent views for long catalogues", async () => {
    window.localStorage.clear();
    const many: LauncherAssistantModelChoice[] = Array.from({ length: 10 }, (_, index) => ({
      modelId: `model-${index}`,
      label: `模型 ${index}`,
      providerLabel: index % 2 === 0 ? "服务甲" : "服务乙",
      isDefault: index === 0,
      providerHealthy: true,
      missingApiKey: false,
      availability: "ready",
      providerEnabled: true,
    }));
    const { trigger } = await renderControl({ choices: many });
    await act(async () => trigger.click());
    const headings = () => [...document.querySelectorAll<HTMLButtonElement>("button")]
      .map(node => node.textContent || "");
    expect(headings().some(text => text.includes("可用模型"))).toBe(true);
    expect(headings().some(text => text.includes("最近使用"))).toBe(false);

    await act(async () => optionContaining("模型 3")!.click());
    await act(async () => trigger.click());

    expect(headings().some(text => text.includes("最近使用"))).toBe(true);
    expect(JSON.parse(window.localStorage.getItem("vibelution.launcherAssistant.recentModels") || "[]"))
      .toContain("model-3");
  });

  it("keeps provider groups only while searching", async () => {
    window.localStorage.clear();
    const many: LauncherAssistantModelChoice[] = Array.from({ length: 10 }, (_, index) => ({
      modelId: `model-${index}`,
      label: `模型 ${index}`,
      providerLabel: "服务甲",
      isDefault: false,
      providerHealthy: true,
      missingApiKey: false,
      availability: "ready",
      providerEnabled: true,
    }));
    const { trigger } = await renderControl({ choices: many });
    await act(async () => trigger.click());
    const search = document.querySelector<HTMLInputElement>('input[aria-label="搜索模型"]')!;
    await act(async () => {
      const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
      setter?.call(search, "模型 3");
      search.dispatchEvent(new Event("input", { bubbles: true }));
    });
    const headings = [...document.querySelectorAll<HTMLButtonElement>("button")]
      .map(node => node.textContent || "");
    expect(headings.some(text => text.startsWith("可用模型"))).toBe(false);
    expect(headings.some(text => text.startsWith("最近使用"))).toBe(false);
  });

  it("pins the bound model above catalogue order inside its provider group", async () => {
  const reordered = [
    { ...CHOICES[1], modelId: "next", label: "另一个模型" },
    { ...CHOICES[0], modelId: "deepseek", label: "DeepSeek V4.1 Flash · 官方" },
    { ...CHOICES[2], modelId: "unavailable", label: "缺少密钥" },
  ];
  const { trigger } = await renderControl({ choices: reordered });
  await act(async () => trigger.click());
  const visible = options().map(node => node.textContent || "");
  expect(visible[0]).toContain("DeepSeek V4.1 Flash");
  expect(visible[1]).toContain("另一个模型");
  expect(visible[2]).toContain("缺少密钥");
});

it("retains a current model absent from the catalogue and locks pending configuration", async () => {
    const { trigger } = await renderControl({ unknownCurrent: true });
    expect(trigger.textContent).toContain("当前对话模型");
    await act(async () => trigger.click());
    const currentRow = optionContaining("当前对话模型")!;
    expect(currentRow).toBeTruthy();
    expect(currentRow.textContent).toContain("不在当前可用模型目录中");
    expect(currentRow.disabled).toBe(true);
    expect(document.querySelector('input[aria-label="搜索模型"]')).toBeTruthy();

    await act(async () => root?.unmount());
    root = undefined;
    container.remove();
    const pending = await renderControl({ pending: true });
    expect(pending.trigger.disabled).toBe(true);
  });
  it("hides models whose provider is disabled", async () => {
    const choices = [
      { ...CHOICES[0] },
      { ...CHOICES[1], modelId: "hidden", label: "未启用模型", providerLabel: "停用服务", providerEnabled: false },
    ];
    const { trigger } = await renderControl({ choices });
    await act(async () => trigger.click());
    expect(options().some(node => (node.textContent || "").includes("未启用模型"))).toBe(false);
    expect([...document.querySelectorAll<HTMLButtonElement>("button[aria-expanded]")]
      .some(node => (node.textContent || "").includes("停用服务"))).toBe(false);
  });

  it("treats a missing provider switch as disabled until the host says enabled", async () => {
    const legacy: LauncherAssistantModelChoice = { ...CHOICES[1] };
    delete (legacy as { providerEnabled?: boolean }).providerEnabled;
    const { trigger } = await renderControl({ choices: [CHOICES[0], legacy] });
    await act(async () => trigger.click());
    expect(options().some(node => (node.textContent || "").includes("另一个模型"))).toBe(false);
  });

  it("distinguishes legacy catalogues from providers explicitly turned off", async () => {
    const { trigger } = await renderControl({ choices: [{ ...CHOICES[0], providerEnabled: undefined }] });
    await act(async () => trigger.click());
    expect(document.body.textContent).toContain("未收到服务商状态");
    expect(document.body.textContent).not.toContain("此服务未启用");
    expect(options().every(node => node.disabled)).toBe(true);
  });

  it("keeps the bound model visible when its provider is disabled", async () => {
    const choices = [{ ...CHOICES[0], providerLabel: "停用服务", providerEnabled: false }];
    const { trigger } = await renderControl({ choices });
    await act(async () => trigger.click());
    expect(options().some(node => (node.textContent || "").includes("DeepSeek V4.1 Flash"))).toBe(true);
  });

  it("lists enabled services and routes each row to model settings", async () => {
    const choices = [
      { ...CHOICES[0], providerLabel: "官方服务" },
      { ...CHOICES[1], providerLabel: "停用服务", providerEnabled: false },
    ];
    const { trigger, onOpenSettings } = await renderControl({ choices });
    await act(async () => trigger.click());
    // The provider heading is also a button, so address the service row by its
    // own accessible name instead of matching loose text.
    const row = [...document.querySelectorAll<HTMLButtonElement>("button")]
      .find(node => !node.hasAttribute("aria-expanded") && (node.textContent || "").trim() === "官方服务1");
    expect(row).toBeTruthy();
    expect(document.body.textContent).not.toContain("停用服务");
    await act(async () => row!.click());
    expect(onOpenSettings).toHaveBeenCalledTimes(1);
  });

});