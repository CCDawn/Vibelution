import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { fetchAgentCapabilitySnapshot, type AgentCapabilitySnapshot, type AgentCapabilityToolState } from "../../api/agentCapabilities";
import { VButton, VStatusChip, type VStatusTone } from "../../components/vui";
import styles from "./WebToolDiagnostics.styles";

export function capabilityQueryKey(agentId: string, templateId: string) {
  return ["agents", agentId, "capabilities", templateId] as const;
}

export function toolStateLabel(state: AgentCapabilityToolState, lang: "zh" | "en") {
  const labels: Record<string, [string, string]> = {
    ready: ["就绪", "Ready"],
    missing_registration: ["未注册", "Not registered"],
    dependency_unavailable: ["依赖缺失", "Dependency unavailable"],
    inactive_registration: ["未启用", "Inactive"],
    policy_blocked: ["策略禁止", "Blocked by policy"],
    policy_restricted: ["受策略限制", "Restricted by policy"],
    policy_not_granted: ["未授予", "Not granted"],
    approval_required: ["需审批", "Approval required"],
    policy_unavailable: ["策略不可用", "Policy unavailable"],
  };
  const pair = labels[state] ?? [state, state];
  return lang === "zh" ? pair[0] : pair[1];
}

export function toolStateTone(state: AgentCapabilityToolState): VStatusTone {
  if (state === "ready") return "success";
  if (state === "policy_not_granted" || state === "approval_required") return "warning";
  if (state === "policy_blocked" || state === "policy_unavailable") return "danger";
  return "warning";
}

const titles: Record<string, [string, string]> = {
  batch_web_search_tool: ["网络搜索", "Web search"],
  web_fetch_tool: ["网页读取", "Page reading"],
  web_search_tool: ["单条搜索", "Single search"],
};

export function WebToolDiagnostics({ snapshot, lang }: { snapshot: AgentCapabilitySnapshot; lang: "zh" | "en" }) {
  const zh = lang === "zh";
  if (!snapshot.webTools?.length) return <p>{zh ? "暂无网络工具诊断" : "Web diagnostics unavailable"}</p>;
  return (
    <div className={styles.section}>
      <span>{zh ? "按已保存权限检查，未实测联网。实际调用结果见工具测试。" : "Saved policy checks only. See tool tests for actual network results."}</span>
      {snapshot.webTools.map(tool => (
        <div className={styles.toolRow} key={tool.name}>
          <div className={styles.toolCopy}>
            <strong>{titles[tool.name]?.[zh ? 0 : 1] ?? tool.name}</strong>
            <span>
              {tool.name} · {tool.registered ? (zh ? "已注册" : "Registered") : (zh ? "未注册" : "Unregistered")}
              {tool.dependencyAvailable == null ? "" : tool.dependencyAvailable ? (zh ? " · 依赖可用" : " · Dependencies ready") : (zh ? " · 依赖缺失" : " · Missing dependencies")}
            </span>
            {tool.detail ? <small>{tool.detail}</small> : null}
          </div>
          <VStatusChip tone={toolStateTone(tool.state)}>{toolStateLabel(tool.state, lang)}</VStatusChip>
        </div>
      ))}
    </div>
  );
}

export function PolicyWebDiagnostics({ agentId, lang }: { agentId: string; lang: "zh" | "en" }) {
  const [open, setOpen] = useState(false);
  const query = useQuery({
    queryKey: capabilityQueryKey(agentId, ""),
    queryFn: ({ signal }) => fetchAgentCapabilitySnapshot(agentId, { signal }),
    enabled: open,
    retry: false,
  });
  return (
    <details onToggle={event => setOpen(event.currentTarget.open)}>
      <summary>{lang === "zh" ? "网络搜索与网页读取诊断" : "Web search and page diagnostics"}</summary>
      {open && (query.isError ? (
        <VButton onPress={() => void query.refetch()}>{lang === "zh" ? "读取失败，重试" : "Failed to load. Retry"}</VButton>
      ) : query.data ? <WebToolDiagnostics snapshot={query.data} lang={lang} /> : <span>{lang === "zh" ? "检查中…" : "Checking…"}</span>)}
    </details>
  );
}
