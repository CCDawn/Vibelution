/** @vitest-environment happy-dom */
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import { VuiProvider } from "../VuiProvider";
import { VToastProvider, useVToast, type VToastApi } from "./VToast";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | null = null;
let host: HTMLDivElement | null = null;

afterEach(async () => {
  vi.useRealTimers();
  if (root) {
    await act(async () => {
      root?.unmount();
    });
  }
  host?.remove();
  root = null;
  host = null;
  document.body.querySelectorAll('[data-vui="toast-viewport"]').forEach((node) => node.remove());
});

async function mount(element: React.ReactElement): Promise<HTMLDivElement> {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => {
    root?.render(element);
  });
  return host;
}

function createApiRef() {
  return { current: null as VToastApi | null };
}

describe("VToastProvider", () => {
  it("renders tones with status/alert semantics and dismisses automatically", async () => {
    vi.useFakeTimers();
    const apiRef = createApiRef();
    function Capture() {
      apiRef.current = useVToast();
      return null;
    }
    await mount(
      <VToastProvider closeLabel="关闭提示">
        <Capture />
      </VToastProvider>,
    );
    expect(apiRef.current).not.toBeNull();

    await act(async () => {
      apiRef.current?.toast("复制失败", { tone: "danger" });
    });
    const danger = document.body.querySelector<HTMLElement>('[data-vui="toast"]');
    expect(danger).not.toBeNull();
    expect(danger!.getAttribute("role")).toBe("alert");
    expect(danger!.getAttribute("aria-live")).toBe("assertive");
    expect(danger!.getAttribute("aria-atomic")).toBe("true");
    expect(danger!.textContent).toContain("复制失败");
    const closeButton = danger!.querySelector('[data-slot="toast-close"]');
    expect(closeButton).not.toBeNull();
    expect(closeButton!.getAttribute("aria-label")).toBe("关闭提示");

    await act(async () => {
      apiRef.current?.toast("已复制", { tone: "success" });
    });
    const toasts = document.body.querySelectorAll<HTMLElement>('[data-vui="toast"]');
    expect(toasts).toHaveLength(2);
    const success = toasts[1]!;
    expect(success.getAttribute("role")).toBe("status");
    expect(success.getAttribute("aria-live")).toBe("polite");

    await act(async () => {
      vi.advanceTimersByTime(3999);
    });
    expect(document.body.querySelectorAll('[data-vui="toast"]')).toHaveLength(2);
    await act(async () => {
      vi.advanceTimersByTime(1);
    });
    expect(document.body.querySelectorAll('[data-vui="toast"]')).toHaveLength(0);
  });

  it("supports manual close and caps the visible queue", async () => {
    const apiRef = createApiRef();
    function Capture() {
      apiRef.current = useVToast();
      return null;
    }
    await mount(
      <VToastProvider maxVisible={3} closeLabel="关闭">
        <Capture />
      </VToastProvider>,
    );

    await act(async () => {
      apiRef.current?.toast("first", { durationMs: 0 });
      apiRef.current?.toast("second", { durationMs: 0 });
      apiRef.current?.toast("third", { durationMs: 0 });
      apiRef.current?.toast("fourth", { durationMs: 0 });
    });
    const toasts = [...document.body.querySelectorAll<HTMLElement>('[data-vui="toast"]')];
    expect(toasts).toHaveLength(3);
    expect(toasts.map((toast) => toast.textContent)).toEqual([
      expect.stringContaining("second"),
      expect.stringContaining("third"),
      expect.stringContaining("fourth"),
    ]);

    await act(async () => {
      toasts[0]!.querySelector<HTMLButtonElement>('[data-slot="toast-close"]')!.click();
    });
    expect(document.body.querySelectorAll('[data-vui="toast"]')).toHaveLength(2);
    expect(document.body.textContent).not.toContain("second");

    await act(async () => {
      apiRef.current?.dismiss();
    });
    expect(document.body.querySelectorAll('[data-vui="toast"]')).toHaveLength(0);
  });

  it("is a safe no-op without a provider", async () => {
    const apiRef = createApiRef();
    function Capture() {
      apiRef.current = useVToast();
      return null;
    }
    await mount(<Capture />);
    expect(apiRef.current).not.toBeNull();
    expect(apiRef.current!.toast("ignored")).toBeNull();
    expect(() => apiRef.current!.dismiss("missing")).not.toThrow();
    expect(document.body.querySelector('[data-vui="toast"]')).toBeNull();
  });

  it("is mounted by VuiProvider and portals a themed viewport above dialogs", async () => {
    const apiRef = createApiRef();
    function Capture() {
      apiRef.current = useVToast();
      return null;
    }
    await mount(
      <VuiProvider>
        <Capture />
      </VuiProvider>,
    );
    expect(apiRef.current).not.toBeNull();
    await act(async () => {
      apiRef.current?.toast("来自根 Provider", { durationMs: 0 });
    });

    const viewport = document.body.querySelector<HTMLElement>('[data-vui="toast-viewport"]');
    expect(viewport).not.toBeNull();
    expect(viewport!.getAttribute("data-vui-provider")).toBe("shadcn");
    expect(viewport!.className).toContain("z-[120]");
    expect(viewport!.className).toContain("fixed");
    const toast = viewport!.querySelector<HTMLElement>('[data-vui="toast"]');
    expect(toast).not.toBeNull();
    expect(toast!.className).toContain("bg-[var(--vui-surface-panel)]");
    expect(toast!.className).toContain("border-vui-border-subtle");
    const message = toast!.querySelector('[data-slot="toast-message"]');
    expect(message).not.toBeNull();
    expect(message!.className).toContain("text-vui-sm");
  });
});
