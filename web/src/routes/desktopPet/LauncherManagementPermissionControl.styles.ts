const styles = {
  root: "flex shrink-0 max-w-full flex-col items-stretch [&_button]:!max-w-full [&_[data-testid=agent-permission-preset-control]]:shrink-0",
  notice: "mx-1.5 mb-0 mt-1 max-w-48 text-vui-xs text-[var(--fg-secondary)]",
} as const;

export default styles;
