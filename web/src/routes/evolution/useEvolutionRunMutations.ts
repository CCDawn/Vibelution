/**
 * Evolution run start / action mutations (T3).
 * Draft/selection state is injected via options so callers stay thin.
 */
import { useMutation, useQueryClient } from "@tanstack/react-query";
import type { Dispatch, SetStateAction } from "react";

import {
  createEvolutionWorktreeRun,
  createSelfEvolutionWorktreeRun,
  deleteSelfEvolutionHistory,
  postEvolutionRunAction,
  postEvolutionWorktreeRunAction,
  postSelfObservationRunAction,
  startSelfObservationRun,
} from "../../api/evolution";
import { queryKeys } from "../../api/queryKeys";
import { useOperationFeedback } from "../../app/operationFeedback";
import {
  executeSelfEvolutionAutonomousLoopAction,
  startSelfEvolutionAutonomousLoop,
} from "../../api/selfEvolution";
import type {
  EvolutionRunActionResponse,
  SelfEvolutionAutonomousLoopActionRequest,
  SelfEvolutionAutonomousLoopStartRequest,
  SelfEvolutionHistoryDeleteResponse,
  SelfObservationRun,
  SupervisedWorktreeRun,
} from "../../api/types";

export type UseEvolutionRunMutationsOptions = {
  lang: "zh" | "en";
  t: (key: any) => string;
  statusLabel: (status: any) => string;
  locationPathname: string;
  locationSearch: string;
  getStartPayload: () => {
    sourceKind: string;
    datasetName: string;
    datasetLimit: number | null;
    bundleName: string;
    keepWorktree: boolean;
    approvalMode: "human" | "agent";
    mentalModelMode: string;
    currentIntakeMode: string;
    placeholderAgentBindings: unknown;
  };
  getSelfStartPayload: () => { goal: string; bundleName: string };
  setActionFeedback: Dispatch<SetStateAction<string>>;
  setSelfActionFeedback: Dispatch<SetStateAction<string>>;
  setLiveActiveRun: Dispatch<SetStateAction<any>>;
  setSelectedSelfObservationRunId: Dispatch<SetStateAction<string>>;
  selectSupervisedWorktreeRun: (runId: string) => void;
  buildSupervisedStartPlaceholder: (input: any) => any;
  isLocalSupervisedStartPlaceholder: (run: any) => boolean;
  isSelfEvolutionWorktreeRun: (run: any) => boolean;
  afterWorktreeRunChanged: () => Promise<unknown> | unknown;
  afterSelfEvolutionChanged: () => Promise<unknown> | unknown;
  afterSupervisedWorkspaceChanged: () => Promise<unknown> | unknown;
};

export function useEvolutionRunMutations(options: UseEvolutionRunMutationsOptions) {
  const queryClient = useQueryClient();
  const feedback = useOperationFeedback(options.lang === "zh" ? "进化运行" : "Evolution runs");
  const reportError = (error: unknown) => feedback.error(error instanceof Error ? error.message : String(error));
  const uiRoute = () => `${options.locationPathname}${options.locationSearch}`;

  const startWorktreeRunMutation = useMutation({
    onMutate: () => {
      const payload = options.getStartPayload();
      options.setActionFeedback(
        options.lang === "zh"
          ? "启动请求已提交，正在等待运行记录刷新。"
          : "Start request submitted; waiting for the run record to refresh.",
      );
      options.setLiveActiveRun(
        options.buildSupervisedStartPlaceholder({
          sourceKind: payload.sourceKind,
          datasetName: payload.sourceKind === "dataset" ? payload.datasetName : "",
          datasetLimit: payload.datasetLimit,
          bundleName: payload.sourceKind === "bundle" ? payload.bundleName : "",
          keepWorktree: payload.keepWorktree,
          approvalMode: payload.approvalMode,
          mentalModelMode: payload.mentalModelMode,
          agentBindings: payload.placeholderAgentBindings,
          lang: options.lang,
        }),
      );
    },
    mutationFn: () => {
      const payload = options.getStartPayload();
      return createEvolutionWorktreeRun<SupervisedWorktreeRun>({
        sourceKind: payload.sourceKind,
        datasetName: payload.sourceKind === "dataset" ? payload.datasetName : "",
        datasetLimit: payload.datasetLimit,
        bundleName: payload.sourceKind === "bundle" ? payload.bundleName : "",
        keepWorktree: payload.keepWorktree,
        approvalMode: payload.approvalMode,
        mode: payload.currentIntakeMode === "auto" ? "auto" : "manual",
        executionMode: "real",
        confirmRealLlmCost: true,
        mentalModelMode: payload.mentalModelMode,
        uiRoute: uiRoute(),
        clientAction: "start_supervised_worktree_run",
      });
    },
    onSuccess: async (snapshot) => {
      options.setActionFeedback("");
      feedback.success(snapshot.latestMessage || options.t("startClosedLoopQueued"));
      options.selectSupervisedWorktreeRun(snapshot.runId);
      options.setLiveActiveRun((current: any) =>
        options.isLocalSupervisedStartPlaceholder(current) ? null : current,
      );
      await options.afterWorktreeRunChanged();
    },
    onError: (error) => {
      options.setActionFeedback("");
      reportError(error);
      options.setLiveActiveRun((current: any) =>
        options.isLocalSupervisedStartPlaceholder(current) ? null : current,
      );
      void options.afterWorktreeRunChanged();
    },
  });

  const startSimulationWorktreeRunMutation = useMutation({
    onMutate: () => {
      options.setActionFeedback("");
    },
    mutationFn: () => {
      const payload = options.getStartPayload();
      return createEvolutionWorktreeRun<SupervisedWorktreeRun>({
        sourceKind: payload.sourceKind,
        datasetName: payload.sourceKind === "dataset" ? payload.datasetName : "",
        datasetLimit: payload.datasetLimit,
        bundleName: payload.sourceKind === "bundle" ? payload.bundleName : "",
        keepWorktree: payload.keepWorktree,
        approvalMode: payload.approvalMode,
        mode: payload.currentIntakeMode === "auto" ? "auto" : "manual",
        executionMode: "simulation",
        confirmRealLlmCost: false,
        mentalModelMode: payload.mentalModelMode,
        uiRoute: uiRoute(),
        clientAction: "start_supervised_worktree_simulation",
      });
    },
    onSuccess: async (snapshot) => {
      feedback.success(snapshot.latestMessage || options.t("startClosedLoopQueued"));
      options.selectSupervisedWorktreeRun(snapshot.runId);
      await options.afterWorktreeRunChanged();
    },
    onError: reportError,
  });

  const startSelfWorktreeRunMutation = useMutation({
    onMutate: () => {
      options.setSelfActionFeedback("");
    },
    mutationFn: () => {
      const payload = options.getSelfStartPayload();
      return createSelfEvolutionWorktreeRun<SupervisedWorktreeRun>({
        goal: payload.goal,
        sourceKind: "bundle",
        bundleName: payload.bundleName,
        mode: "manual",
        executionMode: "simulation",
        confirmRealLlmCost: false,
        uiRoute: uiRoute(),
      });
    },
    onSuccess: async (snapshot) => {
      feedback.success(snapshot.latestMessage || options.t("startSelfWorktreeQueued"));
      await options.afterWorktreeRunChanged();
    },
    onError: reportError,
  });

  const startSelfObservationMutation = useMutation({
    onMutate: () => {
      options.setSelfActionFeedback("");
    },
    mutationFn: (payload: Record<string, unknown>) =>
      startSelfObservationRun<SelfObservationRun>({ ...payload, uiRoute: "/evolution?track=self" }),
    onSuccess: async (snapshot) => {
      queryClient.setQueryData(
        queryKeys.evolutionSelfObservationRun(snapshot.runId),
        snapshot,
      );
      options.setSelectedSelfObservationRunId(snapshot.runId);
      options.setSelfActionFeedback("");
      feedback.success(options.lang === "zh" ? "观察启动请求已受理" : "Observation start request accepted");
      await options.afterSelfEvolutionChanged();
    },
    onError: reportError,
  });

  const selfObservationActionMutation = useMutation({
    onMutate: () => {
      options.setSelfActionFeedback("");
    },
    mutationFn: ({ runId, action }: { runId: string; action: string }) =>
      postSelfObservationRunAction<SelfObservationRun>(runId, action),
    onSuccess: async (snapshot) => {
      queryClient.setQueryData(
        queryKeys.evolutionSelfObservationRun(snapshot.runId),
        snapshot,
      );
      options.setSelectedSelfObservationRunId(snapshot.runId);
      options.setSelfActionFeedback("");
      feedback.success(options.lang === "zh" ? "观察操作已提交" : "Observation action submitted");
      await options.afterSelfEvolutionChanged();
    },
    onError: reportError,
  });

  const startSelfAutonomousLoopMutation = useMutation({
    onMutate: () => {
      options.setSelfActionFeedback("");
    },
    mutationFn: (payload: SelfEvolutionAutonomousLoopStartRequest) =>
      startSelfEvolutionAutonomousLoop(payload),
    onSuccess: async () => {
      feedback.success(
        options.lang === "zh"
          ? "自动闭环已启动，Agent 正在观察现状并制定计划。"
          : "The autonomous loop started. Agents are observing and planning.",
      );
      await options.afterSelfEvolutionChanged();
    },
    onError: reportError,
  });

  const selfAutonomousLoopActionMutation = useMutation({
    onMutate: () => {
      options.setSelfActionFeedback("");
    },
    mutationFn: (payload: SelfEvolutionAutonomousLoopActionRequest) =>
      executeSelfEvolutionAutonomousLoopAction(payload),
    onSuccess: async (snapshot) => {
      feedback.report({
        tone: snapshot.error?.message ? "error" : "success",
        message: snapshot.error?.message || (snapshot.status === "completed"
          ? options.lang === "zh"
            ? "候选已创建 Git 提交，本地候选分支和工作树已清理。"
            : "The candidate was committed and its local branch and worktree were cleaned."
          : options.lang === "zh" ? "自动闭环操作已提交" : "Autonomous loop action submitted"),
      });
      await options.afterSelfEvolutionChanged();
    },
    onError: reportError,
  });

  const deleteSelfHistoryMutation = useMutation({
    onMutate: () => {
      options.setSelfActionFeedback("");
    },
    mutationFn: (txnIds: string[]) =>
      deleteSelfEvolutionHistory<SelfEvolutionHistoryDeleteResponse>(txnIds),
    onSuccess: async (payload) => {
      feedback.report({ tone: payload.blockedTxnIds?.length ? "warning" : "success", message: payload.summary || (options.lang === "zh" ? "历史记录已删除" : "History deleted") });
      await options.afterSelfEvolutionChanged();
    },
    onError: reportError,
  });

  const actionMutation = useMutation({
    mutationFn: (variables: { sessionId: string; action: string }) =>
      postEvolutionRunAction<EvolutionRunActionResponse>(variables.sessionId, variables.action),
    onSuccess: async (payload) => {
      options.setActionFeedback("");
      feedback.report({ tone: payload.lifecycle?.error ? "warning" : "success", message: payload.summary, details: payload.lifecycle?.error || undefined });
      await options.afterSupervisedWorkspaceChanged();
    },
    onError: reportError,
  });

  const approvalWorktreeActionMutation = useMutation({
    onMutate: () => {
      options.setActionFeedback("");
    },
    mutationFn: (variables: { runId: string; action: string; reviewerNote?: string }) =>
      postEvolutionWorktreeRunAction<SupervisedWorktreeRun>(variables.runId, {
        action: variables.action,
        reviewerNote: variables.reviewerNote,
      }),
    onSuccess: async (snapshot) => {
      options.setActionFeedback("");
      feedback.success(snapshot.latestMessage || options.statusLabel(snapshot.status));
      await options.afterWorktreeRunChanged();
    },
    // Approval can persist before integration fails; reload that authoritative decision.
    onError: (error) => { reportError(error); void options.afterWorktreeRunChanged(); },
  });

  return {
    startWorktreeRunMutation,
    startSimulationWorktreeRunMutation,
    startSelfWorktreeRunMutation,
    startSelfObservationMutation,
    selfObservationActionMutation,
    startSelfAutonomousLoopMutation,
    selfAutonomousLoopActionMutation,
    deleteSelfHistoryMutation,
    actionMutation,
    approvalWorktreeActionMutation,
  };
}
