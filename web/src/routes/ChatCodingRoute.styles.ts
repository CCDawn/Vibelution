// ChatCodingRoute styles (Wave 8D dead-key prune after 8C panel extraction).
// Removed 116 unused keys; panel/component maps own former residue.

import { VUI_WORKBENCH_PANE_CLASS } from "../components/vui";
import {
  vuiControlPillClass,
  vuiControlQuietClass,
} from "../design/vuiChromeRecipes";

import {
  vuiOpaqueRowClass,
  vuiRailFillClass,
  vuiStateCoolInfoClass,
  vuiStateSelectedRowClass,
  vuiStateWarmSoftClass,
  vuiChatFillClass,
} from "../design/vuiSurfaceRecipes";

const styles: Record<string, string> = {
  agentAvatarImage:
    `vui-routes-chatcodingroute agentAvatarImage min-w-0 inline-grid h-8 w-8 shrink-0 place-items-center overflow-hidden rounded-full border border-[var(--vui-border-subtle)] bg-[var(--vui-control-muted)] ${vuiStateCoolInfoClass}`,
  agentOptionAvatar:
    `vui-routes-chatcodingroute agentOptionAvatar min-w-0 inline-grid h-8 w-8 shrink-0 place-items-center overflow-hidden rounded-full border border-[var(--vui-border-subtle)] bg-[var(--vui-control-muted)] ${vuiStateCoolInfoClass}`,
  agentRoleTag:
    `vui-routes-chatcodingroute agentRoleTag min-w-0 ${vuiControlPillClass} ${vuiStateCoolInfoClass}`,
  agentRoleTag_chat:
    `vui-routes-chatcodingroute agentRoleTag_chat min-w-0 ${vuiStateCoolInfoClass}`,
  agentRoleTag_general:
    `vui-routes-chatcodingroute agentRoleTag_general min-w-0 ${vuiStateCoolInfoClass}`,
  agentRoleTag_memory:
    `vui-routes-chatcodingroute agentRoleTag_memory min-w-0 ${vuiStateCoolInfoClass}`,
  agentRoleTag_research:
    `vui-routes-chatcodingroute agentRoleTag_research min-w-0 ${vuiStateCoolInfoClass}`,
  agentRoleTag_self:
    `vui-routes-chatcodingroute agentRoleTag_self min-w-0 ${vuiStateCoolInfoClass}`,
  agentRoleTag_supervised:
    `vui-routes-chatcodingroute agentRoleTag_supervised min-w-0 ${vuiStateCoolInfoClass}`,
  agentRoleTag_tool:
    `vui-routes-chatcodingroute agentRoleTag_tool min-w-0 ${vuiStateCoolInfoClass}`,
  blockEyebrow:
    "vui-routes-chatcodingroute blockEyebrow min-w-0 [font-size:var(--vui-font-xs)] font-semibold leading-tight text-[var(--fg-tertiary)]",
  sectionEyebrowRow:
    "vui-routes-chatcodingroute sectionEyebrowRow flex min-w-0 items-center gap-1",
  // Wave 6H dialog policy: viewport clamp only — not workbench pane-heights.,
  centerPane:
    `${VUI_WORKBENCH_PANE_CLASS} vui-routes-chatcodingroute centerPane min-w-0 w-auto grid h-auto min-h-0 grid-rows-[auto_minmax(0,1fr)] mx-[var(--chat-workbench-gap)] mb-1 overflow-hidden ${vuiChatFillClass} max-[700px]:!mx-0.5 max-[700px]:!mb-0.5`,
  // Column placement is separate from the pane. The built stylesheet emits
  // grid-column:3 after grid-column:1, so both utilities on one node keep column 3.
  centerPaneDocked:
    "vui-routes-chatcodingroute centerPaneDocked [grid-column:3] [grid-row:1]",
  centerPaneOverlay:
    "vui-routes-chatcodingroute centerPaneOverlay [grid-column:1] [grid-row:1]",
  centerSurface:
    `vui-routes-chatcodingroute centerSurface grid h-full min-h-0 w-full overflow-hidden ${vuiChatFillClass} [&_.vui-components-conversationview.surface]:rounded-none [&_.vui-components-conversationview.surface]:border-0 [&_.vui-components-conversationview.surface]:shadow-none`,
  // Compact back chip: never compete with session tabs for width.
  chatReturnLink:
    "vui-routes-chatcodingroute chatReturnLink inline-flex h-7 max-w-[7.5rem] shrink-0 items-center gap-1 self-center rounded-[var(--radius-control)] border border-[var(--vui-border-subtle)] bg-[var(--vui-control-muted)] px-2 no-underline [font-size:var(--vui-font-xs)] font-semibold leading-none text-[var(--fg-secondary)] hover:border-[var(--vui-control-hover-border)] hover:bg-[var(--vui-control-hover-bg)] hover:text-[var(--vui-control-hover-fg)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-cool)] [&_span]:min-w-0 [&_span]:truncate",
  chatReturnLinkIcon:
    "vui-routes-chatcodingroute chatReturnLinkIcon shrink-0 text-[var(--fg-tertiary)]",
  // Session + file tabs share one scroll region so the back chip stays pinned left.
  tabStripSessions:
    "vui-routes-chatcodingroute tabStripSessions min-w-0 flex flex-1 items-center gap-1 overflow-x-auto overflow-y-hidden [scrollbar-width:thin]",
  contextCompositionSegmentAgent:
    `vui-routes-chatcodingroute contextCompositionSegmentAgent min-w-0 ${vuiStateCoolInfoClass}`,
  contextCompositionSegmentAttachments:
    `vui-routes-chatcodingroute contextCompositionSegmentAttachments min-w-0 ${vuiStateWarmSoftClass}`,
  contextCompositionSegmentGuidance:
    `vui-routes-chatcodingroute contextCompositionSegmentGuidance min-w-0 ${vuiStateWarmSoftClass}`,
  contextCompositionSegmentHistory:
    `vui-routes-chatcodingroute contextCompositionSegmentHistory min-w-0 ${vuiStateWarmSoftClass}`,
  contextCompositionSegmentOther:
    `vui-routes-chatcodingroute contextCompositionSegmentOther min-w-0 ${vuiStateWarmSoftClass}`,
  contextCompositionSegmentSkill:
    `vui-routes-chatcodingroute contextCompositionSegmentSkill min-w-0 ${vuiStateWarmSoftClass}`,
  contextCompositionSegmentTask:
    `vui-routes-chatcodingroute contextCompositionSegmentTask min-w-0 ${vuiStateWarmSoftClass}`,
  contextCompositionSegmentUser:
    `vui-routes-chatcodingroute contextCompositionSegmentUser min-w-0 ${vuiStateWarmSoftClass}`,
  contextLineCompact: `vui-routes-chatcodingroute contextLineCompact min-w-0 ${vuiOpaqueRowClass} px-1.5 py-1 [font-size:var(--vui-font-xs)] text-[var(--fg-secondary)] leading-snug shadow-none [display:-webkit-box] [-webkit-box-orient:vertical] [-webkit-line-clamp:2] overflow-hidden [overflow-wrap:anywhere]`,
  layout:
    `vui-routes-chatcodingroute layout relative w-full min-w-0 grid !gap-0 !p-0 ${vuiRailFillClass} [--vui-surface-rail:var(--shell-surface)] [--pane-resize-rule-color:var(--fg-primary)] [--chat-workbench-gap:4px] [--chat-pane-gutter:0px] h-[calc(100dvh_-_var(--shell-topbar-height))] max-h-[calc(100dvh_-_var(--shell-topbar-height))] overflow-hidden grid-cols-[var(--chat-left-pane-width,300px)_var(--chat-pane-gutter)_minmax(0,1fr)_var(--chat-pane-gutter)_var(--chat-right-pane-width,240px)]`,
  layoutCompactDesktop:
    "vui-routes-chatcodingroute layoutCompactDesktop w-full grid min-w-0 grid-cols-[minmax(220px,var(--chat-left-pane-width,248px))_var(--chat-pane-gutter)_minmax(0,1fr)] overflow-hidden",
  layoutStatusRailCollapsed:
    "vui-routes-chatcodingroute layoutStatusRailCollapsed w-full grid !grid-cols-[var(--chat-left-pane-width,300px)_var(--chat-pane-gutter)_minmax(0,1fr)]",
  layoutConversationOnly:
    "vui-routes-chatcodingroute layoutConversationOnly w-full grid !grid-cols-[minmax(0,1fr)]",
  layoutOverlay:
    "vui-routes-chatcodingroute layoutOverlay relative w-full grid min-w-0 !grid-cols-[minmax(0,1fr)] overflow-hidden",
  // Rail sections separate by whitespace rhythm (p-2 vertical), not hairline rules;
  // state emphasis moves to the active block accent (currentSessionBlock_active).
  leftBlock:
    "vui-routes-chatcodingroute leftBlock grid min-w-0 shrink-0 gap-1.5 border-0 bg-transparent p-2 shadow-none",
  // Use non-important flex so paneCollapsed `!hidden` always wins when the status rail is closed.
  // Important flex + grid-column:5 previously forced implicit tracks and a blank right strip.,
  leftRail: `vui-routes-chatcodingroute leftRail min-w-0 flex h-full min-h-0 flex-col overflow-auto rounded-none border-0 border-l border-[var(--vui-border-subtle)] ${vuiRailFillClass} p-0 shadow-none [grid-column:5] [grid-row:1]`,
  mentalStateBadge:
    `vui-routes-chatcodingroute mentalStateBadge min-w-0 ${vuiControlPillClass}`,
  oneLineValue: `vui-routes-chatcodingroute oneLineValue min-w-0 ${vuiOpaqueRowClass} px-1.5 py-1 [font-size:var(--vui-font-xs)] leading-tight text-[var(--fg-secondary)] [&_span]:mr-1.5 [&_span]:font-semibold [&_span]:text-[var(--fg-tertiary)]`,
  paneCollapsed:
    "vui-routes-chatcodingroute paneCollapsed min-w-0 !hidden invisible pointer-events-none !overflow-hidden opacity-0",
  overlayBackdrop:
    "vui-routes-chatcodingroute overlayBackdrop fixed inset-0 z-30 border-0 bg-vui-scrim-strong",
  overlayPane:
    `vui-routes-chatcodingroute overlayPane fixed inset-y-[var(--shell-topbar-height)] z-40 w-[min(86vw,320px)] ${vuiRailFillClass} shadow-[var(--vui-elevation-panel)]`,
  // ml-auto only when this block is the last flex child (narrow overlay toggles).
  // Never put ml-auto on the first tabStrip child — it pushes session tabs to the right.
  overlayPaneControls:
    "vui-routes-chatcodingroute overlayPaneControls flex min-w-0 max-w-[calc(100%-6px)] shrink-0 items-center gap-0.5 overflow-x-auto overscroll-x-contain [scrollbar-width:thin] [&>button]:shrink-0 max-[380px]:[&>button]:!px-1",
  overlayPaneLeft:
    "vui-routes-chatcodingroute overlayPaneLeft left-0",
  overlayPaneRight:
    "vui-routes-chatcodingroute overlayPaneRight right-0",
  overlayPaneToggle:
    "vui-routes-chatcodingroute overlayPaneToggle inline-flex !h-7 !min-h-7 items-center !rounded-[6px] !border-0 !bg-transparent !bg-none px-2 !shadow-none [font-size:var(--vui-font-xs)] font-normal text-[var(--fg-secondary)] hover:!bg-[var(--vui-control-muted-hover)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--accent-cool)]",
  toolbarIconButton:
    "vui-routes-chatcodingroute toolbarIconButton !h-7 !min-h-7 !w-7 !min-w-7 !px-0 !rounded-[6px] !border-0 !bg-transparent !bg-none !shadow-none font-normal text-[var(--fg-secondary)] hover:!bg-[var(--vui-control-muted-hover)] hover:text-[var(--fg-primary)] [&[aria-pressed=true]]:!bg-[var(--vui-control-muted-hover)] [&[aria-expanded=true]]:!bg-[var(--vui-control-muted-hover)] max-[700px]:!size-11 max-[700px]:!min-h-11 max-[700px]:!min-w-11 [@media(pointer:coarse)]:!size-11 [@media(pointer:coarse)]:!min-h-11 [@media(pointer:coarse)]:!min-w-11",
  sessionListControlsRow:
    "vui-routes-chatcodingroute sessionListControlsRow flex min-w-0 items-center gap-1 px-2 pb-1",
  sessionListSortSelect: "vui-routes-chatcodingroute sessionListSortSelect min-w-0 flex-1",
  panelNotice:
    "vui-routes-chatcodingroute panelNotice grid min-w-0 rounded-[var(--radius-control)] border border-[color-mix(in_srgb,var(--accent-warm)_22%,var(--vui-border-subtle))] bg-[color-mix(in_srgb,var(--accent-warm)_5%,var(--vui-surface-row))] px-2 py-1.5 [font-size:var(--vui-font-xs)] font-semibold leading-tight text-[var(--fg-secondary)]",
  panelState:
    "vui-routes-chatcodingroute panelState min-h-[72px] place-items-center !content-center !text-center",
  resizeHandleLeft:
    "vui-routes-chatcodingroute resizeHandleLeft h-full w-full min-w-0 max-[860px]:block [--pane-resize-rule-offset:4.5px] [--pane-resize-rule-top:12px] [--pane-resize-rule-bottom:16px] [grid-column:2] [grid-row:1]",
  resizeHandleRight:
    "vui-routes-chatcodingroute resizeHandleRight h-full w-full min-w-0 max-[860px]:block [--pane-resize-rule-offset:-4.5px] [--pane-resize-rule-top:56px] [--pane-resize-rule-bottom:16px] [grid-column:4] [grid-row:1]",
  resourceMetric:
    "vui-routes-chatcodingroute resourceMetric min-w-0",
  resourceSplit:
    "vui-routes-chatcodingroute resourceSplit min-w-0 !grid grid-cols-[repeat(auto-fit,minmax(118px,1fr))] gap-1",
  rightPane: `vui-routes-chatcodingroute rightPane min-w-0 grid h-full min-h-0 gap-[var(--chat-workbench-gap)] overflow-hidden rounded-tl-[var(--vui-workbench-radius)] border-0 border-r border-[var(--vui-border-subtle)] ${vuiRailFillClass} bg-none p-[var(--chat-workbench-gap)] shadow-none [grid-column:1] [grid-row:1]`,
  rightPaneWithTabs:
    "vui-routes-chatcodingroute rightPaneWithTabs grid-rows-[auto_auto_minmax(0,1fr)]",
  rightPaneWithoutTabs:
    "vui-routes-chatcodingroute rightPaneWithoutTabs grid-rows-[auto_minmax(0,1fr)]",
  sectionHeader:
    "vui-routes-chatcodingroute sectionHeader min-w-0 !grid grid-cols-[minmax(0,1fr)_max-content] items-start gap-1.5",
  sectionIdentity:
    "vui-routes-chatcodingroute sectionIdentity grid min-w-0 gap-0.5",
  sectionTitle:
    "vui-routes-chatcodingroute sectionTitle m-0 min-w-0 truncate [font-size:var(--vui-font-sm)] font-medium leading-tight text-[var(--fg-primary)]",
  // Section labels (运行模式 / Token / 陪伴): smaller than surface titles but primary-ink
  // so the rail scans as titled groups after hairline separators were removed.
  railSectionHeading:
    "vui-routes-chatcodingroute railSectionHeading m-0 min-w-0 truncate [font-size:var(--vui-font-xs)] font-[650] leading-tight text-[var(--fg-primary)]",
  conversationIndexToggle:
    "vui-routes-chatcodingroute conversationIndexToggle !size-[var(--vui-control-height-sm)] !min-h-[var(--vui-control-height-sm)] !min-w-[var(--vui-control-height-sm)] !border-0 !bg-transparent text-[var(--fg-secondary)] shadow-none hover:!bg-[var(--vui-control-muted-hover)]",
  sessionBulkBar:
    "vui-routes-chatcodingroute sessionBulkBar mx-2 mb-2 min-w-0",
  tab:
    `vui-routes-chatcodingroute tab min-w-0 ${vuiControlQuietClass}`,
  tabActive:
    `vui-routes-chatcodingroute tabActive min-w-0 ${vuiStateSelectedRowClass}`,
  tabStrip:
    "vui-routes-chatcodingroute tabStrip min-w-0 flex h-[44px] min-h-[44px] items-center gap-1.5 overflow-hidden bg-vui-surface-chat px-2.5 py-0 max-[700px]:px-1.5",
  // Wide docked workbench: one session row across the center column and the right rail.
  // These overrides stay after the locked column classes so the stylesheet order is stable.
  sessionRowHost:
    "vui-routes-chatcodingroute sessionRowHost !grid-rows-[44px_minmax(0,1fr)]",
  sessionRowSpan:
    "vui-routes-chatcodingroute sessionRowSpan relative z-10 ml-[var(--chat-workbench-gap)] min-h-0 min-w-0 overflow-hidden rounded-tl-[var(--vui-workbench-radius)] [grid-column:3_/_6] [grid-row:1]",
  // Only the shared tab row above this pane owns the outer upper-left corner.
  centerPaneBodyRow:
    "vui-routes-chatcodingroute centerPaneBodyRow ![grid-row:2] !grid-rows-[minmax(0,1fr)] [&.vui-workbench-pane[data-vui-region=chat-conversation-center]]:!rounded-tl-none",
  statusRailBodyRow:
    "vui-routes-chatcodingroute statusRailBodyRow ![grid-row:2]",
  indexRailSpanRows:
    "vui-routes-chatcodingroute indexRailSpanRows ![grid-row:1_/_span_2]",
  resizeHandleLeftSpan:
    "vui-routes-chatcodingroute resizeHandleLeftSpan ![grid-row:1_/_span_2]",
  resizeHandleRightBody:
    "vui-routes-chatcodingroute resizeHandleRightBody ![grid-row:2]",

};

export default styles;
