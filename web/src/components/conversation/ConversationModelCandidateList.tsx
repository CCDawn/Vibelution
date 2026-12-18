import { Check, ChevronDown, ChevronRight, CircleAlert, Search, X } from "lucide-react";
import {
  type CSSProperties,
  type KeyboardEvent,
  type ReactNode,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";

import { VButton, VNativeInput, VStateSurface } from "../vui";
import styles from "./ConversationModelCandidateList.styles";

/** One model row, already mapped from the host's own choice DTO. */
export type ConversationModelCandidateRow = {
  /** Stable identity inside the menu (modelRef or modelId). */
  key: string;
  label: string;
  /** Full identity kept as the row tooltip. */
  title?: string;
  /** Localized reason; non-empty marks the row disabled and prints the why. */
  reason?: string;
  /** Machine-readable reason code for host contracts (optional). */
  reasonCode?: string;
  /** Right-aligned action copy such as "添加"; empty for selectable rows. */
  action?: string;
  pending?: boolean;
  /** Compact appearance: provider monogram badge for cross-provider rows. */
  badge?: string;
  /** Compact appearance: token color (CSS value such as `var(--accent-cool)`). */
  accent?: string;
  /** Compact appearance: secondary provider label beside a badged row. */
  meta?: string;
};

export type ConversationModelCandidateGroupPresentation = "provider" | "section";

export type ConversationModelCandidateGroup = {
  groupKey: string;
  groupLabel: string;
  items: ConversationModelCandidateRow[];
  /** Compact appearance: provider monogram badge. */
  badge?: string;
  /** Compact appearance: token color (CSS value such as `var(--accent-cool)`). */
  accent?: string;
  /**
   * `provider` (default) is a collapsible disclosure group. `section` is a
   * static small heading (for example "最近使用") that is always expanded and
   * cannot be folded.
   */
  presentation?: ConversationModelCandidateGroupPresentation;
};

export type ConversationModelCandidateListAppearance = "default" | "compact";

/** Optional standalone row above the groups (Agent "Default" binding). */
export type ConversationModelCandidateLeadingOption = {
  label: string;
  selected: boolean;
  onSelect: () => void;
};

function isSectionModelCandidateGroup(
  group: Pick<ConversationModelCandidateGroup, "presentation">,
): boolean {
  return group.presentation === "section";
}

function badgeAccentStyle(accent: string | undefined): CSSProperties | undefined {
  if (!accent) return undefined;
  return {
    color: accent,
    backgroundColor: `color-mix(in srgb, ${accent} 13%, transparent)`,
    borderColor: `color-mix(in srgb, ${accent} 24%, transparent)`,
  };
}

/**
 * Which provider groups are open for a given query. Plain search expands every
 * group except the ones the operator collapsed; a non-empty query inverts the
 * ownership so folding a group during search never outlives the query.
 * Static section groups stay expanded regardless of search or folding.
 */
export function expandedModelCandidateGroupKeys(
  groups: readonly ConversationModelCandidateGroup[],
  query: string,
  manuallyExpandedGroupKeys: ReadonlySet<string>,
  searchCollapsedGroupKeys: ReadonlySet<string>,
): Set<string> {
  const searching = Boolean(query.trim());
  return new Set(
    groups
      .filter((group) => isSectionModelCandidateGroup(group)
        || (searching
          ? !searchCollapsedGroupKeys.has(group.groupKey)
          : manuallyExpandedGroupKeys.has(group.groupKey)))
      .map((group) => group.groupKey),
  );
}

export type ConversationModelCandidateListProps = {
  lang: "zh" | "en";
  /** Groups already filtered by the host's own search semantics. */
  groups: readonly ConversationModelCandidateGroup[];
  selectedKey: string;
  disabled?: boolean;
  /** Search text is host-owned: the host re-filters and re-groups per keystroke. */
  query: string;
  onQueryChange: (query: string) => void;
  /** Groups expanded on mount (normally the selected row's provider). */
  defaultExpandedGroupKeys?: readonly string[];
  leadingOption?: ConversationModelCandidateLeadingOption;
  onSelect: (key: string) => void;
  /** Accessible name of the whole list. */
  listLabel: string;
  searchLabel?: string;
  /**
   * Visual layout. `default` keeps the Agent slot picker; `compact` adds the
   * Launcher provider-picker layout (fixed search header, compact rows,
   * section headings). Defaults to `default`.
   */
  appearance?: ConversationModelCandidateListAppearance;
  searchPlaceholder?: string;
  emptyLabel?: string;
  emptyDescription?: ReactNode;
  emptyAction?: ReactNode;
  statusNotice?: ReactNode;
  "data-testid"?: string;
};

function providerModelCount(lang: "zh" | "en", count: number) {
  return lang === "zh" ? `${count} 个模型` : `${count} models`;
}

/**
 * Shared provider-grouped model menu: search, disclosure groups, disabled
 * reasons, selected check and keyboard traversal. Hosts own the trigger, the
 * popover shell and the actual model action (pin/switch).
 */
export function ConversationModelCandidateList({
  lang,
  groups,
  selectedKey,
  disabled = false,
  query,
  onQueryChange,
  defaultExpandedGroupKeys,
  leadingOption,
  onSelect,
  listLabel,
  searchLabel,
  appearance = "default",
  searchPlaceholder,
  emptyLabel,
  emptyDescription,
  emptyAction,
  statusNotice,
  "data-testid": dataTestId,
}: ConversationModelCandidateListProps) {
  const compact = appearance === "compact";
  const searchRef = useRef<HTMLInputElement | null>(null);
  const optionRefs = useRef(new Map<string, HTMLButtonElement>());
  const [activeKey, setActiveKey] = useState("");
  const [manuallyExpandedGroupKeys, setManuallyExpandedGroupKeys] = useState<Set<string>>(
    () => new Set(defaultExpandedGroupKeys ?? []),
  );
  const [searchCollapsedGroupKeys, setSearchCollapsedGroupKeys] = useState<Set<string>>(
    () => new Set(),
  );

  const expandedGroupKeys = useMemo(
    () => expandedModelCandidateGroupKeys(
      groups,
      query,
      manuallyExpandedGroupKeys,
      searchCollapsedGroupKeys,
    ),
    [groups, manuallyExpandedGroupKeys, query, searchCollapsedGroupKeys],
  );

  const enabledKeys = useMemo(
    () => groups
      .filter((group) => expandedGroupKeys.has(group.groupKey))
      .flatMap((group) => group.items)
      .filter((row) => !row.reason && !disabled)
      .map((row) => row.key),
    [disabled, expandedGroupKeys, groups],
  );

  useEffect(() => {
    setActiveKey((current) => (enabledKeys.includes(current) ? current : enabledKeys[0] ?? ""));
  }, [enabledKeys]);

  useEffect(() => {
    requestAnimationFrame(() => searchRef.current?.focus());
  }, []);

  function moveActive(delta: number) {
    if (!enabledKeys.length) return;
    const currentIndex = enabledKeys.indexOf(activeKey);
    const nextIndex = currentIndex < 0
      ? 0
      : (currentIndex + delta + enabledKeys.length) % enabledKeys.length;
    const nextKey = enabledKeys[nextIndex]!;
    setActiveKey(nextKey);
    requestAnimationFrame(() => optionRefs.current.get(nextKey)?.focus());
  }

  function focusEdge(edge: "first" | "last") {
    const nextKey = edge === "first" ? enabledKeys[0] : enabledKeys.at(-1);
    if (!nextKey) return;
    setActiveKey(nextKey);
    requestAnimationFrame(() => optionRefs.current.get(nextKey)?.focus());
  }

  function toggleGroup(groupKey: string) {
    const update = (current: Set<string>) => {
      const next = new Set(current);
      if (next.has(groupKey)) next.delete(groupKey);
      else next.add(groupKey);
      return next;
    };
    if (query.trim()) {
      setSearchCollapsedGroupKeys(update);
      return;
    }
    setManuallyExpandedGroupKeys(update);
  }

  function clearSearch() {
    onQueryChange("");
    requestAnimationFrame(() => searchRef.current?.focus());
  }

  function handlePanelKeyDown(event: KeyboardEvent) {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      moveActive(event.key === "ArrowDown" ? 1 : -1);
      return;
    }
    if (event.key === "Home" || event.key === "End") {
      event.preventDefault();
      focusEdge(event.key === "Home" ? "first" : "last");
    }
  }

  const resolvedSearchLabel = searchLabel ?? (lang === "zh" ? "搜索模型" : "Search models");
  const resolvedSearchPlaceholder = searchPlaceholder ?? resolvedSearchLabel;
  const showSearch = !compact || groups.length > 0 || Boolean(query);
  const resolvedEmptyLabel = emptyLabel ?? (lang === "zh" ? "没有匹配的模型" : "No matching models");

  return (
    <div
      className={compact ? styles.compactRoot : styles.root}
      data-testid={dataTestId}
      data-vui="conversation-model-candidate-list"
      data-appearance={appearance}
    >
      {showSearch ? (
        compact ? (
          <div className={styles.compactSearchHeader}>
            <div className={styles.compactSearchWrap}>
              <Search size={14} aria-hidden="true" className={styles.compactSearchIcon} />
              <VNativeInput
                ref={searchRef}
                className={styles.compactSearch}
                value={query}
                aria-label={resolvedSearchLabel}
                placeholder={resolvedSearchPlaceholder}
                onChange={(event) => onQueryChange(event.target.value)}
              />
              {query ? (
                <VButton
                  type="button"
                  variant="ghost"
                  isIconOnly
                  icon={<X size={13} aria-hidden="true" />}
                  aria-label={lang === "zh" ? "清除搜索" : "Clear search"}
                  className={styles.compactSearchClear}
                  onPress={clearSearch}
                />
              ) : null}
            </div>
          </div>
        ) : (
          <VNativeInput
            ref={searchRef}
            className={styles.search}
            value={query}
            aria-label={resolvedSearchLabel}
            placeholder={resolvedSearchPlaceholder}
            onChange={(event) => onQueryChange(event.target.value)}
          />
        )
      ) : null}
      <div
        className={compact ? styles.compactList : styles.list}
        aria-label={listLabel}
        onKeyDown={handlePanelKeyDown}
      >
        {compact && statusNotice ? (
          <div className={styles.compactStatus}>{statusNotice}</div>
        ) : null}
        {leadingOption ? (
          <VButton
            type="button"
            contentLayout="plain"
            className={`${styles.option} ${leadingOption.selected ? styles.optionSelected : ""}`}
            isDisabled={disabled}
            aria-selected={leadingOption.selected}
            role="option"
            onPress={leadingOption.onSelect}
          >
            <span className={styles.optionCopy}>
              <span className={styles.optionTitle}>
                <span>{leadingOption.label}</span>
                {leadingOption.selected
                  ? <Check className={styles.check} size={14} aria-hidden="true" />
                  : null}
              </span>
            </span>
          </VButton>
        ) : null}
        {groups.map((group, groupIndex) => {
          const sectionGroup = isSectionModelCandidateGroup(group);
          const groupExpanded = expandedGroupKeys.has(group.groupKey);
          const groupPanelId = `conversation-model-group-${groupIndex}-${group.groupKey.replace(/[^a-zA-Z0-9_-]/g, "-")}`;
          return (
            <section
              key={group.groupKey}
              className={compact
                ? `${styles.compactGroup} ${sectionGroup ? styles.compactSection : ""}`
                : styles.group}
              aria-label={group.groupLabel}
              data-presentation={group.presentation ?? "provider"}
            >
              {sectionGroup ? (
                <div className={styles.compactSectionLabel}>{group.groupLabel}</div>
              ) : (
                <VButton
                  type="button"
                  contentLayout="plain"
                  className={compact ? styles.compactGroupHeader : styles.groupHeader}
                  aria-expanded={groupExpanded}
                  aria-controls={groupPanelId}
                  onPress={() => toggleGroup(group.groupKey)}
                >
                  {compact ? (
                    <>
                      <span className={styles.compactGroupTitle}>
                        {group.badge ? (
                          <span
                            className={styles.badge}
                            aria-hidden="true"
                            style={badgeAccentStyle(group.accent)}
                          >
                            {group.badge}
                          </span>
                        ) : null}
                        <span className={styles.compactGroupLabel}>{group.groupLabel}</span>
                      </span>
                      <span className={styles.compactGroupMeta}>
                        <span className={styles.groupCount}>
                          {providerModelCount(lang, group.items.length)}
                        </span>
                        <ChevronDown
                          size={14}
                          aria-hidden="true"
                          className={`${styles.compactGroupChevron} ${groupExpanded ? "" : styles.groupChevronCollapsed}`}
                        />
                      </span>
                    </>
                  ) : (
                    <>
                      <span className={styles.groupTitle}>
                        {groupExpanded
                          ? <ChevronDown className={styles.groupChevron} size={14} aria-hidden="true" />
                          : <ChevronRight className={styles.groupChevron} size={14} aria-hidden="true" />}
                        <span>{group.groupLabel}</span>
                      </span>
                      <span className={styles.groupCount}>{providerModelCount(lang, group.items.length)}</span>
                    </>
                  )}
                </VButton>
              )}
              <div
                id={groupPanelId}
                className={compact ? styles.compactGroupItems : styles.groupItems}
                role="listbox"
                aria-label={`${group.groupLabel} ${listLabel}`}
                hidden={!groupExpanded}
              >
                {group.items.map((row) => {
                  const selectedRow = row.key === selectedKey;
                  const rowDisabled = disabled || Boolean(row.reason);
                  const actionText = row.pending
                    ? (lang === "zh" ? "处理中…" : "Pending…")
                    : row.action ?? "";
                  const rowCompactClass = [
                    styles.optionCompact,
                    row.badge ? styles.optionCompactRecentCols : styles.optionCompactCols,
                    row.reason ? styles.optionCompactAutoHeight : styles.optionCompactFixedHeight,
                    row.badge
                      ? styles.optionCompactHover
                      : selectedRow
                        ? styles.optionCompactSelected
                        : styles.optionCompactHover,
                    row.badge
                      ? ""
                      : selectedRow
                        ? styles.optionCompactSelectedDisabled
                        : styles.optionCompactDisabledFade,
                  ].filter(Boolean).join(" ");
                  return (
                    <VButton
                      key={row.key}
                      ref={(node) => {
                        if (node) optionRefs.current.set(row.key, node);
                        else optionRefs.current.delete(row.key);
                      }}
                      type="button"
                      contentLayout="plain"
                      role="option"
                      className={appearance === "compact" ? rowCompactClass : `${styles.option} ${selectedRow ? styles.optionSelected : ""} ${row.reason ? styles.optionDisabled : ""}`}
                      isDisabled={rowDisabled}
                      aria-selected={selectedRow}
                      data-reason-code={row.reasonCode || undefined}
                      title={row.title ?? row.label}
                      onFocus={() => setActiveKey(row.key)}
                      onPress={() => {
                        if (rowDisabled) return;
                        onSelect(row.key);
                      }}
                    >
                      {compact ? (
                        row.badge ? (
                          <>
                            <span
                              className={styles.badge}
                              aria-hidden="true"
                              style={badgeAccentStyle(row.accent)}
                            >
                              {row.badge}
                            </span>
                            <span className={`${styles.optionCompactLabel} ${selectedRow ? styles.optionCompactLabelSelected : ""}`}>
                              {row.label}
                            </span>
                            <span className={styles.optionCompactMeta}>
                              {row.meta ?? actionText}
                            </span>
                            {row.reason ? (
                              <span className={styles.optionCompactReasonRecent}>{row.reason}</span>
                            ) : null}
                          </>
                        ) : (
                          <>
                            <span className={`${styles.optionCompactLabel} ${selectedRow ? styles.optionCompactLabelSelected : ""}`}>
                              {row.label}
                            </span>
                            <span className={styles.optionCompactCheck}>
                              {selectedRow ? <Check className={styles.check} size={15} aria-hidden="true" /> : null}
                            </span>
                            {row.reason ? (
                              <span className={styles.optionCompactReason}>{row.reason}</span>
                            ) : null}
                          </>
                        )
                      ) : (
                        <>
                          <span className={styles.optionCopy}>
                            <span className={styles.optionTitle}>
                              <span>{row.label}</span>
                              {selectedRow ? <Check className={styles.check} size={14} aria-hidden="true" /> : null}
                            </span>
                          </span>
                          <span className={styles.action}>{actionText}</span>
                          {row.reason ? <span className={styles.reason}>{row.reason}</span> : null}
                        </>
                      )}
                    </VButton>
                  );
                })}
              </div>
            </section>
          );
        })}
        {!groups.length ? (
          compact ? (
            <div className={styles.compactEmptyWrap}>
              <VStateSurface
                tone="empty"
                density="compact"
                icon={query.trim()
                  ? <Search size={12} aria-hidden="true" />
                  : <CircleAlert size={12} aria-hidden="true" />}
                title={resolvedEmptyLabel}
                className={styles.compactEmptyState}
                actions={emptyAction ? (
                  <span
                    className={styles.compactEmptyActionWrap}
                    onClickCapture={() => requestAnimationFrame(() => searchRef.current?.focus())}
                  >
                    {emptyAction}
                  </span>
                ) : undefined}
              >
                {emptyDescription}
              </VStateSurface>
            </div>
          ) : (
            <VStateSurface tone="empty" title={resolvedEmptyLabel} />
          )
        ) : null}
      </div>
    </div>
  );
}
