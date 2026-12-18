import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import React from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import styles from "../ChatCodingRoute.styles";
import { ChatSessionWorkbenchShell } from "./ChatSessionWorkbenchShell";

const chatDir = resolve(import.meta.dirname);

describe("ChatSessionWorkbenchShell geometry host", () => {
  it("adapts VSessionWorkbenchPage with Chat dual-pane slots", () => {
    const shell = readFileSync(resolve(chatDir, "ChatSessionWorkbenchShell.tsx"), "utf8");
    const workbench = readFileSync(resolve(chatDir, "ChatCodingRouteWorkbench.tsx"), "utf8");
    const layout = readFileSync(resolve(chatDir, "useChatWorkbenchLayout.ts"), "utf8");
    const recipe = readFileSync(
      resolve(chatDir, "../../components/vui/layout/VSessionWorkbenchPage.tsx"),
      "utf8",
    );

    expect(recipe).toContain("export const VSessionWorkbenchPage");
    expect(recipe).toContain('data-vui-recipe="session-workbench-page"');
    expect(recipe).toContain("session");
    expect(recipe).toContain("indexRail");
    expect(recipe).toContain("statusRail");

    expect(shell).toContain("VSessionWorkbenchPage");
    expect(shell).toContain('domainRecipe="chat-session-workbench"');
    expect(shell).toContain("WORKBENCH_LAYOUT_IDS.chat");
    expect(shell).toContain("session={center}");
    expect(shell).toContain("indexRail={conversationIndex}");
    expect(shell).toContain('data-chat-geometry="dual-pane"');

    expect(workbench).toContain("ChatSessionWorkbenchShell");
    expect(workbench).toContain("useChatWorkbenchLayout");
    expect(workbench).toContain("statusRail={");
    expect(workbench).toContain("center={");
    expect(workbench).toContain("conversationIndex={");
    expect(workbench).toContain("leftResizeHandle={");
    expect(workbench).toContain("rightResizeHandle={");
    expect(workbench).not.toContain('data-vui-recipe="chat-session-workbench"');

    expect(layout).toContain("CHAT_WORKBENCH_LAYOUT_ID");
    expect(layout).toContain("setChatPanelWidths");
    expect(layout).toContain("|| !indexRailEnabled");
    expect(layout).toContain("styles.centerPaneDocked");
    expect(layout).toContain("styles.centerPaneOverlay");

    const styles = readFileSync(resolve(chatDir, "../ChatCodingRoute.styles.ts"), "utf8");
    const centerPaneBlock = styles.slice(styles.indexOf("centerPane:"), styles.indexOf("centerPaneDocked:"));
    expect(centerPaneBlock).not.toContain("[grid-column:3]");
    expect(styles).toContain("centerPaneDocked [grid-column:3] [grid-row:1]");
    expect(styles).toContain("centerPaneOverlay [grid-column:1] [grid-row:1]");
    // The mobile center lives on track one; its single-track declaration must
    // outrank the base desktop template, whose first track collapses to zero.
    expect(styles).toContain("layoutOverlay relative w-full grid min-w-0 !grid-cols-[minmax(0,1fr)]");
    expect(styles).toContain("sessionRowHost !grid-rows-[44px_minmax(0,1fr)]");
    expect(styles).toContain("sessionRowSpan");
    expect(layout).toContain("sessionRowSpansRail");
    expect(workbench).toContain("styles.sessionRowSpan");
    expect(workbench).toContain("hideTabList={sessionRowSpansRail}");
    expect(workbench).toContain("agentSessionTabs={stripSessions}");
  });

  it("renders one visually hidden route h1 before the workbench while keeping the conversation h2", () => {
    const markup = renderToStaticMarkup(
      React.createElement(ChatSessionWorkbenchShell, {
        layoutRef: { current: null },
        className: "chat-layout",
        responsiveMode: "wide",
        statusRailCollapsed: true,
        center: React.createElement("main", null, React.createElement("h2", null, "Session title")),
      }),
    );
    expect(markup.match(/<h1\b/g)).toHaveLength(1);
    expect(markup).toMatch(/<h1 class="sr-only">对话工作台<\/h1>/);
    expect(markup.indexOf("<h1")).toBeLessThan(markup.indexOf("data-vui=\"chat-session-workbench-shell\""));
    expect(markup).toContain("<h2>Session title</h2>");

    const shell = readFileSync(resolve(chatDir, "ChatSessionWorkbenchShell.tsx"), "utf8");
    expect(shell).toContain("heading = \"对话工作台\"");
    expect(shell).toContain("<h1 className=\"sr-only\">");
    const conversation = readFileSync(
      resolve(chatDir, "../../components/conversation/ConversationView.tsx"),
      "utf8",
    );
    expect(conversation).toContain("<h2 className={styles.title}>{title}</h2>");
  });

  it("joins the wide shared tab row and conversation body at the same leading edge", () => {
    expect(styles.centerPane).toContain("mx-[var(--chat-workbench-gap)]");
    expect(styles.sessionRowSpan).toContain("ml-[var(--chat-workbench-gap)]");
    expect(styles.sessionRowSpan).toContain("rounded-tl-[var(--vui-workbench-radius)]");
    expect(styles.tabStrip).not.toContain("rounded-tl");
    expect(styles.centerPaneBodyRow).toContain("[&.vui-workbench-pane[data-vui-region=chat-conversation-center]]:!rounded-tl-none");
  });
});
