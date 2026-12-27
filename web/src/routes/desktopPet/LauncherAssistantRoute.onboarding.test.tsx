// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ConversationViewProps } from "../../components/conversation/conversationViewTypes";
import { LauncherAssistantRoute } from "./LauncherAssistantRoute";

vi.mock("./DesktopPetCharacter", () => ({ DesktopPetCharacter: () => createElement("div", { "data-testid": "pet-character" }) }));
let conversation: ConversationViewProps | undefined;
vi.mock("../../components/conversation/LazyConversationView", () => ({
  LazyConversationView: (props: ConversationViewProps) => {
    conversation = props;
    return createElement("div", { "data-testid": "native-conversation" },
      props.composerPrecedingContent, props.composerModelControl);
  },
}));

const PREFERENCES = { characterId: "dafeiyu", showStatus: true, showTitles: true, showCompletion: true, idleMessage: "在的，随时吩咐。" };
const READY_CHOICE = {
  modelId: "relay/ready", label: "可用模型", providerLabel: "Relay", isDefault: true,
  providerEnabled: true, providerHealthy: true, missingApiKey: false, availability: "pinned",
};

function status(settings: Record<string, unknown> = {}) {
  return {
    assistant: { agentId: "a", directSessionId: "s", displayName: "助理" },
    settings: { ok: true, displayName: "助理", preferences: PREFERENCES, ...settings },
  };
}

let root: Root | undefined;
let container: HTMLDivElement;
let client: QueryClient | undefined;

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  container?.remove();
  client?.clear();
  conversation = undefined;
  document.body.innerHTML = "";
  localStorage.clear();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

async function settle() {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)); });
}

async function renderRoute(options: {
  statusResult?: unknown;
  embedded?: boolean;
  navigationOwned?: boolean;
  onOpenModelSettings?: () => void;
} = {}) {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.stubGlobal("fetch", vi.fn(() => { throw new Error("HTTP forbidden"); }));
  const invoke = vi.fn(async (request: Record<string, unknown>) => {
    switch (request.operation) {
      case "status": return options.statusResult ?? status();
      case "config": return { language: "zh" };
      case "detail": return { id: "s", agentId: "a", status: "ready", messages: [] };
      case "approvals": return [];
      case "dispatches": return { dispatches: [] };
      case "operatorAsset": return { schemaVersion: 1, kind: request.kind, image: null, readability: "standard" };
      case "openLauncher": case "openLauncherConversation": case "openLauncherProjects": case "openLauncherModelConnection": return { opened: true };
      case "setExpanded": return { expanded: request.expanded };
      default: throw new Error(`Unexpected operation ${String(request.operation)}`);
    }
  });
  vi.stubGlobal("vibelutionLauncherAssistant", { invoke });
  client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 30_000 } } });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root!.render(createElement(QueryClientProvider, { client },
    createElement(LauncherAssistantRoute, {
      embedded: options.embedded ?? true,
      navigationOwned: options.navigationOwned,
      onOpenModelSettings: options.onOpenModelSettings,
    }))));
  await settle();
  await settle();
  return { invoke };
}

function buttonByText(text: string, scope: ParentNode = container) {
  return [...scope.querySelectorAll<HTMLButtonElement>("button")]
    .find(node => node.textContent?.trim() === text);
}

describe("Launcher assistant onboarding entry", () => {
  it("puts a clear configure-service entry above the composer when no model is bound", async () => {
    const onOpenModelSettings = vi.fn();
    const { invoke } = await renderRoute({
      embedded: true,
      onOpenModelSettings,
      statusResult: status({ modelId: "", modelChoices: [] }),
    });
    const card = container.querySelector<HTMLElement>('[data-launcher-assistant-model-setup="unbound"]');
    expect(card).toBeTruthy();
    expect(card?.textContent).toContain("连接模型后即可对话");
    expect(card?.textContent).toContain("已输入的草稿会保留");
    expect(document.querySelector('[role="option"]')).toBeNull();

    const configure = buttonByText("模型连接", card!);
    expect(configure).toBeTruthy();
    expect([...container.querySelectorAll<HTMLButtonElement>("button")]
      .filter(node => node.textContent?.trim() === "模型连接")).toHaveLength(1);
    await act(async () => configure!.click());
    expect(onOpenModelSettings).toHaveBeenCalledOnce();
    expect(invoke).not.toHaveBeenCalledWith({ operation: "openLauncherModelConnection" });
  });

  it("compacts the setup welcome for short windows while keeping one configure entry", async () => {
    const onOpenModelSettings = vi.fn();
    await renderRoute({
      embedded: true,
      navigationOwned: true,
      onOpenModelSettings,
      statusResult: status({ modelId: "", modelChoices: [] }),
    });
    const welcome = container.querySelector<HTMLElement>('[data-launcher-assistant-welcome="setup"]');
    expect(welcome).toBeTruthy();
    expect(welcome?.className).toContain("[@media(max-height:560px)]:!top-2");
    expect(welcome?.querySelector("h2")?.className).toContain("[@media(max-height:560px)]:!mt-0");
    const configure = [...container.querySelectorAll<HTMLButtonElement>("button")]
      .filter(node => node.textContent?.trim() === "模型连接");
    expect(configure).toHaveLength(1);
    expect(configure[0]?.closest('[data-launcher-assistant-model-setup="unbound"]')).toBeTruthy();
    expect(conversation?.composerModelControl).toBeUndefined();
    expect(container.textContent).not.toContain("在的。");
    await act(async () => configure[0]!.click());
    expect(onOpenModelSettings).toHaveBeenCalledOnce();
  });

  it("explains an unusable bound model and falls back to the native model-connection bridge", async () => {
    const { invoke } = await renderRoute({
      embedded: true,
      statusResult: status({
        modelId: "relay/unavailable",
        modelChoices: [{ ...READY_CHOICE, modelId: "relay/unavailable", label: "缺少密钥", missingApiKey: true, availability: "unavailable" }],
      }),
    });
    const card = container.querySelector<HTMLElement>('[data-launcher-assistant-model-setup="no-usable-model"]');
    expect(card).toBeTruthy();
    expect(card?.textContent).toContain("当前对话模型不可用");
    await act(async () => buttonByText("模型连接", card!)!.click());
    expect(invoke).toHaveBeenCalledWith({ operation: "openLauncherModelConnection" });
  });

  it("offers one usable selector instead of another setup trip when a provider is ready", async () => {
    await renderRoute({ embedded: true, statusResult: status({ modelId: "", modelChoices: [READY_CHOICE] }) });
    expect(container.querySelectorAll("[data-launcher-assistant-model-control]")).toHaveLength(1);
    expect(container.textContent).toContain("选择模型后即可对话");
    expect(buttonByText("模型连接")).toBeUndefined();
    expect(container.textContent).not.toContain("在的，随时吩咐。");
  });

  it("keeps the conversation clear of setup warnings when a usable model is bound", async () => {
    await renderRoute({ embedded: true, statusResult: status({ modelId: "relay/ready", modelChoices: [READY_CHOICE] }) });
    expect(container.querySelector("[data-launcher-assistant-model-setup]")).toBeNull();
    expect(conversation?.composerModelControl).toBeTruthy();
  });
});

describe("Launcher assistant context menu", () => {
  it("clamps to the viewport, exposes menu semantics, supports arrow keys, and restores focus on Escape", async () => {
    await renderRoute({ embedded: false });
    const character = container.querySelector<HTMLButtonElement>(".desktop-pet-character-button")!;
    const menu = container.querySelector<HTMLElement>("#launcher-assistant-pet-menu")!;
    expect(character.getAttribute("aria-haspopup")).toBe("menu");
    expect(character.getAttribute("aria-expanded")).toBe("false");
    expect(character.getAttribute("aria-controls")).toBe("launcher-assistant-pet-menu");
    expect(menu.getAttribute("role")).toBe("menu");
    expect(menu.style.display).toBe("none");

    await act(async () => character.dispatchEvent(new MouseEvent("contextmenu", {
      bubbles: true, cancelable: true, clientX: 100_000, clientY: 100_000,
    })));
    await settle();
    expect(menu.style.display).toBe("flex");
    expect(menu.getAttribute("data-open")).toBe("true");
    expect(character.getAttribute("aria-expanded")).toBe("true");
    const left = Number.parseFloat(menu.style.left);
    const top = Number.parseFloat(menu.style.top);
    expect(left).toBeGreaterThanOrEqual(8);
    expect(top).toBeGreaterThanOrEqual(8);
    expect(left + 188).toBeLessThanOrEqual(window.innerWidth - 8 + 1);
    expect(top + 220).toBeLessThanOrEqual(window.innerHeight - 8 + 1);

    const items = [...menu.querySelectorAll<HTMLButtonElement>('button[role="menuitem"]')];
    expect(items.length).toBeGreaterThanOrEqual(4);
    expect(menu.textContent).toContain("打开对话");
    expect(menu.textContent).toContain("项目管理");
    expect(menu.textContent).toContain("模型连接");
    expect(menu.textContent).not.toContain("Launcher");
    expect(document.activeElement).toBe(items[0]);
    await act(async () => document.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true })));
    expect(document.activeElement).toBe(items[1]);
    await act(async () => document.dispatchEvent(new KeyboardEvent("keydown", { key: "End", bubbles: true })));
    expect(document.activeElement).toBe(items[items.length - 1]);
    await act(async () => document.dispatchEvent(new KeyboardEvent("keydown", { key: "Home", bubbles: true })));
    expect(document.activeElement).toBe(items[0]);

    await act(async () => document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
    expect(menu.style.display).toBe("none");
    expect(character.getAttribute("aria-expanded")).toBe("false");
    expect(document.activeElement).toBe(character);
  });

  it("closes when a pointer goes outside or the viewport reflows", async () => {
    await renderRoute({ embedded: false });
    const character = container.querySelector<HTMLButtonElement>(".desktop-pet-character-button")!;
    const menu = container.querySelector<HTMLElement>("#launcher-assistant-pet-menu")!;
    const open = async () => {
      await act(async () => character.dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: 40, clientY: 40 })));
      expect(menu.style.display).toBe("flex");
    };
    await open();
    await act(async () => document.body.dispatchEvent(new Event("pointerdown", { bubbles: true })));
    expect(menu.style.display).toBe("none");
    await open();
    await act(async () => window.dispatchEvent(new Event("resize")));
    expect(menu.style.display).toBe("none");
  });
});
