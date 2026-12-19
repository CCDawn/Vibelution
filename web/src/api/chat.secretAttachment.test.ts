import { beforeEach, describe, expect, it, vi } from "vitest";

import { uploadSessionSecretAttachment } from "./chat";

const { fetchJsonMock } = vi.hoisted(() => ({ fetchJsonMock: vi.fn() }));
vi.mock("./client", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./client")>();
  return { ...actual, fetchJson: fetchJsonMock };
});

const TOKEN = `sec_${"a".repeat(24)}`;
const SECRET_VALUE = "sk-live-secret-XYZ";

beforeEach(() => {
  fetchJsonMock.mockReset();
});

describe("session secret attachment API", () => {
  it("posts only {value} when no label is given", async () => {
    fetchJsonMock.mockResolvedValueOnce({ attachmentId: TOKEN, kind: "user_secret" });

    await expect(uploadSessionSecretAttachment("sess/1", SECRET_VALUE)).resolves.toEqual({
      attachmentId: TOKEN,
      kind: "user_secret",
    });
    expect(fetchJsonMock).toHaveBeenCalledExactlyOnceWith(
      "/api/sessions/sess%2F1/attachments/secret",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ value: SECRET_VALUE }),
      },
    );
  });

  it("posts {value,label} with a trimmed label and returns the normalized label", async () => {
    fetchJsonMock.mockResolvedValueOnce({
      attachmentId: TOKEN,
      kind: "user_secret",
      label: "中转站密钥",
    });

    await expect(uploadSessionSecretAttachment("session-1", SECRET_VALUE, "  中转站密钥  ")).resolves.toEqual({
      attachmentId: TOKEN,
      kind: "user_secret",
      label: "中转站密钥",
    });
    expect(fetchJsonMock).toHaveBeenCalledExactlyOnceWith(
      "/api/sessions/session-1/attachments/secret",
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ value: SECRET_VALUE, label: "中转站密钥" }),
      },
    );
  });

  it("omits a whitespace-only label", async () => {
    fetchJsonMock.mockResolvedValueOnce({ attachmentId: TOKEN, kind: "user_secret" });

    await uploadSessionSecretAttachment("session-1", SECRET_VALUE, "   ");

    expect(JSON.parse(String((fetchJsonMock.mock.calls[0]?.[1] as RequestInit).body))).toEqual({
      value: SECRET_VALUE,
    });
  });

  it.each([
    ["missing session", "", SECRET_VALUE, undefined, "会话标识无效。"],
    ["blank value", "session-1", "   ", undefined, "请粘贴隐私内容后再提交。"],
    ["oversize value", "session-1", `${SECRET_VALUE}${"x".repeat(8192)}`, undefined, "隐私内容过长。"],
    ["oversize label", "session-1", SECRET_VALUE, "x".repeat(121), "显示名无效。"],
    ["newline label", "session-1", SECRET_VALUE, "bad\nlabel", "显示名无效。"],
    ["nul label", "session-1", SECRET_VALUE, "bad\u0000label", "显示名无效。"],
    ["del label", "session-1", SECRET_VALUE, "bad\u007flabel", "显示名无效。"],
  ])("rejects invalid input locally without calling the server (%s)", async (_name, sessionId, value, label, message) => {
    const error = await uploadSessionSecretAttachment(sessionId, value, label).catch((raised: unknown) => raised);
    expect(error).toBeInstanceOf(Error);
    expect((error as Error).message).toBe(message);
    expect((error as Error).message).not.toContain(SECRET_VALUE);
    expect(fetchJsonMock).not.toHaveBeenCalled();
  });

  it.each([
    ["null", null],
    ["array", []],
    ["missing kind", { attachmentId: TOKEN }],
    ["missing attachment id", { kind: "user_secret" }],
    ["extra field", { attachmentId: TOKEN, kind: "user_secret", extra: 1 }],
    ["wrong kind", { attachmentId: TOKEN, kind: "user_image" }],
    ["short token", { attachmentId: "sec_short", kind: "user_secret" }],
    ["long token", { attachmentId: `sec_${"a".repeat(65)}`, kind: "user_secret" }],
    ["wrong prefix", { attachmentId: `user-${TOKEN}`, kind: "user_secret" }],
    ["invalid token char", { attachmentId: `sec_${"a".repeat(15)}!`, kind: "user_secret" }],
    ["newline token", { attachmentId: `${TOKEN}\n`, kind: "user_secret" }],
    ["non-string label", { attachmentId: TOKEN, kind: "user_secret", label: 7 }],
    ["oversize label", { attachmentId: TOKEN, kind: "user_secret", label: "x".repeat(121) }],
    ["control label", { attachmentId: TOKEN, kind: "user_secret", label: "bad\u0000label" }],
  ])("rejects malformed responses without echoing the value (%s)", async (_name, response) => {
    fetchJsonMock.mockResolvedValueOnce(response);
    const error = await uploadSessionSecretAttachment("session-1", SECRET_VALUE).catch((raised: unknown) => raised);
    expect(error).toBeInstanceOf(Error);
    expect((error as Error).message).toBe("隐私附件暂存响应无效。");
    expect((error as Error).message).not.toContain(SECRET_VALUE);
  });

  it("accepts exact two-key and three-key confirmations", async () => {
    for (const response of [
      { attachmentId: TOKEN, kind: "user_secret" },
      { attachmentId: TOKEN, kind: "user_secret", label: "中转站密钥" },
    ]) {
      fetchJsonMock.mockResolvedValueOnce(response);
      await expect(uploadSessionSecretAttachment("session-1", SECRET_VALUE)).resolves.toEqual(response);
    }
  });

  it("wraps transport/server failures in a generic message that never contains the value", async () => {
    fetchJsonMock.mockRejectedValueOnce(new Error(`server echoed ${SECRET_VALUE}`));

    const error = await uploadSessionSecretAttachment("session-1", SECRET_VALUE).catch((raised: unknown) => raised);

    expect(error).toBeInstanceOf(Error);
    expect((error as Error).message).toBe("隐私附件暂存失败，请重试。");
    expect((error as Error).message).not.toContain(SECRET_VALUE);
  });
});
