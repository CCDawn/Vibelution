const styles = {
  section: "flex min-w-0 flex-col gap-1 px-2 pb-3",
  search: "[@media(pointer:coarse)]:!min-h-11",
  action: "[@media(pointer:coarse)]:!min-h-11 [@media(pointer:coarse)]:!min-w-11",
  count: "px-1 py-1 text-[length:var(--vui-font-xs)] text-[var(--fg-tertiary)]",
  date: "m-0 px-1 pt-2 pb-1 text-vui-2xs font-medium text-[var(--fg-secondary)]",
  row: "flex min-w-0 items-center gap-1",
  open: "!grid !h-auto min-w-0 flex-1 !justify-stretch !gap-0.5 !border-0 !px-2 !py-1.5 text-left aria-[current=page]:!bg-[var(--vui-selection-bg)]",
  title: "truncate text-left text-[length:var(--vui-font-sm)] font-medium",
  meta: "truncate text-left text-[length:var(--vui-font-2xs)] font-normal text-[var(--fg-tertiary)]",
  error: "m-0 px-2 text-vui-2xs text-[var(--fg-danger)] [overflow-wrap:anywhere]",
} as const;

export default styles;
