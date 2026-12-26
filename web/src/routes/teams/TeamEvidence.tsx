import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { findEvidence, type Evidence, type EvidenceRequest } from "../../api/teamEvidence";
import { copyTextToClipboard, VButton, VInput, VTextarea } from "../../components/vui";
import styles from "./TeamResearchHistory.module.css";

type Scope = { teamId: string; zh: boolean };
const statusLabels: Record<string, string> = {
  accepted: "已采纳", rejected: "已驳回", proposed: "已提议", approved: "已批准",
  running: "进行中", awaiting_review: "待评审", reviewed: "已评审", draft: "草稿",
  ready: "已就绪", reviewing: "评审中", completed: "已完成", closed: "已关闭",
};

function status(value: string, zh: boolean) {
  return zh ? statusLabels[value] || value : value;
}

function useEvidence(team: string, request: EvidenceRequest, enabled: boolean) {
  const [settled, setSettled] = useState("");
  const term = request.query;
  useEffect(() => {
    const timeout = window.setTimeout(() => setSettled(term), 450);
    return () => window.clearTimeout(timeout);
  }, [term]);
  const ready = enabled && settled === term;
  const result = useQuery({
    queryKey: ["teams", team, "evidence", request],
    queryFn: ({ signal }) => findEvidence(team, request, signal),
    enabled: ready, retry: false, gcTime: 0,
    refetchInterval: ready && request.mode !== "suggest" ? 60_000 : false,
  });
  const data = ready && !result.isError && !result.isPlaceholderData && result.data?.teamId === team
    ? result.data : undefined;
  return { data, failed: ready && (result.isError || (result.isSuccess && !data)), refresh: result.refetch };
}

function describe(item: Evidence, zh: boolean) {
  const verdict = status(item.status || item.roundStatus, zh);
  const caution = item.conflicting ? (zh ? " · 同项目同名实验结论不同，待核对" : " · Mixed decisions for this title") : "";
  const pack = item.entries ? (zh ? "清单 " + item.entries + " 项" : item.entries + " entries")
    : (zh ? "缺可核对清单" : "No usable manifest");
  return [verdict, pack, item.updatedAt.slice(0, 10)].join(" · ") + caution;
}

function reference(item: Evidence, zh: boolean) {
  return [item.projectId, item.roundId, item.experimentId, status(item.status || item.roundStatus, zh),
    item.updatedAt, item.conflicting ? (zh ? "结论有分歧，待核对" : "Mixed decisions") : ""].filter(Boolean).join(" / ");
}

function Draft({ item, zh }: { item: Evidence; zh: boolean }) {
  const [editing, setEditing] = useState(false);
  const [copied, setCopied] = useState<boolean | null>(null);
  const [draft, setDraft] = useState("");
  function start() {
    const lines = [zh ? "下一轮草稿（待人工复核）" : "Next round (review required)",
      reference(item, zh), (zh ? "上轮目标 · " : "Objective · ") + item.objective,
      (zh ? "评审摘录 · " : "Review · ") + (item.summary || "—"),
      describe(item, zh)];
    if (item.status === "rejected") lines.push(zh ? "先分析驳回原因，记录本轮改动。" : "Explain the rejection and proposed changes.");
    if (item.decided < item.planned || !item.entries) lines.push(zh ? "补齐未决实验和缺失证据。" : "Resolve outstanding decisions and missing evidence.");
    lines.push(zh ? "新假设、对照组与验收条件（待填写）" : "Hypothesis, control and acceptance criteria (to fill in)");
    setDraft(lines.join("\n"));
    setCopied(null);
    setEditing(true);
  }
  if (!editing) return <VButton density="compact" onPress={start}>{zh ? "拟下一轮" : "Draft next round"}</VButton>;
  return <div className={styles.body}>
    <VTextarea className="!h-auto !min-h-40 w-full" aria-label={zh ? "下一轮草稿" : "Next round draft"} value={draft}
      onChange={event => { setDraft(event.target.value); setCopied(null); }} rows={8} />
    <span>{zh ? "离开前请复制保存。不会自动送审或启动实验。" : "Copy before leaving. Nothing is sent or started."}</span>
    <VButton density="compact" onPress={() => void copyTextToClipboard(draft).then(setCopied)}>
      {zh ? "复制送审稿" : "Copy for review"}
    </VButton>
    {copied !== null && <span role="status">{copied ? (zh ? "送审稿已复制" : "Draft copied")
      : (zh ? "请手动复制草稿" : "Select the draft to copy manually")}</span>}
    <VButton density="compact" onPress={() => setEditing(false)}>{zh ? "丢弃草稿" : "Discard draft"}</VButton>
  </div>;
}

export function EvidenceArchive({ teamId, zh, onRound }: Scope & { onRound: (id: string) => void }) {
  const [open, setOpen] = useState(false);
  const [term, setTerm] = useState("");
  const [rejected, setRejected] = useState(false);
  const [page, setPage] = useState(0);
  const { data, failed, refresh } = useEvidence(teamId, {
    query: term.trim(), mode: rejected ? "rejected" : "archive", page,
  }, open);
  return <section className={styles.history}>
    <VButton variant="secondary" density="compact" aria-expanded={open} onPress={() => setOpen(!open)}>
      {open ? (zh ? "收起证据归档" : "Hide evidence") : (zh ? "科研证据归档" : "Research evidence")}
    </VButton>
    {open && <div className={styles.panel}>
      <span>{zh ? "自动汇总账本，每分钟更新。清单仅核对归属，文件内容未复验。" : "Live ledger, refreshed every minute. Manifest ownership only, files not retested."}</span>
      <div className={styles.controls}>
        <VInput value={term} maxLength={240} aria-label={zh ? "搜索科研证据" : "Search evidence"}
          placeholder={zh ? "项目、轮次、实验或评审" : "Project, round, experiment or review"}
          onChange={event => { setTerm(event.target.value); setPage(0); }} />
        <VButton density="compact" aria-pressed={rejected} onPress={() => { setRejected(!rejected); setPage(0); }}>
          {rejected ? (zh ? "显示全部" : "Show all") : (zh ? "只看驳回" : "Rejected only")}
        </VButton>
        <VButton density="compact" onPress={() => void refresh()}>{zh ? "刷新证据" : "Refresh evidence"}</VButton>
      </div>
      {failed ? <span role="alert">{zh ? "证据暂不可用" : "Evidence unavailable"}</span>
        : !data ? <span>{zh ? "正在检索…" : "Searching…"}</span>
        : !data.items.length && <span>{zh ? "没有匹配的实验或轮次" : "No matching records"}</span>}
      {data?.items.map(item => <article key={item.experimentId || item.roundId} className={styles.record}>
        <div className={styles.body}>
          <strong>{[item.project, item.roundTitle, item.title].filter(Boolean).join(" / ")}</strong>
          <span>{describe(item, zh)}</span>
          <span>{status(item.roundStatus, zh)} · {zh ? "已决 / 计划" : "Decided / planned"} {item.decided} / {item.planned}</span>
          <p>{item.objective}</p>
          <p>{item.summary || (zh ? "尚无评审摘要" : "No review yet")}</p>
          <code>{item.roundId} {item.experimentId}</code>
          <div className={styles.controls}>
            <VButton density="compact" onPress={() => onRound(item.roundId)}>{zh ? "在账本中筛选" : "Filter ledger"}</VButton>
          </div>
          <Draft item={item} zh={zh} />
        </div>
      </article>)}
      {(page > 0 || data?.hasMore) && <div className={styles.controls}>
        <VButton density="compact" isDisabled={!page} onPress={() => setPage(page - 1)}>{zh ? "上一页" : "Previous"}</VButton>
        <span>{page + 1}</span>
        <VButton density="compact" isDisabled={!data?.hasMore} onPress={() => setPage(page + 1)}>{zh ? "下一页" : "Next"}</VButton>
      </div>}
    </div>}
  </section>;
}

type Suggestions = Scope & {
  goal: string; agentId: string; agentName: string;
  sources: string; onChange?: (value: string) => void;
};

export function TaskEvidence({ teamId, zh, goal, agentId, agentName, sources, onChange }: Suggestions) {
  const query = goal.trim().slice(0, 240);
  const { data, failed } = useEvidence(teamId, { query, mode: "suggest", agentId, page: 0 }, query.length >= 2);
  if (query.length < 2) return null;
  if (failed) return <span role="status">{zh ? "暂时无法获取参考资料，可继续填写。" : "Suggestions unavailable. You can continue."}</span>;
  if (!data || (!data.items.length && !data.knowledge.length && !data.knowledgeUnavailable)) return null;

  function add(ref: string) {
    if (!onChange) return <code>{ref}</code>;
    const cited = sources.includes(ref);
    return <VButton type="button" density="compact" isDisabled={cited}
      onPress={() => onChange([sources, ref].filter(Boolean).join("\n"))}>
      {cited ? (zh ? "已引用" : "Added") : (zh ? "加入引用" : "Add reference")}
    </VButton>;
  }

  return <section className={styles.panel} aria-label={zh ? "相关经验" : "Related evidence"}>
    <strong>{zh ? "相关经验 · 使用前请核对" : "Related evidence · Review before use"}</strong>
    <span>{zh ? "仅引用来源编号和状态，不会自动附加正文。" : "Only references and status are included."}</span>
    {goal.trim().length > 240 && <span>{zh ? "按目标前 240 个字符匹配" : "Matching the first 240 characters"}</span>}
    {data.knowledgeUnavailable && <span>{zh ? "团队知识暂不可用" : "Team knowledge unavailable"}</span>}
    {data.knowledge.map(item => <div className={styles.body} key={item.baseId + "/" + item.itemId}>
      <strong>{item.title}</strong>
      <span>{agentName} · {zh ? "团队知识" : "Team knowledge"} · v{item.revision} · {item.updatedAt.slice(0, 10)}
        {item.sourceCount ? "" : (zh ? " · 缺来源" : " · No source")}</span>
      <p>{item.summary}</p>
      <code>{item.baseId} / {item.itemId}</code>
      {add([teamId, item.baseId, item.itemId, "v" + item.revision].join(" / "))}
    </div>)}
    {data.items.map(item => <div className={styles.body} key={item.experimentId}>
      <strong>{item.project} / {item.roundTitle} / {item.title}</strong>
      <span>{describe(item, zh)}</span>
      <p>{item.summary}</p>
      {add(reference(item, zh))}
    </div>)}
  </section>;
}

export function LedgerMatches({ teamId, zh, term, onRound }: Scope & { term: string; onRound: (id: string) => void }) {
  const { data, failed } = useEvidence(teamId, {
    query: term.trim().slice(0, 240), page: 0, mode: "archive",
  }, true);
  if (failed) return <span role="status">{zh ? "实时账本暂不可用" : "Live ledger unavailable"}</span>;
  if (!data?.items.length) return null;
  return <div className={styles.body}>
    <strong>{zh ? "实时账本 · 完整结果见科研证据归档" : "Live ledger · See archive for all matches"}</strong>
    {data.items.slice(0, 3).map(item => <div className={styles.controls} key={item.experimentId || item.roundId}>
      <span>{[item.project, item.roundTitle, item.title, describe(item, zh)].filter(Boolean).join(" / ")}</span>
      <VButton density="compact" onPress={() => onRound(item.roundId)}>{zh ? "定位轮次" : "Find round"}</VButton>
    </div>)}
  </div>;
}
