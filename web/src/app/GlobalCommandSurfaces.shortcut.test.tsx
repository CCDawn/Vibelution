// @vitest-environment happy-dom
import React, { act, useEffect, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { GlobalCommandSurfaces } from "./GlobalCommandSurfaces";
import { SESSION_INDEX_SEARCH_EVENT } from "../shortcuts/sessionSearchDispatch";
import { writeStoredShortcutOverrides } from "../shortcuts/shortcutOverrides";

const navigateMock = vi.hoisted(() => vi.fn());
vi.mock("@tanstack/react-query", () => ({ useQuery: () => ({data:{}}) }));
vi.mock("react-router-dom", () => ({ useNavigate: () => navigateMock }));
vi.mock("../i18n/useShellI18n", () => ({useShellI18n: () => ({lang:"zh", t:(key:string)=>key})}));
const search = vi.hoisted(() => ({
  sessions: [] as {id: string; title: string}[], isLoading: false,
  searchError: "", hasMore: false, isLoadingMore: false, isFetching: false,
  debouncedQueryText: "", retrySearch: vi.fn(), loadMore: vi.fn(),
}));
vi.mock("../routes/useSessionSearchQuery", () => ({ useSessionSearchQuery: () => search }));
let root: Root;
let host: HTMLDivElement;
beforeEach(() => { Object.assign(search, { sessions: [], isLoading: false, searchError: "", hasMore: false }); localStorage.clear(); writeStoredShortcutOverrides({}); navigateMock.mockReset(); });
afterEach(async () => {if(root)await act(async () => root.unmount());host?.remove();localStorage.clear();});
function ChatSearchHarness() {
  const [opens,setOpens]=useState(0);
  useEffect(()=>{const handle=(event:Event)=>{event.preventDefault();setOpens(n=>n+1);};
    window.addEventListener(SESSION_INDEX_SEARCH_EVENT,handle);return()=>window.removeEventListener(SESSION_INDEX_SEARCH_EVENT,handle);},[]);
  return <div data-testid="chat-search">{opens}</div>;
}
async function mount(chat: boolean) {
  (globalThis as {IS_REACT_ACT_ENVIRONMENT?:boolean}).IS_REACT_ACT_ENVIRONMENT=true;
  host=document.createElement("div");document.body.append(host);root=createRoot(host);
  await act(async()=>root.render(<><GlobalCommandSurfaces />{chat?<ChatSearchHarness />:null}</>));
}
async function key(letter:string) {await act(async()=>window.dispatchEvent(new KeyboardEvent("keydown",{
  key:letter,code:`Key${letter.toUpperCase()}`,ctrlKey:true,bubbles:true,cancelable:true})));}
function paletteInput() { return document.querySelector<HTMLInputElement>('input[aria-label="搜索命令或导航…"]'); }
function paletteRows() { return [...document.querySelectorAll<HTMLButtonElement>('button[data-index]')]; }
async function searchPalette(text: string) {
  const input = paletteInput();
  expect(input).not.toBeNull();
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, text);
    input!.dispatchEvent(new Event("input", { bubbles: true }));
  });
}
describe("global shortcut handoff to mounted Chat search",()=>{
  it("routes default Ctrl+K and session-search Ctrl+P to one Chat surface",async()=>{
    await mount(true);await key("k");await key("p");
    expect(host.querySelector('[data-testid="chat-search"]')?.textContent).toBe("2");
    expect(document.querySelector('[data-vui="global-command-palette"]')).toBeNull();
    expect(document.querySelector('[data-vui="global-session-search"]')).toBeNull();
  });
  it("retains the command palette outside Chat",async()=>{
    await mount(false);await key("k");
    expect(document.querySelector('input[aria-label="搜索命令或导航…"]')).not.toBeNull();
  });
  it("uses one paged search with retry for # and returns to commands when the prefix is removed", async () => {
    await mount(false);
    await key("k");
    search.isLoading = true;
    await searchPalette("#历史");
    const type = async (text: string) => {
      const input = document.querySelector<HTMLInputElement>('input[type="search"]')!;
      await act(async () => {
        Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, text);
        input.dispatchEvent(new Event("input", { bubbles: true }));
      });
    };
    expect(document.body.textContent).toContain("加载中");
    expect(document.body.textContent).not.toContain("没有匹配的会话");
    Object.assign(search, { isLoading: false, searchError: "offline" });
    await type("#历史记");
    const button = (name: string) => [...document.querySelectorAll("button")].find(b => b.textContent === name)!;
    await act(async () => button("重试").click());
    expect(search.retrySearch).toHaveBeenCalledOnce();
    expect(document.activeElement).toBe(document.querySelector('input[type="search"]'));
    Object.assign(search, { sessions: [{ id: "old", title: "历史记录" }], searchError: "", hasMore: true });
    await type("#历史记录");
    await act(async () => button("加载更多").click());
    expect(search.loadMore).toHaveBeenCalledOnce();
    expect(paletteRows()).toHaveLength(1);
    await type("日志");
    expect(paletteInput()?.value).toBe("日志");
    expect(paletteRows()[0].textContent).toContain("navLogs");
    expect(document.querySelectorAll('[role="dialog"]')).toHaveLength(1);
  });

  it("does not run a command when Enter confirms a Chinese composition", async () => {
    await mount(false);
    await key("k");
    await act(async () => paletteInput()!.dispatchEvent(
      new KeyboardEvent("keydown", { key: "Enter", isComposing: true, bubbles: true, cancelable: true }),
    ));
    expect(navigateMock).not.toHaveBeenCalled();
    expect(paletteInput()).not.toBeNull();
  });

  it("honors custom palette bindings while delegating remapped session search",async()=>{
    writeStoredShortcutOverrides({openCommandPalette:["CmdOrCtrl+j"],openSessionSearch:["CmdOrCtrl+x"]});
    await mount(true);await key("k");
    expect(host.querySelector('[data-testid="chat-search"]')?.textContent).toBe("0");
    await key("j");expect(document.querySelector('input[aria-label="搜索命令或导航…"]')).not.toBeNull();
    await key("x");expect(host.querySelector('[data-testid="chat-search"]')?.textContent).toBe("1");
  });
});
describe("command palette navigation routes",()=>{
  const routes = [
    ["navPrompts", "/agents/prompts"],
    ["navTools", "/agents/tools"],
    ["navSkills", "/agents/skills"],
    ["navLogs", "/logs"],
    ["navUsage", "/usage"],
    ["navGit", "/git"],
  ] as const;
  it("lists and navigates to the existing workbench routes while recording MRU",async()=>{
    await mount(false);await key("k");
    for (const [label] of routes) {
      expect(paletteRows().some((row) => row.textContent?.includes(label))).toBe(true);
    }
    for (const [label, target] of routes) {
      if (!paletteInput()) await key("k");
      const row = paletteRows().find((candidate) => candidate.textContent?.includes(label));
      expect(row).toBeDefined();
      await act(async () => row!.click());
      expect(navigateMock).toHaveBeenLastCalledWith(target);
      expect(paletteInput()).toBeNull();
    }
    const recent = JSON.parse(localStorage.getItem("vibelution.commandPalette.recent.v1") ?? "[]") as string[];
    expect(recent).toEqual(expect.arrayContaining(routes.map(([, target]) => `nav:${target}`)));
  });
  it("keeps the new routes searchable and filtered out of > command scope",async()=>{
    await mount(false);await key("k");
    await searchPalette("日志");
    expect(paletteRows()).toHaveLength(1);
    expect(paletteRows()[0].textContent).toContain("navLogs");
    await act(async () => paletteRows()[0].click());
    expect(navigateMock).toHaveBeenCalledWith("/logs");
    await key("k");
    await searchPalette(">");
    expect(paletteRows()).toHaveLength(1);
    expect(paletteRows()[0].textContent).toContain("搜索全部会话");
    for (const [label] of routes) {
      expect(paletteRows().some((row) => row.textContent?.includes(label))).toBe(false);
    }
  });
});
