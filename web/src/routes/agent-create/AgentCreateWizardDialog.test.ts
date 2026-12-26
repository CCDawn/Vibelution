import { describe, expect, it } from "vitest";

import dialogSource from "./AgentCreateWizardDialog.tsx?raw";
import dialogStyles from "./AgentCreateWizardDialog.styles";
import panelSource from "../AgentCreatePanel.tsx?raw";

describe("AgentCreateWizardDialog contract", () => {
  it("hosts creation in VDialog with viewport-clamped content", () => {
    expect(dialogSource).toContain("<VDialog");
    expect(dialogSource).toContain("from \"../../components/vui\"");
    expect(dialogSource).toContain("onOpenChange={handleOpenChange}");
    expect(dialogSource).toContain("contentClassName={styles.dialogContent}");
    expect(dialogSource).toContain("triggerRef?.current");
    expect(dialogSource).toContain("document.getElementById(triggerId)");
    expect(dialogSource).toContain("requestAnimationFrame(() => {");
    expect(dialogSource).not.toContain("createPortal(");
    expect(dialogSource).not.toContain('document.body.style.overflow = "hidden"');
    expect(dialogStyles.dialogContent).toContain("min(880px");
    expect(dialogStyles.dialogContent).toContain("100dvh");
  });

  it("loads avatar options while open for create-time library picks", () => {
    expect(dialogSource).toContain("listAgentAvatarOptions({ modelId: selectedModelId })");
    expect(dialogSource).toContain('["agent-avatar-options", selectedModelId]');
    expect(dialogSource).toContain("avatarOptions=");
    expect(dialogSource).toContain("avatarOptionsPending=");
  });

  it("previews the backend-projected model logo instead of a role avatar", () => {
    expect(panelSource).toContain("avatarOptions?.modelDefault?.url");
    expect(panelSource).not.toContain('filename.startsWith("01-session")');
    expect(panelSource).toContain('"模型默认" : "Model default"');
  });

  it("loads options only while open, preserves the draft, and creates no implicit session", () => {
    expect(dialogSource).toContain("enabled: open");
    expect(dialogSource).toContain("draftDirty");
    expect(dialogSource).toContain("normalizeCreateDraftForWorkspace");
    // Field-level default backfill: the normalize effect must not gate on the
    // whole-draft dirty flag (defect 2026-09-25 #6, archive plan 2026-07-19:81).
    expect(dialogSource).toContain("if (!open || (!workspaceQuery.data && !toolBundles.length)) return;");
    expect(dialogSource).not.toContain("draftDirty ||");
    expect(dialogSource).toContain("createAgent(createAgentPayload(nextDraft, toolBundles))");
    expect(dialogSource).toContain("onStartConversation");
    expect(dialogSource).toContain("onStartConversation(createdAgent)");
    expect(dialogSource).not.toContain('fetchJson<SessionDetail>("/api/sessions"');
  });

  it("adds the newly created Agent to the chat directory cache before reconciliation", () => {
    expect(dialogSource).toContain("setQueryData<AgentInstance[]>(queryKeys.agents()");
    expect(dialogSource).toContain("afterAgentWorkspaceChanged()");
  });

  it("requires a successful saved-config probe before creation", () => {
    expect(dialogSource).toContain("testConfigLlm(");
    expect(dialogSource).toContain("publicConfig: {}");
    expect(dialogSource).toContain('capability: "text"');
    expect(dialogSource).toContain("probeUsableModelIds");
    expect(dialogSource).toContain("createDraftReady(draft, toolBundles, probeUsableModelIds)");
    expect(dialogSource).toContain('markProbe(modelId, "ok"');
    expect(dialogSource).toContain('markProbe(modelId, "fail"');
  });

  it("keeps discard confirmation and success actions inside the dialog body", () => {
    expect(dialogSource).toContain("discardConfirmOpen");
    expect(dialogSource).toContain("setDiscardConfirmOpen(true)");
    expect(dialogSource).toContain("createdAgent");
    expect(dialogSource).toContain("onStartConversation");
    expect(dialogStyles.confirmation).toContain("grid");
    expect(dialogStyles.success).toContain("min-h-[280px]");
  });

  it("keeps ordinary creation on one basic form and collapses professional settings", () => {
    expect(panelSource).toContain('data-testid="agent-create-basic"');
    expect(panelSource).toContain("const [advancedOpen, setAdvancedOpen] = useState(false)");
    expect(panelSource).toContain("aria-expanded={advancedOpen}");
    expect(panelSource).toContain("aria-controls={advancedPanelId}");
    expect(panelSource).toContain("默认权限范围");
    expect(panelSource).toContain("Default permission scope");
    expect(panelSource).not.toContain("activeStep");
    expect(panelSource).not.toContain("setActiveStep");
    expect(panelSource).not.toContain("wizardSteps");
    expect(panelSource).not.toContain("workingDirectory");
    expect(panelSource).not.toContain("permissionPreset");
  });
});
