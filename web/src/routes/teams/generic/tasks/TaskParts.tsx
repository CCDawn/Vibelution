import styles from "./TaskParts.styles";
import { Check, CircleDot, ClipboardCheck, FileCheck2, ListChecks, Search, UserRound, UsersRound } from "lucide-react";
import { VNativeButton } from "../../../../components/vui";
import { memberName, type Flow, type WorkflowMember } from "../workflowModel";
import { kinds, scenarios, type Kind, type Task } from "./taskModel";
import { muted, accent, line } from "./task.styles";
export const actionIcons = { document: FileCheck2, analysis: Search, handoff: ListChecks };
export function IntentPicker({ kind, select }: { kind: Kind; select: (k: Kind) => void }) {
  return (
    <div className={styles.intents} role="group" aria-label="协作方式">
      {kinds.map((k) => {
        const Icon = actionIcons[k],
          selected = k === kind;
        return (
          <VNativeButton
            key={k}
            aria-pressed={selected}
            onClick={() => select(k)}
            className={styles.intent + (selected ? styles.selected : line + styles.hover)}
          >
            <span className={styles.title}>
              <Icon size={19} className={selected ? accent : muted} />
              <strong className={styles.titleText + (selected ? accent : "")}>{scenarios[k].name}</strong>
            </span>
            <span className={styles.outcome + muted}>{scenarios[k].outcome}</span>
            {selected && (
              <span className={styles.selectedIcon}>
                <Check size={12} strokeWidth={3} />
              </span>
            )}
          </VNativeButton>
        );
      })}
    </div>
  );
}
export function Steps({ flow, members, task }: { flow: Flow; members: WorkflowMember[]; task?: Task }) {
  return (
    <section aria-label={task ? "任务进度" : "预计分工"} className={styles.progress}>
      <h2 className={styles.progressTitle}>
        {task ? <ClipboardCheck size={17} /> : <UsersRound size={17} />}
        {task ? "任务进度" : "团队怎么分工"}
      </h2>
      <ol>
        {flow.steps.map((s, i) => {
          if (!task && !i) return null;
          const complete = task && (task.status === "completed" || task.current > i),
            active = task?.current === i && !complete,
            human = s.kind === "human" || s.kind === "input";
          const name = human ? (task ? "你" : "由你确认") : s.owner ? memberName(s.owner, members) : "系统";
          return (
            <li key={s.id} className={styles.step}>
              {i !== flow.steps.length - 1 && (
                <span className={styles.connector + (complete ? styles.completedLine : line)} />
              )}
              <span
                className={
                  styles.marker +
                  (complete
                    ? styles.completedMarker
                    : active || human
                      ? styles.activeMarker + accent
                      : styles.pendingMarker + line + " " + muted)
                }
              >
                {complete ? (
                  <Check size={15} />
                ) : human && task ? (
                  <UserRound size={15} />
                ) : active ? (
                  <CircleDot size={16} />
                ) : (
                  i
                )}
              </span>
              <div className={styles.description}>
                <div className={styles.stepTitle + (active || (!task && human) ? accent : "")}>{s.label}</div>
                <div className={styles.stepDetail + muted}>
                  {name}
                  {active && task?.status === "running" ? " · 处理中" : ""}
                  {active && task?.status === "waiting" ? " · 等待确认" : ""}
                </div>
              </div>
            </li>
          );
        })}
      </ol>
    </section>
  );
}
