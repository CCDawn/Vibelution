import { launcherAssistantBridge } from "./launcherAssistant";

export const taskKinds = ["cli_agent", "child_session", "session_task", "research_task"] as const;
export const indexStates = ["queued", "sent", "running", "idle"] as const;
type IndexedTask = { taskId: string; kind: typeof taskKinds[number]; status: typeof indexStates[number]; updatedAt: string };
type Project = { projectId: string; projectName: string; state: "ready" | "not_authorized" | "unavailable";
  runs?: RunFeed[];
  index: { total: number; tasks: IndexedTask[] } | null };
export type ProjectIndex = { projects: Project[]; totalProjects: number; observedAt: string; offset: number };

function check(valid: unknown): asserts valid {
  if (!valid) throw new Error("PROJECT_TASK_INDEX_UNAVAILABLE");
}
function id(value: unknown): value is string {
  return typeof value === "string" && /^[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,159}$/.test(value);
}
export const runStates = ["created", "running", "waiting", "waiting_human", "blocked", "paused", "reconciliation_required"] as const;
export type RunActivity = {
  runId: string; teamId: string; flowId: string; status: typeof runStates[number];
  nodeId: string; attempt: number | null; pending: number | null;
  progressFingerprint?: string | null; changedAt?: string;
};
export type RunFeed = {
  kind: "team_run" | "research_run"; state: "ready" | "partial" | "unavailable" | "not_authorized";
  total: number; items: RunActivity[];
};

function readFeeds(feeds?: RunFeed[]) {
  if (feeds == null) return undefined;
  check(Array.isArray(feeds) && feeds.length === 2 && feeds[0].kind !== feeds[1].kind);
  return feeds.map(({kind, state, total, items}) => {
    check((kind === "team_run" || kind === "research_run") && Array.isArray(items)
      && ["ready","partial","unavailable","not_authorized"].includes(state)
      && Number.isSafeInteger(total) && items.length <= 3 && items.length <= total
      && (state === "partial" || state === "ready" && items.length === total || !total));
    return {kind, state, total, items: items.map(({runId, teamId, flowId, status, nodeId, attempt, pending, progressFingerprint}) => {
      check(id(runId) && id(teamId) && (flowId === "" && kind === "team_run" || id(flowId)) && runStates.includes(status)
        && (nodeId === "" || id(nodeId)) && (attempt === null || Number.isSafeInteger(attempt) && attempt > 0)
        && (pending === null || Number.isSafeInteger(pending) && pending >= 0)
        && (progressFingerprint == null || typeof progressFingerprint === "string" && /^[a-f0-9]{64}$/.test(progressFingerprint)));
      return {runId, teamId, flowId, status, nodeId, attempt, pending, progressFingerprint};
    })};
  });
}

export async function readProjectIndex(identity: string, offset: number): Promise<ProjectIndex> {
  const raw = await launcherAssistantBridge().invoke({ operation: "projectTasks", offset }) as ProjectIndex & {
    assistant: { agentId: string; directSessionId: string };
  };
  check(raw && raw.assistant && JSON.stringify([raw.assistant.agentId, raw.assistant.directSessionId]) === identity
    && raw.offset === offset && Array.isArray(raw.projects) && Number.isSafeInteger(raw.totalProjects)
    && raw.totalProjects >= 0 && raw.projects.length === Math.min(12, Math.max(0, raw.totalProjects - offset))
    && typeof raw.observedAt === "string" && Number.isFinite(Date.parse(raw.observedAt)));
  const keys = new Set<string>();
  const projects = raw.projects.map(({ projectId, projectName, state, index, runs: rawFeeds }) => {
    const runs = readFeeds(rawFeeds);
    check(id(projectId) && !keys.has(projectId) && typeof projectName === "string" && projectName.length <= 160);
    keys.add(projectId);
    if (state !== "ready") {
      check((state === "not_authorized" || state === "unavailable") && index === null);
      return { projectId, projectName: "", state, runs, index: null };
    }
    check(index && Number.isSafeInteger(index.total) && index.total >= 0 && Array.isArray(index.tasks)
      && index.tasks.length <= 6 && index.tasks.length <= index.total && (index.total === 0 || index.tasks.length > 0));
    const tasks = index.tasks.map(({ taskId, kind, status, updatedAt }) => {
      check(id(taskId) && taskKinds.includes(kind) && indexStates.includes(status) && typeof updatedAt === "string"
        && Number.isFinite(Date.parse(updatedAt)));
      return { taskId, kind, status, updatedAt };
    });
    return { projectId, projectName, state, runs, index: { total: index.total, tasks } };
  });
  return { projects, totalProjects: raw.totalProjects, observedAt: raw.observedAt, offset };
}

type SnapshotRef = {projectId:string; requestId:string; runId:string};
type Snapshot = SnapshotRef & {
  assistant:{agentId:string;directSessionId:string}; generatedAt:string;
  status:string; attemptCount:number; attemptsTruncated:boolean;
  roles:{role:number;status:string;sessionId:string|null}[];
};
export async function previewTeamSnapshot(ref:SnapshotRef,identity:string,zh:boolean) {
  const raw=await launcherAssistantBridge().invoke({operation:"teamSnapshot",...ref}) as Snapshot;
  check(raw?.assistant && JSON.stringify([raw.assistant.agentId,raw.assistant.directSessionId])===identity &&
    raw.projectId===ref.projectId && raw.requestId===ref.requestId && id(raw.runId) && raw.runId===ref.runId &&
    Number.isSafeInteger(raw.attemptCount) && raw.attemptCount>=0 && raw.attemptsTruncated===(raw.attemptCount>20) &&
    Array.isArray(raw.roles) && raw.roles.length<=Math.min(20,raw.attemptCount) &&
    (!raw.attemptCount || raw.roles.length>0) && typeof raw.generatedAt==="string");
  const states:Record<string,string>={running:"运行中",waiting:"待确认",completed:"已完成",failed:"失败",
    stopped:"已停止",queued:"排队中",unknown:"待核实"};
  const label=(status:string)=>{
    check(typeof status==="string" && Object.hasOwn(states,status));
    return zh?states[status]:status;
  };
  return [
    zh?"团队进度快照 · 非实时":"Team snapshot · not live",
    new Date(raw.generatedAt).toISOString(),
    "runId "+raw.runId+" · "+label(raw.status),
    (zh?"尝试总数 ":"Total attempts ")+raw.attemptCount+(raw.attemptsTruncated
      ? (zh?" · 已截断，仅汇总最近 20 次":" · Truncated to last 20")
      : (zh?" · 未截断":" · Not truncated")),
    ...raw.roles.map(({role,status,sessionId},i)=>{
      check(role===i+1 && (sessionId===null || raw.status==="waiting" && status==="waiting" && id(sessionId)));
      return (zh?"角色 ":"Role ")+role+" · "+label(status)+(sessionId?" · sessionId "+sessionId:"");
    }),
  ].join("\n");
}
