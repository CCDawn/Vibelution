const styles = {
  trigger: "shrink-0 gap-1 text-vui-fg-secondary [-webkit-app-region:no-drag]",
  panel: "flex min-h-0 max-h-[min(32rem,75dvh,var(--radix-popover-content-available-height))] w-[22rem] max-w-[calc(100vw_-_1rem)] flex-col overflow-hidden [-webkit-app-region:no-drag]",
} as const;
export default styles;
