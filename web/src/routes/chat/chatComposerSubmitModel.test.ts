import { describe, expect, it, vi } from "vitest";

import {
  applyComposerAttachmentUploadOutcomes,
  buildFileReferencePayload,
  buildKnowledgeBaseReferencePayload,
  buildKnowledgeItemReferencePayload,
  buildMessageReferencePayload,
  clearSessionDraftForSubmittedTurn,
  clearUnsupportedSessionImageAttachments,
  classifyComposerFiles,
  classifyComposerImageFiles,
  composerUploadedArtifactIds,
  failedComposerAttachmentUploads,
  markComposerAttachmentsUploading,
  MAX_COMPOSER_DOCUMENT_BYTES,
  MAX_COMPOSER_IMAGE_BYTES,
  MESSAGE_REFERENCE_TITLE_MAX_CHARS,
  mergeComposerAttachments,
  mergeComposerAttachmentsWithRejections,
  mergeComposerImageAttachments,
  messageReferenceTitle,
  needsComposerAttachmentUpload,
  resolveComposerSubmitGuard,
  restoreSubmittedDraftIfComposerStillEmpty,
  sessionReferenceId,
  uploadComposerAttachmentsSettled,
  type ComposerImageAttachment,
} from "./chatComposerSubmitModel";

const chatApiMocks = vi.hoisted(() => ({
  registerSessionImageAttachmentFromPath: vi.fn(),
  uploadSessionImageAttachment: vi.fn(),
}));

vi.mock("../../api/chat", () => ({
  registerSessionImageAttachmentFromPath: chatApiMocks.registerSessionImageAttachmentFromPath,
  uploadSessionImageAttachment: chatApiMocks.uploadSessionImageAttachment,
}));

describe("chatComposerSubmitModel", () => {
  it("classifies composer image files by type and size", () => {
    const ok = new File([new Uint8Array([1, 2, 3])], "ok.png", { type: "image/png" });
    const badType = new File([new Uint8Array([1])], "bad.gif", { type: "image/gif" });
    const tooBig = new File([new Uint8Array(MAX_COMPOSER_IMAGE_BYTES + 1)], "big.jpg", { type: "image/jpeg" });
    const result = classifyComposerImageFiles([ok, badType, tooBig], {
      createObjectUrl: () => "blob:test",
      nowMs: 1000,
      randomId: () => "abc",
    });
    expect(result.accepted).toHaveLength(1);
    expect(result.accepted[0]?.filename).toBe("ok.png");
    expect(result.accepted[0]?.previewUrl).toBe("blob:test");
    expect(result.rejected).toEqual(["bad.gif", "big.jpg"]);
  });

  it("merges image attachments with a max cap", () => {
    const existing = [
      { id: "1", file: new File([], "a.png"), filename: "a.png", previewUrl: "a", sizeBytes: 1, contentType: "image/png" },
      { id: "2", file: new File([], "b.png"), filename: "b.png", previewUrl: "b", sizeBytes: 1, contentType: "image/png" },
      { id: "3", file: new File([], "c.png"), filename: "c.png", previewUrl: "c", sizeBytes: 1, contentType: "image/png" },
    ];
    const incoming = [
      { id: "4", file: new File([], "d.png"), filename: "d.png", previewUrl: "d", sizeBytes: 1, contentType: "image/png" },
      { id: "5", file: new File([], "e.png"), filename: "e.png", previewUrl: "e", sizeBytes: 1, contentType: "image/png" },
    ];
    expect(mergeComposerImageAttachments(existing, incoming, 4).map((item) => item.id)).toEqual(["1", "2", "3", "4"]);
  });

  it("resolves composer submit guards", () => {
    expect(resolveComposerSubmitGuard({
      composerDisabled: true,
      content: "hi",
      imageAttachmentCount: 0,
      referenceAttachmentCount: 0,
    })).toBe("composer_disabled");
    expect(resolveComposerSubmitGuard({
      composerDisabled: false,
      content: "",
      imageAttachmentCount: 0,
      referenceAttachmentCount: 0,
    })).toBe("empty_content");
    expect(resolveComposerSubmitGuard({
      composerDisabled: false,
      content: "hi",
      imageAttachmentCount: 0,
      referenceAttachmentCount: 0,
    })).toBe("");
    expect(resolveComposerSubmitGuard({
      composerDisabled: false,
      content: "",
      imageAttachmentCount: 1,
      referenceAttachmentCount: 0,
    })).toBe("");
  });

  it("clears drafts on submit and restores only when still empty", () => {
    expect(clearSessionDraftForSubmittedTurn({ s1: "hello" }, "s1")).toEqual({ s1: "" });
    expect(clearSessionDraftForSubmittedTurn({ s1: "" }, "s1")).toEqual({ s1: "" });
    expect(restoreSubmittedDraftIfComposerStillEmpty({ s1: "" }, "s1", "hello")).toEqual({ s1: "hello" });
    expect(restoreSubmittedDraftIfComposerStillEmpty({ s1: "typed" }, "s1", "hello")).toEqual({ s1: "typed" });
  });

  it("classifies composer files into image and document attachments", () => {
    const image = new File([new Uint8Array([1])], "shot.png", { type: "image/png" });
    const csv = new File([new Uint8Array([2])], "run.csv", { type: "text/csv" });
    const noType = new File([new Uint8Array([3])], "notes.md");
    const oversize = new File([new Uint8Array(MAX_COMPOSER_DOCUMENT_BYTES + 1)], "big.json", { type: "application/json" });
    const unsupported = new File([new Uint8Array([5])], "binary.exe", { type: "application/octet-stream" });
    const result = classifyComposerFiles([image, csv, noType, oversize, unsupported], {
      createObjectUrl: () => "blob:test",
      nowMs: 2000,
      randomId: () => "id",
    });
    expect(result.accepted.map((item) => [item.filename, item.kind])).toEqual([
      ["shot.png", "image"],
      ["run.csv", "document"],
      ["notes.md", "document"],
    ]);
    expect(result.rejected).toEqual(["big.json", "binary.exe"]);
  });

  it("attaches resolved local paths to accepted image and document attachments", () => {
    const image = new File([new Uint8Array([1])], "shot.png", { type: "image/png" });
    const doc = new File([new Uint8Array([2])], "run.csv", { type: "text/csv" });
    const result = classifyComposerFiles([image, doc], {
      createObjectUrl: () => "blob:test",
      nowMs: 2000,
      randomId: () => "id",
      resolveLocalPath: (file) => (file === image ? "C:\\pics\\shot.png" : null),
    });
    expect(result.accepted).toHaveLength(2);
    expect(result.accepted[0]?.kind).toBe("image");
    expect(result.accepted[0]?.localPath).toBe("C:\\pics\\shot.png");
    expect(result.accepted[1]?.kind).toBe("document");
    // Clipboard-style files resolve to null and keep the in-memory upload path.
    expect(result.accepted[1]?.localPath).toBeUndefined();
  });

  it("keeps attachments without a local path when resolution is unavailable or fails", () => {
    const image = new File([new Uint8Array([1])], "shot.png", { type: "image/png" });
    const baseOptions = { createObjectUrl: () => "blob:test", nowMs: 2000, randomId: () => "id" };
    expect(
      classifyComposerImageFiles([image], baseOptions).accepted[0]?.localPath,
    ).toBeUndefined();
    expect(
      classifyComposerImageFiles([image], {
        ...baseOptions,
        resolveLocalPath: () => "   ",
      }).accepted[0]?.localPath,
    ).toBeUndefined();
    expect(
      classifyComposerImageFiles([image], {
        ...baseOptions,
        resolveLocalPath: () => {
          throw new Error("bridge failure");
        },
      }).accepted[0]?.localPath,
    ).toBeUndefined();
    expect(
      classifyComposerImageFiles([image], {
        ...baseOptions,
        resolveLocalPath: () => "C:\\pics\\shot.png",
      }).accepted[0]?.localPath,
    ).toBe("C:\\pics\\shot.png");
  });

  it("merges composer attachments with per-kind caps", () => {
    const make = (id: string, kind: "image" | "document") => ({
      id,
      file: new File([], id),
      filename: id,
      previewUrl: id,
      sizeBytes: 1,
      contentType: kind === "image" ? "image/png" : "text/plain",
      kind,
    });
    const existing = [make("img-1", "image"), make("doc-1", "document")];
    const incoming = [make("img-2", "image"), make("doc-2", "document"), make("img-3", "image")];
    const merged = mergeComposerAttachments(existing, incoming, { maxTotal: 8, maxImages: 4, maxDocuments: 4 });
    expect(merged.map((item) => item.id)).toEqual(["img-1", "doc-1", "img-2", "doc-2", "img-3"]);
    const overImages = mergeComposerAttachments(
      [make("i1", "image"), make("i2", "image"), make("i3", "image"), make("i4", "image")],
      [make("i5", "image"), make("d9", "document")],
      { maxTotal: 8, maxImages: 4, maxDocuments: 4 },
    );
    // the newest image that breaks the per-image cap is dropped; docs always stay
    expect(overImages.map((item) => item.id)).toEqual(["i1", "i2", "i3", "i4", "d9"]);
  });

  it("removes unsupported images from the active session only and preserves its documents", () => {
    const originalRevoke = Object.getOwnPropertyDescriptor(URL, "revokeObjectURL");
    const revoke = vi.fn();
    Object.defineProperty(URL, "revokeObjectURL", { configurable: true, value: revoke });
    try {
      const image = {
        id: "image-1",
        file: new File(["image"], "image.png", { type: "image/png" }),
        filename: "image.png",
        previewUrl: "blob:image",
        sizeBytes: 5,
        contentType: "image/png",
        kind: "image" as const,
      };
      const document = {
        id: "document-1",
        file: new File(["text"], "notes.md", { type: "text/markdown" }),
        filename: "notes.md",
        previewUrl: "blob:document",
        sizeBytes: 4,
        contentType: "text/markdown",
        kind: "document" as const,
      };
      const previousSessionImage = {
        ...image,
        id: "previous-image",
        previewUrl: "blob:previous-image",
      };
      const current = { session: [image, document], "previous-session": [previousSessionImage] };
      const next = clearUnsupportedSessionImageAttachments(current, "session");

      expect(next.session).toEqual([document]);
      expect(next["previous-session"]).toEqual([previousSessionImage]);
      expect(revoke).toHaveBeenCalledExactlyOnceWith("blob:image");
      expect(revoke).not.toHaveBeenCalledWith("blob:document");
      expect(revoke).not.toHaveBeenCalledWith("blob:previous-image");
    } finally {
      if (originalRevoke) Object.defineProperty(URL, "revokeObjectURL", originalRevoke);
      else Reflect.deleteProperty(URL, "revokeObjectURL");
    }
  });

  it("enforces the document cap and reports rejected attachments in order", () => {
    const make = (id: string, kind: "image" | "document") => ({
      id,
      file: new File([], id),
      filename: id,
      previewUrl: id,
      sizeBytes: 1,
      contentType: kind === "image" ? "image/png" : "text/plain",
      kind,
    });
    const result = mergeComposerAttachmentsWithRejections(
      [make("doc-1", "document"), make("img-1", "image")],
      [make("doc-2", "document"), make("doc-3", "document"), make("img-2", "image")],
      { maxTotal: 8, maxImages: 4, maxDocuments: 2 },
    );
    expect(result.attachments.map((item) => item.id)).toEqual(["doc-1", "img-1", "doc-2", "img-2"]);
    expect(result.rejected.map((item) => item.filename)).toEqual(["doc-3"]);
    const overExisting = mergeComposerAttachmentsWithRejections(
      [make("old-1", "document"), make("old-2", "document"), make("old-3", "document")],
      [make("new-image", "image")],
      { maxDocuments: 2 },
    );
    expect(overExisting.attachments.map((item) => item.id)).toEqual(["old-1", "old-2", "new-image"]);
    expect(overExisting.rejected.map((item) => item.id)).toEqual(["old-3"]);
  });

  it("builds knowledge and file reference payloads", () => {
    expect(buildKnowledgeBaseReferencePayload(" kb1 ", "Lab KB")).toEqual({
      referenceId: "knowledge-base:kb1",
      kind: "knowledge_base",
      knowledgeBaseId: "kb1",
      title: "Lab KB",
      createdAt: expect.any(String),
    });
    expect(buildKnowledgeItemReferencePayload("kb1", " item9 ", "Protocol").referenceId).toBe("knowledge-item:item9");
    expect(buildFileReferencePayload("user-doc-1.csv", "run.csv")).toEqual({
      referenceId: "file:user-doc-1.csv",
      kind: "file",
      artifactId: "user-doc-1.csv",
      title: "run.csv",
      createdAt: expect.any(String),
    });
  });

  it("builds structured message reference payloads with the locked contract shape", () => {
    expect(buildMessageReferencePayload({
      sourceSessionId: " session-1 ",
      sourceMessageId: " message-9 ",
      quote: "被引用的原文",
    })).toEqual({
      referenceId: "message:message-9",
      kind: "message",
      sourceSessionId: "session-1",
      sourceMessageId: "message-9",
      quote: "被引用的原文",
      title: "被引用的原文",
      createdAt: expect.any(String),
    });
  });

  it("defaults message reference titles to a single-line 60-character quote prefix", () => {
    const multiline = "第一行\n第二行  第三行";
    expect(messageReferenceTitle(multiline)).toBe("第一行 第二行 第三行");
    expect(messageReferenceTitle("").length).toBe(0);
    const long = Array.from({ length: MESSAGE_REFERENCE_TITLE_MAX_CHARS + 10 }, (_, i) => String(i % 10)).join("");
    expect(messageReferenceTitle(long)).toHaveLength(MESSAGE_REFERENCE_TITLE_MAX_CHARS);
    // An explicit title always wins over the quote-derived default.
    expect(buildMessageReferencePayload({
      sourceSessionId: "session-1",
      sourceMessageId: "message-9",
      quote: multiline,
      title: " 自定义标题 ",
    }).title).toBe("自定义标题");
    // Newlines never leak into the default title.
    expect(buildMessageReferencePayload({
      sourceSessionId: "session-1",
      sourceMessageId: "message-9",
      quote: multiline,
    }).title).not.toContain("\n");
  });

  it("resolves session reference ids", () => {
    expect(sessionReferenceId({ referenceId: "session:abc", kind: "session", sessionId: "abc" })).toBe("session:abc");
    expect(sessionReferenceId({ kind: "session", sessionId: "abc" } as never)).toBe("abc");
  });
});

describe("composer attachment upload statuses", () => {
  const makeAttachment = (id: string, overrides: Partial<ComposerImageAttachment> = {}): ComposerImageAttachment => ({
    id,
    file: new File([new Uint8Array([1])], `${id}.png`, { type: "image/png" }),
    filename: `${id}.png`,
    previewUrl: `blob:${id}`,
    sizeBytes: 1,
    contentType: "image/png",
    kind: "image",
    ...overrides,
  });

  it("treats only uploaded chips with an artifact as reusable", () => {
    expect(needsComposerAttachmentUpload(makeAttachment("a"))).toBe(true);
    expect(needsComposerAttachmentUpload(makeAttachment("a", { uploadStatus: "failed" }))).toBe(true);
    expect(needsComposerAttachmentUpload(makeAttachment("a", { uploadStatus: "uploaded" }))).toBe(true);
    expect(needsComposerAttachmentUpload(makeAttachment("a", { uploadStatus: "uploaded", artifactId: "art-1" }))).toBe(false);
  });

  it("marks uploading, optionally restricted to the retry target ids", () => {
    const tray = [
      makeAttachment("keep", { uploadStatus: "uploaded", artifactId: "art-keep" }),
      makeAttachment("failed", { uploadStatus: "failed" }),
      makeAttachment("fresh"),
    ];
    const retryMarked = markComposerAttachmentsUploading(tray, new Set(["failed"]));
    expect(retryMarked.map((attachment) => attachment.uploadStatus)).toEqual(
      ["uploaded", "uploading", undefined],
    );
    expect(retryMarked[1]?.id).toBe("failed");
    // Upload path marks every not-yet-uploaded chip.
    const allMarked = markComposerAttachmentsUploading(tray);
    expect(allMarked.map((attachment) => attachment.uploadStatus)).toEqual(
      ["uploaded", "uploading", "uploading"],
    );
    // Already-uploading chips stay untouched (idempotent retry clicks).
    const uploading = [makeAttachment("x", { uploadStatus: "uploading" })];
    expect(markComposerAttachmentsUploading(uploading, new Set(["x"]))[0]?.uploadStatus).toBe("uploading");
  });

  it("never re-uploads privacy chips and counts them outside image/document capacity", async () => {
    const secretChip: ComposerImageAttachment = {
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
    chatApiMocks.uploadSessionImageAttachment.mockReset();
    expect(needsComposerAttachmentUpload(secretChip)).toBe(false);
    // Even a malformed secret chip without upload status never reaches the ordinary endpoint.
    expect(needsComposerAttachmentUpload({ ...secretChip, uploadStatus: undefined, artifactId: undefined })).toBe(false);
    const outcomes = await uploadComposerAttachmentsSettled("session-1", [secretChip]);
    expect(outcomes).toEqual([{ id: "secret-1", status: "uploaded", artifactId: "sec_1234567890abcdef" }]);
    expect(chatApiMocks.uploadSessionImageAttachment).not.toHaveBeenCalled();
    expect(markComposerAttachmentsUploading([secretChip])).toEqual([secretChip]);

    const image = makeAttachment("img");
    const merged = mergeComposerAttachmentsWithRejections(
      [secretChip, { ...secretChip, id: "secret-2" }, { ...secretChip, id: "secret-3" }, { ...secretChip, id: "secret-4" }],
      [image],
    );
    expect(merged.attachments.map((item) => item.id)).toEqual(["secret-1", "secret-2", "secret-3", "secret-4", "img"]);
    expect(merged.rejected).toEqual([]);
  });

  it("lists failed chips as the retry surface", () => {
    const tray = [
      makeAttachment("ok", { uploadStatus: "uploaded", artifactId: "art-1" }),
      makeAttachment("bad-1", { uploadStatus: "failed" }),
      makeAttachment("bad-2", { uploadStatus: "failed" }),
    ];
    expect(failedComposerAttachmentUploads(tray).map((attachment) => attachment.id)).toEqual(["bad-1", "bad-2"]);
  });

  it("settles uploads per attachment instead of failing the whole batch", async () => {
    chatApiMocks.uploadSessionImageAttachment.mockImplementation((_sessionId: string, init: { filename: string }) =>
      init.filename === "bad.png"
        ? Promise.reject(new Error("disk full"))
        : Promise.resolve({ artifactId: `artifact-${init.filename}` }),
    );
    const tray = [makeAttachment("good"), makeAttachment("bad-2", { filename: "bad.png" })];
    const outcomes = await uploadComposerAttachmentsSettled("session-1", tray);
    expect(outcomes).toEqual([
      { id: "good", status: "uploaded", artifactId: "artifact-good.png" },
      { id: "bad-2", status: "failed", error: expect.any(Error) },
    ]);
  });

  it("counts fulfilled uploads without an artifactId as failed", async () => {
    chatApiMocks.uploadSessionImageAttachment.mockResolvedValue({ artifactId: "" });
    const outcomes = await uploadComposerAttachmentsSettled("session-1", [makeAttachment("a")]);
    expect(outcomes[0]?.status).toBe("failed");
  });

  it("applies outcomes back onto the tray and keeps uploaded ids in tray order", () => {
    const tray = [
      makeAttachment("a", { uploadStatus: "uploading" }),
      makeAttachment("b", { uploadStatus: "uploaded", artifactId: "artifact-b" }),
      makeAttachment("c", { uploadStatus: "uploading" }),
    ];
    const next = applyComposerAttachmentUploadOutcomes(tray, [
      { id: "c", status: "uploaded", artifactId: "artifact-c" },
      { id: "a", status: "failed", error: new Error("boom") },
    ]);
    expect(next.map((attachment) => attachment.uploadStatus)).toEqual(["failed", "uploaded", "uploaded"]);
    expect(next[1]?.artifactId).toBe("artifact-b");
    expect(composerUploadedArtifactIds(next)).toEqual(["artifact-b", "artifact-c"]);
  });
});
