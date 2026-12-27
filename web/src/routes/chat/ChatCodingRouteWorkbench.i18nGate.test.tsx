/** @vitest-environment happy-dom */
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  CHAT_I18N_LOAD_TIMEOUT_MS,
  ChatCodingRouteWorkbenchI18nGate,
} from "./ChatCodingRouteWorkbenchI18nGate";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | undefined;
let host: HTMLDivElement | undefined;

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  vi.useRealTimers();
  host?.remove();
  host = undefined;
});

describe("ChatCodingRouteWorkbenchI18nGate", () => {
  it("keeps raw translation keys behind the Chat loading shell while copies load", () => {
    for (const [lang, expectedLabel] of [
      ["zh", "正在打开对话工作台"],
      ["en", "Opening chat workspace"],
    ] as const) {
      const markup = renderToStaticMarkup(
        <ChatCodingRouteWorkbenchI18nGate
          lang={lang}
          state="loading"
          onRetry={() => {}}
        />,
      );
      expect(markup).toContain('data-route-loading="chat"');
      expect(markup).toContain(expectedLabel);
      expect(markup).not.toContain('data-chat-i18n-state="error"');
      expect(markup).not.toContain("sessionStarterHeading");
      expect(markup).not.toContain("messageInputPlaceholder");
    }
  });

  it("shows a localized retryable failure instead of raw keys", () => {
    const zhMarkup = renderToStaticMarkup(
      <ChatCodingRouteWorkbenchI18nGate
        lang="zh"
        state="error"
        onRetry={() => {}}
      />,
    );
    expect(zhMarkup).toContain("对话界面加载失败");
    expect(zhMarkup).toContain('data-chat-i18n-state="error"');
    expect(zhMarkup).toContain("重试");
    expect(zhMarkup).not.toMatch(/sessionStarterHeading|messageInputPlaceholder/);

    const enMarkup = renderToStaticMarkup(
      <ChatCodingRouteWorkbenchI18nGate
        lang="en"
        state="error"
        onRetry={() => {}}
      />,
    );
    expect(enMarkup).toContain("Failed to load chat interface");
    expect(enMarkup).toContain('data-chat-i18n-state="error"');
    expect(enMarkup).toContain("Retry");
    expect(enMarkup).not.toMatch(/sessionStarterHeading|messageInputPlaceholder/);
  });

  it("renders nothing once the dictionaries are ready", () => {
    expect(renderToStaticMarkup(
      <ChatCodingRouteWorkbenchI18nGate lang="zh" state="ready" onRetry={() => {}} />,
    )).toBe("");
  });

  it("reloads the document on explicit action when the dictionary stays pending", async () => {
    vi.useFakeTimers();
    const retry = vi.fn();
    const reload = vi.spyOn(window.location, "reload").mockImplementation(() => {});
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(
        <ChatCodingRouteWorkbenchI18nGate
          lang="en"
          state="loading"
          onRetry={retry}
        />,
      );
    });

    expect(host.querySelector('[data-route-loading="chat"]')).not.toBeNull();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(CHAT_I18N_LOAD_TIMEOUT_MS);
    });
    expect(host.querySelector('[data-chat-i18n-state="error"]')).not.toBeNull();
    expect(host.textContent).toContain("Loading timed out. Reload the page to try again.");
    expect(host.textContent).not.toMatch(/sessionStarterHeading|messageInputPlaceholder/);
    expect(host.querySelector('[data-route-loading="chat"]')).toBeNull();

    const button = host.querySelector<HTMLButtonElement>("button");
    expect(button?.textContent).toBe("Reload page");
    expect(button?.disabled).toBe(false);
    await act(async () => {
      button!.click();
    });
    expect(reload).toHaveBeenCalledTimes(1);
    expect(retry).not.toHaveBeenCalled();
    reload.mockRestore();
  });
});
