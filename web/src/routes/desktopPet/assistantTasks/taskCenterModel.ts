import type { AssistantTask } from "./assistantTeamRunTasks";
import { taskGroup, taskTime } from "./assistantTaskCleanup";

export const buckets = ["attention", "active", "verify", "history"] as const;
export type Bucket = typeof buckets[number];
export function centerBucket(task: AssistantTask): Bucket {
  if (task.state === "awaiting_verification") return "verify";
  if (task.state === "failed" || task.conflictingObservations || task.state === "unknown") return "attention";
  const group = taskGroup(task);
  return group === "ended" ? "history" : group;
}

export function centerSummary(tasks: AssistantTask[]) {
  const by: Record<Bucket, AssistantTask[]> = { attention: [], active: [], verify: [], history: [] };
  for (const task of tasks) by[centerBucket(task)].push(task);
  const rank = (task: AssistantTask) => task.state === "waiting_user" || task.state === "waiting_input" ? 0 : 1;
  by.attention.sort((a,b) => rank(a) - rank(b) || taskTime(b) - taskTime(a));
  return by;
}

export const bucketLabels = {
  zh: { attention: "待处理", active: "进行中", verify: "待验收", history: "历史" },
  en: { attention: "Needs you", active: "Active", verify: "Verify", history: "History" },
};

// Deliberate allowlist. Never stringify a task, project name, owner, path or receipt.
export function redactedBrief(tasks: AssistantTask[], lang: "zh" | "en", generatedAt: Date, partial: boolean) {
  const zh = lang === "zh";
  const grouped = centerSummary(tasks);
  return [zh ? "任务快照 · 非实时" : "Task snapshot · not live", generatedAt.toISOString(),
    zh ? "仅统计已加载的助理和团队记录" : "Loaded assistant and team records only",
    ...(partial ? [zh ? "部分记录缺失或待核对" : "Some records are missing or unverified"] : []),
    ...buckets.map(key => bucketLabels[lang][key] + " " + grouped[key].length),
    ...tasks.flatMap((task, index) => {
      if (task.kind !== "team_run") return [];
      const count = task.attemptCount;
      const ref = task.runId && /^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,159}$/.test(task.runId) ? task.runId : "#"+(index+1);
      return [(zh ? "团队 " : "Team ") + ref + " · " + bucketLabels[lang][centerBucket(task)]
        + (count == null ? "" : (zh ? " · 尝试总数 " : " · Attempts ") + count)
        + (zh ? " · 已省略尝试明细" : " · Attempt details omitted")];
    }),
  ].join("\n");
}
