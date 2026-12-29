import styles from "./TaskComposer.styles";
import { useState } from "react";
import { ArrowRight, FileText, History, MessageSquareText, SlidersHorizontal, ChevronRight, GitBranch } from "lucide-react";
import { VButton, VConfirmDialog, VInput, VNativeButton, VStringSelect, VTextarea } from "../../../../components/vui";
import { missingInputLabels, type Flow, type WorkflowMember } from "../workflowModel";
import {
  assignmentIssue,
  inputIssue,
  placeholders,
  scenarios,
  statusText,
  taskKind,
  taskTitle,
  type Kind,
  type Task,
  type Values,
} from "./taskModel";
import { accent, box, control, selectControl, focusText, heading, info, line, muted, primary, columns } from "./task.styles";
import { actionIcons, IntentPicker, Steps } from "./TaskParts";

export type View = "start" | "history" | "members" | "design" | "detail";
export type Actions = {
  kind: Kind;
  select: (k: Kind) => void;
  flow: Flow;
  members: WorkflowMember[];
  go: (view: View) => void;
  busy: boolean;
  block: string;
  setup: () => void;
  advanced: () => void;
};

function TaskRow({ task, open }: { task: Task; open: (id: string) => void }) {
  const kind = taskKind(task.flow);
  const Icon = kind ? actionIcons[kind] : GitBranch;
  const subtitle =
    task.status === "completed" ? (kind ? scenarios[kind].deliver : "查看交付结果") : task.flow.steps[task.current]?.label;
  return (
    <VNativeButton className={styles.taskRow + line} onClick={() => open(task.id)}>
      <span className={styles.taskIcon + accent}>
        <Icon size={18} />
      </span>
      <span className={styles.summary}>
        <strong className={styles.title}>{taskTitle(task)}</strong>
        <span className={styles.subtitle + muted}>
          {task.flow.name} · {subtitle || "正在更新"}
        </span>
      </span>
      <span
        className={
          styles.status + (task.status === "waiting" ? styles.waiting : task.status === "failed" ? styles.failed : muted)
        }
      >
        {task.stopRequested && task.status === "running" ? "正在停止" : statusText[task.status]}
      </span>
      <ChevronRight size={16} className={muted} />
    </VNativeButton>
  );
}
type RecordProps = { tasks: Task[]; open: (id: string) => void };
export function TaskHistory({ tasks, open, go }: { go: Actions["go"] } & RecordProps) {
  return (
    <>
      <h1 className={heading}>任务记录</h1>
      <p className={styles.intro + info}>查看本团队最近的流程任务、确认请求和交付结果。</p>
      {tasks.length ? (
        <div className={styles.records}>
          {tasks.map((t) => (
            <TaskRow key={t.id} task={t} open={open} />
          ))}
        </div>
      ) : (
        <div className={styles.empty}>
          <History size={34} className={muted} />
          <strong>还没有任务记录</strong>
          <p className={info}>从一份文档开始，看看团队怎样分工和复核。</p>
          <VButton variant="primary" className={primary} onClick={() => go("start")}>
            发起协作
          </VButton>
        </div>
      )}
    </>
  );
}
type ComposerProps = Actions &
  RecordProps & { discussion: () => void; values: Values; change: (data: Values) => void; start: () => void };
export function Composer({
  kind,
  select,
  go,
  open,
  members,
  flow,
  tasks,
  values,
  change,
  start,
  busy,
  block,
  setup,
  discussion,
}: ComposerProps) {
  const config = scenarios[kind];
  const [tried, setTried] = useState(false),
    [replace, setReplace] = useState(false);
  const missing = missingInputLabels(flow, values),
    limit = inputIssue(values),
    issue = assignmentIssue(flow, members);
  function example() {
    change({ ...config.sample });
    setTried(false);
    setReplace(false);
  }
  function submit() {
    if (missing.length) {
      setTried(true);
      document.getElementById("field-" + flow.fields.find((f) => missing.includes(f.label))?.id)?.focus();
      return;
    }
    if (!block && !issue && !limit && !busy) start();
  }
  const active = tasks.find((t) => t.status === "waiting") || tasks.find((t) => t.status === "running") || tasks[0];
  return (
    <>
      {active && (
        <div className={styles.recent + line}>
          <TaskRow task={active} open={open} />
        </div>
      )}
      <div className={styles.header}>
        <div>
          <h1 className={heading}>想让团队做什么？</h1>
          <p className={styles.headerInfo + info}>选好任务，填入要求。团队分工处理，交付前由你确认。</p>
        </div>
        <VButton
          variant="ghost"
          className={control + styles.discussion + accent}
          icon={<MessageSquareText size={16} />}
          onClick={() => discussion()}
        >
          先和团队聊聊
        </VButton>
      </div>
      <IntentPicker
        kind={kind}
        select={(k) => {
          setTried(false);
          select(k);
        }}
      />
      <p className={styles.outcome + info}>{config.outcome}，交付前由你确认。</p>
      {block ? (
        <div className={styles.blocked + box}>
          <h2 className={styles.blockedTitle}>先完善团队成员</h2>
          <p className={info}>{block}</p>
          <VButton variant="primary" className={primary} onClick={() => setup()}>
            查看团队成员
          </VButton>
        </div>
      ) : (
        <div className={styles.content + columns}>
          <form
            noValidate
            className={styles.form}
            onSubmit={(event) => {
              event.preventDefault();
              submit();
            }}
          >
            <div className={styles.fields}>
              {flow.fields.map((field, index) => {
                const id = "field-" + field.id,
                  invalid = tried && missing.includes(field.label);
                const props = {
                  id,
                  value: values[field.id] || "",
                  required: field.required,
                  "aria-invalid": invalid,
                  "aria-describedby": invalid ? id + "-error" : undefined,
                  onChange: (e: { target: { value: string } }) => change({ ...values, [field.id]: e.target.value }),
                };
                return (
                  <div
                    key={field.id}
                    className={styles.field + (field.kind === "paragraph" || kind !== "document" ? styles.wide : "")}
                  >
                    <div className={styles.fieldHeading}>
                      <label className={styles.label} htmlFor={id}>
                        {field.label}
                        {!field.required && <span className={styles.optional + muted}>（选填）</span>}
                      </label>
                      {!index && (
                        <VButton
                          type="button"
                          variant="ghost"
                          icon={<FileText size={15} />}
                          className={styles.example + accent}
                          onClick={() =>
                            flow.fields.some((f) => values[f.id]?.trim() && f.kind !== "select")
                              ? setReplace(true)
                              : example()
                          }
                        >
                          填入示例
                        </VButton>
                      )}
                    </div>
                    {field.kind === "paragraph" ? (
                      <VTextarea
                        {...props}
                        rows={kind === "handoff" ? 2 : 4}
                        className={focusText + styles.paragraph}
                        placeholder={placeholders[field.id]}
                      />
                    ) : field.kind === "select" ? (
                      <VStringSelect
                        id={id}
                        ariaLabel={field.label}
                        aria-required={field.required}
                        aria-invalid={invalid}
                        aria-describedby={props["aria-describedby"]}
                        className={selectControl}
                        value={props.value}
                        onValueChange={value => change({ ...values, [field.id]: value })}
                        options={[
                          { value: "", label: "请选择" + field.label },
                          ...field.options.map(value => ({ value, label: value })),
                        ]}
                      />
                    ) : (
                      <VInput {...props} className={control + styles.input} placeholder={placeholders[field.id]} />
                    )}
                    {invalid && (
                      <p id={id + "-error"} role="alert" className={styles.inputError}>
                        {field.kind === "select" ? "请选择" : "请填写"}
                        {field.label}
                      </p>
                    )}
                  </div>
                );
              })}
            </div>
            {(issue || limit) && (
              <p role="alert" className={styles.error}>
                {issue || limit}
              </p>
            )}
            <div className={styles.actions + line}>
              <VButton
                type="button"
                variant="ghost"
                icon={<SlidersHorizontal size={15} />}
                className={control + styles.adjust + muted}
                onClick={() => go("design")}
              >
                调整分工
              </VButton>
              <VButton
                type="submit"
                isPending={busy}
                isDisabled={!!issue || !!limit}
                variant="primary"
                className={primary}
                trailingIcon={<ArrowRight size={16} />}
              >
                {config.start}
              </VButton>
            </div>
            <p className={styles.hint + muted}>启动后将调用成员的模型。进度和结果在“任务记录”中查看。</p>
          </form>
          <Steps members={members} flow={flow} />
        </div>
      )}
      <VConfirmDialog
        open={replace}
        title="用示例替换当前内容？"
        description="只会替换当前任务的输入，其他草稿保留。"
        confirmLabel="替换为示例"
        cancelLabel="保留原文"
        onConfirm={example}
        onCancel={() => setReplace(false)}
      />
    </>
  );
}
