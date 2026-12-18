import { beforeEach, describe, expect, it, vi } from "vitest";

const mocks = vi.hoisted(() => ({
  strip: vi.fn((text: string) => text.replace(/\[1m/g, "")),
}));

vi.mock("./conversationAnsiSanitize", () => ({
  stripAnsiArtifacts: mocks.strip,
}));

import {
  resetConversationSanitizedTextCacheForTests,
  stripAnsiArtifactsCached,
  stripAnsiArtifactsTrimmedCached,
} from "./conversationSanitizedTextCache";

describe("conversation sanitized text cache", () => {
  beforeEach(() => {
    resetConversationSanitizedTextCacheForTests();
    mocks.strip.mockClear();
  });

  it("reuses the sanitized result for unchanged text", () => {
    const text = "思考[1m片段[0m";
    const first = stripAnsiArtifactsCached(text);
    const second = stripAnsiArtifactsCached(text);
    expect(first).toBe(second);
    expect(first).toBe("思考片段[0m");
    expect(mocks.strip).toHaveBeenCalledTimes(1);
  });

  it("recomputes when the text changes", () => {
    stripAnsiArtifactsCached("第一版");
    const next = stripAnsiArtifactsCached("第二版[1m");
    expect(next).toBe("第二版");
    expect(mocks.strip).toHaveBeenCalledTimes(2);
  });

  it("caches the trimmed variant separately from the full sanitized text", () => {
    const text = "  思考[1m片段  ";
    expect(stripAnsiArtifactsTrimmedCached(text)).toBe("思考片段");
    expect(stripAnsiArtifactsTrimmedCached(text)).toBe("思考片段");
    expect(stripAnsiArtifactsCached(text)).toBe("  思考片段  ");
    expect(mocks.strip).toHaveBeenCalledTimes(1);
  });
});
