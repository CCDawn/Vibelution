// @vitest-environment happy-dom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  useChatToolApprovalBridge,
  type UseChatToolApprovalBridgeParams,
} from "./useChatToolApprovalBridge";
import type { SessionExternalToolApprovalPreview } from "../../api/chat";
import type { SessionToolApprovalRequest } from "../../api/types";

const { fetchExternalPreviewMock } = vi.hoisted(() => ({
  fetchExternalPreviewMock: vi.fn(),
}));

vi.mock("../../api/chat", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api/chat")>();
  return {
    ...actual,
    fetchSessionToolApprovalExternalPreview: fetchExternalPreviewMock,
  };
});

vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);

let container: HTMLDivElement | null = null;
let root: Root | null = null;

afterEach(async () => {
  if (root && container) {
    await act(async () => root!.unmount());
  }
  container?.remove();
  container = null;
  root = null;
  fetchExternalPreviewMock.mockReset();
  vi.clearAllMocks();
});

function approvalRequest(overrides: Partial<SessionToolApprovalRequest>): SessionToolApprovalRequest {
  return {
    requestId: "req-1",
    sessionId: "session-a",
    turnId: "turn-a",
    agentId: "agent-a",
    callId: "call-1",
    toolName: "exec_command",
    approval: "on_request",
    risk: "execute",
    argumentsHash: "hash",
    argumentSummary: {},
    sessionGrantScope: { kind: "shell_command_family", family: "pytest" },
    decisionFingerprint: "decision-a",
    configRevision: 3,
    configHash: "config-hash-a",
    permissionPreset: "request_approval",
    availableDecisions: ["accept", "acceptForSession", "acceptForSessionTool", "acceptAlways", "decline", "cancel"],
    createdAt: "2026-01-01T00:00:00Z",
    status: "pending",
    decision: null,
    resolvedAt: null,
    ...overrides,
  };
}

function externalRequest(overrides: Partial<SessionToolApprovalRequest> = {}): SessionToolApprovalRequest {
  return approvalRequest({
    approval: "on_request",
    externalTaskApproval: true,
    availableDecisions: [
      "accept",
      "acceptForSession",
      "acceptForSessionTool",
      "acceptWithActionWindow",
      "acceptAlways",
      "decline",
      "cancel",
    ],
    assistantActionWindow: {
      eligible: true,
      remainingSeconds: 0,
      durationSeconds: 14400,
      activeWindows: [],
    },
    ...overrides,
  });
}

function externalPreview(request: SessionToolApprovalRequest): SessionExternalToolApprovalPreview {
  return {
    taskId: "eat-task-1",
    sessionId: request.sessionId,
    agentId: request.agentId,
    requestId: request.requestId,
    turnId: request.turnId,
    callId: request.callId,
    toolName: request.toolName,
    revision: "a".repeat(64),
    approval: request.approval,
    risk: request.risk,
    permissionPreset: request.permissionPreset,
    decisionFingerprint: request.decisionFingerprint,
    configRevision: request.configRevision,
    configHash: request.configHash,
    argumentsJson: '{"command":"echo ready","value":9007199254740993}',
    executionArgumentsJson: '{"command":"echo ready","value":9007199254740993,"timeoutSeconds":30}',
  };
}

type RecordedMutations = {
  sessionDecisions: Array<{ requestId: string; decision: string }>;
  externalDecisions: Array<{ requestId: string; decision: string; expectedRevision: string }>;
  trustCalls: Array<{ sessionId: string; requestId: string }>;
};

function mountBridge(
  request: SessionToolApprovalRequest | null,
  options: { lang?: "zh" | "en" } = {},
) {
  const recorded: RecordedMutations = {
    sessionDecisions: [],
    externalDecisions: [],
    trustCalls: [],
  };
  const params: UseChatToolApprovalBridgeParams = {
    detail: null,
    sessionToolApprovals: request ? [request] : undefined,
    activeSessionId: "session-a",
    lang: options.lang ?? "zh",
    resolveSessionToolApprovalMutation: {
      isPending: false,
      mutate: (variables) => {
        recorded.sessionDecisions.push({
          requestId: variables.request.requestId,
          decision: variables.decision,
        });
      },
    },
    resolveExternalSessionToolApprovalMutation: {
      isPending: false,
      mutate: (variables) => {
        recorded.externalDecisions.push({
          requestId: variables.request.requestId,
          decision: variables.decision,
          expectedRevision: variables.expectedRevision,
        });
      },
    },
    resolveToolApprovalMutation: {
      isPending: false,
      mutate: () => undefined,
    },
    trustDevelopmentToolsMutation: {
      isPending: false,
      mutate: (variables) => {
        recorded.trustCalls.push(variables);
      },
    },
  };
  let bridge: ReturnType<typeof useChatToolApprovalBridge> | null = null;
  function Harness() {
    bridge = useChatToolApprovalBridge(params);
    return null;
  }
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container!);
  act(() => {
    root!.render(<Harness />);
  });
  return { getBridge: () => bridge!, recorded };
}

async function flush() {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 0));
  });
}

describe("useChatToolApprovalBridge always-tier mapping (A2b/b3)", () => {
  it("maps the A button to acceptForSessionTool for shell tools and drops the duplicate button", () => {
    const request = approvalRequest({ toolName: "exec_command" });
    const { getBridge, recorded } = mountBridge(request);
    const approval = getBridge().toolApproval!;
    expect(approval.onApproveForSession).toBeTypeOf("function");
    act(() => approval.onApproveForSession!());
    expect(recorded.sessionDecisions).toEqual([
      { requestId: "req-1", decision: "acceptForSessionTool" },
    ]);
    // The A button already performs the tool-session action; no duplicate.
    expect(approval.onApproveForSessionTool).toBeUndefined();
    // b3: the one-click bundle is offered and posts the pending identity.
    act(() => approval.onApproveForDevelopmentBundle!());
    expect(recorded.trustCalls).toEqual([{ sessionId: "session-a", requestId: "req-1" }]);
  });

  it("keeps the durable acceptAlways decision for web_fetch", () => {
    const request = approvalRequest({
      toolName: "web_fetch_tool",
      risk: "network",
      sessionGrantScope: { kind: "exact_arguments", argumentsHash: "hash" },
      availableDecisions: ["accept", "acceptForSession", "acceptAlways", "decline", "cancel"],
    });
    const { getBridge, recorded } = mountBridge(request);
    const approval = getBridge().toolApproval!;
    act(() => approval.onApproveForSession!());
    expect(recorded.sessionDecisions).toEqual([
      { requestId: "req-1", decision: "acceptAlways" },
    ]);
    // Network risk: neither the tool-level grant nor the dev bundle.
    expect(approval.onApproveForSessionTool).toBeUndefined();
    expect(approval.onApproveForDevelopmentBundle).toBeUndefined();
  });

  it("falls back to the same-scope session tier when the tool-level grant is red-lined", () => {
    const request = approvalRequest({
      toolName: "exec_command",
      risk: "network",
      availableDecisions: ["accept", "acceptForSession", "acceptAlways", "decline", "cancel"],
    });
    const { getBridge, recorded } = mountBridge(request);
    const approval = getBridge().toolApproval!;
    act(() => approval.onApproveForSession!());
    expect(recorded.sessionDecisions).toEqual([
      { requestId: "req-1", decision: "acceptForSession" },
    ]);
    expect(approval.onApproveForDevelopmentBundle).toBeUndefined();
  });

  it("offers no always-tier or bundle for always-pinned requests", () => {
    const request = approvalRequest({
      toolName: "personal_assistant_computer_action_tool",
      approval: "always",
      risk: "destructive",
      availableDecisions: ["accept", "decline", "cancel"],
    });
    const { getBridge, recorded } = mountBridge(request);
    const approval = getBridge().toolApproval!;
    expect(approval.onApproveForSession).toBeUndefined();
    expect(approval.onApproveForSessionTool).toBeUndefined();
    expect(approval.onApproveForDevelopmentBundle).toBeUndefined();
    act(() => approval.onApprove());
    expect(recorded.sessionDecisions).toEqual([{ requestId: "req-1", decision: "accept" }]);
  });

  it("keeps every desktop step visible without requesting an external preview", async () => {
    const request = approvalRequest({
      toolName: "desktop_control_tool",
      argumentSummary: { desktop: { action: "browser", window: "Page",
        steps: [{ action: "set_value", element: "Search", chars: 7 }, { action: "click", element: "GO" }] } },
    });
    const { getBridge } = mountBridge(request);
    await flush();
    expect(getBridge().toolApproval!.fullActionPreview).toBe(true);
    expect(getBridge().toolApproval!.actionPreview).toContain("GO");
    expect(fetchExternalPreviewMock).not.toHaveBeenCalled();
  });

  it("leaves ordinary approvals unchanged and never loads a bound external preview", async () => {
    const request = approvalRequest({ toolName: "exec_command" });
    const { getBridge, recorded } = mountBridge(request);
    await flush();
    const approval = getBridge().toolApproval!;
    expect(fetchExternalPreviewMock).not.toHaveBeenCalled();
    expect(approval.approveDisabled).toBe(false);
    expect(approval.fullActionPreview).toBe(false);
    act(() => approval.onApprove());
    expect(recorded.sessionDecisions).toEqual([{ requestId: "req-1", decision: "accept" }]);
    expect(recorded.externalDecisions).toEqual([]);
  });
});

describe("useChatToolApprovalBridge external task bound approvals", () => {
  it("loads the bound preview before enabling approval, shows full arguments, and sends the verified revision", async () => {
    const request = externalRequest();
    fetchExternalPreviewMock.mockResolvedValueOnce(externalPreview(request));
    const { getBridge, recorded } = mountBridge(request);
    expect(getBridge().toolApproval?.approveDisabled).toBe(true);
    expect(getBridge().toolApproval?.approvalNotice).toContain("正在读取");

    await flush();
    const approval = getBridge().toolApproval!;
    expect(fetchExternalPreviewMock).toHaveBeenCalledWith(request);
    expect(approval.approveDisabled).toBe(false);
    expect(approval.approvalNotice).toContain("外部任务");
    expect(approval.approvalNotice).toContain("完整原始参数");
    expect(approval.fullActionPreview).toBe(true);
    expect(approval.actionPreview).toContain("完整原始参数");
    expect(approval.actionPreview).toContain("9007199254740993");
    expect(approval.actionPreview).toContain("完整执行参数");
    expect(approval.actionPreview).toContain("timeoutSeconds");
    expect(approval.onApproveForSession).toBeUndefined();
    expect(approval.onApproveForSessionTool).toBeUndefined();
    expect(approval.onApproveForDevelopmentBundle).toBeUndefined();
    expect(approval.onApproveWithActionWindow).toBeUndefined();

    act(() => approval.onApprove());
    expect(recorded.sessionDecisions).toEqual([]);
    expect(recorded.externalDecisions).toEqual([{
      requestId: "req-1",
      decision: "accept",
      expectedRevision: "a".repeat(64),
    }]);
    act(() => approval.onReject());
    expect(recorded.externalDecisions).toEqual([
      { requestId: "req-1", decision: "accept", expectedRevision: "a".repeat(64) },
      { requestId: "req-1", decision: "decline", expectedRevision: "a".repeat(64) },
    ]);
  });

  it("keeps approval disabled with the failure reason while decline stays available", async () => {
    const request = externalRequest();
    fetchExternalPreviewMock.mockRejectedValue(new Error("preview unavailable"));
    const { getBridge, recorded } = mountBridge(request);
    await flush();
    const approval = getBridge().toolApproval!;
    expect(approval.approveDisabled).toBe(true);
    expect(approval.approvalNotice).toContain("preview unavailable");
    expect(approval.approvalNotice).toContain("拒绝");
    expect(approval.actionPreview).not.toContain("完整原始参数");
    expect(approval.onReject).toBeTypeOf("function");

    act(() => approval.onApprove());
    expect(recorded.externalDecisions).toEqual([]);
    expect(recorded.sessionDecisions).toEqual([]);
    act(() => approval.onReject());
    expect(recorded.sessionDecisions).toEqual([
      { requestId: "req-1", decision: "decline" },
    ]);
  });
});

describe("useChatToolApprovalBridge invalid assistant arguments", () => {
  it.each(["zh", "en"] as const)(
    "disables approval and every approve tier while keeping decline (%s)",
    (lang) => {
      const request = approvalRequest({
        toolName: "personal_assistant_manage_tool",
        approval: "on_request",
        risk: "write",
        argumentSummary: {
          assistantAction: "session_create",
          assistantArgumentsInvalid: true,
        },
        availableDecisions: [
          "accept",
          "acceptForSession",
          "acceptForSessionTool",
          "acceptWithActionWindow",
          "acceptAlways",
          "decline",
          "cancel",
        ],
        assistantActionWindow: {
          eligible: true,
          remainingSeconds: 0,
          durationSeconds: 14400,
          activeWindows: [],
        },
      });
      const { getBridge, recorded } = mountBridge(request, { lang });
      const approval = getBridge().toolApproval!;
      expect(approval.approveDisabled).toBe(true);
      expect(approval.approvalNotice).toContain(lang === "zh" ? "参数无法核对" : "cannot be verified");
      expect(approval.approvalNotice).toContain(lang === "zh" ? "拒绝" : "Decline");
      expect(approval.actionPreview).toContain(lang === "zh" ? "参数无法核对" : "Arguments cannot be verified");
      expect(approval.onApproveForSession).toBeUndefined();
      expect(approval.onApproveForSessionTool).toBeUndefined();
      expect(approval.onApproveDevelopmentBundle).toBeUndefined();
      expect(approval.onApproveWithActionWindow).toBeUndefined();

      act(() => {
        approval.onApprove();
        approval.onApproveForSession?.();
        approval.onApproveForSessionTool?.();
        approval.onApproveWithActionWindow?.();
        approval.onApproveForDevelopmentBundle?.();
      });
      expect(recorded.sessionDecisions).toEqual([]);
      expect(recorded.externalDecisions).toEqual([]);
      expect(recorded.trustCalls).toEqual([]);
      expect(approval.onReject).toBeTypeOf("function");
      act(() => approval.onReject());
      expect(recorded.sessionDecisions).toEqual([
        { requestId: "req-1", decision: "decline" },
      ]);
    },
  );
});
