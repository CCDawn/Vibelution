// @vitest-environment happy-dom
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, expect, it, vi } from "vitest";

import { getLauncherFreshness } from "../api/launcher";
import { VuiProvider } from "../components/vui/VuiProvider";
import { LauncherRestartDialog, readRestartWork } from "./LauncherRestartDialog";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
vi.mock("../api/launcher", () => ({
  getLauncherFreshness: vi.fn(),
  hasLauncherStateRefreshBridge: () => true,
  refreshLauncherState: async () => ({ freshness: "fresh" }),
}));
afterEach(() => vi.resetAllMocks());

it("never treats unobservable work or a branch total as a per-workspace count", async () => {
  vi.mocked(getLauncherFreshness).mockRejectedValueOnce(new Error("offline"));
  expect(await readRestartWork("branch")).toBeNull();
  expect(await readRestartWork("assistant")).toBeNull();
  expect(getLauncherFreshness).toHaveBeenCalledTimes(1);
});

it("requires another decision if the work count changed during confirmation", async () => {
  const host = document.createElement("div");
  document.body.appendChild(host);
  const root = createRoot(host);
  let workbench = 0;
  let research = 0;
  vi.mocked(getLauncherFreshness).mockImplementation(async () => (
    { activeWorkGroups: { research }, activeWorkScopes: { workbench, branches: 7, assistant: 1 } } as Awaited<ReturnType<typeof getLauncherFreshness>>
  ));
  const confirm = vi.fn();
  const click = async () => {
    const button = [...document.querySelectorAll<HTMLButtonElement>('[role="dialog"] button')]
      .find((node) => node.textContent === "确认重启");
    expect(button?.disabled).toBe(false);
    await act(async () => button!.click());
  };
  try {
    await act(async () => root.render(<VuiProvider>
      <LauncherRestartDialog open zh scope="workbench" title="重启" confirmLabel="确认重启" onConfirm={confirm} />
    </VuiProvider>));
    workbench = 2;
    await click();
    expect(document.body.textContent).toContain("2 项任务在运行");
    expect(document.body.textContent).toContain("尚未重启");
    expect(confirm).not.toHaveBeenCalled();
    research = 1;
    await click();
    expect(confirm).not.toHaveBeenCalled();
    expect(document.body.textContent).toContain("科研轮次正在执行或收尾");
    await click();
    expect(confirm).toHaveBeenCalledOnce();
  } finally {
    await act(async () => root.unmount());
    host.remove();
  }
});
