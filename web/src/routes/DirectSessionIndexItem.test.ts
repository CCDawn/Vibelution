import { describe, expect, it } from "vitest";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import type { SessionSummary } from "../api/types";
import type { AgentDisplayInfo } from "./agentDisplay";
import directSessionIndexItemSource from "./DirectSessionIndexItem.tsx?raw";
import directSessionIndexItemStyles from "./DirectSessionIndexItem.styles";
import {
  buildDirectSessionIndexViewModel,
  DirectSessionIndexItem,
  isAgentRootSession,
  sessionUnreadBadgeTitle,
  sessionUnreadCount,
  sessionIsRunningStatus,
  sessionModelBadgeLabel,
  sessionModelTooltip,
  sessionRunningBadgeLabel,
  sessionRunningBadgeTitle,
  sessionAgentMetaLabel,
  sessionListTitle,
  sessionStatusValue,
  showSessionFunctionLabel,
  showSessionSummaryInline,
} from "./DirectSessionIndexItem";

function makeSession(overrides: Partial<SessionSummary>): SessionSummary {
  return {
    id: "session-1",
    title: "",
    status: "idle",
    taskSummary: "",
    lastActive: "2026-06-09T00:00:00.000Z",
    updatedAt: "2026-06-09T00:00:00.000Z",
    currentPhase: "idle",
    ...overrides,
  };
}

function display(overrides: Partial<AgentDisplayInfo>): AgentDisplayInfo {
  return {
    name: "Agent",
    functionLabel: "",
    modelLabel: "",
    tone: "chat",
    meta: "",
    ...overrides,
  };
}

function renderDirectItem(overrides: Partial<Parameters<typeof DirectSessionIndexItem>[0]> = {}) {
  const session = makeSession({
    agentDisplayName: "顾明澈",
    title: "新会话",
    updatedAt: "2026-06-22T18:54:34.000Z",
    ...overrides.session,
  });
  return renderToStaticMarkup(createElement(DirectSessionIndexItem, {
    active: true,
    editing: false,
    editingTitle: "",
    itemMessage: "",
    itemIsNotice: false,
    missingAgentMessage: "",
    renamePending: false,
    session,
    sessionAvatarFallback: "S",
    sessionAvatarImageUrl: "",
    sessionDisplay: display({ functionLabel: "会话入口", modelLabel: "mimo-v2.5" }),
    sessionSummary: "暂无摘要",
    sessionTitle: "新会话",
    lang: "zh",
    statusLabel: () => "空闲",
    formatTime: () => "06/22 18:54",
    t: (key) => key,
    onCancelRename: () => undefined,
    onContextMenu: () => undefined,
    onDragStart: () => undefined,
    onOpen: () => undefined,
    onRenameTitleChange: () => undefined,
    onSubmitRename: () => undefined,
    ...overrides,
  }));
}

describe("DirectSessionIndexItem helpers", () => {
  it("uses current execution instead of a previous result when fields disagree", () => {
    expect(sessionStatusValue(makeSession({ status: "running", currentPhase: "reading", lastTurnStatus: "failed" }))).toBe("reading");
    expect(sessionStatusValue(makeSession({ status: "ready", currentPhase: "ready", lastTurnStatus: "running" }))).toBe("idle");
  });

  it("keeps current state semantic and rail-based without a redundant badge", () => {
    const markup = renderDirectItem();

    expect(markup).toContain('aria-current="true"');
    expect(markup).toContain('data-selected="true"');
    expect(markup).toContain("sessionItemActive");
    expect(markup).not.toContain("sessionStatusCluster");
    expect(markup).not.toContain("sessionCurrentBadge");
    expect(markup).not.toContain('data-vui="chip"');
    expect(markup).toContain('data-slot="tooltip-trigger"');
    expect(markup).not.toContain('title="新会话 · 模型：mimo-v2.5"');
  });

  it("keeps the selected session visible on the quiet native rail", () => {
    expect(directSessionIndexItemStyles.sessionItemActive).toContain(
      "!bg-[var(--vui-selection-bg)]",
    );
    expect(directSessionIndexItemStyles.sessionItemActive).toContain(
      "data-[selected=true]:!bg-[var(--vui-selection-bg)]",
    );
    expect(directSessionIndexItemStyles.sessionItemActive).not.toContain("accent-cool");
    expect(directSessionIndexItemStyles.sessionItemActive).not.toContain(
      "shadow-[var(--vui-shadow-inset-accent)]",
    );
  });

  it("wires hover/focus prefetch hooks for Cursor-style session warm", () => {
    expect(directSessionIndexItemSource).toContain("onPrefetch?: (sessionId: string) => void");
    expect(directSessionIndexItemSource).toContain("onPointerEnter={() => onPrefetch?.(session.id)}");
    expect(directSessionIndexItemSource).toContain("onFocus={() => onPrefetch?.(session.id)}");
  });

  it("places the timestamp in the title row instead of vertically centering it beside the whole copy block", () => {
    const markup = renderDirectItem({
      session: makeSession({ currentPhase: "running", status: "running" }),
      statusLabel: () => "正在请求",
    });
    const titleRowStart = markup.indexOf("conversationTitleRow");
    const titleRowEnd = markup.indexOf("conversationMetaRow");
    const titleRowMarkup = markup.slice(titleRowStart, titleRowEnd);
    const metaRowMarkup = markup.slice(titleRowEnd);

    expect(titleRowMarkup).toContain("conversationMetaTime");
    expect(titleRowMarkup).toContain("06/22 18:54");
    expect(metaRowMarkup).toContain("sessionStatusCluster");
    expect(metaRowMarkup).not.toContain("conversationMetaTime");
  });

  it("renders the compact row action through a native VUI button instead of generic HeroUI button chrome", () => {
    const markup = renderDirectItem();

    expect(markup).toContain('data-vui="native-button"');
    expect(markup).not.toContain('data-vui="button"');
  });

  it("keeps root direct sessions free of the redundant chat-kind bubble", () => {
    const markup = renderDirectItem();

    expect(markup).not.toContain("conversationKindBadgeDirect");
    expect(markup).not.toContain("会话入口");
  });

  it("renders rename input through the VUI native input boundary", () => {
    const markup = renderDirectItem({
      editing: true,
      editingTitle: "重命名",
    });

    expect(markup).toContain('data-vui="native-input"');
    expect(markup).toContain("sessionTitleInput");
    expect(markup).toContain("重命名");
  });

  it("keeps the model name in the row tooltip instead of rendering a narrow inline badge", () => {
    const markup = renderDirectItem();

    expect(markup).toContain('data-slot="tooltip-trigger"');
    expect(directSessionIndexItemSource).toContain("content={sessionItemTooltip}");
    expect(directSessionIndexItemSource).toContain("{sessionModelTitle ? <span>{sessionModelTitle}</span> : null}");
    expect(markup).not.toContain("agentModelTitleTag");
    expect(markup).not.toContain("agentModelTag");
    expect(markup).not.toContain(">mimo-v2.5</span>");
  });

  it("maps unread inbox counts into the completed blue activity indicator when not active", () => {
    const markup = renderDirectItem({
      active: false,
      session: makeSession({ agentInboxPendingCount: 2, status: "ready", updatedAt: "2026-06-22T10:54:00.000Z" }),
    });

    expect(markup).not.toContain("sessionCurrentBadge");
    expect(markup).not.toContain("sessionUnreadBadge");
    expect(markup).toContain("sessionActivityCompleted");
    expect(markup).toContain("有新消息");
    expect(markup).not.toContain("已完成");
  });

  it("shows running sessions with a green spinner indicator", () => {
    const markup = renderDirectItem({
      session: makeSession({ currentPhase: "tooling", status: "running" }),
      statusLabel: () => "工具调用中",
    });

    expect(markup).toContain("sessionActivityRunning");
    expect(markup).toContain("sessionActivitySpinner");
    expect(markup).toContain("会话进行：工具调用中");
  });

  it("keeps root direct session titles driven by session title before agent display name", () => {
    expect(sessionListTitle(makeSession({ title: "用户改名", agentDisplayName: "Agent 名" }))).toBe("用户改名");
    expect(sessionListTitle(makeSession({ title: "", agentDisplayName: "Agent 名" }))).toBe("Agent 名");
  });

  it("uses ordinary title priority for legacy child records while keeping legacy task titles readable", () => {
    expect(sessionListTitle(makeSession({ sessionKind: "child", taskTitle: "子任务标题", title: "会话标题" }))).toBe("会话标题");
    expect(sessionListTitle(makeSession({
      sessionKind: "child",
      resultCard: { title: "结果卡标题", summary: "摘要" },
      title: "",
    }))).toBe("结果卡标题");
  });

  it("keeps internal Agent identifiers out of the compact session card", () => {
    expect(sessionAgentMetaLabel(makeSession({ agentCode: " A030 ", agentId: "generated-xiaomi-mimo" }))).toBe("");
    expect(sessionAgentMetaLabel(makeSession({ agentCode: "", agentId: "agent-A017" }))).toBe("");
  });

  it("shows readable function labels while keeping raw English role ids out of Chinese cards", () => {
    expect(showSessionFunctionLabel(display({ tone: "chat", functionLabel: "会话入口" }))).toBe(false);
    expect(showSessionFunctionLabel(display({ tone: "chat", functionLabel: "默认对话" }))).toBe(false);
    expect(showSessionFunctionLabel(display({ tone: "chat", functionLabel: "Chat entry" }), "en")).toBe(false);
    expect(showSessionFunctionLabel(display({ tone: "chat", functionLabel: "agent-center-review-session" }))).toBe(false);
    expect(showSessionFunctionLabel(display({ tone: "memory", functionLabel: "知识管理员" }))).toBe(true);
  });

  it("surfaces compact model names in the Chinese card badge and tooltip", () => {
    expect(sessionModelBadgeLabel("小米 MiMo V2.5 Pro")).toBe("小米 MiMo V2.5 Pro");
    expect(sessionModelBadgeLabel("gpt-5")).toBe("gpt-5");
    expect(sessionModelTooltip("小米 MiMo V2.5 Pro", "zh")).toBe("模型：小米 MiMo V2.5 Pro");
    expect(sessionModelTooltip("小米模型", "zh")).toBe("模型：小米模型");
    expect(sessionModelTooltip("gpt-5", "en")).toBe("Model: gpt-5");
  });

  it("shows concise Chinese summaries inline for every session and hides fallback summaries", () => {
    expect(showSessionSummaryInline("我按照前面写一份报告", "zh")).toBe(true);
    expect(showSessionSummaryInline("暂无摘要", "zh")).toBe(false);
    expect(showSessionSummaryInline("Report summary", "zh")).toBe(false);
    expect(showSessionSummaryInline("已完成资料整理", "zh")).toBe(true);
  });

  it("treats Agent sessions uniformly regardless of legacy child metadata", () => {
    const root = makeSession({ agentId: "agent-root", sessionKind: "main" });
    const child = makeSession({ agentId: "agent-root", sessionKind: "child" });

    expect(isAgentRootSession(root)).toBe(true);
    expect(isAgentRootSession(child)).toBe(true);
  });

  it("renders legacy child records without child badges or task-only rename labels", () => {
    const markup = renderDirectItem({
      editing: true,
      editingTitle: "历史会话",
      session: makeSession({
        id: "legacy-child",
        parentSessionId: "parent-1",
        sessionKind: "child",
        taskTitle: "旧任务标题",
        title: "历史会话",
      }),
    });

    expect(markup).not.toContain("conversationKindBadgeChild");
    expect(markup).not.toContain("子对话");
    expect(markup).not.toContain("renameTask");
    expect(markup).toContain('aria-label="renameSession"');
  });

  it("normalizes pending inbox messages into a compact unread badge count", () => {
    expect(sessionUnreadCount(makeSession({ agentInboxPendingCount: 3 }))).toBe(3);
    expect(sessionUnreadCount(makeSession({ agentInboxPendingCount: 0 }))).toBe(0);
    expect(sessionUnreadCount(makeSession({ agentInboxPendingCount: -2 }))).toBe(0);
    expect(sessionUnreadBadgeTitle(3, "zh")).toBe("未读信息：3 条");
    expect(sessionUnreadBadgeTitle(1, "en")).toBe("1 unread message");
    expect(sessionUnreadBadgeTitle(2, "en")).toBe("2 unread messages");
  });

  it("normalizes session run state from current phase, status, or child status", () => {
    expect(sessionIsRunningStatus("tooling")).toBe(true);
    expect(sessionIsRunningStatus("idle")).toBe(false);
    expect(sessionRunningBadgeLabel("zh")).toBe("会话进行");
    expect(sessionRunningBadgeTitle("工具调用中", "zh")).toBe("会话进行：工具调用中");
    expect(sessionStatusValue(makeSession({ currentPhase: "idle", status: "running" })).toLowerCase()).toMatch(/running|idle/);
    expect(sessionStatusValue(makeSession({ childStatus: "thinking", currentPhase: "idle", sessionKind: "child", status: "idle" }))).toBe("idle");
    expect(sessionStatusValue(makeSession({ childStatus: "thinking", currentPhase: "", sessionKind: "child", status: "" }))).toBe("thinking");
  });

  it("builds the compact direct session item view model for normal sessions", () => {
    const view = buildDirectSessionIndexViewModel({
      addToReviewSucceededLabel: "已加入评审",
      agent: undefined,
      deleteBusyLabel: "会话运行中",
      itemError: "",
      lang: "zh",
      session: makeSession({
        agentCode: "A030",
        agentDisplayName: "顾明澈",
        taskSummary: "",
        title: "小米2.5pro",
      }),
      sessionBusy: false,
    });

    expect(view.sessionTitle).toBe("小米2.5pro");
    expect(view.sessionSummary).toBe("暂无摘要");
    expect(view.sessionAgentMeta).toBe("");
    expect(view.itemMessage).toBe("");
    expect(view.itemIsNotice).toBe(false);
    expect(view.missingAgentMessage).toBe("");
  });

  it("keeps legacy child records readable with ordinary title and summary priority", () => {
    const view = buildDirectSessionIndexViewModel({
      addToReviewSucceededLabel: "Added",
      agent: undefined,
      deleteBusyLabel: "Busy",
      itemError: "",
      lang: "en",
      session: makeSession({
        resultCard: { title: "Child title", summary: "Report summary" },
        sessionKind: "child",
        taskSummary: "Task summary",
        title: "Inherited title",
      }),
      sessionBusy: false,
    });

    expect(view.sessionTitle).toBe("Inherited title");
    expect(view.sessionSummary).toBe("Task summary");
  });

  it("marks busy delete reasons and review success messages as notices", () => {
    const busy = buildDirectSessionIndexViewModel({
      addToReviewSucceededLabel: "已加入评审",
      agent: undefined,
      deleteBusyLabel: "会话运行中",
      itemError: "",
      lang: "zh",
      session: makeSession({}),
      sessionBusy: true,
    });
    const success = buildDirectSessionIndexViewModel({
      addToReviewSucceededLabel: "已加入评审",
      agent: undefined,
      deleteBusyLabel: "会话运行中",
      itemError: "已加入评审队列",
      lang: "zh",
      session: makeSession({}),
      sessionBusy: false,
    });

    expect(busy.itemMessage).toBe("会话运行中");
    expect(busy.itemIsNotice).toBe(true);
    expect(success.itemMessage).toBe("已加入评审队列");
    expect(success.itemIsNotice).toBe(true);
  });

  it("keeps missing Agent copy near the direct session view model", () => {
    const view = buildDirectSessionIndexViewModel({
      addToReviewSucceededLabel: "Added",
      agent: undefined,
      deleteBusyLabel: "Busy",
      itemError: "",
      lang: "en",
      session: makeSession({ agentMissing: true, agentStatusMessage: "" }),
      sessionBusy: false,
    });

    expect(view.missingAgentMessage).toBe("Missing valid Agent. This session has no runnable Agent content.");
  });
});
