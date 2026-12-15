export default {
  interactiveFrame: "touch-none select-none cursor-grab outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--accent-cool)]",
  panningFrame: "!cursor-grabbing",
  viewControls: "absolute bottom-3 left-1/2 z-[3] -translate-x-1/2 w-max max-w-[calc(100%-1rem)] flex-wrap !gap-0.5 rounded-xl border border-[var(--vui-border-subtle)] bg-[var(--vui-surface-chat)] p-1 shadow-sm [&_button]:!border-transparent [&_button]:!shadow-none",
  zoomLabel: "w-14 tabular-nums text-[var(--fg-primary)]",
  title: "max-w-full truncate text-vui-base font-semibold leading-5",
  secondary: "max-w-full truncate text-vui-xs leading-4 text-[var(--fg-secondary)]",
  label: "[paint-order:stroke] [stroke:var(--vui-surface-raised)] [stroke-width:6px] [stroke-linejoin:round] text-[var(--fg-secondary)] font-medium",
  cool: "bg-[var(--vui-status-info-bg)] text-[var(--accent-cool)]",
  warm: "bg-[var(--vui-status-warning-bg)] text-[var(--vui-status-warning-fg)]",
  success: "bg-[var(--vui-status-success-bg)] text-[var(--state-success)]",
  fallback: "bg-[var(--node-role-bg,var(--vui-control-muted))] text-[var(--node-role-fg,var(--fg-secondary))]",
} as const;
