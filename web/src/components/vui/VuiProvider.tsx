import { type ReactNode } from "react";

import { VToastProvider, type VToastProviderProps } from "./primitives/VToast";

export type VuiProviderProps = {
  children: ReactNode;
  onToast?: VToastProviderProps["onToast"];
};

/**
 * Root UI boundary for the workbench.
 * Implementation backend is VUI + shadcn/Radix renderers.
 */
export function VuiProvider({ children, onToast }: VuiProviderProps) {
  return (
    <div className="vui-provider contents" data-vui-provider="shadcn">
      <VToastProvider onToast={onToast}>{children}</VToastProvider>
    </div>
  );
}
