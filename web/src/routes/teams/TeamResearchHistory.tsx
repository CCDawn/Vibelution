import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { fetchJson } from "../../api/client";
import { VButton, VInput } from "../../components/vui";
import styles from "./TeamResearchHistory.module.css";

const levels = {
  indexed: ["有核验包", "Verified package"],
  located: ["有文件待核验", "Files located"],
  documented: ["仅有记录", "Records only"],
  mention: ["仅被提及", "Mention only"],
  missing: ["待补证", "Missing evidence"],
} as const;
type Row = {
  number: number; title: string; summary: string; level: keyof typeof levels;
  source: string; roundIds: string[]; runs: number; files: number; checkpoints: number; logs: number;
};
type Run = { name: string; files: {name: string; kind: string; bytes: number}[] };
const pageSize = 12;
const endpoint = (id: string) => "/api/teams/" + encodeURIComponent(id) + "/research-r3/history";

function RunList({ team, number, zh }: { team: string; number: number; zh: boolean }) {
  const q = useQuery({
    queryKey: ["teams", team, "history", number],
    queryFn: ({signal}) => fetchJson<{teamId: string; number: number; runs: Run[]}>(
      endpoint(team) + "/" + number, { signal },
    ),
  });
  if (q.isPending) return <span>{zh ? "正在读取…" : "Loading…"}</span>;
  if (!q.data || q.data.teamId !== team || q.data.number !== number)
    return <span role="alert">{zh ? "文件索引不可用" : "File index unavailable"}</span>;
  return <div className={styles.files}>
    {q.data.runs.map((run, i) => <details key={i}>
      <summary>{run.name} · {run.files.length}</summary>
      {run.files.map((f, j) => <div key={j} className={styles.row}>
        <span>{f.kind}</span><code>{f.name}</code><span>{f.bytes.toLocaleString()} B</span>
      </div>)}
    </details>)}
  </div>;
}

type Props = {teamId: string; lang: "zh" | "en"; onRound: (id: string) => void};

export function TeamResearchHistory({teamId, lang, onRound}: Props) {
  const zh = lang === "zh";
  const [open, setOpen] = useState(false);
  const [term, setTerm] = useState("");
  const [filter, setFilter] = useState("");
  const [page, setPage] = useState(0);
  const [selected, select] = useState(0);
  const q = useQuery({
    queryKey: ["teams", teamId, "history"],
    queryFn: ({signal}) => fetchJson<{teamId: string; records: Row[]}>(endpoint(teamId), {signal}),
    enabled: open && Boolean(teamId),
    staleTime: 30_000,
  });
  const data = q.data?.teamId === teamId ? q.data.records : [];
  const search = term.trim().toLowerCase();
  const found = data.filter(row => {
    if (filter && row.level !== filter) return false;
    if (/^r?\d+$/.test(search)) return row.number === Number(search.replace(/^r/, ""));
    return [row.title, row.summary, row.source].join(" ").toLowerCase().includes(search);
  });
  const last = Math.max(0, Math.ceil(found.length / pageSize) - 1);
  const current = Math.min(last, page);
  const start = current * pageSize;
  return <section className={styles.history} data-testid="research-history">
    <VButton variant="secondary" density="compact" aria-expanded={open} onPress={() => setOpen(!open)}>
      {zh ? (open ? "收起历史实验目录" : "历史实验目录") : (open ? "Hide history" : "Experiment history")}
    </VButton>
    {open && (q.isPending ? <span>{zh ? "正在读取…" : "Loading…"}</span>
      : q.isError || q.data?.teamId !== teamId
        ? <VButton onPress={() => { void q.refetch(); }}>{zh ? "重试" : "Retry"}</VButton>
        : <div className={styles.panel}>
          <div className={styles.controls}>
            <VInput type="search" value={term} aria-label={zh ? "查询历史资料" : "Find evidence"}
              placeholder={zh ? "输入轮号或研究主题" : "Number or topic"}
              onChange={e => {setTerm(e.currentTarget.value); setPage(0);}} />
            {["", ...Object.keys(levels)].map(key => (
              <VButton key={key} variant={key === filter ? "primary" : "secondary"} density="compact"
                aria-pressed={key === filter} onPress={() => {setFilter(key); setPage(0);}}>
                {key ? levels[key as keyof typeof levels][zh ? 0 : 1] : (zh ? "全部" : "All")} · {key ? data.filter(x => x.level === key).length : data.length}
              </VButton>
            ))}
          </div>
          <span>{zh ? "按编号查找，同号不同来源分别列出。记录与文件数量不代表实验通过。" : "Grouped by number and source. Counts do not indicate successful runs."}</span>
          {!found.length && <p>{zh ? "没有匹配的历史记录" : "No matching records"}</p>}
          {found.slice(start, start + pageSize).map(row => (
            <div className={styles.record} key={row.number} data-history-round={row.number}>
              <button type="button" className={styles.row} aria-expanded={selected === row.number}
                onClick={() => select(selected === row.number ? 0 : row.number)}>
                <strong>r{row.number}</strong>
                <span>{row.title || "—"}</span>
                <span>{levels[row.level][zh ? 0 : 1]} {selected === row.number ? "−" : "+"}</span>
              </button>
              {selected === row.number && <div className={styles.body}>
                {row.summary && <p>{row.summary}</p>}
                <span>{row.source}</span>
                <strong>{zh ? "文件" : "Files"} {row.files} · {zh ? "检查点" : "Checkpoints"} {row.checkpoints} · {zh ? "日志" : "Logs"} {row.logs}</strong>
                {row.roundIds.map((id, i) => <VButton key={id} variant="secondary" density="compact"
                  onPress={() => {onRound(id); setOpen(false);}}>
                  {zh ? "定位核验包" : "Show verified package"} {row.roundIds.length > 1 ? i + 1 : ""}
                </VButton>)}
                {row.files > 0 && <RunList team={teamId} number={row.number} zh={zh} />}
              </div>}
            </div>
          ))}
          {last > 0 && <div className={styles.controls}>
            <VButton variant="secondary" density="compact" isDisabled={!current} onPress={() => setPage(current - 1)}>{zh ? "上一页" : "Previous"}</VButton>
            <span>{current + 1} / {last + 1}</span>
            <VButton variant="secondary" density="compact" isDisabled={current >= last} onPress={() => setPage(current + 1)}>{zh ? "下一页" : "Next"}</VButton>
          </div>}
        </div>)}
  </section>;
}
