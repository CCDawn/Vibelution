// @vitest-environment happy-dom
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Live2dModule, Live2dStatus } from "./live2dContract";
import type { PetAnimationState } from "../../api/types/petActivity";
import { DesktopPetCharacter } from "./DesktopPetCharacter";
const mock = vi.hoisted(() => ({ load: vi.fn(), setState: vi.fn(), dispose: vi.fn(), create: vi.fn(), lang: "zh" as "zh" | "en" }));
vi.mock("./loadLive2d", () => ({ loadLive2d: mock.load }));
vi.mock("../../i18n/useShellI18n", () => ({ useShellI18n: () => ({ lang: mock.lang }) }));
let root: Root, host: HTMLDivElement;
let resolve: (module: Live2dModule) => void;
beforeEach(() => {
  (globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  // Keep the real src attribute, but use an inert child window for message tests.
  vi.spyOn(HTMLIFrameElement.prototype, "src", "get").mockReturnValue("about:blank");
  mock.lang = "zh";
  vi.clearAllMocks();
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  mock.load.mockImplementation(() => new Promise<Live2dModule>(done => { resolve = done; }));
  mock.create.mockImplementation((_canvas, _state, report: (status: Live2dStatus) => void) => {
    report("ready"); return { setState: mock.setState, dispose: mock.dispose };
  });
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.restoreAllMocks(); });
async function render(state: PetAnimationState = "idle") {
  await act(async () => root.render(<DesktopPetCharacter characterId="xiaoluo" name="小洛" tone="idle" animationState={state} />));
}
async function ready() { await act(async () => resolve({ createLive2dController: mock.create })); }
describe("Live2D desktop pet", () => {
  it("loads the real canvas and shows an explicit loading state, not the retired PNG", async () => {
    await render();
    expect(host.querySelector("canvas")).not.toBeNull();
    expect(host.textContent).toContain("正在加载 Live2D");
    expect(host.querySelector("img")).toBeNull();
    await ready();
    expect(host.querySelector("[data-renderer-status=ready]")).not.toBeNull();
    expect(host.textContent).toContain("小洛 · 火爆鸡王");
  });
  it("uses the newest state when model loading finishes", async () => {
    await render("idle"); await render("thinking"); await ready();
    expect(mock.create.mock.calls[0][1]).toBe("thinking");
  });
  it("updates activity without rebuilding the WebGL renderer", async () => {
    await render(); await ready(); await render("reading"); await render("celebrating");
    expect(mock.create).toHaveBeenCalledTimes(1);
    expect(mock.setState).toHaveBeenLastCalledWith("celebrating");
  });
  it("releases the renderer on close", async () => {
    await render(); await ready(); await act(async () => root.unmount());
    expect(mock.dispose).toHaveBeenCalledTimes(1);
  });
  it("does not create a renderer after the window/component has closed", async () => {
    await render(); await act(async () => root.unmount()); await ready();
    expect(mock.create).not.toHaveBeenCalled();
  });
  it("reports asset failures and keeps the old image retired", async () => {
    mock.load.mockRejectedValueOnce(new Error("missing Core"));
    await render();
    expect(host.textContent).toContain("Live2D 加载失败");
    expect(host.querySelector("img")).toBeNull();
  });

  it("defaults to the plush whale and updates motion without reloading the image", async () => {
    const renderWhale = (state: PetAnimationState) => act(async () => root.render(
      <DesktopPetCharacter characterId="dafeiyu" name="绒绒鲸" tone="idle" animationState={state} />,
    ));
    await renderWhale("idle");
    const image = host.querySelector("img");
    expect(image?.getAttribute("data-character")).toBe("plush-whale");
    expect(host.querySelector("iframe")).toBeNull();
    await renderWhale("celebrating");
    expect(host.querySelector("img")).toBe(image);
    expect(image?.getAttribute("data-animation-state")).toBe("celebrating");
    expect(mock.load).not.toHaveBeenCalled();
  });
  it("switches to the approved Dafeiyu layered rig without booting Cubism", async () => {
    await act(async () => root.render(
      <DesktopPetCharacter
        characterId="dafeiyu"
        classicWhale
        name="大肥鲸"
        tone="idle"
        animationState="idle"
      />,
    ));
    const frame = host.querySelector<HTMLIFrameElement>("iframe");
    expect(frame?.getAttribute("src")).toBe("/desktop-pet/whale-rig/index.html?embed=1");
    expect(frame?.getAttribute("title")).toBe("大肥鲸 2.5D 个人助理");
    expect(host.textContent).toContain("正在加载大肥鲸");
    expect(host.textContent).not.toContain("Hello-Lv-tu");
    expect(host.querySelector("[data-character=dafeiyu]")?.getAttribute("data-asset-credit")).toContain("Hello-Lv-tu");
    expect(mock.load).not.toHaveBeenCalled();
  });

  it("localizes the character credit tooltip in English mode", async () => {
    mock.lang = "en";
    await render();
    expect(host.querySelector("span[title]")?.getAttribute("title")).toContain("Xiao Luo model");
  });
});

it("replaces only the failed whale frame, ignores stale messages and bounds retries", async () => {
  const whale = (state: PetAnimationState) => act(async () => root.render(
    <DesktopPetCharacter characterId="dafeiyu" classicWhale name="大肥鲸" tone="idle" animationState={state} />,
  ));
  const message = async (source: Window, type: string) => {
    await act(async () => { window.dispatchEvent(new MessageEvent("message", { source, data: { type } })); });
  };
  vi.useFakeTimers();
  try {
    await whale("idle");
    const first = host.querySelector("iframe")!.contentWindow!;
    vi.spyOn(first, "postMessage").mockImplementation(() => {});
    await message(first, "dafeiyu-rig-ready");
    await message(first, "dafeiyu-rig-error");
    expect(host.querySelector('[data-character="plush-whale"]')).toBeTruthy();
    await act(async () => vi.advanceTimersByTimeAsync(1000));
    const second = host.querySelector("iframe")!.contentWindow!;
    expect(second).not.toBe(first);
    await message(first, "dafeiyu-rig-ready");
    expect(host.querySelector('[data-renderer-status="loading"]')).toBeTruthy();
    const post = vi.spyOn(second, "postMessage").mockImplementation(() => {});
    await whale("thinking");
    await message(second, "dafeiyu-rig-ready");
    expect(post).toHaveBeenCalledWith({ type: "dafeiyu-state", state: "thinking" }, window.location.origin);
    expect(post).toHaveBeenCalledWith(expect.objectContaining({ type: "dafeiyu-motion-preference" }), window.location.origin);
    await message(second, "dafeiyu-rig-error");
    await act(async () => vi.advanceTimersByTimeAsync(60_000));
    expect(host.querySelector("iframe")).toBeNull();
    expect(host.querySelector('[data-character="plush-whale"]')).toBeTruthy();
  } finally {
    vi.useRealTimers();
  }
});

it("waits for the window to be shown before timing out or rebuilding a silent rig", async () => {
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  vi.useFakeTimers();
  try {
    await act(async () => root.render(
      <DesktopPetCharacter characterId="dafeiyu" classicWhale name="大肥鲸" tone="idle" animationState="idle" />,
    ));
    const original = host.querySelector("iframe");
    await act(async () => vi.advanceTimersByTimeAsync(30_000));
    expect(host.querySelector("iframe")).toBe(original);
    hidden.mockReturnValue(false);
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    await act(async () => vi.advanceTimersByTimeAsync(12_000));
    expect(host.querySelector('[data-character="plush-whale"]')).toBeTruthy();
    hidden.mockReturnValue(true);
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    await act(async () => vi.advanceTimersByTimeAsync(10_000));
    expect(host.querySelector("iframe")).toBeNull();
    hidden.mockReturnValue(false);
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    await act(async () => vi.advanceTimersByTimeAsync(1000));
    expect(host.querySelector("iframe")).toBeTruthy();
    expect(host.querySelector("iframe")).not.toBe(original);
  } finally {
    vi.useRealTimers();
  }
});
