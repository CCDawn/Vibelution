import styles from "./Assignment.styles";
import { useState } from "react";
import { ArrowLeft, GitBranch } from "lucide-react";
import { VButton, VStringSelect } from "../../../../components/vui";
import type { Flow } from "../workflowModel";
import { assignmentIssue } from "./taskModel";
import { StepEditor } from "./StepEditor";
import { control, selectControl, heading, info, line, muted, primary } from "./task.styles";
import { IntentPicker } from "./TaskParts";
import type { Actions } from "./TaskComposer";

export function Assignment({
  flow,
  members,
  kind,
  select,
  go,
  busy,
  block,
  setup,
  advanced,
  save,
}: Actions & { save: (draft: Flow) => void }) {
  const [draft, setDraft] = useState(flow);
  const issue = assignmentIssue(draft, members);
  const ownerOptions = members.map(member => ({
    value: member.id,
    label: member.name + (member.available ? "" : "（不可用）"),
    disabled: !member.available,
  }));
  function assign(id: string, owner: string) {
    setDraft({
      ...draft,
      steps: draft.steps.map((step) =>
        step.id === id || (kind === "handoff" && [id, step.id].every((key) => key === "review" || key === "assign"))
          ? { ...step, owner }
          : step,
      ),
    });
  }
  return (
    <>
      <div className={styles.header}>
        <VButton
          variant="ghost"
          className={control + styles.back}
          icon={<ArrowLeft size={16} />}
          onClick={() => go("start")}
        >
          返回发起协作
        </VButton>
        <VButton className={control} icon={<GitBranch size={15} />} onClick={advanced}>
          高级流程
        </VButton>
      </div>
      <h1 className={heading}>流程与分工</h1>
      <p className={styles.intro + info}>指定每一步的负责人。保存后供团队下次使用，已发起的任务保留原分工。</p>
      <IntentPicker kind={kind} select={select} />
      {block ? (
        <div className={styles.blocked}>
          <p className={info}>{block}</p>
          <VButton variant="primary" className={primary} onClick={setup}>
            查看团队成员
          </VButton>
        </div>
      ) : (
        <>
          <div className={styles.stepsHeader}>
            <strong className={styles.stepsTitle}>协作步骤</strong>
            <StepEditor flow={draft} members={members} apply={setDraft} />
          </div>
          <div className={styles.list}>
            {draft.steps.map((s, i) => (
              <div className={styles.step + line} key={s.id}>
                <div className={styles.stepContent}>
                  <span className={styles.stepNumber + muted}>{String(i + 1).padStart(2, "0")}</span>
                  <div>
                    <h3 className={styles.stepLabel}>{s.label}</h3>
                    <p className={info}>{s.instruction}</p>
                  </div>
                </div>
                {s.kind === "agent" || (s.kind === "output" && s.owner) ? (
                  <VStringSelect
                    className={selectControl}
                    value={s.owner}
                    ariaLabel={s.label + "负责人"}
                    placeholder={ownerOptions.find(option => option.value === s.owner)?.label ?? "请选择负责人"}
                    onValueChange={value => assign(s.id, value)}
                    options={ownerOptions}
                  />
                ) : (
                  <span className={info}>{s.owner ? "你" : "系统"}</span>
                )}
              </div>
            ))}
          </div>
          {issue && (
            <p role="alert" className={styles.error}>
              {issue}
            </p>
          )}
          <div className={styles.actions}>
            <VButton className={control} onClick={() => go("start")}>
              取消
            </VButton>
            <VButton variant="primary" className={primary} isPending={busy} isDisabled={!!issue} onClick={() => save(draft)}>
              保存分工并返回
            </VButton>
          </div>
        </>
      )}
    </>
  );
}
