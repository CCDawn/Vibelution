import styles from "./ResearchComparison.styles";
import type { Evidence, Metric, RunView } from "../../../api/autonomousResearch";
import { VSurface } from "../../../components/vui";
import type { ResearchCopy } from "./researchCopy";

type Reading = { candidate: string; evidence: Evidence; metric: Metric; trialIndex: number };

function finiteValues({ value, baseline }: Metric) {
  return [value, baseline].filter((entry): entry is number => entry != null && Number.isFinite(entry));
}

function MetricBar({ label, value, min, max, baseline, unavailable, format }: {
  label: string;
  value: number | null;
  min: number;
  max: number;
  baseline?: boolean;
  unavailable: string;
  format: Intl.NumberFormat;
}) {
  const available = value != null && Number.isFinite(value);
  const scale = Math.max(Math.abs(min), Math.abs(max)) || 1;
  const span = (max / scale) - (min / scale) || 1;
  const left = (((Math.min(0, value ?? 0) - min) / scale) / span) * 100;
  const width = (Math.abs((value ?? 0) / scale) / span) * 100;
  return (
    <div className={styles.metric}>
      <span>{label}</span>
      <div aria-hidden="true" className={styles.track}>
        {available && (
          <div
            className={baseline
              ? styles.baseline
              : styles.candidate}
            style={{ insetInlineStart: `${left}%`, width: `${width}%` }}
          />
        )}
      </div>
      <span className={styles.value}>{available ? format.format(value) : unavailable}</span>
    </div>
  );
}

export function ResearchComparison({ trials, copy, locale }: {
  trials: RunView["trials"];
  copy: ResearchCopy;
  locale: string;
}) {
  const groups = new Map<string, Reading[]>();
  trials.forEach(({ candidate, evidence }, trialIndex) => {
    evidence.metrics.forEach((metric) => {
      // Compare only the same metric, unit, direction and evidence source/scope.
      const key = JSON.stringify([metric.name, metric.unit, metric.direction, evidence.source, evidence.scope]);
      const readings = groups.get(key) ?? [];
      readings.push({ candidate, evidence, metric, trialIndex });
      groups.set(key, readings);
    });
  });
  const format = new Intl.NumberFormat(locale, { maximumSignificantDigits: 7 });

  return (
    <section className={styles.section}>
      <h4 className={styles.title}>{copy.comparison}</h4>
      {groups.size === 0 && <p className={styles.muted}>{copy.unavailable}</p>}
      {Array.from(groups, ([key, readings]) => {
        const { metric, evidence } = readings[0];
        const values = readings.flatMap(({ metric }) => finiteValues(metric));
        const min = Math.min(0, ...values);
        const max = Math.max(0, ...values);
        return (
          <VSurface as="div" tone="row" key={key} className={styles.section}>
            <h5 className={styles.heading}>
              {metric.name}{metric.unit && ` (${metric.unit})`}
              <span className={styles.direction}> · {copy.directions[metric.direction]}</span>
            </h5>
            <p className={styles.source}>{copy.scopes[evidence.scope]} · {evidence.source}</p>
            <ol className={styles.section}>
              {readings.map(({ candidate, metric, evidence, trialIndex }, index) => (
                <li key={index} className={styles.item}>
                  <p className={styles.name}>
                    {trialIndex + 1}. {candidate}
                    {evidence.samples != null && ` · ${copy.samples(evidence.samples)}`}
                  </p>
                  <MetricBar label={copy.baseline} value={metric.baseline} baseline min={min} max={max} unavailable={copy.unavailable} format={format} />
                  <MetricBar label={copy.candidate} value={metric.value} min={min} max={max} unavailable={copy.unavailable} format={format} />
                </li>
              ))}
            </ol>
          </VSurface>
        );
      })}
    </section>
  );
}
