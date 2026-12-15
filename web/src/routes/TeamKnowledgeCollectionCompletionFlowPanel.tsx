/**
 * Knowledge-collection one-click completion flow graph.
 * Wave 8K: extracted from TeamsRoute.tsx for domain componentization.
 */
import { useState } from "react";
import { ChevronDown, Link2, MessageSquare, RefreshCw } from "lucide-react";
import { Link } from "react-router-dom";

import { VNativeButton } from "../components/vui";
import { agentDisplayInfo } from "./agentDisplay";
import {
  sourceCollectionAgentRoleLabel,
  workflowIngestionStatusLabel,
} from "./teams/source-collection/presentationModel";
import {
  sourceCollectionCompletionFlowNodeState,
  type SourceCollectionStageModuleId,
} from "./teams/source-collection/stageProjection";
import researchStyles from "./TeamsRoute.research.styles";
import shellStyles from "./TeamsRoute.styles";
import workflowStyles from "./TeamsRoute.workflow.styles";
import type { SourceCollectionStageAgentChatStatus } from "./teams/teamSourceCollectionShellModel";

const styles = { ...shellStyles, ...researchStyles, ...workflowStyles } as Record<string, string>;

type Lang = "zh" | "en";

export type TeamKnowledgeCollectionCompletionFlowPanelProps = {
  lang: Lang;
  researchWorkflowTeamSelected: boolean;
  researchCanvasReadOnly: boolean;
  /**
   * board = full-width strip under canvas (legacy)
   * rail = compact 2×2 beside the next-step CTA (end-user home)
   */
  presentation?: "board" | "rail";
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  selectedTeamKnowledgeCollectionWorkRun: any;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  sourceCollectionCompletionFlow: any;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  sourceCollectionCompletionFlowNodes: any[];
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  sourceCollectionStageModules: Array<{ id: SourceCollectionStageModuleId; label: string }>;
  workflowIngestionTone: (value: string) => string;
  parseSourceCollectionStageModuleId: (value: string | null) => SourceCollectionStageModuleId | null;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  sourceCollectionStagePrimaryAgentBinding: (stageId: SourceCollectionStageModuleId) => any;
  sourceCollectionStageReturnRoute: (stageId: SourceCollectionStageModuleId) => string;
  openSourceCollectionStageAgentChat?: (stageId: SourceCollectionStageModuleId) => void;
  sourceCollectionStageAgentChatState?: (stageId: SourceCollectionStageModuleId) => {
    status: SourceCollectionStageAgentChatStatus;
  };
  allowStageAgentConfigurationFallback?: boolean;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  sourceCollectionStepClassName: (state: any) => string;
  runKnowledgeCollectionCompletionAction?: () => void;
  sourceCollectionCompletionActionDisabled: boolean;
  selectedTeamKnowledgeCollectionIngestPending: boolean;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  sourceCollectionActionDisabledTitle: (readiness: any, label: string) => string | undefined;
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  sourceCollectionCompletionActionReadiness: any;
};

export function TeamKnowledgeCollectionCompletionFlowPanel(props: TeamKnowledgeCollectionCompletionFlowPanelProps) {
  const {
    lang,
    researchWorkflowTeamSelected,
    researchCanvasReadOnly,
    presentation = "board",
    selectedTeamKnowledgeCollectionWorkRun,
    sourceCollectionCompletionFlow,
    sourceCollectionCompletionFlowNodes,
    sourceCollectionStageModules,
    workflowIngestionTone,
    parseSourceCollectionStageModuleId,
    sourceCollectionStagePrimaryAgentBinding,
    sourceCollectionStageReturnRoute,
    openSourceCollectionStageAgentChat,
    sourceCollectionStageAgentChatState,
    allowStageAgentConfigurationFallback = false,
    sourceCollectionStepClassName,
    runKnowledgeCollectionCompletionAction,
    sourceCollectionCompletionActionDisabled,
    selectedTeamKnowledgeCollectionIngestPending,
    sourceCollectionActionDisabledTitle,
    sourceCollectionCompletionActionReadiness,
  } = props;

  const [expanded, setExpanded] = useState(false);
  if (!researchWorkflowTeamSelected || !researchCanvasReadOnly) {
    return null;
  }
  const workRun = selectedTeamKnowledgeCollectionWorkRun;
  const flow = sourceCollectionCompletionFlow;
  const flowStatus = String(flow?.status || workRun?.status || "pending");
  const flowError = String(flow?.error || workRun?.error || "");
  const currentStageId = String(flow?.currentStageId || "");
  const rail = presentation === "rail";
  const stageNames = sourceCollectionCompletionFlowNodes.map(node => node.label).filter(Boolean).join("  →  ");
  const unavailableActionMessage = lang === "zh"
    ? "部分操作暂不可用，请刷新页面后重试。"
    : "Some actions are unavailable. Refresh this page and try again.";
  return (
    <section
      className={[
        styles.knowledgeCompletionFlowPanel,
        rail ? styles.knowledgeCompletionFlowPanelRail : styles.knowledgeCompletionFlowBoard,
      ].filter(Boolean).join(" ")}
      aria-label={lang === "zh" ? "一键流程图" : "One-click flow graph"}
      data-presentation={presentation}
    >
      {rail ? (
        <div className={styles.knowledgeCompletionFlowHeader}>
          <strong>{lang === "zh" ? "一键流程图" : "One-click flow graph"}</strong>
          <span className={`${styles.workflowTag} ${workflowIngestionTone(flowStatus)}`}>{workflowIngestionStatusLabel(flowStatus, lang)}</span>
        </div>
      ) : (
        <VNativeButton type="button" aria-expanded={expanded} onClick={() => setExpanded(value => !value)}
          className={styles.knowledgeCompletionFlowToggle}>
          <strong className={styles.knowledgeCompletionFlowTitle}>{lang === "zh" ? "一键流程图" : "One-click flow graph"}</strong>
          <span className={styles.knowledgeCompletionFlowSummary}>{workRun?.summary || workRun?.currentTask || stageNames}</span>
          <span className={workflowIngestionTone(flowStatus)}>{workflowIngestionStatusLabel(flowStatus, lang)}</span>
          <ChevronDown size={15} className={expanded ? styles.knowledgeCompletionFlowExpanded : ""} />
        </VNativeButton>
      )}
      {flowError ? (
        <div className={styles.workflowError}>
          {flow?.errorType || workRun?.errorType ? `${flow?.errorType || workRun?.errorType}: ` : ""}
          {flowError}
        </div>
      ) : null}
      {!openSourceCollectionStageAgentChat || !runKnowledgeCollectionCompletionAction ? (
        <p role="status" className={styles.workflowError}>{unavailableActionMessage}</p>
      ) : null}
      <div
        hidden={!rail && !expanded}
        className={[
          styles.knowledgeCompletionFlowNodes,
          rail ? styles.knowledgeCompletionFlowNodesRail : "",
        ].filter(Boolean).join(" ")}
      >
        {sourceCollectionCompletionFlowNodes.map((rawNode, index) => {
          const stageId = parseSourceCollectionStageModuleId(String(rawNode.stageId || "")) ?? "finding";
          const node = { ...rawNode, stageId };
          const nodeState = sourceCollectionCompletionFlowNodeState(node.status);
          const binding = sourceCollectionStagePrimaryAgentBinding(stageId);
          const chatStatus = sourceCollectionStageAgentChatState?.(stageId).status;
          const canOpenAgentConfiguration = allowStageAgentConfigurationFallback
            && !String(binding?.agent?.agentId || "").trim();
          const chatDisabledReason = !openSourceCollectionStageAgentChat
            ? unavailableActionMessage
            : chatStatus === "loading"
              ? (lang === "zh" ? "正在加载阶段私聊，请稍候。" : "Stage chat is loading. Please wait.")
              : chatStatus === "blocked" && !canOpenAgentConfiguration
                ? (lang === "zh" ? "请先开始资料搜集，再打开阶段私聊。" : "Start source collection before opening stage chat.")
                : "";
          const bindingDisplay = binding?.agent ? agentDisplayInfo(binding.agent, lang) : null;
          const agentLabel =
            bindingDisplay?.name
            || binding?.agentId
            || sourceCollectionAgentRoleLabel(node.agentRole, lang);
          const isCurrent = currentStageId === node.stageId || nodeState === "active";
          return (
            <article
              key={`${node.stageId}-${index}`}
              className={[
                styles.knowledgeCompletionFlowNode,
                rail ? styles.knowledgeCompletionFlowNodeRail : "",
                sourceCollectionStepClassName(nodeState),
                isCurrent ? styles.knowledgeCompletionFlowNodeCurrent : "",
              ].filter(Boolean).join(" ")}
            >
              <div className={styles.knowledgeCompletionFlowNodeHeader}>
                <strong>{String(index + 1).padStart(2, "0")}</strong>
                <span>{workflowIngestionStatusLabel(String(node.status || ""), lang)}</span>
              </div>
              <div className={styles.knowledgeCompletionFlowNodeBody}>
                <b>{node.label || sourceCollectionStageModules.find((module: any) => module.id === stageId)?.label || stageId}</b>
                <small className={rail ? "line-clamp-1" : undefined}>
                  {lang === "zh" ? `Agent：${agentLabel}` : `Agent: ${agentLabel}`}
                </small>
                <em>
                  {lang === "zh" ? "输入" : "in"} {Number(node.inputCount || 0)}
                  {" · "}
                  {lang === "zh" ? "输出" : "out"} {Number(node.outputCount || 0)}
                </em>
                {!rail && node.detail ? <p>{node.detail}</p> : null}
                {rail && node.detail ? (
                  <p className="line-clamp-2 m-0">{node.detail}</p>
                ) : null}
                {openSourceCollectionStageAgentChat && chatDisabledReason ? (
                  <small role="status">{chatDisabledReason}</small>
                ) : null}
                {node.errorType ? <p className={styles.knowledgeCompletionFlowError}>{node.errorType}</p> : null}
              </div>
              <div className={styles.knowledgeCompletionFlowActions}>
                <Link to={sourceCollectionStageReturnRoute(stageId)}>
                  <Link2 size={13} />
                  {lang === "zh" ? "阶段详情" : "Stage detail"}
                </Link>
                <VNativeButton
                  type="button"
                  disabled={Boolean(chatDisabledReason)}
                  title={chatDisabledReason || undefined}
                  onClick={() => openSourceCollectionStageAgentChat?.(node.stageId)}
                >
                  <MessageSquare size={13} />
                  {lang === "zh" ? "Agent 私聊" : "Agent chat"}
                </VNativeButton>
                {nodeState === "failed" ? (
                  <VNativeButton
                    type="button"
                    onClick={runKnowledgeCollectionCompletionAction}
                    disabled={!runKnowledgeCollectionCompletionAction || sourceCollectionCompletionActionDisabled || selectedTeamKnowledgeCollectionIngestPending}
                    title={
                      !runKnowledgeCollectionCompletionAction ? unavailableActionMessage
                      : sourceCollectionActionDisabledTitle(sourceCollectionCompletionActionReadiness, lang === "zh" ? "重新执行搜集闭环" : "Rerun collection loop")
                      ?? (lang === "zh"
                        ? "会重新执行资料搜集→提炼→证据关系→知识入库整套闭环（含重新检索），不是只重试这一个节点"
                        : "Reruns the whole search→extract→relations→ingest loop (including fresh searches), not just this node")
                    }
                  >
                    <RefreshCw size={13} />
                    {lang === "zh" ? "重新执行搜集闭环" : "Rerun collection loop"}
                  </VNativeButton>
                ) : null}
              </div>
            </article>
          );
        })}
      </div>
    </section>
  );
}
