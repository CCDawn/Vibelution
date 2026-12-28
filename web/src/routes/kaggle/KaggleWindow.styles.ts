const styles = {
  viewer: "fixed inset-0 z-[1000] flex flex-col bg-[var(--vui-surface-base)] text-vui-fg-primary text-vui-sm",
  toolbar: "flex min-h-12 shrink-0 items-center gap-3 px-3 border-b border-vui-border-subtle bg-[var(--vui-surface-panel)]",
  caption: "hidden sm:inline text-vui-fg-secondary me-auto",
  viewport: "relative flex min-h-0 flex-1 items-center justify-center bg-[var(--vui-surface-base)]",
  screen: "absolute inset-0 w-full h-full object-contain focus-visible:outline-none",
  hidden: "hidden",
};
export default styles;
