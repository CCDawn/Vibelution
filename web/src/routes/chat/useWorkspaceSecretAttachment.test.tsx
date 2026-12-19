// @vitest-environment happy-dom
import React, { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { SessionDetail } from "../../api/types";
import type { ChatComposerSecretAttachmentInput } from "./ChatComposerPlusMenu";
import type { ComposerImageAttachment } from "./chatComposerSubmitModel";
import { useWorkspaceSecretAttachmentAdd } from "./useWorkspaceSecretAttachment";

const { uploadSecretMock } = vi.hoisted(() => ({ uploadSecretMock: vi.fn() }));
vi.mock("../../api/chat", () => ({ uploadSessionSecretAttachment: uploadSecretMock }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const PA_DETAIL = { id: "session-a", agentRoleKey: "personal_assistant", messages: [] } as unknown as SessionDetail;
const ORDINARY_DETAIL = { id: "session-a", agentRoleKey: "engineer", messages: [] } as unknown as SessionDetail;
const SECRET_TOKEN = `sec_${"a".repeat(24)}`;
const SECRET_VALUE = "sk-live-secret-XYZ";

let root: Root | null = null;
let container: HTMLDivElement;
let latest: {
  add: (input: ChatComposerSecretAttachmentInput) => Promise<void>;
  trays: Record<string, ComposerImageAttachment[]>;
} | null = null;

type HarnessProps = {
  sessionId: string | null;
  detail: SessionDetail;
  lang?: "zh" | "en";
  initial?: ComposerImageAttachment[];
};

function Harness({ sessionId, detail, lang = "zh", initial = [] }: HarnessProps) {
  const [trays, setTrays] = useState<Record<string, ComposerImageAttachment[]>>(
    () => ({ [sessionId ?? ""]: initial }),
  );
  const activeImageAttachments = sessionId ? trays[sessionId] ?? [] : [];
  const add = useWorkspaceSecretAttachmentAdd({
    activeSessionId: sessionId,
    detail,
    activeSessionAgent: undefined,
    activeImageAttachments,
    setSessionImageAttachments: setTrays,
    lang,
  });
  latest = { add, trays };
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

afterEach(async () => {
  await act(async () => root?.unmount());
  container?.remove();
  root = null;
  latest = null;
  uploadSecretMock.mockReset();
});

describe("workbench secret attachment add action", () => {
  it("stages a privacy chip onto the active PA session only", async () => {
    uploadSecretMock.mockResolvedValueOnce({ attachmentId: SECRET_TOKEN, kind: "user_secret" });
    await mount({ sessionId: "session-a", detail: PA_DETAIL });

    await act(async () => {
      await latest!.add({ value: SECRET_VALUE, label: "  中转站密钥  " });
    });

    expect(uploadSecretMock).toHaveBeenCalledExactlyOnceWith("session-a", SECRET_VALUE, "  中转站密钥  ");
    expect(Object.keys(latest!.trays)).toEqual(["session-a"]);
    expect(latest!.trays["session-a"]).toHaveLength(1);
    expect(latest!.trays["session-a"]![0]).toMatchObject({
      filename: "隐私 · 中转站密钥",
      previewUrl: "",
      sizeBytes: 0,
      contentType: "application/octet-stream",
      kind: "secret",
      uploadStatus: "uploaded",
      artifactId: SECRET_TOKEN,
    });
    expect(latest!.trays["session-a"]![0]!.file.name).toBe("隐私 · 中转站密钥");
    expect(JSON.stringify(latest!.trays)).not.toContain(SECRET_VALUE);
  });

  it("uses the English mask label when the UI language is English", async () => {
    uploadSecretMock.mockResolvedValueOnce({ attachmentId: SECRET_TOKEN, kind: "user_secret" });
    await mount({ sessionId: "session-a", detail: PA_DETAIL, lang: "en" });

    await act(async () => {
      await latest!.add({ value: SECRET_VALUE, label: "Relay key" });
    });

    expect(latest!.trays["session-a"]![0]!.filename).toBe("Private · Relay key");
  });

  it("rejects non-PA sessions without uploading or staging anything", async () => {
    await mount({ sessionId: "session-a", detail: ORDINARY_DETAIL });

    await expect(latest!.add({ value: SECRET_VALUE })).rejects.toThrow("只有个人助理会话可以添加隐私附件。");
    expect(uploadSecretMock).not.toHaveBeenCalled();
    expect(latest!.trays["session-a"]).toEqual([]);
  });

  it("rejects a fifth secret chip with a clear error instead of truncating", async () => {
    const existingSecrets = Array.from({ length: 4 }, (_, index): ComposerImageAttachment => ({
      id: `secret-${index}`,
      file: new File([], `隐私 · 密钥 ${index}`, { type: "application/octet-stream" }),
      filename: `隐私 · 密钥 ${index}`,
      previewUrl: "",
      sizeBytes: 0,
      contentType: "application/octet-stream",
      kind: "secret",
      uploadStatus: "uploaded",
      artifactId: `sec_${String(index).padStart(16, "a")}`,
    }));
    await mount({ sessionId: "session-a", detail: PA_DETAIL, initial: existingSecrets });

    await expect(latest!.add({ value: SECRET_VALUE })).rejects.toThrow("隐私附件最多 4 个，请先移除一个再添加。");
    expect(uploadSecretMock).not.toHaveBeenCalled();
    expect(latest!.trays["session-a"]).toHaveLength(4);
  });

  it("allows a fourth secret chip", async () => {
    uploadSecretMock.mockResolvedValueOnce({ attachmentId: SECRET_TOKEN, kind: "user_secret" });
    const existingSecrets = Array.from({ length: 3 }, (_, index): ComposerImageAttachment => ({
      id: `secret-${index}`,
      file: new File([], `隐私 · 密钥 ${index}`, { type: "application/octet-stream" }),
      filename: `隐私 · 密钥 ${index}`,
      previewUrl: "",
      sizeBytes: 0,
      contentType: "application/octet-stream",
      kind: "secret",
      uploadStatus: "uploaded",
      artifactId: `sec_${String(index).padStart(16, "a")}`,
    }));
    await mount({ sessionId: "session-a", detail: PA_DETAIL, initial: existingSecrets });

    await act(async () => {
      await latest!.add({ value: SECRET_VALUE });
    });

    expect(latest!.trays["session-a"]).toHaveLength(4);
  });

  it("does not insert a chip into the new session when the active session changes mid-upload", async () => {
    let resolveUpload!: (value: { attachmentId: string; kind: "user_secret" }) => void;
    uploadSecretMock.mockImplementationOnce(() => new Promise<{ attachmentId: string; kind: "user_secret" }>((resolve) => {
      resolveUpload = resolve;
    }));
    await mount({ sessionId: "session-a", detail: PA_DETAIL });

    let pending!: Promise<void>;
    await act(async () => {
      pending = latest!.add({ value: SECRET_VALUE });
      await Promise.resolve();
    });
    await act(async () => {
      root!.render(<Harness sessionId="session-b" detail={{ ...PA_DETAIL, id: "session-b" }} />);
    });
    await act(async () => {
      resolveUpload({ attachmentId: SECRET_TOKEN, kind: "user_secret" });
      await pending.catch(() => undefined);
    });

    expect(latest!.trays["session-b"] ?? []).toEqual([]);
    expect(latest!.trays["session-a"] ?? []).toEqual([]);
  });
});
