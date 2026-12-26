const styles = {
  pageContent: "grid w-full max-w-xl gap-4",
  pageStatus: "text-vui-sm font-semibold",
  pageActions: "flex flex-wrap items-center gap-2",
  failure: "m-0 break-words text-vui-xs leading-relaxed text-[var(--state-error)]",
  versions: "m-0 grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 border-y border-vui-border-subtle py-3 text-vui-xs",
  version: "m-0 text-right font-mono",
  metadata: "m-0 text-vui-xs leading-relaxed text-vui-fg-secondary",
  warning: "m-0 border-l-2 border-current pl-3 text-vui-sm leading-relaxed text-[var(--state-warning)]",
} as const;

export default styles;
