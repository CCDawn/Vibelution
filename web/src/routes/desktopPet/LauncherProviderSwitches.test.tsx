// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

import { VuiProvider } from "../../components/vui/VuiProvider";
import { LauncherAssistantModelControl } from "./LauncherAssistantModelControl";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let root: Root;
let host: HTMLDivElement;
let client: QueryClient;
beforeEach(() => {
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

const wait = () => new Promise(resolve => setTimeout(resolve, 20));
async function click(element: HTMLElement) {
  await act(async () => { element.click(); await wait(); });
}
function button(text: string) {
  return [...document.querySelectorAll("button")].find(item => item.textContent?.trim() === text)!;
}
function control() {
  return document.querySelector<HTMLInputElement>('[role="switch"][aria-label="本地服务"]')!;
}
const provider = { providerId: "local", label: "本地服务", modelCount: 2, enabled: false, serviceClass: "local" };
async function open(invoke: ReturnType<typeof vi.fn>, locked = false) {
  vi.stubGlobal("vibelutionLauncherAssistant", { invoke });
  await act(async () => root.render(<VuiProvider><QueryClientProvider client={client}>
    <LauncherAssistantModelControl lang="zh" modelId="m" modelDisplay="模型" choices={[]}
      pending={false} selectionDisabled={locked} onModelChange={vi.fn()} onOpenSettings={vi.fn()} />
  </QueryClientProvider></VuiProvider>));
  await click(host.querySelector("button")!);
  await click(button("管理服务"));
  await act(async () => { await wait(); });
}

it("reads back the switch and refreshes the model catalogue without changing models", async () => {
  let enabled = false;
  const invoke = vi.fn(async request => {
    if (request.operation === "providers") return { providers: [{ ...provider, enabled }] };
    enabled = request.enabled;
    return { providerId: "local", enabled };
  });
  client.setQueryData(["launcher-assistant", "status"], {});
  await open(invoke);
  expect(control().checked).toBe(false);
  await click(control());
  expect(invoke).toHaveBeenCalledWith({ operation: "setProviderEnabled", providerId: "local", enabled: true });
  expect(control().checked).toBe(true);
  expect(client.getQueryState(["launcher-assistant", "status"])?.isInvalidated).toBe(true);
  await click(button("返回模型"));
  expect(control()).toBeNull();
});

it("rejects an inconsistent reply without showing raw errors or a false success", async () => {
  const invoke = vi.fn(async request => request.operation === "providers" ? { providers: [provider] }
    : { providerId: "other", enabled: true });
  await open(invoke);
  await click(control());
  expect(control().checked).toBe(false);
  expect(document.body.textContent).toContain("服务状态未确认");
  expect(document.body.textContent).not.toContain("ASSISTANT_RESPONSE_INVALID");
});

it("allows reading while busy but blocks changes", async () => {
  const invoke = vi.fn(async () => ({ providers: [provider] }));
  await open(invoke, true);
  expect(control().disabled).toBe(true);
  await click(control());
  expect(invoke).toHaveBeenCalledTimes(1);
});
