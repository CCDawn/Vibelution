import { afterEach, describe, expect, it, vi } from "vitest";
import { IPC_CHANNELS } from "../src/ipc.js";

const originalArgv = process.argv;
afterEach(() => {
  process.argv = originalArgv;
  vi.doUnmock("electron");
  vi.resetModules();
});

/** Runs the real preload with an Electron stub; duplicate bridge names throw like the real contextBridge. */
async function loadPreload(role?: string) {
  const exposed = new Map<string, Record<string, unknown>>();
  const contextBridge = {
    exposeInMainWorld: (name: string, api: unknown) => {
      if (exposed.has(name)) throw new Error(`DUPLICATE_CONTEXT_BRIDGE_${name}`);
      exposed.set(name, api as Record<string, unknown>);
    },
    executeInMainWorld: vi.fn()
  };
  const invoke = vi.fn(async () => ({}));
  const listeners = new Map<string, (...args: unknown[]) => void>();
  process.argv = originalArgv.filter(arg => !arg.startsWith("--vibelution-window-role="));
  if (role) process.argv.push(`--vibelution-window-role=${role}`);
  vi.doMock("electron", () => ({
    contextBridge,
    ipcRenderer: { invoke, on: vi.fn((name, listener) => listeners.set(name, listener)), removeListener: vi.fn((name, listener) => { if (listeners.get(name) === listener) listeners.delete(name); }), send: vi.fn() },
    webUtils: { getPathForFile: vi.fn() }
  }));
  await import("../src/preload.js");
  return { exposed, invoke, listeners };
}

type BridgeApi = Record<string, (payload?: unknown) => Promise<unknown>>;

describe("preload assistant bridge injection by window role", () => {
  it("grants the workbench main window the assistant and theme bridges exactly once", async () => {
    const { exposed, invoke } = await loadPreload("workbench-main");
    expect([...exposed.keys()].sort()).toEqual(
      ["vibelutionLauncher", "vibelutionLauncherAssistant", "vibelutionLauncherTheme"]);
    await (exposed.get("vibelutionLauncherAssistant") as BridgeApi).invoke({ operation: "status" });
    expect(invoke).toHaveBeenCalledWith(IPC_CHANNELS.assistantInvoke, { operation: "status" });
    await (exposed.get("vibelutionLauncherTheme") as BridgeApi).respond({ deliveryId: "d" });
    expect(invoke).toHaveBeenCalledWith(IPC_CHANNELS.assistantThemeResult, { deliveryId: "d" });
    expect(typeof exposed.get("vibelutionLauncherTheme")!.readThemeAuthority).toBe("function");
  });

  it("keeps the full workbench bridge on the same window without the pet subset", async () => {
    const { exposed } = await loadPreload("workbench-main");
    const bridge = exposed.get("vibelutionLauncher")!;
    expect(bridge.requestWindowClose).toBeTypeOf("function");
    expect(bridge.focusAssistantWindow).toBeTypeOf("function");
    expect(bridge.openWorkbenchConfig).toBeUndefined();
    expect(bridge.controlDesktopPet).toBeUndefined();
    expect(bridge.setDesktopPetExpanded).toBeUndefined();
    expect(bridge.beginDesktopPetWindowDrag).toBeUndefined();
  });

  it("keeps the launcher-assistant float on the drag-subset bridge", async () => {
    const { exposed } = await loadPreload("launcher-assistant");
    expect([...exposed.keys()].sort()).toEqual(
      ["vibelutionLauncher", "vibelutionLauncherAssistant", "vibelutionLauncherTheme"]);
    const bridge = exposed.get("vibelutionLauncher")!;
    expect(bridge.beginDesktopPetWindowDrag).toBeTypeOf("function");
    expect(bridge.focusAssistantWindow).toBeUndefined();
    expect(bridge.setDesktopPetExpanded).toBeUndefined();
    expect(bridge.controlDesktopPet).toBeUndefined();
    expect(bridge.requestWindowClose).toBeUndefined();
  });

  it("grants the launcher control window the assistant and theme bridges beside its control bridge", async () => {
    const { exposed, invoke } = await loadPreload("launcher-control");
    expect([...exposed.keys()].sort()).toEqual(
      ["vibelutionLauncher", "vibelutionLauncherAssistant", "vibelutionLauncherBrowser", "vibelutionLauncherTheme"]);
    await (exposed.get("vibelutionLauncherAssistant") as BridgeApi).invoke({ operation: "status" });
    expect(invoke).toHaveBeenCalledWith(IPC_CHANNELS.assistantInvoke, { operation: "status" });
    expect(typeof exposed.get("vibelutionLauncherTheme")!.readThemeAuthority).toBe("function");
    const bridge = exposed.get("vibelutionLauncher")!;
    expect(bridge.launcherInvoke).toBeTypeOf("function");
    expect(bridge.refreshLauncherState).toBeTypeOf("function");
    await bridge.returnToDesktop();
    await bridge.selectProject();
    await bridge.listProjects();
    await bridge.selectProject("choice");
    expect(invoke).toHaveBeenCalledWith(IPC_CHANNELS.listProjects);
    expect(invoke).toHaveBeenCalledWith(IPC_CHANNELS.selectProject,"choice");
    expect(invoke).toHaveBeenCalledWith(IPC_CHANNELS.returnToDesktop);
    expect(invoke).toHaveBeenCalledWith(IPC_CHANNELS.selectProject);
    expect(bridge.openWorkbenchConfig).toBeTypeOf("function");
    await bridge.openWorkbenchConfig();
    expect(invoke).toHaveBeenCalledWith(IPC_CHANNELS.openWorkbenchConfig);
    expect(bridge.requestWindowClose).toBeUndefined();
  });

  it.each(["desktop-pet", undefined])("grants no assistant bridge to role %s", async role => {
    const { exposed } = await loadPreload(role);
    expect(exposed.has("vibelutionLauncherAssistant")).toBe(false);
    expect(exposed.has("vibelutionLauncherTheme")).toBe(false);
    expect(exposed.has("vibelutionLauncherBrowser")).toBe(false);
    expect(exposed.has("vibelutionLauncher")).toBe(true);
    expect(exposed.get("vibelutionLauncher")!.returnToDesktop).toBeUndefined();
    expect(exposed.get("vibelutionLauncher")!.selectProject).toBeUndefined();
    expect(exposed.get("vibelutionLauncher")!.listProjects).toBeUndefined();
    expect(exposed.get("vibelutionLauncher")!.openWorkbenchConfig).toBeUndefined();
  });

  it("only forwards fixed desktop-pet destinations to the launcher router", async () => {
    const { exposed, listeners } = await loadPreload("launcher-control");
    const listen = exposed.get("vibelutionLauncher")!.onLauncherNavigate as (fn: () => void) => () => void;
    const go = vi.fn();
    const stop = listen(go);
    listeners.get(IPC_CHANNELS.launcherNavigate)!({}, "assistant");
    listeners.get(IPC_CHANNELS.launcherNavigate)!({}, "projects");
    listeners.get(IPC_CHANNELS.launcherNavigate)!({}, "/launcher/other");
    expect(go.mock.calls).toEqual([["assistant"], ["projects"]]);
    stop();
    expect(listeners.has(IPC_CHANNELS.launcherNavigate)).toBe(false);
  });

  it("retains explicit browser-open intent until the Launcher UI subscribes", async () => {
    const { exposed, invoke, listeners } = await loadPreload("launcher-control");
    const bridge = exposed.get("vibelutionLauncherBrowser") as unknown as { invoke: (input: unknown) => Promise<unknown>; onShow: (listener: () => void) => () => void };
    listeners.get(IPC_CHANNELS.browserShow)!();
    const shown = vi.fn();
    const stop = bridge.onShow(shown);
    await Promise.resolve();
    expect(shown).toHaveBeenCalledTimes(1);
    listeners.get(IPC_CHANNELS.browserShow)!();
    expect(shown).toHaveBeenCalledTimes(2);
    stop();
    listeners.get(IPC_CHANNELS.browserShow)!();
    expect(shown).toHaveBeenCalledTimes(2);
    await bridge.invoke({ operation: "state" });
    expect(invoke).toHaveBeenCalledWith(IPC_CHANNELS.browserInvoke, { operation: "state" });
  });

  it.each(["launcher-assistant", "launcher-control"] as const)
    ("exposes assistant session-event subscribe and unsubscribe on role %s", async role => {
      const { exposed, listeners } = await loadPreload(role);
      const bridge = exposed.get("vibelutionLauncherAssistant") as unknown as {
        onSessionEvent: (listener: (envelope: unknown) => void) => () => void;
      };
      expect(bridge.onSessionEvent).toBeTypeOf("function");
      const received: unknown[] = [];
      const unsubscribe = bridge.onSessionEvent(envelope => received.push(envelope));
      const wrapped = listeners.get(IPC_CHANNELS.assistantSessionEvent)!;
      expect(wrapped).toBeTypeOf("function");
      const first = { type: "heartbeat", sessionId: "s", at: 1 };
      wrapped({}, first);
      expect(received).toEqual([first]);
      unsubscribe();
      // Unsubscribing removes exactly this channel's wrapped listener registration.
      expect(listeners.has(IPC_CHANNELS.assistantSessionEvent)).toBe(false);
      expect(received).toEqual([first]);
    });
});
