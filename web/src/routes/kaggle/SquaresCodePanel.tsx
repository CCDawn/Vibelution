import { useState } from "react";
import type { CouncilRound } from "../../api/kaggle";
import { VButton, VStatusChip } from "../../components/vui";
import styles from "./SquaresCodePanel.styles";

const programRoles = ["method", "engineer"] as const;

export function SquaresCodePanel({ rounds, roleLabel, zh }: {
  rounds: CouncilRound[]; roleLabel: (role: string) => string; zh: boolean;
}) {
  const [selected, select] = useState<number>();
  const round = rounds.find(entry => entry.round === selected) ?? rounds.at(-1);
  const title = zh ? "代码迭代与调试" : "Code iterations and debugging";

  return <section aria-label={title} className={styles.panel}>
    <div className={styles.heading}>
      <h3 className={styles.title}>{title}</h3>
      {rounds.length > 0 && <div className={styles.row} role="group" aria-label={zh ? "代码历史" : "Code history"}>
        {rounds.map(entry => <VButton key={entry.round}
          variant={selected === entry.round ? "secondary" : "ghost"}
          aria-pressed={selected === entry.round}
          onPress={() => select(entry.round)}>
          {zh ? `代码 · 第 ${entry.round} 轮` : `Code · Round ${entry.round}`}
        </VButton>)}
        <VButton variant={selected === undefined ? "secondary" : "ghost"}
          aria-pressed={selected === undefined} onPress={() => select(undefined)}>
          {zh ? "最新代码" : "Latest code"}
        </VButton>
      </div>}
    </div>
    {round ? <SquaresRoundCode key={round.round} round={round} roleLabel={roleLabel} zh={zh} />
      : <p className={styles.note}>{zh ? "等待首轮代码" : "Waiting for the first code iteration"}</p>}
  </section>;
}

export function SquaresRoundCode({ round, roleLabel, zh }: {
  round: CouncilRound; roleLabel: (role: string) => string; zh: boolean;
}) {
  const diagnostics = round.diagnostics ?? [];
  return <div className={styles.stack}>
      <div className={styles.programs}>
        {programRoles.map((role, index) => {
          const program = round.programs?.[role];
          const name = (index === 0 ? "A" : "B") + " · " + roleLabel(role);
          if (!program) return <div key={role} className={styles.card}>
            <div className={styles.row}>
              <strong>{name}</strong>
              <VStatusChip tone="neutral">{zh ? "暂无代码" : "No code yet"}</VStatusChip>
            </div>
          </div>;
          return <details key={role} className={styles.card}>
            <summary className={styles.summary}>
              {name} · <span title={program.sha256}>{program.sha256.slice(0, 10)}</span>
              {" · "}{zh ? "查看 Python" : "View Python"}
            </summary>
            <p className={styles.note}>
              {zh ? "目标题号" : "Targets"} · {program.targets.join(", ") || "—"}
              {program.parent && <> · {zh ? "源版本" : "Parent"} <span title={program.parent}>{program.parent.slice(0, 10)}</span></>}
            </p>
            <pre className={styles.source} tabIndex={0}><code>{program.source}</code></pre>
          </details>;
        })}
      </div>
      {diagnostics.length > 0 && <details className={styles.card}>
        <summary className={styles.summary}>
          {zh ? "调试记录" : "Diagnostics"} · {diagnostics.length}
        </summary>
        <ul className={styles.diagnostics}>
          {diagnostics.map(({role, message}, index) => <li key={index}>
            <strong>{roleLabel(role)}</strong> · {message}
          </li>)}
        </ul>
      </details>}
  </div>;
}
