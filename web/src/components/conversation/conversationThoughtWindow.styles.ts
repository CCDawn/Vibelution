/**
 * Live tail-window hint for the expanded thought body. Mirrors the static
 * inflow hint used by live markdown blocks (StreamingLiveMarkdownBlocks), but
 * the thought disclosure also lets the reader explicitly pull the full text
 * into DOM while the unit is still streaming.
 */
const styles = {
  thoughtWindowHint:
    "vui-components-conversationview thoughtWindowHint flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 py-1 text-vui-xs leading-tight text-[var(--fg-tertiary)]",
  thoughtWindowToggle:
    "vui-components-conversationview thoughtWindowToggle !h-auto min-w-0 !w-auto !rounded-none !border-0 !bg-transparent !p-0 !text-vui-xs !font-medium !leading-tight !text-[var(--fg-tertiary)] !shadow-none hover:!bg-transparent hover:!text-[var(--fg-secondary)] hover:!shadow-none",
} as const;

export default styles;
