// @vitest-environment happy-dom
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, expect, it } from "vitest";

import { VuiProvider } from "../components/vui/VuiProvider";
import { useVToast } from "../components/vui/primitives/VToast";
import { VButton } from "../components/vui";
import { OperationNotificationsButton } from "./OperationNotificationsButton";
import { recordOperationFeedback, useOperationFeedbackStore } from "./operationFeedback";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const state = useOperationFeedbackStore.getState;
afterEach(() => state().clear());

it("only keeps warnings and failures, groups repeats, and drops unsafe locations", () => {
  recordOperationFeedback("成功", "success");
  recordOperationFeedback("信息", "info");
  recordOperationFeedback("   ", "warning");
  recordOperationFeedback(<span>private</span>, "danger");
  expect(state().notices).toEqual([]);
  recordOperationFeedback("失败", "danger", "/config?private=1#details");
  const first = state().notices[0];
  expect(first.targetUrl).toBe("/config");
  state().markRead(first.id);
  expect(state().notices[0].read).toBe(true);
  recordOperationFeedback("失败", "danger", "/config");
  expect(state().notices).toMatchObject([{ id: first.id, count: 2, read: false }]);
  for (const path of ["//other", "https://other", "/\\other", "/\n/other"]) {
    recordOperationFeedback("failed", "warning", path);
    expect(state().notices[0].targetUrl).toBe("");
  }
  for (let i = 0; i < 60; i++) recordOperationFeedback(String(i), "danger");
  expect(state().notices).toHaveLength(50);
  expect(state().notices[0].message).toBe("59");
});

function Emit() {
  const { toast } = useVToast();
  return <VButton onPress={() => toast("复制失败", { tone: "danger" })}>复制</VButton>;
}
it("keeps a single transient toast and lets the workbench mark and clear history", async () => {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  const click = async (name: string) => {
    const button = [...document.querySelectorAll("button")].find(item =>
      (item.getAttribute("aria-label") || item.textContent)?.includes(name));
    expect(button, name).toBeDefined();
    await act(async () => { button!.click(); await new Promise(resolve => setTimeout(resolve, 10)); });
  };
  try {
    await act(async () => root.render(<VuiProvider onToast={recordOperationFeedback}><MemoryRouter>
      <Emit /><OperationNotificationsButton lang="zh" />
    </MemoryRouter></VuiProvider>));
    expect(host.textContent).not.toContain("近期操作");
    await click("复制");
    expect(document.body.textContent?.match(/复制失败/g)).toHaveLength(1);
    await click("近期操作");
    expect(document.querySelector('[role="dialog"]')?.textContent).toContain("复制失败");
    await click("全部已读");
    expect(state().notices[0].read).toBe(true);
    await click("清空");
    expect(state().notices).toEqual([]);
    expect(host.querySelector('[aria-haspopup="dialog"]')).toBeNull();
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});
