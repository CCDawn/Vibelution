import { describe, expect, it } from "vitest";

import {
  THOUGHT_BODY_TAIL_MAX_CHARS,
  THOUGHT_BODY_TAIL_MAX_LINES,
  resolveThoughtBodyWindow,
} from "./conversationThoughtText";

function numberedLines(count: number, prefix = "line") {
  return Array.from({ length: count }, (_, index) => `${prefix}-${index}`);
}

describe("resolveThoughtBodyWindow", () => {
  it("keeps short streaming text untouched", () => {
    const text = "第一行\n第二行";
    const window = resolveThoughtBodyWindow(text, { streaming: true });
    expect(window.truncated).toBe(false);
    expect(window.omittedChars).toBe(0);
    expect(window.lines.map((line) => line.text)).toEqual(["第一行", "第二行"]);
  });

  it("bounds a long streaming body to the newest lines", () => {
    const lines = numberedLines(300);
    const window = resolveThoughtBodyWindow(lines.join("\n"), {
      streaming: true,
      maxLines: 20,
      maxChars: 100_000,
    });
    expect(window.truncated).toBe(true);
    expect(window.lines).toHaveLength(20);
    expect(window.lines.map((line) => line.text)).toEqual(lines.slice(-20));
    expect(window.lines[0]?.text).toBe("line-280");
    expect(window.lines[19]?.text).toBe("line-299");
  });

  it("bounds a single overlong streaming line by characters", () => {
    const head = "HEAD_MARKER_";
    const tail = "TAIL_MARKER_END";
    const text = `${head}${"x".repeat(30_000)}${tail}`;
    const window = resolveThoughtBodyWindow(text, { streaming: true });
    expect(window.truncated).toBe(true);
    expect(window.text.length).toBeLessThanOrEqual(THOUGHT_BODY_TAIL_MAX_CHARS);
    expect(window.text.endsWith(tail)).toBe(true);
    expect(window.text.startsWith(head)).toBe(false);
    expect(window.lines).toHaveLength(1);
  });

  it("uses the configured defaults when streaming", () => {
    const lines = numberedLines(THOUGHT_BODY_TAIL_MAX_LINES + 15, "default");
    const window = resolveThoughtBodyWindow(lines.join("\n"), { streaming: true });
    expect(window.truncated).toBe(true);
    expect(window.lines).toHaveLength(THOUGHT_BODY_TAIL_MAX_LINES);
    expect(window.lines[window.lines.length - 1]?.text).toBe(
      `default-${THOUGHT_BODY_TAIL_MAX_LINES + 14}`,
    );
  });

  it("renders the full text once settled", () => {
    const lines = numberedLines(500);
    const text = lines.join("\n");
    const window = resolveThoughtBodyWindow(text, { streaming: false });
    expect(window.truncated).toBe(false);
    expect(window.omittedChars).toBe(0);
    expect(window.text).toBe(text);
    expect(window.lines).toHaveLength(500);
    expect(window.lines[0]?.text).toBe("line-0");
  });

  it("keeps line keys stable across streamed appends", () => {
    const lines = numberedLines(120);
    const first = resolveThoughtBodyWindow(lines.join("\n"), {
      streaming: true,
      maxLines: 20,
      maxChars: 100_000,
    });
    const second = resolveThoughtBodyWindow([...lines, "line-120"].join("\n"), {
      streaming: true,
      maxLines: 20,
      maxChars: 100_000,
    });
    const keyByText = new Map(first.lines.map((line) => [line.text, line.key]));
    const shared = second.lines.filter((line) => keyByText.has(line.text));
    expect(shared.length).toBeGreaterThan(10);
    for (const line of shared) {
      expect(line.key).toBe(keyByText.get(line.text));
    }
  });
});
