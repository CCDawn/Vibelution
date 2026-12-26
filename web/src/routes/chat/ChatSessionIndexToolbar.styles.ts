const styles = {
  root: "flex min-w-0 shrink-0 items-center gap-0 px-2 py-2",
  createGroup: "flex shrink-0 items-center",
  search: "@container/search mx-1 !h-8 !min-h-8 !min-w-7 flex-1 !justify-center !gap-1.5 !rounded-vui-control !border-vui-border-subtle !bg-vui-surface-panel !px-1 !text-vui-fg-secondary hover:!border-[var(--vui-border-strong)]",
  searchLabel: "@max-[54px]/search:hidden text-vui-micro-13",
  shortcut: "@max-[124px]/search:hidden rounded bg-vui-control-muted px-1 font-sans text-vui-2xs",
  icon: "!h-8 !w-7 !min-h-8 !min-w-7 !border-0 !bg-transparent !bg-none text-[var(--fg-secondary)] shadow-none hover:!bg-[var(--vui-control-muted-hover)] [@media(pointer:coarse)]:!size-11 [@media(pointer:coarse)]:!min-h-11 [@media(pointer:coarse)]:!min-w-11",
  create: "shrink-0 ![font-size:var(--vui-font-xs)] !font-medium !h-8 !min-h-8 !gap-1 !px-1.5 !rounded-r-none !border-r-0 [@media(pointer:coarse)]:!h-11 [@media(pointer:coarse)]:!min-h-11",
  createCaret: "shrink-0 !h-8 !w-7 !min-h-8 !min-w-7 !rounded-l-none !border-[var(--vui-primary-border)] !border-l-white/30 !bg-[var(--vui-primary-face)] !text-[var(--accent-cool-contrast)] hover:!bg-[var(--vui-primary-border)] [@media(pointer:coarse)]:!size-11 [@media(pointer:coarse)]:!min-h-11 [@media(pointer:coarse)]:!min-w-11",
  back: "shrink-0 !h-8 !min-h-8 !gap-1 !px-1 !border-0 !bg-transparent !bg-none shadow-none [@media(pointer:coarse)]:!h-11 [@media(pointer:coarse)]:!min-h-11",
  archivedTitle: "mx-1 min-w-0 flex-1 truncate text-center leading-tight [font-size:var(--vui-type-control-size)] font-medium [color:var(--fg-primary)]",
  collapse: "shrink-0",
  options: "grid w-60 gap-1 p-2",
  divider: "my-1 border-t border-[var(--vui-border-subtle)]",
  optionLabel: "px-2 pt-1 [font-size:var(--vui-type-caption-size)] text-[var(--fg-secondary)]",
  radio: "flex min-h-9 items-center gap-2 rounded-[var(--radius-control)] px-2 [font-size:var(--vui-type-control-size)] hover:bg-[var(--vui-control-muted-hover)] [@media(pointer:coarse)]:min-h-11",
  grouping: "px-2 py-1",
} as const;
export default styles;
