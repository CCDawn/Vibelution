const styles = {
  source: "text-vui-xs text-vui-fg-secondary",
  message: "m-0 min-w-0 whitespace-pre-wrap break-words text-vui-sm text-vui-fg-primary",
  history: "flex min-h-0 min-w-0 shrink-0 flex-col border-b border-vui-border-subtle",
  toolbar: "flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-vui-sm",
  tools: "flex flex-wrap items-center gap-1",
  noticeList: "m-0 max-h-[min(26rem,55dvh)] min-h-0 list-none overflow-y-auto overscroll-contain p-0",
  notice: "grid min-w-0 gap-1.5 border-t border-vui-border-subtle px-3 py-2.5",
  noticeHeading: "flex min-w-0 flex-wrap items-center gap-2",
  time: "ml-auto text-vui-xs text-vui-fg-secondary",
  unread: "size-1.5 shrink-0 rounded-full bg-[var(--accent-cool)]",
} as const;
export default styles;
