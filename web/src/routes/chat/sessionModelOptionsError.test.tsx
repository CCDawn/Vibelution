/** @vitest-environment happy-dom */
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { FetchJsonHttpError } from "../../api/client";
import { SessionModelOptionsRecoveryNotice } from "./SessionModelOptionsRecoveryNotice";
import { describeSessionModelOptionsError } from "./sessionModelOptionsError";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const unboundDetail = "当前会话的 Agent 尚未绑定对话模型。";

function unboundError(detail = unboundDetail) {
  return new FetchJsonHttpError(detail, {
    status: 422,
    details: { detail },
  });
}

describe("describeSessionModelOptionsError", () => {
  it("recognizes only the exact unbound-model 422 detail and localizes both languages", () => {
    const error = unboundError();
    const zh = describeSessionModelOptionsError(error, "zh");
    expect(zh).toMatchObject({
      kind: "unbound_model",
      retryable: false,
      status: 422,
      title: "尚未绑定对话模型",
      actionLabel: "前往模型配置",
    });
    expect(zh.message).toContain("选择并保存主模型");
    expect(zh.message).toContain("草稿会保留");

    const en = describeSessionModelOptionsError(error, "en");
    expect(en).toMatchObject({
      kind: "unbound_model",
      retryable: false,
      status: 422,
      title: "No dialogue model bound",
      actionLabel: "Open model settings",
    });
    expect(en.message).toContain("current draft will be kept");
    expect(en.message).not.toContain("Could not load");
  });

  it("does not turn another 422 or a near-match detail into an unbound model", () => {
    const otherDetail = "当前 Agent 绑定的模型不在模型库中：ghost。";
    const other = describeSessionModelOptionsError(unboundError(otherDetail), "zh");
    expect(other).toMatchObject({
      kind: "request_rejected",
      retryable: false,
      status: 422,
      detail: otherDetail,
      title: "模型选项请求被拒绝",
      message: otherDetail,
      actionLabel: "",
    });

    const nearMatch = describeSessionModelOptionsError(
      unboundError("当前会话的 Agent 尚未绑定对话模型，但查询参数无效。"),
      "zh",
    );
    expect(nearMatch.kind).toBe("request_rejected");
    expect(nearMatch.retryable).toBe(false);

    const structured = describeSessionModelOptionsError(
      new FetchJsonHttpError("Validation failed", {
        status: 422,
        details: { detail: { message: "model field is invalid" } },
      }),
      "en",
    );
    expect(structured).toMatchObject({
      kind: "request_rejected",
      retryable: false,
      detail: "model field is invalid",
      title: "Model options request rejected",
    });
  });

  it("keeps retries for transport and transient failures only", () => {
    const unavailable = describeSessionModelOptionsError(
      new FetchJsonHttpError("Service unavailable", { status: 503, details: { detail: "upstream down" } }),
      "zh",
    );
    expect(unavailable).toMatchObject({
      kind: "unavailable",
      retryable: true,
      status: 503,
      title: "模型选项读取失败",
      message: "无法从服务端读取模型选项，请重试。",
      actionLabel: "重试读取",
    });

    const network = describeSessionModelOptionsError(new TypeError("Failed to fetch"), "en");
    expect(network).toMatchObject({
      kind: "unavailable",
      retryable: true,
      status: null,
      title: "Could not read model options",
      actionLabel: "Retry",
    });

    const rateLimited = describeSessionModelOptionsError(
      new FetchJsonHttpError("Too many requests", { status: 429 }),
      "en",
    );
    expect(rateLimited).toMatchObject({ kind: "unavailable", retryable: true, status: 429 });

    const forbidden = describeSessionModelOptionsError(
      new FetchJsonHttpError("Forbidden", { status: 403, details: { detail: "Access denied" } }),
      "zh",
    );
    expect(forbidden).toMatchObject({
      kind: "request_rejected",
      retryable: false,
      detail: "Access denied",
    });
  });
});

async function renderNotice(
  error: ReturnType<typeof describeSessionModelOptionsError>,
  props: { configHref?: string; onRetry?: () => void } = {},
) {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  await act(async () => {
    root.render(
      <MemoryRouter>
        <SessionModelOptionsRecoveryNotice error={error} {...props} />
      </MemoryRouter>,
    );
  });
  return { host, root };
}

describe("SessionModelOptionsRecoveryNotice", () => {
  it("offers model configuration, not retry, for an unbound Agent", async () => {
    const { host, root } = await renderNotice(
      describeSessionModelOptionsError(unboundError(), "zh"),
      { configHref: "/agents?pane=config&agent=agent-a&configSection=models" },
    );
    try {
      const link = host.querySelector<HTMLAnchorElement>("a");
      expect(link?.textContent).toBe("前往模型配置");
      expect(link?.getAttribute("href")).toBe("/agents?pane=config&agent=agent-a&configSection=models");
      expect(host.querySelectorAll("button")).toHaveLength(0);
      expect(host.textContent).not.toContain("模型选项读取失败");
      expect(host.querySelector('[data-kind="unbound_model"]')).not.toBeNull();
    } finally {
      await act(async () => root.unmount());
      host.remove();
    }
  });

  it("shows the real rejection detail without retry", async () => {
    const detail = "当前 Agent 绑定的模型不在模型库中：ghost。";
    const { host, root } = await renderNotice(
      describeSessionModelOptionsError(unboundError(detail), "zh"),
      { onRetry: vi.fn() },
    );
    try {
      expect(host.textContent).toContain("模型选项请求被拒绝");
      expect(host.textContent).toContain(detail);
      expect(host.textContent).not.toContain("尚未绑定对话模型");
      expect(host.querySelectorAll("button, a")).toHaveLength(0);
    } finally {
      await act(async () => root.unmount());
      host.remove();
    }
  });

  it("keeps retry available for a transport failure", async () => {
    const onRetry = vi.fn();
    const { host, root } = await renderNotice(
      describeSessionModelOptionsError(new TypeError("Failed to fetch"), "en"),
      { onRetry },
    );
    try {
      const retry = host.querySelector<HTMLButtonElement>("button");
      expect(retry?.textContent).toContain("Retry");
      expect(host.textContent).toContain("Could not read model options");
      await act(async () => retry?.click());
      expect(onRetry).toHaveBeenCalledTimes(1);
    } finally {
      await act(async () => root.unmount());
      host.remove();
    }
  });
});
