import { useId, useLayoutEffect, useRef, useState } from "react";
import { ChartNoAxesCombined, Info, Maximize2 } from "lucide-react";
import { VButton, VDialog, VPanel, VStateSurface } from "../../components/vui";
import s from "./ResearchTrend.styles";

export type Trend = {
  title: string;
  metrics: string[];
  points: { label: string; short?: string; values: number[] }[];
  summary: { label: string; value: string; gain?: string; highlight?: boolean }[];
  source: string;
  footer?: React.ReactNode;
  empty: string;
};

function Plot({ data, metric, large }: { data: Trend; metric: number; large?: boolean }) {
  const ref = useRef<HTMLDivElement>(null);
  const gradient = useId();
  const [width, resize] = useState(640);
  const [hover, select] = useState(-1);
  useLayoutEffect(() => {
    const observer = new ResizeObserver(([entry]) => resize(entry.contentRect.width));
    observer.observe(ref.current!);
    return () => observer.disconnect();
  }, []);

  const points = data.points;
  const values = points.map(point => point.values[metric]);
  const high = Math.max(...values);
  const low = Math.min(...values);
  const range = Math.max(1, high - low);
  const unit = 10 ** Math.floor(Math.log10(range / 3));
  const step = Math.max(1, ([1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find(n => n * unit >= range / 3.85) ?? 10) * unit);
  const bottom = Math.floor(low / step) * step;
  const top = Math.max(bottom + step, Math.ceil(high / step) * step);
  const narrow = width < 460;
  const h = large ? 330 : narrow ? 183 : width > 910 ? 246 : 214;
  const left = narrow ? 48 : 84;
  const right = narrow ? 24 : 38;
  const dx = Math.max(0, width - left - right) / Math.max(1, values.length - 1);
  const y = (v: number) => 22 + (top - v) / (top - bottom) * (h - 56);
  const x = (i: number) => values.length === 1 ? width / 2 : left + i * dx;
  const line = values.map((v, i) => x(i) + "," + y(v)).join(" ");
  const current = hover >= 0 && hover < values.length ? hover : values.length - 1;
  const num = (n: number) => n.toLocaleString("en-US");
  const label = (i: number) => [points[i].label, data.metrics[metric], num(values[i])].join(" ");
  const stride = Math.max(1, Math.ceil((narrow ? 28 : 69) / Math.max(1, dx)));
  return <div ref={ref} className={s.plot} onMouseLeave={() => select(-1)}>
    <svg width="100%" height={h} role="img" aria-label={values.map((_, i) => label(i)).join(", ")}>
      <defs><linearGradient id={gradient} x1="0" y1="0" x2="0" y2="1">
        <stop stopColor="var(--blue)" stopOpacity=".21"/><stop offset="1" stopColor="var(--blue)" stopOpacity=".018"/>
      </linearGradient></defs>
      {Array.from({ length: Math.round((top - bottom) / step) + 1 }, (_, i) => bottom + i * step).map(v =>
        <g key={v}>
          <line x1={narrow ? left : left - 25} x2={width - right + 3} y1={y(v)} y2={y(v)} stroke="var(--grid)" strokeDasharray="4 5"/>
          <text x={narrow ? left - 8 : left - 35} y={y(v) + 4} textAnchor="end">{num(v)}</text>
        </g>)}
      {values.length > 1 && <>
        <polygon points={line + " " + x(values.length - 1) + "," + (h - 34) + " " + left + "," + (h - 34)} fill={"url(#" + gradient + ")"}/>
        <polyline points={line} stroke="var(--blue)" strokeWidth={2.65} strokeLinejoin="round" fill="none" strokeLinecap="round"/>
      </>}
      {values.map((v, i) => <g key={i}>
        <circle cx={x(i)} cy={y(v)} r={i === current ? 10 : 0} fill="var(--blue)" opacity=".15"/>
        <circle cx={x(i)} cy={y(v)} r={i === current ? 5 : 4} fill={i === current ? "var(--blue)" : "var(--panel)"}
          stroke={i === current ? "var(--panel)" : "var(--blue)"} strokeWidth="2.4"/>
        {!narrow && dx > 74 && i !== current && <text x={x(i)} y={y(v) - 13} className={s.plotLabel} textAnchor="middle">{num(v)}</text>}
        {(values.length - 1 - i) % stride === 0 && <text x={x(i)} y={h - 8} textAnchor="middle" className={i === current ? s.focusTick : ""}>
          {(narrow || dx < 90) ? points[i].short ?? points[i].label : points[i].label}
        </text>}
      </g>)}
    </svg>
    <span className={s.tip} style={{ left: Math.max(34, Math.min(width - 35, x(current))),
      top: y(values[current]) > 41 ? y(values[current]) - 39 : y(values[current]) + 10 }}>{num(values[current])}</span>
    {values.map((_, i) => <VButton key={i} className={s.hit} aria-label={label(i)} onPointerEnter={() => select(i)}
      onPress={() => select(i)} onFocus={() => select(i)} onBlur={() => select(-1)}
      style={{ left: x(i), width: Math.max(24, dx - 3) }} variant="ghost"/>)}
  </div>;
}

export function ResearchTrend({ data, zh }: { data: Trend; zh: boolean }) {
  const [selection, choose] = useState(0);
  const [large, enlarge] = useState(false);
  const metric = selection < data.metrics.length ? selection : 0;
  const expand = zh ? "放大图表" : "Expand chart";
  return <VPanel className={s.card + " " + s.primary} ariaLabel={data.title}>
    <div className={s.line}>
      <h2><ChartNoAxesCombined/>{data.title}</h2>
      {!!data.points.length && <div className={s.tools}>
        {data.metrics.length > 1 && <div className={s.segment} role="group" aria-label={zh ? "指标" : "Metric"}>
          {data.metrics.map((name, i) => <VButton key={name} variant="ghost" aria-pressed={i === metric}
            onPress={() => choose(i)}>{name}</VButton>)}
        </div>}
        <VButton aria-label={expand} className={s.icon} variant="ghost" onPress={() => enlarge(true)}><Maximize2/></VButton>
      </div>}
    </div>
    <div className={s.scores}>
      {data.summary.map(({ label, value, gain, highlight }, i) => <div key={label}>
        <small>{label}</small>
        {i === 0 ? <div className={s.big}>{value}{gain && <span className={s.gain}>{gain}</span>}</div>
          : <b className={highlight ? s.greenText : ""}>{value}</b>}
      </div>)}
    </div>
    {data.points.length ? <Plot data={data} metric={metric}/> : <VStateSurface density="compact" tone="empty" title={data.empty}/>}
    <div className={s.source}><span><Info/>{data.source}</span>{data.footer}</div>
    {large && !!data.points.length && <VDialog open onOpenChange={enlarge} title={data.title + " · " + data.metrics[metric]} size="xl">
      <div className={s.workspace}><Plot data={data} metric={metric} large/></div>
    </VDialog>}
  </VPanel>;
}
