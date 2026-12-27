import { LoaderCircle, ShieldCheck, Trash2 } from "lucide-react";

import type {
  LauncherMaintenancePlan,
  LauncherMaintenanceProfileId,
  LauncherMaintenanceSummary,
} from "../api/types";
import { PersistedHeightListShell } from "../components/layout/PersistedHeightListShell";
import { VButton, VStateSurface, VTabs } from "../components/vui";
import styles from "./LauncherProjectMaintenancePanel.styles";
import {
  LAUNCHER_CLEANUP_CONSOLE_HEIGHT_PANE,
  LAUNCHER_LIST_HEIGHT_LAYOUT_ID,
  LAUNCHER_NOISE_ITEM_GRID_HEIGHT_PANE,
} from "./launcherListHeights";

type LauncherProjectMaintenanceCopy = {
  maintenanceActiveWorkPolicy: string;
  maintenanceApply: string;
  maintenanceCleanStart: string;
  maintenanceEmptyItems: string;
  maintenanceEstimated: string;
  maintenanceFactoryRuntime: string;
  maintenanceHint: string;
  maintenanceLoading: string;
  maintenanceOwnerLauncher: string;
  maintenancePanelTitle: string;
  maintenancePlanEmpty: string;
  maintenancePlanMissingForProfile: string;
  maintenancePlanProfileMismatch: string;
  maintenanceSummaryUnavailable: string;
  maintenancePlanReady: string;
  maintenancePreview: string;
  maintenanceProfile: string;
  maintenanceTargets: string;
  maintenanceTitle: string;
};

type LauncherProjectMaintenancePanelProps = {
  copy: LauncherProjectMaintenanceCopy;
  summary?: LauncherMaintenanceSummary;
  maintenanceProfile: LauncherMaintenanceProfileId;
  plan: LauncherMaintenancePlan | null;
  loading: boolean;
  error: boolean;
  retryLabel: string;
  onRetry: () => void;
  previewPending: boolean;
  applyPending: boolean;
  onProfileChange: (profile: LauncherMaintenanceProfileId) => void;
  onPreview: () => void;
  onApply: () => void;
};

function normalizeMaintenanceProfileId(value: unknown): LauncherMaintenanceProfileId | null {
  const profileId = String(value || "").trim();
  if (profileId === "custom" || profileId === "clean_start" || profileId === "factory_runtime") {
    return profileId;
  }
  return null;
}

function formatBytes(size: number) {
  const value = Number.isFinite(size) ? Math.max(0, size) : 0;
  if (value < 1024) {
    return `${value} B`;
  }
  const units = ["KB", "MB", "GB", "TB"];
  let scaled = value / 1024;
  let unitIndex = 0;
  while (scaled >= 1024 && unitIndex < units.length - 1) {
    scaled /= 1024;
    unitIndex += 1;
  }
  return `${scaled >= 10 ? scaled.toFixed(1) : scaled.toFixed(2)} ${units[unitIndex]}`;
}

export function LauncherProjectMaintenancePanel({
  copy,
  summary,
  maintenanceProfile,
  plan,
  loading,
  error,
  retryLabel,
  onRetry,
  previewPending,
  applyPending,
  onProfileChange,
  onPreview,
  onApply,
}: LauncherProjectMaintenancePanelProps) {
  const selectedProfile = summary?.profiles?.find((profile) => profile.id === maintenanceProfile);
  const selectedItemIds = selectedProfile?.itemIds ?? [];
  const selectedItems = (summary?.items ?? []).filter((item) => selectedItemIds.includes(item.id));
  const affectedItems = selectedItems.filter((item) => item.candidateCount > 0);
  const estimatedBytes = selectedItems.reduce((total, item) => total + Number(item.sizeBytes || 0), 0);
  const targetCount = selectedItems.reduce((total, item) => total + Number(item.candidateCount || 0), 0);
  const planProfileMatches = !plan || normalizeMaintenanceProfileId(plan.profileId) === maintenanceProfile;
  const summaryAvailable = Boolean(summary && selectedProfile) && selectedItems.length === selectedItemIds.length && !error;
  const nothingToClean = summaryAvailable && selectedItems.length === 0;
  const visiblePlan = summaryAvailable && !nothingToClean && !loading && planProfileMatches ? plan : null;
  const planRows = visiblePlan?.preview.items.filter((item) => (item.summary.deleteCount ?? 0) > 0) ?? [];
  const canPreview = summaryAvailable && !nothingToClean && !loading && !previewPending && !applyPending;
  const canApply = summaryAvailable && !nothingToClean && Boolean(visiblePlan && visiblePlan.targetCount > 0) && !loading && !previewPending && !applyPending;
  if (loading || !summaryAvailable) {
    return (
      <VStateSurface
        className={styles.developerPanel}
        density="compact"
        tone={loading ? "loading" : "error"}
        title={loading ? copy.maintenanceLoading : copy.maintenanceSummaryUnavailable}
      >
        {!loading ? <VButton type="button" variant="secondary" onPress={onRetry}>{retryLabel}</VButton> : null}
      </VStateSurface>
    );
  }

  const planGapCopy = nothingToClean
    ? copy.maintenanceEmptyItems
    : plan && !planProfileMatches
      ? copy.maintenancePlanProfileMismatch
      : copy.maintenancePlanMissingForProfile;
  const applyTitle = nothingToClean
    ? copy.maintenanceEmptyItems
    : !plan
      ? copy.maintenancePlanMissingForProfile
      : !planProfileMatches
        ? copy.maintenancePlanProfileMismatch
        : visiblePlan && visiblePlan.targetCount <= 0
          ? copy.maintenancePlanEmpty
          : copy.maintenanceApply;

  return (
    <section
      className={styles.developerPanel}
      data-maintenance-owner="launcher"
      data-endpoint-summary="maintenance/reset/summary"
      data-endpoint-preview="maintenance/reset/preview"
      data-endpoint-apply="maintenance/reset/apply"
    >
      <div className={styles.maintenanceActions}>
        <VButton type="button" variant="secondary" className={styles.iconButton} onPress={onPreview} isDisabled={!canPreview} disabledReason={copy.maintenanceHint} tooltip={copy.maintenancePreview} icon={previewPending ? <LoaderCircle size={15} className={styles.spin} /> : <Trash2 size={15} />}>
          <span>{copy.maintenancePreview}</span>
        </VButton>
        <VButton type="button" variant="primary" className={styles.primaryButton} onPress={onApply} isDisabled={!canApply} disabledReason={applyTitle} tooltip={copy.maintenanceApply} icon={applyPending ? <LoaderCircle size={15} className={styles.spin} /> : <ShieldCheck size={15} />}>
          <span>{copy.maintenanceApply}</span>
        </VButton>
      </div>
      <div className={styles.developerGrid}>
        <div className={styles.developerNoise}>
          <div className={styles.developerNoiseHeader}>
            <div className={styles.profileHeading}>
              <span>{copy.maintenanceProfile}</span>
              <small>{copy.maintenanceActiveWorkPolicy}</small>
            </div>
            {summary?.executionOwner ? <small>{summary.executionOwner === "launcher" ? copy.maintenanceOwnerLauncher : summary.executionOwner}</small> : null}
          </div>
          <VTabs
            aria-label={copy.maintenanceProfile}
            value={maintenanceProfile}
            onValueChange={(value) => {
              if (value === "clean_start" || value === "factory_runtime") {
                onProfileChange(value as LauncherMaintenanceProfileId);
              }
            }}
            className="w-full min-w-0"
            listClassName={styles.segmentedControl}
            triggerClassName={styles.segmentedTrigger}
            items={[
              {
                id: "clean_start",
                label: copy.maintenanceCleanStart,
                disabled: loading || !summaryAvailable || previewPending || applyPending,
              },
              {
                id: "factory_runtime",
                label: copy.maintenanceFactoryRuntime,
                disabled: loading || !summaryAvailable || previewPending || applyPending,
              },
            ]}
          />
          <PersistedHeightListShell
            layoutId={LAUNCHER_LIST_HEIGHT_LAYOUT_ID}
            pane={LAUNCHER_NOISE_ITEM_GRID_HEIGHT_PANE}
            label={copy.maintenanceTitle}
            className={styles.noiseItemGrid}
            resizeHandleClassName={styles.noiseItemGridResizeHandle}
            expandToContent
          >
            {summaryAvailable && affectedItems.length ? affectedItems.map((item) => (
                <div key={item.id} className={styles.noiseItem} data-protected="false">
                  <span>{item.name}</span>
                  <strong>{item.size}</strong>
                  <small>{item.candidateCount} {copy.maintenanceTargets}</small>
                </div>
              )) : (
                <small className={styles.emptyList}>{copy.maintenanceEmptyItems}</small>
              )}
          </PersistedHeightListShell>
        </div>
        <PersistedHeightListShell
          layoutId={LAUNCHER_LIST_HEIGHT_LAYOUT_ID}
          pane={LAUNCHER_CLEANUP_CONSOLE_HEIGHT_PANE}
          label={copy.maintenanceTitle}
          className={styles.cleanupConsole}
          resizeHandleClassName={styles.cleanupConsoleResizeHandle}
          expandToContent
        >
          {summaryAvailable && !loading ? <div className={styles.cleanupMetrics}>
            <span>{copy.maintenanceEstimated}: <strong>{formatBytes(visiblePlan?.estimatedBytes ?? estimatedBytes)}</strong></span>
            <span>{copy.maintenanceTargets}: <strong>{visiblePlan?.targetCount ?? targetCount}</strong></span>
          </div> : null}
          {visiblePlan ? (
            <div className={styles.cleanupPlan}>
              <strong>{copy.maintenancePlanReady}</strong>
              {planRows.length ? (
                <ul>
                  {planRows.map((item) => (
                    <li key={item.id}>{item.name}: {item.summary.deleteCount ?? 0}</li>
                  ))}
                </ul>
              ) : (
                <small>{copy.maintenancePlanEmpty}</small>
              )}
            </div>
          ) : (
            <small>{planGapCopy}</small>
          )}
        </PersistedHeightListShell>
      </div>
    </section>
  );
}
