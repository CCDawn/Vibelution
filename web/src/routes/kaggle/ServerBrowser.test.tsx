// @vitest-environment happy-dom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { connectKaggleWindow } from "../../api/kaggleWindow";
import { ServerBrowser } from "./ServerBrowser";
import { serverBrowserAction, watchSantaZip, downloadServerSanta } from "../../api/kaggle";

vi.mock("../../api/kaggle", () => ({
  downloadServerSanta: vi.fn(), watchSantaZip:vi.fn(), serverBrowserAction: vi.fn(), replayBrowserSanta: vi.fn(),
}));
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let host: HTMLDivElement, root: Root;
function button(text:string) {
  const el = [...host.querySelectorAll("button")].find(node => node.textContent?.trim() === text);
  if (!el) throw new Error("Missing " + text);
  return el;
}
async function click(text:string) {
  await act(async () => button(text).click());
}
async function openBrowser() {
  vi.mocked(connectKaggleWindow).mockResolvedValueOnce({} as WebSocket);
  await click("打开 Kaggle");
}
async function toolbar(label: string) {
  const buttons = document.querySelectorAll('[role="dialog"] button');
  const target = Array.from(buttons).find(b => b.textContent?.trim() === label);
  if (!(target instanceof HTMLButtonElement)) throw new Error("Missing " + label);
  await act(async () => target.click());
}
const replay = {source:"browser-file" as const, rows:1000, practice:200, score:4321, hashes:{}, evaluator:"fixture"};
beforeEach(async () => {
  vi.useFakeTimers();
  vi.stubGlobal("React",React);
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => root.render(<ServerBrowser zh competitionUrl=""/>));
});
afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  vi.resetAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});
describe("Kaggle entry", () => {
  it("has one action and does not inspect accounts or downloads on open", async () => {
    expect(host.querySelectorAll("button")).toHaveLength(1);
    expect(host.querySelector("details, input, select, [role=combobox]")).toBeNull();
    expect(host.textContent?.trim()).toBe("打开 Kaggle");
    await openBrowser();
    expect(serverBrowserAction).not.toHaveBeenCalled();
    expect(watchSantaZip).not.toHaveBeenCalled();
    expect(downloadServerSanta).not.toHaveBeenCalled();
  });
  it("replays a new Santa download once and displays the local score on return", async () => {
    vi.mocked(watchSantaZip).mockResolvedValueOnce({version:"old",replay:null})
      .mockResolvedValueOnce({version:"new",replay});
    await openBrowser();
    await toolbar("下载后自动回放");
    await toolbar("返回工作台");
    expect(host.textContent).toContain("等待下载");
    await act(async () => { await vi.advanceTimersByTimeAsync(25_000); });
    expect(watchSantaZip).toHaveBeenNthCalledWith(1,null);
    expect(watchSantaZip).toHaveBeenNthCalledWith(2,"old");
    expect(watchSantaZip).toHaveBeenCalledTimes(2);
    expect(host.textContent).toContain("来源未核实");
    expect(host.textContent).toContain("4321");
    expect(downloadServerSanta).not.toHaveBeenCalled();
  });
  it.each(["cancel","switch"])("ignores late downloads after %s",async action => {
    let finish!: (data: Awaited<ReturnType<typeof watchSantaZip>>) => void;
    vi.mocked(watchSantaZip).mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve;}));
    await openBrowser();
    await toolbar("下载后自动回放");
    await toolbar("返回工作台");
    if (action==="cancel") await click("取消");
    else await act(async () => root.render(<ServerBrowser zh competitionUrl="https://www.kaggle.com/c/example"/>));
    await act(async () => finish({version:"late",replay}));
    expect(host.textContent?.trim()).toBe("打开 Kaggle");
    await openBrowser();
    if (action==="switch") {
      expect(vi.mocked(connectKaggleWindow).mock.calls.at(-1)?.[0]).toBe("https://www.kaggle.com/c/example");
      expect(document.querySelector('[role="dialog"]')?.textContent).not.toContain("下载后自动回放");
    }
  });
  it("stops after ten minutes and allows another attempt",async () => {
    vi.mocked(watchSantaZip).mockResolvedValue({version:"old",replay:null});
    await openBrowser();
    await toolbar("下载后自动回放");
    await toolbar("返回工作台");
    await act(async () => { await vi.advanceTimersByTimeAsync(620_000); });
    expect(watchSantaZip).toHaveBeenCalledTimes(120);
    expect(host.querySelector('[role="alert"]')).not.toBeNull();
    await openBrowser();
    await toolbar("下载后自动回放");
    expect(watchSantaZip).toHaveBeenLastCalledWith(null);
    await toolbar("停止等待下载");
    await toolbar("返回工作台");
    expect(host.textContent?.trim()).toBe("打开 Kaggle");
  });
});

describe("Embedded Kaggle window", () => {
  it("closes the dialog on Escape, aborts the view and returns focus to the opener", async () => {
    const opener = button("打开 Kaggle");
    opener.focus();
    await openBrowser();
    const signal = vi.mocked(connectKaggleWindow).mock.calls[0][2];
    const dialog = document.querySelector<HTMLElement>('[role="dialog"]')!;
    expect(dialog.dataset.renderer).toBe("radix");
    await act(async () => {
      dialog.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(signal.aborted).toBe(true);
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(document.activeElement).toBe(opener);
  });
  it("shows a single primary entry and mounts only after a click",async () => {
    const connect=vi.mocked(connectKaggleWindow);
    const send=vi.fn();
    vi.stubGlobal("WebSocket",{OPEN:1});
    const stream={send,readyState:WebSocket.OPEN} as unknown as WebSocket;
    connect.mockResolvedValueOnce(stream);
    expect(host.querySelector("details")).toBeNull();
    expect(connect).not.toHaveBeenCalled();
    const previous=document.title;
    await click("打开 Kaggle");
    expect(connect).toHaveBeenCalledTimes(1);
    expect(connect.mock.calls[0][0]).toBe("https://www.kaggle.com/competitions/santa-2026");
    const dialog=document.querySelector('[role="dialog"]')!;
    expect(dialog.querySelector("input")).toBeNull();
    const canvas=dialog.querySelector("canvas")!;
    vi.spyOn(canvas.parentElement!, "getBoundingClientRect").mockReturnValue(new DOMRect(0,48,innerWidth,innerHeight-48));
    const notify=async (mode:number)=>act(async ()=>{
      await stream.onmessage?.call(stream,new MessageEvent("message",{data:Uint8Array.of(mode).buffer}));
    });
    await notify(76);
    expect(send.mock.calls[0][0][0]).toBe(71);
    await notify(78);
    canvas.dispatchEvent(new KeyboardEvent("keydown",{key:"x",bubbles:true}));
    expect(send).toHaveBeenCalledTimes(1);
    await act(async ()=>dialog.querySelector("button")!.click());
    expect(connect.mock.calls[0][2].aborted).toBe(true);
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(document.title).toBe(previous);
  });
});

vi.mock("../../api/kaggleWindow",()=>({connectKaggleWindow:vi.fn()}));
