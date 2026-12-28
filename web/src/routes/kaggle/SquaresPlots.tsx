import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { readPuzzlePair, type Competition, type CouncilRound, type PuzzleLayout } from "../../api/kaggle";
import { VButton, VInput } from "../../components/vui";
import styles from "./SquaresPlots.styles";

const routes: Record<string, string> = {
  diagonal: "对角线", oblique: "斜带", corner: "角部构造", portfolio: "组合搜索",
  reinsert: "移除重插", compress: "轴向压缩", align: "整体旋转", sibling: "邻题迁移",
};

export function routeName(route: string | undefined, zh: boolean) {
  return route && zh ? routes[route] ?? route : route;
}

const arms = ["adaptive", "fixed"] as const;
const names = { adaptive: ["团队选路", "Team"], fixed: ["固定对照", "Control"] };
const colors = { adaptive: "var(--accent-cool)", fixed: "var(--state-success)" };

function Diagram({ layout, width, color, zh, title }: {
  layout: PuzzleLayout; width: number; color: string; zh: boolean; title: string;
}) {
  const { poses, side } = layout;
  const radius = poses.map(([, , a]) => (Math.abs(Math.cos(a)) + Math.abs(Math.sin(a))) / 2);
  function mid(axis: 0 | 1) {
    if (!poses.length) return 0;
    return (Math.min(...poses.map((p,i) => p[axis] - radius[i]))
      + Math.max(...poses.map((p,i) => p[axis] + radius[i]))) / 2;
  }
  const cx = mid(0), cy = mid(1);
  const scale = 156 / width;
  const box = (side ?? width) * scale;
  return <svg viewBox="0 0 180 180" role="img" aria-label={title} className={styles.drawing}>
    <g transform="translate(90 90)">
      <rect x={-box/2} y={-box/2} width={box} height={box} fill={color} fillOpacity=".045"
        stroke={color} strokeDasharray={side == null ? "4 3" : undefined}/>
      {poses.map(([x,y,angle], i) => <rect key={i}
        transform={`translate(${(x-cx)*scale} ${(cy-y)*scale}) rotate(${-angle*180/Math.PI})`}
        x={-scale/2} y={-scale/2} width={scale} height={scale}
        fill={color} fillOpacity={Math.abs(Math.sin(2*angle)) > .01 ? .88 : .32}
        stroke={color} strokeWidth={Math.min(1, scale/9)} />)}
      {side == null && <text textAnchor="middle" fill="currentColor" fontSize="13" y="4">
        {zh ? "未生成布局" : "No layout"}
      </text>}
    </g>
  </svg>;
}

export function LayoutPair({ item, runId, round, zh, evolution = false }: {
  item: Competition; runId: string; round: CouncilRound; zh: boolean; evolution?: boolean;
}) {
  const [puzzle, setPuzzle] = useState(0);
  const [draft, setDraft] = useState("");
  const query = useQuery({
    queryKey: ["kaggle-layout", item.teamId, item.researchProjectId, item.campaignId, item.snapshotId, runId, round.round, puzzle],
    queryFn: () => readPuzzlePair(item, runId, round.round, puzzle),
    staleTime: Infinity, retry: false, gcTime: 120000,
  });
  const pair = query.data;
  if (query.isError) return <div role="alert" className={styles.empty}>
    {zh ? "无法读取本轮布局，请刷新实验状态。" : "Layout unavailable. Refresh experiment status."}
    <VButton onPress={()=>void query.refetch()}>{zh ? "重试" : "Retry"}</VButton>
  </div>;
  if (!pair) return <div role="status" className={styles.empty}>{zh ? "读取复核布局…" : "Loading verified layouts…"}</div>;
  const fallback = Math.ceil(Math.sqrt(pair.puzzle));
  const width = Math.max(...arms.map(a => pair[a].side ?? fallback));
  const valid = /^\d{1,4}$/.test(draft) && Number(draft) >= 1 && Number(draft) <= 1000;
  const pick = (n:number) => { setPuzzle(n); setDraft(""); };
  const best = pair.gap > 0 ? "fixed" : "adaptive";
  return <div className={styles.figures}>
    <div className={styles.header}>
      <strong>{zh ? `第 ${pair.puzzle} 题` : `Puzzle ${pair.puzzle}`}</strong>
      <div className={styles.row}>
        <VButton variant="ghost" onPress={()=>pick(0)}>{zh ? "重点题" : "Focus"}</VButton>
        <VButton variant="secondary" onPress={()=>pick(10)}>#10</VButton>
        <div className={styles.field}>
          <VInput aria-label={zh ? "题号" : "Puzzle"} inputMode="numeric" placeholder="1–1000"
            value={draft} onChange={e=>setDraft(e.target.value)}
            onKeyDown={e=>{if(e.key==="Enter" && valid) pick(Number(draft));}}/>
        </div>
        <VButton onPress={()=>pick(Number(draft))} isDisabled={!valid}>{zh ? "查看" : "View"}</VButton>
      </div>
    </div>
    <div className={styles.plots}>
      {arms.map(arm=>{
        const data = pair[arm], title = evolution && arm === "adaptive" && round.winner
          ? (zh ? "入选候选 " : "Selected candidate ") + round.winner
          : names[arm][zh ? 0 : 1];
        return <figure key={arm} className={styles.plot}>
          <strong className={arm === "adaptive" ? styles.highlight : styles.ok}>{title} · {routeName(round[arm === "adaptive" ? "route" : "fixedRoute"],zh)}</strong>
          <span className={styles.score}>{round[arm]?.score?.toFixed(6)}</span>
          <Diagram layout={data} title={title + " #" + pair.puzzle} width={width} color={colors[arm]} zh={zh}/>
          <figcaption className={styles.small}>
            {data.side == null ? (zh ? "缺题按边长 " : "Fallback ") + fallback : (zh ? "边长 " : "Side ") + data.side.toFixed(8)}
            {" · "}{zh ? "覆盖 " : "Solved "}{data.covered}/1000
          </figcaption>
        </figure>;
      })}
    </div>
    <div className={styles.small}>
      {!evolution && <>
        {pair.gap === 0 ? (zh ? "本题同分" : "Tied puzzle") :
          names[best][zh?0:1] + (zh ? "在本题领先 " : " leads here by ") + Math.abs(pair.gap).toPrecision(6)}
        {" · "}
      </>}
      {evolution ? (zh ? "布局使用相同比例" : "Layouts share the same scale")
        : (zh ? "同一比例，分数越低越好" : "Same scale, lower score wins")}
    </div>
  </div>;
}

export function ScoreChart({ rounds, baseline, zh, evolution = false }: {rounds: CouncilRound[];baseline?: number;zh: boolean;evolution?: boolean}) {
  const values = arms.map(arm=>[baseline,...rounds.map(row=>row[arm]?.score)]);
  const scores = values.flat().filter((v):v is number=>v != null);
  if (!scores.length) return null;
  const low = Math.min(...scores), high = Math.max(...scores);
  const x = (i:number)=>45 + i*109;
  const y = (v:number)=>low === high ? 49 : 80 - 59*(v-low)/(high-low);
  return <div className={styles.chart}>
    <div className={styles.header}>
      <strong>{zh ? "各轮得分 ↓" : "Scores by round ↓"}</strong>
      <span className={styles.row}>
        <span className={styles.highlight}>● {evolution ? (zh ? "候选最优" : "Best candidate") : names.adaptive[zh?0:1]}</span>
        <span className={styles.ok}>◆ {names.fixed[zh?0:1]}</span>
      </span>
    </div>
    <svg viewBox="0 0 420 123" role="img" aria-label={zh?"各轮得分对比":"Score comparison"} className={styles.graphic}>
      {[21,50,80].map(v=><line key={v} x1="12" y1={v} x2="410" y2={v} stroke="var(--vui-border-subtle)" strokeDasharray="3 4"/>)}
      {[0,1,2,3].map(i=><text key={i} textAnchor="middle" fontSize="13" fill="currentColor" x={x(i)} y="117">
        {i ? (zh ? `第 ${i} 轮` : `Round ${i}`) : (zh?"起点":"Start")}
      </text>)}
      {arms.map((arm,k)=>values[k].map((value,i)=>{
        if(value == null) return null;
        const prev = values[k][i-1], color=colors[arm], same=values[1-k][i]===value;
        return <g key={arm+i}>
          {prev!=null && <line x1={x(i-1)} y1={y(prev)} x2={x(i)} y2={y(value)}
            stroke={color} strokeWidth={k ? 2 : 3} strokeDasharray={k ? "5 4" : undefined}/>}
          {k ? <path transform={`translate(${x(i)} ${y(value)})`} d="M0 -4 L4 0 0 4 -4 0Z" fill={color}/> :
            <circle cx={x(i)} cy={y(value)} r="5" stroke={color} fill="var(--bg-canvas)" strokeWidth="2"/>}
          {(!k || !same) && <text x={x(i)} y={y(value)+(same || value > (values[1-k][i] ?? -Infinity) ? -9 : 15)}
            fill={same?"currentColor":color} textAnchor="middle" fontSize="13">{value.toFixed(4)}</text>}
        </g>;
      }))}
    </svg>
  </div>;
}
