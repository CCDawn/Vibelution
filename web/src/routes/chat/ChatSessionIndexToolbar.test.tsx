// @vitest-environment happy-dom
import React, { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import { VuiProvider } from "../../components/vui";
import { ChatSessionIndexToolbar } from "./ChatSessionIndexToolbar";
import type { SessionListPreferences } from "./sessionListPreferences";

let root: Root | null = null;
let host: HTMLDivElement | null = null;

async function unmount() {
  if (root) await act(async () => root!.unmount());
  root = null;
  host?.remove();
  host = null;
}

afterEach(async () => {
  await unmount();
});

function button(label: string) {
  const result = [...document.querySelectorAll<HTMLButtonElement>("button")].find(
    el => el.getAttribute("aria-label") === label || el.textContent?.trim() === label,
  );
  if (!result) throw new Error(`Missing button: ${label}`);
  return result;
}

async function mount({ lang = "zh", archived: initialArchived = false }: { lang?: "zh" | "en"; archived?: boolean } = {}) {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const onSearch = vi.fn();
  const onCreateSession = vi.fn();
  const onCreateAgent = vi.fn();
  const onCollapse = vi.fn();
  function Harness() {
    const [archived, setArchived] = useState(initialArchived);
    const [preferences, setPreferences] = useState<SessionListPreferences>({ sortBy: "updatedAt", timelineGrouping: false });
    const [createOpen, setCreateOpen] = useState(false);
    const [optionsOpen, setOptionsOpen] = useState(false);
    return <VuiProvider><ChatSessionIndexToolbar lang={lang} archived={archived} preferences={preferences}
      onPreferencesChange={patch => setPreferences(current => ({ ...current, ...patch }))}
      onToggleArchive={() => setArchived(value => !value)} onSearch={onSearch} onCollapse={onCollapse}
      onCreateAgent={onCreateAgent}
      createOpen={createOpen} onCreateOpenChange={setCreateOpen}
      optionsOpen={optionsOpen} onOptionsOpenChange={setOptionsOpen}
      createItems={[{ id: "new-session", label: "新建会话", onSelect: onCreateSession }]} /></VuiProvider>;
  }
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => root!.render(<Harness />));
  return { onSearch, onCreateSession, onCreateAgent, onCollapse };
}

describe("session index toolbar", () => {
  it("keeps create, search, and collapse while archiving directly from the icon", async () => {
    const { onSearch, onCreateSession, onCreateAgent, onCollapse } = await mount();
    expect(host!.querySelector("h2")).toBeNull();
    expect(host!.querySelectorAll("button")).toHaveLength(5);
    expect([...host!.querySelectorAll("button")].some(node => node.getAttribute("aria-label") === "更多与显示选项")).toBe(false);
    expect(host!.querySelector('[data-vui="chat-session-display-options"]')).toBeNull();
    expect(host!.textContent).not.toContain("按日期分组");

    const search = button("搜索会话、Agent 或团队");
    expect(search.textContent).toContain("搜索");
    expect(search.getAttribute("aria-keyshortcuts")).toContain("Control+K");
    await act(async () => search.click());
    expect(onSearch).toHaveBeenCalledOnce();

    const create = button("新建 Agent");
    expect(create.getAttribute("aria-keyshortcuts")).toContain("Control+N");
    await act(async () => create.click());
    expect(onCreateAgent).toHaveBeenCalledOnce();
    expect(onCreateSession).not.toHaveBeenCalled();

    await act(async () => button("更多新建方式").dispatchEvent(
      new PointerEvent("pointerdown", { bubbles: true, button: 0, ctrlKey: false }),
    ));
    await act(async () => document.querySelector<HTMLElement>('[role="menuitem"]')!.click());
    expect(onCreateAgent).toHaveBeenCalledOnce();
    expect(onCreateSession).toHaveBeenCalledOnce();

    const collapse = host!.querySelector<HTMLButtonElement>("#chat-conversation-index-collapse")!;
    await act(async () => collapse.click());
    expect(onCollapse).toHaveBeenCalledOnce();

    const archive = button("查看已归档");
    expect(archive.textContent?.trim()).toBe("");
    expect(archive.getAttribute("aria-pressed")).toBe("false");
    expect(archive.getAttribute("data-vui")).toBe("session-archive-toggle");
    await act(async () => archive.click());

    expect(host!.querySelector("h2")?.textContent).toBe("已归档");
    expect(host!.querySelector('[data-vui="session-catalog-entry"]')).toBeNull();
    expect(host!.querySelectorAll("button")).toHaveLength(3);
    const back = button("返回会话");
    expect(back.getAttribute("data-vui")).toBe("session-archive-toggle");
    expect(back.getAttribute("aria-pressed")).toBe("true");
  });

  it("keeps archived sorting and date grouping in one popover without repeating return", async () => {
    await mount();
    await act(async () => button("查看已归档").click());
    expect(host!.querySelector("h2")?.textContent).toBe("已归档");
    expect(host!.querySelector('[data-vui="session-catalog-entry"]')).toBeNull();
    expect(button("返回会话").textContent).toContain("返回会话");

    await act(async () => button("排序与分组").click());
    const popover = document.querySelector<HTMLElement>('[data-vui="chat-session-display-options"]');
    expect(popover).toBeTruthy();
    const updated = popover!.querySelector<HTMLInputElement>('input[value="updatedAt"]')!;
    const created = popover!.querySelector<HTMLInputElement>('input[value="createdAt"]')!;
    expect(updated.checked).toBe(true);
    expect(created.checked).toBe(false);
    expect(popover!.textContent).toContain("最近更新优先");
    expect(popover!.textContent).toContain("最近创建优先");
    await act(async () => created.click());
    expect(created.checked).toBe(true);
    expect(updated.checked).toBe(false);

    const groupingHost = popover!.querySelector<HTMLElement>('[data-vui="chat-session-timeline-toggle"]')!;
    expect(groupingHost.textContent).toContain("按日期分组");
    const grouping = groupingHost.querySelector<HTMLInputElement>('input[type="checkbox"]')!;
    await act(async () => grouping.click());
    expect(grouping.checked).toBe(true);

    expect(popover!.querySelector('[data-vui="session-archive-toggle"]')).toBeNull();
    expect(popover!.textContent).not.toContain("返回会话");
    expect([...document.querySelectorAll("button")].filter(node => (
      node.getAttribute("aria-label") === "返回会话" || node.textContent?.includes("返回会话")
    ))).toHaveLength(1);

    await act(async () => button("返回会话").click());
    expect(host!.querySelector('[data-vui="chat-session-display-options"]')).toBeNull();
    expect(button("查看已归档").getAttribute("aria-pressed")).toBe("false");

    await act(async () => button("查看已归档").click());
    await act(async () => button("排序与分组").click());
    const reopened = document.querySelector<HTMLElement>('[data-vui="chat-session-display-options"]')!;
    expect(reopened.querySelector<HTMLInputElement>('input[value="createdAt"]')?.checked).toBe(true);
    expect(reopened.querySelector<HTMLInputElement>('[data-vui="chat-session-timeline-toggle"] input[type="checkbox"]')?.checked).toBe(true);
  });

  it("offers an English archive shortcut and a single return action", async () => {
    await mount({ lang: "en" });
    await act(async () => button("View archived").click());
    expect(host!.querySelector("h2")?.textContent).toBe("Archived");
    await act(async () => button("Back to chats").click());
    expect(button("View archived").getAttribute("aria-pressed")).toBe("false");
  });
});
