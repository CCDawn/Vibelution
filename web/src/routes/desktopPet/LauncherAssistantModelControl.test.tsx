// @vitest-environment happy-dom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { LauncherAssistantModelChoice } from "../../api/launcherAssistant";
import { LauncherAssistantModelControl } from "./LauncherAssistantModelControl";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | undefined;
let container: HTMLDivElement;

beforeEach(() => {
  window.localStorage.clear();
});

afterEach(async () => {
  await unmountControl();
});

async function unmountControl() {
  await act(async () => root?.unmount());
  root = undefined;
  container?.remove();
}

const CHOICES: LauncherAssistantModelChoice[] = [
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

function visibleOptions() {
  return options().filter(node => !node.closest("[hidden]"));
}

function optionContaining(text: string) {
  return options().find(node => (node.textContent || "").includes(text));
}

function groupHeaders() {
  return [...document.querySelectorAll<HTMLButtonElement>(
    '[data-vui="conversation-model-candidate-list"] button[aria-expanded]',
  )];
}

function groupHeaderContaining(text: string) {
  return groupHeaders().find(node => (node.textContent || "").includes(text));
}

function recentSection() {
  return [...document.querySelectorAll<HTMLElement>('section[data-presentation="section"]')]
    .find(node => (node.textContent || "").includes("最近使用"));
}

function searchInput() {
  return document.querySelector<HTMLInputElement>('input[aria-label="搜索模型"]');
}

async function setSearchValue(input: HTMLInputElement, value: string) {
  await act(async () => {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
    setter?.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
}

async function renderControl(
  props: {
    selectionDisabled?: boolean;
    pending?: boolean;
    unknownCurrent?: boolean;
    choices?: LauncherAssistantModelChoice[];
    modelId?: string;
    modelDisplay?: string;
    omitSettings?: boolean;
    lang?: "zh" | "en";
    showSetupAction?: boolean;
  } = {},
) {
  const onModelChange = vi.fn();
  const onOpenSettings = vi.fn();
  const modelId = props.modelId ?? (props.unknownCurrent ? "previous" : "deepseek");
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  await act(async () => root!.render(
    <LauncherAssistantModelControl
      lang={props.lang ?? "zh"}
      modelId={modelId}
      modelDisplay={props.modelDisplay ?? "当前对话模型"}
      choices={props.choices ?? CHOICES}
      pending={props.pending ?? false}
      selectionDisabled={props.selectionDisabled ?? false}
      onModelChange={onModelChange}
      onOpenSettings={props.omitSettings ? undefined : onOpenSettings}
      showSetupAction={props.showSetupAction}
    />,
  ));
  const trigger = container.querySelector<HTMLButtonElement>("button")!;
  return { onModelChange, onOpenSettings, trigger };
}

describe("Launcher model toolbar control", () => {
  it("reuses the compact conversation candidate list with provider groups, search and disable reasons", async () => {
    const { trigger, onModelChange } = await renderControl();
    expect(trigger.textContent).toContain("DeepSeek V4.1 Flash · 官方");
    expect(container.querySelector("select")).toBeNull();

    await act(async () => trigger.click());
    const search = searchInput();
    expect(search).toBeTruthy();
    expect(search!.placeholder).toBe("搜索模型或服务商");
    expect(document.querySelector('[data-appearance="compact"]')).toBeTruthy();

    const group = groupHeaderContaining("官方")!;
    expect(group.getAttribute("aria-expanded")).toBe("true");
    expect(group.textContent).toContain("3 个模型");
    const panel = document.getElementById(group.getAttribute("aria-controls")!);
    expect(panel?.hidden).toBe(false);
    const badge = [...group.querySelectorAll<HTMLElement>('span[aria-hidden="true"]')]
      .find(node => node.textContent === "官");
    expect(badge).toBeTruthy();

    const current = optionContaining("DeepSeek V4.1 Flash")!;
    expect(current.getAttribute("aria-selected")).toBe("true");
    const blocked = optionContaining("缺少密钥")!;
    expect(blocked.disabled).toBe(true);
    expect(blocked.textContent).toContain("此服务尚未配置 API Key");
    expect(blocked.getAttribute("aria-disabled")).toBe("true");

    const selectable = optionContaining("另一个模型")!;
    await act(async () => selectable.click());
    expect(onModelChange).toHaveBeenCalledExactlyOnceWith("next");
    expect(searchInput()).toBeNull();
  });

  it("pins the current provider first with other providers collapsed, and expands matches while searching", async () => {
    const choices: LauncherAssistantModelChoice[] = [
      { ...CHOICES[0], modelId: "beta-1", label: "服务乙模型", providerLabel: "服务乙", isDefault: false },
      { ...CHOICES[0], modelId: "deepseek", label: "官方主模型", providerLabel: "官方" },
      { ...CHOICES[0], modelId: "alpha-1", label: "服务甲模型", providerLabel: "服务甲", isDefault: false },
    ];
    const { trigger } = await renderControl({ choices });
    await act(async () => trigger.click());

    const headers = groupHeaders();
    expect(headers).toHaveLength(3);
    expect(headers[0]!.textContent).toContain("官方");
    expect(headers[1]!.textContent).toContain("服务乙");
    expect(headers[2]!.textContent).toContain("服务甲");
    expect(headers[0]!.getAttribute("aria-expanded")).toBe("true");
    expect(headers[1]!.getAttribute("aria-expanded")).toBe("false");
    expect(headers[2]!.getAttribute("aria-expanded")).toBe("false");
    expect(document.getElementById(headers[1]!.getAttribute("aria-controls")!)?.hidden).toBe(true);
    expect(visibleOptions().map(node => node.textContent || "")).toEqual([expect.stringContaining("官方主模型")]);

    const search = searchInput()!;
    await setSearchValue(search, "服务乙");
    const matchingHeader = groupHeaderContaining("服务乙")!;
    expect(matchingHeader.getAttribute("aria-expanded")).toBe("true");
    expect(document.getElementById(matchingHeader.getAttribute("aria-controls")!)?.hidden).toBe(false);
    expect(visibleOptions().map(node => node.textContent || "")).toEqual([expect.stringContaining("服务乙模型")]);
    expect(groupHeaders()).toHaveLength(1);
  });

  it("shows recent non-current models after a switch and keeps the previous bound model", async () => {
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
    const first = await renderControl({ choices: many, modelId: "model-0" });
    await act(async () => first.trigger.click());
    expect(recentSection()).toBeUndefined();

    await act(async () => optionContaining("模型 3")!.click());
    expect(first.onModelChange).toHaveBeenCalledWith("model-3");
    expect(JSON.parse(window.localStorage.getItem("vibelution.launcherAssistant.recentModels") || "[]"))
      .toEqual(["model-3", "model-0"]);
    await unmountControl();

    const second = await renderControl({ choices: many, modelId: "model-3" });
    await act(async () => second.trigger.click());
    const section = recentSection();
    expect(section).toBeTruthy();
    // Recent is a static section heading, not a collapsible provider group.
    expect(section!.querySelector("button[aria-expanded]")).toBeNull();
    expect(section!.textContent).toContain("最近使用");
    expect(section!.textContent).toContain("模型 0");
    expect(section!.textContent).not.toContain("模型 3");
    expect(section!.querySelector('[role="listbox"]')?.hasAttribute("hidden")).toBe(false);
    // The bound model's provider is still pinned above catalogue order.
    expect(groupHeaders()[0]!.textContent).toContain("服务乙");
    expect(groupHeaders()[0]!.getAttribute("aria-expanded")).toBe("true");
    await unmountControl();

    window.localStorage.setItem("vibelution.launcherAssistant.recentModels", JSON.stringify(["model-3"]));
    const onlyCurrent = await renderControl({ choices: many, modelId: "model-3" });
    await act(async () => onlyCurrent.trigger.click());
    expect(recentSection()).toBeUndefined();
  });

  it("shows the enabled service count and keeps model settings reachable while switching is locked", async () => {
    const choices: LauncherAssistantModelChoice[] = [
      { ...CHOICES[0], providerLabel: "官方服务" },
      { ...CHOICES[1], modelId: "other", label: "其他模型", providerLabel: "备用服务" },
      { ...CHOICES[2], modelId: "disabled", label: "停用模型", providerLabel: "停用服务", providerEnabled: false },
    ];
    const { trigger, onModelChange, onOpenSettings } = await renderControl({
      choices,
      selectionDisabled: true,
    });
    await act(async () => trigger.click());

    const locked = document.querySelector('[role="status"]');
    expect(locked?.textContent).toContain("模型切换已锁定");
    expect(options().every(node => node.disabled)).toBe(true);
    expect(document.body.textContent).toContain("2 个服务已启用");
    expect(document.body.textContent).not.toContain("停用服务");
    expect(document.body.textContent).not.toContain("停用模型");

    const settings = [...document.querySelectorAll<HTMLButtonElement>("button")]
      .find(row => row.textContent === "模型设置")!;
    expect(settings.disabled).toBe(false);
    await act(async () => settings.click());
    expect(onOpenSettings).toHaveBeenCalledOnce();
    expect(onModelChange).not.toHaveBeenCalled();
    expect(searchInput()).toBeNull();
  });

  it("omits the footer when no settings action is supplied", async () => {
    const { trigger } = await renderControl({ omitSettings: true });
    await act(async () => trigger.click());
    expect(document.body.textContent).not.toContain("模型设置");
    expect(document.body.textContent).not.toContain("个服务已启用");
  });

  it("hides disabled providers and their models", async () => {
    const choices: LauncherAssistantModelChoice[] = [
      { ...CHOICES[0] },
      { ...CHOICES[1], modelId: "hidden", label: "未启用模型", providerLabel: "停用服务", providerEnabled: false },
      { ...CHOICES[2], modelId: "hidden-2", label: "另一个停用模型", providerLabel: "停用服务", providerEnabled: false },
    ];
    const { trigger } = await renderControl({ choices });
    await act(async () => trigger.click());
    expect(options().some(node => (node.textContent || "").includes("未启用模型"))).toBe(false);
    expect(options().some(node => (node.textContent || "").includes("另一个停用模型"))).toBe(false);
    expect(groupHeaders().some(node => (node.textContent || "").includes("停用服务"))).toBe(false);
    expect(document.body.textContent).not.toContain("停用服务");
    expect(document.body.textContent).toContain("1 个服务已启用");
  });

  it("keeps one honest non-switchable current row when its provider is disabled", async () => {
    const choices: LauncherAssistantModelChoice[] = [
      { ...CHOICES[0], providerLabel: "停用服务", providerEnabled: false },
      { ...CHOICES[1], modelId: "same-disabled", label: "同服务其他模型", providerLabel: "停用服务", providerEnabled: false },
      { ...CHOICES[2], modelId: "other-disabled", label: "另一停用模型", providerLabel: "另一停用服务", providerEnabled: false },
      { ...CHOICES[1], modelId: "enabled", label: "已启用模型", providerLabel: "官方", providerEnabled: true },
    ];
    const { trigger } = await renderControl({ choices });
    await act(async () => trigger.click());

    const headers = groupHeaders();
    expect(headers[0]!.textContent).toContain("停用服务");
    expect(headers[0]!.getAttribute("aria-expanded")).toBe("true");
    expect(headers.some(node => (node.textContent || "").includes("另一停用服务"))).toBe(false);
    const current = optionContaining("DeepSeek V4.1 Flash")!;
    expect(current.disabled).toBe(true);
    expect(current.textContent).toContain("此服务未启用");
    expect(options().some(node => (node.textContent || "").includes("同服务其他模型"))).toBe(false);
    expect(options().some(node => (node.textContent || "").includes("另一停用模型"))).toBe(false);
    // The catalog still has another enabled provider, so only that one counts.
    expect(document.body.textContent).toContain("1 个服务已启用");
  });

  it("pins the bound model above catalogue order inside its provider group", async () => {
    const reordered = [
      { ...CHOICES[1], modelId: "next", label: "另一个模型" },
      { ...CHOICES[0], modelId: "deepseek", label: "DeepSeek V4.1 Flash · 官方" },
      { ...CHOICES[2], modelId: "unavailable", label: "缺少密钥" },
    ];
    const { trigger } = await renderControl({ choices: reordered });
    await act(async () => trigger.click());
    const visible = visibleOptions().map(node => node.textContent || "");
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
    expect(searchInput()).toBeTruthy();

    await unmountControl();
    const pending = await renderControl({ pending: true });
    expect(pending.trigger.disabled).toBe(true);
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
    expect(options().every(node => node.disabled)).toBe(true);
  });

  it("shows an honest no-services state when nothing is enabled", async () => {
    const disabled: LauncherAssistantModelChoice[] = [
      { ...CHOICES[0], modelId: "disabled", label: "停用模型", providerLabel: "停用服务", providerEnabled: false },
    ];
    const { trigger, onOpenSettings } = await renderControl({
      choices: disabled,
      modelId: "",
      modelDisplay: "未绑定模型",
    });
    await act(async () => trigger.click());
    expect(document.body.textContent).toContain("还没有启用的模型服务");
    expect(document.body.textContent).toContain("在「模型设置」中启用至少一个服务并配置 API Key 后，这里会列出可用模型。");
    expect(options()).toHaveLength(0);
    expect(searchInput()).toBeNull();
    expect(document.body.textContent).toContain("未启用服务");
    const settings = [...document.querySelectorAll<HTMLButtonElement>("button")]
      .find(row => row.textContent === "模型设置")!;
    await act(async () => settings.click());
    expect(onOpenSettings).toHaveBeenCalledOnce();
  });

  it("shows a clearable search empty state that restores focus to the search field", async () => {
    const { trigger } = await renderControl();
    await act(async () => trigger.click());
    const search = searchInput()!;
    await setSearchValue(search, "不存在的模型");
    expect(document.body.textContent).toContain("没有匹配的模型");
    expect(document.body.textContent).toContain("换个关键词，或检查对应服务是否已经启用。");
    expect(options()).toHaveLength(0);

    const clear = [...document.querySelectorAll<HTMLButtonElement>("button")]
      .find(row => row.textContent === "清除搜索")!;
    expect(clear).toBeTruthy();
    await act(async () => clear.click());
    expect(searchInput()?.value).toBe("");
    expect(visibleOptions().length).toBeGreaterThan(0);
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 30));
    });
    expect(document.activeElement).toBe(searchInput());
  });

  it("shows a primary model-service entry outside the popover when no model is bound", async () => {
    const { trigger, onOpenSettings } = await renderControl({
      choices: [], modelId: "", modelDisplay: "未绑定模型",
    });
    const setup = [...container.querySelectorAll<HTMLButtonElement>("button")]
      .find(node => node.textContent?.trim() === "配置模型服务");
    expect(setup).toBeTruthy();
    expect(setup?.closest("[data-launcher-assistant-model-control]")).toBe(container.firstElementChild);
    expect(container.querySelector('[role="option"]')).toBeNull();
    expect(trigger.textContent).toContain("未绑定模型");
    expect(trigger.parentElement?.className).toContain("flex-wrap");

    await act(async () => setup!.click());
    expect(onOpenSettings).toHaveBeenCalledOnce();
    expect(searchInput()).toBeNull();
  });

  it("shows the entry for an unusable bound model, including its English label", async () => {
    const { onOpenSettings } = await renderControl({
      choices: [CHOICES[2]!], modelId: "unavailable", modelDisplay: "缺少密钥", lang: "en",
    });
    const setup = [...container.querySelectorAll<HTMLButtonElement>("button")]
      .find(node => node.textContent?.trim() === "Configure model service");
    expect(setup).toBeTruthy();
    expect(setup?.title).toBe("Open Model connection to add a usable service and bind the assistant");
    await act(async () => setup!.click());
    expect(onOpenSettings).toHaveBeenCalledOnce();
  });

  it("omits the setup entry for a ready binding or when no navigation callback exists", async () => {
    await renderControl();
    expect([...container.querySelectorAll("button")].some(node => node.textContent?.trim() === "配置模型服务")).toBe(false);
    await unmountControl();
    await renderControl({ choices: [], modelId: "", modelDisplay: "未绑定模型", omitSettings: true });
    expect([...container.querySelectorAll("button")].some(node => node.textContent?.trim() === "配置模型服务")).toBe(false);
  });

  it("hides only the external setup entry when the route already owns it and keeps model settings reachable", async () => {
    const { trigger, onOpenSettings } = await renderControl({
      choices: [], modelId: "", modelDisplay: "未绑定模型", showSetupAction: false,
    });
    expect([...container.querySelectorAll("button")]
      .some(node => node.textContent?.trim() === "配置模型服务")).toBe(false);
    await act(async () => trigger.click());
    const settings = [...document.querySelectorAll<HTMLButtonElement>("button")]
      .find(row => row.textContent === "模型设置");
    expect(settings).toBeTruthy();
    await act(async () => settings!.click());
    expect(onOpenSettings).toHaveBeenCalledOnce();
  });
});
