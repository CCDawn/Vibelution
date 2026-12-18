import { CircleAlert, CircleCheck, Info, TriangleAlert, X } from "lucide-react";
import { useEffect, type ReactNode } from "react";
import { createPortal } from "react-dom";

import { cn } from "../../lib/cn";
import { ShadcnButton } from "./ShadcnButton";

export type ShadcnToastTone = "info" | "success" | "warning" | "danger";

export type ShadcnToastEntry = {
  id: string;
  message: ReactNode;
  tone?: ShadcnToastTone;
  /** Auto-dismiss delay in ms; `0` keeps the toast until manually dismissed. */
  durationMs?: number;
};

export type ShadcnToastProps = {
  toasts: readonly ShadcnToastEntry[];
  onDismiss: (id: string) => void;
  /** Accessible label for the close control. */
  closeLabel?: string;
  className?: string;
};

const DEFAULT_TOAST_DURATION_MS = 4000;

const toneIconClassName: Record<ShadcnToastTone, string> = {
  info: "text-[var(--vui-status-info-fg)]",
  success: "text-[var(--vui-status-success-fg)]",
  warning: "text-[var(--vui-status-warning-fg)]",
  danger: "text-[var(--vui-status-danger-fg)]",
};

const toneBorderClassName: Record<ShadcnToastTone, string> = {
  info: "border-vui-border-subtle",
  success: "border-[color-mix(in_srgb,var(--state-success)_42%,var(--vui-border-subtle))]",
  warning: "border-[color-mix(in_srgb,var(--state-warning)_46%,var(--vui-border-subtle))]",
  danger: "border-[color-mix(in_srgb,var(--state-error)_48%,var(--vui-border-subtle))]",
};

function toneIcon(tone: ShadcnToastTone) {
  if (tone === "success") {
    return <CircleCheck size={15} aria-hidden="true" />;
  }
  if (tone === "warning") {
    return <TriangleAlert size={15} aria-hidden="true" />;
  }
  if (tone === "danger") {
    return <CircleAlert size={15} aria-hidden="true" />;
  }
  return <Info size={15} aria-hidden="true" />;
}

function ShadcnToastItem({
  toast,
  closeLabel,
  onDismiss,
}: {
  toast: ShadcnToastEntry;
  closeLabel: string;
  onDismiss: (id: string) => void;
}) {
  const tone: ShadcnToastTone = toast.tone ?? "info";
  const durationMs = toast.durationMs ?? DEFAULT_TOAST_DURATION_MS;
  const assertive = tone === "danger" || tone === "warning";
  useEffect(() => {
    if (!Number.isFinite(durationMs) || durationMs <= 0) {
      return;
    }
    const timer = window.setTimeout(() => onDismiss(toast.id), durationMs);
    return () => window.clearTimeout(timer);
  }, [durationMs, onDismiss, toast.id]);

  return (
    <div
      data-vui="toast"
      data-slot="toast"
      data-tone={tone}
      role={assertive ? "alert" : "status"}
      aria-live={assertive ? "assertive" : "polite"}
      aria-atomic="true"
      className={cn(
        "pointer-events-auto grid w-full max-w-[min(24rem,calc(100vw-2rem))] grid-cols-[auto_minmax(0,1fr)_auto] items-start gap-2",
        "rounded-[var(--vui-radius-overlay)] border bg-[var(--vui-surface-panel)] px-3 py-2.5 text-[var(--fg-primary)]",
        "shadow-[var(--vui-elevation-overlay)]",
        toneBorderClassName[tone],
      )}
    >
      <span
        data-slot="toast-icon"
        className={cn("mt-0.5 inline-flex shrink-0", toneIconClassName[tone])}
      >
        {toneIcon(tone)}
      </span>
      <div
        data-slot="toast-message"
        className="min-w-0 whitespace-pre-wrap break-words text-vui-sm leading-snug"
      >
        {toast.message}
      </div>
      <ShadcnButton
        variant="ghost"
        density="compact"
        isIconOnly
        data-slot="toast-close"
        aria-label={closeLabel}
        title={closeLabel}
        className="-mr-1 -mt-0.5 shrink-0 text-[var(--fg-tertiary)]"
        onClick={() => onDismiss(toast.id)}
      >
        <X size={14} aria-hidden="true" />
      </ShadcnButton>
    </div>
  );
}

/**
 * Lightweight shadcn-style toast viewport renderer.
 * Pages must not import this — only the VToastProvider facade consumes it.
 *
 * Portals to `document.body` so stacked transforms never trap the viewport;
 * the portal surface re-declares the VUI provider boundary so provider chrome
 * and semantic theme tokens keep applying under either theme.
 */
export function ShadcnToast({
  toasts,
  onDismiss,
  closeLabel = "Close",
  className,
}: ShadcnToastProps) {
  if (toasts.length === 0 || typeof document === "undefined" || !document.body) {
    return null;
  }
  return createPortal(
    <div
      data-vui-provider="shadcn"
      data-vui="toast-viewport"
      data-renderer="shadcn"
      className={cn(
        "pointer-events-none fixed inset-x-0 bottom-4 z-[120] flex flex-col items-center gap-2 px-4",
        "sm:bottom-6",
        className,
      )}
    >
      {toasts.map((toast) => (
        <ShadcnToastItem
          key={toast.id}
          toast={toast}
          closeLabel={closeLabel}
          onDismiss={onDismiss}
        />
      ))}
    </div>,
    document.body,
  );
}
