/** @vitest-environment happy-dom */
import { QueryClient } from "@tanstack/react-query";
import { afterEach, describe, expect, it, vi } from "vitest";
import { queryKeys } from "../../api/queryKeys";
import type { SessionDetail } from "../../api/types";
import { appendOptimisticUserMessage } from "../chatSessionState";
import { createSubmittedAttachmentPreviews } from "./chatSubmittedAttachmentPreviews";

afterEach(() => vi.restoreAllMocks());

describe("submitted attachment preview leases", () => {
  it("keeps previews through unrelated updates and releases them when the session cache is removed", () => {
    const client = new QueryClient();
    client.setQueryData(queryKeys.session("s1"), { id: "s1", messages: [] });
    const revoke = vi.spyOn(URL, "revokeObjectURL");
    const file = new File(["bytes"], "image.png", { type: "image/png" });
    const attachments = createSubmittedAttachmentPreviews(client, "s1", "submit-1", [{ id: "a1", file, filename: file.name, previewUrl: "blob:composer", contentType: file.type, sizeBytes: file.size, kind: "image" }]);
    client.setQueryData<SessionDetail>(queryKeys.session("s1"), (detail) => appendOptimisticUserMessage(detail, { sessionId: "s1", clientSubmissionId: "submit-1", content: "", attachments }));
    client.setQueryData(queryKeys.session("s2"), { id: "s2", messages: [] });
    client.removeQueries({ queryKey: queryKeys.session("s2") });
    expect(revoke).not.toHaveBeenCalledWith(attachments[0].url);
    client.removeQueries({ queryKey: queryKeys.session("s1") });
    expect(revoke).toHaveBeenCalledExactlyOnceWith(attachments[0].url);
    client.clear();
  });

  it("keeps privacy chips as masked references without minting object URLs", () => {
    const client = new QueryClient();
    client.setQueryData(queryKeys.session("s1"), { id: "s1", messages: [] });
    const create = vi.spyOn(URL, "createObjectURL");
    const token = `sec_${"a".repeat(24)}`;
    const attachments = createSubmittedAttachmentPreviews(client, "s1", "submit-2", [{
      id: "secret-1",
      file: new File([], "隐私 · 中转站密钥", { type: "application/octet-stream" }),
      filename: "隐私 · 中转站密钥",
      previewUrl: "",
      contentType: "application/octet-stream",
      sizeBytes: 0,
      kind: "secret",
      uploadStatus: "uploaded",
      artifactId: token,
    }]);

    expect(create).not.toHaveBeenCalled();
    expect(attachments).toEqual([{
      artifactId: token,
      filename: "隐私 · 中转站密钥",
      url: "",
      imageUrl: "",
      downloadUrl: "",
      contentType: "application/octet-stream",
      sizeBytes: 0,
      kind: "user_secret",
      status: "ready",
    }]);
    client.clear();
  });
});
