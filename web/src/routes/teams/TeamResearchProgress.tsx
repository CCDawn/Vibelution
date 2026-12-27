import { useQuery } from "@tanstack/react-query";
import { getTeamResearchHandoff } from "../../api/teamResearchLedger";
import { VButton, VStatusChip } from "../../components/vui";
import { phases } from "./TeamResearchWorkflow";

export const TEAM_RESEARCH_LEDGER_POLL_INTERVAL_MS = 7_000;

export function TeamResearchProgress({ teamId, lang, onOpen }: {
  teamId: string;
  lang: "zh" | "en";
  onOpen: () => void;
}) {
  const query = useQuery({
    queryKey: ["teams", teamId, "current-research-progress"],
    queryFn: ({ signal }) => getTeamResearchHandoff(teamId, { signal }),
    enabled: Boolean(teamId),
    retry: false,
    refetchInterval: ({ state }) => !state.data || state.data.stage === "unbound" ? 60_000 : TEAM_RESEARCH_LEDGER_POLL_INTERVAL_MS,
    refetchIntervalInBackground: false,
    refetchOnWindowFocus: "always",
  });
  const run = query.data;
  const zh = lang === "zh";
  if (!run || run.teamId !== teamId || !run.current || run.stage === "unbound" || !Object.hasOwn(phases, run.stage)) return null;
  const next = run.stage === "drafted" ? run.next : null;
  const title = next?.title || run.current.title;
  const stale = run.warnings?.some(code => code === "AUTOMATION_STALE" || code === "STAGE_STATUS_CONFLICT");
  const phase = next?.status === "running" ? (zh ? "下一轮进行中" : "Next round running") : phases[run.stage][zh ? 0 : 1];
  const status = query.isError ? (zh ? "更新失败，显示上次记录" : "Refresh failed · last known")
    : stale ? (zh ? "交接待同步" : "Handoff pending") : phase;
  return (
    <section aria-label={zh ? "科研进展" : "Research progress"} data-testid="research-progress"
      className="flex min-w-0 shrink-0 flex-wrap items-center gap-x-3 gap-y-1 border-b border-[var(--vui-border)] px-4 py-2 text-sm">
      <VStatusChip tone={query.isError || stale || run.stage === "blocked" ? "danger" : "neutral"}>
        {status}
      </VStatusChip>
      <strong className="min-w-0 grow basis-56 truncate" title={title} aria-live="polite">{title}</strong>
      <span>{next ? (zh ? "上轮已回收" : "Previous collected") : (zh ? "已回收" : "Collected")} {run.completedLanes}/{run.totalLanes}</span>
      <time className="text-xs" dateTime={run.updatedAt}>{new Date(run.updatedAt).toLocaleString(zh ? "zh-CN" : "en-US")}</time>
      <VButton density="compact" variant="secondary" onPress={onOpen}>{zh ? "查看科研" : "Open research"}</VButton>
    </section>
  );
}
