import { useSyncExternalStore } from "react";

// At compact widths, keep the saved desktop split intact for the next wide window.
const query = "(max-width: 979px)";

function subscribe(notify: () => void) {
  const media = window.matchMedia?.(query);
  media?.addEventListener?.("change", notify);
  return () => media?.removeEventListener?.("change", notify);
}

export function useSinglePane() {
  return useSyncExternalStore(subscribe, () => window.matchMedia?.(query).matches ?? false, () => false);
}
