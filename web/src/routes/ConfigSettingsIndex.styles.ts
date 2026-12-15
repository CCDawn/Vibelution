const styles = {
  usageLink: "!h-auto !min-h-14 [&_[data-slot=vui-button-content]]:!w-full [&_[data-slot=vui-button-content]]:!gap-3 [&_[data-slot=vui-button-label]]:!flex-1 [&_[data-slot=vui-button-label]]:!whitespace-normal",
  root: "@container/settings grid min-w-0 w-full max-w-[64rem] content-start gap-4",
  group: "grid min-w-0 items-start gap-2 @min-[48rem]/settings:grid-cols-[9rem_minmax(0,1fr)]",
  title: "m-0 px-1 text-vui-xs font-semibold text-vui-fg-secondary @min-[48rem]/settings:pt-4",
  rows: "grid min-w-0 overflow-hidden rounded-vui-panel border border-vui-border-subtle bg-vui-surface-card divide-y divide-vui-border-subtle",
  row: "!flex !w-full !max-w-none !justify-start !rounded-none !border-0 !shadow-none min-h-14 items-center gap-3 px-4 py-2 text-left hover:bg-vui-surface-row focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-[var(--accent-cool)] disabled:opacity-60",
  icon: "shrink-0 text-[var(--accent-cool-2)]",
  chevron: "shrink-0 text-vui-fg-tertiary",
  copy: "grid min-w-0 flex-1 items-center gap-1 text-left @min-[48rem]/settings:grid-cols-[minmax(9rem,30%)_1fr] @min-[48rem]/settings:gap-3",
  label: "text-vui-sm font-semibold text-vui-fg-primary",
  hint: "text-vui-xs font-normal leading-snug text-vui-fg-secondary",
  value: "shrink-0 text-vui-xs text-vui-fg-secondary",
  feedback: "m-0 p-3 text-vui-xs text-vui-fg-secondary",
};
export default styles;
