import { useCallback, useEffect, useRef, useState } from "react";

import { cn } from "../../lib/cn";
import { VInput } from "../../forms/VInput";
import { VDialog } from "../../primitives/VDialog";
import { VNativeButton } from "../../primitives/VNativeButton";
import { VButton } from "../../primitives/VButton";
import { VStateSurface } from "../../layout/VStateSurface";

export type VSessionSearchDialogItem = {
  id: string;
  /** Primary line: session title (server q matches this). */
  title: string;
  /** Secondary line: task summary / last-message preview returned with the hit. */
  detail?: string;
  /** Meta line: agent display name, status and recency. */
  meta?: string;
  /** The active query; occurrences in title/detail render highlighted. */
  highlight?: string;
  active?: boolean;
  onOpen: () => void;
};

export type VSessionSearchDialogLabels = {
  searchPlaceholder: string;
  emptyTitle: string;
  emptyHint?: string;
  loadMore: string;
  loadingMore: string;
  errorTitle?: string;
  retry?: string;
  resultSummary?: (loaded: number, total: number) => string;
  hint: string;
};

export type VSessionSearchDialogProps = {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  /** Controlled query: the mounting surface debounces and owns the request. */
  query: string;
  onQueryChange: (query: string) => void;
  /** Optional filter controls (agent / team scopes) rendered under the input. */
  filters?: React.ReactNode;
  items: VSessionSearchDialogItem[];
  loading?: boolean;
  /** Request failure; loaded results remain available for pagination errors. */
  error?: string;
  onRetry?: () => void;
  retrying?: boolean;
  hasMore?: boolean;
  loadingMore?: boolean;
  onLoadMore?: () => void;
  /** Total server-side estimate; enables a "loaded N of M" summary line. */
  totalEstimate?: number;
  labels: VSessionSearchDialogLabels;
  className?: string;
  "data-vui"?: string;
};

/**
 * Highlights needle occurrences inside one text run without mangling case.
 * Returns the text unchanged when the needle is empty.
 */
function HighlightedText({ text, needle }: { text: string; needle: string }) {
  const normalized = needle.trim().toLowerCase();
  if (!normalized || !text) {
    return <>{text}</>;
  }
  const parts: React.ReactNode[] = [];
  let cursor = 0;
  let key = 0;
  let index = text.toLowerCase().indexOf(normalized);
  while (index >= 0) {
    if (index > cursor) {
      parts.push(text.slice(cursor, index));
    }
    parts.push(
      <mark
        key={key += 1}
        className="rounded-sm bg-[var(--vui-surface-inset)] px-0 text-inherit"
      >
        {text.slice(index, index + normalized.length)}
      </mark>,
    );
    cursor = index + normalized.length;
    index = text.toLowerCase().indexOf(normalized, cursor);
  }
  if (cursor < text.length) {
    parts.push(text.slice(cursor));
  }
  return <>{parts}</>;
}

/**
 * Server-paginated session search surface ("all sessions" directory). Unlike
 * VCommandPalette — which filters a fully client-provided item list in memory —
 * this surface renders paged results the mounting surface fetched from the
 * session query API, so paging, loading and totals are explicit props. The
 * component stays data-driven: it never fetches, filters remotely, or owns the
 * consequence of opening a session.
 */
export function VSessionSearchDialog({
  open,
  onOpenChange,
  query,
  onQueryChange,
  filters,
  items,
  loading = false,
  error,
  onRetry,
  retrying = false,
  hasMore = false,
  loadingMore = false,
  onLoadMore,
  totalEstimate,
  labels,
  className,
  "data-vui": dataVui = "session-search-dialog",
}: VSessionSearchDialogProps) {
  const [activeId, setActiveId] = useState<string>();
  const activeIndex = Math.max(0, items.findIndex(item => item.id === activeId));
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement | null>(null);

  // Radix owns role="dialog" and the modal focus trap, but does not emit
  // aria-modal itself; mark the rendered dialog node as soon as it mounts
  // (the portal subtree mounts after the first render).
  const markDialogRef = useCallback((node: HTMLDivElement | null) => {
    node?.closest<HTMLElement>('[role="dialog"]')?.setAttribute("aria-modal", "true");
  }, []);

  useEffect(() => {
    setActiveId(undefined);
  }, [query, open]);

  useEffect(() => {
    listRef.current
      ?.querySelector<HTMLElement>(`[data-index="${activeIndex}"]`)
      ?.scrollIntoView({ block: "nearest" });
  }, [activeIndex]);

  // Retry and load-more can disappear as soon as their response arrives.
  const continueSearch = (action?: () => void) => {
    inputRef.current?.focus({ preventScroll: true });
    action?.();
  };

  const openItem = (item: VSessionSearchDialogItem) => {
    onOpenChange(false);
    item.onOpen();
  };

  const onKeyDown = (event: React.KeyboardEvent) => {
    if (event.defaultPrevented || event.nativeEvent.isComposing || event.keyCode === 229 || !(event.target instanceof Element)) return;
    const result = event.target.closest<HTMLButtonElement>("button[data-index]");
    const fromSearch = event.target.matches('input[type="search"]');
    // Filters and pagination own their keyboard behavior.
    if (!result && !fromSearch) return;
    if (event.key === "ArrowDown") {
      event.preventDefault();
      const current = result ? Number(result.dataset.index) : activeIndex;
      const next = Math.min(current + 1, Math.max(0, items.length - 1));
      setActiveId(items[next]?.id);
      if (result) listRef.current?.querySelector<HTMLButtonElement>(`[data-index="${next}"]`)?.focus();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      const current = result ? Number(result.dataset.index) : activeIndex;
      const next = Math.max(current - 1, 0);
      setActiveId(items[next]?.id);
      if (result) listRef.current?.querySelector<HTMLButtonElement>(`[data-index="${next}"]`)?.focus();
    } else if (event.key === "Enter") {
      // Tab-focused results and pagination retain their native button action.
      // Only Enter from the search field opens the highlighted result.
      if (event.target instanceof Element && event.target.closest("button")) return;
      event.preventDefault();
      const item = items[activeIndex];
      if (item) openItem(item);
    }
  };

  // Never show fewer total results than rows already loaded: server totals can
  // lag the merged directory page (e.g. Agent-direct stubs) or arrive as 0 on
  // a trailing empty page.
  const summary = labels.resultSummary && typeof totalEstimate === "number"
    ? labels.resultSummary(items.length, Math.max(totalEstimate, items.length))
    : "";

  return (
    <VDialog
      open={open}
      onOpenChange={onOpenChange}
      title={labels.searchPlaceholder}
      description={null}
      size="md"
      className={cn("w-[min(640px,92vw)]", className)}
      data-vui={dataVui}
    >
      <div ref={markDialogRef} className="flex min-h-0 flex-col" onKeyDown={onKeyDown} data-testid="vui-session-search-dialog">
        <VInput
          ref={inputRef}
          type="search"
          value={query}
          onChange={(event) => onQueryChange(event.currentTarget.value)}
          placeholder={labels.searchPlaceholder}
          aria-label={labels.searchPlaceholder}
          autoFocus
        />
        {filters ? <div className="mt-2 flex flex-wrap items-center gap-2">{filters}</div> : null}
        <div ref={listRef} className="mt-2 max-h-[52vh] overflow-y-auto">
          {items.length === 0 ? (
            loading ? (
              <VStateSurface tone="loading" title={labels.loadingMore} />
            ) : error ? null : (
              <VStateSurface tone="empty" title={labels.emptyTitle}>
                {labels.emptyHint}
              </VStateSurface>
            )
          ) : (
            items.map((item, index) => {
              const active = index === activeIndex;
              return (
                <VNativeButton
                  key={item.id}
                  type="button"
                  data-index={index}
                  data-active={active ? "true" : "false"}
                  aria-pressed={item.active ? "true" : "false"}
                  className={
                    "mt-0.5 grid w-full gap-0.5 rounded-vui-panel border border-transparent px-3 py-2 text-left " +
                    "data-[active=true]:border-vui-border-subtle data-[active=true]:bg-[var(--vui-selection-bg)]"
                  }
                  tabIndex={active ? 0 : -1}
                  onMouseMove={() => setActiveId(item.id)}
                  onFocus={() => setActiveId(item.id)}
                  onClick={() => openItem(item)}
                >
                  <span className="break-words text-vui-xs font-medium text-vui-fg-primary [overflow-wrap:anywhere]">
                    <HighlightedText text={item.title} needle={item.highlight ?? ""} />
                  </span>
                  {item.detail ? (
                    <span className="truncate [font-size:var(--vui-font-2xs)] text-[var(--fg-secondary)]">
                      <HighlightedText text={item.detail} needle={item.highlight ?? ""} />
                    </span>
                  ) : null}
                  {item.meta ? (
                    <span className="truncate [font-size:var(--vui-font-2xs)] text-[var(--fg-secondary)]">
                      {item.meta}
                    </span>
                  ) : null}
                </VNativeButton>
              );
            })
          )}
        </div>
        {error && !loading ? (
          <VStateSurface
            tone="error"
            density="compact"
            role="alert"
            title={labels.errorTitle ?? "Search failed"}
            className="mt-2"
            actions={onRetry ? (
              <VButton onClick={() => continueSearch(onRetry)} isPending={retrying}>
                {labels.retry ?? "Retry"}
              </VButton>
            ) : undefined}
          >
            {error}
          </VStateSurface>
        ) : null}
        <div className="mt-2 flex items-center justify-between gap-2 border-t border-[var(--vui-border-subtle)] pt-2">
          <span className="[font-size:var(--vui-font-2xs)] text-[var(--fg-secondary)]">
            {summary || labels.hint}
          </span>
          {hasMore && !error ? (
            <VNativeButton
              type="button"
              className="rounded-[var(--vui-radius-control)] px-2 py-1 [font-size:var(--vui-font-2xs)] hover:bg-[var(--vui-surface-inset)]"
              disabled={loadingMore}
              onClick={() => continueSearch(onLoadMore)}
            >
              {loadingMore ? labels.loadingMore : labels.loadMore}
            </VNativeButton>
          ) : summary ? (
            <span className="[font-size:var(--vui-font-2xs)] text-[var(--fg-secondary)]">{labels.hint}</span>
          ) : null}
        </div>
      </div>
    </VDialog>
  );
}
