// @vitest-environment happy-dom
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { VuiProvider } from "../../components/vui";
import type { SessionSummary } from "../../api/types";
import { ChatConversationIndexPanel, type ChatConversationIndexPanelProps } from "./ChatConversationIndexPanel";

const sessions = Array.from({ length: 21 }, (_, i) => ({
  id: String(i), title: `Notes ${i}`, taskSummary: "", status: "ready", currentPhase: "ready", lastActive: "",
  updatedAt: new Date(2026, 10, i + 1).toISOString(),
  createdAt: new Date(2026, 9, 21 - i).toISOString(),
  archiveState: { status: "archived", source: "session_archive" },
} satisfies SessionSummary));

async function renderArchive() {
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const host = document.createElement("div");
  const root = createRoot(host);
  const open = vi.fn(), restore = vi.fn(), retry = vi.fn();
  const render = (patch: Partial<ChatConversationIndexPanelProps> = {}) => act(async () => {
    // No live Agent is needed to recover an archived conversation.
    const input = {
      showArchivedSessions: true, archivedSessions: sessions, archiveVisibleAgents: [],
      sessionsById: new Map(), allVisibleSessions: [], sessionComposerErrors: {},
      sessionArchiveMutation: { isPending: false }, archivedTotalEstimate: sessions.length,
      sessionListPrefs: { sortBy: "updatedAt", timelineGrouping: false }, lang: "zh",
      t: (key: string) => key, handleOpenDirectSession: open, handleArchiveSession: restore,
      onRetryArchive: retry, ...patch,
    } as unknown as ChatConversationIndexPanelProps;
    root.render(<VuiProvider><ChatConversationIndexPanel {...input} /></VuiProvider>);
  });
  await render();
  const ids = () => [...host.querySelectorAll<HTMLElement>("[data-archive-id]")].map(el => el.dataset.archiveId);
  return { host, render, ids, open, restore, retry, unmount: () => act(async () => root.unmount()) };
}

it("shows the archive in place and finds a row beyond the collapsed list", async () => {
  const view = await renderArchive();
  try {
    expect(view.ids()).toHaveLength(20);
    expect(view.ids()[0]).toBe("20");
    await view.render({ sessionListPrefs: { sortBy: "createdAt", timelineGrouping: true } });
    expect(view.ids()[0]).toBe("0");
    expect(view.host.querySelectorAll("h3")).toHaveLength(20);
    const input = view.host.querySelector("input")!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, "notes 20");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(view.ids()).toEqual(["20"]);
    const [open, restore] = view.host.querySelectorAll<HTMLButtonElement>("[data-archive-id] button");
    await act(async () => open.click());
    expect(view.open).toHaveBeenCalledWith("20");
    expect(view.restore).not.toHaveBeenCalled();
    await act(async () => restore.click());
    expect(view.restore).toHaveBeenCalledWith(sessions[20]);
  } finally { await view.unmount(); }
});

it("keeps loaded archives on failure and distinguishes retry, pending and empty views", async () => {
  const view = await renderArchive();
  try {
    await view.render({ archiveError: "offline" });
    expect(view.ids()).toHaveLength(20);
    await act(async () => view.host.querySelector<HTMLButtonElement>("[data-archive-retry]")!.click());
    expect(view.retry).toHaveBeenCalledOnce();
    await view.render({ archivedSessions: [], archivedSessionsPending: true });
    expect(view.host.textContent).not.toContain("noArchivedSessions");
    await view.render({ archivedSessions: [], archiveError: "offline" });
    expect(view.host.textContent).not.toContain("noArchivedSessions");
    await view.render({ archivedSessions: [] });
    expect(view.host.textContent).toContain("noArchivedSessions");
  } finally { await view.unmount(); }
});
