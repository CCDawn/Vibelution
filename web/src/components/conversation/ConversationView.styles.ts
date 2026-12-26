// Human-owned Tailwind style map for ConversationView. The file still carries
// broad generated coverage for dynamic `styles[`prefix_${tone}`]` lookups, but
// visible shell styles are being migrated into named, reusable slices.
import {
  vuiControlPillClass,
  vuiControlQuietClass,
} from "../../design/vuiChromeRecipes";

import {
  vuiGlassPanelClass,
  vuiOpaqueRowClass,
  vuiStateCoolInfoClass,
  vuiStateDangerSoftClass,
  vuiStateSelectedRowClass,
  vuiStateSuccessSoftClass,
  vuiStateWarmSoftClass,
  vuiStateWarningSoftClass,
} from "../../design/vuiSurfaceRecipes";

const conversationViewScope = "vui-components-conversationview";

function cv(key: string, ...classNames: string[]) {
  return [conversationViewScope, key, ...classNames].join(" ");
}

const readableMessageText = "min-w-0 text-vui-xs leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]";
const readableMarkdownMeasure = "max-w-full";
const assistantMessageMeasure = "w-full max-w-full";
// Single readable transcript measure: one cap for every transcript body and turn.
const transcriptMeasure = "max-w-[760px]";
const transcriptTurnRail = `w-full ${transcriptMeasure} justify-self-center`;
const assistantTranscriptGrid = `grid min-w-0 ${transcriptTurnRail} grid-cols-[2rem_minmax(0,1fr)] items-start gap-x-3 max-[719px]:gap-x-2`;
// The center column keeps the composer's 760px measure; the two avatar gutters
// sit outside it. Narrow panes reserve smaller gutters inside the scroll area.
const avatarGutterTranscriptGrid = "turnWithAvatarGutters mx-auto grid min-w-0 w-full max-w-[848px] justify-self-center grid-cols-[2rem_minmax(0,1fr)_2rem] items-start gap-x-3 [&_.turnAvatar]:row-start-1 [&_.turnAvatar]:mt-0 [&_.turnContent]:col-start-2 [&_.turnContent]:row-start-1 [&_.turnContent]:max-w-full max-[719px]:grid-cols-[1.75rem_minmax(0,1fr)_1.75rem] max-[719px]:gap-x-2 max-[719px]:[&_.turnAvatar]:size-7";
const answerOnlyProcessShell = cv(
  "answerOnlyProcessGroup",
  "min-w-0 grid",
  assistantMessageMeasure,
  "gap-1 bg-transparent p-0 text-[var(--fg-secondary)] shadow-none",
);
const userMessageBubble = cv(
  "userMessageBody",
  readableMessageText,
  "w-fit max-w-full justify-self-end rounded-[12px] border border-[var(--border-hairline)] bg-[color-mix(in_srgb,var(--vui-surface-rail)_48%,var(--vui-surface-chat))] px-4 py-3 text-left text-[var(--fg-primary)] shadow-[var(--vui-sheen)]",
);
const conversationComposerShell = cv(
  "composer",
  "grid flex-none grid-cols-[minmax(0,1fr)_auto] items-center gap-2 border-t border-[color-mix(in_srgb,var(--border-soft)_82%,transparent)] !bg-[var(--vui-surface-panel)] px-3 py-2 shadow-none",
);
const conversationComposerCodexShell = cv(
  "composerCodex",
  "mx-auto mb-[18px] grid w-full max-w-[760px] min-w-0 flex-none overflow-hidden rounded-[16px] border border-[color-mix(in_srgb,var(--fg-primary)_13%,transparent)] bg-[var(--vui-surface-panel)] shadow-none focus-within:border-[color-mix(in_srgb,var(--accent-cool)_65%,var(--vui-border-strong))] focus-within:ring-1 focus-within:ring-[color-mix(in_srgb,var(--accent-cool)_14%,transparent)]",
  "[[data-theme=dark]_&]:bg-[var(--vui-surface-raised)] [[data-theme=dark]_&]:border-[color-mix(in_srgb,var(--fg-primary)_16%,transparent)] [[data-theme=dark]_&]:shadow-none",
  "[[data-theme=dark]_&]:focus-within:border-[color-mix(in_srgb,var(--accent-cool)_65%,var(--vui-border-strong))]",
  "max-[719px]:mb-[10px] max-[719px]:rounded-[14px]",
);
const composerNativeFieldTargets =
  "[&_input]:min-h-[var(--vui-control-height-sm)] [&_select]:min-h-[var(--vui-control-height-sm)] [&_textarea]:min-h-[72px] [&_textarea]:max-h-[220px] [&_textarea]:resize-none [&_input]:w-full [&_select]:w-full [&_textarea]:w-full [@media(max-height:520px)]:[&_textarea]:min-h-[44px]";
const composerFieldBase = `min-w-0 grid gap-1 [font-size:var(--vui-type-caption-size)] text-[var(--fg-secondary)] ${composerNativeFieldTargets}`;
const composerFieldShell = cv("composerField", composerFieldBase);
const composerFieldCodexShell = cv(
  "composerFieldCodex",
  composerFieldBase,
  "!flex !flex-col min-h-[96px] min-w-0 !gap-1.5 px-3.5 py-2.5 [&_textarea]:!min-h-[40px] max-[719px]:min-h-[96px] max-[719px]:px-3 max-[719px]:py-2.5 [@media(max-height:520px)]:min-h-[84px] [@media(max-height:520px)]:[&_textarea]:!min-h-[44px] [@media(max-height:520px)]:py-2",
);
const composerToolbarShell = cv("composerToolbar", "flex min-w-0 items-center gap-1 pt-0.5");
const composerToolbarCodexShell = cv(
  "composerToolbarCodex",
  "flex min-h-8 min-w-0 items-center justify-between gap-2 border-t border-transparent pt-1.5",
);
const composerFieldDragActiveShell = cv(
  "composerFieldDragActive",
  `${vuiStateSelectedRowClass}`,
);
const compactControlButton =
  `min-w-0 ${vuiControlQuietClass}`;
const compactIconButtonSize =
  "h-[var(--vui-control-height-sm)] min-h-[var(--vui-control-height-sm)] w-[var(--vui-control-height-sm)] min-w-[var(--vui-control-height-sm)] shrink-0";
const composerQuietActionState =
  "border-[color-mix(in_srgb,var(--border-soft)_70%,transparent)] bg-[color-mix(in_srgb,var(--vui-control-muted)_62%,transparent)] text-[var(--fg-tertiary)] shadow-none transition-colors duration-150 hover:border-[color-mix(in_srgb,var(--border-strong)_72%,transparent)] hover:bg-[color-mix(in_srgb,var(--vui-surface-workspace)_14%,var(--vui-control-muted-hover))] hover:text-[var(--fg-primary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-line),transparent)] focus-visible:ring-offset-1 focus-visible:ring-offset-[var(--vui-surface-panel)] active:border-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-tint),var(--vui-border-subtle))] active:bg-[color-mix(in_srgb,var(--vui-surface-workspace)_18%,var(--vui-control-muted-hover))] disabled:cursor-default disabled:opacity-45 disabled:hover:border-[color-mix(in_srgb,var(--border-soft)_70%,transparent)] disabled:hover:bg-[color-mix(in_srgb,var(--vui-control-muted)_62%,transparent)] disabled:hover:text-[var(--fg-tertiary)]";
const composerIconOnlySlot =
  "overflow-visible !px-0 !py-0 [&_[data-slot=vui-button-content]]:!inline-grid [&_[data-slot=vui-button-content]]:!size-full [&_[data-slot=vui-button-content]]:!max-w-none [&_[data-slot=vui-button-content]]:place-items-center [&_[data-slot=vui-button-icon]]:!inline-grid [&_[data-slot=vui-button-icon]]:!size-full [&_[data-slot=vui-button-icon]]:place-items-center [&_[data-slot=vui-button-icon]_svg]:shrink-0";
const composerRoundActionButton = cv(
  "composerRoundButton",
  "min-w-0 inline-grid",
  compactIconButtonSize,
  "place-items-center !rounded-full border p-0",
  composerIconOnlySlot,
  composerQuietActionState,
);
const composerPrimaryActionButton = cv(
  "composerRoundButtonPrimary",
  compactIconButtonSize,
  "p-0",
  composerIconOnlySlot,
  "!border-[var(--fg-primary)] !bg-[var(--fg-primary)] !text-[var(--vui-surface-workspace)] shadow-none hover:!bg-[color-mix(in_srgb,var(--fg-primary)_85%,var(--vui-surface-workspace))] disabled:!border-transparent disabled:!bg-[var(--vui-control-muted)] disabled:!text-[var(--fg-tertiary)]",
);
const composerSendActionButton = cv(
  "sendButton",
  compactIconButtonSize,
  "inline-grid place-items-center !rounded-full border p-0",
  composerIconOnlySlot,
  "!border-[var(--fg-primary)] !bg-[var(--fg-primary)] !text-[var(--vui-surface-workspace)] shadow-none transition-colors duration-150 hover:translate-y-0 hover:!border-[color-mix(in_srgb,var(--fg-primary)_82%,var(--accent-cool))] hover:!bg-[color-mix(in_srgb,var(--fg-primary)_82%,var(--accent-cool))] hover:!text-[var(--vui-surface-workspace)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[color-mix(in_srgb,var(--accent-cool)_38%,transparent)] focus-visible:ring-offset-1 focus-visible:ring-offset-[var(--vui-surface-panel)] active:!bg-[color-mix(in_srgb,var(--fg-primary)_72%,var(--accent-cool))] disabled:!border-[color-mix(in_srgb,var(--border-soft)_70%,transparent)] disabled:!bg-[color-mix(in_srgb,var(--vui-control-muted)_62%,transparent)] disabled:!text-[var(--fg-tertiary)] disabled:hover:!border-[color-mix(in_srgb,var(--border-soft)_70%,transparent)] disabled:hover:!bg-[color-mix(in_srgb,var(--vui-control-muted)_62%,transparent)] disabled:hover:!text-[var(--fg-tertiary)]",
);
// Do not inherit composerFieldBase: its `grid` utility can outrank `hidden` in
// production chunk order and expose the browser's native file input.
const composerHiddenAttachmentField = cv("hiddenAttachmentInput", "hidden");
// A composer embeds its textarea in one shared field surface. Keep the inner
// textarea transparent and flat across interaction states.
const composerFlatTextarea =
  "![background:transparent] !shadow-none hover:![background:transparent] hover:!shadow-none focus-visible:![background:transparent] focus-visible:!shadow-none";
const composerGenericInputField = cv("input", composerFieldBase, composerFlatTextarea);

const styles: Record<string, string> = {
  agentInboxMessageBody:
    `vui-components-conversationview agentInboxMessageBody min-w-0 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)] ${vuiStateCoolInfoClass}`,
  agentInboxPreview: `vui-components-conversationview agentInboxPreview min-w-0 ${vuiGlassPanelClass} p-2 ${vuiStateCoolInfoClass}`,
  agentInboxSection:
    `vui-components-conversationview agentInboxSection min-w-0 ${vuiStateCoolInfoClass}`,
  agentInboxToggle:
    `vui-components-conversationview agentInboxToggle min-w-0 ${vuiStateCoolInfoClass}`,
  agentInboxTurn:
    `vui-components-conversationview agentInboxTurn grid min-w-0 ${transcriptTurnRail} grid-cols-[34px_minmax(0,1fr)] gap-x-3 [&_.turnContent]:w-full [&_.turnContent]:p-0 [&_.turnContent]:border-l-0`,
  answerOnlyProcessDetails:
    "vui-components-conversationview answerOnlyProcessDetails min-w-0",
  answerOnlyProcessGroup: answerOnlyProcessShell,
  answerOnlyProcessGroup_active:
    `vui-components-conversationview answerOnlyProcessGroup_active min-w-0 ${vuiStateSelectedRowClass}`,
  answerOnlyProcessGroup_answer:
    "vui-components-conversationview answerOnlyProcessGroup_answer min-w-0",
  answerOnlyProcessGroup_blocked:
    `vui-components-conversationview answerOnlyProcessGroup_blocked min-w-0 ${vuiStateWarningSoftClass}`,
  answerOnlyProcessGroup_code:
    "vui-components-conversationview answerOnlyProcessGroup_code min-w-0 font-mono text-vui-xs",
  answerOnlyProcessGroup_commit:
    "vui-components-conversationview answerOnlyProcessGroup_commit min-w-0",
  answerOnlyProcessGroup_danger:
    `vui-components-conversationview answerOnlyProcessGroup_danger min-w-0 ${vuiStateDangerSoftClass}`,
  answerOnlyProcessGroup_done:
    "vui-components-conversationview answerOnlyProcessGroup_done min-w-0",
  answerOnlyProcessGroup_error:
    `vui-components-conversationview answerOnlyProcessGroup_error min-w-0 ${vuiStateDangerSoftClass}`,
  answerOnlyProcessGroup_failed:
    `vui-components-conversationview answerOnlyProcessGroup_failed min-w-0 ${vuiStateDangerSoftClass}`,
  answerOnlyProcessGroup_files:
    "vui-components-conversationview answerOnlyProcessGroup_files min-w-0",
  answerOnlyProcessGroup_idle:
    "vui-components-conversationview answerOnlyProcessGroup_idle min-w-0 border-[var(--vui-border-subtle)] bg-[var(--vui-surface-row)] text-[var(--fg-tertiary)]",
  answerOnlyProcessGroup_info:
    `vui-components-conversationview answerOnlyProcessGroup_info min-w-0 ${vuiStateCoolInfoClass}`,
  answerOnlyProcessGroup_intent:
    "vui-components-conversationview answerOnlyProcessGroup_intent min-w-0",
  answerOnlyProcessGroup_logs:
    "vui-components-conversationview answerOnlyProcessGroup_logs min-w-0",
  answerOnlyProcessGroup_mental:
    "vui-components-conversationview answerOnlyProcessGroup_mental min-w-0",
  answerOnlyProcessGroup_meta:
    "vui-components-conversationview answerOnlyProcessGroup_meta min-w-0 flex flex-wrap items-center gap-1.5",
  answerOnlyProcessGroup_missing:
    "vui-components-conversationview answerOnlyProcessGroup_missing min-w-0",
  answerOnlyProcessGroup_muted:
    "vui-components-conversationview answerOnlyProcessGroup_muted min-w-0 text-vui-xs leading-tight text-[var(--fg-tertiary)]",
  answerOnlyProcessGroup_neutral:
    "vui-components-conversationview answerOnlyProcessGroup_neutral min-w-0",
  answerOnlyProcessGroup_ok:
    "vui-components-conversationview answerOnlyProcessGroup_ok min-w-0 bg-transparent text-[var(--fg-secondary)]",
  answerOnlyProcessGroup_pending:
    "vui-components-conversationview answerOnlyProcessGroup_pending min-w-0",
  answerOnlyProcessGroup_ready:
    "vui-components-conversationview answerOnlyProcessGroup_ready min-w-0 bg-transparent text-[var(--fg-secondary)]",
  answerOnlyProcessGroup_running:
    "vui-components-conversationview answerOnlyProcessGroup_running min-w-0 border-0 bg-transparent text-[var(--fg-secondary)] shadow-none",
  answerOnlyProcessGroup_status:
    "vui-components-conversationview answerOnlyProcessGroup_status min-w-0",
  answerOnlyProcessGroup_success:
    "vui-components-conversationview answerOnlyProcessGroup_success min-w-0 bg-transparent text-[var(--fg-secondary)]",
  answerOnlyProcessGroup_thought:
    "vui-components-conversationview answerOnlyProcessGroup_thought min-w-0",
  answerOnlyProcessGroup_tool:
    "vui-components-conversationview answerOnlyProcessGroup_tool min-w-0 bg-transparent text-[var(--fg-secondary)]",
  answerOnlyProcessGroup_verification:
    "vui-components-conversationview answerOnlyProcessGroup_verification min-w-0",
  answerOnlyProcessGroup_wake:
    "vui-components-conversationview answerOnlyProcessGroup_wake min-w-0",
  answerOnlyProcessGroup_warn:
    "vui-components-conversationview answerOnlyProcessGroup_warn min-w-0",
  answerOnlyProcessGroup_warning:
    `vui-components-conversationview answerOnlyProcessGroup_warning min-w-0 ${vuiStateWarningSoftClass}`,
  answerOnlyProcessIcon:
    "vui-components-conversationview answerOnlyProcessIcon min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  answerOnlyProcessMeta:
    "vui-components-conversationview answerOnlyProcessMeta min-w-0 truncate whitespace-nowrap text-vui-xs font-medium leading-tight text-[var(--fg-tertiary)]",
  answerOnlyProcessPreview:
    "vui-components-conversationview answerOnlyProcessPreview min-w-0 truncate whitespace-nowrap border-0 bg-transparent p-0 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)] shadow-none",
  answerOnlyProcessStatic:
    "vui-components-conversationview answerOnlyProcessStatic min-w-0 !inline-grid w-fit max-w-full grid-cols-[14px_auto_auto] items-center gap-1.5",
  answerOnlyProcessTitle:
    "vui-components-conversationview answerOnlyProcessTitle min-w-0 truncate whitespace-nowrap text-vui-sm font-semibold leading-tight text-[var(--fg-primary)]",
  answerOnlyProcessToggle:
    "vui-components-conversationview answerOnlyProcessToggle min-w-0 grid border-0 bg-transparent p-0 text-[var(--fg-secondary)] hover:border-transparent hover:bg-transparent [&_[data-slot=vui-button-content]]:contents [&_[data-slot=vui-button-label]]:inline-grid [&_[data-slot=vui-button-label]]:max-w-full [&_[data-slot=vui-button-label]]:grid-cols-[14px_auto_auto_minmax(0,1fr)_14px] [&_[data-slot=vui-button-label]]:items-center [&_[data-slot=vui-button-label]]:gap-1.5",
  assistantCard:
    "vui-components-conversationview assistantCard min-w-0 border-0 bg-transparent p-0 shadow-none",
  assistantTurn:
    `vui-components-conversationview assistantTurn ${assistantTranscriptGrid} [&_.turnAvatar]:col-start-1 [&_.turnAvatar]:row-start-1 [&_.turnContent]:col-start-2 [&_.turnContent]:row-start-1 [&_.turnContent]:w-full [&_.turnContent]:p-0 [&_.turnContent]:border-l-0`,
  assistantTurnContinuation:
    "vui-components-conversationview assistantTurnContinuation min-w-0 [&_.turnContent]:w-full [&_.turnContent]:gap-1",
  assistantTurnWithAvatarGutters:
    `vui-components-conversationview assistantTurn ${avatarGutterTranscriptGrid} [&_.turnAvatar]:col-start-1 [&_.turnContent]:w-full [&_.turnFooter]:justify-start`,
  userTurnWithAvatarGutters:
    `vui-components-conversationview userTurn ${avatarGutterTranscriptGrid} [&_.turnAvatar]:col-start-3 [&_.turnContent]:w-fit [&_.turnContent]:justify-self-end [&_.turnFooter]:justify-end`,
  companionTypingTurn:
    `vui-components-conversationview companionTypingTurn ${assistantTranscriptGrid}`,
  companionTypingAvatar:
    "vui-components-conversationview companionTypingAvatar col-start-1 row-start-1 mt-0.5 grid size-8 shrink-0 place-items-center overflow-hidden rounded-full bg-[var(--vui-control-muted)] text-[var(--fg-primary)] font-semibold ring-1 ring-inset ring-[var(--vui-border-strong)]",
  companionTypingContent:
    "vui-components-conversationview companionTypingContent col-start-2 row-start-1 min-w-0 justify-self-start",
  attachButton:
    cv("attachButton", "min-w-0 inline-grid", compactIconButtonSize, "place-items-center !rounded-full !border-transparent !bg-transparent p-0 text-vui-xs font-semibold leading-tight", composerIconOnlySlot, composerQuietActionState, "hover:!bg-[var(--vui-control-muted)] active:!bg-[color-mix(in_srgb,var(--vui-control-muted-hover)_var(--vui-alpha-veil),transparent)] disabled:hover:!bg-transparent"),
  auxiliaryBlock:
    "vui-components-conversationview auxiliaryBlock min-w-0",
  auxiliaryBlock_active:
    `vui-components-conversationview auxiliaryBlock_active min-w-0 ${vuiStateSelectedRowClass}`,
  auxiliaryBlock_answer:
    "vui-components-conversationview auxiliaryBlock_answer min-w-0",
  auxiliaryBlock_blocked:
    `vui-components-conversationview auxiliaryBlock_blocked min-w-0 ${vuiStateWarningSoftClass}`,
  auxiliaryBlock_code:
    "vui-components-conversationview auxiliaryBlock_code min-w-0 font-mono text-vui-xs",
  auxiliaryBlock_commit:
    "vui-components-conversationview auxiliaryBlock_commit min-w-0",
  auxiliaryBlock_danger:
    `vui-components-conversationview auxiliaryBlock_danger min-w-0 ${vuiStateDangerSoftClass}`,
  auxiliaryBlock_done:
    "vui-components-conversationview auxiliaryBlock_done min-w-0",
  auxiliaryBlock_error:
    `vui-components-conversationview auxiliaryBlock_error min-w-0 ${vuiStateDangerSoftClass}`,
  auxiliaryBlock_failed:
    `vui-components-conversationview auxiliaryBlock_failed min-w-0 ${vuiStateDangerSoftClass}`,
  auxiliaryBlock_files:
    "vui-components-conversationview auxiliaryBlock_files min-w-0",
  auxiliaryBlock_idle:
    "vui-components-conversationview auxiliaryBlock_idle min-w-0 border-[var(--vui-border-subtle)] bg-[var(--vui-surface-row)] text-[var(--fg-tertiary)]",
  auxiliaryBlock_info:
    `vui-components-conversationview auxiliaryBlock_info min-w-0 ${vuiStateCoolInfoClass}`,
  auxiliaryBlock_intent:
    "vui-components-conversationview auxiliaryBlock_intent min-w-0",
  auxiliaryBlock_logs:
    "vui-components-conversationview auxiliaryBlock_logs min-w-0",
  auxiliaryBlock_mental:
    "vui-components-conversationview auxiliaryBlock_mental min-w-0",
  auxiliaryBlock_meta:
    "vui-components-conversationview auxiliaryBlock_meta min-w-0 flex flex-wrap items-center gap-1.5",
  auxiliaryBlock_missing:
    "vui-components-conversationview auxiliaryBlock_missing min-w-0",
  auxiliaryBlock_muted:
    "vui-components-conversationview auxiliaryBlock_muted min-w-0 text-vui-xs leading-tight text-[var(--fg-tertiary)]",
  auxiliaryBlock_neutral:
    "vui-components-conversationview auxiliaryBlock_neutral min-w-0",
  auxiliaryBlock_ok:
    `vui-components-conversationview auxiliaryBlock_ok min-w-0 ${vuiStateSuccessSoftClass}`,
  auxiliaryBlock_pending:
    "vui-components-conversationview auxiliaryBlock_pending min-w-0",
  auxiliaryBlock_ready:
    `vui-components-conversationview auxiliaryBlock_ready min-w-0 ${vuiStateSuccessSoftClass}`,
  auxiliaryBlock_running:
    `vui-components-conversationview auxiliaryBlock_running min-w-0 ${vuiStateSuccessSoftClass}`,
  auxiliaryBlock_status:
    "vui-components-conversationview auxiliaryBlock_status min-w-0",
  auxiliaryBlock_success:
    `vui-components-conversationview auxiliaryBlock_success min-w-0 ${vuiStateSuccessSoftClass}`,
  auxiliaryBlock_thought:
    "vui-components-conversationview auxiliaryBlock_thought min-w-0",
  auxiliaryBlock_tool:
    `vui-components-conversationview auxiliaryBlock_tool min-w-0 ${vuiStateWarmSoftClass}`,
  auxiliaryBlock_verification:
    "vui-components-conversationview auxiliaryBlock_verification min-w-0",
  auxiliaryBlock_wake:
    "vui-components-conversationview auxiliaryBlock_wake min-w-0",
  auxiliaryBlock_warn:
    "vui-components-conversationview auxiliaryBlock_warn min-w-0",
  auxiliaryBlock_warning:
    `vui-components-conversationview auxiliaryBlock_warning min-w-0 ${vuiStateWarningSoftClass}`,
  auxiliaryPanel: `vui-components-conversationview auxiliaryPanel min-w-0 ${vuiGlassPanelClass} p-2`,
  auxiliaryPanel_mental: `vui-components-conversationview auxiliaryPanel_mental min-w-0 ${vuiGlassPanelClass} p-2`,
  auxiliaryPanel_thought: `vui-components-conversationview auxiliaryPanel_thought min-w-0 ${vuiGlassPanelClass} p-2`,
backToBottomButton:
    "vui-components-conversationview backToBottomButton absolute bottom-3 right-3 z-20 size-8 min-w-0 shrink-0 !inline-flex !w-8 !min-w-8 items-center justify-center rounded-full border border-[color-mix(in_srgb,var(--vui-border-subtle)_70%,transparent)] bg-[color-mix(in_srgb,var(--vui-surface-panel)_72%,transparent)] p-0 text-[var(--fg-secondary)] shadow-[var(--vui-shadow-soft)] backdrop-blur-[10px] transition-[color,background-color,border-color,box-shadow,opacity] duration-150 hover:border-[var(--vui-control-hover-border)] hover:bg-[color-mix(in_srgb,var(--vui-surface-panel)_92%,transparent)] hover:text-[var(--fg-primary)] focus-visible:ring-2 focus-visible:ring-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-line),transparent)] disabled:cursor-default disabled:opacity-55 [&_[data-slot=vui-button-content]]:!inline-flex [&_[data-slot=vui-button-content]]:items-center [&_[data-slot=vui-button-content]]:justify-center",  cliAgentLifecycleIcon:
    `vui-components-conversationview cliAgentLifecycleIcon min-w-0 shrink-0 text-[var(--fg-tertiary)] ${vuiStateCoolInfoClass}`,
  cliAgentLifecycleMeta:
    `vui-components-conversationview cliAgentLifecycleMeta min-w-0 flex flex-wrap items-center gap-1.5 ${vuiStateCoolInfoClass} [&_time]:flex-none`,
  cliAgentLifecycleText:
    `vui-components-conversationview cliAgentLifecycleText min-w-0 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)] ${vuiStateCoolInfoClass}`,
  cliAgentLifecycleTime:
    `vui-components-conversationview cliAgentLifecycleTime ml-auto min-w-0 shrink-0 text-vui-xs leading-tight text-[var(--fg-tertiary)] ${vuiStateCoolInfoClass}`,
  cliAgentLifecycleTurn: `vui-components-conversationview cliAgentLifecycleTurn mx-auto flex w-full ${transcriptMeasure} min-w-0 items-center gap-2 ${vuiOpaqueRowClass} p-2 ${vuiStateCoolInfoClass} !bg-[var(--vui-surface-panel)]`,
  // Turn-envelope dividers (ZCode alignment): hairlines flanking a small icon
  // and a short label. Compression checkpoints, model switches and the fork
  // provenance marker all share the row; only the tone differs.
  turnDividerRow:
    `vui-components-conversationview turnDividerRow mx-auto flex w-full ${transcriptMeasure} min-w-0 items-center gap-2 py-0.5 text-vui-xs leading-tight text-[var(--fg-tertiary)]`,
  turnDividerRule:
    "vui-components-conversationview turnDividerRule h-px min-w-0 flex-1 bg-[color-mix(in_srgb,var(--vui-border-subtle)_78%,transparent)]",
  turnDividerIcon:
    "vui-components-conversationview turnDividerIcon inline-grid shrink-0 place-items-center text-[var(--fg-tertiary)]",
  turnDividerLabel:
    "vui-components-conversationview turnDividerLabel min-w-0 max-w-full truncate text-vui-xs leading-tight text-[var(--fg-tertiary)]",
  turnDividerToneApplied: "vui-components-conversationview turnDividerToneApplied",
  turnDividerToneQuiet:
    "vui-components-conversationview turnDividerToneQuiet opacity-60",
  turnDividerToneWarning: `vui-components-conversationview turnDividerToneWarning ${vuiStateWarningSoftClass} text-[var(--state-warning)] [&_.turnDividerRule]:bg-[color-mix(in_srgb,var(--state-warning)_32%,transparent)] [&_.turnDividerIcon]:text-[var(--state-warning)] [&_.turnDividerLabel]:text-[var(--state-warning)]`,
  // Context-compression checkpoints: a quiet inline chip instead of a
  // full-width hairline; failure keeps the warning tone.
  compressionChipRow:
    `vui-components-conversationview compressionChipRow mx-auto flex w-full ${transcriptMeasure} min-w-0 items-center py-0.5 text-vui-xs leading-tight text-[var(--fg-tertiary)]`,
  compressionChip:
    "vui-components-conversationview compressionChip inline-flex min-w-0 max-w-full items-center gap-1 rounded-full border border-[var(--vui-border-subtle)] bg-[var(--vui-control-muted)] px-2 py-0.5 text-[var(--fg-tertiary)]",
  compressionChipIcon:
    "vui-components-conversationview compressionChipIcon inline-grid shrink-0 place-items-center text-[var(--fg-tertiary)]",
  compressionChipLabel:
    "vui-components-conversationview compressionChipLabel min-w-0 max-w-full truncate text-vui-xs leading-tight text-[var(--fg-tertiary)]",
  compressionChipToneApplied: "vui-components-conversationview compressionChipToneApplied opacity-80",
  compressionChipToneWarning:
    `vui-components-conversationview compressionChipToneWarning ${vuiStateWarningSoftClass} [&_.compressionChip]:border-[color-mix(in_srgb,var(--state-warning)_42%,transparent)] [&_.compressionChipIcon]:text-[var(--state-warning)] [&_.compressionChipLabel]:text-[var(--state-warning)]`,
  // ZCode thought-duration suffix: live counter and frozen settle label share
  // one quiet tabular slot after the thought title.
  thoughtDuration:
    "vui-components-conversationview thoughtDuration inline-flex min-w-0 shrink-0 items-center gap-1 text-vui-xs font-normal leading-tight tabular-nums text-[var(--fg-tertiary)]",
  composer: conversationComposerShell,
  // Pending image cards: a previewable thumbnail, filename/size copy, and a
  // quiet remove affordance — a pill with a 20px thumb read as a broken icon.
  // The thumbnail stays the primary click target: it opens the shared image
  // preview dialog, so it keeps a real tap area (56px) and a hover/focus hint.
  composerAttachmentChip:
    "vui-components-conversationview composerAttachmentChip group inline-flex min-w-0 w-fit max-w-full items-center gap-2.5 overflow-hidden rounded-xl border border-[color-mix(in_srgb,var(--vui-border-subtle)_88%,transparent)] bg-[color-mix(in_srgb,var(--vui-control-muted)_62%,transparent)] p-1.5 pr-2 transition-colors duration-150 hover:border-[color-mix(in_srgb,var(--border-strong)_72%,transparent)] hover:bg-[var(--vui-control-muted-hover)] focus-within:border-[var(--accent-cool)]",
  // Failed upload keeps the chip in place but repaints it on the danger scale:
  // red ring + faint error wash, with the retry icon button carrying the fix.
  composerAttachmentChipFailed:
    "vui-components-conversationview composerAttachmentChipFailed !border-[color-mix(in_srgb,var(--state-error)_45%,transparent)] !bg-[color-mix(in_srgb,var(--state-error)_var(--vui-alpha-wash-faint),transparent)] hover:!border-[color-mix(in_srgb,var(--state-error)_62%,transparent)] hover:!bg-[color-mix(in_srgb,var(--state-error)_var(--vui-alpha-wash-strong),transparent)] focus-within:!border-[var(--state-error)]",
  composerAttachmentCopy:
    "vui-components-conversationview composerAttachmentCopy grid min-w-0 gap-1 pr-1",
  composerAttachmentMeta:
    "vui-components-conversationview composerAttachmentMeta min-w-0 text-vui-2xs leading-none tabular-nums text-[var(--fg-tertiary)]",
  composerAttachmentName:
    "vui-components-conversationview composerAttachmentName min-w-0 max-w-[16rem] truncate text-vui-sm font-semibold leading-tight text-[var(--fg-secondary)] group-hover:text-[var(--fg-primary)]",
  composerAttachmentPreview:
    "vui-components-conversationview composerAttachmentPreview shrink-0 cursor-zoom-in !h-14 !min-h-14 !w-14 !min-w-14 !overflow-hidden !rounded-vui-soft !bg-[color-mix(in_srgb,var(--vui-surface-row)_72%,var(--vui-control-muted))] !p-0 shadow-none hover:!bg-[var(--vui-control-muted-hover)] hover:!shadow-none focus-visible:!ring-offset-0 [&_[data-slot=vui-button-content]]:!size-full [&_[data-slot=vui-button-content]]:!max-w-none [&_[data-slot=vui-button-label]]:!block [&_[data-slot=vui-button-label]]:!size-full",
  composerAttachmentRemoveButton:
    "vui-components-conversationview composerAttachmentRemoveButton !h-6 !min-h-6 !w-6 !min-w-6 shrink-0 !rounded-full !p-0 text-[var(--fg-tertiary)] hover:!bg-[color-mix(in_srgb,var(--state-error)_var(--vui-alpha-wash-strong),var(--vui-control-muted-hover))] hover:!text-[var(--state-error)]",
  // Per-chip retry: same compact icon-button footprint as remove, but on the
  // danger scale so the fix reads as part of the failed state.
  composerAttachmentRetryButton:
    "vui-components-conversationview composerAttachmentRetryButton !h-6 !min-h-6 !w-6 !min-w-6 shrink-0 !rounded-full !p-0 text-[var(--state-error)] hover:!bg-[color-mix(in_srgb,var(--state-error)_var(--vui-alpha-wash-strong),transparent)] focus-visible:ring-2 focus-visible:ring-[color-mix(in_srgb,var(--state-error)_var(--vui-alpha-line),transparent)] disabled:cursor-default disabled:opacity-55",
  composerAttachmentStatusFailed:
    "vui-components-conversationview composerAttachmentStatusFailed min-w-0 text-vui-2xs leading-none text-[var(--state-error)]",
  composerAttachmentStatusUploading:
    "vui-components-conversationview composerAttachmentStatusUploading inline-flex min-w-0 items-center gap-1 text-vui-2xs leading-none text-[var(--fg-tertiary)]",
  composerAttachmentUploadingIcon:
    "vui-components-conversationview composerAttachmentUploadingIcon shrink-0 animate-spin",
  composerAttachmentThumbFrame:
    "vui-components-conversationview composerAttachmentThumbFrame relative block size-full overflow-hidden rounded-vui-soft",
  composerAttachmentThumb:
    "vui-components-conversationview composerAttachmentThumb block size-full shrink-0 object-cover transition-transform duration-150 ease-out group-hover:scale-[1.05]",
  composerAttachmentThumbHint:
    "vui-components-conversationview composerAttachmentThumbHint pointer-events-none absolute inset-0 grid place-items-center bg-[color-mix(in_srgb,var(--vui-surface-panel)_58%,transparent)] text-[var(--fg-primary)] text-vui-2xs font-semibold opacity-0 transition-opacity duration-150 group-hover:opacity-100 group-focus-within:opacity-100",
  composerAttachmentFileBadge:
    "vui-components-conversationview composerAttachmentFileBadge inline-grid size-14 shrink-0 place-items-center rounded-vui-soft bg-[color-mix(in_srgb,var(--vui-surface-row)_72%,var(--vui-control-muted))] text-[var(--fg-tertiary)]",
  composerAttachmentTray:
    "vui-components-conversationview composerAttachmentTray min-w-0 max-w-full overflow-hidden flex flex-wrap items-center gap-2",
  // Busy composer keeps the queue/steer action and the stop button on one row
  // (Codex keeps steer/stop in a single compact cluster; stacking them made the
  // toolbar end look cluttered next to the model picker and context ring).
  composerActionStack:
    "vui-components-conversationview composerActionStack flex min-w-0 w-fit items-center justify-end gap-1",
  composerStopPendingFeedback:
    "vui-components-conversationview composerStopPendingFeedback min-w-0 max-w-[12rem] truncate text-vui-xs leading-tight text-[var(--fg-secondary)]",
  composerError:
    `vui-components-conversationview composerError min-w-0 ${vuiStateDangerSoftClass}`,
  // Retry-all action inside the error row: a quiet ghost button that inherits
  // the danger row so the fix sits next to the failure it repairs.
  composerErrorRetryButton:
    "vui-components-conversationview composerErrorRetryButton !h-6 !min-h-6 shrink-0 gap-1 !rounded-full !px-2 text-vui-2xs font-semibold !text-[var(--state-error)] hover:!bg-[color-mix(in_srgb,var(--state-error)_var(--vui-alpha-wash-strong),transparent)] focus-visible:ring-2 focus-visible:ring-[color-mix(in_srgb,var(--state-error)_var(--vui-alpha-line),transparent)] disabled:cursor-default disabled:opacity-55 [&_[data-slot=vui-button-content]]:inline-flex [&_[data-slot=vui-button-content]]:items-center [&_[data-slot=vui-button-content]]:gap-1",
  followupQueueTray:
    "vui-components-conversationview followupQueueTray mb-1 grid min-w-0 gap-0.5",
  followupQueueTrayBleed:
    "vui-components-conversationview followupQueueTrayBleed -mx-3.5 -mt-2.5 rounded-t-[20px] border-b border-[color-mix(in_srgb,var(--border-hairline)_var(--vui-alpha-veil),transparent)] bg-[color-mix(in_srgb,var(--vui-surface-row)_42%,transparent)] px-3.5 pb-1 pt-1.5",
  followupQueueTrayInset:
    "vui-components-conversationview followupQueueTrayInset rounded-vui-soft border border-[color-mix(in_srgb,var(--vui-border-subtle)_var(--vui-alpha-veil),transparent)] bg-[color-mix(in_srgb,var(--vui-surface-row)_42%,transparent)] px-2 pb-1 pt-1.5",
  followupQueueHeader:
    "vui-components-conversationview followupQueueHeader px-1.5 pb-0.5 pt-0.5 text-vui-2xs leading-tight text-[var(--fg-tertiary)]",
  followupQueueRows:
    "vui-components-conversationview followupQueueRows grid min-w-0 [&>*+*]:border-t [&>*+*]:border-[color-mix(in_srgb,var(--border-hairline)_55%,transparent)]",
  followupQueueRow:
    "vui-components-conversationview followupQueueRow group grid min-h-7 min-w-0 grid-cols-[14px_1.4ch_minmax(0,1fr)_auto] items-center gap-2 rounded-[var(--radius-control)] px-1.5 py-0.5 text-vui-xs leading-tight text-[var(--fg-secondary)] transition-colors duration-150 hover:bg-[var(--vui-row-hover-bg)] focus-within:bg-[var(--vui-row-hover-bg)]",
  followupQueueRowEditing:
    "vui-components-conversationview followupQueueRowEditing bg-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-wash-faint),transparent)]",
  followupQueueDrag:
    "vui-components-conversationview followupQueueDrag grid shrink-0 cursor-grab place-items-center text-[var(--fg-tertiary)] opacity-0 transition-opacity duration-150 group-hover:opacity-100 group-focus-within:opacity-100",
  followupQueueIndex:
    "vui-components-conversationview followupQueueIndex min-w-0 text-vui-2xs tabular-nums text-[var(--fg-tertiary)]",
  followupQueueRowText:
    "vui-components-conversationview followupQueueRowText min-w-0 truncate text-[var(--fg-secondary)] group-hover:text-[var(--fg-primary)] group-focus-within:text-[var(--fg-primary)]",
  followupQueueRowMain:
    "vui-components-conversationview followupQueueRowMain flex min-w-0 items-center gap-1.5",
  followupQueueChip:
    "vui-components-conversationview followupQueueChip inline-flex shrink-0 items-center gap-0.5 rounded-[var(--vui-radius-chip)] border border-[color-mix(in_srgb,var(--vui-border-subtle)_var(--vui-alpha-veil),transparent)] px-1 text-vui-2xs leading-tight text-[var(--fg-tertiary)]",
  followupQueueChipBlocked:
    "vui-components-conversationview followupQueueChipBlocked inline-flex shrink-0 items-center rounded-[var(--vui-radius-chip)] border border-[color-mix(in_srgb,var(--state-warning)_45%,transparent)] px-1 text-vui-2xs font-semibold leading-tight text-[var(--state-warning)]",
  followupQueueRowPaused:
    "vui-components-conversationview followupQueueRowPaused opacity-55 transition-opacity duration-150 hover:opacity-90 focus-within:opacity-100",
  followupQueueChipPaused:
    "vui-components-conversationview followupQueueChipPaused italic",
  followupQueueRowActions:
    "vui-components-conversationview followupQueueRowActions flex shrink-0 items-center gap-0.5 opacity-0 transition-opacity duration-150 group-hover:opacity-100 group-focus-within:opacity-100",
  followupQueueRowActionsEditing:
    "vui-components-conversationview followupQueueRowActionsEditing opacity-100",
  followupQueueEditInput:
    "vui-components-conversationview followupQueueEditInput !h-6 !min-h-6 !rounded-none !border-0 !bg-transparent !px-0 !py-0 !shadow-none focus-visible:!ring-0 !text-vui-xs",
  followupQueueMore:
    "vui-components-conversationview followupQueueMore w-fit justify-self-start rounded-[var(--radius-control)] !min-h-0 !h-auto !bg-transparent !px-1.5 !py-0.5 text-left text-vui-2xs leading-tight !text-[var(--fg-tertiary)] hover:!bg-transparent hover:!text-[var(--fg-secondary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-line),transparent)]",
  // Text + icon primary for edit/rerun — never compose with square composerRoundButton* slots.
  composerEditSubmitButton:
    "vui-components-conversationview composerEditSubmitButton !inline-flex !h-[var(--vui-control-height-sm)] !min-h-[var(--vui-control-height-sm)] !w-fit !min-w-0 max-w-[min(100%,12.5rem)] shrink-0 items-center justify-center gap-1.5 !rounded-full !border !border-[var(--fg-primary)] !bg-[var(--fg-primary)] !px-3 !py-0 text-vui-xs font-semibold leading-none !text-[var(--vui-surface-workspace)] shadow-none transition-colors duration-150 hover:!border-[color-mix(in_srgb,var(--fg-primary)_82%,var(--accent-cool))] hover:!bg-[color-mix(in_srgb,var(--fg-primary)_82%,var(--accent-cool))] hover:!text-[var(--vui-surface-workspace)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[color-mix(in_srgb,var(--accent-cool)_38%,transparent)] focus-visible:ring-offset-1 focus-visible:ring-offset-[var(--vui-surface-panel)] active:!bg-[color-mix(in_srgb,var(--fg-primary)_72%,var(--accent-cool))] disabled:!border-[color-mix(in_srgb,var(--border-soft)_70%,transparent)] disabled:!bg-[color-mix(in_srgb,var(--vui-control-muted)_62%,transparent)] disabled:!text-[var(--fg-tertiary)] disabled:hover:!border-[color-mix(in_srgb,var(--border-soft)_70%,transparent)] disabled:hover:!bg-[color-mix(in_srgb,var(--vui-control-muted)_62%,transparent)] disabled:hover:!text-[var(--fg-tertiary)] [&_[data-slot=vui-button-content]]:!inline-flex [&_[data-slot=vui-button-content]]:!w-auto [&_[data-slot=vui-button-content]]:!max-w-full [&_[data-slot=vui-button-content]]:items-center [&_[data-slot=vui-button-content]]:gap-1.5 [&_[data-slot=vui-button-label]]:truncate [&_svg]:shrink-0",
  // Outlined accent pill for the running-turn interrupt guidance entry; sits
  // between the queue primary and the stop round button without a second
  // filled-primary look.
  composerInterruptGuidanceButton:
    "vui-components-conversationview composerInterruptGuidanceButton !inline-flex !h-[var(--vui-control-height-sm)] !min-h-[var(--vui-control-height-sm)] !w-fit !min-w-0 max-w-[min(100%,12.5rem)] shrink-0 items-center justify-center gap-1.5 !rounded-full !border !border-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-line-strong),transparent)] !bg-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-wash),var(--vui-surface-row))] !px-3 !py-0 text-vui-xs font-semibold leading-none !text-[var(--accent-cool)] shadow-none transition-colors duration-150 hover:!border-[color-mix(in_srgb,var(--accent-cool)_56%,transparent)] hover:!bg-[color-mix(in_srgb,var(--accent-cool)_18%,var(--vui-control-muted-hover))] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[color-mix(in_srgb,var(--accent-cool)_38%,transparent)] focus-visible:ring-offset-1 focus-visible:ring-offset-[var(--vui-surface-panel)] active:!border-[color-mix(in_srgb,var(--accent-cool)_62%,transparent)] active:!bg-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-tint),var(--vui-surface-row))] disabled:cursor-default disabled:!border-[color-mix(in_srgb,var(--border-soft)_70%,transparent)] disabled:!bg-[color-mix(in_srgb,var(--vui-control-muted)_62%,transparent)] disabled:!text-[var(--fg-tertiary)] disabled:hover:!border-[color-mix(in_srgb,var(--border-soft)_70%,transparent)] disabled:hover:!bg-[color-mix(in_srgb,var(--vui-control-muted)_62%,transparent)] disabled:hover:!text-[var(--fg-tertiary)] [&_[data-slot=vui-button-content]]:!inline-flex [&_[data-slot=vui-button-content]]:!w-auto [&_[data-slot=vui-button-content]]:!max-w-full [&_[data-slot=vui-button-content]]:items-center [&_[data-slot=vui-button-content]]:gap-1.5 [&_[data-slot=vui-button-label]]:truncate [&_svg]:shrink-0",
  composerField: composerFieldShell,
  composerFieldCodex: composerFieldCodexShell,
  composerFieldDragActive: composerFieldDragActiveShell,
  composerGuidance:
    "vui-components-conversationview composerGuidance flex min-w-0 items-center gap-1.5",
  composerGuidanceIcon:
    "vui-components-conversationview composerGuidanceIcon min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  composerReferenceChip:
    `vui-components-conversationview composerReferenceChip min-w-0 ${vuiControlPillClass}`,
  composerReferenceCopy:
    "vui-components-conversationview composerReferenceCopy min-w-0 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]",
  composerReferenceIcon:
    "vui-components-conversationview composerReferenceIcon min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  composerReferenceTray:
    "vui-components-conversationview composerReferenceTray min-w-0",
  composerRoundButton: composerRoundActionButton,
  composerRoundButtonPrimary: composerPrimaryActionButton,
  computerUseActions:
    "vui-components-conversationview computerUseActions min-w-0 flex flex-wrap items-center gap-1.5",
  computerUseError:
    `vui-components-conversationview computerUseError min-w-0 ${vuiStateDangerSoftClass}`,
  computerUseHeader:
    "vui-components-conversationview computerUseHeader min-w-0 flex flex-wrap items-center gap-1.5",
  computerUsePanel: `vui-components-conversationview computerUsePanel min-w-0 ${vuiGlassPanelClass} p-2`,
  computerUseScreenshot:
    "vui-components-conversationview computerUseScreenshot min-w-0",
  computerUseSteps:
    "vui-components-conversationview computerUseSteps min-w-0",
  computerUseSummary: `vui-components-conversationview computerUseSummary min-w-0 ${vuiGlassPanelClass} p-2`,
  codexTranscriptAssistantCell:
    "vui-components-conversationview codexTranscriptAssistantCell min-w-0 grid gap-1 border-0 bg-transparent shadow-none",
  codexTranscriptCell:
    "vui-components-conversationview codexTranscriptCell min-w-0",
  codexTranscriptCellBody:
    "vui-components-conversationview codexTranscriptCellBody min-w-0 flex flex-wrap items-baseline gap-x-2 gap-y-0.5",
  codexTranscriptCompactErrorDetails:
    "vui-components-conversationview codexTranscriptCompactErrorDetails w-full min-w-0 border-0 bg-transparent group",
  codexTranscriptCompactErrorDetailsSummary:
    "vui-components-conversationview codexTranscriptCompactErrorDetailsSummary inline-flex cursor-pointer list-none select-none items-center gap-1 [&::-webkit-details-marker]:hidden",
  codexTranscriptInlineChevron:
    "vui-components-conversationview codexTranscriptInlineChevron shrink-0 self-center text-[var(--fg-tertiary)] transition-transform duration-150 group-open:rotate-180",
  codexTranscriptCompactErrorSummary:
    "vui-components-conversationview codexTranscriptCompactErrorSummary min-w-0 flex-1 whitespace-normal break-words text-vui-xs leading-[var(--vui-line-tight)] text-[var(--fg-tertiary)] [overflow-wrap:anywhere]",
  codexTranscriptCellIcon:
    "vui-components-conversationview codexTranscriptCellIcon mt-1 grid size-4 shrink-0 place-items-center text-[var(--fg-tertiary)]",
  codexTranscriptCellMeta:
    "vui-components-conversationview codexTranscriptCellMeta inline-flex min-w-0 shrink-0 align-baseline whitespace-nowrap text-vui-xs leading-[var(--vui-line-tight)] text-[var(--fg-tertiary)]",
  codexTranscriptCellSummary:
    "vui-components-conversationview codexTranscriptCellSummary min-w-0 max-w-full text-vui-xs leading-[1.42] text-[var(--fg-tertiary)] whitespace-normal break-words [overflow-wrap:anywhere]",
  // Process/tool titles stay muted so narrative (primary) and tools (tertiary) separate like Codex.
  codexTranscriptCellTitle:
    "vui-components-conversationview codexTranscriptCellTitle min-w-0 whitespace-normal text-vui-xs font-normal leading-[1.4] text-[var(--fg-tertiary)] [overflow-wrap:anywhere]",
  codexTranscriptCellTitleRow:
    "vui-components-conversationview codexTranscriptCellTitleRow min-w-0 inline-flex max-w-full flex-wrap items-baseline gap-x-2 gap-y-0.5",
  codexTranscriptErrorCell:
    "vui-components-conversationview codexTranscriptErrorCell border-0 bg-[color-mix(in_srgb,var(--state-error)_5%,transparent)] px-3 py-2",
  codexTranscriptFinalCell:
    "vui-components-conversationview codexTranscriptFinalCell border-0 bg-transparent py-2 text-[var(--fg-primary)] leading-[var(--vui-line-readable)] [&_.markdownBody]:max-w-[min(100%,128ch)] [&_.markdownBody]:text-[var(--fg-primary)] [&_p]:text-[var(--fg-primary)] [&_pre]:max-w-full [&_pre]:overflow-x-auto [&_table]:max-w-full [&_img]:max-w-full [&_a]:break-words",
  codexTranscriptCell_error:
    "vui-components-conversationview codexTranscriptCell_error border-0 bg-transparent py-1 text-[var(--fg-tertiary)] [&_.codexTranscriptCellIcon]:text-[var(--state-error)]",
  codexTranscriptCell_neutral:
    "vui-components-conversationview codexTranscriptCell_neutral text-[var(--fg-tertiary)]",
  codexTranscriptCell_running:
    "vui-components-conversationview codexTranscriptCell_running text-[var(--fg-tertiary)]",
  codexTranscriptCell_warning:
    "vui-components-conversationview codexTranscriptCell_warning text-[var(--state-warning)] [&_.codexTranscriptCellIcon]:text-[var(--state-warning)] [&_.codexTranscriptCellMeta]:text-[var(--state-warning)] [&_.codexTranscriptCellTitle]:text-[var(--state-warning)]",
  codexTranscriptProcessCell:
    "vui-components-conversationview codexTranscriptProcessCell grid grid-cols-[15px_minmax(0,1fr)] items-start gap-x-2 gap-y-0.5 border-0 bg-transparent py-1 text-vui-xs leading-[1.45] text-[var(--fg-tertiary)]",
  codexTranscriptReasoningCell:
    "vui-components-conversationview codexTranscriptReasoningCell min-w-0 grid min-h-0 content-start gap-1 border-0 bg-transparent py-1 text-vui-sm leading-[var(--vui-line-readable)]",
  // Native thought header: icon + title only (no collapse chevron column).
  codexTranscriptReasoningHeader:
    "vui-components-conversationview codexTranscriptReasoningHeader min-w-0 overflow-hidden !grid !h-auto !min-h-0 !w-full !max-w-full grid-cols-[15px_minmax(0,1fr)] !items-center !justify-start gap-x-2 gap-y-0 !border-0 !bg-transparent !bg-none !p-0 !text-left !shadow-none hover:border-transparent hover:bg-transparent hover:shadow-none hover:!border-transparent hover:!bg-transparent hover:!bg-none hover:!shadow-none [&_[data-slot=vui-button-content]]:contents [&_[data-slot=vui-button-label]]:contents",
  codexTranscriptReasoningHeaderBody:
    "vui-components-conversationview codexTranscriptReasoningHeaderBody min-w-0 overflow-hidden text-left",
  codexTranscriptReasoningIcon:
    "vui-components-conversationview codexTranscriptReasoningIcon grid size-[15px] shrink-0 place-items-center text-[var(--fg-quaternary)]",
  codexTranscriptReasoningBody:
    "vui-components-conversationview codexTranscriptReasoningBody pl-[23px]",
  codexTranscriptReasoningTitleRow:
    "vui-components-conversationview codexTranscriptReasoningTitleRow inline-flex min-w-0 max-w-full flex-nowrap items-center gap-x-2 overflow-hidden",
  // Thought title keeps a fixed label so the rolling summary owns the leftover
  // width instead of squeezing the status text into multiple lines.
  codexTranscriptReasoningTitle:
    "vui-components-conversationview codexTranscriptReasoningTitle shrink-0 whitespace-nowrap text-vui-xs font-medium leading-[1.4] text-[var(--fg-quaternary)]",
  codexTranscriptReasoningText:
    "vui-components-conversationview codexTranscriptReasoningText min-w-0 max-w-[min(100%,128ch)] whitespace-pre-wrap break-words [overflow-wrap:anywhere] border-0 bg-transparent p-0 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]",
  // Collapsed thought summary: one nowrap line that hides overflow and rolls
  // the newest words to the right edge; the mask only fades real overflow so
  // short summaries keep clean edges.
  thoughtStreamingSummary:
    "vui-components-conversationview thoughtStreamingSummary min-w-0 flex-1 overflow-hidden whitespace-nowrap text-vui-xs leading-[1.4] text-[var(--fg-quaternary)]",
  thoughtStreamingSummaryMasked:
    "vui-components-conversationview thoughtStreamingSummaryMasked [mask-image:linear-gradient(to_right,transparent_0,black_12px,black_calc(100%_-_12px),transparent_100%)] [-webkit-mask-image:linear-gradient(to_right,transparent_0,black_12px,black_calc(100%_-_12px),transparent_100%)] [mask-repeat:no-repeat] [-webkit-mask-repeat:no-repeat] [mask-size:100%_100%] [-webkit-mask-size:100%_100%]",
  thoughtStreamingSummaryText:
    "vui-components-conversationview thoughtStreamingSummaryText inline-block min-w-max whitespace-nowrap",
  // User-facing progress narration: a lighter lane than thinking (no box chrome),
  // clamped while settled so long narration stays scannable.
  codexTranscriptProgressCell:
    "vui-components-conversationview codexTranscriptProgressCell min-w-0 grid min-h-0 content-start gap-1 border-0 bg-transparent py-0.5 text-vui-sm leading-[var(--vui-line-readable)]",
  codexTranscriptProgressHeader:
    "vui-components-conversationview codexTranscriptProgressHeader min-w-0 overflow-hidden !grid !h-auto !min-h-0 !w-full !max-w-full grid-cols-[20px_minmax(0,1fr)] !items-center !justify-start gap-x-2 gap-y-0 !border-0 !bg-transparent !p-0 !text-left !shadow-none hover:border-transparent hover:bg-transparent hover:shadow-none hover:!border-transparent hover:!bg-transparent hover:!shadow-none [&_[data-slot=vui-button-content]]:contents [&_[data-slot=vui-button-label]]:contents",
  codexTranscriptProgressBody:
    "vui-components-conversationview codexTranscriptProgressBody min-w-0 max-h-[min(24rem,50vh)] overflow-y-auto overflow-x-hidden overscroll-contain [scrollbar-gutter:stable] border-0 bg-transparent px-0 py-0",
  codexTranscriptProgressClamped:
    "vui-components-conversationview codexTranscriptProgressClamped min-w-0 max-w-[min(100%,128ch)] line-clamp-3 whitespace-pre-wrap break-words [overflow-wrap:anywhere] border-0 bg-transparent p-0 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]",
  codexTranscriptProgressText:
    "vui-components-conversationview codexTranscriptProgressText min-w-0 max-w-[min(100%,128ch)] whitespace-pre-wrap break-words [overflow-wrap:anywhere] border-0 bg-transparent p-0 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]",
  /** Shared thought body: max ~8–10 lines, scroll inside the box when longer. */
  thoughtScrollBody:
    "vui-components-conversationview thoughtScrollBody min-w-0 max-h-[12rem] overflow-y-auto overflow-x-hidden overscroll-contain [scrollbar-gutter:stable] border-0 bg-transparent px-0 py-1 text-[var(--fg-tertiary)] [scrollbar-width:thin] [scrollbar-color:transparent_transparent] hover:[scrollbar-color:var(--border-subtle)_transparent] [&::-webkit-scrollbar]:w-1.5 [&::-webkit-scrollbar-track]:bg-transparent [&::-webkit-scrollbar-thumb]:rounded-full [&::-webkit-scrollbar-thumb]:bg-transparent hover:[&::-webkit-scrollbar-thumb]:bg-[var(--border-subtle)]",
  /** Deep-thinking body: a quote rail instead of a boxed panel. */
  thoughtBodyRail:
    "vui-components-conversationview thoughtBodyRail border-l border-[var(--border-subtle)] pl-3",
  /** Inline code inside a reasoning unit: a quiet chip, not a second code block. */
  thoughtInlineCode:
    "vui-components-conversationview thoughtInlineCode rounded-[4px] bg-[color-mix(in_srgb,var(--fg-quaternary)_12%,transparent)] px-1 py-[0.1em] font-mono text-[0.92em] text-[var(--fg-secondary)] [overflow-wrap:anywhere]",
  thoughtLine:
    "vui-components-conversationview thoughtLine block min-h-[1em] whitespace-pre-wrap break-words [overflow-wrap:anywhere]",
  codexTranscriptReasoningTextButton:
    "vui-components-conversationview codexTranscriptReasoningTextButton min-w-0 !h-auto !w-full !max-w-full cursor-pointer !justify-start !rounded-none !border-0 !bg-transparent !p-0 !pl-7 !text-left !shadow-none hover:!border-transparent hover:!bg-transparent hover:!shadow-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-line),transparent)] focus-visible:ring-offset-1 [&_[data-slot=vui-button-content]]:contents [&_[data-slot=vui-button-label]]:contents",
  codexTranscriptSurface:
    "vui-components-conversationview codexTranscriptSurface grid w-full max-w-full min-w-0 content-start gap-2 px-0",
  codexTurnChangeBadge:
    "vui-components-conversationview codexTurnChangeBadge mt-1 inline-flex w-fit max-w-full items-center rounded-full border border-[color-mix(in_srgb,var(--fg-tertiary)_var(--vui-alpha-tint-strong),var(--vui-border-subtle))] bg-[color-mix(in_srgb,var(--vui-surface-panel)_70%,transparent)] px-2.5 py-1 text-vui-xs font-normal leading-none text-[var(--fg-tertiary)]",
  conversationCellTimeline:
    "vui-components-conversationview conversationCellTimeline min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto",
  // Only the blank Codex conversation groups examples with the composer.
  // The timeline can still shrink and scroll for long examples or drafts.
  starterSurface:
    "min-[1024px]:justify-center min-[1024px]:[&_.timelineArea]:flex-[0_1_auto] min-[1024px]:[&_.emptyStateHost]:py-3 min-[1024px]:[&_.emptyStateHost]:min-h-0 min-[1024px]:[&_.emptyState_strong]:!text-[length:var(--vui-font-xl)]",
  emptyStateHost:
    "vui-components-conversationview emptyStateHost @container/starters flex min-h-full w-full min-w-0 flex-1 flex-col items-center justify-center px-4 py-10 sm:py-14",
  emptyState:
    "vui-components-conversationview emptyState w-full max-w-[min(100%,28rem)] min-w-0 justify-items-center !border-0 !bg-transparent !p-0 text-center !shadow-none " +
    "[&_strong]:[font-size:var(--vui-type-emphasis-size)] [&_strong]:font-[var(--vui-weight-semibold)] [&_strong]:leading-[var(--vui-type-emphasis-line)] [&_strong]:text-[var(--fg-primary)]",
  emptyStateStarters:
    "vui-components-conversationview emptyStateStarters mt-2 grid w-full max-w-[min(100%,760px)] min-w-0 justify-items-center gap-6",
  emptyStateStartersHeading:
    "vui-components-conversationview emptyStateStartersHeading m-0 inline-flex items-center gap-1.5 text-vui-xs leading-snug text-vui-fg-secondary [&>svg]:text-[var(--accent-cool)]",
  emptyStateStarterGrid:
    "vui-components-conversationview emptyStateStarterGrid grid w-full min-w-0 grid-cols-1 gap-2.5 @min-[32rem]/starters:grid-cols-3",
  emptyStateStarterCard:
    "vui-components-conversationview emptyStateStarterCard group !h-auto !min-h-[4.5rem] w-full !max-w-full cursor-pointer !flex !flex-col !items-stretch !justify-start !gap-1.5 !rounded-xl !border !border-vui-border-subtle !bg-vui-surface-panel !px-4 !py-3 text-left !shadow-none hover:!border-[var(--accent-cool)] hover:!bg-[color-mix(in_srgb,var(--accent-cool)_5%,var(--vui-surface-panel))] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-[var(--accent-cool)]",
  emptyStateStarterCardHeading:
    "vui-components-conversationview emptyStateStarterCardHeading flex items-center justify-between gap-2 min-w-0 w-full [&>svg]:shrink-0 [&>svg]:text-vui-fg-tertiary group-hover:[&>svg]:text-[var(--accent-cool-2)] text-vui-xs font-[var(--vui-weight-semibold)] leading-tight text-[var(--fg-primary)]",
  emptyStateStarterCardCommand:
    "vui-components-conversationview emptyStateStarterCardCommand min-w-0 w-full whitespace-normal line-clamp-3 text-vui-xs leading-relaxed text-[var(--fg-secondary)] [overflow-wrap:anywhere]",
  executionRequestSummary: `vui-components-conversationview executionRequestSummary min-w-0 ${vuiGlassPanelClass} p-2`,
  executionTraceGroup:
    "vui-components-conversationview executionTraceGroup min-w-0 border-0 bg-transparent",
  eyebrow:
    "vui-components-conversationview eyebrow min-w-0 text-vui-xs leading-tight text-[var(--fg-tertiary)]",
  groupTranscriptBody:
    "vui-components-conversationview groupTranscriptBody min-w-0 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]",
  groupTranscriptTurn:
    `vui-components-conversationview groupTranscriptTurn grid min-w-0 ${transcriptTurnRail} grid-cols-[34px_minmax(0,1fr)] gap-x-3 [&_.turnContent]:w-full [&_.turnContent]:p-0 [&_.turnContent]:border-l-0`,
  header:
    "vui-components-conversationview header min-w-0 flex flex-wrap items-center gap-1.5",
  headerControls:
    "vui-components-conversationview headerControls min-w-0 flex flex-wrap items-center gap-1.5",
  hiddenAttachmentInput: composerHiddenAttachmentField,
  imageArtifact:
    "vui-components-conversationview imageArtifact min-w-0",
  imageArtifactFooter:
    "vui-components-conversationview imageArtifactFooter min-w-0 flex flex-wrap items-center gap-1.5",
  imageArtifactFrame:
    "vui-components-conversationview imageArtifactFrame min-w-0",
  imageArtifactMeta:
    "vui-components-conversationview imageArtifactMeta min-w-0 flex flex-wrap items-center gap-1.5",
  imageArtifactPrompt:
    "vui-components-conversationview imageArtifactPrompt min-w-0",
  imageDownloadButton:
    `vui-components-conversationview imageDownloadButton min-w-0 ${vuiControlQuietClass}`,
  imagePreview: `vui-components-conversationview imagePreview min-w-0 ${vuiGlassPanelClass} p-2`,
  imagePreviewActions: `vui-components-conversationview imagePreviewActions min-w-0 ${vuiGlassPanelClass} p-2 flex flex-wrap items-center gap-1.5`,
  imagePreviewButton: `vui-components-conversationview imagePreviewButton min-w-0 ${vuiGlassPanelClass} p-2 inline-flex min-h-[var(--vui-control-height-sm)] w-fit max-w-full items-center justify-center gap-1.5 rounded-[var(--radius-control)] bg-[var(--vui-control-muted)] px-2 py-1 text-vui-xs font-semibold leading-tight text-[var(--fg-secondary)] hover:border-[var(--vui-control-hover-border)] hover:bg-[var(--vui-control-hover-bg)] hover:text-[var(--vui-control-hover-fg)] disabled:cursor-default disabled:opacity-55`,
  imagePreviewCloseButton: `vui-components-conversationview imagePreviewCloseButton min-w-0 ${vuiGlassPanelClass} p-2 inline-flex min-h-[var(--vui-control-height-sm)] w-fit max-w-full items-center justify-center gap-1.5 rounded-[var(--radius-control)] bg-[var(--vui-control-muted)] px-2 py-1 text-vui-xs font-semibold leading-tight text-[var(--fg-secondary)] hover:border-[var(--vui-control-hover-border)] hover:bg-[var(--vui-control-hover-bg)] hover:text-[var(--vui-control-hover-fg)] disabled:cursor-default disabled:opacity-55`,
  imagePreviewDialog: `vui-components-conversationview imagePreviewDialog min-w-0 ${vuiGlassPanelClass} p-2`,
  imagePreviewLarge: `vui-components-conversationview imagePreviewLarge min-w-0 ${vuiGlassPanelClass} p-2`,
  imagePreviewOverlay: `vui-components-conversationview imagePreviewOverlay min-w-0 ${vuiGlassPanelClass} p-2`,
  imagePreviewToolbar: `vui-components-conversationview imagePreviewToolbar min-w-0 ${vuiGlassPanelClass} p-2 flex flex-wrap items-center gap-1.5`,
  inlineCode:
    "vui-components-conversationview inlineCode min-w-0 rounded-[var(--vui-radius-chip)] bg-[color-mix(in_srgb,var(--fg-primary)_var(--vui-alpha-wash-faint),transparent)] px-1 py-0.5 font-mono text-vui-xs text-[var(--fg-primary)] whitespace-normal break-words [box-decoration-break:clone]",
  inlineLink:
    "vui-components-conversationview inlineLink min-w-0 text-[var(--accent-cool)] underline decoration-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-line-strong),transparent)] underline-offset-2 hover:decoration-[var(--accent-cool)]",
  inlineStrong:
    "vui-components-conversationview inlineStrong min-w-0 font-semibold text-[var(--fg-primary)]",
  input: composerGenericInputField,
  markdownBlockquote:
    `vui-components-conversationview markdownBlockquote my-2 min-w-0 border-l-2 border-l-[var(--vui-border-strong)] pl-3 text-[var(--fg-secondary)] ${readableMarkdownMeasure}`,
  markdownBody:
    "vui-components-conversationview markdownBody min-w-0 max-w-full text-vui-xs leading-[1.8] text-[var(--fg-primary)] whitespace-normal break-words [overflow-wrap:anywhere]",
  markdownBodyWithTable:
    "vui-components-conversationview markdownBodyWithTable min-w-0 text-vui-xs leading-[1.8] text-[var(--fg-primary)] max-w-full",
  markdownDivider:
    `vui-components-conversationview markdownDivider my-4 min-w-0 border-0 border-t border-t-[var(--vui-border-subtle)] ${readableMarkdownMeasure}`,
  markdownHeading:
    `vui-components-conversationview markdownHeading min-w-0 font-semibold leading-tight text-[var(--fg-primary)] ${readableMarkdownMeasure}`,
  markdownHeading1:
    "vui-components-conversationview markdownHeading1 mb-3 mt-6 text-vui-xl",
  markdownHeading2:
    "vui-components-conversationview markdownHeading2 mb-3 mt-5 text-vui-lg",
  markdownHeading3:
    "vui-components-conversationview markdownHeading3 mb-2 mt-[18px] text-vui-md !font-medium",
  markdownHeading4:
    "vui-components-conversationview markdownHeading4 mb-2 mt-4 text-vui-sm",
  markdownHeadingactive:
    "vui-components-conversationview markdownHeadingactive min-w-0",
  markdownHeadinganswer:
    "vui-components-conversationview markdownHeadinganswer min-w-0",
  markdownHeadingblocked:
    "vui-components-conversationview markdownHeadingblocked min-w-0",
  markdownHeadingcode:
    "vui-components-conversationview markdownHeadingcode min-w-0",
  markdownHeadingcommit:
    "vui-components-conversationview markdownHeadingcommit min-w-0",
  markdownHeadingdanger:
    "vui-components-conversationview markdownHeadingdanger min-w-0",
  markdownHeadingdone:
    "vui-components-conversationview markdownHeadingdone min-w-0",
  markdownHeadingerror:
    "vui-components-conversationview markdownHeadingerror min-w-0",
  markdownHeadingfailed:
    "vui-components-conversationview markdownHeadingfailed min-w-0",
  markdownHeadingfiles:
    "vui-components-conversationview markdownHeadingfiles min-w-0",
  markdownHeadingidle:
    "vui-components-conversationview markdownHeadingidle min-w-0",
  markdownHeadinginfo:
    "vui-components-conversationview markdownHeadinginfo min-w-0",
  markdownHeadingintent:
    "vui-components-conversationview markdownHeadingintent min-w-0",
  markdownHeadinglogs:
    "vui-components-conversationview markdownHeadinglogs min-w-0",
  markdownHeadingmental:
    "vui-components-conversationview markdownHeadingmental min-w-0",
  markdownHeadingmeta:
    "vui-components-conversationview markdownHeadingmeta min-w-0",
  markdownHeadingmissing:
    "vui-components-conversationview markdownHeadingmissing min-w-0",
  markdownHeadingmuted:
    "vui-components-conversationview markdownHeadingmuted min-w-0",
  markdownHeadingneutral:
    "vui-components-conversationview markdownHeadingneutral min-w-0",
  markdownHeadingok:
    "vui-components-conversationview markdownHeadingok min-w-0",
  markdownHeadingpending:
    "vui-components-conversationview markdownHeadingpending min-w-0",
  markdownHeadingready:
    "vui-components-conversationview markdownHeadingready min-w-0",
  markdownHeadingrunning:
    "vui-components-conversationview markdownHeadingrunning min-w-0",
  markdownHeadingstatus:
    "vui-components-conversationview markdownHeadingstatus min-w-0",
  markdownHeadingsuccess:
    "vui-components-conversationview markdownHeadingsuccess min-w-0",
  markdownHeadingthought:
    "vui-components-conversationview markdownHeadingthought min-w-0",
  markdownHeadingtool:
    "vui-components-conversationview markdownHeadingtool min-w-0",
  markdownHeadingverification:
    "vui-components-conversationview markdownHeadingverification min-w-0",
  markdownHeadingwake:
    "vui-components-conversationview markdownHeadingwake min-w-0",
  markdownHeadingwarn:
    "vui-components-conversationview markdownHeadingwarn min-w-0",
  markdownHeadingwarning:
    "vui-components-conversationview markdownHeadingwarning min-w-0",
  markdownImage:
    "vui-components-conversationview markdownImage min-w-0",
  markdownImageCaption:
    "vui-components-conversationview markdownImageCaption min-w-0 text-vui-xs leading-tight text-[var(--fg-tertiary)]",
  markdownImageFigure:
    "vui-components-conversationview markdownImageFigure min-w-0",
  markdownImageLink:
    "vui-components-conversationview markdownImageLink min-w-0",
  markdownTable:
    "vui-components-conversationview markdownTable w-max min-w-full table-auto border-separate border-spacing-0 text-left [&_th]:whitespace-nowrap [&_th]:border-b [&_th]:border-b-[var(--vui-border-strong)] [&_th]:bg-[var(--vui-surface-row)] [&_th]:px-3 [&_th]:py-2 [&_th]:align-top [&_th]:text-[var(--fg-primary)] [&_th]:font-semibold [&_td]:min-w-[10ch] [&_td]:max-w-[52ch] [&_td]:border-b [&_td]:border-b-[var(--vui-border-subtle)] [&_td]:px-3 [&_td]:py-2 [&_td]:align-top [&_td]:text-[var(--fg-secondary)] [&_td]:whitespace-normal [&_td]:break-words [&_td]:[overflow-wrap:anywhere]",
  markdownTableWrap:
    "vui-components-conversationview markdownTableWrap my-3 max-w-full overflow-x-auto overflow-y-hidden rounded-[var(--radius-control)] border border-[var(--vui-border-subtle)] bg-[var(--vui-surface-glass)] [scrollbar-gutter:stable]",
  // Wide tables (>=6 columns): the default cell padding/type makes the
  // horizontal overflow several screens wide. `!` overrides because Tailwind
  // orders same-property utilities deterministically — plain px-2 would lose
  // to the base map's px-3 regardless of class order.
  markdownTableDense:
    "vui-components-conversationview markdownTableDense !text-vui-2xs [&_th]:!px-2 [&_th]:!py-1.5 [&_td]:!px-2 [&_td]:!py-1.5 [&_td]:!min-w-0 [&_td]:!max-w-[28ch]",
  markdownTableScrollHint:
    "vui-components-conversationview markdownTableScrollHint mt-1 flex items-center justify-end gap-1 text-vui-2xs text-[var(--fg-tertiary)]",
  mentalBodyList:
    "vui-components-conversationview mentalBodyList min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]",
  mentalBodyRow: `vui-components-conversationview mentalBodyRow min-w-0 ${vuiOpaqueRowClass} p-2 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]`,
  mentalIntervention:
    "vui-components-conversationview mentalIntervention min-w-0",
  mentalMetaGrid:
    "vui-components-conversationview mentalMetaGrid min-w-0 flex flex-wrap items-center gap-1.5 grid gap-2 grid-cols-[repeat(auto-fit,minmax(9rem,1fr))]",
  mentalMetaItem: `vui-components-conversationview mentalMetaItem min-w-0 flex flex-wrap items-center gap-1.5 ${vuiOpaqueRowClass} p-2`,
  mentalSnapshot:
    "vui-components-conversationview mentalSnapshot min-w-0",
  mentalSummary: `vui-components-conversationview mentalSummary min-w-0 ${vuiGlassPanelClass} p-2`,
  mentalWhisper:
    "vui-components-conversationview mentalWhisper min-w-0",
  messageBody:
    `vui-components-conversationview messageBody mb-3 last:mb-0 min-w-0 text-vui-sm leading-[1.8] text-[var(--fg-primary)] whitespace-pre-wrap [overflow-wrap:anywhere] ${readableMarkdownMeasure}`,
  messageCard: `vui-components-conversationview messageCard min-w-0 ${vuiGlassPanelClass} p-2 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]`,
  messageMeta:
    "vui-components-conversationview messageMeta min-w-0 flex flex-wrap items-center gap-1.5 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]",
  metaStack:
    "vui-components-conversationview metaStack min-w-0 flex flex-wrap items-center gap-1.5",
  nextStateSignalEvent:
    "vui-components-conversationview nextStateSignalEvent min-w-0",
  nextStateSignalItem: `vui-components-conversationview nextStateSignalItem min-w-0 ${vuiOpaqueRowClass} p-2`,
  nextStateSignalKind:
    "vui-components-conversationview nextStateSignalKind min-w-0",
  nextStateSignalList:
    "vui-components-conversationview nextStateSignalList min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto",
  nextStateSignalMeta:
    "vui-components-conversationview nextStateSignalMeta min-w-0 flex flex-wrap items-center gap-1.5",
  nextStateSignalText:
    "vui-components-conversationview nextStateSignalText min-w-0 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]",
  nextStateSignals:
    "vui-components-conversationview nextStateSignals min-w-0",
  nextStateSignalsCount:
    "vui-components-conversationview nextStateSignalsCount min-w-0",
  nextStateSignalsSummary: `vui-components-conversationview nextStateSignalsSummary min-w-0 ${vuiGlassPanelClass} p-2`,
  nextStateSignalsToggle:
    "vui-components-conversationview nextStateSignalsToggle min-w-0",
  operationChevron:
    "vui-components-conversationview operationChevron min-w-0",
  operationDetailLabel:
    "vui-components-conversationview operationDetailLabel sr-only",
  operationDetailRow:
    "vui-components-conversationview operationDetailRow min-w-0 border-0 bg-transparent p-0 shadow-none",
  operationDetailToggle: `vui-components-conversationview operationDetailToggle min-w-0 ${vuiGlassPanelClass} p-2`,
  operationDetailValue:
    "vui-components-conversationview operationDetailValue m-0 min-w-0 max-w-full overflow-auto whitespace-pre-wrap border-0 bg-transparent py-1.5 px-0 font-mono text-vui-sm leading-[1.65] text-[var(--fg-secondary)] shadow-none [overflow-wrap:anywhere]",
  operationDetails:
    "vui-components-conversationview operationDetails grid min-w-0 gap-1 border-0 bg-transparent",
  operationDetailsChevronButton:
    "vui-components-conversationview operationDetailsChevronButton inline-flex size-4 min-w-0 shrink-0 items-center justify-center border-0 bg-transparent p-0 text-[var(--fg-tertiary)] leading-none hover:text-[var(--fg-primary)]",
  operationDetailsChevronClosed:
    "vui-components-conversationview operationDetailsChevronClosed inline-flex group-open:hidden",
  operationDetailsChevronOpen:
    "vui-components-conversationview operationDetailsChevronOpen hidden group-open:inline-flex",
  operationDetailsDisclosure:
    "vui-components-conversationview operationDetailsDisclosure min-w-0 border-0 bg-transparent group",
  operationDetailsSummary:
    "vui-components-conversationview operationDetailsSummary min-w-0 flex cursor-pointer list-none select-none items-center gap-1.5 [&::-webkit-details-marker]:hidden",
  operationDetails_thought:
    "vui-components-conversationview operationDetails_thought min-w-0",
  operationDuration:
    "vui-components-conversationview operationDuration min-w-0",
  operationGroup:
    "vui-components-conversationview operationGroup min-w-0",
  operationIcon:
    "vui-components-conversationview operationIcon inline-grid size-4 min-w-0 shrink-0 place-items-center text-[var(--fg-tertiary)]",
  operationIcon_active:
    `vui-components-conversationview operationIcon_active min-w-0 shrink-0 text-[var(--fg-tertiary)] ${vuiStateSelectedRowClass}`,
  operationIcon_answer:
    "vui-components-conversationview operationIcon_answer min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  operationIcon_blocked:
    `vui-components-conversationview operationIcon_blocked min-w-0 shrink-0 text-[var(--fg-tertiary)] ${vuiStateWarningSoftClass}`,
  operationIcon_code:
    "vui-components-conversationview operationIcon_code min-w-0 shrink-0 text-[var(--fg-tertiary)] font-mono text-vui-xs",
  operationIcon_commit:
    "vui-components-conversationview operationIcon_commit min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  operationIcon_danger:
    `vui-components-conversationview operationIcon_danger min-w-0 ${vuiStateDangerSoftClass} shrink-0 text-[var(--fg-tertiary)]`,
  operationIcon_done:
    "vui-components-conversationview operationIcon_done min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  operationIcon_error:
    `vui-components-conversationview operationIcon_error min-w-0 ${vuiStateDangerSoftClass} shrink-0 text-[var(--fg-tertiary)]`,
  operationIcon_failed:
    "vui-components-conversationview operationIcon_failed min-w-0 border-[color-mix(in_srgb,var(--state-error)_var(--vui-alpha-line),transparent)] bg-[color-mix(in_srgb,var(--state-error)_var(--vui-alpha-wash),transparent)] !text-[var(--state-error)] shrink-0 text-[var(--fg-tertiary)]",
  operationIcon_files:
    "vui-components-conversationview operationIcon_files min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  operationIcon_idle:
    "vui-components-conversationview operationIcon_idle min-w-0 shrink-0 text-[var(--fg-tertiary)] border-[var(--vui-border-subtle)] bg-[var(--vui-surface-row)]",
  operationIcon_info:
    `vui-components-conversationview operationIcon_info min-w-0 shrink-0 text-[var(--fg-tertiary)] ${vuiStateCoolInfoClass}`,
  operationIcon_intent:
    "vui-components-conversationview operationIcon_intent min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  operationIcon_logs:
    "vui-components-conversationview operationIcon_logs min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  operationIcon_mental:
    "vui-components-conversationview operationIcon_mental min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  operationIcon_meta:
    "vui-components-conversationview operationIcon_meta min-w-0 flex flex-wrap items-center gap-1.5 shrink-0 text-[var(--fg-tertiary)]",
  operationIcon_missing:
    "vui-components-conversationview operationIcon_missing min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  operationIcon_muted:
    "vui-components-conversationview operationIcon_muted min-w-0 shrink-0 text-[var(--fg-tertiary)] text-vui-xs leading-tight",
  operationIcon_neutral:
    "vui-components-conversationview operationIcon_neutral min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  operationIcon_ok:
    "vui-components-conversationview operationIcon_ok min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  operationIcon_pending:
    "vui-components-conversationview operationIcon_pending min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  operationIcon_ready:
    "vui-components-conversationview operationIcon_ready min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  operationIcon_running:
    "vui-components-conversationview operationIcon_running min-w-0 shrink-0 text-[var(--fg-secondary)]",
  operationIcon_status:
    "vui-components-conversationview operationIcon_status min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  operationIcon_success:
    "vui-components-conversationview operationIcon_success min-w-0 shrink-0 !text-[var(--fg-tertiary)]",
  operationIcon_thought:
    "vui-components-conversationview operationIcon_thought min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  operationIcon_tool:
    "vui-components-conversationview operationIcon_tool min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  operationIcon_verification:
    "vui-components-conversationview operationIcon_verification min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  operationIcon_wake:
    "vui-components-conversationview operationIcon_wake min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  operationIcon_warn:
    "vui-components-conversationview operationIcon_warn min-w-0 shrink-0 text-[var(--fg-tertiary)]",
  operationIcon_warning:
    "vui-components-conversationview operationIcon_warning min-w-0 shrink-0 text-[var(--fg-tertiary)] border-[color-mix(in_srgb,var(--state-warning)_var(--vui-alpha-line),transparent)] bg-[color-mix(in_srgb,var(--state-warning)_var(--vui-alpha-wash),transparent)] !text-[var(--state-warning)]",
  operationItem: `vui-components-conversationview operationItem min-w-0 ${vuiOpaqueRowClass} p-2 w-[min(100%,72ch)] grid grid-cols-[22px_minmax(0,1fr)_auto_auto_16px] items-start gap-1.5 !rounded-none !border-0 !bg-transparent !p-0 !pb-1 !text-[var(--fg-secondary)] !shadow-none`,
  operationItemActive: `vui-components-conversationview operationItemActive min-w-0 ${vuiOpaqueRowClass} p-2 ${vuiStateSelectedRowClass}`,
  operationItemTool: `vui-components-conversationview operationItemTool min-w-0 ${vuiOpaqueRowClass} p-2 text-[var(--fg-secondary)] max-w-full`,
  operationItemWrap:
    "vui-components-conversationview operationItemWrap min-w-0 border-0 bg-transparent p-0 shadow-none",
  operationItem_active: `vui-components-conversationview operationItem_active min-w-0 ${vuiOpaqueRowClass} p-2 ${vuiStateSelectedRowClass}`,
  operationItem_answer: `vui-components-conversationview operationItem_answer min-w-0 ${vuiOpaqueRowClass} p-2`,
  operationItem_blocked: `vui-components-conversationview operationItem_blocked min-w-0 ${vuiOpaqueRowClass} p-2 ${vuiStateWarningSoftClass}`,
  operationItem_code: `vui-components-conversationview operationItem_code min-w-0 ${vuiOpaqueRowClass} p-2 font-mono text-vui-xs`,
  operationItem_commit: `vui-components-conversationview operationItem_commit min-w-0 ${vuiOpaqueRowClass} p-2`,
  operationItem_danger: `vui-components-conversationview operationItem_danger min-w-0 ${vuiOpaqueRowClass} p-2 ${vuiStateDangerSoftClass}`,
  operationItem_done: `vui-components-conversationview operationItem_done min-w-0 ${vuiOpaqueRowClass} p-2`,
  operationItem_error: `vui-components-conversationview operationItem_error min-w-0 ${vuiOpaqueRowClass} p-2 ${vuiStateDangerSoftClass}`,
  operationItem_failed: `vui-components-conversationview operationItem_failed min-w-0 ${vuiOpaqueRowClass} p-2 !border-[color-mix(in_srgb,var(--state-error)_var(--vui-alpha-line),transparent)] !bg-[color-mix(in_srgb,var(--state-error)_var(--vui-alpha-wash),transparent)] !text-[var(--state-error)]`,
  operationItem_files: `vui-components-conversationview operationItem_files min-w-0 ${vuiOpaqueRowClass} p-2`,
  operationItem_idle: `vui-components-conversationview operationItem_idle min-w-0 ${vuiOpaqueRowClass} p-2 text-[var(--fg-tertiary)]`,
  operationItem_info: `vui-components-conversationview operationItem_info min-w-0 ${vuiOpaqueRowClass} p-2 ${vuiStateCoolInfoClass}`,
  operationItem_intent: `vui-components-conversationview operationItem_intent min-w-0 ${vuiOpaqueRowClass} p-2`,
  operationItem_logs: `vui-components-conversationview operationItem_logs min-w-0 ${vuiOpaqueRowClass} p-2`,
  operationItem_mental: `vui-components-conversationview operationItem_mental min-w-0 ${vuiOpaqueRowClass} p-2`,
  operationItem_meta: `vui-components-conversationview operationItem_meta min-w-0 flex flex-wrap items-center gap-1.5 ${vuiOpaqueRowClass} p-2`,
  operationItem_missing: `vui-components-conversationview operationItem_missing min-w-0 ${vuiOpaqueRowClass} p-2`,
  operationItem_muted: `vui-components-conversationview operationItem_muted min-w-0 ${vuiOpaqueRowClass} p-2 text-vui-xs leading-tight text-[var(--fg-tertiary)]`,
  operationItem_neutral: `vui-components-conversationview operationItem_neutral min-w-0 ${vuiOpaqueRowClass} p-2`,
  operationItem_ok: `vui-components-conversationview operationItem_ok min-w-0 ${vuiOpaqueRowClass} p-2 text-[var(--fg-secondary)]`,
  operationItem_pending: `vui-components-conversationview operationItem_pending min-w-0 ${vuiOpaqueRowClass} p-2`,
  operationItem_ready: `vui-components-conversationview operationItem_ready min-w-0 ${vuiOpaqueRowClass} p-2 text-[var(--fg-secondary)]`,
  operationItem_running: `vui-components-conversationview operationItem_running min-w-0 ${vuiOpaqueRowClass} p-2 text-[var(--fg-secondary)]`,
  operationItem_status: `vui-components-conversationview operationItem_status min-w-0 ${vuiOpaqueRowClass} p-2`,
  operationItem_success: `vui-components-conversationview operationItem_success min-w-0 ${vuiOpaqueRowClass} p-2 !text-[var(--fg-secondary)]`,
  operationItem_thought: `vui-components-conversationview operationItem_thought min-w-0 ${vuiOpaqueRowClass} p-2`,
  operationItem_tool: `vui-components-conversationview operationItem_tool min-w-0 ${vuiOpaqueRowClass} p-2 text-[var(--fg-secondary)]`,
  operationItem_verification: `vui-components-conversationview operationItem_verification min-w-0 ${vuiOpaqueRowClass} p-2`,
  operationItem_wake: `vui-components-conversationview operationItem_wake min-w-0 ${vuiOpaqueRowClass} p-2`,
  operationItem_warn: `vui-components-conversationview operationItem_warn min-w-0 ${vuiOpaqueRowClass} p-2`,
  operationItem_warning: `vui-components-conversationview operationItem_warning min-w-0 ${vuiOpaqueRowClass} p-2 !border-[color-mix(in_srgb,var(--state-warning)_var(--vui-alpha-line),transparent)] !bg-[color-mix(in_srgb,var(--state-warning)_var(--vui-alpha-wash),transparent)] !text-[var(--state-warning)]`,
  operationName:
    "vui-components-conversationview operationName min-w-0 text-vui-sm font-semibold leading-tight text-[var(--fg-primary)]",
  operationStatus:
    "vui-components-conversationview operationStatus min-w-0 justify-self-start",
  operationStatus_failed:
    "vui-components-conversationview operationStatus_failed min-w-0 !text-[var(--state-error)]",
  operationStatus_success:
    "vui-components-conversationview operationStatus_success min-w-0 !text-[var(--fg-tertiary)]",
  operationStatus_warning:
    "vui-components-conversationview operationStatus_warning min-w-0 !text-[var(--state-warning)]",
  operationStatusLead:
    "vui-components-conversationview operationStatusLead min-w-0 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]",
  operationStatusLine: `vui-components-conversationview operationStatusLine min-w-0 ${vuiOpaqueRowClass} p-2`,
  operationStatusMeta:
    "vui-components-conversationview operationStatusMeta min-w-0 flex flex-wrap items-center gap-1.5",
  operationSummary: `vui-components-conversationview operationSummary min-w-0 ${vuiGlassPanelClass} p-2`,
  operationSummaryCount: `vui-components-conversationview operationSummaryCount min-w-0 ${vuiGlassPanelClass} p-2`,
  operationSummaryPreview:
    "vui-components-conversationview operationSummaryPreview min-w-0 border-0 bg-transparent p-0 text-vui-xs leading-tight text-[var(--fg-tertiary)] shadow-none line-clamp-1 whitespace-normal [overflow-wrap:anywhere]",
  operationSummaryText:
    "vui-components-conversationview operationSummaryText min-w-0 border-0 bg-transparent p-0 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)] shadow-none line-clamp-1 whitespace-normal [overflow-wrap:anywhere]",
  operationText:
    "vui-components-conversationview operationText min-w-0 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)] max-w-full",
  operationText_failed:
    "vui-components-conversationview operationText_failed min-w-0 !text-[var(--state-error)]",
  operationText_success:
    "vui-components-conversationview operationText_success min-w-0 !text-[var(--fg-secondary)]",
  operationText_warning:
    "vui-components-conversationview operationText_warning min-w-0 !text-[var(--state-warning)]",
  operationTimeline:
    "vui-components-conversationview operationTimeline min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto",
  operationTimelineTrimmed:
    "vui-components-conversationview operationTimelineTrimmed min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto",
  phase:
    "vui-components-conversationview phase min-w-0",
  reActOperationBody:
    "vui-components-conversationview reActOperationBody min-w-0 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]",
  reActOperationGroup:
    "vui-components-conversationview reActOperationGroup min-w-0 border-l-0 bg-transparent",
  reActOperationGroup_active:
    `vui-components-conversationview reActOperationGroup_active min-w-0 ${vuiStateSelectedRowClass}`,
  reActOperationGroup_answer:
    "vui-components-conversationview reActOperationGroup_answer min-w-0",
  reActOperationGroup_blocked:
    `vui-components-conversationview reActOperationGroup_blocked min-w-0 ${vuiStateWarningSoftClass}`,
  reActOperationGroup_code:
    "vui-components-conversationview reActOperationGroup_code min-w-0 font-mono text-vui-xs",
  reActOperationGroup_commit:
    "vui-components-conversationview reActOperationGroup_commit min-w-0",
  reActOperationGroup_danger:
    `vui-components-conversationview reActOperationGroup_danger min-w-0 ${vuiStateDangerSoftClass}`,
  reActOperationGroup_done:
    "vui-components-conversationview reActOperationGroup_done min-w-0",
  reActOperationGroup_error:
    `vui-components-conversationview reActOperationGroup_error min-w-0 ${vuiStateDangerSoftClass}`,
  reActOperationGroup_failed:
    `vui-components-conversationview reActOperationGroup_failed min-w-0 ${vuiStateDangerSoftClass}`,
  reActOperationGroup_files:
    "vui-components-conversationview reActOperationGroup_files min-w-0",
  reActOperationGroup_idle:
    "vui-components-conversationview reActOperationGroup_idle min-w-0 border-[var(--vui-border-subtle)] bg-[var(--vui-surface-row)] text-[var(--fg-tertiary)]",
  reActOperationGroup_info:
    `vui-components-conversationview reActOperationGroup_info min-w-0 ${vuiStateCoolInfoClass}`,
  reActOperationGroup_intent:
    "vui-components-conversationview reActOperationGroup_intent min-w-0",
  reActOperationGroup_logs:
    "vui-components-conversationview reActOperationGroup_logs min-w-0",
  reActOperationGroup_mental:
    "vui-components-conversationview reActOperationGroup_mental min-w-0",
  reActOperationGroup_meta:
    "vui-components-conversationview reActOperationGroup_meta min-w-0 flex flex-wrap items-center gap-1.5",
  reActOperationGroup_missing:
    "vui-components-conversationview reActOperationGroup_missing min-w-0",
  reActOperationGroup_muted:
    "vui-components-conversationview reActOperationGroup_muted min-w-0 text-vui-xs leading-tight text-[var(--fg-tertiary)]",
  reActOperationGroup_neutral:
    "vui-components-conversationview reActOperationGroup_neutral min-w-0",
  reActOperationGroup_ok:
    "vui-components-conversationview reActOperationGroup_ok min-w-0 bg-transparent text-[var(--fg-secondary)]",
  reActOperationGroup_pending:
    "vui-components-conversationview reActOperationGroup_pending min-w-0",
  reActOperationGroup_ready:
    "vui-components-conversationview reActOperationGroup_ready min-w-0 bg-transparent text-[var(--fg-secondary)]",
  reActOperationGroup_running:
    "vui-components-conversationview reActOperationGroup_running min-w-0 bg-transparent text-[var(--fg-secondary)]",
  reActOperationGroup_status:
    "vui-components-conversationview reActOperationGroup_status min-w-0",
  reActOperationGroup_success:
    "vui-components-conversationview reActOperationGroup_success min-w-0 bg-transparent text-[var(--fg-secondary)]",
  reActOperationGroup_thought:
    "vui-components-conversationview reActOperationGroup_thought min-w-0",
  reActOperationGroup_tool:
    "vui-components-conversationview reActOperationGroup_tool min-w-0 bg-transparent text-[var(--fg-secondary)]",
  reActOperationGroup_verification:
    "vui-components-conversationview reActOperationGroup_verification min-w-0",
  reActOperationGroup_wake:
    "vui-components-conversationview reActOperationGroup_wake min-w-0",
  reActOperationGroup_warn:
    "vui-components-conversationview reActOperationGroup_warn min-w-0",
  reActOperationGroup_warning:
    `vui-components-conversationview reActOperationGroup_warning min-w-0 ${vuiStateWarningSoftClass}`,
  reActOperationList:
    "vui-components-conversationview reActOperationList min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto",
  reActOperationMeta:
    "vui-components-conversationview reActOperationMeta min-w-0 flex flex-wrap items-center gap-1.5",
  reActOperationSection:
    "vui-components-conversationview reActOperationSection min-w-0",
  reActOperationSectionLabel:
    "vui-components-conversationview reActOperationSectionLabel min-w-0 text-vui-xs leading-tight text-[var(--fg-tertiary)]",
  reActOperationSummary: `vui-components-conversationview reActOperationSummary min-w-0 ${vuiGlassPanelClass} p-2 inline-grid w-fit border-0 bg-transparent`,
  reActOperationTitle:
    "vui-components-conversationview reActOperationTitle min-w-0 text-vui-sm font-semibold leading-tight text-[var(--fg-primary)]",
  reActResultItem: `vui-components-conversationview reActResultItem min-w-0 ${vuiOpaqueRowClass} p-2 border-0 bg-transparent`,
  reActResultItem_failed: `vui-components-conversationview reActResultItem_failed min-w-0 ${vuiOpaqueRowClass} p-2 ${vuiStateDangerSoftClass}`,
  reActResultLabel:
    "vui-components-conversationview reActResultLabel min-w-0 text-vui-xs leading-tight text-[var(--fg-tertiary)]",
  reActResultList:
    "vui-components-conversationview reActResultList min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto",
  reActResultToggle:
    "vui-components-conversationview reActResultToggle min-w-0 border-0 bg-transparent text-vui-xs font-medium leading-tight text-[var(--fg-tertiary)]",
  reActResultValue:
    "vui-components-conversationview reActResultValue min-w-0",
  reActThoughtStack:
    "vui-components-conversationview reActThoughtStack min-w-0",
  reActThoughtText:
    "vui-components-conversationview reActThoughtText min-w-0 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)] border-l-0 bg-transparent",
  reActToolDetailToggle:
    "vui-components-conversationview reActToolDetailToggle min-w-0 border-0 bg-transparent p-0 text-[var(--fg-tertiary)] shadow-none hover:bg-transparent hover:text-[var(--fg-primary)]",
  reActToolItem:
    "vui-components-conversationview reActToolItem min-w-0 border-0 bg-transparent p-0 text-[var(--fg-secondary)] shadow-none",
  reActToolLine:
    "vui-components-conversationview reActToolLine min-w-0 grid grid-cols-[minmax(9rem,auto)_minmax(0,1fr)_auto_auto] items-start gap-1.5 border-0 bg-transparent py-1.5 text-[var(--fg-secondary)] shadow-none",
  reActToolList:
    "vui-components-conversationview reActToolList min-w-0 grid min-h-0 content-start gap-0 overflow-visible border-0 bg-transparent text-[var(--fg-secondary)]",
  reActToolName:
    "vui-components-conversationview reActToolName min-w-0 truncate text-vui-sm font-semibold leading-tight text-[var(--fg-primary)]",
  reActToolStatus:
    "vui-components-conversationview reActToolStatus min-w-0 inline-flex items-center gap-1 border-0 bg-transparent text-vui-xs font-normal leading-tight text-[var(--fg-tertiary)]",
  reActToolSummary:
    "vui-components-conversationview reActToolSummary min-w-0 border-0 bg-transparent p-0 text-vui-sm font-normal leading-[var(--vui-line-readable)] text-[var(--fg-secondary)] shadow-none line-clamp-1 whitespace-normal [overflow-wrap:anywhere]",
  researchOrgChip:
    `vui-components-conversationview researchOrgChip min-w-0 ${vuiControlPillClass}`,
  researchOrgChipRow: `vui-components-conversationview researchOrgChipRow min-w-0 ${vuiOpaqueRowClass} p-2`,
  researchOrgChip_active:
    `vui-components-conversationview researchOrgChip_active min-w-0 ${vuiStateSelectedRowClass}`,
  researchOrgChip_answer:
    "vui-components-conversationview researchOrgChip_answer min-w-0",
  researchOrgChip_blocked:
    `vui-components-conversationview researchOrgChip_blocked min-w-0 ${vuiStateWarningSoftClass}`,
  researchOrgChip_code:
    "vui-components-conversationview researchOrgChip_code min-w-0 font-mono text-vui-xs",
  researchOrgChip_commit:
    "vui-components-conversationview researchOrgChip_commit min-w-0",
  researchOrgChip_danger:
    `vui-components-conversationview researchOrgChip_danger min-w-0 ${vuiStateDangerSoftClass}`,
  researchOrgChip_done:
    "vui-components-conversationview researchOrgChip_done min-w-0",
  researchOrgChip_error:
    `vui-components-conversationview researchOrgChip_error min-w-0 ${vuiStateDangerSoftClass}`,
  researchOrgChip_failed:
    `vui-components-conversationview researchOrgChip_failed min-w-0 ${vuiStateDangerSoftClass}`,
  researchOrgChip_files:
    "vui-components-conversationview researchOrgChip_files min-w-0",
  researchOrgChip_idle:
    "vui-components-conversationview researchOrgChip_idle min-w-0 border-[var(--vui-border-subtle)] bg-[var(--vui-surface-row)] text-[var(--fg-tertiary)]",
  researchOrgChip_info:
    `vui-components-conversationview researchOrgChip_info min-w-0 ${vuiStateCoolInfoClass}`,
  researchOrgChip_intent:
    "vui-components-conversationview researchOrgChip_intent min-w-0",
  researchOrgChip_logs:
    "vui-components-conversationview researchOrgChip_logs min-w-0",
  researchOrgChip_mental:
    "vui-components-conversationview researchOrgChip_mental min-w-0",
  researchOrgChip_meta:
    "vui-components-conversationview researchOrgChip_meta min-w-0 flex flex-wrap items-center gap-1.5",
  researchOrgChip_missing:
    "vui-components-conversationview researchOrgChip_missing min-w-0",
  researchOrgChip_muted:
    "vui-components-conversationview researchOrgChip_muted min-w-0 text-vui-xs leading-tight text-[var(--fg-tertiary)]",
  researchOrgChip_neutral:
    "vui-components-conversationview researchOrgChip_neutral min-w-0",
  researchOrgChip_ok:
    `vui-components-conversationview researchOrgChip_ok min-w-0 ${vuiStateSuccessSoftClass}`,
  researchOrgChip_pending:
    "vui-components-conversationview researchOrgChip_pending min-w-0",
  researchOrgChip_ready:
    `vui-components-conversationview researchOrgChip_ready min-w-0 ${vuiStateSuccessSoftClass}`,
  researchOrgChip_running:
    `vui-components-conversationview researchOrgChip_running min-w-0 ${vuiStateSuccessSoftClass}`,
  researchOrgChip_status:
    "vui-components-conversationview researchOrgChip_status min-w-0",
  researchOrgChip_success:
    `vui-components-conversationview researchOrgChip_success min-w-0 ${vuiStateSuccessSoftClass}`,
  researchOrgChip_thought:
    "vui-components-conversationview researchOrgChip_thought min-w-0",
  researchOrgChip_tool:
    `vui-components-conversationview researchOrgChip_tool min-w-0 ${vuiStateWarmSoftClass}`,
  researchOrgChip_verification:
    "vui-components-conversationview researchOrgChip_verification min-w-0",
  researchOrgChip_wake:
    "vui-components-conversationview researchOrgChip_wake min-w-0",
  researchOrgChip_warn:
    "vui-components-conversationview researchOrgChip_warn min-w-0",
  researchOrgChip_warning:
    `vui-components-conversationview researchOrgChip_warning min-w-0 ${vuiStateWarningSoftClass}`,
  responseBlock:
    "vui-components-conversationview responseBlock min-w-0",
  responseLabel:
    "vui-components-conversationview responseLabel min-w-0 leading-tight text-[var(--fg-tertiary)] text-vui-md",
  responseSegment:
    "vui-components-conversationview responseSegment min-w-0",
  responseSegmentHeader:
    "vui-components-conversationview responseSegmentHeader min-w-0 flex flex-wrap items-center gap-1.5",
  responseSegmentLabel:
    "vui-components-conversationview responseSegmentLabel min-w-0 text-vui-xs leading-tight text-[var(--fg-tertiary)]",
  responseSegmentList:
    `vui-components-conversationview responseSegmentList my-2 ml-5 min-w-0 min-h-0 content-start space-y-1 overflow-visible marker:text-[var(--fg-tertiary)] [&:is(ul)]:list-disc [&:is(ol)]:list-decimal [&>li]:pl-1 [&>li]:leading-[var(--vui-line-readable)] ${readableMarkdownMeasure}`,
  responseSegmentMeta:
    "vui-components-conversationview responseSegmentMeta min-w-0 flex flex-wrap items-center gap-1.5",
  responseSegmentPre:
    "vui-components-conversationview responseSegmentPre my-3 min-w-0 max-w-full max-h-80 overflow-auto rounded-[var(--radius-control)] border border-[var(--vui-border-subtle)] bg-[var(--vui-surface-row)] px-4 py-3 font-mono text-vui-2xs leading-[1.75] text-[var(--fg-secondary)] whitespace-pre [content-visibility:auto] [contain-intrinsic-size:auto_200px]",
  responseSegment_active:
    `vui-components-conversationview responseSegment_active min-w-0 ${vuiStateSelectedRowClass}`,
  responseSegment_answer:
    "vui-components-conversationview responseSegment_answer min-w-0 [&_.markdownBody]:max-w-[min(100%,128ch)] [&_.responseSegmentHeader]:hidden",
  responseSegment_blocked:
    `vui-components-conversationview responseSegment_blocked min-w-0 ${vuiStateWarningSoftClass}`,
  responseSegment_code:
    "vui-components-conversationview responseSegment_code min-w-0 font-mono text-vui-xs",
  responseSegment_commit:
    "vui-components-conversationview responseSegment_commit min-w-0",
  responseSegment_danger:
    `vui-components-conversationview responseSegment_danger min-w-0 ${vuiStateDangerSoftClass}`,
  responseSegment_done:
    "vui-components-conversationview responseSegment_done min-w-0",
  responseSegment_error:
    `vui-components-conversationview responseSegment_error min-w-0 ${vuiStateDangerSoftClass}`,
  responseSegment_failed:
    `vui-components-conversationview responseSegment_failed min-w-0 ${vuiStateDangerSoftClass}`,
  responseSegment_files:
    "vui-components-conversationview responseSegment_files min-w-0",
  responseSegment_idle:
    "vui-components-conversationview responseSegment_idle min-w-0 border-[var(--vui-border-subtle)] bg-[var(--vui-surface-row)] text-[var(--fg-tertiary)]",
  responseSegment_info:
    `vui-components-conversationview responseSegment_info min-w-0 ${vuiStateCoolInfoClass}`,
  responseSegment_intent:
    "vui-components-conversationview responseSegment_intent min-w-0",
  responseSegment_logs:
    "vui-components-conversationview responseSegment_logs min-w-0",
  responseSegment_mental:
    "vui-components-conversationview responseSegment_mental min-w-0",
  responseSegment_meta:
    "vui-components-conversationview responseSegment_meta min-w-0 flex flex-wrap items-center gap-1.5",
  responseSegment_missing:
    "vui-components-conversationview responseSegment_missing min-w-0",
  responseSegment_muted:
    "vui-components-conversationview responseSegment_muted min-w-0 text-vui-xs leading-tight text-[var(--fg-tertiary)]",
  responseSegment_neutral:
    "vui-components-conversationview responseSegment_neutral min-w-0",
  responseSegment_ok:
    "vui-components-conversationview responseSegment_ok min-w-0 border-[var(--vui-border-subtle)] !bg-[var(--vui-surface-row)] text-[var(--fg-secondary)]",
  responseSegment_pending:
    "vui-components-conversationview responseSegment_pending min-w-0",
  responseSegment_ready:
    "vui-components-conversationview responseSegment_ready min-w-0 border-[var(--vui-border-subtle)] !bg-[var(--vui-surface-row)] text-[var(--fg-secondary)]",
  responseSegment_running:
    "vui-components-conversationview responseSegment_running min-w-0 border-[var(--vui-border-subtle)] !bg-[var(--vui-surface-row)] text-[var(--fg-secondary)]",
  responseSegment_status:
    "vui-components-conversationview responseSegment_status min-w-0",
  responseSegment_success:
    "vui-components-conversationview responseSegment_success min-w-0 border-[var(--vui-border-subtle)] !bg-[var(--vui-surface-row)] text-[var(--fg-secondary)]",
  responseSegment_thought:
    "vui-components-conversationview responseSegment_thought min-w-0",
  responseSegment_tool:
    `vui-components-conversationview responseSegment_tool min-w-0 ${vuiStateWarmSoftClass}`,
  responseSegment_verification:
    "vui-components-conversationview responseSegment_verification min-w-0",
  responseSegment_wake:
    "vui-components-conversationview responseSegment_wake min-w-0",
  responseSegment_warn:
    "vui-components-conversationview responseSegment_warn min-w-0",
  responseSegment_warning:
    `vui-components-conversationview responseSegment_warning min-w-0 ${vuiStateWarningSoftClass}`,
  responseToggle:
    "vui-components-conversationview responseToggle min-w-0 !grid !h-auto !w-full grid-cols-[auto_auto_minmax(0,1fr)] !items-center !justify-start gap-x-1.5 !border-0 !bg-transparent !p-0 !text-left text-[var(--fg-secondary)] !shadow-none hover:!border-transparent hover:!bg-transparent hover:!shadow-none [&_[data-slot=vui-button-content]]:contents [&_[data-slot=vui-button-label]]:contents",
  rolloutTraceDot:
    "vui-components-conversationview rolloutTraceDot mt-2 size-1.5 shrink-0 rounded-full bg-current opacity-70",
  rolloutTraceItem:
    "vui-components-conversationview rolloutTraceItem min-w-0 flex items-start gap-1.5 text-vui-xs leading-[1.35] text-[var(--fg-tertiary)]",
  rolloutTraceItem_completed:
    "vui-components-conversationview rolloutTraceItem_completed min-w-0 text-[var(--fg-tertiary)]",
  rolloutTraceItem_degraded:
    "vui-components-conversationview rolloutTraceItem_degraded min-w-0 text-[var(--state-warning)]",
  rolloutTraceItem_failed:
    "vui-components-conversationview rolloutTraceItem_failed min-w-0 text-[var(--state-error)]",
  rolloutTraceItem_pending:
    "vui-components-conversationview rolloutTraceItem_pending min-w-0 text-[var(--fg-tertiary)]",
  rolloutTraceItem_running:
    "vui-components-conversationview rolloutTraceItem_running min-w-0 text-[var(--fg-secondary)]",
  rolloutTraceList:
    "vui-components-conversationview rolloutTraceList mt-2 grid min-w-0 gap-1 bg-transparent shadow-none",
  rolloutTraceMeta:
    "vui-components-conversationview rolloutTraceMeta min-w-0 text-[var(--fg-tertiary)] [overflow-wrap:anywhere]",
  rolloutTraceText:
    "vui-components-conversationview rolloutTraceText min-w-0 inline-flex max-w-full flex-wrap items-baseline gap-x-1.5 gap-y-0.5",
  rolloutTraceTitle:
    "vui-components-conversationview rolloutTraceTitle min-w-0 font-medium text-current",
  sectionBlock:
    "vui-components-conversationview sectionBlock min-w-0",
  sectionPanel:
    "vui-components-conversationview sectionPanel min-w-0 rounded-[var(--radius-panel)] border border-[color-mix(in_srgb,var(--vui-border-strong)_68%,transparent)] bg-[var(--vui-surface-raised)] p-2 shadow-none",
  sectionToggle:
    "vui-components-conversationview sectionToggle min-w-0",
  sendButton: composerSendActionButton,
  composerCodex: conversationComposerCodexShell,
  composerPrecedingContent: cv("composerPrecedingContent", "mx-auto w-full min-w-0 flex-none", transcriptMeasure),
  composerToolbar: composerToolbarShell,
  composerToolbarCodex: composerToolbarCodexShell,
  composerToolbarStart: "vui-components-conversationview composerToolbarStart flex min-w-0 items-center gap-1.5",
  // End cluster: inference control may shrink; send/stop stays shrink-0 and fully visible.
  composerToolbarEnd: "vui-components-conversationview composerToolbarEnd ml-auto flex min-w-0 max-w-full items-center justify-end gap-1.5 [&_[data-testid=conversation-inference-control]]:min-w-0 [&_[data-testid=conversation-inference-control]]:max-w-full",
  // The composer shell owns focus chrome; a zero-width ring still paints its offset.
  inputCodex: `vui-components-conversationview inputCodex min-h-[40px] !max-h-[240px] placeholder-shown:[field-sizing:content] supports-[field-sizing:content]:placeholder-shown:!h-auto w-full flex-none !resize-none overflow-y-auto !border-0 !p-0 !text-vui-xs font-[var(--vui-weight-regular)] !leading-[1.8] text-[var(--fg-primary)] placeholder:text-[var(--fg-tertiary)] focus:!ring-0 focus:!ring-offset-0 ${composerFlatTextarea}`,
  sessionMeta:
    "vui-components-conversationview sessionMeta min-w-0 flex flex-wrap items-center gap-1.5",
  statPill:
    `vui-components-conversationview statPill min-w-0 ${vuiControlPillClass}`,
  statRow: `vui-components-conversationview statRow min-w-0 ${vuiOpaqueRowClass} p-2`,
  statusRunningDot:
    `vui-components-conversationview statusRunningDot min-w-0 inline-block h-2 w-2 rounded-full bg-current ${vuiStateSuccessSoftClass}`,
  slashCommandSuggestionButton:
    "vui-components-conversationview slashCommandSuggestionButton flex min-h-8 w-full min-w-0 items-center gap-2 px-2 py-1 text-left text-vui-xs text-[var(--fg-secondary)] hover:bg-[var(--vui-control-muted)] focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-[-2px] focus-visible:outline-[var(--accent-cool)]",
  slashCommandSuggestionCode:
    "vui-components-conversationview slashCommandSuggestionCode shrink-0 rounded-[var(--radius-control)] bg-[var(--vui-control-muted)] px-1.5 py-0.5 font-semibold text-[var(--fg-primary)]",
  slashCommandSuggestionDescription:
    "vui-components-conversationview slashCommandSuggestionDescription min-w-0 truncate",
  slashCommandSuggestionIcon:
    "vui-components-conversationview slashCommandSuggestionIcon shrink-0 inline-flex items-center text-[var(--fg-tertiary)]",
  slashCommandSuggestionOption:
    "vui-components-conversationview slashCommandSuggestionOption min-w-0",
  slashCommandSuggestionButtonActive:
    "vui-components-conversationview slashCommandSuggestionButtonActive !bg-[var(--vui-control-muted)] !text-[var(--fg-primary)]",
  slashCommandBuiltinBadge:
    "vui-components-conversationview slashCommandBuiltinBadge ml-auto shrink-0 rounded-full border border-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-line),var(--vui-border-subtle))] bg-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-wash),transparent)] px-1.5 py-px text-vui-xs leading-none text-[var(--accent-cool)]",
  slashCommandSuggestions:
    "vui-components-conversationview slashCommandSuggestions min-w-0 overflow-hidden rounded-[var(--radius-control)] border border-[var(--vui-border-subtle)] bg-[var(--vui-surface-panel)] shadow-[var(--vui-shadow-hairline)]",
  // ZCode panel sections: quiet group headers between builtins and skills.
  slashCommandSection:
    "vui-components-conversationview slashCommandSection min-w-0",
  slashCommandSectionHeader:
    "vui-components-conversationview slashCommandSectionHeader px-2 pb-0.5 pt-1.5 text-vui-xs font-medium uppercase tracking-wide text-[var(--fg-tertiary)]",
  // Catalog health line (loading/error/empty) under the sections.
  slashCommandCatalogNotice:
    "vui-components-conversationview slashCommandCatalogNotice px-2 py-1.5 text-vui-xs text-[var(--fg-tertiary)]",
  statusSpinner:
    "vui-components-conversationview statusSpinner min-w-0 animate-spin",
  stopButton:
    "vui-components-conversationview stopButton min-w-0 !border-[var(--fg-primary)] !bg-[var(--fg-primary)] !text-[var(--vui-surface-workspace)] shadow-none hover:!bg-[color-mix(in_srgb,var(--fg-primary)_85%,var(--vui-surface-workspace))] focus-visible:!ring-[var(--fg-primary)] disabled:opacity-45",
  streamingCodeBlock:
    "vui-components-conversationview streamingCodeBlock min-w-0 font-mono text-vui-xs",
  streamingResponseText:
    "vui-components-conversationview streamingResponseText min-w-0 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)] text-vui-chat leading-[var(--vui-line-readable)]",
  summaryCard:
    "vui-components-conversationview summaryCard min-w-0 rounded-[var(--radius-panel)] border border-[color-mix(in_srgb,var(--vui-border-strong)_68%,transparent)] bg-[var(--vui-surface-raised)] p-2 flex flex-col gap-1 shadow-none",
  summaryGrid:
    "vui-components-conversationview summaryGrid min-w-0 grid gap-2 grid-cols-[repeat(auto-fit,minmax(min(100%,9rem),1fr))]",
  summaryLabel:
    "vui-components-conversationview summaryLabel min-w-0 text-vui-xs leading-tight text-[var(--fg-tertiary)]",
  summaryValue:
    "vui-components-conversationview summaryValue min-w-0 whitespace-normal break-words [overflow-wrap:anywhere] text-vui-sm font-semibold leading-snug text-[var(--fg-primary)]",
  supplemental:
    "vui-components-conversationview supplemental min-w-0",
  surface:
    "vui-components-conversationview surface relative flex h-full max-h-full min-h-0 w-full min-w-0 flex-col overflow-hidden rounded-[var(--radius-panel)] border border-[color-mix(in_srgb,var(--vui-border-strong)_var(--vui-alpha-veil),transparent)] bg-[var(--vui-surface-chat)] shadow-none",
  surfaceCompact:
    "vui-components-conversationview surfaceCompact rounded-[var(--radius-panel)] border border-[color-mix(in_srgb,var(--vui-border-strong)_70%,transparent)] bg-[var(--vui-surface-chat)] [&_.timeline]:bg-[var(--vui-surface-chat)] [&_.timeline]:pt-2 [&_.timeline]:pb-3 [&_.composer]:gap-2 [&_.composer]:px-2.5 [&_.composer]:pt-1.5 [&_.composer]:pb-2",
  thoughtMetaPill:
    "vui-components-conversationview thoughtMetaPill min-w-0 flex flex-wrap items-center gap-1.5 inline-flex min-h-6 w-fit max-w-full justify-center rounded-full border border-[var(--vui-border-subtle)] bg-[var(--vui-control-muted)] px-2 text-vui-xs font-semibold leading-none text-[var(--fg-secondary)]",
  thoughtMetaRow: `vui-components-conversationview thoughtMetaRow min-w-0 flex flex-wrap items-center gap-1.5 ${vuiOpaqueRowClass} p-2`,
  thoughtSectionHeader:
    "vui-components-conversationview thoughtSectionHeader min-w-0 flex flex-wrap items-center gap-1.5",
  thoughtSectionLabel:
    "vui-components-conversationview thoughtSectionLabel min-w-0 text-vui-xs leading-tight text-[var(--fg-tertiary)]",
  thoughtText:
    "vui-components-conversationview thoughtText min-w-0 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]",
  thoughtTextBlock:
    "vui-components-conversationview thoughtTextBlock min-w-0 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]",
timeline:
    "vui-components-conversationview timeline flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto overflow-x-hidden overscroll-contain bg-[var(--vui-surface-chat)] pl-[clamp(1rem,3vw,3rem)] pr-[clamp(3rem,3vw,3.5rem)] @min-[864px]/conversation:pl-14 pt-7 pb-4 max-[719px]:px-5 max-[719px]:py-[22px] [scrollbar-gutter:stable] [overflow-anchor:none]",  timelineArea:
    "vui-components-conversationview timelineArea @container/conversation relative flex min-h-0 min-w-0 flex-1 flex-col",
  timelineWithAvatarGutters:
    "vui-components-conversationview timeline timelineWithAvatarGutters flex min-h-0 min-w-0 flex-1 flex-col overflow-y-auto overflow-x-hidden overscroll-contain bg-[var(--vui-surface-chat)] px-3 pt-7 pb-4 max-[719px]:py-[22px] [scrollbar-gutter:stable_both-edges] [overflow-anchor:none]",
  timelineAreaWithAvatarGutters:
    "[&_.turnNavigatorRail]:!hidden @min-[960px]/conversation:[&_.turnNavigatorRail]:!block",
  timelineContent:
    "vui-components-conversationview timelineContent grid min-w-0 w-full content-start gap-7 max-[719px]:gap-5",
  timelineVirtualSpacer:
    "vui-components-conversationview timelineVirtualSpacer pointer-events-none min-w-0 shrink-0",
  // Translated into one shared layer. content-visibility would size-contain
  // the row at the 120px estimate while the text still paints, so the next
  // row covers it. Code blocks keep that treatment; the row must not.
  timelineVirtualRow:
    "vui-components-conversationview timelineVirtualRow min-w-0",
  timelineAssistantTextCell:
    `vui-components-conversationview timelineAssistantTextCell min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)] mx-auto ${transcriptMeasure}`,
  timelineCellDetailButton:
    "vui-components-conversationview timelineCellDetailButton min-w-0 inline-grid size-6 shrink-0 self-start place-items-center rounded-[var(--radius-control)] border border-transparent bg-transparent p-0 text-[var(--fg-tertiary)] hover:border-[var(--vui-border-subtle)] hover:bg-[var(--vui-control-muted-hover)] hover:text-[var(--fg-primary)] disabled:cursor-default disabled:opacity-55",
  timelineCellHeader:
    "vui-components-conversationview timelineCellHeader min-w-0 overflow-visible !grid !h-auto !min-h-0 !w-full !max-w-full !shrink grid-cols-[20px_minmax(0,1fr)] !items-start !justify-start gap-x-2 gap-y-1 !rounded-none !border-0 !bg-transparent !p-0 !text-left !font-normal !leading-normal !shadow-none hover:border-transparent hover:bg-transparent hover:shadow-none hover:!border-transparent hover:!bg-transparent hover:!shadow-none focus-visible:!rounded-[var(--radius-control)] focus-visible:!ring-2 focus-visible:!ring-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-line),transparent)] [&_[data-slot=vui-button-content]]:contents [&_[data-slot=vui-button-label]]:contents",
  timelineCellBody:
    "vui-components-conversationview timelineCellBody min-w-0 overflow-hidden text-left",
  timelineCellCompactTitleRow:
    "vui-components-conversationview timelineCellCompactTitleRow flex-nowrap overflow-hidden [&_.timelineCellTitle]:max-w-none [&_.timelineCellTitle]:shrink-0 [&_.timelineCellTitle]:whitespace-nowrap",
  timelineCellInlineChevron:
    "vui-components-conversationview timelineCellInlineChevron inline-flex size-3.5 min-w-0 shrink-0 items-center justify-center self-center text-[var(--fg-tertiary)]",
  timelineCellInlineSummary:
    "vui-components-conversationview timelineCellInlineSummary min-w-0 flex-1 truncate text-vui-sm font-normal leading-[1.42] text-[var(--fg-tertiary)]",
  timelineCellSeparator:
    "vui-components-conversationview timelineCellSeparator shrink-0 text-[var(--fg-tertiary)]",
  timelineCellTitleRow:
    "vui-components-conversationview timelineCellTitleRow inline-flex min-w-0 max-w-full flex-wrap items-baseline gap-2",
  timelineCellMeta:
    "vui-components-conversationview timelineCellMeta inline-flex min-w-0 shrink-0 align-baseline whitespace-nowrap text-vui-xs leading-[var(--vui-line-tight)] text-[var(--fg-tertiary)]",
  timelineCellPreview:
    "vui-components-conversationview timelineCellPreview min-w-0 border-0 bg-transparent p-0 text-vui-sm leading-[1.42] text-[var(--fg-secondary)] shadow-none grid min-h-0 content-start gap-1.5 overflow-hidden whitespace-normal break-words [overflow-wrap:anywhere] line-clamp-2",
  timelineCellTitle:
    "vui-components-conversationview timelineCellTitle min-w-0 whitespace-normal text-vui-xs font-normal leading-[1.4] text-[var(--fg-tertiary)] [overflow-wrap:anywhere]",
  timelineCommandError:
    "vui-components-conversationview timelineCommandError col-start-2 mt-0.5 min-w-0 rounded-[var(--radius-control)] border border-[color-mix(in_srgb,var(--state-error)_var(--vui-alpha-line),transparent)] bg-[color-mix(in_srgb,var(--state-error)_var(--vui-alpha-wash),transparent)] px-2 py-1.5 text-vui-xs leading-[1.45] text-[var(--state-error)] whitespace-pre-wrap [overflow-wrap:anywhere]",
  timelineCommandList:
    "vui-components-conversationview timelineCommandList min-w-0 grid min-h-0 content-start gap-0 border-0 py-1 my-0.5 max-h-[min(18rem,42vh)] overflow-y-auto overflow-x-hidden [scrollbar-width:thin]",
  timelineCommandRow:
    "vui-components-conversationview timelineCommandRow min-w-0 grid grid-cols-[15px_minmax(0,1fr)] items-start gap-x-2 gap-y-0.5 border-0 bg-transparent py-1 text-vui-xs leading-[1.45] text-[var(--fg-tertiary)]",
  timelineHistoryButton:
    "vui-components-conversationview timelineHistoryButton min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto inline-flex min-h-[var(--vui-control-height-sm)] w-fit max-w-full items-center justify-center rounded-[var(--radius-control)] border border-[var(--vui-border-subtle)] bg-[var(--vui-control-muted)] px-2 py-1 text-vui-xs font-semibold leading-tight text-[var(--fg-secondary)] hover:border-[var(--vui-control-hover-border)] hover:bg-[var(--vui-control-hover-bg)] hover:text-[var(--vui-control-hover-fg)] disabled:cursor-default disabled:opacity-55",
  timelineHistoryGate:
    "vui-components-conversationview timelineHistoryGate min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto",
  timelineThoughtHeader:
    "vui-components-conversationview timelineThoughtHeader min-w-0 overflow-hidden !grid !h-auto !min-h-0 !w-full !max-w-full grid-cols-[20px_minmax(0,1fr)_24px] !items-center !justify-start gap-x-2 gap-y-0 !border-0 !bg-transparent !bg-none !p-0 !text-left !shadow-none hover:border-transparent hover:bg-transparent hover:shadow-none hover:!border-transparent hover:!bg-transparent hover:!bg-none hover:!shadow-none [&_[data-slot=vui-button-content]]:contents [&_[data-slot=vui-button-label]]:contents",
  timelineThoughtInlinePreview:
    "vui-components-conversationview timelineThoughtInlinePreview min-w-0 flex-1 truncate text-vui-sm font-normal leading-[1.42] text-[var(--fg-tertiary)]",
  timelineOperationCell:
    "vui-components-conversationview timelineOperationCell min-w-0 grid min-h-0 content-start gap-1 overflow-visible text-[var(--fg-tertiary)]",
  timelineOperationCell_pending:
    "vui-components-conversationview timelineOperationCell_pending min-w-0 grid min-h-0 content-start gap-1 overflow-visible text-[var(--fg-tertiary)]",
  timelineOperationCell_running:
    "vui-components-conversationview timelineOperationCell_running min-w-0 grid min-h-0 content-start gap-1 overflow-visible text-[var(--fg-tertiary)]",
  timelineOperationCell_failed:
    "vui-components-conversationview timelineOperationCell_failed min-w-0 grid min-h-0 content-start gap-1 overflow-visible border-0 bg-transparent p-0 text-[var(--fg-tertiary)] [&_.operationIcon]:text-[var(--state-error)] [&_.timelineCellTitle]:text-[var(--state-error)]",
  timelineOperationCell_success:
    "vui-components-conversationview timelineOperationCell_success min-w-0 grid min-h-0 content-start gap-1 overflow-visible text-[var(--fg-tertiary)]",
  timelineOperationCell_warning:
    "vui-components-conversationview timelineOperationCell_warning min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto text-[var(--state-warning)]",
  timelineOperationResult:
    "vui-components-conversationview timelineOperationResult min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto",
  timelineThoughtCell:
    "vui-components-conversationview timelineThoughtCell min-w-0 grid min-h-0 content-start gap-1.5 overflow-auto",
  timelineThoughtText:
    "vui-components-conversationview timelineThoughtText min-w-0 !block max-w-[min(100%,128ch)] whitespace-pre-wrap break-words [overflow-wrap:anywhere] text-left border-0 bg-transparent p-0 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]",
  timelineThoughtTextButton:
    "vui-components-conversationview timelineThoughtTextButton min-w-0 !h-auto !w-full !max-w-full cursor-pointer !justify-start !rounded-none !border-0 !bg-transparent !p-0 !text-left !shadow-none hover:!border-transparent hover:!bg-transparent hover:!shadow-none focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-line),transparent)] focus-visible:ring-offset-1 [&_[data-slot=vui-button-content]]:contents [&_[data-slot=vui-button-label]]:contents",
  title:
    "vui-components-conversationview title min-w-0 text-vui-title font-semibold leading-tight text-[var(--fg-primary)]",
  toolPill:
    `vui-components-conversationview toolPill min-w-0 ${vuiControlPillClass} ${vuiStateWarmSoftClass}`,
  toolRow:
    "vui-components-conversationview toolRow min-w-0 rounded-[var(--radius-control)] border border-[color-mix(in_srgb,var(--accent-warm)_var(--vui-alpha-tint),var(--vui-border-subtle))] bg-[color-mix(in_srgb,var(--accent-warm)_5%,var(--vui-surface-panel))] px-2 py-1.5 text-[var(--accent-warm)] shadow-none",
  toolsBlock:
    "vui-components-conversationview toolsBlock min-w-0",
  toolsLabel:
    "vui-components-conversationview toolsLabel min-w-0 text-vui-xs leading-tight text-[var(--fg-tertiary)]",
  ts:
    "vui-components-conversationview ts min-w-0",
  turnAvatar:
    "vui-components-conversationview turnAvatar mt-0.5 grid size-8 shrink-0 place-items-center overflow-hidden rounded-full bg-[var(--vui-control-muted)] text-[var(--fg-primary)] font-semibold ring-1 ring-inset ring-[var(--vui-border-strong)]",
  turnAvatarImage:
    "vui-components-conversationview turnAvatarImage block h-full w-full rounded-[inherit] object-cover",
  turnContent:
    "vui-components-conversationview turnContent grid min-w-0 gap-2",
  turnEditBadge: `vui-components-conversationview turnEditBadge min-w-0 ${vuiOpaqueRowClass} p-2 inline-flex min-h-6 w-fit max-w-full items-center justify-center gap-1.5 rounded-full bg-[var(--vui-control-muted)] px-2 text-vui-xs font-semibold leading-none text-[var(--fg-secondary)]`,
  turnEditing:
    "vui-components-conversationview turnEditing min-w-0 [&_.userMessageBody]:border-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-line),var(--vui-border-subtle))] [&_.userMessageBody]:bg-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-wash-faint),var(--vui-surface-panel))] [&_.userMessageBody]:ring-1 [&_.userMessageBody]:ring-inset [&_.userMessageBody]:ring-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-tint),transparent)]",
  // The editor is the user bubble, not a form dropped next to it: same width,
  // radius, padding and sheen, with the accent border marking edit mode.
  turnInlineEditor:
    "vui-components-conversationview turnInlineEditor grid w-full min-w-0 max-w-full gap-2 rounded-[12px] border border-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-line),var(--vui-border-subtle))] bg-[color-mix(in_srgb,var(--accent-cool)_var(--vui-alpha-wash-faint),var(--vui-surface-chat))] px-3.5 py-2.5 text-left shadow-none",
  turnInlineEditorActions:
    "vui-components-conversationview turnInlineEditorActions flex min-w-0 flex-wrap items-center justify-end gap-1.5",
  turnInlineEditorChip:
    "vui-components-conversationview turnInlineEditorChip inline-flex h-5 min-w-0 max-w-full items-center gap-1 rounded-full border border-[color-mix(in_srgb,var(--vui-border-subtle)_88%,transparent)] bg-[color-mix(in_srgb,var(--vui-control-muted)_55%,transparent)] px-2 text-vui-2xs leading-none text-[var(--fg-secondary)]",
  turnInlineEditorChipIcon:
    "vui-components-conversationview turnInlineEditorChipIcon size-3 shrink-0 text-[var(--fg-tertiary)]",
  turnInlineEditorChipName:
    "vui-components-conversationview turnInlineEditorChipName min-w-0 truncate",
  turnInlineEditorChipRow:
    "vui-components-conversationview turnInlineEditorChipRow flex min-w-0 max-w-full flex-wrap items-center gap-1",
  turnInlineEditorChipThumb:
    "vui-components-conversationview turnInlineEditorChipThumb size-3.5 shrink-0 rounded-full object-cover",
  turnInlineEditorInput:
    "vui-components-conversationview turnInlineEditorInput !min-h-0 max-h-64 resize-none overflow-y-auto !rounded-none !border-0 !bg-transparent !px-0 !py-0.5 !shadow-none focus-visible:!ring-0 leading-5",
  toolApprovalFallback:
    "toolApprovalFallback z-[6] min-w-0 w-full max-w-[min(44rem,100%)] shrink-0 justify-self-center px-2 pb-1.5 pt-0.5",
  turnError:
    "vui-components-conversationview turnError mx-auto flex w-[min(100%,760px)] min-w-0 flex-wrap items-baseline gap-x-2 gap-y-1 px-0 py-1 text-[var(--fg-secondary)] shadow-none",
  turnErrorDiagnostics:
    "vui-components-conversationview turnErrorDiagnostics min-w-0 text-vui-xs text-[var(--fg-tertiary)]",
  turnErrorDiagnosticsBody:
    "vui-components-conversationview turnErrorDiagnosticsBody mt-1.5 grid min-w-0 gap-1 border-t border-[var(--vui-border-subtle)] pt-1.5",
  turnErrorDiagnosticsSummary:
    "vui-components-conversationview turnErrorDiagnosticsSummary w-fit cursor-pointer select-none font-medium text-[var(--fg-tertiary)] hover:text-[var(--fg-secondary)]",
  turnErrorDetail:
    "vui-components-conversationview turnErrorDetail min-w-0 whitespace-pre-wrap break-words text-vui-xs leading-[var(--vui-line-readable)] text-[var(--fg-tertiary)] [overflow-wrap:anywhere]",
  turnErrorLabel:
    "vui-components-conversationview turnErrorLabel sr-only",
  turnErrorNotice:
    "vui-components-conversationview turnErrorNotice block w-[min(100%,760px)] max-w-full min-w-0 px-0 py-1 text-[var(--fg-secondary)] shadow-none",
  turnErrorNoticeBody:
    "vui-components-conversationview turnErrorNoticeBody block min-w-0 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]",
  turnErrorNoticeIcon:
    "vui-components-conversationview turnErrorNoticeIcon sr-only",
  turnErrorNoticeMeta:
    "vui-components-conversationview turnErrorNoticeMeta sr-only",
  turnErrorNoticeText:
    "vui-components-conversationview turnErrorNoticeText m-0 min-w-0 whitespace-normal break-words font-mono text-vui-sm leading-[1.55] text-[var(--fg-secondary)] [overflow-wrap:anywhere] before:mr-1 before:select-none before:text-[var(--state-error)] before:content-['■'] [&_.markdownBody]:max-w-[min(100%,128ch)] [&_.markdownBody]:whitespace-normal [&_.markdownBody]:break-words [&_.markdownBody]:[overflow-wrap:anywhere] [&_.markdownBody_p]:m-0",
  turnErrorReasonList:
    "vui-components-conversationview turnErrorReasonList grid min-w-0 gap-1 border-t border-[var(--vui-border-subtle)] pt-1.5 text-vui-xs leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]",
  turnErrorReasonRow:
    "vui-components-conversationview turnErrorReasonRow grid min-w-0 grid-cols-[max-content_minmax(0,1fr)] items-start gap-x-2 gap-y-0.5 [&_dd]:m-0 [&_dd]:min-w-0 [&_dd]:whitespace-pre-wrap [&_dd]:break-words [&_dd]:[overflow-wrap:anywhere] [&_dt]:font-semibold [&_dt]:text-[var(--fg-tertiary)]",
  turnErrorActions:
    "vui-components-conversationview turnErrorActions flex min-w-0 flex-wrap items-center justify-end gap-1.5",
  turnErrorActionsHover:
    "vui-components-conversationview turnErrorActionsHover flex min-w-0 flex-wrap items-center justify-end gap-1.5 opacity-0 transition-opacity group-hover:opacity-100 focus-within:opacity-100 [@media(hover:none)]:opacity-100 motion-reduce:transition-none",
  turnErrorRetryButton:
    "vui-components-conversationview turnErrorRetryButton w-fit rounded-[var(--radius-control)] border-0 bg-transparent px-1.5 py-0.5 text-vui-xs font-medium leading-tight text-[var(--fg-secondary)] hover:bg-[var(--vui-control-muted)] hover:text-[var(--fg-primary)]",
  turnErrorText:
    "vui-components-conversationview turnErrorText flex min-w-0 flex-wrap items-baseline gap-x-2 gap-y-1 whitespace-normal break-words text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)] [overflow-wrap:anywhere] before:mr-1 before:select-none before:text-[var(--state-error)] before:content-['■']",
  turnErrorTurn:
    "vui-components-conversationview turnErrorTurn min-w-0 [&_.turnContent]:gap-1",
  turnErrorType:
    "vui-components-conversationview turnErrorType min-w-0 w-fit max-w-full text-vui-xs leading-tight text-[var(--fg-tertiary)]",
  turnHoverActions:
    "vui-components-conversationview turnHoverActions inline-flex min-w-0 max-w-full shrink-0 flex-wrap items-center justify-start gap-2 opacity-0 transition-opacity group-hover:opacity-100 focus-within:opacity-100 [@media(hover:none)]:opacity-100 motion-reduce:transition-none",
  turnHoverActionsVisible:
    "vui-components-conversationview turnHoverActionsVisible inline-flex min-w-0 max-w-full shrink-0 flex-wrap items-center justify-start gap-2",
  turnIconButton: `vui-components-conversationview turnIconButton min-w-0 ${vuiOpaqueRowClass} p-2 inline-grid h-[var(--vui-control-height-sm)] min-h-[var(--vui-control-height-sm)] w-[var(--vui-control-height-sm)] min-w-[var(--vui-control-height-sm)] place-items-center bg-[var(--vui-control-muted)] p-0 text-[var(--fg-secondary)] hover:border-[var(--vui-control-hover-border)] hover:bg-[var(--vui-control-hover-bg)] hover:text-[var(--vui-control-hover-fg)] shrink-0 text-[var(--fg-tertiary)]`,
  turnIconButtonActive: `vui-components-conversationview turnIconButtonActive min-w-0 ${vuiOpaqueRowClass} p-2 shrink-0 text-[var(--fg-tertiary)] ${vuiStateSelectedRowClass}`,
  turnVersionSwitcher:
    "vui-components-conversationview turnVersionSwitcher min-w-0 shrink-0 gap-1",
  turnVersionLabel:
    `vui-components-conversationview turnVersionLabel min-w-0 ${vuiOpaqueRowClass} p-2 inline-flex h-[var(--vui-control-height-sm)] min-h-[var(--vui-control-height-sm)] items-center justify-center bg-[var(--vui-control-muted)] px-1.5 text-[var(--fg-secondary)] text-vui-xs font-medium tabular-nums leading-none`,
  turnUsageLabel:
    "vui-components-conversationview turnUsageLabel min-w-0 shrink-0 whitespace-nowrap text-vui-xs leading-tight text-[var(--fg-tertiary)] tabular-nums",
  turnMeta:
    "vui-components-conversationview turnMeta inline-flex min-w-0 items-center justify-start gap-2 text-vui-xs leading-tight text-[var(--fg-tertiary)]",
  turnMetaActions:
    "vui-components-conversationview turnMetaActions inline-flex min-w-0 items-center justify-start gap-2 text-vui-xs leading-tight text-[var(--fg-tertiary)]",
  turnMetaIdentity:
    "vui-components-conversationview turnMetaIdentity flex min-w-0 items-center gap-2",
  turnSpeaker:
    "vui-components-conversationview turnSpeaker min-w-0 truncate text-vui-xs font-medium leading-tight text-[var(--fg-secondary)]",
  turnStatusLabel:
    "vui-components-conversationview turnStatusLabel min-w-0 shrink-0 text-vui-xs font-semibold leading-tight text-[var(--fg-tertiary)]",
  turnStatusNote:
    "vui-components-conversationview turnStatusNote min-w-0 inline-grid w-[min(100%,920px)] grid-cols-[auto_minmax(0,1fr)] items-start gap-2 bg-transparent py-1 text-vui-sm leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]",
  // Persistent, dismissible curation result under the turn: excerpt-granularity
  // summary and 409 conflict guidance must outlive a hover title.
  turnCurationNotice:
    "vui-components-conversationview turnCurationNotice min-w-0 inline-flex w-fit max-w-[min(100%,920px)] items-center gap-1.5 rounded-[var(--radius-control)] border border-[color-mix(in_srgb,var(--border-hairline)_82%,transparent)] bg-[color-mix(in_srgb,var(--vui-control-muted)_38%,transparent)] px-2 py-1 mt-1 text-vui-2xs leading-[var(--vui-line-readable)] text-[var(--fg-secondary)]",
  turnCurationNoticeText:
    "vui-components-conversationview turnCurationNoticeText min-w-0 [overflow-wrap:anywhere]",
  turnCurationNoticeDismiss:
    "vui-components-conversationview turnCurationNoticeDismiss !h-5 !min-h-5 !w-5 !min-w-5 shrink-0 !rounded-full !p-0 text-[var(--fg-tertiary)] hover:!bg-[color-mix(in_srgb,var(--vui-control-muted-hover)_62%,transparent)] hover:!text-[var(--fg-primary)]",
  turnStatusText:
    "vui-components-conversationview turnStatusText min-w-0 max-w-[min(100%,128ch)] whitespace-normal [overflow-wrap:anywhere]",
  // Settled-turn work header (ZCode AssistantHistoryStatus alignment): a thin
  // rule with a collapsible 「已工作 N 分钟」 trigger at the turn tail.
  turnWorkHeader:
    "vui-components-conversationview turnWorkHeader w-fit min-w-0 max-w-full border-b border-[color-mix(in_srgb,var(--vui-border-subtle)_60%,transparent)] pb-2",
  turnWorkHeaderSummary:
    "vui-components-conversationview turnWorkHeaderSummary flex w-full list-none cursor-pointer items-center gap-1.5 py-0.5 text-left text-vui-sm text-[var(--fg-tertiary)] [&::-webkit-details-marker]:hidden [&::marker]:hidden [&::marker]:content-none hover:text-[var(--fg-secondary)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[color-mix(in_srgb,var(--accent-cool)_42%,transparent)]",
  turnWorkHeaderChevron:
    "vui-components-conversationview turnWorkHeaderChevron shrink-0 text-[var(--fg-tertiary)] opacity-70 transition-transform motion-reduce:transition-none",
  turnWorkHeaderLabel:
    "vui-components-conversationview turnWorkHeaderLabel min-w-0 truncate",
  turnWorkHeaderBody:
    "vui-components-conversationview turnWorkHeaderBody min-w-0 pt-2 text-vui-xs leading-[var(--vui-line-readable)] text-[var(--fg-tertiary)]",
  updateLine: `vui-components-conversationview updateLine min-w-0 ${vuiOpaqueRowClass} p-2`,
  userAttachment:
    "vui-components-conversationview userAttachment min-w-0",
  userAttachmentGrid:
    "vui-components-conversationview userAttachmentGrid min-w-0 grid gap-2 grid-cols-[repeat(auto-fit,minmax(9rem,1fr))]",
  userAttachmentImage:
    "vui-components-conversationview userAttachmentImage min-w-0",
  userAttachmentMeta:
    "vui-components-conversationview userAttachmentMeta min-w-0 flex flex-wrap items-center gap-1.5",
  userContextReferences:
    "vui-components-conversationview userContextReferences min-w-0 flex flex-wrap justify-end gap-1.5",
  userContextSection:
    "vui-components-conversationview userContextSection min-w-0 grid gap-2",
  userCard:
    "vui-components-conversationview userCard min-w-0 border-0 bg-transparent p-0 shadow-none",
  userMessageBody: userMessageBubble,
  userTurn:
    `vui-components-conversationview userTurn grid min-w-0 ${transcriptTurnRail} grid-cols-[minmax(0,1fr)_2rem] items-start gap-x-3 [&_.turnAvatar]:col-start-2 [&_.turnAvatar]:row-start-1 [&_.turnContent]:col-start-1 [&_.turnContent]:row-start-1 [&_.turnContent]:w-fit [&_.turnContent]:max-w-[min(76%,640px)] [&_.turnContent]:justify-self-end [&_.turnMeta]:justify-self-end [&_.turnMeta]:justify-end [&_.turnMeta]:text-right [&_.turnMetaActions]:justify-end [&_.turnMetaIdentity]:justify-end max-[719px]:gap-x-2 max-[719px]:[&_.turnContent]:max-w-[min(88%,36rem)]`,
};

export default styles;
