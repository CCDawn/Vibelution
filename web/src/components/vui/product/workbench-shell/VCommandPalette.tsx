import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { cn } from "../../lib/cn";
import { VInput } from "../../forms/VInput";
import { VDialog } from "../../primitives/VDialog";
import { VNativeButton } from "../../primitives/VNativeButton";

export type VCommandPaletteItem = {
  id: string;
  label: string;
  /** Optional secondary line (e.g. question title under an id). */
  detail?: string;
  /** Group heading; items render grouped in insertion order. */
  group: string;
  /** Simple substring/fuzzy score; higher wins. Empty query keeps order. */
  keywords?: string;
  onRun: () => void;
};

export type VCommandPaletteLabels = {
  searchPlaceholder: string;
  emptyTitle: string;
  hint: string;
};

export type VCommandPaletteProps = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  items: VCommandPaletteItem[];
  labels: VCommandPaletteLabels;
  /** Values up to 7 use the compact viewport; results are never truncated. */
  maxVisible?: number;
  /**
   * Optional controlled query. When both `query` and `onQueryChange` are
   * provided the mounting surface owns the query text (global mounts may
   * preset or clear it); when omitted the palette keeps its internal state
   * and behaves exactly as before.
   */
  query?: string;
  onQueryChange?: (query: string) => void;
  /**
   * Optional filter-text override. When provided, client-side matching runs
   * against this text instead of the displayed `query` (scope prefixes such
   * as `#`/`>` strip their marker before matching); an empty string lists
   * `items` as-is for mounts that pre-filter server-side. When omitted the
   * palette filters against `query` exactly as before.
   */
  matchQuery?: string;
  className?: string;
  "data-vui"?: string;
};

function scoreItem(item: VCommandPaletteItem, query: string): number {
  if (!query) return 1;
  const haystack = `${item.label} ${item.detail ?? ""} ${item.keywords ?? ""}`.toLowerCase();
  const needle = query.toLowerCase();
  const direct = haystack.indexOf(needle);
  if (direct >= 0) return 1000 - direct;
  // Subsequence fallback: characters in order, not necessarily adjacent.
  let cursor = 0;
  let hits = 0;
  for (const char of needle) {
    const found = haystack.indexOf(char, cursor);
    if (found < 0) return 0;
    cursor = found + 1;
    hits += 1;
  }
  return hits;
}

/**
 * Keyboard-first command palette (Linear/VS Code pattern): one searchable
 * surface for navigation and actions. The component is data-driven; surfaces
 * compose the item list and own the consequences of running an item.
 */
export function VCommandPalette({
  open,
  onOpenChange,
  items,
  labels,
  maxVisible = 9,
  query,
  onQueryChange,
  matchQuery,
  className,
  "data-vui": dataVui = "command-palette",
}: VCommandPaletteProps) {
  const [internalQuery, setInternalQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const listRef = useRef<HTMLDivElement | null>(null);
  // Radix owns role="dialog" and the modal focus trap, but does not emit
  // aria-modal itself; mark the rendered dialog node once the portal mounts.
  const markDialogRef = useCallback((node: HTMLDivElement | null) => {
    node?.closest<HTMLElement>('[role="dialog"]')?.setAttribute("aria-modal", "true");
  }, []);

  const isControlledQuery = query !== undefined && onQueryChange !== undefined;
  const activeQuery = isControlledQuery ? query : internalQuery;
  const setQuery = (next: string) => {
    if (isControlledQuery) {
      onQueryChange(next);
    } else {
      setInternalQuery(next);
    }
  };

  const flat = useMemo(() => {
    const filterText = matchQuery !== undefined ? matchQuery : activeQuery;
    if (!filterText) return items;
    return items
      .map((item) => ({ item, score: scoreItem(item, filterText) }))
      .filter((entry) => entry.score > 0)
      .sort((left, right) => right.score - left.score)
      .map((entry) => entry.item);
  }, [items, activeQuery, matchQuery]);
  const selectedIndex = Math.max(0, Math.min(activeIndex, flat.length - 1));

  useEffect(() => {
    setActiveIndex(0);
  }, [activeQuery, open]);

  useEffect(() => {
    if (!open) setQuery("");
    // setQuery identity is stable per render; the reset only depends on `open`.
  }, [open]);

  useEffect(() => {
    listRef.current
      ?.querySelector<HTMLElement>(`[data-index="${selectedIndex}"]`)
      ?.scrollIntoView({ block: "nearest" });
  }, [selectedIndex, flat, open]);

  const runItem = (item: VCommandPaletteItem) => {
    onOpenChange(false);
    item.onRun();
  };

  const onKeyDown = (event: React.KeyboardEvent) => {
    if (event.defaultPrevented || event.nativeEvent.isComposing || event.keyCode === 229) return;
    const focusedRow = (event.target as HTMLElement).closest<HTMLElement>("[data-index]");
    const selectIndex = (nextIndex: number) => {
      setActiveIndex(nextIndex);
      if (focusedRow) listRef.current?.querySelector<HTMLElement>(`[data-index="${nextIndex}"]`)?.focus();
    };
    if (event.key === "ArrowDown") {
      event.preventDefault();
      selectIndex(Math.max(0, Math.min(selectedIndex + 1, flat.length - 1)));
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      selectIndex(Math.max(selectedIndex - 1, 0));
    } else if (event.key === "Enter") {
      event.preventDefault();
      const item = flat[focusedRow ? Number(focusedRow.dataset.index) : selectedIndex];
      if (item) runItem(item);
    }
  };

  const rows = flat;

  return (
    <VDialog
      open={open}
      onOpenChange={onOpenChange}
      title={<span className="sr-only">{labels.searchPlaceholder}</span>}
      description={null}
      size="sm"
      className={cn("w-[min(560px,92vw)]", className)}
      data-vui={dataVui}
    >
      <div ref={markDialogRef} className="flex min-h-0 flex-col" onKeyDown={onKeyDown} data-testid="vui-command-palette">
        <VInput
          value={activeQuery}
          onChange={(event) => setQuery(event.currentTarget.value)}
          placeholder={labels.searchPlaceholder}
          aria-label={labels.searchPlaceholder}
          autoFocus
        />
        <div ref={listRef} className={cn("mt-2 overflow-y-auto", maxVisible <= 7 ? "max-h-[min(46vh,336px)]" : "max-h-[46vh]")}>
          {rows.length === 0 ? (
            <p className="m-0 px-1 py-3 text-center [font-size:var(--vui-font-xs)] text-[var(--fg-secondary)]">
              {labels.emptyTitle}
            </p>
          ) : (
            rows.map((item, index) => {
              const firstOfGroup = index === 0 || rows[index - 1].group !== item.group;
              const active = index === selectedIndex;
              return (
                <div key={item.id}>
                  {firstOfGroup ? (
                    <p className="m-0 mt-2 px-1 [font-size:var(--vui-font-2xs)] font-[650] tracking-[0.02em] text-[var(--fg-secondary)]">
                      {item.group}
                    </p>
                  ) : null}
                  <VNativeButton
                    type="button"
                    data-index={index}
                    data-active={active ? "true" : "false"}
                    className={
                      "mt-0.5 grid w-full gap-0.5 rounded-[var(--vui-radius-control)] border border-transparent px-2 py-1.5 text-left " +
                      "data-[active=true]:border-[var(--vui-border)] data-[active=true]:bg-[var(--vui-surface-inset)]"
                    }
                    onMouseEnter={() => setActiveIndex(index)}
                    onFocus={() => setActiveIndex(index)}
                    onClick={() => runItem(item)}
                  >
                    <span className="[font-size:var(--vui-font-xs)]">{item.label}</span>
                    {item.detail ? (
                      <span className="truncate [font-size:var(--vui-font-2xs)] text-[var(--fg-secondary)]">
                        {item.detail}
                      </span>
                    ) : null}
                  </VNativeButton>
                </div>
              );
            })
          )}
        </div>
        <p className="m-0 mt-2 border-t border-[var(--vui-border-subtle)] pt-2 [font-size:var(--vui-font-2xs)] text-[var(--fg-secondary)]">
          {labels.hint}
        </p>
      </div>
    </VDialog>
  );
}
