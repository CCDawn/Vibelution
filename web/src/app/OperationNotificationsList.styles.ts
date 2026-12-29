const styles = {
  section: "flex min-h-0 flex-col border-t border-vui-border-subtle first:border-t-0",
  header: "flex shrink-0 items-center gap-1 px-2 py-1 text-vui-xs",
  title: "mr-auto font-medium",
  list: "m-0 min-h-0 list-none overflow-y-auto overscroll-contain p-0",
  row: "flex items-start gap-2 border-t border-vui-border-subtle px-3 py-2 text-vui-xs",
  message: "min-w-0 flex-1 break-words text-vui-fg-primary",
  meta: "mt-1 flex flex-wrap items-center gap-1 text-vui-2xs text-vui-fg-secondary",
  warning: "shrink-0 text-[var(--vui-status-warning-fg)]",
  failure: "shrink-0 text-[var(--vui-status-danger-fg)]",
  read: "shrink-0 text-vui-fg-secondary",
} as const;
export default styles;
