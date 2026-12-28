const styles = {
  viewer: [
    "!h-dvh !max-h-none !w-full !rounded-none !border-0 !flex !flex-col",
    "[&>[data-slot=dialog-header]]:sr-only",
    "[&>[data-slot=dialog-body]]:flex [&>[data-slot=dialog-body]]:flex-1 [&>[data-slot=dialog-body]]:flex-col",
    "[&>[data-slot=dialog-body]]:!p-0 [&>[data-slot=dialog-body]]:overflow-hidden",
    "[&>[data-slot=dialog-body]]:bg-[var(--vui-surface-base)] [&>[data-slot=dialog-body]]:text-vui-fg-primary",
  ].join(" "),
  toolbar: "flex min-h-12 shrink-0 flex-wrap items-center gap-2 px-3 py-1 border-b border-vui-border-subtle bg-[var(--vui-surface-panel)]",
  caption: "hidden sm:inline text-vui-fg-secondary me-auto",
  viewport: "relative flex min-h-0 flex-1 items-center justify-center bg-[var(--vui-surface-base)]",
  screen: "absolute inset-0 w-full h-full object-contain focus-visible:outline-none",
  hidden: "hidden",
};
export default styles;
