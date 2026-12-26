import styles from "./ResearchProgressSummary.styles";
import { VButton, VStatusChip } from "../../../components/vui";
import type { ResearchWorkflowCurrentTask } from "./researchWorkflowContextModel";
import { STATUS_LABEL, STATUS_TONE } from "./researchTaskPresentation";

export function ResearchProgressSummary({ goal, task, reviews, selected, onEvidence }: {
  goal: string;
  task: ResearchWorkflowCurrentTask;
  reviews: number;
  selected?: number;
  onEvidence: () => void;
}) {
  const pending = ["blocked", "recoverable_error", "waiting_user", "failed_to_dispatch"].includes(task.status);
  const reason = task.commandAction?.disabledReason;
  const next = task.retryAction?.label || (!reason && task.commandAction?.label) || task.navigationAction?.label;
  const progress = task.progress;
  return (
    <dl className={styles.overview}>
      <div><dt>研究目标</dt><dd>{goal}</dd></div>
      <div>
        <dt>当前进度</dt>
        <dd className={styles.row}>
          <VStatusChip tone={STATUS_TONE[task.status]}>{STATUS_LABEL[task.status]}</VStatusChip>
          {task.title}
          {progress && progress.total > 0 ? <span>{progress.label} {progress.current}/{progress.total}</span> : null}
        </dd>
      </div>
      <div>
        <dt>实验结果</dt>
        <dd className={styles.row}>
          {selected != null ? "已选假说 " + selected + " 项 · " : null}有效评审 {reviews} 轮
          <VButton density="compact" variant="secondary" onClick={onEvidence}>查看题目证据</VButton>
        </dd>
      </div>
      <div><dt>待处理问题</dt><dd>{reason || (pending ? task.detail || task.title : "暂无待处理事项")}</dd></div>
      <div><dt>下一步</dt><dd>{next || (pending || reason ? "查看当前任务详情" : task.status === "completed" ? "查看题目证据" : task.detail || "等待进度更新")}</dd></div>
    </dl>
  );
}
