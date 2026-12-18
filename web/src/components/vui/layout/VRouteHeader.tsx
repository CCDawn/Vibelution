import { type ComponentPropsWithoutRef, type ReactNode } from "react";

export type VRouteHeaderProps = Omit<ComponentPropsWithoutRef<"header">, "title"> & {
  actions?: ReactNode;
  eyebrow?: ReactNode;
  meta?: ReactNode;
  /** Route title; ReactNode (not the HTML `title` attribute). */
  title: ReactNode;
  /**
   * Hide the eyebrow/title column and shrink-wrap the header around actions.
   * Prefer this over CSS `[&>div:first-child]:hidden` — hiding the intro
   * node with display:none still leaves a broken 1fr/auto grid track and can
   * make top toolbar buttons unclickable (Evolution supervised focus mode).
   * Do not use a full-width empty glass shell when intro is hidden — that
   * creates a large blank band with controls stuck on the right.
   */
  hideIntro?: boolean;
};

export function VRouteHeader({
  actions,
  className,
  eyebrow,
  meta,
  title,
  hideIntro = false,
  ...props
}: VRouteHeaderProps) {
  return (
    <header
      {...props}
      data-vui="route-header"
      data-hide-intro={hideIntro ? "true" : undefined}
      className={[
        hideIntro
          ? // Content-sized action chrome only — no full-width empty 1fr track.
            "flex w-fit max-w-full min-w-0 items-center justify-end gap-2 justify-self-end self-start"
          : "grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-2 max-[720px]:grid-cols-1 max-[720px]:items-start",
        "vui-workbench-toolbar px-3 py-2",
        className,
      ]
        .filter(Boolean)
        .join(" ")}
    >
      {hideIntro ? null : (
        <div className="grid min-w-0 gap-0.5">
          {eyebrow ? (
            <span className="truncate text-[var(--font-size-micro)] font-semibold tracking-normal text-vui-fg-tertiary">
              {eyebrow}
            </span>
          ) : null}
          <div className="flex min-w-0 flex-wrap items-baseline gap-1.5">
            <h1 className="m-0 min-w-0 truncate text-[var(--font-size-title)] font-bold leading-tight text-vui-fg-primary">
              {title}
            </h1>
            {meta ? (
              <span className="min-w-0 truncate text-[var(--font-size-caption)] font-semibold text-vui-fg-tertiary">
                {meta}
              </span>
            ) : null}
          </div>
        </div>
      )}
      {actions ? (
        <div
          className={[
            "relative z-[1] flex min-w-0 max-w-full flex-wrap items-center justify-end gap-1",
            // Shrink-wrap actions when intro is hidden so the header stays compact.
            hideIntro
              ? "w-fit max-w-full shrink-0"
              : "justify-self-end max-[720px]:w-full max-[720px]:justify-self-stretch max-[720px]:justify-start",
          ].join(" ")}
        >
          {actions}
        </div>
      ) : null}
    </header>
  );
}
