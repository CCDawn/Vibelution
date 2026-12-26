// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ConversationViewProps } from "../../components/conversation/conversationViewTypes";
import { LauncherNotificationProvider, useLauncherNotices, type LauncherNotice } from "../../app/LauncherNotifications";
import { LauncherAssistantEmbeddedRoute, LauncherAssistantRoute } from "./LauncherAssistantRoute";

vi.mock("./DesktopPetCharacter", () => ({ DesktopPetCharacter: () => createElement("div", { "data-testid": "pet-character" }) }));
// Keep the real route and transport validators; only the transcript renderer is
// replaced with its public composer contract.
let conversation: ConversationViewProps | undefined;
vi.mock("../../components/conversation/LazyConversationView", () => ({
  LazyConversationView: (props: ConversationViewProps) => {
    conversation = props;
    return createElement("div", { "data-testid": "native-conversation" });
  },
}));

const STATUS = {
  assistant: { agentId: "a", directSessionId: "s", displayName: "助理" },
  operatorAssetsVersion: 1,
  settings: { ok: true, displayName: "助理", modelId: "model-1",
    preferences: { characterId: "dafeiyu", showStatus: true, showTitles: true, showCompletion: true, idleMessage: "在的，随时吩咐。" } },
};
const DETAIL = { id: "s", agentId: "a", status: "ready", messages: [] };

let root: Root | undefined;
let container: HTMLDivElement;
let invoke: ReturnType<typeof vi.fn>;
let forbiddenFetch: ReturnType<typeof vi.fn>;
let hostedNotices: LauncherNotice[] = [];
function HostedNoticeProbe() { hostedNotices = useLauncherNotices(); return null; }
afterEach(async () => {
  await act(async () => root?.unmount()); root = undefined;
  container?.remove(); conversation = undefined; hostedNotices = [];
  vi.unstubAllGlobals(); vi.clearAllMocks(); vi.useRealTimers();
});
async function settle() {
  await act(async () => {
    if (vi.isFakeTimers()) await vi.advanceTimersByTimeAsync(20);
    else await new Promise(resolve => setTimeout(resolve, 20));
  });
}
async function renderRoute(options: {
  embedded?: boolean;
  status?: () => Promise<unknown>;
  missingBridge?: boolean;
  hosted?: boolean;
} = {}) {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  forbiddenFetch = vi.fn(() => { throw new Error("HTTP is forbidden in this window"); });
  vi.stubGlobal("fetch", forbiddenFetch);
  invoke = vi.fn(async (request: Record<string, unknown>) => {
    switch (request.operation) {
      case "status": return options.status ? options.status() : STATUS;
      case "config": return { language: "zh" };
      case "detail": return DETAIL;
      case "approvals": return [];
      case "dispatches": return { dispatches: [] };
      case "operatorAsset": return { schemaVersion: 1, kind: request.kind, image: null, readability: "standard" };
      case "openLauncher": return { opened: true };
      default: throw new Error("unexpected_operation");
    }
  });
  vi.stubGlobal("vibelutionLauncherAssistant", options.missingBridge ? undefined : { invoke });
  const client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 30_000 } } });
  container = document.createElement("div"); document.body.append(container); root = createRoot(container);
  const page = options.embedded === false
    ? createElement(LauncherAssistantRoute)
    : createElement(LauncherAssistantEmbeddedRoute);
  const content = options.hosted
    ? createElement(LauncherNotificationProvider, null, createElement(HostedNoticeProbe), page)
    : page;
  await act(async () => root!.render(createElement(QueryClientProvider, { client }, content)));
  await settle(); await settle();
}
function statusCalls() {
  return invoke.mock.calls.filter(([request]) => request.operation === "status").length;
}

describe("Launcher assistant backend wait", () => {
  it("renders the backend wait skeleton while the first status read fails", async () => {
    await renderRoute({ status: async () => { throw new Error("backend unreachable"); } });
    const waiting = container.querySelector('[data-launcher-assistant-waiting="backend"]');
    expect(waiting).toBeTruthy();
    expect(waiting?.getAttribute("data-tone")).toBe("loading");
    expect(waiting?.getAttribute("aria-busy")).toBe("true");
    expect(waiting?.textContent).toContain("正在等待工作台后端启动");
    // The transport failure is explained in user-facing language.
    expect(waiting?.textContent).toContain("无法连接工作台后端。");
    expect(waiting?.textContent).not.toContain("backend unreachable");
    // Pulse skeleton lines are the light activity indicator.
    expect(waiting?.querySelectorAll('[aria-hidden="true"] .animate-pulse').length).toBeGreaterThan(0);
    // The conversation never mounts from a failed transport.
    expect(container.querySelector('[data-testid="native-conversation"]')).toBeNull();
  });

  it("transitions to the normal assistant page once the backend answers", async () => {
    let statusFails = true;
    await renderRoute({ status: async () => { if (statusFails) throw new Error("backend unreachable"); return STATUS; } });
    expect(container.querySelector('[data-launcher-assistant-waiting="backend"]')).toBeTruthy();
    // The backend starts: a visibility flip refetches status, which now succeeds.
    statusFails = false;
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    await settle(); await settle();
    expect(container.querySelector('[data-launcher-assistant-waiting="backend"]')).toBeNull();
    expect(container.querySelector('[data-testid="native-conversation"]')).toBeTruthy();
    expect(conversation?.composerPlaceholder).toBe("和个人助理聊一聊…");
  });

  it("keeps the collapsed float's waiting status accessible without a visible pill and recovers without a refresh", async () => {
    let statusFails = true;
    await renderRoute({ embedded: false, status: async () => { if (statusFails) throw new Error("backend unreachable"); return STATUS; } });
    const petRoot = container.querySelector('[data-vui-domain-recipe="launcher-assistant"][data-expanded="false"]');
    expect(petRoot?.getAttribute("data-waiting")).toBe("backend");
    expect(petRoot?.querySelector('[role="status"]')?.getAttribute("data-notice")).toBe("false");
    expect(petRoot?.textContent).toContain("正在等待工作台后端启动");
    expect(container.querySelector('[data-testid="pet-character"]')).toBeTruthy();
    // The backend starts: the same float returns to its normal status line.
    statusFails = false;
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    await settle(); await settle();
    expect(petRoot?.getAttribute("data-waiting")).toBeNull();
    expect(petRoot?.textContent).not.toContain("正在等待工作台后端启动");
    // The recovered float shows the normal idle status line again.
    expect(petRoot?.textContent).toContain("在的，随时吩咐。");
  });

  it("auto-probes the unreachable backend with a growing backoff cadence", async () => {
    vi.useFakeTimers();
    await renderRoute({ status: async () => { throw new Error("backend unreachable"); } });
    const afterMount = statusCalls();
    // First wait window: one follow-up probe within ~2s.
    await act(async () => { await vi.advanceTimersByTimeAsync(2_100); });
    expect(statusCalls()).toBe(afterMount + 1);
    // Second probe still lands inside the first 4s wait window.
    const afterFirstRetry = statusCalls();
    await act(async () => { await vi.advanceTimersByTimeAsync(2_100); });
    expect(statusCalls()).toBe(afterFirstRetry + 1);
    // The cadence has now doubled: a further 2.1s slice stays silent.
    const afterSecondRetry = statusCalls();
    await act(async () => { await vi.advanceTimersByTimeAsync(2_100); });
    expect(statusCalls()).toBe(afterSecondRetry);
  });

  it("names the cancelled-exit stop instead of the backend wait when status refuses with CLOSING", async () => {
    await renderRoute({ status: async () => {
      throw new Error("Error invoking remote method 'assistant:invoke': Error: ASSISTANT_LIFECYCLE_CLOSING");
    } });
    const closing = container.querySelector('[data-launcher-assistant-waiting="lifecycle-closing"]');
    expect(closing).toBeTruthy();
    // Honest degradation: unavailable tone with a retry, never the cold-boot
    // loading skeleton or its "waiting for the backend" claim.
    expect(closing?.getAttribute("data-tone")).toBe("unavailable");
    expect(closing?.textContent).toContain("助理已随上一次退出停止");
    expect(closing?.textContent).not.toContain("正在等待工作台后端启动");
    expect(closing?.querySelectorAll('[aria-hidden="true"] .animate-pulse').length).toBe(0);
    const retry = closing?.querySelector("button");
    expect(retry?.textContent).toContain("重试");
    // The lifecycle refusal is explained without exposing the internal code.
    expect(closing?.textContent).toContain("上次退出仍在收尾，请稍后重试。");
    expect(closing?.textContent).not.toContain("ASSISTANT_LIFECYCLE_CLOSING");
    expect(container.querySelector('[data-testid="native-conversation"]')).toBeNull();
  });

  it("keeps the collapsed float honest for a lifecycle-closing refusal", async () => {
    await renderRoute({ embedded: false, status: async () => { throw new Error("ASSISTANT_LIFECYCLE_CLOSING"); } });
    const petRoot = container.querySelector('[data-vui-domain-recipe="launcher-assistant"][data-expanded="false"]');
    expect(petRoot?.getAttribute("data-waiting")).toBe("lifecycle-closing");
    expect(petRoot?.textContent).toContain("助理已随上一次退出停止");
    expect(petRoot?.textContent).not.toContain("正在等待工作台后端启动");
  });

  it("mounts the normal page once the resumed host answers after CLOSING", async () => {
    let closing = true;
    await renderRoute({ status: async () => { if (closing) throw new Error("ASSISTANT_LIFECYCLE_CLOSING"); return STATUS; } });
    expect(container.querySelector('[data-launcher-assistant-waiting="lifecycle-closing"]')).toBeTruthy();
    // The cancelled-exit recovery finished: the next poll is served by the
    // resumed host and the conversation mounts without a reload.
    closing = false;
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    await settle(); await settle();
    expect(container.querySelector('[data-launcher-assistant-waiting="lifecycle-closing"]')).toBeNull();
    expect(container.querySelector('[data-testid="native-conversation"]')).toBeTruthy();
  });

  it("stops the never-succeeded cold boot at 30 seconds with an honest next step and manual retry", async () => {
    vi.useFakeTimers();
    await renderRoute({ status: async () => { throw new Error("backend unreachable"); } });
    expect(container.querySelector('[data-launcher-assistant-waiting="backend"]')).toBeTruthy();
    await act(async () => { await vi.advanceTimersByTimeAsync(31_000); });
    await settle();
    const unavailable = container.querySelector('[data-launcher-assistant-waiting="backend-unavailable"]');
    expect(unavailable?.getAttribute("data-tone")).toBe("unavailable");
    expect(unavailable?.textContent).toContain("工作台后端暂未响应");
    expect(unavailable?.textContent).toContain("自动等待已结束");
    expect(unavailable?.textContent).toContain("无法连接工作台后端。");
    expect(unavailable?.textContent).not.toContain("backend unreachable");
    expect(unavailable?.querySelector("button")?.textContent).toContain("重试");
    // Once the bounded window is spent, automatic probing stops.
    const reads = statusCalls();
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    await settle();
    expect(statusCalls()).toBe(reads);
  });

  it("bounds a status read that never settles and lets manual retry replace it", async () => {
    vi.useFakeTimers();
    let resolveStale!: (value: unknown) => void;
    let reads = 0;
    await renderRoute({ status: () => {
      reads += 1;
      if (reads === 1) return new Promise(resolve => { resolveStale = resolve; });
      return Promise.resolve(STATUS);
    } });
    expect(statusCalls()).toBe(1);
    await act(async () => { await vi.advanceTimersByTimeAsync(31_000); });
    await settle();
    const unavailable = container.querySelector('[data-launcher-assistant-waiting="backend-unavailable"]');
    expect(unavailable?.textContent).toContain("工作台后端暂未响应");
    const retry = unavailable?.querySelector<HTMLButtonElement>("button");
    expect(retry).toBeTruthy();
    await act(async () => { retry?.click(); });
    await settle(); await settle();
    expect(statusCalls()).toBe(2);
    expect(container.querySelector('[data-testid="native-conversation"]')).toBeTruthy();
    // A late answer from the replaced read cannot push the page backwards.
    await act(async () => { resolveStale(STATUS); await Promise.resolve(); });
    await settle();
    expect(container.querySelector('[data-testid="native-conversation"]')).toBeTruthy();
  });

  it("performs a real manual retry, exposes its pending state, and restarts the bounded window on failure", async () => {
    vi.useFakeTimers();
    let holdRetry = false;
    let retryFailed = false;
    let failRetry!: (error: Error) => void;
    let recovered = false;
    await renderRoute({ status: async () => {
      if (holdRetry) {
        holdRetry = false;
        return await new Promise((_resolve, reject) => { failRetry = reject; });
      }
      if (!recovered) throw new Error(retryFailed ? "still unavailable" : "backend unreachable");
      return STATUS;
    } });
    await act(async () => { await vi.advanceTimersByTimeAsync(31_000); });
    await settle();
    const surface = container.querySelector('[data-launcher-assistant-waiting="backend-unavailable"]')!;
    const button = surface.querySelector<HTMLButtonElement>("button")!;
    const reads = statusCalls();
    holdRetry = true;
    await act(async () => { button.click(); });
    expect(statusCalls()).toBe(reads + 1);
    const retrying = container.querySelector('[data-launcher-assistant-waiting="backend-unavailable"]');
    expect(retrying?.getAttribute("data-launcher-assistant-retrying")).toBe("true");
    expect(retrying?.getAttribute("aria-busy")).toBe("true");
    expect(retrying?.textContent).toContain("正在重试");
    expect(retrying?.querySelector("button")?.hasAttribute("disabled")).toBe(true);
    retryFailed = true;
    await act(async () => { failRetry(new Error("still unavailable")); await Promise.resolve(); });
    await settle();
    // The failed manual read resets the bounded wait instead of pretending it recovered.
    expect(container.querySelector('[data-launcher-assistant-waiting="backend"]')).toBeTruthy();
    expect(container.querySelector('[data-testid="native-conversation"]')).toBeNull();
    recovered = true;
    await act(async () => { await vi.advanceTimersByTimeAsync(2_100); });
    await settle(); await settle();
    expect(container.querySelector('[data-launcher-assistant-waiting]')).toBeNull();
    expect(container.querySelector('[data-testid="native-conversation"]')).toBeTruthy();
  });

  it("shows an explicit host failure immediately without claiming the backend is still starting", async () => {
    vi.useFakeTimers();
    await renderRoute({ status: async () => { throw new Error("ASSISTANT_HOST_UNAVAILABLE"); } });
    const surface = container.querySelector('[data-launcher-assistant-waiting="host-unavailable"]');
    expect(surface?.getAttribute("data-tone")).toBe("unavailable");
    expect(surface?.textContent).toContain("个人助理后端不可用");
    expect(surface?.textContent).toContain("个人助理进程暂不可用，请稍后重试。");
    expect(surface?.textContent).not.toContain("ASSISTANT_HOST_UNAVAILABLE");
    expect(surface?.textContent).not.toContain("正在等待工作台后端启动");
    expect(surface?.querySelector("button")?.textContent).toContain("重试");
    const reads = statusCalls();
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    await settle();
    expect(statusCalls()).toBe(reads);
  });

  it("explains the missing desktop bridge immediately and never polls or falls back to HTTP", async () => {
    vi.useFakeTimers();
    await renderRoute({ missingBridge: true });
    const surface = container.querySelector('[data-launcher-assistant-waiting="bridge-unavailable"]');
    expect(surface?.getAttribute("data-tone")).toBe("unavailable");
    expect(surface?.getAttribute("data-fill")).toBe("false");
    const bridgeLayout = surface?.closest('[data-launcher-assistant-bridge-layout]');
    expect(bridgeLayout).toBeTruthy();
    expect(bridgeLayout?.className).toContain("place-items-center");
    expect(surface?.className).toContain("max-w-[min(100%,34rem)]");
    expect(surface?.textContent).toContain("请在 Vibelution 桌面应用中打开助理");
    expect(surface?.textContent).toContain("请从系统托盘打开启动器");
    expect(surface?.textContent).not.toContain("正在等待工作台后端启动");
    const initialFetchCalls = forbiddenFetch.mock.calls.length;
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    await settle();
    expect(statusCalls()).toBe(0);
    expect(forbiddenFetch).toHaveBeenCalledTimes(initialFetchCalls);
  });

  it("keeps the collapsed float honest when the bounded backend wait expires", async () => {
    vi.useFakeTimers();
    await renderRoute({ embedded: false, status: async () => { throw new Error("backend unreachable"); } });
    await act(async () => { await vi.advanceTimersByTimeAsync(31_000); });
    await settle();
    const pet = container.querySelector('[data-vui-domain-recipe="launcher-assistant"][data-expanded="false"]');
    expect(pet?.getAttribute("data-waiting")).toBe("backend-unavailable");
    expect(pet?.querySelector('[role="status"]')?.getAttribute("data-notice")).toBe("true");
    expect(pet?.textContent).toContain("个人助理暂不可用，请重试");
    expect(pet?.querySelector<HTMLButtonElement>('button[aria-label="打开 Launcher"]')?.disabled).toBe(false);
  });

  it("offers Workbench instead of a dead native button when the float URL is opened in a browser", async () => {
    await renderRoute({ embedded: false, missingBridge: true });
    const surface = container.querySelector('[data-launcher-assistant-waiting="bridge-unavailable"]');
    expect(surface?.textContent).toContain("请从系统托盘打开启动器");
    expect(surface?.querySelector("button")?.textContent).toContain("返回工作台");
    expect(container.querySelector('button[aria-label="打开 Launcher"]')).toBeNull();
  });

  it("publishes an enabled Launcher retry for a hung embedded first read and replaces the old request", async () => {
    vi.useFakeTimers();
    let resolveStale!: (value: unknown) => void;
    let reads = 0;
    await renderRoute({ hosted: true, status: () => {
      reads += 1;
      if (reads === 1) return new Promise(resolve => { resolveStale = resolve; });
      return Promise.resolve(STATUS);
    } });
    await act(async () => { await vi.advanceTimersByTimeAsync(31_000); });
    await settle();
    const surface = container.querySelector('[data-launcher-assistant-waiting="backend-unavailable"]');
    expect(surface).toBeTruthy();
    expect(surface?.querySelector("button")).toBeNull();
    const notice = hostedNotices.find(candidate => candidate.id.endsWith(":assistant-reads"));
    expect(notice?.title).toBe("聊天没能刷新");
    const retry = notice?.actions?.find(action => action.id === "refresh");
    expect(retry?.label).toBe("再试一次");
    expect(retry?.pending).toBe(false);
    expect(retry?.disabled).not.toBe(true);
    await act(async () => { await retry?.run(); });
    await settle(); await settle();
    expect(statusCalls()).toBe(2);
    expect(container.querySelector('[data-testid="native-conversation"]')).toBeTruthy();
    await act(async () => { resolveStale(STATUS); await Promise.resolve(); });
    await settle();
    expect(container.querySelector('[data-testid="native-conversation"]')).toBeTruthy();
  });
});
