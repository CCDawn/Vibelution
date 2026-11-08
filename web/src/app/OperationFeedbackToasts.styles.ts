const styles = {
  viewport: "pointer-events-none fixed right-4 top-14 z-[140] flex w-[24rem] max-w-[calc(100vw-2rem)] flex-col gap-2 [-webkit-app-region:no-drag]",
  toast: "pointer-events-auto flex min-w-0 items-start gap-2.5 rounded-vui-soft border border-vui-border-subtle transition-[opacity,transform] duration-150 motion-reduce:transition-none [&>svg]:mt-0.5 [&>svg]:shrink-0",
  visible: "translate-y-0 opacity-100",
  hidden: "-translate-y-2 opacity-0",
  copy: "grid min-w-0 flex-1 gap-0.5",
  source: "text-vui-xs text-vui-fg-secondary",
  message: "m-0 min-w-0 whitespace-pre-wrap break-words text-vui-sm text-vui-fg-primary",
  toastMessage: "line-clamp-3",
  success: "shrink-0 text-[var(--state-success)]",
  error: "shrink-0 text-[var(--state-error)]",
  warning: "shrink-0 text-[var(--state-warning)]",
  info: "shrink-0 text-vui-fg-secondary",
} as const;
export default styles;
