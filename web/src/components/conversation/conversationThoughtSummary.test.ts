import { describe, expect, it } from "vitest";

import {
  isThoughtScrollAtBottom,
  resolveThoughtStreamingSummary,
  thoughtScrollDistanceFromBottom,
} from "./conversationThoughtSummary";
import { THOUGHT_SUMMARY_TAIL_MAX_CHARS } from "./conversationThoughtText";

describe("resolveThoughtStreamingSummary", () => {
  it("returns the last non-empty line of a multi-line thought", () => {
    const summary = resolveThoughtStreamingSummary("先看入口。\n中间跳过。\n  最新一句思考。  ");
    expect(summary).toEqual({ key: "2", text: "最新一句思考。" });
  });

  it("skips trailing empty lines produced by streaming whitespace", () => {
    const summary = resolveThoughtStreamingSummary("第一句。\n\n   \n");
    expect(summary).toEqual({ key: "0", text: "第一句。" });
  });

  it("normalizes CRLF line endings before scanning", () => {
    const summary = resolveThoughtStreamingSummary("第一句。\r\n最新一句。\r\n");
    expect(summary).toEqual({ key: "1", text: "最新一句。" });
  });

  it("keeps the single-line thought as-is and trims it", () => {
    expect(resolveThoughtStreamingSummary("  唯一一句。 ")).toEqual({ key: "0", text: "唯一一句。" });
  });

  it("returns null for empty or whitespace-only text", () => {
    expect(resolveThoughtStreamingSummary("")).toBeNull();
    expect(resolveThoughtStreamingSummary("   \n  \n")).toBeNull();
  });

  it("keeps the line key stable so unchanged lines do not re-sync the viewport", () => {
    const first = resolveThoughtStreamingSummary("开头。\n追加前一句。");
    const second = resolveThoughtStreamingSummary("开头。\n追加前一句。更多内容。");
    expect(first?.key).toBe("1");
    expect(second?.key).toBe("1");
    expect(second?.text).toBe("追加前一句。更多内容。");
  });

  it("bounds an overlong single line to the tail window without touching the source", () => {
    const head = "HEAD_MARKER_";
    const tail = "TAIL_MARKER_END";
    const text = `${head}${"中".repeat(4000)}${tail}`;
    const summary = resolveThoughtStreamingSummary(text);
    expect(summary?.key).toBe("0");
    expect(summary?.text.length).toBeLessThanOrEqual(THOUGHT_SUMMARY_TAIL_MAX_CHARS);
    expect(summary?.text.endsWith(tail)).toBe(true);
    expect(summary?.text.startsWith(head)).toBe(false);
    expect(text).toContain(head);
    expect(text.endsWith(tail)).toBe(true);
  });

  it("resolves the source line index for long multi-line thoughts", () => {
    const lines = Array.from({ length: 800 }, (_, index) => `思考行 ${index}`);
    const summary = resolveThoughtStreamingSummary(`${lines.join("\n")}\n\n  \n`);
    expect(summary).toEqual({ key: "799", text: "思考行 799" });
  });

  it("keeps the line key while an overlong line keeps streaming", () => {
    const base = "长".repeat(1200);
    const first = resolveThoughtStreamingSummary(base);
    const second = resolveThoughtStreamingSummary(`${base}继续`);
    const third = resolveThoughtStreamingSummary(`${base}继续\n下一行。`);
    expect(first?.key).toBe("0");
    expect(second?.key).toBe("0");
    expect(second?.text.endsWith("继续")).toBe(true);
    expect(third).toEqual({ key: "1", text: "下一行。" });
  });

  it("reuses the cached result for unchanged text", () => {
    const text = "缓存第一句。\n缓存第二句。";
    const first = resolveThoughtStreamingSummary(text);
    expect(resolveThoughtStreamingSummary(text)).toBe(first);
  });
});

describe("isThoughtScrollAtBottom", () => {
  it("treats exact bottom as following", () => {
    expect(isThoughtScrollAtBottom({ clientHeight: 100, scrollHeight: 400, scrollTop: 300 })).toBe(true);
  });

  it("keeps following within the 2px lock tolerance", () => {
    expect(isThoughtScrollAtBottom({ clientHeight: 100, scrollHeight: 400, scrollTop: 298 })).toBe(true);
  });

  it("stops following once the user scrolls away from the bottom", () => {
    expect(isThoughtScrollAtBottom({ clientHeight: 100, scrollHeight: 400, scrollTop: 297.5 })).toBe(false);
    expect(isThoughtScrollAtBottom({ clientHeight: 100, scrollHeight: 400, scrollTop: 0 })).toBe(false);
  });

  it("returns true when the content never overflows the viewport", () => {
    expect(isThoughtScrollAtBottom({ clientHeight: 200, scrollHeight: 120, scrollTop: 0 })).toBe(true);
  });

  it("never reports a negative distance", () => {
    expect(thoughtScrollDistanceFromBottom({ clientHeight: 400, scrollHeight: 300, scrollTop: 50 })).toBe(0);
  });
});
