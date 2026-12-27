import { useEffect, useRef, useState } from "react";
import {
  executeLauncherTaskCleanup,
  previewLauncherTaskCleanup,
  type LauncherTaskCleanupPreview,
  type LauncherTaskCleanupResult,
  type LauncherTaskCleanupScope,
  type LauncherTaskCleanupTarget,
} from "../../../api/launcherAssistantTaskCleanup";
import type { AssistantTask } from "./assistantTeamRunTasks";
import { displayText, taskDisplayTitle } from "./assistantTaskMetadata";

export const taskCleanupKey = (target: LauncherTaskCleanupTarget) => JSON.stringify([target.kind, target.projectId,
  target.kind === "dispatch" ? target.dispatchId : target.originAction, target.kind === "team_run" ? target.requestId : null]);

export function taskGroup(task: AssistantTask): "attention" | "active" | "ended" {
  if (task.kind === "dispatch" && (task.cleanupPending === true || task.receiptBound && !task.conflictingObservations
    && ["succeeded", "failed", "cancelled", "timed_out"].includes(task.nativeStatus ?? ""))) return "ended";
  return task.state === "running" || task.state === "stopping" ? "active"
    : ["awaiting_verification", "failed", "stopped"].includes(task.state) ? "ended" : "attention";
}

export function taskTime(task: AssistantTask): number {
  // observedAt is a read timestamp, never a task update timestamp.
  return Date.parse(task.updatedAt || task.createdAt || "") || 0;
}

/** Local references ask the host to verify eligibility. They never authorize deletion. */
export function taskCleanupTargets(task: AssistantTask): LauncherTaskCleanupTarget[] {
  if (!task.projectId || task.conflictingObservations
    || ["running", "stopping", "waiting_user", "waiting_input"].includes(task.state)) return [];
  if (task.kind === "dispatch") return [{ kind: "dispatch", projectId: task.projectId, dispatchId: task.dispatchId }];
  return task.sourceRefs.map(reference => ({ kind: "team_run", projectId: task.projectId!, ...reference,
    ...(task.teamId ? { teamId: task.teamId } : {}), ...(task.flowId ? { flowId: task.flowId } : {}),
    ...(task.runId ? { runId: task.runId } : {}) }));
}

export type AssistantCleanupDialogState = {
  identity: string;
  scope: LauncherTaskCleanupScope;
  titles: Record<string, string>;
  bulk: boolean;
  remainingCount?: number;
  phase: "collecting" | "review" | "executing" | "result";
  preview?: LauncherTaskCleanupPreview;
  result?: LauncherTaskCleanupResult;
  error?: string;
  sourceErrors?: AssistantCleanupSourceError[];
};

export type AssistantCleanupSourceError = { source: "dispatch" | "team_run"; message: string };
export type AssistantCleanupCollection = { tasks: AssistantTask[]; sourceErrors?: AssistantCleanupSourceError[] };
type CleanupInput = Pick<AssistantCleanupDialogState, "scope" | "titles" | "sourceErrors">;
type TaskSource = AssistantTask[] | ((signal: AbortSignal) => Promise<AssistantTask[] | AssistantCleanupCollection>);
type PreparedCleanupState = Pick<AssistantCleanupDialogState, "remainingCount" | "identity" | "scope" | "titles" | "sourceErrors"> & { bulk: boolean };

/** The host owns eligibility and fingerprints. Preparation never authorizes deletion. */
export function useAssistantTaskCleanup(options: {
  agentId: string; sessionId: string; identity: string; canAct: boolean; lang: "zh" | "en"; onChanged: () => Promise<unknown>;
}) {
  const [state, setState] = useState<AssistantCleanupDialogState | null>(null);
  const generation = useRef(0);
  const operation = useRef<AbortController | null>(null);
  const session = useRef<number | null>(null);
  const sessionSequence = useRef(0);
  const running = useRef(false);
  const retryInput = useRef<((signal: AbortSignal) => Promise<CleanupInput>) | null>(null);
  const sourceInput = useRef<((signal: AbortSignal) => Promise<CleanupInput>) | null>(null);
  const pendingTargets = useRef<LauncherTaskCleanupTarget[]>([]);
  const deletedKeys = useRef<Set<string>>(new Set());
  const current = useRef(options);
  current.current = options;
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      generation.current += 1;
      operation.current?.abort();
      session.current = null;
      running.current = false;
    };
  }, []);
  const valid = (identity: string) => mounted.current && document.visibilityState !== "hidden"
    && current.current.canAct && current.current.identity === identity;
  const close = () => {
    generation.current += 1;
    operation.current?.abort();
    operation.current = null;
    running.current = false;
    session.current = null;
    retryInput.current = null;
    sourceInput.current = null;
    deletedKeys.current.clear();
    setState(null);
  };
  const visibleState = state && options.canAct && state.identity === options.identity ? state : null;
  useEffect(() => {
    if (state && (!options.canAct || state.identity !== options.identity)) close();
  }, [options.canAct, options.identity, state]);

  const prepare = async (input: (signal: AbortSignal) => Promise<CleanupInput>, bulk: boolean, sessionToken: number) => {
    if (running.current || session.current !== sessionToken) return;
    const context = current.current;
    const token = ++generation.current;
    running.current = true;
    const controller = new AbortController();
    operation.current = controller;
    const initial: AssistantCleanupDialogState = {
      identity: context.identity, bulk, phase: "collecting", titles: {},
      scope: { agentId: context.agentId, directSessionId: context.sessionId, targets: [] },
    };
    setState(initial);
    let prepared: PreparedCleanupState | null = null;
    try {
      const resolved = await input(controller.signal);
      controller.signal.throwIfAborted();
      if (generation.current !== token || session.current !== sessionToken || !valid(initial.identity)) return;
      const candidates = resolved.scope.targets.filter(target => !deletedKeys.current.has(taskCleanupKey(target)));
      // Each confirmation covers only the entries actually shown. Do not
      // evict earlier native preview tokens by silently collecting more.
      const cleanScope = { ...resolved.scope, targets: candidates.slice(0, 32) };
      pendingTargets.current = candidates.slice(32);
      prepared = { identity: initial.identity, bulk, scope: cleanScope, titles: resolved.titles,
        remainingCount: pendingTargets.current.length,
        ...(resolved.sourceErrors ? { sourceErrors: resolved.sourceErrors } : {}) };
      const exactRetry = async (): Promise<CleanupInput> => ({
        scope: resolved.scope, titles: resolved.titles, sourceErrors: resolved.sourceErrors,
      });
      if (!cleanScope.targets.length) {
        retryInput.current = resolved.sourceErrors?.length ? sourceInput.current : null;
        setState({ ...prepared, phase: "review" });
        return;
      }
      let preview: LauncherTaskCleanupPreview;
      try {
        preview = await previewLauncherTaskCleanup(cleanScope, { signal: controller.signal, smallBatches: true });
        controller.signal.throwIfAborted();
      } catch (error) {
        if (generation.current !== token || session.current !== sessionToken || !valid(initial.identity)) return;
        retryInput.current = resolved.sourceErrors?.length ? sourceInput.current : exactRetry;
        setState({ ...prepared, phase: "result", error: displayText(error instanceof Error ? error.message : String(error)) });
        return;
      }
      if (generation.current !== token || session.current !== sessionToken || !valid(initial.identity)) return;
      retryInput.current = resolved.sourceErrors?.length ? sourceInput.current : exactRetry;
      if (pendingTargets.current.length && !preview.items.some(item => item.status === "ready")) {
        retryInput.current = async () => ({
          scope: { ...cleanScope, targets: pendingTargets.current },
          titles: resolved.titles,
          sourceErrors: resolved.sourceErrors,
        });
      }
      setState({ ...prepared, phase: "review", preview });
    } catch (error) {
      if (generation.current !== token || session.current !== sessionToken || !valid(initial.identity)) return;
      retryInput.current = sourceInput.current;
      setState({ ...initial, phase: "result", error: displayText(error instanceof Error ? error.message : String(error)) });
    } finally {
      if (generation.current === token && session.current === sessionToken) running.current = false;
      if (operation.current === controller) operation.current = null;
    }
  };

  const open = (source: TaskSource, bulk = false): Promise<void> => {
    const context = current.current;
    if (!valid(context.identity) || session.current !== null) return Promise.resolve();
    const sessionToken = ++sessionSequence.current;
    session.current = sessionToken;
    deletedKeys.current.clear();
    const collect = async (signal: AbortSignal): Promise<CleanupInput> => {
      const collected = typeof source === "function" ? await source(signal) : source;
      const { tasks, sourceErrors } = Array.isArray(collected) ? { tasks: collected, sourceErrors: [] } : collected;
      const eligible = tasks.filter(task => taskCleanupTargets(task).length > 0);
      const targets = new Map<string, LauncherTaskCleanupTarget>();
      const titles: Record<string, string> = {};
      for (const task of eligible) for (const target of taskCleanupTargets(task)) {
        const key = taskCleanupKey(target);
        // Unknown-state targets always degrade to a verified record-only
        // removal; the host still verifies each one before deleting anything.
        targets.set(key, task.state === "unknown" ? { ...target, localOnly: true } : target);
        titles[key] = taskDisplayTitle(task.title, task.kind === "dispatch" ? task.dispatchId : task.requestId, context.lang);
      }
      return { scope: { agentId: context.agentId, directSessionId: context.sessionId, targets: [...targets.values()] }, titles,
        sourceErrors: sourceErrors?.map(error => ({ ...error, message: displayText(error.message) })) };
    };
    sourceInput.current = collect;
    return prepare(collect, bulk, sessionToken);
  };

  const confirm = async () => {
    const candidate = state;
    const sessionToken = session.current;
    if (!candidate || candidate.phase !== "review" || !candidate.preview || running.current || sessionToken === null
      || !valid(candidate.identity) || !candidate.preview.items.some(item => item.status === "ready")) return;
    const token = ++generation.current;
    running.current = true;
    const controller = new AbortController();
    operation.current = controller;
    const preview = candidate.preview;
    const executing: AssistantCleanupDialogState = { ...candidate, phase: "executing" };
    setState(executing);
    let attempted = false;
    try {
      attempted = true;
      const result = await executeLauncherTaskCleanup(candidate.scope, preview.fingerprint, { signal: controller.signal });
      controller.signal.throwIfAborted();
      if (generation.current !== token || session.current !== sessionToken || !valid(candidate.identity)) return;
      for (const item of result.items) if (item.status === "deleted") deletedKeys.current.add(item.key);
      const remaining = new Set(result.items.filter(item => item.status !== "deleted").map(item => item.key));
      const retryScope = { ...candidate.scope, targets: [...pendingTargets.current, ...candidate.scope.targets.filter(target => remaining.has(taskCleanupKey(target)))] };
      if (candidate.sourceErrors?.length) retryInput.current = sourceInput.current;
      else if (retryScope.targets.length) retryInput.current = async () => ({ scope: retryScope, titles: candidate.titles });
      else retryInput.current = null;
      setState({ ...executing, phase: "result", preview: undefined, result });
    } catch (error) {
      if (generation.current === token && session.current === sessionToken && valid(candidate.identity)) {
        retryInput.current = candidate.sourceErrors?.length ? sourceInput.current
          : async () => ({ scope: { ...candidate.scope, targets: [...candidate.scope.targets, ...pendingTargets.current] }, titles: candidate.titles });
        setState({ ...executing, phase: "result", preview: undefined,
          error: displayText(error instanceof Error ? error.message : String(error)) });
      }
    } finally {
      if (generation.current === token && session.current === sessionToken) running.current = false;
      if (operation.current === controller) operation.current = null;
      // Sent host requests may have completed even after visibility or identity loss.
      if (attempted && valid(candidate.identity)) await current.current.onChanged();
    }
  };

  const retry = (): Promise<void> => {
    const candidate = state;
    const sessionToken = session.current;
    if (!candidate || candidate.identity !== current.current.identity || !valid(candidate.identity)
      || running.current || sessionToken === null || !retryInput.current
      || candidate.phase === "collecting" || candidate.phase === "executing") return Promise.resolve();
    return prepare(retryInput.current, candidate.bulk, sessionToken);
  };

  return { state: visibleState, busy: Boolean(visibleState), close, open, confirm, retry };
}
