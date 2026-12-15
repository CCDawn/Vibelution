import { CheckSquare, Square } from "lucide-react";
import { type ReactNode, useLayoutEffect, useRef } from "react";

import { VNativeButton, VNativeInput, VTooltip } from "../../index";

export type AgentDenseRow = {
  id: string;
  name: string;
  roleLabel: ReactNode;
  roleTone: string;
  avatarUrl?: string;
  avatarInitials: string;
  modelLabel: ReactNode;
  modelDetail?: string;
  promptLabel: ReactNode;
  runtimeLabel: ReactNode;
  runtimeTone: string;
  modes: ReactNode[];
  issueLabel: ReactNode;
  issueTone: string;
  issueSummary?: string;
  active: boolean;
  bulkSelected: boolean;
  selectLabel: string;
};

export type AgentDenseColumn = {
  id: string;
  label: ReactNode;
  description?: string;
  count: number;
  rows: AgentDenseRow[];
};

export type AgentDenseListColumnLabels = {
  agent: ReactNode;
  model: ReactNode;
  prompt: ReactNode;
  runtime: ReactNode;
  modes: ReactNode;
  reminders: ReactNode;
};

export type AgentDenseListProps = {
  columns: AgentDenseColumn[];
  columnLabels: AgentDenseListColumnLabels;
  bulkSelectionVisible?: boolean;
  onSelectRow: (rowId: string, event: React.MouseEvent<HTMLButtonElement>) => void;
  onToggleBulk: (rowId: string, checked: boolean, shiftKey: boolean) => void;
};

const PILL_BASE =
  "inline-flex items-center justify-center min-h-[22px] px-2 border rounded-full [font-size:var(--vui-font-xs)] font-bold not-italic whitespace-nowrap";

const ROLE_TAG_BASE =
  "inline-flex min-h-[18px] max-w-full items-center justify-self-start overflow-hidden text-ellipsis whitespace-nowrap px-0.5 [font-size:var(--vui-font-xs)] font-normal not-italic leading-tight text-[var(--fg-secondary)]";

const AVATAR =
  "grid place-items-center shrink-0 w-[30px] h-[30px] rounded-full overflow-hidden text-[var(--fg-primary)] bg-[var(--vui-control-muted)] [font-family:var(--font-display)] font-extrabold text-vui-micro-11";

function issueToneClass(tone: string): string {
  if (tone === "ok") {
    return "border-[var(--vui-border-subtle)] bg-[var(--vui-control-muted)] text-[var(--fg-secondary)]";
  }
  if (tone === "warning") {
    return "border-[color-mix(in_srgb,var(--accent-warm)_30%,transparent)] bg-[color-mix(in_srgb,var(--accent-warm)_10%,transparent)] text-[var(--accent-warm-2)]";
  }
  if (tone === "info") {
    return "border-[var(--vui-border-subtle)] bg-[var(--vui-control-muted)] text-[var(--fg-secondary)]";
  }
  if (tone === "blocking") {
    return "border-[color-mix(in_srgb,var(--state-error)_34%,transparent)] bg-[color-mix(in_srgb,var(--state-error)_10%,transparent)] text-[var(--state-error)]";
  }
  return "border-[color-mix(in_srgb,var(--fg-tertiary)_24%,transparent)] bg-[color-mix(in_srgb,var(--fg-tertiary)_8%,transparent)] text-[var(--fg-secondary)]";
}

function normalizedAgentIdentity(value: string) {
  return value.trim().replace(/\s+agent$/i, "").trim().toLowerCase();
}

function shouldShowRoleLabel(name: string, roleLabel: ReactNode) {
  if (typeof roleLabel !== "string") {
    return true;
  }
  const normalizedName = normalizedAgentIdentity(name);
  const normalizedRole = normalizedAgentIdentity(roleLabel);
  return !normalizedName || normalizedName !== normalizedRole;
}

function AgentRow({
  row,
  bulkSelectionVisible,
  onSelectRow,
  onToggleBulk,
}: {
  row: AgentDenseRow;
  bulkSelectionVisible: boolean;
  onSelectRow: AgentDenseListProps["onSelectRow"];
  onToggleBulk: AgentDenseListProps["onToggleBulk"];
}) {
  const rowRef = useRef<HTMLDivElement>(null);
  // Reveal a restored selection or a row regrouped when runtime details arrive.
  // Background refreshes with the same selection must not reset manual scrolling.
  useLayoutEffect(() => {
    if (row.active) rowRef.current?.scrollIntoView?.({ block: "nearest", inline: "nearest" });
  }, [row.active, row.id]);

  const rowTooltip = (
    <span className="grid gap-1">
      <span>{row.modelLabel}</span>
      {row.modelDetail ? <span>{row.modelDetail}</span> : null}
      <span>{row.promptLabel}</span>
      {row.modes.length ? <span>{row.modes}</span> : null}
      {row.issueSummary ? <span>{row.issueSummary}</span> : null}
    </span>
  );
  const rowClass = [
    "w-full min-h-[46px] px-2 py-1.5 border rounded-lg text-[var(--fg-primary)] min-w-0 grid items-center gap-1.5",
    bulkSelectionVisible ? "grid-cols-[28px_minmax(0,1fr)]" : "grid-cols-[minmax(0,1fr)]",
    "transition-colors duration-150 focus-within:shadow-[var(--vui-shadow-focus)]",
    row.active
      ? "border-transparent bg-[var(--vui-selection-bg)]"
      : row.bulkSelected
        ? "border-vui-border-subtle bg-vui-control-muted"
        : "border-transparent bg-transparent hover:bg-vui-surface-row-hover",
  ]
    .filter(Boolean)
    .join(" ");

  const selectionControl = (
    <label
      className="relative grid place-items-center w-[28px] h-[36px] rounded-[var(--radius-control)] text-[var(--fg-secondary)] cursor-pointer hover:bg-[color-mix(in_srgb,var(--fg-tertiary)_8%,transparent)] hover:text-[var(--accent-warm-2)]"
    >
      <VNativeInput
        type="checkbox"
        checked={row.bulkSelected}
        aria-label={row.selectLabel}
        className="absolute !w-px !h-px opacity-0 pointer-events-none"
        onChange={(event) =>
          onToggleBulk(
            row.id,
            event.target.checked,
            Boolean((event.nativeEvent as globalThis.MouseEvent).shiftKey),
          )
        }
      />
      {row.bulkSelected ? <CheckSquare size={15} /> : <Square size={15} />}
    </label>
  );

  const showIssue = row.issueTone !== "ok";
  const showRole = shouldShowRoleLabel(row.name, row.roleLabel);
  const agentCard = (
    <VNativeButton
      type="button"
      data-vui="agent-row"
      aria-pressed={row.active}
      className="grid w-full min-w-0 grid-cols-[minmax(0,1fr)] items-center border-0 bg-transparent p-0 text-left text-[var(--fg-primary)]"
      onClick={(event) => onSelectRow(row.id, event)}
    >
      <span className="grid grid-cols-[30px_minmax(0,1fr)] items-center gap-2 min-w-0 overflow-hidden text-ellipsis">
        <span className={AVATAR} aria-hidden="true">
          {row.avatarUrl ? (
            <img src={row.avatarUrl} alt="" className="block w-full h-full rounded-[inherit] object-cover" />
          ) : (
            row.avatarInitials
          )}
        </span>
        <span className="grid min-w-0 gap-1">
          <span className="flex min-w-0 items-center gap-1.5">
            <strong className="min-w-0 truncate text-vui-xs font-semibold text-vui-fg-primary">
              {row.name}
            </strong>
            {showIssue ? (
              <em className={[PILL_BASE, issueToneClass(row.issueTone)].join(" ")}>{row.issueLabel}</em>
            ) : null}
          </span>
          {showRole ? <em data-tone={row.roleTone} className={ROLE_TAG_BASE}>{row.roleLabel}</em> : null}
        </span>
      </span>
    </VNativeButton>
  );

  return (
    <div ref={rowRef} className={rowClass}>
      {bulkSelectionVisible ? <VTooltip content={row.selectLabel}>{selectionControl}</VTooltip> : null}
      <VTooltip content={rowTooltip} width="wide">{agentCard}</VTooltip>
    </div>
  );
}

export function AgentDenseList({
  columns,
  columnLabels,
  bulkSelectionVisible = false,
  onSelectRow,
  onToggleBulk,
}: AgentDenseListProps) {
  // Card rows carry their own visible hierarchy; keep the shared label contract for callers.
  void columnLabels;

  return (
    <div data-vui-product="agent-dense-list" className="grid content-start gap-2 min-h-0 overflow-auto pr-1">
      {columns.map((column, index) => (
        <section
          key={column.id}
          aria-label={typeof column.label === "string" ? column.label : undefined}
          className={[
            "grid content-start gap-1.5 min-w-0",
            index === 0
              ? ""
              : "pt-2 border-t border-[color-mix(in_srgb,var(--border-soft)_76%,transparent)]",
          ]
            .filter(Boolean)
            .join(" ")}
        >
          <div className="grid grid-cols-[minmax(0,1fr)_auto] items-center gap-2 min-w-0 px-1 pb-0.5">
            <div className="flex items-center gap-1.5 min-w-0" title={column.description}>
              <strong className="min-w-0 overflow-hidden text-ellipsis whitespace-nowrap text-[var(--fg-primary)] text-vui-micro-13 font-extrabold">
                {column.label}
              </strong>
            </div>
            <em className="inline-flex min-h-5 min-w-5 items-center justify-center rounded-[var(--radius-control)] bg-[var(--vui-control-muted)] px-1 text-vui-2xs font-extrabold not-italic text-[var(--fg-secondary)]">
              {column.count}
            </em>
          </div>
          <div className="grid content-start gap-1 min-h-0">
            {column.rows.map((row) => (
              <AgentRow
                key={row.id}
                row={row}
                bulkSelectionVisible={bulkSelectionVisible}
                onSelectRow={onSelectRow}
                onToggleBulk={onToggleBulk}
              />
            ))}
          </div>
        </section>
      ))}
    </div>
  );
}
