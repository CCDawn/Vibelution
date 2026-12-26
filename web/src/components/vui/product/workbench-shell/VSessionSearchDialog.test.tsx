/** @vitest-environment happy-dom */
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { VSessionSearchDialog, type VSessionSearchDialogItem } from "./VSessionSearchDialog";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function item(overrides: Partial<VSessionSearchDialogItem> = {}): VSessionSearchDialogItem {
  return {
    id: "session-1",
    title: "接口重构会话",
    detail: "最后一条消息预览",
    meta: "知识管理员 · 已完成 · 2026-09-01",
    onOpen: vi.fn(),
    ...overrides,
  };
}

const labels = {
  searchPlaceholder: "搜索标题、摘要或会话编号",
  emptyTitle: "没有匹配的会话",
  emptyHint: "换个关键词",
  loadMore: "加载更多",
  loadingMore: "加载中…",
  errorTitle: "搜索请求失败",
  retry: "重试",
  resultSummary: (loaded: number, total: number) => `已加载 ${loaded} / ${total} 个会话`,
  hint: "↑↓ 选择 · Enter 打开 · Esc 关闭",
};

describe("VSessionSearchDialog", () => {
  let container: HTMLDivElement;
  let root: Root;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });

  afterEach(() => {
    act(() => {
      root.unmount();
    });
    container.remove();
  });

  it("renders hit rows with query highlight, meta line and loaded/total summary", async () => {
    act(() => {
      root.render(
        <VSessionSearchDialog
          open
          onOpenChange={() => {}}
          query="重构"
          onQueryChange={() => {}}
          items={[item({ highlight: "重构" })]}
          totalEstimate={7}
          hasMore={false}
          labels={labels}
        />,
      );
    });
    await vi.waitFor(() => {
      expect(document.body.textContent).toContain("接口重构会话");
    });
    expect(document.body.textContent).toContain("最后一条消息预览");
    expect(document.body.textContent).toContain("知识管理员 · 已完成 · 2026-09-01");
    expect(document.body.textContent).toContain("已加载 1 / 7 个会话");
    const marks = Array.from(document.querySelectorAll("mark"));
    expect(marks.map((mark) => mark.textContent)).toEqual(["重构"]);
  });

  it("never reports a total below the loaded row count", async () => {
    const items = Array.from({ length: 51 }, (_, index) =>
      item({ id: `session-${index}`, title: `会话 ${index}` }),
    );
    act(() => {
      root.render(
        <VSessionSearchDialog
          open
          onOpenChange={() => {}}
          query=""
          onQueryChange={() => {}}
          items={items}
          totalEstimate={50}
          hasMore={false}
          labels={labels}
        />,
      );
    });
    await vi.waitFor(() => {
      expect(document.body.textContent).toContain("已加载 51 / 51 个会话");
    });
    expect(document.body.textContent).not.toContain("51 / 50");
  });

  it("marks the modal dialog content as aria-modal and keeps the search surface inside it", async () => {
    act(() => {
      root.render(
        <VSessionSearchDialog
          open
          onOpenChange={() => {}}
          query=""
          onQueryChange={() => {}}
          items={[item()]}
          totalEstimate={1}
          labels={labels}
        />,
      );
    });
    await vi.waitFor(() => {
      expect(document.querySelector('[role="dialog"]')?.getAttribute("aria-modal")).toBe("true");
    });
    const dialog = document.querySelector('[role="dialog"]')!;
    expect(dialog.contains(document.querySelector('input[type="search"]'))).toBe(true);
  });

  it("offers load-more while more pages remain and forwards the click", async () => {
    const onLoadMore = vi.fn();
    act(() => {
      root.render(
        <VSessionSearchDialog
          open
          onOpenChange={() => {}}
          query=""
          onQueryChange={() => {}}
          items={[item(), item({ id: "session-2", title: "第二条" })]}
          totalEstimate={52}
          hasMore
          loadingMore={false}
          onLoadMore={onLoadMore}
          labels={labels}
        />,
      );
    });
    const button = await vi.waitFor(() => {
      const found = Array.from(document.querySelectorAll("button")).find(
        (candidate) => candidate.textContent === "加载更多",
      );
      expect(found).toBeDefined();
      return found as HTMLButtonElement;
    });
    await act(async () => {
      button.click();
    });
    expect(onLoadMore).toHaveBeenCalledTimes(1);
    expect(document.body.textContent).toContain("已加载 2 / 52 个会话");
  });

  it("shows the empty state without results and hides load-more", async () => {
    act(() => {
      root.render(
        <VSessionSearchDialog
          open
          onOpenChange={() => {}}
          query="不存在的词"
          onQueryChange={() => {}}
          items={[]}
          totalEstimate={0}
          hasMore={false}
          labels={labels}
        />,
      );
    });
    await vi.waitFor(() => {
      expect(document.body.textContent).toContain("没有匹配的会话");
    });
    expect(document.body.textContent).toContain("换个关键词");
    expect(Array.from(document.querySelectorAll("button")).some((candidate) => candidate.textContent === "加载更多")).toBe(false);
  });

  it("opens the clicked row and closes the dialog", async () => {
    const onOpen = vi.fn();
    const onOpenChange = vi.fn();
    act(() => {
      root.render(
        <VSessionSearchDialog
          open
          onOpenChange={onOpenChange}
          query=""
          onQueryChange={() => {}}
          items={[item({ onOpen })]}
          totalEstimate={1}
          hasMore={false}
          labels={labels}
        />,
      );
    });
    const row = await vi.waitFor(() => {
      const found = document.querySelector<HTMLElement>("[data-index=\"0\"]");
      expect(found).not.toBeNull();
      return found as HTMLElement;
    });
    await act(async () => {
      row.click();
    });
    expect(onOpen).toHaveBeenCalledTimes(1);
    expect(onOpenChange).toHaveBeenCalledWith(false);
  });

  it.each(["result", "load-more"])("Enter activates the focused %s button without opening the highlighted row", async (targetKind) => {
    const firstOpen = vi.fn();
    const secondOpen = vi.fn();
    const onLoadMore = vi.fn();
    act(() => {
      root.render(
        <VSessionSearchDialog
          open
          onOpenChange={() => {}}
          query=""
          onQueryChange={() => {}}
          items={[item({ onOpen: firstOpen }), item({ id: "session-2", title: "第二条", onOpen: secondOpen })]}
          hasMore
          onLoadMore={onLoadMore}
          labels={labels}
        />,
      );
    });
    const target = await vi.waitFor(() => {
      const found = targetKind === "result"
        ? document.querySelector<HTMLButtonElement>('[data-index="1"]')
        : Array.from(document.querySelectorAll("button")).find((button) => button.textContent === "加载更多");
      expect(found).toBeTruthy();
      return found as HTMLButtonElement;
    });
    await act(async () => {
      target.focus();
      const event = new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true });
      target.dispatchEvent(event);
      // happy-dom does not synthesize the browser's default Enter click.
      if (!event.defaultPrevented) target.click();
    });
    expect(firstOpen).not.toHaveBeenCalled();
    expect(secondOpen).toHaveBeenCalledTimes(targetKind === "result" ? 1 : 0);
    expect(onLoadMore).toHaveBeenCalledTimes(targetKind === "load-more" ? 1 : 0);
  });

  it("keeps the selected hit when pages append and offers one tab stop for the results", async () => {
    const hits = [item(), item({ id: "second" }), item({ id: "third" })];
    const render = (length: number) => act(() => root.render(
      <VSessionSearchDialog open onOpenChange={() => {}} query="test" onQueryChange={() => {}}
        items={hits.slice(0, length)} labels={labels} />,
    ));
    render(2);
    const input = document.querySelector<HTMLInputElement>('input[type="search"]')!;
    await act(async () => input.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true })));
    render(3);
    expect(document.querySelector<HTMLElement>('[data-active="true"]')?.dataset.index).toBe("1");
    expect([...document.querySelectorAll<HTMLButtonElement>("button[data-index]")].map(b => b.tabIndex)).toEqual([-1, 0, -1]);
    await act(async () => input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true })));
    expect(hits[1].onOpen).toHaveBeenCalledOnce();
  });

  it("keeps result focus and selection together when mixing Tab, arrows and Enter", async () => {
    const firstOpen = vi.fn();
    const secondOpen = vi.fn();
    act(() => root.render(
      <VSessionSearchDialog open onOpenChange={() => {}} query="" onQueryChange={() => {}}
        items={[item({ onOpen: firstOpen }), item({ id: "second", onOpen: secondOpen })]} labels={labels} />,
    ));
    const second = await vi.waitFor(() => {
      const found = document.querySelector<HTMLButtonElement>('[data-index="1"]');
      expect(found).toBeTruthy();
      return found!;
    });
    await act(async () => {
      second.focus();
      second.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowUp", bubbles: true, cancelable: true }));
    });
    const first = document.querySelector<HTMLButtonElement>('[data-index="0"]')!;
    expect(first.dataset.active).toBe("true");
    expect(document.activeElement).toBe(first);
    await act(async () => {
      const event = new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true });
      first.dispatchEvent(event);
      if (!event.defaultPrevented) first.click();
    });
    expect(firstOpen).toHaveBeenCalledTimes(1);
    expect(secondOpen).not.toHaveBeenCalled();
  });

  it.each([false, true])("shows request failures and preserves loaded rows (paged=%s)", async (paged) => {
    const onRetry = vi.fn();
    const items = paged ? [item()] : [];
    const render = (retrying = false) => act(() => root.render(
      <VSessionSearchDialog open onOpenChange={() => {}} query="中文" onQueryChange={() => {}}
        items={items} hasMore={paged} error="请求暂时失败" onRetry={onRetry} retrying={retrying} labels={labels} />,
    ));
    render();
    const retry = await vi.waitFor(() => {
      expect(document.querySelector('[role="alert"]')?.textContent).toContain("请求暂时失败");
      const button = Array.from(document.querySelectorAll("button")).find((candidate) => candidate.textContent === "重试");
      expect(button).toBeTruthy();
      return button!;
    });
    expect(document.body.textContent).not.toContain("没有匹配的会话");
    expect(document.querySelectorAll("button[data-index]")).toHaveLength(paged ? 1 : 0);
    expect(Array.from(document.querySelectorAll("button")).some((button) => button.textContent === "加载更多")).toBe(false);
    await act(async () => { retry.click(); });
    expect(onRetry).toHaveBeenCalledTimes(1);
    render(true);
    expect(retry.disabled).toBe(true);
    expect(retry.getAttribute("aria-busy")).toBe("true");
    await act(async () => { retry.click(); });
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("shows loading without an old query error or empty state", async () => {
    act(() => root.render(
      <VSessionSearchDialog open onOpenChange={() => {}} query="新查询" onQueryChange={() => {}}
        items={[]} loading error="旧查询失败" labels={labels} />,
    ));
    await vi.waitFor(() => expect(document.body.textContent).toContain("加载中…"));
    expect(document.querySelector('[role="alert"]')).toBeNull();
    expect(document.body.textContent).not.toContain("没有匹配的会话");
  });

  it("does not activate a result for the Enter that confirms composition", async () => {
    const onOpen = vi.fn();
    act(() => root.render(
      <VSessionSearchDialog open onOpenChange={() => {}} query="中文" onQueryChange={() => {}}
        items={[item({ onOpen })]} labels={labels} />,
    ));
    const search = await vi.waitFor(() => {
      const found = document.querySelector<HTMLInputElement>('input[type="search"]');
      expect(found).toBeTruthy();
      return found!;
    });
    await act(async () => {
      search.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", isComposing: true, bubbles: true, cancelable: true }));
    });
    expect(onOpen).not.toHaveBeenCalled();
    await act(async () => {
      search.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, cancelable: true }));
    });
    expect(onOpen).toHaveBeenCalledTimes(1);
  });

  it("leaves filter controls' arrow and Enter keys to their own action", async () => {
    const onOpen = vi.fn();
    act(() => root.render(
      <VSessionSearchDialog open onOpenChange={() => {}} query="" onQueryChange={() => {}}
        filters={<select aria-label="filter"><option>全部</option><option>Agent A</option></select>}
        items={[item({ onOpen })]} labels={labels} />,
    ));
    const filter = await vi.waitFor(() => {
      const found = document.querySelector<HTMLSelectElement>('select[aria-label="filter"]');
      expect(found).toBeTruthy();
      return found!;
    });
    for (const key of ["ArrowDown", "ArrowUp", "Enter"]) {
      const event = new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true });
      await act(async () => { filter.dispatchEvent(event); });
      expect(event.defaultPrevented).toBe(false);
    }
    expect(onOpen).not.toHaveBeenCalled();
  });
});
