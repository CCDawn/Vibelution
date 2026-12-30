import { describe, expect, it, vi } from "vitest";
import type { IpcMainInvokeEvent } from "electron";
import { IPC_CHANNELS } from "../src/ipc.js";
import { assertLocalHttpUrl, isLiveWorkbenchWindowUrl } from "../src/security/urlPolicy.js";
import { assertTrustedIpcSender } from "../src/security/ipcSenderValidation.js";
import { resolveLauncherWindowUrl, resolveWorkbenchUrl } from "../src/windows/windowUrlResolver.js";
import {
  ElectronWindowProvider,
  shouldCancelWorkbenchForeignNavigation,
  shouldCancelWorkbenchInPageNavigation,
  shouldRouteWorkbenchNavigationExternally,
  type ElectronWindowLike,
  type ElectronWindowOpenDecision,
  type ElectronWindowOpenHandler
} from "../src/windows/electronWindowProvider.js";
import { isWorkbenchErrorPageUrl, isWorkbenchWaitingPageUrl } from "../src/windows/workbenchErrorPage.js";
import type { WorkbenchWaitingRecoveryResult } from "../src/windows/workbenchWaitingRecovery.js";
import { closedWindowState } from "../src/windows/windowProviderTypes.js";
import type { DesktopPaths } from "../src/paths.js";

vi.mock("electron", () => ({
  protocol: {
    handle: vi.fn()
  }
}));

/**
 * Controllable stand-in for waitForWorkbenchHttp: every call stays pending
 * until the test resolves or rejects it, and an abort from the provider
 * rejects it the way the real abortable wait does. No test ever reaches the
 * network through the waiting-recovery run.
 */
function deferredWaitForHttp() {
  type Deferred = { url: string; signal: AbortSignal | undefined; resolve: () => void; reject: (error: unknown) => void };
  const calls: Deferred[] = [];
  const fn = vi.fn((input: { url: string; signal?: AbortSignal }) =>
    new Promise<void>((resolve, reject) => {
      input.signal?.addEventListener("abort", () => reject(new Error(`aborted: ${input.url}`)), { once: true });
      calls.push({ url: input.url, signal: input.signal, resolve: () => resolve(), reject: (error) => reject(error) });
    }));
  return { fn, calls };
}

function decodeDataUrl(url: string): string {
  return decodeURIComponent(url.slice(url.indexOf(",") + 1));
}

class FakeWindow implements ElectronWindowLike {
  readonly id: number;
  readonly webContents: ElectronWindowLike["webContents"];
  windowOpenHandler: ElectronWindowOpenHandler | null = null;
  focusCount = 0;
  closeCount = 0;
  showCount = 0;
  hideCount = 0;
  restoreCount = 0;
  destroyCount = 0;
  reloadCount = 0;
  minimized = false;
  loadedUrls: string[] = [];
  overlayCalls: Array<{ icon: unknown; description: string }> = [];
  flashCalls: boolean[] = [];
  sentIpc: Array<{ channel: string; payload: unknown }> = [];
  title = "";
  navigationError: Error | null = null;
  destroyError: Error | null = null;
  private destroyed = false;
  private focused = false;
  private handlers = new Map<string, Array<(...args: unknown[]) => void>>();

  constructor(
    id: number,
    private url: string,
    rendererProcessId: number,
    private readonly closeEmitsClosed = true,
    navigationError: Error | null = null
  ) {
    this.id = id;
    this.navigationError = navigationError;
    this.webContents = {
      getOSProcessId: () => rendererProcessId,
      getURL: () => this.url,
      on: (event, listener) => {
        this.on(`webContents:${event}`, listener);
        return this.webContents;
      },
      setWindowOpenHandler: (handler) => {
        this.windowOpenHandler = handler;
      },
      send: (channel, payload) => {
        this.sentIpc.push({ channel, payload });
      }
    };
  }

  openRequest(url: string): ElectronWindowOpenDecision {
    if (this.windowOpenHandler === null) {
      throw new Error("no window open handler installed");
    }
    return this.windowOpenHandler({ url });
  }

  focus(): void {
    this.focusCount += 1;
    this.focused = true;
  }

  show(): void {
    this.showCount += 1;
    this.minimized = false;
  }

  hide(): void {
    this.hideCount += 1;
    this.focused = false;
  }

  isMinimized(): boolean {
    return this.minimized;
  }

  restore(): void {
    this.restoreCount += 1;
    this.minimized = false;
  }

  loadURL(url: string): Promise<void> {
    this.loadedUrls.push(url);
    // A local data: error document always loads — only the real workbench
    // origin fails when the backend is down.
    if (this.navigationError !== null && !url.startsWith("data:")) {
      return Promise.reject(this.navigationError);
    }
    this.url = url;
    return Promise.resolve();
  }

  reload(): void {
    this.reloadCount += 1;
  }

  blur(): void {
    this.focused = false;
    this.emit("blur");
  }

  close(): void {
    this.closeCount += 1;
    let prevented = false;
    this.emit("close", {
      preventDefault: () => {
        prevented = true;
      }
    });
    if (prevented) {
      return;
    }
    if (!this.closeEmitsClosed) {
      return;
    }
    this.destroyed = true;
    this.emit("closed");
  }

  destroy(): void {
    this.destroyCount += 1;
    if (this.destroyError !== null) {
      throw this.destroyError;
    }
    if (this.destroyed) {
      return;
    }
    this.destroyed = true;
    this.emit("closed");
  }

  setOverlayIcon(icon: unknown, description: string): void {
    this.overlayCalls.push({ icon, description });
  }

  setTitle(value: string): void {
    this.title = value;
  }

  flashFrame(flag: boolean): void {
    this.flashCalls.push(flag);
  }

  isDestroyed(): boolean {
    return this.destroyed;
  }

  isFocused(): boolean {
    return this.focused;
  }

  on(event: string, listener: (...args: unknown[]) => void): this {
    this.handlers.set(event, [...(this.handlers.get(event) ?? []), listener]);
    return this;
  }

  emit(event: string, ...args: unknown[]): void {
    for (const listener of this.handlers.get(event) ?? []) {
      listener(...args);
    }
  }
}

const desktopPaths: DesktopPaths = {
  schemaVersion: 1,
  desktopBundleRoot: "C:/Program Files/Vibelution/resources/app.asar/dist",
  resourcesRoot: "C:/Program Files/Vibelution/resources",
  workspaceRoot: "C:/Users/17533/Desktop/Vibelution",
  userDataRoot: "C:/Users/17533/AppData/Roaming/Vibelution"
};

describe("main Workbench hidden presentation", () => {
  function harness(window = new FakeWindow(42, "", 4242)) {
    const create = vi.fn(() => window);
    const report = vi.fn();
    const wait = deferredWaitForHttp();
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: create,
      reportState: report,
      waitForWorkbenchHttp: wait.fn
    });
    return { provider, window, create, report, wait };
  }

  it("loads and reports a ready hidden window without restore/show/focus, then presents a normal open", async () => {
    const h = harness();
    h.window.minimized = true;
    const state = await h.provider.openOrFocusWorkbench("http://127.0.0.1:8002/", { present: false });
    expect(h.window.loadedUrls).toEqual(["http://127.0.0.1:8002/"]);
    expect(h.window.showCount).toBe(0);
    expect(h.window.focusCount).toBe(0);
    expect(h.window.restoreCount).toBe(0);
    expect(state).toMatchObject({ open: true, focused: false, url: "http://127.0.0.1:8002/", windowId: 42 });
    expect(h.report).toHaveBeenCalledWith(state);
    expect(h.provider.sendToWorkbench("ready-probe", {})).toBe(true);

    await h.provider.openOrFocusWorkbench();
    expect(h.create).toHaveBeenCalledOnce();
    expect(h.window.loadedUrls).toHaveLength(1);
    expect(h.window.restoreCount).toBe(1);
    expect(h.window.showCount).toBe(1);
    expect(h.window.focusCount).toBe(1);
  });

  it("keeps hidden presentation through queued navigation and does not make it sticky", async () => {
    const h = harness();
    let release!: () => void;
    const pending = new Promise<void>(resolve => { release = resolve; });
    const load = h.window.loadURL.bind(h.window);
    const navigation = vi.spyOn(h.window, "loadURL").mockImplementationOnce(async url => {
      await pending;
      await load(url);
    });
    const first = h.provider.openOrFocusWorkbench("http://127.0.0.1:8000/", { present: false });
    await vi.waitFor(() => expect(navigation).toHaveBeenCalledOnce());
    const second = h.provider.openOrFocusWorkbench("http://127.0.0.1:8002/", { present: false });
    release();
    await Promise.all([first, second]);
    expect(h.window.loadedUrls).toEqual(["http://127.0.0.1:8000/", "http://127.0.0.1:8002/"]);
    expect(h.window.showCount).toBe(0);
    expect(h.window.focusCount).toBe(0);
    expect(h.report.mock.calls.map(([state]) => state.url)).toEqual(["http://127.0.0.1:8000/", "http://127.0.0.1:8002/"]);
    await h.provider.openOrFocusWorkbench();
    expect(h.window.showCount).toBe(1);
    expect(h.window.focusCount).toBe(1);
  });

  it("does not hide or close an already presented window for a same-origin hidden open", async () => {
    const h = harness();
    await h.provider.openOrFocusWorkbench();
    const hideCount = h.window.hideCount;
    const state = await h.provider.openOrFocusWorkbench(undefined, { present: false });
    expect(h.window.showCount).toBe(1);
    expect(h.window.focusCount).toBe(1);
    expect(h.window.hideCount).toBe(hideCount);
    expect(h.window.closeCount).toBe(0);
    expect(h.window.destroyCount).toBe(0);
    expect(state.focused).toBe(true);
  });

  it("loads a deliberate deep-link target on the same origin, converges without loadTarget and stays idempotent", async () => {
    const h = harness();
    await h.provider.openOrFocusWorkbench("http://127.0.0.1:8000/");
    expect(h.window.loadedUrls).toEqual(["http://127.0.0.1:8000/"]);
    const state = await h.provider.openOrFocusWorkbench("http://127.0.0.1:8000/config", { loadTarget: true });
    expect(h.window.loadedUrls).toEqual(["http://127.0.0.1:8000/", "http://127.0.0.1:8000/config"]);
    expect(state.open).toBe(true);
    // Same-target deep link does not reload the page the user is already on.
    await h.provider.openOrFocusWorkbench("http://127.0.0.1:8000/config", { loadTarget: true });
    expect(h.window.loadedUrls).toHaveLength(2);
    // Plain open/focus convergence keeps the current deep-link page (SCI-049).
    await h.provider.openOrFocusWorkbench("http://127.0.0.1:8000/");
    expect(h.window.loadedUrls).toHaveLength(2);
  });

  it("keeps a failed hidden navigation and its waiting page unpresented, with normal retry still presenting", async () => {
    const h = harness(new FakeWindow(42, "", 4242, true, new Error("ERR_CONNECTION_REFUSED")));
    await expect(h.provider.openOrFocusWorkbench("http://127.0.0.1:8002/", { present: false })).rejects.toThrow("ERR_CONNECTION_REFUSED");
    expect(h.window.loadedUrls).toHaveLength(2);
    expect(isWorkbenchWaitingPageUrl(h.window.loadedUrls[1])).toBe(true);
    expect(h.window.showCount).toBe(0);
    expect(h.window.focusCount).toBe(0);
    expect(h.window.destroyCount).toBe(0);
    expect(h.report).toHaveBeenCalledWith(expect.objectContaining({ open: true, focused: false }));
    expect(h.provider.sendToWorkbench("not-ready", {})).toBe(false);
    // The background recovery polls the real origin the open was aiming at.
    expect(h.wait.calls.map((call) => call.url)).toEqual(["http://127.0.0.1:8002/"]);
    h.window.navigationError = null;
    await h.provider.openOrFocusWorkbench();
    expect(h.window.showCount).toBe(1);
    expect(h.window.focusCount).toBe(1);
    expect(h.window.loadedUrls[2]).toBe("http://127.0.0.1:8002/");
  });

  it("allows an explicitly hidden waiting status without changing the default presentation", async () => {
    const h = harness();
    const input = { origin: "http://127.0.0.1:8000", detail: "backend is not ready" };
    const state = await h.provider.presentWorkbenchErrorStatus({ ...input, present: false });
    expect(isWorkbenchWaitingPageUrl(h.window.loadedUrls[0])).toBe(true);
    expect(state).toMatchObject({ open: true, focused: false });
    expect(h.report).toHaveBeenCalledWith(state);
    expect(h.window.showCount).toBe(0);
    expect(h.window.focusCount).toBe(0);
    await h.provider.presentWorkbenchErrorStatus(input);
    expect(isWorkbenchWaitingPageUrl(h.window.loadedUrls[1])).toBe(true);
    expect(h.window.showCount).toBe(1);
    expect(h.window.focusCount).toBe(1);
  });

  it.each(["https://example.com/", "file:///C:/private.html", "javascript:alert(1)"])("still rejects an unsafe hidden target %s before creating a window", async url => {
    const h = harness();
    await expect(h.provider.openOrFocusWorkbench(url, { present: false })).rejects.toThrow();
    expect(h.create).not.toHaveBeenCalled();
    expect(h.report).not.toHaveBeenCalled();
  });
});

describe("main Workbench open gate", () => {
  it("blocks main-window origin and notification focus while leaving instance focus available", async () => {
    let blocked = false;
    const main = new FakeWindow(47, "", 4747);
    const instance = new FakeWindow(48, "", 4848);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: url => new URL(url).port === "8001" ? instance : main,
      shouldBlockWorkbenchOpen: () => blocked
    });
    await provider.openOrFocusWorkbench();
    await provider.openOrFocusInstanceWorkbench({ instanceId: "worktree:assistant", url: "http://127.0.0.1:8001/" });
    const mainTarget = provider.notificationTargetForSender(main.webContents, "http://127.0.0.1:8000/")!;
    const instanceTarget = provider.notificationTargetForSender(instance.webContents, "http://127.0.0.1:8001/")!;
    const mainFocus = main.focusCount;
    const instanceFocus = instance.focusCount;
    blocked = true;
    expect(provider.focusAndSendToWorkbenchOrigin("http://127.0.0.1:8000", "conversation:opened", {})).toBe(false);
    await expect(mainTarget.focusWorkbench()).rejects.toThrow("Workbench open or focus blocked while closing");
    expect(main.focusCount).toBe(mainFocus);
    expect(main.sentIpc).toEqual([]);
    expect(provider.focusAndSendToWorkbenchOrigin("http://127.0.0.1:8001", "conversation:opened", {})).toBe(true);
    await instanceTarget.focusWorkbench();
    expect(instance.focusCount).toBe(instanceFocus + 2);
    expect(instance.sentIpc).toHaveLength(1);
    blocked = false;
    expect(provider.focusAndSendToWorkbenchOrigin("http://127.0.0.1:8000", "conversation:opened", {})).toBe(true);
  });

  it("rejects open and focus while closing, then permits reopening", async () => {
    let blocked = false;
    const window = new FakeWindow(43, "", 4343);
    const create = vi.fn(() => window);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: create,
      shouldBlockWorkbenchOpen: () => blocked
    });
    await provider.openOrFocusWorkbench();
    blocked = true;
    await expect(provider.focusWorkbench()).rejects.toThrow("Workbench open or focus blocked while closing");
    await expect(provider.openOrFocusWorkbench()).rejects.toThrow("Workbench open or focus blocked while closing");
    expect(window.showCount).toBe(1);
    expect(window.focusCount).toBe(1);
    expect(create).toHaveBeenCalledOnce();

    blocked = false;
    await provider.openOrFocusWorkbench();
    expect(window.showCount).toBe(2);
    expect(window.focusCount).toBe(2);
  });

  it("blocks a pending and queued navigation before presentation and permits retry", async () => {
    let blocked = false;
    let release!: () => void;
    const pending = new Promise<void>(resolve => { release = resolve; });
    const window = new FakeWindow(44, "", 4444);
    const load = window.loadURL.bind(window);
    const navigation = vi.spyOn(window, "loadURL").mockImplementationOnce(async url => {
      await pending;
      await load(url);
    });
    const create = vi.fn(() => window);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: create,
      shouldBlockWorkbenchOpen: () => blocked
    });
    const first = provider.openOrFocusWorkbench();
    await vi.waitFor(() => expect(navigation).toHaveBeenCalledOnce());
    const second = provider.openOrFocusWorkbench("http://127.0.0.1:8002/");
    const firstRejected = expect(first).rejects.toThrow("Workbench open or focus blocked while closing");
    const secondRejected = expect(second).rejects.toThrow("Workbench open or focus blocked while closing");
    blocked = true;
    release();
    await Promise.all([firstRejected, secondRejected]);
    expect(window.loadedUrls).toEqual(["http://127.0.0.1:8000/"]);
    expect(window.showCount).toBe(0);
    expect(window.focusCount).toBe(0);
    expect(create).toHaveBeenCalledOnce();

    blocked = false;
    await provider.openOrFocusWorkbench("http://127.0.0.1:8002/");
    expect(window.showCount).toBe(1);
    expect(window.focusCount).toBe(1);
  });

  it("does not create or present an error status if pending navigation fails while closing", async () => {
    let blocked = false;
    let rejectLoad!: (error: Error) => void;
    const window = new FakeWindow(45, "", 4545);
    const navigation = vi.spyOn(window, "loadURL").mockImplementationOnce(() => new Promise<void>((_, reject) => { rejectLoad = reject; }));
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: () => window,
      shouldBlockWorkbenchOpen: () => blocked
    });
    const first = provider.openOrFocusWorkbench();
    await vi.waitFor(() => expect(navigation).toHaveBeenCalledOnce());
    const rejected = expect(first).rejects.toThrow("Workbench open or focus blocked while closing");
    blocked = true;
    rejectLoad(new Error("ERR_CONNECTION_REFUSED"));
    await rejected;
    expect(navigation).toHaveBeenCalledOnce();
    expect(window.showCount).toBe(0);
    expect(window.focusCount).toBe(0);
  });

  it("rechecks the gate when a queued open resumes after successful navigation", async () => {
    let blocked = false;
    let releaseReport!: () => void;
    const reportPending = new Promise<void>(resolve => { releaseReport = resolve; });
    const report = vi.fn(() => reportPending);
    const window = new FakeWindow(46, "", 4646);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: () => window,
      reportState: report,
      shouldBlockWorkbenchOpen: () => blocked
    });
    const first = provider.openOrFocusWorkbench();
    await vi.waitFor(() => expect(report).toHaveBeenCalledOnce());
    const second = provider.openOrFocusWorkbench("http://127.0.0.1:8002/");
    const firstRejected = expect(first).rejects.toThrow("Workbench open or focus blocked while closing");
    const secondRejected = expect(second).rejects.toThrow("Workbench open or focus blocked while closing");
    blocked = true;
    releaseReport();
    await firstRejected;
    await secondRejected;
    expect(window.loadedUrls).toEqual(["http://127.0.0.1:8000/"]);
    expect(window.showCount).toBe(1);
    expect(window.focusCount).toBe(1);
  });
});

describe("Electron window provider state", () => {
  it("waits for the user to close a captured window during natural-only retirement", async () => {
    const window = new FakeWindow(290, "", 1290);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: () => window, listAllWindows: () => [window], hungCloseDestroyAfterMs: 0,
    });
    await provider.openOrFocusInstanceWorkbench({ instanceId: "target", url: "http://127.0.0.1:8001/" });
    const captured = provider.captureWorkbenchWindowRetirement(provider.completeWorkbenchWindowInventory()[0], { naturalOnly: true })!;
    expect(await captured.close()).toBe(false);
    expect(window.closeCount).toBe(0);
    expect(window.destroyCount).toBe(0);
    expect(window.isDestroyed()).toBe(false);
    window.close(); // Simulate an independently initiated user close.
    expect(await captured.close()).toBe(true);
  });

  it("closes only the captured unready instance without touching other windows", async () => {
    const target = new FakeWindow(291, "", 1291), other = new FakeWindow(292, "", 1292);
    let release!: () => void;
    const waiting = new Promise<void>(resolve => { release = resolve; });
    const load = target.loadURL.bind(target);
    target.loadURL = async url => { await waiting; await load(url); };
    let created = 0;
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: () => created++ === 0 ? target : other,
      listAllWindows: () => [target, other], shouldInterceptInstanceClose: () => true,
    });
    const opening = provider.openOrFocusInstanceWorkbench({ instanceId: "target", url: "http://127.0.0.1:8001/" });
    const openingFailure = expect(opening).rejects.toThrow();
    await provider.openOrFocusInstanceWorkbench({ instanceId: "other", url: "http://127.0.0.1:8002/" });
    const row = provider.completeWorkbenchWindowInventory().find(item => item.instanceId === "target")!;
    expect(row.ready).toBe(false);
    const captured = provider.captureWorkbenchWindowRetirement(row)!;
    expect(await captured.close()).toBe(true);
    expect(captured.isClosed()).toBe(true);
    expect(other.isDestroyed()).toBe(false);
    release(); await openingFailure;
  });

  it("does not close a captured window after its document identity changes", async () => {
    const window = new FakeWindow(293, "", 1293);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: () => window, listAllWindows: () => [window],
    });
    await provider.openOrFocusInstanceWorkbench({ instanceId: "target", url: "http://127.0.0.1:8001/" });
    const captured = provider.captureWorkbenchWindowRetirement(provider.completeWorkbenchWindowInventory()[0])!;
    window.emit("webContents:did-start-navigation", { isMainFrame: true, isSameDocument: false });
    expect(await captured.close()).toBe(false);
    expect(window.closeCount).toBe(0);
    expect(window.isDestroyed()).toBe(false);
  });

  it("inventories live unready main and instance windows and never hides an unattributed window", async () => {
    const main = new FakeWindow(201, "", 1201), branch = new FakeWindow(202, "", 1202);
    const unknown = new FakeWindow(203, "", 1203), destroyed = new FakeWindow(204, "", 1204);
    destroyed.destroy();
    let release!: () => void;
    const pending = new Promise<void>(resolve => { release = resolve; });
    const loadMain = main.loadURL.bind(main), loadBranch = branch.loadURL.bind(branch);
    main.loadURL = async url => { await pending; await loadMain(url); };
    branch.loadURL = async url => { await pending; await loadBranch(url); };
    let n = 0;
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: () => n++ === 0 ? main : branch,
      listAllWindows: () => [main, branch, unknown, destroyed],
    });
    const a = provider.openOrFocusWorkbench();
    await vi.waitFor(() => expect(n).toBe(1));
    const b = provider.openOrFocusInstanceWorkbench({ instanceId: "branch", url: "http://127.0.0.1:8001/" });
    await vi.waitFor(() => expect(n).toBe(2));
    expect(provider.completeWorkbenchWindowInventory()).toEqual([
      expect.objectContaining({ kind: "main", instanceId: "main", windowId: 201, rendererProcessId: 1201, ready: false }),
      expect.objectContaining({ kind: "instance", instanceId: "branch", windowId: 202, rendererProcessId: 1202, ready: false }),
      expect.objectContaining({ kind: "unattributed", instanceId: null, windowId: 203, rendererProcessId: 1203, ready: false }),
    ]);
    release(); await a; await b;
    branch.destroy();
    expect(provider.completeWorkbenchWindowInventory().map(row => row.windowId)).toEqual([201, 203]);
  });

  it("rejects unavailable or changing window inventories instead of inferring closure", async () => {
    const window = new FakeWindow(210, "", 1210);
    const withoutInventory = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000");
    expect(() => withoutInventory.completeWorkbenchWindowInventory()).toThrow("WORKBENCH_WINDOW_INVENTORY_UNAVAILABLE");
    let calls = 0;
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: () => window,
      listAllWindows: () => ++calls === 1 ? [window] : [],
    });
    await provider.openOrFocusWorkbench();
    expect(() => provider.completeWorkbenchWindowInventory()).toThrow("WORKBENCH_WINDOW_INVENTORY_UNAVAILABLE");
    calls = 0;
    window.webContents.getOSProcessId = () => ++calls === 1 ? 1210 : 1211;
    const changing = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      listAllWindows: () => [window],
    });
    expect(() => changing.completeWorkbenchWindowInventory()).toThrow("WORKBENCH_WINDOW_INVENTORY_UNAVAILABLE");
  });

  it("marks an already-ready instance unready during its next navigation", async () => {
    const window = new FakeWindow(211, "", 1211);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: () => window, listAllWindows: () => [window],
    });
    await provider.openOrFocusInstanceWorkbench({ instanceId: "branch", url: "http://127.0.0.1:8001/" });
    expect(provider.completeWorkbenchWindowInventory()[0]?.ready).toBe(true);
    let release!: () => void;
    const blocked = new Promise<void>(resolve => { release = resolve; });
    const original = window.loadURL.bind(window);
    window.loadURL = async url => { await blocked; await original(url); };
    const navigating = provider.openOrFocusInstanceWorkbench({ instanceId: "branch", url: "http://127.0.0.1:8002/" });
    expect(provider.completeWorkbenchWindowInventory()[0]?.ready).toBe(false);
    release(); await navigating;
    expect(provider.completeWorkbenchWindowInventory()[0]?.ready).toBe(true);
  });

  it("rejects a window destroyed during the observation", () => {
    const window = new FakeWindow(212, "", 1212);
    window.webContents.getURL = () => { window.destroy(); return ""; };
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      listAllWindows: () => [window],
    });
    expect(() => provider.completeWorkbenchWindowInventory()).toThrow("WORKBENCH_WINDOW_INVENTORY_UNAVAILABLE");
  });

  it("rechecks instance admission after navigation without presenting or destroying the owned window", async () => {
    const branch = new FakeWindow(43, "", 4343);
    let unblock!: () => void;
    let entered!: () => void;
    const navigation = new Promise<void>(resolve => { unblock = resolve; });
    const started = new Promise<void>(resolve => { entered = resolve; });
    const original = branch.loadURL.bind(branch);
    branch.loadURL = async url => { entered(); await navigation; await original(url); };
    let blocked = false;
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: () => branch,
      assertInstanceOpenAllowed: () => { if (blocked) throw new Error("sealed"); },
    });
    const opening = provider.openOrFocusInstanceWorkbench({ instanceId: "branch", url: "http://127.0.0.1:8001/" });
    await started; blocked = true; unblock();
    await expect(opening).rejects.toThrow("sealed");
    expect(branch.showCount).toBe(0);
    expect(branch.focusCount).toBe(0);
    expect(branch.destroyCount).toBe(0);
    expect(provider.instanceWindowStates()).toEqual([expect.objectContaining({ instanceId: "branch", open: true })]);
  });
  it("never revives a notification target after A to B to A or a document refresh", async () => {
    const window = new FakeWindow(41, "", 4141);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: () => window,
    });
    await provider.openOrFocusWorkbench();
    const first = provider.notificationTargetForSender(window.webContents, "http://127.0.0.1:8000/")!;
    await provider.openOrFocusWorkbench("http://127.0.0.1:8001/");
    await provider.openOrFocusWorkbench("http://127.0.0.1:8000/");
    expect(first.isLive()).toBe(false);
    expect(first.sendToWorkbench("old", {})).toBe(false);
    const current = provider.notificationTargetForSender(window.webContents, "http://127.0.0.1:8000/")!;
    window.emit("webContents:did-start-navigation", { isMainFrame: true, isSameDocument: true });
    expect(current.isLive()).toBe(true);
    window.emit("webContents:did-start-navigation", { isMainFrame: false, isSameDocument: false });
    expect(current.isLive()).toBe(true);
    window.emit("webContents:did-start-navigation", { isMainFrame: true, isSameDocument: false });
    expect(current.isLive()).toBe(false);
    expect(current.sendToWorkbench("before-refresh", {})).toBe(false);
    const outgoingDuringNavigation = provider.notificationTargetForSender(window.webContents, "http://127.0.0.1:8000/")!;
    window.emit("webContents:did-navigate", {});
    expect(outgoingDuringNavigation.isLive()).toBe(false);
    const afterRefresh = provider.notificationTargetForSender(window.webContents, "http://127.0.0.1:8000/")!;
    expect(afterRefresh.sendToWorkbench("after-refresh", {})).toBe(true);
    window.emit("webContents:render-process-gone");
    expect(afterRefresh.isLive()).toBe(false);
  });

  it("never routes a closed instance's target to a recreated window", async () => {
    const old = new FakeWindow(41, "", 4141), replacement = new FakeWindow(42, "", 4242);
    let next = 0;
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: () => next++ === 0 ? old : replacement,
    });
    await provider.openOrFocusInstanceWorkbench({ instanceId: "branch", url: "http://127.0.0.1:8000/" });
    const target = provider.notificationTargetForSender(old.webContents, "http://127.0.0.1:8000/")!;
    await provider.closeInstanceWorkbench("branch");
    await provider.openOrFocusInstanceWorkbench({ instanceId: "branch", url: "http://127.0.0.1:8000/" });
    expect(target.isLive()).toBe(false);
    expect(target.sendToWorkbench("old", {})).toBe(false);
    expect(replacement.sentIpc).toEqual([]);
    expect(provider.notificationTargetForSender(replacement.webContents, "http://127.0.0.1:8000/")?.isLive()).toBe(true);
  });
  it("keeps distinct WebContents identities when workbench windows share an origin", async () => {
    const main = new FakeWindow(42, "", 4242);
    const branch = new FakeWindow(43, "", 4343);
    let next = 0;
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: () => next++ === 0 ? main : branch,
    });
    await provider.openOrFocusWorkbench();
    await provider.openOrFocusInstanceWorkbench({ instanceId: "branch", url: "http://127.0.0.1:8000/" });
    expect(provider.trustedWorkbenchInstanceForSender(main.webContents, "http://127.0.0.1:8000/chat")).toBe("main");
    expect(provider.trustedWorkbenchInstanceForSender(branch.webContents, "http://127.0.0.1:8000/chat")).toBe("branch");
    await provider.closeInstanceWorkbench("branch");
    expect(provider.trustedWorkbenchInstanceForSender(branch.webContents, "http://127.0.0.1:8000/chat")).toBeNull();
  });
  it("binds branch IPC and notification focus, click and attention to its registered WebContents", async () => {
    const main = new FakeWindow(42, "", 4242);
    const branch = new FakeWindow(43, "", 4343);
    const clearAttention = vi.fn();
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: url => new URL(url).port === "8001" ? branch : main,
      onWorkbenchFocusAttentionClear: clearAttention,
    });
    await provider.openOrFocusWorkbench();
    await provider.openOrFocusInstanceWorkbench({ instanceId: "branch", url: "http://127.0.0.1:8001/" });
    branch.blur();
    expect(provider.trustedWorkbenchInstanceForSender(main.webContents, "http://127.0.0.1:8000/chat")).toBe("main");
    expect(provider.trustedWorkbenchInstanceForSender(branch.webContents, "http://127.0.0.1:8001/chat")).toBe("branch");
    expect(provider.trustedWorkbenchInstanceForSender(main.webContents, "http://127.0.0.1:8001/chat")).toBeNull();
    expect(provider.trustedWorkbenchInstanceForSender({ ...branch.webContents }, "http://127.0.0.1:8001/chat")).toBeNull();
    expect(provider.trustedWorkbenchOrigin(branch.webContents, "http://127.0.0.1:8001/chat")).toBe("http://127.0.0.1:8001");
    expect(provider.trustedWorkbenchOrigin(main.webContents, "http://127.0.0.1:8001/chat")).toBeNull();
    expect(provider.trustedWorkbenchOrigin({ ...branch.webContents }, "http://127.0.0.1:8001/chat")).toBeNull();
    const target = provider.notificationTargetForSender(branch.webContents, "http://127.0.0.1:8001/")!;
    expect(target.isWorkbenchFocused()).toBe(false);
    target.setWorkbenchAttention({ unreadCount: 1, flash: true });
    expect(branch.flashCalls.at(-1)).toBe(true);
    expect(main.flashCalls).toEqual([]);
    const mainFocus = main.focusCount;
    await target.focusWorkbench();
    branch.emit("focus");
    expect(clearAttention).toHaveBeenLastCalledWith(branch.webContents);
    expect(branch.flashCalls.at(-1)).toBe(false);
    expect(target.sendToWorkbench("opened", { sessionId: "branch-session" })).toBe(true);
    expect(branch.sentIpc).toEqual([{ channel: "opened", payload: { sessionId: "branch-session" } }]);
    expect(main.focusCount).toBe(mainFocus);
    expect(main.sentIpc).toEqual([]);
    await branch.loadURL("http://127.0.0.1:9999/");
    expect(provider.trustedWorkbenchOrigin(branch.webContents, "http://127.0.0.1:8001/")).toBeNull();
    expect(provider.trustedWorkbenchInstanceForSender(branch.webContents, "http://127.0.0.1:8001/")).toBeNull();
    expect(target.sendToWorkbench("opened", {})).toBe(false);
    await target.focusWorkbench();
    expect(main.focusCount).toBe(mainFocus);
    await provider.openOrFocusInstanceWorkbench({ instanceId: "branch", url: "http://127.0.0.1:8002/", present: false });
    const replacement = provider.notificationTargetForSender(branch.webContents, "http://127.0.0.1:8002/")!;
    expect(target.sendToWorkbench("old-toast", {})).toBe(false);
    expect(replacement.sendToWorkbench("new-toast", {})).toBe(true);
    expect(branch.sentIpc.at(-1)).toEqual({ channel: "new-toast", payload: {} });
    branch.destroy();
    expect(target.isWorkbenchFocused()).toBe(false);
  });
  it.each(["main", "branch"])("focuses and delivers only to the %s workbench owning the assistant origin", async owner => {
    const main = new FakeWindow(42, "", 4242);
    const branch = new FakeWindow(43, "", 4343);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: url => new URL(url).port === "8001" ? branch : main,
    });
    await provider.openOrFocusWorkbench();
    await provider.openOrFocusInstanceWorkbench({ instanceId: "worktree:assistant", url: "http://127.0.0.1:8001/personal-assistant" });
    const mainFocus = main.focusCount;
    const branchFocus = branch.focusCount;
    const payload = { sessionId: "owned-session" };
    const origin = owner === "main" ? "http://127.0.0.1:8000" : "http://127.0.0.1:8001";
    expect(provider.focusAndSendToWorkbenchOrigin(origin, "conversation:opened", payload)).toBe(true);
    expect(main.focusCount - mainFocus).toBe(owner === "main" ? 1 : 0);
    expect(branch.focusCount - branchFocus).toBe(owner === "branch" ? 1 : 0);
    expect((owner === "main" ? main : branch).sentIpc).toEqual([{ channel: "conversation:opened", payload }]);
    expect((owner === "main" ? branch : main).sentIpc).toEqual([]);
    expect(branch.loadedUrls).toEqual(["http://127.0.0.1:8001/personal-assistant"]);
  });
  it("does not open or deliver when the matching registered owner is absent or no longer live", async () => {
    const main = new FakeWindow(42, "", 4242);
    const branch = new FakeWindow(43, "", 4343);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: url => new URL(url).port === "8001" ? branch : main,
    });
    await provider.openOrFocusWorkbench();
    expect(provider.focusAndSendToWorkbenchOrigin("http://127.0.0.1:8001", "conversation:opened", {})).toBe(false);
    await provider.openOrFocusInstanceWorkbench({ instanceId: "worktree:assistant", url: "http://127.0.0.1:8001/" });
    branch.destroy();
    expect(provider.focusAndSendToWorkbenchOrigin("http://127.0.0.1:8001", "conversation:opened", {})).toBe(false);
    expect(main.sentIpc).toEqual([]);
    expect(branch.sentIpc).toEqual([]);
  });
  it("rejects ambiguous owners and a target whose live origin changed", async () => {
    const main = new FakeWindow(42, "", 4242);
    const branch = new FakeWindow(43, "", 4343);
    let creation = 0;
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: () => creation++ === 0 ? main : branch,
    });
    await provider.openOrFocusWorkbench();
    await provider.openOrFocusInstanceWorkbench({ instanceId: "worktree:duplicate", url: "http://127.0.0.1:8000/" });
    expect(provider.focusAndSendToWorkbenchOrigin("http://127.0.0.1:8000", "conversation:opened", {})).toBe(false);
    await provider.openOrFocusInstanceWorkbench({ instanceId: "worktree:duplicate", url: "http://127.0.0.1:8001/" });
    await branch.loadURL("http://127.0.0.1:8002/");
    expect(provider.focusAndSendToWorkbenchOrigin("http://127.0.0.1:8001", "conversation:opened", {})).toBe(false);
    expect(main.sentIpc).toEqual([]);
    expect(branch.sentIpc).toEqual([]);
  });
  it("uses electron as the provider authority", () => {
    expect(closedWindowState("workbench")).toEqual({
      role: "workbench",
      provider: "electron",
      open: false,
      focused: false,
      windowId: 0,
      rendererProcessId: 0,
      url: ""
    });
  });

  it("reuses an open workbench window and focuses it", async () => {
    const windows: FakeWindow[] = [];
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: (url) => {
        const window = new FakeWindow(42, url, 4242);
        windows.push(window);
        return window;
      },
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070)
    });

    const first = await provider.openOrFocusWorkbench();
    const second = await provider.openOrFocusWorkbench();

    expect(windows).toHaveLength(1);
    expect(windows[0].focusCount).toBe(2);
    expect(second).toEqual(first);
    expect(second).toMatchObject({
      role: "workbench",
      provider: "electron",
      open: true,
      focused: true,
      windowId: 42,
      rendererProcessId: 4242,
      url: "http://127.0.0.1:8000/"
    });
  });

  it("opens an isolated instance window without navigating the current workbench", async () => {
    const primary = new FakeWindow(42, "", 4242);
    const isolated = new FakeWindow(99, "", 9999);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8002", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: (url, _paths, options) => {
        if (String(url).includes(":8004")) {
          if (options?.title) {
            isolated.setTitle(options.title);
          }
          return isolated;
        }
        return primary;
      }
    });

    await provider.openOrFocusWorkbench("http://127.0.0.1:8002/");
    const instance = await provider.openOrFocusInstanceWorkbench({
      instanceId: "worktree:task",
      url: "http://127.0.0.1:8004/",
      title: "branch+task 台"
    });

    expect(primary.loadedUrls).toEqual(["http://127.0.0.1:8002/"]);
    expect(isolated.loadedUrls).toEqual(["http://127.0.0.1:8004/"]);
    expect(isolated.title).toBe("branch+task 台");
    expect(isolated.showCount).toBe(1);
    expect(instance).toMatchObject({
      open: true,
      instanceId: "worktree:task",
      title: "branch+task 台",
      url: "http://127.0.0.1:8004/",
      rendererProcessId: 9999
    });
    expect(provider.snapshot().workbench.url).toBe("http://127.0.0.1:8002/");

    await provider.closeInstanceWorkbench("worktree:task");
    expect(isolated.closeCount).toBe(1);
    expect(provider.snapshot().workbench.open).toBe(true);
  });

  it("does not pin legacy branch labels over the renderer's environment title", async () => {
    const isolated = new FakeWindow(99, "", 9999);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8002", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => isolated
    });
    await provider.openOrFocusInstanceWorkbench({
      instanceId: "worktree:release", url: "http://127.0.0.1:8004/",
      title: "Vibelution 测试工作台 · vibe-4905058f4"
    });
    isolated.setTitle("Vibelution 工作台");
    isolated.emit("page-title-updated", { preventDefault: () => { throw new Error("unexpected title lock"); } });
    expect(isolated.title).toBe("Vibelution 工作台");
  });

  it("keeps presenting an isolated instance window by default and when present is true", async () => {
    const isolated = new FakeWindow(99, "", 9999);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8002", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => isolated
    });

    await provider.openOrFocusInstanceWorkbench({
      instanceId: "worktree:task",
      url: "http://127.0.0.1:8004/"
    });
    expect(isolated.showCount).toBe(1);
    expect(isolated.focusCount).toBe(1);

    await provider.openOrFocusInstanceWorkbench({
      instanceId: "worktree:task",
      url: "http://127.0.0.1:8004/",
      present: true
    });
    expect(isolated.showCount).toBe(2);
    expect(isolated.focusCount).toBe(2);
  });

  it("loads a hidden-presentation instance window without show, restore, or focus", async () => {
    const isolated = new FakeWindow(99, "", 9999);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8002", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => isolated
    });

    const state = await provider.openOrFocusInstanceWorkbench({
      instanceId: "worktree:task",
      url: "http://127.0.0.1:8004/",
      present: false
    });

    expect(isolated.showCount).toBe(0);
    expect(isolated.focusCount).toBe(0);
    expect(isolated.restoreCount).toBe(0);
    expect(isolated.loadedUrls).toEqual(["http://127.0.0.1:8004/"]);
    expect(state).toMatchObject({ open: true, focused: false, instanceId: "worktree:task" });

    // A later default (present) call still restores focus on demand.
    await provider.openOrFocusInstanceWorkbench({
      instanceId: "worktree:task",
      url: "http://127.0.0.1:8004/"
    });
    expect(isolated.showCount).toBe(1);
    expect(isolated.focusCount).toBe(1);
  });

  it("intercepts an isolated instance X and coalesces repeated close requests", async () => {
    const isolated = new FakeWindow(99, "", 9999, false);
    const closeRequests: string[] = [];
    let release: (() => void) | null = null;
    const closePending = new Promise<void>((resolve) => {
      release = () => resolve();
    });
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8002", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => isolated,
      onInstanceCloseRequest: async (instanceId) => {
        closeRequests.push(instanceId);
        await closePending;
      }
    });

    await provider.openOrFocusInstanceWorkbench({
      instanceId: "worktree:task",
      url: "http://127.0.0.1:8004/"
    });

    const firstClose = { preventDefault: vi.fn() };
    isolated.emit("close", firstClose);
    const secondClose = { preventDefault: vi.fn() };
    isolated.emit("close", secondClose);

    expect(firstClose.preventDefault).toHaveBeenCalledTimes(1);
    expect(secondClose.preventDefault).toHaveBeenCalledTimes(1);
    expect(closeRequests).toEqual(["worktree:task"]);
    expect(isolated.closeCount).toBe(0);

    release?.();
    await closePending;
  });

  it("routes a renderer close only to its own managed isolated window", async () => {
    const isolated = new FakeWindow(99, "", 9999);
    const closeRequest = vi.fn();
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8002", {
      createWorkbenchWindow: () => isolated,
      onInstanceCloseRequest: closeRequest
    });
    await provider.openOrFocusInstanceWorkbench({ instanceId: "worktree:task", url: "http://127.0.0.1:8004/" });
    expect(() => provider.requestRendererWorkbenchClose(98, "http://127.0.0.1:8004/chat")).toThrow("managed workbench");
    expect(() => provider.requestRendererWorkbenchClose(99, "http://127.0.0.1:8002/chat")).toThrow("managed workbench");
    expect(closeRequest).not.toHaveBeenCalled();
    provider.requestRendererWorkbenchClose(99, "http://127.0.0.1:8004/chat?session=test");
    expect(closeRequest).toHaveBeenCalledWith("worktree:task");
    expect(isolated.isDestroyed()).toBe(false);
  });

  it("routes a main renderer close through the existing transactional interceptor", async () => {
    const mainWindow = new FakeWindow(42, "", 4242);
    const closeRequest = vi.fn();
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8002", {
      createWorkbenchWindow: () => mainWindow,
      shouldInterceptWorkbenchClose: () => true,
      onWorkbenchCloseRequest: closeRequest
    });
    await provider.openOrFocusWorkbench();
    provider.requestRendererWorkbenchClose(42, "http://127.0.0.1:8002/chat");
    expect(closeRequest).toHaveBeenCalledOnce();
    expect(mainWindow.isDestroyed()).toBe(false);
  });

  it("allows an authorized isolated close without starting another stop request", async () => {
    const isolated = new FakeWindow(99, "", 9999);
    const closeRequests: string[] = [];
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8002", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => isolated,
      onInstanceCloseRequest: (instanceId) => {
        closeRequests.push(instanceId);
      }
    });

    await provider.openOrFocusInstanceWorkbench({
      instanceId: "worktree:task",
      url: "http://127.0.0.1:8004/"
    });
    await provider.closeInstanceWorkbench("worktree:task");

    expect(isolated.closeCount).toBe(1);
    expect(closeRequests).toEqual([]);
    expect(provider.instanceWindowStates()).toEqual([]);
  });

  it("acknowledges an absent workbench without waiting for its state mirror", async () => {
    const reportState = vi.fn(() => new Promise<void>(() => undefined));
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8002", { reportState });
    let observed: { open: boolean } | undefined;
    void provider.approveWorkbenchCloseOnce().then((state) => { observed = state; });
    await Promise.resolve();
    await Promise.resolve();
    expect(observed?.open).toBe(false);
    expect(reportState).toHaveBeenCalledOnce();
  });

  it("does not reopen from a queued navigation after close completes and reporting resumes", async () => {
    let releaseReport!: () => void;
    const reported = new Promise<void>((resolve) => { releaseReport = resolve; });
    const window = new FakeWindow(47, "", 4747);
    const create = vi.fn(() => window);
    const reportState = vi.fn((state: { open: boolean }) => state.open ? reported : Promise.resolve());
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: create, reportState
    });
    const first = provider.openOrFocusWorkbench().catch((error: unknown) => error);
    for (let i = 0; i < 8; i += 1) await Promise.resolve();
    const second = provider.openOrFocusWorkbench().catch((error: unknown) => error);
    await provider.approveWorkbenchCloseOnce();
    releaseReport();
    expect(await first).toBeInstanceOf(Error);
    expect(await second).toBeInstanceOf(Error);
    expect(create).toHaveBeenCalledOnce();
    expect(window.isDestroyed()).toBe(true);
  });

  it("does not recreate an error window when an old navigation fails after close", async () => {
    let rejectLoad!: (error: Error) => void;
    const window = new FakeWindow(45, "", 4545);
    const load = vi.spyOn(window, "loadURL").mockImplementationOnce(() => new Promise<void>((_, reject) => { rejectLoad = reject; }));
    const create = vi.fn(() => window);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: create
    });
    const navigation = provider.openOrFocusWorkbench();
    await Promise.resolve();
    window.destroy();
    rejectLoad(new Error("navigation interrupted"));
    await expect(navigation).rejects.toThrow();
    expect(create).toHaveBeenCalledOnce();
    expect(load).toHaveBeenCalledOnce();
    expect(window.showCount).toBe(0);
  });

  it("leaves a synchronously failing workbench close retryable", async () => {
    const window = new FakeWindow(46, "", 4646);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createWorkbenchWindow: () => window
    });
    await provider.openOrFocusWorkbench();
    const close = vi.spyOn(window, "close").mockImplementationOnce(() => { throw new Error("close failed"); });
    window.destroyError = new Error("destroy failed");
    expect((await provider.approveWorkbenchCloseOnce()).open).toBe(true);
    expect(provider.isWorkbenchCloseInFlight()).toBe(false);
    close.mockRestore();
    window.destroyError = null;
    expect((await provider.approveWorkbenchCloseOnce()).open).toBe(false);
  });

  it("retains and reports an isolated window when forced destruction fails, then allows retry", async () => {
    const isolated = new FakeWindow(99, "", 9999, false);
    isolated.destroyError = new Error("destroy failed");
    const createWorkbenchWindow = vi.fn(() => isolated);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8002", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow,
      hungCloseDestroyAfterMs: 0,
    });

    const opened = await provider.openOrFocusInstanceWorkbench({
      instanceId: "worktree:task",
      url: "http://127.0.0.1:8004/",
    });
    await expect(provider.closeInstanceWorkbench("worktree:task")).rejects.toThrow("could not be closed");

    expect(isolated.isDestroyed()).toBe(false);
    expect(provider.instanceWindowStates()).toEqual([{
      instanceId: "worktree:task",
      open: true,
      url: "http://127.0.0.1:8004/",
      rendererProcessId: 9999,
    }]);
    expect(await provider.openOrFocusInstanceWorkbench({
      instanceId: "worktree:task",
      url: "http://127.0.0.1:8004/",
    })).toMatchObject({ windowId: opened.windowId, open: true });
    expect(createWorkbenchWindow).toHaveBeenCalledTimes(1);

    isolated.destroyError = null;
    await expect(provider.closeInstanceWorkbench("worktree:task")).resolves.toMatchObject({
      open: false,
      instanceId: "worktree:task",
    });
    expect(isolated.isDestroyed()).toBe(true);
    expect(provider.instanceWindowStates()).toEqual([]);
  });

  it("allows an isolated close without interception after shell shutdown is approved", async () => {
    const isolated = new FakeWindow(99, "", 9999);
    const closeRequests: string[] = [];
    let shutdownApproved = false;
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8002", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => isolated,
      shouldInterceptInstanceClose: () => !shutdownApproved,
      onInstanceCloseRequest: (instanceId) => {
        closeRequests.push(instanceId);
      }
    });

    await provider.openOrFocusInstanceWorkbench({
      instanceId: "worktree:task",
      url: "http://127.0.0.1:8004/"
    });
    shutdownApproved = true;

    const closeEvent = { preventDefault: vi.fn() };
    isolated.emit("close", closeEvent);

    expect(closeEvent.preventDefault).not.toHaveBeenCalled();
    expect(closeRequests).toEqual([]);
    expect(isolated.closeCount).toBe(0);
  });

  it("keeps the current instance title when a reused window receives a page title update", async () => {
    const isolated = new FakeWindow(99, "", 9999);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8002", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => isolated
    });

    await provider.openOrFocusInstanceWorkbench({
      instanceId: "worktree:task",
      url: "http://127.0.0.1:8004/",
      title: "首次标题"
    });
    const second = await provider.openOrFocusInstanceWorkbench({
      instanceId: "worktree:task",
      url: "http://127.0.0.1:8004/",
      title: "当前标题"
    });

    const event = { preventDefault: vi.fn() };
    isolated.emit("page-title-updated", event, "页面标题");

    expect(event.preventDefault).toHaveBeenCalledTimes(1);
    expect(isolated.title).toBe("当前标题");
    expect(second).toMatchObject({ instanceId: "worktree:task", title: "当前标题" });
  });

  it("navigates to a refreshed Workbench URL before revealing or reporting the window", async () => {
    const reports: Array<{ open: boolean; url: string }> = [];
    const workbenchWindow = new FakeWindow(42, "", 0);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow,
      reportState: (state) => reports.push({ open: state.open, url: state.url })
    });

    const state = await provider.openOrFocusWorkbench("http://127.0.0.1:8002/");

    expect(workbenchWindow.loadedUrls).toEqual(["http://127.0.0.1:8002/"]);
    expect(workbenchWindow.showCount).toBe(1);
    expect(workbenchWindow.focusCount).toBe(1);
    expect(state).toMatchObject({
      role: "workbench",
      open: true,
      url: "http://127.0.0.1:8002/"
    });
    expect(reports).toEqual([{ open: true, url: "http://127.0.0.1:8002/" }]);
  });

  it("never force-navigates a same-origin page: open actions must not bounce user routing (SCI-049)", async () => {
    const workbenchWindow = new FakeWindow(42, "", 0);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow
    });

    await provider.openOrFocusWorkbench();
    expect(workbenchWindow.loadedUrls).toEqual(["http://127.0.0.1:8000/"]);

    // The user escaped the restored page inside the app (pushState deep link).
    await workbenchWindow.loadURL("http://127.0.0.1:8000/teams?questionId=Q-1&runId=run-1");

    // A bare refocus and a stale persisted deep path (open_workbench converge)
    // must both stay on the user's page: only cross-origin targets reload.
    await provider.openOrFocusWorkbench();
    await provider.openOrFocusWorkbench("http://127.0.0.1:8000/chat?session=abc");

    expect(workbenchWindow.loadedUrls).toEqual([
      "http://127.0.0.1:8000/",
      "http://127.0.0.1:8000/teams?questionId=Q-1&runId=run-1"
    ]);
    expect(provider.snapshot().workbench).toMatchObject({
      open: true,
      url: "http://127.0.0.1:8000/teams?questionId=Q-1&runId=run-1"
    });
  });

  it("still navigates an open workbench window when the restored target moves origin", async () => {
    const workbenchWindow = new FakeWindow(42, "", 0);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow
    });

    await provider.openOrFocusWorkbench();
    await provider.openOrFocusWorkbench("http://127.0.0.1:8002/");

    expect(workbenchWindow.loadedUrls).toEqual(["http://127.0.0.1:8000/", "http://127.0.0.1:8002/"]);
  });

  it("keeps an explicit deep URL when a caller requests one (live targets are not stripped)", async () => {
    const workbenchWindow = new FakeWindow(42, "", 0);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow
    });

    await provider.openOrFocusWorkbench("http://127.0.0.1:8002/teams?questionId=Q-1");

    expect(workbenchWindow.loadedUrls).toEqual(["http://127.0.0.1:8002/teams?questionId=Q-1"]);
  });

  it("keeps the window alive through the waiting status when navigation fails, falls back to the error page, and retries in place", async () => {
    const failedWindow = new FakeWindow(42, "", 0, true, new Error("ERR_CONNECTION_REFUSED"));
    const wait = deferredWaitForHttp();
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => failedWindow,
      waitForWorkbenchHttp: wait.fn
    });

    // The original failure still surfaces to the caller (the desktop action
    // stays retryable and the log keeps the root cause).
    await expect(provider.openOrFocusWorkbench("http://127.0.0.1:8002/")).rejects.toThrow("ERR_CONNECTION_REFUSED");

    // The window is never destroyed out from under the user: it presents the
    // bilingual waiting document instead of flashing away, and a bounded
    // recovery poll targets the real origin in the background.
    expect(failedWindow.destroyCount).toBe(0);
    expect(failedWindow.showCount).toBe(1);
    expect(failedWindow.loadedUrls).toHaveLength(2);
    const waitingUrl = failedWindow.loadedUrls[1];
    expect(isWorkbenchWaitingPageUrl(waitingUrl)).toBe(true);
    const waitingHtml = decodeDataUrl(waitingUrl);
    expect(waitingHtml).toContain("正在等待工作台后端启动");
    expect(waitingHtml).toContain("Waiting for the Workbench backend");
    expect(waitingHtml).toContain("127.0.0.1:8002");
    expect(provider.snapshot().workbench).toMatchObject({ open: true });
    expect(wait.calls.map((call) => call.url)).toEqual(["http://127.0.0.1:8002/"]);

    // The waiting window is not a ready workbench page: sends stay disabled.
    expect(provider.sendToWorkbench("channel", {})).toBe(false);

    // The budget runs out: the window swaps to the terminal bilingual error
    // page that carries the original cause, still without being destroyed.
    wait.calls[0].reject(new Error("workbench HTTP was not reachable at http://127.0.0.1:8002/"));
    await vi.waitFor(() => expect(failedWindow.loadedUrls).toHaveLength(3));
    const errorUrl = failedWindow.loadedUrls[2];
    expect(isWorkbenchErrorPageUrl(errorUrl)).toBe(true);
    const errorHtml = decodeDataUrl(errorUrl);
    expect(errorHtml).toContain("工作台暂时无法连接");
    expect(errorHtml).toContain("The Workbench backend is not ready");
    expect(errorHtml).toContain("ERR_CONNECTION_REFUSED");
    expect(failedWindow.destroyCount).toBe(0);
    expect(provider.sendToWorkbench("channel", {})).toBe(false);

    // The next open action reuses the same window and reloads the real origin.
    failedWindow.navigationError = null; // the backend came back
    await expect(provider.openOrFocusWorkbench("http://127.0.0.1:8002/")).resolves.toMatchObject({
      open: true,
      url: "http://127.0.0.1:8002/"
    });
    expect(failedWindow.loadedUrls).toHaveLength(4);
    expect(failedWindow.loadedUrls[3]).toBe("http://127.0.0.1:8002/");
  });

  it("presents the backend-unavailable waiting status on demand without a navigation failure", async () => {
    const workbenchWindow = new FakeWindow(42, "", 0);
    const wait = deferredWaitForHttp();
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow,
      waitForWorkbenchHttp: wait.fn
    });

    const state = await provider.presentWorkbenchErrorStatus({
      origin: "http://127.0.0.1:8000",
      detail: "workbench start outcome is uncertain"
    });

    expect(workbenchWindow.destroyCount).toBe(0);
    expect(workbenchWindow.showCount).toBe(1);
    expect(isWorkbenchWaitingPageUrl(workbenchWindow.loadedUrls[0])).toBe(true);
    expect(state).toMatchObject({ role: "workbench", open: true });
    expect(provider.sendToWorkbench("channel", {})).toBe(false);
    expect(wait.calls.map((call) => call.url)).toEqual(["http://127.0.0.1:8000"]);
  });

  it("cancels same-origin in-page workbench navigations after the first load", async () => {
    const workbenchWindow = new FakeWindow(42, "", 0);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8002", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow
    });

    await provider.openOrFocusWorkbench("http://127.0.0.1:8002/");
    const event = { preventDefault: vi.fn() };
    workbenchWindow.emit("webContents:will-navigate", event, "http://127.0.0.1:8002/teams");
    expect(event.preventDefault).toHaveBeenCalledTimes(1);

    event.preventDefault.mockClear();
    workbenchWindow.emit("webContents:will-navigate", event, "http://127.0.0.1:8002/");
    expect(event.preventDefault).not.toHaveBeenCalled();
  });

  it("does not report an optimistic closed state when BrowserWindow.close is cancelled", async () => {
    const reports: Array<{ open: boolean }> = [];
    const workbenchWindow = new FakeWindow(42, "http://127.0.0.1:8000/", 4242, false);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow,
      reportState: (state) => {
        reports.push({ open: state.open });
      }
    });

    await provider.openOrFocusWorkbench();
    reports.length = 0;

    const stateAfterCloseRequest = await provider.closeWorkbench();

    expect(workbenchWindow.closeCount).toBe(1);
    expect(stateAfterCloseRequest.open).toBe(true);
    expect(reports).toEqual([]);

    workbenchWindow.emit("closed");

    expect(reports).toEqual([{ open: false }]);
  });

  it("intercepts a workbench X until the transactional close is explicitly authorized", async () => {
    const closeRequests: string[] = [];
    const workbenchWindow = new FakeWindow(42, "http://127.0.0.1:8000/", 4242, false);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow,
      shouldInterceptWorkbenchClose: () => true,
      hungCloseDestroyAfterMs: 0,
      onWorkbenchCloseRequest: () => {
        closeRequests.push("workbench");
      }
    });
    await provider.openOrFocusWorkbench();

    const closeEvent = { preventDefault: vi.fn() };
    workbenchWindow.emit("close", closeEvent);

    expect(closeEvent.preventDefault).toHaveBeenCalledTimes(1);
    expect(closeRequests).toEqual(["workbench"]);
    expect(workbenchWindow.closeCount).toBe(0);
    expect(provider.isWorkbenchCloseInFlight()).toBe(true);

    await provider.approveWorkbenchCloseOnce();

    expect(workbenchWindow.closeCount).toBe(1);
    expect(workbenchWindow.destroyCount).toBe(1);
    expect(workbenchWindow.isDestroyed()).toBe(true);
    expect(provider.isWorkbenchCloseInFlight()).toBe(false);
  });

  it("does not start a Workbench close transaction after shell exit is approved", async () => {
    let shellExitApproved = false;
    const closeRequests: string[] = [];
    const workbenchWindow = new FakeWindow(42, "http://127.0.0.1:8000/", 4242, false);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow,
      shouldInterceptWorkbenchClose: () => !shellExitApproved,
      onWorkbenchCloseRequest: () => {
        closeRequests.push("workbench");
      }
    });
    await provider.openOrFocusWorkbench();
    shellExitApproved = true;

    const closeEvent = { preventDefault: vi.fn() };
    workbenchWindow.emit("close", closeEvent);

    expect(closeEvent.preventDefault).not.toHaveBeenCalled();
    expect(closeRequests).toEqual([]);
    expect(provider.isWorkbenchCloseInFlight()).toBe(false);
  });

  it("destroys an authorized Workbench window when close is ignored by a hung renderer", async () => {
    const workbenchWindow = new FakeWindow(42, "http://127.0.0.1:8000/", 4242, false);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow,
      shouldInterceptWorkbenchClose: () => true,
      hungCloseDestroyAfterMs: 0
    });
    await provider.openOrFocusWorkbench();

    const state = await provider.approveWorkbenchCloseOnce();

    expect(workbenchWindow.closeCount).toBe(1);
    expect(workbenchWindow.destroyCount).toBe(1);
    expect(workbenchWindow.isDestroyed()).toBe(true);
    expect(state.open).toBe(false);
    expect(provider.snapshot().workbench.open).toBe(false);
  });

  it.each([0, 150])("bounds hung renderer closure by the remaining global budget of %i ms", async (remainingMs) => {
    vi.useFakeTimers();
    try {
      const window = new FakeWindow(42, "http://127.0.0.1:8000/", 4242, false);
      const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
        createWorkbenchWindow: () => window,
        shouldInterceptWorkbenchClose: () => true
      });
      await provider.openOrFocusWorkbench();
      const closing = provider.approveWorkbenchCloseOnce({ deadlineAt: Date.now() + remainingMs });
      if (remainingMs > 0) {
        await vi.advanceTimersByTimeAsync(remainingMs - 1);
        expect(window.isDestroyed()).toBe(false);
      }
      await vi.advanceTimersByTimeAsync(remainingMs > 0 ? 1 : 0);
      expect((await closing).open).toBe(false);
      expect(window.destroyCount).toBe(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it("does not let a programmatic Workbench close bypass the transactional interceptor", async () => {
    const closeRequests: string[] = [];
    const workbenchWindow = new FakeWindow(42, "http://127.0.0.1:8000/", 4242, false);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow,
      shouldInterceptWorkbenchClose: () => true,
      onWorkbenchCloseRequest: () => {
        closeRequests.push("workbench");
      }
    });
    await provider.openOrFocusWorkbench();

    const state = await provider.closeWorkbench();

    expect(closeRequests).toEqual(["workbench"]);
    expect(workbenchWindow.closeCount).toBe(0);
    expect(state.open).toBe(true);
  });

  it("sends the local close callback while the closed state report is still pending", async () => {
    let releaseReport: (() => void) | null = null;
    let closeCallbacks = 0;
    const workbenchWindow = new FakeWindow(42, "http://127.0.0.1:8000/", 4242);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow,
      reportState: (state) => {
        if (!state.open) {
          return new Promise<void>((resolve) => {
            releaseReport = resolve;
          });
        }
      },
      onWorkbenchClosed: () => {
        closeCallbacks += 1;
      }
    });
    await provider.openOrFocusWorkbench();

    workbenchWindow.emit("closed");

    expect(closeCallbacks).toBe(0);
    await Promise.resolve();
    await Promise.resolve();
    expect(closeCallbacks).toBe(1);
    expect(provider.snapshot().workbench.open).toBe(false);

    releaseReport?.();
    await Promise.resolve();
    await Promise.resolve();
    expect(closeCallbacks).toBe(1);
  });

  it("still sends the final close callback when the closed window state report fails", async () => {
    let closeCallbacks = 0;
    const workbenchWindow = new FakeWindow(42, "http://127.0.0.1:8000/", 4242);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow,
      reportState: (state) => {
        if (!state.open) {
          return Promise.reject(new Error("launcher state report unavailable"));
        }
      },
      onWorkbenchClosed: () => {
        closeCallbacks += 1;
      }
    });
    await provider.openOrFocusWorkbench();

    workbenchWindow.emit("closed");
    await Promise.resolve();
    await Promise.resolve();

    expect(closeCallbacks).toBe(1);
  });

  it("reports Windows session-end signals without treating them as a confirmed window close", async () => {
    const sessionEndEvents: string[] = [];
    const workbenchWindow = new FakeWindow(42, "http://127.0.0.1:8000/", 4242);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow,
      onOsSessionEnd: (event, role) => sessionEndEvents.push(`${event}:${role}`)
    });

    await provider.openOrFocusWorkbench();
    workbenchWindow.emit("query-session-end");
    workbenchWindow.emit("session-end");

    expect(sessionEndEvents).toEqual(["query-session-end:workbench", "session-end:workbench"]);
    expect(provider.snapshot().workbench.open).toBe(true);
  });

  it("keeps the pet entry pending until chat mounts, including on hidden reuse", async () => {
    vi.useFakeTimers();
    try {
      const url = "vibelution-launcher://launcher/launcher/assistant";
      const win = new FakeWindow(7, url, 7070);
      const probe = vi.fn().mockResolvedValueOnce("loading").mockResolvedValue("ready");
      win.webContents.executeJavaScriptInIsolatedWorld = probe;
      const provider = new ElectronWindowProvider(desktopPaths, url, "http://127.0.0.1:8000", {
        createLauncherWindow: () => win,
      });
      const first = provider.openLauncherConversation();
      await vi.advanceTimersByTimeAsync(30);
      expect(win.showCount).toBe(0);
      await vi.advanceTimersByTimeAsync(200);
      await first;
      win.hide();
      probe.mockResolvedValueOnce("loading");
      const again = provider.openLauncherConversation();
      await vi.advanceTimersByTimeAsync(30);
      expect(win.showCount).toBe(1);
      await vi.advanceTimersByTimeAsync(200);
      await again;
      expect(win.showCount).toBe(2);
      expect(win.loadedUrls).toEqual([]);
    } finally { vi.useRealTimers(); }
  });

  it("recovers an empty first document once and lets the user retry after a second failure", async () => {
    vi.useFakeTimers();
    try {
      const url = "vibelution-launcher://launcher/launcher/assistant";
      const win = new FakeWindow(7, url, 7070);
      const probe = vi.fn().mockResolvedValue("empty");
      win.webContents.executeJavaScriptInIsolatedWorld = probe;
      const provider = new ElectronWindowProvider(desktopPaths, url, "http://127.0.0.1:8000", {
        createLauncherWindow: () => win,
      });
      const failed = expect(provider.openLauncherConversation()).rejects.toThrow("ASSISTANT_LAUNCHER_UNAVAILABLE");
      await vi.advanceTimersByTimeAsync(11000);
      await failed;
      expect(win.loadedUrls).toEqual([url]);
      expect(win.showCount).toBe(0);
      probe.mockResolvedValue("ready");
      await provider.openLauncherConversation();
      expect(win.showCount).toBe(1);
    } finally { vi.useRealTimers(); }
  });

  it("recovers a stalled initial navigation and ignores a late probe result", async () => {
    vi.useFakeTimers();
    try {
      const url = "vibelution-launcher://launcher/launcher/assistant";
      const win = new FakeWindow(7, url, 7070);
      let finish!: (state: string) => void;
      const stalled = new Promise<string>(resolve => { finish = resolve; });
      win.webContents.executeJavaScriptInIsolatedWorld = vi.fn()
        .mockReturnValueOnce(stalled).mockResolvedValue("ready");
      const provider = new ElectronWindowProvider(desktopPaths, url, "http://127.0.0.1:8000", {
        createLauncherWindow: () => win,
      });
      const first = provider.openLauncherConversation();
      await vi.advanceTimersByTimeAsync(5200);
      await first;
      finish("ready");
      await vi.advanceTimersByTimeAsync(5000);
      expect(win.loadedUrls).toEqual([url]);
      expect(win.showCount).toBe(1);
    } finally { vi.useRealTimers(); }
  });

  it("bounds a frozen renderer probe and never reloads an unverified resident draft", async () => {
    vi.useFakeTimers();
    try {
      const url = "vibelution-launcher://launcher/launcher/assistant";
      const win = new FakeWindow(7, url, 7070);
      const probe = vi.fn().mockResolvedValue("ready");
      win.webContents.executeJavaScriptInIsolatedWorld = probe;
      const provider = new ElectronWindowProvider(desktopPaths, url, "http://127.0.0.1:8000", {
        createLauncherWindow: () => win,
      });
      await provider.openLauncherConversation();
      win.hide();
      probe.mockReturnValue(new Promise(() => {}));
      const failed = expect(provider.openLauncherConversation()).rejects.toThrow("ASSISTANT_LAUNCHER_UNAVAILABLE");
      await vi.advanceTimersByTimeAsync(11000);
      await failed;
      expect(win.loadedUrls).toEqual([]);
      expect(win.destroyCount).toBe(0);
      expect(win.showCount).toBe(1);
    } finally { vi.useRealTimers(); }
  });

  it("reuses an open launcher window and focuses it for public deep links", async () => {
    const windows: FakeWindow[] = [];
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => {
        const window = new FakeWindow(7, url, 7070);
        windows.push(window);
        return window;
      },
      createWorkbenchWindow: (url) => new FakeWindow(42, url, 4242)
    });

    const first = await provider.openLauncher();
    const second = await provider.openLauncher();
    const [left, right] = await Promise.all([provider.openLauncher(), provider.openLauncher()]);

    expect(windows).toHaveLength(1);
    expect(windows[0].showCount).toBeGreaterThanOrEqual(3);
    expect(windows[0].focusCount).toBeGreaterThanOrEqual(3);
    expect(left).toEqual(right);
    expect(second).toEqual(first);
    expect(second).toMatchObject({
      role: "launcher",
      provider: "electron",
      open: true,
      focused: true,
      windowId: 7,
      rendererProcessId: 7070,
      url: "http://127.0.0.1:8765/launcher"
    });
  });

  it.each([
    ["http://127.0.0.1:8765/launcher", "http://127.0.0.1:8765/launcher/model-connection"],
    ["vibelution-launcher://launcher/launcher/assistant", "vibelution-launcher://launcher/launcher/model-connection"],
  ])("creates a new Launcher directly on the fixed model-connection page for %s", async (baseUrl, expectedUrl) => {
    const create = vi.fn((url: string) => new FakeWindow(7, url, 7070));
    const provider = new ElectronWindowProvider(desktopPaths, baseUrl, "http://127.0.0.1:8000", {
      createLauncherWindow: create,
      createWorkbenchWindow: url => new FakeWindow(42, url, 4242),
    });
    const state = await provider.openLauncherModelConnection();
    expect(create).toHaveBeenCalledExactlyOnceWith(expectedUrl, desktopPaths);
    expect(state).toMatchObject({ role: "launcher", open: true, focused: true, url: expectedUrl });
  });

  it.each([
    ["http://127.0.0.1:8765/launcher", "openLauncherConversation", "http://127.0.0.1:8765/launcher/assistant"],
    ["http://127.0.0.1:8765/launcher", "openLauncherProjects", "http://127.0.0.1:8765/launcher"],
    ["vibelution-launcher://launcher/launcher/assistant", "openLauncherConversation", "vibelution-launcher://launcher/launcher/assistant"],
    ["vibelution-launcher://launcher/launcher/assistant", "openLauncherProjects", "vibelution-launcher://launcher/launcher"],
  ] as const)("creates a new Launcher directly on the fixed destination for %s via %s", async (baseUrl, method, expectedUrl) => {
    const create = vi.fn((url: string) => new FakeWindow(7, url, 7070));
    const provider = new ElectronWindowProvider(desktopPaths, baseUrl, "http://127.0.0.1:8000", {
      createLauncherWindow: create,
      createWorkbenchWindow: url => new FakeWindow(42, url, 4242),
    });
    const state = await provider[method]();
    expect(create).toHaveBeenCalledExactlyOnceWith(expectedUrl, desktopPaths);
    expect(state).toMatchObject({ role: "launcher", open: true, focused: true, url: expectedUrl });
  });

  it("keeps the mounted conversation page without reloading and navigates reused destinations while ordinary open stays put", async () => {
    const launcher = new FakeWindow(7, "http://127.0.0.1:8765/launcher/assistant?draft=local", 7070);
    const create = vi.fn((_url: string) => launcher);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: create,
      createWorkbenchWindow: url => new FakeWindow(42, url, 4242),
    });
    const first = await provider.openLauncherConversation();
    expect(create).toHaveBeenCalledExactlyOnceWith("http://127.0.0.1:8765/launcher/assistant", desktopPaths);
    expect(first.url).toBe("http://127.0.0.1:8765/launcher/assistant?draft=local");
    expect(launcher.loadedUrls).toEqual([]);
    await provider.openLauncherConversation();
    await provider.openLauncher();
    expect(launcher.loadedUrls).toEqual([]);
    const model = await provider.openLauncherModelConnection();
    expect(model.url).toBe("http://127.0.0.1:8765/launcher/model-connection");
    // The form stays mounted until the renderer accepts the requested route.
    await provider.openLauncherConversation();
    await provider.openLauncherProjects();
    expect(launcher.sentIpc).toEqual([
      { channel: IPC_CHANNELS.launcherNavigate, payload: "assistant" },
      { channel: IPC_CHANNELS.launcherNavigate, payload: "projects" },
    ]);
    expect(launcher.loadedUrls).toEqual(["http://127.0.0.1:8765/launcher/model-connection"]);
    expect(create).toHaveBeenCalledOnce();
    expect(launcher.showCount).toBe(6);
    expect(launcher.focusCount).toBe(6);
  });

  it("reuses the launcher for model settings, avoids duplicate navigation, and keeps ordinary open on the current route", async () => {
    const launcher = new FakeWindow(7, "http://127.0.0.1:8765/launcher", 7070);
    const create = vi.fn((_url: string) => launcher);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: create,
      createWorkbenchWindow: url => new FakeWindow(42, url, 4242),
    });
    await provider.openLauncher();
    expect(launcher.loadedUrls).toEqual([]);
    const model = await provider.openLauncherModelConnection();
    expect(launcher.loadedUrls).toEqual(["http://127.0.0.1:8765/launcher/model-connection"]);
    expect(model.url).toBe("http://127.0.0.1:8765/launcher/model-connection");
    await provider.openLauncherModelConnection();
    expect(launcher.loadedUrls).toHaveLength(1);
    const ordinary = await provider.openLauncher();
    expect(launcher.loadedUrls).toHaveLength(1);
    expect(ordinary.url).toBe("http://127.0.0.1:8765/launcher/model-connection");
    expect(launcher.showCount).toBe(4);
    expect(launcher.focusCount).toBe(4);
    expect(create).toHaveBeenCalledExactlyOnceWith("http://127.0.0.1:8765/launcher", desktopPaths);
  });

  it("navigates an adopted launcher to model settings without touching the resident assistant", async () => {
    const pet = new FakeWindow(7, "vibelution-launcher://launcher/launcher-assistant", 7070);
    const launcher = new FakeWindow(8, "vibelution-launcher://launcher/launcher/projects", 8080);
    const create = vi.fn((url: string) => new FakeWindow(9, url, 9090));
    const provider = new ElectronWindowProvider(desktopPaths, "vibelution-launcher://launcher/launcher/assistant", "http://127.0.0.1:8000", {
      createLauncherWindow: create,
      createWorkbenchWindow: url => new FakeWindow(42, url, 4242),
      listLauncherWindows: () => [pet, launcher],
    });
    const state = await provider.openLauncherModelConnection();
    expect(state.windowId).toBe(8);
    expect(launcher.loadedUrls).toEqual(["vibelution-launcher://launcher/launcher/model-connection"]);
    expect(create).not.toHaveBeenCalled();
    expect(pet.loadedUrls).toEqual([]);
    expect(pet.showCount).toBe(0);
    expect(pet.focusCount).toBe(0);
    expect(pet.destroyCount).toBe(0);
  });

  it("serializes mixed Launcher opens so a normal request does not consume the model destination", async () => {
    const windows: FakeWindow[] = [];
    const create = vi.fn((url: string) => {
      const window = new FakeWindow(7, url, 7070);
      windows.push(window);
      return window;
    });
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: create,
      createWorkbenchWindow: url => new FakeWindow(42, url, 4242),
    });
    const ordinary = provider.openLauncher();
    const model = provider.openLauncherModelConnection();
    const [ordinaryState, modelState] = await Promise.all([ordinary, model]);
    expect(create).toHaveBeenCalledExactlyOnceWith("http://127.0.0.1:8765/launcher", desktopPaths);
    expect(windows[0].loadedUrls).toEqual(["http://127.0.0.1:8765/launcher/model-connection"]);
    expect(ordinaryState.url).toBe("http://127.0.0.1:8765/launcher");
    expect(modelState.url).toBe("http://127.0.0.1:8765/launcher/model-connection");
  });

  it("queues a normal open behind a pending model navigation and recovers after navigation failure", async () => {
    const launcher = new FakeWindow(7, "http://127.0.0.1:8765/launcher", 7070);
    const originalLoad = launcher.loadURL.bind(launcher);
    let failNext = true;
    let release!: () => void;
    let hold = false;
    launcher.loadURL = async url => {
      if (failNext) { failNext = false; throw new Error("navigation failed"); }
      if (hold) await new Promise<void>(resolve => { release = resolve; });
      await originalLoad(url);
    };
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: () => launcher,
      createWorkbenchWindow: url => new FakeWindow(42, url, 4242),
    });
    await provider.openLauncher();
    const failedModel = provider.openLauncherModelConnection();
    const queuedNormal = provider.openLauncher();
    await expect(failedModel).rejects.toThrow("navigation failed");
    await expect(queuedNormal).resolves.toMatchObject({ url: "http://127.0.0.1:8765/launcher" });
    hold = true;
    const retriedModel = provider.openLauncherModelConnection();
    const heldNormal = provider.openLauncher();
    release();
    await expect(retriedModel).resolves.toMatchObject({ url: "http://127.0.0.1:8765/launcher/model-connection" });
    await expect(heldNormal).resolves.toMatchObject({ url: "http://127.0.0.1:8765/launcher/model-connection" });
    expect(launcher.loadedUrls).toEqual(["http://127.0.0.1:8765/launcher/model-connection"]);
  });

  it("defers the watched release while model settings are open without losing the pending version", async () => {
    const url = "vibelution-launcher://launcher/launcher";
    const window = new FakeWindow(7, url, 7070);
    let version = "release-a";
    const provider = new ElectronWindowProvider(desktopPaths, url, "http://127.0.0.1:8000", {
      createLauncherWindow: () => window,
      createWorkbenchWindow: (target) => new FakeWindow(42, target, 4242),
      launcherContentVersion: () => version,
    });
    await provider.openLauncher();
    await window.loadURL(url + "/model-connection/?tab=edit");
    version = "release-b";
    expect(provider.refreshLauncherIfReleaseChanged()).toBe(false);
    expect(window.reloadCount).toBe(0);
    window.emit("webContents:did-navigate-in-page");
    expect(window.reloadCount).toBe(0);
    await window.loadURL(url + "/projects");
    window.emit("webContents:did-navigate-in-page");
    expect(window.reloadCount).toBe(1);
    await provider.openLauncher();
    expect(window.reloadCount).toBe(1);
    expect(provider.refreshLauncherIfReleaseChanged()).toBe(false);
  });

  it("refreshLauncherIfReleaseChanged reloads an open window without reopening it", async () => {
    const launcherWindow = new FakeWindow(7, "http://127.0.0.1:8765/launcher", 7070);
    let version = "C:/repo/web/.vibelution-builds/release-a";
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: () => launcherWindow,
      createWorkbenchWindow: (url) => new FakeWindow(42, url, 4242),
      launcherContentVersion: () => version
    });
    await provider.openLauncher();
    expect(launcherWindow.reloadCount).toBe(0);

    version = "C:/repo/web/.vibelution-builds/release-b";
    expect(provider.refreshLauncherIfReleaseChanged()).toBe(true);
    expect(launcherWindow.reloadCount).toBe(1);

    // Already on the current release — nothing further to do.
    expect(provider.refreshLauncherIfReleaseChanged()).toBe(false);
    expect(launcherWindow.reloadCount).toBe(1);
  });

  it("refreshLauncherIfReleaseChanged is a no-op without an open launcher window", () => {
    let version = "C:/repo/web/.vibelution-builds/release-a";
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: (url) => new FakeWindow(42, url, 4242),
      launcherContentVersion: () => version
    });
    version = "C:/repo/web/.vibelution-builds/release-b";
    expect(provider.refreshLauncherIfReleaseChanged()).toBe(false);
  });

  it("reloads an open launcher window when the active frontend release changes", async () => {
    const launcherWindow = new FakeWindow(7, "http://127.0.0.1:8765/launcher", 7070);
    let version = "C:/repo/web/.vibelution-builds/release-a";
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: () => launcherWindow,
      createWorkbenchWindow: (url) => new FakeWindow(42, url, 4242),
      launcherContentVersion: () => version
    });

    await provider.openLauncher();
    expect(launcherWindow.reloadCount).toBe(0);

    version = "C:/repo/web/.vibelution-builds/release-b";
    await provider.openLauncher();

    expect(launcherWindow.reloadCount).toBe(1);
    expect(launcherWindow.isDestroyed()).toBe(false);

    await provider.openLauncher();
    expect(launcherWindow.reloadCount).toBe(1);
  });

  it("keeps the open launcher document when the content version is unavailable", async () => {
    const launcherWindow = new FakeWindow(7, "http://127.0.0.1:8765/launcher", 7070);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: () => launcherWindow,
      createWorkbenchWindow: (url) => new FakeWindow(42, url, 4242)
    });

    await provider.openLauncher();
    await provider.openLauncher();

    expect(launcherWindow.reloadCount).toBe(0);
  });

  it("restores a hidden or minimized launcher instead of creating a second window", async () => {
    const launcherWindow = new FakeWindow(7, "http://127.0.0.1:8765/launcher", 7070);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: () => launcherWindow,
      createWorkbenchWindow: (url) => new FakeWindow(42, url, 4242),
      shouldInterceptLauncherClose: () => true
    });

    await provider.openLauncher();
    launcherWindow.emit("close", { preventDefault: vi.fn() });
    launcherWindow.minimized = true;
    launcherWindow.showCount = 0;
    launcherWindow.focusCount = 0;
    launcherWindow.restoreCount = 0;

    const restored = await provider.openLauncher();

    expect(launcherWindow.hideCount).toBe(1);
    expect(launcherWindow.restoreCount).toBe(1);
    expect(launcherWindow.showCount).toBe(1);
    expect(launcherWindow.focusCount).toBe(1);
    expect(launcherWindow.isDestroyed()).toBe(false);
    expect(restored).toMatchObject({ role: "launcher", open: true, focused: true, windowId: 7 });
  });

  it("hides Launcher on X so the tray control center remains alive", async () => {
    const launcherWindow = new FakeWindow(7, "http://127.0.0.1:8765/launcher", 7070);
    const reports: Array<{ role: string; open: boolean; focused: boolean }> = [];
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: () => launcherWindow,
      createWorkbenchWindow: (url) => new FakeWindow(42, url, 4242),
      shouldInterceptLauncherClose: () => true,
      reportState: (state) => {
        reports.push({ role: state.role, open: state.open, focused: state.focused });
      },
    });
    await provider.openLauncher();
    reports.length = 0;

    const closeEvent = { preventDefault: vi.fn() };
    launcherWindow.emit("close", closeEvent);

    expect(closeEvent.preventDefault).toHaveBeenCalledTimes(1);
    expect(launcherWindow.hideCount).toBe(1);
    expect(launcherWindow.isDestroyed()).toBe(false);
    expect(reports).toEqual([{ role: "launcher", open: true, focused: false }]);
  });

  it("restores the pet when the Launcher is hidden without closing the runtime", async () => {
    const launcherWindow = new FakeWindow(7, "vibelution-launcher://launcher/launcher/assistant", 7070);
    const onLauncherHidden = vi.fn();
    const provider = new ElectronWindowProvider(desktopPaths, "vibelution-launcher://launcher/launcher/assistant", "http://127.0.0.1:8000", {
      createLauncherWindow: () => launcherWindow, shouldInterceptLauncherClose: () => true, onLauncherHidden,
    });
    await provider.openLauncher();
    launcherWindow.emit("close", { preventDefault: vi.fn() });
    expect(launcherWindow.hideCount).toBe(1);
    expect(launcherWindow.isDestroyed()).toBe(false);
    expect(onLauncherHidden).toHaveBeenCalledOnce();
  });

  it("adopts a Launcher navigated to another section while excluding the pet", async () => {
    const pet = new FakeWindow(7, "vibelution-launcher://launcher/launcher-assistant", 7070);
    const launcher = new FakeWindow(8, "vibelution-launcher://launcher/launcher/projects", 8080);
    const create = vi.fn((url: string) => new FakeWindow(9, url, 9090));
    const provider = new ElectronWindowProvider(desktopPaths, "vibelution-launcher://launcher/launcher/assistant", "http://127.0.0.1:8000", {
      createLauncherWindow: create, listLauncherWindows: () => [pet, launcher],
    });
    expect((await provider.openLauncher()).windowId).toBe(8);
    expect(create).not.toHaveBeenCalled();
    expect(pet.destroyCount).toBe(0);
  });

  it("adopts a registered Launcher that has not finished its initial navigation", async () => {
    const launcher = new FakeWindow(8, "", 8080);
    const create = vi.fn((url: string) => new FakeWindow(9, url, 9090));
    const provider = new ElectronWindowProvider(desktopPaths, "vibelution-launcher://launcher/launcher/assistant", "http://127.0.0.1:8000", {
      createLauncherWindow: create, listLauncherWindows: () => [launcher], isLauncherControlWindow: window => window === launcher,
    });
    expect((await provider.openLauncher()).windowId).toBe(8);
    expect(create).not.toHaveBeenCalled();
  });

  it("adopts one existing launcher window and destroys extras", async () => {
    const first = new FakeWindow(7, "http://127.0.0.1:8765/launcher", 7070);
    const extra = new FakeWindow(8, "http://127.0.0.1:8765/launcher", 8080);
    let created = 0;
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => {
        created += 1;
        return new FakeWindow(9, url, 9090);
      },
      createWorkbenchWindow: (url) => new FakeWindow(42, url, 4242),
      listLauncherWindows: () => [first, extra]
    });

    const state = await provider.openLauncher();

    expect(created).toBe(0);
    expect(state.windowId).toBe(7);
    expect(first.showCount).toBe(1);
    expect(extra.destroyCount).toBe(1);
    expect(extra.isDestroyed()).toBe(true);
  });

  it.each(["vibelution-launcher://launcher", "http://127.0.0.1:8765"])("does not adopt or retire the resident assistant at %s", async origin => {
    const assistant = new FakeWindow(7, `${origin}/launcher-assistant`, 7070);
    const launcher = new FakeWindow(8, `${origin}/launcher?panel=projects#top`, 8080);
    const create = vi.fn((url: string) => new FakeWindow(9, url, 9090));
    const provider = new ElectronWindowProvider(desktopPaths, `${origin}/launcher`, "http://127.0.0.1:8000", {
      createLauncherWindow: create, createWorkbenchWindow: url => new FakeWindow(42, url, 4242),
      // Native discovery is by origin. Role validation belongs to the provider.
      listLauncherWindows: () => [assistant, launcher],
    });
    expect((await provider.openLauncher()).windowId).toBe(8);
    expect((await provider.openLauncher()).windowId).toBe(8);
    expect(create).not.toHaveBeenCalled();
    expect(assistant.showCount).toBe(0); expect(assistant.focusCount).toBe(0);
    expect(assistant.destroyCount).toBe(0); expect(assistant.closeCount).toBe(0);
  });

  it("creates a separate project manager when the assistant is the only same-origin window", async () => {
    const assistant = new FakeWindow(7, "vibelution-launcher://launcher/launcher-assistant", 7070);
    const create = vi.fn((url: string) => new FakeWindow(9, url, 9090));
    const provider = new ElectronWindowProvider(desktopPaths, "vibelution-launcher://launcher/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: create, createWorkbenchWindow: url => new FakeWindow(42, url, 4242),
      listLauncherWindows: () => [assistant],
    });
    expect((await provider.openLauncher()).windowId).toBe(9);
    expect((await provider.openLauncher()).windowId).toBe(9);
    expect(create).toHaveBeenCalledExactlyOnceWith("vibelution-launcher://launcher/launcher", desktopPaths);
    expect(assistant.showCount).toBe(0); expect(assistant.focusCount).toBe(0); expect(assistant.destroyCount).toBe(0);
  });

  it("adopts one existing workbench window and destroys extras", async () => {
    const first = new FakeWindow(42, "http://127.0.0.1:8002/teams", 4242);
    const extra = new FakeWindow(43, "http://127.0.0.1:8002/chat", 4343);
    let created = 0;
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8002", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: (url) => {
        created += 1;
        return new FakeWindow(44, url, 4444);
      },
      listWorkbenchWindows: () => [first, extra].filter((window) => !window.isDestroyed())
    });

    const state = await provider.openOrFocusWorkbench("http://127.0.0.1:8002/");

    expect(created).toBe(0);
    expect(state.windowId).toBe(42);
    // Adopting a live workbench window preserves the user's current page;
    // only a cross-origin target may reload it (SCI-049 no re-pinning).
    expect(first.loadedUrls).toEqual([]);
    expect(extra.destroyCount).toBe(1);
    expect(extra.isDestroyed()).toBe(true);
    expect(provider.snapshot().workbench).toMatchObject({
      open: true,
      windowId: 42,
      url: "http://127.0.0.1:8002/teams"
    });
  });

  it("reports a leftover workbench window as open and closes it without creating another", async () => {
    const leftover = new FakeWindow(42, "http://127.0.0.1:8002/teams", 4242);
    const reports: Array<{ role: string; open: boolean; windowId?: number }> = [];
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8002", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: (url) => new FakeWindow(99, url, 9999),
      listWorkbenchWindows: () => (leftover.isDestroyed() ? [] : [leftover]),
      reportState: (state) => reports.push({ role: state.role, open: state.open, windowId: state.windowId }),
      hungCloseDestroyAfterMs: 0
    });

    await provider.openLauncher();
    expect(provider.snapshot().workbench).toMatchObject({
      open: true,
      windowId: 42,
      url: "http://127.0.0.1:8002/teams"
    });
    expect(reports).toEqual(
      expect.arrayContaining([{ role: "workbench", open: true, windowId: 42 }])
    );

    await provider.approveWorkbenchCloseOnce();
    expect(leftover.isDestroyed()).toBe(true);
    expect(provider.snapshot().workbench.open).toBe(false);
  });

  it("does not destroy an isolated instance window while sweeping leftover workbench windows", async () => {
    const leftover = new FakeWindow(42, "http://127.0.0.1:8002/teams", 4242);
    const isolated = new FakeWindow(99, "http://127.0.0.1:8004/", 9999);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8002", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: (url, _paths, options) => {
        if (String(url).includes(":8004")) {
          if (options?.title) {
            isolated.setTitle(options.title);
          }
          return isolated;
        }
        return leftover;
      },
      listWorkbenchWindows: () => [leftover, isolated].filter((window) => !window.isDestroyed())
    });

    await provider.openOrFocusInstanceWorkbench({
      instanceId: "worktree:task",
      url: "http://127.0.0.1:8004/",
      title: "branch+task 台"
    });
    const state = await provider.openOrFocusWorkbench("http://127.0.0.1:8002/");

    expect(state.windowId).toBe(42);
    expect(isolated.isDestroyed()).toBe(false);
    expect(provider.snapshot().workbench.windowId).toBe(42);
  });

  it("treats a leftover workbench on a different loopback port as the live current window", async () => {
    const leftover = new FakeWindow(42, "http://127.0.0.1:8002/chat", 4242);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000/", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => new FakeWindow(99, "http://127.0.0.1:8000/", 9999),
      listWorkbenchWindows: (origin) =>
        [leftover].filter((window) => !window.isDestroyed() && isLiveWorkbenchWindowUrl(window.webContents.getURL(), origin))
    });

    await provider.openLauncher();
    expect(provider.snapshot().workbench).toMatchObject({
      open: true,
      windowId: 42,
      url: "http://127.0.0.1:8002/chat"
    });
  });

  it("keeps an owned workbench window when live listing later returns empty", async () => {
    const leftover = new FakeWindow(42, "http://127.0.0.1:8002/chat", 4242);
    let live: FakeWindow[] = [leftover];
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000/", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => new FakeWindow(99, "http://127.0.0.1:8000/", 9999),
      listWorkbenchWindows: (origin) =>
        live.filter((window) => !window.isDestroyed() && isLiveWorkbenchWindowUrl(window.webContents.getURL(), origin))
    });

    await provider.openLauncher();
    expect(provider.snapshot().workbench.windowId).toBe(42);
    live = [];
    expect(provider.snapshot().workbench).toMatchObject({
      open: true,
      windowId: 42,
      url: "http://127.0.0.1:8002/chat"
    });
  });

  it("closes only Workbench while Launcher remains available", async () => {
    const launcherWindow = new FakeWindow(7, "http://127.0.0.1:8765/launcher", 7070);
    const workbenchWindow = new FakeWindow(42, "http://127.0.0.1:8000/", 4242, false);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: () => launcherWindow,
      createWorkbenchWindow: () => workbenchWindow,
      shouldInterceptLauncherClose: () => true,
      shouldInterceptWorkbenchClose: () => true,
      hungCloseDestroyAfterMs: 0
    });
    await provider.openLauncher();
    await provider.openOrFocusWorkbench();

    workbenchWindow.emit("close", { preventDefault: vi.fn() });
    await provider.approveWorkbenchCloseOnce();

    expect(workbenchWindow.closeCount).toBe(1);
    expect(workbenchWindow.isDestroyed()).toBe(true);
    expect(launcherWindow.isDestroyed()).toBe(false);
    const launcherState = await provider.openLauncher();
    expect(launcherState).toMatchObject({ role: "launcher", open: true, focused: true });
  });

  it("reports workbench focus without exposing the raw BrowserWindow", async () => {
    const workbenchWindow = new FakeWindow(42, "http://127.0.0.1:8000/", 4242);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow
    });

    expect(provider.isWorkbenchFocused()).toBe(false);

    await provider.openOrFocusWorkbench();

    expect(provider.isWorkbenchFocused()).toBe(true);

    workbenchWindow.blur();

    expect(provider.isWorkbenchFocused()).toBe(false);
  });

  it("sends notification click payloads to the workbench renderer", async () => {
    const workbenchWindow = new FakeWindow(42, "http://127.0.0.1:8000/", 4242);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow
    });

    expect(provider.sendToWorkbench("launcher:conversation-notification-opened", { sessionId: "session-1" })).toBe(false);

    await provider.openOrFocusWorkbench();

    expect(provider.sendToWorkbench("launcher:conversation-notification-opened", {
      schemaVersion: 1,
      sessionId: "session-1"
    })).toBe(true);
    expect(workbenchWindow.sentIpc).toEqual([
      {
        channel: "launcher:conversation-notification-opened",
        payload: { schemaVersion: 1, sessionId: "session-1" }
      }
    ]);
  });

  it("applies and clears workbench taskbar attention", async () => {
    const workbenchWindow = new FakeWindow(42, "http://127.0.0.1:8000/", 4242);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow
    });
    await provider.openOrFocusWorkbench();

    const overlayIcon = { marker: "badge-1" };
    provider.setWorkbenchAttention({ unreadCount: 1, overlayIcon, description: "1 completed conversation", flash: true });

    expect(workbenchWindow.overlayCalls).toEqual([{ icon: overlayIcon, description: "1 completed conversation" }]);
    expect(workbenchWindow.flashCalls).toEqual([true]);

    provider.setWorkbenchAttention({ unreadCount: 0 });

    expect(workbenchWindow.overlayCalls.at(-1)).toEqual({ icon: null, description: "" });
    expect(workbenchWindow.flashCalls.at(-1)).toBe(false);
  });

  it("clears workbench attention when the workbench regains focus", async () => {
    const workbenchWindow = new FakeWindow(42, "http://127.0.0.1:8000/", 4242);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow
    });

    await provider.openOrFocusWorkbench();
    provider.setWorkbenchAttention({ unreadCount: 3, overlayIcon: { marker: "badge-3" }, description: "3 completed conversations", flash: true });

    workbenchWindow.emit("focus");

    expect(workbenchWindow.overlayCalls.at(-1)).toEqual({ icon: null, description: "" });
    expect(workbenchWindow.flashCalls.at(-1)).toBe(false);
  });

  it("invokes the focus attention-clear callback when the workbench regains focus", async () => {
    const workbenchWindow = new FakeWindow(42, "http://127.0.0.1:8000/", 4242);
    const onWorkbenchFocusAttentionClear = vi.fn();
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow,
      onWorkbenchFocusAttentionClear,
    });

    await provider.openOrFocusWorkbench();
    workbenchWindow.emit("focus");

    expect(onWorkbenchFocusAttentionClear).toHaveBeenCalledTimes(1);
  });
});

describe("workbench waiting status with auto recovery", () => {
  const origin = "http://127.0.0.1:8000";

  function harness(window = new FakeWindow(42, "", 4242)) {
    const wait = deferredWaitForHttp();
    const outcomes: WorkbenchWaitingRecoveryResult[] = [];
    const create = vi.fn(() => window);
    const report = vi.fn();
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", origin, {
      createWorkbenchWindow: create,
      reportState: report,
      waitForWorkbenchHttp: wait.fn,
      workbenchWaitingRecoveryTimeoutMs: 60_000,
      workbenchWaitingRecoveryPollIntervalMs: 1,
      onWorkbenchWaitingRecovery: (result) => outcomes.push(result)
    });
    const outcomeNames = () => outcomes.map((result) => result.outcome);
    return { provider, window, create, report, wait, outcomes, outcomeNames };
  }

  it("loads the waiting page after a gate-style failure, starts one bounded poll, and stays out of the ready state", async () => {
    const h = harness();

    await h.provider.presentWorkbenchErrorStatus({ origin, detail: "workbench backend start did not settle within 30000ms" });

    expect(isWorkbenchWaitingPageUrl(h.window.loadedUrls[0])).toBe(true);
    expect(isWorkbenchErrorPageUrl(h.window.loadedUrls[0])).toBe(false);
    expect(h.wait.fn).toHaveBeenCalledTimes(1);
    expect(h.wait.fn).toHaveBeenCalledWith(expect.objectContaining({
      url: origin,
      timeoutMs: 60_000,
      pollIntervalMs: 1
    }));
    // Not a ready workbench page: sends, attention, and focus tracking stay off.
    expect(h.provider.sendToWorkbench("channel", {})).toBe(false);
    expect(h.provider.isWorkbenchFocused()).toBe(false);
    h.window.focus();
    expect(h.provider.isWorkbenchFocused()).toBe(false);
    expect(h.provider.snapshot().workbench).toMatchObject({ open: true });
    expect(h.provider.sendToWorkbench("channel", {})).toBe(false);
  });

  it("reloads the real origin exactly once when the poll reports the backend healthy", async () => {
    const h = harness();
    await h.provider.presentWorkbenchErrorStatus({ origin, detail: "backend down" });
    expect(h.window.loadedUrls).toHaveLength(1);

    h.wait.calls[0].resolve();
    await vi.waitFor(() => expect(h.outcomeNames()).toContain("recovered"));

    expect(h.window.loadedUrls).toEqual([h.window.loadedUrls[0], `${origin}/`]);
    expect(h.window.loadedUrls.filter((url) => url === `${origin}/`)).toHaveLength(1);
    // Back in the ready state: the real document is on screen again.
    expect(h.provider.sendToWorkbench("channel", {})).toBe(true);
    expect(h.window.showCount).toBeGreaterThanOrEqual(1);
    // One run, one poll, one reload: nothing is re-polled or re-reloaded.
    expect(h.wait.fn).toHaveBeenCalledTimes(1);
    expect(h.outcomes).toHaveLength(1);
  });

  it("keeps a hidden presentation hidden through the recovery reload", async () => {
    const h = harness();
    await h.provider.presentWorkbenchErrorStatus({ origin, detail: "backend down", present: false });
    expect(h.window.showCount).toBe(0);

    h.wait.calls[0].resolve();
    await vi.waitFor(() => expect(h.outcomeNames()).toContain("recovered"));

    expect(h.window.loadedUrls[1]).toBe(`${origin}/`);
    expect(h.window.showCount).toBe(0);
    expect(h.window.focusCount).toBe(0);
  });

  it("switches to the terminal error page carrying the original cause when the poll times out", async () => {
    const h = harness();
    await h.provider.presentWorkbenchErrorStatus({ origin, detail: "workbench backend readiness exceeded 30000ms" });

    h.wait.calls[0].reject(new Error("workbench HTTP was not reachable at http://127.0.0.1:8000"));
    await vi.waitFor(() => expect(h.outcomeNames()).toContain("timed-out"));

    expect(h.window.loadedUrls).toHaveLength(2);
    expect(isWorkbenchErrorPageUrl(h.window.loadedUrls[1])).toBe(true);
    const html = decodeDataUrl(h.window.loadedUrls[1]);
    expect(html).toContain("工作台暂时无法连接");
    expect(html).toContain("workbench backend readiness exceeded 30000ms");
    expect(h.provider.sendToWorkbench("channel", {})).toBe(false);
    expect(h.window.destroyCount).toBe(0);
    expect(h.wait.fn).toHaveBeenCalledTimes(1);
    // The mirror sees the terminal page too.
    expect(h.report).toHaveBeenLastCalledWith(expect.objectContaining({ open: true, url: h.window.loadedUrls[1] }));
  });

  it("never stacks a second poll: a newer status presentation supersedes the running one", async () => {
    const h = harness();
    await h.provider.presentWorkbenchErrorStatus({ origin, detail: "first" });
    await h.provider.presentWorkbenchErrorStatus({ origin, detail: "second" });

    expect(h.wait.fn).toHaveBeenCalledTimes(2);
    expect(h.wait.calls[0].signal?.aborted).toBe(true);
    expect(h.wait.calls[1].signal?.aborted).toBe(false);
    await vi.waitFor(() => expect(h.outcomeNames()).toEqual(["superseded"]));
    // The superseded run never touched the window; only the live one may.
    expect(h.window.loadedUrls.every((url) => isWorkbenchWaitingPageUrl(url))).toBe(true);

    h.wait.calls[1].resolve();
    await vi.waitFor(() => expect(h.outcomeNames()).toEqual(["superseded", "recovered"]));
    expect(h.window.loadedUrls.filter((url) => url === `${origin}/`)).toHaveLength(1);
  });

  it("steps aside when the user retried by hand before the poll came back", async () => {
    const h = harness();
    await h.provider.presentWorkbenchErrorStatus({ origin, detail: "backend down" });

    await h.provider.openOrFocusWorkbench(`${origin}/`);
    expect(h.window.loadedUrls[1]).toBe(`${origin}/`);
    h.wait.calls[0].resolve();
    await vi.waitFor(() => expect(h.outcomeNames()).toEqual(["superseded"]));

    // No second reload on top of the live document.
    expect(h.window.loadedUrls).toHaveLength(2);
    expect(h.provider.sendToWorkbench("channel", {})).toBe(true);
  });

  it("cancels the poll when the window closes instead of reloading into a closed window", async () => {
    const h = harness();
    await h.provider.presentWorkbenchErrorStatus({ origin, detail: "backend down" });

    h.window.close();
    await vi.waitFor(() => expect(h.outcomeNames()).toEqual(["superseded"]));

    expect(h.wait.calls[0].signal?.aborted).toBe(true);
    expect(h.window.loadedUrls).toHaveLength(1);
    expect(h.create).toHaveBeenCalledTimes(1);
    expect(h.provider.snapshot().workbench).toMatchObject({ open: false });
  });

  it("falls back to the terminal page when the recovery reload itself fails, without starting another poll", async () => {
    const h = harness(new FakeWindow(42, "", 4242, true, new Error("ERR_CONNECTION_REFUSED")));
    await h.provider.presentWorkbenchErrorStatus({ origin, detail: "backend down" });
    expect(isWorkbenchWaitingPageUrl(h.window.loadedUrls[0])).toBe(true);

    h.wait.calls[0].resolve();
    await vi.waitFor(() => expect(h.outcomeNames()).toEqual(["failed"]));

    // waiting → attempted real origin → terminal error page; never a second waiting page.
    expect(h.window.loadedUrls).toHaveLength(3);
    expect(h.window.loadedUrls[1]).toBe(`${origin}/`);
    expect(isWorkbenchErrorPageUrl(h.window.loadedUrls[2])).toBe(true);
    expect(decodeDataUrl(h.window.loadedUrls[2])).toContain("ERR_CONNECTION_REFUSED");
    expect(h.wait.fn).toHaveBeenCalledTimes(1);
    expect(h.provider.sendToWorkbench("channel", {})).toBe(false);
    expect(h.window.destroyCount).toBe(0);
  });

  it("does not load anything when the poll settles while a close transaction blocks opens", async () => {
    let blocked = false;
    const window = new FakeWindow(43, "", 4343);
    const wait = deferredWaitForHttp();
    const outcomes: WorkbenchWaitingRecoveryResult[] = [];
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", origin, {
      createWorkbenchWindow: () => window,
      waitForWorkbenchHttp: wait.fn,
      shouldBlockWorkbenchOpen: () => blocked,
      onWorkbenchWaitingRecovery: (result) => outcomes.push(result)
    });
    await provider.presentWorkbenchErrorStatus({ origin, detail: "backend down" });
    blocked = true;

    wait.calls[0].resolve();
    await vi.waitFor(() => expect(outcomes.map((result) => result.outcome)).toEqual(["failed"]));

    // The reload was refused by the open gate and the terminal swap honours
    // the same gate: the window keeps its waiting document untouched.
    expect(window.loadedUrls).toHaveLength(1);
    expect(isWorkbenchWaitingPageUrl(window.loadedUrls[0])).toBe(true);
    expect(window.destroyCount).toBe(0);
  });
});

describe("Launcher new-window requests", () => {
  it("routes a launcher request for the managed workbench URL into the managed workbench window", async () => {
    const launcherWindow = new FakeWindow(7, "http://127.0.0.1:8765/launcher", 7070);
    const workbenchWindows: FakeWindow[] = [];
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: () => launcherWindow,
      createWorkbenchWindow: (url) => {
        const window = new FakeWindow(42, url, 4242);
        workbenchWindows.push(window);
        return window;
      }
    });
    await provider.openLauncher();

    expect(launcherWindow.windowOpenHandler).not.toBeNull();
    const decision = launcherWindow.openRequest("http://127.0.0.1:8000/");

    expect(decision).toEqual({ action: "deny" });
    await vi.waitFor(() => expect(workbenchWindows).toHaveLength(1));
    expect(provider.isWorkbenchFocused()).toBe(true);
  });

  it("delegates managed workbench links to the lifecycle-owned open request", async () => {
    const launcherWindow = new FakeWindow(7, "http://127.0.0.1:8765/launcher", 7070);
    const createWorkbenchWindow = vi.fn();
    const onWorkbenchOpenRequest = vi.fn(async () => undefined);
    const provider = new ElectronWindowProvider(
      desktopPaths,
      "http://127.0.0.1:8765/launcher",
      "http://127.0.0.1:8000",
      {
        createLauncherWindow: () => launcherWindow,
        createWorkbenchWindow,
        onWorkbenchOpenRequest
      }
    );
    await provider.openLauncher();

    expect(launcherWindow.openRequest("http://127.0.0.1:8000/")).toEqual({ action: "deny" });
    await vi.waitFor(() => expect(onWorkbenchOpenRequest).toHaveBeenCalledOnce());
    expect(createWorkbenchWindow).not.toHaveBeenCalled();
  });

  it("reuses the managed workbench window for repeated workbench-origin requests", async () => {
    const launcherWindow = new FakeWindow(7, "http://127.0.0.1:8765/launcher", 7070);
    const workbenchWindows: FakeWindow[] = [];
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: () => launcherWindow,
      createWorkbenchWindow: (url) => {
        const window = new FakeWindow(42, url, 4242);
        workbenchWindows.push(window);
        return window;
      }
    });
    await provider.openLauncher();

    launcherWindow.openRequest("http://127.0.0.1:8000/");
    await vi.waitFor(() => expect(workbenchWindows).toHaveLength(1));
    const focusCountAfterFirst = workbenchWindows[0].focusCount;

    const decision = launcherWindow.openRequest("http://127.0.0.1:8000/some/path");

    expect(decision).toEqual({ action: "deny" });
    await vi.waitFor(() => expect(workbenchWindows[0].focusCount).toBeGreaterThan(focusCountAfterFirst));
    expect(workbenchWindows).toHaveLength(1);
  });

  it("denies launcher new-window requests outside the workbench origin without opening a window", async () => {
    const launcherWindow = new FakeWindow(7, "http://127.0.0.1:8765/launcher", 7070);
    const workbenchWindows: FakeWindow[] = [];
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: () => launcherWindow,
      createWorkbenchWindow: (url) => {
        const window = new FakeWindow(42, url, 4242);
        workbenchWindows.push(window);
        return window;
      }
    });
    await provider.openLauncher();

    expect(launcherWindow.openRequest("https://example.com/open")).toEqual({ action: "deny" });
    expect(launcherWindow.openRequest("http://127.0.0.1:9000/")).toEqual({ action: "deny" });
    expect(() => launcherWindow.openRequest("not a url")).not.toThrow();

    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(workbenchWindows).toHaveLength(0);
    expect(provider.isWorkbenchFocused()).toBe(false);
  });

  it("denies workbench window.open and reuses the current window", async () => {
    const workbenchWindow = new FakeWindow(42, "", 4242);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8002", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow
    });

    await provider.openOrFocusWorkbench("http://127.0.0.1:8002/");
    const focusCount = workbenchWindow.focusCount;

    expect(workbenchWindow.windowOpenHandler).not.toBeNull();
    expect(workbenchWindow.openRequest("http://127.0.0.1:8002/teams")).toEqual({ action: "deny" });
    await vi.waitFor(() => expect(workbenchWindow.focusCount).toBeGreaterThan(focusCount));
    expect(workbenchWindow.openRequest("https://example.com/open")).toEqual({ action: "deny" });
  });
});

describe("external window-open routing", () => {
  function workbenchHarness(openExternalUrl: (url: string) => void) {
    const workbenchWindow = new FakeWindow(42, "", 4242);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8002", {
      createLauncherWindow: (url) => new FakeWindow(7, url, 7070),
      createWorkbenchWindow: () => workbenchWindow,
      openExternalUrl
    });
    return { provider, workbenchWindow };
  }

  it("opens http window.open requests in the system browser while denying the popup", async () => {
    const openedExternally: string[] = [];
    const { provider, workbenchWindow } = workbenchHarness((url) => {
      openedExternally.push(url);
    });
    await provider.openOrFocusWorkbench("http://127.0.0.1:8002/");

    expect(workbenchWindow.openRequest("https://example.com/docs")).toEqual({ action: "deny" });
    await vi.waitFor(() => expect(openedExternally).toEqual(["https://example.com/docs"]));
    expect(workbenchWindow.openRequest("http://example.com/a?b=c")).toEqual({ action: "deny" });
    await vi.waitFor(() => expect(openedExternally).toHaveLength(2));
  });

  it("routes mailto window.open requests to the system handler", async () => {
    const openedExternally: string[] = [];
    const { provider, workbenchWindow } = workbenchHarness((url) => {
      openedExternally.push(url);
    });
    await provider.openOrFocusWorkbench("http://127.0.0.1:8002/");

    expect(workbenchWindow.openRequest("mailto:support@example.com")).toEqual({ action: "deny" });
    await vi.waitFor(() => expect(openedExternally).toEqual(["mailto:support@example.com"]));
  });

  it("keeps denying non-openable window.open requests without external side effects", async () => {
    const openedExternally: string[] = [];
    const { provider, workbenchWindow } = workbenchHarness((url) => {
      openedExternally.push(url);
    });
    await provider.openOrFocusWorkbench("http://127.0.0.1:8002/");

    expect(workbenchWindow.openRequest("file:///C:/Windows/System32/calc.exe")).toEqual({ action: "deny" });
    expect(workbenchWindow.openRequest("javascript:alert(1)")).toEqual({ action: "deny" });
    expect(workbenchWindow.openRequest("vibelncher://settings")).toEqual({ action: "deny" });
    expect(workbenchWindow.openRequest("not a url")).toEqual({ action: "deny" });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(openedExternally).toEqual([]);
  });

  it("also routes external window.open requests coming from the launcher window", async () => {
    const openedExternally: string[] = [];
    const launcherWindow = new FakeWindow(7, "http://127.0.0.1:8765/launcher", 7070);
    const provider = new ElectronWindowProvider(desktopPaths, "http://127.0.0.1:8765/launcher", "http://127.0.0.1:8000", {
      createLauncherWindow: () => launcherWindow,
      createWorkbenchWindow: (url) => new FakeWindow(42, url, 4242),
      openExternalUrl: (url) => {
        openedExternally.push(url);
      }
    });
    await provider.openLauncher();

    expect(launcherWindow.openRequest("https://example.com/open")).toEqual({ action: "deny" });
    await vi.waitFor(() => expect(openedExternally).toEqual(["https://example.com/open"]));
    expect(launcherWindow.openRequest("javascript:alert(1)")).toEqual({ action: "deny" });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(openedExternally).toHaveLength(1);
  });

  it("survives an openExternalUrl implementation that throws synchronously", async () => {
    const { provider, workbenchWindow } = workbenchHarness(() => {
      throw new Error("shell exploded");
    });
    await provider.openOrFocusWorkbench("http://127.0.0.1:8002/");

    expect(() => workbenchWindow.openRequest("https://example.com/docs")).not.toThrow();
    expect(workbenchWindow.openRequest("https://example.com/docs")).toEqual({ action: "deny" });
  });

  it("routes cross-origin http will-navigate to the system browser and cancels in-window navigation", async () => {
    const openedExternally: string[] = [];
    const { provider, workbenchWindow } = workbenchHarness((url) => {
      openedExternally.push(url);
    });
    await provider.openOrFocusWorkbench("http://127.0.0.1:8002/");
    workbenchWindow.loadURL("http://127.0.0.1:8002/");

    const prevented: boolean[] = [];
    workbenchWindow.emit("webContents:will-navigate", { preventDefault: () => prevented.push(true) }, "https://example.com/docs");
    expect(prevented).toEqual([true]);
    await vi.waitFor(() => expect(openedExternally).toEqual(["https://example.com/docs"]));

    openedExternally.length = 0;
    workbenchWindow.emit("webContents:will-navigate", { preventDefault: () => prevented.push(true) }, "file:///C:/Windows/System32/calc.exe");
    expect(prevented).toEqual([true, true]);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(openedExternally).toEqual([]);
  });

  it("keeps same-origin will-navigate under the existing in-page navigation policy", async () => {
    const openedExternally: string[] = [];
    const { provider, workbenchWindow } = workbenchHarness((url) => {
      openedExternally.push(url);
    });
    await provider.openOrFocusWorkbench("http://127.0.0.1:8002/");
    workbenchWindow.loadURL("http://127.0.0.1:8002/");

    let preventCount = 0;
    workbenchWindow.emit("webContents:will-navigate", { preventDefault: () => {
      preventCount += 1;
    } }, "http://127.0.0.1:8002/teams");
    expect(preventCount).toBe(1);
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(openedExternally).toEqual([]);
  });
});

describe("shouldRouteWorkbenchNavigationExternally", () => {
  const workbenchOrigin = "http://127.0.0.1:8002";

  it("routes openable external origins", () => {
    expect(shouldRouteWorkbenchNavigationExternally({ workbenchOrigin, nextUrl: "https://example.com/docs" })).toBe(true);
    expect(shouldRouteWorkbenchNavigationExternally({ workbenchOrigin, nextUrl: "http://example.com/a" })).toBe(true);
    expect(shouldRouteWorkbenchNavigationExternally({ workbenchOrigin, nextUrl: "mailto:support@example.com" })).toBe(true);
  });

  it("keeps same-origin and non-openable navigations inside the existing policy", () => {
    expect(shouldRouteWorkbenchNavigationExternally({ workbenchOrigin, nextUrl: "http://127.0.0.1:8002/teams" })).toBe(false);
    expect(shouldRouteWorkbenchNavigationExternally({ workbenchOrigin, nextUrl: "http://127.0.0.1:9002/teams" })).toBe(true);
    expect(shouldRouteWorkbenchNavigationExternally({ workbenchOrigin, nextUrl: "file:///C:/a.pdf" })).toBe(false);
    expect(shouldRouteWorkbenchNavigationExternally({ workbenchOrigin, nextUrl: "javascript:alert(1)" })).toBe(false);
    expect(shouldRouteWorkbenchNavigationExternally({ workbenchOrigin, nextUrl: "not a url" })).toBe(false);
    expect(shouldRouteWorkbenchNavigationExternally({ workbenchOrigin, nextUrl: "" })).toBe(false);
  });
});

describe("shouldCancelWorkbenchForeignNavigation", () => {
  const workbenchOrigin = "http://127.0.0.1:8002";

  it("cancels non-openable foreign-origin navigations such as file: and custom protocols", () => {
    expect(shouldCancelWorkbenchForeignNavigation({ workbenchOrigin, nextUrl: "file:///C:/a.pdf" })).toBe(true);
    expect(shouldCancelWorkbenchForeignNavigation({ workbenchOrigin, nextUrl: "vibelncher://settings" })).toBe(true);
    expect(shouldCancelWorkbenchForeignNavigation({ workbenchOrigin, nextUrl: "about:blank" })).toBe(true);
  });

  it("leaves openable URLs to the external routing and same-origin/unparseable targets to the legacy policy", () => {
    expect(shouldCancelWorkbenchForeignNavigation({ workbenchOrigin, nextUrl: "https://example.com/docs" })).toBe(false);
    expect(shouldCancelWorkbenchForeignNavigation({ workbenchOrigin, nextUrl: "http://127.0.0.1:8002/teams" })).toBe(false);
    expect(shouldCancelWorkbenchForeignNavigation({ workbenchOrigin, nextUrl: "not a url" })).toBe(false);
    expect(shouldCancelWorkbenchForeignNavigation({ workbenchOrigin, nextUrl: "" })).toBe(false);
  });
});

describe("Electron URL policy", () => {
  it("allows local HTTP URLs from the expected origin", () => {
    expect(assertLocalHttpUrl("http://127.0.0.1:8765/launcher", "http://127.0.0.1:8765")).toBe(
      "http://127.0.0.1:8765/launcher"
    );
  });

  it("blocks non-local or unexpected origins", () => {
    expect(() => assertLocalHttpUrl("https://example.com", "https://example.com")).toThrow("blocked non-local URL");
    expect(() => assertLocalHttpUrl("http://127.0.0.1:8765/launcher", "http://127.0.0.1:9000")).toThrow(
      "blocked unexpected origin"
    );
  });
});

describe("resolveLauncherWindowUrl", () => {
  it("defaults the launcher window to the packaged app protocol", () => {
    expect(resolveLauncherWindowUrl({ NODE_ENV: "production" } as NodeJS.ProcessEnv)).toBe(
      "vibelution-launcher://launcher/launcher/assistant"
    );
  });

  it("accepts an explicit development override", () => {
    expect(resolveLauncherWindowUrl({ VIBELUTION_LAUNCHER_URL: "http://127.0.0.1:9000/launcher" } as NodeJS.ProcessEnv)).toBe(
      "http://127.0.0.1:9000/launcher"
    );
  });
});

describe("resolveWorkbenchUrl", () => {
  it("prefers a live status URL over the development default", () => {
    expect(
      resolveWorkbenchUrl({ NODE_ENV: "development" } as NodeJS.ProcessEnv, "http://127.0.0.1:8002/")
    ).toBe("http://127.0.0.1:8002/");
  });

  it("restores on the app home origin: persisted deep paths and queries are never pinned (SCI-049)", () => {
    expect(
      resolveWorkbenchUrl(
        { NODE_ENV: "production" } as NodeJS.ProcessEnv,
        "http://127.0.0.1:8000/chat?session=abc"
      )
    ).toBe("http://127.0.0.1:8000/");
    expect(
      resolveWorkbenchUrl(
        { NODE_ENV: "production" } as NodeJS.ProcessEnv,
        "http://localhost:8000/teams?questionId=Q-1#node"
      )
    ).toBe("http://localhost:8000/");
    expect(
      resolveWorkbenchUrl({ VIBELUTION_WORKBENCH_URL: "http://127.0.0.1:8002/chat?session=abc" } as NodeJS.ProcessEnv)
    ).toBe("http://127.0.0.1:8002/");
  });

  it("does not silently hard-code a production port", () => {
    expect(() => resolveWorkbenchUrl({ NODE_ENV: "production" } as NodeJS.ProcessEnv)).toThrow(
      "Workbench URL is not resolved"
    );
  });
});

describe("IPC channels", () => {
  it("keeps the bridge narrow", () => {
    expect(IPC_CHANNELS.assistantThemeResult).toBe("vibelution:assistant-theme-result");
    expect(IPC_CHANNELS.humanAttentionCapabilities).toBe("launcher:human-attention-capabilities");
    expect(Object.keys(IPC_CHANNELS).sort()).toEqual([
      "assistantInvoke",
      "assistantSessionEvent",
      "assistantThemeChanged",
      "assistantThemeResult",
      "beginDesktopPetWindowDrag",
      "browserChanged",
      "browserInvoke",
      "browserShow",
      "conversationNotificationOpened",
      "endDesktopPetWindowDrag",
      "focusAssistantWindow",
      "focusWorkbenchWindow",
      "getDesktopShellSummary",
      "getLauncherFreshness",
      "getLauncherState",
      "getVersion",
      "humanAttentionCapabilities",
      "humanAttentionOpened",
      "launcherInvoke",
      "launcherNavigate",
      "launcherStateChanged",
      "listProjects",
      "moveDesktopPetWindowDrag",
      "notifyConversationCompleted",
      "notifyHumanAttention",
      "openConversationFromPet",
      "openExternalUrl",
      "openPath",
      "openWorkbenchConfig",
      "readThemeAuthority",
      "refreshLauncherState",
      "requestDesktopShellExit",
      "requestWindowClose",
      "requestWorkbenchRestart",
      "requestWorkbenchShellUpdate",
      "returnToDesktop",
      "selectProject",
      "setThemeAuthority",
      "showItemInFolder",
      "showLauncherWindow",
      "themeProjectionResult"
    ]);
  });

  it("rejects sender frames outside the launcher and workbench origins", () => {
    expect(() =>
      assertTrustedIpcSender(fakeIpcEvent("http://127.0.0.1:8765/launcher"), [
        "http://127.0.0.1:8765",
        "http://127.0.0.1:8000"
      ])
    ).not.toThrow();
    expect(() =>
      assertTrustedIpcSender(fakeIpcEvent("https://example.com/launcher"), [
        "http://127.0.0.1:8765",
        "http://127.0.0.1:8000"
      ])
    ).toThrow("blocked ipc sender origin: https://example.com");
    expect(() =>
      assertTrustedIpcSender({ senderFrame: null } as IpcMainInvokeEvent, ["http://127.0.0.1:8765"])
    ).toThrow("blocked ipc sender origin: <unknown>");
  });
});

describe("shouldCancelWorkbenchInPageNavigation", () => {
  it("allows the first load, reloads, and cross-origin navigations", () => {
    expect(
      shouldCancelWorkbenchInPageNavigation({
        readyUrl: null,
        currentUrl: "http://127.0.0.1:8002/",
        nextUrl: "http://127.0.0.1:8002/teams"
      })
    ).toBe(false);
    expect(
      shouldCancelWorkbenchInPageNavigation({
        readyUrl: "http://127.0.0.1:8002/",
        currentUrl: "http://127.0.0.1:8002/",
        nextUrl: "http://127.0.0.1:8002/"
      })
    ).toBe(false);
    expect(
      shouldCancelWorkbenchInPageNavigation({
        readyUrl: "http://127.0.0.1:8002/",
        currentUrl: "http://127.0.0.1:8002/",
        nextUrl: "https://example.com/teams"
      })
    ).toBe(false);
  });

  it("cancels same-origin path changes that would replace the SPA document", () => {
    expect(
      shouldCancelWorkbenchInPageNavigation({
        readyUrl: "http://127.0.0.1:8002/",
        currentUrl: "http://127.0.0.1:8002/",
        nextUrl: "http://127.0.0.1:8002/teams"
      })
    ).toBe(true);
  });
});

function fakeIpcEvent(url: string): IpcMainInvokeEvent {
  return {
    senderFrame: { url }
  } as IpcMainInvokeEvent;
}
