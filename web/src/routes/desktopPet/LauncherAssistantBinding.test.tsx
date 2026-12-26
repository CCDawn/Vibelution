// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { LauncherAssistantModelChoice } from "../../api/launcherAssistant";
import { LauncherAssistantBinding } from "./LauncherAssistantBinding";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const ASSISTANT = { agentId: "pa", directSessionId: "sid", displayName: "助理" };
const CHOICES: LauncherAssistantModelChoice[] = [
  { modelId: "relay/first", label: "第一模型", providerLabel: "Relay", isDefault: true,
    providerEnabled: true, providerHealthy: true, missingApiKey: false, availability: "pinned" },
  { modelId: "relay/second", label: "第二模型", providerLabel: "Relay", isDefault: false,
    providerEnabled: true, providerHealthy: true, missingApiKey: false, availability: "pinned" },
];

function status(modelId: string) {
  return {
    assistant: ASSISTANT,
    settings: {
      ok: true, displayName: "助理", modelId, modelChoices: CHOICES,
      preferences: { characterId: "dafeiyu", showStatus: true, showTitles: true, showCompletion: true, idleMessage: "" },
    },
  };
}

let host: HTMLDivElement;
let root: Root;
let client: QueryClient;
let invoke: ReturnType<typeof vi.fn>;

beforeEach(() => {
  localStorage.clear();
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  invoke = vi.fn();
  vi.stubGlobal("vibelutionLauncherAssistant", { invoke });
});

afterEach(async () => {
  await act(async () => root.unmount());
  client.clear();
  host.remove();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

async function settle(ms = 20) {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, ms)); });
}

function button(label: string) {
  return [...host.querySelectorAll<HTMLButtonElement>("button")]
    .find(node => node.textContent?.trim() === label);
}

async function renderBinding(input: {
  onBound?: ReturnType<typeof vi.fn>;
  onVerified?: ReturnType<typeof vi.fn>;
  disabled?: boolean;
} = {}) {
  await act(async () => root.render(createElement(QueryClientProvider, { client },
    createElement(LauncherAssistantBinding, {
      lang: "zh", disabled: input.disabled ?? false,
      onBound: input.onBound, onVerified: input.onVerified,
    }))));
  await settle();
}

async function chooseModel(label: string) {
  const trigger = host.querySelector<HTMLButtonElement>("[data-launcher-assistant-model-control] button");
  expect(trigger).toBeTruthy();
  await act(async () => trigger!.click());
  const option = [...document.querySelectorAll<HTMLElement>('[role="option"]')]
    .find(node => node.textContent?.includes(label));
  expect(option).toBeTruthy();
  await act(async () => option!.click());
  await settle();
  await settle();
}

describe("Launcher assistant binding", () => {
  it("verifies the live binding on open and reports it again after a restart refresh", async () => {
    invoke.mockImplementation(async (request: Record<string, unknown>) => {
      if (request.operation === "status") return status("relay/first");
      throw new Error(`Unexpected operation ${String(request.operation)}`);
    });
    const onBound = vi.fn();
    const onVerified = vi.fn();
    await renderBinding({ onBound, onVerified });
    expect(invoke).not.toHaveBeenCalled();

    await act(async () => button("查看助理模型")!.click());
    await settle();
    expect(invoke).toHaveBeenCalledExactlyOnceWith({ operation: "status" });
    expect(onVerified).toHaveBeenCalledExactlyOnceWith("relay/first");
    expect(onBound).not.toHaveBeenCalled();
    expect(host.textContent).toContain("当前绑定 relay/first");

    await settle(8);
    await act(async () => button("刷新助理模型")!.click());
    await settle();
    expect(onVerified.mock.calls.map(([modelId]) => modelId)).toEqual(["relay/first", "relay/first"]);
  });

  it("reports a new binding only after the setModel receipt and matching identity readback both confirm it", async () => {
    let bound = "relay/first";
    let deferReadback = false;
    let resolveReadback: (() => void) | undefined;
    invoke.mockImplementation(async (request: Record<string, unknown>) => {
      if (request.operation === "status") {
        if (deferReadback) {
          await new Promise<void>(resolve => { resolveReadback = resolve; });
          deferReadback = false;
        }
        return status(bound);
      }
      if (request.operation === "setModel") {
        bound = String(request.modelId);
        deferReadback = true;
        return { modelId: bound };
      }
      throw new Error(`Unexpected operation ${String(request.operation)}`);
    });
    const onBound = vi.fn();
    const onVerified = vi.fn();
    await renderBinding({ onBound, onVerified });
    await act(async () => button("查看助理模型")!.click());
    await settle();
    expect(onVerified).toHaveBeenCalledExactlyOnceWith("relay/first");

    await chooseModel("第二模型");
    expect(invoke).toHaveBeenCalledWith({ operation: "setModel", modelId: "relay/second" });
    expect(onBound).not.toHaveBeenCalled();
    expect(onVerified.mock.calls.map(([modelId]) => modelId)).toEqual(["relay/first"]);

    await act(async () => { resolveReadback?.(); });
    await settle();
    expect(onBound).toHaveBeenCalledExactlyOnceWith("relay/second");
    expect(onVerified.mock.calls.map(([modelId]) => modelId)).toEqual(["relay/first", "relay/second"]);
    expect(host.textContent).toContain("已核实切换");
    expect(host.textContent).toContain("当前绑定 relay/second");
  });

  it("does not report a binding when the readback contradicts the write receipt", async () => {
    invoke.mockImplementation(async (request: Record<string, unknown>) => {
      if (request.operation === "status") return status("relay/first");
      if (request.operation === "setModel") return { modelId: request.modelId };
      throw new Error(`Unexpected operation ${String(request.operation)}`);
    });
    const onBound = vi.fn();
    await renderBinding({ onBound });
    await act(async () => button("查看助理模型")!.click());
    await settle();
    await chooseModel("第二模型");
    expect(onBound).not.toHaveBeenCalled();
    expect(host.textContent).toContain("尚未核实切换结果，请刷新助理模型。");
    expect(host.textContent).toContain("当前绑定 relay/first");
  });

  it("shows plain-language copy instead of a host error code when a switch fails", async () => {
    invoke.mockImplementation(async (request: Record<string, unknown>) => {
      if (request.operation === "status") return status("relay/first");
      if (request.operation === "setModel") {
        throw new Error("Error invoking remote method 'assistant:invoke': Error: ASSISTANT_HOST_UNAVAILABLE");
      }
      throw new Error(`Unexpected operation ${String(request.operation)}`);
    });
    await renderBinding();
    await act(async () => button("查看助理模型")!.click());
    await settle();
    await chooseModel("第二模型");
    expect(host.textContent).toContain("助理模型切换尚未确认，请刷新后核对当前模型。");
    expect(host.textContent).not.toContain("ASSISTANT_HOST_UNAVAILABLE");
    expect(host.textContent).not.toContain("Error invoking remote method");
  });
});
