/** @vitest-environment happy-dom */
import { focusManager, QueryClient, QueryClientProvider } from "@tanstack/react-query";
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { resetControlTokenForTests, seedControlTokenForTests } from "../api/client";
import { VuiProvider } from "../components/vui/VuiProvider";
import { AppShell } from "./AppShell";
import { resetBrowserTelemetryDeliveryBufferForTests, setBrowserTelemetryStartupPending } from "./browserTelemetry";
import { SHELL_DEFERRED_POLL_BOOT_DELAY_MS } from "./pollingPolicy";
import { WorkbenchStartupReadyContext } from "./workbenchStartupReady";
import { resetWorkbenchUiPreferencesSyncForTests } from "./workbenchUiPreferencesSync";
import { resetWorkbenchWindowMemoryForTests } from "./workbenchWindowMemory";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | undefined;
let client: QueryClient | undefined;
let container: HTMLDivElement | undefined;
let mountedRouter: ReturnType<typeof createMemoryRouter> | undefined;
let switchResponses: Array<Record<string, unknown>>;
let consoleWarn: ReturnType<typeof vi.fn>;
let assistantInvoke: ReturnType<typeof vi.fn>;
let freshnessFetches: number;

const json = (value: unknown) => new Response(JSON.stringify(value), { headers: { "Content-Type": "application/json" } });

function freshnessPayload(requiredAction: string, verdict = "current") {
  return {
    schemaVersion: 3,
    verdict,
    backend: { available: true, behind: false, behindCount: 0, reason: "", running: null, disk: { head: "a".repeat(40), branch: "main" } },
    frontend: { available: true, stale: requiredAction === "reload_page", reason: "", builtFromCommit: "", frontendTree: "" },
    layers: {
      frontend: { current: requiredAction === "none", action: requiredAction },
      backend: { current: true, action: "none" },
      desktopShell: { current: true, action: "none" },
    },
    requiredAction,
  };
}

/** Layered payload where only the assistant-host layer is stale. */
function assistantHostFreshnessPayload() {
  return {
    ...freshnessPayload("reload_assistant_host"),
    frontend: { available: true, stale: false, reason: "", builtFromCommit: "", frontendTree: "" },
    assistantHost: {
      available: true,
      reason: null,
      stale: true,
      runningHead: "b".repeat(40),
      currentHead: "c".repeat(40),
      sourceRoot: "D:/dev-projects/Vibelution",
      pid: 900,
      startedAt: "2026-12-01T00:00:00Z",
      observedAt: "2026-12-01T01:00:00Z",
      changedPathCounts: { backend: 0, assistant_host: 3 },
    },
    layers: {
      frontend: { current: true, action: "none" },
      backend: { current: true, action: "none" },
      desktopShell: { current: true, action: "none" },
      assistantHost: { current: false, action: "reload_assistant_host" },
    },
  };
}

/** Minimal chat route: reports startup readiness like real route surfaces do. */
function ReportingChatRoute() {
  const reportReady = React.useContext(WorkbenchStartupReadyContext);
  React.useEffect(() => { reportReady?.(); }, [reportReady]);
  return <div>chat route</div>;
}

async function mountShell(options: { health: Record<string, unknown>; freshness: Record<string, unknown> }) {
  seedControlTokenForTests();
  setBrowserTelemetryStartupPending(true);
  freshnessFetches = 0;
  vi.stubGlobal("fetch", vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
    const url = new URL(String(input), window.location.origin);
    const path = url.pathname;
    if (path === "/api/runtime/frontend/switch" && (init?.method ?? "GET") === "POST") {
      return json(switchResponses.shift() ?? { status: "unavailable", reason: "exhausted" });
    }
    if (path === "/api/health") return json({ status: "ok", routesReady: true, runningVersion: "3.6.0", ...options.health });
    if (path === "/api/runtime/code-freshness") {
      freshnessFetches += 1;
      return json(options.freshness);
    }
    if (path === "/api/platform-version") return json({ currentVersion: "3.6.1", build: 12 });
    // Shell surfaces need minimal shapes, mirroring AppShell.startup stubs.
    if (path.includes("companion-activity") || path.includes("companion-bindings")) return json([]);
    if (path === "/api/runtime-tasks") return json({ running: [], ended: [] });
    if (path === "/api/workbench/ui-preferences") return json({ schemaVersion: 1, paneLayouts: {}, shell: {} });
    if (path.startsWith("/api/git/status")) return json({ counts: { total: 0 }, changes: [] });
    if (path.startsWith("/api/git/commits")) return json({ commits: [] });
    return json({});
  }));
  const router = createMemoryRouter([{
    element: <AppShell />,
    // A non-index route releases the shell's background-owner latch; "/" keeps
    // HomeRedirect pending and would never enable the freshness poll.
    children: [{ path: "/chat", element: <ReportingChatRoute /> }],
  }], { initialEntries: ["/chat"] });
  mountedRouter = router;
  client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 30_000, gcTime: 30_000 } } });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => {
    root!.render(<VuiProvider><QueryClientProvider client={client!}><RouterProvider router={router} /></QueryClientProvider></VuiProvider>);
  });
  await advanceClock(20);
  await advanceClock(SHELL_DEFERRED_POLL_BOOT_DELAY_MS);
  await advanceClock(20);
  expect(freshnessFetches).toBeGreaterThan(0);
}

function button(text: string): HTMLButtonElement {
  const found = [...document.body.querySelectorAll("button")].find((item) => item.textContent?.trim() === text);
  expect(found, `button: ${text}`).toBeTruthy();
  return found as HTMLButtonElement;
}

async function advanceClock(ms: number) {
  await act(async () => { await vi.advanceTimersByTimeAsync(ms); });
}

async function click(text: string) {
  await act(async () => button(text).click());
  await advanceClock(20);
}

async function openUpdatePopover() {
  await click("待刷新");
}

function expectBanner(text: string) {
  expect(container!.textContent).toContain(text);
}

beforeEach(() => {
  vi.useFakeTimers();
  switchResponses = [];
  consoleWarn = vi.fn();
  assistantInvoke = vi.fn();
  vi.spyOn(console, "warn").mockImplementation(consoleWarn);
});
afterEach(async () => {
  await act(async () => root?.unmount());
  mountedRouter?.dispose();
  mountedRouter = undefined;
  client?.clear();
  focusManager.setFocused(undefined);
  container?.remove();
  root = undefined;
  container = undefined;
  resetWorkbenchUiPreferencesSyncForTests();
  resetWorkbenchWindowMemoryForTests();
  resetBrowserTelemetryDeliveryBufferForTests();
  resetControlTokenForTests();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

describe("layered freshness banner in the workbench shell", () => {
  it("offers switch-then-refresh and degrades to a restart prompt when the switch is rejected", async () => {
    switchResponses.push({ status: "restart_required", reason: "backend_path_changed" });
    await mountShell({
      health: { servingRelease: "release-serving", activeRelease: "release-active" },
      freshness: freshnessPayload("reload_page"),
    });
    // Reload-only state reads as refresh in the topbar entry and the badge.
    expectBanner("待刷新");
    expect(document.body.querySelector("[data-badge-action='refresh']")).toBeTruthy();
    await openUpdatePopover();
    expect(document.body.textContent).toContain("刷新即可生效");
    await click("切换并刷新");
    expect(consoleWarn).toHaveBeenCalledWith(
      "[update] frontend switch rejected",
      expect.objectContaining({ status: "restart_required", reason: "backend_path_changed" }),
    );
    // Degradation: the banner now demands a backend restart, topbar entry and
    // badge included. The popover may still be open or closed on the click.
    expectBanner("有更新");
    expect(document.body.querySelector("[data-badge-action='restart']")?.textContent).toBe("待重启");
    if (!document.body.textContent.includes("重启后端才能生效")) {
      await click("有更新");
    }
    expect(document.body.textContent).toContain("重启后端才能生效");
    expect(button("重启更新")).toBeTruthy();
    // The reload copy is gone.
    expect(document.body.textContent).not.toContain("切换并刷新");
  });

  it("reloads the page directly once the backend already serves the active release", async () => {
    const reload = vi.fn();
    const previous = window.location.reload;
    Object.defineProperty(window.location, "reload", { configurable: true, value: reload });
    try {
      await mountShell({
        health: { servingRelease: "release-serving", activeRelease: "release-serving" },
        freshness: freshnessPayload("reload_page"),
      });
      expectBanner("待刷新");
      await openUpdatePopover();
      expect(document.body.textContent).toContain("刷新即可生效");
      await click("刷新页面");
      expect(reload).toHaveBeenCalled();
    } finally {
      Object.defineProperty(window.location, "reload", { configurable: true, value: previous });
    }
  });

  it("stays hidden for doc-only changes even when the legacy verdict says behind", async () => {
    await mountShell({
      health: { servingRelease: "release-serving", activeRelease: "release-serving" },
      freshness: freshnessPayload("none", "backend_behind"),
    });
    expect(container!.textContent).not.toContain("有更新");
    expect(container!.textContent).not.toContain("待刷新");
    expect(container!.textContent).not.toContain("待重启");
    expect(document.body.querySelector("[data-badge-action='restart']")).toBeNull();
  });

  it("hides the same desktop update but announces a different build", async () => {
    const target = { current: false, shellStale: true, updateAvailable: true, headShort: "1234", availableBuild: { id: "desktop-one" } };
    vi.stubGlobal("vibelutionLauncher", {
      showLauncherWindow: vi.fn(),
      getLauncherFreshness: vi.fn(async () => ({ ...target })),
    });
    await mountShell({ health: { servingRelease: "same", activeRelease: "same" }, freshness: freshnessPayload("none") });
    await click("有更新");
    await click("暂不提醒");
    expect(document.body.textContent).not.toContain("暂不提醒");
    expect(container!.querySelector('[aria-label="更新通知"]')).toBeNull();
    await act(async () => { await client!.invalidateQueries(); });
    await advanceClock(20);
    expect(container!.querySelector('[aria-label="更新通知"]')).toBeNull();
    target.availableBuild = { id: "desktop-two" };
    await act(async () => { await client!.invalidateQueries(); });
    await advanceClock(20);
    expectBanner("有更新");
  });

  it("reload notice dismisses for this page session and stays dismissible across polls", async () => {
    await mountShell({
      health: { servingRelease: "release-serving", activeRelease: "release-active" },
      freshness: freshnessPayload("reload_page"),
    });
    expectBanner("待刷新");
    await openUpdatePopover();
    await click("暂不提醒");
    // The topbar trigger is gone; the non-dismissible badge marker remains.
    const triggerGone = ![...document.body.querySelectorAll("button")]
      .some((item) => item.textContent?.trim() === "待刷新");
    expect(triggerGone).toBe(true);
    expect(document.body.querySelector("[data-badge-action='refresh']")).toBeTruthy();
  });
});

describe("assistant-host reload banner in the workbench shell", () => {
  it("offers the assistant reload button, reloads the host, and refetches freshness on success", async () => {
    assistantInvoke.mockResolvedValue({ restarted: true, state: "ready" });
    vi.stubGlobal("vibelutionLauncherAssistant", { invoke: assistantInvoke });
    await mountShell({
      health: { servingRelease: "release-serving", activeRelease: "release-serving" },
      freshness: assistantHostFreshnessPayload(),
    });
    // The page itself needs nothing, so the topbar reads "有更新", not "待刷新".
    expectBanner("有更新");
    expect(document.body.querySelector("[data-badge-action='restart']")).toBeNull();
    expect(document.body.querySelector("[data-badge-action='refresh']")).toBeNull();
    await click("有更新");
    expect(document.body.textContent).toContain("个人助理需要重载才能用上新代码");
    const freshnessFetchesBefore = freshnessFetches;
    await click("重载个人助理");
    expect(assistantInvoke).toHaveBeenCalledExactlyOnceWith({ operation: "restartHost", reason: "code_reload" });
    // Success invalidates the freshness verdict so the banner re-evaluates.
    expect(freshnessFetches).toBeGreaterThan(freshnessFetchesBefore);
  });

  it("keeps the banner with an auto-reload note when the host is busy", async () => {
    assistantInvoke.mockResolvedValue({ restarted: false, state: "ASSISTANT_HOST_BUSY" });
    vi.stubGlobal("vibelutionLauncherAssistant", { invoke: assistantInvoke });
    await mountShell({
      health: { servingRelease: "release-serving", activeRelease: "release-serving" },
      freshness: assistantHostFreshnessPayload(),
    });
    expectBanner("有更新");
    await click("有更新");
    expect(document.body.textContent).toContain("个人助理需要重载才能用上新代码");
    await click("重载个人助理");
    expect(document.body.textContent).toContain("个人助理正在处理任务。空闲后会尝试自动重载");
    // No freshness refetch was demanded by a busy outcome.
    expect(consoleWarn).not.toHaveBeenCalledWith("[update] assistant host reload failed", expect.anything());
  });

  it("shows a retryable failure note when manual reload fails and clears it after a succeeding retry", async () => {
    assistantInvoke
      .mockRejectedValueOnce(new Error("ASSISTANT_HOST_RESTART_FAILED"))
      .mockResolvedValueOnce({ restarted: true, state: "ready" });
    vi.stubGlobal("vibelutionLauncherAssistant", { invoke: assistantInvoke });
    await mountShell({
      health: { servingRelease: "release-serving", activeRelease: "release-serving" },
      freshness: assistantHostFreshnessPayload(),
    });
    expectBanner("有更新");
    await click("有更新");
    const freshnessFetchesBefore = freshnessFetches;
    await click("重载个人助理");
    expect(consoleWarn).toHaveBeenCalledWith("[update] assistant host reload failed", "ASSISTANT_HOST_RESTART_FAILED");
    expect(document.body.textContent).toContain("重载个人助理失败，可稍后重试");
    expect(button("重载个人助理").disabled).toBe(false);
    // Retry succeeds: clears the failure note and refreshes the freshness verdict.
    await click("重载个人助理");
    expect(assistantInvoke).toHaveBeenCalledTimes(2);
    expect(document.body.textContent).not.toContain("重载个人助理失败，可稍后重试");
    expect(freshnessFetches).toBeGreaterThan(freshnessFetchesBefore);
  });

  it("stays hidden when only the assistant layer is current (requiredAction none)", async () => {
    await mountShell({
      health: { servingRelease: "release-serving", activeRelease: "release-serving" },
      freshness: { ...assistantHostFreshnessPayload(), requiredAction: "none" },
    });
    expectBanner("运行 v3.6.0");
    expect(container!.textContent).not.toContain("v3.6.1");
    expect(container!.textContent).not.toContain("个人助理需要重载");
    expect(container!.textContent).not.toContain("有更新");
  });
});
