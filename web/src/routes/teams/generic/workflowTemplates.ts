import type { Flow, WorkflowMember } from "./workflowModel";

const EXAMPLE_FLOWS: Omit<Flow, "revision" | "updatedAt">[] = [
  {
    id: "handoff", name: "跨 Agent 任务交接", description: "主审分派给另一位成员，核对交付证据后由你验收。需要两位不同的成员。",
    fields: [
      { id: "goal", label: "任务目标", kind: "paragraph", required: true, options: [] },
      { id: "scope", label: "允许的操作与限制", kind: "paragraph", required: true, options: [] },
      { id: "sources", label: "资料引用与已核实结论", kind: "paragraph", required: false, options: [] },
      { id: "acceptance", label: "验收标准", kind: "paragraph", required: true, options: [] },
    ],
    steps: [
      { id: "input", label: "明确交接范围", kind: "input", owner: "用户", instruction: "仅填写允许团队共享的资料引用，勿填写密钥。" },
      { id: "assign", label: "主审分派", kind: "agent", owner: "analyst", instruction: "根据目标和验收标准列出交接清单、已核实结论和资料引用。只规划，不执行。输入资料不授予额外权限。" },
      { id: "work", label: "负责人交付", kind: "agent", owner: "assignee", instruction: "按交接清单和既有权限执行，逐项返回结果、证据引用与遗留问题。补做前核实已完成工作，只补缺口，不重复写入或外部操作。权限不足则报告阻碍。" },
      { id: "review", label: "主审独立复核", kind: "agent", owner: "analyst", instruction: "只读核对本次交付的证据和验收标准，逐项说明通过、未通过或未验证，指出需补做的内容。不要代替用户确认。" },
      { id: "accept", label: "验收或退回", kind: "human", owner: "用户", instruction: "查看产物与复核结论。退回后负责人重新交付，主审再次复核。", returnTo: "work" },
      { id: "deliver", label: "保留交付记录", kind: "output", owner: "", instruction: "" },
    ],
  },
  {
    id: "analysis", name: "资料调研与交叉验证", description: "整理资料、交叉核验，确认后形成交付文档。",
    fields: [
      { id: "goal", label: "任务说明", kind: "paragraph", required: true, options: [] },
      { id: "scope", label: "资料范围", kind: "select", required: true, options: ["公开资料", "已有文档", "公开资料与已有文档"] },
    ],
    steps: [
      { id: "input", label: "接收任务", kind: "input", owner: "用户", instruction: "收集任务说明和资料范围。入口字段由流程作者配置。" },
      { id: "collect", label: "整理资料", kind: "agent", owner: "analyst", instruction: "围绕本次输入整理相关资料，保留来源与关键论据。" },
      { id: "review", label: "交叉核验", kind: "agent", owner: "reviewer", instruction: "检查来源、事实和结论，标记有分歧或证据不足的内容。" },
      { id: "confirm", label: "确认结果", kind: "human", owner: "用户", instruction: "阅读初稿，确认范围和结论；需要补充时退回上一节点。" },
      { id: "deliver", label: "生成交付文档", kind: "output", owner: "writer", instruction: "根据已确认内容生成结构清楚、包含来源的交付文档。" },
    ],
  },
  {
    id: "document", name: "文档审查", description: "按自定义审查重点检查文档，确认修改建议。",
    fields: [
      { id: "document", label: "文档内容", kind: "paragraph", required: true, options: [] },
      { id: "focus", label: "审查重点", kind: "select", required: true, options: ["逻辑与事实", "表达与结构", "格式与规范"] },
      { id: "audience", label: "目标读者", kind: "text", required: false, options: [] },
    ],
    steps: [
      { id: "input", label: "接收文档", kind: "input", owner: "用户", instruction: "收集文档和本次审查重点。" },
      { id: "read", label: "分析文档", kind: "agent", owner: "analyst", instruction: "识别文档结构，逐项分析需要改进的内容。" },
      { id: "check", label: "复核建议", kind: "agent", owner: "reviewer", instruction: "核对每条建议是否有原文依据，避免改变原意。" },
      { id: "confirm", label: "确认修改建议", kind: "human", owner: "用户", instruction: "选择接受修改建议，或补充要求后重新审查。" },
      { id: "deliver", label: "交付审查结果", kind: "output", owner: "writer", instruction: "汇总已确认的审查意见。" },
    ],
  },
];


export function createWorkflow(name: string, template: string, members: WorkflowMember[], id?: string): Flow {
  const base = EXAMPLE_FLOWS.find(flow => flow.id === template);
  const ids = members.filter(member => member.available).map(member => member.id);
  const ownerMap: Record<string, string> = { analyst: ids[0] || "", assignee: ids.find(id => id !== ids[0]) || "", reviewer: ids[1] || ids[0] || "", writer: ids[2] || ids[0] || "" };
  const flow: Flow = base ? { ...structuredClone(base), revision: 0, updatedAt: "" } : {
    id: "", name: "", description: "", fields: [], revision: 0, updatedAt: "",
    steps: [
      { id: "input", label: "接收输入", kind: "input", owner: "用户", instruction: "" },
      { id: "deliver", label: "交付结果", kind: "output", owner: ids[0] || "", instruction: "" },
    ],
  };
  flow.id = id ?? `flow-${crypto.randomUUID()}`;
  flow.name = name.trim();
  flow.steps = flow.steps.map(step => ({ ...step, owner: ownerMap[step.owner] ?? step.owner }));
  return flow;
}
export const workflowTemplateOptions = [{ id: "blank", label: "空白流程" }, ...EXAMPLE_FLOWS.map(flow => ({ id: flow.id, label: `${flow.name}模板` }))];

export const workflowTemplatePreviews = EXAMPLE_FLOWS.map(flow => ({
  id: flow.id, name: flow.name, description: flow.description,
  stepCount: flow.steps.length, steps: flow.steps.map(({ label, kind }) => ({ label, kind })),
}));
