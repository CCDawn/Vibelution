// @vitest-environment happy-dom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ConfigProviderPresetOption, ConfigWorkspace } from "../api/types";
import LauncherModelSettingsRoute from "./LauncherModelSettingsRoute";
import { CONFIG_COPY } from "./config/configCopy";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const path = "/launcher/model-connection";
const originalConfig = {
  llm: { providers: { relay: { label: "Existing Relay", enabled: true, models: {
    "model.v1": { upstream_id: "remote-v1", label: "Original label" },
  } } } },
};

const providerTemplate: ConfigProviderPresetOption = {
  provider_preset_id: "test_relay",
  label: "Test relay",
  vendor_id: "test_relay",
  vendor_label: "Test relay",
  category: "relay",
  provider_id: "test_relay",
  source_preset_id: "test_relay",
  provider: {
    service_class: "relay",
    base_url: "https://preset.example.test/v1",
    auth_kind: "api_key",
    credential_ref: "env:TEST_RELAY_API_KEY",
    driver: "openai",
    protocols: { default: "chat_completions", allowed: ["chat_completions"] },
  },
  default_model: { model: "preset-model", model_ref: "test_relay/preset-model" },
};

function workspace(publicConfig: Record<string, unknown> = originalConfig, baseHash = "saved-first"): ConfigWorkspace {
  return {
    hash: `projection-${baseHash}`, baseHash, language: "zh", runtimeProfile: "balanced", defaultMode: "chat", defaultRoute: "", intakeMode: "manual",
    modeAvailability: { chat: true, self_evolution: false, supervised_evolution: false },
    domainAvailability: { chat: true, evolution: false, config: true },
    modelLibraryCount: 1, modelLabels: {}, modelImageInputSupport: {}, blockingCount: 0, warningCount: 0,
    sections: [], message: "", configPath: "", publicConfig,
    featureDecisions: { configRevision: "", source: "", features: {} }, rawToml: "",
    draftMeta: { pending_api_keys: {}, pending_cleared_api_keys: [] },
    diagnosis: { blocking_issues: [], warnings: [], suggested_actions: [] }, summary: {}, editorSections: [], editorMeta: {},
    modelPresetOptions: [], providerPresetOptions: [], modelOptions: [], schemaVersion: 2,
    providerOptions: [{ provider_id: "relay", label: "Existing Relay", enabled: true, context_window: 16000,
      service_class: "relay", vendor: "multi_model", driver: "openai", credential_state: "configured", default_protocol: "responses", pinned_count: 1 }],
    modelCatalog: { schemaVersion: 2, providerCount: 1, modelCount: 1, providers: {} },
    modelAliasUsage: { aliases: [], totalLiveReferenceCount: 0 },
  };
}

const twoServiceConfig = {
  llm: { providers: {
    relay: {
      label: "Existing Relay", enabled: true,
      base_url: "https://relay.original.test/v1", driver: "openai", credential_ref: "env:RELAY_API_KEY",
      protocols: { default: "responses", allowed: ["responses"] }, context_window: 16000,
      models: { "model.v1": { upstream_id: "remote-v1", label: "Original label" } },
    },
    backup: {
      label: "Backup Relay", enabled: true,
      base_url: "https://backup.original.test/v1", driver: "openai", credential_ref: "env:BACKUP_API_KEY",
      protocols: { default: "chat_completions", allowed: ["chat_completions"] }, context_window: 8000,
      models: { "model.v1": { upstream_id: "backup-v1", label: "Backup model" } },
    },
  } },
};

function twoServiceWorkspace() {
  const result = workspace(twoServiceConfig);
  result.providerOptions = [
    {
      provider_id: "relay", label: "Existing Relay", enabled: true, context_window: 16000,
      base_url: "https://relay.original.test/v1",
      service_class: "relay", vendor: "multi_model", driver: "openai", credential_state: "configured",
      default_protocol: "responses", pinned_count: 1,
    },
    {
      provider_id: "backup", label: "Backup Relay", enabled: true, context_window: 8000,
      base_url: "https://backup.original.test/v1",
      service_class: "relay", vendor: "multi_model", driver: "openai", credential_state: "configured",
      default_protocol: "chat_completions", pinned_count: 1,
    },
  ];
  result.modelCatalog = { schemaVersion: 2, providerCount: 2, modelCount: 2, providers: {} };
  result.modelLibraryCount = 2;
  return result;
}

const failed = (message: string) => ({ ok: false, error: { code: "TEST_FAILURE", message } });
const passed = (payload: unknown) => ({ ok: true, payload });

describe("Launcher model connection", () => {
  let host: HTMLDivElement;
  let root: Root;
  let client: QueryClient;
  const fetch = vi.fn();
  const openWorkbenchConfig = vi.fn();
  const startWorkbench = vi.fn();
  const assistantInvoke = vi.fn();
  const launcherInvoke = vi.fn();

  beforeEach(() => {
    vi.resetAllMocks();
    vi.stubGlobal("fetch", fetch);
    vi.stubGlobal("vibelutionLauncher", { launcherInvoke, openWorkbenchConfig, startWorkbench });
    vi.stubGlobal("vibelutionLauncherAssistant", { invoke: assistantInvoke });
    host = document.createElement("div");
    document.body.appendChild(host);
    root = createRoot(host);
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  });

  afterEach(async () => {
    await act(async () => root.unmount());
    client.clear();
    host.remove();
    vi.unstubAllGlobals();
  });

  it("offers explicit workbench navigation without reading either configuration when outside Launcher", async () => {
    vi.stubGlobal("vibelutionLauncher", undefined);
    await render();
    expect(host.querySelector('a[href="/config?section=models-profiles&page=model-connection"]')).toBeTruthy();
    const layout = host.querySelector<HTMLElement>("[data-launcher-model-settings-bridge-layout]");
    expect(layout).toBeTruthy();
    expect(layout?.className).toContain("place-items-center");
    const surface = layout?.querySelector<HTMLElement>('[data-launcher-model-settings-no-bridge="true"]');
    expect(surface).toBeTruthy();
    expect(surface?.getAttribute("data-fill")).toBe("false");
    expect(surface?.className).toContain("max-w-[min(100%,36rem)]");
    expect(launcherInvoke).not.toHaveBeenCalled();
    expect(fetch).not.toHaveBeenCalled();
  });

  async function render() {
    const router = createMemoryRouter([
      { path, element: <LauncherModelSettingsRoute /> },
      { path: "/launcher/assistant", element: <p>Launcher conversation</p> },
    ], { initialEntries: ["/launcher/assistant", `${path}?section=runtime-context&focus=health-diagnostics`] });
    await act(async () => root.render(<QueryClientProvider client={client}><RouterProvider router={router} /></QueryClientProvider>));
    return router;
  }

  async function waitForElement<T extends HTMLElement>(query: () => T | null | undefined): Promise<T> {
    let element = query();
    const deadline = Date.now() + 4000;
    while (!element && Date.now() < deadline) {
      await act(async () => new Promise((resolve) => setTimeout(resolve, 10)));
      element = query();
    }
    if (!element) throw new Error(`Control missing. Page says ${host.textContent}`);
    return element;
  }

  function button(label: string, parent: ParentNode = host) {
    return [...parent.querySelectorAll<HTMLButtonElement>("button")].find((item) => item.textContent?.trim() === label);
  }

  async function openModel() {
    const row = await waitForElement(() => host.querySelector<HTMLButtonElement>('[data-model-row="relay/model.v1"] button'));
    await act(async () => row.click());
    return await waitForElement(() => host.querySelector<HTMLInputElement>('[data-model-edit-field="label"] input'));
  }

  async function changeLabel(input: HTMLInputElement, label: string) {
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, label);
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
  }

  async function waitUntil(condition: () => boolean) {
    const deadline = Date.now() + 4000;
    while (!condition()) {
      if (Date.now() >= deadline) throw new Error("Timed out waiting for UI state. Page says " + host.textContent);
      await act(async () => new Promise((resolve) => setTimeout(resolve, 10)));
    }
  }

  function inputBySuffix(suffix: string) {
    return host.querySelector<HTMLInputElement>("input[id$='-" + suffix + "']");
  }

  async function setInputValue(suffix: string, value: string) {
    const control = await waitForElement(() => inputBySuffix(suffix));
    return await setControlValue(control, value);
  }

  async function setControlValue(control: HTMLInputElement, value: string) {
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(control, value);
      control.dispatchEvent(new Event("input", { bubbles: true }));
    });
    return control;
  }

  function providerButton(name: string) {
    return [...host.querySelectorAll<HTMLButtonElement>("button[aria-pressed]")]
      .find((item) => item.title.startsWith(`${name}\n`) || item.title === name);
  }

  function activeProviderText() {
    return host.querySelector<HTMLButtonElement>('button[aria-pressed="true"][title]')?.textContent ?? "";
  }

  function routeBaseUrlInput() {
    return [...host.querySelectorAll<HTMLInputElement>("input")]
      .find((input) => input.closest("label")?.textContent?.includes(CONFIG_COPY.zh.routeFieldBaseUrl));
  }

  async function chooseProvider(value: string) {
    const control = await waitForElement(() => host.querySelector<HTMLButtonElement>('[role="combobox"][id$="-provider"]'));
    await act(async () => control.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true })));
    const option = await waitForElement(() => [...document.querySelectorAll<HTMLElement>('[role="option"]')]
      .find((item) => item.textContent?.trim() === value));
    await act(async () => option.click());
  }

  function storageContents() {
    const dump = (storage: Storage) => Array.from({ length: storage.length }, (_, index) => {
      const key = storage.key(index) ?? "";
      return key + "=" + (storage.getItem(key) ?? "");
    }).join("\n");
    return dump(window.localStorage) + "\n" + dump(window.sessionStorage);
  }

  function assertNoWorkbenchCalls() {
    expect(fetch).not.toHaveBeenCalled();
    expect(openWorkbenchConfig).not.toHaveBeenCalled();
    expect(startWorkbench).not.toHaveBeenCalled();
    expect(assistantInvoke).not.toHaveBeenCalled();
    for (const [request] of launcherInvoke.mock.calls) {
      expect(request).toMatchObject({ schemaVersion: 1, path: "settings/models", init: { method: "POST" } });
    }
  }

  it("reads the live binding and verifies a change separately from the provider draft", async () => {
    launcherInvoke.mockResolvedValue(passed(workspace()));
    let bound = "relay/first";
    assistantInvoke.mockImplementation(async ({ operation, modelId }) => {
      if (operation === "setModel") {
        bound = modelId;
        return { modelId };
      }
      return {
        assistant: { agentId: "pa", directSessionId: "sid", displayName: "助理" },
        settings: { ok: true, displayName: "助理", modelId: bound,
          preferences: { characterId: "xiaoluo", showStatus: true, showTitles: true, showCompletion: true, idleMessage: "" },
          modelChoices: ["first", "second"].map(name => ({
            modelId: "relay/" + name, label: name, providerLabel: "Relay", providerEnabled: true,
            isDefault: name === "second", providerHealthy: true, missingApiKey: false, availability: "pinned",
          })) },
      };
    });
    await render();
    const read = await waitForElement(() => button("查看助理模型"));
    await act(async () => read.click());
    const trigger = await waitForElement(() => host.querySelector<HTMLButtonElement>("[data-launcher-assistant-model-control] button"));
    expect(host.textContent).toContain("relay/first");
    expect(host.textContent).toContain("relay/second");
    await act(async () => trigger.click());
    const next = await waitForElement(() => [...document.querySelectorAll<HTMLButtonElement>("button")]
      .find(node => node.textContent?.includes("second") && !node.hasAttribute("aria-expanded")));
    await act(async () => next.click());
    await waitForElement(() => host.textContent?.includes("已核实切换") ? host : null);
    expect(assistantInvoke.mock.calls.map(([call]) => call.operation)).toEqual(["status", "setModel", "status"]);
    expect(bound).toBe("relay/second");
    expect(host.textContent).not.toContain("relay/first");

    // A matching write receipt cannot override a contradictory live read.
    assistantInvoke.mockResolvedValueOnce({ modelId: "relay/first" });
    await act(async () => trigger.click());
    const first = await waitForElement(() => [...document.querySelectorAll<HTMLButtonElement>("button")]
      .find(node => node.textContent?.includes("first") && !node.hasAttribute("aria-expanded")));
    await act(async () => first.click());
    await waitForElement(() => host.textContent?.includes("尚未核实切换结果") ? host : null);
    expect(host.textContent).not.toContain("已核实切换");
    expect(host.textContent).toContain("relay/second");
  });

  it("loads existing services, saves a real model edit, and returns with the new baseline", async () => {
    let saved = workspace();
    const applies: Array<{ baseHash: string; baseConfig: unknown; publicConfig: typeof originalConfig }> = [];
    launcherInvoke.mockImplementation(async ({ init }) => {
      const { action, body } = init.body;
      if (action === "workspace") return passed(saved);
      if (action === "apply") {
        applies.push(body);
        saved = workspace(body.publicConfig, `saved-after-${applies.length}`);
        return passed(saved);
      }
      throw new Error(`Unexpected operation ${action}`);
    });
    const router = await render();
    const input = await openModel();
    expect(input.value).toBe("Original label");
    expect(host.querySelector('[data-vui-region="config-settings-split"] > [data-vui="split-sidebar"]')).toBeNull();
    expect(host.querySelector('[data-provider-action="subscription"]')).toBeNull();
    expect(button(CONFIG_COPY.zh.restartAssistant)?.disabled).toBe(false);
    expect(assistantInvoke).not.toHaveBeenCalled();

    await changeLabel(input, "Updated model");
    await act(async () => { await router.navigate("/launcher/assistant"); });
    expect(router.state.location.pathname).toBe(path);
    const stay = await waitForElement(() => button(CONFIG_COPY.zh.leaveGuardCancel, document.body));
    await act(async () => stay.click());
    expect(input.value).toBe("Updated model");
    await act(async () => button("保存")!.click());
    await waitForElement(() => button("保存")?.disabled ? button("保存") : null);
    expect(applies).toHaveLength(1);
    expect(applies[0]).toMatchObject({ baseHash: "saved-first", publicConfig: {
      llm: { providers: { relay: { models: { "model.v1": { label: "Updated model" } } } } } } });
    expect(Object.keys(applies[0].publicConfig)).toEqual(["llm"]);
    expect(applies[0].baseConfig).toEqual(originalConfig);
    expect(host.textContent).toContain("已保存模型配置，重启个人助理后生效。");
    expect(assistantInvoke).not.toHaveBeenCalled();

    await act(async () => { await router.navigate(-1); });
    expect(host.textContent).toContain("Launcher conversation");
    await act(async () => { await router.navigate(path); });
    const reopened = await openModel();
    expect(reopened.value).toBe("Updated model");
    await changeLabel(reopened, "Second edit");
    await act(async () => button("保存")!.click());
    await waitForElement(() => button("保存")?.disabled ? button("保存") : null);
    expect(applies).toHaveLength(2);
    expect(applies[1].baseHash).toBe("saved-after-1");
    expect(applies[1].baseConfig).toEqual(applies[0].publicConfig);
    assertNoWorkbenchCalls();

    assistantInvoke.mockResolvedValueOnce({ restarted: true, state: "ready" });
    await act(async () => button(CONFIG_COPY.zh.restartAssistant)!.click());
    const restartDialog = await waitForElement(() => document.querySelector<HTMLElement>('[role="dialog"]'));
    expect(restartDialog.textContent).toContain(CONFIG_COPY.zh.restartAssistantConfirmTitle);
    expect(restartDialog.textContent).toContain(CONFIG_COPY.zh.restartAssistantConfirmBody);
    expect(assistantInvoke).not.toHaveBeenCalled();
    await act(async () => button(CONFIG_COPY.zh.cancel, restartDialog)!.click());
    await waitUntil(() => !document.querySelector('[role="dialog"]'));
    expect(assistantInvoke).not.toHaveBeenCalled();
    await act(async () => button(CONFIG_COPY.zh.restartAssistant)!.click());
    const confirmedDialog = await waitForElement(() => document.querySelector<HTMLElement>('[role="dialog"]'));
    await act(async () => button(CONFIG_COPY.zh.restartAssistantConfirmAction, confirmedDialog)!.click());
    await waitForElement(() => host.textContent?.includes(CONFIG_COPY.zh.restartAssistantDone) ? host : null);
    expect(assistantInvoke).toHaveBeenCalledExactlyOnceWith({ operation: "restartHost", reason: "user_request" });
  });

  it("retries a failed Launcher read and keeps an edit available after a failed save", async () => {
    launcherInvoke
      .mockResolvedValueOnce(failed("Read temporarily unavailable"))
      .mockResolvedValueOnce(passed(workspace()))
      .mockResolvedValueOnce(failed("Save temporarily unavailable"))
      .mockImplementationOnce(async ({ init }) => passed(workspace(init.body.body.publicConfig, "saved-retry")));
    await render();
    const retry = await waitForElement(() => button(CONFIG_COPY.zh.refresh));
    expect(host.textContent).toContain("Read temporarily unavailable");
    await act(async () => retry.click());
    const input = await openModel();
    await changeLabel(input, "Kept draft");
    await act(async () => button("保存")!.click());
    await waitForElement(() => host.textContent?.includes("Save temporarily unavailable") ? host : null);
    expect(input.value).toBe("Kept draft");
    const retrySave = await waitForElement(() => !button("保存")?.disabled ? button("保存") : null);
    await act(async () => retrySave.click());
    await waitForElement(() => button("保存")?.disabled ? button("保存") : null);
    expect(launcherInvoke.mock.calls.map(([{ init }]) => init.body.action)).toEqual(["workspace", "workspace", "apply", "apply"]);
    expect(launcherInvoke.mock.calls[3][0].init.body.body.baseHash).toBe("saved-first");
    assertNoWorkbenchCalls();
  });

  it.each([
    ["zh", "首次连接个人助理", "当前第 1 步，共 4 步", "开始配置服务", "配置向导已在下方打开"],
    ["en", "Connect the personal assistant", "Step 1 of 4", "Start service setup", "The setup wizard is open below"],
  ] as const)("starts a first-time setup guide in %s without claiming completion", async (language, title, summary, start, opened) => {
    const fresh = workspace({ llm: { providers: {} } });
    fresh.language = language;
    fresh.providerOptions = [];
    fresh.modelCatalog = { schemaVersion: 2, providerCount: 0, modelCount: 0, providers: {} };
    fresh.modelLibraryCount = 0;
    launcherInvoke.mockResolvedValue(passed(fresh));
    await render();
    const guide = await waitForElement(() => host.querySelector<HTMLElement>("[data-launcher-assistant-setup-guide]"));
    expect(guide.getAttribute("data-launcher-assistant-setup-step")).toBe("1");
    expect(guide.textContent).toContain(title);
    expect(guide.textContent).toContain(summary);
    expect(button(start, guide)).toBeTruthy();
    expect(host.querySelector('a[href="/launcher/assistant"]')).toBeNull();

    await act(async () => button(start, guide)!.click());
    await waitForElement(() => host.textContent?.includes(opened) ? host : null);
    expect(assistantInvoke).not.toHaveBeenCalled();
  });

  it("lets unsupported desktops configure workbench models without offering host actions", async () => {
    vi.stubGlobal("vibelutionLauncherAssistant", { invoke: assistantInvoke, hostSupported: false });
    const fresh = workspace({ llm: { providers: {} } });
    fresh.providerOptions = [];
    fresh.modelCatalog = { schemaVersion: 2, providerCount: 0, modelCount: 0, providers: {} };
    fresh.modelLibraryCount = 0;
    launcherInvoke.mockResolvedValue(passed(fresh));
    await render();
    const start = await waitForElement(() => button("开始配置服务"));
    expect(host.textContent).toContain("个人助理仅支持 Windows");
    expect(host.querySelector("[data-launcher-assistant-setup-guide]")).toBeNull();
    expect(host.textContent).not.toContain("重新启动个人助理");
    await act(async () => start.click());
    expect(button("开始配置服务")).toBeFalsy();
    expect(assistantInvoke).not.toHaveBeenCalled();
  });

  it("walks from an edited service through explicit restart and verified binding back to chat", async () => {
    let saved = workspace();
    let bound = "relay/first";
    let applies = 0;
    launcherInvoke.mockImplementation(async ({ init }) => {
      const { action, body } = init.body;
      if (action === "workspace") return passed(saved);
      if (action === "apply") {
        applies += 1;
        saved = workspace(body.publicConfig, `saved-walkthrough-${applies}`);
        return passed(saved);
      }
      throw new Error(`Unexpected operation ${String(action)}`);
    });
    assistantInvoke.mockImplementation(async (request: Record<string, unknown>) => {
      if (request.operation === "restartHost") return { restarted: true, state: "ready" };
      if (request.operation === "setModel") {
        bound = String(request.modelId);
        return { modelId: bound };
      }
      if (request.operation === "status") {
        return {
          assistant: { agentId: "pa", directSessionId: "sid", displayName: "助理" },
          settings: { ok: true, displayName: "助理", modelId: bound,
            preferences: { characterId: "xiaoluo", showStatus: true, showTitles: true, showCompletion: true, idleMessage: "" },
            modelChoices: ["first", "second"].map(name => ({
              modelId: `relay/${name}`, label: name, providerLabel: "Relay", providerEnabled: true,
              isDefault: name === "second", providerHealthy: true, missingApiKey: false, availability: "pinned",
            })) },
        };
      }
      throw new Error(`Unexpected launcher assistant operation ${String(request.operation)}`);
    });
    const router = await render();
    const guideStep = () => host.querySelector<HTMLElement>("[data-launcher-assistant-setup-guide]")
      ?.getAttribute("data-launcher-assistant-setup-step");
    await waitForElement(() => guideStep() === "4" ? host : null);
    expect(host.textContent).toContain("查看并绑定对话模型");

    const input = await openModel();
    await changeLabel(input, "Updated walkthrough model");
    await waitForElement(() => guideStep() === "2" ? host : null);
    expect(host.textContent).toContain("重启后新配置才生效");
    expect(host.textContent).toContain("不会自动重启个人助理");

    await act(async () => button("保存")!.click());
    await waitForElement(() => guideStep() === "3" ? host : null);
    expect(applies).toBe(1);
    expect(assistantInvoke.mock.calls.filter(([call]) => call.operation === "restartHost")).toHaveLength(0);
    expect(host.textContent).toContain("重启会中断助理正在处理的对话");

    const restart = host.querySelector<HTMLButtonElement>('[data-launcher-assistant-setup-detail="3"] button');
    expect(restart?.textContent).toContain(CONFIG_COPY.zh.restartAssistant);
    await act(async () => restart!.click());
    const restartDialog = await waitForElement(() => document.querySelector<HTMLElement>('[role="dialog"]'));
    expect(restartDialog.textContent).toContain(CONFIG_COPY.zh.restartAssistantConfirmTitle);
    expect(assistantInvoke.mock.calls.filter(([call]) => call.operation === "restartHost")).toHaveLength(0);
    await act(async () => button(CONFIG_COPY.zh.cancel, restartDialog)!.click());
    await waitUntil(() => !document.querySelector('[role="dialog"]'));
    expect(guideStep()).toBe("3");
    const restartAgain = host.querySelector<HTMLButtonElement>('[data-launcher-assistant-setup-detail="3"] button');
    await act(async () => restartAgain!.click());
    const confirmedDialog = await waitForElement(() => document.querySelector<HTMLElement>('[role="dialog"]'));
    await act(async () => button(CONFIG_COPY.zh.restartAssistantConfirmAction, confirmedDialog)!.click());
    await waitForElement(() => guideStep() === "4" ? host : null);
    expect(assistantInvoke.mock.calls.filter(([call]) => call.operation === "restartHost")).toHaveLength(1);
    expect(assistantInvoke).toHaveBeenCalledWith({ operation: "restartHost", reason: "user_request" });
    expect(assistantInvoke).not.toHaveBeenCalledWith({ operation: "restartHost", reason: "config_apply" });

    await act(async () => button("查看助理模型")!.click());
    await waitForElement(() => host.querySelector('a[href="/launcher/assistant"]') ? host : null);
    expect(guideStep()).toBe("0");
    expect(host.textContent).toContain("个人助理已就绪");

    const trigger = await waitForElement(() => host.querySelector<HTMLButtonElement>("[data-launcher-assistant-model-control] button"));
    await act(async () => trigger.click());
    const second = await waitForElement(() => [...document.querySelectorAll<HTMLButtonElement>('[role="option"]')]
      .find(node => node.textContent?.includes("second")));
    await act(async () => second.click());
    await waitForElement(() => host.textContent?.includes("已核实切换") ? host : null);
    expect(host.textContent).toContain("当前绑定 relay/second");
    expect(assistantInvoke.mock.calls.map(([call]) => call.operation)).toEqual([
      "restartHost", "status", "setModel", "status",
    ]);

    const returnLink = host.querySelector<HTMLAnchorElement>('a[href="/launcher/assistant"]');
    expect(returnLink?.textContent).toContain("返回对话");
    await act(async () => returnLink!.dispatchEvent(new MouseEvent("click", {
      bubbles: true, cancelable: true, button: 0,
    })));
    await waitForElement(() => host.textContent?.includes("Launcher conversation") ? host : null);
    expect(router.state.location.pathname).toBe("/launcher/assistant");
  });

  it("asks again when a task starts while confirming and allows a fresh check after a failure", async () => {
    launcherInvoke.mockResolvedValue(passed(workspace()));
    await render();
    const copy = CONFIG_COPY.zh;
    const trigger = await waitForElement(() => button(copy.restartAssistant));
    launcherInvoke.mockResolvedValueOnce(passed({ activeWorkScopes: { assistant: 0 } }))
      .mockResolvedValueOnce(passed({ activeWorkScopes: { assistant: 2 } }))
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce(passed({ activeWorkScopes: { assistant: 0 } }));
    await act(async () => trigger.click());
    const dialog = await waitForElement(() => document.querySelector<HTMLElement>('[role="dialog"]'));
    await act(async () => button(copy.restartAssistantConfirmAction, dialog)!.click());
    expect(dialog.textContent).toContain(copy.restartAssistantBusy.replace("{count}", "2"));
    expect(button(copy.restartAssistantLater, dialog)).toBeTruthy();
    expect(button(copy.restartAssistantInterrupt, dialog)).toBeTruthy();
    await act(async () => button(copy.restartAssistantCheck, dialog)!.click());
    expect(dialog.textContent).toContain(copy.restartAssistantUnknown);
    await act(async () => button(copy.restartAssistantCheck, dialog)!.click());
    expect(button(copy.restartAssistantCheck, dialog)).toBeFalsy();
    expect(button(copy.restartAssistantConfirmAction, dialog)?.disabled).toBe(false);
    await act(async () => button(copy.cancel, dialog)!.click());
    expect(assistantInvoke).not.toHaveBeenCalled();
  });

  it.each(["zh", "en"] as const)("requires explicit confirmation and sends one manual restart in %s", async (language) => {
    const localized = workspace();
    localized.language = language;
    launcherInvoke.mockResolvedValue(passed(localized));
    await render();
    const copy = CONFIG_COPY[language];
    const restartButton = await waitForElement(() => button(copy.restartAssistant));
    await act(async () => restartButton.click());
    const firstDialog = await waitForElement(() => document.querySelector<HTMLElement>('[role="dialog"]'));
    expect(firstDialog.textContent).toContain(copy.restartAssistantConfirmTitle);
    expect(firstDialog.textContent).toContain(copy.restartAssistantConfirmBody);
    expect(copy.restartAssistantConfirmBody).toContain(language === "zh" ? "其他项目会继续运行" : "other projects keep running");
    expect(assistantInvoke).not.toHaveBeenCalled();

    await act(async () => button(copy.cancel, firstDialog)!.click());
    await waitUntil(() => !document.querySelector('[role="dialog"]'));
    expect(assistantInvoke).not.toHaveBeenCalled();

    let release: (value: unknown) => void = () => undefined;
    const pending = new Promise<unknown>((resolve) => { release = resolve; });
    assistantInvoke.mockImplementationOnce(() => pending);
    await act(async () => button(copy.restartAssistant)!.click());
    const confirmDialog = await waitForElement(() => document.querySelector<HTMLElement>('[role="dialog"]'));
    const confirm = button(copy.restartAssistantConfirmAction, confirmDialog)!;
    await act(async () => { confirm.click(); confirm.click(); });
    await waitUntil(() => confirm.disabled);
    expect(confirm.textContent).toContain(copy.restartAssistantConfirmAction + "…");
    expect(assistantInvoke).toHaveBeenCalledTimes(1);
    expect(assistantInvoke).toHaveBeenCalledWith({ operation: "restartHost", reason: "user_request" });
    await act(async () => release({ restarted: true, state: "ready" }));
    await waitForElement(() => host.textContent?.includes(copy.restartAssistantDone) ? host : null);
    await waitUntil(() => !document.querySelector('[role="dialog"]'));
    expect(assistantInvoke).toHaveBeenCalledTimes(1);
  });

  it.each(["zh", "en"] as const)("protects unfinished provider setup across navigation in %s without persisting its credential", async (language) => {
    window.localStorage.clear();
    window.sessionStorage.clear();
    const copy = CONFIG_COPY[language];
    const fresh = workspace({ llm: { providers: {} } });
    fresh.language = language;
    fresh.providerOptions = [];
    fresh.providerPresetOptions = [providerTemplate];
    fresh.modelOptions = [];
    fresh.modelLibraryCount = 0;
    fresh.modelCatalog = { schemaVersion: 2, providerCount: 0, modelCount: 0, providers: {} };
    launcherInvoke.mockResolvedValue(passed(fresh));
    const router = await render();
    const startLabel = language === "zh" ? "开始配置服务" : "Start service setup";
    const guide = await waitForElement(() => host.querySelector<HTMLElement>("[data-launcher-assistant-setup-guide]"));
    await act(async () => button(startLabel, guide)!.click());
    await chooseProvider(providerTemplate.label);
    await waitUntil(() => inputBySuffix("label")?.value === providerTemplate.label);

    const displayName = language === "zh" ? "待保存中继" : "Draft relay";
    const baseUrl = "https://relay.leave-guard.test/v1";
    const modelId = "draft-model-" + language;
    const secret = "sk-leave-guard-" + language + "-secret";
    await setInputValue("label", displayName);
    await setInputValue("endpoint", baseUrl);
    await setInputValue("credential", secret);
    await setInputValue("model", modelId);
    expect(inputBySuffix("label")?.value).toBe(displayName);
    expect(inputBySuffix("endpoint")?.value).toBe(baseUrl);
    expect(inputBySuffix("credential")?.value).toBe(secret);
    expect(inputBySuffix("model")?.value).toBe(modelId);

    await act(async () => { await router.navigate("/launcher/assistant"); });
    const firstDialog = await waitForElement(() => document.querySelector<HTMLElement>('[role="dialog"]'));
    expect(firstDialog.textContent).toContain(copy.providerSetupLeaveTitle);
    expect(firstDialog.textContent).toContain(copy.providerSetupLeaveBody);
    expect(router.state.location.pathname).toBe(path);
    expect(inputBySuffix("model")?.value).toBe(modelId);

    await act(async () => button(copy.providerSetupStay, firstDialog)!.click());
    await waitUntil(() => !document.querySelector('[role="dialog"]'));
    expect(router.state.location.pathname).toBe(path);
    expect(inputBySuffix("label")?.value).toBe(displayName);
    expect(inputBySuffix("endpoint")?.value).toBe(baseUrl);
    expect(inputBySuffix("credential")?.value).toBe(secret);
    expect(inputBySuffix("model")?.value).toBe(modelId);
    await setInputValue("model", modelId + "-continued");
    expect(inputBySuffix("model")?.value).toBe(modelId + "-continued");

    await act(async () => { await router.navigate("/launcher/assistant"); });
    const secondDialog = await waitForElement(() => document.querySelector<HTMLElement>('[role="dialog"]'));
    await act(async () => button(copy.providerSetupDiscardAndLeave, secondDialog)!.click());
    await waitForElement(() => host.textContent?.includes("Launcher conversation") ? host : null);
    expect(router.state.location.pathname).toBe("/launcher/assistant");
    expect(storageContents()).not.toContain(secret);
    expect(JSON.stringify(launcherInvoke.mock.calls)).not.toContain(secret);

    await act(async () => { await router.navigate(path); });
    const startAgain = await waitForElement(() => button(startLabel, host));
    await act(async () => startAgain.click());
    await waitForElement(() => inputBySuffix("label"));
    expect(inputBySuffix("label")?.value).toBe("");
    expect(inputBySuffix("endpoint")?.value).toBe("");
    expect(inputBySuffix("credential")?.value).toBe("");
    expect(inputBySuffix("model")?.value).toBe("");
  });

  it("protects an existing service's temporary address and protocol edits across navigation, settings changes, re-entry, and service switches", async () => {
    const copy = CONFIG_COPY.zh;
    launcherInvoke.mockResolvedValue(passed(twoServiceWorkspace()));
    const router = await render();
    await waitForElement(() => providerButton("Existing Relay"));
    const connectionTab = [...host.querySelectorAll<HTMLButtonElement>('[role="tab"]')]
      .find((item) => item.textContent?.trim() === "连接")!;
    await act(async () => connectionTab.click());
    if (!activeProviderText().includes("Existing Relay")) {
      await act(async () => providerButton("Existing Relay")!.click());
    }

    await act(async () => (await waitForElement(() => button(copy.editRouteAction))).click());
    const baseUrl = await waitForElement(routeBaseUrlInput);
    expect(baseUrl.value).toBe("https://relay.original.test/v1");
    await setControlValue(baseUrl, "https://relay.edited.test/v1");
    await waitUntil(() => host.textContent?.includes(copy.unsavedChanges) === true);

    // Clicking edit again must keep the current input instead of resetting it from config.
    await act(async () => button(copy.editRouteAction)!.click());
    expect(routeBaseUrlInput()?.value).toBe("https://relay.edited.test/v1");
    expect(document.querySelector('[role="dialog"]')).toBeNull();

    await act(async () => { await router.navigate("/launcher/assistant"); });
    const leaveDialog = await waitForElement(() => document.querySelector<HTMLElement>('[role="dialog"]'));
    expect(leaveDialog.textContent).toContain(copy.providerSetupLeaveTitle);
    expect(leaveDialog.textContent).toContain(copy.providerSetupLeaveBody);
    expect(router.state.location.pathname).toBe(path);
    expect(routeBaseUrlInput()?.value).toBe("https://relay.edited.test/v1");
    await act(async () => button(copy.providerSetupStay, leaveDialog)!.click());
    await waitUntil(() => !document.querySelector('[role="dialog"]'));
    expect(routeBaseUrlInput()?.value).toBe("https://relay.edited.test/v1");

    const originalSearch = router.state.location.search;
    await act(async () => { await router.navigate(`${path}?section=models-profiles&page=model-connection`); });
    const settingsDialog = await waitForElement(() => document.querySelector<HTMLElement>('[role="dialog"]'));
    expect(settingsDialog.textContent).toContain(copy.providerSetupLeaveTitle);
    expect(router.state.location.search).toBe(originalSearch);
    expect(routeBaseUrlInput()?.value).toBe("https://relay.edited.test/v1");
    await act(async () => button(copy.providerSetupStay, settingsDialog)!.click());
    await waitUntil(() => !document.querySelector('[role="dialog"]'));

    await act(async () => providerButton("Backup Relay")!.click());
    const switchDialog = await waitForElement(() => document.querySelector<HTMLElement>('[role="dialog"]'));
    expect(switchDialog.textContent).toContain(copy.providerSetupLeaveTitle);
    await act(async () => button(copy.providerSetupStay, switchDialog)!.click());
    await waitUntil(() => !document.querySelector('[role="dialog"]'));
    expect(activeProviderText()).toContain("Existing Relay");
    expect(routeBaseUrlInput()?.value).toBe("https://relay.edited.test/v1");

    await act(async () => providerButton("Backup Relay")!.click());
    const discardSwitch = await waitForElement(() => document.querySelector<HTMLElement>('[role="dialog"]'));
    await act(async () => button(copy.providerSetupDiscardAndLeave, discardSwitch)!.click());
    await waitUntil(() => !routeBaseUrlInput() && activeProviderText().includes("Backup Relay"));

    await act(async () => providerButton("Existing Relay")!.click());
    await waitUntil(() => activeProviderText().includes("Existing Relay"));
    await act(async () => button(copy.editRouteAction)!.click());
    const restored = await waitForElement(routeBaseUrlInput);
    expect(restored.value).toBe("https://relay.original.test/v1");

    const routeSurface = restored.closest("section") ?? host;
    const protocolTrigger = await waitForElement(() => routeSurface.querySelector<HTMLElement>("[data-vui-select-trigger]"));
    await act(async () => protocolTrigger.click());
    const protocolOption = await waitForElement(() => [...document.querySelectorAll<HTMLElement>('[role="option"]')]
      .find((item) => item.textContent?.includes(copy.quickSetupChatCompletionsLabel)));
    await act(async () => protocolOption.click());
    await waitUntil(() => host.textContent?.includes(copy.unsavedChanges) === true);
    await act(async () => button(copy.cancel, routeSurface)!.click());
    await waitUntil(() => !routeBaseUrlInput() && !host.textContent?.includes(copy.unsavedChanges));
    await act(async () => button(copy.editRouteAction)!.click());
    const restoredAgain = await waitForElement(routeBaseUrlInput);
    const restoredSurface = restoredAgain.closest("section") ?? host;
    expect(restoredAgain.value).toBe("https://relay.original.test/v1");
    expect(restoredSurface.querySelector("[data-vui-select-trigger]")?.textContent).toContain(copy.resolvedRouteResponses);
  });

  it("keeps existing-service credential and context-window drafts in memory until explicit discard", async () => {
    const copy = CONFIG_COPY.zh;
    const secret = "sk-existing-service-memory-only";
    launcherInvoke.mockResolvedValue(passed(twoServiceWorkspace()));
    const router = await render();
    await waitForElement(() => providerButton("Existing Relay"));
    const connectionTab = [...host.querySelectorAll<HTMLButtonElement>('[role="tab"]')]
      .find((item) => item.textContent?.trim() === "连接")!;
    await act(async () => connectionTab.click());
    if (!activeProviderText().includes("Existing Relay")) {
      await act(async () => providerButton("Existing Relay")!.click());
    }

    await act(async () => (await waitForElement(() => button(copy.updateApiKey))).click());
    const secretInput = await waitForElement(() => host.querySelector<HTMLInputElement>('input[type="password"]'));
    await setControlValue(secretInput, secret);
    await waitUntil(() => host.textContent?.includes(copy.unsavedChanges) === true);
    expect(storageContents()).not.toContain(secret);
    expect(JSON.stringify(launcherInvoke.mock.calls)).not.toContain(secret);

    await act(async () => button(copy.updateApiKey)!.click());
    expect(host.querySelector<HTMLInputElement>('input[type="password"]')?.value).toBe(secret);

    await act(async () => providerButton("Backup Relay")!.click());
    const credentialSwitch = await waitForElement(() => document.querySelector<HTMLElement>('[role="dialog"]'));
    expect(credentialSwitch.textContent).toContain(copy.providerSetupLeaveTitle);
    await act(async () => button(copy.providerSetupStay, credentialSwitch)!.click());
    await waitUntil(() => !document.querySelector('[role="dialog"]'));
    expect(host.querySelector<HTMLInputElement>('input[type="password"]')?.value).toBe(secret);

    await act(async () => button(copy.cancel)!.click());
    await waitUntil(() => !host.querySelector('input[type="password"]') && !host.textContent?.includes(copy.unsavedChanges));
    await act(async () => button(copy.updateApiKey)!.click());
    const cleared = await waitForElement(() => host.querySelector<HTMLInputElement>('input[type="password"]'));
    expect(cleared.value).toBe("");

    await setControlValue(cleared, secret);
    await act(async () => { await router.navigate("/launcher/assistant"); });
    const credentialLeave = await waitForElement(() => document.querySelector<HTMLElement>('[role="dialog"]'));
    await act(async () => button(copy.providerSetupDiscardAndLeave, credentialLeave)!.click());
    await waitForElement(() => host.textContent?.includes("Launcher conversation") ? host : null);
    expect(storageContents()).not.toContain(secret);
    expect(JSON.stringify(launcherInvoke.mock.calls)).not.toContain(secret);

    await act(async () => { await router.navigate(path); });
    await act(async () => new Promise((resolve) => setTimeout(resolve, 0)));
    await waitForElement(() => providerButton("Existing Relay"));
    if (!activeProviderText().includes("Existing Relay")) {
      await act(async () => providerButton("Existing Relay")!.click());
    }
    await act(async () => (await waitForElement(() => button(copy.updateApiKey))).click());
    const reopenedSecret = await waitForElement(() => host.querySelector<HTMLInputElement>('input[type="password"]'));
    expect(reopenedSecret.value).toBe("");
    await act(async () => button(copy.cancel)!.click());
    await waitUntil(() => !host.querySelector('input[type="password"]'));

    const contextSummary = await waitForElement(() => [...host.querySelectorAll<HTMLElement>("summary")]
      .find((item) => item.textContent?.includes(copy.adjustContextDetails)));
    await act(async () => contextSummary.click());
    const contextInput = await waitForElement(() => host.querySelector<HTMLInputElement>('input[type="number"]'));
    expect(contextInput.value).toBe("16000");
    await setControlValue(contextInput, "32000");
    await waitUntil(() => host.textContent?.includes(copy.unsavedChanges) === true);

    await act(async () => providerButton("Backup Relay")!.click());
    const contextDialog = await waitForElement(() => document.querySelector<HTMLElement>('[role="dialog"]'));
    await act(async () => button(copy.providerSetupStay, contextDialog)!.click());
    await waitUntil(() => !document.querySelector('[role="dialog"]'));
    expect(host.querySelector<HTMLInputElement>('input[type="number"]')?.value).toBe("32000");

    await act(async () => { await router.navigate("/launcher/assistant"); });
    const contextLeave = await waitForElement(() => document.querySelector<HTMLElement>('[role="dialog"]'));
    await act(async () => button(copy.providerSetupDiscardAndLeave, contextLeave)!.click());
    await waitForElement(() => host.textContent?.includes("Launcher conversation") ? host : null);
    await act(async () => { await router.navigate(path); });
    await act(async () => new Promise((resolve) => setTimeout(resolve, 0)));
    await waitForElement(() => providerButton("Existing Relay"));
    if (!activeProviderText().includes("Existing Relay")) {
      await act(async () => providerButton("Existing Relay")!.click());
    }
    await waitForElement(() => button(copy.updateApiKey));
    const restoredSummary = await waitForElement(() => [...host.querySelectorAll<HTMLElement>("summary")]
      .find((item) => item.textContent?.includes(copy.adjustContextDetails)));
    await act(async () => restoredSummary.click());
    const restoredContext = await waitForElement(() => host.querySelector<HTMLInputElement>('input[type="number"]'));
    expect(restoredContext.value).toBe("16000");
    expect(host.textContent).not.toContain(copy.unsavedChanges);
  });

});
