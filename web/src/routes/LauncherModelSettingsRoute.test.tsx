// @vitest-environment happy-dom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { ConfigWorkspace } from "../api/types";
import LauncherModelSettingsRoute from "./LauncherModelSettingsRoute";
import { CONFIG_COPY } from "./config/configCopy";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const path = "/launcher/model-connection";
const originalConfig = {
  llm: { providers: { relay: { label: "Existing Relay", enabled: true, models: {
    "model.v1": { upstream_id: "remote-v1", label: "Original label" },
  } } } },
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

  function assertNoWorkbenchCalls() {
    expect(fetch).not.toHaveBeenCalled();
    expect(openWorkbenchConfig).not.toHaveBeenCalled();
    expect(startWorkbench).not.toHaveBeenCalled();
    expect(assistantInvoke).not.toHaveBeenCalled();
    for (const [request] of launcherInvoke.mock.calls) {
      expect(request).toMatchObject({ schemaVersion: 1, path: "settings/models", init: { method: "POST" } });
    }
  }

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
    expect(assistantInvoke).toHaveBeenCalledExactlyOnceWith({ operation: "restartHost", reason: "user_request" });
    expect(host.textContent).toContain(CONFIG_COPY.zh.restartAssistantDone);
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
});
