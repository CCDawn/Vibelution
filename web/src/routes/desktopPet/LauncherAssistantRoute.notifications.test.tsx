/** @vitest-environment happy-dom */
import { onlineManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import { LauncherNotificationTopbar } from "../../app/LauncherNotificationTopbar";
import { LauncherNotificationProvider } from "../../app/LauncherNotifications";
import type { ConversationViewProps } from "../../components/conversation/conversationViewTypes";
import { LauncherAssistantRoute } from "./LauncherAssistantRoute";
import { LauncherAssistantTaskCards } from "./assistantTasks/LauncherAssistantTaskCards";

// Keep the real route, bridge validation, queries and notification presentation.
// Only the transcript renderer is replaced with its public composer contract.
let conversation: ConversationViewProps | undefined;
vi.mock("../../components/conversation/LazyConversationView", () => ({
  LazyConversationView: (props: ConversationViewProps) => {
    conversation = props;
    return <div data-testid="native-conversation">
      {props.toolbarSlot}
      {props.composerPrecedingContent}
      <textarea aria-label="draft" value={props.composerValue}
        onChange={event => props.onComposerChange(event.target.value)} />
    </div>;
  },
}));

const STATUS = {
  assistant: { agentId: "a", directSessionId: "s", displayName: "助理" },
  operatorAssetsVersion: 1,
  settings: { ok: true, displayName: "助理", modelId: "model-1",
    preferences: { characterId: "dafeiyu", showStatus: true, showTitles: true,
      showCompletion: true, idleMessage: "在的，随时吩咐。" } },
};
const DETAIL = { id: "s", agentId: "a", status: "ready", messages: [] };
const USAGE_NUMBERS = { inputTokens: 100, cachedInputTokens: 75, cacheReadInputTokens: 75,
  cacheCreationInputTokens: 0, uncachedInputTokens: 25, outputTokens: 0, reasoningOutputTokens: 0,
  totalTokens: 100, latencyMs: 0, cacheHitRate: .75, cacheUsageObserved: true, cacheUsageMissingReason: "" };
const USAGE = { sessionId: "s", agentId: "a", lastTokenUsage: { ...USAGE_NUMBERS, source: "provider_usage" },
  sessionTokenUsage: { ...USAGE_NUMBERS, callCount: 1, observedCallCount: 1, estimatedCallCount: 0,
    missingCallCount: 0, notCalledCount: 0, cacheObservedInputTokens: 100, cacheObservedCallCount: 1,
    cacheUnobservedCallCount: 0, cacheUsageComplete: true } };
const READ_OPERATIONS = ["detail", "approvals", "dispatches", "operatorAsset"];

let root: Root | undefined;
let container: HTMLDivElement;
let client: QueryClient;
let invoke: ReturnType<typeof vi.fn>;
let failing: Set<string>;
let readGates: Map<string, Promise<void>>;
let currentStatus: typeof STATUS & { submissionReceiptVersion?: 1 };

async function settle() {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)); });
}

async function mount({ initiallyFail = [], withTaskOwner = false, submissionReceipts = false }:
  { initiallyFail?: string[]; withTaskOwner?: boolean; submissionReceipts?: boolean } = {}) {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("fetch", vi.fn(() => { throw new Error("HTTP is forbidden in this window"); }));
  failing = new Set(initiallyFail);
  readGates = new Map();
  currentStatus = structuredClone(STATUS);
  if (submissionReceipts) currentStatus.submissionReceiptVersion = 1;
  invoke = vi.fn(async (request: Record<string, unknown>) => {
    const operation = String(request.operation);
    if (failing.has(operation)) throw new Error(`${operation} response unavailable`);
    if (readGates.has(operation)) await readGates.get(operation);
    switch (operation) {
      case "status": return currentStatus;
      case "config": return { language: "zh" };
      case "detail": return { ...DETAIL, id: currentStatus.assistant.directSessionId, agentId: currentStatus.assistant.agentId };
      case "usageSummary": return USAGE;
      case "approvals": return [];
      case "dispatches": return { dispatches: [] };
      case "operatorAsset": return { schemaVersion: 1, kind: request.kind, image: null, readability: "standard" };
      case "computerState": return { available: false, status: "idle", message: "测试驱动未连接",
        grantId: null, window: null, pending: null };
      default: throw new Error(`unexpected_operation:${operation}`);
    }
  });
  vi.stubGlobal("vibelutionLauncherAssistant", { invoke });
  client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 30_000, gcTime: 0 } } });
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  await act(async () => root!.render(<QueryClientProvider client={client}>
    <LauncherNotificationProvider>
      <header data-testid="topbar"><LauncherNotificationTopbar lang="zh" /></header>
      {withTaskOwner ? <LauncherAssistantTaskCards><main data-testid="assistant-body"><LauncherAssistantRoute embedded /></main></LauncherAssistantTaskCards>
        : <main data-testid="assistant-body"><LauncherAssistantRoute embedded /></main>}
    </LauncherNotificationProvider>
  </QueryClientProvider>));
  await settle(); await settle();
  if (!initiallyFail.includes("detail")) expect(container.querySelector('[data-testid="native-conversation"]')).toBeTruthy();
  if (!initiallyFail.length) expect(trigger().getAttribute("aria-label")).toContain("0 项提醒");
  expect(trigger().textContent).not.toMatch(/\d/);
}

function body() {
  return container.querySelector<HTMLElement>('[data-testid="assistant-body"]')!;
}

function trigger() {
  return container.querySelector<HTMLButtonElement>('[data-testid="topbar"] button[aria-haspopup="dialog"]')!;
}

function panel() {
  return document.querySelector<HTMLElement>('[role="dialog"][aria-label="运行提醒"]')!;
}

async function click(button: HTMLButtonElement) {
  await act(async () => button.click());
  await settle(); await settle();
}

function panelButton(label: string) {
  const found = [...panel().querySelectorAll("button")].find(button => button.textContent?.trim() === label);
  expect(found, `notification action: ${label}`).toBeTruthy();
  return found!;
}

function summaryButton(item: Element) {
  const button = item.querySelector<HTMLButtonElement>("button[aria-expanded]");
  expect(button).toBeTruthy();
  return button!;
}

function queryStatus(query: string) {
  return client.getQueryCache().findAll({ queryKey: ["launcher-assistant", query] }).map(item => item.state.status);
}

function operations() {
  return invoke.mock.calls.map(([request]) => String(request.operation));
}

async function failReads() {
  READ_OPERATIONS.forEach(operation => failing.add(operation));
  await act(async () => {
    await client.refetchQueries({ predicate: query => query.queryKey[0] === "launcher-assistant"
      && ["detail", "approvals", "dispatches", "operator-asset"].includes(String(query.queryKey[1])) });
  });
  await settle(); await settle();
}

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  client?.clear(); container?.remove(); conversation = undefined;
  onlineManager.setOnline(true);
  window.localStorage.clear();
  delete document.documentElement.dataset.theme;
  vi.unstubAllGlobals(); vi.restoreAllMocks();
});

describe("Launcher assistant hosted notifications", () => {
  it("shows confirmed coverage incidents separately and clears them after recovery", async () => {
    await mount();
    const refresh = async (unavailableProjects: number, backendCodeLagging: boolean) => {
      currentStatus = { ...currentStatus, patrol: { state: "ready", deliveryStates: {}, platform: {
        state: "partial", authorizedProjects: 2, unavailableProjects, backendCodeLagging,
      } } };
      await act(async () => { await client.refetchQueries({ queryKey: ["launcher-assistant", "status"], exact: true }); });
      await settle();
    };
    await refresh(0, false);
    expect(trigger().getAttribute("aria-label")).toContain("0 项提醒");
    await refresh(1, true);
    await click(trigger());
    expect(panel().textContent).toContain("有 1 个项目暂时连不上");
    expect(panel().textContent).toContain("后台版本落后");
    expect(panel().textContent).not.toContain("部分任务结果暂未汇报");
    await refresh(0, false);
    expect(trigger().getAttribute("aria-label")).toContain("0 项提醒");
  });
  it("shows a delivery service failure without relabeling it as unreadable task progress", async () => {
    await mount();
    currentStatus = { ...currentStatus, patrol: { state: "unavailable", deliveryStates: {} } };
    await act(async () => { await client.refetchQueries({ queryKey: ["launcher-assistant", "status"], exact: true }); });
    await settle(); await click(trigger());
    expect(panel().textContent).toContain("任务自动汇报暂不可用");
    expect(panel().textContent).not.toContain("暂时查不到任务进度");
    expect(panel().textContent).not.toContain("部分任务结果暂未汇报");
    expect(panel().textContent).not.toContain("已知晓");
    const previous = operations().length;
    currentStatus = { ...currentStatus, patrol: { state: "ready", deliveryStates: {} } };
    await click(panelButton("再试一次"));
    expect(operations().slice(previous)).toEqual(["status"]);
    expect(trigger().getAttribute("aria-label")).toContain("0 项提醒");
  });
  it.each(["agentId", "directSessionId"] as const)("clears the previous identity's task-read warning after a healthy %s change", async field => {
    await mount({ initiallyFail: ["dispatches"] });
    expect(trigger().getAttribute("aria-label")).toContain("1 项提醒");
    await click(trigger());
    expect(panel().textContent).toContain("暂时查不到任务进度");
    const previousReads = operations().filter(operation => operation === "dispatches").length;

    failing.delete("dispatches");
    currentStatus = { ...currentStatus, assistant: { ...currentStatus.assistant, [field]: `${currentStatus.assistant[field]}-next` } };
    await act(async () => { await client.refetchQueries({ queryKey: ["launcher-assistant", "status"], exact: true }); });
    await settle(); await settle();

    expect(operations().filter(operation => operation === "dispatches")).toHaveLength(previousReads + 1);
    const active = client.getQueryCache().findAll({ queryKey: ["launcher-assistant", "dispatches"], type: "active" });
    expect(active).toHaveLength(1);
    expect(active[0].state.status).toBe("success");
    expect(trigger().getAttribute("aria-label")).toContain("暂无异常, 0 项提醒");
    expect(panel().textContent).toContain("当前没有异常");
    expect(operations()).not.toContain("send");
    expect(operations()).not.toContain("decideDispatchApproval");
  });

  it("recovers cache statistics from the page refresh button without a new detail marker", async () => {
    await mount({ initiallyFail: ["usageSummary"] });
    expect(conversation?.composerCacheUsage?.state).toBe("error");
    const draft = "刷新时保留草稿";
    await act(async () => conversation!.onComposerChange(draft));
    failing.delete("usageSummary");
    invoke.mockClear();
    const refresh = [...body().querySelectorAll("button")].find(button => button.textContent?.trim() === "刷新");
    expect(refresh).toBeTruthy();
    await click(refresh!);
    expect(conversation?.composerCacheUsage).toMatchObject({ state: "ready", sessionPercent: 75, lastCallPercent: 75 });
    expect(operations().filter(operation => operation === "usageSummary")).toHaveLength(1);
    expect(operations()).not.toContain("send");
    expect(body().querySelector("textarea")?.value).toBe(draft);
  });

  it("deduplicates shared status while retaining independent task-query failures", async () => {
    await mount({withTaskOwner:true});
    failing.add("status");
    await act(async()=>{await client.refetchQueries({queryKey:["launcher-assistant","status"]});});
    await settle(); await settle();
    expect(trigger().getAttribute("aria-label")).toContain("1 项提醒");
    await click(trigger());
    expect(panel().querySelectorAll("li")).toHaveLength(1);
    expect(panel().textContent).toContain("暂时查不到任务进度");
    expect(queryStatus("status")).toEqual(["error"]);
    expect(queryStatus("dispatches")).toEqual(["success"]);
    expect(queryStatus("task-cards")).toEqual(["success"]);
    failing.delete("status");
    await click(panelButton("再试一次"));
    expect(trigger().getAttribute("aria-label")).toContain("0 项提醒");
    failing.add("dispatches");
    await act(async()=>{await client.refetchQueries({queryKey:["launcher-assistant","dispatches"]});});
    await settle(); await settle();
    expect(trigger().getAttribute("aria-label")).toContain("1 项提醒");
    expect(panel().querySelectorAll("li")).toHaveLength(1);
    expect(panel().textContent).toContain("暂时查不到任务进度");
    expect(queryStatus("dispatches")).toEqual(["error"]);
    expect(queryStatus("task-cards")).toEqual(["success"]);
    failing.delete("dispatches");
    invoke.mockClear();
    await click(panelButton("再试一次"));
    expect(operations()).toEqual(["dispatches"]);
    expect(trigger().getAttribute("aria-label")).toContain("0 项提醒");
    failing.add("dispatches");
    await act(async()=>{await client.refetchQueries({queryKey:["launcher-assistant","task-cards"]});});
    await settle(); await settle();
    expect(trigger().getAttribute("aria-label")).toContain("1 项提醒");
    expect(panel().textContent).toContain("暂时查不到任务进度");
    expect(queryStatus("dispatches")).toEqual(["success"]);
    expect(queryStatus("task-cards")).toEqual(["error"]);
    await click(summaryButton(panel().querySelector("li")!));
    expect(panel().querySelector("dl")?.textContent).toContain("任务进度");
    failing.delete("dispatches");
    invoke.mockClear();
    await click(panelButton("再试一次"));
    expect(operations().sort()).toEqual(["dispatches", "status"]);
    expect(trigger().getAttribute("aria-label")).toContain("0 项提醒");
  });

  it("combines page and task-owner failures into one read-only retry and retains unrecovered tasks", async () => {
    await mount({ withTaskOwner: true });
    await act(async () => conversation!.onComposerChange("合并重试仍保留草稿"));
    failing.add("detail");
    failing.add("dispatches");
    await act(async () => {
      await client.refetchQueries({ predicate: query => query.queryKey[0] === "launcher-assistant"
        && ["detail", "task-cards"].includes(String(query.queryKey[1])) });
    });
    await settle(); await settle();
    expect(queryStatus("detail")).toEqual(["error"]);
    expect(queryStatus("task-cards")).toEqual(["error"]);
    expect(queryStatus("dispatches")).toEqual(["success"]);
    expect(trigger().getAttribute("aria-label")).toContain("助理状态未更新, 1 项提醒");
    expect(trigger().textContent?.trim()).toBe("助理状态未更新");
    await click(trigger());
    expect(panel().querySelectorAll("li")).toHaveLength(1);
    expect(panel().textContent).toContain("聊天和任务进度没刷新");
    await click(summaryButton(panel().querySelector("li")!));
    expect([...panel().querySelectorAll("dt")].map(item => item.textContent).sort()).toEqual(["任务进度", "聊天记录"]);

    failing.delete("detail");
    invoke.mockClear();
    await click(panelButton("再试一次"));
    expect(operations().sort()).toEqual(["detail", "dispatches", "status"]);
    expect(operations()).not.toContain("send");
    expect(operations()).not.toContain("resolveApproval");
    expect(operations()).not.toContain("decideDispatchApproval");
    expect(queryStatus("detail")).toEqual(["success"]);
    expect(queryStatus("task-cards")).toEqual(["error"]);
    expect(trigger().getAttribute("aria-label")).toContain("助理状态未更新, 1 项提醒");
    expect(panel().querySelectorAll("li")).toHaveLength(1);
    expect(panel().textContent).toContain("暂时查不到任务进度");
    expect([...panel().querySelectorAll("dt")].map(item => item.textContent)).toEqual(["任务进度"]);
    expect(body().querySelector("textarea")?.value).toBe("合并重试仍保留草稿");

    failing.delete("dispatches");
    invoke.mockClear();
    await click(panelButton("再试一次"));
    expect(operations().sort()).toEqual(["dispatches", "status"]);
    expect(trigger().getAttribute("aria-label")).toContain("暂无异常, 0 项提醒");
    expect(body().querySelector("textarea")?.value).toBe("合并重试仍保留草稿");
  });

  it("groups failed reads and appearance while retaining the mounted conversation and draft", async () => {
    await mount();
    const originalConversation = body().querySelector('[data-testid="native-conversation"]');
    const originalComposer = body().querySelector("textarea")!;
    await act(async () => conversation!.onComposerChange("这份草稿仍要保留"));
    await failReads();

    expect(trigger().getAttribute("aria-label")).toContain("助理状态未更新, 2 项提醒");
    expect(trigger().textContent?.trim()).toBe("助理状态未更新");
    expect(body().querySelector('[data-vui="state-surface"][data-tone="error"]')).toBeNull();
    expect(body().querySelector('[data-testid="native-conversation"]')).toBe(originalConversation);
    expect(body().querySelector("textarea")).toBe(originalComposer);
    expect(originalComposer.value).toBe("这份草稿仍要保留");
    await click(trigger());
    const items = [...panel().querySelectorAll("li")];
    expect(items).toHaveLength(2);
    expect(items[0].textContent).toContain("聊天和任务进度没刷新");
    expect(items[0].getAttribute("data-tone")).toBe("warning");
    expect(summaryButton(items[0]).getAttribute("aria-expanded")).toBe("false");
    expect(items[0].querySelector("dl")).toBeNull();
    expect(items[0].querySelector("details")).toBeNull();
    await click(summaryButton(items[0]));
    expect(summaryButton(items[0]).getAttribute("aria-expanded")).toBe("true");
    for (const label of ["聊天记录", "待你确认的操作", "任务进度"]) expect(items[0].querySelector("dl")?.textContent).toContain(label);
    const details = items[0].querySelector("details")!;
    expect(details.open).toBe(false);
    await act(async () => details.querySelector("summary")!.click());
    expect(details.open).toBe(true);
    for (const label of ["会话刷新", "待授权查询", "任务状态"]) expect(details.textContent).toContain(label);
    expect(items[1].textContent).toContain("外观图片未加载");
    expect(items[1].getAttribute("data-tone")).toBe("info");
    expect(items[1].textContent).not.toContain("暂时使用默认外观");
    expect(items[1].textContent).not.toContain("用户头像");
    await click(summaryButton(items[1]));
    expect(items[1].textContent).toContain("暂时使用默认外观，不影响聊天。");
    expect(items[1].textContent).toContain("用户头像");
    expect(items[1].textContent).toContain("背景图片");
    expect(operations()).not.toContain("send");
  });

  it("retries only failed reads and clears each group when those sources recover", async () => {
    await mount();
    await failReads();
    await click(trigger());
    for (const operation of ["detail", "approvals", "dispatches"]) failing.delete(operation);
    invoke.mockClear();
    await click(panelButton("再试一次"));

    expect(operations().sort()).toEqual(["approvals", "detail", "dispatches"]);
    expect(trigger().getAttribute("aria-label")).toContain("1 项提醒");
    expect(panel().querySelectorAll("li")).toHaveLength(1);
    expect(panel().textContent).not.toContain("聊天和任务进度没刷新");
    expect(panel().textContent).toContain("外观图片未加载");

    failing.delete("operatorAsset");
    invoke.mockClear();
    await click(panelButton("重试"));
    expect(operations()).toEqual(["operatorAsset", "operatorAsset"]);
    expect(invoke.mock.calls.map(([request]) => request.kind).sort()).toEqual(["avatar", "background"]);
    expect(trigger().getAttribute("aria-label")).toContain("暂无异常, 0 项提醒");
    expect(panel().textContent).toContain("当前没有异常");
    expect(body().querySelector('[data-vui="state-surface"][data-tone="error"]')).toBeNull();
  });

  it.each([
    { operation: "detail", query: "detail", title: "聊天没能刷新", retry: "再试一次" },
    { operation: "approvals", query: "approvals", title: "暂时查不到待确认的操作", retry: "再试一次" },
    { operation: "dispatches", query: "dispatches", title: "暂时查不到任务进度", retry: "再试一次" },
    { operation: "operatorAsset", query: "operator-asset", title: "外观图片未加载", retry: "重试" },
  ])("retains a first-load $operation failure throughout a pending retry", async ({ operation, query, title, retry }) => {
    await mount({ initiallyFail: [operation] });
    const queries = client.getQueryCache().findAll({ queryKey: ["launcher-assistant", query] });
    expect(queries.length).toBeGreaterThan(0);
    for (const item of queries) {
      expect(item.state.data).toBeUndefined();
      expect(item.state.status).toBe("error");
    }
    expect(trigger().getAttribute("aria-label")).toContain("1 项提醒");
    expect(body().querySelector('[data-vui="state-surface"][data-tone="error"]')).toBeNull();
    await click(trigger());
    expect(panel().textContent).toContain(title);

    let release!: () => void;
    readGates.set(operation, new Promise<void>(resolve => { release = resolve; }));
    failing.delete(operation);
    invoke.mockClear();
    await click(panelButton(retry));

    // React Query clears isError while this no-data retry remains pending.
    // The previous failure must stay visible until there is a successful read.
    for (const item of queries) {
      expect(item.state.status).toBe("pending");
      expect(item.state.fetchStatus).toBe("fetching");
      expect(item.state.errorUpdatedAt).toBeGreaterThan(0);
    }
    expect(new Set(operations())).toEqual(new Set([operation]));
    expect(trigger().getAttribute("aria-label")).toContain("1 项提醒");
    expect(panel().textContent).toContain(operation === "operatorAsset" ? title : "正在刷新…");
    expect(panelButton(operation === "operatorAsset" ? retry : "请稍等").disabled).toBe(true);
    expect(panel().textContent).not.toContain("当前没有异常");

    await act(async () => release());
    await settle(); await settle();
    expect(queries.every(item => item.state.status === "success")).toBe(true);
    expect(trigger().getAttribute("aria-label")).toContain("暂无异常, 0 项提醒");
    expect(panel().textContent).toContain("当前没有异常");
  });

  it("keeps an unknown send outcome beside the composer instead of publishing a runtime notice", async () => {
    await mount();
    failing.add("send");
    await act(async () => conversation!.onComposerChange("核对这条消息"));
    await act(async () => conversation!.onSubmit());
    await settle(); await settle();

    expect(operations().filter(operation => operation === "send")).toHaveLength(1);
    const error = body().querySelector('[data-vui="state-surface"][data-tone="error"]');
    expect(error?.textContent).toContain("尚未确认消息是否收到");
    expect(body().querySelector("textarea")?.value).toBe("核对这条消息");
    // One notice only, in the composer-preceding slot: the composer must not
    // repeat the same sentence as a second inline error.
    expect(conversation?.composerError ?? "").not.toContain("尚未确认消息是否收到");
    expect(trigger().getAttribute("aria-label")).toContain("0 项提醒");
    await click(trigger());
    expect(panel().textContent).toContain("当前没有异常");
    expect(panel().textContent).not.toContain("尚未确认消息是否收到");
  });

  it.each(["automatic", "retry", "rejected-retry"])("reconciles the original receipt after %s recovery", async mode => {
    await mount({ submissionReceipts: true });
    const baseInvoke = invoke.getMockImplementation()!;
    let accepted = false;
    let originalId: string;
    const writes: Array<Record<string, unknown>> = [];
    invoke.mockImplementation(async request => {
      if (request.operation === "send") {
        writes.push(request);
        originalId ??= request.requestId;
        throw new Error(writes.length === 1 ? "ASSISTANT_REQUEST_TIMEOUT" : "ASSISTANT_STOPPING");
      }
      if (request.operation === "submissionReceipt") {
        expect(request.requestId).toBe(originalId);
        return { sessionId: "s", requestId: originalId, acceptance: accepted
          ? { accepted: true, sessionId: "s", clientSubmissionId: originalId, turnId: "accepted-turn", turnActive: mode !== "retry" } : null };
      }
      return baseInvoke(request);
    });
    await act(async () => conversation!.onComposerChange("核对晚到的回执"));
    await act(async () => conversation!.onSubmit());
    await settle();
    const recovery = () => body().querySelector('[data-vui="state-surface"][data-tone="error"]');
    expect(recovery()?.textContent).toContain("尚未确认消息是否收到");
    expect(body().querySelector("textarea")?.value).toBe("核对晚到的回执");
    expect(operations().filter(operation => operation === "submissionReceipt")).toHaveLength(1);

    if (mode === "retry") {
      accepted = true;
      // The query reads a local IPC endpoint even when the renderer is offline.
      onlineManager.setOnline(false);
      await click(recovery()!.querySelector("button")!);
    } else {
      if (mode === "rejected-retry") {
        await click(recovery()!.querySelector("button")!);
        expect(writes).toHaveLength(2);
        expect(writes[1]).toEqual(writes[0]);
        expect(recovery()?.textContent).toContain("尚未确认消息是否收到");
      }
      accepted = true;
      await act(async () => { await new Promise(resolve => setTimeout(resolve, 2_100)); });
      await settle();
    }
    expect(recovery()).toBeNull();
    expect(conversation?.composerError).toBeFalsy();
    expect(body().querySelector("textarea")?.value).toBe("");
    if (mode === "retry") expect(client.getQueryData(["launcher-assistant", "composer", "s"])).toMatchObject({ acceptedTurnId: "" });
    expect(operations().filter(operation => operation === "submissionReceipt").length).toBeGreaterThanOrEqual(2);
    expect(writes).toHaveLength(mode === "rejected-retry" ? 2 : 1);
  });
});
