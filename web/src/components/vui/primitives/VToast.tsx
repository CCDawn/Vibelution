import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";

import {
  ShadcnToast,
  type ShadcnToastEntry,
  type ShadcnToastTone,
} from "../renderers/shadcn/ShadcnToast";

export type VToastTone = ShadcnToastTone;

export type VToastOptions = {
  tone?: VToastTone;
  /** Auto-dismiss delay in ms; `0` keeps the toast until dismissed. Defaults to 4000. */
  durationMs?: number;
};

export type VToastApi = {
  /** Enqueue a transient message; returns the toast id, or null when detached. */
  toast: (message: ReactNode, options?: VToastOptions) => string | null;
  /** Dismiss one toast by id, or clear every visible toast when called without an id. */
  dismiss: (id?: string) => void;
};

export type VToastProviderProps = {
  children?: ReactNode;
  /** Observe accepted feedback once, outside React's state updater. */
  onToast?: (message: ReactNode, tone: VToastTone) => void;
  /** Maximum simultaneously visible toasts; older toasts drop first. Defaults to 3. */
  maxVisible?: number;
  /** Accessible label for each toast close control. Defaults to `Close`. */
  closeLabel?: string;
};

const DEFAULT_MAX_VISIBLE = 3;

const NOOP_TOAST_API: VToastApi = {
  toast: () => null,
  dismiss: () => undefined,
};

const VToastContext = createContext<VToastApi | null>(null);

/**
 * Lightweight VUI feedback API. Mounted once by VuiProvider; calling it
 * without a provider is a safe no-op so isolated surfaces/tests never throw.
 */
export function useVToast(): VToastApi {
  return useContext(VToastContext) ?? NOOP_TOAST_API;
}

/**
 * Lightweight transient feedback boundary. Owns the bounded toast queue and
 * delegates positioning/portal/accessibility chrome to ShadcnToast.
 */
export function VToastProvider({
  children,
  onToast,
  maxVisible = DEFAULT_MAX_VISIBLE,
  closeLabel = "Close",
}: VToastProviderProps) {
  const [toasts, setToasts] = useState<ShadcnToastEntry[]>([]);
  const nextIdRef = useRef(0);
  const limit = Math.max(1, Math.floor(maxVisible));

  const dismiss = useCallback((id?: string) => {
    setToasts((current) => {
      if (id === undefined) {
        return current.length === 0 ? current : [];
      }
      const next = current.filter((entry) => entry.id !== id);
      return next.length === current.length ? current : next;
    });
  }, []);

  const toast = useCallback(
    (message: ReactNode, options?: VToastOptions): string | null => {
      if (message === null || message === undefined || message === "") {
        return null;
      }
      nextIdRef.current += 1;
      const id = `vui-toast-${nextIdRef.current}`;
      const entry: ShadcnToastEntry = {
        id,
        message,
        tone: options?.tone ?? "info",
        durationMs: options?.durationMs,
      };
      setToasts((current) => {
        const next = [...current, entry];
        return next.length > limit ? next.slice(next.length - limit) : next;
      });
      onToast?.(message, options?.tone ?? "info");
      return id;
    },
    [limit, onToast],
  );

  const api = useMemo<VToastApi>(() => ({ toast, dismiss }), [toast, dismiss]);

  return (
    <VToastContext.Provider value={api}>
      {children}
      <ShadcnToast toasts={toasts} onDismiss={dismiss} closeLabel={closeLabel} />
    </VToastContext.Provider>
  );
}
