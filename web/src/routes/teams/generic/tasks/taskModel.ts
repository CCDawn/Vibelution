import { createWorkflow } from "../workflowTemplates";
import type { Flow, WorkflowMember, Run } from "../workflowModel";

export const scenarios = {
  document: {
    name: "审查文档",
    outcome: "拿到逐条修改建议",
    start: "开始审查",
    deliver: "审查意见",
    sample: {
      document:
        "新版预约说明\n下周起，所有读者都能提前预约自习室。每天开放 40 个座位，首批可容纳 60 人。预约成功后请及时签到。",
      focus: "逻辑与事实",
      audience: "第一次预约自习室的读者",
    },
  },
  analysis: {
    name: "调研资料",
    outcome: "拿到有来源的调研报告",
    start: "开始调研",
    deliver: "调研报告",
    sample: {
      goal: "比较两家图书馆的预约规则，列出共同点和需要核实的差异。材料 A 允许提前 3 天预约，材料 B 允许提前 7 天预约。",
      scope: "已有文档",
    },
  },
  handoff: {
    name: "分派任务",
    outcome: "一人交付，另一人复核",
    start: "开始分派",
    deliver: "交付记录",
    sample: {
      goal: "准备一份读书会通知初稿，由另一位成员核对时间和地点。",
      scope: "只起草和复核，不对外发送。",
      sources: "周六下午三点，图书馆一楼。",
      acceptance: "包含时间、地点和活动主题，注明待确认事项。",
    },
  },
};
export type Kind = keyof typeof scenarios;
export const kinds = Object.keys(scenarios) as Kind[];
export const placeholders: Record<string, string> = {
  document: "粘贴要审查的文档，例如通知、方案或报告…",
  audience: "例如，第一次使用产品的读者",
  goal: "说明希望团队完成什么，以及希望拿到的结果…",
  scope: "例如，只起草建议，不修改原文件。",
  sources: "粘贴允许成员查看的材料或引用。",
  acceptance: "怎样才算完成？请列出你会检查的要点。",
};
export type Values = Record<string, string>;

export type Task = Run;
export type Drafts = Partial<Record<Kind, Values>>;
export const statusText = {
  running: "进行中",
  waiting: "待你确认",
  completed: "已完成",
  stopped: "已停止",
  failed: "执行失败",
};

export function quickId(kind: Kind) {
  return "team-quick-" + kind + "-v1";
}
export function taskKind(flow: Flow) {
  return kinds.find((k) => flow.id === quickId(k));
}
export function taskTitle(task: Task) {
  const text = task.values.document || task.values.goal || task.values[task.flow.fields[0]?.id];
  return (
    text
      ?.trim()
      .split(/[\n。！？]/)[0]
      .slice(0, 55) || task.flow.name
  );
}
export function initialFlow(kind: Kind, members: WorkflowMember[]): Flow {
  return createWorkflow(scenarios[kind].name, kind, members, quickId(kind));
}

// A saved shortcut can also be opened in the full designer. Never silently
// replace a user's extra steps, inputs or recovery settings with a template.
export function compatible(saved: Flow, base: Flow) {
  return (
    !saved.failureRecovery &&
    saved.fields.length === base.fields.length &&
    saved.fields.every((field, i) => {
      const source = base.fields[i];
      return (
        field.id === source.id &&
        field.kind === source.kind &&
        field.required === source.required &&
        field.options.length === source.options.length &&
        field.options.every((o, j) => o === source.options[j])
      );
    }) &&
    saved.steps.length === base.steps.length &&
    saved.steps.every((step, i) => {
      const source = base.steps[i];
      return (
        step.id === source.id &&
        step.kind === source.kind &&
        (step.returnTo || "") === (source.returnTo || "") &&
        (!step.resultContract || step.resultContract === "text") &&
        (step.kind !== "output" || Boolean(step.owner) === Boolean(source.owner))
      );
    })
  );
}
export function memberIssue(kind: Kind, members: WorkflowMember[]) {
  const enabled = new Set(members.filter((m) => m.available).map((m) => m.id));
  if (!enabled.size) return "请先添加一位可用的成员，再发起协作。";
  if (kind === "handoff" && enabled.size < 2) return "交付和复核需要两位不同的成员，请再添加一位成员。";
  return "";
}
export function assignmentIssue(flow: Flow, members: WorkflowMember[]) {
  const enabled = new Set(members.filter((m) => m.available).map((m) => m.id));
  const invalid = flow.steps.find((s) => (s.kind === "agent" || (s.kind === "output" && s.owner)) && !enabled.has(s.owner));
  if (invalid) return "“" + invalid.label + "”的负责人不可用，请调整分工。";
  if (
    taskKind(flow) === "handoff" &&
    flow.steps.find((s) => s.id === "work")?.owner === flow.steps.find((s) => s.id === "review")?.owner
  )
    return "交付和复核需要由不同成员负责，请调整分工。";
  return "";
}
export function inputIssue(values: Values) {
  const lengths = Object.values(values).map((value) => Array.from(value).length);
  if (lengths.some((n) => n > 12000)) return "单个输入不能超过 12000 字，请缩短后重试。";
  if (lengths.reduce((n, m) => n + m, 0) > 32000) return "本次输入总长度不能超过 32000 字，请缩短后重试。";
  return "";
}
