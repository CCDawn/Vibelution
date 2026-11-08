/** @vitest-environment happy-dom */
import React, { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useOperationFeedback, useOperationFeedbackStore } from "./operationFeedback";
import { OperationFeedbackToasts } from "./OperationFeedbackToasts";
import { OperationNotificationsList } from "./OperationNotificationsList";
import { VButton, VDialog } from "../components/vui";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let host: HTMLDivElement;
let root: Root;
const store = () => useOperationFeedbackStore.getState();
const report = (message: string, tone: "success" | "error" = "error", source = "设置") => store().publish(source, "/config?section=models", { message, tone });
beforeEach(() => {
  useOperationFeedbackStore.setState({ notices: [], toasts: [] });
  host = document.createElement("div"); document.body.appendChild(host); root = createRoot(host);
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.useRealTimers(); });

describe("operation feedback lifetime and routing", () => {
  it("keeps the feedback live region available while a VUI modal is open", async () => {
    await act(async () => root.render(<><OperationFeedbackToasts /><VDialog open title="编辑设置"><p>表单</p></VDialog></>));
    await act(async () => report("保存失败"));
    const viewport = host.querySelector("aside")!;
    expect(viewport.getAttribute("aria-live")).toBe("polite");
    expect(viewport.closest('[aria-hidden="true"]')).toBeNull();
    expect(viewport.textContent).toContain("保存失败");
  });
  it("keeps successes out of history and merges repeated errors without confusing their source", () => {
    report("已保存", "success"); expect(store().toasts).toHaveLength(1); expect(store().notices).toHaveLength(0);
    report("保存失败"); const id = store().notices[0].id;
    store().markRead([id]); expect(store().notices[0].read).toBe(true);
    report("保存失败"); expect(store().notices).toHaveLength(1); expect(store().notices[0]).toMatchObject({ id, count: 2, read: false });
    report("保存失败", "error", "记忆"); expect(store().notices).toHaveLength(2);
    store().clear(); expect(store().notices).toHaveLength(0);
  });

  it("keeps history across source unmounts and supports read, navigation, and clear without persisting", async () => {
    function Page() {
      const [showSource, setShowSource] = useState(true);
      return <MemoryRouter><VButton onPress={() => setShowSource(false)}>切页</VButton>{showSource ? <Source /> : <p>另一页</p>}
        <OperationNotificationsList lang="zh" /></MemoryRouter>;
    }
    function Source() {
      const feedback = useOperationFeedback("配置");
      return <VButton onPress={() => feedback.error("配置写入失败")}>保存</VButton>;
    }
    await act(async () => root.render(<Page />));
    await act(async () => [...host.querySelectorAll("button")].find(button => button.textContent === "保存")!.click());
    await act(async () => [...host.querySelectorAll("button")].find(button => button.textContent === "切页")!.click());
    expect(host.textContent).toContain("配置写入失败"); expect(host.textContent).toContain("另一页");
    expect(host.querySelector("a")?.getAttribute("href")).toBe("/");
    await act(async () => [...host.querySelectorAll("button")].find(button => button.textContent === "全部已读")!.click());
    expect(store().notices.every(notice => notice.read)).toBe(true);
    await act(async () => [...host.querySelectorAll("button")].find(button => button.textContent === "清空")!.click());
    expect(host.textContent).not.toContain("配置写入失败");
  });

  it("fades success feedback after three seconds while retaining error history after its toast expires", async () => {
    vi.useFakeTimers();
    await act(async () => { report("配置已保存", "success"); root.render(<OperationFeedbackToasts />); });
    expect(host.querySelector("[data-testid=operation-feedback-toast]")?.className).toContain("opacity-0");
    await act(async () => vi.advanceTimersByTime(20));
    expect(host.querySelector("[data-testid=operation-feedback-toast]")?.className).toContain("opacity-100");
    await act(async () => vi.advanceTimersByTime(2_980));
    expect(host.querySelector("[data-testid=operation-feedback-toast]")?.className).toContain("opacity-0");
    await act(async () => vi.advanceTimersByTime(180));
    expect(host.querySelector("[data-testid=operation-feedback-toast]")).toBeNull();
    await act(async () => report("保存失败"));
    await act(async () => vi.advanceTimersByTime(6_180));
    expect(store().toasts).toHaveLength(0); expect(store().notices).toHaveLength(1);
  });

  it("pauses dismissal while the user reads with a pointer or keyboard", async () => {
    vi.useFakeTimers();
    await act(async () => { report("已保存", "success"); root.render(<OperationFeedbackToasts />); });
    const toast = host.querySelector("article")!;
    await act(async () => toast.dispatchEvent(new MouseEvent("mouseover", { bubbles: true })));
    await act(async () => vi.advanceTimersByTime(5_000)); expect(store().toasts).toHaveLength(1);
    await act(async () => toast.dispatchEvent(new MouseEvent("mouseout", { bubbles: true })));
    await act(async () => vi.advanceTimersByTime(3_180)); expect(store().toasts).toHaveLength(0);
  });
});
