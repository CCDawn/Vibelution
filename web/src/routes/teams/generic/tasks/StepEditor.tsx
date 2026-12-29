import styles from "./StepEditor.styles";
import { useState } from "react";
import { PencilLine } from "lucide-react";
import { VButton, VDialog, VInput, VTextarea } from "../../../../components/vui";
import { FlowEditor } from "../FlowEditor";
import type { Flow, WorkflowMember } from "../workflowModel";
import { control, focusText, info, primary } from "./task.styles";

export function StepEditor({
  flow,
  members,
  apply,
}: {
  flow: Flow;
  members: WorkflowMember[];
  apply: (draft: Flow) => void;
}) {
  const [editor, setEditor] = useState<Flow>();
  const [selected, setSelected] = useState("");
  const step = editor?.steps.find((s) => s.id === selected);
  const valid = editor?.steps.every((s) => s.label.trim());
  function update(changes: { label?: string; instruction?: string }) {
    if (editor) setEditor({ ...editor, steps: editor.steps.map((s) => (s.id === selected ? { ...s, ...changes } : s)) });
  }
  return (
    <>
      <VButton
        className={control}
        icon={<PencilLine size={15} />}
        onClick={() => {
          setEditor(flow);
          setSelected(flow.steps[1].id);
        }}
      >
        编辑流程步骤
      </VButton>
      <VDialog
        open={!!editor}
        onOpenChange={(open) => {
          if (!open) setEditor(undefined);
        }}
        title="编辑流程步骤"
        description="选择步骤，修改名称或执行要求。应用后，记得保存分工。"
        className={styles.dialog}
        footer={
          <>
            <VButton className={control} onClick={() => setEditor(undefined)}>
              取消
            </VButton>
            <VButton
              className={primary}
              variant="primary"
              isDisabled={!valid}
              onClick={() => {
                if (editor) apply(editor);
                setEditor(undefined);
              }}
            >
              应用修改
            </VButton>
          </>
        }
      >
        {editor && step && (
          <div className={styles.editor}>
            <div className={styles.canvas}>
              <FlowEditor
                flow={editor}
                selectedId={selected}
                mode="design"
                members={members}
                onSelect={setSelected}
                onAdd={() => {}}
              />
            </div>
            <div className={styles.fields}>
              <label htmlFor="step-title" className={styles.label}>
                步骤名称
              </label>
              <VInput
                maxLength={160}
                className={control}
                id="step-title"
                value={step.label}
                onChange={(e) => update({ label: e.target.value })}
              />
              {!valid && (
                <p role="alert" className={styles.error}>
                  每个步骤都需要名称。
                </p>
              )}
              <label htmlFor="step-task" className={styles.instructionLabel}>
                执行要求
              </label>
              <VTextarea
                maxLength={8000}
                className={focusText}
                rows={4}
                id="step-task"
                value={step.instruction}
                onChange={(e) => update({ instruction: e.target.value })}
              />
              <p className={info}>这里只修改本团队的分工和执行要求。完整编排请打开高级流程。</p>
            </div>
          </div>
        )}
      </VDialog>
    </>
  );
}
