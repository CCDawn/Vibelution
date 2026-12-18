const styles = {
  trigger:
    "!inline-flex !h-7 !min-h-7 !w-auto !max-w-full !items-center !gap-1 !rounded-full !border !border-[var(--vui-border-subtle)] !bg-[var(--vui-surface-raised)] !px-2.5 !py-0 !text-vui-2xs !font-medium !tracking-[-0.01em] !text-[var(--fg-primary)] !shadow-none hover:!border-[var(--vui-control-border)] hover:!bg-[var(--vui-surface-row)] hover:!text-[var(--fg-primary)] focus-visible:!ring-2 focus-visible:!ring-[color-mix(in_srgb,var(--accent-cool)_28%,transparent)] data-[open=true]:!border-[var(--vui-control-border)] data-[open=true]:!bg-[var(--vui-surface-row)] data-[open=true]:!text-[var(--fg-primary)]",
  label: "max-w-[min(16rem,38vw)] min-w-0 truncate whitespace-nowrap",
  effort: "shrink-0 whitespace-nowrap opacity-60",
  chevron: "shrink-0 opacity-55 transition-transform duration-150 motion-reduce:transition-none",
  chevronOpen: "rotate-180",
} as const;

export default styles;
