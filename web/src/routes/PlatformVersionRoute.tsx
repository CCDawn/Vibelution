import "../design/route-css/workbench-secondary.tailwind.css";
import { useEffect, useRef, useState } from "react";
import { skipToken, useQuery, useQueryClient } from "@tanstack/react-query";

import { queryKeys } from "../api/queryKeys";
import type { BackendHealth } from "../api/types";
import {
  fetchPlatformVersionSnapshot,
  resolvePlatformVersionLanguage,
  subscribePlatformVersionEvents,
  type PlatformVersionStreamState,
} from "../api/platformVersion";
import { describeServingBuild } from "../app/servingBuildLabel";
import {
  VButton,
  VDenseRow,
  VDenseToolbar,
  VMetricChip,
  VPanel,
  VStatusChip,
  type VStatusTone,
} from "../components/vui";
import { platformVersionStyles as styles } from "./PlatformVersionRoute.styles";

function localVersionTime(value: string, lang: string) {
  const time = new Date(value);
  if (!Number.isFinite(time.getTime())) return value || "—";
  return time.toLocaleString(lang === "zh" ? "zh-CN" : "en-GB", {
    year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
  });
}

const COPY = {
  zh: {
    title: "工作台变更记录",
    subtitle: "桌面应用版本请在启动器的「版本更新」中查看。",
    live: "实时",
    connecting: "正在连接实时更新",
    reconnecting: "实时连接中断，正在重连",
    liveUnavailable: "实时更新不可用，显示最近数据",
    loadFailed: "版本读取失败",
    refresh: "刷新",
    current: "本地记录版本",
    build: "记录序号",
    runningBuild: "运行中的前端构建",
    buildUnavailable: "暂时无法读取",
    buildUnreported: "未报告运行构建",
    buildRefreshFailed: "最近读取，刷新失败",
    patchProgress: "小版本进度",
    minorProgress: "中版本进度",
    anchor: "版本文件",
    anchorLag: "版本文件尚未同步",
    anchorAligned: "已同步",
    pending: "待记录变更",
    pendingHint: "合入 main 后自动升号",
    idle: "暂无待记录的变更",
    history: "变更历史",
    empty: "还没有版本记录。",
    seq: "序号",
    version: "版本",
    kind: "类型",
    summary: "变更",
    time: "时间",
    error: "版本记录暂时无法更新",
    loading: "读取中",
    cadence: "进位规则",
  },
  en: {
    title: "Workbench change history",
    subtitle: "Check the desktop app version in Launcher under Updates.",
    live: "Live",
    connecting: "Connecting to live updates",
    reconnecting: "Live connection lost. Reconnecting.",
    liveUnavailable: "Live updates unavailable. Showing the last snapshot.",
    loadFailed: "Could not load version",
    refresh: "Refresh",
    current: "Local version",
    build: "Record number",
    runningBuild: "Running frontend build",
    buildUnavailable: "temporarily unavailable",
    buildUnreported: "not reported",
    buildRefreshFailed: "last read, refresh failed",
    patchProgress: "Small-version progress",
    minorProgress: "Middle-version progress",
    anchor: "File anchor",
    anchorLag: "Projection lags the ledger",
    anchorAligned: "Projection matches the ledger",
    pending: "Unreleased pending",
    pendingHint: "Settles automatically after main advances",
    idle: "Nothing pending",
    history: "Ledger records",
    empty: "The ledger is not initialised yet.",
    seq: "Seq",
    version: "Version",
    kind: "Kind",
    summary: "Change",
    time: "Time",
    error: "Watcher error",
    loading: "Loading",
    cadence: "Carry rule",
  },
} as const;

function kindLabel(kind: string, lang: "zh" | "en"): string {
  const labels: Record<string, { zh: string; en: string }> = {
    baseline: { zh: "基线", en: "baseline" },
    feature: { zh: "新增", en: "feature" },
    fix: { zh: "修复", en: "fix" },
    breaking: { zh: "破坏性", en: "breaking" },
  };
  return labels[kind]?.[lang] ?? kind;
}

export function PlatformVersionRoute() {
  const lang = resolvePlatformVersionLanguage();
  const copy = COPY[lang];
  const query = useQuery({
    queryKey: ["platform-version"],
    queryFn: fetchPlatformVersionSnapshot,
    staleTime: 0,
  });
  const client = useQueryClient();
  // Read the health snapshot owned by AppShell; route files never open HTTP
  // transport themselves. When the shell has not populated it, we say so
  // instead of inventing a running build.
  const healthQuery = useQuery<BackendHealth>({
    queryKey: queryKeys.backendHealth(),
    queryFn: skipToken,
    staleTime: Infinity,
  });
  const [attempt, setAttempt] = useState(0);
  const [streamState, setStreamState] = useState<PlatformVersionStreamState>("connecting");
  const refetchRef = useRef(query.refetch);
  refetchRef.current = query.refetch;

  useEffect(() => {
    return subscribePlatformVersionEvents({
      onStateChange: setStreamState,
      onFrame: (frame) => {
        if (frame.type === "version.snapshot" && frame.snapshot) {
          client.setQueryData(["platform-version"], frame.snapshot);
          return;
        }
        if (frame.type === "version.settled") {
          void refetchRef.current();
        }
      },
    });
  }, [attempt, client]);

  const data = query.data;
  const cadence = data?.cadence;
  const serving = describeServingBuild(healthQuery.data, lang);
  const healthLoading = healthQuery.isFetching && !healthQuery.data;
  const healthFailed = healthQuery.isError || healthQuery.isRefetchError || (!healthQuery.data && !healthLoading);
  const runningBuildLabel = serving.title
    ? (healthFailed ? serving.title + " · " + copy.buildRefreshFailed : serving.title)
    : healthQuery.data ? copy.buildUnreported : healthFailed ? copy.buildUnavailable : copy.loading;
  const runningBuildState = healthQuery.data
    ? (healthFailed ? "stale" : serving.release ? "reported" : "unreported")
    : healthFailed ? "unavailable" : "loading";
  const reconnecting = streamState === "reconnecting"
    || (streamState === "connecting" && attempt > 0);
  let statusLabel: string;
  let statusTone: VStatusTone;
  if (!data && query.isLoading) {
    statusLabel = copy.loading;
    statusTone = "neutral";
  } else if (!data && query.isError) {
    statusLabel = copy.loadFailed;
    statusTone = "danger";
  } else if (streamState === "connected") {
    statusLabel = copy.live;
    statusTone = "success";
  } else if (reconnecting) {
    statusLabel = copy.reconnecting;
    statusTone = "warning";
  } else if (streamState === "unavailable") {
    statusLabel = copy.liveUnavailable;
    statusTone = "warning";
  } else {
    statusLabel = copy.connecting;
    statusTone = "neutral";
  }

  return (
    <div className={styles.page}>
      <header className={styles.header}>
        <div className={styles.headerText}>
          <h1 className={styles.title}>{copy.title}</h1>
          <p className={styles.subtitle}>{copy.subtitle}</p>
        </div>
        <div className={styles.headerActions}>
          <VStatusChip role="status" aria-live="polite" tone={statusTone}>
            {statusLabel}
          </VStatusChip>
          <VButton type="button" onClick={() => {
            void query.refetch();
            void client.refetchQueries({ queryKey: queryKeys.backendHealth() });
            if (streamState !== "connected") setAttempt((value) => value + 1);
          }}>
            {copy.refresh}
          </VButton>
        </div>
      </header>

      <VPanel ariaLabel={copy.current} className={styles.panel}>
        <VDenseToolbar ariaLabel={copy.current}>
          <VMetricChip label={copy.current} value={data?.currentVersion ?? "—"} />
          {runningBuildState === "reported" && !serving.warning ? <VStatusChip tone="neutral">
            {lang === "zh" ? "前端已就绪" : "Frontend ready"}
          </VStatusChip> : null}
        </VDenseToolbar>
        <VDenseRow>
          <span className={styles.rowMuted} data-version-kind="running-frontend-build" data-build-state={runningBuildState}>
            {copy.runningBuild}: {runningBuildLabel}
          </span>
        </VDenseRow>
        <details data-version-details>
          <summary className={styles.disclosureSummary}>{lang === "zh" ? "版本记录详情" : "Version record details"}</summary>
          <VDenseToolbar ariaLabel={copy.current}>
            <VMetricChip label={copy.build} value={data ? `#${data.build}` : "—"} />
            <VMetricChip
              label={copy.patchProgress}
              value={data && cadence ? `${data.progress.patchInMinor}/${cadence.patchPerMinor}` : "—"}
            />
            <VMetricChip
              label={copy.minorProgress}
              value={data && cadence ? `${data.progress.minorInMajor}/${cadence.minorPerMajor}` : "—"}
            />
          </VDenseToolbar>
          <VDenseRow>
            <div className={styles.rowBetween}>
              <span className={styles.rowMuted}>
                {copy.anchor}: {data?.fileVersion || "—"}
                {" · "}
                {!data ? "—" : data.fileBehind ? copy.anchorLag : copy.anchorAligned}
              </span>
              <span className={styles.rowMuted}>
                {!data ? "—" : data.unreleasedPending ? `${copy.pending}: ${data.unreleasedSummary}` : copy.idle}
              </span>
            </div>
          </VDenseRow>
          {data && cadence ? (
            <p className={styles.cadenceNote}>
              {lang === "zh" ? "每 " + cadence.patchPerMinor + " 个小版本升一个中版本，每 " + cadence.minorPerMajor + " 个中版本升一个大版本。"
                : copy.cadence + ": " + cadence.patchPerMinor + " × PATCH → MINOR · " + cadence.minorPerMajor + " × MINOR → MAJOR"}
            </p>
          ) : null}
        </details>
        {data?.lastError ? (
          <p className={styles.errorNote}>
            {copy.error}: {data.lastError}
          </p>
        ) : null}
      </VPanel>

      <VPanel ariaLabel={copy.history} className={styles.historyPanel}>
        <h2 className={styles.sectionTitle}>{copy.history}</h2>
        {data && data.entries.length > 0 ? (
          <div className={styles.tableWrap}>
            <table className={styles.table}>
              <thead className={styles.thead}>
                <tr>
                  <th className={styles.thSeq}>{copy.seq}</th>
                  <th className={styles.thVersion}>{copy.version}</th>
                  <th className={styles.thKind}>{copy.kind}</th>
                  <th className={styles.thSummary}>{copy.summary}</th>
                  <th className={styles.thTime}>{copy.time}</th>
                </tr>
              </thead>
              <tbody>
                {data.entries.map((entry) => (
                  <tr key={`${entry.seq}-${entry.version}`} className={styles.tr}>
                    <td className={styles.seq}>{entry.seq}</td>
                    <td className={styles.tdVersion}>
                      {entry.version}
                      <span className={styles.buildBadge}>#{entry.build}</span>
                    </td>
                    <td className={styles.tdMuted}>{kindLabel(entry.kind, lang)}</td>
                    <td className={styles.summary}>
                      <span className={styles.summaryCell}>
                        {lang === "zh" && entry.kind === "baseline" && entry.summary?.startsWith("Ledger baseline adopted at ")
                          ? `从 ${entry.version} 开始记录本地版本。`
                          : entry.summary || entry.head_subject}
                      </span>
                    </td>
                    <td className={styles.tdTime}>
                      <time dateTime={entry.recorded_at}>{localVersionTime(entry.recorded_at, lang)}</time>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className={styles.empty}>{query.isLoading ? copy.loading : query.isError ? copy.loadFailed : copy.empty}</p>
        )}
      </VPanel>
    </div>
  );
}
