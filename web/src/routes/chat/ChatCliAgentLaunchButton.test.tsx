/** @vitest-environment happy-dom */
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { launchCliAgentTerminalSession, listCliAgentAdapters } from "../../api/cliAgents";
import { ChatCliAgentLaunchButton } from "./ChatCliAgentLaunchButton";

vi.mock("../../api/cliAgents", () => ({
  launchCliAgentTerminalSession: vi.fn(),
  listCliAgentAdapters: vi.fn(),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root;
let host: HTMLDivElement;
const onLaunched = vi.fn<(cliRunId: string) => Promise<void>>();

function dialogButton(label: string) {
  return Array.from(document.querySelectorAll<HTMLButtonElement>('[role="dialog"] button'))
    .find((button) => button.textContent === label)!;
}

async function openDialog() {
  await act(async () => {
    host.querySelector<HTMLButtonElement>('button[aria-label="启动 Codex CLI"]')!.click();
  });
}

beforeEach(async () => {
  vi.resetAllMocks();
  vi.mocked(listCliAgentAdapters).mockResolvedValue({
    adapters: [{ id: "codex_code", label: "Codex", available: true }],
  });
  vi.mocked(launchCliAgentTerminalSession).mockResolvedValue({ cliRunId: "run-1" });
  onLaunched.mockResolvedValue(undefined);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => {
    root.render(<ChatCliAgentLaunchButton lang="zh" sourceSessionId="session-1" onLaunched={onLaunched} />);
  });
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
});

describe("ChatCliAgentLaunchButton", () => {
  it("launches read-only in the current project and passes the server run ID to the workbench", async () => {
    await openDialog();
    await act(async () => dialogButton("启动").click());

    expect(launchCliAgentTerminalSession).toHaveBeenCalledOnce();
    expect(launchCliAgentTerminalSession).toHaveBeenCalledWith({
      agentType: "codex_code", sourceSessionId: "session-1", cwd: "", mode: "readonly",
    });
    expect(onLaunched).toHaveBeenCalledWith("run-1");
    expect(document.querySelector('[role="dialog"]')).toBeNull();
  });

  it("requires a path for worktree writes and supplies the selected mode and directory", async () => {
    await openDialog();
    const select = document.querySelector<HTMLButtonElement>('[role="combobox"]')!;
    await act(async () => select.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true })));
    const worktreeOption = Array.from(document.querySelectorAll<HTMLElement>('[role="option"]'))
      .find((option) => option.textContent === "允许写入 worktree")!;
    await act(async () => worktreeOption.click());
    expect(dialogButton("启动").disabled).toBe(true);

    const directory = document.querySelector<HTMLInputElement>('[role="dialog"] input')!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(directory, " /project/worktree ");
      directory.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(dialogButton("启动").disabled).toBe(false);
    await act(async () => dialogButton("启动").click());

    expect(launchCliAgentTerminalSession).toHaveBeenCalledWith({
      agentType: "codex_code", sourceSessionId: "session-1", cwd: "/project/worktree", mode: "worktree",
    });
  });

  it("disables duplicate submission and retries opening a launched terminal without launching another one", async () => {
    let failOpen: (error: Error) => void = () => {};
    onLaunched.mockImplementationOnce(() => new Promise((_, reject) => { failOpen = reject; }));
    await openDialog();
    const submit = dialogButton("启动");
    await act(async () => {
      submit.click();
      submit.click();
    });
    expect(launchCliAgentTerminalSession).toHaveBeenCalledOnce();
    expect(dialogButton("打开终端…").disabled).toBe(true);

    await act(async () => failOpen(new Error("刷新失败")));
    expect(document.querySelector('[role="alert"]')?.textContent).toContain("已启动，暂时无法打开终端");
    await act(async () => dialogButton("打开终端").click());

    expect(launchCliAgentTerminalSession).toHaveBeenCalledOnce();
    expect(onLaunched).toHaveBeenCalledTimes(2);
  });

  it("shows the server's launch rejection in the existing dialog", async () => {
    vi.mocked(launchCliAgentTerminalSession).mockRejectedValueOnce(new Error("该目录的终端已属于另一会话"));
    await openDialog();
    await act(async () => dialogButton("启动").click());

    expect(document.querySelector('[role="alert"]')?.textContent).toContain("该目录的终端已属于另一会话");
    expect(dialogButton("启动").disabled).toBe(false);
    expect(onLaunched).not.toHaveBeenCalled();
  });

  it("keeps launch unavailable when Codex is absent", async () => {
    vi.mocked(listCliAgentAdapters).mockResolvedValueOnce({ adapters: [] });
    await openDialog();

    expect(document.querySelector('[role="status"]')?.textContent).toContain("没有可用的 Codex CLI");
    expect(dialogButton("启动").disabled).toBe(true);
    expect(launchCliAgentTerminalSession).not.toHaveBeenCalled();
  });
});
