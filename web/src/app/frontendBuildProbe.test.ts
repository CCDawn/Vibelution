/** @vitest-environment happy-dom */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { BackendHealth } from "../api/types";
import { followServingRelease, startFrontendBuildProbe } from "./frontendBuildProbe";
import {
  clearNextWorkbenchWindowUnloadAllowance,
  consumeNextWorkbenchWindowUnloadAllowance,
  consumePendingWorkbenchWindowCloseIntent,
  prepareWorkbenchWindowCloseIntent,
} from "./projectCloseGuard";

const ready: BackendHealth = { status: "ok", routesReady: true, servingRelease: "release-new" };
const guard = "vibelution:frontend-build-reload";
const reload = vi.fn();
const original = window.location.reload;
let meta: HTMLMetaElement;

beforeEach(() => {
  vi.useFakeTimers();
  meta = document.createElement("meta");
  meta.name = "vibelution-release";
  meta.content = "release-old";
  document.head.append(meta);
  Object.defineProperty(window.location, "reload", { configurable: true, value: reload });
});

afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
  meta.remove();
  sessionStorage.removeItem(guard);
  clearNextWorkbenchWindowUnloadAllowance();
  Object.defineProperty(window.location, "reload", { configurable: true, value: original });
});

describe("running frontend upgrades", () => {
  it("ignores the active pointer, startup, missing stamps and exhausted reload budgets", () => {
    followServingRelease({ ...ready, activeRelease: "release-next" }, "release-new");
    followServingRelease({ ...ready, routesReady: false }, "release-old");
    followServingRelease({ ...ready, shellReady: false }, "release-old");
    followServingRelease({ ...ready, status: "offline" }, "release-old");
    followServingRelease({ ...ready, servingRelease: "" }, "release-old");
    followServingRelease(ready, "");
    followServingRelease(ready, "fallback");
    sessionStorage.setItem(guard, JSON.stringify([Date.now(), Date.now(), Date.now()]));
    followServingRelease(ready, "release-old");
    expect(reload).not.toHaveBeenCalled();
    expect(consumeNextWorkbenchWindowUnloadAllowance()).toBe(false);
  });

  it("waits for a usable build, drops any close intent and reloads once without stopping work", async () => {
    const fetch = vi.fn()
      .mockRejectedValueOnce(new Error("between processes"))
      .mockResolvedValueOnce({ ok: true, json: async () => ({ ...ready, routesReady: false }) })
      .mockResolvedValue({ ok: true, json: async () => ready });
    vi.stubGlobal("fetch", fetch);
    prepareWorkbenchWindowCloseIntent({ activeWorkCount: 1 });
    startFrontendBuildProbe();
    const attachment = document.createElement("span");
    attachment.setAttribute("data-reload-blocked", "true");
    document.body.append(attachment);
    await vi.advanceTimersByTimeAsync(90_000);
    expect(reload).not.toHaveBeenCalled();
    expect(sessionStorage.getItem(guard)).toBeNull();
    attachment.remove();
    await vi.advanceTimersByTimeAsync(30_000);
    followServingRelease(ready, meta.content);
    expect(reload).toHaveBeenCalledTimes(1);
    expect(consumePendingWorkbenchWindowCloseIntent()).toBeNull();
    expect(consumeNextWorkbenchWindowUnloadAllowance()).toBe(true);
    expect(consumeNextWorkbenchWindowUnloadAllowance()).toBe(false);
  });
});
