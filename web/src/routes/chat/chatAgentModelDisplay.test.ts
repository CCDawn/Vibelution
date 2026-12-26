import { describe, expect, it } from "vitest";
import workbenchSource from "./ChatCodingRouteWorkbench.tsx?raw";
import sessionDetailQueriesSource from "./useChatSessionDetailQueries.ts?raw";
import surfaceModelSource from "./useChatConversationSurfaceModel.tsx?raw";

// The boundary matters: legacy draft model pins remain readable for the
// independent financial bridge, but ordinary Agent sends must ignore them.
describe("ordinary Agent model authority", () => {
  it("does not submit a saved composer override", () => {
    const start = workbenchSource.indexOf("} = useChatComposerSubmitActions({");
    expect(start).toBeGreaterThan(0);
    const submitProps = workbenchSource.slice(start, workbenchSource.indexOf("\n  });", start));
    expect(submitProps).toContain("turnModelSelection: financeSurface && activeSessionId ? turnModelSelections[activeSessionId] ?? null : null");
  });

  it("displays the bound Agent model without requiring the full choice list", () => {
    const start = workbenchSource.indexOf("const sessionModelOptionsError");
    expect(start).toBeGreaterThan(0);
    const modelControls = workbenchSource.slice(start, workbenchSource.indexOf("\n  useEffect", workbenchSource.indexOf("const agentModel =", start)));
    expect(modelControls).toContain("describeSessionModelOptionsError(sessionLlmOptionsQuery.error, lang)");
    expect(modelControls).toContain('const unboundSessionModel = sessionModelOptionsError?.kind === "unbound_model"');
    expect(modelControls).toContain("const agentModel = unboundSessionModel ? null : sessionLlmOptions?.model ?? null");
    expect(modelControls).toContain("model: agentModel");
    expect(modelControls).toContain("error: sessionLlmOptionsQuery.isError && !unboundSessionModel");
    expect(modelControls).toContain("SessionModelOptionsRecoveryNotice");
    expect(modelControls).toContain("const handleOpenAgentModelConfig = useCallback");
    expect(modelControls).toContain("navigate(sessionModelConfigHref)");
    expect(modelControls).toContain("onRetry={() => void sessionLlmOptionsQuery.refetch()}");
    expect(modelControls).toContain('configSection: "models"');
    expect(modelControls).toContain('returnLabel: "chat"');
    expect(modelControls).toContain("returnTo: `${location.pathname}${location.search}`");
    expect(modelControls).not.toContain("choices");
    expect(modelControls).not.toContain("onSelectionChange");
    expect(modelControls).not.toContain("setTurnModelSelections");
    expect(workbenchSource).toContain("preface: sessionModelRecoveryNotice");
    expect(surfaceModelSource).toContain("handleOpenAgentModelConfig: () => void");
    expect(surfaceModelSource).toContain("onOpenAgentModelConfig: !financeSurface && !verifiedCompanionMode && activeSessionAgent");
    expect(surfaceModelSource).toContain("? handleOpenAgentModelConfig");
    expect(surfaceModelSource).not.toContain("? () => handleOpenAgentConfig(activeSessionAgent");
    expect(workbenchSource).toContain("useChatSessionDetailQueries({");
    expect(sessionDetailQueriesSource).toContain('refetchOnMount: "always"');
  });

  it("locks ordinary Agent chat only for the exact unbound-model rejection", () => {
    const start = workbenchSource.indexOf("const modelSetupBlocked =");
    expect(start).toBeGreaterThan(0);
    const block = workbenchSource.slice(start, workbenchSource.indexOf("\n  const {", start));
    expect(block).toContain("!financeSurface");
    expect(block).toContain("!verifiedCompanionMode");
    expect(block).toContain("unboundSessionModel");

    const bridgeStart = workbenchSource.indexOf("} = useChatComposerBridgeState({");
    expect(bridgeStart).toBeGreaterThan(0);
    const bridgeCall = workbenchSource.slice(bridgeStart, workbenchSource.indexOf("\n  });", bridgeStart));
    expect(bridgeCall).toContain("modelSetupBlocked");

    const submitStart = workbenchSource.indexOf("} = useChatComposerSubmitActions({");
    expect(submitStart).toBeGreaterThan(0);
    const submitCall = workbenchSource.slice(submitStart, workbenchSource.indexOf("\n  });", submitStart));
    expect(submitCall).toContain("modelSetupBlocked");
  });

  it("sizes the context ring from saved scoped parameters instead of only the last call", () => {
    const start = workbenchSource.indexOf("const composerContextRing = useMemo");
    const ring = workbenchSource.slice(start, workbenchSource.indexOf("\n  const {", start));
    expect(ring).toContain("resolveComposerContextUsage({");
    expect(ring).toContain("contextUsage: detail?.contextUsage");
    expect(ring).toContain("contextComposition: lastContextComposition");
    expect(ring).toContain("usageUsed: usage.used");
    expect(ring).toContain("observedLimit: usage.limit");
    expect(ring).toContain("resolveComposerContextLimit({");
    expect(ring).toContain("modelParameters: !financeSurface && !verifiedCompanionMode ? sessionLlmOptionsQuery.data : undefined");
    expect(ring).toContain("agentId: detail?.agentId");
    expect(ring).toContain("sessionLlmOptionsQuery.data,");
  });
});
