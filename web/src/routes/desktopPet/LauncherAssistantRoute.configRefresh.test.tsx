// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeAll, describe, expect, it, vi } from "vitest";
import { fetchJson } from "../../api/client";
import { launcherConversationApi } from "../../api/launcherAssistant";
import { queryKeys } from "../../api/queryKeys";
import type { ConversationViewProps } from "../../components/conversation/conversationViewTypes";
import { useAppI18n } from "../../i18n/useAppI18n";
import { LauncherAssistantRoute } from "./LauncherAssistantRoute";

vi.mock("../../api/client", () => ({ fetchJson: vi.fn() }));
vi.mock("./DesktopPetCharacter", () => ({ DesktopPetCharacter: () => null }));
let conversation: ConversationViewProps | undefined;
// Keep the real locale hook, runtime API and QueryClient observers. The heavy
// transcript renderer is replaced by its existing config-query contract only.
vi.mock("../../components/conversation/LazyConversationView", () => ({
  LazyConversationView: (props: ConversationViewProps) => {
    conversation = props;
    const { lang } = useAppI18n({ domains: ["chat"] });
    const config = useQuery({
      queryKey: [props.runtimeApi!.cacheKey, "config"],
      queryFn: ({ signal }) => props.runtimeApi!.fetchConfigBootstrap({ signal }), staleTime: 30_000,
    });
    return createElement("output", { "data-conversation-language": lang }, config.data?.modelLabels?.model || "model");
  },
}));

let root: Root | undefined;
let container: HTMLDivElement;
let client: QueryClient;
let nativeConfig: { language: "zh" | "en"; modelLabels: Record<string, string> };
let nativeDetail: Record<string, unknown>;
let invoke: ReturnType<typeof vi.fn>;
const modelConfigKey = [launcherConversationApi.cacheKey, "config"];
const originalUrl = window.location.href;
beforeAll(() => vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true));
afterEach(async () => {
  await act(async () => root?.unmount()); root = undefined;
  client?.clear(); container?.remove(); conversation = undefined;
  window.location.href = originalUrl;
  vi.clearAllMocks(); vi.unstubAllGlobals();
});

async function settle() {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)); });
}
async function pollCycle() {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 2_100)); });
  await settle();
}
function calls(operation: string) {
  return invoke.mock.calls.filter(([request]) => request.operation === operation).length;
}
async function renderAssistant() {
  window.location.href = "vibelution-launcher://launcher/launcher/assistant";
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  nativeConfig = { language: "zh", modelLabels: { model: "旧模型名称" } };
  nativeDetail = { id: "s", agentId: "a", status: "ready", messages: [] };
  invoke = vi.fn(async request => {
    switch (request.operation) {
      case "config": return nativeConfig;
      case "status": return { assistant: { agentId: "a", directSessionId: "s", displayName: "助理" } };
      case "detail": return nativeDetail;
      case "approvals": return [];
      case "dispatches": return { dispatches: [] };
      case "setExpanded": return { expanded: request.expanded };
      case "openLauncher": return { opened: true };
      case "send": return { accepted: true, turnId: "settings-turn" };
      default: throw new Error("unexpected_operation");
    }
  });
  vi.stubGlobal("vibelutionLauncherAssistant", { invoke });
  client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 30_000 } } });
  container = document.createElement("div"); document.body.append(container); root = createRoot(container);
  await act(async () => { root!.render(createElement(QueryClientProvider, { client }, createElement(LauncherAssistantRoute, { embedded: true, navigationOwned: true }))); });
  await settle(); await settle();
}
async function sendSettingsRequest() {
  await act(async () => conversation!.onComposerChange!("切换为英语并更新模型名称"));
  await act(async () => conversation!.onSubmit!());
  await settle();
}
function finishSettingsTurn() {
  nativeConfig = { language: "en", modelLabels: { model: "New model label" } };
  nativeDetail = { id: "s", agentId: "a", status: "ready", lastTurnTerminalTurnId: "settings-turn", terminalReason: "success", messages: [] };
}

describe("Launcher config refresh through real query cycles", () => {
  it("opens the native conversation inside Launcher without floating-window actions", async () => {
    const previous = document.title;
    await renderAssistant();
    expect(document.title).toBe(previous);
    expect(calls("openLauncher")).toBe(0);
    expect(calls("setExpanded")).toBe(0);
    expect(calls("send")).toBe(0);
    expect(container.querySelector('[data-assistant-embedded="true"][data-assistant-navigation-owned="true"]')).toBeTruthy();
    expect(container.querySelector('button[aria-label="收起聊天"]')).toBeNull();
    expect(conversation).toBeDefined();
    expect(fetchJson).not.toHaveBeenCalled();
  });
  it("bootstraps the real shell locale through native config without HTTP", async () => {
    await renderAssistant();
    expect(client.getQueryData(queryKeys.configPublic())).toEqual(nativeConfig);
    expect(container.querySelector("output")?.getAttribute("data-conversation-language")).toBe("zh");
    expect(container.querySelector("output")?.textContent).toBe("旧模型名称");
    expect(calls("config")).toBe(2);
    expect(fetchJson).not.toHaveBeenCalled();
  });

  it("refreshes both active config keys once and ignores the same terminal on subsequent polls", async () => {
    await renderAssistant(); await sendSettingsRequest();
    const configReads = calls("config");
    finishSettingsTurn(); await pollCycle();
    expect(calls("config")).toBe(configReads + 2);
    expect(client.getQueryData(queryKeys.configPublic())).toEqual(nativeConfig);
    expect(client.getQueryData(modelConfigKey)).toMatchObject({ modelLabels: { model: "New model label" } });
    expect(container.querySelector("output")?.textContent).toBe("New model label");
    expect(container.querySelector("output")?.getAttribute("data-conversation-language")).toBe("en");
    const detailReads = calls("detail"); await pollCycle();
    expect(calls("detail")).toBe(detailReads); expect(calls("config")).toBe(configReads + 2);
    expect(calls("send")).toBe(1); expect(fetchJson).not.toHaveBeenCalled();
  }, 12_000);
});
