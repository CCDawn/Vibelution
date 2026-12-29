import styles from "./TaskDetail.styles";
import { useState } from "react";
import { LazyConversationMarkdownRenderer } from "../../../../components/conversation/LazyConversationMarkdownRenderer";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, Check, ClipboardList, Download, LoaderCircle, RotateCcw, Square, Undo2 } from "lucide-react";
import { VButton, VConfirmDialog, VRouteLinkButton, VTextarea } from "../../../../components/vui";
import { listTeamFlowArtifacts, teamFlowKeys } from "../../../../api/genericTeamWorkflows";
import type { TeamFlowArtifact } from "../../../../api/types/genericTeamWorkflow";
import { memberName, type WorkflowMember } from "../workflowModel";
import { WorkflowArtifactDialog } from "../WorkflowArtifactDialog";
import { agentCenterConfigRoute } from "../../../agentCenterRoutes";
import { taskTeamParams } from "../workspaceRouteModel";
import { taskKind, taskTitle, type Task } from "./taskModel";
import type { useTaskWorkspace } from "./useTaskWorkspace";
import { type View } from "./TaskComposer";
import { accent, box, control, focusText, heading, info, line, muted, primary, columns } from "./task.styles";
import { Steps } from "./TaskParts";
import { hasReviewEvidence, latestArtifacts } from "./taskArtifacts";

function download(task: Task, rows: TeamFlowArtifact[]) {
  const text = [task.flow.name, ...rows.map((row) => row.label + "\n" + row.content)].join("\n\n");
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([text], { type: "text/plain;charset=utf-8" }));
  link.download = "团队任务-" + task.id + ".txt";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}
type Props = {
  task: Task;
  members: WorkflowMember[];
  go: (view: View) => void;
  workspace: ReturnType<typeof useTaskWorkspace>;
  refill?: () => void;
};
export function TaskDetail({ task, members, go, workspace, refill }: Props) {
  const [revising, setRevising] = useState(false),
    [reason, setReason] = useState(""),
    [showAll, setShowAll] = useState(false);
  const [confirm, setConfirm] = useState<"stop" | "retry" | "refill" | null>(null);
  const { busy, command } = workspace;
  const step = task.flow.steps[task.current];
  const completed = task.status === "completed",
    waiting = task.status === "waiting",
    running = task.status === "running",
    failed = task.status === "failed";
  const artifacts = useQuery({
    queryKey: [...teamFlowKeys.artifacts(task.teamId, task.id), task.revision],
    queryFn: ({ signal }) => listTeamFlowArtifacts(task.teamId, task.id, signal),
    enabled: completed || waiting,
  });
  const rows = latestArtifacts(task, artifacts.data?.artifacts ?? []);
  const ready = artifacts.isSuccess && hasReviewEvidence(task, rows);
  const lastAttempt = task.attempts?.at(-1);
  const canDownload =
    completed && artifacts.isSuccess && rows.length > 0 && rows.some((row) => row.nodeId === lastAttempt?.nodeId);
  const reasonRequired = Boolean(step?.returnTo);
  async function revise() {
    if (reasonRequired && !reason.trim()) return;
    if (await command(task, "revise", reason.trim())) {
      setReason("");
      setRevising(false);
    }
  }
  const latest = task.attempts?.filter((a) => a.nodeId === step?.id).at(-1);
  const sessionUrl = latest?.sessionId
    ? "/chat?" + new URLSearchParams({ session: latest.sessionId, turn: latest.turnId || "" })
    : "";
  return (
    <>
      <VButton
        variant="ghost"
        className={control + styles.back}
        icon={<ArrowLeft size={15} />}
        onClick={() => go("history")}
      >
        任务记录
      </VButton>
      <p className={styles.flowName + accent}>{task.flow.name}</p>
      <h1 className={heading + styles.title}>{taskTitle(task)}</h1>
      <div className={styles.content + columns}>
        <div className={styles.main}>
          <div role="status" className={styles.status}>
            <h2 className={styles.statusTitle}>
              {completed ? (
                <Check size={21} className={styles.complete} />
              ) : waiting ? (
                <ClipboardList size={20} className={styles.waiting} />
              ) : running ? (
                <LoaderCircle size={19} className={styles.running + accent} />
              ) : null}
              {completed
                ? "已完成 · 交付结果"
                : waiting
                  ? "请确认本次结果"
                  : failed
                    ? "执行失败"
                    : running
                      ? task.stopRequested
                        ? "正在停止"
                        : step?.owner && step.kind !== "input"
                          ? memberName(step.owner, members) + "正在处理"
                          : "正在推进任务"
                      : "任务已停止"}
            </h2>
            <p className={styles.statusInfo + info}>
              {completed
                ? "可从任务记录重新打开本次结果。"
                : waiting
                  ? "请核对最新结果。展开各步骤可查看原文，也可以退回补充。"
                  : failed
                    ? task.error || "请查看本次会话，核对失败原因后再重试。"
                    : running
                      ? (step?.label || "整理结果") + "。可从任务记录随时返回。"
                      : "已提交的内容保留在任务记录中。"}
            </p>
            {failed && latest?.agentId && (
              <VRouteLinkButton
                variant="ghost"
                to={agentCenterConfigRoute({
                  agentId: latest.agentId,
                  configSection: "models",
                  returnLabel: "teams",
                  returnTo: `/teams?${taskTeamParams(task.teamId, "detail", taskKind(task.flow), task.id)}`,
                })}
              >
                检查成员模型配置
              </VRouteLinkButton>
            )}
            {sessionUrl && (
              <VRouteLinkButton variant="ghost" to={sessionUrl}>
                打开当前会话
              </VRouteLinkButton>
            )}
          </div>
          {(completed || waiting) && (
            <>
              {artifacts.isPending ? (
                <p role="status">正在读取本轮产物…</p>
              ) : (
                <>
                  {(artifacts.isError || (!ready && waiting) || (!canDownload && completed)) && (
                    <div role="alert" className={styles.error}>
                      {artifacts.error?.message || "没有读到完整的本轮产物，请核对原生会话。"}
                      <VButton onClick={() => void artifacts.refetch()}>重新读取产物</VButton>
                    </div>
                  )}
                  {[...rows].reverse().map((row, i) => (
                    <details open={i === 0} key={row.turnId} className={box + styles.artifact}>
                      <summary className={styles.artifactLabel}>{row.label}</summary>
                      <div tabIndex={0} aria-label={row.label + "内容"} className={styles.markdown}>
                        <LazyConversationMarkdownRenderer content={row.content} language="zh" renderImage={(alt) => alt} />
                      </div>
                      {row.chatUrl?.startsWith("/chat?") && (
                        <VRouteLinkButton variant="ghost" to={row.chatUrl} className={styles.session}>
                          查看原生会话
                        </VRouteLinkButton>
                      )}
                    </details>
                  ))}
                </>
              )}
            </>
          )}
          {task.revisionNotes?.map((note, i) => (
            <p key={note.createdAt} className={styles.note + info}>
              第 {i + 1} 次退回 · {note.reason}
            </p>
          ))}
          {waiting &&
            (revising ? (
              <div className={styles.revise}>
                <label htmlFor="reason" className={styles.label}>
                  退回原因{!reasonRequired ? "（选填）" : ""}
                </label>
                <VTextarea
                  autoFocus
                  id="reason"
                  rows={3}
                  maxLength={1000}
                  className={focusText}
                  value={reason}
                  onChange={(e) => setReason(e.target.value)}
                  placeholder="说明需要补充或修改的地方…"
                />
                <div className={styles.reviseActions}>
                  <VButton className={control} onClick={() => setRevising(false)}>
                    取消
                  </VButton>
                  <VButton
                    variant="primary"
                    className={primary}
                    isDisabled={busy || (reasonRequired && !reason.trim())}
                    onClick={() => void revise()}
                  >
                    提交退回要求
                  </VButton>
                </div>
              </div>
            ) : (
              <div className={styles.approvalActions}>
                <VButton className={control} icon={<Undo2 size={15} />} onClick={() => setRevising(true)}>
                  退回补充
                </VButton>
                <VButton
                  className={primary}
                  variant="primary"
                  icon={<Check size={16} />}
                  isDisabled={!ready || busy}
                  onClick={() => void command(task, "confirm")}
                >
                  确认并交付
                </VButton>
              </div>
            ))}
          <div className={styles.actions}>
            {(running || waiting) && (
              <VButton
                className={control}
                isDisabled={busy || task.stopRequested}
                icon={<Square size={13} />}
                onClick={() => setConfirm("stop")}
              >
                停止任务
              </VButton>
            )}
            {failed && (
              <VButton
                variant="primary"
                className={primary}
                isDisabled={busy || task.stopRequested}
                onClick={() => setConfirm("retry")}
              >
                重试当前步骤
              </VButton>
            )}
            {completed && (
              <>
                <VButton
                  variant="primary"
                  className={primary}
                  isDisabled={!canDownload}
                  icon={<Download size={15} />}
                  onClick={() => download(task, rows)}
                >
                  下载结果
                </VButton>
                <VButton className={control} onClick={() => go("start")}>
                  发起新任务
                </VButton>
              </>
            )}
            {task.status === "stopped" && refill && (
              <VButton className={control} icon={<RotateCcw size={15} />} onClick={() => setConfirm("refill")}>
                重新填写
              </VButton>
            )}
            {!!task.attempts?.length && (
              <VButton variant="ghost" className={control} onClick={() => setShowAll(true)}>
                全部产物与会话
              </VButton>
            )}
          </div>
          <details className={styles.submission + line}>
            <summary className={styles.submissionTitle + muted}>查看提交的内容</summary>
            {task.flow.fields.map(
              (f) =>
                task.values[f.id] && (
                  <div key={f.id} className={styles.session}>
                    <strong>{f.label}</strong>
                    <p className={styles.value + info}>{task.values[f.id]}</p>
                  </div>
                ),
            )}
          </details>
        </div>
        <Steps members={members} flow={task.flow} task={task} />
      </div>
      <WorkflowArtifactDialog teamId={task.teamId} run={task} open={showAll} onOpenChange={setShowAll} />
      <VConfirmDialog
        open={confirm !== null}
        title={confirm === "retry" ? "重试当前步骤？" : confirm === "refill" ? "用本次内容替换草稿？" : "停止本次任务？"}
        description={
          confirm === "retry"
            ? "请先核对已有结果。重试可能重复执行外部操作，并产生模型费用。"
            : confirm === "refill"
              ? "原有记录会保留，本类任务的草稿将被替换。"
              : "已提交的内容仍可在任务记录找回。"
        }
        confirmLabel={confirm === "retry" ? "确认重试" : confirm === "refill" ? "替换草稿" : "停止任务"}
        cancelLabel="取消"
        tone={confirm === "stop" ? "danger" : "neutral"}
        onCancel={() => setConfirm(null)}
        onConfirm={() => {
          if (confirm === "refill") refill?.();
          else if (confirm) void command(task, confirm);
          setConfirm(null);
        }}
      />
    </>
  );
}
