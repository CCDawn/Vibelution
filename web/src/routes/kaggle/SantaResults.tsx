import { Fragment, useState, type ReactNode } from "react";
import { ArrowRightLeft, ChevronDown, ChevronRight, History } from "lucide-react";
import type { SantaResearch } from "../../api/kaggle";
import { VButton, VDialog, VPanel } from "../../components/vui";
import type { Trend } from "../teams/ResearchTrend";
import s from "./SantaResults.styles";

type Round = SantaResearch["rounds"][number];
type Row = { name: string; short: string; best: number; improved: number | null; saved: number | null; detail: ReactNode };
type Text = (cn: string, en: string) => string;
export const num = (v?: number | null) => v == null ? "—" : v.toLocaleString("en-US");

function Detail({ round: r, t }: { round: Round; t: Text }) {
  const plans = (r.plans ?? []).filter(Boolean);
  const hasReview = plans.some(line => line.startsWith("Astra 综合 · "));
  const verdict = r.verdict === "both" ? "A + B" : r.verdict === "none" ? t("无", "None") : r.verdict;
  return <>
    <dl>{[[t("路线 A", "Route A"), num(r.a)], [t("路线 B", "Route B"), num(r.b)], [t("组合", "Combined"), num(r.best)]]
      .map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
    <p>{t("改进题 ", "Improved ")}{num(r.improved)} · {t("重叠改进题 ", "Overlap ")}{num(r.overlap)}
      {verdict && t(" · 准入 ", " · Admitted ") + verdict}</p>
    {hasReview ? plans.map((line, index) => {
      const split = line.indexOf(" · ");
      return <p key={index}>
        {split > 0 ? <><b>{line.slice(0, split)}</b> · {line.slice(split + 3)}</> : line}
      </p>;
    }) : <p>{plans.join(" · ")}</p>}
    <p>{r.choice && <b>{r.choice === "stop" ? t("结束", "Stop") : t("继续", "Continue")} · </b>}{r.decision}</p>
  </>;
}

function Results({ rows, historical, t }: { rows: Row[]; historical: boolean; t: Text }) {
  const [expanded, expand] = useState<number>();
  const best = Math.min(...rows.map(r => r.best));
  const max = Math.max(1, ...rows.map(r => r.saved ?? 0));
  const title = historical ? t("历史实验", "Previous experiments") : t("逐轮决策", "Round decisions");
  const headers = [historical ? t("方案", "Method") : t("轮次", "Round"), t("总步数", "Steps"),
    historical ? t("较初始节省", "Saved vs. start") : t("本轮节省", "Saved"), t("改善题数", "Improved")];
  return <VPanel className={s.card} ariaLabel={title}>
    <div className={s.line}><h2><History/>{title}</h2><span className={s.count}>
      {rows.length}{historical ? t(" 个方案", " methods") : t(" 轮已复算", " evaluated")}
    </span></div>
    <div className={s.table} role="table" aria-label={title}>
      <div role="row" className={s.tr + " " + s.th}>
        {headers.map(h => <span role="columnheader" key={h}>{h}</span>)}
      </div>
      {rows.map((_, index) => {
        const i = rows.length - 1 - index;
        const r = rows[i];
        const open = expanded === i;
        return <Fragment key={i}>
          <div role="row" className={s.tr + (open ? " " + s.selected : "")}>
            <span role="cell">
              <VButton variant="ghost" className={s.opener} aria-expanded={open} onPress={() => expand(open ? undefined : i)}>
                {r.name}
              </VButton>
              {r.best === best && i === rows.findIndex(entry => entry.best === best) && <span className={s.best}>{t("最佳", "Best")}</span>}
            </span>
            <b role="cell">{num(r.best)}</b>
            <span role="cell" className={s.delta}>
              <i aria-hidden="true"><i style={{ width: (100 * Math.max(0, r.saved ?? 0) / max) + "%" }}/></i>{num(r.saved)}
            </span>
            <span role="cell">{num(r.improved)}</span>
            <span aria-hidden="true"><ChevronDown size={15}/></span>
          </div>
          {open && <div role="row" className={s.details} aria-label={r.name}>
            <div role="cell" aria-colspan={4}>{r.detail}</div>
          </div>}
        </Fragment>;
      })}
    </div>
  </VPanel>;
}

function Provenance({ t }: { t: Text }) {
  const [open, show] = useState(false);
  const title = t("数据来源", "Provenance");
  return <>
    <VButton variant="ghost" trailingIcon={<ChevronRight size={14}/>} onPress={() => show(true)}>{title}</VButton>
    {open && <VDialog title={title} open onOpenChange={show}>
      {t("历史方案来自独立实验，在相同的 1,000 道合成题上逐题复算。只用于本地对比，无法推算公榜排名。",
        "Independent methods replayed on the same 1,000 synthetic puzzles. These local results do not predict leaderboard rank.")}
    </VDialog>}
  </>;
}

export function useSantaResults(state: SantaResearch | undefined, t: Text) {
  const [picked, pick] = useState<string>();
  const history = state?.source === "dataset" ? [] : state?.proxyHistory ?? [];
  const historical = history.length > 0 && (!state?.runId || state.runId === picked);
  const base = historical ? history[0].steps : state?.baseline;
  const best = historical ? Math.min(...history.map(row => row.steps)) : state?.best;
  const saved = base != null && best != null ? base - best : null;
  const rows: Row[] = historical ? history.map((r, i) => ({
    name: r.name, short: r.name.slice(0, 2), best: r.steps, improved: i ? r.improved : null,
    saved: i ? history[0].steps - r.steps : null,
    detail: i ? t(`较初始方案，${r.improved} 题变短，${1000 - r.improved - r.worse} 题不变，${r.worse} 题变长。`,
      `Compared to the initial method, ${r.improved} shorter, ${1000 - r.improved - r.worse} unchanged, ${r.worse} longer.`)
      : t("同一套合成题的初始解。", "Initial solution on the same synthetic puzzles."),
  })) : (state?.rounds ?? []).filter(r => Number.isFinite(r.best)).map(r => ({
    name: t(`第 ${r.round} 轮`, `Round ${r.round}`), short: String(r.round),
    best: r.best, improved: r.improved, saved: r.stepsSaved ?? null, detail: <Detail round={r} t={t}/>,
  }));
  const points = rows.map(r => ({ label: r.name, short: r.short, values: [r.best, (base ?? r.best) - r.best] }));
  if (!historical && base != null) points.unshift({ label: t("对照", "Control"), short: t("对照", "Ref"), values: [base, 0] });
  const blind = state?.source === "dataset" && !!state.blindRows;
  const source = historical ? t("独立实验 · 同一套合成题", "Independent · Same synthetic puzzles")
    : blind ? t(`盲测仅优化 ${num(state.blindRows)} 题，整套题复算。结果不计入正式最佳，未提交。`,
        `Blind test on ${num(state.blindRows)} puzzles, scored on the full set. Excluded from the regular best. No submission.`)
    : state?.source === "dataset" && state.publicSteps != null
      ? t(`公开解 ${num(state.publicSteps)} 步 · 本批从核验后的逐题最优解起算，未提交。`,
        `Public solution ${num(state.publicSteps)} steps · Batch starts from verified per-puzzle bests. No submission.`)
    : state?.source === "dataset" ? t("已核验的本地题集，分数与差距仅供参考。", "Verified local dataset. Scores and gaps are for reference only.")
    : t("1,000 道合成题，无法推算公榜排名。", "1,000 synthetic puzzles. Leaderboard rank cannot be inferred.");
  const trend: Trend = {
    title: historical ? t("历史方案对比", "Previous experiments") : t("本批步数变化", "Steps by round"),
    metrics: [t("总步数", "Steps"), t("节省步数", "Saved")], points, source,
    empty: t("等待第一份复算结果", "Waiting for a verified result"),
    summary: [
      { label: historical ? t("历史最佳 · 步", "Previous best") : blind ? t("盲测最佳 · 步", "Blind test best") : t("本批最佳 · 步", "Batch best"), value: num(best),
        gain: base && saved && saved > 0 ? "↓ " + (100 * saved / base).toFixed(2) + "%" : undefined },
      { label: historical ? t("初始步数", "Initial") : state?.importedReference ? t("历史合成对照", "Prior synthetic run") : t("基线", "Baseline"), value: num(base) },
      { label: t("累计节省", "Total saved"), value: num(saved), highlight: true },
      state?.source === "dataset" && state.formalBest != null
        ? { label: t("正式最佳 · 步", "Regular best"), value: num(state.formalBest) }
        : { label: historical ? t("改善题数", "Improved") : t("上轮改善", "Last improved"),
        value: num(historical ? rows.find(r => r.best === best)?.improved : rows.at(-1)?.improved) },
    ],
    footer: state?.runId && history.length ? <VButton variant="ghost" icon={<ArrowRightLeft size={14}/>} onPress={() => pick(historical ? undefined : state.runId!)}>
      {historical ? t("返回本批", "Current batch") : t("查看历史对照", "Previous experiments")}
    </VButton> : historical ? <Provenance t={t}/> : null,
  };
  return { trend, records: rows.length > 0 && <Results key={historical ? "history" : state?.runId} rows={rows} historical={historical} t={t}/> };
}
