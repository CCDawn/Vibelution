// @vitest-environment happy-dom
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import { LauncherAssistantRoute } from "./LauncherAssistantRoute";

vi.mock("./DesktopPetCharacter", () => ({ DesktopPetCharacter: () => createElement("div", { "data-testid": "pet-character" }) }));
vi.mock("../../components/conversation/LazyConversationView", () => ({
  LazyConversationView: () => createElement("div", { "data-testid": "native-conversation" }),
}));

const launcherCss = readFileSync(resolve(import.meta.dirname, "../../design/route-css/desktop-pet.tailwind.css"), "utf8");

let root: Root | undefined;
let container: HTMLDivElement;
let presentation: HTMLStyleElement | undefined;
afterEach(async () => {
  await act(async () => root?.unmount()); root = undefined;
  container?.remove(); presentation?.remove(); presentation = undefined;
  vi.unstubAllGlobals(); vi.clearAllMocks();
});
async function settle() { await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)); }); }

async function renderCollapsedFloat() {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.stubGlobal("fetch", vi.fn(() => { throw new Error("HTTP is forbidden in this window"); }));
  const invoke = vi.fn(async (request: Record<string, unknown>) => {
    switch (request.operation) {
      case "status": return { assistant: { agentId: "a", directSessionId: "s", displayName: "助理" } };
      case "openLauncherModelConnection": case "openLauncher": case "openLauncherConversation": case "openLauncherProjects": return { opened: true };
      case "config": return { language: "zh" };
      case "detail": return { id: "s", agentId: "a", status: "ready", messages: [] };
      case "approvals": return [];
      case "dispatches": return { dispatches: [] };
      case "operatorAsset": return { schemaVersion: 1, kind: request.kind, image: null, readability: "standard" };
      default: throw new Error("unexpected_operation");
    }
  });
  vi.stubGlobal("vibelutionLauncherAssistant", { invoke });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 30_000 } } });
  container = document.createElement("div"); document.body.append(container); root = createRoot(container);
  // No `embedded`: the floating window boots collapsed into the pet stage.
  await act(async () => root!.render(createElement(QueryClientProvider, { client }, createElement(LauncherAssistantRoute))));
  await settle(); await settle();
  return invoke;
}

it("opens from the character without duplicate chat or idle controls", async () => {
  const invoke = await renderCollapsedFloat();
  expect(document.title).toBe("Vibelution 个人助理");
  const stage = container.querySelector<HTMLElement>(".desktop-pet-stage")!;
  expect(stage.querySelector(".desktop-assistant-chat-cue")).toBeNull();
  expect(stage.querySelector('[role="status"]')?.getAttribute("data-notice")).toBe("false");
  presentation = document.createElement("style");
  presentation.textContent = launcherCss.replace(/^@(import|source)\s[^\n]+/gm, "");
  document.head.append(presentation);
  expect(getComputedStyle(stage.querySelector(".desktop-pet-close")!).opacity).toBe("0");
  await act(async () => stage.querySelector<HTMLButtonElement>(".desktop-pet-character-button")!.click());
  expect(invoke.mock.calls.filter(([request]) => request.operation === "openLauncherConversation")).toHaveLength(1);
  expect(invoke.mock.calls.filter(([request]) => request.operation === "openLauncher")).toHaveLength(0);
  const menu = container.querySelector<HTMLElement>(".desktop-pet-menu");
  expect(menu?.textContent).toContain("打开对话");
  expect(menu?.textContent).toContain("项目管理");
  expect(menu?.textContent).toContain("模型连接");
  expect(menu?.textContent).not.toContain("Launcher");
  const model = [...container.querySelectorAll<HTMLButtonElement>(".desktop-pet-menu button")].find(node => node.textContent === "模型连接");
  expect(model).toBeTruthy();
  await act(async () => model!.click());
  expect(invoke).toHaveBeenCalledWith({ operation: "openLauncherModelConnection" });
});

it("keeps the float interactive and deduplicates clicks while the launcher is slow", async () => {
  const invoke = await renderCollapsedFloat();
  const button = container.querySelector<HTMLButtonElement>(".desktop-pet-character-button")!;
  const status = container.querySelector(".desktop-pet-status")!;
  vi.useFakeTimers();
  try {
    let finish!: (result: { opened: boolean }) => void;
    invoke.mockImplementationOnce(() => new Promise<{ opened: boolean }>(resolve => { finish = resolve; }));
    await act(async () => button.click());
    expect(button.disabled).toBe(false);
    expect(button.getAttribute("aria-busy")).toBe("true");
    expect(status.textContent).toContain("正在打开");
    await act(async () => button.click());
    expect(invoke.mock.calls.filter(([request]) => request.operation === "openLauncherConversation")).toHaveLength(1);
    await act(async () => button.dispatchEvent(new MouseEvent("contextmenu", { bubbles: true })));
    expect(button.getAttribute("aria-expanded")).toBe("true");
    await act(async () => vi.advanceTimersByTimeAsync(12_000));
    expect(status.textContent).toContain("重试");
    expect(button.getAttribute("aria-busy")).not.toBe("true");
    await act(async () => button.click());
    expect(invoke.mock.calls.filter(([request]) => request.operation === "openLauncherConversation")).toHaveLength(2);
    await act(async () => finish({ opened: false }));
    expect(status.textContent).not.toContain("重试");
  } finally {
    vi.useRealTimers();
  }
});
