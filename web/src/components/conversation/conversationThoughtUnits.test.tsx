// @vitest-environment happy-dom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import { VuiProvider } from "../vui";
import {
  ThoughtScrollBody,
  ThoughtStreamingSummary,
} from "./conversationThoughtUnits";
import {
  THOUGHT_BODY_TAIL_MAX_LINES,
  THOUGHT_SUMMARY_TAIL_MAX_CHARS,
} from "./conversationThoughtText";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

describe("thought rendering units", () => {
  let root: Root | null = null;
  let container: HTMLDivElement | null = null;

  afterEach(async () => {
    if (root) {
      await act(async () => root?.unmount());
    }
    container?.remove();
    root = null;
    container = null;
    vi.unstubAllGlobals();
  });

  it("keeps only a bounded tail in the streaming summary and reuses one ResizeObserver", async () => {
    let observersCreated = 0;
    class TestResizeObserver {
      constructor(_callback: ResizeObserverCallback) {
        observersCreated += 1;
      }
      observe() {}
      unobserve() {}
      disconnect() {}
    }
    vi.stubGlobal("ResizeObserver", TestResizeObserver);
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);

    const head = "HEAD_MARKER_";
    const tail = "TAIL_MARKER_END";
    const first = `${head}${"中".repeat(4000)}`;
    const second = `${first}继续`;
    const renderSummary = async (text: string) => {
      await act(async () => {
        root?.render(<ThoughtStreamingSummary text={text} />);
      });
    };
    await renderSummary(first);
    const firstSummary = container.querySelector('[data-thought-streaming-summary="true"]');
    expect(firstSummary?.textContent?.length).toBeLessThanOrEqual(THOUGHT_SUMMARY_TAIL_MAX_CHARS);
    expect(firstSummary?.textContent).toBe(first.slice(-THOUGHT_SUMMARY_TAIL_MAX_CHARS));
    expect(observersCreated).toBe(1);

    await renderSummary(second);
    expect(observersCreated).toBe(1);
    expect(container.querySelector('[data-thought-streaming-summary="true"]')?.textContent)
      .toBe(second.slice(-THOUGHT_SUMMARY_TAIL_MAX_CHARS));

    const withTail = `${second}${tail}`;
    await renderSummary(withTail);
    expect(observersCreated).toBe(1);
    const summary = container.querySelector('[data-thought-streaming-summary="true"]');
    expect(summary?.textContent?.endsWith(tail)).toBe(true);
    expect(summary?.textContent?.startsWith(head)).toBe(false);
  });

  it("bounds the expanded live body and reveals full text on request or settle", async () => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    const lines = Array.from({ length: 250 }, (_, index) => `思考行 ${index}`);
    const fullText = lines.join("\n");
    const renderBody = async (streaming: boolean, text: string) => {
      await act(async () => {
        root?.render(
          <VuiProvider>
            <ThoughtScrollBody text={text} streaming={streaming} />
          </VuiProvider>,
        );
      });
    };

    await renderBody(true, fullText);
    let body = container.querySelector<HTMLElement>('[data-thought-scroll-body="true"]');
    expect(body?.getAttribute("data-thought-body-truncated")).toBe("true");
    expect(body?.textContent).not.toContain("思考行 0");
    expect(body?.textContent).toContain("思考行 249");
    expect(body?.querySelectorAll("span").length).toBeLessThanOrEqual(THOUGHT_BODY_TAIL_MAX_LINES);
    expect(container.querySelector('[data-thought-body-tail-hint="true"]')).toBeTruthy();

    const showFull = container.querySelector<HTMLButtonElement>('[data-thought-body-show-full="true"]');
    await act(async () => {
      showFull?.click();
    });
    body = container.querySelector<HTMLElement>('[data-thought-scroll-body="true"]');
    expect(body?.getAttribute("data-thought-body-truncated")).toBeNull();
    expect(body?.textContent).toContain("思考行 0");
    expect(body?.textContent).toContain("思考行 249");

    await renderBody(false, fullText);
    body = container.querySelector<HTMLElement>('[data-thought-scroll-body="true"]');
    expect(body?.getAttribute("data-thought-body-truncated")).toBeNull();
    expect(body?.querySelectorAll("span").length).toBe(250);
    expect(body?.textContent).toContain("思考行 0");
    expect(body?.textContent).toContain("思考行 249");
  });
});
