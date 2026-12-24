import { useEffect, useId, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Archive, ChevronDown, RefreshCw } from "lucide-react";

import { fetchJson, isFetchJsonHttpError } from "../../api/client";
import type { TeamResearchLedgerExperiment } from "../../api/teamResearchLedger";
import { VButton, VStateSurface, VStatusChip, type VStatusTone } from "../../components/vui";
import styles from "./TeamRoundPackage.module.css";

export type TeamRoundPackageExperimentMode = "training" | "evaluation";
export type TeamRoundPackageEntryKind =
  | "config"
  | "code"
  | "data"
  | "log"
  | "metrics"
  | "checkpoint"
  | "receipt";
export type TeamRoundPackageEntryStorage = "local" | "reference";

export type TeamRoundPackageEntry = {
  kind: TeamRoundPackageEntryKind;
  name: string;
  sha256: string;
  bytes: number | null;
  storage: TeamRoundPackageEntryStorage;
};

export type TeamRoundPackageExperiment = {
  experimentId: string;
  mode: TeamRoundPackageExperimentMode;
  entries: TeamRoundPackageEntry[];
};

export type TeamRoundPackageResponse = {
  teamId: string;
  roundId: string;
  experiments: TeamRoundPackageExperiment[];
};

export type TeamRoundPackageProps = {
  teamId: string;
  roundId: string;
  experiments: TeamResearchLedgerExperiment[];
  lang: "zh" | "en";
};

const ENTRY_KINDS: readonly TeamRoundPackageEntryKind[] = [
  "config",
  "code",
  "data",
  "log",
  "metrics",
  "checkpoint",
  "receipt",
];
const ENTRY_KIND_SET = new Set<string>(ENTRY_KINDS);
const ENTRY_STORAGES: readonly TeamRoundPackageEntryStorage[] = ["local", "reference"];
const ENTRY_STORAGE_SET = new Set<string>(ENTRY_STORAGES);
const EXPERIMENT_MODES: readonly TeamRoundPackageExperimentMode[] = ["training", "evaluation"];
const EXPERIMENT_MODE_SET = new Set<string>(EXPERIMENT_MODES);
const SHA256_PATTERN = /^[a-f0-9]{64}$/;

const ENTRY_KIND_LABELS: Record<TeamRoundPackageEntryKind, { zh: string; en: string }> = {
  config: { zh: "配置", en: "Config" },
  code: { zh: "代码", en: "Code" },
  data: { zh: "数据", en: "Data" },
  log: { zh: "日志", en: "Log" },
  metrics: { zh: "指标", en: "Metrics" },
  checkpoint: { zh: "检查点", en: "Checkpoint" },
  receipt: { zh: "回执", en: "Receipt" },
};

type NormalizedEntry = {
  key: string;
  kind: TeamRoundPackageEntryKind | null;
  name: string;
  sha256: string | null;
  bytes: number | null;
  storage: TeamRoundPackageEntryStorage | null;
};

type PackageExperimentRecord = {
  experimentId: string;
  mode: unknown;
  entries: NormalizedEntry[] | null;
};

type DisplayExperiment = {
  key: string;
  experimentId: string;
  title: string;
  packageExperiment: PackageExperimentRecord | null;
};

function cleanText(value: unknown): string {
  return typeof value === "string" ? value.trim() : "";
}

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" ? (value as Record<string, unknown>) : {};
}

function asList(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function parseEntryKind(value: unknown): TeamRoundPackageEntryKind | null {
  return typeof value === "string" && ENTRY_KIND_SET.has(value)
    ? (value as TeamRoundPackageEntryKind)
    : null;
}

function parseEntryStorage(value: unknown): TeamRoundPackageEntryStorage | null {
  return typeof value === "string" && ENTRY_STORAGE_SET.has(value)
    ? (value as TeamRoundPackageEntryStorage)
    : null;
}

function parseExperimentMode(value: unknown): TeamRoundPackageExperimentMode | null {
  return typeof value === "string" && EXPERIMENT_MODE_SET.has(value)
    ? (value as TeamRoundPackageExperimentMode)
    : null;
}

function safeEntryName(value: unknown, zh: boolean): string {
  const raw = cleanText(value);
  const fallback = zh ? "未命名条目" : "Unnamed entry";
  if (!raw) return fallback;
  const segments = raw.replace(/^[A-Za-z]:/, "").split(/[\\/]+/).filter(Boolean);
  const basename = (segments[segments.length - 1] ?? "")
    .replace(/[\u0000-\u001f\u007f]/g, "")
    .trim();
  if (!basename || basename === "." || basename === "..") return fallback;
  return basename;
}

function formatBytes(value: unknown, zh: boolean): string {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0) {
    return zh ? "未登记" : "Not recorded";
  }
  if (value < 1024) return `${value} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let scaled = value;
  let unitIndex = -1;
  do {
    scaled /= 1024;
    unitIndex += 1;
  } while (scaled >= 1024 && unitIndex < units.length - 1);
  const digits = scaled >= 100 ? 0 : scaled >= 10 ? 1 : 2;
  const formatted = scaled.toFixed(digits).replace(/\.0+$/, "").replace(/(\.\d*?)0+$/, "$1");
  return `${formatted} ${units[unitIndex]}`;
}

function shortChecksum(sha256: string): string {
  return `${sha256.slice(0, 12)}…${sha256.slice(-4)}`;
}

function normalizeEntries(rawEntries: unknown[], zh: boolean): NormalizedEntry[] {
  return rawEntries.map((rawEntry, index) => {
    const entry = asRecord(rawEntry);
    const sha256 = typeof entry.sha256 === "string" && SHA256_PATTERN.test(entry.sha256)
      ? entry.sha256
      : null;
    const bytes = typeof entry.bytes === "number"
      && Number.isSafeInteger(entry.bytes)
      && entry.bytes >= 0
      ? entry.bytes
      : null;
    return {
      key: `entry-${index}`,
      kind: parseEntryKind(entry.kind),
      name: safeEntryName(entry.name, zh),
      sha256,
      bytes,
      storage: parseEntryStorage(entry.storage),
    };
  });
}

function normalizePackageExperiment(rawExperiment: unknown, zh: boolean): PackageExperimentRecord {
  const experiment = asRecord(rawExperiment);
  const rawEntries = Array.isArray(experiment.entries) ? experiment.entries : null;
  return {
    experimentId: cleanText(experiment.experimentId),
    mode: experiment.mode,
    entries: rawEntries ? normalizeEntries(rawEntries, zh) : null,
  };
}

function modePresentation(
  modeValue: unknown,
  entries: NormalizedEntry[] | null,
  zh: boolean,
): { label: string; tone: VStatusTone } {
  const mode = parseExperimentMode(modeValue);
  if (mode === "evaluation") {
    return {
      label: zh ? "仅推理，未训练" : "Evaluation only · No training",
      tone: "neutral",
    };
  }
  if (mode === "training") {
    if (entries === null) {
      return {
        label: zh ? "训练 · checkpoint 未登记" : "Training · Checkpoint not recorded",
        tone: "neutral",
      };
    }
    const checkpoints = entries.filter((entry) => entry.kind === "checkpoint");
    if (checkpoints.some((entry) => entry.storage === "local")) {
      return {
        label: zh ? "训练 · 有本轮 checkpoint" : "Training · New checkpoint recorded",
        tone: "success",
      };
    }
    if (checkpoints.some((entry) => entry.storage === "reference")) {
      return {
        label: zh ? "训练 · 无本轮 checkpoint（仅引用）" : "Training · No new checkpoint (reference only)",
        tone: "warning",
      };
    }
    if (checkpoints.some((entry) => entry.storage === null)) {
      return {
        label: zh ? "训练 · 无本轮 checkpoint（来源未登记）" : "Training · No new checkpoint (source not recorded)",
        tone: "warning",
      };
    }
    if (entries.some((entry) => entry.kind !== null)) {
      return {
        label: zh ? "训练 · 无 checkpoint" : "Training · No checkpoint",
        tone: "neutral",
      };
    }
    return {
      label: zh ? "训练 · checkpoint 未登记" : "Training · Checkpoint not recorded",
      tone: "neutral",
    };
  }
  return {
    label: zh ? "模式未登记" : "Mode not recorded",
    tone: "warning",
  };
}

function buildDisplayExperiments(
  ledgerExperiments: TeamResearchLedgerExperiment[],
  payload: TeamRoundPackageResponse | undefined,
  zh: boolean,
): DisplayExperiment[] {
  const packageExperiments = asList(payload?.experiments).map((item) => normalizePackageExperiment(item, zh));
  const packageById = new Map<string, PackageExperimentRecord>();
  for (const packageExperiment of packageExperiments) {
    if (packageExperiment.experimentId && !packageById.has(packageExperiment.experimentId)) {
      packageById.set(packageExperiment.experimentId, packageExperiment);
    }
  }

  const display: DisplayExperiment[] = [];
  const ledgerIds = new Set<string>();
  asList(ledgerExperiments).forEach((rawExperiment, index) => {
    const experiment = asRecord(rawExperiment);
    const experimentId = cleanText(experiment.experimentId);
    if (experimentId) ledgerIds.add(experimentId);
    display.push({
      key: `ledger-${experimentId || "empty"}-${index}`,
      experimentId,
      title: cleanText(experiment.title) || (zh ? "未命名实验" : "Untitled experiment"),
      packageExperiment: experimentId ? (packageById.get(experimentId) ?? null) : null,
    });
  });

  const seenPackageIds = new Set<string>();
  packageExperiments.forEach((packageExperiment, index) => {
    const { experimentId } = packageExperiment;
    if (experimentId && (seenPackageIds.has(experimentId) || ledgerIds.has(experimentId))) return;
    if (experimentId) seenPackageIds.add(experimentId);
    display.push({
      key: `package-${experimentId || "empty"}-${index}`,
      experimentId,
      title: zh ? "未命名实验" : "Untitled experiment",
      packageExperiment,
    });
  });
  return display;
}

function responseMatches(payload: unknown, teamId: string, roundId: string): boolean {
  if (!payload || typeof payload !== "object") return false;
  const record = asRecord(payload);
  return cleanText(record.teamId) === teamId && cleanText(record.roundId) === roundId;
}

export function teamRoundPackageQueryKey(teamId: string, roundId: string) {
  return ["teams", teamId, "research-r3", "rounds", roundId, "package"] as const;
}

export function teamRoundPackageEndpoint(teamId: string, roundId: string): string {
  return `/api/teams/${encodeURIComponent(teamId)}/research-r3/rounds/${encodeURIComponent(roundId)}/package`;
}

export function TeamRoundPackage({ teamId, roundId, experiments, lang }: TeamRoundPackageProps) {
  const zh = lang === "zh";
  const scopedTeamId = cleanText(teamId);
  const scopedRoundId = cleanText(roundId);
  const canLoad = Boolean(scopedTeamId && scopedRoundId);
  const [expanded, setExpanded] = useState(false);
  const panelId = useId();

  useEffect(() => {
    setExpanded(false);
  }, [scopedTeamId, scopedRoundId]);

  const query = useQuery({
    queryKey: teamRoundPackageQueryKey(scopedTeamId, scopedRoundId),
    queryFn: ({ signal }) => fetchJson<TeamRoundPackageResponse>(
      teamRoundPackageEndpoint(scopedTeamId, scopedRoundId),
      { signal },
    ),
    enabled: expanded && canLoad,
    retry: false,
    staleTime: 30_000,
  });

  const payloadMatches = query.data !== undefined
    && responseMatches(query.data, scopedTeamId, scopedRoundId);

  const retryButton = (
    <VButton
      type="button"
      variant="secondary"
      density="compact"
      data-testid="team-round-package-retry"
      icon={<RefreshCw size={13} aria-hidden="true" />}
      isPending={query.isFetching}
      onClick={() => { void query.refetch(); }}
    >
      {zh ? "重试" : "Retry"}
    </VButton>
  );

  let content: ReactNode = null;
  if (!canLoad) {
    content = (
      <VStateSurface
        tone="empty"
        density="compact"
        title={zh ? "实验包未登记" : "Package not registered"}
        data-testid="team-round-package-unregistered"
      >
        {zh ? "缺少团队或轮次标识，无法查询实验包。" : "The team or round identifier is missing, so the package cannot be queried."}
      </VStateSurface>
    );
  } else if ((query.isPending || query.isFetching) && !query.data) {
    content = (
      <VStateSurface
        tone="loading"
        density="compact"
        title={zh ? "正在读取实验包" : "Loading experiment package"}
        data-testid="team-round-package-loading"
      />
    );
  } else if (query.isError) {
    const notFound = isFetchJsonHttpError(query.error) && query.error.status === 404;
    content = notFound ? (
      <VStateSurface
        tone="empty"
        density="compact"
        title={zh ? "实验包未登记" : "Package not registered"}
        data-testid="team-round-package-unregistered"
      >
        {zh ? "该轮次不存在，或实验包尚未入库。" : "This round does not exist, or its package has not been archived yet."}
      </VStateSurface>
    ) : (
      <VStateSurface
        tone="error"
        density="compact"
        title={zh ? "实验包读取失败" : "Could not load experiment package"}
        data-testid="team-round-package-error"
        actions={retryButton}
      >
        {zh ? "请重试读取实验包索引。" : "Retry loading the package index."}
      </VStateSurface>
    );
  } else if (query.isSuccess && !payloadMatches) {
    content = (
      <VStateSurface
        tone="error"
        density="compact"
        title={zh ? "实验包响应不匹配" : "Package response mismatch"}
        data-testid="team-round-package-mismatch"
        actions={retryButton}
      >
        {zh ? "返回的团队或轮次与当前记录不一致，已隐藏该响应。" : "The response belongs to a different team or round and was hidden."}
      </VStateSurface>
    );
  } else if (query.isSuccess) {
    const displayExperiments = buildDisplayExperiments(experiments, query.data, zh);
    if (!displayExperiments.length) {
      content = (
        <VStateSurface
          tone="empty"
          density="compact"
          title={zh ? "实验包未登记" : "Package not registered"}
          data-testid="team-round-package-empty"
        >
          {zh ? "该轮次尚未登记实验包内容。" : "No package contents are registered for this round."}
        </VStateSurface>
      );
    } else {
      content = (
        <>
          <div className={styles.summary}>
            <p className={styles.summaryText}>
              <strong>
                {zh
                  ? `实验包索引 · ${displayExperiments.length} 项实验`
                  : `Package index · ${displayExperiments.length} ${displayExperiments.length === 1 ? "experiment" : "experiments"}`}
              </strong>
              <span>
                {zh
                  ? "“引用”条目属于已有资产，不计作本轮产出。"
                  : "Reference entries are existing assets and do not count as outputs of this round."}
              </span>
            </p>
          </div>
          <ul
            className={styles.experimentList}
            aria-label={zh ? "实验包实验索引" : "Experiment package index"}
          >
            {displayExperiments.map((item) => {
              const packageExperiment = item.packageExperiment;
              const entries = packageExperiment?.entries ?? [];
              const hasEntryField = packageExperiment?.entries !== null;
              const mode = packageExperiment
                ? modePresentation(packageExperiment.mode, packageExperiment.entries, zh)
                : null;
              return (
                <li
                  key={item.key}
                  className={styles.experimentCard}
                  data-testid="team-round-package-experiment"
                  data-experiment-id={item.experimentId}
                >
                  <header className={styles.experimentHeader}>
                    <div className={styles.experimentIdentity}>
                      <h5 className={styles.experimentTitle}>{item.title}</h5>
                      {item.experimentId ? (
                        <code className={styles.experimentId}>{item.experimentId}</code>
                      ) : (
                        <span className={styles.muted}>{zh ? "实验编号未登记" : "Experiment ID not recorded"}</span>
                      )}
                    </div>
                    {mode ? (
                      <span
                        className={styles.modeBadge}
                        data-tone={mode.tone}
                        data-testid="team-round-package-mode"
                      >
                        {mode.label}
                      </span>
                    ) : (
                      <VStatusChip tone="neutral" data-testid="team-round-package-missing">
                        {zh ? "未登记" : "Not recorded"}
                      </VStatusChip>
                    )}
                  </header>
                  {!packageExperiment ? (
                    <p className={styles.missingText}>
                      {zh ? "本轮实验包中尚未登记该实验。" : "This experiment is not registered in the round package."}
                    </p>
                  ) : entries.length === 0 || !hasEntryField ? (
                    <p className={styles.missingText} data-testid="team-round-package-entries-missing">
                      {zh ? "该实验的实验包条目未登记。" : "Package entries for this experiment are not recorded."}
                    </p>
                  ) : (
                    <ul className={styles.entryList}>
                      {entries.map((entry) => {
                        const kindLabel = entry.kind
                          ? ENTRY_KIND_LABELS[entry.kind][zh ? "zh" : "en"]
                          : (zh ? "类别未登记" : "Kind not recorded");
                        const storageLabel = entry.storage === "local"
                          ? (zh ? "产出" : "Output")
                          : entry.storage === "reference"
                            ? (zh ? "引用" : "Reference")
                            : (zh ? "来源未登记" : "Source not recorded");
                        const storageTone: VStatusTone = entry.storage === "local"
                          ? "accent"
                          : entry.storage === "reference"
                            ? "neutral"
                            : "warning";
                        return (
                          <li
                            key={entry.key}
                            className={styles.entryRow}
                            data-testid="team-round-package-entry"
                            data-kind={entry.kind ?? "unknown"}
                            data-storage={entry.storage ?? "unknown"}
                          >
                            <div className={styles.entryPrimary}>
                              <div className={styles.entryTags}>
                                <span className={styles.kindBadge}>{kindLabel}</span>
                                <VStatusChip tone={storageTone} data-testid="team-round-package-storage">
                                  {storageLabel}
                                </VStatusChip>
                              </div>
                              <code className={styles.entryName}>{entry.name}</code>
                            </div>
                            <dl className={styles.entryMeta}>
                              <div>
                                <dt>{zh ? "大小" : "Size"}</dt>
                                <dd data-testid="team-round-package-size">{formatBytes(entry.bytes, zh)}</dd>
                              </div>
                              <div className={styles.checksumCell}>
                                <dt>{zh ? "校验码" : "SHA-256"}</dt>
                                <dd>
                                  {entry.sha256 ? (
                                    <details className={styles.checksumDetails}>
                                      <summary title={entry.sha256}>{shortChecksum(entry.sha256)}</summary>
                                      <code className={styles.checksumFull} data-testid="team-round-package-checksum">
                                        {entry.sha256}
                                      </code>
                                    </details>
                                  ) : (
                                    <span className={styles.muted} data-testid="team-round-package-checksum-missing">
                                      {zh ? "未登记" : "Not recorded"}
                                    </span>
                                  )}
                                </dd>
                              </div>
                            </dl>
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </li>
              );
            })}
          </ul>
        </>
      );
    }
  }

  return (
    <section
      className={styles.root}
      data-testid="team-round-package"
      data-team-id={scopedTeamId}
      data-round-id={scopedRoundId}
    >
      <div className={styles.triggerRow}>
        <VButton
          type="button"
          variant="secondary"
          density="compact"
          data-testid="team-round-package-toggle"
          aria-expanded={expanded}
          aria-controls={panelId}
          icon={<Archive size={14} aria-hidden="true" />}
          trailingIcon={
            <ChevronDown
              size={14}
              aria-hidden="true"
              className={expanded ? styles.chevronExpanded : styles.chevron}
            />
          }
          onClick={() => setExpanded((current) => !current)}
        >
          {zh ? "实验包" : "Experiment package"}
        </VButton>
        <span className={styles.readOnlyHint}>{zh ? "只读索引" : "Read-only index"}</span>
      </div>
      {expanded ? (
        <div
          id={panelId}
          className={styles.panel}
          role="region"
          aria-label={zh ? "实验包索引" : "Experiment package index"}
          data-testid="team-round-package-panel"
        >
          {content}
        </div>
      ) : null}
    </section>
  );
}
