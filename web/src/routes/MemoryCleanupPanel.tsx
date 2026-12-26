import { CheckCircle2, Eye, Trash2, TriangleAlert } from "lucide-react";

import type { MemoryCleanupExecuteResponse, MemoryCleanupPreviewResponse } from "../api/types";
import { VButton, VMetricStrip, VNativeInput, VStateSurface, VTooltip } from "../components/vui";
import styles from "./MemoryCleanupPanel.styles";

export type MemoryCleanupTargetOptionView = {
  key: string;
  label: string;
  detail: string;
  risk: "critical" | "high" | "medium" | "low";
};

export type MemoryCleanupPanelCopy = {
  loading: string;
  missing: string;
  cleanupSelectedTargets: string;
  cleanupRows: string;
  cleanupHardDelete: string;
  cleanupFiles: string;
  cleanupVectorRecords: string;
  cleanupNoBackup: string;
  cleanupTargets: string;
  cleanupSelectTargets: string;
  cleanupNoTargets: string;
  cleanupPreview: string;
  cleanupCentralSourceBoundary: string;
  cleanupBytes: string;
  cleanupExecute: string;
  cleanupConfirmPhrase: string;
  cleanupConfirmPlaceholder: string;
  cleanupExecuteDone: string;
  cleanupFailed: string;
};

type MemoryCleanupFeedback = {
  tone: "idle" | "success" | "error";
  text: string;
};

type MemoryCleanupPanelProps = {
  lang?: "zh" | "en";
  copy: MemoryCleanupPanelCopy;
  targetOptions: MemoryCleanupTargetOptionView[];
  selectedTargetKeys: string[];
  selectedTargetCount: number;
  totalTargetCount: number;
  targetsLoading: boolean;
  report: MemoryCleanupPreviewResponse | MemoryCleanupExecuteResponse | null;
  execution: MemoryCleanupExecuteResponse | null;
  confirmationText: string;
  feedback: MemoryCleanupFeedback;
  previewPending: boolean;
  executePending: boolean;
  canExecute: boolean;
  formatByteCount: (value: number) => string;
  onToggleTarget: (targetKey: string) => void;
  onPreview: () => void;
  onExecute: () => void;
  onConfirmationTextChange: (value: string) => void;
};

function compactStatusLabel(status: string | undefined, zh: boolean) {
  switch (status) {
    case "compacted": return zh ? "已释放空间" : "Space reclaimed";
    case "failed": return zh ? "释放失败" : "Failed";
    case "skipped": return zh ? "已跳过" : "Skipped";
    default: return zh ? "可释放空间" : "Reclaimable";
  }
}

export function MemoryCleanupPanel({
  lang = "zh",
  copy,
  targetOptions,
  selectedTargetKeys,
  selectedTargetCount,
  totalTargetCount,
  targetsLoading,
  report,
  execution,
  confirmationText,
  feedback,
  previewPending,
  executePending,
  canExecute,
  formatByteCount,
  onToggleTarget,
  onPreview,
  onExecute,
  onConfirmationTextChange,
}: MemoryCleanupPanelProps) {
  const totals = report?.totals;
  const zh = lang === "zh";
  const compactKey = "sqlite_database_compact";
  const compact = selectedTargetKeys.includes(compactKey);
  const nothingToReclaim = compact && !execution && report?.totals.byteCount === 0;
  const executeLabel = compact ? (zh ? "释放空间" : "Reclaim space") : copy.cleanupExecute;
  const heading = compact ? (zh ? "仅释放闲置空间" : "Reclaim unused space") : copy.cleanupHardDelete;
  const warning = compact ? (zh ? "保留记忆内容，请在空闲时操作。" : "Keeps records intact. Run when idle.") : copy.cleanupNoBackup;
  const maintenance = targetOptions.filter((option) => option.key === compactKey);
  const removal = targetOptions.filter((option) => option.key !== compactKey);
  const actions = [
    { title: zh ? "释放空间" : "Storage maintenance", options: maintenance, blocked: !compact && selectedTargetCount > 0 },
    { title: zh ? "永久删除" : "Permanent deletion", options: removal, blocked: compact },
  ];

  return (
    <>
      <div className={styles.summaryGrid}>
        <VMetricStrip
          ariaLabel={copy.cleanupTargets}
          metrics={[
            { id: "targets", label: copy.cleanupSelectedTargets, value: selectedTargetCount, detail: String(totalTargetCount) },
            { id: "rows", label: copy.cleanupRows, value: totals?.rowCount ?? 0, detail: heading },
            { id: "files", label: copy.cleanupFiles, value: totals?.fileCount ?? 0, detail: formatByteCount(totals?.byteCount ?? 0) },
            { id: "vectors", label: copy.cleanupVectorRecords, value: totals?.vectorRecordCount ?? 0, detail: "RAG" },
          ]}
        />
      </div>

      <VTooltip content={warning} tone="warning" width="wide">
        <section
          className={styles.cleanupWarning}
          tabIndex={0}
          aria-label={`${heading} · ${warning}`}
        >
          <TriangleAlert size={16} />
          <strong>{selectedTargetCount ? heading : (zh ? "释放空间和永久删除需分别操作" : "Run storage maintenance and deletion separately")}</strong>
        </section>
      </VTooltip>

      <div className={styles.cleanupWorkspace}>
        <section className={styles.cleanupTargetPanel}>
          <div className={styles.panelHeader}>
            <div>
              <VTooltip content={copy.cleanupSelectTargets} width="wide">
                <h2 tabIndex={0} aria-label={`${copy.cleanupTargets} · ${copy.cleanupSelectTargets}`}>
                  {copy.cleanupTargets}
                </h2>
              </VTooltip>
            </div>
            <span className={styles.countPill}>{selectedTargetCount}</span>
          </div>
          {targetsLoading ? <VStateSurface tone="loading" title={copy.loading} skeletonLines={2} /> : null}
          {!targetsLoading && !targetOptions.length ? <VStateSurface tone="empty" title={copy.cleanupNoTargets} /> : null}
          <div className={styles.cleanupTargetList}>
            {actions.map(({ title, options, blocked }) => options.length ? (
              <div key={title}>
                <strong>{title}</strong>
                {blocked ? <p>{zh ? "取消已选项目后可切换。" : "Clear the current selection to switch."}</p> : null}
                {options.map((option) => {
                  const selected = selectedTargetKeys.includes(option.key);
                  return (
                    <label key={option.key} className={styles.cleanupTargetRow} data-selected={selected} data-risk={option.risk}>
                      <VNativeInput
                        type="checkbox"
                        checked={selected}
                        disabled={blocked}
                        onChange={() => onToggleTarget(option.key)}
                        aria-label={option.label}
                      />
                      <span>
                        <strong>{option.label}</strong>
                        <small>{option.detail}</small>
                      </span>
                    </label>
                  );
                })}
              </div>
            ) : null)}
          </div>
        </section>

        <section className={styles.cleanupPreviewPanel}>
          <div className={styles.panelHeader}>
            <div>
              <VTooltip content={copy.cleanupCentralSourceBoundary} width="wide">
                <h2 tabIndex={0} aria-label={`${copy.cleanupPreview} · ${copy.cleanupCentralSourceBoundary}`}>
                  {copy.cleanupPreview}
                </h2>
              </VTooltip>
            </div>
            <VButton
              type="button"
              className={styles.inlineActionButton}
              onClick={onPreview}
              isDisabled={!selectedTargetCount || previewPending}
 icon={<Eye size={15}/>}>
                {copy.cleanupPreview}
              </VButton>
          </div>
          {report ? (
            <>
              <div className={styles.cleanupStats}>
                <span>{copy.cleanupRows}: {report.totals.rowCount}</span>
                <span>{copy.cleanupFiles}: {report.totals.fileCount}</span>
                <span>{copy.cleanupBytes}: {formatByteCount(report.totals.byteCount)}</span>
                <span>{copy.cleanupVectorRecords}: {report.totals.vectorRecordCount}</span>
              </div>
              <div className={styles.cleanupPreviewList}>
                {report.targets.map((target) => (
                  <article key={target.targetKey} className={styles.cleanupPreviewItem}>
                    <header>
                      <strong>{target.targetType === compactKey ? (zh ? "回收数据库闲置空间" : "Reclaim unused database space") : target.label}</strong>
                      <span>{target.status === "preview" ? (zh ? "预览" : "Preview") : target.status}</span>
                    </header>
                    <div className={styles.cleanupPreviewCounts}>
                      <span>{copy.cleanupRows}: {target.counts.rowCount}</span>
                      <span>{copy.cleanupFiles}: {target.counts.fileCount}</span>
                      <span>{copy.cleanupVectorRecords}: {target.counts.vectorRecordCount}</span>
                    </div>
                    {target.targetType === compactKey ? <p className={styles.cleanupInlineWarning}>{warning}</p> : target.warnings.map((warning) => (
                      <p key={warning} className={styles.cleanupInlineWarning}>{warning}</p>
                    ))}
                    <div className={styles.cleanupPathList}>
                      {target.paths.map((path) => (
                        <span key={`${target.targetKey}:${path.path}:${path.action}`}>
                          <small>{path.kind === "database_compact"
                            ? compactStatusLabel(path.status, zh)
                            : <>{path.action}{path.status ? ` · ${path.status}` : ""}</>}</small>
                          <strong>{path.path}</strong>
                          <em>{path.kind === "database_compact" ? formatByteCount(path.byteCount) : path.rowCount ? `${path.rowCount} ${copy.cleanupRows}` : path.fileCount ? `${path.fileCount} ${copy.cleanupFiles}` : path.exists ? path.kind : copy.missing}</em>
                        </span>
                      ))}
                    </div>
                  </article>
                ))}
              </div>
            </>
          ) : (
            <VStateSurface tone="empty" title={selectedTargetCount
              ? (zh ? "点击“预览影响”，核对选中项目和影响范围。" : "Preview the impact to check the selected items.")
              : copy.cleanupSelectTargets} />
          )}
        </section>

        <section className={styles.cleanupExecutePanel}>
          <div className={styles.panelHeader}>
            <div>
              <h2>{executeLabel}</h2>
              {nothingToReclaim ? <p role="status">{zh ? "本次未检测到可释放的空间，无需确认。" : "No reclaimable space detected. No confirmation needed."}</p> : null}
              {!nothingToReclaim && compact && report?.hardDelete && report.confirmationPhrase ? (
                <p>{zh ? "当前服务使用旧版确认短语。请核对预览，确认仅回收闲置空间。" : "This server uses a legacy phrase. Verify that the preview only reclaims free space."}</p>
              ) : null}
              {!nothingToReclaim && report?.confirmationPhrase ? <p>{copy.cleanupConfirmPhrase}: {report.confirmationPhrase}</p> : null}
            </div>
            {!compact ? <Trash2 size={18} /> : null}
          </div>
          {!nothingToReclaim ? <label className={styles.cleanupConfirmField}>
            <span>{copy.cleanupConfirmPhrase}</span>
            <VNativeInput
              value={confirmationText}
              placeholder={report?.confirmationPhrase || copy.cleanupConfirmPhrase}
              onChange={(event) => onConfirmationTextChange(event.target.value)}
            />
          </label> : null}
          <VButton
            type="button"
            className={styles.cleanupExecuteButton}
            onClick={onExecute}
            isDisabled={nothingToReclaim || !canExecute || executePending}
            icon={compact ? undefined : <Trash2 size={15} />}>
            {executeLabel}
          </VButton>
          {feedback.tone !== "idle" ? (
            <p className={styles.cleanupFeedback} data-tone={feedback.tone}>{feedback.text}</p>
          ) : null}
          {execution ? (
            <div className={styles.cleanupExecutionSummary} data-outcome={execution.outcome}>
              {execution.outcome === "succeeded" ? <CheckCircle2 size={18} /> : <TriangleAlert size={18} />}
              <span>
                {execution.outcome === "succeeded"
                  ? copy.cleanupExecuteDone
                  : `${copy.cleanupFailed}: ${execution.outcome}`}
              </span>
              <strong>{execution.totals.targetCount}</strong>
            </div>
          ) : null}
        </section>
      </div>
    </>
  );
}
