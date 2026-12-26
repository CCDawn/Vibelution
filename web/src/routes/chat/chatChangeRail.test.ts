import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import type { GitFileDiff } from "../../api/types";
import { ChatChangeRail } from "./ChatChangeRail";
import { ChatCenterTabStrip } from "./ChatCenterTabStrip";
import { ChatRightRail } from "./ChatRightRail";
import { EMPTY_CHAT_RIGHT_RAIL, openChatRightRailTab } from "./chatRightRailModel";
import { buildChatChangeRail } from "./chatChangeRailModel";
import { selectGitRailPath } from "./useChatGitRail";

const here = dirname(fileURLToPath(import.meta.url));

const base = {
  companion: false,
  finance: false,
  group: false,
  changedFiles: [] as string[],
  openTabs: [] as string[],
  activeTab: "agent",
};

function rail(overrides: Partial<Parameters<typeof buildChatChangeRail>[0]>) {
  return buildChatChangeRail({ ...base, ...overrides });
}

describe("buildChatChangeRail", () => {
  it("stays hidden for companion, finance, and group surfaces", () => {
    const files = ["web/src/app.ts"];
    expect(rail({ companion: true, changedFiles: files }).show).toBe(false);
    expect(rail({ finance: true, changedFiles: files }).show).toBe(false);
    expect(rail({ group: true, changedFiles: files }).show).toBe(false);
  });

  it("stays hidden when the session has no real file path", () => {
    expect(rail({}).show).toBe(false);
    expect(rail({
      changedFiles: ["", "agent"],
      openTabs: ["cli-agent-run:run-1"],
    })).toEqual({ show: false, paths: [], selectedPath: null });
  });

  it("lists changed files first and selects the first one while the conversation stays open", () => {
    expect(rail({
      changedFiles: ["web/src/a.ts", "web/src/b.ts"],
      activeTab: "agent",
    })).toEqual({
      show: true,
      paths: ["web/src/a.ts", "web/src/b.ts"],
      selectedPath: "web/src/a.ts",
    });
  });

  it("keeps an open file selected and appends other open files after the changes", () => {
    expect(rail({
      changedFiles: ["web/src/a.ts"],
      openTabs: ["web/src/b.ts", "agent", "cli-agent-run:run-1"],
      activeTab: "web/src/b.ts",
    })).toEqual({
      show: true,
      paths: ["web/src/a.ts", "web/src/b.ts"],
      selectedPath: "web/src/b.ts",
    });
  });

  it("normalizes slashes and drops duplicate paths", () => {
    expect(rail({
      changedFiles: ["web\\src\\a.ts", "web/src/a.ts"],
      openTabs: ["web/src/a.ts"],
      activeTab: "web\\src\\a.ts",
    })).toEqual({
      show: true,
      paths: ["web/src/a.ts"],
      selectedPath: "web/src/a.ts",
    });
  });
});

describe("ChatChangeRail", () => {
  it("lists this turn's files while the diff is still loading", () => {
    const html = renderToStaticMarkup(
      React.createElement(ChatChangeRail, {
        className: "status-rail",
        lang: "zh",
        paths: ["web/src/a.ts", "notes/readme.md"],
        selectedPath: "web/src/a.ts",
        changedPaths: new Set(["web/src/a.ts"]),
        diff: undefined,
        diffLoading: true,
        hasDiff: false,
        file: null,
        fileLoading: false,
        fileError: "",
        sourceLabel: "当前会话",
        onSelect: () => undefined,
      }),
    );

    expect(html).toContain("本轮改动");
    expect(html).toContain("a.ts");
    expect(html).toContain("notes/readme.md");
    expect(html).toContain('aria-pressed="true"');
    expect(html).toContain("正在打开文件");
    expect(html).toContain('id="chat-status-pane"');
  });

  it("falls back to the file preview when there is no diff text", () => {
    const html = renderToStaticMarkup(
      React.createElement(ChatChangeRail, {
        className: "status-rail",
        lang: "zh",
        paths: ["web/src/a.ts"],
        selectedPath: "web/src/a.ts",
        changedPaths: new Set(["web/src/a.ts"]),
        diff: emptyDiff,
        diffLoading: false,
        hasDiff: false,
        file: null,
        fileLoading: false,
        fileError: "无法读取这个文件",
        sourceLabel: "当前会话",
        onSelect: () => undefined,
      }),
    );

    expect(html).toContain("无法读取这个文件");
    expect(html).toContain('role="alert"');
    expect(html).not.toContain("正在打开文件");
  });

  it("explains an opened column that has no files yet", () => {
    const html = renderToStaticMarkup(
      React.createElement(ChatChangeRail, {
        className: "status-rail",
        lang: "zh",
        paths: [],
        selectedPath: null,
        changedPaths: new Set<string>(),
        diff: undefined,
        diffLoading: false,
        hasDiff: false,
        file: null,
        fileLoading: false,
        fileError: "",
        sourceLabel: "当前会话",
        onSelect: () => undefined,
      }),
    );

    expect(html).toContain("本轮改动");
    expect(html).toContain("这次对话还没有改动文件");
    expect(html).not.toContain("正在打开文件");
  });

  it("shows a repository file status beside the path", () => {
    const html = renderToStaticMarkup(
      React.createElement(ChatChangeRail, {
        className: "status-rail",
        lang: "zh",
        embedded: true,
        title: "仓库 · main",
        paths: ["web/src/a.ts"],
        selectedPath: "web/src/a.ts",
        changedPaths: new Set(["web/src/a.ts"]),
        detailByPath: { "web/src/a.ts": "已修改" },
        diff: emptyDiff,
        diffLoading: false,
        hasDiff: false,
        file: null,
        fileLoading: false,
        fileError: "",
        sourceLabel: "当前会话",
        onSelect: () => undefined,
      }),
    );

    expect(html).toContain("仓库 · main");
    expect(html).toContain("已修改");
    expect(html).not.toContain('id="chat-status-pane"');
  });
});

const emptyDiff: GitFileDiff = {
  available: false,
  error: "",
  path: "web/src/a.ts",
  status: "",
  statusLabel: "",
  summary: "",
  diff: "",
  content: "",
  language: "",
  truncated: false,
  binary: false,
};

describe("chat change rail wiring", () => {
  const workbench = readFileSync(resolve(here, "ChatCodingRouteWorkbench.tsx"), "utf8");
  const statusRail = readFileSync(resolve(here, "ChatCodingStatusRail.tsx"), "utf8");
  const centerTabs = readFileSync(resolve(here, "ChatCodingCenterTabs.tsx"), "utf8");
  const railPreview = readFileSync(resolve(here, "useChatRailPreview.ts"), "utf8");

  it("keeps the center conversation open while the right column shows the file", () => {
    expect(workbench).toContain("useChatRailPreview({");
    expect(railPreview).toContain("buildChatChangeRail");
    expect(workbench).toContain("changeRailOpened");
    // A hidden session rail cannot host the notifications or changes panel.
    expect(workbench).toContain("const ordinaryChangeRail = !verifiedCompanionMode && !embeddedSurface && !sessionBrowserVisible;");
    expect(workbench).toContain("setProjectUtilityHost(ordinaryChangeRail)");
    expect(workbench).toContain("taskCenterEntry && (sessionsQuery.isSuccess || activeSessionBootstrapQuery.isSuccess)");
    expect(workbench).toContain("conversationWorkspaceTab");
    expect(workbench).toContain('activeCliAgentRunId || !changeRail.show');
    expect(workbench).toContain("<ChatCodingCenterTabs");
    expect(centerTabs).toContain("workspaceActiveTab={conversationWorkspaceTab}");
    expect(centerTabs).toContain("activeTab={workspace.activeTab}");
    expect(statusRail).toContain("openPreviewTab(activeSessionId, path)");
    // Browsing fills the main content plane; the original conversation restores its side rail on return.
    expect(centerTabs).toContain('rightRailLabel={ordinaryChangeRail && !sessionBrowserVisible ? (lang === "zh" ? "侧栏" : "Side") : undefined}');
    expect(workbench).toContain("ChatCodingStatusRail");
    expect(statusRail).toContain("ChatRightRail");
    expect(railPreview).toContain('activeRailTab?.kind === "review"');
    expect(railPreview).toContain("useChatGitRail");
    expect(workbench).not.toContain("ChatSidePane");
  });
});

describe("repository tab", () => {
  it("keeps the picked file when it is still in the list", () => {
    expect(selectGitRailPath(["a.ts", "b.ts"], "b.ts")).toBe("b.ts");
    expect(selectGitRailPath(["a.ts"], "missing.ts")).toBe("a.ts");
    expect(selectGitRailPath([], "a.ts")).toBeNull();
  });

  it("offers this chat and the repository inside the review tab", () => {
    const html = renderToStaticMarkup(
      React.createElement(ChatRightRail, {
        className: "rail",
        lang: "zh",
        sessionId: "session-1",
        model: openChatRightRailTab(EMPTY_CHAT_RIGHT_RAIL, { kind: "review", title: "审查" }),
        onModelChange: () => undefined,
        onCollapse: () => undefined,
        devtools: null,
        terminalRun: null,
        terminalMountedInCenter: false,
        onOpenFile: () => undefined,
        review: {
          sessionTitle: "这次对话",
          sessionEmptyLabel: "这次对话还没有改动文件",
          sessionPaths: [],
          sessionSelectedPath: null,
          sessionChangedPaths: new Set<string>(),
          gitTitle: "仓库",
          gitEmptyLabel: "工作区是干净的",
          gitPending: false,
          gitPendingLabel: "正在读取仓库",
          gitUnavailableLabel: "",
          gitPaths: [],
          gitSelectedPath: null,
          diff: undefined,
          diffLoading: false,
          hasDiff: false,
          file: null,
          fileLoading: false,
          fileError: "",
          sourceLabel: "当前会话",
          onSelectSessionFile: () => undefined,
          onSelectGitFile: () => undefined,
        },
      }),
    );
    expect(html).toContain('id="chat-status-pane"');
    expect(html).toContain("审查");
    expect(html).toContain("这次对话");
    expect(html).toContain("这次对话还没有改动文件");
    expect(html).toContain("仓库");
    expect(html).toContain("工作区是干净的");
  });
});

describe("change rail tab-strip toggle", () => {
  const styles = new Proxy({}, { get: () => "tab" }) as Record<string, string>;

  function strip(overrides: Partial<React.ComponentProps<typeof ChatCenterTabStrip>>) {
    return React.createElement(ChatCenterTabStrip, {
      styles,
      lang: "zh",
      agentSessionLabel: "会话",
      chatReturnTarget: null,
      chatReturnLabel: "",
      groupPanelActive: false,
      projectBusActive: false,
      showSessionTabs: false,
      showAgentFallbackTab: false,
      workspaceActiveTab: "agent",
      sessionTabs: null,
      fileTabs: null,
      leftOverlayVisible: true,
      rightOverlayVisible: true,
      statusRailAvailable: false,
      rightRailLabel: "改动",
      rightRailOpen: false,
      conversationIndexOverlayOpen: false,
      statusRailOverlayOpen: false,
      onActivateAgentFallbackTab: () => undefined,
      onToggleLeftOverlay: () => undefined,
      onToggleRightOverlay: () => undefined,
      ...overrides,
    });
  }

  it("keeps the changes button on a wide window even before any file exists", () => {
    const html = renderToStaticMarkup(strip({}));
    expect(html).toContain('id="chat-status-toggle"');
    expect(html).toContain("改动");
    expect(html).toContain('aria-expanded="false"');
  });

  it("leaves the wide companion window without a second right-rail button", () => {
    const html = renderToStaticMarkup(strip({
      rightRailLabel: undefined,
      rightOverlayVisible: true,
      statusRailAvailable: true,
    }));
    expect(html).not.toContain('id="chat-status-toggle"');
  });
});
