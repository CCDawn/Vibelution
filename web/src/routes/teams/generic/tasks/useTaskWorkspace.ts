import { useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  commandTeamFlowRun,
  isTeamFlowConflict,
  listTeamFlowRuns,
  saveTeamFlow,
  startTeamFlowRun,
  teamFlowKeys,
} from "../../../../api/genericTeamWorkflows";
import type { TeamFlowCommand } from "../../../../api/types/genericTeamWorkflow";
import { isEditableWorkflow, type Flow, type Run } from "../workflowModel";
import { useWorkflowDefinitions } from "../useWorkflowDefinitions";
import { useTeamFlowRuns } from "../useTeamFlowRuns";
import type { Values } from "./taskModel";

// A worker can advance several revisions between admission and the first poll.
// Stop targets the whole run. Never refresh and replay an approval or revision.
export async function stopLatestTask(teamId: string, runId: string): Promise<Run> {
  async function read() {
    const { runs } = await listTeamFlowRuns(teamId);
    const current = runs.find((run) => run.id === runId && run.teamId === teamId);
    if (!current) throw new Error("找不到当前任务，请回到任务记录核对。");
    return current;
  }
  const canStop = (run: Run) => !run.stopRequested && (run.status === "running" || run.status === "waiting");
  const current = await read();
  if (!canStop(current)) return current;
  try {
    return await commandTeamFlowRun(teamId, current, "stop");
  } catch (error) {
    if (!isTeamFlowConflict(error)) throw error;
    const next = await read();
    if (!canStop(next)) return next;
    if (next.revision <= current.revision) throw error;
    return commandTeamFlowRun(teamId, next, "stop");
  }
}

// Reuse the editor's query keys and the server's run snapshots. Switching teams
// remounts the controls; a late write may refresh only the team that submitted it.
export function useTaskWorkspace(teamId: string) {
  const client = useQueryClient();
  const definitions = useWorkflowDefinitions(teamId);
  const history = useTeamFlowRuns(teamId);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const occupied = useRef(false);
  const retry = useRef<{ signature: string; key: string } | null>(null);
  const flowsKey = teamFlowKeys.flows(teamId);
  const runsKey = teamFlowKeys.runs(teamId);
  async function submit<T>(job: () => Promise<T>) {
    if (occupied.current) return;
    occupied.current = true;
    setBusy(true);
    setError("");
    try {
      return await job();
    } catch (e) {
      setError(e instanceof Error ? e.message : "操作失败，请重新读取后检查任务记录。");
      void client.invalidateQueries({ queryKey: flowsKey });
      void client.invalidateQueries({ queryKey: runsKey });
    } finally {
      occupied.current = false;
      setBusy(false);
    }
  }
  async function save(flow: Flow) {
    const saved = await saveTeamFlow(teamId, flow);
    await client.cancelQueries({ queryKey: flowsKey, exact: true });
    client.setQueryData<NonNullable<typeof definitions.data>>(
      flowsKey,
      (data) => data && { ...data, flows: [saved, ...data.flows.filter((f) => f.id !== saved.id)] },
    );
    void client.invalidateQueries({ queryKey: flowsKey });
    return saved;
  }
  async function receive(item: Run) {
    await client.cancelQueries({ queryKey: runsKey, exact: true });
    client.setQueryData<NonNullable<typeof history.data>>(runsKey, (data) => ({
      teamId,
      runs: [item, ...(data?.runs || []).filter((r) => r.id !== item.id)],
    }));
    void client.invalidateQueries({ queryKey: runsKey });
    return item;
  }
  function start(flow: Flow, values: Values) {
    return submit(async () => {
      const saved = flow.revision ? flow : await save(flow);
      const signature = JSON.stringify([saved.id, saved.revision, values]);
      if (retry.current?.signature !== signature)
        retry.current = {
          signature,
          key: globalThis.crypto?.randomUUID?.() ?? `task-${Date.now()}-${Math.random().toString(36).slice(2)}`,
        };
      const item = await startTeamFlowRun(teamId, saved, values, retry.current.key);
      retry.current = null;
      return receive(item);
    });
  }
  return {
    busy,
    start,
    error,
    clearError: () => setError(""),
    loading: definitions.isPending || history.isPending,
    readError:
      (!definitions.data && definitions.isError) || (!history.data && history.isError)
        ? "无法读取团队任务，请检查连接后重试。"
        : "",
    stale: definitions.isError || history.isError,
    reload: () => {
      void definitions.refetch();
      void history.refetch();
    },
    flows: definitions.data?.flows ?? [],
    tasks: (history.data?.runs ?? []).filter((r) => r.teamId === teamId && isEditableWorkflow(r.flow)),
    save: (flow: Flow) => submit(() => save(flow)),
    command: (task: Run, command: TeamFlowCommand, reason?: string) =>
      submit(async () =>
        receive(
          command === "stop"
            ? await stopLatestTask(teamId, task.id)
            : await commandTeamFlowRun(teamId, task, command, undefined, reason),
        ),
      ),
  };
}
