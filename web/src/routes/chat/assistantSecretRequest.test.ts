// @vitest-environment happy-dom
import { describe, expect, it } from "vitest";

import type { SessionDetail } from "../../api/types";
import {
  MAX_SECRET_ATTACHMENTS,
  createSecretAttachmentChip,
  isPersonalAssistantSession,
  resolveAssistantSecretRequest,
  resolveVisibleSecretRequest,
  type AssistantSecretRequest,
} from "./assistantSecretRequest";

function toolItem(overrides: Record<string, unknown> = {}) {
  return {
    type: "tool_call",
    id: "item-id",
    itemId: "item-id",
    version: 3,
    sessionId: "session-1",
    turnId: "turn-1",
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
    ...overrides,
  };
}

function assistantMessage(overrides: Record<string, unknown> = {}) {
  return {
    id: "assistant-1",
    timestamp: "2026-11-05T00:00:01Z",
    role: "assistant",
    content: "",
    turnId: "turn-1",
    status: "completed",
    turnItems: [toolItem()],
    ...overrides,
  };
}

function userMessage(overrides: Record<string, unknown> = {}) {
  return {
    id: "user-1",
    timestamp: "2026-11-05T00:00:00Z",
    role: "user",
    content: "帮我配置中转站",
    ...overrides,
  };
}

function detail(messages: unknown[], overrides: Record<string, unknown> = {}): SessionDetail {
  return { id: "session-1", messages, ...overrides } as unknown as SessionDetail;
}

describe("resolveAssistantSecretRequest", () => {
  it("returns the newest secret_request receipt from the latest assistant turn", () => {
    const request = resolveAssistantSecretRequest(detail([
      userMessage(),
      assistantMessage(),
    ]));
    expect(request).toEqual({
      purpose: "连接中转站需要 API 密钥",
      label: "中转站密钥",
      key: "turn-1:item-id",
    });
  });

  it("only inspects the newest assistant turn and its newest tool_call", () => {
    const olderSecret = assistantMessage({
      id: "assistant-old",
      turnId: "turn-old",
      turnItems: [toolItem({ itemId: "old-item" })],
    });
    const latestNonSecret = assistantMessage({
      id: "assistant-new",
      turnId: "turn-new",
      turnItems: [
        toolItem({
          itemId: "new-tool",
          output: JSON.stringify({ ok: true, action: "provider_add", status: "ok" }),
        }),
      ],
    });
    expect(resolveAssistantSecretRequest(detail([userMessage(), olderSecret, latestNonSecret]))).toBeNull();

    const latestSecretWins = assistantMessage({
      id: "assistant-new",
      turnId: "turn-new",
      turnItems: [
        toolItem({
          itemId: "new-tool",
          output: JSON.stringify({ ok: true, action: "secret_request", status: "awaiting_user_attachment", purpose: "新用途" }),
        }),
        { type: "agent_message", itemId: "text-after", text: "请提供" },
      ],
    });
    expect(resolveAssistantSecretRequest(detail([userMessage(), latestSecretWins]))).toEqual({
      purpose: "新用途",
      label: undefined,
      key: "turn-new:new-tool",
    });
  });

  it("stays quiet once a user message follows the latest assistant turn", () => {
    expect(resolveAssistantSecretRequest(detail([
      userMessage(),
      assistantMessage(),
      userMessage({ id: "user-2", content: "已经填好了" }),
    ]))).toBeNull();
  });

  it("returns null for missing turns, missing or malformed receipts, and missing purpose", () => {
    expect(resolveAssistantSecretRequest(null)).toBeNull();
    expect(resolveAssistantSecretRequest(undefined)).toBeNull();
    expect(resolveAssistantSecretRequest(detail([]))).toBeNull();
    expect(resolveAssistantSecretRequest(detail([userMessage()]))).toBeNull();
    expect(resolveAssistantSecretRequest(detail([userMessage(), assistantMessage({ turnItems: [] })]))).toBeNull();
    expect(resolveAssistantSecretRequest(detail([userMessage(), assistantMessage({ turnItems: [toolItem({ output: "{" })] })]))).toBeNull();
    expect(resolveAssistantSecretRequest(detail([userMessage(), assistantMessage({ turnItems: [toolItem({ output: "null" })] })]))).toBeNull();
    expect(resolveAssistantSecretRequest(detail([userMessage(), assistantMessage({ turnItems: [toolItem({
      output: JSON.stringify({ action: "secret_request", status: "done", purpose: "用途" }),
    })] })]))).toBeNull();
    expect(resolveAssistantSecretRequest(detail([userMessage(), assistantMessage({ turnItems: [toolItem({
      output: JSON.stringify({ action: "secret_request", status: "awaiting_user_attachment", purpose: "   " }),
    })] })]))).toBeNull();
    expect(resolveAssistantSecretRequest(detail([userMessage(), assistantMessage({ turnItems: [toolItem({
      output: JSON.stringify({ action: "secret_request", status: "awaiting_user_attachment" }),
    })] })]))).toBeNull();
  });

  it("trims purpose/label, ignores non-string labels, and falls back to item id for the key", () => {
    const request = resolveAssistantSecretRequest(detail([
      userMessage(),
      assistantMessage({
        turnId: "turn-x",
        turnItems: [toolItem({
          itemId: "",
          id: "fallback-id",
          output: JSON.stringify({
            action: "secret_request",
            status: "awaiting_user_attachment",
            purpose: "  配置密钥  ",
            label: "  邮箱密码  ",
          }),
        })],
      }),
    ]));
    expect(request).toEqual({ purpose: "配置密钥", label: "邮箱密码", key: "turn-x:fallback-id" });

    const blankLabel = resolveAssistantSecretRequest(detail([
      userMessage(),
      assistantMessage({ turnItems: [toolItem({
        output: JSON.stringify({
          action: "secret_request",
          status: "awaiting_user_attachment",
          purpose: "配置密钥",
          label: "   ",
        }),
      })] }),
    ]));
    expect(blankLabel).toEqual({ purpose: "配置密钥", label: undefined, key: "turn-1:item-id" });

    const numericLabel = resolveAssistantSecretRequest(detail([
      userMessage(),
      assistantMessage({ turnItems: [toolItem({
        output: JSON.stringify({
          action: "secret_request",
          status: "awaiting_user_attachment",
          purpose: "配置密钥",
          label: 7,
        }),
      })] }),
    ]));
    expect(numericLabel).toEqual({ purpose: "配置密钥", label: undefined, key: "turn-1:item-id" });
  });
});

describe("isPersonalAssistantSession", () => {
  it("recognizes the projected personal_assistant role or Agent metadata profile", () => {
    expect(isPersonalAssistantSession(detail([], { agentRoleKey: "personal_assistant" }))).toBe(true);
    expect(isPersonalAssistantSession(
      detail([], { agentRoleKey: "engineer" }),
      { metadata: { personalAssistantProfile: "personal_assistant_v1" } },
    )).toBe(true);
    expect(isPersonalAssistantSession(
      detail([]),
      { metadata: { personalAssistantProfile: "personal_assistant_v1" } },
    )).toBe(true);
  });

  it("fails closed for ordinary sessions, missing details, and empty profile metadata", () => {
    expect(isPersonalAssistantSession(detail([], { agentRoleKey: "engineer" }))).toBe(false);
    expect(isPersonalAssistantSession(
      detail([]),
      { metadata: { personalAssistantProfile: "" } },
    )).toBe(false);
    expect(isPersonalAssistantSession(
      detail([]),
      { metadata: { virtualHumanCompanion: true } },
    )).toBe(false);
    expect(isPersonalAssistantSession(undefined, {
      metadata: { personalAssistantProfile: "personal_assistant_v1" },
    })).toBe(false);
    expect(isPersonalAssistantSession(null)).toBe(false);
  });
});

describe("secret attachment chip and banner helpers", () => {
  it("builds a masked, already-uploaded secret chip with no preview URL", () => {
    const chip = createSecretAttachmentChip({
      attachmentId: "sec_1234567890abcdef",
      label: "  中转站密钥  ",
      lang: "zh",
      id: "chip-1",
    });
    expect(chip).toMatchObject({
      id: "chip-1",
      filename: "隐私 · 中转站密钥",
      previewUrl: "",
      sizeBytes: 0,
      contentType: "application/octet-stream",
      kind: "secret",
      uploadStatus: "uploaded",
      artifactId: "sec_1234567890abcdef",
    });
    expect(chip.file.name).toBe("隐私 · 中转站密钥");
    expect(chip.file.size).toBe(0);
    expect(chip.file.type).toBe("application/octet-stream");

    const english = createSecretAttachmentChip({
      attachmentId: "sec_1234567890abcdef",
      label: "Relay key",
      lang: "en",
      id: "chip-2",
    });
    expect(english.filename).toBe("Private · Relay key");

    const unnamed = createSecretAttachmentChip({
      attachmentId: "sec_1234567890abcdef",
      lang: "zh",
      id: "chip-3",
    });
    expect(unnamed.filename).toBe("隐私 · 隐私附件");
  });

  it("caps secret chips at four and hides the banner when a chip is staged or the receipt was dismissed", () => {
    expect(MAX_SECRET_ATTACHMENTS).toBe(4);
    const request: AssistantSecretRequest = { purpose: "用途", label: "标签", key: "turn:item" };
    expect(resolveVisibleSecretRequest(request, [], [])).toBe(request);
    expect(resolveVisibleSecretRequest(request, ["turn:item"], [])).toBeNull();
    expect(resolveVisibleSecretRequest(request, ["other"], [{ kind: "secret" }])).toBeNull();
    expect(resolveVisibleSecretRequest(request, [], [{ kind: "image" }])).toBe(request);
    expect(resolveVisibleSecretRequest(null, [], [])).toBeNull();
  });
});
