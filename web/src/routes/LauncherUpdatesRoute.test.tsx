/** @vitest-environment happy-dom */
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { createMemoryRouter, RouterProvider } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { LauncherUpdatesRoute } from "./LauncherUpdatesRoute";

vi.mock("../app/LauncherUpdateTopbar", () => ({
  LauncherUpdateTopbar: ({ lang, onDefer }: { lang: "zh" | "en"; onDefer?: () => void }) => (
    <button type="button" onClick={onDefer}>{lang === "zh" ? "暂不更新" : "Not now"}</button>
  ),
}));
vi.mock("../i18n/useLauncherLanguage", () => ({ useLauncherLanguage: () => "zh" }));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root;
let host: HTMLDivElement;

beforeEach(() => {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
});

afterEach(async () => {
  await act(async () => root.unmount());
  host.remove();
  vi.clearAllMocks();
});

async function renderUpdates(state?: unknown) {
  const initialEntry = state === undefined
    ? "/launcher/updates"
    : { pathname: "/launcher/updates", search: "", hash: "", state };
  const router = createMemoryRouter([
    { path: "/launcher", element: <div data-page="home">home</div> },
    { path: "/launcher/assistant", element: <div data-page="assistant">assistant</div> },
    { path: "/launcher/tools", element: <div data-page="tools">tools</div> },
    { path: "/launcher/model-connection", element: <div data-page="models">models</div> },
    { path: "/launcher/updates", element: <LauncherUpdatesRoute /> },
  ], { initialEntries: [initialEntry] });
  await act(async () => root.render(<RouterProvider router={router} />));
  return router;
}

async function defer() {
  const target = host.querySelector("button");
  expect(target?.textContent).toBe("暂不更新");
  await act(async () => target?.click());
}

describe("Launcher updates return navigation", () => {
  it("identifies the page as the Desktop app updates", async () => {
    await renderUpdates();
    expect(host.querySelector("h1")?.textContent).toBe("桌面应用更新");
  });

  it.each([
    ["/launcher/assistant?panel=tasks#latest", "/launcher/assistant?panel=tasks#latest"],
    ["/launcher/tools?view=diagnostics", "/launcher/tools?view=diagnostics"],
    ["/launcher?view=settings", "/launcher?view=settings"],
    ["/launcher/model-connection", "/launcher/model-connection"],
  ])("returns to the whitelisted source %s", async (returnTo, expected) => {
    const router = await renderUpdates({ launcherUpdatesReturnTo: returnTo });
    await defer();
    expect(router.state.location.pathname + router.state.location.search + router.state.location.hash).toBe(expected);
  });

  it("falls back to the Launcher home for direct visits", async () => {
    const router = await renderUpdates();
    await defer();
    expect(router.state.location.pathname).toBe("/launcher");
  });

  it.each([
    "https://example.com/launcher/assistant",
    "//example.com/launcher",
    "javascript:alert(1)",
    "/chat",
    "/launcher/updates",
    "/launcher/../chat",
    "/launcher/assistant\\n",
    "/launcher/assistant\\evil",
    "",
    null,
  ])("ignores unsafe return target %s", async (returnTo) => {
    const router = await renderUpdates({ launcherUpdatesReturnTo: returnTo });
    await defer();
    expect(router.state.location.pathname).toBe("/launcher");
  });
});
