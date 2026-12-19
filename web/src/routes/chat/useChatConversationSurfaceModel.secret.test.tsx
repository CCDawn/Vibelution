// @vitest-environment happy-dom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { AgentInstance, SessionDetail } from "../../api/types";
import type { ChatComposerSecretAttachmentInput } from "./ChatComposerPlusMenu";
import type { ComposerImageAttachment } from "./chatComposerSubmitModel";
import {
  useChatConversationSurfaceModel,
  type ChatConversationSurfaceModel,
  type ChatConversationSurfaceModelInput,
} from "./useChatConversationSurfaceModel";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const SECRET_VALUE = "sk-live-secret-XYZ";

function secretRequestMessage(turnId = "turn-1", itemId = "item-1") {
  return {
    id: `assistant-${turnId}`,
    timestamp: "2026-11-05T00:00:01Z",
    role: "assistant",
    content: "",
    turnId,
    status: "completed",
    turnItems: [
      {
        type: "tool_call",
        id: itemId,
        itemId,
        version: 3,
        sessionId: "session-a",
        turnId,
        status: "completed",
        revision: 1,
        sequence: 1,
        callId: "call-1",
        toolName: "personal_assistant_manage_tool",
        output: JSON.stringify({
          ok: true,
          action: "secret_request",
          status: "awaiting_user_attachment",
          purpose: "连接中转站需要 API 密钥",
          label: "中转站密钥",
        }),
      },
    ],
  };
}

function detailWith(messages: unknown[], overrides: Record<string, unknown> = {}): SessionDetail {
  return {
    id: "session-a",
    title: "会话",
    currentPhase: "ready",
    messages,
    ...overrides,
  } as unknown as SessionDetail;
}

const PA_DETAIL = detailWith([secretRequestMessage()], { agentRoleKey: "personal_assistant" });
const ORDINARY_DETAIL = detailWith([secretRequestMessage()], { agentRoleKey: "engineer" });

type HarnessProps = {
  detail: SessionDetail;
  activeSessionId?: string;
  activeSessionAgent?: AgentInstance | null;
  activeImageAttachments?: ComposerImageAttachment[];
  handleAddSecretAttachment?: (input: ChatComposerSecretAttachmentInput) => Promise<void>;
};

let root: Root | null = null;
let container: HTMLDivElement;
let latestModel: ChatConversationSurfaceModel | null = null;

function Harness({
  detail,
  activeSessionId,
  activeSessionAgent,
  activeImageAttachments,
  handleAddSecretAttachment,
}: HarnessProps) {
  latestModel = useChatConversationSurfaceModel({
    activeSessionId: activeSessionId ?? detail.id,
    activeSessionAgent,
    activeImageAttachments,
    handleAddSecretAttachment,
    detail,
    lang: "zh",
    t: (key: string) => key,
    sessionsById: new Map(),
    agentPermissionPresetMutation: { isPending: false },
    loadEarlierSessionMessagesMutation: { isPending: false },
    regenerateMutation: { isPending: false },
    switchHeadMutation: { isPending: false },
    composerFocusRequest: { sessionId: activeSessionId ?? detail.id, signal: "" },
    companionConversationComposer: { attachmentInputDisabled: false },
    financeSurface: false,
    verifiedCompanionMode: false,
  } as unknown as ChatConversationSurfaceModelInput);
  return null;
}

async function mount(props: HarnessProps) {
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  await act(async () => {
    root!.render(<Harness {...props} />);
  });
}

async function rerender(props: HarnessProps) {
  await act(async () => {
    root!.render(<Harness {...props} />);
  });
}

function menuProps(): Record<string, unknown> {
  const control = latestModel?.composerChrome.composerLeadingControl;
  if (!React.isValidElement(control)) {
    throw new Error("plus menu control missing");
  }
  return control.props as Record<string, unknown>;
}

afterEach(async () => {
  await act(async () => root?.unmount());
  container?.remove();
  root = null;
  latestModel = null;
});

describe("workbench surface model secret request wiring", () => {
  it("wires secret props for a personal_assistant role session and leaves ordinary sessions untouched", async () => {
    const handleAddSecretAttachment = vi.fn(async () => {});
    await mount({ detail: PA_DETAIL, handleAddSecretAttachment });

    expect(menuProps().onAttachSecret).toBeTypeOf("function");
    expect(menuProps().onSecretRequestDismiss).toBeTypeOf("function");
    expect(menuProps().secretRequest).toEqual({
      purpose: "连接中转站需要 API 密钥",
      label: "中转站密钥",
    });

    await rerender({ detail: ORDINARY_DETAIL, handleAddSecretAttachment });
    const ordinaryProps = menuProps();
    expect("onAttachSecret" in ordinaryProps).toBe(false);
    expect("onSecretRequestDismiss" in ordinaryProps).toBe(false);
    expect("secretRequest" in ordinaryProps).toBe(false);
  });

  it("also recognizes the PA Agent metadata profile and fails closed without a handler", async () => {
    const handleAddSecretAttachment = vi.fn(async () => {});
    const agent = {
      agentId: "agent-pa",
      metadata: { personalAssistantProfile: "personal_assistant_v1" },
    } as unknown as AgentInstance;
    await mount({
      detail: detailWith([secretRequestMessage()], { agentRoleKey: "engineer" }),
      activeSessionAgent: agent,
      handleAddSecretAttachment,
    });
    expect(menuProps().secretRequest).toEqual({
      purpose: "连接中转站需要 API 密钥",
      label: "中转站密钥",
    });

    await rerender({
      detail: detailWith([secretRequestMessage()], { agentRoleKey: "engineer" }),
      activeSessionAgent: { agentId: "agent-plain", metadata: {} } as unknown as AgentInstance,
      handleAddSecretAttachment,
    });
    expect("onAttachSecret" in menuProps()).toBe(false);

    await rerender({ detail: PA_DETAIL, handleAddSecretAttachment: undefined });
    expect("onAttachSecret" in menuProps()).toBe(false);
  });

  it("hides the banner while a secret chip is already staged", async () => {
    const chip: ComposerImageAttachment = {
      id: "secret-1",
      file: new File([], "隐私 · 中转站密钥", { type: "application/octet-stream" }),
      filename: "隐私 · 中转站密钥",
      previewUrl: "",
      sizeBytes: 0,
      contentType: "application/octet-stream",
      kind: "secret",
      uploadStatus: "uploaded",
      artifactId: "sec_1234567890abcdef",
    };
    await mount({
      detail: PA_DETAIL,
      activeImageAttachments: [chip],
      handleAddSecretAttachment: vi.fn(async () => {}),
    });
    expect(menuProps().onAttachSecret).toBeTypeOf("function");
    expect(menuProps().secretRequest).toBeNull();
  });

  it("keeps an ignored receipt quiet, re-arms on a newer receipt, and resets per session", async () => {
    await mount({ detail: PA_DETAIL, handleAddSecretAttachment: vi.fn(async () => {}) });
    const dismiss = menuProps().onSecretRequestDismiss as () => void;
    await act(async () => {
      dismiss();
    });
    expect(menuProps().secretRequest).toBeNull();

    // Readback re-renders with the same detail keep the exact receipt quiet.
    await rerender({ detail: PA_DETAIL, handleAddSecretAttachment: vi.fn(async () => {}) });
    expect(menuProps().secretRequest).toBeNull();

    // A newer request receipt has a new key and re-arms the banner.
    const newerDetail = detailWith([secretRequestMessage("turn-2", "item-2")], { agentRoleKey: "personal_assistant" });
    await rerender({ detail: newerDetail, handleAddSecretAttachment: vi.fn(async () => {}) });
    expect(menuProps().secretRequest).toEqual({
      purpose: "连接中转站需要 API 密钥",
      label: "中转站密钥",
    });

    // Switching sessions drops the per-session dismissal memory.
    await act(async () => {
      (menuProps().onSecretRequestDismiss as () => void)();
    });
    expect(menuProps().secretRequest).toBeNull();
    await rerender({
      detail: newerDetail,
      activeSessionId: "session-b",
      handleAddSecretAttachment: vi.fn(async () => {}),
    });
    expect(menuProps().secretRequest).toEqual({
      purpose: "连接中转站需要 API 密钥",
      label: "中转站密钥",
    });
  });

  it("retires the current request after a successful add", async () => {
    const handleAddSecretAttachment = vi.fn(async () => {});
    await mount({ detail: PA_DETAIL, handleAddSecretAttachment });
    const onAttachSecret = menuProps().onAttachSecret as (input: ChatComposerSecretAttachmentInput) => Promise<void>;
    await act(async () => {
      await onAttachSecret({ value: SECRET_VALUE, label: "中转站密钥" });
    });
    expect(handleAddSecretAttachment).toHaveBeenCalledExactlyOnceWith({
      value: SECRET_VALUE,
      label: "中转站密钥",
    });
    expect(menuProps().secretRequest).toBeNull();
  });

  it("keeps the current request visible when the add fails", async () => {
    const rejecting = vi.fn(async () => {
      throw new Error("暂存失败");
    });
    await mount({ detail: PA_DETAIL, handleAddSecretAttachment: rejecting });
    const retryAttach = menuProps().onAttachSecret as (input: ChatComposerSecretAttachmentInput) => Promise<void>;
    await expect(retryAttach({ value: SECRET_VALUE })).rejects.toThrow("暂存失败");
    expect(menuProps().secretRequest).toEqual({
      purpose: "连接中转站需要 API 密钥",
      label: "中转站密钥",
    });
  });
});
