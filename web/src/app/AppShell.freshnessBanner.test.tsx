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

/** Minimal chat route: reports startup readiness like real route surfaces do. */
function ReportingChatRoute() {
  const reportReady = React.useContext(WorkbenchStartupReadyContext);
  React.useEffect(() => { reportReady?.(); }, [reportReady]);
  return <div>chat route</div>;
}

async function mountShell(options: { health: Record<string, unknown>; freshness: Record<string, unknown> }) {
  seedControlTokenForTests();
  setBrowserTelemetryStartupPending(true);
  vi.stubGlobal("fetch", vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
    const url = new URL(String(input), window.location.origin);
    const path = url.pathname;
    if (path === "/api/runtime/frontend/switch" && (init?.method ?? "GET") === "POST") {
      return json(switchResponses.shift() ?? { status: "unavailable", reason: "exhausted" });
    }
    if (path === "/api/health") return json({ status: "ok", routesReady: true, ...options.health });
    if (path === "/api/runtime/code-freshness") return json(options.freshness);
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
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)); });
}

function button(text: string): HTMLButtonElement {
  const found = [...document.body.querySelectorAll("button")].find((item) => item.textContent?.trim() === text);
  expect(found, `button: ${text}`).toBeTruthy();
  return found as HTMLButtonElement;
}

async function click(text: string) {
  await act(async () => {
    button(text).click();
    await new Promise((resolve) => setTimeout(resolve, 20));
  });
}

async function openUpdatePopover() {
  await click("待刷新");
}

/** The freshness poll starts behind the 6s boot stagger; wait it out. */
async function waitForBanner(text: string) {
  await vi.waitFor(() => {
    expect(container!.textContent).toContain(text);
  }, { timeout: 20_000, interval: 250 });
}

beforeEach(() => {
  switchResponses = [];
  consoleWarn = vi.fn();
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
});

describe("layered freshness banner in the workbench shell", () => {
  it("offers switch-then-refresh and degrades to a restart prompt when the switch is rejected", async () => {
    switchResponses.push({ status: "restart_required", reason: "backend_path_changed" });
    await mountShell({
      health: { servingRelease: "release-serving", activeRelease: "release-active" },
      freshness: freshnessPayload("reload_page"),
    });
    // Reload-only state reads as refresh in the topbar entry and the badge.
    await waitForBanner("待刷新");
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
    await waitForBanner("有更新");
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
      await waitForBanner("待刷新");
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

  it("reload notice dismisses for this page session and stays dismissible across polls", async () => {
    await mountShell({
      health: { servingRelease: "release-serving", activeRelease: "release-active" },
      freshness: freshnessPayload("reload_page"),
    });
    await waitForBanner("待刷新");
    await openUpdatePopover();
    await click("暂不提醒");
    // The topbar trigger is gone; the non-dismissible badge marker remains.
    const triggerGone = ![...document.body.querySelectorAll("button")]
      .some((item) => item.textContent?.trim() === "待刷新");
    expect(triggerGone).toBe(true);
    expect(document.body.querySelector("[data-badge-action='refresh']")).toBeTruthy();
  });
});
