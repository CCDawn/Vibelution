// @vitest-environment happy-dom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ServerBrowser } from "./ServerBrowser";
import { serverBrowserAction, watchSantaZip, downloadServerSanta, type ServerBrowserReport } from "../../api/kaggle";

vi.mock("../../api/kaggle", () => ({
  downloadServerSanta: vi.fn(), watchSantaZip:vi.fn(), serverBrowserAction: vi.fn(), replayBrowserSanta: vi.fn(),
}));
(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let host: HTMLDivElement, root: Root;
const probe = vi.mocked(serverBrowserAction);
const waiting: ServerBrowserReport = {slug:"santa-2026", profile:"running", page:"competition",api:"match",entered:false};
function button(text:string) {
  const el = [...host.querySelectorAll("button")].find(node => node.textContent?.trim() === text);
  if (!el) throw new Error("Missing " + text);
  return el;
}
async function click(text:string) {
  await act(async () => button(text).click());
}
async function start() {
  const input = host.querySelector<HTMLInputElement>('input[aria-label="预期 Kaggle 用户名"]')!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,"value")!.set!.call(input,"owner");
    input.dispatchEvent(new Event("input",{bubbles:true}));
  });
  probe.mockResolvedValueOnce(waiting);
  await click("核验本机 API");
  await click("报名后自动下载并回放");
}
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
describe("Server browser", () => {
  it("replays a new browser download once without an SDK", async () => {
    vi.mocked(watchSantaZip).mockResolvedValueOnce({version:"old",replay:null})
      .mockResolvedValueOnce({version:"new",replay:{source:"browser-file",rows:1000,practice:200,score:1,hashes:{},evaluator:"example"}});
    await click("等待网页下载并回放");
    await act(async () => vi.advanceTimersByTimeAsync(25_000).then(()=>{}));
    expect(watchSantaZip).toHaveBeenNthCalledWith(1,null);
    expect(watchSantaZip).toHaveBeenNthCalledWith(2,"old");
    expect(watchSantaZip).toHaveBeenCalledTimes(2);
    expect(host.textContent).toContain("来源未核实");
    expect(downloadServerSanta).not.toHaveBeenCalled();
  });
  it("continues once for the same enrolled account",async () => {
    await start();
    probe.mockResolvedValueOnce(waiting).mockResolvedValueOnce({...waiting,entered:true});
    await act(async () => vi.advanceTimersByTimeAsync(65_000).then(()=>{}));
    expect(downloadServerSanta).toHaveBeenCalledExactlyOnceWith("owner");
    expect(probe).toHaveBeenCalledTimes(3);
  });
  it.each([{...waiting,api:"mismatch" as const,entered:null}, {...waiting,page:"login" as const,entered:true}])("stops if authorization changes",async report => {
    await start();
    probe.mockResolvedValueOnce(report);
    await act(async () => vi.advanceTimersByTimeAsync(60_000).then(()=>{}));
    expect(downloadServerSanta).not.toHaveBeenCalled();
    expect(host.textContent).toContain("等待已停止");
    expect(button("下载并回放").disabled).toBe(true);
  });
  it("ignores a late response after manual cancellation", async () => {
    await start();
    let finish!: (value:ServerBrowserReport)=>void;
    probe.mockImplementationOnce(()=>new Promise(resolve=>{finish=resolve;}));
    await act(async () => vi.advanceTimersByTimeAsync(15_000).then(()=>{}));
    await click("停止等待");
    await act(async () => finish({...waiting,entered:true}));
    expect(downloadServerSanta).not.toHaveBeenCalled();
  });
  it("drops the old grant when the competition changes", async () => {
    await start();
    await act(async () => root.render(<ServerBrowser zh competitionUrl="https://www.kaggle.com/c/example"/>));
    await act(async () => vi.advanceTimersByTimeAsync(16_000).then(()=>{}));
    expect(probe).toHaveBeenCalledTimes(1);
    expect(host.textContent).not.toContain("下载并回放");
  });
});

describe("Embedded Kaggle window", () => {
  it("shows a single primary entry and mounts only after a click",async () => {
    const {connectKaggleWindow}=await import("../../api/kaggleWindow");
    const connect=vi.mocked(connectKaggleWindow);
    const send=vi.fn();
    vi.stubGlobal("WebSocket",{OPEN:1});
    const stream={send,readyState:WebSocket.OPEN} as unknown as WebSocket;
    connect.mockResolvedValueOnce(stream);
    expect(host.querySelector("details")?.open).toBe(false);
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
