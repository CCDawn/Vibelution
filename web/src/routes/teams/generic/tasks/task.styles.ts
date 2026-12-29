export const muted = "text-[var(--fg-secondary)]";
export const accent = "text-[var(--accent-cool)]";
export const line = "border-[var(--vui-border-subtle)]";
export const heading = "text-vui-xl font-semibold leading-tight tracking-tight";
export const info = "text-vui-xs leading-6 " + muted;
export const box = "rounded-xl border bg-[var(--vui-surface-panel)] " + line;
export const control = "!h-10 !min-h-10 max-sm:!min-h-11 !text-vui-xs !rounded-lg";
export const selectControl =
  "w-full [&_button]:!min-h-10 [&_button]:!rounded-lg [&_button]:!px-3 [&_button]:!text-vui-xs max-sm:[&_button]:!min-h-11 max-sm:[&_button]:!text-vui-md";
export const primary = control + " !px-5 !font-medium";
export const focusText = "!h-auto !min-h-20 !text-vui-sm max-sm:!text-vui-md !leading-7 !rounded-lg !px-3.5 !py-3";
export const columns = "grid min-w-0 gap-6 lg:grid-cols-[minmax(0,1fr)_230px] xl:grid-cols-[minmax(0,1fr)_252px] xl:gap-8";
