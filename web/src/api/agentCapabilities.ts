import { fetchJson, fetchJsonWithTimeout } from "./client";

export type AgentCapabilityTemplateId = "general" | "coding" | "research" | "documents" | "operations";

export type AgentCapabilityTemplate = {
  id: AgentCapabilityTemplateId;
  label: string;
  labelEn: string;
  summary: string;
  summaryEn: string;
  requiredTools: string[];
  preferredTools: string[];
  environmentExecutables: string[];
  requiresNetwork: boolean;
  requiresWorkspaceWrite: boolean;
};

export type AgentCapabilityToolState =
  | "ready"
  | "missing_registration"
  | "dependency_unavailable"
  | "inactive_registration"
  | "policy_blocked"
  | "policy_restricted"
  | "policy_not_granted"
  | "approval_required"
  | "policy_unavailable";

export type AgentCapabilityTool = {
  name: string;
  role: "required" | "preferred";
  state: AgentCapabilityToolState;
  ready: boolean;
  registered: boolean;
  source: string;
  enabled: boolean;
  runtimeActive: boolean;
  llmVisible: boolean;
  permissionTier: string;
  requiresExplicitAllow: boolean;
  dependency: Record<string, unknown>;
  detail: string;
  actionKind: string;
  /** Only policy.allowedTools denials are safe to prefill into the existing draft. */
  draftAllowlistEligible: boolean;
};

export type AgentCapabilityGap = {
  code: string;
  severity: "info" | "warning" | string;
  source: "tool" | "environment" | "policy" | string;
  toolName?: string;
  role?: string;
  detail: string;
  actionKind: string;
};

export type AgentCapabilityDiagnostic = {
  templateId: AgentCapabilityTemplateId;
  status: "ready" | "needs_attention" | string;
  readiness: {
    requiredReady: number;
    requiredTotal: number;
    preferredReady: number;
    preferredTotal: number;
  };
  tools: AgentCapabilityTool[];
  gaps: AgentCapabilityGap[];
  authorizationError: string;
};

export type AgentCapabilityEnvironmentExecutable = {
  id: string;
  label: string;
  available: boolean;
  path: string;
  version: string;
};

export type AgentCapabilityEnvironment = {
  capturedAt: string;
  mode: string;
  platform: {
    system: string;
    release: string;
    machine: string;
    pythonVersion: string;
    cpuCount: number;
  };
  memory: {
    totalBytes: number;
    availableBytes: number;
    source: string;
  } | null;
  workspace: {
    path: string;
    resolvedPath: string;
    exists: boolean;
    readable: boolean;
    writable: boolean;
    totalBytes: number | null;
    freeBytes: number | null;
  };
  executables: AgentCapabilityEnvironmentExecutable[];
};

export type AgentCapabilityProbeExecutable = AgentCapabilityEnvironmentExecutable & {
  status: "ok" | "missing" | "timeout" | "error" | string;
  error: string;
  durationMs: number;
};

export type AgentCapabilityProbeCheck = {
  id: string;
  status: "pass" | "warn" | "fail" | string;
  observed: string;
};

export type AgentCapabilityProbe = {
  probedAt: string;
  templateId: AgentCapabilityTemplateId;
  durationMs: number;
  readOnly: boolean;
  executedAgentTools: boolean;
  networkRequests: boolean;
  executables: AgentCapabilityProbeExecutable[];
  checks: AgentCapabilityProbeCheck[];
};

export type AgentCapabilitySnapshot = {
  schemaVersion: number;
  generatedAt: string;
  agentId: string;
  agent: {
    agentId: string;
    agentCode: string;
    displayName: string;
    primaryMode: string;
    status: string;
  };
  appliedTemplateId: AgentCapabilityTemplateId | "";
  recommendedTemplateId: AgentCapabilityTemplateId;
  diagnosticTemplateId: AgentCapabilityTemplateId;
  templates: AgentCapabilityTemplate[];
  diagnostics: AgentCapabilityDiagnostic[];
  webTools?: Array<Pick<AgentCapabilityTool, "name" | "state" | "registered" | "detail"> & {
    dependencyAvailable: boolean | null;
  }>;
  policy: {
    policyId: string;
    allowedTools: string[];
    preferredTools: string[];
    blockedTools: string[];
    readScopes: string[];
    writeScopes: string[];
    networkAccess: string;
    mutationAccess: string;
    maxCallsPerTurn: number;
    permissionPreset: string;
    runtimePermissions: Record<string, unknown>;
    toolPolicySource: Record<string, unknown>;
  };
  authority: {
    updatedAt: string;
    configRevision: number;
    policyId: string;
    policyFingerprint: string;
    registryVersion: string;
    registryFingerprint: string;
  };
  environment: AgentCapabilityEnvironment;
  probe: AgentCapabilityProbe | null;
  templateApplyContract: {
    mode: string;
    metadataKey: string;
    grantsPermissions: boolean;
    requiresExplicitConfirmation: boolean;
    saveAuthority: string;
    preservedFields: string[];
  };
};

export type AgentCapabilityTemplatesResponse = {
  schemaVersion: number;
  templates: AgentCapabilityTemplate[];
};

export function listAgentCapabilityTemplates(options?: {
  signal?: AbortSignal;
}): Promise<AgentCapabilityTemplatesResponse> {
  return fetchJson<AgentCapabilityTemplatesResponse>("/api/agents/capabilities/templates", {
    signal: options?.signal,
  });
}

export function fetchAgentCapabilitySnapshot(
  agentId: string,
  options?: { templateId?: string; signal?: AbortSignal },
): Promise<AgentCapabilitySnapshot> {
  const search = new URLSearchParams();
  if (options?.templateId) search.set("templateId", options.templateId);
  const suffix = search.toString();
  return fetchJson<AgentCapabilitySnapshot>(
    `/api/agents/${encodeURIComponent(agentId)}/capabilities${suffix ? `?${suffix}` : ""}`,
    { signal: options?.signal },
  );
}

export function probeAgentCapabilities(
  agentId: string,
  templateId: string,
): Promise<AgentCapabilitySnapshot> {
  return fetchJsonWithTimeout<AgentCapabilitySnapshot>(
    `/api/agents/${encodeURIComponent(agentId)}/capabilities/probe`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ templateId }),
      timeoutMs: 10_000,
    },
  );
}
