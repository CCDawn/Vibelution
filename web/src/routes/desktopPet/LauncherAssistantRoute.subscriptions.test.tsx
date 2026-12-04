// @vitest-environment happy-dom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";
import type { LauncherConversationSubscriptions } from "../../api/launcherAssistant";
import type { ConversationViewProps } from "../../components/conversation/conversationViewTypes";
import { LauncherAssistantEmbeddedRoute } from "./LauncherAssistantRoute";

vi.mock("./DesktopPetCharacter", () => ({ DesktopPetCharacter: () => null }));
vi.mock("../../components/conversation/LazyConversationView", () => ({
  LazyConversationView: (props: ConversationViewProps) => createElement("div", { "data-testid": "native-conversation" }, props.composerPrecedingContent),
}));

const ID = "conversation-" + "a".repeat(64);
const HASH = "b".repeat(64);
const statusReady: LauncherConversationSubscriptions = { state: "ready", active: 2, paused: 1, cancelled: 0,
  waitingIdle: 1, unavailable: 1, unread: 1, total: 1, unreadIds: [ID], hasMoreUnread: false };
const scope = { argumentKeys: ["action", "arguments_json"], assistantConversationPreviewVersion: 1, assistantAction: "conversation_subscribe",
  assistantTargets: { subscription_id: "research", goal: "核验原始产物",
    target: { kind: "native_session", projectId: "project-a", agentId: "worker-a", sessionId: "session-a" } } };

let root: Root;
let queryClient: QueryClient;
let container: HTMLDivElement;
function nativeRequest(argumentSummary: Record<string, unknown>) {
  return { requestId: "native-conversation-approval", sessionId: "pa-session", turnId: "turn-a", agentId: "pa",
    callId: "call-a", toolName: "personal_assistant_manage_tool", approval: "on_request", risk: "high", argumentsHash: HASH,
    argumentSummary, sessionGrantScope: {}, decisionFingerprint: HASH, configRevision: 1, configHash: HASH,
    permissionPreset: "standard", availableDecisions: ["accept", "decline"], createdAt: "2026-12-04T00:00:00Z",
    status: "pending", decision: null, resolvedAt: null };
}
async function settle() {
  await act(async () => { await new Promise(resolve => setTimeout(resolve, 20)); });
}
async function render(options: { summary?: Record<string, unknown>; subscriptions?: LauncherConversationSubscriptions } = {}) {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("fetch", vi.fn(() => { throw new Error("HTTP is forbidden in this window"); }));
  let subscriptions = options.subscriptions;
  let failed = false;
  let approval = options.summary ? nativeRequest(options.summary) : null;
  const invoke = vi.fn(async (request: Record<string, unknown>) => {
    switch (request.operation) {
      case "status": return { assistant: { agentId: "pa", directSessionId: "pa-session", displayName: "助理" },
        ...(subscriptions ? { conversationSubscriptionsVersion: 1, conversations: subscriptions } : {}), settings: {
          ok: true, displayName: "助理", modelId: "model-a",
          preferences: { characterId: "dafeiyu", showStatus: true, showTitles: true, showCompletion: true, idleMessage: "在的。" },
        } };
      case "config": return { language: "zh" };
      case "detail": return { id: "pa-session", agentId: "pa", status: "ready", messages: [] };
      case "dispatches": return { dispatches: [] };
      case "approvals": return approval?.status === "pending" ? [approval] : [];
      case "resolveApproval":
        approval = { ...approval!, status: "accepted", decision: "accept", resolvedAt: "2026-12-04T00:00:01Z" } as typeof approval;
        return approval;
      case "readConversationReports":
        if (failed) throw new Error("ASSISTANT_REQUEST_FAILED");
        if (subscriptions?.state === "ready") subscriptions = { ...subscriptions, unread: 0, unreadIds: [] };
        return { marked: true };
      default: throw new Error("unexpected_operation: " + request.operation);
    }
  });
  vi.stubGlobal("vibelutionLauncherAssistant", { invoke });
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 30_000 } } });
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  await act(async () => root.render(createElement(QueryClientProvider, { client: queryClient }, createElement(LauncherAssistantEmbeddedRoute))));
  await settle();
  await settle();
  return { invoke, setFailure(value: boolean) { failed = value; } };
}
afterEach(async () => {
  await act(async () => root.unmount());
  queryClient.clear();
  container.remove();
  vi.unstubAllGlobals();
});
function button(text: string) {
  return [...container.querySelectorAll("button")].find(item => item.textContent?.includes(text));
}

it("keeps unread on write failure and refreshes only after explicit native confirmation", async () => {
  const { invoke, setFailure } = await render({ subscriptions: statusReady });
  expect(container.textContent).toContain("托管 2 · 暂停 1 · 等你空闲 1 · 待恢复 1 · 未读 1");
  const reads = () => invoke.mock.calls.filter(([value]) => value.operation === "readConversationReports");
  expect(reads()).toEqual([]);
  setFailure(true);
  await act(async () => button("本批标为已读")?.click());
  await settle();
  expect(container.textContent).toContain("未读 1");
  expect(container.querySelector('[role="alert"]')?.textContent).toContain("未能确认标为已读");
  setFailure(false);
  await act(async () => button("本批标为已读")?.click());
  await settle();
  expect(reads()).toEqual([[{ operation: "readConversationReports", eventIds: [ID] }],
    [{ operation: "readConversationReports", eventIds: [ID] }]]);
  expect(container.textContent).toContain("未读 0");
  expect(button("本批标为已读")).toBeUndefined();
});

it("shows an unavailable subscription source without replacing its native chat", async () => {
  await render({ subscriptions: { state: "unavailable" } });
  expect(container.textContent).toContain("托管会话状态暂不可用");
  expect(container.querySelector('[data-testid="native-conversation"]')).not.toBeNull();
  expect(button("本批标为已读")).toBeUndefined();
});

it("keeps the legacy host conversation free of a subscription row", async () => {
  await render();
  expect(container.textContent).not.toContain("托管");
  expect(container.querySelector('[data-testid="native-conversation"]')).not.toBeNull();
});

it("allows the first subscription only with its complete native consent scope", async () => {
  const { invoke } = await render({ summary: scope });
  const preview = container.querySelector("[data-approval-full-preview]");
  for (const value of ["project-a", "worker-a", "session-a", "核验原始产物"]) expect(preview?.textContent).toContain(value);
  expect(button("允许本次")?.disabled).toBe(false);
  await act(async () => button("允许本次")?.click());
  await settle();
  expect(invoke.mock.calls.some(([value]) => value.operation === "resolveApproval"
    && value.requestId === "native-conversation-approval" && value.decision === "accept")).toBe(true);
});

it("blocks approval of an injected target without replacing or resolving the pending native request", async () => {
  const { invoke } = await render({ summary: { ...scope,
    assistantTargets: { ...scope.assistantTargets, target: { ...scope.assistantTargets.target, override: "another-session" } } } });
  const allow = button("允许本次")!;
  expect(allow.disabled).toBe(true);
  expect(container.textContent).toContain("目标范围无法核对");
  expect(container.textContent).not.toContain("another-session");
  await act(async () => {
    allow.click();
    allow.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
  });
  expect(invoke.mock.calls.some(([value]) => value.operation === "resolveApproval")).toBe(false);
});
