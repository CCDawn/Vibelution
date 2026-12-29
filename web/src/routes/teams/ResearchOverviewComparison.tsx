import type { SantaResearch } from "../../api/kaggle";
import styles from "./ResearchOverviewComparison.styles";

type Text = (zh: string, en: string) => string;
type MetricValue = { label: string; value: number | null };

function finite(value: number | null): value is number {
  return typeof value === "number" && Number.isFinite(value);
}

function Comparison({ label, values, format }: {
  label: string;
  values: MetricValue[];
  format: Intl.NumberFormat;
}) {
  const observed = values.filter((entry): entry is { label: string; value: number } => finite(entry.value));
  if (!observed.length) return null;
  const scale = Math.max(0, ...observed.map(({ value }) => value));
  const drawBars = scale > 0 && observed.every(({ value }) => value >= 0);
  return (
    <figure className={styles.comparison}>
      <figcaption className={styles.heading}>{label}</figcaption>
      <ul>
        {observed.map(({ label: valueLabel, value }, index) => (
          <li key={valueLabel} className={styles.comparisonRow}>
            <span>{valueLabel}</span>
            <span className={drawBars ? styles.track : undefined} aria-hidden="true">
              {drawBars && <span className={index ? styles.result : styles.baseline}
                style={{ width: `${(value / scale) * 100}%` }} />}
            </span>
            <span>{format.format(value)}</span>
          </li>
        ))}
      </ul>
    </figure>
  );
}

export function SantaComparison({ state, text, format }: {
  state: SantaResearch;
  text: Text;
  format: Intl.NumberFormat;
}) {
  const last = state.rounds.at(-1);
  return <>
    <Comparison label={text("本地分数 · 基线与最佳", "Local score · baseline and best")}
      format={format} values={[
        { label: text("基线", "Baseline"), value: state.baseline },
        { label: text("最佳", "Best"), value: state.best },
      ]} />
    {last && <Comparison label={text(`第 ${last.round} 轮 · A/B 本地分数`, `Round ${last.round} · local A/B scores`)}
      format={format} values={[{ label: "A", value: last.a }, { label: "B", value: last.b }]} />}
  </>;
}
