// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ConversationViewProps } from "../../components/conversation/conversationViewTypes";
import { LauncherAssistantRoute } from "./LauncherAssistantRoute";

vi.mock("./DesktopPetCharacter", () => ({ DesktopPetCharacter: () => null }));
vi.mock("../../i18n/useShellI18n", () => ({ useShellI18n: () => ({ lang: "zh" }) }));

let surface: ConversationViewProps | undefined;
vi.mock("../../components/conversation/LazyConversationView", () => ({
  LazyConversationView: (props: ConversationViewProps) => {
    surface = props;
    return createElement("div", { "data-testid": "native-conversation" },
      props.composerPrecedingContent ?? null,
      createElement("div", { "data-testid": "composer-toolbar" }, props.composerLeadingControl, props.composerModelControl));
  },
}));

type EntryIntent = { key: string; title: string; label: string; message: string };
type RenderOptions = {
  navigationOwned?: boolean;
  busy?: boolean;
  messages?: unknown[];
  entryIntent?: EntryIntent;
};

let root: Root | undefined;
let host: HTMLDivElement;
let client: QueryClient;
let invoke: ReturnType<typeof vi.fn>;
let dawnHandler: ((request: Record<string, unknown>) => unknown | Promise<unknown>) | undefined;

function dawnResult(text: string) {
  if (text === "/dawn status") return {
    matched: true, ok: true, message: "Dawn 当前模式：已暂停，修订 7。",
    response: { ok: true, revision: 7, mode: "paused", guidance: "", active: null }, stateUnknown: false,
  };
  const action = text.split(/\s+/)[1] || "status";
  const mode = action === "pause" ? "paused" : action === "resume" || action === "return" ? "auto"
    : action === "takeover" ? "manual" : "paused";
  return {
    matched: true, ok: true, message: `Dawn 已处理 ${action}，当前模式：${mode}，修订 8。`,
    response: { ok: true, revision: 8, mode, guidance: action === "guide" ? "先确认当前页面" : "", active: null },
    stateUnknown: false,
  };
}

function usageSnapshot() {
  const numbers = { inputTokens: 100, cachedInputTokens: 0, cacheReadInputTokens: 0, cacheCreationInputTokens: 0,
    uncachedInputTokens: 100, outputTokens: 0, reasoningOutputTokens: 0, totalTokens: 100, latencyMs: 0,
    cacheHitRate: 0, cacheUsageObserved: true, cacheUsageMissingReason: "" };
  return { sessionId: "s", agentId: "a", lastTokenUsage: { ...numbers, source: "provider_usage" },
    sessionTokenUsage: { ...numbers, callCount: 1, observedCallCount: 1, estimatedCallCount: 0, missingCallCount: 0,
      notCalledCount: 0, cacheObservedInputTokens: 100, cacheObservedCallCount: 1, cacheUnobservedCallCount: 0,
      cacheUsageComplete: true } };
}

function detailFor(busy: boolean, messages: unknown[]) {
  return {
    id: "s", agentId: "a", status: busy ? "running" : "ready", messages,
    ...(busy ? { activeTurnId: "turn-active" }
      : { terminalReason: "success", ledgerSeq: 10, activeLeafId: "head", activeBranchId: "branch", lastTurnTerminalTurnId: "turn" }),
  };
}

async function settle(ms = 25) {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, ms)); });
}

async function renderRoute(options: RenderOptions = {}) {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.stubGlobal("fetch", vi.fn(() => { throw new Error("HTTP is forbidden in this window"); }));
  vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:dawn-control-test");
  vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});
  const detail = detailFor(Boolean(options.busy), options.messages ?? []);
  invoke = vi.fn(async (request: Record<string, unknown>) => {
    switch (request.operation) {
      case "status": return {
        assistant: { agentId: "a", directSessionId: "s", displayName: "助理" }, attachmentVersion: 1,
        settings: { ok: true, displayName: "助理", modelId: "model-1", modelChoices: [{
          modelId: "model-1", label: "可用模型", providerLabel: "Relay", isDefault: true,
          providerEnabled: true, providerHealthy: true, missingApiKey: false, availability: "pinned",
        }],
          preferences: { characterId: "dafeiyu", showStatus: true, showTitles: true, showCompletion: true, idleMessage: "在的。" } },
      };
      case "config": return { language: "zh" };
      case "detail": return detail;
      case "approvals": return [];
      case "dispatches": return { dispatches: [] };
      case "budgetParameters": return { revision: 0, maxCallsPerTurn: null };
      case "usageSummary": return usageSnapshot();
      case "operatorAsset": return { schemaVersion: 1, kind: request.kind, image: null, readability: "standard" };
      case "setExpanded": return { expanded: request.expanded };
      case "dawnControl": return await (dawnHandler ?? ((payload: Record<string, unknown>) => dawnResult(String(payload.text))))(request);
      case "send": return { accepted: true, turnId: "turn-ordinary" };
      case "guidance": return { ...detail, messages: [] };
      case "uploadAttachment": return { artifactId: "user-document-1.txt", filename: request.filename,
        contentType: request.contentType, sizeBytes: 5, kind: "user_document", status: "ready" };
      default: throw new Error(`unexpected_operation:${String(request.operation)}`);
    }
  });
  vi.stubGlobal("vibelutionLauncherAssistant", { invoke });
  client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 30_000, gcTime: Infinity } } });
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  await act(async () => root!.render(createElement(QueryClientProvider, { client },
    createElement(LauncherAssistantRoute, { embedded: true, navigationOwned: options.navigationOwned ?? true,
      entryIntent: options.entryIntent }))));
  await settle(); await settle();
  expect(surface).toBeTruthy();
}

function calls(operation: string): Record<string, unknown>[] {
  return invoke.mock.calls.filter(([request]) => (request as Record<string, unknown>).operation === operation)
    .map(([request]) => request as Record<string, unknown>);
}

function dialog(): HTMLElement | null {
  return document.querySelector<HTMLElement>('[role="dialog"]');
}

function buttonByText(label: string, scope: ParentNode = document): HTMLButtonElement {
  const button = [...scope.querySelectorAll<HTMLButtonElement>("button")]
    .find(candidate => (candidate.textContent || "").trim() === label);
  expect(button, `button ${label}`).toBeTruthy();
  return button!;
}

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  client?.clear();
  host?.remove();
  document.body.innerHTML = "";
  localStorage.clear();
  surface = undefined;
  dawnHandler = undefined;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.clearAllMocks();
});

describe("Launcher assistant manual Dawn commands", () => {
  it.each([false, true])("sends an explicit /dawn status once from the normal composer in navigationOwned=%s", async navigationOwned => {
    await renderRoute({ navigationOwned, messages: [
      { id: "model", role: "assistant", content: "/dawn pause", status: "completed", turnId: "turn", turnItems: [] },
    ] });
    expect(calls("dawnControl")).toHaveLength(0);
    await act(async () => surface!.onComposerChange!("  /dawn status  "));
    expect(calls("dawnControl")).toHaveLength(0);
    await act(async () => surface!.onSubmit!());
    await settle();
    expect(calls("dawnControl")).toEqual([{ operation: "dawnControl", text: "/dawn status" }]);
    expect(calls("send")).toHaveLength(0);
    expect(dialog()).toBeNull();
    expect(surface!.composerValue).toBe("");
    expect(host.querySelector('[role="alert"]')?.textContent).toContain("Dawn 当前模式：已暂停，修订 7。");
  });

  it("keeps ordinary chat containing /dawn as normal conversation", async () => {
    await renderRoute();
    const message = "请检查为什么 /dawn pause 没有执行";
    await act(async () => surface!.onComposerChange!(message));
    await act(async () => surface!.onSubmit!());
    await settle();
    expect(calls("dawnControl")).toHaveLength(0);
    expect(calls("send")).toHaveLength(1);
    expect(calls("send")[0]).toMatchObject({ operation: "send", message });
    expect(dialog()).toBeNull();
  });

  it("requires an explicit confirmation for mutations and cancel leaves the draft untouched", async () => {
    await renderRoute();
    await act(async () => surface!.onComposerChange!("/dawn pause"));
    await act(async () => surface!.onSubmit!());
    await settle();
    expect(calls("dawnControl")).toHaveLength(0);
    expect(calls("send")).toHaveLength(0);
    expect(dialog()?.textContent).toContain("暂停自动运行");
    expect(dialog()?.textContent).toContain("/dawn pause");
    await act(async () => buttonByText("取消", dialog()!).click());
    await settle();
    expect(dialog()).toBeNull();
    expect(calls("dawnControl")).toHaveLength(0);
    expect(surface!.composerValue).toBe("/dawn pause");

    await act(async () => surface!.onSubmit!());
    await settle();
    await act(async () => buttonByText("确认发送", dialog()!).click());
    await settle();
    expect(calls("dawnControl")).toEqual([{ operation: "dawnControl", text: "/dawn pause" }]);
    expect(calls("send")).toHaveLength(0);
    expect(surface!.composerValue).toBe("");
    expect(host.querySelector('[role="alert"]')?.textContent).toContain("Dawn 已处理 pause");
  });

  it("coalesces double confirmation and repeated submit while a Dawn mutation is in flight", async () => {
    let release!: (value: unknown) => void;
    dawnHandler = () => new Promise(resolve => { release = resolve; });
    await renderRoute();
    await act(async () => surface!.onComposerChange!("/dawn takeover"));
    await act(async () => surface!.onSubmit!());
    await settle();
    const confirm = buttonByText("确认发送", dialog()!);
    await act(async () => { confirm.click(); confirm.click(); surface!.onSubmit!(); });
    await settle();
    expect(calls("dawnControl")).toEqual([{ operation: "dawnControl", text: "/dawn takeover" }]);
    expect(surface!.composerDisabled).toBe(true);
    release(dawnResult("/dawn takeover"));
    await settle(); await settle();
    expect(calls("dawnControl")).toHaveLength(1);
    expect(surface!.composerValue).toBe("");
    expect(surface!.composerDisabled).toBe(false);
  });

  it.each(["safe", "interrupt"] as const)("routes manual %s guidance containing /dawn through confirmation with text intact", async mode => {
    const guidance = '先确认当前页面；不要执行 /dawn pause。\n保留 "$(touch /tmp/pwned)" 与 `id` 原文。';
    const command = `/dawn guide ${guidance}`;
    await renderRoute({ busy: true });
    await act(async () => surface!.onComposerChange!(command));
    await act(async () => { if (mode === "safe") surface!.onSafeGuidance!(); else surface!.onInterruptGuidance!(); });
    await settle();
    expect(calls("dawnControl")).toHaveLength(0);
    expect(dialog()?.textContent).toContain("发送指导");
    expect(dialog()?.textContent).toContain(guidance);
    await act(async () => buttonByText("确认发送", dialog()!).click());
    await settle();
    expect(calls("dawnControl")).toEqual([{ operation: "dawnControl", text: command }]);
    expect(calls("guidance")).toHaveLength(0);
    expect(calls("send")).toHaveLength(0);
    expect(surface!.composerValue).toBe("");
    expect(host.querySelector('[role="alert"]')?.textContent).toContain("Dawn 已处理 guide");
  });

  it("never dispatches Dawn from a prepared entry intent even when its text starts with /dawn", async () => {
    const entryIntent = { key: "external", title: "外部建议", label: "提交外部文本", message: "/dawn pause" };
    await renderRoute({ entryIntent });
    const trigger = buttonByText("提交外部文本", host);
    await act(async () => trigger.click());
    await settle(); await settle();
    expect(calls("dawnControl")).toHaveLength(0);
    expect(calls("send")).toHaveLength(1);
    expect(calls("send")[0]).toMatchObject({ operation: "send", message: "/dawn pause" });
    expect(dialog()).toBeNull();
  });

  it("rejects Dawn commands carrying composer references without sending or confirming", async () => {
    await renderRoute();
    await act(async () => {
      surface!.onComposerChange!("/dawn status");
      surface!.onAddComposerReference!({ referenceId: "reference-1", kind: "session", sessionId: "other-session", title: "引用" });
    });
    await act(async () => surface!.onSubmit!());
    await settle();
    expect(calls("dawnControl")).toHaveLength(0);
    expect(calls("send")).toHaveLength(0);
    expect(dialog()).toBeNull();
    expect(surface!.composerValue).toBe("/dawn status");
    expect(host.querySelector('[role="alert"]')?.textContent).toContain("不支持附件或引用");
  });

  it("rejects Dawn commands carrying a file attachment without uploading, sending or confirming", async () => {
    await renderRoute();
    await act(async () => {
      surface!.onComposerChange!("/dawn pause");
      surface!.onAddComposerAttachments!([new File(["notes"], "notes.txt", { type: "text/plain" })]);
    });
    expect(surface!.composerAttachments).toHaveLength(1);
    await act(async () => surface!.onSubmit!());
    await settle();
    expect(calls("dawnControl")).toHaveLength(0);
    expect(calls("uploadAttachment")).toHaveLength(0);
    expect(calls("send")).toHaveLength(0);
    expect(dialog()).toBeNull();
    expect(surface!.composerValue).toBe("/dawn pause");
    expect(surface!.composerAttachments).toHaveLength(1);
    expect(host.querySelector('[role="alert"]')?.textContent).toContain("不支持附件或引用");
  });

  it("shows timeout as an unknown outcome, retains the draft and never resends automatically", async () => {
    dawnHandler = async () => { throw new Error("Error invoking remote method 'assistant:request': Error: ASSISTANT_REQUEST_TIMEOUT"); };
    await renderRoute();
    await act(async () => surface!.onComposerChange!("/dawn resume"));
    await act(async () => surface!.onSubmit!());
    await settle();
    await act(async () => buttonByText("确认发送", dialog()!).click());
    await settle(); await settle();
    expect(calls("dawnControl")).toEqual([{ operation: "dawnControl", text: "/dawn resume" }]);
    expect(calls("send")).toHaveLength(0);
    expect(dialog()).toBeNull();
    expect(surface!.composerValue).toBe("/dawn resume");
    expect(surface!.composerDisabled).toBe(false);
    const alert = host.querySelector('[role="alert"]')?.textContent || "";
    expect(alert).toContain("状态不明");
    expect(alert).toContain("不要重发");
    await settle(60);
    expect(calls("dawnControl")).toHaveLength(1);
  });

  it("shows an explicit state-unknown receipt in existing feedback and keeps the draft", async () => {
    dawnHandler = () => ({
      matched: true, ok: false,
      message: "Dawn 变更结果状态不明，请先复查状态（/dawn status），不要重发本次请求。",
      response: { ok: false, revision: 4, mode: "paused", guidance: "", active: null, error: "timeout" },
      stateUnknown: true,
    });
    await renderRoute();
    await act(async () => surface!.onComposerChange!("/dawn return"));
    await act(async () => surface!.onSubmit!());
    await settle();
    await act(async () => buttonByText("确认发送", dialog()!).click());
    await settle(); await settle();
    expect(calls("dawnControl")).toHaveLength(1);
    expect(calls("send")).toHaveLength(0);
    expect(surface!.composerValue).toBe("/dawn return");
    expect(host.querySelector('[role="alert"]')?.textContent).toContain("不要重发本次请求");
  });

  it("rejects malformed /dawn input locally with visible feedback and no model send", async () => {
    await renderRoute();
    await act(async () => surface!.onComposerChange!("/dawn pause extra"));
    await act(async () => surface!.onSubmit!());
    await settle();
    expect(calls("dawnControl")).toHaveLength(0);
    expect(calls("send")).toHaveLength(0);
    expect(dialog()).toBeNull();
    expect(surface!.composerValue).toBe("/dawn pause extra");
    expect(host.querySelector('[role="alert"]')?.textContent).toContain("不接受额外参数");
  });
});
