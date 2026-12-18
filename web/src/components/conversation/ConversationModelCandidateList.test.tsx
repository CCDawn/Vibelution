// @vitest-environment happy-dom
import React, { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  ConversationModelCandidateList,
  type ConversationModelCandidateGroup,
} from "./ConversationModelCandidateList";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let root: Root | undefined;
let container: HTMLDivElement;

afterEach(async () => {
  await act(async () => root?.unmount());
  root = undefined;
  container?.remove();
});

const GROUPS: ConversationModelCandidateGroup[] = [
  {
    groupKey: "alpha",
    groupLabel: "Alpha 服务",
    badge: "A",
    accent: "var(--accent-cool)",
    presentation: "provider",
    items: [
      { key: "alpha-1", label: "Alpha 一号", title: "alpha-1" },
      { key: "alpha-2", label: "Alpha 二号", title: "alpha-2", reason: "尚未配置", reasonCode: "no-key" },
    ],
  },
  {
    groupKey: "beta",
    groupLabel: "Beta 服务",
    badge: "B",
    accent: "var(--state-success)",
    presentation: "provider",
    items: [
      { key: "beta-1", label: "Beta 一号", title: "beta-1" },
      { key: "beta-2", label: "Beta 二号", title: "beta-2" },
    ],
  },
];

function options() {
  return [...document.querySelectorAll<HTMLButtonElement>('[role="option"]')];
}

function listPanel() {
  return document.querySelector<HTMLElement>('[aria-label="模型候选"]')!;
}

function groupHeader(name: string) {
  return [...document.querySelectorAll<HTMLButtonElement>("button[aria-expanded]")]
    .find(node => (node.textContent || "").includes(name))!;
}

async function renderList(props: {
  appearance?: "default" | "compact";
  groups?: ConversationModelCandidateGroup[];
  defaultExpandedGroupKeys?: string[];
  selectedKey?: string;
  disabled?: boolean;
  initialQuery?: string;
  searchLabel?: string;
  searchPlaceholder?: string;
  emptyLabel?: string;
  emptyDescription?: React.ReactNode;
  emptyAction?: React.ReactNode;
  statusNotice?: React.ReactNode;
  onSelect?: (key: string) => void;
  onQueryChange?: (query: string) => void;
} = {}) {
  const onSelect = props.onSelect ?? vi.fn();
  const onQueryChange = props.onQueryChange ?? vi.fn();
  function Harness() {
    const [query, setQuery] = useState(props.initialQuery ?? "");
    return (
      <ConversationModelCandidateList
        lang="zh"
        appearance={props.appearance ?? "compact"}
        groups={props.groups ?? GROUPS}
        selectedKey={props.selectedKey ?? "alpha-1"}
        disabled={props.disabled ?? false}
        query={query}
        onQueryChange={(next) => {
          onQueryChange(next);
          setQuery(next);
        }}
        defaultExpandedGroupKeys={props.defaultExpandedGroupKeys ?? ["alpha"]}
        onSelect={onSelect}
        listLabel="模型候选"
        searchLabel={props.searchLabel}
        searchPlaceholder={props.searchPlaceholder}
        emptyLabel={props.emptyLabel}
        emptyDescription={props.emptyDescription}
        emptyAction={props.emptyAction}
        statusNotice={props.statusNotice}
      />
    );
  }
  container = document.createElement("div");
  document.body.append(container);
  root = createRoot(container);
  await act(async () => root!.render(<Harness />));
  return { onSelect, onQueryChange };
}

describe("ConversationModelCandidateList", () => {
  it("keeps the default appearance and Agent group behavior unchanged", async () => {
    const onSelect = vi.fn();
    await renderList({ appearance: "default", onSelect, defaultExpandedGroupKeys: ["alpha"] });
    expect(document.querySelector('[data-appearance="default"]')).toBeTruthy();
    const search = document.querySelector<HTMLInputElement>('input[aria-label="搜索模型"]')!;
    expect(search).toBeTruthy();
    expect(search.placeholder).toBe("搜索模型");
    expect(document.querySelector('button[aria-label="清除搜索"]')).toBeNull();
    expect(groupHeader("Alpha").getAttribute("aria-expanded")).toBe("true");
    expect(groupHeader("Beta").getAttribute("aria-expanded")).toBe("false");
    expect(document.getElementById(groupHeader("Beta").getAttribute("aria-controls")!)?.hidden).toBe(true);

    await act(async () => groupHeader("Beta").click());
    expect(groupHeader("Beta").getAttribute("aria-expanded")).toBe("true");
    expect(visibleOptions().map(node => node.textContent || "").join("|")).toContain("Beta 一号");

    await act(async () => options().find(node => (node.textContent || "").includes("Beta 二号"))!.click());
    expect(onSelect).toHaveBeenCalledWith("beta-2");
  });

  it("renders compact provider headers, a static recent section and status notice", async () => {
    const groups: ConversationModelCandidateGroup[] = [
      {
        groupKey: "__recent__",
        groupLabel: "最近使用",
        presentation: "section",
        items: [{
          key: "gamma-1",
          label: "Gamma 最近模型",
          title: "gamma-1",
          badge: "G",
          accent: "var(--state-success)",
          meta: "Gamma 服务",
        }],
      },
      ...GROUPS,
    ];
    await renderList({
      groups,
      defaultExpandedGroupKeys: ["alpha"],
      initialQuery: "",
      searchPlaceholder: "搜索模型或服务商",
      statusNotice: <div role="status">模型切换已锁定</div>,
    });

    expect(document.body.textContent).toContain("模型切换已锁定");
    const search = document.querySelector<HTMLInputElement>('input[aria-label="搜索模型"]')!;
    expect(search.placeholder).toBe("搜索模型或服务商");
    expect(document.querySelector(".lucide-search")).toBeTruthy();

    const section = document.querySelector<HTMLElement>('section[data-presentation="section"]')!;
    expect(section).toBeTruthy();
    expect(section.textContent).toContain("最近使用");
    expect(section.querySelector("button[aria-expanded]")).toBeNull();
    expect(section.querySelector('[role="listbox"]')?.hasAttribute("hidden")).toBe(false);
    const recentRow = section.querySelector<HTMLButtonElement>('[role="option"]')!;
    expect(recentRow.textContent).toContain("Gamma 最近模型");
    expect(recentRow.textContent).toContain("Gamma 服务");
    expect(recentRow.getAttribute("aria-selected")).toBe("false");
    const recentBadge = recentRow.querySelector<HTMLElement>('span[aria-hidden="true"]')!;
    expect(recentBadge.textContent).toBe("G");
    expect(recentBadge.style.color).toBe("var(--state-success)");

    const alpha = groupHeader("Alpha");
    expect(alpha.getAttribute("aria-expanded")).toBe("true");
    expect(alpha.textContent).toContain("Alpha 服务");
    expect(alpha.textContent).toContain("2 个模型");
    expect(alpha.querySelector("svg.lucide-chevron-down")?.getAttribute("class") ?? "")
      .not.toContain("-rotate-90");
    expect(alpha.querySelector<HTMLElement>('span[aria-hidden="true"]')?.textContent).toBe("A");
    const alphaBadge = alpha.querySelector<HTMLElement>('span[aria-hidden="true"]')!;
    expect(alphaBadge.style.color).toBe("var(--accent-cool)");

    const beta = groupHeader("Beta");
    expect(beta.getAttribute("aria-expanded")).toBe("false");
    expect(beta.textContent).toContain("Beta 服务");
    expect(beta.textContent).toContain("2 个模型");
    expect(beta.querySelector("svg.lucide-chevron-down")?.getAttribute("class") ?? "")
      .toContain("-rotate-90");
    expect(document.getElementById(beta.getAttribute("aria-controls")!)?.hidden).toBe(true);

    await act(async () => beta.click());
    expect(beta.getAttribute("aria-expanded")).toBe("true");
    expect(beta.querySelector("svg.lucide-chevron-down")?.getAttribute("class") ?? "")
      .not.toContain("-rotate-90");
    expect(document.getElementById(beta.getAttribute("aria-controls")!)?.hidden).toBe(false);

    // The section heading cannot collapse even after clicking around it.
    expect(section.textContent).toContain("最近使用");
    expect(section.querySelector('[role="listbox"]')?.hasAttribute("hidden")).toBe(false);

    const blocked = options().find(node => (node.textContent || "").includes("Alpha 二号"))!;
    expect(blocked.disabled).toBe(true);
    expect(blocked.textContent).toContain("尚未配置");
  });

  it("clears compact search and refocuses the fixed search field", async () => {
    const queries: string[] = [];
    function Controlled() {
      const [query, setQuery] = useState("Al");
      return (
        <ConversationModelCandidateList
          lang="zh"
          appearance="compact"
          groups={GROUPS}
          selectedKey="alpha-1"
          query={query}
          onQueryChange={(next) => {
            queries.push(next);
            setQuery(next);
          }}
          defaultExpandedGroupKeys={["alpha"]}
          onSelect={vi.fn()}
          listLabel="模型候选"
          searchLabel="搜索模型"
          searchPlaceholder="搜索模型或服务商"
        />
      );
    }
    container = document.createElement("div");
    document.body.append(container);
    root = createRoot(container);
    await act(async () => root!.render(<Controlled />));
    const search = document.querySelector<HTMLInputElement>('input[aria-label="搜索模型"]')!;
    const clear = document.querySelector<HTMLButtonElement>('button[aria-label="清除搜索"]')!;
    expect(clear).toBeTruthy();
    await act(async () => clear.click());
    expect(queries.at(-1)).toBe("");
    expect(search.value).toBe("");
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 30));
    });
    expect(document.activeElement).toBe(search);
  });

  it("renders compact empty description and action, and keeps the search header while filtering", async () => {
    const onAction = vi.fn();
    await renderList({
      groups: [],
      initialQuery: "zzz",
      emptyLabel: "没有匹配的模型",
      emptyDescription: "换个关键词，或检查对应服务是否已经启用。",
      emptyAction: <button type="button" onClick={onAction}>清除搜索</button>,
    });
    expect(document.body.textContent).toContain("没有匹配的模型");
    expect(document.body.textContent).toContain("换个关键词，或检查对应服务是否已经启用。");
    expect(document.querySelector<HTMLInputElement>('input[aria-label="搜索模型"]')?.value).toBe("zzz");
    expect(options()).toHaveLength(0);
    const action = [...document.querySelectorAll<HTMLButtonElement>("button")]
      .find(node => node.textContent === "清除搜索")!;
    await act(async () => action.click());
    expect(onAction).toHaveBeenCalledOnce();
  });

  it("hides the search header in compact mode when there are no groups and no query", async () => {
    await renderList({
      groups: [],
      initialQuery: "",
      emptyLabel: "还没有启用的模型服务",
      emptyDescription: "请先在模型设置中启用服务。",
    });
    expect(document.querySelector('input[aria-label="搜索模型"]')).toBeNull();
    expect(document.body.textContent).toContain("还没有启用的模型服务");
    expect(document.body.textContent).toContain("请先在模型设置中启用服务。");
  });

  it("keeps keyboard traversal across expanded compact rows and skips disabled rows", async () => {
    await renderList({ defaultExpandedGroupKeys: ["alpha", "beta"] });
    const panel = listPanel();
    const enabledLabels = ["Alpha 一号", "Beta 一号", "Beta 二号"];
    const optionByLabel = (label: string) =>
      options().find(node => (node.textContent || "").includes(label))!;

    await act(async () => {
      panel.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
    });
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 30));
    });
    expect(document.activeElement).toBe(optionByLabel(enabledLabels[1]!));

    await act(async () => {
      panel.dispatchEvent(new KeyboardEvent("keydown", { key: "End", bubbles: true }));
    });
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 30));
    });
    expect(document.activeElement).toBe(optionByLabel(enabledLabels[2]!));

    await act(async () => {
      panel.dispatchEvent(new KeyboardEvent("keydown", { key: "Home", bubbles: true }));
    });
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 30));
    });
    expect(document.activeElement).toBe(optionByLabel(enabledLabels[0]!));

    await act(async () => {
      panel.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowUp", bubbles: true }));
    });
    await act(async () => {
      await new Promise(resolve => setTimeout(resolve, 30));
    });
    expect(document.activeElement).toBe(optionByLabel(enabledLabels[2]!));
  });
});

function visibleOptions() {
  return options().filter(node => !node.closest("[hidden]"));
}
