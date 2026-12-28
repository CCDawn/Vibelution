import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import {
  fetchSessionToolApprovalExternalPreview,
  type SessionExternalToolApprovalDecision,
  type SessionExternalToolApprovalPreview,
  type SessionToolApprovalDecision,
} from "../../api/chat";
import type {
  AgentToolGovernanceRequest,
  SessionDetail,
  SessionToolApprovalRequest,
} from "../../api/types";
import {
  toolApprovalLabels,
  toolApprovalRiskLabel,
  toolApprovalScopeLabel,
} from "./toolApprovalLabels";
import {
  APPROVAL_DEV_TOOL_BUNDLE_TOOLS,
  approvalGrantMapsToSessionTool,
  externalToolApprovalPreviewText,
  toolApprovalActionPreview,
  toolApprovalDisplayName,
} from "./toolApprovalPreview";
import type { ChatSessionWorkspaceToolApproval } from "./ChatSessionWorkspacePanel";

const EXTERNAL_PREVIEW_RETRY_MS = 1500;

type ExternalPreviewState =
  | { key: string; status: "loading" }
  | { key: string; status: "ready"; preview: SessionExternalToolApprovalPreview }
  | { key: string; status: "error"; message: string };

function errorText(error: unknown, fallback: string): string {
  const message = error instanceof Error ? error.message : typeof error === "string" ? error : "";
  const trimmed = message.trim();
  return trimmed ? trimmed.slice(0, 300) : fallback;
}

export interface UseChatToolApprovalBridgeParams {
  detail: SessionDetail | null | undefined;
  sessionToolApprovals: SessionToolApprovalRequest[] | undefined;
  activeSessionId: string | null;
  lang: "zh" | "en";
  resolveSessionToolApprovalMutation: {
    isPending: boolean;
    variables?: { request: SessionToolApprovalRequest; decision: SessionToolApprovalDecision };
    mutate: (variables: { request: SessionToolApprovalRequest; decision: SessionToolApprovalDecision }) => void;
  };
  resolveExternalSessionToolApprovalMutation: {
    isPending: boolean;
    error?: unknown;
    variables?: {
      request: SessionToolApprovalRequest;
      decision: SessionExternalToolApprovalDecision;
      expectedRevision: string;
    };
    mutate: (variables: {
      request: SessionToolApprovalRequest;
      decision: SessionExternalToolApprovalDecision;
      expectedRevision: string;
    }) => void;
  };
  resolveToolApprovalMutation: {
    isPending: boolean;
    variables?: { request: AgentToolGovernanceRequest; decision: "approve" | "reject" };
    mutate: (variables: { request: AgentToolGovernanceRequest; decision: "approve" | "reject" }) => void;
  };
  /** b3: one-click session trust for the execute/write development tools. */
  trustDevelopmentToolsMutation: {
    isPending: boolean;
    variables?: { sessionId: string; requestId: string };
    mutate: (variables: { sessionId: string; requestId: string }) => void;
  };
}

export interface ChatToolApprovalBridgeState {
  pendingToolGovernanceApproval: AgentToolGovernanceRequest | null;
  pendingSessionToolApproval: SessionToolApprovalRequest | null;
  sessionIdsNeedingApproval: string[];
  pendingToolApprovalLabels: Array<{ id: string; label: string }>;
  pendingToolApprovalRawTitle: string;
  pendingToolApprovalActionPreview: string;
  pendingToolApprovalScope: string;
  pendingToolApprovalRisk: string;
  pendingToolApprovalPending: boolean;
  toolApproval: ChatSessionWorkspaceToolApproval | null;
}

export function useChatToolApprovalBridge({
  detail,
  sessionToolApprovals,
  activeSessionId,
  lang,
  resolveSessionToolApprovalMutation,
  resolveExternalSessionToolApprovalMutation,
  resolveToolApprovalMutation,
  trustDevelopmentToolsMutation,
}: UseChatToolApprovalBridgeParams): ChatToolApprovalBridgeState {
  const pendingToolGovernanceApproval = useMemo(
    () => (detail?.pendingToolGovernanceRequests ?? []).find((request) => request.status === "pending_review") ?? null,
    [detail?.pendingToolGovernanceRequests],
  );

  const pendingSessionToolApproval = useMemo(
    () => (sessionToolApprovals ?? []).find((request) => request.status === "pending") ?? null,
    [sessionToolApprovals],
  );

  const externalTaskApproval = pendingSessionToolApproval?.externalTaskApproval === true;
  const assistantArgumentsInvalid = pendingSessionToolApproval?.toolName === "personal_assistant_manage_tool"
    && pendingSessionToolApproval.argumentSummary?.assistantArgumentsInvalid === true;

  const externalApprovalKey = pendingSessionToolApproval && externalTaskApproval
    ? JSON.stringify([
      pendingSessionToolApproval.sessionId,
      pendingSessionToolApproval.requestId,
      pendingSessionToolApproval.turnId,
      pendingSessionToolApproval.agentId,
      pendingSessionToolApproval.callId,
      pendingSessionToolApproval.toolName,
      pendingSessionToolApproval.createdAt,
      pendingSessionToolApproval.approval,
      pendingSessionToolApproval.risk,
      pendingSessionToolApproval.permissionPreset,
      pendingSessionToolApproval.decisionFingerprint,
      pendingSessionToolApproval.configRevision,
      pendingSessionToolApproval.configHash,
    ])
    : "";

  const [externalPreviewAttempt, setExternalPreviewAttempt] = useState(0);
  const [externalPreviewState, setExternalPreviewState] = useState<ExternalPreviewState | null>(null);

  useEffect(() => {
    if (!pendingSessionToolApproval || !externalTaskApproval || !externalApprovalKey) {
      setExternalPreviewState(null);
      return;
    }
    const request = pendingSessionToolApproval;
    let active = true;
    let retryCount = 0;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    setExternalPreviewState({ key: externalApprovalKey, status: "loading" });
    const load = () => {
      void fetchSessionToolApprovalExternalPreview(request)
        .then((preview) => {
          if (!active) return;
          setExternalPreviewState((current) => (
            current && current.key !== externalApprovalKey
              ? current
              : { key: externalApprovalKey, status: "ready", preview }
          ));
        })
        .catch((error: unknown) => {
          if (!active) return;
          const message = errorText(
            error,
            lang === "zh" ? "外部任务审批预览暂时不可用" : "External task approval preview is unavailable",
          );
          setExternalPreviewState((current) => (
            current && current.key !== externalApprovalKey
              ? current
              : { key: externalApprovalKey, status: "error", message }
          ));
          if (retryCount >= 3) return;
          retryCount += 1;
          retryTimer = setTimeout(() => {
            if (active) load();
          }, EXTERNAL_PREVIEW_RETRY_MS);
        });
    };
    load();
    return () => {
      active = false;
      if (retryTimer) clearTimeout(retryTimer);
    };
    // The scalar key captures request identity without restarting on poll re-renders.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [externalApprovalKey, externalPreviewAttempt]);

  const lastExternalDecisionErrorRef = useRef<{ key: string; error: unknown } | null>(null);
  const externalDecisionError = resolveExternalSessionToolApprovalMutation.error;
  const externalDecisionErrorIsCurrent = Boolean(
    externalDecisionError
    && pendingSessionToolApproval
    && resolveExternalSessionToolApprovalMutation.variables?.request.requestId
      === pendingSessionToolApproval.requestId
    && resolveExternalSessionToolApprovalMutation.variables?.request.sessionId
      === pendingSessionToolApproval.sessionId,
  );
  const currentExternalDecisionError = externalDecisionErrorIsCurrent ? externalDecisionError : null;
  useEffect(() => {
    if (!externalApprovalKey || !currentExternalDecisionError) {
      lastExternalDecisionErrorRef.current = null;
      return;
    }
    const previous = lastExternalDecisionErrorRef.current;
    if (previous && previous.key === externalApprovalKey && previous.error === currentExternalDecisionError) {
      return;
    }
    lastExternalDecisionErrorRef.current = { key: externalApprovalKey, error: currentExternalDecisionError };
    setExternalPreviewAttempt((value) => value + 1);
  }, [externalApprovalKey, currentExternalDecisionError]);

  const externalPreviewReady = Boolean(
    externalTaskApproval
    && pendingSessionToolApproval
    && externalPreviewState?.key === externalApprovalKey
    && externalPreviewState.status === "ready",
  );
  const externalPreview = externalPreviewReady && externalPreviewState?.status === "ready"
    ? externalPreviewState.preview
    : null;
  const externalPreviewLoading = Boolean(
    externalTaskApproval
    && (
      !externalPreviewState
      || externalPreviewState.key !== externalApprovalKey
      || externalPreviewState.status === "loading"
    ),
  );
  const externalPreviewError = externalTaskApproval
    && externalPreviewState?.key === externalApprovalKey
    && externalPreviewState.status === "error"
    ? externalPreviewState.message
    : "";

  const zh = lang === "zh";
  const externalTaskApprovalNotice = externalTaskApproval
    ? (
      externalPreviewLoading
        ? (zh
          ? "正在读取外部任务的完整操作预览，核对完成前不能批准；你仍可拒绝本次请求。"
          : "Loading the complete action preview for this external task. Approval stays disabled until it matches; you may still decline this request.")
        : externalPreviewError
          ? (zh
            ? `完整操作预览无法核对：${externalPreviewError}。批准保持禁用；你仍可拒绝本次请求。`
            : `Complete action preview could not be verified: ${externalPreviewError}. Approval stays disabled; you may still decline this request.`)
          : currentExternalDecisionError
            ? (zh
              ? `外部任务审批未完成：${errorText(currentExternalDecisionError, "请重试")}。已重新核对完整参数，请确认后重试或拒绝。`
              : `External task approval was not completed: ${errorText(currentExternalDecisionError, "retry required")}. Complete arguments were re-verified; review and retry or decline.`)
            : (zh
              ? "这是外部任务发起的审批。已核对完整原始参数和执行参数；仅支持本次批准或拒绝，不能给予本会话或永久授权。"
              : "This approval belongs to an external task. Complete original and execution arguments were verified; only one-time approval or decline is available—no session or durable grant.")
    )
    : undefined;
  const assistantArgumentsInvalidNotice = assistantArgumentsInvalid
    ? (zh
      ? "这次个人助理调用的参数无法核对，不能批准。请拒绝后重新发起。"
      : "The arguments for this personal assistant call cannot be verified, so approval is disabled. Decline and request again.")
    : undefined;
  const approvalNotice = assistantArgumentsInvalid
    ? assistantArgumentsInvalidNotice
    : externalTaskApprovalNotice;
  const approveDisabled = assistantArgumentsInvalid || (externalTaskApproval && !externalPreviewReady);

  const sessionIdsNeedingApproval = useMemo(
    () => (
      activeSessionId
      && (pendingSessionToolApproval || pendingToolGovernanceApproval)
        ? [activeSessionId]
        : []
    ),
    [activeSessionId, pendingSessionToolApproval, pendingToolGovernanceApproval],
  );

  const pendingToolApprovalLabels = useMemo(
    () => pendingSessionToolApproval
      ? [{
        id: pendingSessionToolApproval.toolName,
        label: toolApprovalDisplayName(pendingSessionToolApproval.toolName, lang),
      }]
      : toolApprovalLabels(pendingToolGovernanceApproval),
    [lang, pendingSessionToolApproval, pendingToolGovernanceApproval],
  );

  const pendingToolApprovalRawTitle = pendingToolApprovalLabels.map((item) => item.id).join("、");

  const pendingToolApprovalActionPreview = pendingSessionToolApproval
    ? (
      externalTaskApproval && externalPreview
        ? externalToolApprovalPreviewText(externalPreview, lang)
        : toolApprovalActionPreview(pendingSessionToolApproval.argumentSummary, pendingSessionToolApproval.toolName, lang)
    )
    : pendingToolApprovalLabels.map((item) => item.label).join(" · ");

  const pendingToolApprovalScope = pendingSessionToolApproval
    ? (
      externalTaskApproval
        ? (zh ? "外部任务 · 仅本次" : "external task · this call")
        : (zh ? "本次调用" : "this call")
    )
    : toolApprovalScopeLabel(pendingToolGovernanceApproval?.grantScope, lang);

  const pendingToolApprovalRisk = toolApprovalRiskLabel(
    pendingSessionToolApproval?.risk ?? pendingToolGovernanceApproval?.riskLevel,
    lang,
  );

  const externalDecisionPending = Boolean(
    pendingSessionToolApproval
    && resolveExternalSessionToolApprovalMutation.isPending
    && resolveExternalSessionToolApprovalMutation.variables?.request.requestId === pendingSessionToolApproval.requestId,
  );
  const pendingToolApprovalPending = Boolean(
    pendingSessionToolApproval
      ? (
        externalDecisionPending
        || (
          resolveSessionToolApprovalMutation.isPending
          && resolveSessionToolApprovalMutation.variables?.request.requestId === pendingSessionToolApproval.requestId
        )
      )
      : (
        pendingToolGovernanceApproval
        && resolveToolApprovalMutation.isPending
        && resolveToolApprovalMutation.variables?.request.requestId === pendingToolGovernanceApproval.requestId
      ),
  );

  const handleApproveToolApproval = useCallback(() => {
    if (assistantArgumentsInvalid) {
      return;
    }
    if (externalTaskApproval) {
      if (
        !pendingSessionToolApproval
        || !externalPreviewReady
        || !externalPreview
      ) {
        return;
      }
      resolveExternalSessionToolApprovalMutation.mutate({
        request: pendingSessionToolApproval,
        decision: "accept",
        expectedRevision: externalPreview.revision,
      });
      return;
    }
    if (pendingSessionToolApproval) {
      resolveSessionToolApprovalMutation.mutate({
        request: pendingSessionToolApproval,
        decision: "accept",
      });
      return;
    }
    if (!pendingToolGovernanceApproval) {
      return;
    }
    resolveToolApprovalMutation.mutate({ request: pendingToolGovernanceApproval, decision: "approve" });
  }, [
    assistantArgumentsInvalid,
    externalPreview,
    externalPreviewReady,
    externalTaskApproval,
    pendingSessionToolApproval,
    pendingToolGovernanceApproval,
    resolveExternalSessionToolApprovalMutation,
    resolveSessionToolApprovalMutation,
    resolveToolApprovalMutation,
  ]);

  /** A2b: the "A" button copy says session-scoped — make the decision match. */
  const handleApproveToolForSession = useMemo(() => {
    if (
      !pendingSessionToolApproval
      || externalTaskApproval
      || assistantArgumentsInvalid
      || pendingSessionToolApproval.approval === "always"
    ) {
      return undefined;
    }
    const availableDecisions = pendingSessionToolApproval.availableDecisions;
    if (approvalGrantMapsToSessionTool(pendingSessionToolApproval.toolName)) {
      // Shell/file dev tools: exact-args and durable grants never repeat-hit,
      // so "A" maps to the tool-level session grant the copy describes.
      if (availableDecisions.includes("acceptForSessionTool")) {
        return () => {
          resolveSessionToolApprovalMutation.mutate({
            request: pendingSessionToolApproval,
            decision: "acceptForSessionTool",
          });
        };
      }
      // Red-lined calls (network/destructive risk) keep the narrow same-scope tier.
      if (!availableDecisions.includes("acceptForSession")) {
        return undefined;
      }
      return () => {
        resolveSessionToolApprovalMutation.mutate({
          request: pendingSessionToolApproval,
          decision: "acceptForSession",
        });
      };
    }
    if (
      !(
        availableDecisions.includes("acceptAlways")
        || availableDecisions.includes("acceptForSession")
      )
    ) {
      return undefined;
    }
    return () => {
      const decision = availableDecisions.includes("acceptAlways")
        ? "acceptAlways"
        : "acceptForSession";
      resolveSessionToolApprovalMutation.mutate({
        request: pendingSessionToolApproval,
        decision,
      });
    };
  }, [
    assistantArgumentsInvalid,
    externalTaskApproval,
    pendingSessionToolApproval,
    resolveSessionToolApprovalMutation,
  ]);

  /**
   * b1: coarser opt-in tier — every call of this tool for the rest of the
   * session. For shell/file dev tools the "A" button already performs exactly
   * this action, so the redundant standalone button is not offered again.
   */
  const handleApproveToolForSessionTool = useMemo(() => {
    if (
      !pendingSessionToolApproval
      || externalTaskApproval
      || assistantArgumentsInvalid
      || approvalGrantMapsToSessionTool(pendingSessionToolApproval.toolName)
      || !pendingSessionToolApproval.availableDecisions.includes("acceptForSessionTool")
    ) {
      return undefined;
    }
    return () => {
      resolveSessionToolApprovalMutation.mutate({
        request: pendingSessionToolApproval,
        decision: "acceptForSessionTool",
      });
    };
  }, [
    assistantArgumentsInvalid,
    externalTaskApproval,
    pendingSessionToolApproval,
    resolveSessionToolApprovalMutation,
  ]);

  /**
   * b3: one click trusts every execute/write development tool for this
   * session. The server resolves the current pending request exactly like
   * acceptForSessionTool and adds the same tool-level grants for the rest of
   * the bundle; no new grant mechanism, expiry, or red line is introduced.
   */
  const handleApproveDevelopmentBundle = useMemo(() => {
    if (
      !pendingSessionToolApproval
      || externalTaskApproval
      || assistantArgumentsInvalid
      || pendingSessionToolApproval.approval === "always"
      || !APPROVAL_DEV_TOOL_BUNDLE_TOOLS.has(pendingSessionToolApproval.toolName)
      || !pendingSessionToolApproval.availableDecisions.includes("acceptForSessionTool")
    ) {
      return undefined;
    }
    return () => {
      trustDevelopmentToolsMutation.mutate({
        sessionId: pendingSessionToolApproval.sessionId,
        requestId: pendingSessionToolApproval.requestId,
      });
    };
  }, [
    assistantArgumentsInvalid,
    externalTaskApproval,
    pendingSessionToolApproval,
    trustDevelopmentToolsMutation,
  ]);

  /** b3: time-boxed delegation for low-risk assistant manage actions. */
  const handleApproveWithActionWindow = useMemo(() => {
    if (
      !pendingSessionToolApproval
      || externalTaskApproval
      || assistantArgumentsInvalid
      || !pendingSessionToolApproval.availableDecisions.includes("acceptWithActionWindow")
      || pendingSessionToolApproval.assistantActionWindow?.eligible !== true
    ) {
      return undefined;
    }
    return () => {
      resolveSessionToolApprovalMutation.mutate({
        request: pendingSessionToolApproval,
        decision: "acceptWithActionWindow",
      });
    };
  }, [
    assistantArgumentsInvalid,
    externalTaskApproval,
    pendingSessionToolApproval,
    resolveSessionToolApprovalMutation,
  ]);

  const handleRejectToolApproval = useCallback(() => {
    if (pendingSessionToolApproval) {
      if (externalTaskApproval) {
        if (externalPreviewReady && externalPreview) {
          resolveExternalSessionToolApprovalMutation.mutate({
            request: pendingSessionToolApproval,
            decision: "decline",
            expectedRevision: externalPreview.revision,
          });
        } else {
          // The bound preview is unavailable, but external requests always
          // accept a generic decline so the operator is never trapped.
          resolveSessionToolApprovalMutation.mutate({
            request: pendingSessionToolApproval,
            decision: "decline",
          });
        }
        return;
      }
      resolveSessionToolApprovalMutation.mutate({
        request: pendingSessionToolApproval,
        decision: "decline",
      });
      return;
    }
    if (!pendingToolGovernanceApproval) {
      return;
    }
    resolveToolApprovalMutation.mutate({ request: pendingToolGovernanceApproval, decision: "reject" });
  }, [
    externalPreview,
    externalPreviewReady,
    externalTaskApproval,
    pendingSessionToolApproval,
    pendingToolGovernanceApproval,
    resolveExternalSessionToolApprovalMutation,
    resolveSessionToolApprovalMutation,
    resolveToolApprovalMutation,
  ]);

  const toolApproval = useMemo(() => {
    if (!pendingSessionToolApproval && !pendingToolGovernanceApproval) {
      return null;
    }
    return {
      requestId: pendingSessionToolApproval?.requestId
        || pendingToolGovernanceApproval?.requestId
        || "",
      pending: pendingToolApprovalPending,
      rawTitle: pendingToolApprovalRawTitle,
      riskLabel: pendingToolApprovalRisk,
      scopeLabel: pendingToolApprovalScope,
      toolLabels: pendingToolApprovalLabels,
      actionPreview: pendingToolApprovalActionPreview,
      fullActionPreview: externalTaskApproval || pendingSessionToolApproval?.toolName === "desktop_control_tool",
      sessionGrantScope: pendingToolGovernanceApproval
        ? {
          ...(pendingSessionToolApproval?.sessionGrantScope ?? {}),
          __toolGovernance: {
            targetAgentLabel: [pendingToolGovernanceApproval.targetAgentName,
              pendingToolGovernanceApproval.targetAgentCode].filter(Boolean).join(" · "),
            proposedByLabel: pendingToolGovernanceApproval.proposedByAgentCode
              || pendingToolGovernanceApproval.proposedByAgentName
              || "",
            grantTools: pendingToolGovernanceApproval.policyDelta?.grantTools ?? [],
            revokeTools: pendingToolGovernanceApproval.policyDelta?.revokeTools ?? [],
            reason: pendingToolGovernanceApproval.reason || "",
            riskTags: pendingToolGovernanceApproval.riskTags ?? [],
          },
        }
        : pendingSessionToolApproval?.sessionGrantScope,
      toolName: pendingSessionToolApproval?.toolName || pendingToolApprovalLabels[0]?.id,
      assistantActionWindow: pendingSessionToolApproval?.assistantActionWindow,
      approveDisabled,
      approvalNotice,
      onApprove: handleApproveToolApproval,
      onApproveForSession: handleApproveToolForSession,
      onApproveForSessionTool: handleApproveToolForSessionTool,
      onApproveWithActionWindow: handleApproveWithActionWindow,
      onApproveForDevelopmentBundle: handleApproveDevelopmentBundle,
      onReject: handleRejectToolApproval,
    };
  }, [
    approvalNotice,
    approveDisabled,
    externalTaskApproval,
    handleApproveDevelopmentBundle,
    handleApproveToolApproval,
    handleApproveToolForSession,
    handleApproveToolForSessionTool,
    handleApproveWithActionWindow,
    handleRejectToolApproval,
    pendingSessionToolApproval,
    pendingToolGovernanceApproval,
    pendingToolApprovalPending,
    pendingToolApprovalRawTitle,
    pendingToolApprovalRisk,
    pendingToolApprovalScope,
    pendingToolApprovalLabels,
    pendingToolApprovalActionPreview,
  ]);

  return {
    pendingToolGovernanceApproval,
    pendingSessionToolApproval,
    sessionIdsNeedingApproval,
    pendingToolApprovalLabels,
    pendingToolApprovalRawTitle,
    pendingToolApprovalActionPreview,
    pendingToolApprovalScope,
    pendingToolApprovalRisk,
    pendingToolApprovalPending,
    toolApproval,
  };
}
